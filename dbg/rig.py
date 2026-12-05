"""Processes the rig is made of: the shaped network namespace, the UDP relay,
the dedicated server (tmux), the daemon (tmux) and the game client (Steam)."""
from __future__ import annotations

import collections
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config
from .config import CFG

NETNS = CFG["netns"]
VETH_HOST, VETH_NS = "veth-dstq-host", "veth-dstq-ns"
SESSION = CFG["tmux_session"]
# Processes are matched by exact process name (comm, 15 chars) or by an anchored
# command line. A loose `pkill -f` also hits every shell and tmux server whose
# command line merely mentions the pattern.
SERVER_COMM = "dontstarve_dedi"
CLIENT_COMM = "dontstarve_stea"
RELAY_PID = config.RUN / "relay.pid"
DAEMON_PID = config.RUN / "daemon.pid"
BOOT_BEGIN = "-- >>> dst-debugger bootstrap (managed by `dst-debugger install`; `dst-debugger uninstall` removes it) >>>"
BOOT_END = "-- <<< dst-debugger bootstrap <<<"


def sh(cmd: str, check: bool = True, quiet: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, shell=True, check=check, text=True,
                          stdout=subprocess.PIPE if quiet else None,
                          stderr=subprocess.STDOUT if quiet else None)


def ok(cmd: str) -> bool:
    return sh(cmd, check=False).returncode == 0


def out(cmd: str) -> str:
    return sh(cmd, check=False).stdout or ""


def tail_file(path: Path, n: int) -> str:
    """Last `n` lines of a text file, read in Python without spawning a shell."""
    if n <= 0:
        return ""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            return "".join(collections.deque(handle, maxlen=n))
    except OSError:
        return ""


