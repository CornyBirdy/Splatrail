package com.splatrail.app.capture

import java.nio.ByteBuffer

/** Cheap per-frame measurements taken from the luma plane. */
data class ImageStats(
    /** Variance of the Laplacian: high = crisp edges, low = motion blur or defocus. */
    val sharpness: Float,
    /** Mean luma, 0..255. */
    val meanLuma: Float,
    /** Fraction of pixels blown out to white. */
    val clippedFraction: Float,
) {
    val tooDark get() = meanLuma < 38f
    val harshHighlights get() = clippedFraction > 0.06f

    companion object {
        /**
         * @param luma 8-bit luma plane (the Y plane of a YUV_420_888 image).
         * Samples roughly [targetWidth] columns so cost is independent of capture resolution.
         */
        fun measure(
            luma: ByteBuffer, width: Int, height: Int, rowStride: Int,
            pixelStride: Int = 1, targetWidth: Int = 360,
        ): ImageStats {
            val step = maxOf(1, width / targetWidth)
            val gw = width / step
            val gh = height / step
            if (gw < 3 || gh < 3) return ImageStats(0f, 0f, 0f)
            val grid = IntArray(gw * gh)
            var sum = 0L
            var clipped = 0
            for (gy in 0 until gh) {
                val rowBase = gy * step * rowStride
                for (gx in 0 until gw) {
                    val v = luma.get(rowBase + gx * step * pixelStride).toInt() and 0xFF
                    grid[gy * gw + gx] = v
                    sum += v
                    if (v >= 250) clipped++
                }
            }
            var lapSum = 0.0
            var lapSq = 0.0
            var n = 0
            for (y in 1 until gh - 1) {
                var i = y * gw + 1
                for (x in 1 until gw - 1) {
                    val lap = grid[i - 1] + grid[i + 1] + grid[i - gw] + grid[i + gw] - 4 * grid[i]
                    lapSum += lap
                    lapSq += lap.toDouble() * lap
                    n++
                    i++
                }
            }
            val mean = lapSum / n
            val variance = lapSq / n - mean * mean
            val total = gw * gh
            return ImageStats(variance.toFloat(), sum.toFloat() / total, clipped.toFloat() / total)
        }
    }
}
