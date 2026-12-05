"""Scenario runner.

A scenario is a Python file with a ``run(t)`` function. The server side builds
the situation (items, entities), the client side does what is under test, and
the scenario asserts the outcome within a time bound. Scenarios run against
the live rig, once per combination of lag compensation and network profile:

    dst-debugger run chop                       # current settings
    dst-debugger run chop --predict on,off --net good,poor
    dst-debugger run all --predict on,off

Where they come from: the rig's own ``scenarios/`` (they test the rig and need
no mod), and the folder the mod under test names as ``scenarios`` in its
``dst-debugger.toml``. The mod can bring helpers of its own for them
(``helpers``: a Python file with a class ``T`` derived from the one here, and
a ``Player`` if it likes); what the rig has to do with the mod between
scenarios it learns from the manifest's ``stop``, ``busy`` and ``ready``.

Every run leaves ``run/reports/<stamp>-<scenario>-<combo>/`` with the merged
timeline slice and a screenshot (kept for failures, and for passes with
``--keep``).
"""
from __future__ import annotations

import collections
from concurrent.futures import ThreadPoolExecutor
import functools
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path

from . import config, live_status, mods, rig, timings
from .api import DebuggerError
from .config import CFG, PROFILES

SCENARIOS = config.ROOT / "scenarios"
REPORTS = config.RUN / "reports"


# Host mode (`dst-debugger up --host`): the client hosts its world and is the server itself. There is no
# link to shape and nothing to predict, so a scenario runs once, with this in the place of the link's name.
HOST_NET = "host"


def hosting(dbg) -> bool:
    return bool(dbg.status().get("hosting"))


def server_roles(dbg) -> list[str]:
    """The instances to ask about the server's side: none of its own in host mode, where the client's
    answer is the server's."""
    return [] if hosting(dbg) else ["server"]


class Skip(Exception):
    """The scenario does not apply to the way the rig runs right now (host mode); not a verdict."""


class Fail(Exception):
    """The scenario's expectation did not hold."""


def pieces_expr(prefab: str, radius: float = 20) -> str:
    """Server Lua expression for T.pieces(): for waits."""
    return (f"(function() local x, _, z = dbg.player().Transform:GetWorldPosition() local n = 0 "
            f"for _, e in ipairs(TheSim:FindEntities(x, 0, z, {radius}, {{'_inventoryitem'}}, {{'INLIMBO'}})) do "
            f"if e.prefab == {lua(prefab)} then n = n + (e.components.stackable ~= nil "
            f"and e.components.stackable:StackSize() or 1) end end return n end)()")


def lua(value) -> str:
    """A Python value as a Lua literal."""
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "{" + ", ".join(lua(v) for v in value) + "}"
    if isinstance(value, dict):
        return "{" + ", ".join(f"[{lua(k)}] = {lua(v)}" for k, v in value.items()) + "}"
    raise TypeError(f"cannot turn {type(value).__name__} into Lua")


def existing(ids) -> str:
    """Server (or client) Lua expression: how many of these network ids still name an entity."""
    return (f"(function() local n = 0 for _, id in ipairs({lua(list(ids))}) do "
            f"if dbg.by_id(id) ~= nil then n = n + 1 end end return n end)()")


def each(ids, test: str) -> str:
    """Lua expression: how many of these entities pass `test`, a Lua expression about `e`."""
    return (f"(function() local n = 0 for _, id in ipairs({lua(list(ids))}) do local e = dbg.by_id(id) "
            f"if e ~= nil and ({test}) then n = n + 1 end end return n end)()")


# Open sea for a boat (radius 4) 10 units out from a shore: searched outwards from home.
FIND_SEA = """
local map = TheWorld.Map
local hx, hz = dbg.home()
local function sea(x, z) return map:IsOceanAtPoint(x, 0, z, false) end
local function land(x, z) return map:IsAboveGroundAtPoint(x, 0, z, false) end
for radius = 30, 400, 6 do
    for step = 0, 47 do
        local angle = step * 2 * math.pi / 48
        local dx, dz = math.cos(angle), math.sin(angle)
        local x, z = hx + dx * radius, hz + dz * radius
        if land(x, z) and land(x - dx * 3, z - dz * 3) and not sea(x + dx, z + dz) then
            local open = true
            for out = 3, 24 do
                for side = -8, 8, 4 do
                    if not sea(x + dx * out - dz * side, z + dz * out + dx * side) then open = false break end
                end
                if not open then break end
            end
            -- (what counts is the water: nothing a boat would run into within 8 of where it will lie, no other
            --  boat within 16. Until 2026-11-27 no plant or tree within 16 either, which takes in six units of
            --  shore: in a world 55 days old every stretch of shore had one, and the five boat scenarios failed
            --  before they began.)
            local bx, bz = x + dx * 10, z + dz * 10
            if open and #TheSim:FindEntities(bx, 0, bz, 8, nil, { "INLIMBO", "FX", "NOCLICK", "DECOR" }, { "structure", "tree", "boulder", "blocker", "wall" }) == 0
                and #TheSim:FindEntities(bx, 0, bz, 16, { "walkableplatform" }) == 0 then
                return { dx = dx, dz = dz, bx = x + dx * 10, bz = z + dz * 10 }
            end
        end
    end
end
return nil
"""

WORK_SLICE = 1.5  # seconds between looks at the mod's busy predicate in wait_work()


def _parallel(tasks: list) -> list:
    """Run independent callables concurrently (e.g. server + client RPCs)."""
    if len(tasks) <= 1:
        return [fn() for fn in tasks]
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = [pool.submit(fn) for fn in tasks]
        return [f.result() for f in futures]


class Player:
    """One game client and its character in a scenario: `t.player(2)`.

    The same helpers as on `t` (which always mean the first client), aimed at
    this client and, on the server, at this client's character."""

    def __init__(self, t: "T", index: int) -> None:
        self.t = t
        self.index = index
        self.role = "client" if index == 1 else f"client{index}"
        session = t.dbg.session(self.role)
        if not session or not session["alive"] or session["state"].get("phase") != "world":
            raise Fail(f"{self.role} is not in the world (`dst-debugger clients {index}`)")
        self.userid = session["state"].get("userid")
        if not self.userid:
            raise Fail(f"{self.role} has not reported its user id yet")

    def client(self, code: str, timeout: float = 10.0):
        values = self.t.dbg.call(self.role, code, timeout=timeout)
        return values[0] if values else None

    def mod(self, code: str, timeout: float = 10.0):
        """Lua inside the environment of the mod under test, on this client."""
        return self.client(f"return dbg.modeval({lua(self.t.need_mod())}, {lua(code)})", timeout=timeout)

    def stop(self, reason: str = "TEST_DONE") -> None:
        """End whatever the mod under test is doing on this client (`stop` of its manifest)."""
        hook = self.t.hooks.get("stop")
        if hook:
            self.mod(f"local reason = {lua(reason)} {hook}")

    def busy(self) -> bool:
        """Is the mod under test at work on this client (`busy` of its manifest)? False without one."""
        hook = self.t.hooks.get("busy")
        return bool(hook and self.mod(hook))

    def wait_idle(self, timeout: float, what: str | None = None) -> float:
        """Until the mod under test is at work no more on this client; returns the seconds it took."""
        hook = self.t.hooks.get("busy")
        if not hook:
            raise Fail("rig: the mod under test names no `busy` in its dst-debugger.toml: wait_idle() cannot tell")
        return self.wait(f"not dbg.modeval({lua(self.t.need_mod())}, {lua(hook)})", timeout,
                         what or f"the mod on {self.role} to finish")

    def server(self, code: str, timeout: float = 10.0):
        """Server Lua in which "the player" of every dbg helper is this character."""
        return self.t.server(f"return dbg.as_player({lua(self.userid)}, function() {code} end)", timeout=timeout)

    def wait(self, expr: str, timeout: float, what: str | None = None) -> float:
        return self.t.wait(self.role, expr, timeout, what)

    def arena(self, clear: float = 16, dx: float = 0, dz: float = 0) -> None:
        """This player at home (see T.arena), or at an offset from it, with nothing around."""
        self.settle()
        info = self.server(
            f"dbg.go_home({dx}, {dz}) dbg.reset_player() local n = dbg.clear({clear}) "
            f"local inv = dbg.player().components.inventory "
            f"local empty = inv ~= nil and inv.activeitem == nil and next(inv.equipslots) == nil and next(inv.itemslots) == nil "
            f"return {{ removed = n, empty = empty }}"
        )
        removed = info["removed"] if isinstance(info, dict) else info
        empty = bool(info.get("empty")) if isinstance(info, dict) else False
        self.arrive(dx, dz, empty=empty)
        self.t.step(f"{self.role}: arena ready ({removed} entities removed)")

    def check_pace(self) -> None:
        """A game client whose window is hidden behind others (or minimised) is
        throttled by the compositor to about one frame a second: everything it
        does and sees is then several seconds late, and every timing in the run
        would be a measurement of that."""
        # the game's own count of its last whole second (dbg.pace_last); standing still to count here cost
        # 0.6 s per arena, a minute and a half in a run of every scenario
        last = self.client("return dbg.pace_last ~= nil and dbg.pace_last() or nil")
        if isinstance(last, dict) and last.get("age", 9) <= 2 and last.get("ticks", 0) >= 20:
            return
        first = self.client("return GetTick()")
        began = time.time()
        time.sleep(0.6)
        ticks = (self.client("return GetTick()") - first) / (time.time() - began)
        if ticks < 20:
            raise Fail(f"rig: {self.role} runs at {ticks:.0f} ticks/s instead of 30: its game window is hidden "
                       f"or minimised and the compositor throttles it. Make the window visible.")

    def settle(self) -> None:
        """End what the last scenario left running here: pace check, the mod's work, and a
        walk towards something out of reach — batched into one client call."""
        stop_code = ""
        hook = self.t.hooks.get("stop")
        if hook and self.t.mod_name is not None:
            stop_code = (f"if dbg.mod({lua(self.t.mod_name)}) ~= nil then "
                         f"pcall(dbg.modeval, {lua(self.t.mod_name)}, {lua('local reason = \"TEST_SETUP\" ' + hook)}) end ")
        last = self.client(
            f"local p = dbg.pace_last ~= nil and dbg.pace_last() or nil "
            f"{stop_code}"
            f"dbg.stand_still() "
            f"return p"
        )
        if not (isinstance(last, dict) and last.get("age", 9) <= 2 and last.get("ticks", 0) >= 20):
            self.check_pace()

    def arrive(self, dx: float = 0, dz: float = 0, empty: bool = False) -> None:
        """Until this client has its character at home too (a far teleport takes
        a moment to load, a slow link longer). When `empty` is True (after
        dbg.reset_player() emptied inventory on the server), also wait until the
        client sees the empty hands/cursor/pockets so a fast follow-up setup
        never reads the previous scenario's stale tool."""
        if self.t._home is None:
            hx, hz = self.t.dbg.call("server", "return dbg.home()")
            self.t._home = (hx, hz)
        x, z = self.t._home
        empty_cond = (
            " and ThePlayer.replica.inventory ~= nil"
            " and ThePlayer.replica.inventory:GetActiveItem() == nil"
            " and next(ThePlayer.replica.inventory:GetEquips()) == nil"
            " and next(ThePlayer.replica.inventory:GetItems()) == nil"
            if empty else ""
        )
        # 60 s: coming back from far away (a shore) over the awful link, the
        # client has a whole neighbourhood to receive first
        self.wait(f"ThePlayer ~= nil and ThePlayer:GetDistanceSqToPoint({x + dx}, 0, {z + dz}) < 9{empty_cond}", 60,
                  f"{self.role} to arrive at the arena")

    def teleport_to(self, other: "Player", dx: float = 0, dz: float = 0) -> None:
        self.t.server(f"local o = dbg.player({lua(other.userid)}) local x, _, z = o.Transform:GetWorldPosition() "
                      f"return dbg.as_player({lua(self.userid)}, function() return dbg.teleport(x + {dx}, z + {dz}) end)")

    def give(self, prefab: str, count: int = 1) -> None:
        self.server(f"return dbg.give({lua(prefab)}, {count})")

    def spawn_row(self, prefab: str, count: int, spacing: float = 3, dx: float = 3, dz: float = 2, **opts) -> list[dict]:
        return self.server(f"return dbg.spawn_row({lua(prefab)}, {count}, {spacing}, {dx}, {dz}, {lua(opts)})")


