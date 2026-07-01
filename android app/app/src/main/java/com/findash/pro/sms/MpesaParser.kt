package com.findash.pro.sms

import com.findash.pro.data.Transaction
import java.text.SimpleDateFormat
import java.util.Locale

object MpesaParser {

    private val receivedRegex = """^([A-Z0-9]+) confirmed\.\s*You have received Ksh([0-9,.]+) from (.*?) on (\d{1,2}/\d{1,2}/\d{2,4}) at (\d{1,2}:\d{2}\s*[APMa-pm]+)\.\s*New M-PESA balance is Ksh([0-9,.]+)\..*""".toRegex()
    private val sentRegex = """^([A-Z0-9]+) confirmed\.\s*Ksh([0-9,.]+) sent to (.*?) on (\d{1,2}/\d{1,2}/\d{2,4}) at (\d{1,2}:\d{2}\s*[APMa-pm]+)\.\s*New M-PESA balance is Ksh([0-9,.]+)\..*""".toRegex()
    private val paybillRegex = """^([A-Z0-9]+) confirmed\.\s*Ksh([0-9,.]+) paid to (.*?)(?:\.\s*for account|\s+for account) (.*?) on (\d{1,2}/\d{1,2}/\d{2,4}) at (\d{1,2}:\d{2}\s*[APMa-pm]+)\.\s*New M-PESA balance is Ksh([0-9,.]+)\..*""".toRegex()
    private val tillRegex = """^([A-Z0-9]+) confirmed\.\s*Ksh([0-9,.]+) paid to (.*?) on (\d{1,2}/\d{1,2}/\d{2,4}) at (\d{1,2}:\d{2}\s*[APMa-pm]+)\.\s*New M-PESA balance is Ksh([0-9,.]+)\..*""".toRegex()
    private val withdrawRegex = """^([A-Z0-9]+) confirmed\.\s*You have withdrawn Ksh([0-9,.]+) from (.*?) on (\d{1,2}/\d{1,2}/\d{2,4}) at (\d{1,2}:\d{2}\s*[APMa-pm]+)\.\s*New M-PESA balance is Ksh([0-9,.]+)\..*""".toRegex()
    private val airtimeRegex = """^([A-Z0-9]+) confirmed\.\s*You bought Ksh([0-9,.]+) of airtime on (\d{1,2}/\d{1,2}/\d{2,4}) at (\d{1,2}:\d{2}\s*[APMa-pm]+)\.\s*New M-PESA balance is Ksh([0-9,.]+)\..*""".toRegex()

    private val inputDateFmt = SimpleDateFormat("d/M/yy", Locale.US)
    private val outputDateFmt = SimpleDateFormat("yyyy-MM-dd", Locale.US)

    private val inputTimeFmt = SimpleDateFormat("h:mm a", Locale.US)
    private val outputTimeFmt = SimpleDateFormat("HH:mm:ss", Locale.US)

    fun parseMessage(body: String): Transaction? {
        val cleanBody = body.replace("\n", " ").trim()

        return parseReceived(cleanBody)
            ?: parseSent(cleanBody)
            ?: parsePaybill(cleanBody)
            ?: parseTill(cleanBody)
            ?: parseWithdraw(cleanBody)
            ?: parseAirtime(cleanBody)
    }

    private fun parseAmount(amountStr: String): Double {
        return amountStr.replace(",", "").toDoubleOrNull() ?: 0.0
    }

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
        val (receipt, amount, sender, date, time, balance) = match.destructured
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
        val (receipt, amount, receiver, date, time, balance) = match.destructured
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
        val (receipt, amount, receiver, account, date, time, balance) = match.destructured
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
        val (receipt, amount, receiver, date, time, balance) = match.destructured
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
        val (receipt, amount, agent, date, time, balance) = match.destructured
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
