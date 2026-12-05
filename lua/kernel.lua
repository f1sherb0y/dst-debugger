-- dst-debugger kernel: a long-poll eval bridge between a running DST instance and the
-- local dst-debugger daemon. Loaded by the customcommands.lua stub on every Lua start
-- (main menu, client in a world, dedicated server), so it needs no mod.
--
-- The kernel is deliberately small. Everything else (state probes, tracers,
-- scenario helpers) lives in lua/prelude_*.lua and lua/trace.lua and is pushed
-- by the daemon whenever an instance says hello, so helpers change without
-- restarting the game. The kernel itself can be replaced in place too
-- (`dst-debugger kernel`): a new copy takes over the `dbg` table and the boot id.
--
-- Wire protocol (all requests go to 127.0.0.1):
--   POST /g/poll  body = state JSON   -> 200 "<daemon ms>\n[<id>\n<lua code>]"
--   POST /g/push  body = {logs, results, state}  -> 200 "<daemon ms>\n"
-- Requests carry the instance clock (&now=), replies the daemon's: see post().
--
-- Engine facts this file depends on (verified on build 763928):
--   * debug.traceback is the engine's error reporter: calling it raises the
--     crash screen even inside xpcall. Never call it.
--   * The crash screen can be undone during its first frames (see crash guard).
--   * io.open only accepts paths inside the game's data tree.
--   * QueryServer callbacks are delivered on a ~200 ms pump.
--   * TheSim:GetRealTime() has one-second resolution; os.clock() is wall time
--     on Windows builds (also under Proton) and CPU time on Linux.
--   * Both schedulers stand still on an empty dedicated server; WallUpdate
--     does not.
local cfg = ...
local _G = _G
local rawget, rawset = rawget, rawset
local type, tostring, pairs, ipairs, select, pcall = type, tostring, pairs, ipairs, select, pcall
local string, table, math, os, debug = string, table, math, os, debug

local previous = rawget(_G, "dbg")
if previous ~= nil and previous.kernel == cfg.version then return "already running" end

local ROLE = cfg.role
local URL = cfg.url
local TheSim = _G.TheSim

-- The dbg table survives a kernel replacement, with everything the preludes
-- put on it.
local dbg = previous or { hooks = {}, tickers = {} }
if previous ~= nil and previous.shutdown ~= nil then previous.shutdown() end
dbg.role, dbg.url, dbg.kernel = ROLE, URL, cfg.version
rawset(_G, "dbg", dbg)
if rawget(_G, "global") then _G.global("dbg") end

local dead = false --set when a newer kernel took over
function dbg.shutdown() dead = true end

-- dbg.clock(): milliseconds on this instance's own clock, for timeline stamps.
-- clock_step() is how far it moves at once: a reading c means the real value
-- is somewhere in [c, c + step). clock_frame() runs once per frame, first
-- thing in the heartbeat, and says whether the clock is "stalled" or has just
-- "resumed"; a reading taken right after it is exact to FRAME_READ_MS.
local clock_step, clock_frame, FRAME_READ_MS
if string.find(tostring(rawget(_G, "PLATFORM")), "WIN", 1, true) ~= nil then
    function dbg.clock() return os.clock() * 1000 end
    clock_step = function() return 1 end
    clock_frame = function() end
    FRAME_READ_MS = 1
else
    -- os.clock() is CPU time here and nothing else has sub-second resolution,
    -- so the clock is the static tick plus the frame within it (WallUpdate
    -- runs twice per tick): 17 ms steps. An empty server stops ticking; the
    -- clock then stands still, which clock_frame reports.
    local tick_ms = TheSim:GetTickTime() * 1000
    local STALL_FRAMES = 12
    FRAME_READ_MS = 0 --this clock steps in clock_frame itself
    local frame_tick = TheSim:GetStaticTick() --the tick the last frame saw
    local frames = 0                          --frames since that tick began
    local per_tick = 1                        --frames a tick lasts, as last measured
    local stalled = false
    function dbg.clock()
        local tick = TheSim:GetStaticTick()
        if tick ~= frame_tick then return tick * tick_ms end --a new tick, before this frame's heartbeat
        return (tick + math.min(frames, per_tick - 1) / per_tick) * tick_ms
    end
    clock_step = function() return tick_ms / per_tick end
    clock_frame = function()
        local tick = TheSim:GetStaticTick()
        if tick == frame_tick then
            frames = frames + 1
            if frames >= STALL_FRAMES then stalled = true end
            return stalled and "stalled" or nil
        end
        local was_stalled = stalled
        if not stalled then
            per_tick = math.max(1, math.min(8, math.floor((frames + 1) / (tick - frame_tick) + 0.5)))
        end
        frame_tick, frames, stalled = tick, 0, false
        return was_stalled and "resumed" or nil
    end