class T:
    """What a scenario gets: both instances, waits, checks, and the setup helpers.

    A mod under test can derive its own from this one (`helpers` of its manifest) and add what its scenarios
    need; `Player` is the class of `t.player(n)`."""

    Player = Player

    def __init__(self, dbg, name: str, predict: bool | None, net: str | None, verbose: bool) -> None:
        self.dbg = dbg
        self.name = name
        self.predict = predict
        self.net = net
        self.host = net == HOST_NET        # the client is the server: no link, no prediction, no second client
        # underground (`up --caves`): "server" is the caves' shard, the clock is the master's, and it is dark
        self.cave = dbg.status().get("shard") == "caves"
        self.verbose = verbose
        spec = config.mod_or_none()
        self.mod_name = spec["modname"] if spec else None       # None: no mod under test is configured
        self.hooks = {key: spec[key] for key in ("stop", "busy", "ready") if spec and spec.get(key)}
        self.started = time.time()
        self.metrics: dict[str, object] = {}
        self.slow_waits: dict[str, float] = {}  # wait expression -> average ms per frame
        self.character: str | None = None  # what become() changed the first client's character to
        self.camera: float | None = None   # the heading before straight_camera()
        self.tracing_place = False         # trace_place() is on
        self._home: tuple[float, float] | None = None
        self.spans: list[tuple[str, float, float]] = []  # what the rig did when: (helper, from, to), time.monotonic()
        self.depth = 0                     # inside a helper: what it calls is its own time
        # "The player" of the server's helpers is the first client's character, whoever joined first:
        # after a relay restart the second client was back sooner, the server's first player was its
        # character, and every scenario sent that one home and waited a minute for the other.
        st_now = dbg.status()
        sessions_now = st_now.get("sessions") or {}
        session = sessions_now.get("client")
        first = session and session["alive"] and session["state"].get("userid")
        srv_role = "caves" if st_now.get("shard") == "caves" else "server"
        srv_boot = (sessions_now.get(srv_role) or {}).get("boot")
        self._first_userid = first
        if first and getattr(dbg, "_last_first_player", None) != (srv_boot, first):
            dbg.call("server", f"dbg.first_player = {lua(first)} return true", timeout=10)
            dbg._last_first_player = (srv_boot, first)

    # ---- talking to the instances ---------------------------------------
    def server(self, code: str, timeout: float = 10.0):
        return self.dbg.server(code, timeout=timeout)

    def client(self, code: str, timeout: float = 10.0):
        return self.dbg.client(code, timeout=timeout)

    def need_mod(self) -> str:
        if self.mod_name is None:
            raise Fail("rig: no mod under test is configured ([mods.<name>] in debugger.toml)")
        return self.mod_name

    def mod(self, code: str, timeout: float = 10.0):
        """Run Lua inside the environment of the mod under test on the client (its globals are visible)."""
        return self.dbg.client(f"return dbg.modeval({lua(self.need_mod())}, {lua(code)})", timeout=timeout)

    def player(self, index: int) -> Player:
        """Client <index> and its character (1 = the first client)."""
        return self.Player(self, index)

    def step(self, text: str) -> None:
        self.dbg.note(f"[{self.name}] {text}")
        if self.verbose:
            print(f"    {time.time() - self.started:6.2f}s  {text}", flush=True)

    def shot(self, label: str, client: int = 1) -> str | None:
        """A picture of the game window at this moment, kept as run/shots/<scenario>-<label>.jpg (the last run's
        only), and a step that names it: what a scenario did is looked at, not only read from its log. Never
        fails a run: None when no picture could be taken."""
        path = config.RUN / "shots" / f"{self.name}-{label}.jpg"
        try:
            rig.screenshot(path, index=client)
        except (Exception, SystemExit) as error:
            self.step(f"no picture ({error})")
            return None
        self.step(f"picture: {path}")
        return str(path)

    # ---- timeline -------------------------------------------------------
    def mark(self, name: str) -> str:
        """Drop a marker; pass the returned id to lines()."""
        mark = f"{self.name}:{name}:{time.time_ns()}"
        self.dbg.mark(mark)
        return mark

    def lines(self, mark: str, grep: str | None = None, role: str | None = None,
              settle: float | None = None) -> list[tuple[float, str, str]]:
        """Timeline lines since a mark as (epoch_ms, C|S|=, text), ordered by stamp."""
        if settle is None:
            flush_logs(self.dbg)
        else:
            time.sleep(settle)
        server = role in ("S", "server")
        rows = self.dbg.logs(mark=mark, grep=grep, role=None if self.host and server else role)["lines"]
        out = [(ms, tag, text) for _, ms, tag, text in rows]
        if self.host and (role is None or server):
            # A host is its own server: what its trace saw (`[t] `) and what server-side prelude hooks
            # printed (`[dst-debugger] `) happened on the server too. Mirror them as `S` so scenarios
            # querying server lines get the same view with and without a dedicated server.
            twins = [(ms, "S", text) for ms, tag, text in out
                     if tag == "C" and (text.startswith("[t] ") or text.startswith("[dst-debugger] "))]
            if server:
                out = [row for row in out if row[1] == "S"]
            out = sorted(out + twins, key=lambda row: row[0])
        return out

    # ---- expectations ---------------------------------------------------
    def check(self, condition, message: str) -> None:
        if not condition:
            raise Fail(message)

    def wait(self, role: str, expr: str, timeout: float, what: str | None = None) -> float:
        """Until the Lua expression is truthy in `role`; returns seconds waited."""
        met, elapsed, _ = self.dbg.wait(role, expr, timeout)
        # the expression runs every frame inside the game: a dear one slows the instance it runs in
        cost = getattr(self.dbg, "last_wait_cost", None) or {}
        if cost.get("ms", 0) > SLOW_WAIT_MS and cost.get("evals", 0) >= 3:
            key = f"{role}: {' '.join(expr.split())[:110]}"
            self.slow_waits[key] = max(self.slow_waits.get(key, 0.0), float(cost["ms"]))
        if not met:
            raise Fail(f"timed out after {elapsed:.1f}s waiting for {what or expr}")
        return elapsed

    def wait_client(self, expr: str, timeout: float, what: str | None = None) -> float:
        return self.wait("client", expr, timeout, what)

    def wait_server(self, expr: str, timeout: float, what: str | None = None) -> float:
        return self.wait("server", expr, timeout, what)

    # ---- setup ----------------------------------------------------------
    def arena(self, clear: float = 16, phase: str | None = "day") -> None:
        """A healthy empty-handed player at home, nothing else around, and the
        clock at the start of `phase` (None leaves the time of day alone). Home
        is one fixed spot with only land around it, so what a scenario spawns
        never ends up in the sea. Only state is set up: the rules of the game
        are not touched."""
        clock = f"dbg.set_phase({lua(phase)}) " if phase else ""
        first = self.player(1)
        slow_link = self.net not in (None, "good", "off", HOST_NET)
        if slow_link:
            first.settle()
            far = self.server("local x, z = dbg.home() return dbg.player():GetDistanceSqToPoint(x, 0, z) > 1600")
        else:
            first.settle()
            far = False
        if self.cave:
            # the calendar and the time of day are the master's, the caves follow it
            self.dbg.call("master", f"dbg.mild_season() {clock}return true")
            clock = ""
        with self.clean_link(far):
            info = self.server(
                f"dbg.mild_season() {clock}dbg.go_home() dbg.reset_player() "
                f"local n = dbg.clear({clear}) local hx, hz = dbg.home() "
                f"local inv = dbg.player().components.inventory "
                f"local empty = inv ~= nil and inv.activeitem == nil and next(inv.equipslots) == nil and next(inv.itemslots) == nil "
                f"return {{ removed = n, x = hx, z = hz, empty = empty }}"
            )
            removed = info["removed"] if isinstance(info, dict) else info
            empty = bool(info.get("empty")) if isinstance(info, dict) else False
            if isinstance(info, dict) and info.get("x") is not None:
                self._home = (float(info["x"]), float(info["z"]))
            first.arrive(empty=empty)
        if self.cave:
            self.light()
        self.step(f"arena ready ({removed} entities removed)")

    def light(self, on: bool = True, radius: float = 40) -> None:
        """The rig's light over home, for the server and for every client (the caves are always dark, and
        an arena there is lit; the rules of the dark are the game's wherever it does not reach).
        `light(False)` takes it away: a scenario about the dark underground."""
        if self._home is None:
            hx, hz = self.dbg.call("server", "return dbg.home()")
            self._home = (float(hx), float(hz))
        x, z = self._home
        code = f"return dbg.light({x}, {z}, {radius})" if on else "return dbg.light()"
        tasks = [lambda: self.server(code)]
        if not self.host:
            tasks += [(lambda r=role: self.dbg.call(r, code, timeout=5)) for role in mods.client_roles(self.dbg)]
        _parallel(tasks)

    def clean_link(self, wanted: bool = True):
        """For a far teleport. The client then has a whole neighbourhood to
        receive; over a slow link that takes a minute, and all it sees in that
        time is that much late (an equip showed 13 s after the server did it).
        The trip is not what a scenario measures: it is made on the good link,
        and the scenario's link is put back afterwards."""
        t = self

        class Trip:
            def __enter__(self):
                self.slow = wanted and t.net not in (None, "good", "off", HOST_NET)
                if self.slow:
                    set_net(t.dbg, "good", settle=0)  # nothing is clicked on this link

            def __exit__(self, *exc):
                if not self.slow:
                    return False
                try:
                    if exc[0] is None:
                        # the server goes on sending the new neighbourhood for a
                        # while after the client "is there": a marker spawned now
                        # arrives behind all of it (the stream is ordered)
                        # (where the character stands: a step beside it can be water when the trip ends at a shore,
                        #  the marker sinks, and removing it was "attempt to index a nil value" at the water's
                        #  edge on a poor link. A server that merges loose items may have taken it too.)
                        marker = t.server("local m = SpawnPrefab('flint') local x, _, z = dbg.player().Transform:GetWorldPosition() "
                                          "m.Transform:SetPosition(x, 0, z) return m.Network:GetNetworkID()")
                        t.wait_client(f"dbg.by_id({marker}) ~= nil", 60, "the new surroundings to reach the client")
                        t.server(f"local m = dbg.by_id({marker}) if m ~= nil then m:Remove() end return true")
                        # Waiting for the removal to replicate proves a second ordered round trip after
                        # the neighbourhood finished streaming, replacing most of the blind 5 s sleep.
                        t.wait_client(f"dbg.by_id({marker}) == nil", 15, "the marker removal to reach the client")
                        time.sleep(1.0)
                finally:
                    set_net(t.dbg, t.net)
                return False

        return Trip()

    def travel(self, x: float, z: float, what: str = "the character to arrive") -> None:
        """Teleport far away and wait until the client is there (see clean_link)."""
        with self.clean_link():
            self.server(f"return dbg.teleport({x}, {z})")
            self.wait_client(f"ThePlayer:GetDistanceSqToPoint({x}, 0, {z}) < 9", 60, what)

    def become(self, character: str) -> None:
        """The first client plays another character from here on (Webber for
        spider dens, Wormwood for seeds outside a farm). Its character is
        despawned, which puts the client back into the character selection,
        and the rig picks `character` there as it does after a join. The run
        puts the configured character back when the scenario is over. Call it
        before `arena()`: the new character starts at the portal."""
        if self.server("local p = dbg.player() return p ~= nil and p.prefab or nil") == character:
            return
        if self.server("return dbg.player() ~= nil"):
            self.player(1).settle()
            # Never call c_despawn while multiplayer_portal's spawn fade-in still has
            # playercontroller disabled (~2.87s): its delayed colourtweener:StartTween overwrites
            # c_despawn's colourtweener callback and cancels PlayerRemove.
            self.wait_server(
                "(function() local p = dbg.player() return p == nil or p.player_classified == nil "
                "or p.player_classified.iscontrollerenabled:value() end)()",
                6, "the previous portal spawn animation to finish before despawning",
            )
        self.character = character
        self.dbg.want(character=character)
        self.server("local p = dbg.player() if p ~= nil then c_despawn(p) end return true")
        self.wait_server(f"dbg.player() ~= nil and dbg.player().prefab == {lua(character)}", 120,
                         f"the server to have a {character}")
        ready = "true"
        if self.mod_name is not None:  # the mod under test is loaded and, if it says how to tell, ready
            mod = lua(self.mod_name)
            ready = f"dbg.mod({mod}) ~= nil"
            if self.hooks.get("ready"):
                ready += f" and dbg.modeval({mod}, {lua(self.hooks['ready'])})"
        self.wait_client(f"ThePlayer ~= nil and ThePlayer.prefab == {lua(character)} "
                         f"and ThePlayer.components.playercontroller ~= nil "
                         f"and dbg.state().phase == 'world' and ThePlayer:GetTimeAlive() >= 0.25 and {ready}", 120,
                         f"the client to play {character}")
        self.wait_server(
            "(function() local p = dbg.player() return p ~= nil "
            "and (p.player_classified == nil or p.player_classified.iscontrollerenabled:value()) "
            "and (p.sg == nil or p.sg:HasStateTag('idle') or p.sg:HasStateTag('moving')) end)()",
            6, "the spawn animation at the portal",
        )
        self.dbg.eval("client", "return dbg.isolate_input(900)", timeout=5)
        if self.predict is not None:
            set_predict(self.dbg, self.predict)
        # The change is not part of what the scenario measures: a client in the character selection is not
        # simulating, and a host's world stands still with it (three seconds at 0 ticks in host mode,
        # which otherwise trips the hidden-window pace check).
        pace_reset(self.dbg)
        self.step(f"playing {character}")

    def give(self, prefab: str, count: int = 1) -> None:
        self.server(f"return dbg.give({lua(prefab)}, {count})")

    # ---- the cursor, the camera ----------------------------------------
    def hold(self, prefab: str, count: int = 1, uses: float | None = None) -> None:
        """A stack of `prefab` on the cursor (with `uses` left, for an item
        that wears out), seen by the client before this returns."""
        fn = f", function(item) item.components.finiteuses:SetUses({uses}) end" if uses is not None else ""
        self.server(f"return dbg.hold({lua(prefab)}, {count}{fn})")
        self.wait_client(f"(function() local item = ThePlayer.replica.inventory:GetActiveItem() "
                         f"return item ~= nil and item.prefab == {lua(prefab)} end)()", 10,
                         f"the {prefab} to reach the cursor")

    def clear_cursor(self, keep: bool = False) -> None:
        """Nothing on the cursor: what was there is removed, or (keep) put back into the pack."""
        self.server(f"return dbg.clear_cursor({lua(keep)})")
        self.wait_client("ThePlayer.replica.inventory:GetActiveItem() == nil", 10, "the cursor to be empty")

    def pieces(self, prefab: str, radius: float = 20) -> int:
        """How many pieces of `prefab` lie around the character, a stack counted as what it holds (a server
        that merges loose things into stacks leaves one entity where a scenario dropped five)."""
        return self.server("return " + pieces_expr(prefab, radius))

    def cursor_count(self) -> int:
        """How many items the cursor stack holds on the server (0: nothing on the cursor)."""
        return self.server("local item = dbg.player().components.inventory:GetActiveItem() if item == nil then return 0 end "
                           "return item.components.stackable ~= nil and item.components.stackable:StackSize() or 1")

    def point(self, x: float | None = None, z: float | None = None, entity: int | None = None) -> None:
        """The mouse of this scenario: over the world point (x, z), and over `entity` (a network id) if one is
        given. The game's own questions about the mouse are answered with it until the scenario ends or
        point() takes it away (dbg.point in the client prelude says what that covers)."""
        if x is None:
            self.client("return dbg.point()")
        else:
            self.client(f"return dbg.point({x}, {z}, {lua(entity)})")

    def press(self, control: str, down: bool | None = None, hold: float = 0.1) -> None:
        """A control (the name of one of the game's CONTROL_ constants, "CONTROL_SECONDARY") pressed and let
        go again after `hold` seconds, as the game hears it from the mouse or the keyboard; down=True only
        presses, down=False only lets go."""
        if down is None:
            self.client(
                f"return dbg.defer(function(resolve) "
                f"dbg.press({control}, true) "
                f"TheGlobalInstance:DoTaskInTime({hold:g}, function() dbg.press({control}, false) resolve(true, true) end) "
                f"end)"
            )
        else:
            self.client(f"return dbg.press({control}, {lua(down)})")

    def click(self, control: str, count: int = 1, gap: float = 0.15) -> None:
        """A click of a control, or `count` of them `gap` seconds apart (2: a double click), timed inside the
        game; returns when the last one has been let go."""
        self.client(f"return dbg.click({control}, {count}, {gap})")

    def straight_camera(self, heading: float = 90) -> None:
        """Look along a world axis for the rest of the scenario. A dragged box
        is a rectangle on the screen: at the game's default heading of 45 a
        box along the world's axes is a diagonal one to the grid planner."""
        old = self.client(f"local old = TheCamera:GetHeadingTarget() TheCamera:SetHeadingTarget({heading}) "
                          f"TheCamera:Snap() return old")
        if self.camera is None:
            self.camera = old

    def equip(self, prefab: str) -> int:
        """A fresh `prefab` equipped (a tool in the hand, a hat on the head), seen by the client; returns its id."""
        item = self.server(f"""
            local item = SpawnPrefab({lua(prefab)})
            if item == nil then error("unknown prefab: " .. {lua(prefab)}, 0) end
            dbg.player().components.inventory:Equip(item)
            return dbg.describe(item).id""")
        self.wait_client(f"(function() for _, item in pairs(ThePlayer.replica.inventory:GetEquips()) do "
                         f"if item.prefab == {lua(prefab)} then return true end end return false end)()", 10,
                         f"the equipped {prefab} to reach the client")
        return item

    def wear_pack(self, prefab: str = "backpack") -> int:
        """A pack on the character's back, seen by the client; returns its id."""
        pack = self.server(f"return dbg.wear_pack({lua(prefab)}).id")
        self.wait_client("ThePlayer.replica.inventory:GetOverflowContainer() ~= nil", 10, "the pack to reach the client")
        return pack

    def pack(self, prefab: str, count: int = 1) -> None:
        """`count` of `prefab` into the worn pack (dbg.packed() on the server says what it holds)."""
        self.server(f"return dbg.pack({lua(prefab)}, {count}).id")

    def fill_pockets(self, leave: int = 0) -> int:
        """Every free pocket but `leave` taken by a trinket of its own kind, so that whatever the character gets
        next goes into the worn pack (or nowhere); returns how many pockets were filled."""
        filled = self.server(f"return dbg.fill_pockets({leave})")
        self.wait_client(f"ThePlayer.replica.inventory:Has('trinket_{filled}', 1)" if filled else "true", 10,
                         "the full pockets to reach the client")
        return filled

    def packed(self, prefab: str) -> int:
        """How many of `prefab` the worn pack holds."""
        return self.server(f"return dbg.packed()[{lua(prefab)}] or 0")

    def night_fire(self, dx: float = -3, dz: float = -3) -> int:
        """A full fire pit at an offset from home, burning: a scenario that
        works at night for longer than the darkness lets a character live
        stands in its light. Returns its id (the arena of the next scenario
        clears it)."""
        fire = self.server(f"""
            local fire = dbg.spawn('firepit', {dx}, {dz})
            dbg.by_id(fire.id).components.fueled:SetPercent(1)
            return fire.id""")
        self.wait_replicated([fire])
        self.wait_server("dbg.player():IsInLight()", 10, "the fire to light the character")
        return fire

    def put_on_boat(self, prefab: str = "boat") -> tuple[float, float, int]:
        """A boat on open sea near home and the character standing on it: returns (x, z, boat id).
        Things for the deck are spawned at offsets from (x, z); leave_boat() ends it."""
        found = self.server(
            f"local sea = (function()\n{FIND_SEA}\nend)()\n"
            f"if sea == nil then return nil end\n"
            f"local boat = SpawnPrefab({lua(prefab)})\n"
            f"boat.Transform:SetPosition(sea.bx, 0, sea.bz)\n"
            f"return {{ bx = sea.bx, bz = sea.bz, boat = boat.Network:GetNetworkID() }}",
            timeout=30,
        )
        self.check(found, "no empty stretch of open sea found near home")
        bx, bz, boat = found["bx"], found["bz"], found["boat"]
        # (the boat first comes into the client's sight on the way: open sea can be hundreds of units from home)
        self.travel(bx, bz, "the character to arrive at the boat")
        self.wait_client(
            f"dbg.by_id({boat}) ~= nil and ThePlayer:GetCurrentPlatform() ~= nil",
            10, "the client to see the character on the boat",
        )
        self.wait_server("dbg.player():GetCurrentPlatform() ~= nil", 10, "the server to see the character on the boat")
        self.step(f"on the boat at ({bx:.0f}, {bz:.0f})")
        return bx, bz, boat

    def leave_boat(self, boat: int, extra=()) -> None:
        """Back home first (a boat that is removed takes whoever stands on it along), then the boat and what
        was put on it are removed."""
        ids = ", ".join(map(str, [boat, *extra]))
        self.server(f"dbg.go_home() for _, id in ipairs({{{ids}}}) do local e = dbg.by_id(id) "
                    f"if e ~= nil then e:Remove() end end return true")

    def stop(self, reason: str = "TEST_DONE") -> None:
        """End whatever the mod under test is doing (what a scenario does in its `finally`)."""
        self.player(1).stop(reason)

    def busy(self) -> bool:
        """Is the mod under test at work on the first client (`busy` of its manifest)?"""
        return self.player(1).busy()

    def wait_idle(self, timeout: float, what: str | None = None) -> float:
        """Until the mod under test is at work no more; returns the seconds it took."""
        return self.player(1).wait_idle(timeout, what or "the mod to finish")

    def cleanup(self) -> None:
        """What straight_camera(), watches, or tracing changed, put back. The run calls this after every
        scenario; a mod's own T adds what its helpers changed."""
        client_parts = []
        if self.camera is not None:
            client_parts.append(f"TheCamera:SetHeadingTarget({self.camera}) TheCamera:Snap()")
            self.camera = None
        client_parts.append("if dbg.stop_watches ~= nil then dbg.stop_watches() end")
        if self.tracing_place:
            self.trace_place(False)
        code = " ".join(client_parts) + " return true"
        roles = mods.client_roles(self.dbg)
        if roles:
            _parallel([
                (lambda r=role: self.dbg.eval(r, code if r == "client" else "if dbg.stop_watches ~= nil then dbg.stop_watches() end return true", timeout=5))
                for role in roles
            ])

    def trace_place(self, on: bool = True) -> None:
        """Where the server has the character and where each client has it, into the timeline while they move
        (`[dst-debugger] place: (x, z) on <boat or ->`). For a fault in which the two are apart. Off again
        at the scenario's end. `DSTD_TRACE_PLACE=1 dst-debugger run ..` switches it on for a whole run."""
        self.tracing_place = on
        code = f"return dbg.trace_place({lua(on)})"
        self.server(code)
        for role in mods.client_roles(self.dbg):
            self.dbg.eval(role, code, timeout=5)

    def spawn_row(self, prefab: str, count: int, spacing: float = 3, dx: float = 3, dz: float = 2,
                  **opts) -> list[dict]:
        ents = self.server(f"return dbg.spawn_row({lua(prefab)}, {count}, {spacing}, {dx}, {dz}, {lua(opts)})")
        ids = [e["id"] for e in ents]
        # the client learns about new entities a round trip later
        self.wait_client(f"(function() for _, id in ipairs({lua(ids)}) do if dbg.by_id(id) == nil then "
                         f"return false end end return true end)()", 10, f"{prefab} to reach the client")
        return ents

    def spawn_batch(self, specs: list[dict], wait: bool = True) -> list:
        """Spawn several single entities and/or rows in ONE server call and ONE replication wait.

        Each spec is either:
          * {"prefab": name, "dx": x, "dz": z, "opts": {...}, "fn": "function(e) ... end"}
          * {"row": name, "count": n, "spacing": s, "dx": x, "dz": z, "opts": {...}}
        Returns a list matching `specs` (dict for single items, list[dict] for rows)."""
        lines = ["local out, all_ids = {}, {}"]
        for spec in specs:
            if "row" in spec:
                opts_lua = lua(spec.get("opts") or {})
                lines.append(
                    f"do local ents = dbg.spawn_row({lua(spec['row'])}, {int(spec['count'])}, "
                    f"{float(spec.get('spacing', 3))}, {float(spec.get('dx', 3))}, {float(spec.get('dz', 2))}, {opts_lua}) "
                    f"out[#out + 1] = ents for _, e in ipairs(ents) do all_ids[#all_ids + 1] = e.id end end"
                )
            else:
                opts = dict(spec.get("opts") or {})
                fn_src = spec.get("fn")
                if fn_src:
                    parts = [f"[{lua(k)}] = {lua(v)}" for k, v in opts.items()]
                    parts.append(f"fn = {fn_src}")
                    opts_lua = "{" + ", ".join(parts) + "}"
                else:
                    opts_lua = lua(opts)
                lines.append(
                    f"do local e = dbg.spawn({lua(spec['prefab'])}, {float(spec.get('dx', 0))}, "
                    f"{float(spec.get('dz', 0))}, {opts_lua}) out[#out + 1] = e all_ids[#all_ids + 1] = e.id end"
                )
        lines.append("return { out = out, ids = all_ids }")
        res = self.server("\n".join(lines), timeout=15)
        ids = res["ids"] if isinstance(res, dict) and isinstance(res.get("ids"), list) else []
        if wait and ids:
            self.wait_replicated(ids)
        return res["out"] if isinstance(res, dict) else []

    # ---- what the server spawned, what the mod brings about ---------------
    def wait_replicated(self, ids: list[int], timeout: float = 10) -> float:
        """Entities the server just spawned reach the client a network delay
        (plus a tick or two) later; until then the client cannot refer to them."""
        missing = (f"(function() for _, id in ipairs({lua(ids)}) do "
                   f"if dbg.by_id(id) == nil then return false end end return true end)()")
        return self.wait_client(missing, timeout, "the spawned entities to reach the client")

    def wait_work(self, expr: str, timeout: float, what: str | None = None, role: str = "server") -> float:
        """Until the Lua expression is truthy in `role`, like wait_server(), for a result the mod at work is
        to bring about: when the mod is at work no more (`busy` of its manifest) and the result is still not
        there, this fails at once (and says so) instead of sitting out the timeout."""
        # Timed by the game's own clock in `role`, and by a task of the game's own that looks every tick
        # and notes when the expression first held: the rig's looks come in slices with a call to the
        # client between them, and a result that came about in such a gap was once timed 1.4 s late.
        begun = float(self.dbg.call(role, (
            "if dbg.work_watch then dbg.work_watch:Cancel() end "
            "dbg.work_watch = false dbg.work_met = false dbg.work_err = false "
            "dbg.work_watch = TheWorld:DoPeriodicTask(0, function() "
            f"if dbg.work_met or dbg.work_err then return end "
            f"local ok, met = pcall(function() return {expr} end) "
            "if not ok then dbg.work_err = tostring(met) if dbg.work_watch then dbg.work_watch:Cancel() dbg.work_watch = false end "
            "elseif met then dbg.work_met = GetTime() if dbg.work_watch then dbg.work_watch:Cancel() dbg.work_watch = false end end end) "
            "return GetTime()"), timeout=10)[0])
        started = time.monotonic()
        idle = 0
        need_cancel = True
        try:
            while True:
                left = timeout - (time.monotonic() - started)
                met, _, payload = self.dbg.wait(
                    role,
                    "dbg.work_met and {true, dbg.work_met} or (dbg.work_err and {false, dbg.work_err} or nil)",
                    max(0.1, min(WORK_SLICE, left)),
                )
                if met:
                    need_cancel = False
                    if isinstance(payload, list) and len(payload) >= 2 and payload[0] is False:
                        raise DebuggerError(f"wait_work({role}) error: {payload[1]}")
                    at = payload[1] if isinstance(payload, list) and len(payload) >= 2 else payload
                    return max(0.0, float(at) - begun)
                elapsed = time.monotonic() - started
                if elapsed >= timeout:
                    raise Fail(f"timed out after {elapsed:.1f}s waiting for {what or expr}")
                if not self.hooks.get("busy"):
                    continue  # nothing says when the mod is done: only the timeout ends this
                idle = 0 if self.busy() else idle + 1
                if idle >= 2:  # ended a slice ago, and what it did has had that long to reach the server
                    raise Fail(f"the mod's work ended after {elapsed:.1f}s without {what or expr}")
        finally:
            if need_cancel:
                self.dbg.call(role, "if dbg.work_watch then dbg.work_watch:Cancel() dbg.work_watch = false end "
                                    "dbg.work_met = false dbg.work_err = false return true", timeout=10)

    def refusals(self, reset: bool = False) -> dict:
        """Actions of the character the server refused since the last reset, by action id ({} when none)."""
        return dict(self.server(f"return dbg.refusals({lua(reset)})") or {})


