"""Smoke tests for the panel and tool detection, with a fake `lichtfeld` module.

These check the panel's logic (which widgets show for each mode, what Browse and Run do, settings
saving). They cannot show how it looks: that needs LichtFeld Studio itself.
"""
import importlib
import json
import os
import stat
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from core import dialogs, tools as tl  # noqa: E402


class FakeUI:
    """Records every widget call. Buttons in `press` return True once; headers open if `open_all`."""

    def __init__(self, press=(), open_all=False, typed=None):
        self.calls, self.press, self.open_all, self.typed = [], set(press), open_all, dict(typed or {})

    def labels(self):
        return [a[0] for n, a in self.calls if a and isinstance(a[0], str)]

    def __getattr__(self, name):
        def widget(*a, **kw):
            self.calls.append((name, a))
            if name in ("button", "button_styled", "small_button"):
                key = a[0].split("##")[-1]
                if key in self.press:
                    self.press.discard(key)
                    return True
                return False
            if name == "collapsing_header":
                return self.open_all or kw.get("default_open", False) or (len(a) > 1 and a[1])
            if name == "input_text" and a[0] in self.typed:
                return True, self.typed.pop(a[0])
            if name in ("combo", "slider_float", "slider_int", "checkbox", "input_text"):
                return False, a[1]
            if name == "get_dpi_scale":
                return 1.0
            if name == "begin_child":
                return True
            return None
        return widget


def fake_lichtfeld(dialog_results):
    lf = types.ModuleType("lichtfeld")
    ui = types.SimpleNamespace(
        Panel=object, PanelSpace=types.SimpleNamespace(MAIN_PANEL_TAB=1),
        open_folder_dialog=lambda title="", start_dir="": dialog_results.get("folder", ""),
        open_video_file_dialog=lambda: dialog_results.get("video", ""),
        open_file_dialog=lambda start_dir="": dialog_results.get("file", ""),
        schedule_on_ui_thread=lambda f: f())
    lf.ui = ui
    lf.load_file = lambda *a, **k: dialog_results.setdefault("loaded", a)
    lf.log = types.SimpleNamespace(info=lambda *a: None)
    lf.register_class = lf.unregister_class = lambda c: None
    return lf


class PanelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        (self.d / "pkg").mkdir()
        os.symlink(REPO, self.d / "pkg" / "splatrail_prep")
        sys.path.insert(0, str(self.d / "pkg"))
        self.dialog = {}
        sys.modules["lichtfeld"] = fake_lichtfeld(self.dialog)
        for m in [m for m in sys.modules if m.startswith("splatrail_prep")]:
            del sys.modules[m]
        self.mp = importlib.import_module("splatrail_prep.panels.main_panel")
        self.mp.SETTINGS = self.d / "settings.json"
        self.mp.tl.detect = lambda key, **kw: ""  # don't search this machine
        self.mp.jp.JOB_DIR = self.d / "job"
        self.mp.PANEL_LOG = self.d / "panel.log"
        self.loads = []
        self.mp.lf.load_file = lambda path, **k: self.loads.append((path, k.get("is_dataset")))
        self.mp.dialogs.browse_file = lambda title, f="", start="": self.dialog.get("file", "")

    def tearDown(self):
        sys.path.remove(str(self.d / "pkg"))
        sys.modules.pop("lichtfeld", None)
        self.tmp.cleanup()

    def panel(self, real_jobs=False, **settings):
        self.mp.SETTINGS.write_text(json.dumps(settings))
        p = self.mp.MainPanel()
        if not real_jobs:
            p._start = lambda job, **kw: setattr(p, "started", job)
        return p

    def run_until_done(self, p, timeout=60):
        t0 = time.monotonic()
        while p._busy and time.monotonic() - t0 < timeout:
            p.draw(FakeUI())
            time.sleep(0.05)
        self.assertFalse(p._busy, "job did not finish")

    def test_log_is_plain_rows_no_child_box(self):
        # A begin_child scroll box closed LichtFeld during jobs; the log must be plain, short text rows.
        p = self.panel()
        with p._lock:
            p._log = [f"line {i} " + "x" * 500 for i in range(40)]
            p._log_total = 40
        ui = FakeUI()
        p.draw(ui)
        names = [n for n, a in ui.calls]
        for bad in ("begin_child", "end_child", "set_scroll_here_y", "text_wrapped"):
            self.assertNotIn(bad, names)
        rows = [a[0] for n, a in ui.calls if n == "text_disabled" and a and str(a[0]).startswith("line ")]
        self.assertEqual(len(rows), self.mp.LOG_ROWS)
        self.assertTrue(rows[-1].startswith("line 39 "))
        self.assertTrue(all(len(r) <= self.mp.LOG_LINE_MAX for r in rows))
        self.assertTrue(any("full log in" in str(a[0]) for n, a in ui.calls if n == "text_disabled" and a))

    def test_main_flow_order_and_advanced_collapsed(self):
        p = self.panel()
        ui = FakeUI()
        p.draw(ui)
        labels = ui.labels()
        order = ["Mode##sp_mode", "Input##sp_in", "File##sp_in_file", "Folder##sp_in_folder", "Output##sp_out",
                 "Browse##sp_out_browse", "Alignment##sp_method", "Run Pipeline##sp_run", "Log##sp_log"]
        pos = [labels.index(x) for x in order]
        self.assertEqual(pos, sorted(pos), labels)
        # Dropdowns and path boxes carry their label, so LichtFeld puts it in the left column like every
        # other setting row; Browse buttons sit on the same line, right after the path box.
        calls = [(n, a[0] if a else None) for n, a in ui.calls]
        self.assertIn(("combo", "Mode##sp_mode"), calls)
        self.assertIn(("combo", "Alignment##sp_method"), calls)
        i = calls.index(("input_text", "Output##sp_out"))
        self.assertEqual(calls[i + 1:i + 3], [("same_line", None), ("small_button", "Browse##sp_out_browse")])
        # Advanced widgets are not drawn while their sections are collapsed.
        for hidden in ("Frames per second", "Views around", "Blur sensitivity", "Matching",
                       "Browse##sp_tool_colmap"):
            self.assertNotIn(hidden, labels)
        for header in ("Frames##sp_frames", "360 stitching (.osv only)##sp_stitch", "Flat views and masks##sp_views",
                       "Alignment settings##sp_align", "Quality check##sp_quality", "Tool paths##sp_tools"):
            self.assertIn(header, labels)

    def test_every_mode_draws_with_all_sections_open(self):
        for kind in tl.MODE_ORDER:
            for method in (tl.GLOMAP, tl.COLMAP, tl.REALITYSCAN):
                p = self.panel(source_kind=kind, method=method)
                ui = FakeUI(open_all=True)
                p.draw(ui)
                labels = ui.labels()
                self.assertIn("Browse##sp_tool_ffmpeg", labels)
                if kind == tl.DATASET:
                    self.assertNotIn("Output##sp_out", labels)
                    self.assertIn("Check Dataset##sp_run", labels)
                    self.assertNotIn("Alignment##sp_method", labels)
                if kind == tl.OSV360:
                    self.assertIn("Views around", labels)
                if kind == tl.PHOTOS:
                    self.assertNotIn("File##sp_in_file", labels)
                    self.assertNotIn("Frames per second", labels)

    def test_browse_buttons_set_paths(self):
        clip = self.d / "a.osv"
        clip.write_bytes(b"x")
        self.dialog.update(file=str(clip), folder=str(self.d), video=str(self.d / "v.mp4"))
        p = self.panel(source_kind=tl.OSV360)
        p.draw(FakeUI(press={"sp_in_file", "sp_out_browse"}))
        self.assertEqual(p.s["source"], str(clip))
        self.assertEqual(p.s["output"], str(self.d))
        p.s["source_kind"] = tl.VIDEO
        p.draw(FakeUI(press={"sp_in_file"}))
        self.assertEqual(p.s["source"], str(self.d / "v.mp4"))  # LichtFeld's own video dialog
        exe = self.d / "colmap.exe"
        exe.write_text("")
        self.dialog["file"] = str(exe)
        p.draw(FakeUI(press={"sp_tool_colmap"}, open_all=True))
        self.assertEqual(p.s["colmap"], str(exe))

    def test_cancelled_dialog_keeps_path(self):
        p = self.panel(source_kind=tl.PHOTOS, source="/keep/me")
        p.draw(FakeUI(press={"sp_in_folder"}))
        self.assertEqual(p.s["source"], "/keep/me")

    def test_run_starts_right_job_and_saves(self):
        p = self.panel(source_kind=tl.PHOTOS, source=str(self.d), output=str(self.d / "out"))
        p.draw(FakeUI(press={"sp_run"}))
        self.assertEqual(p.started, "prepare")
        saved = json.loads(self.mp.SETTINGS.read_text())
        self.assertEqual(saved["source_kind"], tl.PHOTOS)

    def test_typed_paths(self):
        p = self.panel(source_kind=tl.OSV360)
        p.draw(FakeUI(typed={"Input##sp_in": ' "D:\\clips\\a.osv" ', "Output##sp_out": "D:\\out"}))
        self.assertEqual((p.s["source"], p.s["output"]), ("D:\\clips\\a.osv", "D:\\out"))

    def test_install_button_for_missing_colmap(self):
        p = self.panel(source_kind=tl.PHOTOS, source=str(self.d), output=str(self.d), method=tl.GLOMAP)
        calls = []
        p._install = calls.append
        ui = FakeUI(press={"sp_inst_run_colmap"})
        p.draw(ui)
        self.assertEqual(calls, ["colmap"])
        ui = FakeUI(press={"sp_inst_osvtool"}, open_all=True)
        p.draw(ui)
        self.assertEqual(calls, ["colmap", "osvtool"])
        self.assertIn("Install##sp_inst_colmap", ui.labels())
        self.assertNotIn("Install##sp_inst_realityscan", ui.labels())

    def test_install_result_sets_path(self):
        p = self.panel(source_kind=tl.PHOTOS)
        exe = self.d / "tools" / "colmap.exe"
        exe.parent.mkdir()
        exe.write_text("")
        p._job = types.SimpleNamespace(new_lines=lambda: [], progress=lambda: (1.0, "Done"), done=lambda: True,
                                       result={"ok": True, "status": "Done", "tool_path": str(exe)})
        p._job_kind, p._job_key, p._busy = "install", "colmap", True
        p.draw(FakeUI())
        self.assertFalse(p._busy)
        self.assertEqual(p.s["colmap"], str(exe))
        self.assertEqual(json.loads(self.mp.SETTINGS.read_text())["colmap"], str(exe))

    def test_check_runs_in_worker_process(self):
        from test_core import make_dataset
        ds = self.d / "ds"
        make_dataset(ds)
        p = self.panel(real_jobs=True, source_kind=tl.DATASET, source=str(ds))
        p.draw(FakeUI(press={"sp_run"}))
        self.assertTrue(p._busy)
        self.assertIsNotNone(p._job.proc.pid)  # a separate process, not a thread
        self.run_until_done(p)
        self.assertEqual(p._status, "Done", p._log)
        self.assertTrue(p._info.ok)
        self.assertEqual([x.name for x in p._scores if x.flagged], ["0003.jpg"])
        self.assertTrue(any("1 of 40" in x or "flagged" in x.lower() or "sharp" in x.lower() for x in p._log), p._log)
        # The finished dataset is loaded into LichtFeld once, on the frame after the result is drawn.
        p.draw(FakeUI())
        self.assertEqual(self.loads, [(str(ds), True)])
        self.assertNotIn("Load dataset into LichtFeld##sp_import", self._labels(p))
        p.draw(FakeUI())
        self.assertEqual(len(self.loads), 1)
        crumbs = self.mp.PANEL_LOG.read_text()
        for step in ("job started: check", "worker exited", "job finished: Done", "drew the finished result",
                     "load_file start", "load_file returned"):
            self.assertIn(step, crumbs)

    def test_failed_load_leaves_button(self):
        p = self.panel(source_kind=tl.DATASET, source=str(self.d))
        p._info = types.SimpleNamespace(ok=True, binary_model=False, issues=[])

        def boom(*a, **k):
            raise RuntimeError("no GPU")
        self.mp.lf.load_file = boom
        p._autoload = str(self.d)
        p.draw(FakeUI())
        self.assertTrue(any("loading the dataset failed: no GPU" in x for x in p._log))
        self.assertIn("Load dataset into LichtFeld##sp_import", self._labels(p))
        self.mp.lf.load_file = lambda path, **k: self.loads.append((path, k.get("is_dataset")))
        p.draw(FakeUI(press={"sp_import"}))
        self.assertEqual(self.loads, [(str(self.d), True)])

    def test_already_loaded_is_not_reloaded(self):
        p = self.panel(source_kind=tl.DATASET, source=str(self.d))
        p._info = types.SimpleNamespace(ok=True, binary_model=False, issues=[])
        self.mp.lf.dataset_params = lambda: types.SimpleNamespace(has_params=lambda: True, data_path=str(self.d))
        p._autoload = str(self.d)
        p.draw(FakeUI())
        self.assertEqual(self.loads, [])
        self.assertIn("Dataset is already loaded in LichtFeld.", p._log)

    def test_prepare_cancel_stops_tool_and_writes_run_log(self):
        imgs = self.d / "photos"
        imgs.mkdir()
        fake = self.d / "colmap"
        fake.write_text(f"#!{sys.executable}\nimport sys, time\n"
                        "if sys.argv[1] == 'help':\n    print('COLMAP 3.9 (without CUDA)'); sys.exit(0)\n"
                        "print('Processed file [1/30]', flush=True)\ntime.sleep(60)\n")
        fake.chmod(0o755)
        from PIL import Image
        for i in range(25):
            Image.new("RGB", (32, 32)).save(imgs / f"{i:03d}.jpg")
        out = self.d / "out"
        p = self.panel(real_jobs=True, source_kind=tl.PHOTOS, source=str(imgs), output=str(out),
                       method=tl.COLMAP, colmap=str(fake))
        p.draw(FakeUI(press={"sp_run"}))
        t0 = time.monotonic()
        while not any("Processed file" in x for x in p._log) and time.monotonic() - t0 < 30:
            p.draw(FakeUI())
            time.sleep(0.05)
        self.assertEqual(p._eta.total, 30, p._log[-6:])  # the ETA follows the worker's log  # ETA follows the log
        p.draw(FakeUI(press={"sp_cancel"}))
        self.run_until_done(p, 30)
        self.assertEqual(p._status, "Cancelled")
        self.assertLess(time.monotonic() - t0, 25)
        run_log = (out / "splatrail_prep_run.log").read_text()
        self.assertIn("Processed file [1/30]", run_log)

    def test_worker_killed_is_reported(self):
        imgs = self.d / "photos"
        imgs.mkdir()
        fake = self.d / "colmap"
        fake.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(60)\n")
        fake.chmod(0o755)
        from PIL import Image
        for i in range(25):
            Image.new("RGB", (32, 32)).save(imgs / f"{i:03d}.jpg")
        p = self.panel(real_jobs=True, source_kind=tl.PHOTOS, source=str(imgs), output=str(self.d / "o"),
                       method=tl.COLMAP, colmap=str(fake))
        p.draw(FakeUI(press={"sp_run"}))
        time.sleep(1)
        p._job.proc.kill()
        self.run_until_done(p, 30)
        self.assertTrue(p._status.startswith("Failed: the worker process stopped"), p._status)

    def _labels(self, p):
        ui = FakeUI()
        p.draw(ui)
        return ui.labels()

    def test_eta_shown_while_running(self):
        p = self.panel(source_kind=tl.PHOTOS, source=str(self.d), output=str(self.d))
        p._eta = self.mp.eta.Eta()
        p._busy = True
        p._set("Extracting features", 0.2)
        p.log("Processed file [5/100]")
        ui = FakeUI()
        p.draw(ui)
        texts = [a[0] for n, a in ui.calls if n == "text_disabled"]
        self.assertTrue(any(x.startswith("Elapsed 0:0") for x in texts), texts)
        self.assertIn("5/100 images · estimating time left...", texts)
        labels = ui.labels()
        self.assertLess(labels.index("Running...##sp_run"), labels.index("5/100 images · estimating time left..."))

    def test_draw_errors_are_contained(self):
        p = self.panel(source_kind=tl.PHOTOS)

        def broken(ui):
            raise ValueError("bad widget")
        p._draw_views = broken
        p.draw(FakeUI(open_all=True))  # must not raise
        p.draw(FakeUI(open_all=True))
        self.assertEqual(sum("bad widget" in x for x in p._log), 0)  # photos mode has no views section
        p.s["source_kind"] = tl.OSV360
        p.draw(FakeUI(open_all=True))
        p.draw(FakeUI(open_all=True))
        self.assertEqual(sum("bad widget" in x for x in p._log), 1)  # logged once, not every frame
        self.assertIn("draw error: ValueError: bad widget", self.mp.PANEL_LOG.read_text())

    def test_settings_autosave(self):
        p = self.panel()
        p._saved_at = 0
        p.s["fps"] = 0.7
        p.draw(FakeUI())
        self.assertEqual(json.loads(self.mp.SETTINGS.read_text())["fps"], 0.7)

    def test_missing_tool_warning_near_run(self):
        p = self.panel(source_kind=tl.PHOTOS, source=str(self.d), output=str(self.d), method=tl.GLOMAP)
        ui = FakeUI()
        p.draw(ui)
        warnings = [a[0] for n, a in ui.calls if n == "text_colored"]
        self.assertTrue(any(w.startswith("COLMAP not found") for w in warnings), warnings)
        labels = ui.labels()
        self.assertLess(labels.index(warnings[0]), labels.index("Run Pipeline##sp_run"))

    def test_old_nadir_default_moves_for_floor_views(self):
        p = self.panel(nadir=40.0)        # saved by 0.6.1 or older, still the old default
        self.assertEqual(p.s["nadir"], 65.0)
        self.assertTrue(p.s["views_updown"])
        p = self.panel(nadir=30.0)        # picked by the user: kept
        self.assertEqual(p.s["nadir"], 30.0)
        p = self.panel(nadir=40.0, settings_version=2)   # chosen after the change: kept
        self.assertEqual(p.s["nadir"], 40.0)

    def test_view_rings_from_settings(self):
        jobs = importlib.import_module("splatrail_prep.core.jobs")
        j = jobs.Jobs(dict(self.mp.DEFAULTS), lambda m: None, lambda *a, **k: None, None)
        self.assertEqual(j._view_spec().total, 12)
        j.s["views_updown"] = False
        self.assertEqual(j._view_spec().total, 6)
        p = self.panel(views_updown=True, views=6, up_views=2, down_views=4)
        self.assertEqual(p._views_per_frame(), 12)
        ui = FakeUI(open_all=True)
        p.draw(ui)
        self.assertIn("Views up", ui.labels())
        self.assertTrue(any("12 views per frame" in str(a[0]) for n, a in ui.calls if n == "text_disabled" and a))

    def test_old_settings_file_still_loads(self):
        p = self.panel(source_kind=3, method=2, fps=1.0, osvtool="C:/gone/osvtool.exe")
        self.assertEqual((p.s["source_kind"], p.s["method"], p.s["fps"]), (tl.OSV360, tl.REALITYSCAN, 1.0))
        self.assertEqual(p.s["osvtool"], "")  # path no longer exists, detection found nothing
        p = self.panel(source_kind=99, method=7)
        self.assertEqual((p.s["source_kind"], p.s["method"]), (tl.OSV360, tl.GLOMAP))