end
local function now() return dbg.clock() end

dbg.boot = dbg.boot or string.format("%s-%d-%d", ROLE, os.time(), math.floor(os.clock() * 1000) % 100000)
local QUERY = "?role=" .. ROLE .. "&boot=" .. dbg.boot
local has_ipc = type(TheSim.GetPersistentString) == "function"
    and type(TheSim.SetPersistentString) == "function"
dbg.ipc_tag = dbg.ipc_tag or string.gsub(dbg.boot, "[^%w]", "_")
dbg.ipc_seq = dbg.ipc_seq or 1
local function ipc_announce()
    if has_ipc then
        pcall(TheSim.SetPersistentString, TheSim, "dstd_h_" .. dbg.ipc_tag,
            dbg.boot .. "\n" .. tostring(dbg.ipc_seq) .. "\nipc2", false)
    end
end
ipc_announce()

--------------------------------------------------------------------------
-- JSON encoding (values travel one way only: game -> daemon)

local ESCAPES = { ['"'] = '\\"', ['\\'] = '\\\\', ['\n'] = '\\n', ['\r'] = '\\r', ['\t'] = '\\t' }
local function escape_char(c)
    return ESCAPES[c] or string.format("\\u%04x", string.byte(c))
end
local function quote(s)
    return '"' .. string.gsub(s, '[%c"\\]', escape_char) .. '"'
end

local MAX_DEPTH, MAX_ITEMS = 6, 300