# ---- where a scenario's time goes --------------------------------------------------------------------
# Every helper of T notes when it ran (the outermost one: what it calls is its own time), every sleep of a
# scenario is noted too, and the clients say when the mod was busy (dbg.busy_watch). Put together at the end
# of a run: so much of it the mod worked, and the rest, helper by helper, was the rig setting up, waiting
# and checking. `--profile` prints it.
NOT_TIMED = {"check", "step", "player", "mark", "clean_link"}


def _timed(name: str, fn):
    @functools.wraps(fn)
    def helper(self, *args, **kwargs):
        if self.depth:
            return fn(self, *args, **kwargs)
        self.depth += 1
        began = time.monotonic()
        try:
            return fn(self, *args, **kwargs)
        finally:
            self.depth -= 1
            self.spans.append((name, began, time.monotonic()))
    helper.timed = True
    return helper


def time_helpers(cls) -> None:
    """Have every helper `cls` defines itself note when it ran (T here, and a mod's own T)."""
    for name, fn in list(vars(cls).items()):
        if callable(fn) and not isinstance(fn, type) and not name.startswith("_") and name not in NOT_TIMED \
                and not getattr(fn, "timed", False):
            setattr(cls, name, _timed(name, fn))


time_helpers(T)


def busy_watch(dbg, roles: list[str]) -> None:
    """Have these clients note when the mod is at work (`busy` of the mod's entry in debugger.toml: Lua in
    the mod's environment, true while it is)."""
    spec = config.mod_or_none() or {}
    code = spec.get("busy")
    if not code:
        return
    for role in roles:
        try:
            dbg.call(role, f"if dbg.busy_watch == nil or dbg.mod({lua(spec['modname'])}) == nil then return false end "
                           f"local fn = loadstring({lua(code)}, '=busy') setfenv(fn, dbg.mod({lua(spec['modname'])})) "
                           f"return dbg.busy_watch(fn)", timeout=5)
        except DebuggerError:
            pass


