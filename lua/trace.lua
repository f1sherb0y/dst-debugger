-- Action tracing for both instances. Lines go to the dst-debugger timeline only
-- (dbg.log, not the game's log file) and start with "[t]":
--
--   client   rpc> LeftClick CHOP 12.50 -3.25 evergreen#1042 true 10
--   server   rpc< LeftClick CHOP 12.50 -3.25 evergreen#1042 true 10
--   server   click L CHOP -> NO MATCH (server resolved lmb=DROP rmb=nil)
--   both     DoAction CHOP evergreen#1042 -> ok | DROPPED busy sg=chop | DROPPED duplicate
--   both     push / perform ... -> OK | FAIL reason / clear (silent cancel)
--   both     sg idle -> chop_start [busy]
--
-- Idempotent: pushing this file again replaces every hook (see dbg.hook).
local dbg = dbg
dbg.trace = dbg.trace or { on = true, walk = false, sg = true }
local T = dbg.trace
local SERVER = dbg.role == "server" or dbg.role == "caves"   -- (the caves are a shard of their own)

-- With several players on the server every line says whose it is: the tag of
-- that player's client in the timeline (C, C2, ..) when the daemon has told us
-- (dbg.player_tags, by user id), else the player's name.
dbg.player_tags = dbg.player_tags or {}
local function whose(inst)
    if not SERVER or inst == nil or #AllPlayers < 2 then return nil end
    return "<" .. tostring(dbg.player_tags[inst.userid] or inst.name or inst.prefab) .. ">"
end

local function emit(inst, ...)
    if not T.on then return end
    local tag = whose(inst)
    if tag ~= nil then dbg.log("[t]", tag, ...) else dbg.log("[t]", ...) end
end

-- Tracing must never be able to break the game.
local function safe(fn, ...)
    local ok, err = pcall(fn, ...)
    if not ok then dbg.trace_error = tostring(err) end
end

local function fmt(v)
    local t = type(v)
    if t == "number" then
        if v == math.floor(v) then return string.format("%d", v) end
        return string.format("%.2f", v)
    elseif t == "table" then
        if rawget(v, "GUID") ~= nil then return dbg.desc(v) end
        if v.x ~= nil and v.z ~= nil then return dbg.fmtpos(v.x, v.z) end
        return "{..}"
    end
    return tostring(v)
end

local function act(ba)
    if ba == nil then return "nil" end
    local parts = { ba.action ~= nil and ba.action.id or "?" }
    if ba.target ~= nil then parts[#parts + 1] = dbg.desc(ba.target) end
    if ba.target == nil and ba.GetActionPoint ~= nil then
        local pos = ba:GetActionPoint()
        if pos ~= nil then parts[#parts + 1] = "@" .. dbg.fmtpos(pos.x, pos.z) end
    end
    if ba.invobject ~= nil then parts[#parts + 1] = "w/" .. dbg.desc(ba.invobject) end
    if ba.recipe ~= nil then parts[#parts + 1] = "recipe=" .. tostring(ba.recipe) end
    return table.concat(parts, " ")
end
dbg.act = act

local function sg_name(inst)
    local sg = inst.sg
    return sg ~= nil and sg.currentstate ~= nil and sg.currentstate.name or "-"
end

local function is_traced(inst)
    if SERVER then return inst.userid ~= nil and inst.player_classified ~= nil end
    return inst == rawget(_G, "ThePlayer")
end

--------------------------------------------------------------------------
-- RPC traffic

local RPC_NAMES = {}
for name, code in pairs(RPC) do RPC_NAMES[code] = name end

-- RPCs whose first argument is an action code, mapped to the argument index
-- of `mod_name` (0 when the RPC carries no mod_name; see networkclientrpc.lua).
local ACTION_FIRST = {
    LeftClick = 8, RightClick = 9, ActionButton = 5, ControllerActionButton = 5,
    ControllerActionButtonPoint = 6, ControllerAltActionButton = 5,
    ControllerAltActionButtonPoint = 7, DoubleTapAction = 5, InteractionTarget = 0,
}

local function action_by_code(code, mod_name)
    if type(mod_name) == "string" then
        local by_mod = rawget(_G, "MOD_ACTIONS_BY_ACTION_CODE")
        local mod_actions = by_mod ~= nil and by_mod[mod_name] or nil
        if mod_actions ~= nil and mod_actions[code] ~= nil then
            return mod_actions[code]
        end
    end
    return ACTIONS_BY_ACTION_CODE[code]
end

-- Asked for every RPC, and a predicted walk sends 30 a second: looked up, not searched.
-- Run requests and their stop are traced always: a mod sends one per stretch of
-- a walk, not one per frame, and a walk that goes by them (an item on the
-- cursor, a boat) was invisible in the timeline without them.
local WALK = { DragWalking = false, StopWalking = false }
local function is_walk(name)
    local known = WALK[name]
    if known == nil then
        known = string.find(name, "Walking", 1, true) ~= nil or string.find(name, "Locomote", 1, true) ~= nil
            or name == "StopHopping"
        WALK[name] = known
    end
    return known
end
local function untraced_walk(code)
    local name = RPC_NAMES[code]
    return not T.walk and name ~= nil and is_walk(name)
end

-- dbg.probe(text) of the client prelude: its text, or nil for a real RPC
local function probe_text(code, args)
    local first = code == RPC.ClearActionHold and args ~= nil and args[1] or nil
    if type(first) == "string" and first:sub(1, #dbg.PROBE_MARK) == dbg.PROBE_MARK then
        return first:sub(#dbg.PROBE_MARK + 1)
    end
end

local function rpc_line(code, args, n)
    local name = RPC_NAMES[code] or ("#" .. tostring(code))
    if not T.walk and is_walk(name) then return nil end
    if probe_text(code, args) ~= nil then return nil end
    local parts = { name }
    while n > 0 and args[n] == nil do n = n - 1 end
    for i = 1, n do
        local value = args[i]
        local mod_index = i == 1 and ACTION_FIRST[name] or nil
        if mod_index ~= nil and type(value) == "number" then
            local mod_name = mod_index > 0 and args[mod_index] or nil
            local action = action_by_code(value, mod_name)
            parts[#parts + 1] = action ~= nil and action.id or ("action#" .. value)
        else
            parts[#parts + 1] = fmt(value)
        end
    end
    return table.concat(parts, " ")
end

if SERVER then
    dbg.hook(_G, "HandleRPC", "trace.HandleRPC", function(orig)
        return function(sender, tick, code, data)
            -- a probe is logged the moment it arrives and never reaches the game
            if untraced_walk(code) then return orig(sender, tick, code, data) end
            local probe = probe_text(code, data)
            if probe ~= nil then
                dbg.log("probe recv " .. probe)
                return
            end
            safe(function()
                local line = rpc_line(code, data or {}, data ~= nil and table.maxn(data) or 0)
                if line ~= nil then emit(sender, "rpc<", line) end
            end)
            return orig(sender, tick, code, data)
        end
    end)
else
    local index = getmetatable(TheNet).__index
    dbg.hook(index, "SendRPCToServer", "trace.SendRPCToServer", function(orig)
        return function(net, code, ...)
            if untraced_walk(code) then return orig(net, code, ...) end
            local n = select("#", ...)
            local args = { ... }
            safe(function()
                local line = rpc_line(code, args, n)
                if line ~= nil then emit(nil, "rpc>", line) end
            end)
            return orig(net, code, ...)
        end
    end)
end

--------------------------------------------------------------------------
-- What PlayerController does with an action

local PlayerController = require("components/playercontroller")
local click = nil --state of the remote click being handled, server only

local function verdict(self, ba)
    if ba == nil then return "DROPPED nil action" end
    if (ba.invobject ~= nil and not ba.invobject:IsValid())
      or (ba.target ~= nil and not ba.target:IsValid())
      or (ba.doer ~= nil and not ba.doer:IsValid()) then
        return "DROPPED invalid entity"
    end
    if self:IsBusy() and ba.action ~= ACTIONS.CASTAOE then
        return "DROPPED busy sg=" .. sg_name(self.inst)
    end
    local current = self.inst:GetBufferedAction()
    if current ~= nil and current.action == ba.action and current.target == ba.target
      and ((current.pos == nil and ba.pos == nil) or current.pos == ba.pos)
      and not (current.ispreviewing and self.inst:HasTag("idle") and self.inst.sg ~= nil
               and self.inst.sg:HasStateTag("idle")) then
        return "DROPPED duplicate"
    end
    return "ok sg=" .. sg_name(self.inst)
end

dbg.hook(PlayerController, "DoAction", "trace.DoAction", function(orig)
    return function(self, ba, ...)
        if click ~= nil then click.reached = true end
        safe(function()
            if is_traced(self.inst) then emit(self.inst, "DoAction", act(ba), "->", verdict(self, ba)) end
        end)
        return orig(self, ba, ...)
    end
end)

if SERVER then
    local PlayerActionPicker = require("components/playeractionpicker")
    dbg.hook(PlayerActionPicker, "DoGetMouseActions", "trace.DoGetMouseActions", function(orig)
        return function(self, ...)
            local lmb, rmb = orig(self, ...)
            if click ~= nil then click.lmb, click.rmb = lmb, rmb end
            return lmb, rmb
        end
    end)

    local function after_click(mine, self, actioncode, mod_name, label, ...)
        click = nil
        safe(function()
            if actioncode ~= nil and not mine.reached then
                local wanted = action_by_code(actioncode, mod_name)
                emit(self.inst, "click", label, wanted ~= nil and wanted.id or tostring(actioncode),
                    "-> NO MATCH (server resolved lmb=" .. act(mine.lmb) .. " rmb=" .. act(mine.rmb)
                    .. " enabled=" .. tostring(self:IsEnabled()) .. ")")
            end
        end)
        return ...
    end

    local function trace_click(method, label, mod_arg)
        dbg.hook(PlayerController, method, "trace." .. method, function(orig)
            return function(self, actioncode, ...)
                local mine = {}
                click = mine
                local mod_name = mod_arg ~= nil and select(mod_arg, ...) or nil
                return after_click(mine, self, actioncode, mod_name, label, orig(self, actioncode, ...))
            end
        end)
    end
    trace_click("OnRemoteLeftClick", "L", 6)
    trace_click("OnRemoteRightClick", "R", 7)
    trace_click("OnRemoteActionButton", "space", 4)
end

--------------------------------------------------------------------------
-- Buffered action lifecycle and state graph

dbg.hook(EntityScript, "PushBufferedAction", "trace.PushBufferedAction", function(orig)
    return function(self, ba, ...)
        if is_traced(self) then
            safe(function() emit(self, "push", act(ba), "sg=" .. sg_name(self)) end)
        end
        return orig(self, ba, ...)
    end
end)

dbg.hook(EntityScript, "PerformBufferedAction", "trace.PerformBufferedAction", function(orig)
    return function(self, ...)
        if not is_traced(self) then return orig(self, ...) end
        local ba = self.bufferedaction
        -- where the doer stood and looked: some actions (the scythe's arc)
        -- depend on it, and the target may be gone after the perform
        local geometry = ""
        safe(function()
            local target = ba ~= nil and ba.target or nil
            if target ~= nil and target:IsValid() and self.Transform ~= nil then
                local x, _, z = self.Transform:GetWorldPosition()
                local tx, _, tz = target.Transform:GetWorldPosition()
                local bearing = math.atan2(-(tz - z), tx - x) * 180 / math.pi
                local off = (bearing - self.Transform:GetRotation() + 180) % 360 - 180
                geometry = string.format(" d=%.2f off=%.0f", math.sqrt((tx - x) ^ 2 + (tz - z) ^ 2), off)
            end
        end)
        local result = orig(self, ...)
        safe(function()
            if ba ~= nil then
                -- an area harvest that leaves its own target standing: say what the target looks like
                local target = ba.target
                local pickable = target ~= nil and target:IsValid() and target.components.pickable or nil
                if pickable ~= nil and ba.action == ACTIONS.SCYTHE and pickable:CanBePicked() then
                    geometry = geometry .. string.format(" STILL PICKABLE can=%s interact=%s stuck=%s plant=%s limbo=%s",
                        tostring(pickable.canbepicked), tostring(pickable.caninteractwith), tostring(pickable.stuck),
                        tostring(target:HasTag("plant")), tostring(target:IsInLimbo()))
                end
                emit(self, "perform", act(ba), "->", (result and "OK" or ("FAIL " .. tostring(ba.reason))) .. geometry)
            end
        end)
        return result
    end
end)

dbg.hook(EntityScript, "ClearBufferedAction", "trace.ClearBufferedAction", function(orig)
    return function(self, ...)
        if self.bufferedaction ~= nil and is_traced(self) then
            safe(function() emit(self, "clear", act(self.bufferedaction), "sg=" .. sg_name(self)) end)
        end
        return orig(self, ...)
    end
end)

local TAGS = { "busy", "doing", "working", "moving", "idle", "attack" }
dbg.hook(StateGraphInstance, "GoToState", "trace.GoToState", function(orig)
    return function(self, statename, ...)
        if not T.sg or not is_traced(self.inst) then return orig(self, statename, ...) end
        local from = self.currentstate ~= nil and self.currentstate.name or "-"
        local result = orig(self, statename, ...)
        safe(function()
            local tags = {}
            for _, tag in ipairs(TAGS) do
                if self:HasStateTag(tag) then tags[#tags + 1] = tag end
            end
            emit(self.inst, "sg", from, "->", tostring(statename), "[" .. table.concat(tags, ",") .. "]")
        end)
        return result
    end
end)

--------------------------------------------------------------------------
-- The result flag: when the server raised it, and when the client saw it.
-- (player_classified.isperformactionsuccess goes dirty once per performed or
-- failed action.) The two lines of one flag lie a link's delay apart; when
-- the downlink is behind, they show by how much the client's picture of the
-- world is old (dbg/scenario.py, view_age).
dbg.flags = dbg.flags or { hooked = setmetatable({}, { __mode = "k" }), count = 0 }
function dbg.flags.raised(player, ok)
    safe(function()
        if not is_traced(player) then return end
        dbg.flags.count = dbg.flags.count + 1
        emit(player, "flag", ok and "ok" or "failed")
    end)
end
function dbg.flags.seen(classified)
    safe(function()
        local player = rawget(_G, "ThePlayer")
        if player == nil or player.player_classified ~= classified then return end
        dbg.flags.count = dbg.flags.count + 1
        emit(player, "flag seen", classified.isperformactionsuccess:value() and "ok" or "failed")
    end)
end
dbg.tickers["trace.flags"] = function()
    local hooked = dbg.flags.hooked
    if SERVER then
        for _, player in ipairs(AllPlayers) do
            if not hooked[player] then
                hooked[player] = true
                -- (through dbg: a reloaded prelude replaces what they do)
                player:ListenForEvent("performaction", function(inst) dbg.flags.raised(inst, true) end)
                player:ListenForEvent("actionfailed", function(inst) dbg.flags.raised(inst, false) end)
            end
        end
    else
        local player = rawget(_G, "ThePlayer")
        local classified = player ~= nil and player.player_classified or nil
        if classified ~= nil and not hooked[classified] then
            hooked[classified] = true
            classified:ListenForEvent("isperformactionsuccessdirty", function(inst) dbg.flags.seen(inst) end)
        end
    end
end

function dbg.untrace()
    for id in pairs(dbg.hooks) do
        if string.sub(id, 1, 6) == "trace." then dbg.unhook(id) end
    end
    return true
end

return "trace installed"
