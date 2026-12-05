#!/usr/bin/env python3
"""Bidirectional UDP relay with per-client session tracking.

Built for the latency-test network namespace: socat's fork-per-packet UDP
behavior drops replies that arrive long after the request (exactly what a
shaped, high-delay link produces). Here every client address gets its own
outbound socket to the fixed target, kept for IDLE_TIMEOUT seconds, so
delayed replies always map back to the right client.

It listens on several addresses, one per game client. Whatever arrives on an
address is answered from it and forwarded to the target from it, so all of one
client's traffic carries that address as its source, in both directions: that
is what the per-client netem bands match on.

    udp_relay.py LISTEN_HOST[,LISTEN_HOST...] LISTEN_PORT TARGET_HOST TARGET_PORT [LISTEN_PORT TARGET_PORT ..]

Further pairs of ports are further servers on the target host, reached through
the same addresses: the shards of one cluster (the caves).

Every packet of every client goes through this one process, so when it stands
still the whole link does: the game at both ends runs on at 60 frames a
second while what each is shown of the other is seconds old. That is what a
loaded machine can do to a small process that sat idle between two runs (its
pages are the first to go to swap, and come back from a busy disk one by
one). So the relay locks its memory (it runs as root, in the namespace), and
it watches itself: a pause of its loop is written to its log with the time,
and the rig says so under a run that it fell into (dbg/scenario.py).
"""
import asyncio
import ctypes
import os
import sys
import time

STEP = 0.05                 # the loop is asked to wake this often
STALL = 0.25                # ... and a wake-up this late is written down

IDLE_TIMEOUT = 60.0
GC_INTERVAL = 10.0
MAX_OPENING_PACKETS = 256


class ClientLink(asyncio.DatagramProtocol):
    """Target-side socket for one client; forwards target replies back."""

    def __init__(self, relay, client_addr):
        self.relay = relay
        self.client_addr = client_addr
        self.last = time.monotonic()

    def datagram_received(self, data, addr):
        self.last = time.monotonic()
        self.relay.public.sendto(data, self.client_addr)

    def connection_lost(self, exc):
        entry = self.relay.links.get(self.client_addr)
        if entry is not None and entry[1] is self:
            del self.relay.links[self.client_addr]


class Relay(asyncio.DatagramProtocol):
    """Public socket on one address; spawns one ClientLink per new client address."""

    def __init__(self, host, target):
        self.host = host                # the address this relay listens on and sends from
        self.target = target            # (host, port)
        self.links = {}                 # client addr -> (transport, link)
        self.opening = {}               # client addr -> packets that arrived before its link was up
        self.tasks = set()              # strong refs to in-flight _open tasks
        self.public = None
        self.loop = asyncio.get_running_loop()

    def connection_made(self, transport):
        self.public = transport

    def datagram_received(self, data, addr):
        entry = self.links.get(addr)
        if entry is not None:
            transport, link = entry
            link.last = time.monotonic()
            transport.sendto(data)
        elif addr in self.opening:
            queued = self.opening[addr]
            if len(queued) < MAX_OPENING_PACKETS:
                queued.append(data)
        else:
            self.opening[addr] = [data]
            task = self.loop.create_task(self._open(addr))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def _open(self, addr):
        link = ClientLink(self, addr)
        try:
            transport, _ = await self.loop.create_datagram_endpoint(
                lambda: link, local_addr=(self.host, 0), remote_addr=self.target)
        except OSError as exc:
            self.opening.pop(addr, None)
            print(f"udp_relay: failed to open link for {addr}: {exc}", flush=True)
            return
        self.links[addr] = (transport, link)
        for data in self.opening.pop(addr, ()):
            transport.sendto(data)

    def gc(self, now):
        for addr, (transport, link) in list(self.links.items()):
            if now - link.last > IDLE_TIMEOUT:
                transport.close()
                del self.links[addr]


def lock_memory():
    """Keep every page of this process in memory, now and later (mlockall)."""
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        if libc.mlockall(1 | 2) != 0:   # MCL_CURRENT | MCL_FUTURE
            print(f"udp_relay: memory not locked: {os.strerror(ctypes.get_errno())}", flush=True)
    except OSError as error:
        print(f"udp_relay: memory not locked: {error}", flush=True)


async def watch():
    """Write down every time the loop came back late (the process stood still)."""
    last = time.monotonic()
    while True:
        await asyncio.sleep(STEP)
        now = time.monotonic()
        late = now - last - STEP
        if late > STALL:
            print(f"udp_relay: stood still for {late:.2f} s until {time.time():.3f}", flush=True)
        last = now


async def main():
    hosts, target_host = sys.argv[1].split(","), sys.argv[3]
    ports = [(int(sys.argv[2]), int(sys.argv[4]))]
    ports += [(int(a), int(b)) for a, b in zip(sys.argv[5::2], sys.argv[6::2])]
    loop = asyncio.get_running_loop()
    relays = []
    for listen_port, target_port in ports:
        for host in hosts:
            relay = Relay(host, (target_host, target_port))
            await loop.create_datagram_endpoint(lambda relay=relay: relay, local_addr=(host, listen_port))
            relays.append(relay)
        print(f"udp_relay: {','.join(hosts)} port {listen_port} <-> {target_host}:{target_port}", flush=True)
    lock_memory()
    watch_task = loop.create_task(watch())
    _ = watch_task
    while True:
        await asyncio.sleep(GC_INTERVAL)
        now = time.monotonic()
        for relay in relays:
            relay.gc(now)


if __name__ == "__main__":
    asyncio.run(main())
