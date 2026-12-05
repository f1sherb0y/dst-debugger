-- Pushed by the daemon to every instance when it says hello, and again by
-- `dst-debugger prelude`. Must be idempotent: it only (re)defines helpers on `dbg`.
local dbg = dbg

-- The player. On a client that is ThePlayer. On the server `who` picks one:
-- nothing = the first client's character (dbg.first_player, a user id the
-- rig sets when a scenario starts; the order of AllPlayers is the order of
-- joining, which a reconnect changes), else the first player; a number =
-- AllPlayers[n], a string = a user id (OU_.. / KU_..), a player name
-- ("client2") or a character prefab ("willow").
local acting_as = nil
function dbg.player(who)
    local mine = rawget(_G, "ThePlayer")
    if mine ~= nil then return mine end
    if AllPlayers == nil then return nil end
    if who == nil then who = acting_as end
    if who == nil and dbg.first_player ~= nil then
        for _, player in ipairs(AllPlayers) do
            if player.userid == dbg.first_player then return player end
        end
        return nil
    end
    if who == nil then return AllPlayers[1] end
    if type(who) == "number" then return AllPlayers[who] end
    for _, key in ipairs({ "userid", "name", "prefab" }) do
        for _, player in ipairs(AllPlayers) do
            if player[key] == who then return player end
        end
    end
    return nil
end

-- Server: run fn with `who` as "the player" of every helper that works
-- relative to one (dbg.spawn, dbg.give, dbg.clear, dbg.reset_player, ..).
function dbg.as_player(who, fn)
    if dbg.player(who) == nil then error("no such player on the server: " .. tostring(who), 0) end
    local before = acting_as
    acting_as = who
    local results = { pcall(fn) }
    acting_as = before
    if not results[1] then error(results[2], 0) end
    return unpack(results, 2, table.maxn(results))
end

function dbg.desc(ent)
    if ent == nil then return "nil" end
    if type(ent) ~= "table" then return tostring(ent) end
    if ent.GUID == nil then return tostring(ent) end
    return string.format("%s#%d", tostring(ent.prefab), ent.GUID)
end

function dbg.pos(ent)
    ent = ent or dbg.player()
    if ent == nil or ent.Transform == nil then return nil end
    local x, _, z = ent.Transform:GetWorldPosition()
    return { x = math.floor(x * 100 + 0.5) / 100, z = math.floor(z * 100 + 0.5) / 100 }
end

local function round2(v) return math.floor(v * 100 + 0.5) / 100 end
function dbg.fmtpos(x, z)
    if x == nil then return "-" end
    return string.format("(%.2f,%.2f)", x, z or 0)
end
dbg.round2 = round2

-- Re-installable wrappers: each id installs one permanent forwarding stub on
-- owner[key] and swaps only slot.fn on re-hook or unhook, so pushing the
-- prelude twice never stacks hooks and never clobbers wrappers installed
-- later by mods or hot-reloads.
function dbg.hook(owner, key, id, make)
    local slot = dbg.hooks[id]
    if slot ~= nil and (slot.stub == nil or slot.owner ~= owner or slot.key ~= key) then
        if slot.stub ~= nil then
            slot.fn = nil
        elseif slot.owner[slot.key] ~= nil then
            slot.owner[slot.key] = slot.orig
        end
        slot = nil
    end
    if slot == nil then
        local orig = owner[key]
        slot = { owner = owner, key = key, orig = orig, fn = nil }
        slot.stub = function(...)
            local fn = slot.fn
            if fn ~= nil then return fn(...) end
            if orig ~= nil then return orig(...) end
        end
        dbg.hooks[id] = slot
        owner[key] = slot.stub
    end
    slot.fn = make(slot.orig)
end

function dbg.unhook(id)
    local slot = dbg.hooks[id]
    if slot ~= nil then
        slot.fn = nil
        if slot.stub == nil or slot.owner[slot.key] == slot.stub then
            slot.owner[slot.key] = slot.orig
            dbg.hooks[id] = nil
        end
    end
end

function dbg.upvalue(fn, name)
    local i = 1
    while true do
        local n, v = debug.getupvalue(fn, i)
        if n == nil then return nil end
        if n == name then return v, i end
        i = i + 1
    end
end

-- Seconds since the stopwatch was made. dbg.clock() has millisecond (Windows)
-- or tick (Linux) resolution but stands still on an idle Linux server, where
-- whole seconds from os.time() take over.
function dbg.stopwatch()
    local c0, s0 = dbg.clock() / 1000, os.time()
    return function()
        return math.max(dbg.clock() / 1000 - c0, os.time() - s0 - 1)
    end
end

