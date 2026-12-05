"""The rig's own link, no mod involved: how old is the client's picture after the server has a new neighbourhood to send (a far teleport made on the scenario's link)?

The server raises the result flag twice a second; the report's `view client`
line (README, "How old the client's picture is") says how late the client saw
them. On the good link nothing shows. On a slow one the stream of new entities
backs up and everything behind it is late: this is what a scenario's
`t.travel` avoids by making the trip on the good link, and what a character
that walks into new country over a bad link gets from the game itself.
"""
import time

SECONDS = 60
HOST = False

FAR = """
local map = TheWorld.Map
local hx, hz = dbg.home()
for radius = 160, 400, 20 do
    for step = 0, 15 do
        local x = math.floor(hx + radius * math.cos(step * PI / 8))
        local z = math.floor(hz + radius * math.sin(step * PI / 8))
        local land = true
        for dx = -4, 4, 4 do for dz = -4, 4, 4 do
            if not map:IsAboveGroundAtPoint(x + dx, 0, z + dz, false) then land = false end
        end end
        if land then return { x = x, z = z, entities = #TheSim:FindEntities(x, 0, z, 64) } end
    end
end
return nil
"""


def run(t):
    t.arena()
    far = t.server(FAR, timeout=30)
    t.check(far, "no land found far from home")
    try:
        t.server("""
            local player = dbg.player()
            if dbg.linkage ~= nil then dbg.linkage:Cancel() end
            dbg.linkage = player:DoPeriodicTask(0.5, function()
                local flag = player.player_classified.isperformactionsuccess
                flag:set_local(true)
                flag:set(true)
                dbg.flags.raised(player, true)
            end)
            return true""")
        time.sleep(5)
        t.step(f"teleport to ({far['x']}, {far['z']}): {far['entities']} entities within 64 units")
        started = time.time()
        t.server(f"return dbg.teleport({far['x']}, {far['z']})")       # on the scenario's link: that is the point
        t.wait_client(f"ThePlayer:GetDistanceSqToPoint({far['x']}, 0, {far['z']}) < 9", 180, "the client to see the character arrive")
        t.metrics["arrival seen"] = f"{time.time() - started:.1f}s"
        t.metrics["entities"] = far["entities"]
        time.sleep(SECONDS)
    finally:
        t.server("if dbg.linkage ~= nil then dbg.linkage:Cancel() dbg.linkage = nil end return true")
        t.travel(*t.server("local x, z = dbg.home() return {x, z}"), "the character to be home again")
