package com.splatrail.app.data

import android.content.Context
import androidx.room.ColumnInfo
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.ForeignKey
import androidx.room.Index
import androidx.room.Insert
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.Update
import androidx.room.migration.Migration
import androidx.sqlite.db.SupportSQLiteDatabase
import com.splatrail.app.capture.Intrinsics
import com.splatrail.app.math.Pose3
import com.splatrail.app.math.Quat
import com.splatrail.app.math.Vec3
import kotlinx.coroutines.flow.Flow

@Entity(tableName = "sessions")
data class SessionEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val name: String,
    val createdAt: Long,
    /** Multiply ARCore metres by this to get real metres (from the scale reference tool). */
    val scaleFactor: Float = 1f,
    val subjectX: Float? = null,
    val subjectY: Float? = null,
    val subjectZ: Float? = null,
    val subjectRadius: Float? = null,
    val coveragePercent: Int? = null,
    val loopClosed: Boolean = false,
    val exposureLocked: Boolean = false,
    /** Where stills came from, e.g. "camera2 3840x2160" or "arcore-cpu 1920x1080". */
    val stillSource: String = "",
    val pointCount: Int = 0,
)

@Entity(
    tableName = "keyframes",
    foreignKeys = [ForeignKey(
        entity = SessionEntity::class, parentColumns = ["id"], childColumns = ["sessionId"],
        onDelete = ForeignKey.CASCADE,
    )],
    indices = [Index("sessionId")],
)
data class KeyframeEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val sessionId: Long,
    @ColumnInfo(name = "seq") val sequence: Int,
    val fileName: String,
    val timestampNs: Long,
    // Camera-to-world, ARCore world frame, metres. Camera axes: +X right, +Y up, -Z forward.
    val tx: Float, val ty: Float, val tz: Float,
    val qx: Float, val qy: Float, val qz: Float, val qw: Float,
    val fx: Float, val fy: Float, val cx: Float, val cy: Float,
    val width: Int, val height: Int,
    val quality: Int,
    val sharpness: Float,
    val meanLuma: Float,
    val exposureNs: Long? = null,
    val iso: Int? = null,
    /** Fraction of blown-out pixels in the still. Null for frames captured before version 2. */
    val clippedFraction: Float? = null,
) {
    val pose get() = Pose3(Vec3(tx, ty, tz), Quat(qx, qy, qz, qw))
    val intrinsics get() = Intrinsics(fx, fy, cx, cy, width, height)
}

data class SessionSummary(
    val id: Long,
    val name: String,
    val createdAt: Long,
    val coveragePercent: Int?,
    val keyframeCount: Int,
    val coverFile: String?,
)

@Dao
interface SessionDao {
    @Query(
        """SELECT s.id, s.name, s.createdAt, s.coveragePercent,
                  (SELECT COUNT(*) FROM keyframes k WHERE k.sessionId = s.id) AS keyframeCount,
                  (SELECT k.fileName FROM keyframes k WHERE k.sessionId = s.id ORDER BY k.seq LIMIT 1) AS coverFile
           FROM sessions s ORDER BY s.createdAt DESC"""
    )
    fun observeSummaries(): Flow<List<SessionSummary>>

    @Query("SELECT * FROM sessions WHERE id = :id")
    fun observeSession(id: Long): Flow<SessionEntity?>

    @Query("SELECT * FROM sessions WHERE id = :id")
    suspend fun getSession(id: Long): SessionEntity?

    @Insert
    suspend fun insertSession(session: SessionEntity): Long

    @Update
    suspend fun updateSession(session: SessionEntity)

    @Query("UPDATE sessions SET name = :name WHERE id = :id")
    suspend fun rename(id: Long, name: String)

    @Query("DELETE FROM sessions WHERE id = :id")
    suspend fun deleteSession(id: Long)

    @Query("SELECT * FROM keyframes WHERE sessionId = :sessionId ORDER BY seq")
    fun observeKeyframes(sessionId: Long): Flow<List<KeyframeEntity>>

    @Query("SELECT * FROM keyframes WHERE sessionId = :sessionId ORDER BY seq")
    suspend fun getKeyframes(sessionId: Long): List<KeyframeEntity>

    @Insert
    suspend fun insertKeyframe(keyframe: KeyframeEntity): Long

    @Query("UPDATE keyframes SET tx = :tx, ty = :ty, tz = :tz, qx = :qx, qy = :qy, qz = :qz, qw = :qw WHERE id = :id")
    suspend fun updatePose(id: Long, tx: Float, ty: Float, tz: Float, qx: Float, qy: Float, qz: Float, qw: Float)

    @Query("DELETE FROM keyframes WHERE id IN (:ids)")
    suspend fun deleteKeyframes(ids: List<Long>)
}

@Database(entities = [SessionEntity::class, KeyframeEntity::class], version = 2, exportSchema = false)
abstract class AppDatabase : RoomDatabase() {
    abstract fun sessionDao(): SessionDao

    companion object {
        val MIGRATION_1_2 = object : Migration(1, 2) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE keyframes ADD COLUMN clippedFraction REAL")
            }
        }

        fun create(context: Context): AppDatabase =
            Room.databaseBuilder(context, AppDatabase::class.java, "splatrail.db")
                .addMigrations(MIGRATION_1_2)
                .build()
    }
}
