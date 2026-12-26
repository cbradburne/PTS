"""How fast CV Track turns the head: the speed law, and what the lens has to do with it.

The speed is in proportion to how far the followed person's head is from the target: `speed`
degrees a second for half the picture's width, nothing at the target.  That one number is the
CV window's Speed slider.

What it should be depends on the shot, because the picture is measured in pixels and the mount
turns in degrees.  Zoomed right out, half the picture is 36 degrees; zoomed in, or in the 1080
crop, 6.  Until 2026-12-26 the law did not know, and assumed a tight shot always: at 12 mm
somebody at the edge of the picture was followed at 4.7 deg/s by a mount that can do 30, and
walked out of it ("way too slow", the operator).  Now it is FOLLOW_RATE deg/s for every degree
the head is off, and the lens says how many degrees that is: a Blackmagic camera reports its
focal length and its recording format, the crop included.  For a camera that reports neither
the operator sets the speed, which says the same thing the other way round: how wide the
picture is.

Pure: no Qt, no OpenCV.  docs/multicam/law.js is a copy of it for the browser, and
tools/test_multicam_drive.py runs the two against each other.  tools/test_cv_pace.py runs it
against a simulated mount and people walking.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

# ---- what the camera shows --------------------------------------------------------------

# The sensors: pixels across and down, and millimetres across.  The Pocket 4K's, and for a
# format too wide to be one of its own, the 6K bodies'.
SENSORS = ((4096, 2160, 18.96), (6144, 3456, 23.10))


def picture_mm(width: int, height: int, windowed: bool) -> float:
    """How many millimetres of the sensor's width a recording format shows.

    Windowed, as the camera calls it, is a crop: as many of the sensor's pixels as the picture
    has, so 1920 across shows half of what 3840 does with the same lens.  Not windowed, the
    whole sensor is scaled down, as much of it as the picture's shape takes in."""
    across, down, mm = SENSORS[0] if width <= SENSORS[0][0] else SENSORS[1]
    pixels = width if windowed else min(across, down * width / height)
    return pixels * mm / across


def half_view(focal_mm, fmt=None) -> float | None:
    """Degrees from the middle of the picture to its side, or None if the lens is not known.

    fmt: (width, height, windowed) as the camera reports it; None, not known yet: the widest
    16:9 picture there is."""
    if not focal_mm or focal_mm <= 0:
        return None
    width, height, windowed = fmt if fmt and fmt[0] > 0 and fmt[1] > 0 else (3840, 2160, False)
    return math.degrees(math.atan(picture_mm(width, height, windowed) / 2.0 / focal_mm))


def format_name(fmt) -> str:
    """A recording format as people say it, a crop named where it makes the shot closer."""
    if not fmt or fmt[0] <= 0 or fmt[1] <= 0:
        return ""
    width, height, windowed = fmt
    if (width, height) == (3840, 2160):
        return "UHD"
    if (width, height) == (1920, 1080):
        return "1080 crop" if windowed else "1080"
    return f"{width}x{height}"


# ---- the speed --------------------------------------------------------------------------

# deg/s for every degree the head is off the target.  Simulated with the mount's own ramps and
# a picture 0.15 to 0.35 s late (capture, detection, radio): more swings past on a tight shot,
# less leaves a walking person nearer the edge.  A lens figure 40 % out either way is still
# steady.
FOLLOW_RATE   = 2.0
# The Speed slider: deg/s for half the picture's width.
SPEED_MIN     = 1.0
SPEED_MAX     = 100.0
# ... for a camera that does not say what its lens is, until the operator sets it: right for a
# picture 20 degrees wide, about 50 mm in UHD.
SPEED_BY_HAND = 20.0


def clamp_speed(speed: float) -> float:
    return min(SPEED_MAX, max(SPEED_MIN, speed))


