# Network

[中文](../network.md)

Every client has its own link to the server, so each player can be somewhere
else.

```sh
dst-debugger net                               # profile, address and measured ping of each client
dst-debugger net poor                          # everyone
dst-debugger net 120 30 1                      # everyone: delay ms, jitter ms, loss %
dst-debugger net c2 poor                       # only client 2
dst-debugger net c good c2 150 40 1 c3 awful   # three players in three places
dst-debugger run rivals --net good:poor        # scenarios: one profile per client
```

| Profile | Delay | Jitter | Loss | Ping in the game |
|---|---|---|---|---|
| `off` | 0 | 0 | 0 | ~0 |
| `good` | 20 ms | 5 ms | 0% | ~40 ms |
| `medium` | 80 ms | 20 ms | 0.5% | ~160 ms |
| `poor` | 200 ms | 60 ms | 2% | ~400 ms |
| `awful` | 400 ms | 150 ms | 5% | ~800 ms |

Values are one way. A link can be switched under a connected client. The
profiles are remembered for the next `up`.

`dst-debugger predict on|off` switches the game's Lag Compensation for this
session; the game's own setting is not changed.

## How it is done

The link is shaped in a network namespace of its own (`dstq`); `lo` and every
other interface stay untouched. A relay in the namespace has one address per
client, and a netem band per address delays only that client's packets, both
ways. `netem_extra` in `debugger.toml` is appended to every rule
(`"rate 1gbit"` keeps packets in order; without it jitter shuffles them, which
is harsher than most real links).

`dbg.probe("x")` in a client logs `probe send x` there and `probe recv x` on
the server: the distance is that client's latency. The `latency` scenario
checks every client's link this way.

## Measuring on lossy links

- A lost packet stalls the game's transport for about a second. Single
  results vary by a second or two on `poor` and `awful`: repeat and compare
  medians.
- After a switch to a faster profile the stalls go on for up to a minute. Run
  from fast to slow (`--net good,poor,awful` does).
- A scenario's link is in force 3 s before its first click: the game's own
  ping figure follows a change that late.

## How old the client's picture is

The timeline pairs every action result on the server (`flag ok`) with the
moment the client saw it (`flag seen`). A kept report says

```
view client: results seen 0.30 s after the server (median of 19), worst 0.9 s at 17:57:02.435, 0 over 2 s
```

and a result more than 2 s late is printed under the scenario's line as
`link: the client's picture of the world was up to N s old`. No client-side
automation can be judged by such a run.

Known causes:

- The server has a new neighbourhood to send (a far teleport, a fast boat) and
  the stream backs up on a slow link. Scenarios make far trips with
  `t.travel()`, on the good link.
- The machine is short of memory or I/O and the relay stands still. The relay
  logs that (`run/relay.log`) and the run carries
  `rig: the relay stood still N time(s) ..`.

Run the `linkage` scenario when the `link:` line shows up: if it is late too,
the link or the machine is the cause.
