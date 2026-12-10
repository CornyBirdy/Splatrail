"""Tests for the alignment methods (GLOMAP / COLMAP / RealityScan). colmap, glomap and RealityScan are faked."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from splatrail.core import pipeline as pl  # noqa: E402
from test_osv360 import fake_tool  # noqa: E402

HELP_4 = "COLMAP 4.2.1 (Commit 1234 on 2026-09-29 with CUDA)\nUsage:\n  colmap [command] [options]\n" \
         "Available commands:\n  help\n  global_mapper\n  mapper\n"
HELP_3 = "COLMAP 3.11.1 (Commit 0000 on 2024-12-01 without CUDA)\nUsage:\n  mapper\n"

# A fake colmap: prints `help` text from HELP, writes a model for the mapper commands listed in OK_MAPPERS,
# and exits 1 for commands in FAIL (matched against the whole argv string).
COLMAP_BODY = """
def arg(k): return pathlib.Path(a[a.index(k) + 1])
import os
line = ' '.join(a)
if a[0] == 'help':
    print(os.environ.get('FAKE_HELP', ''))
    sys.exit(0)
for bad in os.environ.get('FAKE_FAIL', '').split('|'):
    if bad and bad in line:
        sys.exit(1)
if a[0] == 'feature_extractor':
    arg('--database_path').write_bytes(b'db')
elif a[0] in ('mapper', 'global_mapper'):
    m = arg('--output_path') / '0'; m.mkdir(parents=True); (m / 'images.bin').write_bytes(b'1')
elif a[0] == 'image_undistorter':
    (arg('--output_path') / 'sparse').mkdir(parents=True, exist_ok=True)
"""


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.logs = []
        self.r = pl.Runner(self.logs.append)
        self.imgs = self.d / "images"
        self.imgs.mkdir()
        self.colmap = fake_tool(self.d, "colmap", COLMAP_BODY)
        pl._colmap_info_cache.clear()
        self._real_pids = pl.running_pids

    def tearDown(self):
        self.tmp.cleanup()
        import os
        os.environ.pop("FAKE_HELP", None)
        os.environ.pop("FAKE_FAIL", None)

    def env(self, help_text="", fail=""):
        import os
        os.environ["FAKE_HELP"] = help_text
        os.environ["FAKE_FAIL"] = fail

    def calls(self, name="colmap"):
        p = self.d / f"{name}.log"
        return [c for c in p.read_text().splitlines() if c != "help"] if p.exists() else []

    def align(self, **kw):
        args = dict(fisheye=False, matcher="sequential", single_camera=True, on_step=lambda *a: None,
                    method="glomap")
        args.update(kw)
        return pl.align_colmap(self.r, self.colmap, self.imgs, self.d / "work", **args)

    def test_parse_help(self):
        i4 = pl.parse_colmap_help(HELP_4)
        self.assertEqual(i4.version, (4, 2))
        self.assertTrue(i4.has_global_mapper)
        self.assertTrue(i4.gpu)
        i3 = pl.parse_colmap_help(HELP_3)
        self.assertEqual(i3.version, (3, 11))
        self.assertFalse(i3.has_global_mapper)
        self.assertFalse(i3.gpu)
        self.assertIsNone(pl.parse_colmap_help("").version)

    def test_glomap_uses_colmap4_global_mapper(self):
        self.env(HELP_4)
        self.align()
        c = self.calls()
        self.assertTrue(c[0].startswith("feature_extractor"))
        self.assertIn("sequential_matcher", c[1])
        self.assertIn("--SequentialMatching.loop_detection 1", c[1])
        db_g = self.d / "work" / "database_global.db"
        self.assertEqual(c[2], f"view_graph_calibrator --database_path {db_g}")
        self.assertTrue(c[3].startswith(f"global_mapper --database_path {db_g} --image_path {self.imgs}"))
        self.assertFalse(any(x.startswith("mapper ") for x in c))
        self.assertTrue(c[4].startswith("image_undistorter"))
        self.assertNotIn("use_gpu", " ".join(c))  # GPU SIFT is the default; flag names differ by version

    def test_glomap_pinhole_fixed_intrinsics_skips_calibrator(self):
        self.env(HELP_4)
        self.align(pinhole_params=(800, 800, 800, 800))
        c = self.calls()
        self.assertFalse(any(x.startswith("view_graph_calibrator") for x in c))
        g = next(x for x in c if x.startswith("global_mapper"))
        for k in ("ba_refine_focal_length", "ba_refine_principal_point", "ba_refine_extra_params"):
            self.assertIn(f"--GlobalMapper.{k} 0", g)

    def test_global_mapper_failure_falls_back_to_classic(self):
        self.env(HELP_4, fail="global_mapper")
        und = self.align()
        c = self.calls()
        m = next(x for x in c if x.startswith("mapper "))
        self.assertIn(f"--database_path {self.d / 'work' / 'database.db'}", m)  # original DB, not the calibrated copy
        self.assertTrue(any("Falling back" in x for x in self.logs))
        self.assertTrue(und.name == "undistorted")

    def test_loop_detection_failure_retries_without(self):
        self.env(HELP_4, fail="loop_detection")
        self.align()
        c = self.calls()
        seq = [x for x in c if x.startswith("sequential_matcher")]
        self.assertEqual(len(seq), 2)
        self.assertNotIn("loop_detection", seq[1])

    def test_colmap3_without_glomap_runs_classic(self):
        self.env(HELP_3)
        self.align()
        c = self.calls()
        self.assertFalse(any("global_mapper" in x for x in c))
        self.assertFalse(any("loop_detection" in x for x in c))
        self.assertTrue(any(x.startswith("mapper ") for x in c))
        self.assertTrue(any("GLOMAP not available" in x for x in self.logs))
        self.assertTrue(any("WITHOUT GPU" in x or "no GPU support" in x for x in self.logs))

    def test_colmap3_with_standalone_glomap(self):
        self.env(HELP_3)
        glomap = fake_tool(self.d, "glomap", """
