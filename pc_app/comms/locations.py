"""
locations.py — the places one system has cameras in, a concert hall and its foyer, as the
hub keeps them: CMD_LOCATION.

Each has a name, a switcher of its own and up to five cameras, each on one of that
switcher's inputs.  This PC is told once which one it is at (Config > Mounts) and shows
that one's cameras.

firmware/shared/locations.h has the layouts and the reasons; tools/test_on_air.py holds
this file against it.
"""
from __future__ import annotations

import ipaddress
import struct
from dataclasses import dataclass

from .protocol import HUB_SENTINEL, Cmd, ParseError, build_packet

MAX       = 4             # locations
CAMS      = 5             # cameras of one
CAM_MAX   = 20            # the highest camera number
NAME_LEN  = 16            # bytes of its name, UTF-8
INPUT_MAX = 255           # the switcher's inputs that are looked at
FIXED_LEN = 19
HEAD_LEN  = 6

OP_ASK, OP_SET, OP_REMOVE, OP_TEST = range(4)
SWITCHER_NONE, CALLING, FULL, CONNECTED = range(4)       # the hub's link to it: ATEM_


@dataclass(frozen=True)
class Location:
    number: int = 0                       # 0 to 3, the same for as long as it exists
    address: str = ""                     # its switcher's, "" for none
    cams: tuple[int, ...] = (1, 2, 3, 4, 5)       # 0: an empty row
    inputs: tuple[int, ...] = (1, 2, 3, 4, 5)     # of the switcher; 0: on none
    name: str = ""
    # What the hub says about it besides
    there: int = 1                        # which ones there are, bit 0 for number 0
    saved: bool = False                   # somebody has set it up
    state: int = SWITCHER_NONE
    who: int = 0                          # who says what is on air here: on_air
    switcher: str = ""                    # what the switcher calls itself

    @property
    def label(self) -> str:
        return self.name or f"Location {self.number + 1}"

    @property
    def shown(self) -> list[int]:
        """Its cameras' numbers."""
        return [c for c in self.cams if c]

    def settings(self) -> tuple:
        return self.address, self.cams, self.inputs, self.name

    def __str__(self) -> str:
        cams = ", ".join(f"cam{c}" + (f" on input {i}" if i else "")
                         for c, i in zip(self.cams, self.inputs) if c)
        return f"{self.label}: {cams or 'no cameras'}; switcher: {self.switcher_text()}"

    def switcher_text(self) -> str:
        return {SWITCHER_NONE: "no address set",
                CALLING: f"no answer from {self.address}",
                FULL: f"{self.address} has no connection free",
                CONNECTED: f"connected to {self.switcher or 'it'} at {self.address}",
                }.get(self.state, "?")


def decode(payload: bytes) -> Location:
    p, n = payload, len(payload)
    at = HEAD_LEN + (p[5] if n >= HEAD_LEN else 0)
    if n < at + FIXED_LEN:
        raise ParseError(f"LOCATION payload too short: {n}")
    address = str(ipaddress.IPv4Address(p[at:at + 4]))
    return Location(p[0], "" if address == "0.0.0.0" else address, tuple(p[at + 4:at + 9]),
                    struct.unpack(">5H", p[at + 9:at + FIXED_LEN]),
                    p[at + FIXED_LEN:].decode("utf-8", "replace"),
                    p[1], bool(p[2]), p[3], p[4], p[HEAD_LEN:at].decode("utf-8", "replace"))


def address_ok(text: str) -> bool:
    """Four numbers with dots, or nothing."""
    try:
        return not text or bool(ipaddress.IPv4Address(text))
    except ValueError:
        return False


def short(name: str) -> str:
    """As much of a name as the hub keeps, and nothing that is no letter."""
    name = "".join(c for c in name if c.isprintable()).strip()
    return name.encode("utf-8")[:NAME_LEN].decode("utf-8", "ignore").rstrip()


def _pkt(op: int, *rest: bytes) -> bytes:
    return build_packet(HUB_SENTINEL, Cmd.LOCATION, bytes([op]) + b"".join(rest))


def pkt_ask() -> bytes:
    return _pkt(OP_ASK)


def pkt_set(loc: Location) -> bytes:
    return _pkt(OP_SET, bytes([loc.number]),
                ipaddress.IPv4Address(loc.address or "0.0.0.0").packed, bytes(loc.cams),
                struct.pack(">5H", *loc.inputs), short(loc.name).encode("utf-8"))


def pkt_remove(number: int) -> bytes:
    return _pkt(OP_REMOVE, bytes([number]))


def pkt_test(number: int) -> bytes:
    return _pkt(OP_TEST, bytes([number]))


class Known:
    """The locations as the hub last described them."""

    def __init__(self) -> None:
        self.all: dict[int, Location] = {}

    def hear(self, loc: Location) -> bool:
        """True if there is something new in it."""
        before   = self.all
        self.all = {n: l for n, l in sorted({**before, loc.number: loc}.items()) if loc.there >> n & 1}
        return self.all != before

    def free(self) -> int:
        """A number for a new one, or -1."""
        return next((n for n in range(MAX) if n not in self.all), -1)

    def new(self, name: str) -> Location:
        """An empty one, to be sent to the hub."""
        return Location(self.free(), cams=(0,) * CAMS, inputs=(0,) * CAMS, name=name)

    def forget(self) -> None:
        self.all = {}
