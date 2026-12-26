"""CV Track keeps to its person when something, or somebody, comes between them.

2026-12-26, a slide past "an object between me and the camera": the finder still saw
the rest of the operator, somebody whose box began below the object and who had no head,
and the camera was aimed at the top of what was left of them.  The tilt dived 15 degrees
and came back.  With all of them hidden, the fast tracker took hold of the object and
pulled the camera along, and then they were given up, in the middle of the slide.  And
whoever walked past in front took the camera with them.

WHAT THIS TEST IS PROTECTING.

  a hidden head           stays where it was, and goes with the body when they walk;
                          neither the tracker, dragged along by the object, nor a face
                          that the finder sees in a shoulder leads it away; a face it is
                          sure of does at once
  out of sight            on a moving slider the head goes on with the slide, and there
                          they are when they come out again; nothing is learned
                          meanwhile; given up only after the slide; the head stands when
                          the slider's word or the picture stops coming, and after an
                          E-STOP
  somebody else           who walks past in front, stops there, or stands beside them,
                          is not taken for them, nor is anybody who comes into the
                          picture meanwhile, too far away to be them; they are waited
                          for while somebody stands before them
  a closer look           only when they are not found; what it sees is believed twice
                          running, in the same place, near where they were
  the tracker's leaps     are nobody's: not followed.  A run is none, on a slow computer
                          either
  what is said of it      the box is grey while nobody is seen; one line in the log when
                          they are back, the counters in CV TIMING, and an error where
                          none belongs, once

The loop's own ticks, thirty a second of a simulated clock, with a slider, a head that
turns as it is told, and people at their distances from the rail.  The finder and the
fast tracker are stand-ins that go wrong as the real ones did when they were tried on
drawn rooms (2026-12-26).

Run directly, or via tools/run_tests.sh with the rest.
"""
import logging
import math
import os
import pathlib
import re
import sys
from concurrent.futures import Future
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from PyQt6.QtWidgets import QApplication                        # noqa: E402

app = QApplication.instance() or QApplication([])

import cv.follow_law as law                                     # noqa: E402
import cv.tracking_loop as tl                                   # noqa: E402
from comms.mount_manager import MountState_                     # noqa: E402
from comms.protocol import Axis, PositionPayload                # noqa: E402
from cv.company import Company, inside, overlap                 # noqa: E402
from cv.tracker import Person, TrackResult                      # noqa: E402
from cv_picture import ground, in_part                          # noqa: E402
import cv.glide as glide                                        # noqa: E402

tl.TRACK_SCALE = 1.0                                            # boxes in this test's own pixels
W, H = 640, 360
HEAD, SLIDER = ((1, 1), (10, 5), (20, 10), (30, 15)), ((5, 5), (20, 20), (50, 40), (100, 40))
FOCAL, UHD = 12, (3840, 2160, True)
F = W / 2 / math.tan(math.radians(law.half_view(FOCAL, UHD)))   # px to a metre, a metre away
HIGH, EYES, NECK, HIPS, TALL = 1.2, 1.6, 1.35, 0.9, 1.72        # m: the camera; somebody's points

logged = []


class Keep(logging.Handler):
    def emit(self, record):
        logged.append((record.levelname, record.getMessage()))


logging.getLogger("cv.tracking_loop").addHandler(Keep())
logging.getLogger("cv.tracking_loop").setLevel(logging.INFO)


# ---- a room -------------------------------------------------------------------------------
class Somebody:
    """x: where they stand along the rail, m, or a function of the time; z: m from it; shows:
    what the finder makes of them, by the time; grip: is the fast tracker still on them?"""

    def __init__(self, x=0.65, z=2.6, shows=lambda p, t: p, grip=lambda t: True):
        self.at = x if callable(x) else lambda t: x
        self.z, self.shows, self.grip = z, shows, grip

    def whole(self, room):
        """All of them, as nothing hides them."""
        x = self.at(room.t)
        (cx, eyes), (_, crown), (_, feet) = (room.pixel(x, y, self.z) for y in (EYES, TALL, 0.0))
        wide = 0.5 / self.z * F
        return Person((round(cx - wide / 2), round(crown), round(wide), round(min(H, feet) - crown)), (cx, eyes), "face",
                      {"shoulders": room.pixel(x, NECK, self.z), "hips": room.pixel(x, HIPS, self.z)}, 0.95, 0.9)


def legs(p, down=0.0):
    """Hidden down to the elbows: a box that begins there, no head, and hips that are taken to
    be lower than they are, by a share of their height."""
    x, y, w, h = p.bbox
    (hx, hy), cut = p.body["hips"], round(0.35 * h)
    return replace(p, bbox=(x, y + cut, w, h - cut), head=None, head_from="", body={"hips": (hx, hy + down * h)}, sure=0.2, score=0.8)


def during(a, b, what):
    """what(person) from a to b seconds, all of them before and after."""
    return lambda p, t: (what(p) if a <= t < b else p)


