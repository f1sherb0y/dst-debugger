# Setup

[中文](../setup.md)

## Requirements

- **OS**: Linux (Wayland or X11; game windows run as X windows under XWayland).
- **Game**: Steam installation of Don't Starve Together and its Dedicated Server (client may run under Proton; server is native).
- **Python**: 3.11+; the core rig uses stdlib only (optional `python3 -m dbg.obs_overlay` requires `websockets`, recommended `>= 14`).
- **System tools**: `tmux`, `ip`/`tc` (iproute2, with `sudo`), `luac` (Lua 5.1), and `steam` on `PATH`.
- **Optional**: `xwd` + ImageMagick (`magick`) for screenshots; `wmctrl` + `xrandr` for window layout; `xterm` for the server log window.

## First launch

```sh
git clone <this repository> && cd dst-debugger
cp debugger.example.toml debugger.toml   # edit for your machine
./dstd up                                # ~80 s on first launch
```

`dstd up` injects the bootstrap into `customcommands.lua` (removable via `dstd uninstall`), creates the `DSTDebugger` test cluster and network namespace, starts the server and client, joins the world, and picks a character.

`dstd` is shorthand for `dst-debugger`.

## After a game update

Steam updates the game client when it is next launched (`dstd client restart` is such a launch); the dedicated server is a Steam app of its own and is updated on Steam's schedule. Until both are on one build the client cannot join: `dstd status` and `dstd up` say `build mismatch`. To update the server at once:

```sh
HOME=/tmp/steamcmd-home steamcmd +force_install_dir "<library>/steamapps/common/Don't Starve Together Dedicated Server" \
         +login anonymous +app_update 343050 +quit
```

(Or update it from the Steam client UI; running `steamcmd` with your normal `HOME` on Linux overwrites `~/.local/share/Steam/config/libraryfolders.vdf` and drops secondary Steam libraries until re-added under Steam → Settings → Storage.)

The cluster, its mods and the bootstrap live outside that folder and are kept. What an update changed in the game's rules shows in a diff of `data/databundles/scripts.zip` of the two builds.

## `debugger.toml` (machine config)

Not tracked in git. Any key from `DEFAULTS` in `dbg/config.py` can be set; paths may start with `~` or be relative to the repo root.

| Key | Description | Default |
|---|---|---|
| `steam_library` | Steam library containing the game | Auto-detected from Steam's library list; `STEAM_LIBRARY` env var takes precedence |
| `admins` | Klei user IDs (`KU_...`) granted server admin | none |
| `character` | Character picked on join | `wilson` |
| `default_profile` | Network profile on fresh start | `good` |
| `host_ip`, `ns_ip` | Subnet for the network namespace | `10.99.0.1`, `10.99.0.2` |
| `server_window` | Open the server log terminal automatically | `false` |
| `host_world` | Name of the [host mode](host.md) test world (its slot is found by this name) | `dst-debugger host` |
| `[mods.<name>] repo` | Path to a mod repository under test | none |
| `default_mod` | Default mod when `--mod` is omitted | The sole configured mod |
| `[server_mod_install."workshop-<id>"]` | `source` folder and `server_only` flag for server mods outside Workshop | none |
| `[obs]` | OBS text source for stream captions | see `dbg/config.py` |

- If the game cannot be found, `up` will ask you to set `steam_library`.
- If a VPN routes `10.0.0.0/8` and blocks client connections, change `host_ip`/`ns_ip` and run:
  `sudo ip netns del dstq && ./dstd daemon restart && ./dstd server restart && ./dstd up`.

## `dst-debugger.toml` (mod manifest)

Place at the root of the mod repository. `debugger.toml` only points to the repo:

```toml
[mods.mymod]
repo = "../MyMod"
```

Example manifest:

```toml
# MyMod/dst-debugger.toml
modname   = "workshop-1234567890"
release   = ["modinfo.lua", "modmain.lua", "scripts"]
hot       = ["scripts/mymod/"]
reload    = "return MyMod.Reload()"
busy      = "return MyMod.working"
stop      = "MyMod.Stop(reason)"
scenarios = "test/rig/scenarios"
helpers   = "test/rig/helpers.py"
```

All paths are relative to the mod repository. Lua snippets run inside the mod's environment on the client (with access to mod globals and `GLOBAL`).

| Key | Description |
|---|---|
| `modname` | Folder name loaded by the game (`workshop-<id>` or a folder in `mods/`). **Required** |
| `release` | Files and directories included in the release |
| `dist` | Output directory for `sync` (default `dist/<repo name>`) |
| `deploy` | Deploy target (Workshop folder for `workshop-<id>`, else `mods/<modname>`; supports `{steam_library}`) |
| `hot` | Paths eligible for hot reload; other changes require `reload` |
| `reload` | Lua snippet to rebuild mod state after hot reload; returns `true`, or `false, err` |
| `dev_init`, `dev_reset` | Lua run on every world entry (e.g. enabling debug logs) and its undo |
| `ready` | Lua returning `true` when the mod is ready |
| `busy` | Lua returning `true` while the mod is active |
| `stop` | Lua to abort current mod work; local `reason` holds the cause |
| `net_changed` | Lua run when a scenario switches network profile |
| `scenarios` | Directory containing the mod's scenarios |
| `helpers` | Python file defining the mod's scenario helpers |

Keys specified under `[mods.<name>]` in `debugger.toml` override the manifest (useful for machine-specific `deploy` paths).
