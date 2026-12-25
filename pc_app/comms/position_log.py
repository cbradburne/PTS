"""Write down where each axis goes, in comms.log, so a move can be checked afterwards.

Settings > "Log every move"; off unless it is ticked.  A mount volunteers no
position (docs/link_traffic.md), so knowing one means asking, and asking is radio
traffic.  While a mount moves it is asked where it is: ten questions a second for
all the mounts together, and none while everything stands, but for one when this
app stores a position.

Every line starts with MOVE and the camera:

  MOVE cam1 recall of position 3, pan/tilt speed 4 (60°/s, 120°/s²), slider speed 2 (...)
  MOVE cam1 trace: [0.00 recall of position 3] | 0.00 12.400 -3.200 102.00 -18483 PTSZ | 0.10 12.512 ...
  MOVE cam1 slider: recall of position 3, 102.00 → 804.50 mm in 3.4 s, top 312 mm/s
  MOVE cam1 stopped, at position 3

What looks wrong is a warning, with the fault in capitals: PAST its place, CREPT,
STOPPED DEAD, its speed JUMPED, NOT at position 3, NOTHING has turned.  Capitals
are for nothing else.  (A stick let go, or held to the end of the travel, stops
its axis at once and is meant to: TS3_SOFT_STOP in ts4_on_ts3.h.)

A recall that misses says by how much, if this app has seen where the position is:
  MOVE cam1 stopped, and it is NOT at position 5: slider 11.88 mm from where that was stored

A reading in the trace is: seconds since the move began, pan and tilt in degrees,
the slider in mm, the zoom in steps, the axes that were turning, and after a j
what the stick asked for (pan,tilt,slider,zoom out of 1000 @ pan/tilt speed/slider
speed).  In [brackets] is an order as it went out, in {braces} the mount's state
as it changed.  A ~ marks an answer that took too long to say when the axis was
there, or that may be to another question: its place counts, its time does not.

The mount does not say when it read its position, so a reading is timed by when
its question went out.  Timed by when the answer came, every delay on the way back
looks like a change of speed (found on the look-at moves, 2026-08-26).

An answer has no number of its own.  A question is acknowledged twice, by the
mount's radio board as it comes in and by the Teensy right before the answer, so
an answer belongs to the question whose second acknowledgement came right before it.
The first says nothing: while the radio board draws its screen it passes nothing on
for 0.2 s, and then acknowledges the questions that came meanwhile before it passes
on the answer to an older one.
"""

from __future__ import annotations

import logging
import math
import struct
import threading
import time
from typing import Optional

from .protocol import (
    AxisGroup, Cmd, MountState, Packet, MOUNT_BROADCAST, NUM_MOUNTS,
    STATUS_RUN_LOOK_AT, STATUS_RUN_POSITIONS,
    TARGET_SLOT_LA_MAX, TARGET_SLOT_LA_MIN, TARGET_SLOT_NONE,
    decode_position, decode_status, pkt_get_position,
)

log = logging.getLogger("comms.position")

ASK_S        = 0.1    # one question this often, for all the mounts that move together
SLOW_ASK_S   = 1.0    # ... of a mount that says it is busy while nothing turns
STILL_S      = 2.0    # and that is after nothing has turned for this long
GONE_S       = 3.0    # no answer for this long: stop asking
LATE_S       = 0.08   # an answer that took longer does not say when the axis was there
OWN_S        = 0.5    # a STATUS this soon after an order of this app's may be from before it
SPEED_OVER_S = 0.25   # a reading's time is good to 10-20 ms, so a speed is taken over this
JOLT_OVER_S  = 0.15   # and a sudden change of speed is looked for between two of these
JOG_REST_S   = 1.0    # a jogged axis standing this long, stick let go, has finished
STICK_S      = 0.5    # a stick not heard of for this long is not held any more
PER_LINE     = 10     # readings in one line of the trace

AXES   = ("pan", "tilt", "slider", "zoom")
UNIT   = ("°", "°", " mm", " steps")
PLACE  = ("%.2f", "%.2f", "%.2f", "%d")
SPEED  = ("%.1f", "%.1f", "%.0f", "%.0f")
NOISE  = (0.02, 0.02, 0.05, 5)      # less than this is the same place
FAULT  = (0.1, 0.1, 0.5, 50)        # further than this past its place is a fault
JOLT   = (0.2, 0.2, 3, 450)         # a motor starts and stops at half of this without a ramp
ALL    = (0, 1, 2, 3)
ZOOM_STEPS = 6400 / 360             # the zoom's speed is set in degrees of its motor (MountMotion.h)

_AT_REST = (MountState.IDLE, MountState.ERROR)
_ARROWS  = (TARGET_SLOT_LA_MIN, TARGET_SLOT_LA_MAX)     # ◀ and ▶, in look-at mode
_SLIDING = (MountState.LOOK_AT_PRE_AIM, MountState.LOOK_AT_MOVE)
_BUSY_WITH = {                       # a move this app did not order: what, and is it for a place
    MountState.JOGGING:             ("a jog from another device", False),
    MountState.MOVING_TO_POS:       ("a move from another device", True),
    MountState.LOOK_AT_MOVE:        ("a look-at slide", False),
    MountState.LOOK_AT_PRE_AIM:     ("a look-at slide", False),
    MountState.CALIBRATING_SUBJECT: ("a subject calibration", False),
}


def _names(axes) -> str:
    return "+".join(AXES[i] for i in axes)


