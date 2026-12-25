#!/usr/bin/env python3
"""
The firmwares a Teensy holds: whenever the power goes, the next start is on a whole one.

firmware/shared/fw_places.h, compiled here, on a stand-in for the flash chip that keeps
the real one's rules: writing only takes ones away, erasing gives them back a sector at a
time, and what the power cut in the middle of holds anything at all.  Nothing lies
between "the cable's firmware works" and "a mount that has to be fetched down" but this
file, and what it does in place 0 can only be mended with a cable.

  1. the checksum, against zlib's
  2. a cable flash: it runs itself, whatever lies further up from before
  3. the first wireless one, the next ones by turns, each on trial once and then kept
  4. one that does not prove itself: the old one again, and it says so
  5. the power cut at every single step of the first update, of the ones after it, and of
     the one for which a full list is begun again: always a whole, proven firmware, and
     the update can be done again
  6. the same while a firmware is being kept
  7. a firmware in the flash that went bad: the one before it, or the cable's
  8. never a write to the cable's firmware but the one word, nor to the running one
  9. a flash that does not take it: nothing changes
 10. nothing that is not a firmware for that place is ever started

Run directly, or via tools/run_tests.sh with the rest.
"""
import ctypes
import random
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

SRC = r"""
#include <stdint.h>
#include <string.h>
#include <stdlib.h>
#include <vector>
// The flash: the first 128 KB of each place, and the list's sector.
static const uint32_t SPAN = 0x20000, LIST = 3 * SPAN, ALL = LIST + 4096;
static uint8_t mem[ALL];
static const char *wrong = nullptr;             // a rule of the chip that was broken
static uint32_t slot(uint32_t at) {
    const uint32_t place = (at - 0x60000000u) >> 20, in = at & 0xFFFFF;
    if (at < 0x60000000u || place > 3 || in >= (place == 3 ? 4096u : SPAN)) {
        wrong = "an address outside the places and the list"; return 0; }
    return place * SPAN + in;
}
static uint32_t flash_word(uint32_t at) { uint32_t w; memcpy(&w, mem + slot(at), 4); return w; }
#define FW_FLASH_WORD(at) flash_word((uint32_t)(at))
#include "firmware/shared/fw_places.h"

struct Cut {};
static uint32_t seed = 1;
static uint32_t rnd() { seed = seed * 1664525u + 1013904223u; return seed >> 8; }

struct Nor : FwFlash {
    int step = 0, cut = -1, mode = 0, deaf = -1;   // deaf: this step does nothing
    uint32_t claim_at = 0, running = 0;
    void need(bool ok, const char *what) { if (!ok && !wrong) wrong = what; }
    void may(uint32_t at, uint32_t n) {
        const uint32_t place = (at - 0x60000000u) >> 20;
        need(place != 0 || (at == claim_at && n == 4), "a write to the cable's firmware");
        need(place == 0 || place != running, "a write to the firmware that is running");
    }
    void erase(uint32_t at, uint32_t n) {
        need(at % n == 0, "erasing across a sector's edge");
        may(at, n);
        const int now = step++;
        if (now == deaf) return;
        const uint32_t i = slot(at), end = (at >> 20 & 3) == 3 ? 4096 : (at & 0xFFFFF) + n > SPAN ? SPAN - (at & 0xFFFFF) : n;
        if (now != cut) { memset(mem + i, 0xFF, end); return; }
        // The chip first writes everything to 0 and then erases: a cut leaves either half
        // done, or bits that have made up their minds one way or the other.
        const uint32_t upto = rnd() % (end + 1);
        for (uint32_t k = 0; k < end; k++) switch (mode % 5) {
            case 0: if (k < upto) mem[i + k] = 0; break;                    // still at the zeros
            case 1: if (k >= upto) mem[i + k] = 0; break;                   // from the other end
            case 2: mem[i + k] = (uint8_t)rnd(); break;
            case 3: mem[i + k] = (uint8_t)(mem[i + k] | rnd()); break;
            case 4: if (rnd() % 64) mem[i + k] = 0xFF; break;               // all but done
        }
        throw Cut();
    }
    void erase_64k(uint32_t at) override { erase(at, 0x10000); }
    void erase_4k(uint32_t at) override { erase(at, 0x1000); }
    void program(uint32_t at, const void *p, uint32_t n) override {
        need(n && n <= FW_WRITE && (at & 0xFF) + n <= 256, "a write across a page's edge");
        may(at, n);
        const int now = step++;
        if (now == deaf) return;
        const uint8_t *b = (const uint8_t *)p;
        uint8_t *m = mem + slot(at);
        const uint32_t upto = rnd() % (n + 1);
        for (uint32_t k = 0; k < n; k++) {
            need((m[k] & b[k]) == b[k] || (deaf >= 0 && now > deaf),      // it was not erased
                 "a write that would have to turn a 0 into a 1");
            uint8_t left = 0;                                               // bits not yet taken
            if (now == cut) switch (mode % 4) {
                case 0: left = k < upto ? 0 : 0xFF; break;
                case 1: left = (uint8_t)rnd(); break;
                case 2: left = rnd() % 32 ? 0 : (uint8_t)(1u << rnd() % 8); break;   // all but a few
                case 3: left = rnd() % 32 ? 0xFF : (uint8_t)~(1u << rnd() % 8); break;
            }
            m[k] = (uint8_t)(m[k] & (b[k] | left));
        }
        if (now == cut) throw Cut();
    }
    bool claimed() override { return flash_word(claim_at) == FW_CLAIM; }
    void claim() override { const uint32_t w = FW_CLAIM; program(claim_at, &w, 4); }
};
static Nor nor;
static FwPlaces *now = nullptr;
static const uint32_t CLAIM_AT = 0x60000000u + 0x1800;

extern "C" {
uint8_t *memory() { return mem; }
uint32_t memory_size() { return ALL; }
uint32_t slot_of(uint32_t at) { return slot(at); }
const char *broken() { const char *w = wrong; wrong = nullptr; return w; }
void rolls(uint32_t s) { seed = s; }
uint32_t crc(const uint8_t *p, uint32_t n) {
    uint32_t c = FW_BLANK;
    for (uint32_t i = 0; i < n; i += 4) { uint32_t w; memcpy(&w, p + i, 4); c = fw_crc_word(c, w); }
    return ~c; }
// Place 0's first instructions: where it goes on, or 0 for itself.
uint32_t boot(uint32_t token) { return fw_start_at(flash_word(CLAIM_AT), token); }
// A firmware that runs from this place.
void run(uint32_t place) {
    delete now; nor = Nor(); nor.claim_at = CLAIM_AT; nor.running = place;
    now = new FwPlaces(nor, place); now->look(); }
void trouble(int cut, int mode, int deaf) { nor.step = 0; nor.cut = cut; nor.mode = mode; nor.deaf = deaf; }
int steps() { return nor.step; }
void write_there(uint32_t at) { const uint32_t w = 0; nor.program(at, &w, 4); }
// The token; 0 if the flash did not take it, 1 if the power went.
uint32_t put(const uint8_t *p, uint32_t n, uint32_t name) {
    std::vector<uint8_t> ram((n + FW_WRITE - 1) / FW_WRITE * FW_WRITE, 0xFF);
    memcpy(ram.data(), p, n);
    try { return now->put(ram.data(), n, name); } catch (Cut &) { return 1; } }
int keep() { try { return now->keep(); } catch (Cut &) { return 2; } }
uint32_t get(int what) { switch (what) {
    case 0: return now->next(); case 1: return now->on_trial(); case 2: return now->went_back();
    default: return now->name(); } }
}
"""
TMP = tempfile.mkdtemp()
r = subprocess.run(["c++", "-std=gnu++17", "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
                    "-x", "c++", "-", "-I", str(REPO), "-o", f"{TMP}/places.so"],
                   input=SRC, capture_output=True, text=True)
