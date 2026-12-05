"""dst-debugger command line."""
from __future__ import annotations

import argparse
import json
import re
import shlex
import signal
import sys
import time

from . import config, mods, rig
from .api import DaemonDown, Debugger, DebuggerError
from .config import CFG, PROFILES

dbg = Debugger()


def say(*parts) -> None:
    print(*parts, flush=True)


def warn(*parts) -> None:
    print(*parts, file=sys.stderr, flush=True)


class Timer:
    def __init__(self) -> None:
        self.t0 = time.time()

    def __str__(self) -> str:
        return f"{time.time() - self.t0:.1f}s"


def show_value(value, raw: bool = False) -> str:
    if raw and isinstance(value, str):
        return value
    text = json.dumps(value, ensure_ascii=False)
    if len(text) > 110:
        text = json.dumps(value, ensure_ascii=False, indent=1)
    return text


def print_result(result: dict, raw: bool = False, timing: bool = False) -> int:
    for line in result.get("out", ()):
        warn("| " + line)
    if not result.get("ok"):
        warn("error: " + str(result.get("error")))
        return 3 if result.get("disconnected") else 1
    for value in result.get("values", ()):
        say(show_value(value, raw))
    if timing:
        warn(f"({result.get('ms', '?')} ms in game)")
    return 0


def read_code(args) -> str:
    if getattr(args, "file", None):
        with open(args.file, encoding="utf-8") as handle:
            return handle.read()
    code = " ".join(args.code)
    if code == "-" or not code:
        return sys.stdin.read()
    return code


def role_of(text: str) -> str:
    """server | s | master | m | caves | v | client | c | client2 | c2 | 2 .. -> the role name. "server" is
    the shard the players are in; "master" and "caves" name one of the two whatever the players do."""
    text = str(text).strip().lower()
    if text in ("s", "server"):
        return "server"
    if text in ("m", "master"):
        return "master"
    if text in ("v", "caves"):
        return "caves"
    for prefix in ("client", "c", ""):
        rest = text[len(prefix):]
        if text.startswith(prefix) and (rest == "" and prefix or rest.isdigit()):
            index = int(rest or 1)
            if 1 <= index <= 9:
                return "client" if index == 1 else f"client{index}"
    raise argparse.ArgumentTypeError(f"unknown instance '{text}' (server, client, client2 .. or s, c, c2 ..)")


def index_of(role: str) -> int:
    return int(role[6:] or 1)


def session_order(role: str) -> tuple:
    return (0, ("server", "caves").index(role)) if role in ("server", "caves") else (1, index_of(role))


# ---- commands ---------------------------------------------------------------

def cmd_daemon(args) -> int:
    if args.action == "run":
        from . import daemon
        daemon.serve()
        return 0
    want = dbg.status()["want"] if dbg.alive() else None
    rig.daemon_stop()
    if args.action == "restart":
        time.sleep(0.3)
        rig.daemon_start(dbg)
        if want:
            dbg.want(**want)  # the desired state lives in the daemon's memory
        say("daemon restarted")
    return 0


def cmd_install(args) -> int:
    for line in rig.install() or ["already installed"]:
        say(line)
    return 0


def cmd_uninstall(args) -> int:
    for line in rig.uninstall() or ["nothing to remove"]:
        say(line)
    return 0


def cmd_eval(args) -> int:
    role = args.role
    result = dbg.eval(role, read_code(args), timeout=args.timeout, connect=args.connect)
    return print_result(result, raw=args.raw, timing=args.time)


def cmd_mod(args) -> int:
    """Lua inside the environment of the mod under test on the client (its globals and GLOBAL are visible)."""
    from .scenario import lua
    code = f"return dbg.modeval({lua(config.mod()['modname'])}, {lua(read_code(args))})"
    result = dbg.eval(args.role, code, timeout=args.timeout, connect=0)
    return print_result(result, raw=args.raw, timing=args.time)


def cmd_wait(args) -> int:
    met, elapsed, value = dbg.wait(args.role, " ".join(args.expr), timeout=args.timeout)
    if met:
        say(f"ok after {elapsed:.2f}s" + (f": {show_value(value)}" if value is not True else ""))
        return 0
    warn(f"timeout after {elapsed:.2f}s")
    return 2


def print_lines(lines) -> None:
    from .daemon import fmt_stamp
    out = [f"{fmt_stamp(ms)} {tag} {text}" for _, ms, tag, text in lines]
    if out:
        say("\n".join(out))


def cmd_logs(args) -> int:
    tail = args.n
    since = args.since or 0
    if tail is None and not args.since and not args.mark and not args.all:
        tail = 40
    data = dbg.logs(since=since, mark=args.mark, grep=args.grep, role=args.role, tail=tail,
                    exclude=args.exclude, settled=args.follow)
    print_lines(data["lines"])
    last = data["last"]
    if not args.follow:
        return 0
    try:
        while True:
            time.sleep(0.25)
            data = dbg.logs(since=last, grep=args.grep, role=args.role, exclude=args.exclude, settled=True)
            print_lines(data["lines"])
            last = data["last"]
    except KeyboardInterrupt:
        return 0


def cmd_mark(args) -> int:
    say(dbg.mark(args.name))
    return 0


