"""Splatrail phone captures: the Android app's export (images/ + sparse/0 COLMAP text model with ARCore poses).

Three ways to use one (setting phone_mode):

0 Refine (default): COLMAP finds features in the photos, then triangulates points from the ARCore poses
  (point_triangulator) and bundle-adjusts them (bundle_adjuster). The phone's poses are the starting point,
  so tracking problems that defeat a from-scratch alignment don't matter, and the result gets real seed
  points. This is COLMAP's documented "reconstruct from known poses" route. If any step fails, the run
  carries on with the phone poses as they are.
1 As is: train straight on the ARCore poses.
2 From scratch: ignore the poses and align images/ like any folder of photos.

The export may be the .zip the app shares, or the unzipped folder.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Callable

from . import colmap_model as cm
from .installer import safe_extract
from .pipeline import Runner, colmap_info

REFINE, AS_IS, SCRATCH = 0, 1, 2
MODE_LABELS = ["Refine the phone's poses with COLMAP (best)", "Use the phone's poses as they are (fastest)",
               "Ignore the poses, align from scratch"]


def find_capture_root(path: Path) -> Path | None:
    """The folder holding images/ and sparse/ (the export's own folder, or one level down)."""
    for cand in [path] + (sorted(p for p in path.iterdir() if p.is_dir()) if path.is_dir() else []):
        if (cand / "images").is_dir() and cm.find_sparse_dir(cand) is not None:
            return cand
    return None


def is_phone_capture(path: Path) -> bool:
    root = find_capture_root(path) if path.is_dir() else None
    return root is not None and (root / "splatrail.json").exists()


def unpack(path: Path, out: Path, log: Callable[[str], None]) -> Path:
    """Unzip a shared export into <out>/phone_capture if needed; return the capture root."""
    if path.is_file() and path.suffix.lower() == ".zip":
        dest = out / "phone_capture"
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        log(f"Unzipping {path.name}")
        safe_extract(path, dest)
        path = dest
    root = find_capture_root(path)
    if root is None:
        raise RuntimeError("That is not a Splatrail phone capture: no images/ and sparse/0 inside. Export the scan "
                           "from the Android app (Export > Share zip) and pick the zip or its unzipped folder.")
    meta = root / "splatrail.json"
    if meta.exists():
        try:
            m = json.loads(meta.read_text(encoding="utf-8"))
            log(f"Phone capture '{m.get('name', root.name)}': {m.get('frames', '?')} frames, "
                f"{m.get('seed_points', 0)} seed points, loop closed: {m.get('loop_closed', '?')}")
        except (OSError, ValueError):
            pass
    return root


# ---- the model, as text --------------------------------------------------------------------------------
def read_model(sparse: Path) -> tuple[dict[int, list[str]], list[list[str]]]:
    """cameras {id: line parts}, images [header parts] from a text model (observation lines dropped)."""
    cams = {}
    for line in cm._data_lines(sparse / "cameras.txt"):
        p = line.split()
        if len(p) >= 5:
            cams[int(p[0])] = p
    imgs = []
    lines = cm._image_lines(sparse / "images.txt")
    for header in lines[0::2]:
        p = header.split()
        if len(p) >= 10:
            imgs.append(p)
    return cams, imgs


def db_images(db: Path) -> dict[str, tuple[int, int]]:
    """{name: (image_id, camera_id)} from a COLMAP database (same columns in 3.x and 4.x)."""
    con = sqlite3.connect(str(db))
    try:
        return {name: (iid, cid) for iid, name, cid in con.execute("SELECT image_id, name, camera_id FROM images")}
    finally:
        con.close()


def write_prior_model(cams: dict[int, list[str]], imgs: list[list[str]], ids: dict[str, tuple[int, int]],
                      out: Path) -> int:
    """Rewrite the phone model so its image and camera ids are the database's (matched by file name), with
    no 2D points and no 3D points: the input point_triangulator expects. Returns images kept."""
    out.mkdir(parents=True, exist_ok=True)
    cam_lines: dict[int, str] = {}
    img_lines: list[str] = []
    for p in imgs:
        name = " ".join(p[9:])
        if name not in ids:
            continue
        iid, cid = ids[name]
        src = cams.get(int(p[8]))
        if src is None:
            continue
        cam_lines.setdefault(cid, " ".join([str(cid)] + src[1:]))
        img_lines.append(" ".join([str(iid)] + p[1:8] + [str(cid), name]))
        img_lines.append("")
    (out / "cameras.txt").write_text("# Camera list\n" + "\n".join(cam_lines[k] for k in sorted(cam_lines)) + "\n",
                                     encoding="utf-8")
    (out / "images.txt").write_text("# Image list\n" + "\n".join(img_lines) + "\n", encoding="utf-8")
    (out / "points3D.txt").write_text("# 3D point list\n", encoding="utf-8")
    return len(img_lines) // 2


def _link_or_copy_tree(src: Path, dst: Path):
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    for f in src.iterdir():
        if f.is_file() and f.suffix.lower() in cm.IMAGE_EXTS:
            try:
                (dst / f.name).hardlink_to(f)
            except OSError:
                shutil.copy2(f, dst / f.name)


def refine(r: Runner, colmap: str, root: Path, work: Path, on_step: Callable[[int, int, str], None],
           loop_detection: bool = True) -> Path:
    """Features + sequential matching, then triangulate and bundle-adjust from the ARCore poses.
    Returns a dataset folder (images/ + sparse/0 text). Raises on failure (the caller falls back)."""
    sparse_in = cm.find_sparse_dir(root)
    if sparse_in is None or not (sparse_in / "images.txt").exists():
        raise RuntimeError("The capture has no text COLMAP model to start from.")
    cams, imgs = read_model(sparse_in)
    if not imgs:
        raise RuntimeError("The capture's images.txt has no poses.")
    images = root / "images"
    work.mkdir(parents=True, exist_ok=True)
    db = work / "database.db"
    db.unlink(missing_ok=True)
    for d in ("prior", "triangulated", "adjusted", "dataset"):
        if (work / d).exists():
            shutil.rmtree(work / d)
    info = colmap_info(colmap)
    if info.version:
        r.log(info.describe())
    one_cam = len({tuple(c[1:]) for c in cams.values()}) == 1
    extract = [colmap, "feature_extractor", "--database_path", str(db), "--image_path", str(images),
               "--ImageReader.camera_model", next(iter(cams.values()))[1] if one_cam else "PINHOLE",
               "--ImageReader.single_camera", "1" if one_cam else "0"]
    if one_cam:
        extract += ["--ImageReader.camera_params", ",".join(next(iter(cams.values()))[4:])]
    names = [" ".join(p[9:]) for p in imgs]
    # Only the posed images: a list file keeps stray files (and .xmp sidecars) out of the database.
    image_list = work / "image_list.txt"
    image_list.write_text("\n".join(names) + "\n", encoding="utf-8")
    extract += ["--image_list_path", str(image_list)]
    match = [colmap, "sequential_matcher", "--database_path", str(db), "--SequentialMatching.overlap", "15"]
    loop = loop_detection and bool(info.version) and info.version[0] >= 4
    total = 5
    on_step(0, total, "Finding features in the phone photos")
    r.run(extract)
    on_step(1, total, "Matching neighbouring photos" + (" (with loop detection)" if loop else ""))
    if loop:
        try:
            r.run(match + ["--SequentialMatching.loop_detection", "1"])
        except RuntimeError as e:
            r.log(f"Loop detection failed ({e}); matching without it.")
            r.run(match)
    else:
        r.run(match)
    kept = write_prior_model(cams, imgs, db_images(db), work / "prior")
    r.log(f"Starting from {kept} of {len(imgs)} phone poses")
    if kept < 10:
        raise RuntimeError("Fewer than 10 phone photos made it into COLMAP's database.")
    on_step(2, total, "Triangulating points from the phone poses")
    (work / "triangulated").mkdir()
    r.run([colmap, "point_triangulator", "--database_path", str(db), "--image_path", str(images),
           "--input_path", str(work / "prior"), "--output_path", str(work / "triangulated")])
    on_step(3, total, "Refining the poses (bundle adjustment)")
    (work / "adjusted").mkdir()
    r.run([colmap, "bundle_adjuster", "--input_path", str(work / "triangulated"),
           "--output_path", str(work / "adjusted")])
    on_step(4, total, "Writing the refined dataset")
    out = work / "dataset"
    txt = out / "sparse" / "0"
    txt.mkdir(parents=True)
    r.run([colmap, "model_converter", "--input_path", str(work / "adjusted"), "--output_path", str(txt),
           "--output_type", "TXT"])
    _link_or_copy_tree(images, out / "images")
    info2 = cm.inspect_dataset(out)
    if info2.points == 0:
        raise RuntimeError("Refinement produced no 3D points (the photos did not match each other).")
    r.log(f"Refined: {len(info2.registered)} poses, {info2.points} points")
    return out
