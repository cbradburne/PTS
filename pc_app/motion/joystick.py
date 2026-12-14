"""
Controller input: the sticks, as four axes for the dispatcher.

Axis mapping:
  Left stick  X  →  Slider  (left/right)
  Left stick  Y  →  Zoom    (up=zoom in, down=zoom out)
  Right stick X  →  Pan     (left/right)
  Right stick Y  →  Tilt    (up/down)

Outputs normalised float values in [-1.0, 1.0] per axis.
A deadzone is applied to prevent drift.

The controller itself is read in a process of its own, motion/pad_reader.py.
Reading it here, on the Qt main thread, froze the whole app for five seconds
when a controller connected, and a thread would not have helped: pad_reader.py
says why.  A thread here listens to that process, and poll(), which the
dispatcher's QTimer calls at 20 Hz, takes the latest reading and applies the
deadzone and smoothing exactly as before.

A reading older than STALE_S counts as a centred stick.  If the reader stalls
with the stick held over, the mount stops rather than carrying on at the last
speed.
"""
from __future__ import annotations

import dataclasses
import logging
import math
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

DEFAULT_DEADZONE  = 0.08
# EMA coefficient for axis smoothing.  Higher = more responsive, less filtering.
# 0.6 at 20 Hz → ~83 ms time constant — removes ADC noise without dulling feel.
_SMOOTH_ALPHA     = 0.6

STALE_S      = 0.5    # no reading for this long: the sticks count as centred
RETRY_S      = 5.0    # the reader stopped: start another after this long,
RETRY_SLOW_S = 60.0   # or after this long if it stopped within _STARTUP_S
_STARTUP_S   = 10.0   # (a reader that cannot start would otherwise loop)

READER = Path(__file__).resolve().with_name("pad_reader.py")


@dataclass
class JoystickAxes:
    """Normalised axis values in [-1.0, 1.0]. Zero = centred/no input."""
    pan:    float = 0.0
    tilt:   float = 0.0
    slider: float = 0.0
    zoom:   float = 0.0

    def is_zero(self) -> bool:
        return self.pan == 0.0 and self.tilt == 0.0 \
               and self.slider == 0.0 and self.zoom == 0.0

    def to_int(self, scale: int = 1000) -> tuple[int, int, int, int]:
        """Scale to integers for protocol encoding."""
        return (
            int(self.pan    * scale),
            int(self.tilt   * scale),
            int(self.slider * scale),
            int(self.zoom   * scale),
        )


def circ_to_sq(x: int, y: int) -> tuple[int, int]:
    """
    Circular-to-square mapping for a joystick axis pair.

    A physical (or virtual) stick constrained to a circle reports
    x = y = 0.707 at 45° full deflection.  This remaps so that at full
    deflection in any direction the largest component reaches ±scale, and
    both components hit ±scale simultaneously at exactly 45°.

    Magnitude is preserved: half-deflection at any angle gives half speed.
    Zero inputs are returned unchanged.
    """
    if x == 0 and y == 0:
        return x, y
    mag   = math.hypot(x, y)
    max_c = max(abs(x), abs(y))
    return round(x / max_c * mag), round(y / max_c * mag)


@dataclass(frozen=True)
class _Reading:
    """What the reader process last said.  The listening thread replaces it
    whole and never changes one in place, so the main thread always sees a
    consistent reading without taking a lock."""
    open: bool = False
    gen:  int = 0                        # +1 for every controller opened
    raw:  tuple = (0.0, 0.0, 0.0, 0.0)   # left X, left Y, right X, right Y
    t:    float = 0.0                    # time.monotonic() last heard from


