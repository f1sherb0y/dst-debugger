"""The dst-debugger daemon: command queues for the game instances, one merged
millisecond timeline of everything they print, and the desired-state logic
(push preludes on hello, auto-connect, auto-pick a character).

Game side (lua/kernel.lua):
    POST /g/poll?role=&boot=&now=&lo=   -> 200 "<daemon ms>\\n[<id>\\n<code>]"
    POST /g/push?role=&boot=&now=   <- {"logs": [[t, text]], "results": [...], "state": {...}}
Tool side (dbg/cli.py):
    POST /eval?role=&timeout=       body = Lua           -> result JSON
    GET  /status                    -> sessions, desired state
    GET  /logs?since=&mark=&grep=&role=&tail=
    POST /mark?name=   POST /note   body = text
    POST /want                      body = JSON merged into the desired state
"""
from __future__ import annotations

import copy
import ipaddress
import json
import os
import re
import signal
import socket
import threading
import time
import uuid
from collections import defaultdict, deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config

POLL_HOLD = 3.5          # DST's curl aborts a response idle for ~5 s
STALE_AFTER = 9.0        # no poll/push for this long: instance is gone or loading
REORDER_WINDOW = 0.7     # hold lines this long so both roles interleave by stamp
RETRY_AUTOMATION = 6.0
OFFSET_WINDOW = 60.0     # clock bounds older than this are forgotten
STALE_WORLD_GRACE = 8.0
DIALOG_GRACE = 3.0
SOCKET_TIMEOUT = 30.0
MAX_BODY_BYTES = 16 * 1024 * 1024
# (LaunchingServerPopup: a hosted world with caves; its two servers take half a minute to start, with the
#  client on the main menu under this popup)
CONNECTING_SCREENS = ("ConnectingToGamePopup", "NetworkLoginPopup", "PopupDialogScreen", "LaunchingServerPopup",
                      "ServerCreationScreen", "ServerSlotScreen", "PlaystyleSelectScreen")
# What a game instance calls itself: "server" is the master shard (the forest), "caves" the caves' shard
# of the same cluster, "client" the first game client, client2.. more.
ROLE_PATTERN = re.compile(r"^(server|caves|client([2-9])?)$")
# What a tool may ask for besides: "master" is the forest's shard wherever the players are, and "server"
# then means the shard the rig's players are meant to be in (Hub.resolve).
TOOL_ROLES = ("master",)
SERVERS = ("server", "caves")
CHARACTERS = ("wilson", "willow", "wolfgang", "wendy", "wx78", "wickerbottom", "woodie", "wes")


def valid_role(role: str) -> bool:
    return bool(ROLE_PATTERN.match(role or ""))


def kind(role: str) -> str:
    """Which prelude and which automation a role gets."""
    return "server" if role in SERVERS else "client"


def client_index(role: str) -> int:
    return int(role[6:] or 1)


def client_address(target: dict, role: str) -> str:
    """Where a client connects. With per_client, every client has its own address,
    counted up from the first client's: the rig shapes each of them separately."""
    if not target.get("per_client"):
        return target["ip"]
    return str(ipaddress.ip_address(target["ip"]) + client_index(role) - 1)


def tag_of(role: str) -> str:
    """Timeline tag: S, C, C2, C3 .. ("=" marks the rig's own lines). Of two shards the one the players
    are meant to be in is S (Hub.tag); here the other one is M (the master) or V (the caves)."""
    return {"server": "S", "caves": "V"}.get(role) or "C" + role[6:]
PRELUDES = ("prelude_common.lua", "prelude_{role}.lua", "trace.lua")  # pushed in order at hello
# Host mode: the first client hosts its own world and is the server as well. What is sent to "server" then
# goes to that client with this mark on its id; the kernel runs it with the server prelude's `dbg`
# (kernel.lua, "Host mode"), and lines logged from there carry SERVER_LINE.
SERVER_SIDE = "S!"
SERVER_LINE = "@S@ "
HOST = "client"
KLEI_HEADER = b"KLEI     1 "
DEBUG = bool(os.environ.get("DST_DEBUGGER_DEBUG"))


def now_ms() -> float:
    return time.time() * 1000.0


def fmt_stamp(ms: float) -> str:
    seconds = ms / 1000.0
    return time.strftime("%H:%M:%S", time.localtime(seconds)) + f".{int(ms % 1000):03d}"


class Session:
    def __init__(self, role: str, boot: str) -> None:
        self.role = role
        self.boot = boot
        self.state: dict = {}
        self.first_seen = time.time()
        self.last_seen = time.time()
        self.offset: float | None = None   # epoch_ms - instance clock
        self.slack: float | None = None    # width of the interval the offset is known to lie in
        self.upper: deque = deque()        # (arrival, bound) from requests
        self.lower: deque = deque()        # (arrival, bound) from replies
        self.clock_resets = 0
        self.clock_epoch = 0
        self.ready = False                 # preludes ran
        self.prelude_error: str | None = None
        self.last_auto: dict[str, float] = {}
        self.stale_since: float | None = None
        self.dialog_since: float | None = None
        self.on_world_done = False
        self.crash_noted: tuple | None = None
        self.ipc_dir: Path | None = None
        self.ipc_tag: str | None = None
        self.ipc_seq: int = 1
        self.reported_ipc_seq: int = 0
        self.state_seq: int = 0

    def sample_clock(self, upper: float | None, lower: float | None) -> None:
        """Estimate (daemon clock - instance clock) from bounds on it.

        Upper bounds: a request stamped t by the instance arrives here at
        T >= t + offset. Lower bounds: a reply stamped T here is seen by the
        instance at t >= T - offset. The engine holds requests and callbacks
        for up to ~200 ms, so those are loose; the kernel adds a bound from each
        side every second from the wall clock ticking over (see kernel.lua),
        which pins the offset within a frame. The tightest bounds in the window
        give the interval; its middle is the estimate, its width the slack.

        A Linux server's tick clock stands still while the server is empty; the
        kernel then starts a new clock epoch and touch() forgets the old
        bounds. Bounds that contradict each other anyway are dropped oldest
        first."""
        arrival = time.time()
        if upper is not None:
            self.upper.append((arrival, upper))
        if lower is not None:
            self.lower.append((arrival, lower))
        for bounds in (self.upper, self.lower):
            while bounds and bounds[0][0] < arrival - OFFSET_WINDOW:
                bounds.popleft()
        while True:
            high = min((bound for _, bound in self.upper), default=None)
            low = max((bound for _, bound in self.lower), default=None)
            if high is None or low is None or low <= high + 1.0:
                break
            self.clock_resets += 1
            older = self.upper if self.upper[0][0] <= self.lower[0][0] else self.lower
            older.popleft()
        if high is not None and low is not None:
            self.offset, self.slack = (high + low) / 2.0, max(0.0, high - low)
        elif high is not None:
            self.offset, self.slack = high, None
        elif low is not None:
            self.offset, self.slack = low, None

    def alive(self) -> bool:
        return time.time() - self.last_seen < STALE_AFTER

    def as_dict(self) -> dict:
        return {
            "role": self.role, "boot": self.boot, "state": self.state,
            "age": round(time.time() - self.last_seen, 2), "alive": self.alive(),
            "ready": self.ready, "prelude_error": self.prelude_error,
            "ipc": self.ipc_dir is not None,
            "uptime": round(time.time() - self.first_seen, 1),
            "clock": {"offset": self.offset, "slack": self.slack, "resets": self.clock_resets, "epoch": self.clock_epoch,
                      "upper": len(self.upper), "lower": len(self.lower)},
        }


