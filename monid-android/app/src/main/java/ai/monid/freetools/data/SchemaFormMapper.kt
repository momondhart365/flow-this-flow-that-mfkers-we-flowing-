package ai.monid.freetools.data

import ai.monid.freetools.model.FieldLocation
import ai.monid.freetools.model.FieldSpec
import ai.monid.freetools.model.FieldType
import ai.monid.freetools.model.FormField
import ai.monid.freetools.model.ToolSpec
import java.net.URLEncoder
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull

/** The `input` object of `POST /v1/run`, built from form values. */
data class BuiltInput(
    val pathParams: Map<String, String> = emptyMap(),
    val queryParams: Map<String, JsonElement> = emptyMap(),
    val body: Map<String, JsonElement> = emptyMap(),
) {
    fun toRunInput(): RunInput = RunInput(
        body = body.takeIf { it.isNotEmpty() },
        queryParams = queryParams.takeIf { it.isNotEmpty() },
        pathParams = pathParams.takeIf { it.isNotEmpty() }?.mapValues { JsonPrimitive(it.value) },
    )
}

/**
 * Pure mapper between JSON Schemas (from `POST /v1/inspect` -> `input.{pathParams,queryParams,body}`)
 * and the flat form rendered by the app.
 *
 * Rules:
 *  - flat fields: string/number/integer/boolean/enum -> TEXT/NUMBER/BOOLEAN/ENUM
 *  - array of scalars -> MULTILINE (one value per line)
 *  - nested object / array of objects -> JSON text field, sent as parsed JSON
 *  - every `{param}` in the endpoint template always gets a PATH field (catalog fallback)
 *  - when inspect returns no usable schema at all, the bundled fallback fields are used
 */
object SchemaFormMapper {

    private val pretty = Json { prettyPrint = true }

    fun fieldsFor(spec: ToolSpec, input: EndpointInputDto?): List<FormField> {
        val fields = mutableListOf<FormField>()
        if (input != null) {
            fields += parseLocation(input.pathParams, FieldLocation.PATH)
            fields += parseLocation(input.queryParams, FieldLocation.QUERY)
            fields += parseLocation(input.body, FieldLocation.BODY)
        }
        // AC-5: every {param} in the endpoint template has a PATH field, with or without a schema.
        for (p in spec.pathParams) {
            if (fields.none { it.location == FieldLocation.PATH && it.name == p }) {
                val fallback = spec.fallbackFields.firstOrNull { it.location == FieldLocation.PATH && it.name == p }
                fields += FormField(
                    name = p,
                    location = FieldLocation.PATH,
                    type = FieldType.TEXT,
                    required = true,
                    title = humanize(p),
                    placeholder = fallback?.hint ?: "",
                )
            }
        }
        if (fields.isEmpty()) {
            return spec.fallbackFields.map { it.toFormField() }
        }
        // Inspect gave only path params (e.g. a DefiLlama endpoint whose body schema is missing):
        // keep the bundled non-path fallback fields only when inspect supplied no query/body at all.
        val hasQueryOrBody = fields.any { it.location != FieldLocation.PATH }
        if (!hasQueryOrBody && spec.provider == ToolCatalog.PROVIDER_TINYFISH) {
            fields += spec.fallbackFields.filter { it.location != FieldLocation.PATH }.map { it.toFormField() }
        }
        return fields
    }

    private fun FieldSpec.toFormField(): FormField = FormField(
        name = name,
        location = location,
        type = type,
        required = required,
        title = humanize(name),
        description = "",
        placeholder = hint,
        defaultValue = defaultValue,
        options = options,
    )

    fun parseLocation(element: JsonElement?, location: FieldLocation): List<FormField> {
        if (element == null || element is JsonNull || element !is JsonObject) return emptyList()
        val required = element["required"]?.let { runCatching { it.jsonArray.map { r -> r.jsonPrimitive.content }.toSet() }.getOrNull() }
            ?: emptySet()
        val props: JsonObject = element["properties"]?.takeIf { it is JsonObject }?.jsonObject
            ?: JsonObject(element.filterKeys { it !in SCHEMA_KEYWORDS })
        if (props.isEmpty()) return emptyList()
        return props.mapNotNull { (name, raw) ->
            val prop = raw as? JsonObject ?: return@mapNotNull null
            toField(name, prop, location, name in required)
        }
    }

    private val SCHEMA_KEYWORDS = setOf(
        "type", "required", "description", "additionalProperties", "title", "\$schema", "definitions", "\$defs",
    )

    private fun toField(name: String, prop: JsonObject, location: FieldLocation, required: Boolean): FormField? {
        val rawType = typeOf(prop)
        val enumOptions = prop["enum"]?.let { e ->
            runCatching { e.jsonArray.mapNotNull { (it as? JsonPrimitive)?.content } }.getOrNull()
        }.orEmpty()
        val title = prop["title"]?.let { (it as? JsonPrimitive)?.content }?.takeIf { it.isNotBlank() } ?: humanize(name)
        val description = prop["description"]?.let { (it as? JsonPrimitive)?.content }.orEmpty()
        val default = prop["default"]?.let { (it as? JsonPrimitive)?.content }.orEmpty()
        val placeholder = prop["examples"]?.let { e ->
            runCatching { e.jsonArray.firstOrNull()?.let { (it as? JsonPrimitive)?.content } }.getOrNull()
        } ?: prop["example"]?.let { (it as? JsonPrimitive)?.content }.orEmpty()

        return when {
            enumOptions.isNotEmpty() -> FormField(
                name, location, FieldType.ENUM, required, title, description, placeholder, default, enumOptions,
            )

            rawType == "boolean" -> FormField(
                name, location, FieldType.BOOLEAN, required, title, description, placeholder, default,
            )

            rawType == "integer" || rawType == "number" -> FormField(
                name, location, FieldType.NUMBER, required, title, description, placeholder, default,
            )

            rawType == "array" -> {
                val itemType = (prop["items"] as? JsonObject)?.let { typeOf(it) }
                if (itemType == null || itemType == "string" || itemType == "integer" || itemType == "number") {
                    FormField(
                        name, location, FieldType.MULTILINE, required, title,
                        description.ifBlank { "Satu nilai per baris." }, placeholder, default, isArray = true,
                    )
                } else {
                    FormField(
                        name, location, FieldType.JSON, required, title,
                        description.ifBlank { "Array JSON." }, placeholder.ifBlank { "[]" }, default,
                    )
                }
            }

            rawType == "object" -> FormField(
                name, location, FieldType.JSON, required, title,
                description.ifBlank { "Objek JSON." }, placeholder.ifBlank { "{}" }, default,
            )

            else -> FormField(
                name, location, FieldType.TEXT, required, title, description, placeholder, default,
            )
        }
    }

