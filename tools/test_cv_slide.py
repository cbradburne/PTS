"""CV Track on a moving slider: a steady pan, not one that stands and hurries.

2026-12-26, the operator: "when tracking is active and I send the slider to a far end, the
tracking moves to quickly and the pan is bouncing in and out of moving trying to track the
subject".  Their idea: "when slider is moving, the tracking box around the target isn't
active and the tracking moves at a relative speed to the distance from the target".

The slide carries the person out of the hold box over and over, and each time the head
stood, hurried after them at four times the speed that was needed, and stood again.  Now the
app knows of the slide, and the head goes along with it: pc_app/cv/glide.py.

WHAT THIS TEST IS PROTECTING.

  it knows of the slide  asked where it is, the mount says so, whichever device set the
                         slider going; asked seldom while it stands, not at all while the
                         answers come to somebody else's questions, without a slider, or with
                         nobody followed.  Its speed is right, and neither answers that come
                         in a bunch nor none at all send the head off
  a steady pan           simulated, the operator's own slide there and back, from 12 mm to
                         the 1080 crop: the head never stands on the way, stays near the
                         speed the slide needs, and never as far from the person as the hold
                         box would let them get; the same slide without the app knowing of it
                         is the bounce that was seen
  the next one better    what the first slide taught is kept, for the way back too; another
                         camera's is not
  they stay in           somebody walking about meanwhile is followed as well as ever, and
                         somebody else picked is reached without sailing past
  the end                the head comes to rest on the person, and the box holds again
  gently                 the mount is never stopped dead while it turns, nor sent off with a
                         jerk: not after the person was lost for a moment, nor at the start.
                         Somebody the box held off the target is not fetched first, perhaps
                         against the slide, but eased in along the way
  a wrong picture        another camera's was chosen, and nothing the head does moves the
                         person in it: noticed on a moving slider too, and no runaway
  the Hold slider        whatever it says, the slide looks the same
  the CV window          the box is not drawn while there is none; the slider's own speeds
                         are handed to the loop
  the log                the CV TIMING line says how fast the slider went and what was learned

Run directly, or via tools/run_tests.sh with the rest.
"""
import logging
import math
import os
import pathlib
import random
import re
import struct
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

import numpy as np                                              # noqa: E402
from PyQt6.QtCore import QObject, pyqtSignal                    # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

app = QApplication([])

import cv.capture                                               # noqa: E402
import cv.follow_law as law                                     # noqa: E402
import cv.glide as glide                                        # noqa: E402
import cv.tracking_loop as tl                                   # noqa: E402
from comms.mount_manager import MountManager, MountState_       # noqa: E402
from comms.protocol import (Axis, Cmd, PositionPayload,         # noqa: E402
                            build_packet, parse_packet)
from config.mount_config import AppConfig, SpeedPreset          # noqa: E402
from ui.cv_window import CVWindow                               # noqa: E402

W, H = 1280, 720
UHD, CROP = (3840, 2160, True), (1920, 1080, True)
HEAD   = ((1, 1), (10, 5), (20, 10), (30, 15))                  # the bench mount's speeds: deg/s, deg/s^2
SLIDER = ((5, 5), (20, 20), (50, 40), (100, 40))                # ... and its slider's: mm/s, mm/s^2


class Mounts(QObject):
    """What the loop needs of the mount manager: the real mount states, and what it is sent."""
    cam_status_received = pyqtSignal(int)
    e_stopped = pyqtSignal(int)
    cv_track_lost = pyqtSignal(int, str)

    def __init__(self):
        super().__init__()
        self.states, self.jogs, self.asked = {}, [], []

    def state(self, m):
        return self.states.setdefault(m, MountState_(m))

    def send_mc_pc_track(self, cam, on):
        pass

    def ask_position(self, m):
        self.asked.append(m)

    def send_jog(self, mid, pan, tilt, *a, pt_preset=None, axis_mask=0x0F, **k):
        self.jogs.append((pan, tilt, pt_preset, axis_mask))

    def says(self, m, t, mm, moving, pan=0.0, tilt=0.0):
        """Mount m's answer, come at t."""
        self.state(m).position = PositionPayload(pan, tilt, mm, 0, (1 << Axis.SLIDER if moving else 0) | 3)
        self.state(m).position_at = t


class Cap:
    frame = None

    def get_frame(self):
        return self.frame


class NoYolo:
    available, _imgsz, model_name = False, 320, "none"

    def detect(self, frame):
        return []


# ---- 1. what the slider does, by the mount's own word -----------------------------------
print("1. it knows of the slide:")