assert r.returncode == 0, r.stderr[:3000]
C = ctypes.CDLL(f"{TMP}/places.so")
C.memory.restype = ctypes.POINTER(ctypes.c_uint8)
C.broken.restype = ctypes.c_char_p
for f in ("memory_size", "slot_of", "crc", "boot", "put", "get"):
    getattr(C, f).restype = ctypes.c_uint32
SIZE = C.memory_size()
MEM = ctypes.addressof(C.memory().contents)
CLAIM = 0x1800                          # where the cable's firmware keeps its word
NEXT, TRIAL, WENT_BACK, NAME = range(4)


def image(place, size=9 * 1024, seed=0, version=1):
    """A firmware for that place, as far as anybody here looks at it."""
    at = 0x60000000 + place * 0x100000
    d = bytearray(random.Random(f"{place} {seed} {version}").randbytes(size))
    d[0:4] = b"FCFB"
    struct.pack_into("<8I", d, 0x1000, 0x432000D1, at + 0x15F1, 0, 0, at + 0x1020, at + 0x1000, 0, 0)
    d[CLAIM:CLAIM + 4] = b"\xFF" * 4
    return bytes(d)


class Teensy:
    """One board, and every firmware that anybody ever finished putting on it."""

    def __init__(self, cable=None):
        ctypes.memset(MEM, 0xFF, SIZE)
        self.whole, self.kept, self.names = {}, set(), 0
        self.cable(cable or image(0))

    def cable(self, img, wipes=False):
        """A flash with the cable.  The loader may clear the rest of the chip, or not."""
        ctypes.memset(MEM, 0xFF, SIZE if wipes else 0x20000)
        ctypes.memmove(MEM, img, len(img))
        self.place0 = img
        self.start()

    def start(self, token=0):
        """What the chip does at power-up: returns the place that runs.  It has to be a
        whole firmware that somebody finished putting there."""
        to = C.boot(token)
        self.place = 0 if to == 0 else (to >> 20) & 0xF
        if to:
            assert self.place in (1, 2) and to == 0x600015F1 + self.place * 0x100000, hex(to)
            img = self.whole.get(self.place)
            assert img and self.flash(self.place, len(img)) == img, \
                f"it started place {self.place}, which does not hold a whole firmware"
        C.run(self.place)
        self.fine()
        return self.place

    def flash(self, place, n):
        return ctypes.string_at(MEM + C.slot_of(0x60000000 + place * 0x100000), n)

    def fine(self):
        w = C.broken()
        assert w is None, w.decode()
        have = bytearray(self.flash(0, len(self.place0)))
        have[CLAIM:CLAIM + 4] = b"\xFF" * 4
        assert bytes(have) == self.place0, "the cable's firmware is no longer what it was"

    def get(self, what):
        return C.get(what)

    def put(self, img=None, cut=-1, mode=0, deaf=-1, size=9 * 1024):
        """One update.  Returns the token, 0 if the flash did not take it, 1 for a cut."""
        self.names += 1
        place = self.get(NEXT)
        img = img or image(place, size, seed=self.names)
        self.whole.pop(place, None)
        self.whole[place] = img                 # if it starts at all it has to be this
        C.trouble(cut, mode, deaf)
        token = C.put(img, len(img), self.names)
        self.fine()
        return token

    def keep(self, cut=-1, mode=0):
        C.trouble(cut, mode, -1)
        k = C.keep()
        self.fine()
        return k

    def update(self, **kw):
        """All of one that works: put, started, kept."""
        place = self.get(NEXT)
        token = self.put(**kw)
        assert token & 0xFFFFF000 == 0x5054A000, hex(token)
        assert self.start(token) == place, "the new firmware did not get its start"
        assert self.get(TRIAL) and not self.get(WENT_BACK)
        assert self.keep() == 1 and not self.get(TRIAL)
        return place

    def save(self):
        return ctypes.string_at(MEM, SIZE), dict(self.whole), self.place, self.names

    def load(self, s):
        ctypes.memmove(MEM, s[0], SIZE)
        self.whole, self.place, self.names = dict(s[1]), s[2], s[3]
        C.run(self.place)


