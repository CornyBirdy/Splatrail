"""Per-image sharpness and consistency checks. Needs Pillow only."""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image, ImageFilter, ImageStat

_LAPLACIAN = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)


@dataclass
class ImageScore:
    name: str
    sharpness: float
    width: int
    height: int
    flagged: bool = False
    reason: str = ""


def sharpness(path: Path, max_side: int = 640) -> tuple[float, int, int]:
    """Variance of the Laplacian on a downscaled grey copy (higher is sharper)."""
    with Image.open(path) as im:
        w, h = im.size
        im.draft("L", (max_side, max_side))
        g = im.convert("L")
        g.thumbnail((max_side, max_side))
        lap = g.filter(_LAPLACIAN)
        return float(ImageStat.Stat(lap).var[0]), w, h


def score_images(folder: Path, names: list[str],
                 progress: Callable[[float], None] | None = None,
                 relative_threshold: float = 0.4) -> list[ImageScore]:
    scores: list[ImageScore] = []
    for i, n in enumerate(names):
        try:
            s, w, h = sharpness(folder / n)
            scores.append(ImageScore(n, s, w, h))
        except Exception as e:  # unreadable image
            scores.append(ImageScore(n, 0.0, 0, 0, True, f"unreadable ({e.__class__.__name__})"))
        if progress:
            progress((i + 1) / len(names))
    flag_blurry(scores, relative_threshold)
    return scores


def flag_blurry(scores: list[ImageScore], relative_threshold: float = 0.4) -> None:
    """Flag images far below the median sharpness. Relative, because absolute values depend on scene."""
    good = [s.sharpness for s in scores if s.width]
    if not good:
        return
    med = statistics.median(good)
    sizes = {}
    for s in scores:
        sizes[(s.width, s.height)] = sizes.get((s.width, s.height), 0) + 1
    common = max(sizes, key=sizes.get)
    for s in scores:
        if s.flagged:
            continue
        if med > 0 and s.sharpness < relative_threshold * med:
            s.flagged, s.reason = True, f"blurry ({s.sharpness / med:.0%} of median)"
        elif (s.width, s.height) != common:
            s.flagged, s.reason = True, f"odd size {s.width}x{s.height}"


def summarise(scores: list[ImageScore]) -> str:
    if not scores:
        return "No images scored."
    flagged = [s for s in scores if s.flagged]
    vals = [s.sharpness for s in scores if s.width]
    med = statistics.median(vals) if vals else 0
    return f"{len(scores)} images, median sharpness {med:.0f}, {len(flagged)} flagged"
