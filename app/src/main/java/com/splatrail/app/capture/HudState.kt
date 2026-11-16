package com.splatrail.app.capture

enum class ArStatus { STARTING, TRACKING, LOST, ERROR }
enum class DriftRisk { LOW, MEDIUM, HIGH }
enum class Tool { NONE, PLACE_SUBJECT, SCALE_A, SCALE_B, LOOP_CLOSE }

/** Everything the capture UI shows, published by the engine about ten times a second. */
data class HudState(
    val status: ArStatus = ArStatus.STARTING,
    val statusDetail: String? = null,
    val recording: Boolean = false,
    val sessionId: Long? = null,
    val good: Int = 0,
    val marginal: Int = 0,
    val rejected: Int = 0,
    val coveragePercent: Int? = null,
    val coverageComplete: Boolean = false,
    val hint: CoverageDome.Move? = null,
    val slowDown: Boolean = false,
    val tooDark: Boolean = false,
    val harshHighlights: Boolean = false,
    val driftRisk: DriftRisk = DriftRisk.LOW,
    val locksActive: Boolean = false,
    val locksSupported: Boolean = false,
    val depthActive: Boolean = false,
    val pointCount: Int = 0,
    val tool: Tool = Tool.NONE,
    val reticleValid: Boolean = false,
    val subjectSet: Boolean = false,
    val subjectRadius: Float = 0.5f,
    val scaleMeasuredM: Float? = null,
    val scaleFactor: Float = 1f,
    val stillSource: String = "",
    val canLoopClose: Boolean = false,
    val notice: Notice? = null,
) {
    val keyframes get() = good + marginal
}

/** A transient message; [id] changes for every new notice so the UI can show each one once. */
data class Notice(val id: Long, val text: String)