class Hub:
    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.queues: dict[str, deque] = defaultdict(deque)
        self.results: dict[str, dict] = {}
        self.waiters: set[str] = set()
        self.sessions: dict[str, Session] = {}
        self.lines: deque = deque(maxlen=400_000)   # (seq, ms, tag, text)
        self.pending: list = []                     # (arrival, ms, tag, text, session, serial)
        self.seq = 0
        self.marks: dict[str, int] = {}
        # on_world: {name: lua} run in the client each time it enters a world
        # host: {"name": the world's server name} when the first client is to host its own world
        self.want: dict = {"connect": None, "host": None, "character": config.CFG["character"], "on_world": {}}
        self.started = time.time()
        config.RUN.mkdir(exist_ok=True)
        self.timeline = config.TIMELINE.open("a", buffering=1, encoding="utf-8")

    # ---- timeline -------------------------------------------------------
    def add_line(self, tag: str, text: str, stamp: float | None = None, session: Session | None = None,
                 serial: int = 0) -> None:
        """Caller holds the lock. With a session, `stamp` is on that instance's
        clock and is mapped when the line leaves the reorder buffer, by which
        time the offset estimate has seen the samples around it."""
        self.pending.append((time.time(), stamp if stamp is not None else now_ms(), tag, text, session, serial))

    def note(self, text: str) -> None:
        with self.cond:
            self.add_line("=", text)

    def drain(self, force: bool = False) -> None:
        """Move settled lines from the reorder buffer to the timeline."""
        with self.cond:
            cutoff = time.time() - (0 if force else REORDER_WINDOW)
            due = [item for item in self.pending if item[0] <= cutoff]
            if not due:
                return
            self.pending = [item for item in self.pending if item[0] > cutoff]
            ready = []
            for arrival, stamp, tag, text, session, serial in due:
                if session is not None:
                    # nothing can have happened after the daemon heard about it
                    stamp = min(stamp + (session.offset or 0.0), arrival * 1000.0)
                ready.append((stamp, tag, serial, text))
            ready.sort(key=lambda item: item[:3])
            out = []
            for ms, tag, _, text in ready:
                for part in text.rstrip().split("\n") or [""]:
                    self.seq += 1
                    self.lines.append((self.seq, ms, tag, part))
                    out.append(f"{fmt_stamp(ms)} {tag} {part}\n")
            self.timeline.write("".join(out))

    def mark(self, name: str) -> int:
        self.drain(force=True)
        with self.cond:
            self.marks[name] = self.seq
            self.add_line("=", f"---- mark: {name} ----")
        self.drain(force=True)
        return self.marks[name]

    # ---- sessions -------------------------------------------------------
    def touch(self, role: str, boot: str, clock: tuple) -> Session:
        """Caller holds the lock."""
        session = self.sessions.get(role)
        if session is None or session.boot != boot:
            old = session
            session = Session(role, boot)
            self.sessions[role] = session
            if old is not None and old.ipc_dir is not None:
                self._cleanup_ipc_dir(old.ipc_dir, old.ipc_tag)
            # commands queued for the previous Lua state can never be answered
            for raw_id, _ in self.queues[role]:
                cmd_id = raw_id[len(SERVER_SIDE):] if raw_id.startswith(SERVER_SIDE) else raw_id
                if cmd_id in self.waiters:
                    self.results[cmd_id] = {"id": cmd_id, "ok": False,
                                            "error": f"{role} restarted before running this"}
            self.queues[role].clear()
            self.add_line("=", f"{role} hello boot={boot}" + (" (replaces " + old.boot + ")" if old else ""))
            self.push_preludes(session)
            self.cond.notify_all()
        session.last_seen = time.time()
        instance_now, lower, upper, epoch = clock
        epoch = int(epoch or 0)
        if epoch > session.clock_epoch:
            # the instance clock stood still for a while: everything measured before is void
            session.clock_epoch = epoch
            session.upper.clear()
            session.lower.clear()
            session.slack = None
        elif epoch < session.clock_epoch:
            return session
        if instance_now is not None:
            session.sample_clock(now_ms() - instance_now, None)
        if lower is not None or upper is not None:
            session.sample_clock(upper, lower)
        return session

    def hosting(self) -> bool:
        """The first client is (to be) the server too. Caller holds the lock."""
        host = self.want.get("host")
        return bool(host) and not host.get("caves")

    def hosted(self) -> bool:
        """The first client hosts the world, one way or the other: it is the server itself, or (a world
        with caves) the game runs two servers for it and the client joins them. Caller holds the lock."""
        return bool(self.want.get("host"))

    def shard(self) -> str:
        """The role of the shard the rig's players are meant to be in. Caller holds the lock."""
        return "caves" if self.want.get("shard") == "caves" else "server"

    def resolve(self, role: str) -> str:
        """A role a tool asked for -> the role of the instance that answers. Caller holds the lock."""
        if role == "master":
            return "server"
        return self.shard() if role == "server" else role

    def tag(self, role: str) -> str:
        """Timeline tag of an instance: the players' shard is S. Caller holds the lock."""
        if kind(role) != "server":
            return tag_of(role)
        if role == self.shard():
            return "S"
        return "M" if role == "server" else "V"

    def relay_code(self, role: str) -> str:
        """Lua for a client: where the shards are reached from its side of the link (the game hands a
        client that changes shard the server's own port; the kernel's MigrateToServer puts the relay's
        in its place, see kernel.lua). Without arguments when the client is not behind the relay. Caller
        holds the lock."""
        target = self.want.get("connect")
        if not target:
            return "return dbg.relay()"
        cfg = config.CFG
        ports = (f"[{int(cfg['server_port'])}] = {int(cfg['expose_port'])}, "
                 f"[{int(cfg['caves_port'])}] = {int(cfg['caves_expose_port'])}")
        return f"return dbg.relay({json.dumps(client_address(target, role))}, {{ {ports} }})"

    def push_preludes(self, session: Session) -> None:
        """Caller holds the lock."""
        role = session.role
        if kind(role) == "client":
            # first of all: a client that the master forwards has a few frames (kernel.lua, dbg.relay)
            self.queues[role].append((f"prelude:{session.boot}:relay", self.relay_code(role)))
        for index, name in enumerate(PRELUDES):
            name = name.format(role=kind(role))
            path = config.LUA / name
            if path.exists():
                self.queues[role].append((f"prelude:{session.boot}:{name}", path.read_text(encoding="utf-8")))
            if index == 0 and role == HOST and self.hosting():
                # the server's helpers, on the server side of the hosting client
                path = config.LUA / "prelude_server.lua"
                self.queues[role].append((f"{SERVER_SIDE}prelude:{session.boot}:{path.name}",
                                          path.read_text(encoding="utf-8")))

    def push_tags(self) -> None:
        """Tell the server which timeline tag belongs to which user id, so its
        trace lines can say whose they are. Caller holds the lock."""
        tags = {s.state["userid"]: tag_of(role) for role, s in self.sessions.items()
                if kind(role) == "client" and s.state.get("userid")}
        if not tags or self.hosting():
            return
        table = ", ".join(f"[{json.dumps(userid)}] = {json.dumps(tag)}" for userid, tag in sorted(tags.items()))
        for role in SERVERS:
            server = self.sessions.get(role)
            if server is not None and server.alive():
                self.queues[role].append((f"auto:tags:{uuid.uuid4().hex[:6]}",
                                          f"dbg.player_tags = {{ {table} }} return true"))
        self.cond.notify_all()

    def _ipc_candidate_dirs(self, role: str) -> list[Path]:
        """Where DST writes TheSim:SetPersistentString files for `role`."""
        dirs: list[Path] = []
        if role == "server":
            dirs.append(config.SHARD_DIR / "save")
        elif role == "caves":
            dirs.append(config.CAVES_DIR / "save")
        elif role == "client":
            user_dir = config.client_user_dir()
            if user_dir is not None:
                dirs.append(user_dir / "client_save")
        elif role.startswith("client") and role[6:].isdigit():
            user_dir = config.client_user_dir()
            if user_dir is not None:
                dirs.append(config.CLIENT_KLEI.parent / f"DoNotStarveTogether_c{role[6:]}"
                            / user_dir.name / "client_save")
        host = self.want.get("host")
        if role in ("server", "caves") and isinstance(host, dict) and host.get("name"):
            user_dir = config.client_user_dir()
            shard = "Master" if role == "server" else "Caves"
            if user_dir is not None:
                for cluster in sorted(user_dir.glob("Cluster_*")):
                    if re.fullmatch(r"Cluster_\d+", cluster.name):
                        candidate = cluster / shard / "save"
                        if candidate.is_dir():
                            dirs.append(candidate)
        return dirs

    @staticmethod
    def _cleanup_ipc_dir(ipc_dir: Path, tag: str | None = None) -> None:
        patterns = (
            (f"dstd_i_{tag}_*", f"dstd_o_{tag}_*", f"dstd_h_{tag}", f".dstd_tmp_{tag}_*")
            if tag else ("dstd_i_*", "dstd_o_*", "dstd_h_*", ".dstd_tmp_*")
        )
        for pattern in patterns:
            for path in ipc_dir.glob(pattern):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _probe_ipc(self, session: Session) -> None:
        """Enable frame-rate file IPC once kernel.lua's handshake file appears on disk. Caller holds lock."""
        if session.ipc_dir is not None:
            return
        tag = session.state.get("ipc")
        if not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z0-9_]+", tag):
            return
        for cand in self._ipc_candidate_dirs(session.role):
            handshake = cand / f"dstd_h_{tag}"
            if not handshake.is_file():
                continue
            try:
                raw = handshake.read_bytes()
                if raw.startswith(KLEI_HEADER):
                    raw = raw[len(KLEI_HEADER):]
                lines = raw.decode("utf-8", errors="replace").splitlines()
            except OSError:
                continue
            if len(lines) < 3 or lines[0].strip() != session.boot or lines[2].strip() != "ipc2":
                continue
            next_seq = int(lines[1].strip()) if lines[1].strip().isdigit() else 1
            try:
                handshake.unlink(missing_ok=True)
            except OSError:
                pass
            for prefix in ("dstd_i_", "dstd_o_", "dstd_h_", ".dstd_tmp_"):
                for entry in cand.glob(prefix + "*"):
                    if tag not in entry.name:
                        try:
                            entry.unlink(missing_ok=True)
                        except OSError:
                            pass
            session.ipc_dir = cand
            session.ipc_tag = tag
            session.ipc_seq = max(next_seq, session.reported_ipc_seq or 1)
            self.add_line("=", f"{session.role} fast ipc active ({cand.name})")
            return

    def set_state(self, session: Session, state: dict, state_seq: int | None = None) -> None:
        """Caller holds the lock."""
        old = session.state
        if isinstance(state_seq, int):
            kernel_changed = bool(state.get("kernel") and old.get("kernel") and state.get("kernel") != old.get("kernel"))
            if not kernel_changed and state_seq < session.state_seq:
                self._probe_ipc(session)
                return
            session.state_seq = state_seq
        if state == old:
            self._probe_ipc(session)
            return
        session.state = state
        if kind(session.role) == "client" and state.get("userid") and state.get("userid") != old.get("userid"):
            self.push_tags()
        changed = {k: v for k, v in state.items() if old.get(k) != v and k not in ("boot", "role")}
        if "crashes" in changed:
            # a crash loop reports dozens per second; one line per second and text is enough
            key = (state.get("crash"), int(time.time()))
            if key != session.crash_noted:
                session.crash_noted = key
                outcome = "still on the error screen" if state.get("stuck_on_crash") else "recovered, game continues"
                self.add_line("=", f"{session.role} CRASH #{state['crashes']} ({outcome}): {state.get('crash')}")
        if "phase" in changed or "screen" in changed or "players" in changed or "predict" in changed:
            brief = " ".join(f"{k}={state.get(k)}" for k in ("phase", "screen", "players", "predict", "error")
                             if state.get(k) is not None)
            self.add_line("=", f"{session.role} state: {brief}")
        self._probe_ipc(session)
        self.cond.notify_all()

    def automate(self, session: Session) -> None:
        """Drive the client toward the desired state. Caller holds the lock."""
        if kind(session.role) != "client" or not session.ready:
            return
        phase = session.state.get("phase")
        queue = self.queues[session.role]
        t = time.time()

        def due(key: str) -> bool:
            if t - session.last_auto.get(key, 0) < RETRY_AUTOMATION:
                return False
            session.last_auto[key] = t
            return True

        if phase == "world" and not session.on_world_done:
            session.on_world_done = True
            for name, code in (self.want.get("on_world") or {}).items():
                queue.append((f"auto:on_world:{name}:{uuid.uuid4().hex[:6]}", code))
            self.cond.notify_all()
        # In the cluster but not in the shard asked for (`up --caves`, or `up` after it): the shard the
        # character is in sends it to the other one, as a sinkhole or the stairs up would.
        below = bool(session.state.get("cave"))
        # (Only while the rig wants its clients in a world at all: `down` wants neither, and its leaving
        #  client was sent upstairs first, into two servers that were stopped the next second.)
        if (phase == "world" and (self.want.get("connect") or self.want.get("host"))
                and self.in_cluster(session.role)
                and below != (self.shard() == "caves") and self.shard_up(self.shard()) and due("migrate")):
            here, there = ("caves" if below else "server"), ("master" if below else "caves")
            self.queues[here].append((f"auto:migrate:{uuid.uuid4().hex[:6]}",
                                      f"return dbg.migrate({json.dumps(session.state.get('userid'))}, {json.dumps(there)})"))
            self.add_line("=", f"{session.role} is in the {'caves' if below else 'forest'} -> sent to the {there} shard")
            self.cond.notify_all()
        if self.hosted():
            return self.automate_host(session, queue, due)
        target = self.want.get("connect")
        server_up = self.shard_up("server")
        # In a world that is not the rig server's (it restarted, or the client was
        # elsewhere): go back to the menu, the branch below then reconnects.
        if target and phase == "world" and not self.in_cluster(session.role):
            if server_up:
                session.stale_since = session.stale_since or t
                if t - session.stale_since > STALE_WORLD_GRACE and due("leave"):
                    queue.append((f"auto:leave:{uuid.uuid4().hex[:6]}", "return dbg.leave()"))
                    self.add_line("=", f"{session.role} is not in the rig world -> leaving to reconnect")
                    self.cond.notify_all()
        else:
            session.stale_since = None
        # A failed join leaves a dialog on an empty loading screen (or on the
        # menu); its button leads back to the menu, where the branch below
        # tries again.
        screen = session.state.get("screen")
        if target and phase in ("loading", "frontend") and screen == "PopupDialogScreen":
            session.dialog_since = session.dialog_since or t
            if t - session.dialog_since > DIALOG_GRACE and due("dismiss"):
                queue.append((f"auto:dismiss:{uuid.uuid4().hex[:6]}",
                              "local ok, text = dbg.dismiss(nil, true) "
                              "dbg.log('[dst-debugger] ' .. (ok and 'dismissed dialog: ' or '') .. tostring(text)) return ok"))
                self.add_line("=", f"{session.role} is stuck on a dialog instead of joining -> dismissing it")
                self.cond.notify_all()
        else:
            session.dialog_since = None
        # Connecting to a server that is not up yet only produces an error dialog,
        # and a second connect while the first is in progress breaks the join
        # (the server then sees a client it has no handshake for).
        if (target and server_up and phase == "frontend" and screen and screen not in CONNECTING_SCREENS
                and due("connect")):
            address = client_address(target, session.role)
            code = f"return dbg.connect({json.dumps(address)}, {int(target['port'])})"
            queue.append((f"auto:connect:{uuid.uuid4().hex[:6]}", code))
            self.add_line("=", f"{session.role} auto-connect -> {address}:{target['port']}")
            self.cond.notify_all()
        # the first client plays the configured character, the others the next ones
        index = client_index(session.role)
        character = (self.want.get("character") if index == 1
                     else CHARACTERS[(index - 1) % len(CHARACTERS)])
        if target and character and phase == "lobby" and due("spawn"):
            code = f"return dbg.autospawn({json.dumps(character)})"
            queue.append((f"auto:spawn:{uuid.uuid4().hex[:6]}", code))
            self.add_line("=", f"{session.role} auto-spawn as {character}")
            self.cond.notify_all()

    def automate_host(self, session: Session, queue: deque, due) -> None:
        """Host mode: from the menu into the client's own world. Caller holds the lock."""
        if session.role != HOST:
            return
        phase, screen = session.state.get("phase"), session.state.get("screen")
        t = time.time()
        caves = bool(self.want["host"].get("caves"))
        # (a world with caves is run by two servers the game started: there the client is no server, and
        #  whether the world is the right one is for `up --host --caves` to say, by its name)
        if phase == "world" and bool(session.state.get("mastersim")) == caves:
            # in somebody else's world (the rig server's, from before): back to the menu
            session.stale_since = session.stale_since or t
            if t - session.stale_since > STALE_WORLD_GRACE and due("leave"):
                queue.append((f"auto:leave:{uuid.uuid4().hex[:6]}", "return dbg.leave()"))
                self.add_line("=", f"{session.role} is in a world it does not host -> leaving")
                self.cond.notify_all()
        else:
            session.stale_since = None
        # (also on an empty loading screen: a join that failed before host mode began leaves its dialog there)
        if phase in ("loading", "frontend") and screen == "PopupDialogScreen":
            session.dialog_since = session.dialog_since or t
            if t - session.dialog_since > DIALOG_GRACE and due("dismiss"):
                queue.append((f"auto:dismiss:{uuid.uuid4().hex[:6]}",
                              "local ok, text = dbg.dismiss(nil, true) "
                              "dbg.log('[dst-debugger] ' .. (ok and 'dismissed dialog: ' or 'cannot host: ') .. tostring(text)) return ok"))
                self.add_line("=", f"{session.role} is stuck on a dialog instead of hosting -> dismissing it")
                self.cond.notify_all()
        else:
            session.dialog_since = None
        # (from whatever the menu shows, as a connect is: a daily gift waiting to be opened stays unopened;
        #  dbg.host_world itself says no while the save index is not loaded yet)
        if phase == "frontend" and screen and screen not in CONNECTING_SCREENS and due("host"):
            name = self.want["host"].get("name") or "dst-debugger host"
            queue.append((f"auto:host:{uuid.uuid4().hex[:6]}",
                          f"local ok, why = dbg.host_world({json.dumps(name)}, false, {'true' if caves else 'false'}) "
                          "if not ok then dbg.log('[dst-debugger] cannot host: ' .. tostring(why)) end return ok"))
            self.add_line("=", f"{session.role} auto-host -> {name}")
            self.cond.notify_all()
        character = self.want.get("character")
        if character and phase == "lobby" and due("spawn"):
            queue.append((f"auto:spawn:{uuid.uuid4().hex[:6]}", f"return dbg.autospawn({json.dumps(character)})"))
            self.add_line("=", f"{session.role} auto-spawn as {character}")
            self.cond.notify_all()

    def joined(self, role: str = "client") -> bool:
        """That client is in the world the rig server is running. Caller holds the lock."""
        if self.hosting():
            host = self.sessions.get(HOST)
            return (role == HOST and host is not None and host.alive()
                    and host.state.get("phase") == "world" and bool(host.state.get("mastersim")))
        client, server = self.sessions.get(role), self.sessions.get(self.shard())
        if client is None or server is None or not client.alive() or not server.alive():
            return False
        return (client.state.get("phase") == "world" and server.state.get("phase") == "world"
                and client.state.get("session") is not None
                and client.state.get("session") == server.state.get("session")
                and bool(client.state.get("cave")) == (self.shard() == "caves")
                and (server.state.get("players") or 0) >= 1)

    def shard_up(self, role: str) -> bool:
        """That shard's instance is in its world and has the rig's helpers. Caller holds the lock."""
        server = self.sessions.get(role)
        return (server is not None and server.alive() and server.ready
                and server.state.get("phase") == "world")

    def in_cluster(self, role: str = "client") -> bool:
        """That client is in a world of the rig's cluster, whichever shard. Caller holds the lock."""
        client = self.sessions.get(role)
        if client is None or not client.alive() or client.state.get("phase") != "world":
            return False
        mine = client.state.get("session")
        return mine is not None and any(
            server is not None and server.alive() and server.state.get("session") == mine
            for server in (self.sessions.get(name) for name in SERVERS))

    # ---- game side ------------------------------------------------------
    def poll(self, role: str, boot: str, clock: tuple, state: dict | None,
             iseq: int | None = None, sseq: int | None = None):
        deadline = time.time() + POLL_HOLD
        with self.cond:
            session = self.touch(role, boot, clock)
            if iseq is not None and iseq > session.reported_ipc_seq:
                session.reported_ipc_seq = iseq
            if state:
                self.set_state(session, state, state_seq=sseq)
            self.automate(session)
            while True:
                if self.sessions.get(role) is not session:
                    return None
                if self.queues[role]:
                    return self.queues[role].popleft()
                remaining = deadline - time.time()
                if remaining <= 0:
                    return None
                self.cond.wait(remaining)

    def requeue(self, role: str, boot: str, command) -> None:
        with self.cond:
            session = self.sessions.get(role)
            if session is not None and session.boot == boot:
                self.queues[role].appendleft(command)
                self.cond.notify_all()

    def push(self, role: str, boot: str, clock: tuple, payload: dict, iseq: int | None = None) -> None:
        with self.cond:
            session = self.touch(role, boot, clock)
            if iseq is not None and iseq > session.reported_ipc_seq:
                session.reported_ipc_seq = iseq
            tag = self.tag(role)
            first = int(payload.get("first", 0))
            for index, (stamp, text) in enumerate(payload.get("logs", ())):
                if text.startswith(SERVER_LINE):        # from the server side of a hosting client
                    self.add_line("S", text[len(SERVER_LINE):], stamp, session, first + index)
                else:
                    self.add_line(tag, text, stamp, session, first + index)
            for result in payload.get("results", ()):
                self.on_result(session, result)
            if "state" in payload:
                self.set_state(session, payload["state"], state_seq=payload.get("state_seq"))
            self.automate(session)
            self.cond.notify_all()

    def on_result(self, session: Session, result: dict) -> None:
        """Caller holds the lock."""
        cmd_id = result.get("id", "")
        if cmd_id.startswith(SERVER_SIDE):
            result = dict(result, id=cmd_id[len(SERVER_SIDE):])
            cmd_id = result["id"]
        if cmd_id.startswith("prelude:"):
            parts = cmd_id.split(":", 2)
            if len(parts) == 3 and parts[1] != session.boot:
                return
            name = parts[-1]
            if result.get("ok"):
                if name == PRELUDES[-1] and session.prelude_error is None:
                    session.ready = True
                    self.add_line("=", f"{session.role} ready")
                    if kind(session.role) == "server":
                        self.push_tags()      # a new server Lua state has forgotten them
            else:
                session.prelude_error = f"{name}: {result.get('error')}"
                session.ready = False
                self.add_line("=", f"PRELUDE ERROR {session.role} {name}: {result.get('error')}")
            return
        if cmd_id.startswith("auto:"):
            if not result.get("ok"):
                self.add_line("=", f"AUTOMATION ERROR {cmd_id}: {result.get('error')}")
            return
        if cmd_id in self.waiters:
            self.results[cmd_id] = result

    @staticmethod
    def _read_ipc_reply(path: Path) -> dict | None:
        """Read a length-framed JSON IPC reply `<len>\\n<json>` (with optional Klei header); None if incomplete."""
        try:
            raw = path.read_bytes()
        except OSError:
            return None
        if raw.startswith(KLEI_HEADER):
            raw = raw[len(KLEI_HEADER):]
        nl = raw.find(b"\n")
        if nl <= 0:
            return None
        try:
            expected = int(raw[:nl])
        except ValueError:
            return None
        body = raw[nl + 1:]
        if len(body) < expected:
            return None
        try:
            return json.loads(body[:expected].decode("utf-8", errors="replace"), strict=False)
        except json.JSONDecodeError:
            return None

    def _eval_ipc(self, role: str, session: Session, cmd_id: str, sent_id: str,
                  code: str, timeout: float) -> dict:
        """Execute one eval over frame-rate persistent-string IPC (~10-25ms RTT vs ~206ms HTTP)."""
        with self.cond:
            if self.sessions.get(role) is not session or session.ipc_dir is None or session.ipc_tag is None:
                return {"id": cmd_id, "ok": False, "error": f"{role} restarted before running this"}
            ipc_dir = session.ipc_dir
            ipc_tag = session.ipc_tag
            seq = session.ipc_seq
            session.ipc_seq += 1
            self.waiters.add(cmd_id)
        in_path = ipc_dir / f"dstd_i_{ipc_tag}_{seq}"
        tmp_path = ipc_dir / f".dstd_tmp_{ipc_tag}_{seq}"
        out_path = ipc_dir / f"dstd_o_{ipc_tag}_{seq}"
        payload_bytes = KLEI_HEADER + (sent_id + "\n" + code).encode("utf-8")
        try:
            tmp_path.write_bytes(payload_bytes)
            os.replace(tmp_path, in_path)
        except OSError as exc:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            with self.cond:
                self.waiters.discard(cmd_id)
                if self.sessions.get(role) is session:
                    session.ipc_dir = None  # fall back to HTTP on next call
            return {"id": cmd_id, "ok": False, "error": f"ipc write failed: {exc}"}

        started = time.monotonic()
        deadline = started + max(0.0, timeout)
        try:
            while True:
                if out_path.exists():
                    parsed = self._read_ipc_reply(out_path)
                    if parsed is not None:
                        try:
                            out_path.unlink(missing_ok=True)
                            in_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                        with self.cond:
                            if self.sessions.get(role) is session:
                                clk = parsed.get("clock") or {}
                                clock = (clk.get("now"), clk.get("lo"), clk.get("hi"), clk.get("ce"))
                                session.last_seen = time.time()
                                self.touch(role, session.boot, clock)
                                tag = self.tag(role)
                                first = int(parsed.get("first", 0))
                                for index, (stamp, text) in enumerate(parsed.get("logs", ())):
                                    if text.startswith(SERVER_LINE):
                                        self.add_line("S", text[len(SERVER_LINE):], stamp, session, first + index)
                                    else:
                                        self.add_line(tag, text, stamp, session, first + index)
                                for res in parsed.get("results", ()):
                                    self.on_result(session, res)
                                if "state" in parsed:
                                    self.set_state(session, parsed["state"], state_seq=parsed.get("state_seq"))
                                self.cond.notify_all()
                                if cmd_id in self.results:
                                    return self.results.pop(cmd_id)
                            else:
                                # Never call self.touch() with an old boot after a newer Lua state connected.
                                for res in parsed.get("results", ()):
                                    raw_id = res.get("id")
                                    if isinstance(raw_id, str):
                                        rid = raw_id[len(SERVER_SIDE):] if raw_id.startswith(SERVER_SIDE) else raw_id
                                        if rid == cmd_id:
                                            reply = dict(res)
                                            reply["id"] = cmd_id
                                            return reply
                                return {"id": cmd_id, "ok": False, "error": f"{role} restarted before running this"}
                        return {"id": cmd_id, "ok": False, "error": f"ipc reply missing result for {cmd_id}"}
                with self.cond:
                    if cmd_id in self.results:
                        return self.results.pop(cmd_id)
                    if self.sessions.get(role) is not session:
                        return {"id": cmd_id, "ok": False, "error": f"{role} restarted before running this"}
                now_mono = time.monotonic()
                remaining = deadline - now_mono
                if remaining <= 0:
                    # Overwrite unread input with empty noop so Lua still advances ipc_seq cleanly.
                    if in_path.exists():
                        try:
                            tmp_path.write_bytes(KLEI_HEADER)
                            os.replace(tmp_path, in_path)
                        except OSError:
                            pass
                        with self.cond:
                            if self.sessions.get(role) is session and session.reported_ipc_seq > session.ipc_seq:
                                session.ipc_seq = session.reported_ipc_seq
                    current = self.sessions.get(role)
                    hint = "" if current is session else " (the instance restarted)"
                    return {"id": cmd_id, "ok": False, "timeout": True,
                            "error": f"no result from {role} within {timeout:g}s{hint}"}
                elapsed = now_mono - started
                step = 0.001 if elapsed < 0.08 else (0.005 if elapsed < 0.5 else 0.015)
                time.sleep(min(step, remaining))
        finally:
            with self.cond:
                self.waiters.discard(cmd_id)
                self.results.pop(cmd_id, None)

    # ---- tool side ------------------------------------------------------
    def eval(self, role: str, code: str, timeout: float, wait_for_instance: float) -> dict:
        cmd_id = uuid.uuid4().hex[:10]
        sent_id = cmd_id
        with self.cond:
            if role in ("server", "master") and self.hosting():
                role, sent_id = HOST, SERVER_SIDE + cmd_id
            role = self.resolve(role)
            connect_deadline = time.monotonic() + max(0.0, wait_for_instance)
            while True:
                session = self.sessions.get(role)
                if session is not None and session.alive():
                    break
                remaining_connect = connect_deadline - time.monotonic()
                if remaining_connect <= 0:
                    detail = "never connected" if session is None else f"silent for {time.time() - session.last_seen:.0f}s"
                    return {"id": cmd_id, "ok": False, "error": f"{role} is not connected to the daemon ({detail})",
                            "disconnected": True}
                self.cond.wait(min(remaining_connect, 0.2))
            self._probe_ipc(session)
            use_ipc = session.ipc_dir is not None and not self.queues[role]
            if not use_ipc:
                boot = session.boot
                self.waiters.add(cmd_id)
                try:
                    self.queues[role].append((sent_id, code))
                    self.cond.notify_all()
                    deadline = time.monotonic() + max(0.0, timeout)
                    while cmd_id not in self.results:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            try:
                                self.queues[role].remove((sent_id, code))
                            except ValueError:
                                pass
                            current = self.sessions.get(role)
                            hint = "" if current and current.boot == boot else " (the instance restarted)"
                            return {"id": cmd_id, "ok": False, "timeout": True,
                                    "error": f"no result from {role} within {timeout:g}s{hint}"}
                        self.cond.wait(min(remaining, 0.5))
                    return self.results.pop(cmd_id)
                finally:
                    self.waiters.discard(cmd_id)
                    self.results.pop(cmd_id, None)
        return self._eval_ipc(role, session, cmd_id, sent_id, code, timeout)

    def status(self) -> dict:
        with self.cond:
            sessions = {role: s.as_dict() for role, s in self.sessions.items()}
            if self.hosting():
                # the hosting client answers for the server: same instance, same state
                sessions.pop("server", None)
                host = self.sessions.get(HOST)
                if host is not None and host.state.get("mastersim"):
                    sessions["server"] = dict(host.as_dict(), role="server", hosted=True)
            return {
                "uptime": round(time.time() - self.started, 1),
                "sessions": sessions,
                "hosting": self.hosting(),
                "hosted": self.hosted(),
                "shard": self.shard(),
                "want": copy.deepcopy(self.want),
                "joined": self.joined(),
                "joined_roles": {role: self.joined(role) for role in self.sessions if kind(role) == "client"},
                "seq": self.seq,
                "marks": dict(self.marks),
                "queued": {role: len(q) for role, q in self.queues.items()},
            }

    def query_logs(self, since: int, grep: str | None, role: str | None, tail: int | None,
                   exclude: str | None, mark: str | None = None, settled: bool = False) -> dict:
        # Never force-drain pending lines here: `dstd logs -f` polls several times a
        # second and would otherwise collapse REORDER_WINDOW for the timeline file.
        self.drain(force=False)
        pattern = re.compile(grep) if grep else None
        ex_pattern = re.compile(exclude) if exclude else None
        with self.cond:
            if mark is not None:
                since = self.marks.get(mark, 0)
            tag = self.tag(self.resolve(role)) if role and (valid_role(role) or role in TOOL_ROLES) else None
            out = []
            for seq, ms, line_tag, text in self.lines:
                if seq <= since:
                    continue
                if tag and line_tag not in (tag, "="):
                    continue
                if pattern and not pattern.search(text):
                    continue
                if ex_pattern and ex_pattern.search(text):
                    continue
                out.append((seq, ms, line_tag, text))
            if not settled and since <= self.seq and self.pending:
                pending_ready = []
                for arrival, stamp, line_tag, text, session, serial in self.pending:
                    if session is not None:
                        stamp = min(stamp + (session.offset or 0.0), arrival * 1000.0)
                    pending_ready.append((stamp, line_tag, serial, text))
                pending_ready.sort(key=lambda item: item[:3])
                virt_seq = self.seq
                for ms, line_tag, _, text in pending_ready:
                    for part in text.rstrip().split("\n") or [""]:
                        virt_seq += 1
                        if tag and line_tag not in (tag, "="):
                            continue
                        if pattern and not pattern.search(part):
                            continue
                        if ex_pattern and ex_pattern.search(part):
                            continue
                        out.append((virt_seq, ms, line_tag, part))
            out.sort(key=lambda item: item[1])  # by stamp; late batches arrive out of order
            if tail is not None:
                out = out[-tail:] if tail > 0 else []
            return {"lines": out, "last": self.seq}


