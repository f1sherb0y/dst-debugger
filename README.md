# dst-debugger

A test rig for Don't Starve Together client mods: a real game client and a real
dedicated server on one machine, a shaped network between them, Lua eval into
both, one millisecond timeline of what each side did, sub-second hot reload,
and scripted scenarios.

The rig knows nothing about any one mod. A mod under test says what the rig
needs to know about it in a `dst-debugger.toml` in its own repository and
keeps its scenarios there; this repository holds the tool and four scenarios
that test the tool itself.

Linux only (network namespaces, `tc`, tmux). The game client runs through Steam
(Proton here); the dedicated server is the native one. Python 3.11+, no
dependencies.

## Quick start

```sh
dst-debugger up            # daemon + shaped network + server + game client, joined and spawned
dst-debugger status        # what is running, in which state
dst-debugger shot          # screenshot of the game window -> run/shots/…jpg (works while it is covered)
dst-debugger c 'ThePlayer.prefab'                 # Lua in the client
dst-debugger s '#AllPlayers, TheWorld.state.cycles'   # Lua in the server
dst-debugger hot           # edit -> live in the running game in ~0.6 s
dst-debugger run chop --predict on,off --net good,poor
dst-debugger down          # save, stop the server, remove the netns, stop the daemon
```

`dstd` is a short alias for `dst-debugger` (a symlink next to it). In game Lua
the rig's helpers live in the global table `dbg` (`dbg.near`, `dbg.state`, …).

`dst-debugger up` needs no clicks: it launches the game through Steam, connects to the
rig server and picks a character. From nothing to "in the world" takes about
80 s (server 16 s, game launch 45 s); with the game already open, about 45 s.
`dst-debugger server restart` (save, restart, client rejoins by itself) takes about
50 s.

## Setting it up

Two files, and neither is in this repository's history:

**`debugger.toml`** next to the `dst-debugger` script is this machine's: copy
`debugger.example.toml` and keep what differs. Nothing in the rig's code names
a path of one machine. The Steam library that holds the game is found by
itself (the libraries Steam lists in `libraryfolders.vdf` are searched for the
game and for the dedicated server; `steam_library` or the environment
variable `STEAM_LIBRARY` names it when that fails), the game's settings folder
is the one Steam's Proton prefix or `~/.klei` has, and every path you write in
`debugger.toml` may start with `~` or be relative to the rig's folder. What
you will usually set: `admins` (your Klei user id, to have the console in the
client), the subnet (`host_ip`, `ns_ip`) when 10.99.0.0/24 is taken, and the
mod under test:

```toml
[mods.mymod]
repo = "../MyMod"          # the mod's working copy
```

**`dst-debugger.toml`** at the root of the mod's repository is the mod's: what
to ship, how to reload it, how to tell that it is at work, where its scenarios
are. It travels with the mod, so a second machine needs only the three lines
above.

```toml
modname = "workshop-1234567890"           # the folder the game loads the mod from
release = ["modinfo.lua", "modmain.lua", "scripts"]
hot     = ["scripts/mymod/"]              # what `hot` may reload without a world reload
reload  = "return MyMod.Reload()"         # Lua in the mod's environment: true, or false and an error
busy    = "return MyMod.working"          # true while the mod is at work
stop    = "MyMod.Stop(reason)"            # end whatever it is doing; `reason` is a string
scenarios = "test/rig/scenarios"          # Python files with run(t)
helpers   = "test/rig/helpers.py"         # the mod's own scenario helpers (optional)
```

Every key is optional but `modname`, and each one can also be given under
`[mods.mymod]` in `debugger.toml`, which then wins (`deploy`, when the game
loads the mod from somewhere unusual on one machine). The whole list with
what each key means is `MOD_KEYS` in `dbg/config.py`: `modname`, `release`,
`dist`, `deploy`, `hot`, `reload`, `dev_init`, `dev_reset`, `ready`, `busy`,
`stop`, `net_changed`, `scenarios`, `helpers`. With several mods configured,
`--mod <name>` or `default_mod` says which one a command means.

## The loop

| Change | Command | Time |
|---|---|---|
| what the mod's manifest lists as `hot` (its `scripts/<mod>/**`, say) | `dst-debugger hot` | ~0.6 s |
| anything else of the mod (`modmain.lua`, `modinfo.lua`) | `dst-debugger reload` (world reload, rolls back to the last save) | ~13 s |
| same, keep the server untouched | `dst-debugger rejoin` (client leaves and reconnects) | ~25 s |
| `lua/prelude_*.lua`, `lua/trace.lua` (rig helpers) | `dst-debugger prelude` | instant |
| `lua/kernel.lua` | `dst-debugger kernel` | instant |
| `dbg/*.py` daemon code | `dst-debugger daemon restart` | 2 s, instances reconnect |

`dst-debugger watch` runs `hot` on every file save (`--auto` falls back to a world
reload when a changed file needs one) and shows the result over the player's
head, so you never leave the game.

**A hot reload is not a game start.** `hot` rebuilds the mod inside a player
that is already complete; at a game start the mod is built while the player is
still being assembled (for one, `player_classified` is attached later). A mod
that only works after `hot` is broken for every real player, and this rig hid
exactly that for a day. Before you call something measured, run it once after
`dst-debugger reload`.

`hot` validates before it touches the game: `luac -p` on what changed, and
`modinfo.lua` is run in the same nearly empty environment the game gives it (no
`ipairs`, `pairs`, `tostring`). A module that fails to load leaves the running
engine in place. `sync` compares by content, so Steam re-validating the Workshop
item does not look like a change.

## Seeing what happens

