"""Frame extraction (FFmpeg) and COLMAP alignment as cancellable subprocess steps."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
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
        self.env: dict | None = None  # environment for every tool (GPU choice); None = inherit

    def cancel(self):
        self.cancelled = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def run(self, cmd: list[str], cwd: Path | None = None, env: dict | None = None,
            on_line: Callable[[str], None] | None = None):
        if self.cancelled:
            raise Cancelled()
        self.log("> " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        self._proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                                      creationflags=flags, env=env if env is not None else self.env)
        for line in self._proc.stdout:
            line = line.rstrip()
            if line:
                self.log(line)
                if on_line:
                    on_line(line)
        self._proc.stdout.close()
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


# Standalone GLOMAP (github.com/colmap/glomap) is deprecated: since COLMAP 4.0 it ships inside COLMAP as
# `colmap global_mapper`. glomap.exe is only used when the COLMAP install is older than 4.0.
GLOMAP_GUESSES = [
    r"C:\glomap\bin\glomap.exe", r"C:\glomap\glomap.exe",
    str(Path.home() / "glomap" / "bin" / "glomap.exe"),
    str(Path.home() / "Downloads" / "glomap-x64-windows-cuda" / "bin" / "glomap.exe"),
    str(Path.home() / "Downloads" / "glomap-x64-windows-nocuda" / "bin" / "glomap.exe"),
]


def find_glomap() -> str:
    return which("glomap", GLOMAP_GUESSES) or ""


# Same default install folder SplatReady documents, plus the 2.1 folder name.
REALITYSCAN_GUESSES = [
    r"C:\Program Files\Epic Games\RealityScan_2.1\RealityScan.exe",
    r"C:\Program Files\Epic Games\RealityScan_2.0\RealityScan.exe",
    r"C:\Program Files\Epic Games\RealityScan\RealityScan.exe",
]


def find_realityscan() -> str:
    return which("RealityScan", REALITYSCAN_GUESSES) or ""


@dataclass
class ColmapInfo:
    version: tuple[int, int] | None = None
    has_global_mapper: bool = False
    gpu: bool | None = None  # None = unknown
    text: str = ""

    def describe(self) -> str:
        if not self.version:
            return "COLMAP version unknown"
        v = f"COLMAP {self.version[0]}.{self.version[1]}"
        g = "" if self.gpu is None else (" with CUDA" if self.gpu else " WITHOUT GPU (slow feature extraction)")
        return v + g


def parse_colmap_help(text: str) -> ColmapInfo:
    """`colmap help` prints e.g. 'COLMAP 4.2.1 (Commit abc on 2026-09-29 with CUDA)' then the command list."""
    m = re.search(r"COLMAP\s+(\d+)\.(\d+)", text)
    first = text.strip().splitlines()[0] if text.strip() else ""
    gpu = None
    if "with CUDA" in first or "with HIP" in first:
        gpu = True
    elif "without" in first:
        gpu = False
    return ColmapInfo(version=(int(m.group(1)), int(m.group(2))) if m else None,
                      has_global_mapper=re.search(r"\bglobal_mapper\b", text) is not None, gpu=gpu, text=first)


_colmap_info_cache: dict[str, ColmapInfo] = {}


def colmap_info(colmap: str) -> ColmapInfo:
    if not colmap:
        return ColmapInfo()
    if colmap in _colmap_info_cache:
        return _colmap_info_cache[colmap]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        out = subprocess.run([colmap, "help"], capture_output=True, text=True, errors="replace", timeout=60,
                             creationflags=flags)
        info = parse_colmap_help((out.stdout or "") + "\n" + (out.stderr or ""))
    except Exception:
        info = ColmapInfo()
    _colmap_info_cache[colmap] = info
    return info


def _group_key(name: str) -> str:
    """Frames cut from 360 video are <prefix>f00001_v3.jpg: all views of one moment share a key."""
    return re.sub(r"_v\d+(\.[^.]+)$", "", name)


def cap_frames(img_dir: Path, max_frames: int, log: Log | None = None) -> int:
    """Delete evenly spaced extra frames so at most max_frames moments remain (0 = no cap).

    Views cut from the same 360 frame stay together. Only used on folders this plugin wrote itself.
    Returns the number of frames (moments) kept.
    """
    files = sorted(p for p in img_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
    groups: dict[str, list[Path]] = {}
    for f in files:
        groups.setdefault(_group_key(f.name), []).append(f)
    keys = list(groups)
    if not max_frames or len(keys) <= max_frames:
        return len(keys)
    step = len(keys) / max_frames
    keep = {keys[int(i * step)] for i in range(max_frames)}
    for k in keys:
        if k not in keep:
            for f in groups[k]:
                f.unlink()
    if log:
        log(f"Frame cap: kept {len(keep)} of {len(keys)} frames, evenly spaced.")
    return len(keep)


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


METHODS = ["glomap", "colmap", "realityscan"]


def align_colmap(r: Runner, colmap: str, images: Path, work: Path, *, fisheye: bool,
                 matcher: str, single_camera: bool, on_step: Callable[[int, int, str], None],
                 pinhole_params: tuple[float, float, float, float] | None = None,
                 masks: Path | None = None, seq_overlap: int | None = None,
                 method: str = "colmap", glomap: str = "", loop_detection: bool = True,
                 info: ColmapInfo | None = None) -> Path:
    """COLMAP features + matching, then a global (GLOMAP) or incremental mapper, then undistort.

    Returns the dataset root (has images/ and sparse/0 text model).

    method "glomap": `colmap global_mapper` when COLMAP is 4.0+ (GLOMAP was merged into COLMAP there),
    otherwise standalone `glomap mapper` if glomap.exe is set, otherwise the classic mapper. If the
    global mapper fails or builds nothing, the classic mapper runs on the same matches.

    pinhole_params (fx, fy, cx, cy): images are already perfect pinhole views (cut from 360 video),
    so give COLMAP the exact intrinsics and keep them fixed. masks: folder of <image>.png masks
    (black = ignore); passed to feature extraction and copied next to the output images.
    """
    work.mkdir(parents=True, exist_ok=True)
    db = work / "database.db"
    db_global = work / "database_global.db"
    for f in (db, db_global):
        if f.exists():
            f.unlink()
    sparse = work / "sparse"
    und = work / "undistorted"
    for old in (sparse, und):  # a rerun must not pick up models or images from the last run
        if old.exists():
            shutil.rmtree(old)
    sparse.mkdir()
    if info is None:
        info = colmap_info(colmap) if method == "glomap" or loop_detection else ColmapInfo()
    if info.version:
        r.log(info.describe())
    if info.gpu is False:
        r.log("WARNING: this COLMAP build has no GPU support, so SIFT runs on the CPU. Get the CUDA build.")

    # Feature extraction: SIFT on the GPU is COLMAP's default in CUDA builds (FeatureExtraction.use_gpu in
    # 4.x, SiftExtraction.use_gpu in 3.x, both default 1), so no flag is passed and both versions work.
    extract = [colmap, "feature_extractor", "--database_path", str(db), "--image_path", str(images),
               "--ImageReader.single_camera", "1" if single_camera else "0"]
    if pinhole_params:
        extract += ["--ImageReader.camera_model", "PINHOLE",
                    "--ImageReader.camera_params", ",".join(f"{v:.4f}" for v in pinhole_params)]
    else:
        extract += ["--ImageReader.camera_model", "OPENCV_FISHEYE" if fisheye else "OPENCV"]
    if masks:
        extract += ["--ImageReader.mask_path", str(masks)]

    match = [colmap, f"{matcher}_matcher", "--database_path", str(db)]
    if matcher == "sequential" and seq_overlap:
        match += ["--SequentialMatching.overlap", str(seq_overlap)]
    # Loop detection needs a vocabulary tree. COLMAP 4.x downloads its default one on first use;
    # 3.x needs a path to one, so it is only switched on for 4.x.
    loop = matcher == "sequential" and loop_detection and bool(info.version) and info.version[0] >= 4
    if matcher == "sequential" and loop_detection and not loop:
        r.log("Loop detection skipped: needs COLMAP 4.0+ (older versions need a vocab tree file).")

    mapper_kind = "colmap"
    if method == "glomap":
        if info.has_global_mapper:
            mapper_kind = "global"
        elif glomap and os.path.isfile(glomap):
            mapper_kind = "glomap"
        else:
            r.log("GLOMAP not available: this COLMAP has no global_mapper (needs COLMAP 4.0+) and glomap.exe "
                  "was not found. Update COLMAP from github.com/colmap/colmap/releases (CUDA build) or set "
                  "glomap.exe. Falling back to the classic COLMAP mapper for this run.")

    steps: list[tuple[str, Callable[[], None]]] = [("Extracting features", lambda: r.run(extract))]

    def do_match():
        if not loop:
            r.run(match)
            return
        try:
            r.run(match + ["--SequentialMatching.loop_detection", "1"])
        except RuntimeError as e:
            # Most likely the vocab tree could not be downloaded. Pairs already matched are kept in the DB.
            r.log(f"Sequential matching with loop detection failed ({e}); retrying without loop detection.")
            r.run(match)

    steps.append(("Matching features" + (" (with loop detection)" if loop else ""), do_match))

    def classic():
        cmd = [colmap, "mapper", "--database_path", str(db), "--image_path", str(images),
               "--output_path", str(sparse)]
        if pinhole_params:
            cmd += ["--Mapper.ba_refine_focal_length", "0", "--Mapper.ba_refine_principal_point", "0",
                    "--Mapper.ba_refine_extra_params", "0"]
        r.run(cmd)

    def global_or_fallback(run_global: Callable[[], None], name: str):
        try:
            run_global()
            if any(p.is_dir() for p in sparse.iterdir()):
                return
            r.log(f"{name} produced no model.")
        except (RuntimeError, OSError) as e:
            r.log(f"{name} failed: {e}")
        r.log("Falling back to the classic COLMAP mapper (reusing the features and matches).")
        shutil.rmtree(sparse)
        sparse.mkdir()
        classic()

    if mapper_kind == "global":
        def run_global():
            # view_graph_calibrator edits intrinsics and two-view geometries in place, so it works on a copy
            # (COLMAP docs, "global_mapper"); the untouched database.db stays for the classic fallback.
            shutil.copy2(db, db_global)
            if not pinhole_params:
                r.run([colmap, "view_graph_calibrator", "--database_path", str(db_global)])
            cmd = [colmap, "global_mapper", "--database_path", str(db_global), "--image_path", str(images),
                   "--output_path", str(sparse)]
            if pinhole_params:
                cmd += ["--GlobalMapper.ba_refine_focal_length", "0", "--GlobalMapper.ba_refine_principal_point", "0",
                        "--GlobalMapper.ba_refine_extra_params", "0"]
            r.run(cmd)
        steps.append(("Reconstructing (GLOMAP, COLMAP global_mapper)", lambda: global_or_fallback(run_global, "global_mapper")))
    elif mapper_kind == "glomap":
        def run_glomap():
            cmd = [glomap, "mapper", "--database_path", str(db), "--image_path", str(images),
                   "--output_path", str(sparse)]
            if pinhole_params:
                cmd += ["--BundleAdjustment.optimize_intrinsics", "0", "--BundleAdjustment.optimize_principal_point", "0"]
            r.run(cmd)
        steps.append(("Reconstructing (GLOMAP)", lambda: global_or_fallback(run_glomap, "glomap mapper")))
    else:
        steps.append(("Reconstructing (COLMAP incremental)", classic))

    total = len(steps) + 2
    for i, (label, fn) in enumerate(steps):
        on_step(i, total, label)
        fn()
    models = sorted(p for p in sparse.iterdir() if p.is_dir())
    if not models:
        raise RuntimeError("COLMAP could not build a model (not enough overlap or texture).")
    # Pick the model with most registered images (largest images.bin).
    best = max(models, key=lambda p: (p / "images.bin").stat().st_size if (p / "images.bin").exists() else 0)
    r.log(f"Using model {best.name}")
    on_step(len(steps), total, "Undistorting")
    r.run([colmap, "image_undistorter", "--image_path", str(images), "--input_path", str(best),
           "--output_path", str(und), "--output_type", "COLMAP"])
    on_step(len(steps) + 1, total, "Converting to text")
    txt = und / "sparse" / "0"
    txt.mkdir(parents=True, exist_ok=True)
    r.run([colmap, "model_converter", "--input_path", str(und / "sparse"),
           "--output_path", str(txt), "--output_type", "TXT"])
    if masks and masks.is_dir():
        copy_masks_for_training(masks, und / "masks")
    return und


def copy_masks_for_training(masks: Path, dst: Path) -> int:
    """COLMAP wants masks named <image>.jpg.png; Brush v0.3.0 matches the image's stem (<image>.png), and
    LichtFeld and newer Brush accept both. Write the stem form next to the training images."""
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    n = 0
    for m in masks.glob("*.png"):
        name = m.name[:-4]  # drop .png -> frame.jpg
        stem = Path(name).stem if Path(name).suffix.lower() in (".jpg", ".jpeg", ".png") else name
        shutil.copyfile(m, dst / f"{stem}.png")
        n += 1
    return n


def running_pids(exe_name: str) -> set[int]:
    """PIDs of running processes whose image name is exe_name (e.g. RealityScan.exe). Windows only;
    elsewhere (and on any error) it returns an empty set, so callers simply don't wait."""
    if sys.platform != "win32" or not exe_name:
        return set()
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, errors="replace", timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:
        return set()
    pids = set()
    for line in out.splitlines():
        parts = [x.strip('"') for x in line.split('","')]
        if len(parts) > 1 and parts[0].lower() == exe_name.lower() and parts[1].isdigit():
            pids.add(int(parts[1]))
    return pids


