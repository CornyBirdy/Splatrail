"""Installer tests: asset picking against the real release asset names, download, unzip. No network."""
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from splatrail.core import installer as inst, tools as tl  # noqa: E402


def gh(name, size=1):
    return {"name": name, "size": size, "browser_download_url": f"https://github.com/x/releases/download/t/{name}"}


# Asset lists as published (colmap/colmap 4.2.1 and Kemerd/OpenOSV v0.6.5, checked 2026-12-08).
COLMAP_421 = [gh("colmap-arm64-macos.zip"), gh("colmap-x64-windows-cuda.zip", 395_000_000),
              gh("colmap-x64-windows-nocuda.zip")]
OPENOSV_065 = [gh("ffmpeg-9.0.1-source.tar.gz"), gh("ffmpeg-9.0.1-vcpkg-port.zip"),
               gh("OpenOSV-0.6.5-premiere-windows-x64.zip"), gh("OpenOSV-0.6.5-resolve-windows-x64.zip"),
               gh("OpenOSV-0.6.5-vegas-windows-x64.zip")]


class FakeResponse(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


def make_zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.logs = []

    def tearDown(self):
        self.tmp.cleanup()

    def test_pick_colmap_cuda(self):
        a = inst.pick_asset("colmap", COLMAP_421, "4.2.1")
        self.assertEqual((a.name, a.size, a.version), ("colmap-x64-windows-cuda.zip", 395_000_000, "4.2.1"))
        with self.assertRaises(inst.InstallError):
            inst.pick_asset("colmap", [gh("colmap-x64-windows-nocuda.zip")])

    def test_pick_openosv_zip(self):
        self.assertEqual(inst.pick_asset("osvtool", OPENOSV_065).name, "OpenOSV-0.6.5-resolve-windows-x64.zip")
        with self.assertRaises(inst.InstallError):
            inst.pick_asset("osvtool", OPENOSV_065[:2])

    def test_install_from_zip(self):
        data = make_zip({"colmap-x64-windows-cuda/COLMAP.bat": "x", "colmap-x64-windows-cuda/bin/colmap.exe": "exe",
                         "colmap-x64-windows-cuda/lib/foo.dll": "dll"})
        asset = inst.Asset("colmap-x64-windows-cuda.zip", "https://example/colmap.zip", len(data), "4.2.1")
        orig = inst._open
        inst._open = lambda url, timeout=30: FakeResponse(data)
        try:
            prog = []
            exe = inst.install("colmap", self.logs.append, prog.append, tools_dir=self.d, asset=asset)
        finally:
            inst._open = orig
        self.assertTrue(exe.endswith(str(Path("colmap-x64-windows-cuda", "bin", "colmap.exe"))), exe)
        self.assertTrue(Path(exe).is_file())
        self.assertEqual(prog[-1], 1.0)
        self.assertTrue(any("colmap-x64-windows-cuda.zip" in m and "MB" in m for m in self.logs), self.logs)
        self.assertFalse((self.d / "colmap" / "_download" / asset.name).exists())  # zip removed after unzip
        # Detection finds it next time through the plugin's tools folder.
        self.assertEqual(tl.installed_by_plugin("colmap", self.d), [exe])

    def test_osvtool_prefers_cli(self):
        data = make_zip({"OpenOSV/Install.cmd": "x", "OpenOSV/cli/osvtool.exe": "e", "OpenOSV/other/osvtool.exe": "e"})
        asset = inst.Asset("OpenOSV-0.6.5-resolve-windows-x64.zip", "u", len(data))
        orig = inst._open
        inst._open = lambda url, timeout=30: FakeResponse(data)
        try:
            exe = inst.install("osvtool", self.logs.append, tools_dir=self.d, asset=asset)
        finally:
            inst._open = orig
        self.assertEqual(Path(exe).parent.name, "cli")

    def test_missing_exe_and_bad_zip_give_manual_link(self):
        for data in (make_zip({"readme.txt": "x"}), b"not a zip"):
            asset = inst.Asset("colmap-x64-windows-cuda.zip", "u", len(data))
            orig = inst._open
            inst._open = lambda url, timeout=30, data=data: FakeResponse(data)
            try:
                with self.assertRaises(inst.InstallError) as e:
                    inst.install("colmap", self.logs.append, tools_dir=self.d, asset=asset)
            finally:
                inst._open = orig
            self.assertIn("github.com/colmap/colmap/releases", str(e.exception))

    def test_short_download_and_cancel(self):
        dest = self.d / "x.zip"
        with self.assertRaises(inst.InstallError):
            inst.download("u", dest, 999, self.logs.append, opener=lambda u, t: FakeResponse(b"abc"))
        with self.assertRaises(inst.InstallError):
            inst.download("u", dest, 3, self.logs.append, cancelled=lambda: True,
                          opener=lambda u, t: FakeResponse(b"abc"))
        self.assertFalse(dest.exists())
        self.assertFalse(dest.with_name("x.zip.part").exists())

    def test_zip_slip_refused(self):
        z = self.d / "evil.zip"
        z.write_bytes(make_zip({"../../evil.exe": "x"}))
        with self.assertRaises(inst.InstallError):
            inst.safe_extract(z, self.d / "out")


if __name__ == "__main__":
    unittest.main()
