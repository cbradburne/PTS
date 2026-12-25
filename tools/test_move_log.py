"""Settings > "Log every move": what comms.log then says of a move is what the axes did.

A mount only answers when it is asked, takes its time over it, and never says when
it read what it answers.  So the questions, the answers and the sums are all in
pc_app/comms/position_log.py, and here they are held against mounts whose every
millisecond is known, over a link that delays frames and loses some.

  1. Off, it asks and writes nothing.  On, it asks only while something moves, ten
     times a second for all the mounts together, and once when a position is stored.
  2. From where, to where, how long and how fast are right.
  3. A fault is said: past the place and back, creeping, a dead stop, not there (and
     by how much, if the app has seen where the position is).
     And a move without one is not accused of it.
  4. An axis that another order takes over: how fast it was going, how far it ran on.
     What an order did is not laid at the door of the one before or after it.
  5. Moves from other devices, and the mount's own run.
  6. With frames lost and late, a reading still has the time of its own question.
  7. A limit find moves the zero, so it is left alone; a silent mount is given up.
  8. The box in Settings, the file it is kept in, and the bridge: its word that a
     frame has gone out, and what comes in passed on as it comes.
  9. The mount's own motion code, run on this machine (mount_motion_rig.py): that of
     before 2026-12-22 has its faults named, and today's is accused of none, in a few
     set scenes and in as many random ones as there is time for.  "test_move_log.py
     400 7" runs 400 of those, from the seventh on.  Skipped with no C++ compiler.

Run directly, or via tools/run_tests.sh with the rest.
"""
import bisect
import heapq
import json
import logging
import math
import os
import pathlib
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from comms import position_log
from comms.position_log import MoveLog
from comms.protocol import (
    AxisGroup, Cmd, MountFlag, MountState, Packet, STATUS_RUN_LOOK_AT, STATUS_RUN_POSITIONS,
    pkt_add_subject_set_b, pkt_add_subject_start, pkt_e_stop, pkt_goto_slot, pkt_jog, pkt_move_rel,
    pkt_set_active_preset, pkt_start_look_at_move, pkt_start_slide, pkt_store_pos, pkt_switch_subject,
)

STEP = (0.000234, 0.000234, 0.00625, 1)          # one motor step, in each axis's unit


FAULT = "PAST its place|CREPT|JUMPED|STOPPED DEAD|NOT at position|NOTHING has turned"


class Heard(logging.Handler):
    """What has been written, as (is it a warning, text).  A fault is in capitals and a
    warning, whatever line it is in, and nothing else is either."""
    def __init__(self):
        super().__init__()
        self.lines = []
    def emit(self, r):
        warned, text = r.levelno >= logging.WARNING, r.getMessage()
        assert warned == bool(re.search(FAULT, text)), f"{'' if warned else 'no '}warning: {text}"
        self.lines.append((warned, text))


class Axis:
    """A motor with a top speed and one rate for speeding up and slowing down."""
    def __init__(self, x, top, rate):
        self.x, self.v, self.top, self.rate = float(x), 0.0, top, rate
        self.goals, self.want, self.crawl = [], 0.0, 0.0
        self.dead = False               # it does not brake: full speed, and there it stands
        self.end = float("inf")         # of its travel, for a stick: there it stops dead
    def step(self, dt):
        if self.want > 0 and self.x >= self.end:
            self.x, self.want, self.v = self.end, 0.0, 0.0
        if self.goals:
            d = self.goals[0] - self.x
            v = self.top if self.dead else min(self.top, math.sqrt(1.96 * self.rate * abs(d)))
            if self.crawl and abs(d) < self.crawl:
                v = min(v, self.top / 50)
            v = math.copysign(v, d)
        else:
            v = self.want
        most = self.rate * dt
        self.v += max(-most, min(most, v - self.v))
        self.x += self.v * dt
        if self.goals and abs(self.goals[0] - self.x) < 2.5 * most * dt + abs(self.v) * dt and (
                self.dead or abs(self.v) < 40 * most):
            self.x, self.v = self.goals.pop(0), 0.0
    def turning(self):
        return bool(self.goals or self.want or self.v)


class Mount:
    """The Teensy, which carries out orders and answers, and the radio board before it."""
    def __init__(self, wire, mid, at=(12.4, -3.2, 102.0, -18000)):
        self.wire, self.id = wire, mid
        self.axes = [Axis(at[0], 60, 120), Axis(at[1], 60, 120), Axis(at[2], 300, 400), Axis(at[3], 3200, 6400)]
        self.slots, self.target, self.run, self.finding = {}, 0xFF, 0, False
        self.whole = self.sliding = False       # on its way to a position; on a look-at slide
        self.nudged = False                     # ... or some of its axes are, each for itself
        self.look_at, self.subject = False, 0xFF
        self.aims = 0.0                 # for so long it turns the head to a subject before it slides
        self.sets_off = None            # and when it will, with where to
        self.follows = False            # the slider moves, and the head with it
        self.beyond = None              # (axis, how far): it stops so far past its place first, or before it
        self.short = False              # it stops short of its place
        self.stuck = False              # it never says that it has arrived
        self.soft = False               # a stick let go eases its axis to a stop (TS3_SOFT_STOP)
        self.dials = False              # a recall goes at the speeds it is sent with
        self.mute = False               # it answers nothing
        self.once = False               # its radio board acknowledges nothing: only the Teensy does
        self.taught = []                # where a subject being taught is still to be aimed at from
        self.sent, self.seq = None, 0
        self.inbox, self.uart = [], []  # come in by radio; said by the Teensy, and not yet passed on
        self.draws_till = 0.0           # the radio board draws its screen: it passes nothing on
        self.hist = []                  # (when, places) every millisecond
    def places(self):
        return tuple(round(a.x / s) * s for a, s in zip(self.axes, STEP))
    def step(self, dt):
        follows = self.subject != 0xFF and (self.sliding or self.axes[2].want)
        if follows or self.follows:             # the tracker keeps the head on the subject
            rail = self.axes[2].v if follows else 0.0
            self.axes[0].want, self.axes[1].want = -rail / 20, rail / 90
        self.follows = follows
        for a in self.axes:
            a.step(dt)
        self.hist.append((self.wire.now, self.places()))
        going = any(a.goals for a in self.axes)
        if self.sets_off and self.wire.now >= self.sets_off[0]:
            self.axes[2].goals, self.sets_off = [self.sets_off[1]], None
        if self.sliding and not self.axes[2].goals and not self.sets_off:
            self.sliding, self.target = False, 0xFF
            self.axes[0].want = self.axes[1].want = 0.0
        elif self.whole and not going and not self.stuck:
            self.whole, self.target = False, 0xFF
        self.nudged = self.nudged and going
        self.board()
    def board(self):
        """One pass of the radio board's loop: what came by radio, then what the Teensy said."""
        if self.wire.now < self.draws_till:
            return
        frames, self.inbox = self.inbox, []
        for f in frames:
            if f[6] != Cmd.JOG and not self.once:
                self.radio(Cmd.ACK, bytes(f[4:6]))
        said, self.uart = self.uart, []
        for cmd, p in said:
            if cmd == Cmd.STATUS:
                if p == self.sent:
                    continue
                if self.sent and p[0] != self.sent[0]:  # its ring changes colour
                    self.draws_till = self.wire.now + 0.2
                self.sent = p
            self.radio(cmd, p)
        for f in frames:
            self.teensy(f)
    def radio(self, cmd, p):
        self.seq += 1
        if not self.mute:
            self.wire.to_app(Packet(self.id, self.seq, cmd, p))
    def state(self):
        if self.finding:
            return MountState.FINDING_LIMITS
        if self.sliding:
            return MountState.LOOK_AT_PRE_AIM if self.sets_off else MountState.LOOK_AT_MOVE
        if self.whole or self.nudged:
            return MountState.MOVING_TO_POS
        return MountState.JOGGING if any(a.want or (a.v and not a.goals) for a in self.axes) else MountState.IDLE
    def at(self):
        tol = (0.1, 0.1, 0.5, 80)
        return sum(1 << s for s, p in self.slots.items()
                   if all(abs(x - y) <= e for x, y, e in zip(self.places(), p, tol)))
    def status(self):
        flags = MountFlag.HAS_SLIDER | (MountFlag.LOOK_AT_MODE if self.look_at else 0)
        self.uart.append((Cmd.STATUS, struct.pack(
            ">BBBBHHBBB", self.state(), flags, 2, 2, sum(1 << s for s in self.slots),
            self.at(), self.target, self.subject, self.run)))
    def goto(self, slot, axes=range(4)):
        self.target, self.whole = slot, len(axes) == 4
        for i in axes:
            a, to = self.axes[i], self.slots[slot][i]
            if self.short and i == 2:
                to -= 4
            a.want = 0.0
            a.goals = [to] if abs(to - a.x) > STEP[i] else []
            if self.beyond and self.beyond[0] == i and a.goals:
                a.goals = [to + math.copysign(self.beyond[1], to - a.x), to]
    def store(self, slot):
        self.slots[slot] = self.places()
        self.status()
    def rest(self):
        """Whatever it was doing is given up: every axis eases to a stop."""
        self.whole = self.sliding = False
        self.target, self.sets_off = 0xFF, None
        for a in self.axes:
            a.goals, a.want = [], 0.0
    def jog(self, vel, mask=15):
        if self.whole and any(vel[i] and mask >> i & 1 for i in range(3)):
            self.rest()                 # pan, tilt or the slider taken: the recall is over
        elif self.whole:
            mask &= 8                   # the zoom can be had alone, and the rest goes on
        elif self.sliding:
            mask &= ~4                  # the slider is the slide's, whatever its stick says
        if any(vel[i] and mask >> i & 1 for i in (0, 1)):
            self.subject, self.follows = 0xFF, False    # taking the head: aim somewhere else
            self.axes[0].goals, self.axes[1].goals = [], []
        elif self.subject != 0xFF:
            mask &= ~3
        for i, a in enumerate(self.axes):
            if mask >> i & 1 and (vel[i] or a.want):
                a.goals, a.want = [], vel[i] / 1000 * a.top
                if not vel[i] and not self.soft:
                    a.v = 0.0
    def slide(self, right, subject=0xFF):
        self.rest()
        self.sliding, self.subject, self.target = True, subject, 9 if right else 8
        self.sets_off = (self.wire.now + (self.aims if subject != 0xFF else 0), 800.0 if right else 5.0)
    def receive(self, frame):
        self.inbox.append(frame)
    def teensy(self, frame):
        cmd, p = frame[6], frame[7:-2]
        self.uart.append((Cmd.ACK, bytes(frame[4:6])))
        if cmd == Cmd.GOTO_SLOT:
            if self.dials:
                head, rail = self.wire.config.pt_presets[p[1] - 1], self.wire.config.sl_presets[p[2] - 1]
                for a, (top, rate) in zip(self.axes, (head, head, rail)):
                    a.top, a.rate = top, max(rate, 2 * abs(a.v))
            self.goto(p[0], [i for i in range(4) if (p[3] if len(p) > 3 else 15) >> i & 1])
        elif cmd == Cmd.STORE_POS:
            self.store(p[0])
        elif cmd == Cmd.MOVE_REL:                # its own axis, and nothing else but a recall
            by = struct.unpack(">iiii", p[:16])
            if self.whole and any(by[:3]):
                self.rest()
            if any(by[:2]):
                self.subject, self.follows = 0xFF, False
            elif by[2] and self.subject != 0xFF:            # the slider's alone, with the head on a subject
                self.sliding = True
            for a, n, s in zip(self.axes, by, STEP):
                if n:
                    a.goals, self.nudged = [a.x + n * s], True
        elif cmd in (Cmd.ADD_SUBJECT_START, Cmd.ADD_SUBJECT_SET_B):
            if cmd == Cmd.ADD_SUBJECT_START:    # to the far end, and then half-way back
                self.subject, self.taught = 0xFF, [800.0 if self.axes[2].x < 400 else 5.0, 402.5]
            if self.taught:                     # that way with the head on what two aims have made of it
                self.sliding, self.subject = (False, 0xFF) if cmd == Cmd.ADD_SUBJECT_START else (True, 2)
                self.axes[2].goals, self.nudged = [self.taught.pop(0)], not self.sliding
        elif cmd == Cmd.JOG:
            self.uart.pop()                     # the one command nobody acknowledges
            self.jog(struct.unpack(">hhhh", p[:8]), p[10] if len(p) > 10 else 15)
        elif cmd == Cmd.START_SLIDE:
            self.slide(p[0])
        elif cmd == Cmd.START_LOOK_AT_MOVE:
            self.slide(p[1], p[0])
        elif cmd == Cmd.SWITCH_SUBJECT:
            self.subject = p[0]
            if not self.sliding:                # parked: the head is sent to it
                self.rest()
                self.whole = True
                self.axes[0].goals, self.axes[1].goals = [30.0 - 10 * p[0]], [-5.0]
        elif cmd == Cmd.E_STOP:
            self.rest()
            for a in self.axes:
                a.v = 0.0
        elif cmd == Cmd.GET_POSITION:
            pl = self.places()
            self.uart.append((Cmd.POSITION, struct.pack(
                ">fffiB", *pl[:3], int(pl[3]), sum(1 << i for i, a in enumerate(self.axes) if a.turning()))))