def listen(place, moving, secs, trip=(0.02,), others=None, slider=True, top=100.0):
    """The Slide of a mount whose slider is at place(t), asked 30 times a second what it
    makes of it.  trip: how long the answers are on the way, s, in turn; others: seconds
    between somebody else's questions.  Returns the times it asked itself, and at every tick
    (t, going, mm/s)."""
    mm = Mounts()
    mm.state(1).has_slider = slider
    it, asked, made, due, theirs = glide.Slide(mm), [], [], [], 0.0
    for k in range(int(secs * 30)):
        t = 1000.0 + k / 30
        if others and t - 1000.0 >= theirs:
            theirs += others
            due.append((t + 0.01, place(t - 1000.0), moving(t - 1000.0)))
        while due and due[0][0] <= t:
            mm.says(1, *due.pop(0))
        n = len(mm.asked)
        it.watch(1, t)
        if len(mm.asked) > n:
            asked.append(t - 1000.0)
            due.append((t + trip[len(asked) % len(trip)], place(t - 1000.0), moving(t - 1000.0)))
        made.append((t - 1000.0, it.going(t), it.speed(t, top)))
    return asked, made


def gaps(asked):
    return [b - a for a, b in zip(asked, asked[1:])]


asked, made = listen(lambda t: 500.0, lambda t: False, 10)
assert 0.45 < min(gaps(asked)) and max(gaps(asked)) < 0.6, \
    f"standing, it is asked every {min(gaps(asked)):.2f} to {max(gaps(asked)):.2f} s, not twice a second"
assert not any(going or v for _, going, v in made), "a slider that stands is said to move"
for way in (1, -1):
    asked, made = listen(lambda t: 500.0 + way * 100 * max(0.0, t - 3), lambda t: t > 3, 8)
    first = next((t for t, going, _ in made if going), 99.0)
    assert first - 3 < 0.6, f"the slider set off at 3 s and was noticed at {first:.2f}"
    busy = [g for a, g in zip(asked, gaps(asked)) if a > first]
    assert 0.19 < min(busy) and max(busy) < 0.3, f"moving, it is asked every {min(busy):.2f} to {max(busy):.2f} s"
    speeds = [v for t, _, v in made if t > first + 0.8]
    assert all(abs(v - way * 100) < 8 for v in speeds), \
        f"a slider at {way * 100} mm/s is taken to run at {min(speeds):.0f} to {max(speeds):.0f}"
asked, made = listen(lambda t: 500.0 + 50 * t, lambda t: True, 6, trip=(0.01, 0.07))
speeds = [v for t, _, v in made if t > 1]
assert all(abs(v - 50) < 8 for v in speeds), \
    f"answers 60 ms later by turns, and 50 mm/s become {min(speeds):.0f} to {max(speeds):.0f}"
asked, made = listen(lambda t: 500.0 + 100 * t, lambda t: True, 6, others=0.1)
assert len(asked) <= 1, f"with the move log asking ten times a second, it asked {len(asked)} times as well"
assert all(abs(v - 100) < 8 for t, _, v in made if t > 1), "somebody else's answers are not listened to"
asked, made = listen(lambda t: 500.0 + 100 * t, lambda t: True, 3, slider=False)
assert not asked and not any(going for _, going, _ in made), "a mount without a slider is asked about it"
bits = int(re.search(r"\bAXIS_SLIDER\s*=\s*(\d+)", (REPO / "firmware/shared/protocol.h").read_text())[1])
assert bits == Axis.SLIDER, f"the firmware's slider is axis {bits}, the app's {int(Axis.SLIDER)}"
print("   asked twice a second while it stands, five times while it moves, never when others ask\n"
      "   anyway; noticed within 0.6 s; its speed right to 8 mm/s in 100   OK")

# Answers held up on the way: none for a second, then all of them in one go.
mm = Mounts()
it = glide.Slide(mm)
t = 50.0
for k in range(6):                                              # 20 mm/s, the slowest but one
    t += 0.2
    mm.says(1, t, 500.0 + 20 * (t - 50.0), True)
    it.watch(1, t)
steady = it.speed(t, 100.0)
for k in range(9):                                              # 0.2 s apart, within 9 ms
    mm.says(1, t + 0.9 + k / 1000, 500.0 + 20 * (t + 0.2 * k - 50.0), True)
    it.watch(1, t + 0.9 + k / 1000)
held = [it.speed(t + 0.91, 100.0)]
for k in (1, 2):
    mm.says(1, t + 0.91 + 0.2 * k, 500.0 + 20 * (t + 1.6 + 0.2 * k - 50.0), True)
    it.watch(1, t + 0.91 + 0.2 * k)
    held.append(it.speed(t + 0.91 + 0.2 * k, 100.0))
assert abs(steady - 20) < 1 and all(0 < v < 45 for v in held) and abs(held[-1] - 20) < 2, \
    f"answers that came in a bunch: from {steady:.0f} mm/s it makes {[round(v) for v in held]}, and it runs at 20"
