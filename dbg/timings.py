"""How long each run takes, remembered from one `dst-debugger run` to the next,
and from that how long the rest of a plan will take.

A run of a plan is a row of slots, one per (scenario, link, Lag Compensation,
server mods). A slot is everything from the moment the scenario's turn comes
to the moment the next one's does: the set-up (clients, link, Lag
Compensation, the arena), the scenario itself, its report, and the pause
before the next one. Only a restart of the server (another set of server
mods) is kept apart, because it belongs to the change and not to the scenario.

The file is ``timings_file`` in ``debugger.toml`` (default
``run/timings.json``):

    {"slots": {"<scenario>|<net>|<on|off|->|<mods>": {"pass": [[slot, run], ..], "fail": [..]}},
     "restarts": [seconds, ..]}

`slot` is the whole slot in seconds, `run` what the scenario's result line
shows (the scenario without its set-up); `slot` is null for an entry that was
read from a log (``dst-debugger timings seed``), where only `run` is known.
The last KEEP of each are kept, and the median is what a slot is taken to
last. Runs that passed count before runs that failed (a failure is often a
wait that ran out).

A slot without a record is estimated from the nearest thing known, in this
order: the same scenario and link with the other Lag Compensation setting or
other server mods; the same scenario on the nearest link that has a record,
scaled by what the scenarios known on both links differ by (when three or
more are); the mean of the slots of this run so
far; the mean of all records. Nothing known at all: no estimate.

Reading and writing never raise: a broken file is an empty one, a full disk
is a run without a record.
"""
from __future__ import annotations

import json
import os
import re
import statistics
from pathlib import Path

from .config import CFG, PROFILES, ROOT

KEEP = 5                # records per slot and outcome
OVERHEAD = 6.0          # a slot less its scenario, when no record has both (measured 2026-11-28: 5.9 s)
RESTART = 90.0          # a server restart, when none was recorded


def timings_path() -> Path:
    path = Path(CFG.get("timings_file", "run/timings.json"))
    return path if path.is_absolute() else ROOT / path


def slot_key(name: str, net: str | None, predict: bool | None, mods: str | None) -> str:
    mode = "-" if predict is None else ("on" if predict else "off")
    return f"{name}|{net or '-'}|{mode}|{mods or 'none'}"


def mods_key(wanted: dict | None) -> str:
    """The server mods of a slot as one word: `none`, or the names sorted and joined."""
    return ",".join(sorted(wanted)) if wanted else "none"


def _link_distance(net: str, other: str) -> float:
    """How far apart two links are (by their delay), to pick the nearest one that has a record."""
    if net in PROFILES and other in PROFILES:
        return abs(PROFILES[net][0] - PROFILES[other][0])
    return float("inf")


