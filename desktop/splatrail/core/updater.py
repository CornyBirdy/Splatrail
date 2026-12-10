"""Update Splatrail in place from the newest build on GitHub.

Every packaged build carries build_info.json next to Splatrail.exe with the commit it was built from
(written by packaging/build_windows.py). check() asks GitHub for the release CHANNEL, the rolling test build
that the GitHub workflow republishes on every push, and reports an update when its commit differs.

download() fetches the zip (size and sha256 checked against GitHub's digest) into <app>/_update and stage()
unpacks it to <app>/_update/new. apply() starts a small PowerShell script and the app quits. The script waits
for every Splatrail process from this folder to close, moves the current files into <app>/_update/previous
(the backup), moves the new files in and starts Splatrail again. If any move fails it puts the old files back.
Everything stays on one drive, so the moves are renames.

Settings, downloaded tools (COLMAP, FFmpeg, OpenOSV) and job folders live in %LOCALAPPDATA%\\Splatrail and
are never touched. rollback() swaps the backup back in the same way.

From source (Start Splatrail.bat in a git checkout) the update is a `git pull --ff-only` instead.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import installer, paths

REPO = "CornyBirdy/Splatrail"
CHANNEL = "desktop-dev"
API_URL = f"https://api.github.com/repos/{REPO}/releases/tags/{CHANNEL}"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/tag/{CHANNEL}"
BUILD_INFO = "build_info.json"
UPDATE_DIR = "_update"
EXE = "Splatrail.exe"
ASSET_SUFFIX = "-windows-x64.zip"


class UpdateError(RuntimeError):
    pass


@dataclass
class Build:
    commit: str = ""
    built: str = ""      # ISO time, UTC
    ref: str = ""        # branch the build came from
    version: str = ""

    @property
    def short(self) -> str:
        return self.commit[:7] or "unknown"


@dataclass
class Release:
    commit: str
    published: str
    notes: str
    asset_name: str
    url: str
    size: int
    sha256: str          # "" when GitHub gives no digest

    @property
    def short(self) -> str:
        return self.commit[:7]


# ---- what is installed ---------------------------------------------------------------------------
def write_build_info(app_dir: Path, commit: str, ref: str = "", version: str = "") -> Path:
    info = {"commit": commit, "ref": ref, "version": version,
            "built": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    p = Path(app_dir) / BUILD_INFO
    p.write_text(json.dumps(info, indent=1), encoding="utf-8")
    return p


def current_build(app_dir: Path | None = None) -> Build | None:
    p = Path(app_dir or paths.APP_DIR) / BUILD_INFO
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return Build(**{k: str(d.get(k, "")) for k in ("commit", "built", "ref", "version")})


def nice_date(iso: str) -> str:
    """'2026-12-10T06:44:05Z' -> '10 Dec 2026, 17:44' in local time."""
    try:
        t = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone()
    except ValueError:
        return iso
    return f"{t.day} {t:%b %Y, %H:%M}"


# ---- what is published ---------------------------------------------------------------------------
def parse_release(data: dict) -> Release:
    assets = [a for a in data.get("assets", []) if str(a.get("name", "")).endswith(ASSET_SUFFIX)
              and a.get("state", "uploaded") == "uploaded"]
    if not assets:
        raise UpdateError("The newest build is still uploading. Try again in a few minutes.")
    a = assets[0]
    digest = str(a.get("digest") or "")
    return Release(commit=str(data.get("target_commitish", "")), published=str(data.get("published_at", "")),
                   notes=str(data.get("body", "")), asset_name=a["name"], url=a["browser_download_url"],
                   size=int(a.get("size") or 0),
                   sha256=digest.split(":", 1)[1] if digest.startswith("sha256:") else "")


def fetch_release(opener: Callable | None = None, timeout: float = 20) -> Release:
    req = urllib.request.Request(API_URL, headers={"User-Agent": installer.USER_AGENT,
                                                   "Accept": "application/vnd.github+json"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError("No build is published right now (a new one may be uploading). "
                              "Try again in a few minutes.") from e
        if e.code in (403, 429):
            raise UpdateError("GitHub is limiting update checks from this network. Try again in an hour.") from e
        raise UpdateError(f"GitHub answered {e.code} {e.reason}.") from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise UpdateError(f"Could not reach GitHub: {getattr(e, 'reason', e)}") from e
    return parse_release(data)


def is_update(current: Build | None, release: Release) -> bool:
    """A different commit counts: the channel is a single rolling build, so different means newer."""
    if not release.commit:
        return False
    return current is None or not current.commit or current.commit != release.commit


# ---- download and unpack -------------------------------------------------------------------------
def update_dir(app_dir: Path | None = None) -> Path:
    return Path(app_dir or paths.APP_DIR) / UPDATE_DIR


def can_write(app_dir: Path | None = None) -> bool:
    d = update_dir(app_dir)
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write-test"
        probe.write_text("ok")
        probe.unlink()
        return True
    except OSError:
        return False


def download(release: Release, app_dir: Path | None = None, log: Callable[[str], None] = print,
             progress: Callable[[float], None] | None = None, cancelled: Callable[[], bool] = lambda: False,
             opener=None) -> Path:
    dest = update_dir(app_dir) / release.asset_name
    if dest.exists() and release.sha256 and installer.sha256_of(dest) == release.sha256:
        log("Already downloaded.")
        return dest
    log(f"Downloading {release.asset_name} ({installer.mb(release.size)})")
    try:
        installer.download(release.url, dest, release.size, log, progress, cancelled, opener=opener)
    except installer.InstallError as e:
        raise UpdateError(str(e)) from e
    if release.sha256:
        got = installer.sha256_of(dest)
        if got != release.sha256:
            dest.unlink(missing_ok=True)
            raise UpdateError("The download was damaged (checksum mismatch). Try again.")
        log("Checksum OK.")
    return dest


def stage(zip_path: Path, app_dir: Path | None = None, log: Callable[[str], None] = print) -> Path:
    """Unpack the zip to _update/new, flattening the zip's single top folder (Splatrail/)."""
    upd = update_dir(app_dir)
    new = upd / "new"
    tmp = upd / "unpack"
    for d in (new, tmp):
        if d.exists():
            shutil.rmtree(d)
    log("Unpacking...")
    try:
        installer.safe_extract(zip_path, tmp)
    except (installer.InstallError, OSError, ValueError) as e:
        shutil.rmtree(tmp, ignore_errors=True)
        raise UpdateError(f"Could not unpack the update: {e}") from e
    root = tmp
    entries = list(tmp.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        root = entries[0]
    if not (root / EXE).is_file():
        shutil.rmtree(tmp, ignore_errors=True)
        raise UpdateError(f"The update has no {EXE}.")
    root.rename(new)
    shutil.rmtree(tmp, ignore_errors=True)
    zip_path.unlink(missing_ok=True)
    return new


# ---- swap (runs after the app quits) -------------------------------------------------------------
SWAP_SCRIPT = r"""# Written by Splatrail: swaps in the files from _update\<Source> once Splatrail has closed.
param([Parameter(Mandatory=$true)][string]$AppDir, [int]$WaitPid = 0, [string]$Source = 'new',
      [switch]$NoRestart)
$ErrorActionPreference = 'Stop'
$upd = Join-Path $AppDir '_update'
$src = Join-Path $upd $Source
$prev = Join-Path $upd 'previous'
$log = Join-Path $upd 'update.log'
$resultFile = Join-Path $upd 'result.txt'
function Log([string]$m) { Add-Content -LiteralPath $log -Value ((Get-Date -Format s) + ' ' + $m) }
function MoveRetry([string]$from, [string]$to) {
  for ($i = 0; $i -lt 20; $i++) {
    try { Move-Item -LiteralPath $from -Destination $to -Force; return }
    catch { if ($i -eq 19) { throw }; Start-Sleep -Milliseconds 500 }
  }
}
function AppProcesses {
  $full = (Resolve-Path -LiteralPath $AppDir).Path.TrimEnd('\') + '\'
  Get-Process | Where-Object {
    $p = $null; try { $p = $_.Path } catch { }
    $p -and $p.StartsWith($full, [System.StringComparison]::OrdinalIgnoreCase)
  }
}
Log "start: $AppDir from $Source"
if ($WaitPid -gt 0) { try { Wait-Process -Id $WaitPid -Timeout 120 } catch { } }
$deadline = (Get-Date).AddSeconds(60)
while ((AppProcesses) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
$left = @(AppProcesses)
if ($left.Count -gt 0) {
  $names = ($left | ForEach-Object { $_.ProcessName }) -join ', '
  Log "still running: $names; nothing changed"
  Set-Content -LiteralPath $resultFile -Value "failed: Splatrail or one of its tools was still running ($names). Nothing was changed."
  exit 2
}
$out = New-Object System.Collections.ArrayList
$in = New-Object System.Collections.ArrayList
$code = 0
try {
  if (-not (Test-Path -LiteralPath (Join-Path $src 'Splatrail.exe'))) { throw "no Splatrail.exe in $src" }
  $bak = Join-Path $upd 'swap-backup'
  if (Test-Path -LiteralPath $bak) { Remove-Item -LiteralPath $bak -Recurse -Force }
  New-Item -ItemType Directory -Path $bak | Out-Null
  foreach ($item in @(Get-ChildItem -LiteralPath $AppDir -Force)) {
    if ($item.Name -eq '_update') { continue }
    MoveRetry $item.FullName (Join-Path $bak $item.Name)
    [void]$out.Add($item.Name)
  }
  foreach ($item in @(Get-ChildItem -LiteralPath $src -Force)) {
    MoveRetry $item.FullName (Join-Path $AppDir $item.Name)
    [void]$in.Add($item.Name)
  }
  Remove-Item -LiteralPath $src -Recurse -Force -ErrorAction SilentlyContinue
  if (Test-Path -LiteralPath $prev) { Remove-Item -LiteralPath $prev -Recurse -Force -ErrorAction SilentlyContinue }
  if (Test-Path -LiteralPath $prev) { $prev = $prev + '-' + (Get-Date -Format yyyyMMddHHmmss) }
  Rename-Item -LiteralPath $bak -NewName (Split-Path $prev -Leaf)
  Log "done: moved $($out.Count) old items to $prev, $($in.Count) new items in"
  Set-Content -LiteralPath $resultFile -Value 'ok'
} catch {
  $err = $_.Exception.Message.TrimEnd('.')
  Log "failed: $err; putting the old files back"
  if (-not (Test-Path -LiteralPath $src)) { New-Item -ItemType Directory -Path $src | Out-Null }
  foreach ($n in $in) { try { MoveRetry (Join-Path $AppDir $n) (Join-Path $src $n) } catch { Log "restore: $_" } }
  foreach ($n in $out) { try { MoveRetry (Join-Path $bak $n) (Join-Path $AppDir $n) } catch { Log "restore: $_" } }
  Set-Content -LiteralPath $resultFile -Value "failed: $err. The previous version was put back."
  $code = 1
}
if (-not $NoRestart) {
  $exe = Join-Path $AppDir 'Splatrail.exe'
  if (Test-Path -LiteralPath $exe) { Start-Process -FilePath $exe -WorkingDirectory $AppDir }
}
exit $code
"""


def swap_command(app_dir: Path, pid: int = 0, source: str = "new", restart: bool = True) -> list[str]:
    script = update_dir(app_dir) / "apply_update.ps1"
    script.parent.mkdir(parents=True, exist_ok=True)
    # UTF-8 with BOM so Windows PowerShell 5.1 reads non-ASCII folder names correctly.
    script.write_text(SWAP_SCRIPT.replace("\n", "\r\n"), encoding="utf-8-sig", newline="")
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle",
           "Hidden", "-File", str(script), "-AppDir", str(Path(app_dir)), "-WaitPid", str(pid),
           "-Source", source]
    if not restart:
        cmd.append("-NoRestart")
    return cmd