mm.says(1, t + 5, 2000.0, True)
it.watch(1, t + 5)
mm.says(1, t + 5.05, 2200.0, True)
it.watch(1, t + 5.05)
assert it.speed(t + 5.05, 100.0) == 100.0, "it is taken to run faster than it can"
assert it.going(t + 5.9) and not it.going(t + 6.1) and it.speed(t + 6.1, 100.0) == 0.0, \
    "a mount that has not answered for a second still counts as sliding"
it.forget()
mm.state(1).position = None
it.watch(1, t + 6.2)
assert not it.going(t + 6.2), "forgotten, and still going"
print("   answers in a bunch do not make it race; faster than it can be, it never is; none for\n"
      "   a second: nobody knows, so it stands   OK")

# The whole way through the app's own mount manager.
frames, ears = [], []


class Link:
    connected, link_mode = True, "tcp"

    def on_packet(self, cb):
        ears.append(cb)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return (lambda data: frames.append(parse_packet(data))) if name == "send" else lambda *a, **k: None


real = MountManager(Link())
real._hb_timer.stop()
it = glide.Slide(real)
now = time.monotonic()
it.watch(2, now)
assert [(p.cmd, p.mount_id) for p in frames] == [(Cmd.GET_POSITION, 2)], \
    f"the question that left: {[(p.cmd, p.mount_id) for p in frames]}"
for mm_, moving in ((310.0, 4), (300.0, 4)):
    ears[0](parse_packet(build_packet(2, Cmd.POSITION, struct.pack(">fffiB", 1.0, 2.0, mm_, 5, moving))))
    it.watch(2, time.monotonic())
    time.sleep(0.05)
assert it.going(time.monotonic()) and it.speed(time.monotonic(), 1000.0) < -100, \
    "the mount's answer reaches the app and CV Track does not hear of it"
print("   a real answer, through the app's own receiving: heard, with the time it came   OK")


# ---- the operator's slide, simulated ------------------------------------------------------
class Run:
    """The slider from a to b (mm), as the mount runs it: speeding up and slowing down."""

    def __init__(self, a, b, speed=100.0, accel=40.0, t0=2.0):
        self.a, self.b, self.accel, self.t0 = a, b, accel, t0
        self.speed = min(speed, math.sqrt(abs(b - a) * accel))
        self.end = t0 + abs(b - a) / self.speed + self.speed / accel

    def at(self, t):
        """mm, and mm/s."""
        x, left, way = t - self.t0, self.end - t, math.copysign(1.0, self.b - self.a)
        if x <= 0 or left <= 0:
            return (self.a if x <= 0 else self.b), 0.0
        if min(x, left) < self.speed / self.accel:
            y = self.accel * min(x, left) ** 2 / 2
            return (self.a + way * y if x < left else self.b - way * y), way * self.accel * min(x, left)
        return self.a + way * self.speed * (x - self.speed / self.accel / 2), way * self.speed


def make_loop(slider=True, hold=None, sl_presets=SLIDER):
    lp = tl.TrackingLoop(Mounts(), Cap(), detector=NoYolo())
    lp._timer.stop()
    lp.now = 100.0
    lp._clock = lambda: lp.now
    lp._frame_w, lp._frame_h = W, H
    lp._target_cx = lp._target_cy = 0.0
    lp.set_pt_presets(lambda mid: HEAD)
    lp.set_sl_presets(lambda mid: sl_presets)
    lp._tracking, lp._moving = True, [False, False]             # followed for a while, and held
    lp._mm.state(1).has_slider = slider
    if hold is not None:
        lp.set_hold(hold)
    return lp


