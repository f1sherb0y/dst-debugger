# Scenarios

[中文](../scenarios.md)

A scenario is a Python file defining `run(t)`. The server sets up state, the client triggers mod behavior, and the scenario asserts the server-side outcome within a timeout. The runner executes each scenario across the requested Lag Compensation × network profile matrix.

Mod scenarios live in the mod's repository (`scenarios` in `dst-debugger.toml`). Four built-in scenarios in `scenarios/` self-test the rig without a mod: `smoke`, `crash`, `latency`, and `linkage`.

```python
"""Chop three trees."""                    # first line shown by `run --list`

def run(t):
    t.arena()                                  # fresh player at home, cleared ground, day
    t.give("axe")
    trees = t.spawn_row("evergreen", 3, spacing=3, dx=3, dz=2, stage=1)
    ids = [e["id"] for e in trees]             # network IDs (identical on both sides)
    t.wait_replicated(ids)                     # wait for client replication
    t.mod(f"return MyMod.Chop({ids})")         # eval Lua in mod environment
    seconds = t.wait_work("...all stumps...", 60, "all trees to be chopped")
    t.metrics["chop"] = f"{seconds:.1f}s"      # appended to result line
    t.wait_idle(15)
```

```sh
dstd run chop --predict on,off --net good,poor
```

```
PASS  chop           predict=on  net=good     11.5s  chop=6.8s
FAIL  chop           predict=off net=poor     62.1s  timed out after 60.0s waiting for all trees to be chopped
```

On failure, the runner prints the most frequent suspects (discarded clicks, dropped actions, failed performs, Lua errors) and saves `run/reports/<stamp>-<name>/` containing the timeline, symptom summary, screenshot, screen text, and pace log. Pass `--keep` to retain reports for passing runs too.

## Module settings

| Variable | Description |
|---|---|
| `CLIENTS = 2` | Number of clients required |
| `SERVER_MODS = {...}`, `SERVER_MODS_NOT = (...)` | Server mods (see [Multiplayer & Server Mods](multiplayer.md)) |
| `EXPECT_CRASHES = True` | Expect Lua errors during the run |

## Helpers

### Interaction & assertions

| Helper | Description |
|---|---|
| `t.server(lua)`, `t.client(lua)`, `t.mod(lua)` | Eval Lua on server, client, or in mod environment and return result |
| `t.wait_server(expr, timeout, what)`, `t.wait_client(..)` | Poll every game frame until truthy; returns elapsed seconds |
| `t.wait_work(expr, timeout, what)` | Same, for mod-driven outcomes: fails immediately if the mod stops being `busy` before the condition holds (tick-timed) |
| `t.wait_idle(timeout)`, `t.busy()`, `t.stop()` | Control mod lifecycle (uses manifest `busy` and `stop`) |
| `t.check(condition, message)` | Fail the scenario with `message` if false |
| `t.step(text)` | Write a step marker to the timeline (printed live with `-v`) |
| `t.metrics[name] = value` | Append a custom metric to the result line |
| `t.mark(name)`, `t.lines(mark, grep=, role=)` | Mark the timeline and query entries after it as `(epoch_ms, tag, text)` |
| `t.shot(label)` | Save a screenshot with the run (never fails a run) |
| `t.refusals(reset=False)` | Count server-refused actions grouped by action ID |

### World setup

| Helper | Description |
|---|---|
| `t.arena(clear=16, phase="day")` | Reset character at home, clear ground, set clock phase |
| `t.give(prefab, count)`, `t.equip(prefab)` | Give item to inventory / equip to hand or head |
| `t.hold(prefab, count, uses=)`, `t.clear_cursor()`, `t.cursor_count()` | Manage the stack held on the cursor |
| `t.wear_pack(prefab)`, `t.pack(prefab, count)`, `t.packed(prefab)`, `t.fill_pockets(leave=0)` | Equip a pack and manage its contents |
| `t.spawn_row(prefab, count, spacing, dx, dz, **opts)` | Spawn a row of entities offset from home; returns entity dicts |
| `t.wait_replicated(ids)` | Wait until the client has replicated the given network IDs |
| `t.pieces(prefab, radius=20)` | Count loose items around the player (summing stack sizes) |
| `t.travel(x, z)` | Teleport far away on the `good` link, then restore the scenario's link |
| `t.put_on_boat()`, `t.leave_boat(boat)` | Place a boat on nearby open sea and board / disembark |
| `t.night_fire()` | Place a lit fire pit at home |
| `t.become(character)` | Temporarily switch client 1's character (restored on exit) |
| `t.straight_camera()` | Align camera to world axes (restored on exit) |
| `t.player(n)` | Handle for client `n` (see [Multiplayer & Server Mods](multiplayer.md)) |

- `from dbg.scenario import each, existing, lua, Fail` provides ID-list expression builders, Python-to-Lua literal escaping, and the failure exception.
- In-game `dbg.*` helpers (`dbg.by_id`, `dbg.near`, `dbg.count`, `dbg.inventory`, `dbg.spawn`, `dbg.teleport`, `dbg.darkness`, `dbg.refusals`, `dbg.light_watch`, `dbg.anim_watch`, etc.) are defined in `lua/prelude_*.lua`.

Guidelines:
- Avoid placing targets on a straight line through the player—walking head-on into an obstacle stalls (`spawn_row` defaults to `dz=2`).
- Client keyboard input is isolated during runs so held keys cannot alter click semantics.

## Mod-specific helpers

Point `helpers` in `dst-debugger.toml` to a Python file defining a subclass `T` of `dbg.scenario.T`:

```python
from dbg.scenario import T as RigT, lua

class T(RigT):
    def chop(self, ids):
        self.wait_replicated(ids)
        return self.mod(f"return MyMod.Chop({lua(ids)})")

    def cleanup(self):                    # called automatically after every scenario
        self.mod("MyMod.ResetOptions()")
        super().cleanup()
```

To extend `t.player(n)`, define `T.Player` subclassing `dbg.scenario.Player`.

## Long runs

- `--log FILE`: Write full output to a file while keeping result summaries on stdout.
- `--skip-passed a.log,b.log`: With the same arguments, skip runs that passed in previous logs.
- `--dry`: Print the execution plan and per-link time estimates (based on `run/timings.json`; inspect with `dstd timings`).
- `--profile`: Break down elapsed time by mod work (`busy`), helpers, sleeps, and runner overhead. If mod work is under 50%, trim setup.
- Progress updates `run/live_status.txt` every second; `python3 -m dbg.obs_overlay` displays it in OBS (`[obs]` in `debugger.toml`; `--remove` to delete).
