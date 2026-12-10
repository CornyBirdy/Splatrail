"""Build the portable Windows zip: python packaging/build_windows.py [--no-brush]

1. viewer JavaScript (fetch_vendor.py)    2. PyInstaller one-folder build (Splatrail.exe)
3. Brush, pinned, into Splatrail/tools/brush/ (through the app's own installer, checksum checked)
4. licences and a short README             5. dist/Splatrail-<version>-windows-x64.zip

COLMAP, FFmpeg and OpenOSV are not bundled: the app downloads them on the first Run that needs them
(COLMAP alone is 400 MB, and the common FFmpeg builds are GPL).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]  # desktop/
sys.path.insert(0, str(HERE))

import fetch_vendor  # noqa: E402
from splatrail import __version__  # noqa: E402
from splatrail.core import installer, updater  # noqa: E402

README = """Splatrail {version}
====================

Double-click Splatrail.exe to start. Drop a video, an Osmo 360 .osv clip, a folder of photos, a Splatrail
phone export or a COLMAP dataset on the window, press Run, and watch the splat appear.

The first Run downloads COLMAP (about 400 MB) and FFmpeg into %LOCALAPPDATA%\\Splatrail\\tools, and
OpenOSV too if you use .osv clips. Brush (the trainer) is already inside this folder.

Keep this folder together: Splatrail.exe needs _internal and tools next to it.
To update, press "Update" in the app (or Advanced > Updates). It downloads the newest build into _update,
swaps the files on restart and keeps the old version in _update\\previous. Your settings and the
downloaded tools are kept.
Problems: press "Copy log" in the app and paste the log into an issue at
https://github.com/CornyBirdy/Splatrail/issues
"""

THIRD_PARTY = """Third-party software in this folder
===================================

Brush {brush_tag} (tools/brush): Apache License 2.0, https://github.com/ArthurBrussee/brush
Spark 2.4.0 (viewer): MIT, https://github.com/sparkjsdev/spark (licence in _internal/splatrail/viewer/vendor)
three.js 0.180.0 (viewer): MIT, https://github.com/mrdoob/three.js (licence in the same folder)
Qt 6 / PySide6 6.12.1: LGPL v3, https://www.qt.io and https://wiki.qt.io/Qt_for_Python (unmodified DLLs)
Python {py}: PSF License, https://www.python.org
Pillow: MIT-CMU licence, https://python-pillow.org

Downloaded on first use, not shipped here: COLMAP (BSD), FFmpeg (gyan.dev builds, GPL), OpenOSV.
"""


def _git(*args) -> str:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, cwd=HERE, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def main():
    no_brush = "--no-brush" in sys.argv
    dist = HERE / "dist"
    app = dist / "Splatrail"
    print("1/5 viewer files")
    if not fetch_vendor.ready():
        fetch_vendor.fetch()
    print("2/5 PyInstaller")
    if app.exists():
        shutil.rmtree(app)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", str(dist),
                    "--workpath", str(HERE / "build"), str(HERE / "packaging" / "splatrail.spec")], check=True,
                   cwd=HERE)
    if not no_brush:
        print("3/5 Brush")
        installer.install("brush", print, tools_dir=app / "tools")
    print("4/5 licences")
    shutil.copy2(HERE.parent / "LICENSE", app / "LICENSE.txt")
    (app / "README.txt").write_text(README.format(version=__version__), encoding="utf-8")
    (app / "THIRD-PARTY.txt").write_text(THIRD_PARTY.format(brush_tag=installer.BRUSH_TAG,
                                                            py=sys.version.split()[0]), encoding="utf-8")
    brush_dir = app / "tools" / "brush"
    for lic in brush_dir.rglob("LICENSE*") if brush_dir.exists() else []:
        print("  Brush licence:", lic)
    commit = os.environ.get("GITHUB_SHA") or _git("rev-parse", "HEAD")
    ref = os.environ.get("GITHUB_REF_NAME") or _git("rev-parse", "--abbrev-ref", "HEAD")
    updater.write_build_info(app, commit, ref, __version__)
    print(f"  build {commit[:7]} from {ref}")
    print("5/5 zip")
    zpath = dist / f"Splatrail-{__version__}-windows-x64.zip"
    zpath.unlink(missing_ok=True)
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in sorted(app.rglob("*")):
            if f.is_file():
                z.write(f, Path("Splatrail") / f.relative_to(app))
    print(f"Built {zpath} ({zpath.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