def slide(run, focal, fmt=UHD, metres=3.1, walk=lambda t: 0.0, down=lambda t: 0.0, late=0.25, rate=30.0, lp=None, off=0.0,
          noise=0.0023, step=0.003, gone=None, by_hand=None, lost=0.0, trip=(0.01, 0.03), after=4.0,
          picked=False, **kw):
    """CV Track's own drive on a mount whose slider makes that run, following somebody `metres`
    from the rail, opposite the middle of it, 40 cm lower than the camera, who sways a little
    and moves by walk(t) metres along the rail, and down by down(t).

    late: the picture's delay, s; noise, step: how far a detection is out, every time and for a
    quarter of a second at a time, as a share of the picture's width; off: they are that many
    degrees off at the start, held there, or just picked; gone: (from, to), out of sight.  lp: a
    loop that knows something already; without a slider its app hears nothing of the run.  What
    it did, tick by tick."""
    lp = lp or make_loop(**kw)
    lp._moving = [picked, picked]
    lp.follow.see(None if by_hand else focal, fmt)
    lp.follow.by_hand = by_hand or law.SPEED_BY_HAND
    start, half, rnd, dt = lp.now, law.half_view(focal, fmt), random.Random(3), 0.002
    f_px = W / 2 / math.tan(math.radians(half))
    vmax, accel = HEAD[-1]

    def there(t):
        x = 650.0 + 1000 * walk(t) + 10 * math.sin(2 * math.pi * 0.3 * t) - run.at(t)[0]
        return (math.degrees(math.atan2(x, 1000 * metres)),
                math.degrees(math.atan2(400.0 + 1000 * down(t), math.hypot(x, 1000 * metres))))

    at, v, want = [there(0)[0] - off, there(0)[1]], [0.0, 0.0], [0.0, 0.0]
    seen, jogs, answers, due, blob_at, blob = [], [], [], 0.0, 0.0, (0.0, 0.0)
    sent, asked, last = len(lp._mm.jogs), len(lp._mm.asked), 0.0
    r = {"t": [], "pan": [], "tilt": [], "x": [], "y": [], "need": [], "stop": 0.0, "lp": lp, "run": run}
    for k in range(int((run.end + after) / dt)):
        t = k * dt
        lp.now = start + t
        seen.append([math.tan(math.radians(max(-85.0, min(85.0, a - b)))) * f_px for a, b in zip(there(t), at)])
        while answers and answers[0][0] <= t:
            _, mm_, moving = answers.pop(0)
            lp._mm.says(1, lp.now, mm_, moving, *at)
        if t >= blob_at:
            blob_at += 0.23
            blob = (rnd.gauss(0, step * W), rnd.gauss(0, step * W))
        if t >= due:
            due += 1.0 / rate
            lp._slide.watch(1, lp.now)
            ex, ey = seen[max(0, k - int((late - 0.03) / dt))]
            if gone and gone[0] <= t < gone[1]:
                if t - last >= tl.LOST_STOP_S:                  # as _tick_body has it
                    lp._turn((0.0, 0.0), lp.now)
            elif abs(ex) < W / 2 and abs(ey) < H / 2:
                last = t
                lp._drive(ex + blob[0] + rnd.gauss(0, noise * W), ey + blob[1] + rnd.gauss(0, noise * W))
            assert all(abs(q._want) <= vmax for q in lp._ramps), "it believes the head to be faster than it can be"
            jogs += [(t + 0.03, j) for j in lp._mm.jogs[sent:]]
            sent = len(lp._mm.jogs)
            if len(lp._mm.asked) > asked:
                asked, back = len(lp._mm.asked), rnd.uniform(*trip)
                if rnd.random() >= lost:
                    answers.append((t + back, run.at(t + back / 2)[0], bool(run.at(t + back / 2)[1])))
        while jogs and jogs[0][0] <= t:
            pan, tilt, _, _ = jogs.pop(0)[1]
            for i, jog in enumerate((pan, -tilt)):
                if jog:
                    want[i] = math.copysign(law.jog_expo(abs(jog) / 1000) * vmax, jog)
                else:                                           # a jog of nothing stops the motor dead
                    r["stop"] = max(r["stop"], abs(v[i]))
                    v[i] = want[i] = 0.0
        for i in (0, 1):
            v[i] += max(-accel * dt, min(accel * dt, want[i] - v[i]))
            at[i] += v[i] * dt
        for name, value in (("t", t), ("pan", v[0]), ("tilt", v[1]), ("x", seen[-1][0] / W), ("y", seen[-1][1] / H),
                            ("need", (there(t + 0.01)[0] - there(t - 0.01)[0]) / 0.02)):
            r[name].append(value)
    assert {j[2:] for j in lp._mm.jogs} <= {(4, 0x03)}, "not pan and tilt alone, at the mount's fastest"
    lp.now += 0.05
    return r


def look(r, a=None, b=None):
    """How the pan went from a to b seconds, or while the slider moved."""
    a, b = r["run"].t0 if a is None else a, r["run"].end if b is None else b
    i, j = (int(x / 0.002) for x in (a, b))
    v, mid = r["pan"][i:j], r["pan"][i + 1250:j - 1250]         # and without 2.5 s at either end
    uneven = [(v[n + 25] - v[n]) / 0.05 for n in range(0, len(v) - 25, 3)]
    way = math.copysign(1.0, sum(r["need"]))
    return {"top": max(map(abs, v)), "need": max(map(abs, r["need"][i:j])),
            "stands": sum(abs(x) < 0.1 for x in mid) / max(1, len(mid)),
            "uneven": math.sqrt(sum(x * x for x in uneven) / len(uneven)),
            "back": sum(max(0.0, -way * x) * 0.002 for x in v),  # degrees, against the slide
            "x": max(map(abs, r["x"][i:j])), "y": max(map(abs, r["y"][i:j]))}