print("1. the checksum:")
rng = random.Random(3)
for n in (4, 8, 1024, 9 * 1024, 70 * 1024):
    d = rng.randbytes(n)
    assert C.crc(d, n) == zlib.crc32(d), n
print("  the same as zlib's  ok")

print("2. a cable flash:")
t = Teensy()
assert t.place == 0 and t.get(NEXT) == 1 and not t.get(TRIAL) and not t.get(WENT_BACK) and t.get(NAME) == 0
for wipes in (True, False):
    t = Teensy()
    t.update(); t.update()
    assert t.start() == 2
    t.cable(image(0, version=2), wipes)
    assert t.start() == 0, "an old wireless firmware ran instead of the one from the cable"
    assert t.start(0x5054A002) == 0
    assert t.get(NEXT) == 1 and t.get(NAME) == 0 and not t.get(WENT_BACK) and not t.get(TRIAL)
    assert t.update() == 1 and t.start() == 1, "after a cable flash the next wireless one did not go on"
print("  it runs itself, whether or not the loader cleared what was further up  ok")

print("3. one wireless firmware after the other:")
t = Teensy()
order = [t.update() for _ in range(6)]
assert order == [1, 2, 1, 2, 1, 2], order
assert t.start() == 2 and t.get(NAME) == t.names
for _ in range(400):                            # three times round a list of 127
    t.update()
    was = t.place
    assert t.start() == was and t.get(NAME) == t.names, "a power cut later another firmware ran"
