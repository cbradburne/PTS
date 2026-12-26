"""CV Track keeps a person in the picture, whatever the zoom, and stops gently on them.

2026-12-26, the operator: "While it seems to be working it's way too slow ... the
tracking should never let a subject leave the screen and the speed should be
proportionate to the distance of the subject's head from the target position."

The speed was in proportion, but counted in pixels.  The mount turns in degrees,
and how many of them a pixel is depends on the lens, which the law did not know:
it assumed a tight shot always.  Zoomed out, somebody at the edge of the picture
was followed at 4.7 deg/s by a mount that can do 30, and walked out of it.  Now
the lens and the recording format say how wide the picture is (cv/follow_law.py),
and one Speed slider shows what they make of it.

(2026-10-01, the operator's first test of the loop: "the last bit" took seconds.
error^1.5, put through the joystick's own curve, died away near the target.
Hence proportional, and the curve undone: sections 1 and 4.)

WHAT THIS TEST IS PROTECTING.

  the curve undone       the PC's copy of the Teensy's joystick curve is the
                         firmware's (MountMotion.cpp), and its inverse is exact
  the picture in degrees what a lens shows of the Pocket 4K's sensor, in UHD, in
                         1080 made of the whole sensor, and in the 1080 crop,
                         which is twice as close; nothing known: no guess
  the Speed              the lens sets it; the operator's hand on the slider
                         stays through every zoom; without a lens it is what
                         they set; never out of the slider's range
  the speed asked for    in proportion to the distance, in degrees the same at
                         every zoom, the same for a pixel of tilt as for a pixel
                         of pan; nothing inside the deadband; never more than the
                         mount can stop from; less when positions come slowly
  the mount's fastest    named in every jog, whatever its dial says: the slowest
                         is one degree a second
  they stay in           simulated, the mount's own ramps and a late picture:
                         people walking stay in the picture from 12 mm to 40, in
                         the crop too, where the old law loses them
  no sailing past        somebody else picked at the far side of the picture: not
                         far past them, and at rest there; a lens figure wrong
                         either way, or positions coming slowly: still steady
  gently                 the mount is never stopped dead while it turns
  the hold box           a subject moving about inside the box around the target
                         does not move the mount; leaving it does, and the mount
                         brings them back to the middle, each axis for itself; a
                         still subject with pose jitter: no moves; a new pick is
                         centred at once
  the CV window          one Speed slider, moved by what the camera says of its
                         lens and its format, by the hand, and back by Auto; each
                         camera its own; set by hand without a lens, kept for
                         next time; not by the mouse wheel, and not pulled from
                         under a finger; the mount's own speeds handed to the loop
  the approach, logged   the CV TIMING line's distance from the target is to the
                         target the operator set; crossing it counts overshoots,
                         not pose jitter; the Speed and the lens are in it
  joystick untouched     only CV's jogs are reshaped: the joystick's dispatcher
                         still sends its stick as it always did

Run directly, or via tools/run_tests.sh with the rest.
"""
import json
import logging
import math
import os
import pathlib
import random
import re
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

import numpy as np                                              # noqa: E402
from PyQt6.QtCore import QObject, QPoint, QPointF, Qt, pyqtSignal  # noqa: E402
from PyQt6.QtGui import QPixmap, QWheelEvent                    # noqa: E402
from PyQt6.QtWidgets import QApplication, QSlider               # noqa: E402

app = QApplication.instance() or QApplication([])

import cv.capture                                               # noqa: E402
import cv.follow_law as law                                     # noqa: E402
import cv.tracking_loop as tl                                   # noqa: E402
from comms.mount_manager import MountState_                     # noqa: E402
from comms.protocol import decode_cam_status                    # noqa: E402
from config import mount_config                                 # noqa: E402

FRAME_W, FRAME_H = 1280, 720
UHD, CROP, WHOLE = (3840, 2160, True), (1920, 1080, True), (1920, 1080, False)

# ---- 1. the joystick curve, as the Teensy has it, undone exactly -------------------
print("1. the Teensy's joystick curve:")
fw = (REPO / "firmware/teensy41_mount/MountMotion.cpp").read_text()
m = re.search(r"JOG_EXPO_STRENGTH\s*=\s*([\d.]+)f?\s*;", fw)
assert m, "JOG_EXPO_STRENGTH not found in MountMotion.cpp"
assert abs(float(m.group(1)) - law.JOG_EXPO_STRENGTH) < 1e-9, \
    f"the Teensy's joystick curve is {m.group(1)}, the PC undoes {law.JOG_EXPO_STRENGTH}: " \
    "CV would ask for one speed and get another"
body = re.search(r"jogExpo\(float x\)\s*\{(.*?)\n\}", fw, re.S)
assert body and re.search(r"\(1\.0f\s*-\s*JOG_EXPO_STRENGTH\)\s*\*\s*x", body.group(1)) and \
    re.search(r"JOG_EXPO_STRENGTH\s*\*\s*x\s*\*\s*x\s*\*\s*x", body.group(1)), \
    "jogExpo is no longer (1-k)x + kx^3: the PC's inverse undoes a curve the Teensy no longer has"
