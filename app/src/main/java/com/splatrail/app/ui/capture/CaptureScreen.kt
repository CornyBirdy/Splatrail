package com.splatrail.app.ui.capture

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.content.pm.PackageManager
import android.opengl.GLSurfaceView
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.ArrowForward
import androidx.compose.material.icons.filled.ArrowDownward
import androidx.compose.material.icons.filled.ArrowUpward
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.LockOpen
import androidx.compose.material.icons.filled.Loop
import androidx.compose.material.icons.filled.Straighten
import androidx.compose.material.icons.outlined.Language
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.google.ar.core.ArCoreApk
import com.google.ar.core.exceptions.UnavailableApkTooOldException
import com.google.ar.core.exceptions.UnavailableArcoreNotInstalledException
import com.google.ar.core.exceptions.UnavailableDeviceNotCompatibleException
import com.google.ar.core.exceptions.UnavailableSdkTooOldException
import com.google.ar.core.exceptions.UnavailableUserDeclinedInstallationException
import com.splatrail.app.SplatrailApp
import com.splatrail.app.ar.ArCameraSession
import com.splatrail.app.ar.ArRenderer
import com.splatrail.app.capture.ArStatus
import com.splatrail.app.capture.CaptureEngine
import com.splatrail.app.capture.CoverageDome
import com.splatrail.app.capture.DriftRisk
import com.splatrail.app.capture.HudState
import com.splatrail.app.capture.Tool
import com.splatrail.app.data.CaptureSettings
import com.splatrail.app.ui.theme.Palette
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import java.util.Locale

private fun Context.findActivity(): Activity? {
    var c: Context? = this
    while (c is ContextWrapper) {
        if (c is Activity) return c
        c = c.baseContext
    }
    return null
}

/** Everything with a lifetime tied to the capture screen: AR session, engine, GL view. */
private class CaptureHost(activity: Activity, app: SplatrailApp, settings: CaptureSettings) {
    lateinit var engine: CaptureEngine
        private set
    val cam = ArCameraSession(
        activity, settings,
        reportError = { engine.reportError(it) },
        reportNotice = { engine.notice(it) },
    )
    val glView: GLSurfaceView
    private var resumed = false

    init {
        engine = CaptureEngine(app.repository, settings, cam)
        cam.create()
        glView = GLSurfaceView(activity).apply {
            setEGLContextClientVersion(2)
            setEGLConfigChooser(8, 8, 8, 8, 16, 0)
            setRenderer(ArRenderer(activity, cam, engine))
            renderMode = GLSurfaceView.RENDERMODE_CONTINUOUSLY
            keepScreenOn = true
        }
    }

    fun resume() {
        if (resumed) return
        resumed = true
        cam.onHostResume()
        glView.onResume()
    }

    fun pause() {
        if (!resumed) return
        resumed = false
        glView.onPause()        // stops the GL thread first, so nothing below races a frame
        engine.onHostPause()
        cam.onHostPause()
    }

    fun close() {
        pause()
        cam.close()
        engine.close()
    }
}

