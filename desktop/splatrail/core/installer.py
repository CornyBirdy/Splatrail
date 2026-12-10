"""Download and unzip COLMAP, OpenOSV, FFmpeg or Brush into a folder Splatrail owns.

Only downloads and unzips: nothing downloaded is run (OpenOSV's Install.cmd for the editor plug-ins is
left alone; only its cli\\osvtool.exe is used). Release assets are picked from the GitHub releases API
by name. Names checked on 2026-12-08:

- colmap/colmap 4.2.1: colmap-x64-windows-cuda.zip (395 MB), colmap-x64-windows-nocuda.zip, colmap-arm64-macos.zip
- Kemerd/OpenOSV v0.6.5: OpenOSV-0.6.5-{premiere,resolve,vegas}-windows-x64.zip (about 90 MB each)
- FFmpeg: gyan.dev's ffmpeg-release-essentials.zip (not on GitHub; the winget package uses the same builds)
- Brush v0.3.0 (pinned, 14 Sep 2025): brush-app-x86_64-pc-windows-msvc.zip (151 MB) holding brush_app.exe.
  Pinned because its command-line flags changed after v0.3.0 (core/brush.py reads --help to cope with both).
"""
from __future__ import annotations

import json
import shutil
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .paths import TOOLS_DIR

USER_AGENT = "splatrail-desktop"
BRUSH_TAG = "v0.3.0"
BRUSH_ZIP = "brush-app-x86_64-pc-windows-msvc.zip"
BRUSH_SHA256 = "b68e3e9cf052d51bf3ee30776fa5a364de7f2ba13b58443128ff797bb7bcfcd6"
Log = Callable[[str], None]


class InstallError(RuntimeError):
    pass


@dataclass(frozen=True)
class Source:
    key: str
    name: str
    exe: str  # file to look for after unzipping
    repo: str  # GitHub owner/name, "" for a direct URL
    page: str  # manual download page, shown when anything fails
    direct_url: str = ""
    sha256: str = ""  # checked after download when set
    alt_exes: tuple[str, ...] = ()  # other names the exe may have


SOURCES = {
    "colmap": Source("colmap", "COLMAP (CUDA build)", "colmap.exe", "colmap/colmap",
                     "https://github.com/colmap/colmap/releases/latest"),
    "osvtool": Source("osvtool", "OpenOSV", "osvtool.exe", "Kemerd/OpenOSV",
                      "https://github.com/Kemerd/OpenOSV/releases/latest"),
    "ffmpeg": Source("ffmpeg", "FFmpeg (gyan.dev release essentials)", "ffmpeg.exe", "",
                     "https://www.gyan.dev/ffmpeg/builds/",
                     "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"),
    "brush": Source("brush", f"Brush {BRUSH_TAG}", "brush_app.exe", "",
                    f"https://github.com/ArthurBrussee/brush/releases/tag/{BRUSH_TAG}",
                    f"https://github.com/ArthurBrussee/brush/releases/download/{BRUSH_TAG}/{BRUSH_ZIP}",
                    sha256=BRUSH_SHA256, alt_exes=("brush.exe", "brush-app.exe")),
}


@dataclass
class Asset:
    name: str
    url: str
    size: int  # bytes, 0 if unknown
    version: str = ""


def pick_asset(key: str, assets: list[dict], tag: str = "") -> Asset:
    """Choose the Windows zip from a GitHub release's asset list (the API's `assets` entries)."""
    zips = [a for a in assets if a.get("name", "").lower().endswith(".zip")]

    def mk(a):
        return Asset(a["name"], a["browser_download_url"], int(a.get("size") or 0), tag)

    if key == "colmap":
        win = [a for a in zips if "windows" in a["name"].lower()]
        cuda = [a for a in win if "cuda" in a["name"].lower() and "nocuda" not in a["name"].lower()]
        if cuda:
            return mk(cuda[0])
        raise InstallError("No Windows CUDA zip in COLMAP's latest release.")
    if key == "osvtool":
        win = [a for a in zips if "windows" in a["name"].lower() and "openosv" in a["name"].lower()]
        # All editor zips carry cli\osvtool.exe; prefer Resolve's, then any.
        win.sort(key=lambda a: (0 if "resolve" in a["name"].lower() else 1, a["name"]))
        if win:
            return mk(win[0])
        raise InstallError("No Windows zip in OpenOSV's latest release.")
    raise InstallError(f"No GitHub release source for {key}.")


