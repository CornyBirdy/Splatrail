"""Guessing what was dropped on the window, and where its output goes. No Qt, so it is tested headless."""
from __future__ import annotations

from pathlib import Path

from . import colmap_model as cm
from . import osv360 as osv
from . import phone as ph
from .pipeline import VIDEO_EXTS
from .tools import DATASET, OSV360, PHONE, PHOTOS, VIDEO


def _looks_360(p: Path) -> bool:
    """Equirect exports are usually named so (Osmo 360 / Insta360 / OpenOSV)."""
    n = p.name.lower()
    return any(k in n for k in ("360", "equirect", "_er.", "osv"))


def guess_kind(path: str | Path) -> int | None:
    """Input type for a dropped file or folder, or None if it can't be used."""
    p = Path(path)
    try:
        if p.is_file():
            ext = p.suffix.lower()
            if ext in osv.OSV_EXTS:
                return OSV360
            if ext == ".zip":
                return PHONE
            if ext in VIDEO_EXTS:
                return OSV360 if _looks_360(p) else VIDEO
            if ext in cm.IMAGE_EXTS:
                return PHOTOS  # a photo: use its folder
            return None
        if not p.is_dir():
            return None
        if ph.is_phone_capture(p):
            return PHONE
        if cm.find_sparse_dir(p) is not None and cm.find_images_dir(p) is not None:
            return DATASET
        files = [c for c in p.iterdir() if c.is_file()]
        if any(c.suffix.lower() in osv.OSV_EXTS for c in files):
            return OSV360
        if any(c.suffix.lower() in cm.IMAGE_EXTS for c in files):
            return PHOTOS
        if (p / "images").is_dir():
            return PHOTOS
        if any(c.suffix.lower() in VIDEO_EXTS for c in files):
            return VIDEO
    except OSError:
        return None
    return None


def normalise_source(path: str | Path, kind: int) -> str:
    """A single photo stands for its folder; a photo folder with an images/ subfolder uses that."""
    p = Path(path)
    if kind == PHOTOS:
        if p.is_file():
            p = p.parent
        elif (p / "images").is_dir() and not any(c.suffix.lower() in cm.IMAGE_EXTS for c in p.iterdir()):
            p = p / "images"
    return str(p)


def default_output(source: str | Path) -> str:
    """<parent>/<name>_splatrail next to the input, e.g. D:\\Clips\\garden.mp4 -> D:\\Clips\\garden_splatrail."""
    p = Path(source)
    name = p.stem if p.suffix else p.name
    if name.lower() == "images" and p.parent.name:
        p, name = p.parent, p.parent.name
    return str(p.parent / f"{name or 'scan'}_splatrail")
