# What the rig does to the world

[中文](../world.md)

Mods are developed against real gameplay, so the rig leaves the rules of the
game alone: night falls, players get hungry, freeze and die. A scenario only
sets state. The exceptions exist so that a character standing in one place
for minutes is not killed in the middle of a measurement. Each one is logged.

| What | Why |
|---|---|
| **Keeper**: a dead player is revived after a few seconds | a world left alone must not reach "everyone is dead" and reset. `dbg.keep = false` turns it off |
| **Guard**: hostile creatures and whatever targets a player within 45 units are removed, and old skeletons | a hound wave still comes; it is taken away when it arrives. A failed run during which the guard removed something says so (`world: the guard removed ..`) |
| **Bird gifts**: flint, twigs or cut grass a bird drops near newly joined players are removed where they fall | the rig's characters are always newcomers, and such a piece is one too many in what a scenario counts. Seeds stay |
| **Reset** (`t.arena()`): pack, hunger, health, sanity, and a build that was paid for and never placed | the next scenario starts clean |
| **Season and weather**: every arena puts the calendar back to autumn and stops rain | a long session races through the year; a character freezes in winter, a fire burns fast in the rain |
| **Spare characters**: clients a scenario does not use are moved 50 to 90 units from home | a second character nearby keeps birds off the ground |

Also logged, never changed:

- What costs the character health, with its cause
  (`[dst-debugger] hurt: wilson lost 9.33 health to ..`).
- Spells of darkness, by the game's own events: `dbg.darkness(reset)` on the
  server (how many, the longest, the sum).

Things to know when writing a scenario:

- **Home.** `t.arena()` always sets up at the same place: the nearest spot to
  the spawn portal with only land for 32 units around (`dbg.home()`).
- **A far teleport** makes the server send the client a whole new
  neighbourhood. Use `t.travel(x, z)`: the trip is made on the good link and
  the scenario's link comes back when the client has caught up.
- **A server mod every client must have** reaches a running extra client only
  at its next start; the run restarts one that does not come back.
- **Account data.** A scenario must not write what the game keeps per account
  (plant registry, cookbook).