class AtOnce:
    """A worker that has answered by the next tick, or when `slow` seconds are over."""

    def __init__(self, room, slow=0.0):
        self.room, self.slow, self.waiting = room, slow, []

    def submit(self, fn, *a):
        f, answer = Future(), None
        try:
            answer = f.set_result, fn(*a)
        except Exception as exc:
            answer = f.set_exception, exc
        self.waiting.append((self.room.t + self.slow, answer))
        self.answer()
        return f

    def answer(self):
        while self.waiting and self.room.t >= self.waiting[0][0] - 1e-9:
            say, what = self.waiting.pop(0)[1]
            say(what)

    def shutdown(self, **k):
        pass


class Plain:
    """The finder without the pose model: boxes, and no heads."""
    available, _imgsz, model_name = True, 416, "plain"

    def __init__(self, room):
        self.room = room

    def detect(self, frame):
        self.room.looks.append((self.room.t, frame.shape[1]))
        return [p.bbox for p in self.room.found(frame)]


class Room:
    """The slider, the head on it, the people, and the loop that follows the first of them.

    run: (from mm, to mm, when) for the slider, at 100 mm/s; drag: px/s, where the fast
    tracker goes with whatever it has taken hold of; walls: what the finder sees where
    nobody is: a function of the room and of how wide the part is that it is shown."""
    kind_name, model_name, available, _imgsz = "stand-in", "stand-in", True, 416

    def __init__(self, *people, run=None, drag=0.0, walls=lambda room, wide: [], slow=0.0, plain=False, loop=None):
        self.people, self.run_, self.drag, self.walls = people, run, drag, walls
        self.t, self.start = 0.0, 1000.0 if loop is None else loop._clock()
        self.pan, self.tilt = [0.0, 0.0], [0.0, 0.0]            # degrees and deg/s: right, down
        self.want, self.sent, self.looks, self.rounds = [0.0, 0.0], [], [], 0
        self.active, self.box, self.jump, self.fail = False, None, (0, 0), False
        self.answers, self.pictures, self.last = True, True, None
        self.state_ = MountState_(1)
        self.state_.has_slider = True
        self.pan[0] = math.degrees(math.atan2(self.people[0].at(0) - self.rail()[0] / 1000, people[0].z))
        self.tilt[0] = math.degrees(math.atan2(HIGH - EYES, people[0].z)) + math.degrees(math.atan(H / 6 / F))
        self.loop = lp = tl.TrackingLoop(self, self, detector=Plain(self) if plain else self)
        lp._timer.stop()
        lp._clock = lp._claim._now = lambda: self.start + self.t
        lp._picture_at = self.start
        for pool in (lp._detect_exec, lp._track_exec):
            pool.shutdown()
        lp._detect_exec, lp._track_exec, lp._tracker = AtOnce(self), AtOnce(self, slow), self
        lp.set_pt_presets(lambda m: HEAD)
        lp.set_sl_presets(lambda m: SLIDER)
        lp.set_target(0.0, -H / 6)
        lp.follow.see(FOCAL, UHD)
        if loop is not None:
            lp._glides = loop._glides                           # one that knows a slide already
        self.over = []
        lp.tracking_lost.connect(self.over.append)

    # -- where things are
    def rail(self):
        """mm, and is it moving?"""
        if self.run_ is None:
            return 650.0, False
        a, b, when = self.run_
        far, v, acc = abs(b - a), 100.0, 40.0
        t, whole = self.t - when, far / v + v / acc
        if t <= 0 or t >= whole:
            return (a if t <= 0 else b), False
        up = v / acc
        gone = (acc * t * t / 2 if t < up else far - acc * (whole - t) ** 2 / 2 if t > whole - up else v * (t - up / 2))
        return a + math.copysign(gone, b - a), True

    @property
    def end(self):
        return self.run_[2] + abs(self.run_[1] - self.run_[0]) / 100.0 + 2.5

    def pixel(self, x, y, z):
        across = math.atan2(x - self.rail()[0] / 1000, z) - math.radians(self.pan[0])
        down = math.atan2(HIGH - y, z) - math.radians(self.tilt[0])
        return W / 2 + math.tan(across) * F, H / 2 + math.tan(down) * F

    # -- the mount, for the loop
    def state(self, m):
        return self.state_

    def ask_position(self, m):
        if self.answers:
            mm, going = self.rail()
            self.state_.position = PositionPayload(0.0, 0.0, mm, 0, 1 << Axis.SLIDER if going else 0)
            self.state_.position_at = self.start + self.t

    def send_mc_pc_track(self, cam, on):
        pass

    def send_jog(self, mount, pan, tilt, slider, zoom, pt_preset=None, sz_preset=None, axis_mask=0x0F):
        self.sent.append((self.t, pan, tilt))
        for i, jog in enumerate((pan, -tilt)):
            self.want[i] = math.copysign(law.jog_expo(abs(jog) / 1000) * HEAD[-1][0], jog)
            if not jog:
                (self.pan, self.tilt)[i][1] = 0.0

    # -- the camera
    def get_frame(self):
        if self.pictures or self.last is None:
            self.last = ground(W, H)
        return self.last.copy()

    @property
    def frames_grabbed(self):
        if self.pictures:
            self.grabbed = self.t
        return self.grabbed

    # -- the finder: of two that nearly cover each other it has the nearer one
    def found(self, frame=None):
        wide = W if frame is None else frame.shape[1]
        out = []
        for one in sorted(self.people, key=lambda q: q.z):
            p = one.shows(one.whole(self), self.t)
            if p is not None and all(overlap(p.bbox, q.bbox) < 0.45 for q in out):
                out.append(p)
        out += self.walls(self, wide)
        return out if frame is None else in_part(out, frame)

    def detect_people(self, frame):
        self.looks.append((self.t, frame.shape[1]))
        self.rounds += frame.shape[1] == W
        return self.found(frame)

    # -- the fast tracker
    def init(self, frame, bbox, kind=None):
        x, y, w, h = bbox
        self.box, self.active = [x + w / 2, y + h / 2, w, h], True
        self.me = self.people[0].whole(self).head
        return True

    def update(self, frame):
        if self.fail:
            self.active = False
            return TrackResult(False, 0, 0, None)
        now = self.people[0].whole(self).head
        step = [b - a for a, b in zip(self.me, now)] if self.people[0].grip(self.t) else [self.drag / 30, 0.0]
        self.me = now
        self.box[0] += step[0] + self.jump[0]
        self.box[1] += step[1] + self.jump[1]
        self.jump = (0, 0)
        cx, cy, w, h = self.box
        return TrackResult(True, 0, 0, (int(cx - w / 2), int(cy - h / 2), int(w), int(h)))

    def stop(self):
        self.active = False

    # -- time
    def pick(self):
        self.loop._people = self.loop._detect_fn(self.get_frame())
        self.looks, self.rounds = [], 0
        assert self.loop.select_person(self.people[0].whole(self).bbox)
        return self

    def tick(self):
        """One picture on: how things are now."""
        for _ in range(5):
            for i, ax in enumerate((self.pan, self.tilt)):
                most = HEAD[-1][1] / 150
                ax[1] += max(-most, min(most, self.want[i] - ax[1]))
                ax[0] += ax[1] / 150
        self.t += 1 / 30
        self.loop._detect_exec.answer()
        self.loop._track_exec.answer()
        self.loop._tick()
        me = self.people[0].whole(self)
        aim = self.loop._aim_px
        return {"t": self.t, "pan": self.pan[0], "tilt": self.tilt[0], "speed": self.pan[1],
                "x": (me.head[0] - W / 2) / W, "y": (me.head[1] - H / 3) / H,
                "aim": ((aim[0] - me.head[0]) / me.bbox[3], (aim[1] - me.head[1]) / me.bbox[3]) if aim else (9.0, 9.0),
                "on": self.loop.is_tracking, "rate": self.loop._glides[0].rate, "need": self.need()}

    def need(self):
        """deg/s that keep the followed person where they are, from the slide alone."""
        def way(t):
            was, self.t = self.t, t
            a = math.degrees(math.atan2(self.people[0].at(was) - self.rail()[0] / 1000, self.people[0].z))
            self.t = was
            return a
        return (way(self.t + 0.05) - way(self.t - 0.05)) / 0.1

    def go(self, until):
        got = []
        while self.t < until - 1e-6:
            got.append(self.tick())
        return got


