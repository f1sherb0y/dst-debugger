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
    dbg.virtual_mouse = nil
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

-- A mouse for scenarios: where it points in the world, and what it is over.
-- While input is isolated and a point is set, the game's own questions about
-- the mouse (Input:GetWorldPosition and its kin) are answered from here, so a
-- press sent with dbg.press goes where a player's click at that spot would:
-- through the game's action picker, placers and every mod hooked into them.
-- (What reads the window's mouse directly, TheSim:GetPosition, still sees the
-- real one.) dbg.point() takes it away again; so does dbg.isolate_input.
function dbg.point(x, z, id)
    if x == nil then
        dbg.virtual_mouse = nil
        return false
    end
    dbg.virtual_mouse = { x = x, z = z, id = id }
    return true
end
local function pointed()
    return isolated() and dbg.virtual_mouse or nil
end
local function pointed_entity(mouse)
    local ent = mouse.id ~= nil and dbg.by_id(mouse.id) or nil
    return ent ~= nil and ent:IsValid() and ent or nil
end
dbg.hook(Input, "GetWorldPosition", "point.GetWorldPosition", function(orig)
    return function(self, ...)
        local mouse = pointed()
        if mouse ~= nil then return Vector3(mouse.x, 0, mouse.z) end
        return orig(self, ...)
    end
end)
dbg.hook(Input, "GetWorldXZWithHeight", "point.GetWorldXZWithHeight", function(orig)
    return function(self, ...)
        local mouse = pointed()
        if mouse ~= nil then return mouse.x, mouse.z end
        return orig(self, ...)
    end
end)
dbg.hook(Input, "GetScreenPosition", "point.GetScreenPosition", function(orig)
    return function(self, ...)
        local mouse = pointed()
        if mouse ~= nil then
            local x, y = TheSim:GetScreenPos(mouse.x, 0, mouse.z)
            return Vector3(x, y, 0)
        end
        return orig(self, ...)
    end
end)
dbg.hook(Input, "GetWorldEntityUnderMouse", "point.GetWorldEntityUnderMouse", function(orig)
    return function(self, ...)
        local mouse = pointed()
        if mouse ~= nil then return pointed_entity(mouse) end
        return orig(self, ...)
    end
end)
dbg.hook(Input, "GetHUDEntityUnderMouse", "point.GetHUDEntityUnderMouse", function(orig)
    return function(self, ...)
        if pointed() ~= nil then return nil end
        return orig(self, ...)
    end
end)
dbg.hook(Input, "GetAllEntitiesUnderMouse", "point.GetAllEntitiesUnderMouse", function(orig)
    return function(self, ...)
        local mouse = pointed()
        if mouse ~= nil then return { pointed_entity(mouse) } end
        return orig(self, ...)
    end
end)

-- A control pressed (down = true) or let go, the way the game hears it from
-- the keyboard and the mouse: Input:OnControl, which hands it to the screens,
-- the HUD, the player's controller and whatever a mod has put in between.
-- While isolated the control also reads as held until it is let go.
function dbg.press(control, down)
    down = down ~= false
    if isolated() then dbg.virtual_input[control] = down or nil end
    TheInput:OnControl(control, down, down and 1 or 0)
    return true
end

-- A click of a control: pressed, and let go two frames later, timed inside
-- the game. Resolves on the frame the final release completes so callers
-- need not sleep blindly after calling it.
function dbg.click(control, count, gap)
    count, gap = count or 1, gap or 0.15
    return dbg.defer(function(resolve)
        if count <= 0 then
            resolve(true, true)
            return
        end
        for i = 1, count do
            local at = (i - 1) * gap
            local is_last = (i == count)
            if at <= 0 then
                dbg.press(control, true)
            else
                TheGlobalInstance:DoTaskInTime(at, function() dbg.press(control, true) end)
            end
            TheGlobalInstance:DoTaskInTime(at + 2 * FRAMES, function()
                dbg.press(control, false)
                if is_last then resolve(true, true) end
            end)
        end
    end)
end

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
        state.cave = world ~= nil and world:HasTag("cave") or nil
        if state.mastersim then
            -- hosting: this instance is the server as well (see dbg.host_world)
            state.players = AllPlayers ~= nil and #AllPlayers or 0
            state.paused = TheNet:IsServerPaused()
        end
    elseif world ~= nil then
        state.phase = state.screen == "LobbyScreen" and "lobby" or "loading"
    elseif not IsInFrontEnd() then
        -- on the way into a world this client hosts: the Lua state that
        -- generates or loads it has no world yet and is not the menu either
        state.phase = "loading"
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

