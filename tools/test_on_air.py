"""Which cameras are on air, where: firmware/shared/atem_tally.h, locations.h and on_air.h.

The hub asks the switcher itself, a Blackmagic ATEM, or is told over OSC, and every
screen puts a red or a green border round the cameras.  No ATEM stands on this
desk, so the switcher here is a simulated one (tools/atem_sim.py), written from the
description at docs.openswitcher.org and not from the hub's code.

WHAT THIS TEST IS PROTECTING.

  it only listens           hello and "received" are all it ever sends: nothing in
                            it can switch anything
  the switcher's order      a packet counts when all before it have, and "received"
                            never covers one that is missing, over a network that
                            loses a third of everything and mixes the rest up
  a lie never shows         five seconds without the switcher, no room there, an
                            answer to somebody else, a damaged list: no border,
                            rather than an old one or a wrong one
  it comes back             after the switcher, the network or the hub was away
  the right camera          each on the input that was set for it; red wins over
                            green in the middle of a mix
  the right window          a multiview's windows are where the switcher counts them,
                            however its picture is divided
  each place its own        a second location with a switcher of its own disturbs
                            nothing at the first; one that is removed leaves a gap
  one voice                 with a switcher set, OSC does not count; a test never
                            hides what really is on air
  every screen              hears at each change and every five seconds, and
                            forgets after fifteen

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import ctypes
import pathlib
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
from atem_sim import Switcher, field

cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not cxx:
    print("no C++ compiler — skipping the on-air borders.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

SRC = r"""
#include "firmware/shared/on_air.h"
typedef void (*Say)(int, const uint8_t *, uint16_t);
static Say sayer;
static void send(uint8_t who, const uint8_t *p, uint16_t n) { sayer(who, p, n); }
struct Hub { AtemTally atem[LOC_MAX] = {{0, send}, {1, send}, {2, send}, {3, send}}; OnAir air; };
extern "C" {
void  say_to(Say s) { sayer = s; }
Hub  *make() { return new Hub(); }
void  start(Hub *h, int w, uint32_t now, uint16_t seed) { h->atem[w].start(now, seed); }
void  stop(Hub *h, int w) { h->atem[w].stop(); }
void  poll(Hub *h, int w, uint32_t now) { h->atem[w].poll(now); }
void  packet(Hub *h, int w, const uint8_t *p, uint16_t n, uint32_t now) { h->atem[w].on_packet(p, n, now); }
int   state(Hub *h, int w) { return h->atem[w].state(); }
int   known(Hub *h, int w) { return h->atem[w].known(); }
int   program(Hub *h, int w, uint16_t i) { return h->atem[w].program(i); }
int   preview(Hub *h, int w, uint16_t i) { return h->atem[w].preview(i); }
const char *name(Hub *h, int w) { return h->atem[w].name(); }
int   views(Hub *h, int w) { return h->atem[w].multiviews(); }
int   view(Hub *h, int w, int v, uint16_t *shows) { return h->atem[w].multiview((uint8_t)v, shows); }
int   news(Hub *h, int w) { return h->atem[w].multiview_news(); }
int   set(Hub *h, int i, const uint8_t *p, uint16_t n) { return h->air.set((uint8_t)i, p, n); }
int   remove_(Hub *h, int i) { return h->air.remove((uint8_t)i); }
int   there(Hub *h) { return h->air.there(); }
int   asks(Hub *h, int i) { return h->air.asks((uint8_t)i); }
int   osc_camera(Hub *h, uint8_t cam, int what) { return h->air.osc_camera(cam, what); }
int   osc_inputs(Hub *h, int i, int program, const int *in, int n) { return h->air.osc_inputs((uint8_t)i, program, in, n); }
int   test(Hub *h, int i, uint32_t now) { return h->air.test((uint8_t)i, now); }
int   step(Hub *h, uint32_t now) { return h->air.step(now, h->atem); }
int   who(Hub *h, int i) { return h->air.who((uint8_t)i); }
void  again(Hub *h, uint32_t now) { h->air.again(now); }
void  marks(Hub *h, uint8_t *out) { h->air.marks.pack(out); }
int   report(Hub *h, int i, uint8_t *out) { return h->air.report((uint8_t)i, h->atem, out); }
OnAirHeard *screen() { return new OnAirHeard(); }
void  hear(OnAirHeard *s, const uint8_t *p, uint16_t n, uint32_t now) { s->hear(p, n, now); }
int   of(OnAirHeard *s, uint8_t cam, uint32_t now) { return s->of(cam, now); }
int   says(OnAirHeard *s, uint32_t now) { return s->known(now); }
}
"""
TMP = tempfile.mkdtemp(prefix="onair-")
r = subprocess.run([cxx, "-std=gnu++17", "-O1", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
                    "-x", "c++", "-", "-I", str(REPO), "-o", f"{TMP}/onair.so"],
                   input=SRC, capture_output=True, text=True)
assert r.returncode == 0, r.stderr[:3000]
C = ctypes.CDLL(f"{TMP}/onair.so")
SAY = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint16)
C.make.restype = C.screen.restype = ctypes.c_void_p
C.name.restype = ctypes.c_char_p

OFF, CALLING, FULL, ON = 0, 1, 2, 3
NOBODY, ATEM, OSC, TEST = 0, 1, 2, 4
NONE, PREVIEW, PROGRAM = 0, 1, 2


def u32(v):  return ctypes.c_uint32(v & 0xFFFFFFFF)
def raw(b):  return (ctypes.c_uint8 * max(1, len(b))).from_buffer_copy(b or b"\0")


def settings(ip, inputs=(1, 2, 3, 4, 5), cams=(1, 2, 3, 4, 5), name=b""):
    return bytes(ip) + bytes(cams) + struct.pack(">5H", *inputs) + name


class Hub:
    """The hub's pieces, on a clock that starts anywhere.  w: which switcher."""
    def __init__(self, t0=0):
        self.x, self.t0, self.sent = ctypes.c_void_p(C.make()), t0, []

    def _do(self, f, *a):
        # Kept for the length of the call: ctypes does not keep it.
        cb = SAY(lambda w, p, n: self.sent.append((w, bytes(p[:n]))))
        C.say_to(cb)
        return f(self.x, *a)

    def t(self, ms):                   return u32(self.t0 + ms)
    def start(self, ms, seed=77, w=0): self._do(C.start, w, self.t(ms), ctypes.c_uint16(seed))
    def poll(self, ms, w=0):           self._do(C.poll, w, self.t(ms))
    def packet(self, b, ms, w=0):      self._do(C.packet, w, raw(b), ctypes.c_uint16(len(b)), self.t(ms))
    def step(self, ms):                return bool(C.step(self.x, self.t(ms)))
    def again(self, ms):               C.again(self.x, self.t(ms))
    def test(self, ms, i=0):           return bool(C.test(self.x, i, self.t(ms)))
    def stop(self, w=0):               C.stop(self.x, w)
    def osc(self, cam, what):          return bool(C.osc_camera(self.x, ctypes.c_uint8(cam), what))
    def bus(self, program, *ins, i=0): return bool(C.osc_inputs(self.x, i, int(program),
                                                                (ctypes.c_int * max(1, len(ins)))(*ins), len(ins)))
    def take(self, b, i=0):            return bool(C.set(self.x, i, raw(b), ctypes.c_uint16(len(b))))
    def set(self, ip, *a, i=0, **k):   return self.take(settings(ip, *a, **k), i)
    def remove(self, i):               return bool(C.remove_(self.x, i))
    state = property(lambda s: C.state(s.x, 0))
    known = property(lambda s: bool(C.known(s.x, 0)))
    name  = property(lambda s: C.name(s.x, 0).decode())
    there = property(lambda s: [i for i in range(4) if C.there(s.x) >> i & 1])

    def on(self, inputs=range(1, 21), w=0):
        return ([i for i in inputs if C.program(self.x, w, ctypes.c_uint16(i))],
                [i for i in inputs if C.preview(self.x, w, ctypes.c_uint16(i))])

    def views(self, w=0):
        out, shows = [], (ctypes.c_uint16 * 16)()
        for v in range(C.views(self.x, w)):
            layout = C.view(self.x, w, v, shows)
            out.append((layout, list(shows)))
        return out

    def marks(self):
        out = (ctypes.c_uint8 * 9)()
        C.marks(self.x, out)
        return struct.unpack(">BII", bytes(out))

    def cams(self):
        who, pgm, pvw = self.marks()
        return who, [c + 1 for c in range(32) if pgm >> c & 1], [c + 1 for c in range(32) if pvw >> c & 1]

    def report(self, i=0):
        out = (ctypes.c_uint8 * 128)()
        return bytes(out[:C.report(self.x, i, out)])


