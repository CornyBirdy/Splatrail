"""Download the viewer's JavaScript (three.js and Spark) from the npm registry into splatrail/viewer/vendor/.

    python fetch_vendor.py

The GitHub build runs this before packaging, and the app runs it on first start when the folder is missing
(a run from source). Pinned versions; both are MIT licensed and their licence files are copied alongside.
"""
from __future__ import annotations

import io
import sys
import tarfile
import urllib.request
from pathlib import Path

PACKAGES = {
    # npm tarball URL: {path inside the tarball: path under vendor/}
    "https://registry.npmjs.org/three/-/three-0.180.0.tgz": {
        "package/build/three.module.min.js": "three.module.min.js",
        "package/build/three.core.min.js": "three.core.min.js",
        "package/examples/jsm/controls/OrbitControls.js": "addons/controls/OrbitControls.js",
        "package/examples/jsm/postprocessing/Pass.js": "addons/postprocessing/Pass.js",
        "package/LICENSE": "LICENSE-three.txt",
    },
    "https://registry.npmjs.org/@sparkjsdev/spark/-/spark-2.4.0.tgz": {
        "package/dist/spark.module.min.js": "spark.module.min.js",
        "package/LICENSE": "LICENSE-spark.txt",
    },
}


def default_dest() -> Path:
    return Path(__file__).resolve().parent / "splatrail" / "viewer" / "vendor"


def fetch(dest: Path | None = None, log=print, opener=None) -> Path:
    dest = dest or default_dest()
    tmp = dest.with_name(dest.name + ".partial")
    tmp.mkdir(parents=True, exist_ok=True)
    for url, files in PACKAGES.items():
        log(f"Downloading {url.rsplit('/', 1)[-1]}")
        req = urllib.request.Request(url, headers={"User-Agent": "splatrail-desktop"})
        with (opener or urllib.request.urlopen)(req, timeout=120) as r:
            data = r.read()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for member, target in files.items():
                f = tar.extractfile(member)
                if f is None:
                    raise RuntimeError(f"{member} missing from {url}")
                out = tmp / target
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(f.read())
    if dest.exists():
        import shutil
        shutil.rmtree(dest)
    tmp.replace(dest)
    return dest


def ready(dest: Path | None = None) -> bool:
    dest = dest or default_dest()
    return all((dest / t).is_file() for files in PACKAGES.values() for t in files.values())


if __name__ == "__main__":
    d = fetch(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    print(f"Viewer files in {d}")
