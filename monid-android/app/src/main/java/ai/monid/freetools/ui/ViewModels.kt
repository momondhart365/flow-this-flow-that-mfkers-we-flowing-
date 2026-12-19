package ai.monid.freetools.ui

import ai.monid.freetools.data.CatalogRepository
import ai.monid.freetools.data.KeyProvider
import ai.monid.freetools.data.KeySource
import ai.monid.freetools.data.MappedError
import ai.monid.freetools.data.RunOutcome
import ai.monid.freetools.data.RunRepository
import ai.monid.freetools.data.SchemaFormMapper
import ai.monid.freetools.data.SettingsRepository
import ai.monid.freetools.data.WalletRepository
import ai.monid.freetools.model.FormField
import ai.monid.freetools.model.RunRecord
import ai.monid.freetools.model.ToolSpec
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

data class WalletUiState(
    val loading: Boolean = false,
    val balanceText: String? = null,
    val error: String? = null,
)

class ToolListViewModel(
    private val catalogRepository: CatalogRepository,
    private val walletRepository: WalletRepository,
) : ViewModel() {

    private val _query = MutableStateFlow("")
    val query: StateFlow<String> = _query.asStateFlow()

    private val _providerFilter = MutableStateFlow<String?>(null)
    val providerFilter: StateFlow<String?> = _providerFilter.asStateFlow()

    val tools: StateFlow<List<ToolSpec>> = combine(
        catalogRepository.tools,
        _query,
        _providerFilter,
    ) { tools, query, provider ->
        filter(tools, query, provider)
    }.stateIn(viewModelScope, SharingStarted.Eagerly, filter(catalogRepository.tools.value, "", null))

    val refreshing: StateFlow<Boolean> = catalogRepository.refreshing
    val refreshError: StateFlow<String?> = catalogRepository.refreshError

    private val _wallet = MutableStateFlow(WalletUiState())
    val wallet: StateFlow<WalletUiState> = _wallet.asStateFlow()

    fun onQueryChange(value: String) {
        _query.value = value
    }

    fun onProviderSelect(provider: String?) {
        _providerFilter.value = provider
    }

    fun refreshAll() {
        viewModelScope.launch {
            catalogRepository.refresh()
            loadWallet()
        }
    }

    fun loadWallet() {
        if (_wallet.value.loading) return
        _wallet.value = _wallet.value.copy(loading = true, error = null)
        viewModelScope.launch {
            val result = walletRepository.load()
            _wallet.value = result.fold(
                onSuccess = { balance ->
                    WalletUiState(
                        loading = false,
                        balanceText = formatBalance(balance.value, balance.currency),
                        error = null,
                    )
                },
                onFailure = { t ->
                    WalletUiState(
                        loading = false,
                        balanceText = _wallet.value.balanceText,
                        error = walletRepository.mapError(t).title,
                    )
                },
            )
        }
    }

    companion object {
        fun filter(tools: List<ToolSpec>, query: String, provider: String?): List<ToolSpec> {
            val q = query.trim().lowercase()
            return tools.filter { tool ->
                val providerOk = provider == null || tool.provider == provider
                val queryOk = q.isEmpty() ||
                    tool.displayName.lowercase().contains(q) ||
                    tool.endpoint.lowercase().contains(q) ||
                    tool.description.lowercase().contains(q) ||
                    tool.provider.lowercase().contains(q) ||
                    providerDisplayName(tool.provider).lowercase().contains(q) ||
                    tool.quota.lowercase().contains(q)
                providerOk && queryOk
            }
        }

        fun formatBalance(value: Double, currency: String): String {
            val symbol = if (currency.equals("USD", ignoreCase = true)) "$" else "$currency "
            return "Saldo " + symbol + String.format(java.util.Locale.US, "%.2f", value)
        }

        private fun providerDisplayName(provider: String): String = when (provider) {
            "tinyfish" -> "TinyFish"
            "sft" -> "Simple Free Tools"
            "defillama" -> "DefiLlama"
            else -> provider
        }
    }
}

/** State of the schema-driven form sheet for one tool. */
data class ToolFormState(
    val loadingSchema: Boolean = true,
    val fields: List<FormField> = emptyList(),
    val values: Map<String, String> = emptyMap(),
    val errors: Map<String, String> = emptyMap(),
    val running: Boolean = false,
    val result: RunRecord? = null,
    val error: MappedError? = null,
    val schemaFromInspect: Boolean = false,
)

