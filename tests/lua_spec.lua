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

-- --------------------------------------------------------------------------
-- trace.lua: resolve modded RPC and click action codes via MOD_ACTIONS_BY_ACTION_CODE
-- --------------------------------------------------------------------------
do
    local logs = {}
    local sent = {}
    local hooks = {}
    local function fake_hook(tbl, key, id, wrap)
        local orig = tbl[key]
        hooks[id] = { tbl = tbl, key = key, orig = orig }
        tbl[key] = wrap(orig)
    end
    local function fake_unhook(id)
        local h = hooks[id]
        if h then h.tbl[h.key] = h.orig; hooks[id] = nil end
    end

    local fake_pc = {
        DoAction = function() end,
        OnRemoteLeftClick = function() end,
        OnRemoteRightClick = function() end,
        OnRemoteActionButton = function() end,
        IsEnabled = function() return true end,
    }
    local fake_picker = { DoGetMouseActions = function() return nil, nil end }
    local orig_req_pc = package.loaded["components/playercontroller"]
    local orig_req_picker = package.loaded["components/playeractionpicker"]
    package.loaded["components/playercontroller"] = fake_pc
    package.loaded["components/playeractionpicker"] = fake_picker

    _G.RPC = { LeftClick = 1, RightClick = 2, ActionButton = 3, ClearActionHold = 99 }
    _G.ACTIONS = { CASTAOE = { id = "CASTAOE" }, SCYTHE = { id = "SCYTHE" } }
    _G.ACTIONS_BY_ACTION_CODE = { [42] = { id = "CASTAOE" }, [43] = { id = "BUNDLESTORE" } }
    _G.MOD_ACTIONS_BY_ACTION_CODE = {
        sample_mod = { [42] = { id = "CUSTOM_WORK" }, [43] = { id = "CUSTOM_RMB" } },
    }
    _G.EntityScript = {
        PushBufferedAction = function() end,
        PerformBufferedAction = function() return true end,
        ClearBufferedAction = function() end,
    }
    _G.StateGraphInstance = { GoToState = function() end }
    _G.AllPlayers = {}
    _G.HandleRPC = function() end

    -- Server side: rpc< and click L/R -> NO MATCH must use MOD_ACTIONS_BY_ACTION_CODE
    _G.dbg = {
        role = "server",
        hooks = hooks,
        tickers = {},
        PROBE_MARK = "__probe__",
        hook = fake_hook,
        unhook = fake_unhook,
        desc = function(e) return tostring(e.prefab or "ent") end,
        fmtpos = function(x, z) return string.format("%d %d", x, z) end,
        log = function(...)
            local t = {}
            for i = 1, select("#", ...) do t[i] = tostring(select(i, ...)) end
            logs[#logs + 1] = table.concat(t, " ")
        end,
    }
    local tfn, terr = loadfile("lua/trace.lua")
    check(tfn ~= nil, "load trace.lua (server): " .. tostring(terr))
    tfn()

    local sender = { userid = "U1", player_classified = {}, prefab = "wilson" }
    _G.HandleRPC(sender, 1, _G.RPC.LeftClick, { 42, 10, 20, { GUID = 1, prefab = "bush" }, false, 8, nil, "sample_mod" })
    _G.HandleRPC(sender, 2, _G.RPC.RightClick, { 43, 10, 20, { GUID = 1, prefab = "bush" }, 0, true, 8, nil, "sample_mod" })
    _G.HandleRPC(sender, 3, _G.RPC.LeftClick, { 42, 10, 20, { GUID = 1, prefab = "bush" }, true, 8, nil, nil })
    fake_pc.OnRemoteLeftClick({ inst = sender, IsEnabled = function() return true end },
        42, { x = 10, z = 20 }, nil, false, 8, nil, "sample_mod")
    fake_pc.OnRemoteRightClick({ inst = sender, IsEnabled = function() return true end },
        43, { x = 10, z = 20 }, nil, 0, true, 8, nil, "sample_mod")

    check(logs[1] and logs[1]:find("rpc< LeftClick CUSTOM_WORK ", 1, true),
        "trace server rpc< LeftClick mod action: " .. tostring(logs[1]))
    check(logs[2] and logs[2]:find("rpc< RightClick CUSTOM_RMB ", 1, true),
        "trace server rpc< RightClick mod action: " .. tostring(logs[2]))
    check(logs[3] and logs[3]:find("rpc< LeftClick CASTAOE ", 1, true),
        "trace server rpc< vanilla action still resolves: " .. tostring(logs[3]))
    check(logs[4] and logs[4]:find("click L CUSTOM_WORK -> NO MATCH", 1, true),
        "trace server OnRemoteLeftClick NO MATCH mod action: " .. tostring(logs[4]))
    check(logs[5] and logs[5]:find("click R CUSTOM_RMB -> NO MATCH", 1, true),
        "trace server OnRemoteRightClick NO MATCH mod action: " .. tostring(logs[5]))

    -- Client side: rpc> must also resolve mod_name
    logs = {}
    local net_index = { SendRPCToServer = function(_, ...) sent[#sent + 1] = { ... } end }
    _G.TheNet = setmetatable({}, { __index = net_index })
    _G.dbg.role = "client"
    tfn()
    _G.TheNet:SendRPCToServer(_G.RPC.LeftClick, 42, 10, 20, { GUID = 1, prefab = "bush" }, false, 8, nil, "sample_mod")
    check(logs[1] and logs[1]:find("rpc> LeftClick CUSTOM_WORK ", 1, true),
        "trace client rpc> LeftClick mod action: " .. tostring(logs[1]))

    package.loaded["components/playercontroller"] = orig_req_pc
    package.loaded["components/playeractionpicker"] = orig_req_picker
end

print(string.format("dst-debugger lua_spec: %d checks passed", passed))
