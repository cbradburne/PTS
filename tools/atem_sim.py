"""A simulated ATEM switcher: what the hub asks for the red and green borders.

    python3 tools/atem_sim.py

runs one on this computer, to see the borders without a switcher.  Give the hub this
computer's address (Config > Mounts > Location); then type which inputs are on program
and which on preview, "3 4" or "2,3 4", and Enter.  The computer has to be on the hub's
own network, or on its Wi-Fi.

It says what a real one says about its inputs and its multiviews, and nothing else:
written from the description of the protocol at docs.openswitcher.org and compared with
what two 2 M/E Constellation HDs send, recorded by the Sofie project.  Used by
tools/test_on_air.py and tools/test_on_air_hub.py.
"""
import random
import socket
import struct
import sys
import time


def field(name, data):
    return struct.pack(">HH4s", 8 + len(data), 0xBEEF, name) + data


class Switcher:
    """The other end, from the description of the protocol.  It sends what it has not
    been told was received again every 200 ms, like the real one from the oldest on, and
    drops a client that has not said "received" for a while."""
    ROOM = 1

    def __init__(self, name=b"ATEM 2 M/E Constellation HD", inputs=24, rng=None):
        self.model, self.inputs, self.rng = name, inputs, rng or random.Random(1)
        self.program, self.preview = {1}, {2}
        self.version, self.windows = (2, 32), 16
        # Each multiview: which quarters are divided, and the source in every window.
        # Preview and program on top and cameras 1 to 8 below; the rest on the second.
        self.views = [(0x0C, [10011, 0, 10010, 0, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8]),
                      (0x0F, [10021, 10020, *range(9, 21), 6000, 3010])]
        self.client, self.out = None, []         # (when to send, packet)
        self.full = self.dead = False
        self.next_session = 0x8001
        self.bad = []                            # what a client should never have sent

    def tally(self):
        # Black, the inputs, bars, two colours, a media player, program and preview.
        src = [0, *range(1, self.inputs + 1), 1000, 2001, 2002, 3010, 10010, 10011]
        return field(b"TlSr", struct.pack(">H", len(src)) + b"".join(
            struct.pack(">HB", s, (s in self.program) | (s in self.preview) << 1) for s in src))

    def view(self, v):
        """What it says about multiview v."""
        layout, windows = self.views[v]
        return field(b"MvPr", bytes([v, layout, 0, 0])) + b"".join(
            field(b"MvIn", struct.pack(">BBHBBH", v, w, src, 1, 0, 0)) for w, src in enumerate(windows))

    def arrange(self, v, layout, windows):
        """Somebody divides multiview v anew, or puts other sources into it."""
        self.views[v] = (layout, list(windows))
        self.say(self.view(v))

    def dump(self):
        yield field(b"_ver", struct.pack(">HH", *self.version)) + field(b"_pin", self.model.ljust(40, b"\0") + b"\x13\0\0\0")
        yield field(b"_MvC", (b"" if self.version >= (2, 30) else bytes([len(self.views)])) +
                    bytes([self.windows, 1, 1, 0, 0, 0, 1, 1, 0, 1, 0]))
        for v in range(len(self.views)):
            yield self.view(v)
        for i in range(1, self.inputs + 1):
            yield field(b"InPr", struct.pack(">H", i) + b"Camera %d".ljust(20, b"\0") % i + bytes(12)) * 3
        yield field(b"PrgI", bytes(4)) + self.tally() + field(b"Time", bytes(8))
        yield field(b"InCm", bytes(4))
        yield b""

    def _packet(self, flags, session, pid, body, ack=0):
        n = 12 + len(body)
        return struct.pack(">HHHHHH", flags << 11 | n, session, ack, 0, 0, pid) + body

    def say(self, body):
        """A change, to whoever is connected."""
        c = self.client
        if c:
            c["id"] = (c["id"] + 1) % 0x8000
            c["waiting"].append([c["id"], body, None])

    def cut(self, program, preview):
        self.program, self.preview = set(program), set(preview)
        self.say(self.tally())

    def hears(self, b, now):
        if self.dead:
            return
        first, session, ack, _, _, _ = struct.unpack(">HHHHHH", b[:12])
        flags, n = first >> 11, first & 0x7FF
        assert n == len(b), f"a packet with a wrong length: {b.hex()}"
        if flags == 0x02:
            assert n == 20 and b[12:] == b"\x01" + bytes(7) and session < 0x8000, f"not a hello: {b.hex()}"
            if self.full:
                self.out.append(self._packet(0x02, session, 0, b"\x03" + bytes(7)))
                return
            self.client = {"hello": session, "session": self.next_session, "id": 0, "open": False,
                           "waiting": [], "heard": now, "beat": now}
            self.next_session += 1
            self.out.append(self._packet(0x02, session, 0, b"\x02" + bytes(7)))
            return
        if flags != 0x10 or n != 12:
            self.bad.append(b)
            return
        c = self.client
        if not c or session not in (c["hello"], c["session"]):
            return
        c["heard"] = now
        if not c["open"]:
            c["open"] = True
            for body in self.dump():
                self.say(body)
            return
        # Everything up to that number is there.
        have = [w for w in c["waiting"] if (ack - w[0]) % 0x8000 < 0x4000]
        for w in have:
            c["got"] = w[0]
            c["waiting"].remove(w)

    def tick(self, now):
        """What it sends now."""
        out, self.out = self.out, []
        c = self.client
        if self.dead or not c:
            return [] if self.dead else out
        if now - c["heard"] > 5000:
            self.client = None
            return out
        if not c["open"]:
            if now - c["beat"] >= 200:
                c["beat"] = now
                out.append(self._packet(0x02, c["hello"], 0, b"\x02" + bytes(7)))
            return out
        if not c["waiting"] and now - c["beat"] >= 500:
            c["beat"] = now
            self.say(b"")
        for pid, body, at in c["waiting"]:
            if at is None or now - at >= 200:
                out.append(self._packet(0x01 if at is None else 0x05, c["session"], pid, body))
        for w in c["waiting"]:
            if w[2] is None or now - w[2] >= 200:
                w[2] = now
        return out


