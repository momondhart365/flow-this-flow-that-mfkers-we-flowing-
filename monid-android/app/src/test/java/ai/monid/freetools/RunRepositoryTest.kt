package ai.monid.freetools

import ai.monid.freetools.data.EndpointInputDto
import ai.monid.freetools.data.ErrorKind
import ai.monid.freetools.data.InMemorySettingsStore
import ai.monid.freetools.data.KeyProvider
import ai.monid.freetools.data.KeySource
import ai.monid.freetools.data.MonidClient
import ai.monid.freetools.data.RunOutcome
import ai.monid.freetools.data.RunRepository
import ai.monid.freetools.data.SchemaFormMapper
import ai.monid.freetools.data.SettingsRepository
import ai.monid.freetools.data.ToolCatalog
import ai.monid.freetools.model.ToolSpec
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** AC-3 (maxCost 0), AC-8 (key precedence), AC-9 (history cap/order) — via MockWebServer. */
class RunRepositoryTest {

    private lateinit var server: MockWebServer
    private lateinit var store: InMemorySettingsStore
    private lateinit var keyProvider: KeyProvider
    private lateinit var client: MonidClient
    private lateinit var repo: RunRepository

    private val embeddedKey = "embedded-key-abcd"
    private val overrideKey = "override-key-wxyz"
    private var now = 1_700_000_000_000L

    private val completedBody = """
        {"runId":"01JGX","status":"COMPLETED","provider":"tinyfish","endpoint":"/free/search",
         "output":{"results":[{"title":"A"}]},"providerResponse":{"httpStatus":200},
         "cost":{"value":0,"currency":"USD"}}
    """.trimIndent()

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        keyProvider = KeyProvider(embeddedKey)
        client = MonidClient(
            keyProvider = keyProvider,
            baseUrl = server.url("/").toString(),
            configureHttp = { it.retryOnConnectionFailure(false) },
        )
        store = InMemorySettingsStore()
        repo = RunRepository(client.api, store, clock = { now++ })
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private fun tool(provider: String, endpoint: String): ToolSpec =
        ToolCatalog.tools.first { it.provider == provider && it.endpoint == endpoint }

    private fun valuesFor(tool: ToolSpec): Map<String, String> = when {
        tool.provider == "tinyfish" && tool.endpoint == "/free/search" -> mapOf("query" to "tvl uniswap")
        tool.provider == "defillama" && tool.endpoint == "/free/tvl/{protocol}" -> mapOf("protocol" to "uniswap")
        tool.provider == "sft" && tool.endpoint == "/free/youtube/transcript" -> mapOf("video" to "dQw4w9WgXcQ")
        else -> tool.fallbackFields.associate { it.name to "demo" }
    }

    // ------------------------------------------------------------ AC-3 maxCost

    @Test
    fun run_request_always_sends_numeric_maxCost_zero() = runBlocking {
        val samples = listOf(
            tool("tinyfish", "/free/search"),
            tool("defillama", "/free/tvl/{protocol}"),
            tool("sft", "/free/youtube/transcript"),
        )
        for (sample in samples) {
            server.enqueue(MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(completedBody))
            val fields = SchemaFormMapper.fieldsFor(sample, null)
            val outcome = repo.run(sample, fields, valuesFor(sample))
            assertTrue("expected success for ${sample.endpoint}, got $outcome", outcome is RunOutcome.Success)

            val request = server.takeRequest(5, TimeUnit.SECONDS)
            assertNotNull(request)
            assertEquals("POST", request!!.method)
            assertEquals("/v1/run", request.path)

            val raw = request.body.readUtf8()
            assertTrue("raw body must carry literal \"maxCost\":0 — was $raw", raw.contains("\"maxCost\":0"))
            val body = Json.parseToJsonElement(raw).jsonObject
            assertTrue(body.containsKey("maxCost"))
            assertEquals("0", body["maxCost"]!!.jsonPrimitive.content)
            assertFalse(body["maxCost"]!!.jsonPrimitive.isString)

            assertEquals(sample.provider, body["provider"]!!.jsonPrimitive.content)
            assertEquals("endpoint template stays as-is (path params go in input.pathParams)", sample.endpoint, body["endpoint"]!!.jsonPrimitive.content)

            val input = body["input"]!!.jsonObject
            if (sample.pathParams.isNotEmpty()) {
                assertTrue("pathParams missing for ${sample.endpoint}", input.containsKey("pathParams"))
                assertEquals("uniswap", input["pathParams"]!!.jsonObject["protocol"]!!.jsonPrimitive.content)
            }
        }
    }

