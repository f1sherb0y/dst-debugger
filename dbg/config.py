"""Paths and settings for the dst-debugger rig.

Nothing here is about one machine or one mod: what differs on a machine goes
into ``debugger.toml`` next to the ``dst-debugger`` script (see
``debugger.example.toml``), and what a mod under test needs of the rig comes
from a ``dst-debugger.toml`` in that mod's own repository (its manifest; see
``mod_manifest`` below).
"""
from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / "run"
LUA = ROOT / "lua"

DEFAULTS = {
    # The Steam library folder that holds the game (the one with steamapps/common/Don't Starve Together).
    # "" = found by itself: the libraries Steam knows (libraryfolders.vdf) are searched for app 322330.
    # The environment variable STEAM_LIBRARY overrides both.
    "steam_library": "",
    "daemon_port": 18765,
    "cluster": "DSTDebugger",
    "server_port": 10998,      # the real dedicated server, on the host
    "expose_port": 10999,      # the shaped relay endpoint clients connect to
    # The caves (`dst-debugger up --caves`): a second shard of the same cluster. Its own game port, the
    # relay endpoint for it, and the port the two shards talk to each other on (on 127.0.0.1).
    "caves_port": 11001,       # (a LAN-only server takes a port from 10998 to 11018 and no other)
    "caves_expose_port": 11000,
    "shard_port": 10888,
    "host_ip": "10.99.0.1",
    "ns_ip": "10.99.0.2",
    "netns": "dstq",
    # appended to every shaped link's netem rule. "rate 1gbit" keeps the packets
    # of a link in order (netem then sends each one after the one before it);
    # without it a jitter delays every packet on its own and shuffles them.
    "netem_extra": "",
    "tmux_session": "dst-debugger",
    # Host mode (`dst-debugger up --host`): the server name of the world the client hosts. The save slot
    # of that name is loaded; when there is none, a new world is made in the next free slot.
    "host_world": "dst-debugger host",
    # The server's console in a terminal window (`dst-debugger server show`): opened with the server when
    # true. The terminal program ("" = the first found of xterm, ghostty, alacritty ..: an xterm is an X
    # window and can be put below the game windows) and, for xterm, its font.
    "server_window": False,
    "server_window_terminal": "",
    "server_window_font": "monospace",
    "server_window_font_size": 11,
    # the caption for a stream (dbg/obs_overlay.py): the OBS text source that shows run/live_status.txt
    "obs": {
        "source": "dst-debugger status",
        "url": "ws://127.0.0.1:4455",
        "config": "",              # OBS's obs-websocket config.json ("" = the Flatpak's, then the native one)
        "font": "Noto Sans CJK SC",
        "font_size": 22,
        "position": [16, 160],     # in the scene on air, from its top left
    },
    "character": "wilson",
    # Klei user ids (KU_...) that are admins on the rig's server: yours, to use the console in a client
    "admins": [],
    "default_profile": "good",
    # which of [mods.<name>] the commands and scenario runs mean when `--mod` is not given
    # ("" = the only one there is)
    "default_mod": "",
    # Mods the rig's server runs besides the mods under test, to test against
    # them: modname -> its configuration options ({} for the defaults). A
    # Workshop mod (workshop-<id>) is copied from the Steam library's Workshop
    # folder (subscribe to it there); any other needs "source". Also switched
    # with `dst-debugger server mods on|off` (kept in run/server_mods.json);
    # the server must be restarted afterwards.
    "server_mods": {},
    # how the rig gets a server mod that is not simply in the Steam library's Workshop folder, by its game
    # name: "source" (a folder; relative to the rig's folder, ~ is the home folder), "server_only" (its
    # code runs on the server only though its modinfo asks every client to have it), "local_name" (a plain
    # folder name without "workshop-", copied to server and clients so an unsubscribed all-client mod loads)
    "server_mod_install": {},
    # The mods under test: [mods.<name>] with `repo`, the mod's working copy (relative to the rig's folder,
    # ~ is the home folder). Everything else the rig needs to know about the mod is read from
    # <repo>/dst-debugger.toml, the mod's own manifest (MOD_KEYS below); a key given here as well wins.
    "mods": {},
}

