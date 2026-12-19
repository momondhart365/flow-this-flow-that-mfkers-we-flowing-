package ai.monid.freetools

import ai.monid.freetools.data.CatalogRepository
import ai.monid.freetools.data.ErrorKind
import ai.monid.freetools.data.InMemorySettingsStore
import ai.monid.freetools.data.KeyProvider
import ai.monid.freetools.data.KeySource
import ai.monid.freetools.data.MonidClient
import ai.monid.freetools.data.RunRepository
import ai.monid.freetools.data.SettingsRepository
import ai.monid.freetools.data.ToolCatalog
import ai.monid.freetools.data.WalletRepository
import ai.monid.freetools.ui.HistoryViewModel
import ai.monid.freetools.ui.SettingsViewModel
import ai.monid.freetools.ui.ToolFormViewModel
import ai.monid.freetools.ui.ToolListViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** AC-12: UI behaviour through the ViewModels — search filter, provider chip, form→run states, wallet, copy text. */
@OptIn(ExperimentalCoroutinesApi::class)
class ViewModelTest {

    private lateinit var server: MockWebServer
    private lateinit var client: MonidClient

    @Before
    fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher())
        server = MockWebServer()
        server.start()
        client = MonidClient(
            keyProvider = KeyProvider("embedded-key-abcd"),
            baseUrl = server.url("/").toString(),
            configureHttp = { it.retryOnConnectionFailure(false) },
        )
    }

    @After
    fun tearDown() {
        server.shutdown()
        Dispatchers.resetMain()
    }

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    // ------------------------------------------------------------ tool list

    @Test
    fun search_filter_matches_name_endpoint_provider_and_description() {
        val all = ToolCatalog.tools

        val tvl = ToolListViewModel.filter(all, "tvl", null)
        assertTrue(tvl.any { it.provider == "defillama" && it.endpoint == "/free/tvl/{protocol}" })
        assertEquals("only defillama endpoints mention TVL", tvl.size, tvl.count { it.provider == "defillama" })

        val transcript = ToolListViewModel.filter(all, "TRANSCRIPT", null)
        assertTrue(transcript.any { it.endpoint == "/free/youtube/transcript" })
        assertTrue(transcript.any { it.endpoint == "/free/tiktok/transcript" })

        val byProviderName = ToolListViewModel.filter(all, "defillama", null)
        assertEquals(29, byProviderName.size)

        val byDescription = ToolListViewModel.filter(all, "stablecoin", null)
        assertTrue(byDescription.any { it.endpoint == "/free/stablecoins" })

        assertTrue(ToolListViewModel.filter(all, "zzzz-tidak-ada", null).isEmpty())
        assertTrue(ToolListViewModel.filter(all, "   ", null).size == all.size)
    }

    @Test
    fun provider_chip_filter_limits_to_one_provider() = runBlocking {
        val vm = ToolListViewModel(CatalogRepository(client.api), WalletRepository(client.api))
        val all = vm.tools.first()
        assertEquals(56, all.size)

        vm.onProviderSelect("tinyfish")
        assertEquals(listOf("/free/fetch", "/free/search"), vm.tools.first().map { it.endpoint })

        vm.onProviderSelect("sft")
        assertEquals(25, vm.tools.first().size)

        vm.onProviderSelect("defillama")
        assertEquals(29, vm.tools.first().size)

        vm.onProviderSelect(null)
        vm.onQueryChange("youtube")
        assertTrue(vm.tools.first().all { it.provider != "tinyfish" || it.description.contains("web") })
        assertTrue(vm.tools.first().any { it.endpoint == "/free/youtube/transcript" })
    }

    @Test
    fun wallet_balance_is_shown_in_the_pill() = runBlocking {
        server.enqueue(json("""{"balance":{"value":12.34,"currency":"USD"},"held":{"value":0.0,"currency":"USD"},"topup":{}}"""))
        val vm = ToolListViewModel(CatalogRepository(client.api), WalletRepository(client.api))
        vm.loadWallet()
        val wallet = vm.wallet.first { !it.loading && it.balanceText != null }
        assertEquals("Saldo $12.34", wallet.balanceText)
        assertTrue(wallet.error == null)
        assertTrue(server.takeRequest().path!!.startsWith("/v1/wallet/balance"))
    }

    @Test
    fun wallet_failure_shows_an_error_state() = runBlocking {
        server.enqueue(json("""{"code":401,"message":"Unauthorized","errorCode":"UNAUTHENTICATED"}""", 401))
        val vm = ToolListViewModel(CatalogRepository(client.api), WalletRepository(client.api))
        vm.loadWallet()
        val wallet = vm.wallet.first { !it.loading && it.error != null }
        assertEquals("API key tidak valid — buka Settings", wallet.error)
    }

    @Test
    fun refresh_all_updates_quota_from_live_catalog() = runBlocking {
        server.enqueue(
            json(
                """{"total":1,"items":[{"provider":"tinyfish","endpoint":"/free/search",
                    "displayName":"TinyFish Web Search (free)","offer":{"label":"Free tier","limits":"live quota text"},"tags":["free"]}]}""",
            ),
        )
        server.enqueue(json("""{"balance":{"value":1.0,"currency":"USD"},"held":{"value":0.0,"currency":"USD"}}"""))
        val vm = ToolListViewModel(CatalogRepository(client.api), WalletRepository(client.api))
        vm.refreshAll()
        val tools = vm.tools.first { list -> list.any { it.quota == "live quota text" } }
        assertEquals("live quota text", tools.first { it.endpoint == "/free/search" && it.provider == "tinyfish" }.quota)
        val wallet = vm.wallet.first { it.balanceText != null }
        assertEquals("Saldo $1.00", wallet.balanceText)
    }

    // ------------------------------------------------------------ tool form

    private val tvlSpec = ToolCatalog.tools.first { it.provider == "defillama" && it.endpoint == "/free/tvl/{protocol}" }

    private val inspectBody = """
        {"provider":"defillama","endpoint":"/free/tvl/{protocol}","offer":{"label":"Free tier","limits":"30/min, 500/day per workspace."},
         "input":{"pathParams":{"type":"object","properties":{"protocol":{"type":"string","examples":["uniswap"]}},"required":["protocol"]}}}
    """.trimIndent()

    private val runBody = """
        {"runId":"01JGX","status":"COMPLETED","provider":"defillama","endpoint":"/free/tvl/{protocol}",
         "output":{"tvl":123456.78},"providerResponse":{"httpStatus":200},"cost":{"value":0,"currency":"USD"}}
    """.trimIndent()

    @Test
    fun form_run_success_state_and_copy_text() = runBlocking {
        server.enqueue(json(inspectBody))
        server.enqueue(json(runBody))

        val store = InMemorySettingsStore()
        val vm = ToolFormViewModel(tvlSpec, RunRepository(client.api, store, clock = { 1_700_000_000_000L }))

        val ready = vm.state.first { !it.loadingSchema }
        assertTrue(ready.schemaFromInspect)
        assertEquals(listOf("protocol"), ready.fields.map { it.name })
        assertTrue(ready.fields.first().required)

        vm.onValueChange("protocol", "uniswap")
        assertEquals("uniswap", vm.state.value.values["protocol"])

        vm.run()
        val done = vm.state.first { !it.running && it.result != null }
        assertFalse(done.running)
        assertTrue(done.error == null)
        val result = done.result!!
        // the ResultCard copies exactly result.outputText (copy text)
        assertTrue(result.outputText.contains("\"tvl\": 123456.78"))
        assertEquals("protocol=uniswap", result.inputSummary)
        assertEquals("/free/tvl/uniswap", result.endpoint)
        assertEquals(0.0, result.costUsd, 0.0)
        assertEquals("COMPLETED", result.status)
        assertEquals(1, store.currentHistory().size)
        assertEquals(result.id, store.currentHistory().first().id)
    }

    @Test
    fun form_run_quota_error_state() = runBlocking {
        server.enqueue(json(inspectBody))
        server.enqueue(json("""{"code":429,"message":"Too many requests: quota exceeded","errorCode":"RATE_LIMITED"}""", 429))

        val vm = ToolFormViewModel(tvlSpec, RunRepository(client.api, InMemorySettingsStore()))
        vm.state.first { !it.loadingSchema }
        vm.onValueChange("protocol", "uniswap")
        vm.run()
        val failed = vm.state.first { !it.running && it.error != null }
        assertTrue(failed.result == null)
        assertEquals(ErrorKind.QUOTA, failed.error!!.kind)
        assertTrue(failed.error!!.message.contains("quota exceeded"))
        assertTrue(failed.error!!.nextStep.contains("Tunggu"))

        vm.dismissError()
        assertEquals(null, vm.state.value.error)
    }

    @Test
    fun form_run_validation_errors_show_on_fields_without_network_call() = runBlocking {
        server.enqueue(json(inspectBody))
        val vm = ToolFormViewModel(tvlSpec, RunRepository(client.api, InMemorySettingsStore()))
        vm.state.first { !it.loadingSchema }
        assertEquals(1, server.requestCount) // only inspect so far

        vm.run()
        val invalid = vm.state.first { !it.running && it.errors.isNotEmpty() }
        assertEquals("Wajib diisi", invalid.errors["protocol"])
        assertEquals(1, server.requestCount) // no /v1/run call
    }

    @Test
    fun form_falls_back_to_bundled_fields_when_inspect_fails() = runBlocking {
        server.enqueue(json("""{"code":500,"message":"boom"}""", 500))
        val vm = ToolFormViewModel(tvlSpec, RunRepository(client.api, InMemorySettingsStore()))
        val ready = vm.state.first { !it.loadingSchema }
        assertFalse(ready.schemaFromInspect)
        assertEquals(listOf("protocol"), ready.fields.map { it.name })
        assertTrue(ready.fields.first().required)
    }

    // ------------------------------------------------------------ settings

    @Test
    fun settings_override_saves_clears_and_reports_source() = runBlocking {
        val store = InMemorySettingsStore()
        val keyProvider = KeyProvider("embedded-key-abcd")
        val repo = SettingsRepository(store, "embedded-key-abcd")
        val vm = SettingsViewModel(repo, keyProvider)

        var state = vm.state.first()
        assertFalse(state.overrideActive)
        assertTrue(state.embeddedPresent)
        assertEquals(KeySource.EMBEDDED, state.source)
        assertEquals("••••••abcd", state.effectiveMasked)

        vm.onInputChange("override-key-wxyz")
        vm.save()
        state = vm.state.first { it.overrideActive }
        assertEquals(KeySource.OVERRIDE, state.source)
        assertEquals("override-key-wxyz", keyProvider.currentKey())
        assertEquals("••••••wxyz", state.effectiveMasked)
        assertNotNull(state.savedMessage)

        vm.resetToEmbedded()
        state = vm.state.first { !it.overrideActive }
        assertEquals(KeySource.EMBEDDED, state.source)
        assertEquals("embedded-key-abcd", keyProvider.currentKey())
    }

    @Test
    fun settings_rejects_blank_save() = runBlocking {
        val store = InMemorySettingsStore()
        val keyProvider = KeyProvider("")
        val vm = SettingsViewModel(SettingsRepository(store, ""), keyProvider)
        vm.onInputChange("   ")
        vm.save()
        val state = vm.state.first { it.savedMessage != null }
        assertFalse(state.overrideActive)
        assertEquals(KeySource.NONE, state.source)
        assertEquals("", keyProvider.currentKey())
    }

    // ------------------------------------------------------------ history

    @Test
    fun history_view_model_emits_saved_runs_and_clears() = runBlocking {
        val store = InMemorySettingsStore()
        val vm = HistoryViewModel(SettingsRepository(store, ""))
        assertEquals(0, vm.history.value.size)

        val record = ai.monid.freetools.model.RunRecord(
            id = "run-1", provider = "tinyfish", endpoint = "/free/search",
            displayName = "TinyFish Web Search (free)", inputSummary = "query=x",
            outputText = "{\"ok\":true}", status = "COMPLETED", createdAt = 1L,
        )
        store.addRun(record)
        val history = vm.history.first { it.isNotEmpty() }
        assertEquals("run-1", history.first().id)

        vm.clearHistory()
        val cleared = vm.history.first { it.isEmpty() }
        assertTrue(cleared.isEmpty())
    }
}
