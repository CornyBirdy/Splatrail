# Splatrail Prep: LichtFeld Studio plugin

A [LichtFeld Studio](https://lichtfeld.studio) plugin that gets a dataset ready for training. It is
modelled on [SplatReady](https://github.com/jacobvanbeets/SplatReady) (video to frames to COLMAP to
import) and adds what the Splatrail workflow needs: a quality check, and direct support for
Splatrail phone exports and RealityScan COLMAP exports.

## Install (Windows)

1. Double-click `install.bat`. It copies `splatrail_prep` to `%USERPROFILE%\.lichtfeld\plugins\`.
2. Restart LichtFeld Studio. A **Splatrail Prep** tab appears next to the other main tabs.
   LichtFeld installs the one dependency (Pillow) on first load.

Needs LichtFeld Studio 0.4.2 or newer.

## What it does

Pick a source type, then use the buttons.

| Source type | What happens |
| --- | --- |
| **Splatrail / COLMAP dataset** | Checks it (see below). Use this for Splatrail exports and for RealityScan aligned in RealityScan and exported as *COLMAP text*. |
| **Video file or folder** | FFmpeg extracts frames at the fps you choose, COLMAP aligns them, then the check runs. |
| **Folder of photos** | COLMAP aligns them, then the check runs. |
| **360 video: Osmo 360 .osv or equirect .mp4** | `.osv` clips are stitched to equirect with [OpenOSV](https://github.com/Kemerd/OpenOSV), each frame is cut into flat views (with optional operator masks), COLMAP aligns them, then the check runs. See below. |

**Check** covers: the `images/` folder and `sparse/0` model exist, every registered image is on disk,
how many images got a pose, NaN poses, duplicate positions, several cameras, missing seed points,
and per-image sharpness (variance of the Laplacian relative to the set's median) plus odd image sizes.
**Remove flagged** drops blurry images from `images.txt` (backup `images.txt.bak`) and moves the files
to `images_rejected/`. **Import into LichtFeld** loads the dataset for training.

Settings (paths, fps, options) are remembered in `%USERPROFILE%\.lichtfeld\splatrail_prep.json`.

## 360 video and Osmo 360 .osv

Set **Type** to *360 video*, point **Input** at one `.osv` file or a folder of them (equirect `.mp4`
exports from DJI Studio work too, and can be mixed in), pick an output folder, and press **Prepare**.

1. **Stitch.** Each `.osv` goes through OpenOSV's command-line tool:
   `osvtool render CLIP.OSV --all --mode equirect --color 709 --stab off --crf 16 --no-audio --out output\stitched\CLIP_360.mp4`.
   That is the same engine as the OpenOSV Premiere/Resolve plug-ins, at the clip's native size.
   A clip already stitched in `output\stitched` is reused, so changing later settings doesn't
   re-stitch. Delete the file to force it. Anything in **Extra osvtool args** is added to the end
   (for example `--codec libx265` if NVENC fails, or `--range 0-599` to try the first 10 seconds).
2. **Cut flat views.** FFmpeg samples the equirect video at the fps you choose and writes
   *Views per frame* square pinhole views around the horizon (default 6 at 90 degrees, 1600 px) to
   `output\views\images`. Each frame gives several images, so 0.5-1.5 fps is plenty when walking.
3. **Mask.** With *Mask operator and pole* on, `output\views\masks\<image>.jpg.png` hides the sector
   behind the camera (*Operator yaw*, default 180) and everything more than 40 degrees below the horizon.
   COLMAP ignores features there, and the masks are copied next to the aligned images, where
   LichtFeld's loader finds them (turn masks on in the training settings to use them).
4. **Align.** COLMAP gets the exact pinhole intrinsics of the views and keeps them fixed. Use
   *Sequential* matching unless you have only a few hundred images. Untick *Align with COLMAP* to stop
   after step 3 and align `output\views\images` in RealityScan instead.

Stabilisation is off by default so you and the pole stay in the same place in every frame, which is what
the fixed masks assume. `horizon` levels the views and works too if you mask more generously.

### Getting OpenOSV's osvtool

Download the Windows release zip from [github.com/Kemerd/OpenOSV/releases](https://github.com/Kemerd/OpenOSV/releases)
and unzip it somewhere permanent, such as `C:\OpenOSV`. The tool is `cli\osvtool.exe` inside it. The
panel looks on `PATH`, in `C:\OpenOSV\cli`, and in `OpenOSV*` folders in Downloads and on the
Desktop; otherwise set **osvtool.exe** yourself. It needs FFmpeg and the Visual C++ 2015-2022
Redistributable (x64), which Premiere and Resolve already install. If it's missing, `.osv` runs stop
with a message saying where to get it; equirect `.mp4` input still works.

## Requirements for the align step

- [COLMAP](https://colmap.github.io/) (the CUDA build, `colmap.exe` on PATH or set in the panel)
- FFmpeg on PATH, for video and 360 (`winget install Gyan.FFmpeg`)
- OpenOSV's `osvtool.exe`, for `.osv` only (see above)

## Tests

The core logic has no LichtFeld dependency and is tested with plain Python:

```
pip install Pillow
python tests/test_core.py
python tests/test_osv360.py   # needs ffmpeg on PATH; osvtool and colmap are faked
```

## Not tested yet

Written against the LichtFeld plugin docs without being run inside LichtFeld Studio, so expect to fix
small things on first load. Specifically unverified: the panel widgets (`path_input`, `combo`,
`progress_bar`, interval refresh), `lf.load_file(..., is_dataset=True)` on the output, the COLMAP
command line against your install, and the Splatrail phone export loading in this flow. RealityScan is
not driven automatically; its headless CLI is not wired up.

The 360 / `.osv` path is also untested on Windows and with a real `.osv`: the `osvtool render` command
is taken from OpenOSV's README and source, not run; the view cutting and mask filters are tested with
FFmpeg on synthetic video on Linux; the COLMAP options (PINHOLE intrinsics, `mask_path`, fixed focal) are
checked against COLMAP's source but not run on real views. The default operator yaw assumes you hold
the camera with a lens facing forward and stand behind it; adjust it if the mask is in the wrong place.