class Leg:
    """One axis carrying out one order: until it stands, or another order takes it."""

    def __init__(self, axis: int, what: str, aimed: bool, t: float,
                 preset: tuple[float, float] = (0.0, 0.0), whole: bool = False,
                 alone: bool = False) -> None:
        self.axis  = axis
        self.what  = what               # the order
        self.aimed = aimed              # it is for a place, so there is a far side to run past
        self.whole = whole              # taking pan, tilt or the slider ends it for every axis
        self.alone = alone              # it is about this axis: what the others do is nothing to it
        self.t0    = t                  # when it went out
        self.speed, self.accel = preset             # what its speed dial says, 0 if not known
        self.v0    = 0.0                # how fast it was going when the order came, signed; 0
                                        # also if that was not seen
        self.fast0 = 0.0                # and at most: while it speeds up, readings lag behind
        self.before: Optional[list[tuple[float, float, float]]] = None      # its last readings
                                                    # until then; None if nobody had it
        self.harder = 0.0               # and the hardest it braked then
        self.let_go: Optional[float] = None         # when the stick was let go
        self.held  = t                  # and since when it had been held
        self.without: dict[str, float] = {}         # the axes other orders took -> after how long
        self.given_up = False                       # ... and that ended it for this one too
        self.pts: list[tuple[float, float, float]] = []     # (when, where, how long the answer
                                                    # took; 0 if that was too long)
        self.stands: Optional[int] = None           # since which of them it has stood still

    def add(self, t: float, x: float, good: float, turning: bool) -> None:
        moved = bool(self.pts) and x != self.pts[-1][1]
        self.pts.append((t, x, good))
        if turning:
            self.stands = None
        elif moved or self.stands is None:
            self.stands = len(self.pts) - 1

    def moved(self) -> bool:
        xs = [p[1] for p in self.pts]
        return bool(xs) and max(xs) - min(xs) > NOISE[self.axis]

    def stood_s(self) -> float:
        return 0.0 if self.stands is None else self.pts[-1][0] - self.pts[self.stands][0]

    def _speeds(self, pts) -> list[tuple[float, float]]:
        """(when, how fast) up to each reading, over SPEED_OVER_S or a little more."""
        good = [(t, x) for t, x, ok in pts if ok]
        out: list[tuple[float, float]] = []
        i = 0
        for j in range(1, len(good)):
            while good[j][0] - good[i + 1][0] >= SPEED_OVER_S:
                i += 1
            dt = good[j][0] - good[i][0]
            if dt >= SPEED_OVER_S:
                out.append((good[j][0], (good[j][1] - good[i][1]) / dt))
        if not out and len(good) > 1 and good[-1][0] > good[0][0]:       # all over sooner
            out.append((good[-1][0], (good[-1][1] - good[0][1]) / (good[-1][0] - good[0][0])))
        return out

    def _speed_at_end(self, pts) -> float:
        """How fast it goes at the last of them, signed.  Over the last two readings if
        that is more, for an axis that is still speeding up."""
        last = [(t, x) for t, x, ok in pts if ok][-2:]
        v    = [v for _, v in self._speeds(pts)[-1:]]
        if len(last) == 2 and last[1][0] - last[0][0] > 0.5 * ASK_S:
            v.append((last[1][1] - last[0][1]) / (last[1][0] - last[0][0]))
        return max(v, key=abs, default=0.0)

    @staticmethod
    def _at(pts, t: float) -> float:
        for (t0, x0, _), (t1, x1, _) in zip(pts, pts[1:]):
            if t0 <= t <= t1 and t1 > t0:
                return x0 + (x1 - x0) * (t - t0) / (t1 - t0)
        return pts[0][1] if t < pts[0][0] else pts[-1][1]

    def _past_and_ran_on(self, pts) -> tuple[float, float]:
        """How far it went past where it ended, and how far it first ran on the other way."""
        first, end, noise = pts[0][1], pts[-1][1], NOISE[self.axis]
        side = first - end                      # the side it was on when the order came
        if abs(side) <= noise:                  # on the spot: then the side it ran on to first
            side = next((x - end for _, x, _ in pts if abs(x - end) > noise), 0.0)
        if not side:
            return 0.0, 0.0
        s = 1 if side > 0 else -1
        return (max(s * (end - x) for _, x, _ in pts),
                max(s * (x - first) for _, x, _ in pts))

    def _hardest(self, v: float) -> float:
        """The hardest it brakes, once it has gone at v: at twice its preset's rate, or twice
        what stops it in a second (PLAN_HARDER, PLAN_STOP_S: firmware/shared/move_plan.h)."""
        return 2 * max(self.accel, abs(v))

    def _top(self, v) -> float:
        """Its top speed, of _speeds().  A reading's time can be out, and then one speed
        is too high and one too low: so the most that the middle one of three gets to."""
        v = [abs(s) for _, s in v]
        return max((sorted(v[k:k + 3])[1] for k in range(len(v) - 2)), default=max(v, default=0.0))

    def crept(self) -> float:
        """For how many seconds at the end it went at under a tenth of its speed, if that is long."""
        pts  = self.pts if self.stands is None else self.pts[:self.stands + 1]
        good = [t for t, _, ok in pts if ok]
        if len(good) < 2:
            return 0.0
        # With answers lost before the last one, it may have been there all that time.
        end  = min(good[-1], good[-2] + 2 * ASK_S)
        v    = self._speeds(pts)
        slow = 0.1 * min(self._top(v), self.speed or float("inf"))
        s    = end - max((t for t, s in v if abs(s) >= slow), default=self.t0)
        return s if s > max(0.8, 0.15 * (end - self.t0)) else 0.0

    def until(self, order: "Leg") -> list[tuple[float, float, float]]:
        """Its readings up to when another order took it: the last one is from after that,
        by a few milliseconds, or by a lot if frames were lost."""
        return self.pts if self.pts[-1][0] < order.t0 + 0.05 else self.pts[:-1]

    def hand_over(self, to: "Leg") -> None:
        """Another order has the axis from here on: how it was moving."""
        # Let go, it stops at once and is meant to (TS3_SOFT_STOP:
        # firmware/teensy41_mount_ts3/ts4_on_ts3.h): that is no jolt of the next order's.
        since = self.let_go or self.t0
        to.before = [p for p in self.pts[-6:-1] if p[2] and p[0] >= since]
        pts  = self.until(to) if self.pts else []
        good = [t for t, _, ok in pts if ok]
        v, s = 0.0, 0.0                         # it stands
        if self.stands is None and len(good) > 1:
            to.v0 = self._speed_at_end(pts)
            v, s  = abs(to.v0), SPEED_OVER_S + to.t0 - good[-1]
        elif self.stands is None:               # not seen twice since this order came: which
            v, s  = self.fast0, to.t0 - self.t0             # way it went by now, who can say
        to.fast0  = max(v, min(v + s * self.accel, self.speed))
        to.harder = self._hardest(max([to.fast0] + [abs(v) for _, v in self._speeds(pts)]))
        if not self.accel:                      # nobody knows
            to.harder = float("inf")

    def _jolt(self, pts, ended: bool) -> Optional[tuple[float, float, float]]:
        """(when, speed before, speed after) where its speed changed at once: by more than
        its hardest brake makes it, and than readings that are a little out of time do."""
        if self.let_go is not None:             # that stop is meant: see hand_over()
            until = self.let_go - LATE_S
            ended = ended and pts[-1][0] < until
            pts   = [p for p in pts if p[0] < until]
        own = [p for p in pts if p[2] and p[0] >= self.held]
        if not self.accel or not own:
            return None
        first = (self.before or []) if self.held == self.t0 else []
        if self.before is None and own[0][0] - self.t0 < 0.05:
            first = [(own[0][0] - JOLT_OVER_S, *own[0][1:])]    # nobody had it: it stood
        good  = first + own
        worst, most, fastest, least = None, 0.0, self.fast0, JOLT[self.axis]
        for j in range(max(1, len(first)), len(good)):
            now    = good[j]
            before = next((self._between(p, now) for p in reversed(good[:j])
                           if now[0] - p[0] >= JOLT_OVER_S), None)
            after  = next((self._between(now, p) for p in good[j + 1:]
                           if p[0] - now[0] >= JOLT_OVER_S), None)
            if before and after and before[0] + after[0] < 0.9:
                fastest = max(fastest, abs(before[1]), abs(after[1]))
                brake   = max(self._hardest(fastest), self.harder if now[0] - before[0] < self.t0 else 0)
                over    = abs(after[1] - before[1]) - max(
                    least, 1.15 * brake * (before[0] + after[0]) / 2 + before[2] + after[2])
                if over > most:
                    worst, most = (now[0], before[1], after[1]), over
            # To stand still or turn round it needs some way, whenever the readings were.
            k = next((k for k in range(j - 1, -1, -1) if now[0] - good[k][0] > 0.05), None)
            if not ended or k is None:
                continue
            took, v, out = self._between(good[k], now)
            if took < 0.3 and abs(v) > least:
                brake = max(self._hardest(max(fastest, abs(v))), self.harder if good[k][0] < self.t0 else 0)
                half  = (now[1] + good[k][1]) / 2
                way   = max(math.copysign(1, v) * (x - half) for t, x, _ in pts if t >= now[0])
                if way < 0.8 * max(0.0, abs(v) - out) ** 2 / (2 * brake) and abs(v) > most:
                    # It may have stopped between the two: then it was faster than that before.
                    was = next((self._between(p, good[k])[1] for p in reversed(good[:k])
                                if good[k][0] - p[0] > 0.05), v)
                    worst, most = (now[0], max(v, was, key=abs), 0.0), abs(v)
        return worst

    @staticmethod
    def _between(a, b) -> tuple[float, float, float]:
        """From one reading to a later one: how long, how fast, and by how much that speed
        may be out.  A reading is from some time between its question and its answer."""
        took, v = b[0] - a[0], (b[1] - a[1]) / (b[0] - a[0])
        return took, v, abs(v) * max(0.0, max(a[2], b[2]) - 0.01) / took

    def tell(self, taken_by: Optional["Leg"] = None, crept: float = 0.0) -> tuple[str, bool]:
        """The line about it, and whether that is a fault."""
        i, unit = self.axis, UNIT[self.axis]
        pts = (self.until(taken_by) or self.pts if taken_by else
               self.pts if self.stands is None else self.pts[:self.stands + 1])
        took = pts[-1][0] - self.t0
        v    = self._speeds(pts)
        text = f"{AXES[i]}: {self.what}, {PLACE[i] % pts[0][1]} → {PLACE[i] % pts[-1][1]}{unit} in {took:.1f} s"
        # A short move can be over between two readings that say when: its speed is not known.
        every, good = [x for _, x, _ in pts], [x for _, x, ok in pts if ok]
        if good and max(good) - min(good) > 0.5 * (max(every) - min(every)):
            text += f", top {SPEED[i] % self._top(v)}{unit}/s"
        jolt = self._jolt(pts, not taken_by and self.stands is not None)
        fault = self.aimed and jolt is not None
        if jolt:
            when, v1, v2 = jolt
            how = ("STOPPED DEAD", "JUMPED") if fault else ("stopped dead", "jumped")
            text += (f"; it {how[0]} from {SPEED[i] % abs(v1)}{unit}/s" if abs(v2) < JOLT[i] / 2 else
                     f"; its speed {how[1]} from {SPEED[i] % v1} to {SPEED[i] % v2}{unit}/s")
            text += f" after {when - self.t0:.1f} s"
        if self.let_go is not None:
            text += f"; let go after {self.let_go - self.t0:.1f} s"
            if pts[-1][0] >= self.let_go:
                text += (f", and it stopped {pts[-1][0] - self.let_go:.1f} s and "
                         f"{PLACE[i] % abs(pts[-1][1] - self._at(pts, self.let_go))}{unit} later")
        for others, after in self.without.items():
            text += f"; without {others} from {after:.1f} s on"
        if taken_by:
            if self.let_go is not None:
                was = []                        # that stop has been told
            elif self.stands is not None:       # an E-STOP has stopped it by its last reading,
                was = self.pts[:-1] if self.stands == len(self.pts) - 1 else []     # or it stood before
            else:
                was = self.until(taken_by)
            now = SPEED[i] % abs(self._speed_at_end(was))
            at  = f", at {now}{unit}/s," if float(now) else ""
            return text + f"; then{at} {taken_by.what} took it over", fault
        if self.aimed and not self.given_up:
            past, ran_on = self._past_and_ran_on(pts)
            if ran_on > NOISE[i]:
                text += f"; it first ran on {PLACE[i] % ran_on}{unit} the other way"
            if past > NOISE[i]:
                way  = pts[-1][1] - pts[0][1]
                late = self.v0 * way >= 0 and abs(way) < self.fast0 ** 2 / (2 * self._hardest(self.fast0 or 1))
                bad  = past > FAULT[i] and not late
                text += f"; it went {PLACE[i] % past}{unit} {'PAST' if bad else 'past'} its place and came back"
                if late:
                    v0 = f"{SPEED[i] % abs(self.v0)}" if self.v0 else f"up to {SPEED[i] % self.fast0}"
                    text += f": at {v0}{unit}/s with {PLACE[i] % abs(way)}{unit} to go it could not stop sooner"
                fault = fault or bad
            if crept:
                text += f"; it CREPT for the last {crept:.1f} s, at under a tenth of its speed"
                fault = True
        return text, fault