THERE, BACK = Run(1283, 36), Run(36, 1283)
print("\n2. the operator's slide, 1.25 m at 100 mm/s:")
SHOTS = ((12, UHD, 3.1), (25, UHD, 3.1), (40, UHD, 5.0), (40, CROP, 8.0))
for focal, fmt, metres in SHOTS:
    for late in (0.15, 0.35):
        what = f"{focal} mm {law.format_name(fmt)}, {metres} m away, the picture {late} s late"
        was = look(slide(THERE, focal, fmt, metres, late=late, slider=False))
        assert was["top"] > 1.7 * was["need"] and was["stands"] > (0.5 if focal == 12 else -1), \
            f"{what}: not knowing of the slide, the pan does not bounce: this proves nothing ({was})"
        first = slide(THERE, focal, fmt, metres, late=late)
        again = slide(BACK, focal, fmt, metres, late=late, lp=first["lp"])
        for r, name, near in ((first, "the first slide", tl.HOLD_FRACTION), (again, "the way back", 0.025)):
            s = look(r)
            assert s["stands"] == 0, f"{what}, {name}: the pan stands {100 * s['stands']:.0f}% of the way"
            assert s["top"] < 1.35 * s["need"], \
                f"{what}, {name}: the pan ran at {s['top']:.1f} deg/s where {s['need']:.1f} was needed"
            assert s["uneven"] < 0.35 * was["uneven"], \
                f"{what}, {name}: unevenness {s['uneven']:.2f}, and {was['uneven']:.2f} not knowing of the slide"
            assert s["x"] < near and s["y"] < 0.015, \
                f"{what}, {name}: the person got {100 * s['x']:.1f}% of the width off, {100 * s['y']:.1f}% of the height"
            assert r["stop"] < 0.2, f"{what}, {name}: the head was stopped dead at {r['stop']:.2f} deg/s"
        if late == 0.35:
            a, b = look(first), look(again)
            print(f"   {focal} mm {law.format_name(fmt):9s} {metres} m: needs {a['need']:.1f} deg/s, turns at up to {a['top']:.1f}, "
                  f"then {b['top']:.1f} (not knowing: {was['top']:.1f}); off by {100 * a['x']:.1f}%, then {100 * b['x']:.1f}%")

print("\n3. what it learned:")
lp = slide(THERE, 40, UHD, 3.1)["lp"]
learned = lp._glides[0].rate
knows, new = (look(slide(BACK, 40, UHD, 3.1, lp=x))["x"] for x in (lp, make_loop()))
assert -0.02 < learned < -0.014 and knows < 0.5 * new, \
    f"{learned:.4f} deg of pan a mm; the way back {100 * knows:.1f}% off, and as a first slide {100 * new:.1f}%"
kept = lp._glides[0].rate
lp._start_over()                                                # somebody else is picked, or the same again
assert lp._glides[0].rate == kept != 0.0, "a new pick, and what the slide taught is gone"
lp._mm.says(1, lp.now, 700.0, True)
lp._slide.watch(1, lp.now)
lp._glides[0].on = True
assert lp.gliding and lp._slide.going(lp.now)
lp.set_mount(2)
assert not lp._slide.going(lp.now) and not lp.gliding and lp._glides[0].rate == lp._glides[1].rate == 0.0, \
    "another camera's mount, and it still goes by the last one's slider"
lp._mm.state(2).has_slider = True
lp._mm.says(2, lp.now + 0.1, 300.0, True)
lp._slide.watch(2, lp.now + 0.1)
assert lp._slide.going(lp.now + 0.1) and lp._slide.speed(lp.now + 0.1, 100.0) == 0.0, \
    "its first answer, and the speed is measured from where the other camera's slider was"
# A slider that turns round on the way, and one that somebody else, twice as near, was followed on.
s = look(slide(Run(1283, 500), 25, lp=slide(Run(500, 1283), 25)["lp"]))
assert s["stands"] == 0 and s["top"] < 1.35 * s["need"], f"back and forth: {s}"
s = look(slide(THERE, 25, metres=5.0, lp=slide(BACK, 25, metres=2.5)["lp"]))
assert s["stands"] < 0.02 and s["x"] < 0.045, f"after somebody at half the distance: {s}"
print(f"   {abs(learned):.4f} deg of pan for every mm, kept for the way back: {100 * knows:.1f}% off instead of {100 * new:.1f};\n"
      "   not for another camera   OK")

print("\n4. somebody who does not stand still:")
for focal, metres in ((12, 3.1), (25, 5.0), (40, 8.0)):
    for way in (1, -1):
        def walk(t, way=way):
            return way * max(0.0, min(t, 8.0) - 5.0)            # 3 m at a brisk 1 m/s, half way through
        was, now_ = (slide(THERE, focal, UHD, metres, walk=walk, slider=k) for k in (False, True))
        a, b = look(was), look(now_)
        assert b["x"] < min(0.3, a["x"] + 0.02), \
            f"{focal} mm, walking {'with' if way < 0 else 'against'} the slide: {100 * b['x']:.0f}% off, " \
            f"{100 * a['x']:.0f}% not knowing of the slide"
        assert now_["stop"] < 0.2 and abs(now_["x"][-1]) < 0.01, f"{focal} mm: left {100 * now_['x'][-1]:.1f}% off"
