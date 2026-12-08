package com.splatrail.app.export

import com.splatrail.app.capture.Intrinsics
import com.splatrail.app.capture.PointCloudStore
import com.splatrail.app.math.Pose3
import com.splatrail.app.math.Quat
import com.splatrail.app.math.Vec3
import java.io.OutputStream
import java.util.Locale

/** One exported image: file name inside images/, intrinsics, and camera-to-world pose (ARCore/OpenGL axes). */
data class ExportFrame(
    val fileName: String,
    val intrinsics: Intrinsics,
    val pose: Pose3,
    val exposureNs: Long? = null,
    val iso: Int? = null,
)

private fun f(v: Double) = String.format(Locale.US, "%.9g", v)
private fun f(v: Float) = f(v.toDouble())

/**
 * COLMAP text model.
 *
 * ARCore camera axes are +X right, +Y up, -Z forward; COLMAP's are +X right, +Y down, +Z forward
 * and it stores world-to-camera. So: flip Y and Z of the camera frame, then invert.
 *
 * The world is turned too. COLMAP has no official up axis, but reconstructions come out with
 * +Y pointing down and the tools that read them assume so: LichtFeld Studio converts a
 * transforms.json world into its COLMAP basis with diag(1, -1, -1), and the 3DGS/SIBR viewers
 * treat -Y as up. Writing ARCore's +Y-up world as-is would load upside down there, and would
 * differ from what the same scan gives through transforms.json. So the COLMAP world is the
 * ARCore world turned 180 degrees about X: (x, y, z) -> (x, -y, -z), for poses and points alike.
 */
object ColmapWriter {
    /** 180 degrees about X: maps OpenCV camera axes onto OpenGL camera axes, and ARCore's world onto COLMAP's. */
    private val FLIP_YZ = Quat(1f, 0f, 0f, 0f)

    data class ColmapPose(val qw: Float, val qx: Float, val qy: Float, val qz: Float, val tx: Float, val ty: Float, val tz: Float)

    /** An ARCore world point in the COLMAP world basis. */
    fun toColmapWorld(p: Vec3) = Vec3(p.x, -p.y, -p.z)

    fun worldToCamera(pose: Pose3, scale: Float = 1f): ColmapPose {
        val c2w = FLIP_YZ * pose.q * FLIP_YZ
        val w2c = c2w.normalized().conjugate().let { if (it.w < 0f) Quat(-it.x, -it.y, -it.z, -it.w) else it }
        val t = -w2c.rotate(toColmapWorld(pose.t * scale))
        return ColmapPose(w2c.w, w2c.x, w2c.y, w2c.z, t.x, t.y, t.z)
    }

    /** Distinct intrinsics, in first-seen order. COLMAP camera ids are index + 1. */
    fun distinctCameras(frames: List<ExportFrame>): List<Intrinsics> = frames.map { it.intrinsics }.distinct()

    fun cameras(frames: List<ExportFrame>): String = buildString {
        val cams = distinctCameras(frames)
        append("# Camera list with one line of data per camera:\n")
        append("#   CAMERA_ID, MODEL, WIDTH, HEIGHT, PARAMS[]\n")
        append("# Number of cameras: ${cams.size}\n")
        cams.forEachIndexed { i, c ->
            append("${i + 1} PINHOLE ${c.width} ${c.height} ${f(c.fx)} ${f(c.fy)} ${f(c.cx)} ${f(c.cy)}\n")
        }
    }

    fun images(frames: List<ExportFrame>, scale: Float = 1f): String = buildString {
        val cams = distinctCameras(frames)
        append("# Image list with two lines of data per image:\n")
        append("#   IMAGE_ID, QW, QX, QY, QZ, TX, TY, TZ, CAMERA_ID, NAME\n")
        append("#   POINTS2D[] as (X, Y, POINT3D_ID)\n")
        append("# Number of images: ${frames.size}, mean observations per image: 0\n")
        frames.forEachIndexed { i, fr ->
            val p = worldToCamera(fr.pose, scale)
            val camId = cams.indexOf(fr.intrinsics) + 1
            append("${i + 1} ${f(p.qw)} ${f(p.qx)} ${f(p.qy)} ${f(p.qz)} ${f(p.tx)} ${f(p.ty)} ${f(p.tz)} $camId ${fr.fileName}\n")
            append("\n") // no 2D observations
        }
    }