def kill_pids(pids: set[int]):
    if sys.platform != "win32":
        return
    for pid in pids:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            pass


RS_WAIT_LIMIT = 8 * 3600   # seconds; a big RealityScan alignment can take hours
RS_POLL = 5.0
RS_ALREADY_RUNNING = ("RealityScan is already running (look for its icon in the Windows system tray, "
                      "near the clock). Right-click it and choose Exit, or end RealityScan.exe in Task Manager, "
                      "then press Run Pipeline again. A second copy can't start headless while one is open.")


def wait_for_exit(r: Runner, exe_name: str, ignore: set[int], what: str,
                  limit: float | None = None, poll: float | None = None) -> bool:
    """Wait while a process named exe_name (other than the PIDs in ignore) is running. Logs once a minute,
    honours cancel (killing what it waits on). Returns True if it waited at all."""
    limit = RS_WAIT_LIMIT if limit is None else limit
    poll = RS_POLL if poll is None else poll
    t0 = time.monotonic()
    last_note = t0
    waited = False
    while True:
        pids = running_pids(exe_name) - ignore
        if not pids:
            return waited
        if not waited:
            r.log(f"{what} is still working in the background (process {', '.join(map(str, sorted(pids)))}); "
                  "waiting for it to finish...")
            waited = True
        if r.cancelled:
            kill_pids(pids)
            raise Cancelled()
        now = time.monotonic()
        if now - t0 > limit:
            raise RuntimeError(f"{what} was still running after {int(limit // 60)} minutes; gave up waiting. "
                               f"Close it from the system tray and run again.")
        if now - last_note >= 60:
            r.log(f"  {what} still working ({int((now - t0) // 60)} min)")
            last_note = now
        time.sleep(poll)


