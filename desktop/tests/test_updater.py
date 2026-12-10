"""The in-place updater: release parsing, download checks, unpacking, swap script, results."""
import hashlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from splatrail.core import updater as up  # noqa: E402

COMMIT = "288d1833fa3ce4b6e5d8d64ddeed3015777b99ed"


def release_json(commit=COMMIT, digest="", size=10, assets=True):
    a = [{"name": "Splatrail-0.1.0-windows-x64.zip", "size": size, "digest": digest, "state": "uploaded",
          "browser_download_url": "https://example.invalid/Splatrail-0.1.0-windows-x64.zip"}] if assets else []
    return {"tag_name": "desktop-dev", "target_commitish": commit, "published_at": "2026-12-10T06:44:05Z",
            "body": "Test build", "assets": a}


class FakeResponse(io.BytesIO):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def make_zip(path: Path, files: dict[str, str]) -> bytes:
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return path.read_bytes()


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.app = self.tmp / "app"
        self.app.mkdir()

    def test_build_info_round_trip(self):
        self.assertIsNone(up.current_build(self.app))
        up.write_build_info(self.app, COMMIT, "splatrail4desktop", "0.1.0")
        b = up.current_build(self.app)
        self.assertEqual((b.commit, b.ref, b.short), (COMMIT, "splatrail4desktop", "288d183"))
        self.assertRegex(b.built, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_parse_release_and_compare(self):
        r = up.parse_release(release_json(digest="sha256:" + "ab" * 32))
        self.assertEqual((r.commit, r.size, r.sha256), (COMMIT, 10, "ab" * 32))
        self.assertFalse(up.is_update(up.Build(commit=COMMIT), r))
        self.assertTrue(up.is_update(up.Build(commit="0" * 40), r))
        self.assertTrue(up.is_update(None, r))  # builds from before build_info.json existed
        self.assertEqual(up.parse_release(release_json(digest="")).sha256, "")
        with self.assertRaises(up.UpdateError):
            up.parse_release(release_json(assets=False))

    def test_fetch_release_errors(self):
        ok = up.fetch_release(opener=lambda req, timeout: FakeResponse(json.dumps(release_json()).encode()))
        self.assertEqual(ok.commit, COMMIT)
        for code, words in ((404, "No build is published"), (403, "limiting"), (500, "500")):
            def opener(req, timeout, code=code):
                raise urllib.error.HTTPError(up.API_URL, code, "x", {}, None)
            with self.assertRaises(up.UpdateError) as cm:
                up.fetch_release(opener=opener)
            self.assertIn(words, str(cm.exception))

        def offline(req, timeout):
            raise urllib.error.URLError("no network")
        with self.assertRaisesRegex(up.UpdateError, "Could not reach GitHub"):
            up.fetch_release(opener=offline)

    def test_download_stage_and_checksum(self):
        data = make_zip(self.tmp / "src.zip", {"Splatrail/Splatrail.exe": "exe", "Splatrail/_internal/x.dll": "dll",
                                               "Splatrail/build_info.json": json.dumps({"commit": "new"})})
        rel = up.parse_release(release_json(digest="sha256:" + hashlib.sha256(data).hexdigest(), size=len(data)))
        progress = []
        z = up.download(rel, self.app, log=lambda m: None, progress=progress.append,
                        opener=lambda url, t: FakeResponse(data))
        self.assertEqual(progress[-1], 1.0)
        new = up.stage(z, self.app, log=lambda m: None)
        self.assertEqual(new, self.app / "_update" / "new")
        self.assertEqual((new / "Splatrail.exe").read_text(), "exe")
        self.assertTrue((new / "_internal" / "x.dll").exists())
        self.assertEqual(up.current_build(new).commit, "new")
        self.assertFalse(z.exists(), "zip removed after unpacking")
        self.assertFalse((self.app / "_update" / "unpack").exists())

        bad = up.parse_release(release_json(digest="sha256:" + "00" * 32, size=len(data)))
        with self.assertRaisesRegex(up.UpdateError, "checksum"):
            up.download(bad, self.app, log=lambda m: None, opener=lambda url, t: FakeResponse(data))
        self.assertFalse((self.app / "_update" / bad.asset_name).exists())

        short = up.parse_release(release_json(size=len(data) + 100))
        with self.assertRaisesRegex(up.UpdateError, "stopped early"):
            up.download(short, self.app, log=lambda m: None, opener=lambda url, t: FakeResponse(data))

    def test_stage_refuses_zip_without_exe(self):
        make_zip(self.tmp / "bad.zip", {"Splatrail/readme.txt": "x"})
        with self.assertRaisesRegex(up.UpdateError, "no Splatrail.exe"):
            up.stage(self.tmp / "bad.zip", self.app, log=lambda m: None)
        make_zip(self.tmp / "evil.zip", {"../evil.txt": "x"})
        with self.assertRaises(up.UpdateError):
            up.stage(self.tmp / "evil.zip", self.app, log=lambda m: None)
        self.assertFalse((self.app / "evil.txt").exists())

    def test_flat_zip_also_stages(self):
        make_zip(self.tmp / "flat.zip", {"Splatrail.exe": "exe", "b.txt": "b"})
        new = up.stage(self.tmp / "flat.zip", self.app, log=lambda m: None)
        self.assertTrue((new / "Splatrail.exe").exists() and (new / "b.txt").exists())

    def test_swap_command_and_script(self):
        cmd = up.swap_command(self.app / "My Splatrail", 1234, "new", restart=False)
        script = self.app / "My Splatrail" / "_update" / "apply_update.ps1"
        raw = script.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "BOM for Windows PowerShell 5.1")
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\r\r", raw)
        self.assertEqual(cmd[0], "powershell.exe")
        self.assertEqual(cmd[cmd.index("-File") + 1], str(script))
        self.assertEqual(cmd[cmd.index("-AppDir") + 1], str(self.app / "My Splatrail"))
        self.assertEqual(cmd[cmd.index("-WaitPid") + 1], "1234")
        self.assertIn("-NoRestart", cmd)
        self.assertNotIn("-NoRestart", up.swap_command(self.app, 1))
        text = raw.decode("utf-8-sig")
        for needle in ("param(", "'_update'", "previous", "result.txt", "Wait-Process", "Start-Process"):
            self.assertIn(needle, text)

    def test_results_and_rollback_prep(self):
        upd = self.app / "_update"
        upd.mkdir()
        self.assertEqual(up.take_result(self.app), "")
        (upd / "result.txt").write_text("\ufeffok\r\n", encoding="utf-8")
        self.assertEqual(up.take_result(self.app), "ok")
        self.assertEqual(up.take_result(self.app), "", "read once")
        self.assertIsNone(up.previous_build(self.app))
        (upd / "previous").mkdir()
        (upd / "previous" / "Splatrail.exe").write_text("x")
        up.write_build_info(upd / "previous", "abc1234def")
        self.assertEqual(up.previous_build(self.app).short, "abc1234")
        self.assertEqual(up.prepare_rollback(self.app), "rollback")
        self.assertTrue((upd / "rollback" / "Splatrail.exe").exists())
        self.assertIsNone(up.previous_build(self.app))

    def test_can_write_and_git_root(self):
        self.assertTrue(up.can_write(self.app))
        (self.tmp / "repo" / ".git").mkdir(parents=True)
        (self.tmp / "repo" / "desktop").mkdir()
        self.assertEqual(up.git_root(self.tmp / "repo" / "desktop"), self.tmp / "repo")

    def test_nice_date(self):
        self.assertRegex(up.nice_date("2026-12-10T06:44:05Z"), r"^\d{1,2} Dec 2026, \d\d:\d\d$")
        self.assertEqual(up.nice_date("garbage"), "garbage")


if __name__ == "__main__":
    unittest.main()