def busy_spans(dbg, roles: list[str]) -> list[tuple[float, float]]:
    """When the mod was at work in any of these clients, as merged (from, to) in time.monotonic()."""
    spans = []
    for role in roles:
        try:
            reported = dbg.call(role, "return dbg.busy_report ~= nil and dbg.busy_report() or {}", timeout=5)[0]
        except (DebuggerError, IndexError):
            continue
        now = time.monotonic()
        # (an empty Lua table arrives as a dict)
        for span in (reported.values() if isinstance(reported, dict) else reported or ()):
            spans.append((now - float(span[0]), now - float(span[1])))
    merged: list[tuple[float, float]] = []
    for began, ended in sorted(spans):
        if merged and began <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], ended))
        else:
            merged.append((began, ended))
    return merged


def overlap(began: float, ended: float, spans: list[tuple[float, float]]) -> float:
    return sum(max(0.0, min(ended, to) - max(began, since)) for since, to in spans)


def profile_of(t, began: float, ended: float, busy: list[tuple[float, float]]) -> dict:
    """A scenario's time from `began` to `ended`: the mod at work, and the rest by what the rig was doing."""
    idle: collections.Counter = collections.Counter()
    for name, since, to in t.spans:
        since, to = max(since, began), min(to, ended)
        if to > since:
            idle[name] += (to - since) - overlap(since, to, busy)
    work = overlap(began, ended, busy)
    idle["other"] = max(0.0, (ended - began) - work - sum(idle.values()))
    return {"run": ended - began, "work": work, "idle": dict(idle)}


