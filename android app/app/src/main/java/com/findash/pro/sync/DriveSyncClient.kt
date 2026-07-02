package com.findash.pro.sync

import android.content.Context
import com.findash.pro.data.Transaction
import com.google.android.gms.auth.api.signin.GoogleSignIn
import com.google.android.gms.auth.GoogleAuthUtil
import com.google.gson.Gson
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.net.HttpURLConnection
import java.net.URL
import java.io.OutputStreamWriter
import org.json.JSONObject

class DriveSyncClient(private val context: Context) {

    suspend fun syncTransactions(transactions: List<Transaction>): Boolean = withContext(Dispatchers.IO) {
        try {
            val account = GoogleSignIn.getLastSignedInAccount(context) ?: return@withContext false
            val token = GoogleAuthUtil.getToken(context, account.account!!, "oauth2:https://www.googleapis.com/auth/drive.appdata")
            
            // Convert to the canonical wire schema the desktop's
            // merge_synced_transactions() expects -- see SyncPayload.kt.
            val payloadObj = mapOf("transactions" to transactions.map { it.toSyncPayload() })
            val jsonPayload = Gson().toJson(payloadObj)
            
            // 1. Check if transactions_sync.json exists in appDataFolder
            var fileId: String? = null
            val searchUrl = URL("https://www.googleapis.com/drive/v3/files?spaces=appDataFolder&q=name='transactions_sync.json'")
            val searchConn = searchUrl.openConnection() as HttpURLConnection
            searchConn.setRequestProperty("Authorization", "Bearer $token")
            if (searchConn.responseCode == 200) {
                val responseStr = searchConn.inputStream.bufferedReader().use { it.readText() }
                val files = JSONObject(responseStr).getJSONArray("files")
                if (files.length() > 0) {
                    fileId = files.getJSONObject(0).getString("id")
                }
            }
            searchConn.disconnect()
            
            // 2. Upload file
            val boundary = "-------314159265358979323846"
            val uploadUrlStr = if (fileId != null) {
                "https://www.googleapis.com/upload/drive/v3/files/$fileId?uploadType=multipart"
            } else {
                "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart"
            }
            
            val conn = URL(uploadUrlStr).openConnection() as HttpURLConnection
            conn.requestMethod = if (fileId != null) "PATCH" else "POST"
            conn.setRequestProperty("Authorization", "Bearer $token")
            conn.setRequestProperty("Content-Type", "multipart/related; boundary=$boundary")
            conn.doOutput = true
            
            val metadata = if (fileId != null) {
                "{}"
            } else {
                "{\"name\":\"transactions_sync.json\",\"parents\":[\"appDataFolder\"]}"
            }
            
            val body = "--$boundary\r\n" +
                       "Content-Type: application/json; charset=UTF-8\r\n\r\n" +
                       "$metadata\r\n" +
                       "--$boundary\r\n" +
                       "Content-Type: application/json\r\n\r\n" +
                       "$jsonPayload\r\n" +
                       "--$boundary--\r\n"
                       
            OutputStreamWriter(conn.outputStream, "UTF-8").use { it.write(body) }
            
            return@withContext (conn.responseCode in 200..299)
        } catch (e: Exception) {
            e.printStackTrace()
            return@withContext false
        }
    }
}
