package ai.monid.freetools

import ai.monid.freetools.data.ErrorKind
import ai.monid.freetools.data.MonidErrorMapper
import java.io.IOException
import java.net.SocketTimeoutException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** AC-7: every error branch yields a user message + next step and never a raw stack trace. */
class MonidErrorMapperTest {

    @Test
    fun status_429_is_quota_with_limit_and_next_step() {
        val e = MonidErrorMapper.mapStatus(429, "RATE_LIMITED", "Too many requests for this endpoint", "30/min, 500/day per workspace.")
        assertEquals(ErrorKind.QUOTA, e.kind)
        assertEquals("Batas gratis tercapai", e.title)
        assertTrue("message keeps the server text: ${e.message}", e.message.contains("Too many requests"))
        assertTrue("message names the limit: ${e.message}", e.message.contains("30/min, 500/day per workspace."))
        assertTrue("next step tells the user what to do: ${e.nextStep}", e.nextStep.contains("Tunggu"))
        assertTrue(e.nextStep.contains("tool lain"))
    }

    @Test
    fun status_402_is_paid_endpoint_blocked() {
        val e = MonidErrorMapper.mapStatus(402, "INSUFFICIENT_BALANCE", "Payment required")
        assertEquals(ErrorKind.PAID, e.kind)
        assertEquals("Endpoint berbayar diblokir", e.title)
        assertTrue(e.message.contains("maxCost 0"))
        assertTrue(e.nextStep.contains("gratis"))
    }

    @Test
    fun status_401_points_to_settings() {
        val e = MonidErrorMapper.mapStatus(401, "UNAUTHENTICATED", "Unauthorized")
        assertEquals(ErrorKind.AUTH, e.kind)
        assertEquals("API key tidak valid — buka Settings", e.title)
        assertTrue(e.nextStep.contains("Settings"))
        assertTrue(e.message.contains("Unauthorized"))
    }

    @Test
    fun status_403_points_to_settings() {
        val e = MonidErrorMapper.mapStatus(403, "FORBIDDEN", "Forbidden")
        assertEquals(ErrorKind.AUTH, e.kind)
        assertEquals("API key tidak valid — buka Settings", e.title)
    }

    @Test
    fun timeout_message_and_next_step() {
        val e = MonidErrorMapper.mapException(SocketTimeoutException("timeout"))
        assertEquals(ErrorKind.TIMEOUT, e.kind)
        assertEquals("Waktu habis", e.title)
        assertTrue(e.nextStep.contains("koneksi"))
    }

    @Test
    fun network_error_message_and_next_step() {
        val e = MonidErrorMapper.mapException(IOException("connection refused"))
        assertEquals(ErrorKind.NETWORK, e.kind)
        assertEquals("Periksa koneksi", e.title)
        assertTrue(e.nextStep.contains("koneksi"))
    }

    @Test
    fun unknown_error_keeps_provider_message_only() {
        val e = MonidErrorMapper.mapStatus(400, "BAD_REQUEST", "Kata kunci wajib diisi")
        assertEquals(ErrorKind.UNKNOWN, e.kind)
        assertEquals("Terjadi kesalahan", e.title)
        assertEquals("Kata kunci wajib diisi", e.message)
        assertTrue(e.nextStep.isNotBlank())
    }

    @Test
    fun message_patterns_trigger_quota_even_on_other_statuses() {
        val e = MonidErrorMapper.mapStatus(400, null, "Daily quota exceeded for this tool")
        assertEquals(ErrorKind.QUOTA, e.kind)

        val e2 = MonidErrorMapper.mapStatus(400, "LIMIT_REACHED", "limit reached")
        assertEquals(ErrorKind.QUOTA, e2.kind)

        val e3 = MonidErrorMapper.mapStatus(400, null, "rate limit")
        assertEquals(ErrorKind.QUOTA, e3.kind)
    }

    @Test
    fun no_stack_trace_reaches_the_ui() {
        val raw = "java.lang.IllegalStateException: boom\n\tat ai.monid.freetools.Foo.bar(Foo.kt:12)\n\tat android.os.Handler.dispatch(Handler.java:100)"
        val mapped = MonidErrorMapper.mapException(RuntimeException(raw))
        assertFalse(mapped.message.contains("\tat "))
        assertFalse(mapped.message.contains("java.lang."))
        assertFalse(mapped.title.contains("Exception"))

        val sanitized = MonidErrorMapper.sanitize(raw)
        assertFalse(sanitized.contains("at ai.monid.freetools.Foo.bar"))
        assertTrue(sanitized.length <= 300)

        val fromStatus = MonidErrorMapper.mapStatus(500, null, raw)
        assertFalse(fromStatus.message.contains("java.lang."))
        assertFalse(fromStatus.nextStep.contains("\tat "))
    }

    @Test
    fun unknown_throwable_uses_sanitized_message_not_class_name_only() {
        val e = MonidErrorMapper.mapException(IllegalArgumentException("Nilai tidak valid"))
        assertEquals(ErrorKind.UNKNOWN, e.kind)
        assertEquals("Nilai tidak valid", e.message)
    }

    @Test
    fun message_from_json_extracts_provider_error() {
        assertEquals(
            "quota exceeded",
            MonidErrorMapper.messageFromJson(kotlinx.serialization.json.Json.parseToJsonElement("""{"message":"quota exceeded"}""")),
        )
        assertEquals(
            "plain error",
            MonidErrorMapper.messageFromJson(kotlinx.serialization.json.JsonPrimitive("plain error")),
        )
        assertEquals(null, MonidErrorMapper.messageFromJson(kotlinx.serialization.json.JsonNull))
    }
}
