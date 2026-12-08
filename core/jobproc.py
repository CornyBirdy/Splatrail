"""Start core/worker.py as a separate process and follow it from the panel's draw() calls.

No Python threads run inside LichtFeld for a job: the panel polls files the worker writes
(log.txt, progress.txt, result.json) a few times a second, like SplatReady polls its runner.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
WORKER = PLUGIN_DIR / "core" / "worker.py"
JOB_DIR = Path.home() / ".lichtfeld" / "splatrail_prep_job"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def find_python(plugin_dir: Path = PLUGIN_DIR) -> str | None:
    """The plugin's venv Python (LichtFeld creates it to install Pillow), as SplatReady does, else a real
    python executable next to the one LichtFeld embeds. Never LichtFeld's own .exe."""
    cands = [plugin_dir / ".venv" / "Scripts" / "python.exe", plugin_dir / ".venv" / "bin" / "python"]
    for attr in ("_base_executable", "executable"):
        exe = getattr(sys, attr, "") or ""
        if exe:
            cands.append(Path(exe))
    for base in {Path(sys.prefix), Path(sys.base_prefix)}:
        cands += [base / "python.exe", base / "bin" / "python.exe", base / "bin" / "python3", base / "bin" / "python"]
    for c in cands:
        if c.is_file() and c.name.lower().startswith("python"):
            return str(c)
    return None


class JobProcess:
    def __init__(self, python: str, spec: dict, job_dir: Path | None = None):
        self.dir = job_dir or JOB_DIR
        if self.dir.exists():
            shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "job.json").write_text(json.dumps(spec), encoding="utf-8")
        self._log_pos = 0
        self._partial = b""
        self.cancel_at: float | None = None
        self.result: dict | None = None
        self.proc = subprocess.Popen([python, str(WORKER), str(self.dir)], stdin=subprocess.DEVNULL,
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
                           "tool_path": ""}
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


def colmap_probe_start(colmap: str, out_file: Path | None = None):
    """`colmap help` as a background process writing to a file; read it later with colmap_probe_poll."""
    out_file = out_file or (Path.home() / ".lichtfeld" / "splatrail_prep_colmap_help.txt")
    try:
        out_file.parent.mkdir(parents=True, exist_ok=True)
        with open(out_file, "wb") as f:
            proc = subprocess.Popen([colmap, "help"], stdin=subprocess.DEVNULL, stdout=f,
                                    stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        return proc, out_file
    except OSError:
        return None


def colmap_probe_poll(probe) -> str | None:
    """`colmap help` output once it has finished (or "" if it couldn't start), else None."""
    if probe is None:
        return ""
    proc, out_file = probe
    if proc.poll() is None:
        return None
    try:
        return out_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