# What a mod tells the rig about itself in <repo>/dst-debugger.toml (or under [mods.<name>] of debugger.toml).
# Paths are relative to the mod's repository; "Lua" is run inside the mod's own environment on a client.
MOD_KEYS = {
    "modname": "the game's name of the mod: the folder it is loaded from (workshop-<id>, or a folder of mods/)",
    "release": "files and folders of the repository that make up the mod as it is shipped",
    "dist": "where `sync` builds that release (a folder in the repository)",
    "deploy": "where the game loads the mod from; {steam_library} is filled in. Default: the Workshop folder "
              "of a workshop-<id> modname, the game's mods/<modname> otherwise",
    "hot": "paths a hot reload can pick up; a change anywhere else needs `dst-debugger reload`",
    "reload": "Lua that rebuilds the mod after a hot reload; returns true, or false and an error",
    "dev_init": "Lua run at every world entry and after a reload (debug mode on, say)",
    "dev_reset": "Lua that undoes dev_init (`dst-debugger debug off`)",
    "ready": "Lua that returns true once the mod is loaded and can be used (after a character change)",
    "busy": "Lua that returns true while the mod is at work: t.wait_idle(), t.wait_work(), `run --profile`",
    "stop": "Lua that ends whatever the mod is doing; the local `reason` (a string) says why. Run between "
            "scenarios and by t.stop()",
    "net_changed": "Lua run when a scenario run switches the network profile (drop what was measured)",
    "scenarios": "folder of the mod's own scenarios (Python files with run(t))",
    "helpers": "Python file with the mod's own scenario helpers: a class T (and Player) derived from "
               "dbg.scenario's",
}
MANIFEST = "dst-debugger.toml"

# one-way values; in-game RTT is about twice the delay
PROFILES = {
    "off": (0, 0, 0.0),
    "good": (20, 5, 0.0),
    "medium": (80, 20, 0.5),
    "poor": (200, 60, 2.0),
    "awful": (400, 150, 5.0),
}


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def path_of(text, base: Path) -> Path:
    """A path of the configuration: ~ is the home folder, a relative one is relative to `base`."""
    path = Path(os.path.expanduser(str(text)))
    return path if path.is_absolute() else base / path


def mod_manifest(repo: Path) -> dict:
    """What the mod in `repo` says about itself (MOD_KEYS): its dst-debugger.toml, {} when it has none."""
    path = repo / MANIFEST
    if not path.is_file():
        return {}
    with path.open("rb") as handle:
        found = tomllib.load(handle)
    unknown = sorted(set(found) - set(MOD_KEYS))
    if unknown:
        raise SystemExit(f"{path}: unknown key(s) {', '.join(unknown)} (known: {', '.join(MOD_KEYS)})")
    return found


def load() -> dict:
    cfg = DEFAULTS
    path = ROOT / "debugger.toml"
    if path.exists():
        with path.open("rb") as handle:
            cfg = _merge(cfg, tomllib.load(handle))
    # every mod under test: its own manifest first, then what debugger.toml says about it
    mods = {}
    for name, local in cfg["mods"].items():
        if "repo" not in local:
            raise SystemExit(f"debugger.toml: [mods.{name}] needs `repo`, the folder of the mod's working copy")
        repo = path_of(local["repo"], ROOT).resolve()
        mods[name] = _merge(mod_manifest(repo), dict(local, repo=str(repo)))
    return dict(cfg, mods=mods)


CFG = load()

GAME_APP = "322330"      # Don't Starve Together
SERVER_APP = "343050"    # Don't Starve Together Dedicated Server


def steam_libraries() -> list[Path]:
    """The library folders Steam knows on this machine (libraryfolders.vdf of every Steam found)."""
    homes = ["~/.steam/steam", "~/.steam/root", "~/.local/share/Steam", "~/.steam/debian-installation",
             "~/.var/app/com.valvesoftware.Steam/.local/share/Steam", "~/snap/steam/common/.local/share/Steam",
             "~/Library/Application Support/Steam"]
    found: list[Path] = []
    for home in homes:
        root = Path(os.path.expanduser(home))
        listing = root / "steamapps" / "libraryfolders.vdf"
        try:
            text = listing.read_text(errors="replace")
        except OSError:
            continue
        for folder in [str(root), *re.findall(r'"path"\s+"([^"]+)"', text)]:
            library = Path(folder.replace("\\\\", "/")).resolve()
            if library not in found and (library / "steamapps").is_dir():
                found.append(library)
    return found


def steam_library(app: str, named: str = "") -> Path:
    """The library folder that holds `app`: the one named (configuration or environment), or the one of
    Steam's libraries that has the app installed."""
    if named:
        return Path(os.path.expanduser(named))
    libraries = steam_libraries()
    for library in libraries:
        if (library / "steamapps" / f"appmanifest_{app}.acf").is_file():
            return library
    # not installed anywhere Steam knows: the commands that need the game say so when they look for it
    return libraries[0] if libraries else Path(os.path.expanduser("~/.local/share/Steam"))


