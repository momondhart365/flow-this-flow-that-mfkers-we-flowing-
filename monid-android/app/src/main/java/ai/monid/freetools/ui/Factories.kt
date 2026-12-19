package ai.monid.freetools.ui

import ai.monid.freetools.AppContainer
import ai.monid.freetools.model.ToolSpec
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory

fun toolListFactory(container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
    initializer { ToolListViewModel(container.catalogRepository, container.walletRepository) }
}

fun toolFormFactory(container: AppContainer, spec: ToolSpec): ViewModelProvider.Factory = viewModelFactory {
    initializer { ToolFormViewModel(spec, container.runRepository) }
}

fun historyFactory(container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
    initializer { HistoryViewModel(container.settingsRepository) }
}

fun settingsFactory(container: AppContainer): ViewModelProvider.Factory = viewModelFactory {
    initializer { SettingsViewModel(container.settingsRepository, container.keyProvider) }
}