- **`dst-debugger shot`** — the game window, read straight from XWayland. Always look
  at it; state and logs can say "in the world" while the screen shows a dialog.
  (The compositor gives its XWayland a new authority file whenever it restarts
  it, and a shell that was started before still has the old name in
  `XAUTHORITY`: every X tool then answers "Authorization required" and the rig
  said "no game window found". The rig now takes the file from the running
  XWayland's `-auth` argument when the one in the environment is gone.)
- **`dst-debugger ui`** — screen stack and visible strings as text.
- **`dst-debugger logs`** — the merged timeline. `C` = client, `S` = server, `=` = rig.

  ```
  03:48:37.607 C [t] DoAction CHOP evergreen#103486 w/axe#103470 -> ok sg=idle
  03:48:37.970 C [t] rpc> LeftClick CHOP 213.43 225.66 evergreen#103486 true 10
  03:48:37.993 S [t] rpc< LeftClick CHOP 213.43 225.66 evergreen#118402 true 10
  03:48:37.993 S [t] DoAction CHOP evergreen#118402 w/axe#118400 -> ok sg=run
  03:48:38.027 S [t] sg run -> chop_start [working]
  03:48:38.527 S [t] perform CHOP evergreen#118402 w/axe#118400 -> OK
  ```

  Options: `-n N`, `-m MARK` (since `dst-debugger mark NAME`), `-g REGEX`, `-x REGEX`,
  `-r client|server`, `-f` to follow. The same lines are appended to
  `run/timeline.log`.
- Everything either side `print`s is captured, plus the tracer's `[t]` lines
  (`lua/trace.lua`), which exist only in the timeline:
  - `rpc>` / `rpc<` — every RPC the client sends and the server receives
    (walking RPCs are hidden unless `dbg.trace.walk = true`)
  - `DoAction … -> ok | DROPPED busy sg=… | DROPPED duplicate` — the verdict
    `PlayerController:DoAction` reaches, on both sides
  - `click L CHOP -> NO MATCH (server resolved lmb=…)` — the server discarded a
    click because its own action resolution disagreed
  - `push` / `perform … -> OK | FAIL reason` / `clear` — buffered action
    lifecycle, including silent cancels
  - `sg a -> b [tags]` — state graph transitions of the player
- `dst-debugger debug on|off` — the mod's own debug output (`dev_init` and `dev_reset` of its manifest; on by
  default in the rig; applied at every world entry and after every reload).

Stamps come from each instance's own clock, mapped to one wall clock by the
daemon. `dst-debugger status` shows how well each mapping is known (`clock=±5ms`).
The client's clock has 1 ms steps. The Linux server has no usable sub-second
clock, so the kernel counts frames inside ticks: its stamps move in 17 ms
steps. The `latency` scenario checks the result against the network profiles: a
message from each client to the server must take that client's configured
delay plus at most a frame or two (measured medians: off 6 ms, good 22-34,
medium 76-107, poor 166-233).

### The server's console in a window

The dedicated server has no window of its own: it runs in the rig's tmux
session (`tmux attach -t dst-debugger`, window `server`, is its real console).
To have what it writes on the screen next to the game windows:

    dst-debugger server show      # a terminal window that follows the server's log
    dst-debugger server hide

and `server_window = true` in `debugger.toml` opens it whenever the rig starts
the server and it is not open. The window follows `server_log.txt` (the same
lines as the console), so it stays through server restarts, and it has the
terminal's own scrollback (20000 lines in an xterm; the last 2000 lines of the
log are there when it opens). Lines with "error", "assert" or "traceback" are
red. Nothing typed into it reaches the server: Ctrl+C in the real console
would stop the server in the middle of a run; `dst-debugger server send
<line>` types a console line.

An xterm is preferred when there is one, because it is an X window like the
game's and can be placed: it goes below the game windows on their monitor (the
left half of what they leave free), never over one, since a game window that
is covered runs at one frame a second. Another terminal
(`server_window_terminal = "ghostty"`) opens where the desktop puts it.

## Crashes do not cost a restart

While the rig is connected, a Lua error no longer ends the session. The kernel
takes the place of the game's `DisplayError`: it records the error, clears the
engine's error flag, and the game carries on — no error screen, no pause. The
error is printed to the log and the timeline (`[dst-debugger] CRASH #n (recovering):
…`), shown over the player's head, counted in `dst-debugger status`, and fails any
scenario it happens in.

Two cases would otherwise repeat every frame, and both are handled:

- An error in a scheduled task (`DoTaskInTime`, `DoPeriodicTask`) leaves the
  game's scheduler stuck on that tick. The guard wraps that tick's tasks so it
  can finish; the failing task is skipped and logged.
- Code that fails on every update keeps failing, but the game stays
  controllable, so you fix the file and `dst-debugger hot` it in. The log is rate
  limited to a few lines per second.

`dbg.autorecover = false` (per instance) brings the stock error screen back.
With the daemon down the guard does nothing: normal play is not affected.
If an error screen does get through (`dst-debugger status` says `CRASHED`),
`dst-debugger client restart` relaunches the game and rejoins in about 40 s.
The `crash` scenario exercises all of this.

## The game window must stay visible

On GNOME/Wayland a game window that is completely covered by other windows (or
minimised) is throttled to about one frame per second: the client's clock then
advances ~4 ticks per second instead of 30 and everything it does and sees is
seconds late. It looks exactly like a terrible network. Scenarios check the
pace first and refuse to run (`runs at N ticks/s`); `dst-debugger shot` fails
too. Put the window where nothing covers it, e.g. on a second monitor:
`wmctrl -i -r <window id> -e 0,<x>,<y>,-1,-1` (does not take the focus).

## The rig must not slow the game down

A dedicated server handles **one client tick's worth of RPCs per frame**
(`HandleRPCQueue` is called from `WallUpdate`, see `networkclientrpc.lua`). At
its usual 60 frames a second that is twice what one client sends. A server that
makes fewer than 30 frames a second handles every click late, and a predicted
walk (Lag Compensation on: one walk report per client tick, the click after
them) never catches up: the click is handled a second after it arrived.

That happened to the rig itself (2026-11-26). A wait expression runs every
frame inside the game; `dbg.by_id` searched all 17 600 entities of the world
per call (14.6 ms), and a scenario waiting for twelve tufts paid that twelve
times per frame. The server made 8 frames a second during every scenario, and
only then; every timing taken until that day includes that delay. What guards
against a repeat:

- `dbg.by_id` remembers what it found (0.1 µs); `dbg.count` no longer builds a
  description per entity. Nothing else in the rig searches the whole world.
