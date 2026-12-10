"""The work behind the Run button, run in a separate process (core/worker.py) so a crash in a tool or in this
code can never close the window.

run:   download missing tools -> frames / 360 views / phone capture -> alignment -> check and report -> Brush
train: Brush on the dataset an earlier run (or the user) aligned
check, prune: the dataset check and removing blurry images, as in the LichtFeld plugin

Most of this is the Splatrail Prep plugin's job code, unchanged where it could be.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable

from . import brush as br
from . import colmap_model as cm
from . import gpu as gp
from . import installer
from . import osv360 as osv
from . import phone as ph
from . import pipeline as pl
from . import quality as q
from . import tools as tl
from .tools import DATASET, GLOMAP, OSV360, PHONE, REALITYSCAN, VIDEO

DEFAULTS = {
    "source_kind": VIDEO, "source": "", "output": "", "name": "",
    # frames
    "fps": 2.0, "max_frames": 500, "fisheye": False, "single_camera": True,
    # alignment
    "method": GLOMAP, "matching": 0, "loop_detection": True, "seq_overlap": 0,
    "min_registered": 0.3, "train_anyway": False,
    # 360 / .osv
    "osv_stab": 0, "osv_extra": "", "osv_quality": 0, "views": 6, "view_fov": 90.0, "view_pitch": 0.0, "view_size": 1600,
    "drop_views": "", "mask": True, "op_yaw": 180.0, "op_width": 70.0, "nadir": 40.0, "align360": True,
    # phone capture
    "phone_mode": ph.REFINE,
    # training
    "train": True, "preset": 1, "steps": 0, "max_resolution": 0, "max_splats": 0, "brush_extra": "",
    "gpu": -1,
    # quality check
    "threshold": 0.4,
    # tools
    "auto_install": True, "colmap": "", "ffmpeg": "", "osvtool": "", "glomap": "", "realityscan": "", "brush": "",
}


class AlignmentPoor(RuntimeError):
    """Alignment kept too few frames to train on; the window shows the report and retry buttons."""


def alignment_report(info: cm.DatasetInfo | None, total_inputs: int, pieces: int = 1, limit: int = 300) -> dict:
    """Registered versus total frames and the frames that failed, for the report box."""
    if info is None:
        return {}
    total = max(total_inputs, len(info.image_files))
    reg_names = {Path(n).name for n in info.registered}
    failed = sorted(n for n in info.image_files if n not in reg_names)
    registered = len(reg_names)
    return {"total": total, "registered": registered, "fraction": registered / total if total else 0.0,
            "failed": failed[:limit], "failed_count": max(len(failed), total - registered),
            "points": info.points, "pieces": pieces,
            "issues": [[i.level, i.text] for i in info.issues]}


class Jobs:
    def __init__(self, settings: dict, log: Callable[[str], None],
                 set_status: Callable[..., None], dataset: str | None = None, reuse_images: bool = False):
        self.s = dict(DEFAULTS)
        self.s.update(settings)
        self.log = log
        self._raw_set = set_status  # (status=None, progress=None)
        self._p0, self._p1 = 0.0, 1.0
        self._info: cm.DatasetInfo | None = None
        self._scores: list[q.ImageScore] = []
        self._dataset: Path | None = Path(dataset) if dataset else None
        self.reuse_images = reuse_images
        self.report: dict = {}
        self.splat: Path | None = None
        self.installed: dict[str, str] = {}
        self._inputs = 0  # images that went into alignment
        self._pieces = 1

    def _set(self, status=None, progress=None):
        if progress is not None:
            progress = self._p0 + (self._p1 - self._p0) * progress
        self._raw_set(status, progress)

    def _stage(self, p0: float, p1: float):
        self._p0, self._p1 = p0, p1

    def _dataset_root(self) -> Path | None:
        if self.s["source_kind"] == DATASET and self.s["source"]:
            return Path(self.s["source"])
        return self._dataset

    def _matcher(self, video: bool) -> str:
        m = self.s["matching"]
        if m == 1:
            return "sequential"
        if m == 2:
            return "exhaustive"
        return "sequential" if video else "exhaustive"

    # ---- tools ---------------------------------------------------------------------------------
    def needed(self) -> list[str]:
        s = self.s
        kind = int(s["source_kind"])
        return tl.needed_tools(kind, int(s["method"]), has_osv=kind == OSV360 and tl.input_has_osv(s["source"]),
                               align=bool(s["align360"]), train=bool(s["train"]), phone_mode=int(s["phone_mode"]))

    def _ensure_tools(self, r: pl.Runner):
        """Find each tool the run needs; download the ones Splatrail can install."""
        for key in self.needed():
            if tl.is_usable(self.s.get(key, "")):
                continue
            found = tl.detect(key)
            if found:
                self.s[key] = found
                self.installed[key] = found
                continue
            if key not in tl.INSTALLABLE or not self.s["auto_install"]:
                raise RuntimeError(tl.missing_text(key))
            if r.cancelled:
                raise pl.Cancelled()
            self._set(f"Downloading {installer.SOURCES[key].name} (first run only)", 0.0)
            path = installer.install(key, self.log, lambda f: self._set(progress=f), lambda: r.cancelled)
            self.s[key] = path
            self.installed[key] = path

    # ---- alignment -----------------------------------------------------------------------------
    def _align(self, r, images: Path, out: Path, *, video: bool, p0: float, p1: float, **kw) -> Path:
        """Run the chosen alignment method. Output is always <out>/colmap/undistorted/{images,sparse/0}."""
        s = self.s
        n_img = len(cm.list_images(images))
        self._inputs = n_img
        if n_img < 20:
            raise RuntimeError(f"Only {n_img} images, too few to align. Use a longer video or a higher frame rate.")
        step = lambda j, t, label: self._set(label, p0 + (p1 - p0) * j / t)
        if s["method"] == REALITYSCAN:
            if kw.get("masks"):
                self.log("Note: RealityScan headless is not given the masks; they are only used by COLMAP/GLOMAP.")
            return pl.align_realityscan(r, s["realityscan"], images, out / "colmap", on_step=step)
        if not s["colmap"]:
            raise RuntimeError("COLMAP not found. Press Run again to download it, or pick bin\\colmap.exe under "
                               "Advanced > Tools.")
        method = "glomap" if s["method"] == GLOMAP else "colmap"
        if s.get("seq_overlap") and "seq_overlap" not in kw:
            kw["seq_overlap"] = int(s["seq_overlap"])
        und = pl.align_colmap(r, s["colmap"], images, out / "colmap", matcher=self._matcher(video),
                              method=method, glomap=s["glomap"], loop_detection=s["loop_detection"],
                              on_step=step, **kw)
        sparse = out / "colmap" / "sparse"
        self._pieces = sum(1 for p in sparse.iterdir() if p.is_dir()) if sparse.is_dir() else 1
        if self._pieces > 1:
            self.log(f"Alignment split into {self._pieces} separate pieces; using the biggest. The camera lost "
                     "track between them: more overlap or loop detection usually joins them.")
        return und

    # ---- jobs ----------------------------------------------------------------------------------
    def _job_check(self, r):
        root = self._dataset_root()
        if root is None:
            raise RuntimeError("No dataset to check.")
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
        for i in self._info.issues:
            self.log(f"[{i.level}] {i.text}")
        self.report = alignment_report(self._info, self._inputs, self._pieces)

    def _job_prune(self, r):
        names = [x.name for x in self._scores if x.flagged]
        n = cm.prune_images(self._dataset_root(), names)
        self.log(f"Removed {n} images from the model; files moved to images_rejected/. images.txt.bak kept.")
        self._job_check(r)

    def _view_spec(self) -> osv.ViewSpec:
        s = self.s
        return osv.ViewSpec(views=int(s["views"]), fov=float(s["view_fov"]), pitch=float(s["view_pitch"]),
                            size=int(s["view_size"]), drop=s["drop_views"])

    def _job_360(self, r, out: Path):
        """.osv -> OpenOSV equirect .mp4 (skipped for equirect video) -> pinhole views (+ masks) -> COLMAP -> check."""
        s = self.s
        if not s["ffmpeg"]:
            raise RuntimeError("FFmpeg not found. Press Run again to download it, or pick ffmpeg.exe under "
                               "Advanced > Tools.")
        spec = self._view_spec()
        keep = spec.kept()
        views = out / "views"
        images, masks = views / "images", views / "masks"
        if self.reuse_images and images.is_dir() and cm.list_images(images):
            self.log(f"Reusing the {len(cm.list_images(images))} views cut last time.")
        else:
            clips = osv.inputs_360(Path(s["source"]))
            if not clips:
                raise RuntimeError("No .osv or video files in that folder.")
            if any(osv.is_osv(c) for c in clips):
                osv.check_osvtool(s["osvtool"])
            for d in (images, masks):  # regenerated every run so old settings don't mix in
                if d.exists():
                    shutil.rmtree(d)
            n = len(clips)
            for i, clip in enumerate(clips):
                video = clip
                if osv.is_osv(clip):
                    self._set(f"Stitching {clip.name} with OpenOSV ({i + 1}/{n})", 0.02 + 0.4 * i / n)
                    video = osv.stitch_osv(r, s["osvtool"], s["ffmpeg"], clip,
                                           out / "stitched" / f"{clip.stem}_360.mp4",
                                           stab=osv.STAB_MODES[s["osv_stab"]], extra_args=s["osv_extra"],
                                           quality=int(s["osv_quality"]), size=osv.equirect_size(spec))
                self._set(f"Cutting views from {video.name} ({i + 1}/{n})", 0.02 + 0.4 * (i + 0.7) / n)
                prefix = f"{clip.stem}_" if n > 1 else ""
                k = osv.split_equirect(r, s["ffmpeg"], video, images, prefix, s["fps"], spec)
                self.log(f"{clip.name}: {k} images ({len(keep)} views per frame)")
            if s["max_frames"]:
                pl.cap_frames(images, int(s["max_frames"]), self.log)
            if s["mask"]:
                self._set("Writing operator masks", 0.43)
                m = osv.write_masks(r, s["ffmpeg"], images, masks, spec, operator_yaw=s["op_yaw"],
                                    operator_width=s["op_width"], nadir_deg=s["nadir"])
                self.log(f"{m} masks written (white = keep) to {masks}")
        if not s["align360"]:
            self._info, self._scores, self._dataset = None, [], None
            self.log(f"Images ready: {images}" + (f" (masks: {masks})" if s["mask"] else ""))
            return
        f = spec.focal()
        overlap = int(s["seq_overlap"]) * len(keep) if s.get("seq_overlap") else 5 * len(keep)
        self._dataset = self._align(
            r, images, out, video=True, p0=0.45, p1=0.95, fisheye=False, single_camera=True,
            pinhole_params=(f, f, spec.size / 2, spec.size / 2),
            masks=masks if s["mask"] and masks.is_dir() else None, seq_overlap=overlap)
        self._job_check(r)

    def _job_phone(self, r, out: Path):
        s = self.s
        root = ph.unpack(Path(s["source"]), out, self.log)
        mode = int(s["phone_mode"])
        if mode == ph.SCRATCH:
            self._dataset = self._align(r, root / "images", out, video=True, p0=0.05, p1=0.95,
                                        fisheye=False, single_camera=self.s["single_camera"])
        elif mode == ph.REFINE:
            step = lambda j, t, label: self._set(label, 0.05 + 0.9 * j / t)
            try:
                self._dataset = ph.refine(r, s["colmap"], root, out / "colmap_refine", step,
                                          loop_detection=s["loop_detection"])
            except pl.Cancelled:
                raise
            except Exception as e:  # noqa: BLE001 - any failure: carry on with the phone's own poses
                self.log(f"Refining the phone poses failed ({e}). Training on the phone's poses as they are.")
                self._dataset = root
        else:
            self._dataset = root
        self._inputs = len(cm.list_images(root / "images"))
        self._job_check(r)

    def _job_prepare(self, r):
        """Frames (if video) -> alignment (if not aligned) -> check."""
        out = Path(self.s["output"])
        kind = int(self.s["source_kind"])
        if not self.s["output"]:
            raise RuntimeError("Pick an output folder.")
        out.mkdir(parents=True, exist_ok=True)
        if kind == OSV360:
            return self._job_360(r, out)
        if kind == PHONE:
            return self._job_phone(r, out)
        if kind == DATASET:
            self._dataset = Path(self.s["source"])
            self._inputs = 0
            return self._job_check(r)
        images = Path(self.s["source"])
        if kind == VIDEO:
            if not self.s["ffmpeg"]:
                raise RuntimeError("FFmpeg not found. Press Run again to download it, or pick ffmpeg.exe under "
                                   "Advanced > Tools.")
            images = out / "frames"
            if self.reuse_images and images.is_dir() and cm.list_images(images):
                self.log(f"Reusing the {len(cm.list_images(images))} frames extracted last time.")
            else:
                self._set("Extracting frames", 0.02)
                if images.exists():  # old frames from a run at another fps must not mix in
                    shutil.rmtree(images)
                n = pl.extract_frames(r, self.s["ffmpeg"], Path(self.s["source"]), images, self.s["fps"])
                self.log(f"{n} frames extracted")
                if self.s["max_frames"]:
                    pl.cap_frames(images, int(self.s["max_frames"]), self.log)
        self._dataset = self._align(r, images, out, video=kind == VIDEO, p0=0.1, p1=0.95,
                                    fisheye=self.s["fisheye"], single_camera=self.s["single_camera"])
        self._job_check(r)

    def _gate(self):
        """Stop before training when alignment clearly failed, unless the user said to train anyway."""
        rep = self.report
        if not rep or self.s["train_anyway"]:
            return
        if self._info is not None and not self._info.ok:
            errs = "; ".join(t for lvl, t in rep.get("issues", []) if lvl == "error")
            raise AlignmentPoor(f"The dataset has problems: {errs}")
        if rep.get("total") and rep["fraction"] < float(self.s["min_registered"]):
            raise AlignmentPoor(f"Only {rep['registered']} of {rep['total']} frames aligned "
                                f"({rep['fraction']:.0%}). Try one of the retry buttons, or tick "
                                "'Train anyway' to train on what did align.")

    def _train_settings(self) -> tuple[int, int]:
        s = self.s
        preset = br.PRESETS[max(0, min(int(s["preset"]), len(br.PRESETS) - 1))]
        return int(s["steps"]) or preset.steps, int(s["max_resolution"]) or preset.max_resolution

    def _job_train(self, r):
        root = self._dataset_root()
        if root is None:
            raise RuntimeError("Nothing to train: run alignment first, or pick an aligned dataset.")
        out = Path(self.s["output"] or root.parent / f"{root.name}_splat")
        steps, res = self._train_settings()
        name = self.s.get("name") or _default_name(self.s)
        self.splat = br.train(r, self.s["brush"], root, out, steps=steps, max_resolution=res, gpu=int(self.s["gpu"]),
                              max_splats=int(self.s["max_splats"]), extra=self.s["brush_extra"], name=name,
                              on_progress=lambda f, label: self._set(label, f), log=self.log)

    def _job_run(self, r):
        s = self.s
        if not s["output"]:
            raise RuntimeError("Pick an output folder.")
        r.env = gp.tool_env(int(s["gpu"]))
        self._log_gpu(r.env)
        self._ensure_tools(r)
        training = bool(s["train"]) and not (int(s["source_kind"]) == OSV360 and not s["align360"])
        self._stage(0.0, 0.45 if training else 1.0)
        self._job_prepare(r)
        rep = self.report
        if rep.get("total"):
            self.log(f"Alignment: {rep['registered']} of {rep['total']} frames ({rep['fraction']:.0%}), "
                     f"{rep['points']} points")
        if not training:
            return
        self._gate()
        self._stage(0.45, 1.0)
        self._job_train(r)

    def _log_gpu(self, env: dict):
        cuda = env.get("CUDA_VISIBLE_DEVICES")
        if cuda is None:
            return
        names = {str(g.index): g.name for g in gp.list_gpus()}
        self.log(f"GPU for COLMAP and OpenOSV (CUDA): {names.get(cuda, 'GPU ' + cuda)}"
                 + (f"; Brush: discrete GPU {env['CUBECL_WGPU_DEFAULT_DEVICE']}"
                    if env.get("CUBECL_WGPU_DEFAULT_DEVICE") else "; Brush: its default GPU"))

    def _job_train_only(self, r):
        r.env = gp.tool_env(int(self.s["gpu"]))
        if self.s["source_kind"] == DATASET:
            self._dataset = Path(self.s["source"])
        self.s["train"] = True
        for key in ("brush",):
            if not tl.is_usable(self.s.get(key, "")):
                self.s[key] = tl.detect(key)
                if not self.s[key]:
                    self._set(f"Downloading {installer.SOURCES[key].name} (first run only)", 0.0)
                    self.s[key] = installer.install(key, self.log, lambda f: self._set(progress=f),
                                                    lambda: r.cancelled)
                self.installed[key] = self.s[key]
        self._job_train(r)


def _default_name(s: dict) -> str:
    src = Path(s.get("source") or "splat")
    return (src.stem if src.suffix else src.name) or "splat"