class BadRequest(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hub: Hub

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - stdlib signature
        return

    def reply(self, status: int, body: bytes = b"", content_type: str = "text/plain; charset=utf-8") -> None:
        # one write for headers and body: split writes meet Nagle + delayed ACK
        # and cost ~200 ms per round trip
        phrase = HTTPStatus(status).phrase
        head = (f"HTTP/1.1 {int(status)} {phrase}\r\nContent-Type: {content_type}\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode("latin-1")
        self.close_connection = True
        self.wfile.write(head + body)
        self.wfile.flush()
        if DEBUG:
            print(f"{time.time() % 1000:8.3f} reply {self.path.split('?')[0]} {int(status)} {len(body)}b", flush=True)

    def reply_json(self, value, status: int = 200) -> None:
        self.reply(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json")

    def body(self) -> bytes:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return b""
        try:
            length = int(raw_len)
        except ValueError:
            raise BadRequest(400, f"invalid Content-Length: {raw_len!r}")
        if length < 0:
            raise BadRequest(400, f"negative Content-Length: {length}")
        if length > MAX_BODY_BYTES:
            raise BadRequest(413, f"request body exceeds {MAX_BODY_BYTES} bytes")
        return self.rfile.read(length) if length else b""

    def do_GET(self) -> None:
        try:
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            hub = self.hub
            if url.path == "/health":
                self.reply(200, b"ok\n")
            elif url.path == "/status":
                self.reply_json(hub.status())
            elif url.path == "/logs":
                try:
                    since = int(query.get("since", 0))
                    tail = int(query["tail"]) if "tail" in query else None
                except ValueError as exc:
                    raise BadRequest(400, f"bad integer parameter: {exc}")
                settled = query.get("settled") in ("1", "true", "yes")
                try:
                    data = hub.query_logs(since, query.get("grep"), query.get("role"),
                                          tail, query.get("exclude"), mark=query.get("mark"),
                                          settled=settled)
                except re.error as exc:
                    raise BadRequest(400, f"invalid regex: {exc}")
                self.reply_json(data)
            else:
                self.reply(404, b"not found\n")
        except BadRequest as exc:
            self.reply_json({"ok": False, "error": exc.message}, exc.status)

    def do_POST(self) -> None:
        try:
            if DEBUG:
                print(f"{time.time() % 1000:8.3f} recv  {self.path.split('&now')[0]}", flush=True)
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            raw = self.body()
            hub = self.hub
            path = url.path
            if path.startswith("/g/"):
                role, boot = query.get("role", ""), query.get("boot", "")
                if not valid_role(role) or not boot:
                    self.reply(400, b"bad role/boot\n")
                    return
                try:
                    clock = tuple(float(query[key]) if key in query else None for key in ("now", "lo", "hi", "ce"))
                except ValueError as exc:
                    raise BadRequest(400, f"bad clock parameter: {exc}")
                v2 = query.get("v") == "2"  # replies start with the daemon clock and are always 200
                iseq = int(query["iseq"]) if query.get("iseq", "").isdigit() else None
                sseq = int(query["sseq"]) if query.get("sseq", "").isdigit() else None
                try:
                    payload = json.loads(raw.decode("utf-8", errors="replace"), strict=False) if raw else {}
                except json.JSONDecodeError as exc:
                    hub.note(f"BAD JSON from {role}: {exc}: {raw[:200]!r}")
                    self.reply(400, b"bad json\n")
                    return
                if path == "/g/poll":
                    command = hub.poll(role, boot, clock, payload, iseq=iseq, sseq=sseq)
                    work = command[0] + "\n" + command[1] if command is not None else ""
                    try:
                        if v2:
                            self.reply(200, (f"{now_ms():.1f}\n" + work).encode("utf-8"))
                        elif command is None:
                            self.reply(HTTPStatus.NO_CONTENT)
                        else:
                            self.reply(200, work.encode("utf-8"))
                    except OSError:
                        if command is not None:
                            hub.requeue(role, boot, command)
                elif path == "/g/push":
                    hub.push(role, boot, clock, payload, iseq=iseq)
                    self.reply(200, f"{now_ms():.1f}\n".encode("utf-8") if v2 else b"ok\n")
                else:
                    self.reply(404, b"not found\n")
                return
            text = raw.decode("utf-8", errors="replace")
            if path == "/eval":
                role = query.get("role", "client")
                if not valid_role(role) and role not in TOOL_ROLES:
                    self.reply_json({"ok": False, "error": f"unknown role {role}"}, 400)
                    return
                try:
                    timeout = float(query.get("timeout", 10))
                    connect = float(query.get("connect", 0))
                except ValueError as exc:
                    raise BadRequest(400, f"bad numeric parameter: {exc}")
                result = hub.eval(role, text, timeout, connect)
                self.reply_json(result)
            elif path == "/mark":
                self.reply_json({"seq": hub.mark(query.get("name") or text.strip() or "mark")})
            elif path == "/note":
                hub.note(text.strip())
                self.reply(200, b"ok\n")
            elif path == "/want":
                try:
                    patch = json.loads(text or "{}")
                except json.JSONDecodeError as exc:
                    raise BadRequest(400, f"invalid JSON: {exc}")
                if not isinstance(patch, dict):
                    raise BadRequest(400, "want body must be a JSON object")
                with hub.cond:
                    hosted = hub.hosting()
                    hub.want.update(patch)
                    for session in hub.sessions.values():
                        session.last_auto.clear()
                    for role, session in hub.sessions.items():
                        if kind(role) == "client" and session.alive():
                            hub.queues[role].append((f"auto:relay:{uuid.uuid4().hex[:6]}", hub.relay_code(role)))
                    host = hub.sessions.get(HOST)
                    if hub.hosting() and not hosted and host is not None and host.alive():
                        host.ready = False      # it needs the server's helpers as well now
                        host.prelude_error = None
                        hub.push_preludes(host)
                    snapshot = copy.deepcopy(hub.want)
                    hub.cond.notify_all()
                self.reply_json(snapshot)
            elif path == "/forget":
                with hub.cond:
                    role = query.get("role", "")
                    if hub.sessions.pop(role, None) is not None:
                        hub.add_line("=", f"{role} session dropped (process stopped)")
                    hub.cond.notify_all()
                self.reply(200, b"ok\n")
            elif path == "/prelude":
                with hub.cond:
                    for session in hub.sessions.values():
                        if session.alive():
                            session.ready = False
                            session.prelude_error = None
                            hub.push_preludes(session)
                    hub.cond.notify_all()
                self.reply(200, b"ok\n")
            else:
                self.reply(404, b"not found\n")
        except BadRequest as exc:
            self.reply_json({"ok": False, "error": exc.message}, exc.status)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def get_request(self):
        conn, addr = super().get_request()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(SOCKET_TIMEOUT)
        return conn, addr


def serve() -> None:
    hub = Hub()
    Handler.hub = hub
    server = Server(("127.0.0.1", config.CFG["daemon_port"]), Handler)
    hub.note(f"daemon up on {config.DAEMON_URL}")
    (config.RUN / "daemon.pid").write_text(str(os.getpid()))

    def on_sigterm(_signum, _frame) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, on_sigterm)

    def writer() -> None:
        while True:
            time.sleep(0.1)
            try:
                hub.drain()
            except Exception as exc:  # keep the timeline alive whatever happens
                print("timeline writer error:", exc, flush=True)

    threading.Thread(target=writer, daemon=True).start()
    print(f"dst-debugger daemon listening on {config.DAEMON_URL}; timeline: {config.TIMELINE}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for session in list(hub.sessions.values()):
            if session.ipc_dir is not None:
                hub._cleanup_ipc_dir(session.ipc_dir, session.ipc_tag)
        hub.drain(force=True)
        server.server_close()
