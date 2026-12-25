"""
homing.py — which axes are homed, for the buttons that do it (ui/widgets/home_panel.py).

A mount says neither "homed" nor "not homed", so it is put together here:

  its limits     A mount starts with the travel it found last, and with the home end at 0,
                 the stop itself.  Homing and Find Limits both end with the two ends inside
                 the stops: it is not 0 any more (MountMotion's _countKnown goes by that).
  HOME_COMPLETE  Firmware from before 2026-12-22 leaves the home end at 0 after homing as
                 well, and an axis without limits has none to tell by.  There, having heard
                 this is all there is.
  0 to 0         It has no limits.  Said at the end of a homing or a find: it came to nothing.

That one is going on is known from having asked for it, or from the mount's report on each
of its runs, whoever asked.  One that an E-STOP breaks off ends without a word of its own:
the mount's state no longer says that it is finding anything.

No Qt in here.  Two threads use it: what a mount says comes in on the link's own.
"""
from __future__ import annotations

import threading
import time
from enum import IntEnum

from .protocol import Axis

STARTS_S = 6.0       # asked for, and not begun by then: it got lost, or there is no such axis
ENDS_S   = 1.5       # not at it any more for so long, and no HOME_COMPLETE: broken off


class Homed(IntEnum):
    NOT     = 0      # not since the mount was switched on, or not known
    RUNNING = 1      # or waiting for the other axis
    YES     = 2
    FAILED  = 3


class Homing:

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock  = threading.Lock()
        # By (camera, axis), but for the last.
        self._asked:  dict[tuple[int, Axis], float] = {}   # what goes on, and since when
        self._inside: dict[tuple[int, Axis], bool]  = {}   # its limits; not in it: none known
        self._tells:  set[tuple[int, Axis]] = set()        # limits of the kind that say it
        self._heard:  set[tuple[int, Axis]] = set()        # HOME_COMPLETE
        self._failed: set[tuple[int, Axis]] = set()
        self._at_it:  dict[int, float] = {}                # when the camera last said it was

    def of(self, cam: int, axis: Axis) -> Homed:
        with self._lock:
            key = (cam, Axis(axis))
            if key in self._asked:
                return Homed.RUNNING
            if key in self._failed:
                return Homed.FAILED
            inside = self._inside.get(key)
            if inside or (key in self._heard and (inside is None or key not in self._tells)):
                return Homed.YES
            return Homed.NOT

    def asked(self, cam: int, axis: Axis) -> None:
        """A homing or a find has been asked for, or is seen to be going on."""
        with self._lock:
            key = (cam, Axis(axis))
            self._failed.discard(key)
            self._asked.setdefault(key, self._clock())

    def limits(self, cam: int, axis: Axis, low: int, high: int, ended: bool = False) -> None:
        """What the mount says they are.  `ended`: at the end of a find, or of a homing that
        came to nothing."""
        with self._lock:
            key = (cam, Axis(axis))
            self._inside.pop(key, None)
            if low or high:
                self._inside[key] = low > 0 or high < 0
                if self._inside[key]:
                    self._tells.add(key)
                self._failed.discard(key)
            elif ended:
                self._failed.add(key)
                self._heard.discard(key)
            if ended:
                self._asked.pop(key, None)

    def complete(self, cam: int, axis: Axis) -> None:
        """HOME_COMPLETE.  It comes after a homing that failed as well, behind its 0 to 0."""
        with self._lock:
            key = (cam, Axis(axis))
            self._asked.pop(key, None)
            if key not in self._failed:
                self._heard.add(key)
                self._inside.pop(key, None)         # they have moved: until it says where to

    def at_it(self, cam: int) -> None:
        """Its state says that it is finding a stop, of whichever axis."""
        with self._lock:
            self._at_it[cam] = self._clock()

    def over(self) -> set[int]:
        """The cameras with one that ended without a word, or never began.  It is not going
        on any more; their limits say where that leaves them."""
        with self._lock:
            now, cams = self._clock(), set()
            for key, asked in list(self._asked.items()):
                last = self._at_it.get(key[0], -1.0)
                if (now - last > ENDS_S) if last >= asked else (now - asked > STARTS_S):
                    del self._asked[key]
                    cams.add(key[0])
            return cams

    def forget(self, cam: int) -> None:
        """Not heard any more: it may be switched off, and on again, with other firmware."""
        with self._lock:
            for kept in (self._asked, self._inside):
                for key in [k for k in kept if k[0] == cam]:
                    del kept[key]
            for kept in (self._tells, self._heard, self._failed):
                kept.difference_update([k for k in kept if k[0] == cam])
            self._at_it.pop(cam, None)
