package com.splatrail.app.export

import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.core.content.FileProvider
import androidx.documentfile.provider.DocumentFile
import com.splatrail.app.BuildConfig
import com.splatrail.app.capture.PointCloudStore
import com.splatrail.app.data.KeyframeEntity
import com.splatrail.app.data.SessionEntity
import com.splatrail.app.data.SessionRepository
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.io.OutputStream
import java.util.Locale
import java.util.zip.Deflater
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

data class ExportOptions(val includePoints: Boolean = true, val applyScale: Boolean = true)

/**
 * Lays a session out the way splatting trainers expect:
 *
 *   images/000001.jpg ...
 *   sparse/0/cameras.txt, images.txt, points3D.txt     COLMAP text model
 *   transforms.json                                    Nerfstudio / Instant-NGP
 *   sparse_pc.ply                                      seed cloud for splatfacto
 *   splatrail.json                                     capture metadata
 */
class SessionExporter(private val context: Context, private val repo: SessionRepository) {

    /** Somewhere to put named files: a zip stream or a folder the user picked. */
    private interface Sink {
        fun write(path: String, body: (OutputStream) -> Unit)
    }

    private suspend fun export(sessionId: Long, options: ExportOptions, sink: Sink, onProgress: (Float) -> Unit) {
        val session = repo.dao.getSession(sessionId) ?: error("Session not found")
        val keyframes = repo.dao.getKeyframes(sessionId).filter { repo.imageFile(sessionId, it.fileName).exists() }
        require(keyframes.isNotEmpty()) { "This scan has no frames to export" }
        val scale = if (options.applyScale) session.scaleFactor else 1f
        val frames = keyframes.map { ExportFrame(it.fileName, it.intrinsics, it.pose, it.exposureNs, it.iso) }
        val points = if (options.includePoints) PointCloudStore.load(repo.pointsFile(sessionId)).takeIf { it.size > 0 } else null

        sink.write("sparse/0/cameras.txt") { it.write(ColmapWriter.cameras(frames).toByteArray()) }
        sink.write("sparse/0/images.txt") { it.write(ColmapWriter.images(frames, scale).toByteArray()) }
        sink.write("sparse/0/points3D.txt") { ColmapWriter.writePoints(it, points, scale) }
        if (points != null) sink.write("sparse_pc.ply") { PlyWriter.write(it, points, scale) }
        sink.write("transforms.json") {
            it.write(TransformsWriter.write(frames, scale, if (points != null) "sparse_pc.ply" else null).toByteArray())
        }
        sink.write("splatrail.json") { it.write(metadata(session, keyframes, scale, points?.size ?: 0).toByteArray()) }
        keyframes.forEachIndexed { i, k ->
            sink.write("images/${k.fileName}") { out -> repo.imageFile(sessionId, k.fileName).inputStream().use { it.copyTo(out) } }
            onProgress((i + 1f) / keyframes.size)
        }
    }

    private fun metadata(s: SessionEntity, frames: List<KeyframeEntity>, scale: Float, points: Int): String {
        fun n(v: Float) = String.format(Locale.US, "%.6f", v)
        val subject = if (s.subjectX != null && s.subjectY != null && s.subjectZ != null) {
            "[${n(s.subjectX * scale)}, ${n(s.subjectY * scale)}, ${n(s.subjectZ * scale)}]"
        } else "null"
        return """
            {
              "app": "Splatrail ${BuildConfig.VERSION_NAME}",
              "name": "${s.name.replace("\\", "\\\\").replace("\"", "\\\"")}",
              "created_at_ms": ${s.createdAt},
              "frames": ${frames.size},
              "marginal_frames": ${frames.count { it.quality != 0 }},
              "still_source": "${s.stillSource}",
              "exposure_locked": ${s.exposureLocked},
              "pose_source": "arcore",
              "loop_closed": ${s.loopClosed},
              "scale_applied": ${n(scale)},
              "measured_scale_factor": ${n(s.scaleFactor)},
              "units": "metres",
              "world_up": [0, 1, 0],
              "subject_center": $subject,
              "subject_radius": ${s.subjectRadius?.let { n(it * scale) } ?: "null"},
              "seed_points": $points,
              "notes": "Images are stored in native sensor orientation (landscape). Poses are ARCore's, not bundle-adjusted: enable camera/pose optimisation in your trainer."
            }
        """.trimIndent() + "\n"
    }