def session_line(role: str, session: dict | None) -> str:
    if session is None:
        return f"{role:7} bridge: never connected"
    state = session["state"]
    if not session["alive"]:
        return f"{role:7} bridge: silent for {session['age']:.0f}s (last phase {state.get('phase')})"
    if state.get("phase") == "error" or state.get("stuck_on_crash"):
        # once the engine has flagged a Lua error it aborts every script call
        return (f"{role:7} CRASHED: the game is on its error screen (see `dst-debugger shot`); "
                f"restart it with `dst-debugger {role} restart`")
    keys = ("phase", "screen", "players", "paused", "day", "predict", "prefab", "stuck", "input")
    brief = " ".join(f"{k}={state[k]}" for k in keys if state.get(k) is not None)
    slack = (session.get("clock") or {}).get("slack")
    if slack is not None:
        brief += f" clock=±{slack / 2:.0f}ms"   # how well this instance's stamps are placed on the timeline
    extra = "" if session["ready"] else "  [prelude not ready]"
    if state.get("crashes"):
        extra += f"  [recovered from {state['crashes']} crash(es); last: {state.get('crash')}]"
    if state.get("kernel") != rig.kernel_version():
        extra += "  [old kernel: run `dst-debugger kernel`]"
    if session.get("prelude_error"):
        extra = "  PRELUDE ERROR: " + session["prelude_error"]
    return f"{role:7} {brief}{extra}"


def cmd_status(args) -> int:
    versions = rig.versions()
    say(f"daemon  {'up' if dbg.alive() else 'DOWN'}   tmux session: {rig.SESSION}")
    say(f"server  process: {'running' if rig.server_running() else 'stopped'}"
        + ("   caves: running" if rig.caves_running() else "") + f"   build {versions['server']}")
    pids = rig.client_pids()
    running = "running" if pids else "stopped"
    if len(pids) > 1:
        running = f"{len(pids)} running ({', '.join('client' + (str(i) if i > 1 else '') for i in sorted(pids))})"
    say(f"client  process: {running}   build {versions['client']}"
        + ("   !! build mismatch" if versions["client"] != versions["server"] else ""))
    if rig.netns_exists():
        say(f"net     {net_summary(sorted(pids) or [1])}   relay: {'up' if rig.relay_running() else 'DOWN'}")
    else:
        say("net     no namespace")
    if not dbg.alive():
        return 0
    status = dbg.status()
    roles = set(status["sessions"]) | {"server", "client"}
    for role in sorted(roles, key=session_order):
        say(session_line(role, status["sessions"].get(role)))
    target = status["want"].get("connect")
    host = status["want"].get("host")
    say(f"joined  {'yes' if status['joined'] else 'no'}"
        + (("   (host mode: the client is the server)" if status.get("hosting")
            else "   (host mode with caves: two servers the game started, the client is their client)") if host else "")
        + ("   (in the caves: `server` means the caves' shard, `master` the forest's)"
           if status.get("shard") == "caves" else ""))
    say(f"want    " + (f"host={host.get('name')!r}" if host
                       else f"connect={target['ip'] + ':' + str(target['port']) if target else 'no'}")
        + f" character={status['want'].get('character')}")
    for mod_name in config.mod_names():
        drifted = mods.deploy_drift(config.mod(mod_name))
        if drifted:
            say(f"mod     {mod_name}  !! deploy differs from dist ({len(drifted)} file(s); Steam overwrite?) "
                f"— run `dst-debugger hot` or `reload`")
    if args.json:
        say(json.dumps(status, indent=1, ensure_ascii=False))
    return 0


def parse_profile(words: list[str]) -> tuple[str, float, float, float]:
    if len(words) == 1 and words[0] in PROFILES:
        return (words[0], *PROFILES[words[0]])
    try:
        numbers = [float(w) for w in words]
    except ValueError:
        raise SystemExit(f"unknown profile '{' '.join(words)}'; profiles: {', '.join(PROFILES)} "
                         f"or <delay_ms> [jitter_ms] [loss_pct]")
    numbers += [0.0] * (3 - len(numbers))
    return ("custom", *numbers[:3])


NET_WHO = re.compile(r"^(?:c|client)([1-9]?)$")


def parse_net(words: list[str]) -> list[tuple[list[int] | None, tuple[str, float, float, float]]]:
    """`[who ..] <profile | delay [jitter] [loss]>`, any number of times; who is
    c, c2, client3 .. (none, or `all`: every client). -> [(indexes or None, profile)]"""
    groups, who, spec = [], None, []

    def close() -> None:
        if spec:
            groups.append((who, parse_profile(spec)))
        elif who is not None:
            raise SystemExit(f"no profile given for client {', '.join(map(str, who))}")

    for word in words:
        match = NET_WHO.match(word.lower())
        if match and who is not None and not spec:      # `c2 c3 poor`: one profile for both
            who.append(int(match.group(1) or 1))
        elif match or word.lower() == "all":
            close()
            who, spec = ([int(match.group(1) or 1)] if match else None), []
        else:
            spec.append(word)
    close()
    return groups


def role_name(index: int) -> str:
    return "client" if index == 1 else f"client{index}"


def describe(profile: dict) -> str:
    return f"delay {profile['delay']:g}ms jitter {profile['jitter']:g}ms loss {profile['loss']:g}%"


def net_summary(indexes: list[int]) -> str:
    """One profile when these clients share it, else each client's."""
    profiles = rig.net_profiles()
    first = profiles[indexes[0]]
    if all(profiles[index] == first for index in indexes):
        return f"{first['name']}: {describe(first)}"
    return "   ".join(f"{role_name(index)}={profiles[index]['name']}"
                      + (f"({profiles[index]['delay']:g}/{profiles[index]['jitter']:g}/{profiles[index]['loss']:g})"
                         if profiles[index]["name"] == "custom" else "") for index in indexes)