    fun writePoints(out: OutputStream, points: PointCloudStore?, scale: Float = 1f) {
        val w = out.bufferedWriter()
        w.write("# 3D point list with one line of data per point:\n")
        w.write("#   POINT3D_ID, X, Y, Z, R, G, B, ERROR, TRACK[] as (IMAGE_ID, POINT2D_IDX)\n")
        val n = points?.size ?: 0
        w.write("# Number of points: $n, mean track length: 0\n")
        if (points != null) {
            for (i in 0 until n) {
                val j = i * 3
                // Same world turn as the poses: (x, y, z) -> (x, -y, -z).
                w.write("${i + 1} ${f(points.xyz[j] * scale)} ${f(-points.xyz[j + 1] * scale)} ${f(-points.xyz[j + 2] * scale)} ")
                w.write("${points.rgb[j].toInt() and 0xFF} ${points.rgb[j + 1].toInt() and 0xFF} ${points.rgb[j + 2].toInt() and 0xFF} 0\n")
            }
        }
        w.flush()
    }
}

/**
 * ASCII PLY of the seed cloud, referenced from transforms.json for Nerfstudio's splatfacto and
 * LichtFeld Studio. Stays in the ARCore world, like transforms.json itself.
 */
object PlyWriter {
    fun write(out: OutputStream, points: PointCloudStore, scale: Float = 1f) {
        val w = out.bufferedWriter()
        w.write("ply\nformat ascii 1.0\nelement vertex ${points.size}\n")
        w.write("property float x\nproperty float y\nproperty float z\n")
        w.write("property uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n")
        for (i in 0 until points.size) {
            val j = i * 3
            w.write("${f(points.xyz[j] * scale)} ${f(points.xyz[j + 1] * scale)} ${f(points.xyz[j + 2] * scale)} ")
            w.write("${points.rgb[j].toInt() and 0xFF} ${points.rgb[j + 1].toInt() and 0xFF} ${points.rgb[j + 2].toInt() and 0xFF}\n")
        }
        w.flush()
    }
}

/**
 * transforms.json in the Nerfstudio / Instant-NGP layout. Both use OpenGL camera axes and
 * camera-to-world matrices, which is exactly what ARCore reports, so poses pass straight through.
 */
object TransformsWriter {
    fun write(frames: List<ExportFrame>, scale: Float = 1f, plyPath: String? = null): String = buildString {
        append("{\n")
        append("  \"camera_model\": \"PINHOLE\",\n")
        append("  \"orientation_override\": \"none\",\n")
        val shared = frames.map { it.intrinsics }.distinct().singleOrNull()
        if (shared != null) {
            append("  \"fl_x\": ${f(shared.fx)},\n  \"fl_y\": ${f(shared.fy)},\n")
            append("  \"cx\": ${f(shared.cx)},\n  \"cy\": ${f(shared.cy)},\n")
            append("  \"w\": ${shared.width},\n  \"h\": ${shared.height},\n")
        }
        if (plyPath != null) append("  \"ply_file_path\": \"$plyPath\",\n")
        append("  \"frames\": [\n")
        frames.forEachIndexed { i, fr ->
            val r = fr.pose.q.toMatrix3()
            val t = fr.pose.t * scale
            append("    {\n")
            append("      \"file_path\": \"images/${fr.fileName}\",\n")
            if (shared == null) {
                val k = fr.intrinsics
                append("      \"fl_x\": ${f(k.fx)}, \"fl_y\": ${f(k.fy)}, \"cx\": ${f(k.cx)}, \"cy\": ${f(k.cy)}, \"w\": ${k.width}, \"h\": ${k.height},\n")
            }
            fr.exposureNs?.let { append("      \"exposure_time\": ${f(it / 1e9)},\n") }
            fr.iso?.let { append("      \"iso\": $it,\n") }
            append("      \"transform_matrix\": [\n")
            append("        [${f(r[0])}, ${f(r[1])}, ${f(r[2])}, ${f(t.x)}],\n")
            append("        [${f(r[3])}, ${f(r[4])}, ${f(r[5])}, ${f(t.y)}],\n")
            append("        [${f(r[6])}, ${f(r[7])}, ${f(r[8])}, ${f(t.z)}],\n")
            append("        [0, 0, 0, 1]\n")
            append("      ]\n")
            append(if (i == frames.lastIndex) "    }\n" else "    },\n")
        }
        append("  ]\n}\n")
    }
}
