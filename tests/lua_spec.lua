-- Offline Lua 5.1 tests for dst-debugger Lua bridge safety fixes (DBG-H4, DBG-H5, DBG-H6).
-- Run from dst-debugger root: lua5.1 tests/lua_spec.lua

local passed = 0
local function check(cond, msg)
    if not cond then error("FAILED: " .. tostring(msg), 2) end
    passed = passed + 1
end

-- --------------------------------------------------------------------------
-- DBG-H5: dbg.hook / dbg.unhook must preserve third-party wrappers
-- --------------------------------------------------------------------------
do
    -- Minimal environment to load lua/prelude_common.lua
    local now = 0
    _G.GetTime = function() return now end
    _G.TheNet = { GetIsServer = function() return false end }
    _G.TheSim = { GetTick = function() return 0 end, GetTickTime = function() return 1 / 30 end }
    _G.dbg = {
        role = "client",
        hooks = {},
        tickers = {},
        clock = function() return now * 1000 end,
        log = function() end,
    }
    local fn, err = loadfile("lua/prelude_common.lua")
    check(fn ~= nil, "load prelude_common.lua: " .. tostring(err))
    fn()

    local trace = {}
    local target = {
        foo = function(x)
            trace[#trace + 1] = "orig:" .. x
            return x * 2
        end,
    }

    -- 1. First prelude installs hook
    dbg.hook(target, "foo", "test.foo", function(orig)
        return function(x)
            trace[#trace + 1] = "h1:" .. x
            return orig(x)
        end
    end)

    -- 2. Third-party mod wraps target.foo AFTER dbg.hook
    local prev = target.foo
    target.foo = function(x)
        trace[#trace + 1] = "mod:" .. x
        return prev(x)
    end

    -- 3. `dstd prelude` re-hooks the same id
    dbg.hook(target, "foo", "test.foo", function(orig)
        return function(x)
            trace[#trace + 1] = "h2:" .. x
            return orig(x)
        end
    end)

    local res = target.foo(5)
    check(res == 10, "DBG-H5: return value preserved (" .. tostring(res) .. ")")
    check(table.concat(trace, ",") == "mod:5,h2:5,orig:5",
        "DBG-H5: mod wrapper preserved across re-hook, got " .. table.concat(trace, ","))

    -- 4. dbg.unhook disables our hook WITHOUT clobbering mod wrapper
    trace = {}
    dbg.unhook("test.foo")
    local res2 = target.foo(7)
    check(res2 == 14, "DBG-H5: return value preserved after unhook")
    check(table.concat(trace, ",") == "mod:7,orig:7",
        "DBG-H5: mod wrapper preserved after unhook, got " .. table.concat(trace, ","))
end

-- --------------------------------------------------------------------------
-- DBG-H4: kernel.lua MigrateToServer stub survives reload under a mod wrapper
-- --------------------------------------------------------------------------
do
    local migrate_calls = {}
    local log_lines = {}
    _G.MigrateToServer = function(ip, port)
        migrate_calls[#migrate_calls + 1] = tostring(ip) .. ":" .. tostring(port)
        return "migrated"
    end
    _G.TheSim = {
        GetTick = function() return 0 end,
        GetStaticTick = function() return 0 end,
        GetTickTime = function() return 1 / 30 end,
        QueryServer = function() end,
        GetPersistentString = function(_, _, cb) if cb then cb(false, "") end end,
        SetPersistentString = function() end,
    }
    _G.TheNet = { GetIsServer = function() return false end, GetServerGameMode = function() return "" end }
    _G.AddPrintLogger = function() end
    _G.InGamePlay = function() return false end
    _G.HandleUserCmdQueue = function() end
    _G.dbg = nil

    local kfn, kerr = loadfile("lua/kernel.lua")
    check(kfn ~= nil, "load kernel.lua: " .. tostring(kerr))

    -- First kernel load
    kfn({ role = "client", url = "http://127.0.0.1:19999", version = "v1" })
    dbg.log = function(s) log_lines[#log_lines + 1] = s end
    dbg.flush = function() end
    dbg.relay("10.200.0.2", { [10998] = 11001 })

    -- Third-party mod wraps MigrateToServer
    local mod_ran = 0
    local prev_migrate = _G.MigrateToServer
    _G.MigrateToServer = function(ip, port, ...)
        mod_ran = mod_ran + 1
        return prev_migrate(ip, port, ...)
    end

    -- Second kernel load (`dstd kernel`) must NOT stack or recurse
    kfn({ role = "client", url = "http://127.0.0.1:19999", version = "v2" })
    dbg.log = function(s) log_lines[#log_lines + 1] = s end
    dbg.flush = function() end

    local r = _G.MigrateToServer("10.200.0.2", 10998)
    check(r == "migrated", "DBG-H4: MigrateToServer returned normally without stack overflow")
    check(mod_ran == 1, "DBG-H4: mod wrapper ran once (" .. tostring(mod_ran) .. ")")
    check(#migrate_calls == 1 and migrate_calls[1] == "10.200.0.2:11001",
        "DBG-H4: relay port rewrite worked after reload (" .. tostring(migrate_calls[1]) .. ")")
end

-- --------------------------------------------------------------------------
-- DBG-H6: light_watch & anim_watch stored on dbg, drop vanished IDs, stop_watches
-- --------------------------------------------------------------------------
do
    local cancelled = 0
    local task_fns = {}
    local ent_valid = true
    local by_id_calls = 0
    local entity = {
        prefab = "grass",
        HasTag = function() return true end,
        components = { highlight = { highlit = true, base_add_colour_red = 1 } },
    }
    _G.GetTime = function() return 1.0 end
    _G.ThePlayer = {
        IsValid = function() return true end,
        Transform = { GetWorldPosition = function() return 0, 0, 0 end },
        AnimState = { IsCurrentAnimation = function() return false end, GetCurrentAnimationTime = function() return 0 end },
        DoPeriodicTask = function(_, _, fn)
            local t = {
                fn = fn,
                Cancel = function(self)
                    if not self.done then
                        self.done = true
                        cancelled = cancelled + 1
                    end
                end,
            }
            task_fns[#task_fns + 1] = t
            return t
        end,
    }
    _G.TheSim = { FindEntities = function() return {} end }
    _G.TheInput = {}
    _G.Ents = {}
    _G.dbg = {
        role = "client",
        hooks = {},
        tickers = {},
        clock = function() return 1000 end,
        log = function() end,
        hook = function() end,
        unhook = function() end,
        by_id = function(id)
            by_id_calls = by_id_calls + 1
            if id == 101 and ent_valid then return entity end
            return nil
        end,
    }

    local pfn, perr = loadfile("lua/prelude_client.lua")
    check(pfn ~= nil, "load prelude_client.lua: " .. tostring(perr))
    pfn()
    -- Spy on dbg.by_id after prelude_client.lua installs its default
    dbg.by_id = function(id)
        by_id_calls = by_id_calls + 1
        if id == 101 and ent_valid then return entity end
        return nil
    end

    dbg.light_watch({ 101 }, "pickable", {}, 12)
    dbg.anim_watch("pickup")
    check(dbg._light_watch ~= nil and dbg._anim_watch ~= nil, "DBG-H6: watches stored on dbg")

    -- Tick 1: entity present -> seen_id[101] = true
    task_fns[1].fn(_G.ThePlayer)
    check(by_id_calls == 1, "DBG-H6: tick 1 looked up id 101")
    -- Tick 2: entity vanished -> looked up once, then dropped from active_ids
    ent_valid = false
    task_fns[1].fn(_G.ThePlayer)
    check(by_id_calls == 2, "DBG-H6: tick 2 saw entity vanish")
    -- Tick 3 & 4: must NOT call dbg.by_id(101) again!
    task_fns[1].fn(_G.ThePlayer)
    task_fns[1].fn(_G.ThePlayer)
    check(by_id_calls == 2, "DBG-H6: vanished target no longer scanned (" .. tostring(by_id_calls) .. ")")

    -- Reloading prelude_client.lua (`dstd prelude`) + calling stop_watches cancels existing tasks!
    pfn()
    dbg.stop_watches()
    check(cancelled == 2, "DBG-H6: both tasks cancelled across prelude reload (" .. tostring(cancelled) .. ")")
    check(dbg._light_watch == nil and dbg._anim_watch == nil, "DBG-H6: watches cleared")
end

-- --------------------------------------------------------------------------
-- Host-mode server_side __index shadow: work_met = false hides client dbg.work_met
-- --------------------------------------------------------------------------
do
    local base_dbg = { work_met = 2083.27, work_err = "old" }
    local server_side = setmetatable({}, { __index = base_dbg })
    server_side.work_met = false
    server_side.work_err = false
    check(not server_side.work_met and not server_side.work_err,
        "host server_side: setting false shadows client dbg.work_met/work_err")
    server_side.work_met = nil
    check(server_side.work_met == 2083.27,
        "host server_side: nil would leak base_dbg.work_met via __index")
end

-- --------------------------------------------------------------------------
-- dbg.player(): with dbg.first_player set, never fall back to client2 in lobby
-- --------------------------------------------------------------------------
do
    local orig_AllPlayers = rawget(_G, "AllPlayers")
    local orig_ThePlayer = rawget(_G, "ThePlayer")
    _G.ThePlayer = nil
    local c2 = { userid = "OU_2", prefab = "willow", name = "client2" }
    local c1 = { userid = "OU_1", prefab = "wx78", name = "client1" }
    _G.AllPlayers = { c2 }
    _G.dbg = { tickers = {} }
    local fn, err = loadfile("lua/prelude_common.lua")
    check(fn ~= nil, "load prelude_common.lua for player test: " .. tostring(err))
    fn()
    _G.dbg.first_player = "OU_1"
    check(_G.dbg.player() == nil, "dbg.player(): nil while first_player is despawned even with client2 present")
    _G.AllPlayers = { c2, c1 }
    check(_G.dbg.player() == c1, "dbg.player(): finds first_player even when client2 is AllPlayers[1]")
    _G.AllPlayers = orig_AllPlayers
    _G.ThePlayer = orig_ThePlayer
end

print(string.format("dst-debugger lua_spec: %d checks passed", passed))
