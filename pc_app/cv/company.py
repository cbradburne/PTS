"""Who else is in the picture while CV Track follows somebody, so that nobody else is taken
for them.

Two people one behind the other are often one detection: the finder keeps the surer of two
boxes that nearly cover each other, and that is the one in front.  Matched by its place alone it
was the followed person's, and the tracking went off with whoever walked past.  And somebody
who was hidden for a moment is looked for around where they were last seen, where a neighbour
may come into sight first.

So the others are kept an eye on as well: where each of them is, and where to and how fast they
move in the picture.  Then everybody known gets one detection at the most, the best fitting
pairs first, and what is somebody else's is not the followed person.  Heads are compared with
heads, and the tops of the boxes only where no head was seen: half hidden, a box says little
about where somebody is.

No Qt, no OpenCV.  tools/test_cv_hidden.py runs it in the tracking loop.
"""
from __future__ import annotations

import math

# Somebody not seen any more is remembered this long: behind the pole that hides the followed
# person next.  Where they were going is good for ON_S: by then they have come out again, or
# stopped.
REMEMBER_S = 5.0
ON_S       = 1.0
JUST_NOW_S = 0.5
# From one look to the next nobody gets further than this from where they should be, in their
# own widths.
REACH      = 1.0
# People move sideways, hardly up and down: a difference in height counts this many times.
UPRIGHT    = 2.0
# Somebody may have stopped, but two who pass each other are each on the other one's way: so
# what is missing to where they were going counts too, this much of it.
BEHIND     = 0.25
# The followed person's start over the others, in the detection's widths: where two of them are
# in the very same place, it is the followed person's, as ever.
START      = 0.1


def overlap(a: tuple, b: tuple) -> float:
    """Intersection over union of two (x, y, w, h) boxes: 0 apart, 1 the same."""
    both = _common(a, b)
    return both / max(1, a[2] * a[3] + b[2] * b[3] - both)


def inside(a: tuple, b: tuple) -> float:
    """How much of the smaller of two (x, y, w, h) boxes lies in the other: 0 to 1."""
    return _common(a, b) / max(1, min(a[2] * a[3], b[2] * b[3]))


def apart(a, b) -> float:
    """How far two detections (tracker.Person) are from each other, px."""
    return math.dist(*_places(a, b))


def _common(a: tuple, b: tuple) -> float:
    return (max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
            * max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])))


def _places(*people) -> list[tuple[float, float]]:
    """Their heads, if every one of them was seen, else the tops of their boxes."""
    if all(p.head is not None for p in people):
        return [p.head for p in people]
    return [(p.bbox[0] + p.bbox[2] / 2, p.bbox[1]) for p in people]


class _Somebody:
    """How they were last seen, when, and how they were moving, px/s."""

    def __init__(self, person, now: float) -> None:
        self.person, self.seen, self.v = person, now, (0.0, 0.0)

    def off(self, person, now: float) -> float:
        """How far a detection is from where they must be, px: from where they were last seen
        to where they were going, and rather there than on the way."""
        at, was = _places(person, self.person)
        dx, dy = (v * min(ON_S, now - self.seen) for v in self.v)
        way = dx * dx + dy * dy
        gone = max(0.0, min(1.0, ((at[0] - was[0]) * dx + (at[1] - was[1]) * dy) / way)) if way else 0.0
        return (math.hypot(at[0] - was[0] - gone * dx, UPRIGHT * (at[1] - was[1] - gone * dy))
                + BEHIND * (1.0 - gone) * math.sqrt(way))

    def again(self, person, now: float) -> None:
        dt = max(1e-3, now - self.seen)
        to, was = _places(person, self.person)
        v = [(b - a) / dt for a, b in zip(was, to)]
        self.v = tuple((a + b) / 2 for a, b in zip(self.v, v)) if any(self.v) else tuple(v)
        self.person, self.seen = person, now


class Company:
    """Once for every picture: free(), and when it is known which of those is the followed
    person, note().  Where that person is goes by when they were found, too, and not by the
    fast tracker: that one may be on its way with somebody else already."""

    def __init__(self, me, now: float) -> None:
        self.me = _Somebody(me, now)
        self.others: list[_Somebody] = []
        self._theirs: list[tuple[_Somebody, object]] = []       # who was found, and as what

    def free(self, now: float, people: list) -> list:
        """The detections that are nobody else's."""
        fits = [(o.off(p, now), i, j) for i, o in enumerate(self.others) for j, p in enumerate(people)]
        fits = [(off, i, j) for off, i, j in fits
                if off <= REACH * min(_wide(people[j]), _wide(self.others[i].person))]
        fits += [(self.me.off(p, now) - START * p.bbox[2], -1, j) for j, p in enumerate(people)]
        whose: dict[int, int] = {}
        for _, i, j in sorted(fits):
            if j not in whose and i not in whose.values():
                whose[j] = i
        self._theirs = [(self.others[i], people[j]) for j, i in whose.items() if i >= 0]
        return [p for j, p in enumerate(people) if whose.get(j, -1) < 0]

    def note(self, now: float, free: list, mine, me, reach: float) -> None:
        """Where they all are now.  free: what free() gave; mine: the one of those that is the
        followed person, and me the same one with their head where it must be.  Or None: then
        only somebody further off than they can have got, `reach` px, is somebody else."""
        for o, p in self._theirs:
            o.again(p, now)
        self._theirs = []
        self.others = [o for o in self.others if now - o.seen < REMEMBER_S]
        if mine is None:
            new = [p for p in free if self.me.off(p, now) > reach]
        else:                                 # a second box on the followed person is them, too
            self.me.again(me, now)
            new = [p for p in free if p is not mine and inside(p.bbox, mine.bbox) <= 0.5]
        self.others += [_Somebody(p, now) for p in new]

    def before(self, now: float, place: tuple) -> bool:
        """Is somebody else, seen just now, in front of this place in the picture?"""
        return any(now - o.seen < JUST_NOW_S and x <= place[0] <= x + w and y <= place[1] <= y + h
                   for o in self.others for x, y, w, h in (o.person.bbox,))


def _wide(person) -> float:
    """Half hidden, somebody is narrower than they are, or not as tall."""
    return max(person.bbox[2], person.bbox[3] / 3)
