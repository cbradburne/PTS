"""What a limit find measured reaches the operator: in the log, in the Find Limits
popup and in the main window's status line.

Tuning a find is choosing a trip point between two readings: the lowest SG_RESULT
while the axis moves freely, and the reading when it pushes against its end.  Until
2026-11-09 both were only on the Teensy's USB serial, inside the mount.  Since
2026-12-23 the mount also says how late its driver was, and sends every run at an end
stop with its readings one by one: no cable can be plugged into a Teensy on its
board, so what is not sent is not known.

  1. sg_readout.h, compiled and run here: which readings count as "lowest", what is
     kept, and what is left out.
  2. sg_reader.h: a question to the driver, and its answer in pieces, garbled or
     missing.
  3. The mount manager keeps the result for the popup and writes it to comms.log,
     and every run, and which axis a homing was asked for and done on.
  4. The popup: every way a find can end and what to change, what it says on the
     way, a find that was stopped, and one that had to wait for a homing.
  5. The popup is big enough to read it, on any screen.
  6. The main window's status line says the same in short.

Older firmware sends 9 bytes, or 34 without a result: both still work.  The wire
format is held by tools/check_protocol.py, which builds the messages in C and decodes
them in Python.

Run directly, or via tools/run_tests.sh with the rest.
"""
import os, sys, pathlib, re, shutil, subprocess, tempfile, struct, logging

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
SHARED = REPO / "firmware" / "shared"

CXX = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
TMP = pathlib.Path(tempfile.mkdtemp(prefix="sgreadout-"))


def output(name, src):
    """The lines it prints."""
    (TMP / f"{name}.cpp").write_text(src)
    r = subprocess.run([CXX, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(SHARED),
                        str(TMP / f"{name}.cpp"), "-o", str(TMP / name)], capture_output=True, text=True)
    assert r.returncode == 0, f"{name} does not compile cleanly:\n" + r.stderr[:1500]
    return subprocess.run([str(TMP / name)], capture_output=True, text=True, check=True).stdout.splitlines()


