package com.splatrail.app.ar

import android.content.Context
import android.opengl.GLES20
import android.opengl.GLSurfaceView
import android.opengl.GLUtils
import android.opengl.Matrix
import android.os.SystemClock
import androidx.core.content.ContextCompat
import com.google.ar.core.Camera
import com.google.ar.core.TrackingState
import com.splatrail.app.capture.CaptureEngine
import com.splatrail.app.capture.CoverageDome
import com.splatrail.app.capture.FrameQuality
import com.splatrail.app.capture.Intrinsics
import com.splatrail.app.capture.LoopOverlay
import com.splatrail.app.capture.Tool
import com.splatrail.app.capture.toPose3
import com.splatrail.app.math.Pose3
import com.splatrail.app.math.Vec3
import java.nio.FloatBuffer
import javax.microedition.khronos.egl.EGLConfig
import javax.microedition.khronos.opengles.GL10
import kotlin.math.ceil
import kotlin.math.cos
import kotlin.math.sin

/**
 * Draws the camera feed and, on top of it, everything Splatrail pins into the world:
 * the keyframe trail, the coverage dome, the depth point cloud and the aiming tools.
 */
class ArRenderer(
    private val context: Context,
    private val cam: ArCameraSession,
    private val engine: CaptureEngine,
) : GLSurfaceView.Renderer {

    private val background = BackgroundRenderer()
    private val tris = VertexBatch(4096)
    private val lines = VertexBatch(4096)
    private val domeTris = VertexBatch(4096)
    private val domeLines = VertexBatch(2048)
    private val pointBatch = VertexBatch(4096)

    private var program = 0
    private var aPos = 0
    private var aColor = 0
    private var uMvp = 0
    private var uTint = 0
    private var uPointSize = 0
    private var uRound = 0

    private var texProgram = 0
    private var overlayTexture = 0
    private var overlayFor: LoopOverlay? = null
    private val overlayVerts: FloatBuffer = GlUtil.floatBuffer(20)

    private var pointVbo = 0
    private var uploadedPoints = 0

    private var viewWidth = 0
    private var viewHeight = 0
    private var displayRotation = -1

    private val view = FloatArray(16)
    private val proj = FloatArray(16)
    private val viewProj = FloatArray(16)
    private val model = FloatArray(16)
    private val mvp = FloatArray(16)

    private val domeMesh by lazy { DomeMesh(engine.dome) }

    override fun onSurfaceCreated(gl: GL10?, config: EGLConfig?) {
        GLES20.glClearColor(0.04f, 0.05f, 0.05f, 1f)
        background.create()
        program = GlUtil.program(SCENE_VS, SCENE_FS)
        aPos = GLES20.glGetAttribLocation(program, "a_Position")
        aColor = GLES20.glGetAttribLocation(program, "a_Color")
        uMvp = GLES20.glGetUniformLocation(program, "u_MVP")
        uTint = GLES20.glGetUniformLocation(program, "u_Tint")
        uPointSize = GLES20.glGetUniformLocation(program, "u_PointSize")
        uRound = GLES20.glGetUniformLocation(program, "u_Round")
        texProgram = GlUtil.program(TEX_VS, TEX_FS)
        val ids = IntArray(2)
        GLES20.glGenBuffers(1, ids, 0)
        pointVbo = ids[0]
        GLES20.glGenTextures(1, ids, 1)
        overlayTexture = ids[1]
        overlayFor = null
        uploadedPoints = 0
        displayRotation = -1
        cam.onGlSurfaceCreated(background.textureId)
    }

    override fun onSurfaceChanged(gl: GL10?, width: Int, height: Int) {
        viewWidth = width
        viewHeight = height
        displayRotation = -1
        GLES20.glViewport(0, 0, width, height)
    }

    override fun onDrawFrame(gl: GL10?) {
        GLES20.glClear(GLES20.GL_COLOR_BUFFER_BIT or GLES20.GL_DEPTH_BUFFER_BIT)
        synchronized(cam.lock) {
            val session = cam.session ?: return
            if (!cam.arActive) return
            val rotation = ContextCompat.getDisplayOrDefault(context).rotation
            if (rotation != displayRotation && viewWidth > 0) {
                displayRotation = rotation
                session.setDisplayGeometry(rotation, viewWidth, viewHeight)
            }
            val frame = cam.update() ?: return
            background.draw(frame)
            try {
                engine.onFrame(frame, session, viewWidth, viewHeight)
            } catch (e: Exception) {
                android.util.Log.e("ArRenderer", "engine frame failed", e)
            }
            val camera = frame.camera
            if (camera.trackingState != TrackingState.TRACKING) return
            camera.getViewMatrix(view, 0)
            camera.getProjectionMatrix(proj, 0, 0.05f, 60f)
            Matrix.multiplyMM(viewProj, 0, proj, 0, view, 0)
            drawScene(camera)
        }
    }

    // ---------------------------------------------------------------- scene

    private fun drawScene(camera: Camera) {
        val pulse = 0.5f + 0.5f * sin(SystemClock.uptimeMillis() % 1400L / 1400f * 6.2832f)

        GLES20.glUseProgram(program)
        GLES20.glDisable(GLES20.GL_DEPTH_TEST)
        GLES20.glEnable(GLES20.GL_BLEND)
        GLES20.glBlendFunc(GLES20.GL_SRC_ALPHA, GLES20.GL_ONE_MINUS_SRC_ALPHA)
        GLES20.glLineWidth(3f)
        GLES20.glUniform1f(uRound, 0f)
        GLES20.glUniform4f(uTint, 1f, 1f, 1f, 1f)

        drawPoints()
        drawDome(pulse)

        tris.clear()
        lines.clear()
        buildTrail()
        buildTools(pulse)
        GLES20.glUniformMatrix4fv(uMvp, 1, false, viewProj, 0)
        draw(tris, GLES20.GL_TRIANGLES)
        draw(lines, GLES20.GL_LINES)

        drawLoopOverlay(camera)
        GLES20.glDisable(GLES20.GL_BLEND)
    }

    private fun draw(batch: VertexBatch, mode: Int) {
        if (batch.count == 0) return
        val buf = batch.buffer()
        GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, 0)
        GLES20.glEnableVertexAttribArray(aPos)
        GLES20.glEnableVertexAttribArray(aColor)
        buf.position(0)
        GLES20.glVertexAttribPointer(aPos, 3, GLES20.GL_FLOAT, false, VertexBatch.STRIDE * 4, buf)
        buf.position(3)
        GLES20.glVertexAttribPointer(aColor, 4, GLES20.GL_FLOAT, false, VertexBatch.STRIDE * 4, buf)
        GLES20.glDrawArrays(mode, 0, batch.count)
        GLES20.glDisableVertexAttribArray(aPos)
        GLES20.glDisableVertexAttribArray(aColor)
    }

    /** Keyframe frusta joined by a thin line in capture order: the trail the app is named after. */
    private fun buildTrail() {
        val depth = engine.markerDepth
        var prev: Vec3? = null
        for ((i, node) in engine.nodes.withIndex()) {
            val pose = node.refresh()
            val color = if (node.quality == FrameQuality.GOOD) GOOD else MARGINAL
            frustum(pose, node.intrinsics, depth, color)
            prev?.let { lines.line(it, pose.t, TRAIL) }
            prev = pose.t
            if (i == 0) startBeacon(pose, depth)
        }
        for (pose in engine.rejectMarkers) {
            val k = engine.nodes.lastOrNull()?.intrinsics ?: continue
            frustum(pose, k, depth * 0.8f, REJECTED)
        }
    }

    private fun frustum(pose: Pose3, k: Intrinsics, depth: Float, color: Rgba) {
        val hw = depth * (k.width / 2f) / k.fx
        val hh = depth * (k.height / 2f) / k.fy
        val a = pose.transformPoint(Vec3(-hw, -hh, -depth))
        val b = pose.transformPoint(Vec3(hw, -hh, -depth))
        val c = pose.transformPoint(Vec3(hw, hh, -depth))
        val d = pose.transformPoint(Vec3(-hw, hh, -depth))
        tris.quad(a, b, c, d, color.alpha(0.28f))
        val edge = color.alpha(0.95f)
        lines.line(a, b, edge); lines.line(b, c, edge); lines.line(c, d, edge); lines.line(d, a, edge)
        val ray = color.alpha(0.55f)
        lines.line(pose.t, a, ray); lines.line(pose.t, b, ray); lines.line(pose.t, c, ray); lines.line(pose.t, d, ray)
    }

    /** Marks where the scan began, so it's easy to come back to for loop closure. */
    private fun startBeacon(pose: Pose3, depth: Float) {
        ring(pose.t, pose.right, pose.up, depth * 1.6f, START)
        lines.line(pose.t, pose.t + Vec3.UP * (depth * 4f), START)
    }

    private fun ring(center: Vec3, u: Vec3, v: Vec3, radius: Float, color: Rgba, segments: Int = 28) {
        var prev = center + u * radius
        for (i in 1..segments) {
            val a = i * 6.2832f / segments
            val p = center + u * (cos(a) * radius) + v * (sin(a) * radius)
            lines.line(prev, p, color)
            prev = p
        }
    }

    private fun cross(p: Vec3, size: Float, color: Rgba) {
        lines.line(p - Vec3(size, 0f, 0f), p + Vec3(size, 0f, 0f), color)
        lines.line(p - Vec3(0f, size, 0f), p + Vec3(0f, size, 0f), color)
        lines.line(p - Vec3(0f, 0f, size), p + Vec3(0f, 0f, size), color)
    }

    private fun buildTools(pulse: Float) {
        val x = Vec3(1f, 0f, 0f)
        val z = Vec3(0f, 0f, 1f)
        engine.reticle?.let {
            ring(it, x, z, 0.03f, RETICLE.alpha(0.6f + 0.4f * pulse))
            ring(it, x, z, 0.006f, RETICLE)
            if (engine.tool == Tool.PLACE_SUBJECT) lines.line(it, it + Vec3.UP * 0.12f, RETICLE)
        }
        engine.subjectAnchor?.pose?.toPose3()?.t?.let { c ->
            cross(c, 0.025f, RETICLE)
        }
        val a = engine.scaleA
        if (a != null) {
            cross(a, 0.012f, SCALE)
            val b = engine.scaleB ?: engine.reticle
            if (b != null) {
                lines.line(a, b, SCALE)
                cross(b, 0.012f, SCALE)
            }
        }
    }

    // ---------------------------------------------------------------- dome

    private fun drawDome(pulse: Float) {
        val center = engine.subjectAnchor?.pose?.toPose3()?.t ?: return
        val dome = engine.dome
        val complete = dome.isComplete
        val target = engine.hintCell
        domeTris.clear()
        domeLines.clear()
        for (cell in dome.cells) {
            val n = dome.count(cell.index)
            val fill: Rgba
            val edge: Rgba
            when {
                cell.index == target -> {
                    fill = TARGET.alpha(0.10f + 0.22f * pulse)
                    edge = TARGET.alpha(0.55f + 0.45f * pulse)
                }
                n == 0 -> { fill = EMPTY.alpha(0.04f); edge = EMPTY.alpha(0.30f) }
                n == 1 -> { fill = MARGINAL.alpha(0.26f); edge = MARGINAL.alpha(0.55f) }
                else -> {
                    fill = GOOD.alpha(if (complete) 0.30f + 0.14f * pulse else 0.32f)
                    edge = GOOD.alpha(0.65f)
                }
            }
            domeMesh.emit(cell.index, domeTris, domeLines, fill, edge)
        }
        Matrix.setIdentityM(model, 0)
        Matrix.translateM(model, 0, center.x, center.y, center.z)
        val r = engine.subjectRadius
        Matrix.scaleM(model, 0, r, r, r)
        Matrix.multiplyMM(mvp, 0, viewProj, 0, model, 0)
        GLES20.glUniformMatrix4fv(uMvp, 1, false, mvp, 0)

        // Far side first and dimmer, so the half of the dome facing you reads clearly.
        GLES20.glEnable(GLES20.GL_CULL_FACE)
        GLES20.glCullFace(GLES20.GL_FRONT)
        GLES20.glUniform4f(uTint, 1f, 1f, 1f, 0.45f)
        draw(domeTris, GLES20.GL_TRIANGLES)
        GLES20.glCullFace(GLES20.GL_BACK)
        GLES20.glUniform4f(uTint, 1f, 1f, 1f, 1f)
        draw(domeTris, GLES20.GL_TRIANGLES)
        GLES20.glDisable(GLES20.GL_CULL_FACE)
        GLES20.glLineWidth(2f)
        draw(domeLines, GLES20.GL_LINES)
        GLES20.glLineWidth(3f)
    }

    /** Pre-tessellated unit-sphere patches, one per coverage cell, with a gap between neighbours. */
    private class DomeMesh(dome: CoverageDome) {
        private val triVerts: List<FloatArray>
        private val lineVerts: List<FloatArray>

        init {
            val t = ArrayList<FloatArray>()
            val l = ArrayList<FloatArray>()
            for (cell in dome.cells) {
                val inset = 1.1f
                val az0 = cell.azStart + inset
                val az1 = cell.azEnd - inset
                val el0 = cell.elStart + inset
                val el1 = cell.elEnd - inset
                val na = ceil((az1 - az0) / 7.5f).toInt().coerceAtLeast(1)
                val ne = 3
                val tv = ArrayList<Float>()
                val lv = ArrayList<Float>()
                fun p(i: Int, j: Int) = CoverageDome.directionOf(az0 + (az1 - az0) * i / na, el0 + (el1 - el0) * j / ne)
                fun MutableList<Float>.put(v: Vec3) { add(v.x); add(v.y); add(v.z) }
                for (j in 0 until ne) for (i in 0 until na) {
                    val a = p(i, j); val b = p(i + 1, j); val c = p(i + 1, j + 1); val d = p(i, j + 1)
                    tv.put(a); tv.put(b); tv.put(c)
                    tv.put(a); tv.put(c); tv.put(d)
                }
                for (i in 0 until na) {
                    lv.put(p(i, 0)); lv.put(p(i + 1, 0))
                    lv.put(p(i, ne)); lv.put(p(i + 1, ne))
                }
                for (j in 0 until ne) {
                    lv.put(p(0, j)); lv.put(p(0, j + 1))
                    lv.put(p(na, j)); lv.put(p(na, j + 1))
                }
                t += tv.toFloatArray()
                l += lv.toFloatArray()
            }
            triVerts = t
            lineVerts = l
        }

        fun emit(cell: Int, tris: VertexBatch, lines: VertexBatch, fill: Rgba, edge: Rgba) {
            val tv = triVerts[cell]
            var i = 0
            while (i < tv.size) { tris.add(tv[i], tv[i + 1], tv[i + 2], fill.r, fill.g, fill.b, fill.a); i += 3 }
            val lv = lineVerts[cell]
            i = 0
            while (i < lv.size) { lines.add(lv[i], lv[i + 1], lv[i + 2], edge.r, edge.g, edge.b, edge.a); i += 3 }
        }
    }

    // ---------------------------------------------------------------- point cloud

    private fun drawPoints() {
        val store = engine.points
        val n = store.size
        if (n == 0) return
        if (n != uploadedPoints) {
            pointBatch.clear()
            synchronized(store) {
                val xyz = store.xyz
                val rgb = store.rgb
                for (i in 0 until n) {
                    val j = i * 3
                    // Lift the real colour toward the trail tint so points read against the video.
                    val r = (rgb[j].toInt() and 0xFF) / 255f * 0.55f + POINT_TINT.r * 0.45f
                    val g = (rgb[j + 1].toInt() and 0xFF) / 255f * 0.55f + POINT_TINT.g * 0.45f
                    val b = (rgb[j + 2].toInt() and 0xFF) / 255f * 0.55f + POINT_TINT.b * 0.45f
                    pointBatch.add(xyz[j], xyz[j + 1], xyz[j + 2], r, g, b, 0.85f)
                }
            }
            GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, pointVbo)
            GLES20.glBufferData(
                GLES20.GL_ARRAY_BUFFER, pointBatch.count * VertexBatch.STRIDE * 4,
                pointBatch.buffer(), GLES20.GL_STATIC_DRAW,
            )
            uploadedPoints = pointBatch.count
        }
        GLES20.glUniformMatrix4fv(uMvp, 1, false, viewProj, 0)
        GLES20.glUniform1f(uPointSize, 7f)
        GLES20.glUniform1f(uRound, 1f)
        GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, pointVbo)
        GLES20.glEnableVertexAttribArray(aPos)
        GLES20.glEnableVertexAttribArray(aColor)
        GLES20.glVertexAttribPointer(aPos, 3, GLES20.GL_FLOAT, false, VertexBatch.STRIDE * 4, 0)
        GLES20.glVertexAttribPointer(aColor, 4, GLES20.GL_FLOAT, false, VertexBatch.STRIDE * 4, 12)
        GLES20.glDrawArrays(GLES20.GL_POINTS, 0, uploadedPoints)
        GLES20.glDisableVertexAttribArray(aPos)
        GLES20.glDisableVertexAttribArray(aColor)
        GLES20.glBindBuffer(GLES20.GL_ARRAY_BUFFER, 0)
        GLES20.glUniform1f(uRound, 0f)
    }

    // ---------------------------------------------------------------- loop-closure ghost

    /**
     * Draws the first keyframe's photo as a half-transparent sheet locked to the live camera,
     * using that photo's own intrinsics. When the ghost and the live view coincide, the phone is
     * physically back where frame one was taken.
     */
    private fun drawLoopOverlay(camera: Camera) {
        val overlay = engine.loopOverlay ?: return
        if (overlay !== overlayFor) {
            GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, overlayTexture)
            GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MIN_FILTER, GLES20.GL_LINEAR)
            GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MAG_FILTER, GLES20.GL_LINEAR)
            GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_S, GLES20.GL_CLAMP_TO_EDGE)
            GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_CLAMP_TO_EDGE)
            GLUtils.texImage2D(GLES20.GL_TEXTURE_2D, 0, overlay.bitmap, 0)
            overlayFor = overlay
        }
        val k = overlay.intrinsics
        val l = -k.cx / k.fx
        val r = (k.width - k.cx) / k.fx
        val t = k.cy / k.fy
        val b = -(k.height - k.cy) / k.fy
        // x, y, z in the sensor-oriented camera frame at unit depth, then u, v (v = 0 is the top row).
        overlayVerts.clear()
        overlayVerts.put(floatArrayOf(
            l, b, -1f, 0f, 1f,
            r, b, -1f, 1f, 1f,
            l, t, -1f, 0f, 0f,
            r, t, -1f, 1f, 0f,
        ))
        camera.pose.toMatrix(model, 0)
        Matrix.multiplyMM(mvp, 0, viewProj, 0, model, 0)
        GLES20.glUseProgram(texProgram)
        GLES20.glUniformMatrix4fv(GLES20.glGetUniformLocation(texProgram, "u_MVP"), 1, false, mvp, 0)
        GLES20.glUniform1f(GLES20.glGetUniformLocation(texProgram, "u_Alpha"), 0.5f)
        GLES20.glActiveTexture(GLES20.GL_TEXTURE0)
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, overlayTexture)
        GLES20.glUniform1i(GLES20.glGetUniformLocation(texProgram, "u_Texture"), 0)
        val pos = GLES20.glGetAttribLocation(texProgram, "a_Position")
        val uv = GLES20.glGetAttribLocation(texProgram, "a_TexCoord")
        GLES20.glEnableVertexAttribArray(pos)
        GLES20.glEnableVertexAttribArray(uv)
        overlayVerts.position(0)
        GLES20.glVertexAttribPointer(pos, 3, GLES20.GL_FLOAT, false, 20, overlayVerts)
        overlayVerts.position(3)
        GLES20.glVertexAttribPointer(uv, 2, GLES20.GL_FLOAT, false, 20, overlayVerts)
        GLES20.glDrawArrays(GLES20.GL_TRIANGLE_STRIP, 0, 4)
        GLES20.glDisableVertexAttribArray(pos)
        GLES20.glDisableVertexAttribArray(uv)
    }

    private companion object {
        val GOOD = Rgba.hex(0x4ADE80)
        val MARGINAL = Rgba.hex(0xFACC15)
        val REJECTED = Rgba.hex(0xF87171)
        val TRAIL = Rgba.hex(0xFFFFFF, 0.35f)
        val START = Rgba.hex(0xFFFFFF, 0.9f)
        val EMPTY = Rgba.hex(0xFFFFFF)
        val TARGET = Rgba.hex(0x7DD3FC)
        val RETICLE = Rgba.hex(0xFFFFFF)
        val SCALE = Rgba.hex(0xC4B5FD)
        val POINT_TINT = Rgba.hex(0x7DD3FC)

        const val SCENE_VS = """
            uniform mat4 u_MVP;
            uniform float u_PointSize;
            attribute vec4 a_Position;
            attribute vec4 a_Color;
            varying vec4 v_Color;
            void main() {
                gl_Position = u_MVP * a_Position;
                gl_PointSize = u_PointSize;
                v_Color = a_Color;
            }
        """
        const val SCENE_FS = """
            precision mediump float;
            uniform vec4 u_Tint;
            uniform float u_Round;
            varying vec4 v_Color;
            void main() {
                if (u_Round > 0.5) {
                    vec2 d = gl_PointCoord - vec2(0.5);
                    if (dot(d, d) > 0.25) discard;
                }
                gl_FragColor = v_Color * u_Tint;
            }
        """
        const val TEX_VS = """
            uniform mat4 u_MVP;
            attribute vec4 a_Position;
            attribute vec2 a_TexCoord;
            varying vec2 v_TexCoord;
            void main() { gl_Position = u_MVP * a_Position; v_TexCoord = a_TexCoord; }
        """
        const val TEX_FS = """
            precision mediump float;
            uniform sampler2D u_Texture;
            uniform float u_Alpha;
            varying vec2 v_TexCoord;
            void main() { gl_FragColor = vec4(texture2D(u_Texture, v_TexCoord).rgb, u_Alpha); }
        """
    }
}
