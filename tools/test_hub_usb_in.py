#!/usr/bin/env python3
"""
What the PC sends a hub on USB arrives, also while an update is going through.

2026-12-25, the first updates without a cable on the bench: a quarter of the hub's own
had to be sent twice, and of 43 commands sent meanwhile 10 were lost.  The hub had set
the size of its port's way out, but not of its way in.  That holds 256 bytes unless told
otherwise, and arduino-esp32 (3.3.11, HWCDC.cpp) drops what does not fit without a word:
the app sends an update eight pieces at a time, 1,944 bytes in one go.

A model of that port, with the hub's own parser and receiver behind it and the app's own
sender in front.  How quickly a computer writes and the hub reads is not known, only that
it is uneven; the middle one of the three speeds below loses just what the bench lost.

  1. with 256 bytes: an update takes many times as long, and commands are lost
  2. with the size the sketch asks for: nothing is sent twice and nothing is lost, at any
     of the speeds, beside a stick's stream, and while loop() is held up for half a second
  3. the E-STOP, from the app's own bridge: at once, twice more, never on another link; and
     of what still waits in the app, or is just being sent, no move goes out after it
  4. the sketch asks for the size before the port is opened

Run directly, or via tools/run_tests.sh with the rest.
"""
import ctypes
import logging
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "pc_app"), str(REPO / "tools")]
from comms import fw_update as fu                                     # noqa: E402
from comms.bridge import Bridge                                       # noqa: E402
from comms.protocol import (MOUNT_BROADCAST, AxisGroup, Cmd, build_packet, pkt_e_stop, pkt_get_status,   # noqa: E402
                            pkt_goto_slot, pkt_jog, pkt_set_active_preset)
from fw_sim import PASSWORD, WRITES, Board, made                      # noqa: E402

