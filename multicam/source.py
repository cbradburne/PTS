"""
Where the multiview comes from: a capture device, a recording, or a demo.

Every source runs in its own thread and keeps only the LATEST frame.  The
detector takes whichever frame is newest when it is ready; frames that arrive
while it is busy are dropped rather than queued, so the picture never falls
behind the room.

  DeviceSource   a capture device the Mac sees as a webcam — the multiview
                 through an SDI-to-USB box, or a converter and an HDMI stick.
                 Opened the way the PC app opens its capture card, and opened
                 again every two seconds while it is missing or unplugged.
  FileSource     a recording (QuickTime's New Movie Recording of the
                 multiview), played at its own speed, round and round.
  DemoSource     a multiview laid out like the rig's, drawn from the two
                 photos that come with the detector, panned so the people
                 move, with one input's person leaving now and then.  For
                 trying the page with no ATEM and no capture device.
"""
from __future__ import annotations

import logging
import math
import os
import threading
import time
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

log = logging.getLogger(__name__)


@dataclass
class Frame:
    image: np.ndarray      # BGR, as OpenCV gives it
    id: int                # 1, 2, 3 … per source
    t: float               # time.monotonic() when it arrived


class Source:
    """The latest frame, and a way to wait for a newer one."""

    name = "source"

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._latest: Optional[Frame] = None
        self._next_id = 1
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run_safe, name=type(self).__name__,
                                        daemon=True)
        self._fps = 0.0
        self._fps_n = 0
        self._fps_t0 = time.monotonic()
        self.error = ""        # what is wrong, in words for the page; "" when fine

    # ---- for the engine ------------------------------------------------------
    def start(self) -> "Source":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        self._thread.join(timeout=3)

    def latest(self) -> Optional[Frame]:
        with self._cond:
            return self._latest

    def wait_newer(self, after_id: int, timeout: float) -> Optional[Frame]:
        """The newest frame if it is newer than after_id, waiting up to
        timeout for one; None if none came."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while not self._stop.is_set():
                f = self._latest
                if f is not None and f.id > after_id:
                    return f
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(left)
        return None

    @property
    def fps(self) -> float:
        """Frames a second arriving, over the last second or so."""
        with self._cond:
            if time.monotonic() - self._fps_t0 > 2.5:   # nothing for a while
                return 0.0
            return self._fps

    # ---- for subclasses --------------------------------------------------------
    def _publish(self, image: np.ndarray) -> None:
        now = time.monotonic()
        with self._cond:
            self._latest = Frame(image, self._next_id, now)
            self._next_id += 1
            self._fps_n += 1
            span = now - self._fps_t0
            if span >= 1.0:
                self._fps = self._fps_n / span
                self._fps_n = 0
                self._fps_t0 = now
            self._cond.notify_all()

    def _run_safe(self) -> None:
        try:
            self._run()
        except Exception as exc:                     # say so on the page, never die silently
            log.exception("%s stopped", self.name)
            self.error = f"{self.name} stopped: {exc}"

    def _run(self) -> None:
        raise NotImplementedError


class DeviceSource(Source):
    """A capture device by its index, at 1920x1080."""

    def __init__(self, index: int, width: int = 1920, height: int = 1080) -> None:
        super().__init__()
        self.index, self.width, self.height = index, width, height
        self.name = f"capture device {index}"

    def _open(self):
        from cv.capture import _CAP_BACKEND          # the PC app's per-platform choice
        cap = cv2.VideoCapture(self.index, _CAP_BACKEND)
        if not cap.isOpened():
            cap.release()
            return None
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def _run(self) -> None:
        cap = None
        while not self._stop.is_set():
            if cap is None:
                cap = self._open()
                if cap is None:
                    self.error = (f"Can't open {self.name}. Is the capture device "
                                  "plugged in, and is the index right?")
                    self._stop.wait(2.0)
                    continue
                self.error = ""
                log.info("Opened %s", self.name)
            ok, img = cap.read()
            if not ok or img is None:
                self.error = f"{self.name} stopped sending pictures; reopening"
                log.warning(self.error)
                cap.release()
                cap = None
                self._stop.wait(1.0)
                continue
            self._publish(img)
        if cap is not None:
            cap.release()


class FileSource(Source):
    """A recording, at its own frame rate, from the start again at the end."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self.path = path
        self.name = os.path.basename(path)

    def _run(self) -> None:
        while not self._stop.is_set():
            # Opened afresh for every pass: seeking back in a QuickTime file
            # can land seconds out (the CV replay trap, 2026-09-29).
            cap = cv2.VideoCapture(self.path)
            if not cap.isOpened():
                self.error = f"Can't open the recording {self.path}"
                self._stop.wait(2.0)
                continue
            self.error = ""
            fps = cap.get(cv2.CAP_PROP_FPS)
            step = 1.0 / fps if fps and 1.0 <= fps <= 120.0 else 1.0 / 25.0
            due = time.monotonic()
            n = 0
            while not self._stop.is_set():
                ok, img = cap.read()
                if not ok or img is None:
                    break
                n += 1
                self._publish(img)
                due += step
                left = due - time.monotonic()
                if left > 0:
                    self._stop.wait(left)
                else:
                    due = time.monotonic()        # behind: carry on from now
            cap.release()
            if n == 0:
                self.error = f"The recording {self.path} has no pictures OpenCV can read"
                self._stop.wait(2.0)


