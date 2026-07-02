package com.findash.pro.sms

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.provider.Telephony
import android.util.Log
import com.findash.pro.FinDashApp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

class SmsReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Telephony.Sms.Intents.SMS_RECEIVED_ACTION) {
            val messages = Telephony.Sms.Intents.getMessagesFromIntent(intent)
            for (sms in messages) {
                val sender = sms.displayOriginatingAddress ?: continue
                val body = sms.displayMessageBody ?: continue

                if (sender.contains("MPESA", ignoreCase = true) || sender.contains("M-PESA", ignoreCase = true)) {
                    val transaction = MpesaParser.parseMessage(body)
                    if (transaction != null) {
                        val app = context.applicationContext as FinDashApp
                        val dao = app.database.transactionDao()
                        
                        CoroutineScope(Dispatchers.IO).launch {
                            try {
                                dao.insertTransaction(transaction)
                                // Trigger an instant sync!
                                val syncRequest = androidx.work.OneTimeWorkRequestBuilder<com.findash.pro.sync.SyncWorker>().build()
                                androidx.work.WorkManager.getInstance(context).enqueueUniqueWork(
                                    "InstantSyncWork",
                                    androidx.work.ExistingWorkPolicy.REPLACE,
                                    syncRequest
                                )
                            } catch (e: Exception) {
                                Log.e("SmsReceiver", "Error saving transaction", e)
                            }
                        }
                    }
                }
            }
        }
    }
}
