package com.splatrail.app

import com.splatrail.app.capture.CoverageDome
import com.splatrail.app.capture.FrameQuality
import com.splatrail.app.capture.ImageStats
import com.splatrail.app.capture.Intrinsics
import com.splatrail.app.capture.KeyframeSelector
import com.splatrail.app.capture.LoopClosure
import com.splatrail.app.capture.PointCloudStore
import com.splatrail.app.capture.SelectorConfig
import com.splatrail.app.capture.Trigger
import com.splatrail.app.export.ColmapWriter
import com.splatrail.app.export.ExportFrame
import com.splatrail.app.export.TransformsWriter
import com.splatrail.app.math.Pose3
import com.splatrail.app.math.Quat
import com.splatrail.app.math.Vec3
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import kotlin.math.cos
import kotlin.math.sin
import kotlin.random.Random

class CaptureLogicTest {
    private fun axisAngle(axis: Vec3, deg: Float): Quat {
        val a = Math.toRadians(deg.toDouble()).toFloat() / 2f
        val n = axis.normalized()
        return Quat(n.x * sin(a), n.y * sin(a), n.z * sin(a), cos(a))
    }

    private val k = Intrinsics(1500f, 1490f, 960f, 540f, 1920, 1080)

    // ---- export conventions ----------------------------------------------------------------

    @Test
    fun colmapPoseOfIdentityCamera() {
        val p = ColmapWriter.worldToCamera(Pose3(Vec3(1f, 2f, 3f), Quat.IDENTITY))
        // An OpenGL camera with identity rotation is an OpenCV camera rotated 180 degrees about X,
        // and the COLMAP world is ARCore's rotated 180 degrees about X: the two cancel.
        assertEquals(1f, p.qw, 1e-6f)
        assertEquals(0f, p.qx, 1e-6f)
        // Centre (1, 2, 3) becomes (1, -2, -3) in the COLMAP world; t = -R * C.
        assertEquals(-1f, p.tx, 1e-5f)
        assertEquals(2f, p.ty, 1e-5f)
        assertEquals(3f, p.tz, 1e-5f)
    }

    /** A world point must land on the same pixel through the ARCore pose and through COLMAP's. */
    @Test
    fun colmapProjectionMatchesArcoreProjection() {
        val rnd = Random(7)
        repeat(50) {
            val pose = Pose3(
                Vec3(rnd.nextFloat() * 4 - 2, rnd.nextFloat() * 2, rnd.nextFloat() * 4 - 2),
                axisAngle(Vec3(rnd.nextFloat() - .5f, rnd.nextFloat() - .5f, rnd.nextFloat() - .5f), rnd.nextFloat() * 360f),
            )
            // A point one to three metres in front of the camera.
            val local = Vec3(rnd.nextFloat() - .5f, rnd.nextFloat() - .5f, -(1f + rnd.nextFloat() * 2f))
            val world = pose.transformPoint(local)
            val uGl = k.fx * local.x / -local.z + k.cx
            val vGl = k.fy * -local.y / -local.z + k.cy

            val c = ColmapWriter.worldToCamera(pose)
            val cam = Quat(c.qx, c.qy, c.qz, c.qw).rotate(ColmapWriter.toColmapWorld(world)) + Vec3(c.tx, c.ty, c.tz)
            assertTrue("point must be in front of the COLMAP camera", cam.z > 0)
            assertEquals(uGl, k.fx * cam.x / cam.z + k.cx, 0.05f)
            assertEquals(vGl, k.fy * cam.y / cam.z + k.cy, 0.05f)
        }
    }