class Net:
    """Between the hub and a switcher, its number w: it loses, delays and mixes up, both
    ways."""
    def __init__(self, hub, sw, loss=0.0, spread=0, seed=1, room=64, w=0):
        self.hub, self.sw, self.loss, self.spread, self.w = hub, sw, loss, spread, w
        self.rng, self.wire, self.now, self.room, self.cut = random.Random(seed), [], 0, room, False

    def put(self, to, b):
        if self.cut or self.rng.random() < self.loss:
            return
        self.wire.append((self.now + 1 + (self.rng.randrange(self.spread) if self.spread else 0),
                          self.rng.random() if self.spread else len(self.wire), to, b))

    def run(self, ms, every=5, each=None):
        end = self.now + ms
        while self.now < end:
            self.now += every
            due = sorted(w for w in self.wire if w[0] <= self.now)
            self.wire = [w for w in self.wire if w[0] > self.now]
            for _, _, to, b in [w for w in due if w[2] == "sw"] + [w for w in due if w[2] == "hub"][:self.room]:
                if to == "hub": self.hub.packet(b, self.now, self.w)
                else:           self.sw.hears(b, self.now)
            self.hub.poll(self.now, self.w)
            for w, b in self.hub.sent:
                if w == self.w: self.put("sw", b)
            self.hub.sent = [m for m in self.hub.sent if m[0] != self.w]
            for b in self.sw.tick(self.now):
                self.put("hub", b)
            if each:
                each(self.now)


def together(t0=0, **net):
    hub, sw = Hub(t0), Switcher()
    n = Net(hub, sw, **net)
    hub.start(0)
    return hub, sw, n


# ---------------------------------------------------------------------------
print("1. The switcher says what is on program and on preview:")
hub, sw, net = together()
assert hub.state == CALLING and not hub.known, "it knows before anybody has said anything"
net.run(300)
assert hub.state == ON and hub.known, f"not connected after 0.3 s: {hub.state}"
assert hub.on() == ([1], [2]), hub.on()
assert hub.name == "ATEM 2 M/E Constellation HD", hub.name
seen = []
for pgm, pvw in (({2}, {1}), ({2, 3}, {3}), ({7}, {8, 24}), (set(), set()), ({1000, 10010}, {2001}), ({5}, {6})):
    sw.cut(pgm, pvw)
    net.run(25)
    seen.append(hub.on(range(1, 25)))
assert seen == [([2], [1]), ([2, 3], [3]), ([7], [8, 24]), ([], []), ([], []), ([5], [6])], seen
print(f"  ✓ {hub.name}: connected within 0.3 s, and each of 6 cuts there within 25 ms")
net.run(60_000)
assert hub.known and hub.on() == ([5], [6]) and sw.client["session"] == 0x8001, "it did not stay connected"
print("  ✓ a minute in which nothing changes: still the same connection, and still known")
assert not sw.bad, f"it sent the switcher something else: {sw.bad[0].hex()}"
print("  ✓ hello and \"received\" are all it ever sent")

