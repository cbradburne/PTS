"""A picture that says of every pixel where it is: for the tests in which a stand-in plays the
person finder.

CV Track shows the finder the whole picture, and sometimes a part of it once more, closer
(CLOSER_WIDTHS in pc_app/cv/tracking_loop.py).  A stand-in that gives the same people for both
invents somebody each time, a part's corner away from the real one.  With this for a picture it
can tell which part it is shown:

    class Camera:
        def get_frame(self):
            return ground(1280, 720)

    class Finder:
        def detect_people(self, frame):
            return in_part(self.people, frame)
"""
from functools import lru_cache

import numpy as np


@lru_cache
def _drawn(w: int, h: int) -> np.ndarray:
    x, y = np.meshgrid(np.arange(w), np.arange(h))
    return np.dstack([x >> 3, (x & 7) << 5 | y >> 5, y & 31]).astype(np.uint8)


def ground(w: int, h: int) -> np.ndarray:
    """A picture of that size, up to 2048 by 1024; a new one every time: CV Track draws in it."""
    return _drawn(w, h).copy()


def corner(part: np.ndarray) -> tuple[int, int]:
    """Where the part's top left corner is in the whole picture."""
    a, b, c = (int(v) for v in part[0, 0])
    return a << 3 | b >> 5, (b & 31) << 5 | c


def in_part(people, part: np.ndarray) -> list:
    """Those of them whose head, or the top of whose box where no head is seen, is in the
    part, at their places in it."""
    left, top = corner(part)
    h, w = part.shape[:2]
    there = []
    for p in people:
        x, y = p.head if p.head is not None else (p.bbox[0] + p.bbox[2] / 2, p.bbox[1])
        if left <= x < left + w and top <= y < top + h:
            there.append(p.moved(-left, -top))
    return there
