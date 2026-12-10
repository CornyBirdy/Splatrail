"""Train a few hundred steps with the bundled Brush on a tiny made-up dataset, through Splatrail's own code.

The GitHub Windows machines have no GPU, so this only works if Brush finds a software adapter (WARP).
It is a check of the command line Splatrail builds against the real Brush, not of quality. Usage:
    python packaging/brush_smoke.py <brush_app.exe> <work dir>
"""
import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image  # noqa: E402

from splatrail.core import brush as br  # noqa: E402
from splatrail.core import pipeline as pl  # noqa: E402


def make_dataset(root: Path, n: int = 8):
    (root / "images").mkdir(parents=True, exist_ok=True)
    sp = root / "sparse" / "0"
    sp.mkdir(parents=True, exist_ok=True)
    (sp / "cameras.txt").write_text("1 PINHOLE 160 120 140 140 80 60\n")
    lines = []
    rnd = random.Random(1)
    for i in range(n):
        a = i / n * 2 * math.pi
        # camera on a circle looking at the origin: rotation about Y by -a, centre at (3 sin a, 0, -3 cos a)
        qw, qy = math.cos(-a / 2), math.sin(-a / 2)
        c = (3 * math.sin(a), 0.0, -3 * math.cos(a))
        # t = -R c ; R is a rotation about Y by -a
        ca, sa = math.cos(-a), math.sin(-a)
        t = (-(ca * c[0] + sa * c[2]), 0.0, -(-sa * c[0] + ca * c[2]))
        name = f"{i:03d}.jpg"
        img = Image.new("RGB", (160, 120), (40 + i * 20, 120, 200 - i * 15))
        for _ in range(60):
            x, y = rnd.randrange(160), rnd.randrange(120)
            img.paste((rnd.randrange(255), rnd.randrange(255), rnd.randrange(255)), (x, y, x + 6, y + 6))
        img.save(root / "images" / name)
        lines += [f"{i + 1} {qw} 0 {qy} 0 {t[0]} {t[1]} {t[2]} 1 {name}", ""]
    (sp / "images.txt").write_text("\n".join(lines) + "\n")
    pts = [f"{k + 1} {rnd.uniform(-1, 1)} {rnd.uniform(-1, 1)} {rnd.uniform(-1, 1)} 128 128 128 0.5"
           for k in range(500)]
    (sp / "points3D.txt").write_text("\n".join(pts) + "\n")


def main():
    brush, work = sys.argv[1], Path(sys.argv[2])
    make_dataset(work / "ds")
    r = pl.Runner(lambda line: print(line, flush=True))
    ply = br.train(r, brush, work / "ds", work / "out", steps=300, max_resolution=160, name="smoke",
                   on_progress=lambda f, s: print(f"PROGRESS {f:.2f} {s}", flush=True))
    print(f"OK: {ply} ({ply.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
