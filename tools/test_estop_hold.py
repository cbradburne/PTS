"""An E-STOP while a stick is held: firmware/shared/estop_hold.h, in the hub's own code.

A stick that is held says ten to twenty times a second where it is, and OSC's jogs are
repeated by the hub itself.  Until 2026-12-26 neither took any notice of an E-STOP: the
mount stopped, and 50 ms later the next jog set it going again.

WHAT THIS TEST IS PROTECTING.

  a held stick       of the PC app (network or USB), the web app or the hub display,
                     while the E-STOP is pressed on any of them or over OSC, for its
                     mount or for all: nothing that moves reaches a mount until it has
                     been let go; the next push moves it again
  one pushed just    as the E-STOP goes down, or within half a second: the same
  OSC's own jogs     an E-STOP from anywhere ends them, a lost release included; the
                     next press moves the mount
  what is let go     a stop and 200 ms without a move, or 3 s of silence.  Not the
                     PC app's speed announcement, which is a stop in the middle of a
                     push, nor somebody else's stick
  what still goes    every E-STOP and every stop, at once; a position, an arrow and a
                     slide; everybody else's stick; another mount's
  CV Track           an E-STOP takes its camera, wherever it is pressed: its jogs go
                     nowhere from then on, and it is told, again with each claim it goes
                     on to make, until somebody is picked again.  Its jogs come the same
                     way as the app's stick: neither is taken for the other
  said               once for each stick, on the hub's port and in the PC app's log

The hub's own forward_to_mounts(), ui_send_to_mount(), hold and OSC jog code, compiled for this
computer and driven by a simulated clock, which runs over its end on the way.

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import ctypes
import logging
import os
import pathlib
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
from comms.protocol import (HUB_SENTINEL, MC_SOURCES, MOUNT_BROADCAST, Cmd, PacketReader, decode_mc_pc_track_lost, pkt_e_stop,
                            pkt_jog, pkt_mc_pc_track)

cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not cxx or sys.platform == "win32":
    print("no C++ compiler — skipping the E-STOP and the held sticks.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

HUB = (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text(encoding="utf-8")
RULE = (REPO / "firmware/shared/estop_hold.h").read_text(encoding="utf-8")
HOLD = (REPO / "firmware/shared/multicam_hold.h").read_text(encoding="utf-8")
JUST, LET_GO, SILENT = (int(re.search(rf"#define {n}\s+(\d+)UL", RULE).group(1))
                        for n in ("EH_JUST_MS", "EH_LET_GO_MS", "EH_SILENT_MS"))
STICKS = int(re.search(r"#define EH_STICKS\s+(\d+)", RULE).group(1))
SRC = {n: int(re.search(rf"#define MC_SRC_{n}\s+(\d+)", HOLD).group(1)) for n in ("WEB", "PC", "DISPLAY", "OSC")}
TTL = int(re.search(r"#define OSC_JOG_TTL_MS\s+(\d+)UL", HUB).group(1))


def cut(start, end="\n}\n", with_end=True):
    assert HUB.count(start) == 1, f"{start!r} is in the hub {HUB.count(start)} times"
    a = HUB.index(start)
    return HUB[a:HUB.index(end, a) + (len(end) if with_end else 0)] + "\n"


UI = ("static void ui_send_to_mount(uint8_t mount_id, CmdType cmd,\n"
      "                              const uint8_t *payload, uint8_t plen, uint8_t src) {")
NOTE = ("static void multicam_note_cmd(uint8_t mount_id, uint8_t cmd, const uint8_t *payload,\n"
        "                              uint8_t plen, uint8_t src) {")
FORWARD = "static void forward_to_mounts(const ParsedPacket &pkt, uint8_t src, uint32_t from) {"
RULE_HERE = ("static bool estop_note_cmd(uint8_t mount_id, uint8_t cmd, const uint8_t *payload,\n"
             "                           uint8_t plen, uint8_t src, uint32_t from) {")

CODE = r'''
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "firmware/shared/protocol.h"
#include "firmware/shared/multicam_hold.h"
#include "firmware/shared/estop_hold.h"
#include "firmware/shared/recall_guard.h"

static uint32_t _now;
static uint32_t millis() { return _now; }

// 'm' a frame for a mount (0: all of them), 'e' an event for the PC app's log, 'p' a line on
// the port, 'a' a frame for the PC apps, 'w' one for the browsers.
typedef void (*Told)(char what, int mount, const uint8_t *p, int n);
static Told _told;
static struct { void printf(const char *f, ...) { char b[200]; va_list a; va_start(a, f); int n = vsnprintf(b, sizeof b, f, a); va_end(a);
                                                  _told('p', 0, (const uint8_t *)b, n); }
                void println(const char *s) { printf("%s\n", s); } } Serial;

static uint32_t _last_client_cmd_ms, _ws_last_jog_ms;
static uint8_t  _mount_pt_preset[NUM_MOUNTS], _mount_sl_preset[NUM_MOUNTS];
static bool     _fb_valid[NUM_MOUNTS];
static RecallGuard _recall;
static McHold   _mc;
static bool mount_mac_valid(int) { return true; }
static bool mount_has_slider(int) { return true; }
static void send_to_mount_routed(int i, const uint8_t *raw, uint16_t n) { _told('m', i + 1, raw, n); }
static void broadcast_to_mounts_routed(const uint8_t *raw, uint16_t n, bool) { _told('m', MOUNT_BROADCAST, raw, n); }
static void send_hub_event(uint8_t kind, uint8_t mount, int8_t rssi, uint8_t state, uint8_t flags) {
    const uint8_t p[9] = { kind, mount, (uint8_t)rssi, state, flags, 0, 0, 0, 1 }; _told('e', 0, p, 9); }
static void send_osc_cam_event(uint8_t, uint8_t, uint16_t) {}
static void broadcast_to_all(const uint8_t *b, uint16_t n) { _told('a', 0, b, n); }
static struct { void binaryAll(const uint8_t *b, size_t n) { _told('w', 0, b, (int)n); }
                bool hasClient(uint32_t) { return true; } } _ws;
static void fw_route(const ParsedPacket &) {}
static bool handle_pairing_cmd(const ParsedPacket &) { return false; }
static bool handle_names_cmd(const ParsedPacket &) { return false; }
static bool handle_location_cmd(const ParsedPacket &) { return false; }
static void names_note_mount_cmd(uint8_t, uint8_t, const uint8_t *, uint8_t) {}
static void disp_update_preset(uint8_t, uint8_t, uint8_t) {}
static void disp_look_at_status(uint8_t, uint8_t) {}
static void intercept_la_move_dir(uint8_t, uint8_t) {}
static void on_air_osc(int) {}
static struct { int osc_inputs(uint8_t, bool, const int *, int) { return 0; } } _on_air;
#define LOC_MAX 2
static void osc_note_jog(uint8_t mid);
static bool estop_note_cmd(uint8_t, uint8_t, const uint8_t *, uint8_t, uint8_t, uint32_t);
static void multicam_note_cmd(uint8_t, uint8_t, const uint8_t *, uint8_t, uint8_t);

HUBS

extern "C" {
void told_to(Told t) { _told = t; }
// A packet from a PC app or a browser, as the hub's parser hands it on.
void client(uint32_t now, int src, uint32_t from, int mount, int cmd, const uint8_t *p, int n) {
    _now = now;
    ParsedPacket k = {};
    k.mount_id = (uint8_t)mount; k.cmd = (CmdType)cmd; k.payload = (uint8_t *)p; k.payload_len = (uint8_t)n;
    forward_to_mounts(k, (uint8_t)src, from);
}
void display(uint32_t now, int mount, int cmd, const uint8_t *p, int n) {
    _now = now;
    ui_send_to_mount((uint8_t)mount, (CmdType)cmd, p, (uint8_t)n, MC_SRC_DISPLAY);
}
void osc(uint32_t now, const char *addr, const int32_t *a, int n) {
    _now = now;
    float f[8]; for (int i = 0; i < n; i++) f[i] = (float)a[i];
    osc_dispatch(addr, a, f, n);
}
void poll(uint32_t t) { _now = t; osc_stream(); }
int  rule(uint32_t now, int stop, int mount, const uint8_t *p, int n, int src, uint32_t from) {      // the rule alone
    static EstopHold h;
    if (stop) { eh_stop(&h, (uint8_t)mount, now); return 0; }
    return eh_jog(&h, (uint8_t)mount, p, (uint16_t)n, (uint8_t)src, from, now);
}
}
'''
stream = cut("    if (now - _osc_last_stream_ms >= OSC_JOG_STREAM_MS) {", "\n    }\n")
CODE = CODE.replace("\nHUBS\n", "\n" + "".join([
    re.search(r"#define OSC_JOG_STREAM_MS .*\n#define OSC_JOG_TTL_MS .*\n", HUB).group(0),
    cut("static int16_t  _osc_jog[NUM_MOUNTS][4]    = {};", "static int8_t   _osc_subject_sel", False),
    cut("static inline bool cmd_is_client_activity(uint8_t cmd) {"),
    cut("static void mc_tell(uint8_t mount_id, uint8_t why, uint8_t src, uint16_t tracker = 0) {"),
    cut("static void mc_tell_cv(uint8_t cam) {"), cut(NOTE),
    cut("static bool handle_multicam_cmd(const ParsedPacket &pkt, uint8_t src, uint32_t client) {"),
    cut("static EstopHold _eh;", ";"), cut("static void osc_jogs_end(uint8_t mount_id);", ";"), cut(RULE_HERE),
    cut(FORWARD), cut(UI),
    cut("static void osc_send_jog_pkt(uint8_t mid) {"),
    cut("static int16_t _osc_jog_logged[NUM_MOUNTS][4] = {};", ";"), cut("static void osc_note_jog(uint8_t mid) {"),
    cut("static void osc_stop_jog(uint8_t mid) {"), cut("static void osc_jogs_end(uint8_t mount_id) {"),
    cut("static void osc_dispatch(const char *addr", '\n    } else if (strcmp(verb, "speed") == 0', False) + "    }\n}\n",
    "static void osc_stream() {\n    uint32_t now = millis();\n" + stream + "}\n"]))

TMP = tempfile.mkdtemp(prefix="estophold-")
r = subprocess.run([cxx, "-std=gnu++17", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-parameter",
                    "-Wno-missing-field-initializers", "-Wno-sign-compare", "-shared", "-fPIC", "-x", "c++", "-",
                    "-I", str(REPO), "-o", f"{TMP}/hub.so"], input=CODE, capture_output=True, text=True)
assert r.returncode == 0, r.stderr[:4000]
TOLD = ctypes.CFUNCTYPE(None, ctypes.c_char, ctypes.c_int, ctypes.POINTER(ctypes.c_uint8), ctypes.c_int)


def moves(payload):
    """Would the mount move for this jog?  As its firmware reads it."""
    v, mask = struct.unpack(">4h", payload[:8]), payload[10] if len(payload) > 10 else 0x0F
    return any(v[i] for i in range(4) if mask >> i & 1)


class Hub:
    """A hub, from power-on, each with a library of its own; and the hands on its devices."""
    count = 0
    EVERY = {"pc": 50, "usb": 50, "web": 80, "other web": 80, "display": 35}         # how often each says where its stick is

    def __init__(self, now=1000):
        Hub.count += 1
        shutil.copy(f"{TMP}/hub.so", f"{TMP}/hub{Hub.count}.so")
        self.c = ctypes.CDLL(f"{TMP}/hub{Hub.count}.so")
        self.cb = TOLD(lambda what, m, p, n: self.log.append((self.t, what.decode(), m, bytes(p[:n]))))
        self.c.told_to(self.cb)
        self.start, self.t, self.log, self.held = now, 0, [], {}

    @property
    def now(self):
        return ctypes.c_uint32(self.start + self.t)

    def send(self, who, mount, cmd, payload=b""):
        if who == "display":
            self.c.display(self.now, mount, int(cmd), payload, len(payload))
        else:
            src, of = {"pc": ("PC", 1), "pc 2": ("PC", 2), "usb": ("PC", 0), "web": ("WEB", 7), "other web": ("WEB", 1)}[who]
            self.c.client(self.now, SRC[src], ctypes.c_uint32(of), mount, int(cmd), payload, len(payload))

    def jog(self, who, mount=1, pan=600, tilt=0, slider=0, zoom=0, mask=0x0F):
        # As each sends it: the display without its speeds, the PC app with a mask when it means two axes.
        rd = PacketReader(); rd.feed(pkt_jog(mount, pan, tilt, slider, zoom, 2, 2, mask))
        (p,) = rd.packets()
        self.send(who, mount, Cmd.JOG, bytes(p.payload)[:8 if who == "display" else None])

    def push(self, who, mount=1, late=0, **axes):
        """The stick is held, from now on; its jogs up to `late` ms late."""
        self.held[who] = [self.t, mount, axes, late]

    def let_go(self, who):
        self.jog(who, self.held.pop(who)[1], 0)

    def osc(self, addr, *a):
        self.c.osc(self.now, addr.encode(), (ctypes.c_int32 * 8)(*a), len(a))

    def estop(self, who, mount=MOUNT_BROADCAST):
        if who == "osc":
            self.osc("/pts/estop" if mount == MOUNT_BROADCAST else f"/pts/cam/{mount}/estop")
        else:
            rd = PacketReader(); rd.feed(pkt_e_stop(mount))
            (p,) = rd.packets()
            self.send(who, p.mount_id, p.cmd, bytes(p.payload))

    def run(self, ms):
        for _ in range(0, ms, 5):
            self.t += 5
            for who, h in list(self.held.items()):
                if self.t >= h[0]:
                    h[0] = self.t + self.EVERY[who] + random.randrange(h[3] + 1)
                    self.jog(who, h[1], **h[2])
            self.c.poll(self.now)

    def took(self):
        """What has reached the mounts since the last look: (when, mount, command, payload)."""
        out, self.log = self.log, [x for x in self.log if x[1] != "m"]
        got = []
        for t, what, m, raw in out:
            if what == "m":
                rd = PacketReader(); rd.feed(raw)
                got += [(t, m, p.cmd, bytes(p.payload)) for p in rd.packets()]
        return got

    def told(self, whom="a"):
        """What the PC apps, or "w" the browsers, have been told since the last look."""
        rd = PacketReader()
        for x in self.log:
            if x[1] == whom:
                rd.feed(x[3])
        self.log = [x for x in self.log if x[1] != whom]
        return [(p.mount_id, p.cmd, bytes(p.payload)) for p in rd.packets()]

    def moved(self, mount=None):
        """...and of it the jogs that move something."""
        return [x for x in self.took() if x[2] == Cmd.JOG and moves(x[3]) and mount in (None, x[1])]

    def said(self):
        """The events for the PC app's log, and the lines on the port, since the last look."""
        ev = [x[3] for x in self.log if x[1] == "e"]
        port = [x[3].decode() for x in self.log if x[1] == "p" and b"ignored until" in x[3]]
        self.log = [x for x in self.log if x[1] not in "ep"]
        return ev, port


