"""Runs one job in its own Python process, outside LichtFeld Studio (the way SplatReady runs its pipeline).

    python worker.py <job_dir>

<job_dir>/job.json  {"job": "prepare" | "check" | "prune" | "install", "settings": {...},
                     "dataset": "...", "key": "colmap", "extra_logs": ["...run.log"]}
Writes, all plain text so a crash still leaves evidence:
<job_dir>/log.txt       every log line, flushed as it is written (also appended to each extra_logs file)
<job_dir>/progress.txt  "<fraction>|<status>"
<job_dir>/result.json   at the end: {"ok", "status", "error", "dataset", "scores", "tool_path"}
<job_dir>/crash.txt     Python's faulthandler output if this process itself crashes
Cancel: the panel creates <job_dir>/cancel; this process then stops the running tool.
"""
from __future__ import annotations

import dataclasses
import faulthandler
import json
import sys
import threading
import time
import traceback
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from core import installer, jobs, pipeline as pl  # noqa: E402


class Output:
    def __init__(self, job_dir: Path, extra_logs: list[str]):
        self.dir = job_dir
        self.files = [open(job_dir / "log.txt", "a", encoding="utf-8")]
        for p in extra_logs:
            try:
                Path(p).parent.mkdir(parents=True, exist_ok=True)
                f = open(p, "a", encoding="utf-8")
                f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
                self.files.append(f)
            except OSError:
                pass
        self.status, self.progress = "Starting", 0.0
        self.lock = threading.Lock()

    def log(self, msg: str):
        with self.lock:
            for f in self.files:
                try:
                    f.write(msg + "\n")
                    f.flush()
                except OSError:
                    pass

    def set(self, status=None, progress=None):
        if status is not None:
            self.status = status
        if progress is not None:
            self.progress = progress
        tmp = self.dir / "progress.tmp"
        try:
            tmp.write_text(f"{self.progress:.4f}|{self.status}", encoding="utf-8")
            tmp.replace(self.dir / "progress.txt")
        except OSError:
            pass


def watch_cancel(job_dir: Path, runner: pl.Runner):
    while not runner.cancelled:
        if (job_dir / "cancel").exists():
            runner.cancel()
            return
        time.sleep(0.3)


def run(job_dir: Path) -> dict:
    spec = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    out = Output(job_dir, spec.get("extra_logs", []))
    runner = pl.Runner(out.log)
    threading.Thread(target=watch_cancel, args=(job_dir, runner), daemon=True).start()
    result = {"ok": False, "status": "", "error": "", "dataset": None, "scores": [], "tool_path": "", "info": None}
    try:
        if spec["job"] == "install":
            key = spec["key"]
            out.set(f"Installing {installer.SOURCES[key].name}", 0.0)
            result["tool_path"] = installer.install(key, out.log, lambda f: out.set(progress=f),
                                                    lambda: runner.cancelled)
        else:
            j = jobs.Jobs(spec["settings"], out.log, out.set, spec.get("dataset"))
            {"prepare": j._job_prepare, "check": j._job_check, "prune": j._job_prune}[spec["job"]](runner)
            result["dataset"] = str(j._dataset_root()) if j._dataset_root() else None
            result["scores"] = [dataclasses.asdict(x) for x in j._scores]
            if j._info is not None:  # the panel shows this as is; it no longer re-reads the dataset itself
                result["info"] = {"ok": j._info.ok, "binary_model": j._info.binary_model,
                                  "issues": [[i.level, i.text] for i in j._info.issues]}
        result["ok"], result["status"] = True, "Done"
        out.set("Done", 1.0)
    except pl.Cancelled:
        result["status"] = "Cancelled"
        out.log("Cancelled.")
    except installer.InstallError as e:
        result["status"] = "Cancelled" if runner.cancelled else f"Failed: {e}"
        result["error"] = str(e)
        out.log(f"ERROR: {e}")
    except RuntimeError as e:  # raised on purpose with a plain-language message: no traceback needed
        result["status"], result["error"] = f"Failed: {e}", str(e)
        out.log(f"ERROR: {e}")
    except Exception as e:
        result["status"], result["error"] = f"Failed: {e}", str(e)
        out.log(f"ERROR: {e}")
        out.log(traceback.format_exc().rstrip())
    out.set(result["status"])
    return result


def main():
    job_dir = Path(sys.argv[1])
    with open(job_dir / "crash.txt", "w") as crash:
        faulthandler.enable(file=crash)
        result = run(job_dir)
        tmp = job_dir / "result.tmp"
        tmp.write_text(json.dumps(result), encoding="utf-8")
        tmp.replace(job_dir / "result.json")
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
