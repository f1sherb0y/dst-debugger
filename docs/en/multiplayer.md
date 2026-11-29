# Several clients, other server mods

[中文](../multiplayer.md)

## Several clients

Up to nine real game clients against the one server:

```sh
dst-debugger clients 3            # two more start, join and pick a character
dst-debugger up --clients 3       # the same, from nothing
dst-debugger c2 'ThePlayer.prefab'
dst-debugger shot -c 3
dst-debugger logs -r c2
dst-debugger net c2 poor
dst-debugger layout [monitor]     # equal-sized windows side by side
dst-debugger client stop -c 3     # `clients 1` stops all the extra ones
```

`hot`, `reload` and `debug` act on every client that runs the mod.

In a scenario, `CLIENTS = 2` at the top brings that many clients into the
world and `t.player(2)` is client 2 with its character (`.arena()`, `.give()`,
`.spawn_row()`, `.client()`, `.mod()`, `.server()`, `.teleport_to()`). "The
player" of the server's helpers is the first client's character.

How it works:

- The first client is the normal one, started through Steam. Every further
  one is another process of the same game with its own settings folder.
- A server refuses a second connection from the same user id. An extra client
  therefore runs from a shadow copy of the game (`run/emu/c<n>/`) with the
  Goldberg Steam Emulator and a Steam id of its own. **This sidesteps Steam's
  one-session-per-licence rule and is outside Steam's terms: local offline
  testing only.** It works only because the rig's server is an offline LAN
  cluster; extra clients have no Klei account (no skins, nothing online).
- Extra clients need a first client that runs under Proton.

## Other mods on the server

To test against another mod:

```sh
dst-debugger server mods on workshop-1234567890
dst-debugger server mods on workshop-1234567890 some_option=5
dst-debugger server mods off workshop-1234567890
dst-debugger server mods            # what is on
dst-debugger server restart         # mods load at the server's start
```

A Workshop mod is copied from the Steam library's Workshop folder: subscribe
to it in Steam first. The rig writes the server's `modoverrides.lua` and gives
every client that needs the mod a copy.

A mod that is not there, or whose code runs on the server only although its
`modinfo.lua` asks every client to have it, is described in `debugger.toml`:

```toml
[server_mod_install."workshop-1234567890"]
source = "~/dst-servermods/workshop-1234567890"
server_only = true
```

(`steamcmd +login anonymous +workshop_download_item 322330 <id> +quit` fetches
a mod without subscribing.)

In scenarios:

| | |
|---|---|
| `SERVER_MODS = {"workshop-<id>": {}}` in the file | the scenario runs with exactly these (options as in `modoverrides.lua`) |
| `SERVER_MODS_NOT = ("workshop-<id>",)` | it runs with what the others run with, less these |
| `run --mods workshop-<id>,..` or `--mods none` | for the scenarios that name none |

The runner restarts the server when a scenario's turn comes and other mods
are running, and runs scenarios that ask for the same together.
