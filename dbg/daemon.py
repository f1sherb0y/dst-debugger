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

import ipaddress
import json
import os
import re
import socket
import threading
import time
import uuid
from collections import defaultdict, deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import config

POLL_HOLD = 3.5          # DST's curl aborts a response idle for ~5 s
STALE_AFTER = 9.0        # no poll/push for this long: instance is gone or loading
REORDER_WINDOW = 0.7     # hold lines this long so both roles interleave by stamp
RETRY_AUTOMATION = 6.0
OFFSET_WINDOW = 60.0     # clock bounds older than this are forgotten
STALE_WORLD_GRACE = 8.0
DIALOG_GRACE = 3.0
CONNECTING_SCREENS = ("ConnectingToGamePopup", "NetworkLoginPopup", "PopupDialogScreen")
ROLE_PATTERN = re.compile(r"^(server|client([2-9])?)$")   # client = first game client, client2.. = more
CHARACTERS = ("wilson", "willow", "wolfgang", "wendy", "wx78", "wickerbottom", "woodie", "wes")


def valid_role(role: str) -> bool:
    return bool(ROLE_PATTERN.match(role or ""))


def kind(role: str) -> str:
    """Which prelude and which automation a role gets."""
    return "server" if role == "server" else "client"


def client_index(role: str) -> int:
    return int(role[6:] or 1)


def client_address(target: dict, role: str) -> str:
    """Where a client connects. With per_client, every client has its own address,
    counted up from the first client's: the rig shapes each of them separately."""
    if not target.get("per_client"):
        return target["ip"]
    return str(ipaddress.ip_address(target["ip"]) + client_index(role) - 1)


def tag_of(role: str) -> str:
    """Timeline tag: S, C, C2, C3 .. ("=" marks the rig's own lines)."""
    return "S" if role == "server" else "C" + role[6:]
PRELUDES = ("prelude_common.lua", "prelude_{role}.lua", "trace.lua")  # pushed in order at hello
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
            "uptime": round(time.time() - self.first_seen, 1),
            "clock": {"offset": self.offset, "slack": self.slack, "resets": self.clock_resets, "epoch": self.clock_epoch,
                      "upper": len(self.upper), "lower": len(self.lower)},
        }


