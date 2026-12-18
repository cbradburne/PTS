"""
Where each PTS camera's window is in the ATEM multiview, and the tracker's
settings.

A "camera" here is a PTS camera — a mount, PTS 1-5 — never the ATEM's own
input numbering, which is not in the same order: which window shows which PTS
camera is set on the page.  A window with no PTS camera is not looked at.

An ATEM multiview is four quadrants, and each quadrant is either ONE large
window or FOUR small ones — the Constellation's 4, 7, 10, 13 and 16-view
layouts are just the five ways of choosing.  So a layout here is four flags,
one per quadrant: split or not.  At 1080p a large window is 960x540 and a
small one 480x270.

Windows are numbered in reading order: by their top edge, then their left.
The page draws the numbers on the multiview, so nobody needs to know the rule.
Splitting or joining a quadrant renumbers the windows after it, so a camera
is carried by its place IN ITS QUADRANT instead (remap_cameras): the
quadrants that did not change keep their cameras where they were; a camera on
a quadrant's large window goes to its top-left small one when it is split,
and back when it is joined, and the other three small windows' cameras are
let go.

A window's picture is not all picture: the multiview draws a border round it
(red or green for tally), and a label at the bottom if labels are on.  The
INSET trims the border; the LABEL STRIP hides the bottom of the window from
the detector.  The inset is given in pixels of a 1080-line multiview and
scaled to whatever arrives, so a 720p capture trims the same share.
"""
from __future__ import annotations

import copy
import json
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

QUADRANT_NAMES = ("top left", "top right", "bottom left", "bottom right")
MAX_CAMERAS = 5          # the rig's mounts: PTS 1-5

# Defaults ---------------------------------------------------------------------
# The rig's multiview (the operator's screenshot, 2026-12-18): Preview and
# Program large across the top, eight small windows below — 10 views, the
# bottom quadrants split.  Preview and Program are never tracked: each repeats
# a camera that has a window of its own.  Window 3 is PTS 1.  The ATEM's
# inputs are not in PTS order, so PTS 2-5 start on windows 4-7 only until the
# operator sets them.
DEFAULT_SPLIT = (False, False, True, True)
DEFAULT_CAMERAS = {2: 1, 3: 2, 4: 3, 5: 4, 6: 5}     # window index -> PTS camera
DEFAULT_INSET_PX = 4             # at 1080 lines: the tally border and a margin
# Where the head should sit, from the top of the picture.  The PC tracker's
# default aim is a sixth of the height above the middle (tracking_loop.py,
# _target_cy = -frame_h / 6), which is a third of the way down.
DEFAULT_HEAD_HEIGHT = 1.0 / 3.0
DEFAULT_DETECT_HZ = 12.0


@dataclass(frozen=True)
class Window:
    """One window of the multiview, in the captured frame's pixels."""
    index: int
    x: int
    y: int
    w: int
    h: int
    large: bool
    quadrant: int = 0     # 0-3: top left, top right, bottom left, bottom right
    slot: int = 0         # in its quadrant: 0 for a large window, 0-3 small


def windows(frame_w: int, frame_h: int, split) -> list[Window]:
    """Every window of a multiview frame, in reading order.  Odd sizes are
    floored, so windows never reach past the frame."""
    qw, qh = frame_w // 2, frame_h // 2
    rects = []
    for q, (qx, qy) in enumerate(((0, 0), (qw, 0), (0, qh), (qw, qh))):
        if split[q]:
            sw, sh = qw // 2, qh // 2
            for r in range(2):
                for c in range(2):
                    rects.append((qx + c * sw, qy + r * sh, sw, sh, False, q, 2 * r + c))
        else:
            rects.append((qx, qy, qw, qh, True, q, 0))
    rects.sort(key=lambda r: (r[1], r[0]))
    return [Window(i, *r) for i, r in enumerate(rects)]


def remap_cameras(cameras: dict, old_split, new_split) -> dict:
    """The cameras' windows after a layout change, each kept at its place in
    its quadrant (see the top of this file).  A camera whose place is gone
    is let go."""
    old = {w.index: (w.quadrant, w.slot) for w in windows(1920, 1080, old_split)}
    new = {(w.quadrant, w.slot): w.index for w in windows(1920, 1080, new_split)}
    out = {}
    for idx, cam in cameras.items():
        place = old.get(int(idx))
        if place in new:
            out[new[place]] = cam
    return out


