"""What the log keeps of a camera's power supply.

A Blackmagic camera reports its supply every few seconds: millivolts, percent,
and a number of flags.  Logged as it came it was two thirds of the log, so from
2026-08-15 only the first reading was kept.

That hid something worth seeing.  Two Pocket 4Ks, one with a battery in it and
one without, lose their autofocus after days on, and only switching them off and
on brings it back (2026-12-23).  A supply that sags is one suspect: the camera is
rated for 10.8 V and up on its DC input, and the ones powered through a mount have
reported anything from 10.85 to 12.02 V, each a single reading taken as the app
started.  What they get while the motors run nobody had looked at.

So one line every five minutes, with the time of the lowest reading, to hold
against the moves in the same log:

  CAM POWER cam1 — 17:20:03 to 17:25:01: lowest 10.92 V at 17:23:41, highest
    11.23 V, last 11.19 V, external power, battery 99% [19]

and one at once when the camera changes to its battery, back, or to charging it.

Pure Python, no Qt.  tools/test_cam_power.py checks it, from the packet to the line.
"""
from __future__ import annotations

from typing import NamedTuple, Optional

PERIOD_S = 300.0      # one line this often
CHANGES  = 4          # changes of supply logged at once per period; the rest are
                      # counted, so one flapping between the two cannot flood

# The DC input of a Pocket 4K or 6K, from Blackmagic's manual.
RATED_MIN_V = 10.8

# Blackmagic's Bluetooth document does not describe this report.  These three are
# read off this rig: cameras with no battery in them report 2 or 18; one with a
# battery 3 or 19, and 23 for a while after its supply had been off.  What 16 is
# for is not known, so the number itself is logged as well.
BATTERY, EXTERNAL, CHARGING = 0x01, 0x02, 0x04
_KNOWN = BATTERY | EXTERNAL | CHARGING


def supply(percent: int, state: int) -> str:
    """What the camera is running on, in words."""
    if not state & EXTERNAL:
        return "ON ITS BATTERY %d%%" % percent if state & BATTERY else "supply not known"
    if state & CHARGING:
        return "external power, battery charging %d%%" % percent
    if state & BATTERY:
        return "external power, battery %d%%" % percent
    return "external power, no battery"


class Line(NamedTuple):
    low:  bool            # under what the camera is rated for
    text: str


class CamPower:
    """One camera's reports in, the lines worth logging out."""

    def __init__(self) -> None:
        self._last: Optional[tuple[float, int, int]] = None    # volts, percent, state
        self._clock     = ""                                   # ...and when that was
        self._start: Optional[float] = None                    # this period
        self._from      = ""
        self._lo: Optional[float] = None                       # external power only:
        self._lo_clock  = ""                                   # a battery's volts are
        self._hi        = 0.0                                  # another scale
        self._changes   = 0

    def note(self, millivolts: int, percent: int, state: int,
             now: float, clock: str) -> list[Line]:
        """`now` in seconds on a clock that never jumps, `clock` as the log has it."""
        out: list[Line] = []
        if self._start is not None and now - self._start >= PERIOD_S:
            # From its first reading to its last, so a camera that has been away
            # shows by the times, and what it got just before it went is kept.
            out.append(self._summary())
            self._start = None
        if self._start is None:
            self._start, self._from = now, clock
            self._lo, self._changes = None, 0

        volts = millivolts / 1000.0
        if self._last is not None and (state ^ self._last[2]) & _KNOWN:
            self._changes += 1
            if self._changes <= CHANGES:
                out.append(Line(False, "now %s [%d] at %.2f V, was %s [%d] at %.2f V" % (
                    supply(percent, state), state, volts,
                    supply(*self._last[1:]), self._last[2], self._last[0])))
        if state & EXTERNAL:
            if self._lo is None:
                self._lo = self._hi = volts
                self._lo_clock = clock
            elif volts < self._lo:
                self._lo, self._lo_clock = volts, clock
            else:
                self._hi = max(self._hi, volts)
        self._last, self._clock = (volts, percent, state), clock
        return out

    def _summary(self) -> Line:
        volts, percent, state = self._last
        text = "%s to %s: " % (self._from, self._clock)
        low = self._lo is not None and round(self._lo, 2) < RATED_MIN_V
        if self._lo is not None:
            text += "lowest %.2f V at %s, highest %.2f V, " % (self._lo, self._lo_clock,
                                                               self._hi)
        text += "last %.2f V, %s [%d]" % (volts, supply(percent, state), state)
        if self._changes > CHANGES:
            text += "; %d changes of supply, %d not logged" % (self._changes,
                                                               self._changes - CHANGES)
        if low:
            text += " — UNDER the %.1f V a Pocket 4K or 6K is rated for" % RATED_MIN_V
        return Line(low, text)
