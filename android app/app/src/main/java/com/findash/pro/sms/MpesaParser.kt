package com.findash.pro.sms

import com.findash.pro.data.Transaction
import java.text.SimpleDateFormat
import java.util.Locale

object MpesaParser {

    private val receivedRegex = """(?i)^([A-Z0-9]+)\s+(?:confirmed\.?\s*)?You have received Ksh\s*([\d,]+(?:\.\d+)?)\s+from\s+(.*?)\s+on\s+(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\s+at\s+(\d{1,2}:\d{2}(?:\s*[a-zA-Z]+)?)\.?\s*(?:New M-PESA balance is Ksh\s*([\d,]+(?:\.\d+)?))?""".toRegex()
    private val sentRegex = """(?i)^([A-Z0-9]+)\s+(?:confirmed\.?\s*)?Ksh\s*([\d,]+(?:\.\d+)?)\s+sent to\s+(.*?)\s+on\s+(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\s+at\s+(\d{1,2}:\d{2}(?:\s*[a-zA-Z]+)?)\.?\s*(?:New M-PESA balance is Ksh\s*([\d,]+(?:\.\d+)?))?""".toRegex()
    private val paybillRegex = """(?i)^([A-Z0-9]+)\s+(?:confirmed\.?\s*)?Ksh\s*([\d,]+(?:\.\d+)?)\s+paid to\s+(.*?)(?:\.\s*for account|\s+for account)\s+(.*?)\s+on\s+(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\s+at\s+(\d{1,2}:\d{2}(?:\s*[a-zA-Z]+)?)\.?\s*(?:New M-PESA balance is Ksh\s*([\d,]+(?:\.\d+)?))?""".toRegex()
    private val tillRegex = """(?i)^([A-Z0-9]+)\s+(?:confirmed\.?\s*)?Ksh\s*([\d,]+(?:\.\d+)?)\s+paid to\s+(.*?)\s+on\s+(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\s+at\s+(\d{1,2}:\d{2}(?:\s*[a-zA-Z]+)?)\.?\s*(?:New M-PESA balance is Ksh\s*([\d,]+(?:\.\d+)?))?""".toRegex()
    private val withdrawRegex = """(?i)^([A-Z0-9]+)\s+(?:confirmed\.?\s*)?You have withdrawn Ksh\s*([\d,]+(?:\.\d+)?)\s+from\s+(.*?)\s+on\s+(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\s+at\s+(\d{1,2}:\d{2}(?:\s*[a-zA-Z]+)?)\.?\s*(?:New M-PESA balance is Ksh\s*([\d,]+(?:\.\d+)?))?""".toRegex()
    private val airtimeRegex = """(?i)^([A-Z0-9]+)\s+(?:confirmed\.?\s*)?You bought Ksh\s*([\d,]+(?:\.\d+)?)\s+of airtime on\s+(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\s+at\s+(\d{1,2}:\d{2}(?:\s*[a-zA-Z]+)?)\.?\s*(?:New M-PESA balance is Ksh\s*([\d,]+(?:\.\d+)?))?""".toRegex()

    private val inputDateFmt = SimpleDateFormat("d/M/yy", Locale.US)
    private val outputDateFmt = SimpleDateFormat("yyyy-MM-dd", Locale.US)

    private val inputTimeFmt = SimpleDateFormat("h:mm a", Locale.US)
    private val outputTimeFmt = SimpleDateFormat("HH:mm:ss", Locale.US)

    fun parseMessage(body: String): Transaction? {
        val cleanBody = body.replace("\n", " ").replace(Regex("\\s+"), " ").trim()

        return parseReceived(cleanBody)
            ?: parseSent(cleanBody)
            ?: parsePaybill(cleanBody)
            ?: parseTill(cleanBody)
            ?: parseWithdraw(cleanBody)
            ?: parseAirtime(cleanBody)
    }

    private fun parseAmount(amountStr: String): Double {
        // Defensive: strip thousands separators AND any stray trailing period
        // (sentence-final punctuation like "4,155.79.") before parsing.
        return amountStr.replace(",", "").trimEnd('.').toDoubleOrNull() ?: 0.0
    }

