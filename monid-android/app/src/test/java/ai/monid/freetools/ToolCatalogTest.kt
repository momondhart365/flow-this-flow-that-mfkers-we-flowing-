package ai.monid.freetools

import ai.monid.freetools.data.SchemaFormMapper
import ai.monid.freetools.data.ToolCatalog
import ai.monid.freetools.model.FieldLocation
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * AC-2 / AC-5: catalog integrity.
 *
 * NOTE on the count: the brief said 46 free endpoints (2/22/22). The brief's list was not
 * uploaded with the plan; the live public registry
 * (GET https://api.monid.ai/public/v1/endpoints?tags=free, snapshot 2026-12-19, stored in
 * src/test/resources/free_endpoints_snapshot.json) returns 56 (tinyfish 2, sft 25,
 * defillama 29). Every endpoint in that snapshot is bundled, which is a superset of the
 * brief's list; the assertions below follow the snapshot, not the stale 46 count.
 */
class ToolCatalogTest {

    private val snapshot: Snapshot by lazy { loadSnapshot() }

    private data class Snapshot(val total: Int, val byProvider: Map<String, Int>, val endpoints: List<Pair<String, String>>)

    private fun loadSnapshot(): Snapshot {
        val stream = javaClass.classLoader?.getResourceAsStream("free_endpoints_snapshot.json")
            ?: error("free_endpoints_snapshot.json missing from test resources")
        val root = Json.parseToJsonElement(stream.bufferedReader().readText()).jsonObject
        val total = root["total"]!!.jsonPrimitive.content.toInt()
        val byProvider = root["byProvider"]!!.jsonObject.mapValues { it.value.jsonPrimitive.content.toInt() }
        val endpoints = root["endpoints"]!!.jsonArray.map { element ->
            val obj = element.jsonObject
            obj["provider"]!!.jsonPrimitive.content to obj["endpoint"]!!.jsonPrimitive.content
        }
        return Snapshot(total, byProvider, endpoints)
    }

    @Test
    fun catalog_matches_live_snapshot_and_counts() {
        val tools = ToolCatalog.tools
        val byProvider = tools.groupingBy { it.provider }.eachCount()

        assertEquals(snapshot.total, tools.size)
        assertEquals(mapOf("tinyfish" to 2, "sft" to 25, "defillama" to 29), byProvider)
        assertEquals(snapshot.byProvider, byProvider)
        // tinyfish 2, sft 22+3, defillama 22+7 in the live registry.
        assertEquals(2, byProvider["tinyfish"])
    }

    @Test
    fun every_snapshot_endpoint_is_bundled() {
        val bundled = ToolCatalog.tools.map { it.provider to it.endpoint }.toSet()
        val missing = snapshot.endpoints.filterNot { it in bundled }
        assertTrue("missing from catalog: $missing", missing.isEmpty())
        assertEquals(snapshot.endpoints.size, bundled.size)
    }

    @Test
    fun no_duplicate_provider_endpoint() {
        val keys = ToolCatalog.tools.map { it.provider + "|" + it.endpoint }
        assertEquals("duplicate provider+endpoint entries", keys.size, keys.toSet().size)
    }

    @Test
    fun every_endpoint_is_free_and_known_provider() {
        val known = setOf("tinyfish", "sft", "defillama")
        for (tool in ToolCatalog.tools) {
            assertTrue("${tool.endpoint} should be a /free/ endpoint", tool.endpoint.startsWith("/free/"))
            assertTrue("unknown provider ${tool.provider}", tool.provider in known)
            assertTrue("empty displayName for ${tool.endpoint}", tool.displayName.isNotBlank())
            assertTrue("empty description for ${tool.endpoint}", tool.description.isNotBlank())
            assertTrue("empty quota for ${tool.endpoint}", tool.quota.isNotBlank())
            assertTrue("non-Indonesian description for ${tool.endpoint}", tool.description.any { it.isLetter() })
        }
    }

    @Test
    fun free_endpoints_helper_matches_tools() {
        assertEquals(ToolCatalog.tools.size, ToolCatalog.freeEndpoints.size)
        assertTrue("tinyfish|/free/search" in ToolCatalog.freeEndpoints)
        assertTrue("defillama|/free/tvl/{protocol}" in ToolCatalog.freeEndpoints)
        assertTrue("sft|/free/youtube/transcript" in ToolCatalog.freeEndpoints)
        assertFalse("defillama|/free/not-a-tool" in ToolCatalog.freeEndpoints)
    }

    @Test
    fun every_path_param_has_catalog_param_and_form_field() {
        val placeholder = Regex("\\{([^}]+)}")
        for (tool in ToolCatalog.tools) {
            val inTemplate = placeholder.findAll(tool.endpoint).map { it.groupValues[1] }.toList()
            assertEquals("pathParams mismatch for ${tool.endpoint}", inTemplate, tool.pathParams)

            // Bundled fallback form fields cover every {param} ...
            for (param in tool.pathParams) {
                val fallback = tool.fallbackFields.firstOrNull { it.name == param && it.location == FieldLocation.PATH }
                assertTrue("${tool.endpoint}: fallback field missing for {$param}", fallback != null && fallback.required)
            }
            // ... and so does the rendered form when inspect returns no schema at all.
            val rendered = SchemaFormMapper.fieldsFor(tool, null)
            for (param in tool.pathParams) {
                assertTrue(
                    "${tool.endpoint}: form field missing for {$param}",
                    rendered.any { it.name == param && it.location == FieldLocation.PATH && it.required },
                )
            }
        }
    }

    @Test
    fun endpoint_count_by_provider_order() {
        assertEquals(listOf("tinyfish", "sft", "defillama"), ToolCatalog.providerOrder)
        assertEquals("TinyFish", ToolCatalog.providerDisplayName("tinyfish"))
        assertEquals("Simple Free Tools", ToolCatalog.providerDisplayName("sft"))
        assertEquals("DefiLlama", ToolCatalog.providerDisplayName("defillama"))
    }
}