def cmd_net(args) -> int:
    if not args.profile:
        profiles = rig.net_profiles()
        running = sorted(rig.client_pids()) or [1]
        for index in running:
            ping = ""
            try:
                if dbg.alive() and dbg.phase(role_name(index)) == "world":
                    ping = f"   measured ping {dbg.call(role_name(index), 'return TheNet:GetPing()', timeout=3)[0]}ms"
            except (DebuggerError, IndexError):
                pass
            say(f"{role_name(index):8} {profiles[index]['name']:7} {describe(profiles[index])}"
                f"   address {rig.client_ip(index)}{ping}")
        rest = [index for index in profiles if index not in running]
        if rest:
            say(f"clients not running: {net_summary(rest)}")
        if not rig.netns_exists():
            say("(no namespace yet: applied by `dst-debugger up`)")
        say("profiles: " + "  ".join(f"{k}={v[0]}/{v[1]}/{v[2]}" for k, v in PROFILES.items())
            + "   (one-way delay ms / jitter ms / loss %)")
        return 0
    for who, (name, delay, jitter, loss) in parse_net(args.profile):
        text = rig.net_set(delay, jitter, loss, name, who)
        line = f"net {' '.join(role_name(index) for index in who) if who else 'all clients'} {name}: {text}"
        say(line)
        if dbg.alive():
            dbg.note(line)
    restart_relay()
    return 0


def restart_relay() -> None:
    """Start the relay if it is not the current one. A restart cuts every
    connection: the clients are sent to the menu at once, where the daemon
    reconnects them, instead of waiting for the game to notice."""
    if not rig.relay_start() or not dbg.alive():
        return
    for role in mods.client_roles(dbg):
        try:
            dbg.eval(role, "return dbg.leave()", timeout=3)
        except DebuggerError:
            pass
        say(f"relay restarted: {role} reconnects")


def wait_for(what: str, check, timeout: float, timer: Timer, refused=None) -> bool:
    """`refused`: asked now and then; a text it returns is why this will not come true, and ends the wait."""
    deadline = time.time() + timeout
    asked = 0.0
    while time.time() < deadline:
        if check():
            return True
        if refused is not None and time.time() - asked > 2:
            asked = time.time()
            why = refused()
            if why:
                warn(f"!! {what}: {why} ({timer})")
                return False
        time.sleep(0.25)
    warn(f"!! {what} not reached after {timeout:.0f}s ({timer})")
    return False


def host_refusal(since: int):
    """What the game answered a hosting attempt with, when it was a dialog or permanent refusal instead of a world."""
    transient = ("not loaded", "not up yet", "being loaded", "being started already", "child server process")

    def look():
        rows = dbg.logs(
            since=since,
            grep=r"\[dst-debugger\] (hosting slot|dismissed dialog: |cannot host: )",
            role="client",
        )["lines"]
        texts = [row[-1] if isinstance(row, (list, tuple)) else str(row) for row in rows]
        for text in reversed(texts):
            if "hosting slot" in text:
                break
            if "cannot host: " in text:
                why = text.split("cannot host: ", 1)[1]
                if not any(part in why for part in transient):
                    return f"cannot host: {why}"
        hosting_idx = max((i for i, text in enumerate(texts) if "hosting slot" in text), default=None)
        if hosting_idx is None:
            return None
        for text in texts[hosting_idx + 1:]:
            if "dismissed dialog: " in text:
                said = text.split("dismissed dialog: ", 1)[1]
                hint = ""
                try:
                    if dbg.client("return TheNet:IsOnlineMode()") is False:
                        hint = (" The game client is offline (its log says why, often `Account Failed: E_INVALID_TOKEN` "
                                "after many hours up): `dst-debugger client restart`, then again.")
                except (DebuggerError, DaemonDown):
                    pass
                return f"the game answered with a dialog, not a world: {said!r}.{hint}"
        return None
    return look


def _session_ready(status: dict, role: str) -> bool:
    session = (status.get("sessions") or {}).get(role)
    return bool(session and session.get("alive") and session.get("ready"))


def _role_world_ready(role: str) -> bool:
    status = dbg.status()
    session = (status.get("sessions") or {}).get(role)
    return bool(session and session.get("alive") and session.get("ready")
                and (session.get("state") or {}).get("phase") == "world")


def _client_joined_ready() -> bool:
    status = dbg.status()
    return bool(status.get("joined")) and _session_ready(status, "client")


def on_world() -> dict:
    """Lua the client runs whenever it enters a world: per-mod dev setup."""
    state = rig.load_state()
    snippets = {}
    if state.get("debug", True):
        for name, spec in CFG["mods"].items():
            if spec.get("dev_init"):
                snippets[name] = (f"return dbg.mod({json.dumps(spec['modname'])}) ~= nil and "
                                  f"dbg.modeval({json.dumps(spec['modname'])}, {json.dumps(spec['dev_init'])})")
    rig.save_state(on_world=snippets)
    return snippets


def cmd_debug(args) -> int:
    if args.state:
        rig.save_state(debug=args.state == "on")
    snippets = on_world()
    dbg.want(on_world=snippets)
    enabled = rig.load_state().get("debug", True)
    if args.state:
        for name, spec in CFG["mods"].items():
            code = spec.get("dev_init" if enabled else "dev_reset")
            if code:
                for role in mods.client_roles(dbg):
                    dbg.eval(role, f"return dbg.mod({json.dumps(spec['modname'])}) ~= nil and "
                                   f"dbg.modeval({json.dumps(spec['modname'])}, {json.dumps(code)})", timeout=5)
    say(f"mod debug output: {'on' if enabled else 'off'}")
    return 0


def target() -> dict:
    # per_client: client N connects to the Nth address from here (rig.client_ip)
    return {"ip": CFG["ns_ip"], "port": CFG["expose_port"], "per_client": True}


def hosting() -> bool:
    """The rig is in host mode: the first client hosts its own world and is the server too."""
    return bool(dbg.alive() and dbg.status().get("hosting"))


def leave_unsaved(why: str) -> int:
    dbg.want(connect=None, host=None, shard=None)
    dbg.eval("client", "DoRestart(false) return true", timeout=5)      # out, and without saving
    warn(f"✗ host mode touched what is not its own: {why}. The client left without saving. "
         f"Look at those slots before hosting again.")
    return 1