@dataclass
class FollowSpeed:
    """One camera's Speed: what its lens makes it, and what the operator made of that.

    half: degrees from the middle of the picture to its side, as the lens gives it, or None.
    With a lens the speed goes with the zoom, `trim` times what the lens alone would give: the
    operator's own hand on the slider, kept through every zoom.  Without one it is `by_hand`."""
    half: float | None = None
    by_hand: float = SPEED_BY_HAND
    trim: float = 1.0
    shot: str = ""             # the lens and the format in words, or ""

    def see(self, focal_mm, fmt=None) -> None:
        """What the camera says of its lens and of its picture; nothing: None."""
        self.half = half_view(focal_mm, fmt)
        words = [f"{focal_mm} mm", format_name(fmt)] if self.half is not None else []
        self.shot = ", ".join(w for w in words if w)

    @property
    def automatic(self) -> bool:
        """The lens alone sets the speed."""
        return self.half is not None and self.trim == 1.0

    @property
    def why(self) -> str:
        """What the speed goes by, in words."""
        if self.half is None:
            return "set by hand"
        return self.shot if self.automatic else f"{self.shot}, x{self.trim:.2f} by hand"

    @property
    def speed(self) -> float:
        if self.half is None:
            return clamp_speed(self.by_hand)
        return clamp_speed(self.trim * FOLLOW_RATE * self.half)

    @property
    def view(self) -> float:
        """Degrees from the middle of the picture to its side, for the braking.  Without a
        lens, what the speed set by hand says about it."""
        return self.half if self.half is not None else clamp_speed(self.by_hand) / FOLLOW_RATE

    def set(self, speed: float) -> None:
        """The operator moved the slider."""
        if self.half is None:
            self.by_hand = clamp_speed(speed)
        else:
            self.trim = clamp_speed(speed) / (FOLLOW_RATE * self.half)


# ---- the law ----------------------------------------------------------------------------

MAX_JOG_VALUE     = 1000
# Nothing is asked for an error this small (a fraction of the picture's width, 5 px at 1280): a
# few pixels of pose jitter are not a move.  Beyond it the speed is counted from here.
DEADBAND_FRACTION = 0.004
# Never ask for a speed the mount could not stop from within the error left, at its own
# acceleration, allowing this much for the picture being late.
BRAKE_DELAY_S     = 0.2
# Fresh positions of the head at least this often, or the speed comes down in proportion: at
# four a second the full speed would swing past, because the mount turns on for a quarter of a
# second before it hears that it has arrived.
FULL_SPEED_GAP_S  = 0.125
# The Teensy's joystick curve (MountMotion.cpp JOG_EXPO_STRENGTH), undone here so that the
# mount makes the speed asked for.  tools/test_cv_pace.py reads the firmware's value and fails
# if the two part.
JOG_EXPO_STRENGTH = 0.7


def fastest(presets) -> tuple[int, float, float]:
    """The mount's fastest pan/tilt speed, of its four (deg/s, deg/s^2): its number, top speed
    and acceleration.  CV Track always uses this one: how fast to go is what the law works
    out, and a dial left on the slowest would let anybody walk out of the picture."""
    n = max(range(len(presets)), key=lambda i: (presets[i][0], presets[i][1], i))
    return n + 1, float(presets[n][0]), float(presets[n][1])


def _cbrt(v: float) -> float:
    return math.copysign(abs(v) ** (1.0 / 3.0), v)


def jog_expo(x: float) -> float:
    """The Teensy's joystick curve: a jog's share of full stick (0-1) to the
    share of the preset's top speed it runs at."""
    return (1.0 - JOG_EXPO_STRENGTH) * x + JOG_EXPO_STRENGTH * x ** 3


def jog_for_speed(s: float) -> float:
    """The share of full stick the Teensy turns into speed share s (0-1)."""
    if s <= 0.0:
        return 0.0
    if s >= 1.0:
        return 1.0
    a, b = JOG_EXPO_STRENGTH, 1.0 - JOG_EXPO_STRENGTH
    if a <= 0.0:
        return s
    # a x^3 + b x = s has one real root (the curve only rises): Cardano.
    p, q = b / a, -s / a
    r = math.sqrt((q / 2.0) ** 2 + (p / 3.0) ** 3)
    return _cbrt(-q / 2.0 + r) + _cbrt(-q / 2.0 - r)


