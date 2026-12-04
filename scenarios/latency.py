"""Timeline self-check: every client's latency to the server, measured from the log, must match its network profile."""
import re
import statistics
import time

from dbg import mods, rig

PROBES = 12
# not for a hosting client: there is no link to measure
HOST = False


def run(t):
    profiles = rig.net_profiles()
    players = [t.player(int(role[6:] or 1)) for role in mods.client_roles(t.dbg)]
    slowest = max(profiles[p.index]["delay"] for p in players)
    mark = t.mark("probes")
    # Each client logs an id and sends it; the server logs it when the RPC runs.
    for p in players:
        p.client(f"""
            local i = 0
            local function send()
                i = i + 1
                dbg.probe("{p.index}/" .. i)
                if i < {PROBES} then dbg.after(0.17, send) end
            end
            send()""")
    time.sleep(PROBES * 0.17 + 0.3 + slowest * 3 / 1000)

    sent, received = {}, {}
    for ms, tag, text in t.lines(mark, grep=r"probe (send|recv) \d+/\d+"):
        kind, who, number = re.search(r"probe (send|recv) (\d+)/(\d+)", text).groups()
        (sent if kind == "send" else received)[(int(who), int(number))] = (ms, tag)

    for p in players:
        net = profiles[p.index]
        mine = {n: v for (who, n), v in sent.items() if who == p.index}
        got = {n: v for (who, n), v in received.items() if who == p.index}
        tag = "C" if p.index == 1 else f"C{p.index}"
        t.check(len(mine) == PROBES, f"only {len(mine)}/{PROBES} probe sends of {p.role} reached the timeline")
        t.check(all(line_tag == tag for _, line_tag in mine.values()), f"probe sends of {p.role} are not tagged {tag}")
        t.check(all(line_tag == "S" for _, line_tag in got.values()), "probe receipts are not tagged as server lines")
        lost = PROBES - len(got)
        allowed = max(1, PROBES // 4) + round(PROBES * net["loss"] / 100 * 4)
        t.check(lost <= allowed, f"{lost}/{PROBES} probes of {p.role} never reached the server")

        deltas = sorted(got[n][0] - mine[n][0] for n in got if n in mine)
        median = statistics.median(deltas)
        # RPCs arrive in order: on a link that loses packets, everything sent
        # after a lost one waits for its resend and arrives together, seconds
        # late. The fast quarter of the probes still shows the link's delay.
        if net["loss"] > 0:
            median = deltas[len(deltas) // 4]
        suffix = "" if len(players) == 1 else f"_{tag.lower()}"
        t.metrics["net" + suffix] = net["name"]
        t.metrics["one_way" + suffix] = f"{median:.0f}ms"
        if len(players) == 1:
            t.metrics.update(min=f"{deltas[0]:.0f}", max=f"{deltas[-1]:.0f}")
        # One network delay, plus up to one server tick (33 ms) before Lua sees it.
        # Measured on this rig: off 14 ms, good 31, medium 81-98, poor 195-231.
        low = net["delay"] - 2 * net["jitter"] - 15
        high = net["delay"] + 3 * net["jitter"] + 70
        t.check(low <= median <= high,
                f"median one-way latency of {p.role} is {median:.0f} ms, outside {low:.0f}..{high:.0f} ms for its "
                f"profile {net['name']}: the link is not shaped as asked, or the timeline clocks are off")
