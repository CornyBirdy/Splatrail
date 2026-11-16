package com.splatrail.app.data

import android.content.Context
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.floatPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.map

enum class StillResolution(val label: String, val maxPixels: Long) {
    /** ARCore's own CPU image: lowest resolution, but works on every device. */
    AR_FRAME("AR frame", 0),
    UHD("4K class", 3840L * 2160L + 1),
    MAX("Sensor max", 13_000_000L),
}

data class CaptureSettings(
    val moveThresholdCm: Float = 10f,
    val rotateThresholdDeg: Float = 8f,
    val blurStrictness: Float = 0.5f,
    val lockExposure: Boolean = true,
    val stillResolution: StillResolution = StillResolution.UHD,
    val depthPoints: Boolean = true,
    /** Plain ARCore session without Camera2 sharing. No locks, AR-frame stills only. */
    val compatibilityMode: Boolean = false,
)

private val Context.dataStore by preferencesDataStore("settings")

class SettingsStore(private val context: Context) {
    private object Keys {
        val move = floatPreferencesKey("move_cm")
        val rotate = floatPreferencesKey("rotate_deg")
        val blur = floatPreferencesKey("blur_strictness")
        val lock = booleanPreferencesKey("lock_exposure")
        val stills = stringPreferencesKey("still_resolution")
        val depth = booleanPreferencesKey("depth_points")
        val compat = booleanPreferencesKey("compat_mode")
    }

    val settings: Flow<CaptureSettings> = context.dataStore.data.map { p ->
        val d = CaptureSettings()
        CaptureSettings(
            moveThresholdCm = p[Keys.move] ?: d.moveThresholdCm,
            rotateThresholdDeg = p[Keys.rotate] ?: d.rotateThresholdDeg,
            blurStrictness = p[Keys.blur] ?: d.blurStrictness,
            lockExposure = p[Keys.lock] ?: d.lockExposure,
            stillResolution = p[Keys.stills]?.let { n -> StillResolution.entries.firstOrNull { it.name == n } }
                ?: d.stillResolution,
            depthPoints = p[Keys.depth] ?: d.depthPoints,
            compatibilityMode = p[Keys.compat] ?: d.compatibilityMode,
        )
    }

    suspend fun update(s: CaptureSettings) {
        context.dataStore.edit { p ->
            p[Keys.move] = s.moveThresholdCm
            p[Keys.rotate] = s.rotateThresholdDeg
            p[Keys.blur] = s.blurStrictness
            p[Keys.lock] = s.lockExposure
            p[Keys.stills] = s.stillResolution.name
            p[Keys.depth] = s.depthPoints
            p[Keys.compat] = s.compatibilityMode
        }
    }
}
