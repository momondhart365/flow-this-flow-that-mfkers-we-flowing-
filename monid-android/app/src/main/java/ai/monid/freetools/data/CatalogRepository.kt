package ai.monid.freetools.data

import ai.monid.freetools.model.FieldLocation
import ai.monid.freetools.model.FieldSpec
import ai.monid.freetools.model.FieldType
import ai.monid.freetools.model.ToolSpec
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Holds the tool list: the bundled offline catalog, refreshed from the public registry
 * (`GET /public/v1/endpoints?tags=free`, unauthenticated) and merged per endpoint so the
 * live `offer.limits` quota text replaces the bundled fallback.
 */
class CatalogRepository(
    private val api: MonidApi,
    bundled: List<ToolSpec> = ToolCatalog.tools,
) {
    private val _tools = MutableStateFlow(bundled)
    val tools: StateFlow<List<ToolSpec>> = _tools.asStateFlow()

    private val _refreshing = MutableStateFlow(false)
    val refreshing: StateFlow<Boolean> = _refreshing.asStateFlow()

    private val _refreshError = MutableStateFlow<String?>(null)
    val refreshError: StateFlow<String?> = _refreshError.asStateFlow()

    /** Fetches the public free-endpoint listing and merges it into the current list. */
    suspend fun refresh(): Result<Int> {
        _refreshing.value = true
        return try {
            val cards = linkedMapOf<String, PublicEndpointCard>()
            val page = api.publicEndpoints(tags = "free", limit = 100)
            page.items.forEach { cards[it.provider + "|" + it.endpoint] = it }
            if ((page.total ?: cards.size) > cards.size) {
                // Server caps a page below the total: fetch each provider separately.
                for (provider in ToolCatalog.providerOrder) {
                    api.publicEndpoints(tags = "free", provider = provider, limit = 100).items
                        .forEach { cards[it.provider + "|" + it.endpoint] = it }
                }
            }
            val cardList = cards.values.toList()
            val merged = merge(ToolCatalog.tools, cardList)
            _tools.value = merged
            _refreshError.value = null
            Result.success(merged.size)
        } catch (t: Throwable) {
            _refreshError.value = MonidErrorMapper.mapException(t).title
            Result.failure(t)
        } finally {
            _refreshing.value = false
        }
    }

    companion object {
        private val PATH_PARAM_RE = Regex("\\{([^}]+)}")

        /**
         * Pure merge: bundled entries win for Indonesian descriptions and fallback fields;
         * live cards update quota text and names, and add any free endpoint not yet bundled.
         */
        fun merge(bundled: List<ToolSpec>, cards: List<PublicEndpointCard>): List<ToolSpec> {
            val byKey = LinkedHashMap<String, ToolSpec>()
            for (t in bundled) byKey[t.key] = t

            for (card in cards) {
                if (card.provider !in ToolCatalog.providerOrder) continue
                if (card.tags.isNotEmpty() && "free" !in card.tags) continue
                val key = card.provider + "|" + card.endpoint
                val existing = byKey[key]
                if (existing != null) {
                    byKey[key] = existing.copy(
                        quota = card.offer?.limits?.takeIf { it.isNotBlank() } ?: existing.quota,
                        displayName = card.displayName.takeIf { it.isNotBlank() } ?: existing.displayName,
                    )
                } else {
                    val pathParams = PATH_PARAM_RE.findAll(card.endpoint).map { it.groupValues[1] }.toList()
                    byKey[key] = ToolSpec(
                        provider = card.provider,
                        endpoint = card.endpoint,
                        displayName = card.displayName.ifBlank { card.endpoint },
                        description = card.displayDescription.ifBlank { card.endpoint },
                        pathParams = pathParams,
                        quota = card.offer?.limits.orEmpty(),
                        fallbackFields = pathParams.map { p ->
                            FieldSpec(
                                name = p,
                                location = FieldLocation.PATH,
                                type = FieldType.TEXT,
                                required = true,
                                hint = "",
                            )
                        },
                    )
                }
            }
            return byKey.values.sortedWith(
                compareBy<ToolSpec> { ToolCatalog.providerOrder.indexOf(it.provider) }.thenBy { it.endpoint },
            )
        }
    }
}