class ToolFormViewModel(
    val spec: ToolSpec,
    private val runRepository: RunRepository,
) : ViewModel() {

    private val _state = MutableStateFlow(
        ToolFormState(fields = SchemaFormMapper.fieldsFor(spec, null), loadingSchema = true),
    )
    val state: StateFlow<ToolFormState> = _state.asStateFlow()

    init {
        loadSchema()
    }

    fun loadSchema() {
        _state.update { it.copy(loadingSchema = true) }
        viewModelScope.launch {
            val input = runRepository.inspect(spec)
            val fields = SchemaFormMapper.fieldsFor(spec, input)
            _state.update { current ->
                current.copy(
                    loadingSchema = false,
                    fields = fields,
                    schemaFromInspect = input != null,
                    values = fields.associate { it.name to (current.values[it.name] ?: it.defaultValue) },
                )
            }
        }
    }

    fun onValueChange(name: String, value: String) {
        _state.update {
            it.copy(
                values = it.values + (name to value),
                errors = it.errors - name,
                error = null,
            )
        }
    }

    fun run() {
        val current = _state.value
        if (current.running) return
        _state.update { it.copy(running = true, error = null, errors = emptyMap(), result = null) }
        viewModelScope.launch {
            when (val outcome = runRepository.run(spec, current.fields, current.values)) {
                is RunOutcome.Success -> _state.update {
                    it.copy(running = false, result = outcome.record, error = null)
                }

                is RunOutcome.Error -> _state.update {
                    it.copy(running = false, error = outcome.error)
                }

                is RunOutcome.Validation -> _state.update {
                    it.copy(running = false, errors = outcome.errors)
                }
            }
        }
    }

    fun dismissError() {
        _state.update { it.copy(error = null) }
    }

    fun clearResult() {
        _state.update { it.copy(result = null, error = null, errors = emptyMap()) }
    }
}

class HistoryViewModel(private val settingsRepository: SettingsRepository) : ViewModel() {
    val history: StateFlow<List<RunRecord>> = settingsRepository.history
        .stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())

    fun clearHistory() {
        viewModelScope.launch { settingsRepository.clearHistory() }
    }
}

data class SettingsUiState(
    val input: String = "",
    val overrideActive: Boolean = false,
    val overrideMasked: String = "",
    val effectiveMasked: String = "",
    val embeddedPresent: Boolean = false,
    val source: KeySource = KeySource.NONE,
    val savedMessage: String? = null,
)

class SettingsViewModel(
    private val settingsRepository: SettingsRepository,
    private val keyProvider: KeyProvider,
) : ViewModel() {

    private val _input = MutableStateFlow("")
    private val _savedMessage = MutableStateFlow<String?>(null)

    val state: StateFlow<SettingsUiState> = combine(
        settingsRepository.keyOverride,
        _input,
        _savedMessage,
    ) { override, input, savedMessage ->
        val effective = settingsRepository.effectiveKey(override)
        SettingsUiState(
            input = input,
            overrideActive = !override.isNullOrBlank(),
            overrideMasked = settingsRepository.mask(override.orEmpty()),
            effectiveMasked = settingsRepository.mask(effective),
            embeddedPresent = settingsRepository.embeddedKey.isNotBlank(),
            source = keyProvider.source(),
            savedMessage = savedMessage,
        )
    }.stateIn(
        viewModelScope,
        SharingStarted.Eagerly,
        SettingsUiState(
            embeddedPresent = settingsRepository.embeddedKey.isNotBlank(),
            effectiveMasked = settingsRepository.mask(settingsRepository.embeddedKey),
            source = keyProvider.source(),
        ),
    )

    fun onInputChange(value: String) {
        _input.value = value
        _savedMessage.value = null
    }

    fun save() {
        val value = _input.value.trim()
        if (value.isEmpty()) {
            _savedMessage.value = "Kunci kosong — gunakan tombol \"Pakai kunci bawaan\" untuk reset."
            return
        }
        viewModelScope.launch {
            settingsRepository.saveOverride(value)
            keyProvider.setOverride(value)
            _input.value = ""
            _savedMessage.value = "Kunci API disimpan; sekarang dipakai untuk semua permintaan."
        }
    }

    fun resetToEmbedded() {
        viewModelScope.launch {
            settingsRepository.saveOverride(null)
            keyProvider.setOverride(null)
            _input.value = ""
            _savedMessage.value = if (settingsRepository.embeddedKey.isNotBlank()) {
                "Kembali memakai kunci bawaan aplikasi."
            } else {
                "Override dihapus; kunci bawaan kosong — isi kunci di sini untuk memakai tool."
            }
        }
    }

    fun clearMessage() {
        _savedMessage.value = null
    }
}
