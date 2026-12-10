"""Finding the external tools, and working out which ones a run needs.

Pure Python so it can be tested without Windows or a GPU.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from . import osv360 as osv
from . import paths
from . import pipeline as pl

# Source types. The numbers are what settings files from earlier versions stored, so they stay fixed.
DATASET, VIDEO, PHOTOS, OSV360, PHONE = 0, 1, 2, 3, 4
# Order shown in the Input type dropdown: most common first.
MODE_ORDER = [VIDEO, OSV360, PHOTOS, PHONE, DATASET]
MODE_LABELS = {
    VIDEO: "Video (phone, drone, camera)",
    OSV360: "360 video (Osmo 360 .osv or equirect .mp4)",
    PHOTOS: "Folder of photos",
    PHONE: "Splatrail phone capture (export from the Android app)",
    DATASET: "Aligned COLMAP dataset (skip straight to training)",
}

GLOMAP, COLMAP, REALITYSCAN = 0, 1, 2
METHOD_LABELS = ["GLOMAP (default, fastest)", "COLMAP (classic)", "RealityScan"]


@dataclass(frozen=True)
class Tool:
    key: str
    label: str
    name: str  # executable name for PATH lookup
    install: str  # one line: where to get it
    short: str = ""  # row label in Tool paths

    def __post_init__(self):
        if not self.short:
            object.__setattr__(self, "short", self.label.split(" (")[0])


TOOLS = {
    "ffmpeg": Tool("ffmpeg", "FFmpeg (ffmpeg.exe)", "ffmpeg",
                   "Install with: winget install Gyan.FFmpeg"),
    "osvtool": Tool("osvtool", "OpenOSV (osvtool.exe)", "osvtool",
                    "Get OpenOSV from github.com/Kemerd/OpenOSV/releases and pick cli\\osvtool.exe"),
    "colmap": Tool("colmap", "COLMAP (colmap.exe)", "colmap",
                   "Get the CUDA build from github.com/colmap/colmap/releases and pick bin\\colmap.exe"),
    "glomap": Tool("glomap", "glomap.exe (only for COLMAP 3.x)", "glomap",
                   "Not needed with COLMAP 4.0+, which has GLOMAP built in", short="glomap (3.x)"),
    "realityscan": Tool("realityscan", "RealityScan (RealityScan.exe)", "RealityScan",
                        "Install RealityScan from the Epic Games Launcher"),
    "brush": Tool("brush", "Brush (brush_app.exe)", "brush_app",
                  "Get brush-app-x86_64-pc-windows-msvc.zip from github.com/ArthurBrussee/brush/releases"),
}

SPLATREADY_CONFIG = Path.home() / ".lichtfeld" / "plugins" / "splat_ready" / "pipeline_config.json"
_SPLATREADY_KEYS = {"colmap": "colmap_exe_path", "realityscan": "realityscan_exe_path"}


def _home_bases(home: Path, drive: Path) -> tuple[list[Path], list[Path]]:
    """Folders people unzip tools into. Deep = also look one folder further down."""
    deep = [home / "Downloads", home / "Desktop", home / "Documents", home]
    shallow = [drive, drive / "Program Files", drive / "tools", drive / "Tools"]
    return deep, shallow


def _globbed(patterns_deep: list[str], patterns_shallow: list[str], home: Path, drive: Path) -> list[str]:
    deep, shallow = _home_bases(home, drive)
    out: list[str] = []
    for base in deep:
        for p in patterns_deep:
            out += glob.glob(str(base / p))
    for base in shallow:
        for p in patterns_shallow:
            out += glob.glob(str(base / p))
    return sorted(set(out), reverse=True)  # newest-looking version folder first


INSTALLED_EXE = {"colmap": ("colmap.exe",), "osvtool": ("osvtool.exe",), "ffmpeg": ("ffmpeg.exe",),
                 "brush": ("brush_app.exe", "brush.exe")}


def installed_by_plugin(key: str, tools_dir: Path | None = None) -> list[str]:
    """Copies an Install button unzipped into <tools_dir>/<key>/<zip name>/... (Splatrail's own tools folder,
    the zip's bundled tools folder, or the Splatrail Prep plugin's folder: they share this layout)."""
    from . import installer
    base = (tools_dir or installer.TOOLS_DIR) / key
    found: list[str] = []
    for exe in INSTALLED_EXE.get(key, ()):
        found += glob.glob(str(base / "**" / exe), recursive=True)
    return sorted(set(found), key=lambda p: (Path(p).parent.name.lower() not in ("bin", "cli"), len(Path(p).parts)))


def own_copies(key: str, home: Path | None = None) -> list[str]:
    """Copies Splatrail ships or downloaded itself, then ones the LichtFeld plugin downloaded."""
    home = home or Path.home()
    return (installed_by_plugin(key, paths.BUNDLED_TOOLS_DIR) + installed_by_plugin(key, paths.TOOLS_DIR)
            + installed_by_plugin(key, home / ".lichtfeld" / "splatrail_prep_tools"))


def guesses(key: str, home: Path | None = None, drive: Path | None = None) -> list[str]:
    """Likely install locations on Windows, in the order they are tried after PATH."""
    home = home or Path.home()
    drive = drive or Path(os.environ.get("SystemDrive", "C:") + "/")
    return own_copies(key, home) + _guesses(key, home, drive)


def _guesses(key: str, home: Path, drive: Path) -> list[str]:
    if key == "colmap":
        # The release zip unzips to colmap-x64-windows-cuda\bin\colmap.exe (sometimes one folder deeper).
        return pl.COLMAP_GUESSES + _globbed(
            ["colmap*/bin/colmap.exe", "colmap*/*/bin/colmap.exe", "COLMAP*/bin/colmap.exe"],
            ["colmap*/bin/colmap.exe", "COLMAP*/bin/colmap.exe", "colmap*/*/bin/colmap.exe"], home, drive)
    if key == "glomap":
        return pl.GLOMAP_GUESSES + _globbed(["glomap*/bin/glomap.exe", "glomap*/*/bin/glomap.exe"],
                                            ["glomap*/bin/glomap.exe"], home, drive)
    if key == "osvtool":
        return osv._osvtool_guesses() + _globbed(
            ["OpenOSV*/cli/osvtool.exe", "OpenOSV*/*/cli/osvtool.exe", "*/cli/osvtool.exe", "osvtool*/osvtool.exe"],
            ["OpenOSV*/cli/osvtool.exe", "OpenOSV*/*/cli/osvtool.exe", "*/cli/osvtool.exe"], home, drive)
    if key == "realityscan":
        return pl.REALITYSCAN_GUESSES + _globbed(
            [], ["Program Files/Epic Games/RealityScan*/RealityScan.exe",
                 "Program Files/Epic Games/RealityCapture*/RealityScan.exe"], home, drive)
    if key == "brush":
        return _globbed(["brush*/brush_app.exe", "brush*/*/brush_app.exe"], ["brush*/brush_app.exe"], home, drive)
    if key == "ffmpeg":
        winget = home / "AppData" / "Local" / "Microsoft" / "WinGet"
        return ([str(winget / "Links" / "ffmpeg.exe")]
                + glob.glob(str(winget / "Packages" / "*FFmpeg*" / "*" / "bin" / "ffmpeg.exe"))
                + _globbed(["ffmpeg*/bin/ffmpeg.exe"], ["ffmpeg*/bin/ffmpeg.exe"], home, drive))
    return []


def _from_splatready(key: str, config: Path) -> str:
    """Reuse the path someone already picked in SplatReady's panel."""
    k = _SPLATREADY_KEYS.get(key)
    if not k:
        return ""
    try:
        p = json.loads(config.read_text()).get(k, "")
    except Exception:
        return ""
    return p if p and os.path.isfile(p) else ""