def launch_swap(app_dir: Path, pid: int, source: str = "new") -> None:
    """Start the swap script detached; the caller quits right after."""
    if sys.platform != "win32":
        raise UpdateError("Updating in place works on Windows only.")
    flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | NEW_PROCESS_GROUP | NO_WINDOW
    subprocess.Popen(swap_command(app_dir, pid, source), creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     cwd=str(update_dir(app_dir)))


def previous_build(app_dir: Path | None = None) -> Build | None:
    prev = update_dir(app_dir) / "previous"
    if not (prev / EXE).is_file():
        return None
    return current_build(prev) or Build()


def prepare_rollback(app_dir: Path | None = None) -> str:
    """Rename _update/previous to _update/rollback so the swap script can bring it back."""
    upd = update_dir(app_dir)
    src = upd / "rollback"
    if src.exists():
        shutil.rmtree(src)
    (upd / "previous").rename(src)
    return "rollback"


def take_result(app_dir: Path | None = None) -> str:
    """The last swap's outcome ('ok' or 'failed: ...'), read once after the restart."""
    p = update_dir(app_dir) / "result.txt"
    try:
        text = p.read_text(encoding="utf-8-sig").strip()
        p.unlink()
        return text
    except OSError:
        return ""


# ---- running from source -------------------------------------------------------------------------
def git_root(start: Path | None = None) -> Path | None:
    p = Path(start or paths.APP_DIR).resolve()
    for d in (p, *p.parents):
        if (d / ".git").exists():
            return d
    return None


def git_pull(repo: Path) -> str:
    git = shutil.which("git")
    if not git:
        raise UpdateError("git is not installed, so this copy cannot update itself.")
    r = subprocess.run([git, "-C", str(repo), "pull", "--ff-only"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=300)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        raise UpdateError(f"git pull failed:\n{out[-800:]}")
    return out
