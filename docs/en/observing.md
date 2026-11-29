# Observing

[中文](../observing.md)

## Screen & UI

- `dstd shot [-c N]`: Capture the game window. State and logs can report "in the world" while a dialog is blocking the screen—check screenshots when diagnosing issues.
- `dstd ui`: Print the screen stack and visible text.

## Merged timeline

`dstd logs` merges all sides into a single millisecond-stamped log (also written to `run/timeline.log`), prefixed by source: `C`/`C2`.. (clients), `S` (server), `=` (the rig).

```
03:48:37.607 C [t] DoAction CHOP evergreen#103486 w/axe#103470 -> ok sg=idle
03:48:37.970 C [t] rpc> LeftClick CHOP 213.43 225.66 evergreen#103486 true 10
03:48:37.993 S [t] rpc< LeftClick CHOP 213.43 225.66 evergreen#118402 true 10
03:48:37.993 S [t] DoAction CHOP evergreen#118402 w/axe#118400 -> ok sg=run
03:48:38.027 S [t] sg run -> chop_start [working]
03:48:38.527 S [t] perform CHOP evergreen#118402 w/axe#118400 -> OK
```

Along with normal game `print` output, the tracer (`lua/trace.lua`) emits `[t]` events:

| Event | Meaning |
|---|---|
| `rpc>` / `rpc<` | RPC sent by client / received by server (walking RPCs require `dbg.trace.walk = true`) |
| `DoAction .. -> ok \| DROPPED busy sg=.. \| DROPPED duplicate` | `PlayerController:DoAction` decision on either side |
| `click L CHOP -> NO MATCH (server resolved lmb=..)` | Server discarded a click because it resolved a different action |
| `push` / `perform .. -> OK \| FAIL reason` / `clear` | Buffered action lifecycle, including silent cancels |
| `sg a -> b [tags]` | Player StateGraph transition |
| `flag ok\|failed` (server), `flag seen ..` (client) | Action result and when the client observed it |

With multiple clients, server lines tag the target client (`S [t] <C2> ..`).

Timestamps come from each side's clock mapped to wall time by the daemon; `dstd status` reports accuracy (`clock=±5ms`). Client resolution is 1 ms; Linux server resolution is 17 ms.

## Server console

The server runs in tmux (`tmux attach -t dst-debugger`, window `server`).

- `dstd server show` opens a terminal tailing the server log (with scrollback and red errors; set `server_window = true` to open automatically).
- Typing in that window does not reach the server; use `dstd server send <line>` instead.
- The terminal is placed below game windows so it never covers them; it persists across server restarts and closes on `down`.

## Lua error recovery

While the daemon is connected, Lua errors do not trigger the crash screen:

1. Logged to the timeline (`[dst-debugger] CRASH #n (recovering): ..`);
2. Displayed above the player's head and counted in `dstd status`;
3. The game keeps running (though any active scenario fails).

Behavior:
- **Scheduled task errors**: Task is skipped and logged; the tick finishes normally.
- **Per-frame update errors**: Rate-limited to a few logs per second; the game stays controllable.

Set `dbg.autorecover = false` to restore the vanilla crash screen. If an error slips through (`status` shows `CRASHED`), `dstd client restart` rejoins in ~40 s.

## Visibility & performance constraints

- **Keep game windows visible**: On GNOME/Wayland, a fully occluded or minimized window drops to ~1 FPS, making client input and replication lag by seconds. Scenarios check pace before running and refuse if throttled; use `dstd layout [monitor]` to tile windows cleanly.
- **Keep wait expressions cheap**: `wait` expressions run every frame inside the game—avoid `pairs(Ents)` or wide `FindEntities`.
  - Waits averaging over 0.5 ms/frame print `SLOW WAIT ..`.
  - Every run records pace to `pace.txt`. If the server stays under 30 FPS or a client under 20 ticks/s for 3 s, the run is voided with `rig: ..`.
  - Avoid heavy background load on the machine during runs.
