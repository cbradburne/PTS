"""
Sends a board its new firmware over the link it already has.

The other end is firmware/shared/fw_update.h, whose opening comment has the order
of things and the layouts.  Here:

  FwImage   a built firmware, read from the file and checked for what it says it is
  FwSend    one board's update: what to send next, from what the board has said.
            No thread, no clock and no link of its own, so tools/test_fw_update.py
            can run it against the real receiver over a link that loses things.

updater.py builds the firmware, carries FwSend's packets over the bridge and goes
from one board to the next.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .fw_versions import KINDS
from .protocol import Cmd

# FW_OP_*, FW_ST_*, FW_WHY_* and the sizes, as fw_update.h has them.
OP_ASK, OP_BEGIN, OP_POLL, OP_GO, OP_CONFIRM, OP_CANCEL = 1, 2, 3, 4, 5, 6
ST_IDLE, ST_TAKING, ST_READY, ST_RESTARTING, ST_ON_TRIAL = 0, 1, 2, 3, 4
(WHY_OK, WHY_BUSY, WHY_NOT_NOW, WHY_MOVING, WHY_KIND, WHY_SIZE, WHY_KEY, WHY_FLASH,
 WHY_DAMAGED, WHY_SILENCE, WHY_ON_TRIAL, WHY_CANCELLED, WHY_NO_TARGET, WHY_PLACE) = range(14)

# Who it is for, at the address it goes to: the board itself, or a mount's Teensy, which
# has no radio and gets it through the round screen in front of it (fw_relay.h).
FOR_ITSELF, FOR_TEENSY = 0, 1

PIECE      = 228
BLOCK      = 4096
STATE_LEN  = 20
NUMBER_LEN = 8
TAG_LEN    = 16
TEENSY_PLACE = 0x100000        # FW_PLACE_SIZE in fw_places.h
KEY_SALT   = b"PTS firmware 1"
KEY_ROUNDS = 4096

WHY_TEXT = {
    WHY_BUSY:      "another PC app is sending it an update",
    WHY_NOT_NOW:   "somebody is using its screen (SETUP or camera pairing)",
    WHY_MOVING:    "it is moving",
    WHY_KIND:      "the file is firmware for another kind of board",
    WHY_SIZE:      "the firmware does not fit on it",
    WHY_KEY:       "it was flashed on a computer with another Wi-Fi password in ap_secret.h",
    WHY_FLASH:     "the board could not write it to its memory",
    WHY_DAMAGED:   "it did not arrive as it was sent",
    WHY_SILENCE:   "the link to it was lost for a minute",
    WHY_ON_TRIAL:  "it is still trying out the last update: again in a minute",
    WHY_CANCELLED: "cancelled",
    WHY_NO_TARGET: "the round screen in front of it has to have its new version first",
    WHY_PLACE:     "it was built for the other place in its memory: try again",
}


# ── The file ────────────────────────────────────────────────────────────────

class ImageError(Exception):
    """The file is not what it should be.  In words for the operator."""


@dataclass(frozen=True)
class FwImage:
    """A built firmware."""
    data:    bytes
    kind:    int          # FW_KIND_*
    version: int
    built:   str          # "Dec 25 2026 01:02:03"
    image:   bytes        # what the board will report as its fingerprint
    place:   int = 0      # a Teensy's: where in its memory it was linked for (fw_places.h)

    @property
    def target(self) -> str:
        return KINDS[self.kind][0]

    @property
    def sha256(self) -> bytes:
        return hashlib.sha256(self.data).digest()

    @staticmethod
    def read(path: Path, target: str) -> "FwImage":
        """The file that tools/build.sh made for `target`: a .bin, or a .hex for a Teensy,
        whose targets have the place behind the name, "teensy-1".  Raises ImageError."""
        try:
            data = path.read_bytes()
        except OSError as e:
            raise ImageError(f"there is no built firmware at {path}: {e.strerror}") from e
        return FwImage.of(data, target)

    @staticmethod
    def of(data: bytes, target: str) -> "FwImage":
        target, _, place = target.partition("-")
        if place:
            data = _teensy_image(data, int(place))
            image = hashlib.sha256(data).digest()[:4]
        else:
            # An ESP32 image starts with 0xE9, and has its description at 0x20: a magic
            # word, then at 0xB0 the fingerprint of the program it was made from.
            if len(data) < 0x200 or data[0] != 0xE9 or data[0x20:0x24] != b"\x32\x54\xcd\xab":
                raise ImageError("the file is not an ESP32 firmware")
            # Its last 32 bytes are the fingerprint of all the others.
            if hashlib.sha256(data[:-32]).digest() != data[-32:]:
                raise ImageError("the file is damaged or not all there: build it again")
            image = data[0xB0:0xB4]
        marks = set(re.findall(rb"PTSFW1\|(\w+)\|(\d+)\|([\w ]{11})\|([\d:]{8})\|", data))
        if not marks:
            raise ImageError("the file does not say which firmware it is: it is an old one")
        if len(marks) > 1:
            raise ImageError(f"the file says it is {len(marks)} different firmwares")
        name, version, date, time = (m.decode() for m in marks.pop())
        kind = next((k for k, v in KINDS.items() if v[3] == name), 0)
        is_for = KINDS[kind][0] if kind else name
        if is_for != target:
            raise ImageError(f"the file is the firmware for {is_for}, not for {target}")
        return FwImage(data, kind, int(version), f"{date} {time}", image, int(place or 0))


def _teensy_image(text: bytes, place: int) -> bytes:
    """What an Intel .hex puts into a Teensy's flash, from the start of that place on.
    Raises ImageError."""
    out, high, ended = {}, 0, False
    for line in text.split():
        try:
            if not line.startswith(b":"):
                raise ValueError
            raw = bytes.fromhex(line[1:].decode("ascii"))
        except ValueError:
            raise ImageError("the file is not a Teensy's firmware") from None
        if len(raw) < 5 or len(raw) != raw[0] + 5 or sum(raw) & 0xFF:
            raise ImageError("the file is damaged: build it again")
        kind, d = raw[3], raw[4:-1]
        if kind == 0:
            out[high + int.from_bytes(raw[1:3], "big")] = d
        elif kind == 1:
            ended = True
        elif kind == 4:
            high = int.from_bytes(d, "big") << 16
        elif kind != 5:                     # 5: where it begins, which the image says itself
            raise ImageError("the file is not a Teensy's firmware")
    if not ended or not out:
        raise ImageError("the file is not all there: build it again")
    first = 0x60000000 + place * TEENSY_PLACE
    if min(out) != first:
        raise ImageError("the file was built for another place in the Teensy's memory")
    end = max(at + len(d) for at, d in out.items()) - first
    if end > TEENSY_PLACE:
        raise ImageError("the firmware is too big for its place in the Teensy's memory")
    img = bytearray(b"\xFF" * (-(-end // 1024) * 1024))
    for at, d in out.items():
        img[at - first:at - first + len(d)] = d
    # As the Teensy looks at it before it starts one (fw_belongs): what it is, where it
    # begins, and where it says it lies.
    head, entry, self_at = (int.from_bytes(img[at:at + 4], "little") for at in (0x1000, 0x1004, 0x1014))
    if img[:4] != b"FCFB" or head != 0x432000D1 or self_at != first + 0x1000 or \
            not entry & 1 or not self_at < entry < first + len(img):
        raise ImageError("the file is not a Teensy 4.1's firmware")
    return bytes(img)


def key_of(password: str) -> bytes:
    """What an update is signed with, from AP_PASSWORD."""
    return hashlib.pbkdf2_hmac("sha256", password.encode(), KEY_SALT, KEY_ROUNDS)


def rig_password(shared: Path) -> str:
    """AP_PASSWORD as tools/build.sh would put it into a board from here: from the
    environment, else firmware/shared/ap_secret.h, else the published placeholder."""
    given = os.environ.get("AP_PASSWORD")
    if given and os.name != "nt":           # build.bat cannot pass it on
        return given
    try:
        m = re.search(r'^\s*#\s*define\s+AP_PASSWORD\s+"([^"]*)"',
                      (shared / "ap_secret.h").read_text(encoding="utf-8"), re.M)
    except OSError:
        m = None
    return m[1] if m else "changeme123"


# ── One board's update ──────────────────────────────────────────────────────

# FwSend.phase
ASKING, BEGINNING, SENDING, READY, GOING, FAILED = (
    "asking", "beginning", "sending", "ready", "going", "failed")


@dataclass
class _State:
    session: int
    state:   int
    why:     int
    block:   int
    pieces:  int
    kind:    int
    number:  bytes

    @staticmethod
    def read(payload: bytes, target: int) -> Optional["_State"]:
        if len(payload) < STATE_LEN or payload[0] != target:
            return None
        _, session, state, why, block, pieces, kind = struct.unpack(">BHBBHIB", payload[:12])
        return _State(session, state, why, block, pieces, kind, payload[12:STATE_LEN])


def is_taking(payload: bytes) -> bool:
    """A board's STATE: is it, or the Teensy behind it, taking in new firmware just now?"""
    return len(payload) >= STATE_LEN and payload[3] == ST_TAKING


