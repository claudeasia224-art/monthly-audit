package com.findash.pro.sms

import android.content.Context
import android.net.Uri
import android.provider.Telephony
import android.util.Log
import com.findash.pro.FinDashApp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

class SmsScrubber(private val context: Context) {

    suspend fun scrubInbox(): Int = withContext(Dispatchers.IO) {
        var count = 0
        try {
            val uri = Uri.parse("content://sms/inbox")
            val cursor = context.contentResolver.query(
                uri,
                arrayOf(Telephony.Sms.ADDRESS, Telephony.Sms.BODY),
                "${Telephony.Sms.ADDRESS} LIKE ? OR ${Telephony.Sms.ADDRESS} LIKE ?",
                arrayOf("%MPESA%", "%M-PESA%"),
                "${Telephony.Sms.DATE} ASC"
            )

            cursor?.use { c ->
                val addressIdx = c.getColumnIndexOrThrow(Telephony.Sms.ADDRESS)
                val bodyIdx = c.getColumnIndexOrThrow(Telephony.Sms.BODY)
                
                val app = context.applicationContext as FinDashApp
                val dao = app.database.transactionDao()

                val transactions = mutableListOf<com.findash.pro.data.Transaction>()

                while (c.moveToNext()) {
                    val address = c.getString(addressIdx)
                    val body = c.getString(bodyIdx)
                    
                    if (address.contains("MPESA", ignoreCase = true) || address.contains("M-PESA", ignoreCase = true)) {
                        val tx = MpesaParser.parseMessage(body)
                        if (tx != null) {
                            transactions.add(tx)
                            if (transactions.size >= 100) {
                                dao.insertTransactions(transactions)
                                count += transactions.size
                                transactions.clear()
                            }
                        }
                    }
                }
                
                if (transactions.isNotEmpty()) {
                    dao.insertTransactions(transactions)
                    count += transactions.size
                }
            }
        } catch (e: Exception) {
            Log.e("SmsScrubber", "Error scrubbing SMS", e)
        }
        return@withContext count
    }
}