for focal, metres in ((12, 3.1), (25, 5.0), (40, 8.0)):
    was, now_ = (look(slide(THERE, focal, UHD, metres, down=lambda t: 0.4 * max(0.0, min(1.0, t - 6.0)), slider=k))
                 for k in (False, True))
    assert now_["y"] < was["y"] - 0.002, f"{focal} mm, somebody sits down: {100 * now_['y']:.1f}% of the height off, " \
        f"{100 * was['y']:.1f}% not knowing of the slide"
for focal in (12, 40):
    side = 0.3 * 2 * law.half_view(focal, UHD)                  # 30% of the picture's width away
    soon = [next((t for t, x in zip(r["t"], r["x"]) if abs(x) < 0.08), 99.0) for r in
            (slide(Run(1283, 36, t0=0.0), focal, metres=5.0, off=side, picked=True, slider=k) for k in (False, True))]
    assert soon[1] < soon[0] + 0.2, f"{focal} mm: they are near the target after {soon[1]:.1f} s, " \
        f"{soon[0]:.1f} not knowing of the slide"
    r = slide(Run(1283, 36, t0=0.0), focal, metres=5.0, off=side, picked=True)
    assert max(r["x"][:100]) > 0.25 and min(r["x"]) > -0.06, \
        f"{focal} mm: somebody picked in the middle of a slide, and it sails {-100 * min(r['x']):.0f}% past them"
    assert look(r, 3.0, 11.0)["x"] < 0.06, f"{focal} mm: 3 s later they are still {100 * look(r, 3.0, 11.0)['x']:.0f}% off"
print("   walking about or sitting down, they stay as near as ever; picked in the middle of a\n"
      "   slide, they are reached as fast, and not sailed past   OK")

print("\n5. the start and the end:")
for focal, off, hold in ((12, 3.6, 0.06), (12, -3.6, 0.06), (40, 1.2, 0.06), (40, -1.2, 0.06),
                         (12, 11.0, 0.2), (12, -11.0, 0.2)):     # 5%, and 15% in a wide box
    r = slide(THERE, focal, off=off, hold=hold)
    s, far = look(r), abs(off) / 2 / law.half_view(focal, UHD)
    what = f"{focal} mm, held {100 * far:.0f}% off, the slide takes them {'to' if off < 0 else 'away from'} the target: "
    assert s["top"] < (1.45 if hold < 0.1 else 2.4) * s["need"], \
        what + f"the pan ran at {s['top']:.1f} deg/s, {s['need']:.1f} needed"
    assert s["back"] < 0.45 * abs(off), what + f"the head first turned {s['back']:.1f} deg against the slide"
    assert s["x"] < far + 0.02 and look(r, 11.0, 15.0)["x"] < 0.03, \
        what + f"they got {100 * s['x']:.0f}% off, and were still {100 * look(r, 11.0, 15.0)['x']:.1f}% off after 1 m"
# Somebody who strolls along as the slider sets off: the head turns already, and goes on.
v = [abs(x) for x in slide(THERE, 12, walk=lambda t: 0.3 * (min(t, 6.0) - 3.0))["pan"][1000:1750]]
assert v[0] > 7 and min(v) > 3, f"it turned at {v[0]:.0f} deg/s after somebody, and as the slider set off at {min(v):.1f}"
r = slide(THERE, 12)
lp = r["lp"]
assert not lp.gliding and lp._moving == [False, False], "4 s after the slide the head has not come to rest"
assert max(map(abs, r["pan"][-500:])) < 0.02 and abs(r["x"][-1]) < 0.01 and abs(r["y"][-1]) < 0.01, \
    f"after the slide the person is left {100 * r['x'][-1]:.1f}% off"
n = len(lp._mm.jogs)
for k in range(30):                                             # a head going about in the box, for a second
    lp.now += 1 / 30
    lp._slide.watch(1, lp.now)
    lp._drive(0.05 * W * (-1) ** k, 0.05 * H)
assert not any(j[0] or j[1] for j in lp._mm.jogs[n:]), "the slide is over, and the box does not hold"
lp.now += 0.05
lp._drive(0.07 * W, 0.0)
assert lp._mm.jogs[-1][0] > 0, "the slide is over, and somebody who leaves the box is not followed"
lp.shutdown()
for run in (Run(500, 560), Run(560, 500)):
    r = slide(run, 12, off=3.6)
    assert r["x"][-1] > 0.022 and max(map(abs, r["pan"][-500:])) < 0.02, \
        f"6 cm of slide, and somebody the box held 5% off is fetched: {100 * r['x'][-1]:.1f}%"
# Lost from sight for a moment in the middle: brought to rest, and off again without a jump.
r = slide(THERE, 12, gone=(7.0, 8.2))
s = look(r, 8.2, 14.0)
assert min(map(abs, r["pan"][3700:4100])) < 0.02, "lost from sight, and the head is not brought to rest"
assert s["top"] < 5.0 and s["x"] < 0.07 and r["stop"] < 0.2 and look(r, 8.2, 10.0)["uneven"] < 4.6, \
    f"found again in the middle of a slide: {s}, dead stop {r['stop']:.2f}, at first unevenness {look(r, 8.2, 10.0)['uneven']:.1f}"
