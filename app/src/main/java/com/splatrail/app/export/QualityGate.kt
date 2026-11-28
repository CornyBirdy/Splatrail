package com.splatrail.app.export

import com.splatrail.app.capture.CoverageDome
import com.splatrail.app.math.Pose3
import com.splatrail.app.math.Vec3
import com.splatrail.app.math.toDegrees
import kotlin.math.abs
import kotlin.math.acos
import kotlin.math.max
import kotlin.math.roundToInt

/** What the pre-export check needs to know about one keyframe. */
data class GateFrame(
    val id: Long,
    val pose: Pose3,
    /** Variance of the Laplacian measured at capture time. */
    val sharpness: Float,
    /** Mean luma, 0..255. */
    val meanLuma: Float,
    /** Fraction of blown-out pixels, or null for frames captured before it was recorded. */
    val clippedFraction: Float? = null,
)

data class GateInput(
    val frames: List<GateFrame>,
    val subjectCenter: Vec3? = null,
    val subjectRadius: Float? = null,
    val exposureLocked: Boolean = true,
)

enum class Severity { OK, INFO, WARN, FAIL }

enum class FlagReason(val label: String) {
    BLURRY("blurry"), TOO_DARK("too dark"), TOO_BRIGHT("too bright"), BLOWN_HIGHLIGHTS("blown highlights")
}

data class GateCheck(val title: String, val severity: Severity, val detail: String)

data class QualityReport(
    val checks: List<GateCheck>,
    /** Frames that would hurt training, by id, with why. */
    val flagged: Map<Long, Set<FlagReason>>,
    /** Ids that would be exported under the options the report was made for. */
    val keptIds: List<Long>,
    /** Dome coverage of the kept frames, 0..1, or null when it could not be measured. */
    val coverage: Float?,
) {
    val hasFailures get() = checks.any { it.severity == Severity.FAIL }
    val worst get() = checks.maxOfOrNull { it.severity } ?: Severity.OK

    /** "3 blurry, 1 too dark". */
    fun flagSummary(): String = FlagReason.entries
        .mapNotNull { r -> flagged.values.count { r in it }.takeIf { it > 0 }?.let { "$it ${r.label}" } }
        .joinToString(", ")
}

/**
 * The check run before export: finds frames that will hurt training (blur, bad exposure) and
 * judges whether what is left is enough (frame count, coverage around the subject, gaps where
 * neighbouring photos barely overlap).
 *
 * Pure logic, so it is unit-tested; ExportScreen shows the result and decides what to drop.
 */
object QualityGate {
    /** A frame is blurry when its sharpness is below this share of its neighbours' median. */
    const val BLUR_RATIO = 0.45f
    /** Neighbours on each side, in capture order, that a frame's sharpness is judged against. */
    const val BLUR_WINDOW = 7
    const val DARK_LUMA = 30f
    const val BRIGHT_LUMA = 225f
    const val CLIPPED_FRACTION = 0.15f
    const val MIN_FRAMES = 20
    const val GOOD_FRAMES = 60
    /** A step between neighbours this many times the median step leaves too little overlap. */
    const val GAP_STEP_FACTOR = 3f
    const val GAP_ANGLE_DEG = 25f

    fun evaluate(input: GateInput, excludeFlagged: Boolean): QualityReport {
        val frames = input.frames
        val flagged = flag(frames)
        val kept = if (excludeFlagged) frames.filter { it.id !in flagged } else frames
        val checks = ArrayList<GateCheck>()

        checks += countCheck(kept.size, frames.size)
        checks += blurCheck(flagged, excludeFlagged)
        checks += exposureCheck(frames, flagged, input.exposureLocked, excludeFlagged)
        val coverage = coverageOf(kept, input.subjectCenter, input.subjectRadius)
        checks += coverageCheck(coverage, input.subjectCenter != null, kept.size)
        checks += gapCheck(kept)

        return QualityReport(checks, flagged, kept.map { it.id }, coverage?.fraction)
    }

