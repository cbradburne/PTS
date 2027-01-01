"""
A board that takes wireless updates, on this computer, and a link to it that loses
things: firmware/shared/fw_update.h compiled here, with what a board does for it in
memory.  And a round screen that passes them on to a Teensy (fw_relay.h).  For
tools/test_fw_update.py, tools/test_fw_relay.py and tools/test_updater.py.
"""
import ctypes
import hashlib
import random
import struct
import subprocess
import tempfile
from collections import deque
from pathlib import Path

from comms.fw_versions import KINDS
from comms.protocol import Cmd

REPO = Path(__file__).resolve().parent.parent
MARK = {target: mark for target, _, _, mark in KINDS.values()}     # the name inside each

SRC = r"""
#include "firmware/shared/fw_update.h"
#include "firmware/shared/fw_relay.h"
#include <vector>
typedef void (*Say)(const uint8_t *, uint8_t);
struct Sim : FwBoard {
    std::vector<uint8_t> flash; uint8_t buf[FW_BLOCK];
    Say sayer; uint32_t space = 0x330000, numbers = 0;
    uint8_t not_begin = 0, not_go = 0, bad_arm = 0;
    int writes = 0, bad_write = -1, armed = 0, restarts = 0, kept = 0, back = 0, drops = 0;
    bool open = false, refuse_begin = false, bad_image = false;
    uint8_t  why_not_begin() override { return not_begin; }
    uint8_t  why_not_go() override { return not_go; }
    uint32_t room() override { return space; }
    uint8_t *begin(uint32_t size) override {
        if (refuse_begin) return nullptr;
        flash.assign(size, 0xFF); open = true; return buf; }
    bool write(uint32_t at, const uint8_t *p, uint32_t n) override {
        if (!open || at + n > flash.size()) return false;
        if (writes++ == bad_write) return false;
        memcpy(flash.data() + at, p, n); return true; }
    uint8_t finish() override { return bad_image ? FW_WHY_DAMAGED : FW_WHY_OK; }
    uint8_t arm() override { armed++; return bad_arm; }
    void drop() override { open = false; drops++; }
    void restart() override { restarts++; }
    void keep() override { kept++; }
    void go_back() override { back++; }
    void number(uint8_t out[FW_NUMBER_LEN]) override {
        numbers++; for (int i = 0; i < FW_NUMBER_LEN; i++) out[i] = (uint8_t)(numbers * 37 + i * 11); }
    void say(const uint8_t *s, uint8_t n) override { sayer(s, n); }
};
struct Both { Sim b; FwUpdate u; char pw[64]; char mark[32];
    Both(uint8_t kind, const char *p, const char *m) : u(b, kind, p ? pw : nullptr, mark) {
        strcpy(pw, p ? p : ""); strcpy(mark, m); } };
typedef void (*Down)(uint8_t, const uint8_t *, uint8_t);
struct Passer : FwRelayBoard {
    Down down; Say sayer; uint8_t not_go = 0; uint32_t numbers = 100;
    void to_teensy(uint8_t cmd, const uint8_t *p, uint8_t n) override { down(cmd, p, n); }
    void say(const uint8_t *s, uint8_t n) override { sayer(s, n); }
    uint8_t why_not_go() override { return not_go; }
    void number(uint8_t out[FW_NUMBER_LEN]) override {
        numbers++; for (int i = 0; i < FW_NUMBER_LEN; i++) out[i] = (uint8_t)(numbers * 41 + i * 13); }
};
struct Relay { Passer b; FwRelay r; char pw[64];
    explicit Relay(const char *p) : r(b, pw) { strcpy(pw, p); r.start(); } };
extern "C" {
Relay *r_make(const char *pw, Down d, Say s) { Relay *x = new Relay(pw); x->b.down = d; x->b.sayer = s; return x; }
void r_ctrl(Relay *x, const uint8_t *p, uint8_t n, uint32_t now) { x->r.on_ctrl(p, n, now); }
void r_data(Relay *x, const uint8_t *p, uint8_t n, uint32_t) { x->r.on_data(p, n); }
void r_state(Relay *x, const uint8_t *p, uint8_t n, uint32_t now) { x->r.on_state(p, n, now); }
void r_poll(Relay *x, uint32_t now) { x->r.poll(now); }
void r_not_go(Relay *x, uint8_t why) { x->b.not_go = why; }
int  r_get(Relay *x, int what) { return what == 0 ? x->r.state() : what == 1 ? x->r.percent() : x->r.busy(); }
Both *make(uint8_t kind, const char *pw, const char *mark, Say s) {
    Both *x = new Both(kind, pw, mark); x->b.sayer = s; return x; }
void start(Both *x, int trial, uint32_t now) { x->u.start(trial, now); }
void ctrl(Both *x, const uint8_t *p, uint8_t n, uint32_t now) { x->u.on_ctrl(p, n, now); }
void data(Both *x, const uint8_t *p, uint8_t n, uint32_t now) { x->u.on_data(p, n, now); }
void poll(Both *x, uint32_t now, int touch) { x->u.poll(now, touch); }
int  get(Both *x, int what) { switch (what) {
    case 0: return x->u.state(); case 1: return x->b.writes; case 2: return x->b.armed;
    case 3: return x->b.restarts; case 4: return x->b.kept; case 5: return x->b.back;
    case 6: return x->u.percent(); case 7: return x->b.drops; default: return (int)x->b.flash.size(); } }
void set(Both *x, int what, int v) { switch (what) {
    case 0: x->b.not_begin = (uint8_t)v; break; case 1: x->b.not_go = (uint8_t)v; break;
    case 2: x->b.space = (uint32_t)v; break;    case 3: x->b.bad_write = v; break;
    case 4: x->b.refuse_begin = v; break;       case 5: x->b.bad_image = v; break;
    case 6: x->b.bad_arm = (uint8_t)v; break; } }
const uint8_t *flash(Both *x) { return x->b.flash.data(); }
void sha(const uint8_t *p, uint32_t n, uint32_t step, uint8_t *out) {
    Sha256 s; for (uint32_t i = 0; i < n; i += step) s.add(p + i, n - i < step ? n - i : step); s.done(out); }
void mac(const uint8_t *k, uint32_t kn, const uint8_t *p, uint32_t n, uint8_t *out) {
    HmacSha256 m(k, kn); m.add(p, n); m.done(out); }
void key(const char *pw, const char *salt, uint32_t rounds, uint8_t *out) { pbkdf2_sha256(pw, salt, rounds, out); }
}
"""
TMP = tempfile.mkdtemp()
r = subprocess.run(["c++", "-std=gnu++17", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
                    "-x", "c++", "-", "-I", str(REPO), "-o", f"{TMP}/fw.so"],
                   input=SRC, capture_output=True, text=True)