def align_realityscan(r: Runner, realityscan: str, images: Path, work: Path,
                      on_step: Callable[[int, int, str], None] | None = None) -> Path:
    """RealityScan headless alignment, ported from SplatReady's core/realityscan_processor.py.

    Same command line, same output layout (work/undistorted/{images, sparse/0}) and the same clean-up
    of RealityScan 2.0 / 2.1 output quirks. work is the equivalent of SplatReady's <output>/colmap.

    Differences from SplatReady: refuses to start while another RealityScan is open (the new one can
    hand the job to it and return at once), waits for RealityScan to really exit before reading the
    export, and reports a missing export as a plain error instead of a traceback.
    """
    if not images.exists():
        raise FileNotFoundError(f"Images folder not found: {images}")
    if not realityscan or not Path(realityscan).exists():
        raise FileNotFoundError(f"RealityScan executable not found: {realityscan or '(not set)'}. Install "
                                "RealityScan from the Epic Games Launcher and set RealityScan.exe.")
    exe_name = Path(realityscan).name
    if running_pids(exe_name):
        raise RuntimeError(RS_ALREADY_RUNNING)
    project_dir = work
    und = project_dir / "undistorted"
    und_images = und / "images"
    sparse_dir = und / "sparse"
    sparse_0 = sparse_dir / "0"
    if und.exists():  # a rerun must not mix in last run's images (SplatReady doesn't clear; we do)
        shutil.rmtree(und, ignore_errors=True)
    for d in (und_images, sparse_0):
        d.mkdir(parents=True, exist_ok=True)
    project_file = project_dir / "realityscan_project.rsproj"
    registration_file = sparse_0 / "registration.txt"
    (sparse_0 / "points3D.txt").write_text(
        "# 3D point list with one line of data per point:\n"
        "#   POINT3D_ID, X, Y, Z, R, G, B, ERROR, TRACK[] as (IMAGE_ID, POINT2D_IDX)\n"
        "# Number of points: 0\n")
    cmd = [realityscan, "-headless", "-newScene", "-addFolder", str(images), "-set", "appIncSubdirs=false",
           "-align", "-selectMaximalComponent", "-exportRegistration", str(registration_file),
           "-exportUndistortedImages", str(und_images), "-save", str(project_file), "-quit"]
    if on_step:
        on_step(0, 2, "Aligning in RealityScan (headless)")
    t0 = time.monotonic()
    r.run(cmd)
    # RealityScan.exe can return straight away while the real work carries on in another process.
    if wait_for_exit(r, exe_name, set(), "RealityScan"):
        r.log(f"RealityScan finished after {int((time.monotonic() - t0) // 60)} min")
    if on_step:
        on_step(1, 2, "Collecting RealityScan export")
    sparse_0.mkdir(parents=True, exist_ok=True)   # never assume the folder survived the run
    und_images.mkdir(parents=True, exist_ok=True)
    r.log("Registration exported" if registration_file.exists() else "Warning: registration.txt was not created")
    n = len(list(und_images.glob("*")))
    r.log(f"Exported {n} undistorted images" if n else "Warning: no undistorted images were exported")
    # RealityScan 2.1 nests sparse/0/sparse/0/{cameras,images,points3D}.txt; move them up.
    for name in ("cameras.txt", "images.txt", "points3D.txt"):
        target = sparse_0 / name
        if target.exists() and (name != "points3D.txt" or target.stat().st_size > 200):
            continue
        for f in sparse_dir.rglob(name):
            if f.parent != sparse_0 and f.stat().st_size > 0:
                shutil.copy2(f, target)
                r.log(f"  Copied {name} from {f.parent}")
                break
    # RealityScan 2.0 drops images into sparse/0, 2.1 makes nested folders: remove both.
    for item in list(sparse_0.iterdir()):
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
        elif item.suffix.lower() != ".txt":
            item.unlink(missing_ok=True)
    for extra in ("registration.txt", "imagelist.lst"):
        (sparse_0 / extra).unlink(missing_ok=True)
    missing = [m for m in ("cameras.txt", "images.txt") if not (sparse_0 / m).exists()]
    if missing:
        if not n:
            raise RuntimeError("RealityScan finished without exporting an alignment (no cameras and no "
                               "undistorted images). Make sure RealityScan is fully closed, including its "
                               "system tray icon, then run again. If it fails again, open RealityScan, add the "
                               "images folder and press Align once to see whether the images align at all.")
        raise RuntimeError(f"RealityScan did not export {', '.join(missing)}. Try aligning once in the "
                           "RealityScan app to check the images align.")
    return und