class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.home, self.drive = self.d / "home", self.d / "C"
        self.home.mkdir()
        self.drive.mkdir()
        self.old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(self.d / "empty")

    def tearDown(self):
        os.environ["PATH"] = self.old_path
        self.tmp.cleanup()

    def touch(self, p: Path) -> str:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
        return str(p)

    def detect(self, key, **kw):
        return tl.detect(key, home=self.home, drive=self.drive,
                         splatready_config=kw.get("cfg", self.d / "no.json"))

    def test_finds_unzipped_releases(self):
        self.assertEqual(self.detect("colmap"), "")
        c = self.touch(self.home / "Downloads" / "colmap-x64-windows-cuda" / "bin" / "colmap.exe")
        self.assertEqual(self.detect("colmap"), c)
        o = self.touch(self.home / "Downloads" / "OpenOSV-v1.2-win64" / "OpenOSV" / "cli" / "osvtool.exe")
        self.assertEqual(self.detect("osvtool"), o)
        o2 = self.touch(self.drive / "Tools" / "OpenOSV" / "cli" / "osvtool.exe")
        self.assertIn(self.detect("osvtool"), (o, o2))
        r = self.touch(self.drive / "Program Files" / "Epic Games" / "RealityScan_2.5" / "RealityScan.exe")
        self.assertEqual(self.detect("realityscan"), r)
        f = self.touch(self.home / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages" /
                       "Gyan.FFmpeg_x" / "ffmpeg-8.0-full_build" / "bin" / "ffmpeg.exe")
        self.assertEqual(self.detect("ffmpeg"), f)

    def test_reuses_splatready_paths(self):
        c = self.touch(self.d / "somewhere" / "colmap.exe")
        cfg = self.d / "sr.json"
        cfg.write_text(json.dumps({"colmap_exe_path": c, "realityscan_exe_path": str(self.d / "gone.exe")}))
        self.assertEqual(self.detect("colmap", cfg=cfg), c)
        self.assertEqual(self.detect("realityscan", cfg=cfg), "")

    def test_path_wins(self):
        exe = self.touch(self.d / "bin" / "colmap")
        os.environ["PATH"] = str(self.d / "bin")
        self.assertEqual(self.detect("colmap"), exe)

    def test_resolve_keeps_existing(self):
        exe = self.touch(self.d / "mine" / "colmap.exe")
        self.assertEqual(tl.resolve(exe, "colmap", home=self.home, drive=self.drive), exe)
        self.assertEqual(tl.resolve(str(self.d / "gone.exe"), "colmap", home=self.home, drive=self.drive), "")

    def test_needed_tools(self):
        n = tl.needed_tools
        self.assertEqual(n(tl.DATASET, tl.GLOMAP, has_osv=False), [])
        self.assertEqual(n(tl.PHOTOS, tl.GLOMAP, has_osv=False), ["colmap"])
        self.assertEqual(n(tl.PHOTOS, tl.COLMAP, has_osv=False), ["colmap"])
        self.assertEqual(n(tl.PHOTOS, tl.REALITYSCAN, has_osv=False), ["realityscan"])
        self.assertEqual(n(tl.VIDEO, tl.GLOMAP, has_osv=False), ["ffmpeg", "colmap"])
        self.assertEqual(n(tl.OSV360, tl.GLOMAP, has_osv=True), ["ffmpeg", "osvtool", "colmap"])
        self.assertEqual(n(tl.OSV360, tl.GLOMAP, has_osv=False), ["ffmpeg", "colmap"])
        self.assertEqual(n(tl.OSV360, tl.REALITYSCAN, has_osv=True, align=False), ["ffmpeg", "osvtool"])

    def test_run_problems(self):
        todo, missing = tl.run_problems({"source_kind": tl.OSV360}, {})
        self.assertEqual(todo, ["Pick an input file or folder.", "Pick an output folder."])
        (self.d / "a.OSV").write_bytes(b"x")
        ff = self.touch(self.d / "ffmpeg.exe")
        todo, missing = tl.run_problems({"source_kind": tl.OSV360, "source": str(self.d), "output": "x",
                                         "method": tl.GLOMAP}, {"ffmpeg": ff})
        self.assertEqual(todo, [])
        self.assertEqual(missing, ["osvtool", "colmap"])
        self.assertIn("Install", tl.missing_text("colmap"))
        self.assertIn("Epic Games", tl.missing_text("realityscan"))
        todo, missing = tl.run_problems({"source_kind": tl.DATASET, "source": str(self.d)}, {})
        self.assertEqual((todo, missing), ([], []))


class DialogsTest(unittest.TestCase):
    def test_powershell_quoting(self):
        with tempfile.TemporaryDirectory() as d:
            start = os.path.join(d, "it's $here")
            os.mkdir(start)
            script = dialogs.powershell_script("Pick 'one'", dialogs.EXE_FILTER, start)
        self.assertIn("$d.Title = 'Pick ''one'''", script)
        self.assertIn("$d.InitialDirectory = '" + start.replace("'", "''") + "'", script)
        self.assertIn("ShowDialog()", script)
        self.assertNotIn("InitialDirectory", dialogs.powershell_script("x", dialogs.EXE_FILTER, "/no/such/dir"))


if __name__ == "__main__":
    unittest.main()
