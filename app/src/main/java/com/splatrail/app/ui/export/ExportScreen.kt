package com.splatrail.app.ui.export

import android.content.Intent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.FolderZip
import androidx.compose.material.icons.filled.IosShare
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.splatrail.app.SplatrailApp
import com.splatrail.app.export.ExportOptions
import com.splatrail.app.export.SessionExporter
import com.splatrail.app.ui.theme.Palette
import kotlinx.coroutines.launch
import java.util.Locale

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ExportScreen(sessionId: Long, onBack: () -> Unit) {
    val context = LocalContext.current
    val app = context.applicationContext as SplatrailApp
    val exporter = remember { SessionExporter(context.applicationContext, app.repository) }
    val session by app.repository.dao.observeSession(sessionId).collectAsStateWithLifecycle(initialValue = null)
    val keyframes by app.repository.dao.observeKeyframes(sessionId).collectAsStateWithLifecycle(initialValue = emptyList())
    val scope = rememberCoroutineScope()

    var includePoints by remember { mutableStateOf(true) }
    var applyScale by remember { mutableStateOf(true) }
    var busy by remember { mutableStateOf(false) }
    var progress by remember { mutableFloatStateOf(0f) }
    var result by remember { mutableStateOf<String?>(null) }
    val options = ExportOptions(includePoints, applyScale)

    fun run(doneText: String?, block: suspend () -> Unit) {
        if (busy) return
        busy = true
        progress = 0f
        result = null
        scope.launch {
            result = try {
                block()
                doneText
            } catch (e: Exception) {
                "Export failed: ${e.message ?: e.javaClass.simpleName}"
            }
            busy = false
        }
    }

    val saveZip = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/zip")) { uri ->
        if (uri != null) run("Zip saved") { exporter.writeZipTo(sessionId, uri, options) { progress = it } }
    }
    val saveFolder = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri != null) run("Saved to the chosen folder") { exporter.writeFolder(sessionId, uri, options) { progress = it } }
    }

    Scaffold(
        containerColor = Palette.Background,
        topBar = {
            TopAppBar(
                title = { Text("Export") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back") } },
                colors = TopAppBarDefaults.topAppBarColors(containerColor = Palette.Background),
            )
        },
    ) { padding ->
        Column(
            Modifier.fillMaxSize().padding(padding).verticalScroll(rememberScrollState()),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Column(Modifier.widthIn(max = 560.dp).padding(20.dp), verticalArrangement = Arrangement.spacedBy(18.dp)) {
                val s = session
                Column(
                    Modifier.fillMaxWidth().clip(RoundedCornerShape(18.dp)).background(Palette.Surface).padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(s?.name ?: "", fontSize = 18.sp, color = Palette.Text)
                    val first = keyframes.firstOrNull()
                    Fact("Images", "${keyframes.size}" + (first?.let { "  ·  ${it.width} × ${it.height}" } ?: ""))
                    Fact("Poses", "ARCore" + if (s?.loopClosed == true) ", loop closed" else "")
                    Fact("Exposure", if (s?.exposureLocked == true) "Locked" else "Auto")
                    Fact("Seed points", (s?.pointCount ?: 0).toString())
                    if (s != null && s.scaleFactor != 1f) Fact("Measured scale", String.format(Locale.US, "× %.4f", s.scaleFactor))
                }

                Text(
                    "Contains images/, a COLMAP text model in sparse/0/ and transforms.json. Opens directly in Nerfstudio, gsplat, the original 3DGS code and Postshot.",
                    color = Palette.TextDim, fontSize = 14.sp,
                )

                Toggle("Include seed point cloud", "points3D.txt and sparse_pc.ply, for initialising the splats", includePoints) { includePoints = it }
                if (s != null && s.scaleFactor != 1f) {
                    Toggle("Apply measured scale", "Rescale poses and points to real-world metres", applyScale) { applyScale = it }
                }

                if (busy) {
                    LinearProgressIndicator(progress = { progress }, modifier = Modifier.fillMaxWidth())
                    Text("Packing ${(progress * 100).toInt()}%", color = Palette.TextDim, fontSize = 13.sp)
                }
                result?.let { Text(it, color = if (it.startsWith("Export failed")) Palette.Rejected else Palette.Good) }

                val enabled = !busy && keyframes.isNotEmpty()
                Button(
                    onClick = {
                        run(null) {
                            val intent = exporter.shareIntent(sessionId, options) { progress = it }
                            context.startActivity(Intent.createChooser(intent, "Share scan"))
                        }
                    },
                    enabled = enabled, modifier = Modifier.fillMaxWidth().height(60.dp),
                ) { ButtonLabel(Icons.Filled.IosShare, "Share zip") }
                OutlinedButton(
                    onClick = { saveZip.launch((s?.name ?: "scan").replace(Regex("[^A-Za-z0-9._-]+"), "_") + ".zip") },
                    enabled = enabled, modifier = Modifier.fillMaxWidth().height(56.dp),
                ) { ButtonLabel(Icons.Filled.FolderZip, "Save zip as…") }
                OutlinedButton(
                    onClick = { saveFolder.launch(null) },
                    enabled = enabled, modifier = Modifier.fillMaxWidth().height(56.dp),
                ) { ButtonLabel(Icons.Filled.Folder, "Save as folder…") }
            }
        }
    }
}

@Composable
private fun ButtonLabel(icon: ImageVector, text: String) {
    Icon(icon, null)
    Spacer(Modifier.width(10.dp))
    Text(text, fontSize = 16.sp)
}

@Composable
private fun Fact(label: String, value: String) {
    Row(Modifier.fillMaxWidth()) {
        Text(label, color = Palette.TextDim, fontSize = 14.sp, modifier = Modifier.width(120.dp))
        Text(value, color = Palette.Text, fontSize = 14.sp)
    }
}

@Composable
private fun Toggle(title: String, help: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f).padding(end = 16.dp)) {
            Text(title, color = Palette.Text, fontSize = 16.sp)
            Text(help, color = Palette.TextDim, fontSize = 13.sp)
        }
        Switch(checked = checked, onCheckedChange = onChange)
    }
}
