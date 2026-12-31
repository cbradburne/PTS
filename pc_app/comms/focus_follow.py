"""Keep the lens on a look-at subject while the mount moves.  A TRIAL: it does nothing until
it is switched on, in Camera Control > Focus trial.  From then on it is on for that camera until
it is switched off there, after a restart of the app too.

A look-at move changes how far away the subject is, and the lens stays where it was focused.
But where the subject is, is known, and so is how far away; the camera takes a focus command,
and it says where its lens is focused.  So the app works out along the way where the lens has
to be, and sends it there in small steps, a few a second.  Nothing here moves a mount, and no
firmware knows of it.

Two things have to be learned first, because nobody says either of them.

WHAT A COMMAND DOES.  A focus command is a share of the lens's travel, 0 near and 1 far, and
which share does what goes by the zoom: the bench's 12-40 mm moves between 32 and 76 % when it is
zoomed out, and between 11 and 94 % when zoomed in.  So the lens is MAPPED, for each zoom that is
used: in about a minute it is sent to some thirty places, and says each time where it is
(Mapping, LensMap).  Between two of those zooms it goes by both maps; beyond them it is left alone.

WHAT THE CAMERA MEANS BY IT.  Not the distance: of something 643 mm from the head it says
"128mm".  But its numbers and the distances lie on a line, and that is learned from Auto Focus
with the camera on a subject whose place is known.  Now and then Auto Focus lands on something
else.  Then it is off the line, and left out.  Where somebody has put the focus right by eye and
pressed Set, that is learned from too, and never left out (Press, Scale).  On its way the lens
keeps to one even curve through all of them.  Where the mount stands, it has exactly what was
Set there (_right).

How much a press is worth goes by the zoom.  At 12 mm the focus can be 0.3 dioptres out
before anybody sees it, and so can Auto Focus; at 40 mm a tenth of that.  A press made zoomed
out therefore says little about where the lens has to be zoomed in.  Where that is not known
well enough, the lens is left alone for as long as it is likely the better picture (_better).

WHOEVER FOCUSES BY HAND IS RIGHT.  A move begins with the focus that they left, if the camera is
on the subject, and goes over to what the trial knows on the way.  During a move the lens is
theirs until it ends.  After an Auto Focus it goes over within three seconds, for that one may
have been a little out.  While Auto Focus still hunts nobody knows where the lens is, and then
the trial's own focus counts from the start (_hunts).

Tried on the bench on 2026-12-30: the lens is where it was sent 0.8 s after the command, as it
says itself, and the camera takes two or three commands a second.

No Qt.  tools/test_focus_follow.py runs it against a simulated mount, camera and lens.
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

import background_writer
from .protocol import MountFlag, MountState, PositionPayload

log = logging.getLogger(__name__)

FILE = Path.home() / "Documents" / "PTS" / "focus_trial.json"

# ---- what a command does ----------------------------------------------------------------

STEP      = 1 / 2048    # the camera takes no finer focus command
EDGE      = 0.004       # so closely are both ends of the lens's travel looked for,
PARTS     = 12          # and what is between them is tried in so many parts:
ABOUT     = 32          # so many tries, more or less
QUIET_S   = 1.1         # while the lens moves the camera reports every 0.4 to 1.0 s: after this it stands
NO_WORD_S = 1.8         # and if no report comes at all for so long, it is where it was
HUNTS_S   = 2.5         # but after Auto Focus its last word came up to 1.94 s later, once after 1.2 of silence
AT_LAST_S = 6.0         # one whose number never comes to rest is taken as it is after so long
# A lens that has not said a word for so long does not move at all.  One that is sent somewhere
# speaks within a second, but it took 5.5 when its camera had just been switched on (2026-12-30).
UNMOVED_S = 7.0
# When the app has just started, the mount says all it knows of the camera once in 12.3 s, and one
# word of it can get lost.  What has not come after two rounds, this lens never says.
ROUNDS_S  = 26.0

LISTENING = "Waiting to hear from the camera which lens it has. A few seconds."
NOT_READY = "The camera was not ready, so nothing was learned. Press {} again once it is."
NOT_SAID = "This lens does not say where it is focused, so the trial cannot work with it."
DEAD     = ("The lens does not move. Switch the camera off and on at its own switch, and try "
            "again.")
ODD      = "The lens gave answers that do not go together. Try again, with nobody at the lens."
SILENT   = ("The lens did not move, so nothing was learned. If the picture is sharp, press Set. If "
            "not, switch the camera off and on at its own switch.")
ELSEWHERE = ("The lens does not say that it is where it was sent. Move the Focus slider a little, "
             "and press Set again.")


def _close(said: float) -> float:
    """1000 / what the lens says, 0 at infinity.  The lens moves fairly evenly with this."""
    return 1000.0 / said


def _same(a: float, b: float) -> bool:
    return a == b or (math.isfinite(a) and math.isfinite(b) and abs(a - b) <= 0.02 * b)


class LensMap:
    """What the lens says at which command, at one zoom."""

    def __init__(self, lens: str, zoom: Optional[float], said, when: str = "") -> None:
        self.lens, self.zoom, self.when = lens, zoom, when
        self.said = dict(sorted(said))              # the command -> what the lens said
        cs = list(self.said)
        near, far = self.said[cs[0]], self.said[cs[-1]]
        # From the last command at which it still says the same as at the near end, to the
        # first at which it says the same as at the far one: outside, a command does nothing.
        first = [c for c, _ in itertools.takewhile(lambda x: _same(x[1], near), self.said.items())][-1]
        last  = [c for c, _ in itertools.takewhile(lambda x: _same(x[1], far),
                                                   reversed(self.said.items()))][-1]
        rows = [(c, _close(self.said[c])) for c in cs if first <= c <= last]
        self._table = []                            # (command, how close), the near end first
        for u, same in itertools.groupby(rows, key=lambda r: r[1]):
            c = [c for c, _ in same]
            self._table.append((sum(c) / len(c), u))
        if len(self._table) > 2 and u <= 0:
            # From some 100 m on it says "Inf" and moves on.  Where that begins, its line tells.
            c1, u1 = self._table[-2]
            c0, u0 = next((x for x in self._table[-3::-1] if x[1] > u1 + 2), self._table[0])
            self._table[-1] = (min(1.0, max(c[0], c1 + u1 * (c1 - c0) / (u0 - u1))), 0.0)
        self.near, self.far = self._table[0][1], self._table[-1][1]     # as close, and as far

    def command(self, close: float) -> float:
        """What to send for the lens to say 1000 / close; its end if it cannot go so far."""
        t = self._table
        if close >= t[0][1]:
            return t[0][0]
        for (c0, u0), (c1, u1) in zip(t, t[1:]):
            if close >= u1 and u0 > u1:
                return c0 + (c1 - c0) * (u0 - close) / (u0 - u1)
        return t[-1][0]

    def ends(self) -> str:
        (c0, u0), (c1, u1) = self._table[0], self._table[-1]
        return f"from {100 * c0:.1f} % ({_word(u0)}) to {100 * c1:.1f} % ({_word(u1)})"


def _there(says: float, sent: float) -> bool:
    """Is a lens that says this where it was sent?  Both as 1000 / what it says.  From 6 m on a
    single step of the lens changes its number by hundreds, so there they need not be alike."""
    return abs(says - sent) <= 0.1 * max(sent, 1.5) or max(says, sent) < 0.5


def _word(close: Optional[float]) -> str:
    return "nothing" if close is None else "Inf" if close <= 0 else f"{1000 / close:.0f}"


def _far(mm: float) -> str:
    return f"{mm / 10:.0f} cm" if mm < 9995 else f"{mm / 1000:.0f} m"


class Mapping:
    """Which command to try next, by what the lens said to the others: `now` is the one to
    send, and None at the end.  Then `failed` says why nothing came of it, or is empty."""

    def __init__(self) -> None:
        self.said: dict[float, Optional[float]] = {}
        self.failed = ""
        self.done = 0
        self._plan = self._tries()
        self.now: Optional[float] = next(self._plan)

    def answer(self, said: Optional[float]) -> None:
        self.said[self.now] = said
        self.done += 1
        if said is None and self.now != 1.0:
            self.failed, self.now = NOT_SAID, None
        else:
            self.now = next(self._plan, None)

    def _tries(self):
        # Both ends first: so a lens that does not move is found out soon.
        yield from (1.0, 0.0)
        if self.said[1.0] is None:                  # it was there already, and had never said so
            yield 1.0
        if _same(self.said[0.0], self.said[1.0]):   # it does not move; or one of its two words got lost
            yield from (1.0, 0.0)
        near, far = self.said[0.0], self.said[1.0]
        if _same(near, far) or near > far:
            self.failed = DEAD if _same(near, far) else ODD
            return
        yield from (0.25, 0.5, 0.75)
        sure: set[float] = set()
        while self.done < 2 * ABOUT:
            for end in (0.0, 1.0):                  # where the lens begins to move, and has arrived
                while True:
                    still, moved = self._edge(end)
                    if abs(moved - still) <= EDGE:
                        break
                    yield round((still + moved) / 2 / STEP) * STEP
            a, b = self._edge(0.0)[0], self._edge(1.0)[0]
            for i in range(1, PARTS):
                c = round((a + (b - a) * i / PARTS) / STEP) * STEP
                if min(abs(c - x) for x in self.said) > (b - a) / PARTS / 3:
                    yield c
            # A report can be lost, and then the lens seems to have stayed where it was, or on its way
            # there.  Both ends, where it leaves them, and what is odd between them are tried again
            # until they say the same twice, and then what was looked for by them.  It speaks only when
            # it moves, so the one where it is now comes last.
            again = {0.0, a, b, 1.0, *self._odd(a, b)} - sure
            if not again:
                break
            for c in sorted(again, key=lambda c: (c == self.now, c)):
                before = self.said[c]
                yield c
                if self.said[c] == before:
                    sure.add(c)
        if self._odd():
            self.failed = ODD

    def _edge(self, end: float) -> tuple[float, float]:
        """The last command from this end at which the lens says the same as at the end, and
        the next one."""
        cs = sorted(self.said, reverse=end > 0)
        i = next(i for i, c in enumerate(cs) if not _same(self.said[c], self.said[end]))
        return cs[i - 1], cs[i]

    def _odd(self, first: float = 2.0, last: float = 2.0) -> list[float]:
        """The ones that say the lens is nearer at the farther command; and between these two,
        where it moves, the ones that say it has not."""
        cs = sorted(self.said)
        pairs = [(a, b, self.said[a], self.said[b]) for a, b in zip(cs, cs[1:])]
        return sorted({c for a, b, x, y in pairs if x > y and not _same(x, y) for c in (a, b)}
                      | {b for a, b, x, y in pairs if x == y and first < a and b < last and b - a > EDGE})


# ---- what the camera means by it --------------------------------------------------------

DOT  = 0.015            # mm on the sensor: a point of the picture may get this big
LAST = 40000            # what a lens says at most before it says "Inf": 39009 was heard
LENS = 90.0             # mm from the head to the lens, about: what blurs a picture counts from there

# What is known of a lens before anybody has focused with it: where its numbers count from, mm
# from the head, and how many mm one of them is when it is zoomed to ZOOM; and by how much both
# may be out.  The first is the bench's lens, by 25 presses on 2026-12-30.
LENSES = {"OLYMPUS M.12-40mm F2.8": ((70.0, 4.44), (30.0, 0.3))}
ANY    = ((70.0, 4.4), (80.0, 1.5))
ZOOM   = 40.0


def sharp(zoom: Optional[float], f: Optional[float]) -> float:
    """How far out the focus may be before somebody sees it, dioptres."""
    return 1000 * DOT * (f or 2.8) / (zoom or 25.0) ** 2


def scatter(zoom: Optional[float], f: Optional[float]) -> float:
    """How far out the focus may well be, dioptres, where Auto Focus found the subject, or where
    somebody has put it by eye.  Both are alike: of 48 on the bench, zoomed in, 21 of them Set, one in
    three was out by more than 1.8 times what is still sharp (2026-12-30)."""
    return 1.8 * sharp(zoom, f) + 0.003


@dataclass
class Spot:
    """A subject, seen from somewhere on the rail."""
    distance: float                      # from the head to it, mm
    subject:  tuple                      # which one: where it is, mm
    rail:     float                      # where on the rail, mm, counted as the subject's x is
    zoom:     Optional[float]
    f:        Optional[float]


@dataclass
class Press:
    """What the lens said with the camera on a subject and the focus right: where Auto Focus came to
    rest, or where somebody has Set it.  It has all that a Spot has."""
    lens:     str
    zoom:     Optional[float]
    f:        Optional[float]
    said:     float                      # what the lens said then
    rail:     float
    subject:  tuple = ()
    distance: float = 0.0
    when:     str = ""
    sure:     bool = False               # somebody has seen that it is right: Set, or put by hand
    # As long as the app runs: the subject's button, and where the camera was aimed, in
    # degrees as the mount counts them, and in which of its counts.
    slot:     Optional[int] = None
    aim:      Optional[tuple] = None
    count:    int = 0

    def same_place(self, p: "Press") -> bool:
        return (self.lens == p.lens and tuple(self.subject) == tuple(p.subject)
                and abs(self.rail - p.rail) < 30 and _alike(self.zoom, p.zoom))


def _inverse(m: list) -> tuple[list, float]:
    """Of a matrix that has one, in whatever order it is worked out; and the logarithm of its
    determinant."""
    n, size = len(m), 0.0
    a = [row[:] + [float(i == j) for j in range(n)] for i, row in enumerate(m)]
    for i in range(n):
        size += math.log(a[i][i])
        a[i] = [x / a[i][i] for x in a[i]]
        for r in range(n):
            if r != i and a[r][i]:
                a[r] = [x - a[r][i] * y for x, y in zip(a[r], a[i])]
    return [row[n:] for row in a], size


def _dioptres(distance: float) -> float:
    """Of something so far from the head."""
    return 1000 / max(50.0, distance - LENS)


class Scale:
    """From how far away something is to what the lens has to say, by the focus presses.

    THE LINE    distance from the head  =  ahead + each mm x what the lens says

    is the same for every subject.  Both numbers are learned.  At the operator's first two tries
    the second one passed for known, 3.048 mm, a hundredth of a foot.  It is 4.5: of 25 presses on
    four subjects 23 lay on that line.  With the wrong number the trial threw out four that were
    right, and believed two that were not.  At another zoom the second number may be a little
    different, so that is learned as well.

    THE SUBJECTS are not quite where their aims say, or it is their near side that is in focus.  So
    each has a place of its own, that much farther along the rail and away from it, and all
    presses on it tell that together: on the bench it was 1 to 14 mm.  So the lens goes along a
    smooth curve.  It does not go through every press.  At the third try it did, with fourteen of
    them Set on one subject.  By eye it was once 204 from the home end and once 212, and 147 from
    two places where the subject is 45 mm farther away from one than from the other: between
    those the lens stopped on its way, and then it hurried.

    THE ODD ONES are Auto Focuses that lie off that curve by far.  Those on the bench were made from
    the home end, where it went for what stands 25 to 60 cm behind the subject.  Nothing goes by
    them.  But they are kept, because it takes some more to say which are odd.  What somebody has
    Set is never odd.  If it is far off, the subject is somewhere else than it was taught."""

    SIDE   = 10.0                   # mm: so far is a subject from where it was taught, each way,
    FAR    = 100.0                  # or, one time in ten, if somebody has Set the focus there, so far
    RULE   = 0.015                  # dioptres: and so far out the line itself, when it is known
    ODD    = 3.0                    # times as far off as is likely
    ZOOMED = 0.2                    # one number is so much more mm, or less, zoomed to 2.7 times as much
    TRIED  = 24                     # through every two of so many the line is tried

    def __init__(self, presses: list[Press], lens: str = "", hand: Optional[Press] = None) -> None:
        first, may = LENSES.get(lens, ANY)
        self._first, self._may = (*first, 0.0), (*may, self.ZOOMED)
        self._line = self._first
        self._moved: dict = {}      # a subject -> how far it is from where it was taught, along the rail and away
        used = [p for p in presses if not (hand and hand.same_place(p))] + [hand] * (hand is not None)
        self.sure = [p for p in used if p.sure]     # what somebody has seen to be right
        self._learn(used)
        out = {id(p) for p in presses if not p.sure and self._is_off(p)}
        # When two contradict each other, only a lens that is known tells which of them is wrong.
        self._odd = out if lens in LENSES or len(presses) - len(out) >= 2 else set()

    # ---- the line

    @property
    def ahead(self) -> float:
        return self._line[0]

    def each(self, zoom: Optional[float], line: Optional[tuple] = None) -> float:
        """How many mm one of the lens's numbers is."""
        _, each, zoomed = line or self._line
        return each * math.exp(zoomed * math.log((zoom or ZOOM) / ZOOM))

    def _at(self, said: float, zoom: Optional[float], line: Optional[tuple] = None) -> float:
        """Where the lens is focused when it says that, dioptres."""
        line = line or self._line
        return _dioptres(line[0] + self.each(zoom, line) * said)

    # ---- learning it

    def _learn(self, presses: list[Press]) -> None:
        """The line that most of them lie on, tried through every two of them; and from the best three
        of those on, the line and the places that fit all of them best."""
        likely = [self.likely(p) for p in presses]

        def cost(line) -> float:
            near = (abs(self._at(p.said, p.zoom, line) - _dioptres(p.distance)) / good
                    for p, good in zip(presses, likely))
            return (sum(min(self.ODD, x) ** 2 for x in near)
                    + sum(((x - f) / may) ** 2 for x, f, may in zip(line, self._first, self._may)))
        some = [p for p in presses[-self.TRIED:] if p.said < LAST]
        tries = [self._first] + [(self._first[0], (p.distance - self._first[0]) / p.said, 0.0) for p in some]
        for p, q in itertools.combinations(some, 2):
            if p.said != q.said and _alike(p.zoom, q.zoom):
                each = (p.distance - q.distance) / (p.said - q.said)
                tries.append((p.distance - each * p.said, each, 0.0))
        self._of = {}                               # a subject -> the presses on it
        for p in presses:
            self._of.setdefault(tuple(p.subject), []).append(p)
        self._side = dict.fromkeys(self._of, self.SIDE)
        best = min((self._fit(line, {}) for line in sorted((x for x in tries if x[1] > 0.2), key=cost)[:3]),
                   key=lambda x: round(x[0], 6))
        while True:
            # Nine times in ten a subject is where it was taught.  Which one is most likely not?
            self._take(best)
            gain, who = max(((self._alone(who, self.SIDE) - self._alone(who, self.FAR), who)
                             for who, on in self._of.items()
                             if self._side[who] < self.FAR and any(p.sure for p in on)), default=(0.0, None))
            if gain <= 2 * math.log(9):
                break
            self._side[who] = self.FAR
            best = self._fit(*best[1:3])

    def _take(self, found: tuple) -> None:
        _, self._line, self._moved, self._spread, self._own = found

    def _sum(self, who: tuple, side: float) -> tuple[float, list, list]:
        """What the presses on one subject say of the line's three numbers and its own two: how badly
        they fit, and what is to be solved for all five."""
        moved = self._moved.get(who, (0.0, 0.0))
        cost = sum(x * x for x in moved) / side ** 2 + 4 * math.log(side)
        h = [[float(i == j > 2) / side ** 2 for j in range(5)] for i in range(5)]
        g = [0.0] * 3 + [x / side ** 2 for x in moved]
        for p in self._of[who]:
            off, good = self.off(p), math.hypot(scatter(p.zoom, p.f), self.RULE)
            if not p.sure and self._is_off(p):
                cost += self.ODD ** 2
                continue
            if abs(off) > self.ODD * good:          # a single one does not bend all the others
                cost += self.ODD * (2 * abs(off) / good - self.ODD)
                good = math.sqrt(good * abs(off) / self.ODD)
            else:
                cost += (off / good) ** 2
            row = [x / good for x in self._row(p, p.said)]
            for i, x in enumerate(row):
                g[i] += x * off / good
                for j, y in enumerate(row):
                    h[i][j] += x * y
        return cost, h, g

    def _alone(self, who: tuple, side: float) -> float:
        """How badly the presses on that one fit, less is better, with the line as it is."""
        was = self._moved
        for _ in range(5):
            cost, h, g = self._sum(who, side)
            spread, size = _inverse([row[3:] for row in h[3:]])
            self._moved = {**self._moved, who: tuple(
                x - sum(a * b for a, b in zip(row, g[3:])) for x, row in zip(self._moved[who], spread))}
        self._moved = was
        return cost + size

    def _fit(self, line: tuple, moved: dict) -> tuple:
        """From there on to the line and the places that fit best.  How badly they do, less is
        better; the line, the places; and how far out all that may be."""
        for turn in range(5):
            self._line, self._moved = line, {who: moved.get(who, (0.0, 0.0)) for who in self._of}
            off = [(a - b) / may ** 2 for a, b, may in zip(line, self._first, self._may)]
            cost = sum((x * may) ** 2 for x, may in zip(off, self._may))
            h = [[float(i == j) / may ** 2 for j in range(3)] for i, may in enumerate(self._may)]
            own = {}
            for who in self._of:
                # A subject's own two are worked out by themselves: they matter to no other one.
                more, a, b = self._sum(who, self._side[who])
                spread, size = _inverse([row[3:] for row in a[3:]])
                by = [[sum(x * y for x, y in zip(row[3:], s)) for s in spread] for row in a[:3]]
                own[who] = spread, by, b[3:]
                cost += more + size
                for i in range(3):
                    off[i] += b[i] - sum(x * y for x, y in zip(by[i], b[3:]))
                    for j in range(3):
                        h[i][j] += a[i][j] - sum(x * y for x, y in zip(by[i], (a[3][j], a[4][j])))
            spread, size = _inverse(h)
            if turn == 4:
                return cost + size, line, self._moved, spread, own
            step = [sum(x * y for x, y in zip(row, off)) for row in spread]
            line = line[0] - step[0], max(0.2, line[1] - step[1]), max(-1.0, min(1.0, line[2] - step[2]))
            moved = {who: tuple(x - sum(a * b for a, b in zip(s, g)) + sum(by[i][n] * step[i] for i in range(3))
                                for n, (x, s) in enumerate(zip(self._moved[who], spr)))
                     for who, (spr, by, g) in own.items()}

    def _row(self, at, said: float) -> list[float]:
        """How much out() there changes with each of the line's three numbers and the subject's own two."""
        d, line = self._at(said, at.zoom), [0.0] * 3
        if d:                                       # not at infinity
            by, much = -d * d / 1000, self.each(at.zoom) * said
            line = [by, by * much / self._line[1], by * much * math.log((at.zoom or ZOOM) / ZOOM)]
        far, along, away = self._seen(at)
        return line + [_dioptres(far) ** 2 / 1000 * x for x in (along, away)]

    # ---- and what comes of it

    def _seen(self, at) -> tuple[float, float, float]:
        """How far the subject is from there, mm, by the place that it was learned to have; and how much
        that changes with each mm along the rail and away from it."""
        x, y, z = at.subject
        along, away = x - at.rail, math.hypot(y, z)
        more = self._moved.get(tuple(at.subject), (0.0, 0.0))
        far = math.hypot(along + more[0], away + more[1]) or 1.0
        return (at.distance + far - math.hypot(along, away), (along + more[0]) / far, (away + more[1]) / far)

    def likely(self, at) -> float:
        """How far off a press there may well be, dioptres, on a subject that nobody has focused on yet."""
        return math.hypot(scatter(at.zoom, at.f), self.RULE, self.SIDE * _dioptres(at.distance) ** 2 / 1000)

    def _is_off(self, p: Press) -> bool:
        return abs(self.off(p)) > self.ODD * self.likely(p)

    def odd(self, p: Press) -> bool:
        """Is it off by too much to go by it?"""
        return id(p) in self._odd

    def off(self, p: Press) -> float:
        """How far that press is off the curve, dioptres; more than 0: it is nearer."""
        return self.out(p, p.said)

    def out(self, at, said: float) -> float:
        """How far a lens that says that is off the subject, dioptres; more than 0: too near."""
        return self._at(said, at.zoom) - _dioptres(self._seen(at)[0])

    def behind(self, at, said: float) -> float:
        """And how far behind the subject that is, mm; less than 0: in front of it."""
        return self.ahead + self.each(at.zoom) * said - self._seen(at)[0]

    def says(self, at) -> float:
        """What the lens has to say for this to be sharp."""
        said = (self._seen(at)[0] - self.ahead) / self.each(at.zoom)
        return math.inf if said > LAST else max(1.0, said)

    def close(self, at) -> float:
        """The same as 1000 / that."""
        return _close(self.says(at))

    def closer(self, close: float, by: float, zoom: Optional[float]) -> float:
        """From 1000 / what the lens says to the same when it is focused so many dioptres nearer."""
        d = (self._at(1000 / close, zoom) if close else 0.0) + by
        said = (LENS + 1000 / d - self.ahead) / self.each(zoom) if d > 0 else math.inf
        return 0.0 if said > LAST else _close(max(1.0, said))

    def focused(self, close: float, zoom: Optional[float]) -> float:
        """By the line: how far from the head the lens is focused, mm, when it says 1000 / close."""
        return self.ahead + self.each(zoom) * 1000 / close if close else math.inf

    def doubt(self, at) -> float:
        """How far close() itself may be out there, dioptres."""
        row = self._row(at, self.says(at))
        line, mine = row[:3], row[3:]
        own, by, _ = self._own.get(tuple(at.subject)) or (
            [[self.SIDE ** 2, 0.0], [0.0, self.SIDE ** 2]], [[0.0] * 2] * 3, None)
        line = [x - sum(a * b for a, b in zip(b_, mine)) for x, b_ in zip(line, by)]
        return math.sqrt(self.RULE ** 2 + sum(a * b * self._spread[i][j] for i, a in enumerate(line)
                                              for j, b in enumerate(line))
                         + sum(a * b * own[i][j] for i, a in enumerate(mine) for j, b in enumerate(mine)))

    def known(self, at) -> bool:
        """Is it known there as well as one more Auto Focus would tell?"""
        return self.doubt(at) <= 1.1 * self.likely(at)