    @Test
    fun run_request_with_explicit_input_also_sends_maxCost_zero() = runBlocking {
        val sample = tool("sft", "/free/youtube/transcript")
        server.enqueue(MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(completedBody))
        val dto = EndpointInputDto(
            body = Json.parseToJsonElement(
                """{"type":"object","properties":{"video":{"type":"string"},"language":{"type":"string"}},"required":["video"]}""",
            ),
        )
        val fields = SchemaFormMapper.fieldsFor(sample, dto)
        val outcome = repo.run(sample, fields, mapOf("video" to "dQw4w9WgXcQ", "language" to "id"))
        assertTrue(outcome is RunOutcome.Success)
        val raw = server.takeRequest().body.readUtf8()
        assertTrue(raw.contains("\"maxCost\":0"))
        val body = Json.parseToJsonElement(raw).jsonObject
        assertEquals("dQw4w9WgXcQ", body["input"]!!.jsonObject["body"]!!.jsonObject["video"]!!.jsonPrimitive.content)
    }

    @Test
    fun validation_error_never_calls_the_network() = runBlocking {
        val sample = tool("defillama", "/free/tvl/{protocol}")
        val fields = SchemaFormMapper.fieldsFor(sample, null)
        val outcome = repo.run(sample, fields, mapOf("protocol" to "  "))
        assertTrue(outcome is RunOutcome.Validation)
        assertEquals("Wajib diisi", (outcome as RunOutcome.Validation).errors["protocol"])
        assertEquals(0, server.requestCount)
    }

    // ------------------------------------------------------------ AC-8 key precedence

    @Test
    fun override_key_wins_then_embedded_key_when_override_cleared() = runBlocking {
        val sample = tool("tinyfish", "/free/search")
        val fields = SchemaFormMapper.fieldsFor(sample, null)

        // 1) override set -> override is sent
        keyProvider.setOverride(overrideKey)
        server.enqueue(MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(completedBody))
        repo.run(sample, fields, valuesFor(sample))
        assertEquals("Bearer $overrideKey", server.takeRequest().getHeader("Authorization"))
        assertEquals(KeySource.OVERRIDE, keyProvider.source())

        // 2) override cleared -> embedded BuildConfig value is sent
        keyProvider.setOverride(null)
        server.enqueue(MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(completedBody))
        repo.run(sample, fields, valuesFor(sample))
        assertEquals("Bearer $embeddedKey", server.takeRequest().getHeader("Authorization"))
        assertEquals(KeySource.EMBEDDED, keyProvider.source())
    }

    @Test
    fun settings_repository_effective_key_precedence_and_masking() {
        val settings = SettingsRepository(InMemorySettingsStore(), embeddedKey)
        assertEquals(overrideKey, settings.effectiveKey(overrideKey))
        assertEquals(embeddedKey, settings.effectiveKey(null))
        assertEquals(embeddedKey, settings.effectiveKey("   "))
        assertEquals(embeddedKey, settings.effectiveKey(""))

        assertEquals("••••••abcd", settings.mask(embeddedKey))
        assertEquals("••••••", settings.mask("abc"))
        assertEquals("", settings.mask(""))
    }

    @Test
    fun no_key_sends_no_authorization_header() = runBlocking {
        val emptyKeyClient = MonidClient(
            keyProvider = KeyProvider(""),
            baseUrl = server.url("/").toString(),
            configureHttp = { it.retryOnConnectionFailure(false) },
        )
        val emptyKeyRepo = RunRepository(emptyKeyClient.api, InMemorySettingsStore(), clock = { now++ })
        val sample = tool("tinyfish", "/free/search")
        server.enqueue(MockResponse().setResponseCode(401).setHeader("Content-Type", "application/json").setBody("""{"code":401,"message":"Unauthorized","errorCode":"UNAUTHENTICATED"}"""))
        val outcome = emptyKeyRepo.run(sample, SchemaFormMapper.fieldsFor(sample, null), valuesFor(sample))
        assertTrue(outcome is RunOutcome.Error)
        assertTrue(server.takeRequest().getHeader("Authorization") == null)
        assertEquals(ErrorKind.AUTH, (outcome as RunOutcome.Error).error.kind)
    }

    // ------------------------------------------------------------ error mapping on the wire

    @Test
    fun http_429_body_maps_to_quota_error() = runBlocking {
        val sample = tool("sft", "/free/youtube/transcript")
        server.enqueue(
            MockResponse().setResponseCode(429).setHeader("Content-Type", "application/json")
                .setBody("""{"code":429,"message":"Too many requests: quota exceeded","errorCode":"RATE_LIMITED"}"""),
        )
        val outcome = repo.run(sample, SchemaFormMapper.fieldsFor(sample, null), valuesFor(sample))
        assertTrue(outcome is RunOutcome.Error)
        val error = (outcome as RunOutcome.Error).error
        assertEquals(ErrorKind.QUOTA, error.kind)
        assertTrue(error.message.contains("quota exceeded"))
        assertTrue(error.message.contains("300/day"))
        assertEquals(0, store.currentHistory().size)
    }