@Composable
fun CaptureScreen(onClose: (sessionId: Long?) -> Unit) {
    val context = LocalContext.current
    val activity = remember(context) { context.findActivity() }
    val app = context.applicationContext as SplatrailApp
    val lifecycleOwner = LocalLifecycleOwner.current

    var hasCamera by remember {
        mutableStateOf(ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED)
    }
    var permissionAsked by remember { mutableStateOf(false) }
    val permissionLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        hasCamera = it
        permissionAsked = true
    }
    LaunchedEffect(Unit) { if (!hasCamera) permissionLauncher.launch(Manifest.permission.CAMERA) }

    val settings by produceState<CaptureSettings?>(null) { value = app.settings.settings.first() }
    var host by remember { mutableStateOf<CaptureHost?>(null) }
    var setupError by remember { mutableStateOf<String?>(null) }
    var installRequested by remember { mutableStateOf(false) }

    // ARCore may need to install or update Google Play Services for AR, which bounces through
    // another activity; so setup is retried on every resume until the session exists.
    DisposableEffect(lifecycleOwner, hasCamera, settings) {
        val s = settings
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_RESUME -> {
                    if (host == null && hasCamera && s != null && activity != null && setupError == null) {
                        try {
                            val status = ArCoreApk.getInstance().requestInstall(activity, !installRequested)
                            if (status == ArCoreApk.InstallStatus.INSTALL_REQUESTED) {
                                installRequested = true
                            } else {
                                host = CaptureHost(activity, app, s)
                            }
                        } catch (e: Exception) {
                            setupError = when (e) {
                                is UnavailableUserDeclinedInstallationException,
                                is UnavailableArcoreNotInstalledException ->
                                    "Splatrail needs Google Play Services for AR. Install it and try again."
                                is UnavailableApkTooOldException -> "Update Google Play Services for AR, then try again."
                                is UnavailableSdkTooOldException -> "This build of Splatrail is too old for the installed ARCore."
                                is UnavailableDeviceNotCompatibleException -> "This device doesn't support ARCore."
                                else -> "Couldn't start AR: ${e.message ?: e.javaClass.simpleName}"
                            }
                        }
                    }
                    host?.resume()
                }
                Lifecycle.Event.ON_PAUSE -> host?.pause()
                else -> Unit
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }
    DisposableEffect(Unit) { onDispose { host?.close() } }

    val h = host
    Box(Modifier.fillMaxSize().background(Color.Black)) {
        when {
            h != null -> {
                val hud by h.engine.hud.collectAsStateWithLifecycle()
                val finish = {
                    if (hud.recording) h.engine.toggleRecording()
                    onClose(hud.sessionId)
                }
                BackHandler(onBack = finish)
                AndroidView(factory = { h.glView }, modifier = Modifier.fillMaxSize())
                CaptureOverlay(hud, h.engine, onDone = finish)
            }
            setupError != null -> Message(setupError!!, "Back") { onClose(null) }
            !hasCamera && permissionAsked -> Message(
                "Splatrail needs the camera to scan. Nothing leaves your phone.", "Grant access",
            ) { permissionLauncher.launch(Manifest.permission.CAMERA) }
            else -> Message("Starting camera…", null) {}
        }
    }
}

