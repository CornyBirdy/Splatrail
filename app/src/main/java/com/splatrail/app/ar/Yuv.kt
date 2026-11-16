package com.splatrail.app.ar

import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.media.Image
import java.io.File

internal object Yuv {
    /** Packs a YUV_420_888 image into NV21 (Y plane, then interleaved V/U). */
    fun toNv21(image: Image): ByteArray {
        val w = image.width
        val h = image.height
        val out = ByteArray(w * h * 3 / 2)
        val yPlane = image.planes[0]
        val yBuf = yPlane.buffer.duplicate()
        if (yPlane.rowStride == w) {
            yBuf.position(0)
            yBuf.get(out, 0, minOf(w * h, yBuf.remaining()))
        } else {
            for (row in 0 until h) {
                yBuf.position(row * yPlane.rowStride)
                yBuf.get(out, row * w, minOf(w, yBuf.remaining()))
            }
        }
        val uPlane = image.planes[1]
        val vPlane = image.planes[2]
        val uBuf = uPlane.buffer.duplicate()
        val vBuf = vPlane.buffer.duplicate()
        val cw = w / 2
        val ch = h / 2
        var o = w * h
        if (vPlane.pixelStride == 2 && uPlane.pixelStride == 2) {
            // Semi-planar: the V plane already reads V,U,V,U... apart from the final U byte.
            for (row in 0 until ch) {
                vBuf.position(row * vPlane.rowStride)
                val n = minOf(cw * 2, vBuf.remaining())
                vBuf.get(out, o, n)
                if (n < cw * 2) {
                    out[o + cw * 2 - 1] = uBuf.get(row * uPlane.rowStride + (cw - 1) * 2)
                }
                o += cw * 2
            }
        } else {
            for (row in 0 until ch) {
                for (col in 0 until cw) {
                    out[o++] = vBuf.get(row * vPlane.rowStride + col * vPlane.pixelStride)
                    out[o++] = uBuf.get(row * uPlane.rowStride + col * uPlane.pixelStride)
                }
            }
        }
        return out
    }

    fun saveJpeg(nv21: ByteArray, width: Int, height: Int, file: File, quality: Int = 95) {
        file.outputStream().buffered().use { out ->
            YuvImage(nv21, ImageFormat.NV21, width, height, null)
                .compressToJpeg(Rect(0, 0, width, height), quality, out)
        }
    }

    /** Reads single RGB pixels straight out of a YUV_420_888 image. */
    class ColorSampler(image: Image) {
        val width = image.width
        val height = image.height
        private val y = image.planes[0].buffer
        private val u = image.planes[1].buffer
        private val v = image.planes[2].buffer
        private val yRow = image.planes[0].rowStride
        private val uvRow = image.planes[1].rowStride
        private val uvPix = image.planes[1].pixelStride

        /** @return 0xRRGGBB, or -1 when outside the image. */
        fun rgb(px: Int, py: Int): Int {
            if (px < 0 || py < 0 || px >= width || py >= height) return -1
            val yy = (y.get(py * yRow + px).toInt() and 0xFF).toFloat()
            val ci = (py / 2) * uvRow + (px / 2) * uvPix
            if (ci >= u.limit() || ci >= v.limit()) return -1
            val uu = (u.get(ci).toInt() and 0xFF) - 128f
            val vv = (v.get(ci).toInt() and 0xFF) - 128f
            val r = (yy + 1.402f * vv).toInt().coerceIn(0, 255)
            val g = (yy - 0.344f * uu - 0.714f * vv).toInt().coerceIn(0, 255)
            val b = (yy + 1.772f * uu).toInt().coerceIn(0, 255)
            return (r shl 16) or (g shl 8) or b
        }
    }
}
