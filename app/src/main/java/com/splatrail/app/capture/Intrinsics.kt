package com.splatrail.app.capture

/** Pinhole intrinsics in pixels for an image of [width] x [height]. */
data class Intrinsics(
    val fx: Float, val fy: Float,
    val cx: Float, val cy: Float,
    val width: Int, val height: Int,
) {
    /**
     * Re-derives intrinsics for another output stream of the same camera.
     *
     * Camera2 streams are centre crops of the sensor's active array, scaled to the stream size:
     * a stream wider than the sensor keeps the full width and loses rows, a narrower one keeps
     * the full height. Knowing only the sensor aspect ratio is enough to relate two streams.
     */
    fun forStream(newWidth: Int, newHeight: Int, sensorAspect: Float): Intrinsics {
        if (newWidth == width && newHeight == height) return this
        val ratio = sensorScale(newWidth, newHeight, sensorAspect) / sensorScale(width, height, sensorAspect)
        return Intrinsics(
            fx = fx * ratio,
            fy = fy * ratio,
            cx = (cx - width / 2f) * ratio + newWidth / 2f,
            cy = (cy - height / 2f) * ratio + newHeight / 2f,
            width = newWidth,
            height = newHeight,
        )
    }

    companion object {
        /** Stream pixels per unit of sensor width, with the sensor normalised to aspect x 1. */
        private fun sensorScale(w: Int, h: Int, sensorAspect: Float): Float =
            if (w.toFloat() / h >= sensorAspect) w / sensorAspect else h.toFloat()
    }
}
