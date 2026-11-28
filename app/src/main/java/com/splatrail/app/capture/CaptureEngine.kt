package com.splatrail.app.capture

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.SystemClock
import android.util.Log
import com.google.ar.core.Anchor
import com.google.ar.core.Camera
import com.google.ar.core.DepthPoint
import com.google.ar.core.Frame
import com.google.ar.core.ImageMetadata
import com.google.ar.core.LightEstimate
import com.google.ar.core.Plane
import com.google.ar.core.Point
import com.google.ar.core.Pose
import com.google.ar.core.Session
import com.google.ar.core.TrackingFailureReason
import com.google.ar.core.TrackingState
import com.splatrail.app.ar.ArCameraSession
import com.splatrail.app.ar.PendingStill
import com.splatrail.app.ar.Yuv
import com.splatrail.app.data.CaptureSettings
import com.splatrail.app.data.KeyframeEntity
import com.splatrail.app.data.SessionEntity
import com.splatrail.app.data.SessionRepository
import com.splatrail.app.math.Pose3
import com.splatrail.app.math.Quat
import com.splatrail.app.math.Vec3
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.runBlocking
import java.nio.ByteOrder
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import kotlin.math.roundToInt

fun Pose.toPose3() = Pose3(Vec3(tx(), ty(), tz()), Quat(qx(), qy(), qz(), qw()))
fun Pose3.toArPose() = Pose(floatArrayOf(t.x, t.y, t.z), floatArrayOf(q.x, q.y, q.z, q.w))

/**
 * A saved keyframe as it lives in the AR scene. Its pose is stored relative to an ARCore anchor,
 * so when ARCore refines its map the marker (and the pose we export) moves with it.
 */
class KeyframeNode(
    val seq: Int,
    val anchor: Anchor,
    private val rel: Pose3,
    val quality: FrameQuality,
    val intrinsics: Intrinsics,
    val fileName: String,
    var loopWeight: Float,
) {
    @Volatile var dbId = 0L
    var world: Pose3 = anchor.pose.toPose3() * rel; private set

    fun refresh(): Pose3 {
        if (anchor.trackingState != TrackingState.STOPPED) world = anchor.pose.toPose3() * rel
        return world
    }
}

class LoopOverlay(val bitmap: Bitmap, val intrinsics: Intrinsics)

/**
 * The capture brain. Runs on the GL thread once per ARCore frame: picks keyframes, pins them in
 * the world, fills the coverage dome, samples depth, and publishes a [HudState] for the UI.
 *
 * UI calls arrive from the main thread and are queued; scene fields are only touched on the GL
 * thread, where the renderer reads them directly.
 */