local encode
encode = function(v, depth, seen)
    local t = type(v)
    if v == nil then return "null" end
    if t == "boolean" then return v and "true" or "false" end
    if t == "number" then
        if v ~= v or v == math.huge or v == -math.huge then return quote(tostring(v)) end
        --"%d" is a 32-bit long on Windows builds
        if v == math.floor(v) and math.abs(v) < 1e15 then return string.format("%.0f", v) end
        return string.format("%.6g", v)
    end
    if t == "string" then return quote(v) end
    if t ~= "table" then return quote("<" .. tostring(v) .. ">") end
    if rawget(v, "GUID") ~= nil and rawget(v, "entity") ~= nil then
        return quote(string.format("<%s#%s>", tostring(rawget(v, "prefab") or "entity"), tostring(v.GUID)))
    end
    depth = depth or 0
    seen = seen or {}
    if seen[v] then return quote("<cycle>") end
    if depth >= MAX_DEPTH then return quote("<table>") end
    seen[v] = true
    local out = {}
    local n = #v
    local is_array = n > 0
    if is_array then
        for k in pairs(v) do
            if type(k) ~= "number" or k < 1 or k > n or k ~= math.floor(k) then is_array = false break end
        end
    end
    if is_array then
        for i = 1, math.min(n, MAX_ITEMS) do out[i] = encode(v[i], depth + 1, seen) end
        if n > MAX_ITEMS then out[#out + 1] = quote("<" .. (n - MAX_ITEMS) .. " more>") end
        seen[v] = nil
        return "[" .. table.concat(out, ",") .. "]"
    end
    local keys = {}
    for k in pairs(v) do keys[#keys + 1] = k end
    table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
    for i = 1, math.min(#keys, MAX_ITEMS) do
        local k = keys[i]
        out[#out + 1] = quote(tostring(k)) .. ":" .. encode(v[k], depth + 1, seen)
    end
    if #keys > MAX_ITEMS then out[#out + 1] = '"<truncated>":' .. (#keys - MAX_ITEMS) end
    seen[v] = nil
    return "{" .. table.concat(out, ",") .. "}"
end
dbg.encode = encode

--------------------------------------------------------------------------
-- Upstream: captured prints, eval results, state changes

local logs = {}          --{ {t, text}, ... }
local results = {}       --encoded JSON objects
local capture = nil      --prints of the eval that is running right now
local connected = false
local inflight = 0       --pushes awaiting their (slow) callback
local MAX_INFLIGHT = 4
local LOG_CAP_OFFLINE = 400
local log_serial = 0

_G.AddPrintLogger(function(...)
    if dead then return end
    local n = select("#", ...)
    local text
    if n == 1 then
        text = tostring((...))
    else
        local parts = {}
        for i = 1, n do parts[i] = tostring((select(i, ...))) end
        text = table.concat(parts, "\t")
    end
    logs[#logs + 1] = { now(), text }
    if capture then capture[#capture + 1] = text end
    if not connected and #logs > LOG_CAP_OFFLINE then table.remove(logs, 1) end
end)

-- Timeline-only lines (not written to the game's log file); used by tracers.
function dbg.log(...)
    local parts = {}
    for i = 1, select("#", ...) do parts[i] = tostring((select(i, ...))) end
    logs[#logs + 1] = { now(), table.concat(parts, " ") }
    if not connected and #logs > LOG_CAP_OFFLINE then table.remove(logs, 1) end
end

if dbg.state == nil then
    function dbg.state() --replaced by the prelude
        return { phase = _G.InGamePlay() and "world" or "frontend" }
    end
end

local sent_state = nil
local acked_state = nil
dbg.state_seq = dbg.state_seq or 0
local function state_json()
    local ok, value = pcall(dbg.state)
    if not ok or type(value) ~= "table" then value = { phase = "error", error = tostring(value) } end
    value.boot, value.role, value.kernel = dbg.boot, ROLE, dbg.kernel
    if has_ipc then value.ipc = dbg.ipc_tag end
    if dbg.crashes > 0 then
        value.crashes = dbg.crashes
        value.crash = string.match(tostring(dbg.last_crash), "^[^\n]*")
        value.stuck_on_crash = rawget(_G, "global_error_widget") ~= nil or nil
    end
    return encode(value)
end

-- A Lua error inside an engine callback would raise the game's crash screen.
local function guard(fn)
    return function(...)
        local ok, err = pcall(fn, ...)
        if not ok then dbg.last_error = tostring(err) end
    end
end

-- Clock exchange: the daemon needs (its clock - ours) to put both instances
-- on one timeline. Three sources bound that offset, and the daemon keeps the
-- tightest bounds it has seen:
--   * a request stamped here (&now=) arrives later: an upper bound;
--   * a reply stamped by the daemon is seen here later: a lower bound;
--   * os.time() is the same wall clock the daemon reads. The frame on which it
--     ticks over is at or just after a full second, the frame before was just
--     before it: one bound from each side, as tight as the frame is short.
-- The engine holds requests and callbacks for up to 200 ms, so the first two
-- are loose; the third pins the offset within a frame.
local clock_lo, clock_hi = nil, nil --tightest bounds not yet sent
local EDGE_SLOP_MS = 5              --time() may lag the precise clock by a few ms
local function bound_offset(lo, hi)
    if lo ~= nil and (clock_lo == nil or lo > clock_lo) then clock_lo = lo end
    if hi ~= nil and (clock_hi == nil or hi < clock_hi) then clock_hi = hi end
end
-- A clock that stood still makes every earlier bound wrong: after it resumes
-- the kernel starts a new clock epoch and the daemon forgets the old bounds.
dbg.clock_epoch = dbg.clock_epoch or 0
local clock_stalled = false
local edge_second, edge_clock = -1, 0
local function clock_edge()
    local state = clock_frame()
    if state ~= nil then
        clock_stalled = state == "stalled"
        if state == "resumed" then dbg.clock_epoch = dbg.clock_epoch + 1 end
        clock_lo, clock_hi, edge_second = nil, nil, -1
        return
    end
    local second, clock = os.time(), now()
    if second == edge_second + 1 then
        bound_offset(second * 1000 - clock - FRAME_READ_MS, second * 1000 - edge_clock + EDGE_SLOP_MS)
    end
    edge_second, edge_clock = second, clock
end

local function post(path, body, cb, extra)
    local url = URL .. path .. QUERY .. "&v=2&ce=" .. dbg.clock_epoch .. "&now=" .. string.format("%.1f", now())
    if has_ipc then url = url .. "&iseq=" .. tostring(dbg.ipc_seq or 1) end
    if extra ~= nil then url = url .. extra end
    if clock_lo ~= nil then url = url .. "&lo=" .. string.format("%.1f", clock_lo) end
    if clock_hi ~= nil then url = url .. "&hi=" .. string.format("%.1f", clock_hi) end
    clock_lo, clock_hi = nil, nil
    TheSim:QueryServer(url, guard(function(reply, ok, status)
        local rest = nil
        if ok and status == 200 and reply ~= nil then
            local stamp
            stamp, rest = string.match(reply, "^([^\n]*)\n(.*)$")
            local daemon_ms = _G.tonumber(stamp)
            if daemon_ms ~= nil and not clock_stalled then
                bound_offset(daemon_ms - now() - clock_step(), nil)
            end
        end
        cb(rest, ok, status)
    end), "POST", body)
end

local function flush()
    if inflight >= MAX_INFLIGHT then return end
    if not connected and #results == 0 then return end
    local state = state_json()
    local send_state = state ~= sent_state
    if #logs == 0 and #results == 0 and not send_state then return end
    local my_logs, my_results = logs, results
    logs, results = {}, {}
    --"first" numbers the lines so the daemon keeps their order within one stamp
    local parts = { '{"first":', string.format("%.0f", log_serial) }
    log_serial = log_serial + #my_logs
    if #my_logs > 0 then
        local items = {}
        for i, entry in ipairs(my_logs) do
            items[i] = "[" .. string.format("%.1f", entry[1]) .. "," .. quote(entry[2]) .. "]"
        end
        parts[#parts + 1] = ',"logs":[' .. table.concat(items, ",") .. "]"
    end
    if #my_results > 0 then
        parts[#parts + 1] = ',"results":[' .. table.concat(my_results, ",") .. "]"
    end
    if send_state then
        dbg.state_seq = dbg.state_seq + 1
        parts[#parts + 1] = ',"state_seq":' .. tostring(dbg.state_seq) .. ',"state":' .. state
        sent_state = state
    end
    parts[#parts + 1] = "}"
    inflight = inflight + 1
    post("/g/push", table.concat(parts), function(_, ok, status)
        inflight = inflight - 1
        if ok and status == 200 then
            if send_state then acked_state = state end
            return
        end
        --what could not be sent goes back in front; the daemon orders by stamp
        connected = false
        if send_state then sent_state = nil end
        for i = #my_results, 1, -1 do table.insert(results, 1, my_results[i]) end
        local first = math.max(1, #my_logs - LOG_CAP_OFFLINE + 1)
        for i = #my_logs, first, -1 do table.insert(logs, 1, my_logs[i]) end
    end)
end
dbg.flush = flush
function dbg.inflight() return inflight end

--------------------------------------------------------------------------
-- Eval

local function pack(...) return { n = select("#", ...), ... } end

local env = _G.setmetatable({}, {
    __index = function(_, key)
        if key == "P" then return dbg.player ~= nil and dbg.player() or rawget(_G, "ThePlayer") end
        return rawget(_G, key)
    end,
    __newindex = function(_, key, value) rawset(_G, key, value) end,
})
dbg.env = env

-- Host mode: a client that hosts its world is the server too, in this one Lua
-- state. Commands meant for the server side (their id starts with "S!") run
-- with `dbg` being dbg.server_side: what the server prelude defines and what
-- such commands store lives there, everything else is read from this table.
-- The two preludes define a few helpers of the same name with different
-- results (dbg.near, dbg.by_id, dbg.state), and scenarios keep their own notes
-- under the same name on both sides.
local server_side = dbg.server_side or _G.setmetatable({}, { __index = dbg })
dbg.server_side = server_side
rawset(server_side, "role", "server")
-- its timeline lines carry a mark the daemon turns into the server's tag
rawset(server_side, "log", function(...) return dbg.log("@S@", ...) end)
local server_env = _G.setmetatable({}, {
    __index = function(_, key)
        if key == "dbg" then return server_side end
        return env[key]
    end,
    __newindex = function(_, key, value) rawset(_G, key, value) end,
})

local function ipc_reply(seq, result_json)
    local my_logs = logs
    logs = {}
    local state = state_json()
    local send_state = state ~= acked_state
    local parts = { '{"first":', string.format("%.0f", log_serial) }
    log_serial = log_serial + #my_logs
    if #my_logs > 0 then
        local items = {}
        for i, entry in ipairs(my_logs) do
            items[i] = "[" .. string.format("%.1f", entry[1]) .. "," .. quote(entry[2]) .. "]"
        end
        parts[#parts + 1] = ',"logs":[' .. table.concat(items, ",") .. "]"
    end
    parts[#parts + 1] = ',"results":[' .. result_json .. "]"
    if send_state then
        dbg.state_seq = dbg.state_seq + 1
        parts[#parts + 1] = ',"state_seq":' .. tostring(dbg.state_seq) .. ',"state":' .. state
        sent_state = state
        acked_state = state
    end
    parts[#parts + 1] = ',"clock":{"now":' .. string.format("%.1f", now()) .. ',"ce":' .. tostring(dbg.clock_epoch)
    if clock_lo ~= nil then parts[#parts + 1] = ',"lo":' .. string.format("%.1f", clock_lo) end
    if clock_hi ~= nil then parts[#parts + 1] = ',"hi":' .. string.format("%.1f", clock_hi) end
    clock_lo, clock_hi = nil, nil
    parts[#parts + 1] = "}}"
    local payload = table.concat(parts)
    local framed = tostring(#payload) .. "\n" .. payload
    local ok = pcall(TheSim.SetPersistentString, TheSim, "dstd_o_" .. dbg.ipc_tag .. "_" .. seq, framed, false)
    if not ok then
        if send_state then sent_state = nil acked_state = nil end
        for i = #my_logs, 1, -1 do table.insert(logs, 1, my_logs[i]) end
        results[#results + 1] = result_json
        flush()
    end
end

local function finish(id, started, ok, values, out, reply_fn)
    local parts = { '{"id":', quote(id), ',"ok":', ok and "true" or "false",
        ',"ms":', string.format("%.0f", now() - started) }
    if ok then
        local items = {}
        for i = 1, values.n do items[i] = encode(values[i]) end
        parts[#parts + 1] = ',"values":[' .. table.concat(items, ",") .. "]"
    else
        parts[#parts + 1] = ',"error":' .. quote(tostring(values[1]))
    end
    if out and #out > 0 then
        local items = {}
        for i, line in ipairs(out) do items[i] = quote(line) end
        parts[#parts + 1] = ',"out":[' .. table.concat(items, ",") .. "]"
    end
    parts[#parts + 1] = "}"
    local result_json = table.concat(parts)
    if reply_fn ~= nil then
        reply_fn(result_json)
    else
        results[#results + 1] = result_json
        flush()
    end
end

local function traceback(err)
    local lines = { tostring(err) }
    for level = 2, 14 do
        local info = debug.getinfo(level, "Sln")
        if info == nil then break end
        if info.what ~= "C" then
            lines[#lines + 1] = string.format("    %s:%d%s", info.short_src, info.currentline or 0,
                info.name ~= nil and (" in " .. info.name) or "")
        end
    end
    return table.concat(lines, "\n")
end
dbg.traceback = traceback

-- A chunk may return dbg.defer(function(resolve) ... end) to answer later;
-- resolve(ok, ...) delivers the result (used by dbg.wait_until).
function dbg.defer(start)
    return { __dst_debugger_deferred = true, start = start }
end

local function run(id, code, reply_fn)
    local started = now()
    local fn, err = _G.loadstring("return " .. code, "=eval")
    if not fn then fn, err = _G.loadstring(code, "=eval") end
    if not fn then return finish(id, started, false, { n = 1, err }, nil, reply_fn) end
    _G.setfenv(fn, string.sub(id, 1, 2) == "S!" and server_env or env)
    capture = {}
    local packed = pack(_G.xpcall(fn, traceback))
    local out = capture
    capture = nil
    local ok = packed[1]
    local ret = { n = packed.n - 1 }
    for i = 2, packed.n do ret[i - 1] = packed[i] end
    if ok and type(ret[1]) == "table" and rawget(ret[1], "__dst_debugger_deferred") then
        local done = false
        local function resolve(ok2, ...)
            if done then return end
            done = true
            finish(id, started, ok2, pack(...), out, reply_fn)
        end
        local ok3, err3 = _G.xpcall(function() ret[1].start(resolve) end, traceback)
        if not ok3 then resolve(false, err3) end
        return
    end
    finish(id, started, ok, ret, out, reply_fn)
end

function dbg.run(id, code, reply_fn)
    local ok, err = pcall(run, id, code, reply_fn)
    if not ok then finish(id, now(), false, { n = 1, "kernel error: " .. tostring(err) }, nil, reply_fn) end
end

local function ipc_poll()
    if not has_ipc then return end
    for _ = 1, 4 do
        local seq = dbg.ipc_seq
        local name = "dstd_i_" .. dbg.ipc_tag .. "_" .. seq
        local body = nil
        TheSim:GetPersistentString(name, function(ok, data)
            if ok then body = data end
        end)
        if body == nil then return end
        dbg.ipc_seq = seq + 1
        if type(TheSim.ErasePersistentString) == "function" then
            pcall(TheSim.ErasePersistentString, TheSim, name)
        end
        if #body > 0 then
            local cmd_id, code = string.match(body, "^([^\n]*)\n(.*)$")
            if cmd_id ~= nil then
                dbg.run(cmd_id, code, function(result_json)
                    ipc_reply(seq, result_json)
                end)
            end
        end
    end
end

--------------------------------------------------------------------------
-- Poll loop and heartbeat

local poll_started = nil   --os.time() when the open poll was sent
local poll_serial = 0
local retry_at = 0
local POLL_STUCK_S = 15
local RETRY_S = 2

local poll
poll = function()
    if not connected then ipc_announce() end
    poll_started = os.time()
    poll_serial = poll_serial + 1
    local serial = poll_serial
    dbg.state_seq = dbg.state_seq + 1
    local poll_sseq = dbg.state_seq
    post("/g/poll", state_json(), function(body, ok, status)
        local command_id, code
        if ok and status == 200 and body ~= nil and #body > 0 then
            command_id, code = string.match(body, "^([^\n]*)\n(.*)$")
        end
        if dead or serial ~= poll_serial then
            --a newer kernel (or a newer poll) owns the bridge, but a command we
            --were handed still has to run
            if command_id then dbg.run(command_id, code) end
            return
        end
        poll_started = nil
        if ok and status == 200 then --an empty body means no work this time
            connected = true
            poll()
            if command_id then dbg.run(command_id, code) else flush() end
        else
            connected = false
            retry_at = os.time() + RETRY_S
        end
    end, "&sseq=" .. tostring(poll_sseq))
end

local function housekeeping()
    local t = os.time()
    if poll_started == nil then
        if t >= retry_at then poll() end
    elseif t - poll_started > POLL_STUCK_S then
        poll_started = nil
        retry_at = t
    end
    flush()
end

--------------------------------------------------------------------------
-- Crash guard
--
-- A Lua error makes the engine call DisplayError, which puts up the error
-- screen and pauses; shortly afterwards every script call fails and only a
-- restart helps. While the rig is connected the guard takes DisplayError's
-- place: it records the error, clears the engine's error flag, and the game
-- carries on. Nothing is hidden: every crash is counted (dbg.crashes), printed
-- and reported to the daemon.
--
-- Two things make a crash repeat every frame, and the guard deals with both:
--   * An error inside a scheduled task leaves the scheduler stuck on that tick
--     (Update never advances past it). The tasks of the stuck tick get wrapped
--     in pcall so the tick can finish.
--   * Code that fails on every update keeps failing. The game stays alive (so
--     the fix can be hot-reloaded) and the log is rate limited.
dbg.crashes = dbg.crashes or 0
if dbg.autorecover == nil then dbg.autorecover = true end

local function upvalue(fn, name)
    for i = 1, 80 do
        local key, value = debug.getupvalue(fn, i)
        if key == nil then return nil end
        if key == name then return value end
    end
end

local swallowing = _G.setmetatable({}, { __mode = "k" }) --wrappers made below
local function unstick(sched, update_fn, counter)
    if sched == nil or update_fn == nil then return 0 end
    local last = upvalue(update_fn, counter)
    local list = type(last) == "number" and sched.attime ~= nil and sched.attime[last + 1] or nil
    if list == nil then return 0 end
    local count = 0
    for task in pairs(list) do
        local fn = type(task) == "table" and task.fn or nil
        if fn ~= nil and not swallowing[fn] then
            local function protected(...)
                local ok, err = pcall(fn, ...)
                if not ok then dbg.log("[dst-debugger] error in a scheduled task (skipped): " .. tostring(err)) end
            end
            swallowing[protected] = true
            task.fn = protected
            count = count + 1
        end
    end
    return count
end

local crash_second, crashes_this_second, unreported = 0, 0, 0
local reset_frames = 0

local function note_crash(text)
    dbg.crashes = dbg.crashes + 1
    dbg.last_crash = text
    local t = os.time()
    if t ~= crash_second then crash_second, crashes_this_second = t, 0 end
    crashes_this_second = crashes_this_second + 1
    if crashes_this_second <= 2 then
        print("[dst-debugger] CRASH #" .. dbg.crashes .. " (recovering): " .. tostring(text))
        if crashes_this_second == 1 then
            --the error screen is gone, so say it where the player looks
            pcall(function()
                local player = rawget(_G, "ThePlayer")
                local first_line = string.match(tostring(text), "^[^\n]*") or ""
                player.components.talker:Say("dst-debugger: Lua error (recovered)\n" .. string.sub(first_line, -70),
                    4, true, true, true)
            end)
        end
    else
        unreported = unreported + 1
    end
end

local function recover(widget)
    local ok, err = pcall(function()
        TheSim:ResetError()
        if widget ~= nil then
            if widget.special_general_control ~= nil then widget.special_general_control:Remove() end
            if widget.special_mouse_control ~= nil then widget.special_mouse_control:Remove() end
            widget:Kill()
            rawset(_G, "global_error_widget", nil)
            _G.SetPause(false, "DisplayError")
        end
        local frontend = rawget(_G, "TheFrontEnd")
        if frontend ~= nil then frontend.cachedError = nil end
        unstick(rawget(_G, "scheduler"), rawget(_G, "Update"), "last_tick_seen")
        unstick(rawget(_G, "staticScheduler"), rawget(_G, "StaticUpdate"), "last_static_tick_seen")
    end)
    if not ok then dbg.log("[dst-debugger] crash recovery FAILED: " .. tostring(err)) end
    reset_frames = 3 --clear the engine flag again on the next frames, whenever it sets it
    return ok
end

local function guarding()
    return not dead and dbg.autorecover and connected
end

local display_error = _G.DisplayError
_G.DisplayError = function(err, ...)
    if not guarding() then return display_error(err, ...) end
    note_crash(err)
    recover(nil)
end

local function crash_guard()
    if reset_frames > 0 then
        reset_frames = reset_frames - 1
        pcall(TheSim.ResetError, TheSim)
    end
    if unreported > 0 and os.time() ~= crash_second then
        print("[dst-debugger] ... and " .. unreported .. " more crashes like it: " .. tostring(dbg.last_crash))
        unreported = 0
    end
    --an error screen that got through anyway (raised before the rig connected)
    local widget = rawget(_G, "global_error_widget")
    if widget == nil or widget == dbg.crash_widget or not guarding() then return end
    dbg.crash_widget = widget
    local text = "?"
    pcall(function() text = widget.text:GetString() end)
    note_crash(text)
    recover(widget)
end

-- The heartbeat rides on WallUpdate (through HandleUserCmdQueue, which it calls
-- via the global table every frame). dbg.tickers run every frame; housekeeping
-- every few frames.
local frame = 0
local function heartbeat()
    frame = frame + 1
    clock_edge()
    pcall(crash_guard)
    --tickers add and remove tickers while they run: walk a snapshot
    local ids = {}
    for id in pairs(dbg.tickers) do ids[#ids + 1] = id end
    for _, id in ipairs(ids) do
        local fn = dbg.tickers[id]
        if fn ~= nil then
            local ok, err = pcall(fn)
            if not ok then
                dbg.tickers[id] = nil
                dbg.last_error = "ticker " .. tostring(id) .. ": " .. tostring(err)
            end
        end
    end
    pcall(ipc_poll)
    if frame % 4 == 0 then
        local ok, err = pcall(housekeeping)
        if not ok then dbg.last_error = tostring(err) end
    end
end

-- Changing shard (down a sinkhole, up the stairs, or a join that the master
-- forwards to the shard the character was last in): the game hands the client
-- the other shard's port as that server knows it, and connects there. Behind
-- the rig's relay nothing listens on that port: the relay has a port of its
-- own for every shard. dbg.relay(ip, ports) (from the daemon, for a client
-- that connects through the relay) names the relay's address for this client
-- and, for each shard's own port, the relay's port for it.
--
-- This is the kernel's and not a prelude's because it has to be there before
-- anything is pushed: the master forwards a joining client within a few
-- frames of its Lua state's start, and the map has to outlive that state
-- (the next one makes the connection). It is kept in a file of the game's
-- own storage. Only an address that is the relay's is touched, so a map left
-- behind means nothing to any other server.
if string.sub(ROLE, 1, 6) == "client" then
    local RELAY_FILE = "dst_debugger_relay"
    local function parse(text)
        local ip, rest = string.match(text or "", "^([%d%.]+)|(.*)$")
        if ip == nil then return nil end
        local ports = {}
        for from, to in string.gmatch(rest, "(%d+)=(%d+)") do ports[tonumber(from)] = tonumber(to) end
        return { ip = ip, ports = ports }
    end
    function dbg.relay(ip, ports)
        local text = ""
        if ip ~= nil then
            local pairs_ = {}
            for from, to in pairs(ports) do pairs_[#pairs_ + 1] = tostring(from) .. "=" .. tostring(to) end
            text = ip .. "|" .. table.concat(pairs_, ",")
        end
        dbg.shard_relay = parse(text)
        TheSim:SetPersistentString(RELAY_FILE, text, false)
        return true
    end
    if dbg.shard_relay == nil then
        TheSim:GetPersistentString(RELAY_FILE, function(ok, text)
            if ok and dbg.shard_relay == nil then dbg.shard_relay = parse(text) end
        end)
    end
    dbg.migrate_fn = function(orig, ip, port, ...)
        local relay = dbg.shard_relay
        local through = relay ~= nil and relay.ip == ip and relay.ports[tonumber(port) or -1] or nil
        if through ~= nil then
            dbg.log(string.format("[dst-debugger] shard change: %s:%s -> the relay's port %d",
                tostring(ip), tostring(port), through))
            port = through
        else
            dbg.log(string.format("[dst-debugger] shard change: %s:%s (%s)", tostring(ip), tostring(port),
                relay == nil and "no relay" or relay.ip ~= ip and "not the relay's address"
                or "a port the relay does not know"))
        end
        pcall(dbg.flush)    --(this Lua state ends with the call below)
        return orig(ip, port, ...)
    end
    local function hook_migrate()
        if dbg.migrate_hook ~= nil then return true end
        local orig = rawget(_G, "MigrateToServer")
        if orig == nil then return false end
        dbg.migrate_hook = function(ip, port, ...)
            local fn = dbg.migrate_fn
            if fn ~= nil then return fn(orig, ip, port, ...) end
            return orig(ip, port, ...)
        end
        rawset(_G, "MigrateToServer", dbg.migrate_hook)
        return true
    end
    if not hook_migrate() then dbg.tickers["kernel.migrate"] = function()
        if hook_migrate() then dbg.tickers["kernel.migrate"] = nil end
    end end
end

local wall_hook = _G.HandleUserCmdQueue
_G.HandleUserCmdQueue = function(...)
    if not dead then
        local ok, err = pcall(heartbeat) --never let the bridge itself raise in the game loop
        if not ok then dbg.last_error = "heartbeat: " .. tostring(err) end
    end
    return wall_hook(...)
end

print("[dst-debugger] kernel " .. tostring(cfg.version) .. " up role=" .. ROLE .. " boot=" .. dbg.boot)
poll()
return "kernel " .. tostring(cfg.version)
