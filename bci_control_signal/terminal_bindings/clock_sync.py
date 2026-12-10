"""Source timestamps and the optional DataHub AIT-SYSTIME/2 UDP responder."""

import asyncio
import re
import time
import uuid


class Clock:
    def __init__(self):
        self.epoch = uuid.uuid4().bytes
        self.last_offset = None

    def capture(self):
        mono = time.monotonic_ns() // 1000
        wall = time.time_ns() // 1000
        offset = wall - mono
        if self.last_offset is not None and abs(offset - self.last_offset) > 10_000:
            self.epoch = uuid.uuid4().bytes
        self.last_offset = offset
        return wall, mono, self.epoch


class ClockResponder(asyncio.DatagramProtocol):
    def __init__(self, clock, peer_ip, role, connection_id):
        self.clock = clock
        self.peer_ip = peer_ip
        self.connection_id = connection_id.hex().encode("ascii")
        self.role = str(role).encode("ascii")

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        t2, m2, epoch = self.clock.capture()
        if addr[0] != self.peer_ip or len(data) > 256:
            return
        query = re.fullmatch(rb"AIT-SYSTIME/2 Q ([0-9a-f]{32}) ([0-9a-f]{32}) ([0-9]+) ([0-9]+)", data)
        if not query:
            return
        request_id, host_epoch, role, t1 = query.groups()
        if role != self.role or not 0 < int(t1) < 2**63:
            return
        t3, m3, send_epoch = self.clock.capture()
        if epoch != send_epoch or t3 < t2:
            return
        times = f"{t2} {t3} {m3 - m2}".encode("ascii")
        reply = b" ".join((b"AIT-SYSTIME/2 R", request_id, host_epoch, role, epoch.hex().encode("ascii"),
                           t1, times, self.connection_id))
        self.transport.sendto(reply, addr)