class Wire:
    """The app's bridge, the radio and the mounts, on a clock the test turns."""
    def __init__(self, n=1, on=True, seed=3, loss=0.0, late=0.0):
        self.now, self.heap, self.k = 100.0, [], 0
        self.rnd, self.loss, self.late = random.Random(seed), loss, late
        self.connected, self.questions, self.frames = True, [], []
        self.passed, self.drop = 0, ()          # frames from the mounts so far; those to lose
        self.busy = {"up": 0.0, "down": 0.0}
        self._sent, self._got = [], []
        self.m = {i: Mount(self, i) for i in range(1, n + 1)}
        self.heard = Heard()
        position_log.log.handlers = [self.heard]
        position_log.log.propagate = False
        position_log.log.setLevel(logging.INFO)
        self.config = types.SimpleNamespace(        # what the mount's CONFIG_REPORT says of its speeds
            has_slider=True, pt_presets=[(6.0, 12.0), (60.0, 120.0), (30.0, 60.0), (15.0, 15.0)],
            sl_presets=[(10, 20), (100, 200), (300, 400), (40, 40)], zm_preset=(180, 360))
        self.log = MoveLog(self, lambda mid: self.config, clock=lambda: self.now)
        self.rows, put = [], self.log._reading  # by the clock: each move's trace starts from 0 again
        self.log._reading = lambda m, t, places, mask, good: (
            self.rows.append((good, t, places)), put(m, t, places, mask, good))
        if on:
            self.log.set_on(True)
        self.heard.lines.clear()
    # -- what the recorder sees of the bridge
    def on_sent(self, cb):   self._sent.append(cb)
    def on_packet(self, cb): self._got.append(cb)
    def send(self, frame):   self.at(self.now + 0.0005, self.write, frame)
    # --
    def at(self, t, f, *a):
        self.k += 1
        heapq.heappush(self.heap, (t, self.k, f, a))
    def travel(self, way):
        """When a frame sent now gets there: in order, 5 to 20 ms, now and then a lot more."""
        d = 0.2 if self.rnd.random() < self.late else self.rnd.uniform(0.005, 0.020)
        self.busy[way] = max(self.busy[way], self.now + d)
        return self.busy[way]
    def write(self, frame):
        self.frames.append(frame)
        if frame[6] == Cmd.GET_POSITION:
            self.questions.append((self.now, frame[3]))
        for cb in self._sent:
            cb(frame, self.now)
        if self.rnd.random() >= (self.loss if frame[6] == Cmd.GET_POSITION else 0):
            for m in ([self.m[frame[3]]] if frame[3] in self.m else self.m.values()):
                self.at(self.travel("up"), m.receive, frame)
    def to_app(self, pkt):
        self.passed += 1
        if self.passed not in self.drop and self.rnd.random() >= (self.loss if pkt.cmd in (Cmd.POSITION, Cmd.ACK) else 0):
            self.at(self.travel("down"), self.deliver, pkt)
    def deliver(self, pkt):
        for cb in self._got:
            cb(pkt)
    def run(self, seconds, each=None):
        """each: called every 50 ms, like a stick's packets."""
        n = round(seconds * 1000)
        for i in range(n):
            self.now += 0.001
            while self.heap and self.heap[0][0] <= self.now:
                _, _, f, a = heapq.heappop(self.heap)
                f(*a)
            for m in self.m.values():
                m.step(0.001)
            t = round(self.now * 1000)
            if t % 100 == 40:
                for m in self.m.values():
                    m.status()
            if t % 100 == 70:
                self.log.tick()
            if each and t % 50 == 0:
                each()
    def stick(self, seconds, pan=0, tilt=0, slider=0, zoom=0, mid=1, mask=0x0F, let_go=True):
        self.run(seconds, lambda: self.send(pkt_jog(mid, pan, tilt, slider, zoom, 2, 3, mask)))
        if let_go:
            self.send(pkt_jog(mid, 0, 0, 0, 0, 2, 3, mask))
    # -- what was written
    def said(self, has=""):
        return [t for _, t in self.heard.lines if has in t]
    def warned(self):
        return [t for w, t in self.heard.lines if w]
    def told(self, axis, mid=1):
        return [t for t in self.said(f"MOVE cam{mid} {axis}: ")]


NUM = r"(-?[\d.]+)"
ODD = re.compile("past its place|crept|jumped|stopped dead", re.I)
LINE = re.compile(rf"MOVE cam\d \w+: (.+?), {NUM} → {NUM}(?:°| mm| steps) in {NUM} s(?:, top {NUM})?")


def parsed(line):
    what, *n = LINE.match(line).groups()
    return (what, *(x and float(x) for x in n))


def readings(w, mid=1):
    """The trace's readings: (well timed, when, [pan, tilt, slider, zoom], turning)."""
    out = []
    for line in w.said(f"MOVE cam{mid} trace: "):
        for part in line.split("trace: ")[1].split(" | "):
            if part[0] not in "[{":
                f = part.split()
                out.append((not f[0].startswith("~"), float(f[0].lstrip("~")), [float(x) for x in f[1:5]], f[5]))
    return out


def near(got, want, by, what):
    assert abs(got - want) <= by, f"{what}: {got}, and it was {want:.2f} (within {by})"


def in_place(w, rows, how, early=6):
    """Every well-timed reading, (is it one, when, places), is of where the axes were
    within the time an answer may take (and from so many ms before its question)."""
    was = {round(t * 1000): p for t, p in w.m[1].hist}
    for good, t, places in rows:
        if good:
            k = round(t * 1000)
            span = [was[j] for j in range(k - early, k + round(position_log.LATE_S * 1000) + 6) if j in was]
            for i, axis in enumerate(position_log.AXES):
                low, high = min(p[i] for p in span), max(p[i] for p in span)
                assert low - 0.01 <= places[i] <= high + 0.01, \
                    f"{how}: at {t - 100:.2f} s it says {axis} {places[i]}; it was between {low:.2f} and {high:.2f}"


HOME, FAR = (12.4, -3.2, 102.0, -18000), (45.1, -8.0, 640.0, -4000)

# ---- 1. when it asks ----------------------------------------------------------
print("1. asking:")
w = Wire(on=False)
w.m[1].slots[2] = FAR
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(7)
assert not w.questions and not w.heard.lines, f"off, and it asked {len(w.questions)} times and wrote {w.heard.lines[:2]}"
w.log.set_on(True)
assert w.said("recording is ON") and not w.warned()
w.run(3)
assert not w.questions, f"nothing moves, and it asked {len(w.questions)} times"
w.send(pkt_goto_slot(1, 2, 2, 3))
w.m[1].slots[2] = HOME
start = w.now
w.run(6)
order = next(i for i, f in enumerate(w.frames) if f[6] == Cmd.GOTO_SLOT and i)
assert w.frames[order + 1][6] == Cmd.GET_POSITION, "the first question does not go out right behind the order"
stopped = next(t for t, p in w.m[1].hist if t > start + 0.5 and p == w.m[1].places())
last = max(t for t, _ in w.questions)
assert last < stopped + 0.45, f"it stood after {stopped - start:.2f} s, and was asked until {last - start:.2f} s"
per_s = len(w.questions) / (last - start)
assert 8 < per_s < 11.5, f"{per_s:.1f} questions a second"
w = Wire(n=3)
for m in (1, 2, 3):
    w.m[m].slots[2] = FAR
    w.send(pkt_goto_slot(m, 2, 2, 3))
w.run(1.5)
t0 = w.questions[0][0] + 0.2                    # each order asks once by itself
for m in (1, 2, 3):
    mine = [t for t, who in w.questions if who == m and t > t0]
    assert 3 <= len(mine) <= 6, f"cam{m} was asked {len(mine)} times in 1.3 s, of 13 for the three together"
print("   off: nothing; on: while it moves, ten a second for all of them   OK")

# ---- 2. a plain recall ---------------------------------------------------------
print("\n2. a recall, against what the axes did:")
for seed in range(6):
    w = Wire(seed=seed)
    m = w.m[1]
    m.slots[2] = FAR
    t0 = w.now
    w.send(pkt_goto_slot(1, 2, 2, 3))
    w.run(7)
    assert not w.warned(), f"nothing was wrong, and it warned: {w.warned()}"
    assert w.said()[0] == ("MOVE cam1 recall of position 3, pan/tilt speed 2 (60°/s, 120°/s²), "
                           "slider speed 3 (300 mm/s, 400 mm/s²)"), w.said()[0]
    assert w.said()[-1] == "MOVE cam1 stopped, at position 3", w.said()[-1]
    for i, axis in enumerate(("pan", "tilt", "slider", "zoom")):
        (line,) = w.told(axis)
        what, a, b, took, top = parsed(line)
        assert what == "recall of position 3", line
        near(a, HOME[i], (0.02, 0.02, 0.3, 10)[i], f"{axis} from")
        near(b, FAR[i], (0.006, 0.006, 0.006, 1)[i], f"{axis} to")
        still = next(t for t, p in m.hist if p[i] == m.places()[i])
        near(took, still - t0, 0.16, f"{axis} took")
        # It is a mean over a quarter of a second or a little more, on readings that
        # are 10 to 20 ms out.
        low, high = (max(abs(q[1][i] - p[1][i]) / n for p, q in zip(m.hist, m.hist[round(n * 1000):])) for n in (0.4, 0.25))
        assert 0.92 * low <= top <= 1.09 * high, f"{axis} top speed: {top}, and it was {low:.1f} to {high:.1f}"
        assert not ODD.search(line) and not re.search("ran on|let go", line), f"accused of something: {line}"
print(f"   {w.told('slider')[0][10:]}\n   from, to, how long, how fast                                  OK")

# ---- 3. faults -------------------------------------------------------------------
print("\n3. faults:")
for axis, i, by in (("slider", 2, 3.1), ("pan", 0, 0.6), ("zoom", 3, 400)):
    w = Wire()
    w.m[1].slots[2], w.m[1].beyond = FAR, (i, by)
    w.send(pkt_goto_slot(1, 2, 2, 3))
    w.run(9)
    (line,) = w.told(axis)
    got = re.search(rf"it went {NUM}.*? PAST its place and came back", line)
    assert got and line in w.warned(), f"{axis} went {by} past its place and nothing says so: {line}"
    near(float(got[1]), by, 0.05 * by + 0.03, f"{axis} past its place")
    assert len(w.warned()) == 1, w.warned()
