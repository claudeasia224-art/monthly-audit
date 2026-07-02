package com.findash.pro.sms

import com.findash.pro.sync.toSyncPayload
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Test

class MpesaParserTest {

    // Real message reported by the user (till/buy-goods payment), 2026-07-01.
    private val tillMessage = "UG1EN9K2RX Confirmed. Ksh60.00 paid to DOREEN  KATHURE. on 1/7/26 at 7:28 PM." +
        "New M-PESA balance is Ksh4,155.79. Transaction cost, Ksh0.00. " +
        "Amount you can transact within the day is 496,721.00. Download My OneApp on https://saf.cx/lPKcC"

    @Test
    fun `till payment parses receipt, amount, date, time, balance, and clean counterparty`() {
        val tx = MpesaParser.parseMessage(tillMessage)
        assertNotNull("Till payment message should parse", tx)
        tx!!
        assertEquals("UG1EN9K2RX", tx.receiptNo)
        assertEquals(2026, tx.date.substring(0, 4).toInt())
        assertEquals("2026-07-01", tx.date)
        assertEquals("19:28:00", tx.time)
        assertEquals(0.0, tx.paidIn, 0.001)
        assertEquals(60.0, tx.withdrawn, 0.001)
        assertEquals(4155.79, tx.balance, 0.001)
        // Trailing period from "KATHURE. on" must not leak into the name.
        assertEquals("Paid Ksh60.00 to DOREEN KATHURE", tx.details)
    }

    @Test
    fun `till payment maps to canonical desktop sync payload`() {
        val tx = MpesaParser.parseMessage(tillMessage)!!
        val payload = tx.toSyncPayload()
        assertEquals("UG1EN9K2RX", payload.receipt)
        assertEquals("2026-07-01", payload.date)
        assertEquals("2026-07", payload.month)
        assertEquals("money_out", payload.flow)
        assertEquals(60.0, payload.amount, 0.001)
        assertEquals("DOREEN KATHURE", payload.counterparty)
        assertEquals("sms", payload.source)
    }

    @Test
    fun `received message parses as money_in`() {
        val msg = "QGH7XYZ12 Confirmed. You have received Ksh1,000.00 from JANE MWANGI 0712345678 on 1/7/26 at 9:15 AM New M-PESA balance is Ksh5,155.79."
        val tx = MpesaParser.parseMessage(msg)
        assertNotNull(tx)
        tx!!
        assertEquals(1000.0, tx.paidIn, 0.001)
        val payload = tx.toSyncPayload()
        assertEquals("money_in", payload.flow)
        assertEquals(1000.0, payload.amount, 0.001)
    }

    @Test
    fun `paybill message keeps account number separate from receiver name`() {
        val msg = "RK5T9UVWX Confirmed. Ksh2,500.00 paid to KPLC PREPAID. for account 123456789 on 1/7/26 at 10:00 AM New M-PESA balance is Ksh2,655.79. Transaction cost, Ksh0.00."
        val tx = MpesaParser.parseMessage(msg)
        assertNotNull(tx)
        tx!!
        assertEquals("Paid Ksh2,500.00 to KPLC PREPAID for account 123456789", tx.details)
    }

    @Test
    fun `unrelated message does not parse`() {
        assertEquals(null, MpesaParser.parseMessage("Your OTP is 123456. Do not share it with anyone."))
    }
}
