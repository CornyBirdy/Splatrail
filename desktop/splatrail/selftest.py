"""`Splatrail.exe --selftest <report.json>`: checks a build works on a real Windows machine without a GPU.

The GitHub build runs it on the packaged app. It checks that everything imports inside the frozen exe, the
viewer page loads in the built-in web view, a job runs in a separate process through `--worker`, and the
bundled Brush answers --help with the flags Splatrail expects. Each check is recorded; the exit code is 0
only when all required checks pass.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path


def _check_worker(report: dict):
    """A real job (dataset check) in a separate process via the frozen exe's --worker mode."""
    from PIL import Image

    from .core import jobproc as jp
    from .core import jobs
    from .core import tools as tl
    tmp = Path(tempfile.mkdtemp(prefix="splatrail-selftest-"))
    ds = tmp / "ds"
    (ds / "images").mkdir(parents=True)
    (ds / "sparse" / "0").mkdir(parents=True)
    lines = []
    for i in range(12):
        name = f"{i:04d}.jpg"
        Image.new("RGB", (64, 48), (i * 20 % 255, 80, 160)).save(ds / "images" / name)
        lines += [f"{i + 1} 1 0 0 0 {i * 0.1} 0 0 1 {name}", ""]
    (ds / "sparse" / "0" / "cameras.txt").write_text("1 PINHOLE 64 48 50 50 32 24\n")
    (ds / "sparse" / "0" / "images.txt").write_text("\n".join(lines) + "\n")
    (ds / "sparse" / "0" / "points3D.txt").write_text("1 0 0 1 10 20 30 0.5\n")
    s = dict(jobs.DEFAULTS, source_kind=tl.DATASET, source=str(ds), output=str(tmp / "out"))
    job = jp.JobProcess({"job": "check", "settings": s, "dataset": str(ds)}, job_dir=tmp / "job")
    deadline = time.monotonic() + 120
    while not job.done() and time.monotonic() < deadline:
        time.sleep(0.2)
    if not job.done():
        job.kill_tree()
        raise RuntimeError("worker did not finish in 120 s")
    r = job.result or {}
    log = (tmp / "job" / "log.txt").read_text(encoding="utf-8", errors="replace") if (tmp / "job" / "log.txt").exists() else ""
    report["worker_log_tail"] = log[-800:]
    if not r.get("ok"):
        raise RuntimeError(f"worker failed: {r.get('status')} {r.get('error')}")
    report["worker_registered"] = r.get("report", {}).get("registered")


def _check_brush(report: dict):
    from .core import brush as br
    from .core import tools as tl
    exe = tl.detect("brush")
    report["brush_path"] = exe
    if not exe:
        raise RuntimeError("bundled Brush not found")
    flags, text = br.probe(exe, timeout=120)
    report["brush_help_head"] = text[:1500]
    report["brush_steps_flag"] = flags.steps
    if not flags.known:
        raise RuntimeError("brush --help did not list --export-every")


def _check_viewer(report: dict, seconds: float = 45):
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtWidgets import QApplication

    from .viewer_server import ViewerServer
    app = QApplication.instance() or QApplication(sys.argv[:1])
    from PySide6.QtWebEngineWidgets import QWebEngineView
    srv = ViewerServer().start()
    report["viewer_vendor"] = srv.vendor_ready()
    view = QWebEngineView()
    view.resize(800, 600)
    titles = []
    view.titleChanged.connect(titles.append)
    view.setUrl(QUrl(srv.url))
    view.show()
    t0 = time.monotonic()

    def poll():
        if any(t.startswith("splatrail-viewer:") for t in titles) or time.monotonic() - t0 > seconds:
            app.quit()

    timer = QTimer(interval=250, timeout=poll)
    timer.start()
    app.exec()
    srv.stop()
    report["viewer_titles"] = titles[-5:]
    if not any(t.startswith("splatrail-viewer:") for t in titles):
        raise RuntimeError("viewer page did not start (no script ran)")


def _check_build(report: dict):
    """The packaged app knows its commit (the updater compares it with GitHub's newest build)."""
    from .core import updater as up
    b = up.current_build()
    if b is None or not b.commit:
        raise RuntimeError("build_info.json missing next to the exe")
    report["build"] = {"commit": b.commit, "ref": b.ref, "built": b.built}
    up.swap_command(Path(tempfile.mkdtemp(prefix="splatrail-swap-")), 0)  # the swap script can be written


def run(report_path: str) -> int:
    report: dict = {"checks": {}, "python": sys.version, "frozen": bool(getattr(sys, "frozen", False))}
    from . import __version__
    from .core import paths
    report["version"] = __version__
    report["app_dir"] = str(paths.APP_DIR)
    required = ["imports", "worker", "viewer"]
    checks = [("imports", lambda rep: __import__("splatrail.ui")),
              ("worker", _check_worker),
              ("viewer", _check_viewer),
              ("brush", _check_brush),
              ("build", _check_build)]
    if os.environ.get("SPLATRAIL_SELFTEST_REQUIRE_BRUSH"):
        required.append("brush")
    if paths.FROZEN:
        required.append("build")
    for name, fn in checks:
        try:
            fn(report)
            report["checks"][name] = "ok"
        except Exception as e:  # noqa: BLE001
            report["checks"][name] = f"FAILED: {e}"
            report.setdefault("tracebacks", {})[name] = traceback.format_exc()
    ok = all(report["checks"].get(k) == "ok" for k in required)
    report["ok"] = ok
    Path(report_path).write_text(json.dumps(report, indent=1), encoding="utf-8")
    return 0 if ok else 1
