package com.splatrail.app.math

import kotlin.math.abs
import kotlin.math.acos
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt

/** Minimal immutable 3D maths. Pure Kotlin so the capture logic can be unit-tested off-device. */
data class Vec3(val x: Float, val y: Float, val z: Float) {
    operator fun plus(o: Vec3) = Vec3(x + o.x, y + o.y, z + o.z)
    operator fun minus(o: Vec3) = Vec3(x - o.x, y - o.y, z - o.z)
    operator fun times(s: Float) = Vec3(x * s, y * s, z * s)
    operator fun unaryMinus() = Vec3(-x, -y, -z)
    fun dot(o: Vec3) = x * o.x + y * o.y + z * o.z
    fun cross(o: Vec3) = Vec3(y * o.z - z * o.y, z * o.x - x * o.z, x * o.y - y * o.x)
    fun length() = sqrt(dot(this))
    fun distanceTo(o: Vec3) = (this - o).length()
    fun normalized(): Vec3 {
        val l = length()
        return if (l < 1e-9f) ZERO else this * (1f / l)
    }

    companion object {
        val ZERO = Vec3(0f, 0f, 0f)
        val UP = Vec3(0f, 1f, 0f)
        fun lerp(a: Vec3, b: Vec3, t: Float) = a + (b - a) * t
    }
}

/** Unit quaternion, Hamilton convention, stored x, y, z, w (same order as ARCore). */
data class Quat(val x: Float, val y: Float, val z: Float, val w: Float) {
    operator fun times(o: Quat) = Quat(
        w * o.x + x * o.w + y * o.z - z * o.y,
        w * o.y - x * o.z + y * o.w + z * o.x,
        w * o.z + x * o.y - y * o.x + z * o.w,
        w * o.w - x * o.x - y * o.y - z * o.z,
    )

    fun conjugate() = Quat(-x, -y, -z, w)

    fun normalized(): Quat {
        val l = sqrt(x * x + y * y + z * z + w * w)
        return if (l < 1e-9f) IDENTITY else Quat(x / l, y / l, z / l, w / l)
    }

    fun rotate(v: Vec3): Vec3 {
        // v' = v + 2w(q x v) + 2 q x (q x v)
        val q = Vec3(x, y, z)
        val t = q.cross(v) * 2f
        return v + t * w + q.cross(t)
    }

    /** Smallest rotation angle (radians) between the two orientations. */
    fun angleTo(o: Quat): Float {
        val d = abs(x * o.x + y * o.y + z * o.z + w * o.w)
        return 2f * acos(min(1f, d))
    }

    /** Row-major 3x3 rotation matrix. */
    fun toMatrix3(): FloatArray {
        val xx = x * x; val yy = y * y; val zz = z * z
        val xy = x * y; val xz = x * z; val yz = y * z
        val wx = w * x; val wy = w * y; val wz = w * z
        return floatArrayOf(
            1 - 2 * (yy + zz), 2 * (xy - wz), 2 * (xz + wy),
            2 * (xy + wz), 1 - 2 * (xx + zz), 2 * (yz - wx),
            2 * (xz - wy), 2 * (yz + wx), 1 - 2 * (xx + yy),
        )
    }

    companion object {
        val IDENTITY = Quat(0f, 0f, 0f, 1f)

        fun slerp(a: Quat, b: Quat, t: Float): Quat {
            var bx = b.x; var by = b.y; var bz = b.z; var bw = b.w
            var d = a.x * bx + a.y * by + a.z * bz + a.w * bw
            if (d < 0f) { bx = -bx; by = -by; bz = -bz; bw = -bw; d = -d }
            if (d > 0.9995f) {
                return Quat(
                    a.x + (bx - a.x) * t, a.y + (by - a.y) * t,
                    a.z + (bz - a.z) * t, a.w + (bw - a.w) * t,
                ).normalized()
            }
            val theta = acos(d)
            val s = sin(theta)
            val wa = sin((1 - t) * theta) / s
            val wb = sin(t * theta) / s
            return Quat(a.x * wa + bx * wb, a.y * wa + by * wb, a.z * wa + bz * wb, a.w * wa + bw * wb)
        }
    }
}

/**
 * Rigid transform. For cameras this is camera-to-world in ARCore/OpenGL convention:
 * +X right, +Y up, -Z forward, with right/up relative to the image as read from the sensor.
 */
data class Pose3(val t: Vec3, val q: Quat) {
    operator fun times(o: Pose3) = Pose3(q.rotate(o.t) + t, (q * o.q).normalized())
    fun inverse(): Pose3 {
        val qi = q.conjugate()
        return Pose3(-qi.rotate(t), qi)
    }

    fun transformPoint(p: Vec3) = q.rotate(p) + t
    val forward: Vec3 get() = q.rotate(Vec3(0f, 0f, -1f))
    val right: Vec3 get() = q.rotate(Vec3(1f, 0f, 0f))
    val up: Vec3 get() = q.rotate(Vec3(0f, 1f, 0f))

    companion object {
        val IDENTITY = Pose3(Vec3.ZERO, Quat.IDENTITY)
    }
}

fun Float.toDegrees() = this * 57.29578f
fun Float.toRadians() = this / 57.29578f