def _open(url: str, timeout: float = 30):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    return urllib.request.urlopen(req, timeout=timeout)


def find_asset(key: str) -> Asset:
    src = SOURCES[key]
    if src.direct_url:
        size = 0
        try:
            req = urllib.request.Request(src.direct_url, method="HEAD", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as r:
                size = int(r.headers.get("Content-Length") or 0)
        except Exception:
            pass
        return Asset(src.direct_url.rsplit("/", 1)[-1], src.direct_url, size)
    with _open(f"https://api.github.com/repos/{src.repo}/releases/latest") as r:
        rel = json.loads(r.read().decode("utf-8"))
    return pick_asset(key, rel.get("assets", []), rel.get("tag_name", ""))


def mb(n: int) -> str:
    return f"{n / 1e6:.0f} MB" if n else "unknown size"


def download(url: str, dest: Path, size: int, log: Log, progress: Callable[[float], None] | None = None,
             cancelled: Callable[[], bool] = lambda: False, opener=None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    done, next_log = 0, 0.1
    with (opener or _open)(url, 60) as r, open(part, "wb") as f:
        total = size or int(r.headers.get("Content-Length") or 0)
        while True:
            if cancelled():
                f.close()
                part.unlink(missing_ok=True)
                raise InstallError("Download cancelled.")
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if total:
                frac = done / total
                if progress:
                    progress(frac)
                if frac >= next_log:
                    log(f"  {mb(done)} of {mb(total)} ({frac:.0%})")
                    next_log += 0.1
    if total and done != total:
        part.unlink(missing_ok=True)
        raise InstallError(f"Download stopped early ({mb(done)} of {mb(total)}).")
    part.replace(dest)
    return dest


def safe_extract(zip_path: Path, dest: Path) -> None:
    """Unzip, refusing entries that would land outside dest."""
    root = dest.resolve()
    with zipfile.ZipFile(zip_path) as z:
        for m in z.infolist():
            target = (dest / m.filename).resolve()
            if target != root and root not in target.parents:
                raise InstallError(f"Zip entry outside the target folder: {m.filename}")
        z.extractall(dest)


def sha256_of(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_exe(folder: Path, exe: str) -> Path | None:
    """The exe inside an unzipped release; prefers bin\\ (COLMAP, FFmpeg) or cli\\ (OpenOSV) copies."""
    hits = [p for p in folder.rglob("*") if p.is_file() and p.name.lower() == exe.lower()]
    if not hits:
        return None
    hits.sort(key=lambda p: (p.parent.name.lower() not in ("bin", "cli"), len(p.parts)))
    return hits[0]


def install(key: str, log: Log, progress: Callable[[float], None] | None = None,
            cancelled: Callable[[], bool] = lambda: False, tools_dir: Path | None = None,
            asset: Asset | None = None) -> str:
    """Download + unzip one tool. Returns the path of its exe. Raises InstallError with a manual link."""
    src = SOURCES[key]
    base = (tools_dir or TOOLS_DIR) / key
    try:
        asset = asset or find_asset(key)
        log(f"Downloading {src.name}{' ' + asset.version if asset.version else ''}: {asset.name} "
            f"({mb(asset.size)}) from {asset.url}")
        log(f"Unzipping into {base}. Nothing downloaded is run.")
        zip_path = download(asset.url, base / "_download" / asset.name, asset.size, log,
                            (lambda f: progress(0.9 * f)) if progress else None, cancelled)
        if src.sha256:
            got = sha256_of(zip_path)
            if got.lower() != src.sha256.lower():
                zip_path.unlink(missing_ok=True)
                raise InstallError(f"{asset.name} failed its checksum (got {got[:12]}..., expected "
                                   f"{src.sha256[:12]}...).")
            log("Checksum OK.")
        out = base / Path(asset.name).stem
        if out.exists():
            shutil.rmtree(out)
        log("Unzipping...")
        safe_extract(zip_path, out)
        zip_path.unlink(missing_ok=True)
        exe = find_exe(out, src.exe)
        for alt in src.alt_exes:
            exe = exe or find_exe(out, alt)
        if not exe:
            raise InstallError(f"{src.exe} was not in {asset.name}.")
        if progress:
            progress(1.0)
        log(f"Installed: {exe}")
        return str(exe)
    except InstallError as e:
        raise InstallError(f"{e} Download it yourself from {src.page}") from None
    except Exception as e:  # network, disk, bad zip
        raise InstallError(f"Installing {src.name} failed: {e}. Download it yourself from {src.page}") from None
