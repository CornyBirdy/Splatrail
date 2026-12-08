package com.splatrail.app

import com.splatrail.app.capture.Intrinsics
import com.splatrail.app.export.ColmapWriter
import com.splatrail.app.export.ExportFrame
import com.splatrail.app.export.FlagReason
import com.splatrail.app.export.GateFrame
import com.splatrail.app.export.GateInput
import com.splatrail.app.export.NextSteps
import com.splatrail.app.export.QualityGate
import com.splatrail.app.export.RealityScanWriter
import com.splatrail.app.export.Severity
import com.splatrail.app.export.TransformsWriter
import com.splatrail.app.math.Pose3
import com.splatrail.app.math.Quat
import com.splatrail.app.math.Vec3
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element
import javax.xml.parsers.DocumentBuilderFactory
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.random.Random

class ExportPipelineTest {
    private val k = Intrinsics(3000f, 2990f, 1930f, 1075f, 3840, 2160)

    private fun axisAngle(axis: Vec3, deg: Float): Quat {
        val a = Math.toRadians(deg.toDouble()).toFloat() / 2f
        val n = axis.normalized()
        return Quat(n.x * sin(a), n.y * sin(a), n.z * sin(a), cos(a))
    }

    /** Camera-to-world pose (OpenGL axes) at [pos] looking at [target], world +Y up. */
    private fun lookAt(pos: Vec3, target: Vec3): Pose3 {
        val f = (target - pos).normalized()
        val r = f.cross(Vec3.UP).normalized()
        val u = r.cross(f)
        val b = -f // camera +Z
        // Columns r, u, b; to quaternion.
        val m00 = r.x; val m01 = u.x; val m02 = b.x
        val m10 = r.y; val m11 = u.y; val m12 = b.y
        val m20 = r.z; val m21 = u.z; val m22 = b.z
        val tr = m00 + m11 + m22
        val q = if (tr > 0f) {
            val s = sqrt(tr + 1f) * 2f
            Quat((m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s, 0.25f * s)
        } else if (m00 > m11 && m00 > m22) {
            val s = sqrt(1f + m00 - m11 - m22) * 2f
            Quat(0.25f * s, (m01 + m10) / s, (m02 + m20) / s, (m21 - m12) / s)
        } else if (m11 > m22) {
            val s = sqrt(1f + m11 - m00 - m22) * 2f
            Quat((m01 + m10) / s, 0.25f * s, (m12 + m21) / s, (m02 - m20) / s)
        } else {
            val s = sqrt(1f + m22 - m00 - m11) * 2f
            Quat((m02 + m20) / s, (m12 + m21) / s, 0.25f * s, (m10 - m01) / s)
        }
        return Pose3(pos, q.normalized())
    }

    private fun randomPose(rnd: Random) = Pose3(
        Vec3(rnd.nextFloat() * 4 - 2, rnd.nextFloat() * 2, rnd.nextFloat() * 4 - 2),
        axisAngle(Vec3(rnd.nextFloat() - .5f, rnd.nextFloat() - .5f, rnd.nextFloat() - .5f), rnd.nextFloat() * 360f),
    )

    // ---- LichtFeld Studio ------------------------------------------------------------------

    /** Row-major 4x4 helpers, enough to mirror LichtFeld's loader. */
    private fun mul(a: DoubleArray, b: DoubleArray) = DoubleArray(16) { i ->
        val r = i / 4; val c = i % 4
        (0..3).sumOf { a[r * 4 + it] * b[it * 4 + c] }
    }

    private fun rigidInverse(m: DoubleArray): DoubleArray {
        val out = DoubleArray(16)
        for (r in 0..2) for (c in 0..2) out[r * 4 + c] = m[c * 4 + r]
        for (r in 0..2) out[r * 4 + 3] = -(0..2).sumOf { out[r * 4 + it] * m[it * 4 + 3] }
        out[15] = 1.0
        return out
    }

    /**
     * What LichtFeld Studio's transforms.json loader does (src/io/formats/transforms.cpp):
     * c2w[:3, 1:3] *= -1, w2c = inverse(c2w), then w2c = w2c * diag(1, -1, -1, 1).
     * Its COLMAP loader takes images.txt as is. Both must yield the same camera.
     */
    @Test
    fun lichtFeldSeesTheSameCamerasThroughEitherLoader() {
        val rnd = Random(11)
        repeat(30) {
            val pose = randomPose(rnd)
            val frame = ExportFrame("000001.jpg", k, pose)
            val json = TransformsWriter.write(listOf(frame), scale = 1.5f)
            val rows = Regex("""\[([-0-9.e+, ]+)\]""").findAll(json.substringAfter("transform_matrix"))
                .map { m -> m.groupValues[1].split(",").map { it.trim().toDouble() } }.toList()
            val c2w = DoubleArray(16) { rows[it / 4][it % 4] }
            for (r in 0..2) { c2w[r * 4 + 1] *= -1.0; c2w[r * 4 + 2] *= -1.0 }
            val flip = doubleArrayOf(1.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
            val viaTransforms = mul(rigidInverse(c2w), flip)

            val p = ColmapWriter.worldToCamera(pose, scale = 1.5f)
            val r = Quat(p.qx, p.qy, p.qz, p.qw).toMatrix3()
            for (row in 0..2) {
                for (col in 0..2) assertEquals(viaTransforms[row * 4 + col], r[row * 3 + col].toDouble(), 2e-5)
            }
            assertEquals(viaTransforms[3], p.tx.toDouble(), 1e-4)
            assertEquals(viaTransforms[7], p.ty.toDouble(), 1e-4)
            assertEquals(viaTransforms[11], p.tz.toDouble(), 1e-4)
        }
        // And points: LichtFeld turns sparse_pc.ply by diag(1, -1, -1); points3D.txt is already turned.
        val q = Vec3(0.3f, 1.2f, -0.7f)
        assertEquals(Vec3(0.3f, -1.2f, 0.7f), ColmapWriter.toColmapWorld(q))
    }

    /** COLMAP-world cameras have +Y down, the way LichtFeld and the 3DGS viewers expect. */
    @Test
    fun colmapWorldIsYDown() {
        val pose = lookAt(Vec3(0f, 1.5f, 2f), Vec3(0f, 1.5f, 0f)) // level, eye height 1.5 m
        val p = ColmapWriter.worldToCamera(pose)
        val w2c = Quat(p.qx, p.qy, p.qz, p.qw)
        val down = w2c.conjugate().rotate(Vec3(0f, 1f, 0f)) // the image's down direction in the world
        assertEquals(1f, down.y, 1e-5f)
        val centre = w2c.conjugate().rotate(-Vec3(p.tx, p.ty, p.tz))
        assertEquals(-1.5f, centre.y, 1e-5f)
    }

    // ---- RealityScan -----------------------------------------------------------------------

    /** A world point must land on the same pixel through ARCore's camera and through the XMP's. */
    @Test
    fun realityScanProjectionMatchesArcore() {
        val rnd = Random(3)
        repeat(50) {
            val pose = randomPose(rnd)
            val local = Vec3(rnd.nextFloat() - .5f, rnd.nextFloat() - .5f, -(1f + rnd.nextFloat() * 2f))
            val world = pose.transformPoint(local)
            val uGl = k.fx * local.x / -local.z + k.cx
            val vGl = k.fy * -local.y / -local.z + k.cy

            val c = RealityScanWriter.camera(ExportFrame("a.jpg", k, pose))
            val x = RealityScanWriter.toRealityScanWorld(world) - c.position
            val m = c.rotation
            val cam = Vec3(
                m[0] * x.x + m[1] * x.y + m[2] * x.z,
                m[3] * x.x + m[4] * x.y + m[5] * x.z,
                m[6] * x.x + m[7] * x.y + m[8] * x.z,
            )
            assertTrue("point must be in front of the camera", cam.z > 0)
            val longSide = maxOf(k.width, k.height)
            val f = c.focal35mm * longSide / 36f
            val cx = k.width / 2f + c.principalU * longSide
            val cy = k.height / 2f + c.principalV * longSide
            assertEquals(uGl, f * cam.x / cam.z + cx, 0.2f)
            assertEquals(vGl, f * c.aspectRatio * cam.y / cam.z + cy, 0.2f)
        }
    }

    @Test
    fun realityScanWorldIsZUpAndScaled() {
        val pose = lookAt(Vec3(0f, 1.5f, 2f), Vec3(0f, 1.5f, 0f))
        val c = RealityScanWriter.camera(ExportFrame("a.jpg", k, pose), scale = 2f)
        assertEquals(3f, c.position.z, 1e-5f) // height, doubled
        assertEquals(-4f, c.position.y, 1e-5f) // ARCore +Z maps to -Y
        // Rotation rows are camera axes in the world: row 1 is image-down, which must point at -Z.
        assertEquals(-1f, c.rotation[5], 1e-5f)
        // Rotation is orthonormal.
        val m = c.rotation
        for (i in 0..2) for (j in 0..2) {
            val dot = (0..2).sumOf { (m[i * 3 + it] * m[j * 3 + it]).toDouble() }
            assertEquals(if (i == j) 1.0 else 0.0, dot, 1e-5)
        }
        assertEquals(28.125f, c.focal35mm, 1e-3f) // 3000 px over a 3840 px long side, as 36 mm
    }

    @Test
    fun xmpSidecarIsWellFormed() {
        val pose = lookAt(Vec3(1f, 1f, 1f), Vec3.ZERO)
        val xml = RealityScanWriter.xmp(ExportFrame("000007.jpg", k, pose), calibrationGroup = 2)
        assertEquals("000007.xmp", RealityScanWriter.sidecarName("000007.jpg"))

        val doc = DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }
            .newDocumentBuilder().parse(xml.byteInputStream())
        val ns = "http://www.capturingreality.com/ns/xcr/1.1#"
        val desc = doc.getElementsByTagNameNS("http://www.w3.org/1999/02/22-rdf-syntax-ns#", "Description").item(0) as Element
        assertEquals("initial", desc.getAttributeNS(ns, "PosePrior"))
        assertEquals("initial", desc.getAttributeNS(ns, "CalibrationPrior"))
        assertEquals("absolute", desc.getAttributeNS(ns, "Coordinates"))
        assertEquals("2", desc.getAttributeNS(ns, "CalibrationGroup"))
        assertEquals(28.125, desc.getAttributeNS(ns, "FocalLength35mm").toDouble(), 1e-3)
        val rotation = doc.getElementsByTagNameNS(ns, "Rotation").item(0).textContent.trim().split(" ")
        assertEquals(9, rotation.size)
        rotation.forEach { it.toDouble() }
        val position = doc.getElementsByTagNameNS(ns, "Position").item(0).textContent.trim().split(" ").map { it.toDouble() }
        assertEquals(listOf(1.0, -1.0, 1.0), position.map { Math.round(it * 1e6) / 1e6 })
        assertFalse("decimal separator must be a dot whatever the locale", xml.contains(Regex("""\d,\d""")))
    }

    // ---- quality gate ----------------------------------------------------------------------

    /** Frames on three rings around the origin, all looking at it. */
    private fun orbit(perRing: Int = 30, radius: Float = 1f, heights: List<Float> = listOf(0.1f, 0.5f, 0.9f)): List<GateFrame> {
        var id = 0L
        val out = ArrayList<GateFrame>()
        for (h in heights) for (i in 0 until perRing) {
            val a = Math.toRadians(360.0 * i / perRing)
            val pos = Vec3((radius * sin(a)).toFloat(), h, (radius * cos(a)).toFloat())
            out += GateFrame(++id, lookAt(pos, Vec3.ZERO), sharpness = 200f + (id % 5) * 10f, meanLuma = 120f, clippedFraction = 0.01f)
        }
        return out
    }

    @Test
    fun gateFlagsBlurAndBadExposure() {
        val frames = orbit().toMutableList()
        frames[10] = frames[10].copy(sharpness = 40f)
        frames[20] = frames[20].copy(meanLuma = 12f)
        frames[30] = frames[30].copy(meanLuma = 240f)
        frames[40] = frames[40].copy(clippedFraction = 0.3f)
        val flagged = QualityGate.flag(frames)
        assertEquals(setOf(FlagReason.BLURRY), flagged[frames[10].id])
        assertEquals(setOf(FlagReason.TOO_DARK), flagged[frames[20].id])
        assertEquals(setOf(FlagReason.TOO_BRIGHT), flagged[frames[30].id])
        assertEquals(setOf(FlagReason.BLOWN_HIGHLIGHTS), flagged[frames[40].id])
        assertEquals(4, flagged.size)

        val keep = QualityGate.evaluate(GateInput(frames), excludeFlagged = false)
        assertEquals(frames.size, keep.keptIds.size)
        assertEquals(Severity.WARN, keep.checks.first { it.title == "Sharpness" }.severity)
        val drop = QualityGate.evaluate(GateInput(frames), excludeFlagged = true)
        assertEquals(frames.size - 4, drop.keptIds.size)
        assertFalse(frames[10].id in drop.keptIds)
        assertEquals(Severity.INFO, drop.checks.first { it.title == "Sharpness" }.severity)
        assertEquals("1 blurry, 1 too dark, 1 too bright, 1 blown highlights", drop.flagSummary())
    }

    @Test
    fun blurIsJudgedAgainstNeighboursNotTheWholeScan() {
        // The first half films a plain table (low sharpness), the second a brick wall (high).
        val frames = orbit().mapIndexed { i, f -> f.copy(sharpness = if (i < 45) 30f else 600f) }
        val flagged = QualityGate.flag(frames)
        // Only the frames right at the switch may look soft next to brick; the plain half is fine.
        assertTrue(flagged.keys.all { id -> frames.indexOfFirst { it.id == id } in 38..44 })
        assertTrue(flagged.size < 8)
    }

    @Test
    fun gateMeasuresCoverageWithAndWithoutASubject() {
        val full = orbit()
        val withSubject = QualityGate.evaluate(GateInput(full, subjectCenter = Vec3.ZERO, subjectRadius = 0.2f), true)
        assertTrue("three full rings cover most of the dome", withSubject.coverage!! > 0.6f)
        assertFalse(withSubject.hasFailures)

        // No subject set: the point the cameras circle is found on its own.
        val centre = QualityGate.convergencePoint(full.map { it.pose })
        assertNotNull(centre)
        assertTrue(centre!!.length() < 0.05f)
        assertNotNull(QualityGate.evaluate(GateInput(full), true).coverage)

        // A quarter circle on one side, with a subject set, is a failure worth confirming.
        val side = orbit(perRing = 30).filter { f -> f.pose.t.x > 0f && f.pose.t.z > 0f }
        val partial = QualityGate.evaluate(GateInput(side, subjectCenter = Vec3.ZERO, subjectRadius = 0.2f), true)
        assertTrue(partial.coverage!! < 0.4f)
        assertEquals(Severity.FAIL, partial.checks.first { it.title == "Coverage" }.severity)
    }

    @Test
    fun forwardFacingScanSkipsCoverage() {
        // Walking along a wall, always facing it.
        val frames = (0 until 40).map { i ->
            val pos = Vec3(i * 0.1f, 1.5f, 2f)
            GateFrame(i.toLong(), lookAt(pos, Vec3(i * 0.1f, 1.5f, 0f)), 200f, 120f)
        }
        assertNull(QualityGate.convergencePoint(frames.map { it.pose }))
        val report = QualityGate.evaluate(GateInput(frames), true)
        assertNull(report.coverage)
        assertEquals(Severity.INFO, report.checks.first { it.title == "Coverage" }.severity)
        assertFalse(report.hasFailures)
    }

    @Test
    fun gateCountsFramesAndGaps() {
        val few = orbit(perRing = 5, heights = listOf(0.5f))
        val report = QualityGate.evaluate(GateInput(few), true)
        assertEquals(Severity.FAIL, report.checks.first { it.title == "Photo count" }.severity)
        assertTrue(report.hasFailures)

        val ring = orbit(perRing = 60, heights = listOf(0.5f))
        assertEquals(0, QualityGate.gaps(ring))
        // Drop a run of frames: one jump across a quarter of the ring.
        val holed = ring.filterIndexed { i, _ -> i !in 10..24 }
        assertEquals(1, QualityGate.gaps(holed))
        assertEquals(Severity.WARN, QualityGate.evaluate(GateInput(holed), true).checks.first { it.title == "Overlap" }.severity)
    }

    @Test
    fun unlockedExposureThatDriftsIsReported() {
        val frames = orbit().mapIndexed { i, f -> f.copy(meanLuma = if (i % 3 == 0) 190f else 110f) }
        val report = QualityGate.evaluate(GateInput(frames, exposureLocked = false), true)
        assertEquals(Severity.WARN, report.checks.first { it.title == "Exposure" }.severity)
        val locked = QualityGate.evaluate(GateInput(frames, exposureLocked = true), true)
        assertEquals(Severity.OK, locked.checks.first { it.title == "Exposure" }.severity)
    }

    // ---- next steps ------------------------------------------------------------------------

    @Test
    fun nextStepsCoverLichtFeldAndDistortion() {
        val ctx = NextSteps.Context("desk_plant", seedPoints = 0, realityScanXmp = true, scaled = false)
        val text = NextSteps.asText(ctx)
        assertTrue(text.contains("LichtFeld"))
        assertTrue(text.contains("desk_plant"))
        assertTrue(text.contains("--pose-opt"))
        assertTrue("must say distortion is not exported", text.contains("Lens distortion is not exported"))
        assertTrue("no seed points means random init", text.contains("random points"))
        assertTrue(text.contains(".xmp"))

        val noXmp = NextSteps.realityScan(ctx.copy(realityScanXmp = false))
        assertEquals(1, noXmp.steps.size)
        assertTrue(NextSteps.lichtFeld(ctx.copy(seedPoints = 500)).steps.any { it.contains("500 seed points") })
    }
}