def load_state() -> dict:
    try:
        return json.loads(config.STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(**values) -> dict:
    state = load_state()
    state.update(values)
    config.RUN.mkdir(exist_ok=True)
    config.STATE_FILE.write_text(json.dumps(state, indent=1))
    return state


# ---- bootstrap stubs and cluster config -------------------------------------

def kernel_version() -> str:
    import hashlib
    return hashlib.sha1((config.LUA / "kernel.lua").read_bytes()).hexdigest()[:8]


def kernel_loader(role: str) -> str:
    """Lua that loads the kernel and returns its result. The game's io.open only
    accepts paths inside its own data tree, so the source travels inline."""
    kernel = (config.LUA / "kernel.lua").read_text(encoding="utf-8")
    level = 0
    while f"]{'=' * level}]" in kernel:
        level += 1
    eq = "=" * level
    return (f'local fn, err = loadstring([{eq}[\n{kernel}]{eq}], "@dst-debugger/kernel.lua")\n'
            f'if fn == nil then error("kernel does not compile: " .. tostring(err), 0) end\n'
            f'return fn({{ role = "{role}", url = "{config.DAEMON_URL}", version = "{kernel_version()}" }})\n')


def stub(role: str, proton: bool) -> str:
    """customcommands.lua runs on every Lua start, in both instances."""
    return f"""{BOOT_BEGIN}
do
    local ok, err = pcall(function()
{kernel_loader(role)}
    end)
    if not ok then print("[dst-debugger] kernel failed: " .. tostring(err)) end
end
{BOOT_END}
"""


def strip_stub(text: str) -> str:
    if BOOT_BEGIN not in text:
        return text
    head, _, rest = text.partition(BOOT_BEGIN)
    _, _, tail = rest.partition(BOOT_END)
    return (head.rstrip("\n") + "\n" + tail.lstrip("\n")).strip("\n") + ("\n" if (head + tail).strip() else "")


def write_stub(path: Path, role: str, proton: bool) -> bool:
    existing = path.read_text() if path.exists() else ""
    wanted = strip_stub(existing) + stub(role, proton)
    if wanted == existing:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(wanted)
    return True


def remove_stub(path: Path) -> bool:
    if not path.exists():
        return False
    text = path.read_text()
    if BOOT_BEGIN not in text:
        return False
    rest = strip_stub(text)
    if rest.strip():
        path.write_text(rest)
    else:
        path.unlink()
    return True


def stub_paths() -> dict[str, Path | None]:
    user_dir = config.client_user_dir()
    paths = {
        "client": user_dir / "customcommands.lua" if user_dir else None,
        "server": config.SHARD_DIR / "customcommands.lua",
        "caves": config.CAVES_DIR / "customcommands.lua",
    }
    for index in extra_clients_prepared():
        paths[f"client{index}"] = extra_user_dir(index) / "customcommands.lua"
    return paths


def host_stub_paths() -> list[Path]:
    """The stubs in the save slots of the rig's own hosted worlds (host_stubs), for `uninstall`."""
    user_dir = config.client_user_dir()
    found = []
    for path in sorted(user_dir.glob("Cluster_*/*/customcommands.lua")) if user_dir else ():
        if BOOT_BEGIN in path.read_text(errors="replace"):
            found.append(path)
    return found


# The cluster is always one of two shards (the forest, "Master", and the caves); the caves' process is
# only started when asked for (`up --caves`). A master whose caves are not running is the forest alone:
# its sinkholes say that the world below is not there.
SHARD_SECTION = """[SHARD]
shard_enabled = true
bind_ip = 127.0.0.1
master_ip = 127.0.0.1
master_port = {port}
cluster_key = dst-debugger
"""
CAVES_ID = "2"          # the caves' id as a world to migrate to (the master's is always "1")


def set_ini_section(text: str, section: str) -> str:
    """`text` with the ini section that `section` begins with replaced by it (or added)."""
    name = section.split("\n", 1)[0].strip()
    kept, skipping = [], False
    for line in text.splitlines():
        if line.strip().startswith("["):
            skipping = line.strip() == name
        if not skipping:
            kept.append(line)
    return "\n".join(kept).rstrip("\n") + "\n\n" + section


def write_if_changed(path: Path, text: str) -> None:
    if not path.exists() or path.read_text() != text:
        path.write_text(text)


def write_cluster() -> None:
    cluster, shard, caves = config.CLUSTER_DIR, config.SHARD_DIR, config.CAVES_DIR
    shard.mkdir(parents=True, exist_ok=True)
    caves.mkdir(parents=True, exist_ok=True)
    ini = cluster / "cluster.ini"
    if not ini.exists():
        ini.write_text("""[GAMEPLAY]
game_mode = survival
max_players = 6
pvp = false
pause_when_empty = true

[NETWORK]
cluster_name = dst-debugger
cluster_description = Local mod test rig
offline_cluster = true
lan_only_cluster = true
cluster_password =

[MISC]
console_enabled = true
""")
    write_if_changed(ini, set_ini_section(ini.read_text(), SHARD_SECTION.format(port=CFG["shard_port"])))
    write_if_changed(shard / "server.ini", f"""[NETWORK]
server_port = {CFG['server_port']}

[SHARD]
is_master = true
name = Master
id = 1

[ACCOUNT]
encode_user_path = true
""")
    write_if_changed(caves / "server.ini", f"""[NETWORK]
server_port = {CFG['caves_port']}

[SHARD]
is_master = false
name = Caves
id = {CAVES_ID}

[STEAM]
master_server_port = 27017
authentication_port = 8767

[ACCOUNT]
encode_user_path = true
""")
    for folder, preset in ((shard, "SURVIVAL_TOGETHER"), (caves, "DST_CAVE")):
        override = folder / "worldgenoverride.lua"
        if not override.exists():
            override.write_text(f"""return {{
    override_enabled = true,
    worldgen_preset = "{preset}",
    settings_preset = "{preset}",
    overrides = {{}},
}}
""")
    write_modoverrides()
    admins = cluster / "adminlist.txt"
    if not admins.exists():
        admins.write_text("\n".join(CFG["admins"]) + "\n")


# ---- mods on the rig's server ---------------------------------------------

SERVER_MODS_STATE = config.RUN / "server_mods.json"
SERVER_MODS_DIR = config.SERVER_DIR / "mods"
CLIENT_MODS_DIR = config.CLIENT_DIR / "mods"
SERVER_MOD_MARK = ".dst-debugger"      # in a mod folder the rig copied, so it may remove it again


def _validate_mod_dir_name(name: str, what: str = "server mod") -> str:
    if not name or "/" in name or "\\" in name or name in (".", "..") or ".." in name:
        raise SystemExit(f"{what} '{name}': must be a plain folder name")
    return name


def _server_mod_install_entry(name: str) -> tuple[str, dict]:
    """Install metadata from debugger.toml's [server_mod_install], by game name or its local_name alias."""
    installs = CFG.get("server_mod_install", {})
    if name in installs:
        entry = installs[name] or {}
        local_name = entry.get("local_name")
        if local_name:
            _validate_mod_dir_name(str(local_name), f"server_mod_install.{name}.local_name")
            if str(local_name).startswith("workshop-"):
                raise SystemExit(f"server_mod_install.{name}.local_name '{local_name}': must not start with 'workshop-'")
            return str(local_name), entry
        return name, entry
    for entry in installs.values():
        if entry and entry.get("local_name") == name:
            return name, entry
    return name, {}


def _normalize_server_mod(name: str, raw_options: dict | None) -> dict:
    _validate_mod_dir_name(name)
    options = dict(raw_options or {})
    _, install = _server_mod_install_entry(name)
    source = options.pop("source", None) or install.get("source")
    if source:
        source = config.path_of(str(source).format(steam_library=config.STEAM_LIBRARY), config.ROOT)
    elif name.startswith("workshop-"):
        source = config.STEAMAPPS / "workshop" / "content" / "322330" / name[len("workshop-"):]
    else:
        raise SystemExit(f"server mod '{name}': not a Workshop mod, give its folder as \"source\"")
    # options whose name starts with "_" are the rig's own, not the mod's
    flags = {key: options.pop(key) for key in [k for k in options if k.startswith("_")]}
    server_only = bool(flags["_server_only"]) if "_server_only" in flags else bool(install.get("server_only"))
    return {"source": source, "options": options, "server_only": server_only}


def server_mods() -> dict[str, dict]:
    """modname -> {"source": Path, "options": {...}}: debugger.toml's
    server_mods, then what `server mods on|off` switched."""
    wanted = {name: dict(options or {}) for name, options in CFG.get("server_mods", {}).items()}
    try:
        state = json.loads(SERVER_MODS_STATE.read_text())
    except (OSError, ValueError):
        state = {}
    for name, options in state.items():
        if options is None:
            wanted.pop(name, None)
        else:
            wanted[name] = dict(options)
    return {name: _normalize_server_mod(name, options) for name, options in wanted.items()}


def server_mods_switch(name: str, on: bool, options: dict | None = None) -> None:
    _validate_mod_dir_name(name)
    resolved_name, install = _server_mod_install_entry(name)
    try:
        state = json.loads(SERVER_MODS_STATE.read_text())
    except (OSError, ValueError):
        state = {}
    if on:
        spec = dict(options or {})
        if "source" not in spec and install.get("source"):
            spec["source"] = install["source"]
        if "_server_only" not in spec and install.get("server_only"):
            spec["_server_only"] = True
        state[resolved_name] = spec
    else:
        state[resolved_name] = None
        if resolved_name != name:
            state[name] = None
    SERVER_MODS_STATE.parent.mkdir(parents=True, exist_ok=True)
    SERVER_MODS_STATE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")


def server_mods_named(wanted) -> dict:
    """{modname: options} as the rig keeps it, from what a scenario or `run --mods` names: mods by the game's
    own name (`workshop-<id>`, the key of modoverrides.lua) with their configuration options. How a mod is
    installed is the rig's business (`server_mod_install` in the configuration)."""
    if not isinstance(wanted, dict):
        wanted = {name: {} for name in wanted}
    found = {}
    for name, options in wanted.items():
        if not re.fullmatch(r"workshop-\d+", name):
            raise SystemExit(f"server mod '{name}': name it as the game does, workshop-<id>")
        resolved_name, install = _server_mod_install_entry(name)
        spec = dict(options or {})
        if install.get("source"):
            spec["source"] = install["source"]
        if install.get("server_only"):
            spec["_server_only"] = True
        found[resolved_name] = spec
    return found


def server_mods_set(wanted: dict) -> bool:
    """Exactly these mods on the server from its next start (everything else off). False: it is so already."""
    current = server_mods()
    desired = {name: _normalize_server_mod(name, options) for name, options in wanted.items()}
    if current == desired:
        return False
    # Seed tombstones from debugger.toml as well as currently enabled mods so switching from {} to
    # {"workshop-222": {}} never silently re-enables mods configured in debugger.toml.
    tombstones = set(CFG.get("server_mods", {})) | set(current)
    state = {name: None for name in tombstones}
    state.update({name: dict(options or {}) for name, options in wanted.items()})
    SERVER_MODS_STATE.parent.mkdir(parents=True, exist_ok=True)
    SERVER_MODS_STATE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    install_server_mods()
    return True


def lua_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return json.dumps(str(value), ensure_ascii=False)


def write_modoverrides() -> None:
    """The shard's modoverrides.lua, from server_mods (the rig owns this file)."""
    lines = ["-- written by dst-debugger from server_mods (debugger.toml, run/server_mods.json)", "return {"]
    for name, spec in sorted(server_mods().items()):
        options = "".join(f" [{lua_value(k)}] = {lua_value(v)}," for k, v in sorted(spec["options"].items()))
        lines.append(f"    [{lua_value(name)}] = {{ enabled = true, configuration_options = {{{options} }} }},")
    lines.append("}")
    for shard in (config.SHARD_DIR, config.CAVES_DIR):      # every shard of a cluster runs the same mods
        shard.mkdir(parents=True, exist_ok=True)
        (shard / "modoverrides.lua").write_text("\n".join(lines) + "\n")


def copy_mod(source: Path, target: Path, server_only: bool = False) -> None:
    if not (source / "modinfo.lua").is_file():
        raise SystemExit(f"{source}: no modinfo.lua (subscribe to the mod in Steam first)")
    target.mkdir(parents=True, exist_ok=True)
    sh(f"rsync -a --checksum --delete --exclude {SERVER_MOD_MARK} "
       f"{shlex.quote(str(source) + '/')} {shlex.quote(str(target) + '/')}")
    (target / SERVER_MOD_MARK).write_text("copied by dst-debugger; removed when the mod is switched off\n")
    if server_only:
        # A mod whose code runs on the server only but which says every client must have it: the server's
        # copy says it need not, so that a client that is not subscribed to it can join the offline server.
        # Nothing else of the mod is touched.
        modinfo_path = target / "modinfo.lua"
        if modinfo_path.is_symlink():
            content = modinfo_path.read_text(encoding="utf-8")
            modinfo_path.unlink()
            modinfo_path.write_text(content, encoding="utf-8")
        with modinfo_path.open("a", encoding="utf-8") as modinfo:
            modinfo.write("\n-- dst-debugger (_server_only): clients of the rig need not have this mod\n"
                          "all_clients_require_mod = false\nclient_only_mod = false\n")


def _prune_marked_mods(directory: Path, keep_names: set[str]) -> None:
    if not directory.is_dir():
        return
    for entry in directory.iterdir():
        if entry.is_dir() and (entry / SERVER_MOD_MARK).exists() and entry.name not in keep_names:
            shutil.rmtree(entry)


def install_server_mods() -> list[str]:
    """Copy the server mods where the dedicated server (and clients, when needed)
    load mods from, remove copies of mods switched off, and write modoverrides.lua."""
    mods = server_mods()
    _prune_marked_mods(SERVER_MODS_DIR, set(mods))
    # Client 1 loads non-workshop local mods from its own mods/ folder (unsubscribed workshop-*
    # folders are hidden by Steam, so local_name / plain folder names are copied here).
    client_local_mods = {
        name for name, spec in mods.items()
        if not spec["server_only"] and not name.startswith("workshop-")
    }
    _prune_marked_mods(CLIENT_MODS_DIR, client_local_mods)
    extra_workshop_ids = {
        name[len("workshop-"):] for name, spec in mods.items()
        if not spec["server_only"] and name.startswith("workshop-")
    }
    for index in extra_clients_prepared():
        _prune_marked_mods(emu_game_dir(index) / "mods", client_local_mods)
        _prune_marked_mods(emu_game_dir(index) / "bin64" / "steam_settings" / "mods", extra_workshop_ids)

    for name, spec in mods.items():
        copy_mod(spec["source"], SERVER_MODS_DIR / name, spec["server_only"])
        if name in client_local_mods and CLIENT_MODS_DIR.is_dir():
            copy_mod(spec["source"], CLIENT_MODS_DIR / name)
        # every client needs it (a client of an offline server cannot download
        # it); the extra clients get theirs where the emulator serves
        # subscribed items (or mods/ for local mods), and take a new one at their next start
        for index in extra_clients_prepared():
            target = emu_mod_dir(index, {"modname": name})
            if spec["server_only"]:
                if (target / SERVER_MOD_MARK).exists():
                    shutil.rmtree(target)
            elif (emu_game_dir(index) / "bin64").is_dir():
                copy_mod(spec["source"], target)
    write_modoverrides()
    return sorted(mods)


def install() -> list[str]:
    done = []
    write_cluster()
    paths = stub_paths()
    if paths["client"] is None:
        done.append("client: no Klei user directory found (start the game once)")
    elif write_stub(paths["client"], "client", config.CLIENT_IS_PROTON):
        done.append(f"client stub -> {paths['client']}")
    for role in ("server", "caves"):
        if write_stub(paths[role], role, False):
            done.append(f"{role} stub -> {paths[role]}")
    for role, path in paths.items():
        if role not in ("client", "server", "caves") and write_stub(path, role, config.CLIENT_IS_PROTON):
            done.append(f"{role} stub -> {path}")
    return done


def uninstall() -> list[str]:
    removed = [f"removed stub from {path}" for path in list(stub_paths().values()) + host_stub_paths()
               if path is not None and remove_stub(path)]
    # Remove any leftover fast-IPC persistent-string files
    ipc_dirs = [config.SHARD_DIR / "save", config.CAVES_DIR / "save"]
    user_dir = config.client_user_dir()
    if user_dir is not None:
        ipc_dirs.append(user_dir / "client_save")
        for index in extra_clients_prepared():
            ipc_dirs.append(extra_user_dir(index) / "client_save")
    for folder in ipc_dirs:
        if folder.is_dir():
            for pattern in ("dstd_i_*", "dstd_o_*", "dstd_h_*", ".dstd_tmp_*"):
                for entry in folder.glob(pattern):
                    try:
                        entry.unlink(missing_ok=True)
                    except OSError:
                        pass
    return removed


# ---- network ----------------------------------------------------------------
# Every client reaches the server through its own address in the namespace
# (client -> ns_ip, client2 -> the next one, ..). The relay answers a client
# from that address and talks to the server from it, so both directions of one
# client's traffic leave the namespace with the same source address, and one
# netem band per address shapes that client alone: every player can sit
# somewhere else.

MAX_CLIENTS = 9


def client_ip(index: int = 1) -> str:
    """The relay address client <index> connects to."""
    return str(ipaddress.ip_address(CFG["ns_ip"]) + index - 1)


def netns_exists() -> bool:
    return NETNS in out("ip netns list").split()


def ns_batch(tool: str, lines: list[str]) -> None:
    """Several `ip` or `tc` commands in the namespace for the price of one sudo."""
    done = subprocess.run(["sudo", "ip", "netns", "exec", NETNS, tool, "-batch", "-"], text=True,
                          input="\n".join(lines) + "\n", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if done.returncode != 0:
        raise SystemExit(f"{tool} in netns {NETNS} failed: {done.stdout.strip()}\n  " + "\n  ".join(lines))


def netem_rule(delay: float, jitter: float, loss: float) -> str | None:
    if delay <= 0 and loss <= 0:
        return None
    rule = f"delay {delay:g}ms"
    if jitter > 0:
        rule += f" {jitter:g}ms distribution normal"
    if loss > 0:
        rule += f" loss {loss:g}%"
    if CFG.get("netem_extra"):
        rule += " " + CFG["netem_extra"]
    return rule


def band(index: int) -> str:
    """tc class of client <index>; 1:1 is everything else (unshaped)."""
    return f"1:{index + 1:x}"


def band_rule(index: int, rule: str | None) -> str:
    # a large queue so high delay x burst does not turn into extra loss
    return (f"qdisc replace dev {VETH_NS} parent {band(index)} handle {index + 1:x}0: "
            f"netem limit 20000 {rule or 'delay 0ms'}")


def net_ensure() -> None:
    """The namespace, one address per client in it, and one netem band per address."""
    qns = shlex.quote(NETNS)
    if not netns_exists():
        sh(f"sudo ip netns add {qns}")
        sh(f"sudo ip link add {VETH_HOST} type veth peer name {VETH_NS}")
        sh(f"sudo ip link set {VETH_NS} netns {qns}")
        sh(f"sudo ip addr add {CFG['host_ip']}/24 dev {VETH_HOST}")
        sh(f"sudo ip link set {VETH_HOST} up")
        ns_batch("ip", [f"addr add {client_ip(1)}/24 dev {VETH_NS}", f"link set {VETH_NS} up", "link set lo up"])
    have = out(f"sudo ip netns exec {qns} ip -o -4 addr show dev {VETH_NS}")
    missing = [client_ip(i) for i in range(2, MAX_CLIENTS + 1) if f" {client_ip(i)}/" not in have]
    if missing:
        ns_batch("ip", [f"addr add {ip}/24 dev {VETH_NS}" for ip in missing])
    if "qdisc prio 1: " not in net_show():
        sh(f"sudo ip netns exec {qns} tc qdisc del dev {VETH_NS} root", check=False)
        lines = [f"qdisc add dev {VETH_NS} root handle 1: prio bands {MAX_CLIENTS + 1} priomap " + " ".join("0" * 16)]
        for index in range(1, MAX_CLIENTS + 1):
            lines.append(band_rule(index, None))
            lines.append(f"filter add dev {VETH_NS} parent 1: protocol ip prio 1 u32 "
                         f"match ip src {client_ip(index)}/32 flowid {band(index)}")
        ns_batch("tc", lines)


def profile(name: str) -> dict:
    delay, jitter, loss = config.PROFILES[name]
    return {"name": name, "delay": delay, "jitter": jitter, "loss": loss}


def net_profiles() -> dict[int, dict]:
    """What every client's link is (meant to be) shaped to: index -> name, delay, jitter, loss."""
    saved = load_state().get("net") or {}
    default = saved if "delay" in saved else profile(CFG["default_profile"])   # older state: one for all
    clients = saved.get("clients") or {}
    return {index: dict(clients.get(str(index)) or default) for index in range(1, MAX_CLIENTS + 1)}


def net_apply(profiles: dict[int, dict] | None = None) -> None:
    """Shape the links to these profiles (default: the saved ones); safe while clients are connected."""
    wanted = net_profiles()
    wanted.update(profiles or {})
    net_ensure()
    ns_batch("tc", [band_rule(index, netem_rule(p["delay"], p["jitter"], p["loss"])) for index, p in wanted.items()])
    save_state(net={"clients": {str(index): p for index, p in wanted.items()}})


def net_set(delay: float, jitter: float, loss: float, name: str | None = None,
            clients: list[int] | None = None) -> str:
    """Shape the link of these clients (default: of every client)."""
    chosen = {"name": name or "custom", "delay": delay, "jitter": jitter, "loss": loss}
    net_apply({index: dict(chosen) for index in clients or range(1, MAX_CLIENTS + 1)})
    rule = netem_rule(delay, jitter, loss)
    return "no shaping" if rule is None else f"{rule} (RTT ~{2 * delay:g}ms)"


def net_down() -> None:
    """Remove the namespace; the profiles stay for the next `up`."""
    relay_stop()
    if netns_exists():
        sh(f"sudo ip netns del {shlex.quote(NETNS)}", check=False)


def net_show() -> str:
    if not netns_exists():
        return "netns absent"
    return out(f"sudo ip netns exec {shlex.quote(NETNS)} tc qdisc show dev {VETH_NS}").strip()


def relay_hosts() -> str:
    return ",".join(client_ip(index) for index in range(1, MAX_CLIENTS + 1))


def relay_ports() -> str:
    """What the relay is given after its addresses: the master's port pair, the target host, then the
    caves' pair (the relay serves both shards whether or not the caves run)."""
    return (f"{CFG['expose_port']} {CFG['host_ip']} {CFG['server_port']} "
            f"{CFG['caves_expose_port']} {CFG['caves_port']}")


def _relay_argv(pid: int) -> list[str] | None:
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
    except OSError:
        return None
    while argv and argv[-1] == "":
        argv.pop()
    if len(argv) >= 2 and Path(argv[0]).name.startswith("python") and Path(argv[1]).name == "udp_relay.py":
        return argv
    return None


def _relay_entries() -> list[tuple[int, list[str]]]:
    """Running udp_relay.py processes as (pid, argv), matching by argv[1] so paths with spaces work."""
    found: dict[int, list[str]] = {}
    candidates: list[int] = []
    try:
        for line in RELAY_PID.read_text().split():
            candidates.append(int(line))
    except (OSError, ValueError):
        pass
    for raw_pid in out("pgrep -f 'udp_relay\\.py'").split():
        try:
            candidates.append(int(raw_pid))
        except ValueError:
            pass
    for pid in candidates:
        if pid in found:
            continue
        argv = _relay_argv(pid)
        if argv is not None:
            found[pid] = argv
    return list(found.items())


def relay_running(current: bool = False) -> bool:
    """current: and it serves every client address and every shard (an older one did not)."""
    expected = [relay_hosts(), *relay_ports().split()]
    return any(not current or argv[2:] == expected for _, argv in _relay_entries())


def relay_start() -> bool:
    """Returns True when it (re)started the relay, which drops every connected client."""
    if relay_running(current=True):
        return False
    relay_stop()
    config.RUN.mkdir(exist_ok=True)
    relay = Path(__file__).with_name("udp_relay.py")
    log = config.RUN / "relay.log"
    argv = ["sudo", "ip", "netns", "exec", NETNS, "python3", str(relay), relay_hosts(), *relay_ports().split()]
    with log.open("a") as fp:
        subprocess.Popen(argv, stdout=fp, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    for _ in range(30):
        entries = _relay_entries()
        if entries:
            RELAY_PID.write_text("\n".join(str(pid) for pid, _ in entries) + "\n")
            return True
        time.sleep(0.1)
    raise SystemExit(f"relay did not start; see {log}")


def relay_stop() -> None:
    pids = {pid for pid, _ in _relay_entries()}
    if netns_exists():
        for raw_pid in out(f"sudo ip netns pids {shlex.quote(NETNS)}").split():
            try:
                pid = int(raw_pid)
            except ValueError:
                continue
            if _relay_argv(pid) is not None:
                pids.add(pid)
    if pids:
        subprocess.run(["sudo", "kill", *map(str, sorted(pids))], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(20):
        if not relay_running():
            RELAY_PID.unlink(missing_ok=True)
            return
        time.sleep(0.05)
    RELAY_PID.unlink(missing_ok=True)


# ---- tmux, daemon, server ---------------------------------------------------

def _tmux_session() -> str:
    return shlex.quote(f"={SESSION}")


def _tmux_window(window: str) -> str:
    return shlex.quote(f"={SESSION}:{window}")


def tmux_has(window: str | None = None) -> bool:
    if not ok(f"tmux has-session -t {_tmux_session()}"):
        return False
    if window is None:
        return True
    return window in out(f"tmux list-windows -t {_tmux_session()} -F '#{{window_name}}'").split()


def tmux_run(window: str, command: str, cwd: Path | None = None) -> None:
    where = f"-c {shlex.quote(str(cwd))}" if cwd else ""
    qwin = shlex.quote(window)
    if not tmux_has():
        sh(f"tmux new-session -d -s {shlex.quote(SESSION)} -n {qwin} {where} {shlex.quote(command)}")
        sh(f"tmux set-option -t {_tmux_session()} remain-on-exit off", check=False)
    else:
        if tmux_has(window):
            sh(f"tmux kill-window -t {_tmux_window(window)}", check=False)
        sh(f"tmux new-window -d -t {_tmux_session()} -n {qwin} {where} {shlex.quote(command)}")


def daemon_start(dbg) -> bool:
    if dbg.alive():
        return False
    entry = config.ROOT / "dst-debugger"
    log = config.RUN / "daemon.log"
    config.RUN.mkdir(exist_ok=True)
    debug = "DST_DEBUGGER_DEBUG=1 " if os.environ.get("DST_DEBUGGER_DEBUG") else ""
    tmux_run("daemon", f"{debug}{shlex.quote(sys.executable)} {shlex.quote(str(entry))} daemon run 2>&1 "
                       f"| tee -a {shlex.quote(str(log))}")
    for _ in range(50):
        if dbg.alive():
            return True
        time.sleep(0.1)
    raise SystemExit(f"daemon did not start; see {log}")


def daemon_stop() -> None:
    try:
        pid = int(DAEMON_PID.read_text())
        # the pid may have been reused: only kill what was started as `… daemon run`
        if Path(f"/proc/{pid}/cmdline").read_text().rstrip("\0").endswith("\0daemon\0run"):
            sh(f"kill {pid}", check=False)
    except (OSError, ValueError):
        pass
    if tmux_has("daemon"):
        sh(f"tmux kill-window -t {_tmux_window('daemon')}", check=False)


def shard_pids(shard: str | None = None) -> list[int]:
    """The dedicated server processes of the rig's own cluster (of that shard: "Master", "Caves"). The
    servers the game starts for a world a client hosts with caves have the same process name and are
    not these: they belong to that client."""
    cluster = f"-cluster {CFG['cluster']} "
    return [int(line.split()[0]) for line in out(f"pgrep -x -a {SERVER_COMM}").splitlines()
            if cluster in line + " " and (shard is None or f"-shard {shard}" in line)]


def shard_running(shard: str) -> bool:
    return bool(shard_pids(shard))


def server_running() -> bool:
    return shard_running("Master")


def caves_running() -> bool:
    return shard_running("Caves")


def clear_shard_savelocations() -> int:
    """Remove per-player shard savelocation markers in the rig's own dedicated Master save so
    `up` (surface-only) works cleanly after a previous `up --caves` + `down` left a player saved
    in shard 2 (Caves), which would otherwise reject joins with ID_DST_USER_CONNECTION_FAILED."""
    removed = 0
    session_root = config.SHARD_DIR / "save" / "session"
    if not session_root.is_dir():
        return 0
    for marker in session_root.glob("*/*/savelocation"):
        try:
            marker.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def shard_start(shard: str, window: str, port: int) -> None:
    if f":{port}" in out("ss -lunH"):
        raise SystemExit(f"UDP port {port} is already in use (is the game client hosting a world?)")
    command = (f"LD_LIBRARY_PATH=./lib64 ./{config.SERVER_BIN} -console -cluster {shlex.quote(CFG['cluster'])} "
               f"-shard {shard}; echo; echo '[server exited - press enter]'; read _")
    tmux_run(window, command, cwd=config.SERVER_BIN_DIR)


def server_start() -> None:
    if server_running():
        return
    install_server_mods()
    shard_start("Master", "server", CFG["server_port"])
    if CFG.get("server_window"):
        try:
            server_window_show()
        except (Exception, SystemExit):     # a window nobody can open is no reason not to start the server
            pass


def caves_start() -> None:
    """The caves' shard, next to a master that runs (it finds the master by itself and the two connect)."""
    if not caves_running():
        shard_start("Caves", "caves", CFG["caves_port"])


def server_send(line: str) -> None:
    """Type a line into the dedicated server's stdin console."""
    sh(f"tmux send-keys -t {_tmux_window('server')} -l {shlex.quote(line)}")
    sh(f"tmux send-keys -t {_tmux_window('server')} Enter")


def server_kill() -> None:
    for signal in ("TERM", "KILL"):
        pids = shard_pids()
        if not pids:
            break
        sh(f"kill -{signal} " + " ".join(map(str, pids)), check=False)
        for _ in range(30):
            if not shard_pids():
                break
            time.sleep(0.1)
    for window in ("server", "caves"):
        if tmux_has(window):
            sh(f"tmux kill-window -t {_tmux_window(window)}", check=False)


SAVE_SHARD = """
    if TheWorld == nil then return "no world" end
    for _, player in ipairs(AllPlayers) do player:OnDespawn() end
    TheSystemService:EnableStorage(true)
    return dbg.defer(function(resolve)
        ShardGameIndex:SaveCurrent(function() resolve(true, "saved") end, true)
    end)"""


def server_stop(dbg, save: bool = True) -> str:
    """Save through the bridge, then kill: the native server lingers ~2 minutes
    after c_shutdown, and the save is on disk as soon as the eval returns. Every
    shard that runs saves itself (the caves first: a master that is gone takes them along)."""
    if not server_running() and not caves_running():
        return "not running"
    notes = []
    for role, running in (("caves", caves_running()), ("master", server_running())):
        if not running:
            continue
        if not save:
            notes.append(f"{role} killed without saving")
            continue
        try:
            result = dbg.eval(role, SAVE_SHARD, timeout=20, connect=6)
            notes.append(f"{role} " + str(result.get("values", [result.get("error")])[0]))
        except Exception as exc:  # daemon down: fall through to a plain kill
            notes.append(f"{role} not saved ({exc})")
    server_kill()
    dbg.forget("server")
    dbg.forget("caves")
    return ", ".join(notes)


# ---- game client ------------------------------------------------------------

# The first client is the one Steam launches. More clients ("client2", ..) are
# further processes of the same game, started inside the first one's Proton
# container, each with
#   * its own storage directory (-conf_dir): settings, logs, customcommands.lua;
#   * its own player identity. A server refuses a second connection from the
#     same user id ("Existing connection present for OU_.., terminating existing
#     and incoming connections"), and every process under one Steam account has
#     the same id. So an extra client runs from a shadow copy of the game
#     directory (symlinks) whose steam_api64.dll is the Goldberg Steam Emulator
#     (gbe_fork), configured with a Steam id of its own. That only works against
#     an offline cluster, which the rig server is.

EXTRA_CONF = "DoNotStarveTogether_c{index}"      # next to DoNotStarveTogether in Documents/Klei
EXTRA_WINDOW = (1280, 720)


def client_pids() -> dict[int, int]:
    """Running game clients: {1: pid of the Steam-launched one, 2: .., ..}."""
    found = {}
    for pid in out(f"pgrep -x {CLIENT_COMM}").split():
        try:
            args = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        if not args or not args[0]:
            continue    # exiting: no command line left, and it would pass for the first client
        index = 1
        for flag, value in zip(args, args[1:]):
            match = re.fullmatch(EXTRA_CONF.format(index=r"(\d+)"), value)
            if flag == "-conf_dir" and match:
                index = int(match.group(1))
        found[index] = int(pid)
    return found


def client_running(index: int | None = None) -> bool:
    pids = client_pids()
    return bool(pids) if index is None else index in pids


SLOT_SETTINGS = ("cluster.ini", "modoverrides.lua", "leveldataoverride.lua", "server.ini", "shardindex")
CLUSTER_DIR = re.compile(r"^Cluster_(\d+)$")


def slot_number(folder: Path) -> int | None:
    """Numeric slot id of a `Cluster_<N>` directory, or None for non-numeric names (e.g. `Cluster_backup`)."""
    match = CLUSTER_DIR.fullmatch(folder.name)
    return int(match.group(1)) if match else None


def save_slot_marks() -> dict[str, str]:
    """A checksum of every settings file of the first client's save slots (the worlds the player hosts),
    by path below the client's folder. Host mode loads one slot and must leave every other one alone:
    `up --host` takes these before and compares after (changed_save_slots)."""
    import hashlib
    user_dir = config.client_user_dir()
    marks = {}
    if user_dir is None:
        return marks
    for cluster in sorted(user_dir.glob("Cluster_*")) + sorted(user_dir.glob("CloudSaves/Cluster_*")):
        for path in sorted(cluster.rglob("*")):
            if path.is_file() and path.name in SLOT_SETTINGS:
                marks[str(path.relative_to(user_dir))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return marks


def host_slots(name: str, include_cloud: bool = False) -> list[Path]:
    """The folders of the first client's numeric save slots whose world has that server name (its cluster.ini).
    There is to be one at most: `up --host` refuses to go on with more."""
    user_dir = config.client_user_dir()
    found = []
    if user_dir is None:
        return found
    roots = [user_dir] + ([user_dir / "CloudSaves"] if include_cloud else [])
    for root in roots:
        for cluster in sorted(root.glob("Cluster_*")):
            if slot_number(cluster) is None:
                continue
            ini = cluster / "cluster.ini"
            if ini.is_file() and re.search(rf"(?m)^\s*cluster_name\s*=\s*{re.escape(name)}\s*$",
                                           ini.read_text(errors="replace")):
                found.append(cluster)
    return found


def host_slot(name: str) -> Path | None:
    """The folder of the save slot with that server name, when there is one."""
    found = host_slots(name)
    return found[0] if found else None


def host_stubs(name: str) -> list[str]:
    """A world with caves that a client hosts is run by two servers the game starts itself; each reads
    customcommands.lua from its shard's folder in that save slot. Puts the rig's kernel there (the slot
    is the rig's own world, found by its name). Returns what it wrote."""
    slot = host_slot(name)
    if slot is None:
        return []
    done = []
    for shard, role in (("Master", "server"), ("Caves", "caves")):
        folder = slot / shard
        if folder.is_dir() and write_stub(folder / "customcommands.lua", role, config.CLIENT_IS_PROTON):
            done.append(f"{role} stub -> {slot.name}/{shard}")
    return done


CLOUD_SAVES_SAVE_OFFSET = 100000


def _slot_prefixes(slot: int) -> tuple[str, ...]:
    if slot > CLOUD_SAVES_SAVE_OFFSET:
        return (f"CloudSaves/Cluster_{slot - CLOUD_SAVES_SAVE_OFFSET}/", f"CloudSaves/Cluster_{slot}/")
    return (f"Cluster_{slot}/",)


def changed_save_slots(before: dict[str, str], hosted_slot: int | None,
                       after: dict[str, str] | None = None) -> list[str]:
    """The settings files of slots other than the hosted one that are not what they were."""
    prefixes = _slot_prefixes(hosted_slot) if hosted_slot is not None else ()
    after = save_slot_marks() if after is None else after
    return sorted(path for path in set(before) | set(after)
                  if before.get(path) != after.get(path)
                  and not any(path.startswith(prefix) for prefix in prefixes))


def verify_hosted_slot(before: dict[str, str], slot: int | None, expected_slot: int | None,
                       after: dict[str, str] | None = None) -> tuple[str | None, list[str]]:
    """Verify the loaded host slot against pre-host expectations and check every other slot's checksums.
    Returns (mismatch_reason_or_None, changed_files)."""
    if slot is None:
        return "no hosted slot reported", changed_save_slots(before, None, after)
    if expected_slot is not None:
        if slot != expected_slot:
            return (f"expected existing host slot {expected_slot}, but slot {slot} was loaded",
                    changed_save_slots(before, expected_slot, after))
        return None, changed_save_slots(before, expected_slot, after)
    # New world creation: the loaded slot must have had zero pre-existing settings files before hosting.
    prefixes = _slot_prefixes(slot)
    preexisting = sorted(path for path in before if any(path.startswith(p) for p in prefixes))
    if preexisting:
        return (f"new host world loaded slot {slot} which already existed before hosting",
                changed_save_slots(before, None, after))
    return None, changed_save_slots(before, slot, after)


def client_start() -> bool:
    if client_running(1):
        return False
    subprocess.Popen(["steam", "-applaunch", "322330"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return True


def client_stop(index: int | None = None) -> None:
    """Stop one extra client, or (no index, or 1) every client: the extra ones
    live in the first one's container and Steam counts them as the game."""
    if index in (None, 1):
        sh(f"pkill -x {CLIENT_COMM}", check=False)
        return
    pid = client_pids().get(index)
    if pid is not None:
        sh(f"kill {pid}", check=False)


EMU_ROOT = config.RUN / "emu"
EMU_RELEASE = "release-2026_09_27"
EMU_ARCHIVE = "emu-win-release-vs22.7z"
EMU_SHA256 = "300186c34f49a9ea75b33ce2af299267cc1dad0225cf45e81a229578d4e11c85"
EMU_URL = f"https://github.com/Detanup01/gbe_fork/releases/download/{EMU_RELEASE}/{EMU_ARCHIVE}"
EMU_DLL = EMU_ROOT / "gbe" / "release" / "regular" / "x64" / "steam_api64.dll"
EMU_STEAM_ID_BASE = 76561199000000000     # + client index: a valid individual Steam id nobody uses here


def emu_user_id(index: int) -> str:
    """The user id the offline server gives extra client <index>."""
    return f"OU_{EMU_STEAM_ID_BASE + index}"


def emu_install() -> str:
    """Download the pinned emulator release once and unpack the 64-bit DLL."""
    if EMU_DLL.exists():
        return "present"
    import hashlib
    download = EMU_ROOT / "download"
    download.mkdir(parents=True, exist_ok=True)
    archive = download / EMU_ARCHIVE
    if not archive.exists():
        result = sh(f"curl -sfL -o {shlex.quote(str(archive))} {shlex.quote(EMU_URL)}", check=False)
        if result.returncode != 0:
            raise SystemExit(f"could not download {EMU_URL}")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != EMU_SHA256:
        archive.unlink()
        raise SystemExit(f"{EMU_ARCHIVE}: sha256 {digest} does not match the pinned {EMU_SHA256}; not using it")
    result = sh(f"7z x -y -o{shlex.quote(str(EMU_ROOT / 'gbe'))} {shlex.quote(str(archive))} "
                f"release/regular/x64/steam_api64.dll", check=False)
    if result.returncode != 0 or not EMU_DLL.exists():
        raise SystemExit("could not unpack the emulator (is 7z installed?):\n" + (result.stdout or ""))
    return "installed"


def emu_game_dir(index: int) -> Path:
    return EMU_ROOT / f"c{index}"


def emu_prepare(index: int) -> Path:
    """Shadow game directory for extra client <index>; returns its bin64."""
    emu_install()
    game, shadow = config.CLIENT_DIR, emu_game_dir(index)
    bin64 = shadow / "bin64"
    bin64.mkdir(parents=True, exist_ok=True)

    def link(target: Path, name: Path) -> None:
        if name.is_symlink() or name.exists():
            if name.is_symlink() and os.readlink(name) == str(target):
                return
            if name.is_dir() and not name.is_symlink():
                shutil.rmtree(name)
            else:
                name.unlink()
        name.symlink_to(target)

    for entry in game.iterdir():
        if entry.name not in ("bin64", "mods", "data"):
            link(entry, shadow / entry.name)
    # The game works from inside data/ and reaches the mods as "../mods". If
    # data were a symlink, ".." would lead to the real game directory, so data
    # is a real directory here and only its children are links.
    data = shadow / "data"
    if data.is_symlink():
        data.unlink()
    data.mkdir(exist_ok=True)
    for entry in (game / "data").iterdir():
        link(entry, data / entry.name)
    for entry in (game / "bin64").iterdir():
        if entry.name != "steam_api64.dll":
            link(entry, bin64 / entry.name)
    dll = bin64 / "steam_api64.dll"
    if dll.is_symlink() or not dll.exists() or dll.stat().st_size != EMU_DLL.stat().st_size:
        dll.unlink(missing_ok=True)
        shutil.copy2(EMU_DLL, dll)
    (bin64 / "steam_appid.txt").write_text("322330")
    settings = bin64 / "steam_settings"
    settings.mkdir(exist_ok=True)
    (settings / "configs.user.ini").write_text(
        f"[user::general]\naccount_name=client{index}\naccount_steamid={EMU_STEAM_ID_BASE + index}\n"
        f"language={client_language()}\n\n[user::saves]\nlocal_save_path=./emu_saves\n")
    (settings / "configs.app.ini").write_text("[app::paths]\n# the game directory is the one above this DLL\n322330=..\n")
    (settings / "configs.main.ini").write_text(
        "[main::connectivity]\n# the game talks to the server itself; the emulator's own LAN discovery is not needed\n"
        "disable_networking=1\noffline=1\n")
    # mods: the files of the game's own mods directory (no mods from it), plus
    # a copy of each mod under test where this client will look for it.
    mods = shadow / "mods"
    if mods.is_symlink():
        mods.unlink()
    mods.mkdir(exist_ok=True)
    specs = [config.mod(name) for name in CFG["mods"]]
    targets = {emu_mod_dir(index, spec): spec for spec in specs}
    # the server's mods that every client must have (a client of an offline
    # server cannot download them)
    for name, spec in server_mods().items():
        if not spec["server_only"]:
            targets[emu_mod_dir(index, {"modname": name})] = {"deploy": spec["source"]}
    for folder in (mods, settings / "mods"):
        if folder.is_dir():
            for entry in folder.iterdir():
                if entry in targets or (folder == mods and (game / "mods" / entry.name).is_file()):
                    continue
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
    for entry in (game / "mods").iterdir():
        if entry.is_file():
            link(entry, mods / entry.name)
    for target, spec in targets.items():
        if spec["deploy"].is_dir():
            target.mkdir(parents=True, exist_ok=True)
            sh(f"rsync -a --checksum --delete {shlex.quote(str(spec['deploy']) + '/')} {shlex.quote(str(target) + '/')}")
    return bin64


def emu_mod_dir(index: int, spec: dict) -> Path:
    """Where extra client <index> loads a mod from. A copy, because the game
    does not list symlinked directories. A Workshop mod (workshop-<id>) is only
    accepted when Steam reports it as subscribed, so it goes where the emulator
    serves subscribed items from; any other mod goes into mods/."""
    modname = spec["modname"]
    if modname.startswith("workshop-"):
        return emu_game_dir(index) / "bin64" / "steam_settings" / "mods" / modname[len("workshop-"):]
    return emu_game_dir(index) / "mods" / modname


def extra_mod_dirs(spec: dict) -> list[Path]:
    """The extra clients' copies of a mod (kept in step by `sync`)."""
    return [emu_mod_dir(index, spec) for index in extra_clients_prepared()
            if (emu_game_dir(index) / "bin64").is_dir()]


def extra_user_dir(index: int) -> Path:
    """The game names the per-user directory after the Steam account id (the
    low 32 bits of the Steam id), here the emulated one."""
    account = (EMU_STEAM_ID_BASE + index) & 0xFFFFFFFF
    return config.CLIENT_KLEI.parent / EXTRA_CONF.format(index=index) / str(account)


def client_language() -> str:
    """The Steam language the first client runs in, so the others match it."""
    try:
        found = re.findall(r"[?&]lang=(\w+)", config.client_log().read_text(encoding="utf-8", errors="replace"))
    except OSError:
        found = []
    return found[-1] if found else "english"


def extra_clients_prepared() -> list[int]:
    root = config.CLIENT_KLEI.parent
    found = []
    if root.is_dir():
        for path in root.iterdir():
            match = re.fullmatch(EXTRA_CONF.format(index=r"(\d+)"), path.name)
            if match and path.is_dir():
                found.append(int(match.group(1)))
    return sorted(found)


def extra_client_prepare(index: int, mods: bool = True) -> Path:
    """Storage for client <index>: the first client's settings in a smaller
    window, its mod choices (or none), and the bridge stub with its own role."""
    primary = config.client_user_dir()
    target = extra_user_dir(index)
    target.mkdir(parents=True, exist_ok=True)
    ini = (primary / "client.ini").read_text(encoding="utf-8", errors="replace")
    ini = re.sub(r"(?m)^windowed_width\s*=.*$", f"windowed_width = {EXTRA_WINDOW[0]}", ini)
    ini = re.sub(r"(?m)^windowed_height\s*=.*$", f"windowed_height = {EXTRA_WINDOW[1]}", ini)
    ini = re.sub(r"(?m)^fullscreen\s*=.*$", "fullscreen = false", ini)
    (target / "client.ini").write_text(ini, encoding="utf-8")
    save = target / "client_save"
    save.mkdir(exist_ok=True)
    for name in ("modindex", "boot_modindex", "profile", "cached_userid"):
        source = primary / "client_save" / name
        if name in ("modindex", "boot_modindex") and not mods:
            (save / name).unlink(missing_ok=True)
        elif source.exists():
            shutil.copy2(source, save / name)
    if (primary / "client_save" / "mod_config_data").is_dir() and mods:
        shutil.copytree(primary / "client_save" / "mod_config_data", save / "mod_config_data", dirs_exist_ok=True)
    write_stub(target / "customcommands.lua", f"client{index}", config.CLIENT_IS_PROTON)
    return target


def extra_client_start(index: int, mods: bool = True) -> bool:
    """Start client <index> next to the running first client."""
    if index < 2:
        raise SystemExit("client 1 is the one Steam starts (`client start`)")
    pids = client_pids()
    if index in pids:
        return False
    if 1 not in pids:
        raise SystemExit("start the first client first: the others run inside its Proton container")
    if not config.CLIENT_IS_PROTON:
        raise SystemExit("extra clients are only implemented for a client running under Proton")
    extra_client_prepare(index, mods)
    bin64 = emu_prepare(index)
    first = pids[1]
    env = dict(item.split("=", 1) for item in
               Path(f"/proc/{first}/environ").read_bytes().decode("utf-8", "replace").split("\0") if "=" in item)
    for key in ("WINESERVERSOCKET", "WINELOADERNOEXEC", "WINEPRELOADRESERVE", "OLDPWD"):
        env.pop(key, None)     # belong to the first process
    # everything that says where the game lives has to name the shadow copy
    env["PWD"] = str(bin64)
    env["STEAM_COMPAT_INSTALL_PATH"] = str(bin64.parent)
    wine = env["PATH"].split(":")[0].rstrip("/") + "/wine"
    # -nosound crashes this build while it loads prefabs; do not add it
    command = ["nsenter", "-t", str(first), "-U", "-m", "--preserve-credentials", f"--wd={bin64}",
               wine, str(bin64 / "dontstarve_steam_x64.exe"), "-conf_dir", EXTRA_CONF.format(index=index)]
    config.RUN.mkdir(exist_ok=True)
    with (config.RUN / f"client{index}.out").open("wb") as log:
        subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    return True


def versions() -> dict[str, str]:
    result = {}
    for name, root in (("client", config.CLIENT_DIR), ("server", config.SERVER_DIR)):
        try:
            result[name] = (root / "version.txt").read_text().strip()
        except OSError:
            result[name] = "missing"
    return result


# ---- eyes -------------------------------------------------------------------

def game_window(index: int = 1) -> str | None:
    """X11 id of a client's game window. Proton runs the game under XWayland, so
    X tools can read its pixels even when another window covers it."""
    wanted = client_pids().get(index)
    best, best_area = None, 0
    for line in x11("xwininfo -root -tree").splitlines():
        if '("steam_app_322330"' not in line or "Don't Starve Together" not in line:
            continue
        parts = line.split()
        try:
            width, height = parts[-2].split("+")[0].split("x")
            area = int(width) * int(height)
        except (ValueError, IndexError):
            continue
        owner = x11(f"xprop -id {parts[0]} _NET_WM_PID").rpartition("=")[2].strip()
        if wanted is not None and owner != str(wanted):
            continue
        if area > best_area:
            best, best_area = parts[0], area
    return best


def x11_authority() -> str | None:
    """The X authority file of the running Xwayland. The one in this shell's environment goes stale when the
    compositor restarts its Xwayland (a new file name each time), and every X tool then answers "Authorization
    required": the running server's own `-auth` argument is the one that holds."""
    current = os.environ.get("XAUTHORITY")
    if current and Path(current).exists():
        return current
    match = re.search(r"-auth (\S+)", out("pgrep -a Xwayland"))
    return match.group(1) if match and Path(match.group(1)).exists() else None


def x11(command: str) -> str:
    authority = x11_authority()
    prefix = f"XAUTHORITY={shlex.quote(authority)} " if authority else ""
    return out(prefix + "DISPLAY=${DISPLAY:-:0} " + command)


def window_geometry(window: str) -> tuple[int, int, int, int] | None:
    """Outer size and position of a window, as wmctrl sets them."""
    info = x11(f"xwininfo -id {window}")
    try:
        width = int(re.search(r"Width: (\d+)", info).group(1))
        height = int(re.search(r"Height: (\d+)", info).group(1))
        x = int(re.search(r"Absolute upper-left X:\s+(-?\d+)", info).group(1))
        y = int(re.search(r"Absolute upper-left Y:\s+(-?\d+)", info).group(1))
    except AttributeError:
        return None
    return x, y, width, height


def monitors() -> list[dict]:
    """Connected monitors in X coordinates: name, primary, x, y, width, height."""
    found = []
    for line in x11("xrandr --query").splitlines():
        match = re.match(r"(\S+) connected( primary)? (\d+)x(\d+)\+(\d+)\+(\d+)", line)
        if match:
            found.append({"name": match.group(1), "primary": bool(match.group(2)),
                          "width": int(match.group(3)), "height": int(match.group(4)),
                          "x": int(match.group(5)), "y": int(match.group(6))})
    return found


def layout_area(monitor: str | None = None) -> tuple[int, int, int, int]:
    """The part of one monitor the windows may use: the named one, else the one
    chosen last time, else the primary. _NET_WORKAREA covers all monitors at
    once, so it only tells how much panels take away."""
    screens = monitors()
    wanted = monitor or load_state().get("layout_monitor")
    chosen = next((m for m in screens if m["name"] == wanted), None)
    if monitor and chosen is None:
        raise SystemExit(f"no monitor '{monitor}' (connected: {', '.join(m['name'] for m in screens)})")
    chosen = chosen or next((m for m in screens if m["primary"]), None) or (screens[0] if screens else None)
    if chosen is None:
        return 0, 0, 1920, 1080
    if monitor:
        save_state(layout_monitor=monitor)
    # GNOME publishes the work area of every monitor (the monitor minus panels and dock)
    numbers = [int(n) for n in re.findall(r"\d+", x11("xprop -root _GTK_WORKAREAS_D0").partition("=")[2])]
    for x, y, width, height in zip(*[iter(numbers)] * 4):
        if (chosen["x"] <= x < chosen["x"] + chosen["width"] and chosen["y"] <= y < chosen["y"] + chosen["height"]
                and width <= chosen["width"] and height <= chosen["height"]):
            return x, y, width, height
    return chosen["x"], chosen["y"], chosen["width"], chosen["height"] - 84    # unknown desktop: leave room for a panel


def layout(monitor: str | None = None) -> list[str]:
    """Give every client window the same size and put them side by side: a grid
    over one monitor, each window as wide as its cell and 16:9 inside (the game
    follows a resize). With one client left, it gets its own size back."""
    if not shutil.which("wmctrl"):
        raise SystemExit("wmctrl is not installed (sudo apt install wmctrl)")
    windows = {index: game_window(index) for index in sorted(client_pids())}
    windows = {index: window for index, window in windows.items() if window}
    state = load_state()
    if len(windows) <= 1:
        saved = state.get("first_window")
        if saved and 1 in windows:
            x11(f"wmctrl -i -r {windows[1]} -e 0,{saved[0]},{saved[1]},{saved[2]},{saved[3]}")
            save_state(first_window=None)
            return [f"client: back to {saved[2]}x{saved[3]}"]
        return []
    if not state.get("first_window") and 1 in windows:
        geometry = window_geometry(windows[1])
        if geometry:
            save_state(first_window=list(geometry))
    left, top, width, height = layout_area(monitor)
    count = len(windows)
    columns = 2 if count <= 4 else 3
    rows = -(-count // columns)
    cell_w, cell_h = width // columns, height // rows
    title = 34                                  # Wine draws the title bar inside the window
    win_w = cell_w
    win_h = min(cell_h, round((win_w - 8) * 9 / 16) + title)
    done = []
    for slot, (index, window) in enumerate(windows.items()):
        x = left + (slot % columns) * cell_w
        y = top + (slot // columns) * cell_h
        x11(f"wmctrl -i -r {window} -b remove,maximized_vert,maximized_horz")
        x11(f"wmctrl -i -r {window} -b remove,fullscreen")
        x11(f"wmctrl -i -r {window} -e 0,{x},{y},{win_w},{win_h}")
        done.append(f"client{index if index > 1 else ''}: {win_w}x{win_h} at {x},{y}")
    return done


# ---- the server's console in a window ----------------------------------------
# The dedicated server has no window: it runs in the rig's tmux session. What it writes is shown in a
# terminal window that follows its log (the same lines as its console, and they stay when the server is
# restarted: one window for the whole session, with the terminal's own scrollback). Nothing typed there
# reaches the server (Ctrl+C in the real console would stop it in the middle of a run): `server send` types.

SERVER_WINDOW_TITLE = "DST server console (dst-debugger)"
SERVER_WINDOW_PID = config.RUN / "server_window.pid"
TERMINALS = ("xterm", "ghostty", "alacritty", "kitty", "foot", "gnome-terminal", "konsole")


def server_window_pid() -> int | None:
    """The process of the window, while it is open (the pid may have been reused: its command line must
    name the window)."""
    try:
        pid = int(SERVER_WINDOW_PID.read_text())
        if SERVER_WINDOW_TITLE in Path(f"/proc/{pid}/cmdline").read_text().replace("\0", " "):
            return pid
    except (OSError, ValueError):
        pass
    return None


def server_window_spot() -> tuple[int, int, int, int] | None:
    """Where the window goes: the left half of what the game windows leave free below them on their
    monitor. A game window that is covered runs at one frame a second (README, "The game window must stay
    visible"), so the window is never put over one. None: no room there, the desktop places it."""
    left, top, width, height = layout_area()
    bottom = top
    for index in client_pids():
        window = game_window(index)
        geometry = window_geometry(window) if window else None
        if geometry and left <= geometry[0] < left + width:
            bottom = max(bottom, geometry[1] + geometry[3])
    free = top + height - bottom
    if free < 300:
        return None
    return left, bottom, width // 2, free


def server_window_show() -> str:
    if server_window_pid():
        return "the server's window is open already"
    terminal = CFG.get("server_window_terminal") or next((name for name in TERMINALS if shutil.which(name)), None)
    if not terminal or not shutil.which(terminal):
        raise SystemExit(f"no terminal program found for the server's window (tried {', '.join(TERMINALS)}; "
                         f"name one as server_window_terminal in debugger.toml)")
    # errors stand out; every other line passes as it is
    follow = (f"tail -n 2000 -F {shlex.quote(str(config.server_log()))} 2>/dev/null | "
              f"GREP_COLORS='mt=01;31' grep --line-buffered --color=always -i -E 'error|assert|traceback|$'")
    title, name = SERVER_WINDOW_TITLE, Path(terminal).name
    font, size = str(CFG.get("server_window_font", "monospace")), str(CFG.get("server_window_font_size", 11))
    if name == "xterm":
        command = [terminal, "-T", title, "-n", title, "-u8", "-fa", font, "-fs", size, "-sl", "20000", "-sb",
                   "-rightbar", "-bg", "#14181c", "-fg", "#d8dee9", "-geometry", "150x36", "-e", "sh", "-c", follow]
    elif name == "ghostty":
        # (its own process: asked to open a window, the running instance would answer and this one exit)
        command = [terminal, f"--title={title}", "--gtk-single-instance=false", "-e", "sh", "-c", follow]
    elif name == "foot":
        command = [terminal, f"--title={title}", "sh", "-c", follow]
    elif name == "kitty":
        command = [terminal, "--title", title, "sh", "-c", follow]
    elif name == "gnome-terminal":
        command = [terminal, "--wait", f"--title={title}", "--", "sh", "-c", follow]
    else:
        command = [terminal, "--title", title, "-e", "sh", "-c", follow]
    environment = dict(os.environ)
    authority = x11_authority()
    if authority:
        environment["XAUTHORITY"] = authority
    environment.setdefault("DISPLAY", ":0")
    process = subprocess.Popen(command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    SERVER_WINDOW_PID.parent.mkdir(parents=True, exist_ok=True)
    SERVER_WINDOW_PID.write_text(f"{process.pid}\n")
    placed = ""
    if name == "xterm" and shutil.which("wmctrl"):
        # an X window: it can be put where it covers no game window
        window = None
        for _ in range(50):
            match = re.search(r"^(0x[0-9a-f]+) .*" + re.escape(title) + "$", x11("wmctrl -l"), re.M)
            if match:
                window = match.group(1)
                break
            time.sleep(0.1)
        spot = server_window_spot() if window else None
        if spot:
            x, y, width, height = spot
            x11(f"wmctrl -i -r {window} -e 0,{x},{y},{width},{height - 40}")    # (less the title bar)
            placed = f" at {x},{y}, {width} wide"
    return f"the server's console in a window ({name}{placed}); close it, or `server hide`"


def server_window_hide() -> str:
    pid = server_window_pid()
    if not pid:
        return "the server's window is not open"
    sh(f"kill {pid}", check=False)
    SERVER_WINDOW_PID.unlink(missing_ok=True)
    return "closed"


def screenshot(path: Path | None = None, width: int = 1280, index: int = 1) -> Path:
    window = game_window(index)
    if window is None:
        raise SystemExit(f"no game window found for client {index} (is it running?)")
    shots = config.RUN / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    if path is None:
        suffix = "" if index == 1 else f"-c{index}"
        path = shots / (time.strftime("%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}{suffix}.jpg")
    authority = x11_authority()
    result = sh((f"XAUTHORITY={shlex.quote(authority)} " if authority else "")
                + f"DISPLAY=${{DISPLAY:-:0}} xwd -silent -id {window} | "
                f"magick xwd:- -resize {int(width)}x\\> -quality 82 {shlex.quote(str(path))}", check=False)
    if result.returncode != 0 or not path.exists():
        raise SystemExit(f"screenshot failed: {result.stdout}")
    latest = shots / "latest.jpg"
    latest.unlink(missing_ok=True)
    latest.symlink_to(path.name)
    return path
