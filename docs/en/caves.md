# Caves

[中文](../caves.md)

With `--caves` the rig's cluster runs two shards, the forest (`Master`) and the caves, and the players are taken down into the caves. It shows how a mod behaves underground: the world's own darkness, tiles, clock and creatures, and two servers instead of one.

```sh
./dstd up --caves         # both shards, the client joins and is sent underground
./dstd run chop mine      # scenarios run in the caves
./dstd up                 # the same cluster, players back above ground
./dstd down               # saves both shards
```

The caves' world is generated the first time (about half a minute). The cluster's files always describe two shards; without `--caves` the second one is simply not started.

## Roles

| Role | With `--caves` | Without |
|---|---|---|
| `server` (`s '<lua>'`, `t.server(..)`, tag `S`) | The caves' shard: where the players are | The forest's shard |
| `master` (`eval master '<lua>'`) | The forest's shard (tag `M` while the players are underground) | The same as `server` |
| `caves` (`eval caves '<lua>'`) | The caves' shard | Tag `V` when it runs and the players are above ground |

- What belongs to the whole cluster is the master's: the calendar and the season (`t.arena()` sends those there by itself), saving, rollbacks.
- `status` has a line per shard, and `joined` says which shard `server` means.

## Getting there and back

- The rig moves a character the way a sinkhole does (`ms_playerdespawnandmigrate`); the game then saves it in the other shard, so a later join is forwarded there by the master.
- A character that is in the wrong shard for the mode (after a character change, a death, or `up` without `--caves`) is moved by the same automation that joins and spawns.
- Each shard has its own game port (`server_port`, `caves_port`) and its own port on the relay (`expose_port`, `caves_expose_port`): the shaped link applies underground as above.

In [host mode](host.md) `--caves` hosts a world with caves instead: the game's own two servers, with the client as their client.

## Scenarios

- `t.cave` is true underground.
- `CAVES = "<what it needs>"` at module level skips a scenario underground (`SKIP`, with the reason): the sea, birds, a hunt, the sky.
- The caves are always dark. `t.arena()` puts the rig's light over home (radius 40) on the server and on every client; `t.light(False)` takes it away for a scenario about the dark. It is listed in [World changes](world.md).
- Home underground is found from a cave entrance instead of the portal.

## Settings

| Key | Meaning | Default |
|---|---|---|
| `caves_port` | Game port of the caves' shard. A local-only server accepts ports 10998 to 11018 only | `11001` |
| `caves_expose_port` | The relay's port for it | `11000` |
| `shard_port` | The port the two shards talk to each other on (127.0.0.1) | `10888` |

## Not supported yet

- Scenarios that move between the shards themselves (the runner expects one shard for a run).