    @Test
    fun colmapFilesAreWellFormed() {
        val frames = listOf(
            ExportFrame("000001.jpg", k, Pose3(Vec3(0f, 0f, 1f), Quat.IDENTITY)),
            ExportFrame("000002.jpg", k, Pose3(Vec3(1f, 0f, 0f), axisAngle(Vec3.UP, 90f)), 8_000_000L, 200),
        )
        val cameras = ColmapWriter.cameras(frames).lines().filter { it.isNotBlank() && !it.startsWith("#") }
        assertEquals(listOf("1", "PINHOLE", "1920", "1080"), cameras.single().split(" ").take(4))

        val images = ColmapWriter.images(frames, scale = 2f).lines().dropWhile { it.startsWith("#") }
        // Two lines per image, the second (2D points) empty.
        assertEquals(10, images[0].split(" ").size)
        assertEquals("", images[1])
        assertEquals("000002.jpg", images[2].split(" ").last())
        // Centre (0,0,1) is (0,0,-1) in the COLMAP world; R = I, so t = -C = (0,0,1); scale doubles it.
        assertEquals(2.0, images[0].split(" ")[7].toDouble(), 1e-5)

        val store = PointCloudStore()
        store.add(0.5f, 1f, -2f, 10, 20, 30)
        val out = ByteArrayOutputStream()
        ColmapWriter.writePoints(out, store, scale = 2f)
        val point = out.toString().lines().first { !it.startsWith("#") }.split(" ")
        assertEquals(8, point.size)
        assertEquals(1.0, point[1].toDouble(), 1e-6)
        // Y and Z flip with the COLMAP world.
        assertEquals(-2.0, point[2].toDouble(), 1e-6)
        assertEquals(4.0, point[3].toDouble(), 1e-6)
        assertEquals(listOf("10", "20", "30"), point.subList(4, 7))
    }

    @Test
    fun transformsJsonCarriesCameraToWorld() {
        val pose = Pose3(Vec3(0.25f, 1.5f, -3f), axisAngle(Vec3.UP, 90f))
        val json = TransformsWriter.write(listOf(ExportFrame("000001.jpg", k, pose)), plyPath = "sparse_pc.ply")
        assertTrue(json.contains("\"file_path\": \"images/000001.jpg\""))
        assertTrue(json.contains("\"ply_file_path\": \"sparse_pc.ply\""))
        val rows = Regex("""\[([-0-9.e+, ]+)\]""").findAll(json.substringAfter("transform_matrix"))
            .map { m -> m.groupValues[1].split(",").map { it.trim().toDouble() } }.toList()
        assertEquals(4, rows.size)
        assertEquals(0.25, rows[0][3], 1e-6)
        assertEquals(1.5, rows[1][3], 1e-6)
        assertEquals(-3.0, rows[2][3], 1e-6)
        // Third column is the camera's +Z (backward) axis in world space: -forward.
        val f = pose.forward
        assertEquals(-f.x.toDouble(), rows[0][2], 1e-5)
        assertEquals(-f.z.toDouble(), rows[2][2], 1e-5)
        // Braces and brackets balance.
        assertEquals(json.count { it == '{' }, json.count { it == '}' })
        assertEquals(json.count { it == '[' }, json.count { it == ']' })
    }

    // ---- intrinsics ------------------------------------------------------------------------

    @Test
    fun intrinsicsRescaleAcrossAspectRatios() {
        val cpu = Intrinsics(500f, 500f, 320f, 240f, 640, 480)   // 4:3 on a 4:3 sensor: full frame
        val full = cpu.forStream(4000, 3000, 4f / 3f)
        assertEquals(3125f, full.fx, 0.01f)
        assertEquals(2000f, full.cx, 0.01f)
        assertEquals(1500f, full.cy, 0.01f)
        // 16:9 keeps the full sensor width, so focal length in pixels scales with width only.
        val uhd = cpu.forStream(3840, 2160, 4f / 3f)
        assertEquals(500f * 3840 / 640, uhd.fx, 0.01f)
        assertEquals(1080f, uhd.cy, 0.01f)
        // And back again: a 16:9 CPU image on a 4:3 sensor to a 4:3 still.
        val back = uhd.forStream(640, 480, 4f / 3f)
        assertEquals(cpu.fx, back.fx, 0.01f)
        assertEquals(cpu.cy, back.cy, 0.01f)
    }

