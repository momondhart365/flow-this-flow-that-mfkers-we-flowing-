package ai.monid.freetools

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.ui.Modifier
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import ai.monid.freetools.ui.HistoryRoute
import ai.monid.freetools.ui.HomeRoute
import ai.monid.freetools.ui.SettingsRoute
import ai.monid.freetools.ui.theme.MonidTheme

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val container = (application as MonidApp).container
        setContent {
            MonidTheme {
                Surface(
                    modifier = Modifier.fillMaxSize(),
                    color = MaterialTheme.colorScheme.background,
                ) {
                    val navController = rememberNavController()
                    NavHost(navController = navController, startDestination = "home") {
                        composable("home") {
                            HomeRoute(container = container, navController = navController)
                        }
                        composable("history") {
                            HistoryRoute(
                                container = container,
                                onBack = { navController.popBackStack() },
                                onOpenHome = {
                                    navController.popBackStack("home", inclusive = false)
                                },
                            )
                        }
                        composable("settings") {
                            SettingsRoute(
                                container = container,
                                onBack = { navController.popBackStack() },
                            )
                        }
                    }
                }
            }
        }
    }
}