def profile_line(profile: dict) -> str:
    parts = [f"work {profile['work']:.1f}"]
    parts += [f"{name} {seconds:.1f}" for name, seconds in sorted(profile["idle"].items(), key=lambda item: -item[1])
              if seconds >= 0.05]
    return (f"time: {profile['run']:.1f}s = " + " + ".join(parts)
            + f" | before {profile.get('before', 0):.1f} after {profile.get('after', 0):.1f}")


def profile_summary(results: list[dict], wall: float) -> list[str]:
    """All runs of a batch together: where the time went, largest first."""
    total: collections.Counter = collections.Counter()
    for result in results:
        profile = result.get("profile")
        if not profile:
            continue
        total["work (the mod at work)"] += profile["work"]
        total["before a scenario (link, lag compensation, clients)"] += profile.get("before", 0)
        total["after a scenario (pace, cleanup, report)"] += profile.get("after", 0)
        for name, seconds in profile["idle"].items():
            total[name] += seconds
    counted = sum(total.values())
    total["between scenarios"] = max(0.0, wall - counted)
    lines = [f"where {wall / 60:.1f} minutes went ({len(results)} runs):"]
    for name, seconds in sorted(total.items(), key=lambda item: -item[1]):
        if seconds >= 0.5:
            lines.append(f"  {seconds:7.1f}s {100 * seconds / max(wall, 0.001):5.1f}%  {name}")
    return lines


def say_progress(dbg, name: str, result: dict, done: int, plan: list, elapsed: float, left: float | None = None) -> None:
    """After every scenario of a run the character says how far the run is: which scenario just ended and
    how, how many of how many are done, about how long the rest will take (`left`, from what the slots to
    come took before, timings.py; without it by the pace so far), and which scenario comes next."""
    total = len(plan)
    if total <= 1:
        return
    outcome = "通过" if result.get("ok") else "失败"
    if done == total:
        rest = "全部完成"
    else:
        if left is None:
            left = (total - done) * elapsed / done
        eta = f"{left / 60:.0f} 分钟" if left >= 90 else f"{left:.0f} 秒"
        net, predict, following = plan[done]
        mode = "" if predict is None else (" 补偿开" if predict else " 补偿关")
        rest = f"全部跑完预计还要 {eta}\n下一个: {following}（{net or '当前链路'}{mode}）"
    text = f"{name} {outcome} · 完成 {done}/{total}\n{rest}"
    try:
        dbg.call("client", f"if ThePlayer ~= nil and ThePlayer.components.talker ~= nil then "
                           f"ThePlayer.components.talker:Say({lua(text)}, 8) end return true", timeout=5)
    except Exception:  # the progress line must never break a run
        pass


def discover() -> dict[str, Path]:
    """Every scenario by name: the rig's own, and those of the mod under test (its manifest's `scenarios`;
    one of the mod's that is named like one of the rig's takes its place)."""
    found = {}
    spec = config.mod_or_none()
    for folder in (SCENARIOS, spec and spec["scenarios"]):
        if folder:
            if not Path(folder).is_dir():
                raise SystemExit(f"the mod's scenarios folder is not there: {folder}")
            found.update({path.stem: path for path in sorted(Path(folder).glob("*.py"))
                          if not path.stem.startswith("_")})
    return dict(sorted(found.items()))