- Every wait expression is timed. One that takes more than 1 ms is not run
  again until the frames in between have paid for it, and one that averages
  more than 0.5 ms is printed under the result (`SLOW WAIT 3.20 ms/frame
  server: ...`): make it cheaper.
- Every run measures the pace of all instances (`dbg.pace_reset()` /
  `dbg.pace_report()`: frames and sim ticks per whole second, lowest second,
  cost of the waits) and writes it to `pace.txt` in the report. Three seconds
  with the server under 30 frames/s, or a client under 20 ticks/s, void the
  run: it FAILs with `rig: ...` whatever the scenario found.

Measured per call on build 763928 (server / client): state for the daemon
1.0 / 4.5 µs (every 4th frame), the keeper's guard 7.8 µs (once a second),
`dbg.count` over 16 units 2.9 µs, `dbg.inventory` 1.5 µs, the input hook
0.4 µs, a trace hook on an RPC that is not traced: a table lookup. When
writing a scenario keep whole-world work (`pairs(Ents)`, `FindEntities` over
hundreds of units) out of wait expressions.

## Several clients

DST is a multiplayer game and a mod has to be tested with more than one player.
The rig runs up to nine real game clients on one machine against the one server:

```sh
dst-debugger clients 3        # two more clients start, join and pick a character; windows are tiled
dst-debugger up --clients 3   # the same, from nothing
dst-debugger c2 'ThePlayer.prefab'     # Lua in client 2 (c, c2 .. c9; `eval client3 ...`)
dst-debugger shot -c 3                 # screenshot of client 3's window
dst-debugger logs -r c2                # only client 2's lines
dst-debugger layout                    # equal-sized windows side by side again (on the primary monitor)
dst-debugger layout eDP-2              # .. on that monitor, from now on
dst-debugger net c2 poor               # client 2 on a bad link (see Network)
dst-debugger client stop -c 3          # stop one; `clients 1` stops all the extra ones
```

In the timeline each client has its own tag (`C`, `C2`, `C3` ..) and the
server's lines say whose they are:

```
05:12:46.875 C2 [t] rpc> LeftClick WALKTO 209.50 224 nil true 10
05:12:46.902 S [t] <C2> rpc< LeftClick WALKTO 209.50 224 nil true 10
05:12:46.935 S [t] <C2> sg funnyidle -> run_start [moving]
```

`hot`, `reload` and `debug` act on every client that runs the mod. In a
scenario, `CLIENTS = 2` at the top makes the runner bring that many clients
into the world, and `t.player(2)` is client 2 with its character: `.arena()`,
`.give()`, `.spawn_row()`, `.select()`, `.run_selection()`, `.wait_queue()`,
`.client(lua)`, `.mod(lua)`, `.server(lua)` (server Lua in which "the player"
is that character), `.teleport_to(other)`. See `scenarios/duo.py` and
`scenarios/rivals.py`.

Without that, "the player" of the server's helpers (`dbg.player()`,
`dbg.go_home()`, `dbg.inventory()`, ...) is the first client's character,
found by its user id (`dbg.first_player`, set when a scenario starts), not
the first entry of `AllPlayers`: that list is in the order of joining, and
after a relay restart on 2026-11-27 the second client was back first. Every
scenario then sent the wrong character home and failed after a minute with
"waiting for client to arrive at the arena".

How it works, and what it costs:

- The first client is the normal one, started through Steam. Each further
  client is another process of the same game, started inside the first one's
  Proton container (`nsenter` into its namespaces), with its own storage
  directory (`-conf_dir DoNotStarveTogether_c<n>`) for settings, logs and
  `customcommands.lua`.
- A server refuses a second connection from the same user id (`Existing
  connection present for OU_…, terminating existing and incoming connections`),
  and every process under one Steam account has the same id. So an extra client
  runs from a shadow copy of the game directory (`run/emu/c<n>/`, symlinks)
  whose `steam_api64.dll` is the Goldberg Steam Emulator (gbe_fork, a pinned
  release checked by sha256), configured with a Steam id of its own. **This
  sidesteps Steam's one-session-per-licence rule and is outside Steam's terms:
  it is for local offline testing only**, and it only works because the rig
  server is an offline LAN cluster. The extra clients have no Klei account
  (no skins, no online features).
- The mod under test reaches an extra client as a copy the emulator serves as a
  subscribed Workshop item (`steam_settings/mods/<id>`); `sync` keeps every
  copy in step.

## Other mods on the server

To test the mod against another mod (compatibility), the rig's server can run
that mod too:

    dst-debugger server mods on workshop-3527639144      # 连锁采集, default options
    dst-debugger server mods on workshop-3527639144 chcfg_radius_all=5
    dst-debugger server mods off workshop-3527639144
    dst-debugger server mods                             # what is on
    dst-debugger server restart                          # mods load at the server's start

The switches are kept in `run/server_mods.json`; `server_mods` in
`debugger.toml` (modname -> options) is the standing list. A Workshop mod is
copied from the Steam library's Workshop folder, so subscribe to it in Steam
first (the client needs it there anyway: a client of an offline server cannot
download a mod). The rig copies it into the dedicated server's `mods/` (marked
`.dst-debugger`, removed again when switched off), writes the shard's
`modoverrides.lua` (the rig owns that file now), and gives each extra client a
copy where the emulator serves subscribed items; an extra client that was
running picks it up after `dst-debugger client restart -c 2`.

