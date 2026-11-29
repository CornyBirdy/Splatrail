import sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "splatrail_prep"))
from core import colmap_model as cm, quality as q  # noqa: E402
from PIL import Image, ImageFilter  # noqa: E402
import random  # noqa: E402


def make_dataset(root: Path, n=40, blurry=(3,)):
    (root / "images").mkdir(parents=True)
    (root / "sparse" / "0").mkdir(parents=True)
    random.seed(1)
    base = Image.effect_noise((320, 240), 60).convert("RGB")
    cams, imgs = ["# c", "1 PINHOLE 320 240 300 300 160 120"], ["# i"]
    for i in range(n):
        im = base.filter(ImageFilter.GaussianBlur(6)) if i in blurry else base
        im.save(root / "images" / f"{i:04d}.jpg", quality=95)
        imgs.append(f"{i+1} 1 0 0 0 {i*0.1} 0 0 1 {i:04d}.jpg")
        imgs.append("")
    (root / "sparse/0/cameras.txt").write_text("\n".join(cams) + "\n")
    (root / "sparse/0/images.txt").write_text("\n".join(imgs) + "\n")
    (root / "sparse/0/points3D.txt").write_text("# p\n1 0 0 0 1 1 1 0.1 1 1\n")


class T(unittest.TestCase):
    def test_inspect_ok(self):
        with tempfile.TemporaryDirectory() as d:
            make_dataset(Path(d))
            info = cm.inspect_dataset(d)
            self.assertTrue(info.ok, [i.text for i in info.issues])
            self.assertEqual(len(info.registered), 40)
            self.assertAlmostEqual(info.centers[5][0], -0.5)

    def test_missing_model(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "images").mkdir()
            self.assertFalse(cm.inspect_dataset(d).ok)

    def test_blur_flagged_and_pruned(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            make_dataset(root)
            info = cm.inspect_dataset(root)
            scores = q.score_images(info.images_dir, info.registered)
            flagged = [s.name for s in scores if s.flagged]
            self.assertEqual(flagged, ["0003.jpg"])
            self.assertEqual(cm.prune_images(root, flagged), 1)
            after = cm.inspect_dataset(root)
            self.assertEqual(len(after.registered), 39)
            self.assertTrue((root / "images_rejected" / "0003.jpg").exists())
            self.assertTrue((root / "sparse/0/images.txt.bak").exists())


if __name__ == "__main__":
    unittest.main()
