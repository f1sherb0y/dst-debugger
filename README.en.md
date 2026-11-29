# dst-debugger

[中文](README.md)

A test rig for Don't Starve Together mods: a real game client and a real
dedicated server on one machine, a link between them with adjustable delay,
jitter and loss, and scripted scenarios that test your mod automatically.

## What it does

- **One command to start**: `dst-debugger up` starts the server and the game,
  joins the world and picks a character. No clicks.
- **Lua in the game**: in the client, in the server, inside the mod's own
  environment.
- **Hot reload**: a change is live in the running game about 0.6 s later.
- **One timeline**: what the client and the server each did, merged into one
  millisecond log.
- **A shaped network**: every client has its own link, from `good` (about
  40 ms) to `awful` (about 800 ms, 5% loss).
- **Several clients**: up to nine real clients against one server.
- **Scenarios**: written in Python, run once per Lag Compensation mode and
  link; a failure leaves the timeline and a screenshot.
- **Errors do not end the session**: a Lua error raises no error screen; fix
  the file and hot reload.

## Quick start

```sh
cp debugger.example.toml debugger.toml    # this machine's settings, see below
./dst-debugger up                         # start everything, about 80 s
./dst-debugger status                     # what is running
./dst-debugger c 'ThePlayer.prefab'       # Lua in the client
./dst-debugger s '#AllPlayers'            # Lua in the server
./dst-debugger shot                       # a picture of the game window
./dst-debugger logs -n 20                 # the last 20 lines of the timeline
./dst-debugger hot                        # hot reload the mod's changes
./dst-debugger run smoke latency          # run scenarios
./dst-debugger down                       # save and stop everything
```

`dstd` is short for `dst-debugger`.

## Your mod

The rig knows no particular mod; a mod describes itself. Two places:

In the rig's `debugger.toml`, where the mod's repository is:

```toml
[mods.mymod]
repo = "../MyMod"
```

At the root of the mod's repository, a `dst-debugger.toml`:

```toml
modname = "workshop-1234567890"           # the folder the game loads the mod from
release = ["modinfo.lua", "modmain.lua", "scripts"]
hot     = ["scripts/mymod/"]              # paths a hot reload may pick up
reload  = "return MyMod.Reload()"         # Lua that rebuilds the mod after a hot reload
scenarios = "test/rig/scenarios"          # the mod's own scenarios
```

## A scenario

```python
"""Three trees are chopped."""

def run(t):
    t.arena()                                   # a clean arena and character
    t.give("axe")
    trees = t.spawn_row("evergreen", 3)
    ids = [e["id"] for e in trees]
    t.wait_replicated(ids)                      # the client has the trees too
    t.mod(f"return MyMod.Chop({ids})")          # Lua inside the mod's environment
    t.wait_work("...all stumps...", 60, "the trees to be chopped")
```

```sh
./dst-debugger run chop --predict on,off --net good,poor
```

## Documentation

| | |
|---|---|
| [Setup](docs/en/setup.md) | requirements, `debugger.toml`, the mod manifest `dst-debugger.toml` |
| [Commands](docs/en/commands.md) | every command at a glance |
| [Seeing what happens](docs/en/observing.md) | screenshots, the timeline, the server console, error recovery |
| [Network](docs/en/network.md) | profiles, a link per client, how old the client's picture is |
| [Several clients, other server mods](docs/en/multiplayer.md) | several players, testing against other server mods |
| [Scenarios](docs/en/scenarios.md) | writing scenarios, helpers, long runs |
| [What the rig does to the world](docs/en/world.md) | auto-revive, hostile removal and the other few exceptions |
| [How it works](docs/en/internals.md) | structure, layout, engine facts |
| [AGENTS.md](AGENTS.md) | notes for AI coding agents |

## Requirements

Linux; the game and its dedicated server installed through Steam; Python
3.11+ (no third-party packages); `tmux`, `ip`/`tc` (with `sudo`), `luac`.
See [Setup](docs/en/setup.md).

## Good to know

- Game windows must stay visible: a fully covered window runs at one frame a
  second and looks like a terrible network.
- Extra clients use a Steam emulator to get around the one-session-per-account
  rule. That is outside Steam's terms: local offline testing only.
- The rig writes a bootstrap into the game's `customcommands.lua` that
  executes Lua sent from `127.0.0.1:18765` on this machine. Run
  `dst-debugger uninstall` when you are not using it.
