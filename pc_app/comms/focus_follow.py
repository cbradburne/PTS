"""Keep the lens on a look-at subject while the mount moves.  A TRIAL: it does nothing until
it is switched on, in Camera Control > Focus trial, and it is off again at every start.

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
(Mapping, LensMap).

WHAT THE CAMERA MEANS BY IT.  Not the distance: of something 643 mm from the head it says
"138mm".  It is hundredths of a foot, counted from some 20 cm in front of the head.  That is the
rule, and it puts the lens about right.  Zoomed in, about is not enough, and an Auto Focus with
the camera on the subject knows better: for that subject, seen from there (Press, Scale).

How much a press is worth goes by the zoom.  At 12 mm the focus can be 0.3 dioptres out
before anybody sees it, and so can Auto Focus; at 40 mm a tenth of that.  A press made zoomed
out therefore says little about where the lens has to be zoomed in.  Where that is not known
well enough, the lens is left alone for as long as it is likely the better picture (_better).

Tried on the bench on 2026-12-30: the lens is where it was sent 0.8 s after the command, as it
says itself, and the camera takes two or three commands a second.

No Qt.  tools/test_focus_follow.py runs it against a simulated mount, camera and lens.
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from .protocol import MountFlag, MountState, PositionPayload

log = logging.getLogger(__name__)

FILE = Path.home() / "Documents" / "PTS" / "focus_trial.json"

# ---- what a command does ----------------------------------------------------------------

STEP      = 1 / 2048    # the camera takes no finer focus command
EDGE      = 0.004       # so closely are both ends of the lens's travel looked for,
PARTS     = 12          # and what is between them is tried in so many parts:
ABOUT     = 28          # so many tries, more or less
QUIET_S   = 1.1         # while the lens moves the camera reports every 0.4 to 1.0 s: after this it stands
NO_WORD_S = 1.8         # and if no report comes at all for so long, it is where it was
AT_LAST_S = 6.0         # one whose number never comes to rest is taken as it is after so long
# A lens that has not said a word for so long does not move at all.  One that is sent somewhere
# speaks within a second, but it took 5.5 when its camera had just been switched on (2026-12-30).
UNMOVED_S = 7.0
# When the app has just started, the mount says all it knows of the camera once in 12.3 s, and one
# word of it can get lost.  What has not come after two rounds, this lens never says.
ROUNDS_S  = 26.0

LISTENING = "Waiting to hear from the camera which lens it has. A few seconds."
NOT_READY = ("The camera was not ready, so nothing was learned. Press Auto Focus again once it "
             "is.")
NOT_SAID = "This lens does not say where it is focused, so the trial cannot work with it."
DEAD     = ("The lens does not move. Switch the camera off and on at its own switch, and try "
            "again.")
ODD      = "The lens gave answers that do not go together. Try again, with nobody at the lens."
SILENT   = ("The lens did not move, so nothing was learned. If the picture is sharp, move the Focus "
            "slider a little and press Auto Focus again. If not, switch the camera off and on at "
            "its own switch.")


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
    return abs(says - sent) <= 0.1 * max(sent, 1.0) or max(says, sent) < 0.5


def _word(close: Optional[float]) -> str:
    return "nothing" if close is None else "Inf" if close <= 0 else f"{1000 / close:.0f}"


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
        near, far = self.said[0.0], self.said[1.0]
        if _same(near, far) or near > far:
            self.failed = DEAD if _same(near, far) else ODD
            return
        yield from (0.25, 0.5, 0.75)
        for end in (0.0, 1.0):                      # where the lens begins to move, and has arrived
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
        # A report can be lost, and then the lens seems to have stayed where it was.
        yield from self._odd(a, b)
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
UNIT = 3.048            # mm: the camera's numbers are hundredths of a foot, whatever it writes behind
LAST = 40000            # and farther than this it says "Inf": 39009 was heard
LENS = 90.0             # mm from the head to the lens, about: what blurs a picture counts from there


def sharp(zoom: Optional[float], f: Optional[float]) -> float:
    """How far out the focus may be before somebody sees it, dioptres."""
    return 1000 * DOT * (f or 2.8) / (zoom or 25.0) ** 2


def by_af(zoom: Optional[float], f: Optional[float]) -> float:
    """How far out Auto Focus may leave it, dioptres.  Six times at one place, zoomed in, the lens
    said 261 264 274 283 265 264 (2026-12-30): that is as much as what is still sharp."""
    return 1.1 * sharp(zoom, f) + 0.003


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
    """An Auto Focus that came to rest with the camera on a subject.  It has all that a Spot has."""
    lens:     str
    zoom:     Optional[float]
    f:        Optional[float]
    said:     float                      # what the lens said then
    rail:     float
    subject:  tuple = ()
    distance: float = 0.0
    when:     str = ""
    sure:     bool = False               # somebody said that it is right, although it looks odd
    # As long as the app runs: the subject's button, and where the camera was aimed, in
    # degrees as the mount counts them, and in which of its counts.
    slot:     Optional[int] = None
    aim:      Optional[tuple] = None
    count:    int = 0

    def same_place(self, p: "Press") -> bool:
        return (self.lens == p.lens and tuple(self.subject) == tuple(p.subject)
                and abs(self.rail - p.rail) < 30 and _alike(self.zoom, p.zoom))


def _inverse(m: list) -> list:
    """Of a matrix that has one, in whatever order it is worked out."""
    n = len(m)
    a = [row[:] + [float(i == j) for j in range(n)] for i, row in enumerate(m)]
    for i in range(n):
        a[i] = [x / a[i][i] for x in a[i]]
        for r in range(n):
            if r != i and a[r][i]:
                a[r] = [x - a[r][i] * y for x, y in zip(a[r], a[i])]
    return [row[n:] for row in a]


class Scale:
    """From how far away something is to what the lens has to say, by the focus presses.

    THE RULE    distance from the head  =  ahead + 3.048 mm x what the lens says

    is the same for every subject.  Only where the lens counts from has to be found.  One press
    is enough for that, and roughly it is known without any.

    THE PRESSES know better, each for its own subject: where somebody has focused on it, the lens
    goes back to what it said then.  Whoever pressed saw the picture and was content with it, so
    it was out by no more than what is still sharp.  Zoomed in that is next to nothing, and the
    press decides; zoomed out it is more than the rule may be out, and the rule does.  And a press
    holds less and less the farther round the subject the camera goes, since it sees another side
    of it by then.

    THE ODD ONES.  On the bench thirteen presses zoomed in made "ahead" 199 to 268 mm, but for two:
    from the far end Auto Focus had come to rest 20 and 26 cm in front of two subjects, on
    something else.  The trial took them for a little wrong, as they all are, and by the last
    slide every subject was out of focus.  A press that is out by so much counts for nothing, if
    two others speak against it; unless somebody says that it is right (sure), and then it counts
    for its own subject only."""

    AHEAD, OUT = 200.0, 100.0       # mm: the bench's lens, and by how much another one may differ
    DEPTH = 25.0                    # mm: so far may a subject be from where its aims say, or its sharp side
    RULE  = 0.02                    # dioptres: and so far out the rule itself
    SEEN  = 0.6                     # of what is still sharp: so far out may a press be that looked right
    ROUND = 40.0                    # degrees round the subject: by then a press holds only a third
    ODD   = 3.5                     # times as far out as is likely

    def __init__(self, presses: list[Press]) -> None:
        self.ahead, self._unsure = self.AHEAD, self.OUT     # mm, and by how much it may be out
        # All of them count at first, and then the less the farther out they still are.
        for strict in ((0.25, 0.5) + (1.0,) * 12 if presses else ()):
            h, g = 1 / self.OUT ** 2, (self.ahead - self.AHEAD) / self.OUT ** 2
            for p in presses:
                off, good = self.off(p), self._likely(p)
                weight = max(0.0, 1 - (strict * off / good / 6) ** 2) ** 2 / good ** 2
                slope = -self._dioptres(p.said) ** 2 / 1000
                h += weight * slope ** 2
                g += weight * slope * off
            self.ahead -= max(-60.0, min(60.0, g / h))
            self._unsure = 1 / math.sqrt(h)
        # Out by too much, and that is not what somebody said is right near there either.
        self._near: dict = {}
        self._used = [p for p in presses if p.sure]
        out = {id(p) for p in presses if self.ODD * self._likely(p) < min(
            abs(self.off(p)), abs(self.off(p) - self._by_presses(p)[1]))}
        # When two contradict each other, nobody knows which of them is wrong.
        self._odd = out if len(presses) - len(out) >= 2 else set()
        self._used, self._near = [p for p in presses if id(p) not in self._odd], {}

    def _dioptres(self, said: float) -> float:
        """Where the lens is focused when it says that."""
        return 1000 / max(50.0, self.ahead + UNIT * said - LENS)

    def off(self, p: Press) -> float:
        """How far that press is off the rule, dioptres; more than 0: it is nearer."""
        return self._dioptres(p.said) - 1000 / max(50.0, p.distance - LENS)

    def _likely(self, p: Press) -> float:
        """And how far it may well be."""
        return math.hypot(by_af(p.zoom, p.f), self._by_rule(p))

    def _by_rule(self, at, ahead: float = 0.0) -> float:
        """How far out the rule may be there, dioptres, if "ahead" may be out by so many mm."""
        return math.hypot(math.hypot(self.DEPTH, ahead) * 1000 / max(50.0, at.distance - LENS) ** 2,
                          self.RULE)

    def _doubted(self, p: Press) -> float:
        """How far out may that press be, against the rule there?  At 0 only the press counts."""
        return 0.0 if p.sure else (self.SEEN * sharp(p.zoom, p.f) / self._by_rule(p, self._unsure)) ** 2

    def odd(self, p: Press) -> bool:
        """Is it out by too much to go by it?"""
        return id(p) in self._odd

    def _by_presses(self, at) -> tuple[float, float]:
        """How well the presses know this spot, 0 to 1, and what they make of the rule there."""
        key = tuple(at.subject), at.zoom
        if key not in self._near:
            mine = [(p, _alike_zoom(p.zoom, at.zoom)) for p in self._used if tuple(p.subject) == key[0]]
            mine = [(p, like) for p, like in mine if like > 0.01]
            # The millionth: of two sure ones at one place, at zooms alike this one, each counts half.
            self._near[key] = [(p, self.off(p)) for p, _ in mine], _inverse(
                [[_round(p, q, self.ROUND) + (1 / like - 1 + self._doubted(p) + 1e-6 if p is q else 0.0)
                  for q, _ in mine] for p, like in mine])
        mine, inverse = self._near[key]
        near = [_round(at, p, self.ROUND) for p, _ in mine]
        share = [sum(a * b for a, b in zip(line, near)) for line in inverse]
        return (min(1.0, sum(a * b for a, b in zip(share, near))),
                sum(a * off for a, (_, off) in zip(share, mine)))

    def _wanted(self, at) -> float:
        """Where the lens has to be focused, dioptres."""
        return max(0.0, 1000 / max(50.0, at.distance - LENS) + self._by_presses(at)[1])

    def close(self, at) -> float:
        """1000 / what the lens has to say for this to be sharp."""
        d = self._wanted(at)
        said = (LENS + 1000 / d - self.ahead) / UNIT if d else math.inf
        return 0.0 if said > LAST else _close(max(1.0, said))

    def says(self, at) -> float:
        c = self.close(at)
        return 1000 / c if c else math.inf

    def out(self, at, said: float) -> float:
        """How far a lens that says that is off the subject, dioptres; more than 0: too near."""
        return self._dioptres(said) - self._wanted(at)

    def doubt(self, at) -> float:
        """How far close() itself may be out there, dioptres."""
        known = self._by_presses(at)[0]
        return math.sqrt((1 - known) * self._by_rule(at, self._unsure) ** 2
                         + known * by_af(at.zoom, at.f) ** 2)


def _round(a, b, degrees: float) -> float:
    """How much alike a subject is from two places: 1 from the same one, and less the farther
    round it the camera has gone.  No bumps: between two presses it is between what they say."""
    x, y, z = a.subject
    one, two = (math.degrees(math.atan2(x - at.rail, math.hypot(y, z))) for at in (a, b))
    return math.exp(-abs(one - two) / degrees)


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
EASE_S     = 0.8        # the lens goes over to the trial's focus in this long,
TURN_S     = 2.0        # and to another subject's in this, if nobody knows how far the head is
TAIL_S     = 1.5        # the mount stands: so long are the lens's last words waited for
LATE_S     = 2.5        # what the lens says can be from a command this old,
LOST_S     = 4.0        # and if it fits none of them for so long, it does not follow
ON_IT_DEG  = 4.0        # the camera is on the subject: an aim is put back by up to 3 degrees
REST_S     = 1.6        # Auto Focus is done when the lens has said nothing new for so long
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
    """An Auto Focus while the lens has not come to rest."""
    t:     float
    was:   Optional[float]
    spoke: Optional[float] = None                   # when the lens had its first word after that
    stood: Optional[PositionPayload] = None         # where the mount was when it was pressed
    rest:  float = 0.0                              # when the lens had come to rest


@dataclass
class _Turn:
    """On the way from one focus to another."""
    t:     float
    slot:  Optional[int]                            # from this subject's,
    close: Optional[float]                          # or from where the lens is
    aim:   tuple                                    # where the head was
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
    odd:      bool                                  # and is it one that the trial does not go by?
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
        self.fault = False
        self.mapping: Optional[Mapping] = None
        self.stop_map = ""                          # why it is to stop, if it is
        self.trouble = ""
        self.press_said = ""
        self._doubtful: Optional[Press] = None      # the last press, if it was odd
        self._map_said = ""
        self._scale: Optional[Scale] = None
        st = mounts.state(mount_id)
        # What this app sent the camera's focus, and when: a time that is not in here is
        # somebody's hand on it.
        self._sent_at = {k: st.cam_sent_at.get(k) for k in ("focus", "autofocus")}
        self._there_t: Optional[float] = None       # since when there is a camera,
        self._waited = False                        # and is that long enough to have heard all?
        self.said: Optional[float] = None           # what the lens says, and since when
        self._said_t = -math.inf
        self._tried_t: Optional[float] = None
        self._map_t = 0.0
        self._map_zoom = self._before = None
        self._pressed: Optional[_Pressed] = None
        self._loose: list[tuple[float, Press, frozenset]] = []
        self._trusted: list[Press] = []
        self._move: Optional[_Move] = None
        self._left: Optional[float] = None          # where a move left the lens, if nobody focused since
        self._places: list[tuple[float, float]] = []
        self._asked = -math.inf
        self._read_t = -math.inf
        # What the mount's pan and tilt count from, against Set Ref; None: not known.
        self._zero: Optional[tuple[float, float]] = None
        self._count = 1
        self._ref, self._ref_on = st.ref_deg, False
        self._la, self._la_t = st.look_at_status, -math.inf
        self._moved_t = -math.inf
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
            self._scale = Scale([p for p in self.presses if p.lens == self.lens])
            self._scale_lens = self.lens
        elif self._scale_lens != self.lens:
            self._scale = None
            return self.scale()
        return self._scale

    def _maps(self) -> list[LensMap]:
        return sorted((m for m in self.maps if m.lens == self.lens), key=lambda m: m.zoom or 0)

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

    def _send(self, command: float) -> None:
        self._mm.send_cam_focus(self.id, command)
        self._sent_at["focus"] = self._state().cam_sent_at.get("focus")

    # ---- where things are -------------------------------------------------------------------

    @staticmethod
    def _key(s) -> Optional[tuple]:
        return (round(s.x_mm), round(s.y_mm), round(s.z_mm)) if s and s.valid else None

    def _subject(self, slot: Optional[int]):
        subjects = self._state().subjects
        s = subjects[slot] if slot is not None and 0 <= slot < len(subjects) else None
        return s if s and s.valid else None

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

    def _find_zero(self, now: float) -> None:
        """What the mount's pan and tilt count from.  It says so at Set Ref.  And as a subject
        is chosen, just before it turns there, and as a look-at move ends, it says where it is
        aimed against that: with where its motors stood at that moment, the difference is it."""
        st = self._state()
        on = bool(st.flags & MountFlag.REF_SET)
        if self._ref_on and not on:                 # it has started again, and counts from nought
            self._zero = None
            self._count += 1
        self._ref_on = on
        if st.ref_deg is not self._ref:
            self._ref = st.ref_deg
            if self._ref:                           # its motors count on as they did
                self._zero, self._unsettled = tuple(self._ref), True
        la, pos = st.look_at_status, st.position
        if la is not self._la:
            self._la, self._la_t = la, now if la is not None and la.ref_set else -math.inf
        # Known since it moved last, as far as that was known before this moment.
        stood = pos is not None and st.position_at > self._moved_t
        if st.state not in (MountState.IDLE, MountState.ERROR):
            self._moved_t = now
            if now - self._la_t > 0.3:              # it did not end with this, but began
                self._la_t = -math.inf
        if stood and self._la_t > -math.inf:
            if (not pos.moving_mask & (_TURNING | _SLIDING)
                    and abs(self._rail(pos) - la.slider_pos_mm) < 0.5):
                pan, tilt = self._counted(pos)
                self._take_zero((la.pan_deg - pan, la.tilt_deg - tilt))
            self._la_t = -math.inf
        elif (on and not stood and (self._zero is None or self._la_t > -math.inf) and st.connected
                and st.state == MountState.IDLE and now - self._asked >= 0.5):
            self._asked = now
            self._mm.ask_position(self.id)

    def _take_zero(self, zero: tuple) -> None:
        if self._zero is None or max(abs(a - b) for a, b in zip(zero, self._zero)) > 0.5:
            if self._zero is not None:
                self._count += 1                    # what was aimed before cannot be compared
            self._zero, self._unsettled = zero, True

    def switch(self, on: bool) -> None:
        self.on, self.trouble, self.fault = on, "", False
        log.info("FOCUS cam%d following switched %s", self.id, "ON" if on else "off")

    def give_up(self) -> None:
        """There is a mistake in here.  It must not be anybody's but the trial's."""
        log.exception("FOCUS cam%d THE TRIAL HAS A FAULT, and is switched off", self.id)
        self.fault, self.on, self.mapping, self._move, self._pressed = True, False, None, None, None
        self.trouble = "The trial has a fault and has switched itself off. The log says what it was."

    # ---- a map ------------------------------------------------------------------------------

    def map_lens(self, now: float) -> None:
        self.trouble, self.fault = "", False
        self._map_said = self._no_camera()
        if self._map_said:
            return
        self.mapping, self._tried_t, self.stop_map = Mapping(), None, ""
        self._left = None
        self._map_t, self._map_zoom, self._before = now, self.zoom, self.said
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
        if by_hand or not m.done or self._no_camera():
            return
        # And back to where the focus was, if it is known where that is at this zoom.
        maps = [x for x in self._maps() + [made] if x is not None and _alike(x.zoom, self.zoom)]
        if self._before is not None and maps:
            self._send(maps[0].command(_close(self._before)))
        else:
            self._mm.send_cam_autofocus(self.id)

    # ---- Auto Focus with the camera on a subject ----------------------------------------------

    def _wait_for_press(self, now: float) -> None:
        p, st = self._pressed, self._state()
        if p is None:
            return
        if p.spoke is None and self._said_t > p.t:
            p.spoke = self._said_t
        # Auto Focus hunts, so the lens speaks even if all was sharp before: 8 of 8 on the bench.
        # In a camera that has been on for days it may be dead, and then where the lens is has
        # nothing to do with what is in front of it.
        why = self._no_camera()
        if why or p.spoke is None and now - p.t >= UNMOVED_S:
            self._pressed, self.press_said = None, NOT_READY if why else SILENT
            log.warning("FOCUS cam%d Auto Focus: nothing learned, %s", self.id, why or (
                "THE LENS SAID NOTHING, so it has not moved from %s" % _word(p.was and _close(p.was))))
            return
        fresh = st.position_at > (p.rest or p.t)
        if p.stood is None and fresh and not p.rest:
            p.stood = st.position
        elif not fresh and (p.rest or p.stood is None) and now - self._asked >= 0.4:
            self._asked = now                       # an answer can get lost
            self._mm.ask_position(self.id)
        if not p.rest:
            if p.spoke is not None and (now - self._said_t >= REST_S or now - p.spoke >= AT_LAST_S):
                p.rest, self._asked = now, now
                self._mm.ask_position(self.id)
            return
        if not fresh and now - p.rest < 2.0:
            return
        self._pressed = None
        stands = st.position if fresh else None
        if stands is None or p.stood is None or st.last_config_report is None:
            self.press_said = "The mount did not say where it stands. Press Auto Focus again."
            return
        if (p.stood.moving_mask | stands.moving_mask) & (_TURNING | _SLIDING) or max(
                abs(p.stood.slider_mm - stands.slider_mm), abs(p.stood.pan_deg - stands.pan_deg),
                abs(p.stood.tilt_deg - stands.tilt_deg)) > 0.3:
            self.press_said = "The mount was moving. Press Auto Focus once it stands."
            log.info("FOCUS cam%d Auto Focus: the lens says %g, but the mount moved meanwhile",
                     self.id, self.said)
            return
        press = Press(self.lens, self.zoom, self.f, self.said, self._rail(stands),
                      when=time.strftime("%Y-%m-%d %H:%M"), aim=self._counted(stands),
                      count=self._count)
        slot = st.active_subject_id
        s = self._subject(slot)
        off = s and self._off(press.rail, press.aim, s)
        if s and (off is None or off <= ON_IT_DEG):
            self._note(press, slot, s, p.was)
            if off is None:                         # to be looked at again once that is known
                self._trusted = self._trusted[1 - LOOSE:] + [press]
            return
        # For a subject that is only being taught: it is known who it was when that is done.
        self._loose = self._loose[1 - LOOSE:] + [(now, press, frozenset(map(self._key, st.subjects)))]
        self.press_said = ("Focus kept for the subject that is being taught. For one that is "
                           "there, choose it first, then press Auto Focus.")
        log.info("FOCUS cam%d Auto Focus: the lens says %g (was %s), at %.1f mm on the rail, and "
                 "no subject is chosen%s: kept for one that is taught here", self.id, self.said,
                 p.was, press.rail, f" that is there, but {off:.1f}° beside it" if off else "")

    def _note(self, p: Press, slot: int, s, was: Optional[float] = None) -> None:
        """That press was on this subject."""
        p.slot, p.subject, p.distance = slot, self._key(s), self._look(p.rail, s)[0]
        scale = self.scale()
        thought, out, doubt = scale.says(p), scale.out(p, p.said), scale.doubt(p)
        self.presses = self.presses[1 - KEPT:] + [p]
        self._scale = None
        self._tidy(p)
        log.info("FOCUS cam%d Auto Focus: the lens says %g (was %s) on '%s', %.0f mm from the "
                 "head, at %.1f mm on the rail, %s.  The trial would have had %.0f: %+.3f dioptres "
                 "off, it was sure to %.3f, and %.3f is still sharp", self.id, p.said, was, s.name,
                 p.distance, p.rail, self._lens_words(p), thought, out, doubt, sharp(p.zoom, p.f))
        scale = self.scale()
        self._doubtful = p if scale.odd(p) else None
        if self._doubtful:
            by = (LENS + 1000 / max(0.01, scale._wanted(p)) - scale.ahead - UNIT * p.said) / 10
            self.press_said = "Auto Focus landed %s %s, so the trial does not go by it." % (
                f"{abs(by):.0f} cm {'in front of' if by > 0 else 'behind'}" if abs(by) < 1000
                else "far behind", s.name)
            log.warning("FOCUS cam%d THAT PRESS IS ODD: %s", self.id, self.press_said)
        else:
            self.press_said = f"Focus learned for {s.name}, {p.distance / 10:.0f} cm away."
        log.info("FOCUS cam%d scale: distance = %.0f mm + %.3f mm x what the lens says, from %d "
                 "presses; off that, dioptres: %s", self.id, scale.ahead, UNIT, len(self.presses),
                 " ".join(f"{scale.off(x):+.3f}{' (odd)' if scale.odd(x) else ''}"
                          for x in self.presses if x.lens == p.lens))

    def _tidy(self, p: Press) -> None:
        """Of several presses at one place the newest counts.  But an odd one does not take the
        place of one that was right."""
        odd = self.scale().odd
        gone = [x for x in self.presses if x is not p and x.same_place(p) and (odd(x) or not odd(p))]
        self.presses = [x for x in self.presses if not any(x is g for g in gone)]
        fine, self._scale = not odd(p), None
        if fine and any(x.sure for x in gone) and self.scale().odd(p):
            p.sure, self._scale = True, None        # it found again what somebody said is right
        self._keep()

    def use_it(self) -> None:
        """The last press looked odd, and somebody says that it is right."""
        p, self._doubtful = self._doubtful, None
        if p is None or not any(x is p for x in self.presses):
            return
        p.sure = True
        self._scale = None
        self._tidy(p)
        s = self._subject(p.slot)
        self.press_said = f"Focus learned for {s.name if s else 'that subject'}, as Auto Focus found it."
        log.info("FOCUS cam%d the odd press, %g at %.1f mm on the rail, is right all the same: somebody "
                 "said so", self.id, p.said, p.rail)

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
        for p in self.presses:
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
                    self._note(press, slot, s)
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

    def _where(self, now: float) -> Optional[tuple[PositionPayload, float]]:
        """The newest answer, and where the mount will be on the rail in LEAD_S."""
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
        return pos, b + speed * (now - t1 + LEAD_S)

    def _follow(self, now: float, by_hand: str) -> None:
        m, slot, st = self._move, self._bound_for(), self._state()
        if m is None and (slot is None or not self.on or self.mapping or not self._maps()
                          or self._no_camera()):
            self._places = []
            self._read_t = st.position_at           # an older answer says nothing about this move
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
            m = self._move = _Move(now, said=self.said)
            self.trouble = ""
            log.info("FOCUS cam%d goes along, %s", self.id, self._lens_words())
        if by_hand and not m.held:
            m.held = by_hand
            log.info("FOCUS cam%d: %s The lens is left alone for the rest of this move",
                     self.id, by_hand)
        why = self._no_camera() or ("" if self.on else "The trial was switched off.") or (
            "" if self._maps() else "This lens is not mapped.")
        if why:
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
        elif now - m.still > TAIL_S or st.state not in (MountState.IDLE, MountState.ERROR):
            self._end_move(now)                     # at rest, or taken somewhere else
            return
        if where is None or m.slot is None or m.held or self._subject(m.slot) is None:
            return
        if m.unknown:
            if not self._better(m.slot, where[1]):
                return
            m.unknown = ""
            m.turn = _Turn(now, None, self.said and _close(self.said), self._counted(where[0]))
            log.info("FOCUS cam%d by now the lens, at %s, is out by more than the trial is likely to "
                     "be: it goes along from here", self.id, _word(self.said and _close(self.said)))
        ends = self._maps()[0]
        close = max(ends.far, min(ends.near, self._aim_for(now, m, *where)))
        command = round(self.command(close) / STEP) * STEP
        if command != m.command and now - m.sent_t >= SEND_S - 0.02:
            self._send(command)
            m.close, m.command, m.sent_t = close, command, now
            self._left = close
            m.lately = m.lately[-20:] + [(now, close)]
            m.sent += 1
            away = self._look(where[1], self._subject(m.slot))[0]
            self._trace(m, f"{now - m.t:.2f} {where[0].slider_mm:.1f} {away:.0f} "
                           f"{100 * command:.2f}% {_word(close)}")
        self._check_lens(now, m)

    def _turn_to(self, now: float, m: _Move, slot: int, where: tuple) -> None:
        """The head is on its way to this subject from here on, and the focus with it."""
        s, spot = self._subject(slot), self._spot(slot, where[1])
        # From the subject before, which the slider still changes, or from where the lens is.
        m.turn = _Turn(now, None if m.unknown or m.turn else m.slot,
                       m.close if m.close is not None else self.said and _close(self.said),
                       self._counted(where[0]))
        m.unknown = "" if self._better(slot, where[1]) else (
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

    def _better(self, slot: int, rail: float) -> bool:
        """Is the subject likely sharper with the lens where the trial would have it, than with
        the lens as it is?  Yes if the trial is sure enough; or if it was the trial that left it
        there, for then what it does not know is in the picture already; or if the lens is out
        by more than the trial may be."""
        spot, scale = self._spot(slot, rail), self.scale()
        if self._known(spot) or self.said is None:
            return True
        if self._left is not None and _there(_close(self.said), self._left):
            return True
        return abs(scale.out(spot, self.said)) > 2 * scale.doubt(spot)

    def _known(self, spot: Spot) -> bool:
        """Is it known there about as well as Auto Focus would find it?"""
        return self.scale().doubt(spot) <= 1.3 * by_af(spot.zoom, spot.f)

    def _aim_for(self, now: float, m: _Move, pos: PositionPayload, rail: float) -> float:
        """Where the lens has to be, as 1000 / what it says."""
        def of(slot) -> float:
            return self.scale().close(self._spot(slot, rail))
        close, t = of(m.slot), m.turn
        if t is None:
            return close
        before = of(t.slot) if self._subject(t.slot) else t.close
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

    def tick(self, now: float) -> None:
        st = self._state()
        if self._there_t is None and self._mm.cam_ble_state(self.id) is True:
            self._there_t = now
        self._waited = self._there_t is not None and now - self._there_t >= ROUNDS_S
        said = st.cam_adv.get("lens_distance")
        if said != self.said:                       # reports are repeated: only a new number tells
            self.said, self._said_t = said, now
        by_hand = ""
        for what, words in (("focus", "The Focus slider was moved."),
                            ("autofocus", "Auto Focus was pressed.")):
            t = st.cam_sent_at.get(what)
            if t != self._sent_at[what]:
                self._sent_at[what] = t
                self._left = None
                by_hand = words
                # A slider puts the focus anywhere; Auto Focus puts it on what it sees.
                self._pressed = _Pressed(t, self.said) if what == "autofocus" else None
                self._doubtful = None
                if self._pressed:
                    self.press_said, self._asked = "Auto Focus…", now
                    self._mm.ask_position(self.id)
        if st.last_config_report is not None:
            self._find_zero(now)
        if self.mapping:
            self._go_on_mapping(now, by_hand)
        self._wait_for_press(now)
        self._settle(now)
        self._follow(now, by_hand)

    # ---- what the window says --------------------------------------------------------------------

    def _lens_words(self, p: Optional[Press] = None) -> str:
        lens, zoom, f = (p.lens, p.zoom, p.f) if p else (self.lens, self.zoom, self.f)
        return ", ".join(filter(None, (lens or "a lens without a name", zoom and f"{zoom:g} mm",
                                       f and f"f/{f:g}")))

    def shown(self) -> Shown:
        st, maps = self._state(), self._maps()
        missing = self._no_camera()
        here = [m for m in maps if _alike(m.zoom, self.zoom)]
        if self.mapping:
            told = (f"Mapping, try {self.mapping.done + 1} of about "
                    f"{max(ABOUT, self.mapping.done + 1)}.")
        elif self._map_said:
            told = self._map_said
        elif here:
            told = f"Mapped at this zoom, {here[0].when}."
        elif maps:
            at = " and ".join(f"{m.zoom:g} mm" for m in maps if m.zoom)
            told = f"Mapped at {at}. Best to map it at this zoom too."
        else:
            told = "Not mapped yet."
        m = self._move
        subjects = []
        pos = st.position if st.last_config_report is not None else None
        for slot, s in enumerate(st.subjects):
            key = self._key(s)
            if key is None:
                continue
            n = sum(p.lens == self.lens and tuple(p.subject) == key and not self.scale().odd(p)
                    for p in self.presses)
            words = f"Auto Focus at {n} place{'s' * (n > 1)}" if n else "no Auto Focus yet"
            if pos is not None:
                spot = self._spot(slot, self._rail(pos))
                if not self._known(spot):
                    words += ", needs one here too" if n else ", needs one at this zoom"
                words = f"{spot.distance / 10:.0f} cm away  ·  {words}"
            subjects.append((s.name, words))
        s = self._subject(m.slot) if m else None
        if missing:
            now = missing
        elif not maps:
            now = "Map the lens first."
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
        return Shown(missing, missing or self._lens_words(), told,
                     min(0.99, self.mapping.done / ABOUT) if self.mapping else None,
                     not missing and self.mapping is None and m is None, subjects, self.press_said,
                     self._doubtful is not None,
                     bool(maps) and self.mapping is None, now, self.trouble)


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
            except Exception as e:
                log.warning("FOCUS: what %s says of cam%s is not understood: %s",
                            self._file.name, mount_id, e)

    def _save(self) -> None:
        def plain(p: Press) -> dict:
            return {k: v for k, v in asdict(p).items() if k not in ("slot", "aim", "count")}
        known = {str(i): {"maps": [{"lens": m.lens, "zoom": m.zoom, "when": m.when,
                                    "said": list(m.said.items())} for m in of.maps],
                          "presses": [plain(p) for p in of.presses]}
                 for i, of in sorted(self._of.items()) if of.maps or of.presses}
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"mounts": known}, indent=1))
            os.replace(tmp, self._file)
        except OSError as e:
            log.warning("FOCUS: the trial's file cannot be written: %s", e)
