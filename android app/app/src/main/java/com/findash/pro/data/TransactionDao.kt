package com.findash.pro.data

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

@Dao
interface TransactionDao {
    @Insert(onConflict = OnConflictStrategy.IGNORE)
    fun insertTransaction(transaction: Transaction): Long

    @Insert(onConflict = OnConflictStrategy.IGNORE)
    fun insertTransactions(transactions: List<Transaction>): List<Long>

    @Query("SELECT * FROM transactions ORDER BY date DESC, time DESC")
    fun getAllTransactions(): Flow<List<Transaction>>

    @Query("SELECT * FROM transactions WHERE isSynced = 0")
    fun getUnsyncedTransactions(): List<Transaction>

    @Query("UPDATE transactions SET isSynced = 1 WHERE receiptNo IN (:receiptNos)")
    fun markAsSynced(receiptNos: List<String>): Int

    // Recovery: reset every transaction to unsynced so the next sync re-sends
    // ALL of them. Needed when an earlier build false-marked rows as synced
    // (desktop returned success but never actually ingested them), leaving the
    // phone thinking everything is synced while the desktop shows nothing.
    @Query("UPDATE transactions SET isSynced = 0")
    fun markAllUnsynced(): Int

    @Query("SELECT COUNT(*) FROM transactions")
    fun getTransactionCount(): Flow<Int>
    
    @Query("SELECT COUNT(*) FROM transactions WHERE isSynced = 0")
    fun getUnsyncedCount(): Flow<Int>
}
