# Splatrail

An Android app for capturing photo datasets for Gaussian splatting. As you walk around a
subject, every photo it keeps stays pinned in the air where you took it, so you can see the
trail of where you have been and where coverage is still missing.

Kotlin, Jetpack Compose, ARCore, Camera2. Built for the Galaxy Z Fold 5, runs on any
[ARCore-supported phone](https://developers.google.com/ar/devices). Everything stays on the
device: no account, no cloud.

> **Status:** the project compiles, the unit tests pass, and the export maths is covered by
> tests. It has **not yet been run on a physical phone**, so expect to shake out device-specific
> camera behaviour on first use. See [Known limits](#known-limits) for where that is most likely.

## What it does

**AR coverage view**

- Keyframes are picked automatically: the camera has moved more than X cm or turned more than
  Y degrees since the last one, the frame is sharp (variance of the Laplacian, judged against
  recent frames), and ARCore is tracking.
- Each keyframe becomes a small translucent frustum fixed in the world.
  Green is good, yellow is marginal (soft, shot while moving fast, or too little overlap with
  the previous frame), red is rejected (blurry, or tracking was lost there). A thin line joins
  them in capture order.
- **Coverage dome:** aim at the middle of your subject, set the centre, adjust the radius. A
  dome of 62 cells appears around it. A cell fills when a usable keyframe was shot from that
  direction while facing the subject: amber after one view, green after two. The nearest empty
  cell pulses blue and the HUD says which way to go ("Move higher", "Circle left").
  At 80% the dome pulses and the phone buzzes: good enough.
- **Point cloud:** with the ARCore Depth API, a sparse coloured cloud of what has been seen
  builds up as you record. Phones without depth fall back to ARCore's tracked feature points.
- **HUD:** frame count, coverage, tracking state, "slow down", too dark, strong reflections,
  drift risk.

**Capture quality**

- Stills are taken from a separate high-resolution Camera2 stream (4K class by default, or
  sensor maximum), not from the AR preview. Each still is matched to the ARCore pose with the
  same sensor timestamp.
- Exposure, white balance and focus are locked when recording starts (toggle).
- Intrinsics, pose (position and quaternion), exposure time and ISO are stored per frame.
- **Scale reference:** aim at both ends of something of known length (a ruler, the edge of a
  checkerboard), type in the real length, and the export is rescaled to true metres.
- **Loop closure:** ARCore drifts on long walks. When the HUD warns about drift, go back to
  where you started, tap *Loop*, line the live view up with the ghost of your first photo and
  confirm. The measured gap is spread back along the trail.
- If tracking is lost, keyframing pauses and resumes when it comes back. Nothing is discarded.

**Review and export**

- Review shows the camera poses in 3D (drag to orbit, pinch to zoom) beside the photos.
  Tap cameras or thumbnails to select and delete bad frames, or select all marginal ones at once.
- Export shares a zip through the Android share sheet, saves a zip, or writes loose files
  into a folder you pick.

## Build and install

You need JDK 17 or newer and the Android SDK (platform 36). Android Studio provides both.

**Android Studio:** open the folder, let Gradle sync, plug the phone in with USB debugging on,
press Run.

**Command line (Windows):**

```bat
gradlew.bat assembleDebug
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

**Command line (macOS / Linux):**

```sh
./gradlew assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

If Gradle cannot find the SDK, create `local.properties` in the project root containing
`sdk.dir=C:\\Users\\<you>\\AppData\\Local\\Android\\Sdk` (or your SDK path).

**No toolchain at all:** every push builds the APK in GitHub Actions. Open the *Actions* tab,
pick the latest *Build* run and download the `splatrail-debug-apk` artifact.

Run the tests with `gradlew testDebugUnitTest`.

The phone needs *Google Play Services for AR*; the app prompts to install or update it.

## How to scan well

1. **Light the scene evenly.** Soft, diffuse light. Avoid a single hard lamp, and avoid your
   own shadow falling on the subject. Splatting bakes lighting in, so it must not change.
2. **Aim at the subject, then press record.** That is the moment exposure, focus and white
   balance lock. If the lock was taken on the wrong thing, stop and start again.
3. **Set the subject centre first** (the *Subject* button). The dome is your map.
4. **Move the phone, don't just turn it.** Splatting needs parallax. Orbit the subject at
   three heights: low, level and high, with the camera always facing the centre.
   Fill the dome band by band.
5. **Go slowly.** If the HUD says slow down, you are getting motion blur. Rejected frames show
   red; just pause there for a moment and a sharp one replaces it.
6. **Keep 70 to 80% overlap** between neighbours. The defaults (10 cm / 8 degrees) do this for
   tabletop objects at arm's length. For rooms raise the distance to 15 to 30 cm in Settings.
   Yellow frames usually mean you jumped too far.
7. **Aim for 100 to 300 frames** for a single object, more for a room.
8. **Avoid what tracking and splatting both hate:** mirrors, glass, bare glossy surfaces,
   blank walls, moving people, moving leaves. A patterned cloth under a plain object helps.
9. **Finish where you started.** If you walked a long loop or tracking dropped out, close the
   loop before stopping.
10. **Keep the fold state fixed while recording.** Folding or unfolding mid-scan is handled,
    but it is a jolt the tracker does not need.

## Export format

```
<scan name>/
  images/000001.jpg ...
  sparse/0/cameras.txt       COLMAP text model, PINHOLE camera
  sparse/0/images.txt        one pose per image, no 2D observations
  sparse/0/points3D.txt      depth-sampled seed points (empty if none)
  transforms.json            Nerfstudio / Instant-NGP
  sparse_pc.ply              the same seed points, referenced by transforms.json
  splatrail.json             capture metadata (scale, subject centre, lock state)
```

| Trainer | How to load |
| --- | --- |
| Nerfstudio | `ns-train splatfacto --data <scan>` (reads `transforms.json`), or `ns-train splatfacto --data <scan> colmap --colmap-path sparse/0` |
| gsplat | `python examples/simple_trainer.py default --data_dir <scan> --data_factor 1` |
| Original 3DGS | `python train.py -s <scan>` |
| Postshot | Import the folder; it picks up `images/` and the COLMAP model |

Conventions, for anyone reading the files directly:

- World frame is ARCore's: metres, +Y up (gravity aligned), origin where the session started.
- `transforms.json` holds camera-to-world matrices with OpenGL camera axes (+X right, +Y up,
  -Z forward). This is what ARCore reports, so poses pass through unchanged.
- COLMAP files hold world-to-camera with OpenCV axes (+Y down, +Z forward): the same pose with
  Y and Z flipped, then inverted.
- Images are saved in the sensor's native orientation (landscape) with no EXIF rotation, and
  the poses match that. Shooting in portrait gives sideways JPEGs and a correctly upright
  reconstruction.
- Poses come from ARCore, not bundle adjustment. They are good, not perfect: **turn on camera
  pose optimisation** in your trainer (Nerfstudio: `--pipeline.model.camera-optimizer.mode SO3xR3`;
  gsplat: `--pose_opt`). Or use the poses as priors and let COLMAP / GLOMAP refine them.

## How it is put together

```
app/src/main/java/com/splatrail/app/
  ar/        ArCameraSession   ARCore session sharing a Camera2 device: still stream, locks
             ArRenderer        GLES2: camera feed, frusta, dome, point cloud, loop ghost
  capture/   CaptureEngine     per-frame logic on the GL thread; publishes HudState
             KeyframeSelector  motion gating and blur grading
             CoverageDome      viewing-direction cells, completion, where-to-go-next hint
             LoopClosure       measure drift at the start point and distribute it
             Intrinsics        rescales ARCore intrinsics to the still stream
  export/    ColmapWriter, TransformsWriter, PlyWriter, SessionExporter
  data/      Room entities and DAO, DataStore settings, files on disk
  ui/        Home, Settings, Capture, Review, Export (Compose)
```

Some decisions worth knowing about:

- **Why a shared camera.** Plain ARCore only hands out its preview-sized image and offers no
  exposure lock. Splatrail opens the camera itself through ARCore's shared-camera mode, adds
  a full-size YUV stream, and swaps in its own capture request to apply the locks.
- **Anchors.** A keyframe's pose is stored relative to an ARCore anchor, so when ARCore
  corrects its map the markers and the exported poses move with it. One anchor is shared by
  every five consecutive keyframes rather than one each, because ARCore slows down with
  hundreds of anchors and neighbours a few centimetres apart move together anyway.
- **Intrinsics for stills.** ARCore reports intrinsics for its own image. The still stream is
  a different centre crop of the same sensor, so they are rescaled from the two stream sizes
  and the sensor's aspect ratio.

## Known limits

- **Not yet tested on hardware.** The shared-camera path is the part most likely to need
  attention per device. The app falls back on its own where it can:
  - if the camera refuses a full-resolution stream next to AR, or the stream delivers nothing,
    it saves ARCore's own frames instead and tells you;
  - if frames stop after the locks are applied, it restarts the camera unlocked;
  - if the view stays black, turn on **Compatibility mode** in Settings (plain ARCore, no
    locks, AR-resolution photos).
- No lens distortion is exported (ARCore does not provide it). Phone main cameras are close
  to pinhole after the ISP; let the trainer optimise intrinsics if edges look soft.
- The Fold 5 has no depth sensor. ARCore's Depth API still works there (depth from motion),
  but the cloud is coarser than a ToF phone's and needs some movement before it appears.
- A scan cannot be resumed after leaving the capture screen: ARCore's world frame does not
  survive, so new photos would not line up with old ones.
- Loop closure spreads the error evenly along the path. It is a correction, not a full
  pose-graph optimisation.
- Scale reference is a two-point measurement on ARCore's depth or planes, so it is only as
  good as those hit tests. Use a long reference (30 cm or more) on a textured surface.
