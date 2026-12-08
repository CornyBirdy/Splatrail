"""Read and validate a COLMAP *text* model plus its images folder. Pure Python, no lichtfeld import."""
from __future__ import annotations

import math
import shutil
from dataclasses import dataclass, field
from pathlib import Path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}


@dataclass
class Issue:
    level: str  # "error" | "warn" | "info"
    text: str


@dataclass
class DatasetInfo:
    root: Path
    images_dir: Path | None = None
    sparse_dir: Path | None = None
    image_files: list[str] = field(default_factory=list)
    registered: list[str] = field(default_factory=list)
    cameras: dict[int, tuple[str, int, int]] = field(default_factory=dict)
    centers: list[tuple[float, float, float]] = field(default_factory=list)
    points: int = 0
    binary_model: bool = False
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.level == "error" for i in self.issues)


def find_sparse_dir(root: Path) -> Path | None:
    for cand in (root / "sparse" / "0", root / "sparse", root / "undistorted" / "sparse" / "0",
                 root / "undistorted" / "sparse"):
        if any((cand / n).exists() for n in ("cameras.txt", "cameras.bin")):
            return cand
    return None


def find_images_dir(root: Path) -> Path | None:
    for cand in (root / "images", root / "undistorted" / "images"):
        if cand.is_dir():
            return cand
    return None


def list_images(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTS)


def _data_lines(path: Path):
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                yield line


def quat_to_center(q, t):
    """Camera centre in world coordinates from COLMAP qvec (w,x,y,z) and tvec."""
    w, x, y, z = q
    n = math.sqrt(w * w + x * x + y * y + z * z) or 1.0
    w, x, y, z = w / n, x / n, y / n, z / n
    r = [
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ]
    # centre = -R^T t
    return tuple(-sum(r[i][j] * t[i] for i in range(3)) for j in range(3))


def _image_lines(path: Path) -> list[str]:
    """images.txt alternates pose line / observation line; the observation line may be empty."""
    raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return [l.strip() for l in raw if not l.startswith("#")]


def parse_images_txt(path: Path):
    """Returns list of (name, camera_id, center)."""
    lines = _image_lines(path)
    out = []
    for header in lines[0::2]:
        p = header.split()
        if len(p) < 10:
            continue
        q = tuple(float(v) for v in p[1:5])
        t = tuple(float(v) for v in p[5:8])
        out.append((" ".join(p[9:]), int(p[8]), quat_to_center(q, t)))
    return out


def parse_cameras_txt(path: Path):
    cams = {}
    for line in _data_lines(path):
        p = line.split()
        if len(p) >= 4:
            cams[int(p[0])] = (p[1], int(p[2]), int(p[3]))
    return cams


def inspect_dataset(root: str | Path) -> DatasetInfo:
    root = Path(root)
    info = DatasetInfo(root=root)
    if not root.is_dir():
        info.issues.append(Issue("error", f"Folder does not exist: {root}"))
        return info

    info.images_dir = find_images_dir(root)
    if info.images_dir is None:
        info.issues.append(Issue("error", "No images/ folder found."))
    else:
        info.image_files = list_images(info.images_dir)
        info.issues.append(Issue("info", f"{len(info.image_files)} images in {info.images_dir.name}/"))
        if len(info.image_files) < 30:
            info.issues.append(Issue("warn", "Fewer than 30 images. Splats usually need 100 or more."))

    info.sparse_dir = find_sparse_dir(root)
    if info.sparse_dir is None:
        info.issues.append(Issue("error", "No COLMAP model (sparse/0/cameras.txt or .bin) found."))
        return info

    sp = info.sparse_dir
    if (sp / "images.txt").exists() and (sp / "cameras.txt").exists():
        info.cameras = parse_cameras_txt(sp / "cameras.txt")
        regs = parse_images_txt(sp / "images.txt")
        info.registered = [r[0] for r in regs]
        info.centers = [r[2] for r in regs]
        if (sp / "points3D.txt").exists():
            info.points = sum(1 for _ in _data_lines(sp / "points3D.txt"))
    elif (sp / "images.bin").exists():
        info.binary_model = True
        info.issues.append(Issue("info", "Binary COLMAP model. LichtFeld can load it, but "
                                         "quality pruning needs the text model (use 'Convert to text')."))
        return info
    else:
        info.issues.append(Issue("error", f"Incomplete COLMAP model in {sp}"))
        return info

    info.issues.append(Issue("info", f"{len(info.cameras)} camera(s), {len(info.registered)} registered "
                                     f"poses, {info.points} seed points"))
    if info.images_dir is not None:
        on_disk = set(info.image_files)
        missing = [n for n in info.registered if n not in on_disk and Path(n).name not in on_disk]
        if missing:
            info.issues.append(Issue("error", f"{len(missing)} registered images missing on disk "
                                             f"(first: {missing[0]})"))
        unreg = on_disk - {Path(n).name for n in info.registered} - set(info.registered)
        if info.image_files and len(unreg) / len(info.image_files) > 0.2:
            info.issues.append(Issue("warn", f"{len(unreg)} of {len(info.image_files)} images have no pose "
                                             "(alignment dropped them)."))
        elif unreg:
            info.issues.append(Issue("info", f"{len(unreg)} images have no pose and will be ignored."))
    if len(info.registered) < 10:
        info.issues.append(Issue("error", "Fewer than 10 registered poses: alignment failed or is incomplete."))
    if any(not all(math.isfinite(c) for c in ctr) for ctr in info.centers):
        info.issues.append(Issue("error", "Some camera poses contain NaN or infinity."))
    if len(info.cameras) > 1:
        info.issues.append(Issue("warn", f"{len(info.cameras)} different cameras. Fine if intended; "
                                         "single_camera alignment is usually better for one phone."))
    if info.points == 0:
        info.issues.append(Issue("info", "No seed points. LichtFeld will use random initialisation."))
    if len(set(info.centers)) < len(info.centers):
        info.issues.append(Issue("warn", "Some images share identical camera positions."))
    return info


def prune_images(root: str | Path, names: list[str]) -> int:
    """Drop images from the text model and move the files to <images>_rejected/. Keeps .bak copies."""
    info = inspect_dataset(root)
    if info.sparse_dir is None or info.binary_model or info.images_dir is None:
        raise ValueError("Pruning needs a COLMAP text model and an images folder.")
    drop = set(names)
    img_txt = info.sparse_dir / "images.txt"
    shutil.copy2(img_txt, img_txt.with_suffix(".txt.bak"))
    kept_header, kept_pts, removed = [], [], 0
    raw = img_txt.read_text(encoding="utf-8", errors="replace").splitlines()
    comments = [l for l in raw if l.startswith("#")]
    data = [l for l in raw if not l.startswith("#")]
    if data and not data[-1].strip():
        data.pop()  # trailing newline artefact
    out = list(comments)
    for i in range(0, len(data), 2):
        head = data[i].split()
        if len(head) < 10:
            continue
        name = " ".join(head[9:])
        if name in drop:
            removed += 1
            continue
        out.append(data[i])
        out.append(data[i + 1] if i + 1 < len(data) else "")
    img_txt.write_text("\n".join(out) + "\n", encoding="utf-8")
    rej = info.images_dir.parent / (info.images_dir.name + "_rejected")
    rej.mkdir(exist_ok=True)
    for n in drop:
        src = info.images_dir / n
        if src.exists():
            src.replace(rej / Path(n).name)
    return removed