-- (Changing shard through the rig's relay is the kernel's: dbg.relay, kernel.lua.)
-- A hook left by an earlier prelude is taken out again.
if dbg.real_migrate ~= nil and dbg.migrate_hook == nil then
    MigrateToServer = dbg.real_migrate
    dbg.real_migrate = nil
end

-- A light of the rig's own over a place (the arena in the caves, where it is
-- always dark): seen by this client only, like the one the server makes for
-- itself (prelude_server.lua, dbg.light). One at a time; nil takes it away.
function dbg.light(x, z, radius)
    if dbg.light_entity ~= nil and dbg.light_entity:IsValid() then dbg.light_entity:Remove() end
    dbg.light_entity = nil
    if x == nil then return true end
    dbg.light_entity = dbg.make_light(x, z, radius)
    return true
end

-- Host a world of the client's own, without caves: the client is then the
-- server too. The world is the save slot whose server name is `name`; when
-- there is none, a new one is made with the game's defaults in the next free
-- slot. It goes through the game's own "Host Game" screen, so whatever that
-- screen does for a player is done here. No other slot is touched.
--
-- What it must never do is take a player's world for an empty slot. The save
-- index knows the slots only in the menu's own Lua state (ShardSaveIndex:Load):
-- in the state that generates a world it is empty, every slot looks free
-- there, and "a new world in the first free slot" then rewrites the settings
-- of slot 1. That happened once. So: only from the main menu, only with a
-- valid index, and a slot counts as free when the game's own list of save
-- folders, asked for at this moment, does not have it.
-- `dry`: only say which slot it would be (slot, new or not), touch nothing.
-- `caves`: a world with caves. The game then starts two servers of its own
-- (the forest's and the caves') and this client joins them as any player
-- would: it is a client there, not the server. Such a world has a name of its
-- own (the daemon's), so the world without caves is never mistaken for it.
local HOST_RECORD = "dst_debugger_host_slots"     -- "<slot>=<name>" a line: the worlds made here
function dbg.host_world(name, dry, caves)
    caves = caves and true or false
    if InGamePlay() or rawget(_G, "TheWorld") ~= nil then return false, "already in a world" end
    if not IsInFrontEnd() then return false, "not in the menu (a world is being loaded)" end
    local at_menu = false
    for _, screen in ipairs(TheFrontEnd.screenstack) do
        if screen.name == "MultiplayerMainScreen" then at_menu = true end
    end
    if not at_menu then return false, "the main menu is not up yet" end
    -- A world is being started already: the screens that do it are up, or the
    -- game's "launching server" popup. With caves the client waits on the menu
    -- under that popup for half a minute while the game's two servers start,
    -- and to an automation that is "still on the menu". Asked again there, this
    -- function made another new world every time and the game stopped the
    -- servers of the one before: 37 worlds in a quarter of an hour, once.
    for _, screen in ipairs(TheFrontEnd.screenstack) do
        if screen.name == "ServerCreationScreen" or screen.name == "ServerSlotScreen"
          or screen.name == "PlaystyleSelectScreen" or screen.name == "LaunchingServerPopup" then
            return false, "a world is being started already (" .. screen.name .. ")"
        end
    end
    if TheNet.GetChildProcessStatus ~= nil and TheNet:GetChildProcessStatus() ~= 0 then
        return false, "child server process is still running"
    end
    local index = rawget(_G, "ShardSaveGameIndex")
    if index == nil or index.invalid then return false, "the save index is not loaded" end
    local folders = TheSim:GetSaveFiles()
    if type(folders) ~= "table" then return false, "the game did not list its save folders" end
    -- Refresh ShardSaveGameIndex's cached slot map from live disk folders so a
    -- slot deleted while at the menu cannot masquerade as an existing world.
    index.slots = folders
    if type(index.slot_cache) == "table" then
        for k in pairs(index.slot_cache) do
            if folders[k] == nil then index.slot_cache[k] = nil end
        end
    end
    if not Profile:SawNewHostPicker() then
        -- the game asks a first-time host how they mean to play, and remembers
        -- the answer in the player's profile: that is theirs to give
        return false, "this player has never hosted a world: host one by hand once"
    end
    local cloud_offset = rawget(_G, "CLOUD_SAVES_SAVE_OFFSET") or 100000
    local matches = {}
    for _, candidate in ipairs(index:GetValidSlots()) do
        if type(candidate) == "number" and candidate <= cloud_offset then
            local data = index:GetSlotServerData(candidate)
            if data ~= nil and data.name == name then matches[#matches + 1] = candidate end
        end
    end
    if #matches > 1 then
        return false, "multiple save slots are named " .. tostring(name)
    end
    local slot, made = matches[1], false
    local record = ""
    if slot == nil then
        -- Never a second world of this name. A slot this function made for it
        -- before and that the game does not list (its world was never
        -- finished) is a folder for a person to look at, not a reason to make
        -- another.
        TheSim:GetPersistentString(HOST_RECORD, function(ok, text) if ok and text then record = text end end)
        for line in string.gmatch(record, "[^\n]+") do
            local number, made_for = string.match(line, "^(%d+)=(.*)$")
            local num = tonumber(number)
            if made_for == name and num ~= nil and folders[num] ~= nil and index:IsSlotEmpty(num) then
                return false, "slot " .. number .. " was made for this name before and is not a world the game lists"
            end
        end
        local failed = index.failed_slot_conversions or {}
        slot, made = 1, true
        while folders[slot] ~= nil or index.slots[slot] ~= nil or failed[slot] ~= nil do
            slot = slot + 1
        end
        if not index:IsSlotEmpty(slot) then return false, "slot " .. slot .. " is not empty after all" end
    elseif (index:IsSlotMultiLevel(slot) and true or false) ~= caves then
        return false, "the slot named " .. tostring(name) .. (caves and " has no caves" or " has caves: its server is not this client")
    end
    if dry then return true, slot, made end
    -- the way a player gets there: the list of worlds, then "Host Game" for
    -- one of them (the second screen asks the first about the slot)
    local ServerSlotScreen = require("screens/redux/serverslotscreen")
    local ServerCreationScreen = require("screens/redux/servercreationscreen")
    local worlds = ServerSlotScreen(TheFrontEnd:GetActiveScreen())
    -- On a 0-save profile ServerSlotScreen:OnBecomeActive synchronously pushes
    -- PlaystyleSelectScreen; bypass that redirect during automated hosting.
    local orig_become_active = worlds.OnBecomeActive
    worlds.OnBecomeActive = function(self, ...)
        if IsTableEmpty(index:GetValidSlots()) then
            ServerSlotScreen._base.OnBecomeActive(self, ...)
            return
        end
        return orig_become_active(self, ...)
    end
    TheFrontEnd:PushScreen(worlds)
    local screen = ServerCreationScreen(worlds, slot)
    if made then
        -- Disable server mods AFTER ServerCreationScreen constructs ModsTab
        -- (which calls KnownModIndex:CacheSaveData()), so the player's own
        -- saved server-mod toggles are preserved.
        for _, modname in ipairs(ModManager:GetEnabledServerModNames()) do
            KnownModIndex:Disable(modname)
        end
        screen:OnNewGamePresetPicked("SURVIVAL_TOGETHER")
        -- caves or none as asked, whatever the player's own worlds start with
        for tab_index = 2, #screen.world_tabs do
            if caves and tab_index == 2 then
                screen:SetSecondaryLevel(true)      -- what the "Add Caves" button does
            else
                screen.world_tabs[tab_index]:RemoveMultiLevel()
            end
        end
    end
    TheFrontEnd:PushScreen(screen)
    local tab = screen.server_settings_tab
    if made then
        tab.server_name.textbox:SetString(name)
        tab.privacy_type.buttons:SetSelected(PRIVACY_TYPE.LOCAL)
        tab.max_players.spinner:SetSelected(1)
    end
    dbg.log("[dst-debugger] hosting slot " .. tostring(slot) .. (made and " (new world)" or "") .. (caves and ", with caves" or ""))
    -- the three warnings (offline, mods switched off, mods out of date) are
    -- for a player to read; the rig has nobody to read them
    screen:Create(true, true, true)
    local top = TheFrontEnd:GetActiveScreen()
    if made and (top == nil or top.name ~= "PopupDialogScreen") then
        TheSim:SetPersistentString(HOST_RECORD, record .. tostring(slot) .. "=" .. name .. "\n", false)
    end
    return true, slot, made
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
local DANGEROUS_DIALOG = { "delete", "erase", "overwrite", "reset", "rollback", "regenerate", "删除", "重置", "覆盖", "回档" }
local SAFE_DIALOG = { "mod", "offline", "connect", "server", "disconnect", "timeout", "account", "login", "version", "warning", "模组", "离线", "连接", "服务器", "警告" }

function dbg.dismiss(index, safe_only)
    local screen = TheFrontEnd:GetActiveScreen()
    local menu = screen ~= nil and screen.dialog ~= nil and screen.dialog.actions or nil
    local button = menu ~= nil and menu.items ~= nil and menu.items[index or 1] or nil
    local clickable = 0
    if menu ~= nil and menu.items ~= nil then
        for i = 1, #menu.items do
            if menu.items[i].onclick ~= nil then clickable = clickable + 1 end
        end
    end
    if index == nil and menu ~= nil and menu.items ~= nil then
        button = nil
        for i = 1, #menu.items do
            if menu.items[i].onclick ~= nil then button = menu.items[i] break end
        end
    end
    if button == nil or button.onclick == nil then return false, "no dialog with buttons on top" end
    local ui = dbg.ui()
    local joined = table.concat(ui.texts or {}, " | ")
    if safe_only then
        local lower = string.lower(joined)
        for _, word in ipairs(DANGEROUS_DIALOG) do
            if string.find(lower, word, 1, true) then
                return false, "refused to auto-dismiss dialog: " .. joined
            end
        end
        if clickable > 1 then
            local matched = false
            for _, word in ipairs(SAFE_DIALOG) do
                if string.find(lower, word, 1, true) then matched = true break end
            end
            if not matched then
                return false, "refused to auto-dismiss unknown multi-button dialog: " .. joined
            end
        end
    end
    button.onclick()
    return true, joined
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

function dbg.stop_watches()
    if dbg._light_watch ~= nil then
        if dbg._light_watch.task ~= nil then dbg._light_watch.task:Cancel() end
        dbg._light_watch = nil
    end
    if dbg._anim_watch ~= nil then
        if dbg._anim_watch.task ~= nil then dbg._anim_watch.task:Cancel() end
        dbg._anim_watch = nil
    end
    return true
end

function dbg.light_watch(ids, tag, loot, radius)
    if dbg._light_watch ~= nil and dbg._light_watch.task ~= nil then dbg._light_watch.task:Cancel() end
    local wanted = {}
    for _, prefab in ipairs(loot or {}) do wanted[prefab] = true end
    local active_ids, seen_id = {}, {}
    for _, id in ipairs(ids or {}) do active_ids[#active_ids + 1] = id end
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
        if ThePlayer == nil or not ThePlayer:IsValid() then
            if watch.task ~= nil then watch.task:Cancel() end
            return
        end
        local now = GetTime()
        watch.samples = watch.samples + 1
        for i = #active_ids, 1, -1 do
            local id = active_ids[i]
            local ent = dbg.by_id(id)
            if ent ~= nil then
                seen_id[id] = true
                local lit, todo = dbg.lit(ent), ent:HasTag(tag)
                if lit and not seen[ent] then
                    seen[ent] = true
                    watch.targets_lit = watch.targets_lit + 1
                end
                note(ent, lit ~= todo, todo and "todo_dark" or "done_lit", now)
            elseif seen_id[id] then
                -- Network IDs are never reused: once a watched target vanishes, stop scanning Ents for it.
                table.remove(active_ids, i)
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
    dbg._light_watch = watch
    return true
end

function dbg.light_report()
    local watch = dbg._light_watch
    if watch == nil then return nil end
    if watch.task ~= nil then watch.task:Cancel() end
    dbg._light_watch = nil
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
function dbg.anim_watch(name)
    if dbg._anim_watch ~= nil and dbg._anim_watch.task ~= nil then dbg._anim_watch.task:Cancel() end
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
    dbg._anim_watch = watch
    return true
end

function dbg.anim_report()
    local watch = dbg._anim_watch
    if watch == nil then return nil end
    if watch.task ~= nil then watch.task:Cancel() end
    dbg._anim_watch = nil
    return { starts = watch.starts, frames = watch.frames }
end

function dbg.ping()
    return TheNet:GetPing(), TheNet:GetAveragePing()
end

return "client prelude ok"