class OnTheNetwork:
    """A Switcher behind a real UDP port."""

    def __init__(self, switcher, host="127.0.0.1", port=0):
        self.switcher, self.peer = switcher, None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, port))
        self.sock.setblocking(False)
        self.port = self.sock.getsockname()[1]

    def turn(self, now):
        """Takes what has come in and sends what is due.  now in ms."""
        while True:
            try:
                b, self.peer = self.sock.recvfrom(2048)
            except BlockingIOError:
                break
            self.switcher.hears(b, now)
        for b in self.switcher.tick(now):
            if self.peer:
                self.send(b)

    def send(self, b):
        self.sock.sendto(b, self.peer)


def main():
    import queue
    import threading
    sw = Switcher(b"Simulated ATEM")
    net = OnTheNetwork(sw, "", 9910)
    print("A simulated switcher on UDP port 9910.  Type the inputs on program and on preview,\n"
          'like "3 4" or "2,3 4", and Enter; Ctrl-C ends it.')
    lines = queue.Queue()
    threading.Thread(target=lambda: [lines.put(l) for l in sys.stdin], daemon=True).start()
    was = None
    while True:
        net.turn(int(time.monotonic() * 1000))
        hub = net.peer[0] if sw.client and sw.client["open"] else None
        if hub != was:
            print(f"The hub is there: {hub}" if hub else "The hub has gone.", flush=True)
            was = hub
        while not lines.empty():
            program, preview = ([int(x) for x in side.split(",") if x.isdigit()]
                                for side in (lines.get().split() + ["", ""])[:2])
            sw.cut(program, preview)
            print(f"program {program or 'none'}, preview {preview or 'none'}", flush=True)
        time.sleep(0.01)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