print("  by turns, 406 of them, and the list begun again when it is full  ok")

print("4. one that does not prove itself:")
for first in (True, False):
    t = Teensy()
    if not first:
        t.update()
    old, name = t.place, t.get(NAME)
    for again in range(3):
        token = t.put()
        assert t.start(token) != old and t.get(TRIAL) and not t.get(WENT_BACK)
        assert t.start() == old and t.get(WENT_BACK) and t.get(NAME) == name and not t.get(TRIAL), \
            "it did not go back to the one before"
        assert t.start() == old                 # and stays there
    new = t.get(NEXT)
    assert t.update() == new and not t.get(WENT_BACK) and t.start() == new
print("  the old one again at the next start, however often; a good one after that stays  ok")

print("5. the power cut at every step:")


def every_cut(what, t, size=9 * 1024, modes=12):
    """The next update of t, cut at each of its steps, in every way a cut can look."""
    before = t.save()
    old = t.place
    fall = 0
    assert t.put(size=size) > 1
    steps = C.steps()
    for cut in range(steps):
        for mode in range(modes):
            t.load(before)
            C.rolls(cut * 100 + mode)
            assert t.put(size=size, cut=cut, mode=mode) == 1, "it was not cut"
            new = t.whole.pop(t.get(NEXT) if old != 0 else 1)
            got = t.start()                     # start() looks that it is a whole one
            assert got in (0, old), f"cut at step {cut}: it started place {got}, not the old firmware"
            fall += got != old
            # ...and from there the same update again, to the end.
            if mode % 4 == 0:
                place = t.update(size=size)
                assert t.start() == place, "after a cut the next update did not hold"
    print(f"  {what}: {steps} steps, {steps * modes} cuts  ok" +
          (f" ({fall} of them back on the cable's)" if fall else ""))
    return fall


t = Teensy()
assert every_cut("the first one ever", t) == 0
t = Teensy(); t.update()
assert every_cut("the second", t) == 0
t = Teensy(); t.update(); t.update()
assert every_cut("over an older one", t) == 0
t = Teensy(); t.update(); t.put(); t.start()
assert t.get(WENT_BACK)
assert every_cut("after one that did not work out", t) == 0
t = Teensy(); t.update(size=70 * 1024)
assert every_cut("a big one, two blocks of 64 KB", t, size=70 * 1024, modes=2) == 0
t = Teensy()
t.put(); t.start()
assert t.place == 0 and t.get(WENT_BACK)
assert every_cut("place 0 again, its list in use", t) == 0
# A list that is full: the one moment at which a cut may cost the running firmware, never
# the mount.
t = Teensy()
for _ in range(127):
    t.update()
assert every_cut("a full list begun again", t) > 0
t = Teensy()
for _ in range(126):
    t.update()
t.put(); assert t.start() == 2 and t.get(WENT_BACK)
assert every_cut("...whose last one did not work out", t) > 0

print("6. the power cut while one is kept:")
seen = set()
for older in (0, 1, 2):
    t = Teensy()
    for _ in range(older):
        t.update()
    old = t.place
    token = t.put()
    new = t.start(token)
    before = t.save()
    for mode in range(64):
        t.load(before)
        C.rolls(mode)
        assert t.keep(cut=0, mode=mode) == 2
        got = t.start()
        assert got in (old, new)
        seen.add(got == new)
        t.update()
        t.start()