# ---------------------------------------------------------------------------
# DemoSource
# ---------------------------------------------------------------------------

def _sample_images() -> list[np.ndarray]:
    """The detector's own sample photos: zidane.jpg (two people, 1280x720)
    and bus.jpg (four people, 810x1080).  Grey cards if they cannot be read."""
    out = []
    try:
        import ultralytics
        assets = os.path.join(os.path.dirname(ultralytics.__file__), "assets")
        for name in ("zidane.jpg", "bus.jpg"):
            img = cv2.imread(os.path.join(assets, name))
            if img is not None:
                out.append(img)
    except Exception as exc:
        log.warning("Demo pictures unavailable (%s)", exc)
    if not out:
        out = [np.full((720, 1280, 3), 60, np.uint8)]
    return out


# Per ATEM input 1-5: which photo, where the 16:9 crop sits (centre, as
# fractions), how much of the photo's width it takes, and how fast and how far
# it pans.  Inputs 6-8 are black.
_DEMO_SHOTS = (
    # photo, cx, cy, width share, pan period s, pan reach (share of the room left)
    (0, 0.50, 0.40, 0.85, 14.0, 0.9),    # both men, wide
    (1, 0.50, 0.45, 0.95, 11.0, 0.8),    # the bus stop
    (0, 0.50, 0.30, 0.60, 9.0, 0.9),     # closer
    (1, 0.50, 0.45, 0.80, 17.0, 0.9),    # the bus stop, closer
    (0, 0.50, 0.52, 0.95, 23.0, 0.7),    # nearly the whole photo
)
_DEMO_PROGRAM_INPUT = 1         # on air: shown in the Program window, red border
_DEMO_PREVIEW_INPUT = 2         # next: shown in the Preview window, green border
_DEMO_EMPTY_INPUT = 4           # this input's person leaves for a while …
_DEMO_EMPTY_EVERY_S = 20.0      # … every 20 s …
_DEMO_EMPTY_FOR_S = 4.0         # … for 4 s: long enough to be given up
_TALLY_RED = (40, 40, 220)      # BGR
_TALLY_GREEN = (60, 190, 60)


