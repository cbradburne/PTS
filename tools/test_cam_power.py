"""The camera's supply voltage in the log: comms/cam_power.py.

The camera's own reports go in at the link, as packets, and the log lines are read
at the other end.  The numbers are the rig's: 10.85-12.02 V, and the flags 2, 18,
3, 19 and 23.

Run directly, or via tools/run_tests.sh with the rest.
"""
import logging, os, pathlib, random, re, sys, types
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from PyQt6.QtCore import QCoreApplication
from comms import cam_power as CP
from comms import mount_manager as MM
from comms.protocol import Cmd, Packet
app = QCoreApplication.instance() or QCoreApplication([])


class Clock:
    """Both clocks the app asks, moved by hand.  It starts at 17:20:00."""
    def __init__(self): self.s = 0.0
    def monotonic(self): return 5000.0 + self.s
    def time(self): return 1.8e9 + self.s
    def strftime(self, _fmt): return clock(self.s)


def clock(s):
    s = int(s) + 17 * 3600 + 20 * 60
    return "%02d:%02d:%02d" % (s // 3600 % 24, s // 60 % 60, s % 60)


class Link:
    connected = True
    def on_packet(self, cb): self.cb = cb
    def off_packet(self, cb): pass
    def send(self, data): pass
    def seconds_since_tracked_tx(self): return 0.0


class Lines(logging.Handler):
    def __init__(self): super().__init__(); self.got = []
    def emit(self, rec): self.got.append((rec.levelname, rec.getMessage()))


lines = Lines()
log = logging.getLogger(MM.__name__)
log.addHandler(lines); log.setLevel(logging.INFO); log.propagate = False


class Rig:
    """The app from the packet to the log line."""
    def __init__(self):
        self.t = MM.time = Clock()
        self.link = Link()
        self.mm = MM.MountManager(self.link)
        lines.got = []

    def report(self, volts, percent=100, state=19, mount=1):
        body = b"".join(int(v).to_bytes(2, "little", signed=True)
                        for v in (round(volts * 1000), percent, state))
        self.raw(bytes([255, 4 + len(body), 0, 0, 9, 0, 2, 0]) + body, mount)

    def raw(self, frame, mount=1):
        self.link.cb(Packet(mount_id=mount, seq=0, cmd=Cmd.CAM_STATUS, payload=frame))

    def run(self, seconds, volts=lambda s: 11.19, every=5, **kw):
        end = self.t.s + seconds
        while self.t.s < end:
            self.report(volts(self.t.s) if callable(volts) else volts, **kw)
            self.t.s += every


def power(level=None):
    return [m for lv, m in lines.got if m.startswith("CAM POWER") and level in (None, lv)]


# ---- 1. what the camera is running on -------------------------------------
words = {2: "external power, no battery", 18: "external power, no battery",
         3: "external power, battery 98%", 19: "external power, battery 98%",
         23: "external power, battery charging 98%", 7: "external power, battery charging 98%",
         1: "ON ITS BATTERY 98%", 17: "ON ITS BATTERY 98%", 0: "supply not known"}
for state, want in words.items():
    assert CP.supply(98, state) == want, (state, CP.supply(98, state))
print("1. the flags read as words: " + "; ".join(f"{s} = {w}" for s, w in list(words.items())[:5]))

# ---- 2. one line every five minutes, with the lowest and when it was -------
r = Rig()
dither = random.Random(1)
def volts(s):
    if s == 215: return 10.92                         # a motor pulls it down, once
    if s == 120: return 11.23
    return 11.19 + dither.randint(-1, 1) / 100.0
r.run(305, volts)
first = [m for _, m in lines.got if m.startswith("CAM PARAM")]
assert len(first) == 1 and "category=9 parameter=0 len=14 — battery = 11." in first[0], first
assert len(power()) == 1, power()
line = power()[0]
want = re.fullmatch(r"CAM POWER cam1 — 17:20:00 to 17:24:55: lowest 10\.92 V at 17:23:35, "
                    r"highest 11\.23 V, last 11\.(18|19|20) V, external power, battery 100% \[19\]",
                    line)
assert want, line
assert power("INFO") == power(), "a healthy supply is not a warning"
print("2. " + line)

# The next period starts afresh: the dip is not carried into it.
r.run(300, volts)
assert len(power()) == 2 and "lowest 11.18 V" in power()[1] and "17:25:00 to 17:29:55" in power()[1], power()
print("   and the next one: " + power()[1][len("CAM POWER cam1 — "):])

# ---- 3. a day of dithering stays small -------------------------------------
r = Rig()
r.run(86400, volts)
n = len([m for _, m in lines.got if m.startswith("CAM ")])
assert 280 <= len(power()) <= 288 and n == len(power()) + 1, (n, len(power()))
print(f"3. a day of reports every 5 s, {86400 // 5} of them, is {n} lines in the log")

# ---- 4. a change of supply is told at once ---------------------------------
r = Rig()
r.run(60, 11.19, percent=99)
r.t.s = 60; r.report(7.94, 99, 17)
assert power() == ["CAM POWER cam1 — now ON ITS BATTERY 99% [17] at 7.94 V, "
                   "was external power, battery 99% [19] at 11.19 V"], power()
print("4. " + power()[0])
r.t.s = 65; r.report(10.97, 98, 23)
assert power()[1] == ("CAM POWER cam1 — now external power, battery charging 98% [23] at 10.97 V, "
                      "was ON ITS BATTERY 99% [17] at 7.94 V"), power()
# 16 comes and goes with something else; it is not a change of supply.
r.t.s = 70; r.report(10.97, 98, 7)
assert len(power()) == 2, power()
# The battery's own 7.94 V is on another scale and does not pass for a dip.
r.t.s = 75; r.run(300, 11.10, percent=98, state=19)
got = [m for m in power() if " to " in m]
assert len(got) == 1 and "lowest 10.97 V at 17:21:05" in got[0] and "7.94" not in got[0], got
assert not power("WARNING"), power("WARNING")
print("   " + got[0][len("CAM POWER cam1 — "):])

# One flapping between the two is counted, not poured into the log.
r = Rig()
for i in range(720):                                   # an hour, one change per report
    r.report(*((10.81, 90, 19) if i % 2 else (7.8, 90, 17)))
    r.t.s += 5
assert len(power()) <= 13 * (CP.CHANGES + 1), len(power())
periods = [m for m in power() if " to " in m]
assert len(periods) == 11, len(periods)
assert periods[0].endswith("; 59 changes of supply, 55 not logged"), periods[0]
assert all(m.endswith("; 60 changes of supply, 56 not logged") for m in periods[1:]), periods[1]
print(f"   flapping for an hour: {len(power())} lines, and "
      + periods[1].split("; ")[-1])

# ---- 5. under what the camera is rated for ---------------------------------
r = Rig()
r.run(305, lambda s: 10.79 if s == 100 else 11.0)
assert len(power("WARNING")) == 1 and power() == power("WARNING"), lines.got
assert power()[0].endswith("— UNDER the 10.8 V a Pocket 4K or 6K is rated for"), power()
print("5. " + power()[0][len("CAM POWER cam1 — "):])
r = Rig(); r.run(305, 10.80)
assert power("INFO") == power() and "UNDER" not in power()[0], power()
r = Rig(); r.run(305, 7.9, state=17)
assert power() == ["CAM POWER cam1 — 17:20:00 to 17:24:55: last 7.90 V, ON ITS BATTERY 100% [17]"], power()
print("   10.80 V is not under it, nor is a battery's own 7.90 V")

# ---- 6. the camera went away -----------------------------------------------
# What it got just before it went is the reading worth having: that period keeps
# its own times, and the next one starts when it is back.
r = Rig()
r.run(100, lambda s: 10.88 if s == 95 else 11.19)
r.t.s = 900; r.report(11.21)
assert power() == ["CAM POWER cam1 — 17:20:00 to 17:21:35: lowest 10.88 V at 17:21:35, highest 11.19 V, "
                   "last 10.88 V, external power, battery 100% [19]"], power()
r.run(305, 11.21)
assert "17:35:00 to 17:39:55" in power()[1] and "10.88" not in power()[1], power()
print("6. back after 13 minutes: " + power()[0][len("CAM POWER cam1 — "):])
# The mount re-offers an unchanged reading every twelve seconds: still there.
r = Rig(); r.run(295, 11.19, every=12)
assert not power(), power()
r.t.s = 301; r.report(11.19)
assert len(power()) == 1 and "17:20:00 to 17:24:48" in power()[0], power()

# ---- 7. five cameras do not mix --------------------------------------------
r = Rig()
rest = {1: (11.60, 2), 2: (11.88, 2), 3: (12.02, 2), 4: (11.96, 2), 5: (10.98, 18)}
while r.t.s < 306:
    for m, (v, st) in rest.items(): r.report(v, state=st, mount=m)
    r.t.s += 5
assert len(power()) == 5, power()
for m, (v, st) in rest.items():
    assert power()[m - 1] == (f"CAM POWER cam{m} — 17:20:00 to 17:24:55: lowest {v:.2f} V at 17:20:00, "
                              f"highest {v:.2f} V, last {v:.2f} V, external power, no battery [{st}]"), power()
print("7. " + power()[4])

# ---- 8. a report that is not one -------------------------------------------
r = Rig()
r.raw(bytes([255, 6, 0, 0, 9, 0, 2, 0, 0x10, 0x2B]))                       # cut short
r.raw(bytes([255, 10, 0, 0, 9, 0, 128, 0]) + bytes(6))                     # another type
r.raw(bytes([255, 10, 0, 0, 9, 1, 2, 0]) + bytes(6))                       # another parameter
r.raw(bytes([255, 10, 0, 0, 10, 0, 2, 0]) + bytes(6))                      # another category
assert not r.mm._cam_power, "something that is no supply report was taken for one"
print("8. a report cut short, or of something else, is left alone")

print()
print("ALL CHECKS PASSED")
