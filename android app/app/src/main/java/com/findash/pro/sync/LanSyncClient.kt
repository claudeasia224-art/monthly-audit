package com.findash.pro.sync

import com.findash.pro.data.Transaction
import retrofit2.Response
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import retrofit2.http.Body
import retrofit2.http.POST

data class SyncRequest(
    val transactions: List<SyncTransactionPayload>
)

// The desktop's /api/sync_sms returns {"status": "success"/"error", "merged": N}
// -- keep both shapes readable so an older or newer server doesn't 500 the parse.
data class SyncResponse(
    val status: String? = null,
    val merged: Int? = null,
    val success: Boolean? = null,
    val message: String? = null
) {
    val isOk: Boolean get() = status == "success" || success == true
}

interface LanSyncApi {
    @POST("/api/sync_sms")
    suspend fun syncSmsTransactions(@Body request: SyncRequest): Response<SyncResponse>
}

class LanSyncClient(rawBaseUrl: String) {
    // Retrofit requires baseUrl() to end in "/" -- it throws
    // IllegalArgumentException otherwise, which silently fails every LAN
    // sync (caught by the try/catch in syncTransactions below with no visible
    // error to the user). Normalize both the scheme and the trailing slash
    // here so callers can pass "host:port", "http://host:port", or either
    // with a trailing slash already.
    private val baseUrl: String = run {
        val withScheme = if (rawBaseUrl.startsWith("http://") || rawBaseUrl.startsWith("https://")) {
            rawBaseUrl
        } else {
            "http://$rawBaseUrl"
        }
        if (withScheme.endsWith("/")) withScheme else "$withScheme/"
    }

    private val api: LanSyncApi by lazy {
        Retrofit.Builder()
            .baseUrl(baseUrl)
            .addConverterFactory(GsonConverterFactory.create())
            .build()
            .create(LanSyncApi::class.java)
    }

    suspend fun syncTransactions(transactions: List<Transaction>): Boolean {
        return try {
            val payload = transactions.map { it.toSyncPayload() }
            val response = api.syncSmsTransactions(SyncRequest(payload))
            response.isSuccessful && (response.body()?.isOk == true)
        } catch (e: Exception) {
            e.printStackTrace()
            false
        }
    }
}