def usable(win: Window, frame_h: int, inset_px: float,
           label_strip: float) -> tuple[int, int, int, int]:
    """The part of a window the detector looks at: the border trimmed all
    round, and the label strip off the bottom.  Never smaller than 16x16."""
    inset = int(round(inset_px * frame_h / 1080.0))
    x, y = win.x + inset, win.y + inset
    w = max(16, win.w - 2 * inset)
    h = max(16, win.h - 2 * inset)
    h = max(16, int(h * (1.0 - label_strip)))
    return x, y, w, h


@dataclass
class Config:
    """What the operator sets on the page, kept between runs."""
    split: list = field(default_factory=lambda: list(DEFAULT_SPLIT))
    # window index -> PTS camera, in this layout (see remap_cameras for what
    # a layout change does to it).  A window not in it is not looked at.
    cameras: dict = field(default_factory=lambda: dict(DEFAULT_CAMERAS))
    inset_px: float = DEFAULT_INSET_PX
    label_strip: float = 0.0
    head_height: float = DEFAULT_HEAD_HEIGHT
    hold: float = 0.06
    detect_hz: float = DEFAULT_DETECT_HZ

    # ---- (de)serialising --------------------------------------------------
    def to_json(self) -> dict:
        return {
            "split": [bool(s) for s in self.split],
            "cameras": {str(k): int(v) for k, v in sorted(self.cameras.items())},
            "inset_px": self.inset_px,
            "label_strip": self.label_strip,
            "head_height": self.head_height,
            "hold": self.hold,
            "detect_hz": self.detect_hz,
        }

    def update(self, d: dict) -> None:
        """Take what a page or a file says — all of it, or (ValueError) none
        of it.  A camera given to a second window leaves the first: one
        camera, one window."""
        trial = copy.deepcopy(self)
        trial._apply(d)
        self.__dict__.update(trial.__dict__)

    def _apply(self, d: dict) -> None:
        if not isinstance(d, dict):
            raise ValueError("settings must be an object")
        if "split" in d:
            s = d["split"]
            if not (isinstance(s, list) and len(s) == 4):
                raise ValueError("split must list four quadrants")
            new_split = [bool(v) for v in s]
            if "cameras" not in d:            # cameras given with it are already placed
                self.cameras = remap_cameras(self.cameras, self.split, new_split)
            self.split = new_split
        if "cameras" in d:
            c = d["cameras"]
            if not isinstance(c, dict):
                raise ValueError("cameras must map windows to cameras")
            cams: dict[int, int] = {}
            for k, v in c.items():
                try:
                    win, cam = int(k), int(v)
                except (TypeError, ValueError):
                    raise ValueError(f"window {k!r}: camera {v!r} is not a number")
                if win < 0 or win > 15:
                    raise ValueError(f"no window {win} in any layout")
                if not 1 <= cam <= MAX_CAMERAS:
                    raise ValueError(f"no camera {cam}")
                for w_old, c_old in list(cams.items()):
                    if c_old == cam:
                        del cams[w_old]
                cams[win] = cam
            self.cameras = cams
        for key, lo, hi in (("inset_px", 0.0, 40.0), ("label_strip", 0.0, 0.4),
                            ("head_height", 0.1, 0.9), ("hold", 0.0, 0.2),
                            ("detect_hz", 1.0, 30.0)):
            if key in d:
                try:
                    v = float(d[key])
                except (TypeError, ValueError):
                    v = math.nan
                if not math.isfinite(v):
                    raise ValueError(f"{key} must be a number")
                setattr(self, key, min(hi, max(lo, v)))

    @classmethod
    def load(cls, path: Path) -> "Config":
        cfg = cls()
        try:
            cfg.update(json.loads(Path(path).read_text()))
        except FileNotFoundError:
            pass
        except Exception as exc:          # a damaged file must not stop the tracker
            log.warning("Ignoring %s (%s) — using the defaults", path, exc)
            cfg = cls()
        return cfg

    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_json(), indent=2))
        tmp.replace(path)

    # ---- geometry ---------------------------------------------------------
    def camera_windows(self, frame_w: int, frame_h: int) -> list[tuple[int, Window, tuple]]:
        """(camera, window, usable rect) for every camera whose window this
        layout has, by camera number."""
        wins = windows(frame_w, frame_h, self.split)
        out = []
        for idx, cam in self.cameras.items():
            if 0 <= idx < len(wins):
                w = wins[idx]
                out.append((cam, w, usable(w, frame_h, self.inset_px, self.label_strip)))
        out.sort(key=lambda t: t[0])
        return out


def default_config_path(demo: bool = False) -> Path:
    """Next to the PC app's own files: ~/Documents/PTS (name_store.NAMES_DIR).
    The demo keeps its own, so trying it never changes the real layout."""
    return Path.home() / "Documents" / "PTS" / ("multicam-demo.json" if demo else "multicam.json")
