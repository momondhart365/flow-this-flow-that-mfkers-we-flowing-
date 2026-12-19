package ai.monid.freetools.data

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import retrofit2.Response
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Query

/** The single JSON configuration used everywhere (lenient to server evolution). */
val MonidJson: Json = Json {
    ignoreUnknownKeys = true
    explicitNulls = false
    encodeDefaults = true
    isLenient = true
    coerceInputValues = true
}

// ---------------------------------------------------------------- requests

@Serializable
data class InspectRequest(
    val provider: String,
    val endpoint: String,
)

/**
 * `maxCost` is ALWAYS 0 for this app: only free endpoints are listed and the field is a
 * non-nullable Int with a single constant used by every caller ([MAX_COST_FREE]).
 * A JSON `0` is serialized literally, so the wire body always carries `"maxCost":0`.
 */
@Serializable
data class RunRequest(
    val provider: String,
    val endpoint: String,
    val maxCost: Int = MAX_COST_FREE,
    val input: RunInput = RunInput(),
) {
    companion object {
        /** The only value `maxCost` may ever take in this app. */
        const val MAX_COST_FREE: Int = 0
    }
}

@Serializable
data class RunInput(
    val body: Map<String, JsonElement>? = null,
    val queryParams: Map<String, JsonElement>? = null,
    val pathParams: Map<String, JsonElement>? = null,
) {
    val isEmpty: Boolean get() = body.isNullOrEmpty() && queryParams.isNullOrEmpty() && pathParams.isNullOrEmpty()
}

// ---------------------------------------------------------------- responses

@Serializable
data class OfferDto(
    val label: String? = null,
    val limits: String? = null,
    val regularEndpoint: String? = null,
)

@Serializable
data class EndpointInputDto(
    val pathParams: JsonElement? = null,
    val queryParams: JsonElement? = null,
    val body: JsonElement? = null,
    val bodyType: String? = null,
)

@Serializable
data class InspectResponse(
    val provider: String = "",
    val providerName: String? = null,
    val endpoint: String = "",
    val description: String? = null,
    val summary: String? = null,
    val offer: OfferDto? = null,
    val tags: List<String> = emptyList(),
    val input: EndpointInputDto? = null,
)

@Serializable
data class ProviderResponseDto(
    val httpStatus: Int? = null,
    val error: JsonElement? = null,
)

@Serializable
data class CostDto(
    val value: Double? = null,
    val currency: String? = null,
)

@Serializable
data class RunResponse(
    val runId: String = "",
    val status: String = "",
    val provider: String = "",
    val endpoint: String = "",
    val output: JsonElement? = null,
    val providerResponse: ProviderResponseDto? = null,
    val reason: String? = null,
    val error: JsonElement? = null,
    val cost: CostDto? = null,
    val resultCount: Double? = null,
)

/** Error envelope used by the API on 4xx/5xx (`{code, message, errorCode}`). */
@Serializable
data class ApiErrorDto(
    val code: Int? = null,
    val message: String? = null,
    val errorCode: String? = null,
)

@Serializable
data class MoneyDto(
    val value: Double = 0.0,
    val currency: String = "USD",
)

@Serializable
data class WalletBalanceResponse(
    val balance: MoneyDto = MoneyDto(),
    val held: MoneyDto? = null,
)

@Serializable
data class AuthCredentialDto(
    val kind: String? = null,
)

@Serializable
data class AuthWorkspaceDto(
    val workspaceId: String? = null,
    val name: String? = null,
)

@Serializable
data class AuthUserDto(
    val userId: String? = null,
    val email: String? = null,
)

@Serializable
data class WhoamiResponse(
    val credential: AuthCredentialDto? = null,
    val workspace: AuthWorkspaceDto? = null,
    val user: AuthUserDto? = null,
)

/** Card returned by the public registry listing (`GET /public/v1/endpoints`). */
@Serializable
data class PublicEndpointCard(
    val provider: String = "",
    val providerDisplayName: String? = null,
    val endpoint: String = "",
    val displayName: String = "",
    val displayDescription: String = "",
    val offer: OfferDto? = null,
    val tags: List<String> = emptyList(),
)

@Serializable
data class PublicEndpointsResponse(
    val items: List<PublicEndpointCard> = emptyList(),
    val total: Int? = null,
)

// ---------------------------------------------------------------- api

interface MonidApi {
    @POST("v1/inspect")
    suspend fun inspect(@Body body: InspectRequest): InspectResponse

    @POST("v1/run")
    suspend fun run(@Body body: RunRequest): Response<RunResponse>

    @GET("v1/wallet/balance")
    suspend fun balance(): WalletBalanceResponse

    @GET("v1/auth/whoami")
    suspend fun whoami(): WhoamiResponse

    /** Public listing (no auth needed): the authoritative refresh of the bundled catalog. */
    @GET("public/v1/endpoints")
    suspend fun publicEndpoints(
        @Query("tags") tags: String = "free",
        @Query("provider") provider: String? = null,
        @Query("limit") limit: Int = 100,
    ): PublicEndpointsResponse
}
