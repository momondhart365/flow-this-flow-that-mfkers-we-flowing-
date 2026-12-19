package ai.monid.freetools

import ai.monid.freetools.data.DataStoreSettingsStore
import ai.monid.freetools.data.HistoryPolicy
import ai.monid.freetools.model.RunRecord
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import java.io.File
import java.nio.file.Files
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** AC-9: history persists across store/repository recreation, newest first, capped at 50; AC-8 override persists. */
class DataStoreSettingsStoreTest {

    private fun record(index: Int) = RunRecord(
        id = "run-$index",
        provider = "tinyfish",
        endpoint = "/free/search",
        displayName = "TinyFish Web Search (free)",
        inputSummary = "query=demo $index",
        outputText = "{\"index\": $index}",
        status = "COMPLETED",
        costUsd = 0.0,
        createdAt = 1_700_000_000_000L + index,
    )

    private class Session(val file: File) {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val store: DataStoreSettingsStore = DataStoreSettingsStore(
            PreferenceDataStoreFactory.create(scope = scope, produceFile = { file }),
        )

        suspend fun close() {
            scope.cancel()
        }
    }

    @Test
    fun history_persists_across_store_recreation_newest_first_capped_50() = runBlocking {
        val dir = Files.createTempDirectory("monid-ds-history").toFile()
        val file = File(dir, "monid_settings.preferences_pb")

        val first = Session(file)
        for (index in 1..60) first.store.addRun(record(index))
        assertEquals(50, first.store.history.first().size)
        first.close()
        delay(200)

        val second = Session(file)
        val history = second.store.history.first()
        assertEquals(50, history.size)
        assertEquals(1_700_000_000_000L + 60, history.first().createdAt) // newest first
        assertEquals(1_700_000_000_000L + 11, history.last().createdAt) // 50 kept: runs 11..60
        assertEquals("run-60", history.first().id)
        assertEquals("run-11", history.last().id)
        val timestamps = history.map { it.createdAt }
        assertEquals(timestamps.sortedDescending(), timestamps)

        second.store.clearHistory()
        assertEquals(0, second.store.history.first().size)
        second.close()
        delay(200)
    }

    @Test
    fun api_key_override_persists_and_can_be_cleared() = runBlocking {
        val dir = Files.createTempDirectory("monid-ds-key").toFile()
        val file = File(dir, "monid_settings.preferences_pb")

        val first = Session(file)
        assertNull(first.store.apiKeyOverride.first())
        first.store.setApiKeyOverride("  test-override-key  ")
        assertEquals("test-override-key", first.store.apiKeyOverride.first())
        first.close()
        delay(200)

        val second = Session(file)
        assertEquals("test-override-key", second.store.apiKeyOverride.first())
        second.store.setApiKeyOverride(null)
        assertNull(second.store.apiKeyOverride.first())
        second.store.setApiKeyOverride("   ")
        assertNull("blank override is treated as cleared", second.store.apiKeyOverride.first())
        second.close()
        delay(200)
    }

    @Test
    fun history_policy_appends_newest_first_and_caps() {
        val existing = (1..50).map { record(it) }
        val appended = HistoryPolicy.append(existing, record(51))
        assertEquals(50, appended.size)
        assertEquals("run-51", appended.first().id)
        assertEquals("run-49", appended.last().id) // run-51 + runs 1..49 kept; run-50 dropped

        val deduped = HistoryPolicy.append(listOf(record(1), record(2)), record(1))
        assertEquals(listOf("run-1", "run-2"), deduped.map { it.id })
    }
}
