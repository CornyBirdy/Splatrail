"""The Splatrail window: input, output, quality, Run, progress, alignment report, log, and the splat viewer.

All heavy work runs in a separate process (core/worker.py); this window only starts it and polls the files
it writes, a few times a second.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QGuiApplication, QIcon
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QSpinBox, QSplitter, QToolButton, QVBoxLayout, QWidget)

from . import __version__
from .core import brush as br
from .core import eta
from .core import gpu as gp
from .core import inputs
from .core import installer as inst
from .core import jobproc as jp
from .core import jobs
from .core import paths
from .core import phone as ph
from .core import tools as tl
from .core import updater as up
from .core.tools import METHOD_LABELS, VIDEO
from .viewer_server import ViewerServer

TOOL_KEYS = ["brush", "colmap", "ffmpeg", "osvtool", "realityscan", "glomap"]
DOWNLOAD_SIZES = {"colmap": "about 400 MB", "brush": "about 150 MB", "ffmpeg": "about 100 MB",
                  "osvtool": "about 90 MB"}
MATCHING = ["Auto (sequential for video, every pair for photos)", "Sequential (video frames)",
            "Every pair (any photos, slow)"]
FILE_FILTER = ("Videos, 360 clips and phone exports (*.mp4 *.mov *.mkv *.avi *.m4v *.webm *.insv *.osv *.zip);;"
               "All files (*)")


def load_settings(path: Path | None = None) -> dict:
    s = dict(jobs.DEFAULTS)
    try:
        s.update(json.loads((path or paths.SETTINGS_FILE).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    if s.get("source_kind") not in tl.MODE_ORDER:
        s["source_kind"] = VIDEO
    for k in ("train_anyway",):  # one-off choices never stick
        s[k] = jobs.DEFAULTS[k]
    return s


def installer_mb(n: int) -> str:
    return inst.mb(n)


def save_settings(s: dict, path: Path | None = None):
    path = path or paths.SETTINGS_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def app_log(msg: str):
    try:
        paths.APP_LOG.parent.mkdir(parents=True, exist_ok=True)
        if paths.APP_LOG.exists() and paths.APP_LOG.stat().st_size > 2_000_000:
            paths.APP_LOG.unlink()
        with open(paths.APP_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def open_folder(path: Path):
    if sys.platform == "win32":
        if path.is_file():
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            os.startfile(str(path))  # noqa: S606
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path if path.is_dir() else path.parent)))


class Collapsible(QWidget):
    """A header button that shows or hides its content."""

    def __init__(self, title: str, content: QWidget, open_: bool = False):
        super().__init__()
        self.btn = QToolButton(text=title, checkable=True, checked=open_)
        self.btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn.setArrowType(Qt.DownArrow if open_ else Qt.RightArrow)
        self.btn.setStyleSheet("QToolButton { border: none; font-weight: 600; padding: 4px 0; }")
        self.content = content
        content.setVisible(open_)
        self.btn.toggled.connect(self._toggle)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.btn)
        lay.addWidget(content)

    def _toggle(self, on: bool):
        self.btn.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        self.content.setVisible(on)


class PathRow(QWidget):
    """Line edit plus browse buttons."""
    changed = Signal(str)

    def __init__(self, buttons: list[tuple[str, callable]], placeholder: str = ""):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.edit = QLineEdit(placeholderText=placeholder)
        self.edit.editingFinished.connect(lambda: self.changed.emit(self.edit.text().strip()))
        lay.addWidget(self.edit, 1)
        for label, fn in buttons:
            b = QPushButton(label)
            b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            b.clicked.connect(fn)
            lay.addWidget(b)

    def text(self) -> str:
        return self.edit.text().strip()

    def set(self, value: str):
        self.edit.setText(value or "")


class MainWindow(QMainWindow):
    # Background threads hand work to the window through this signal: it runs on the GUI thread.
    # (QTimer.singleShot from a plain Python thread never fires.)
    _ui_call = Signal(object)

    def __init__(self, viewer: ViewerServer | None = None):
        super().__init__()
        self._ui_call.connect(self._run_ui_call)
        self.setWindowTitle(f"Splatrail {__version__}")
        self.resize(1400, 860)
        self.setAcceptDrops(True)
        self.s = load_settings()
        self.viewer = viewer
        self.job: jp.JobProcess | None = None
        self.job_kind = ""
        self.eta: eta.Eta | None = None
        self.last_result: dict | None = None
        self.log_lines: list[str] = []
        self.stable = br.StableFile()
        self.shown_step = -1
        self.gpus: list[gp.Gpu] = []
        self._build()
        self._load_into_widgets()
        self._detect_tools()
        self.timer = QTimer(self, interval=250, timeout=self._tick)
        self.timer.start()
        self.viewer_timer = QTimer(self, interval=2000, timeout=self._update_viewer)
        self.viewer_timer.start()
        threading.Thread(target=self._find_gpus, daemon=True).start()
        self.release: up.Release | None = None
        self._update_cancel = False
        self._updating = False
        self._show_update_result()
        if paths.FROZEN and self.s.get("check_updates", True):
            QTimer.singleShot(1500, lambda: self._check_updates(manual=False))

    def later(self, fn):
        """Run fn on the GUI thread (safe to call from any thread)."""
        self._ui_call.emit(fn)

    def _run_ui_call(self, fn):
        fn()

    # ---- layout --------------------------------------------------------------------------------
    def _build(self):
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(12, 12, 12, 12)
        lv.setSpacing(8)

        title = QLabel("Drop a video, Osmo 360 clip, photo folder or dataset anywhere on this window.")
        title.setWordWrap(True)
        title.setStyleSheet("color: #8d929b;")
        lv.addWidget(title)
        lv.addWidget(self._build_update_bar())

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        self.kind = QComboBox()
        for k in tl.MODE_ORDER:
            self.kind.addItem(tl.MODE_LABELS[k], k)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        form.addRow("Input type", self.kind)
        self.source = PathRow([("File...", self._pick_file), ("Folder...", self._pick_folder)],
                              "video, .osv, phone export .zip, or a folder")
        self.source.changed.connect(self._source_changed)
        form.addRow("Input", self.source)
        self.output = PathRow([("Browse...", self._pick_output)], "where the project and splat go")
        self.output.changed.connect(lambda v: self._set("output", v))
        form.addRow("Output folder", self.output)
        self.preset = QComboBox()
        for p in br.PRESETS:
            self.preset.addItem(f"{p.label}: {p.steps:,} steps, {p.note}")
        self.preset.currentIndexChanged.connect(lambda i: self._set("preset", i))
        form.addRow("Quality", self.preset)
        lv.addLayout(form)

        row = QHBoxLayout()
        self.run_btn = QPushButton("Run")
        self.run_btn.setMinimumHeight(40)
        f = self.run_btn.font()
        f.setPointSize(f.pointSize() + 2)
        f.setBold(True)
        self.run_btn.setFont(f)
        self.run_btn.clicked.connect(self._run_clicked)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setMinimumHeight(40)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel)
        row.addWidget(self.run_btn, 3)
        row.addWidget(self.cancel_btn, 1)
        lv.addLayout(row)
        self.problems = QLabel()
        self.problems.setWordWrap(True)
        self.problems.setStyleSheet("color: #e0a84a;")
        lv.addWidget(self.problems)

        self.progress = QProgressBar(maximum=1000, value=0, textVisible=False)
        self.progress.setFixedHeight(10)
        lv.addWidget(self.progress)
        self.status = QLabel("Ready")
        self.status.setWordWrap(True)
        lv.addWidget(self.status)
        self.eta_label = QLabel()
        self.eta_label.setStyleSheet("color: #8d929b;")
        lv.addWidget(self.eta_label)

        # alignment report
        self.report_box = QGroupBox("Alignment")
        rb = QVBoxLayout(self.report_box)
        self.report_text = QLabel()
        self.report_text.setWordWrap(True)
        self.report_text.setTextFormat(Qt.RichText)
        rb.addWidget(self.report_text)
        self.failed_list = QListWidget()
        self.failed_list.setMaximumHeight(110)
        rb.addWidget(Collapsible("Frames that did not align", self.failed_list))
        retry = QGridLayout()
        self.retry_btns = []
        for i, (label, tip, change) in enumerate([
            ("Retry: more overlap + loop detection", "Match each frame with more neighbours and look for loops; "
             "joins pieces when the camera lost track", {"matching": 1, "seq_overlap": 30, "loop_detection": True}),
            ("Retry: match every pair", "Slow, but finds matches between any two frames",
             {"matching": 2}),
            ("Retry: classic COLMAP", "The incremental mapper: slower, sometimes copes when GLOMAP doesn't",
             {"method": tl.COLMAP}),
            ("Train anyway", "Train on the frames that did align", None),
        ]):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, c=change: self._retry(c))
            retry.addWidget(b, i // 2, i % 2)
            self.retry_btns.append(b)
        rb.addLayout(retry)
        self.report_box.setVisible(False)
        lv.addWidget(self.report_box)

        # result buttons
        res = QHBoxLayout()
        self.open_brush_btn = QPushButton("Open in Brush")
        self.open_brush_btn.setToolTip("Open the splat in Brush's own viewer")
        self.open_brush_btn.clicked.connect(self._open_in_brush)
        self.show_folder_btn = QPushButton("Show in folder")
        self.show_folder_btn.clicked.connect(self._show_in_folder)
        self.copy_log_btn = QPushButton("Copy log")
        self.copy_log_btn.setToolTip("Copy the log of the last run, for a bug report")
        self.copy_log_btn.clicked.connect(self._copy_log)
        self.open_ply_btn = QPushButton("View a .ply...")
        self.open_ply_btn.clicked.connect(self._view_ply)
        for b in (self.open_brush_btn, self.show_folder_btn, self.copy_log_btn, self.open_ply_btn):
            res.addWidget(b)
        lv.addLayout(res)

        lv.addWidget(Collapsible("Advanced", self._build_advanced()))

        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumBlockCount(5000)
        self.log.setFont(QFont("Consolas" if sys.platform == "win32" else "Monospace", 9))
        self.log.setMinimumHeight(140)
        lv.addWidget(QLabel("Log"))
        lv.addWidget(self.log, 1)

        scroll = QScrollArea(widgetResizable=True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(left)
        scroll.setMinimumWidth(460)

        self.view_area = self._build_viewer()
        split = QSplitter(Qt.Horizontal)
        split.addWidget(scroll)
        split.addWidget(self.view_area)
        split.setStretchFactor(1, 1)
        split.setSizes([500, 900])
        self.setCentralWidget(split)

    def _build_advanced(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)

        def group(title):
            g = QGroupBox(title)
            fl = QFormLayout(g)
            fl.setLabelAlignment(Qt.AlignRight)
            v.addWidget(g)
            return fl

        a = group("Alignment")
        self.method = QComboBox()
        self.method.addItems(METHOD_LABELS)
        self.method.currentIndexChanged.connect(lambda i: self._set("method", i))
        a.addRow("Method", self.method)
        self.matching = QComboBox()
        self.matching.addItems(MATCHING)
        self.matching.currentIndexChanged.connect(lambda i: self._set("matching", i))
        a.addRow("Matching", self.matching)
        self.overlap = self._spin(0, 200, "seq_overlap", "Neighbours each video frame is matched with (0 = COLMAP's "
                                  "default, 10)")
        a.addRow("Overlap", self.overlap)
        self.loop = self._check("Loop detection (finds where the path returns)", "loop_detection")
        a.addRow("", self.loop)
        self.fps = self._dspin(0.1, 30, "fps", "Frames taken from each second of video")
        a.addRow("Frames per second", self.fps)
        self.max_frames = self._spin(0, 10000, "max_frames", "Most frames to keep, evenly spaced (0 = all)")
        a.addRow("Max frames", self.max_frames)
        self.fisheye = self._check("Fisheye lens", "fisheye")
        a.addRow("", self.fisheye)
        self.min_reg = self._dspin(0.0, 1.0, "min_registered", "Stop before training when fewer than this share "
                                   "of frames aligned", step=0.05)
        a.addRow("Stop below", self.min_reg)
        self.phone_mode = QComboBox()
        self.phone_mode.addItems(ph.MODE_LABELS)
        self.phone_mode.currentIndexChanged.connect(lambda i: self._set("phone_mode", i))
        a.addRow("Phone poses", self.phone_mode)

        o = group("360 video")
        self.views = self._spin(1, 12, "views", "Flat views cut from each 360 frame, around the horizon")
        o.addRow("Views per frame", self.views)
        self.view_fov = self._dspin(40, 140, "view_fov", "Field of view of each flat view")
        o.addRow("View FOV", self.view_fov)
        self.view_size = self._spin(256, 4096, "view_size", "Size of each square view in pixels")
        o.addRow("View size", self.view_size)
        self.view_pitch = self._dspin(-60, 60, "view_pitch", "Tilt every view up (+) or down (-)")
        o.addRow("View pitch", self.view_pitch)
        self.mask = self._check("Mask out the operator and the pole", "mask")
        o.addRow("", self.mask)
        self.op_yaw = self._dspin(-180, 180, "op_yaw", "Where the operator is, degrees from the camera's front")
        o.addRow("Operator at", self.op_yaw)
        self.osv_stab = QComboBox()
        self.osv_stab.addItems(["off", "horizon", "full", "smooth", "smooth-horizon"])
        self.osv_stab.currentIndexChanged.connect(lambda i: self._set("osv_stab", i))
        o.addRow("Stitch stabilisation", self.osv_stab)
        self.osv_quality = QComboBox()
        self.osv_quality.addItems(["Fast (classic engine on the GPU, about 2x quicker)",
                                   "Best (plug-in engine, every seam analysis)"])
        self.osv_quality.currentIndexChanged.connect(lambda i: self._set("osv_quality", i))
        o.addRow("Stitching", self.osv_quality)
        self.osv_extra = QLineEdit()
        self.osv_extra.setPlaceholderText("extra osvtool render flags")
        self.osv_extra.editingFinished.connect(lambda: self._set("osv_extra", self.osv_extra.text().strip()))
        o.addRow("Extra stitch flags", self.osv_extra)

        t = group("Training (Brush)")
        self.train = self._check("Train a splat after alignment", "train")
        t.addRow("", self.train)
        self.steps = self._spin(0, 500000, "steps", "0 = use the quality preset", step=1000)
        t.addRow("Steps", self.steps)
        self.max_res = self._spin(0, 8192, "max_resolution", "Largest image side Brush trains on (0 = preset)",
                                  step=128)
        t.addRow("Max resolution", self.max_res)
        self.max_splats = self._spin(0, 50_000_000, "max_splats", "0 = Brush's default (10 million)", step=100000)
        t.addRow("Max splats", self.max_splats)
        self.gpu = QComboBox()
        self.gpu.addItem("Auto", -1)
        self.gpu.currentIndexChanged.connect(lambda i: self._set("gpu", self.gpu.itemData(i)))
        t.addRow("GPU", self.gpu)
        self.brush_extra = QLineEdit()
        self.brush_extra.setPlaceholderText("extra Brush flags, e.g. --sh-degree 2")
        self.brush_extra.editingFinished.connect(lambda: self._set("brush_extra", self.brush_extra.text().strip()))
        t.addRow("Extra flags", self.brush_extra)

        tp = QGroupBox("Tools")
        grid = QGridLayout(tp)
        self.tool_rows: dict[str, tuple[QLineEdit, QLabel]] = {}
        for i, key in enumerate(TOOL_KEYS):
            tool = tl.TOOLS[key]
            grid.addWidget(QLabel(tool.short), i, 0)
            e = QLineEdit()
            e.setPlaceholderText("not found" + (" (downloaded on Run)" if key in tl.INSTALLABLE else ""))
            e.editingFinished.connect(lambda k=key, ed=e: self._tool_edited(k, ed.text().strip()))
            grid.addWidget(e, i, 1)
            b = QPushButton("...")
            b.setFixedWidth(28)
            b.clicked.connect(lambda _=False, k=key: self._pick_tool(k))
            grid.addWidget(b, i, 2)
            st = QLabel()
            grid.addWidget(st, i, 3)
            self.tool_rows[key] = (e, st)
        dl = QPushButton("Download missing tools now")
        dl.clicked.connect(self._download_missing)
        grid.addWidget(dl, len(TOOL_KEYS), 0, 1, 2)
        data = QPushButton("Open data folder")
        data.clicked.connect(lambda: (paths.DATA_DIR.mkdir(parents=True, exist_ok=True), open_folder(paths.DATA_DIR)))
        grid.addWidget(data, len(TOOL_KEYS), 2, 1, 2)
        v.addWidget(tp)

        ug = QGroupBox("Updates")
        ul = QGridLayout(ug)
        self.build_label = QLabel()
        self.build_label.setWordWrap(True)
        ul.addWidget(self.build_label, 0, 0, 1, 2)
        chk = QPushButton("Check for updates")
        chk.clicked.connect(lambda: self._check_updates(manual=True))
        ul.addWidget(chk, 1, 0)
        self.rollback_btn = QPushButton("Go back to the previous version")
        self.rollback_btn.setToolTip("Swap in the version that was replaced by the last update")
        self.rollback_btn.clicked.connect(self._rollback)
        ul.addWidget(self.rollback_btn, 1, 1)
        auto = QCheckBox("Check for updates when Splatrail starts")
        auto.setChecked(bool(self.s.get("check_updates", True)))
        auto.toggled.connect(lambda on: self._set("check_updates", on))
        ul.addWidget(auto, 2, 0, 1, 2)
        v.addWidget(ug)
        self._refresh_build_label()
        return w

    # ---- updates -------------------------------------------------------------------------------
    def _build_update_bar(self) -> QWidget:
        self.update_bar = QFrame()
        self.update_bar.setStyleSheet("QFrame#updateBar { background: #23324a; border-radius: 4px; }")
        self.update_bar.setObjectName("updateBar")
        h = QHBoxLayout(self.update_bar)
        h.setContentsMargins(8, 6, 8, 6)
        self.update_text = QLabel()
        self.update_text.setWordWrap(True)
        self.update_text.setStyleSheet("color: #e8edf5;")
        h.addWidget(self.update_text, 1)
        self.update_progress = QProgressBar(maximum=1000, value=0, textVisible=False)
        self.update_progress.setFixedWidth(120)
        self.update_progress.setVisible(False)
        h.addWidget(self.update_progress)
        self.update_btn = QPushButton("Update and restart")
        self.update_btn.clicked.connect(self._start_update)
        h.addWidget(self.update_btn)
        self.update_cancel_btn = QPushButton("Cancel")
        self.update_cancel_btn.setVisible(False)
        self.update_cancel_btn.clicked.connect(self._cancel_update)
        h.addWidget(self.update_cancel_btn)
        self.update_bar.setVisible(False)
        return self.update_bar

    def _refresh_build_label(self):
        if not hasattr(self, "build_label"):
            return
        if not paths.FROZEN:
            root = up.git_root()
            self.build_label.setText("Running from source" + (f" ({root}). Check for updates runs git pull."
                                                               if root else "."))
            self.rollback_btn.setVisible(False)
            return
        b = up.current_build()
        self.build_label.setText(f"This build: {b.short}, {up.nice_date(b.built)}" + (f" from {b.ref}" if b.ref else "")
                                 if b else "This build has no build information (made before updates existed).")
        prev = up.previous_build()
        self.rollback_btn.setVisible(prev is not None)
        if prev is not None:
            self.rollback_btn.setToolTip(f"Swap back to build {prev.short}, kept from before the last update")

    def _show_update_result(self):
        if not paths.FROZEN:
            return
        res = up.take_result()
        if not res:
            return
        b = up.current_build()
        if res == "ok":
            msg = f"Updated to build {b.short if b else 'unknown'}." + (f" ({up.nice_date(b.built)})" if b else "")
        else:
            msg = "The update did not finish: " + res.removeprefix("failed:").strip()
        self.status.setText(msg)
        self._append(msg)
        app_log("update result: " + res)

    def _check_updates(self, manual: bool):
        if self._updating:
            return
        if not paths.FROZEN:
            self._update_from_source()
            return
        if manual:
            self.status.setText("Checking for updates...")

        def work():
            try:
                rel = up.fetch_release()
                self.later(lambda: self._update_checked(rel, manual))
            except up.UpdateError as e:
                err = str(e)
                app_log("update check: " + err)
                if manual:
                    self.later(lambda: self.status.setText("Update check failed: " + err))
        threading.Thread(target=work, daemon=True).start()

    def _update_checked(self, rel: up.Release, manual: bool):
        cur = up.current_build()
        if not up.is_update(cur, rel):
            self.update_bar.setVisible(False)
            if manual:
                self.status.setText(f"Splatrail is up to date (build {rel.short}).")
            return
        self.release = rel
        self.update_text.setText(f"<b>New build available</b>: {rel.short} from {up.nice_date(rel.published)}, "
                                 f"{installer_mb(rel.size)}. You have {cur.short if cur else 'an older build'}.")
        self.update_text.setToolTip(rel.notes)
        self.update_btn.setVisible(True)
        self.update_btn.setEnabled(True)
        self.update_bar.setVisible(True)
        if manual:
            self.status.setText("A new build is available: press Update and restart at the top.")

    def _start_update(self):
        rel = self.release
        if rel is None:
            return
        if self.job is not None:
            QMessageBox.information(self, "Update", "Wait for the current job to finish (or cancel it), then update.")
            return
        if not up.can_write():
            QMessageBox.warning(self, "Update", f"Splatrail cannot write to its own folder:\n{paths.APP_DIR}\n\n"
                                "Move the Splatrail folder somewhere you own (Documents, for example) and update "
                                f"from there, or download the zip by hand:\n{up.RELEASES_PAGE}")
            return
        if QMessageBox.question(
                self, "Update Splatrail",
                f"Download build {rel.short} ({installer_mb(rel.size)}) and restart Splatrail?\n\n"
                "Your settings and downloaded tools are kept. The current version is kept as a backup and "
                "Advanced > Updates can switch back to it.") != QMessageBox.Yes:
            return
        self._updating = True
        self._update_cancel = False
        self.run_btn.setEnabled(False)
        self.update_btn.setVisible(False)
        self.update_progress.setValue(0)
        self.update_progress.setVisible(True)
        self.update_cancel_btn.setVisible(True)
        self.update_text.setText(f"Downloading build {rel.short}...")

        def log(m):
            self.later(lambda: self._append(m))

        def progress(frac):
            self.later(lambda: self.update_progress.setValue(int(frac * 1000)))

        def work():
            try:
                z = up.download(rel, log=log, progress=progress, cancelled=lambda: self._update_cancel)
                self.later(lambda: (self.update_text.setText("Unpacking..."), self.update_progress.setMaximum(0)))
                up.stage(z, log=log)
                self.later(self._finish_update)
            except up.UpdateError as e:
                err = str(e)
                self.later(lambda: self._update_failed(err))
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {e}"
                app_log("update crashed: " + err)
                self.later(lambda: self._update_failed(err))
        threading.Thread(target=work, daemon=True).start()

    def _cancel_update(self):
        self._update_cancel = True
        self.update_text.setText("Cancelling...")

    def _update_failed(self, err: str):
        self._updating = False
        self.run_btn.setEnabled(self.job is None)
        self.update_progress.setVisible(False)
        self.update_progress.setMaximum(1000)
        self.update_cancel_btn.setVisible(False)
        self.update_btn.setVisible(True)
        self.update_text.setText(f"Update stopped: {err}")
        self._append("Update stopped: " + err)

    def _finish_update(self, source: str = "new"):
        if self.job is not None:  # a job was started meanwhile: never swap under it
            self._update_failed("a job started; update again when it finishes")
            return
        try:
            up.launch_swap(paths.APP_DIR, os.getpid(), source)
        except (up.UpdateError, OSError) as e:
            self._update_failed(str(e))
            return
        app_log(f"update: swap started from {source}, quitting")
        self.status.setText("Restarting to finish the update...")
        self.close()

    def _rollback(self):
        prev = up.previous_build()
        if prev is None:
            return
        if self.job is not None:
            QMessageBox.information(self, "Go back", "Wait for the current job to finish (or cancel it) first.")
            return
        if QMessageBox.question(self, "Go back to the previous version",
                                f"Restart Splatrail with build {prev.short}? The current build is kept as the "
                                "backup, so you can switch again.") != QMessageBox.Yes:
            return
        try:
            src = up.prepare_rollback()
        except OSError as e:
            QMessageBox.warning(self, "Go back", f"Could not prepare the previous version: {e}")
            return
        self._finish_update(src)

    def _update_from_source(self):
        root = up.git_root()
        if root is None:
            QMessageBox.information(self, "Update", "This copy was not cloned with git, so it cannot update "
                                    f"itself. Download the newest build from:\n{up.RELEASES_PAGE}")
            return
        if QMessageBox.question(self, "Update", f"Run git pull in {root}?") != QMessageBox.Yes:
            return
        self.status.setText("Running git pull...")

        def work():
            try:
                out = up.git_pull(root)
                self.later(lambda: (self._append(out), self.status.setText(
                    "Pulled the newest code. Close Splatrail and start it again to use it.")))
            except (up.UpdateError, OSError, subprocess.SubprocessError) as e:
                err = str(e)
                self.later(lambda: (self._append(err), self.status.setText("git pull failed (see the log).")))
        threading.Thread(target=work, daemon=True).start()

    def _build_viewer(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        bar = QHBoxLayout()
        bar.setContentsMargins(8, 4, 8, 4)
        self.viewer_note = QLabel("")
        self.viewer_note.setStyleSheet("color: #8d929b;")
        bar.addWidget(self.viewer_note, 1)
        browser = QPushButton("Open in browser")
        browser.setToolTip("The same viewer in your web browser, if it doesn't draw here")
        browser.clicked.connect(lambda: self.viewer and QDesktopServices.openUrl(QUrl(self.viewer.url)))
        bar.addWidget(browser)
        lay.addLayout(bar)
        self.web = None
        try:
            from PySide6.QtWebEngineWidgets import QWebEngineView
            self.web = QWebEngineView()
            self.web.titleChanged.connect(self._viewer_title)
            if self.viewer:
                self.web.setUrl(QUrl(self.viewer.url))
            lay.addWidget(self.web, 1)
        except Exception as e:  # noqa: BLE001 - no web engine: the browser button still works
            app_log(f"QtWebEngine unavailable: {e}")
            msg = QLabel("The built-in viewer is not available here. Use 'Open in browser' or 'Open in Brush'.")
            msg.setAlignment(Qt.AlignCenter)
            msg.setWordWrap(True)
            lay.addWidget(msg, 1)
        return box

    def _spin(self, lo, hi, key, tip, step=1):
        w = QSpinBox(minimum=lo, maximum=hi, singleStep=step)
        w.setToolTip(tip)
        w.valueChanged.connect(lambda v: self._set(key, v))
        return w

    def _dspin(self, lo, hi, key, tip, step=0.5):
        w = QDoubleSpinBox(minimum=lo, maximum=hi, singleStep=step, decimals=2)
        w.setToolTip(tip)
        w.valueChanged.connect(lambda v: self._set(key, v))
        return w

    def _check(self, label, key):
        w = QCheckBox(label)
        w.toggled.connect(lambda v: self._set(key, v))
        return w

    # ---- settings ----------------------------------------------------------------------------------
    def _load_into_widgets(self):
        s = self.s
        self._loading = True
        self.kind.setCurrentIndex(max(0, self.kind.findData(s["source_kind"])))
        self.source.set(s["source"])
        self.output.set(s["output"])
        self.preset.setCurrentIndex(int(s["preset"]))
        self.method.setCurrentIndex(int(s["method"]))
        self.matching.setCurrentIndex(int(s["matching"]))
        self.overlap.setValue(int(s["seq_overlap"]))
        self.loop.setChecked(bool(s["loop_detection"]))
        self.fps.setValue(float(s["fps"]))
        self.max_frames.setValue(int(s["max_frames"]))
        self.fisheye.setChecked(bool(s["fisheye"]))
        self.min_reg.setValue(float(s["min_registered"]))
        self.phone_mode.setCurrentIndex(int(s["phone_mode"]))
        self.views.setValue(int(s["views"]))
        self.view_fov.setValue(float(s["view_fov"]))
        self.view_size.setValue(int(s["view_size"]))
        self.view_pitch.setValue(float(s["view_pitch"]))
        self.mask.setChecked(bool(s["mask"]))
        self.op_yaw.setValue(float(s["op_yaw"]))
        self.osv_stab.setCurrentIndex(int(s["osv_stab"]))
        self.osv_quality.setCurrentIndex(int(s["osv_quality"]))
        self.osv_extra.setText(s["osv_extra"])
        self.train.setChecked(bool(s["train"]))
        self.steps.setValue(int(s["steps"]))
        self.max_res.setValue(int(s["max_resolution"]))
        self.max_splats.setValue(int(s["max_splats"]))
        self.brush_extra.setText(s["brush_extra"])
        self._loading = False
        self._refresh_problems()

    def _set(self, key, value):
        if getattr(self, "_loading", False):
            return
        self.s[key] = value
        save_settings(self.s)
        self._refresh_problems()

    def _kind_changed(self, _i):
        self._set("source_kind", self.kind.currentData())

    def _source_changed(self, value: str, guess: bool = False):
        if guess and value:
            k = inputs.guess_kind(value)
            if k is not None:
                value = inputs.normalise_source(value, k)
                self.kind.setCurrentIndex(self.kind.findData(k))
        self.source.set(value)
        self._set("source", value)
        if value and (not self.s["output"] or self._auto_output):
            out = inputs.default_output(value)
            self.output.set(out)
            self._set("output", out)
            self._auto_output = True

    _auto_output = False

    # ---- tools -------------------------------------------------------------------------------------
    def _detect_tools(self):
        for key in TOOL_KEYS:
            self.s[key] = tl.resolve(self.s.get(key, ""), key)
            e, st = self.tool_rows[key]
            e.setText(self.s[key])
            ok = tl.is_usable(self.s[key])
            st.setText("found" if ok else ("download on Run" if key in tl.INSTALLABLE else "missing"))
            st.setStyleSheet(f"color: {'#6dbb7a' if ok else '#8d929b'};")
        save_settings(self.s)
        self._refresh_problems()

    def _tool_edited(self, key, value):
        self.s[key] = value
        self._detect_tools()

    def _pick_tool(self, key):
        f, _ = QFileDialog.getOpenFileName(self, f"Pick {tl.TOOLS[key].label}", "", "Programs (*.exe);;All files (*)")
        if f:
            self._tool_edited(key, f)

    def _find_gpus(self):
        self.gpus = gp.list_gpus()
        self.later(self._fill_gpus)

    def _fill_gpus(self):
        self._loading = True
        for g in self.gpus:
            self.gpu.addItem(f"{g.index}: {g.name} ({g.memory_mb // 1024} GB)", g.index)
        i = self.gpu.findData(self.s.get("gpu", -1))
        self.gpu.setCurrentIndex(max(0, i))
        self._loading = False
        if len(self.gpus) > 1:
            b = gp.best(self.gpus)
            self._append(f"{len(self.gpus)} NVIDIA GPUs found; Auto uses {b.name} for COLMAP. Pick one under "
                         "Advanced > Training > GPU to force it for Brush too.")

    def _missing_downloads(self) -> list[str]:
        j = jobs.Jobs(self.s, lambda m: None, lambda *a, **k: None)
        return [k for k in j.needed() if not tl.is_usable(self.s.get(k, "")) and not tl.detect(k)
                and k in tl.INSTALLABLE]

    def _refresh_problems(self):
        if not hasattr(self, "problems"):
            return
        todo, missing = tl.run_problems(self.s, {k: self.s.get(k, "") for k in TOOL_KEYS})
        lines = list(todo) + [tl.missing_text(k) for k in missing if k not in tl.INSTALLABLE]
        dl = [tl.TOOLS[k].short for k in missing if k in tl.INSTALLABLE]
        html = "<br>".join(lines)
        if dl:
            html += ("<br>" if html else "") + (f"<span style='color:#8d929b'>The first Run also downloads "
                                                f"{', '.join(dl)}.</span>")
        self.problems.setText(html)
        self.run_btn.setEnabled(self.job is None and not todo
                                and not [k for k in missing if k not in tl.INSTALLABLE])

    # ---- picking -----------------------------------------------------------------------------------
    def _start_dir(self) -> str:
        src = self.source.text()
        return str(Path(src).parent) if src else str(Path.home())

    def _pick_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Pick a video, .osv clip or phone export", self._start_dir(),
                                           FILE_FILTER)
        if f:
            self._source_changed(f, guess=True)

    def _pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Pick a folder of photos, clips or a dataset", self._start_dir())
        if d:
            self._source_changed(d, guess=True)

    def _pick_output(self):
        d = QFileDialog.getExistingDirectory(self, "Pick the output folder", self.output.text() or self._start_dir())
        if d:
            self._auto_output = False
            self.output.set(d)
            self._set("output", d)

    def dragEnterEvent(self, e):  # noqa: N802
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):  # noqa: N802
        urls = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if not urls:
            return
        p = Path(urls[0])
        if p.suffix.lower() in (".ply", ".spz", ".splat", ".sog") and p.is_file():
            self._show_splat(p, p.name)
            return
        if self.job is None:
            self._source_changed(str(p), guess=True)

    # ---- running -----------------------------------------------------------------------------------
    def _run_clicked(self):
        self._start("run")

    def _start(self, kind: str, extra_settings: dict | None = None, reuse_images: bool = False,
               dataset: str | None = None, key: str = ""):
        if self.job is not None or self._updating:
            return
        settings = dict(self.s)
        settings.update(extra_settings or {})
        missing = self._missing_downloads() if kind == "run" else []
        if missing and settings.get("auto_install", True):
            names = "\n".join(f"  {inst.SOURCES[k].name} ({DOWNLOAD_SIZES.get(k, 'size unknown')})" for k in missing)
            if QMessageBox.question(self, "Download tools",
                                    f"Splatrail needs these tools and will download them once:\n\n{names}\n\n"
                                    f"They go to {paths.TOOLS_DIR}. Continue?") != QMessageBox.Yes:
                return
        out = Path(settings["output"]) if settings.get("output") else None
        spec = {"job": kind, "settings": settings, "dataset": dataset, "reuse_images": reuse_images, "key": key,
                "extra_logs": [str(out / "splatrail_run.log")] if out and kind != "install" else []}
        self.log.clear()
        self.log_lines = []
        self._append(f"Splatrail {__version__} · {time.strftime('%Y-%m-%d %H:%M')} · {kind}")
        self.report_box.setVisible(False)
        self.stable = br.StableFile()
        self.shown_step = -1
        self.eta = eta.Eta()
        self.progress.setValue(0)
        try:
            self.job = jp.JobProcess(spec)
        except Exception as e:  # noqa: BLE001
            self.job = None
            QMessageBox.critical(self, "Could not start", f"The job could not start: {e}")
            return
        self.job_kind, self.job_key = kind, key
        app_log(f"started job {kind}")
        self._busy(True)

    def _retry(self, change: dict | None):
        if change is None:  # train anyway, on the dataset that was aligned
            ds = (self.last_result or {}).get("dataset")
            self._start("train", {"train_anyway": True}, dataset=ds)
            return
        for k, v in change.items():
            self.s[k] = v
        save_settings(self.s)
        self._load_into_widgets()
        self._start("run", reuse_images=True)

    def _cancel(self):
        if self.job:
            self.job.cancel()
            self.status.setText("Cancelling...")

    def _busy(self, on: bool):
        self.run_btn.setEnabled(not on)
        self.cancel_btn.setEnabled(on)
        for w in (self.kind, self.source, self.output, self.preset):
            w.setEnabled(not on)
        if not on:
            self._refresh_problems()

    def _append(self, line: str):
        self.log_lines.append(line)
        self.log.appendPlainText(line)

    def _tick(self):
        job = self.job
        if job is None:
            return
        for line in job.new_lines():
            self._append(line)
            if self.eta:
                self.eta.feed(line)
        p = job.progress()
        if p:
            frac, status = p
            self.progress.setValue(int(frac * 1000))
            self.status.setText(status)
            if self.eta:
                self.eta.set_step(status.split(":")[0])
        if self.eta:
            self.eta_label.setText("   ".join(self.eta.lines()))
        if job.done():
            for line in job.new_lines():
                self._append(line)
            self._finished(job.result or {})

    def _finished(self, r: dict):
        self.job = None
        self.last_result = r
        if self.eta:
            self.eta.finish()
            self.eta_label.setText("   ".join(self.eta.lines()))
        status = r.get("status") or ("Done" if r.get("ok") else "Failed")
        self.status.setText(status)
        if r.get("error") and not r.get("ok"):
            self._append(f"ERROR: {r['error']}" if not r["error"].startswith("ERROR") else r["error"])
        if r.get("ok"):
            self.progress.setValue(1000)
        for key, path in (r.get("tools") or {}).items():
            if path:
                self.s[key] = path
        if self.job_kind == "install" and r.get("tool_path"):
            self.s[self.job_key] = r["tool_path"]
        self._detect_tools()
        self._show_report(r.get("report") or {}, needs_attention=bool(r.get("needs_attention")))
        if r.get("splat"):
            self._show_splat(Path(r["splat"]), f"Finished · {Path(r['splat']).name}")
        app_log(f"job {self.job_kind} finished: {status}")
        self._busy(False)
        if self.job_kind == "install" and r.get("ok") and getattr(self, "_install_queue", None):
            QTimer.singleShot(200, self._next_install)
            return
        QApplication.alert(self)

    def _show_report(self, rep: dict, needs_attention: bool):
        if not rep or not rep.get("total"):
            self.report_box.setVisible(False)
            return
        frac = rep.get("fraction", 0.0)
        colour = "#6dbb7a" if frac >= 0.8 else ("#e0a84a" if frac >= 0.5 else "#e06c6c")
        txt = (f"<b style='color:{colour}'>{rep['registered']} of {rep['total']} frames aligned ({frac:.0%})</b>"
               f" · {rep.get('points', 0):,} points")
        if rep.get("pieces", 1) > 1:
            txt += f"<br>The scene split into {rep['pieces']} pieces (the camera lost track); the biggest was used."
        if needs_attention:
            txt += "<br>Stopped before training. Try a retry below, or train on what aligned."
        elif frac < 0.8:
            txt += "<br>Some frames did not align. Training used the rest; a retry may cover more of the scene."
        warn = [t for lvl, t in rep.get("issues", []) if lvl in ("warn", "error")]
        if warn:
            txt += "<br><span style='color:#8d929b'>" + "<br>".join(warn[:4]) + "</span>"
        self.report_text.setText(txt)
        self.failed_list.clear()
        self.failed_list.addItems(rep.get("failed", []))
        if rep.get("failed_count", 0) > len(rep.get("failed", [])):
            self.failed_list.addItem(f"... {rep['failed_count'] - len(rep['failed'])} more")
        self.retry_btns[-1].setVisible(bool((self.last_result or {}).get("dataset")))
        self.report_box.setVisible(True)

    # ---- viewer ------------------------------------------------------------------------------------
    def _viewer_title(self, title: str):
        if "no-webgl2" in title:
            self.viewer_note.setText("No GPU drawing in the built-in view on this PC: use 'Open in browser'.")

    def _show_splat(self, path: Path, label: str):
        if self.viewer:
            self.viewer.state.show(path, label)
        self.viewer_note.setText(label)

    def _update_viewer(self):
        """While Brush trains, show each new export once it has stopped growing."""
        if self.job is None or self.job_kind not in ("run", "train") or not self.s.get("output"):
            return
        found = self.stable.latest_ready(Path(self.s["output"]) / "splat_steps")
        if found and found[0] != self.shown_step:
            self.shown_step = found[0]
            self._show_splat(found[1], f"Training · step {found[0]:,}")

    def _current_splat(self) -> Path | None:
        if self.viewer and self.viewer.state.current():
            return self.viewer.state.current()
        out = self.s.get("output")
        if out:
            found = br.exports(Path(out) / "splat_steps")
            if found:
                return found[-1][1]
        return None

    def _open_in_brush(self):
        ply = self._current_splat()
        brush = self.s.get("brush", "")
        if not tl.is_usable(brush):
            QMessageBox.information(self, "Brush not found", "Brush is downloaded on the first Run. You can also "
                                    "pick brush_app.exe under Advanced > Tools.")
            return
        if ply is None:
            QMessageBox.information(self, "No splat yet", "Run first, or drop a .ply on the window.")
            return
        subprocess.Popen(br.open_in_brush_command(brush, ply), cwd=str(ply.parent))

    def _show_in_folder(self):
        ply = self._current_splat()
        target = ply or (Path(self.s["output"]) if self.s.get("output") else None)
        if target and target.exists():
            open_folder(target)

    def _view_ply(self):
        f, _ = QFileDialog.getOpenFileName(self, "Open a splat", self.s.get("output") or str(Path.home()),
                                           "Splats (*.ply *.spz *.splat *.sog)")
        if f:
            self._show_splat(Path(f), Path(f).name)

    def _copy_log(self):
        text = "\n".join(self.log_lines)
        extra = f"\n\n--- app ---\nSplatrail {__version__}, frozen={paths.FROZEN}, data={paths.DATA_DIR}\n"
        QGuiApplication.clipboard().setText(text + extra)
        self.status.setText("Log copied to the clipboard.")

    def _download_missing(self):
        missing = [k for k in TOOL_KEYS if k in tl.INSTALLABLE and not tl.is_usable(self.s.get(k, ""))]
        if not missing:
            QMessageBox.information(self, "Tools", "Every tool Splatrail can download is already here.")
            return
        self._install_queue = list(missing)
        self._next_install()

    def _next_install(self):
        if not getattr(self, "_install_queue", None) or self.job is not None:
            return
        key = self._install_queue.pop(0)
        self._start("install", key=key)

    def closeEvent(self, e):  # noqa: N802
        if self.job is not None:
            if QMessageBox.question(self, "Quit", "A job is running. Stop it and quit?") != QMessageBox.Yes:
                e.ignore()
                return
            self.job.cancel()
            deadline = time.monotonic() + 5
            while not self.job.done() and time.monotonic() < deadline:
                time.sleep(0.2)
            if not self.job.done():
                self.job.kill_tree()
        save_settings(self.s)
        e.accept()


def main(argv: list[str] | None = None) -> int:
    app = QApplication(argv or sys.argv)
    app.setApplicationName("Splatrail")
    app.setStyle("Fusion")
    icon = paths.RES_DIR / "splatrail" / "icon.png"
    if not icon.exists():
        icon = paths.PKG_DIR / "icon.png"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))

    def excepthook(t, v, tb):
        import traceback
        text = "".join(traceback.format_exception(t, v, tb))
        app_log("UNCAUGHT " + text)
        try:
            QMessageBox.critical(None, "Splatrail error", f"Something went wrong:\n\n{v}\n\nDetails are in {paths.APP_LOG}")
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = excepthook
    viewer = None
    try:
        viewer = ViewerServer().start()
    except OSError as e:
        app_log(f"viewer server failed: {e}")
    w = MainWindow(viewer)
    w.show()
    if viewer and not viewer.vendor_ready():
        w._append("Downloading the viewer (first run from source)...")

        def fetch():
            try:
                import fetch_vendor  # desktop/fetch_vendor.py, on sys.path when run from source
                fetch_vendor.fetch(viewer.root / "vendor", log=lambda m: None)
                w.later(lambda: (w._append("Viewer ready."), w.web and w.web.reload()))
            except Exception as e:  # noqa: BLE001
                err = str(e)
                w.later(lambda: w._append(f"Could not download the viewer: {err}"))
        threading.Thread(target=fetch, daemon=True).start()
    app_log(f"started Splatrail {__version__} frozen={paths.FROZEN}")
    code = app.exec()
    if viewer:
        viewer.stop()
    return code