def most(got, key, part=None):
    return max(abs(g[key] if part is None else g[key][part]) for g in got)


def ups(got, key):
    return max(g[key] for g in got) - min(g[key] for g in got)


# ---- 1. a hidden head -----------------------------------------------------------------------
print("1. a head hidden by a lamp, the rest of them in sight:")
LAMP = (3.0, 5.5)
for name, person, drag in (
        ("the lamp before them", Somebody(shows=during(*LAMP, legs)), 0.0),
        ("and the tracker dragged along with it", Somebody(shows=during(*LAMP, legs), grip=lambda t: not LAMP[0] <= t < LAMP[1]), 60.0),
        ("and the hips taken to be lower", Somebody(shows=during(*LAMP, lambda p: legs(p, 0.09))), 0.0),
        ("shoulders in sight, the head put too low above them", Somebody(shows=during(*LAMP, lambda p: replace(
            p, head=(p.head[0], p.head[1] + 0.05 * p.bbox[3]), head_from="shoulders", sure=0.2))), 0.0),
        ("a face seen in their shoulder", Somebody(shows=during(*LAMP, lambda p: replace(
            legs(p), head=(p.head[0] - 0.08 * p.bbox[3], p.head[1] + 0.15 * p.bbox[3]), head_from="face", sure=0.8))), 0.0)):
    r = Room(person, drag=drag).pick()
    before = r.go(3.0)
    assert most(before, "x") < 0.01 and most(before, "y") < 0.01, f"{name}: not at rest before: this proves nothing"
    n = r.loop._stats.led
    got = r.go(8.0)
    down, side = most(got, "aim", 1), most(got, "aim", 0)
    assert r.loop._stats.led - n > 8, f"{name}: a head was seen all the time: this proves nothing"
    # From one look to the next it goes with the tracker, a quarter of a second.
    assert down < 0.045 and side < 0.055 + drag * 0.25 / 260, \
        f"{name}: the aim went {100 * down:.1f}% of their height up or down, {100 * side:.1f}% to the side"
    assert ups(got, "tilt") < 0.35 and ups(got, "pan") < 0.35 + 0.02 * drag and r.loop.is_tracking, \
        f"{name}: the head tilted {ups(got, 'tilt'):.1f} degrees and turned {ups(got, 'pan'):.1f}"
