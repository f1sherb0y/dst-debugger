# Commands

[中文](../commands.md)

Run `dstd <command> --help` for full options (`dstd` is shorthand for `dst-debugger`).

## Lifecycle

| Command | Description |
|---|---|
| `up [profile] [--clients N] [--character X] [--no-client]` | Start daemon, network namespace, server, and client(s); join and spawn |
| `up --caves` | [Caves](caves.md): a second shard is started and the players are taken underground |
| `up --host [--caves] [--character X]` | [Host mode](host.md): no dedicated server, client 1 hosts a world of its own (with `--caves`: one with caves) |
| `down [--nosave] [--quit-client]` | Save, stop server, remove namespace, stop daemon (host mode: save the world and go back to the main menu) |
| `status` (`st`) | Show running processes, state, and clock sync accuracy |
| `server start\|stop\|restart\|kill\|log\|send <line>` | Control the dedicated server; `send` runs a console command |
| `server show\|hide` | Open or close the server log terminal window |
| `server mods [on\|off <workshop-id> [option=value ..]]` | Manage other server mods (requires server restart) |
| `client start\|stop\|restart\|kill\|log [-c N]` | Control a specific client |
| `clients N` | Scale running clients (1–9) |
| `layout [monitor]` | Tile game windows side by side at equal size |
| `connect`, `disconnect` | Join the rig's server or return to the main menu |
| `daemon restart\|stop` | Control the background daemon (required after editing `dbg/*.py`) |
| `install`, `uninstall` | Write or remove the bootstrap in `customcommands.lua` |

## Lua debugging

| Command | Description |
|---|---|
| `c '<lua>'`, `c2` .. `c9` | Run Lua in a client |
| `s '<lua>'` | Run Lua on the server (with [caves](caves.md): the shard the players are in) |
| `eval master '<lua>'`, `eval caves '<lua>'` | Run Lua on the forest's shard / the caves' shard |
| `m '<lua>'` | Run Lua in the mod's environment on the client |
| `wait <role> '<expr>'` | Block until expression is truthy (checked every game tick) |

Use `-f <file>` to read code from a file; expression return values are printed. In-game helpers live under the global `dbg` table (`dbg.near`, `dbg.give`, `dbg.state`, etc.; see `lua/prelude_*.lua`).

## Mod sync & reload

| Changed | Command | Time |
|---|---|---|
| Files under manifest `hot` paths | `hot` | ~0.6 s |
| Other mod files | `reload` (reloads world from last save; `--save` saves first) | ~13 s |
| Same, without touching the server | `rejoin` (client disconnects and rejoins) | ~25 s |
| `lua/prelude_*.lua`, `lua/trace.lua` | `prelude` | instant |
| `lua/kernel.lua` | `kernel` | instant |
| `dbg/*.py` | `daemon restart` | ~2 s |

- `watch`: Run `hot` on every file save (`--auto` triggers `reload` when required).
- `sync`: Validate and copy files only.
- `save`: Save the world.
- `debug on|off`: Toggle mod debug mode (`dev_init` / `dev_reset`).

`hot` validates changed files with `luac -p` and checks `modinfo.lua` in a restricted environment first; a broken module leaves the running mod intact.

> Hot reload rebuilds state on an already-loaded player, which differs from a cold start. Verify once after `reload` before treating a result as final.

## Observing

| Command | Description |
|---|---|
| `shot [-c N]` | Capture the game window (works even if covered); prints file path |
| `ui` | Print the screen stack and visible text |
| `logs [-n N] [-m MARK] [-g RE] [-x RE] [-r role] [-f]` | View the merged timeline |
| `mark NAME` | Insert a named marker in the timeline |

## Network

| Command | Description |
|---|---|
| `net` | Show each client's profile, address, and measured ping |
| `net <profile>` | Set profile for all clients: `off`, `good`, `medium`, `poor`, `awful` |
| `net <delay> [jitter] [loss]` | Custom values for all clients (ms, ms, %) |
| `net c2 poor`, `net c good c2 awful` | Set profiles per client |
| `predict on\|off` | Toggle Lag Compensation for this session (does not alter saved settings) |

## Scenarios

| Command / Option | Description |
|---|---|
| `run --list` | List all scenarios with their first-line summary |
| `run <name ..>\|all` | Run selected or all scenarios |
| `--predict on,off` | Run once per Lag Compensation mode |
| `--net good,poor` | Run once per profile; `good:poor` sets per-client profiles |
| `--mods workshop-<id>,..\|none` | Inject server mods for scenarios that specify none |
| `--repeat N` | Repeat each run N times |
| `--keep` | Keep reports for passing runs too |
| `--log FILE` | Write full output to file while printing summaries to terminal |
| `--skip-passed LOG,..` | Skip runs that passed in previous logs (resume a matrix) |
| `--dry` | Print plan and time estimate without running |
| `--profile` | Show time breakdown per run |
| `-v` | Stream each step live |
| `timings [word ..]` | Show recorded run durations (used for estimates) |
