"""Splatrail Prep panel.

Main flow at the top (Mode, Input, Output, Alignment, Run, Log), like SplatReady's panel. Everything else
sits in collapsed sections underneath. Browse buttons use LichtFeld's own dialogs where it has one
(folders, video files) and SplatReady's PowerShell file dialog for .osv clips and .exe tools.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

import lichtfeld as lf

from ..core import colmap_model as cm
from ..core import dialogs
from ..core import eta
from ..core import installer as inst
from ..core import osv360 as osv
from ..core import pipeline as pl
from ..core import quality as q
from ..core import tools as tl
from ..core.tools import COLMAP, DATASET, GLOMAP, OSV360, PHOTOS, REALITYSCAN, VIDEO  # noqa: F401

SETTINGS = Path.home() / ".lichtfeld" / "splatrail_prep.json"
MATCHING = ["Auto (sequential for video, exhaustive for photos)", "Sequential (video frames)",
            "Exhaustive (any photos, slow)"]
INPUT_HINT = {
    OSV360: "Input: one .osv / 360 .mp4 (File), or a folder of them (Folder).",
    VIDEO: "Input: one video (File), or a folder of videos (Folder).",
    PHOTOS: "Input: a folder of photos.",
    DATASET: "Input: a dataset folder with images and sparse\\0.",
}
TOOL_KEYS = ["ffmpeg", "osvtool", "colmap", "glomap", "realityscan"]
GREEN, AMBER, RED, GREY = (0.4, 0.85, 0.5, 1), (0.95, 0.75, 0.3, 1), (0.95, 0.4, 0.4, 1), (0.7, 0.7, 0.7, 1)
COLORS = {"error": RED, "warn": AMBER, "info": GREY}
DEFAULTS = {"source_kind": OSV360, "source": "", "output": "", "fps": 2.0, "colmap": "", "ffmpeg": "",
            "fisheye": False, "single_camera": True, "threshold": 0.4,
            # alignment
            "method": GLOMAP, "glomap": "", "realityscan": "", "matching": 0, "loop_detection": True,
            "max_frames": 500,
            # 360 / .osv
            "osvtool": "", "osv_stab": 0, "osv_extra": "", "views": 6, "view_fov": 90.0, "view_pitch": 0.0,
            "view_size": 1600, "drop_views": "", "mask": True, "op_yaw": 180.0, "op_width": 70.0,
            "nadir": 40.0, "align360": True}


def load_settings(path: Path | None = None) -> dict:
    s = dict(DEFAULTS)
    try:
        s.update(json.loads((path or SETTINGS).read_text()))
    except Exception:
        pass
    if s.get("source_kind") not in tl.MODE_ORDER:
        s["source_kind"] = OSV360
    if s.get("method") not in (GLOMAP, COLMAP, REALITYSCAN):
        s["method"] = GLOMAP
    return s


class MainPanel(lf.ui.Panel):
    id = "splatrail_prep.main_panel"
    label = "Splatrail Prep"
    space = lf.ui.PanelSpace.MAIN_PANEL_TAB
    order = 210
    update_policy = "interval"
    update_interval_ms = 250

    def __init__(self):
        self.s = load_settings()
        self._saved = dict(self.s)
        self._saved_at = 0.0
        self._colmap_probe: tuple[str, pl.ColmapInfo | None] = ("", None)
        self._lock = threading.Lock()
        self._log: list[str] = []
        self._log_total = 0  # lines ever logged, to scroll the log box only when something new arrives
        self._log_seen = 0
        self._status, self._progress, self._busy = "Idle", 0.0, False
        self._runner: pl.Runner | None = None
        self._info: cm.DatasetInfo | None = None
        self._scores: list[q.ImageScore] = []
        self._dataset: Path | None = None
        self._problems: tuple[list[str], list[str]] = ([], [])
        self._problems_at = 0.0
        self._detecting = False
        self._eta: eta.Eta | None = None
        self._detect_tools()

    # ---- settings and tools ------------------------------------------------------------------
    def _save(self):
        try:
            SETTINGS.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS.write_text(json.dumps(self.s, indent=1))
            self._saved = dict(self.s)
            self._saved_at = time.monotonic()
        except Exception:
            pass

    def _autosave(self):
        """Remember paths and settings between sessions; at most once a second while sliders move."""
        if self.s != self._saved and time.monotonic() - self._saved_at > 1.0:
            self._save()

    def _detect_tools(self):
        """Find missing tools in the background (globbing install folders can take a moment).

        A saved or browsed path is kept while the file still exists."""
        if self._detecting:
            return
        self._detecting = True

        def run():
            try:
                for key in TOOL_KEYS:
                    self.s[key] = tl.resolve(self.s.get(key, ""), key)
            finally:
                self._detecting = False
                self._problems_at = 0.0

        threading.Thread(target=run, daemon=True).start()

    def _tool_paths(self) -> dict[str, str]:
        return {k: self.s.get(k, "") for k in TOOL_KEYS}

    def _run_problems(self) -> tuple[list[str], list[str]]:
        if time.monotonic() - self._problems_at > 1.0:
            self._problems = tl.run_problems(self.s, self._tool_paths())
            self._problems_at = time.monotonic()
        return self._problems

    # ---- dialogs ---------------------------------------------------------------------------
    @staticmethod
    def _start_dir(path: str) -> str:
        if not path:
            return ""
        return path if os.path.isdir(path) else os.path.dirname(path)

    @staticmethod
    def _pick_folder(title: str, current: str = "") -> str:
        start = MainPanel._start_dir(current)
        try:
            return lf.ui.open_folder_dialog(title=title, start_dir=start) or ""
        except TypeError:  # older LichtFeld: title only, as SplatReady calls it
            return lf.ui.open_folder_dialog(title=title) or ""

    @staticmethod
    def _pick_file(title: str, file_filter: str, current: str = "") -> str:
        start = MainPanel._start_dir(current)
        path = dialogs.browse_file(title, file_filter, start)
        if path is None:  # no PowerShell / zenity: use LichtFeld's own file picker
            fallback = getattr(lf.ui, "open_file_dialog", None)
            path = fallback(start) if fallback else ""
        return path or ""

    def _browse_input_file(self):
        if self.s["source_kind"] == VIDEO:
            path = lf.ui.open_video_file_dialog()
        else:
            path = self._pick_file("Select a .osv or 360 video", dialogs.VIDEO360_FILTER, self.s["source"])
        if path:
            self.s["source"] = path
            self._problems_at = 0.0

    def _browse_input_folder(self):
        titles = {OSV360: "Select folder of .osv / 360 videos", VIDEO: "Select folder of videos",
                  PHOTOS: "Select folder of photos", DATASET: "Select dataset folder"}
        path = self._pick_folder(titles[self.s["source_kind"]], self.s["source"])
        if path:
            self.s["source"] = path
            self._problems_at = 0.0

    def _browse_output(self):
        path = self._pick_folder("Select output folder", self.s["output"] or self._start_dir(self.s["source"]))
        if path:
            self.s["output"] = path
            self._problems_at = 0.0

    def _browse_tool(self, key: str):
        path = self._pick_file(f"Select {tl.TOOLS[key].label}", dialogs.EXE_FILTER, self.s.get(key, ""))
        if path:
            self.s[key] = path
            self._problems_at = 0.0

    def _install(self, key: str):
        """Download + unzip a tool on the worker thread, then use it. Progress and links go to the log."""
        def job(r):
            self._set(f"Installing {inst.SOURCES[key].name}", 0.0)
            path = inst.install(key, self.log, lambda f: self._set(progress=f), lambda: r.cancelled)
            self.s[key] = path
            self._colmap_probe = ("", None)
            self._problems_at = 0.0
            self._save()

        self._start(job)

    # ---- helpers -------------------------------------------------------------------------
    def log(self, msg: str):
        with self._lock:
            self._log.append(msg)
            self._log = self._log[-200:]
            self._log_total += 1
        if self._eta:
            self._eta.feed(msg)

    def _set(self, status=None, progress=None):
        if status is not None:
            self._status = status
            if self._eta and self._eta.finished_at is None:
                self._eta.set_step(status)
        if progress is not None:
            self._progress = progress

    def _start(self, fn):
        if self._busy:
            return
        self._busy = True
        self._runner = pl.Runner(self.log)
        self._eta = eta.Eta()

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
                self._eta.finish()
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
        return osv.ViewSpec(views=int(s["views"]), fov=float(s["view_fov"]), pitch=float(s["view_pitch"]),
                            size=int(s["view_size"]), drop=s["drop_views"])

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

    def _import(self):
        root = self._dataset_root()
        if not root:
            return
        path = str(root)
        lf.ui.schedule_on_ui_thread(lambda: lf.load_file(path, is_dataset=True))
        self.log(f"Importing {path}")

    # ---- UI: main flow ----------------------------------------------------------------------
    def draw(self, ui):
        s = self.s
        busy = self._busy
        scale = ui.get_dpi_scale()

        # Every main row uses LichtFeld's own setting-row layout: label in the left column, control
        # filling the rest, Browse buttons at the right end (the same layout as its path_input).
        idx = tl.MODE_ORDER.index(s["source_kind"])
        changed, idx = ui.combo("Mode##sp_mode", idx, [tl.MODE_LABELS[k] for k in tl.MODE_ORDER])
        if changed:
            s["source_kind"] = tl.MODE_ORDER[idx]
            self._problems_at = 0.0
        kind = s["source_kind"]

        changed, value = ui.input_text("Input##sp_in", s["source"])
        if changed:
            s["source"] = value.strip().strip('"')
            self._problems_at = 0.0
        if kind in (OSV360, VIDEO):
            ui.same_line()
            if ui.small_button("File##sp_in_file"):
                self._browse_input_file()
        ui.same_line()
        if ui.small_button(("Folder" if kind in (OSV360, VIDEO) else "Browse") + "##sp_in_folder"):
            self._browse_input_folder()

        if kind != DATASET:
            changed, value = ui.input_text("Output##sp_out", s["output"])
            if changed:
                s["output"] = value.strip().strip('"')
                self._problems_at = 0.0
            ui.same_line()
            if ui.small_button("Browse##sp_out_browse"):
                self._browse_output()
            _, s["method"] = ui.combo("Alignment##sp_method", s["method"], tl.METHOD_LABELS)
        ui.text_disabled(INPUT_HINT[kind])
        if kind == OSV360 and not s["align360"]:
            ui.text_disabled("Alignment is off: stops after cutting views (see Flat views and masks).")

        # Run
        ui.spacing()
        todo, missing = self._run_problems()
        for key in missing:
            ui.text_colored(tl.missing_text(key), AMBER)
            if key in inst.SOURCES:
                ui.begin_disabled(busy)
                if ui.button(f"Install {tl.TOOLS[key].short}##sp_inst_run_{key}", (-1, 0)):
                    self._install(key)
                ui.end_disabled()
        for line in todo:
            ui.text_disabled(line)
        if busy:
            ui.begin_disabled()
            ui.button("Running...##sp_run", (-1, 32 * scale))
            ui.end_disabled()
            if ui.button_styled("Cancel##sp_cancel", "error", (-1, 0)) and self._runner:
                self._runner.cancel()
        else:
            label = "Check Dataset" if kind == DATASET else "Run Pipeline"
            if ui.button_styled(f"{label}##sp_run", "primary", (-1, 32 * scale)):
                self._save()
                self._start(self._job_check if kind == DATASET else self._job_prepare)
        if busy or self._status != "Idle":
            ui.progress_bar(self._progress, self._status)
            if self._eta:
                for line in self._eta.lines():
                    ui.text_disabled(line)
        if not busy and self._info and self._info.ok:
            if ui.button_styled("Import into LichtFeld##sp_import", "success", (-1, 28 * scale)):
                self._import()

        # Log, right under Run
        if ui.collapsing_header("Log##sp_log", default_open=True):
            with self._lock:
                lines = self._log[-100:]
                total = self._log_total
            if lines:
                ui.begin_child("sp_log_scroll", (0, 200 * scale), border=True)
                for line in lines:
                    ui.text_wrapped(line)
                if total != self._log_seen:  # follow new output, but let the user scroll back otherwise
                    ui.set_scroll_here_y(1.0)
                    self._log_seen = total
                ui.end_child()
            else:
                ui.text_disabled("No log output yet.")

        if self._info and ui.collapsing_header("Check results##sp_results", default_open=True):
            self._draw_report(ui, busy)

        # Advanced: everything else, collapsed until needed.
        ui.spacing()
        ui.separator()
        ui.text_disabled("Advanced (the defaults are fine to start)")
        self._draw_advanced(ui, kind)
        self._autosave()

    # ---- UI: advanced sections -------------------------------------------------------------
    def _draw_advanced(self, ui, kind):
        s = self.s
        if kind in (VIDEO, OSV360) and ui.collapsing_header("Frames##sp_frames"):
            hi = 10.0 if kind == VIDEO else 5.0
            _, s["fps"] = ui.slider_float("Frames per second", float(s["fps"]), 0.2, hi)
            ui.text_disabled("Walking video: 1-3 fps. Fast drone: 0.5-1." if kind == VIDEO else
                             "Each frame gives several views. Walking: 0.5-1.5 fps.")
            _, s["max_frames"] = ui.slider_int("Max frames (0 = no cap)", int(s["max_frames"]), 0, 2000)
            ui.text_disabled("Extra frames are dropped evenly after extraction. 300-600 is plenty for most scenes.")

        if kind == OSV360:
            if ui.collapsing_header("360 stitching (.osv only)##sp_stitch"):
                _, s["osv_stab"] = ui.combo("Stabilisation", s["osv_stab"], osv.STAB_MODES)
                ui.text_disabled("off keeps you and the pole in the same spot, so the masks line up. Stitched "
                                 "videos are kept in output\\stitched and reused next run.")
                _, s["osv_extra"] = ui.input_text("Extra osvtool args", s["osv_extra"])
            if ui.collapsing_header("Flat views and masks##sp_views"):
                self._draw_views(ui)

        if kind != DATASET and ui.collapsing_header("Alignment settings##sp_align"):
            if s["method"] == REALITYSCAN:
                ui.text_disabled("Runs RealityScan headless like SplatReady: align, keep the largest component, "
                                 "export registration and undistorted images into output\\colmap\\undistorted.")
                if kind == OSV360 and s["mask"]:
                    ui.text_disabled("RealityScan is not given the operator masks; only COLMAP/GLOMAP use them.")
            else:
                self._draw_colmap(ui, kind)

        if ui.collapsing_header("Quality check##sp_quality"):
            _, s["threshold"] = ui.slider_float("Blur sensitivity", float(s["threshold"]), 0.1, 0.8)
            ui.text_disabled("Flags images sharper-than-this fraction of the median. Higher flags more.")

        if ui.collapsing_header("Tool paths##sp_tools"):
            self._draw_tools(ui, kind)

    def _draw_views(self, ui):
        s = self.s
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
        _, s["align360"] = ui.checkbox("Align after cutting views", s["align360"])
        ui.text_disabled("Untick to stop at images and masks, e.g. to align them in another tool.")

    def _draw_colmap(self, ui, kind):
        s = self.s
        self._probe_colmap()
        info = self._colmap_probe[1]
        if s["method"] == GLOMAP:
            ui.text_disabled("Global SfM: one solve for all cameras instead of adding them one by one. Usually "
                             "10x+ faster than classic. If it fails, the classic mapper runs on the same matches.")
            if info and info.version and not info.has_global_mapper:
                ui.text_colored(f"{info.describe()} has no built-in GLOMAP (needs 4.0+). Update COLMAP, or set "
                                "glomap.exe under Tool paths. Without either, the classic mapper runs.", AMBER)
        _, s["matching"] = ui.combo("Matching", s["matching"], MATCHING)
        if self._matcher(kind in (VIDEO, OSV360)) == "sequential":
            _, s["loop_detection"] = ui.checkbox("Loop detection (COLMAP 4.0+)", s["loop_detection"])
            ui.text_disabled("Also matches frames that revisit an earlier spot. First run downloads a vocab tree.")
        if kind == OSV360:
            ui.text_disabled("Sequential is much faster for 360 (views x frames adds up). Exhaustive under ~500 images.")
        else:
            _, s["single_camera"] = ui.checkbox("One camera for all images", s["single_camera"])
            _, s["fisheye"] = ui.checkbox("Fisheye lens", s["fisheye"])

    def _draw_tools(self, ui, kind):
        s = self.s
        busy = self._busy
        if self._detecting:
            ui.text_disabled("Looking for tools...")
        need = set(tl.needed_tools(kind, s["method"], has_osv=kind == OSV360 and tl.input_has_osv(s["source"]),
                                   align=s["align360"]))
        self._probe_colmap()
        info = self._colmap_probe[1]
        for key in TOOL_KEYS:
            if key == "glomap" and (s["method"] != GLOMAP or (info and info.has_global_mapper)):
                continue
            t = tl.TOOLS[key]
            path = s.get(key, "")
            ok = tl.is_usable(path)
            changed, value = ui.input_text(f"{t.short}##sp_tool_{key}", path)
            if changed:
                s[key] = value.strip().strip('"')
                self._problems_at = 0.0
            ui.same_line()
            if ui.small_button(f"Browse##sp_tool_{key}"):
                self._browse_tool(key)
            if not ok and key in inst.SOURCES:
                ui.same_line()
                ui.begin_disabled(busy)
                if ui.small_button(f"Install##sp_inst_{key}"):
                    self._install(key)
                ui.end_disabled()
            if ok:
                if key == "colmap" and info:
                    if info.has_global_mapper:
                        ui.text_colored(f"{info.describe()}: GLOMAP built in, glomap.exe not needed.", GREEN)
                    elif info.gpu is False:
                        ui.text_colored(info.describe() + ". Use the CUDA build for GPU SIFT.", AMBER)
            elif self._detecting:
                pass
            elif key in need:
                ui.text_colored(f"{t.short} not found. {t.install}.", RED)
            else:
                ui.text_disabled(f"{t.short} not found (not needed for this mode). {t.install}.")
        ui.spacing()
        ui.begin_disabled(self._detecting)
        if ui.button("Detect again##sp_detect", (-1, 0)):
            self._detect_tools()
        ui.end_disabled()
        ui.text_disabled("Looks on PATH, in SplatReady's saved paths, in this plugin's own tools folder, and in "
                         "Downloads, Desktop, C:\\ and Program Files. A path you pick is kept while the file "
                         "exists. Install downloads the official Windows zip and unzips it into "
                         + str(inst.TOOLS_DIR) + "; nothing downloaded is run.")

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
