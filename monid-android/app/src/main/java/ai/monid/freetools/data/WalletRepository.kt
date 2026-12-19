package ai.monid.freetools.data

import ai.monid.freetools.model.RunRecord
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.withContext

/** Wallet snapshot as shown in the top-bar pill. */
data class WalletBalance(
    val value: Double,
    val currency: String,
    val held: Double,
)

/** Loads `GET /v1/wallet/balance`. */
class WalletRepository(private val api: MonidApi) {
    suspend fun load(): Result<WalletBalance> = runCatching {
        withContext(Dispatchers.IO) {
            val resp = api.balance()
            WalletBalance(resp.balance.value, resp.balance.currency, resp.held?.value ?: 0.0)
        }
    }

    fun mapError(t: Throwable): MappedError = MonidErrorMapper.mapException(t)
}

/** Settings: the key override plus the persisted history. */
class SettingsRepository(
    private val store: SettingsStore,
    val embeddedKey: String,
) {
    val keyOverride: Flow<String?> = store.apiKeyOverride
    val history: Flow<List<RunRecord>> = store.history

    suspend fun saveOverride(value: String?) = store.setApiKeyOverride(value)
    suspend fun clearHistory() = store.clearHistory()

    fun effectiveKey(override: String?): String =
        override?.takeIf { it.isNotBlank() }?.trim() ?: embeddedKey

    fun mask(key: String): String = KeyProvider.mask(key)
}