assert False in seen, "no cut left the word half written: this tried nothing"
print("  the old one or the new one, both whole, and the next update goes on  ok")

print("7. a firmware that went bad in the flash:")


def flip(place, bit):
    b = ctypes.c_uint8.from_address(MEM + C.slot_of(0x60000000 + place * 0x100000) + bit // 8)
    b.value ^= 1 << bit % 8


for bit in range(0, 9 * 1024 * 8, 1009):
    t = Teensy(); t.update(); t.update()
    flip(2, bit)
    assert t.start() == 1, f"bit {bit} of the running firmware changed and it was started all the same"
    flip(1, bit)
    assert t.start() == 0
    assert t.update() == 1 and t.start() == 1
print("  the one before it; then the cable's; and the next update puts it right  ok")

print("8. where it writes:")
for place, at in ((0, 0x60000000), (0, 0x60000000 + CLAIM + 4), (1, 0x60100000), (2, 0x60200000)):
    t = Teensy()
    for _ in range(place):
        t.update()
    C.write_there(at)
    assert C.broken(), "the stand-in lets a firmware write over what it must not"
print("  the stand-in would have said so on every write of everything above  ok")

print("9. a flash that does not take it:")
for older in (0, 1, 2, 127):
    t = Teensy()
    for _ in range(older):
        t.update()
    old, before = t.place, t.save()
    assert t.put() > 1
    for deaf in range(C.steps()):
        t.load(before)
        token = t.put(deaf=deaf)
        trial = t.get(TRIAL)
        if token == 0:
            assert not trial, "it takes itself for one on trial"
            assert t.start() in (0, old), "it was refused, and started all the same"
            assert t.update() and t.start()
        else:                                   # an erase that was not needed
            assert t.start(token) != old
print("  refused, and nothing has changed  ok")

print("10. the list, as every firmware from now on has to find it:")


def in_list(row, word, value=None):
    at = MEM + C.slot_of(0x60300000 + row * 32) + word * 4
    if value is not None: ctypes.memmove(at, struct.pack("<I", value), 4)
    return struct.unpack("<I", ctypes.string_at(at, 4))[0]


t = Teensy(); first = image(1, seed="x"); t.update(img=first)
assert in_list(0, 0) == 0x50545331 and in_list(2, 0) == 0xFFFFFFFF
sums = struct.pack("<4I", 0x50540001, len(first), t.names, zlib.crc32(first))
assert [in_list(1, w) for w in range(8)] == [*struct.unpack("<4I", sums), zlib.crc32(sums), 0x5054600D,
                                             0xFFFFFFFF, 0xFFFFFFFF]
for word in (0x5054600C, 0x5054600F, 0x7054600D, 0xFFFFFFFF, 0):
    in_list(1, 5, word)
    assert t.start() == 0, f"{word:08X} counts as proven"
# Place 0's own firmware does not trust what is there: it begins a new one.
t.update()
assert in_list(1, 2) == t.names and in_list(2, 0) == 0xFFFFFFFF, "place 0 went on with an old list"
print("  head, rows and the proven word, to the bit; place 0 begins it again  ok")

print("11. what is not a firmware for its place:")
good = image(1)


def spoilt(at, word):
    d = bytearray(good)
    struct.pack_into("<I", d, at, word)
    return bytes(d)


for what, img in [("one for the other place", image(2)), ("one for the cable", image(0)),
                  ("no boot words", spoilt(0x1000, 0)),
                  ("an entry outside it", spoilt(0x1004, 0x60100000 + len(good) + 1)),
                  ("an entry before it", spoilt(0x1004, 0x60000001)),
                  ("an even entry", spoilt(0x1004, 0x601015F0))]:
    t = Teensy()
    token = t.put(img)
    assert token > 1 and t.start(token) == 0, f"{what} was started"
t = Teensy()
t.update()
for token in (0x5054A000, 0x5054A002, 0x5054A07F, 0x5054A080, 0xFFFFFFFF, 0x0BAD00F1, 1):
    assert t.start(token) == 1
token = t.put()
assert t.start(token + 1) == 1 and t.start(token - 1) == 1 and t.start(token) == 2
print("  never started, nor on a restart that was for something else  ok")

print()
print("ALL CHECKS PASSED")
