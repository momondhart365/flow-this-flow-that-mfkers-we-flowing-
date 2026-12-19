package ai.monid.freetools

import ai.monid.freetools.data.CatalogRepository
import ai.monid.freetools.data.KeyProvider
import ai.monid.freetools.data.MonidClient
import ai.monid.freetools.data.PublicEndpointCard
import ai.monid.freetools.data.ToolCatalog
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** Catalog merge with a mocked public registry response (no live network in tests). */
class CatalogRepositoryTest {

    private lateinit var server: MockWebServer
    private lateinit var client: MonidClient

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        client = MonidClient(
            keyProvider = KeyProvider(""),
            baseUrl = server.url("/").toString(),
            configureHttp = { it.retryOnConnectionFailure(false) },
        )
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private val cardsBody = """
        {"total":4,"items":[
          {"provider":"tinyfish","providerDisplayName":"TinyFish","endpoint":"/free/search","displayName":"TinyFish Web Search (free)",
           "displayDescription":"Search the live web","offer":{"label":"Free tier","limits":"10/min, 100/hour per workspace (live)"},"tags":["free"]},
          {"provider":"defillama","providerDisplayName":"DefiLlama","endpoint":"/free/new-endpoint/{id}","displayName":"New Endpoint",
           "displayDescription":"Endpoint baru","offer":{"label":"Free tier","limits":"5/min"},"tags":["free"]},
          {"provider":"sft","providerDisplayName":"Simple Free Tools","endpoint":"/free/promo","displayName":"Promo",
           "displayDescription":"Promo","offer":{"label":"Promotion","limits":"1/min"},"tags":["promotion"]},
          {"provider":"acme","providerDisplayName":"Acme","endpoint":"/free/thing","displayName":"Acme thing",
           "displayDescription":"Unknown provider","offer":{"label":"Free tier","limits":"1/min"},"tags":["free"]}
        ]}
    """.trimIndent()

    @Test
    fun refresh_merges_live_quota_and_adds_new_free_endpoints_only() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(cardsBody))
        val repo = CatalogRepository(client.api)
        val result = repo.refresh()
        assertTrue(result.isSuccess)

        val request = server.takeRequest()
        assertEquals("GET", request.method)
        assertTrue("request path: ${request.path}", request.path!!.startsWith("/public/v1/endpoints"))
        assertTrue(request.path!!.contains("tags=free"))
        assertTrue(request.path!!.contains("limit=100"))
        // public registry needs no auth; empty key must not add an Authorization header
        assertTrue(request.getHeader("Authorization") == null)

        val tools = repo.tools.value
        assertEquals("56 bundled + 1 new free endpoint (promo and unknown provider skipped)", 57, tools.size)

        val merged = tools.first { it.provider == "tinyfish" && it.endpoint == "/free/search" }
        assertEquals("10/min, 100/hour per workspace (live)", merged.quota)
        assertEquals("Cari di web, berita, atau makalah riset — hasil berperingkat.", merged.description)

        val added = tools.first { it.provider == "defillama" && it.endpoint == "/free/new-endpoint/{id}" }
        assertEquals(listOf("id"), added.pathParams)
        assertEquals("5/min", added.quota)
        assertTrue(added.fallbackFields.any { it.name == "id" && it.required })

        assertFalse(tools.any { it.endpoint == "/free/promo" })
        assertFalse(tools.any { it.provider == "acme" })
        // ordering: providers in ToolCatalog order
        val providerSequence = tools.map { ToolCatalog.providerOrder.indexOf(it.provider) }
        assertEquals(providerSequence.sorted(), providerSequence)
    }

    @Test
    fun refresh_failure_keeps_the_bundled_catalog() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(500).setBody("boom"))
        val repo = CatalogRepository(client.api)
        val result = repo.refresh()
        assertTrue(result.isFailure)
        assertEquals(ToolCatalog.tools.size, repo.tools.value.size)
        assertTrue(repo.refreshError.value != null)
    }

    @Test
    fun refresh_fetches_each_provider_when_first_page_is_truncated() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(
                """{"total":4,"items":[
                   {"provider":"tinyfish","endpoint":"/free/search","displayName":"TinyFish Web Search (free)","offer":{"limits":"live-a"},"tags":["free"]}
                ]}""",
            ),
        )
        for (provider in ToolCatalog.providerOrder) {
            server.enqueue(
                MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(
                    """{"total":1,"items":[
                       {"provider":"$provider","endpoint":"/free/x-$provider","displayName":"X $provider","tags":["free"]}
                    ]}""",
                ),
            )
        }
        val repo = CatalogRepository(client.api)
        val result = repo.refresh()
        assertTrue(result.isSuccess)
        val paths = (0 until 4).map { server.takeRequest().path!! }
        assertTrue(paths[1].contains("provider=tinyfish"))
        assertTrue(paths[2].contains("provider=sft"))
        assertTrue(paths[3].contains("provider=defillama"))
        assertEquals(56 + 3, repo.tools.value.size)
    }

    @Test
    fun merge_is_pure_and_idempotent() {
        val cards = listOf(
            PublicEndpointCard(
                provider = "tinyfish",
                endpoint = "/free/search",
                displayName = "TinyFish Web Search (free)",
                offer = ai.monid.freetools.data.OfferDto(limits = "q"),
                tags = listOf("free"),
            ),
        )
        val once = CatalogRepository.merge(ToolCatalog.tools, cards)
        val twice = CatalogRepository.merge(once, cards)
        assertEquals(once, twice)
        assertEquals(56, once.size)
    }
}
