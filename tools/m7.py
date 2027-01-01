"""
A Teensy 4.1's processor and flash chip, as far as start-up and updating use them: for
tools/check_teensy_start.py and tools/test_fw_teensy_start.py, which run compiled firmware
in it.

It takes the instructions from the disassembler of the Teensy's own toolchain and does what
each of them says.  It is strict where the real one would go wrong without a word: it stops
with a Fault at

  - RAM that is read, or run, before anybody has written it (after a reset it holds garbage)
  - a floating point instruction while that unit is still switched off
  - flash that is read while the chip is busy writing or erasing
  - a write to the flash's addresses, which does nothing on the real one
  - an instruction in memory that is not the one the compiler put there

The data cache is there as well, because forgetting it shows only on the real thing: flash
that has been read once is read from the cache until somebody deletes the line.
"""
import copy
import os
import random
import re
import subprocess
from pathlib import Path

M32 = 0xFFFFFFFF
RETURN = 0xFFFFFFF0                     # where a called function returns to


class Fault(Exception):
    """The real chip would have crashed here, or gone wrong."""


class Reset(Exception):
    """The program restarted the chip."""


def signed(v):
    return v - (1 << 32) if v >> 31 else v


def toolchain():
    """The Teensy's core and its compiler, the newest of each, or None."""
    homes = [Path.home() / "Library/Arduino15", Path.home() / ".arduino15",
             Path(os.environ.get("LOCALAPPDATA") or "nowhere") / "Arduino15"]

    def newest(pattern):
        return max((p for h in homes for p in h.glob(pattern)), default=None,
                   key=lambda p: [int(x) for x in re.findall(r"\d+", p.as_posix().split("/teensy/")[-1])])
    return (newest("packages/teensy/hardware/avr/*/cores/teensy4"),
            newest("packages/teensy/tools/teensy-compile/*/arm/bin"))


REGS = {f"r{i}": i for i in range(16)} | {"sb": 9, "sl": 10, "fp": 11, "ip": 12, "sp": 13, "lr": 14, "pc": 15}

CONDS = {
    "eq": lambda c: c.z, "ne": lambda c: not c.z, "cs": lambda c: c.c, "cc": lambda c: not c.c,
    "mi": lambda c: c.n, "pl": lambda c: not c.n, "vs": lambda c: c.v, "vc": lambda c: not c.v,
    "hi": lambda c: c.c and not c.z, "ls": lambda c: not c.c or c.z,
    "ge": lambda c: c.n == c.v, "lt": lambda c: c.n != c.v,
    "gt": lambda c: not c.z and c.n == c.v, "le": lambda c: c.z or c.n != c.v}
CONDS |= {"hs": CONDS["cs"], "lo": CONDS["cc"]}
OTHER = {"eq": "ne", "ne": "eq", "cs": "cc", "cc": "cs", "hs": "lo", "lo": "hs", "mi": "pl", "pl": "mi",
         "vs": "vc", "vc": "vs", "hi": "ls", "ls": "hi", "ge": "lt", "lt": "ge", "gt": "le", "le": "gt"}


class Elf:
    """A built firmware: its instructions, its names and what goes into the flash."""

    def __init__(self, path, tools: Path):
        self.path, self.tools = path, tools

        def run(tool, *args):
            return subprocess.run([self.tool(tool), *args, str(path)],
                                  capture_output=True, text=True, check=True).stdout
        self.sym, self.size = {}, {}
        for line in run("nm", "-S").splitlines():
            p = line.split()
            if len(p) == 3: p.insert(1, "0")
            if len(p) == 4: self.sym[p[3]], self.size[p[3]] = int(p[0], 16), int(p[1], 16)
        self.text = {}
        for m in re.finditer(r"^ *([0-9a-f]+):\t([0-9a-f]{4}(?: [0-9a-f]{4})?) *\t([^\t\n]+)(?:\t([^\n]*))?$",
                             run("objdump", "-d", "-z"), re.M):
            raw = b"".join(int(h, 16).to_bytes(2, "little") for h in m[2].split())
            args = re.split(r"\s*[@;]", m[4] or "")[0]
            self.text[int(m[1], 16)] = (raw, m[3].strip(), re.sub(r"\s*<.*?>", "", args).strip())

    def tool(self, name):
        return str(self.tools / f"arm-none-eabi-{name}{'.exe' if os.name == 'nt' else ''}")

    def at(self, name):
        """The one name that contains this."""
        hits = [n for n in self.sym if name == n] or [n for n in self.sym if name in n]
        assert len(hits) == 1, (name, hits)
        return self.sym[hits[0]]

    def flat(self):
        """What goes into the flash, from the start of the firmware's place on."""
        out = Path(self.path).with_suffix(".flat")
        subprocess.run([self.tool("objcopy"), "-O", "binary", "-R", ".eeprom",
                        str(self.path), str(out)], check=True)
        d = out.read_bytes()
        out.unlink()
        return d + b"\xFF" * (-len(d) % 1024)


