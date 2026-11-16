package com.splatrail.app.capture

import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.File

/**
 * Sparse coloured world-space points, de-duplicated on a voxel grid so standing still doesn't
 * pile up millions of samples. Doubles as the seed cloud for points3D.txt.
 */
class PointCloudStore(private val voxelSize: Float = 0.02f, private val maxPoints: Int = 120_000) {
    private val seen = HashSet<Long>()
    var xyz = FloatArray(3 * 4096); private set
    var rgb = ByteArray(3 * 4096); private set
    var size = 0; private set

    val isFull get() = size >= maxPoints

    @Synchronized
    fun add(x: Float, y: Float, z: Float, r: Int, g: Int, b: Int): Boolean {
        if (size >= maxPoints) return false
        if (!seen.add(key(x, y, z))) return false
        if (size * 3 >= xyz.size) {
            xyz = xyz.copyOf(xyz.size * 2)
            rgb = rgb.copyOf(rgb.size * 2)
        }
        val i = size * 3
        xyz[i] = x; xyz[i + 1] = y; xyz[i + 2] = z
        rgb[i] = r.toByte(); rgb[i + 1] = g.toByte(); rgb[i + 2] = b.toByte()
        size++
        return true
    }

    @Synchronized
    fun clear() {
        seen.clear()
        size = 0
    }

    private fun key(x: Float, y: Float, z: Float): Long {
        val ix = Math.floor((x / voxelSize).toDouble()).toLong() and 0x1FFFFF
        val iy = Math.floor((y / voxelSize).toDouble()).toLong() and 0x1FFFFF
        val iz = Math.floor((z / voxelSize).toDouble()).toLong() and 0x1FFFFF
        return (ix shl 42) or (iy shl 21) or iz
    }

    @Synchronized
    fun save(file: File) {
        DataOutputStream(file.outputStream().buffered()).use { out ->
            out.writeInt(MAGIC)
            out.writeInt(size)
            for (i in 0 until size * 3) out.writeFloat(xyz[i])
            out.write(rgb, 0, size * 3)
        }
    }

    companion object {
        private const val MAGIC = 0x53504C54 // "SPLT"
        const val FILE_NAME = "points.bin"

        fun load(file: File): PointCloudStore {
            val store = PointCloudStore()
            if (!file.exists()) return store
            runCatching {
                DataInputStream(file.inputStream().buffered()).use { inp ->
                    if (inp.readInt() != MAGIC) return store
                    val n = inp.readInt()
                    val xyz = FloatArray(n * 3) { inp.readFloat() }
                    val rgb = ByteArray(n * 3)
                    inp.readFully(rgb)
                    store.xyz = xyz
                    store.rgb = rgb
                    store.size = n
                }
            }
            return store
        }
    }
}
