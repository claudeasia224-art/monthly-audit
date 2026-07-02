package com.findash.pro

import android.app.Application
import com.findash.pro.data.AppDatabase

class FinDashApp : Application() {
    val database by lazy { AppDatabase.getDatabase(this) }
    
    override fun onCreate() {
        super.onCreate()
    }
}