def _alike_zoom(a: Optional[float], b: Optional[float]) -> float:
    """1 at the same zoom, and nothing from a quarter more or less on."""
    if not a or not b:
        return float(a == b)
    return 1 - _ease((abs(math.log(a / b)) - 0.05) / 0.2)


# ---- along a move -----------------------------------------------------------------------

ASK_S      = 0.2        # the mount is asked where it is this often, unless somebody else asks
SEND_S     = 0.2        # and the lens gets a new command no more often than this
SPEED_S    = 0.4        # the slider's speed is taken over this long
# From a command until the lens is there: the Bluetooth link has its turns, and a command
# waits while the one before it is not answered.  Half the time until the next one counts too.
LEAD_S     = 0.4
OVER_S     = 3.0        # on the same subject the lens goes over to the trial's focus in this long;
EASE_S     = 0.8        # to another subject's along with the head, but in no less than this,
TURN_S     = 2.0        # and in this, if nobody knows how far the head is
TAIL_S     = 1.5        # the mount stands, the lens is there: so long are its last words waited for
LATE_S     = 2.5        # what the lens says can be from a command this old,
LOST_S     = 4.0        # and if it fits none of them for so long, it does not follow
ON_IT_DEG  = 4.0        # the camera is on the subject: an aim is put back by up to 3 degrees
OWN_MM     = 60.0       # so far on the rail from where the focus was Set, that has no hold any more,
OWN_ZOOM   = 0.25       # nor when it is zoomed by so much of that since
REST_S     = 1.6        # the lens is at rest when it has said nothing new for so long
PUT_S      = 0.6        # and the slider is let go of when it has not moved for so long
FITS       = 0.01       # of its travel: so closely does what it says fit where it was sent
PER_LINE   = 12         # commands in one line of the trace
LOOSE      = 12         # presses kept that belong to no subject yet,
LOOSE_S    = 1800       # and for how long: whoever was there may have gone since
KEPT       = 60         # and to one

