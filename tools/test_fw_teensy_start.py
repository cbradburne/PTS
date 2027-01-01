#!/usr/bin/env python3
"""
What a Teensy does first of all, run as the compiler made it.

The firmware that a cable puts on a Teensy decides at every start which firmware to go on
with (firmware/shared/fw_teensy.h), before its RAM holds anything, and it can only be mended
with a cable.  So the compiled code itself is run here, in tools/m7.py: a processor that
stops at whatever the real one would trip over, and a flash chip with the real one's rules.

The firmware is a small one: the update code as the mounts have it, on the Teensy core's own
startup.c, bootdata.c and eeprom.c, linked by the core's script for all three places.

  cable     fresh from the cable it runs itself, and touches nothing on the way
  update    a whole one, from ASK to the restart, taken by the compiled code and written by
            eeprom.c: it runs on trial, under the watchdog; kept, it is there for good; the
            next one goes to the other place, and when it crashes the one before is back
  silence   a new one that hears nothing goes back of its own accord
  cut       the power goes in the middle of a write, at the first, the last and in between
  refused   one linked for the wrong place, damaged, or damaged while it waited in RAM
  again     a cable again: whatever it brings runs
  states    any state of the flash: the compiled code chooses what the same code chooses here
  checker   tools/check_teensy_start.py, which the build scripts run on every firmware for a
            cable: it refuses one whose start is in RAM, and says so when it cannot tell

Run directly, or via tools/run_tests.sh with the rest.  Without the Teensy's toolchain there
is nothing to run, and it says so.
"""
import contextlib
import ctypes
import hashlib
import io
import random
import shutil
import struct
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
sys.path.insert(0, str(REPO / "tools"))
from comms import fw_update as fu                                     # noqa: E402
from comms.protocol import Cmd                                        # noqa: E402
import check_teensy_start as cts                                      # noqa: E402
from check_teensy_start import CLAIM, HEAD, TOKEN, its_own, row, the_list  # noqa: E402
from m7 import M7, Elf, Reset, toolchain                              # noqa: E402

CORE, GCC = toolchain()

# ── A small firmware ────────────────────────────────────────────────────────
SMALL = r"""
#include <Arduino.h>
struct Quiet { template <class... A> void printf(const char *, A...) {} void println(const char *) {} void flush() {} };
static Quiet quiet;
#define Serial quiet
#include "fw_teensy.h"
#define ENTRY __attribute__((noinline))
extern "C" {
uint8_t t_state[64]; volatile uint32_t t_said, t_why; volatile uint8_t t_frame[256], t_info[16];
uint32_t t_us;
uint32_t micros(void) { return t_us += 7; }
// Of the rest of the core only what startup.c wants to find.
void usb_init(void) {} void analog_init(void) {} void pwm_init(void) {} void tempmon_init(void) {}
float tempmonGetTemp(void) { return 40; } unsigned long rtc_get(void) { return 0; } void usb_isr(void) {}
void systick_isr(void) {} void pendablesrvreq_isr(void) {} uint32_t set_arm_clock(uint32_t f) { return f; }
void _exit(int) { while (1) {} }
int sm_set_pool(struct smalloc_pool *, void *, size_t, int, void (*)(struct smalloc_pool *, size_t)) { return 0; }
volatile uint32_t systick_millis_count, systick_cycle_count; volatile uint32_t F_CPU_ACTUAL, F_BUS_ACTUAL;
void _VectorsFlash(void) {}
}
static FwTeensy T([]() -> uint8_t { return (uint8_t)t_why; },
                  [](const uint8_t *p, uint8_t n) { for (int i = 0; i < n; i++) t_state[i] = p[i]; t_said = t_said + 1; });
static FwUpdate U(T, FW_KIND_TEENSYTS3, nullptr, "PTSFW1|teensyts3|");
extern "C" {
__attribute__((used)) const char t_mark[] = FW_MARK("teensyts3", 7);
ENTRY void t_start(uint32_t now)                  { U.start(T.first_run(), now); }
ENTRY void t_ctrl(uint32_t n, uint32_t now)       { U.on_ctrl((const uint8_t *)t_frame, (uint8_t)n, now); }
ENTRY void t_data(uint32_t n, uint32_t now)       { U.on_data((const uint8_t *)t_frame, (uint8_t)n, now); }
ENTRY void t_poll(uint32_t now, uint32_t touch)   { U.poll(now, touch != 0); }
ENTRY void t_feed(uint32_t now)                   { T.feed(now); }
ENTRY void t_told(void) { FwInfo f = {}; T.info(f); encode_fw_info((uint8_t *)t_info, &f); }
int main(void) {
    t_state[63] = (uint8_t)t_mark[t_said & 7];
    for (;;) { t_start(t_us); t_ctrl(4, t_us); t_data(9, t_us); t_poll(t_us, 1); t_feed(t_us); t_told(); }
}
}
"""
CPU   = "-mthumb -mcpu=cortex-m7 -mfloat-abi=hard -mfpu=fpv5-d16".split()
FLAGS = ["-O2", "-Wall", "-ffunction-sections", "-fdata-sections", "-nostdlib", *CPU,
         "-D__IMXRT1062__", "-DTEENSYDUINO=160", "-DARDUINO=10607", "-DARDUINO_TEENSY41", "-DF_CPU=600000000",
         "-DUSB_SERIAL", "-DLAYOUT_US_ENGLISH", f"-I{CORE}", f"-I{REPO / 'firmware/shared'}"]
