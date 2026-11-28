package com.splatrail.app.export

/**
 * What to do with an export on the PC. Shown on the Export screen and written into the export
 * as NEXT_STEPS.txt, so the instructions travel with the files.
 */
object NextSteps {
    data class Section(val title: String, val steps: List<String>, val note: String? = null)

    data class Context(
        val folderName: String,
        val seedPoints: Int,
        val realityScanXmp: Boolean,
        val scaled: Boolean,
    )

    fun lichtFeld(c: Context) = Section(
        title = "Train in LichtFeld Studio",
        steps = listOfNotNull(
            "Unzip on your PC. The dataset folder is ${c.folderName}, the one holding images/ and sparse/. Point LichtFeld at that folder, not the one above it.",
            "File > Import Dataset and pick the folder, or drop the folder onto the window. From the command line: LichtFeld-Studio -d ${c.folderName} -o output",
            "LichtFeld reads the COLMAP model in sparse/0. transforms.json describes the same cameras and points in the same place, so either loader gives the same scene, upright.",
            "Turn on Pose Refinement in the training settings (--pose-opt on the command line). ARCore poses are close but not bundle-adjusted, and refinement fixes the last few centimetres.",
            if (c.seedPoints > 0) "Training starts from the ${c.seedPoints} seed points in points3D.txt." else
                "This scan has no seed points (no depth was available), so LichtFeld starts from random points. It works, but takes longer to settle; a RealityScan pass gives you a real sparse cloud.",
            if (c.scaled) "Units are true metres (the scale reference was applied)." else null,
        ),
        note = "Lens distortion is not exported: ARCore does not report it, so every camera is plain PINHOLE. " +
            "Phone main cameras are close to pinhole after the phone's own correction, so this is usually fine. " +
            "Keep Calibration Correction on (it is on by default). If straight edges near the corners still come out bent or soft, " +
            "align in RealityScan first, which solves distortion, and train on its undistorted COLMAP export instead.",
    )

    fun realityScan(c: Context) = Section(
        title = "Align in RealityScan first (optional)",
        steps = if (!c.realityScanXmp) {
            listOf(
                "This export has no RealityScan pose files. Turn on \"RealityScan pose priors\" before exporting to give RealityScan ARCore's camera positions as a starting point.",
            )
        } else {
            listOf(
                "Every photo in images/ has a .xmp file beside it with ARCore's camera position, orientation and focal length, marked as a draft prior.",
                "In RealityScan, add the images/ folder (drag it onto the window, or use the Folder import on the Workflow tab). Each photo picks up the .xmp with the same name.",
                "Align. RealityScan starts from the ARCore positions and adjusts them, and it solves focal length and lens distortion itself. The scene arrives Z-up, in metres.",
                "For LichtFeld, export the alignment as COLMAP (Export > Registration > COLMAP, RealityScan 2.1 or newer) with undistorted images, then import that folder in LichtFeld.",
                "If the priors make alignment worse (for example tracking drifted badly), delete the .xmp files and align from the photos alone.",
            )
        },
        note = if (c.realityScanXmp) "The .xmp layout follows RealityScan's documented sidecar format but has not yet been tried on a real Splatrail scan." else null,
    )

    fun all(c: Context) = listOf(lichtFeld(c), realityScan(c))

    fun asText(c: Context): String = buildString {
        append("Splatrail export: next steps\n")
        append("============================\n\n")
        for (s in all(c)) {
            append(s.title).append('\n')
            append("-".repeat(s.title.length)).append("\n")
            s.steps.forEachIndexed { i, step -> append("${i + 1}. ").append(step).append('\n') }
            s.note?.let { append("\nNote: ").append(it).append('\n') }
            append('\n')
        }
    }
}
