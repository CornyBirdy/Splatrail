"""Training with Brush (github.com/ArthurBrussee/brush, Apache-2.0), run headless as a separate program.

Facts read from Brush's source (v0.3.0 tag and main, checked 2026-12-10):

- Passing a dataset folder trains without a window (`--with-viewer` defaults to false when a source is given).
  The release exe is brush_app.exe.
- The step count flag is `--total-steps` in v0.3.0 and `--total-train-iters` on main; `--help` tells which.
- `--export-every N --export-path DIR --export-name "x_{iter}.ply"` writes a .ply every N steps (and at the
  end). {iter} is zero-padded to the digits of the total. The file is written in place, not atomically.
- `--max-resolution` (default 1920), `--max-splats`, `--sh-degree`, `--eval-every` exist in both.
- Logging goes through env_logger to stdout, so RUST_LOG=info is needed to see "Refine iter N, X splats."
  (every 200 steps) and "Eval iter N: PSNR ...". The progress bar itself is drawn by indicatif, which stays
  quiet when stdout is a pipe, so those log lines (and the exported files) are the progress signal.
- It reads the COLMAP model it finds anywhere under the folder (cameras.bin before cameras.txt), and masks
  from a masks/ folder next to images/, named like the image (v0.3.0 matches the file stem: frame.png for
  frame.jpg). Mask white = keep, black = ignore.
- GPU: WebGPU through wgpu/CubeCL, no CUDA. The v0.3.0 Windows build asks for Vulkan only (seen on a GitHub
  Windows runner: "requested_backends: Backends(VULKAN)"), so it needs a GPU driver with Vulkan. CUBECL_WGPU_DEFAULT_DEVICE=DiscreteGpu(N)
  picks the Nth discrete adapter instead of the default one.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .pipeline import Runner

EXPORT_PREFIX = "step_"
EXPORT_NAME = EXPORT_PREFIX + "{iter}.ply"
_EXPORT_RX = re.compile(r"^" + re.escape(EXPORT_PREFIX) + r"(\d+)\.ply$", re.I)
_ITER_RX = re.compile(r"\b(?:Refine|Eval) iter (\d+)")
_SPLATS_RX = re.compile(r"Refine iter \d+, (\d+) splats")
_PSNR_RX = re.compile(r"Eval iter (\d+): PSNR ([\d.]+)")


@dataclass(frozen=True)
class Preset:
    label: str
    steps: int
    max_resolution: int
    note: str


PRESETS = [
    Preset("Preview", 7000, 1280, "a few minutes, soft"),
    Preset("Standard", 30000, 1920, "the usual quality"),
    Preset("High", 50000, 2560, "slow, sharpest, needs more GPU memory"),
]


@dataclass
class BrushFlags:
    steps: str = "--total-steps"   # v0.3.0 name; main calls it --total-train-iters
    known: bool = False            # True when --help was read
    version: str = ""


def parse_help(text: str) -> BrushFlags:
    """Work out flag names from `brush_app.exe --help`. Falls back to v0.3.0's names."""
    if not text or "--export-every" not in text:
        return BrushFlags()
    steps = "--total-train-iters" if "--total-train-iters" in text else "--total-steps"
    m = re.search(r"\b(?:brush[\w-]*|Brush)\s+v?(\d+\.\d+\.\d+)", text)
    return BrushFlags(steps=steps, known=True, version=m.group(1) if m else "")


def probe(brush: str, timeout: float = 60) -> tuple[BrushFlags, str]:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        out = subprocess.run([brush, "--help"], capture_output=True, text=True, errors="replace", timeout=timeout,
                             creationflags=flags, stdin=subprocess.DEVNULL)
        text = (out.stdout or "") + "\n" + (out.stderr or "")
    except Exception as e:  # noqa: BLE001 - any failure means "use the defaults"
        return BrushFlags(), f"(could not run {Path(brush).name} --help: {e})"
    return parse_help(text), text


