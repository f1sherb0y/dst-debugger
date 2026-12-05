# Internals

[中文](../internals.md)

## Architecture

```mermaid
flowchart LR
    c1["Game Client 1"]
    cn["Clients 2..9"]
    relay["UDP Relay (netns dstq, per-client netem)"]
    srv["Dedicated Server"]
    daemon["dst-debugger daemon (tmux)"]
    cli["CLI / Python Scenarios"]

    c1 -- UDP --> relay
    cn -- UDP --> relay
    relay -- UDP --> srv

    c1 -- "HTTP long poll (127.0.0.1:18765)" --> daemon
    cn -- "HTTP long poll (127.0.0.1:18765)" --> daemon
    srv -- "HTTP long poll (127.0.0.1:18765)" --> daemon
    cli --> daemon
```

- **No bridge mod**: Both client and dedicated server execute `customcommands.lua` on every Lua init. `dstd install` writes a stub that loads `lua/kernel.lua`—an HTTP long-poll loop executing Lua from the daemon and streaming back prints, return values, and state. When the daemon is offline, the kernel simply retries every 2 s.
- **Pushed preludes**: `lua/prelude_common.lua`, `prelude_<role>.lua`, and `trace.lua` are pushed on every handshake, so helpers and tracers update without restarting the game.
- **Desired-state loop**: The daemon keeps clients in the target state—joining from the main menu, picking a character, dismissing blocking dialogs, and rejoining after server restarts.
- **Unified clock**: Each side timestamps with its own clock; the daemon aligns them to wall time using `os.time()` tick-overs.

> **Security**: The kernel executes any Lua sent from `127.0.0.1:18765`. Run `dstd uninstall` when not developing.

## Layout

```
dst-debugger, dstd     CLI entry point
dbg/cli.py             subcommands & args        dbg/daemon.py    queues, timeline, desired state
dbg/rig.py             processes & netns         dbg/mods.py      sync / hot / reload / watch
dbg/scenario.py        scenario runner, T/Player dbg/api.py       Python daemon client
dbg/config.py          config & mod manifest     dbg/timings.py   duration tracking & estimates
dbg/udp_relay.py       in-netns UDP relay        dbg/live_status.py, obs_overlay.py  progress & OBS
lua/kernel.lua         in-game long-poll bridge  lua/prelude_*.lua, trace.lua  pushed helpers & tracer
scenarios/             built-in self-tests       run/             timeline, reports, state (gitignored)
```

## Engine facts (build 763928)

- `debug.traceback` triggers the crash screen even inside `xpcall`.
- An uncaught error in a scheduled task aborts `Update` before the tick is marked done, re-running the same tick and error every frame.
- Errors in `customcommands.lua` on a dedicated server cause world generation to fail with an empty message.
- `io.open` only accepts paths inside the game's data tree.
- `TheSim:QueryServer` callbacks pump every ~200 ms (~0.2 s per eval); in-game `wait` expressions check every frame and avoid this cost.
- `TheSim:GetRealTime()` has 1-second resolution; `os.clock()` is wall time on Windows/Proton and CPU time on native Linux.
- Alt+Tab leaves Alt stuck as far as the game knows (all clicks become "inspect") until focused again and Alt is pressed/released. The client prelude detects and ignores this (`status`: `stuck=FORCE_INSPECT(ignored)`).
- The engine caches its reference to `WallUpdate` (replacing the global does nothing); `HandleUserCmdQueue` is looked up every frame.
- An empty dedicated server stops ticking, while `WallUpdate` keeps running.
- `EntityScript:AddComponent` caches component classes in a file-local table; hot reload must clear that entry.
- A dedicated server processes one client tick's RPCs per frame and drops queued RPCs beyond 20 per player (`Rate limiting RPCs from ..`). `rpc<` in the timeline is logged before queueing.
- `Inventory:DestroyContents()` removes one item per stack rather than the full stack; use `dbg.empty_inventory()`.
- Passing `-nosound` crashes the client during prefab loading.
- The save index (`ShardSaveGameIndex`) is valid only in the Lua state of the main menu; world generation runs in another Lua state where it is empty and marked `invalid`, so every slot looks free there.
- A host has no RPCs: a click its state graph does not take is not dropped but performed as a failure on the spot (`EntityScript:PushBufferedAction`). Clicks during the wind-up of tool work (the tags `prechop`, `premine` and the like, without `busy`) are of that kind.
- A local-only dedicated server takes a game port from 10998 to 11018 and no other: with another one it does not fail, it listens on 10999.
- A client that changes shard is told the other shard's own port and makes the connection from its next Lua state (`MigrateToServer` → `StartNextInstance`). A master forwards a joining client to the shard its character was saved in within a few frames of the join. Both go round a relay unless the port is rewritten in that call, and the rewrite has to be in place when the Lua state starts: it is the kernel's (`dbg.relay`), with its map kept in the game's own storage.
- Hosting a world with caves keeps the client on the main menu under `LaunchingServerPopup` for half a minute while the game's two servers start (`TheSystemService:StartDedicatedServers`); starting another world there stops them. A world without caves leaves the menu at once.
- The game loads mods via `../mods`, ignores symlinked directories, and hides `workshop-*` folders not reported as subscribed by Steam.
- When returning to the main menu or validating a Workshop item, Steam may partially overwrite files in `workshop/content/322330/<id>` back to the published revision (leaving a mixed tree); `status` and `run` compare `dist/` against the deploy folder and stop early when they diverge.
- XWayland game windows can be moved/resized via `wmctrl -i -r <id> -e 0,x,y,w,h`.

## Not yet supported

- Server mods or further clients on a hosted world (host mode itself: [Host mode](host.md)).
- Extra clients when client 1 runs natively on Linux (non-Proton).
- Asymmetric latency per direction on a single link.
- Real mouse drags in scenarios (single clicks can use the virtual mouse, `t.point` / `t.press`: see [Writing scenarios](scenarios.md)).
