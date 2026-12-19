package ai.monid.freetools.data

import ai.monid.freetools.model.RunRecord
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.serialization.builtins.ListSerializer

/** Persistent app state: the API-key override and the run history. */
interface SettingsStore {
    val apiKeyOverride: Flow<String?>
    val history: Flow<List<RunRecord>>
    suspend fun setApiKeyOverride(value: String?)
    suspend fun addRun(record: RunRecord): List<RunRecord>
    suspend fun clearHistory()
}

/** Shared history policy: newest first, capped at [MAX_HISTORY]. */
object HistoryPolicy {
    const val MAX_HISTORY = 50

    fun append(existing: List<RunRecord>, record: RunRecord): List<RunRecord> =
        (listOf(record) + existing.filterNot { it.id == record.id }).take(MAX_HISTORY)
}

/** DataStore-backed implementation used by the app. */
class DataStoreSettingsStore(private val dataStore: DataStore<Preferences>) : SettingsStore {
    private val keyOverride = stringPreferencesKey("api_key_override")
    private val historyJson = stringPreferencesKey("history_json")
    private val historySerializer = ListSerializer(RunRecord.serializer())

    override val apiKeyOverride: Flow<String?> =
        dataStore.data.map { prefs -> prefs[keyOverride]?.takeIf { it.isNotBlank() } }

    override val history: Flow<List<RunRecord>> = dataStore.data.map { prefs ->
        decodeHistory(prefs[historyJson])
    }

    override suspend fun setApiKeyOverride(value: String?) {
        dataStore.edit { prefs ->
            if (value.isNullOrBlank()) prefs.remove(keyOverride) else prefs[keyOverride] = value.trim()
        }
    }

    override suspend fun addRun(record: RunRecord): List<RunRecord> {
        var updated: List<RunRecord> = emptyList()
        dataStore.edit { prefs ->
            updated = HistoryPolicy.append(decodeHistory(prefs[historyJson]), record)
            prefs[historyJson] = MonidJson.encodeToString(historySerializer, updated)
        }
        return updated
    }

    override suspend fun clearHistory() {
        dataStore.edit { prefs -> prefs.remove(historyJson) }
    }

    private fun decodeHistory(raw: String?): List<RunRecord> {
        if (raw.isNullOrBlank()) return emptyList()
        return runCatching { MonidJson.decodeFromString(historySerializer, raw) }.getOrDefault(emptyList())
    }
}

/** In-memory implementation for unit tests and previews. */
class InMemorySettingsStore(
    initialKeyOverride: String? = null,
    initialHistory: List<RunRecord> = emptyList(),
) : SettingsStore {
    private val keyFlow = MutableStateFlow(initialKeyOverride?.takeIf { it.isNotBlank() })
    private val historyFlow = MutableStateFlow(initialHistory.take(HistoryPolicy.MAX_HISTORY))

    override val apiKeyOverride: Flow<String?> = keyFlow
    override val history: Flow<List<RunRecord>> = historyFlow

    override suspend fun setApiKeyOverride(value: String?) {
        keyFlow.value = value?.takeIf { it.isNotBlank() }?.trim()
    }

    override suspend fun addRun(record: RunRecord): List<RunRecord> {
        val updated = HistoryPolicy.append(historyFlow.value, record)
        historyFlow.value = updated
        return updated
    }

    override suspend fun clearHistory() {
        historyFlow.value = emptyList()
    }

    suspend fun currentKeyOverride(): String? = keyFlow.first()
    suspend fun currentHistory(): List<RunRecord> = historyFlow.first()
}
