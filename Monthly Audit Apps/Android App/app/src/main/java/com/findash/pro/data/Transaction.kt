package com.findash.pro.data

import androidx.room.Entity
import androidx.room.PrimaryKey
import com.google.gson.annotations.SerializedName

@Entity(tableName = "transactions")
data class Transaction(
    @PrimaryKey
    @SerializedName("Receipt No.")
    val receiptNo: String,
    
    @SerializedName("date")
    val date: String,
    
    @SerializedName("time")
    val time: String,
    
    @SerializedName("details")
    val details: String,
    
    @SerializedName("status")
    val status: String,
    
    @SerializedName("paid_in")
    val paidIn: Double,
    
    @SerializedName("withdrawn")
    val withdrawn: Double,
    
    @SerializedName("balance")
    val balance: Double,
    
    @SerializedName("category")
    val category: String,
    
    @SerializedName("source")
    val source: String = "sms",
    
    val isSynced: Boolean = false
)