# Without a head to carry on, the top of what is left of them: the dive.
assert legs(r.people[0].whole(r)).bbox[1] - r.people[0].whole(r).head[1] > 0.25 * H / 2, "the lamp hides next to nothing"


def stroll(t):
    return 0.65 + 0.25 * max(0.0, min(t - 3.3, 2.0))            # half a metre in two seconds


plain = most(Room(Somebody(stroll)).pick().go(LAMP[1]), "x")
for drag in (0.0, -40.0):                                       # the lamp's way is the other way
    r = Room(Somebody(stroll, shows=during(*LAMP, legs), grip=lambda t: not drag or not LAMP[0] <= t < LAMP[1]), drag=drag).pick()
    got = r.go(LAMP[1])
    apart_ = abs(drag) + 0.25 / 2.6 * F if drag else 0.0        # px/s between the lamp and them
    assert most(got, "aim", 0) < 0.055 + apart_ * 0.25 / 260 and most(got, "aim", 1) < 0.03 and most(got, "x") < plain + 0.03, \
        f"they walked on behind the lamp, and got {100 * most(got, 'x'):.0f}% of the width off, {100 * plain:.0f}% without it; " \
        f"the aim {100 * most(got, 'aim', 0):.0f}% of their height"

# A face it is sure of, or one near where the head was: at once.
for sure, off, taken in ((0.95, 0.15, True), (0.6, 0.04, True), (0.8, 0.15, False)):
    r = Room(Somebody(shows=during(3.0, 9.0, lambda p: replace(p, head=(p.head[0], p.head[1] + off * p.bbox[3]), sure=sure)))).pick()
    r.go(3.0)
    aim = r.go(3.5)[-1]["aim"][1]
    assert abs(aim - (off if taken else 0.0)) < 0.02, \
        f"a face {100 * off:.0f}% of their height lower, {sure} sure: the aim went {100 * aim:.0f}%"
print("   the aim stays within 5 % of their height, the head within a third of a degree; not\n"
      "   led off by the lamp, by hips or shoulders seen too low, nor by a face in a shoulder;\n"
      "   it goes with them when they walk, and to a face that is sure, at once   OK")

# ---- 2. out of sight, on a moving slider --------------------------------------------------------
print("\n2. behind a pillar, on a slide:")
THERE, BACK = (1283, 36, 2.0), (36, 1283, 2.0)


def pillar(*times, x=0.65, z=2.6):
    """Hidden from .. to, again and again."""
    def now(t):
        return any(a <= t < b for a, b in times)
    return Somebody(x, z, lambda p, t: None if now(t) else p, lambda t: not now(t))


for first in (False, True):                                     # the first slide ever, and the way back
    for drag in (60.0, -60.0):                                  # twice what a pillar at a metre does
        r = Room(pillar((6.0, 9.0)), run=THERE, drag=drag).pick()
        if not first:
            r.go(r.end + 2.0)
            r = Room(pillar((6.0, 9.0)), run=BACK, drag=drag, loop=r.loop).pick()
        logged.clear()
        r.go(6.0)
        rate = r.loop._rates[0]
        away = r.go(9.0)
        what = f"{'the first slide' if first else 'the way back'}, the pillar going {'right' if drag > 0 else 'left'}"
        assert all(g["on"] for g in away) and not r.over, f"{what}: given up behind the pillar"
        late = [g for g in away if g["t"] > 7.8]                # the pull before it was let go is over
        # The first slide has not taught it all by then.
        assert all((0.3 if first else 0.7) < g["speed"] / g["need"] < 1.35 for g in late), \
            f"{what}: turned at {min(g['speed'] / g['need'] for g in late):.2f} to " \
            f"{max(g['speed'] / g['need'] for g in late):.2f} of what the slide needs"
        assert abs(away[-1]["x"]) < (0.13 if first else 0.05), f"{what}: {100 * away[-1]['x']:.0f}% off as they came out"
        gaps = [b - a for a, b in zip([t for t, *_ in r.sent if t > 6.0], [t for t, *_ in r.sent if t > 6.0][1:])]
        assert max(gaps) < 0.15, f"{what}: the mount was sent nothing for {max(gaps):.2f} s; it stops dead after half a second"
        assert away[-1]["rate"] == rate != 0.0, f"{what}: {rate:.4f} deg for a mm, and {away[-1]['rate']:.4f} after nobody was seen"
        got = r.go(r.end + 3.0)
        assert got[-1]["on"] and most(got[60:], "aim", 0) < 0.02 and abs(got[-1]["x"]) < 0.01, f"{what}: not followed again"
        asked = [math.copysign(law.jog_expo(abs(j) / 1000) * HEAD[-1][0], j) for t, j, _ in r.sent if 8.9 < t < 9.8]
        jolt = max(abs(b - a) for a, b in zip(asked, asked[1:]))
        assert first or jolt < 0.5, f"{what}: they come out, and the pan is asked to go {jolt:.1f} deg/s faster or slower at once"
        said = [m for _, m in logged if "sees them again" in m]
        assert len(said) == 1 and re.search(r"camera 1 sees them again after (2\.[89]|3\.[0-5]) s out of sight on the moving slider, "
                                            r"[-+]\d+ px across and [-+]\d+ px down from where they were", said[0]), f"{what}: {said}"
        assert r.loop._stats.dropped_unseen == 1, f"{what}: the tracker was let go {r.loop._stats.dropped_unseen} times"