def up_host(args, timer: Timer) -> int:
    """Host mode: no dedicated server of the rig's and no shaped link. The first client hosts a world as a
    player does from "Host Game". Without caves it is the server itself. With caves (`--caves`) the game
    starts two servers for the world and the client joins them: it is a client there, the rig's kernel
    runs in those two servers as well, and the character is taken down into the caves."""
    if not config.CLIENT_DIR.is_dir():
        warn(f"✗ the game is not at {config.CLIENT_DIR}: name its library as steam_library in debugger.toml")
        return 1
    if rig.shard_pids():
        warn("✗ the rig's dedicated server is running: `dstd down` first")
        return 1
    if rig.daemon_start(dbg):
        say(f"daemon up ({timer})")
    for index in sorted(rig.client_pids()):
        if index > 1:               # a hosted world has no relay for further clients to come through
            rig.client_stop(index)
            dbg.forget(f"client{index}")
            say(f"client{index}: stopped")
    caves = bool(getattr(args, "caves", False))
    name = CFG["host_world"] + (" caves" if caves else "")
    several = rig.host_slots(name)
    if len(several) > 1:
        warn(f"✗ {len(several)} save slots are named {name!r} ({', '.join(folder.name for folder in several)}): "
             f"there is to be one. Remove the spare ones first.")
        return 1
    expected_slot = rig.slot_number(several[0]) if several else None
    # Never silently kick a player out of their own hosted/joined world without saving.
    try:
        st = dbg.status()
        client = (st.get("sessions") or {}).get("client")
        if client and client.get("alive") and (client.get("state") or {}).get("phase") == "world":
            current_name = dbg.client(
                "return (rawget(_G, 'ShardGameIndex') ~= nil and ShardGameIndex:GetServerData() "
                "and ShardGameIndex:GetServerData().name) or TheNet:GetServerName() or ''")
            rig_names = {name, CFG["host_world"], CFG["host_world"] + " caves", CFG["cluster"], "dst-debugger"}
            if current_name and current_name not in rig_names:
                warn(f"✗ client is currently in a user world ({current_name!r}); "
                     f"save and leave it manually before running `up --host`.")
                return 1
    except (DebuggerError, DaemonDown):
        pass
    marks = rig.save_slot_marks()       # the player's own worlds, to see afterwards that none was touched
    refused = host_refusal(dbg.logs(tail=1)["last"])
    # An attempt before that the game answered with a dialog has left its two screens up (the list of worlds
    # and the one that starts a world), and with them up nothing is asked of the game again. Back to the menu,
    # as "Back" twice does; nothing was started and nothing is written.
    try:
        left = dbg.client("""
            if rawget(_G, "TheWorld") ~= nil or not IsInFrontEnd() then return 0 end
            local popped = 0
            for _ = 1, 4 do
                local name = TheFrontEnd:GetActiveScreen() and TheFrontEnd:GetActiveScreen().name
                if name ~= "ServerCreationScreen" and name ~= "ServerSlotScreen"
                  and name ~= "PlaystyleSelectScreen" then break end
                TheFrontEnd:PopScreen()
                popped = popped + 1
            end
            return popped""")
        if left:
            say(f"the menu had {left} screen(s) of an earlier hosting attempt up: closed")
    except (DebuggerError, DaemonDown):
        pass
    if caves:
        for line in rig.host_stubs(name):
            say("install:", line)
    dbg.want(connect=None, shard="caves" if caves else None, host={"name": name, "caves": caves},
             character=args.character or CFG["character"], on_world=on_world())
    if rig.client_start():
        say("game client launching through Steam ...")
    say("the client will host its own world (a new one is generated the first time)"
        + (", with caves: the game starts two servers for it" if caves else ""))
    if not caves:
        # the first time includes generating the world
        if not wait_for("client hosting its world", _client_joined_ready,
                        args.timeout + 300, timer, refused):
            if refused():
                dbg.want(host=None)     # not asked again and again: the answer will be the same
            session = dbg.session("client")
            warn("   client: " + (session_line("client", session)))
            warn("   look at: dstd logs --grep 'cannot host|auto-host'   and   dstd shot")
            return 1
        slot = dbg.client("return ShardGameIndex:GetSlot()")
        loaded = dbg.client("return ShardGameIndex:GetServerData().name")
        loaded_slot = slot if isinstance(slot, int) else None
        mismatch, touched = rig.verify_hosted_slot(marks, loaded_slot, expected_slot)
        if loaded != name or mismatch or touched:
            return leave_unsaved(f"the world loaded is {loaded!r} in slot {slot}"
                                 + (f" ({mismatch})" if mismatch else "")
                                 + ("; changed settings files: " + ", ".join(touched) if touched else ""))
        say(f"client is hosting slot {slot} ({timer}); no other save slot was touched")
        return 0

    def in_world() -> bool:
        session = dbg.session("client")
        state = session["state"] if session and session["alive"] else {}
        return bool(session and session["ready"] and state.get("phase") == "world" and not state.get("mastersim"))

    def servers_ready() -> bool:
        status = dbg.status()
        sessions = status.get("sessions") or {}
        return all(
            (s := sessions.get(role)) is not None and s.get("alive") and s.get("ready")
            and (s.get("state") or {}).get("phase") == "world"
            for role in ("server", "caves")
        )

    for attempt in (1, 2):
        # the first time includes generating two worlds
        if not wait_for("client in the world it hosts", in_world, args.timeout + 600, timer, refused):
            if refused():
                dbg.want(host=None)
            warn("   client: " + (session_line("client", dbg.session("client"))))
            warn("   look at: dstd logs --grep 'cannot host|auto-host'   and   dstd shot")
            return 1
        loaded = dbg.client("return TheNet:GetServerName()")
        folder = rig.host_slot(name)
        slot = rig.slot_number(folder) if folder is not None else None
        mismatch, touched = rig.verify_hosted_slot(marks, slot, expected_slot)
        if loaded != name or folder is None or mismatch or touched:
            return leave_unsaved(f"the world joined is {loaded!r}, the slot named {name!r} is "
                                 f"{folder.name if folder else 'not there'}"
                                 + (f" ({mismatch})" if mismatch else "")
                                 + ("; changed settings files: " + ", ".join(touched) if touched else ""))
        if wait_for("the two servers of the hosted world", servers_ready, 45, timer):
            break
        if attempt == 2:
            warn("✗ the servers the game started for the hosted world did not load the rig's kernel "
                 f"(customcommands.lua in {folder.name}/Master and /Caves)")
            return 1
        # a world made just now: its folders did not exist when the kernel's stubs were to be written
        for line in rig.host_stubs(name):
            say("install:", line)
        say("the hosted world's servers run without the rig's kernel: leaving and hosting it again ...")
        dbg.call("client", "return dbg.leave()", timeout=5)
        wait_for("client back at the menu", lambda: dbg.phase("client") == "frontend", 60, timer)
        expected_slot = slot
    if not wait_for("client in the caves", _client_joined_ready,
                    args.timeout + 120, timer):
        warn("   client: " + (session_line("client", dbg.session("client"))))
        return 1
    say(f"client is in the caves of the world it hosts, slot {slot} ({timer}); no other save slot was touched")
    return 0