# ---- 1. which readings count ----------------------------------------------------
print("1. sg_readout.h:")
NONE = 0xFFFF
free = [200 + 2 * (i % 11) for i in range(1000)]                      # 200 to 220
ran  = lambda sg, slow=0: [(i, v, i >= slow) for i, v in enumerate(sg)]
CASES = [  # what, (full step, reading, at speed)…, (lowest, mean or None, last), full steps to the stop if known, no stall
    ("nothing read: nothing to report", [], (NONE, NONE, NONE)),
    ("an end stop is not free running", ran(free[:700] + [40] * 200), (200, None, 40)),
    ("however late it was noticed, up to 256 full steps", ran(free[:700] + [40] * 256), (200, None, 40)),
    ("a dip on the way is", ran(free[:300] + [84] + free[301:700]), (84, None, free[699])),
    ("nor is the ramp at the start, where readings mean little",
     ran([12] * 90 + free[90:600], slow=90), (200, None, free[599])),
    ("a run shorter than that says nothing", ran(free[:200] + [40] * 56), (NONE, NONE, 40)),
    ("nor does one without a stall", ran(free[:700] + [40] * 600), (NONE, NONE, 40), None, True),
    ("from a stop touched before, all but the last few",
     ran([210, 206, 208, 204, 212, 208, 206, 210, 90, 60, 40, 30, 20, 20, 16, 12]), (204, 208, 12), 16),
    ("however late it is noticed this time", ran(free[:92] + [60] * 8 + [40] * 30), (200, None, 40), 100),
    ("also in a long run", ran(free[:292] + [60] * 8 + [40] * 700), (200, None, 40), 300),
    ("or not at all", ran(free[:292] + [60] * 8 + [40] * 700), (200, None, 40), 300, True),
    ("a stall on the way there counts", ran(free[:60] + [90]), (90, None, 90), 150),
    ("so near to it nothing is clear", ran([210] * 9), (NONE, NONE, 210), 3),
    ("full steps nobody asked about in time are gaps", [(i, 300, True) for i in range(0, 900, 3)], (300, 300, 300)),
    ("one that was asked about twice counts once", ran(free[:300]) + [(299, 20, True)] + ran(free[:700])[300:], (200, None, free[699])),
    ("the highest reading there is is no gap", ran([510] * 600), (508, 508, 510)),
]
if CXX:
    src = '#include <cstdio>\n#include "sg_readout.h"\nint main() { static SgReadout r; uint16_t lo, mean; uint8_t t[255];\n'
    for _, reads, _, *how in CASES:
        to_stop, no_stall = (*how, None, False)[:2] if len(how) < 2 else how
        src += f"{{ sg_readout_reset(&r, {'SG_READOUT_NOT_KNOWN' if to_stop is None else to_stop}); const bool stalled = {int(not no_stall)};"
        src += " static const int d[][3] = {" + ",".join(f"{{{s},{v},{int(a)}}}" for s, v, a in reads or [(0, 0, 0)])
        src += f"}};\nfor (int i = 0; i < {len(reads)}; i++) sg_readout_add(&r, d[i][0], (uint16_t)d[i][1], d[i][2]);\n"
        src += ('sg_readout_free(&r, stalled, &lo, &mean); const int n = sg_readout_tail(&r, t, 180);\n'
                'printf("%u %u %u", lo, mean, r.last); for (int i = 0; i < n; i++) printf(" %u", t[i]); puts(""); }\n')
    for (what, reads, (lo, mean, last), *_), line in zip(CASES, output("readout", src + "}\n")):
        g_lo, g_mean, g_last, *trace = map(int, line.split())
        assert (g_lo, g_last) == (lo, last) and mean in (None, g_mean), f"{what}: lowest {g_lo}, mean {g_mean}, last {g_last}"
        assert g_mean == NONE or lo <= g_mean <= max(300, lo), f"{what}: a mean of {g_mean}"
        steps = {s: v for s, v, _ in reads}                           # the newest 180 full steps, as they came
        end   = max(steps) + 1 if steps else 0
        want  = [min(steps[s] // 2, 254) if s in steps else 255 for s in range(max(0, end - 180), end)]
        assert trace == want, f"{what}: the trace is {trace[:12]}…, not {want[:12]}…"
        print(f"   {what:<58} OK")
else:
    print("   no C++ compiler: not run here")

# ---- 2. asking the driver -----------------------------------------------------------
print("\n2. sg_reader.h:")


def crc(data):
    """TMC2209's: CRC-8, polynomial 7, each byte's lowest bit first."""
    c = 0
    for b in data:
        for _ in range(8):
            c = (c << 1 ^ 7) & 0xFF if (c >> 7) ^ (b & 1) else c << 1 & 0xFF
            b >>= 1
    return c


assert crc(b"\x05\x00\x00") == 0x48, "the datasheet's own example"
ask    = b"\x05\x00\x41"; ask += bytes([crc(ask)])
answer = lambda sg: (lambda d: d + bytes([crc(d)]))(b"\x05\xff\x41\x00\x00" + sg.to_bytes(2, "big"))
flip   = lambda d, at: d[:at] + bytes([d[at] ^ 0x10]) + d[at + 1:]
TALKS = [  # what, bytes that come and when (µs after the question), what got() says at 1000, 2000, 3000 and 5000 µs
    ("an answer after its echo", [(0, ask), (1100, answer(136))], ["-", "136", "-", "-"], 0),
    ("one in two pieces", [(0, ask), (900, answer(300)[:3]), (2500, answer(300)[3:])], ["-", "-", "300", "-"], 0),
    ("noise in front of it", [(0, ask), (500, b"\xff\x05\x05"), (1100, answer(8))], ["-", "8", "-", "-"], 0),
    ("ten bits of it, whatever is above", [(0, ask), (1100, answer(0xF000 | 84))], ["-", "84", "-", "-"], 0),
    ("a garbled one is no reading", [(0, ask), (1100, flip(answer(136), 6))], ["-", "-", "-", "-"], 1),
    ("nor is one from another register", [(0, ask), (1100, (lambda d: d + bytes([crc(d)]))(b"\x05\xff\x06\0\0\0\x88"))], ["-"] * 4, 1),
    ("none at all: given up after 4 ms", [(0, ask)], ["-", "-", "-", "-"], 1),
]
if CXX:
    src = r'''
#include <cstdio>
#include <deque>
#include <vector>
#include "sg_reader.h"
struct Port {
    std::deque<uint8_t> rx; std::vector<uint8_t> tx;
    int available() { return (int)rx.size(); }
    int read() { const int b = rx.front(); rx.pop_front(); return b; }
    size_t write(const uint8_t *p, size_t n) { tx.insert(tx.end(), p, p + n); return n; }
};
int main() {
'''
    for _, comes, *_ in TALKS:
        src += "{ Port p; SgReader<Port> r; r.begin(&p); uint16_t sg; for (int b : {5, 255, 65, 0, 0, 0, 9, 9}) p.rx.push_back((uint8_t)b);   // an old one, still there\n"
        src += 'r.ask(100000); for (uint8_t b : p.tx) printf("%02x", b); printf(" %d", (int)p.rx.size());\n'
        last = 0
        for at in (1000, 2000, 3000, 5000):
            for b in b"".join(d for when, d in comes if last <= when < at):
                src += f"p.rx.push_back({b}); "
            src += f'if (r.got({100000 + at}, &sg)) printf(" %u", sg); else printf(" -");\n'
            last = at
        src += 'printf(" %u %d\\n", r.lost, r.waiting); }\n'
    # done(): the port is somebody else's from here, answer or not.
    src += r'''    static uint32_t now; static Port p; SgReader<Port> r; r.begin(&p);
    r.ask(0); r.done([] { now += 300; if (now == 1200) for (int b : {@A@}) p.rx.push_back((uint8_t)b); return now; });
    printf("%u %d %u %u\n", now, r.waiting, r.answers, r.lost);
    r.ask(now); r.done([] { return now += 300; }); printf("%u %d %u %u\n", now, r.waiting, r.answers, r.lost);
}
'''.replace("@A@", ",".join(map(str, answer(136))))
    lines = output("reader", src)
    for (what, _, want, lost), line in zip(TALKS, lines):
        sent, left, *got, gone, waiting = line.split()
        assert bytes.fromhex(sent) == ask and left == "0", f"{what}: the question was {sent}, with {left} old bytes left in front of the answer"
        assert (got, int(gone), waiting) == (want, lost, "0"), f"{what}: read {got}, not {want}; {gone} lost, waiting: {waiting}"
        print(f"   {what:<58} OK")
    assert lines[-2:] == ["1200 0 1 0", "5400 0 1 1"], f"done() left the port with an answer on its way, or waited for ever: {lines[-2:]}"
    print("   and it lets go of the port only once that is over          OK")
else:
    print("   no C++ compiler: not run here")
shutil.rmtree(TMP, ignore_errors=True)

# ---- 3. the PC keeps them and logs them --------------------------------------
print("\n3. the PC's mount manager:")
from PyQt6.QtWidgets import QApplication, QLabel
from PyQt6.QtCore import QObject, pyqtSignal
app = QApplication.instance() or QApplication([])
from comms import mount_manager as MM
from comms import protocol as P
from comms import limit_find as LF
from comms.protocol import Packet, Cmd, Axis

names = dict(re.findall(r"^\s*(LF_RUN_\w+)\s*=\s*(\d+)", (SHARED / "limit_find.h").read_text(), re.M))
assert len(names) == 5 and all(getattr(P, n) == int(v) for n, v in names.items()), f"what a run was means something else to the PC: {names}"


class FakeHubLink:
    connected = True
    def __init__(self): self.cb = None; self.sent = []
    def on_packet(self, cb): self.cb = cb
    def off_packet(self, cb): pass
    def send(self, data): self.sent.append(data)
    def seconds_since_tracked_tx(self): return 0.0


class Lines(logging.Handler):
    def __init__(self): super().__init__(); self.got = []
    def emit(self, rec):
        if re.match(r"LIMIT FIND|FIND RUN|HOME COMPLETE|ASKED|Bad", rec.getMessage()):
            self.got.append(rec.getMessage())


def payload(axis, lo, hi, legs=None, threshold=80, tail=None, per_turn=6400):
    """LIMITS_FOUND: 9 bytes, 34 with legs, 47 with a tail (result, speed, crossings,
    runs, late, strays, latest, taken off, spread)."""
    p = struct.pack(">Bii", int(axis), lo, hi)
    if legs is None:
        return p
    p += struct.pack(">BH", threshold, per_turn)
    for leg in legs:
        p += struct.pack(">BIHHH", *leg)
    return p + (struct.pack(">BHBBBBHHH", *tail) if tail else b"")


def run_payload(axis, kind, flags=0, crossing=0, run=1, outcome=P.LIMIT_LEG_STALL, past=0, low=136, mean=171, trace=b"\x46\x28\xff\x05"):
    return struct.pack(">BBBBBBHHiiiiiHIIHHHHi", int(axis), run, flags, kind, outcome, crossing, 4000, 80,
                       0, 5020, 207500, 207507, past, 2, 1250, 480, 1, low, mean, 0, 207400) + trace


lines = Lines()
logging.getLogger(MM.__name__).addHandler(lines)
logging.getLogger(MM.__name__).setLevel(logging.INFO)   # as comms.log records it
link = FakeHubLink()
mm = MM.MountManager(link)


def arrives(cmd, data, cam=2):
    """The log lines this message leaves."""
    lines.got = []
    link.cb(Packet(mount_id=cam, seq=0, cmd=cmd, payload=data))
    return lines.got


seen_at_signal, runs_seen = [], []
mm.limits_found.connect(lambda m, a, lo, hi: seen_at_signal.append(mm.state(m).last_limit_find))
mm.find_run_received.connect(lambda m, r: runs_seen.append((m, r)))

FAILED = [(P.LIMIT_LEG_STALL, 9088, 61, 58, 32),
          (P.LIMIT_LEG_CAP, 38400, P.LIMIT_SG_NONE, 40, 32)]
got = arrives(Cmd.LIMITS_FOUND, payload(Axis.ZOOM, 0, 0, FAILED))
st = mm.state(2).last_limit_find
assert st is not None and st.threshold == 80 and len(st.legs) == 2, st
assert (st.legs[1].outcome, st.legs[1].sg_lowest, st.legs[1].sg_last) == (P.LIMIT_LEG_CAP, None, 40)
assert seen_at_signal and seen_at_signal[-1] is st, \
    "the readings are stored after limits_found fires, so the dialog reads the last find's"
print("   stored before the signal, so the dialog reads this find's   OK")

want = ("LIMIT FIND cam2 zoom: threshold 80 — home end stalled after 1.42 turns "
        "(lowest SG 61, last 58, trips at 32); far end no stall, travel cap reached, "
        "after 6.00 turns (lowest SG -, last 40, trips at 32) — no end found, limits cleared")
assert got == [want], f"the log line reads:\n    {got}\nwant:\n    {[want]}"

# Both ends called, and no limits: it stopped too soon, not never.
SOON = [(P.LIMIT_LEG_STALL, 4000, P.LIMIT_SG_NONE, 70, 120), (P.LIMIT_LEG_STALL, 3900, 130, 110, 120)]
got = arrives(Cmd.LIMITS_FOUND, payload(Axis.SLIDER, 0, 0, SOON, 60))
assert len(got) == 1 and got[0].endswith("hardly any travel between the ends, limits cleared"), \
    f"a find that stopped too soon is logged as {got}"
print("   comms.log, for firmware without a result                   OK")

BENCH = [(P.LIMIT_LEG_STALL, 207507, 136, 12, 80), (P.LIMIT_LEG_STALL, 207564, 140, 10, 80)]
LENS  = [(P.LIMIT_LEG_STALL, 18122, 28, 10, 24), (P.LIMIT_LEG_STALL, 18130, 30, 12, 24)]
GOOD, LATE = (P.LIMIT_FIND_OK, 4000, 2, 6, 0, 0, 0, 0, 57), (P.LIMIT_FIND_OK, 4000, 4, 12, 3, 0, 2064, 2064, 128)
got = arrives(Cmd.LIMITS_FOUND, payload(Axis.SLIDER, 3500, 205443, BENCH, 40, LATE))
assert len(got) == 1 and got[0].endswith(
    "threshold 40 at 4000 steps/s — home end stalled after 32.42 turns (lowest SG 136, last 12, trips at 80); far end stalled after "
    "32.43 turns (lowest SG 140, last 10, trips at 80); 12 runs, 4 crossings 128 steps apart, 3 late (by up to 2064 steps), "
    "0 stalls that were no end, 2064 steps taken off — limits 3500 to 205443"), got
for result, says in ((P.LIMIT_FIND_NO_STALL, "no end found, limits cleared"), (P.LIMIT_FIND_STRAYS, "kept stalling where no end is, limits cleared"),
                     (P.LIMIT_FIND_UNSURE, "not told apart, limits cleared"), (P.LIMIT_FIND_NO_ROOM, "hardly any travel between the ends, limits cleared"),
                     (P.LIMIT_FIND_STOPPED, "stopped part-way, limits cleared")):
    got = arrives(Cmd.LIMITS_FOUND, payload(Axis.ZOOM, 0, 0, LENS, 60, (result, *GOOD[1:])))
    assert len(got) == 1 and got[0].endswith(says), f"result {result} is logged as {got}"
got = arrives(Cmd.LIMITS_FOUND, payload(Axis.ZOOM, 400, 17000, LENS, 60, (P.LIMIT_FIND_STOPPED, *GOOD[1:])))
assert got[0].endswith("— stopped part-way, limits 400 to 17000 kept"), got
print("   and with one: how late, how much was taken off, and why not OK")

got = arrives(Cmd.FIND_RUN, run_payload(Axis.SLIDER, P.LF_RUN_LATE, P.LIMIT_RUN_FAR | P.LIMIT_RUN_PULSE, 1, 4, past=2064), cam=1)
assert got == ["FIND RUN cam1 slider find run 4, far end, crossing 1: noticed late (+2064), by a pulse that was over — 4000 steps/s from 0, "
               "watched from 5020, noticed 207500, stands 207507; trips at 80, free SG lowest 136 mean 171, 0 unanswered; stall pin 2x, "
               "longest 1250 us, last 480 us, 1 blips; SG/2 from 207400: 4628ff05"], got
assert runs_seen[-1][0] == 1 and runs_seen[-1][1].noticed == 207500
got = arrives(Cmd.FIND_RUN, run_payload(Axis.ZOOM, 0, P.LIMIT_RUN_HOMING, outcome=P.LIMIT_LEG_TIMEOUT, low=P.LIMIT_SG_NONE, mean=P.LIMIT_SG_NONE, trace=b""), cam=1)
assert len(got) == 1 and "zoom homing run 1, home end, crossing 0: no stall, timed out — " in got[0] and "lowest - mean -, " in got[0] and got[0].endswith(": -"), got
assert arrives(Cmd.FIND_RUN, b"\x02\x01")[0].startswith("Bad FIND_RUN"), "a broken one is taken for a run"
print("   every run, with its readings one by one                    OK")

lines.got = []
mm.send_find_home(1, Axis.ZOOM, 60, 360); mm.send_find_limits(1, Axis.SLIDER, 40)
assert lines.got == ["ASKED cam1 to home: zoom, threshold 60, 360 deg/s", "ASKED cam1 to find limits: slider, threshold 40"], lines.got
assert [p[7:-2] for p in link.sent[-2:]] == [struct.pack(">BBH", 3, 60, 360), struct.pack(">BB", 2, 40)], link.sent[-2:]
for send, cmd in ((mm.send_find_home, Cmd.FIND_HOME), (mm.send_find_limits, Cmd.FIND_LIMITS), (mm.send_set_stall_threshold, Cmd.SET_STALL_THRESHOLD)):
    send(1, Axis.SLIDER, 40, 35)
    assert (link.sent[-1][6], link.sent[-1][7:-2]) == (cmd, struct.pack(">BBH", 2, 40, 35)), f"{cmd.name}: the mount is sent {link.sent[-1].hex()}"
arrives(Cmd.LIMITS_FOUND, payload(Axis.SLIDER, 3500, 205443), cam=1)
assert arrives(Cmd.HOME_COMPLETE, b"\x02", cam=1) == ["HOME COMPLETE cam1 slider: limits 3500 to 205443"], lines.got
arrives(Cmd.LIMITS_FOUND, payload(Axis.SLIDER, 0, 0), cam=1)              # a homing that failed says so first
assert arrives(Cmd.HOME_COMPLETE, b"\x02", cam=1) == ["HOME COMPLETE cam1 slider: it has no limits"], lines.got
print("   which axis was asked to home, and which one did            OK")

# Older firmware: 9 bytes, no readings, no LIMIT FIND line, nothing stale kept.
got = arrives(Cmd.LIMITS_FOUND, payload(Axis.ZOOM, 400, 9200))
assert mm.state(2).last_limit_find is None, \
    "a 9-byte result leaves the previous find's readings in place"
assert got == [], f"a 9-byte result logged readings it does not have: {got}"
assert (mm.state(2).zoom_min, mm.state(2).zoom_max) == (400, 9200)
print("   a 9-byte result from older firmware: limits, no readings   OK")

# ---- 4. the dialog shows them -------------------------------------------------
print("\n4. the Find Limits popup:")
from ui.dialogs.find_limits_dialog import FindLimitsDialog
from ui.widgets.slider_travel_anim import TravelAnim


class _CR:
    slider_end_margin_mm = 0


class _St:
    last_config_report = _CR()
    last_limit_find = None


class _MM(QObject):
    limits_found      = pyqtSignal(int, int, int, int)
    find_run_received = pyqtSignal(int, object)
    def __init__(self): super().__init__(); self.st = _St(); self.told = []
    def send_find_limits(self, *a): self.told.append(a)
    def send_e_stop(self, *a): self.told.append("E-STOP")
    def state(self, m): return self.st
    def result(self, axis, lo, hi, legs=None, threshold=80, tail=None):
        """As MountManager does: the readings first, then the signal."""
        self.st.last_limit_find = P.decode_limits_found(payload(axis, lo, hi, legs, threshold, tail)).report
        self.limits_found.emit(1, int(axis), lo, hi); app.processEvents()
    def run(self, axis, kind, flags=0, crossing=0):
        self.find_run_received.emit(1, P.decode_find_run(run_payload(axis, kind, flags, crossing))); app.processEvents()


def popup(axis, threshold=80, speed=None):
    dlg = FindLimitsDialog(1, _MM(), axis, stall_threshold=threshold, find_speed=speed)
    dlg.said = lambda: f"{dlg._status.text()} {dlg._result.text()}"
    return dlg


def run(axis, lo, hi, legs, threshold=80, tail=None):
    dlg = popup(axis, threshold)
    dlg._on_action()
    dlg._mm.result(axis, lo, hi, legs, threshold, tail)
    assert not dlg._running and dlg._action_btn.text() == "Start", "it still thinks the find is running"
    run.said = dlg.said()
    return dlg._readings.text()


text = run(Axis.ZOOM, 0, 0, FAILED)
for want in ("Home end: stalled after 1.42 turns — lowest SG while moving 61, trips at 32.",
             "Far end: no stall in 6.00 turns (its travel limit) — lowest SG -, last 40, "
             "trips at 32.",
             "Threshold 80. If it was pushing against its end, SG read about 40 there: "
             "raise the threshold until the trip point is above that."):
    assert want in text, f"missing {want!r} from:\n{text}"
assert "raise the threshold" in run.said and "ower the threshold" not in run.said, run.said

# The opposite fault gets the opposite advice, in the result and in the hint.
for axis in (Axis.SLIDER, Axis.ZOOM):
    text = run(axis, 0, 0, SOON, threshold=60)
    assert "Lower the threshold" in run.said and "raise" not in run.said, \
        f"both ends stalled with no travel between them, and the popup says: {run.said}"
    assert ("end margin" in run.said) == (axis == Axis.SLIDER), f"only the slider has a margin to set: {run.said}"
    assert "find speed" not in run.said, f"this firmware has no find speed to lower: {run.said}"
    assert "lower it" in text and "raise" not in text, text

FOUND = [(P.LIMIT_LEG_STALL, 9088, 61, 58, 32), (P.LIMIT_LEG_STALL, 8832, 55, 30, 32)]
text = run(Axis.ZOOM, 400, 8432, FOUND)
assert "Far end: stalled after 1.38 turns — lowest SG while moving 55, trips at 32." in text, text
assert "If an end stopped short, lower it" in text and "pushing against" not in text, text

# The rail in millimetres, like the result line above it; a leg that never ran
# is left out; a stall too quick to sample says so rather than printing 65535.
RAIL = [(P.LIMIT_LEG_STALL, 160 * 25, P.LIMIT_SG_NONE, 70, 120), (P.LIMIT_LEG_NOT_RUN, 0, 0xFFFF, 0xFFFF, 0)]
text = run(Axis.SLIDER, 0, 0, RAIL, threshold=60)
assert "Home end: stalled after 25 mm — too soon for a reading, trips at 120." in text, text
assert "Far end" not in text and "65535" not in text, text
assert run(Axis.ZOOM, 400, 9200, None) == "", "readings invented for older firmware"
print("   for older firmware, as before                               OK")

# Found: was every end noticed in time, and if not, what did that cost and what
# would get it back?  The threshold while there is room for it under the lowest
# reading, and both together when there is none.  Never the speed alone: at twice the
# speed and the same threshold a lens motor drove on into its end (2026-12-23).
BOTH = "A faster motor reads higher: start with a threshold so high that the axis stops on the way, and lower it until it no longer does"
text = run(Axis.SLIDER, 3500, 207000, BENCH, 40, GOOD)
assert "Travel: 1272 mm" in run.said and text.endswith("Threshold 40: every end was noticed in time."), text
assert "Home end: lowest SG while moving 136, last 12, trips at 80.\n" in text, text
text = run(Axis.SLIDER, 3500, 205443, BENCH, 40, LATE)
assert text.endswith("Threshold 40: an end was noticed up to 12.9 mm late, so 12.9 mm was taken off the far end to be safe. "
                     "To get it back, raise the threshold (to 67 at most, or it trips on the way)."), text
text = run(Axis.SLIDER, 3500, 204000, BENCH, 65, LATE)
assert text.endswith("To get it back, raise the find speed and the threshold together (the threshold has no room left: it trips at 80, "
                     f"and the lowest reading on the way was 136). {BOTH}."), text
# The bench's lens at 60, two ends noticed late: 70 was right, and never pushed into an end.
text = run(Axis.ZOOM, 400, 16501, [(P.LIMIT_LEG_STALL, 9184, 30, 48, 24), (P.LIMIT_LEG_STALL, 9216, 30, 26, 24)], 60, (P.LIMIT_FIND_OK, 3200, 4, 12, 2, 0, 1247, 1247, 256))
assert "up to 0.19 turns late" in text and text.endswith("raise the threshold (to 70 at most, or it trips on the way)."), text
text = run(Axis.ZOOM, 400, 17000, LENS, 60, (P.LIMIT_FIND_OK, 3200, 4, 12, 3, 1, 640, 640, 128))
assert f"raise the find speed and the threshold together (no threshold will do at this speed: this one tripped on the way as well). {BOTH}." in text and "at most" not in text, text
text = run(Axis.SLIDER, 3500, 206000, BENCH, 40, (P.LIMIT_FIND_OK, 4000, 4, 10, 0, 0, 0, 800, 800))
assert "the travel came out up to 5.0 mm different, so 5.0 mm was taken off" in text, text
text = run(Axis.SLIDER, 3500, 207000, BENCH, 40, (P.LIMIT_FIND_OK, 4000, 4, 11, 0, 1, 0, 0, 57))
assert "noticed in time. It also stalled where there is no end: if that goes on, lower the threshold." in text, text
# One that leaves the way alone trips under the lowest reading there, and one that notices
# an end trips at the reading of it; at twice its number, which is a fifth for the zoom.
for axis, share in ((Axis.SLIDER, 1), (Axis.ZOOM, 5)):
    for low in range(10, 100, 2):
        top, least = LF.highest_threshold(axis, low), LF.least_threshold(axis, low)
        assert 2 * (top // share) < low <= 2 * (top // share + 1) and 2 * (least // share) >= low > 2 * (least // share - 1), (axis, low, top, least)
    assert LF.highest_threshold(axis, 1022) == LF.least_threshold(axis, 1022) == 255, "there is no threshold above 255"
print("   found: how late, what that cost, and how to get it back     OK")

for result, axis, says, never in (
        (P.LIMIT_FIND_NO_STALL, Axis.SLIDER, ("no end stop found", "raise the threshold to 68 or more (it trips at 80, and the lowest reading was 136) and"), "find speed"),
        (P.LIMIT_FIND_NO_STALL, Axis.ZOOM, ("no end stop found", "raise the threshold to 70 or more (it trips at 24, and the lowest reading was 28) and"), "find speed"),
        (P.LIMIT_FIND_STRAYS, Axis.ZOOM, ("kept stalling on the way", "Lower the threshold", "short way, lower the find speed"), "aise the"),
        (P.LIMIT_FIND_UNSURE, Axis.ZOOM, ("not sure where the ends are", f"Raise the find speed and the threshold together. {BOTH}."), "Lower"),
        (P.LIMIT_FIND_NO_ROOM, Axis.SLIDER, ("too soon", "Lower the threshold", "slider did reach both ends, lower the find speed or the end margin instead"), "aise the"),
        (P.LIMIT_FIND_NO_ROOM, Axis.ZOOM, ("too soon", "Lower the threshold", "zoom did reach both ends, lower the find speed instead"), "margin"),
        (P.LIMIT_FIND_STOPPED, Axis.ZOOM, ("Stopped — no limits.", "Find them again before using the zoom"), "threshold")):
    # A threshold so high that it stops at once leaves no readings.  The advice itself says to begin there.
    AT_ONCE = [(P.LIMIT_LEG_STALL, 90, P.LIMIT_SG_NONE, P.LIMIT_SG_NONE, 102), (P.LIMIT_LEG_NOT_RUN, 0, P.LIMIT_SG_NONE, P.LIMIT_SG_NONE, 0)]
    run(axis, 0, 0, AT_ONCE, 255, (result, *GOOD[1:]))
    assert says[0] in run.said and "None" not in run.said, f"result {result}, with no reading at all: {run.said}"
    text = run(axis, 0, 0, BENCH if axis == Axis.SLIDER else LENS, 40 if axis == Axis.SLIDER else 60, (result, *GOOD[1:]))
    assert all(s in run.said for s in says) and never not in run.said, f"result {result}: {run.said}"
    assert "taken off" not in text and "Travel" not in run.said, f"result {result}: {run.said} {text}"
    assert "cleared" in run.said, f"it does not say that the limits are gone: {run.said}"
print("   not found: why, and which setting to change, and which way  OK")

# On the way: what comes next, from the end it is at.
dlg = popup(Axis.SLIDER, 40, 25); dlg._on_action()
assert dlg._mm.told == [(1, Axis.SLIDER, 40, 25)], dlg._mm.told
far, said = P.LIMIT_RUN_FAR, []
for kind, flags, crossing in ((1, 0, 0), (2, 0, 0), (1, far, 1), (3, far, 1), (2, far, 1), (1, 0, 2), (2, 0, 2), (5, far, 3), (4, far, 3)):
    dlg._timeout.stop(); dlg._mm.run(Axis.SLIDER, kind, flags, crossing); said.append(dlg._status.text())
    assert dlg._running and dlg._timeout.isActive(), "it gives up on a mount that has just told it something"
    a = dlg._anim
    assert a._timer.isActive() and (a._frame, a._step) == ((a.FRAMES - 1, -1) if flags & far else (0, 1)), "the picture is not where the axis is"
for text, want in zip(said, ("Home end reached. Touching", "Home end confirmed. Off to the far end", "Far end reached", "Far end noticed late. Touching",
                             "Far end confirmed. Back to the home end", "Home end reached", "Home end confirmed. Comparing", "Stalled on the way to the far end",
                             "The last stall was not the far end")):
    assert text.startswith(want), f"{want!r} reads {text!r}"
dlg._mm.run(Axis.ZOOM, 1); dlg._mm.find_run_received.emit(2, P.decode_find_run(run_payload(Axis.SLIDER, 1)))
assert dlg._status.text() == said[-1], "another axis's run, or another camera's, is taken for its own"
dlg._mm.result(Axis.SLIDER, 3500, 207000, BENCH, 40, GOOD)
assert dlg._status.text() == "Done." and dlg._anim._frame == 0 and not dlg._anim._timer.isActive(), "a find ends at the home end now"
dlg._mm.run(Axis.SLIDER, 1)
assert dlg._status.text() == "Done." and not dlg._anim._timer.isActive(), "a run after the end sets it going again"
print("   on the way: which end, and what comes next                  OK")

# Stopped: from here, or by somebody else's E-STOP.  Are the old limits still good?
KEPT, GONE = (3500, 207000, BENCH, 40, (P.LIMIT_FIND_STOPPED, *GOOD[1:])), (0, 0, BENCH, 40, (P.LIMIT_FIND_STOPPED, *GOOD[1:]))
for by in ("Stop", "E-STOP elsewhere"):
    what = "Cancelled" if by == "Stop" else "Stopped"
    for result, says in ((KEPT, f"{what}. The limits are as they were."), (GONE, f"{what} — no limits.")):
        dlg = popup(Axis.SLIDER, 40); dlg._on_action()
        if by == "Stop":
            dlg._on_action()
            assert dlg._mm.told[-1] == "E-STOP" and dlg._status.text() == "Cancelled.", dlg.said()
        dlg._mm.result(Axis.SLIDER, *result)
        assert dlg._status.text() == says and not dlg._running, f"{by}: {dlg.said()}"
        assert ("Find them again" in dlg._result.text()) == (result is GONE), f"{by}: {dlg.said()}"
dlg = popup(Axis.SLIDER, 40); dlg._on_action(); dlg._on_action()
dlg._mm.result(Axis.SLIDER, 3500, 207000, BENCH, 40, GOOD)
assert dlg._status.text() == "Done." and "Travel: 1272 mm" in dlg._result.text(), f"stopped with everything measured, it has limits: {dlg.said()}"
dlg._mm.result(Axis.SLIDER, *GONE)
assert dlg._status.text() == "Done.", "a find of somebody else's, later, is taken for this one"
print("   stopped: whether the old limits are still good              OK")

# No connection to the hub.  It said "Cancelled." until 2026-12-24, and the motor ran on.
def no_hub(dlg, *names):
    for n in names:
        setattr(dlg._mm, n, lambda *a, n=n: dlg._mm.told.append(n) or False)


dlg = popup(Axis.ZOOM, 60); no_hub(dlg, "send_find_limits")
dlg._on_action()
assert dlg._status.text() == "Not started: no connection to the hub." and not dlg._running, dlg.said()
assert not dlg._timeout.isActive() and not dlg._anim._timer.isActive() and dlg._action_btn.text() == "Start", "it looks started"
dlg = popup(Axis.ZOOM, 60); dlg.show(); dlg._on_action()
again = dlg._mm.send_e_stop
no_hub(dlg, "send_e_stop")
dlg._on_action()
assert dlg._status.text() == "NOT STOPPED: no connection to the hub." and dlg._running and dlg._timeout.isActive(), dlg.said()
assert (dlg._action_btn.text(), dlg._close_btn.text()) == ("Stop", "Close"), "Stop can be pressed again"
dlg._mm.run(Axis.ZOOM, 1)                       # the hub is back, and the find goes on
assert dlg._running and dlg._close_btn.text() == "Stop && Close" and "NOT STOPPED" not in dlg.said(), dlg.said()
dlg._on_close()
assert dlg.isVisible() and dlg._running and "NOT STOPPED" in dlg.said() and dlg._close_btn.text() == "Close", "it closes on a motor that runs on, and does not say so"
dlg._on_close()
assert not dlg.isVisible() and dlg._mm.told[-2:] == ["send_e_stop"] * 2 and not dlg._timeout.isActive() and not dlg._anim._timer.isActive(), "the second press closes it, after one more try"
dlg = popup(Axis.ZOOM, 60); dlg.show(); dlg._on_action(); no_hub(dlg, "send_e_stop"); dlg._on_action()
dlg._mm.send_e_stop = again.__func__.__get__(dlg._mm)                      # the hub is back, and the mount has said nothing yet
dlg._on_close()
assert not dlg.isVisible() and dlg._mm.told[-1] == "E-STOP" and dlg._status.text() == "Cancelled.", "it closes and does not stop it"
print("   no connection to the hub: NOT STOPPED, and Stop once more    OK")

# The find waits for a homing of the same axis, and that finds no stop.
dlg = popup(Axis.ZOOM, 60); dlg._on_action()
dlg._mm.run(Axis.ZOOM, 1, P.LIMIT_RUN_HOMING)
assert dlg._status.text().startswith("Searching"), dlg.said()
dlg._mm.result(Axis.ZOOM, 0, 0, LENS, 60, (P.LIMIT_FIND_NO_STALL, *GOOD[1:]))
assert dlg._running and dlg._action_btn.text() == "Stop", f"the homing's failure is taken for the find's, with the find still to come: {dlg.said()}"
dlg._mm.run(Axis.ZOOM, 1); dlg._mm.result(Axis.ZOOM, 0, 0, LENS, 60, (P.LIMIT_FIND_NO_STALL, *GOOD[1:]))
assert not dlg._running and "no end stop found" in dlg.said(), dlg.said()
print("   a homing in front of it that fails is not the find          OK")

# ---- 5. and they can be read ----------------------------------------------------
# The result arrives while the popup is up, and an open window does not grow for a
# word-wrapped label: the readings got 40 px of the 65 they needed, and the last
# lines were cut off (seen on the rig, 2026-12-22).
print("\n5. the popup is big enough for them:")
from ui import ui_scale


def cut_off(dlg):
    """The labels that have less room than their text needs."""
    return [(lb.height(), lb.heightForWidth(lb.width()), lb.text()) for lb in dlg.findChildren(QLabel)
            if lb.text() and (lb.height() < lb.heightForWidth(lb.width()) if lb.wordWrap()
                              else lb.width() < lb.sizeHint().width())]


TIMED_OUT = [(P.LIMIT_LEG_TIMEOUT, 480000, 410, 380, 120)] * 2
SEEN = [(P.LIMIT_LEG_STALL, 1344, P.LIMIT_SG_NONE, 12, 8), (P.LIMIT_LEG_STALL, 17728, 30, 6, 8)]
USUAL = ("the one seen", "a slider noticed late", "a zoom noticed late")
for height in (800, 1080, 1440, 2160):                # the screen's, which sets the app's scale
    ui_scale.init_ui_scale(height)
    for name, axis, *result in (("the one seen", Axis.ZOOM, -17649, -400, SEEN, 20),
                                ("a slider noticed late", Axis.SLIDER, 3500, 205443, BENCH, 40, LATE),
                                ("a zoom noticed late", Axis.ZOOM, 400, 17000, LENS, 60, (P.LIMIT_FIND_OK, 3200, 4, 12, 3, 0, 640, 640, 128)),
                                ("a zoom with no end", Axis.ZOOM, 0, 0, FAILED, 80),
                                ("a zoom's own ends in doubt", Axis.ZOOM, 0, 0, LENS, 60, (P.LIMIT_FIND_UNSURE, *GOOD[1:])),
                                ("a zoom that kept stalling", Axis.ZOOM, 0, 0, LENS, 60, (P.LIMIT_FIND_STRAYS, *GOOD[1:])),
                                ("a rail with no end", Axis.SLIDER, 0, 0, TIMED_OUT, 60),
                                ("a rail with no travel left", Axis.SLIDER, 0, 0, SOON, 60),
                                ("a slider stopped half-way", Axis.SLIDER, *GONE),
                                ("older firmware", Axis.ZOOM, 0, 0, None, 80)):
        dlg = popup(axis, result[3])
        dlg.show(); app.processEvents()
        opened = dlg.height()
        dlg._on_action(); app.processEvents()
        for kind, flags in ((3, far), (4, far), (2, far), (5, 0)):
            dlg._mm.run(axis, kind, flags, 1)
            assert not cut_off(dlg) and dlg.height() == opened, f"{name}, on the way: {dlg.said()}, {opened} to {dlg.height()} high, {cut_off(dlg)}"
        dlg._mm.result(axis, *result)
        assert dlg._readings.text() or result[2] is None or result is GONE or "half-way" in name, "no readings: this checks nothing"
        assert not cut_off(dlg), f"{name}, on a screen {height} high: cut off (has, needs, text): {cut_off(dlg)}"
        if name in USUAL:
            assert dlg.height() == opened, \
                f"{name}: the usual result resizes the popup, from {opened} to {dlg.height()}: it should open with room for it"
        # More than it says today: it grows for that too, and stays so for the next run.
        dlg._readings.setText("\n".join([dlg._readings.text() or "x"] * 6)); dlg._apply_state(); app.processEvents()
        grown = dlg.height()
        assert grown > opened and not cut_off(dlg), f"{name}: the popup does not grow with its text: {opened} to {grown}, {cut_off(dlg)}"
        dlg._on_action(); app.processEvents()
        assert dlg.height() == grown, f"the popup shrinks between runs, from {grown} to {dlg.height()}"
        dlg._running = False; dlg.close()
ui_scale.init_ui_scale(1080)
print("   every result in full, on small and big screens              OK")
print("   it opens with room for the usual one, and grows for more    OK")

# ---- 6. and in the status line ---------------------------------------------------
print("\n6. the main window:")
import ui.main_window as mw


class _Mc:
    slider_min, slider_max, zoom_min, zoom_max = 1, 2, 3, 4


class _Win:
    class _config:
        mc = _Mc()
        mount = classmethod(lambda cls, i: cls.mc)

    class _status_label:
        text = ""
        say = classmethod(lambda cls, t, for_ms: setattr(cls, "text", t))

    _mm = _MM()
    _cam_btns = {1: None}                      # the cameras shown here
    _say_result, RESULT_MS = mw.MainWindow._say_result, mw.MainWindow.RESULT_MS


mw.save_config = lambda cfg: None
win = _Win()
for tail, lo, hi, says, never in (
        ((P.LIMIT_FIND_NO_STALL, *GOOD[1:]), 0, 0, "no end stop found — limits cleared. If it ran into its end, raise the StallGuard threshold", "ower"),
        ((P.LIMIT_FIND_STRAYS,   *GOOD[1:]), 0, 0, "kept stalling on the way — limits cleared. Lower the StallGuard threshold", "aise"),
        ((P.LIMIT_FIND_UNSURE,   *GOOD[1:]), 0, 0, "not sure where the ends are — limits cleared. Raise the find speed and the threshold together.", "ower"),
        ((P.LIMIT_FIND_NO_ROOM,  *GOOD[1:]), 0, 0, "stopped too soon — limits cleared. Lower the StallGuard threshold", "aise"),
        ((P.LIMIT_FIND_STOPPED,  *GOOD[1:]), 0, 0, "stopped part-way — limits cleared. Find them again", "threshold"),
        ((P.LIMIT_FIND_STOPPED,  *GOOD[1:]), 400, 17000, "find stopped — the limits are as they were", "cleared"),
        (LATE, 400, 17000, "400 → 17000 steps", "cleared"), (None, 400, 17000, "400 → 17000 steps", "cleared")):
    win._config.mc.zoom_min, win._config.mc.zoom_max = 3, 4
    win._mm.st.last_limit_find = P.decode_limits_found(payload(Axis.ZOOM, lo, hi, LENS if tail else None, 60, tail)).report
    mw.MainWindow._on_limits_found(win, 1, int(Axis.ZOOM), lo, hi)
    text, kept = win._status_label.text, (win._config.mc.zoom_min, win._config.mc.zoom_max)
    assert says in text and never not in text and "Cam 1 Zoom" in text, f"{tail}, {lo}..{hi}: the status line says {text!r}"
    assert kept == ((None, None) if not hi else (3, 4) if tail and tail[0] == P.LIMIT_FIND_STOPPED else (400, 17000)), f"{text!r}, and it keeps {kept}"
print("   every way a find can end, and what to change                OK")

print("\nALL CHECKS PASSED")