print(f"   {line[10:]}")
w = Wire()                                      # a little is told as well, and is no fault
w.m[1].slots[2], w.m[1].beyond = FAR, (2, 0.3)
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(9)
assert re.search(r"; it went 0\.[123]\d mm past its place and came back", w.told("slider")[0]) and not w.warned(), w.told("slider")
w = Wire()
w.m[1].slots[2] = (12.4, -3.2, 640.0, -18000)
w.m[1].beyond, w.m[1].axes[2].crawl = (2, -12), 12.5      # it slows 12 mm early
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(9)
(line,) = w.told("slider")
crawled = next(t for t, p in w.m[1].hist if p[2] == 640.0) - next(t for t, p in w.m[1].hist if p[2] > 640 - 12)
near(float(re.search(rf"CREPT for the last {NUM} s", line)[1]), crawled, 0.5, "crept for")
def lands(m, i):                                # when an axis got to where it is, after the order
    return next(t for t, p in m.hist if p[i] == m.places()[i]) - 100
took = lands(w.m[1], 2)
# Slowly to its place because the pan has further to go, and all axes land together.
for later, crept in ((-0.6, True), (-0.1, False), (1.0, False)):
    w = Wire()
    m = w.m[1]
    m.beyond, m.axes[2].crawl, m.axes[0].top = (2, -12), 12.5, 6.0
    m.slots[2] = (12.4 + 6.0 * (took + later - 0.05), -3.2, 640.0, -18000)
    w.send(pkt_goto_slot(1, 2, 2, 3))
    w.run(9)
    assert abs(lands(m, 0) - lands(m, 2) - later) < 0.05, f"the scene: the pan lands {lands(m, 0) - lands(m, 2):.2f} s after the slider"
    assert bool(re.search("CREPT", w.told("slider")[0])) == crept, f"the pan lands {later} s after it: {w.told('slider')[0]}"
w = Wire()
w.m[1].slots[2], w.m[1].short = FAR, True
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(7)
assert w.warned() == ["MOVE cam1 stopped, and it is NOT at position 3"], w.warned()
w.heard.lines.clear()
w.m[1].short = False
w.m[1].slots[2] = w.m[1].places()
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(3)
assert w.said()[-1] == "MOVE cam1 did not move, at position 3" and not w.told("slider"), w.said()
def misses(w, slot, away=True):                 # it is sent there and stops 4 mm short: what is said of that
    if away:
        w.stick(1.0, pan=300, slider=500)
        w.run(2)
    w.m[1].short = True
    w.send(pkt_goto_slot(1, slot, 2, 3))
    w.run(6)
    w.m[1].short = False
    return w.warned().pop().split("NOT at ")[1]
w = Wire()
m = w.m[1]
m.slots[4] = FAR
w.run(1)
w.send(pkt_store_pos(1, 2))
w.run(1)
assert len(w.questions) == 1 and not w.said(), f"a position stored: asked {len(w.questions)} times, wrote {w.said()}"
told = misses(w, 2)
assert told == "position 3: slider 4.00 mm from where that was stored", told
assert misses(w, 2, away=False) == told, "and the second time not"
assert misses(w, 4) == "position 5", "nobody has told the app where that is"
w.send(pkt_goto_slot(1, 4, 2, 3))
w.run(4)
assert misses(w, 4) == told.replace("3", "5"), "it has been there since"
m.jog((0, 0, 400, 0))                           # another device takes it somewhere else and stores that
w.run(1)
m.jog((0, 0, 0, 0))
w.run(3)
m.store(2)
w.run(1)
assert misses(w, 2) == "position 3", "that is by how much it misses the old place"
for seed in range(4):                           # stored on the way, while the radio board draws its screen
    w = Wire(seed=seed)                         # and still has an answer from before that to pass on
    m = w.m[1]
    w.send(pkt_jog(1, 0, 0, 1000, 0, 2, 3))
    while Cmd.POSITION not in [cmd for cmd, _ in m.uart]:
        w.run(0.001)
    m.draws_till = w.now + 0.25
    w.stick(0.15, slider=1000, let_go=False)
    w.send(pkt_store_pos(1, 2))
    w.stick(1.0, slider=1000)
    w.run(2)
    gone = m.slots[2][2] - 102.0
    assert gone > 8, f"the scene: it had gone {gone:.1f} mm when that was stored"
    told = misses(w, 2)
    assert told.startswith("position 3: slider "), f"stored on the way: NOT at {told}"
    near(float(told.split()[3]), 4.0, 2.0, "stored on the way, and missed by")

tops = []
for seed in range(8):                           # over between two readings: nobody saw how fast it went
    w = Wire(seed=seed)
    w.m[1].axes[0].rate = 15
    w.run(0.012 * seed)
    w.send(pkt_move_rel(1, round(0.2 / STEP[0]), 0, 0, 0, 2))
    w.run(2)
    (line,) = w.told("pan")
    what, a, b, _, top = parsed(line)
    assert what == "a nudge" and 0.15 < b - a < 0.21 and (top is None or 0.3 < top < 5), line
    tops.append(top)
assert None in tops, f"the scene: it always saw how fast, {tops}"

# Stopped dead at full speed, and with a brake as hard as the mount's hardest, or harder.
# At the speeds a mount leaves the workshop with: at 60°/s two readings are 6° apart,
# and nobody could tell.
def workshop(seed):
    w = Wire(seed=seed)
    w.config.zm_preset = (40, 40)
    for a, top in zip(w.m[1].axes, (15, 15, 40, 711)):
        a.top = a.rate = top
    w.m[1].slots[2] = (32.4, -8.0, 250.0, -14000)
    return w
for axis, i, top in (("pan", 0, 15), ("slider", 2, 40), ("zoom", 3, 711)):
    for seed in range(4):
        w = workshop(seed)
        w.m[1].axes[i].dead = True
        w.send(pkt_goto_slot(1, 2, 4, 4))
        w.run(8)
        (line,) = w.told(axis)
        got = re.search(rf"it STOPPED DEAD from {NUM}.*? after {NUM} s", line)
        assert got and line in w.warned() and len(w.warned()) == 1, f"{axis} stopped dead, and: {line} {w.warned()}"
        near(float(got[1]), top, 0.2 * top, f"{axis}'s speed then")
        near(float(got[2]), lands(w.m[1], i), 0.2, f"{axis} stopped after")
print(f"   {line[10:]}")
for harder, said in ((1, False), (2, False), (8, True)):
    for seed in range(4):
        w = workshop(seed)
        for a in w.m[1].axes:
            a.rate *= harder
        w.send(pkt_goto_slot(1, 2, 4, 4))
        w.run(8)
        assert bool(w.warned()) == said, f"brakes at {harder} times the preset's rate: {w.warned() or w.told('slider')}"

for harder in (1, 40):                          # it sets off at full speed, and brakes as it should
    w = workshop(1)
    for a in w.m[1].axes:
        a.rate *= harder
    w.send(pkt_goto_slot(1, 2, 4, 4))
    w.run(0.3)
    for a in w.m[1].axes:
        a.rate /= harder
    w.run(8)
    got = re.search(rf"its speed JUMPED from 0 to {NUM} mm/s after 0\.[01] s", w.told("slider")[0])
    assert bool(got) == (harder > 1) == bool(w.warned()), w.told("slider")
near(float(got[1]), 40, 5, "the speed it set off at")
for seed in range(4):                           # a stick held to the end of the travel: it is meant to stop there
    w = workshop(seed)
    w.m[1].axes[2].end = 160
    w.run(4.0, lambda: w.send(pkt_jog(1, 0, 0, 1000, 0, 4, 4)))
    w.send(pkt_jog(1, 0, 0, 0, 0, 4, 4))
    w.run(3)
    (line,) = w.told("slider")
    got = re.search(rf"→ 160\.00 mm .*; it stopped dead from {NUM} mm/s after {NUM} s; let go after 4", line)
    assert got and not w.warned(), line
    near(float(got[1]), 40, 5, "its speed then")

# A place too near for the speed it has: no brake could have done it.
for ahead, excused in ((20, True), (150, False)):
    w = Wire()
    m = w.m[1]
    w.stick(1.5, slider=1000, let_go=False)
    m.slots[2] = (12.4, -3.2, round((m.axes[2].x + ahead) / STEP[2]) * STEP[2], -18000)
    m.beyond = None if excused else (2, 5)      # 300 mm/s takes 112 mm to stop from
    w.send(pkt_goto_slot(1, 2, 2, 3))
    w.run(5)
    (line,) = w.told("slider")[1:]
    got = re.search(rf"it went {NUM} mm (?:past|PAST) its place and came back(?:: at {NUM} mm/s with {NUM} mm)?", line)
    near(float(got[1]), max(p[2] for _, p in m.hist) - m.places()[2], 1.5, "past its place")
    assert bool(got[2]) == excused == (not w.warned()), f"{ahead} mm to go at 300 mm/s: {line}"
    if excused:
        near(float(got[2]), 300, 25, "its speed then")
        near(float(got[3]), ahead, 8, "what it had to go")
        print(f"   {line[10:]}")
print("   nor is it called a fault where it could not stop sooner         OK")

# ---- 4. taken over -----------------------------------------------------------------
print("\n4. another order on the way:")
w = Wire()
m = w.m[1]
m.slots.update({2: FAR, 4: HOME})
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(1.2)
at, v = m.axes[2].x, m.axes[2].v
w.send(pkt_goto_slot(1, 4, 2, 3))
w.run(7)
one, two = w.told("slider")
got = re.search(rf"then, at {NUM} mm/s, recall of position 5 took it over", one)
near(float(got[1]), v, 0.08 * v, "speed when it was taken over")
near(parsed(one)[2], at, 8, "where")
ran = max(p[2] for _, p in m.hist) - parsed(two)[1]
near(float(re.search(rf"first ran on {NUM} mm the other way", two)[1]), ran, 3, "ran on before it turned")
assert "PAST" not in two and not w.warned() and w.said()[-1] == "MOVE cam1 stopped, at position 5", two
assert re.search(r"after 1\.2\d s: recall of position 5", w.said("recall of position 5")[0]), w.said("after")
print(f"   {two[10:]}")

w = Wire()
m = w.m[1]
m.slots[2], m.soft = FAR, True
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(0.4)
w.stick(1.0, pan=-500)
w.run(5)
(slider,) = w.told("slider")                    # pan taken: the slider is given up with it
assert parsed(slider)[0] == "recall of position 3" and re.search(r"; without pan \(jog\) from 0\.[45] s on", slider), slider
near(parsed(slider)[2], m.places()[2], 0.006, "where the slider came to rest")
first, second = w.told("pan")
assert "jog took it over" in first and parsed(second)[0] == "jog", (first, second)
got = re.search(rf"let go after {NUM} s, and it stopped {NUM} s and {NUM}° later", second)
near(float(got[1]), 1.0, 0.1, "the stick was held")
near(float(got[2]), 30 / 120, 0.16, "it stopped after the stick was let go")
assert not w.warned() and not w.said("at position"), w.said("at position")
print(f"   {second[10:]}")

for by in (0, 5):                               # the zoom alone: the rest of the recall goes on, and is judged
    w = Wire()
    m = w.m[1]
    m.slots[2], m.beyond = FAR, by and (2, by)
    w.send(pkt_goto_slot(1, 2, 2, 3))
    w.run(0.4)
    w.stick(1.4, zoom=700)
    w.run(4)
    (slider,) = w.told("slider")
    assert parsed(slider)[2] == FAR[2] and re.search(r"; without zoom \(jog\) from 0\.[45] s on", slider), slider
    assert "took it over" in w.told("zoom")[0] and not w.said("another device"), w.said()
    assert w.warned() == ([slider] if by else []), f"the slider went {by} mm past its place: {w.warned()}"

