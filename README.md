# Splatrail Prep: LichtFeld Studio plugin

A [LichtFeld Studio](https://lichtfeld.studio) plugin that gets a dataset ready for training. It is
modelled on [SplatReady](https://github.com/jacobvanbeets/SplatReady) (video to frames to COLMAP to
import) and adds what the Splatrail workflow needs: a quality check, and direct support for
Splatrail phone exports and RealityScan COLMAP exports.

## Install

This branch holds only the plugin, laid out the way LichtFeld Studio's installer expects
(`pyproject.toml` with `[tool.lichtfeld]` at the root). The Android capture app lives on the
`splatrail4android` branch.

**From inside LichtFeld Studio:** open the Plugin Marketplace, paste this into
*GitHub URL or shorthand*, and press **Install Plugin**:

```
https://github.com/CornyBirdy/Splatrail/tree/splatrail4lichtfeld
```

`github:CornyBirdy/Splatrail@splatrail4lichtfeld` does the same. The branch has to be named,
because the repository's default branch is the Android app.

While the repository is private, tick **Install as git checkout** first (needs Git for Windows).
The normal install downloads an archive from the GitHub API without signing in, which a private
repository refuses; a git checkout uses your own Git sign-in instead.

**By hand:** copy this branch's files (everything except `tests/`) into
`%USERPROFILE%\.lichtfeld\plugins\splatrail_prep\` and restart LichtFeld Studio.

A **Splatrail Prep** tab appears next to the other main tabs. LichtFeld installs the one
dependency (Pillow) on first load. Needs LichtFeld Studio 0.4.2 or newer.

Tests: `python -m unittest discover -s tests` (needs Pillow).

## What it does

The top of the panel is the whole normal workflow. Each row uses LichtFeld's usual layout (label on
the left, control on the right, Browse buttons at the end of the row):

1. **Mode**: what you are starting from (table below).
2. **Input**: press **File** or **Folder** (or **Browse** for folder-only modes), or paste a path into the box.
3. **Output**: press **Browse**, or paste a path.
4. **Alignment**: GLOMAP (default), COLMAP or RealityScan.
5. **Run Pipeline** (or **Check Dataset** for an already aligned dataset). The log is right under it,
   then the finished dataset is **loaded into LichtFeld automatically**, ready to train, once it passes
   the check (skipped if it is already loaded or training is running; **Load dataset into LichtFeld** stays
   as a button if loading fails).

If a tool the run needs is missing, one short line above Run says so. For COLMAP, OpenOSV and FFmpeg
there is an **Install** button right under it (see *Installing tools* below). Everything else is under
**Advanced**, in sections that start collapsed: *Frames* (fps, max frames or max images), *360 stitching*, *Flat views
and masks*, *Alignment settings* (matching, loop detection, camera model), *Quality check* (blur
sensitivity) and *Tool paths* (a row per tool with its path, **Browse**, and **Install** when it is
missing, plus **Detect again**). The defaults are fine to start with.

### Where the work runs, and log files

Run Pipeline, Check, Remove flagged and Install run in a **separate Python process** (the plugin's own
`.venv` Python that LichtFeld creates to install Pillow), the way SplatReady runs its pipeline. Nothing
heavy runs inside LichtFeld Studio, so a crash or hang in a tool can't take LichtFeld down. The panel
reads the worker's files a few times a second for the log, progress and result. **Cancel** asks the
worker to stop the running tool, and after 10 s kills the worker and its tool.

Every log line is flushed to disk as it is written, so even a hard crash leaves the last step behind:

- `%USERPROFILE%\.lichtfeld\splatrail_prep_job\log.txt`: the current or last job (plus `crash.txt`
  if the worker process itself crashed)
- `<output folder>\splatrail_prep_run.log`: every pipeline run for that output, appended
- `%USERPROFILE%\.lichtfeld\splatrail_prep_tools\install.log`: every Install
- `%USERPROFILE%\.lichtfeld\splatrail_prep_panel.log`: breadcrumbs from the panel inside LichtFeld (job
  started, worker exited, result drawn, dataset load started / returned). If LichtFeld closes, the last
  line shows the last thing the panel did.
- `%USERPROFILE%\.lichtfeld\splatrail_prep_faulthandler.log`: a Python traceback if LichtFeld crashes
  inside Python code while a job runs or in the 30 s after it ends

LichtFeld Studio itself only writes a log file when started with `--log-file <path>`, for example
`LichtFeld-Studio.exe --log-file C:\temp\lichtfeld.log`. Newer versions also write
`%USERPROFILE%\.lichtfeld\logs\lichtfeld-studio-crash-*.log` when they crash.

### Time estimate

While a run is going, under the progress bar: the step, the time elapsed, and where the tool prints a
counter, how far along it is and a rough time left *for that step*, e.g.
`312/600 images · about 4 min left in this step (rough)`. Counters come from OpenOSV stitching (frames),
COLMAP feature extraction (images), matching (images or blocks) and the classic mapper (registered
images). FFmpeg frame cutting, GLOMAP's global mapper and RealityScan print no counter, so those show
elapsed time (and GLOMAP's current phase) only. There is no estimate for the whole run: how long
matching and reconstruction take depends on the images in ways nothing printed earlier can predict.
When the run ends it shows how long it took.

### Installing tools

**Install** downloads the official Windows zip and unzips it into
`%USERPROFILE%\.lichtfeld\splatrail_prep_tools\<tool>\`, then uses the exe from it. The log shows the file
name, size and URL first, then progress. Nothing downloaded is run; for OpenOSV only `cli\osvtool.exe` is
used, and its editor plug-in `Install.cmd` is left alone.

| Tool | What is downloaded |
| --- | --- |
| COLMAP | `colmap-x64-windows-cuda.zip` from the latest [colmap/colmap release](https://github.com/colmap/colmap/releases/latest) (about 400 MB; 4.2.1 when written) |
| OpenOSV | `OpenOSV-<version>-resolve-windows-x64.zip` from the latest [Kemerd/OpenOSV release](https://github.com/Kemerd/OpenOSV/releases/latest) (about 90 MB) |
| FFmpeg | `ffmpeg-release-essentials.zip` from [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) (the same builds winget installs, about 110 MB) |

If anything fails (no network, GitHub rate limit, a renamed asset), the log says why and gives the
download page to get it yourself. **Cancel** stops a download. RealityScan comes from the Epic Games
Launcher and has no Install button.

| Mode | What happens |
| --- | --- |
| **360 video (Osmo 360 .osv or equirect .mp4)** | `.osv` clips are stitched to equirect with [OpenOSV](https://github.com/Kemerd/OpenOSV), each frame is cut into flat views (with optional operator masks), the chosen method aligns them, then the check runs. See below. |
| **Normal video** | FFmpeg extracts frames at the fps you choose (capped at *Max frames*), the chosen method aligns them, then the check runs. |
| **Folder of photos** | The chosen method aligns them, then the check runs. |
| **Already aligned dataset (Splatrail / COLMAP)** | Checks it (see below). Use this for Splatrail exports and for RealityScan aligned in RealityScan and exported as *COLMAP text*. |

**Check** covers: the `images/` folder and `sparse/0` model exist, every registered image is on disk,
how many images got a pose, NaN poses, duplicate positions, several cameras, missing seed points,
and per-image sharpness (variance of the Laplacian relative to the set's median) plus odd image sizes.
**Remove flagged** drops blurry images from `images.txt` (backup `images.txt.bak`) and moves the files
to `images_rejected/`. After a run or check that passes, the dataset is loaded into LichtFeld automatically (once).

Settings (paths, fps, options) are remembered in `%USERPROFILE%\.lichtfeld\splatrail_prep.json` as you
change them. Tools are found automatically: on `PATH`, in the paths you already picked in SplatReady,
and in unzipped release folders in Downloads, Desktop, Documents, your home folder, `C:\`,
`C:\Tools` and `C:\Program Files` (for example `Downloads\colmap-x64-windows-cuda\bin\colmap.exe` or
`C:\OpenOSV\cli\osvtool.exe`). A path you pick with Browse is kept as long as the file exists.

## Alignment methods

Pick one in the **Alignment** dropdown. All three write the same thing, `output\colmap\undistorted\`
with `images\` and `sparse\0\` (COLMAP text), so the check and import work the same way.

| Method | What runs |
| --- | --- |
| **GLOMAP** (default) | COLMAP SIFT features (on the GPU in the CUDA build), matching, then GLOMAP global SfM. |
| **COLMAP** | The same features and matching, then COLMAP's classic incremental `mapper`. |
| **RealityScan** | RealityScan headless, exactly as SplatReady does it (see below). |

**GLOMAP** solves all camera rotations and positions at once instead of adding images one at a time,
which is usually 10x or more faster than the classic mapper with similar quality. Standalone GLOMAP
has been folded into COLMAP: since **COLMAP 4.0** it is the built-in `colmap global_mapper` command, and
the old `glomap.exe` repository is deprecated. So the plugin does this:

1. COLMAP 4.0 or newer (it asks `colmap help`): copies the database, runs `colmap view_graph_calibrator`
   on the copy (COLMAP's docs recommend it when there are no good focal length priors, which is the case
   for frames cut from video), then `colmap global_mapper`. No `glomap.exe` needed.
2. Older COLMAP: runs `glomap mapper --database_path ... --image_path ... --output_path ...` if
   **glomap.exe** is set or found (on `PATH`, `C:\glomap\bin`, `%USERPROFILE%\glomap\bin`, or a
   `glomap-x64-windows-*` folder in Downloads).
3. Neither: logs why and runs the classic mapper.

If the global mapper fails or builds no model, the classic mapper runs on the same features and matches,
so a failed GLOMAP run costs only the GLOMAP step.

**Matching.** *Auto* uses sequential matching for video and 360 frames and exhaustive for a photo folder.
Sequential matches each frame with its neighbours, which is far faster than exhaustive (every pair) on a
long video. With *Loop detection* on (COLMAP 4.0+), it also matches frames that come back to a place
seen earlier, using COLMAP's default vocabulary tree, which COLMAP downloads on first use. If that
fails, matching reruns without loop detection.

**Max frames** (normal video, default 500, 0 = no cap) drops extra frames evenly after extraction, so a
long clip at a high fps doesn't blow up the run. 360 video has its own **Frames per second** (default 1)
and **Max images** (default 2000), because every frame gives 12 images by default: whole frames are
dropped evenly so all views of one moment stay together. Neither cap touches a photo folder you point it at.

For speed on a CPU-bound PC: GLOMAP + sequential matching + a frame cap is the fast path. Get the
**CUDA** build of COLMAP 4.x from [github.com/colmap/colmap/releases](https://github.com/colmap/colmap/releases);
the panel warns if your COLMAP has no GPU support.

**RealityScan** follows SplatReady's `realityscan_processor.py`:
`RealityScan.exe -headless -newScene -addFolder <images> -set appIncSubdirs=false -align -selectMaximalComponent -exportRegistration <undistorted\sparse\0\registration.txt> -exportUndistortedImages <undistorted\images> -save <colmap\realityscan_project.rsproj> -quit`,
then the same fix-ups SplatReady does for RealityScan 2.0 and 2.1 output (moving nested
`sparse\0\sparse\0\*.txt` up, removing stray images and `registration.txt`). Install RealityScan from the
Epic Games Launcher; the panel looks in `C:\Program Files\Epic Games\RealityScan_2.1` and `_2.0`.
Differences from SplatReady: the old `undistorted` folder is cleared first so reruns don't mix; the run
stops with a clear message if RealityScan is already open (close it from the system tray first, since a
second copy hands the job to the open one and returns at once); after the launch it waits until no
RealityScan.exe is left running before reading the export; and an empty export is reported in plain words.
Masks from the 360 path are not passed to RealityScan.

## 360 video and Osmo 360 .osv

Set **Mode** to *360 video*, press **File** for one `.osv` or **Folder** for a folder of them (equirect
`.mp4` exports from DJI Studio work too, and can be mixed in), pick an output folder, and press
**Run Pipeline**. The settings below are under *Advanced*.

1. **Stitch.** Each `.osv` goes through OpenOSV's command-line tool:
   `osvtool render CLIP.OSV --all --mode equirect --color 709 --stab off --crf 16 --no-audio --out output\stitched\CLIP_360.mp4`.
   That is the same engine as the OpenOSV Premiere/Resolve plug-ins, at the clip's native size.
   A clip already stitched in `output\stitched` is reused, so changing later settings doesn't
   re-stitch. Delete the file to force it. Anything in **Extra osvtool args** is added to the end
   (for example `--codec libx265` if NVENC fails, or `--range 0-599` to try the first 10 seconds).
2. **Cut flat views.** FFmpeg samples the equirect video at the fps you choose and writes square
   pinhole views (90 degrees, 1600 px) to `output\views\images`: *Views around* the horizon (default 6)
   and, with *Also look up and down* on (default), *Views up* and *Views down* (3 each, 50 degrees above
   and below the horizon). Views around only reach about 40 degrees up and down at the seams between
   them, so without the extra rings the sky and the floor are never seen. The 6 + 3 + 3 layout was
   checked by sampling the sphere: no gaps outside the masked areas, and every view shares at least
   about 31% of its area with its nearest neighbour. The up and down rings point at yaw 0, 120 and -120,
   so none faces the operator. Numbering: around from `_v0`, then up, then down (`_v9` is the first
   down view). 12 views per frame doubles the images, so 360 defaults to 1 fps.
3. **Mask.** With *Mask operator and pole* on, `output\views\masks\<image>.jpg.png` hides the sector
   behind the camera (*Operator yaw*, default 180) and everything more than *Mask below horizon* degrees
   below the horizon (default 65, which keeps most of the floor; settings saved with the old default of
   40 are moved to 65).
   COLMAP ignores features there, and the masks are copied next to the aligned images, where
   LichtFeld's loader finds them (turn masks on in the training settings to use them).
4. **Align.** With GLOMAP or COLMAP, the exact pinhole intrinsics of the views are given and kept
   fixed (`view_graph_calibrator` is skipped since the intrinsics are known). Use sequential matching
   unless you have only a few hundred images. Untick *Align* to stop after step 3 and align
   `output\views\images` yourself.

Stabilisation is off by default so you and the pole stay in the same place in every frame, which is what
the fixed masks assume. `horizon` levels the views and works too if you mask more generously.

### Getting OpenOSV's osvtool

Download the Windows release zip from [github.com/Kemerd/OpenOSV/releases](https://github.com/Kemerd/OpenOSV/releases)
and unzip it somewhere permanent, such as `C:\OpenOSV`. The tool is `cli\osvtool.exe` inside it. The
panel looks on `PATH`, in `C:\OpenOSV\cli`, and in `OpenOSV*` (or any `*\cli\osvtool.exe`) folders in
Downloads, Desktop, your home folder and `C:\`; otherwise press **Browse** next to it under
*Advanced > Tool paths*. It needs FFmpeg and the Visual C++ 2015-2022
Redistributable (x64), which Premiere and Resolve already install. If it's missing, `.osv` runs stop
with a message saying where to get it; equirect `.mp4` input still works.

## Requirements for the align step

- [COLMAP](https://colmap.github.io/) 4.0 or newer, CUDA build (`colmap.exe` on PATH, found automatically, or picked under *Tool paths*).
  This also gives you GLOMAP. Older COLMAP works with the classic mapper, or with a separate `glomap.exe`.
- RealityScan, only for the RealityScan method
- FFmpeg on PATH, for video and 360 (`winget install Gyan.FFmpeg`)
- OpenOSV's `osvtool.exe`, for `.osv` only (see above)

## Tests

The core logic has no LichtFeld dependency and is tested with plain Python:

```
pip install Pillow
python tests/test_core.py
python tests/test_osv360.py   # needs ffmpeg on PATH; osvtool and colmap are faked
python tests/test_align.py    # colmap, glomap and RealityScan are faked
python tests/test_panel.py    # the panel with a fake lichtfeld module, tool detection, dialogs
python tests/test_installer.py  # asset picking, download, unzip (no network)
python tests/test_eta.py      # time-left estimate from COLMAP / osvtool progress lines
# test_panel.py also runs real worker processes: a check job, a cancelled align, a killed worker
```

`test_panel.py` checks the panel's logic (which widgets each mode draws and in what order, that the
advanced sections start collapsed, Browse and Run, settings saving), not how it looks.

## Not tested yet

Written against the LichtFeld plugin docs without being run inside LichtFeld Studio, so expect to fix
small things on first load. Specifically unverified: how the panel looks and behaves in LichtFeld (the
widget calls are copied from SplatReady's panel: `collapsing_header`, `button` with a size,
`begin_child` log box, `open_folder_dialog`, `input_text` + `same_line` + `small_button` rows, `open_video_file_dialog` and its PowerShell file dialog for
`.exe` and `.osv`), whether `open_folder_dialog` accepts `start_dir` on your LichtFeld version (it
falls back to title only), the Install downloads on a real Windows PC (asset picking is tested against the real asset names; the zips' inside layout is not checked, the exe is searched for after unzipping), `lf.load_file(..., is_dataset=True)` on the output, the COLMAP
command line against your install, and the Splatrail phone export loading in this flow.

The alignment methods are untested against real tools. The GLOMAP path's commands and flags
(`view_graph_calibrator`, `global_mapper`, `GlobalMapper.ba_refine_*`, `SequentialMatching.loop_detection`)
are checked against the COLMAP 4.0.0 and 4.2.1 source, and the standalone `glomap mapper` flags against
GLOMAP 1.2.0's source, but none has been run here, and the tests use fake executables. Whether
`glomap.exe` 1.2.0 can read a database written by your COLMAP 3.x version is unverified. The RealityScan
command is copied from SplatReady, not run.

The 360 / `.osv` path is also untested on Windows and with a real `.osv`: the `osvtool render` command
is taken from OpenOSV's README and source, not run; the view cutting and mask filters are tested with
FFmpeg on synthetic video on Linux; the COLMAP options (PINHOLE intrinsics, `mask_path`, fixed focal) are
checked against COLMAP's source but not run on real views. The default operator yaw assumes you hold
the camera with a lens facing forward and stand behind it; adjust it if the mask is in the wrong place.