# ---------------------------------------------------------------------------
print("\n2. Over a network that loses packets and mixes them up:")
for loss, spread, room in ((0.10, 0, 64), (0.33, 30, 64), (0.05, 30, 6), (0.33, 60, 6)):
    late, wrong = [], 0
    for seed in range(8):
        hub, sw, net = together(loss=loss, spread=spread, seed=seed, room=room)
        rng = random.Random(seed)
        for k in range(400):
            net.run(100)
            if hub.known:
                break
        assert hub.known, f"loss {loss}, round {seed}: not connected after {net.now / 1000:.0f} s"
        late.append(net.now)
        history = [(sorted(sw.program), sorted(sw.preview))]
        for k in range(30):
            sw.cut({rng.randrange(1, 21)}, {rng.randrange(1, 21)})
            history.append((sorted(sw.program), sorted(sw.preview)))
            at = history.index(hub.on()) if hub.known and hub.on() in history else None
            net.run(rng.choice((20, 200, 700)))
            if hub.known and hub.on() not in history:
                wrong += 1
        net.run(6000)
        assert hub.known and hub.on() == history[-1], \
            f"loss {loss}, round {seed}: it shows {hub.on()}, the switcher has {history[-1]}"
        assert not sw.bad, "something else was sent"
    assert not wrong, f"loss {loss}: {wrong} times it showed what never was"
    print(f"  ✓ {loss * 100:.0f} % lost{', mixed up' if spread else ''}{', 6 at a time' if room < 64 else ''}: "
          f"known after {max(late) / 1000:.1f} s at worst; it never showed anything that was not so, and "
          f"the last cut always came through")


hub, sw, net = together()
net.run(300)
base = sw.client["id"]
sw.cut({3}, {4}); sw.cut({5}, {6}); sw.cut({7}, {8})
three = sw.tick(net.now)
hub.packet(three[0], net.now); hub.packet(three[2], net.now)
acks = [struct.unpack(">H", b[4:6])[0] for _, b in hub.sent]
assert hub.on() == ([3], [4]), f"it took one that came too early: {hub.on()}"
assert acks == [base + 1], f"it said it had {acks}; of {base + 1}, {base + 2}, {base + 3} the second is missing"
hub.packet(three[1], net.now); hub.packet(three[2], net.now)
assert hub.on() == ([7], [8]), hub.on()
hub.sent = []
hub.packet(three[0], net.now)
assert hub.on() == ([7], [8]) and [struct.unpack(">H", b[4:6])[0] for _, b in hub.sent] == [base + 3], \
    "an old one again: it has to be told so, and not to count a second time"
print("  ✓ one missing in the middle: what came after it waits, and it is not said to be there; "
      "an old one again is not taken twice")

# The numbers go to 32767 and start again at 0.
hub, sw, net = together()
original = sw.hears
def high(b, now, sw=sw):
    original(b, now)
    if sw.client and not sw.client["open"] and sw.out:
        sw.client["id"] = 0x7FF0
        sw.out[-1] = sw._packet(0x02, sw.client["hello"], 0x7FF0, b"\x02" + bytes(7))
sw.hears = high
net.run(300)
assert hub.known and hub.on() == ([1], [2]), "not connected when the numbers start high"
for k in range(40):
    sw.cut({k % 20 + 1}, {(k + 7) % 20 + 1})
    net.run(20)
    assert hub.on() == ([k % 20 + 1], [(k + 7) % 20 + 1]), f"cut {k}, number {sw.client['id']}: {hub.on()}"
assert sw.client["id"] < 0x100, "the numbers never started again"
print("  ✓ past number 32767, where they start again at 0")

# ---------------------------------------------------------------------------
print("\n3. It shows nothing rather than something old or wrong:")
hub, sw, net = together()
net.run(300)
net.cut = True
gone = []
net.run(8000, each=lambda t: gone.append(t) if not hub.known and not gone else None)
assert gone and 4500 <= gone[0] - 300 <= 5600, f"the network away: gone after {gone} ms"
assert hub.on() == ([], []) and hub.state == CALLING, "it still says something"
net.cut = False
back = net.now
net.run(6000, each=lambda t: gone.append(t) if hub.known and len(gone) == 1 else None)
assert len(gone) == 2 and gone[1] - back <= 5500, f"back after {gone[1:]} ms"
assert hub.on() == ([1], [2])
print(f"  ✓ the network away: no borders after {(gone[0] - 300) / 1000:.1f} s; "
      f"back {(gone[1] - back) / 1000:.1f} s after the network")

hub, sw, net = together()
net.run(300)
sw.dead = True
net.run(120_000)
hellos = net.now
assert not hub.known and hub.state == CALLING
sw2 = Switcher(); sw2.program, sw2.preview = {4}, {5}
net.sw = sw2
net.run(6000)
assert hub.known and hub.on() == ([4], [5]), "the switcher restarted, and it did not come back"
print("  ✓ the switcher off for two minutes: connected again within 6 s, with what is on now")

# One packet that never gets through, however often it is sent, and all the others do.
hub, sw, net = together()
net.run(300)
never = (sw.client["id"] + 1) & 0x7FFF
through = net.put
net.put = lambda to, b: to == "hub" and b[0] >> 3 & 1 and struct.unpack(">H", b[10:12])[0] == never or through(to, b)
was = sw.client["hello"]
for _ in range(8):
    sw.cut({9}, {10})
    net.run(500)
assert hub.on() == ([1], [2]), hub.on()
net.run(2200)
assert sw.client and sw.client["hello"] != was and hub.on() == ([9], [10]), \
    f"one packet that never comes, for 6 s, and the hub goes on waiting for it: {hub.on()}"
print("  ✓ one packet that never gets through: after 5 s it connects anew")

