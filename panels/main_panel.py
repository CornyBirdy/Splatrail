"""Splatrail Prep panel.

Main flow at the top (Mode, Input, Output, Alignment, Run, Log), like SplatReady's panel. Everything else
sits in collapsed sections underneath. Browse buttons use LichtFeld's own dialogs where it has one
(folders, video files) and SplatReady's PowerShell file dialog for .osv clips and .exe tools.
"""
from __future__ import annotations

import faulthandler
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import lichtfeld as lf

from ..core import colmap_model as cm
from ..core import dialogs
from ..core import eta
from ..core import installer as inst
from ..core import jobproc as jp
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
            "nadir": 65.0, "align360": True,
            # 360 only: rings looking up (sky) and down (floor), own fps and an image cap (views x frames)
            "views_updown": True, "up_views": 3, "up_pitch": 50.0, "down_views": 3, "down_pitch": 50.0,
            "fps360": 1.0, "max_images360": 2000, "settings_version": 2}


PANEL_LOG = Path.home() / ".lichtfeld" / "splatrail_prep_panel.log"
LOG_ROWS = 12          # rows of log shown in the panel
LOG_LINE_MAX = 200     # characters per row; ffmpeg command lines are far longer


def trace(msg: str):
    """Breadcrumbs from inside LichtFeld, flushed at once: if LichtFeld closes, the last line shows
    what the panel was doing."""
    try:
        PANEL_LOG.parent.mkdir(parents=True, exist_ok=True)
        if PANEL_LOG.exists() and PANEL_LOG.stat().st_size > 1_000_000:
            PANEL_LOG.unlink()
        with open(PANEL_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def load_settings(path: Path | None = None) -> dict:
    s = dict(DEFAULTS)
    saved = {}
    try:
        saved = json.loads((path or SETTINGS).read_text())
        s.update(saved)
    except Exception:
        pass
    if s.get("source_kind") not in tl.MODE_ORDER:
        s["source_kind"] = OSV360
    if s.get("method") not in (GLOMAP, COLMAP, REALITYSCAN):
        s["method"] = GLOMAP
    if saved and int(saved.get("settings_version", 1) or 1) < 2:
        # Up to 0.6.1 everything below 40 degrees was masked, which would black out the new floor views.
        # Only the old default is moved; a value the user picked themselves is kept.
        if float(s.get("nadir", 40.0)) == 40.0:
            s["nadir"] = DEFAULTS["nadir"]
        s["settings_version"] = 2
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
        self._status, self._progress, self._busy = "Idle", 0.0, False
        self._info: cm.DatasetInfo | None = None
        self._scores: list[q.ImageScore] = []
        self._dataset: Path | None = None
        self._problems: tuple[list[str], list[str]] = ([], [])
        self._problems_at = 0.0
        self._detecting = False  # kept for the Tool paths text; detection is synchronous now
        self._eta: eta.Eta | None = None
        self._job: jp.JobProcess | None = None
        self._job_kind, self._job_key = "", ""
        self._probe_proc = None
        self._autoload = ""
        self._loaded_path = ""
        self._trace_draw, self._fh_off_at = False, 0.0
        self._fh_file = None
        self._last_draw_error = ""
        self._beat_at = 0.0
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
        """Find missing tools. Runs on the UI thread (a fraction of a second): no Python threads inside
        LichtFeld. A saved or browsed path is kept while the file still exists."""
        for key in TOOL_KEYS:
            self.s[key] = tl.resolve(self.s.get(key, ""), key)
        self._problems_at = 0.0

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
        """Download + unzip a tool in the worker process; the path is set when it finishes."""
        self._start("install", key=key, extra_logs=[str(inst.TOOLS_DIR / "install.log")])

    # ---- running jobs ------------------------------------------------------------------------
    def log(self, msg: str):
        with self._lock:
            self._log.append(msg)
            self._log = self._log[-200:]
            self._log_total += 1
        if self._eta:
            self._eta.feed(msg)

    def _set(self, status=None, progress=None):
        if status is not None:
            if status != self._status and self._eta and self._eta.finished_at is None:
                self._eta.set_step(status)
            self._status = status
        if progress is not None:
            self._progress = progress

    def _start(self, job: str, **extra):
        """Run a job (prepare / check / prune / install) in a separate Python process, as SplatReady does,
        so nothing heavy runs inside LichtFeld. Its log is also written to a file as it goes."""
        if self._busy:
            return
        python = jp.find_python()
        if not python:
            self.log("ERROR: no Python found to run the job in (expected the plugin's .venv). Reinstall the "
                     "plugin from the Plugin Marketplace so LichtFeld recreates it.")
            self._set("Failed: no Python for the worker process")
            return
        spec = {"job": job, "settings": dict(self.s), "dataset": str(self._dataset) if self._dataset else None,
                **extra}
        if job == "prepare" and self.s.get("output"):
            spec.setdefault("extra_logs", [str(Path(self.s["output"]) / "splatrail_prep_run.log")])
        self._eta = eta.Eta()
        self._set("Starting", 0.0)
        self.log(f"--- {job} started {time.strftime('%H:%M:%S')}; log file: {jp.JOB_DIR / 'log.txt'}"
                 + "".join(f", {x}" for x in spec.get("extra_logs", [])))
        try:
            self._job = jp.JobProcess(python, spec)
        except Exception as e:
            self.log(f"ERROR: could not start the worker process: {e}")
            self._set(f"Failed: {e}")
            return
        self._job_kind, self._job_key = job, extra.get("key", "")
        self._busy = True
        trace(f"job started: {job} (worker pid {self._job.proc.pid}, python {python})")
        self._faulthandler(True)

    def _faulthandler(self, on: bool):
        """While a job runs and for 30 s after, Python's faulthandler writes a traceback to
        splatrail_prep_faulthandler.log if LichtFeld crashes inside Python code. Left alone if something
        else (LichtFeld itself) already enabled it."""
        try:
            if on and not faulthandler.is_enabled():
                self._fh_file = open(PANEL_LOG.with_name("splatrail_prep_faulthandler.log"), "a")
                self._fh_file.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} enabled\n")
                self._fh_file.flush()
                faulthandler.enable(file=self._fh_file, all_threads=True)
            elif not on and self._fh_file:
                faulthandler.disable()
                self._fh_file.close()
                self._fh_file = None
        except Exception:
            pass

    def _heartbeat(self):
        """While a job runs, a breadcrumb every 30 s, so the panel log shows how far it got if LichtFeld closes."""
        if not self._busy:
            return
        now = time.monotonic()
        if now - self._beat_at >= 30:
            self._beat_at = now
            el = self._eta.elapsed() if self._eta else 0
            trace(f"running {int(el)} s: {self._status} ({self._progress:.0%})")

    def _cancel(self):
        if self._job:
            self._job.cancel()
            self._set("Cancelling...")

    def _poll_job(self):
        """Called from draw(): copy new log lines and progress from the worker's files."""
        job = self._job
        if not job:
            return
        pr = job.progress()  # status before lines: a new step's lines come after its status
        if pr:
            self._set(pr[1], pr[0])
        for line in job.new_lines():
            self.log(line)
        if not job.done():
            return
        for line in job.new_lines():
            self.log(line)
        trace("worker exited, reading its result")
        r = job.result or {}
        self._job = None
        self._trace_draw, self._fh_off_at = True, time.monotonic() + 30
        self._busy = False
        if self._eta:
            self._eta.finish()
        if r.get("error") and not r.get("ok") and "worker process stopped" in r.get("status", ""):
            self.log("Worker crash output: " + r["error"])
        self._set(r.get("status") or "Failed", 1.0 if r.get("ok") else None)
        if not r.get("ok"):
            return
        if self._job_kind == "install":
            self.s[self._job_key] = r["tool_path"]
            self._colmap_probe = ("", None)
            self._problems_at = 0.0
            self._save()
            return
        if self._job_kind == "prepare" and self.s.get("source_kind") == OSV360 and not self.s.get("align360"):
            self._info, self._scores, self._dataset = None, [], None
            return
        if r.get("dataset") and self.s["source_kind"] != DATASET:
            self._dataset = Path(r["dataset"])
        info = r.get("info")
        self._info = None
        if info:
            self._info = SimpleNamespace(ok=bool(info["ok"]), binary_model=bool(info["binary_model"]),
                                         issues=[cm.Issue(lvl, txt) for lvl, txt in info["issues"]])
        self._scores = [q.ImageScore(**x) for x in r.get("scores", [])]
        trace(f"job finished: {r.get('status')}; dataset {r.get('dataset')}; ok={bool(info and info['ok'])}")
        if self._info and self._info.ok and r.get("dataset") and self._job_kind in ("prepare", "check"):
            self._autoload = r["dataset"]  # loaded on the next frame, after this one has drawn the result

    def _dataset_root(self) -> Path | None:
        if self.s["source_kind"] == DATASET and self.s["source"]:
            return Path(self.s["source"])
        return self._dataset

    def _probe_colmap(self):
        """Ask colmap.exe its version (in its own process, polled here) to show whether GLOMAP is built in."""
        path = self.s["colmap"]
        if path != self._colmap_probe[0]:
            self._colmap_probe = (path, None)
            self._probe_proc = jp.colmap_probe_start(path) if tl.is_usable(path) else None
            if self._probe_proc is None:
                self._colmap_probe = (path, pl.ColmapInfo())
            return
        if self._colmap_probe[1] is None and self._probe_proc is not None:
            out = jp.colmap_probe_poll(self._probe_proc)
            if out is not None:
                self._colmap_probe = (path, pl.parse_colmap_help(out))
                self._probe_proc = None

    def _matcher(self, video: bool) -> str:
        m = self.s["matching"]
        if m == 1:
            return "sequential"
        if m == 2:
            return "exhaustive"
        return "sequential" if video else "exhaustive"

    def _loaded_in_lichtfeld(self, path: str) -> bool:
        try:
            params = lf.dataset_params()
            if params and params.has_params() and params.data_path:
                return os.path.normcase(os.path.abspath(params.data_path)) == os.path.normcase(os.path.abspath(path))
        except Exception:
            pass
        return path == self._loaded_path

    def _load_dataset(self, path: str, auto: bool):
        """Load the dataset into LichtFeld, ready to train. Called from draw() on the UI thread, the way
        SplatReady's Import button calls lf.load_file."""
        if self._loaded_in_lichtfeld(path):
            self._loaded_path = path
            if auto:
                self.log("Dataset is already loaded in LichtFeld.")
            return
        try:
            if lf.is_training_active():
                self.log("Training is running, so the dataset was not loaded. Press Load dataset when it stops.")
                return
        except Exception:
            pass
        out_dir = str(Path(path).parent.parent / "output")
        self.log(f"Loading {path} into LichtFeld (training output goes to {out_dir})...")
        trace(f"load_file start: {path}")
        try:
            lf.load_file(path, is_dataset=True, output_path=out_dir)
        except TypeError:  # older LichtFeld without output_path
            lf.load_file(path, is_dataset=True)
        except Exception as e:
            trace(f"load_file failed: {e}")
            self.log(f"ERROR: loading the dataset failed: {e}. Press Load dataset to try again, or use "
                     f"LichtFeld's own File > Import dataset on {path}.")
            return
        trace("load_file returned")
        self._loaded_path = path
        self.log("Dataset loaded. Check the training settings and press Start training.")

    # ---- UI: main flow ----------------------------------------------------------------------
    def draw(self, ui):
        """Never lets an error escape into LichtFeld: it is logged and the breadcrumb file gets it."""
        try:
            self._draw(ui)
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            if msg != self._last_draw_error:
                self._last_draw_error = msg
                trace("draw error: " + msg)
                self.log("Panel error (the job keeps running): " + msg)

    def _draw(self, ui):
        self._poll_job()
        self._heartbeat()
        if self._autoload and not self._busy:
            path, self._autoload = self._autoload, ""
            self._load_dataset(path, auto=True)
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
            if ui.button_styled("Cancel##sp_cancel", "error", (-1, 0)):
                self._cancel()
        else:
            label = "Check Dataset" if kind == DATASET else "Run Pipeline"
            if ui.button_styled(f"{label}##sp_run", "primary", (-1, 32 * scale)):
                self._save()
                self._start("check" if kind == DATASET else "prepare")
        if busy or self._status != "Idle":
            ui.progress_bar(self._progress, self._status)
            if self._eta:
                for line in self._eta.lines():
                    ui.text_disabled(line)
        root = self._dataset_root()
        if not busy and self._info and self._info.ok and root and str(root) != self._loaded_path:
            if ui.button_styled("Load dataset into LichtFeld##sp_import", "success", (-1, 28 * scale)):
                self._load_dataset(str(root), auto=False)

        # Log, right under Run
        if ui.collapsing_header("Log##sp_log", default_open=True):
            with self._lock:
                lines = self._log[-LOG_ROWS:]
                total = self._log_total
            if lines:
                # Plain text rows only. A scrolling child box (begin_child) here closed LichtFeld while a
                # job ran: its cached slots go stale when the rows above it change. Full log: log.txt.
                for line in lines:
                    ui.text_disabled(line if len(line) <= LOG_LINE_MAX else line[:LOG_LINE_MAX - 3] + "...")
                if total > len(lines):
                    ui.text_disabled(f"(last {len(lines)} lines; full log in {jp.JOB_DIR / 'log.txt'})")
            else:
                ui.text_disabled("No log output yet.")

        if self._info and not busy:
            self._draw_report(ui, busy)

        # Advanced: everything else, collapsed until needed.
        ui.spacing()
        ui.separator()
        ui.text_disabled("Advanced (the defaults are fine to start)")
        self._draw_advanced(ui, kind)
        self._autosave()
        if self._trace_draw:
            self._trace_draw = False
            trace("drew the finished result")
        if self._fh_off_at and time.monotonic() > self._fh_off_at and not self._busy:
            self._fh_off_at = 0.0
            self._faulthandler(False)

    # ---- UI: advanced sections -------------------------------------------------------------
    def _draw_advanced(self, ui, kind):
        s = self.s
        if kind in (VIDEO, OSV360) and ui.collapsing_header("Frames##sp_frames"):
            if kind == VIDEO:
                _, s["fps"] = ui.slider_float("Frames per second", float(s["fps"]), 0.2, 10.0)
                ui.text_disabled("Walking video: 1-3 fps. Fast drone: 0.5-1.")
                _, s["max_frames"] = ui.slider_int("Max frames (0 = no cap)", int(s["max_frames"]), 0, 2000)
                ui.text_disabled("Extra frames are dropped evenly after extraction. 300-600 is plenty for most scenes.")
            else:
                _, s["fps360"] = ui.slider_float("Frames per second", float(s["fps360"]), 0.2, 5.0)
                per = self._views_per_frame()
                ui.text_disabled(f"Each frame gives {per} images. Walking: 0.5-1.5 fps "
                                 f"(1 fps = {per * 60} images per minute of video).")
                _, s["max_images360"] = ui.slider_int("Max images (0 = no cap)", int(s["max_images360"]), 0, 8000)
                ui.text_disabled("Whole frames are dropped evenly to stay under this. 1000-2500 suits most scenes.")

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

    def _views_per_frame(self) -> int:
        s = self.s
        n = int(s["views"])
        if s.get("views_updown"):
            n += int(s.get("up_views", 0)) + int(s.get("down_views", 0))
        return n

    def _draw_views(self, ui):
        s = self.s
        _, s["views"] = ui.slider_int("Views around", int(s["views"]), 3, 12)
        _, s["view_fov"] = ui.slider_float("View FOV (deg)", float(s["view_fov"]), 60.0, 120.0)
        _, s["view_pitch"] = ui.slider_float("View pitch (deg)", float(s["view_pitch"]), -30.0, 30.0)
        _, s["views_updown"] = ui.checkbox("Also look up and down (sky and floor)", s["views_updown"])
        if s["views_updown"]:
            _, s["up_views"] = ui.slider_int("Views up", int(s["up_views"]), 0, 6)
            _, s["up_pitch"] = ui.slider_float("Up angle (deg)", float(s["up_pitch"]), 30.0, 90.0)
            _, s["down_views"] = ui.slider_int("Views down", int(s["down_views"]), 0, 6)
            _, s["down_pitch"] = ui.slider_float("Down angle (deg)", float(s["down_pitch"]), 30.0, 90.0)
            ui.text_disabled("Views around only see about 40 degrees above and below the horizon. 3 up and "
                             "3 down at 50 degrees cover the rest with overlap.")
        per = self._views_per_frame()
        ui.text_disabled(f"{per} views per frame." + (" More views per frame means longer alignment."
                                                      if per > 8 else ""))
        _, s["view_size"] = ui.slider_int("View size (px)", int(s["view_size"]), 800, 2400)
        _, s["drop_views"] = ui.input_text("Skip views (e.g. 3)", s["drop_views"])
        ui.text_disabled("Numbering: views around from 0 (yaw 0), then up, then down. Skip one that is all you.")
        _, s["mask"] = ui.checkbox("Mask operator and pole", s["mask"])
        if s["mask"]:
            _, s["op_yaw"] = ui.slider_float("Operator yaw (deg)", float(s["op_yaw"]), -180.0, 180.0)
            _, s["op_width"] = ui.slider_float("Operator width (deg)", float(s["op_width"]), 20.0, 140.0)
            _, s["nadir"] = ui.slider_float("Mask below horizon (deg)", float(s["nadir"]), 10.0, 89.0)
            ui.text_disabled("Blacks out everything this far below the horizon (the pole and your hand). "
                             "65 keeps most of the floor; lower it if your hand or legs show up.")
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
        """Plain lines only (no nested sections), from the summary the worker sent."""
        info = self._info
        ui.separator()
        for i in info.issues:
            ui.text_colored(("[!] " if i.level == "error" else "") + i.text, COLORS.get(i.level, GREY))
        if info.ok and not info.issues:
            ui.text_colored("Dataset looks good.", GREEN)
        if not self._scores:
            return
        flagged = [x for x in self._scores if x.flagged]
        ui.text_disabled(q.summarise(self._scores))
        if not flagged:
            ui.text_colored("No blurry or odd-sized images.", GREEN)
            return
        for x in flagged[:10]:
            ui.text_disabled(f"{x.name}: {x.reason}")
        if len(flagged) > 10:
            ui.text_disabled(f"... and {len(flagged) - 10} more")
        ui.begin_disabled(busy or info.binary_model)
        if ui.button_styled("Remove flagged images##sp_prune", "warning", (-1, 0)):
            self._start("prune")
        ui.end_disabled()
        ui.text_disabled("Edits images.txt (backup kept) and moves files to images_rejected/.")