logging.disable(logging.CRITICAL)                 # the bridge misses a hub that talks
INO = re.sub(r"//[^\n]*", "", (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text(encoding="utf-8"))
ROOM = int(re.search(r"^#define SERIAL_RX_BUF +(\d+)", INO, re.M)[1])
KEY  = fu.key_of(PASSWORD)

SRC = r"""
#include "firmware/shared/protocol.h"
#include <deque>
struct Port { std::deque<uint8_t> q; size_t room; PacketParser parser; };
extern "C" {
Port *made(int room) { Port *p = new Port; p->room = room; pkt_parser_init(&p->parser); return p; }
// The interrupt: a USB packet is here.  With the first byte that does not fit, the rest goes.
void packet(Port *p, const uint8_t *d, int n) {
    for (int i = 0; i < n && p->q.size() < p->room; i++) p->q.push_back(d[i]); }
// loop(): a byte.  1 if a message ends with it, -1 if there is none.
int  byte_read(Port *p, uint8_t *cmd, uint8_t *payload, int *n, int *seq) {
    if (p->q.empty()) return -1;
    const uint8_t b = p->q.front(); p->q.pop_front();
    ParsedPacket k;
    if (!pkt_feed(&p->parser, b, &k)) return 0;
    *cmd = k.cmd; *n = k.payload_len; *seq = k.seq; memcpy(payload, k.payload, k.payload_len);
    return 1; }
}
"""
TMP = tempfile.mkdtemp()
r = subprocess.run(["c++", "-std=gnu++17", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
                    "-x", "c++", "-", "-I", str(REPO), "-o", f"{TMP}/port.so"],
                   input=SRC, capture_output=True, text=True)
assert r.returncode == 0, r.stderr[:3000]
P = ctypes.CDLL(f"{TMP}/port.so")
P.made.restype = ctypes.c_void_p

STEP  = 1 / 16                                   # ms: a USB packet of 64 bytes
SLOW, BENCH, QUICK = (0.3, 320), (0.7, 400), (1.2, 500)      # ms between writes, bytes read a ms


class Run:
    """An update of `blocks` blocks through the port, and what became of everything."""

    def __init__(self, room, speed, blocks=16, commands=20.0, write_ms=45, held_ms=0, seed=1):
        rng = random.Random(seed)
        gap, reads = speed
        image = fu.FwImage.of(made(blocks * 4096 - 700, "amoled"), "amoled")
        board, port = Board(), ctypes.c_void_p(P.made(room))
        send = fu.FwSend(image, KEY, 0x1234)
        sent, came = set(), set()                           # the commands, by their number
        to_go, wire, said = [], b"", []                     # frames, bytes, answers
        t = looked = free = held = until = credit = 0.0
        pace, next_cmd = reads, rng.expovariate(commands / 1000)
        cmd, n, seq, payload = ctypes.c_uint8(), ctypes.c_int(), ctypes.c_int(), (ctypes.c_uint8 * 300)()
        while send.phase != fu.READY:
            assert send.phase != fu.FAILED and t < 120_000, f"after {t / 1000:.0f} s: {send.phase} {send.error}"
            # The app: it looks at each answer, or every 10 ms.
            if (said and said[0][0] <= t) or t - looked >= 10:
                while said and said[0][0] <= t: send.on_state(said.pop(0)[1], t / 1000)
                to_go += [build_packet(0xFE, c, p) for c, p in send.poll(t / 1000)]
                looked = t
            if t >= next_cmd:
                f = build_packet(1, Cmd.JOG, bytes(10)); to_go.append(f)
                sent.add(f[4] << 8 | f[5])
                next_cmd = t + rng.expovariate(commands / 1000)
            # The wire, and the interrupt at its end.
            if not wire and to_go and t >= free: wire = to_go.pop(0)
            if wire:
                P.packet(port, wire[:64], min(64, len(wire))); wire = wire[64:]
                if not wire: free = t + STEP + rng.expovariate(1 / gap)
            # The hub: beside its radio it reads now quicker, now slower.
            if held_ms and board.get(WRITES) == 3: held, held_ms = t + held_ms, 0
            if t >= held:
                if t >= until: pace, until = reads * rng.uniform(0.5, 1.5), t + rng.uniform(0.2, 1.5)
                credit = min(credit, 1) + pace * STEP
                while credit >= 1 and t >= held:
                    credit -= 1
                    got = P.byte_read(port, ctypes.byref(cmd), payload, ctypes.byref(n), ctypes.byref(seq))
                    if got < 0: break
                    if got == 0: continue
                    if cmd.value in (Cmd.FW_DATA, Cmd.FW_CTRL):
                        wrote = board.get(WRITES)
                        board.take(Cmd(cmd.value), bytes(payload[:n.value]), int(t))
                        if board.get(WRITES) != wrote: held = t + write_ms
                    else:
                        came.add(seq.value)
                said += [(max(t, held) + 1.5, a) for a in board.said]
                board.said.clear()
            t += STEP
        assert board.flash() == image.data, "it arrived wrong"
        self.block_s = t / 1000 / blocks
        self.twice   = send.resent / blocks
        self.part    = send.resent / send._count
        self.sent, self.lost = len(sent), len(sent - came)


print("1. a port with 256 bytes:")
runs = [Run(256, BENCH, blocks=30, seed=s) for s in (1, 2, 3)]
block, twice, part = (sum(getattr(r, k) for r in runs) / 3 for k in ("block_s", "twice", "part"))
lost = sum(r.lost for r in runs) / sum(r.sent for r in runs)
# The bench, 331 blocks: 0.317 s, 6.1, 25 %, 10 of 43.
assert 0.2 < block < 0.6 and 4 < twice < 11 and 0.18 < part < 0.38 and 0.12 < lost < 0.45, \
    f"the model is not like the bench: {block:.2f} s, {twice:.1f}, {part:.0%}, {lost:.0%}"
print(f"   a block takes {block:.2f} s, {part:.0%} of the pieces are sent twice, {lost:.0%} of the commands lost;\n"
      f"   on the bench 0.32 s, 25 % and 23 %                                    OK")


print(f"\n2. with the {ROOM} of the sketch:")
WINDOW = fu.FwSend.WINDOW * (fu.PIECE + 6 + 9)
assert ROOM >= WINDOW + 2000, f"{WINDOW} bytes come in one go: that leaves {ROOM - WINDOW} for the rest"
for name, speed in (("slow", SLOW), ("as the bench", BENCH), ("quick", QUICK)):
    for commands, held in ((20.0, 0), (60.0, 500)):
        r = Run(ROOM, speed, commands=commands, held_ms=held)
        assert not r.lost, f"{name}, {commands:.0f} commands a second, held {held} ms: {r.lost} of {r.sent} lost"
        # Held for longer than it waits for an answer, the app asks, and sends the window again.
        assert r.twice * 16 <= (fu.FwSend.WINDOW * 2 if held else 0), f"{name}: {r.twice * 16:.0f} pieces sent twice"
        if not held: assert r.block_s < block / 3, f"{name}: a block takes {r.block_s:.2f} s"
quick = Run(ROOM, BENCH, blocks=30).block_s
print(f"   nothing lost at any speed, nothing sent twice; held up for half a second,\n"
      f"   not one command lost; a block takes {quick:.2f} s                          OK")


print("\n3. the E-STOP:")


class Wire:
    """Stands for the link, and keeps what is written to it, and when."""
    def __init__(self):    self.alive, self.sent = True, []
    def write(self, data): self.sent.append((time.monotonic(), bytes(data)))
    def read(self, n):     time.sleep(0.005); return b""
    def mark_dead(self):   self.alive = False
    def close(self):       self.alive = False
    def when(self, f):     return [t for t, d in self.sent if d == f]


def live(wire):
    b = Bridge()
    b._start(wire)
    return b


def wait(until):
    end = time.monotonic() + 20
    while not until() and time.monotonic() < end: time.sleep(0.01)
    time.sleep(0.3)                                                 # and whatever is one too many


wire = Wire(); b = live(wire)
told = []; b.on_sent(lambda f, t: told.append(f))
stop, jog = pkt_e_stop(MOUNT_BROADCAST), build_packet(1, Cmd.JOG, bytes(10))
t0 = time.monotonic(); out = b.send_immediate(stop); t1 = time.monotonic()
b.send(jog)
wait(lambda: len(wire.when(stop)) >= 3)
at = wire.when(stop)
assert out and at[0] <= t1, "it did not go out at once"
assert len(at) == 1 + len(Bridge.STOP_AGAIN_S) == 3, f"it went out {len(at)} times"
assert all(t >= t0 + s for t, s in zip(at[1:], Bridge.STOP_AGAIN_S)), "they went out all together, and get lost together"
assert len(wire.when(jog)) == 1 and told == [stop, jog], "what is asked of a mount is counted, and one E-STOP is one"
two = [pkt_e_stop(2), pkt_e_stop(MOUNT_BROADCAST)]                  # one mount's, and then everybody's
for f in two: b.send_immediate(f)
wait(lambda: all(len(wire.when(f)) >= 3 for f in two))
assert [len(wire.when(f)) for f in two] == [3, 3], "a second E-STOP took the place of the first"

b.send_immediate(stop := pkt_e_stop(MOUNT_BROADCAST)); other = Wire()
b._start(other); time.sleep(0.5)
assert not other.when(stop), "an E-STOP from before went out on another connection"
other.alive = False
assert not b.send_immediate(pkt_e_stop(MOUNT_BROADCAST)) and not b._stops, "one that could not be sent goes out later"
b._end_link()
print("   out at once, twice more within 0.2 s, and never on another connection OK")


# 2026-12-26: it goes past the queue, and a jog or a recall that was waiting there went out right after it.
# The mount ran on until the next E-STOP, 50 ms later.
def pressed(mount, slow):
    """That E-STOP, pressed while the port is busy (slow) or while the sender holds one thing: what went out."""
    wire = Wire(); b = live(wire)
    before = [pkt_goto_slot(1, 3), pkt_jog(1, 0, 0, 0, 500), pkt_jog(1, 0, 0, 0, 0),
              pkt_set_active_preset(1, AxisGroup.PAN_TILT, 4), pkt_goto_slot(2, 5)] if slow else [pkt_goto_slot(1, 3)]
    busy = b._lock                                  # held while something is being written
    with busy:
        for f in ([pkt_get_status(1)] if slow else []) + before: b.send(f)
        wait(lambda: b._send_queue.qsize() == (len(before) if slow else 0))      # one is in the sender's hands
        stop = threading.Thread(target=b.send_immediate, args=(pkt_e_stop(mount),)); stop.start()
        wait(lambda: b._estops[mount])
        after = pkt_goto_slot(1, 7); b.send(after)
    stop.join()
    wait(lambda: len([d for _, d in wire.sent if d[6] == Cmd.E_STOP]) >= 3 and wire.when(after))
    b._end_link()
    assert wire.when(after), "a recall pressed after the E-STOP is not sent"
    return [f in [d for _, d in wire.sent] for f in before]


said = []
class Keep(logging.Handler):
    def emit(self, r): said.append(r.getMessage())
keep = Keep(); logging.getLogger("comms.bridge").addHandler(keep)
logging.getLogger("comms.bridge").setLevel(logging.INFO); logging.disable(logging.NOTSET)
assert pressed(1, slow=True) == [False, False, True, True, True], "camera 1's moves go out after its E-STOP, or more than those is lost"
assert [s for s in said if s.startswith("E-STOP")] == [f"E-STOP: {c} for cam1 was asked for before it, and is not sent"
                                                       for c in ("GOTO_SLOT", "JOG")], said
logging.disable(logging.CRITICAL)
assert pressed(MOUNT_BROADCAST, slow=True) == [False, False, True, True, False], "a move goes out after the E-STOP of all"
assert pressed(2, slow=True) == [True, True, True, True, False], "camera 2's E-STOP takes camera 1's moves"
assert pressed(1, slow=False) == [False], "a move the sender had already taken goes out after the E-STOP"
print("   a move that still waited in the app is not sent after it, a stop is   OK")


print("\n4. the sketch:")
setup = INO[INO.index("\nvoid setup() {"):]
at = [setup.find(s) for s in ("Serial.setRxBufferSize(SERIAL_RX_BUF);", "Serial.begin(921600);")]
assert 0 < at[0] < at[1] and INO.count("Serial.begin(") == 1, "the port is opened without being told how much to hold"
print("   it asks for them before it opens the port                             OK")

print("\nALL CHECKS PASSED")