--------------------------------------------------------------------------
-- Pace: is this instance running at full speed, and what does the rig cost it?
--
-- A server handles one client tick's worth of RPCs per frame (WallUpdate), so
-- a server that makes fewer than 30 frames a second delays every click and
-- starves a predicted walk (30 reports a second) altogether; a client whose
-- window is hidden makes one frame a second. Both make every timing of a run
-- a measurement of the rig. Whole seconds are counted from dbg.pace_reset()
-- on; a scenario run reads dbg.pace_report() at its end and fails on a slow one.
local pace
local function tick_now()
    local get = rawget(_G, "GetTick")
    return get ~= nil and get() or 0
end
function dbg.pace_reset()
    pace = { seconds = 0, frames = 0, ticks = 0, slow_frames = 0, slow_ticks = 0,
             wait_cost = 0, wait_evals = 0, wait_worst = 0 }
    return true
end
if pace == nil then dbg.pace_reset() end
local function pace_second(frames, ticks)
    pace.seconds = pace.seconds + 1
    pace.frames, pace.ticks = pace.frames + frames, pace.ticks + ticks
    if pace.low_frames == nil or frames < pace.low_frames then pace.low_frames = frames end
    if pace.low_ticks == nil or ticks < pace.low_ticks then pace.low_ticks = ticks end
    if frames < 30 then pace.slow_frames = pace.slow_frames + 1 end
    if ticks < 20 then pace.slow_ticks = pace.slow_ticks + 1 end
end
dbg.tickers["pace"] = function()
    local second = os.time()
    if second ~= pace.second then
        local tick = tick_now()
        if pace.whole then
            pace_second(pace.second_frames, tick - pace.second_tick)
            --seconds in which there was no frame at all
            for _ = 2, math.min(second - pace.second, 30) do pace_second(0, 0) end
        end
        pace.whole = pace.second ~= nil  --the first second after a reset is not a whole one
        pace.second, pace.second_frames, pace.second_tick = second, 0, tick
    end
    pace.second_frames = pace.second_frames + 1
end
-- The last whole second, whatever was reset since: frames, ticks, and how many seconds ago it ended (nil
-- before the first one). A scenario's setup reads this instead of standing still to count ticks itself.
local last_second, last_second_tick, last_second_frames, last_whole = nil, nil, 0, nil
dbg.tickers["pace.last"] = function()
    local second = os.time()
    if second ~= last_second then
        local tick = tick_now()
        if last_second ~= nil and second - last_second == 1 then
            last_whole = { frames = last_second_frames, ticks = tick - last_second_tick, ended = second }
        elseif last_second ~= nil then
            last_whole = { frames = 0, ticks = 0, ended = second }  --a second without a frame
        end
        last_second, last_second_tick, last_second_frames = second, tick, 0
    end
    last_second_frames = last_second_frames + 1
end
function dbg.pace_last()
    if last_whole == nil then return nil end
    return { frames = last_whole.frames, ticks = last_whole.ticks, age = os.time() - last_whole.ended }
end

--------------------------------------------------------------------------
-- Busy: when was this instance doing what a scenario is about?
--
-- dbg.busy_watch(fn) has `fn` asked every frame (guarded); the spans in which it held are kept, and
-- dbg.busy_report() gives them as seconds before now: {{from, to}, ...}. A run sets it to the mod's
-- `busy` predicate and so learns how much of a scenario's time the mod was working and how much was the rig
-- setting up, waiting and checking.
local busy = { spans = {} }
function dbg.busy_watch(fn)
    busy = { fn = fn, spans = {} }
    return true
end
dbg.tickers["busy"] = function()
    if busy.fn == nil then return end
    local ok, on = pcall(busy.fn)
    local now = dbg.clock()
    if ok and on then
        if busy.since == nil then busy.since = now end
    elseif busy.since ~= nil then
        if #busy.spans < 500 then busy.spans[#busy.spans + 1] = { busy.since, now } end
        busy.since = nil
    end
