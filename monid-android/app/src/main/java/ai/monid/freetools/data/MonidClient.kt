package ai.monid.freetools.data

import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.logging.HttpLoggingInterceptor
import retrofit2.Retrofit
import com.jakewharton.retrofit2.converter.kotlinx.serialization.asConverterFactory

/** Where the effective API key comes from. */
enum class KeySource { OVERRIDE, EMBEDDED, NONE }

/**
 * Holds the effective Monid key: the Settings override wins over the embedded BuildConfig key.
 * The key is never logged and never persisted anywhere except the DataStore override.
 */
class KeyProvider(
    embeddedKey: String,
    initialOverride: String? = null,
) {
    private val embedded: String = embeddedKey
    private val overrideRef = AtomicReference<String?>(initialOverride?.takeIf { it.isNotBlank() })

    fun setOverride(value: String?) {
        overrideRef.set(value?.takeIf { it.isNotBlank() }?.trim())
    }

    fun override(): String? = overrideRef.get()

    fun currentKey(): String = overrideRef.get() ?: embedded

    fun source(): KeySource = when {
        overrideRef.get() != null -> KeySource.OVERRIDE
        embedded.isNotBlank() -> KeySource.EMBEDDED
        else -> KeySource.NONE
    }

    val hasEmbedded: Boolean get() = embedded.isNotBlank()
    val hasOverride: Boolean get() = overrideRef.get() != null
    val hasKey: Boolean get() = currentKey().isNotBlank()

    companion object {
        /** Never shows the full key: only its last 4 characters. */
        fun mask(key: String): String {
            if (key.isBlank()) return ""
            val tail = if (key.length > 4) key.takeLast(4) else ""
            return "••••••" + tail
        }
    }
}

private class AuthInterceptor(private val keyProvider: KeyProvider) : okhttp3.Interceptor {
    override fun intercept(chain: okhttp3.Interceptor.Chain): okhttp3.Response {
        val builder = chain.request().newBuilder()
            .header("Accept", "application/json")
            .header("User-Agent", "MonidFreeTools/1.0 (Android)")
        val key = keyProvider.currentKey()
        if (key.isNotBlank()) {
            builder.header("Authorization", "Bearer $key")
        }
        return chain.proceed(builder.build())
    }
}

/** Builds the Retrofit client against `https://api.monid.ai/`. */
class MonidClient(
    keyProvider: KeyProvider,
    baseUrl: String = DEFAULT_BASE_URL,
    json: Json = MonidJson,
    configureHttp: (OkHttpClient.Builder) -> Unit = {},
) {
    private val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(90, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .callTimeout(120, TimeUnit.SECONDS)
        .addInterceptor(AuthInterceptor(keyProvider))
        .also { builder ->
            // BASIC only: never logs headers (no Authorization / no key).
            val logging = HttpLoggingInterceptor().apply { level = HttpLoggingInterceptor.Level.BASIC }
            builder.addInterceptor(logging)
            configureHttp(builder)
        }
        .build()

    val api: MonidApi = Retrofit.Builder()
        .baseUrl(baseUrl)
        .client(http)
        .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
        .build()
        .create(MonidApi::class.java)

    companion object {
        const val DEFAULT_BASE_URL: String = "https://api.monid.ai/"
    }
}
