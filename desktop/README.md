# Splatrail Desktop

One Windows window: drop in a video, an Osmo 360 `.osv` clip, a folder of photos, a Splatrail phone export or a
COLMAP dataset, press **Run**, and get a Gaussian splat you can look at in the same window.

No LichtFeld Studio. Splatrail owns the window, the alignment step, the checks and the viewer; the heavy work is
done by separate programs:

| Step | Tool | How Splatrail gets it |
| --- | --- | --- |
| Frames from video | FFmpeg | downloaded on the first Run that needs it |
| Stitch Osmo 360 `.osv` | OpenOSV `osvtool` | downloaded on the first `.osv` Run |
| Alignment | COLMAP 4.x `global_mapper` (GLOMAP), classic COLMAP, or RealityScan | COLMAP downloaded on the first Run; RealityScan from the Epic launcher |
| Training | Brush v0.3.0 (Apache-2.0), headless | inside the portable zip |
| Viewer | Spark 2.4 + three.js (MIT) in a Qt web view | inside the portable zip |

Downloads go to `%LOCALAPPDATA%\Splatrail\tools`. Tools the Splatrail Prep LichtFeld plugin already downloaded
(`~\.lichtfeld\splatrail_prep_tools`), and tools on PATH, are reused.

## Starting it

**Portable zip (recommended):** download `Splatrail-<version>-windows-x64.zip` from the
[`desktop-dev` test build](https://github.com/CornyBirdy/Splatrail/releases/tag/desktop-dev) (or a `desktop-v*`
release), unzip anywhere, double-click **Splatrail.exe**. Nothing to install.

**Updating:** when a newer build is on GitHub the window shows **Update and restart** at the top (it checks on
start; Advanced > Updates has *Check for updates*). It downloads the zip into `_update` next to Splatrail.exe,
checks its sha256, and after Splatrail closes a small PowerShell script swaps the files, keeps the old version in
`_update\previous` (*Go back to the previous version* swaps it back) and starts the new one. Settings and the
downloaded tools in `%LOCALAPPDATA%\Splatrail` are not touched. From a git checkout, *Check for updates* runs
`git pull --ff-only` instead. The update follows the `desktop-dev` build, which the workflow republishes on every
push.

**From source:** double-click **`Start Splatrail.bat`** in this folder. The first start makes a private Python
environment in `%LOCALAPPDATA%\Splatrail\venv` (it offers to install Python 3.12 with winget if there is none);
later starts open the window straight away. Brush is downloaded on the first Run instead of being bundled.

## Using it

1. Drop a file or folder on the window (or use File... / Folder...). The input type is guessed: `.osv` and files
   named like `*360*` are 360 video, a `.zip` or a folder with `splatrail.json` is a phone capture, a folder with
   `images/` and `sparse/` is a dataset.
2. The output folder defaults to `<input>_splatrail` next to the input. Pick a quality: Preview (7,000 steps),
   Standard (30,000) or High (50,000 steps, 2560 px).
3. Press **Run**. The first Run asks once before downloading tools.
4. The alignment box shows how many frames aligned, which ones didn't, and whether the scene split into pieces.
   Below 30% (Advanced > Alignment > Stop below) the run stops before training and offers retries: more overlap +
   loop detection, matching every pair, or the classic COLMAP mapper, all reusing the frames already extracted.
   **Train anyway** trains on what did align.
5. Training shows in the viewer: Brush writes a `.ply` about 15 times per run and the viewer reloads each one.
   The finished splat is `<output>\<name>.ply`. **Open in Brush** opens it in Brush's own viewer.
6. **Copy log** puts the whole run log on the clipboard for a bug report. Each run also writes
   `<output>\splatrail_run.log`.

Phone captures (from the Android app) have three modes under Advanced > Alignment > Phone poses: refine the ARCore
poses with COLMAP (default: triangulate from the phone poses, then bundle-adjust; falls back to the phone poses if
it fails), use them as they are, or ignore them and align from scratch.

Two GPUs: Advanced > Training > GPU. Auto gives COLMAP the NVIDIA card with the most memory and leaves Brush on its
default; picking a card sets `CUDA_VISIBLE_DEVICES` for COLMAP and `CUBECL_WGPU_DEFAULT_DEVICE=DiscreteGpu(N)` for
Brush (wgpu's numbering usually matches nvidia-smi's, but check the log).

## Layout

```
splatrail_app.py        entry point; --worker <dir> runs a job, --selftest <file> checks a build
splatrail/ui.py         the window (PySide6)
splatrail/viewer/       viewer page; vendor/ is fetched by fetch_vendor.py
splatrail/viewer_server.py  local http server for the viewer (127.0.0.1 only)
splatrail/core/         no Qt: jobs, worker, alignment (from the LichtFeld plugin), brush.py, phone.py, gpu.py
packaging/              PyInstaller spec, build_windows.py (portable zip), icon, Brush smoke test
tests/                  pytest, headless, fake tools
```

Every job runs in a separate process (`Splatrail.exe --worker <job dir>`), which writes `log.txt`,
`progress.txt` and `result.json`; the window polls them. A crash in COLMAP, Brush or the job code becomes an error
message and never closes the window.

## Development

```
pip install -r requirements.txt pytest
python fetch_vendor.py
python -m pytest -q tests
python splatrail_app.py
```

The GitHub workflow `.github/workflows/desktop.yml` runs the tests on Linux, builds the zip on Windows,
self-tests the packaged exe there (imports, a job through `--worker`, the viewer page, `brush_app.exe --help`),
swaps copies of the packaged app with the real update script (`packaging/update_smoke.py`, including a swap that
fails half way and must put the old files back), tries a 300-step Brush training on the runner's software GPU,
and publishes the zip as the `desktop-dev`
pre-release.
