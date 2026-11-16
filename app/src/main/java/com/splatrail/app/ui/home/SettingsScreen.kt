package com.splatrail.app.ui.home

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.splatrail.app.SplatrailApp
import com.splatrail.app.data.CaptureSettings
import com.splatrail.app.data.StillResolution
import com.splatrail.app.ui.theme.Palette
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(onBack: () -> Unit) {
    val app = LocalContext.current.applicationContext as SplatrailApp
    val stored by app.settings.settings.collectAsStateWithLifecycle(initialValue = null)
    val scope = rememberCoroutineScope()
    val s = stored
    fun save(n: CaptureSettings) { scope.launch { app.settings.update(n) } }

    Scaffold(
        containerColor = Palette.Background,
        topBar = {
            TopAppBar(
                title = { Text("Capture settings") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back") } },
                colors = TopAppBarDefaults.topAppBarColors(containerColor = Palette.Background),
            )
        },
    ) { padding ->
        if (s == null) return@Scaffold
        Column(
            Modifier.fillMaxSize().padding(padding).verticalScroll(rememberScrollState()),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Column(Modifier.widthIn(max = 560.dp).padding(horizontal = 20.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(22.dp)) {
                SliderRow(
                    "New keyframe after moving", "${s.moveThresholdCm.roundToInt()} cm",
                    "Smaller means more photos and more overlap. 5 to 10 cm suits objects, 15 to 30 cm suits rooms.",
                    s.moveThresholdCm, 3f..40f,
                ) { save(s.copy(moveThresholdCm = it.roundToInt().toFloat())) }
                SliderRow(
                    "…or after turning", "${s.rotateThresholdDeg.roundToInt()}°",
                    "Angle the camera must rotate before another keyframe is taken.",
                    s.rotateThresholdDeg, 3f..25f,
                ) { save(s.copy(rotateThresholdDeg = it.roundToInt().toFloat())) }
                SliderRow(
                    "Blur rejection", "${(s.blurStrictness * 100).roundToInt()}%",
                    "How much softer than its neighbours a frame may be before it is thrown away.",
                    s.blurStrictness, 0f..1f,
                ) { save(s.copy(blurStrictness = (it * 20).roundToInt() / 20f)) }

                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Still resolution", color = Palette.Text, fontSize = 16.sp)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        StillResolution.entries.forEach { r ->
                            FilterChip(
                                selected = s.stillResolution == r,
                                onClick = { save(s.copy(stillResolution = r)) },
                                label = { Text(r.label) },
                            )
                        }
                    }
                    Text(
                        "4K class keeps AR tracking smooth on most phones. Sensor max saves the largest frame the camera streams (about 12 MP). AR frame saves ARCore's own image and always works.",
                        color = Palette.TextDim, fontSize = 13.sp,
                    )
                }

                SwitchRow(
                    "Lock exposure, focus and white balance",
                    "Frozen when recording starts so every photo matches. Aim at your subject before you press record.",
                    s.lockExposure,
                ) { save(s.copy(lockExposure = it)) }
                SwitchRow(
                    "Depth point cloud",
                    "Shows what has been seen and seeds points3D.txt. Uses the ARCore Depth API where the phone supports it.",
                    s.depthPoints,
                ) { save(s.copy(depthPoints = it)) }
                SwitchRow(
                    "Compatibility mode",
                    "Plain ARCore camera: no locks, AR-resolution photos. Try this if the camera view stays black.",
                    s.compatibilityMode,
                ) { save(s.copy(compatibilityMode = it)) }
            }
        }
    }
}

@Composable
private fun SliderRow(
    title: String, value: String, help: String,
    current: Float, range: ClosedFloatingPointRange<Float>, onChange: (Float) -> Unit,
) {
    Column {
        Row {
            Text(title, color = Palette.Text, fontSize = 16.sp, modifier = Modifier.weight(1f))
            Text(value, color = Palette.Accent, fontSize = 16.sp)
        }
        Slider(value = current, onValueChange = onChange, valueRange = range)
        Text(help, color = Palette.TextDim, fontSize = 13.sp)
    }
}

@Composable
private fun SwitchRow(title: String, help: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f).padding(end = 16.dp)) {
            Text(title, color = Palette.Text, fontSize = 16.sp)
            Text(help, color = Palette.TextDim, fontSize = 13.sp)
        }
        Switch(checked = checked, onCheckedChange = onChange)
    }
}
