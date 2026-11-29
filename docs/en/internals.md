# How it works

[中文](../internals.md)

```
 game client ──UDP──▶ relay in netns dstq, netem ──▶ dedicated server
 client2, client3 .. ─▶ (own address, own netem band) ─▶
        │  customcommands.lua → lua/kernel.lua          │  same kernel
        └──────── HTTP long poll, 127.0.0.1:18765 ──────┤
                                          dst-debugger daemon (tmux: dst-debugger)
                                                        ▲
                                           dst-debugger CLI / scenarios
```

- **No bridge mod.** The game runs `customcommands.lua` at every Lua start, on
  the client and on the dedicated server. `install` writes a stub there that
  carries `lua/kernel.lua`: a long-poll loop that evals what the daemon hands
  it and ships prints, results and state back. With the daemon down the
  kernel only retries a local connection every two seconds.
- **Preludes.** `lua/prelude_common.lua`, `prelude_<role>.lua` and `trace.lua`
  are pushed whenever a side says hello, so helpers and tracers change without
  a restart.
- **Desired state.** The daemon keeps the client where you want it: connects
  from the main menu, picks the character, answers dialogs that stand in the
  way, rejoins after a server restart.
- **Mods describe themselves** in their own `dst-debugger.toml`
  ([setup](setup.md)).
- **One clock.** Every side stamps with its own clock; the daemon maps them
  to one wall clock using the moment `os.time()` ticks over.

Security: the kernel executes Lua sent by whatever listens on
`127.0.0.1:18765`. Fine on a development machine; run `dst-debugger uninstall`
before using the game for anything else.

## Layout

```
dst-debugger, dstd     entry point
dbg/cli.py             commands                 dbg/daemon.py    queues, timeline, desired state
dbg/rig.py             processes, namespace     dbg/mods.py      sync / hot / reload / watch
dbg/scenario.py        scenario runner, T       dbg/api.py       Python client of the daemon
dbg/config.py          settings, mod manifest   dbg/timings.py   run time estimates
dbg/udp_relay.py       the relay                dbg/live_status.py, obs_overlay.py   progress caption
lua/kernel.lua         in-game bridge           lua/prelude_*.lua, trace.lua   pushed helpers
scenarios/             the rig's own scenarios  run/             timeline, reports, state (not in git)
```

## Engine facts (build 763928)

- `debug.traceback` is the engine's error reporter: calling it raises the
  crash screen, even inside `xpcall`.
- An uncaught error in a scheduled task aborts `Update` before the tick is
  recorded as seen: the same tick, and the same error, runs again every frame.
- An error inside `customcommands.lua` on a dedicated server makes world
  generation fail with an empty message.
- `io.open` only accepts paths inside the game's data tree.
- `TheSim:QueryServer` callbacks arrive on a ~200 ms pump: one eval costs
  about 0.2 s. Waits run every frame inside the game and do not pay that.
- `TheSim:GetRealTime()` has one-second resolution. `os.clock()` is wall time
  on Windows builds (Proton too) and CPU time on Linux.
- Alt+Tab away from the game leaves Alt held as far as the game knows: every
  click resolves to "inspect" until the focused game sees Alt pressed and
  released. The client prelude recognises this and makes the game ignore it
  (`status`: `stuck=FORCE_INSPECT(ignored)`).
- The engine calls `WallUpdate` through a cached reference: replacing the
  global does nothing. `HandleUserCmdQueue` is looked up every frame.
- An empty dedicated server stops ticking; `WallUpdate` keeps running.
- `EntityScript:AddComponent` caches component classes in a file-local table;
  a hot reload has to clear that entry.
- A dedicated server handles one client tick's worth of RPCs per frame, and
  discards what exceeds 20 queued per player (`Rate limiting RPCs from ..`).
  `rpc<` in the timeline is the arrival, before that queue.
- `Inventory:DestroyContents()` removes one item from each stack, not the
  stack; `dbg.empty_inventory()` does it properly.
- `-nosound` on the command line crashes the client while it loads prefabs.
- The game reaches mods as `../mods`, does not list symlinked directories
  there, and hides `workshop-*` folders Steam does not report as subscribed.
- XWayland game windows can be moved with `wmctrl -i -r <id> -e 0,x,y,w,h`.

## Not done yet

- Host mode (a client hosting its own world).
- Extra clients for a first client that does not run under Proton.
- A different delay per direction of one link.
- Real mouse drags in scenarios.