@Composable
private fun Message(text: String, action: String?, onAction: () -> Unit) {
    Column(
        Modifier.fillMaxSize().padding(32.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(text, color = Palette.Text, textAlign = TextAlign.Center)
        if (action != null) {
            Spacer(Modifier.height(20.dp))
            Button(onClick = onAction) { Text(action) }
        }
    }
}

// -------------------------------------------------------------------- overlay

@Composable
private fun CaptureOverlay(hud: HudState, engine: CaptureEngine, onDone: () -> Unit) {
    val haptics = LocalHapticFeedback.current
    var subjectPanel by remember { mutableStateOf(false) }
    var shownNotice by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(hud.notice?.id) {
        val n = hud.notice ?: return@LaunchedEffect
        shownNotice = n.text
        delay(4200)
        shownNotice = null
    }
    LaunchedEffect(hud.coverageComplete) {
        if (hud.coverageComplete) haptics.performHapticFeedback(HapticFeedbackType.LongPress)
    }

    BoxWithConstraints(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing)) {
        // Unfolded (or landscape) there is room for a side rail under the right thumb;
        // folded, controls sit along the bottom edge.
        val wide = maxWidth >= 600.dp && maxWidth > maxHeight * 0.9f

        TopHud(hud, Modifier.align(Alignment.TopStart).padding(12.dp))

        Column(
            Modifier.align(Alignment.TopCenter).padding(top = 64.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (hud.status != ArStatus.TRACKING) hud.statusDetail?.let { Banner(it, Palette.Rejected) }
            if (hud.slowDown && hud.recording) Banner("Slow down", Palette.Marginal)
            if (hud.tooDark) Banner("Too dark. Add light for sharper frames.", Palette.Marginal)
            if (hud.harshHighlights) Banner("Strong reflections. Change angle or soften the light.", Palette.Marginal)
            if (hud.driftRisk == DriftRisk.HIGH && hud.tool == Tool.NONE) {
                Banner("Drift likely. Return to the start and loop close.", Palette.Marginal)
            }
            if (hud.coverageComplete && hud.recording) Banner("Coverage complete", Palette.Good)
        }

        if (hud.tool != Tool.NONE && hud.tool != Tool.LOOP_CLOSE) {
            Reticle(hud.reticleValid, Modifier.align(Alignment.Center))
        } else if (hud.hint != null && hud.tool == Tool.NONE) {
            MoveHint(hud.hint, Modifier.align(Alignment.Center))
        }

        AnimatedVisibility(
            shownNotice != null, enter = fadeIn(), exit = fadeOut(),
            modifier = Modifier.align(Alignment.Center).padding(top = 200.dp, start = 24.dp, end = 24.dp),
        ) { Banner(shownNotice ?: "", Palette.Accent) }

        val controlsAlign = if (wide) Alignment.CenterEnd else Alignment.BottomCenter
        Box(Modifier.align(controlsAlign).padding(if (wide) 20.dp else 12.dp)) {
            when {
                hud.tool != Tool.NONE -> ToolBar(hud, engine, wide)
                subjectPanel && hud.subjectSet -> SubjectPanel(hud, engine, wide) { subjectPanel = false }
                else -> MainControls(
                    hud, engine, wide, onDone,
                    onSubject = { if (hud.subjectSet) subjectPanel = true else engine.setTool(Tool.PLACE_SUBJECT) },
                )
            }
        }
    }

    hud.scaleMeasuredM?.let { ScaleDialog(it, engine) }
}

@Composable
private fun TopHud(hud: HudState, modifier: Modifier) {
    Row(
        modifier.clip(RoundedCornerShape(14.dp)).background(Palette.Scrim).padding(horizontal = 14.dp, vertical = 10.dp),
        horizontalArrangement = Arrangement.spacedBy(16.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        val (dot, label) = when (hud.status) {
            ArStatus.TRACKING -> Palette.Good to "Tracking"
            ArStatus.STARTING -> Palette.Marginal to "Starting"
            ArStatus.LOST -> Palette.Rejected to "Lost"
            ArStatus.ERROR -> Palette.Rejected to "Error"
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(9.dp).clip(CircleShape).background(dot))
            Spacer(Modifier.width(7.dp))
            Text(label, color = Palette.Text, fontSize = 13.sp)
        }
        Stat(hud.keyframes.toString(), "frames")
        hud.coveragePercent?.let { Stat("$it%", "coverage", if (hud.coverageComplete) Palette.Good else Palette.Text) }
        if (hud.marginal > 0) Stat(hud.marginal.toString(), "marginal", Palette.Marginal)
        if (hud.rejected > 0) Stat(hud.rejected.toString(), "rejected", Palette.Rejected)
    }
}

@Composable
private fun Stat(value: String, label: String, color: Color = Palette.Text) {
    Column {
        Text(
            value, color = color, fontSize = 18.sp, fontWeight = FontWeight.SemiBold,
            style = androidx.compose.ui.text.TextStyle(fontFeatureSettings = "tnum"),
        )
        Text(label, color = Palette.TextDim, fontSize = 11.sp)
    }
}

@Composable
private fun Banner(text: String, accent: Color) {
    Row(
        Modifier.widthIn(max = 420.dp).clip(RoundedCornerShape(12.dp)).background(Palette.Scrim)
            .padding(horizontal = 14.dp, vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(8.dp).clip(CircleShape).background(accent))
        Spacer(Modifier.width(10.dp))
        Text(text, color = Palette.Text, fontSize = 14.sp)
    }
}

@Composable
private fun Reticle(valid: Boolean, modifier: Modifier) {
    val color = if (valid) Color.White else Palette.Rejected
    Canvas(modifier.size(56.dp)) {
        val c = Offset(size.width / 2, size.height / 2)
        drawCircle(color, radius = size.minDimension / 2 - 2, center = c, style = Stroke(2.dp.toPx()))
        drawCircle(color, radius = 2.5.dp.toPx(), center = c)
    }
}

@Composable
private fun MoveHint(move: CoverageDome.Move, modifier: Modifier) {
    val (icon, text) = when (move) {
        CoverageDome.Move.HIGHER -> Icons.Filled.ArrowUpward to "Move higher"
        CoverageDome.Move.LOWER -> Icons.Filled.ArrowDownward to "Move lower"
        CoverageDome.Move.LEFT -> Icons.AutoMirrored.Filled.ArrowBack to "Circle left"
        CoverageDome.Move.RIGHT -> Icons.AutoMirrored.Filled.ArrowForward to "Circle right"
    }
    Row(
        modifier.padding(top = 260.dp).clip(RoundedCornerShape(50)).background(Palette.Scrim)
            .padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(icon, null, tint = Palette.Accent, modifier = Modifier.size(22.dp))
        Spacer(Modifier.width(8.dp))
        Text(text, color = Palette.Text, fontSize = 15.sp, fontWeight = FontWeight.Medium)
    }
}

// -------------------------------------------------------------------- controls

@Composable
private fun MainControls(hud: HudState, engine: CaptureEngine, wide: Boolean, onDone: () -> Unit, onSubject: () -> Unit) {
    val tools: @Composable () -> Unit = {
        ToolButton(Icons.Outlined.Language, if (hud.subjectSet) "Dome" else "Subject", hud.subjectSet, onClick = onSubject)
        ToolButton(Icons.Filled.Straighten, "Scale", hud.scaleFactor != 1f) { engine.setTool(Tool.SCALE_A) }
        ToolButton(Icons.Filled.Loop, "Loop", false, enabled = hud.canLoopClose) { engine.setTool(Tool.LOOP_CLOSE) }
        ToolButton(
            if (hud.locksActive) Icons.Filled.Lock else Icons.Filled.LockOpen, "AE lock",
            hud.locksActive, enabled = hud.locksSupported,
        ) { engine.setLocks(!hud.locksActive) }
    }
    val record: @Composable () -> Unit = {
        RecordButton(hud.recording, enabled = hud.status != ArStatus.ERROR) { engine.toggleRecording() }
    }
    val done: @Composable () -> Unit = {
        ToolButton(Icons.Filled.Check, "Done", false, onClick = onDone)
    }
    if (wide) {
        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(14.dp)) {
            Column(
                Modifier.clip(RoundedCornerShape(20.dp)).background(Palette.Scrim).padding(8.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) { tools() }
            record()
            Box(Modifier.clip(RoundedCornerShape(20.dp)).background(Palette.Scrim).padding(8.dp)) { done() }
        }
    } else {
        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(
                Modifier.clip(RoundedCornerShape(20.dp)).background(Palette.Scrim).padding(6.dp),
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) { tools() }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Spacer(Modifier.width(72.dp))
                Spacer(Modifier.width(20.dp))
                record()
                Spacer(Modifier.width(20.dp))
                Box(Modifier.width(72.dp).clip(RoundedCornerShape(20.dp)).background(Palette.Scrim).padding(6.dp)) { done() }
            }
        }
    }
}

