# Setup

[中文](../setup.md)

## Requirements

- Linux with Wayland or X11 (the game windows are X windows under XWayland).
- Don't Starve Together and its Dedicated Server, installed through Steam.
  The client may run under Proton; the server is the native one.
- Python 3.11 or newer. No Python packages (only `python3 -m dbg.obs_overlay`
  needs `websockets`).
- `tmux`, `ip` and `tc` (iproute2) with `sudo`, `luac` (Lua 5.1), `steam` on
  the `PATH`.
- For screenshots `xwd` and ImageMagick (`magick`); for window layout
  `wmctrl` and `xrandr`; `xterm` for the server console window (optional).

## First start

```sh
git clone <this repository> && cd dst-debugger
cp debugger.example.toml debugger.toml     # then edit: see below
./dst-debugger up
```

`up` needs no clicks. It writes its bootstrap into the game's
`customcommands.lua` (`dst-debugger install`; `uninstall` removes it), creates
a test cluster (`DSTDebugger`), a network namespace for the shaped link, starts
the server, launches the game through Steam, joins and picks a character.
From nothing to "in the world" takes about 80 s.

`dstd` is a short alias of `dst-debugger`.

## `debugger.toml`: this machine

Not in git. Every key of `DEFAULTS` in `dbg/config.py` can be set; a path may
start with `~` or be relative to the rig's folder.

| Key | Meaning | Default |
|---|---|---|
| `steam_library` | the Steam library that holds the game | found from Steam's own list of libraries; `STEAM_LIBRARY` in the environment overrides |
| `admins` | Klei user ids (`KU_...`) that are admins on the rig's server | none |
| `character` | the character the rig picks | `wilson` |
| `default_profile` | the network profile of a fresh start | `good` |
| `host_ip`, `ns_ip` | the rig's own subnet | `10.99.0.1`, `10.99.0.2` |
| `server_window` | open the server's console in a terminal window | `false` |
| `[mods.<name>] repo` | the working copy of a mod under test | none |
| `default_mod` | which mod a command means without `--mod` | the only one |
| `[server_mod_install."workshop-<id>"]` | `source` (a folder) and `server_only` for a server mod that is not in the Workshop folder | none |
| `[obs]` | the OBS text source of the stream caption | see `dbg/config.py` |

If the game is not found, `up` says so: set `steam_library`.

If a VPN routes 10.0.0.0/8, the client cannot reach the rig: set another
subnet, then `sudo ip netns del dstq`, `dst-debugger daemon restart`,
`dst-debugger server restart`, `dst-debugger up`.

## `dst-debugger.toml`: the mod

At the root of the mod's repository, so it travels with the mod. `debugger.toml`
only names the repository:

```toml
[mods.mymod]
repo = "../MyMod"
```

```toml
# MyMod/dst-debugger.toml
modname = "workshop-1234567890"
release = ["modinfo.lua", "modmain.lua", "scripts"]
hot     = ["scripts/mymod/"]
reload  = "return MyMod.Reload()"
busy    = "return MyMod.working"
stop    = "MyMod.Stop(reason)"
scenarios = "test/rig/scenarios"
helpers   = "test/rig/helpers.py"
```

Paths are relative to the mod's repository. "Lua" runs inside the mod's own
environment on a client (its globals and `GLOBAL` are visible).

| Key | Meaning |
|---|---|
| `modname` | the folder the game loads the mod from (`workshop-<id>`, or a folder of `mods/`). Required |
| `release` | files and folders that make up the shipped mod |
| `dist` | where `sync` builds the release (default `dist/<repo name>`) |
| `deploy` | where the game loads the mod from (default: the Workshop folder for `workshop-<id>`, else the game's `mods/<modname>`); `{steam_library}` is filled in |
| `hot` | paths a hot reload may pick up; anything else needs `reload` |
| `reload` | Lua that rebuilds the mod after a hot reload; returns `true`, or `false` and an error |
| `dev_init`, `dev_reset` | Lua run at every world entry (debug output on, say), and its undo |
| `ready` | Lua that returns true once the mod can be used |
| `busy` | Lua that returns true while the mod is at work |
| `stop` | Lua that ends what the mod is doing; the local `reason` says why |
| `net_changed` | Lua run when a run switches the network profile |
| `scenarios` | folder of the mod's scenarios |
| `helpers` | Python file with the mod's own scenario helpers |

A key given under `[mods.<name>]` in `debugger.toml` as well wins (for a
`deploy` that differs on one machine).