def cmd_up(args) -> int:
    timer = Timer()
    for line in rig.install():
        say("install:", line)
    if getattr(args, "host", False):
        return up_host(args, timer)
    versions = rig.versions()
    for name, root, app in (("game", config.CLIENT_DIR, config.GAME_APP),
                            ("dedicated server", config.SERVER_DIR, config.SERVER_APP)):
        if not root.is_dir():
            warn(f"✗ the {name} is not at {root}: Steam's own list of libraries does not have app {app}. "
                 f"Name the library that holds it as steam_library in debugger.toml (or STEAM_LIBRARY).")
            return 1
    if versions["client"] != versions["server"]:
        warn(f"!! build mismatch: client {versions['client']} vs server {versions['server']}; "
             f"the client will not be able to join")
    if rig.daemon_start(dbg):
        say(f"daemon up ({timer})")
    if args.profile:
        for who, (name, delay, jitter, loss) in parse_net(args.profile):
            rig.net_set(delay, jitter, loss, name, who)
    else:
        rig.net_apply()             # the profiles of last time
    wanted = set(rig.client_pids()) | set(range(1, max(getattr(args, "clients", 0) or 1, 1) + 1))
    say(f"net {net_summary(sorted(wanted))}")
    restart_relay()
    if not rig.server_running():
        rig.server_start()
        say("server starting ...")
    if not wait_for("server world", lambda: _role_world_ready("server"),
                    args.timeout, timer):
        warn(f"   look at: tmux attach -t {rig.SESSION}   or   {config.server_log()}")
        return 1
    say(f"server ready ({timer})")
    caves = bool(getattr(args, "caves", False))
    if not caves and not rig.caves_running():
        if rig.clear_shard_savelocations():
            say("cleared stale caves savelocation marker(s) on rig master")
    if caves:
        if not rig.caves_running():
            rig.caves_start()
            say("caves starting (their world is generated the first time) ...")
        if not wait_for("caves world", lambda: _role_world_ready("caves"),
                        args.timeout + 300, timer):
            warn(f"   look at: tmux attach -t {rig.SESSION}   or   {config.caves_log()}")
            return 1
        say(f"caves ready ({timer})")
    if args.no_client:
        dbg.want(connect=None, host=None, shard="caves" if caves else None)
        return 0
    dbg.want(connect=target(), host=None, shard="caves" if caves else None,
             character=args.character or CFG["character"], on_world=on_world())
    if rig.client_start():
        say("game client launching through Steam ...")
    if not wait_for("client in world", _client_joined_ready,
                    args.timeout + 120, timer):
        session = dbg.session("client")
        warn("   client: " + (session_line("client", session)))
        return 1
    say(f"client in {'the caves' if caves else 'world'} ({timer})")
    if getattr(args, "clients", 0) > 1:
        args.count, args.no_mods = args.clients, False
        return cmd_clients(args)
    return 0


def cmd_down(args) -> int:
    stopped_extra = False
    for index in sorted(rig.client_pids()):
        if index > 1:               # the extra clients have nothing to do without the server
            rig.client_stop(index)
            dbg.forget(f"client{index}")
            say(f"client{index}: stopped")
            stopped_extra = True
    if stopped_extra:
        for _ in range(30):
            if all(index == 1 for index in rig.client_pids()):
                break
            time.sleep(0.1)
    try:
        rig.layout()                # the first client gets its own window size back
    except (SystemExit, OSError):
        pass
    if dbg.alive():
        status = dbg.status()
        hosted = bool(status.get("hosting"))
        if status.get("hosted") and not hosted and not args.nosave:
            # a hosted world with caves: its two servers save (the master tells the caves), then the
            # client leaves and the game stops them
            try:
                dbg.call("master", "TheWorld:PushEvent('ms_save') return true", timeout=10)
                time.sleep(3.0)
                say("hosted world: saved")
            except DebuggerError as error:
                warn(f"hosted world: not saved ({error})")
        dbg.want(connect=None, host=None, shard=None)
        if rig.client_running() and not args.keep_world:
            # a hosting client is the server: leaving saves its world unless told otherwise
            save = "true" if hosted and not args.nosave else "false"
            result = dbg.eval("client", f"if InGamePlay() then DoRestart({save}) return 'left' end return 'menu'", timeout=5)
            say("client:", (result.get("values") or [result.get("error")])[0])
            time.sleep(1.0)
    if args.quit_client:
        rig.client_stop()
        dbg.forget("client")
        say("client: killed")
    say("server:", rig.server_stop(dbg, save=not args.nosave))
    if rig.server_window_pid():     # the console window is the rig's: it goes when the rig does
        say("server window:", rig.server_window_hide())
    rig.net_down()
    rig.daemon_stop()
    if rig.tmux_has():
        rig.sh(f"tmux kill-session -t {shlex.quote('=' + rig.SESSION)}", check=False)
    say("down")
    return 0