class CaptureEngine(
    private val repo: SessionRepository,
    private val settings: CaptureSettings,
    private val cam: ArCameraSession,
) {
    private val _hud = MutableStateFlow(HudState())
    val hud: StateFlow<HudState> = _hud

    // ---- scene, GL thread only -------------------------------------------------------------
    val nodes = ArrayList<KeyframeNode>()
    val rejectMarkers = ArrayList<Pose3>()
    val dome = CoverageDome()
    var subjectAnchor: Anchor? = null; private set
    var subjectRadius = 0.5f; private set
    var hintCell: Int? = null; private set
    val points = PointCloudStore()
    var reticle: Vec3? = null; private set
    var scaleA: Vec3? = null; private set
    var scaleB: Vec3? = null; private set
    var tool = Tool.NONE; private set
    @Volatile var loopOverlay: LoopOverlay? = null; private set
    val markerDepth get() = (settings.moveThresholdCm / 100f * 0.55f).coerceIn(0.03f, 0.12f)

    // ---- capture state ---------------------------------------------------------------------
    private val commands = ConcurrentLinkedQueue<(Frame, Session) -> Unit>()
    private val selector = KeyframeSelector(
        SelectorConfig(settings.moveThresholdCm / 100f, settings.rotateThresholdDeg, settings.blurStrictness)
    )
    private val motion = MotionMonitor()
    private val poseRing = ArrayDeque<PoseSample>()
    private val saver = Executors.newSingleThreadExecutor()
    private val saverBacklog = AtomicInteger(0)
    private val pendingNotice = AtomicReference<String?>(null)
    private val noticeIds = AtomicLong(0)
    @Volatile private var fatalError: String? = null

    private var recording = false
    private var sessionId: Long? = null
    private var nextSeq = 1
    private var good = 0
    private var marginal = 0
    private var rejected = 0
    private var currentAnchor: Anchor? = null
    private val anchorOrigins = ArrayList<Pair<Anchor, Vec3>>()
    private var lastPose: Pose3? = null
    private var displayRight = Vec3(1f, 0f, 0f)
    private var wasTracking = false
    private var lastFrameTimestamp = 0L
    private var lastNewFrameMs = 0L
    private var locksAppliedMs = 0L

    private var awaitingStill = false
    private var stillRequestedMs = 0L
    private var stillTimeouts = 0
    private var pendingTrigger: Trigger? = null
    private var unresolvedStill: PendingStill? = null
    private var retryNotBeforeMs = 0L

    private var lastStats: ImageStats? = null
    private var lightTooDark = false
    private var lastDepthMs = 0L
    private var depthTick = 0

    private var pathLength = 0f
    private var trackingLosses = 0
    private var loopError: Pose3? = null
    private var scaleMeasured: Float? = null
    private var scaleFactor = 1f
    private var completeAnnounced = false
    private var lastHudMs = 0L

    private class PoseSample(val timestampNs: Long, val pose: Pose3)

    // ---------------------------------------------------------------- UI commands (any thread)

    fun toggleRecording() = commands.add { _, _ -> if (recording) stopRecording() else startRecording() }

    fun setTool(t: Tool) = commands.add { _, _ ->
        if (t == Tool.LOOP_CLOSE) beginLoopClose() else {
            tool = t
            loopOverlay = null
            if (t == Tool.SCALE_A) { scaleA = null; scaleB = null; scaleMeasured = null }
        }
    }

    /** Confirms whatever the active tool is aiming at. */
    fun confirmTool() = commands.add { _, session ->
        when (tool) {
            Tool.PLACE_SUBJECT -> placeSubject(session)
            Tool.SCALE_A -> reticle?.let { scaleA = it; tool = Tool.SCALE_B }
            Tool.SCALE_B -> reticle?.let { b ->
                scaleB = b
                scaleMeasured = scaleA?.distanceTo(b)
                tool = Tool.NONE
            }
            Tool.LOOP_CLOSE -> finishLoopClose()
            Tool.NONE -> Unit
        }
    }

    fun setSubjectRadius(r: Float) = commands.add { _, _ ->
        subjectRadius = r.coerceIn(0.1f, 6f)
        remarkDome()
    }

    fun clearSubject() = commands.add { _, _ ->
        subjectAnchor?.detach()
        subjectAnchor = null
        hintCell = null
        dome.reset()
    }

    /** The user typed in how long the measured reference really is. */
    fun applyScale(realMeters: Float) = commands.add { _, _ ->
        val measured = scaleMeasured
        if (measured != null && measured > 0.005f && realMeters > 0f) {
            scaleFactor = realMeters / measured
            notice(String.format(Locale.US, "Scale set: ARCore x %.4f", scaleFactor))
            persist()
        }
        scaleMeasured = null
        scaleA = null
        scaleB = null
    }

    fun dismissScale() = commands.add { _, _ -> scaleMeasured = null; scaleA = null; scaleB = null }

    fun setLocks(on: Boolean) = commands.add { _, _ -> applyLocks(on) }

    fun notice(text: String) = pendingNotice.set(text)

    fun reportError(text: String) {
        fatalError = text
        publish(force = true)
    }

    /** Host is going to the background: make sure everything captured so far is on disk. */
    fun onHostPause() {
        // The GL thread is already stopped, so scene state is quiescent: flush directly.
        synchronized(cam.lock) {
            awaitingStill = false
            unresolvedStill = null
            cam.cancelStillRequest()
            persist()
        }
    }

    fun close() {
        saver.shutdown()
    }

    // ---------------------------------------------------------------- per frame (GL thread)

    fun onFrame(frame: Frame, session: Session, viewWidth: Int, viewHeight: Int) {
        while (true) (commands.poll() ?: break).invoke(frame, session)

        val camera = frame.camera
        val now = SystemClock.elapsedRealtime()
        if (frame.timestamp != lastFrameTimestamp) {
            lastFrameTimestamp = frame.timestamp
            lastNewFrameMs = now
        } else if (cam.locksActive && now - lastNewFrameMs > 2000 && now - locksAppliedMs < 8000) {
            // Frames stopped right after we swapped in the locked request: this device doesn't
            // tolerate it. Put the stock pipeline back and carry on unlocked.
            locksAppliedMs = 0
            cam.restartPipeline("Exposure lock isn't supported here, continuing unlocked")
        }

        val tracking = camera.trackingState == TrackingState.TRACKING
        if (tracking) {
            val pose = camera.pose.toPose3()
            lastPose = pose
            displayRight = camera.displayOrientedPose.toPose3().right
            motion.update(pose, frame.timestamp)
            poseRing.addLast(PoseSample(frame.androidCameraTimestamp, pose))
            if (poseRing.size > 90) poseRing.removeFirst()

            reticle = if (tool == Tool.PLACE_SUBJECT || tool == Tool.SCALE_A || tool == Tool.SCALE_B) {
                hitTestCenter(frame, viewWidth, viewHeight)
            } else null

            if (recording) {
                resolveStills(camera, now)
                maybeTrigger(frame, camera, session, pose, now)
                if (now - lastDepthMs > DEPTH_INTERVAL_MS) {
                    lastDepthMs = now
                    samplePoints(frame, camera, pose)
                }
            }
            val center = subjectAnchor?.pose?.toPose3()?.t
            hintCell = if (center != null && recording) {
                dome.hint(center, pose.t, displayRight)?.targetCell
            } else null
        } else {
            reticle = null
            motion.reset()
            if (wasTracking && recording) {
                trackingLosses++
                lastPose?.let { rejectMarkers += it }
            }
            awaitingStill = false
            cam.cancelStillRequest()
        }
        if (tracking && !wasTracking && trackingLosses > 0 && recording) {
            notice("Tracking recovered. Check the trail still lines up.")
        }
        wasTracking = tracking

        val light = frame.lightEstimate
        lightTooDark = light.state == LightEstimate.State.VALID && light.pixelIntensity < 0.12f

        publish(camera = camera, now = now)
    }

    // ---------------------------------------------------------------- recording

    private fun startRecording() {
        if (sessionId == null) {
            val name = "Scan " + SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.getDefault()).format(Date())
            sessionId = runBlocking {
                repo.dao.insertSession(SessionEntity(name = name, createdAt = System.currentTimeMillis()))
            }
        }
        recording = true
        retryNotBeforeMs = 0
        if (settings.lockExposure) applyLocks(true)
    }

    private fun stopRecording() {
        recording = false
        awaitingStill = false
        unresolvedStill = null
        cam.cancelStillRequest()
        if (cam.locksActive) applyLocks(false)
        persist()
    }

    private fun applyLocks(on: Boolean) {
        if (!cam.locksSupported) {
            if (on) notice("Exposure lock needs shared-camera mode (turn off compatibility mode)")
            return
        }
        if (on) locksAppliedMs = SystemClock.elapsedRealtime()
        cam.setLocks(on)
    }

    private fun maybeTrigger(frame: Frame, camera: Camera, session: Session, pose: Pose3, now: Long) {
        if (saverBacklog.get() >= MAX_SAVE_BACKLOG || now < retryNotBeforeMs) return
        if (awaitingStill) {
            if (now - stillRequestedMs < STILL_TIMEOUT_MS) return
            awaitingStill = false
            cam.cancelStillRequest()
            if (++stillTimeouts >= 3) {
                stillTimeouts = 0
                cam.fallBackToArFrames("The full-resolution stream isn't delivering frames.")
            }
            return
        }
        if (unresolvedStill != null) return
        val trigger = selector.trigger(pose) ?: return

        if (cam.stillSize != null) {
            pendingTrigger = trigger
            awaitingStill = true
            stillRequestedMs = now
            cam.requestStill()
            return
        }
        // No separate still stream: keep ARCore's own camera image for this exact frame.
        val image = try {
            frame.acquireCameraImage()
        } catch (e: Exception) {
            return
        }
        val still = image.use {
            val y = it.planes[0]
            PendingStill(
                frame.androidCameraTimestamp, Yuv.toNv21(it), it.width, it.height,
                ImageStats.measure(y.buffer, it.width, it.height, y.rowStride, y.pixelStride),
            )
        }
        handleCandidate(still, pose, arIntrinsics(camera), trigger, exposureOf(frame), session, now)
    }

    /** Pairs stills from the high-res stream with the ARCore pose of the same sensor timestamp. */
    private fun resolveStills(camera: Camera, now: Long) {
        val still = unresolvedStill ?: cam.pollStill() ?: return
        unresolvedStill = null
        awaitingStill = false
        stillTimeouts = 0
        val newest = poseRing.lastOrNull() ?: return
        if (still.timestampNs > newest.timestampNs + 1_000_000) {
            // ARCore hasn't surfaced this camera frame yet; try again next frame.
            if (still.timestampNs - newest.timestampNs < 500_000_000L) unresolvedStill = still
            return
        }
        val pose = poseAt(still.timestampNs) ?: return
        val trigger = selector.trigger(pose) ?: pendingTrigger ?: return
        val session = cam.session ?: return
        val intrinsics = arIntrinsics(camera).forStream(still.width, still.height, cam.sensorAspect)
        handleCandidate(still, pose, intrinsics, trigger, cam.exposureFor(still.timestampNs), session, now)
    }

    private fun poseAt(timestampNs: Long): Pose3? {
        var prev: PoseSample? = null
        for (s in poseRing) {
            if (s.timestampNs >= timestampNs) {
                if (s.timestampNs - timestampNs <= 1_000_000) return s.pose
                val p = prev ?: return null
                val span = s.timestampNs - p.timestampNs
                if (span <= 0 || span > 150_000_000L) return null
                val t = (timestampNs - p.timestampNs).toFloat() / span
                return Pose3(Vec3.lerp(p.pose.t, s.pose.t, t), Quat.slerp(p.pose.q, s.pose.q, t))
            }
            prev = s
        }
        return prev?.takeIf { timestampNs - it.timestampNs <= 1_000_000 }?.pose
    }

    private fun handleCandidate(
        still: PendingStill, pose: Pose3, intrinsics: Intrinsics, trigger: Trigger,
        exposure: com.splatrail.app.ar.ExposureInfo?, session: Session, now: Long,
    ) {
        lastStats = still.stats
        val quality = selector.classify(still.stats.sharpness, trigger, motion.tooFast)
        if (quality == FrameQuality.REJECTED) {
            rejected++
            if (rejectMarkers.lastOrNull()?.let { it.t.distanceTo(pose.t) > 0.03f } != false) rejectMarkers += pose
            if (rejectMarkers.size > MAX_REJECT_MARKERS) rejectMarkers.removeAt(0)
            retryNotBeforeMs = now + 120 // grab a sharp replacement as soon as the hand settles
            return
        }
        val id = sessionId ?: return

        // One ARCore anchor per few keyframes: ARCore slows down with hundreds of anchors, and
        // neighbours a few centimetres apart move together under map corrections anyway.
        var anchor = currentAnchor
        if (anchor == null || nodes.size % ANCHOR_STRIDE == 0 || anchor.trackingState == TrackingState.STOPPED) {
            anchor = try {
                session.createAnchor(pose.toArPose())
            } catch (e: Exception) {
                Log.w(TAG, "createAnchor failed: $e")
                return
            }
            currentAnchor = anchor
            anchorOrigins += anchor to anchor.pose.toPose3().t
        }
        val rel = anchor!!.pose.toPose3().inverse() * pose
        val seq = nextSeq++
        val node = KeyframeNode(
            seq, anchor, rel, quality, intrinsics,
            String.format(Locale.US, "%06d.jpg", seq),
            loopWeight = if (loopError != null) 1f else 0f,
        )
        nodes.lastOrNull()?.let { pathLength += it.world.t.distanceTo(pose.t) }
        nodes += node
        selector.accept(pose)
        if (quality == FrameQuality.GOOD) good++ else marginal++
        markDome(node)

        val entity = KeyframeEntity(
            sessionId = id, sequence = seq, fileName = node.fileName, timestampNs = still.timestampNs,
            tx = pose.t.x, ty = pose.t.y, tz = pose.t.z,
            qx = pose.q.x, qy = pose.q.y, qz = pose.q.z, qw = pose.q.w,
            fx = intrinsics.fx, fy = intrinsics.fy, cx = intrinsics.cx, cy = intrinsics.cy,
            width = still.width, height = still.height,
            quality = quality.code, sharpness = still.stats.sharpness, meanLuma = still.stats.meanLuma,
            exposureNs = exposure?.exposureNs, iso = exposure?.iso,
            clippedFraction = still.stats.clippedFraction,
        )
        saverBacklog.incrementAndGet()
        saver.execute {
            try {
                Yuv.saveJpeg(still.nv21, still.width, still.height, repo.imageFile(id, node.fileName))
                node.dbId = runBlocking { repo.dao.insertKeyframe(entity) }
            } catch (e: Exception) {
                Log.e(TAG, "saving keyframe failed", e)
                notice("Couldn't save a frame: ${e.message}")
            } finally {
                saverBacklog.decrementAndGet()
            }
        }
    }

    private fun arIntrinsics(camera: Camera): Intrinsics {
        val k = camera.imageIntrinsics
        val f = k.focalLength
        val c = k.principalPoint
        val d = k.imageDimensions
        return Intrinsics(f[0], f[1], c[0], c[1], d[0], d[1])
    }

    private fun exposureOf(frame: Frame): com.splatrail.app.ar.ExposureInfo? =
        cam.exposureFor(frame.androidCameraTimestamp) ?: runCatching {
            val m = frame.imageMetadata
            com.splatrail.app.ar.ExposureInfo(
                runCatching { m.getLong(ImageMetadata.SENSOR_EXPOSURE_TIME) }.getOrNull(),
                runCatching { m.getInt(ImageMetadata.SENSOR_SENSITIVITY) }.getOrNull(),
            )
        }.getOrNull()

    // ---------------------------------------------------------------- coverage dome

    private fun hitTestCenter(frame: Frame, w: Int, h: Int): Vec3? {
        if (w == 0 || h == 0) return null
        for (hit in frame.hitTest(w / 2f, h / 2f)) {
            val ok = when (val t = hit.trackable) {
                is Plane -> t.isPoseInPolygon(hit.hitPose)
                is DepthPoint, is Point -> true
                else -> false
            }
            if (ok) return hit.hitPose.toPose3().t
        }
        return null
    }

    private fun placeSubject(session: Session) {
        val p = reticle ?: return
        val anchor = runCatching { session.createAnchor(Pose.makeTranslation(p.x, p.y, p.z)) }.getOrNull() ?: return
        subjectAnchor?.detach()
        subjectAnchor = anchor
        lastPose?.let { subjectRadius = (it.t.distanceTo(p) * 0.5f).coerceIn(0.15f, 3f) }
        tool = Tool.NONE
        completeAnnounced = false
        remarkDome()
    }

    private fun remarkDome() {
        dome.reset()
        nodes.forEach(::markDome)
    }

    private fun markDome(node: KeyframeNode) {
        val center = subjectAnchor?.pose?.toPose3()?.t ?: return
        dome.mark(center, subjectRadius, node.world.t, node.world.forward)
    }

    // ---------------------------------------------------------------- point cloud

    private fun samplePoints(frame: Frame, camera: Camera, pose: Pose3) {
        if (!settings.depthPoints || points.isFull) return
        val colorImage = runCatching { frame.acquireCameraImage() }.getOrNull()
        try {
            val sampler = colorImage?.let { Yuv.ColorSampler(it) }
            val ki = arIntrinsics(camera)
            // Looks up the colour of a camera-space ray (x right, y down, per unit depth).
            val colorOf = { xn: Float, yn: Float ->
                sampler?.rgb((ki.fx * xn + ki.cx).toInt(), (ki.fy * yn + ki.cy).toInt())?.takeIf { it >= 0 } ?: 0xB0B8B8
            }
            if (cam.depthEnabled) sampleDepth(frame, camera, pose, colorOf)
            else sampleFeaturePoints(frame, pose, colorOf)
        } finally {
            colorImage?.close()
        }
    }

    private fun sampleDepth(frame: Frame, camera: Camera, pose: Pose3, colorOf: (Float, Float) -> Int) {
        val depth = try {
            frame.acquireDepthImage16Bits()
        } catch (e: Exception) {
            return
        }
        depth.use {
            val plane = it.planes[0]
            val shorts = plane.buffer.order(ByteOrder.LITTLE_ENDIAN).asShortBuffer()
            val rowShorts = plane.rowStride / 2
            val w = it.width
            val h = it.height
            // Depth is registered to the GPU texture, so its intrinsics are the texture's, rescaled.
            val kt = camera.textureIntrinsics
            val dims = kt.imageDimensions
            val fx = kt.focalLength[0] * w / dims[0]
            val fy = kt.focalLength[1] * h / dims[1]
            val cx = kt.principalPoint[0] * w / dims[0]
            val cy = kt.principalPoint[1] * h / dims[1]
            val step = maxOf(2, w / DEPTH_SAMPLES_ACROSS)
            val offset = depthTick++ % step // walk the sampling grid so every pixel gets a turn
            var y = offset
            while (y < h) {
                var x = offset
                while (x < w) {
                    val idx = y * rowShorts + x
                    if (idx < shorts.limit()) {
                        val d = (shorts.get(idx).toInt() and 0xFFFF) / 1000f
                        if (d in MIN_DEPTH_M..MAX_DEPTH_M) {
                            val xn = (x - cx) / fx
                            val yn = (y - cy) / fy
                            val world = pose.transformPoint(Vec3(xn * d, -yn * d, -d))
                            val c = colorOf(xn, yn)
                            points.add(world.x, world.y, world.z, (c shr 16) and 0xFF, (c shr 8) and 0xFF, c and 0xFF)
                        }
                    }
                    x += step
                }
                y += step
            }
        }
    }

    /** Fallback for phones without the Depth API: ARCore's own tracked feature points. */
    private fun sampleFeaturePoints(frame: Frame, pose: Pose3, colorOf: (Float, Float) -> Int) {
        val inv = pose.inverse()
        frame.acquirePointCloud().use { cloud ->
            val buf = cloud.points
            while (buf.remaining() >= 4) {
                val x = buf.get(); val y = buf.get(); val z = buf.get(); val confidence = buf.get()
                if (confidence < 0.3f) continue
                val c = inv.transformPoint(Vec3(x, y, z))
                val rgb = if (c.z < -0.05f) colorOf(c.x / -c.z, -c.y / -c.z) else 0xB0B8B8
                points.add(x, y, z, (rgb shr 16) and 0xFF, (rgb shr 8) and 0xFF, rgb and 0xFF)
            }
        }
    }

    // ---------------------------------------------------------------- drift & loop closure

    private fun driftRisk(): DriftRisk {
        var shift = 0f
        for ((anchor, origin) in anchorOrigins) {
            if (anchor.trackingState == TrackingState.TRACKING) {
                shift = maxOf(shift, anchor.pose.toPose3().t.distanceTo(origin))
            }
        }
        return when {
            trackingLosses > 0 || shift > 0.08f -> DriftRisk.HIGH
            pathLength > 20f || shift > 0.03f -> DriftRisk.MEDIUM
            else -> DriftRisk.LOW
        }
    }

    private fun beginLoopClose() {
        val id = sessionId
        val first = nodes.firstOrNull()
        if (id == null || first == null || nodes.size < MIN_LOOP_FRAMES) {
            notice("Capture a full lap first, then come back to the start")
            return
        }
        tool = Tool.LOOP_CLOSE
        saver.execute {
            val file = repo.imageFile(id, first.fileName)
            val opts = BitmapFactory.Options().apply {
                inSampleSize = maxOf(1, Integer.highestOneBit(maxOf(1, first.intrinsics.width / 960)))
            }
            val bmp = BitmapFactory.decodeFile(file.path, opts)
            if (bmp != null) loopOverlay = LoopOverlay(bmp, first.intrinsics)
            else notice("Couldn't load the first frame")
        }
    }

    private fun finishLoopClose() {
        val first = nodes.firstOrNull()
        val now = lastPose
        tool = Tool.NONE
        loopOverlay = null
        if (first == null || now == null) return
        val result = LoopClosure.measure(first.refresh(), now)
        if (result.gapMeters > 0.75f || result.gapDegrees > 25f) {
            notice("Too far from the start view to close the loop. Line the ghost image up first.")
            return
        }
        val weights = LoopClosure.weights(nodes.map { it.refresh() })
        nodes.forEachIndexed { i, n -> n.loopWeight = weights[i] }
        loopError = result.error
        trackingLosses = 0
        pathLength = 0f
        anchorOrigins.replaceAll { (a, _) -> a to a.pose.toPose3().t }
        notice(
            String.format(
                Locale.US, "Loop closed: %.1f cm / %.1f° of drift spread over %d frames",
                result.gapMeters * 100, result.gapDegrees, nodes.size,
            )
        )
        persist()
    }

    /** Pose that goes into the dataset: anchor-tracked, plus any loop-closure correction. */
    private fun exportPose(node: KeyframeNode): Pose3 {
        val world = node.refresh()
        val e = loopError ?: return world
        return LoopClosure.partial(e, node.loopWeight, world)
    }

    // ---------------------------------------------------------------- persistence

    /** Writes the latest poses, point cloud and session metadata. Safe to call repeatedly. */
    private fun persist() {
        val id = sessionId ?: return
        val poses = nodes.map { it to exportPose(it) }
        val center = subjectAnchor?.pose?.toPose3()?.t
        val radius = subjectRadius
        val coverage = if (center != null) (dome.coverage * 100).roundToInt() else null
        val scale = scaleFactor
        val closed = loopError != null
        val locked = settings.lockExposure && cam.locksSupported
        val source = stillSourceLabel()
        saver.execute {
            try {
                runBlocking {
                    for ((node, p) in poses) {
                        if (node.dbId != 0L) {
                            repo.dao.updatePose(node.dbId, p.t.x, p.t.y, p.t.z, p.q.x, p.q.y, p.q.z, p.q.w)
                        }
                    }
                    points.save(repo.pointsFile(id))
                    repo.dao.getSession(id)?.let {
                        repo.dao.updateSession(
                            it.copy(
                                scaleFactor = scale,
                                subjectX = center?.x, subjectY = center?.y, subjectZ = center?.z,
                                subjectRadius = if (center != null) radius else null,
                                coveragePercent = coverage, loopClosed = closed,
                                exposureLocked = locked, stillSource = source, pointCount = points.size,
                            )
                        )
                    }
                }
            } catch (e: Exception) {
                Log.e(TAG, "persist failed", e)
            }
        }
    }

    private fun stillSourceLabel(): String {
        val s = cam.stillSize
        return if (s != null) "camera2 ${s.width}x${s.height}"
        else cam.session?.cameraConfig?.imageSize?.let { "arcore-cpu ${it.width}x${it.height}" } ?: ""
    }

    // ---------------------------------------------------------------- HUD

    private fun publish(camera: Camera? = null, now: Long = SystemClock.elapsedRealtime(), force: Boolean = false) {
        val noticeText = pendingNotice.getAndSet(null)
        if (!force && noticeText == null && now - lastHudMs < 100) return
        lastHudMs = now
        val prev = _hud.value
        val error = fatalError
        val tracking = camera?.trackingState == TrackingState.TRACKING
        val status = when {
            error != null -> ArStatus.ERROR
            camera == null -> prev.status
            tracking -> ArStatus.TRACKING
            lastPose == null -> ArStatus.STARTING
            else -> ArStatus.LOST
        }
        val detail = error ?: if (camera != null && !tracking) failureText(camera.trackingFailureReason) else null
        val hasSubject = subjectAnchor != null
        val complete = hasSubject && dome.isComplete
        if (complete && !completeAnnounced && recording) {
            completeAnnounced = true
            pendingNotice.compareAndSet(null, "Coverage looks good. Fill any last gaps, then stop.")
        }
        val hintMove = if (hasSubject && recording && tracking) {
            val center = subjectAnchor?.pose?.toPose3()?.t
            val p = lastPose
            if (center != null && p != null) dome.hint(center, p.t, displayRight)?.move else null
        } else null
        _hud.value = prev.copy(
            status = status,
            statusDetail = detail,
            recording = recording,
            sessionId = sessionId,
            good = good, marginal = marginal, rejected = rejected,
            coveragePercent = if (hasSubject) (dome.coverage * 100).roundToInt() else null,
            coverageComplete = complete,
            hint = hintMove,
            slowDown = tracking && motion.tooFast,
            tooDark = lightTooDark || (recording && lastStats?.tooDark == true),
            harshHighlights = recording && lastStats?.harshHighlights == true,
            driftRisk = if (recording || nodes.isNotEmpty()) driftRisk() else DriftRisk.LOW,
            locksActive = cam.locksActive,
            locksSupported = cam.locksSupported,
            depthActive = cam.depthEnabled,
            pointCount = points.size,
            tool = tool,
            reticleValid = reticle != null,
            subjectSet = hasSubject,
            subjectRadius = subjectRadius,
            scaleMeasuredM = scaleMeasured,
            scaleFactor = scaleFactor,
            stillSource = stillSourceLabel(),
            canLoopClose = nodes.size >= MIN_LOOP_FRAMES,
            notice = noticeText?.let { Notice(noticeIds.incrementAndGet(), it) } ?: prev.notice,
        )
    }

    private fun failureText(reason: TrackingFailureReason): String = when (reason) {
        TrackingFailureReason.NONE -> "Finding the scene. Move the phone slowly."
        TrackingFailureReason.BAD_STATE -> "Tracking lost. Hold still for a moment."
        TrackingFailureReason.INSUFFICIENT_LIGHT -> "Too dark to track"
        TrackingFailureReason.EXCESSIVE_MOTION -> "Moving too fast to track"
        TrackingFailureReason.INSUFFICIENT_FEATURES -> "Not enough detail here. Aim at something textured."
        TrackingFailureReason.CAMERA_UNAVAILABLE -> "Camera is in use by another app"
    }

    private companion object {
        const val TAG = "CaptureEngine"
        const val ANCHOR_STRIDE = 5
        const val MAX_SAVE_BACKLOG = 3
        const val STILL_TIMEOUT_MS = 700L
        const val MAX_REJECT_MARKERS = 150
        const val DEPTH_INTERVAL_MS = 400L
        const val DEPTH_SAMPLES_ACROSS = 48
        const val MIN_DEPTH_M = 0.2f
        const val MAX_DEPTH_M = 5f
        const val MIN_LOOP_FRAMES = 12
    }
}