for s in [i / 200 for i in range(201)]:
    x = law.jog_for_speed(s)
    assert 0.0 <= x <= 1.0 and abs(law.jog_expo(x) - s) < 1e-9, (s, x, law.jog_expo(x))
print(f"   {law.JOG_EXPO_STRENGTH} in the firmware and here; the inverse exact over 0-1   OK")

# ---- 2. how many degrees the picture is -------------------------------------------
# Blackmagic's figures for the Pocket 4K: 4096 x 2160 pixels on 18.96 x 10 mm.
print("\n2. the picture in degrees:")


def half(mm_shown, focal):
    return math.degrees(math.atan(mm_shown / 2 / focal))


for focal, fmt, mm_shown, what in (
        (12, UHD, 17.775, "UHD"), (25, UHD, 17.775, "UHD"), (40, UHD, 17.775, "UHD"),
        (25, WHOLE, 17.775, "1080 made of the whole sensor, which is no closer than UHD"),
        (25, CROP, 8.8875, "the 1080 crop, half of what UHD shows"),
        (25, (4096, 2160, True), 18.96, "the sensor's own 4K"),
        (25, (1920, 816, False), 18.96, "a letterbox shape, the whole width"),
        (25, (6144, 3456, True), 23.10, "a 6K body"),
        (25, None, 17.775, "a format not heard yet, taken as UHD"),
        (25, (0, 0, False), 17.775, "a format of nothing, taken as UHD")):
    got = law.half_view(focal, fmt)
    assert abs(got - half(mm_shown, focal)) < 0.02, \
        f"{focal} mm, {what}: {got:.2f} degrees from the middle to the side, not " \
        f"{half(mm_shown, focal):.2f}"
for focal in (None, 0, -1):
    assert law.half_view(focal, UHD) is None, f"a lens of {focal} mm was taken for one"
assert abs(law.half_view(40, CROP) / law.half_view(40, UHD) - 0.5) < 0.02, \
    "the 1080 crop does not count as twice as close"
assert [law.format_name(f) for f in (UHD, CROP, WHOLE, (4096, 2160, True), None, (0, 0, False))] == \
    ["UHD", "1080 crop", "1080", "4096x2160", "", ""], "a format is named wrong"

# ... and the camera's own words for it: a recording format as the log of 2026-12-25 has it
# (3840 x 2160, 50 a second, flags 16), and the same in 1080.
def rec_format(fps, w, h, flags):
    return bytes([0xFF, 13 + 1, 0, 0, 1, 9, 2, 2]) + b"".join(
        int(v).to_bytes(2, "little") for v in (fps, 0, w, h, flags))


assert decode_cam_status(rec_format(50, 3840, 2160, 16)) == \
    {"rec_format": (3840, 2160, 50), "windowed": True}, decode_cam_status(rec_format(50, 3840, 2160, 16))
assert decode_cam_status(rec_format(50, 1920, 1080, 0)) == \
    {"rec_format": (1920, 1080, 50), "windowed": False}, "1080 of the whole sensor read as a crop"
assert "windowed" not in decode_cam_status(rec_format(50, 1920, 1080, 0)[:-2]), \
    "a report without its flags says it is not a crop, which nobody knows"
print("   UHD, 1080 of the whole sensor, the 1080 crop at half, a 6K body; no lens: no guess   OK")

# ---- 3. the Speed --------------------------------------------------------------------
print("\n3. the Speed:")
f = law.FollowSpeed()
assert f.speed == law.SPEED_BY_HAND and f.why == "set by hand" and not f.automatic, (f.speed, f.why)
f.see(25, UHD)
wide = f.speed
assert abs(wide - law.FOLLOW_RATE * half(17.775, 25)) < 0.1 and f.automatic and f.why == "25 mm, UHD", \
    (f.speed, f.why)
f.see(25, CROP)
assert abs(f.speed / wide - 0.5) < 0.04 and f.why == "25 mm, 1080 crop", \
    f"the crop made the speed {f.speed:.1f} of {wide:.1f}: {f.why}"
f.see(12, UHD)
assert f.speed > 1.8 * wide, f"zoomed out from 25 mm to 12 the speed went {wide:.0f} -> {f.speed:.0f}"
# The operator's hand on it: a third more, and a third more through every zoom.
f.set(f.speed * 1.3)
assert not f.automatic and abs(f.trim - 1.3) < 1e-9 and f.why == "12 mm, UHD, x1.30 by hand", (f.trim, f.why)
f.see(25, UHD)
assert abs(f.speed - 1.3 * wide) < 1e-6, f"zoomed in, the operator's third more is {f.speed / wide:.2f}"
f.trim = 1.0
assert f.automatic and abs(f.speed - wide) < 1e-9, "back to the lens, and not where the lens puts it"
# So wide a lens that it would go off the slider: a hand's number is still the one it gets.
f.see(7, UHD)
f.set(90)
assert abs(f.speed - 90) < 1e-9, f"at 7 mm the slider was put on 90 and sprang to {f.speed:.1f}"
f.trim = 1.0
# The lens gone silent for good (another put on that says nothing): the hand's own number.
f.see(None, UHD)
assert f.speed == law.SPEED_BY_HAND and f.why == "set by hand", (f.speed, f.why)
f.set(33)
assert f.speed == 33 and f.trim == 1.0, "set by hand without a lens, it went into the lens's share"
for focal, by_hand, trim in ((7, 20, 3.0), (300, 20, 0.05), (None, 1e6, 1.0), (None, 0, 1.0)):
    g = law.FollowSpeed(by_hand=by_hand, trim=trim)
    g.see(focal, UHD)
    assert law.SPEED_MIN <= g.speed <= law.SPEED_MAX, f"{focal} mm x{trim}: Speed {g.speed}, off the slider"
