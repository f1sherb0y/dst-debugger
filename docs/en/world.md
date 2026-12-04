# World Changes

[中文](../world.md)

The rig preserves vanilla gameplay rules (night, hunger, freezing, death all apply); scenarios only set initial state. The seven overrides below are the only exceptions, preventing idle characters or long runs from being disrupted. Every action is logged.

| Override | Behavior | Reason |
|---|---|---|
| **Keeper (auto-revive)** | Revives dead players after a few seconds | Prevents full-wipe world resets (`dbg.keep = false` disables) |
| **Guard (hostile cleanup)** | Removes hostiles, player-targeting entities within 45 units, and old skeletons | Hound waves still trigger but are cleared on arrival; failed runs note `world: the guard removed ..` |
| **Bird gifts** | Removes flint, twigs, and cut grass dropped by birds near newcomers (keeps seeds) | Rig characters always count as newcomers; extra drops skew item counts |
| **Arena reset (`t.arena()`)** | Resets inventory, vitals, and buffered unplaced structures | Ensures a clean baseline for each scenario |
| **Season & weather** | Resets calendar to autumn and stops rain on every `t.arena()` | Long sessions cycle seasons, causing freezing or fast-burning fires |
| **Idle characters** | Moves unused clients 50–90 units from home | A second nearby player keeps birds from landing |
| **Light underground** | `t.arena()` in the [caves](caves.md) puts a light of radius 40 over home, on the server and on each client | The caves are always dark: without it every scenario would be a scenario about the dark (`t.light(False)` takes it away) |

Logged only, never altered:
- Health loss and cause: `[dst-debugger] hurt: wilson lost 9.33 health to ..`
- Darkness spells: server-side `dbg.darkness(reset)` (count, longest, total)

Scenario notes:
- **Home**: `t.arena()` always uses the nearest spot to the spawn portal with pure land in a 32-unit radius (`dbg.home()`).
- **Far teleports**: Use `t.travel(x, z)` so new-area replication happens on the `good` link.
- **All-client server mods**: Take effect on running extra clients on next launch; the runner restarts any client that fails to rejoin.
- **Account data**: Scenarios must not mutate per-account data (plant registry, cookbook).
