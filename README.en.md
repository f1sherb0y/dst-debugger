<p align="center">
  <img src="docs/logo.png" width="140" alt="dst-debugger logo" />
</p>

<h1 align="center">dst-debugger</h1>

<p align="center">
  An automated testing and debugging tool for Don't Starve Together mods.<br/>
  <a href="README.md">中文</a>
</p>

## Features

- **Mod hot reload**: Code changes take effect in ~0.6 s; Lua errors do not trigger the crash screen.
- **Lua debugging interface**: Run Lua in the client, server, or mod environment and read back results.
- **Multi-client**: Run up to 9 real clients against one dedicated server on a single machine.
- **Network simulation**: Independent latency, jitter, and packet loss per client (~40 ms to ~800 ms / 5% loss).
- **CLI + Python interface**: Drive debugging from the CLI, and write automated Python scenarios across Lag Compensation (on/off) × network profiles.

## Quick start

> **Requirements**: Linux, Steam installation of DST and its dedicated server, Python 3.11+ (stdlib only), `tmux`, `ip`/`tc` (with `sudo`), `luac`. See [Setup](docs/en/setup.md).

```sh
# Configure and start (~80 s on first launch; dstd is shorthand for dst-debugger)
cp debugger.example.toml debugger.toml
./dstd up
./dstd status

# Debug live
./dstd c 'ThePlayer.prefab'       # Eval Lua in the client
./dstd s '#AllPlayers'            # Eval Lua on the server
./dstd shot                       # Capture the game window
./dstd logs -n 20                 # Last 20 lines of the timeline
./dstd hot                        # Hot reload mod changes

# Run scenarios and stop
./dstd run smoke latency          # Run built-in scenarios
./dstd down                       # Save and stop
```

## Connect your mod

1. Point `debugger.toml` to your mod repository:

```toml
[mods.mymod]
repo = "../MyMod"
```

2. Add `dst-debugger.toml` at the root of your mod repository:

```toml
modname   = "workshop-1234567890"         # Folder name loaded by the game
release   = ["modinfo.lua", "modmain.lua", "scripts"]
hot       = ["scripts/mymod/"]            # Hot-reloadable paths
reload    = "return MyMod.Reload()"       # Rebuild function after hot reload
scenarios = "test/rig/scenarios"          # Mod's scenarios directory
```

## Write a scenario

```python
"""Chop three trees."""

def run(t):
    t.arena()                                       # Clean arena and character
    t.give("axe")
    trees = t.spawn_row("evergreen", 3)
    ids = [e["id"] for e in trees]
    t.wait_replicated(ids)                          # Wait for client replication
    t.mod(f"return MyMod.Chop({ids})")              # Trigger mod logic
    t.wait_work("...check stumps...", 60, "all three trees chopped")
```

```sh
./dstd run chop --predict on,off --net good,poor
```

## Documentation

| Doc | Description |
|---|---|
| [Setup](docs/en/setup.md) | Requirements, `debugger.toml`, mod manifest `dst-debugger.toml` |
| [Commands](docs/en/commands.md) | Subcommands and options |
| [Observing](docs/en/observing.md) | Screenshots, timeline, server console, error recovery |
| [Network](docs/en/network.md) | Profiles, per-client links, client staleness detection |
| [Multiplayer & Server Mods](docs/en/multiplayer.md) | Multi-client testing, other server mods |
| [Host mode](docs/en/host.md) | No dedicated server: the client hosts its own world |
| [Caves](docs/en/caves.md) | A second shard: scenarios run underground |
| [Scenarios](docs/en/scenarios.md) | Writing scenarios, helpers, long runs |
| [World Changes](docs/en/world.md) | Auto-revive, hostile cleanup, and other exceptions |
| [Internals](docs/en/internals.md) | Architecture, layout, engine quirks |
| [AGENTS.md](AGENTS.md) | Guidelines for AI coding agents |

## Notes

- **Keep game windows visible**: A fully occluded window drops to 1 FPS, which looks like severe lag.
- **Multi-client caveat**: Extra clients use a Steam emulator to bypass the one-session-per-account limit; local offline testing only.
- **Uninstall**: Injects a bootstrap snippet into `customcommands.lua` that executes Lua from `127.0.0.1:18765`. Run `./dstd uninstall` to remove it.
