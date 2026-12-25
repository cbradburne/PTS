"""
on_air.py — which cameras are on air (red) and which on preview (green), as the hub says
it: CMD_ON_AIR.

firmware/shared/on_air.h has the layout and the reasons; tools/test_on_air.py holds this
file against it.  Where the hub gets it from is comms/locations.py.
"""
from __future__ import annotations

import struct
import time
from dataclasses import dataclass

from .protocol import ParseError

NOBODY, ATEM, OSC, TEST = 0, 1, 2, 4          # who says so: ONAIR_, one or more
OFF, PREVIEW, PROGRAM = range(3)              # what a camera is

MARKS_LEN = 9
OLD_S     = 15.0          # not heard for this long: no borders


def who_text(who: int) -> str:
    said = [text for bit, text in ((ATEM, "the switcher"), (OSC, "over OSC"), (TEST, "a test"))
            if who & bit]
    return " and ".join(said) or "nobody says"


@dataclass(frozen=True)
class Marks:
    who: int = NOBODY
    program: int = 0
    preview: int = 0

    def of(self, cam: int) -> int:
        if self.who == NOBODY or not 1 <= cam <= 32:
            return OFF
        bit = 1 << (cam - 1)
        return PROGRAM if self.program & bit else PREVIEW if self.preview & bit else OFF

    def __str__(self) -> str:
        if self.who == NOBODY:
            return "nobody says any more what is on air: no borders"
        def cams(what: int) -> str:
            return " ".join(f"cam{c}" for c in range(1, 33) if self.of(c) == what) or "none"
        return f"{cams(PROGRAM)}, on preview: {cams(PREVIEW)}  ({who_text(self.who)})"


def decode_marks(payload: bytes) -> Marks:
    if len(payload) < MARKS_LEN:
        raise ParseError(f"ON_AIR payload too short: {len(payload)}")
    return Marks(*struct.unpack(">BII", payload[:MARKS_LEN]))


class Heard:
    """What the hub last said, and when."""

    def __init__(self) -> None:
        self._at: tuple[Marks, float] = (Marks(), 0.0)      # in one piece: two threads

    def hear(self, marks: Marks) -> bool:
        """True if it is something new."""
        before = self.marks()
        self._at = (marks, time.monotonic())
        return marks != before

    def marks(self) -> Marks:
        marks, at = self._at
        return marks if time.monotonic() - at < OLD_S else Marks()

    def forget(self) -> None:
        self._at = (Marks(), 0.0)