for soft, gap in ((True, 0.3), (False, 0.03), (False, 0.06), (False, 0.12), (False, 0.2)):
    for seed in range(4):                       # the stick let go, and taken up again soon after
        w = Wire(seed=seed)
        w.m[1].soft = soft
        w.stick(0.8, slider=1000)
        w.run(gap)
        w.stick(0.6, slider=1000 if seed % 2 else -1000)
        w.run(4)
        told = w.told("slider")
        assert not ODD.search(" ".join(told)), f"a stick let go stops its axis: {told}"
        assert len(re.findall(r"\[\d\.\d\d let go of slider\]", " ".join(w.said()))) == 2, w.said()
        assert len(told) == 1 or not soft, f"it had not come to rest, so it is one jog: {told}"
w = Wire()                                      # the dial turned with the stick held: it speeds up as that says
for a in w.m[1].axes[:2]:
    a.top, a.rate = 6, 12
w.run(1.0, lambda: w.send(pkt_jog(1, 1000, 0, 0, 0, 1, 1)))
for a in w.m[1].axes[:2]:
    a.top, a.rate = 60, 120
w.run(1.0, lambda: w.send(pkt_jog(1, 1000, 0, 0, 0, 2, 1)))
w.send(pkt_jog(1, 0, 0, 0, 0, 2, 1))
w.run(3)
(line,) = w.told("pan")
assert parsed(line)[4] > 55 and not ODD.search(line), f"from speed 1 to speed 2 on the dial: {line}"
for wait in (0.02, 0.06, 0.12, 0.3):            # let go, and recalled at once: that stop was the stick's
    for seed in range(4):
        w = Wire(seed=seed, loss=0.3)
        w.m[1].slots[2] = FAR
        w.stick(1.0, slider=1000)
        w.run(wait)
        w.send(pkt_goto_slot(1, 2, 2, 3))
        w.run(7)
        assert not w.warned() and "mm/s, recall" not in w.told("slider")[0], f"recalled {wait} s after: {w.warned() or w.told('slider')[0]}"
w = Wire()                                      # a stick that goes quiet is let go of by the mount
w.run(1.0, lambda: w.send(pkt_jog(1, 0, 0, 500, 0, 2, 3)))
w.run(0.5)
w.m[1].rest()
w.run(3)
assert w.questions[-1][0] < w.now - 1.5, "a stick gone quiet, and the mount is asked for ever"
w.heard.lines.clear()
w.stick(0.5, slider=500)
w.run(2)
assert w.said()[0].startswith("MOVE cam1 jog of slider"), f"the next push of that stick is not this app's: {w.said()[:2]}"
w = Wire()                                      # turned round by a recall, and then given up for a stick
m = w.m[1]
m.slots.update({2: FAR, 4: HOME})
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(1.0)
w.send(pkt_goto_slot(1, 4, 2, 3))
w.run(1.6)
assert m.axes[2].v < -50, "the scene: the slider has not turned round"
w.stick(1.0, tilt=300)
w.run(3)
line = w.told("slider")[1]
assert parsed(line)[0] == "recall of position 5" and "without tilt (jog)" in line and not w.warned(), line
assert not ODD.search(line) and "other way" not in line, f"it was not on its way to where it stopped: {line}"
for seed in range(12):                          # three recalls before the first answer is back
    w = Wire(seed=seed)
    m = w.m[1]
    m.slots.update({2: FAR, 4: (15.0, -3.0, 110.0, -17000), 6: (-30.0, 15.0, 5.0, -12000)})
    m.dials = True
    w.send(pkt_goto_slot(1, 2, 1, 1))           # at speed 1: 6°/s, 12°/s²
    w.run(0.11)
    w.send(pkt_goto_slot(1, 6, 2, 3))
    w.run(0.2)
    w.send(pkt_goto_slot(1, 4, 1, 1))
    w.run(6)
    assert not w.warned(), f"seed {seed}: one recall's speed is held against another: {w.warned()}"
    for axis in ("pan", "slider"):
        assert [parsed(x)[0][-1] for x in w.told(axis)] in (list("375"), list("75")), f"seed {seed}: {w.told(axis)}"
for gap in (0.02, 0.04, 0.06, 0.08):            # two between two readings: the first is what the second begins with
    for seed in range(4):
        w = Wire(seed=seed)
        m = w.m[1]
        m.slots.update({2: FAR, 4: (11.0, -3.0, 90.0, -18500)})
        m.dials = True
        w.send(pkt_goto_slot(1, 2, 2, 3))       # off it goes at speeds 2 and 3, and has to come back at speed 1
        w.run(gap)
        w.send(pkt_goto_slot(1, 4, 1, 1))
        w.run(6)
        assert not w.warned(), f"two recalls {gap} s apart, seed {seed}: {w.warned()}"
        w = Wire(seed=seed)
        m = w.m[1]
        w.stick(1.5, slider=1000, let_go=False)
        m.slots.update({2: FAR, 4: (12.4, -3.2, round((m.axes[2].x + 300 * gap + 20) / STEP[2]) * STEP[2], -18000)})
        w.send(pkt_goto_slot(1, 2, 2, 3))
        w.run(gap)
        w.send(pkt_goto_slot(1, 4, 2, 3))
        w.run(5)
        assert re.search("could not stop sooner|first ran on", w.told("slider")[-1]) and not w.warned(), \
            f"to 20 mm ahead of it at 300 mm/s, {gap} s after another recall, seed {seed}: {w.told('slider')}"
w = Wire()                                      # CV Track drives the head while the slider is recalled
w.m[1].slots[2] = FAR
w.send(pkt_goto_slot(1, 2, 2, 3, 0x04))
w.stick(1.5, pan=100, tilt=50, mask=0x03)
w.run(4)
assert parsed(w.told("pan")[0])[0] == "CV Track" and parsed(w.told("slider")[0])[0] == "recall of position 3"
assert w.m[1].target == 2 and not w.said("another device"), "the target that stays is taken for a new recall"
w = Wire()                                      # and with a head that nobody drives, and that is elsewhere
w.m[1].slots[2] = FAR
w.send(pkt_goto_slot(1, 2, 2, 3, 0x04))
w.run(6)
assert parsed(w.told("slider")[0])[2] == FAR[2] and not w.warned() and not w.said("at position"), w.said()
w = Wire()                                      # it lets go of the head and takes it up at every step of the picture
ticks = iter(range(10 ** 6))
w.run(6, lambda: w.send(pkt_jog(1, 90 if next(ticks) % 3 else 0, 0, 0, 0, 2, 3, 0x03)))
assert len(w.questions) < 6 * 11 + 3, f"CV Track for 6 s: {len(w.questions)} questions"
assert len(w.said("CV Track")) < 12, w.said("CV Track")[:12]
w.send(pkt_jog(1, 0, 0, 0, 0, 2, 3, 0x03))
w.run(3)
assert len(w.told("pan")) == 1 and not ODD.search(w.told("pan")[0]), w.told("pan")
w = Wire()
w.m[1].look_at = True
w.send(pkt_start_slide(1, 1, 3))
w.run(1)
w.send(pkt_e_stop(1))
w.run(2)
(line,) = w.told("slider")
assert parsed(line)[0] == "slide ▶" and re.search(r"at \d+ mm/s, an E-STOP took it over", line), line
w.send(pkt_start_slide(1, 1, 3))                # on a slide its stick is not heard, and after an E-STOP it is
w.run(1)
w.send(pkt_e_stop(1))
w.run(0.05)
w.stick(0.3, slider=500)
w.run(3)
assert parsed(w.told("slider")[-1])[0] == "jog" and not w.said("no order"), w.told("slider")
w.stick(0.5, slider=500)                        # and a stick held through one is a new order after it
w.send(pkt_jog(1, 0, 0, 500, 0, 2, 3))
w.run(0.3)
w.send(pkt_e_stop(1))
w.heard.lines.clear()
w.stick(0.5, slider=500)
w.run(3)
assert w.said("jog of slider"), w.said()[:4]
w = Wire()
for _ in range(3):
    w.send(pkt_move_rel(1, 0, 0, 800, 0, 2))
    w.run(1.5)
assert [parsed(x)[0] for x in w.told("slider")] == ["a nudge"] * 3 and not w.warned(), w.told("slider")
near(parsed(w.told("slider")[2])[2], 102 + 15, 0.02, "after three nudges of 5 mm")

# An arrow is about its own axis: whatever else is on its way goes on, and is told as if nothing
# had been.  With them the operator aims at the next place of a subject that is being taught,
# while the slider is still on its way there (2026-12-25).
def arrow(w, pan=0.0, tilt=0.0, slider=0.0, zoom=0):
    w.send(pkt_move_rel(1, *(round(x / s) for x, s in zip((pan, tilt, slider, zoom), STEP)), 2))
def quiet(w):
    assert not (w.warned() or w.said("no order") or w.said("another device") or w.said("nothing moved")), w.said()
w = Wire()
w.run(0.3)
w.send(pkt_add_subject_start(1, 2, "Choir"))
w.run(0.8)
arrow(w, pan=10)
w.run(0.3)
arrow(w, tilt=-5)
w.run(5)
(slider,), (pan,), (tilt,) = map(w.told, ("slider", "pan", "tilt"))
assert parsed(slider)[0] == "to the next aim at subject 3" and parsed(pan)[0] == "a nudge", (slider, pan)
assert abs(parsed(slider)[1] - 102) < 1 and parsed(slider)[2] == 800, slider
near(parsed(pan)[2] - parsed(pan)[1], 10, 0.02, "the pan's arrow")
near(parsed(tilt)[2] - parsed(tilt)[1], -5, 0.02, "the tilt's arrow")
assert ";" not in slider + pan + tilt, f"none of them has anything to do with another: {slider, pan, tilt}"
assert w.said("subject 3")[0] == "MOVE cam1 to the next aim at subject 3, slider speed 2 (100 mm/s, 200 mm/s²)", w.said("subject 3")[0]
quiet(w)
w.heard.lines.clear()
w.send(pkt_add_subject_set_b(1))                # the second aim is in: on to the third place
w.run(0.5)
w.stick(0.5, pan=300)                           # aimed with the stick this time
w.run(5)
(slider,) = w.told("slider")
assert parsed(slider)[0] == "to the next aim at subject 3" and parsed(slider)[2] == 402.5 and ";" not in slider, slider
quiet(w)
w.heard.lines.clear()
w.send(pkt_add_subject_set_b(1))                # and with the third nothing is on its way any more
w.run(3)
assert not w.said(), w.said()
w = Wire()                                      # at the speed on the dial, as this app has just set it
w.run(0.3)
w.send(pkt_set_active_preset(1, AxisGroup.SLIDER_ZOOM, 3))
w.send(pkt_add_subject_start(1, 2, "Choir"))
w.run(0.5)
assert w.said("subject 3") == ["MOVE cam1 to the next aim at subject 3, slider speed 3 (300 mm/s, 400 mm/s²)"], w.said()
w.send(pkt_switch_subject(1, 0))                # another subject chosen after all: the slider comes to rest
w.run(4)
(slider,) = w.told("slider")
assert parsed(slider)[2] < 700 and re.search(r"; without pan\+tilt \(a turn to subject 1\) from 0\.[45] s on$", slider), slider
quiet(w)
w = Wire()                                      # an arrow of nothing
arrow(w)
w.run(1)
assert not w.said(), w.said()
w = Wire()                                      # two axes by their arrows, and then a stick for the head
w.run(0.3)
arrow(w, pan=30, slider=300)
w.run(0.4)
w.stick(0.6, tilt=300)
w.run(4)
(slider,), (pan,) = w.told("slider"), w.told("pan")
assert ";" not in slider and re.search(r"; without tilt \(jog\) from 0\.[345] s on", pan), (slider, pan)
near(parsed(slider)[2], 402, 0.02, "the slider's arrow")
quiet(w)
for at, others in ((dict(tilt=3), ("pan", "slider")), (dict(zoom=900), ())):    # a recall is one thing
    w = Wire()
    m = w.m[1]
    m.slots[2] = FAR
    w.send(pkt_goto_slot(1, 2, 2, 3))
    w.run(0.6)
    arrow(w, **at)
    w.run(5)
    (axis,) = at
    for other in others:
        assert re.search(rf"; without {axis} \(a nudge\) from 0\.[567] s on", *w.told(other)), w.told(other)
    near(parsed(w.told("slider")[0])[2], m.places()[2], 0.006, "where the slider came to rest")
    assert (m.places()[2] == FAR[2]) == (not others), f"the scene: the slider is at {m.places()[2]}"
    assert parsed(w.told(axis)[-1])[0] == "a nudge" and not w.warned(), (w.told(axis), w.warned())