class DemoSource(Source):
    """A 1080p multiview laid out like the rig's (layout.DEFAULT_SPLIT):
    Preview and Program large across the top, inputs 1-8 small below, each
    labelled as the ATEM labels it, at 25 frames a second.  Like the ATEM's,
    it does not change when the page's settings do: set the page wrong and
    the windows are cut out wrong, as they would be from the real thing."""

    name = "demo pictures"

    def __init__(self) -> None:
        super().__init__()
        self._images = _sample_images()

    def _shot(self, inp: int, w: int, h: int, t: float) -> np.ndarray:
        """ATEM input `inp`'s picture, w x h, at time t."""
        if not 1 <= inp <= len(_DEMO_SHOTS):
            return np.zeros((h, w, 3), np.uint8)          # nothing on this input
        photo, cx, cy, share, period, reach = _DEMO_SHOTS[inp - 1]
        img = self._images[photo % len(self._images)]
        ih, iw = img.shape[:2]
        cw = max(16, int(iw * share))
        ch = max(16, int(cw * h / w))
        if ch > ih:                                   # tall photo: limit by height
            ch = ih
            cw = int(ch * w / h)
        room_x, room_y = iw - cw, ih - ch
        if inp == _DEMO_EMPTY_INPUT and (t % _DEMO_EMPTY_EVERY_S) < _DEMO_EMPTY_FOR_S:
            # Nobody: the top of the photo, above everyone's heads.
            crop = img[0:max(16, ch // 3), 0:cw]
            return cv2.resize(cv2.GaussianBlur(crop, (0, 0), 3), (w, h))
        x = cx * room_x + 0.5 * reach * room_x * math.sin(2 * math.pi * t / period)
        y = cy * room_y
        x0 = int(min(max(0, x), room_x))
        y0 = int(min(max(0, y), room_y))
        return cv2.resize(img[y0:y0 + ch, x0:x0 + cw], (w, h), interpolation=cv2.INTER_AREA)

    def _run(self) -> None:
        from multicam.layout import DEFAULT_SPLIT, windows
        W, H = 1920, 1080
        wins = windows(W, H, DEFAULT_SPLIT)
        step = 1.0 / 25.0
        t0 = due = time.monotonic()
        while not self._stop.is_set():
            t = time.monotonic() - t0
            frame = np.full((H, W, 3), 16, np.uint8)
            for win in wins:
                x, y, w, h = win.x, win.y, win.w, win.h
                if win.index == 0:
                    inp, label = _DEMO_PREVIEW_INPUT, "PREVIEW"
                elif win.index == 1:
                    inp, label = _DEMO_PROGRAM_INPUT, "PROGRAM"
                else:
                    inp = win.index - 1                   # windows 3-10: inputs 1-8
                    label = f"Camera {inp}"
                frame[y:y + h, x:x + w] = self._shot(inp, w, h, t)
                # The multiview's own furniture: a border — red on the input on
                # air, green on the one in preview — and a label at the bottom.
                border, thick = (70, 70, 70), 2
                if win.index >= 2 and inp == _DEMO_PROGRAM_INPUT:
                    border, thick = _TALLY_RED, 3
                elif win.index >= 2 and inp == _DEMO_PREVIEW_INPUT:
                    border, thick = _TALLY_GREEN, 3
                cv2.rectangle(frame, (x + thick // 2, y + thick // 2),
                              (x + w - 1 - thick // 2, y + h - 1 - thick // 2), border, thick)
                scale = 0.6 if win.large else 0.45
                (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, scale, 1)
                bx, by = x + (w - tw) // 2 - 8, y + h - th - 18
                cv2.rectangle(frame, (bx, by), (bx + tw + 16, by + th + 12), (20, 20, 20), -1)
                cv2.putText(frame, label, (bx + 8, by + th + 5), cv2.FONT_HERSHEY_SIMPLEX,
                            scale, (235, 235, 235), 1, cv2.LINE_AA)
            self._publish(frame)
            due += step
            left = due - time.monotonic()
            if left > 0:
                self._stop.wait(left)
            else:
                due = time.monotonic()
