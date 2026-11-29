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

**Check** covers: the `images/` folder and `sparse/0` model exist, every registered image is on disk,
how many images got a pose, NaN poses, duplicate positions, several cameras, missing seed points,
and per-image sharpness (variance of the Laplacian relative to the set's median) plus odd image sizes.
**Remove flagged** drops blurry images from `images.txt` (backup `images.txt.bak`) and moves the files
to `images_rejected/`. **Import into LichtFeld** loads the dataset for training.

Settings (paths, fps, options) are remembered in `%USERPROFILE%\.lichtfeld\splatrail_prep.json`.

## Requirements for the align step

- [COLMAP](https://colmap.github.io/) (the CUDA build, `colmap.exe` on PATH or set in the panel)
- FFmpeg on PATH, for video only

## Tests

The core logic has no LichtFeld dependency and is tested with plain Python:

```
pip install Pillow
python tests/test_core.py
```

## Not tested yet

Written against the LichtFeld plugin docs without being run inside LichtFeld Studio, so expect to fix
small things on first load. Specifically unverified: the panel widgets (`path_input`, `combo`,
`progress_bar`, interval refresh), `lf.load_file(..., is_dataset=True)` on the output, the COLMAP
command line against your install, and the Splatrail phone export loading in this flow. RealityScan is
not driven automatically; its headless CLI is not wired up.
