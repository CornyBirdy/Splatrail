package com.splatrail.app.ui.export

import android.content.Intent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Error
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.FolderZip
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.IosShare
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.splatrail.app.SplatrailApp
import com.splatrail.app.export.ExportOptions
import com.splatrail.app.export.GateCheck
import com.splatrail.app.export.GateFrame
import com.splatrail.app.export.GateInput
import com.splatrail.app.export.NextSteps
import com.splatrail.app.export.QualityGate
import com.splatrail.app.export.Severity
import com.splatrail.app.export.SessionExporter
import com.splatrail.app.math.Vec3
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
    var realityScan by remember { mutableStateOf(true) }
    var leaveOutFlagged by remember { mutableStateOf(true) }
    var busy by remember { mutableStateOf(false) }
    var progress by remember { mutableFloatStateOf(0f) }
    var result by remember { mutableStateOf<String?>(null) }
    /** An export waiting for "Export anyway" because the check found a serious problem. */
    var confirmAction by remember { mutableStateOf<(() -> Unit)?>(null) }

    val report = remember(keyframes, session, leaveOutFlagged) {
        val s = session
        QualityGate.evaluate(
            GateInput(
                frames = keyframes.map { GateFrame(it.id, it.pose, it.sharpness, it.meanLuma, it.clippedFraction) },
                subjectCenter = if (s?.subjectX != null && s.subjectY != null && s.subjectZ != null) Vec3(s.subjectX, s.subjectY, s.subjectZ) else null,
                subjectRadius = s?.subjectRadius,
                exposureLocked = s?.exposureLocked ?: true,
            ),
            excludeFlagged = leaveOutFlagged,
        )
    }
    val options = ExportOptions(
        includePoints, applyScale, realityScan,
        excludeIds = if (leaveOutFlagged) report.flagged.keys else emptySet(),
    )

    fun guarded(action: () -> Unit) {
        if (report.hasFailures) confirmAction = action else action()
    }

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
                    val kept = report.keptIds.size
                    val count = if (kept < keyframes.size) "$kept of ${keyframes.size}" else "${keyframes.size}"
                    Fact("Images", count + (first?.let { "  ·  ${it.width} × ${it.height}" } ?: ""))
                    Fact("Poses", "ARCore" + if (s?.loopClosed == true) ", loop closed" else "")
                    Fact("Exposure", if (s?.exposureLocked == true) "Locked" else "Auto")
                    Fact("Seed points", (s?.pointCount ?: 0).toString())
                    if (s != null && s.scaleFactor != 1f) Fact("Measured scale", String.format(Locale.US, "× %.4f", s.scaleFactor))
                }

                QualityCard(report.checks)

                Text(
                    "Contains images/, a COLMAP text model in sparse/0/ and transforms.json. Opens directly in LichtFeld Studio, Nerfstudio, gsplat, the original 3DGS code and Postshot.",
                    color = Palette.TextDim, fontSize = 14.sp,
                )

                if (report.flagged.isNotEmpty()) {
                    val n = report.flagged.size
                    Toggle(
                        "Leave out $n flagged ${if (n == 1) "photo" else "photos"}",
                        report.flagSummary().replaceFirstChar { it.uppercase() } + ". Bad photos teach the splats the wrong thing.",
                        leaveOutFlagged,
                    ) { leaveOutFlagged = it }
                }
                Toggle("Include seed point cloud", "points3D.txt and sparse_pc.ply, for initialising the splats", includePoints) { includePoints = it }
                Toggle(
                    "RealityScan pose priors",
                    "A .xmp beside each photo with ARCore's pose, so RealityScan starts aligning from it",
                    realityScan,
                ) { realityScan = it }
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
                        guarded {
                            run(null) {
                                val intent = exporter.shareIntent(sessionId, options) { progress = it }
                                context.startActivity(Intent.createChooser(intent, "Share scan"))
                            }
                        }
                    },
                    enabled = enabled, modifier = Modifier.fillMaxWidth().height(60.dp),
                ) { ButtonLabel(Icons.Filled.IosShare, "Share zip") }
                OutlinedButton(
                    onClick = { guarded { saveZip.launch((s?.name ?: "scan").replace(Regex("[^A-Za-z0-9._-]+"), "_") + ".zip") } },
                    enabled = enabled, modifier = Modifier.fillMaxWidth().height(56.dp),
                ) { ButtonLabel(Icons.Filled.FolderZip, "Save zip as…") }
                OutlinedButton(
                    onClick = { guarded { saveFolder.launch(null) } },
                    enabled = enabled, modifier = Modifier.fillMaxWidth().height(56.dp),
                ) { ButtonLabel(Icons.Filled.Folder, "Save as folder…") }

                val guide = NextSteps.Context(
                    folderName = (s?.name ?: "").replace(Regex("[^A-Za-z0-9._-]+"), "_").trim('_').ifEmpty { "splatrail_scan" },
                    seedPoints = if (includePoints) s?.pointCount ?: 0 else 0,
                    realityScanXmp = realityScan,
                    scaled = applyScale && s != null && s.scaleFactor != 1f,
                )
                Text("Next steps on your PC", color = Palette.Text, fontSize = 18.sp, modifier = Modifier.padding(top = 8.dp))
                NextSteps.all(guide).forEachIndexed { i, section -> GuideSection(section, initiallyOpen = i == 0) }
                Text("The same steps are saved in the export as NEXT_STEPS.txt.", color = Palette.TextDim, fontSize = 13.sp)
            }
        }
    }

    confirmAction?.let { action ->
        AlertDialog(
            onDismissRequest = { confirmAction = null },
            title = { Text("This scan may not train well") },
            text = {
                Text(report.checks.filter { it.severity == Severity.FAIL }.joinToString("\n\n") { "${it.title}: ${it.detail}" })
            },
            confirmButton = {
                TextButton(onClick = { confirmAction = null; action() }) { Text("Export anyway") }
            },
            dismissButton = { TextButton(onClick = { confirmAction = null }) { Text("Cancel") } },
        )
    }
}