class FwSend:
    """What to send one board next.

    poll(now) gives the packets that are due, as (command, payload); on_state() takes
    what the board answered.  `phase` runs from ASKING to READY, when all of it is on
    the board and checked; go() then asks it to restart.  FAILED has `error`.
    """
    WINDOW     = 8         # pieces under way at once: what a board takes in while it is
                           # busy for a moment, and half of the hub's queue
    ANSWER_S   = 0.3       # a STATE is due within this, or it is asked for
    ASK_S      = 0.7       # the first one makes the key, a fifth of a second
    GIVE_UP_S  = 20.0      # nothing at all from the board
    GO_EVERY_S = 1.0
    GONE_S     = 5.0       # told to restart, and no answer: it has, or is out of reach

    def __init__(self, image: FwImage, key: bytes, session: Optional[int] = None,
                 target: int = FOR_ITSELF) -> None:
        self.image   = image
        self.target  = target
        self.session = session or int.from_bytes(os.urandom(2), "big") or 1
        self.phase   = ASKING
        self.error   = ""
        self.why     = WHY_OK          # what the board last gave as a reason
        self.resent  = 0               # pieces sent more than once
        self._key    = key
        self._begin  = b""
        self._going  = False
        self._block  = 0
        self._sent: dict[int, int] = {}     # piece of this block -> when, as a count
        self._held   = 0
        self._count  = 0
        self._asked  = False                # a POLL is out: its answer settles what is lost
        self._heard: Optional[float] = None
        self._due    = 0.0                  # when to speak again if nothing comes
        self._blocks = (len(image.data) + BLOCK - 1) // BLOCK

    @property
    def fraction(self) -> float:
        """How much of it is on the board, 0 to 1."""
        if self.phase in (ASKING, BEGINNING):
            return 0.0
        if self.phase in (READY, GOING):
            return 1.0
        return min(1.0, self._block / self._blocks)

    # ── What the board says ──

    def on_state(self, payload: bytes, now: float) -> None:
        s = _State.read(payload, self.target)
        if s is None or self.phase == FAILED:
            return
        self._heard = now
        self.why    = s.why
        ours        = s.session == self.session
        if self.phase == ASKING:
            if s.why:
                self._fail(WHY_TEXT.get(s.why, f"it refused (reason {s.why})"))
            elif s.kind != self.image.kind:
                self._fail(WHY_TEXT[WHY_KIND])
            else:
                self._begin = self._make_begin(s.number)
                self.phase, self._due = BEGINNING, now
            return
        if self.phase == BEGINNING:
            if ours and s.state == ST_TAKING:
                self.phase = SENDING
            elif s.why:
                self._fail(WHY_TEXT.get(s.why, f"it refused (reason {s.why})"))
                return
            else:
                return                      # an answer to the ASK, come twice
        if s.state == ST_READY and ours:
            if self.phase == SENDING:
                self.phase = READY
            return
        if self.phase == SENDING:
            if not ours or s.state != ST_TAKING:
                # It restarted, or gave up on it.
                self._fail(WHY_TEXT.get(s.why, "") or "it restarted in the middle of it")
                return
            self._progress(s, now)
        elif self.phase == READY:
            if self._going and (s.state == ST_ON_TRIAL or ours and s.state == ST_RESTARTING):
                self.phase = GOING          # ON_TRIAL: its word that it would was lost
            else:
                self._fail(WHY_TEXT.get(s.why, "") or "it restarted before it was told to")

    def _progress(self, s: _State, now: float) -> None:
        if s.block < self._block:
            return                          # said before it wrote that block
        if s.block > self._block:
            self._block, self._sent, self._held, self._asked = s.block, {}, 0, False
        self._held |= s.pieces
        newest = max((n for p, n in self._sent.items() if self._held >> p & 1), default=-1)
        for p in [p for p, n in self._sent.items()
                  if not self._held >> p & 1 and (self._asked or n < newest)]:
            del self._sent[p]               # one sent after it is there: this one was lost
            self.resent += 1
        self._asked = False
        self._due   = now + self.ANSWER_S

    # ── What to send ──

    def poll(self, now: float) -> list[tuple[Cmd, bytes]]:
        if self._heard is None:
            self._heard = now
        if self.phase == FAILED:
            return []
        if self.phase != READY and self.phase != GOING and now - self._heard > self.GIVE_UP_S:
            self._fail("it does not answer" if self.phase == ASKING else
                       "the link to it was lost")
            return []
        if self.phase == SENDING:
            return self._pieces(now)
        if now < self._due:
            return []
        if self.phase == ASKING:
            self._due = now + self.ASK_S
            return [self._ctrl(OP_ASK)]
        if self.phase == BEGINNING:
            self._due = now + self.ASK_S
            return [(Cmd.FW_CTRL, self._begin)]
        if self.phase == READY and self._going:
            if now - self._heard > self.GONE_S:
                self.phase = GOING
                return []
            self._due = now + self.GO_EVERY_S
            return [self._ctrl(OP_GO)]
        return []

    def _pieces(self, now: float) -> list[tuple[Cmd, bytes]]:
        out  = []
        data = self.image.data[self._block * BLOCK:(self._block + 1) * BLOCK]
        of   = (len(data) + PIECE - 1) // PIECE
        busy = sum(1 for p in self._sent if not self._held >> p & 1)
        for p in range(of):
            if busy >= self.WINDOW:
                break
            if p in self._sent or self._held >> p & 1:
                continue
            out.append((Cmd.FW_DATA, struct.pack(">BHHB", self.target, self.session, self._block, p)
                        + data[p * PIECE:(p + 1) * PIECE]))
            self._sent[p] = self._count
            self._count  += 1
            busy         += 1
        if out:
            self._due = now + self.ANSWER_S
        elif now >= self._due:
            self._due, self._asked = now + self.ANSWER_S, True
            out.append(self._ctrl(OP_POLL))
        return out

    def go(self, now: float) -> None:
        """All of it is there: have it restart, as soon as it will."""
        if not self._going:
            self._going, self._due, self._heard = True, now, now

    def hold(self) -> None:
        """Not now after all: it stays on the firmware it runs."""
        self._going = False

    def cancel(self) -> list[tuple[Cmd, bytes]]:
        if self.phase not in (FAILED, GOING):
            self._fail(WHY_TEXT[WHY_CANCELLED])
            return [self._ctrl(OP_CANCEL)]
        return []

    @staticmethod
    def confirm(target: int = FOR_ITSELF) -> tuple[Cmd, bytes]:
        """To a board that runs the new firmware: it was heard, and may keep it."""
        return Cmd.FW_CTRL, struct.pack(">BBH", OP_CONFIRM, target, 0)

    def _ctrl(self, op: int) -> tuple[Cmd, bytes]:
        return Cmd.FW_CTRL, struct.pack(">BBH", op, self.target, self.session)

    def _make_begin(self, number: bytes) -> bytes:
        img  = self.image
        what = struct.pack(">BHI", img.kind, img.version, len(img.data)) + img.sha256
        tag  = hmac.new(self._key, number + bytes([self.target]) + what,
                        hashlib.sha256).digest()[:TAG_LEN]
        return struct.pack(">BBH", OP_BEGIN, self.target, self.session) + what + tag

    def _fail(self, error: str) -> None:
        self.phase, self.error = FAILED, error
