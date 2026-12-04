-- Dedicated-server helpers. Idempotent (see prelude_common.lua).
local dbg = dbg

function dbg.state()
    local world = rawget(_G, "TheWorld")
    local state = {
        phase = world ~= nil and "world" or "loading",
        players = AllPlayers ~= nil and #AllPlayers or 0,
        paused = TheNet:IsServerPaused(),
        session = world ~= nil and TheNet:GetSessionIdentifier() or nil,
    }
    if world ~= nil and world.state ~= nil then
        state.day = world.state.cycles
        state.season = world.state.season
    end
    return state
end

--------------------------------------------------------------------------
-- Scenario helpers. Positions are offsets (dx, dz) from the player.

local function player_pos()
    local player = dbg.player()
    if player == nil then error("no player on the server", 0) end
    local x, _, z = player.Transform:GetWorldPosition()
    return player, x, z
end

-- The guard (once a second, from the keeper): whatever is out to get a player
-- is removed, and so are the skeletons of earlier deaths. A character that
-- stands at a shore for a five-minute scenario is otherwise killed by the
-- hound wave or the shadow creature that the game sends in that time, again
-- and again, and each death empties its pack in the middle of a measurement.
-- The game's rules are not changed (the wave still comes when the game says
-- so); what arrives is taken away, as the arena does at the start of a run.
local GUARD_RADIUS = 45
-- Prefabs the guard leaves alone: what a scenario itself put there to work on
-- (a spider den counts as hostile). A scenario sets and empties this.
dbg.guard_spare = dbg.guard_spare or {}
function dbg.guard(player)
    if player == nil or not player:IsValid() then return 0 end
    local x, _, z = player.Transform:GetWorldPosition()
    local removed = 0
    for _, ent in ipairs(TheSim:FindEntities(x, 0, z, GUARD_RADIUS, nil, { "player", "INLIMBO" },
                                             { "_combat", "playerskeleton" })) do
        local combat = ent.components.combat
        local target = combat ~= nil and combat.target or nil
        if ent:IsValid() and not dbg.guard_spare[ent.prefab]
          and (ent:HasTag("hostile") or ent.prefab == "skeleton_player"
               or target ~= nil and target:HasTag("player")) then
            -- said in the log: a scenario whose own creatures vanish finds the reason there
            print(string.format("[dst-debugger] guard: removed %s (%s), %.0f from %s, %.1f s old", dbg.desc(ent),
                ent:HasTag("hostile") and "hostile" or target ~= nil and "after " .. dbg.desc(target) or "skeleton",
                math.sqrt(ent:GetDistanceSqToPoint(x, 0, z)), dbg.desc(player), ent:GetTimeAlive()))
            ent:Remove()
            removed = removed + 1
        end
    end
    return removed
end

-- What a bird gives a newcomer is taken away again. A bird that lands near
-- players who all joined less than three days ago drops, one time in four,
-- flint, twigs or cut grass instead of seeds (prefabs/birds.lua,
-- SpawnPrefabChooser: "the item drop is for drop-in players"). The rig's
-- characters are such newcomers again and again in a world that is sixty days
-- old (age 1 when it was looked at, 2026-11-28). That day three runs in some
-- six hundred found one piece on the ground that nothing in the scenario had
-- dropped, each of a kind from that list: `medley` a flint with every count
-- in the pack right, `feedbeef` a cut grass, `chainmod` one piece of its
-- loot (twigs are among it). No bird was seen doing it: the rule and the
-- kinds are what speaks for it, and from now on the log says when it
-- happens. The bird's rule is left as it is: it lands, it drops; the piece
-- is removed where it falls. Seeds stay, as for every player.
local MERCY = { flint = true, twigs = true, cutgrass = true }
local PeriodicSpawner = require("components/periodicspawner")
dbg.periodic_try = dbg.periodic_try or PeriodicSpawner.TrySpawn
function PeriodicSpawner:TrySpawn(...)
    if not self.inst:HasTag("bird") then return dbg.periodic_try(self, ...) end
    local own, dropped = self.onspawn, nil
    self.onspawn = function(inst, ent)
        dropped = ent
        if own ~= nil then own(inst, ent) end
    end
    local ok, first, second = pcall(dbg.periodic_try, self, ...)
    self.onspawn = own
    if not ok then error(first, 0) end
    if dropped ~= nil and dropped:IsValid() and MERCY[dropped.prefab] then
        print(string.format("[dst-debugger] bird: removed the %s a %s dropped for a newcomer", dropped.prefab,
            tostring(self.inst.prefab)))
        dropped:Remove()
    end
    return first, second
