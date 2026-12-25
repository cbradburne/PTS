"""Which mount is which camera: the hub's pairings, for camera numbers up to 20.

The hub's own code for it (firmware/esp32_hub_eth) and the satellite's list of partners
(firmware/esp32_satellite) are compiled for this computer, with the settings' store, the
radio, the display and the clients as stand-ins.

WHAT THIS TEST IS PROTECTING.

  no pairing lost     a hub from before keeps its five through the update; one that goes
                      back to its older firmware still has them; and forward again, all of
                      them.  Lost, somebody has to walk round every mount
  one camera each     a mount numbered again by an older hub is not two cameras after it
  the rules           the first contact, a new number, and a number that is taken, also
                      above five
  everybody told      the display cameras 1 to 5 as ever and the rest behind them, in
                      frames short enough for its link; PC app and web pages all at once
  a satellite         a mount numbered again on its own screen goes on getting its
                      commands: its old number used to take the radio's only entry for it
                      along when it aged out, a minute later
  the radio's list    never more partners than it can have, and each of them once

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import ctypes
import pathlib
import shutil
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
from comms.protocol import NUM_MOUNTS, Cmd, PacketReader, decode_mount_table

cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not cxx or sys.platform == "win32":
    print("no C++ compiler — skipping the hub's pairings.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

HUB = (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text(encoding="utf-8")
SAT = (REPO / "firmware/esp32_satellite/esp32_satellite.ino").read_text(encoding="utf-8")


def cut(src, start, end="\n}\n", with_end=True):
    assert src.count(start) == 1, f"{start!r} is there {src.count(start)} times"
    a = src.index(start)
    return src[a:src.index(end, a) + (len(end) if with_end else 0)] + "\n"


STUBS = r'''
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <map>
#include <string>
#include <vector>
#include "firmware/shared/protocol.h"
#include "firmware/shared/disp_uart.h"
#define DEMO_MODE 0
#define ESP_NOW_MAX_TOTAL_PEER_NUM 20          // esp_now.h
static uint32_t _now;
static uint32_t millis() { return _now; }
static struct { void printf(const char *, ...) {} void println(const char *) {} } Serial;

// The radio's list of partners, as ESP-NOW keeps it: by address, 20 at most.
static std::vector<std::string> _air;
static bool _over;
static std::string mac_of(const uint8_t *m) { return std::string((const char *)m, 6); }
static bool on_air(const uint8_t *m) { for (auto &a : _air) if (a == mac_of(m)) return true; return false; }
static void add(const uint8_t *m) { if (on_air(m)) return; if (_air.size() >= ESP_NOW_MAX_TOTAL_PEER_NUM) { _over = true; return; } _air.push_back(mac_of(m)); }
static int  esp_now_del_peer(const uint8_t *m) { for (size_t i = 0; i < _air.size(); i++) if (_air[i] == mac_of(m)) { _air.erase(_air.begin() + i); return 0; } return 1; }
extern "C" { int peers() { return _over ? -1 : (int)_air.size(); } int peer(const uint8_t *m) { return on_air(m); } }
'''

HUB_SRC = STUBS + r'''
// The settings' store, which outlives the hub.  As Preferences: an entry longer than
// what it is read into is not read at all.
static std::map<std::string, std::string> _store;
struct Preferences {
    std::string ns;
    void   begin(const char *n, bool) { ns = std::string(n) + "/"; }
    void   end() {}
    size_t getBytes(const char *k, void *p, size_t n) {
        const std::string v = _store.count(ns + k) ? _store[ns + k] : "";
        if (v.empty() || v.size() > n) return 0;
        memcpy(p, v.data(), v.size());
        return v.size();
    }
    void   putBytes(const char *k, const void *p, size_t n) { _store[ns + k].assign((const char *)p, n); }
};
typedef void (*Told)(char who, int type, const uint8_t *p, int n);
static Told _told;
static void broadcast_to_all(const uint8_t *p, uint16_t n) { _told('c', 0, p, n); }
static struct { void binaryAll(const uint8_t *p, size_t n) { _told('w', 0, p, (int)n); } } _ws;
static int  Serial1;
static void disp_lock() {}
static void disp_unlock() {}
static void disp_uart_send(int &, uint8_t type, const uint8_t *p, uint8_t n) { _told('d', type, p, n); }
static void disp_set_disconnected(uint8_t cam) { _told('x', cam, &cam, 1); }
static void send_hub_event(uint8_t, uint8_t, int8_t, uint8_t, uint8_t) {}
static void send_pair_event(uint8_t, uint8_t, const uint8_t *) {}
static void disp_send_pair_conflict(uint8_t cam, const uint8_t *, const uint8_t *) { _told('?', cam, &cam, 1); }
static void bcast_mount_table();
static void refresh_espnow_peer(uint8_t idx);
static uint32_t _mount_last_seen[NUM_MOUNTS], _mount_heard_ms[NUM_MOUNTS], _espnow_fails[NUM_MOUNTS],
                _espnow_fail_run[NUM_MOUNTS], _tx_wedge_since_ms[NUM_MOUNTS];
static uint8_t  _mount_last_state[NUM_MOUNTS];
static int8_t   _mount_rssi[NUM_MOUNTS];
TABLE
PUSH
RULES
BCAST
static void refresh_espnow_peer(uint8_t idx) { if (mount_mac_valid(idx)) add(_mount_mac[idx]); }
extern "C" {
void told_to(Told t) { _told = t; }
void store(const char *key, const uint8_t *val, int n) { _store[key].assign((const char *)val, n); }
int  stored(const char *key, uint8_t *val) { const std::string v = _store[key]; memcpy(val, v.data(), v.size()); return (int)v.size(); }
void boot() { mount_table_load(); for (int i = 0; i < NUM_MOUNTS; i++) refresh_espnow_peer((uint8_t)i); disp_send_mount_table(); }
int  observe(const uint8_t *mac, int cam) { return mount_table_observe(mac, (uint8_t)cam, -50); }
void decide(int cam, int d, const uint8_t *mac) { pair_decide((uint8_t)cam, (uint8_t)d, mac); }
void forget(int cam) { pair_forget((uint8_t)cam); }
}
'''
HUB_SRC = (HUB_SRC
           .replace("\nTABLE\n", "\n" + cut(HUB, "static uint8_t     _mount_mac[NUM_MOUNTS][6]", '#include "../shared/hub_name.h"', False)
                    + cut(HUB, "// Slot index this MAC is bound to, or -1.", "// -----", False))
           .replace("\nPUSH\n", "\n" + cut(HUB, "static void disp_send_mount_table() {"))
           .replace("\nRULES\n", "\n" + cut(HUB, "static uint8_t  _conflict_mac[6] = {};", "// Rate-limit CMD_STATUS", False))
           .replace("\nBCAST\n", "\n" + cut(HUB, "static uint16_t _pair_seq = 0;", "\n}\n")))

SAT_SRC = STUBS + r'''
struct esp_now_peer_info_t { uint8_t peer_addr[6]; int channel, ifidx; bool encrypt; };
enum { WIFI_IF_AP };
static int  _ap_channel = 13;
static void esp_now_add_peer(const esp_now_peer_info_t *i) { add(i->peer_addr); }
static void espnow_peer_long_range(const uint8_t *) {}
PEERS
LEARN
extern "C" {
void heard(int cam, const uint8_t *mac, uint32_t now) { peer_learn((uint8_t)cam, mac, now); }
void later(uint32_t now) { peer_forget_stale(now); }
// Does a command for this camera reach this mount?
int  reaches(int cam, const uint8_t *mac) { const MountPeer &p = _peer[cam - 1]; return p.used && !memcmp(p.mac, mac, 6) && on_air(mac); }
}
'''
SAT_SRC = (SAT_SRC.replace("\nPEERS\n", "\n" + cut(SAT, "struct MountPeer {", "static void espnow_peer_long_range(", False))
           .replace("\nLEARN\n", "\n" + cut(SAT, "static void peer_learn(uint8_t mount_id")))

TMP = pathlib.Path(tempfile.mkdtemp(prefix="mounttable-"))
for name, src in (("hub", HUB_SRC), ("sat", SAT_SRC)):
    r = subprocess.run([cxx, "-std=gnu++17", "-O1", "-w", "-shared", "-fPIC", "-x", "c++", "-",
                        "-I", str(REPO), "-o", str(TMP / f"{name}.so")], input=src, capture_output=True, text=True)
    assert r.returncode == 0, f"{name}: {r.stderr[:3000]}"
TOLD = ctypes.CFUNCTYPE(None, ctypes.c_char, ctypes.c_int, ctypes.POINTER(ctypes.c_uint8), ctypes.c_int)
_count = 0


def load(name):
    """A board of its own: what it knows is static in its library."""
    global _count
    _count += 1
    path = TMP / f"{name}{_count}.so"
    shutil.copy(TMP / f"{name}.so", path)
    return ctypes.CDLL(str(path))


def mac(n):
    return bytes([0x24, 0x6F, 0x28, 0, 1, n])


NONE = bytes(6)


class Hub:
    """One, from power-on, with what its store had."""

    def __init__(self, store=()):
        self.c, self.log = load("hub"), []
        self.cb = TOLD(lambda who, t, p, n: self.log.append((who.decode(), t, bytes(p[:n]))))
        self.c.told_to(self.cb)
        for key, val in store:
            self.c.store(key.encode(), val, len(val))
        self.c.boot()

    def store(self):
        out = []
        for key in ("mounts/table", "mounts/table6"):
            val = ctypes.create_string_buffer(512)
            if (n := self.c.stored(key.encode(), val)) > 0:
                out.append((key, val.raw[:n]))
        return out

    def take(self):
        log, self.log[:] = list(self.log), []
        return log

    def table(self):
        """Its pairings, as it last told the clients: {camera: mount}."""
        rd = PacketReader()
        for who, _, p in self.log:
            if who == "c":
                rd.feed(p)
        p = [p for p in rd.packets() if p.cmd == Cmd.MOUNT_TABLE][-1]
        return {cam: m[-1] for cam, m in enumerate(decode_mount_table(bytes(p.payload)), 1) if m != NONE}

    def claims(self, n, cam):
        got = self.c.observe(mac(n), cam)
        return got + 1 if got != 0xFF else 0


FIVE = b"".join(mac(n) if n else NONE for n in (11, 12, 0, 14, 15))        # as every hub so far kept it

# ---------------------------------------------------------------------------
print("1. The update, and back:")
hub = Hub()
assert hub.table() == {}
hub = Hub([("mounts/table", FIVE)])
assert hub.table() == {1: 11, 2: 12, 4: 14, 5: 15}, f"after the update: {hub.table()}"
assert hub.claims(17, 7) == 7 and hub.claims(30, 20) == 20
kept = dict(hub.store())
assert kept["mounts/table"] == FIVE, \
    "the first five are no longer kept as the older firmware reads them: gone back, it has none of them"
assert Hub(kept.items()).table() == {1: 11, 2: 12, 4: 14, 5: 15, 7: 17, 20: 30}
print("   all there after it, after going back, and forward again    OK")
# Gone back, the older firmware numbers mount 17 as camera 3, and writes only its five.
old = FIVE[:12] + mac(17) + FIVE[18:]
hub = Hub([("mounts/table", old), ("mounts/table6", kept["mounts/table6"])])
assert hub.table() == {1: 11, 2: 12, 3: 17, 4: 14, 5: 15, 20: 30}, hub.table()
for damaged in (b"\1" * 29, b"\1" * 120):
    assert Hub([("mounts/table", damaged)]).table() == {}, f"{len(damaged)} bytes are taken for five pairings"
assert Hub([("mounts/table", FIVE), ("mounts/table6", b"\1" * 6)]).table() == {1: 11, 2: 12, 4: 14, 5: 15}
print("   a mount is one camera; half an entry is none               OK")

# ---------------------------------------------------------------------------
print("\n2. The rules, above five as below:")
hub = Hub()
assert hub.claims(1, 1) == 1 and hub.claims(2, 9) == 9 and hub.table() == {1: 1, 9: 2}
assert hub.claims(2, 16) == 16 and hub.table() == {1: 1, 16: 2}, f"numbered again: {hub.table()}"
assert ("x", 9, b"\x09") in hub.log, "its old number still looks connected"
assert dict(Hub(hub.store()).table()) == {1: 1, 16: 2}, "the new number is not kept"
assert hub.claims(1, 20) == 20 and hub.claims(1, 3) == 3 and hub.table() == {3: 1, 16: 2}
for no in (0, 21, 255):
    assert hub.claims(3, no) == 0, f"a mount that says it is camera {no} is taken in"
print("   the first contact, and a new number                        OK")
hub.take()
assert hub.claims(4, 16) == 0 and hub.log == [("?", 16, b"\x10")], f"a number that is taken: {hub.log}"
hub.c.decide(16, 1, mac(4))
assert hub.table() == {3: 1, 16: 4}
hub.c.forget(16)
assert hub.table() == {3: 1} and Hub(hub.store()).table() == {3: 1}
print("   one that is taken: asked, replaced, forgotten              OK")
hub = Hub()
for n in range(1, NUM_MOUNTS + 1):
    assert hub.claims(n, n) == n
assert hub.c.peers() == NUM_MOUNTS == 20, f"the radio has {hub.c.peers()} partners for {NUM_MOUNTS} mounts"
print("   twenty of them, as many as the radio can have              OK")

# ---------------------------------------------------------------------------
print("\n3. Who is told:")
log = Hub(hub.store()).take()
disp = [(t, p) for who, t, p in log if who == "d"]
assert disp[0] == (0x0E, b"".join(mac(n) for n in range(1, 6))), disp[0]
more = disp[1:]
assert [t for t, _ in more] == [0x19] * len(more) and all(len(p) <= 80 for _, p in more), \
    f"to the display: {[(hex(t), len(p)) for t, p in more]}"
got = {p[0] + i: p[1 + 6 * i:7 + 6 * i] for _, p in more for i in range(len(p[1:]) // 6)}
assert got == {n: mac(n) for n in range(6, 21)}, got
print("   the display: 1 to 5 as ever, and 6 to 20 behind them       OK")
web = [p for who, _, p in log if who == "w"]
assert web == [p for who, _, p in log if who == "c"] and len(web) == 1
print("   PC app and web pages: all of them in one                   OK")
assert decode_mount_table(FIVE) == [mac(11), mac(12), NONE, mac(14), mac(15)] + [NONE] * 15
print("   from an older hub, five: the PC app reads those            OK")

# ---------------------------------------------------------------------------
print("\n4. Through a satellite:")
sat, A, B = load("sat"), mac(1), mac(2)
t = 1000
sat.heard(2, A, t); sat.heard(3, B, t)
assert sat.reaches(2, A) and sat.reaches(3, B)
sat.heard(8, A, t + 5000)                         # given another number on its own screen
assert sat.reaches(8, A)
for ms in range(10_000, 200_000, 5_000):
    sat.heard(8, A, t + ms); sat.heard(3, B, t + ms); sat.later(t + ms)
    assert sat.reaches(8, A), f"{ms // 1000} s after a mount got a new number, its commands no longer reach it"
assert not sat.reaches(2, A) and sat.reaches(3, B)
print("   a new number: its commands still reach it, minutes later   OK")
sat.heard(3, A, t + 200_000)                      # and a number that was another one's
assert sat.reaches(3, A) and not sat.peer(B) and sat.peers() == 1, sat.peers()
sat.later(t + 270_000)
assert sat.peers() == 0 and not sat.reaches(3, A), "a mount that has gone is still the radio's partner"
for n in range(1, NUM_MOUNTS + 1):
    sat.heard(n, mac(n), t + 300_000)
assert all(sat.reaches(n, mac(n)) for n in range(1, NUM_MOUNTS + 1)) and sat.peers() == NUM_MOUNTS
for no in (0, 21, 255):
    sat.heard(no, mac(40), t + 300_000)
assert not sat.peer(mac(40))
print("   another one's number; one gone; all twenty through one     OK")

shutil.rmtree(TMP, ignore_errors=True)
print("\nALL CHECKS PASSED")