STARTS = (1000, 2 ** 32 - 3000)             # a hub just started, and one whose clock runs over its end meanwhile
HOLDERS = ("pc", "usb", "web", "display")
PRESSERS = ("pc", "usb", "web", "display", "osc")

# ---- 1. a stick held as the E-STOP is pressed -------------------------------------------------------
print("1. a stick held through an E-STOP:")
for start in STARTS:
    for holder in HOLDERS:
        for presser in PRESSERS:
            for mount in (1, MOUNT_BROADCAST):
                who = f"held on {holder}, E-STOP on {presser} for {'all' if mount != 1 else 'its mount'}, clock from {start}"
                h = Hub(start)
                h.push(holder)
                h.run(1000)
                assert len(h.moved()) >= 1000 / h.EVERY[holder] - 1, f"{who}: the stick does not move the mount to begin with"
                h.estop(presser, mount)
                got = h.took()
                assert [x[2] for x in got] in ([Cmd.E_STOP], [Cmd.E_STOP] * 20), f"{who}: at the E-STOP the mount is sent {got}"
                h.run(6000)
                late = h.moved()
                assert not late, f"{who}: {late[0][0] - 1000} ms after it the stick sets the mount going again"
                h.let_go(holder)
                assert [x[2] for x in h.took()] == [Cmd.JOG], f"{who}: the stick's stop did not reach the mount"
                h.run(LET_GO + 50)
                h.push(holder)
                h.run(300)
                assert h.moved(), f"{who}: let go and pushed again, the stick is still dead"
