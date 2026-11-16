package com.splatrail.app.ar

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.ImageFormat
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CameraMetadata
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.CaptureResult
import android.hardware.camera2.TotalCaptureResult
import android.media.ImageReader
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Log
import android.util.Size
import android.view.Surface
import com.google.ar.core.CameraConfig
import com.google.ar.core.CameraConfigFilter
import com.google.ar.core.Config
import com.google.ar.core.Frame
import com.google.ar.core.Session
import com.google.ar.core.SharedCamera
import com.splatrail.app.capture.ImageStats
import com.splatrail.app.data.CaptureSettings
import com.splatrail.app.data.StillResolution
import java.util.EnumSet
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.abs

/** A high-resolution frame pulled from the Camera2 stream, waiting to be matched to an ARCore pose. */
class PendingStill(
    val timestampNs: Long,
    val nv21: ByteArray,
    val width: Int,
    val height: Int,
    val stats: ImageStats,
)

data class ExposureInfo(val exposureNs: Long?, val iso: Int?)

/**
 * Owns the ARCore [Session] and, unless compatibility mode is on, the Camera2 device it shares.
 *
 * Sharing the camera is what makes two things possible that plain ARCore can't do:
 *  - a second, high-resolution YUV stream for the stills that end up in the dataset, and
 *  - a capture request of our own carrying AE / AWB / focus locks.
 *
 * Every Camera2 frame carries the same sensor timestamp ARCore reports through
 * [Frame.getAndroidCameraTimestamp], so a still can be paired with the exact pose it was shot from.
 */