class _Reader:
    """The reader process, and the thread that listens to it."""

    def __init__(self, argv: list[str]):
        self.argv = argv
        self.reading = _Reading()
        self.proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._retry_at = 0.0
        self._closed = False

    def ensure_running(self) -> None:
        """Start a reader unless one is running or a retry is not yet due.
        Cheap and never waits: the process is started from the new thread."""
        if self._closed or (self._thread is not None and self._thread.is_alive()):
            return
        if time.monotonic() < self._retry_at:
            return
        self._thread = threading.Thread(target=self._run, name="pad-reader",
                                        daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._closed = True
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def _run(self) -> None:
        started = time.monotonic()
        try:
            proc = subprocess.Popen(
                self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env={**os.environ, "PYTHONIOENCODING": "utf-8",
                     "PYTHONUNBUFFERED": "1"},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            self._retry_at = time.monotonic() + RETRY_SLOW_S
            log.warning("Controller reader would not start (%s) — trying again "
                        "in %.0f s", e, RETRY_SLOW_S)
            return
        self.proc = proc
        try:
            for raw in proc.stdout:
                self._line(raw.decode("utf-8", "replace").rstrip())
        except Exception:
            log.exception("Controller reader: reading its output failed")
        finally:
            self.reading = dataclasses.replace(self.reading, open=False)
            if proc.poll() is None:
                proc.kill()
            code = proc.wait()
            for pipe in (proc.stdin, proc.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass
            quick = time.monotonic() - started < _STARTUP_S
            delay = RETRY_SLOW_S if quick else RETRY_S
            self._retry_at = time.monotonic() + delay
            if not self._closed:
                log.warning("Controller reader stopped (exit code %s) — starting "
                            "it again in %.0f s", code, delay)

    def _line(self, line: str) -> None:
        kind, _, rest = line.partition(" ")
        r = self.reading
        if kind == "AXES":
            try:
                raw = tuple(float(v) for v in rest.split())
            except ValueError:
                raw = ()
            if r.open and len(raw) == 4:
                self.reading = dataclasses.replace(r, raw=raw, t=time.monotonic())
                return
        elif kind == "OPEN":
            took, _, name = rest.partition(" ")
            self.reading = _Reading(open=True, gen=r.gen + 1, t=time.monotonic())
            log.info("Joystick: %s (opened in %s s)", name, took)
            return
        elif kind == "GONE":
            self.reading = dataclasses.replace(r, open=False)
            log.warning("Joystick disconnected")
            return
        elif kind == "NONE":
            log.warning("No joystick detected — will keep checking quietly")
            return
        elif kind == "NOTREADY":
            log.warning("Joystick present but not ready (%s) — retrying", rest)
            return
        elif kind == "SLOW":
            secs, _, what = rest.partition(" ")
            log.info("Controller reader busy for %s s (SDL %s) — the app "
                     "carried on", secs, what)
            return
        if line:
            log.warning("Controller reader: %s", line)


class JoystickHandler:
    """
    The sticks, for the dispatcher.

    init() starts the reader process if it is not running (it never waits for
    it), and poll() takes its latest reading.  Read .axes for the values.
    """

    def __init__(self, deadzone: float = DEFAULT_DEADZONE,
                 reader: Optional[list[str]] = None):
        self._deadzone = deadzone
        self.axes      = JoystickAxes()
        self._smoothed = JoystickAxes()   # EMA state
        self._reader   = _Reader(reader or [sys.executable, str(READER)])
        self._gen      = 0                # the controller being read; 0 = none
        self._stale_t: Optional[float] = None   # last reading before a stall
        self._warned_start = False

    def init(self) -> bool:
        """Start the reader if need be.  True once a controller is open.

        MUST NOT RAISE. This is the retry path while nothing is plugged in, and
        it runs every tick from CommandDispatcher._tick — a QTimer slot. PyQt6
        turns an unhandled exception in a slot into qFatal(), so anything that
        escapes here does not log a warning, it aborts the process.

        That is exactly what plugging a controller into a running app used to
        do: the app died the moment the DualSense was connected, and started
        fine once it was already there.
        """
        try:
            self._reader.ensure_running()
        except Exception as e:   # a thread that would not start
            if not self._warned_start:
                self._warned_start = True
                log.warning("Controller reader not started: %s", e)
        r = self._reader.reading
        if self._gen == 0 and r.open:
            self._gen = r.gen
            self._smoothed = JoystickAxes()
            self.axes = JoystickAxes()
            self._stale_t = None
        return self.connected

    def poll(self) -> bool:
        """
        Take the latest reading and update self.axes.
        Returns True if axes changed since last poll.
        """
        if not self.connected:
            self.init()
            return False

        r = self._reader.reading
        if not r.open or r.gen != self._gen:
            # Gone, or the reader stopped, or another controller arrived between
            # two ticks.  One zeroed reading, returned as a change, so the
            # dispatcher sends its stop on this tick; then init() looks again.
            # `connected` only ever changes here and in init(), on this thread:
            # had the listening thread cleared it, the dispatcher would have
            # skipped this tick and never sent the stop.
            self._gen = 0
            self._stale_t = None
            self._smoothed = JoystickAxes()
            self.axes = JoystickAxes()
            return True

        if time.monotonic() - r.t > STALE_S:
            # The reader is alive but has gone quiet: SDL busy, most likely
            # with a controller arriving.  Where the stick is now is unknown,
            # so it counts as centred and the mount stops rather than carrying
            # on at the last speed.  Straight to zero, not through the
            # smoothing, which would take another 0.4 s to get there.
            if self._stale_t is None:
                self._stale_t = r.t
                log.warning("Controller readings stopped — the sticks count as "
                            "centred until they come back")
            changed = self.axes.to_int(1000) != (0, 0, 0, 0)
            self._smoothed = JoystickAxes()
            self.axes = JoystickAxes()
            return changed
        if self._stale_t is not None:
            log.info("Controller readings back after %.1f s", r.t - self._stale_t)
            self._stale_t = None

        raw_lx, raw_ly, raw_rx, raw_ry = r.raw
        raw = JoystickAxes(
            pan    =  self._apply_deadzone(raw_rx),
            tilt   = -self._apply_deadzone(raw_ry),  # invert Y: up = positive
            slider =  self._apply_deadzone(raw_lx),
            zoom   = -self._apply_deadzone(raw_ly),  # invert Y: up = zoom in
        )

        # EMA smoothing — dampens ADC noise that would otherwise cause
        # micro speed-variations on the mount (judder).
        a = _SMOOTH_ALPHA
        b = 1.0 - a
        self._smoothed = JoystickAxes(
            pan    = a * raw.pan    + b * self._smoothed.pan,
            tilt   = a * raw.tilt   + b * self._smoothed.tilt,
            slider = a * raw.slider + b * self._smoothed.slider,
            zoom   = a * raw.zoom   + b * self._smoothed.zoom,
        )

        # Compare at integer resolution: sub-LSB float noise never triggers
        # a 'changed' event, so no redundant overrideSpeed() calls are sent.
        old_int = self.axes.to_int(1000)
        new_int = self._smoothed.to_int(1000)
        changed = old_int != new_int

        self.axes = self._smoothed
        return changed

    @property
    def connected(self) -> bool:
        return self._gen != 0

    def close(self) -> None:
        """Stop the reader now.  (It also stops by itself when the app exits.)"""
        self._reader.close()

    def _apply_deadzone(self, value: float) -> float:
        if abs(value) < self._deadzone:
            return 0.0
        # Rescale so motion starts from 0 just outside the deadzone
        sign = 1.0 if value > 0 else -1.0
        return sign * (abs(value) - self._deadzone) / (1.0 - self._deadzone)