print("   on each device, stopped from each and over OSC: nothing moves again until the\n"
      "   stick is let go; the next push does; the same as the hub's clock runs over   OK")

# ---- 2. what counts as let go -----------------------------------------------------------------------
print("\n2. let go, and not let go:")
random.seed(1)
for who in HOLDERS:                          # a stop in the middle of a push, as when a speed is announced
    h = Hub(); h.push(who, late=100); h.run(500); h.estop("osc"); h.took()
    for _ in range(60):
        h.run(random.randrange(100, 200, 5)); h.jog(who, 1, 0)
    assert not h.moved(), f"{who} announcing its speed was taken for letting the stick go"
h = Hub(); h.push("pc"); h.run(500); h.estop("web"); h.run(1000); h.took(); h.let_go("pc"); h.run(LET_GO - 60); h.push("pc"); h.run(1000)
assert not h.moved(), f"a stick through its middle for less than {LET_GO} ms was taken for let go"
h.held.clear(); h.run(SILENT - 100); h.push("pc"); h.run(500)
assert not h.moved(), "a stick whose jogs were held up on the way was taken for let go"
h.held.clear(); h.run(SILENT + 100); h.push("pc"); h.run(500)
assert h.moved(), f"a stick that has said nothing for {SILENT} ms, a page closed or a cable out, is still taken for held"
h.held.clear(); h.estop("web"); h.run(1500); h.push("pc"); h.run(500)
assert not h.moved(), "a stick whose jogs were held up on the way just as the E-STOP was pressed sets the mount going"
print(f"   a stop and {LET_GO} ms, or {SILENT} ms of silence; not a speed's announcement   OK")