def axis_speed(err_px: float, frame_w: int, speed: float, view: float,
               vmax: float, accel: float, gap: float = 0.0) -> float:
    """deg/s for one axis whose head is err_px off the target, in a picture frame_w pixels
    wide: `speed` for half the picture, no more than the mount can stop from or do (vmax
    deg/s, accel deg/s^2).

    view: degrees from the middle of the picture to its side.  gap: seconds between fresh
    positions of the head.

    Both axes are measured against the picture's WIDTH: pixels are square, so a pixel of tilt
    is as many degrees as a pixel of pan."""
    share = (abs(err_px) - DEADBAND_FRACTION * frame_w) / (frame_w / 2.0)
    if share <= 0.0 or vmax <= 0.0:
        return 0.0
    v = speed * share
    if gap > FULL_SPEED_GAP_S:
        v *= FULL_SPEED_GAP_S / gap
    if accel > 0.0:
        ad = accel * BRAKE_DELAY_S
        v = min(v, math.sqrt(2.0 * accel * share * view + ad * ad) - ad)
    return math.copysign(min(v, vmax), err_px)


def jog_at(v: float, vmax: float) -> int:
    """The jog that runs an axis at v deg/s, at a preset whose top speed is vmax."""
    if vmax <= 0.0:
        return 0
    return int(math.copysign(round(MAX_JOG_VALUE * jog_for_speed(abs(v) / vmax)), v))


# ---- what the mount is doing ------------------------------------------------------------

# Slower than this, deg/s, it is as good as standing.
AT_REST_DPS = 0.1
# A head that has turned this far, pan and tilt in degrees, since the person was last at the
# target is not the one in the picture: another camera's was chosen.  Right round is where the
# cables start to wind; nobody walks over a camera's head.
TOO_FAR     = (360.0, 120.0)


class Ramp:
    """What one axis of the mount is doing, going by the speeds it was asked for: it changes
    speed at its own acceleration, and nobody says so, so this works it out.

    It is for stopping.  A jog of nothing stops the motors dead, whatever their speed: at the
    speeds a wide shot needs, a jolt in the picture.  So CV Track brings an axis to rest with
    the smallest jog there is (1: a hundredth of a degree a second), which the mount slows down
    to at its acceleration, and sends nothing only then."""

    def __init__(self) -> None:
        self._v = self._want = self._accel = self._t = 0.0
        self.turned = 0.0          # degrees, since somebody last set it to 0: see TOO_FAR

    def at(self, now: float) -> float:
        """deg/s at the moment."""
        dt, was = max(0.0, now - self._t), self._v
        self._t = now
        most = self._accel * dt
        self._v += min(most, max(-most, self._want - was))
        self.turned += (was + self._v) / 2.0 * dt
        return self._v

    def ask(self, v: float, accel: float, now: float) -> None:
        """It has been sent a jog for v deg/s, to be reached at accel."""
        self.at(now)
        self._want, self._accel = v, accel
        if accel <= 0.0:
            self._v = v

    def stopped(self) -> None:
        """It was stopped dead: by a jog of nothing, or an E-STOP."""
        self._v = self._want = 0.0

    def resting_jog(self, now: float) -> int:
        """The jog that brings it to rest: 0 once it is."""
        v = self.at(now)
        return 0 if abs(v) < AT_REST_DPS else int(math.copysign(1, v))


class Pace:
    """How often fresh positions of the head come: the seconds from one to the next, evened
    out so that a single late one does not jolt the speed."""

    def __init__(self) -> None:
        self.gap = 0.0
        self._last: float | None = None

    def fresh(self, now: float) -> float:
        if self._last is not None:
            self.gap += 0.3 * (min(0.5, now - self._last) - self.gap)
        self._last = now
        return self.gap
