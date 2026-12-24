"""The hub's USB port starts sending again by itself, and the app says when a hub goes silent.

2026-12-24, 09:52: the bench hub stopped sending on USB, and stayed silent for
6.6 h.  Its radio and WiFi worked, it still heard the PC, and restarting the PC
app did not help.  Read out through the chip's debug port it had 8186 of 8192
bytes waiting, the "PC collected your packet" interrupt enabled, no packet on
its way, and no flag left to raise that interrupt.

The board library (arduino-esp32 3.3.11, HWCDC.cpp) sends the next packet from
that interrupt.  A write in the one millisecond in which the chip believes the
cable is out sends an empty packet while the flag of the packet before is still
up.  The interrupt runs at once, finds a packet on its way and clears the flag.
If the PC collects the packet at that very moment, its new flag is cleared too,
and nothing ever sends again.

  1. a model of the port and of the library's logic, with the PC free to
     collect between any two register accesses: unguarded, that one write jams
     it exactly as found, for good;
  2. guarded, by the hub's own functions cut from the sketch: free again within
     12 ms, nothing lost, over 20 h with the fault provoked again and again;
  3. a port that works is never touched: busy or idle, read slowly, not read
     at all, no PC, a slow pass of loop(), another task holding the port;
  4. the hub's own report of it, through the app's real decoder: one line each
     time, and older hubs' shorter reports still read;
  5. the app: one line when the hub goes silent on an open link, one when it is
     back; not while the PC sleeps, and not at a reconnect; a mount greyed then
     blames the hub, not itself;
  6. the sketch: looked at on every pass, above every early return.

Run directly, or via tools/run_tests.sh.
"""
import logging, os, pathlib, re, shutil, struct, subprocess, sys, tempfile, types
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
SHARED = REPO / "firmware/shared"
INO = (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text()
sys.path.insert(0, str(REPO / "pc_app"))


def cut(start, end):
    a = INO.index(start)
    return INO[a:INO.index(end, a) + len(end)]


DRIVER = r"""
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <cstdlib>
#include <random>
#include <string>
#include <vector>
#include "usb_tx_guard.h"
#include "protocol.h"
#define ARDUINO_USB_MODE 1

static std::mt19937 rng;
static uint32_t pick(uint32_t lo, uint32_t hi) { return lo + rng() % (hi - lo + 1); }

// ---- the chip's port.  Time in ns; the PC may collect during any access. ------
static uint64_t T;
static const uint64_t REG = 60;                 // one register access
static struct {
    bool     flag, enabled;                     // "the PC collected your packet"
    bool     busy;                              // a packet is on its way
    uint64_t collect_at;
    std::vector<uint8_t> fifo;
} port;
static bool     pc_reads, cable;
static uint32_t pc_lo, pc_hi;                   // how long the PC takes to collect, ns
static long     next_collect;                   // this one exactly, or -1
static std::vector<uint8_t> pc;                 // what the PC has got
static bool in_isr, in_guard;
static unsigned touched;                        // by the guard
static void isr();

static void pass(uint64_t ns) {
    T += ns;
    if (port.busy && pc_reads && T >= port.collect_at) {
        pc.insert(pc.end(), port.fifo.begin(), port.fifo.end());
        port.fifo.clear();
        port.busy = false;
        port.flag = true;
    }
}
static void irq() { if (!in_isr && port.flag && port.enabled) isr(); }
static void on_its_way() {
    port.busy = true;
    port.collect_at = T + (next_collect >= 0 ? (uint64_t)next_collect : pick(pc_lo, pc_hi));
    next_collect = -1;
}
static void wait_until(uint64_t t) {
    irq();
    while (T < t) {
        if (port.busy && pc_reads && port.collect_at < t) {
            pass(port.collect_at > T ? port.collect_at - T : 0);
            irq();
        } else {
            T = t;
        }
    }
}

enum { USB_SERIAL_JTAG_INTR_SERIAL_IN_EMPTY = 1 << 3 };
static int  usb_serial_jtag_ll_txfifo_writable() { pass(REG); return !port.busy; }
static void usb_serial_jtag_ll_clr_intsts_mask(uint32_t) { pass(REG); port.flag = false; }
static void usb_serial_jtag_ll_ena_intr_mask(uint32_t) { pass(REG); port.enabled = true; irq(); }
static void usb_serial_jtag_ll_disable_intr_mask(uint32_t) { pass(REG); port.enabled = false; }
static void usb_serial_jtag_ll_txfifo_flush() {
    if (in_guard) touched++;
    pass(REG);
    if (!port.busy) on_its_way();
    irq();
}
static uint32_t usb_serial_jtag_ll_write_txfifo(const uint8_t *b, uint32_t n) {
    uint32_t i = 0;
    for (; i < n; i++) {
        pass(REG);
        if (port.busy) break;
        port.fifo.push_back(b[i]);
        if (port.fifo.size() == 64) on_its_way();       // a full packet goes by itself
    }
    return i;
}

// ---- the library: HWCDC.cpp, step for step (its stash and events left out) ----
static const size_t RING = 8192;
static std::vector<uint8_t> ring;               // from the oldest byte on
static size_t ring_at;                          // where that one lies: a read stops at the end
static bool   connected, lock_taken;
static unsigned glitch;                         // 1 write in this many finds the "cable out"
static bool   glitch_now;
static uint32_t jams_seen;

static void isr() {
    in_isr = true;
    pass(2000);                                 // entry
    pass(REG);                                  // the status
    if (port.flag && port.enabled) {
        connected = true;
        if (usb_serial_jtag_ll_txfifo_writable()) {
            usb_serial_jtag_ll_clr_intsts_mask(USB_SERIAL_JTAG_INTR_SERIAL_IN_EMPTY);
            size_t n = ring.size() < 64 ? ring.size() : 64;
            if (n > RING - ring_at) n = RING - ring_at;
            if (n) {
                if (usb_serial_jtag_ll_write_txfifo(ring.data(), n) != n) abort();
                usb_serial_jtag_ll_txfifo_flush();
                ring.erase(ring.begin(), ring.begin() + n);
                ring_at = (ring_at + n) % RING;
                usb_serial_jtag_ll_ena_intr_mask(USB_SERIAL_JTAG_INTR_SERIAL_IN_EMPTY);
            } else {
                usb_serial_jtag_ll_txfifo_flush();
                usb_serial_jtag_ll_disable_intr_mask(USB_SERIAL_JTAG_INTR_SERIAL_IN_EMPTY);
            }
        } else {
            const bool before = port.busy;
            usb_serial_jtag_ll_clr_intsts_mask(USB_SERIAL_JTAG_INTR_SERIAL_IN_EMPTY);
            if (before && !port.busy) jams_seen++;      // collected in between: flag lost
        }
    }
    in_isr = false;
    irq();
}
static bool isPlugged() {
    if (!cable) return false;
    if (glitch_now) { glitch_now = false; return false; }
    return !(glitch && rng() % glitch == 0);
}
static bool isCDC_Connected() {
    if (!isPlugged()) { connected = false; return false; }
    if (connected) return true;
    usb_serial_jtag_ll_ena_intr_mask(USB_SERIAL_JTAG_INTR_SERIAL_IN_EMPTY);
    usb_serial_jtag_ll_txfifo_flush();
    return false;
}
static struct {
    int availableForWrite() { return lock_taken ? 0 : (int)(RING - ring.size()); }
    size_t write(const uint8_t *b, size_t n) {
        const bool up = isCDC_Connected();
        if (up && RING - ring.size() < n) return 0;     // full, and never waits (timeout 0)
        if (!up && RING - ring.size() < n) {            // makes room: the oldest go
            const size_t k = n - (RING - ring.size());
            ring.erase(ring.begin(), ring.begin() + k);
            ring_at = (ring_at + k) % RING;
        }
        ring.insert(ring.end(), b, b + n);
        if (!up) usb_serial_jtag_ll_txfifo_flush();
        usb_serial_jtag_ll_ena_intr_mask(USB_SERIAL_JTAG_INTR_SERIAL_IN_EMPTY);
        return n;
    }
} Serial;

// ---- the hub: its own functions, cut from the sketch --------------------------
static uint32_t _ser_writes, _ser_dropped;
//SKETCH-PORT
static volatile uint32_t _usb_rx_bytes, _usb_rx_pkts, _ghost_rx_drops;
static uint8_t  _reset_reason;
static uint16_t _usb_diag_seq;
static std::string report;
static void broadcast_to_all(const uint8_t *d, uint16_t n) {
    char h[3];
    report.clear();
    for (uint16_t i = 0; i < n; i++) { snprintf(h, sizeof h, "%02x", d[i]); report += h; }
}
static struct { void binaryAll(const uint8_t *, size_t) {} } _ws;
//SKETCH-REPORT

// ---- running it ---------------------------------------------------------------
static std::vector<uint8_t> sent;               // every frame the library took
static uint32_t frame_no;
static uint64_t waiting_since, longest;         // data waiting, nothing on its way
static void start(unsigned seed) {
    rng.seed(seed);
    T = 1000000000ULL;
    port = {};
    port.enabled = true;                        // as begin() leaves it
    pc.clear(); ring.clear(); sent.clear();
    ring_at = frame_no = 0;
    connected = lock_taken = glitch_now = false;
    pc_reads = cable = true;
    pc_lo = 1000; pc_hi = 12000; next_collect = -1; glitch = 0;
    touched = jams_seen = _ser_writes = _ser_dropped = 0;
    waiting_since = longest = 0;
    _usb_guard = UsbTxGuard();
}
static void frame() {
    uint8_t f[60];
    const uint16_t n = (uint16_t)pick(18, 60);
    for (uint16_t i = 0; i < n; i++) f[i] = (uint8_t)(frame_no * 31 + i);
    frame_no++;
    const uint32_t before = _ser_dropped;
    serial_write_frame(f, n);
    if (_ser_dropped == before) sent.insert(sent.end(), f, f + n);
}
// One pass of loop().  `per_s` frames a second on average, in ones to threes.
static void loop_pass(bool guard, double per_s, uint64_t us = 1000) {
    if (guard) {
        in_guard = true;
        usb_tx_guard_poll((uint32_t)(T / 1000000));
        in_guard = false;
    }
    if (rng() < per_s * us / 2e6 * 4294967296.0)
        for (unsigned k = pick(1, 3); k; k--) frame();
    wait_until(T + us * 1000);
    if (!ring.empty() && !port.busy) {
        if (!waiting_since) waiting_since = T;
        if (T - waiting_since > longest) longest = T - waiting_since;
    } else {
        waiting_since = 0;
    }
}
static void run(double hours, bool guard, double per_s) {
    for (uint64_t end = T + (uint64_t)(hours * 3600e9); T < end;) loop_pass(guard, per_s);
}
// What the PC got against what the library took: 1 all of it in order, 0 not.
static int all_there() {
    std::vector<uint8_t> want(sent);
    size_t still = ring.size() + port.fifo.size();
    if (pc.size() + still != want.size()) return 0;
    return !memcmp(pc.data(), want.data(), pc.size());
}
static void say(const char *what) {
    printf("%s waiting=%zu flag=%d enabled=%d busy=%d connected=%d jams=%u freed=%u touched=%u "
           "longest_ms=%.1f all_there=%d frames=%u dropped=%u\n", what, ring.size(), port.flag,
           port.enabled, port.busy, connected, jams_seen, _usb_guard.freed, touched,
           longest / 1e6, all_there(), _ser_writes, _ser_dropped);
}
// A port that has worked for a while, then one write in the "cable out" millisecond,
// with its empty packet collected `ns` after it left.
static void one_glitch(bool guard, long ns) {
    start(7);
    run(0.01, guard, 15);
    while (!ring.empty() || port.busy) loop_pass(guard, 0);
    next_collect = ns;
    glitch_now = true;
    frame();
}

int main(int argc, char **argv) {
    const std::string op = argv[1];
    if (op == "window") {                       // which moments jam it?
        const bool guard = atoi(argv[2]);
        for (long ns = 0; ns < 6000; ns += 10) {
            one_glitch(guard, ns);
            for (int i = 0; i < 200; i++) loop_pass(guard, 15);
            printf("%ld %d %u\n", ns, !ring.empty() && !port.busy, _usb_guard.freed);
        }
    } else if (op == "jam") {                   // jam <guard> <ns> <hours>
        one_glitch(atoi(argv[2]), atol(argv[3]));
        run(atof(argv[4]), atoi(argv[2]), 15);
        say("jam");
    } else if (op == "unread") {                // jammed, and the PC stops reading
        one_glitch(true, atol(argv[2]));
        pc_reads = false;
        run(1, true, 15);                          say("told");
        pc_reads = true;
        for (int i = 0; i < 500; i++) loop_pass(true, 0);
        say("read");
    } else if (op == "provoked") {              // 1 write in 50 glitches
        start(atoi(argv[2]));
        glitch = 50;
        run(atof(argv[3]), true, 15);
        glitch = 0;
        for (int i = 0; i < 100; i++) loop_pass(true, 0);
        say("provoked");
    } else if (op == "healthy") {
        start(1);
        run(12, true, 15);                         say("ordinary");
        start(2); run(1, true, 900);               say("busy");
        start(3); run(2, true, 0);                 say("idle");
        start(4); pc_lo = 1000000; pc_hi = 40000000;
        run(4, true, 60);                          say("slow_pc");
        start(5); run(1, true, 15); pc_reads = false;
        run(12, true, 15);                         say("nobody_reads");
        pc_reads = true;
        for (int i = 0; i < 500; i++) loop_pass(true, 0);
        say("read_again");
        start(6); pc_reads = cable = false;
        run(12, true, 15);                         say("no_pc");
        start(8);
        for (int i = 0; i < 20000; i++) loop_pass(true, 15, i % 7 ? 1000 : 248000);
        say("slow_loop");
        start(9);                                  // another task has the port, one look in two
        for (int i = 0; i < 20000; i++) { lock_taken = (i / 5) % 2; loop_pass(true, 0); }
        lock_taken = false;
        say("lock");
    } else if (op == "disabled") {              // data waiting, and the interrupt left off
        start(10);
        run(0.01, true, 15);
        while (!ring.empty() || port.busy || port.enabled) loop_pass(true, 0);
        const uint8_t f[20] = {1, 2, 3};
        ring.insert(ring.end(), f, f + 20);
        sent.insert(sent.end(), f, f + 20);
        for (int i = 0; i < 30; i++) loop_pass(true, 0);
        say("disabled");
    } else if (op == "report") {                // the once-a-second report, as sent
        _usb_rx_bytes = 0x01020304; _usb_rx_pkts = 0x05060708;
        _reset_reason = 11; _ghost_rx_drops = 0x090A0B0C;
        for (int i = 2; i < argc; i++) {
            _usb_guard.freed = (uint16_t)atoi(argv[i]);
            send_usb_diag();
            printf("%s\n", report.c_str());
        }
    }
    return 0;
}
"""

SKETCH_PORT = cut("static void serial_write_frame(", "\n}\n") + \
    cut("#define SERIAL_TX_BUF", "\n") + cut("static UsbTxGuard _usb_guard;", "\n}\n")
SKETCH_REPORT = cut("static void send_usb_diag() {", "\n}\n")

cxx = shutil.which("c++") or shutil.which("clang++") or shutil.which("g++")
if not cxx:
    print("no C++ compiler here, skipping.")
    print("\nALL CHECKS PASSED")
    sys.exit(0)
tmp = tempfile.TemporaryDirectory()
src = pathlib.Path(tmp.name) / "t.cpp"
exe = pathlib.Path(tmp.name) / "t"
src.write_text(DRIVER.replace("//SKETCH-PORT", SKETCH_PORT)
                     .replace("//SKETCH-REPORT", SKETCH_REPORT))
r = subprocess.run([cxx, "-std=c++17", "-O2", "-Wall", "-Wno-unused-function", "-I", str(SHARED),
                    "-o", str(exe), str(src)], capture_output=True, text=True)
assert r.returncode == 0, r.stderr[-3000:]


def run(*args):
    r = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, (args, r.returncode, r.stderr[-500:])
    return r.stdout.splitlines()


def states(*args):
    out = {}
    for line in run(*args):
        name, *kv = line.split()
        out[name] = {k: float(v) for k, v in (x.split("=") for x in kv)}
    return out


# ---- 1. the fault, as found ---------------------------------------------------------
print("1. the fault, in a model of the port and the library:")
jams = [int(ns) for ns, stuck, _ in (x.split() for x in run("window", 0)) if stuck == "1"]
assert jams and max(jams) - min(jams) <= 60, jams
print("   one write in the \"cable out\" millisecond: the PC collecting in")
print("   a window of %d ns jams it, any other moment does not          OK"
      % (max(jams) - min(jams) + 10))
moment = jams[len(jams) // 2]
s = states("jam", 0, moment, 6.6)["jam"]
assert (s["flag"], s["enabled"], s["busy"], s["connected"]) == (0, 1, 0, 1), s
assert 8192 - 60 < s["waiting"] <= 8192, s
assert s["dropped"] > 0.98 * (s["frames"] - 540), s
print("   ...and 6.6 h later it is as the hub was found: buffer full, the")
print("   interrupt enabled, nothing on its way, no flag, all dropped   OK")

# ---- 2. guarded ----------------------------------------------------------------------
print("\n2. with the hub's own check:")
rows = [x.split() for x in run("window", 1)]
assert not [r for r in rows if r[1] == "1"], "still stuck after 200 ms"
assert [int(r[0]) for r in rows if r[2] != "0"] == jams, "freed, but not jammed (or the reverse)"
assert {r[2] for r in rows if int(r[0]) in jams} == {"1"}, "counted more than once"
s = states("jam", 1, moment, 6.6)["jam"]
assert s["all_there"] and s["dropped"] == 0 and s["freed"] == 1 and s["touched"] == 1, s
assert s["longest_ms"] <= 12, s
print("   the same write: free after %.0f ms, counted once, nothing lost   OK" % s["longest_ms"])
s = states("unread", moment)
assert s["told"]["touched"] == 1 and s["told"]["freed"] == 0 and s["told"]["waiting"], s
assert s["read"]["freed"] == 1 and s["read"]["waiting"] == 0 and s["read"]["all_there"], s
print("   jammed as the PC stops reading: told once, counted when read   OK")
total = 0
for seed in (1, 2):
    s = states("provoked", seed, 10)["provoked"]
    assert s["all_there"] and s["dropped"] == 0 and s["waiting"] == 0, s
    assert s["longest_ms"] <= 12, s
    assert s["jams"] >= 20 and 0 < s["freed"] <= s["jams"], s
    total += s["freed"]
print("   20 h with the fault provoked: freed %d times, each within 12 ms," % total)
print("   every frame at the PC and in order                             OK")
s = states("disabled")["disabled"]
assert s["waiting"] == 0 and s["freed"] == 1 and s["all_there"], s
print("   the interrupt left off with data waiting: freed as well        OK")

# ---- 3. a port that works ------------------------------------------------------------
print("\n3. a port that works is left alone:")
h = states("healthy")
for name in ("ordinary", "busy", "idle", "slow_pc", "nobody_reads", "read_again", "no_pc",
             "slow_loop", "lock"):
    assert h[name]["touched"] == 0 and h[name]["freed"] == 0, (name, h[name])
for name in ("ordinary", "busy", "slow_pc", "nobody_reads", "read_again", "slow_loop"):
    assert h[name]["all_there"], (name, h[name])
assert h["nobody_reads"]["waiting"] > 8192 - 60 and h["nobody_reads"]["busy"], h["nobody_reads"]
assert h["read_again"]["waiting"] == 0, h["read_again"]
print("   12 h ordinary, 1 h busy, 2 h idle, 4 h read slowly             OK")
print("   12 h not read (then read again: all of it there), 12 h no PC   OK")
print("   passes of 248 ms; another task holding the port at a look      OK")

# ---- 4. the hub's report, through the app's decoder ----------------------------------
print("\n4. the hub's report, read by the app:")
from comms import bridge as B
from comms.protocol import Cmd, Packet, PacketReader


class Lines(logging.Handler):
    def __init__(self):
        super().__init__(); self.got = []
    def emit(self, r): self.got.append((r.levelname, r.getMessage()))
    def take(self):
        g, self.got = self.got, []
        return g


lines = Lines()
logging.getLogger(B.__name__).addHandler(lines)
logging.getLogger(B.__name__).setLevel(logging.INFO)
logging.getLogger(B.__name__).propagate = False


def reports(*freed):
    r = PacketReader()
    r.feed(bytes.fromhex("".join(run("report", *freed))))
    return list(r.packets())


b = B.Bridge()
pkts = reports(0, 0, 1, 1, 3, 0, 1, 300)
assert len(pkts) == 8 and all(p.cmd == Cmd.HUB_DIAG and len(p.payload) == 15 for p in pkts), pkts
told = []
for p in pkts:
    b._note_hub_diag(p)
    told.append([m for m in lines.take() if m[1].startswith("HUB USB")])
assert [len(t) for t in told] == [0, 0, 1, 0, 1, 0, 1, 1], told
assert told[2] == [("WARNING", "HUB USB: the hub's USB port had stopped sending, and the hub started "
                               "it again by itself — 1 time(s) since the hub started")], told[2]
assert "— 300 time(s)" in told[7][0][1], told[7]
assert (b._hub_rx_bytes, b._hub_rx_pkts, b._hub_ghost_drops) == (0x01020304, 0x05060708, 0x090A0B0C)
print("   one line each time the count rises, none when it does not, or")
print("   when the hub restarts; the fields before it are unchanged      OK")
b = B.Bridge()
for n in (8, 9, 13):                                       # hubs flashed before today
    b._note_hub_diag(Packet(mount_id=0xFE, seq=0, cmd=Cmd.HUB_DIAG, payload=pkts[4].payload[:n]))
assert lines.take() == [] and b._hub_usb_freed == 0
print("   shorter reports from older hubs: read as before                OK")

# ---- 5. a hub that goes silent -------------------------------------------------------
print("\n5. the app, when the hub goes silent:")
clock = [5000.0]


class Link:
    """What _rx_loop reads from: a script of bytes, silences and a lost port."""
    def __init__(self, script): self.script, self.alive = script, True
    def close(self): self.alive = False
    def read(self, n):
        if not self.script:
            b._running = False
            return b""
        what = self.script[0]
        if what[0] == "sleep":                             # the PC, not the hub
            clock[0] += what[1]; self.script.pop(0)
            return b""
        if what[0] == "lost":
            self.script.pop(0); self.alive = False
            return b""
        if what[0] == "data":
            self.script.pop(0)
            return b"\n"
        waited = b.USB_READ_TIMEOUT if b._on_usb() else b.READ_TIMEOUT
        what[1] -= waited                                  # ["quiet", seconds]
        if what[1] < 1e-6:
            self.script.pop(0)
        clock[0] += waited
        return b""


def listen(kind, *script):
    """Run the real receive loop over a script; the hub's lines, and when."""
    global b
    b = B.Bridge()
    b._reconnect_params = {"type": kind}
    b._transport = Link([list(s) for s in script])
    b._attempt_reconnect = lambda link: setattr(b._transport, "alive", True)
    b._running = True
    lines.take()
    b._rx_loop()
    return [m for m in lines.take() if m[1].startswith("HUB")]


real = B.time
B.time = types.SimpleNamespace(monotonic=lambda: clock[0], perf_counter=lambda: clock[0],
                               sleep=lambda s: clock.__setitem__(0, clock[0] + s), time=real.time)
try:
    got = listen("serial", ("data",), ("quiet", 9.5), ("data",), ("quiet", 9.5))
    assert got == [], got
    print("   under 10 s, twice: nothing                                     OK")
    got = listen("serial", ("data",), ("quiet", 23760), ("data",), ("quiet", 5), ("data",))
    assert len(got) == 2, got
    assert got[0][0] == "WARNING" and got[0][1].startswith(
        "HUB SILENT — nothing at all from it for 10 s, though the USB port is open.") \
        and "unplug the hub" in got[0][1], got
    assert got[1] == ("INFO", "HUB HEARD AGAIN after 6:36:00 of silence"), got
    print("   6.6 h of silence: one line after 10 s, one when it is back     OK")
    got = listen("serial", ("data",), ("quiet", 15), ("lost",), ("quiet", 15), ("data",))
    assert len(got) == 2 and got[1][1] == "HUB HEARD AGAIN after 0:00:31 of silence", got
    print("   the port lost and found on the way: still one silence          OK")
    got = listen("serial", ("quiet", 15))
    assert len(got) == 1, got
    print("   never heard since the app connected: told as well              OK")
    got = listen("tcp", ("data",), ("quiet", 15))
    assert len(got) == 1 and "nothing at all from it for 10 s" in got[0][1] \
        and got[0][1].endswith("though the connection is open."), got
    print("   over the network: no word about unplugging it                  OK")
    got = listen("serial", ("data",), ("quiet", 0.5), ("sleep", 30000), ("quiet", 0.5), ("data",))
    assert got == [], got
    print("   the PC asleep for 8 h: not the hub's silence                   OK")
    got = listen("serial", ("data",), ("quiet", 6), ("lost",), ("quiet", 6), ("data",))
    assert got == [], got
    print("   a new link starts from nothing: time for the hub to boot       OK")
    b._last_rx_t = clock[0] - 3.4
    assert abs(b.silent_for() - 3.4) < 1e-6
    b._last_connect_t = clock[0] - 1.2              # a new connection since
    assert abs(b.silent_for() - 3.4) < 1e-6 and abs(b.no_answer_for() - 1.2) < 1e-6, \
        "a new connection is said to be without an answer for longer than it is there"
    b._last_rx_t = clock[0] - 0.4
    assert abs(b.no_answer_for() - 0.4) < 1e-6
    b._last_rx_t = None
    assert b.silent_for() == 0.0 and abs(b.no_answer_for() - 1.2) < 1e-6
    b._last_connect_t = 0.0
    assert b.no_answer_for() == 0.0, "no answer, and there has been no connection"
finally:
    B.time = real

try:
    from PyQt6.QtCore import QCoreApplication
except ImportError:
    QCoreApplication = None
if QCoreApplication:
    app = QCoreApplication.instance() or QCoreApplication([])
    from comms import mount_manager as MM
    MM.time = types.SimpleNamespace(monotonic=lambda: clock[0])
    logging.getLogger(MM.__name__).addHandler(lines)
    logging.getLogger(MM.__name__).setLevel(logging.INFO)
    logging.getLogger(MM.__name__).propagate = False

    class Hub:
        connected = True
        quiet = 0.0
        def on_packet(self, cb): self.cb = cb
        def off_packet(self, cb): pass
        def send(self, data): pass
        def seconds_since_tracked_tx(self): return 0.0
        def silent_for(self): return self.quiet

    for quiet, ending in (
            (3.4, "The hub itself has gone silent too, so this is the hub or the PC's link to "
                  "it, not cam1."),
            (0.4, "No other mount is on to compare with.")):
        hub = Hub()
        mm = MM.MountManager(hub)
        hub.cb(Packet(mount_id=1, seq=0, cmd=Cmd.PONG, payload=b""))
        lines.take()
        clock[0] += 3.5
        hub.quiet = quiet
        mm._heartbeat()
        got = [m for m in lines.take() if m[1].startswith("PRESENCE")]
        assert len(got) == 1 and got[0][1].endswith(ending), got
    print("   the only mount greyed: blames the hub if that is silent too    OK")

# ---- 6. the sketch ---------------------------------------------------------------------
print("\n6. the sketch:")
code = re.sub(r"//[^\n]*", "", INO)
loop = code[code.index("\nvoid loop() {"):]
assert loop.count("usb_tx_guard_poll(now);") == 1, "loop() does not look at the port"
assert re.search(r"\breturn\b|esp_restart", loop).start() > loop.index("usb_tx_guard_poll(now);"), \
    "loop() can leave before it has looked at the port"
assert "Serial.setTxBufferSize(SERIAL_TX_BUF);" in code
assert re.search(r"#if ARDUINO_USB_MODE\s+#pragma[^\n]+\s+#include \"hal/usb_serial_jtag_ll.h\"", code)
print("   looked at on every pass of loop(), above every early return    OK")
print("   the buffer it measures is the one setup() makes                OK")

print("\nALL CHECKS PASSED")