print("   somebody off the target is eased in along the way; somebody strolling is followed without\n"
      "   a break; at rest on them at the end, and the box holds again; lost for a second and\n"
      "   found: no jump   OK")

print("\n6. whatever is set, and however badly it goes:")
plain = look(slide(THERE, 12))
for hold in (0.0, 0.2):
    s = look(slide(THERE, 12, hold=hold))
    assert abs(s["top"] - plain["top"]) < 0.2 and s["x"] < 0.03, f"Hold at {100 * hold:.0f}%: {s}"
lp = make_loop()
lp.follow.see(40, UHD)
lp.follow.set(100)
s, plain = look(slide(THERE, 40, metres=5.0, lp=lp)), look(slide(THERE, 40, metres=5.0))
assert lp.follow.speed == 100 and s["uneven"] < 1.3 * plain["uneven"], \
    f"the Speed set for somebody running: unevenness {s['uneven']:.2f}, with the lens' own {plain['uneven']:.2f}"
lp = slide(THERE, 12, hold=0.0)["lp"]
lp._drive(0.02 * W, 0.0)
assert lp._mm.jogs[-1][0] > 0, "Hold at 0 follows every movement, but not after a slide"
lp = make_loop()
lp.follow.see(12, UHD)
lp.follow.set(20)
s, plain = look(slide(THERE, 12, lp=lp)), look(slide(THERE, 12))
assert lp.follow.speed == 20 and s["x"] > 1.5 * plain["x"], \
    f"the Speed turned down, and on a slide it does not count: {100 * s['x']:.1f}% off, {100 * plain['x']:.1f}% before"
FAST = ((5, 5), (20, 20), (50, 40), (360, 200))
for name, run, focal, how, off, uneven in (
        ("a slider at 360 mm/s", Run(1283, 36, 360, 200), 12, dict(sl_presets=FAST), 0.08, 1.0),
        ("one that creeps",      Run(1283, 1163, 10, 40), 40, dict(metres=5.0), 0.02, 0.6),
        ("somebody 1 m away",    THERE, 12, dict(metres=1.0), 0.06, 0.65),
        ("no lens, Speed 20",    THERE, 12, dict(by_hand=20), 0.08, 0.9),
        ("no lens, Speed 20",    THERE, 40, dict(by_hand=20, metres=5.0), 0.06, 0.4),
        ("three times the jitter", THERE, 12, dict(noise=0.007, step=0.009), 0.03, 0.5),
        ("a slow computer",      THERE, 40, dict(metres=5.0, rate=3.0), 0.06, 1.3),
        ("a very slow one",      THERE, 40, dict(metres=5.0, rate=2.0), 0.07, 1.3),
        ("half the answers lost", THERE, 12, dict(lost=0.5), 0.03, 0.5),
        ("answers now and then late", THERE, 40, dict(metres=5.0, trip=(0.005, 0.1)), 0.05, 0.25),
        ("answers a second late", THERE, 12, dict(trip=(0.9, 1.3)), 0.03, 0.4)):
    was = look(slide(run, focal, **dict(how, slider=False)))
    r = slide(run, focal, **how)
    s = look(r)
    assert s["x"] < off and s["uneven"] < uneven * was["uneven"] and r["stop"] < 0.2 and \
        s["top"] <= max(was["top"] + 0.2, 1.35 * s["need"]), \
        f"{name}: {s}, dead stop {r['stop']:.2f}; not knowing of the slide {was}"
s, was = look(slide(THERE, 12, lost=1.0)), look(slide(THERE, 12, slider=False))
assert abs(s["top"] - was["top"]) < 0.5, f"no answer at all, and it is not as it was before: {s}, {was}"
slide(Run(36, 1283, 360, 200), 12, lp=slide(THERE, 12, metres=0.4, sl_presets=FAST)["lp"], metres=0.4)
                                                                # ... which is more than the head can do


def wrong_picture(speed, secs):
    """Another camera's picture: they are 3.9% off, whatever the head does, and the slider goes
    to and fro.  When it is given up, and the most the head was asked for."""
    lp, most = make_loop(), 0.0
    lp.follow.see(12, UHD)
    lp._moving = [True, True]
    for k in range(int(secs * 30)):
        lp.now += 1 / 30
        if k % 6 == 0:
            leg, x = divmod(k / 30 * speed, 1200)
            lp._mm.says(1, lp.now, x if leg % 2 == 0 else 1200 - x, True)
        lp._slide.watch(1, lp.now)
        lp._drive(0.039 * W, 0.0)
        most = max(most, abs(lp._ramps[0]._want))
        if any(abs(q.turned) > far for q, far in zip(lp._ramps, law.TOO_FAR)):
            return k / 30, most
    return None, most


