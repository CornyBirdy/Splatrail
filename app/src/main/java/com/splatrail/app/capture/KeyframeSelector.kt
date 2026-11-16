package com.splatrail.app.capture

import com.splatrail.app.math.Pose3
import com.splatrail.app.math.toDegrees

enum class FrameQuality(val code: Int) {
    GOOD(0), MARGINAL(1), REJECTED(2);

    companion object {
        fun fromCode(code: Int) = entries.firstOrNull { it.code == code } ?: GOOD
    }
}

data class SelectorConfig(
    val moveThresholdM: Float = 0.10f,
    val rotateThresholdDeg: Float = 8f,
    /** 0 = accept almost anything, 1 = very picky about blur. */
    val blurStrictness: Float = 0.5f,
)

/** Why a keyframe is being requested: how far the camera has come since the last one. */
data class Trigger(val distanceM: Float, val angleDeg: Float, val first: Boolean)

/**
 * Decides when the camera has moved enough to deserve a new keyframe, and grades the result.
 * Blur is judged relative to recent frames of the same scene, because absolute Laplacian
 * variance swings by orders of magnitude between a brick wall and a white table.
 */
class KeyframeSelector(var config: SelectorConfig = SelectorConfig()) {
    private var last: Pose3? = null
    private val recentSharpness = ArrayDeque<Float>()

    fun reset() {
        last = null
        recentSharpness.clear()
    }

    val hasReference get() = last != null

    fun trigger(pose: Pose3): Trigger? {
        val ref = last ?: return Trigger(0f, 0f, first = true)
        val dist = pose.t.distanceTo(ref.t)
        val angle = pose.q.angleTo(ref.q).toDegrees()
        return if (dist >= config.moveThresholdM || angle >= config.rotateThresholdDeg) {
            Trigger(dist, angle, first = false)
        } else null
    }

    fun medianSharpness(): Float {
        if (recentSharpness.isEmpty()) return 0f
        val sorted = recentSharpness.sorted()
        return sorted[sorted.size / 2]
    }

    /** Grades a candidate and feeds its sharpness into the rolling reference. */
    fun classify(sharpness: Float, trigger: Trigger, movingTooFast: Boolean): FrameQuality {
        val median = medianSharpness()
        recentSharpness.addLast(sharpness)
        if (recentSharpness.size > WINDOW) recentSharpness.removeFirst()

        val s = config.blurStrictness.coerceIn(0f, 1f)
        val absoluteFloor = 4f + 26f * s
        val rejectRatio = 0.25f + 0.35f * s
        val marginalRatio = rejectRatio + 0.2f
        val enoughHistory = recentSharpness.size > MIN_HISTORY

        if (sharpness < absoluteFloor) return FrameQuality.REJECTED
        if (enoughHistory && sharpness < median * rejectRatio) return FrameQuality.REJECTED

        val gap = !trigger.first && (
            trigger.distanceM > config.moveThresholdM * GAP_FACTOR ||
                trigger.angleDeg > config.rotateThresholdDeg * GAP_FACTOR
            )
        val soft = enoughHistory && sharpness < median * marginalRatio
        return if (gap || soft || movingTooFast) FrameQuality.MARGINAL else FrameQuality.GOOD
    }

    fun accept(pose: Pose3) {
        last = pose
    }

    companion object {
        private const val WINDOW = 30
        private const val MIN_HISTORY = 5
        /** Beyond this multiple of the threshold, neighbouring frames overlap too little. */
        const val GAP_FACTOR = 2.5f
    }
}

/** Smoothed linear and angular speed of the camera. */
class MotionMonitor {
    private var last: Pose3? = null
    private var lastNs = 0L
    var linearSpeed = 0f; private set     // m/s
    var angularSpeed = 0f; private set    // deg/s

    fun reset() {
        last = null
        linearSpeed = 0f
        angularSpeed = 0f
    }

    fun update(pose: Pose3, timestampNs: Long) {
        val prev = last
        if (prev != null && timestampNs > lastNs) {
            val dt = (timestampNs - lastNs) / 1e9f
            if (dt in 0.001f..0.5f) {
                val lin = pose.t.distanceTo(prev.t) / dt
                val ang = pose.q.angleTo(prev.q).toDegrees() / dt
                linearSpeed += (lin - linearSpeed) * SMOOTH
                angularSpeed += (ang - angularSpeed) * SMOOTH
            }
        }
        last = pose
        lastNs = timestampNs
    }

    val tooFast get() = linearSpeed > MAX_LINEAR || angularSpeed > MAX_ANGULAR

    companion object {
        private const val SMOOTH = 0.3f
        const val MAX_LINEAR = 0.6f
        const val MAX_ANGULAR = 50f
    }
}
