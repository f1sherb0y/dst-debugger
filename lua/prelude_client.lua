-- Game-client helpers. Idempotent (see prelude_common.lua).
local dbg = dbg

-- Stuck modifiers. Alt+Tab away from the game and Proton keeps reporting Alt
-- as held: the key-up went to the window switcher. The game then sees
-- CONTROL_FORCE_INSPECT pressed on every poll and every click resolves to
-- LOOKAT. TheInputProxy:FlushInput() does not help (the state is read again on
-- the next frame); it lasts until the focused game sees Alt pressed and
-- released. The stuck state has a signature, though: the control is down while
-- the game's own key events say every modifier key is up. While that holds the
-- rig makes the game ignore the control. (dbg.ignore_stuck = false turns this
-- off, e.g. when those controls are mapped to non-modifier keys.)
if dbg.ignore_stuck == nil then dbg.ignore_stuck = true end
dbg.tickers["autorelease"] = nil
local MODIFIERS = { "FORCE_INSPECT", "FORCE_ATTACK", "FORCE_STACK", "FORCE_TRADE" }
local MODIFIER_KEYS = { "KEY_ALT", "KEY_LALT", "KEY_RALT", "KEY_CTRL", "KEY_LCTRL", "KEY_RCTRL",
    "KEY_SHIFT", "KEY_LSHIFT", "KEY_RSHIFT" }
local MODIFIER_CONTROL = {}
for _, name in ipairs(MODIFIERS) do
    local control = rawget(_G, "CONTROL_" .. name)
    if control ~= nil then MODIFIER_CONTROL[control] = name end
end
local function modifier_key_down()
    for _, name in ipairs(MODIFIER_KEYS) do
        local key = rawget(_G, name)
        if key ~= nil and TheSim:IsKeyDown(key) then return true end
    end
    return false
end