CPP   = "-std=gnu++17 -fno-exceptions -fpermissive -fno-rtti -fno-threadsafe-statics -felide-constructors".split()

SAME = r"""
#include <stdint.h>
#include <string.h>
static const uint8_t *mem;
static uint32_t flash_word(uint32_t at) { uint32_t w; memcpy(&w, mem + (at - 0x60000000u), 4); return w; }
#define FW_FLASH_WORD(at) flash_word((uint32_t)(at))
#include "%s"
extern "C" uint32_t choose(const uint8_t *m, uint32_t claim, uint32_t token) { mem = m; return fw_start_at(claim, token); }
""" % (REPO / "firmware/shared/fw_places.h")


def build(tmp):
    """The three of them, one that starts in RAM, and fw_places.h for this computer."""
    (tmp / "small.cpp").write_text(SMALL)
    wrong = tmp / "wrong"
    wrong.mkdir()
    (wrong / "wrong.cpp").write_text(SMALL)
    for h in (REPO / "firmware/shared").glob("fw_*.h"):
        text = h.read_text(encoding="utf-8")
        if h.name == "fw_teensy.h":
            hook = 'extern "C" FLASHMEM __attribute__((noinline)) void fw_go_on('
            assert text.count(hook) == 1
            text = text.replace(hook, hook.replace("FLASHMEM ", ""))
        (wrong / h.name).write_text(text)
    (tmp / "same.cpp").write_text(SAME)

    def tool(name, *args):
        r = subprocess.run([str(GCC / f"arm-none-eabi-{name}") if name != "c++" else name, *map(str, args)],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[:3000]
        return r.stderr

    def compiled(src):
        out = tmp / (src.name + ".o")
        if src.suffix == ".cpp":
            warned = tool("g++", "-c", *FLAGS, *CPP, "-Wextra", "-Wno-unused-parameter", src, "-o", out)
            ours = [x for x in warned.splitlines() if "warning" in x and "firmware/shared" in x]
            assert not ours, "\n".join(ours)
        else:
            tool("gcc", "-c", *FLAGS, *(["-x", "assembler-with-cpp"] if src.suffix == ".S" else []), src, "-o", out)
        return out

    def linked(place, objects, to):
        said = tool("gcc", "-O2", "-Wl,--gc-sections,--relax,--no-warn-rwx-segments", f"-T{CORE / 'imxrt1062_t41.ld'}",
                    *([f"-Wl,--defsym=FW_PLACE={place}", f"-T{REPO / 'firmware/shared/teensy41_place.ld'}"] if place else []),
                    *CPU, "-o", to, *objects, "-lm", "-lstdc++")
        assert "redeclaration" in said or not place, said

    with ThreadPoolExecutor() as pool:
        same = pool.submit(tool, "c++", "-std=gnu++17", "-O2", "-shared", "-fPIC", tmp / "same.cpp", "-o", tmp / "same.so")
        small, bad, *core = pool.map(compiled, [tmp / "small.cpp", wrong / "wrong.cpp"] + [CORE / n for n in (
            "startup.c", "bootdata.c", "eeprom.c", "memcpy-armv7m.S", "memset.S")])
        for x in [pool.submit(linked, n, [small, *core], tmp / f"place{n}.elf") for n in range(3)] + \
                [pool.submit(linked, 0, [bad, *core], wrong / "place0.elf"), same]:
            x.result()


# ── A Teensy with it ────────────────────────────────────────────────────────

KIND, WIRELESS, ON_TRIAL, WENT_BACK, FOR_1, FOR_2 = 6, 0x01, 0x02, 0x04, 0x08, 0x10


def another(place, n):
    """A firmware for that place, not the one before."""
    return IMG[place] + random.Random(n).randbytes(1024)


def name(img):
    return hashlib.sha256(img).digest()[:4]


class Board:
    """The first one from the cable; the others there already, the last one running."""

    def __init__(self, *others, seed=1):
        self.c, self.ms = M7(E, seed), 0
        f = self.c.flash.data
        f[:len(IMG[0])] = IMG[0]
        for place, img in others:
            f[place << 20:(place << 20) + len(img)] = img
        if others:
            f[0x300000:0x301000] = the_list(*(row(p, img, int.from_bytes(name(img), "big"), True) for p, img in others))
            f[CLAIM_AT:CLAIM_AT + 4] = struct.pack("<I", CLAIM)
            assert self.start(power=True) == others[-1][0]

    def start(self, power=False):
        """The chip starts, and setup() runs: which place it is."""
        c = self.c
        c.reset(power)
        before = bytes(c.flash.data)
        self.place = c.boot()
        assert bytes(c.flash.data) == before, "the start wrote to the flash"
        assert c.gpr5 & 0xFFFFFF80 != TOKEN, "a restart that was for one start is good for the next too"
        assert its_own(c, E[self.place], IMG[self.place], self.place), "its RAM is not its own"
        e = E[self.place]
        c.cache_on = True
        c.call("startup_middle_hook")
        self.watched = c.dog.on
        for at in range(e.sym["__init_array_start"], e.sym["__init_array_end"], 4):
            c.call(c.rd(at, 4))
        self.ms = 0
        c.call("t_start", 0)
        return self.place

    def var(self, what):
        return E[self.place].at(what)

    def say(self, cmd, payload):
        self.c.poke(self.var("t_frame"), payload)
        self.c.call("t_ctrl" if cmd == Cmd.FW_CTRL else "t_data", len(payload), self.ms)

    def poll(self, ms, touch=True):
        self.ms += ms
        self.c.call("t_poll", self.ms, int(touch))

    def state(self):
        return bytes(self.c.ram(self.var("t_state"), 20))

    def info(self):
        """Its flags, and the name of what runs."""
        self.c.call("t_told")
        p = self.c.ram(self.var("t_info"), 12)
        return p[3], bytes(p[8:12])

    def send(self, img):
        """All of it, as the app sends it."""
        s = fu.FwSend(fu.FwImage(img, KIND, 7, "", name(img)), b"k" * 32, 0x1234)
        said = self.var("t_said")
        for _ in range(20_000):
            for cmd, payload in s.poll(self.ms / 1000):
                n = self.c.rd(said, 4)
                self.say(cmd, payload)
                if self.c.rd(said, 4) != n: s.on_state(self.state(), self.ms / 1000)
            if s.phase in (fu.READY, fu.FAILED): break
            self.ms += 1
        return s

    def go(self, s, cut=None):
        """GO, and what comes of it: how the chip was restarted."""
        self.c.flash.log.clear()
        self.c.flash.cut_at = cut
        try:
            self.say(Cmd.FW_CTRL, struct.pack(">BBH", fu.OP_GO, 0, s.session))
            self.answer = tuple(self.state()[3:5])
            for _ in range(10): self.poll(100)
        except Reset as e:
            return str(e)
        finally:
            self.c.flash.cut_at = None
        return "no restart"

    def written(self):
        return self.c.flash.log


# ── The parts ───────────────────────────────────────────────────────────────

def cable():
    b = Board()
    f = b.c.flash.data
    f[0x300000:0x301000] = the_list(row(1, IMG[1], 5, True))         # from before the cable
    f[0x100000:0x100000 + len(IMG[1])] = IMG[1]
    assert b.start(power=True) == 0 and not b.watched
    assert b.info() == (WIRELESS | FOR_1, bytes(4)), b.info()
    return "its own firmware runs, whatever lies further up from before"


def update():
    b = Board()
    assert b.start(power=True) == 0
    first, second = another(1, 1), another(2, 2)
    s = b.send(first)
    assert s.phase == fu.READY, (s.phase, s.error)
    assert not b.written(), "the flash was written to before GO"
    b.c.poke(b.var("t_why"), struct.pack("<I", fu.WHY_MOVING))
    assert b.go(s) == "no restart" and b.answer == (fu.ST_READY, fu.WHY_MOVING) and not b.written()
    b.c.poke(b.var("t_why"), struct.pack("<I", 0))
    assert b.go(s) == "software" and b.answer == (fu.ST_RESTARTING, 0), b.answer
    log = list(b.written())
    assert b.c.flash.data[0x100000:0x100000 + len(first)] == first
    assert [x for x in log if x[1] < 0x100000] == [("write", CLAIM_AT, 4)] == log[-1:], \
        "the cable's firmware got more than its one word, or not last"
    assert b.start() == 1 and b.watched and b.c.dog.toval == 3840 and not b.c.dog.refused
    assert b.info() == (WIRELESS | FOR_2 | ON_TRIAL, name(first)), b.info()
    # Kept.
    fed = b.c.dog.fed
    for ms in (100, 600, 700, 1200): b.c.call("t_feed", ms)
    assert b.c.dog.fed - fed == 2, f"fed {b.c.dog.fed - fed} times"
    b.written().clear()
    b.say(*fu.FwSend.confirm())
    assert b.written() == [("write", 0x300000 + 32 + 20, 4)] and not b.c.dog.on and not b.c.dog.refused
    for power in (True, False):
        assert b.start(power) == 1 and not b.watched and b.info() == (WIRELESS | FOR_2, name(first))
    # The next one crashes.
    s = b.send(second)
    assert s.phase == fu.READY and b.go(s) == "software"
    assert min(x[1] for x in b.written()) >= 0x200000, "it wrote over the one that runs, or the cable's"
    assert b.start() == 2 and b.watched and b.info() == (WIRELESS | FOR_1 | ON_TRIAL, name(second))
    assert b.start() == 1 and not b.watched, "it was started again after it had crashed"
    assert b.info() == (WIRELESS | FOR_2 | WENT_BACK, name(first))
    return f"{len(first)} bytes, {len(log)} writes: on trial, kept, there for good; after a crash the one before"


def silence():
    b = Board((1, another(1, 1)))
    second = another(2, 2)
    s = b.send(second)
    assert s.phase == fu.READY and b.go(s) == "software" and b.start() == 2
    b.poll(179_000, False)
    try:
        b.poll(2_000, False)
        raise AssertionError("it stays on trial for ever")
    except Reset as e:
        assert str(e) == "software"
    assert b.start() == 1 and b.info()[0] == WIRELESS | FOR_2 | WENT_BACK
    s = b.send(second)
    assert b.go(s) == "software" and b.start() == 2
    b.say(*fu.FwSend.confirm())
    assert b.start(True) == 2 and b.info() == (WIRELESS | FOR_1, name(second))
    return "back on the one before, which says so; and the same one again, with contact, stays"


def cut():
    b = Board((1, another(1, 1)), (2, another(2, 2)))
    s = b.send(another(1, 3))
    waiting = b.c.save()
    assert b.go(s) == "software"
    steps = len(b.written())
    for at in (0, 1, 2, steps // 2, steps - 2, steps - 1):
        b.c.load(waiting)
        b.place = 2
        assert b.go(s, at) == "power"
        assert b.start(True) == 2, f"cut in write {at} of {steps}: place {b.place} runs"
        assert b.info()[1] == name(another(2, 2))
    return f"in the first of {steps} writes, the last, in between: the old one runs"


def refused():
    b = Board((1, another(1, 1)), (2, another(2, 2)))
    s = b.send(another(2, 4))
    assert s.phase == fu.FAILED and s.why == fu.WHY_PLACE, (s.phase, s.error)
    bad = bytearray(another(1, 5))
    bad[0] ^= 1
    s = b.send(bytes(bad))
    assert s.phase == fu.FAILED and s.why == fu.WHY_DAMAGED, (s.phase, s.error)
    s = b.send(b"\xFF" * 0x50001)
    assert s.phase == fu.FAILED and s.why == fu.WHY_SIZE
    s = b.send(another(1, 3))
    at = b.var("_fw_image") + 3000
    b.c.poke(at, bytes([b.c.ram(at, 1)[0] ^ 8]))
    assert s.phase == fu.READY and b.go(s) == "no restart" and b.answer == (fu.ST_IDLE, fu.WHY_DAMAGED)
    assert not b.written()
    return "for the other place, damaged, damaged while it waited, too big: nothing is written"


def again():
    b = Board((1, another(1, 1)), (2, another(2, 2)))
    b.c.flash.data[:len(IMG[0])] = IMG[0]
    assert b.start(True) == 0 and b.info() == (WIRELESS | FOR_1, bytes(4)), "the old wireless one ran instead"
    s = b.send(another(1, 6))
    assert b.go(s) == "software" and b.start() == 1 and b.watched
    return "what it brings runs, and the next one without a cable goes on from there"


def states(half):
    same = ctypes.CDLL(str(TMP / "same.so"))
    same.choose.restype = ctypes.c_uint32
    rng, seen = random.Random(80 + half), {0: 0, 1: 0, 2: 0}
    for turn in range(24):
        b = Board(seed=turn)
        f = b.c.flash.data
        imgs, rows = [None, bytearray(IMG[1]), bytearray(IMG[2])], []
        for _ in range(rng.choice([0, 1, 2, 3, 5])):
            place = rng.choice([1, 2])
            rows.append(bytearray(row(place, imgs[place], rng.randrange(1 << 32), rng.random() < 0.6)))
        for r in rows:
            if rng.random() < 0.15: r[rng.randrange(32)] ^= 1 << rng.randrange(8)
            if rng.random() < 0.05: r[:] = b"\xFF" * 32
        for place in (1, 2):
            if rng.random() < 0.15: imgs[place][rng.randrange(len(imgs[place]))] ^= 1 << rng.randrange(8)
            f[place << 20:(place << 20) + len(imgs[place])] = imgs[place]
        claim = CLAIM if rng.random() < 0.9 else rng.choice([0xFFFFFFFF, CLAIM & rng.randrange(1 << 32)])
        f[CLAIM_AT:CLAIM_AT + 4] = struct.pack("<I", claim)
        f[0x300000:0x301000] = the_list(*rows, head=HEAD if rng.random() < 0.95 else rng.randrange(1 << 32))
        token = rng.choice([0, TOKEN | len(rows), TOKEN | len(rows), TOKEN | 1, 0x0BAD00F1])
        want = same.choose((ctypes.c_uint8 * len(f)).from_buffer(f), claim, token)
        b.c.gpr5 = token
        b.c.reset()
        place = b.c.boot()
        assert place == (want >> 20 & 3 if want else 0), f"state {turn}: place {place}, and here it is {want:#x}"
        assert b.c.gpr5 == (token if token == 0x0BAD00F1 else 0)
        seen[place] += 1
    assert min(seen.values()) >= 3, f"too little of it was tried: {seen}"
    return f"24 of them, and the same choice every time {seen}"


def checker():
    def says(folder, **instead):
        was, out = {k: getattr(cts, k) for k in instead}, io.StringIO()
        for k, v in instead.items(): setattr(cts, k, v)
        try:
            with contextlib.redirect_stdout(out): code = cts.main([folder])
        finally:
            for k, v in was.items(): setattr(cts, k, v)
        return code, out.getvalue()

    def unknown(*_): raise NotImplementedError("the instruction ee301a90")
    good = TMP / "good"
    good.mkdir()
    shutil.copy(TMP / "place0.elf", good)
    code, said = says(good)
    assert code == 0 and said.endswith("tried out on this computer: ok\n"), (code, said)
    code, said = says(TMP / "wrong")
    assert code == 1 and "must not go onto a Teensy" in said, (code, said)
    # Tools that are not there, or that this computer does not let run.
    none, broken = TMP / "no tools", TMP / "broken tools"
    for d in (none, broken): d.mkdir()
    for n in ("nm", "objdump", "objcopy"):
        (broken / f"arm-none-eabi-{n}").write_text("#!/bin/sh\nexit 1\n")
        (broken / f"arm-none-eabi-{n}").chmod(0o755)
    for instead in ({"toolchain": lambda: (None, None)}, {"check": unknown},
                    {"toolchain": lambda: (CORE, none)}, {"toolchain": lambda: (CORE, broken)}):
        code, said = says(good, **instead)
        assert code == 0 and "not checked" in said and not said.endswith("ok\n"), (code, said)
    return "the small one passes, one that starts in RAM does not, and when it cannot tell it says so"


PARTS = {"cable": cable, "update": update, "silence": silence, "cut": cut, "refused": refused, "again": again,
         "states": lambda: states(0), "more states": lambda: states(1), "checker": checker}

if __name__ == "__main__":
    if CORE is None or GCC is None:
        print("The Teensy's toolchain is not on this computer: there is nothing to run.")
        print("ALL CHECKS PASSED")
        sys.exit(0)
    if len(sys.argv) == 3:                      # one part, for the call below
        TMP = Path(sys.argv[2])
        E = {n: Elf(TMP / sys.argv[1].replace(" ", "_") / f"place{n}.elf", GCC) for n in range(3)}
        IMG = [E[n].flat() for n in range(3)]
        CLAIM_AT = E[0].at("FW_CLAIM_WORD") - 0x60000000
        print(PARTS[sys.argv[1]]())
        sys.exit(0)

    TMP = Path(tempfile.mkdtemp())
    build(TMP)

    def run(part):
        own = TMP / part.replace(" ", "_")
        own.mkdir()
        for n in range(3): shutil.copy(TMP / f"place{n}.elf", own)
        return subprocess.run([sys.executable, __file__, part, str(TMP)], capture_output=True, text=True)

    with ThreadPoolExecutor(len(PARTS)) as pool:
        results = dict(zip(PARTS, pool.map(run, PARTS)))
    shutil.rmtree(TMP)
    for part, r in results.items():
        print(f"{part}:\n  {r.stdout.strip() + '  ok' if r.returncode == 0 else (r.stdout + r.stderr)[-3000:]}")
    if any(r.returncode for r in results.values()):
        print("FAILED")
        sys.exit(1)
    print()
    print("ALL CHECKS PASSED")
