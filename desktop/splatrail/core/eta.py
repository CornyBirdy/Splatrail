"""Elapsed time and a rough "time left in this step" from the progress lines the tools print.

Only counters the tools really print are used (checked in their source, 2026-12-08):

- OpenOSV osvtool render: "  120/600 frames  25.3 fps  (...)" every 10 frames (tools/osvtool/CmdRender.cpp)
- COLMAP feature_extractor: "Processed file [12/300]" (3.9 to 4.2, controllers/feature_extraction.cc)
- COLMAP matchers: 4.x "Processing block [1/3, 2/3]" / "Processing image [5/90]" / "Processing batch [..]",
  3.x "Matching block [..]" / "Matching image [..]"; loop detection "Indexing image [5/90]"
- COLMAP mapper: 4.x "Registering image #12 (num_reg_frames=13)", 3.x "Registering image #12 (13)"
- COLMAP global_mapper (GLOMAP): no counter, only phase headings like "Running global positioning"
- Brush (RUST_LOG=info): "Refine iter 2400, 812345 splats." every 200 steps; the total comes from Splatrail's
  own "Training 30000 steps" line (core/brush.py)

FFmpeg runs with -loglevel error and RealityScan headless prints nothing useful, so those steps show
elapsed time only. The estimate covers the current step, never the whole run: later steps (matching,
reconstruction) take times nothing printed so far can predict.
"""
from __future__ import annotations

import re
import time
from typing import Callable

_PAIR = re.compile(r"(?:Processing|Matching) block \[(\d+)/(\d+), (\d+)/(\d+)\]")
_COUNTERS = [
    (re.compile(r"^\s*(\d+)/(\d+) frames\b"), "frames"),
    (re.compile(r"Process(?:ed|ing) file \[(\d+)/(\d+)\]"), "images"),
    (re.compile(r"(?:Processing|Matching) (?:image|batch|block) \[(\d+)/(\d+)\]"), "images matched"),
    (re.compile(r"Indexing image \[(\d+)/(\d+)\]"), "images indexed"),
]
_REGISTER = re.compile(r"Registering image #\d+ \((?:num_reg_frames=)?(\d+)\)")
_TRAIN_TOTAL = re.compile(r"^Training (\d+) steps")
_TRAIN_ITER = re.compile(r"\b(?:Refine|Eval) iter (\d+)")
_PHASE = re.compile(r"Running (rotation averaging|track establishment|global positioning|iterative bundle "
                    r"adjustment|iterative retriangulation and refinement)")

MIN_SECONDS, MIN_DONE, MIN_FRACTION = 8.0, 2, 0.02  # don't guess from the first item or two


def fmt_clock(sec: float) -> str:
    sec = int(max(0, sec))
    h, m, s = sec // 3600, sec // 60 % 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_rough(sec: float) -> str:
    """Rounded on purpose: the estimate is not precise."""
    if sec < 60:
        return "under a minute"
    if sec < 3600:
        return f"about {round(sec / 60)} min"
    h, m = int(sec // 3600), round(sec % 3600 / 60 / 5) * 5
    if m == 60:
        h, m = h + 1, 0
    return f"about {h} h {m} min" if m else f"about {h} h"


class Eta:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.t0 = clock()
        self.step = ""
        self.images_total = 0  # from feature extraction, so the mapper's registered count has a total
        self.train_total = 0
        self._reset_counter()
        self.finished_at: float | None = None

    def _reset_counter(self):
        self.kind, self.done, self.total, self.phase = "", 0, 0, ""
        self.done0 = 0  # count when timing of this counter started
        self.counter_t0 = self.clock()

    def set_step(self, label: str):
        if label and label != self.step:
            self.step = label
            self._reset_counter()

    def _count(self, kind: str, done: int, total: int):
        if total <= 0:
            return
        if kind != self.kind or total != self.total or done < self.done:
            # A new counter: time it from its first line, counting only items done after that.
            self.kind, self.total, self.done, self.done0 = kind, total, done, done
            self.counter_t0 = self.clock()
        self.done = min(max(self.done, done), total)
        if kind == "images":
            self.images_total = max(self.images_total, total)

    def feed(self, line: str):
        m = _TRAIN_TOTAL.search(line)
        if m:
            self.train_total = int(m.group(1))
            return
        m = _TRAIN_ITER.search(line)
        if m and self.train_total:
            self._count("steps", int(m.group(1)), self.train_total)
            return
        m = _PAIR.search(line)
        if m:
            a, na, b, nb = map(int, m.groups())
            self._count("blocks matched", (a - 1) * nb + b, na * nb)
            return
        for rx, kind in _COUNTERS:
            m = rx.search(line)
            if m:
                self._count(kind, int(m.group(1)), int(m.group(2)))
                return
        m = _REGISTER.search(line)
        if m and self.images_total:
            self._count("images registered", int(m.group(1)), self.images_total)
            return
        m = _PHASE.search(line)
        if m:
            self.phase = m.group(1)

    def finish(self):
        self.finished_at = self.clock()

    def elapsed(self) -> float:
        return (self.finished_at or self.clock()) - self.t0

    def step_left(self) -> float | None:
        """Seconds left in the current counter, or None while there is nothing honest to say."""
        if not self.total or self.done >= self.total:
            return None
        spent = self.clock() - self.counter_t0
        moved = self.done - self.done0
        if spent < MIN_SECONDS or moved < MIN_DONE or self.done / self.total < MIN_FRACTION:
            return None
        return spent * (self.total - self.done) / moved

    def lines(self) -> list[str]:
        """Text for under the progress bar."""
        if self.finished_at is not None:
            return [f"Took {fmt_clock(self.elapsed())}"]
        detail = []
        if self.total:
            detail.append(f"{self.done}/{self.total} {self.kind}")
        elif self.phase:
            detail.append(self.phase)
        left = self.step_left()
        if left is not None:
            detail.append(f"{fmt_rough(left)} left in this step (rough)")
        elif self.total:
            detail.append("estimating time left...")
        else:
            detail.append("no progress counter for this step")
        return [f"Elapsed {fmt_clock(self.elapsed())}", " · ".join(detail)]
