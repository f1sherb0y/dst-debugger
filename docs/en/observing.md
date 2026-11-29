# Seeing what happens

[中文](../observing.md)

## Look at the game

- `dst-debugger shot` takes a picture of the game window. Look at it: state
  and logs can say "in the world" while the screen shows a dialog.
- `dst-debugger ui` prints the screen stack and the visible text.

## The timeline

`dst-debugger logs` is one merged, millisecond-stamped log of every side
(`C` client, `C2` .., `S` server, `=` the rig), also written to
`run/timeline.log`.

```
03:48:37.607 C [t] DoAction CHOP evergreen#103486 w/axe#103470 -> ok sg=idle
03:48:37.970 C [t] rpc> LeftClick CHOP 213.43 225.66 evergreen#103486 true 10
03:48:37.993 S [t] rpc< LeftClick CHOP 213.43 225.66 evergreen#118402 true 10
03:48:37.993 S [t] DoAction CHOP evergreen#118402 w/axe#118400 -> ok sg=run
03:48:38.027 S [t] sg run -> chop_start [working]
03:48:38.527 S [t] perform CHOP evergreen#118402 w/axe#118400 -> OK
```

It holds everything either side prints, and the tracer's `[t]` lines
(`lua/trace.lua`):

| Line | Meaning |
|---|---|
| `rpc>` / `rpc<` | an RPC the client sends / the server receives (walking RPCs only with `dbg.trace.walk = true`) |
| `DoAction .. -> ok \| DROPPED busy sg=.. \| DROPPED duplicate` | what `PlayerController:DoAction` decided, on both sides |
| `click L CHOP -> NO MATCH (server resolved lmb=..)` | the server discarded a click: its own action for that click was another |
| `push` / `perform .. -> OK \| FAIL reason` / `clear` | the life of a buffered action, silent cancels included |
| `sg a -> b [tags]` | a state graph transition of the player |
| `flag ok\|failed` (server), `flag seen ..` (client) | an action result, and when the client saw it |

With several clients the server's lines say whose they are (`S [t] <C2> ..`).

Stamps come from each side's own clock, mapped to one wall clock by the
daemon; `status` shows how well (`clock=±5ms`). The client's clock has 1 ms
steps, the Linux server's 17 ms (frames within a tick).

## The server's console

The server runs in the rig's tmux session (`tmux attach -t dst-debugger`,
window `server`). `dst-debugger server show` opens a terminal window that
follows its log, with scrollback and errors in red; `server_window = true` in
`debugger.toml` opens it with the server. Nothing typed there reaches the
server (`server send <line>` does). An xterm is placed below the game windows,
never over one. The window stays through server restarts; `down` closes it.

## Errors do not end the session

While the rig is connected, a Lua error does not raise the game's error
screen: the error is recorded, printed to the timeline
(`[dst-debugger] CRASH #n (recovering): ..`), shown over the player's head and
counted in `status`, and the game carries on. A scenario in which it happens
fails. Fix the file and `hot` it in.

- An error in a scheduled task: the task is skipped and logged, the tick
  finishes.
- An error on every update: logged a few times a second; the game stays
  controllable.

`dbg.autorecover = false` brings the stock error screen back. If one gets
through (`status` says `CRASHED`), `client restart` rejoins in about 40 s.
With the daemon down none of this is active.

## Keep the game windows visible

On GNOME/Wayland a game window that is fully covered or minimised runs at
about one frame a second. Everything the client does and sees is then seconds
late, which looks exactly like a terrible network. Scenarios check the pace
first and refuse to run; `shot` fails too. Put the windows where nothing
covers them (`dst-debugger layout [monitor]`).

## The rig must not slow the game

A server under 30 frames a second handles clicks late. Wait expressions run
every frame inside the game, so keep them cheap: no `pairs(Ents)`, no
`FindEntities` over hundreds of units.

- Every wait expression is timed; one that averages over 0.5 ms a frame is
  printed under the result (`SLOW WAIT ..`).
- Every run measures the pace of all sides and writes it to `pace.txt` in the
  report. Three seconds with the server under 30 frames/s, or a client under
  20 ticks/s, void the run: it fails with `rig: ..`.
- Nothing heavy should run on the machine during a run.
