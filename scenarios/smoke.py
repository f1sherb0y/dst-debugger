"""Rig self-test: both bridges answer, clocks and waits work, the client is in the rig world."""


def run(t):
    t.check(t.server("return TheNet:GetIsServer()") is True, "server eval did not answer")
    t.check(t.client("return ThePlayer ~= nil") is True, "client has no player")

    # same world on both sides
    t.check(t.server("return TheNet:GetSessionIdentifier()") == t.client("return TheNet:GetSessionIdentifier()"),
            "client and server are in different worlds")

    # in-game timers run on the frame clock: 0.3 s must take 0.3 s
    waited = t.client("local sw = dbg.stopwatch() return dbg.defer(function(resolve) "
                      "dbg.after(0.3, function() resolve(true, sw()) end) end)")
    t.check(0.28 <= waited <= 0.4, f"0.3 s timer fired after {waited:.3f}s")
    waited = t.wait_client("true", 3)
    t.check(waited < 0.05, f"a true condition took {waited:.3f}s to resolve")

    # the server sees what the client does: a round trip through the shaped link
    x = t.server("local x = P.Transform:GetWorldPosition() return x")
    t.check(isinstance(x, (int, float)), "server does not know the player's position")

    ping = t.client("return TheNet:GetPing()")
    t.metrics["ping"] = f"{ping}ms"
