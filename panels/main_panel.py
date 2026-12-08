"""Splatrail Prep panel: Source -> Check -> Align -> Import, all in one tab."""
from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path

import lichtfeld as lf

from ..core import colmap_model as cm
from ..core import osv360 as osv
from ..core import pipeline as pl
from ..core import quality as q

SETTINGS = Path.home() / ".lichtfeld" / "splatrail_prep.json"
SOURCES = ["Splatrail / COLMAP dataset (already aligned)", "Video file or folder", "Folder of photos",
           "360 video: Osmo 360 .osv (OpenOSV) or equirect .mp4"]
OSV360 = 3
METHODS = ["GLOMAP (global, fastest)", "COLMAP (incremental, classic)", "RealityScan (headless)"]
GLOMAP, COLMAP, REALITYSCAN = 0, 1, 2
MATCHING = ["Auto (sequential for video, exhaustive for photos)", "Sequential (video frames)",
            "Exhaustive (any photos, slow)"]
GREEN, AMBER, RED, GREY = (0.4, 0.85, 0.5, 1), (0.95, 0.75, 0.3, 1), (0.95, 0.4, 0.4, 1), (0.7, 0.7, 0.7, 1)
COLORS = {"error": RED, "warn": AMBER, "info": GREY}


class MainPanel(lf.ui.Panel):
    id = "splatrail_prep.main_panel"
    label = "Splatrail Prep"
    space = lf.ui.PanelSpace.MAIN_PANEL_TAB
    order = 210
    update_policy = "interval"
    update_interval_ms = 250

    def __init__(self):
        self.s = {"source_kind": 0, "source": "", "output": "", "fps": 2.0, "colmap": "", "ffmpeg": "",
                  "fisheye": False, "single_camera": True, "threshold": 0.4,
                  # alignment
                  "method": GLOMAP, "glomap": "", "realityscan": "", "matching": 0, "loop_detection": True,
                  "max_frames": 500,
                  # 360 / .osv
                  "osvtool": "", "osv_stab": 0, "osv_extra": "", "views": 6, "view_fov": 90.0, "view_pitch": 0.0,
                  "view_size": 1600, "drop_views": "", "mask": True, "op_yaw": 180.0, "op_width": 70.0,
                  "nadir": 40.0, "align360": True}
        try:
            self.s.update(json.loads(SETTINGS.read_text()))
        except Exception:
            pass
        self.s["colmap"] = self.s["colmap"] or pl.find_colmap()
        self.s["ffmpeg"] = self.s["ffmpeg"] or pl.find_ffmpeg()
        self.s["osvtool"] = self.s["osvtool"] or osv.find_osvtool()
        self.s["glomap"] = self.s["glomap"] or pl.find_glomap()
        self.s["realityscan"] = self.s["realityscan"] or pl.find_realityscan()
        self._colmap_probe: tuple[str, pl.ColmapInfo | None] = ("", None)
        self._lock = threading.Lock()
        self._log: list[str] = []
        self._status, self._progress, self._busy = "Idle", 0.0, False
        self._runner: pl.Runner | None = None
        self._info: cm.DatasetInfo | None = None
        self._scores: list[q.ImageScore] = []
        self._dataset: Path | None = None

    # ---- helpers -------------------------------------------------------------------------
    def _save(self):
        try:
            SETTINGS.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS.write_text(json.dumps(self.s, indent=1))
        except Exception:
            pass

    def log(self, msg: str):
        with self._lock:
            self._log.append(msg)
            self._log = self._log[-200:]

    def _set(self, status=None, progress=None):
        if status is not None:
            self._status = status
        if progress is not None:
            self._progress = progress

    def _start(self, fn):
        if self._busy:
            return
        self._busy = True
        self._runner = pl.Runner(self.log)

        def run():
            try:
                fn(self._runner)
                self._set("Done", 1.0)
            except pl.Cancelled:
                self._set("Cancelled")
            except Exception as e:
                self.log(f"ERROR: {e}")
                self._set(f"Failed: {e}")
            finally:
                self._busy = False

        threading.Thread(target=run, daemon=True).start()

    def _dataset_root(self) -> Path | None:
        if self.s["source_kind"] == 0 and self.s["source"]:
            return Path(self.s["source"])
        return self._dataset

    def _probe_colmap(self):
        """Ask colmap.exe its version in the background, so the panel can say whether GLOMAP is built in."""
        path = self.s["colmap"]
        if path == self._colmap_probe[0]:
            return
        self._colmap_probe = (path, None)

        def run():
            info = pl.colmap_info(path)
            if self._colmap_probe[0] == path:
                self._colmap_probe = (path, info)

        threading.Thread(target=run, daemon=True).start()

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
            raise RuntimeError("COLMAP not found. Set colmap.exe (CUDA build from github.com/colmap/colmap/releases). "
                               "GLOMAP also runs through COLMAP 4.0+.")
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
        return osv.ViewSpec(views=int(s["views"]), fov=float(s["view_fov"]), pitch=float(s["view_pitch"]),
                            size=int(s["view_size"]), drop=s["drop_views"])

    def _job_360(self, r, out: Path):
        """.osv -> OpenOSV equirect .mp4 (skipped for equirect video) -> pinhole views (+ masks) -> COLMAP -> check."""
        s = self.s
        if not s["ffmpeg"]:
            raise RuntimeError("FFmpeg not found. Set the ffmpeg.exe path (winget install Gyan.FFmpeg).")
        clips = osv.inputs_360(Path(s["source"]))
        if not clips:
            raise RuntimeError("No .osv or video files in that folder.")
        if any(osv.is_osv(c) for c in clips):
            osv.check_osvtool(s["osvtool"])
        spec = self._view_spec()
        keep = spec.kept()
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
            self.log("Align them yourself, export COLMAP text, then load it with the first source type.")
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
                raise RuntimeError("FFmpeg not found. Set its path.")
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

    def _import(self):
        root = self._dataset_root()
        if not root:
            return
        path = str(root)
        lf.ui.schedule_on_ui_thread(lambda: lf.load_file(path, is_dataset=True))
        self.log(f"Importing {path}")

    # ---- UI -------------------------------------------------------------------------------
    def draw(self, ui):
        s = self.s
        busy = self._busy
        ui.heading("Splatrail Prep")
        ui.text_disabled("Get a dataset ready for training: source, align, quality check, import.")
        ui.separator()

        # 1. Source
        ui.label("1. Source")
        ch, s["source_kind"] = ui.combo("Type", s["source_kind"], SOURCES)
        kind = s["source_kind"]
        file_mode = kind == 1
        ch2, s["source"] = ui.path_input("Input", s["source"], folder_mode=True, dialog_title="Select input folder")
        if kind == 1:
            if ui.small_button("Pick a video file..."):
                v = lf.ui.open_video_file_dialog()
                if v:
                    s["source"] = v
            _, s["fps"] = ui.slider_float("Frames per second", s["fps"], 0.2, 10.0)
            ui.text_disabled("Walking video: 1-3 fps. Fast drone: 0.5-1.")
        if kind == OSV360:
            if ui.small_button("Pick one .osv or video file..."):
                pick = getattr(lf.ui, "open_file_dialog", None) or lf.ui.open_video_file_dialog
                v = pick()
                if v:
                    s["source"] = v
            ui.text_disabled("Or set Input to a folder: every .osv / .mp4 in it is used.")
            _, s["fps"] = ui.slider_float("Frames per second", s["fps"], 0.2, 5.0)
            ui.text_disabled("Each frame gives several views. Walking: 0.5-1.5 fps.")
        if kind in (1, 2, OSV360):
            _, s["output"] = ui.path_input("Output folder", s["output"], folder_mode=True)

        if kind == OSV360:
            self._draw_360(ui)

        # 2. Align
        if kind in (1, 2) or (kind == OSV360 and s["align360"]):
            ui.separator()
            ui.label("2. Align")
            if kind == 1:
                _, s["ffmpeg"] = ui.path_input("ffmpeg.exe", s["ffmpeg"], folder_mode=False)
            if kind in (1, OSV360):
                _, s["max_frames"] = ui.slider_int("Max frames (0 = no cap)", int(s["max_frames"]), 0, 2000)
                ui.text_disabled("Extra frames are dropped evenly after extraction. 300-600 is plenty for most scenes.")
            _, s["method"] = ui.combo("Method", s["method"], METHODS)
            if s["method"] == REALITYSCAN:
                self._draw_realityscan(ui)
            else:
                self._draw_colmap(ui, kind)

        # 3. Check
        ui.separator()
        ui.label("3. Quality check")
        _, s["threshold"] = ui.slider_float("Blur sensitivity", s["threshold"], 0.1, 0.8)
        ui.text_disabled("Flags images sharper-than-this fraction of the median. Higher flags more.")

        ui.separator()
        ui.begin_disabled(busy)
        if kind == 0:
            if ui.button_styled("Check dataset", "primary"):
                self._save()
                self._start(self._job_check)
        else:
            if ui.button_styled("Prepare dataset (extract, align, check)", "primary"):
                self._save()
                self._start(self._job_prepare)
        ui.end_disabled()
        if busy:
            ui.same_line()
            if ui.button_styled("Cancel", "error") and self._runner:
                self._runner.cancel()

        ui.progress_bar(self._progress, self._status)
        self._draw_report(ui, busy)

        if self._info and self._info.ok:
            ui.separator()
            if ui.button_styled("Import into LichtFeld", "success"):
                self._import()

        if ui.collapsing_header("Log"):
            with self._lock:
                lines = self._log[-40:]
            for line in lines:
                ui.text_wrapped(line)

    def _draw_colmap(self, ui, kind):
        s = self.s
        _, s["colmap"] = ui.path_input("colmap.exe", s["colmap"], folder_mode=False)
        self._probe_colmap()
        info = self._colmap_probe[1]
        if not s["colmap"]:
            ui.text_colored("colmap.exe not found: get the CUDA build from github.com/colmap/colmap/releases.", RED)
        elif info and info.gpu is False:
            ui.text_colored(info.describe() + ". Use the CUDA build for GPU SIFT.", AMBER)
        if s["method"] == GLOMAP:
            if info and info.has_global_mapper:
                ui.text_colored(f"{info.describe()}: GLOMAP is built in (global_mapper). glomap.exe not needed.", GREEN)
            elif info and info.version:
                ui.text_colored(f"{info.describe()} has no built-in GLOMAP (needs 4.0+). Update COLMAP, or set "
                                "glomap.exe below. Without either, the classic mapper runs.", AMBER)
            if not (info and info.has_global_mapper):
                _, s["glomap"] = ui.path_input("glomap.exe (only for COLMAP 3.x)", s["glomap"], folder_mode=False)
            ui.text_disabled("Global SfM: one solve for all cameras instead of adding them one by one. Usually "
                             "10x+ faster than classic. If it fails, the classic mapper runs on the same matches.")
        _, s["matching"] = ui.combo("Matching", s["matching"], MATCHING)
        if self._matcher(kind in (1, OSV360)) == "sequential":
            _, s["loop_detection"] = ui.checkbox("Loop detection (COLMAP 4.0+)", s["loop_detection"])
            ui.text_disabled("Also matches frames that revisit an earlier spot. First run downloads a vocab tree.")
        if kind == OSV360:
            ui.text_disabled("Sequential is much faster for 360 (views x frames adds up). Exhaustive under ~500 images.")
        else:
            _, s["single_camera"] = ui.checkbox("One camera for all images", s["single_camera"])
            _, s["fisheye"] = ui.checkbox("Fisheye lens", s["fisheye"])

    def _draw_realityscan(self, ui):
        s = self.s
        _, s["realityscan"] = ui.path_input("RealityScan.exe", s["realityscan"], folder_mode=False)
        if not s["realityscan"]:
            ui.text_colored("RealityScan.exe not found: install RealityScan from the Epic Games Launcher "
                            "(default C:\\Program Files\\Epic Games\\RealityScan_2.0).", AMBER)
        ui.text_disabled("Runs RealityScan headless like SplatReady: align, keep the largest component, export "
                         "registration and undistorted images into output\\colmap\\undistorted.")

    def _draw_360(self, ui):
        s = self.s
        ui.separator()
        ui.label("360 stitching (OpenOSV, for .osv only)")
        _, s["osvtool"] = ui.path_input("osvtool.exe", s["osvtool"], folder_mode=False)
        if not s["osvtool"]:
            ui.text_colored("osvtool.exe not found: get OpenOSV from github.com/Kemerd/OpenOSV/releases and "
                            "point this at cli\\osvtool.exe. Equirect .mp4 still works without it.", AMBER)
        _, s["ffmpeg"] = ui.path_input("ffmpeg.exe", s["ffmpeg"], folder_mode=False)
        _, s["osv_stab"] = ui.combo("Stabilisation", s["osv_stab"], osv.STAB_MODES)
        ui.text_disabled("off keeps you and the pole in the same spot, so the masks line up. Stitched videos are "
                         "kept in output\\stitched and reused next run.")
        _, s["osv_extra"] = ui.input_text("Extra osvtool args", s["osv_extra"])
        ui.separator()
        ui.label("Equirect to flat views")
        _, s["views"] = ui.slider_int("Views per frame", int(s["views"]), 3, 12)
        _, s["view_fov"] = ui.slider_float("View FOV (deg)", float(s["view_fov"]), 60.0, 120.0)
        _, s["view_pitch"] = ui.slider_float("View pitch (deg)", float(s["view_pitch"]), -30.0, 30.0)
        _, s["view_size"] = ui.slider_int("View size (px)", int(s["view_size"]), 800, 2400)
        _, s["drop_views"] = ui.input_text("Skip views (e.g. 3)", s["drop_views"])
        ui.text_disabled("View 0 looks at yaw 0, then evenly around. Skip the one that faces you if it's all you.")
        _, s["mask"] = ui.checkbox("Mask operator and pole", s["mask"])
        if s["mask"]:
            _, s["op_yaw"] = ui.slider_float("Operator yaw (deg)", float(s["op_yaw"]), -180.0, 180.0)
            _, s["op_width"] = ui.slider_float("Operator width (deg)", float(s["op_width"]), 20.0, 140.0)
            _, s["nadir"] = ui.slider_float("Mask below horizon (deg)", float(s["nadir"]), 10.0, 80.0)
        _, s["align360"] = ui.checkbox("Align (untick to stop at images)", s["align360"])

    def _draw_report(self, ui, busy):
        info = self._info
        if not info:
            return
        ui.separator()
        for i in info.issues:
            ui.text_colored(("[!] " if i.level == "error" else "") + i.text, COLORS[i.level])
        if info.ok and not info.issues:
            ui.text_colored("Dataset looks good.", GREEN)
        flagged = [x for x in self._scores if x.flagged]
        if self._scores:
            ui.label(q.summarise(self._scores))
            if flagged:
                if ui.collapsing_header(f"Flagged images ({len(flagged)})"):
                    for x in flagged[:60]:
                        ui.text_colored(f"{x.name}: {x.reason}", AMBER)
                ui.begin_disabled(busy or info.binary_model)
                if ui.button_styled(f"Remove {len(flagged)} flagged from dataset", "warning"):
                    self._start(self._job_prune)
                ui.end_disabled()
                ui.text_disabled("Edits images.txt (backup kept) and moves files to images_rejected/.")
            else:
                ui.text_colored("No blurry or odd-sized images.", GREEN)
