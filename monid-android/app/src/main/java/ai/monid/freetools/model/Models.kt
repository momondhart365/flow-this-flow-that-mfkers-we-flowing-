package ai.monid.freetools.model

import kotlinx.serialization.Serializable

/** Where a form field is sent in `POST /v1/run` -> `input`. */
enum class FieldLocation { PATH, QUERY, BODY }

/** The widget / value kind of a form field. */
enum class FieldType { TEXT, NUMBER, BOOLEAN, ENUM, MULTILINE, JSON }

/** A bundled fallback form field (used only when /v1/inspect returns no schema for it). */
data class FieldSpec(
    val name: String,
    val location: FieldLocation = FieldLocation.BODY,
    val type: FieldType = FieldType.TEXT,
    val required: Boolean = false,
    val hint: String = "",
    val defaultValue: String = "",
    val options: List<String> = emptyList(),
)

/** One free endpoint of the bundled offline catalog. */
data class ToolSpec(
    val provider: String,
    val endpoint: String,
    val displayName: String,
    val description: String,
    val pathParams: List<String> = emptyList(),
    val quota: String = "",
    val fallbackFields: List<FieldSpec> = emptyList(),
) {
    val key: String get() = "$provider|$endpoint"
    val isFree: Boolean get() = endpoint.startsWith("/free/")
}

/** A renderable form field, produced by [ai.monid.freetools.data.SchemaFormMapper]. */
data class FormField(
    val name: String,
    val location: FieldLocation,
    val type: FieldType,
    val required: Boolean = false,
    val title: String = name,
    val description: String = "",
    val placeholder: String = "",
    val defaultValue: String = "",
    val options: List<String> = emptyList(),
    val isArray: Boolean = false,
)

/** One finished run, persisted in history (newest first, capped at 50). */
@Serializable
data class RunRecord(
    val id: String,
    val provider: String,
    val endpoint: String,
    val displayName: String,
    val inputSummary: String,
    val outputText: String,
    val status: String,
    val costUsd: Double = 0.0,
    val errorMessage: String? = null,
    val createdAt: Long,
)