class Timings:
    def __init__(self, path: Path | None = None):
        self.path = path or timings_path()
        self.slots: dict[str, dict[str, list]] = {}
        self.restarts: list[float] = []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            slots = data.get("slots", {})
            if isinstance(slots, dict):
                for key, record in slots.items():
                    if isinstance(record, dict) and len(key.split("|")) == 4:
                        self.slots[key] = {outcome: [list(pair) for pair in record.get(outcome, [])
                                                     if isinstance(pair, list) and len(pair) == 2]
                                           for outcome in ("pass", "fail")}
            self.restarts = [float(value) for value in data.get("restarts", [])
                             if isinstance(value, (int, float))]
        except (OSError, ValueError, AttributeError):
            pass

    # ------------------------------------------------------------- writing --
    def record(self, key: str, slot: float | None, run: float | None, ok: bool) -> None:
        entries = self.slots.setdefault(key, {"pass": [], "fail": []})["pass" if ok else "fail"]
        entries.append([None if slot is None else round(slot, 1), None if run is None else round(run, 1)])
        del entries[:-KEEP]

    def record_restart(self, seconds: float) -> None:
        self.restarts.append(round(seconds, 1))
        del self.restarts[:-KEEP]

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"slots": self.slots, "restarts": self.restarts},
                                            indent=1, sort_keys=True), encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            pass

    def seed(self, log: Path, mods: str | None = None) -> int:
        """Result lines of a `--log` file as records (the scenario's seconds only; a slot that has records
        already is left alone). Returns how many were taken."""
        taken = 0
        fresh: dict[str, dict[str, list]] = {}
        with open(log, encoding="utf-8") as lines:
            for line in lines:
                match = re.match(r"(PASS|FAIL)\s+(\S+)\s+predict=(\S+)\s+net=(\S+)\s+([\d.]+)s", line)
                if not match:
                    continue
                outcome, name, mode, net, seconds = match.groups()
                key = f"{name}|{net}|{mode}|{mods or 'none'}"
                if key in self.slots:
                    continue
                entries = fresh.setdefault(key, {"pass": [], "fail": []})["pass" if outcome == "PASS" else "fail"]
                entries.append([None, float(seconds)])
                del entries[:-KEEP]
                taken += 1
        self.slots.update(fresh)
        return taken

    # ----------------------------------------------------------- estimates --
    def overhead(self) -> float:
        """What a slot takes beyond its scenario: the median over the records that have both."""
        both = [pair[0] - pair[1] for record in self.slots.values() for pair in record["pass"]
                if pair[0] is not None and pair[1] is not None]
        return max(0.0, statistics.median(both)) if both else OVERHEAD

    def restart(self) -> float:
        return statistics.median(self.restarts) if self.restarts else RESTART

    def known(self, key: str) -> float | None:
        """The slot as recorded: the median of the runs that passed, else of those that failed."""
        record = self.slots.get(key)
        if not record:
            return None
        overhead = None
        for outcome in ("pass", "fail"):
            values = []
            for slot, run in record[outcome]:
                if slot is not None:
                    values.append(slot)
                elif run is not None:
                    if overhead is None:
                        overhead = self.overhead()
                    values.append(run + overhead)
            if values:
                return statistics.median(values)
        return None

    def _link_ratio(self, net: str, other: str) -> float:
        """What a slot on `net` takes for one second of the same slot on `other`."""
        ratios = []
        for key in self.slots:
            name, key_net, mode, mods = key.split("|")
            if key_net != net:
                continue
            here, there = self.known(key), self.known(f"{name}|{other}|{mode}|{mods}")
            if here and there:
                ratios.append(here / there)
        # (one or two scenarios known on both say little: a run that failed in a wait is among them)
        return statistics.median(ratios) if len(ratios) >= 3 else 1.0

    def estimate(self, key: str) -> float | None:
        """The slot from its own record, else from the nearest record of the same scenario."""
        value = self.known(key)
        if value is not None:
            return value
        name, net, mode, mods = key.split("|")
        same_link, other_link = [], {}
        for other in self.slots:
            other_name, other_net, other_mode, other_mods = other.split("|")
            if other_name != name:
                continue
            value = self.known(other)
            if value is None:
                continue
            if other_net == net:
                # the same server mods with the other setting before other server mods
                same_link.append((other_mods != mods, other_mode != mode, value))
            else:
                other_link.setdefault(other_net, []).append((other_mods != mods, other_mode != mode, value))
        if same_link:
            return min(same_link)[2]
        if other_link:
            other_net = min(other_link, key=lambda known: (_link_distance(net, known), known))
            return min(other_link[other_net])[2] * self._link_ratio(net, other_net)
        return None

    def mean(self) -> float | None:
        values = [value for value in (self.known(key) for key in self.slots) if value is not None]
        return statistics.mean(values) if values else None


class Plan:
    """The slots of one run in their order, and how long the rest of them will take."""

    def __init__(self, timings: Timings, keys: list[str]):
        self.timings = timings
        self.keys = keys
        self.spent: list[float] = []            # the slots of this run that are over
        self._estimates = [timings.estimate(key) for key in keys]
        self._history_mean = timings.mean()
        self._restart = timings.restart()

    def restart_before(self, index: int) -> bool:
        """Another set of server mods than the slot before: the server is restarted for it. (Not known
        for the first slot: that depends on what the server runs when the run begins.)"""
        return index > 0 and self.keys[index].split("|")[3] != self.keys[index - 1].split("|")[3]

    def done(self, index: int, slot: float, run: float | None, ok: bool) -> None:
        self.spent.append(slot)
        self.timings.record(self.keys[index], slot, run, ok)
        self.timings.save()

    def restarted(self, seconds: float) -> None:
        self.timings.record_restart(seconds)
        self._restart = self.timings.restart()

    def _slot(self, index: int) -> float | None:
        value = self._estimates[index]
        if value is not None:
            return value
        if self.spent:
            return statistics.mean(self.spent)
        return self._history_mean

    def remaining(self, index: int, elapsed: float = 0.0, running: bool = True) -> float | None:
        """Seconds until the plan is through. With `running`, slot `index` is under way and has been for
        `elapsed` seconds (its restart included, if it had one); without, the slots from `index` on are
        all still to come. None when there is nothing to go by."""
        total = 0.0
        for later in range(index, len(self.keys)):
            slot = self._slot(later)
            if slot is None:
                return None
            if self.restart_before(later):
                slot += self._restart
            if running and later == index:
                # a slot that runs longer than it used to: a tenth of its time more is expected at every moment
                slot = max(slot - elapsed, min(slot, elapsed) * 0.1)
            total += slot
        return total

    def unknown(self) -> int:
        """How many slots of the plan have no record of their own scenario to go by."""
        return sum(1 for value in self._estimates if value is None)
