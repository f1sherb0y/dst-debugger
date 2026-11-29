# Network

[中文](../network.md)

Each client has its own link to the server, allowing mixed network conditions in a single session.

```sh
dstd net                               # Profile, address, and measured ping per client
dstd net poor                          # Apply to all clients
dstd net 120 30 1                      # All clients: 120 ms delay, 30 ms jitter, 1% loss
dstd net c2 poor                       # Client 2 only
dstd net c good c2 150 40 1 c3 awful   # Independent settings for 3 clients
dstd run rivals --net good:poor        # Per-client profiles in a scenario
```

| Profile | One-way delay | Jitter | Loss | In-game ping |
|---|---|---|---|---|
| `off` | 0 | 0 | 0 | ~0 |
| `good` | 20 ms | 5 ms | 0% | ~40 ms |
| `medium` | 80 ms | 20 ms | 0.5% | ~160 ms |
| `poor` | 200 ms | 60 ms | 2% | ~400 ms |
| `awful` | 400 ms | 150 ms | 5% | ~800 ms |

Profiles can be switched live while clients are connected and persist across `up`.

`dstd predict on|off` toggles Lag Compensation for the current session without altering saved game settings.

## How it works

Traffic shaping runs inside a dedicated network namespace (`dstq`), leaving `lo` and host interfaces untouched. An in-namespace relay assigns one address and one bidirectional `netem` band per client.

- `netem_extra` in `debugger.toml` is appended to every `tc netem` rule (e.g. `"rate 1gbit"` preserves packet order; without it, jitter reorders packets, which is harsher than most real links).
- Calling `dbg.probe("x")` on a client logs `probe send x` locally and `probe recv x` on the server; the delta is one-way latency. The `latency` scenario uses this to verify links.

## Measuring on lossy links

- Each dropped packet stalls DST's transport for ~1 s. On `poor`/`awful`, single runs vary by 1–2 s—repeat and compare medians.
- Switching from a slow profile to a fast one can leave residual stalls for up to a minute. Order runs from fast to slow (`--net good,poor,awful`).
- Scenarios wait 3 s after switching links before the first click so the game's internal ping estimate catches up.

## Client staleness detection

The timeline pairs server action results (`flag ok`) with when the client observes them (`flag seen`). Kept reports include:

```
view client: results seen 0.30 s after the server (median of 19), worst 0.9 s at 17:57:02.435, 0 over 2 s
```

Any lag over 2 s prints `link: the client's picture of the world was up to N s old` under the result line, meaning the run cannot be used to judge client-side automation.

Common causes:
- **Area replication backlog**: Far teleports or fast boats back up the stream on slow links. Use `t.travel()` in scenarios to relocate on the `good` link.
- **Host stall**: Memory or I/O pressure freezes the relay (`run/relay.log`), flagged as `rig: the relay stood still N time(s) ..`.

When `link:` appears, run the `linkage` scenario—if it lags too, the cause is the link or host rather than the mod.