print(f"   {wide:.0f} at 25 mm UHD, half in the 1080 crop; the hand's share kept through a zoom;\n"
      "   without a lens what was set; always on the slider   OK")

# ---- 4. the speed asked for ------------------------------------------------------------
print("\n4. the speed asked for:")
dead = law.DEADBAND_FRACTION * FRAME_W


def asked(err, focal, fmt=UHD, vmax=30.0, accel=15.0, gap=0.0, trim=1.0):
    g = law.FollowSpeed(trim=trim)
    g.see(focal, fmt)
    return law.axis_speed(err, FRAME_W, g.speed, g.view, vmax, accel, gap)


assert asked(dead - 0.5, 25) == 0 == asked(-(dead - 0.5), 25), "a speed inside the deadband"
for focal, fmt in ((12, UHD), (25, UHD), (40, UHD), (40, CROP)):
    per_px = law.half_view(focal, fmt) / (FRAME_W / 2)
    for err in (20, 40, 80, 160):
        want = law.FOLLOW_RATE * (err - dead) * per_px
        got = asked(err, focal, fmt, accel=0.0)
        assert abs(got - min(30.0, want)) < 1e-6, \
            f"{focal} mm, {err} px off is {err * per_px:.1f} degrees: {got:.2f} deg/s asked, not " \
            f"{want:.2f}: not in proportion to the distance"
        assert asked(-err, focal, fmt, accel=0.0) == -got, "not symmetric"
assert asked(600, 12, accel=0.0) == 30.0 and asked(600, 12, vmax=10, accel=0.0) == 10.0, \
    "faster than the mount can"
# Never more than the mount can stop from in the distance left, at its own acceleration; and
# never less than that, the distance or the mount allows.
for focal, fmt in ((12, UHD), (25, UHD), (40, UHD), (40, CROP)):
    for err in range(10, 640, 10):
        v, left = asked(err, focal, fmt), (err - dead) * law.half_view(focal, fmt) / (FRAME_W / 2)
        stops_in = v * law.BRAKE_DELAY_S + v * v / (2 * 15.0)
        what = f"{focal} mm {law.format_name(fmt)}, {left:.1f} degrees off: {v:.1f} deg/s, which " \
               f"takes {stops_in:.1f} degrees to stop from"
        assert stops_in <= left + 1e-6, what
        assert stops_in > left - 1e-6 or v > min(30.0, law.FOLLOW_RATE * left) - 1e-6, \
            f"{what}: slower than it has to be"
# Without a lens, the speed that this lens gives, set by hand, is this lens.
by_hand = law.FollowSpeed(by_hand=law.FOLLOW_RATE * law.half_view(40, CROP))
for err in (20, 100, 300, 600):
    assert abs(law.axis_speed(err, FRAME_W, by_hand.speed, by_hand.view, 30.0, 15.0)
               - asked(err, 40, CROP)) < 1e-9, \
        "the same speed set by hand turns the mount otherwise than the lens does"
assert abs(asked(300, 25, accel=0, gap=0.25) - 0.5 * asked(300, 25, accel=0)) < 1e-6 and \
    asked(300, 25, gap=law.FULL_SPEED_GAP_S) == asked(300, 25), \
    "positions every 0.25 s do not halve the speed, or those often enough change it"
assert law.fastest([(1, 1), (10, 5), (30, 15), (20, 40)]) == (3, 30.0, 15.0) and \
    law.fastest([(30, 5), (30, 15), (30, 10), (1, 1)]) == (2, 30.0, 15.0), "not the mount's fastest"
assert law.jog_at(-30.0, 30.0) == -1000 and law.jog_at(99.0, 30.0) == 1000 and law.jog_at(5.0, 0.0) == 0
# How often positions come, evened out: one that is late, or a loss, is not a slow computer.
pace, t = law.Pace(), 0.0
for _ in range(40):
    t += 0.05
    pace.fresh(t)
assert abs(pace.gap - 0.05) < 1e-3, f"every 50 ms, and it says {1000 * pace.gap:.0f}"
full, slowed = asked(300, 25), []
for pause in (0.4, 60.0):
    t += pause
    slowed.append(asked(300, 25, gap=pace.fresh(t)) / full)
    for _ in range(40):
        t += 0.05
        pace.fresh(t)
assert min(slowed) > 0.6, \
    f"after one position 0.4 s late, and one a minute: {[f'{100 * s:.0f}%' for s in slowed]} of the speed"
print(f"   {law.FOLLOW_RATE:.0f} deg/s for every degree off, at every zoom; never more than the mount\n"
      "   can do or stop from; less when positions come slowly   OK")

