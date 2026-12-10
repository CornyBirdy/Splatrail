"""A tiny local web server for the splat viewer (Spark + three.js in a web view).

ES modules don't load from file:// pages, so the viewer is served from http://127.0.0.1:<port>/:

  /                 viewer/index.html
  /vendor/...       three.js and Spark (downloaded by fetch_vendor.py)
  /api/state        {"version": n, "url": "/splat/<n>.ply" or null, "label": "...", "flip": true}
  /splat/<n>.ply    the file the app is showing now

The page polls /api/state and loads a new splat when the version changes, so the same page works inside
the window and in any browser (the "Open in browser" button). Only 127.0.0.1 is bound.
"""
from __future__ import annotations

import json
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from .core import paths

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")


class ViewerState:
    def __init__(self):
        self._lock = threading.Lock()
        self.version = 0
        self.path: Path | None = None
        self.label = ""

    def show(self, path: Path | None, label: str = ""):
        with self._lock:
            if path == self.path and label == self.label:
                return
            self.path, self.label = (Path(path) if path else None), label
            self.version += 1

    def snapshot(self) -> dict:
        with self._lock:
            url = f"/splat/{self.version}{self.path.suffix.lower()}" if self.path else None
            name = self.path.name if self.path else ""
            return {"version": self.version, "url": url, "label": self.label, "name": name}

    def current(self) -> Path | None:
        with self._lock:
            return self.path


def _handler(root: Path, state: ViewerState):
    root = root.resolve()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _file(self, f: Path, ctype: str | None = None):
            try:
                size = f.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", ctype or mimetypes.guess_type(f.name)[0] or "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with open(f, "rb") as fh:
                    while True:
                        chunk = fh.read(1 << 20)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (ConnectionError, OSError):
                pass

        def do_GET(self):  # noqa: N802
            path = unquote(urlparse(self.path).path)
            if path == "/api/state":
                return self._send(200, json.dumps(state.snapshot()).encode(), "application/json")
            if path.startswith("/splat/"):
                f = state.current()
                if f is None or not f.is_file():
                    return self._send(404, b"no splat", "text/plain")
                return self._file(f, "application/octet-stream")
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            target = (root / rel).resolve()
            if root not in target.parents or not target.is_file():
                return self._send(404, b"not found", "text/plain")
            return self._file(target)

    return H


class ViewerServer:
    def __init__(self, root: Path | None = None, port: int = 0):
        self.state = ViewerState()
        self.root = root or paths.viewer_dir()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), _handler(self.root, self.state))
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="viewer-http")

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/"

    def start(self) -> "ViewerServer":
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def vendor_ready(self) -> bool:
        return (self.root / "vendor" / "spark.module.min.js").is_file()
