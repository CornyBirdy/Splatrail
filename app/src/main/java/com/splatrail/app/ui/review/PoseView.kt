package com.splatrail.app.ui.review

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PointMode
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.unit.dp
import com.splatrail.app.capture.PointCloudStore
import com.splatrail.app.data.KeyframeEntity
import com.splatrail.app.data.SessionEntity
import com.splatrail.app.math.Vec3
import com.splatrail.app.ui.theme.Palette
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.sin

/**
 * A small software-rendered orbit view of the capture: camera frusta, the trail between them
 * and the seed point cloud. Drag to orbit, pinch to zoom, tap a camera to select it.
 */
@Composable
fun PoseView(
    keyframes: List<KeyframeEntity>,
    points: PointCloudStore?,
    session: SessionEntity?,
    selected: Set<Long>,
    onTap: (KeyframeEntity) -> Unit,
    modifier: Modifier = Modifier,
) {
    var yaw by remember { mutableFloatStateOf(0.6f) }
    var pitch by remember { mutableFloatStateOf(0.5f) }
    var zoom by remember { mutableFloatStateOf(1f) }
    val currentFrames by rememberUpdatedState(keyframes)
    val currentOnTap by rememberUpdatedState(onTap)

    // Frame the scene on the cameras (and the subject, if one was set).
    val bounds = remember(keyframes, session) {
        val pts = keyframes.map { Vec3(it.tx, it.ty, it.tz) }.toMutableList()
        val sx = session?.subjectX; val sy = session?.subjectY; val sz = session?.subjectZ
        if (sx != null && sy != null && sz != null) pts += Vec3(sx, sy, sz)
        if (pts.isEmpty()) return@remember Vec3.ZERO to 1f
        var c = Vec3.ZERO
        pts.forEach { c += it }
        c *= 1f / pts.size
        c to max(0.3f, pts.maxOf { it.distanceTo(c) })
    }
    val (target, extent) = bounds
    // Subsample the cloud once; a few thousand dots is plenty for context.
    val cloud = remember(points) {
        val p = points ?: return@remember FloatArray(0)
        val step = max(1, p.size / 5000)
        FloatArray((p.size / step) * 3) { i -> p.xyz[(i / 3) * step * 3 + i % 3] }
    }

    class Projector(val w: Float, val h: Float) {
        private val cy = cos(yaw); private val sy = sin(yaw)
        private val cp = cos(pitch); private val sp = sin(pitch)
        private val dist = extent * 3.2f / zoom
        private val focal = 0.9f * minOf(w, h)
        fun project(x: Float, y: Float, z: Float): Offset? {
            val dx = x - target.x; val dy = y - target.y; val dz = z - target.z
            val x1 = cy * dx + sy * dz
            val z1 = -sy * dx + cy * dz
            val y2 = cp * dy - sp * z1
            val z2 = sp * dy + cp * z1 + dist
            if (z2 < 0.05f) return null
            return Offset(w / 2 + focal * x1 / z2, h / 2 - focal * y2 / z2)
        }
        fun project(v: Vec3) = project(v.x, v.y, v.z)
    }

    Canvas(
        modifier
            .pointerInput(Unit) {
                detectTransformGestures { _, pan, gestureZoom, _ ->
                    yaw -= pan.x * 0.006f
                    pitch = (pitch + pan.y * 0.006f).coerceIn(-0.2f, 1.5f)
                    zoom = (zoom * gestureZoom).coerceIn(0.3f, 12f)
                }
            }
            .pointerInput(Unit) {
                detectTapGestures { tap ->
                    val pr = Projector(size.width.toFloat(), size.height.toFloat())
                    val hit = currentFrames
                        .mapNotNull { k -> pr.project(k.tx, k.ty, k.tz)?.let { k to (it - tap).getDistance() } }
                        .minByOrNull { it.second }
                    if (hit != null && hit.second < 28.dp.toPx()) currentOnTap(hit.first)
                }
            }
    ) {
        val pr = Projector(size.width, size.height)

        // Ground rings under the scene for a sense of scale and up.
        val floorY = (keyframes.minOfOrNull { it.ty } ?: 0f) - extent * 0.15f
        for (ringIdx in 1..3) {
            val r = extent * ringIdx / 2f
            var prev: Offset? = null
            for (i in 0..48) {
                val a = i * 6.2832f / 48
                val p = pr.project(target.x + cos(a) * r, floorY, target.z + sin(a) * r)
                if (p != null && prev != null) drawLine(Palette.Outline, prev, p, 1.dp.toPx())
                prev = p
            }
        }

        if (cloud.isNotEmpty()) {
            val dots = ArrayList<Offset>(cloud.size / 3)
            var i = 0
            while (i < cloud.size) {
                pr.project(cloud[i], cloud[i + 1], cloud[i + 2])?.let(dots::add)
                i += 3
            }
            drawPoints(dots, PointMode.Points, Palette.Accent.copy(alpha = 0.45f), strokeWidth = 2.dp.toPx(), cap = StrokeCap.Round)
        }

        val sx = session?.subjectX; val sy = session?.subjectY; val sz = session?.subjectZ
        if (sx != null && sy != null && sz != null) {
            pr.project(sx, sy, sz)?.let { drawCircle(Color.White, 4.dp.toPx(), it) }
        }

        var prev: Offset? = null
        for (k in keyframes) {
            val p = pr.project(k.tx, k.ty, k.tz)
            if (p != null && prev != null) drawLine(Color.White.copy(alpha = 0.25f), prev, p, 1.dp.toPx())
            prev = p
        }

        val depth = extent * 0.07f
        for (k in keyframes) {
            val pose = k.pose
            val isSelected = k.id in selected
            val color = when {
                isSelected -> Color.White
                k.quality == 0 -> Palette.Good
                else -> Palette.Marginal
            }
            val hw = depth * (k.width / 2f) / k.fx
            val hh = depth * (k.height / 2f) / k.fy
            val apex = pr.project(pose.t) ?: continue
            val corners = listOf(Vec3(-hw, -hh, -depth), Vec3(hw, -hh, -depth), Vec3(hw, hh, -depth), Vec3(-hw, hh, -depth))
                .map { pr.project(pose.transformPoint(it)) ?: apex }
            val stroke = (if (isSelected) 2.5f else 1.2f).dp.toPx()
            for (j in 0 until 4) {
                drawLine(color, corners[j], corners[(j + 1) % 4], stroke)
                drawLine(color.copy(alpha = 0.6f), apex, corners[j], stroke)
            }
            if (isSelected) drawCircle(Color.White, 4.dp.toPx(), apex)
        }
    }
}
