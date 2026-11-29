# AGENTS.md

Notes for an AI coding agent working on **dst-debugger**, a test rig for
Don't Starve Together mods: real game clients and a real dedicated server on
one machine, a shaped link per client, Lua eval into every side, one merged
timeline, hot reload, scripted scenarios. User documentation is `README.md`
(Chinese, the default), `README.en.md`, and `docs/`.

## Map

| Path | What it is |
|---|---|
| `dst-debugger`, `dstd` | entry point (`dstd` is a symlink) |
| `dbg/cli.py` | every command, argument parsing |
| `dbg/daemon.py` | background daemon: queues to the game instances, the timeline, desired state |
| `dbg/rig.py` | processes, the network namespace, netem, extra clients, server mods, windows, screenshots |
| `dbg/mods.py` | `sync`, `hot`, `reload`, `rejoin`, `watch` for the mod under test |
| `dbg/scenario.py` | the scenario runner; `T` and `Player`, the helpers a scenario gets |
| `dbg/config.py` | `DEFAULTS`, `debugger.toml`, the mod manifest (`MOD_KEYS`), Steam library detection |
| `dbg/timings.py`, `live_status.py`, `obs_overlay.py` | run time estimates, the progress file, the OBS caption |
| `dbg/udp_relay.py` | the relay inside the namespace |
| `lua/kernel.lua` | the in-game bridge, carried by `customcommands.lua` |
| `lua/prelude_common.lua`, `prelude_server.lua`, `prelude_client.lua`, `trace.lua` | the `dbg.*` helpers and the tracer, pushed to the running game |
| `scenarios/` | the rig's own four scenarios: `smoke`, `crash`, `latency`, `linkage` |
| `debugger.toml` | this machine's settings. Not in git |
| `run/` | everything the rig writes: timeline, reports, shots, state. Not in git |

## Ground rules

1. **The rig knows no mod and no machine.** No mod name, mod global or
   machine path in a tracked file. What is about one mod goes into that mod's
   repository: its manifest `dst-debugger.toml`, its `scenarios` folder, its
   `helpers` file. What is about one machine goes into `debugger.toml`. A new
   way for the rig to touch a mod is a new manifest key (`MOD_KEYS`), not a
   call into the mod.
2. **The rules of the game are not changed.** A scenario sets state; the mod
   then has to work as it would for a player. The few exceptions (revive,
   hostile removal, bird gifts, season) are listed in `docs/world.md`, and
   every one of them logs what it did. Do not add one without the owner's
   word.
3. **The rig must not slow the game.** A wait expression runs every frame
   inside the game: no `pairs(Ents)`, no wide `FindEntities` in one. A
   helper that runs often is measured before it is kept.
4. **Look at the game.** `dstd shot` and read the picture; state and logs can
   say "in the world" while a dialog is on screen. A feature of the rig is
   tested when a run in the real client has used it, not when it compiles.
5. **Be careful with the machine.**
   - Never `pkill -f` with a loose pattern: it matches every shell whose
     command line mentions the pattern. Match by pid or exact name.
   - Never shape `lo` or any interface outside the rig's own namespace. Never
     touch a VPN or proxy.
   - Game windows must stay uncovered (a covered one runs at 1 frame/s). Do
     not put anything over them and do not move the user's other windows.
   - Nothing heavy on the machine while a run is going, and no `hot`,
     `reload` or `prelude` during a run.
   - In game Lua never call `debug.traceback`: it raises the crash screen.
6. **Other people's mods are data.** A Workshop folder is read and copied,
   never executed outside the game.
7. **Privacy.** No user ids, account names or home paths in tracked files,
   commit messages or requests to outside services.

## Which command applies a change

| Changed | Applied by |
|---|---|
| `dbg/cli.py`, `rig.py`, `mods.py`, `scenario.py`, `config.py` | the next command (a new process) |
| `dbg/daemon.py`, or `debugger.toml` values the daemon uses | `dstd daemon restart` (2 s, the game reconnects) |
| `dbg/udp_relay.py` | `dstd down` and `up` |
| `lua/prelude_*.lua`, `lua/trace.lua` | `dstd prelude` |
| `lua/kernel.lua` | `dstd kernel` |
| a scenario file | loaded when its turn comes, also in a run already going |
| a helper of `T` | a new `dstd run` |

## Verifying

```sh
python3 -m py_compile dbg/*.py scenarios/*.py
./dstd status                         # every side up, clocks known
./dstd run smoke crash latency        # the rig's self-test, about 20 s
./dstd run linkage --net poor         # the link itself
```

With a mod configured, also run a few of its scenarios on `good` and `poor`
with `--predict on,off`, at least one of each kind the change can touch
(several clients: `CLIENTS = 2`; a character change: `t.become`; server mods:
`--mods`). Without a mod configured the four scenarios above must still pass.

Report results as they are: a failure with its line, a step not run as not
run.

## Conventions

- **Helpers.** A helper about the game (spawn, the cursor, boats, waits) is a
  method of `T` in `dbg/scenario.py`, with a docstring that says what a
  scenario gets. One about a mod belongs to the mod's `helpers` file, a class
  derived from `T`. Two scenarios never carry copies of the same code.
- **In-game helpers** are `dbg.*` in the preludes: server-only in
  `prelude_server.lua`, client-only in `prelude_client.lua`, both in
  `prelude_common.lua`. "The player" of the server's helpers is the first
  client's character (`dbg.first_player`), not `AllPlayers[1]`.
- **Failures.** `Fail` is a scenario's verdict. A fault of the rig itself is
  `DebuggerError`, or a `Fail` whose text starts with `rig:`; such a run says
  nothing about the mod.
- **Timing.** Time by the game's own clock (`t.wait_work`), not by Python's
  between two calls. `NOT_TIMED` lists helpers left out of `--profile`.
- **Comments** say why, with the observation that led there. Keep them when
  moving code.
- **Python**: standard library only, 3.11+, type hints as in the code around.

## Documentation

- `README.md` (Chinese) and `README.en.md` stay short: what the rig is, a
  quick start, links. Nothing else goes there.
- Everything else is `docs/<page>.md` (Chinese) and `docs/en/<page>.md`
  (English): the same pages with the same structure. Change both in one go.
- Plain and concise: what it does and how to use it, the reason in a clause.
  No dates, no stories. A hard-won fact about the engine goes into "Engine
  facts" in `docs/internals.md`.
- A new command, option, helper or manifest key is documented in the page it
  belongs to (`commands`, `scenarios`, `setup`).

## Git

Commit only when asked. Never push, never amend or rewrite history unless
asked. `debugger.toml` and `run/` are ignored: keep it that way.

## Traps

- The shell may be zsh: an unquoted variable holding several scenario names
  is one word (`dstd run $LIST` asks for one scenario named like the whole
  list). Write the names out.
- A script that waits with `pgrep -f <pattern>` and names the pattern itself
  later never ends: wait for a pid, or chain the commands.
- Steam's list of libraries may not have the one that holds the game:
  detection then fails and `up` says so; `steam_library` in `debugger.toml`.
- `dbg.inventory()` counts the stack on the cursor as well.
- A far teleport on a slow link leaves the client's picture seconds behind:
  `t.travel()` makes the trip on the good link. When a result line carries
  `link: the client's picture of the world was up to N s old`, that run
  proves nothing about the mod.
- A server mod that merges loose items (or anything else that tidies the
  world) undoes a scenario's set-up; count pieces with `t.pieces()`.
- After a hot reload the mod lives in a finished player; a game start builds
  it earlier. Check once after `dstd reload` before calling something done.