    @Test
    fun http_402_maps_to_paid_blocked() = runBlocking {
        val sample = tool("tinyfish", "/free/search")
        server.enqueue(MockResponse().setResponseCode(402).setHeader("Content-Type", "application/json").setBody("""{"code":402,"message":"Payment required","errorCode":"PAYMENT_REQUIRED"}"""))
        val outcome = repo.run(sample, SchemaFormMapper.fieldsFor(sample, null), valuesFor(sample)) as RunOutcome.Error
        assertEquals(ErrorKind.PAID, outcome.error.kind)
    }

    @Test
    fun http_401_maps_to_auth() = runBlocking {
        val sample = tool("tinyfish", "/free/search")
        server.enqueue(MockResponse().setResponseCode(401).setHeader("Content-Type", "application/json").setBody("""{"code":401,"message":"Unauthorized","errorCode":"UNAUTHENTICATED"}"""))
        val outcome = repo.run(sample, SchemaFormMapper.fieldsFor(sample, null), valuesFor(sample)) as RunOutcome.Error
        assertEquals(ErrorKind.AUTH, outcome.error.kind)
        assertEquals("API key tidak valid — buka Settings", outcome.error.title)
    }

    @Test
    fun provider_level_429_in_200_response_maps_to_quota() = runBlocking {
        val sample = tool("tinyfish", "/free/search")
        server.enqueue(
            MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(
                """{"runId":"r1","status":"COMPLETED","provider":"tinyfish","endpoint":"/free/search",
                    "output":null,"providerResponse":{"httpStatus":429,"error":{"message":"rate limit hit"}},
                    "cost":{"value":0,"currency":"USD"}}""",
            ),
        )
        val outcome = repo.run(sample, SchemaFormMapper.fieldsFor(sample, null), valuesFor(sample)) as RunOutcome.Error
        assertEquals(ErrorKind.QUOTA, outcome.error.kind)
        assertTrue(outcome.error.message.contains("rate limit hit"))
    }

    @Test
    fun blocked_run_explains_reason() = runBlocking {
        val sample = tool("tinyfish", "/free/search")
        server.enqueue(
            MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(
                """{"runId":"r1","status":"BLOCKED","provider":"tinyfish","endpoint":"/free/search","reason":"Workspace budget exceeded"}""",
            ),
        )
        val outcome = repo.run(sample, SchemaFormMapper.fieldsFor(sample, null), valuesFor(sample)) as RunOutcome.Error
        assertEquals("Permintaan diblokir", outcome.error.title)
        assertTrue(outcome.error.message.contains("Workspace budget exceeded"))
    }

    @Test
    fun network_failure_maps_to_connection_error() = runBlocking {
        val sample = tool("tinyfish", "/free/search")
        server.shutdown()
        val outcome = repo.run(sample, SchemaFormMapper.fieldsFor(sample, null), valuesFor(sample)) as RunOutcome.Error
        assertEquals(ErrorKind.NETWORK, outcome.error.kind)
        assertEquals("Periksa koneksi", outcome.error.title)
    }

    // ------------------------------------------------------------ AC-9 history

    @Test
    fun history_is_newest_first_and_capped_at_50() = runBlocking {
        val sample = tool("tinyfish", "/free/search")
        val fields = SchemaFormMapper.fieldsFor(sample, null)
        repeat(55) { index ->
            server.enqueue(
                MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(
                    """{"runId":"r$index","status":"COMPLETED","provider":"tinyfish","endpoint":"/free/search",
                        "output":{"index":$index},"providerResponse":{"httpStatus":200},
                        "cost":{"value":0,"currency":"USD"}}""",
                ),
            )
            val outcome = repo.run(sample, fields, mapOf("query" to "run $index"))
            assertTrue(outcome is RunOutcome.Success)
        }
        val history = store.currentHistory()
        assertEquals(50, history.size)
        // newest first: first item is run 54, last kept item is run 5
        assertTrue(history.first().outputText.contains("\"index\": 54"))
        assertTrue(history.last().outputText.contains("\"index\": 5"))
        assertEquals(history.map { it.createdAt }.sortedDescending(), history.map { it.createdAt })
        assertEquals(history.size, history.map { it.id }.toSet().size)
    }
}