    private fun typeOf(prop: JsonObject): String? {
        val direct = (prop["type"] as? JsonPrimitive)?.content
        if (direct != null) return direct
        (prop["type"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.content }?.firstOrNull { it != "null" }
            ?.let { return it }
        for (key in listOf("anyOf", "oneOf")) {
            val arr = prop[key] as? JsonArray ?: continue
            for (candidate in arr) {
                val t = (candidate as? JsonObject)?.let { typeOf(it) }
                if (t != null && t != "null") return t
            }
        }
        return null
    }

    /** Returns field name -> Indonesian error message; empty map means valid. */
    fun validate(fields: List<FormField>, values: Map<String, String>): Map<String, String> {
        val errors = linkedMapOf<String, String>()
        for (f in fields) {
            val raw = values[f.name]?.trim().orEmpty()
            if (raw.isEmpty()) {
                if (f.required) errors[f.name] = "Wajib diisi"
                continue
            }
            when (f.type) {
                FieldType.NUMBER -> if (raw.toDoubleOrNull() == null) {
                    errors[f.name] = "Harus berupa angka"
                }

                FieldType.JSON -> if (runCatching { pretty.parseToJsonElement(raw) }.isFailure) {
                    errors[f.name] = "JSON tidak valid"
                }

                FieldType.ENUM -> if (f.options.isNotEmpty() && raw !in f.options) {
                    errors[f.name] = "Pilih salah satu opsi"
                }

                else -> Unit
            }
        }
        return errors
    }

    /** Builds the `/v1/run` input from form values; blank optional fields are omitted. */
    fun buildInput(fields: List<FormField>, values: Map<String, String>): BuiltInput {
        val path = linkedMapOf<String, String>()
        val query = linkedMapOf<String, JsonElement>()
        val body = linkedMapOf<String, JsonElement>()
        for (f in fields) {
            val raw = values[f.name]?.trim().orEmpty()
            if (raw.isEmpty()) continue
            when (f.location) {
                FieldLocation.PATH -> path[f.name] = raw
                FieldLocation.QUERY -> query[f.name] = toJson(f, raw)
                FieldLocation.BODY -> body[f.name] = toJson(f, raw)
            }
        }
        return BuiltInput(pathParams = path, queryParams = query, body = body)
    }

    private fun toJson(f: FormField, raw: String): JsonElement = when (f.type) {
        FieldType.NUMBER -> {
            val asLong = raw.toLongOrNull()
            when {
                asLong != null -> JsonPrimitive(asLong)
                else -> JsonPrimitive(raw.toDoubleOrNull() ?: runCatching { raw.toDouble() }.getOrDefault(0.0))
            }
        }

        FieldType.BOOLEAN -> JsonPrimitive(
            raw.equals("true", ignoreCase = true) || raw == "1" || raw == "ya",
        )

        FieldType.JSON -> runCatching { pretty.parseToJsonElement(raw) }.getOrElse { JsonPrimitive(raw) }

        FieldType.MULTILINE -> if (f.isArray) {
            JsonArray(raw.split('\n').map { it.trim() }.filter { it.isNotEmpty() }.map { JsonPrimitive(it) })
        } else {
            JsonPrimitive(raw)
        }

        else -> JsonPrimitive(raw)
    }

    /** Substitutes `{param}` placeholders in the endpoint template for display. */
    fun substitutePath(template: String, pathParams: Map<String, String>): String {
        var out = template
        for ((key, value) in pathParams) {
            out = out.replace("{$key}", URLEncoder.encode(value, "UTF-8").replace("+", "%20"))
        }
        return out
    }

    /**
     * Parses an array-of-scalars field type helper used by tests / UI placeholders:
     * a MULTILINE field with isArray=true is one-per-line.
     */
    @Suppress("unused")
    fun prettyJson(element: JsonElement?): String =
        if (element == null || element is JsonNull) "" else pretty.encodeToString(JsonElement.serializer(), element)

    @Suppress("unused")
    private fun JsonPrimitive.asBoolOrNull(): Boolean? = booleanOrNull

    @Suppress("unused")
    private fun JsonPrimitive.asDoubleOrNull(): Double? = doubleOrNull

    @Suppress("unused")
    private fun JsonPrimitive.asLongOrNull(): Long? = longOrNull

    fun humanize(name: String): String {
        val spaced = name.replace('_', ' ').replace('-', ' ')
            .replace(Regex("([a-z0-9])([A-Z])"), "$1 $2")
            .trim()
        return spaced.split(' ').filter { it.isNotEmpty() }.joinToString(" ") { w ->
            w.replaceFirstChar { if (it.isLowerCase()) it.titlecase() else it.toString() }
        }
    }
}