end

-- Things a scenario must never delete.
local KEEP_PREFABS = { multiplayer_portal = true, multiplayer_portal_moonrock = true, world = true, forest = true }
local KEEP_TAGS = { "player", "INLIMBO", "CLASSIFIED" }

-- Remove every entity within `radius` of the player (not the player, not what
-- it carries, not the spawn portal). Returns how many were removed.
function dbg.clear(radius)
    local player, x, z = player_pos()
    local removed = 0
    for _, ent in ipairs(TheSim:FindEntities(x, 0, z, radius or 20, nil, KEEP_TAGS)) do
        if ent ~= player and ent:IsValid() and not KEEP_PREFABS[ent.prefab] and ent.Network ~= nil then
            ent:Remove()
            removed = removed + 1
        end
    end
    -- Whatever is out to get a player from further away (a hound wave, a
    -- spider that followed) would walk in during the scenario and kill the
    -- character over and over. The rules are untouched: the next wave comes
    -- when the game says so; this one is cleared like everything else here.
    for _, ent in ipairs(TheSim:FindEntities(x, 0, z, 80, {"_combat"}, {"player", "INLIMBO"})) do
        local combat = ent.components.combat
        local target = combat ~= nil and combat.target or nil
        if ent:IsValid() and (ent:HasTag("hostile") or target ~= nil and target:HasTag("player")) then
            ent:Remove()
            removed = removed + 1
        end
    end
    -- A gobbler: the game lets one out now and then when berries are picked
    -- (one pick in ten), and it then eats the bushes of the next scenarios
    -- from outside the cleared circle.
    for _, ent in ipairs(TheSim:FindEntities(x, 0, z, 80, {"berrythief"}, {"player", "INLIMBO"})) do
        if ent:IsValid() then
            -- said in the log: a scenario whose own creatures vanish finds the reason there
            print(string.format("[dst-debugger] guard: removed %s (%s), %.0f from %s, %.1f s old", dbg.desc(ent),
                ent:HasTag("hostile") and "hostile" or target ~= nil and "after " .. dbg.desc(target) or "skeleton",
                math.sqrt(ent:GetDistanceSqToPoint(x, 0, z)), dbg.desc(player), ent:GetTimeAlive()))
            ent:Remove()
            removed = removed + 1
        end
    end
    return removed
end

