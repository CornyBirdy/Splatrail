"""Tests for the desktop app's own code: Brush runner, GPU choice, input guessing, phone captures, the viewer
server, and whole runs through the worker with fake ffmpeg / colmap / brush. No Windows or GPU needed."""
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SPLATRAIL_DATA", tempfile.mkdtemp(prefix="splatrail-data-"))
from splatrail.core import brush as br, gpu as gp, inputs, jobproc as jp, jobs, phone as ph  # noqa: E402
from splatrail.core import pipeline as pl, tools as tl, worker  # noqa: E402
from splatrail.viewer_server import ViewerServer  # noqa: E402
from test_osv360 import fake_tool  # noqa: E402

HELP_V030 = """Brush - universal splats

Usage: brush_app [OPTIONS] [PATH_OR_URL]

Training options:
      --total-steps <TOTAL_STEPS>  [default: 30000]
Process options:
      --export-every <EXPORT_EVERY>  [default: 5000]
      --export-path <EXPORT_PATH>  [default: .]
"""
HELP_MAIN = HELP_V030.replace("--total-steps <TOTAL_STEPS>", "--total-train-iters <TOTAL_TRAIN_ITERS>")

# Fake ffmpeg: writes N small jpgs to the output pattern.
FFMPEG_BODY = """
from PIL import Image
import os
out = a[-1]
n = int(os.environ.get('FAKE_FRAMES', '30'))
for i in range(1, n + 1):
    Image.new('RGB', (64, 48), (i * 7 % 255, 90, 160)).save(out.replace('%05d', f'{i:05d}'))
"""

# Fake colmap writing a real text model, registering FAKE_REG of the images.
COLMAP_BODY = """
import os
def arg(k): return pathlib.Path(a[a.index(k) + 1])
if a[0] == 'help':
    print('COLMAP 4.2.1 (Commit 1 on 2026-09-29 with CUDA)\\n  global_mapper\\n  mapper')
    sys.exit(0)
if a[0] == 'feature_extractor':
    arg('--database_path').write_bytes(b'db')
elif a[0] in ('mapper', 'global_mapper'):
    m = arg('--output_path') / '0'; m.mkdir(parents=True); (m / 'images.bin').write_bytes(b'1')
elif a[0] == 'image_undistorter':
    out = arg('--output_path'); (out / 'sparse').mkdir(parents=True, exist_ok=True)
    shutil.copytree(arg('--image_path'), out / 'images')
elif a[0] == 'model_converter':
    out = arg('--output_path'); out.mkdir(parents=True, exist_ok=True)
    imgs = sorted(p.name for p in (out.parent.parent / 'images').glob('*.jpg'))
    reg = imgs[:int(os.environ.get('FAKE_REG', len(imgs)))]
    (out / 'cameras.txt').write_text('1 PINHOLE 64 48 50 50 32 24\\n')
    lines = []
    for i, n in enumerate(reg):
        lines += [f'{i + 1} 1 0 0 0 {i * 0.1} 0 0 1 {n}', '']
    (out / 'images.txt').write_text('\\n'.join(lines) + '\\n')
    (out / 'points3D.txt').write_text(''.join(f'{i} 0 0 {i} 1 2 3 0.5\\n' for i in range(50)))
"""

