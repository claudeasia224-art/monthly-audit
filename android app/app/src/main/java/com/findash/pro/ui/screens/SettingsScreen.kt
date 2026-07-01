package com.findash.pro.ui.screens

import android.content.Context
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.navigation.NavController
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import com.findash.pro.sync.SyncWorker
import java.util.concurrent.TimeUnit

@Composable
fun SettingsScreen(navController: NavController) {
    val context = LocalContext.current
    val prefs = context.getSharedPreferences("findash_prefs", Context.MODE_PRIVATE)
    
    var ipPort by remember { mutableStateOf(prefs.getString("sync_ip_port", "") ?: "") }
    
    Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
        Text("Settings", style = MaterialTheme.typography.headlineMedium, color = MaterialTheme.colorScheme.primary)
        Spacer(modifier = Modifier.height(24.dp))
        
        Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            OutlinedTextField(
                value = ipPort,
                onValueChange = { 
                    ipPort = it
                    prefs.edit().putString("sync_ip_port", it).apply()
                },
                label = { Text("LAN Sync IP & Port") },
                modifier = Modifier.weight(1f)
            )
            Spacer(modifier = Modifier.width(8.dp))
            Button(
                onClick = {
                    ipPort = ""
                    prefs.edit().remove("sync_ip_port").apply()
                },
                colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error)
            ) {
                Text("Delink")
            }
        }
        
        Spacer(modifier = Modifier.height(32.dp))
        
        var isBgSyncEnabled by remember { mutableStateOf(prefs.getBoolean("bg_sync_enabled", false)) }
        Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = androidx.compose.ui.Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
            Text("Enable Background Auto-Sync", style = MaterialTheme.typography.bodyLarge)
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
                    } else {
                        WorkManager.getInstance(context).cancelUniqueWork("SyncTransactionsWork")
                    }
                }
            )
        }
        
        Spacer(modifier = Modifier.height(16.dp))
        
        val gso = com.google.android.gms.auth.api.signin.GoogleSignInOptions.Builder(com.google.android.gms.auth.api.signin.GoogleSignInOptions.DEFAULT_SIGN_IN)
            .requestEmail()
            .requestScopes(com.google.android.gms.common.api.Scope("https://www.googleapis.com/auth/drive.appdata"))
            .build()
        val googleSignInClient = com.google.android.gms.auth.api.signin.GoogleSignIn.getClient(context, gso)
        
        val signInLauncher = androidx.activity.compose.rememberLauncherForActivityResult(
            contract = androidx.activity.result.contract.ActivityResultContracts.StartActivityForResult()
        ) { result ->
            if (result.resultCode == android.app.Activity.RESULT_OK) {
                val task = com.google.android.gms.auth.api.signin.GoogleSignIn.getSignedInAccountFromIntent(result.data)
                try {
                    val account = task.getResult(com.google.android.gms.common.api.ApiException::class.java)
                    prefs.edit().putString("google_account_email", account?.email).apply()
                } catch (e: Exception) {
                    e.printStackTrace()
                }
            }
        }
        
        val linkedEmail = prefs.getString("google_account_email", null)
        
        OutlinedButton(
            onClick = { signInLauncher.launch(googleSignInClient.signInIntent) },
            modifier = Modifier.fillMaxWidth()
        ) {
            Text(if (linkedEmail != null) "Drive Linked: $linkedEmail (Click to Re-link)" else "Link Google Drive")
        }
        
        Spacer(modifier = Modifier.height(16.dp))
        
        OutlinedButton(
            onClick = { navController.popBackStack() },
            modifier = Modifier.fillMaxWidth()
        ) {
            Text("Back")
        }
    }
}