    // Real M-Pesa messages commonly read "...paid to DOREEN KATHURE. on 1/7/26..." --
    // the lazy (.*?) name capture in each regex includes that trailing period
    // since it's part of "name." rather than the "on"/"for account" delimiter.
    // Strip it so counterparty names come out clean (e.g. for SyncPayload.kt's
    // counterparty passthrough and the on-device transaction list).
    private fun cleanName(name: String): String = name.trim().trimEnd('.').trim()

    private fun parseDate(dateStr: String): String {
        return try {
            val date = inputDateFmt.parse(dateStr)
            if (date != null) outputDateFmt.format(date) else dateStr
        } catch (e: Exception) {
            dateStr
        }
    }

    private fun parseTime(timeStr: String): String {
        return try {
            val time = inputTimeFmt.parse(timeStr)
            if (time != null) outputTimeFmt.format(time) else timeStr
        } catch (e: Exception) {
            timeStr
        }
    }

    private fun parseReceived(body: String): Transaction? {
        val match = receivedRegex.find(body) ?: return null
        val (receipt, amount, senderRaw, date, time, balance) = match.destructured
        val sender = cleanName(senderRaw)
        return Transaction(
            receiptNo = receipt,
            date = parseDate(date),
            time = parseTime(time),
            details = "Received Ksh$amount from $sender",
            status = "Completed",
            paidIn = parseAmount(amount),
            withdrawn = 0.0,
            balance = parseAmount(balance),
            category = "Income"
        )
    }

    private fun parseSent(body: String): Transaction? {
        val match = sentRegex.find(body) ?: return null
        val (receipt, amount, receiverRaw, date, time, balance) = match.destructured
        val receiver = cleanName(receiverRaw)
        return Transaction(
            receiptNo = receipt,
            date = parseDate(date),
            time = parseTime(time),
            details = "Sent Ksh$amount to $receiver",
            status = "Completed",
            paidIn = 0.0,
            withdrawn = parseAmount(amount),
            balance = parseAmount(balance),
            category = "Transfer"
        )
    }

    private fun parsePaybill(body: String): Transaction? {
        val match = paybillRegex.find(body) ?: return null
        val (receipt, amount, receiverRaw, accountRaw, date, time, balance) = match.destructured
        val receiver = cleanName(receiverRaw)
        val account = accountRaw.trim().trimEnd('.').trim()
        return Transaction(
            receiptNo = receipt,
            date = parseDate(date),
            time = parseTime(time),
            details = "Paid Ksh$amount to $receiver for account $account",
            status = "Completed",
            paidIn = 0.0,
            withdrawn = parseAmount(amount),
            balance = parseAmount(balance),
            category = "Bills"
        )
    }

    private fun parseTill(body: String): Transaction? {
        val match = tillRegex.find(body) ?: return null
        val (receipt, amount, receiverRaw, date, time, balance) = match.destructured
        val receiver = cleanName(receiverRaw)
        return Transaction(
            receiptNo = receipt,
            date = parseDate(date),
            time = parseTime(time),
            details = "Paid Ksh$amount to $receiver",
            status = "Completed",
            paidIn = 0.0,
            withdrawn = parseAmount(amount),
            balance = parseAmount(balance),
            category = "Shopping"
        )
    }

    private fun parseWithdraw(body: String): Transaction? {
        val match = withdrawRegex.find(body) ?: return null
        val (receipt, amount, agentRaw, date, time, balance) = match.destructured
        val agent = cleanName(agentRaw)
        return Transaction(
            receiptNo = receipt,
            date = parseDate(date),
            time = parseTime(time),
            details = "Withdrawn Ksh$amount from $agent",
            status = "Completed",
            paidIn = 0.0,
            withdrawn = parseAmount(amount),
            balance = parseAmount(balance),
            category = "Withdrawal"
        )
    }

    private fun parseAirtime(body: String): Transaction? {
        val match = airtimeRegex.find(body) ?: return null
        val (receipt, amount, date, time, balance) = match.destructured
        return Transaction(
            receiptNo = receipt,
            date = parseDate(date),
            time = parseTime(time),
            details = "Bought Ksh$amount of airtime",
            status = "Completed",
            paidIn = 0.0,
            withdrawn = parseAmount(amount),
            balance = parseAmount(balance),
            category = "Airtime"
        )
    }
}