class Hub:
    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.queues: dict[str, deque] = defaultdict(deque)
        self.results: dict[str, dict] = {}
        self.sessions: dict[str, Session] = {}
        self.lines: deque = deque(maxlen=400_000)   # (seq, ms, tag, text)
        self.pending: list = []                     # (arrival, ms, tag, text, session, serial)
        self.seq = 0
        self.marks: dict[str, int] = {}
        # on_world: {name: lua} run in the client each time it enters a world
        self.want: dict = {"connect": None, "character": config.CFG["character"], "on_world": {}}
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
            # commands queued for the previous Lua state can never be answered
            for cmd_id, _ in self.queues[role]:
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

    def push_preludes(self, session: Session) -> None:
        """Caller holds the lock."""
        role = session.role
        for name in PRELUDES:
            name = name.format(role=kind(role))
            path = config.LUA / name
            if path.exists():
                self.queues[role].append((f"prelude:{session.boot}:{name}", path.read_text(encoding="utf-8")))

    def push_tags(self) -> None:
        """Tell the server which timeline tag belongs to which user id, so its
        trace lines can say whose they are. Caller holds the lock."""
        tags = {s.state["userid"]: tag_of(role) for role, s in self.sessions.items()
                if kind(role) == "client" and s.state.get("userid")}
        server = self.sessions.get("server")
        if not tags or server is None or not server.alive():
            return
        table = ", ".join(f"[{json.dumps(userid)}] = {json.dumps(tag)}" for userid, tag in sorted(tags.items()))
        self.queues["server"].append((f"auto:tags:{uuid.uuid4().hex[:6]}",
                                      f"dbg.player_tags = {{ {table} }} return true"))
        self.cond.notify_all()

    def set_state(self, session: Session, state: dict) -> None:
        """Caller holds the lock."""
        old = session.state
        if state == old:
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
        target = self.want.get("connect")
        server = self.sessions.get("server")
        server_up = (server is not None and server.alive() and server.ready
                     and server.state.get("phase") == "world")
        # In a world that is not the rig server's (it restarted, or the client was
        # elsewhere): go back to the menu, the branch below then reconnects.
        if target and phase == "world" and not self.joined(session.role):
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
                                              "local ok, text = dbg.dismiss() "
                                              "dbg.log('[dst-debugger] dismissed dialog: ' .. tostring(text)) return ok"))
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

    def joined(self, role: str = "client") -> bool:
        """That client is in the world the rig server is running. Caller holds the lock."""
        client, server = self.sessions.get(role), self.sessions.get("server")
        if client is None or server is None or not client.alive() or not server.alive():
            return False
        return (client.state.get("phase") == "world" and server.state.get("phase") == "world"
                and client.state.get("session") is not None
                and client.state.get("session") == server.state.get("session")
                and (server.state.get("players") or 0) >= 1)

    # ---- game side ------------------------------------------------------
    def poll(self, role: str, boot: str, clock: tuple, state: dict | None):
        deadline = time.time() + POLL_HOLD
        with self.cond:
            session = self.touch(role, boot, clock)
            if state:
                self.set_state(session, state)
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

    def push(self, role: str, boot: str, clock: tuple, payload: dict) -> None:
        with self.cond:
            session = self.touch(role, boot, clock)
            tag = tag_of(role)
            first = int(payload.get("first", 0))
            for index, (stamp, text) in enumerate(payload.get("logs", ())):
                self.add_line(tag, text, stamp, session, first + index)
            for result in payload.get("results", ()):
                self.on_result(session, result)
            if "state" in payload:
                self.set_state(session, payload["state"])
            self.automate(session)
            self.cond.notify_all()

    def on_result(self, session: Session, result: dict) -> None:
        """Caller holds the lock."""
        cmd_id = result.get("id", "")
        if cmd_id.startswith("prelude:"):
            name = cmd_id.rsplit(":", 1)[-1]
            if result.get("ok"):
                if name == PRELUDES[-1]:
                    session.ready = True
                    self.add_line("=", f"{session.role} ready")
                    if session.role == "server":
                        self.push_tags()      # a new server Lua state has forgotten them
            else:
                session.prelude_error = f"{name}: {result.get('error')}"
                self.add_line("=", f"PRELUDE ERROR {session.role} {name}: {result.get('error')}")
            return
        if cmd_id.startswith("auto:"):
            if not result.get("ok"):
                self.add_line("=", f"AUTOMATION ERROR {cmd_id}: {result.get('error')}")
            return
        self.results[cmd_id] = result

    # ---- tool side ------------------------------------------------------
    def eval(self, role: str, code: str, timeout: float, wait_for_instance: float) -> dict:
        cmd_id = uuid.uuid4().hex[:10]
        deadline = time.time() + timeout
        with self.cond:
            connect_deadline = time.time() + wait_for_instance
            while True:
                session = self.sessions.get(role)
                if session is not None and session.alive():
                    break
                if time.time() >= connect_deadline:
                    detail = "never connected" if session is None else f"silent for {time.time() - session.last_seen:.0f}s"
                    return {"id": cmd_id, "ok": False, "error": f"{role} is not connected to the daemon ({detail})",
                            "disconnected": True}
                self.cond.wait(0.2)
            boot = session.boot
            self.queues[role].append((cmd_id, code))
            self.cond.notify_all()
            while cmd_id not in self.results:
                remaining = deadline - time.time()
                if remaining <= 0:
                    try:
                        self.queues[role].remove((cmd_id, code))
                    except ValueError:
                        pass
                    current = self.sessions.get(role)
                    hint = "" if current and current.boot == boot else " (the instance restarted)"
                    return {"id": cmd_id, "ok": False, "timeout": True,
                            "error": f"no result from {role} within {timeout:g}s{hint}"}
                self.cond.wait(min(remaining, 0.5))
            return self.results.pop(cmd_id)

    def status(self) -> dict:
        with self.cond:
            return {
                "uptime": round(time.time() - self.started, 1),
                "sessions": {role: s.as_dict() for role, s in self.sessions.items()},
                "want": self.want,
                "joined": self.joined(),
                "joined_roles": {role: self.joined(role) for role in self.sessions if kind(role) == "client"},
                "seq": self.seq,
                "marks": self.marks,
                "queued": {role: len(q) for role, q in self.queues.items()},
            }

    def query_logs(self, since: int, grep: str | None, role: str | None, tail: int | None,
                   exclude: str | None) -> dict:
        self.drain(force=True)
        pattern = re.compile(grep) if grep else None
        ex_pattern = re.compile(exclude) if exclude else None
        tag = tag_of(role) if role and valid_role(role) else None
        with self.cond:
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
            out.sort(key=lambda item: item[1])  # by stamp; late batches arrive out of order
            if tail:
                out = out[-tail:]
            return {"lines": out, "last": self.seq}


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
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        hub = self.hub
        if url.path == "/health":
            self.reply(200, b"ok\n")
        elif url.path == "/status":
            self.reply_json(hub.status())
        elif url.path == "/logs":
            since = int(query.get("since", 0))
            if "mark" in query:
                since = hub.marks.get(query["mark"], 0)
            self.reply_json(hub.query_logs(since, query.get("grep"), query.get("role"),
                                           int(query["tail"]) if "tail" in query else None,
                                           query.get("exclude")))
        else:
            self.reply(404, b"not found\n")

    def do_POST(self) -> None:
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
            clock = tuple(float(query[key]) if key in query else None for key in ("now", "lo", "hi", "ce"))
            v2 = query.get("v") == "2"  # replies start with the daemon clock and are always 200
            try:
                payload = json.loads(raw.decode("utf-8", errors="replace"), strict=False) if raw else {}
            except json.JSONDecodeError as exc:
                hub.note(f"BAD JSON from {role}: {exc}: {raw[:200]!r}")
                self.reply(400, b"bad json\n")
                return
            if path == "/g/poll":
                command = hub.poll(role, boot, clock, payload)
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
                hub.push(role, boot, clock, payload)
                self.reply(200, f"{now_ms():.1f}\n".encode("utf-8") if v2 else b"ok\n")
            else:
                self.reply(404, b"not found\n")
            return
        text = raw.decode("utf-8", errors="replace")
        if path == "/eval":
            role = query.get("role", "client")
            if not valid_role(role):
                self.reply_json({"ok": False, "error": f"unknown role {role}"}, 400)
                return
            result = hub.eval(role, text, float(query.get("timeout", 10)), float(query.get("connect", 0)))
            self.reply_json(result)
        elif path == "/mark":
            self.reply_json({"seq": hub.mark(query.get("name") or text.strip() or "mark")})
        elif path == "/note":
            hub.note(text.strip())
            self.reply(200, b"ok\n")
        elif path == "/want":
            with hub.cond:
                hub.want.update(json.loads(text or "{}"))
                for session in hub.sessions.values():
                    session.last_auto.clear()
                hub.cond.notify_all()
            self.reply_json(hub.want)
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


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def get_request(self):
        conn, addr = super().get_request()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return conn, addr


def serve() -> None:
    hub = Hub()
    Handler.hub = hub
    server = Server(("127.0.0.1", config.CFG["daemon_port"]), Handler)
    hub.note(f"daemon up on {config.DAEMON_URL}")
    (config.RUN / "daemon.pid").write_text(str(os.getpid()))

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
        hub.drain(force=True)
        server.server_close()