# Hidden for the rest of the slide, and longer.
r = Room(pillar((6.0, 99.0)), run=THERE).pick()
got = r.go(r.end + 4.0)
gone = next((g["t"] for g in got if not g["on"]), 99.0) - r.end
assert r.over == ["lost from sight"] and 1.0 < gone < tl.MAX_LOST_S + 1.0 and got[-1]["speed"] == 0.0, \
    f"given up {gone:.1f} s after the slide: {r.over}"
r = Room(pillar((6.0, THERE[2] + 16.4)), run=THERE).pick()      # ... and back in time, after it
got = r.go(r.end + 6.0)
assert got[-1]["on"] and abs(got[-1]["x"]) < 0.07 and most(got[-30:], "aim", 0) < 0.02, "back a moment after the slide, and not found"
r = Room(pillar((4.0, 5.5), (6.5, 8.0), (9.0, 10.5)), run=THERE).pick()
got = r.go(r.end + 2.0)
assert got[-1]["on"] and most(got, "x") < 0.14 and most(got, "y") < 0.02, f"three pillars: {100 * most(got, 'x'):.0f}% off"

r = Room(Somebody(), run=THERE)                                 # in sight, and the finder misses them now and then
r.people[0].shows = lambda p, t: None if r.rounds % 3 == 0 else p
got = r.pick().go(r.end + 1.0)
assert r.loop._stats.dropped_unseen == 0 and most(got, "x") < 0.08, \
    f"missed in one round of three, and the tracker, which had them, was let go {r.loop._stats.dropped_unseen} times"

# The speed the head goes on with: from what it did, to the slide's own, in a second or so.
g = glide.Glide()
g.rate, v = -0.02, []
for k in range(91):
    v.append(g.along(k / 30, 100.0, 3.0))
assert v[0] == 3.0 and -0.4 < v[15] < 0.2 and abs(v[-1] + 2.0) < 0.05 and max(abs(b - a) for a, b in zip(v, v[1:])) < 0.4, \
    f"it went at 3 deg/s, and the slide needs -2: {[round(x, 1) for x in v[::15]]}, every half second"

# The mount says nothing more, or the picture stands still: so does the head.  An E-STOP: nothing at all.
for name, what in (("the mount's answers stop", "answers"), ("the picture stands still", "pictures")):
    r = Room(pillar((6.0, 99.0)), run=THERE).pick()
    r.go(7.5)
    assert abs(r.pan[1]) > 0.6, "not turning: this proves nothing"
    setattr(r, what, False)
    r.go(9.5)
    assert r.pan[1] == 0.0 and r.rail()[1], f"{name}, and the head still turns at {r.pan[1]:.1f} deg/s, two seconds later"
r = Room(pillar((6.0, 99.0)), run=THERE).pick()
r.go(7.5)
n = len(r.sent)
r.loop.let_go()
r.go(9.0)
assert len(r.sent) == n, f"after an E-STOP the mount was sent {r.sent[n:][:3]}"
print("   the head goes on with the slide; there they are when they come out; nothing learned\n"
      "   meanwhile; given up only after the slide; stands without the mount's word, without a\n"
      "   new picture, and after an E-STOP   OK")

# ---- 3. somebody else ---------------------------------------------------------------------------
print("\n3. somebody else before them, and beside them:")


def passing(when, v=1.2, z=1.8, stop=0.0):
    """Walks past between the camera and the person, v m/s, before them at `when`; stands
    there for `stop` seconds first."""
    def x(t):
        since = t - when
        return 0.65 + v * (min(since, 0.0) + max(0.0, since - stop))
    return Somebody(x, z)


def covered(other):
    """The followed person, behind whoever that is: the tracker goes with that one."""
    def grip(t):
        return abs(other.at(t) - 0.65) > 0.3
    return Somebody(grip=grip)