@Composable
private fun QualityCard(checks: List<GateCheck>) {
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(18.dp)).background(Palette.Surface).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Before you export", fontSize = 16.sp, color = Palette.Text)
        checks.forEach { c ->
            val (icon, tint) = severityStyle(c.severity)
            Row(verticalAlignment = Alignment.Top) {
                Icon(icon, null, tint = tint, modifier = Modifier.size(20.dp))
                Spacer(Modifier.width(10.dp))
                Column {
                    Text(c.title, color = Palette.Text, fontSize = 14.sp)
                    Text(c.detail, color = Palette.TextDim, fontSize = 13.sp)
                }
            }
        }
    }
}

private fun severityStyle(s: Severity): Pair<ImageVector, Color> = when (s) {
    Severity.OK -> Icons.Filled.CheckCircle to Palette.Good
    Severity.INFO -> Icons.Filled.Info to Palette.Accent
    Severity.WARN -> Icons.Filled.Warning to Palette.Marginal
    Severity.FAIL -> Icons.Filled.Error to Palette.Rejected
}

@Composable
private fun GuideSection(section: NextSteps.Section, initiallyOpen: Boolean) {
    var open by remember { mutableStateOf(initiallyOpen) }
    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(18.dp)).background(Palette.Surface)) {
        Row(
            Modifier.fillMaxWidth().clickable { open = !open }.padding(16.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(section.title, color = Palette.Text, fontSize = 16.sp, modifier = Modifier.weight(1f))
            Icon(if (open) Icons.Filled.ExpandLess else Icons.Filled.ExpandMore, if (open) "Collapse" else "Expand", tint = Palette.TextDim)
        }
        if (open) {
            Column(Modifier.padding(start = 16.dp, end = 16.dp, bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                section.steps.forEachIndexed { i, step ->
                    Row {
                        Text("${i + 1}.", color = Palette.Accent, fontSize = 14.sp, modifier = Modifier.width(24.dp))
                        Text(step, color = Palette.Text, fontSize = 14.sp)
                    }
                }
                section.note?.let {
                    Text(it, color = Palette.TextDim, fontSize = 13.sp, modifier = Modifier.clip(RoundedCornerShape(10.dp)).background(Palette.SurfaceHigh).padding(12.dp))
                }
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
