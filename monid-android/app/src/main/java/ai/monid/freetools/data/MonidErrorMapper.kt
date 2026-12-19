package ai.monid.freetools.data

import java.io.IOException
import java.net.SocketTimeoutException
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject

enum class ErrorKind { QUOTA, PAID, AUTH, TIMEOUT, NETWORK, UNKNOWN }

/** A user-presentable error: never contains a raw stack trace. */
data class MappedError(
    val kind: ErrorKind,
    val title: String,
    val message: String,
    val nextStep: String,
)

/**
 * Defensive error mapper (Q2: no live probing). Keys on HTTP status 429/402/401/403 plus
 * message patterns (`quota`, `limit`, `rate`), and always falls back to the raw server message.
 */
object MonidErrorMapper {

    private val QUOTA_RE = Regex("quota|rate[ _-]?limit|limit[ _-]?(reached|exceeded)|too many requests|batas", RegexOption.IGNORE_CASE)
    private val AUTH_RE = Regex("unauthori[sz]ed|invalid api key|api key|forbidden|unauthenticated", RegexOption.IGNORE_CASE)

    fun mapStatus(
        status: Int?,
        errorCode: String? = null,
        serverMessage: String? = null,
        quotaHint: String? = null,
    ): MappedError {
        val message = serverMessage?.let { sanitize(it) }
        val haystack = listOfNotNull(errorCode, message).joinToString(" ")

        if (status == 429 || QUOTA_RE.containsMatchIn(haystack)) {
            val details = message?.takeIf { it.isNotBlank() } ?: "Kuota gratis tool ini sudah habis untuk saat ini."
            val limitText = quotaHint?.takeIf { it.isNotBlank() }?.let { " Batas tool ini: $it" } ?: ""
            return MappedError(
                kind = ErrorKind.QUOTA,
                title = "Batas gratis tercapai",
                message = details + limitText,
                nextStep = "Tunggu sesuai batas" + (if (limitText.isNotEmpty()) "" else "") + ", atau coba tool lain.",
            )
        }
        if (status == 402) {
            return MappedError(
                kind = ErrorKind.PAID,
                title = "Endpoint berbayar diblokir",
                message = "Aplikasi ini hanya menjalankan tool gratis (maxCost 0); server meminta pembayaran.",
                nextStep = "Pilih tool gratis lain — saldo Monid tidak dipakai di sini.",
            )
        }
        if (status == 401 || status == 403 || (status != null && status in 400..499 && AUTH_RE.containsMatchIn(haystack) && status != 400)) {
            return MappedError(
                kind = ErrorKind.AUTH,
                title = "API key tidak valid — buka Settings",
                message = message?.takeIf { it.isNotBlank() } ?: "Server menolak kunci API.",
                nextStep = "Buka Settings, simpan kunci API yang benar, lalu coba lagi.",
            )
        }
        if (status != null && status >= 500) {
            return MappedError(
                kind = ErrorKind.UNKNOWN,
                title = "Server sedang bermasalah",
                message = message?.takeIf { it.isNotBlank() } ?: "Server mengembalikan kesalahan internal.",
                nextStep = "Coba lagi beberapa saat lagi.",
            )
        }
        return unknown(message)
    }

    fun mapException(t: Throwable, quotaHint: String? = null): MappedError = when (t) {
        is SocketTimeoutException -> timeout()
        is IOException -> network()
        else -> {
            val serverMessage = (t as? retrofit2.HttpException)?.let { extractMessage(it) }
            if (serverMessage != null) {
                mapStatus(t.code(), null, serverMessage, quotaHint)
            } else {
                val msg = sanitize(t.message ?: t::class.simpleName ?: "")
                unknown(msg.ifBlank { null })
            }
        }
    }

    fun timeout(): MappedError = MappedError(
        kind = ErrorKind.TIMEOUT,
        title = "Waktu habis",
        message = "Permintaan melebihi batas waktu server.",
        nextStep = "Periksa koneksi lalu coba lagi.",
    )

    fun network(): MappedError = MappedError(
        kind = ErrorKind.NETWORK,
        title = "Periksa koneksi",
        message = "Tidak bisa menghubungi api.monid.ai.",
        nextStep = "Periksa koneksi internet lalu coba lagi.",
    )

    fun unknown(serverMessage: String? = null): MappedError = MappedError(
        kind = ErrorKind.UNKNOWN,
        title = "Terjadi kesalahan",
        message = serverMessage?.takeIf { it.isNotBlank() } ?: "Server mengembalikan kesalahan yang tidak dikenal.",
        nextStep = "Coba lagi beberapa saat lagi.",
    )

    /** Extracts `{code, message, errorCode}` from a Retrofit HttpException body, if present. */
    fun extractMessage(e: retrofit2.HttpException): String? = runCatching {
        e.response()?.errorBody()?.string()?.let { body ->
            runCatching {
                val dto = MonidJson.decodeFromString(ApiErrorDto.serializer(), body)
                dto.message?.takeIf { it.isNotBlank() } ?: dto.errorCode
            }.getOrNull() ?: body.take(300)
        }
    }.getOrNull()

    /** Extracts a provider message from a JSON error element (providerResponse.error / error). */
    fun messageFromJson(element: JsonElement?): String? {
        if (element == null || element is JsonNull) return null
        val prim = element as? JsonPrimitive
        if (prim != null) return prim.content.takeIf { it.isNotBlank() }
        return runCatching {
            val obj = element.jsonObject
            (obj["message"] ?: obj["error"] ?: obj["error_message"] ?: obj["detail"])
                ?.let { (it as? JsonPrimitive)?.content ?: it.toString() }
                ?: element.toString()
        }.getOrNull()
    }

    /** Strips stack-frame lines and caps the length so no raw stack trace reaches the UI. */
    fun sanitize(text: String): String {
        val kept = text.lineSequence()
            .map { it.trim() }
            .filter { it.isNotEmpty() && !it.startsWith("at ") && !it.startsWith("... ") && !it.contains("java.lang.") }
            .take(3)
            .joinToString(" ")
        return kept.take(300)
    }
}