assert r.returncode == 0, r.stderr[:3000]
C = ctypes.CDLL(f"{TMP}/fw.so")
SAY = ctypes.CFUNCTYPE(None, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint8)
DOWN = ctypes.CFUNCTYPE(None, ctypes.c_uint8, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint8)
C.make.restype = C.r_make.restype = ctypes.c_void_p
C.flash.restype = ctypes.POINTER(ctypes.c_uint8)
for name in ("start", "ctrl", "data", "poll", "get", "set", "flash"):
    getattr(C, name).argtypes = None

STATE, WRITES, ARMED, RESTARTS, KEPT, BACK, PERCENT, DROPS, SIZE = range(9)
NOT_BEGIN, NOT_GO, SPACE, BAD_WRITE, REFUSE_BEGIN, BAD_IMAGE, BAD_ARM = range(7)

PASSWORD = "changeme123"
AMOLED = 4


def as_hex(data, at):
    """An Intel .hex of it, as objcopy writes one."""
    def line(kind, addr, d):
        raw = bytes([len(d)]) + struct.pack(">HB", addr, kind) + d
        return b":" + (raw + bytes([-sum(raw) & 0xFF])).hex().upper().encode() + b"\r\n"
    out = []
    for i in range(0, len(data), 16):
        if i == 0 or (at + i) & 0xFFFF == 0: out.append(line(4, 0, struct.pack(">H", (at + i) >> 16)))
        out.append(line(0, (at + i) & 0xFFFF, bytes(data[i:i + 16])))
    return b"".join(out) + line(5, 0, struct.pack(">I", at + 0x1000)) + line(1, 0, b"")