class ArCameraSession(
    private val context: Context,
    private val settings: CaptureSettings,
    private val reportError: (String) -> Unit,
    private val reportNotice: (String) -> Unit,
) {
    /** Guards every call into [session]. The GL thread holds it for the duration of a frame. */
    val lock = Any()
    var session: Session? = null; private set
    val sharedMode = !settings.compatibilityMode

    @Volatile var arActive = false; private set
    @Volatile var depthEnabled = false; private set
    @Volatile var sensorAspect = 4f / 3f; private set
    /** Size of the high-res still stream, or null when stills come from ARCore's CPU image. */
    @Volatile var stillSize: Size? = null; private set
    @Volatile var locksActive = false; private set
    val locksSupported get() = sharedMode

    private val cameraManager = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
    private val cameraThread = HandlerThread("splatrail-camera").apply { start() }
    private val cameraHandler = Handler(cameraThread.looper)
    private val stillThread = HandlerThread("splatrail-stills").apply { start() }
    private val stillHandler = Handler(stillThread.looper)

    @Volatile private var textureId = -1
    @Volatile private var hostResumed = false
    @Volatile private var generation = 0
    private var sessionResumed = false
    private var opening = false
    private var useStillStream = sharedMode && settings.stillResolution != StillResolution.AR_FRAME

    private var sharedCamera: SharedCamera? = null
    private var cameraDevice: CameraDevice? = null
    private var captureSession: CameraCaptureSession? = null
    private var stillReader: ImageReader? = null

    private val stillWanted = AtomicBoolean(false)
    private val pendingStills = ConcurrentLinkedQueue<PendingStill>()
    @Volatile private var lastStillArrivalMs = 0L
    @Volatile private var lastFocusDistance: Float? = null
    private val exposureRing = LongArray(RING * 3)
    private var exposureRingPos = 0

    // ---------------------------------------------------------------- lifecycle

    /** Creates and configures the session. Throws the usual ARCore Unavailable* exceptions. */
    fun create() {
        val s = if (sharedMode) Session(context, EnumSet.of(Session.Feature.SHARED_CAMERA)) else Session(context)
        chooseCameraConfig(s, largestCpuImage = !useStillStream)
        depthEnabled = settings.depthPoints && s.isDepthModeSupported(Config.DepthMode.AUTOMATIC)
        s.configure(Config(s).apply {
            updateMode = Config.UpdateMode.LATEST_CAMERA_IMAGE
            focusMode = Config.FocusMode.AUTO
            planeFindingMode = Config.PlaneFindingMode.HORIZONTAL_AND_VERTICAL
            lightEstimationMode = Config.LightEstimationMode.AMBIENT_INTENSITY
            instantPlacementMode = Config.InstantPlacementMode.DISABLED
            depthMode = if (depthEnabled) Config.DepthMode.AUTOMATIC else Config.DepthMode.DISABLED
        })
        runCatching {
            val chars = cameraManager.getCameraCharacteristics(s.cameraConfig.cameraId)
            chars.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE)?.let {
                if (it.height() > 0) sensorAspect = it.width().toFloat() / it.height()
            }
        }
        session = s
    }

    private fun chooseCameraConfig(s: Session, largestCpuImage: Boolean) {
        val filter = CameraConfigFilter(s)
            .setTargetFps(EnumSet.of(CameraConfig.TargetFps.TARGET_FPS_30))
            .setFacingDirection(CameraConfig.FacingDirection.BACK)
        val configs = s.getSupportedCameraConfigs(filter)
        if (configs.isEmpty()) return
        val area = { c: CameraConfig -> c.imageSize.width.toLong() * c.imageSize.height }
        // With a separate still stream ARCore's CPU image only feeds tracking, so keep it small
        // (that is also the stream combination Camera2 guarantees alongside a full-size YUV).
        s.cameraConfig = if (largestCpuImage) configs.maxBy(area) else configs.minBy(area)
    }

    fun onGlSurfaceCreated(cameraTextureId: Int) {
        textureId = cameraTextureId
        cameraHandler.post { startIfReady() }
    }

    fun onHostResume() {
        hostResumed = true
        cameraHandler.post { startIfReady() }
    }

    /** Blocks until ARCore is paused and the camera released. The GL context is gone after this. */
    fun onHostPause() {
        hostResumed = false
        textureId = -1
        generation++
        synchronized(lock) { pauseSessionLocked() }
        closeCamera()
    }

    fun close() {
        onHostPause()
        synchronized(lock) {
            session?.close()
            session = null
        }
        cameraThread.quitSafely()
        stillThread.quitSafely()
    }

    private fun pauseSessionLocked() {
        arActive = false
        if (sessionResumed) {
            runCatching { session?.pause() }
            sessionResumed = false
        }
        locksActive = false
    }

    private fun closeCamera() {
        runCatching { captureSession?.close() }
        captureSession = null
        runCatching { cameraDevice?.close() }
        cameraDevice = null
        runCatching { stillReader?.close() }
        stillReader = null
        stillSize = null
        opening = false
        stillWanted.set(false)
        pendingStills.clear()
    }

    private fun startIfReady() {
        val s = session ?: return
        val tex = textureId
        if (!hostResumed || tex == -1 || opening || sessionResumed) return
        if (!sharedMode) {
            try {
                synchronized(lock) {
                    s.setCameraTextureName(tex)
                    s.resume()
                    sessionResumed = true
                    arActive = true
                }
            } catch (e: Exception) {
                reportError("Camera unavailable: ${e.message ?: e.javaClass.simpleName}")
            }
            return
        }
        openSharedCamera(s)
    }

    // ---------------------------------------------------------------- shared camera

    @SuppressLint("MissingPermission") // the capture screen only exists once CAMERA is granted
    private fun openSharedCamera(s: Session) {
        opening = true
        val gen = ++generation
        try {
            val shared = s.sharedCamera
            sharedCamera = shared
            val cameraId = s.cameraConfig.cameraId
            val appSurfaces = ArrayList<Surface>()
            if (useStillStream) {
                val size = pickStillSize(cameraId)
                if (size != null) {
                    val reader = ImageReader.newInstance(size.width, size.height, ImageFormat.YUV_420_888, 3)
                    reader.setOnImageAvailableListener(::onStillImage, stillHandler)
                    stillReader = reader
                    stillSize = size
                    appSurfaces += reader.surface
                }
            }
            shared.setAppSurfaces(cameraId, appSurfaces)
            val callback = object : CameraDevice.StateCallback() {
                override fun onOpened(device: CameraDevice) {
                    if (gen != generation || !hostResumed) {
                        device.close()
                        return
                    }
                    cameraDevice = device
                    createCaptureSession(s, shared, device, gen)
                }

                override fun onDisconnected(device: CameraDevice) {
                    device.close()
                    if (gen == generation) cameraDevice = null
                }

                override fun onError(device: CameraDevice, error: Int) {
                    device.close()
                    if (gen == generation) {
                        cameraDevice = null
                        opening = false
                        reportError("Camera error $error")
                    }
                }
            }
            cameraManager.openCamera(cameraId, shared.createARDeviceStateCallback(callback, cameraHandler), cameraHandler)
        } catch (e: Exception) {
            opening = false
            Log.e(TAG, "openCamera failed", e)
            reportError("Could not open camera: ${e.message ?: e.javaClass.simpleName}")
        }
    }

    private fun pickStillSize(cameraId: String): Size? {
        val map = cameraManager.getCameraCharacteristics(cameraId)
            .get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP) ?: return null
        val limit = settings.stillResolution.maxPixels
        return map.getOutputSizes(ImageFormat.YUV_420_888)
            ?.filter { it.width.toLong() * it.height <= limit && it.width % 2 == 0 && it.height % 2 == 0 }
            ?.maxWithOrNull(
                compareBy<Size> { it.width.toLong() * it.height }
                    .thenBy { -abs(it.width.toFloat() / it.height - sensorAspect) }
            )
    }

    private fun createCaptureSession(s: Session, shared: SharedCamera, device: CameraDevice, gen: Int) {
        try {
            s.setCameraTextureName(textureId)
            val surfaces = ArrayList(shared.arCoreSurfaces)
            stillReader?.let { surfaces += it.surface }
            val callback = object : CameraCaptureSession.StateCallback() {
                override fun onConfigured(cs: CameraCaptureSession) {
                    if (gen != generation) return
                    captureSession = cs
                    runCatching { cs.setRepeatingRequest(buildRequest(false), captureCallback, cameraHandler) }
                        .onFailure { Log.e(TAG, "setRepeatingRequest failed", it) }
                }

                override fun onActive(cs: CameraCaptureSession) {
                    if (gen != generation || sessionResumed) return
                    try {
                        synchronized(lock) {
                            s.resume()
                            sessionResumed = true
                            arActive = true
                        }
                        shared.setCaptureCallback(captureCallback, cameraHandler)
                        opening = false
                    } catch (e: Exception) {
                        opening = false
                        Log.e(TAG, "ARCore resume failed", e)
                        reportError("Could not start AR: ${e.message ?: e.javaClass.simpleName}")
                    }
                }

                override fun onConfigureFailed(cs: CameraCaptureSession) {
                    if (gen != generation) return
                    if (stillReader != null) {
                        Log.w(TAG, "Stream combination with still stream rejected; falling back")
                        fallBackToArFrames("This camera can't run a full-resolution stream next to AR.")
                    } else {
                        opening = false
                        reportError("Camera configuration failed")
                    }
                }
            }
            @Suppress("DEPRECATION")
            device.createCaptureSession(surfaces, shared.createARSessionStateCallback(callback, cameraHandler), cameraHandler)
        } catch (e: Exception) {
            opening = false
            Log.e(TAG, "createCaptureSession failed", e)
            if (stillReader != null) fallBackToArFrames("Full-resolution stream failed to start.")
            else reportError("Could not start camera: ${e.message ?: e.javaClass.simpleName}")
        }
    }

    private fun buildRequest(locked: Boolean): CaptureRequest {
        val device = cameraDevice ?: error("camera closed")
        val shared = sharedCamera ?: error("no shared camera")
        val b = device.createCaptureRequest(CameraDevice.TEMPLATE_RECORD)
        shared.arCoreSurfaces.forEach(b::addTarget)
        stillReader?.let { b.addTarget(it.surface) }
        // Stabilisation crops and warps the frame, which would invalidate the intrinsics.
        b.set(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE, CameraMetadata.CONTROL_VIDEO_STABILIZATION_MODE_OFF)
        if (locked) {
            b.set(CaptureRequest.CONTROL_AE_LOCK, true)
            b.set(CaptureRequest.CONTROL_AWB_LOCK, true)
            val focus = lastFocusDistance
            val chars = cameraManager.getCameraCharacteristics(device.id)
            val manualFocus = chars.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES)
                ?.contains(CameraMetadata.CONTROL_AF_MODE_OFF) == true &&
                (chars.get(CameraCharacteristics.LENS_INFO_MINIMUM_FOCUS_DISTANCE) ?: 0f) > 0f
            if (focus != null && manualFocus) {
                b.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_OFF)
                b.set(CaptureRequest.LENS_FOCUS_DISTANCE, focus)
            } else {
                // AF_MODE_AUTO leaves the lens where it is until a trigger is sent.
                b.set(CaptureRequest.CONTROL_AF_MODE, CameraMetadata.CONTROL_AF_MODE_AUTO)
            }
        }
        return b.build()
    }

    /**
     * Freezes (or releases) exposure, white balance and focus at their current values by
     * replacing the repeating request on the shared capture session.
     */
    fun setLocks(locked: Boolean) {
        if (!sharedMode) return
        cameraHandler.post {
            val cs = captureSession ?: return@post
            if (!sessionResumed) return@post
            try {
                cs.setRepeatingRequest(buildRequest(locked), captureCallback, cameraHandler)
                locksActive = locked
            } catch (e: Exception) {
                Log.e(TAG, "setLocks($locked) failed", e)
                locksActive = false
                reportNotice("Exposure lock isn't available on this camera")
            }
        }
    }

    /** Rebuilds the camera pipeline from scratch. ARCore keeps its map and anchors across this. */
    fun restartPipeline(notice: String? = null) {
        cameraHandler.post {
            generation++
            synchronized(lock) { pauseSessionLocked() }
            closeCamera()
            notice?.let(reportNotice)
            startIfReady()
        }
    }

    /** Gives up on the separate still stream and saves ARCore's own camera image instead. */
    fun fallBackToArFrames(reason: String) {
        cameraHandler.post {
            if (!useStillStream) return@post
            useStillStream = false
            generation++
            synchronized(lock) {
                pauseSessionLocked()
                session?.let { runCatching { chooseCameraConfig(it, largestCpuImage = true) } }
            }
            closeCamera()
            reportNotice("$reason Saving AR-resolution frames instead.")
            startIfReady()
        }
    }

    private val captureCallback = object : CameraCaptureSession.CaptureCallback() {
        override fun onCaptureCompleted(cs: CameraCaptureSession, request: CaptureRequest, result: TotalCaptureResult) {
            val ts = result.get(CaptureResult.SENSOR_TIMESTAMP) ?: return
            result.get(CaptureResult.LENS_FOCUS_DISTANCE)?.let { lastFocusDistance = it }
            val exposure = result.get(CaptureResult.SENSOR_EXPOSURE_TIME) ?: -1L
            val iso = result.get(CaptureResult.SENSOR_SENSITIVITY) ?: -1
            synchronized(exposureRing) {
                val i = exposureRingPos * 3
                exposureRing[i] = ts
                exposureRing[i + 1] = exposure
                exposureRing[i + 2] = iso.toLong()
                exposureRingPos = (exposureRingPos + 1) % RING
            }
        }
    }

    /** Exposure settings of the camera frame with this sensor timestamp, if we saw its result. */
    fun exposureFor(timestampNs: Long): ExposureInfo? = synchronized(exposureRing) {
        for (k in 0 until RING) {
            val i = k * 3
            if (exposureRing[i] == timestampNs && timestampNs != 0L) {
                return ExposureInfo(
                    exposureRing[i + 1].takeIf { it > 0 },
                    exposureRing[i + 2].toInt().takeIf { it > 0 },
                )
            }
        }
        null
    }

    // ---------------------------------------------------------------- stills

    /** Asks for the next frame of the still stream to be kept. Result arrives via [pollStill]. */
    fun requestStill() {
        stillWanted.set(true)
        // Normally the still stream rides along with every frame. If nothing has arrived lately
        // the active repeating request doesn't target it, so ask for a single frame explicitly.
        if (SystemClock.elapsedRealtime() - lastStillArrivalMs > 300) {
            cameraHandler.post {
                val cs = captureSession ?: return@post
                runCatching { cs.capture(buildRequest(locksActive), captureCallback, cameraHandler) }
                    .onFailure { Log.w(TAG, "single still capture failed", it) }
            }
        }
    }

    fun cancelStillRequest() = stillWanted.set(false)

    fun pollStill(): PendingStill? = pendingStills.poll()

    private fun onStillImage(reader: ImageReader) {
        val image = try {
            reader.acquireLatestImage()
        } catch (e: Exception) {
            null
        } ?: return
        try {
            lastStillArrivalMs = SystemClock.elapsedRealtime()
            if (!stillWanted.compareAndSet(true, false)) return
            val y = image.planes[0]
            val stats = ImageStats.measure(y.buffer, image.width, image.height, y.rowStride, y.pixelStride)
            pendingStills.add(PendingStill(image.timestamp, Yuv.toNv21(image), image.width, image.height, stats))
        } catch (e: Exception) {
            Log.e(TAG, "still processing failed", e)
        } finally {
            image.close()
        }
    }

    // ---------------------------------------------------------------- per frame

    /** Call with [lock] held, on the GL thread. */
    fun update(): Frame? {
        if (!arActive) return null
        return try {
            session?.update()
        } catch (e: Exception) {
            Log.w(TAG, "update failed: $e")
            null
        }
    }

    private companion object {
        const val TAG = "ArCameraSession"
        const val RING = 64
    }
}
