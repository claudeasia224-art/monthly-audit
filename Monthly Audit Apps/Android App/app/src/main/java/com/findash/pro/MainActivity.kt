package com.findash.pro

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Scaffold
import androidx.compose.ui.Modifier
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.findash.pro.ui.screens.DashboardScreen
import com.findash.pro.ui.screens.ScanQrScreen
import com.findash.pro.ui.screens.SettingsScreen
import com.findash.pro.ui.theme.FinDashProTheme

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            FinDashProTheme {
                val navController = rememberNavController()
                
                Scaffold { innerPadding ->
                    NavHost(
                        navController = navController,
                        startDestination = "dashboard",
                        modifier = Modifier.padding(innerPadding).fillMaxSize()
                    ) {
                        composable("dashboard") { DashboardScreen(navController) }
                        composable("scan_qr") { ScanQrScreen(navController) }
                        composable("settings") { SettingsScreen(navController) }
                    }
                }
            }
        }
    }
}