def made(size, target="amoled", version=2, seed=1, mark=True):
    """A file as arduino-cli leaves it, as far as anybody here looks at it.  For a Teensy
    ("teensy-1") that is a .hex."""
    d = bytearray(random.Random(seed).randbytes(size))
    if "-" in target:
        target, place = target.split("-")
        at = 0x60000000 + int(place) * 0x100000
        d[:4] = b"FCFB"
        d[0x1000:0x1018] = struct.pack("<6I", 0x432000D1, at + 0x1401, 0, 0, 0, at + 0x1000)
        m = f"PTSFW1|{MARK[target]}|{version}|Dec 25 2026|01:02:03|".encode()
        d[0x1500:0x1500 + len(m)] = m
        return as_hex(d, at)
    d[0] = 0xE9
    d[0x20:0x24] = b"\x32\x54\xcd\xab"
    m = f"PTSFW1|{MARK[target]}|{version}|Dec 25 2026|01:02:03|".encode()
    if mark:
        at = min(size - 100, 3 * 4096 - 7)              # across the edge of two blocks
        d[at:at + len(m)] = m
    return sealed(d)


def sealed(d):
    """With the fingerprint of all the rest at its end, as esptool leaves it."""
    return bytes(d[:-32]) + hashlib.sha256(bytes(d[:-32])).digest()


class Board:
    """The receiver, on a board that takes its time."""
    WRITE_MS = 50               # a block into flash: it hears nothing meanwhile
    ARM_MS   = 0                # and to get ready for the restart
    QUEUE    = 16               # frames its radio keeps for it (ESPNOW_RX_DEPTH)

    def __init__(self, t0=0, password=PASSWORD, kind=AMOLED, mark="PTSFW1|amoled|", trial=False):
        self.said = []
        self._cb  = SAY(lambda p, n: self.said.append(bytes(p[:n])))
        self.x    = ctypes.c_void_p(C.make(kind, password and password.encode(), mark.encode(), self._cb))
        self.q, self.busy_until, self.missed = deque(), 0, 0
        self.touch = True
        self.t0 = t0
        C.start(self.x, int(trial), ctypes.c_uint32(t0))

    def now(self, ms):
        return ctypes.c_uint32((self.t0 + ms) & 0xFFFFFFFF)

    def get(self, what):    return C.get(self.x, what)
    def set(self, what, v): C.set(self.x, what, v)

    def arrive(self, cmd, payload):
        if len(self.q) >= self.QUEUE: self.missed += 1
        else:                         self.q.append((cmd, payload))

    def take(self, cmd, payload, ms):
        b = (ctypes.c_uint8 * len(payload)).from_buffer_copy(payload)
        (C.ctrl if cmd == Cmd.FW_CTRL else C.data)(self.x, b, len(payload), self.now(ms))

    def step(self, ms):
        if ms < self.busy_until:
            return
        while self.q and ms >= self.busy_until:
            wrote, armed = self.get(WRITES), self.get(ARMED)
            self.take(*self.q.popleft(), ms)
            if self.get(WRITES) != wrote:
                self.busy_until = ms + self.WRITE_MS
            if self.get(ARMED) != armed:
                self.busy_until = ms + self.ARM_MS
        if ms >= self.busy_until:
            C.poll(self.x, self.now(ms), int(self.touch))

    def flash(self):
        return bytes(C.flash(self.x)[:self.get(SIZE)])