def detect(key: str, *, home: Path | None = None, drive: Path | None = None,
           splatready_config: Path | None = None) -> str:
    """PATH first, then SplatReady's saved path, then the usual unzip/install folders. "" if not found.

    Brush is the exception: the copy in the zip (or one Splatrail downloaded) comes first, because the
    app is tested against that pinned version."""
    if key == "brush":
        for p in own_copies(key, home):
            if os.path.isfile(p):
                return p
    found = shutil.which(TOOLS[key].name)
    if found:
        return found
    found = _from_splatready(key, splatready_config or SPLATREADY_CONFIG)
    if found:
        return found
    for p in guesses(key, home, drive):
        if os.path.isfile(p):
            return p
    return ""


def is_usable(path: str) -> bool:
    return bool(path) and (os.path.isfile(path) or bool(shutil.which(path)))


def resolve(saved: str, key: str, **kw) -> str:
    """Keep a saved path while it still exists, otherwise look again."""
    return saved if is_usable(saved) else detect(key, **kw)


def input_has_osv(path: str) -> bool:
    if not path:
        return False
    p = Path(path)
    try:
        if p.is_file():
            return osv.is_osv(p)
        if p.is_dir():
            return any(osv.is_osv(c) for c in p.iterdir() if c.is_file())
    except OSError:
        pass
    return False


def needed_tools(kind: int, method: int, *, has_osv: bool, align: bool = True, train: bool = True,
                 phone_mode: int = 0) -> list[str]:
    """Which tools a run of this source type and alignment method calls. Mirrors the pipeline's own checks.

    phone_mode (PHONE input only): 0 refine the phone poses with COLMAP, 1 use them as they are,
    2 ignore them and align the photos from scratch."""
    need: list[str] = ["brush"] if train else []
    if kind == DATASET:
        return need
    if kind == PHONE:
        if phone_mode == 1:
            return need
        if phone_mode == 0:
            return need + ["colmap"]
    if kind in (VIDEO, OSV360):
        need.append("ffmpeg")
    if kind == OSV360 and has_osv:
        need.append("osvtool")
    if kind == OSV360 and not align:
        return [k for k in need if k != "brush"]  # images only: nothing to train on
    need.append("realityscan" if method == REALITYSCAN else "colmap")  # GLOMAP runs through colmap.exe
    return need


def run_problems(s: dict, paths: dict[str, str]) -> tuple[list[str], list[str]]:
    """What stops a run, for the lines next to Run Pipeline: (things to pick, keys of missing tools)."""
    kind = int(s.get("source_kind", OSV360))
    src = s.get("source", "")
    todo: list[str] = []
    if not src:
        todo.append("Pick an input " + ("folder." if kind in (PHOTOS, DATASET) else "file or folder."))
    elif not os.path.exists(src):
        todo.append(f"Input not found: {src}")
    if not s.get("output"):
        todo.append("Pick an output folder.")
    need = needed_tools(kind, int(s.get("method", GLOMAP)), has_osv=kind == OSV360 and input_has_osv(src),
                        align=bool(s.get("align360", True)), train=bool(s.get("train", True)),
                        phone_mode=int(s.get("phone_mode", 0)))
    missing = [k for k in need if not is_usable(paths.get(k, ""))]
    return todo, missing


INSTALLABLE = {"colmap", "osvtool", "ffmpeg", "brush"}


def missing_text(key: str) -> str:
    t = TOOLS[key]
    if key in INSTALLABLE:
        return f"{t.short} will be downloaded when you press Run (or pick it under Advanced > Tools)."
    return f"{t.short} not found. {t.install}, or pick it under Advanced > Tools."
