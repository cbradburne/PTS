"""The hub's part in the locations and the red and green borders: the switchers asked,
everybody told.

tools/test_on_air.py takes the shared headers to pieces.  Here the hub's own code round
them (firmware/esp32_hub_eth, "The locations") is compiled for this computer and asks
simulated switchers (tools/atem_sim.py) over a real network socket, with the clients, the
display, the mounts and the settings' store as stand-ins.

WHAT THIS TEST IS PROTECTING.

  the settings       kept, and used again after a restart; a wrong address changes nothing;
                     another address closes the old connection
  everybody told     the clients, the display and OSC at every change; the mounts in the
                     hub's own ping, behind the time, where older firmware does not look
  at once            a mount whose border changes gets a ping of its own there and then,
                     and only that mount, and only one that is there
  its own word       a client cannot say what is on air; the hub says who does
  the test           also when it is asked for early in a pass of the loop, by a phone on
                     a satellite, with a clock newer than the pass
  OSC                camera by camera, or all the inputs of one location at once
  two locations      each with its own switcher, told apart by its address; a change at
                     one does not break the other's connection; both kept, a removed one
                     too
  the multiviews     told when the switcher has finished describing them, and when asked

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import ctypes
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "tools"), str(REPO / "pc_app")]
from atem_sim import OnTheNetwork, Switcher
from comms import locations, on_air
from comms.protocol import Cmd, PacketReader

cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not cxx or sys.platform == "win32":
    print("no C++ compiler with BSD sockets — skipping the hub's on-air part.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

HUB = (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text(encoding="utf-8")


def cut(start, end, with_end=False):
    assert HUB.count(start) == 1, f"{start!r} is in the hub {HUB.count(start)} times"
    a = HUB.index(start)
    return HUB[a:HUB.index(end, a) + (len(end) if with_end else 0)] + "\n"


# The head of osc_dispatch(), down to the camera's number and the verb, and of all the
# verbs only this one.
osc = cut("static void osc_dispatch(const char *addr", '    if (strcmp(verb, "estop") == 0) {')
verb = cut('} else if (strcmp(verb, "onair") == 0', '\n    } else if', True)
osc += "    " + verb[len("} else "):verb.rindex("\n    } else if")] + "\n    }\n}\n"

SRC = r'''
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <netinet/in.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <unistd.h>
#include <map>
#include <string>
#include <vector>
#include "firmware/shared/protocol.h"
#include "firmware/shared/disp_uart.h"
#include "firmware/shared/on_air.h"
#define MC_SRC_HUB 0
#define MC_SRC_OSC 1

static uint32_t _now;
static uint32_t millis() { return _now; }
static uint32_t esp_random() { return 4711; }
static struct { void printf(const char *f, ...) { va_list a; va_start(a, f); vfprintf(stderr, f, a); va_end(a); }
                void println(const char *s) { fprintf(stderr, "%s\n", s); } } Serial;

// The settings' store, which outlives the hub.
static std::map<std::string, std::string> _store;
struct Prefs {
    std::string ns;
    void   begin(const char *n, bool) { ns = n; }
    void   end() {}
    size_t getBytesLength(const char *k) { return _store.count(ns + k) ? _store[ns + k].size() : 0; }
    size_t getBytes(const char *k, void *p, size_t n) {
        const std::string v = _store.count(ns + k) ? _store[ns + k] : "";
        if (v.empty() || v.size() > n) return 0;
        memcpy(p, v.data(), v.size());
        return v.size();
    }
    void   putBytes(const char *k, const void *p, size_t n) { _store[ns + k].assign((const char *)p, n); }
    uint8_t getUChar(const char *k, uint8_t none) { return _store.count(ns + k) ? (uint8_t)_store[ns + k][0] : none; }
    void   putUChar(const char *k, uint8_t v) { _store[ns + k].assign((const char *)&v, 1); }
    void   remove(const char *k) { _store.erase(ns + k); }
};
static Prefs _prefs;

// The test's clock is a simulated one, and this computer's network takes a moment, longer
// when it is busy.  So whoever sends waits until the packet is there: no time has passed.
static int waiting(int fd) {                      // packets nobody has read yet
#ifdef SO_NUMRCVPKT                               // macOS; Linux is there before sendto() is back
    int n; socklen_t l = sizeof(n);
    if (!getsockopt(fd, SOL_SOCKET, SO_NUMRCVPKT, &n, &l)) return n;
#endif
    return -1;
}
static ssize_t send_and_wait(int fd, const void *p, size_t n, const struct sockaddr_in &a, int to_fd) {
    const int     before = waiting(to_fd);
    const ssize_t r      = ::sendto(fd, p, n, MSG_DONTWAIT, (const struct sockaddr *)&a, sizeof(a));
    for (int i = 0; r >= 0 && before >= 0 && waiting(to_fd) == before; i++) {
        if (i == 50000) { fprintf(stderr, "a packet got lost on this computer\n"); break; }        // 5 s
        usleep(100);
    }
    return r;
}

// The switchers are at 10.0.0.1, 10.0.0.2 and so on; really on ports of this computer.
static int _ports[4], _sockets[4];
static int _sent;
static struct { int port; uint32_t ip; int as; } _stranger;       // where he says he is
static ssize_t net_sendto(int fd, const void *p, size_t n, int flags, struct sockaddr *to, socklen_t) {
    struct sockaddr_in a = *(struct sockaddr_in *)to;
    _sent++;
    const uint32_t ip = ntohl(a.sin_addr.s_addr);
    if (ip - 0x0A000001U >= 4 || !_ports[ip - 0x0A000001U] || a.sin_port != htons(ATEM_PORT)) return (ssize_t)n;   // nobody there
    a.sin_port        = htons(_ports[ip - 0x0A000001U]);
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    return send_and_wait(fd, p, n, a, _sockets[ip - 0x0A000001U]);
}
static ssize_t net_recvfrom(int fd, void *p, size_t n, int flags, struct sockaddr *from, socklen_t *size) {
    const ssize_t r = ::recvfrom(fd, p, n, flags, from, size);
    struct sockaddr_in &a = *(struct sockaddr_in *)from;
    for (int i = 0; r > 0 && i < 4; i++)
        if (a.sin_port == htons(_ports[i])) { a.sin_port = htons(ATEM_PORT); a.sin_addr.s_addr = htonl(0x0A000001U + i); return r; }
    if (r > 0 && a.sin_port == htons(_stranger.port)) { a.sin_port = htons(_stranger.as); a.sin_addr.s_addr = htonl(_stranger.ip); }
    return r;
}

// Everybody who is told: 'c' the clients on USB and the network, 'w' the web pages,
// 'd' the display, 'm' a mount.
typedef void (*Told)(char who, int mount, int cmd, const uint8_t *p, int n);
static Told _told;
static void broadcast_to_all(const uint8_t *p, size_t n) { _told('c', 0, 0, p, (int)n); }
static struct { void binaryAll(const uint8_t *p, size_t n) { _told('w', 0, 0, p, (int)n); } } _ws;
static int  Serial1;
static bool _locked;
static void disp_lock()   { _locked = true; }
static void disp_unlock() { _locked = false; }
static void disp_uart_send(int &, uint8_t type, const uint8_t *p, uint8_t n) { _told(_locked ? 'd' : '!', 0, type, p, n); }
static void ui_send_to_mount(uint8_t m, CmdType cmd, const uint8_t *p, uint8_t n, uint8_t = MC_SRC_HUB) { _told('m', m, cmd, p, n); }
static uint32_t _last_client_cmd_ms;
static uint8_t  _there = 0x1F;
static bool mount_is_active(int i, uint32_t) { return _there >> i & 1; }
static uint32_t _osc_jog_until[NUM_MOUNTS];
static int      _osc_jog[NUM_MOUNTS][4];
static uint16_t _osc_peer_port = 9000;
static uint8_t  _mount_last_state[NUM_MOUNTS], _mount_target[NUM_MOUNTS], _mount_pt_preset[NUM_MOUNTS], _mount_sl_preset[NUM_MOUNTS];
static uint8_t  _mount_flags[NUM_MOUNTS], _mount_la_subject[NUM_MOUNTS];
static uint16_t _mount_slot_occ[NUM_MOUNTS], _mount_slot_at[NUM_MOUNTS];
static bool mount_has_slider(int) { return true; }
static void osc_send_int(const char *addr, int32_t v) { _told('o', 0, v, (const uint8_t *)addr, (int)strlen(addr)); }

WRITE_BE32
ON_AIR
HEARTBEAT
FEEDBACK
OSC

extern "C" {
void told_to(Told t) { _told = t; }
void boot(uint32_t now, const int *ports, const int *sockets) {
    _now = now; memcpy(_ports, ports, sizeof(_ports)); memcpy(_sockets, sockets, sizeof(_sockets));
    locations_load(); switchers_open(millis());
}
int  my_port() { struct sockaddr_in a = {}; socklen_t n = sizeof(a); return _atem_fd >= 0 && !getsockname(_atem_fd, (struct sockaddr *)&a, &n) ? ntohs(a.sin_port) : 0; }
// Somebody's packet for a port of this computer, most likely the hub's.
void deliver(int fd, const uint8_t *p, int n, int port) {
    struct sockaddr_in a = {};
    a.sin_family = AF_INET; a.sin_port = htons(port); a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    send_and_wait(fd, p, n, a, port == my_port() ? _atem_fd : -1);
}
void display_asks() { disp_send_locations(); }
// One pass of loop(), begun at `now`: a command, taken when the clock is `later` ms on, and
// the poll as loop() calls it.
void pass(uint32_t now, const uint8_t *cmd, int n, int later) {
    _now = now + later;
    ParsedPacket p = {};
    p.cmd = (CmdType)(cmd ? cmd[0] : 0); p.payload = (uint8_t *)cmd + 1; p.payload_len = (uint8_t)(n - 1);
    if (cmd && !handle_location_cmd(p)) _told('?', 0, p.cmd, p.payload, p.payload_len);
    ON_AIR_CALL
}
void beat() { send_heartbeat(); }
void osc(const char *addr, const int32_t *a, int n) {
    float f[8]; for (int i = 0; i < n; i++) f[i] = (float)a[i];
    osc_dispatch(addr, a, f, n);
}
void there(int mask) { _there = (uint8_t)mask; }
void surface(int force) { for (int i = 0; i < NUM_MOUNTS; i++) osc_feedback_mount(i, force); }
void stranger(int port, uint32_t ip, int as) { _stranger = { port, ip, as }; }
int  sent() { return _sent; }
int  of(int cam) { return _on_air.marks.of((uint8_t)cam); }
int  sockets_open() { int n = 0; for (int fd = 3; fd < 256; fd++) { int t; socklen_t l = sizeof t;
    if (getsockopt(fd, SOL_SOCKET, SO_TYPE, &t, &l) == 0) n++; } return n; }
uint32_t client_ms() { return _last_client_cmd_ms; }
// The store: entry i of it, -1 when there is none; and one put into it.
int  stored(int i, char *key, uint8_t *val) {
    for (auto &e : _store)
        if (i-- == 0) { strcpy(key, e.first.c_str()); memcpy(val, e.second.data(), e.second.size()); return (int)e.second.size(); }
    return -1;
}
void store(const char *key, const uint8_t *val, int n) { _store[key].assign((const char *)val, n); }
}
'''
SRC = (SRC.replace("WRITE_BE32", cut("static void write_be32(", "\n}\n", True)
                   if "static void write_be32(" in HUB else "")
          .replace("ON_AIR_CALL", cut("    on_air_poll(", ";", True))
          .replace("HEARTBEAT", cut("void send_heartbeat() {", "\n}\n", True))
          .replace("\nFEEDBACK\n", "\n" + cut("#define OSC_SLOT_EMPTY ", "static void osc_feedback_mount(") +
                   cut("static void osc_feedback_mount(", "\n}\n", True))
          .replace("\nON_AIR\n", "\n" + cut("static int      _atem_fd      = -1;",
                                             "// Hub-scoped pairing commands from any client")
                   .replace("::sendto(", "net_sendto(").replace("::recvfrom(", "net_recvfrom("))
          .replace("\nOSC\n", "\n" + osc))

TMP = tempfile.mkdtemp(prefix="onairhub-")
r = subprocess.run([cxx, "-std=gnu++17", "-O1", "-w", "-shared", "-fPIC", "-x", "c++", "-",
                    "-I", str(REPO), "-o", f"{TMP}/hub.so"], input=SRC, capture_output=True, text=True)
assert r.returncode == 0, r.stderr[:3000]
TOLD = ctypes.CFUNCTYPE(None, ctypes.c_char, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_uint8), ctypes.c_int)


class Hub:
    """A hub, from power-on.  Each has a library of its own: what it knows is static in it."""
    count = 0

    def __init__(self, *sw, now=1000, store=()):
        Hub.count += 1
        lib = f"{TMP}/hub{Hub.count}.so"
        shutil.copy(f"{TMP}/hub.so", lib)
        self.c = ctypes.CDLL(lib)
        self.cb = TOLD(lambda who, m, cmd, p, n: self.log.append((who.decode(), m, cmd, bytes(p[:n]))))
        self.c.told_to(self.cb)
        self.sw, self.now, self.log = sw, now, []         # 10.0.0.1, and so on
        for key, val in store:
            self.c.store(key, val, len(val))
        for s in sw:
            s.send = lambda b, s=s: self.deliver(s.sock, b, s.peer[1])
        self.c.boot(ctypes.c_uint32(now), (ctypes.c_int * 4)(*[s.port for s in sw]),
                    (ctypes.c_int * 4)(*[s.sock.fileno() for s in sw], *[-1] * (4 - len(sw))))

    def deliver(self, sock, b, port):
        self.c.deliver(sock.fileno(), b, len(b), port)

    def store(self):
        """What it has kept, for the next one."""
        out, key, val = [], ctypes.create_string_buffer(64), ctypes.create_string_buffer(256)
        while (n := self.c.stored(len(out), key, val)) >= 0:
            out.append((key.value, val.raw[:n]))
        return out

    def run(self, ms, cmd=None, later=0):
        """Passes of 5 ms; the command comes in with the first."""
        for _ in range(ms // 5):
            self.now += 5
            b = bytes([cmd[0]]) + cmd[1] if cmd else None
            self.c.pass_(ctypes.c_uint32(self.now), b, len(b) if b else 1, later)
            cmd = None
            for sw in self.sw:
                sw.turn(self.now)

    def take(self):
        log, self.log[:] = list(self.log), []
        return log

    def osc(self, addr, *a):
        self.c.osc(addr.encode(), (ctypes.c_int32 * 8)(*a), len(a))


def client(pkt):
    """A client's command, as the hub's parser hands it on."""
    rd = PacketReader(); rd.feed(pkt)
    (p,) = rd.packets()
    return int(p.cmd), bytes(p.payload)


def packets(log, who):
    rd = PacketReader()
    for w, _, _, b in log:
        if w == who:
            rd.feed(b)
    return [(p.cmd, bytes(p.payload)) for p in rd.packets()]


def marks(log, who="c"):
    return [on_air.decode_marks(p) for c, p in packets(log, who) if c == Cmd.ON_AIR]


def told(log, who="c"):
    return [locations.decode(p) for c, p in packets(log, who) if c == Cmd.LOCATION]


def views(log):
    return [(p[0], p[1], p[2], p[3], struct.unpack(">16H", p[4:])) for c, p in packets(log, "c") if c == Cmd.MULTIVIEW]


def at(address, inputs=(1, 2, 3, 4, 5), cams=(1, 2, 3, 4, 5), name="", number=0):
    return client(locations.pkt_set(locations.Location(number, address, cams, inputs, name)))


def pings(log):
    return [(m, on_air.decode_marks(p[4:])) for w, m, c, p in log if w == "m" and c == Cmd.PING]


ctypes.CDLL.pass_ = property(lambda s: s["pass"])         # a word of Python's own

# ---------------------------------------------------------------------------
print("1. The switcher's address, and what it says:")
sw = OnTheNetwork(Switcher())
sw.switcher.program, sw.switcher.preview = {3}, {4}
hub = Hub(sw)
hub.run(200)
assert hub.take() == [] and not sw.switcher.client, "without an address it says or asks something"
hub.run(100, client(locations.pkt_ask()))
(s,) = told(hub.take())
assert s == locations.Location(), s
hub.run(500, at("10.0.0.1", (1, 3, 4, 0, 24), name="Concert hall"))
log = hub.take()
states = [s.state for s in told(log)]
assert states[0] == locations.CALLING and states[-1] == locations.CONNECTED, states
s = told(log)[-1]
assert (s.switcher, s.address, s.name, s.saved) == ("ATEM 2 M/E Constellation HD", "10.0.0.1", "Concert hall", True), s
assert len(states) <= 4, f"the same said {len(states)} times"
assert told(log) == told(log, "w"), "the web pages are told something else"
got = marks(log)
assert got and got[-1] == on_air.Marks(on_air.ATEM, 0b00010, 0b00100), got
print(f"   {s.switcher_text()}: CAM 2 on air, CAM 3 on preview    OK")
assert [p for w, _, c, p in log if w == "d" and c == 0x18] == [bytes([0, 1, 1, 2, 3, 4, 5]) + b"Concert hall"], log
hub.c.display_asks()
assert [p for w, _, c, p in hub.take() if w == "d" and c == 0x18] == [bytes([0, 1, 1, 2, 3, 4, 5]) + b"Concert hall"]
print("   the display is told the location's name and cameras  OK")

# ---------------------------------------------------------------------------
print("\n2. At a cut:")
hub.run(1000); hub.take()
hub.c.there(0b10111)                                       # CAM 4 is off
sw.switcher.cut({4}, {3, 24})                              # CAM 3 on air; 2 and 5 on preview
hub.run(60)
log = hub.take()
new = on_air.Marks(on_air.ATEM, 0b00100, 0b10010)
assert marks(log) == marks(log, "w") == [new], (marks(log), marks(log, "w"))
assert [on_air.decode_marks(p) for w, _, c, p in log if w == "d" and c == 0x17] == [new], log
print("   PC app, web pages and display, once each           OK")
assert pings(log) == [(2, new), (3, new), (5, new)], pings(log)
sw.switcher.cut({4}, {3})
hub.run(60)
assert [m for m, _ in pings(hub.take())] == [5], "not only the mount whose border changed"
sw.switcher.cut({7}, set()); hub.run(60)
assert [m for m, _ in pings(hub.take())] == [2, 3]
sw.switcher.cut({7}, {8}); hub.run(60)
assert pings(hub.take()) == [], "inputs no camera is on, and a mount is told"
hub.c.there(0b01111); sw.switcher.cut({24}, {8}); hub.run(60)
assert hub.c.of(5) == on_air.PROGRAM and pings(hub.take()) == [], "CAM 5 is off, and is told that it is on air"
print("   a ping to each mount whose border changed, no other OK")
# And over OSC, to a surface that shows it too.
def surface(force=0):
    hub.take(); hub.c.surface(force)
    return {p.decode(): v for w, _, v, p in hub.take() if w == "o" and p.endswith(b"/onair")}
now = surface(1)
assert len(now) == 20 and {a: v for a, v in now.items() if v} == {"/pts/cam/5/onair": 2}, now
assert surface() == {}, "nothing new, and it is sent again"
sw.switcher.cut({1}, {24}); hub.run(60)
assert surface() == {"/pts/cam/5/onair": 1, "/pts/cam/1/onair": 2}
sw.switcher.cut({7}, {8}); hub.run(60); hub.take()
print("   and a surface over OSC, what is new                 OK")
assert hub.c.client_ms() > hub.now - 1000, "the maintenance restart may come in the middle of a show"

# ---------------------------------------------------------------------------
print("\n3. The hub's own ping, every two seconds:")
hub.take(); hub.c.beat()
((who, m, cmd, p),) = hub.take()
assert (who, m, cmd) == ("m", 0, Cmd.PING) and len(p) == 13, (who, m, cmd, p)
assert struct.unpack(">I", p[:4])[0] == hub.now, "the time is not in front"
assert on_air.decode_marks(p[4:]) == on_air.Marks(on_air.ATEM, 0, 0)
print("   the time in front as ever, the marks behind it      OK")
hub.run(12_000)
again = marks(hub.take())
assert 2 <= len(again) <= 3 and set(again) == {on_air.Marks(on_air.ATEM, 0, 0)}, again
print("   and to the clients again every five seconds         OK")

# ---------------------------------------------------------------------------
print("\n4. The settings:")
for only_the_hub in (Cmd.ON_AIR, Cmd.MULTIVIEW):
    hub.run(50, (int(only_the_hub), bytes([on_air.ATEM]) + bytes(35)))
    assert hub.take() == [], f"a client says {only_the_hub.name}, and the hub passes it on"
print("   a client cannot say what is on air                  OK")
for bad in (b"", bytes([0]), bytes([0, 10, 0, 0])):
    hub.run(50, (int(Cmd.LOCATION), bytes([locations.OP_SET]) + bad))
    assert told(hub.take())[0].address == "10.0.0.1", "half an address was taken"
hub.run(50, at("10.0.0.1", (5, 4, 3, 2, 1), name="Hall"))
s = told(hub.take())[0]
assert (s.inputs, s.name) == ((5, 4, 3, 2, 1), "Hall")
assert sw.switcher.client["session"] == 0x8001, "other inputs, and it connected anew"
sw2 = OnTheNetwork(Switcher())
next_one = Hub(sw2, now=5, store=hub.store())              # its power off and on
next_one.run(500)
s = told(next_one.take())[-1]
assert (s.state, s.address, s.inputs, s.name, s.saved) == (locations.CONNECTED, "10.0.0.1", (5, 4, 3, 2, 1), "Hall", True), s
print("   kept, and used again after a restart                OK")
hub.run(300, at(""))
log = hub.take()
assert told(log)[-1].state == locations.SWITCHER_NONE and marks(log)[-1].who == on_air.NOBODY, (told(log), marks(log))
heard, sent = sw.switcher.client["heard"], hub.c.sent()
hub.run(12_000)
assert not sw.switcher.client and hub.c.sent() == sent, "it goes on calling the switcher it was told to leave"
print("   no address: the switcher left alone, no borders     OK")

# ---------------------------------------------------------------------------
print("\n5. The test:")
for later in (0, 3):
    hub.run(7000); hub.take()
    hub.run(6500, client(locations.pkt_test(0)), later=later)
    steps = [m for m in marks(hub.take()) if m.who == on_air.TEST]
    seen = [(m.program, m.preview) for m in steps]
    assert seen == [(0, 1), (1, 2), (2, 4), (4, 8), (8, 16), (16, 0)], f"clock {later} ms on: {seen}"
print("   green and red through every camera, once            OK")
print("   also asked for with a clock newer than the pass     OK")

# ---------------------------------------------------------------------------
print("\n6. OSC, without a switcher:")
hub.osc("/pts/cam/4/onair", 2); hub.osc("/pts/cam/1/onair", 1); hub.run(60)
assert marks(hub.take())[-1] == on_air.Marks(on_air.OSC, 0b01000, 0b00001)
hub.osc("/pts/cam/4/onair", 0); hub.osc("/pts/cam/99/onair", 2); hub.osc("/pts/cam/2/onair"); hub.run(60)
assert marks(hub.take())[-1] == on_air.Marks(on_air.OSC, 0, 0b00001)
hub.osc("/pts/onair/program", 2, 5); hub.osc("/pts/onair/preview", 3); hub.osc("/pts/onair/other", 1); hub.run(60)
assert marks(hub.take())[-1] == on_air.Marks(on_air.OSC, 0b10010, 0b00100)
hub.osc("/pts/onair/program"); hub.run(60)
assert marks(hub.take())[-1] == on_air.Marks(on_air.OSC, 0, 0b00100)
print("   camera by camera, or all the inputs at once         OK")
hub.run(300, at("10.0.0.1"))
hub.take(); hub.osc("/pts/cam/1/onair", 2); hub.run(100)
assert marks(hub.take()) == [] and hub.c.of(1) == on_air.OFF, "with a switcher's address OSC counts too"
print("   not once the switcher's address is set              OK")

# ---------------------------------------------------------------------------
print("\n7. A second location, with a switcher of its own:")
hall, foyer = OnTheNetwork(Switcher()), OnTheNetwork(Switcher(b"ATEM Foyer"))
hall.switcher.program, hall.switcher.preview = {1}, {2}
foyer.switcher.program, foyer.switcher.preview = {2}, {1}
hub = Hub(hall, foyer)
hub.run(400, at("10.0.0.1", (1, 2, 0, 0, 0), (1, 2, 3, 0, 0), "Concert hall"))
session = hall.switcher.client["session"]
hub.take()
hub.run(500, at("10.0.0.2", (1, 2, 0, 0, 0), (4, 5, 0, 0, 0), "Foyer", 1))
log = hub.take()
assert {(s.number, s.name, s.switcher, s.there) for s in told(log)[-2:]} >= {(1, "Foyer", "ATEM Foyer", 3)}, told(log)[-2:]
assert marks(log)[-1] == on_air.Marks(on_air.ATEM, 0b10001, 0b01010), marks(log)[-1]
assert [p for w, _, c, p in log if w == "d" and c == 0x18] == [bytes([0, 3, 1, 2, 3, 0, 0]) + b"Concert hall",
                                                               bytes([1, 3, 4, 5, 0, 0, 0]) + b"Foyer"]
hall.switcher.cut({9}, {2}); hub.run(60)
assert marks(hub.take()) == [on_air.Marks(on_air.ATEM, 0b10000, 0b01010)], "a cut in the hall, and the foyer's borders change"
hall.switcher.cut({1}, {2}); hub.run(60); hub.take()
print("   each switcher's word for its own cameras            OK")
assert hall.switcher.client["session"] == session and not hall.switcher.bad and not foyer.switcher.bad
hub.run(300, at("10.0.0.2", (1, 2, 0, 0, 0), (4, 5, 0, 0, 0), "Bar", 1))
assert foyer.switcher.client["session"] == 0x8001, "another name, and it connected anew"
print("   the first one's connection goes on undisturbed      OK")
import socket
stranger = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
hub.take()
lie = foyer.switcher._packet(0x01, foyer.switcher.client["session"], foyer.switcher.client["id"] + 1, foyer.switcher.tally())
foyer.switcher.program = {2}
from atem_sim import field
lie = foyer.switcher._packet(0x01, foyer.switcher.client["session"], foyer.switcher.client["id"] + 1,
                             field(b"TlSr", struct.pack(">HHB", 1, 1, 1)))
stranger.bind(("127.0.0.1", 0))
for ip, port in ((0x0A00004D, 9910), (0x0A000002, 5000)):      # at another address; and at the switcher's, another program
    hub.c.stranger(stranger.getsockname()[1], ctypes.c_uint32(ip), port)
    hub.deliver(stranger, lie, hub.c.my_port())
    hub.run(50)
    assert marks(hub.take()) == [], f"somebody at {ip:#x}, port {port} says what is on air, and it counts"
print("   what comes from any other address does not count    OK")
back = Hub(OnTheNetwork(Switcher()), OnTheNetwork(Switcher()), store=hub.store())
back.run(300, client(locations.pkt_ask()))
got = {s.number: (s.name, s.shown, s.state) for s in told(back.take())}
assert got == {0: ("Concert hall", [1, 2, 3], locations.CONNECTED), 1: ("Bar", [4, 5], locations.CONNECTED)}, got
hub.run(300, client(locations.pkt_remove(0)))
log = hub.take()
assert [(s.number, s.there) for s in told(log)] == [(1, 2)] and marks(log)[-1] == on_air.Marks(on_air.ATEM, 0b10000, 0b01000), told(log)
assert b"locationsloc0" not in dict(hub.store()), "its settings stay in the memory"
back = Hub(OnTheNetwork(Switcher()), OnTheNetwork(Switcher()), store=hub.store())
back.run(300, client(locations.pkt_ask()))
assert {s.number for s in told(back.take())} == {1}, "one that was removed is back after a restart"
hub.run(50, client(locations.pkt_remove(1)))
assert [s.number for s in told(hub.take())] == [1], "the last one can be removed"
print("   both kept over a restart; so is that one is removed OK")
hub.run(50, at("", (7, 8, 0, 0, 0), (9, 10, 0, 0, 0), "Bar", 2)); hub.take()
hub.osc("/pts/onair/3/program", 8); hub.osc("/pts/onair/3/preview", 7); hub.osc("/pts/onair/9/program", 7); hub.run(60)
assert marks(hub.take())[-1] == on_air.Marks(on_air.ATEM | on_air.OSC, 0b10_0001_0000, 0b01_0000_1000)
print("   OSC for one location: /pts/onair/3/program          OK")
one = OnTheNetwork(Switcher())
hub = Hub(one)
hub.run(300, at("10.0.0.1", (1, 0, 0, 0, 0), (1, 0, 0, 0, 0), "Stage"))
hub.run(300, at("10.0.0.1", (2, 0, 0, 0, 0), (6, 0, 0, 0, 0), "Choir", 1))
log = hub.take()
assert one.switcher.next_session == 0x8002, "two locations on one switcher, and it is asked twice"
assert {s.number: s.state for s in told(log)} == {0: locations.CONNECTED, 1: locations.CONNECTED}, told(log)
assert marks(log)[-1] == on_air.Marks(on_air.ATEM, 0b1, 0b100000), marks(log)[-1]
hub.run(300, client(locations.pkt_remove(0)))
assert marks(hub.take())[-1] == on_air.Marks(on_air.ATEM, 0, 0b100000), "the first of the two goes, and the other's is gone"
print("   two on one switcher: asked once, for both           OK")

# ---------------------------------------------------------------------------
print("\n8. The multiviews:")
hall = OnTheNetwork(Switcher())
hub = Hub(hall)
hub.run(1000, at("10.0.0.1"))
got = views(hub.take())
top, everything = (10011, 0, 10010, 0, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8), (10021, 10020, *range(9, 21), 6000, 3010)
assert got == [(0, 0, 2, 0x0C, top), (0, 1, 2, 0x0F, everything)], got
hub.run(3000)
assert views(hub.take()) == [], "said again, and nothing has changed"
hall.switcher.arrange(0, 0x0C, [1] * 16); hub.run(50)
hall.switcher.arrange(0, 0x0F, range(1, 17)); hub.run(400)
got = views(hub.take())
assert got == [(0, 0, 2, 0x0F, tuple(range(1, 17))), (0, 1, 2, 0x0F, everything)], got
print("   once the switcher has described them, and after a change  OK")
hub.run(50, client(locations._pkt(4, bytes([0]))))
assert views(hub.take()) == got
hub.run(50, client(locations._pkt(4, bytes([3])))); hub.run(50, client(locations._pkt(4, bytes([200]))))
assert hub.take() == [], "a location that is not there"
print("   and when somebody asks                                    OK")

shutil.rmtree(TMP, ignore_errors=True)
print("\nALL CHECKS PASSED")