# Another connection's stick, and another's stop.
h = Hub(); h.push("web"); h.run(500); h.estop("pc"); h.run(1000); h.took()
h.push("other web", pan=-300); h.run(500)
got = h.moved()
assert got and all(struct.unpack(">h", x[3][:2])[0] == -300 for x in got), \
    f"with one page's stick stuck, another cannot drive the mount away, or the stuck one moves too: {got[:2]}"
h.let_go("other web"); h.jog("pc", 1, 0); h.jog("display", 1, 0); h.run(1000)
assert not h.moved(), "somebody else letting go has set the held stick going again"
h.push("pc"); h.run(500); h.estop("web"); h.run(1000); h.took(); h.push("other web", pan=-300); h.run(500)      # both number 1 of their kind
assert {struct.unpack(">h", x[3][:2])[0] for x in h.moved()} == {-300}, "a page and a PC app were taken for one"
print("   another's stick drives meanwhile, and letting that go does not free this one   OK")

# Pushed as the E-STOP went down.  The PC app sends its E-STOP three times over.
for after in (5, 50, JUST - 20):
    h = Hub(); h.estop("pc"); h.run(50); h.estop("pc"); h.run(100); h.estop("pc"); h.run(after); h.took()
    h.push("web"); h.run(4000)
    assert not h.moved(), f"a stick pushed {after} ms after the E-STOP moves the mount"
    h.let_go("web"); h.run(LET_GO + 20); h.push("web"); h.run(200)
    assert h.moved(), "...and stays dead for good"