hub, sw, net = together()
sw.full = True
net.run(500)
assert hub.state == FULL and not hub.known, f"no room: {hub.state}"
states = set()
sent = []
put = net.put
net.put = lambda to, b: (sent.append(net.now) if to == "sw" else None, put(to, b))[1]
net.run(60_000, each=lambda t: states.add(hub.state))
assert states == {FULL}, f"it says {states} while there is no room"
assert len(sent) <= 5, f"a switcher without room was asked {len(sent)} times in a minute"
sw.full = False
net.run(16_000)
assert hub.known, "room again, and it did not come back"
sw.full = True; sw.client = None
net.run(8000)
assert hub.state == FULL
sw.dead = True
net.run(30_000)
assert hub.state == CALLING, "switched off, it still says there is no room"
print("  ✓ no room for another device: it says so, asks four times a minute, and connects when there is")

hub, sw, net = together()
net.run(300)
sw.out.append(sw._packet(0x02, sw.client["hello"], 0, b"\x04" + bytes(7)))
net.run(20)
assert not hub.known and hub.state == CALLING, "told to start again, it goes on as before"
net.run(2500)
assert hub.known and sw.client["session"] == 0x8002, "told to start again, it did not"
print("  ✓ told to start again: it does")

hub, sw, net = together()
net.run(300)
good = sw.tally()
def hurt(b):
    sw.say(b); net.run(20)
hurt(field(b"TlSr", struct.pack(">H", 200) + b"\x00\x05\x01"))          # says 200, has 1
hurt(field(b"TlSr", b"\x00"))
hurt(field(b"TlSr", b""))
hurt(struct.pack(">HH4s", 7, 0, b"TlSr") + bytes(8))                     # shorter than its own head
hurt(struct.pack(">HH4s", 0, 0, b"TlSr") + bytes(8))
hurt(struct.pack(">HH4s", 900, 0, b"TlSr") + struct.pack(">HHB", 1, 5, 1))  # longer than the packet
hurt(b"\x00\x09\x00")
assert hub.on() == ([1], [2]) and hub.known, f"damaged lists: {hub.on()}"
for b in (b"", b"\x08", bytes(12), b"\x08\x0c" + bytes(9), b"\x0f\xff" + bytes(30), b"\x08\x14" + bytes(10)):
    hub.packet(b, net.now)
rng = random.Random(5)
for k in range(20_000):
    b = bytearray(rng.randbytes(rng.choice((12, 20, 40, 200))))
    b[0], b[1] = (b[0] & 0xE8) | len(b) >> 8, len(b) & 0xFF              # never a hello
    b[10:12] = struct.pack(">H", (sw.client["id"] + 1000) % 0x8000)      # nor the next number
    hub.packet(bytes(b), net.now)
hub.sent = []
sw.cut({9}, {10})
net.run(20)
assert hub.on() == ([9], [10]), f"after the damaged ones: {hub.on()}"
print("  ✓ damaged lists and 20,000 packets of noise: what it had stays, and the next cut is right")