    // ---- keyframe selection ----------------------------------------------------------------

    @Test
    fun selectorTriggersOnMotionOrRotation() {
        val s = KeyframeSelector(SelectorConfig(moveThresholdM = 0.1f, rotateThresholdDeg = 8f))
        assertTrue(s.trigger(Pose3.IDENTITY)!!.first)
        s.accept(Pose3.IDENTITY)
        assertNull(s.trigger(Pose3(Vec3(0.05f, 0f, 0f), Quat.IDENTITY)))
        assertNotNull(s.trigger(Pose3(Vec3(0.11f, 0f, 0f), Quat.IDENTITY)))
        assertNull(s.trigger(Pose3(Vec3.ZERO, axisAngle(Vec3.UP, 5f))))
        assertEquals(10f, s.trigger(Pose3(Vec3.ZERO, axisAngle(Vec3.UP, 10f)))!!.angleDeg, 0.01f)
    }

    @Test
    fun selectorGradesBlurAndGaps() {
        val s = KeyframeSelector(SelectorConfig(moveThresholdM = 0.1f, rotateThresholdDeg = 8f, blurStrictness = 0.5f))
        val normal = Trigger(0.1f, 0f, false)
        repeat(10) { assertEquals(FrameQuality.GOOD, s.classify(400f, normal, false)) }
        assertEquals(FrameQuality.REJECTED, s.classify(60f, normal, false))    // far softer than neighbours
        assertEquals(FrameQuality.MARGINAL, s.classify(220f, normal, false))   // a bit soft
        assertEquals(FrameQuality.MARGINAL, s.classify(400f, Trigger(0.4f, 0f, false), false)) // overlap gap
        assertEquals(FrameQuality.MARGINAL, s.classify(400f, normal, true))    // moving too fast
        assertEquals(FrameQuality.REJECTED, s.classify(2f, normal, false))     // featureless smear
    }

    @Test
    fun laplacianVarianceSeparatesSharpFromFlat() {
        val w = 720; val h = 480
        val sharp = ByteBuffer.allocate(w * h)
        val flat = ByteBuffer.allocate(w * h)
        for (y in 0 until h) for (x in 0 until w) {
            sharp.put(y * w + x, (if ((x / 8 + y / 8) % 2 == 0) 220 else 30).toByte())
            flat.put(y * w + x, 120.toByte())
        }
        val a = ImageStats.measure(sharp, w, h, w)
        val b = ImageStats.measure(flat, w, h, w)
        assertTrue(a.sharpness > 1000f)
        assertEquals(0f, b.sharpness, 1e-3f)
        assertEquals(120f, b.meanLuma, 0.5f)
        val white = ByteBuffer.allocate(w * h).also { buf -> repeat(w * h) { buf.put(it, 255.toByte()) } }
        assertTrue(ImageStats.measure(white, w, h, w).harshHighlights)
    }

    // ---- coverage dome ---------------------------------------------------------------------

    private fun orbit(azDeg: Float, elDeg: Float, r: Float = 1f): Pair<Vec3, Vec3> {
        val pos = CoverageDome.directionOf(azDeg, elDeg) * r
        return pos to (-pos).normalized()
    }

    @Test
    fun domeFillsOnlyWhenLookingAtSubject() {
        val dome = CoverageDome()
        assertEquals(62, dome.cells.size)
        val (pos, fwd) = orbit(10f, 10f)
        assertNull("looking away must not count", dome.mark(Vec3.ZERO, 0.2f, pos, -fwd))
        val cell = dome.mark(Vec3.ZERO, 0.2f, pos, fwd)
        assertNotNull(cell)
        assertEquals(0, dome.cells[cell!!].band)
        assertEquals(1, dome.coveredCells)
        assertNull("from underneath", dome.mark(Vec3.ZERO, 0.2f, Vec3(0f, -1f, 0.2f), Vec3(0f, 1f, -0.2f).normalized()))
    }

