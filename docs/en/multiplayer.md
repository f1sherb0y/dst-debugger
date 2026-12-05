# Multiplayer & Server Mods

[中文](../multiplayer.md)

## Multi-client

Run up to 9 real game clients against a single dedicated server:

```sh
dstd clients 3            # Scale up to 3 clients, join, and pick characters
dstd up --clients 3       # Start from scratch with 3 clients
dstd c2 'ThePlayer.prefab'
dstd shot -c 3
dstd logs -r c2
dstd net c2 poor
dstd layout [monitor]     # Tile windows side by side
dstd client stop -c 3     # `clients 1` stops all extra clients
```

`hot`, `reload`, and `debug` apply to every client running the mod.

In scenarios, set `CLIENTS = 2` at the top of the file to bring up that many clients. `t.player(2)` returns the handle for client 2 (`.arena()`, `.give()`, `.spawn_row()`, `.client()`, `.mod()`, `.server()`, `.teleport_to()`). Server-side helpers default to client 1's character.

Details and constraints:
- Client 1 launches normally through Steam; extra clients run as separate processes with isolated settings directories.
- Because DST rejects duplicate user IDs, extra clients run from shadow copies (`run/emu/c<n>/`) using Goldberg Steam Emulator with distinct Steam IDs. **This bypasses Steam's one-session-per-licence rule and is for local offline LAN testing only.** Extra clients have no Klei account (no skins, no online services).
- Extra clients require client 1 to run under Proton.

## Other server mods

```sh
dstd server mods on workshop-1234567890
dstd server mods on workshop-1234567890 some_option=5
dstd server mods off workshop-1234567890
dstd server mods            # Show enabled mods
dstd server restart         # Mods load on server start
```

Workshop mods are copied from the Steam library's Workshop folder (subscribe in Steam first). The rig writes `modoverrides.lua` and distributes copies to clients that require them.

For mods outside the Workshop folder, or mods whose code only runs server-side despite `all_clients_require_mod`, configure them in `debugger.toml`:

```toml
[server_mod_install."workshop-1234567890"]
source = "~/dst-servermods/workshop-1234567890"
server_only = true
```

For unsubscribed Workshop mods that also run client code (`all_clients_require_mod = true`), Steam hides unsubscribed `workshop-*` folders on client 1. Set `local_name` (a plain folder name without `workshop-`) so the rig copies it to the server and all clients under that name and cleans it up when switched off:

```toml
[server_mod_install."workshop-1234567890"]
source = "~/dst-servermods/1234567890"
local_name = "my_test_mod"
```

You can download without subscribing via `steamcmd +login anonymous +workshop_download_item 322330 <id> +quit`, or enable a local folder directly with `dstd server mods on <local_name> source=<dir>`.

In scenarios:

| Setting | Description |
|---|---|
| `SERVER_MODS = {"workshop-<id>": {}}` | Run this scenario with exactly these mods (options match `modoverrides.lua`) |
| `SERVER_MODS_NOT = ("workshop-<id>",)` | Inherit global mods minus the excluded ones |
| `dstd run --mods workshop-<id>,..\|none` | Default server mods for scenarios that specify none |

The runner groups scenarios by required server mods and restarts the server only when the set changes.