class _Mount:
    """What is known of one mount, and of its move while one is being recorded."""

    def __init__(self, mount_id: int) -> None:
        self.id     = mount_id
        self.state  = MountState.IDLE
        self.at     = 0                         # the positions it is at (STATUS)
        self.subject: Optional[int] = None      # the look-at subject it keeps in the picture
        self.vel    = [0, 0, 0, 0]              # what this app's stick asks for now
        self.vel_t  = [float("-inf")] * 4       # and when it last said so
        self.jog_at = (0, 0)                    # ... at which speeds, pan/tilt and slider
        self.stick  = ""                        # ... and all that as the trace has it
        self.dial   = 0                         # the pan/tilt speed a turn to a subject goes at
        self.rail   = 0                         # and the slider's, on the way to the next aim
        self.taught: Optional[int] = None       # a subject whose second Set is still to come
        self.asked: dict[int, list] = {}        # question's number -> [when it went out,
                                                # times acknowledged], the oldest first
        self.answers: Optional[int] = None      # the one whose answer comes next
        self.asked_at = float("-inf")
        self.own_t    = float("-inf")           # the last order of this app's
        self.going: Optional[int] = None        # the position, or arrow, it was last sent to
        self.slid_t: Optional[float] = None     # when it was told to slide, if the slider has had
                                                # no other order since
        self.verdict: Optional[tuple[int, float]] = None    # (position, since): is it there?
        self.places: dict[int, tuple] = {}      # where the positions are, those it has seen
        self.storing: Optional[tuple[int, int]] = None      # (question's number, position)
        self.deaf   = False                     # it did not answer: wait for the next move
        self.on     = False                     # a move is being recorded

    def begin(self, t: float) -> None:
        self.on, self.t0 = True, t
        self.answered = self.turned = t
        self.busy   = False                     # it has been seen moving since the last order
        self.stuck  = False                     # said: it is on its way and nothing turns
        self.recall: Optional[int] = None       # all four axes are under way to this position
        self.other  = ("moving, by no order this app has seen", False)
        self.legs: list[Optional[Leg]] = [None] * 4
        self.next: list[list[Leg]] = [[] for _ in ALL]      # ordered since the last reading
        self.last: Optional[tuple] = None       # (when, places, mask, how long the answer took)
        self.ended: list[tuple] = []            # legs that are over: (when, their order's t0, crept)
        self.trace: list[str] = []
        self.told   = False                     # a line about an axis has been written
        self.verdict, self.deaf = None, False

    def held(self, i: int, t: float) -> bool:
        """This app holds a stick on that axis.  One that is held is sent all the time;
        one gone quiet for this long the mount lets go of by itself (JOG_WATCHDOG_MS)."""
        return self.vel[i] != 0 and t - self.vel_t[i] < STICK_S

    def sliding(self, t: float) -> bool:
        """It is on a look-at slide, or has just been told to."""
        return self.slid_t is not None and (self.state in _SLIDING or t - self.slid_t < OWN_S)

    def newest(self, i: int) -> Optional[Leg]:
        """What the axis was last told to do, whether or not a reading has shown it yet."""
        return self.next[i][-1] if self.next[i] else self.legs[i]