-- The modifier controls that are stuck right now.
function dbg.stuck()
    local stuck = {}
    if not modifier_key_down() then
        for control, name in pairs(MODIFIER_CONTROL) do
            if TheSim:GetDigitalControl(control) then stuck[#stuck + 1] = name end
        end
    end
    table.sort(stuck)
    return stuck
end

-- Scenarios must not depend on what the keyboard is doing. While isolated, the
-- game sees no key or control as pressed except those in dbg.virtual_input
-- (dbg.virtual_input[CONTROL_FORCE_ATTACK] = true). Expires by itself, so a
-- runner that dies cannot leave the game deaf.
dbg.virtual_input = dbg.virtual_input or {}
function dbg.isolate_input(seconds)
    dbg.input_isolated_until = seconds and seconds > 0 and os.time() + seconds or nil
    dbg.virtual_input = {}
    return dbg.input_isolated_until ~= nil
end
local function isolated()
    local deadline = dbg.input_isolated_until
    if deadline == nil then return false end
    if os.time() < deadline then return true end
    dbg.input_isolated_until = nil
    return false
end
dbg.hook(Input, "IsControlPressed", "isolate.IsControlPressed", function(orig)
    return function(self, control, ...)
        if isolated() then return dbg.virtual_input[control] == true end
        local pressed = orig(self, control, ...)
        if pressed and dbg.ignore_stuck and MODIFIER_CONTROL[control] ~= nil and not modifier_key_down() then
            return false
        end
        return pressed
    end
end)
dbg.hook(Input, "IsKeyDown", "isolate.IsKeyDown", function(orig)
    return function(self, key, ...)
        if isolated() then return dbg.virtual_input[key] == true end
        return orig(self, key, ...)
    end
end)

function dbg.state()
    local world = rawget(_G, "TheWorld")
    local player = rawget(_G, "ThePlayer")
    local state = { screen = dbg.screen() }
    local stuck = dbg.stuck()
    if #stuck > 0 then state.stuck = table.concat(stuck, ",") .. (dbg.ignore_stuck and "(ignored)" or "") end
    if isolated() then state.input = "isolated" end
    if player ~= nil then
        state.phase = "world"
        state.predict = player.components.locomotor ~= nil
        state.mastersim = world ~= nil and world.ismastersim or false
        state.prefab = player.prefab
        state.session = TheNet:GetSessionIdentifier()
        state.userid = TheNet:GetUserID()
    elseif world ~= nil then
        state.phase = state.screen == "LobbyScreen" and "lobby" or "loading"
    else
        state.phase = "frontend"
    end
    return state
end

-- What the player is looking at, as text: the screen stack plus every visible
-- string of the top screen (dialogs, buttons).
function dbg.ui()
    local fe = rawget(_G, "TheFrontEnd")
    if fe == nil then return { screens = {} } end
    local screens, texts = {}, {}
    for _, screen in ipairs(fe.screenstack) do screens[#screens + 1] = screen.name end
    local top = fe:GetActiveScreen()
    local function walk(widget, depth)
        if depth > 14 or #texts >= 40 or not widget.shown then return end
        if widget.GetString ~= nil and widget.string ~= nil then
            local text = widget:GetString()
            if text ~= nil and #text > 0 then texts[#texts + 1] = text end
        end
        for child in pairs(widget.children or {}) do walk(child, depth + 1) end
    end
    if top ~= nil and top.name ~= "HUD" then walk(top, 0) end
    return { screens = screens, texts = texts, phase = dbg.state().phase }
end

function dbg.mod(modname)
    for _, mod in ipairs(ModManager.mods) do
        if mod.modname == modname then return mod end
    end
    return nil
end

-- Run Lua inside a mod's environment (its modmain globals are visible).
function dbg.modeval(modname, code)
    local env = dbg.mod(modname)
    if env == nil then error("mod is not loaded: " .. tostring(modname), 0) end
    local fn, err = loadstring(code, "=modeval")
    if fn == nil then error(err, 0) end
    setfenv(fn, env)
    return fn()
end

-- A line of text over the player's head, visible only locally.
function dbg.toast(text)
    local player = rawget(_G, "ThePlayer")
    if player == nil or player.components.talker == nil then return false end
    player.components.talker:Say(text, 3, true, true, true)
    return true
end

function dbg.connect(ip, port)
    if InGamePlay() then return false, "already in a world" end
    return c_connect(ip, port)
end

function dbg.leave()
    if not InGamePlay() and rawget(_G, "TheWorld") == nil then return "not in a world" end
    DoRestart(false)
    return "leaving"
end

-- Press a button of the dialog on top (the first one unless `index` is given),
-- e.g. the OK of "connection failed". Returns the dialog's text. "The first"
-- is the first that is a button: the warning that a server runs mods
-- (networking.lua) has its "do not show again" checkbox first and "Continue"
-- second; pressing "Continue" leaves the player's choice to be warned as it is.
function dbg.dismiss(index)
    local screen = TheFrontEnd:GetActiveScreen()
    local menu = screen ~= nil and screen.dialog ~= nil and screen.dialog.actions or nil
    local button = menu ~= nil and menu.items ~= nil and menu.items[index or 1] or nil
    if index == nil and menu ~= nil and menu.items ~= nil then
        button = nil
        for i = 1, #menu.items do
            if menu.items[i].onclick ~= nil then button = menu.items[i] break end
        end
    end
    if button == nil or button.onclick == nil then return false, "no dialog with buttons on top" end
    local ui = dbg.ui()
    button.onclick()
    return true, table.concat(ui.texts or {}, " | ")
end

function dbg.autospawn(character)
    local screen = TheFrontEnd:GetActiveScreen()
    if screen == nil or screen.name ~= "LobbyScreen" or screen.cb == nil then
        return false, "no lobby screen"
    end
    screen.cb(character)
    return true
end

--------------------------------------------------------------------------
-- Scenario helpers

-- Scenario waits call this every frame, and a search of all entities per
-- call cost the game most of its frame rate: what was found is remembered,
-- and a miss is not searched again for a tenth of a second. (An entity that
-- leaves this client's view and comes back is a new one with the same id, so
-- nothing is remembered as gone here.)
local by_id_found, by_id_missed = {}, {}
function dbg.by_id(network_id)
    local ent = by_id_found[network_id]
    if ent ~= nil then
        if ent:IsValid() then return ent end
        by_id_found[network_id] = nil
    end
    local now = GetTime()
    local missed = by_id_missed[network_id]
    if missed ~= nil and now - missed < 0.1 and now >= missed then return nil end
    for _, candidate in pairs(Ents) do
        if candidate.Network ~= nil and candidate.Network:GetNetworkID() == network_id then
            by_id_found[network_id] = candidate
            by_id_missed[network_id] = nil
            return candidate
        end
    end
    by_id_missed[network_id] = now
    return nil
end

-- Entities of a prefab near the player, as the client sees them.
function dbg.near(prefab, radius)
    local x, _, z = ThePlayer.Transform:GetWorldPosition()
    local out = {}
    for _, ent in ipairs(TheSim:FindEntities(x, 0, z, radius or 20, nil, { "INLIMBO" })) do
        if prefab == nil or ent.prefab == prefab then out[#out + 1] = ent end
    end
    return out
end

-- Lag compensation (movement prediction) on or off, for this session only.
function dbg.predict(enabled)
    ThePlayer:EnableMovementPrediction(enabled and true or false)
    return ThePlayer.components.locomotor ~= nil
end

-- A message to the server that any player may send (the remote console is for
-- admins only): an ordinary RPC with a marked string where that RPC takes no
-- arguments. The server's prelude takes it out as it arrives and logs it, so
-- "probe send x" here and "probe recv x" there are one trip apart on the
-- timeline.
function dbg.probe(text)
    dbg.log("probe send " .. tostring(text))
    SendRPCToServer(RPC.ClearActionHold, dbg.PROBE_MARK .. tostring(text))
end

-- Drop what the character is on its way to. A walk towards something it
-- cannot reach goes on for ever, on this client and, tick by tick, on the server.
function dbg.stand_still()
    local player = ThePlayer
    if player == nil then return false end
    player:ClearBufferedAction()
    local locomotor = player.components.locomotor
    if locomotor ~= nil then
        locomotor:Stop()
        locomotor:Clear()
    end
    return true
end

-- What a mod has lit, watched frame by frame (a mod that queues work lights
-- what is still to be done). `ids` are targets and `tag` the tag a target
-- carries while its work is still to be done; `loot` is a list of prefabs
-- which, lying loose within `radius` of the character, are to be fetched.
-- dbg.light_report() answers, in seconds: the longest a target that was done
-- stayed lit, the longest one still to do was dark, the longest a piece of
-- loot lay dark, and how many targets and pieces were seen lit at all.
-- "Lit" is the highlight component's added colour (SetAddColour), not the
-- game's own highlight of what is under the mouse.
function dbg.lit(ent)
    local highlight = ent ~= nil and ent.components ~= nil and ent.components.highlight or nil
    return highlight ~= nil and highlight.highlit == true
        and (highlight.base_add_colour_red or 0) + (highlight.base_add_colour_green or 0)
            + (highlight.base_add_colour_blue or 0) > 0
end

local light_watch
function dbg.light_watch(ids, tag, loot, radius)
    if light_watch ~= nil then light_watch.task:Cancel() end
    local wanted = {}
    for _, prefab in ipairs(loot or {}) do wanted[prefab] = true end
    local watch = { done_lit = 0, todo_dark = 0, loot_dark = 0, targets_lit = 0, loot_lit = 0, samples = 0 }
    local since, seen = setmetatable({}, { __mode = "k" }), setmetatable({}, { __mode = "k" })
    local function note(ent, wrong, field, now)
        if not wrong then
            since[ent] = nil
            return
        end
        since[ent] = since[ent] or now
        if now - since[ent] > watch[field] then watch[field] = now - since[ent] end
    end
    watch.task = ThePlayer:DoPeriodicTask(0, function()
        local now = GetTime()
        watch.samples = watch.samples + 1
        for _, id in ipairs(ids) do
            local ent = dbg.by_id(id)
            if ent ~= nil then
                local lit, todo = dbg.lit(ent), ent:HasTag(tag)
                if lit and not seen[ent] then
                    seen[ent] = true
                    watch.targets_lit = watch.targets_lit + 1
                end
                note(ent, lit ~= todo, todo and "todo_dark" or "done_lit", now)
            end
        end
        if next(wanted) ~= nil then
            local x, _, z = ThePlayer.Transform:GetWorldPosition()
            for _, ent in ipairs(TheSim:FindEntities(x, 0, z, radius or 12, { "_inventoryitem" }, { "INLIMBO" })) do
                if wanted[ent.prefab] then
                    local lit = dbg.lit(ent)
                    if lit and not seen[ent] then
                        seen[ent] = true
                        watch.loot_lit = watch.loot_lit + 1
                    end
                    note(ent, not lit, "loot_dark", now)
                end
            end
        end
    end)
    light_watch = watch
    return true
end

function dbg.light_report()
    local watch = light_watch
    if watch == nil then return nil end
    watch.task:Cancel()
    light_watch = nil
    return { done_lit = watch.done_lit, todo_dark = watch.todo_dark, loot_dark = watch.loot_dark,
        targets_lit = watch.targets_lit, loot_lit = watch.loot_lit, samples = watch.samples }
end

-- How many things within `radius` of the character are lit.
function dbg.lit_count(radius)
    local n = 0
    for _, ent in ipairs(dbg.near(nil, radius or 30)) do
        if dbg.lit(ent) then n = n + 1 end
    end
    return n
end

-- How often the character is seen to start an animation (the pick-up crouch:
-- "pickup"): counted frame by frame from what this client draws, whoever
-- plays it (the server's state, replicated, or this client's own preview with
-- Lag Compensation on). A start is the animation showing after another one,
-- or its time jumping back to the beginning. Every start is logged, so the
-- timeline shows it among the clicks and the server's performs.
local anim_watch
function dbg.anim_watch(name)
    if anim_watch ~= nil then anim_watch.task:Cancel() end
    local watch = { starts = 0, frames = 0, showing = false, time = 0 }
    watch.task = ThePlayer:DoPeriodicTask(0, function(inst)
        local showing = inst.AnimState:IsCurrentAnimation(name)
        local time = showing and inst.AnimState:GetCurrentAnimationTime() or 0
        if showing then
            watch.frames = watch.frames + 1
            if not watch.showing or time + 0.001 < watch.time then
                watch.starts = watch.starts + 1
                dbg.log("anim " .. name .. " start " .. watch.starts)
            end
        end
        watch.showing, watch.time = showing, time
    end)
    anim_watch = watch
    return true
end

function dbg.anim_report()
    local watch = anim_watch
    if watch == nil then return nil end
    watch.task:Cancel()
    anim_watch = nil
    return { starts = watch.starts, frames = watch.frames }
end

function dbg.ping()
    return TheNet:GetPing(), TheNet:GetAveragePing()
end

return "client prelude ok"