# What the mount is doing meanwhile, which nobody says: at its own acceleration to the speed
# asked for last; stopped, it stands.
r = law.Ramp()
r.ask(30.0, 15.0, 10.0)
assert [round(r.at(t), 6) for t in (10.0, 11.0, 12.0, 60.0)] == [0.0, 15.0, 30.0, 30.0], "not the mount's ramp"
r.ask(0.0, 15.0, 60.0)
assert r.resting_jog(61.0) == 1 and abs(r.at(61.0) - 15.0) < 1e-6 and r.resting_jog(62.0) == 0
r.ask(-30.0, 15.0, 62.0)
assert r.resting_jog(63.0) == -1, "turning left, brought to rest by a jog to the right"
way = r.turned
assert abs(way - (30.0 + 48 * 30.0 + 30.0 - 7.5)) < 1e-6, f"turned {way:.1f} degrees by then"
r.stopped()
assert r.at(63.5) == 0.0 and r.resting_jog(64.0) == 0 and r.turned == way, \
    f"stopped dead, and taken to be turning at {r.at(64.0):.1f} deg/s, or to have turned back"
print("   the mount's own ramp followed; stopped is stopped   OK")


# ---- the mount and the loop, simulated -----------------------------------------------
BENCH = ((1, 1), (10, 5), (20, 10), (30, 15))         # a mount's four speeds: deg/s, deg/s^2


class St:
    active_pt_preset = 1                               # its dial on the slowest
    active_sl_preset = 2
    cam_adv = {}
    last_config_report = None


class FakeMM:
    """What the loop needs of the mount manager; keeps every pan/tilt jog."""

    def __init__(self):
        self.jogs, self.presets = [], []

    def state(self, m):
        return St()

    def send_mc_pc_track(self, cam, on):               # CV Track's claim on the camera (cv_claim.py)
        pass

    def send_jog(self, mid, pan, tilt, *a, pt_preset=None, axis_mask=0x0F, **k):
        self.jogs.append((pan, tilt))
        self.presets.append((pt_preset, axis_mask))


class Cap:
    def get_frame(self):
        return None


class NoYolo:
    available, _imgsz, model_name = False, 320, "none"

    def detect(self, frame):
        return []


def make_loop(presets=BENCH, hold=None):
    lp = tl.TrackingLoop(FakeMM(), Cap(), detector=NoYolo())
    lp._timer.stop()
    lp.now = 100.0
    lp._clock = lambda: lp.now
    lp._frame_w, lp._frame_h = FRAME_W, FRAME_H
    lp._target_cx = lp._target_cy = 0.0
    lp.set_pt_presets(lambda mid: presets)
    lp._tracking = True
    if hold is not None:
        lp.set_hold(hold)
    return lp


def old_jog(err_px, vmax, accel):
    """The law until 2026-12-26: 10 deg/s for half a picture whatever the lens, braking as if
    the shot were tight, at the speed the mount's dial had."""
    d = abs(err_px) - 0.004 * FRAME_W
    if d <= 0:
        return 0
    ad = accel * 0.2
    v = min(2.0 * 5.0 * d / (FRAME_W / 2), math.sqrt(2 * accel * d / 250.0 + ad * ad) - ad)
    return int(math.copysign(round(1000 * law.jog_for_speed(min(1.0, v / vmax))), err_px))


def follow(person, focal, fmt=UHD, secs=10.0, late=0.25, rate=20.0, lens=None, noise=3.0,
           old=False, presets=BENCH, hold=None, gap_rule=True):
    """The project's own drive on one axis of a mount that ramps as the Teensy's does, seeing
    `person(t)` (degrees) `late` seconds late, `rate` positions a second.

    lens: the focal length the camera reports, where it is not the true one.  Returns how far
    off they got (a share of half the picture: 1 is its edge), the share of the time outside
    it, the hardest dead stop (deg/s), the last offset, the turns, and the way itself."""
    lp = make_loop(presets, hold)
    lp.follow.see(focal if lens is None else lens, fmt)
    if not gap_rule:
        lp._pace.fresh = lambda now: 0.0
    vmax, accel = presets[-1]
    f_px = FRAME_W / 2 / math.tan(math.radians(law.half_view(focal, fmt)))
    rnd, dt = random.Random(3), 0.001
    th, v, want, due, start = person(0.0), 0.0, 0.0, 0.0, lp.now
    seen, under_way, path, moving = [], [], [], []
    jolt, sent = 0.0, 0
    for k in range(int(secs / dt)):
        t = k * dt
        lp.now = start + t
        off = max(-89.0, min(89.0, person(t) - th))
        seen.append(math.tan(math.radians(off)) * f_px)
        if t >= due:
            due += 1.0 / rate
            e = seen[max(0, k - int((late - 0.03) / dt))]
            if abs(e) < FRAME_W / 2:                     # in the picture
                e += rnd.gauss(0, noise)
                if old:
                    under_way.append((t + 0.03, old_jog(e, vmax, accel)))
                else:
                    lp._drive(e, 0.0)
                    under_way += [(t + 0.03, j[0]) for j in lp._mm.jogs[sent:]]
                    sent = len(lp._mm.jogs)
        while under_way and under_way[0][0] <= t:
            jog = under_way.pop(0)[1]
            if jog:
                want = math.copysign(law.jog_expo(abs(jog) / 1000) * vmax, jog)
            else:                                       # a jog of nothing stops the motor dead
                jolt = max(jolt, abs(v))
                v = want = 0.0
        v += max(-accel * dt, min(accel * dt, want - v))
        th += v * dt
        path.append(seen[-1] / (FRAME_W / 2))
        moving.append(v)
    assert old or set(lp._mm.presets) <= {(4, 0x03)}, \
        f"jogged at {set(lp._mm.presets)}: not pan and tilt alone at the mount's fastest"
    lp.shutdown()
    turns, way = 0, 0
    for x in moving:
        d = 0 if abs(x) < 0.15 else (1 if x > 0 else -1)
        turns += bool(d and way and d != way)
        way = d or way
    far = [abs(x) for x in path]
    return {"worst": max(far), "out": sum(x > 1.0 for x in far) / len(far), "jolt": jolt,
            "end": path[-1], "turns": turns, "path": path, "speed": moving}