for after in (0.1, 0.3):                        # the slider's arrow, and at once its stick: that has it
    w = Wire()
    w.run(0.3)
    arrow(w, slider=300)
    w.run(after)
    w.stick(1.0, slider=-500)
    w.run(3)
    assert "jog took it over" in w.told("slider")[0] and parsed(w.told("slider")[-1])[0] == "jog", w.told("slider")
    quiet(w)
# The first moment after an order, before the mount has said what it is doing: a short press on the slider's
# stick.  A slide has the slider and does not hear it; anything else is over with it.
def turn(w):
    w.send(pkt_switch_subject(1, 0))
    w.run(3)
def teach(w, sets=0):
    w.send(pkt_add_subject_start(1, 2, "Choir"))
    for _ in range(sets):
        w.run(4)
        w.send(pkt_add_subject_set_b(1))
def slide(w, seconds=0.0):
    w.send(pkt_start_slide(1, 1, 3))
    w.run(seconds)
soon = lambda w: w.run(0.02)
for what, hears, *orders in (
        ("a slider's arrow",                     True,  lambda w: arrow(w, slider=300)),
        ("... with a subject: that is a slide",  False, turn, lambda w: arrow(w, slider=300)),
        ("... which a pan's arrow has ended",    True,  turn, lambda w: arrow(w, pan=5), soon, lambda w: arrow(w, slider=300)),
        ("... or a new one being taught",        True,  turn, teach, soon, lambda w: arrow(w, slider=-30)),
        ("a slide",                              False, slide),
        ("a recall on a slide",                  True,  lambda w: slide(w, 1.0), lambda w: w.send(pkt_goto_slot(1, 2, 2, 3))),
        ("a pan's arrow after a slide",          True,  lambda w: slide(w, 5.0), lambda w: arrow(w, pan=5)),
        ("to the far end, to be aimed at again", True,  teach),
        ("to the third place",                   False, lambda w: teach(w, 1))):
    w = Wire()
    m = w.m[1]
    m.look_at, m.slots[2] = True, FAR
    w.run(0.3)
    for order in orders:
        order(w)
    m.status = lambda: None                     # its next STATUS takes a while
    w.run(0.03)
    was = m.axes[2].want
    w.stick(0.2, slider=-500)
    assert (m.axes[2].want != was) == hears, f"the scene: {what}: {m.axes[2].want}"
    del m.status
    w.run(6)
    assert any(parsed(x)[0] == "jog" for x in w.told("slider")) == hears, (what, w.told("slider"))
    assert not w.warned(), (what, w.warned())
w = Wire()                                      # it stops dead at the speed of its own dial, whatever the pan's arrow says
m = w.m[1]
m.axes[2].dead, m.axes[2].top, m.axes[2].rate = True, 40, 40
w.run(0.3)
w.send(pkt_move_rel(1, 0, 0, round(60 / STEP[2]), 0, 4))
w.run(1)
w.send(pkt_move_rel(1, round(3 / STEP[0]), 0, 0, 0, 3))
w.run(4)
assert w.warned() == w.told("slider") and re.search("STOPPED DEAD from (3[5-9]|4[0-5]) mm/s", w.told("slider")[0]), w.told("slider")
w = Wire()                                      # and a slide goes on without the head, by an arrow too
w.m[1].look_at = True
w.run(0.3)
w.send(pkt_start_look_at_move(1, 0, 1, 3))
w.run(1.0)
arrow(w, pan=8)
w.run(6)
(slider,) = w.told("slider")
assert parsed(slider)[2] == 800 and "slide ▶ on subject 1" in slider and "; without pan (a nudge)" in slider, slider
assert [parsed(x)[0] for x in w.told("pan")] == ["following subject 1", "a nudge"], w.told("pan")
quiet(w)
w = Wire()                                      # with another subject chosen on the way it is judged all the same
m = w.m[1]
m.look_at, m.beyond = True, (2, 5)
m.slide = lambda right, subject=0xFF, was=m.slide: (was(right, subject), setattr(m, "sets_off", (m.sets_off[0], 795.0)))
w.run(0.3)
w.send(pkt_start_look_at_move(1, 0, 1, 3))
w.run(1.0)
w.send(pkt_switch_subject(1, 1))
w.run(0.2)
m.axes[2].goals = [800.0, 795.0]
w.run(6)
assert w.warned() == w.told("slider") and re.search(r"it went (4\.9|5\.0)\d mm PAST its place", w.told("slider")[0]), w.told("slider")
print("   an arrow is about its own axis; a subject being taught         OK")
print("   its speed then, how far it ran on, and what the others did      OK")

# With a subject: the head follows it, and is sent to it when nothing slides.
w = Wire()
m = w.m[1]
m.look_at, m.axes[0].x, m.axes[1].x = True, 40.0, 0.0
w.run(0.3)                                      # its first STATUS comes in
w.send(pkt_switch_subject(1, 0))
w.run(3)
assert parsed(w.told("pan")[0])[:3] == ("a turn to subject 1", 40.0, 30.0) and not w.warned(), w.told("pan")
w.send(pkt_set_active_preset(1, AxisGroup.PAN_TILT, 3))         # it goes at the speed on the dial
w.send(pkt_switch_subject(1, 1))
w.run(3)
turns = [x[10:] for x in w.said(" a turn to subject") if ": " not in x]
assert turns == ["a turn to subject 1, pan/tilt speed 2 (60°/s, 120°/s²)",          # as its STATUS has it
                 "a turn to subject 2, pan/tilt speed 3 (30°/s, 60°/s²)"], turns    # as this app has just set it
w.heard.lines.clear()
w.send(pkt_start_look_at_move(1, 0, 1, 3))
w.run(1.0)
w.send(pkt_set_active_preset(1, AxisGroup.SLIDER_ZOOM, 2))
w.run(5)
assert [parsed(x)[0] for x in w.told("slider") + w.told("pan")] == ["slide ▶ on subject 1", "following subject 1"], w.said()
assert not w.said("another device") and re.search(r"\[1\.0\d slider speed 2\]", " ".join(w.said())), w.said()[:3]

# It comes to rest first, turns the head, and then sets off: one slide.  It has the
# slider, whatever that one's stick says, until it is over.
for seed in range(16):
    for held in (0.8, 2.3 + 0.02 * seed, 6.0):
        w = Wire(seed=seed)
        m = w.m[1]
        m.look_at, m.aims, m.slots[2] = True, 1.2, FAR
        w.send(pkt_goto_slot(1, 2, 2, 3))
        w.run(1.0)
        w.send(pkt_start_look_at_move(1, 0, 0, 3))
        w.run(0.9)
        assert m.sets_off and not m.axes[2].v, "the scene: it should stand, and wait for the head"
        w.stick(held, slider=600)
        w.run(5)
        slides, jogs = w.told("slider")[1:2], w.told("slider")[2:]
        assert parsed(*slides)[0] == "slide ◀ on subject 1", w.told("slider")
        assert len(jogs) == (held > 1) or 2 < held < 3, w.told("slider")
        assert not w.said("no order") and not w.said("another device") and not w.warned(), w.told("slider")
        if held < 1:
            near(parsed(*slides)[2], 5, 0.02, "the slide's end")

def parked(subject=0):                          # a mount whose head has been sent to a subject
    w = Wire()
    m = w.m[1]
    m.look_at, m.slots[2] = True, FAR
    w.run(0.3)
    w.send(pkt_switch_subject(1, subject))
    w.run(4)
    w.heard.lines.clear()
    return w, m
w, m = parked()                                 # the slider by hand: the head follows the subject
w.stick(1.5, slider=500)
w.run(3)
assert [parsed(x)[0] for x in w.told("slider") + w.told("pan")] == ["jog", "following subject 1"], w.said("cam1 pan")
w, m = parked()                                 # and with the head still on its way to the next one
w.send(pkt_switch_subject(1, 1))
w.run(0.4)
w.stick(1.5, slider=500)
w.run(3)
assert [parsed(x)[0] for x in w.told("pan")] == ["a turn to subject 2", "following subject 2"] and not w.warned(), w.told("pan")
w.send(pkt_start_look_at_move(1, 1, 0, 3))      # on a slide the tracker turns it, at no speed of the dial's
w.run(1.0)
w.send(pkt_switch_subject(1, 0))
w.run(4)
assert w.said("a turn to subject 1")[0].endswith(" s: a turn to subject 1"), w.said("a turn to subject 1")[0]
w, m = parked()                                 # head and slider by hand: then the head is the stick's
w.stick(1.0, pan=300, slider=500)
w.run(3)
assert [parsed(x)[0] for x in w.told("pan") + w.told("slider")] == ["jog", "jog"], w.said("cam1 pan")
w, m = parked()                                 # a STATUS from before the order comes in after it
was = m.sent
w.send(pkt_switch_subject(1, 1))
w.at(w.now + 0.003, w.deliver, Packet(1, 1, Cmd.STATUS, was))
w.run(0.05)
assert w.log._mounts[1].subject == 1, "the subject it was just sent to is forgotten"
w, m = parked()                                 # a recall given up for a subject: the slider stops as hard as that dial has it
m.axes[2].top, m.axes[2].rate = 40, 40
w.send(pkt_goto_slot(1, 2, 2, 4))
w.run(1.5)
m.axes[2].rate = 800
w.send(pkt_set_active_preset(1, AxisGroup.PAN_TILT, 3))
w.send(pkt_switch_subject(1, 0))
w.run(4)
assert not w.warned() and "without pan+tilt (a turn to subject 1)" in w.told("slider")[0], w.told("slider")
print("   slides, subjects and the speed dials by their names             OK")

# ---- 5. from somewhere else ----------------------------------------------------------
print("\n5. an order this app never saw:")
for run, by in ((0, "another device"), (STATUS_RUN_POSITIONS, "the mount's own run")):
    w = Wire()
    m = w.m[1]
    m.slots[2], m.run = FAR, run
    w.run(0.5)
    w.heard.lines.clear()
    m.goto(2)
    w.run(7)
    assert w.said()[0] == f"MOVE cam1 recall of position 3 from {by}", w.said()[0]
    assert parsed(w.told("slider")[0])[2] == FAR[2] and w.said()[-1] == "MOVE cam1 stopped, at position 3"
    assert not w.warned(), w.warned()
