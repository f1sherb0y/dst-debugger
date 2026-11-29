# Scenarios

[中文](../scenarios.md)

A scenario is a Python file with `run(t)`. The server builds a situation, the
client does what is under test through the mod, and the scenario checks what
the server then has, within a time bound. It runs against the live rig, once
per combination of Lag Compensation and link.

The mod's scenarios live in the mod's repository (`scenarios` in its
`dst-debugger.toml`). The four in this repository's `scenarios/` test the rig
and need no mod: `smoke`, `crash`, `latency`, `linkage`.

```python
"""Three trees are chopped."""            # first line: shown by `run --list`

def run(t):
    t.arena()                                  # fresh player at home, cleared ground, morning
    t.give("axe")
    trees = t.spawn_row("evergreen", 3, spacing=3, dx=3, dz=2, stage=1)
    ids = [e["id"] for e in trees]             # network ids: the same on both sides
    t.wait_replicated(ids)                     # the client has them too
    t.mod(f"return MyMod.Chop({ids})")         # Lua inside the mod's environment
    seconds = t.wait_work("...all stumps...", 60, "all trees to be chopped")
    t.metrics["chop"] = f"{seconds:.1f}s"      # shown in the result line
    t.wait_idle(15)
```

```sh
dst-debugger run chop --predict on,off --net good,poor
```

```
PASS  chop           predict=on  net=good     11.5s  chop=6.8s
FAIL  chop           predict=off net=poor     62.1s  timed out after 60.0s waiting for all trees to be chopped
```

A failure prints the lines that repeat most among the usual suspects
(discarded clicks, dropped actions, failed performs, errors) and leaves
`run/reports/<stamp>-<name>/`: the timeline of the run, those symptoms, a
picture of the game, the text on screen and the pace of every side. `--keep`
keeps it for passing runs too.

## Module settings

| At the top of the file | Meaning |
|---|---|
| `CLIENTS = 2` | the scenario needs this many clients |
| `SERVER_MODS = {...}`, `SERVER_MODS_NOT = (...)` | server mods ([multiplayer](multiplayer.md)) |
| `EXPECT_CRASHES = True` | Lua errors during the run are expected |

## Helpers

Talking to the game:

| Helper | What it does |
|---|---|
| `t.server(lua)`, `t.client(lua)`, `t.mod(lua)` | run Lua on the server, in the client, inside the mod's environment; returns the value |
| `t.wait_server(expr, timeout, what)`, `t.wait_client(..)` | until the expression is truthy; checked every frame in the game, returns the seconds |
| `t.wait_work(expr, timeout, what)` | the same for a result the mod at work is to bring about: fails at once when the mod is done (`busy`) and the result is not there. Timed to the tick |
| `t.wait_idle(timeout)`, `t.busy()`, `t.stop()` | the mod under test: wait until it is done, ask, end it (`busy` and `stop` of its manifest) |
| `t.check(condition, message)` | fail the scenario with the message |
| `t.step(text)` | a note in the timeline (printed with `-v`) |
| `t.metrics[name] = value` | shown in the result line |
| `t.mark(name)`, `t.lines(mark, grep=, role=)` | the timeline since a mark, as `(epoch ms, tag, text)` |
| `t.shot(label)` | a picture of the game now, kept with the run; never fails a run |
| `t.refusals(reset=False)` | actions of the character the server refused, by action id |

Setting up:

| Helper | What it does |
|---|---|
| `t.arena(clear=16, phase="day")` | the character at home with nothing, the ground around cleared, the clock set |
| `t.give(prefab, count)`, `t.equip(prefab)` | into the pack; a fresh item in the hand or on the head |
| `t.hold(prefab, count, uses=)`, `t.clear_cursor()`, `t.cursor_count()` | a stack on the cursor |
| `t.wear_pack(prefab)`, `t.pack(prefab, count)`, `t.packed(prefab)`, `t.fill_pockets(leave=0)` | a worn pack and what goes into it |
| `t.spawn_row(prefab, count, spacing, dx, dz, **opts)` | a row of entities at an offset from home; returns their descriptions |
| `t.wait_replicated(ids)` | until the client has what the server spawned |
| `t.pieces(prefab, radius=20)` | loose pieces around the character, stack sizes added up |
| `t.travel(x, z)` | a far teleport, made on the good link |
| `t.put_on_boat()`, `t.leave_boat(boat)` | a boat on open sea near home with the character on it, and back |
| `t.night_fire()` | a burning fire pit at home for work at night |
| `t.become(character)` | the first client plays another character; put back after the run |
| `t.straight_camera()` | look along a world axis; restored after the run |
| `t.player(n)` | client n and its character ([multiplayer](multiplayer.md)) |

`from dbg.scenario import each, existing, lua, Fail` gives Lua expressions over
a list of ids, Python-to-Lua quoting, and the failure exception.

In the game, `dbg.*` has the same building blocks and more (`dbg.by_id`,
`dbg.near`, `dbg.count`, `dbg.inventory`, `dbg.spawn`, `dbg.teleport`,
`dbg.darkness`, `dbg.refusals`, `dbg.light_watch`, `dbg.anim_watch` ..):
`lua/prelude_common.lua`, `prelude_server.lua`, `prelude_client.lua`.

Rules:

- Never put targets on the straight line through the player: a character
  walking head-on into an obstacle stays stuck. `spawn_row` defaults to `dz=2`.
- A helper two scenarios need is written once and imported, never copied.
- While a scenario runs the client's input is isolated: the keyboard cannot
  change what a click means.

## A mod's own helpers

What every scenario of one mod does belongs to the mod. The file its manifest
names as `helpers` defines a class `T` derived from the rig's, and every
scenario gets that one:

```python
from dbg.scenario import T as RigT, lua

class T(RigT):
    def chop(self, ids):
        self.wait_replicated(ids)
        return self.mod(f"return MyMod.Chop({lua(ids)})")

    def cleanup(self):                    # the run calls this after every scenario
        self.mod("MyMod.ResetOptions()")
        super().cleanup()
```

`T.Player` is the class of `t.player(n)`; derive it from
`dbg.scenario.Player` the same way.

## Long runs

- `--log FILE` writes everything to the file; result lines still reach the
  terminal.
- `--skip-passed first.log,second.log` with the same arguments runs only what
  did not pass in those logs.
- `--dry` prints the plan and its expected time link by link.
- The time left is reckoned from what each run took before
  (`run/timings.json`; `dst-debugger timings`).
- `--profile` prints where each run's time went: the mod at work (`busy`),
  each helper, the scenario's own sleeps, the runner before and after. When
  the mod's share is under half, shorten the set-up.
- Progress is written to `run/live_status.txt` once a second.
  `python3 -m dbg.obs_overlay` shows that file as a text source in OBS
  (`[obs]` in `debugger.toml`; `--remove` takes it out).
