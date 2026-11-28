"""What the rig is testing, as a few lines of text in a file, for a stream.

The author streams the rig at work with OBS. A text source in OBS that reads
this file (``Read from file``; ``python3 -m dbg.obs_overlay`` sets one up)
shows it as a caption in a corner of the picture: which scenario runs, in
which mode, for how long, and how the run stands.

The file is ``live_status_file`` in ``debugger.toml`` (default
``run/live_status.txt``). It is written whole and swapped in
(``os.replace``), so OBS never reads half of it, once when a scenario starts
or ends and once a second in between (the time it has been running). The
time left is the sum of what the slots still to come took before
(``timings.py``: each scenario on each link in each mode, with its set-up and
the pause after it, and the server restarts between sets of server mods).
Writing it never raises: a full disk or a missing directory must not hold up a run.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from .config import CFG, ROOT

TICK = 1.0


def status_path() -> Path:
    path = Path(CFG.get("live_status_file", "run/live_status.txt"))
    return path if path.is_absolute() else ROOT / path


def mode_text(net: str | None, predict: bool | None) -> str:
    parts = [net or "当前链路"]
    if predict is not None:
        parts.append("延迟补偿开" if predict else "延迟补偿关")
    return " · ".join(parts)


def clock(seconds: float) -> str:
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
    return f"{seconds // 60}:{seconds % 60:02d}"


class LiveStatus:
    def __init__(self, total: int, plan=None):
        """`plan` (timings.Plan, optional): the rest of the run is estimated slot by slot from what each
        took before; without it, by the mean of the slots of this run so far."""
        self.total = total
        self.plan = plan
        self.path = status_path()
        self.started = time.monotonic()
        self.passed = self.failed = 0
        self.current: tuple | None = None     # (index, name, mode, since)
        self.last = ""                         # how the scenario before ended
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._tick, name="live-status", daemon=True)
        self.thread.start()

    def begin(self, index: int, name: str, net: str | None, predict: bool | None) -> None:
        with self.lock:
            self.current = (index, name, mode_text(net, predict), time.monotonic())
        self._write()

    def end(self, result: dict) -> None:
        with self.lock:
            name = result.get("scenario", "?")
            if result.get("ok"):
                self.passed += 1
                self.last = f"上一个 {name} 通过 {result.get('seconds', 0):.0f}s"
            else:
                self.failed += 1
                why = (result.get("note") or "").split(":")[-1].strip()
                if len(why) > 40:
                    why = why[:39] + "…"
                self.last = f"上一个 {name} 失败 {why}".strip()
            self.current = None
        self._write()

    def finish(self) -> None:
        self.stopping.set()
        with self.lock:
            self.current = None
        self._write(final=True)

    # ------------------------------------------------------------------
    def _text(self, final: bool = False) -> str:
        """The caption, in the layout the author asked for (2026-11-27)."""
        with self.lock:
            now = time.monotonic()
            spent = now - self.started
            done = self.passed + self.failed
            lines = [f"测试进度  {done}/{self.total}" if final or self.current is None
                     else f"测试进度  {self.current[0] + 1}/{self.total}"]
            if final:
                lines.append("当前运行测试：  本轮结束")
            elif self.current is not None:
                _, name, mode, since = self.current
                lines.append(f"当前运行测试：  {name}")
                lines.append(f"运行模式：  {mode}")
            else:
                lines.append("当前运行测试：  准备下一个")
            lines.append(f"统计：通过 {self.passed}  失败 {self.failed}")
            current = now - self.current[3] if self.current is not None else 0.0
            left = None
            if self.plan is not None and not final:
                try:
                    left = (self.plan.remaining(self.current[0], current) if self.current is not None
                            else self.plan.remaining(done, running=False))
                except Exception:  # the caption must never break a run
                    left = None
            if final:
                rest = "0:00"
            elif left is not None:
                rest = clock(left)
            elif done == 0:
                rest = "估算中"
            else:
                per = max(0.0, spent - current) / done
                rest = clock(max(0.0, per * (self.total - done) - current))
            lines.append(f"已用时间 {clock(spent)}  剩余预估 {rest}")
            return "\n".join(lines) + "\n"

    def _write(self, final: bool = False) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(self._text(final), encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            pass

    def _tick(self) -> None:
        while not self.stopping.wait(TICK):
            if self.current is not None:
                self._write()