def walking(metres, speed=1.4, start=1.0, stop=6.0):
    """Somebody standing at the target who walks off sideways, so many metres away: half a
    second to a brisk walk, and stands again."""
    def at(t):
        t = max(0.0, min(t, stop) - start)
        return math.degrees(math.atan((speed * (t - 0.25) if t > 0.5 else speed * t * t) / metres))
    return at


# ---- 5. people walking stay in the picture --------------------------------------------
print("\n5. people walking, simulated:")
SHOTS = ((12, UHD, 3), (12, UHD, 5), (25, UHD, 5), (25, UHD, 10), (40, UHD, 10), (40, CROP, 10), (40, CROP, 20))
lost_before = 0
for focal, fmt, metres in SHOTS:
    was = follow(walking(metres), focal, fmt, old=True)
    lost_before += was["out"] > 0
    worst = 0.0
    for late in (0.15, 0.25, 0.35):
        r = follow(walking(metres), focal, fmt, late=late)
        what = f"{focal} mm {law.format_name(fmt)}, {metres} m away, the picture {late} s late"
        assert r["out"] == 0 and r["worst"] < 0.92, \
            f"{what}: they got to {100 * r['worst']:.0f}% of the way to the edge, " \
            f"{100 * r['out']:.0f}% of the time outside the picture"
        assert abs(r["end"]) <= 2 * tl.HOLD_FRACTION, \
            f"{what}: standing again, they were left {100 * r['end'] / 2:+.0f}% of the picture off"
        assert r["jolt"] <= 0.2, \
            f"{what}: the mount was stopped dead at {r['jolt']:.1f} deg/s, a jolt in the picture"
        assert r["turns"] <= 1, f"{what}: it went to and fro {r['turns']} times"
        worst = max(worst, r["worst"])
    print(f"   {focal} mm {law.format_name(fmt):9s} {metres:2d} m: {100 * worst:3.0f}% of the way to the edge"
          f" (the law before: {100 * was['worst']:3.0f}%, outside {100 * was['out']:2.0f}% of the time)")
assert lost_before == 3, f"the law of before lost them in 3 of these shots, now in {lost_before}: " \
    "these are not the walks it was too slow for"

# ---- 6. somebody else picked: no sailing past ------------------------------------------
print("\n6. somebody picked at the side of the picture:")
past = 0.0
for focal, fmt in ((12, UHD), (25, UHD), (40, UHD), (40, CROP)):
    for share in (0.2, 0.5, 0.9):
        for late in (0.15, 0.25, 0.35):
            there = share * law.half_view(focal, fmt)
            r = follow(lambda t, there=there: there if t >= 0.5 else 0.0, focal, fmt, late=late, secs=7.0)
            over = max(0.0, -min(r["path"]))
            what = f"{focal} mm {law.format_name(fmt)}, {100 * share:.0f}% of the way to the side, {late} s late"
            assert over < 0.3 and r["turns"] <= 1, \
                f"{what}: {100 * over:.0f}% past them, to and fro {r['turns']} times"
            assert abs(r["speed"][-1]) < 0.02 and abs(r["end"]) <= 2 * tl.HOLD_FRACTION, \
                f"{what}: after 6 s not at rest on them ({r['speed'][-1]:.2f} deg/s, {100 * r['end']:.0f}%)"
            assert r["jolt"] <= 0.2, f"{what}: stopped dead at {r['jolt']:.1f} deg/s"
            past = max(past, over)
# The lens figure wrong by half or double (an adapter's, or none that is true): no swinging.
for wrong in (0.5, 0.7, 1.4, 2.0):
    r = follow(walking(8), 25, UHD, lens=25 * wrong, late=0.25)
    assert r["turns"] <= 2 and abs(r["speed"][-1]) < 0.05, \
        f"a lens figure {wrong} times the true one: to and fro {r['turns']} times"
# Positions four a second (a slow computer): the full speed swings, the one that knows does not.
slow = [follow(lambda t: 10.0 if t >= 0.5 else 0.0, 25, UHD, rate=4.0, late=0.35, gap_rule=g, hold=0.0,
               noise=0.0) for g in (True, False)]
swing = [max(0.0, -min(r["path"])) for r in slow]
assert swing[0] < 0.6 * swing[1] and slow[0]["turns"] < slow[1]["turns"], \
    f"positions four a second: {100 * swing[0]:.0f}% past, {slow[0]['turns']} turns; without the " \
    f"rule for it {100 * swing[1]:.0f}% and {slow[1]['turns']}: it is not slowing down for them"