@Composable
private fun ToolButton(icon: ImageVector, label: String, active: Boolean, enabled: Boolean = true, onClick: () -> Unit) {
    val tint = when {
        !enabled -> Palette.TextDim.copy(alpha = 0.4f)
        active -> Palette.Accent
        else -> Palette.Text
    }
    Column(
        Modifier.size(width = 64.dp, height = 56.dp).clip(RoundedCornerShape(14.dp))
            .clickable(enabled = enabled, onClick = onClick),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Icon(icon, null, tint = tint, modifier = Modifier.size(22.dp))
        Text(label, color = tint, fontSize = 11.sp, maxLines = 1)
    }
}

@Composable
private fun RecordButton(recording: Boolean, enabled: Boolean, onClick: () -> Unit) {
    Box(
        Modifier.size(84.dp).clip(CircleShape).border(4.dp, Color.White, CircleShape)
            .clickable(enabled = enabled, onClick = onClick)
            .semantics { contentDescription = if (recording) "Stop recording" else "Start recording" },
        contentAlignment = Alignment.Center,
    ) {
        Box(
            Modifier.size(if (recording) 32.dp else 64.dp)
                .clip(if (recording) RoundedCornerShape(8.dp) else CircleShape)
                .background(Palette.Record)
        )
    }
}