for name, run, stop, v in (("the slider standing", None, 0.0, 1.2), ("the slider standing", None, 0.0, -1.2),
                           ("the slider moving", THERE, 0.0, 1.2), ("the slider moving", THERE, 0.0, -1.2),
                           ("and stops before them", None, 6.0, 1.2)):
    other = passing(7.0, v, stop=stop)
    r = Room(covered(other), other, run=run, drag=v / other.z * F).pick()
    r.go(4.0)
    got = r.go(16.0)
    what = f"somebody walks past, {name}"
    assert got[-1]["on"] and not r.over, f"{what}: given up: {r.over}"
    if run is None:
        assert ups(got, "pan") < 0.3 and ups(got, "tilt") < 0.3, \
            f"{what}: and takes the head {ups(got, 'pan'):.1f} degrees along, {ups(got, 'tilt'):.1f} up or down"
    assert most(got, "x") < 0.08 and most(got[-30:], "aim", 0) < 0.02, \
        f"{what}: the person got {100 * most(got, 'x'):.0f}% off"
    assert r.loop._stats.company == 1, f"{what}: {r.loop._stats.company} others counted"

for name, other, run in (("beside them all the time", Somebody(1.35), THERE),
                         ("beside them, hidden as well, who comes out first",
                          Somebody(1.28, shows=lambda p, t: None if 6.5 < t < 7.6 else p), THERE),
                         ("who turns up further off than they can have walked", Somebody(1.9, shows=lambda p, t: p if t > 6.0 else None), None)):
    r = Room(pillar((6.0, 7.6 if run is None else 9.0)), other, run=run, drag=150.0).pick()
    got = r.go(15.0)
    assert got[-1]["on"] and most(got, "x") < 0.1 and most(got[-30:], "aim", 0) < 0.02, \
        f"hidden, and somebody {name}: the person {100 * most(got, 'x'):.0f}% off, the aim " \
        f"{100 * most(got[-30:], 'aim', 0):.0f}% of their height away from them"

# Somebody new where they could have walked to by then: with others about, that says nothing.
r = Room(pillar((6.0, 7.7), x=0.75), Somebody(-0.3), Somebody(1.85, shows=lambda p, t: p if t > 7.0 else None), drag=0.0).pick()
r.go(6.0)
r.fail = True
r.go(7.7)
r.fail = False
got = r.go(12.0)
assert got[-1]["on"] and most(got[-30:], "aim", 0) < 0.02 and most(got, "x") < 0.08, \
    "hidden for 1.7 s, and somebody new, a metre away, is taken for them, with a third one in the picture"

# First their head is hidden, then all of them, and they come out a step to the side: where the
# head was is what they are looked for by, not the top of the legs.
r = Room(Somebody(lambda t: 0.65 + 0.7 * max(0.0, min(t - 4.0, 1.0)), shows=lambda p, t: legs(p) if 3.0 <= t < 4.0 else None if 4.0 <= t < 5.0 else p),
         Somebody(-0.6)).pick()
r.go(4.0)
r.fail = True
r.go(5.0)
r.fail = False
got = r.go(9.0)
assert got[-1]["on"] and most(got[-30:], "aim", 0) < 0.02, "out from behind it a step to the side, and not found"

# Behind a wall, and out again on the other side: the only one there is, they are found.
r = Room(Somebody(lambda t: 0.65 + 0.8 * max(0.0, min(t - 5.0, 1.8)), shows=lambda p, t: None if 5.1 < t < 6.8 else p,
                  grip=lambda t: not 5.1 < t < 6.8)).pick()
got = r.go(12.0)
assert got[-1]["on"] and abs(got[-1]["x"]) < 0.07, f"walked behind a wall, and out again 1.4 m on: {r.over}"

# Who is who: the rules by themselves.
def stands(x, y=100.0, head=True, w=40, h=130):
    return Person((round(x - w / 2), round(y - 10), w, h), (x, y) if head else None, "face" if head else "")


me, you = stands(300.0), stands(345.0)
c = Company(me, 0.0)
c.note(0.0, [me, you], me, me, 0.0)
assert [o.person for o in c.others] == [you]
for k in range(1, 6):                                           # both walk on, past each other
    a, b = stands(300.0 + 9 * k), stands(345.0 - 9 * k)
    free = c.free(0.2 * k, [b, a])
    assert free == [a], f"passing each other, {0.2 * k:.1f} s on: free are {free}"
    c.note(0.2 * k, free, a, a, 0.0)
hides = stands(300.0)
assert c.free(1.2, [hides]) == [], "of the two only one is found, where the other one was going, and it is taken for the followed person"
c.note(1.2, [], None, None, 60.0)
assert c.before(1.3, (300.0, 100.0)) and not c.before(1.3, (400.0, 100.0)) and not c.before(1.8, (300.0, 100.0)), \
    "who stands before what, and for how long that holds"