print(f"   at most {100 * past:.0f}% of the way to the edge past them, then at rest; a lens figure half\n"
      "   or double the true one, and a slow computer: steady   OK")

# ---- 7. hold still in the box, then bring them back to the middle -----------------
# 2026-10-01, the operator: "quite jittery": the aim a median 7-11 px off the
# target, crossing it 4-12 times every ten seconds.  Their idea: small movements
# don't move the mount; leaving "an area" does, and the mount puts the subject
# back in the centre of it.
print("\n7. the hold box:")
hb = make_loop()
hb.follow.see(25, UHD)
hx, hy = tl.HOLD_FRACTION * FRAME_W, tl.HOLD_FRACTION * FRAME_H          # +-77, +-43 px
jogs = hb._mm.jogs


def drive(ex, ey, times=1):
    """What the mount is sent for a head there, a jog's time after the last."""
    n = len(jogs)
    for _ in range(times):
        hb.now += 0.06
        hb._drive(ex, ey)
    return jogs[n:]


assert drive(100, 0)[0][0] > 0, "100 px out of the box and the mount was not driven back"
drive(100, 0, 20)
rest = drive(15, 0, 60)
assert rest[0] == (1, 0) and rest[-1] == (0, 0) and rest.count((0, 0)) == 1 and \
    set(rest) == {(1, 0), (0, 0)}, \
    f"back at the target it should slow down to a stop, and then say nothing: {rest}"
quiet = [drive(30, 20), drive(-40, -30), drive(hx - 5, hy - 5), drive(-(hx - 5), 0)]
assert quiet == [[], [], [], []], \
    f"moving about inside the box, the drive sent {quiet}: it should hold still and " \
    "say nothing: every move there is the jitter the operator saw"
sent = drive(hx + 10, 20)
assert sent and sent[0][0] > 0 and sent[0][1] == 0, \
    f"out of the box sideways: pan should move and tilt hold, sent {sent}"
again = drive(50, 0)
assert again and again[0][0] > 1, \
    "back inside the box but not yet in the middle, and the mount stopped: it should " \
    "bring them back to the centre, not just over the line"
assert drive(10, 0, 60)[-1] == (0, 0) and drive(-30, 10) == [], "in the middle: stop, then hold"
up = drive(30, hy + 10)
assert up and up[0][0] == 0 and up[0][1] < 0, \
    f"out of the box downward: tilt should move down and pan hold, sent {up}"
assert drive(0, 0, 60)[-1] == (0, 0)
both = drive(100, 100)[0]                     # a pixel of tilt is a pixel of pan
assert both[0] == -both[1] > 0, f"100 px of pan and of tilt jogged {both}"
assert hb._stats.held > 0 and hb._stats.drive_calls > hb._stats.held, \
    f"held {hb._stats.held} of {hb._stats.drive_calls}: the CV TIMING line will say wrong"


class FrameCap:
    def get_frame(self):
        return np.zeros((FRAME_H, FRAME_W, 3), np.uint8)


hb._capture = FrameCap()
hb._moving = [False, False]
hb.select_person((600, 200, 80, 300))         # a new pick is centred at once
assert hb._moving == [True, True], "a new pick waited for the box instead of being centred"
hb._target_cx = hb._target_cy = 0.0
hb.set_hold(0.0)                              # no box: every movement followed
hb._moving = [False, False]
assert drive(15, 0)[0][0] > 1 and drive(15, 0)[0][0] > 1, \
    "with the box off, 15 px off the target did not keep moving it: it should follow " \
    "every movement past the deadband"
hb.shutdown()
# Standing still 30 px off the target, the aim jittering by the pose model's few pixels.
moves = {hold: sum(abs(v) > 0.05 for v in follow(lambda t: 0.9, 25, UHD, secs=8.0, noise=4.0,
                                                 hold=hold)["speed"][2000:])
         for hold in (None, 0.0)}
assert moves[None] == 0, f"standing still, jitter only: the mount moved for {moves[None]} ms of 6 s"
assert moves[0.0] > 0, "without the box the jitter moved nothing either, so this proves nothing"
print("   still inside the box: no moves; out of it: back to the middle, each axis for itself,\n"
      "   slowing down to a stop; a new pick centred at once   OK")

# ---- 8. the CV window ---------------------------------------------------------------------
print("\n8. the CV window:")
HOME = pathlib.Path(tempfile.mkdtemp())
mount_config.CONFIG_FILE = HOME / "config.json"                  # not this PC's own settings
from config.mount_config import AppConfig, SpeedPreset, load_config, save_config  # noqa: E402
from ui.cv_window import CVWindow                               # noqa: E402

# The window lists capture devices as it is built, opening each in turn; a
# test has no business with the cameras.
cv.capture.CaptureSource.list_devices = staticmethod(lambda max_test=5: [])