Two options are the rig's own: `source=<folder>` for a mod that is not in the
Steam library's Workshop folder (`steamcmd +login anonymous
+workshop_download_item 322330 <id> +quit` fetches one without subscribing; an
old one comes as a zip named `*_legacy.bin`), and `_server_only=true` for a
mod whose code runs on the server only but whose `modinfo.lua` asks every
client to have it (防卡两招, Workshop 1216718131): the server's copy then
says clients need not, and a client that is not subscribed can join. Nothing
else of the mod is changed.

    dst-debugger server mods on workshop-1216718131 source=run/servermods/workshop-1216718131 _server_only=true clean=false

A scenario names the server mods it runs with the way the server's own
`modoverrides.lua` does: `SERVER_MODS = {"workshop-3527639144": {}}` in its
file (the game's name of the mod, and its configuration options; `{}` is
"none"). One that names nothing runs with what `run --mods
workshop-3527639144,workshop-1998081438` (or `--mods none`) says, and without
that with whatever the server runs. The runner switches the mods and restarts
the server when a scenario's turn comes and something else is running, and
runs the scenarios that ask for the same together. `SERVER_MODS_NOT = ("workshop-<id>",)` is for a scenario
whose set-up one mod undoes: it runs with what the others run with, less
that mod. What only the rig needs to
know about a mod (a folder to take it from, "server only") is in the
configuration, `server_mod_install`.

A matrix that was stopped (a fix in between, a crash) is taken up where it
was: the same command with `--skip-passed run/first.log[,run/second.log]`
and a new `--log` runs what did not pass in those logs (scenario, link and
Lag Compensation are compared; the mods are the command's).

**How long a run will take.** Every `run` keeps what each of its runs took
in `run/timings.json` (`dbg/timings.py`; `timings_file` in
`debugger.toml`), by scenario, link, Lag Compensation and server mods: the
whole slot, from the moment the scenario's turn comes to the moment the
next one's does (its set-up, the scenario, its report, the pause after it),
and next to it the scenario's own seconds. The restarts of the server
between sets of server mods are kept apart. The time left, in the caption
and in what the character says, is the sum of what the slots still to come
took before (the median of the last five that passed; one that runs longer
than it used to is expected to take a tenth of its time more). A slot
without a record is taken from the same scenario in the other mode or with
other mods, then from the nearest link that has it, then from the mean of
this run. `dst-debugger run ... --dry` prints the plan's runs and expected
time link by link and runs nothing; `dst-debugger timings [word ..]` shows
the records; `dst-debugger timings seed run/some.log [--mods workshop-<id>]`
takes the result lines of an earlier `--log` for the slots that have none.

Joining a server that runs mods shows the game's warning "this server has mods
enabled". The daemon answers it like any dialog that stands in the way of a
join, with the first real button: "Continue" (the checkbox before it is left
alone, so the player's own choice to be warned is not changed).

## The rules of the game are not touched

Mods are developed against real gameplay, so the rig leaves the world's rules
alone: night falls, players get hungry, freeze and die. Scenario setup only
sets state (a fresh player, cleared ground, the clock at the start of the day).

The one exception is the keeper in the server prelude: it revives a dead
player after a few seconds (`[dst-debugger] keeper: … died -> reviving` in the
timeline), so a world left alone never reaches the survival-mode "everyone is
dead" world reset. `dst-debugger s 'dbg.keep = false'` turns that off too.

Two more things are taken out of the way, because a character that stands in
one place for minutes is otherwise killed again and again in the middle of a
measurement (each death empties its pack):

- **The guard** (`dbg.guard`, once a second, part of the keeper): hostile
  creatures and whatever targets a player within 45 units are removed, and so
  are the skeletons of earlier deaths. The hound wave still comes when the
  game says so; it is taken away when it arrives.
  What the guard removes can be part of what a scenario counts: one tree in
  75 turns into a treeguard under the axe, is removed, and leaves neither a
  stump nor a log. A failed run during which the guard removed anything says
  so under its result line (`world: the guard removed leif during this
  run`); read that line before the failure.
- **What costs the character health** is written into the server log with its
  cause, one line per cause and second (`[dst-debugger] hurt: wilson lost 9.33
  health to <cause> by <who>`): a scenario that finds "the character lost
  health" cannot tell afterwards what it was.
- **What a bird gives a newcomer** (the server prelude, `PeriodicSpawner:TrySpawn`
  for birds): near players who all joined less than three days ago a bird
  drops flint, twigs or cut grass instead of seeds one time in four
  (`prefabs/birds.lua`), and the rig's characters are such newcomers in a
  world sixty days old. The piece is removed where it falls
  (`[dst-debugger] bird: removed the flint a crow dropped for a newcomer`);
  seeds stay. Before, about one run in two hundred found a piece on the
  ground that nothing in the scenario had dropped (`medley` a flint,
  `feedbeef` a cut grass, `chainmod` one piece of loot): the kinds fit, no
  bird was seen doing it.
- **What a reset takes away** (`dbg.reset_player`, every arena): the pack,
  hunger, health and sanity as before, and now a build that was paid for and
  never placed. The game keeps such a build with the character, and the next
  scenario's first build of that recipe cost nothing (`medley` after a run
  that had bought a campfire and not placed it: three cut grass too many).
- **Server mods that every client must have** (More Items Stack, Upgradeable
  Chest, the chain mod): the rig copies them to where each client loads its
  mods, and an extra client that was running takes a new one only at its next
  start. After a server restart for another set of mods the run waits 90 s
  for each extra client and then restarts the one that did not come back
  (`client2 restart: it does not have the server's mods`).
  `dbg.upgraded(chest, x, y)` (server) makes a chest larger when Upgradeable
  Chest is on and answers its slot count, nil without the mod: `restock`,
  `toolchest` and `seafish` put their items into a slot only an upgraded
  chest has.
- **The season**: every arena puts the calendar back to autumn
  (`dbg.mild_season`). A long session races through the year (every arena
  moves the clock to a phase), and in winter a character without clothes
  freezes during any scenario of a few minutes.
  The same call stops rain and snow: a fire pit in the rain burns its fuel
  several times as fast, and a scenario that counts fuel then fails for the
  weather (`fuels`, 2026-11-27).
- **Characters nobody plays**: the clients a scenario does not use stay in
  the world, and their characters stand wherever the last scenario left
  them. Within 45 units of home they are moved 50 to 90 units away before
  the scenario starts (`park_spare_clients`): a second character 11 units
  from home kept every crow off the ground (`critters`, both links).