    /** Per-frame problems. Blur is judged against neighbours in capture order, which see similar texture. */
    fun flag(frames: List<GateFrame>): Map<Long, Set<FlagReason>> {
        val out = LinkedHashMap<Long, MutableSet<FlagReason>>()
        fun add(id: Long, r: FlagReason) = out.getOrPut(id) { LinkedHashSet() }.add(r)
        frames.forEachIndexed { i, f ->
            val from = max(0, i - BLUR_WINDOW)
            val to = minOf(frames.lastIndex, i + BLUR_WINDOW)
            val neighbours = (from..to).filter { it != i }.map { frames[it].sharpness }.sorted()
            if (neighbours.size >= 4) {
                val median = neighbours[neighbours.size / 2]
                if (f.sharpness < median * BLUR_RATIO) add(f.id, FlagReason.BLURRY)
            }
            if (f.meanLuma < DARK_LUMA) add(f.id, FlagReason.TOO_DARK)
            if (f.meanLuma > BRIGHT_LUMA) add(f.id, FlagReason.TOO_BRIGHT)
            if ((f.clippedFraction ?: 0f) > CLIPPED_FRACTION) add(f.id, FlagReason.BLOWN_HIGHLIGHTS)
        }
        return out
    }

    private fun countCheck(kept: Int, total: Int): GateCheck {
        val left = if (kept < total) "$kept of $total photos will be exported" else "$kept photos"
        return when {
            kept < MIN_FRAMES -> GateCheck("Photo count", Severity.FAIL, "$left. Splatting needs at least $MIN_FRAMES; aim for 100 to 300.")
            kept < GOOD_FRAMES -> GateCheck("Photo count", Severity.WARN, "$left. Fine for a quick test; aim for 100 to 300 for a good result.")
            else -> GateCheck("Photo count", Severity.OK, "$left.")
        }
    }

    private fun blurCheck(flagged: Map<Long, Set<FlagReason>>, excluding: Boolean): GateCheck {
        val n = flagged.values.count { FlagReason.BLURRY in it }
        return when {
            n == 0 -> GateCheck("Sharpness", Severity.OK, "No photo is much softer than its neighbours.")
            excluding -> GateCheck("Sharpness", Severity.INFO, "$n blurry ${plural(n, "photo")} will be left out.")
            else -> GateCheck("Sharpness", Severity.WARN, "$n ${plural(n, "photo")} much softer than ${if (n == 1) "its" else "their"} neighbours. Blur turns into fuzzy splats.")
        }
    }

    private fun exposureCheck(
        frames: List<GateFrame>, flagged: Map<Long, Set<FlagReason>>, locked: Boolean, excluding: Boolean,
    ): GateCheck {
        val bad = flagged.values.count { it.any { r -> r != FlagReason.BLURRY } }
        val lumas = frames.map { it.meanLuma }.sorted()
        val median = lumas.getOrNull(lumas.size / 2) ?: 0f
        val drifting = if (median > 1f) frames.count { abs(it.meanLuma - median) / median > 0.3f } else 0
        val unstable = !locked && frames.isNotEmpty() && drifting > frames.size / 10
        return when {
            bad > 0 && !excluding ->
                GateCheck("Exposure", Severity.WARN, "$bad ${plural(bad, "photo")} too dark, too bright or blown out.")
            unstable ->
                GateCheck(
                    "Exposure", Severity.WARN,
                    "Exposure was not locked and brightness changes between photos. Turn on exposure compensation in your trainer." +
                        if (bad > 0) " $bad badly exposed ${plural(bad, "photo")} will be left out." else "",
                )
            bad > 0 -> GateCheck("Exposure", Severity.INFO, "$bad badly exposed ${plural(bad, "photo")} will be left out.")
            else -> GateCheck("Exposure", Severity.OK, if (locked) "Locked, and every photo is well exposed." else "Every photo is well exposed.")
        }
    }

    data class Coverage(val fraction: Float, val center: Vec3, val estimated: Boolean)

    /** Dome coverage around the subject, or around where the cameras converge if no subject was set. */
    fun coverageOf(frames: List<GateFrame>, subject: Vec3?, radius: Float?): Coverage? {
        if (frames.isEmpty()) return null
        val center = subject ?: convergencePoint(frames.map { it.pose }) ?: return null
        val r = radius ?: run {
            val d = frames.map { it.pose.t.distanceTo(center) }.sorted()
            d[d.size / 2] * 0.25f
        }
        val dome = CoverageDome()
        frames.forEach { dome.mark(center, r, it.pose.t, it.pose.forward) }
        return Coverage(dome.coverage, center, estimated = subject == null)
    }

