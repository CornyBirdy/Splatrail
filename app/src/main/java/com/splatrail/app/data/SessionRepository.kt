package com.splatrail.app.data

import android.content.Context
import com.splatrail.app.capture.PointCloudStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File

/** Sessions live in Room; their images and point cloud live in app-private storage beside it. */
class SessionRepository(context: Context, val dao: SessionDao) {
    private val root = File(context.filesDir, "sessions")

    fun sessionDir(id: Long) = File(root, id.toString())
    fun imagesDir(id: Long) = File(sessionDir(id), "images").apply { mkdirs() }
    fun imageFile(sessionId: Long, fileName: String) = File(imagesDir(sessionId), fileName)
    fun pointsFile(id: Long) = File(sessionDir(id).apply { mkdirs() }, PointCloudStore.FILE_NAME)

    suspend fun deleteSession(id: Long) = withContext(Dispatchers.IO) {
        dao.deleteSession(id)
        sessionDir(id).deleteRecursively()
    }

    suspend fun deleteKeyframes(sessionId: Long, frames: List<KeyframeEntity>) = withContext(Dispatchers.IO) {
        dao.deleteKeyframes(frames.map { it.id })
        frames.forEach { imageFile(sessionId, it.fileName).delete() }
    }
}