def arg(k): return pathlib.Path(a[a.index(k) + 1])
m = arg('--output_path') / '0'; m.mkdir(parents=True); (m / 'images.bin').write_bytes(b'1')
""")
        self.align(glomap=glomap, pinhole_params=(800, 800, 800, 800))
        g = self.calls("glomap")
        self.assertEqual(len(g), 1)
        self.assertTrue(g[0].startswith(f"mapper --database_path {self.d / 'work' / 'database.db'} "
                                        f"--image_path {self.imgs} --output_path {self.d / 'work' / 'sparse'}"))
        self.assertIn("--BundleAdjustment.optimize_intrinsics 0", g[0])
        self.assertFalse(any(x.startswith("mapper ") for x in self.calls()))

    def test_classic_method_ignores_glomap(self):
        self.env(HELP_4)
        self.align(method="colmap", matcher="exhaustive")
        c = self.calls()
        self.assertIn("exhaustive_matcher", c[1])
        self.assertFalse(any("global_mapper" in x or "view_graph" in x for x in c))

    def test_cap_frames(self):
        d = self.d / "f"
        d.mkdir()
        for i in range(1, 101):
            (d / f"frame_{i:05d}.jpg").write_bytes(b"x")
        self.assertEqual(pl.cap_frames(d, 30), 30)
        self.assertEqual(len(list(d.iterdir())), 30)
        self.assertTrue((d / "frame_00001.jpg").exists())
        self.assertEqual(pl.cap_frames(d, 0), 30)  # 0 = no cap

    def test_cap_frames_keeps_360_views_together(self):
        d = self.d / "v"
        d.mkdir()
        for f in range(1, 21):
            for v in range(4):
                (d / f"clip_f{f:05d}_v{v}.jpg").write_bytes(b"x")
        self.assertEqual(pl.cap_frames(d, 5), 5)
        names = sorted(p.name for p in d.iterdir())
        self.assertEqual(len(names), 20)
        frames = {n.rsplit("_v", 1)[0] for n in names}
        self.assertEqual(len(frames), 5)

    def test_realityscan_like_splatready(self):
        rs = fake_tool(self.d, "RealityScan", """