**Darkness is measured by the game's own events.** `dbg.darkness(reset)` on
the server counts the spells of darkness the player stood in ("enterdark" to
"enterlight", which is what the game's darkness attack goes by): how many,
the longest, all of them together. Sampling `IsInLight` twice a second from a
scenario misses a torch that is in the hand for a fifth of a second. And a
scenario about the dark waits for the dark first (`nightwork`): the evening
light fades for some seconds after nightfall, and a full moon lights the
whole night.

**A far teleport** (to a shore, onto a boat) makes the server send the client
a whole new neighbourhood. Scenarios make such a trip with `t.travel(x, z)`:
on the good link, and the scenario's link is restored only when the client
has caught up. Switching to a slow link too early leaves the client's picture
many seconds behind for the whole run.

## Network

Every client has its own link to the server, so each player can be somewhere
else: one at home next to the server, one on bad wifi, one on another continent.

```sh
dst-debugger net                           # each client's profile, address and measured ping
dst-debugger net poor                      # everyone: off | good | medium | poor | awful
dst-debugger net 120 30 1                  # everyone: delay ms, jitter ms, loss %
dst-debugger net c2 poor                   # only client 2
dst-debugger net c good c2 150 40 1 c3 awful   # three players in three places, in one go
dst-debugger net c2 c3 medium              # the same profile for two of them
dst-debugger run rivals --net good:poor    # scenarios: one profile per client, in order
```

```
$ dst-debugger net
client   good    delay 20ms jitter 5ms loss 0%   address 10.99.0.2   measured ping 43ms
client2  poor    delay 200ms jitter 60ms loss 2%   address 10.99.0.3   measured ping 412ms
client3  awful   delay 400ms jitter 150ms loss 5%   address 10.99.0.4   measured ping 830ms
```
A scenario's link is in force 3 s before its first click: the game's own ping figure
follows a change of link after about 2.5 s, and a mod that goes by it (ActionQueue
does until it has measured the link itself) would otherwise start with the figures of
the link it has just left.


The addresses are the defaults (`host_ip`, `ns_ip` in `dbg/config.py`). Where a
VPN routes that subnet (one that takes all of 10.0.0.0/8 does), the client
cannot reach the relay: set another one in `debugger.toml`, remove the old
namespace (`sudo ip netns del dstq`, the relay first), then `dst-debugger daemon
restart`, `dst-debugger server restart` (the LAN-only server refuses a subnet it
did not have when it started: `ID_DST_SERVER_IS_LAN_ONLY`) and `dst-debugger up`.

| Profile | Delay | Jitter | Loss | In-game RTT |
|---|---|---|---|---|
| off | 0 | 0 | 0 | ~0 |
| good | 20 ms | 5 ms | 0% | ~40 ms |
| medium | 80 ms | 20 ms | 0.5% | ~160 ms |
| poor | 200 ms | 60 ms | 2% | ~400 ms |
| awful | 400 ms | 150 ms | 5% | ~800 ms |

Values are one way, between that client and the server (two clients see each
other through both links). Switching happens under a connected client, so a
queue can be degraded while it runs. The profiles are remembered: the next
`dst-debugger up` shapes the links the same way, `up <profile>` resets them.

How: in the namespace the relay has one address per client (client 10.99.0.2,
client2 10.99.0.3, ..), and the daemon sends each client to its own. The relay
answers a client from that address and talks to the server from it, so all of
one client's packets, both ways, leave the namespace with that source address,
and a netem band per address delays only them. The server sees every client
from its own IP. Shaping lives in its own network namespace (`dstq`); `lo` and
every other interface stay untouched. netem jitter reorders packets, which is
harsher than most real links.

`dbg.probe("x")` in a client logs `probe send x` there and `probe recv x` on
the server when it arrives (any player may send it; the remote console is for
admins): the distance between the two lines is that client's latency.

Lag compensation: `dst-debugger predict on|off` (this session only; the game's own
setting is not changed).

### How old the client's picture is

The timeline has a line for every action result the server raises
(`S [t] flag ok|failed`) and one when the client sees it (`C [t] flag seen ..`).
A kept report (`--keep`, or a failure) pairs them and writes into `pace.txt`

```
view client: results seen 0.30 s after the server (median of 19), worst 0.9 s at 17:57:02.435, 0 over 2 s
```

On the poor link the median is about 0.3 s. On 2026-11-26 four `detour` runs
out of eight within forty minutes had results 5 to 10 s late in their trawler
phase (the server performed, the client was shown it ten seconds afterwards;
the uplink was normal): no client-side automation can be judged by such a run.
A result more than 2 s late is printed under the scenario's line as
`link: the client's picture of the world was up to N s old`. The cause is not
known. One guess was tested and not confirmed: the jitter of a profile delays
every packet on its own, which shuffles them (82 of 200 pings came back out of
order on `poor`); `netem_extra = "rate 1gbit"` in `debugger.toml` keeps them in
order (0 of 200) at the same delay, jitter and loss. Six `detour` runs with
and six without it all passed, none with a late result: the late picture did
not come back in either, so the option stays off and proves nothing yet.

`scenarios/linkage.py` is the rig testing its own link (no mod): a far
teleport made on the scenario's link, the flag raised twice a second for a
minute. To a spot with 160 entities within 64 units the poor link showed a
median of 0.30 s and a worst of 1.2 to 1.5 s, the same with and without
`rate 1gbit` (good link: 0.06 s, worst 0.1 s). So a neighbourhood of that
size does not back the stream up either; what did on that afternoon (the runs
were at the sea, with schools of fish about) is still open. Run `linkage`
first when the `link:` line shows up again: if it is late too, the link or
the machine is the cause and no scenario result of that hour counts.

What that afternoon does go with is the machine itself (`sar`, 16:26 to
17:23): a docker image was being pulled, swap was full (8G of 8G), the kernel
reclaimed over 3000 pages a second directly, 24 tasks were blocked on I/O.
Every packet of the shaped link passes through `dbg/udp_relay.py`, a small
Python process; it had half a megabyte in swap. A relay that stands still for
a second holds the whole link for a second, in one direction or both. This is
a correlation, not a proof (nothing recorded the relay's pauses then). Since
2026-11-27 the relay locks its memory (`mlockall`) and watches itself: a
wake-up of its loop more than 0.25 s late is written to `run/relay.log` as
`udp_relay: stood still for X s until <epoch>`, and a run during which that
happened carries `rig: the relay stood still N time(s) during this run ...`
under its result line. (A relay started before that date has neither: `./dstd
down` and `up` restart it.)

Run requests (`DragWalking`, `StopWalking`) are in the timeline as well; the
per-frame walk reports of a predicting client still are not.

## Scenarios

A scenario is a Python file with `run(t)`: the server builds the situation,
the client does what is under test through the mod, and the scenario asserts
the outcome on the server within a time bound. The mod's scenarios live in the
mod's repository (`scenarios` in its `dst-debugger.toml`); the four in this
repository's `scenarios/` test the rig. `run --list` shows both.

```python
def run(t):
    t.arena()                                  # fresh empty-handed player at home, cleared ground, morning
    t.give("axe")
    trees = t.spawn_row("evergreen", 3, spacing=3, dx=3, dz=2, stage=1)
    ids = [e["id"] for e in trees]             # network ids: the same on both sides
    t.wait_replicated(ids)                     # the client has them too
    t.mod(f"return MyMod.Chop({ids})")         # Lua inside the mod's environment
    t.wait_work("...all stumps...", 60, "all trees to be chopped")
    t.wait_idle(15)                            # the mod says it is done (`busy` of its manifest)
```

`t.server(lua)`, `t.client(lua)`, `t.mod(lua)` (inside the mod's environment),
`t.wait(role, expr, timeout)` (checked every frame inside the game, so keep
the expression cheap: see "The rig must not slow the game down"),
`t.mark()` / `t.lines()` (timeline access), `t.metrics[...]` (shown in the
result line).

**A mod's own helpers.** What every scenario of one mod does (select the way
its mouse handler does, set one of its options for a scenario) belongs to the
mod: the file its manifest names as `helpers` defines a class `T` derived
from the rig's, and every scenario gets that one.

```python
from dbg.scenario import T as RigT, lua

class T(RigT):
    def chop(self, ids):
        self.wait_replicated(ids)
        return self.mod(f"return MyMod.Chop({lua(ids)})")

    def cleanup(self):                         # the run calls this after every scenario
        self.mod("MyMod.ResetOptions()")
        super().cleanup()
```

`T.Player` is the class of `t.player(n)` (a second client and its character);
derive it from `dbg.scenario.Player` the same way. Between scenarios the rig
ends what the mod was doing with the manifest's `stop`.

While a scenario runs the client's input is isolated
(`dbg.isolate_input`): the game sees no key or control as pressed except what
the scenario sets in `dbg.virtual_input`, so the keyboard cannot change what a
click means. The isolation expires by itself if the runner dies.

Helpers for what scenarios do again and again (add to them rather than
copying a snippet into a second scenario):

| Helper | What it does |
|---|---|
| `t.hold(prefab, count, uses=)` | a stack on the cursor, seen by the client before it returns |
| `t.clear_cursor(keep=False)` | nothing on the cursor (removed, or put back into the pack) |
| `t.cursor_count()` | how many the cursor stack holds on the server |
| `t.straight_camera()` | look along a world axis (a dragged box along the world's axes is a diagonal one at the default heading); restored by the run |
| `t.become(character)` | the first client plays another character (Webber, Wormwood ..); the run puts the configured one back |
| `t.equip(prefab)` | a fresh item equipped (tool in the hand, hat on the head), seen by the client |
| `t.wear_pack(prefab="backpack")`, `t.pack(prefab, count)`, `t.packed(prefab)` | a pack on the character's back, items into it, and how many of a prefab it holds |
| `t.fill_pockets(leave=0)` | every free pocket but `leave` taken by a trinket of its own kind: what the character gets next goes into the worn pack |
| `dbg.watch_score(station)` / `dbg.score(station)` (server) | a Cawnival game's own score: every point is printed to the log with the second of the game it came in, every round that ends too; the count stays after the station has forgotten it. Do not count the prize tickets on the ground: they are thrown one at a time over seconds |
| `dbg.light_watch(ids, tag, loot, radius)` / `dbg.light_report()` / `dbg.lit(ent)` / `dbg.lit_count(radius)` (client) | what a mod has lit (the highlight component's added colour, not the game's mouse-over), watched frame by frame: `ids` are targets and `tag` the tag one carries while its work is still to do, `loot` the prefabs that are to be fetched within `radius`. The report says, in seconds, the longest a target that was done stayed lit, the longest one still to do was dark, the longest a piece of loot lay dark, and how many were ever lit (scenario `highlight`) |
| `dbg.anim_watch(name)` / `dbg.anim_report()` (client) | how often the character is seen to start an animation (`pickup`: the crouch), counted from what this client draws, whoever plays it; every start goes to the timeline as `anim <name> start <n>` (scenario `crouch`) |
| `dbg.wx_modules({spin = 1, movespeed = 1})` (server) | WX-78 charged to the full with exactly these circuits (`wx78module_<name>`: how many) plugged in and the others taken out (set-up: a circuit is an item a player makes); answers how many of each are active (scenario `spin`) |
| `t.night_fire(dx=-3, dz=-3)` | a full, burning fire pit at an offset from home, for work at night that outlasts the darkness |
| `t.put_on_boat(prefab="boat")`, `t.leave_boat(boat, extra=())` | a boat on open sea near home with the character on it (returns x, z, boat id), and the way back |
| `t.stop()`, `t.busy()`, `t.wait_idle(timeout)` | end whatever the mod under test is doing (for a scenario's `finally`), ask whether it is at work, wait until it is not: the mod's manifest says how (`stop`, `busy`) |
| `t.wait_work(expr, timeout, what)` | like `wait_server()`, for a result the mod at work is to bring about: fails at once ("the mod's work ended after .. without ..") when the mod is at work no more (`busy`) and the result is not there, instead of sitting out the timeout. Use it for every wait on the queue's work. The time it returns is exact: a task in the game looks every tick and notes when the expression first held (the rig's own looks come in slices of 1.5 s with a call to the client between them) |
| `t.refusals(reset=False)` | actions of the character the server refused (a click on a full composting bin ..) since the last reset, by action id; server side `dbg.refusals()` |
| `t.pieces(prefab, radius=20)` | how many pieces of a prefab lie loose around the character, stack sizes added up (not how many entities: `dbg.count`): a server mod that merges loose items leaves one entity where five were dropped |
| `t.shot(label, client=1)` | a picture of the game window at this moment, kept as `run/shots/<run>-<label>.jpg` and named in the timeline; never fails a run. For the moment of a scenario that should be looked at and is over in a second (`knobbly`: the character at the deck's edge with the jam) |
| `existing(ids)`, `each(ids, "test about e")` | Lua expressions for waits: how many of the ids still exist / pass the test (`from dbg.scenario import existing, each`) |
| server `dbg.guard_spare = { prefab = true }` | prefabs the rig's hostile cleanup leaves alone (spider dens a scenario works on) |

**Where a run's time goes.** `dst-debugger run ... --profile` prints under
each result what the scenario's wall time consisted of, and a summary at the
end:

```
PASS  chop           predict=on  net=good     11.5s  chop=6.8s tail=0.0s
      time: 10.8s = queue 7.1 + arena 1.3 + lines 0.7 + spawn_row 0.4 + select 0.3 + ... | before 5.2 after 2.0
where 1.7 minutes went (4 runs):
     58.1s  56.0%  queue (the mod at work)
     10.7s  10.3%  before a scenario (link, lag compensation, clients)
```

`queue` is the time the mod under test had work (its manifest says how to
ask: `busy`; a ticker in the client notes the spans). Everything else is the rig's: each helper of `t` is timed, less the
part of it during which the queue was at work, `sleep` is a scenario's own
`time.sleep`, `before` and `after` are what the runner does around a
scenario. When the queue is under half of a run, the scenario's setup is the
thing to shorten. Measured over 94 scenarios on the poor link before the
ledger existed: 46 % queue; 3.9 s before every scenario (now about 1.8: the
link and the lag compensation mode are only set when they differ, the pace
is read from a counter the game keeps instead of a 0.6 s sample, and the
timeline is flushed by a command instead of waited for).

A helper that more than one scenario needs lives in `dbg/scenario.py` (when
it is about the game) or in the mod's helpers file (when it is about the mod)
and is imported; never copy it. `FIND_SEA` (a stretch of open sea near home for a
boat) was repaired in the rig while three boat scenarios went on failing
with their own copies of it.

**A caption for a stream.** Every `run` writes what it is doing to
`run/live_status.txt` (`dbg/live_status.py`; `live_status_file` in
`debugger.toml`): the run's progress, the scenario and its mode, passed and
failed so far, time spent and an estimate of the rest (from the timings,
above). It is written when a
scenario starts and ends and once a second in between, whole and swapped in,
and a failure to write it never touches the run. `python3 -m dbg.obs_overlay`
puts a text source into the scene OBS has on air that reads the file (over
obs-websocket on 127.0.0.1:4455, with the password from OBS's own config);
`--remove` takes it out. The font has to be one OBS's Flatpak can see
(Noto Sans CJK SC): the host's own fonts showed as boxes.

During a run of more than one scenario the character says, after each one, how the run stands: the scenario that just ended and how, done/total, the time the rest will take (from the timings), and which scenario is next (`say_progress` in `dbg/scenario.py`).

On the command line: `dst-debugger m '<lua>'` (or `-f file`) runs Lua inside the
environment of the mod under test on the client (its globals and `GLOBAL`
visible), and `dst-debugger run
... --log FILE` writes the whole output to the file while the result lines
still reach the terminal (for long runs in the background).

A failed run prints the lines that repeat most among the usual suspects
(discarded clicks, dropped actions, failed performs, failed mod states, errors)
and leaves `run/reports/<stamp>-<name>/` with the timeline slice, those
symptoms, a screenshot and the on-screen text:

```
FAIL  chop  predict=off  62.1s  timed out after 60.0s waiting for all trees to be chopped
        6x  first 04:21:20.719  S [t] click L WALKTO -> NO MATCH (server resolved lmb=CHOP evergreen w/axe rmb=nil enabled=true)
        6x  first 04:21:22.212  C [ActionQueue] Machine finish: WalkNearTarget FAILED APPROACH_WALK_STUCK
```

```sh
dst-debugger run --list
dst-debugger run smoke latency crash           # rig self-test
dst-debugger run chop pick --predict on,off --net good,poor -v
```

`t.arena()` always sets up at the same place, "home": the nearest spot to the
spawn portal with only land for 32 units around (`dst-debugger s 'return
dbg.home()'`). An arena built wherever the player stood moved a little with
every run, until a row of trees ended up in the sea. `player.arena(dx=, dz=)`
puts a second player at an offset from home.

The rig's own scenarios test the rig itself and need no mod (the mod under test brings its own:
`scenarios` in its `dst-debugger.toml`, listed together with these by `run --list`):

| Scenario | What it does |
|---|---|
| `smoke` | both bridges answer, clocks and waits work, the client is in the rig world |
| `crash` | three kinds of Lua error are recovered without the error screen and without a restart |
| `latency` | every client's latency to the server, measured from the timeline, matches its network profile |
| `linkage` | how old the client's picture is after the server has a new neighbourhood to send (a far teleport made on the scenario's link) |

Measuring on the lossy profiles: a lost or reordered packet stalls the
transport for about a second (in either direction), several times per run on
`awful`. Single results vary by a second or two; repeat and compare medians.
After a switch to a *faster* profile the stalls continue for up to a minute
(the transport's retransmission timers were set on the slow link): order runs
from fast to slow (`--net good,poor,awful` does) and let the link settle
before a new series. When a run switches the profile, the mod's
`net_changed` Lua (config) is run, so that what the mod measured on the old
link is dropped.

Geometry trap: never put targets on the straight line through the player. A
character walking exactly head-on into an obstacle stays stuck against it —
vanilla clicks do too. `spawn_row` therefore defaults to `dz=2`; use `stagger`.

## How it works

```
 game client (Proton) ──UDP──▶ 10.99.0.2:10999 ─ relay in netns dstq, netem ─▶ 10.99.0.1:10998 dedicated server
 client2, client3 ..  ──UDP──▶ 10.99.0.3, .4 ..  ─ (own address, own netem band) ─▶
        │  customcommands.lua → lua/kernel.lua                                        │  same kernel
        └──────────────── HTTP long poll, 127.0.0.1:18765 ───────────────┬────────────┘
                                                              dst-debugger daemon (tmux: dst-debugger)
                                                                        ▲
                                                               dst-debugger CLI / scenarios
```

- **No bridge mod.** The game runs `customcommands.lua` on every Lua start, on
  the client (main menu included) and on the dedicated server. `dst-debugger install`
  writes a stub there that carries `lua/kernel.lua`: a long-poll loop that
  evals what the daemon hands it and ships prints, results and state back.
  `dst-debugger uninstall` removes it. With the daemon down the kernel only retries a
  local connection every two seconds.
- **Preludes.** `lua/prelude_common.lua`, `lua/prelude_<role>.lua` and
  `lua/trace.lua` are pushed whenever an instance says hello, so helpers and
  tracers change without restarting anything.
- **Desired state.** The daemon keeps the client where you want it: connects
  from the main menu, picks the character in the lobby, leaves and rejoins when
  the server was restarted underneath it. It connects once per attempt (a second
  connect while the first is in progress breaks the join) and presses the
  button of a "connection failed" dialog to try again.
- **Mods** describe themselves: `debugger.toml` names a mod's repository, and
  the `dst-debugger.toml` there says what is shipped, where it is deployed,
  which paths hot-reload, the Lua that rebuilds the mod, and where its
  scenarios are ("Setting it up").

Security note: the kernel executes Lua sent by whatever listens on
`127.0.0.1:18765`. That is fine on a development machine; run
`dst-debugger uninstall` before using the game for anything else if it bothers you.

## Engine facts learned the hard way (build 763928)

- **`debug.traceback` is the engine's error reporter.** Calling it raises the
  crash screen even inside `xpcall(fn, debug.traceback)`. A while after the
  screen appears the engine fails every script call; before that,
  `TheSim:ResetError()` plus removing `global_error_widget` undoes it.
- An uncaught error in a scheduled task aborts `Update` before it records the
  tick as seen, so the same tick (and the same error) runs again every frame.
- An error inside `customcommands.lua` on a dedicated server makes world
  generation fail with an empty message.
- `io.open` only accepts paths inside the game's data tree.
- `TheSim:QueryServer` callbacks arrive on a ~200 ms pump: one eval costs about
  0.2 s. Waits (`t.wait`, `dbg.wait_until`) run every frame inside the game and
  do not pay that.
- `TheSim:GetRealTime()` has one-second resolution. `os.clock()` is wall time on
  Windows builds (Proton too, 1 ms steps) and CPU time on Linux.
- Alt+Tab away from the game and Alt stays held as far as the game knows (the
  key-up goes to the window switcher): `CONTROL_FORCE_INSPECT` reads pressed on
  every poll and every click resolves to LOOKAT, until the focused game sees
  Alt pressed and released. `TheInputProxy:FlushInput()` clears it for one
  frame only. The game's own key events still say Alt is up, which is how the
  client prelude recognises the state; it then makes the game ignore the
  control (`dst-debugger status`: `stuck=FORCE_INSPECT(ignored)`).
- Request timing alone cannot place an instance's clock: the engine holds HTTP
  requests and callbacks for up to 200 ms, so a round trip only says "within
  ~140 ms". `os.time()` ticking over is the precise reference: the frame that
  first sees the new second is within one frame of it (see `clock_edge` in
  `lua/kernel.lua`).
- The engine calls `WallUpdate` through a cached reference: replacing the global
  has no effect. `HandleUserCmdQueue`, which it calls, is looked up every frame.
- An empty dedicated server stops ticking: both schedulers stand still.
  `WallUpdate` keeps running (twice per tick); the kernel's heartbeat rides on
  it. The tick clock stands still meanwhile, so the kernel starts a new "clock
  epoch" when it resumes and the daemon forgets what it measured before.
- `EntityScript:AddComponent` caches component classes in a file-local table; a
  hot reload has to clear that entry (the mod's `reload` Lua does it: `package.loaded` and that table).
- The server queues RPCs per player: one client tick's worth runs per server
  update, and whatever exceeds 20 queued is discarded with a single
  `Rate limiting RPCs from …` line (`networkclientrpc.lua`). `rpc<` in the
  timeline is the arrival, before that queue: an `rpc<` without a `DoAction`
  after it, next to that line, was thrown away.
- `Inventory:DestroyContents()` removes one item from each stack, not the stack
  (`RemoveItem` without `wholestack`); `dbg.empty_inventory()` does it properly.
- `-nosound` on the command line crashes the client while it loads prefabs.
- The game works from inside `data/` and reaches mods as `../mods`; it does not
  list symlinked directories there, and it hides `workshop-*` folders Steam
  does not report as subscribed.
- XWayland windows of the game can be moved and resized with `wmctrl -i -r <id>
  -e 0,x,y,w,h` (the game follows the resize); `wmctrl -l -G` then reports
  doubled positions, which is only a reporting quirk.
- Never `pkill -f` with a loose pattern: it also matches every shell and tmux
  server whose command line mentions the pattern. The rig matches by exact
  process name or pidfile.

## Layout

```
dst-debugger                 entry point
dbg/cli.py             commands            dbg/daemon.py   queues, timeline, desired state
dbg/rig.py             processes, netns    dbg/mods.py     sync / hot / reload / watch
dbg/scenario.py        scenario runner     dbg/api.py      Python client for the daemon
lua/kernel.lua         in-game bridge      lua/prelude_*.lua, lua/trace.lua   pushed helpers
dbg/config.py          settings, the mod manifest      dbg/timings.py   how long a run will take
scenarios/*.py         the rig's own scenarios         run/             timeline, reports, screenshots (not in git)
debugger.toml          this machine's settings (not in git; debugger.example.toml)
<mod>/dst-debugger.toml, <mod>/test/rig/   the mod under test: its manifest, scenarios and helpers
```

## Not done yet

- Host mode (the client hosting its own world, `ismastersim`) as a third column
  of the matrix.
- Extra clients only for a first client that runs under Proton.
- Different delay per direction of one link (up and down are shaped alike).
- Drag gestures in scenarios: the grid scenarios queue the job a drag would
  queue, they do not drag.
- An MCP wrapper; the CLI covers the same ground for an agent.