_TURNING, _SLIDING = 0b0011, 0b0100                 # of a position answer's moving axes


def _ease(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


@dataclass
class _Pressed:
    """An Auto Focus, or Set, while the lens has not come to rest."""
    t:     float
    was:   Optional[float]
    set:   bool = False
    place: Optional[float] = None                   # of Set: where the lens was sent, if it is known,
    key:   Optional[tuple] = None                   # and with which subject chosen
    stood: Optional[PositionPayload] = None         # where the mount was when it was pressed
    spoke: Optional[float] = None                   # when the lens had its first word after that
    rest:  float = 0.0                              # when the lens had come to rest


@dataclass
class _Put:
    """The focus was put somewhere with the slider."""
    t:     float
    place: float                                    # where in the lens's travel,
    key:   Optional[tuple]                          # with which subject chosen, if one was,
    stood: Optional[PositionPayload]                # and from where, if the mount stood


@dataclass
class _Turn:
    """On the way from one focus to another."""
    t:     float
    slot:  Optional[int]                            # from this subject's,
    close: Optional[float]                          # or from where the lens is
    aim:   tuple                                    # where the head was
    off:   Optional[float] = None                   # it is on the subject already, and the lens so far off
    done:  float = 0.0
    seen:  list = field(default_factory=list)


@dataclass
class _Move:
    """A look-at move that the lens goes along with."""
    t:       float
    slot:    Optional[int] = None
    turn:    Optional[_Turn] = None
    held:    str = ""                               # why the lens is left alone from here on
    unknown: str = ""                               # and why it is for this subject
    still:   Optional[float] = None                 # since when the mount stands
    close:   Optional[float] = None                 # where the lens was sent last, as 1000 / what
    command: Optional[float] = None                 # it says, and as the command
    sent_t:  float = -math.inf
    lately:  list = field(default_factory=list)     # (when, close) of the last commands
    sent:    int = 0
    heard:   int = 0
    said:    Optional[float] = None
    lost_t:  Optional[float] = None
    lost:    bool = False
    trace:   list = field(default_factory=list)
    rest:    float = 2.0                            # from 1 on as somebody has Set it, at 0 as the curve has it;
    rest_at: Optional[tuple] = None                 # and when and where on the rail that was
    was:     float = 0.0                            # how quick the slider was until now, mm/s


@dataclass
class Shown:
    """What the window says of a mount."""
    missing:  str                                   # no mount or no camera, or empty
    lens:     str
    map:      str
    mapping:  Optional[float]                       # how far it is, 0 to 1, or None
    can_map:  bool
    subjects: list                                  # (name, what is known of its focus)
    press:    str                                   # what came of the last Auto Focus,
    set:      str                                   # and of Set, or what it is for
    focus:    Optional[float]                       # where the lens is in its travel, 0 near and 1 far,
    ends:     tuple                                 # and between which two it does anything
    can_focus: bool
    can_follow: bool
    now:      str
    trouble:  str


class FocusOf:
    """The trial on one mount.  Everything runs on the thread that calls tick()."""

    def __init__(self, mounts, mount_id: int, keep) -> None:
        self.id = mount_id
        self._mm = mounts
        self._keep = keep                           # writes maps and presses to the file
        self.maps: list[LensMap] = []
        self.presses: list[Press] = []
        self.on = False
        self.wanted = False                         # as somebody switched it last: that is kept, and
        self.fault = False                          # a fault of its own does not change it
        self.mapping: Optional[Mapping] = None
        self.stop_map = ""                          # why it is to stop, if it is
        self.trouble = ""
        self.press_said = self.set_said = ""
        self._map_said = ""
        self._scale: Optional[Scale] = None
        st = mounts.state(mount_id)
        # What this app sent the camera's focus, and when: a time that is not in here is
        # somebody's hand on it.
        self._sent_at = {k: st.cam_sent_at.get(k) for k in ("focus", "autofocus")}
        self._sent_to = st.cam_sent.get("focus")
        self._there_t: Optional[float] = None       # since when there is a camera,
        self._waited = False                        # and is that long enough to have heard all?
        self.said: Optional[float] = None           # what the lens says, and since when
        self._said_t = -math.inf
        self._zoom: Optional[float] = None          # and how far it is zoomed, and since when
        self._zoomed_t = -math.inf
        self._tried_t: Optional[float] = None
        self._map_t = 0.0
        self._map_zoom = self._before = None
        self._pressed: Optional[_Pressed] = None
        # Somebody has put the focus somewhere with the slider; and what that is once it is known
        # from where: right, until somebody focuses again.
        self._put: Optional[_Put] = None
        self._hand: Optional[Press] = None
        self._focused_t = -math.inf                 # and when they did that last, or Auto Focus
        self._by_hand = ""                          # that they have just done it, in words,
        self._held = ""                             # and that they did it on the way
        self._loose: list[tuple[float, Press, frozenset]] = []
        self._trusted: list[Press] = []
        self._move: Optional[_Move] = None
        self._left: Optional[float] = None          # where a move left the lens, if nobody focused since
        self._on: Optional[tuple] = None            # the subject that it was focused for last, if known
        self._places: list[tuple[float, float]] = []
        self._why = ""                              # it does not go along, as last said in the log
        self._asked = -math.inf
        self._read_t = -math.inf
        # What the mount's pan and tilt count from, against Set Ref; None: not known.
        self._zero: Optional[tuple[float, float]] = None
        self._count = 1
        self._ref, self._ref_on = st.ref_deg, False
        # What it said last about where it is aimed, when, and is that from the end of a look-at move?
        self._la, self._la_at, self._ended = st.look_at_status, -math.inf, False
        # Was it on such a move when it was looked at last; and where it stood then, if that was known.
        self._looked, self._known = False, None
        self._moved_t = -math.inf
        self._at_rest = False                       # did it stand when it was looked at last,
        self._chosen: Optional[tuple] = None        # and with which subject chosen?
        self._keys: Optional[list] = None
        self._unsettled = False

    # ---- what the camera and the mount say ------------------------------------------------

    def _state(self):
        return self._mm.state(self.id)

    @property
    def lens(self) -> str:
        return self._state().cam_adv.get("lens", "")

    @property
    def zoom(self) -> Optional[float]:
        adv = self._state().cam_adv
        return adv.get("zoom_mm") or adv.get("focal_mm")

    @property
    def f(self) -> Optional[float]:
        f = self._state().cam_adv.get("f_stop")
        return f if f and f > 0.5 else None         # just switched on, the camera says f/0.004

    def _no_camera(self) -> str:
        """Why there is nothing to be done with the lens now, or nothing."""
        st = self._state()
        if not st.connected:
            return "The mount is offline."
        if self._mm.cam_ble_state(self.id) is not True:
            return "The camera is not connected."
        # A press would be of a lens without a name, and the lens's old number, when it comes,
        # would pass for the answer to it.
        if not (self._waited or self.zoom and {"lens", "f_stop", "lens_distance"} <= st.cam_adv.keys()):
            return LISTENING
        return ""

    def scale(self) -> Scale:
        if self._scale is None:
            self._scale = Scale([p for p in self.presses if p.lens == self.lens], self.lens,
                                self._hand if self._hand and self._hand.lens == self.lens else None)
            self._scale_lens = self.lens
        elif self._scale_lens != self.lens:
            self._scale = None
            return self.scale()
        return self._scale

    def _maps(self) -> list[LensMap]:
        """The maps to go by: of this lens, and made at this zoom, or to both sides of it.  One from
        elsewhere does not do: zoomed in, the bench's lens would be out by up to 60 times what is
        still sharp by the map made zoomed out."""
        maps, zoom = self._mapped(), self.zoom
        near = any(_alike(m.zoom, zoom) for m in maps)
        return maps if near or zoom and maps and maps[0].zoom < zoom < maps[-1].zoom else []

    def _mapped(self) -> list[LensMap]:
        """All there are of this lens; and if it says how far it is zoomed, that they were made at."""
        return sorted((m for m in self.maps if m.lens == self.lens and bool(m.zoom) == bool(self.zoom)),
                      key=lambda m: m.zoom or 0)

    def command(self, close: float) -> float:
        """What to send for the lens to say 1000 / close, by the map made at this zoom, or by
        the ones to both sides of it."""
        maps, zoom = self._maps(), self.zoom or 0
        lo = [m for m in maps if (m.zoom or 0) <= zoom][-1:] or maps[:1]
        hi = [m for m in maps if (m.zoom or 0) >= zoom][:1] or maps[-1:]
        a, b = lo[0], hi[0]
        if a is b or not a.zoom:
            return b.command(close)
        w = math.log(zoom / a.zoom) / math.log(b.zoom / a.zoom)
        return a.command(close) * (1 - w) + b.command(close) * w

    def _close_at(self, command: float) -> float:
        """The other way round: 1000 / what the lens says there."""
        far, near = 0.0, max(m.near for m in self._maps())
        for _ in range(40):
            close = (far + near) / 2
            if self.command(close) > command:
                far = close
            else:
                near = close
        return near if near > 1000 / LAST else 0.0

    def _fits(self, place: float) -> bool:
        """Does the lens say that it is there?"""
        return self.said is not None and FITS >= abs(
            self.command(_close(self.said)) - self.command(self._close_at(place)))

    def _sent(self) -> Optional[float]:
        """Where the lens was sent last, if it can still be there: not if Auto Focus has had it
        since, or if it says something else long after.  And not if it was zoomed, for then it goes
        elsewhere in its travel by itself, and is focused as far away as before."""
        st = self._state()
        t = st.cam_sent_at.get("focus", -math.inf)
        if t <= max(self._zoomed_t, st.cam_sent_at.get("autofocus", -math.inf)):
            return None
        sent = st.cam_sent["focus"]
        return sent if self._said_t < t + LATE_S or self._fits(sent) else None

    def place(self) -> Optional[float]:
        """Where the lens is in its travel, 0 near and 1 far; None: not known."""
        if not self._maps():
            return None
        sent = self._sent()                         # what it says is a whole number, and late
        return sent if sent is not None or self.said is None else self.command(_close(self.said))

    def _here(self) -> Optional[float]:
        """The same as 1000 / what the lens says there."""
        place = self.place()
        return None if place is None else self._close_at(place)

    def step(self, nearer: bool) -> Optional[float]:
        """The place one step from there, half of what anybody can see."""
        here = self.place()
        if here is None:
            return None
        way, half = 1 if nearer else -1, sharp(self.zoom, self.f) / 2
        there = self.command(self.scale().closer(self._here(), way * half, self.zoom))
        first, last = self._ends()
        return max(first, min(last, here - way * max(2 * STEP, abs(there - here))))

    def _ends(self) -> tuple[float, float]:
        """Between which two places it does anything, at this zoom."""
        maps = self._maps()
        return (self.command(max(m.near for m in maps)), self.command(0.0)) if maps else (0.0, 1.0)

    def _send(self, command: float) -> None:
        self._mm.send_cam_focus(self.id, command)
        st = self._state()
        self._sent_at["focus"], self._sent_to = st.cam_sent_at.get("focus"), st.cam_sent.get("focus")

    # ---- where things are -------------------------------------------------------------------

    @staticmethod
    def _key(s) -> Optional[tuple]:
        return (round(s.x_mm), round(s.y_mm), round(s.z_mm)) if s and s.valid else None

    def _subject(self, slot: Optional[int]):
        subjects = self._state().subjects
        s = subjects[slot] if slot is not None and 0 <= slot < len(subjects) else None
        return s if s and s.valid else None

    def _slot(self, key: Optional[tuple]) -> Optional[int]:
        """Which button has that subject, if it is still there?"""
        return next((i for i, s in enumerate(self._state().subjects) if key and self._key(s) == key), None)

    def _rail(self, pos: PositionPayload) -> float:
        """Where the mount is on the rail, as a subject's x counts."""
        return -pos.slider_mm if self._state().last_config_report.slider_invert else pos.slider_mm

    def _spot(self, slot: int, rail: float) -> Spot:
        s = self._subject(slot)
        return Spot(self._look(rail, s)[0], self._key(s), rail, self.zoom, self.f)

    def _look(self, rail: float, s) -> tuple[float, float, float]:
        """From there to the subject: how far, mm, and the pan and tilt to it."""
        up = math.radians(self._state().last_config_report.slider_tilt_deg)
        dx, dy = s.x_mm - rail * math.cos(up), s.y_mm - rail * math.sin(up)
        flat = math.hypot(dx, s.z_mm)
        return (math.hypot(flat, dy), math.degrees(math.atan2(dx, s.z_mm)),
                math.degrees(math.atan2(dy, flat)))

    def _counted(self, pos: PositionPayload) -> tuple[float, float]:
        """Pan and tilt as the reference is added to them."""
        c = self._state().last_config_report
        return (-pos.pan_deg if c.pan_invert else pos.pan_deg,
                -pos.tilt_deg if c.tilt_invert else pos.tilt_deg)

    def _off(self, rail: float, counted: tuple, s) -> Optional[float]:
        """How far a camera aimed like that is off the subject, degrees; None: not known."""
        if self._zero is None:
            return None
        _, pan, tilt = self._look(rail, s)
        across = math.remainder(counted[0] + self._zero[0] - pan, 360)
        return math.hypot(across * math.cos(math.radians(tilt)), counted[1] + self._zero[1] - tilt)

    def _stands_at(self) -> Optional[PositionPayload]:
        """Where the mount stands, if it has said so since it moved last."""
        st = self._state()
        return st.position if (st.position is not None and st.position_at > self._moved_t
                               and not st.position.moving_mask & (_TURNING | _SLIDING)) else None

    def _find_zero(self, now: float) -> None:
        """What the mount's pan and tilt count from.  It says so at Set Ref.  And as a subject
        is chosen, just before it turns there, and as a look-at move ends, it says where it is
        aimed against that: with where its motors stood at that moment, the difference is it.

        That comes a moment before the word that it has set off, or that it stands.  Until
        2026-12-31 the second kind was dropped if that word had not come yet, so after a restart
        of the app the aim could stay unknown for slide after slide."""
        st, stood, looked = self._state(), self._at_rest, self._looked
        on = bool(st.flags & MountFlag.REF_SET)
        if self._ref_on and not on:                 # it has started again, and counts from nought
            self._zero = None
            self._count += 1
        self._ref_on = on
        if st.ref_deg is not self._ref:
            self._ref = st.ref_deg
            if self._ref:                           # its motors count on as they did
                self._zero, self._unsettled = tuple(self._ref), True
        pos, la = self._stands_at(), st.look_at_status
        if pos and st.position_at <= self._la_at:   # when it said that, a stick may have had the head
            pos = None
        known, self._known, leaves = self._known, pos, False
        if la is not self._la:
            self._la, self._la_at, self._known, self._ended = la, now, None, False
            if la and la.ref_set:
                if stood:
                    pos, leaves = known or pos, True
                else:                               # without a subject a stick may have had it till now
                    self._ended = looked and la.subject_id != 0xFF
        self._at_rest = st.connected and st.state in (MountState.IDLE, MountState.ERROR)
        self._looked = st.connected and st.state in (MountState.LOOK_AT_MOVE, MountState.LOOK_AT_PRE_AIM)
        self._chosen = self._key(self._subject(st.active_subject_id))
        # As it leaves, that goes with where it was known to stand; as a look-at move ends, with where
        # it is found to stand, if nothing else moves it first.
        if pos and (leaves or self._ended):
            if abs(self._rail(pos) - la.slider_pos_mm) < 0.5:
                pan, tilt = self._counted(pos)
                self._take_zero((la.pan_deg - pan, la.tilt_deg - tilt))
        self._ended = self._ended and not pos and (self._at_rest or self._looked)
        if (on and not pos and (self._zero is None or self._ended) and self._at_rest
                and now - self._asked >= 0.5):
            self._asked = now
            self._mm.ask_position(self.id)
        if not self._at_rest:
            if now - self._moved_t > 0.5:           # it leaves the place that they were about
                self.press_said = self.set_said = ""
            self._moved_t = now

    def _take_zero(self, zero: tuple) -> None:
        if self._zero is None or max(abs(a - b) for a, b in zip(zero, self._zero)) > 0.5:
            if self._zero is None:
                log.info("FOCUS cam%d: it is known from now on where the camera is aimed", self.id)
            else:
                self._count += 1                    # what was aimed before cannot be compared
            self._zero, self._unsettled = zero, True

    def switch(self, on: bool) -> None:
        self.on = self.wanted = on
        self.trouble = self._why = ""
        self.fault = False
        log.info("FOCUS cam%d following switched %s", self.id, "ON" if on else "off")
        self._keep()

    def give_up(self) -> None:
        """There is a mistake in here.  It must not be anybody's but the trial's."""
        log.exception("FOCUS cam%d THE TRIAL HAS A FAULT, and is switched off", self.id)
        self.fault, self.on, self.mapping, self._move, self._pressed = True, False, None, None, None
        self._put = None
        self.trouble = "The trial has a fault and has switched itself off. The log says what it was."

    # ---- a map ------------------------------------------------------------------------------

    def map_lens(self, now: float) -> None:
        self.trouble, self.fault = "", False
        self._map_said = self._no_camera()
        if self._map_said:
            return
        self.mapping, self._tried_t, self.stop_map = Mapping(), None, ""
        self._left = None
        self._map_t, self._map_zoom = now, self.zoom
        # It is to go back there; and what it says may be from before somebody moved the slider.
        self._before = self._here() if self._maps() else self.said and _close(self.said)
        log.info("FOCUS cam%d map: begun, %s; the lens says %s", self.id, self._lens_words(),
                 "nothing" if self.said is None else f"{self.said:g}")

    def _go_on_mapping(self, now: float, by_hand: str) -> None:
        zoom = self.zoom
        why = self.stop_map or by_hand or self._no_camera() or (
            "The zoom was moved meanwhile. Map the lens again where it is to stay."
            if zoom and self._map_zoom and abs(math.log(zoom / self._map_zoom)) > 0.03 else "")
        if why:
            self._end_map(now, why, bool(by_hand))
            return
        if self._tried_t is not None:
            # With both ends it begins, and the camera may have been switched on just now.
            first = UNMOVED_S if self.mapping.done < 2 else 0.0
            if self._said_t > self._tried_t:
                if now - self._said_t < QUIET_S and now - self._tried_t < first + AT_LAST_S:
                    return
            elif now - self._tried_t < max(first, NO_WORD_S):
                return
            self.mapping.answer(self.said)
        if self.mapping.now is None:
            self._end_map(now, self.mapping.failed)
        else:
            self._tried_t = now
            self._send(self.mapping.now)

    def _end_map(self, now: float, why: str, by_hand: bool = False) -> None:
        m, self.mapping = self.mapping, None
        made = None
        # Good for finding the way back too, as long as it has both ends.
        if 0.0 in m.said and 1.0 in m.said and None not in m.said.values() and not m.failed:
            made = LensMap(self.lens, self._map_zoom, m.said.items(), time.strftime("%Y-%m-%d %H:%M"))
        if why:
            self._map_said = why
            log.warning("FOCUS cam%d map: given up after %d tries: %s", self.id, m.done, why)
        else:
            self._map_said = ""
            self.maps = [x for x in self.maps
                         if x.lens != made.lens or not _alike(x.zoom, made.zoom)] + [made]
            self._keep()
            log.info("FOCUS cam%d map: %s, %d tries in %.0f s: the lens moves %s", self.id,
                     self._lens_words(), m.done, now - self._map_t, made.ends())
        if m.said:
            log.info("FOCUS cam%d map: %s", self.id,
                     "  ".join(f"{100 * c:.2f}%={s if s is None else format(s, 'g')}"
                               for c, s in sorted(m.said.items())))
        if by_hand or self._tried_t is None or self._no_camera():
            return
        # And back to where the focus was, if it is known where that is at this zoom.
        maps = [x for x in self._maps() + [made] if x is not None and _alike(x.zoom, self.zoom)]
        if self._before is not None and maps:
            self._send(maps[0].command(self._before))
        else:
            self._mm.send_cam_autofocus(self.id)

    # ---- focused with the camera on a subject ---------------------------------------------------

    def set_it(self, now: float) -> None:
        """Somebody sees that the focus is right: it is kept for the subject the camera is on."""
        self._look_for_hands(now)                   # they have done that before, and not after
        self.set_said = NOT_READY.format("Set") if self._no_camera() or self.said is None else "Set…"
        if self.set_said == "Set…":
            if self._move and self._bound_for() is None:
                self._end_move(now)                 # as it is now, and not where the last bit would take it
            self._pressed = _Pressed(
                now, self.said, True, self._sent() if self._maps() else None,
                self._chosen, self._stands_at())
            self.press_said, self._asked = "", now
            self._mm.ask_position(self.id)

    def _tell(self, by_set: bool, words: str) -> None:
        """What came of it, beside the button that was pressed."""
        self.press_said, self.set_said = ("", words) if by_set else (words, "")

    def _wait_for_press(self, now: float) -> None:
        p, st = self._pressed, self._state()
        if p is None:
            return
        what = "Set" if p.set else "Auto Focus"
        if p.t <= self._zoomed_t:
            p.place = None                          # it is elsewhere in its travel now: what it says counts
        if p.spoke is None and self._said_t > p.t:
            p.spoke = self._said_t
        # Auto Focus hunts, so the lens speaks even if all was sharp before: 8 of 8 on the bench.
        # In a camera that has been on for days it may be dead, and then where the lens is has
        # nothing to do with what is in front of it.  Not so if it is pressed again while the
        # lens still speaks of the first time: on 2026-12-31 that second press got no word.
        why = self._no_camera()
        if why or not p.set and p.spoke is None and now - p.t >= UNMOVED_S:
            self._pressed = None
            self._tell(p.set, NOT_READY.format(what) if why else SILENT)
            log.warning("FOCUS cam%d %s: nothing learned, %s", self.id, what, why or (
                "THE LENS SAID NOTHING, so it has not moved from %s" % _word(p.was and _close(p.was))))
            return
        fresh = st.position_at > (p.rest or p.t)
        if p.stood is None and fresh and not p.rest:
            p.stood = st.position
        elif not fresh and (p.rest or p.stood is None) and now - self._asked >= 0.4:
            self._asked = now                       # an answer can get lost
            self._mm.ask_position(self.id)
        # Set, and off it goes at once: all is known that there is to know.  Its answers tell that it
        # has set off up to 0.1 s before its state does.
        moves = self._moved_t > p.t or st.position_at > p.t and st.position.moving_mask & (_TURNING | _SLIDING)
        leaves = bool(moves) and p.place is not None and p.stood is not None
        if not p.rest and not leaves:
            if p.set:
                rests = p.place is not None and self._fits(p.place) or (
                    now - max([self._said_t, *filter(None, self._sent_at.values())]) >= REST_S)
            else:
                rests = p.spoke is not None and (now - max(self._said_t, p.t) >= REST_S or
                                                 now - p.spoke >= AT_LAST_S)
            if rests and (p.stood is not None or now - p.t >= 2.0):
                p.rest, self._asked = now, now
                self._mm.ask_position(self.id)
            return
        if not (fresh or leaves) and now - p.rest < 2.0:
            return
        self._pressed = None
        stands = p.stood if leaves else st.position if fresh else None
        if stands is None or p.stood is None or st.last_config_report is None:
            self._tell(p.set, f"The mount did not say where it stands. Press {what} again.")
            return
        if (p.stood.moving_mask | stands.moving_mask) & (_TURNING | _SLIDING) or max(
                abs(p.stood.slider_mm - stands.slider_mm), abs(p.stood.pan_deg - stands.pan_deg),
                abs(p.stood.tilt_deg - stands.tilt_deg)) > 0.3:
            self._tell(p.set, f"The mount was moving. Press {what} once it stands.")
            log.info("FOCUS cam%d %s: the lens says %g, but the mount moved meanwhile", self.id, what,
                     self.said)
            return
        said, sent = self.said, p.place
        if sent is not None:                        # that is known more finely than what it says there
            if not leaves and self._said_t <= st.cam_sent_at["focus"] and not self._fits(sent):
                self._tell(True, ELSEWHERE)         # its word was lost, or it does not move
                log.warning("FOCUS cam%d Set: nothing learned, the lens says %g and was sent to %.2f %%",
                            self.id, said, 100 * sent)
                return
            said = 1000 / close if (close := self._close_at(sent)) else math.inf
        press = Press(self.lens, self.zoom, self.f, said, self._rail(stands),
                      when=time.strftime("%Y-%m-%d %H:%M"), sure=p.set, aim=self._counted(stands),
                      count=self._count)
        slot = st.active_subject_id if p.key is None else self._slot(p.key)
        s = self._subject(slot)
        off = s and self._off(press.rail, press.aim, s)
        if s and (off is None or off <= ON_IT_DEG):
            self._note(press, slot, s, True, p.was)
            if off is None:                         # to be looked at again once that is known
                self._trusted = self._trusted[1 - LOOSE:] + [press]
            return
        # For a subject that is only being taught: it is known who it was when that is done.
        self._loose = self._loose[1 - LOOSE:] + [(now, press, frozenset(map(self._key, st.subjects)))]
        self._tell(p.set, "Focus kept for the subject that is being taught. For one that is there, "
                          f"choose it first, then press {what}.")
        log.info("FOCUS cam%d %s: the lens says %g (was %s), at %.1f mm on the rail, and no subject is "
                 "chosen%s: kept for one that is taught here", self.id, what, said, p.was, press.rail,
                 f" that is there, but {off:.1f}° beside it" if off else "")

    def _note(self, p: Press, slot: int, s, last: bool, was: Optional[float] = None) -> None:
        """That press was on this subject.  Has nobody focused since?"""
        p.slot, p.subject, p.distance = slot, self._key(s), self._look(p.rail, s)[0]
        if last:
            self._hand, self._scale, self._on = None, None, p.subject
        # What is Set takes the place of whatever there was here, so it is held against the others.
        scale = self.scale() if not p.sure else Scale(
            [x for x in self.presses if x.lens == p.lens and not x.same_place(p)], p.lens)
        thought, out, doubt = scale.says(p), scale.out(p, p.said), scale.doubt(p)
        by = scale.behind(p, p.said)
        beside = "far behind" if by > 10000 else f"{_far(abs(by))} {'behind' if by > 0 else 'in front of'}"
        self.presses = self.presses[1 - KEPT:] + [p]
        # Of several at one place the newest counts.  But one that is odd does not take the place of
        # one that was right, and what somebody has Set stays until they Set it again.
        self._scale = None
        odd = self.scale().odd
        there = [x for x in self.presses if x is not p and x.same_place(p)]
        kept = None if p.sure else next((x for x in there if x.sure), None)
        gone = [x for x in there if p.sure or not x.sure and (odd(x) or not odd(p))]
        self.presses = [x for x in self.presses if not any(x is g for g in gone)]
        self._scale = None
        self._keep()
        log.info("FOCUS cam%d %s: the lens says %g (was %s) on '%s', %.0f mm from the head, at %.1f mm "
                 "on the rail, %s.  The trial would have had %.0f: %+.3f dioptres off, it was sure to "
                 "%.3f, and %.3f is still sharp", self.id, "Set" if p.sure else "Auto Focus", p.said,
                 was, s.name, p.distance, p.rail, self._lens_words(p), thought, out, doubt,
                 sharp(p.zoom, p.f))
        scale = self.scale()
        # Wherever the others have it: it may be just what somebody has Set.
        same = kept and abs(scale.out(p, p.said) - scale.out(p, kept.said)) <= 2 * scale.likely(p)
        if scale.odd(p) and not same:
            self._tell(False, f"Auto Focus landed {beside} {s.name}, so it is left out. " + (
                "The focus that was Set here stays." if kept else
                "Put it right with the Focus slider, and press Set."))
            log.warning("FOCUS cam%d THAT PRESS IS ODD: %s", self.id, self.press_said)
        elif kept:
            self._tell(False, f"{s.name} keeps the focus that was Set here. To change it, press Set.")
        else:
            words = f"Focus {'set' if p.sure else 'learned'} for {s.name}, {_far(p.distance)} away."
            if p.sure and abs(out) > scale.ODD * scale.likely(p):
                words += f" By the other points the lens is {beside} it."
            self._tell(p.sure, words)
        log.info("FOCUS cam%d line: distance = %.0f mm + %.3f mm x what the lens says, from %d presses; "
                 "off that, dioptres: %s", self.id, scale.ahead, scale.each(p.zoom), len(self.presses),
                 " ".join(f"{scale.off(x):+.3f}{' (odd)' if scale.odd(x) else ' (Set)' if x.sure else ''}"
                          for x in self.presses if x.lens == p.lens))

    def _find_hand(self, now: float) -> None:
        """Where did the mount stand when the focus was put by hand, and on which subject was the
        camera?"""
        st, put = self._state(), self._put
        if put is None:
            return
        if (put.t <= self._zoomed_t or not self._maps() or st.last_config_report is None
                or self._no_camera()):
            self._put = None
            return
        key = put.key or self._key(self._subject(st.active_subject_id))
        if self._moved_t > put.t:
            # Put on the way, it is right for a moment only, and not where the mount stops later.
            if put.stood is None:
                self._put = None
                return
        else:
            fresh = self._stands_at() if st.position_at > put.t else None
            put.stood = fresh or put.stood
            if fresh is None and now - self._asked >= 0.4:
                self._asked = now
                self._mm.ask_position(self.id)
            # The slider is not let go of yet; or the subject is being taught, and is chosen when
            # that is done.
            if fresh is None or key is None or now - put.t < PUT_S:
                return
        self._put = None
        slot = self._slot(key)
        s = self._subject(slot)
        rail, aim = self._rail(put.stood), self._counted(put.stood)
        off = s and self._off(rail, aim, s)
        if s is None or off is not None and off > ON_IT_DEG:
            return
        close = self._close_at(put.place)
        p = Press(self.lens, self.zoom, self.f, 1000 / close if close else math.inf, rail, key,
                  self._look(rail, s)[0], sure=True, slot=slot, aim=aim, count=self._count)
        log.info("FOCUS cam%d by hand: %.2f %% (%s) on '%s', %.0f mm from the head, at %.1f mm on the "
                 "rail: a move from here begins with that.  The trial would have had %.0f", self.id,
                 100 * put.place, _word(close), s.name, p.distance, rail, self.scale().says(p))
        self._hand, self._scale, self._on = p, None, key

    def _settle(self, now: float) -> None:
        """A subject was taught, or taught again with a third aim, or it has only now become
        known where the camera was aimed: which presses were on it?"""
        st = self._state()
        keys = [self._key(s) for s in st.subjects]
        if keys != self._keys:
            self._unsettled |= self._keys is not None
            self._keys = keys
        if not self._unsettled or self._zero is None or st.last_config_report is None:
            return
        self._unsettled = False
        changed = False
        for p in self.presses + [self._hand] * (self._hand is not None):
            s = self._subject(p.slot) if p.count == self._count else None
            if s and tuple(p.subject) != self._key(s) and self._off(p.rail, p.aim, s) <= ON_IT_DEG:
                p.subject, p.distance = self._key(s), self._look(p.rail, s)[0]
                changed = True
        for p in self._trusted:
            s = self._subject(p.slot) if p.count == self._count else None
            if s and p in self.presses and self._off(p.rail, p.aim, s) > ON_IT_DEG:
                log.info("FOCUS cam%d the Auto Focus at %.1f mm on the rail was not on '%s' after "
                         "all: forgotten", self.id, p.rail, s.name)
                self.presses.remove(p)
                self._hand = None if self._hand is p else self._hand
                changed = True
        self._trusted = []
        if changed:
            self._scale = None
            self._keep()
        for loose in self._loose[:]:
            t, press, there = loose
            if press.count != self._count or now - t > LOOSE_S:
                self._loose.remove(loose)
                continue
            for slot, s in enumerate(st.subjects):
                key = self._key(s)
                if key and key not in there and self._off(press.rail, press.aim, s) <= ON_IT_DEG:
                    self._loose.remove(loose)
                    self._note(press, slot, s, t >= self._focused_t)
                    break

    # ---- along a move -----------------------------------------------------------------------

    def _bound_for(self) -> Optional[int]:
        """The subject the head is being kept on, or turned to: its button, or None."""
        st = self._state()
        slot = st.active_subject_id
        if not st.connected or self._subject(slot) is None or st.last_config_report is None:
            return None
        if st.state in (MountState.LOOK_AT_MOVE, MountState.LOOK_AT_PRE_AIM, MountState.JOGGING):
            return slot
        # A recall leaves the subject chosen, and takes the camera away from it.
        return slot if st.state == MountState.MOVING_TO_POS and st.target_slot >= 8 else None

    def _where(self, now: float) -> Optional[tuple[PositionPayload, float, float]]:
        """The newest answer, where the mount will be on the rail in LEAD_S, and how fast it goes."""
        st = self._state()
        at, pos = st.position_at, st.position
        if pos is not None and at > self._read_t:
            self._read_t = at
            self._places.append((at, self._rail(pos)))
            while len(self._places) > 2 and at - self._places[1][0] >= SPEED_S:
                self._places.pop(0)
        if not self._places or now - at > 1.0:
            return None
        (t0, a), (t1, b) = self._places[0], self._places[-1]
        speed = (b - a) / (t1 - t0) if pos.moving_mask & _SLIDING and t1 - t0 >= 0.15 else 0.0
        return pos, b + speed * (now - t1 + LEAD_S), abs(speed)

    def _follow(self, now: float, by_hand: str) -> None:
        m, slot, st = self._move, self._bound_for(), self._state()
        if slot is None:
            self._held = ""                         # that was until here
        if m is None and (slot is None or not self.on or self.mapping or not self._maps()
                          or self._no_camera()):
            self._places = []
            self._read_t = st.position_at           # an older answer says nothing about this move
            if self.on and slot is not None and not self.mapping:
                why = self._no_camera() or f"{self._lens_words()}, and not mapped at this zoom"
                if why != self._why:
                    self._why = why
                    log.info("FOCUS cam%d does not go along: %s", self.id, why)
            return
        stands = m is not None and slot is None
        if stands:
            m.still = m.still or now
        if now - max(st.position_at, self._asked) >= ASK_S - 0.02:
            self._asked = now
            self._mm.ask_position(self.id)
        where = self._where(now)
        if m is None:
            # Not a zoom on a mount that stands: only pan, tilt and the slider change anything.
            if where is None or not where[0].moving_mask & (_TURNING | _SLIDING):
                return
            by_hand = self._held                    # since it is on its way; and not just before that
            m = self._move = _Move(now, said=self.said)
            self.trouble = self._why = ""
            log.info("FOCUS cam%d goes along, %s", self.id, self._lens_words())
        if by_hand and not m.held:
            m.held = by_hand
            if not stands:
                log.info("FOCUS cam%d: %s The lens is left alone for the rest of this move",
                         self.id, by_hand)
        why = self._no_camera() or ("" if self.on else "The trial was switched off.") or (
            "" if self._maps() else "The lens is not mapped at this zoom.")
        if why:
            self._why = why
            self._end_move(now, why)
            return
        if self.said != m.said:
            m.said = self.said
            m.heard += 1
            self._trace(m, f"{now - m.t:.2f} said {self.said:g}")
        if not stands:
            m.still = None
            if slot != m.slot and where is not None:
                self._turn_to(now, m, slot, where)
        elif (m.held or now - max(m.still, m.sent_t) > TAIL_S
                or st.state not in (MountState.IDLE, MountState.ERROR)):
            self._end_move(now)                     # at rest, or taken somewhere else
            return
        if where is None or m.slot is None or m.held or self._subject(m.slot) is None:
            return
        if m.unknown:
            if not self._better(now, m.slot, where[1]):
                return
            m.unknown = ""
            m.turn = self._from_here(now, m, m.slot, self._here(), where)
            log.info("FOCUS cam%d by now the lens, at %s, is out by more than the trial is likely to "
                     "be: it goes along from here", self.id, _word(self.said and _close(self.said)))
        ends = self._maps()[0]
        self._rest(now, m, where[0], where[2])
        close = max(ends.far, min(ends.near, self._aim_for(now, m, *where[:2])))
        command = round(self.command(close) / STEP) * STEP
        if command != m.command and now - m.sent_t >= SEND_S - 0.02:
            self._send(command)
            m.close, m.command, m.sent_t = close, command, now
            self._left, self._on = close, self._key(self._subject(m.slot))
            m.lately = m.lately[-20:] + [(now, close)]
            m.sent += 1
            away = self._look(where[1], self._subject(m.slot))[0]
            self._trace(m, f"{now - m.t:.2f} {where[0].slider_mm:.1f} {away:.0f} "
                           f"{100 * command:.2f}% {_word(close)}")
        self._check_lens(now, m)

    def _hunts(self, now: float) -> bool:
        """Has Auto Focus still got the lens, as far as is known?  What that says on the way is not
        where it comes to rest."""
        t = self._sent_at["autofocus"]
        if t is None or t < (self._sent_at["focus"] or -math.inf) or now - t > AT_LAST_S:
            return False
        return now - t < HUNTS_S or self._said_t <= t or now - self._said_t < QUIET_S

    def _turn_to(self, now: float, m: _Move, slot: int, where: tuple) -> None:
        """The head is on its way to this subject from here on, and the focus with it."""
        s, spot = self._subject(slot), self._spot(slot, where[1])
        # From the subject before, which the slider still changes, or from where the lens is.
        close = m.close if m.close is not None else self._here()
        if m.slot is None:
            m.turn = self._from_here(now, m, slot, close, where)
        else:
            m.turn = _Turn(now, None if m.unknown or m.turn else m.slot, close, self._counted(where[0]))
        m.unknown = "" if self._better(now, slot, where[1]) else (
            f"{s.name}: not known well enough at this zoom. Choose it, let the mount stand, and "
            "press Auto Focus.")
        self.trouble = m.unknown
        if m.unknown:
            m.close = m.command = None              # wherever the lens is taken meanwhile
        log.info("FOCUS cam%d on '%s', %.0f mm from the head: %s, sure to %.3f dioptres, %.3f is "
                 "still sharp%s", self.id, s.name, spot.distance,
                 f"the lens has to say {self.scale().says(spot):.0f}", self.scale().doubt(spot),
                 sharp(self.zoom, self.f),
                 ": NOT KNOWN WELL ENOUGH, the lens is left alone" if m.unknown else "")
        m.slot = slot

    def _from_here(self, now: float, m: _Move, slot: int, close: Optional[float], where: tuple) -> _Turn:
        """From where the lens is, to that subject."""
        turn, rail = _Turn(now, None, close, self._counted(where[0])), self._rail(where[0])
        off = self._off(rail, turn.aim, self._subject(slot))
        if off is not None and self._hunts(now):
            # Then it is for the subject that is in the picture, and that may be this one already.
            beside = {i: self._off(rail, turn.aim, s) for i, s in enumerate(self._state().subjects) if self._key(s)}
            on = min(beside, key=beside.get)
            if beside[on] <= ON_IT_DEG:
                turn.slot = on
        # Another one can be almost in the same direction: to that it goes along with the head.
        elif close is not None and off is not None and off <= ON_IT_DEG and (
                self._on in (None, self._key(self._subject(slot)))):
            turn.off = close - self._right(m, slot, where[1])
        return turn

    def _better(self, now: float, slot: int, rail: float) -> bool:
        """Is the subject likely sharper with the lens where the trial would have it, than with
        the lens as it is?  Yes if the trial is sure enough; or if it was the trial that left it
        there, for then what it does not know is in the picture already; or if the lens is out
        by more than the trial may be."""
        spot, scale = self._spot(slot, rail), self.scale()
        if scale.known(spot) or self.said is None:
            return True
        if self._left is not None and _there(_close(self.said), self._left):
            return True
        return not self._hunts(now) and abs(scale.out(spot, self.said)) > 2 * scale.doubt(spot)

    def _rest(self, now: float, m: _Move, pos: PositionPayload, speed: float) -> None:
        """On its way the lens keeps to the curve.  Where the mount stands it goes to what somebody has
        Set there, and as the slider brakes it goes over to that.  From there it takes some way
        along, so that a little nudge changes nothing."""
        at = self._rail(pos)
        then, there = m.rest_at or (now, at)
        # How quick it was, which is forgotten in time: one that just goes on slower does not brake.
        m.rest_at, m.was = (now, at), max(speed, m.was * 0.7 ** ((now - then) / 2))
        if pos.moving_mask & _SLIDING and not m.still and speed >= 0.7 * m.was:
            m.rest = max(0.0, m.rest - abs(at - there) / OWN_MM)
        else:
            m.rest = min(2.0, m.rest + (now - then) / EASE_S)

    def _right(self, m: _Move, slot: int, rail: float) -> float:
        """Where the lens has to be for that subject there, as 1000 / what it says."""
        spot, scale, near = self._spot(slot, rail), self.scale(), []
        for p in scale.sure:
            if tuple(p.subject) == spot.subject and bool(p.zoom) == bool(spot.zoom):
                # How far from there and from that zoom, 1: too far for it to have a hold.
                far = math.hypot((p.rail - rail) / OWN_MM, math.log(p.zoom / spot.zoom) / OWN_ZOOM if p.zoom else 0.0)
                if far < 1:
                    near.append((max(far, 1e-4), _close(p.said) - scale.close(p)))
        close = scale.close(spot)
        if near:
            much = [(1 / far - 1) ** 2 for far, _ in near]
            close += (sum(x * off for x, (_, off) in zip(much, near)) / sum(much)
                      * (1 - _ease(min(near)[0])) * _ease(m.rest))
        return close

    def _aim_for(self, now: float, m: _Move, pos: PositionPayload, rail: float) -> float:
        """Where the lens has to go now, as 1000 / what it says."""
        close, t = self._right(m, m.slot, rail), m.turn
        if t is not None and t.off is not None:     # not from where it was: the slider changes that too
            left = 1 - _ease((now - t.t + 0.1) / OVER_S)
            m.turn = t if left > 0.005 else None
            return close + left * t.off
        if t is None:
            return close
        before = self._right(m, t.slot, rail) if self._subject(t.slot) else t.close
        t.done = max(t.done, min(_ease((now - t.t + 0.1) / EASE_S),
                                 self._turned(now, m.slot, t, pos, rail)))
        if t.done > 0.995 or before is None:
            m.turn = None
            return close
        return before + (close - before) * t.done

    def _turned(self, now: float, slot: int, t: _Turn, pos: PositionPayload, rail: float) -> float:
        """How much of its turn to the subject the head will have made in LEAD_S, 0 to 1."""
        if self._zero is None:
            return _ease((now - t.t) / TURN_S)
        _, pan, tilt = self._look(rail, self._subject(slot))
        here = self._counted(pos)
        gone = here[0] - t.aim[0]
        left = math.remainder(pan - here[0] - self._zero[0], 360)
        gone = math.hypot(gone, here[1] - t.aim[1])
        left = math.hypot(left, tilt - here[1] - self._zero[1])
        left = max(0.0, left - 3.0)                 # its aim is put back by up to so much
        share = gone / (gone + left) if left > 0 else 1.0
        t.seen = [x for x in t.seen if now - x[0] < 0.5] + [(now, share)]
        (t0, a), (t1, b) = t.seen[0], t.seen[-1]
        return min(1.0, share + (max(0.0, b - a) / (t1 - t0) * LEAD_S if t1 - t0 > 0.15 else 0.0))

    def _check_lens(self, now: float, m: _Move) -> None:
        """Does it go where it is sent?"""
        if m.close is None or self.said is None:
            return
        says = _close(self.said)
        far = not any(_there(says, x) for x in [x for t, x in m.lately if now - t < LATE_S] or [m.close])
        m.lost_t = (m.lost_t or now) if far else None
        if far and now - m.lost_t > LOST_S and not m.lost:
            m.lost = True
            self.trouble = ("The lens does not go where it is sent. Switch the camera off and on "
                            "at its own switch. If that is not it, map the lens again.")
            log.warning("FOCUS cam%d THE LENS DOES NOT FOLLOW: it says %s and was sent to %s "
                        "(%.2f %%)", self.id, _word(says), _word(m.close), 100 * m.command)

    def _trace(self, m: _Move, what: str) -> None:
        m.trace.append(what)
        if len(m.trace) >= PER_LINE:
            self._write_trace(m)

    def _write_trace(self, m: _Move) -> None:
        if m.trace:
            log.info("FOCUS cam%d trace: %s", self.id, " | ".join(m.trace))
            m.trace = []

    def _end_move(self, now: float, why: str = "") -> None:
        m, self._move = self._move, None
        self._places = []
        self._write_trace(m)
        s = self._subject(m.slot)
        log.info("FOCUS cam%d %s: %d commands in %.1f s, the lens spoke %d times%s%s", self.id,
                 "ended" if not why else f"ended early ({why})", m.sent, (m.still or now) - m.t,
                 m.heard, "" if m.close is None or self.said is None or not s else
                 f"; on '{s.name}' it says {self.said:g} and was sent to {_word(m.close)}",
                 f"; {m.held}" if m.held else "")

    # ---- ten times a second --------------------------------------------------------------------

    def _look_for_hands(self, now: float) -> None:
        """Has somebody focused, with one of this app's own controls?"""
        st = self._state()
        # The later one last, for that is the one that counts.
        for what, words in sorted((("focus", "The Focus slider was moved."),
                                   ("autofocus", "Auto Focus was pressed.")),
                                  key=lambda x: st.cam_sent_at.get(x[0]) or 0.0):
            t = st.cam_sent_at.get(what)
            # Windows' clock stands still for 15 ms at a time, and then where it was sent tells.
            if t == self._sent_at[what] and (what != "focus" or st.cam_sent.get(what) == self._sent_to):
                continue
            self._sent_at[what], self._sent_to = t, st.cam_sent.get("focus")
            self._left = self._on = None
            self._by_hand, self._held, self._focused_t = words, "" if self._at_rest else words, now
            if self._hand:
                self._hand = self._scale = None
            # A slider puts the focus where somebody sees that it is right; Auto Focus puts it on
            # what it sees itself.
            before = self._pressed if self._pressed and not self._pressed.set else None
            if before:
                self.press_said = ""                # nobody waits for that any more
            self._put = self._pressed = None
            self.set_said = ""
            if what == "autofocus":
                self._pressed = p = _Pressed(t, self.said)
                if before:                          # pressed twice: one press, for what the lens
                    p.was = before.was              # has said since the first counts as well
                    p.spoke = t if before.spoke or self._said_t > before.t else None
                self.press_said, self._asked = "Auto Focus…", now
                self._mm.ask_position(self.id)
            else:
                self._put = _Put(t, st.cam_sent["focus"], self._chosen, self._stands_at())

    def tick(self, now: float) -> None:
        st = self._state()
        if self._there_t is None and self._mm.cam_ble_state(self.id) is True:
            self._there_t = now
        self._waited = self._there_t is not None and now - self._there_t >= ROUNDS_S
        said = st.cam_adv.get("lens_distance")
        if said != self.said:                       # reports are repeated: only a new number tells
            self.said, self._said_t = said, now
        if self.zoom != self._zoom:
            self._zoom, self._zoomed_t = self.zoom, now
        self._look_for_hands(now)
        by_hand, self._by_hand = self._by_hand, ""
        if st.last_config_report is not None:
            self._find_zero(now)
        if self.mapping:
            self._go_on_mapping(now, by_hand)
        self._wait_for_press(now)
        self._find_hand(now)
        self._settle(now)
        self._follow(now, by_hand)

    # ---- what the window says --------------------------------------------------------------------

    def _lens_words(self, p: Optional[Press] = None) -> str:
        lens, zoom, f = (p.lens, p.zoom, p.f) if p else (self.lens, self.zoom, self.f)
        return ", ".join(filter(None, (lens or "a lens without a name", zoom and f"{zoom:g} mm",
                                       f and f"f/{f:g}")))

    def shown(self) -> Shown:
        st, maps, mapped = self._state(), self._maps(), self._mapped()
        missing = self._no_camera()
        here = [m for m in maps if _alike(m.zoom, self.zoom)]
        if self.mapping:
            told = (f"Mapping, try {self.mapping.done + 1} of about "
                    f"{max(ABOUT, self.mapping.done + 1)}.")
        elif self._map_said:
            told = self._map_said
        elif here:
            told = f"Mapped at this zoom, {here[0].when}."
        elif mapped:
            at = " and ".join(f"{m.zoom:g} mm" for m in mapped)
            told = f"Mapped at {at}. {'Best to map' if maps else 'Map'} it at this zoom too."
        else:
            told = "Not mapped yet."
        m = self._move
        subjects = []
        pos = st.position if st.last_config_report is not None else None
        for slot, s in enumerate(st.subjects):
            key = self._key(s)
            if key is None:
                continue
            mine = [p for p in self.presses if p.lens == self.lens and tuple(p.subject) == key
                    and _alike_zoom(p.zoom, self.zoom) > 0.5]
            odd = [p for p in mine if self.scale().odd(p)]
            n = sum(not any(p is x for x in odd) and (
                p.sure or not any(x.sure and x.same_place(p) for x in mine)) for p in mine)
            spot = None if pos is None else self._spot(slot, self._rail(pos))
            known = spot is not None and self.scale().known(spot)
            words = (f"focus known at {n} place{'s' * (n > 1)}" if n else
                     "focus worked out from the others" if known else "no focus yet at this zoom")
            if odd:
                words += f", {len(odd)} left out"
            if spot is not None:
                words = f"{_far(spot.distance)} away  ·  {words}{'' if known else ', needs one here'}"
            subjects.append((s.name, words))
        s = self._subject(m.slot) if m else None
        if missing:
            now = missing
        elif not maps:
            now = f"Map the lens {'at this zoom ' if mapped else ''}first."
        elif not self.on:
            now = "Off: the lens stays where it is focused."
        elif m and m.held:
            now = f"{m.held} The next move is followed again."
        elif m and m.unknown:
            now = "The lens is left alone during this move."
        elif m and s and m.close is not None:
            now = (f"On {s.name}: the lens is sent to {_word(m.close)}, and says "
                   f"{_word(self.said and _close(self.said))}.")
        else:
            now = "On, and waiting for a look-at move."
        place = None if missing or self.mapping else self.place()
        return Shown(missing, missing or self._lens_words(), told,
                     min(0.99, self.mapping.done / ABOUT) if self.mapping else None,
                     not missing and self.mapping is None and m is None, subjects, self.press_said,
                     self.set_said or self._set_words(place), place, self._ends(), place is not None,
                     bool(maps) and self.mapping is None, now, self.trouble)

    def _set_words(self, place: Optional[float]) -> str:
        """What Set would do now: the chosen subject, and where the lens is focused meanwhile."""
        st = self._state()
        s = self._subject(st.active_subject_id)
        if place is None:
            return ""
        if s is None or st.position is None or st.last_config_report is None:
            return "When a subject is sharp, press Set. Choose the subject first."
        d = self.scale().focused(self._close_at(place), self.zoom)
        return (f"{s.name} is {_far(self._look(self._rail(st.position), s)[0])} away, the lens is focused "
                f"{'far away' if math.isinf(d) else 'at ' + _far(d)}."
                f"{'' if self._move else ' When it is sharp, press Set.'}")


def _alike(a: Optional[float], b: Optional[float]) -> bool:
    return a == b or bool(a and b and abs(math.log(a / b)) < 0.05)


class FocusFollow:
    """The trial, for every mount.  The mount manager has it, and calls tick() ten times a
    second once the window has been opened, or if a lens has been mapped before."""

    def __init__(self, mounts, clock=time.monotonic, file: Optional[Path] = None) -> None:
        self._mm = mounts
        self._clock = clock
        self._file = file or FILE
        self._of: dict[int, FocusOf] = {}
        self._load()

    @property
    def used(self) -> bool:
        return bool(self._of)

    def of(self, mount_id: int) -> FocusOf:
        if mount_id not in self._of:
            self._of[mount_id] = FocusOf(self._mm, mount_id, self._save)
        return self._of[mount_id]

    def tick(self) -> None:
        now = self._clock()
        for mount in list(self._of.values()):
            if not mount.fault:
                try:
                    mount.tick(now)
                except Exception:
                    mount.give_up()

    def map_lens(self, mount_id: int) -> None:
        self.of(mount_id).map_lens(self._clock())

    def set_it(self, mount_id: int) -> None:
        self.of(mount_id).set_it(self._clock())

    def stop_maps(self, mount_id: int) -> None:
        """An E-STOP, of one mount or (0) of all: what this app does by itself ends with it."""
        for i, mount in list(self._of.items()):
            if mount_id in (0, i):
                mount.stop_map = "Stopped by the E-STOP."

    # ---- the file ----------------------------------------------------------------------------

    def _load(self) -> None:
        try:
            known = dict(json.loads(self._file.read_text())["mounts"])
        except FileNotFoundError:
            return
        except Exception as e:
            log.warning("FOCUS: %s cannot be read, so the lens has to be mapped again: %s",
                        self._file.name, e)
            return
        for mount_id, has in known.items():
            try:
                of = self.of(int(mount_id))
                of.maps = [LensMap(m["lens"], m["zoom"], m["said"], m["when"]) for m in has["maps"]]
                of.presses = [Press(**{**p, "subject": tuple(p["subject"])}) for p in has["presses"]]
                of.on = of.wanted = has.get("following") is True
                if of.on:
                    log.info("FOCUS cam%d following is ON, as it was left", of.id)
            except Exception as e:
                log.warning("FOCUS: what %s says of cam%s is not understood: %s",
                            self._file.name, mount_id, e)

    def _save(self) -> None:
        def plain(p: Press) -> dict:
            return {k: v for k, v in asdict(p).items() if k not in ("slot", "aim", "count")}
        known = {str(i): {"following": of.wanted,
                          "maps": [{"lens": m.lens, "zoom": m.zoom, "when": m.when,
                                    "said": list(m.said.items())} for m in of.maps],
                          "presses": [plain(p) for p in of.presses]}
                 for i, of in sorted(self._of.items()) if of.maps or of.presses or of.wanted}
        background_writer.save(
            self._file, json.dumps({"mounts": known}, indent=1),
            lambda e: log.warning("FOCUS: the trial's file cannot be written: %s", e))
