"""360 input: stitch Osmo 360 .osv clips with OpenOSV, then cut equirect video into pinhole views.

OpenOSV (https://github.com/Kemerd/OpenOSV) ships a command-line tool, ``osvtool.exe``, in the
``cli`` folder of its release zip. We call its documented render command:

    osvtool render CLIP.OSV --all --mode equirect --color 709 --stab off --out CLIP_360.mp4

then sample frames from that equirect video with FFmpeg's ``v360`` filter, writing N flat views
per frame (and optional masks that hide the operator and the pole for COLMAP / LichtFeld).
"""
from __future__ import annotations

import glob
import math
import shutil
from dataclasses import dataclass
from pathlib import Path

from .pipeline import VIDEO_EXTS, Runner, which

OSV_EXTS = {".osv"}
STAB_MODES = ["off", "horizon", "full", "smooth", "smooth-horizon"]  # osvtool render --stab values


def _osvtool_guesses() -> list[str]:
    home = Path.home()
    fixed = [
        r"C:\OpenOSV\cli\osvtool.exe",
        r"C:\Program Files\OpenOSV\cli\osvtool.exe",
        str(home / "OpenOSV" / "cli" / "osvtool.exe"),
        str(home / "Desktop" / "OpenOSV" / "cli" / "osvtool.exe"),
    ]
    # Release zips unzipped in place, e.g. Downloads\OpenOSV-1.4.0-windows\cli\osvtool.exe
    globbed = []
    for base in (home / "Downloads", home / "Desktop", Path("C:/")):
        globbed += glob.glob(str(base / "OpenOSV*" / "cli" / "osvtool.exe"))
        globbed += glob.glob(str(base / "OpenOSV*" / "*" / "cli" / "osvtool.exe"))
    return fixed + sorted(globbed, reverse=True)  # newest-looking version name first


def find_osvtool() -> str:
    return which("osvtool", _osvtool_guesses()) or ""


def inputs_360(path: Path) -> list[Path]:
    """A single .osv / equirect video, or every one of them in a folder (not recursive)."""
    exts = OSV_EXTS | VIDEO_EXTS
    if path.is_file():
        if path.suffix.lower() not in exts:
            raise RuntimeError(f"{path.name} is not an .osv or video file.")
        return [path]
    if not path.is_dir():
        raise RuntimeError(f"Input not found: {path}")
    return sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() in exts)


def is_osv(path: Path) -> bool:
    return path.suffix.lower() in OSV_EXTS


def check_osvtool(osvtool: str) -> None:
    if not osvtool:
        raise RuntimeError(
            "OpenOSV's osvtool.exe was not found, so .osv clips can't be stitched. Download OpenOSV from "
            "github.com/Kemerd/OpenOSV/releases, unzip it (for example to C:\\OpenOSV), and set the "
            "osvtool.exe path to the cli\\osvtool.exe inside it.")
    if not Path(osvtool).is_file() and not shutil.which(osvtool):
        raise RuntimeError(f"osvtool.exe not found at: {osvtool}")


def stitch_osv(r: Runner, osvtool: str, ffmpeg: str, clip: Path, out_mp4: Path, *, stab: str = "off",
               extra_args: str = "") -> Path:
    """Render one .osv to an equirect .mp4 with OpenOSV. Skips the render if out_mp4 already exists."""
    check_osvtool(osvtool)
    if out_mp4.exists() and out_mp4.stat().st_size > 0:
        r.log(f"Already stitched, reusing {out_mp4.name} (delete it to stitch again)")
        return out_mp4
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_mp4.with_name(out_mp4.stem + ".partial.mp4")
    if tmp.exists():
        tmp.unlink()
    cmd = [osvtool, "render", str(clip), "--all", "--mode", "equirect", "--color", "709",
           "--stab", stab, "--crf", "16", "--no-audio", "--out", str(tmp)]
    if ffmpeg:
        cmd += ["--ffmpeg", ffmpeg]
    cmd += extra_args.split()
    r.run(cmd)
    if not tmp.exists() or tmp.stat().st_size == 0:
        raise RuntimeError(f"osvtool finished but wrote no video for {clip.name}.")
    tmp.replace(out_mp4)
    return out_mp4