gone, most = wrong_picture(100, 200)
assert gone and most < 15, f"another camera's picture: noticed after {gone} s, the head at up to {most:.0f} deg/s"
gone, most = wrong_picture(10, 115)
assert most < 5.5, f"another camera's picture on a creeping slider, and the head runs away at {most:.0f} deg/s"
print("   Hold at 0 or 20%; a fast slider, a creeping one; somebody close by; a camera that does\n"
      "   not tell its lens; jitter, a slow computer, lost and late answers: steadier in all of\n"
      "   them; another camera's picture is noticed   OK")

print("\n7. in the app:")
lp = make_loop()
lp._capture.frame = np.zeros((H, W, 3), np.uint8)
lp._tracking = False
for _ in range(5):
    lp.now += 1.0
    lp._tick_body()
assert not lp._mm.asked, "nobody is followed, and the mount is asked where it is"
lp._tracking, lp._selected_bbox = True, None
lp._tick_body()
assert lp._mm.asked == [1], f"somebody is followed, and the mount was asked {lp._mm.asked}"
lp._glides[0].on = True
lp.let_go()                                                     # an E-STOP, from whichever device
n = len(lp._mm.jogs)
lp.now += 5.0
lp._tick_body()
assert lp._mm.asked == [1] and len(lp._mm.jogs) == n and not lp.gliding, "after an E-STOP it still goes along"
lp.shutdown()

cv.capture.CaptureSource.list_devices = staticmethod(lambda max_test=5: [])     # not this Mac's cameras
cfg = AppConfig()
cfg.mount(1).slider_presets.set(4, SpeedPreset(360, 200))
rig = Mounts()
win = CVWindow(1, rig, cfg)
win._starting = True
win._on_feed_opened(True, NoYolo())
lp = win._tracking_loop
lp._timer.stop()
assert lp._sl_presets(1)[-1] == (360.0, 200.0), f"the loop has {lp._sl_presets(1)}, not this mount's slider speeds"


class Report:
    pt_presets, sl_presets = list(HEAD), list(SLIDER)


rig.state(1).last_config_report = Report
assert lp._sl_presets(1) == [(float(v), float(a)) for v, a in SLIDER], "the mount has said what its speeds are"
bare = tl.TrackingLoop(rig, Cap(), detector=NoYolo())
assert (bare._sl_presets(1)[-1], bare._pt_presets(1)[-1]) == ((40.0, 40.0), (15.0, 15.0)), "not the firmware's own"


def dashes():
    """Orange on the hold box's edge, 6% of the width left of the target."""
    img = win._video.pixmap().toImage()
    s, n = img.width() / W, 0
    x, y = (0.5 - tl.HOLD_FRACTION) * W * s, (0.5 - 1 / 6) * H * s
    for dx in (-1, 0, 1):
        for dy in range(-20, 21):
            c = img.pixelColor(int(x) + dx, int(y) + dy)
            n += c.red() > 80 and c.blue() < 40                 # a thin line, spread over two pixels
    return n


win.show()
win._video.set_detection_mode(True)                             # the box is drawn with the people found
drawn = []
lp._tracking = True
for on in (False, True, False):
    lp._glides[1].on = on
    win._on_frame(np.zeros((H, W, 3), np.uint8))
    drawn.append(dashes())
assert drawn[0] > 10 and drawn[1] == 0 and drawn[2] > 10, f"the hold box is drawn before, during, after a slide: {drawn}"
lp._tracking = False
win._stop_feed()
win._on_frame(np.zeros((H, W, 3), np.uint8))                    # a last one, after the loop is gone
win.close()

lines = []


class Keep(logging.Handler):
    def emit(self, record):
        lines.append(record.getMessage())


logging.getLogger("cv.tracking_loop").addHandler(Keep())
logging.getLogger("cv.tracking_loop").setLevel(logging.INFO)
for slider in (False, True):
    lp = slide(THERE, 12, slider=slider, after=0.5)["lp"]
    lp._stats.tracking_ticks = 1
    lp._report_timing()
assert "with the slider" not in lines[0], "it never knew of the slide, and the log has it going along"
m = re.search(r"with the slider (\d+)% \(up to (\d+) mm/s; for each mm ([-+.\d]+) deg of pan, ([-+.\d]+) of tilt\)", lines[1])
assert m and int(m[1]) > 70 and 95 <= int(m[2]) <= 100 and -0.02 < float(m[3]) < -0.014 and abs(float(m[4])) < 0.004, \
    f"the CV TIMING line: {lines[1]}"
print(f"   nobody followed, or an E-STOP: not asked, not moved; no box drawn during a slide;\n"
      f"   the slider's own speeds; the log: \"{m[0]}\"   OK")

print("\nALL CHECKS PASSED")
