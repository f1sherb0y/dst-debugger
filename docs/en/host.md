# Host mode

[中文](../host.md)

In host mode there is no dedicated server and no network namespace: client 1 hosts a world of its own, as a player does from "Host Game", and is client and server at once. It shows how a mod behaves when the player hosts (actions run in the same process: no RPC, no Lag Compensation).

```sh
./dstd up --host          # daemon and client; the client creates or loads the test world
./dstd run chop mine      # result lines read predict=- net=host
./dstd down               # saves the world and goes back to the main menu (--nosave: without saving)
./dstd up                 # back to normal mode (dedicated server and link)
```

## The world, and the player's saves

- The world is made through the game's own screens (`ServerSlotScreen` → `ServerCreationScreen`) and named after `host_world` in `debugger.toml` (default `dst-debugger host`): survival preset, no caves, local only, one player, no server mods.
- Every later `up --host` finds that slot **by the world's name** and loads it; only when there is none is a new one made, in a slot that was never used.
- The player's own saves are left alone. Three checks see to it:
  1. It acts only on the main menu (`MultiplayerMainScreen`) with a valid save index. While a world is generated (another Lua state, with an empty index) the client reports `phase=loading` and is not asked again.
  2. A slot with caves or with anything in it is refused. `dbg.host_world(name, true)` is a dry run.
  3. `up --host` records the expected slot (or that a new slot must be created) and takes checksums of every save slot's settings files before it starts, then verifies the loaded slot and world name once up: a new world must never land in a slot that already had files, an existing world must match the expected slot, and any other changed file makes the client leave **without saving**, with an error. If the client is already inside a player's own world, `up --host` refuses instead of disconnecting it.
- Pop-ups on the main menu (a daily gift) are not opened, and automatic dialog dismissal only accepts known connection/mod notices.

## What differs from normal mode

| | Host mode |
|---|---|
| `s '<lua>'`, `t.server(..)` | Runs in the client's Lua VM with a `dbg` table of its own (`dbg.role == "server"`; what it does not have is read from the client's `dbg`); its log lines carry the tag `S` |
| `status` | The `server` line is made from the client's state; `joined` says `host mode` |
| Network profiles, `predict` | Do not apply: there is no link and a host does not predict. `run` is always `predict=- net=host`; `--net`, `--predict` and `--mods` are ignored |
| Clients | Client 1 only (no relay for others to come through) |
| `reload` | Reloads the world with `c_reset()` |
| `t.lines(..)` | The host's own trace lines (`[t] ..`) and rig hook logs (`[dst-debugger] ..`) are given a second time with the role `S`, so a scenario that asks what the server logged needs no change |
| `t.become(..)` | The world stands still while the character changes; the pace measurement is reset afterwards |

## Scenarios

- Skipped (`SKIP`) in host mode: `CLIENTS > 1`, a `SERVER_MODS` declaration, or `HOST = False` at module level (a scenario that only makes sense with RPCs).
- `t.host` is true in host mode, for assertions that are about the link only.

## With caves

`./dstd up --host --caves` hosts a second world of the rig's, named `host_world` plus ` caves`. For a world with caves the game starts two server processes of its own (the forest's and the caves') and the client joins them: it is a client there, not the server. So:

- Lag Compensation applies (`run --predict on,off`); there is still no link to shape (`net=-`).
- The rig's kernel runs in the two servers as well: `customcommands.lua` is written into the world's `Master` and `Caves` folders, in that save slot only. The first time, the world is made, the client leaves once and hosts it again so that the servers load it.
- Roles, the light and `CAVES` are as on a dedicated server: see [Caves](caves.md).
- `down` has the master save both shards before the client leaves.
- While the game's "launching server" popup is up, nothing is asked of the client again, and the rig never makes a second world of a name it has made one for: `up --host` refuses when several slots carry the name.

## Not supported yet

- Server mods and further clients on a hosted world.

## When the game answers with a dialog

`up --host` stops within seconds when the game answers the hosting attempt with a dialog instead of a world, and prints the dialog's text. The case seen: a game client that has been up for many hours logs in offline the next time it returns to the menu (`Account Failed (6): "E_INVALID_TOKEN"` in `client_log.txt`), and the game does not reopen a world that was made online while offline. `dst-debugger client restart` gets a fresh login; then `up --host` again. Screens that a refused attempt left up (the list of worlds and the one that starts a world) are closed before the next attempt; nothing is written by either.