class Rig(QObject):
    """The mount manager's part of it, with what its cameras and mounts have said."""
    cam_status_received = pyqtSignal(int)
    e_stopped = pyqtSignal(int)
    cv_track_lost = pyqtSignal(int, str)

    def __init__(self):
        super().__init__()
        self.states, self.jogs = {}, []

    def state(self, mount_id):
        return self.states.setdefault(mount_id, MountState_(mount_id))

    def send_mc_pc_track(self, cam, on):
        pass

    def send_jog(self, mid, pan, tilt, *a, **k):
        self.jogs.append((mid, pan, tilt))

    def says(self, cam, focal=None, fmt=None):
        """The camera reports its lens, its format, or both."""
        if focal is not None:
            self.state(cam).cam_adv["zoom_mm"] = focal
        if fmt is not None:
            self.state(cam).cam_adv.update(rec_format=(fmt[0], fmt[1], 50), windowed=fmt[2])
        self.cam_status_received.emit(cam)


rig, cfg = Rig(), AppConfig()
cfg.mount(1).pan_tilt_presets.set(4, SpeedPreset(12, 7))
cfg.mount(1).cv_speed = 27                    # as it was set by hand some other day
win = CVWindow(1, rig, cfg)
bars = {s for s in win.findChildren(QSlider)}
assert bars == {win._speed, win._hold_box}, f"{len(bars)} sliders, not Speed and Hold"


def shown():
    return win._speed.value(), win._speed_number.text(), win._speed_why.text(), \
        win._auto_btn.isEnabled(), win._auto_btn.isChecked()


assert shown() == (27, "27", "set by hand", False, False), shown()
win._hold_box.setValue(8)                     # set before the feed is opened...
win._starting = True
win._on_feed_opened(True, NoYolo())          # the feed's open, as its worker reports it
lp = win._tracking_loop
assert lp is not None, "the feed opened and no tracking loop was made"
assert abs(lp._hold - 0.08) < 1e-9, f"the Hold slider read 8% when the feed opened and the loop got {lp._hold}"
assert lp.follow.speed == 27, f"the loop follows at Speed {lp.follow.speed}, the slider says 27"

# The lens moves it, the loop with it, and only this window's camera counts.
rig.says(1, 12, UHD)
assert shown() == (73, "73", "12 mm, UHD", True, True), shown()
assert abs(lp.follow.speed - 73) < 0.5, f"the slider says 73 and the loop follows at {lp.follow.speed}"
rig.says(1, 40)
assert shown() == (25, "25", "40 mm, UHD", True, True), shown()
rig.says(1, fmt=CROP)
assert shown() == (13, "13", "40 mm, 1080 crop", True, True), shown()
rig.says(2, 7, UHD)
assert shown()[0] == 13, "another camera's lens moved this one's Speed"
# The hand: half as much again, through a zoom, until Auto.
win._speed.setValue(19)
assert shown() == (19, "19", "40 mm, 1080 crop, x1.50 by hand", True, False), shown()
assert abs(lp.follow.speed - 19) < 0.5, "moved while somebody is followed, and the loop did not hear"
rig.says(1, fmt=UHD)
assert shown()[0] == 38 and not shown()[4], f"in UHD again, half as much again is 38, not {shown()[0]}"
win._auto_btn.click()
assert shown() == (25, "25", "40 mm, UHD", True, True), shown()
win._auto_btn.click()                         # pressed again: it stays on
assert shown()[4], "a second press on Auto switched it off, and nothing else"
# Not from under the finger, and not by the wheel.
win._speed.setSliderDown(True)
win._speed.setValue(50)
rig.says(1, 12)
assert win._speed.value() == 50, "the lens moved the slider while the operator held it"
win._speed.setSliderDown(False)
win._auto_btn.click()
assert shown()[0] == 73, shown()
for slider in (win._speed, win._hold_box):
    was = slider.value()
    app.sendEvent(slider, QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 240),
                                      Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                      Qt.ScrollPhase.NoScrollPhase, False))
    assert slider.value() == was, "the mouse wheel moved a slider"

# The mount's own speeds: what this app has for them, then what the mount says they are.
assert lp._pt_presets(1)[3] == (12.0, 7.0), \
    f"the loop has {lp._pt_presets(1)}, not this mount's configured speeds"


class Report:
    pt_presets = [(1, 1), (10, 5), (20, 10), (30, 15)]


rig.state(1).last_config_report = Report()
assert lp._pt_presets(1) == [(1.0, 1.0), (10.0, 5.0), (20.0, 10.0), (30.0, 15.0)], \
    f"the mount has said what its speeds are, and the loop runs on {lp._pt_presets(1)}"
win._hold_box.setValue(10)
assert abs(lp._hold - 0.10) < 1e-9 and abs(win._video._hold - 0.10) < 1e-9, \
    f"moving the Hold slider left the loop at {lp._hold} and the box drawn at {win._video._hold}"

# Each camera its own; without a lens it is the hand's, and kept.
win._mount_combo.setCurrentIndex(win._mount_combo.findData(2))
win._speed.setValue(win._speed.value() - 9)
assert shown()[2].startswith("7 mm, UHD, x0.") and not mount_config.CONFIG_FILE.exists(), \
    f"a hand on a lens's Speed is for this evening only, and went into the settings: {shown()}"
win._mount_combo.setCurrentIndex(win._mount_combo.findData(3))
assert shown() == (20, "20", "set by hand", False, False) and lp.follow.speed == 20, shown()
win._speed.setSliderDown(True)
win._speed.setValue(35)
assert lp.follow.speed == 35 and not mount_config.CONFIG_FILE.exists(), \
    "on its way under the finger: followed at once, and not written to the disk at every step"