/** Shown while a tool is aiming: says what to do and offers confirm / cancel. */
@Composable
private fun ToolBar(hud: HudState, engine: CaptureEngine, wide: Boolean) {
    val (prompt, confirm) = when (hud.tool) {
        Tool.PLACE_SUBJECT -> "Aim the ring at the middle of your subject" to "Set centre"
        Tool.SCALE_A -> "Aim at one end of a known length" to "Set first point"
        Tool.SCALE_B -> "Now aim at the other end" to "Set second point"
        Tool.LOOP_CLOSE -> "Line the live view up with the ghost of your first frame" to "Close loop"
        Tool.NONE -> "" to ""
    }
    val canConfirm = hud.tool == Tool.LOOP_CLOSE || hud.reticleValid
    Column(
        Modifier.widthIn(max = if (wide) 260.dp else 440.dp).clip(RoundedCornerShape(20.dp))
            .background(Palette.Scrim).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(prompt, color = Palette.Text, fontSize = 15.sp)
        if (!canConfirm) Text("No surface found there yet. Move a little.", color = Palette.TextDim, fontSize = 13.sp)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(onClick = { engine.setTool(Tool.NONE) }) { Text("Cancel") }
            Button(onClick = { engine.confirmTool() }, enabled = canConfirm, modifier = Modifier.height(48.dp)) {
                Text(confirm)
            }
        }
    }
}

@Composable
private fun SubjectPanel(hud: HudState, engine: CaptureEngine, wide: Boolean, onClose: () -> Unit) {
    Column(
        Modifier.widthIn(max = if (wide) 280.dp else 440.dp).clip(RoundedCornerShape(20.dp))
            .background(Palette.Scrim).padding(16.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                String.format(Locale.US, "Dome radius  %.2f m", hud.subjectRadius),
                color = Palette.Text, fontSize = 15.sp, modifier = Modifier.weight(1f),
            )
            Icon(Icons.Filled.Close, "Close", tint = Palette.Text, modifier = Modifier.size(40.dp).clip(CircleShape).clickable(onClick = onClose).padding(8.dp))
        }
        Slider(
            value = hud.subjectRadius.coerceIn(0.1f, 4f),
            onValueChange = { engine.setSubjectRadius(it) },
            valueRange = 0.1f..4f,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(onClick = { engine.clearSubject(); onClose() }) { Text("Remove") }
            TextButton(onClick = { engine.setTool(Tool.PLACE_SUBJECT); onClose() }) { Text("Move centre") }
        }
    }
}

@Composable
private fun ScaleDialog(measured: Float, engine: CaptureEngine) {
    var text by remember { mutableStateOf("") }
    val cm = text.replace(',', '.').toFloatOrNull()
    AlertDialog(
        onDismissRequest = { engine.dismissScale() },
        title = { Text("Scale reference") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(String.format(Locale.US, "ARCore measured %.1f cm between your two points. How long is it really?", measured * 100))
                OutlinedTextField(
                    value = text, onValueChange = { text = it }, singleLine = true,
                    label = { Text("Real length (cm)") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
        confirmButton = {
            TextButton(onClick = { cm?.let { engine.applyScale(it / 100f) } }, enabled = cm != null && cm > 0f) { Text("Apply") }
        },
        dismissButton = { TextButton(onClick = { engine.dismissScale() }) { Text("Cancel") } },
    )
}
