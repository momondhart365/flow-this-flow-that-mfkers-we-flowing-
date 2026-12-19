package ai.monid.freetools

import ai.monid.freetools.data.EndpointInputDto
import ai.monid.freetools.data.SchemaFormMapper
import ai.monid.freetools.data.ToolCatalog
import ai.monid.freetools.model.FieldLocation
import ai.monid.freetools.model.FieldType
import ai.monid.freetools.model.ToolSpec
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.double
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** AC-6: schema -> form mapping, validation and round-trip input building. */
class SchemaFormMapperTest {

    private fun json(text: String) = Json.parseToJsonElement(text)

    private val spec = ToolSpec(
        provider = "defillama",
        endpoint = "/free/tvl/{protocol}",
        displayName = "Protocol TVL",
        description = "TVL saat ini sebuah protokol.",
        pathParams = listOf("protocol"),
        quota = "30/min, 500/day per workspace.",
    )

    private fun input(path: String? = null, query: String? = null, body: String? = null) = EndpointInputDto(
        pathParams = path?.let { json(it) },
        queryParams = query?.let { json(it) },
        body = body?.let { json(it) },
    )

    // ---------------------------------------------------------------- mapping

    @Test
    fun maps_scalar_types_text_number_boolean_enum() {
        val dto = input(
            query = """
            {"type":"object","properties":{
              "search":{"type":"string","title":"Kata kunci","description":"Cari apa"},
              "limit":{"type":"integer","default":10},
              "exact":{"type":"boolean"},
              "sort":{"type":"string","enum":["latest","top"]}
            },"required":["search"]}
            """.trimIndent(),
        )
        val fields = SchemaFormMapper.fieldsFor(spec, dto)

        val search = fields.first { it.name == "search" }
        assertEquals(FieldLocation.QUERY, search.location)
        assertEquals(FieldType.TEXT, search.type)
        assertTrue(search.required)
        assertEquals("Kata kunci", search.title)

        val limit = fields.first { it.name == "limit" }
        assertEquals(FieldType.NUMBER, limit.type)
        assertEquals("10", limit.defaultValue)
        assertFalse(limit.required)

        assertEquals(FieldType.BOOLEAN, fields.first { it.name == "exact" }.type)

        val sort = fields.first { it.name == "sort" }
        assertEquals(FieldType.ENUM, sort.type)
        assertEquals(listOf("latest", "top"), sort.options)
    }

    @Test
    fun maps_nested_object_and_array_of_objects_to_json_text_field() {
        val dto = input(
            body = """
            {"type":"object","properties":{
              "filters":{"type":"object","properties":{"min": {"type":"number"}}},
              "rows":{"type":"array","items":{"type":"object","properties":{"a":{"type":"string"}}}},
              "urls":{"type":"array","items":{"type":"string"}}
            },"required":["filters"]}
            """.trimIndent(),
        )
        val fields = SchemaFormMapper.fieldsFor(spec, dto)

        val filters = fields.first { it.name == "filters" }
        assertEquals(FieldType.JSON, filters.type)
        assertTrue(filters.required)

        assertEquals(FieldType.JSON, fields.first { it.name == "rows" }.type)

        val urls = fields.first { it.name == "urls" }
        assertEquals(FieldType.MULTILINE, urls.type)
        assertTrue(urls.isArray)
    }

    @Test
    fun parses_bare_path_param_schema_without_properties_wrapper() {
        // Shape reported by the Orchestrator from a live /v1/inspect call:
        // input.pathParams {protocol: {examples:["uniswap"], type string}}, required ["protocol"]
        val dto = input(
            path = """{"protocol":{"examples":["uniswap"],"type":"string"},"required":["protocol"]}""",
        )
        val fields = SchemaFormMapper.fieldsFor(spec, dto)
        val protocol = fields.first { it.name == "protocol" && it.location == FieldLocation.PATH }
        assertTrue(protocol.required)
        assertEquals(FieldType.TEXT, protocol.type)
        assertEquals("uniswap", protocol.placeholder)
    }

    @Test
    fun path_param_from_inspect_is_used_instead_of_fallback() {
        val dto = input(
            path = """{"type":"object","properties":{"protocol":{"type":"string","description":"Slug protokol"}},"required":["protocol"]}""",
        )
        val fields = SchemaFormMapper.fieldsFor(spec, dto)
        val pathFields = fields.filter { it.location == FieldLocation.PATH }
        assertEquals(1, pathFields.size)
        assertEquals("Slug protokol", pathFields.first().description)
    }

    @Test
    fun fallback_fields_used_when_inspect_returns_nothing() {
        val tool = ToolCatalog.tools.first { it.provider == "tinyfish" && it.endpoint == "/free/search" }
        val fields = SchemaFormMapper.fieldsFor(tool, null)
        assertEquals(listOf("query"), fields.map { it.name })
        assertTrue(fields.first().required)
    }

    @Test
    fun path_param_always_present_even_if_inspect_omits_it() {
        val dto = input(body = """{"type":"object","properties":{"foo":{"type":"string"}}}""")
        val fields = SchemaFormMapper.fieldsFor(spec, dto)
        assertTrue(fields.any { it.name == "protocol" && it.location == FieldLocation.PATH && it.required })
    }

    // ---------------------------------------------------------------- validation

