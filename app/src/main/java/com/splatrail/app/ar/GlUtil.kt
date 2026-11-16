package com.splatrail.app.ar

import android.opengl.GLES20
import android.util.Log
import com.splatrail.app.math.Vec3
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer

internal object GlUtil {
    private const val TAG = "SplatrailGL"

    fun program(vertexSrc: String, fragmentSrc: String): Int {
        val vs = shader(GLES20.GL_VERTEX_SHADER, vertexSrc)
        val fs = shader(GLES20.GL_FRAGMENT_SHADER, fragmentSrc)
        val p = GLES20.glCreateProgram()
        GLES20.glAttachShader(p, vs)
        GLES20.glAttachShader(p, fs)
        GLES20.glLinkProgram(p)
        val status = IntArray(1)
        GLES20.glGetProgramiv(p, GLES20.GL_LINK_STATUS, status, 0)
        if (status[0] == 0) Log.e(TAG, "Link failed: " + GLES20.glGetProgramInfoLog(p))
        return p
    }

    private fun shader(type: Int, src: String): Int {
        val s = GLES20.glCreateShader(type)
        GLES20.glShaderSource(s, src)
        GLES20.glCompileShader(s)
        val status = IntArray(1)
        GLES20.glGetShaderiv(s, GLES20.GL_COMPILE_STATUS, status, 0)
        if (status[0] == 0) Log.e(TAG, "Compile failed: " + GLES20.glGetShaderInfoLog(s))
        return s
    }

    fun floatBuffer(capacityFloats: Int): FloatBuffer =
        ByteBuffer.allocateDirect(capacityFloats * 4).order(ByteOrder.nativeOrder()).asFloatBuffer()
}

/** Growable interleaved vertex list: x, y, z, r, g, b, a. */
internal class VertexBatch(initialVertices: Int = 1024) {
    var data = FloatArray(initialVertices * STRIDE); private set
    var count = 0; private set
    private var buffer: FloatBuffer = GlUtil.floatBuffer(data.size)

    fun clear() { count = 0 }

    fun add(x: Float, y: Float, z: Float, r: Float, g: Float, b: Float, a: Float) {
        val i = count * STRIDE
        if (i + STRIDE > data.size) data = data.copyOf(data.size * 2)
        data[i] = x; data[i + 1] = y; data[i + 2] = z
        data[i + 3] = r; data[i + 4] = g; data[i + 5] = b; data[i + 6] = a
        count++
    }

    fun add(p: Vec3, c: Rgba) = add(p.x, p.y, p.z, c.r, c.g, c.b, c.a)

    fun line(a: Vec3, b: Vec3, c: Rgba) { add(a, c); add(b, c) }
    fun tri(a: Vec3, b: Vec3, c: Vec3, col: Rgba) { add(a, col); add(b, col); add(c, col) }
    fun quad(a: Vec3, b: Vec3, c: Vec3, d: Vec3, col: Rgba) { tri(a, b, c, col); tri(a, c, d, col) }

    fun buffer(): FloatBuffer {
        if (buffer.capacity() < count * STRIDE) buffer = GlUtil.floatBuffer(data.size)
        buffer.clear()
        buffer.put(data, 0, count * STRIDE)
        buffer.position(0)
        return buffer
    }

    companion object {
        const val STRIDE = 7
    }
}

internal data class Rgba(val r: Float, val g: Float, val b: Float, val a: Float) {
    fun alpha(a: Float) = copy(a = a)

    companion object {
        fun hex(rgb: Int, a: Float = 1f) =
            Rgba(((rgb shr 16) and 0xFF) / 255f, ((rgb shr 8) and 0xFF) / 255f, (rgb and 0xFF) / 255f, a)
    }
}
