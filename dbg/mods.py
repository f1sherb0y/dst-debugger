"""The edit -> test loop for a mod under development.

    dst-debugger sync      validate + copy the mod into the directory the game loads
    dst-debugger hot       sync, then rebuild the mod's engine in the running client
    dst-debugger reload    sync, then reload the world (server rolls back to its last save)
    dst-debugger rejoin    sync, then restart only the client's Lua state
    dst-debugger watch     run `hot` whenever a file changes
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import config, rig
from .api import DebuggerError

MODINFO_CHECK = r"""
-- The game runs modinfo.lua in an almost empty environment: no ipairs, pairs,
-- tostring, string, table. `luac -p` cannot see that; this can.
local path, folder = arg[1], arg[2]
local env = { folder_name = folder, locale = "en", ChooseTranslationTable = function(t) return t[1] end }
local fn, err
if setfenv then                     -- Lua 5.1: loadfile takes no environment
    fn, err = loadfile(path)
    if fn then setfenv(fn, env) end
else
    fn, err = loadfile(path, "t", env)
end
if not fn then io.stderr:write(err, "\n") os.exit(1) end
local ok, err2 = pcall(fn)
if not ok then io.stderr:write(tostring(err2), "\n") os.exit(1) end
for _, key in ipairs({ "name", "description", "author", "version", "api_version" }) do
    if env[key] == nil and not (key == "api_version" and env.api_version_dst ~= nil) then
        io.stderr:write("modinfo.lua does not set " .. key, "\n") os.exit(1)
    end
end
"""


class SyncError(Exception):
    pass


def run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def _parse_rsync_changes(stdout: str) -> list[str]:
    changed = []
    for line in stdout.splitlines():
        flags, _, name = line.partition("|")
        if flags.startswith("*deleting") or (len(flags) > 1 and flags[1] == "f"):
            changed.append(name)
    return changed


def rsync_changes(sources: list[str], dest: Path, cwd: Path) -> list[str]:
    """rsync and return the files it created, updated or deleted (relative to dest)."""
    dest.mkdir(parents=True, exist_ok=True)
    # --checksum: Steam rewrites the cache with fresh mtimes when it validates an
    # item, which the default size+mtime check reports as changes
    result = run(["rsync", "-a", "--checksum", "--delete", "--out-format=%i|%n", *sources, str(dest) + "/"],
                 cwd=cwd)
    if result.returncode != 0:
        raise SyncError("rsync failed:\n" + result.stdout)
    return _parse_rsync_changes(result.stdout)


def deploy_drift(spec: dict) -> list[str]:
    """Files where spec['deploy'] differs from spec['dist'] (e.g. Steam validated a
    Workshop folder and overwrote part of it after the last sync)."""
    dist, deploy = spec.get("dist"), spec.get("deploy")
    if not dist or not deploy or not dist.is_dir() or not deploy.is_dir():
        return []
    result = run(["rsync", "-a", "--checksum", "--delete", "--dry-run", "--out-format=%i|%n",
                  str(dist) + "/", str(deploy) + "/"])
    if result.returncode != 0:
        return []
    return _parse_rsync_changes(result.stdout)


def validate(spec: dict, files: list[str]) -> None:
    repo = spec["repo"]
    luac = shutil.which("luac5.1") or "luac"
    lua_bin = shutil.which("lua5.1") or "lua"
    lua_files = [f for f in files if f.endswith(".lua") and (repo / f).exists()]
    if lua_files:
        result = run([luac, "-p", *lua_files], cwd=repo)
        if result.returncode != 0:
            raise SyncError("syntax error:\n" + result.stdout.strip())
    if "modinfo.lua" in files:
        with tempfile.NamedTemporaryFile("w", suffix=".lua", delete=False) as handle:
            handle.write(MODINFO_CHECK)
            checker = handle.name
        try:
            result = run([lua_bin, checker, str(repo / "modinfo.lua"), spec["modname"]])
        finally:
            os.unlink(checker)
        if result.returncode != 0:
            raise SyncError("modinfo.lua fails in the game's sandbox:\n" + result.stdout.strip())


def pending(spec: dict) -> list[str]:
    return rig.load_state().get("pending", {}).get(spec["name"], [])


def set_pending(spec: dict, files: list[str]) -> None:
    state = rig.load_state().get("pending", {})
    state[spec["name"]] = sorted(set(files))
    rig.save_state(pending=state)


def sync(spec: dict) -> list[str]:
    """Validate what changed in the repo and copy it to dist/ and to the game.
    Returns every file the running game has not loaded yet."""
    repo = spec["repo"]
    release = [p for p in spec["release"] if (repo / p).exists()]
    if not release:
        raise SyncError(f"none of the configured release paths exist in {repo}")
    preview = run(["rsync", "-a", "--checksum", "--delete", "--dry-run", "--out-format=%i|%n", *release,
                   str(spec["dist"]) + "/"], cwd=repo)
    if preview.returncode != 0:
        raise SyncError("rsync preview failed:\n" + preview.stdout)
    touched = [line.partition("|")[2] for line in preview.stdout.splitlines()
               if len(line) > 1 and line[1] == "f"]
    validate(spec, touched)
    rsync_changes(release, spec["dist"], repo)
    if not spec["deploy"].is_dir():
        raise SyncError(f"deploy directory does not exist: {spec['deploy']}")
    changed = rsync_changes([str(spec["dist"]) + "/"], spec["deploy"], repo)
    for target in rig.extra_mod_dirs(spec):      # the extra clients' copies
        rsync_changes([str(spec["dist"]) + "/"], target, repo)
    waiting = sorted(set(pending(spec)) | set(changed))
    set_pending(spec, waiting)
    return waiting


def is_hot(spec: dict, files: list[str]) -> bool:
    return all(any(f.startswith(prefix) for prefix in spec["hot"]) for f in files)


def toast(dbg, text: str) -> None:
    try:
        dbg.eval("client", f"return dbg.toast({json.dumps(text)})", timeout=2)
    except DebuggerError:
        pass


def on_world_code() -> list[str]:
    return list(rig.load_state().get("on_world", {}).values())


def client_roles(dbg, in_world: bool = True) -> list[str]:
    """Every connected game client (client, client2, ..), the first one first."""
    status = dbg.status()
    roles = [role for role, session in status["sessions"].items()
             if role.startswith("client") and session["alive"]
             and (not in_world or session["state"].get("phase") == "world")]
    return sorted(roles, key=lambda role: int(role[6:] or 1))


def hot_reload(dbg, spec: dict) -> tuple[bool, str]:
    """Rebuild the mod's engine in every client that runs it."""
    reload_code = spec.get("reload")
    if not reload_code:
        return False, "mod manifest has no 'reload' snippet; use `dst-debugger reload`"
    has_mod = f"return dbg.mod({json.dumps(spec['modname'])}) ~= nil"
    code = f"return dbg.modeval({json.dumps(spec['modname'])}, {json.dumps(reload_code)})"
    notes = []
    for role in client_roles(dbg) or ["client"]:
        if role != "client" and dbg.eval(role, has_mod, timeout=5).get("values") != [True]:
            continue
        result = dbg.eval(role, code, timeout=10)
        if not result.get("ok"):
            return False, f"{role}: {result.get('error')}"
        values = result.get("values", [])
        if not values or values[0] is not True:
            return False, f"{role}: {values[1] if len(values) > 1 else values}"
        for snippet in on_world_code():
            dbg.eval(role, snippet, timeout=5)
        notes.append(f"{role} {result.get('ms', '?')} ms")
    return True, ", ".join(notes) + " in game"


