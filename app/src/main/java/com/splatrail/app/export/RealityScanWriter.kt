package com.splatrail.app.export

import com.splatrail.app.math.Quat
import com.splatrail.app.math.Vec3
import java.util.Locale
import kotlin.math.max
import kotlin.math.sqrt

/**
 * RealityScan (formerly RealityCapture) XMP sidecars: one `<image>.xmp` beside each photo,
 * carrying ARCore's pose as a *draft* prior (`xcr:PosePrior="initial"`), which RealityScan uses
 * as a starting position and is free to adjust while aligning. Intrinsics are a starting guess
 * too (`xcr:CalibrationPrior="initial"`), so RealityScan still solves focal length and the lens
 * distortion that ARCore does not report.
 *
 * Conventions (from RealityScan's XMP documentation and the tools that write these files):
 * - `xcr:Rotation` is the world-to-camera rotation, row-major, with computer-vision camera axes
 *   (+X right, +Y down, +Z forward).
 * - `xcr:Position` is the camera centre in world coordinates.
 * - The local world is +Z up, so ARCore's +Y-up world is turned 90 degrees about X:
 *   (x, y, z) -> (x, -z, y). Units stay metres.
 * - `xcr:FocalLength35mm` is the focal length for a 36 mm wide frame across the longer image side.
 * - `xcr:PrincipalPointU/V` are the principal point's offset from the image centre, divided by
 *   the longer image side.
 */
object RealityScanWriter {
    /** 180 degrees about X: OpenGL camera axes to computer-vision ones. */
    private val FLIP_YZ = Quat(1f, 0f, 0f, 0f)
    /** +90 degrees about X: maps ARCore's +Y up onto RealityScan's +Z up. */
    private val Y_UP_TO_Z_UP = Quat(sqrt(0.5f), 0f, 0f, sqrt(0.5f))

    data class Camera(
        /** World-to-camera rotation, row-major. */
        val rotation: FloatArray,
        /** Camera centre. */
        val position: Vec3,
        val focal35mm: Float,
        val aspectRatio: Float,
        val principalU: Float,
        val principalV: Float,
    )

    fun toRealityScanWorld(p: Vec3): Vec3 = Y_UP_TO_Z_UP.rotate(p)

    fun camera(frame: ExportFrame, scale: Float = 1f): Camera {
        val c2w = (Y_UP_TO_Z_UP * frame.pose.q * FLIP_YZ).normalized()
        val k = frame.intrinsics
        val longSide = max(k.width, k.height).toFloat()
        return Camera(
            rotation = c2w.conjugate().toMatrix3(),
            position = toRealityScanWorld(frame.pose.t * scale),
            focal35mm = k.fx * 36f / longSide,
            aspectRatio = k.fy / k.fx,
            principalU = (k.cx - k.width / 2f) / longSide,
            principalV = (k.cy - k.height / 2f) / longSide,
        )
    }

    /** Sidecar name for an image: same base name, `.xmp`. */
    fun sidecarName(imageName: String) = imageName.substringBeforeLast('.') + ".xmp"

    /**
     * @param calibrationGroup frames that share intrinsics share a group, so RealityScan solves
     * one calibration for them rather than one per photo.
     */
    fun xmp(frame: ExportFrame, scale: Float = 1f, calibrationGroup: Int = 1): String {
        val c = camera(frame, scale)
        fun n(v: Float) = String.format(Locale.US, "%.9g", v.toDouble())
        val rot = c.rotation.joinToString(" ") { n(it) }
        val pos = "${n(c.position.x)} ${n(c.position.y)} ${n(c.position.z)}"
        return """
            <x:xmpmeta xmlns:x="adobe:ns:meta/">
              <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
                <rdf:Description xmlns:xcr="http://www.capturingreality.com/ns/xcr/1.1#"
                   xcr:Version="3" xcr:PosePrior="initial" xcr:Coordinates="absolute"
                   xcr:DistortionModel="brown3" xcr:FocalLength35mm="${n(c.focal35mm)}"
                   xcr:Skew="0" xcr:AspectRatio="${n(c.aspectRatio)}"
                   xcr:PrincipalPointU="${n(c.principalU)}" xcr:PrincipalPointV="${n(c.principalV)}"
                   xcr:CalibrationPrior="initial" xcr:CalibrationGroup="$calibrationGroup"
                   xcr:DistortionGroup="$calibrationGroup" xcr:InTexturing="1" xcr:InMeshing="1">
                  <xcr:Rotation>$rot</xcr:Rotation>
                  <xcr:Position>$pos</xcr:Position>
                  <xcr:DistortionCoeficients>0 0 0 0 0 0</xcr:DistortionCoeficients>
                </rdf:Description>
              </rdf:RDF>
            </x:xmpmeta>
        """.trimIndent() + "\n"
    }
}
