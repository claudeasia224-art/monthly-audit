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

        // ── Retrieve the stored "host:port" string (set by ScanQrScreen) ──
        val ipPort = prefs.getString("sync_ip_port", null)

        val unsynced = dao.getUnsyncedTransactions()
        if (unsynced.isEmpty()) {
            Log.d("SyncWorker", "Nothing to sync.")
            return Result.success()
        }
        Log.d("SyncWorker", "Attempting to sync ${unsynced.size} transaction(s).")

        // ── LAN sync ──────────────────────────────────────────────────────────
        var syncedViaLan = false
        if (!ipPort.isNullOrBlank()) {
            // Build a valid HTTP base URL. "host:port" → "http://host:port/"
            // (Retrofit requires a trailing slash on the base URL.)
            val baseUrl = buildBaseUrl(ipPort)
            if (baseUrl != null) {
                Log.d("SyncWorker", "Trying LAN sync to $baseUrl")
                val lanClient = LanSyncClient(baseUrl)
                syncedViaLan = lanClient.syncTransactions(unsynced)
                Log.d("SyncWorker", "LAN sync result: $syncedViaLan")
            } else {
                Log.w("SyncWorker", "Stored sync_ip_port value '$ipPort' could not be parsed into a valid URL. Re-scan the desktop QR.")
            }
        } else {
            Log.d("SyncWorker", "No desktop IP stored — LAN sync skipped. Scan the QR code first.")
        }

        if (syncedViaLan) {
            val receiptNos = unsynced.map { it.receiptNo }
            dao.markAsSynced(receiptNos)
            Log.d("SyncWorker", "Marked ${receiptNos.size} transaction(s) as synced (LAN).")
            return Result.success()
        }

        // ── Drive fallback ────────────────────────────────────────────────────
        Log.d("SyncWorker", "LAN sync failed or skipped — falling back to Google Drive.")
        val driveClient = DriveSyncClient(applicationContext)
        val syncedViaDrive = driveClient.syncTransactions(unsynced)
        Log.d("SyncWorker", "Drive sync result: $syncedViaDrive")

        return if (syncedViaDrive) {
            val receiptNos = unsynced.map { it.receiptNo }
            dao.markAsSynced(receiptNos)
            Log.d("SyncWorker", "Marked ${receiptNos.size} transaction(s) as synced (Drive).")
            Result.success()
        } else {
            Log.w("SyncWorker", "Both LAN and Drive sync failed — will retry.")
            Result.retry()
        }
    }

    /**
     * Converts a stored "host:port" string into a valid Retrofit base URL.
     *
     * Examples:
     *   "192.168.1.10:8000"    → "http://192.168.1.10:8000/"
     *   "http://192.168.1.10:8000/" → returned as-is (already valid)
     *
     * Returns null if the string is clearly malformed.
     */
    private fun buildBaseUrl(raw: String): String? {
        val trimmed = raw.trim()
        // Already a full URL
        if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) {
            return if (trimmed.endsWith("/")) trimmed else "$trimmed/"
        }
        // Expect "host:port"
        val colonIdx = trimmed.lastIndexOf(':')
        if (colonIdx <= 0 || colonIdx >= trimmed.length - 1) return null
        val host = trimmed.substring(0, colonIdx)
        val port = trimmed.substring(colonIdx + 1).toIntOrNull() ?: return null
        if (host.isBlank() || port !in 1..65535) return null
        return "http://$host:$port/"
    }
}