-- Inventory:DestroyContents() takes one item off each stack (it calls
-- RemoveItem without wholestack), so it cannot be used to empty an inventory.
function dbg.empty_inventory(player)
    local inventory = (player or dbg.player()).components.inventory
    local items = {}
    if inventory.activeitem ~= nil then items[#items + 1] = inventory.activeitem end
    for slot = 1, inventory.maxslots do
        if inventory.itemslots[slot] ~= nil then items[#items + 1] = inventory.itemslots[slot] end
    end
    for _, item in pairs(inventory.equipslots) do items[#items + 1] = item end
    for _, item in ipairs(items) do
        if item.components.container ~= nil then item.components.container:DestroyContents() end
        local removed = inventory:RemoveItem(item, true)
        if removed ~= nil then removed:Remove() end
    end
    return #items
end

-- A fresh player for a scenario: full health, hunger and sanity, dry, empty
-- hands and pockets, idle. State only: the rules of the game stay as they are
-- (the player can starve, freeze and die like in any world).
-- What costs a player health goes into the log, with its cause: "the character lost health" is a finding a
-- scenario cannot explain afterwards (medley at night, 2026-11-28: 9.3 lost and no blow among the states).
-- One line per cause and second.
dbg.hurt_listeners = dbg.hurt_listeners or setmetatable({}, { __mode = "k" })
local function watch_health(player)
    if dbg.hurt_listeners[player] then return end
    dbg.hurt_listeners[player] = true
    local last = {}
    player:ListenForEvent("healthdelta", function(_, data)
        pcall(function()
            local amount = data ~= nil and data.amount or 0
            if amount >= 0 then return end
            local cause = tostring(data.cause) .. (data.afflicter ~= nil and " by " .. dbg.desc(data.afflicter) or "")
            local now = GetTime()
            if last[cause] ~= nil and now - last[cause] < 1 then return end
            last[cause] = now
            print(string.format("[dst-debugger] hurt: %s lost %.2f health to %s%s, %.1f left", dbg.desc(player),
                -amount, cause, data.overtime and " (over time)" or "", player.components.health.currenthealth))
        end)
    end)
end

function dbg.reset_player(who)
    local player = dbg.player(who)
    if player == nil then error("no player on the server", 0) end
    watch_health(player)
    if player:HasTag("playerghost") then player:PushEvent("respawnfromghost") return "reviving" end
    --earlier versions of the rig made players invincible and stopped hunger: undo that
    player.components.health:SetInvincible(false)
    player.components.hunger:Resume()
    player.components.health:SetPercent(1)
    player.components.hunger:SetPercent(1)
    player.components.sanity:SetPercent(1)
    if player.components.temperature ~= nil then player.components.temperature:SetTemperature(25) end
    if player.components.moisture ~= nil then player.components.moisture:SetPercent(0) end
    -- a curse that came with cursed trinkets is taken off with them (the game's own way: it removes the
    -- trinkets and what they did to the character; removing the items alone would leave the count behind)
    local cursable = player.components.cursable
    if cursable ~= nil and (cursable.curses.MONKEY or 0) > 0 then
        cursable:RemoveCurse("MONKEY", cursable.curses.MONKEY, false)
        cursable.curses.MONKEY = 0
    end
    dbg.empty_inventory(player)
    -- a build that was paid for and never placed stays with the character, and the next scenario's first
    -- build of that recipe would cost nothing (medley, 2026-11-28: a campfire one run had bought and not
    -- placed was placed by the next run, whose count of the grass spent was then three off)
    local builder = player.components.builder
    if builder ~= nil and builder.buffered_builds ~= nil then
        local names = {}
        for name in pairs(builder.buffered_builds) do names[#names + 1] = name end
        for _, name in ipairs(names) do builder:SetBuildBuffered(name, false) end
    end
    player:ClearBufferedAction()
    if player.components.locomotor ~= nil then player.components.locomotor:Stop() end
    if player.sg ~= nil and not player.sg:HasStateTag("idle") then player.sg:GoToState("idle") end
    return "ok"
end

-- WX-78: charged to the full, with exactly these circuits plugged in
-- ({spin = 2, movespeed = 1}: wx78module_<name>, how many; the circuits that
-- were in are taken out first). Set-up: a circuit is an item a player makes.
-- Answers how many of each kind are active then.
function dbg.wx_modules(wanted, who)
    local player = dbg.player(who)
    local owner = player ~= nil and player.components.upgrademoduleowner or nil
    if owner == nil then error("the player is not a WX-78", 0) end
    owner:SetChargeLevel(owner:GetMaxChargeLevel())
    for _, module in ipairs(owner:GetAllModules()) do
        owner:FindAndPopModule(module)      -- (it drops at the character's feet)
    end
    local active = {}
    for name, count in pairs(wanted or {}) do
        for _ = 1, count do
            local module = SpawnPrefab("wx78module_" .. name)
            if module == nil then error("no circuit wx78module_" .. tostring(name), 0) end
            if not owner:CanUpgrade(module) then
                module:Remove()
                break
            end
            owner:PushModule(nil, module)
        end
    end
    --(a circuit counts as active only while the charge covers it, and taking circuits out can cost charge)
    owner:SetChargeLevel(owner:GetMaxChargeLevel())
    for name in pairs(wanted or {}) do
        active[name] = owner:GetModuleTypeCount(name)
    end
    return active
end

-- Move the clock to the start of a phase ("day", "dusk", "night"). The length
-- of the phases is left alone.
function dbg.set_phase(phase)
    TheWorld:PushEvent("ms_setphase", phase or "day")
    return true
end

-- The calendar back to autumn. Every arena moves the clock to a phase, so a
-- long session races through the year; in winter a character without
-- clothes freezes to death during any scenario of a few minutes, in summer
-- it overheats and plants wither. Like the phase this is where the clock
-- stands, not a rule: cold still kills whoever is put into winter.
function dbg.mild_season()
    -- (and no rain, for the same reason: it is where the weather stands. In the rain a fire burns up to
    --  three times as fast and what a scenario worked out about its fuel a few seconds ago is wrong:
    --  `fuels`, 2026-11-27, twelve logs where eleven were expected, and the mod had counted right. A
    --  scenario about rain makes its own.)
    if TheWorld.state.israining or TheWorld.state.issnowing then
        TheWorld:PushEvent("ms_forceprecipitation", false)
    end
    if TheWorld.state.season ~= "autumn" then
        TheWorld:PushEvent("ms_setseason", "autumn")
        return true
    end
    return false
end

-- Earlier versions of the rig forced endless daylight; this puts the season's
-- own day/dusk/night lengths back.
local SEASON_SEGS = {
    autumn = { day = 8, dusk = 6, night = 2 }, winter = { day = 5, dusk = 5, night = 6 },
    spring = { day = 5, dusk = 8, night = 3 }, summer = { day = 11, dusk = 1, night = 4 },
}
function dbg.restore_clock()
    local segs = SEASON_SEGS[TheWorld.state.season]
    if segs ~= nil then TheWorld:PushEvent("ms_setclocksegs", segs) end
    return segs ~= nil
end

-- The keeper. The rig does not change the rules of the game: night falls,
-- players starve and die as in any world. The one thing it does is revive a
-- dead player after a few seconds, so that a world left alone (or a scenario
-- that got someone killed) never reaches the survival-mode "everyone is dead"
-- world reset. dbg.keep = false turns that off as well.
if dbg.keep == nil then dbg.keep = true end
local keeper_second = nil
local revive_at = {}
dbg.tickers["keeper"] = function()
    local second = os.time()
    if second == keeper_second then return end
    keeper_second = second
    local world = rawget(_G, "TheWorld")
    if not dbg.keep or world == nil or not world.ismastersim then return end
    for _, player in ipairs(AllPlayers) do
        dbg.guard(player)
        if player:HasTag("playerghost") then
            --give the death animation time; ask again if the first request was lost
            if revive_at[player] == nil then
                revive_at[player] = second + 3
            elseif second >= revive_at[player] then
                revive_at[player] = second + 10
                print("[dst-debugger] keeper: " .. dbg.desc(player) .. " died of "
                    .. tostring(player.deathcause) .. " -> reviving")
                player:PushEvent("respawnfromghost")
            end
        else
            revive_at[player] = nil
        end
    end
end

function dbg.teleport(x, z)
    local player = dbg.player()
    if player.Physics ~= nil then player.Physics:Teleport(x, 0, z) else player.Transform:SetPosition(x, 0, z) end
    return true
end

-- Home: the fixed place scenarios are set up at. An arena built wherever the
-- player happens to stand moves a row of trees further with every run, and
-- sooner or later the row ends in the sea. Home is the nearest spot to the
-- portal (but out of its sight) with nothing but land for HOME_CLEARANCE
-- around; the map does not change, so it is the same spot after a restart.
local HOME_CLEARANCE = 32

local function all_land(x, z)
    local map = TheWorld.Map
    for dx = -HOME_CLEARANCE, HOME_CLEARANCE, 4 do
        for dz = -HOME_CLEARANCE, HOME_CLEARANCE, 4 do
            if not map:IsAboveGroundAtPoint(x + dx, 0, z + dz) then return false end
        end
    end
    return true
end

function dbg.home()
    if dbg.home_point == nil then
        -- (the caves have no portal: the stairs up are where a character arrives)
        local portal = TheSim:FindFirstEntityWithTag("multiplayer_portal") or TheSim:FindFirstEntityWithTag("migrator")
        local px, pz = 0, 0
        if portal ~= nil then px, _, pz = portal.Transform:GetWorldPosition() end
        for radius = 48, 600, 8 do
            for step = 0, 15 do
                local x = math.floor(px + radius * math.cos(step * PI / 8))
                local z = math.floor(pz + radius * math.sin(step * PI / 8))
                if all_land(x, z) then
                    dbg.home_point = { x = x, z = z }
                    dbg.log(string.format("[dst-debugger] home for scenarios: %d, %d (%d from the portal)", x, z, radius))
                    return x, z
                end
            end
        end
        error("no stretch of land big enough for an arena near the portal", 0)
    end
    return dbg.home_point.x, dbg.home_point.z
end

-- The rig's light over a place, on the server's side: what the server takes
-- for lit (Charlie, sanity, plants). The caves are always dark, and an arena
-- there is lit as a camp of lanterns would light it; a scenario about the
-- dark takes it away (dbg.light()). The clients make their own (what they
-- draw, and what a client mod asks of the light).
function dbg.light(x, z, radius)
    if dbg.light_entity ~= nil and dbg.light_entity:IsValid() then dbg.light_entity:Remove() end
    dbg.light_entity = nil
    if x == nil then return true end
    dbg.light_entity = dbg.make_light(x, z, radius)
    if dbg.light_at ~= x .. "," .. z then
        dbg.light_at = x .. "," .. z
        dbg.log(string.format("[dst-debugger] light: radius %d over (%.0f, %.0f)", radius or 30, x, z))
    end
    return true
end

-- Send a player to the other shard, as a sinkhole or the stairs up do: `to`
-- is "caves" or "master". False and the reason when that world is not there.
function dbg.migrate(userid, to)
    local world_id = SHARDID.MASTER
    if to ~= "master" then
        world_id = nil
        for id in pairs(Shard_GetConnectedShards()) do
            if id ~= SHARDID.MASTER then world_id = id break end
        end
        if world_id == nil then return false, "no other shard is connected" end
    end
    if not Shard_IsWorldAvailable(world_id) then return false, "world " .. tostring(world_id) .. " is not available" end
    for _, player in ipairs(AllPlayers) do
        if player.userid == userid then
            TheWorld:PushEvent("ms_playerdespawnandmigrate", { player = player, portalid = 1, worldid = world_id })
            return true
        end
    end
    return false, "no such player here"
end

-- the player to home, or to an offset from it (several players side by side)
function dbg.go_home(dx, dz)
    local x, z = dbg.home()
    return dbg.teleport(x + (dx or 0), z + (dz or 0))
end

-- Network id -> entity. The game keeps no such table in Lua (Ents is keyed by
-- GUID, which differs between server and client; the network id is the one
-- name both sides share), so the rig keeps its own: filled when an entity is
-- described (every spawn helper does) and by dbg.by_id.
local by_id_found, by_id_gone, by_id_missed = {}, {}, {}

local function describe(ent)
    local x, _, z = ent.Transform:GetWorldPosition()
    local id = ent.Network ~= nil and ent.Network:GetNetworkID() or nil
    if id ~= nil then by_id_found[id] = ent end
    return { id = id, guid = ent.GUID, prefab = ent.prefab, x = dbg.round2(x), z = dbg.round2(z) }
end
dbg.describe = describe

-- opts: stage (growable stage), stack (stack size), fn (called with the entity)
function dbg.spawn(prefab, dx, dz, opts)
    local _, x, z = player_pos()
    local ent = SpawnPrefab(prefab)
    if ent == nil then error("unknown prefab: " .. tostring(prefab), 0) end
    ent.Transform:SetPosition(x + (dx or 0), 0, z + (dz or 0))
    opts = opts or {}
    if opts.stage ~= nil and ent.components.growable ~= nil then ent.components.growable:SetStage(opts.stage) end
    if opts.stack ~= nil and ent.components.stackable ~= nil then ent.components.stackable:SetStackSize(opts.stack) end
    if opts.fn ~= nil then opts.fn(ent) end
    return describe(ent)
end

-- A row of `count` entities starting at (dx, dz), `spacing` apart along x.
-- opts.stagger shifts every other one along z. Keep rows off the straight line
-- between player and targets: a player walking exactly head-on into an
-- obstacle stays stuck against it (vanilla clicks do too).
function dbg.spawn_row(prefab, count, spacing, dx, dz, opts)
    local out = {}
    local stagger = opts ~= nil and opts.stagger or 0
    for i = 0, count - 1 do
        local shift = (i % 2 == 1) and stagger or 0
        out[#out + 1] = dbg.spawn(prefab, (dx or 0) + i * (spacing or 3), (dz or 0) + shift, opts)
    end
    return out
end

function dbg.give(prefab, count)
    local player = dbg.player()
    count = count or 1
    local given = 0
    while given < count do
        local item = SpawnPrefab(prefab)
        if item == nil then error("unknown prefab: " .. tostring(prefab), 0) end
        local size = 1
        if item.components.stackable ~= nil then
            size = math.min(count - given, item.components.stackable.maxsize)
            item.components.stackable:SetStackSize(size)
        end
        player.components.inventory:GiveItem(item)
        given = given + size
    end
    return given
end

-- Put a stack on the player's cursor (the "active item"). fn(item) may set
-- it up first (uses left ..).
function dbg.hold(prefab, count, fn)
    local player = dbg.player()
    local item = SpawnPrefab(prefab)
    if item == nil then error("unknown prefab: " .. tostring(prefab), 0) end
    if item.components.stackable ~= nil then item.components.stackable:SetStackSize(count or 1) end
    if fn ~= nil then fn(item) end
    player.components.inventory:GiveActiveItem(item)
    return describe(item)
end

-- A pack on the back (what the body slot held goes into the inventory).
function dbg.wear_pack(prefab)
    local pack = SpawnPrefab(prefab or "backpack")
    if pack == nil then error("unknown prefab: " .. tostring(prefab), 0) end
    dbg.player().components.inventory:Equip(pack)
    return describe(pack)
end

-- `count` of `prefab` into the worn pack (one stack when it stacks).
function dbg.pack(prefab, count, fn)
    local pack = dbg.player().components.inventory:GetOverflowContainer()
    if pack == nil then error("no pack is worn", 0) end
    count = count or 1
    local first = SpawnPrefab(prefab)
    if first == nil then error("unknown prefab: " .. tostring(prefab), 0) end
    if first.components.stackable ~= nil then
        first.components.stackable:SetStackSize(count)
        count = 1
    end
    local item = first
    for index = 1, count do
        if index > 1 then item = SpawnPrefab(prefab) end
        if fn ~= nil then fn(item) end
        if not pack:GiveItem(item) then item:Remove() error("the pack is full", 0) end
    end
    return describe(first)
end

-- A Cawnival game's score, kept by the rig: the station forgets it when the
-- game ends, and the tickets it pays out afterwards are thrown about one at a
-- time. Each point is said in the log with the second of the game it came
-- in; a round that ends (shooting, memory) too. dbg.score(id) is the count.
dbg.scores = dbg.scores or {}
function dbg.watch_score(id)
    local station = dbg.by_id(id)
    if station == nil then error("no such station", 0) end
    local record = { points = 0, began = nil }
    dbg.scores[id] = record
    local score = station.ScorePoints
    station.ScorePoints = function(inst, doer, points, ...)
        record.began = record.began or (inst.minigame_endtime or GetTime()) - (inst._game_duration or 30)
        record.points = record.points + (points or 1)
        print(string.format("[dst-debugger] score %d at %.2f s of the game", record.points, GetTime() - record.began))
        return score(inst, doer, points, ...)
    end
    -- the shooting game: where the arrow stood when a shot left
    local shooter = station.components.carnivalgameshooter
    if shooter ~= nil then
        local shoot = shooter.Shoot
        shooter.Shoot = function(self, ...)
            print(string.format("[dst-debugger] shot at angle %.1f direction %s", self.angle,
                tostring(self.meterdirection)))
            return shoot(self, ...)
        end
    end
    station:ListenForEvent("carnivalgame_endofround", function(inst)
        print(string.format("[dst-debugger] round %s over, score %d", tostring(inst._round_num), record.points))
    end)
    return true
end
function dbg.score(id)
    return dbg.scores[id] ~= nil and dbg.scores[id].points or 0
end

-- Every free pocket (all but `leave` of them) taken by one trinket, each of
-- another kind so that nothing stacks: what the character gets from then on
-- has to go into the worn pack. Returns how many pockets were filled.
function dbg.fill_pockets(leave)
    local inventory = dbg.player().components.inventory
    local free = {}
    for slot = 1, inventory.maxslots do
        if inventory.itemslots[slot] == nil then free[#free + 1] = slot end
    end
    local filled = 0
    for index = 1, #free - (leave or 0) do
        local junk = SpawnPrefab("trinket_" .. index)
        if junk == nil then error("no trinket_" .. index, 0) end
        inventory:GiveItem(junk, free[index])
        filled = filled + 1
    end
    return filled
end

-- What the worn pack holds: {prefab = count, ...}.
function dbg.packed()
    local out = {}
    local pack = dbg.player().components.inventory:GetOverflowContainer()
    if pack == nil then return out end
    for slot = 1, pack:GetNumSlots() do
        local item = pack:GetItemInSlot(slot)
        if item ~= nil then
            local size = item.components.stackable ~= nil and item.components.stackable:StackSize() or 1
            out[item.prefab] = (out[item.prefab] or 0) + size
        end
    end
    return out
end

-- Nothing on the cursor: the item there is removed, or (keep) goes back into
-- the pack.
function dbg.clear_cursor(keep)
    local inventory = dbg.player().components.inventory
    local item = inventory:GetActiveItem()
    if item == nil then return false end
    if keep then
        inventory:ReturnActiveItem()
    else
        inventory:RemoveItem(item, true):Remove()
    end
    return true
end

-- Actions of the player that the server refused (the action's fn returned
-- false: a full composting bin, a fed bird ..), by action id, since the last
-- dbg.refusals(true). One listener per player, and it cannot raise.
dbg.refused = dbg.refused or {}
dbg.refusal_listeners = dbg.refusal_listeners or setmetatable({}, { __mode = "k" })
function dbg.refusals(reset)
    local player = dbg.player()
    if player ~= nil and not dbg.refusal_listeners[player] then
        dbg.refusal_listeners[player] = true
        player:ListenForEvent("actionfailed", function(_, data)
            pcall(function()
                local id = data.action.action.id
                dbg.refused[id] = (dbg.refused[id] or 0) + 1
            end)
        end)
    end
    local out = dbg.refused
    if reset then dbg.refused = {} end
    return out
end

-- The spells of darkness the player stood in since dbg.darkness(true): how
-- many, the longest (seconds; one that is still going on counts up to now),
-- and all of them together. From the game's own "enterdark" / "enterlight"
-- events, which are what its darkness attack goes by (components/grue.lua:
-- the count starts afresh at every "enterlight"). One listener per player,
-- and it cannot raise.
dbg.dark = dbg.dark or { spells = 0, longest = 0, total = 0 }
dbg.dark_listeners = dbg.dark_listeners or setmetatable({}, { __mode = "k" })
function dbg.darkness(reset)
    local player = dbg.player()
    if player ~= nil and not dbg.dark_listeners[player] then
        dbg.dark_listeners[player] = true
        player:ListenForEvent("enterdark", function()
            pcall(function()
                dbg.dark.since = GetTime()
                dbg.dark.spells = dbg.dark.spells + 1
            end)
        end)
        player:ListenForEvent("enterlight", function()
            pcall(function()
                local since = dbg.dark.since
                if since ~= nil then
                    local spell = GetTime() - since
                    dbg.dark.total = dbg.dark.total + spell
                    if spell > dbg.dark.longest then dbg.dark.longest = spell end
                    dbg.dark.since = nil
                end
            end)
        end)
    end
    local now = dbg.dark
    local running = now.since ~= nil and GetTime() - now.since or 0
    local out = { spells = now.spells, total = now.total + running,
        longest = math.max(now.longest, running) }
    if reset then
        local dark = player ~= nil and not player:IsInLight()
        dbg.dark = { spells = dark and 1 or 0, longest = 0, total = 0,
            since = dark and GetTime() or nil }
    end
    return out
end

-- With the server mod Upgradeable Chest (workshop-2484725102) a chest is made larger, as a player's upgrade
-- makes it, and how many slots it has then is returned: a scenario puts its item into the last one, a slot
-- only an upgraded chest has. Without the mod: nil, and the scenario is what it was.
function dbg.upgraded(ent, x, y)
    local upgrade = ent ~= nil and ent.components.chestupgrade or nil
    if upgrade == nil then return nil end
    upgrade:SetChestLv(x or 5, y or 5, 1)
    return ent.components.container:GetNumSlots()
end

-- Scenario waits call this every frame, and a search of all entities per
-- call took the server from 60 frames a second to 8 (which starves the RPC
-- queue: one client tick per frame). Here a network id is never used twice,
-- so what was found once and is gone stays gone; a miss is not searched
-- again for a tenth of a second.
function dbg.by_id(network_id)
    local ent = by_id_found[network_id]
    if ent ~= nil then
        if ent:IsValid() then return ent end
        by_id_found[network_id] = nil
        by_id_gone[network_id] = true
        return nil
    end
    if by_id_gone[network_id] then return nil end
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

-- Entities of a prefab near the player (any prefab when nil).
function dbg.near(prefab, radius)
    local _, x, z = player_pos()
    local out = {}
    for _, ent in ipairs(TheSim:FindEntities(x, 0, z, radius or 20, nil, { "INLIMBO" })) do
        --(no prefab: a part of something else, or a thing of the rig's own such as its light)
        if ent.prefab ~= nil and (prefab == nil or ent.prefab == prefab) then out[#out + 1] = describe(ent) end
    end
    return out
end

-- Counted without describing each one: this is what scenario waits call every frame.
local NOT_HELD = { "INLIMBO" }
function dbg.count(prefab, radius)
    local _, x, z = player_pos()
    local count = 0
    for _, ent in ipairs(TheSim:FindEntities(x, 0, z, radius or 20, nil, NOT_HELD)) do
        if prefab == nil or ent.prefab == prefab then count = count + 1 end
    end
    return count
end

function dbg.inventory()
    local player = dbg.player()
    local out = {}
    player.components.inventory:ForEachItem(function(item)
        local size = item.components.stackable ~= nil and item.components.stackable:StackSize() or 1
        out[item.prefab] = (out[item.prefab] or 0) + size
    end)
    return out
end

return "server prelude ok"