@dataclass
class ViewSpec:
    """Square pinhole views cut from each equirect frame, in up to three rings.

    View indexes run around the horizon ring first (0 .. views-1), then the up ring, then the down ring.
    Every view shares one FOV and size, so COLMAP can treat them all as one PINHOLE camera.

    Default layout (6 around + 3 up at +50 + 3 down at -50, 90 degree FOV) was checked numerically
    (sampling the sphere): it leaves no gap anywhere outside the masked areas, and every view shares
    at least ~31% of its area with its nearest neighbour. Horizon-only views stop at about +/-41 degrees
    (the corners of the seam between two views), so sky and floor were never seen before.
    The up/down rings start at yaw 0 and are spaced 120 degrees apart, so none points straight at the
    operator (yaw 180 by default).
    """
    views: int = 6          # views evenly spaced around the horizon
    fov: float = 90.0       # per-view field of view (square views, so horizontal = vertical)
    pitch: float = 0.0      # tilt the horizon ring up (+) or down (-)
    size: int = 1600        # square view size in pixels
    quality: int = 2        # FFmpeg JPEG q:v, 2 (best) .. 6 (smallest)
    drop: str = ""          # comma list of view indexes to skip, e.g. "3"
    up_views: int = 0       # extra ring looking up at the sky (0 = none)
    up_pitch: float = 50.0  # degrees above the horizon
    down_views: int = 0     # extra ring looking down at the floor (0 = none)
    down_pitch: float = 50.0  # degrees below the horizon

    @property
    def total(self) -> int:
        return self.views + max(0, self.up_views) + max(0, self.down_views)

    def kept(self) -> list[int]:
        drop = {int(x) for x in self.drop.replace(" ", "").split(",") if x.strip().lstrip("-").isdigit()}
        keep = [i for i in range(self.total) if i not in drop]
        if not keep:
            raise RuntimeError("Every view is dropped; keep at least one.")
        return keep

    def _ring(self, i: int) -> tuple[int, int, float]:
        """(index within ring, ring size, ring pitch) for global view index i."""
        if i < self.views:
            return i, self.views, self.pitch
        i -= self.views
        if i < self.up_views:
            return i, self.up_views, self.up_pitch
        return i - self.up_views, self.down_views, -self.down_pitch

    def yaw(self, i: int) -> float:
        k, n, _ = self._ring(i)
        return (k * 360.0 / n + 180.0) % 360.0 - 180.0

    def pitch_of(self, i: int) -> float:
        return self._ring(i)[2]

    def describe(self) -> str:
        parts = [f"{self.views} around"]
        if self.up_views:
            parts.append(f"{self.up_views} up")
        if self.down_views:
            parts.append(f"{self.down_views} down")
        return ", ".join(parts)

    def focal(self) -> float:
        """Pinhole focal length in pixels for these square views."""
        return (self.size / 2.0) / math.tan(math.radians(self.fov) / 2.0)


def _f(x: float) -> str:
    return f"{x:.3f}".rstrip("0").rstrip(".")


def _v360(spec: ViewSpec, i: int, interp: str) -> str:
    return (f"v360=e:flat:yaw={_f(spec.yaw(i))}:pitch={_f(spec.pitch_of(i))}:h_fov={_f(spec.fov)}:"
            f"v_fov={_f(spec.fov)}:w={spec.size}:h={spec.size}:interp={interp}")


def split_equirect(r: Runner, ffmpeg: str, video: Path, img_dir: Path, prefix: str, fps: float,
                   spec: ViewSpec) -> int:
    """One decode, N v360 crops. Writes <prefix>f00001_v0.jpg ... into img_dir. Returns images written."""
    keep = spec.kept()
    img_dir.mkdir(parents=True, exist_ok=True)
    before = sum(1 for _ in img_dir.glob("*.jpg"))
    fc = f"[0:v]fps={_f(fps)},split={len(keep)}" + "".join(f"[s{i}]" for i in keep) + ";"
    fc += ";".join(f"[s{i}]{_v360(spec, i, 'cubic')}[v{i}]" for i in keep)
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(video), "-filter_complex", fc]
    for i in keep:
        cmd += ["-map", f"[v{i}]", "-q:v", str(spec.quality), "-start_number", "1",
                str(img_dir / f"{prefix}f%05d_v{i}.jpg")]
    r.run(cmd)
    return sum(1 for _ in img_dir.glob("*.jpg")) - before


def write_masks(r: Runner, ffmpeg: str, img_dir: Path, mask_dir: Path, spec: ViewSpec, *,
                operator_yaw: float = 180.0, operator_width: float = 70.0, nadir_deg: float = 40.0) -> int:
    """A mask per image (white = keep, black = operator sector + pole band), named <image>.jpg.png.

    That name is what COLMAP's --ImageReader.mask_path expects, and LichtFeld's masks/ loader accepts it.
    The operator is fixed relative to the camera, so each view direction needs one mask, copied per frame.
    """
    keep = spec.kept()
    mask_dir.mkdir(parents=True, exist_ok=True)
    cx = f"(iw/2+({_f(operator_yaw)})/360*iw)"
    hw = f"({_f(operator_width)}/360*iw/2)"
    ny = f"(ih*(90+{_f(nadir_deg)})/180)"
    boxes = ",".join(f"drawbox=x={cx}-{hw}{off}:y=0:w=2*{hw}:h=ih:color=black:t=fill" for off in ("", "-iw", "+iw"))
    fc = (f"color=white:s=1920x960,format=gray,{boxes},drawbox=x=0:y={ny}:w=iw:h=ih:color=black:t=fill,"
          f"split={len(keep)}" + "".join(f"[m{i}]" for i in keep) + ";")
    fc += ";".join(f"[m{i}]{_v360(spec, i, 'near')},lutyuv=y='if(gt(val,128),255,0)'[o{i}]" for i in keep)
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-filter_complex", fc]
    for i in keep:
        cmd += ["-map", f"[o{i}]", "-frames:v", "1", str(mask_dir / f"_view_v{i}.png")]
    r.run(cmd)
    n = 0
    for img in sorted(img_dir.glob("*.jpg")):
        view = img.stem.rsplit("_", 1)[-1]  # "v3"
        src = mask_dir / f"_view_{view}.png"
        if src.exists():
            shutil.copyfile(src, mask_dir / f"{img.name}.png")
            n += 1
    for p in mask_dir.glob("_view_v*.png"):
        p.unlink()
    return n
