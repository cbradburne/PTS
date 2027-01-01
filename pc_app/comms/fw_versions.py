"""
Which firmware each board runs, and whether there is something newer.

Every board sends a version record with its health report (firmware/shared/
fw_info.h).  firmware/shared/fw_versions.h, in the same copy of the project as
this app, holds the newest number of each firmware and what was new in every one.
Between the two the app can say what somebody standing in front of five mounts
cannot see: which of them are behind, and what they are missing.

A copy of the app without the firmware folder beside it still names the versions;
it only cannot say what is newest.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from .protocol import HEALTH_BRIDGE_TAIL_LEN, HEALTH_FW_LEN, HEALTH_NODE_BRIDGE

VERSIONS_H = (Path(__file__).resolve().parent.parent.parent
              / "firmware" / "shared" / "fw_versions.h")

# FW_KIND_* in fw_info.h: (what tools/build.sh calls it, the name its number goes
# by in fw_versions.h, what a person calls the board, the name in its mark).
# The last one is for the boards, which take a wireless update by it, so it never
# changes: for three of them it is what build.sh called them until January 2027.
KINDS: dict[int, tuple[str, str, str, str]] = {
    1: ("hub",       "hub",       "XIAO hub",     "hub"),
    2: ("hubeth",    "hub",       "wired hub",    "hubeth"),
    3: ("sat",       "sat",       "satellite",    "sat"),
    4: ("amoled",    "amoled",    "round screen", "amoled"),
    5: ("teensyts4", "teensyts4", "Teensy",       "teensy"),
    6: ("teensy",    "teensy",    "Teensy",       "teensyts3"),
    7: ("display",   "display",   "display",      "p4display"),
}

# FW_FLAG_* in fw_info.h
FLAG_WIRELESS  = 0x01     # it can be given a new version without a cable
FLAG_ON_TRIAL  = 0x02     # just given this one that way, and not yet proven
FLAG_WENT_BACK = 0x04     # the last one did not work out: back on the one before
FLAG_PLACE_1   = 0x08     # a Teensy: the place in its memory that the next one has to be
FLAG_PLACE_2   = 0x10     # built for (fw_places.h)
FLAG_PASSES_ON = 0x20     # a round screen: it passes firmware on to the Teensy behind it

_EPOCH = datetime(2020, 1, 1)


@dataclass(frozen=True)
class FwRecord:
    """What a board says about the firmware it runs."""
    kind:    int
    version: int
    flags:   int = 0
    built:   Optional[datetime] = None     # by the clock of the computer that built it
    image:   bytes = b"\0\0\0\0"           # the start of the image's fingerprint

    @property
    def target(self) -> str:
        """What tools/build.sh calls it: "amoled"."""
        return KINDS[self.kind][0] if self.kind in KINDS else f"kind {self.kind}"

    @property
    def number_of(self) -> str:
        """The name its version number goes by: both hubs count as one."""
        return KINDS[self.kind][1] if self.kind in KINDS else ""

    @property
    def wireless(self) -> bool:
        return bool(self.flags & FLAG_WIRELESS)

    @property
    def place(self) -> int:
        """A Teensy's: where its next version goes, and has to be built for.  Else 0."""
        return 1 if self.flags & FLAG_PLACE_1 else 2 if self.flags & FLAG_PLACE_2 else 0

    @property
    def passes_on(self) -> bool:
        return bool(self.flags & FLAG_PASSES_ON)

    @property
    def on_trial(self) -> bool:
        return bool(self.flags & FLAG_ON_TRIAL)

    @property
    def went_back(self) -> bool:
        return bool(self.flags & FLAG_WENT_BACK)

    @property
    def built_text(self) -> str:
        """"24 Dec 16:44", or "" when the board did not say."""
        return f"{self.built.day} {self.built:%b %H:%M}" if self.built else ""


