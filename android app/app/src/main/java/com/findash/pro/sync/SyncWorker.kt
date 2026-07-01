package com.findash.pro.sync

import android.content.Context
import android.util.Log
import androidx.work.CoroutineWorker
import androidx.work.WorkerParameters
import com.findash.pro.FinDashApp

class SyncWorker(
    context: Context,
    params: WorkerParameters
) : CoroutineWorker(context, params) {

    override suspend fun doWork(): Result {
        val app = applicationContext as FinDashApp
        val db = app.database
        val dao = db.transactionDao()
        val prefs = applicationContext.getSharedPreferences("findash_prefs", Context.MODE_PRIVATE)
        val ipPort = prefs.getString("sync_ip_port", null)
        
        val unsynced = dao.getUnsyncedTransactions()
        if (unsynced.isEmpty()) {
            return Result.success()
        }

        var syncedViaLan = false
        if (!ipPort.isNullOrEmpty()) {
            val baseUrl = "http://$ipPort"
            val lanClient = LanSyncClient(baseUrl)
            syncedViaLan = lanClient.syncTransactions(unsynced)
        }

        if (syncedViaLan) {
            val receiptNos = unsynced.map { it.receiptNo }
            dao.markAsSynced(receiptNos)
            return Result.success()
        }

        // Fallback to Drive
        val driveClient = DriveSyncClient(applicationContext)
        val syncedViaDrive = driveClient.syncTransactions(unsynced)

        return if (syncedViaDrive) {
            val receiptNos = unsynced.map { it.receiptNo }
            dao.markAsSynced(receiptNos)
            Result.success()
        } else {
            Result.retry()
        }
    }
}