    private fun coverageCheck(c: Coverage?, subjectSet: Boolean, kept: Int): GateCheck {
        if (c == null) {
            return GateCheck(
                "Coverage", Severity.INFO,
                if (kept == 0) "Nothing to measure." else "Not measured: no subject centre was set and the photos don't circle one point (fine for rooms and facades).",
            )
        }
        val pct = (c.fraction * 100).roundToInt()
        val what = if (c.estimated) "the point the cameras circle" else "the subject"
        return when {
            c.fraction >= CoverageDome.COMPLETE_FRACTION -> GateCheck("Coverage", Severity.OK, "$pct% of the dome around $what.")
            c.fraction >= 0.5f -> GateCheck("Coverage", Severity.WARN, "$pct% of the dome around $what. Unseen sides will be blurry or missing.")
            subjectSet && c.fraction < 0.4f -> GateCheck("Coverage", Severity.FAIL, "Only $pct% of the dome around $what. Most sides were never photographed.")
            else -> GateCheck("Coverage", Severity.WARN, "$pct% of the dome around $what. Unseen sides will be blurry or missing.")
        }
    }

    /** Places where consecutive photos jump so far that they barely overlap: alignment breaks there. */
    fun gaps(frames: List<GateFrame>): Int {
        if (frames.size < 3) return 0
        val steps = frames.zipWithNext { a, b -> a.pose.t.distanceTo(b.pose.t) }
        val median = steps.sorted()[steps.size / 2]
        return frames.zipWithNext().count { (a, b) ->
            val d = a.pose.t.distanceTo(b.pose.t)
            val angle = a.pose.forward.angleTo(b.pose.forward)
            (median > 0f && d > median * GAP_STEP_FACTOR && d > 0.05f) || angle > GAP_ANGLE_DEG
        }
    }

    private fun gapCheck(kept: List<GateFrame>): GateCheck {
        val n = gaps(kept)
        return if (n == 0) {
            GateCheck("Overlap", Severity.OK, "Neighbouring photos overlap all the way along.")
        } else {
            GateCheck("Overlap", Severity.WARN, "$n ${plural(n, "place")} where neighbouring photos jump too far to overlap well. Alignment may split there.")
        }
    }

    /**
     * The point closest to every camera's line of sight, in the least-squares sense. Null when the
     * views are too close to parallel for that to mean anything (a forward-facing scan), or the
     * point would sit behind most cameras.
     */
    fun convergencePoint(poses: List<Pose3>): Vec3? {
        if (poses.size < 3) return null
        val dirs = poses.map { it.forward.normalized() }
        val sum = dirs.fold(Vec3.ZERO) { a, d -> a + d }
        // Views that cancel out (a full orbit) are as spread as it gets.
        val spread = if (sum.length() < 1e-3f * dirs.size) 180f else dirs.maxOf { it.angleTo(sum) }
        if (spread < 30f) return null
        // Sum of (I - d d^T) and of (I - d d^T) c.
        val a = DoubleArray(9)
        val b = DoubleArray(3)
        for ((p, d) in poses.zip(dirs)) {
            val dv = doubleArrayOf(d.x.toDouble(), d.y.toDouble(), d.z.toDouble())
            val c = doubleArrayOf(p.t.x.toDouble(), p.t.y.toDouble(), p.t.z.toDouble())
            for (r in 0..2) for (col in 0..2) {
                val m = (if (r == col) 1.0 else 0.0) - dv[r] * dv[col]
                a[r * 3 + col] += m
                b[r] += m * c[col]
            }
        }
        val x = solve3(a, b) ?: return null
        val point = Vec3(x[0].toFloat(), x[1].toFloat(), x[2].toFloat())
        val inFront = poses.zip(dirs).count { (p, d) -> (point - p.t).dot(d) > 0f }
        return point.takeIf { inFront * 2 > poses.size }
    }

    private fun solve3(a: DoubleArray, b: DoubleArray): DoubleArray? {
        fun det(m: DoubleArray) =
            m[0] * (m[4] * m[8] - m[5] * m[7]) - m[1] * (m[3] * m[8] - m[5] * m[6]) + m[2] * (m[3] * m[7] - m[4] * m[6])
        val d = det(a)
        val scale = (a[0] + a[4] + a[8]) / 3.0
        if (scale <= 0.0 || abs(d) < 1e-4 * scale * scale * scale) return null
        return DoubleArray(3) { i ->
            val m = a.copyOf()
            for (r in 0..2) m[r * 3 + i] = b[r]
            det(m) / d
        }
    }

    private fun Vec3.angleTo(o: Vec3): Float =
        acos(normalized().dot(o.normalized()).coerceIn(-1f, 1f)).toDegrees()

    private fun plural(n: Int, word: String) = if (n == 1) word else word + "s"
}
