package com.findash.pro.sync

import com.findash.pro.data.Transaction
import retrofit2.Response
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import retrofit2.http.Body
import retrofit2.http.POST

data class SyncRequest(
    val transactions: List<Transaction>
)

data class SyncResponse(
    val success: Boolean,
    val message: String?
)

interface LanSyncApi {
    @POST("/api/sync_sms")
    suspend fun syncSmsTransactions(@Body request: SyncRequest): Response<SyncResponse>
}

class LanSyncClient(private val baseUrl: String) {
    private val api: LanSyncApi by lazy {
        Retrofit.Builder()
            .baseUrl(baseUrl)
            .addConverterFactory(GsonConverterFactory.create())
            .build()
            .create(LanSyncApi::class.java)
    }

    suspend fun syncTransactions(transactions: List<Transaction>): Boolean {
        return try {
            val response = api.syncSmsTransactions(SyncRequest(transactions))
            response.isSuccessful && (response.body()?.success == true)
        } catch (e: Exception) {
            e.printStackTrace()
            false
        }
    }
}