def arg(k): return pathlib.Path(a[a.index(k) + 1])
reg = arg('-exportRegistration'); imgs = arg('-exportUndistortedImages')
(imgs / 'a.jpg').write_bytes(b'x')
nested = reg.parent / 'sparse' / '0'; nested.mkdir(parents=True)
for n in ('cameras.txt', 'images.txt', 'points3D.txt'):
    (nested / n).write_text('# ' + n + '\\n' + 'x' * 300)
reg.write_text('reg'); (reg.parent / 'stray.jpg').write_bytes(b'x')
""")
        und = pl.align_realityscan(self.r, rs, self.imgs, self.d / "work")
        cmd = self.calls("RealityScan")[0]
        self.assertEqual(cmd, f"-headless -newScene -addFolder {self.imgs} -set appIncSubdirs=false -align "
                              f"-selectMaximalComponent -exportRegistration {und / 'sparse' / '0' / 'registration.txt'} "
                              f"-exportUndistortedImages {und / 'images'} -save "
                              f"{self.d / 'work' / 'realityscan_project.rsproj'} -quit")
        s0 = und / "sparse" / "0"
        self.assertEqual(sorted(p.name for p in s0.iterdir()), ["cameras.txt", "images.txt", "points3D.txt"])
        self.assertIn("x" * 300, (s0 / "points3D.txt").read_text())
        self.assertTrue((und / "images" / "a.jpg").exists())

    def test_realityscan_refuses_when_already_open(self):
        rs = fake_tool(self.d, "RealityScan", "")
        pl.running_pids = lambda name: {4242}
        try:
            with self.assertRaises(RuntimeError) as e:
                pl.align_realityscan(self.r, rs, self.imgs, self.d / "work")
        finally:
            pl.running_pids = self._real_pids
        self.assertIn("system tray", str(e.exception))
        self.assertEqual(self.calls("RealityScan"), [])

    def test_realityscan_waits_for_background_process(self):
        # The launched exe returns at once (it handed off); the export only appears once the background
        # process ends. align_realityscan must wait for it instead of reading an empty folder.
        rs = fake_tool(self.d, "RealityScan", "")
        state = {"polls": 0}
        def pids(name):
            if not self.calls("RealityScan"):
                return set()        # nothing open before we launch
            state["polls"] += 1
            if state["polls"] < 3:
                return {777}
            und = self.d / "work" / "undistorted"
            (und / "images" / "a.jpg").write_bytes(b"x")
            for n in ("cameras.txt", "images.txt"):
                (und / "sparse" / "0" / n).write_text("# " + n)
            return set()
        pl.running_pids = pids
        old = pl.RS_POLL
        pl.RS_POLL = 0.01
        try:
            und = pl.align_realityscan(self.r, rs, self.imgs, self.d / "work")
        finally:
            pl.running_pids, pl.RS_POLL = self._real_pids, old
        self.assertTrue((und / "sparse" / "0" / "cameras.txt").exists())
        self.assertTrue(any("still working in the background" in l for l in self.logs), self.logs)

    def test_realityscan_no_export_is_a_clear_error(self):
        # Exits without exporting anything, and even removes sparse/0: no FileNotFoundError traceback.
        rs = fake_tool(self.d, "RealityScan", """
reg = pathlib.Path(a[a.index('-exportRegistration') + 1])
shutil.rmtree(reg.parent.parent)
""")
        with self.assertRaises(RuntimeError) as e:
            pl.align_realityscan(self.r, rs, self.imgs, self.d / "work")
        self.assertIn("without exporting an alignment", str(e.exception))

    def test_realityscan_missing_exe(self):
        with self.assertRaises(FileNotFoundError) as e:
            pl.align_realityscan(self.r, "", self.imgs, self.d / "work")
        self.assertIn("Epic Games Launcher", str(e.exception))


if __name__ == "__main__":
    unittest.main()
