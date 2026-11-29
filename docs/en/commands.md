# Commands

[中文](../commands.md)

`dst-debugger <command> --help` shows every option. `dstd` is the same program.

## Life cycle

| Command | What it does |
|---|---|
| `up [profile] [--clients N] [--character X] [--no-client]` | start the daemon, the shaped link, the server and the game; join and spawn |
| `down [--nosave] [--quit-client]` | save, stop the server, remove the namespace, stop the daemon |
| `status` (`st`) | what runs, in which state, how well each clock is known |
| `server start\|stop\|restart\|kill\|log\|send <line>` | the dedicated server; `send` types a console line |
| `server show\|hide` | the server's console in a terminal window |
| `server mods [on\|off <workshop-id> [option=value ..]]` | other mods on the server (restart the server afterwards) |
| `client start\|stop\|restart\|kill\|log [-c N]` | one game client |
| `clients N` | run N game clients (1 to 9) |
| `layout [monitor]` | equal-sized game windows side by side |
| `connect`, `disconnect` | join the rig's server, or go back to the main menu |
| `daemon restart\|stop` | the background daemon (after a change in `dbg/*.py`) |
| `install`, `uninstall` | write or remove the bootstrap in `customcommands.lua` |

## Lua in the game

| Command | What it does |
|---|---|
| `c '<lua>'`, `c2` .. `c9` | Lua in a client |
| `s '<lua>'` | Lua in the server |
| `m '<lua>'` | Lua inside the environment of the mod under test, on the client |
| `wait <role> '<expr>'` | block until the expression is truthy (checked every tick in the game) |

`-f file` reads the code from a file. An expression's value is printed; in
the game the rig's helpers are in the global `dbg` (`dbg.near`, `dbg.give`,
`dbg.state` ..: `lua/prelude_*.lua`).

## The mod under test

| After a change in | Command | Time |
|---|---|---|
| a path the manifest lists as `hot` | `hot` | ~0.6 s |
| anything else of the mod | `reload` (world reload; rolls back to the last save, `--save` saves first) | ~13 s |
| the same, without touching the server | `rejoin` (the client leaves and comes back) | ~25 s |
| `lua/prelude_*.lua`, `lua/trace.lua` | `prelude` | instant |
| `lua/kernel.lua` | `kernel` | instant |
| `dbg/*.py` | `daemon restart` | 2 s |

`watch` runs `hot` on every save (`--auto`: a world reload when a file needs
one). `sync` only validates and copies. `save` saves the world. `debug on|off`
switches the mod's own debug output (`dev_init` / `dev_reset`).

`hot` validates first: `luac -p` on what changed, and `modinfo.lua` is run in
the nearly empty environment the game gives it. A module that fails to load
leaves the running mod in place.

A hot reload is not a game start: it rebuilds the mod inside a finished
player. Before calling something measured, run it once after `reload`.

## Looking

| Command | What it does |
|---|---|
| `shot [-c N]` | a picture of the game window (works while it is covered); prints the path |
| `ui` | the screen stack and the visible text |
| `logs [-n N] [-m MARK] [-g RE] [-x RE] [-r role] [-f]` | the merged timeline of all sides |
| `mark NAME` | a named marker in the timeline |

## Network

| Command | What it does |
|---|---|
| `net` | each client's profile, address and measured ping |
| `net <profile>` | everyone: `off`, `good`, `medium`, `poor`, `awful` |
| `net <delay> [jitter] [loss]` | everyone: ms, ms, % |
| `net c2 poor`, `net c good c2 awful` | per client |
| `predict on\|off` | the game's Lag Compensation, this session only |

## Scenarios

| Command | What it does |
|---|---|
| `run --list` | every scenario with the first line of its description |
| `run <name ..>\|all` | run scenarios |
| `--predict on,off` | once per Lag Compensation mode |
| `--net good,poor` | once per link; `good:poor` gives each client its own |
| `--mods workshop-<id>,..\|none` | server mods for the scenarios that name none |
| `--repeat N` | each run N times |
| `--keep` | keep the report of passing runs too |
| `--log FILE` | everything into the file, result lines to the terminal too |
| `--skip-passed LOG,..` | skip what passed in those logs (take up a stopped matrix) |
| `--dry` | the plan and its expected time; runs nothing |
| `--profile` | where each run's time went |
| `-v` | every step as it happens |
| `timings [word ..]` | what each run took before (the source of time estimates) |
