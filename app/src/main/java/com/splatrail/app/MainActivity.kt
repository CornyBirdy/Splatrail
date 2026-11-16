package com.splatrail.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.Surface
import androidx.compose.ui.Modifier
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.splatrail.app.ui.capture.CaptureScreen
import com.splatrail.app.ui.export.ExportScreen
import com.splatrail.app.ui.home.HomeScreen
import com.splatrail.app.ui.home.SettingsScreen
import com.splatrail.app.ui.review.ReviewScreen
import com.splatrail.app.ui.theme.Palette
import com.splatrail.app.ui.theme.SplatrailTheme

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        setContent {
            SplatrailTheme {
                Surface(Modifier.fillMaxSize(), color = Palette.Background) {
                    val nav = rememberNavController()
                    val idArg = listOf(navArgument("id") { type = NavType.LongType })
                    NavHost(nav, startDestination = "home") {
                        composable("home") {
                            HomeScreen(
                                onNewScan = { nav.navigate("capture") },
                                onOpen = { nav.navigate("review/$it") },
                                onSettings = { nav.navigate("settings") },
                            )
                        }
                        composable("settings") { SettingsScreen(onBack = { nav.popBackStack() }) }
                        composable("capture") {
                            CaptureScreen(
                                onClose = { sessionId ->
                                    nav.popBackStack()
                                    if (sessionId != null) nav.navigate("review/$sessionId")
                                },
                            )
                        }
                        composable("review/{id}", arguments = idArg) { entry ->
                            val id = entry.arguments?.getLong("id") ?: 0L
                            ReviewScreen(
                                sessionId = id,
                                onBack = { nav.popBackStack() },
                                onExport = { nav.navigate("export/$id") },
                            )
                        }
                        composable("export/{id}", arguments = idArg) { entry ->
                            ExportScreen(
                                sessionId = entry.arguments?.getLong("id") ?: 0L,
                                onBack = { nav.popBackStack() },
                            )
                        }
                    }
                }
            }
        }
    }
}
