"""Frame extraction (FFmpeg) and COLMAP alignment as cancellable subprocess steps."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".insv", ".m4v", ".webm"}
Log = Callable[[str], None]


class Cancelled(Exception):
    pass


class Runner:
    """Runs commands, streams output to a log callback, supports cancel."""

    def __init__(self, log: Log):
        self.log = log
        self._proc: subprocess.Popen | None = None
        self.cancelled = False

    def cancel(self):
        self.cancelled = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def run(self, cmd: list[str], cwd: Path | None = None):
        if self.cancelled:
            raise Cancelled()
        self.log("> " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        self._proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, errors="replace", creationflags=flags)
        for line in self._proc.stdout:
            line = line.rstrip()
            if line:
                self.log(line)
        code = self._proc.wait()
        if self.cancelled:
            raise Cancelled()
        if code != 0:
            raise RuntimeError(f"{Path(cmd[0]).name} exited with code {code}")


def which(name: str, extra: list[str] | None = None) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for p in extra or []:
        if os.path.isfile(p):
            return p
    return None


COLMAP_GUESSES = [
    r"C:\colmap\bin\colmap.exe", r"C:\colmap\colmap.exe",
    str(Path.home() / "colmap" / "bin" / "colmap.exe"),
    str(Path.home() / "Downloads" / "colmap-x64-windows-cuda" / "bin" / "colmap.exe"),
]


def find_colmap() -> str:
    return which("colmap", COLMAP_GUESSES) or ""


def find_ffmpeg() -> str:
    return which("ffmpeg") or ""


def videos_in(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    return sorted(p for p in path.iterdir() if p.suffix.lower() in VIDEO_EXTS)


def extract_frames(r: Runner, ffmpeg: str, source: Path, out_dir: Path, fps: float,
                   on_video: Callable[[int, int], None] | None = None) -> int:
    vids = videos_in(source)
    if not vids:
        raise RuntimeError("No video files found.")
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, v in enumerate(vids):
        if on_video:
            on_video(i, len(vids))
        prefix = f"{v.stem}_" if len(vids) > 1 else "frame_"
        r.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(v),
               "-vf", f"fps={fps}", "-qmin", "1", "-q:v", "2", str(out_dir / f"{prefix}%05d.jpg")])
    return sum(1 for _ in out_dir.glob("*.jpg"))


def align_colmap(r: Runner, colmap: str, images: Path, work: Path, *, fisheye: bool,
                 matcher: str, single_camera: bool, on_step: Callable[[int, int, str], None],
                 pinhole_params: tuple[float, float, float, float] | None = None,
                 masks: Path | None = None, seq_overlap: int | None = None) -> Path:
    """Full COLMAP SfM + undistort. Returns dataset root (has images/ and sparse/0 text model).

    pinhole_params (fx, fy, cx, cy): images are already perfect pinhole views (cut from 360 video),
    so give COLMAP the exact intrinsics and keep them fixed. masks: folder of <image>.png masks
    (black = ignore); passed to feature extraction and copied next to the output images.
    """
    work.mkdir(parents=True, exist_ok=True)
    db = work / "database.db"
    if db.exists():
        db.unlink()
    sparse = work / "sparse"
    und = work / "undistorted"
    for old in (sparse, und):  # a rerun must not pick up models or images from the last run
        if old.exists():
            shutil.rmtree(old)
    sparse.mkdir()
    extract = [colmap, "feature_extractor", "--database_path", str(db), "--image_path", str(images),
               "--ImageReader.single_camera", "1" if single_camera else "0"]
    mapper = [colmap, "mapper", "--database_path", str(db), "--image_path", str(images),
              "--output_path", str(sparse)]
    if pinhole_params:
        extract += ["--ImageReader.camera_model", "PINHOLE",
                    "--ImageReader.camera_params", ",".join(f"{v:.4f}" for v in pinhole_params)]
        mapper += ["--Mapper.ba_refine_focal_length", "0", "--Mapper.ba_refine_principal_point", "0",
                   "--Mapper.ba_refine_extra_params", "0"]
    else:
        extract += ["--ImageReader.camera_model", "OPENCV_FISHEYE" if fisheye else "OPENCV"]
    if masks:
        extract += ["--ImageReader.mask_path", str(masks)]
    match = [colmap, f"{matcher}_matcher", "--database_path", str(db)]
    if matcher == "sequential" and seq_overlap:
        match += ["--SequentialMatching.overlap", str(seq_overlap)]
    steps = [("Extracting features", extract), ("Matching features", match), ("Reconstructing", mapper)]
    total = len(steps) + 2
    for i, (label, cmd) in enumerate(steps):
        on_step(i, total, label)
        r.run(cmd)
    models = sorted(p for p in sparse.iterdir() if p.is_dir())
    if not models:
        raise RuntimeError("COLMAP could not build a model (not enough overlap or texture).")
    # Pick the model with most registered images (largest images.bin).
    best = max(models, key=lambda p: (p / "images.bin").stat().st_size if (p / "images.bin").exists() else 0)
    r.log(f"Using model {best.name}")
    on_step(3, total, "Undistorting")
    r.run([colmap, "image_undistorter", "--image_path", str(images), "--input_path", str(best),
           "--output_path", str(und), "--output_type", "COLMAP"])
    on_step(4, total, "Converting to text")
    txt = und / "sparse" / "0"
    txt.mkdir(parents=True, exist_ok=True)
    r.run([colmap, "model_converter", "--input_path", str(und / "sparse"),
           "--output_path", str(txt), "--output_type", "TXT"])
    if masks and masks.is_dir():
        dst = und / "masks"
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(masks, dst)
    return und