def cmd_connect(args) -> int:
    dbg.want(connect=target(), host=None, character=args.character or CFG["character"])
    say(f"clients will connect to {CFG['ns_ip']}:{CFG['expose_port']} (client2 to {rig.client_ip(2)}, ..)")
    return 0


def cmd_disconnect(args) -> int:
    dbg.want(connect=None)
    return print_result(dbg.eval("client", "if InGamePlay() then DoRestart(false) return 'leaving' end return 'not in a world'"))


def cmd_kernel(args) -> int:
    """Replace the running kernels in place (no restart) and refresh the stubs."""
    rig.install()
    status = dbg.status()
    if status.get("hosted") and not status.get("hosting"):
        host_want = (status.get("want") or {}).get("host") or {}
        if host_want.get("name"):
            for line in rig.host_stubs(host_want["name"]):
                say("install:", line)
    sessions = status.get("sessions") or {}
    roles = [role for role, s in sorted(sessions.items()) if s.get("alive") and not s.get("hosted")]
    if not roles:
        say("no connected instances")
    for role in roles:
        # Route the Master shard explicitly via "master" so Hub.resolve("server")
        # never redirects it to "caves" when want.shard == "caves".
        target_role = "master" if role == "server" else role
        result = dbg.eval(target_role, rig.kernel_loader(role), timeout=5)
        say(f"{role:7} " + str((result.get("values") or [result.get("error")])[0]))
    time.sleep(0.3)
    dbg.push_preludes()
    return 0


def cmd_predict(args) -> int:
    """Lag compensation (movement prediction) for this session."""
    if args.state:
        dbg.call("client", f"return dbg.predict({'true' if args.state == 'on' else 'false'})")
        time.sleep(0.3)
    enabled = dbg.client("return ThePlayer ~= nil and ThePlayer.components.locomotor ~= nil")
    say(f"lag compensation: {'on' if enabled else 'off'}")
    return 0


def cmd_prelude(args) -> int:
    dbg.push_preludes()
    time.sleep(0.5)
    status = dbg.status()
    for role, session in status["sessions"].items():
        say(session_line(role, session))
    return 0


def cmd_server(args) -> int:
    if args.action == "restart":
        # (with the caves when the players were down there)
        args.caves = bool(dbg.alive() and dbg.status().get("shard") == "caves")
        say(rig.server_stop(dbg, save=not args.nosave))
        # the client's world is gone: send it to the menu now, so it is ready
        # to connect when the server is, instead of sitting on "disconnected"
        try:
            if dbg.phase("client") == "world":
                dbg.eval("client", "return dbg.leave()", timeout=3)
        except DebuggerError:
            pass
        args.profile, args.no_client, args.character, args.timeout = [], False, None, 180
        return cmd_up(args)
    if args.action == "start":
        rig.install()
        rig.daemon_start(dbg)
        rig.server_start()
    elif args.action == "stop":
        say(rig.server_stop(dbg, save=not args.nosave))
    elif args.action == "kill":
        rig.server_kill()
        dbg.forget("server")
        dbg.forget("caves")
    elif args.action == "send":
        rig.server_send(" ".join(args.text))
    elif args.action == "log":
        sys.stdout.write(rig.tail_file(config.server_log(), args.n))
    elif args.action == "mods":
        return server_mods(args.text)
    elif args.action == "show":
        say(rig.server_window_show())
    elif args.action == "hide":
        say(rig.server_window_hide())
    return 0


def server_mods(words: list[str]) -> int:
    """server mods [list] | on <modname> [option=value ...] | off <modname>

    Options starting with "_" are the rig's: source=<folder> for a mod that is not in the Steam library's
    Workshop folder (given as `source=...`), _server_only=true for a mod that runs on the server only but
    asks every client to have it."""
    if words and words[0] in ("on", "off"):
        if len(words) < 2:
            raise SystemExit("server mods on|off <modname, e.g. workshop-1234567890>")
        options = {}
        for word in words[2:]:
            key, _, text = word.partition("=")
            try:
                options[key] = json.loads(text)
            except ValueError:
                options[key] = text
        rig.server_mods_switch(words[1], words[0] == "on", options)
        rig.install_server_mods()
        say(f"{words[1]} {'on' if words[0] == 'on' else 'off'}; takes effect with `dst-debugger server restart`")
    for name, spec in sorted(rig.server_mods().items()):
        options = " ".join(f"{k}={v}" for k, v in sorted(spec["options"].items()))
        say(f"{name}  {spec['source']}  {options}{'  (server only)' if spec['server_only'] else ''}".rstrip())
    if not rig.server_mods():
        say("no server mods")
    return 0


def extra_client(args) -> int:
    """start | stop | kill | restart | log for client2 and up."""
    role, index = args.client, index_of(args.client)
    if args.action == "log":
        log = rig.extra_user_dir(index).parent / "client_log.txt"
        sys.stdout.write(rig.tail_file(log, args.n))
        return 0
    if args.action in ("stop", "kill", "restart"):
        rig.client_stop(index)
        dbg.forget(role)
        for _ in range(100):
            if not rig.client_running(index):
                break
            time.sleep(0.1)
        say(f"{role} stopped")
    if args.action in ("start", "restart"):
        started = rig.extra_client_start(index, mods=not args.no_mods)
        say(f"{role} launching" if started else f"{role} already running")
    return 0


