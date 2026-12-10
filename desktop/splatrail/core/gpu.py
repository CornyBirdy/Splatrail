"""Which graphics card the tools use. Matters on PCs with two cards (an RTX 5070 Ti next to a GTX 1660 Super).

The GPU setting is an index in nvidia-smi's order (-1 = Auto). It reaches the tools through environment
variables, so nothing else needs to know about it:

- COLMAP (CUDA): CUDA_VISIBLE_DEVICES=<index> with CUDA_DEVICE_ORDER=PCI_BUS_ID, the order nvidia-smi uses.
- Brush (wgpu): CUBECL_WGPU_DEFAULT_DEVICE=DiscreteGpu(<index>), see core/brush.py. wgpu numbers discrete
  cards in its own order, which usually but not always matches; the log shows which card Brush used.

Auto picks the NVIDIA card with the most memory for COLMAP and leaves Brush on its own default.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass


@dataclass
class Gpu:
    index: int
    name: str
    memory_mb: int


def parse_nvidia_smi(text: str) -> list[Gpu]:
    """Output of `nvidia-smi --query-gpu=index,name,memory.total --format=csv,noheader,nounits`."""
    out = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3 and parts[0].isdigit():
            try:
                mem = int(float(parts[2]))
            except ValueError:
                mem = 0
            out.append(Gpu(int(parts[0]), parts[1], mem))
    return out


def list_gpus() -> list[Gpu]:
    exe = shutil.which("nvidia-smi")
    if not exe and sys.platform == "win32":
        cand = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
        exe = cand if os.path.isfile(cand) else None
    if not exe:
        return []
    try:
        out = subprocess.run([exe, "--query-gpu=index,name,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0)
        return parse_nvidia_smi(out.stdout)
    except Exception:  # noqa: BLE001
        return []


def best(gpus: list[Gpu]) -> Gpu | None:
    return max(gpus, key=lambda g: g.memory_mb) if gpus else None


def tool_env(gpu: int, gpus: list[Gpu] | None = None, base: dict | None = None) -> dict:
    """Environment for COLMAP and Brush. The worker sets it once for every tool it starts."""
    env = dict(os.environ if base is None else base)
    if gpu < 0:
        found = list_gpus() if gpus is None else gpus
        if len(found) > 1:
            env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
            env["CUDA_VISIBLE_DEVICES"] = str(best(found).index)
        return env
    env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    env["CUDA_VISIBLE_DEVICES"] = str(gpu)
    env["CUBECL_WGPU_DEFAULT_DEVICE"] = f"DiscreteGpu({gpu})"
    return env