h = Hub(); h.estop("pc"); h.run(JUST + 10); h.push("web"); h.run(200)
assert h.moved(), f"{JUST} ms after an E-STOP a new push does not move the mount"
print(f"   one pushed within {JUST} ms counts as held, a later one goes   OK")

# ---- 3. which mount ---------------------------------------------------------------------------------
print("\n3. which mount:")
h = Hub(); h.push("web", 1); h.push("pc", 2); h.run(500); h.took()
h.estop("display", 1); h.run(1000)
got = {x[1] for x in h.moved()}
assert got == {2}, f"camera 1 stopped, a stick on each of 1 and 2: jogs go to {got}"
h.held["web"][1] = 3; h.run(1000)
assert {x[1] for x in h.moved()} == {2}, "a stick held through an E-STOP moves the next camera it is turned to"
h.held["pc"][1] = 1; h.run(500)
assert {x[1] for x in h.moved()} == {1}, "somebody else's stick cannot drive the stopped mount away"
h.estop("osc"); h.run(1000)
assert not h.moved(), "an E-STOP for all leaves a stick moving its mount"
print("   one mount's E-STOP leaves the others' sticks alone; a held stick stays\n"
      "   ignored whichever camera it is turned to; one for all takes every stick   OK")

# ---- 4. OSC's jogs, which the hub repeats -----------------------------------------------------------
print("\n4. OSC's own jogs:")
# From a hub just started only: the repeat's time limit does not outlive its clock, and need not
# (test_clock_window.py: the hub restarts itself long before that).
for presser, mount, wait in [(p, m, w) for p in PRESSERS for m in (1, MOUNT_BROADCAST) for w in (JUST + 100, TTL + 1000)]:
    who = f"E-STOP on {presser} for {'all' if mount != 1 else 'its mount'}, {wait} ms ago"
    h = Hub()
    h.osc("/pts/cam/1/jog/left", 1); h.osc("/pts/cam/1/jog/slide/right", 1); h.osc("/pts/cam/2/jog", 300, 0, 0, 0)
    h.run(1000)
    assert len(h.moved(1)) >= 19, f"{who}: the jog is not repeated to begin with"
    h.estop(presser, mount)
    h.run(wait)
    late = [x for x in h.took() if x[1] == 1 and x[2] != Cmd.E_STOP]
    assert not late, f"{who}: {late[0][0] - 1000} ms after it the hub still repeats its jog: {late[0]}"
    assert not h.said()[0], f"{who}: a button is taken for a held stick"
    h.osc("/pts/cam/1/jog/left", 0); h.run(500)
    assert not h.moved(1), f"{who}: one of two buttons coming up sets the other's axis going again"
    h.osc("/pts/cam/1/jog/right", 1); h.run(500)
    got = h.moved(1)
    assert got and all(struct.unpack(">4h", x[3][:8]) == (1000, 0, 0, 0) for x in got), f"{who}: the next press gives {got[:1]}"
