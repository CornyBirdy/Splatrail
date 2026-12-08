"""The pipeline jobs (extract, stitch, align, check, prune), free of any LichtFeld import.

They run in a separate Python process started by the panel (core/worker.py), the way SplatReady runs
its pipeline, so a crash or hang in the work can't take LichtFeld Studio down. The job code itself is
unchanged from when it lived in the panel.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable

from . import colmap_model as cm
from . import osv360 as osv
from . import pipeline as pl
from . import quality as q
from .tools import GLOMAP, OSV360, REALITYSCAN


class Jobs:
    def __init__(self, settings: dict, log: Callable[[str], None],
                 set_status: Callable[..., None], dataset: str | None = None):
        self.s = settings
        self.log = log
        self._set = set_status  # (status=None, progress=None)
        self._info: cm.DatasetInfo | None = None
        self._scores: list[q.ImageScore] = []
        self._dataset: Path | None = Path(dataset) if dataset else None

    def _dataset_root(self) -> Path | None:
        if self.s["source_kind"] == 0 and self.s["source"]:
            return Path(self.s["source"])
        return self._dataset

    def _matcher(self, video: bool) -> str:
        m = self.s["matching"]
        if m == 1:
            return "sequential"
        if m == 2:
            return "exhaustive"
        return "sequential" if video else "exhaustive"

    def _align(self, r, images: Path, out: Path, *, video: bool, p0: float, p1: float, **kw) -> Path:
        """Run the chosen alignment method. Output is always <out>/colmap/undistorted/{images,sparse/0}."""
        s = self.s
        n_img = len(cm.list_images(images))
        if n_img < 20:
            raise RuntimeError(f"Only {n_img} images, too few to align.")
        step = lambda j, t, label: self._set(label, p0 + (p1 - p0) * j / t)
        if s["method"] == REALITYSCAN:
            if kw.get("masks"):
                self.log("Note: RealityScan headless is not given the masks; they are only used by COLMAP/GLOMAP.")
            return pl.align_realityscan(r, s["realityscan"], images, out / "colmap", on_step=step)
        if not s["colmap"]:
            raise RuntimeError("COLMAP not found. Get the CUDA build from github.com/colmap/colmap/releases and pick "
                               "bin\\colmap.exe under Advanced > Tool paths. GLOMAP also runs through COLMAP 4.0+.")
        method = "glomap" if s["method"] == GLOMAP else "colmap"
        return pl.align_colmap(r, s["colmap"], images, out / "colmap", matcher=self._matcher(video),
                               method=method, glomap=s["glomap"], loop_detection=s["loop_detection"],
                               on_step=step, **kw)

    # ---- jobs (worker threads) -----------------------------------------------------------
    def _job_check(self, r):
        root = self._dataset_root()
        self._set("Inspecting dataset", 0.05)
        self._info = cm.inspect_dataset(root)
        self._scores = []
        if self._info.images_dir and self._info.image_files:
            self._set("Scoring sharpness", 0.1)
            names = self._info.registered or self._info.image_files
            names = [Path(n).name if (self._info.images_dir / Path(n).name).exists() else n for n in names]
            self._scores = q.score_images(self._info.images_dir, names,
                                          lambda f: self._set(progress=0.1 + 0.9 * f),
                                          self.s["threshold"])
        self.log(q.summarise(self._scores))

    def _job_prune(self, r):
        names = [x.name for x in self._scores if x.flagged]
        n = cm.prune_images(self._dataset_root(), names)
        self.log(f"Removed {n} images from the model; files moved to images_rejected/. images.txt.bak kept.")
        self._job_check(r)

    def _view_spec(self) -> osv.ViewSpec:
        s = self.s
        updown = bool(s.get("views_updown", True))
        return osv.ViewSpec(views=int(s["views"]), fov=float(s["view_fov"]), pitch=float(s["view_pitch"]),
                            size=int(s["view_size"]), drop=s["drop_views"],
                            up_views=int(s.get("up_views", 3)) if updown else 0,
                            up_pitch=float(s.get("up_pitch", 50.0)),
                            down_views=int(s.get("down_views", 3)) if updown else 0,
                            down_pitch=float(s.get("down_pitch", 50.0)))

    def _job_360(self, r, out: Path):
        """.osv -> OpenOSV equirect .mp4 (skipped for equirect video) -> pinhole views (+ masks) -> COLMAP -> check."""
        s = self.s
        if not s["ffmpeg"]:
            raise RuntimeError("FFmpeg not found. Run: winget install Gyan.FFmpeg, or pick ffmpeg.exe under Advanced > Tool paths.")
        clips = osv.inputs_360(Path(s["source"]))
        if not clips:
            raise RuntimeError("No .osv or video files in that folder.")
        if any(osv.is_osv(c) for c in clips):
            osv.check_osvtool(s["osvtool"])
        spec = self._view_spec()
        keep = spec.kept()
        fps = float(s.get("fps360", s["fps"]))
        if len(keep) > 8:
            self.log(f"{len(keep)} views per frame ({spec.describe()}): alignment takes longer than with "
                     "6 views. Lower the frames per second under Frames if it is too slow.")
        views = out / "views"
        images, masks = views / "images", views / "masks"
        for d in (images, masks):  # regenerated every run so old settings don't mix in
            if d.exists():
                shutil.rmtree(d)
        n = len(clips)
        for i, clip in enumerate(clips):
            video = clip
            if osv.is_osv(clip):
                self._set(f"Stitching {clip.name} with OpenOSV ({i + 1}/{n})", 0.02 + 0.4 * i / n)
                video = osv.stitch_osv(r, s["osvtool"], s["ffmpeg"], clip, out / "stitched" / f"{clip.stem}_360.mp4",
                                       stab=osv.STAB_MODES[s["osv_stab"]], extra_args=s["osv_extra"])
            self._set(f"Cutting views from {video.name} ({i + 1}/{n})", 0.02 + 0.4 * (i + 0.7) / n)
            prefix = f"{clip.stem}_" if n > 1 else ""
            k = osv.split_equirect(r, s["ffmpeg"], video, images, prefix, fps, spec)
            self.log(f"{clip.name}: {k} images ({len(keep)} views per frame: {spec.describe()})")
        max_images = int(s.get("max_images360", 0) or 0)
        if max_images:  # the 360 cap counts images; whole frames are dropped so views stay together
            pl.cap_frames(images, max(1, max_images // len(keep)), self.log)
        if s["mask"]:
            self._set("Writing operator masks", 0.43)
            m = osv.write_masks(r, s["ffmpeg"], images, masks, spec, operator_yaw=s["op_yaw"],
                                operator_width=s["op_width"], nadir_deg=s["nadir"])
            self.log(f"{m} masks written (white = keep) to {masks}")
        if not s["align360"]:
            self._info, self._scores, self._dataset = None, [], None
            self.log(f"Images ready: {images}" + (f" (masks: {masks})" if s["mask"] else ""))
            self.log("Align them yourself, export COLMAP text, then check it with the Already aligned dataset mode.")
            return
        f = spec.focal()
        self._dataset = self._align(
            r, images, out, video=True, p0=0.45, p1=0.95, fisheye=False, single_camera=True,
            pinhole_params=(f, f, spec.size / 2, spec.size / 2),
            masks=masks if s["mask"] else None, seq_overlap=5 * len(keep))
        self._job_check(r)

    def _job_prepare(self, r):
        """Frames (if video) -> COLMAP (if not aligned) -> check."""
        out = Path(self.s["output"])
        kind = self.s["source_kind"]
        if not self.s["output"]:
            raise RuntimeError("Set an output folder.")
        if kind == OSV360:
            return self._job_360(r, out)
        images = Path(self.s["source"])
        if kind == 1:
            if not self.s["ffmpeg"]:
                raise RuntimeError("FFmpeg not found. Run: winget install Gyan.FFmpeg, or pick ffmpeg.exe under Advanced > Tool paths.")
            self._set("Extracting frames", 0.02)
            images = out / "frames"
            if images.exists():  # old frames from a run at another fps must not mix in
                shutil.rmtree(images)
            n = pl.extract_frames(r, self.s["ffmpeg"], Path(self.s["source"]), images, self.s["fps"])
            self.log(f"{n} frames extracted")
            if self.s["max_frames"]:
                pl.cap_frames(images, int(self.s["max_frames"]), self.log)
        if kind in (1, 2):
            self._dataset = self._align(r, images, out, video=kind == 1, p0=0.1, p1=0.95,
                                        fisheye=self.s["fisheye"], single_camera=self.s["single_camera"])
        self._job_check(r)