c.note(6.3, [], None, None, 60.0)
assert not c.others, "somebody not seen for five seconds is still about"
c = Company(me, 0.0)
c.note(0.0, [me], me, me, 0.0)
c.note(0.2, [stands(480.0), stands(330.0)], None, None, 90.0)
assert [o.person.head[0] for o in c.others] == [480.0], "whoever may be them is somebody else, or whoever cannot be them is not"
c = Company(me, 0.0)
c.note(0.0, [me, stands(302.0, w=30, h=60)], me, me, 0.0)
assert not c.others, "a second box on the followed person is somebody else"
c = Company(me, 0.0)
c.note(0.0, [me, you], me, me, 0.0)
c.note(0.2, c.free(0.2, [me, stands(322.0)]), me, me, 0.0)
assert c.free(0.4, [stands(301.0)]) == [stands(301.0)], "somebody passes behind them, hidden by them, and is given their place"
c = Company(me, 0.0)
c.note(0.0, [me, stands(420.0)], me, me, 0.0)
assert c.free(0.2, [stands(368.0)]) == [stands(368.0)], "more than their own width from where they were a moment ago, and it is still somebody else"
low = stands(300.0, 130.0, head=False)                          # half hidden: the top of the box says little
assert c.free(0.2, [low]) == [low]
assert (overlap((0, 0, 10, 10), (0, 0, 10, 10)), overlap((0, 0, 10, 10), (20, 0, 10, 10))) == (1.0, 0.0) \
    and abs(overlap((0, 0, 10, 10), (5, 0, 10, 10)) - 1 / 3) < 1e-9 and inside((0, 0, 10, 10), (2, 2, 4, 4)) == 1.0
print("   whoever walks past does not take the camera along, standing or sliding; stops before\n"
      "   them: waited for; beside them, or new and too far off: not taken for them   OK")

# ---- 4. a closer look -----------------------------------------------------------------------------
print("\n4. a closer look:")
r = Room(Somebody()).pick()
r.go(6.0)
assert len(r.looks) > 20 and all(wide == W for _, wide in r.looks), "they are in plain sight, and it looks closer"


def faint(p, t):
    """Over a table: too little for the finder, unless it looks closer."""
    return replace(p, score=0.4) if 4.0 <= t < 9.0 else p


class Closer(Room):
    """The finder sees somebody faint only in a part of the picture, and is sure of them there."""

    def found(self, frame=None):
        out = super().found(frame)
        if frame is None:
            return out
        if frame.shape[1] == W:
            return [p for p in out if p.score > 0.45]
        return [replace(p, score=0.85) if p.score == 0.4 else p for p in out]


for run in (None, THERE):
    r = Closer(Somebody(shows=faint, grip=lambda t: not 4.0 <= t < 9.0), run=run, drag=120.0).pick()
    got = r.go(12.0)
    closer = [t for t, wide in r.looks if wide < W]
    assert got[-1]["on"] and most(got, "aim", 0) < 0.1 and most(got, "x") < 0.08, \
        f"hardly to be seen over a table: {100 * most(got, 'aim', 0):.0f}% of their height off, {r.over}"
    assert closer and 4.0 <= min(closer) and max(closer) < 9.3 and len(closer) < 40, f"looked closer at {closer}"
    assert r.loop._stats.closer.count(True) > 15, r.loop._stats.closer


def wall(x, y, wide=36, score=0.9):
    """Somebody whom the finder sees in the wall."""
    return Person((round(x - wide / 2), round(y - 8), wide, 130), (x, y), "face", {}, 0.95, score)


where = (W / 2, H / 3)
near, far_ = (where[0] + 25, where[1]), (where[0] + 95, where[1])
for name, seen, taken in (
        ("for a moment", lambda room: [wall(*near)] if room.rounds == 27 else [], False),
        ("now and then", lambda room: [wall(*near)] if room.rounds in (27, 29) else [], False),
        ("here and there", lambda room: [wall(near[0] - 90 * (room.rounds % 2), near[1])] if room.t > 5.6 else [], False),
        ("not surely", lambda room: [wall(*near, score=0.6)] if room.t > 5.6 else [], False),
        ("twice running", lambda room: [wall(*near)] if room.t > 5.6 else [], True)):
    r = Room(pillar((5.0, 99.0)), walls=lambda room, wide, seen=seen: seen(room)).pick()
    r.go(11.0)
    assert r.loop.is_tracking == taken, f"hidden, and somebody seen in the wall {name}: {'given up' if taken else 'followed'}"
for name, at, wide, taken in (("near where they were", near, W, True), ("further off", far_, W, False)):
    r = Room(pillar((5.0, 99.0)), walls=lambda room, w, at=at: [wall(*at)] if room.t > 5.6 and w < W else []).pick()
    r.go(11.0)
    assert r.loop.is_tracking == taken, f"seen in the closer look alone, {name}: {'given up' if taken else 'followed'}"
r = Room(pillar((5.0, 6.2)), plain=True).pick()
r.go(5.0)
r.fail = True
r.go(6.2)
r.fail = False
r.go(9.0)
assert all(wide == W for _, wide in r.looks) and r.loop.is_tracking, \
    f"without the pose model: looked closer, for a head there is none of, or did not find them again: {r.over}"
# Back just before they would be given up: they are seen once, and get the second look first.
for back in (6.55, 6.59, 6.63, 6.67, 6.71, 6.75):               # lost at 5.03, for two seconds
    r = Room(pillar((5.0, back))).pick()
    r.go(5.0)
    r.fail = True
    r.go(back)
    r.fail = False
    assert r.go(back + 1.0)[-1]["on"], f"lost for {back - 5.0:.2f} s, seen again, and given up before the next look"