w = Wire()
m = w.m[1]
w.run(0.5)
m.jog((0, 0, 700, 0), 15)
w.run(1.5)
m.jog((0, 0, 0, 0), 15)
w.run(3)
assert w.said()[0] == "MOVE cam1 a jog from another device" and len(w.told("slider")) == 1, w.said()[:2]
assert parsed(w.told("slider")[0])[0] == "a jog from another device"
assert not w.m[1].axes[2].v and w.questions[-1][0] < w.now - 1.5, "it goes on asking"
w = Wire()                                      # ours, and then theirs on top of it
m = w.m[1]
m.slots.update({2: FAR, 4: HOME})
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(1.0)
m.goto(4)
w.run(7)
assert "recall of position 5 from another device took it over" in w.told("slider")[0], w.told("slider")
assert w.said()[-1] == "MOVE cam1 stopped, at position 5" and not w.warned(), (w.said()[-1], w.warned())
w = Wire()                                      # two of theirs, one soon after the other
m = w.m[1]
m.slots.update({2: FAR, 4: HOME})
w.run(0.5)
m.goto(2)
w.run(0.35)
m.goto(4)
w.run(6)
assert [parsed(x)[0] for x in w.told("slider")] == [f"recall of position {n} from another device" for n in (3, 5)], w.told("slider")
w = Wire()                                      # ours, and then their stick: it is not a recall that failed
m = w.m[1]
m.slots[2] = FAR
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(1.0)
m.jog((-400, 0, 0, 0))
w.run(1.0)
m.jog((0, 0, 0, 0))
w.run(4)
assert "a jog from another device took it over" in w.told("pan")[0] and not w.warned(), (w.told("pan"), w.warned())
w = Wire()                                      # the mount's own run between the two ends, on a subject
m = w.m[1]
m.look_at, m.run = True, STATUS_RUN_LOOK_AT
w.run(0.5)
m.slide(1, 2)
w.run(6)
m.slide(0, 2)
w.run(6)
assert [parsed(x)[0] for x in w.told("slider")] == [f"slide {a} on subject 3 from the mount's own run" for a in "▶◀"], w.told("slider")
assert not w.warned() and "by no order" not in " ".join(w.said()), w.said()
w = Wire(on=False)                              # switched on while the mount still names an old target
m = w.m[1]
m.slots[2], m.target = FAR, 2
w.log.set_on(True)
w.run(1)
w.stick(0.5, slider=500)
w.run(3)
assert not w.said("recall") and not w.warned() and len(w.told("slider")) == 1, w.said()
w.log.set_on(False)                             # and off and on again with the stick held
w.send(pkt_jog(1, 0, 0, 500, 0, 2, 3))
w.run(0.2)
w.log.set_on(True)
w.log.set_on(False)
w.send(pkt_jog(1, 0, 0, 0, 0, 2, 3))
w.run(1)
w.log.set_on(True)
w.heard.lines.clear()
w.stick(0.5, slider=500)
w.run(3)
assert w.said()[0].startswith("MOVE cam1 jog of slider"), w.said()[:2]
print("   recalls, the mount's own run, a stick elsewhere                 OK")

# ---- 6. a poor link --------------------------------------------------------------------
print("\n6. frames lost and late:")
worst = 0
for seed in range(12):
    w = Wire(seed=seed, loss=0.12, late=0.03)
    w.m[1].slots[2] = FAR
    t0 = w.now + 0.0005
    w.send(pkt_goto_slot(1, 2, 2, 3))
    w.run(9)
    assert len(readings(w)) > 15, f"seed {seed}: only {len(readings(w))} readings"
    in_place(w, [(good, t0 + t, p) for good, t, p, _ in readings(w)], f"seed {seed}")
    (line,) = w.told("slider")
    worst = max(worst, parsed(line)[4] / 300)
    assert not re.search("PAST|CREPT", line) and not w.warned(), f"seed {seed}: {line} {w.warned()}"
assert worst < 1.12, f"the top speed reads {worst:.2f} times what it was"

# Any one frame lost.  The worst is the acknowledgement of a question whose answer
# waits for the screen: the next question has been acknowledged before that answer.
for drop in range(1, 56):
    w = Wire()
    w.m[1].slots[2], w.drop = FAR, (drop,)
    t0 = w.now + 0.0005
    w.send(pkt_goto_slot(1, 2, 2, 3))
    w.run(1.8)
    w.log.set_on(False)
    assert w.passed >= 55, f"only {w.passed} frames came, so not all of them have been lost"
    in_place(w, [(good, t0 + t, p) for good, t, p, _ in readings(w)], f"without frame {drop}")
    late = [r[1] for r in readings(w) if not r[0]]
    assert len(late) <= 4, f"without frame {drop}: {len(late)} readings count as late, at {late}"

# Two lost around an order.  With an answer, and one acknowledgement of the question the
# order brings, the next answer is that one's: it isn't of a place from before the order.
def slides(gap, *drop):
    w = Wire()
    w.m[1].slots[2], w.drop = FAR, drop
    w.send(pkt_start_slide(1, 1, 3))
    w.run(0.8 + gap)
    before = w.passed
    w.send(pkt_goto_slot(1, 2, 2, 3))
    w.run(0.5)
    w.log.set_on(False)
    return w, before
for gap in (0.0, 0.03, 0.06):
    n = slides(gap)[1]
    for a in range(n - 5, n + 4):
        for b in range(a + 1, a + 5):
            w, _ = slides(gap, a, b)
            in_place(w, w.rows, f"{gap} without frames {a} and {b}")
            assert not w.said("no order") and not w.warned(), f"{gap} without frames {a} and {b}: {w.said('no order')}{w.warned()}"

w = Wire(seed=1)                                # and three questions in a row
w.m[1].slots[2] = FAR
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(0.8)
w.loss = 1.0
w.run(0.3)
w.loss = 0.0
w.run(6)
asked = [t for t, _ in w.questions]
for good, t, *_ in readings(w):
    assert min(abs(asked[0] + t - 0.0005 - a) for a in asked) < 0.012, f"a reading at {t} that nobody asked for"
gaps = [b[1] - a[1] for a, b in zip(readings(w), readings(w)[1:])]
assert 0.35 < max(gaps) < 0.45, f"no such gap: {gaps}"
late = [r[1] for r in readings(w) if not r[0] and 0.8 < r[1] < 5]
assert len(late) <= 1, f"the readings after it stay out of time: {late}"

w = Wire()                                      # a radio board that acknowledges nothing: places, and no times
m = w.m[1]
m.slots[2], m.once = FAR, True
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(8)
what, start, end, took, _ = parsed(w.told("slider")[0])
assert (what, end) == ("recall of position 3", FAR[2]) and w.said()[-1] == "MOVE cam1 stopped, at position 3", w.said()
assert 2.2 < took < 3.0 and not any(good for good, *_ in readings(w)) and not w.warned(), (took, readings(w)[:3], w.warned())
for i in range(12):                             # the last answers of a move: it may have been there all along
    w = Wire(seed=i)
    w.m[1].slots[2] = FAR
    w.send(pkt_goto_slot(1, 2, 2, 3))
    w.run(2.0 + 0.05 * i)                       # the slider lands after 2.5 s
    w.loss = 1.0
    w.run(1.5)
    w.loss = 0.0
    w.run(5)
    assert w.said()[-1] == "MOVE cam1 stopped, at position 3" and not w.warned(), f"unheard from {2 + 0.05 * i:.2f} s on: {w.warned()}"
for k in range(1, 9):                           # and one that never came, before the next move
    w = Wire()
    m = w.m[1]
    m.slots.update({2: FAR, 4: HOME})
    w.send(pkt_goto_slot(1, 2, 2, 3))
    w.run(4)
    w.log._mounts[1].asked = {7: [w.now - 0.05, 2]}
    w.drop = (w.passed + k,)
    w.send(pkt_goto_slot(1, 4, 2, 3))
    w.run(4)
    assert not w.said("no order") and len(w.told("slider")) == 2, f"its answer goes to an old question: {w.said('no order')}"
print(f"   every well-timed reading is where the axis was; top speed at most {100 * worst - 100:.0f}% over   OK")

# By hand, a reading every 0.1 s: how fast the slider went when another order came, and
# at most.  That is what a jolt, or a place it went past, is judged by.
def slider(what, preset, readings, t0=0.0):
    leg = position_log.Leg(2, what, True, t0, preset)
    for r in readings:
        leg.add(*r)
    return leg
def handed(n, at, v=20, preset=(100, 40), fast0=0.0):
    leg = slider("one", preset, [(k / 10, v * k / 10, 0.03, True) for k in range(n)])
    leg.fast0, other = fast0, slider("other", (5, 5), [], at)
    leg.add(at + 0.06, v * at, 0.03, True)      # the reading that shows the other order has it
    leg.hand_over(other)
    return other.v0, other.fast0, other.harder
for how, got, want in (
        ("seen up to then: a reading lags 0.25 s behind", handed(11, 1.0), (20, 20 + 0.25 * 40, 80)),
        ("not seen for the last 0.5 s",                   handed(6, 1.0), (20, 20 + 0.75 * 40, 100)),
        ("no faster than its dial",                       handed(11, 1.0, 40, (40, 40)), (40, 40, 80)),
        ("unless it came in faster",                      handed(11, 1.0, 43, (10, 10)), (43, 43, 86)),
        ("seen once: from the speed it came in with",     handed(1, 0.5, fast0=30), (0, 30 + 0.5 * 40, 100))):
    for a, b, what in zip(got, want, ("its speed", "at most", "its hardest brake")):
        near(a, b, 0.01, f"{how}: {what}")
STEADY = [(k / 10, 4.0 * k, 0.03, True) for k in range(11)]
leg = slider("a recall", (40, 40), STEADY + [(1.01, 40.3, 0.03, False)])        # two questions in a row
leg.fast0, leg.before = 40, [(-0.2, -8.0, 0.03), (-0.1, -4.0, 0.03)]
assert "STOPPED DEAD from 40 mm/s" in leg.tell()[0] and leg.tell()[1], leg.tell()
leg = slider("a recall", (40, 40), [(t, x + 1.2 * (t == 0.5), *r) for t, x, *r in STEADY])       # one 30 ms out
near(leg._top(leg._speeds(leg.pts)), 40, 0.01, "one reading out of time, and the top speed")
leg = slider("a recall", (100, 40), [(t, 20 * t * t if t < 1.5 else 60 - 60 * (2 - t) ** 2, 0.01, t < 2)
                                     for t in (k / 10 for k in range(21))])
assert not leg.tell()[1], f"up to 60 mm/s and braked at once, at twice that: {leg.tell()[0]}"
print("   how fast it went when the next order came, and at most          OK")

# ---- 7. left alone ------------------------------------------------------------------------
print("\n7. a limit find, and a mount that goes silent:")
w = Wire()
m = w.m[1]
m.finding = True
m.axes[3].want = 3200
w.run(3)
assert not w.questions and not w.heard.lines, f"a limit find is recorded: {w.said()[:2]}"
m.finding, m.axes[3].want = False, 0
w.run(1)
w.heard.lines.clear()
m.slots[2] = FAR
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(0.6)
m.mute = True
w.run(6)
assert w.said("has not answered for 3 s"), w.said()[-1]
n = len(w.questions)
w.run(5)
assert len(w.questions) == n, "it goes on asking a mount that does not answer"
m.mute = False
w.run(1)
w.heard.lines.clear()
m.slots[2] = HOME
w.send(pkt_goto_slot(1, 2, 2, 3))
w.run(7)
assert w.said()[-1] == "MOVE cam1 stopped, at position 3", "answering again, it is not recorded again"
w.send(pkt_goto_slot(1, 2, 2, 3))
w.m[1].slots[2] = FAR
w.run(1)
w.log.set_on(False)
n = len(w.questions)
w.run(3)
assert len(w.questions) == n and w.said("switched off") and w.said()[-1] == "MOVE recording is off", w.said()[-2:]
print("   not asked during a find; given up after 3 s; off is off         OK")

# The dials' numbers are the firmware's, and so is what the recorder makes of them.
motion = (REPO / "firmware/teensy41_mount_ts3/MountMotion.h").read_text()
micro, gear, full = (float(re.search(rf"#define {n}\s+([\d.]+)", motion)[1])
                     for n in ("MICROSTEPS_ZOOM", "GEAR_RATIO_ZOOM", "MOTOR_DEG_PER_STEP_SZ"))
