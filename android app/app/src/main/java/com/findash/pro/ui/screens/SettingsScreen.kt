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
        
        OutlinedTextField(
            value = ipPort,
            onValueChange = { 
                ipPort = it
                prefs.edit().putString("sync_ip_port", it).apply()
            },
            label = { Text("LAN Sync IP & Port (e.g., 192.168.1.5:8000)") },
            modifier = Modifier.fillMaxWidth()
        )
        
        Spacer(modifier = Modifier.height(32.dp))
        
        Button(
            onClick = {
                val syncRequest = PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES).build()
                WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                    "SyncTransactionsWork",
                    ExistingPeriodicWorkPolicy.KEEP,
                    syncRequest
                )
            },
            modifier = Modifier.fillMaxWidth()
        ) {
            Text("Enable Background Auto-Sync")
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