def cmd_layout(args) -> int:
    for line in rig.layout(args.monitor) or ["one client window: nothing to arrange"]:
        say(line)
    return 0


def cmd_clients(args) -> int:
    """Bring the number of running clients to <count> and wait until they are in the world."""
    running = rig.client_pids()
    if args.count is None:
        say("running: " + (", ".join(f"client{i if i > 1 else ''}" for i in sorted(running)) or "none"))
        return 0
    if args.count < 1 or args.count > 9:
        raise SystemExit("1 to 9 clients")
    timer = Timer()
    for index in sorted(running):
        if index > args.count:
            rig.client_stop(index)
            dbg.forget(f"client{index}")
            say(f"client{index} stopped")
    if 1 not in running:
        raise SystemExit("the first client is not running (`dst-debugger up`)")
    roles = []
    for index in range(2, args.count + 1):
        roles.append(f"client{index}")
        if rig.extra_client_start(index, mods=not args.no_mods):
            say(f"client{index} launching ...")
            time.sleep(2.0)   # two starting at once fight over the same prefix files
    if not roles or not dbg.status()["want"].get("connect"):
        rig.layout()
        return 0

    def all_in() -> bool:
        status = dbg.status()
        return all(status["joined_roles"].get(role) and status["sessions"][role]["ready"] for role in roles)

    if not wait_for(f"{len(roles)} more client(s) in world", all_in, args.timeout, timer):
        for role in roles:
            warn("   " + session_line(role, dbg.session(role)))
        return 1
    say(f"{args.count} clients in world ({timer})")
    rig.layout()
    return 0


def cmd_client(args) -> int:
    if index_of(args.client) > 1:
        return extra_client(args)
    if args.action == "restart":
        timer = Timer()
        rig.client_stop()
        dbg.forget("client")
        for _ in range(100):
            if not rig.client_running():
                break
            time.sleep(0.1)
        time.sleep(1.0)
        rig.install()
        rig.client_start()
        say("game client relaunching ...")
        want = dbg.status().get("want") or {}
        if not want.get("connect") and not want.get("host"):
            return 0
        if not wait_for("client in world", _client_joined_ready,
                        240, timer):
            return 1
        say(f"client in world ({timer})")
    elif args.action == "start":
        rig.install()
        say("launching" if rig.client_start() else "already running")
    elif args.action == "stop":
        result = dbg.eval("client", "RequestShutdown() return 'quitting'", timeout=5) if dbg.alive() else {}
        if not result.get("ok"):
            rig.client_stop()
            dbg.forget("client")
            say("killed")
        else:
            say("quitting")
    elif args.action == "kill":
        rig.client_stop()
        dbg.forget("client")
    elif args.action == "log":
        sys.stdout.write(rig.tail_file(config.client_log(), args.n))
    return 0


def cmd_shot(args) -> int:
    path = rig.screenshot(width=args.width, index=index_of(args.client))
    say(path)
    if dbg.alive() and not args.quiet:
        result = dbg.eval(args.client, "return dbg.ui()", timeout=3)
        if result.get("ok") and result.get("values"):
            say("ui: " + show_value(result["values"][0]))
    return 0