near(position_log.ZOOM_STEPS, micro * gear / full, 0.001, "zoom steps to a degree of its motor")
plan = (REPO / "firmware/shared/move_plan.h").read_text()
harder, stop_s = (float(re.search(rf"\b{n}\s*=?\s*([\d.]+)", plan)[1]) for n in ("PLAN_HARDER", "PLAN_STOP_S"))
for v, a in ((5, 10), (40, 10)):
    near(position_log.Leg(0, "", True, 0, (v, a))._hardest(v), harder * max(a, v / stop_s), 0.001, "its hardest brake")

# ---- 8. the setting and the bridge ------------------------------------------------------------
print("\n8. the setting:")
from config import mount_config
with tempfile.TemporaryDirectory() as d:
    mount_config.CONFIG_FILE = pathlib.Path(d) / "config.json"
    cfg = mount_config.load_config()
    assert cfg.log_moves is False, "on without being asked for"
    cfg.log_moves = True
    mount_config.save_config(cfg)
    assert mount_config.load_config().log_moves is True, "it is not kept"
    raw = json.loads(mount_config.CONFIG_FILE.read_text())
    del raw["log_moves"]
    mount_config.CONFIG_FILE.write_text(json.dumps(raw))
    assert mount_config.load_config().log_moves is False, "a file from before it does not read as off"

    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import QObject
    app = QApplication.instance() or QApplication([])
    from comms.bridge import Bridge
    from comms.mount_manager import MountManager
    from ui.dialogs.config_dialog import ConfigDialog
    bridge = Bridge()
    mm = MountManager(bridge)
    cfg.log_moves = False
    dlg = ConfigDialog(cfg, mm, bridge)
    assert not dlg._moves_check.isChecked()
    dlg._moves_check.setChecked(True)
    dlg._apply()
    assert cfg.log_moves is True, "OK does not take the box"
    dlg.close()
    dlg.deleteLater()

    from ui.main_window import MainWindow
    grid = types.SimpleNamespace(**{n: lambda *a: None for n in ("set_focus_buttons", "set_has_slider", "set_look_at_mode")})
    main = types.SimpleNamespace(
        _config=cfg, _bridge=types.SimpleNamespace(connected=True), _grid=grid, _mm=mm, _active_la_subject={},
        _nudge_overlay=types.SimpleNamespace(set_focus_button=lambda *a: None),
        _conn_snapshot=(cfg.bridge_mode, cfg.bridge_host, cfg.bridge_tcp_port, cfg.bridge_port))
    MainWindow._on_config_accepted(main)
    assert mm._moves._on and mm._moves_timer.isActive() and mm._moves_timer.interval() == 100, "OK does not switch it on"
    cfg.log_moves = False
    MainWindow._on_config_accepted(main)
    assert not mm._moves._on and not mm._moves_timer.isActive(), "OK does not switch it off"
    assert "mm.set_log_moves(config.log_moves)" in (REPO / "pc_app/main.py").read_text(), "the app does not start with it"

    # The bridge: told of every frame once it is written, in order, and nothing the
    # listener does stops the next one.
    class Port:
        alive = True
        def __init__(self): self.out = []
        def write(self, b): self.out.append((time.perf_counter(), b))
        def read(self, *a): time.sleep(0.01); return b""
        def close(self): self.alive = False
    port, told = Port(), []
    def listener(frame, t):
        told.append((t, frame))
        raise RuntimeError("whatever goes wrong in a listener")
    bridge.on_sent(listener)
    logging.getLogger("comms.bridge").setLevel(logging.CRITICAL)
    bridge._start(port)
    sent = [pkt_jog(1, i, 0, 0, 0) for i in range(5)]
    for f in sent:
        bridge.send(f)
    end = time.monotonic() + 3
    while len(told) < 5 and time.monotonic() < end:
        time.sleep(0.01)
    bridge.send_immediate(pkt_e_stop(1))
    assert [f for _, f in told[:5]] == sent and told[5][1][6] == Cmd.E_STOP, f"told of {len(told)} of the 6 frames"
    for (t, f), (at, b) in zip(told, port.out):
        assert f == b and 0 <= t - at < 0.05, "not told when it was written"
    assert not bridge._lock.locked() if hasattr(bridge._lock, "locked") else True
    bridge.disconnect()

    # What has come in over USB is passed on there and then.  pyserial waits until it
    # has every byte it is asked for, or for the timeout: 0.1 s on every answer.
    from comms.bridge import _SerialTransport
    class Usb:
        is_open, timeout = True, 0.1
        def __init__(self): self.had = b""
        @property
        def in_waiting(self):
            if not self.is_open:
                raise TypeError("argument must be an int, or have a fileno() method")
            return len(self.had)
        def read(self, n):
            end = time.perf_counter() + self.timeout
            while len(self.had) < n and time.perf_counter() < end:
                time.sleep(0.0005)
            out, self.had = self.had[:n], self.had[n:]
            return out
        def close(self): self.is_open = False
    usb = _SerialTransport.__new__(_SerialTransport)
    usb._s, usb._alive = Usb(), True
    usb._s.had = bytes(range(30))
    t = time.perf_counter()
    assert usb.read(256) == bytes(range(30)) and time.perf_counter() - t < 0.05, "30 bytes are in, and it waits for more"
    usb._s.had = bytes(300)
    assert len(usb.read(256)) == 256 and len(usb.read(256)) == 44, "more than it asks for at once is lost"
    threading.Timer(0.02, lambda: setattr(usb._s, "had", b"x")).start()
    t = time.perf_counter()
    assert usb.read(256) == b"x" and time.perf_counter() - t < 0.08, "the first byte to come is not passed on"
    assert usb.read(256) == b"" and usb.alive, "nothing comes in, and the port counts as dead"
    usb._s.close()
    assert usb.read(256) == b"" and not usb.alive, "a port closed by another thread"
print("   off by default, kept, taken at OK, every frame heard at once     OK")

# ---- 9. the mount's own motion code ------------------------------------------------------------
print("\n9. on the mount's own motion code:")
from mount_motion_rig import CXX, build, old_motion
if not CXX:
    print("   no C++ compiler: skipped\n\nALL CHECKS PASSED")
    raise SystemExit(0)

# Each scene writes down every pass of loop(): where the axes are, and what was sent when.
MAIN = r'''
#include "rig.h"
struct Dice {
    uint64_t s;
    uint32_t next() { s += 0x9E3779B97F4A7C15ull; uint64_t z = s; z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull; z = (z ^ (z >> 27)) * 0x94D049BB133111EBull; return (uint32_t)((z ^ (z >> 31)) >> 32); }
    int    of(int n)                { return (int)(next() % (uint32_t)n); }
    double in(double lo, double hi) { return lo + (hi - lo) * next() / 4294967295.0; }
    int    dial()                   { static const int k[] = {1, 2, 3, 3, 4, 4, 4, 4}; return k[of(8)]; }
};
struct Scene : Rig {
    double T0 = g_now; int n = 0; bool lookAt;
    explicit Scene(bool look) : Rig(0, 800, 100, 1000), lookAt(look) {
        m->setLookAtMode(look); m->setLookAtRef(0, 0);
        watch = [this] { printf("P %.4f %.5f %.5f %.4f %.0f %d %d %d\n", g_now - T0, at(0), at(1), at(2), at(3), m->movingMask(), (int)m->getState(), (int)m->getLaSubjectId()); };
        run(0.3);
    }
    void sent(const char *what, int a = 0, int b = 0, int c = 0, int d = 0, int e = 0, int f = 0) { printf("%s %.4f %d %d %d %d %d %d\n", what, g_now - T0, a, b, c, d, e, f); }
    void go(double pan, double tilt, double mm, double zoom, int pt, int sl) {
        mm = std::min(795.0, std::max(5.0, mm)); zoom = std::round(std::min(ZOOM_END - 400, std::max(400.0, zoom)));
        printf("S %d %.5f %.5f %.4f %.0f\n", n % 8, pan, tilt, mm, zoom);
        sent("goto", n++ % 8, pt, sl); recall(pan, tilt, mm, zoom, pt, sl);
    }
    void stick(double s, int p, int t, int sl, int z, int pt, int sz) {
        sent("jog", p, t, sl, z, pt, sz); if (lookAt && (p || t)) m->clearLaSubject();
        run(s, [&] { m->jog(p, t, sl, z, pt, sz); });
    }
    void loose() { sent("jog", 0, 0, 0, 0, 4, 4); m->jog(0, 0, 0, 0, 4, 4); }
    void slide(int right, int dial, int subject) {
        const int32_t to = right ? m->getMaxLimit(AXIS_SLIDER) : m->getMinLimit(AXIS_SLIDER);
        if (subject < 0) {
            sent("slide", right, dial); if (m->getLaSubjectId() != 0xFF) m->clearLaSubject();
            if (m->getState() == STATE_LOOK_AT_MOVE) { m->moveSliderTo(to, dial); return; }
        } else { sent("look", subject, right, dial); point(subject); }
        m->startLookAtMove(m->getPosition(AXIS_SLIDER), to, dial, 47);
    }
    void point(int id) { m->setLookAtSubject(400.0f * id, 300, 1500 + 300 * id, (uint8_t)id); }
    void choose(int id, int dial) {
        sent("dial", dial); m->setActivePtPreset(dial); sent("subject", id); point(id);
        if (m->getState() != STATE_LOOK_AT_MOVE && m->getState() != STATE_LOOK_AT_PRE_AIM) m->aimAtSubject(dial);
    }
    void arrow(int i, double by, int p) {                    // CMD_MOVE_REL, as the sketch has it
        int v[4] = {}; v[i] = st(i, by); sent("nudge", v[0], v[1], v[2], v[3], p);
        if (i == 2 && lookAt && m->getLaSubjectId() != 0xFF) {
            const int32_t from = rest(2, p);
            if (m->getState() == STATE_LOOK_AT_MOVE) { m->moveSliderTo(from + v[2], p); return; }
            if (m->startLookAtMove(from, from + v[2], p, 47)) return;
        }
        m->moveRel(v[0], v[1], v[2], v[3], p, p);
        if (lookAt && i < 2) m->clearLaSubject();
    }
    void teach(int id) {                                     // CMD_ADD_SUBJECT_START
        sent("teach", id); if (m->getLaSubjectId() != 0xFF) m->clearLaSubject();
        m->moveSliderTo(at(2) < 400 ? m->getMaxLimit(AXIS_SLIDER) - 10 : m->getMinLimit(AXIS_SLIDER) + 10, 2);
    }
    void end(double s = 60) { settle(s); run(1.2); }
};
static void random(uint64_t seed, bool arrows) {
    Dice d{seed}; Scene r(d.of(3) == 0);
    for (int k = 0, orders = 1 + d.of(4); k < orders; k++) {
        if (arrows && (k + 1 == orders || d.of(2))) {        // they come on top of whatever is on its way
            if (k == 0) { r.teach(d.of(4)); r.run(d.in(0.3, 3)); }
            for (int n = 1 + d.of(3); n > 0; n--) {
                const int i = d.of(4);
                r.arrow(i, (d.of(2) ? 1 : -1) * (i == 3 ? d.in(300, 2000) : d.in(3, 20)), d.dial());
                r.run(d.of(3) ? d.in(0.1, 1) : d.in(1, 3));
            }
            continue;
        }
        const int what = d.of(r.lookAt ? 14 : 10);
        if (what < 6)                                        // a recall; often to near where an axis is now
            r.go(d.of(3) ? d.in(-80, 80) : r.at(0) + d.in(-12, 12), d.of(3) ? d.in(-30, 30) : r.at(1) + d.in(-3, 3),
                 d.of(3) ? d.in(5, 790) : r.at(2) + d.in(-60, 60), d.of(2) ? d.in(500, 18000) : r.at(3) + d.in(-400, 400), d.dial(), d.dial());
        else if (what < 10) {                                // a stick on one axis, or two
            int v[4] = {}; const int i = d.of(4); v[i] = (d.of(2) ? 1 : -1) * (int)d.in(300, 1000);
            if (d.of(3) == 0) v[(i + 1) % 2] = (int)d.in(-1000, 1000);
            r.stick(d.in(0.3, 4), v[0], v[1], v[2], v[3], d.dial(), d.dial()); r.loose();
        }
        else if (what < 12) r.choose(d.of(4), d.dial());
        else                r.slide(d.of(2), d.dial(), d.of(2) ? d.of(4) : -1);
        if (k + 1 < orders) r.run(d.of(4) ? d.in(0.2, 6) : d.in(0.02, 0.4));
    }
    r.end();
}
int main(int argc, char **argv) {
    const int n = atoi(argv[1]);
    if (argc > 2) { random(strtoull(argv[2], nullptr, 10), argc > 3); return 0; }
    Scene r(false);
    const auto slider = [&](double by) { r.stick(5, 0, 0, 1000, 0, 4, 4); r.go(60, 0, r.at(2) + by, 1000, 4, 4); };
    if (n == 0) r.go(10, 0, 100, 1000, 4, 4);
    if (n == 1) r.go(30, 10, 300, 3000, 4, 4);
    if (n == 2) slider(-30);
    if (n == 3) slider(40);
    if (n == 4) slider(11);
    if (n == 5) slider(5);
    if (n == 6) { r.go(60, 0, 100, 1000, 4, 4); r.run(2); r.go(r.at(0) + 10, 0, 100, 1000, 1, 1); }
    if (n == 7) { r.go(40, 10, 500, 1500, 4, 4); r.run(3); r.go(-60, 10, r.at(2) + 3, 1000, 4, 4); }
    if (n == 8) { r.go(60, 20, 100, 1000, 4, 4); r.run(1.5); r.go(-60, r.at(1) - 0.5, 100, 1000, 4, 4); }
    if (n == 9) { r.go(90, 0, 100, 1000, 4, 4); r.run(3); r.go(r.at(0) + 8, 0, 100, 1000, 4, 4); }
    if (n == 10) { r.teach(2); r.run(9); r.arrow(0, 10, 4); r.run(1); r.arrow(1, -10, 4); }
    r.end();
}
'''