def load(path: Path):
    spec = importlib.util.spec_from_file_location(f"dst_debugger_scenario_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@functools.cache
def helpers():
    """The T a scenario gets: the mod's own (the class T of its manifest's `helpers` file, derived from the
    one here) or, without one, the rig's."""
    spec = config.mod_or_none()
    path = spec and spec["helpers"]
    if not path:
        return T
    if not Path(path).is_file():
        raise SystemExit(f"the mod's helpers file is not there: {path}")
    module = load(Path(path))
    own = getattr(module, "T", None)
    if not (isinstance(own, type) and issubclass(own, T)):
        raise SystemExit(f"{path}: it must define a class T derived from dbg.scenario.T")
    if not issubclass(own.Player, Player):
        raise SystemExit(f"{path}: T.Player must be derived from dbg.scenario.Player")
    for cls in own.__mro__:
        if cls is T:
            break
        time_helpers(cls)
    return own


def set_predict(dbg, enabled: bool) -> None:
    if dbg.call("client", f"return ThePlayer ~= nil and (ThePlayer.components.locomotor ~= nil) == {lua(enabled)}")[0]:
        return  # so already (and the server knows): every scenario of a run asked, and waited half a second
    dbg.call("client", f"return dbg.predict({lua(enabled)})")
    met, _, _ = dbg.wait("client", f"(ThePlayer.components.locomotor ~= nil) == {lua(enabled)}", 5)
    if not met:
        raise DebuggerError(f"lag compensation did not switch {'on' if enabled else 'off'}")
    time.sleep(0.5)  # the server learns about it through an RPC


def net_mix(name: str) -> dict[int, dict]:
    """`poor` is that profile for every client; `good:poor:awful` is one per
    client, in order (the last one also for any further client)."""
    names = name.split(":")
    for part in names:
        if part not in PROFILES:
            raise ValueError(f"unknown network profile '{part}' (profiles: {', '.join(PROFILES)}; "
                             f"one per client as a:b:c)")
    return {index: rig.profile(names[min(index, len(names)) - 1]) for index in range(1, rig.MAX_CLIENTS + 1)}


_last_net: str | None = None


def flush_logs(dbg) -> None:
    """Everything the instances have logged so far, in the daemon's timeline when this returns.
    First wait for any in-flight HTTP /g/push (started by the 1s housekeeping flush) to finish so
    fast-IPC replies can never overtake an earlier HTTP log batch; then the reply itself ships
    every log written since."""
    status = dbg.status()
    sessions = status.get("sessions") or {}
    roles = server_roles(dbg) + mods.client_roles(dbg)
    def _ping(role: str) -> None:
        try:
            dbg.call(
                role,
                "return dbg.wait_until(function() return dbg.inflight == nil or dbg.inflight() == 0 end, 5)",
                timeout=10,
            )
        except DebuggerError:
            pass
    _parallel([(lambda r=role: _ping(r)) for role in roles])
    all_ipc = all((sessions.get(r) or {}).get("ipc") for r in roles if r in sessions)
    if not all_ipc:
        time.sleep(0.05)  # a push that was already on its way when the command's own left


def set_net(dbg, name: str, settle: float = 3.0) -> None:
    global _last_net
    mix = net_mix(name)
    if (name == _last_net or _last_net is None and rig.netns_exists()) and rig.net_profiles() == mix:
        _last_net = name
        return  # the link is this already: nothing changes, nothing to wait for
    rig.net_apply(mix)
    dbg.note(f"net {name}")
    # The game's own ping figure follows a change of link after about 2.5 s (measured 2026-11-27). The mod goes by
    # that figure until it has measured the link itself, and so does a player's game: a scenario that clicks
    # sooner works with the link it has just left (a click was called "no effect" after 0.43 s on the poor link,
    # right after a far trip on the good one). A link does not change like that in a real game.
    time.sleep(settle)
    spec = config.mod_or_none() or {}
    hook = spec.get("net_changed")
    if hook and name != _last_net:
        modname = spec["modname"]
        for role in mods.client_roles(dbg):
            dbg.eval(role, f"return dbg.modeval({lua(modname)}, {lua(hook)})", timeout=10)
    _last_net = name


def crash_count(dbg) -> int:
    return sum((session or {}).get("state", {}).get("crashes", 0) for session in dbg.status()["sessions"].values())


SYMPTOM = re.compile(r"NO MATCH|DROPPED|-> FAIL\b|FAILED|CRASH|\berror\b", re.IGNORECASE)


def symptoms(lines: list, limit: int = 6) -> list[str]:
    """The lines that usually explain a failure, grouped: clicks the server
    discarded, dropped actions, failed performs, failed mod states, errors."""
    groups: dict[str, list] = {}
    for _, ms, tag, text in lines:
        if tag == "=" or not SYMPTOM.search(text):
            continue
        key = re.sub(r"#\d+|\bdepth: \d+|-?\d+\.\d+|\b\d{4,}\b", "", text)
        key = tag + " " + re.sub(r"\s+", " ", key).strip()
        groups.setdefault(key, []).append(ms)
    # what repeats is usually the cause; one-off failures are often normal fallbacks
    ranked = sorted(groups.items(), key=lambda item: (-len(item[1]), item[1][0]))[:limit]
    from .daemon import fmt_stamp
    return [f"{len(stamps):3}x  first {fmt_stamp(stamps[0])}  {key[:150]}" for key, stamps in ranked]


STALE_VIEW = 2000   # ms: a result this late is not the link's delay any more
NET_TICK = 70       # ms: what the server changes within one is sent as one


def view_age(lines: list) -> dict | None:
    """How old the client's picture of the world was: the delay between the
    server raising the result flag of an action (`S [t] flag`) and the client
    seeing it (`C [t] flag seen`), the n-th with the n-th. On a healthy link
    that is the one-way delay; when the server's stream to the client is
    backed up (seen on the poor link near the sea: 10 s) everything the client
    is shown is that old, and no client-side automation can be judged by it."""
    raised = []
    for _, ms, tag, text in lines:
        # (the server's trace names the client since the rig has several: "[t] <C> flag ok".)
        if tag == "S" and re.match(r"\[t\] (<C> )?flag ", text):
            # the flag is one variable: raised twice within a network tick (a
            # refused gift is "performed" and "failed" in one frame), the
            # client is shown it once
            if raised and ms - raised[-1] < NET_TICK:
                raised[-1] = ms
            else:
                raised.append(ms)
    seen = [ms for _, ms, tag, text in lines if tag == "C" and text.startswith("[t] flag seen ")]
    if not raised:
        return None
    # a flag raised before these lines begin: its sight has no partner here
    seen = [ms for ms in seen if ms >= raised[0]]
    ages, at = [], 0
    for idx, ms in enumerate(seen):
        if at >= len(raised) or ms < raised[at]:
            continue
        ages.append((ms - raised[at], raised[at]))
        at += 1
        rem_seen = len(seen) - 1 - idx
        # Absorb coalesced dirty netvar updates raised before this sight when there are more
        # raised flags left than sights left, so one coalesced update never shifts every
        # subsequent pairing off by one.
        while (len(raised) - at > rem_seen
               and raised[at] <= ms
               and (rem_seen == 0 or raised[at + 1] <= seen[idx + 1])):
            at += 1
    end = lines[-1][1]
    ages += [(end - ms, ms) for ms in raised[at:] if end - ms > STALE_VIEW]     # never seen
    if not ages:
        return None
    worst, when = max(ages)
    return {"flags": len(ages), "worst": worst, "when": when,
            "stale": sum(1 for age, _ in ages if age > STALE_VIEW),
            "median": sorted(age for age, _ in ages)[len(ages) // 2]}


def save_report(dbg, label: str, mark: str, failed: bool, result: dict | None = None) -> Path:
    folder = REPORTS / (time.strftime("%m%d-%H%M%S-") + label)
    folder.mkdir(parents=True, exist_ok=True)
    flush_logs(dbg)  # the last lines into the timeline
    from .daemon import fmt_stamp
    lines = dbg.logs(mark=mark)["lines"]
    (folder / "timeline.log").write_text(
        "".join(f"{fmt_stamp(ms)} {tag} {text}\n" for _, ms, tag, text in lines), encoding="utf-8")
    view = view_age(lines) if result is not None else None
    if view is not None:
        result.setdefault("pace", []).append(
            f"view client: results seen {view['median'] / 1000:.2f} s after the server (median of {view['flags']}), "
            f"worst {view['worst'] / 1000:.1f} s at {fmt_stamp(view['when'])}, {view['stale']} over "
            f"{STALE_VIEW / 1000:g} s")
        if view["stale"]:
            result["stale_view"] = (f"link: the client's picture of the world was up to {view['worst'] / 1000:.1f} s old "
                                    f"({view['stale']} of {view['flags']} results over {STALE_VIEW / 1000:g} s late)")
    if result is not None and lines:
        # The relay's own account of its pauses (dbg/udp_relay.py): one that fell into this run delayed
        # every packet of it by that much.
        first, last = lines[0][1] / 1000, lines[-1][1] / 1000
        pauses = []
        try:
            for text in (config.RUN / "relay.log").read_text(encoding="utf-8", errors="replace").splitlines():
                found = re.match(r"udp_relay: stood still for ([\d.]+) s until ([\d.]+)", text)
                if found and first <= float(found.group(2)) <= last + 1:
                    pauses.append(float(found.group(1)))
        except OSError:
            pass
        if pauses:
            result["relay"] = (f"rig: the relay stood still {len(pauses)} time(s) during this run, "
                               f"for up to {max(pauses):.1f} s (a loaded machine?)")
    if failed and result is not None:
        # What the rig's guard took out of the world during the run (a tree that turned into a treeguard, a
        # hound): the scenario then counts things that are no longer there. Said under the result line, so a
        # failure that is the world's is not read as the mod's.
        removed = sorted({found.group(1) for _, _, _, text in lines
                          for found in [re.search(r"guard: removed (\w+?)#", text)] if found})
        if removed:
            result["world"] = f"world: the guard removed {', '.join(removed)} during this run"
    if result is not None and result.get("pace"):
        (folder / "pace.txt").write_text("\n".join(result["pace"]) + "\n", encoding="utf-8")
    if failed and result is not None:
        result["symptoms"] = symptoms(lines)
        (folder / "symptoms.txt").write_text("\n".join(result["symptoms"]) + "\n", encoding="utf-8")
    try:
        rig.screenshot(folder / "screen.jpg")
    except SystemExit:
        pass
    if failed:
        try:
            ui = dbg.client("return dbg.ui()", timeout=3)
            (folder / "ui.json").write_text(json.dumps(ui, ensure_ascii=False, indent=1), encoding="utf-8")
        except DebuggerError:
            pass
    return folder


def ensure_clients(dbg, count: int, timeout: float = 240) -> None:
    """A scenario that declares CLIENTS = n gets that many clients in the world."""
    if count <= 1:
        return
    roles = [f"client{index}" for index in range(2, count + 1)]
    started = False
    for index in range(2, count + 1):
        if rig.extra_client_start(index):
            started = True
            time.sleep(2.0)
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = dbg.status()
        if all(status["joined_roles"].get(role) and status["sessions"][role]["ready"] for role in roles):
            if started:
                rig.layout()
            return
        time.sleep(0.5)
    raise DebuggerError(f"this scenario needs {count} clients in the world and they did not all get there "
                        f"(`dst-debugger clients {count}`)")


def park_spare_clients(dbg, used: int) -> None:
    """The characters of clients a scenario does not use stand well away from home. After a two-client
    scenario the second character stayed 11 units from home, and the crows `critters` puts on a farm tile
    there flew off at once (a bird leaves when a player is within 5): the scenario failed in its setup in
    every run that followed, with nothing in the timeline to say why."""
    for role in mods.client_roles(dbg):
        index = int(role[6:] or 1)
        if index <= used:
            continue
        userid = ((dbg.session(role) or {}).get("state") or {}).get("userid")
        if not userid:
            continue
        try:
            moved = dbg.call("server", f"""
                local player = dbg.player({lua(userid)})
                if player == nil then return false end
                local hx, hz = dbg.home()
                if player:GetDistanceSqToPoint(hx, 0, hz) >= 45 * 45 then return false end
                local map = TheWorld.Map
                for radius = 50, 90, 10 do
                    for step = 0, 15 do
                        local angle = step * math.pi / 8
                        local x, z = hx + math.cos(angle) * radius, hz + math.sin(angle) * radius
                        local land = true
                        for dx = -4, 4, 4 do
                            for dz = -4, 4, 4 do
                                if not map:IsAboveGroundAtPoint(x + dx, 0, z + dz, false) then land = false end
                            end
                        end
                        if land then
                            dbg.as_player({lua(userid)}, function() return dbg.teleport(x, z) end)
                            return true
                        end
                    end
                end
                return false""", timeout=10)[0]
        except (DebuggerError, IndexError):
            continue
        if moved:
            dbg.note(f"{role}: its character parked away from home")


SLOW_WAIT_MS = 0.5      # a wait expression that takes this per frame is reported
SLOW_SECONDS = 3        # this many slow seconds in a run make its timings worthless


def pace_reset(dbg) -> None:
    roles = server_roles(dbg) + mods.client_roles(dbg)
    def _reset(role: str) -> None:
        try:
            dbg.call(role, "return dbg.pace_reset()", timeout=5)
        except DebuggerError:
            pass
    _parallel([(lambda r=role: _reset(r)) for role in roles])


def pace_verdict(dbg, t, pre_fetched: dict | None = None) -> tuple[list[str], str | None]:
    """How fast the instances ran during the scenario: (lines for the result, reason the run is void or None).
    A server under 30 frames a second handles the clients' RPCs late (one client tick per frame); a client
    under 20 ticks a second is a throttled window. Either makes the run measure the rig."""
    lines, void = [], None
    roles = server_roles(dbg) + mods.client_roles(dbg)
    fetched = dict(pre_fetched or {})
    missing = [r for r in roles if r not in fetched]
    if missing:
        def _get(role: str):
            try:
                return role, dbg.call(role, "return dbg.pace_report()", timeout=5)[0]
            except (DebuggerError, IndexError):
                return role, None
        for role, pace in _parallel([(lambda r=r: _get(r)) for r in missing]):
            fetched[role] = pace
    for role in roles:
        pace = fetched.get(role)
        if not isinstance(pace, dict) or not pace.get("seconds"):
            continue
        lines.append(f"pace {role}: {pace['fps']:.0f} frames/s (lowest second {pace['low_fps']}), "
                     f"{pace['tps']:.0f} ticks/s (lowest {pace['low_tps']}), waits {pace['wait_ms']} ms/frame "
                     f"(worst {pace['wait_worst_ms']} ms) over {pace['seconds']}s")
        if role == "server" and pace["slow_fps"] >= SLOW_SECONDS:
            void = void or (f"rig: the server made under 30 frames/s in {pace['slow_fps']} of {pace['seconds']} "
                            f"seconds (lowest {pace['low_fps']}): it handles one client tick of RPCs per frame, "
                            f"so every click was late")
        if role != "server" and pace["slow_tps"] >= SLOW_SECONDS:
            void = void or (f"rig: {role} ran under 20 ticks/s in {pace['slow_tps']} of {pace['seconds']} seconds "
                            f"(lowest {pace['low_tps']}): its window is hidden or the machine is overloaded")
    for expr, ms in sorted(t.slow_waits.items(), key=lambda item: -item[1]):
        lines.append(f"SLOW WAIT {ms:.2f} ms/frame  {expr}")
    return lines, void


def run_one(dbg, name: str, module, predict: bool | None, net: str | None, args) -> dict:
    combo = "-".join(part for part in (
        None if predict is None else ("predict" if predict else "nopredict"), net) if part)
    label = f"{name}-{combo}" if combo else name
    mark = f"run:{label}:{int(time.time())}"
    result = {"scenario": name, "predict": predict, "net": net, "label": label}
    t = helpers()(dbg, label, predict, net, args.verbose)
    t0 = time.time()
    entered = began = ended = time.monotonic()
    busy: list[tuple[float, float]] = []
    real_sleep = time.sleep

    def sleeping(seconds: float) -> None:  # a scenario's own time.sleep, noted like a helper
        if t.depth:
            return real_sleep(seconds)
        since = time.monotonic()
        real_sleep(seconds)
        t.spans.append(("sleep", since, time.monotonic()))

    try:
        status = dbg.status()
        for role in ("client", "server"):
            state = (status["sessions"].get(role) or {}).get("state", {})
            if state.get("phase") == "error" or state.get("stuck_on_crash"):
                raise DebuggerError(f"the {role} is on the game's error screen (`dst-debugger {role} restart`)")
        if net == HOST_NET:
            if not status.get("hosting") or not status["joined"]:
                raise DebuggerError("the client does not host its world (run `dst-debugger up --host`)")
            if int(getattr(module, "CLIENTS", 1)) > 1:
                raise Skip("needs more than one client")
            if getattr(module, "SERVER_MODS", None):
                raise Skip("needs server mods")
            if getattr(module, "HOST", True) is False:
                raise Skip("not for a hosting client")       # `HOST = False` in a scenario: it is about the link
        if status.get("shard") == "caves" and getattr(module, "CAVES", True) is not True:
            # `CAVES = "<what it needs that is not there>"` in a scenario: the sea, birds, a hunt, the sky
            raise Skip("not underground: " + str(getattr(module, "CAVES") or "needs the surface"))
        if status.get("hosted") and not status.get("hosting"):
            # a hosted world with caves: the game's own two servers, reached directly
            if int(getattr(module, "CLIENTS", 1)) > 1:
                raise Skip("needs more than one client")
            if getattr(module, "SERVER_MODS", None):
                raise Skip("needs server mods")
            if getattr(module, "HOST", True) is False:
                raise Skip("not for a hosted world")
        if not status["joined"]:
            raise DebuggerError("the client is not in the rig world (run `dst-debugger up`)")
        # the keyboard must not decide what a click means: alt-tabbing away from
        # the game leaves Alt (force inspect) held as far as the game knows
        ensure_clients(dbg, int(getattr(module, "CLIENTS", 1)))
        park_spare_clients(dbg, int(getattr(module, "CLIENTS", 1)))
        # Combine first_player pin + standing + character prefab check into ONE server call, and
        # isolate_input + predict check + pace_reset + busy_watch into ONE parallel pass!
        pin_first = f"dbg.first_player = {lua(t._first_userid)} " if t._first_userid else ""
        srv_pre = (
            f"{pin_first}"
            "local p = dbg.player() "
            "local up = p ~= nil and not p:HasTag('playerghost') "
            "and (p.components.health == nil or not p.components.health:IsDead()) "
            "and (p.sg == nil or p.sg:HasStateTag('idle') or p.sg:HasStateTag('moving')) "
            "dbg.pace_reset() "
            "return { up = up, prefab = p ~= nil and p.prefab or nil }"
        )
        roles = mods.client_roles(dbg)
        spec_mod = config.mod_or_none() or {}
        busy_code = spec_mod.get("busy")
        busy_snippet = (
            f"if dbg.busy_watch ~= nil and dbg.mod({lua(spec_mod['modname'])}) ~= nil then "
            f"local fn = loadstring({lua(busy_code)}, '=busy') setfenv(fn, dbg.mod({lua(spec_mod['modname'])})) "
            f"dbg.busy_watch(fn) end "
            if busy_code else ""
        )
        predict_check = (
            f"local pred_ok = ThePlayer ~= nil and (ThePlayer.components.locomotor ~= nil) == {lua(predict)} "
            if predict is not None else "local pred_ok = true "
        )
        cli_pre = f"dbg.isolate_input(900) dbg.pace_reset() {busy_snippet}{predict_check}return pred_ok"

        pre_tasks = [("server", lambda: dbg.call("server", srv_pre, timeout=5)[0])]
        for r in roles:
            pre_tasks.append((r, lambda role=r: dbg.call(
                role,
                cli_pre if role == "client" else f"dbg.isolate_input(900) dbg.pace_reset() {busy_snippet}return true",
                timeout=5,
            )[0]))
        if status.get("hosting"):
            pre_map = {key: fn() for key, fn in pre_tasks}
        else:
            pre_vals = _parallel([fn for _, fn in pre_tasks])
            pre_map = {key: val for (key, _), val in zip(pre_tasks, pre_vals)}
        srv_info = pre_map.get("server") if isinstance(pre_map.get("server"), dict) else {"up": True, "prefab": None}
        pred_ok = bool(pre_map.get("client", True))

        if srv_info.get("up") is False:
            standing = ("local p = dbg.player() return p ~= nil and not p:HasTag('playerghost') "
                        "and (p.components.health == nil or not p.components.health:IsDead()) "
                        "and (p.sg == nil or p.sg:HasStateTag('idle') or p.sg:HasStateTag('moving'))")
            deadline = time.time() + 40
            while time.time() < deadline:
                up = dbg.call("server", standing, timeout=5)
                if not up or up[0] is not False:
                    break
                time.sleep(0.5)
            pace_reset(dbg)

        left = srv_info.get("prefab")
        if left not in (None, config.CFG["character"]):
            t.become(config.CFG["character"])
            t.character = None
            pace_reset(dbg)
            busy_watch(dbg, roles)
        if os.environ.get("DSTD_TRACE_PLACE"):
            t.trace_place(True)
        if net is not None and net != HOST_NET:
            set_net(dbg, net)
        if predict is not None and not pred_ok:
            set_predict(dbg, predict)
            pace_reset(dbg)
        dbg.mark(mark)
        crashes = crash_count(dbg)
        t0 = time.time()
        began = ended = time.monotonic()
        time.sleep = sleeping
        pace_snapshot: dict = {}
        try:
            module.run(t)
        finally:
            time.sleep = real_sleep
            ended = time.monotonic()
            # Collect busy_report + pace_report AND stop busy_watch in ONE parallel round trip!
            def _srv_post(r: str):
                try:
                    return r, dbg.call(r, "return dbg.pace_report()", timeout=5)[0]
                except Exception:
                    return r, None
            def _cli_post(r: str):
                try:
                    val = dbg.call(
                        r,
                        "local b = dbg.busy_report ~= nil and dbg.busy_report() or {} "
                        "if dbg.busy_watch ~= nil then dbg.busy_watch(nil) end "
                        "local p = dbg.pace_report ~= nil and dbg.pace_report() or nil "
                        "return { busy = b, pace = p }",
                        timeout=5,
                    )[0]
                    return r, val
                except Exception:
                    return r, None
            post_tasks = [(lambda r=r: _srv_post(r)) for r in server_roles(dbg)]
            post_tasks += [(lambda r=r: _cli_post(r)) for r in roles]
            post_out = _parallel(post_tasks)
            raw_spans = []
            now_mono = time.monotonic()
            for r, val in post_out:
                if r in roles:
                    if isinstance(val, dict):
                        pace_snapshot[r] = val.get("pace")
                        reported = val.get("busy")
                        for span in (reported.values() if isinstance(reported, dict) else reported or ()):
                            raw_spans.append((now_mono - float(span[0]), now_mono - float(span[1])))
                else:
                    pace_snapshot[r] = val
            merged: list[tuple[float, float]] = []
            for sb, se in sorted(raw_spans):
                if merged and sb <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], se))
                else:
                    merged.append((sb, se))
            busy = merged
        result["ok"] = True
        result["note"] = ""
        crashed = crash_count(dbg) - crashes
        if crashed > 0 and not getattr(module, "EXPECT_CRASHES", False):
            state = dbg.session("client")["state"]
            raise Fail(f"the game raised its error screen {crashed}x during the run: {state.get('crash')}")
    except Skip as exc:
        result["ok"] = True
        result["skipped"] = True
        result["note"] = f"skipped: {exc}"
    except Fail as exc:
        result["ok"] = False
        result["note"] = str(exc)
        # a window that got covered during the run makes everything look like
        # a network delay of many seconds: say so instead of blaming the mod
        if not str(exc).startswith("rig:"):
            try:
                t.player(1).check_pace()
            except Fail as pace:
                result["note"] = f"{pace} (during the run; the scenario then failed with: {exc})"
            except Exception:
                pass
    except DebuggerError as exc:
        result["ok"] = False
        result["note"] = "rig: " + str(exc).splitlines()[0]
    except Exception as exc:  # a bug in the scenario itself
        result["ok"] = False
        result["note"] = f"scenario error: {exc!r}"
        if args.verbose:
            traceback.print_exc()
    result["seconds"] = time.time() - t0
    result["metrics"] = t.metrics
    if result.get("skipped"):           # nothing ran: nothing to measure, end or report
        result["seconds"] = 0.0
        result["profile"] = profile_of(t, began, ended, busy)
        result["profile"]["before"], result["profile"]["after"] = began - entered, 0.0
        return result
    try:
        result["pace"], void = pace_verdict(dbg, t, pre_fetched=locals().get("pace_snapshot"))
        if void and not result["note"].startswith("rig:"):
            result["note"] = void if result["ok"] else f"{void} (the scenario then failed with: {result['note']})"
            result["ok"] = False
    except Exception as exc:  # never let the meter break a run
        result["pace"] = [f"pace: not measured ({exc!r})"]
    # Teardown: isolate_input(nil), watches, busy_watch(nil), and the mod's stop hook MUST still
    # run even if t.cleanup() raises any error — batched in ONE pcall-guarded Lua chunk per client!
    stop_lua = (
        f"pcall(function() if dbg.mod({lua(t.mod_name)}) ~= nil then "
        f"dbg.modeval({lua(t.mod_name)}, {lua('local reason = \"TEST_END\" ' + t.hooks['stop'])}) end end) "
        if t.hooks.get("stop") else ""
    )
    try:
        try:
            t.cleanup()
        except DebuggerError:
            pass
    finally:
        try:
            active_clients = mods.client_roles(dbg) or ["client"]
        except DebuggerError:
            active_clients = ["client"]
        teardown_chunk = (
            "pcall(dbg.isolate_input, nil) "
            "if dbg.stop_watches ~= nil then pcall(dbg.stop_watches) end "
            "if dbg.busy_watch ~= nil then pcall(dbg.busy_watch, nil) end "
            + stop_lua + "return true"
        )
        def _teardown(r: str) -> None:
            try:
                dbg.eval(r, teardown_chunk, timeout=5)
            except DebuggerError:
                pass
        _parallel([(lambda r=role: _teardown(r)) for role in active_clients])
    if not result["ok"] or args.keep:
        result["report"] = save_report(dbg, label, mark, failed=not result["ok"], result=result)
    if t.character is not None and t.character != config.CFG["character"]:
        try:  # after the report (its screenshot shows the scenario's end): the next scenario expects the configured character
            t.become(config.CFG["character"])
        except (Fail, DebuggerError) as exc:
            if result["ok"]:
                result["ok"] = False
                result["note"] = f"rig: the configured character did not come back: {exc}"
    result["profile"] = profile_of(t, began, ended, busy)
    result["profile"]["before"] = began - entered
    result["profile"]["after"] = time.monotonic() - ended
    return result