win._speed.setSliderDown(False)
assert mount_config.CONFIG_FILE.exists() and \
    json.loads(mount_config.CONFIG_FILE.read_text())["mounts"]["3"].get("cv_speed") == 35, \
    "let go at 35, and the settings say otherwise"
win._mount_combo.setCurrentIndex(win._mount_combo.findData(5))
assert shown() == (20, "20", "set by hand", False, False), f"camera 3's Speed is camera 5's too: {shown()}"
win._mount_combo.setCurrentIndex(win._mount_combo.findData(1))
assert shown()[0] == 73 and abs(lp.follow.speed - 73) < 0.5, f"back on camera 1: {shown()}"
win._speed.setValue(80)
win._stop_feed()
pm = QPixmap(640, 360)
win._video.set_detection_mode(True)
win._video._draw_detection_overlay(pm, 640, 360)    # draws, box and all, without error
win.close()

# The window opened again: the hand's share of camera 1's is still there this evening...
win = CVWindow(1, rig, cfg)
assert shown()[0] == 80 and not shown()[4], f"closed and opened again: {shown()}"
win.close()
# ... and the app started again: camera 1's lens has it, camera 3's own number is back, and
# that of a camera with a number so high that it is saved only when there is something to.
cfg.mount(17).cv_speed = 44.0
save_config(cfg)
cfg = load_config()
assert cfg.mount(17).cv_speed == 44 and cfg.mount(18).cv_speed is None, "camera 17's Speed was not kept"
win = CVWindow(3, rig, cfg)
assert shown()[:3] == (35, "35", "set by hand"), f"after a restart camera 3 is at {shown()}"
win._mount_combo.setCurrentIndex(win._mount_combo.findData(1))
assert shown()[0] == 73 and shown()[4], f"after a restart camera 1 is at {shown()}, not where its lens puts it"
win.close()
print("   moved by the lens, the crop and the hand, back by Auto; each camera its own, kept\n"
      "   without a lens; neither wheel nor report moves it under a finger; the mount's own\n"
      "   speeds handed to the loop   OK")

# ---- 9. what the CV TIMING line says of the approach ---------------------------------
# Neither jogs nor the mount's position are logged, so the line is the only
# record of how the mount closes on a person: an overshoot shows as the aim
# crossing the target.  Pose jitter about it must not.
print("\n9. the approach, in the log:")
lp2 = make_loop()
lp2.follow.see(25, CROP)
for ex in (40, 25, 8, -6, 7, -8):            # closing in, then jitter at the target
    lp2._note_aim(ex, 0.0)
assert lp2._stats.crossings == 0, \
    f"a few pixels of jitter about the target counted as {lp2._stats.crossings} crossings"
for ex in (-30, -40, 20):                    # past it, and back
    lp2._note_aim(ex, 0.0)
assert lp2._stats.crossings == 2, \
    f"past the target and back again counted {lp2._stats.crossings} crossings, not 2"
lp2._note_aim(20.0, -30.0)
lp2._note_aim(20.0, 30.0)                    # tilt crosses too
assert lp2._stats.crossings == 3, "a crossing in tilt was not counted"
lp2.set_target(100.0, -50.0)                 # the operator dragged the target
lp2._anchor_half_h, lp2._head_off = 150.0, None
for _ in range(40):
    lp2.now += 0.05
    lp2._drive_on((600, 200, 80, 300))       # aims 15% down the box: (640, 245)
want = math.hypot(640 - (640 + 100), 245 - (360 - 50))
assert abs(lp2._stats.aim_err[-1] - want) < 0.5, \
    f"the aim was {want:.0f} px from the target the operator set; the line would say " \
    f"{lp2._stats.aim_err[-1]:.0f}"


class Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.said = []

    def emit(self, record):
        self.said.append(record.getMessage())


heard = Lines()
logging.getLogger("cv.tracking_loop").addHandler(heard)
logging.getLogger("cv.tracking_loop").setLevel(logging.INFO)
lp2._stats.tracking_ticks = 40
lp2._report_timing()
line = heard.said[-1]
pan = asked(-100, 25, CROP)
for part in ("Speed 20 (25 mm, 1080 crop), at the mount's speed 4 (30 deg/s, 15 deg/s^2)",
             f"turned at up to {-pan:.1f} deg/s, tilted at ", "a position every 50 ms",
             "brought to rest 0 times"):
    assert part in line, f"the CV TIMING line does not say '{part}': {line}"
lp2.shutdown()
print("   jitter at the target: none; past it and back: two; tilt counts too; the Speed, the\n"
      "   lens and the mount's own speed are in the line   OK")

# ---- 10. the joystick is not reshaped ------------------------------------------------
print("\n10. the joystick:")
disp = (REPO / "pc_app/motion/command_dispatcher.py").read_text()
assert "jog_for_speed" not in disp and "follow_law" not in disp and "tracking_loop" not in disp, \
    "the joystick's dispatcher now goes through CV's drive law"
print("   the dispatcher sends its stick as before; only CV's jogs are reshaped   OK")

print("\nALL CHECKS PASSED")