SCENES = ("pan 10 degrees, from rest", "all four, from rest",
          "slider at 40 mm/s, to 30 mm behind it", "slider at 40 mm/s, to 40 mm ahead",
          "slider at 40 mm/s, to 11 mm ahead", "slider at 40 mm/s, to 5 mm ahead",
          "pan at 15 degrees/s, to 10 ahead at speed 1", "slider at 40 mm/s, recalled to 3 mm ahead",
          "tilt just past its new place", "pan at full speed, to 8 degrees ahead",
          "on its way to a subject's next aim, and aimed with the arrows")
SAYS = {                                        # of the old code: which axis, and what
    0: ("pan", rf"it CREPT for the last {NUM} s", 1.5, 3.0),
    **{n: ("slider", rf"(?:STOPPED DEAD|JUMPED) from {NUM}", 33, 48) for n in (2, 3, 4, 5, 7)},
    6: ("pan", rf"STOPPED DEAD from {NUM}", 12, 17),
    8: ("tilt", rf"it CREPT for the last {NUM} s", 20, 40)}
FRAMES = {
    "goto":    lambda a: pkt_goto_slot(1, *a[:3]),
    "jog":     lambda a: pkt_jog(1, *a[:6]),
    "slide":   lambda a: pkt_start_slide(1, *a[:2]),
    "look":    lambda a: pkt_start_look_at_move(1, *a[:3]),
    "subject": lambda a: pkt_switch_subject(1, a[0]),
    "dial":    lambda a: pkt_set_active_preset(1, AxisGroup.PAN_TILT, a[0]),
    "nudge":   lambda a: pkt_move_rel(1, *a[:5]),
    "teach":   lambda a: pkt_add_subject_start(1, a[0], "")}


class Replay(Mount):
    """A mount whose axes do what the motion code did with them in one scene."""
    def __init__(self, wire, text):
        super().__init__(wire, 1)
        self.began, self.when, self.passes, self.plan = wire.now + 0.05, [], [], []
        for what, *f in map(str.split, text.splitlines()):
            if what == "P":
                self.when.append(float(f[0]))
                self.passes.append((tuple(map(float, f[1:5])), int(f[5]), MountState(int(f[6])), int(f[7]) & 0xFF))
            elif what == "S":
                self.slots[int(f[0])] = tuple(map(float, f[1:]))
            else:
                self.plan.append((float(f[0]), what, list(map(int, f[1:]))))
        self.look_at, self.moved = any(what in ("slide", "look", "subject") for _, what, _ in self.plan), False
        self.due = list(self.plan)              # what has not come in yet
    def now(self, by=1e9):
        return self.passes[max(0, bisect.bisect_right(self.when, min(by, self.wire.now - self.began)) - 1)]
    def places(self):
        return self.now()[0]
    def state(self):
        return self.now()[2]
    def step(self, dt):
        self.hist.append((self.wire.now, self.places()))
        self.board()
    def status(self):
        moving = self.state() not in (MountState.IDLE, MountState.JOGGING)
        if self.moved and not moving:
            self.target = 0xFF
        self.moved, self.subject = moving, self.now()[3]
        super().status()
    def teensy(self, frame):
        cmd, p = frame[6], frame[7:-2]
        if self.due and FRAMES[self.due[0][1]](self.due[0][2])[6:-2] == frame[6:-2]:
            self.due.pop(0)
        if cmd != Cmd.JOG:
            self.uart.append((Cmd.ACK, bytes(frame[4:6])))
        if cmd == Cmd.GOTO_SLOT:
            self.target = p[0]
        elif cmd in (Cmd.START_SLIDE, Cmd.START_LOOK_AT_MOVE):
            self.target = 9 if p[cmd == Cmd.START_LOOK_AT_MOVE] else 8
        elif cmd == Cmd.GET_POSITION:           # sent before an order, it is answered before that is carried out
            at, turning, *_ = self.now(self.due[0][0] - 0.0005 if self.due else 1e9)
            self.uart.append((Cmd.POSITION, struct.pack(">fffiB", *at[:3], int(at[3]), turning)))


def replayed(exe, *scene, loss=0.0, late=0.0, arrows=False):
    """What the recorder says of one scene."""
    text = subprocess.run([str(exe), *map(str, scene)] + ["arrows"] * arrows, capture_output=True, text=True,
                          timeout=300, check=True).stdout
    w = Wire(seed=scene[-1], loss=loss, late=late)
    w.config.pt_presets = [(1, 1), (5, 5), (10, 10), (15, 15)]          # as a mount leaves the workshop
    w.config.sl_presets, w.config.zm_preset = [(1, 1), (10, 10), (20, 20), (40, 40)], (40, 40)
    m = w.m[1] = Replay(w, text)
    held, plan = None, list(m.plan)
    for k in range(round((m.when[-1] + 1.5) * 1000)):
        while plan and plan[0][0] <= w.now - m.began + 0.0125:          # it takes about that long to get there
            _, what, a = plan.pop(0)
            w.send(FRAMES[what](a))
            if what == "jog":
                held = a if any(a[:4]) else None
        if held and k % 50 == 0:
            w.send(FRAMES["jog"](held))
        w.run(0.001)
    return w


def accused(w):
    """What is said against a mount: every warning, and a stick's stop or jump, unless it
    was held to the end of the travel, or took the axis up there: there it does stop dead.
    And against the recorder: that nobody ordered what somebody did."""
    out = [line for warned, line in w.heard.lines if warned] + w.said("no order") + w.said("another device")
    for axis in position_log.AXES:
        low, high = {"slider": (2, 798), "zoom": (301, 19699)}.get(axis, (-1e9, 1e9))
        out += [x for x in w.told(axis) if re.search("stopped dead|jumped", x)
                and low < min(parsed(x)[1:3]) and max(parsed(x)[1:3]) < high]
    return [x[5:] for x in out]


RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 24
SEED = int(sys.argv[2]) if len(sys.argv) > 2 else 1
TMP = pathlib.Path(tempfile.mkdtemp(prefix="movelog-"))
try:
    new = build(TMP, "new", MAIN)
    old_tree = old_motion(TMP)
    old = build(TMP, "old", MAIN, tree=old_tree) if old_tree else None
    for n, name in enumerate(SCENES):
        w = replayed(new, n)
        assert not accused(w), f"{name}: nothing is wrong with it, and: {accused(w)}"
        if n in (5, 7):
            assert "could not stop sooner" in w.told("slider")[-1], f"{name}: {w.told('slider')[-1]}"
        if n == 10:
            for axis, what, way in (("slider", "to the next aim at subject 3", 700), ("pan", "a nudge", 10), ("tilt", "a nudge", -10)):
                (line,) = w.told(axis)
                assert parsed(line)[0] == what and ";" not in line, f"{name}: {line}"
                near(parsed(line)[2] - parsed(line)[1], way, 0.2, f"{name}: the {axis}'s way")
        if old:
            w = replayed(old, n)
            if n == 10:
                assert parsed(w.told("slider")[0])[2] < 400, f"the old code, {name}: {w.told('slider')}"
            elif n in SAYS:
                axis, text, low, high = SAYS[n]
                got = re.search(text, w.told(axis)[-1])
                assert got and low < float(got[1]) < high, f"the old code, {name}: {w.told(axis)[-1]}"
            else:
                assert not accused(w), f"the old code, {name}: {accused(w)}"
    print(f"   {w.told('pan')[-1][10:]}\n   {len(SCENES)} scenes; what was wrong with the old code is said{'' if old else ' (not in this copy)'}   OK")
    bad = 0
    for n in range(SEED, SEED + RUNS):
        w = replayed(new, 0, n, loss=0.06 * (n % 2))
        assert not accused(w), f"scene {n}: {accused(w)}"
        in_place(w, w.rows, f"scene {n}", early=20)     # Replay.teensy: as before an order still to come
        bad += bool(old and accused(replayed(old, 0, n)))
    assert not old or bad > 0.15 * RUNS, f"of {RUNS} random scenes the old code is accused in {bad} only"
    print(f"   {RUNS} random scenes: today's code is accused of nothing, the old one in {bad}   OK")
    for n in range(SEED, SEED + RUNS):          # and with arrows on top of what is on its way
        w = replayed(new, 0, n, loss=0.06 * (n % 2), arrows=True)
        assert not accused(w), f"scene {n} with arrows: {accused(w)}"
        in_place(w, w.rows, f"scene {n} with arrows", early=20)
    print(f"   {RUNS} with arrows on the way: accused of nothing   OK")
    for loss, *scenes in ((0, 11402, 70187), (0.06, 50604, 50612, 71052, 71274, 82423, 90709, 103334),
                          (0.1, 13191, 92219, 92733, 113600, 121903)):          # once it told something wrong in them
        for n in scenes:
            w = replayed(new, 0, n, loss=loss, late=loss / 4)
            assert not accused(w), f"scene {n}, with {loss:.0%} lost: {accused(w)}"
            in_place(w, w.rows, f"scene {n}, with {loss:.0%} lost", early=20)
    for n in (1022, 1079, 1095, 2080, 3055, 8098):
        w = replayed(new, 0, n, loss=0.06 * (n % 2), arrows=True)
        assert not accused(w), f"scene {n} with arrows: {accused(w)}"
    print("   the scenes in which it once told something wrong   OK")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
