package com.splatrail.app.capture

import com.splatrail.app.math.Vec3
import com.splatrail.app.math.toDegrees
import com.splatrail.app.math.toRadians
import kotlin.math.acos
import kotlin.math.asin
import kotlin.math.atan
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.sin

/**
 * A hemisphere of viewing-direction cells around the subject. A cell fills in when a usable
 * keyframe was shot from that direction while looking at the subject.
 *
 * Azimuth is measured around world +Y (ARCore is gravity-aligned), elevation up from the horizon.
 */
class CoverageDome {
    data class Cell(
        val index: Int,
        val band: Int,
        val azStart: Float, val azEnd: Float,   // degrees, [0, 360)
        val elStart: Float, val elEnd: Float,   // degrees, [0, 90]
    ) {
        val azMid get() = (azStart + azEnd) / 2f
        val elMid get() = (elStart + elEnd) / 2f
        val direction: Vec3 get() = directionOf(azMid, elMid)
    }

    enum class Move { HIGHER, LOWER, LEFT, RIGHT }
    data class Hint(val move: Move, val targetCell: Int)

    val cells: List<Cell>
    private val counts: IntArray
    /** Bumped whenever a count changes, so renderers know when to rebuild colours. */
    var revision = 0
        private set

    init {
        val list = ArrayList<Cell>()
        for (b in BAND_SEGMENTS.indices) {
            val n = BAND_SEGMENTS[b]
            val step = 360f / n
            for (i in 0 until n) {
                list += Cell(list.size, b, i * step, (i + 1) * step, BAND_EDGES[b], BAND_EDGES[b + 1])
            }
        }
        cells = list
        counts = IntArray(list.size)
    }

    fun count(cell: Int) = counts[cell]
    val coveredCells get() = counts.count { it > 0 }
    val coverage: Float get() = coveredCells.toFloat() / cells.size
    val isComplete get() = coverage >= COMPLETE_FRACTION

    fun reset() {
        counts.fill(0)
        revision++
    }

    fun cellIndexFor(directionFromCenter: Vec3): Int? {
        val d = directionFromCenter.normalized()
        if (d == Vec3.ZERO) return null
        val el = asin(d.y.coerceIn(-1f, 1f)).toDegrees()
        if (el < BELOW_HORIZON_TOLERANCE) return null
        val elClamped = el.coerceIn(0f, 89.999f)
        val band = (0 until BAND_SEGMENTS.size).first { elClamped < BAND_EDGES[it + 1] }
        var az = atan2(d.x, d.z).toDegrees()
        if (az < 0f) az += 360f
        val n = BAND_SEGMENTS[band]
        val i = (az / (360f / n)).toInt().coerceIn(0, n - 1)
        return bandOffset(band) + i
    }

    /**
     * Registers a keyframe. Only counts if the camera actually has the subject in view.
     * @return the cell that was credited, or null.
     */
    fun mark(center: Vec3, radius: Float, cameraPos: Vec3, cameraForward: Vec3): Int? {
        val toCenter = center - cameraPos
        val dist = toCenter.length()
        if (dist < 1e-3f) return null
        val offAxis = acos((toCenter * (1f / dist)).dot(cameraForward.normalized()).coerceIn(-1f, 1f)).toDegrees()
        // Half field of view we trust, widened by how big the subject looks from here.
        val allowed = VIEW_CONE_DEG + atan(radius / max(dist, 1e-3f)).toDegrees()
        if (offAxis > allowed) return null
        val cell = cellIndexFor(cameraPos - center) ?: return null
        counts[cell]++
        revision++
        return cell
    }

    /** Where to go next: the empty cell closest to where the camera is right now. Null once every cell is filled. */
    fun hint(center: Vec3, cameraPos: Vec3, cameraRight: Vec3): Hint? {
        val dir = (cameraPos - center).normalized()
        if (dir == Vec3.ZERO) return null
        var best: Cell? = null
        var bestDot = -2f
        for (c in cells) {
            if (counts[c.index] > 0) continue
            val dot = c.direction.dot(dir)
            if (dot > bestDot) { bestDot = dot; best = c }
        }
        val target = best ?: return null
        val camEl = asin(dir.y.coerceIn(-1f, 1f)).toDegrees()
        val dEl = target.elMid - camEl
        val bandHeight = target.elEnd - target.elStart
        val move = when {
            dEl > bandHeight * 0.6f -> Move.HIGHER
            dEl < -bandHeight * 0.6f -> Move.LOWER
            // Walking toward the camera's right moves the camera's direction-from-centre that way too.
            (target.direction - dir).dot(cameraRight) > 0f -> Move.RIGHT
            else -> Move.LEFT
        }
        return Hint(move, target.index)
    }

    private fun bandOffset(band: Int): Int {
        var o = 0
        for (b in 0 until band) o += BAND_SEGMENTS[b]
        return o
    }

    companion object {
        val BAND_EDGES = floatArrayOf(0f, 22.5f, 45f, 67.5f, 90f)
        val BAND_SEGMENTS = intArrayOf(24, 20, 12, 6)
        const val COMPLETE_FRACTION = 0.8f
        private const val BELOW_HORIZON_TOLERANCE = -15f
        private const val VIEW_CONE_DEG = 30f

        fun directionOf(azDeg: Float, elDeg: Float): Vec3 {
            val az = azDeg.toRadians()
            val el = elDeg.toRadians()
            return Vec3(sin(az) * cos(el), sin(el), cos(az) * cos(el))
        }
    }
}