    private fun rootName(session: SessionEntity) =
        session.name.replace(Regex("[^A-Za-z0-9._-]+"), "_").trim('_').ifEmpty { "splatrail_scan" }

    suspend fun writeZip(sessionId: Long, out: OutputStream, options: ExportOptions, onProgress: (Float) -> Unit) =
        withContext(Dispatchers.IO) {
            val root = rootName(repo.dao.getSession(sessionId) ?: error("Session not found"))
            ZipOutputStream(out.buffered()).use { zip ->
                zip.setLevel(Deflater.BEST_SPEED)
                export(sessionId, options, object : Sink {
                    override fun write(path: String, body: (OutputStream) -> Unit) {
                        zip.putNextEntry(ZipEntry("$root/$path"))
                        body(zip)
                        zip.closeEntry()
                    }
                }, onProgress)
            }
        }

    /** Zips into the cache and returns a share-sheet intent for it. */
    suspend fun shareIntent(sessionId: Long, options: ExportOptions, onProgress: (Float) -> Unit): Intent =
        withContext(Dispatchers.IO) {
            val session = repo.dao.getSession(sessionId) ?: error("Session not found")
            val dir = File(context.cacheDir, "exports").apply {
                deleteRecursively() // previous exports are only ever needed for one share
                mkdirs()
            }
            val file = File(dir, rootName(session) + ".zip")
            file.outputStream().use { writeZip(sessionId, it, options, onProgress) }
            val uri = FileProvider.getUriForFile(context, context.packageName + ".files", file)
            Intent(Intent.ACTION_SEND).apply {
                type = "application/zip"
                putExtra(Intent.EXTRA_STREAM, uri)
                putExtra(Intent.EXTRA_SUBJECT, session.name)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
        }

    suspend fun writeZipTo(sessionId: Long, uri: Uri, options: ExportOptions, onProgress: (Float) -> Unit) =
        withContext(Dispatchers.IO) {
            val out = context.contentResolver.openOutputStream(uri) ?: error("Can't write to that location")
            out.use { writeZip(sessionId, it, options, onProgress) }
        }

    /** Writes the dataset as loose files into a new sub-folder of a tree the user picked. */
    suspend fun writeFolder(sessionId: Long, treeUri: Uri, options: ExportOptions, onProgress: (Float) -> Unit): String =
        withContext(Dispatchers.IO) {
            val session = repo.dao.getSession(sessionId) ?: error("Session not found")
            val tree = DocumentFile.fromTreeUri(context, treeUri) ?: error("Can't open that folder")
            val root = tree.createDirectory(rootName(session)) ?: error("Can't create a folder there")
            val dirs = HashMap<String, DocumentFile>()
            fun dir(path: String): DocumentFile {
                if (path.isEmpty()) return root
                return dirs.getOrPut(path) {
                    val parent = dir(path.substringBeforeLast('/', ""))
                    parent.createDirectory(path.substringAfterLast('/')) ?: error("Can't create $path")
                }
            }
            export(sessionId, options, object : Sink {
                override fun write(path: String, body: (OutputStream) -> Unit) {
                    val name = path.substringAfterLast('/')
                    val mime = when (name.substringAfterLast('.')) {
                        "jpg" -> "image/jpeg"
                        "json" -> "application/json"
                        "txt" -> "text/plain"
                        else -> "application/octet-stream"
                    }
                    val doc = dir(path.substringBeforeLast('/', "")).createFile(mime, name) ?: error("Can't create $path")
                    (context.contentResolver.openOutputStream(doc.uri) ?: error("Can't write $path")).use { raw ->
                        val buffered = raw.buffered()
                        body(buffered)
                        buffered.flush()
                    }
                }
            }, onProgress)
            root.name ?: rootName(session)
        }
}