def cmd_ui(args) -> int:
    return print_result(dbg.eval(args.client, "return dbg.ui()", timeout=5))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dst-debugger", description="DST mod test rig")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, fn, help_text, aliases=()):
        p = sub.add_parser(name, help=help_text, aliases=list(aliases))
        p.set_defaults(fn=fn)
        return p

    p = add("up", cmd_up, "start everything: daemon, shaped net, server, game client")
    p.add_argument("profile", nargs="*", help="network profile or <delay> [jitter] [loss], per client as in `net` "
                                              "(default: as it was last time)")
    p.add_argument("--no-client", action="store_true", help="do not launch or connect the game client")
    p.add_argument("--caves", action="store_true",
                   help="with the caves: a second shard is started and the players are taken down there "
                        "(`up` without it brings them back to the forest)")
    p.add_argument("--host", action="store_true",
                   help="host mode: no dedicated server; the client hosts a world of its own (with --caves: one with caves) "
                        "and is the server itself")
    p.add_argument("--character", help="character to pick in the lobby")
    p.add_argument("--clients", type=int, default=0, help="how many game clients to run (default 1)")
    p.add_argument("--timeout", type=float, default=180)

    p = add("down", cmd_down, "save and stop the server, remove the netns, stop the daemon")
    p.add_argument("--nosave", action="store_true")
    p.add_argument("--quit-client", action="store_true", help="also close the game client")
    p.add_argument("--keep-world", action="store_true", help=argparse.SUPPRESS)

    p = add("status", cmd_status, "what is running and what state it is in", aliases=["st"])
    p.add_argument("--json", action="store_true")

    shortcuts = [("eval", None, ()), ("c", "client", ("c1",)), ("s", "server", ())]
    shortcuts += [(f"c{index}", f"client{index}", ()) for index in range(2, 10)]
    for name, role, aliases in shortcuts:
        p = add(name, cmd_eval, "run Lua in an instance" if role is None else f"run Lua in the {role}",
                aliases=aliases)
        if role is None:
            p.add_argument("role", type=role_of, help="server, client, client2 .. (or s, c, c2 ..)")
        else:
            p.set_defaults(role=role)
        p.add_argument("code", nargs="*", help="Lua (an expression or statements); '-' reads stdin")
        p.add_argument("-f", "--file", help="read the Lua from a file")
        p.add_argument("-t", "--timeout", type=float, default=10)
        p.add_argument("--connect", type=float, default=0, help="wait this long for the instance to appear")
        p.add_argument("--raw", action="store_true", help="print strings without JSON quoting")
        p.add_argument("--time", action="store_true")

    p = add("m", cmd_mod, "run Lua inside the environment of the mod under test on the client (its globals and GLOBAL are visible)",
            aliases=["mod"])
    p.set_defaults(role="client")
    p.add_argument("code", nargs="*", help="Lua; '-' reads stdin")
    p.add_argument("-f", "--file", help="read the Lua from a file")
    p.add_argument("-t", "--timeout", type=float, default=10)
    p.add_argument("--raw", action="store_true", help="print strings without JSON quoting")
    p.add_argument("--time", action="store_true")

    p = add("wait", cmd_wait, "block until a Lua expression is truthy (checked every tick in game)")
    p.add_argument("role", type=role_of)
    p.add_argument("expr", nargs="+")
    p.add_argument("-t", "--timeout", type=float, default=30)

    p = add("logs", cmd_logs, "merged client+server timeline (millisecond stamps)", aliases=["log"])
    p.add_argument("-n", type=int, help="last N lines (default 40)")
    p.add_argument("-a", "--all", action="store_true")
    p.add_argument("--since", type=int, help="lines after this sequence number")
    p.add_argument("-m", "--mark", help="lines after `dst-debugger mark NAME`")
    p.add_argument("-g", "--grep", help="keep lines matching this regex")
    p.add_argument("-x", "--exclude", help="drop lines matching this regex")
    p.add_argument("-r", "--role", type=role_of, help="only this instance (server, client, c2 ..)")
    p.add_argument("-f", "--follow", action="store_true")

    p = add("mark", cmd_mark, "drop a named marker into the timeline")
    p.add_argument("name")

    p = add("shot", cmd_shot, "screenshot of the game window (works while it is covered); prints the path")
    p.add_argument("-w", "--width", type=int, default=1280)
    p.add_argument("-q", "--quiet", action="store_true", help="skip the textual UI summary")
    p.add_argument("-c", "--client", type=role_of, default="client", help="which client (2, c2, client2 ..)")
    p = add("ui", cmd_ui, "what a client shows, as text: screen stack and visible strings")
    p.add_argument("-c", "--client", type=role_of, default="client", help="which client (2, c2, client2 ..)")

    p = add("net", cmd_net, "show or set the network between the clients and the server (no reconnect needed)")
    p.add_argument("profile", nargs="*", help="[c|c2|.. ..] <profile | delay_ms [jitter_ms] [loss_pct]>, repeatable: "
                                              "`net poor` (everyone), `net c2 poor`, `net c good c2 150 40 1 c3 awful`")

    p = add("connect", cmd_connect, "make the client join the rig server (and keep it joined)")
    p.add_argument("--character")
    p = add("debug", cmd_debug, "turn the mods' own debug output on or off (persists)")
    p.add_argument("state", nargs="?", choices=["on", "off"])
    add("disconnect", cmd_disconnect, "send the client back to the main menu")
    p = add("predict", cmd_predict, "show or switch lag compensation (movement prediction) on the client")
    p.add_argument("state", nargs="?", choices=["on", "off"])
    add("kernel", cmd_kernel, "load the current lua/kernel.lua into the running instances, no restart")
    add("prelude", cmd_prelude, "re-push lua/prelude_*.lua into the running instances")
    add("install", cmd_install, "write the bootstrap stubs and the test cluster config")
    add("uninstall", cmd_uninstall, "remove the bootstrap stubs")
    p = add("daemon", cmd_daemon, "run the daemon in the foreground, or restart/stop the background one")
    p.add_argument("action", nargs="?", default="run", choices=["run", "restart", "stop"])

    p = add("server", cmd_server, "dedicated server control")
    p.add_argument("action", choices=["start", "stop", "kill", "restart", "send", "log", "mods", "show", "hide"],
                   help="show / hide: the server's console in a terminal window (it follows the server's log)")
    p.add_argument("text", nargs="*")
    p.add_argument("--nosave", action="store_true")
    p.add_argument("-n", type=int, default=40)

    p = add("client", cmd_client, "game client control")
    p.add_argument("action", choices=["start", "stop", "kill", "restart", "log"])
    p.add_argument("-n", type=int, default=40)
    p.add_argument("-c", "--client", type=role_of, default="client",
                   help="which client (2, c2, client2 ..); the first one is the default")
    p.add_argument("--no-mods", action="store_true", help="start an extra client without client mods")

    p = add("layout", cmd_layout, "make the client windows equal in size and put them side by side")
    p.add_argument("monitor", nargs="?", help="monitor to use (xrandr name, e.g. DP-1); default: the primary, "
                                              "or the one chosen last time")

    p = add("clients", cmd_clients, "run this many game clients (1 = only the one Steam starts)")
    p.add_argument("count", type=int, nargs="?")
    p.add_argument("--no-mods", action="store_true", help="extra clients run without client mods")
    p.add_argument("--timeout", type=float, default=180)
    return parser


def main(argv: list[str] | None = None) -> int:
    from . import mods, scenario
    parser = build_parser()
    sub = parser._subparsers._group_actions[0]  # noqa: SLF001 - one shared subparser set
    mods.register(sub, dbg)
    scenario.register(sub, dbg)
    args = parser.parse_args(argv)
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)   # `dst-debugger logs | head` ends quietly
    try:
        return args.fn(args) or 0
    except DaemonDown as exc:
        warn(str(exc))
        return 4
    except DebuggerError as exc:
        warn("error: " + str(exc))
        return 1
    except KeyboardInterrupt:
        return 130