# The same with a compiler's own guard on every byte that is read: packets that are in
# order, so that they are looked into, and full of nonsense.
FUZZ = r"""
#include "firmware/shared/on_air.h"
#include <cstdio>
#include <cstdlib>
int main() {
    static unsigned hellos, acks;
    static uint16_t session;
    auto to = [](uint8_t, const uint8_t *p, uint16_t n) { if (n == 20) { hellos++; session = (p[2] << 8) | p[3]; } else acks++; };
    AtemTally all[LOC_MAX] = { {0, to}, {1, to}, {2, to}, {3, to} }, &a = all[0];
    OnAir air;
    uint16_t *shows = new uint16_t[ATEM_FIELDS];
    uint8_t  *rep   = new uint8_t[LOC_REPORT_HEAD + ATEM_NAME_LEN + LOC_SETTINGS_MAX];
    srand(7);
    a.start(0, 5);
    uint8_t yes[20] = { 0x10, 20, (uint8_t)(session >> 8), (uint8_t)session };
    yes[12] = 2;
    a.on_packet(yes, 20, 0);
    uint16_t id = 0, best = 0;
    for (int k = 0; k < 400000; k++) {
        const uint16_t n = 12 + rand() % 120;
        uint8_t *b = (uint8_t *)malloc(n);              // exactly as long as it is
        for (int i = 0; i < n; i++) b[i] = rand() % 3 ? rand() % 24 : rand();
        id = (id + 1) & 0x7FFF;
        b[0] = 0x08 | (n >> 8); b[1] = (uint8_t)n; b[10] = id >> 8; b[11] = (uint8_t)id;
        if (n >= 26 && k % 8) {                         // a name it looks into, and a likely length
            static const char *NAMES[8] = { "", "_pin", "TlSr", "_ver", "_MvC", "MvPr", "MvIn", "MvIn" };
            memcpy(b + 16, NAMES[k % 8], 4);
            const int len = k % 3 ? n - 12 : 8 + rand() % (n - 12);
            b[12] = len >> 8; b[13] = (uint8_t)len;
        }
        a.on_packet(b, n, k / 100);
        free(b);
        const uint16_t len = rand() % (LOC_SETTINGS_MAX + 4);
        uint8_t *set = (uint8_t *)malloc(len + 1);
        for (int i = 0; i < len; i++) set[i] = i < 4 ? i == 0 : i < 9 ? rand() % 22 : rand() % 3 ? 'A' + rand() % 60 : rand();
        air.set(rand() % 6, set, len);
        free(set);
        if (rand() % 9 == 0) air.remove(rand() % 6);
        for (uint8_t v = 0; v < 5; v++) a.multiview(v, shows);
        air.step(k, all);
        for (uint8_t i = 0; i < LOC_MAX; i++) {
            if (!air.is(i)) continue;
            const uint16_t r = air.report(i, all, rep);
            if (r > best) best = r;
        }
    }
    printf("%u %u %d %u\n", hellos, acks, a.known(), best);
}
"""
r = subprocess.run([cxx, "-std=gnu++17", "-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    "-x", "c++", "-", "-I", str(REPO), "-o", f"{TMP}/fuzz"], input=FUZZ, capture_output=True, text=True)
if r.returncode:
    print("  (this compiler has no address sanitizer: the 400,000 damaged packets are left out)")
else:
    r = subprocess.run([f"{TMP}/fuzz"], capture_output=True, text=True, timeout=100)
    assert r.returncode == 0, f"it read or wrote outside a packet:\n{r.stderr[:1500]}"
    hellos, acks, known, longest = map(int, r.stdout.split())
    assert (hellos, acks, known) == (1, 400_001, 1), r.stdout
    print("  ✓ 400,000 packets in order and full of nonsense: never a byte read outside one")

hub = Hub()
hub.start(0, seed=0x1234)
hello = struct.unpack(">H", hub.sent[0][1][2:4])[0]
hub.packet(sw._packet(0x02, hello + 1, 0, b"\x02" + bytes(7)), 10)
hub.packet(sw._packet(0x01, 0x8005, 1, sw.tally()), 11)
assert hub.state == CALLING and not hub.known, "it took an answer to somebody else, or from before"
hub.packet(sw._packet(0x02, hello, 0, b"\x02" + bytes(7)), 12)
assert hub.state == ON and not hub.known, "connected, and it says what is on air before it was told"
print("  ✓ an answer to somebody else, or packets from before a restart: not taken")

hub, sw, net = together(t0=0xFFFFFFFF - 3000)
net.run(300)
for k in range(12):
    net.run(1000)
    assert hub.known, f"lost it {net.now} ms in, where the clock starts again at 0"
print("  ✓ across the hub's 49.7 days, where its clock starts again at 0")

# ---------------------------------------------------------------------------
print("\n4. Which camera that is:")
hub, sw, net = together()
assert hub.set((192, 168, 10, 240), (3, 3, 0, 24, 1))
net.run(300)
def marks(pgm, pvw):
    sw.cut(pgm, pvw); net.run(50); hub.step(net.now)
    return hub.cams()
assert marks({3}, {24}) == (ATEM, [1, 2], [4]), hub.cams()
assert marks({1, 24}, {24, 2}) == (ATEM, [4, 5], [4]), hub.cams()
assert marks({0, 2, 5, 7}, {1000, 12}) == (ATEM, [], []), hub.cams()
assert hub.set((192, 168, 10, 240), (3, 3, 0, 24, 1), (20, 7, 1, 0, 9))
assert marks({3, 24}, {1}) == (ATEM, [7, 20], [9]), hub.cams()
print("  ✓ by the input set for each: two on one input, one on none, and by its own number; black, "
      "bars and inputs without a camera are nobody's")
s = ctypes.c_void_p(C.screen())
def hear(m, t): C.hear(s, raw(m), ctypes.c_uint16(len(m)), u32(t))
def of(cam, t): return C.of(s, ctypes.c_uint8(cam), u32(t))
hear(struct.pack(">BII", ATEM, 0b01010, 0b01100), 1000)
assert [of(c, 1000) for c in range(0, 6)] == [NONE, NONE, PROGRAM, PREVIEW, PROGRAM, NONE], "red wins over green"
hear(struct.pack(">BII", ATEM, 1 << 31, 1 << 19), 1000)
assert of(32, 1000) == PROGRAM and of(20, 1000) == PREVIEW and of(33, 1000) == NONE
def says(t): return bool(C.says(s, u32(t)))
assert of(32, 990) == PROGRAM and says(990), "a clock read a moment before the message came"
assert says(1000) and says(15_999) and of(32, 15_999) == PROGRAM, "forgotten too early"
assert of(32, 16_000) == NONE and not says(16_000), "somebody says, for 15 s after the last word"
hear(struct.pack(">BII", ATEM, 0, 0), 17_000)
assert says(17_000) and of(1, 17_000) == NONE, "none of the cameras is up, and that is known"
hear(struct.pack(">BII", ATEM, 1, 0)[:8], 18_000)
assert of(1, 18_000) == NONE and says(31_999) and not says(32_000), "it took a message that was cut short"
hear(struct.pack(">BII", NOBODY, 0xFF, 0xFF), 20_000)
assert of(1, 20_000) == NONE and not says(20_000), "nobody says, and it shows a border"
# The last word it heard, and then none for weeks: it has gone, and does not come back when
# the clock is half way round, or all the way.
DAY = 86_400_000
for looks in ([16_000], []):                    # somebody looked in between, or nobody
    for later in (1 * DAY, 25 * DAY, 49 * DAY, 2**32 - 30_000, 2**32, 2**32 + 10_000, 2**32 + 5 * DAY):
        hear(struct.pack(">BII", ATEM, 1, 0), 40_000)
        assert of(1, 40_000) == PROGRAM
        for t in looks: assert of(1, 40_000 + t) == NONE and not says(40_000 + t)
        if looks or later < 2**32 - 60_000:
            assert of(1, 40_000 + later) == NONE and not says(40_000 + later), \
                f"a border from {later / DAY:.1f} days ago"
hear(struct.pack(">BII", ATEM, 1, 0), 0xFFFFFFFF - 1000)
assert of(1, 2000) == PROGRAM and of(1, 14_100) == NONE
print("  ✓ red wins over green; a screen that hears nothing for 15 s shows nothing")
hub.set((192, 168, 10, 240), (3, 3, 0, 1000, 1), (20, 7, 1, 0, 9), b"Concert hall")
before = hub.report()
ip = (1, 2, 3, 4)
for bad in (b"", bytes(ip), settings(ip)[:-1], settings(ip, name=b"x" * 17), settings(ip, name=b"a\nb"),
            settings(ip, cams=(1, 2, 3, 2, 5)), settings(ip, cams=(1, 2, 3, 4, 21))):
    assert not hub.take(bad), f"it took settings that make no sense: {bad.hex()}"
assert not hub.take(settings(ip), 4), "a fifth location"
assert hub.report() == before == bytes((0, 1, 1, ON, ATEM, 27)) + b"ATEM 2 M/E Constellation HD" + \
    bytes((192, 168, 10, 240, 20, 7, 1, 0, 9)) + struct.pack(">5H", 3, 3, 0, 1000, 1) + b"Concert hall", hub.report()
assert Hub().report() == bytes((0, 1, 0, OFF, NOBODY, 0)) + settings((0, 0, 0, 0)), "a new hub: camera 3 on input 3"
print("  ✓ damaged settings change nothing; what the hub answers is what was set, and the switcher's name")

# ---------------------------------------------------------------------------
print("\n5. Told over OSC, by something that knows:")
hub = Hub()
assert not hub.step(0) and not hub.step(60_000) and hub.cams() == (NOBODY, [], []), "borders out of nothing"
assert hub.osc(2, PROGRAM) and hub.osc(3, PREVIEW) and hub.step(60_001)
assert hub.cams() == (OSC, [2], [3]), hub.cams()
hub.osc(3, PROGRAM); hub.osc(2, NONE); hub.osc(1, PREVIEW)
assert hub.step(60_100) and hub.cams() == (OSC, [3], [1]), hub.cams()
assert not hub.osc(0, PROGRAM) and not hub.osc(21, PROGRAM), "a camera that is not there"
print("  ✓ camera by camera")
hub.set((0, 0, 0, 0), (11, 12, 13, 14, 15))
assert hub.step(60_200) and hub.cams() == (NOBODY, [], []), "new settings, and it still shows the old"
assert hub.bus(True, 12) and hub.bus(False, 11, 13, 99, 0, -1)
assert hub.step(60_300) and hub.cams() == (OSC, [2], [1, 3]), hub.cams()
assert hub.bus(True) and hub.step(60_400) and hub.cams() == (OSC, [], [1, 3]), "nobody on program"
print("  ✓ or all the inputs on program and on preview at once, through the same setting")
hub.set((10, 0, 0, 9), (1, 2, 3, 0, 5))
assert not hub.osc(1, PROGRAM) and not hub.bus(True, 1), "with a switcher set, OSC counts too"
assert hub.step(60_500) and hub.cams() == (NOBODY, [], []), "a switcher that does not answer, and there is a border"
assert hub.osc(4, PREVIEW) and hub.step(60_600) and hub.cams() == (OSC, [], [4]), "a camera on none of its inputs"
print("  ✓ with a switcher's address set it is asked, and only it, about all the cameras on its inputs")

# ---------------------------------------------------------------------------
print("\n6. When it is said:")
hub = Hub(0xFFFFFFFF - 30_000)
hub.osc(1, PROGRAM)
said = []
for t in range(0, 60_000, 5):
    if t in (12_000, 12_005, 12_010, 12_015):
        hub.osc(2 + (t - 12_000) // 5, PREVIEW if t == 12_010 else PROGRAM)
    if t == 30_020: hub.again(t)
    if hub.step(t): said.append(t)
assert said[0] == 0 and 12_000 in said, said
burst = [t for t in said if 12_000 < t < 12_100]
assert burst == [12_040], f"four changes within 15 ms went out at {burst}"
assert hub.cams() == (OSC, [1, 2, 3, 5], [4]), hub.cams()
assert 30_020 in said, "somebody new had to wait for it"
gaps = [b - a for a, b in zip(said, said[1:])]
assert max(gaps) == 5000 and min(gaps) >= 40, f"between two of them {min(gaps)} to {max(gaps)} ms"
print("  ✓ at once at a change, changes within 40 ms as one, every 5 s, and for somebody new at once")

# ---------------------------------------------------------------------------
print("\n7. The test without a switcher:")
def steps_of(hub, t0, i=0):
    assert hub.test(t0, i)
    steps = []
    for t in range(t0, t0 + 11_000, 10):
        if hub.step(t) and (not steps or steps[-1][1] != hub.cams()): steps.append((t - t0, hub.cams()))
    return steps
want = [(TEST, [], [1]), (TEST, [1], [2]), (TEST, [2], [3]), (TEST, [3], [4]), (TEST, [4], [5]), (TEST, [5], []),
        (NOBODY, [], [])]
hub = Hub()
steps = steps_of(hub, 1000)
assert [c for _, c in steps] == want and [t for t, _ in steps] == [1000 * k for k in range(7)], steps
hub.set((0, 0, 0, 0), cams=(7, 0, 20, 0, 0))
steps = steps_of(hub, 20_000)
assert [c for _, c in steps] == [(TEST, [], [7]), (TEST, [7], [20]), (TEST, [20], []), (NOBODY, [], [])], steps
hub.set((0, 0, 0, 0), cams=(0, 0, 0, 0, 0))
assert not hub.test(40_000), "a location without cameras, and it tests them"
print("  ✓ every camera green, then red, for a second each, and then nothing again")
hub = Hub(); hub.osc(2, PROGRAM); hub.step(20_000)
assert not hub.test(20_001), "a test over what really is on air"
hub, sw, net = together(); hub.set((10, 0, 0, 9)); net.run(300); hub.step(net.now)
assert not hub.test(net.now)
hub = Hub(); hub.set((10, 0, 0, 9)); hub.step(0)
assert hub.test(5) and hub.step(5) and hub.cams() == want[0], "no answer from the switcher: the test is what one wants then"
hub.osc(1, PROGRAM); hub.set((0, 0, 0, 0)); hub.osc(4, PREVIEW)
assert hub.step(1500) and hub.cams() == (OSC, [], [4]), "somebody says what is on air, and the test goes on"
print("  ✓ never over what a switcher or OSC says")

# ---------------------------------------------------------------------------
print("\n8. What is where in its multiviews:")
hub, sw, net = together()
net.run(300)
TOP = [10011, 0, 10010, 0, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8]
ALL = [10021, 10020, *range(9, 21), 6000, 3010]
assert hub.views() == [(0x0C, TOP), (0x0F, ALL)], hub.views()
news = C.news(hub.x, 0)
net.run(5000)
assert C.news(hub.x, 0) == news, "something new, and nothing has changed"
# As one of the two real ones is set up: what its large windows cover is still set there.
sw.arrange(0, 0x0C, [10020, 14, 10010, 0, 15, 6000, 11, 12, 13, 14, 16, 8002, 15, 6000, 11, 7001]); net.run(50)
assert hub.views()[0] == (0x0C, [10020, 0, 10010, 0, 0, 0, 0, 0, 13, 14, 16, 8002, 15, 6000, 11, 7001]), hub.views()[0]
assert C.news(hub.x, 0) != news
sw.arrange(0, 0x01, range(1, 17)); net.run(50)               # only the top left quarter divided
assert hub.views()[0] == (0x01, [1, 2, 3, 0, 5, 6, 0, 0, 9, 0, 11, 0, 0, 0, 0, 0]), hub.views()[0]
sw.arrange(1, 0x0F, range(101, 117)); net.run(50)
assert hub.views()[1] == (0x0F, list(range(101, 117))), hub.views()[1]
print("  ✓ up to 16, each where the switcher counts it; what a large one covers is not there")
hub, sw, net = together()                                    # an older model: 10 windows, not 16
sw.version, sw.windows, sw.views = (2, 28), 10, [(0x0C, [10011, 10010, 1, 2, 3, 4, 5, 6, 7, 8])]
net.run(300)
assert hub.views() == [(0x0C, TOP)], hub.views()
sw.arrange(0, 0x03, [10011, 10010, 1, 2, 3, 4, 5, 6, 7, 8]); net.run(50)
assert hub.views() == [(0x03, [1, 2, 3, 4, 5, 6, 7, 8, 10011, 0, 10010, 0, 0, 0, 0, 0])], hub.views()
hub, sw, net = together()
sw.version, sw.windows, sw.views = (2, 27), 10, [(0x01, [10011, 10010, 1, 2, 3, 4, 5, 6, 7, 8])]
net.run(300)
assert hub.known and hub.views() == [], "software from before 8.0 counts its layouts differently"
print("  ✓ an older one with two large windows and eight small ones as well; from before software 8.0, not")
hub, sw, net = together(); net.run(300)
hub.start(net.now + 10)
assert hub.views() == [], "another switcher, and it still has the last one's"

# ---------------------------------------------------------------------------
print("\n9. Two places, each with its own switcher:")
hub = Hub()
hall, foyer = Switcher(), Switcher(b"ATEM Mini")
a, b = Net(hub, hall), Net(hub, foyer, w=1)
hub.set((10, 0, 0, 1), (3, 4, 5, 6, 7), name=b"Concert hall")
assert hub.there == [0] and hub.set((10, 0, 0, 2), (1, 2, 1, 0, 0), (6, 7, 3, 0, 0), b"Foyer", i=1) and hub.there == [0, 1]
def both(ms):
    for _ in range(ms // 5):
        a.run(5); b.run(5); hub.step(a.now)
hub.start(0, w=0); both(5); hub.start(5, w=1); both(300)
hall.cut({3}, {4}); foyer.cut({2}, {1}); both(60)
assert hub.cams() == (ATEM, [1, 7], [2, 3, 6]), hub.cams()
hall.cut({5}, {4}); both(60)
assert hub.cams() == (ATEM, [3, 7], [2, 3, 6]), "camera 3 is on both: on air here, on preview there"
hear(struct.pack(">BII", *hub.marks()), 0)
assert of(3, 0) == PROGRAM, "and red wins"
assert [C.who(hub.x, i) for i in range(3)] == [ATEM, ATEM, NOBODY]
assert hub.report(1) == bytes((1, 3, 1, ON, ATEM, 9)) + b"ATEM Mini" + settings((10, 0, 0, 2), (1, 2, 1, 0, 0), (6, 7, 3, 0, 0), b"Foyer")
foyer.dead = True; both(6000)
assert hub.cams() == (ATEM, [3], [2]) and C.who(hub.x, 1) == NOBODY, hub.cams()
print("  ✓ each camera by its own; one switcher gone, the other's borders stay")
assert hub.test(a.now, 1) and not hub.test(a.now, 0), "where nobody says, a test; where the switcher does, none"
both(60)
assert hub.cams() == (ATEM | TEST, [3], [2, 6]), hub.cams()
both(4000)
assert hub.cams() == (ATEM, [3], [2]), hub.cams()
assert not hub.osc(7, PROGRAM) and not hub.bus(True, 2, i=1) and hub.osc(12, PROGRAM); both(60)
assert hub.cams() == (ATEM | OSC, [3, 12], [2]), hub.cams()
print("  ✓ a test, or OSC, for one place while the other is on air")
hub.set((0, 0, 0, 0), (1, 2, 3, 0, 0), (6, 7, 8, 0, 0), i=2)
assert hub.bus(True, 1, 3, i=2) and hub.bus(False, 9, i=2); both(60)
assert hub.cams() == (ATEM | OSC, [3, 8, 12], [2]), "camera 6 is on an input of the foyer's switcher, which is asked"
assert C.who(hub.x, 2) == OSC and hub.there == [0, 1, 2]
assert hub.remove(1) and hub.there == [0, 2] and not hub.remove(1), hub.there
assert hub.remove(0) and hub.there == [2] and not hub.remove(2), "the last one is gone too"
assert hub.report(2)[:2] == bytes((2, 4)), "another number than before"
print("  ✓ one that is removed leaves a gap, and the last one stays")
hub = Hub()
hub.set((10, 0, 0, 1), name=b"Hall"); hub.set((10, 0, 0, 3), i=1); hub.set((10, 0, 0, 1), (9, 0, 0, 0, 0), (8, 0, 0, 0, 0), i=3)
assert [C.asks(hub.x, i) for i in range(4)] == [0, 1, 2, 0], "two places on one switcher: asked once"
sw = Switcher(); net = Net(hub, sw); hub.start(0); net.run(300); sw.cut({9}, {2}); net.run(50); hub.step(net.now)
assert hub.cams() == (ATEM, [8], [2]) and hub.report(3)[3] == ON, hub.cams()
print("  ✓ two places on one switcher: it is asked once, for both")

# ---------------------------------------------------------------------------
print("\n10. The PC app's copy, pc_app/comms/on_air.py and locations.py, says the same:")
sys.path.insert(0, str(REPO / "pc_app"))
from comms import locations as lo, on_air as pc
from comms.protocol import Cmd, PacketReader
DEF = {k: int(v.rstrip("UL")) for f in ("on_air.h", "atem_tally.h", "locations.h")
       for k, v in re.findall(r"^(?:#define\s+|    )(\w+)\s*=?\s*(\d+(?:UL)?)\b",
                              (REPO / "firmware/shared" / f).read_text(), re.M)}
same = {"ONAIR_NOBODY": pc.NOBODY, "ONAIR_ATEM": pc.ATEM, "ONAIR_OSC": pc.OSC, "ONAIR_TEST": pc.TEST,
        "ONAIR_OFF": pc.OFF, "ONAIR_PREVIEW": pc.PREVIEW, "ONAIR_PROGRAM": pc.PROGRAM,
        "ONAIR_MARKS_LEN": pc.MARKS_LEN, "ONAIR_OLD_MS": pc.OLD_S * 1000,
        "LOC_OP_ASK": lo.OP_ASK, "LOC_OP_SET": lo.OP_SET, "LOC_OP_REMOVE": lo.OP_REMOVE, "LOC_OP_TEST": lo.OP_TEST,
        "LOC_MAX": lo.MAX, "LOC_CAMS": lo.CAMS, "LOC_CAM_MAX": lo.CAM_MAX, "LOC_NAME_LEN": lo.NAME_LEN,
        "LOC_FIXED_LEN": lo.FIXED_LEN, "LOC_REPORT_HEAD": lo.HEAD_LEN, "ATEM_INPUTS": lo.INPUT_MAX,
        "ATEM_OFF": lo.SWITCHER_NONE, "ATEM_CALLING": lo.CALLING, "ATEM_FULL": lo.FULL, "ATEM_ON": lo.CONNECTED}
wrong = {k: (DEF.get(k), v) for k, v in same.items() if DEF.get(k) != v}
assert not wrong, f"the hub's number and the PC app's: {wrong}"
print(f"  ✓ the {len(same)} numbers they share")
def payload(b):
    rd = PacketReader(); rd.feed(b)
    (p,) = rd.packets()
    assert p.cmd == Cmd.LOCATION
    return bytes(p.payload)
assert payload(lo.pkt_ask()) == b"\0" and payload(lo.pkt_test(3)) == b"\3\3" and payload(lo.pkt_remove(2)) == b"\2\2"
hub, sw, net = together()
assert lo.decode(hub.report()) == lo.Location(), "a new hub, and what the app goes by without one"
for loc in (lo.Location(0, "192.168.10.240", (3, 1, 0, 20, 7), (3, 3, 0, 255, 1), "Concert hall"),
            lo.Location(3, "", (9, 0, 0, 0, 0), (0, 0, 0, 0, 0), "Foyer – Süd"), lo.Location(1)):
    b = payload(lo.pkt_set(loc))
    assert b[:2] == bytes((lo.OP_SET, loc.number)) and hub.take(b[2:], loc.number), "the hub does not take it"
    got = lo.decode(hub.report(loc.number))
    assert got.settings() == loc.settings() and got.number == loc.number and got.saved, got
assert hub.there == [0, 1, 3] and got.there == 0b1011
long = lo.short(" Konzerthalle am Fluß, \nhinten ")
assert long == "Konzerthalle am" and lo.short("Konzerthalle am ß") == "Konzerthalle am" and lo.short("ß" * 9) == "ß" * 8, long
net.run(300); sw.cut({3, 4}, {1}); net.run(50); hub.set((10, 0, 0, 9)); hub.step(net.now)
got = lo.decode(hub.report())
assert (got.state, got.who, got.switcher) == (lo.CONNECTED, pc.ATEM, "ATEM 2 M/E Constellation HD"), got
m = pc.decode_marks(struct.pack(">BII", *hub.marks()))
assert [m.of(c) for c in range(0, 7)] == [pc.OFF, pc.PREVIEW, pc.OFF, pc.PROGRAM, pc.PROGRAM, pc.OFF, pc.OFF], m
assert str(m) == "cam3 cam4, on preview: cam1  (the switcher)", str(m)
assert pc.who_text(ATEM | OSC) == "the switcher and over OSC" and pc.who_text(0) == "nobody says"
for good in ("", "10.0.0.1", "255.255.255.255"): assert lo.address_ok(good), good
for bad in ("10.0.0", "10.0.0.256", "atem", "10.0.0.1 ", "1.2.3.4.5"): assert not lo.address_ok(bad), bad
print("  ✓ what it asks and sets, the hub takes; what the hub answers, it reads")
known = lo.Known()
assert known.free() == 0 and known.new("Foyer").number == 0
for i in (0, 1, 3): assert known.hear(lo.decode(hub.report(i)))
assert not known.hear(lo.decode(hub.report(3))) and sorted(known.all) == [0, 1, 3] and known.new("Bar").number == 2
hub.remove(1); known.hear(lo.decode(hub.report(0)))
assert sorted(known.all) == [0, 3], "one that is no more"
assert [l.label for l in known.all.values()] == ["Location 1", "Foyer – Süd"] and known.all[3].shown == [9]
print("  ✓ and which ones there are")

print("\nALL CHECKS PASSED")