class MoveLog:
    """Hears every frame out and in (Bridge.on_sent, on_packet), and asks the questions.

    The two come on the bridge's own threads and tick() on the app's, so one lock
    covers it all.  Nothing is asked, written or even looked at while it is off.
    config(mount) gives its ConfigReportPayload, or None: for the speeds and
    accelerations behind the numbers on the dials.
    """

    def __init__(self, bridge, config=lambda mount_id: None, clock=time.perf_counter) -> None:
        self._bridge = bridge
        self._config = config
        self._clock  = clock                    # the one Bridge.on_sent tells the time by
        self._lock   = threading.RLock()
        self._mounts: dict[int, _Mount] = {}
        self._on = self._listening = False

    def set_on(self, on: bool) -> None:
        with self._lock:
            if on == self._on:
                return
            if on:                              # whatever it knew has gone stale
                self._mounts = {i: _Mount(i) for i in range(1, NUM_MOUNTS + 1)}
            else:
                for m in self._mounts.values():
                    if m.on:
                        self._end(m, "no longer recorded: switched off in Settings")
            self._on = on
            log.info("MOVE recording is %s", "ON: a mount that moves is asked where it is ten "
                     "times a second, until it stands (Settings > Log every move)" if on else "off")
        if on and not self._listening:
            self._listening = True
            self._bridge.on_sent(self.on_sent)
            self._bridge.on_packet(self.on_packet)

    # ------------------------------------------------------------------
    # What goes out
    # ------------------------------------------------------------------

    def on_sent(self, frame: bytes, t: float) -> None:
        if not self._on or len(frame) < 9:
            return
        mid, seq, cmd, p = frame[3], (frame[4] << 8) | frame[5], frame[6], frame[7:-2]
        with self._lock:
            for m in (self._mounts.values() if mid == MOUNT_BROADCAST
                      else filter(None, [self._mounts.get(mid)])):
                if cmd == Cmd.GET_POSITION:
                    m.asked = {s: q for s, q in m.asked.items() if t - q[0] < GONE_S}
                    m.asked[seq] = [t, 0]
                elif cmd == Cmd.JOG and len(p) >= 10:
                    self._jog(m, t, p)
                elif cmd == Cmd.E_STOP:
                    m.vel, m.going = [0, 0, 0, 0], None     # a stick still held after it is a new order
                    if m.on:
                        self._order(m, t, "an E-STOP", ALL, False)
                else:
                    self._command(m, t, cmd, p)

    def _command(self, m: _Mount, t: float, cmd: int, p: bytes) -> None:
        if cmd == Cmd.GOTO_SLOT and len(p) >= 3:
            mask = p[3] if len(p) > 3 else 0x0F
            axes = tuple(i for i in ALL if mask >> i & 1)
            self._order(m, t, f"recall of position {p[0] + 1}", axes, True, p[1], p[2])
            m.going  = p[0]
            m.recall = p[0] if axes == ALL else None
        elif cmd == Cmd.GOTO and len(p) >= 17:
            self._order(m, t, "a move to a place", ALL, True, p[16], p[16])
            m.going = None
        elif cmd == Cmd.MOVE_REL and len(p) >= 17:
            by   = struct.unpack(">iiii", p[:16])
            axes = tuple(i for i in ALL if by[i])
            if not axes:
                return
            if 2 in axes and m.subject is None and m.going in _ARROWS:
                m.going = None                  # with a subject the slide only gets another end
            if {0, 1} & set(axes):
                m.subject = None                # aim somewhere else, as a stick on the head means
            self._order(m, t, "a nudge", axes, True, p[16] if {0, 1} & set(axes) else 0,
                        p[16] if 2 in axes else 0, alone=True)
            if axes == (2,) and m.subject is not None:
                m.slid_t = t                    # with the head on the subject all the way
            rates = self._speeds(m, p[16], p[16])[1]
            for i in ALL:                       # a recall it ends comes to rest, as fast as its speed has it
                leg = m.newest(i)
                if leg and leg.given_up:
                    leg.accel = max(leg.accel, rates[i][1])
        elif cmd == Cmd.ADD_SUBJECT_START and p:
            m.subject, m.taught = None, p[0]
            self._next_aim(m, t)
        elif cmd == Cmd.ADD_SUBJECT_SET_B and m.taught is not None:
            m.subject = m.taught                # with the head on what the first two have made of it
            self._next_aim(m, t)                # and after the third it stays where it is
            self._follow(m, t)
            m.slid_t, m.taught = t, None
        elif cmd == Cmd.START_SLIDE and len(p) >= 2:
            m.subject = None
            self._slide(m, t, bool(p[0]), p[1])
        elif cmd == Cmd.START_LOOK_AT_MOVE and len(p) >= 3:
            m.subject = p[0]
            self._slide(m, t, bool(p[1]), p[2])
        elif cmd == Cmd.SWITCH_SUBJECT and p:
            # Parked, the head is sent to it; on a slide it has nowhere to arrive.
            sliding = m.going in _ARROWS or m.state not in (*_AT_REST, MountState.MOVING_TO_POS)
            m.subject = p[0]
            what = f"a turn to subject {p[0] + 1}"
            self._order(m, t, what, (0, 1), not sliding, 0 if sliding else m.dial)
            rates = self._speeds(m, 0, m.dial)[1]
            for i in (2, 3):                    # parked, the others come to rest, whatever they were
                leg = m.newest(i)               # sent to, as fast as that dial has it
                if leg and leg.aimed and not sliding:
                    leg.given_up = True
                    leg.without.setdefault(f"pan+tilt ({what})", t - leg.t0)
                    leg.accel = max(leg.accel, rates[i][1])
        elif cmd == Cmd.SET_ACTIVE_PRESET and len(p) >= 2:
            if p[0] == AxisGroup.PAN_TILT:
                m.dial = p[1]
            else:
                m.rail = p[1]
            if m.on:                            # what is under way keeps the speed it was sent with
                self._note(m, t, f"{'pan/tilt' if p[0] == AxisGroup.PAN_TILT else 'slider'} speed {p[1]}")
        elif cmd == Cmd.STOP_RUN and m.on:
            self._note(m, t, "the run stopped")
        elif cmd == Cmd.STORE_POS and p:
            self._ask(m, t, p[0])

    def _next_aim(self, m: _Mount, t: float) -> None:
        """A subject is being taught, and the slider goes to where it is aimed at next."""
        self._order(m, t, f"to the next aim at subject {m.taught + 1}", (2,), True, 0, m.rail, alone=True)
        m.going = None

    def _slide(self, m: _Mount, t: float, right: bool, preset: int = 0, by: str = "") -> None:
        """◀ or ▶, with pan and tilt on m.subject if there is one."""
        on = "" if m.subject is None else f" on subject {m.subject + 1}"
        self._order(m, t, f"slide {'▶' if right else '◀'}{on}{by}", (2,), True, 0, preset, own=not by)
        m.going, m.slid_t = TARGET_SLOT_LA_MAX if right else TARGET_SLOT_LA_MIN, t
        self._follow(m, t)

    def _follow(self, m: _Mount, t: float) -> None:
        """The slider moves: if there is a subject, the head is turned to it from here on."""
        for i in (0, 1) if m.subject is not None else ():
            what, leg = f"following subject {m.subject + 1}", m.newest(i)
            if not leg or leg.what != what:
                m.next[i].append(Leg(i, what, False, t))

    def _jog(self, m: _Mount, t: float, p: bytes) -> None:
        mask = p[10] if len(p) > 10 else 0x0F
        vel  = struct.unpack(">hhhh", p[:8])
        what = "CV Track" if mask == 0x03 else "jog"
        mine = [i for i in ALL if mask >> i & 1]
        if 2 in mine and m.sliding(t):          # that has the slider, and does not hear its stick
            mine.remove(2)                      # (_jogAxes) until it is over, which shows later
            slide = m.newest(2)
            if slide and vel[2]:
                slide.given_up = True
        m.vel   = [v if m.held(i, t) else 0 for i, v in enumerate(m.vel)]
        pressed = [i for i in mine if vel[i] and not m.vel[i]]
        let_go  = [i for i in mine if not vel[i] and m.vel[i]]
        held    = any(m.vel)
        for i in mine:
            m.vel[i], m.vel_t[i] = vel[i], t
        m.stick = " j%d,%d,%d,%d@%d/%d" % (*m.vel, p[8], p[9]) if any(m.vel) else ""
        # Taken up again before it has come to rest is the same jog going on.
        fresh = []
        for i in pressed:
            leg = m.newest(i) if m.on else None
            if leg and leg.what == what:
                leg.let_go, leg.held = None, t
            else:
                fresh.append(i)
        if m.on and m.jog_at != (p[8], p[9]):   # the dial was turned with the stick held
            for i in mine:
                leg = m.newest(i)
                if leg and leg.what == what:
                    leg.speed, leg.accel = map(max, (leg.speed, leg.accel), self._speeds(m, p[8], p[9])[1][i])
        m.jog_at = (p[8], p[9])
        if {0, 1} & set(fresh):
            m.subject = None                    # taking the head means: aim somewhere else
        if fresh:
            self._order(m, t, what, tuple(fresh), False, p[8] if {0, 1} & set(fresh) else 0,
                        p[9] if 2 in fresh else 0, of=f" of {_names(fresh)}", aloud=not held)
            if 2 in fresh:
                self._follow(m, t)
        if let_go and m.on:
            for i in let_go:
                leg = m.newest(i)
                if leg and leg.what == what:
                    leg.let_go = t
            if what == "jog":                   # CV Track lets go and takes up many times a second
                self._note(m, t, f"let go of {_names(let_go)}")
                self._ask(m, t)

    def _speeds(self, m: _Mount, pan_tilt: int, slider: int) -> tuple[str, list]:
        """The speeds an order goes at, 0 for one that has no part in it: as text, and
        as each axis's (speed, acceleration)."""
        c = self._config(m.id)
        zoom = tuple(ZOOM_STEPS * x for x in c.zm_preset) if c else (0.0, 0.0)
        text, presets = "", [(0.0, 0.0)] * 3 + [zoom]
        for n, axes, name, unit, table in (
                (pan_tilt, (0, 1), "pan/tilt", "°", c and c.pt_presets),
                (slider,   (2,),   "slider", " mm", c and c.sl_presets)):
            if not 1 <= n <= 4 or (axes == (2,) and c and not c.has_slider):
                continue
            text += f", {name} speed {n}"
            if table:
                v, a = table[n - 1]
                text += f" ({v:g}{unit}/s, {a:g}{unit}/s²)"
                for i in axes:
                    presets[i] = (v, a)
        return text, presets

    def _order(self, m: _Mount, t: float, what: str, axes, aimed: bool, pan_tilt: int = 0,
               slider: int = 0, of: str = "", own: bool = True, aloud: bool = True,
               alone: bool = False) -> None:
        when = f"after {t - m.t0:.2f} s: " if m.on else ""
        if not m.on:
            m.begin(t)
        self._note(m, t, what)
        if 2 in axes:
            m.slid_t = None
        speeds, presets = self._speeds(m, pan_tilt, slider)
        if aloud:
            log.info("MOVE cam%d %s%s%s%s", m.id, when, what, of, speeds)
        # What happens to a move when one of its axes is taken: "Who moves an axis" in
        # MountMotion.cpp.  A slide goes on without the head, and so does a recall of the
        # slider alone.  A nudge ends with its own axis, whatever the others are told; only
        # a stick on the head has pan and tilt both.
        whole = aimed and tuple(axes) != (2,) and not alone
        stick = not aimed and bool({0, 1} & set(axes))
        for i in ALL:
            leg = m.newest(i)
            if i in axes:
                m.next[i].append(Leg(i, what, aimed, t, presets[i], whole, alone))
            elif leg and leg.aimed:
                over = leg.whole and tuple(axes) != (3,) or stick and i < 2
                if over or not leg.alone:
                    leg.without.setdefault(f"{_names(axes)} ({what})", t - leg.t0)
                leg.given_up |= over
        m.recall = None
        m.busy = m.stuck = False
        if own:
            m.own_t = t
        self._ask(m, t)

    def _ask(self, m: _Mount, t: float, storing: Optional[int] = None) -> None:
        if self._bridge.connected:
            m.asked_at = t
            frame = pkt_get_position(m.id)
            if storing is not None:
                m.storing = (frame[4] << 8) | frame[5], storing
            self._bridge.send(frame)

    # ------------------------------------------------------------------
    # What comes back
    # ------------------------------------------------------------------

    def on_packet(self, pkt: Packet) -> None:
        if not self._on:
            return
        t = self._clock()
        with self._lock:
            m = self._mounts.get(pkt.mount_id)
            if m is None:
                return
            if pkt.cmd == Cmd.ACK and len(pkt.payload) >= 2:
                seq   = (pkt.payload[0] << 8) | pkt.payload[1]
                asked = m.asked.get(seq)
                if asked:
                    asked[1] += 1               # the second is the Teensy's: its answer comes
                    m.answers = seq if asked[1] == 2 else None      # next, or it was lost
            elif pkt.cmd == Cmd.POSITION:
                self._answer(m, t, decode_position(pkt.payload))
            elif pkt.cmd == Cmd.STATUS:
                self._status(m, t, decode_status(pkt.payload))

    def _answer(self, m: _Mount, now: float, pos) -> None:
        if not m.asked:
            return                              # to somebody else's question
        seq, m.answers = m.answers, None
        sure = seq in m.asked                   # if not, that acknowledgement was lost, and it
        t, _ = m.asked.pop(seq if sure else next(iter(m.asked)))    # is to the oldest, probably
        good = now - t if sure and now - t <= LATE_S else 0.0
        m.answered = now
        places = (pos.pan_deg, pos.tilt_deg, pos.slider_mm, pos.zoom_steps)
        if sure and m.storing and m.storing[0] == seq:
            m.places[m.storing[1]], m.storing = places, None
        if not m.on or (m.last and t <= m.last[0]) or (
                not good and any(new and t < new[-1].t0 for new in m.next)):
            return                              # from before that order or after it: who can say
        self._reading(m, t, places, pos.moving_mask & 0x0F, good)
        self._end_if_done(m, now)

    def _reading(self, m: _Mount, t: float, places: tuple, mask: int, good: float) -> None:
        self._mark(m, "%s%.2f %.3f %.3f %.2f %d %s%s" % (
            "" if good else "~", t - m.t0, *places,
            "".join(c for i, c in enumerate("PTSZ") if mask >> i & 1) or "-", m.stick), reading=True)
        last = m.last or (t, places, mask, good)
        if mask or places != last[1]:
            m.turned = t
        elif m.state == MountState.MOVING_TO_POS and t - m.turned > STILL_S and not m.stuck:
            m.stuck = True
            log.warning("MOVE cam%d says it is on its way, and NOTHING has turned for %.0f s",
                        m.id, STILL_S)
        if mask:
            m.busy = True
        for i in ALL:
            x, turning = places[i], bool(mask >> i & 1)
            while m.next[i] and t >= m.next[i][0].t0:
                new, leg = m.next[i].pop(0), m.legs[i]
                if leg:
                    if leg.pts:
                        leg.add(t, x, good, turning)
                    leg.hand_over(new)
                    self._close(m, i, new)
                m.legs[i] = new
            leg = m.legs[i]
            if leg is None:
                if not turning and x == last[1][i]:
                    continue
                leg = m.legs[i] = Leg(i, *self._unordered(m, i), t)
                if x != last[1][i]:             # so it set off since the last reading
                    leg.t0 = last[0]
                    leg.add(last[0], last[1][i], last[3], True)
            leg.add(t, x, good, turning)
        # A slide on a subject comes to rest first, turns the head to it, and then sets off.
        for i, leg in enumerate(m.legs):
            if leg and leg.stands is not None and (
                    leg.moved() and not (i == 2 and m.sliding(t)) if leg.aimed else
                    leg.stood_s() >= JOG_REST_S and not m.held(i, t)):
                self._close(m, i)
        m.last = (t, places, mask, good)

    @staticmethod
    def _unordered(m: _Mount, i: int) -> tuple[str, bool]:
        """What an axis is doing that moves under no order of its own: (what, is it for a place)."""
        if i < 2 and m.subject is not None:
            return f"following subject {m.subject + 1}", False
        return m.other

    def _status(self, m: _Mount, t: float, s) -> None:
        for slot in [n for n in m.places if (s.slot_at_mask & ~m.at) >> n & 1 and n != m.going]:
            del m.places[slot]                  # it was not sent there, so another device may
                                                # have stored that position anew
        was, m.state, m.at = m.state, s.state, s.slot_at_mask
        m.dial, m.rail = s.active_pt_preset, s.active_sl_preset
        if s.la_subject_present and t - m.own_t > OWN_S:
            m.subject = None if s.active_la_subject == 0xFF else s.active_la_subject
        if s.state != was and m.on:
            self._mark(m, "{%.2f %s}" % (t - m.t0, s.state.name))
        if s.state == MountState.FINDING_LIMITS:
            # It moves the zero under the readings, and has a line of its own.
            if m.on:
                self._end(m, "is finding its limits: that is not recorded, LIMIT FIND tells it")
            return
        if s.state in _AT_REST:
            m.deaf = False
        elif m.on:
            m.busy = True
        if t - m.own_t > OWN_S:
            if s.target_slot == TARGET_SLOT_NONE:
                m.going = None
            elif s.state in _AT_REST and not m.on:
                m.going = s.target_slot         # an old one: a recall of the slider alone,
                                                # under CV Track, stays the mount's target
            elif s.target_slot != m.going:
                self._sent_by_another(m, t, s)
            if s.state == MountState.JOGGING and m.on and m.recall is not None:
                # A stick ends a recall, and this app's would have been heard.
                m.other = _BUSY_WITH[s.state]
                self._order(m, t, m.other[0], ALL, False, own=False)
                m.busy = True
            if s.state not in _AT_REST and not m.on and not m.deaf:
                self._under_way(m, t, s.state)
        self._end_if_done(m, t)

    def _sent_by_another(self, m: _Mount, t: float, s) -> None:
        """Somewhere this app did not send it: another device did, or the mount's own run."""
        to  = s.target_slot
        run = (s.run_flags or 0) & (STATUS_RUN_POSITIONS | STATUS_RUN_LOOK_AT)
        by  = " from " + ("the mount's own run" if run else "another device")
        if s.look_at_mode and to in _ARROWS:
            self._slide(m, t, to == TARGET_SLOT_LA_MAX, by=by)
        else:
            self._order(m, t, f"recall of position {to + 1}{by}", ALL, True, own=False)
            m.going = m.recall = to
        m.busy = s.state not in _AT_REST

    def _under_way(self, m: _Mount, t: float, state: MountState) -> None:
        m.begin(t)
        m.busy  = True
        m.other = _BUSY_WITH.get(state, m.other)
        log.info("MOVE cam%d %s", m.id, m.other[0])
        self._mark(m, "{%.2f %s}" % (0, state.name))
        self._ask(m, t)

    # ------------------------------------------------------------------
    # The timer, and the end of a move
    # ------------------------------------------------------------------

    def tick(self) -> None:
        """Every ASK_S: the next question, to whichever moving mount has waited longest."""
        if not self._on:
            return
        with self._lock:
            now = self._clock()
            for m in self._mounts.values():
                if m.verdict and not m.on:
                    self._judge(m, now)
                if m.on and now - m.answered > GONE_S:
                    self._end(m, f"has not answered for {GONE_S:.0f} s: the rest of this move is not recorded")
                    m.deaf = True
            due = [m for m in self._mounts.values() if m.on and
                   (now - m.turned < STILL_S or now - m.asked_at >= SLOW_ASK_S)]
            if due:
                self._ask(min(due, key=lambda m: m.asked_at), now)

    def _end_if_done(self, m: _Mount, now: float) -> None:
        if (m.on and m.last and not m.last[2] and not any(m.next) and m.state in _AT_REST
                and (m.busy or now - m.own_t > OWN_S) and not any(m.held(i, now) for i in ALL)):
            self._end(m)

    def _end(self, m: _Mount, why: str = "") -> None:
        for i in ALL:
            if m.legs[i]:
                self._close(m, i)
        self._flush(m)
        m.on = False
        if why:
            log.info("MOVE cam%d %s", m.id, why)
        elif m.recall is not None:
            m.verdict = (m.recall, self._clock())
            self._judge(m, m.verdict[1])
        elif not m.told:
            log.info("MOVE cam%d nothing moved", m.id)

    def _judge(self, m: _Mount, now: float) -> None:
        """Did a recall get there?  The mount says so itself, up to a STATUS later."""
        slot, since = m.verdict
        how = "stopped" if m.told else "did not move"
        if m.at >> slot & 1:
            log.info("MOVE cam%d %s, at position %d", m.id, how, slot + 1)
            m.places[slot] = m.last[1]
        elif now - since > OWN_S:
            out = [f"{AXES[i]} {PLACE[i] % abs(x - y)}{UNIT[i]}" for i, (x, y) in
                   enumerate(zip(m.last[1], m.places.get(slot, m.last[1]))) if abs(x - y) > FAULT[i]]
            log.warning("MOVE cam%d %s, and it is NOT at position %d%s", m.id, how, slot + 1,
                        f": {', '.join(out)} from where that was stored" if out else "")
        else:
            return
        m.verdict = None

    def _close(self, m: _Mount, i: int, taken_by: Optional[Leg] = None) -> None:
        leg, m.legs[i] = m.legs[i], None
        if not leg.moved():
            return
        crept = leg.crept() if leg.aimed and not taken_by and not leg.given_up else 0.0
        end   = leg.pts[-1 if leg.stands is None else leg.stands][0]
        # Slow on purpose, to land together with an axis that has further to go?
        beside = ([(o.pts[-1][0], o.t0, o.crept()) for o in m.legs if o and o.pts and o.moved()] + m.ended)
        if any(t0 == leg.t0 and t > end - 0.3 and not slow for t, t0, slow in beside):
            crept = 0.0
        m.ended.append((end, leg.t0, crept))
        text, fault = leg.tell(taken_by, crept)
        m.told = True
        (log.warning if fault else log.info)("MOVE cam%d %s", m.id, text)

    def _note(self, m: _Mount, t: float, text: str) -> None:
        self._mark(m, f"[{t - m.t0:.2f} {text}]")

    def _mark(self, m: _Mount, text: str, reading: bool = False) -> None:
        m.trace.append(text)
        if reading and sum(1 for s in m.trace if s[0] not in "[{") >= PER_LINE:
            self._flush(m)

    def _flush(self, m: _Mount) -> None:
        if m.trace:
            log.info("MOVE cam%d trace: %s", m.id, " | ".join(m.trace))
            m.trace = []
