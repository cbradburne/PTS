"""
Watch-only following: who each camera would follow, and what it would do.

Nothing here talks to a mount.  It answers the questions the page shows, so
detection on the real multiview can be judged before anything moves:

  - which person the operator picked, and whether the tracker keeps the SAME
    person from one detection round to the next;
  - where that person's head is against where it should sit (the target);
  - whether the mount WOULD move: the PC tracker's hold box, per axis, with
    the same hysteresis — hold until the head leaves the box, then move until
    it is back near the target;
  - when the person is gone: searching, then lost, after the PC tracker's
    give-up time.

The numbers are the PC tracker's (pc_app/cv/tracking_loop.py), mirrored rather
than imported because that module needs Qt.  tools/test_multicam_follow.py
reads them from its source, so the two cannot drift apart unnoticed.

Following here is by detection alone, with no correlation tracker between
rounds: the PC tracker needed one because its detector managed about 4 rounds
a second on the concert PC's processor; on a Mac's graphics chip every window
is detected about 12 times a second.  Whether that is enough to keep the right
person when people cross is one of the things this watch-only stage is for.
"""
from __future__ import annotations

from typing import Optional

from cv.tracker import Person

# Mirrored from pc_app/cv/tracking_loop.py — tools/test_multicam_follow.py checks.
HOLD_FRACTION    = 0.06    # hold while the head is within this share of the picture
ARRIVE_FRACTION  = 0.015   # once moving, until it is back within this share
IOU_REANCHOR     = 0.30    # boxes overlapping this much are the same person
REACQUIRE_WIDTHS = 1.5     # else the nearest head within this many box widths
MAX_LOST_S       = 2.0     # unseen this long and the tracker gives up

# A click within this share of the picture's width of someone's head picks them
# even outside their box (a small figure in a wide shot).
PICK_REACH = 0.08


def iou(a: tuple, b: tuple) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def aim_of(p: Person) -> tuple[float, float]:
    """The head, as the pose model places it; else the top centre of the box
    (tracking_loop._head_or_top)."""
    if p.head is not None:
        return (float(p.head[0]), float(p.head[1]))
    x, y, w, h = p.bbox
    return (x + w / 2.0, float(y))