    @Test
    fun validation_reports_required_and_numeric_errors() {
        val dto = input(
            path = """{"type":"object","properties":{"protocol":{"type":"string"}},"required":["protocol"]}""",
            query = """{"type":"object","properties":{"limit":{"type":"integer"},"sort":{"type":"string","enum":["a","b"]},"cfg":{"type":"object"}}}""",
        )
        val fields = SchemaFormMapper.fieldsFor(spec, dto)

        val errors = SchemaFormMapper.validate(
            fields,
            mapOf("protocol" to "  ", "limit" to "abc", "sort" to "zzz", "cfg" to "{not json"),
        )
        assertEquals("Wajib diisi", errors["protocol"])
        assertEquals("Harus berupa angka", errors["limit"])
        assertEquals("Pilih salah satu opsi", errors["sort"])
        assertEquals("JSON tidak valid", errors["cfg"])

        val ok = SchemaFormMapper.validate(
            fields,
            mapOf("protocol" to "uniswap", "limit" to "5", "sort" to "a", "cfg" to "{\"k\":1}"),
        )
        assertTrue("expected no errors, got $ok", ok.isEmpty())
    }

    @Test
    fun optional_blank_fields_are_valid() {
        val dto = input(
            path = """{"type":"object","properties":{"protocol":{"type":"string"}},"required":["protocol"]}""",
            query = """{"type":"object","properties":{"limit":{"type":"integer"}}}""",
        )
        val fields = SchemaFormMapper.fieldsFor(spec, dto)
        val errors = SchemaFormMapper.validate(fields, mapOf("protocol" to "uniswap", "limit" to ""))
        assertTrue(errors.isEmpty())
    }

    // ---------------------------------------------------------------- buildInput / round trip

    @Test
    fun build_input_round_trip_path_query_body_and_omits_unfilled_optionals() {
        val dto = input(
            path = """{"type":"object","properties":{"protocol":{"type":"string"}},"required":["protocol"]}""",
            query = """{"type":"object","properties":{"limit":{"type":"integer"},"exact":{"type":"boolean"},"unused":{"type":"string"}}}""",
            body = """{"type":"object","properties":{"tags":{"type":"array","items":{"type":"string"}},"meta":{"type":"object"},"name":{"type":"string"}}}""",
        )
        val fields = SchemaFormMapper.fieldsFor(spec, dto)
        val built = SchemaFormMapper.buildInput(
            fields,
            mapOf(
                "protocol" to "uniswap",
                "limit" to "25",
                "exact" to "true",
                "unused" to "   ",
                "tags" to "defi\n dex \n",
                "meta" to "{\"a\":1}",
                "name" to "demo",
            ),
        )

        assertEquals(mapOf("protocol" to "uniswap"), built.pathParams)

        assertEquals(25, built.queryParams["limit"]!!.jsonPrimitive.int)
        assertTrue(built.queryParams["exact"]!!.jsonPrimitive.boolean)
        assertFalse("blank optional field must be omitted", built.queryParams.containsKey("unused"))

        val tags = built.body["tags"]!!.jsonArray.map { it.jsonPrimitive.content }
        assertEquals(listOf("defi", "dex"), tags)
        assertEquals(1, built.body["meta"]!!.jsonObject["a"]!!.jsonPrimitive.int)
        assertEquals("demo", built.body["name"]!!.jsonPrimitive.content)

        val runInput = built.toRunInput()
        assertEquals("uniswap", runInput.pathParams!!["protocol"]!!.jsonPrimitive.content)
        assertEquals(25, runInput.queryParams!!["limit"]!!.jsonPrimitive.int)
        assertNull(runInput.body!!["unused"])
        assertNull(runInput.queryParams!!["unused"])
    }

    @Test
    fun build_input_coerces_floats_and_false() {
        val dto = input(
            path = """{"type":"object","properties":{"protocol":{"type":"string"}},"required":["protocol"]}""",
            query = """{"type":"object","properties":{"ratio":{"type":"number"},"flag":{"type":"boolean"}}}""",
        )
        val fields = SchemaFormMapper.fieldsFor(spec, dto)
        val built = SchemaFormMapper.buildInput(fields, mapOf("protocol" to "p", "ratio" to "0.5", "flag" to "false"))
        assertEquals(0.5, built.queryParams["ratio"]!!.jsonPrimitive.double, 0.0001)
        assertFalse(built.queryParams["flag"]!!.jsonPrimitive.boolean)
    }

    @Test
    fun to_run_input_omits_empty_maps() {
        val built = SchemaFormMapper.buildInput(
            listOf(),
            mapOf(),
        )
        assertNull(built.toRunInput().body)
        assertNull(built.toRunInput().queryParams)
        assertNull(built.toRunInput().pathParams)
    }

    @Test
    fun substitutes_and_url_encodes_path_params() {
        assertEquals("/free/tvl/uniswap", SchemaFormMapper.substitutePath("/free/tvl/{protocol}", mapOf("protocol" to "uniswap")))
        assertEquals(
            "/free/block/ethereum/1640995200",
            SchemaFormMapper.substitutePath("/free/block/{chain}/{timestamp}", mapOf("chain" to "ethereum", "timestamp" to "1640995200")),
        )
        assertEquals(
            "/free/block/a%20b/1",
            SchemaFormMapper.substitutePath("/free/block/{chain}/{timestamp}", mapOf("chain" to "a b", "timestamp" to "1")),
        )
        assertEquals(
            "/free/tvl/{protocol}",
            SchemaFormMapper.substitutePath("/free/tvl/{protocol}", emptyMap()),
        )
    }

    @Test
    fun humanize_turns_field_names_into_titles() {
        assertEquals("Query", SchemaFormMapper.humanize("query"))
        assertEquals("Search Query", SchemaFormMapper.humanize("searchQuery"))
        assertEquals("Max Results", SchemaFormMapper.humanize("max_results"))
        assertNotNull(spec)
    }
}
