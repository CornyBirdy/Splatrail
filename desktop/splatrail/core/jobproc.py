"""Start a job as a separate process (core/worker.py) and follow it from the window's timer.

The window polls the files the worker writes (log.txt, progress.txt, result.json) a few times a second.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import paths

JOB_DIR = paths.JOBS_DIR / "current"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


class JobProcess:
    def __init__(self, spec: dict, job_dir: Path | None = None, command: list[str] | None = None):
        self.dir = job_dir or JOB_DIR
        if self.dir.exists():
            shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "job.json").write_text(json.dumps(spec), encoding="utf-8")
        self._log_pos = 0
        self._partial = b""
        self.cancel_at: float | None = None
        self.result: dict | None = None
        self.proc = subprocess.Popen(command or paths.worker_command(self.dir), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     creationflags=NO_WINDOW)

    def new_lines(self) -> list[str]:
        try:
            with open(self.dir / "log.txt", "rb") as f:
                f.seek(self._log_pos)
                data = f.read()
        except OSError:
            return []
        self._log_pos += len(data)
        data = self._partial + data
        *lines, self._partial = data.split(b"\n")
        return [x.decode("utf-8", "replace").rstrip("\r") for x in lines]

    def progress(self) -> tuple[float, str] | None:
        try:
            frac, status = (self.dir / "progress.txt").read_text(encoding="utf-8").split("|", 1)
            return float(frac), status
        except (OSError, ValueError):
            return None

    def done(self) -> bool:
        """True once the process has exited; self.result is then set (a failure result if it crashed)."""
        if self.result is not None:
            return True
        code = self.proc.poll()
        if code is None:
            if self.cancel_at and time.monotonic() - self.cancel_at > 10:
                self.kill_tree()
            return False
        try:
            self.result = json.loads((self.dir / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            crash = ""
            try:
                crash = (self.dir / "crash.txt").read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                pass
            status = "Cancelled" if self.cancel_at else f"Failed: the worker process stopped (exit code {code})"
            self.result = {"ok": False, "status": status, "error": crash, "dataset": None, "scores": [],
                           "tool_path": "", "report": {}, "splat": None, "tools": {},
                           "needs_attention": False}
        return True

    def cancel(self):
        if self.cancel_at is None:
            self.cancel_at = time.monotonic()
            try:
                (self.dir / "cancel").write_text("1")
            except OSError:
                self.kill_tree()

    def kill_tree(self):
        """Last resort: the worker and the tool it started (taskkill /T on Windows)."""
        if self.proc.poll() is not None:
            return
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True,
                           creationflags=NO_WINDOW)
        else:
            self.proc.kill()
