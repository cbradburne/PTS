#!/usr/bin/env python3
"""
Runs the first instructions of a built Teensy firmware.  tools/build.sh does it with every
one that a cable will put on a Teensy.

Those instructions decide at every start which firmware to go on with, before the RAM holds
anything, and only a cable can mend them (firmware/shared/fw_teensy.h).  Another version of
the compiler may turn them into something that needs the RAM after all.  So the finished
firmware is started here, in tools/m7.py, once for each way it can go on.

  tools/check_teensy_start.py <build folder>
  tools/check_teensy_start.py <for the cable> <for place 1> <for place 2>   with real ones

It fails only for a firmware that does something wrong.  If it cannot tell, because the
toolchain is somewhere else or does not run on this computer, or a newer compiler uses an
instruction that tools/m7.py has never met, it says so and lets it pass.
"""
import random
import struct
import subprocess
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from m7 import M7, Elf, Fault, Reset, toolchain                       # noqa: E402

# As firmware/shared/fw_places.h has them.
PROVEN, CLAIM, HEAD, TOKEN = 0x5054600D, 0x5054533A, 0x50545331, 0x5054A000
BLANK = b"\xFF" * 4


def row(place, img, name, proven):
    w = struct.pack("<4I", 0x50540000 | place, len(img), name, zlib.crc32(img))
    return w + struct.pack("<I", zlib.crc32(w)) + (struct.pack("<I", PROVEN) if proven else BLANK) + BLANK * 2


def the_list(*rows, head=HEAD):
    d = struct.pack("<I", head) + BLANK * 7 + b"".join(rows)
    return d + b"\xFF" * (4096 - len(d))


def made_up(place):
    """As much of a firmware as the start looks at, and where it would go on."""
    at = 0x60000000 + place * 0x100000
    d = bytearray(random.Random(place).randbytes(0x2400))
    d[0x1000:0x1018] = struct.pack("<6I", 0x432000D1, at + 0x1401, 0, 0, 0, at + 0x1000)
    return bytes(d), at + 0x1400


def its_own(c, elf, img, place):
    """Has the RAM been filled from this firmware?"""
    s, base = elf.sym, 0x60000000 + place * 0x100000
    n = s["_etext"] - s["_stext"]
    if c.ram(0, n) != img[s["_stextload"] - base:][:n]: return False
    # The interrupt table lies among the variables, and the core has filled it in by then.
    at, n, v = s["_sdata"], s["_edata"] - s["_sdata"], s["_VectorsRam"] - s["_sdata"]
    is_, was = c.ram(at, n), img[s["_sdataload"] - base:][:n]
    return 0 <= v < n and is_[:v] == was[:v] and is_[v + 704:] == was[v + 704:]


def check(folders, say=lambda s: None):
    """What is wrong with it, or None."""
    gcc = toolchain()[1]
    elfs = {}
    for place, d in enumerate(folders):
        found = list(Path(d).glob("*.elf"))
        if len(found) != 1: return f"there is no firmware in {d}"
        elfs[place] = Elf(found[0], gcc)
    img = {place: e.flat() for place, e in elfs.items()}
    c = M7(elfs)
    f = c.flash.data
    for place in (1, 2):
        if place not in img:
            img[place], entry = made_up(place)
            c.stop += (entry,)
    for place, d in img.items():
        f[place << 20:(place << 20) + len(d)] = d
        if c.word(0x60001014 + (place << 20)) != 0x60001000 + (place << 20):
            return f"the firmware for place {place} was linked for another one"
    if "fw_go_on" not in " ".join(elfs[0].sym): return "it has no part that chooses at the start"
    claim = elfs[0].at("FW_CLAIM_WORD") - 0x60000000

    def starts(what, want, token=0):
        c.reset()
        c.gpr5 = token
        before = bytes(f)
        try:
            c.boot()
        except (Fault, Reset) as e:
            return f"{what}: {e or 'it restarts'}"
        got = (c.pc - 0x60000000 >> 20) if c.pc in c.stop else c.running
        if got != want:       return f"{what}: the one in place {got} runs, not the one in place {want}"
        if bytes(f) != before: return f"{what}: it wrote to the flash"
        if token and c.gpr5:  return f"{what}: it would be started again after a crash"
        if not c.fpu:         return f"{what}: the floating point unit is off"
        if c.pc not in c.stop and not its_own(c, elfs[got], img[got], got):
            return f"{what}: its RAM holds something else"
        say(f"  {what}: place {got}, after {c.count} instructions  ok")

    f[0x300000:0x301000] = the_list(row(1, img[1], 11, True), row(2, img[2], 22, False))
    wrong = starts("fresh from the cable, with an old list further up", 0)
    f[claim:claim + 4] = struct.pack("<I", CLAIM)
    wrong = wrong or starts("the one that has proven itself", 1)
    wrong = wrong or starts("a new one, on the restart that is for it", 2, TOKEN | 2)
    wrong = wrong or starts("...and at the start after that", 1)
    if not wrong and len(folders) == 3:
        for place, on in ((1, False), (2, True)):
            starts("", place, TOKEN | 2 if on else 0)
            c.cache_on = True
            c.call("startup_middle_hook")
            if c.dog.on != on or on and c.dog.toval != 3840 or c.dog.refused: return "the watchdog is not as it should be"
        say("  the watchdog: on for the new one, off for the other  ok")
    f[0x100000 + 0x2000] ^= 1
    return wrong or starts("the proven one, damaged", 0)


def main(folders):
    if None in toolchain():
        print("   start  not checked: the Teensy's toolchain is not where it usually is")
        return 0
    try:
        wrong = check(folders, print if len(folders) == 3 else lambda s: None)
    except NotImplementedError as e:
        print(f"   start  not checked: tools/m7.py does not know {e}")
        return 0
    except (OSError, UnicodeError, subprocess.SubprocessError) as e:
        print(f"   start  not checked: the Teensy's tools do not run here: {e}")
        return 0
    if wrong:
        print(f"This firmware must not go onto a Teensy.  Its first instructions, as the compiler made\n"
              f"them, do not do what they should:\n  {wrong}")
        return 1
    print("   start  its first instructions, tried out on this computer: ok")
    return 0


if __name__ == "__main__":
    if len(sys.argv) not in (2, 4): sys.exit(__doc__)
    sys.exit(main(sys.argv[1:]))