h = Hub(); h.osc("/pts/cam/1/jog/left", 1); h.osc("/pts/cam/2/jog/left", 1); h.run(500); h.took()
h.estop("web", 1); h.run(1000)
assert {x[1] for x in h.moved()} == {2}, "an E-STOP for one mount and OSC's jogs of two"
h = Hub(); h.osc("/pts/cam/1/jog/left", 1); h.run(500); h.estop("pc"); h.took(); h.run(JUST + 50); h.osc("/pts/cam/1/jog/left", 1); h.run(100)
assert h.moved(), "a button's release was lost, and its next press after an E-STOP does nothing"
h = Hub(); h.osc("/pts/cam/2/jog/left", 1); h.run(500); h.estop("pc", 1); h.run(100); h.osc("/pts/cam/1/jog/left", 1); h.took(); h.run(1000)
assert {x[1] for x in h.moved()} == {2}, "a button for the stopped mount and one for another were taken for one stick"
# A button pressed in the same half second: its jogs are dropped, and it need not wait for more than its own release.
h = Hub(); h.estop("pc"); h.run(200); h.osc("/pts/cam/1/jog/up", 1); h.run(3000)
assert not h.moved(), "an OSC button pressed as the E-STOP went down moves the mount"
h.osc("/pts/cam/1/jog/up", 0); h.run(LET_GO + 20); h.osc("/pts/cam/1/jog/up", 1); h.run(100)
assert h.moved(), "...and does not work after its release either"
print("   ended by an E-STOP from any device, a lost release or not; the next press goes   OK")

# ---- 5. what still goes -----------------------------------------------------------------------------
print("\n5. what still goes:")
h = Hub(); h.push("web"); h.run(500); h.estop("web"); h.run(200); h.took()
for cmd, p in ((Cmd.E_STOP, b""), (Cmd.GOTO_SLOT, bytes([3, 2, 2])), (Cmd.MOVE_REL, bytes(17)), (Cmd.START_SLIDE, bytes([1, 2])),
               (Cmd.JOG, bytes(10))):
    n = len(h.took()); h.send("web", 1, cmd, p)
    assert [x[2] for x in h.took()] == [cmd], f"{cmd!r} from the device whose stick is held did not go"
print("   from the very device whose stick is held: E-STOP, a stop, a position, an arrow, a slide   OK")

# CV Track's jogs come from the PC app too, for pan and tilt alone.
h = Hub(); h.push("pc", 1, pan=0, zoom=500, mask=0x0C)               # the app's stick, on the zoom while CV Track has pan and tilt
for _ in range(20): h.jog("pc", 2, 200, 100, mask=0x03); h.run(50)
assert {x[1] for x in h.moved()} == {1, 2}
h.estop("pc", 1); h.took()
for _ in range(20): h.jog("pc", 2, 200, 100, mask=0x03); h.run(50)
assert {x[1] for x in h.moved()} == {2}, "CV Track's camera and the app's stick on another were taken for one stick"
h = Hub()
for _ in range(20): h.jog("pc", 1, 200, 100, mask=0x03); h.run(50)
h.estop("web", 1); h.run(JUST); h.took(); h.push("pc", 1); h.run(200)
assert h.moved(), "CV Track following as the E-STOP was pressed: the app's stick, which nobody held, is dead"
print("   CV Track's jogs and the app's stick are not taken for each other   OK")

# ---- 6. CV Track ------------------------------------------------------------------------------------
print("\n6. CV Track, and an E-STOP from anywhere:")
WHERE = {"pc": 2, "usb": 2, "web": 1, "display": 3, "osc": 4}