def wait_joined(dbg, old_boots: dict, timeout: float) -> bool:
    """Until every client that was in the world is back in it with a new Lua state."""
    if not old_boots:
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = dbg.status()
        back = 0
        for role, old_boot in old_boots.items():
            session = status["sessions"].get(role)
            if (session and session["ready"] and session["boot"] != old_boot
                    and status["joined_roles"].get(role)):
                back += 1
        if back == len(old_boots):
            return True
        time.sleep(0.2)
    return False


def wait_server_reloaded(dbg, old_boot: str | None, timeout: float) -> bool:
    """When no clients were in the world during reload, wait for the master shard to restart."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        session = dbg.session("server")
        if (session and session["alive"] and session["ready"]
                and session["state"].get("phase") == "world"
                and session["boot"] != old_boot):
            return True
        time.sleep(0.2)
    return False


def client_boots(dbg) -> dict:
    status = dbg.status()
    return {role: status["sessions"][role]["boot"] for role in client_roles(dbg)}


def client_boot(dbg) -> str | None:
    session = dbg.session("client")
    return session["boot"] if session else None


def world_reload(dbg, save: bool) -> tuple[bool, str]:
    boot = client_boots(dbg)
    master = dbg.session("server")
    master_boot = master["boot"] if master else None
    if save:
        dbg.call("master", "TheWorld:PushEvent('ms_save') return true", timeout=10)
        time.sleep(1.0)
    # (a hosting client is the server and has nobody to send the request to: it loads its slot again)
    # (the master's to ask, also with the players in the caves: it saves and rolls back every shard)
    dbg.call("master", "if TheNet:IsDedicated() then TheNet:SendWorldRollbackRequestToServer(0) else c_reset() end "
                       "return true", timeout=10)
    if boot:
        if not wait_joined(dbg, boot, 120):
            return False, "not every client came back within 120s"
        return True, f"world reloaded ({len(boot)} client(s) back)"
    if not wait_server_reloaded(dbg, master_boot, 120):
        return False, "server did not come back within 120s"
    return True, "world reloaded (no clients in world)"


def rejoin(dbg) -> tuple[bool, str]:
    boot = {"client": client_boot(dbg)}
    dbg.call("client", "return dbg.leave()", timeout=5)
    if not wait_joined(dbg, boot, 120):
        return False, "client did not come back within 120s"
    return True, "client rejoined"


def do_hot(dbg, spec: dict, auto: bool, force: bool, quiet: bool = False) -> int:
    t0 = time.time()
    try:
        waiting = sync(spec)
    except SyncError as exc:
        print(f"✗ {exc}", flush=True)
        toast(dbg, "dst-debugger: " + str(exc).splitlines()[0])
        return 1
    if not waiting and not force:
        if not quiet:
            print("nothing changed", flush=True)
        return 0
    label = ", ".join(waiting[:4]) + (f" (+{len(waiting) - 4} more)" if len(waiting) > 4 else "")
    if waiting and not is_hot(spec, waiting):
        cold = [f for f in waiting if not is_hot(spec, [f])]
        if not auto:
            print(f"✗ synced, but these need a world reload (`dst-debugger reload`): {', '.join(cold)}", flush=True)
            return 2
        ok, note = world_reload(dbg, save=False)
    else:
        ok, note = hot_reload(dbg, spec)
    took = time.time() - t0
    if ok:
        set_pending(spec, [])
        print(f"✓ {note} [{took:.2f}s] {label}", flush=True)
        toast(dbg, f"{spec['name']} reloaded ({took:.1f}s)")
        return 0
    print(f"✗ reload failed [{took:.2f}s] {label}\n{note}", flush=True)
    toast(dbg, "dst-debugger: reload FAILED - " + note.splitlines()[0][:80])
    return 1


def snapshot(spec: dict) -> dict[str, float]:
    stamps = {}
    for item in spec["release"]:
        path = spec["repo"] / item
        if path.is_file():
            stamps[item] = path.stat().st_mtime
        elif path.is_dir():
            for root, _, files in os.walk(path):
                for name in files:
                    full = os.path.join(root, name)
                    try:
                        stamps[full] = os.stat(full).st_mtime
                    except OSError:
                        pass
    return stamps


def register(sub, dbg) -> None:
    def add(name, fn, help_text):
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(fn=fn)
        p.add_argument("--mod", help=f"mod from the config (default: {config.default_mod() or 'none'})")
        return p

    def cmd_sync(args) -> int:
        spec = config.mod(args.mod)
        try:
            waiting = sync(spec)
        except SyncError as exc:
            print(f"✗ {exc}")
            return 1
        print(f"synced; not loaded by the game yet: {', '.join(waiting) if waiting else 'nothing'}")
        return 0

    def cmd_hot(args) -> int:
        return do_hot(dbg, config.mod(args.mod), auto=args.auto, force=args.force)

    def cmd_reload(args) -> int:
        spec = config.mod(args.mod)
        t0 = time.time()
        try:
            sync(spec)
        except SyncError as exc:
            print(f"✗ {exc}")
            return 1
        ok, note = world_reload(dbg, save=args.save)
        if ok:
            set_pending(spec, [])
        print(f"{'✓' if ok else '✗'} {note} [{time.time() - t0:.1f}s]")
        return 0 if ok else 1

    def cmd_rejoin(args) -> int:
        spec = config.mod(args.mod)
        t0 = time.time()
        try:
            sync(spec)
        except SyncError as exc:
            print(f"✗ {exc}")
            return 1
        ok, note = rejoin(dbg)
        if ok:
            set_pending(spec, [])
        print(f"{'✓' if ok else '✗'} {note} [{time.time() - t0:.1f}s]")
        return 0 if ok else 1

    def cmd_watch(args) -> int:
        spec = config.mod(args.mod)
        print(f"watching {spec['repo']} (ctrl-c to stop)", flush=True)
        do_hot(dbg, spec, auto=args.auto, force=False, quiet=True)
        seen = snapshot(spec)
        try:
            while True:
                time.sleep(0.25)
                current = snapshot(spec)
                if current == seen:
                    continue
                time.sleep(0.15)  # let a multi-file save settle
                seen = snapshot(spec)
                do_hot(dbg, spec, auto=args.auto, force=False)
        except KeyboardInterrupt:
            return 0

    def cmd_save(args) -> int:
        dbg.call("master", "TheWorld:PushEvent('ms_save') return true", timeout=10)
        print("save requested")
        return 0

    add("sync", cmd_sync, "validate the mod and copy it to where the game loads it")
    p = add("hot", cmd_hot, "sync + rebuild the mod engine in the running client (sub-second)")
    p.add_argument("--auto", action="store_true", help="fall back to a world reload when a file needs it")
    p.add_argument("--force", action="store_true", help="reload even when nothing changed")
    p = add("reload", cmd_reload, "sync + reload the world (rolls back to the last save)")
    p.add_argument("--save", action="store_true", help="save first, so the world state is kept")
    add("rejoin", cmd_rejoin, "sync + restart only the client's Lua state (leave and reconnect)")
    p = add("watch", cmd_watch, "hot reload on every file change")
    p.add_argument("--auto", action="store_true", help="world-reload when a changed file needs it")
    add("save", cmd_save, "save the world now (the state `dst-debugger reload` returns to)")