class RoundScreen:
    """Passes firmware on to the Teensy behind it, over a wire of 115200 baud that loses
    things.  To a Link it is a board like any other.  Its own updates go to `own`."""
    BYTE_MS = 10 / 115.2
    QUEUE   = Board.QUEUE

    def __init__(self, teensy, t0=0, password=PASSWORD, loss=0.0, seed=1, own=None):
        self.teensy, self.own, self.t0 = teensy, own, t0
        self.said, self.wire, self.rng, self.loss = [], [], random.Random(seed), loss
        self._cb  = SAY(lambda p, n: self.said.append(bytes(p[:n])))
        self._cb2 = DOWN(lambda c, p, n: self._down.append((c, bytes(p[:n]))))
        self.x = ctypes.c_void_p(C.r_make(password.encode(), self._cb2, self._cb))
        self._down, self._up, self.q = [], deque(), deque()
        self._free = self._up_free = 0.0
        self.missed = self.deaf = 0
        self.turn, self.busy_until = 1, 0     # a turn of its loop(), in ms

    def get(self, what):   return C.r_get(self.x, what)          # 0 state, 1 percent, 2 busy
    def not_go(self, why): C.r_not_go(self.x, why)

    def arrive(self, cmd, payload):
        if len(self.q) >= self.QUEUE: self.missed += 1
        else:                         self.q.append((cmd, payload))

    def _call(self, fn, payload, ms):
        fn(self.x, (ctypes.c_uint8 * len(payload)).from_buffer_copy(payload), len(payload),
           ctypes.c_uint32((self.t0 + ms) & 0xFFFFFFFF))

    def step(self, ms):
        if ms % self.turn == 0:
            while self.q:
                cmd, payload = self.q.popleft()
                if payload[1 if cmd == Cmd.FW_CTRL else 0] == 1:
                    self._call(C.r_ctrl if cmd == Cmd.FW_CTRL else C.r_data, payload, ms)
                elif self.own:
                    self.own.arrive(cmd, payload)
            while self._up and self._up[0][0] <= ms:
                self._call(C.r_state, self._up.popleft()[1], ms)
            C.r_poll(self.x, ctypes.c_uint32((self.t0 + ms) & 0xFFFFFFFF))
        for cmd, payload in self._down:                          # onto the wire
            self._free = max(self._free, ms) + (len(payload) + 9) * self.BYTE_MS
            self.wire.append((ms, self._free, cmd, payload))
        self._down.clear()
        while self.wire and self.wire[0][1] <= ms:
            _, _, cmd, payload = self.wire.pop(0)
            if self.rng.random() < self.loss: continue
            # While it writes its flash its interrupts are off, and it hears nothing.
            if ms < self.teensy.busy_until: self.deaf += 1
            else:                           self.teensy.arrive(cmd, payload)
        self.teensy.step(ms)
        if ms >= self.teensy.busy_until:
            for s in self.teensy.said:
                self._up_free = max(self._up_free, ms) + (len(s) + 9) * self.BYTE_MS
                if self.rng.random() >= self.loss: self._up.append((self._up_free, s))
            self.teensy.said.clear()
        if self.own:
            self.own.step(ms)
            self.said += self.own.said
            self.own.said.clear()


class Link:
    """The hub and the air between the app and a board: one frame at a time, each
    a while, some lost."""
    def __init__(self, board, loss=0.0, frame_ms=3, delay_ms=4, seed=1, spoil=None):
        self.b, self.loss, self.frame, self.delay = board, loss, frame_ms, delay_ms
        self.rng, self.spoil = random.Random(seed), spoil
        self.down, self.up = deque(), deque()        # (when it arrives, what)
        self.free = 0
        self.sent, self.lost, self.cut = [], 0, False

    def send(self, cmd, payload, ms):
        assert len(payload) + 9 <= 250, "a frame longer than ESP-NOW takes"
        self.sent.append((cmd, payload))
        self.free = max(self.free, ms) + self.frame
        if self.cut or self.rng.random() < self.loss:
            self.lost += 1
            return
        if self.spoil:
            payload = self.spoil(cmd, payload)
        self.down.append((self.free + self.delay, cmd, payload))

    def step(self, ms, to_app):
        while self.down and self.down[0][0] <= ms:
            _, cmd, payload = self.down.popleft()
            self.b.arrive(cmd, payload)
        self.b.step(ms)
        if ms >= self.b.busy_until:              # it writes first, and answers then
            for s in self.b.said:
                if not self.cut and self.rng.random() >= self.loss:
                    self.up.append((ms + self.delay, s))
            self.b.said.clear()
        while self.up and self.up[0][0] <= ms:
            to_app(self.up.popleft()[1])
