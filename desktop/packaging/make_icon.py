"""Draw Splatrail's icon (soft overlapping splats) as icon.png and icon.ico. No artwork files needed."""
import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter


def draw(size: int = 256) -> Image.Image:
    s = size * 4
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    base = ImageDraw.Draw(img)
    base.rounded_rectangle([0, 0, s - 1, s - 1], radius=s // 5, fill=(28, 31, 38, 255))
    blobs = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(blobs)
    colours = [(255, 122, 89), (255, 196, 87), (94, 200, 160), (88, 160, 255), (190, 120, 255)]
    for i, c in enumerate(colours):
        a = i / len(colours) * 2 * math.pi - math.pi / 2
        cx, cy = s / 2 + math.cos(a) * s * 0.17, s / 2 + math.sin(a) * s * 0.17
        rx, ry = s * 0.2, s * 0.13
        d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=c + (190,))
    blobs = blobs.filter(ImageFilter.GaussianBlur(s * 0.025))
    img.alpha_composite(blobs)
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "splatrail"
    im = draw(256)
    im.save(out / "icon.png")
    im.save(out / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("icon written to", out)
