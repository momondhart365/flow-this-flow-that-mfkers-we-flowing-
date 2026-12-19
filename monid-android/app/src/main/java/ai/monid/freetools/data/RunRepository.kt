package ai.monid.freetools.data

import ai.monid.freetools.model.FormField
import ai.monid.freetools.model.RunRecord
import ai.monid.freetools.model.ToolSpec
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import retrofit2.HttpException

/** Result of one `/v1/run` attempt. */
sealed interface RunOutcome {
    data class Success(val record: RunRecord) : RunOutcome
    data class Error(val error: MappedError) : RunOutcome
    data class Validation(val errors: Map<String, String>) : RunOutcome
}

/**
 * Runs a tool through `POST /v1/run` with a hard `maxCost 0`, maps errors, and appends every
 * finished run to history.
 */
class RunRepository(
    private val api: MonidApi,
    private val settings: SettingsStore,
    private val clock: () -> Long = { System.currentTimeMillis() },
) {
    private val inspectCache = ConcurrentHashMap<String, EndpointInputDto>()
    private val pretty = Json { prettyPrint = true }
    private val seq = AtomicLong(0)

    /** Inspect is cached per endpoint for the life of the repository. */
    suspend fun inspect(spec: ToolSpec): EndpointInputDto? {
        inspectCache[spec.key]?.let { return it }
        return withContext(Dispatchers.IO) {
            runCatching {
                api.inspect(InspectRequest(spec.provider, spec.endpoint))
            }.getOrNull()?.input?.also { inspectCache[spec.key] = it }
        }
    }

    suspend fun run(spec: ToolSpec, fields: List<FormField>, values: Map<String, String>): RunOutcome {
        val errors = SchemaFormMapper.validate(fields, values)
        if (errors.isNotEmpty()) return RunOutcome.Validation(errors)

        val built = SchemaFormMapper.buildInput(fields, values)
        val request = RunRequest(
            provider = spec.provider,
            endpoint = spec.endpoint,
            maxCost = RunRequest.MAX_COST_FREE,
            input = built.toRunInput(),
        )

        val response = try {
            withContext(Dispatchers.IO) { api.run(request) }
        } catch (t: Throwable) {
            return RunOutcome.Error(mapThrowable(t, spec))
        }

        if (!response.isSuccessful) {
            val body = runCatching { response.errorBody()?.string() }.getOrNull()
            val dto = body?.let { runCatching { MonidJson.decodeFromString(ApiErrorDto.serializer(), it) }.getOrNull() }
            val mapped = MonidErrorMapper.mapStatus(
                status = response.code(),
                errorCode = dto?.errorCode,
                serverMessage = dto?.message ?: body?.take(300),
                quotaHint = spec.quota,
            )
            return RunOutcome.Error(mapped)
        }

        val run = response.body() ?: return RunOutcome.Error(MonidErrorMapper.unknown("Respons server kosong."))
        return handleRunResponse(spec, run, built, request)
    }

    private suspend fun handleRunResponse(
        spec: ToolSpec,
        run: RunResponse,
        built: BuiltInput,
        request: RunRequest,
    ): RunOutcome {
        val providerStatus = run.providerResponse?.httpStatus
        val providerMessage = MonidErrorMapper.messageFromJson(run.providerResponse?.error)
            ?: MonidErrorMapper.messageFromJson(run.error)

        if (providerStatus != null && providerStatus >= 400) {
            return RunOutcome.Error(
                MonidErrorMapper.mapStatus(providerStatus, null, providerMessage, spec.quota),
            )
        }

        when (run.status.uppercase()) {
            "COMPLETED" -> {
                val outputText = formatOutput(run.output)
                val record = RunRecord(
                    id = "run-" + clock() + "-" + seq.incrementAndGet(),
                    provider = spec.provider,
                    endpoint = SchemaFormMapper.substitutePath(spec.endpoint, built.pathParams),
                    displayName = spec.displayName,
                    inputSummary = summarize(request),
                    outputText = outputText,
                    status = run.status,
                    costUsd = run.cost?.value ?: 0.0,
                    errorMessage = null,
                    createdAt = clock(),
                )
                settings.addRun(record)
                return RunOutcome.Success(record)
            }

            "FAILED" -> return RunOutcome.Error(
                MonidErrorMapper.unknown(providerMessage ?: "Provider gagal menjalankan tool."),
            )

            "BLOCKED" -> return RunOutcome.Error(
                MappedError(
                    kind = ErrorKind.PAID,
                    title = "Permintaan diblokir",
                    message = MonidErrorMapper.sanitize(run.reason ?: providerMessage ?: "Permintaan ditolak oleh kontrol workspace."),
                    nextStep = "Periksa saldo dan batas workspace di Monid, lalu coba tool gratis lain.",
                ),
            )

            "TIMED_OUT" -> return RunOutcome.Error(MonidErrorMapper.timeout())

            "STOPPED" -> return RunOutcome.Error(
                MonidErrorMapper.unknown(providerMessage ?: "Run dihentikan sebelum selesai."),
            )

            // READY / RUNNING / STOPPING: the run was accepted asynchronously (202).
            else -> return RunOutcome.Error(
                MappedError(
                    kind = ErrorKind.UNKNOWN,
                    title = "Masih diproses",
                    message = "Server menerima run ini untuk diproses (status ${run.status}), ambil lagi nanti.",
                    nextStep = "Coba lagi beberapa saat lagi.",
                ),
            )
        }
    }

    private fun mapThrowable(t: Throwable, spec: ToolSpec): MappedError = when (t) {
        is HttpException -> {
            val body = runCatching { t.response()?.errorBody()?.string() }.getOrNull()
            val dto = body?.let { runCatching { MonidJson.decodeFromString(ApiErrorDto.serializer(), it) }.getOrNull() }
            MonidErrorMapper.mapStatus(t.code(), dto?.errorCode, dto?.message ?: body?.take(300), spec.quota)
        }

        else -> MonidErrorMapper.mapException(t, spec.quota)
    }

    private fun formatOutput(output: JsonElement?): String {
        if (output == null || output is JsonNull) return "(tidak ada output)"
        val text = runCatching { pretty.encodeToString(JsonElement.serializer(), output) }
            .getOrElse { output.toString() }
        return if (text.length > MAX_OUTPUT_CHARS) {
            text.take(MAX_OUTPUT_CHARS) + "\n… (output dipotong, ${text.length - MAX_OUTPUT_CHARS} karakter lagi)"
        } else {
            text
        }
    }

    private fun summarize(request: RunRequest): String {
        val parts = mutableListOf<String>()
        request.input.pathParams?.forEach { (k, v) -> parts += "$k=${(v as? kotlinx.serialization.json.JsonPrimitive)?.content ?: v}" }
        request.input.queryParams?.forEach { (k, v) -> parts += "$k=${(v as? kotlinx.serialization.json.JsonPrimitive)?.content ?: v}" }
        request.input.body?.forEach { (k, v) ->
            val value = (v as? kotlinx.serialization.json.JsonPrimitive)?.content ?: v.toString()
            parts += "$k=${if (value.length > 60) value.take(60) + "…" else value}"
        }
        return parts.joinToString(" · ")
    }

    companion object {
        private const val MAX_OUTPUT_CHARS = 200_000
    }
}
