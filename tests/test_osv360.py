"""Tests for the 360 / .osv path. Needs ffmpeg on PATH; osvtool and colmap are faked."""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import osv360 as osv, pipeline as pl  # noqa: E402
from PIL import Image  # noqa: E402

FFMPEG = shutil.which("ffmpeg")


def make_equirect(path: Path, seconds=3):
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"testsrc2=size=1024x512:rate=30:duration={seconds}", "-pix_fmt", "yuv420p", str(path)],
                   check=True)


def fake_tool(d: Path, name: str, body: str) -> str:
    """An executable Python script standing in for osvtool / colmap. Logs argv to <name>.log."""
    p = d / name
    p.write_text(f"#!{sys.executable}\nimport sys, pathlib, shutil\n"
                 f"log = pathlib.Path({str(d / (name + '.log'))!r})\n"
                 "log.write_text(log.read_text() + ' '.join(sys.argv[1:]) + '\\n' if log.exists() "
                 "else ' '.join(sys.argv[1:]) + '\\n')\n"
                 "a = sys.argv[1:]\n" + textwrap.dedent(body))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


@unittest.skipUnless(FFMPEG, "ffmpeg not on PATH")
class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.logs = []
        self.r = pl.Runner(self.logs.append)

    def tearDown(self):
        self.tmp.cleanup()

    def test_inputs(self):
        for n in ("a.OSV", "b.mp4", "a.LRF", "notes.txt"):
            (self.d / n).write_bytes(b"x")
        self.assertEqual([p.name for p in osv.inputs_360(self.d)], ["a.OSV", "b.mp4"])
        self.assertTrue(osv.is_osv(self.d / "a.OSV"))
        with self.assertRaises(RuntimeError):
            osv.inputs_360(self.d / "notes.txt")

    def test_missing_osvtool_message(self):
        with self.assertRaises(RuntimeError) as e:
            osv.check_osvtool("")
        self.assertIn("github.com/Kemerd/OpenOSV", str(e.exception))
        with self.assertRaises(RuntimeError):
            osv.check_osvtool(str(self.d / "nope.exe"))

    def test_stitch_calls_osvtool_and_reuses(self):
        src = self.d / "src.mp4"
        make_equirect(src, 1)
        tool = fake_tool(self.d, "osvtool", f"""
            out = a[a.index('--out') + 1]
            shutil.copyfile({str(src)!r}, out)
        """)
        clip = self.d / "CAM_0001.OSV"
        clip.write_bytes(b"osv")
        out = self.d / "stitched" / "CAM_0001_360.mp4"
        got = osv.stitch_osv(self.r, tool, "/usr/bin/ffmpeg", clip, out, stab="horizon")
        self.assertEqual(got, out)
        self.assertTrue(out.exists())
        self.assertFalse(out.with_name("CAM_0001_360.partial.mp4").exists())
        argv = (self.d / "osvtool.log").read_text().split()
        self.assertEqual(argv[:2], ["render", str(clip)])
        for flag, val in (("--mode", "equirect"), ("--color", "709"), ("--stab", "horizon"),
                          ("--ffmpeg", "/usr/bin/ffmpeg")):
            self.assertEqual(argv[argv.index(flag) + 1], val)
        self.assertIn("--all", argv)
        # Second run reuses the stitched file, no new osvtool call.
        osv.stitch_osv(self.r, tool, "", clip, out)
        self.assertEqual(len((self.d / "osvtool.log").read_text().splitlines()), 1)

    def test_stitch_failure_raises(self):
        tool = fake_tool(self.d, "osvtool", "sys.exit(3)\n")
        clip = self.d / "x.osv"
        clip.write_bytes(b"osv")
        with self.assertRaises(RuntimeError):
            osv.stitch_osv(self.r, tool, "", clip, self.d / "x_360.mp4")

    def test_split_and_masks(self):
        vid = self.d / "eq.mp4"
        make_equirect(vid, 3)
        spec = osv.ViewSpec(views=6, fov=90, size=256, drop="")
        imgs, masks = self.d / "images", self.d / "masks"
        n = osv.split_equirect(self.r, FFMPEG, vid, imgs, "clipA_", 1.0, spec)
        frames = n // 6
        self.assertGreaterEqual(frames, 3)
        self.assertEqual(n % 6, 0)
        self.assertTrue((imgs / "clipA_f00001_v0.jpg").exists())
        self.assertTrue((imgs / "clipA_f00001_v5.jpg").exists())
        self.assertEqual(Image.open(imgs / "clipA_f00001_v3.jpg").size, (256, 256))

        m = osv.write_masks(self.r, FFMPEG, imgs, masks, spec, operator_yaw=180, operator_width=70, nadir_deg=40)
        self.assertEqual(m, n)
        self.assertFalse(list(masks.glob("_view_*")))
        front = Image.open(masks / "clipA_f00001_v0.jpg.png").convert("L")
        back = Image.open(masks / "clipA_f00001_v3.jpg.png").convert("L")
        self.assertEqual(front.size, (256, 256))
        self.assertEqual(front.getpixel((128, 128)), 255)   # facing away from operator: kept
        self.assertEqual(front.getpixel((128, 254)), 0)     # bottom edge is below -40 deg: pole band
        self.assertEqual(back.getpixel((128, 128)), 0)      # facing the operator: masked

    def test_drop_views(self):
        spec = osv.ViewSpec(views=6, drop="3, 5")
        self.assertEqual(spec.kept(), [0, 1, 2, 4])
        self.assertAlmostEqual(osv.ViewSpec(size=1600, fov=90).focal(), 800.0, places=3)
        with self.assertRaises(RuntimeError):
            osv.ViewSpec(views=3, drop="0,1,2").kept()

    def test_view_rings(self):
        spec = osv.ViewSpec(views=6, up_views=3, up_pitch=50, down_views=3, down_pitch=50)
        self.assertEqual(spec.total, 12)
        self.assertEqual(spec.kept(), list(range(12)))
        self.assertEqual([spec.yaw(i) for i in (0, 1, 3)], [0.0, 60.0, -180.0])
        self.assertEqual([(spec.yaw(i), spec.pitch_of(i)) for i in range(6, 12)],
                         [(0.0, 50.0), (120.0, 50.0), (-120.0, 50.0), (0.0, -50.0), (120.0, -50.0), (-120.0, -50.0)])
        self.assertEqual(spec.describe(), "6 around, 3 up, 3 down")
        self.assertEqual(osv.ViewSpec(views=6, up_views=3, down_views=3, drop="9").kept(),
                         [0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 11])
        self.assertEqual(osv.ViewSpec(views=6).total, 6)   # no rings: same as before

    def test_split_and_masks_with_up_down_rings(self):
        vid = self.d / "eq.mp4"
        make_equirect(vid, 2)
        spec = osv.ViewSpec(views=6, fov=90, size=128, up_views=3, down_views=3)
        imgs, masks = self.d / "images", self.d / "masks"
        n = osv.split_equirect(self.r, FFMPEG, vid, imgs, "", 1.0, spec)
        self.assertEqual(n % 12, 0)
        self.assertTrue((imgs / "f00001_v11.jpg").exists())
        osv.write_masks(self.r, FFMPEG, imgs, masks, spec, operator_yaw=180, operator_width=70, nadir_deg=65)
        down = Image.open(masks / "f00001_v9.jpg.png").convert("L")   # yaw 0, 50 deg down
        self.assertEqual(down.getpixel((64, 64)), 255)    # centre is at -50 deg: floor kept
        self.assertEqual(down.getpixel((64, 126)), 0)     # bottom edge reaches past -65 deg: pole cap
        up = Image.open(masks / "f00001_v6.jpg.png").convert("L")
        self.assertEqual(up.getpixel((64, 64)), 255)

    def test_align_pinhole_args_and_masks(self):
        colmap = fake_tool(self.d, "colmap", """
            def arg(k): return pathlib.Path(a[a.index(k) + 1])
            if a[0] == 'mapper':
                m = arg('--output_path') / '0'; m.mkdir(parents=True); (m / 'images.bin').write_bytes(b'1')
            elif a[0] == 'image_undistorter':
                (arg('--output_path') / 'sparse').mkdir(parents=True, exist_ok=True)
        """)
        imgs, masks = self.d / "images", self.d / "masks"
        imgs.mkdir(); masks.mkdir()
        (masks / "f00001_v0.jpg.png").write_bytes(b"png")
        und = pl.align_colmap(self.r, colmap, imgs, self.d / "work", fisheye=False, matcher="sequential",
                              single_camera=True, on_step=lambda *a: None,
                              pinhole_params=(800, 800, 800, 800), masks=masks, seq_overlap=30)
        log = (self.d / "colmap.log").read_text()
        self.assertIn("--ImageReader.camera_model PINHOLE", log)
        self.assertIn("--ImageReader.camera_params 800.0000,800.0000,800.0000,800.0000", log)
        self.assertIn(f"--ImageReader.mask_path {masks}", log)
        self.assertIn("--SequentialMatching.overlap 30", log)
        self.assertIn("--Mapper.ba_refine_focal_length 0", log)
        self.assertTrue((und / "masks" / "f00001_v0.jpg.png").exists())


if __name__ == "__main__":
    unittest.main()