# Fake brush: --help text, then "training" that logs refine lines and writes step_<iter>.ply files.
BRUSH_BODY = """
import os
if '--help' in a:
    print(os.environ.get('FAKE_BRUSH_HELP', ''))
    sys.exit(0)
steps_flag = '--total-steps' if '--total-steps' in a else '--total-train-iters'
steps = int(a[a.index(steps_flag) + 1]); every = int(a[a.index('--export-every') + 1])
out = pathlib.Path(a[a.index('--export-path') + 1]); name = a[a.index('--export-name') + 1]
assert pathlib.Path(a[0]).is_dir(), 'dataset folder first'
if os.environ.get('FAKE_BRUSH_FAIL'):
    print("thread 'main' panicked: No possible adapter available for backend. requested_backends: Backends(VULKAN)"); sys.exit(3)
digits = len(str(steps))
for it in range(every, steps + 1, every):
    print(f'Refine iter {it}, {it * 10} splats.', flush=True)
    (out / name.replace('{iter}', f'{it:0{digits}d}')).write_bytes(b'ply\\n' + b'x' * it)
print('env', os.environ.get('RUST_LOG'), os.environ.get('CUBECL_WGPU_DEFAULT_DEVICE', '-'))
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.logs = []
        self.r = pl.Runner(self.logs.append)
        pl._colmap_info_cache.clear()
        self._env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()


class BrushTests(Base):
    def test_flags_from_help(self):
        self.assertEqual(br.parse_help(HELP_V030).steps, "--total-steps")
        self.assertEqual(br.parse_help(HELP_MAIN).steps, "--total-train-iters")
        self.assertTrue(br.parse_help(HELP_MAIN).known)
        self.assertFalse(br.parse_help("").known)
        self.assertEqual(br.parse_help("garbage").steps, "--total-steps")

    def test_command(self):
        cmd = br.build_command("brush_app.exe", Path("D:/ds"), Path("D:/out/splat_steps"), steps=30000,
                               max_resolution=1920, flags=br.BrushFlags(steps="--total-train-iters"))
        self.assertEqual(cmd[:4], ["brush_app.exe", str(Path("D:/ds")), "--total-train-iters", "30000"])
        self.assertIn("--export-every", cmd)
        self.assertEqual(cmd[cmd.index("--export-name") + 1], "step_{iter}.ply")
        self.assertEqual(br.export_every(30000), 2000)
        self.assertEqual(br.export_every(7000), 500)
        self.assertEqual(br.export_every(50000), 3500)
        self.assertEqual(br.export_every(300), 150)

    def test_progress_parsing(self):
        self.assertEqual(br.parse_iter("[2026 INFO brush_cli] Refine iter 2400, 812345 splats."), 2400)
        self.assertEqual(br.parse_splats("Refine iter 2400, 812345 splats."), 812345)
        self.assertEqual(br.parse_iter("Eval iter 3000: PSNR 24.1, ssim 0.8"), 3000)
        self.assertIsNone(br.parse_iter("Loading dataset"))

    def test_gpu_env(self):
        env = br.gpu_env(1, {"PATH": "x"})
        self.assertEqual(env["CUBECL_WGPU_DEFAULT_DEVICE"], "DiscreteGpu(1)")
        self.assertEqual(env["RUST_LOG"], "info")
        self.assertNotIn("CUBECL_WGPU_DEFAULT_DEVICE", br.gpu_env(-1, {"CUBECL_WGPU_DEFAULT_DEVICE": "x"}))

    def test_stable_file(self):
        out = self.d / "steps"
        out.mkdir()
        (out / "step_01000.ply").write_bytes(b"a" * 10)
        (out / "step_02000.ply").write_bytes(b"a" * 5)
        (out / "notes.txt").write_text("x")
        self.assertEqual([s for s, _ in br.exports(out)], [1000, 2000])
        st = br.StableFile()
        self.assertIsNone(st.latest_ready(out))           # first look: sizes unknown
        (out / "step_02000.ply").write_bytes(b"a" * 50)   # still growing
        self.assertEqual(st.latest_ready(out)[0], 1000)   # falls back to the finished one
        self.assertEqual(st.latest_ready(out)[0], 2000)   # same size twice: ready
        self.assertEqual(br.StableFile().latest_ready(out, final=True)[0], 2000)

    def test_train_with_fake_brush(self):
        brush = fake_tool(self.d, "brush_app", BRUSH_BODY)
        os.environ["FAKE_BRUSH_HELP"] = HELP_V030
        ds = self.d / "ds"
        ds.mkdir()
        progress = []
        ply = br.train(self.r, brush, ds, self.d / "out", steps=4000, max_resolution=1280, gpu=0, name="garden",
                       on_progress=lambda f, s: progress.append((f, s)))
        self.assertEqual(ply, self.d / "out" / "garden.ply")
        self.assertEqual(ply.stat().st_size, 4 + 4000)
        self.assertEqual(progress[-1][0], 1.0)
        self.assertIn("step 4,000 of 4,000", progress[-1][1])
        log = "\n".join(self.logs)
        self.assertIn("--total-steps 4000", log)
        self.assertIn("env info DiscreteGpu(0)", log)
        self.assertIn("Training 4000 steps", log)

    def test_train_failure_message(self):
        brush = fake_tool(self.d, "brush_app", BRUSH_BODY)
        os.environ["FAKE_BRUSH_FAIL"] = "1"
        ds = self.d / "ds"
        ds.mkdir()
        with self.assertRaises(RuntimeError) as e:
            br.train(self.r, brush, ds, self.d / "out", steps=1000, max_resolution=1280)
        self.assertIn("exited with code 3", str(e.exception))
        self.assertIn("no usable GPU", str(e.exception))
        with self.assertRaises(RuntimeError):
            br.train(self.r, "", ds, self.d / "out", steps=1000, max_resolution=1280)


class GpuTests(unittest.TestCase):
    SMI = "0, NVIDIA GeForce RTX 5070 Ti, 16303\n1, NVIDIA GeForce GTX 1660 SUPER, 6144\n"

    def test_parse_and_pick(self):
        g = gp.parse_nvidia_smi(self.SMI)
        self.assertEqual([x.index for x in g], [0, 1])
        self.assertEqual(gp.best(g).name, "NVIDIA GeForce RTX 5070 Ti")
        self.assertIsNone(gp.best([]))

    def test_env(self):
        g = gp.parse_nvidia_smi("0, GTX 1660 SUPER, 6144\n1, RTX 5070 Ti, 16303\n")
        auto = gp.tool_env(-1, g, {})
        self.assertEqual((auto["CUDA_VISIBLE_DEVICES"], auto["CUDA_DEVICE_ORDER"]), ("1", "PCI_BUS_ID"))
        self.assertNotIn("CUBECL_WGPU_DEFAULT_DEVICE", auto)
        self.assertEqual(gp.tool_env(-1, g[:1], {}), {})
        forced = gp.tool_env(0, g, {})
        self.assertEqual((forced["CUDA_VISIBLE_DEVICES"], forced["CUBECL_WGPU_DEFAULT_DEVICE"]), ("0", "DiscreteGpu(0)"))


class InputTests(Base):
    def test_guess(self):
        (self.d / "clip.mp4").write_bytes(b"x")
        (self.d / "CAM_0001.OSV").write_bytes(b"x")
        (self.d / "walk_360.mp4").write_bytes(b"x")
        (self.d / "scan.zip").write_bytes(b"x")
        self.assertEqual(inputs.guess_kind(self.d / "clip.mp4"), tl.VIDEO)
        self.assertEqual(inputs.guess_kind(self.d / "CAM_0001.OSV"), tl.OSV360)
        self.assertEqual(inputs.guess_kind(self.d / "walk_360.mp4"), tl.OSV360)
        self.assertEqual(inputs.guess_kind(self.d / "scan.zip"), tl.PHONE)
        self.assertEqual(inputs.guess_kind(self.d / "nope.txt"), None)
        self.assertEqual(inputs.guess_kind(self.d), tl.OSV360)  # folder holding an .osv
        photos = self.d / "photos"
        photos.mkdir()
        (photos / "a.jpg").write_bytes(b"x")
        self.assertEqual(inputs.guess_kind(photos), tl.PHOTOS)
        self.assertEqual(inputs.guess_kind(photos / "a.jpg"), tl.PHOTOS)
        self.assertEqual(inputs.normalise_source(photos / "a.jpg", tl.PHOTOS), str(photos))
        ds = self.d / "ds"
        (ds / "images").mkdir(parents=True)
        (ds / "sparse" / "0").mkdir(parents=True)
        (ds / "sparse" / "0" / "cameras.txt").write_text("")
        self.assertEqual(inputs.guess_kind(ds), tl.DATASET)
        (ds / "splatrail.json").write_text("{}")
        self.assertEqual(inputs.guess_kind(ds), tl.PHONE)

    def test_default_output(self):
        self.assertEqual(inputs.default_output(Path("/clips/garden.mp4")), str(Path("/clips/garden_splatrail")))
        self.assertEqual(inputs.default_output(Path("/scans/house/images")), str(Path("/scans/house_splatrail")))

    def test_needed_tools(self):
        self.assertEqual(tl.needed_tools(tl.VIDEO, tl.GLOMAP, has_osv=False), ["brush", "ffmpeg", "colmap"])
        self.assertEqual(tl.needed_tools(tl.DATASET, tl.GLOMAP, has_osv=False), ["brush"])
        self.assertEqual(tl.needed_tools(tl.PHONE, tl.GLOMAP, has_osv=False, phone_mode=ph.AS_IS), ["brush"])
        self.assertEqual(tl.needed_tools(tl.PHONE, tl.GLOMAP, has_osv=False, phone_mode=ph.REFINE),
                         ["brush", "colmap"])
        self.assertEqual(tl.needed_tools(tl.OSV360, tl.REALITYSCAN, has_osv=True),
                         ["brush", "ffmpeg", "osvtool", "realityscan"])
        self.assertEqual(tl.needed_tools(tl.OSV360, tl.GLOMAP, has_osv=True, align=False), ["ffmpeg", "osvtool"])
        self.assertEqual(tl.needed_tools(tl.VIDEO, tl.GLOMAP, has_osv=False, train=False), ["ffmpeg", "colmap"])


def make_phone_capture(root: Path, n: int = 12, cams: int = 1) -> Path:
    from PIL import Image
    (root / "images").mkdir(parents=True)
    sp = root / "sparse" / "0"
    sp.mkdir(parents=True)
    cam_lines = [f"{c + 1} PINHOLE 640 480 500 500 320 240" for c in range(cams)]
    (sp / "cameras.txt").write_text("# cams\n" + "\n".join(cam_lines) + "\n")
    lines = []
    for i in range(n):
        name = f"{i + 1:06d}.jpg"
        Image.new("RGB", (64, 48), (i * 9, 100, 50)).save(root / "images" / name)
        (root / "images" / f"{i + 1:06d}.xmp").write_text("<xmp/>")
        lines += [f"{i + 1} 1 0 0 0 {i * 0.1} 0 0 {i % cams + 1} {name}", ""]
    (sp / "images.txt").write_text("# images\n" + "\n".join(lines) + "\n")
    (sp / "points3D.txt").write_text("")
    (root / "splatrail.json").write_text(json.dumps({"name": "desk", "frames": n, "seed_points": 0}))
    return root


class PhoneTests(Base):
    def make_db(self, names_to_cam: dict[str, int]) -> Path:
        db = self.d / "database.db"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE images (image_id INTEGER PRIMARY KEY, name TEXT, camera_id INTEGER)")
        for i, (n, c) in enumerate(names_to_cam.items()):
            con.execute("INSERT INTO images VALUES (?, ?, ?)", (100 + i, n, c))
        con.commit()
        con.close()
        return db

    def test_prior_model_uses_database_ids(self):
        root = make_phone_capture(self.d / "cap", n=4, cams=2)
        cams, imgs = ph.read_model(root / "sparse" / "0")
        names = [" ".join(p[9:]) for p in imgs]
        db = self.make_db({names[0]: 7, names[1]: 8, names[3]: 9})  # third image never got into the DB
        ids = ph.db_images(db)
        kept = ph.write_prior_model(cams, imgs, ids, self.d / "prior")
        self.assertEqual(kept, 3)
        img_txt = (self.d / "prior" / "images.txt").read_text().splitlines()
        heads = [line.split() for line in img_txt if line and not line.startswith("#")]
        self.assertEqual([(h[0], h[8], h[9]) for h in heads],
                         [("100", "7", names[0]), ("101", "8", names[1]), ("102", "9", names[3])])
        cam_ids = [line.split()[0] for line in (self.d / "prior" / "cameras.txt").read_text().splitlines()
                   if line and not line.startswith("#")]
        self.assertEqual(cam_ids, ["7", "8", "9"])
        self.assertEqual((self.d / "prior" / "points3D.txt").read_text().strip(), "# 3D point list")

    def test_unpack_zip_and_detect(self):
        root = make_phone_capture(self.d / "src" / "desk")
        z = self.d / "desk.zip"
        with zipfile.ZipFile(z, "w") as zf:
            for f in root.rglob("*"):
                zf.write(f, f.relative_to(self.d / "src"))
        got = ph.unpack(z, self.d / "out", self.logs.append)
        self.assertEqual(got, self.d / "out" / "phone_capture" / "desk")
        self.assertTrue(ph.is_phone_capture(self.d / "out" / "phone_capture"))
        self.assertIn("Phone capture 'desk': 12 frames", "\n".join(self.logs))
        (self.d / "empty").mkdir()
        with self.assertRaises(RuntimeError):
            ph.unpack(self.d / "empty", self.d / "out2", self.logs.append)


class ViewerTests(Base):
    def test_server(self):
        root = self.d / "viewer"
        root.mkdir()
        (root / "index.html").write_text("<html>hi</html>")
        (self.d / "secret.txt").write_text("no")
        ply = self.d / "a.ply"
        ply.write_bytes(b"ply\nabc")
        srv = ViewerServer(root=root).start()
        try:
            get = lambda p: urllib.request.urlopen(srv.url + p.lstrip("/"), timeout=5)
            self.assertIn(b"hi", get("/").read())
            st = json.loads(get("/api/state").read())
            self.assertIsNone(st["url"])
            srv.state.show(ply, "step 1000")
            st = json.loads(get("/api/state").read())
            self.assertEqual((st["url"], st["label"]), ("/splat/1.ply", "step 1000"))
            self.assertEqual(get(st["url"]).read(), b"ply\nabc")
            srv.state.show(ply, "step 1000")  # same thing again: no new version
            self.assertEqual(json.loads(get("/api/state").read())["version"], 1)
            with self.assertRaises(urllib.error.HTTPError):
                get("/../secret.txt")
        finally:
            srv.stop()


class RunTests(Base):
    """Whole runs through the worker, with fake tools."""

    def setUp(self):
        super().setUp()
        self.ffmpeg = fake_tool(self.d, "ffmpeg", FFMPEG_BODY)
        self.colmap = fake_tool(self.d, "colmap", COLMAP_BODY)
        self.brush = fake_tool(self.d, "brush_app", BRUSH_BODY)
        os.environ["FAKE_BRUSH_HELP"] = HELP_MAIN
        self.video = self.d / "garden.mp4"
        self.video.write_bytes(b"not really a video")
        self.out = self.d / "garden_splatrail"

    def settings(self, **kw):
        s = dict(jobs.DEFAULTS, source_kind=tl.VIDEO, source=str(self.video), output=str(self.out),
                 ffmpeg=self.ffmpeg, colmap=self.colmap, brush=self.brush, auto_install=False, steps=2000,
                 max_frames=0)
        s.update(kw)
        return s

    def run_job(self, job="run", **kw) -> dict:
        job_dir = self.d / "job"
        job_dir.mkdir(exist_ok=True)
        (job_dir / "job.json").write_text(json.dumps({"job": job, "settings": self.settings(**kw),
                                                       "extra_logs": [str(self.out / "splatrail_run.log")]}))
        return worker.run(job_dir)

    def test_video_to_splat(self):
        r = self.run_job()
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(r["splat"], str(self.out / "garden.ply"))
        self.assertTrue(Path(r["splat"]).is_file())
        self.assertEqual((r["report"]["registered"], r["report"]["total"]), (30, 30))
        self.assertEqual(r["report"]["failed"], [])
        self.assertTrue((self.out / "splatrail_run.log").read_text().count("Refine iter") >= 1)
        progress = (self.d / "job" / "progress.txt").read_text()
        self.assertTrue(progress.startswith("1.0000|Done"), progress)
        brush_calls = (self.d / "brush_app.log").read_text().splitlines()
        self.assertIn("--total-train-iters 2000", brush_calls[-1])
        self.assertIn(str(self.out / "colmap" / "undistorted"), brush_calls[-1])

    def test_poor_alignment_stops_before_training(self):
        os.environ["FAKE_REG"] = "5"
        r = self.run_job()
        self.assertFalse(r["ok"])
        self.assertTrue(r["needs_attention"])
        self.assertEqual(r["report"]["registered"], 5)
        self.assertEqual(r["report"]["failed_count"], 25)
        self.assertIsNone(r["splat"])
        self.assertFalse((self.d / "brush_app.log").exists())
        self.assertTrue(r["dataset"])  # the window offers "Train anyway" on it

        # "Train anyway" trains the dataset that was aligned, without aligning again
        job_dir = self.d / "job2"
        job_dir.mkdir()
        (job_dir / "job.json").write_text(json.dumps({"job": "train", "settings": self.settings(train_anyway=True),
                                                       "dataset": r["dataset"]}))
        r2 = worker.run(job_dir)
        self.assertTrue(r2["ok"], r2["error"])
        self.assertTrue(Path(r2["splat"]).is_file())

    def test_retry_reuses_frames(self):
        self.assertTrue(self.run_job(train=False)["ok"])
        calls_before = len((self.d / "ffmpeg.log").read_text().splitlines())
        job_dir = self.d / "job3"
        job_dir.mkdir()
        (job_dir / "job.json").write_text(json.dumps({"job": "run", "settings": self.settings(train=False, matching=2),
                                                       "reuse_images": True}))
        r = worker.run(job_dir)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(len((self.d / "ffmpeg.log").read_text().splitlines()), calls_before)
        last_run = (self.d / "colmap.log").read_text().split("feature_extractor")[-1]
        self.assertIn("exhaustive_matcher", last_run)

    def test_dataset_straight_to_training(self):
        ds = make_phone_capture(self.d / "ds")
        (ds / "splatrail.json").unlink()
        r = self.run_job(source_kind=tl.DATASET, source=str(ds))
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(Path(r["splat"]).name, "ds.ply")
        self.assertFalse((self.d / "colmap.log").exists())

    def test_phone_as_is(self):
        cap = make_phone_capture(self.d / "cap")
        r = self.run_job(source_kind=tl.PHONE, source=str(cap), phone_mode=ph.AS_IS)
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(r["report"]["registered"], 12)

    def test_phone_refine_failure_falls_back(self):
        cap = make_phone_capture(self.d / "cap")
        r = self.run_job(source_kind=tl.PHONE, source=str(cap), phone_mode=ph.REFINE)
        self.assertTrue(r["ok"], r["error"])  # the fake colmap writes no real database: refine fails, run goes on
        self.assertIn("Training on the phone's poses as they are", (self.d / "job" / "log.txt").read_text())

    def test_missing_tool_without_download(self):
        r = self.run_job(colmap="", auto_install=False)
        if tl.detect("colmap"):
            self.skipTest("a real colmap is installed here")
        self.assertFalse(r["ok"])
        self.assertIn("COLMAP", r["error"])

    def test_through_a_separate_process(self):
        """The real path: the window starts splatrail_app.py --worker and polls its files."""
        spec = {"job": "run", "settings": self.settings(), "extra_logs": []}
        job = jp.JobProcess(spec, job_dir=self.d / "proc_job")
        deadline = time.monotonic() + 60
        lines = []
        while not job.done() and time.monotonic() < deadline:
            lines += job.new_lines()
            time.sleep(0.1)
        lines += job.new_lines()
        self.assertTrue(job.result["ok"], job.result)
        self.assertTrue(any("Refine iter" in x for x in lines))
        self.assertTrue(Path(job.result["splat"]).is_file())


if __name__ == "__main__":
    unittest.main()