def print_table(results: list[dict]) -> None:
    for r in results:
        predict = "-" if r["predict"] is None else ("on" if r["predict"] else "off")
        metrics = " ".join(f"{k}={v}" for k, v in r["metrics"].items())
        line = (f"{'SKIP' if r.get('skipped') else 'PASS' if r['ok'] else 'FAIL'}  {r['scenario']:<14} predict={predict:<3} "
                f"net={r['net'] or '-':<6} {r['seconds']:6.1f}s  {metrics}")
        if r["note"]:
            line += f"  {r['note']}"
        print(line, flush=True)
        if r.get("stale_view"):
            print(f"      {r['stale_view']}", flush=True)
        if r.get("world"):
            print(f"      {r['world']}", flush=True)
        if r.get("relay"):
            print(f"      {r['relay']}", flush=True)
        for symptom in r.get("symptoms") or ():
            print(f"      {symptom}", flush=True)
        for line in r.get("pace") or ():
            if not r["ok"] or line.startswith("SLOW WAIT"):
                print(f"      {line}", flush=True)
        if r.get("show_profile") and r.get("profile"):
            print(f"      {profile_line(r['profile'])}", flush=True)
        if r.get("report"):
            print(f"      report: {r['report']}", flush=True)


def restart_server(dbg, why: str) -> None:
    """The server anew (another set of server mods), every client back in the world."""
    print(f"      server restart: {why}", flush=True)
    done = subprocess.run([sys.executable, str(config.ROOT / "dstd"), "server", "restart"],
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        raise SystemExit(f"server restart failed: {done.stdout[-400:]} {done.stderr[-400:]}")
    for index in range(2, 9):
        role = f"client{index}"
        if not rig.client_running(index) or dbg.wait_phase(role, "world", 90):
            continue
        # A mod every client must have, switched on while this client ran: the rig has put it where the
        # client loads its mods, and the client takes it at its next start (it sits in the front end with
        # "Failed to find mod" until then; the first run with More Items Stack ended here, 2026-11-28).
        print(f"      {role} restart: it does not have the server's mods", flush=True)
        rig.client_stop(index)
        dbg.forget(role)
        time.sleep(2.0)
        rig.extra_client_start(index, mods=True)
        if not dbg.wait_phase(role, "world", 300):
            raise SystemExit(f"{role} did not come back after the server restart")
    time.sleep(5)  # spawn animations, the mods' own start-up


def register(sub, dbg) -> None:
    def cmd_run(args) -> int:
        available = discover()
        if args.list or not args.scenarios:
            for name, path in available.items():
                doc = (load(path).__doc__ or "").strip().splitlines()
                print(f"{name:<16} {doc[0] if doc else ''}")
            return 0
        names = list(available) if args.scenarios == ["all"] else args.scenarios
        for name in names:
            if name not in available:
                print(f"unknown scenario '{name}' (see `dst-debugger run --list`)", file=sys.stderr)
                return 2
        # Catch Steam silently overwriting part of a Workshop deploy folder before running mod scenarios
        builtin_dir = (config.ROOT / "scenarios").resolve()
        has_mod_scenarios = any(not available[n].resolve().is_relative_to(builtin_dir) for n in names)
        if not args.dry and has_mod_scenarios:
            mod_key = getattr(args, "mod", None) or config.default_mod()
            if mod_key:
                drifted = mods.deploy_drift(config.mod(mod_key))
                if drifted:
                    print(f"error: deploy folder of '{mod_key}' differs from dist/ ({len(drifted)} file(s): "
                          f"{', '.join(drifted[:5])}{'...' if len(drifted) > 5 else ''}); "
                          f"Steam may have overwritten the Workshop cache — run `dst-debugger hot` or `reload` first",
                          file=sys.stderr)
                    return 2
        predicts = [None] if not args.predict else [value == "on" for value in args.predict.split(",")]
        nets = [None] if not args.net else args.net.split(",")
        status_now = {} if args.dry else dbg.status()
        host = bool(status_now.get("hosting"))
        hosted = bool(status_now.get("hosted"))
        if host:
            if args.predict or args.net or args.mods:
                print("host mode: the client is the server, so --predict, --net and --mods do not apply; "
                      "every scenario runs once", flush=True)
            predicts, nets, args.mods = [None], [HOST_NET], None
        elif hosted:
            # a hosted world with caves: the client is a client (Lag Compensation applies), of servers on
            # this machine that it reaches directly
            if args.net or args.mods:
                print("hosted world with caves: there is no link to shape and no server mods; --net and --mods "
                      "do not apply", flush=True)
            nets, args.mods = [None], None
        for net in nets:
            try:
                net_mix("off" if net in (None, HOST_NET) else net)
            except ValueError as error:
                print(error, file=sys.stderr)
                return 2
        before = rig.net_profiles()
        results = []
        log = None
        if args.log and not args.dry:
            # everything into the file, the result lines to the terminal as well
            log = open(args.log, "w", encoding="utf-8", buffering=1)
            terminal, sys.stdout = sys.stdout, log
        # Which server mods a scenario runs with: its own `SERVER_MODS`, a table as in the server's
        # modoverrides.lua ({"workshop-<id>": {option: value}}; {} is "none"), else what `--mods` names
        # (workshop-<id>, comma separated, default options; `none`), else whatever the server runs now.
        # The server is restarted when a scenario's turn comes and it runs something else; scenarios that ask
        # for the same are run together, so that this happens once per set of mods and link.
        default_mods = None if args.mods is None else {
            name: {} for name in args.mods.split(",") if name and name != "none"}
        wants = {}
        for name in names:
            own = getattr(load(available[name]), "SERVER_MODS", None)
            wants[name] = default_mods if own is None else dict(own)
            if hosted:
                wants[name] = None      # a hosted world runs what it runs (run_one skips what needs server mods)
                continue
            # `SERVER_MODS_NOT = ("workshop-<id>",)`: runs with what the others run with, less these (a
            # scenario whose set-up one mod undoes)
            barred = getattr(load(available[name]), "SERVER_MODS_NOT", ())
            if barred and own is None:
                current = wants[name] if wants[name] is not None else {
                    mod: dict(spec["options"]) for mod, spec in rig.server_mods().items()}
                if any(mod in current for mod in barred):
                    wants[name] = {mod: options for mod, options in current.items() if mod not in barred}
        groups = {}
        for name in names:
            groups.setdefault((wants[name] is not None, json.dumps(wants[name], sort_keys=True)), []).append(name)
        plan = [(net, predict, name) for net in nets for _, group in sorted(groups.items())
                for predict in predicts for name in group for _ in range(args.repeat)]
        # `--skip-passed log[,log]`: a matrix that was stopped is taken up again where it was, with the same
        # arguments: what passed in those logs (same scenario, link and Lag Compensation) is not run again
        if args.skip_passed:
            passed = set()
            for path in args.skip_passed.split(","):
                with open(path, encoding="utf-8") as earlier:
                    for line in earlier:
                        match = re.match(r"PASS\s+(\S+)\s+predict=(\S+)\s+net=(\S+)", line)
                        if match:
                            passed.add(match.groups())
            def key(net, predict, name):
                return (name, "-" if predict is None else ("on" if predict else "off"), net or "-")
            before_count = len(plan)
            plan = [entry for entry in plan if key(*entry) not in passed]
            print(f"{before_count - len(plan)} of {before_count} runs passed before and are skipped", flush=True)
        # How long the rest will take: every slot of the plan by what it took before (timings.py), and each
        # slot of this run is added to that record when it is over.
        running = (None if hosted else
                   timings.mods_key(rig.server_mods()) if any(wants[name] is None for name in names) else None)
        forecast = timings.Plan(timings.Timings(), [
            timings.slot_key(name, net, predict, running if wants[name] is None else timings.mods_key(wants[name]))
            for net, predict, name in plan])
        left = forecast.remaining(0, running=False)
        if left is not None and len(plan) > 1:
            print(f"{len(plan)} runs, about {live_status.clock(left)}"
                  + (f" ({forecast.unknown()} of them never timed before)" if forecast.unknown() else ""), flush=True)
        if args.dry:
            # `--dry`: the plan and what it is expected to take, link by link; nothing is run
            for net in nets:
                slots = [index for index, entry in enumerate(plan) if entry[0] == net]
                seconds = [forecast._slot(index) for index in slots]
                restarts = sum(1 for index in slots if forecast.restart_before(index))
                known = [value for value in seconds if value is not None]
                print(f"  {net or 'current link':<8} {len(slots):4} runs  "
                      + (f"{live_status.clock(sum(known) + restarts * forecast._restart)}" if known else "?")
                      + (f"  ({len(seconds) - len(known)} without any record)" if len(known) < len(seconds) else "")
                      + (f"  {restarts} server restarts" if restarts else ""), flush=True)
            return 0
        status = live_status.LiveStatus(len(plan), forecast)
        started = time.monotonic()
        slot_began = None
        try:
            for index, (net, predict, name) in enumerate(plan):
                # (a slot ends when the next one begins: the pause between two scenarios is the first one's)
                if slot_began is not None:
                    forecast.done(index - 1, time.monotonic() - slot_began, *slot_result)
                status.begin(index, name, net, predict)
                if wants[name] is not None and rig.server_mods_set(rig.server_mods_named(wants[name])):
                    restart_began = time.monotonic()
                    restart_server(dbg, ", ".join(sorted(wants[name])) or "no server mods")
                    forecast.restarted(time.monotonic() - restart_began)
                slot_began, slot_result = time.monotonic(), (None, False)
                result = run_one(dbg, name, load(available[name]), predict, net, args)
                slot_result = (result.get("seconds"), bool(result.get("ok")))
                status.end(result)
                result["show_profile"] = args.profile
                results.append(result)
                print_table([result])
                if log is not None:
                    sys.stdout = terminal
                    print_table([result])
                    sys.stdout = log
                say_progress(dbg, name, result, index + 1, plan, time.monotonic() - started,
                             forecast.remaining(index + 1, running=False) if index + 1 < len(plan) else None)
            if slot_began is not None:
                forecast.done(len(plan) - 1, time.monotonic() - slot_began, *slot_result)
        finally:
            status.finish()
            summary = profile_summary(results, time.monotonic() - started) if args.profile and results else []
            if log is not None:
                failed = [r for r in results if not r["ok"]]
                print(f"\n{len(results) - len(failed)}/{len(results)} passed", flush=True)
                for line in summary:
                    print(line, flush=True)
                sys.stdout = terminal
                log.close()
            for line in summary:
                print(line, flush=True)
            if args.net and not hosted:
                rig.net_apply(before)
            if args.predict and not host:
                try:
                    set_predict(dbg, True)
                except DebuggerError:
                    pass
        failed = [r for r in results if not r["ok"]]
        if len(results) > 1:
            print(f"\n{len(results) - len(failed)}/{len(results)} passed", flush=True)
        return 1 if failed else 0

    def cmd_timings(args) -> int:
        """`timings`: what is known about how long runs take; `timings seed <log> ..`: the result lines of
        `--log` files as records for the slots that have none."""
        book = timings.Timings()
        if args.what == "seed":
            if not args.logs:
                print("timings seed <log> [<log> ..] [--mods workshop-<id>,..]", file=sys.stderr)
                return 2
            mods_named = timings.mods_key({name: {} for name in (args.mods or "").split(",")
                                           if name and name != "none"})
            for path in args.logs:
                print(f"{path}: {book.seed(Path(path), mods_named)} result lines taken")
            book.save()
            return 0
        words = ([] if args.what == "show" else [args.what]) + args.logs   # words to look for
        slots = [key for key in sorted(book.slots) if all(word in key for word in words)]
        for key in slots:
            value = book.known(key)
            record = book.slots[key]
            print(f"{'-' if value is None else format(value, '7.1f')}s  {key}  "
                  f"(passed {len(record['pass'])}, failed {len(record['fail'])})")
        print(f"{len(book.slots)} slots known; a slot is its scenario and {book.overhead():.1f}s more; "
              f"a server restart takes {book.restart():.0f}s"
              + ("" if book.restarts else " (none recorded yet)") + f"   [{book.path}]")
        return 0

    p = sub.add_parser("timings", help="how long each scenario's run takes (what the time left is reckoned from)")
    p.set_defaults(fn=cmd_timings)
    p.add_argument("what", nargs="?", default="show", help="`seed`, or a word the slots shown must contain")
    p.add_argument("logs", nargs="*", help="seed: --log files of earlier runs; else: more such words")
    p.add_argument("--mods", help="seed: the server mods those logs were run with (workshop-<id>,..; default none)")

    p = sub.add_parser("run", help="run scenarios against the live rig")
    p.set_defaults(fn=cmd_run)
    p.add_argument("scenarios", nargs="*", help="scenario names, or `all`")
    p.add_argument("--list", action="store_true")
    p.add_argument("--predict", help="lag compensation: on, off, or on,off")
    p.add_argument("--net", help="network profiles, comma separated (" + ", ".join(PROFILES) + "); "
                                 "one per client as good:poor:awful")
    p.add_argument("--mods", help="server mods for the scenarios that name none themselves: workshop-<id>, comma "
                                  "separated, or `none`")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--dry", action="store_true", help="say what would be run and how long it is expected to "
                   "take (timings), and run nothing")
    p.add_argument("--skip-passed", help="logs of earlier runs (--log), comma separated: what passed there is not "
                   "run again (to take up a matrix that was stopped)")
    p.add_argument("--keep", action="store_true", help="keep the report of passing runs too")
    p.add_argument("--profile", action="store_true",
                   help="say where each scenario's time went: the mod at work, and the rig's setup, waits and checks")
    p.add_argument("--log", help="write the whole output to this file (the result lines also go to the terminal)")
    p.add_argument("-v", "--verbose", action="store_true", help="print each step as it happens")