STEAM_LIBRARY = steam_library(GAME_APP, os.environ.get("STEAM_LIBRARY") or CFG["steam_library"])
STEAMAPPS = STEAM_LIBRARY / "steamapps"
SERVER_LIBRARY = steam_library(SERVER_APP, os.environ.get("STEAM_LIBRARY") or CFG["steam_library"])
CLIENT_DIR = STEAMAPPS / "common" / "Don't Starve Together"
SERVER_DIR = SERVER_LIBRARY / "steamapps" / "common" / "Don't Starve Together Dedicated Server"
SERVER_BIN_DIR = SERVER_DIR / "bin64"
SERVER_BIN = "dontstarve_dedicated_server_nullrenderer_x64"

PROTON_PREFIX = STEAMAPPS / "compatdata" / "322330" / "pfx"
PROTON_KLEI = PROTON_PREFIX / "drive_c/users/steamuser/Documents/Klei/DoNotStarveTogether"
NATIVE_KLEI = Path.home() / ".klei" / "DoNotStarveTogether"

# The game client runs under Proton here; the dedicated server is native.
CLIENT_IS_PROTON = PROTON_KLEI.is_dir()
CLIENT_KLEI = PROTON_KLEI if CLIENT_IS_PROTON else NATIVE_KLEI
SERVER_KLEI = NATIVE_KLEI
CLUSTER_DIR = SERVER_KLEI / CFG["cluster"]
SHARD_DIR = CLUSTER_DIR / "Master"
CAVES_DIR = CLUSTER_DIR / "Caves"

DAEMON_URL = f"http://127.0.0.1:{CFG['daemon_port']}"
TIMELINE = RUN / "timeline.log"
STATE_FILE = RUN / "state.json"


def client_user_dir() -> Path | None:
    """The per-user directory (numeric id) that holds client.ini."""
    if not CLIENT_KLEI.is_dir():
        return None
    candidates = [p for p in CLIENT_KLEI.iterdir()
                  if p.is_dir() and p.name.isdigit() and (p / "client.ini").exists()]
    if not candidates:
        return None
    return max(candidates, key=lambda p: (p / "client.ini").stat().st_mtime)


def client_log() -> Path:
    return CLIENT_KLEI / "client_log.txt"


def server_log() -> Path:
    return SHARD_DIR / "server_log.txt"


def caves_log() -> Path:
    return CAVES_DIR / "server_log.txt"


def game_path(path: Path, proton: bool) -> str:
    """How the game process must spell a host path."""
    text = str(path)
    return "Z:" + text if proton else text


def mod_names() -> list[str]:
    return list(CFG["mods"])


def default_mod() -> str | None:
    """The mod the commands mean when none is named: `default_mod`, or the only one configured."""
    if CFG["default_mod"]:
        return CFG["default_mod"]
    names = mod_names()
    return names[0] if len(names) == 1 else None


def mod(name: str | None = None) -> dict:
    """The mod under test called `name` (default: default_mod()), its paths made whole."""
    name = name or default_mod()
    if name is None:
        raise SystemExit("no mod under test is configured: add [mods.<name>] with `repo` to debugger.toml "
                         "(see debugger.example.toml)" if not CFG["mods"] else
                         f"several mods are configured ({', '.join(CFG['mods'])}): say which with --mod, "
                         f"or set default_mod in debugger.toml")
    try:
        spec = dict(CFG["mods"][name])
    except KeyError:
        raise SystemExit(f"unknown mod '{name}' (known: {', '.join(CFG['mods']) or 'none'})")
    spec["name"] = name
    repo = spec["repo"] = Path(spec["repo"])
    if not spec.get("modname"):
        raise SystemExit(f"mod '{name}': `modname` is not set (in {repo / MANIFEST}, or under [mods.{name}] "
                         f"of debugger.toml)")
    modname = spec["modname"]
    deploy = spec.get("deploy") or (
        "{steam_library}/steamapps/workshop/content/" + GAME_APP + "/" + modname[len("workshop-"):]
        if modname.startswith("workshop-") else
        "{steam_library}/steamapps/common/Don't Starve Together/mods/" + modname)
    spec["deploy"] = path_of(deploy.format(steam_library=STEAM_LIBRARY), repo)
    spec["dist"] = path_of(spec.get("dist") or f"dist/{repo.name}", repo)
    spec.setdefault("release", ["modinfo.lua", "modmain.lua", "scripts"])
    spec.setdefault("hot", ["scripts/"])
    for key in ("scenarios", "helpers"):
        spec[key] = path_of(spec[key], repo) if spec.get(key) else None
    return spec


def mod_or_none(name: str | None = None) -> dict | None:
    """mod(), or None when no mod under test is configured (the rig's own scenarios need none)."""
    if name is None and default_mod() is None and not CFG["mods"]:
        return None
    return mod(name)