end
function dbg.busy_report()
    local now, out = dbg.clock(), {}
    for index, span in ipairs(busy.spans) do
        out[index] = { dbg.round2((now - span[1]) / 1000), dbg.round2((now - span[2]) / 1000) }
    end
    if busy.since ~= nil then out[#out + 1] = { dbg.round2((now - busy.since) / 1000), 0 } end
    return out
end
function dbg.pace_report()
    local n = math.max(pace.seconds, 1)
    return {
        seconds = pace.seconds,
        fps = dbg.round2(pace.frames / n), low_fps = pace.low_frames, slow_fps = pace.slow_frames,
        tps = dbg.round2(pace.ticks / n), low_tps = pace.low_ticks, slow_tps = pace.slow_ticks,
        wait_ms = dbg.round2(pace.wait_cost * 1000 / math.max(pace.wait_evals, 1)),
        wait_worst_ms = dbg.round2(pace.wait_worst * 1000), wait_evals = pace.wait_evals,
    }
end

local wait_serial = 0
-- dbg.tickers (owned by the kernel) run every frame, also while the server is
-- paused or empty and in the front end.
--
-- Resolves on the frame `pred` first returns a truthy value:
--   true, elapsed_seconds, value, cost      or      false, elapsed_seconds, nil, cost  (timeout)
-- `pred` runs once a frame, inside the game loop: what it costs, the game
-- pays every frame (a search of all entities for each of twelve ids took the
-- server from 60 frames a second to 8). So it is timed, `cost` says what it
-- took ({ms = average, worst_ms, evals}), and one that takes more than
-- WAIT_BUDGET is not run again until the frames in between have paid for it.
local WAIT_BUDGET = 0.001
function dbg.wait_until(pred, timeout)
    timeout = timeout or 10
    return dbg.defer(function(resolve)
        local elapsed = dbg.stopwatch()
        wait_serial = wait_serial + 1
        local id = "wait" .. wait_serial
        local skip, cost, evals, worst = 0, 0, 0, 0
        local function stats()
            return { ms = dbg.round2(cost * 1000 / math.max(evals, 1)), worst_ms = dbg.round2(worst * 1000), evals = evals }
        end
        local function check()
            if skip > 0 and elapsed() < timeout then
                skip = skip - 1
                return
            end
            local began = os.clock()
            local ok, value = pcall(pred)
            local took = math.max(os.clock() - began, 0)
            cost, evals, worst = cost + took, evals + 1, math.max(worst, took)
            pace.wait_cost, pace.wait_evals = pace.wait_cost + took, pace.wait_evals + 1
            pace.wait_worst = math.max(pace.wait_worst, took)
            skip = took > WAIT_BUDGET and math.min(math.ceil(took / WAIT_BUDGET), 300) or 0
            if not ok then
                dbg.tickers[id] = nil
                resolve(false, value)
            elseif value then
                dbg.tickers[id] = nil
                resolve(true, true, elapsed(), value, stats())
            elseif elapsed() >= timeout then
                dbg.tickers[id] = nil
                resolve(true, false, elapsed(), nil, stats())
            end
        end
        dbg.tickers[id] = check
        check()
    end)
end

function dbg.after(seconds, fn)
    local elapsed = dbg.stopwatch()
    wait_serial = wait_serial + 1
    local id = "after" .. wait_serial
    dbg.tickers[id] = function()
        if elapsed() >= seconds then
            dbg.tickers[id] = nil
            fn()
        end
    end
end

dbg.PROBE_MARK = "dst-debugger probe:"

function dbg.screen()
    local fe = rawget(_G, "TheFrontEnd")
    local screen = fe ~= nil and fe:GetActiveScreen() or nil
    return screen ~= nil and screen.name or nil
end

-- A light without a body, for dbg.light on either side: it is in no save and
-- is sent to nobody. What it lights is lit for the game's own darkness rules
-- on the side that made it.
function dbg.make_light(x, z, radius)
    local inst = CreateEntity()
    inst.entity:AddTransform()
    inst.entity:AddLight()
    inst:AddTag("FX")
    inst:AddTag("NOCLICK")
    inst:AddTag("NOBLOCK")
    inst.persists = false
    inst.Light:SetRadius(radius or 30)
    inst.Light:SetIntensity(0.85)
    inst.Light:SetFalloff(0.35)
    inst.Light:SetColour(1, 1, 1)
    inst.Light:Enable(true)
    inst.Transform:SetPosition(x, 0, z)
    return inst
end

-- Where this instance has the player's character, into the timeline: a line
-- whenever it changed footing, and five times a second while it moves. The
-- server's and a client's line side by side show what neither log shows
-- alone: a client whose picture of its own character is not where the server
-- has it (a hop one of them did not make, a picture seconds old).
function dbg.trace_place(on)
    if not on then dbg.tickers["trace.place"] = nil return false end
    local last = {}
    dbg.tickers["trace.place"] = function()
        local player = dbg.player()
        local world = rawget(_G, "TheWorld")
        if player == nil or world == nil or not player:IsValid() then return end
        local x, _, z = player.Transform:GetWorldPosition()
        local platform = player:GetCurrentPlatform()
        local on_what = platform ~= nil and platform.prefab or "-"
        local now = GetTime()
        if on_what ~= last.on or (now - (last.at or 0) >= 0.2
                and (x - (last.x or 0)) ^ 2 + (z - (last.z or 0)) ^ 2 > 0.04) then
            last.on, last.at, last.x, last.z = on_what, now, x, z
            print(string.format("[dst-debugger] place: (%.2f, %.2f) on %s%s", x, z, on_what,
                world.Map:IsVisualGroundAtPoint(x, 0, z) and "" or " over water"))
        end
    end
    return true
end