def decode_fw_record(health_payload: bytes) -> Optional[FwRecord]:
    """The version record in a CMD_HEALTH payload, or None if it has none: the
    board's firmware is from before there were numbers.

    It sits straight after the 24 uniform bytes, or in a mount's round screen after
    that board's own tail.  Those places never move (protocol.h, HEALTH_FW_LEN).
    """
    at = 24 + (HEALTH_BRIDGE_TAIL_LEN
               if health_payload[:1] == bytes([HEALTH_NODE_BRIDGE]) else 0)
    raw = health_payload[at:at + HEALTH_FW_LEN]
    if len(raw) < HEALTH_FW_LEN:
        return None
    kind, version, flags, built, image = struct.unpack(">BHBI4s", raw)
    if version == 0:
        return None
    return FwRecord(kind, version, flags,
                    _EPOCH + timedelta(minutes=built) if built else None, image)


@dataclass
class Release:
    """One version of one firmware."""
    number: int
    date:   str
    what:   str


@dataclass
class Versions:
    """The versions this copy of the project holds: {"amoled": [Release, ...]},
    newest first.  Empty when there is no firmware folder beside the app."""
    of: dict[str, list[Release]] = field(default_factory=dict)

    @staticmethod
    def load(path: Path = VERSIONS_H) -> "Versions":
        try:
            return Versions(parse_versions(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):       # tools/test_fw_versions.py says what is wrong
            return Versions()

    def newest(self, name: str) -> int:
        """The newest number of a firmware, 0 if this copy does not know it."""
        return self.of[name][0].number if self.of.get(name) else 0

    def missing(self, rec: Optional[FwRecord], name: str = "") -> list[Release]:
        """What a board has yet to get, newest first.  Without a record (firmware
        from before there were numbers) it is everything under `name`."""
        have = rec.version if rec else 0
        return [r for r in self.of.get(rec.number_of if rec else name, [])
                if r.number > have]

    def newer_than_ours(self, rec: FwRecord) -> bool:
        """The board runs a version this copy of the project has not heard of: it
        was flashed from a newer copy, and this one wants a pull."""
        newest = self.newest(rec.number_of)
        return newest > 0 and rec.version > newest


# "//   3  2026-12-25  What is new in it." and the lines that carry it on.
_ENTRY = re.compile(r"^//   (\d+)  (\d{4}-\d\d-\d\d)  (\S.*)$")
_MORE  = re.compile(r"^//       +(\S.*)$")
_HEAD  = re.compile(r"^// ── ([a-z0-9]+) ─+$")
_NUMBER = re.compile(r"^#define FW_VERSION_([A-Z0-9]+)\s+(\d+)$")


def parse_versions(text: str) -> dict[str, list[Release]]:
    """fw_versions.h, read into {"amoled": [Release, ...]}, newest first.

    Raises ValueError where the file contradicts itself: a number that is not the
    newest entry's, entries out of order, a firmware without one.
    """
    out: dict[str, list[Release]] = {}
    name = ""
    for line in text.splitlines():
        line = line.rstrip()
        if m := _HEAD.match(line):
            name = m[1]
            out[name] = []
        elif (m := _ENTRY.match(line)) and name:
            out[name].append(Release(int(m[1]), m[2], m[3]))
        elif (m := _MORE.match(line)) and name and out[name]:
            out[name][-1].what += " " + m[1]
        elif m := _NUMBER.match(line):
            if m[1].lower() != name:
                raise ValueError(f"FW_VERSION_{m[1]} stands under the heading {name!r}")
            numbers = [r.number for r in out[name]]
            if numbers != list(range(int(m[2]), 0, -1)):
                raise ValueError(f"{name} is at version {m[2]}, but its list reads {numbers}")
    return out


# ── Every board there is ────────────────────────────────────────────────────

# By a health report's node_type: what a person calls the board, and which
# firmware it must be on when it does not say.  An old Teensy may be on either
# library, but they are flashed with TeensyStep 3 now.
_NODES: dict[int, tuple[str, str]] = {
    0: ("hub", "hub"),
    1: ("round screen", "amoled"),
    2: ("Teensy", "teensy"),
    3: ("hub display", "display"),
    4: ("satellite", "sat"),
}

HERE_FOR_S = 35.0      # three reports missed: the board is not there just now


@dataclass
class Board:
    """One board of the system, by what it last said about itself."""
    name:   str                       # "cam1 round screen", "hub", "satellite Foyer"
    addr:   int                       # the mount_id its packets carry
    node:   int                       # HEALTH_NODE_*
    record: Optional[FwRecord]        # None: firmware from before there were numbers
    heard:  float                     # time.monotonic() of its last report

    @property
    def firmware(self) -> str:
        """The name its version number goes by: "amoled"."""
        if self.record and self.record.number_of:
            return self.record.number_of
        return _NODES.get(self.node, ("", ""))[1]

    @property
    def target(self) -> str:
        """What tools/build.sh would flash it with.  "hub" for a hub that has not
        said which of the two it is."""
        return self.record.target if self.record else self.firmware

    @property
    def order(self) -> tuple:
        """Hub, its display, the satellites, then mount by mount."""
        return ({0: 0, 3: 1, 4: 2}.get(self.node, 3), self.addr, self.node, self.name)


class FirmwareWatch:
    """What every board runs, from the health reports as they come in.

    note() returns a line for the log when there is something to say: a board heard
    for the first time, or one that runs something else than it did.  Thirteen
    boards say the same thing every ten seconds, and once is enough.
    """

    def __init__(self, versions: Optional[Versions] = None) -> None:
        self.versions = versions if versions is not None else Versions.load()
        # By what it is and where its packets come from.  Not by name: a satellite
        # is "satellite 1" until the hub has passed its name on.
        self._boards: dict[tuple[int, int], Board] = {}
        self._said:   dict[str, Optional[FwRecord]] = {}

    def boards(self) -> list[Board]:
        """Every board heard so far, in the order somebody would walk past them."""
        return sorted(self._boards.values(), key=lambda b: b.order)

    def note(self, who: str, addr: int, node: int, payload: bytes,
             now: float) -> Optional[str]:
        """A health report came in.  who: "cam1", "hub", "Foyer".  Returns a line for
        the log, or None."""
        what = _NODES.get(node, (f"board type {node}", ""))[0]
        if node == 4:
            name = f"{what} {who.removeprefix('SAT ')}"
            # Its place on the hub is the order it connected in, so after a restart
            # of the hub it may come back from another one.
            for key in [k for k, b in self._boards.items()
                        if b.name == name and k != (node, addr)]:
                del self._boards[key]
        else:
            name = f"{who} {what}" if node in (1, 2) else what
        rec = decode_fw_record(payload)
        self._boards[node, addr] = board = Board(name, addr, node, rec, now)
        if name in self._said and self._said[name] == rec:
            return None
        was, self._said[name] = self._said.get(name), rec
        line = f"FIRMWARE {name}: {self.describe(board)}"
        if rec is not None and was is not None and was.version != rec.version:
            line += f" (it was on version {was.version})"
        return line

    def describe(self, board: Board) -> str:
        """In words: what it runs, and whether that is the newest."""
        rec, missing = board.record, self.versions.missing(board.record, board.firmware)
        if rec is None:
            text = "from before there were version numbers"
        else:
            text = f"version {rec.version}" + (f", built {rec.built_text}" if rec.built else "")
            if rec.on_trial:
                text += ", on trial"
            if rec.went_back:
                text += ", back on it after an update that did not work out"
        if missing:
            text += f" — needs flashing: version {missing[0].number} is out"
        elif rec is not None and self.versions.newer_than_ours(rec):
            text += (f" — newer than this copy of the project, which stops at "
                     f"{self.versions.newest(rec.number_of)}: pull it")
        return text