class Follower:
    """One camera's window: the people in it, and the one being followed."""

    def __init__(self) -> None:
        self.people: list[Person] = []
        self.size = (0, 0)
        self.state = "idle"            # idle | following | searching | lost
        self.box: Optional[tuple] = None      # the followed person's last box
        self.aim: Optional[tuple] = None      # … and their head
        self.picked: Optional[int] = None     # index into people, this round
        self.moving = [False, False]          # would the mount move: pan, tilt
        self.err = (0.0, 0.0)                 # head minus target, pixels
        self.target = (0.0, 0.0)
        self.hold = HOLD_FRACTION             # the hold box, a share of each side
        self.lost_since: Optional[float] = None
        self.lost_for = 0.0
        self.switches = 0                     # times the followed person was re-found

    # ---- what the operator does ------------------------------------------------
    def pick_at(self, x: float, y: float) -> bool:
        """Follow the person at (x, y) in this window's pixels: the smallest
        box under the point (the one in front, usually), else the nearest head
        within reach.  False, and nothing changed, if nobody is there."""
        under = [p for p in self.people
                 if p.bbox[0] <= x <= p.bbox[0] + p.bbox[2]
                 and p.bbox[1] <= y <= p.bbox[1] + p.bbox[3]]
        if under:
            chosen = min(under, key=lambda p: p.bbox[2] * p.bbox[3])
        else:
            reach = PICK_REACH * max(1, self.size[0])
            near = [(abs(aim_of(p)[0] - x) + abs(aim_of(p)[1] - y), p) for p in self.people]
            near = [t for t in near if t[0] <= reach]
            if not near:
                return False
            chosen = min(near, key=lambda t: t[0])[1]
        self._take(chosen)
        return True

    def pick_central(self) -> bool:
        """Follow whoever's head is nearest where heads should sit."""
        if not self.people:
            return False
        tx, ty = self.target
        chosen = min(self.people,
                     key=lambda p: (aim_of(p)[0] - tx) ** 2 + (aim_of(p)[1] - ty) ** 2)
        self._take(chosen)
        return True

    def release(self) -> None:
        self.state = "idle"
        self.box = self.aim = None
        self.picked = None
        self.moving = [False, False]
        self.err = (0.0, 0.0)
        self.lost_since = None
        self.lost_for = 0.0

    def _take(self, p: Person) -> None:
        self.state = "following"
        self.box, self.aim = p.bbox, aim_of(p)
        self.picked = self.people.index(p)
        self.lost_since = None
        self.lost_for = 0.0
        # A pick re-arms both axes: the PC tracker centres a new pick at once.
        self.moving = [True, True]
        self._judge()

    # ---- each detection round ------------------------------------------------
    def update(self, people: list[Person], w: int, h: int,
               head_height: float, hold: float, now: float) -> None:
        self.people = list(people)
        self.size = (w, h)
        self.target = (w / 2.0, head_height * h)
        self.hold = hold
        self.picked = None
        if self.state in ("idle", "lost"):
            return
        match = self._match()
        if match is not None:
            if self.state == "searching":
                self.switches += 1
            self.state = "following"
            self.picked = self.people.index(match)
            self.box, self.aim = match.bbox, aim_of(match)
            self.lost_since = None
            self.lost_for = 0.0
            self._judge()
            return
        if self.lost_since is None:
            self.lost_since = now
        self.lost_for = now - self.lost_since
        self.state = "lost" if self.lost_for >= MAX_LOST_S else "searching"
        self.moving = [False, False]      # the PC tracker stops; nothing to aim at

    def _match(self) -> Optional[Person]:
        """This round's detection of the person being followed: the box that
        overlaps theirs most, if enough; else the nearest head within reach
        of where theirs was."""
        if self.box is None or not self.people:
            return None
        best = max(self.people, key=lambda p: iou(p.bbox, self.box))
        if iou(best.bbox, self.box) >= IOU_REANCHOR:
            return best
        ax, ay = self.aim
        reach = REACQUIRE_WIDTHS * self.box[2]
        near = [(((aim_of(p)[0] - ax) ** 2 + (aim_of(p)[1] - ay) ** 2) ** 0.5, p)
                for p in self.people]
        near = [t for t in near if t[0] <= reach]
        return min(near, key=lambda t: t[0])[1] if near else None

    def _judge(self) -> None:
        """Hold or move, each axis for itself (tracking_loop.TrackingLoop._drive):
        pan against the width, tilt against the height."""
        w, h = self.size
        hold = self.hold
        ex = self.aim[0] - self.target[0]
        ey = self.aim[1] - self.target[1]
        self.err = (ex, ey)
        for i, (e, size) in enumerate(((ex, w), (ey, h))):
            if hold <= ARRIVE_FRACTION:
                self.moving[i] = True
            elif not self.moving[i] and abs(e) > hold * size:
                self.moving[i] = True
            elif self.moving[i] and abs(e) <= ARRIVE_FRACTION * size:
                self.moving[i] = False

    # ---- for the page --------------------------------------------------------
    def snapshot(self) -> dict:
        def r(v):
            return None if v is None else [round(float(c), 1) for c in v]
        return {
            "state": self.state,
            "people": [{"box": [int(c) for c in p.bbox],
                        "head": r(p.head), "from": p.head_from} for p in self.people],
            "picked": self.picked,
            "box": None if self.box is None else [int(c) for c in self.box],
            "aim": r(self.aim),
            "target": r(self.target),
            "hold": self.hold,
            "moving": list(self.moving),
            "err": r(self.err),
            "lost_for": round(self.lost_for, 1),
        }
