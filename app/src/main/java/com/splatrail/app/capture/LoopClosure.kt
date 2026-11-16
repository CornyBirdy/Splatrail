package com.splatrail.app.capture

import com.splatrail.app.math.Pose3
import com.splatrail.app.math.Quat
import com.splatrail.app.math.Vec3
import com.splatrail.app.math.toDegrees

/**
 * Manual loop closure. When the user lines the live view up with the first keyframe, the camera
 * is physically back at the start, so any difference between ARCore's current pose and the
 * stored start pose is accumulated drift. That error is spread along the trail in proportion
 * to distance travelled: frame 0 is untouched, the newest frame gets the full correction.
 */
object LoopClosure {
    data class Result(val error: Pose3, val gapMeters: Float, val gapDegrees: Float)

    /** World-space transform E with E * now == start. */
    fun measure(start: Pose3, now: Pose3): Result {
        val e = start * now.inverse()
        return Result(e, start.t.distanceTo(now.t), start.q.angleTo(now.q).toDegrees())
    }

    fun partial(error: Pose3, weight: Float, pose: Pose3): Pose3 {
        val w = weight.coerceIn(0f, 1f)
        val full = error.transformPoint(pose.t)
        val q = Quat.slerp(Quat.IDENTITY, error.q, w)
        return Pose3(Vec3.lerp(pose.t, full, w), (q * pose.q).normalized())
    }

    /** Weight per pose: fraction of the total path length covered when it was taken. */
    fun weights(poses: List<Pose3>): FloatArray {
        val w = FloatArray(poses.size)
        var acc = 0f
        for (i in 1 until poses.size) {
            acc += poses[i].t.distanceTo(poses[i - 1].t)
            w[i] = acc
        }
        if (acc > 1e-6f) for (i in w.indices) w[i] /= acc
        else for (i in w.indices) w[i] = if (poses.size > 1) i / (poses.size - 1f) else 1f
        return w
    }

    fun distribute(poses: List<Pose3>, error: Pose3): List<Pose3> {
        val w = weights(poses)
        return poses.mapIndexed { i, p -> partial(error, w[i], p) }
    }
}