def follow(h, ms, cam=2):
    """As the app does it: a claim every second (cv_claim.py), and a jog every 50 ms."""
    for k in range(ms // 50):
        if k % 20 == 0:
            rd = PacketReader(); rd.feed(pkt_mc_pc_track(cam, True))
            (p,) = rd.packets()
            h.send("pc", p.mount_id, p.cmd, bytes(p.payload))
        h.jog("pc", cam, 200, 100, mask=0x03); h.run(50)


for presser in PRESSERS:
    for mount in (2, MOUNT_BROADCAST):
        who = f"E-STOP on {presser} for {'all' if mount != 2 else 'its mount'}"
        h = Hub(); follow(h, 1000)
        assert len(h.moved(2)) == 20 and not h.told(), f"{who}: CV Track does not move the mount to begin with"
        h.estop(presser, mount)
        said = [(m, c, decode_mc_pc_track_lost(p)) for m, c, p in h.told()]
        word = (HUB_SENTINEL, Cmd.MC_PC_TRACK, (2, f"E-STOP on {MC_SOURCES[WHERE[presser]]}"))
        assert said == [word], f"{who}: the app is told {said}"
        h.took(); follow(h, 3000)
        assert not h.moved(), f"{who}: its next jog sets the head going again"
        assert [(m, c, decode_mc_pc_track_lost(p)) for m, c, p in h.told()] == [word] * 3, f"{who}: once with every claim it still makes"
        port = [x[3].decode() for x in h.log if x[1] == "p" and b"CV Track stopped" in x[3]]
        assert port == [f"[MULTICAM] PTS 2: CV Track stopped: E-STOP from {MC_SOURCES[WHERE[presser]]}\n"], f"{who}: on the port {port}"
        h.send("pc", HUB_SENTINEL, Cmd.MC_PC_TRACK, bytes([2, 0])); h.run(1000)
        assert not h.told(), f"{who}: told once more after it had let the camera go"
        follow(h, 500)
        assert len(h.moved(2)) == 10 and not h.told(), f"{who}: somebody picked again, and nothing moves"
h = Hub(); follow(h, 1000); h.estop("web", 3); h.took(); follow(h, 1000)
assert len(h.moved(2)) == 20 and not h.told(), "an E-STOP for another mount took CV Track's camera"
# The multicam tracker has another camera: each hears of its own.
h.send("web", 4, Cmd.MC_TAKE, bytes([0, 9])); h.told("w"); h.estop("display")
assert [m for m, c, p in h.told("w") if c == Cmd.MC_RELEASED] == [4] and [p[0] for _, _, p in h.told()] == [2], \
    "CV Track on one camera and the multicam tracker on another: one of them did not hear of the E-STOP"
print("   its camera is taken, whichever device it was: the app told where, and again with every\n"
      "   claim, no jog of its own goes on; let go and picked again it moves; another mount's\n"
      "   E-STOP leaves it alone   OK")

# ---- 7. said ----------------------------------------------------------------------------------------
print("\n7. what is said of it:")
h = Hub(); h.push("web", 3); h.push("pc", 1); h.run(500); h.said()
for _ in range(3): h.estop("pc"); h.run(50)
h.run(3000)
ev, port = h.said()
assert sorted(e[:4] for e in ev) == sorted(bytes([16, m, 0, SRC[s]]) for m, s in ((3, "WEB"), (1, "PC"))), f"events {ev}"
assert sorted(port) == ["[E-STOP] PTS 1: the stick held on the PC app is ignored until it is let go\n",
                        "[E-STOP] PTS 3: the stick held on the web app is ignored until it is let go\n"], port
h.let_go("web"); h.run(500); h.push("web", 3); h.run(300); h.estop("osc", 3); h.run(300)
ev2, _ = h.said()
assert [e[:4] for e in ev2] == [bytes([16, 3, 0, SRC["WEB"]])], f"held through a second E-STOP: {ev2}"

from comms.bridge import Bridge
heard = []
grip = logging.Handler(); grip.emit = lambda rec: heard.append((rec.levelname, rec.getMessage()))
logging.getLogger().addHandler(grip); logging.getLogger().setLevel(logging.INFO)
bridge = Bridge.__new__(Bridge)
for e in ev + [bytes([16, 0, 0, SRC["DISPLAY"], 0, 0, 0, 0, 1])]:
    class P: payload = e; mount_id = 0xFE; cmd = Cmd.HUB_EVENT
    Bridge._note_hub_event(bridge, P)
want = [("WARNING", f"E-STOP: the stick held on {who}, for {cam}, is ignored until it has been let go")
        for who, cam in (("the web app", "cam3"), ("the PC app", "cam1"), ("a hub display", "every mount"))]
assert sorted(heard) == sorted(want), "\n".join(map(str, heard))
print("   once for each stick and E-STOP, on the port and in the PC app's log   OK")

# ---- 8. the rule on its own -------------------------------------------------------------------------
print("\n8. many connections, and weeks:")
c = ctypes.CDLL(f"{TMP}/hub.so")
JOG, REST = struct.pack(">4h", 500, 0, 0, 0) + bytes([2, 2]), bytes(10)


def rule(now, p=None, src="WEB", of=0, mount=1):
    return c.rule(ctypes.c_uint32(now), p is None, mount, p or b"", len(p or b""), SRC[src], ctypes.c_uint32(of))


assert rule(1000, JOG, of=1) == 0
rule(1010)
for k in range(400):                          # pages come and go while the first one's stick is held
    assert rule(1050 + 50 * k, JOG, of=1) == (2 if k == 0 else 1), f"forgotten after {k} others"
    rule(1055 + 50 * k, REST, of=100 + k)
    if k >= 12: assert rule(1060 + 50 * k, JOG, of=100 + k) == 0, "another page's stick"
assert STICKS >= 8
# Nobody has touched a stick for as long as the clock takes to come round, and for half of that.
for gap in (2 ** 31, 2 ** 32 - 200, 2 ** 32 + 50):
    t = 5_000_000
    rule(t, REST, of=9); assert rule(t + 5, JOG, of=9) == 0; rule(t + 10, REST, of=9)
    t += gap
    assert rule(t, JOG, of=9) == 0, f"a stick at rest for {gap} ms is dropped"
    rule(t + 20, REST, of=9)
# In the clock's last minute, where a time of 0 looks like one that is still to come.
c = ctypes.CDLL(shutil.copy(f"{TMP}/hub.so", f"{TMP}/last.so"))
t = 2 ** 32 - 30_000
rule(t, JOG, of=1); rule(t + 50); rule(t + 100, JOG, of=1); rule(t + 700, JOG, of=2)
assert rule(t + 750, JOG, of=1) == 1, "a new stick took the held one's place with free ones left"
print("   the held one is remembered while others come and go; nothing sticks after weeks   OK")

# ---- 9. where it is wired ---------------------------------------------------------------------------
print("\n9. where it is wired:")
code = re.sub(r"//.*", "", HUB)
fwd, ui = re.sub(r"//.*", "", cut(FORWARD)), re.sub(r"//.*", "", cut(UI))
for name, body in (("forward_to_mounts", fwd), ("ui_send_to_mount", ui)):
    at = body.index("if (estop_note_cmd(")
    for later in ("multicam_note_cmd(", "rg_command(", "names_note_mount_cmd(", "broadcast_to_mounts_routed(", "send_to_mount_routed("):
        assert at < body.index(later), f"{name}: {later}…) before the rule: a dropped jog has done something already"
assert fwd.index("mc_cv_late(") < fwd.index("estop_note_cmd("), "CV Track's jogs are judged first"
assert "forward_to_mounts(pkt, MC_SRC_PC, (uint32_t)i + 1);" in code and "forward_to_mounts(pkt, MC_SRC_WEB, ws_msg.client);" in code, \
    "each connection is its own stick: the number of the TCP slot, and of the browser"
assert "eh_stop(" in cut(RULE_HERE) and "osc_jogs_end(mount_id);" in cut(RULE_HERE)
# Who makes a jog of their own: OSC's repeats, through ui_send_to_mount(); the multicam tracker's, whose camera the
# E-STOP takes from it (multicam_hold.h); and one already on its way, rewritten for a mount in a recall.
makes = {re.findall(r"^static [^\n(]*?(\w+)\([^;]*?\) \{", code[:m.start()], re.M)[-1] for m in re.finditer(r"\bCMD_JOG\b", code)
         if re.search(r"(build_packet|ui_send_to_mount)\([^;]*$", code[:m.start()])}
assert makes == {"osc_send_jog_pkt", "handle_multicam_cmd", "send_to_mount_routed"}, f"jogs are made in {sorted(makes)}"
print("   before anything a jog does, in both ways to a mount; nobody else makes one   OK")

shutil.rmtree(TMP, ignore_errors=True)
print("\nALL CHECKS PASSED")
sys.stdout.flush()
os._exit(0)