print("   not while they are in plain sight; over a table they are followed by it, standing or\n"
      "   sliding; a wall that looks like somebody for a moment, here and there, or away from\n"
      "   where they were, is nobody   OK")

# ---- 5. the tracker's leaps --------------------------------------------------------------------------
print("\n5. the tracker's leaps:")
r = Room(Somebody()).pick()
r.go(3.0)
n = r.loop._stats.hops
r.go(3.02)
r.jump = (100, 0)
got = r.go(4.0)
assert r.loop._stats.hops == n + 1 and most(got, "aim", 0) < 0.02 and ups(got, "pan") < 0.2 and got[-1]["on"], \
    f"the tracker leapt 100 px, and the aim went {100 * most(got, 'aim', 0):.0f}% of their height with it"
for name, v, slow in (("at a brisk walk", 2.0, 0.0), ("at a run", 3.5, 0.0), ("at a run, on a slow computer", 3.0, 0.12)):
    r = Room(Somebody(lambda t: 0.65 + v * max(0.0, min(t - 3.0, 0.5)), 3.5), slow=slow).pick()
    got = r.go(8.0)
    assert r.loop._stats.hops == 0 and got[-1]["on"], f"somebody {name}: taken for a leap {r.loop._stats.hops} times, {r.over}"
print("   not followed, and they are found again; a run is none, on a slow computer either   OK")

# ---- 6. what is said of it -----------------------------------------------------------------------------
print("\n6. in the picture and in the log:")
r = Room(pillar((6.0, 9.0)), run=THERE, drag=60.0).pick()
shown = []
r.loop.frame_ready.connect(lambda pic: shown.append((r.t, tuple(int(v) for v in pic[
    max(0, min(H - 1, r.loop._selected_bbox[1] + 40)), max(0, min(W - 1, r.loop._selected_bbox[0]))]))))
r.go(12.0)
GREEN, GREY = (80, 210, 80), (165, 165, 165)
assert {c for t, c in shown if t < 6.0 or t > 9.8} == {GREEN}, "in sight, and the box is not green"
assert {c for t, c in shown if 7.0 < t < 9.0} == {GREY}, "out of sight, and the box is not grey"
q = Room(pillar((6.0, 9.0)), run=THERE, drag=60.0).pick()
q.go(5.9)
was = [a - b for a, b in zip(q.loop._aim_px, q.loop._selected_bbox)]
q.go(8.0)
now = [a - b for a, b in zip(q.loop._aim_px, q.loop._selected_bbox)]
assert max(abs(a - b) for a, b in zip(was, now)) <= 2, f"the cross was {was} px into the box, and out of sight it is {now}"
assert q.loop._selected_bbox == q.loop._last_seen.bbox, "the box is not where they were last seen"
logged.clear()                                                  # their legs come into sight before their head does
Room(Somebody(shows=lambda p, t: p if not 6.0 <= t < 9.5 else None if t < 8.6 else legs(p)), run=THERE).pick().go(10.0)
line = next(m for _, m in logged if "sees them again" in m)
assert abs(int(re.search(r"([+-]\d+) px down", line)[1])) < 15, f"the top of their legs is taken for their head: {line}"
logged.clear()
r.loop._stats.tracking_ticks = 1
r.loop._report_timing()
line = next(m for _, m in logged if m.startswith("CV TIMING"))
m = re.search(r"head seen (\d+), led while hidden (\d+); looked closer (\d+) times, found somebody (\d+); "
              r"(\d+) trackers jumped off them; at most (\d+) other people", line)
assert m and int(m[1]) > 30 and [int(m[i]) for i in (2, 4, 5, 6)] == [0, 0, 0, 0] and 10 < int(m[3]) < 16, line
assert (r.loop._stats.heads, r.loop._stats.led, r.loop._stats.closer, r.loop._stats.hops, r.loop._stats.company) == (0, 0, [], 0, 0), \
    "the counters go on from one line to the next"

r = Room(Somebody()).pick()
r.go(1.0)
real, faults = r.loop._company.free, iter(range(99))
r.loop._company.free = lambda *a: 1 / 0
logged.clear()
r.go(3.0)
assert [lv for lv, _ in logged] == ["WARNING"] and "a detection failed" in logged[0][1] and r.loop.is_tracking, \
    f"an error in every round for two seconds: {logged[:3]}"
r.loop._company.free = lambda *a: {}[next(faults)]              # another one every time
r.go(12.0)
assert len(logged) == 20, f"forty different errors, and {len(logged)} lines"
r.loop._company.free = real
r.go(13.0)
assert r.loop.is_tracking and r.loop._clock() - r.loop._confirmed_at < 0.3, "and then it does not go on"
print("   the box grey while nobody is seen, green again; one line when they are back; the\n"
      "   counters in the CV TIMING line; an error once, and never more than twenty   OK")

print("\nALL CHECKS PASSED")
