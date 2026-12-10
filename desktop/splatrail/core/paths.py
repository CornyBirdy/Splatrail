"""Where Splatrail keeps things.

APP_DIR      the folder Splatrail runs from: next to Splatrail.exe in the portable zip, or desktop/ when run
             from source. Bundled tools (Brush) sit in APP_DIR/tools/<name>/.
DATA_DIR     per-user data: settings, downloaded tools, job folders, logs.
             %LOCALAPPDATA%\\Splatrail on Windows, ~/.splatrail elsewhere. SPLATRAIL_DATA overrides it (tests).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
PKG_DIR = Path(__file__).resolve().parent.parent          # .../splatrail
if FROZEN:
    APP_DIR = Path(sys.executable).resolve().parent
    # PyInstaller one-folder builds unpack data files under _internal (sys._MEIPASS).
    RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
else:
    APP_DIR = PKG_DIR.parent                               # desktop/
    RES_DIR = APP_DIR


def _data_dir() -> Path:
    env = os.environ.get("SPLATRAIL_DATA")
    if env:
        return Path(env)
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "Splatrail"
    return Path.home() / ".splatrail"


DATA_DIR = _data_dir()
TOOLS_DIR = DATA_DIR / "tools"                 # tools Splatrail downloaded
BUNDLED_TOOLS_DIR = APP_DIR / "tools"           # tools shipped inside the zip
JOBS_DIR = DATA_DIR / "jobs"
SETTINGS_FILE = DATA_DIR / "settings.json"
APP_LOG = DATA_DIR / "splatrail.log"
# Tools the Splatrail Prep LichtFeld plugin already downloaded: reused so nothing is fetched twice.
PLUGIN_TOOLS_DIR = Path.home() / ".lichtfeld" / "splatrail_prep_tools"


def viewer_dir() -> Path:
    for base in (RES_DIR / "splatrail" / "viewer", PKG_DIR / "viewer"):
        if base.is_dir():
            return base
    return PKG_DIR / "viewer"


def worker_command(job_dir: Path) -> list[str]:
    """The command that runs one job in its own process: the same exe with --worker when frozen."""
    if FROZEN:
        return [sys.executable, "--worker", str(job_dir)]
    return [sys.executable, str(APP_DIR / "splatrail_app.py"), "--worker", str(job_dir)]
