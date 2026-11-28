# Osmo 360 → splat-ready images

Turns an Osmo 360 equirectangular video into flat (pinhole) JPEG views for RealityScan or LichtFeld Studio. Images only, no poses; let RealityScan do the alignment.

## Use
1. Export the clip from DJI Studio as a normal equirectangular **.mp4** (the raw .osv is dual-fisheye and won't work).
2. Install ffmpeg once: `winget install Gyan.FFmpeg` (or drop `ffmpeg.exe` next to the .bat).
3. Double-click `prep_osmo360.bat` and pick the clip, or drag the clip onto the .bat.

Output lands next to the clip in `<clip>_splat\images`. Defaults: a frame every 0.75 s, 6 views at 90° FOV, 1600×1600 JPEG.

## Options (add after the clip path, from a terminal)
`prep_osmo360.bat clip.mp4 -Views 8 -Interval 0.5 -Pitch 15 -Mask`

| Option | Default | Notes |
|---|---|---|
| `-Interval` | 0.75 | Seconds between frames. Walking pace: 0.5–1. |
| `-Views` | 6 | 6–8 views per frame, evenly spaced around the horizon. |
| `-Fov` | 90 | Per-view field of view; 90 gives overlap between neighbours. |
| `-Pitch` | 0 | Tilt views up. +15 keeps most of a selfie pole/your hands out of shot. |
| `-Size` | 1600 | Square size. 1280 saves space. |
| `-Quality` | 3 | JPEG 2 (best) to 6 (smallest). |
| `-DropViews` | none | e.g. `-DropViews 3` skips the view that faces you. View 0 looks at yaw 0, then clockwise. |
| `-Mask` | off | Writes `masks\<image>.png` (white = keep) hiding the operator sector and the nadir/pole band. |
| `-OperatorYaw` / `-OperatorWidth` / `-NadirDeg` | 180 / 70 / 40 | Where you stand in the equirect, how wide the mask is, and how far below the horizon to mask. |

## Keeping it lean
One decode pass, JPEG output only, no intermediate frames. At defaults expect roughly 1 GB per 10 minutes of walking footage. For less, use `-Interval 1`, `-Size 1280`, `-Quality 5`, or `-DropViews` for the operator's view.

## Notes
- Masks are identical for every frame because the operator is fixed relative to the camera. If you aren't directly behind the lens, adjust `-OperatorYaw`.
- Mask naming (`<image>.png`) suits LichtFeld Studio's masks folder; check what RealityScan expects in your version.
- The ffmpeg filter graphs were tested on synthetic clips on Linux. The PowerShell/.bat wrapper has not been run on Windows yet, and the size estimate is a rough guess.
