"""Windows only: run the real in-place update script against copies of the packaged app.

python packaging/update_smoke.py dist/Splatrail

1. Update: a copy of the app is swapped for a "new" copy while a Splatrail.exe from that folder is still
   running (the script must wait for it), then checked: new files in place, old ones in _update/previous.
2. Go back: the previous version is swapped back in.
3. A move that fails half way (a file held open) must put every old file back.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from splatrail.core import updater as up  # noqa: E402


def swap(app: Path, pid: int = 0, source: str = "new") -> tuple[int, str]:
    cmd = up.swap_command(app, pid, source, restart=False)
    t0 = time.monotonic()
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    took = time.monotonic() - t0
    result = up.take_result(app)
    log = (app / "_update" / "update.log").read_text(encoding="utf-8", errors="replace") \
        if (app / "_update" / "update.log").exists() else ""
    print(f"  swap from {source}: exit {r.returncode} in {took:.1f}s, result {result!r}")
    if r.stdout.strip() or r.stderr.strip():
        print("  output:", (r.stdout + r.stderr).strip()[-1500:])
    print("  log:", log.strip().splitlines()[-3:])
    return r.returncode, result


def commit_of(folder: Path) -> str:
    return json.loads((folder / up.BUILD_INFO).read_text(encoding="utf-8"))["commit"]


def check(cond: bool, what: str):
    print(("  ok    " if cond else "  FAIL  ") + what)
    if not cond:
        raise SystemExit(1)


def real_app(dist_app: Path, tmp: Path):
    print("1. update the packaged app while it is running")
    app = tmp / "My Splatrail"          # a space in the path on purpose
    shutil.copytree(dist_app, app)
    old_commit = commit_of(app)
    new = app / "_update" / "new"
    shutil.copytree(dist_app, new)
    (new / up.BUILD_INFO).write_text(json.dumps({"commit": "smoke-new", "ref": "smoke"}), encoding="utf-8")
    (new / "only-in-new.txt").write_text("new")
    (app / "only-in-old.txt").write_text("old")
    # The real window, running from this folder; it is closed 8 s later, as if the user quit.
    proc = subprocess.Popen([str(app / up.EXE)])
    time.sleep(3)
    check(proc.poll() is None, "Splatrail window is running")
    killer = threading.Timer(8, proc.kill)
    killer.start()
    t0 = time.monotonic()
    code, result = swap(app, proc.pid)
    killer.cancel()
    check(proc.poll() is not None and time.monotonic() - t0 > 6, "the script waited for Splatrail to close")
    check(code == 0 and result == "ok", "swap reported ok")
    check(commit_of(app) == "smoke-new", "new build in place")
    check((app / "only-in-new.txt").exists() and not (app / "only-in-old.txt").exists(), "old files moved out")
    prev = app / "_update" / "previous"
    check((prev / up.EXE).exists() and commit_of(prev) == old_commit, "old build kept in _update/previous")
    check((prev / "only-in-old.txt").exists(), "backup is complete")
    check(not new.exists(), "staging folder cleaned up")
    check(up.previous_build(app) is not None, "app sees the previous build")

    print("2. go back to the previous version")
    src = up.prepare_rollback(app)
    code, result = swap(app, 0, src)
    check(code == 0 and result == "ok", "rollback reported ok")
    check(commit_of(app) == old_commit, "old build back in place")
    check(commit_of(prev) == "smoke-new", "the replaced build is now the backup")
    out = subprocess.run([str(app / up.EXE), "--selftest", str(tmp / "after.json")], timeout=600)
    check(out.returncode == 0, "the swapped-back app still passes its self-test")


def failing_swap(tmp: Path):
    print("3. a move fails half way: everything must be put back")
    app = tmp / "fake"
    (app / "sub").mkdir(parents=True)
    (app / up.EXE).write_text("old exe")
    (app / "a.txt").write_text("old a")
    (app / "sub" / "b.txt").write_text("old b")
    new = app / "_update" / "new"
    new.mkdir(parents=True)
    (new / up.EXE).write_text("new exe")
    (new / "a.txt").write_text("new a")
    (new / "c.txt").write_text("new c")
    held = open(new / "c.txt", "rb")  # Python opens without FILE_SHARE_DELETE: the move of c.txt fails
    try:
        code, result = swap(app)
    finally:
        held.close()
    check(code == 1 and result.startswith("failed"), "swap reported the failure")
    check((app / up.EXE).read_text() == "old exe" and (app / "a.txt").read_text() == "old a"
          and (app / "sub" / "b.txt").read_text() == "old b", "old files are back")
    check(not (app / "c.txt").exists(), "no new files left behind")
    check((new / up.EXE).read_text() == "new exe" and (new / "a.txt").exists(), "new files back in staging")


def main():
    if sys.platform != "win32":
        print("Windows only")
        return 0
    dist_app = Path(sys.argv[1]).resolve()
    tmp = Path(tempfile.mkdtemp(prefix="splatrail-update-"))
    failing_swap(tmp)
    real_app(dist_app, tmp)
    print("update smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