class Region:
    def __init__(self, base, size):
        self.base, self.size, self.data, self.known = base, size, bytearray(size), bytearray(size)

    def garbage(self, rng):
        self.data[:], self.known[:] = rng.randbytes(self.size), bytes(self.size)


class Flash:
    """The chip: 8 MB, its rules, and the controller's side door through which a program
    writes to it (FlexSPI's IP commands, as cores/teensy4/eeprom.c uses them)."""
    BASE = 0x60000000
    BUSY_POLLS = 3

    def __init__(self):
        self.data   = bytearray(b"\xFF" * 0x800000)
        self.lut    = [0] * 64
        self.intr   = self.addr = self.cr1 = self.fifo = 0
        self.locked = True
        self.able   = False             # write enable
        self.busy   = 0
        self.tx, self.want = b"", None
        self.log    = []                # (what, where, how much)
        self.cut_at = None              # the power goes in the middle of this write

    def reset(self):
        self.intr, self.locked, self.able, self.busy, self.want = 0, True, False, 0, None

    def read(self, reg):
        if reg == 0x14: return self.intr
        if reg == 0x100:
            return self.fifo
        return 0

    def write(self, reg, v):
        if   reg == 0x18: self.locked = v != 0x5AF05AF0
        elif reg == 0x1C: self.locked = self.locked or v != 2
        elif 0x200 <= reg < 0x300:
            if self.locked: raise Fault("the controller's table was written while it is locked")
            self.lut[(reg - 0x200) // 4] = v
        elif reg == 0xA0: self.addr = v
        elif reg == 0xA4: self.cr1 = v
        elif reg == 0xBC: self.tx = b""
        elif reg in (0x180, 0x184):
            self.half = (self.half if reg == 0x184 else b"") + v.to_bytes(4, "little")
        elif reg == 0x14:
            self.intr &= ~v
            if v & 0x40 and self.want is not None:
                self.tx += self.half[:8]
                self.half = b""
                if len(self.tx) >= self.want: self._program()
                else:                         self.intr |= 0x40
        elif reg == 0xB0 and v & 1:
            self._command()

    half = b""

    def _command(self):
        assert self.cr1 >> 16 & 15 == 15, "the sequence that eeprom.c leaves free"
        op, n = self.lut[60] & 0xFF, self.cr1 & 0xFFFF
        if self.busy and op != 0x05:
            raise Fault("a command to the flash while it is busy")
        if   op == 0x06: self.able = True
        elif op == 0x05:
            self.fifo = 1 if self.busy else 0
            self.busy = max(0, self.busy - 1)
        elif op == 0x32:
            self.want, self.tx = n, b""
            self.intr |= 0x40
            return                       # done when its bytes have come
        elif op in (0x20, 0xD8):
            size = 0x1000 if op == 0x20 else 0x10000
            at = self.addr & ~(size - 1)
            cut = self._begin("erase", at, size)
            self.data[at:at + size:2 if cut else 1] = b"\xFF" * (size // 2 if cut else size)
            if cut: raise Reset("power")
        else:
            raise Fault(f"an unknown command to the flash: {op:#x}")
        self.intr |= 1

    def _program(self):
        n, at = self.want, self.addr
        self.want = None
        if (at & 0xFF) + n > 256: raise Fault("a write across a page's edge: it would wrap round")
        cut = self._begin("write", at, n)
        for i in range(n // 2 if cut else n): self.data[at + i] &= self.tx[i]
        if cut: raise Reset("power")
        self.intr |= 1

    def _begin(self, what, at, n):
        if not self.able: raise Fault("the flash was not told that a write is coming")
        self.able, self.busy = False, self.BUSY_POLLS
        self.log.append((what, at, n))
        return self.cut_at is not None and len(self.log) > self.cut_at


class Watchdog:
    """WDOG3.  Its registers take a new setting only for a moment after the key."""
    def __init__(self):
        self.cs, self.toval, self.on, self.open, self.fed, self.refused = 0x2520, 0x400, False, 0, 0, 0

    def read(self, reg):
        if reg == 0:
            self.open = max(0, self.open - 1)
            return self.cs | (0x800 if self.open else 0) | 0x400
        return self.toval if reg == 8 else 0

    def write(self, reg, v):
        if reg == 4:
            if v == 0xD928C520:   self.open = 40
            elif v == 0xB480A602: self.fed += 1
            else:                 raise Fault(f"{v:#x} into the watchdog's counter: it resets the chip")
        elif not self.open:
            self.refused += 1
        elif reg == 8: self.toval = v
        elif reg == 0: self.cs, self.on, self.open = v & ~0xC00, bool(v & 0x80), 0


class M7:
    def __init__(self, elfs, seed=1):
        self.elfs = elfs                      # by the place they are linked for
        self.rng  = random.Random(seed)
        self.itcm, self.dtcm = Region(0, 0x80000), Region(0x20000000, 0x80000)
        self.ram2 = Region(0x20200000, 0x80000)
        self.flash, self.dog = Flash(), Watchdog()
        self.gpr5 = 0                         # SRC_GPR5: kept through a restart
        self.stop = ()                        # it stops when it gets to one of these
        self.reset()

    # ── What the outside does ──

    def reset(self, power=False):
        """A restart; or the power went and came back."""
        for r in (self.itcm, self.dtcm, self.ram2): r.garbage(self.rng)
        if power: self.gpr5 = 0
        self.flash.reset()
        self.dog = Watchdog()
        self.r, self.pc = [self.rng.randrange(1 << 32) for _ in range(16)], 0
        self.n = self.z = self.c = self.v = False
        self.fpu = self.irq_off = self.cache_on = False
        self.s = [0] * 32
        self.io, self.done = {}, False
        self.lines, self.code, self.running, self.count = {}, {}, None, 0
        self.ram_code = False                 # some of `code` is from the RAM

    def save(self):
        return copy.deepcopy({k: v for k, v in self.__dict__.items() if k not in ("elfs", "code", "rng")})

    def load(self, saved):
        self.__dict__.update(copy.deepcopy(saved))
        self.code = {}

    def boot(self):
        """What the chip's own ROM does, and then the firmware, as far as its RAM is filled:
        returns the place whose firmware got there."""
        head, entry = self.word(0x60001000), self.word(0x60001004)
        if head != 0x432000D1: raise Fault("the ROM finds no firmware")
        self.pc = entry & ~1
        self.go()
        return self.running

    def call(self, name, *args, stack=None):
        """A function of the firmware that runs.  Its RAM is filled."""
        fn = self.elfs[self.running].at(name) if isinstance(name, str) else name
        self.r[0:len(args)] = [a & M32 for a in args]
        self.r[13] = stack or self.elfs[self.running].sym["_estack"] - 64
        self.r[14], self.pc = RETURN | 1, fn & ~1
        self.go()
        return self.r[0]

    def go(self, limit=60_000_000):
        """On until a called function returns or, at a start, until the RAM is filled."""
        code, end, self.done = self.code, self.count + limit, False
        while not self.done:
            pc = self.pc
            if pc == RETURN or pc in self.stop: return
            block = code.get(pc) or self._block(pc)
            self.pc = block[1]
            at = 0
            try:
                for at, f in enumerate(block[0]): f(self)
            except Fault as e:
                raise Fault(f"{e}, at {pc:#x} + {at} instructions") from None
            self.count += len(block[0])
            if self.count > end: raise Fault(f"it does not come to an end (at {pc:#x})")

    def forget(self, ram):
        """Code that has been read may have changed."""
        for k in [k for k in self.code if (k < 0x60000000) == ram]: del self.code[k]

    def word(self, at):
        o = at - Flash.BASE
        return int.from_bytes(self.flash.data[o:o + 4], "little")

    def ram(self, at, n):
        r = self._region(at)
        return bytes(r.data[at - r.base:at - r.base + n])

    def poke(self, at, data):
        r = self._region(at)
        r.data[at - r.base:at - r.base + len(data)] = data
        r.known[at - r.base:at - r.base + len(data)] = b"\1" * len(data)

    # ── Memory ──

    def _region(self, at):
        for r in (self.dtcm, self.itcm, self.ram2):
            if r.base <= at < r.base + r.size: return r
        return None

    def rd(self, at, n):
        at &= M32
        if 0x60000000 <= at < 0x60800000:
            if self.flash.busy: raise Fault(f"flash read at {at:#x} while it is busy")
            o = at - 0x60000000
            if not self.cache_on: return int.from_bytes(self.flash.data[o:o + n], "little")
            line = o & ~31
            have = self.lines.get(line)
            if have is None:
                have = self.lines[line] = bytes(self.flash.data[line:line + 32])
            if (o & 31) + n > 32: return self.rd(at, n // 2) | self.rd(at + n // 2, n // 2) << 4 * n
            return int.from_bytes(have[o & 31:(o & 31) + n], "little")
        r = self._region(at)
        if r is None: return self._io_rd(at)
        o = at - r.base
        if 0 in r.known[o:o + n]:
            raise Fault(f"RAM read at {at:#x} before anybody has written it")
        return int.from_bytes(r.data[o:o + n], "little")

    def wr(self, at, n, v):
        at &= M32
        r = self._region(at)
        if r is None:
            if 0x60000000 <= at < 0x60800000: raise Fault(f"a write to the flash's address {at:#x}")
            return self._io_wr(at, v & M32)
        o = at - r.base
        r.data[o:o + n] = (v & (1 << 8 * n) - 1).to_bytes(n, "little")
        r.known[o:o + n] = b"\1" * n
        if r is self.itcm and self.ram_code:
            self.forget(ram=True)
            self.ram_code = False

    def _io_rd(self, at):
        if 0x402A8000 <= at < 0x402A8400: return self.flash.read(at - 0x402A8000)
        if 0x400BC000 <= at < 0x400BC010: return self.dog.read(at - 0x400BC000)
        if at == 0x400F8030: return self.gpr5
        return self.io.get(at, 0)

    def _io_wr(self, at, v):
        if 0x402A8000 <= at < 0x402A8400:
            before = len(self.flash.log)
            self.flash.write(at - 0x402A8000, v)
            if len(self.flash.log) != before: self.forget(ram=False)
            return
        if 0x400BC000 <= at < 0x400BC010: return self.dog.write(at - 0x400BC000, v)
        if at == 0x400F8030: self.gpr5 = v
        elif at == 0xE000EF5C: self.lines.pop((v & 0x9FFFFFFF) & ~31, None)
        elif at == 0xE000ED88: self.fpu = v >> 20 & 15 == 15
        elif at == 0xE000ED08: self.done = True          # the first thing after the RAM
        elif at == 0xE000ED0C and v == 0x05FA0004: raise Reset("software")
        else: self.io[at] = v

    # ── Instructions ──

    def _block(self, pc):
        """The instructions from here to the next that may go on somewhere else."""
        fns, at = [], pc
        while len(fns) < 64:
            got = self._fetch(at)
            fns += got[0]
            at = got[1]
            if got[2]: break
        self.code[pc] = block = (fns, at)
        return block

    def _fetch(self, pc):
        """One instruction (or an IT block): what it does, where the next one is, and whether
        it may go on somewhere else."""
        if pc >= 0x60000000:
            place = pc - 0x60000000 >> 20
            if self.flash.busy: raise Fault(f"code run from the flash at {pc:#x} while it is busy")
            if self.running != place: self.running = place
        elif self.running is None:
            raise Fault(f"code run at {pc:#x}, from RAM that holds nothing yet")
        elf = self.elfs.get(self.running)
        got = elf and elf.text.get(pc)
        if not got: raise Fault(f"there is no instruction at {pc:#x}")
        raw, op, args = got
        r = self._region(pc)
        if r is not None:
            o = pc - r.base
            if 0 in r.known[o:o + len(raw)]: raise Fault(f"code run at {pc:#x}, from RAM that holds nothing yet")
            have, self.ram_code = r.data[o:o + len(raw)], True
        else:
            have = self.flash.data[pc - 0x60000000:pc - 0x60000000 + len(raw)]
        if have != raw: raise Fault(f"at {pc:#x} there is {have.hex()}, not {raw.hex()} ({op} {args})")
        op = re.sub(r"\.(n|w)$", "", op)
        m = re.fullmatch(r"it([te]{0,3})", op)
        if not m: return [decode(self, pc, raw, op, args)], pc + len(raw), leaves(op, args)
        fns, at, leave = [], pc + 2, False     # the next one to four hang on it
        for which in "t" + m[1]:
            raw2, op2, args2 = elf.text[at]
            cond = args if which == "t" else OTHER[args]
            op2 = re.sub(r"\.(n|w)$", "", op2)
            for name in (cond, {"cs": "hs", "cc": "lo", "hs": "cs", "lo": "cc"}.get(cond, cond)):
                stem = re.sub(name + r"(?=$|\.)", "", op2, count=1)
                if stem != op2: break
            assert stem != op2, f"{op2} in an IT block for {cond}"
            fns.append(only(CONDS[cond], decode(self, at, raw2, stem, args2)))
            leave |= leaves(stem, args2)
            at += len(raw2)
        return fns, at, leave


def only(holds, fn):
    return lambda c: fn(c) if holds(c) else None


def leaves(op, args):
    """Whether it may go on somewhere else than at the next instruction."""
    if op[0] == "b" and op not in ("bic", "bics", "bfi", "bfc"): return True
    if op in ("cbz", "cbnz", "tbb", "tbh"): return True
    if op in ("pop", "ldmia", "ldm", "ldmdb"): return "pc" in args
    return split(args)[:1] == ["pc"] or op.startswith("msr") or op.startswith("cps")


# ── Each instruction, as a function of the processor ────────────────────────

def split(args):
    out, depth, cur = [], 0, ""
    for ch in args:
        depth += (ch in "[{") - (ch in "]}")
        if ch == "," and not depth: out.append(cur.strip()); cur = ""
        else: cur += ch
    return out + [cur.strip()] if cur.strip() else out


def number(s):
    return int(s.lstrip("#"), 0)


def shifted(v, how, by, carry):
    """The value and the carry after a shift."""
    if by == 0: return v, carry
    if how == "lsl":
        return (v << by & M32, bool(v >> 32 - by & 1)) if by <= 32 else (0, False)
    if how == "lsr":
        return (v >> by, bool(v >> by - 1 & 1)) if by <= 32 else (0, False)
    if how == "asr":
        by = min(by, 32)
        return signed(v) >> by & M32, bool(signed(v) >> by - 1 & 1)
    by &= 31
    v = (v >> by | v << 32 - by) & M32 if by else v
    return v, bool(v >> 31)


def operand(parts, pc):
    """The last operand, a number or a register that may be shifted: a function that gives
    its value and the carry the shifter leaves."""
    a = parts[0]
    if a.startswith("#"):
        v = number(a) & M32
        plain = v < 256 or v >> 16 == v & 0xFFFF or v & 0xFF == v >> 8 & 0xFF == v >> 16 & 0xFF == v >> 24
        return lambda c: (v, c.c if plain else bool(v >> 31))
    i = REGS[a]
    if len(parts) == 1:
        if i == 15: return lambda c: (pc + 4, c.c)
        return lambda c: (c.r[i], c.c)
    if parts[1] == "rrx": return lambda c: (c.r[i] >> 1 | c.c << 31, bool(c.r[i] & 1))
    how, by = parts[1].split()
    if by.startswith("#"):
        by = number(by)
        return lambda c: shifted(c.r[i], how, by, c.c)
    j = REGS[by]
    return lambda c: shifted(c.r[i], how, c.r[j] & 0xFF, c.c)


def address(parts, pc):
    """[rn, ...] and what may follow it: a function that gives the address and moves rn."""
    inner = split(parts[0].rstrip("!").strip("[]"))
    back, rn = parts[0].endswith("!"), REGS[inner[0]]
    after = number(parts[1]) if len(parts) > 1 else 0
    if rn == 15:
        at = (pc + 4 & ~3) + (number(inner[1]) if len(inner) > 1 else 0)
        return lambda c: at
    if len(inner) == 1 or inner[1].startswith("#"):
        by = number(inner[1]) if len(inner) > 1 else 0
        if after or back:
            def f(c):
                at = c.r[rn] + by & M32
                c.r[rn] = at + after & M32
                return at
            return f
        return lambda c: c.r[rn] + by & M32
    rm = REGS[inner[1]]
    by = number(inner[2].split()[1]) if len(inner) > 2 else 0
    return lambda c: c.r[rn] + (c.r[rm] << by) & M32


def reglist(s):
    out = []
    for p in s.strip("{}").split(","):
        a, _, b = p.strip().partition("-")
        out += list(range(REGS[a], REGS[b or a] + 1))
    return sorted(out)


def jump(c, to):
    if not to & 1 and to < 0xF0000000: raise Fault(f"a jump to {to:#x}, which is not Thumb code")
    c.pc = to & ~1


def put(c, rd, v):
    if rd != 15: c.r[rd] = v & M32
    else:        jump(c, v)


def nz(c, v):
    c.n, c.z = bool(v >> 31), v == 0


def add(c, a, b, carry, flags):
    t = a + b + carry
    v = t & M32
    if flags:
        nz(c, v)
        c.c, c.v = t > M32, bool((a ^ v) & (b ^ v) & 0x80000000)
    return v


LOGIC = {"and": lambda a, b: a & b, "orr": lambda a, b: a | b, "eor": lambda a, b: a ^ b,
         "bic": lambda a, b: a & ~b & M32, "orn": lambda a, b: a | ~b & M32}


def decode(cpu, pc, raw, op, args):
    p = split(args)
    if op.startswith("v"): return floating(op, p, pc, raw)
    if op in ("nop", "dsb", "isb", "dmb", "pld"): return lambda c: None
    if op == "bkpt" or op == "udf": raise Fault(f"{op} at {pc:#x}")
    if op in ("cpsid", "cpsie"):
        off = op == "cpsid"
        return lambda c: setattr(c, "irq_off", off)
    if op == "mrs":
        rd = REGS[p[0]]
        assert p[1].upper() == "PRIMASK", args
        return lambda c: put(c, rd, int(c.irq_off))
    if op == "msr":
        rn = REGS[p[1]]
        assert p[0].upper() == "PRIMASK", args
        return lambda c: setattr(c, "irq_off", bool(c.r[rn] & 1))

    # ── where to go on ──
    if op == "bl":
        to = int(p[0], 16)
        def f(c): c.r[14], c.pc = pc + 4 | 1, to
        return f
    if op == "blx":
        rm = REGS[p[0]]
        def f(c):
            to = c.r[rm]
            c.r[14] = pc + 2 | 1
            jump(c, to)
        return f
    if op == "bx":
        rm = REGS[p[0]]
        return lambda c: jump(c, c.r[rm])
    if op in ("cbz", "cbnz"):
        rn, to, zero = REGS[p[0]], int(p[1], 16), op == "cbz"
        def f(c):
            if (c.r[rn] == 0) == zero: c.pc = to
        return f
    if op == "b" or op[0] == "b" and op[1:] in CONDS:
        to, holds = int(p[0], 16), CONDS.get(op[1:])
        def f(c):
            if holds is None or holds(c): c.pc = to
        return f
    if op in ("tbb", "tbh"):
        inner = split(p[0].strip("[]"))
        rm, wide = REGS[inner[1]], op == "tbh"
        assert REGS[inner[0]] == 15
        def f(c): c.pc = pc + 4 + 2 * c.rd(pc + 4 + (c.r[rm] << wide), 1 + wide)
        return f

    # ── memory ──
    m = re.fullmatch(r"(ldr|str)(sb|sh|b|h|d)?", op)
    if m:
        load, kind = m[1] == "ldr", m[2] or ""
        rt = REGS[p[0]]
        if kind == "d":
            rt2, at = REGS[p[1]], address(p[2:], pc)
            if load:
                def f(c):
                    a = at(c)
                    x, y = c.rd(a, 4), c.rd(a + 4, 4)
                    c.r[rt], c.r[rt2] = x, y
            else:
                def f(c):
                    x, y = c.r[rt], c.r[rt2]
                    a = at(c)
                    c.wr(a, 4, x); c.wr(a + 4, 4, y)
            return f
        at, n = address(p[1:], pc), {"": 4, "b": 1, "sb": 1, "h": 2, "sh": 2}[kind]
        if not load:
            def f(c):
                v = c.r[rt]
                c.wr(at(c), n, v)
            return f
        if kind[:1] == "s":
            top = 1 << 8 * n - 1
            def f(c):
                v = c.rd(at(c), n)
                c.r[rt] = (v ^ top) - top & M32
            return f
        return lambda c: put(c, rt, c.rd(at(c), n))
    if op in ("push", "stmdb", "stmia", "stm", "pop", "ldmia", "ldm", "ldmdb"):
        if op in ("push", "pop"): base, back, regs = 13, True, reglist(p[0])
        else: base, back, regs = REGS[p[0].rstrip("!")], p[0].endswith("!"), reglist(p[1])
        down, load, n = op in ("push", "stmdb", "ldmdb"), op in ("pop", "ldmia", "ldm", "ldmdb"), 4 * len(regs)
        def f(c):
            a = c.r[base]
            start, end = (a - n, a - n) if down else (a, a + n)
            if load:
                got = [c.rd(start + 4 * i, 4) for i in range(len(regs))]
                if back: c.r[base] = end & M32
                for r, v in zip(regs, got): put(c, r, v)
            else:
                for i, r in enumerate(regs): c.wr(start + 4 * i, 4, c.r[r])
                if back: c.r[base] = end & M32
        return f

    # ── arithmetic ──
    if op == "movw":
        rd, v = REGS[p[0]], number(p[1])
        return lambda c: put(c, rd, v)
    if op == "movt":
        rd, v = REGS[p[0]], number(p[1]) << 16
        def f(c): c.r[rd] = c.r[rd] & 0xFFFF | v
        return f
    flags = op.endswith("s") and op not in ("mls", "smmls")
    name = op[:-1] if flags else op
    if name in ("cmp", "cmn", "tst", "teq"):
        rn, b = REGS[p[0]], operand(p[1:], pc)
        if name == "cmp":   return lambda c: add(c, c.r[rn], ~b(c)[0] & M32, 1, True) and None
        if name == "cmn":   return lambda c: add(c, c.r[rn], b(c)[0], 0, True) and None
        def f(c):
            v, carry = b(c)
            nz(c, c.r[rn] & v if name == "tst" else c.r[rn] ^ v)
            c.c = carry
        return f
    if name == "neg":
        rd, rm = REGS[p[0]], REGS[p[1]]
        return lambda c: put(c, rd, add(c, 0, ~c.r[rm] & M32, 1, flags))
    if name in ("mov", "mvn"):
        rd, b, turn = REGS[p[0]], operand(p[1:], pc), M32 if name == "mvn" else 0
        def f(c):
            v, carry = b(c)
            if flags: nz(c, v ^ turn); c.c = carry
            put(c, rd, v ^ turn)
        return f
    if name in ("lsl", "lsr", "asr", "ror"):
        rd = REGS[p[0]]
        src, by = (p[1], p[2]) if len(p) == 3 else (p[0], p[1])
        b = operand([src, f"{name} {by}"], pc)
        def f(c):
            v, carry = b(c)
            if flags: nz(c, v); c.c = carry
            put(c, rd, v)
        return f
    if name in LOGIC or name in ("add", "addw", "sub", "subw", "rsb", "adc", "sbc"):
        rd = REGS[p[0]]
        two = len(p) == 2 or not (p[1] in REGS) or len(p) == 3 and " " in p[2]
        rn, b = (rd, operand(p[1:], pc)) if two else (REGS[p[1]], operand(p[2:], pc))
        if rn == 15:
            base = pc + 4 & ~3
            assert name in ("add", "addw", "sub", "subw") and not flags
            sign = -1 if name[0] == "s" else 1
            return lambda c: put(c, rd, base + sign * b(c)[0] & M32)
        if name in LOGIC:
            do = LOGIC[name]
            def f(c):
                y, carry = b(c)
                v = do(c.r[rn], y)
                if flags: nz(c, v); c.c = carry
                put(c, rd, v)
            return f
        kind = name.rstrip("w")
        def f(c):
            x, y = c.r[rn], b(c)[0]
            if   kind == "add": v = add(c, x, y, 0, flags)
            elif kind == "sub": v = add(c, x, ~y & M32, 1, flags)
            elif kind == "rsb": v = add(c, y, ~x & M32, 1, flags)
            elif kind == "adc": v = add(c, x, y, int(c.c), flags)
            else:               v = add(c, x, ~y & M32, int(c.c), flags)
            put(c, rd, v)
        return f
    if name in ("mul", "udiv", "sdiv"):
        rd = REGS[p[0]]
        rn, rm = (REGS[p[1]], REGS[p[2]]) if len(p) == 3 else (rd, REGS[p[1]])
        def f(c):
            x, y = c.r[rn], c.r[rm]
            if   name == "mul":  v = x * y & M32
            elif not y:          v = 0
            elif name == "udiv": v = x // y
            else:                v = int(signed(x) / signed(y)) & M32
            if flags: nz(c, v)
            put(c, rd, v)
        return f
    if op in ("mla", "mls"):
        rd, rn, rm, ra = (REGS[x] for x in p)
        sign = 1 if op == "mla" else -1
        return lambda c: put(c, rd, c.r[ra] + sign * c.r[rn] * c.r[rm] & M32)
    if op in ("umull", "smull", "umlal"):
        lo, hi, rn, rm = (REGS[x] for x in p)
        def f(c):
            x, y = c.r[rn], c.r[rm]
            t = signed(x) * signed(y) if op == "smull" else x * y
            if op == "umlal": t += c.r[hi] << 32 | c.r[lo]
            c.r[lo], c.r[hi] = t & M32, t >> 32 & M32
        return f
    if op in ("uxtb", "uxth", "sxtb", "sxth"):
        rd, rm = REGS[p[0]], REGS[p[1]]
        by = number(p[2].split()[1]) if len(p) > 2 else 0
        bits = 8 if op[-1] == "b" else 16
        top = 1 << bits - 1 if op[0] == "s" else 0
        return lambda c: put(c, rd, ((c.r[rm] >> by & (1 << bits) - 1) ^ top) - top)
    if op in ("ubfx", "sbfx"):
        rd, rn, lsb, width = REGS[p[0]], REGS[p[1]], number(p[2]), number(p[3])
        top = 1 << width - 1 if op[0] == "s" else 0
        return lambda c: put(c, rd, ((c.r[rn] >> lsb & (1 << width) - 1) ^ top) - top)
    if op in ("bfi", "bfc"):
        rd, (lsb, width) = REGS[p[0]], (number(x) for x in p[-2:])
        mask, rn = ((1 << width) - 1) << lsb, REGS[p[1]] if op == "bfi" else None
        return lambda c: put(c, rd, c.r[rd] & ~mask | (c.r[rn] << lsb & mask if rn is not None else 0))
    if op in ("rev", "rev16", "clz"):
        rd, rm = REGS[p[0]], REGS[p[1]]
        if op == "rev": return lambda c: put(c, rd, int.from_bytes(c.r[rm].to_bytes(4, "little"), "big"))
        if op == "clz": return lambda c: put(c, rd, 32 - c.r[rm].bit_length())
        return lambda c: put(c, rd, (c.r[rm] & 0xFF00FF) << 8 | c.r[rm] >> 8 & 0xFF00FF)
    raise NotImplementedError(f"{pc:#x}: {op} {args}")


def floating(op, p, pc, raw):
    """Those that only move words about; the registers as s0 to s31."""
    def regs(s):
        out = []
        for q in s.strip("{}").split(","):
            a, _, b = q.strip().partition("-")
            for i in range(int(a[1:]), int((b or a)[1:]) + 1):
                out += [2 * i, 2 * i + 1] if a[0] == "d" else [i]
        return out

    def on(fn):
        def f(c):
            if not c.fpu: raise Fault(f"{op} at {pc:#x}: the floating point unit is off")
            fn(c)
        return f
    if op in ("vldr", "vstr"):
        r, at = regs(p[0]), address(p[1:], pc)
        def f(c):
            a = at(c)
            for i, s in enumerate(r):
                if op == "vldr": c.s[s] = c.rd(a + 4 * i, 4)
                else:            c.wr(a + 4 * i, 4, c.s[s])
        return on(f)
    if op in ("vpush", "vpop", "vstmia", "vldmia", "vstmdb", "vldmdb"):
        push = op in ("vpush", "vstmdb")
        base, back, r = (13, True, regs(p[0])) if op in ("vpush", "vpop") else \
            (REGS[p[0].rstrip("!")], p[0].endswith("!"), regs(p[1]))
        load, n = op in ("vpop", "vldmia", "vldmdb"), 4 * len(r)
        def f(c):
            a = c.r[base] - n if push or op == "vldmdb" else c.r[base]
            for i, s in enumerate(r):
                if load: c.s[s] = c.rd(a + 4 * i, 4)
                else:    c.wr(a + 4 * i, 4, c.s[s])
            if back: c.r[base] = (a if push or op == "vldmdb" else a + n) & M32
        return on(f)
    if op == "vmov" and len(p) == 2 and p[0] in REGS and p[1][0] == "s":
        return on(lambda c: put(c, REGS[p[0]], c.s[int(p[1][1:])]))
    if op == "vmov" and len(p) == 2 and p[1] in REGS and p[0][0] == "s":
        def f(c): c.s[int(p[0][1:])] = c.r[REGS[p[1]]]
        return on(f)
    if op == "vmov" and len(p) == 3 and p[0][0] == "d":
        def f(c): c.s[2 * int(p[0][1:])], c.s[2 * int(p[0][1:]) + 1] = c.r[REGS[p[1]]], c.r[REGS[p[2]]]
        return on(f)
    raise NotImplementedError(f"{pc:#x}: {op} {p}")