def export_every(steps: int, wanted_updates: int = 15) -> int:
    """How often to write a .ply for the live preview: about `wanted_updates` times per run, at a round number."""
    if steps <= 1000:
        return max(1, steps // 2)
    raw = max(500, steps // wanted_updates)
    step = 500 if raw < 5000 else 1000
    return min(steps, max(step, round(raw / step) * step))


def build_command(brush: str, dataset: Path, export_dir: Path, *, steps: int, max_resolution: int,
                  flags: BrushFlags, every: int | None = None, max_splats: int = 0, sh_degree: int | None = None,
                  extra: str = "") -> list[str]:
    cmd = [brush, str(dataset), flags.steps, str(steps), "--max-resolution", str(max_resolution),
           "--export-every", str(every or export_every(steps)), "--export-path", str(export_dir),
           "--export-name", EXPORT_NAME]
    if max_splats:
        cmd += ["--max-splats", str(max_splats)]
    if sh_degree is not None:
        cmd += ["--sh-degree", str(sh_degree)]
    cmd += extra.split()
    return cmd


def gpu_env(gpu: int, base: dict | None = None) -> dict:
    """Environment for Brush. gpu: -1 = let Brush choose, N = Nth discrete GPU (wgpu's order)."""
    env = dict(os.environ if base is None else base)
    env.setdefault("RUST_LOG", "info")
    env["RUST_BACKTRACE"] = env.get("RUST_BACKTRACE", "1")
    if gpu >= 0:
        env["CUBECL_WGPU_DEFAULT_DEVICE"] = f"DiscreteGpu({gpu})"
    else:
        env.pop("CUBECL_WGPU_DEFAULT_DEVICE", None)
    return env


def parse_iter(line: str) -> int | None:
    m = _ITER_RX.search(line)
    return int(m.group(1)) if m else None


def parse_splats(line: str) -> int | None:
    m = _SPLATS_RX.search(line)
    return int(m.group(1)) if m else None


def exports(export_dir: Path) -> list[tuple[int, Path]]:
    """(step, file) for every exported .ply, oldest first."""
    if not export_dir.is_dir():
        return []
    out = []
    for p in export_dir.iterdir():
        m = _EXPORT_RX.match(p.name)
        if m and p.is_file():
            out.append((int(m.group(1)), p))
    return sorted(out)


class StableFile:
    """Tells when the newest export has stopped growing (Brush writes it in place)."""

    def __init__(self):
        self._seen: dict[Path, int] = {}

    def latest_ready(self, export_dir: Path, final: bool = False) -> tuple[int, Path] | None:
        found = exports(export_dir)
        for step, p in reversed(found):
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if size <= 0:
                continue
            if final or self._seen.get(p) == size:
                return step, p
            self._seen[p] = size
            # The newest is still being written (or seen once): fall back to the one before it.
        return None


def train(r: Runner, brush: str, dataset: Path, out: Path, *, steps: int, max_resolution: int, gpu: int = -1,
          max_splats: int = 0, extra: str = "", name: str = "splat",
          on_progress: Callable[[float, str], None] | None = None, log: Callable[[str], None] | None = None) -> Path:
    """Train with Brush and return the final .ply, copied to <out>/<name>.ply."""
    log = log or r.log
    if not brush or not Path(brush).is_file():
        raise RuntimeError("Brush (brush_app.exe) was not found. Press Run again to download it, or pick it under "
                           "Advanced > Tools.")
    export_dir = out / "splat_steps"
    if export_dir.exists():
        shutil.rmtree(export_dir)  # old steps from another run must not show up in the viewer
    export_dir.mkdir(parents=True)
    flags, help_text = probe(brush)
    if flags.known:
        log(f"Brush{' ' + flags.version if flags.version else ''}: step flag {flags.steps}")
    else:
        log(f"Could not read Brush's --help; assuming v0.3.0 flags. {help_text[:200].strip()}")
    every = export_every(steps)
    cmd = build_command(brush, dataset, export_dir, steps=steps, max_resolution=max_resolution, flags=flags,
                        every=every, max_splats=max_splats, extra=extra)
    log(f"Training {steps} steps")  # eta.py reads this line for the total
    if gpu >= 0:
        log(f"GPU: discrete GPU {gpu} (CUBECL_WGPU_DEFAULT_DEVICE=DiscreteGpu({gpu}))")
    state = {"iter": 0, "splats": 0}
    tail: list[str] = []

    def on_line(line: str):
        tail.append(line)
        del tail[:-40]
        it = parse_iter(line)
        if it is not None and it >= state["iter"]:
            state["iter"] = it
            n = parse_splats(line)
            if n:
                state["splats"] = n
            if on_progress:
                extra_txt = f", {state['splats']:,} splats" if state["splats"] else ""
                on_progress(min(1.0, it / steps), f"Training: step {it:,} of {steps:,}{extra_txt}")

    try:
        r.run(cmd, cwd=out, env=gpu_env(gpu, r.env), on_line=on_line)
    except RuntimeError as e:
        hint = explain_failure(tail)
        raise RuntimeError(f"{e}. {hint}" if hint else str(e)) from None
    found = exports(export_dir)
    if not found:
        raise RuntimeError("Brush finished but wrote no .ply. Open the log (Copy log) and look at Brush's last lines; "
                           "a GPU or driver error usually shows there.")
    step, last = found[-1]
    final = out / f"{name}.ply"
    shutil.copy2(last, final)
    log(f"Finished at step {step}: {final} ({last.stat().st_size / 1e6:.0f} MB)")
    return final


def explain_failure(lines: list[str]) -> str:
    """A plain-language hint for the ways Brush is known to fail, from its last output lines."""
    text = "\n".join(lines)
    if "No possible adapter" in text or "requested_backends" in text:
        return ("Brush found no usable GPU through Vulkan. Update the graphics driver (NVIDIA: the latest Game Ready "
                "or Studio driver), and if the PC has two cards, pick the other one under Advanced > Training > GPU.")
    if "out of memory" in text.lower() or "OutOfMemory" in text:
        return ("The GPU ran out of memory. Use the Preview preset, a lower Max resolution, or a Max splats limit "
                "under Advanced > Training.")
    if "panicked" in text:
        return "Brush crashed; its last lines are in the log (Copy log)."
    return ""


def open_in_brush_command(brush: str, ply: Path) -> list[str]:
    return [brush, str(ply), "--with-viewer"]
