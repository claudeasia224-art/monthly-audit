package com.findash.pro.ui.screens

import android.app.Activity
import android.content.Context
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.navigation.NavController
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import com.findash.pro.sync.SyncWorker
import com.google.android.gms.auth.api.signin.GoogleSignIn
import com.google.android.gms.auth.api.signin.GoogleSignInOptions
import com.google.android.gms.common.api.ApiException
import com.google.android.gms.common.api.Scope
import java.util.concurrent.TimeUnit

@Composable
fun SettingsScreen(navController: NavController) {
    val context = LocalContext.current
    val prefs = context.getSharedPreferences("findash_prefs", Context.MODE_PRIVATE)

    var ipPort by remember { mutableStateOf(prefs.getString("sync_ip_port", "") ?: "") }
    var isBgSyncEnabled by remember { mutableStateOf(prefs.getBoolean("bg_sync_enabled", false)) }
    var linkedEmail by remember { mutableStateOf(prefs.getString("google_account_email", null)) }
    var isSigningIn by remember { mutableStateOf(false) }

    // Build GoogleSignInClient requesting the Drive appdata scope
    val gso = GoogleSignInOptions.Builder(GoogleSignInOptions.DEFAULT_SIGN_IN)
        .requestEmail()
        .requestScopes(Scope("https://www.googleapis.com/auth/drive.appdata"))
        .build()
    val googleSignInClient = GoogleSignIn.getClient(context, gso)

    val signInLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.StartActivityForResult()
    ) { result ->
        isSigningIn = false
        if (result.resultCode == Activity.RESULT_OK) {
            val task = GoogleSignIn.getSignedInAccountFromIntent(result.data)
            try {
                val account = task.getResult(ApiException::class.java)
                val email = account?.email ?: "Unknown"
                prefs.edit().putString("google_account_email", email).apply()
                linkedEmail = email
                Toast.makeText(context, "✓ Drive linked: $email", Toast.LENGTH_LONG).show()
            } catch (e: ApiException) {
                // ApiException status codes: https://developers.google.com/android/reference/com/google/android/gms/auth/api/signin/GoogleSignInStatusCodes
                val msg = when (e.statusCode) {
                    12501 -> "Sign-in cancelled"
                    12502 -> "Sign-in currently in progress"
                    7     -> "Network error — check your connection"
                    10    -> "Developer error — check OAuth client config"
                    else  -> "Sign-in failed (code ${e.statusCode})"
                }
                Toast.makeText(context, "Drive link failed: $msg", Toast.LENGTH_LONG).show()
            } catch (e: Exception) {
                Toast.makeText(context, "Drive link failed: ${e.message}", Toast.LENGTH_LONG).show()
            }
        } else {
            Toast.makeText(context, "Sign-in cancelled", Toast.LENGTH_SHORT).show()
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(16.dp)
    ) {
        Text(
            text = "Settings",
            style = MaterialTheme.typography.headlineMedium,
            color = MaterialTheme.colorScheme.primary
        )
        Spacer(modifier = Modifier.height(24.dp))

        // ── LAN Sync IP ─────────────────────────────────────────────────────
        Text(
            text = "LAN SYNC",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
        Spacer(modifier = Modifier.height(8.dp))

        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(12.dp),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant)
        ) {
            Column(modifier = Modifier.padding(16.dp)) {
                val currentIp = prefs.getString("sync_ip_port", null)
                if (currentIp != null) {
                    Text(
                        text = "✓ Linked to desktop at",
                        style = MaterialTheme.typography.bodySmall,
                        color = Color(0xFF22C55E)
                    )
                    Text(
                        text = currentIp,
                        style = MaterialTheme.typography.bodyLarge,
                        fontWeight = FontWeight.Bold,
                        color = MaterialTheme.colorScheme.primary
                    )
                    Spacer(modifier = Modifier.height(8.dp))
                    Text(
                        text = "Scan the QR code from the desktop app to update.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                } else {
                    Text(
                        text = "No desktop linked",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    Text(
                        text = "Use 'Scan Desktop QR Code' on the main screen.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.7f)
                    )
                }
                Spacer(modifier = Modifier.height(8.dp))
                Row {
                    // Manual entry field (advanced fallback)
                    OutlinedTextField(
                        value = ipPort,
                        onValueChange = {
                            ipPort = it
                            prefs.edit().putString("sync_ip_port", it.trim().ifEmpty { null }
                                ?.let { v -> v }
                            ).apply()
                        },
                        label = { Text("Manual IP:Port override") },
                        placeholder = { Text("e.g. 192.168.1.10:8000") },
                        modifier = Modifier.weight(1f),
                        singleLine = true
                    )
                    Spacer(modifier = Modifier.width(8.dp))
                    Button(
                        onClick = {
                            ipPort = ""
                            prefs.edit().remove("sync_ip_port").apply()
                            Toast.makeText(context, "Desktop link cleared", Toast.LENGTH_SHORT).show()
                        },
                        colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error),
                        modifier = Modifier.align(Alignment.CenterVertically)
                    ) {
                        Text("Clear")
                    }
                }
            }
        }

        Spacer(modifier = Modifier.height(24.dp))

        // ── Background auto-sync ─────────────────────────────────────────────
        Text(
            text = "BACKGROUND SYNC",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
        Spacer(modifier = Modifier.height(8.dp))
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(12.dp),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant)
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(16.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Enable Background Auto-Sync", style = MaterialTheme.typography.bodyLarge)
                    Text("Syncs every 15 minutes automatically", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                Switch(
                    checked = isBgSyncEnabled,
                    onCheckedChange = { checked ->
                        isBgSyncEnabled = checked
                        prefs.edit().putBoolean("bg_sync_enabled", checked).apply()
                        if (checked) {
                            val syncRequest = PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES).build()
                            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                                "SyncTransactionsWork",
                                ExistingPeriodicWorkPolicy.KEEP,
                                syncRequest
                            )
                            Toast.makeText(context, "Background sync enabled", Toast.LENGTH_SHORT).show()
                        } else {
                            WorkManager.getInstance(context).cancelUniqueWork("SyncTransactionsWork")
                            Toast.makeText(context, "Background sync disabled", Toast.LENGTH_SHORT).show()
                        }
                    }
                )
            }
        }

        Spacer(modifier = Modifier.height(24.dp))

        // ── Google Drive ─────────────────────────────────────────────────────
        Text(
            text = "GOOGLE DRIVE (fallback sync)",
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
        Spacer(modifier = Modifier.height(8.dp))
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(12.dp),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant)
        ) {
            Column(modifier = Modifier.padding(16.dp)) {
                if (linkedEmail != null) {
                    Text(
                        text = "✓ Linked as",
                        style = MaterialTheme.typography.bodySmall,
                        color = Color(0xFF22C55E)
                    )
                    Text(
                        text = linkedEmail!!,
                        style = MaterialTheme.typography.bodyLarge,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.primary
                    )
                    Spacer(modifier = Modifier.height(4.dp))
                    Text(
                        text = "Used as fallback when phone and PC are on different networks.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                } else {
                    Text(
                        text = "Not linked",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                    Text(
                        text = "Link your Google account to sync via Drive when off local Wi-Fi.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.7f)
                    )
                }
                Spacer(modifier = Modifier.height(12.dp))
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        onClick = {
                            isSigningIn = true
                            // Wrap EVERYTHING: signOut(), building the intent, and
                            // launch() can each throw (missing/old Google Play
                            // Services, no OAuth client) — an uncaught throw here
                            // crashes the whole app, which is what the user hit.
                            try {
                                googleSignInClient.signOut().addOnCompleteListener {
                                    try {
                                        signInLauncher.launch(googleSignInClient.signInIntent)
                                    } catch (e: Exception) {
                                        isSigningIn = false
                                        Toast.makeText(context, "Couldn't open Google sign-in: ${e.message}", Toast.LENGTH_LONG).show()
                                    }
                                }.addOnFailureListener {
                                    // signOut can fail if Play Services is unavailable — try launching anyway
                                    try {
                                        signInLauncher.launch(googleSignInClient.signInIntent)
                                    } catch (e: Exception) {
                                        isSigningIn = false
                                        Toast.makeText(context, "Google Play Services unavailable on this device.", Toast.LENGTH_LONG).show()
                                    }
                                }
                            } catch (e: Exception) {
                                isSigningIn = false
                                Toast.makeText(context, "Google sign-in unavailable: ${e.message}", Toast.LENGTH_LONG).show()
                            }
                        },
                        enabled = !isSigningIn,
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(8.dp)
                    ) {
                        if (isSigningIn) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(16.dp),
                                strokeWidth = 2.dp,
                                color = MaterialTheme.colorScheme.onPrimary
                            )
                            Spacer(modifier = Modifier.width(8.dp))
                            Text("Signing in…")
                        } else {
                            Text(if (linkedEmail != null) "Re-link Drive" else "Link Google Drive")
                        }
                    }
                    if (linkedEmail != null) {
                        OutlinedButton(
                            onClick = {
                                googleSignInClient.signOut()
                                prefs.edit().remove("google_account_email").apply()
                                linkedEmail = null
                                Toast.makeText(context, "Drive unlinked", Toast.LENGTH_SHORT).show()
                            },
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(8.dp)
                        ) {
                            Text("Unlink")
                        }
                    }
                }
            }
        }

        Spacer(modifier = Modifier.weight(1f))

        OutlinedButton(
            onClick = { navController.popBackStack() },
            modifier = Modifier.fillMaxWidth().height(52.dp),
            shape = RoundedCornerShape(16.dp)
        ) {
            Text("Back")
        }

        Spacer(modifier = Modifier.height(16.dp))
    }
}
