"""Native file dialogs for paths LichtFeld's own dialogs don't cover (.osv clips, .exe files).

Copied from SplatReady's ``_browse_exe`` (github.com/jacobvanbeets/SplatReady, panels/pipeline_panel.py):
a PowerShell System.Windows.Forms.OpenFileDialog on Windows and zenity on Linux. Added here: a file
filter, a start folder, and telling "cancelled" ("") apart from "no dialog could be shown" (None),
so the panel can fall back to lichtfeld's own ``lf.ui.open_file_dialog``.
"""
from __future__ import annotations

import os
import subprocess
import sys

EXE_FILTER = "Executables (*.exe)|*.exe|All files (*.*)|*.*"
VIDEO360_FILTER = ("360 video (*.osv;*.mp4;*.mov;*.insv)|*.osv;*.mp4;*.mov;*.insv|"
                   "All files (*.*)|*.*")


def _ps_quote(text: str) -> str:
    """PowerShell single-quoted string: nothing inside is expanded, ' is doubled."""
    return "'" + text.replace("'", "''") + "'"


def powershell_script(title: str, file_filter: str, start_dir: str = "") -> str:
    lines = [
        "Add-Type -AssemblyName System.Windows.Forms",
        "$d = New-Object System.Windows.Forms.OpenFileDialog",
        f"$d.Title = {_ps_quote(title)}",
        f"$d.Filter = {_ps_quote(file_filter)}",
    ]
    if start_dir and os.path.isdir(start_dir):
        lines.append(f"$d.InitialDirectory = {_ps_quote(start_dir)}")
    lines.append("if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.FileName }")
    return "\n".join(lines)


def browse_file(title: str, file_filter: str = EXE_FILTER, start_dir: str = "") -> str | None:
    """Path picked, "" if the user cancelled, None if no dialog could be shown."""
    try:
        if sys.platform == "win32":
            result = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", powershell_script(title, file_filter, start_dir)],
                capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode != 0:
                return None
            return result.stdout.strip()
        cmd = ["zenity", "--file-selection", "--title", title]
        if start_dir and os.path.isdir(start_dir):
            cmd += ["--filename", start_dir.rstrip("/") + "/"]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode == 0:
            return result.stdout.strip()
        return "" if result.returncode == 1 else None  # zenity: 1 = cancelled
    except Exception:
        return None
