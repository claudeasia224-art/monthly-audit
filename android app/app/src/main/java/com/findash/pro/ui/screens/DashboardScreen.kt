package com.findash.pro.ui.screens

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.BorderStroke
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.navigation.NavController
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkInfo
import androidx.work.WorkManager
import com.findash.pro.FinDashApp
import com.findash.pro.sms.SmsScrubber
import com.findash.pro.sync.SyncWorker
import kotlinx.coroutines.launch

@Composable
fun DashboardScreen(navController: NavController) {
    val context = LocalContext.current
    val app = context.applicationContext as FinDashApp
    val dao = app.database.transactionDao()
    val prefs = context.getSharedPreferences("findash_prefs", Context.MODE_PRIVATE)

    val txCount by dao.getTransactionCount().collectAsState(initial = 0)
    val unsyncedCount by dao.getUnsyncedCount().collectAsState(initial = 0)

    val coroutineScope = rememberCoroutineScope()
    var isScrubbing by remember { mutableStateOf(false) }
    var isSyncing by remember { mutableStateOf(false) }

    // Determine if a desktop has been linked via QR
    val linkedIpPort = remember { mutableStateOf(prefs.getString("sync_ip_port", null)) }

    val permissionLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestMultiplePermissions(),
        onResult = { permissions ->
            val granted = permissions.entries.all { it.value }
            if (granted) {
                coroutineScope.launch {
                    isScrubbing = true
                    val count = SmsScrubber(context).scrubInbox()
                    isScrubbing = false
                    Toast.makeText(context, "Scrubbed $count new transactions", Toast.LENGTH_SHORT).show()
                }
            } else {
                Toast.makeText(context, "SMS permissions required", Toast.LENGTH_SHORT).show()
            }
        }
    )

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(24.dp),
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        Spacer(modifier = Modifier.height(24.dp))

        Text(
            text = "FinDash Pro",
            style = MaterialTheme.typography.headlineLarge,
            color = MaterialTheme.colorScheme.primary,
            fontWeight = FontWeight.Bold
        )
        Text(
            text = "Mobile Sync Engine",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.secondary,
            fontWeight = FontWeight.Light,
            modifier = Modifier.padding(top = 4.dp)
        )

        Spacer(modifier = Modifier.height(32.dp))

        // ── Primary Stat Card ───────────────────────────────────────────────
        Card(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 8.dp),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            shape = RoundedCornerShape(24.dp),
            elevation = CardDefaults.cardElevation(defaultElevation = 8.dp)
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(32.dp),
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                Text(
                    text = "Parsed SMS",
                    style = MaterialTheme.typography.titleMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                Spacer(modifier = Modifier.height(8.dp))
                Text(
                    text = txCount.toString(),
                    style = MaterialTheme.typography.displayLarge,
                    color = MaterialTheme.colorScheme.primary,
                    fontWeight = FontWeight.Light
                )

                Divider(
                    modifier = Modifier.padding(vertical = 24.dp).fillMaxWidth(0.6f),
                    color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.2f)
                )

                // Sync status indicator
                Row(verticalAlignment = Alignment.CenterVertically) {
                    val (statusColor, statusText) = when {
                        unsyncedCount > 0 -> Pair(
                            MaterialTheme.colorScheme.secondary,
                            "$unsyncedCount Pending Sync"
                        )
                        txCount == 0 -> Pair(
                            MaterialTheme.colorScheme.onSurfaceVariant,
                            "No transactions yet"
                        )
                        else -> Pair(Color(0xFF22C55E), "All Synced ✓")
                    }
                    Box(
                        modifier = Modifier
                            .size(8.dp)
                            .background(statusColor, CircleShape)
                    )
                    Spacer(modifier = Modifier.width(8.dp))
                    Text(
                        text = statusText,
                        style = MaterialTheme.typography.bodyLarge,
                        color = statusColor
                    )
                }

                // Desktop link status
                Spacer(modifier = Modifier.height(12.dp))
                val currentIpPort = linkedIpPort.value
                val (linkColor, linkText) = if (currentIpPort != null)
                    Pair(Color(0xFF22C55E), "Desktop: $currentIpPort")
                else
                    Pair(MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.5f), "Desktop: Not linked (scan QR)")
                Text(
                    text = linkText,
                    style = MaterialTheme.typography.bodySmall,
                    color = linkColor
                )
            }
        }

        val transactions by dao.getAllTransactions().collectAsState(initial = emptyList())

        LazyColumn(
            modifier = Modifier.weight(1f).fillMaxWidth(),
            contentPadding = PaddingValues(vertical = 16.dp)
        ) {
            items(transactions) { tx ->
                Card(
                    modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
                    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
                    shape = RoundedCornerShape(12.dp)
                ) {
                    Column(modifier = Modifier.padding(16.dp)) {
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                            Text(
                                text = tx.receiptNo,
                                style = MaterialTheme.typography.bodyMedium,
                                fontWeight = FontWeight.Bold,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                            Text(
                                text = "Ksh ${if (tx.paidIn > 0.0) tx.paidIn else tx.withdrawn}",
                                style = MaterialTheme.typography.bodyMedium,
                                color = if (tx.paidIn > 0) Color(0xFF22C55E) else MaterialTheme.colorScheme.primary
                            )
                        }
                        Spacer(modifier = Modifier.height(4.dp))
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                            Text(
                                text = tx.details,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.weight(1f)
                            )
                            if (!tx.isSynced) {
                                Text(
                                    text = "pending",
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.secondary
                                )
                            }
                        }
                    }
                }
            }
        }

        // ── Action buttons ──────────────────────────────────────────────────

        // Scrub Inbox
        Button(
            onClick = {
                val hasSmsPerm = ContextCompat.checkSelfPermission(context, Manifest.permission.READ_SMS) == PackageManager.PERMISSION_GRANTED
                if (hasSmsPerm) {
                    coroutineScope.launch {
                        isScrubbing = true
                        val count = SmsScrubber(context).scrubInbox()
                        isScrubbing = false
                        Toast.makeText(context, "Scrubbed $count new transactions", Toast.LENGTH_SHORT).show()
                    }
                } else {
                    permissionLauncher.launch(arrayOf(Manifest.permission.READ_SMS, Manifest.permission.RECEIVE_SMS))
                }
            },
            enabled = !isScrubbing && !isSyncing,
            modifier = Modifier.fillMaxWidth().height(56.dp),
            shape = RoundedCornerShape(16.dp),
            colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.primary)
        ) {
            Text(if (isScrubbing) "Scrubbing…" else "Scrub Inbox Now", fontWeight = FontWeight.SemiBold, fontSize = 16.sp)
        }

        Spacer(modifier = Modifier.height(12.dp))

        // ── Sync Now button (enqueues SyncWorker immediately) ───────────────
        Button(
            onClick = {
                isSyncing = true
                val syncRequest = OneTimeWorkRequestBuilder<SyncWorker>().build()
                val workManager = WorkManager.getInstance(context)
                workManager.enqueueUniqueWork(
                    "ManualSyncWork",
                    ExistingWorkPolicy.REPLACE,
                    syncRequest
                )
                // Observe the one-time work to report result
                workManager.getWorkInfoByIdLiveData(syncRequest.id).observeForever { info ->
                    if (info != null && info.state.isFinished) {
                        isSyncing = false
                        val msg = when (info.state) {
                            WorkInfo.State.SUCCEEDED -> "Sync complete ✓"
                            WorkInfo.State.FAILED    -> "Sync failed — check desktop is running & on same Wi-Fi"
                            else                     -> "Sync cancelled"
                        }
                        Toast.makeText(context, msg, Toast.LENGTH_LONG).show()
                    }
                }
            },
            enabled = !isSyncing && !isScrubbing && unsyncedCount > 0,
            modifier = Modifier.fillMaxWidth().height(56.dp),
            shape = RoundedCornerShape(16.dp),
            colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.secondary)
        ) {
            Text(
                text = if (isSyncing) "Syncing…" else if (unsyncedCount > 0) "Sync Now ($unsyncedCount pending)" else "Sync Now",
                fontWeight = FontWeight.SemiBold,
                fontSize = 16.sp
            )
        }

        Spacer(modifier = Modifier.height(8.dp))

        // ── Re-sync All (recovery) ──────────────────────────────────────────
        // Resets every transaction to unsynced and re-sends. Use this if the
        // desktop shows 0 synced SMS even though the phone says "all synced" —
        // an earlier build could false-mark rows as synced without the desktop
        // actually storing them.
        TextButton(
            onClick = {
                coroutineScope.launch {
                    kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                        dao.markAllUnsynced()
                    }
                    val syncRequest = OneTimeWorkRequestBuilder<SyncWorker>().build()
                    WorkManager.getInstance(context).enqueueUniqueWork(
                        "ManualSyncWork", ExistingWorkPolicy.REPLACE, syncRequest
                    )
                    Toast.makeText(context, "Re-syncing all ${txCount} transactions…", Toast.LENGTH_LONG).show()
                }
            },
            enabled = !isSyncing && !isScrubbing && txCount > 0,
            modifier = Modifier.fillMaxWidth()
        ) {
            Text("↻ Re-sync all (${txCount})", color = MaterialTheme.colorScheme.secondary, fontSize = 13.sp)
        }

        Spacer(modifier = Modifier.height(4.dp))

        // Scan QR
        OutlinedButton(
            onClick = {
                navController.navigate("scan_qr")
                // Refresh linked IP after returning from scan
                linkedIpPort.value = prefs.getString("sync_ip_port", null)
            },
            modifier = Modifier.fillMaxWidth().height(56.dp),
            shape = RoundedCornerShape(16.dp),
            border = BorderStroke(1.dp, MaterialTheme.colorScheme.primary)
        ) {
            Text(
                text = if (linkedIpPort.value != null) "Re-scan Desktop QR Code" else "Scan Desktop QR Code",
                color = MaterialTheme.colorScheme.primary,
                fontWeight = FontWeight.SemiBold,
                fontSize = 16.sp
            )
        }

        Spacer(modifier = Modifier.height(12.dp))

        TextButton(
            onClick = {
                navController.navigate("settings")
                // Refresh linked IP after returning from settings
                linkedIpPort.value = prefs.getString("sync_ip_port", null)
            },
            modifier = Modifier.fillMaxWidth().height(48.dp)
        ) {
            Text("Advanced Settings", color = MaterialTheme.colorScheme.onSurfaceVariant)
        }

        Spacer(modifier = Modifier.height(16.dp))
    }
}
