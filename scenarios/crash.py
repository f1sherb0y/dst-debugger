"""Rig self-test: three kinds of Lua error are recovered without the error screen and without a restart."""

EXPECT_CRASHES = True

ALIVE = "return dbg.crashes, rawget(_G, 'global_error_widget') == nil, IsPaused()"


def crashes(t):
    count, no_screen, paused = t.dbg.call("client", ALIVE)
    t.check(no_screen, "the game is showing its error screen")
    t.check(not paused, "the game is still paused after a crash")
    return count


def run(t):
    before = crashes(t)

    # 1. the engine's debug.traceback, which raises the error screen even when the
    #    error is caught (xpcall(fn, debug.traceback) does exactly this)
    result = t.dbg.eval("client", "return debug.traceback('scenario: caught error')")
    t.check(not result.get("ok"), "debug.traceback did not flag an error")
    t.wait_client("true", 3)
    t.check(crashes(t) == before + 1, "a caught-traceback error was not counted exactly once")

    # 2. an uncaught error in a scheduled task; untreated, the scheduler re-runs
    #    that tick forever
    t.client("ThePlayer:DoTaskInTime(0, function() error('scenario: task error') end)")
    t.wait_client(f"dbg.crashes >= {before + 2}", 5, "the task error to be noticed")
    tick = t.client("return TheSim:GetTick()")
    t.client("dbg.crash_probe = nil dbg.after(0.5, function() dbg.crash_probe = TheSim:GetTick() end)")
    t.wait_client("dbg.crash_probe", 3, "the game clock to keep running")
    t.check(t.client("return dbg.crash_probe") > tick, "the sim tick stopped advancing")
    t.check(crashes(t) == before + 2, "the task error repeated: the scheduler is stuck on its tick")

    # 3. an update that fails on every frame: the game must stay controllable so
    #    the fix can be hot-reloaded
    t.client("dbg.bad = { OnUpdate = function() error('scenario: update error') end } "
             "ThePlayer.components.dst_debugger_bad = dbg.bad ThePlayer:StartUpdatingComponent(dbg.bad)")
    t.wait_client(f"dbg.crashes >= {before + 12}", 5, "the failing update to repeat")
    t.client("ThePlayer:StopUpdatingComponent(dbg.bad) ThePlayer.components.dst_debugger_bad = nil dbg.bad = nil")
    t.wait_client("true", 3)
    settled = crashes(t)
    t.client("dbg.crash_probe = nil dbg.after(0.6, function() dbg.crash_probe = true end)")
    t.wait_client("dbg.crash_probe", 3)
    t.check(crashes(t) == settled, "errors continue after the failing update was removed")

    # the world is still the rig world and the queue still works
    t.check(t.dbg.status()["joined"], "the client dropped out of the world")
    t.metrics["recovered"] = settled - before
    t.client("dbg.crashes = 0 dbg.last_crash = nil")
