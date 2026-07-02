package com.findash.pro.sync

import com.findash.pro.data.Transaction
import com.google.gson.annotations.SerializedName

/**
 * Wire format sent to the desktop app -- must match parse_mpesa.py's
 * canonical transaction shape (receipt/date/month/details/counterparty/
 * status/flow/amount/balance/source), NOT the Room entity's local storage
 * shape (paidIn/withdrawn/receiptNo/time). category/needs_review/id are
 * deliberately NOT sent: the desktop's merge_synced_transactions() derives
 * them via classify_transaction()/make_transaction_id(), the same functions
 * parse_pdf() uses, so SMS-sourced and PDF-sourced data can never classify
 * differently.
 */
data class SyncTransactionPayload(
    @SerializedName("receipt") val receipt: String,
    @SerializedName("date") val date: String,
    @SerializedName("month") val month: String,
    @SerializedName("details") val details: String,
    @SerializedName("counterparty") val counterparty: String,
    @SerializedName("status") val status: String,
    @SerializedName("flow") val flow: String,
    @SerializedName("amount") val amount: Double,
    @SerializedName("balance") val balance: Double,
    @SerializedName("source") val source: String = "sms"
)

// "Received Ksh500.00 from JOHN DOE" / "Sent Ksh500.00 to JOHN DOE" /
// "Paid Ksh500.00 to KPLC for account 123456" / "Withdrawn Ksh500.00 from AGENT"
// -- extracts the name after from/to, stopping before "for account" if present.
private val counterpartyRegex = Regex("""(?:from|to)\s+(.+?)(?:\s+for account\b.*)?$""", RegexOption.IGNORE_CASE)

fun Transaction.toSyncPayload(): SyncTransactionPayload {
    val flow = if (paidIn > 0.0) "money_in" else "money_out"
    val amount = if (flow == "money_in") paidIn else withdrawn
    val month = if (date.length >= 7) date.substring(0, 7) else date
    val counterparty = counterpartyRegex.find(details)?.groupValues?.get(1)?.trim() ?: "Unknown"
    return SyncTransactionPayload(
        receipt = receiptNo,
        date = date,
        month = month,
        details = details,
        counterparty = counterparty,
        status = status,
        flow = flow,
        amount = amount,
        balance = balance,
        source = source
    )
}