    @Test
    fun domeCompletesAndHintsTowardGaps() {
        val dome = CoverageDome()
        // Shoot the whole lowest ring only.
        var az = 2f
        while (az < 360f) { val (p, f) = orbit(az, 10f); dome.mark(Vec3.ZERO, 0.2f, p, f); az += 5f }
        assertEquals(24, dome.coveredCells)
        assertTrue(!dome.isComplete)
        val (pos, _) = orbit(40f, 10f)
        assertEquals(CoverageDome.Move.HIGHER, dome.hint(Vec3.ZERO, pos, Vec3(1f, 0f, 0f))!!.move)

        // Fill everything except one cell in the lowest band and ask for directions beside it.
        val fresh = CoverageDome()
        val gap = fresh.cells.first { it.band == 0 && it.azStart == 90f }
        for (c in fresh.cells) if (c != gap) {
            val (p, f) = orbit(c.azMid, c.elMid); fresh.mark(Vec3.ZERO, 0.2f, p, f)
        }
        assertTrue(fresh.isComplete)
        // Standing at azimuth 60 (just short of the gap at 90..105), facing the centre.
        val (here, fwd) = orbit(60f, 10f)
        val right = fwd.cross(Vec3.UP).normalized()
        val hint = fresh.hint(Vec3.ZERO, here, right)!!
        assertEquals(gap.index, hint.targetCell)
        // Azimuth grows from +Z toward +X; that is to the left of a camera at az 60 facing inward.
        val expected = if ((gap.direction - here.normalized()).dot(right) > 0) CoverageDome.Move.RIGHT else CoverageDome.Move.LEFT
        assertEquals(expected, hint.move)
    }

    // ---- loop closure ----------------------------------------------------------------------

    @Test
    fun loopClosureSpreadsDriftAlongTheTrail() {
        // Walk a circle; simulate drift that grows linearly to 10 cm by the end.
        val n = 40
        val truth = (0..n).map { i ->
            val a = i * 6.2832f / n
            Pose3(Vec3(cos(a), 0f, sin(a)), axisAngle(Vec3.UP, -i * 360f / n))
        }
        val driftEnd = Vec3(0.1f, 0f, 0f)
        val drifted = truth.mapIndexed { i, p -> Pose3(p.t + driftEnd * (i.toFloat() / n), p.q) }

        // Back at the start, ARCore reports drifted.last() where the truth is truth.first().
        val r = LoopClosure.measure(start = drifted.first(), now = drifted.last())
        assertEquals(0.1f, r.gapMeters, 1e-3f)
        val fixed = LoopClosure.distribute(drifted, r.error)
        assertEquals(0f, fixed.first().t.distanceTo(truth.first().t), 1e-4f)
        assertEquals(0f, fixed.last().t.distanceTo(truth.last().t), 1e-3f)
        val worstBefore = drifted.indices.maxOf { drifted[it].t.distanceTo(truth[it].t) }
        val worstAfter = fixed.indices.maxOf { fixed[it].t.distanceTo(truth[it].t) }
        assertTrue("correction should shrink the error ($worstBefore -> $worstAfter)", worstAfter < worstBefore * 0.2f)
    }

    @Test
    fun pointCloudDeduplicatesAndRoundTrips() {
        val store = PointCloudStore(voxelSize = 0.02f)
        assertTrue(store.add(0.101f, 0f, 0f, 1, 2, 3))
        assertTrue(!store.add(0.105f, 0.001f, 0f, 9, 9, 9))
        assertTrue(store.add(-0.5f, 0f, 0f, 4, 5, 6))
        val f = java.io.File.createTempFile("pts", ".bin")
        store.save(f)
        val back = PointCloudStore.load(f)
        assertEquals(2, back.size)
        assertEquals(-0.5f, back.xyz[3], 0f)
        assertEquals(6, back.rgb[5].toInt())
        f.delete()
    }
}
