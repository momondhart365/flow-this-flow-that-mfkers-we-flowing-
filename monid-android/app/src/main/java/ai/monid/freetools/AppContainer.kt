package ai.monid.freetools

import android.app.Application
import android.content.Context
import ai.monid.freetools.data.CatalogRepository
import ai.monid.freetools.data.DataStoreSettingsStore
import ai.monid.freetools.data.KeyProvider
import ai.monid.freetools.data.MonidClient
import ai.monid.freetools.data.RunRepository
import ai.monid.freetools.data.SettingsRepository
import ai.monid.freetools.data.SettingsStore
import ai.monid.freetools.data.WalletRepository
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.preferencesDataStoreFile
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/** Manual dependency container (no DI framework needed for an app this size). */
class AppContainer(context: Context) {
    val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    val keyProvider: KeyProvider = KeyProvider(embeddedKey = BuildConfig.MONID_API_KEY)

    val settingsStore: SettingsStore = DataStoreSettingsStore(
        PreferenceDataStoreFactory.create(
            scope = scope,
            produceFile = { context.preferencesDataStoreFile("monid_settings") },
        ),
    )

    val client: MonidClient = MonidClient(keyProvider = keyProvider)

    val catalogRepository: CatalogRepository = CatalogRepository(client.api)
    val runRepository: RunRepository = RunRepository(client.api, settingsStore)
    val walletRepository: WalletRepository = WalletRepository(client.api)
    val settingsRepository: SettingsRepository = SettingsRepository(settingsStore, BuildConfig.MONID_API_KEY)

    init {
        // Keep the interceptor's key in sync with the persisted Settings override.
        scope.launch {
            settingsStore.apiKeyOverride.collect { override -> keyProvider.setOverride(override) }
        }
    }
}

class MonidApp : Application() {
    lateinit var container: AppContainer
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this)
    }
}
