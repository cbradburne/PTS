"""CV Track lets go of a mount as it should: gently, in time, and for good.

A jog of nothing stops the Teensy's motors dead, whatever their speed, and so
does its jog watchdog, half a second after the last jog it heard.  At the speeds
a wide shot needs (2026-12-26, follow_law.py) either is a jolt in the picture.
And a mount that is still sent jogs when nobody is there to be followed turns
on for as long as they come.

WHAT THIS TEST IS PROTECTING.

  the last jog           Stop Tracking and a change of camera send a turning mount
                         one last jog, the smallest there is, for the head alone,
                         at the preset it was turning at: it slows down until its
                         watchdog stops it.  A standing one is told to stand still,
                         all four axes, and so is a turning one when somebody
                         else's command comes next, or the window closes.  Then the
                         hub hears that the camera is free, and nothing follows
  after an E-STOP        nothing is sent, not even a stop; picked again, the mount
                         is known to stand
  another start          a pick, and a change of camera, bring the person to the
                         target straight away, hold box or not, and say the first
                         stop even when there is nothing else to say
  a moment's loss        nothing is sent, and it carries on; every time
  a loss                 slowed down after LOST_STOP_S, one stop, looked for until
                         MAX_LOST_S, and only then, at rest, given up, saying why;
                         somebody else picked meanwhile gets the whole time again
  a tracker slow to say  the mount's watchdog counts from its last jog: slowed down
                         before that, however late the tracker's answer is
  a picture that stands  a capture card pulled out leaves its last frame behind,
  still                  with the person in it, found by the detector for ever:
                         stopped, and given up; not for a camera slower than the loop
  another camera's       never reached, however far the mount turns, to and fro or
  picture                lost on the way: given up before its cables wind; people who
                         are reached again and again are followed right round

The loop's own ticks, thirty a second of a simulated clock; the detector and the
tracker are stand-ins that answer at once.

Run directly, or via tools/run_tests.sh with the rest.
"""
import logging
import os
import pathlib
import re
import sys
from concurrent.futures import Future

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from PyQt6.QtWidgets import QApplication                        # noqa: E402

from cv_picture import ground, in_part                          # noqa: E402

app = QApplication.instance() or QApplication([])

import cv.tracking_loop as tl                                   # noqa: E402
from cv.tracker import Person, TrackResult                      # noqa: E402

tl.TRACK_SCALE = 1.0                  # boxes in this test's own pixels
W, H = 1280, 720
BENCH = ((1, 1), (10, 5), (20, 10), (30, 15))         # the mount's four speeds: deg/s, deg/s^2
WATCHDOG_S = min(int(re.search(r"JOG_WATCHDOG_MS = (\d+);", (REPO / "firmware" / build / "MountMotion.cpp").read_text())[1])
                 for build in ("teensy41_mount", "teensy41_mount_ts3")) / 1000

logged = []


class Keep(logging.Handler):
    def emit(self, record):
        logged.append(record.getMessage())


logging.getLogger("cv.tracking_loop").addHandler(Keep())
logging.getLogger("cv.tracking_loop").setLevel(logging.INFO)


class Dial:
    active_pt_preset, active_sl_preset = 2, 3
    has_slider = False                       # with one: test_cv_slide.py


class Mounts:
    """What the loop sends, in order, with the time it went."""

    def __init__(self):
        self.sent, self.now = [], lambda: 0.0

    def state(self, m):
        return Dial()

    def send_mc_pc_track(self, cam, on):
        self.sent.append((self.now(), "claim", cam, on))

    def send_jog(self, mount, pan, tilt, slider, zoom, pt_preset=None, sz_preset=None, axis_mask=0x0F):
        self.sent.append((self.now(), "jog", mount, pan, tilt, slider, zoom, pt_preset, sz_preset, axis_mask))


class Camera:
    """Its picture; fps: how many a second, 0 stands still, None says nothing about it."""

    def __init__(self):
        self.fps, self.now, self.grabbed, self.at = 60.0, lambda: 0.0, 0.0, 0.0

    def get_frame(self):
        t = self.now()
        self.grabbed, self.at = self.grabbed + (self.fps or 0) * (t - self.at), t
        return ground(W, H)

    def __getattr__(self, name):
        if name == "frames_grabbed" and self.__dict__["fps"] is not None:
            return int(self.__dict__["grabbed"] + 1e-6)
        raise AttributeError(name)


class Tracker:
    """Has the person where `box()` says; None: loses them, or cannot take them on."""
    kind_name = "stand-in"

    def __init__(self, box):
        self.box, self.active, self.takes = box, False, True

    def init(self, frame, bbox, kind=None):
        self.active = self.takes
        return self.takes

    def update(self, frame):
        b = self.box()
        self.active = b is not None
        return TrackResult(b is not None, 0, 0, b)

    def stop(self):
        self.active = False


class Detector:
    available, _imgsz, model_name = True, 320, "stand-in"
    people = ()

    def detect_people(self, frame):
        return in_part(self.people, frame)


class AtOnce:
    """A worker that has answered by the next tick, or when `slow` seconds are over."""

    def __init__(self):
        self.now, self.slow, self.waiting = lambda: 0.0, 0.0, []

    def submit(self, fn, *a):
        f = Future()
        self.waiting.append((self.now() + self.slow, f, fn, a))
        self.answer()
        return f

    def answer(self):
        for job in [j for j in self.waiting if self.now() >= j[0] - 1e-9]:
            self.waiting.remove(job)
            job[1].set_result(job[2](*job[3]))

    def shutdown(self, **k):
        pass


def person(x, y=222.0):
    """Somebody whose head is there, a box of 80 by 300 under it."""
    return Person((int(x) - 40, int(y) - 22, 80, 300), head=(float(x), float(y)), head_from="face")


class Run:
    """A loop, its clock, and somebody at a head's distance off the target, in pixels."""

    def __init__(self, x=0.0, y=0.0, hold=0.06, presets=BENCH, lens=25):
        self.t = 1000.0
        self.mounts, self.camera, self.detector, self.workers = Mounts(), Camera(), Detector(), AtOnce()
        self.camera.at = self.t
        self.off, self.seen, self.held = (x, y), True, True       # in the detector's and the tracker's eyes
        self.loop = lp = tl.TrackingLoop(self.mounts, self.camera, detector=self.detector)
        lp._timer.stop()
        lp._clock = self.mounts.now = self.camera.now = self.workers.now = lambda: self.t
        lp._claim._now = lp._clock
        lp._picture_at = self.t
        lp._detect_exec.shutdown()
        lp._track_exec.shutdown()
        lp._track_exec, lp._detect_exec = self.workers, AtOnce()
        lp._tracker = Tracker(lambda: self.person.bbox if self.held else None)
        lp.set_pt_presets(lambda m: presets)
        lp.set_hold(hold)
        lp.set_target(0.0, -H / 6)
        lp.follow.see(lens)
        self.over, self.active = [], []
        lp.tracking_lost.connect(self.over.append)
        lp.tracking_active.connect(self.active.append)

    @property
    def person(self):
        return person(W / 2 + self.off[0], H / 2 - H / 6 + self.off[1])

    def pick(self):
        self.look()
        self.loop._people = [self.person]
        return self.loop.select_person(self.person.bbox)

    def look(self):
        self.detector.people = [self.person] if self.seen else []

    def run(self, secs, each=None):
        """That long; what was sent meanwhile.  each(seconds since): before every tick."""
        n, start = len(self.mounts.sent), self.t
        while self.t < start + secs - 1e-6:
            self.t += 1 / 30
            if each:
                each(self.t - start)
            self.look()
            self.workers.answer()
            self.loop._tick()
        return self.mounts.sent[n:]

    def walk(self, x, secs=1.0):
        """Across the picture to there, in that time: a person does not jump."""
        x0, y = self.off

        def step(since):
            self.off = (x0 + (x - x0) * min(1.0, since / secs), y)
        return self.run(secs, step)

    def follow(self, secs=1.0):
        """Picked and followed so long; what the last jog was."""
        assert self.pick()
        sent = jogs(self.run(secs))
        assert sent, "somebody picked, and the mount was sent nothing"
        return sent[-1]

    @property
    def speeds(self):
        return [r.at(self.t) for r in self.loop._ramps]


def jogs(sent):
    return [s for s in sent if s[1] == "jog"]


def first(sent):
    assert jogs(sent), "nothing was sent"
    return jogs(sent)[0]


def gentle(mount, pan, tilt):
    """The smallest jog, for the head alone, at the mount's fastest preset, which is the fourth."""
    return ("jog", mount, pan, tilt, 0, 0, 4, None, 0x03)


def still(mount):
    """A stop for all four axes, at the speeds the mount's dials have."""
    return ("jog", mount, 0, 0, 0, 0, 2, 3, 0x0F)


def rest(sent):
    """Slowing down on the smallest jog, one stop, nothing after: when it began."""
    j = jogs(sent)
    assert j and [abs(s[3]) <= 1 and abs(s[4]) <= 1 for s in j] == [True] * len(j) and \
        [s[3:5] == (0, 0) for s in j] == [False] * (len(j) - 1) + [True], \
        f"not slowed down to one stop: {[(round(s[0] - 1000, 2), s[3:5]) for s in j]}"
    assert all(b[0] - a[0] < 0.11 for a, b in zip(j, j[1:])), \
        f"slowing down, it paused: {[round(b[0] - a[0], 2) for a, b in zip(j, j[1:])]}"
    return j[0][0]


# ---- 1. the last jog ---------------------------------------------------------------
print("1. the last jog:")
for off, last in (((300, 150), (1, -1)), ((-300, -150), (-1, 1))):
    r = Run(*off)
    j = r.follow()
    assert j[3] * last[0] > 100 and j[4] * last[1] > 100 and min(map(abs, r.speeds)) > 4, \
        f"not turning, so this proves nothing: {j}, {r.speeds}"
    n = len(r.mounts.sent)
    r.loop.stop_tracking()
    assert [s[1:] for s in r.mounts.sent[n:]] == [gentle(1, *last), ("claim", 1, False)], \
        f"Stop Tracking while it turned: {r.mounts.sent[n:]}: one last jog, the smallest, and " \
        "then the camera is free"
    assert r.active == [True, False] and not r.loop.is_tracking and r.run(3.0) == [], \
        f"stopped, and sent more: {r.mounts.sent[n + 2:]}"
    r.loop.shutdown()
    assert len(r.mounts.sent) == n + 2, f"closed with nobody followed, and sent {r.mounts.sent[n + 2:]}"

for name, off, how in (("somebody else's command next", (300, 0), lambda lp: lp.stop_tracking(at_once=True)),
                       ("the window closed", (300, 0), lambda lp: lp.shutdown()),
                       ("standing", (0, 0), lambda lp: lp.stop_tracking())):
    r = Run(*off)
    r.follow(3.0 if name == "standing" else 1.0)
    n = len(r.mounts.sent)
    how(r.loop)
    assert [s[1:] for s in r.mounts.sent[n:]] == [still(1), ("claim", 1, False)], \
        f"{name}: {r.mounts.sent[n:]}: a stop for all four axes, and then the camera is free"

# Given up, and closed before the next tick could say that the camera is free.
r = Run(0, 0)
r.follow(1.0)
r.loop._give_up("lost from sight")
r.loop.shutdown()
assert r.mounts.sent[-1][1:] == ("claim", 1, False), f"closed, and the hub still has it as CV Track's: {r.mounts.sent[-1]}"

# An E-STOP: nothing at all, and the mount stands.
r = Run(300, 150)
r.follow()
n = len(r.mounts.sent)
r.loop.let_go()
assert [s[1:] for s in r.mounts.sent[n:]] == [("claim", 1, False)] and r.active == [True, False], \
    f"after an E-STOP the mount was sent {r.mounts.sent[n:]}"
assert r.run(2.0) == [] and not r.loop._tracker.active and r.loop._aim_px is None, "let go, and it goes on"
r.off = (0, 0)
r.pick()
sent = jogs(r.run(0.5))
assert [s[1:] for s in sent] == [gentle(1, 0, 0)], \
    f"picked again where the mount stands, it was taken to be turning still: {sent}"
print("   turning: one last smallest jog for the head; standing, or somebody else's turn: a\n"
      "   stop; then the camera is free, and nothing more; an E-STOP: nothing at all   OK")

# ---- 2. another start ---------------------------------------------------------------
print("\n2. another person, another camera:")
r = Run(0, 0)
r.follow(2.0)
r.off = (50, 0)                                       # inside the box, 77 px either side
assert jogs(r.run(1.0)) == [], "moved about inside the box and the mount was sent something"
r.pick()
assert first(r.run(0.2))[3] > 1, "a new pick waited for the hold box"
r.run(6.0)
r.off = (50, 0)
r.loop.set_mount(2)
sent = r.run(0.2)
assert [s[1:] for s in sent[:2]] == [("claim", 1, False), ("claim", 2, True)] and \
    sent[2][2] == 2 and sent[2][3] > 1, f"another camera chosen, somebody 50 px off its target: {sent}"
r.off = (0, 0)
r.run(6.0)
n = len(r.mounts.sent)
r.loop.set_mount(3)
sent = jogs(r.run(1.0))
assert [s[1:] for s in jogs(r.mounts.sent[n:])] == [still(2), gentle(3, 0, 0)], \
    f"another camera, with nothing to do: {r.mounts.sent[n:]}: one stop to the old one, and one " \
    "to the new, which takes its head"
r.walk(300)
r.run(1.0)
n = len(r.mounts.sent)
r.loop.set_mount(3)
assert len(r.mounts.sent) == n, "the same camera chosen again, and it was sent something"
r.loop.set_mount(4)
sent = jogs(r.mounts.sent[n:]) + jogs(r.run(2 / 30))         # at the next jog there is
assert sent[0][1:] == gentle(3, 1, 0) and sent[1][2] == 4 and sent[1][3] > 1, \
    f"another camera chosen while the old one turned: {sent}"
assert abs(r.loop._ramps[0].turned) < 1, "the new camera begins with what the old one had turned"
r.run(1.0)
assert r.speeds[0] > 4, r.speeds
r.loop.set_mount(5)
assert r.speeds == [0.0, 0.0], f"the new camera is taken to be turning as the old one was: {r.speeds}"

# A tracker that cannot take them on: said so, and whoever was followed still is.
r = Run(300, 0)
r.loop._tracker.takes = False
assert not r.pick() and not r.loop.is_tracking and r.active == [], "a pick that failed went for a good one"
r.loop._tracker.takes = True
r.follow()
r.loop._tracker.takes = False
assert not r.pick() and r.loop.is_tracking, "a second pick that failed ended the first"
r.loop.shutdown()
print("   brought to the target straight away, box or no box; the old camera is let go gently   OK")

# ---- 3. a loss ----------------------------------------------------------------------
print("\n3. a loss:")
r = Run(300, 0)
r.follow()


def moments(times):
    """The tracker loses them, and the detector, which sees them, has them back within its
    0.2 s: what was sent while they were lost, and after."""
    lost = []
    for _ in range(times):
        r.held = False
        n = len(jogs(r.run(0.1)))
        r.held = True
        lost.append(n)
        assert all(s[3] > 1 for s in jogs(r.run(0.6))), "lost for a moment, and the mount was slowed down"
    return lost


assert max(moments(4)) <= 1 and r.loop._stats.stops == 0, \
    f"a moment's loss counted as a stop, {r.loop._stats.stops} times"

logged.clear()
r.held = r.seen = False
at = r.t
sent = r.run(tl.MAX_LOST_S - 0.1)
began = rest(jogs(sent)[1:] if first(sent)[3] > 1 else sent) - at
assert tl.LOST_STOP_S - 0.01 <= began <= tl.LOST_STOP_S + 0.1, f"lost, and slowed down after {began:.2f} s"
assert r.loop.is_tracking and r.over == [] and r.loop._stats.stops == 1, \
    f"lost for {tl.MAX_LOST_S - 0.1} s: given up {r.over}, brought to rest {r.loop._stats.stops} times"
r.held = r.seen = True                                # ... and back in time
assert all(s[3] > 1 for s in jogs(r.run(1.0))[1:]) and r.loop.is_tracking and not r.over, "back, and not followed"
moments(2)                                            # ... and the next moment's loss is one again
r.held = r.seen = False
r.run(tl.MAX_LOST_S - 0.1)
r.pick()                                              # somebody else, whom the tracker cannot hold either
r.run(1.0)
assert r.loop.is_tracking and not r.over, \
    f"somebody else picked, and given up for the time the last one was lost: {r.over}"
r.run(1.2)
assert r.over == ["lost from sight"] and not r.loop.is_tracking and r.active == [True, False], (r.over, r.active)
assert any("gave up following on camera 1: lost from sight" in l for l in logged), logged
assert r.loop._stats.gave_up == 1

# Slow to stop: given up only once it stands.
r = Run(500, 0, presets=((30, 4),) * 4)
r.follow(4.0)
assert r.speeds[0] > 9, r.speeds                      # more than two seconds to stop from
r.held = r.seen = False
r.loop.tracking_lost.connect(lambda why: r.over.append(r.speeds[0]))
sent = r.run(8.0)
assert r.over and r.over[0] == "lost from sight" and r.over[1] < 0.1 and jogs(sent)[-1][3:5] == (0, 0), \
    f"given up while the mount still turned: {r.over} (why, and deg/s)"

# Lost while it holds still: nothing to bring to rest.
r = Run(0, 0)
r.follow(2.0)
r.held = r.seen = False
assert jogs(r.run(0.25)) == [] and r.loop._stats.stops == 0, \
    f"standing, lost for a moment: brought to rest {r.loop._stats.stops} times"
print(f"   a moment's: nothing, and on it goes; slowed down after {began:.2f} s, looked for until\n"
      f"   {tl.MAX_LOST_S:.0f} s, given up at rest; another pick starts the time again   OK")

# ---- 4. a tracker slow to say it -------------------------------------------------------
print("\n4. a tracker that is slow to say it lost them:")
latest = 0.0
for answer in (0.05, 0.1, 0.2, 0.3, 0.6):
    r = Run(300, 0)
    r.follow()
    r.workers.slow = answer
    r.held = r.seen = False
    heard = jogs(r.mounts.sent)[-1][0]
    sent = jogs(r.run(3.0))
    while first(sent)[3] > 1:                         # an update that still had them
        heard = sent.pop(0)[0]
    began = rest(sent) - heard
    assert r.loop._stats.stops == 1, f"brought to rest {r.loop._stats.stops} times"
    if answer <= 0.3:
        latest = max(latest, began)
        assert began <= WATCHDOG_S - 0.05, \
            f"the answer {answer} s in coming: slowed down {began:.2f} s after the last jog; the mount " \
            f"stops dead by itself at {WATCHDOG_S}"
print(f"   slowed down {latest:.2f} s after its last jog at the latest, before the mount's own dead stop\n"
      f"   at {WATCHDOG_S:.1f} s, and without a pause   OK")

# ---- 5. a picture that stands still ------------------------------------------------------
# capture.py hands out the last frame it has for as long as it is asked: with the
# card pulled out, the person stays where they were in it, off the target.
print("\n5. a picture that stands still:")
r = Run(300, 0)
r.follow()
r.camera.fps = 0.0
at = r.t
sent = r.run(3.0)                                     # the detector finds them in it, the tracker too
moved = [s for s in jogs(sent) if s[3] > 1]
began = rest(jogs(sent)[len(moved):]) - at
assert began <= tl.LOST_STOP_S + 0.1, f"no new picture came, and it was slowed down after {began:.2f} s"
assert r.over == ["no new picture came"] and r.active == [True, False] and not r.loop.is_tracking, \
    f"no new picture came for 3 s: given up {r.over}"
rate = {}
for fps in (60.0, 25.0, 10.0, None):                  # slower than the loop's thirty, or saying nothing of it
    r = Run(300, 0)
    r.camera.fps = fps
    r.follow()
    rate[fps] = len(jogs(r.run(2.0)))
assert min(rate.values()) >= rate[60.0] - 1 > 30, f"jogs in 2 s, by the camera's pictures a second: {rate}"
print(f"   slowed down {began:.2f} s after the last new one and given up; 25 pictures a second, or a\n"
      "   camera that does not count them: followed as ever   OK")

# ---- 6. another camera's picture ---------------------------------------------------------
print("\n6. another camera's picture:")


def turned(r, secs, each=None):
    """Followed so long; how far the mount had turned by the end, or when it was given up."""
    way = [0.0, 0.0]

    def on(t):
        if each:
            each(t)
        if r.loop.is_tracking:
            for i, v in enumerate(r.speeds):
                way[i] += v / 30
    r.pick()
    r.run(secs, on)
    return way


def between(a, b, since, stay, period):
    """Where somebody is who stands at a for the first `stay` seconds of every `period`, and
    at b for the rest: a second's walk from one to the other."""
    t = since % period
    there = (1.0 if since < period else min(1.0, t)) if t < stay else max(0.0, 1.0 - (t - stay))
    return b + (a - b) * there


far = {}
for name, off, axis in (("right", (300, 0), 0), ("left", (-300, 0), 0), ("down", (0, 200), 1), ("up", (0, -200), 1)):
    for hold in (0.06, 0.0):
        r = Run(*off, hold=hold)
        way = turned(r, 60.0)[axis]
        assert r.over and "another camera's picture" in r.over[0], f"turned {way:.0f} degrees {name}: {r.over}"
        assert (345 < abs(way) < 380) if axis == 0 else (110 < abs(way) < 135), \
            f"given up only after {way:.0f} degrees {name}"
        sent = jogs(r.mounts.sent)
        assert sorted(map(abs, sent[-1][3:5])) == [0, 1] and max(map(abs, sent[-2][3:5])) > 100, \
            f"given up {name}: the last jogs {sent[-2:]}: it was to slow down first"
        far[name] = way
for name, each in (
        # The target is moved past them, so that they are never at it.
        ("to and fro, further one way than back",
         lambda r: lambda t: r.loop.set_target(0.0 if t % 10 < 7 else 600.0, -H / 6)),
        ("lost on the way, again and again",
         lambda r: lambda t: (setattr(r, "held", t % 6 < 5), setattr(r, "seen", t % 6 < 5)))):
    r = Run(300, 0)
    way = turned(r, 90.0, each(r))[0]
    assert r.over and "another camera's picture" in r.over[0] and 300 < way < 420, \
        f"{name}: {way:.0f} degrees round, given up {r.over}"
# Somebody walking round the camera is reached again and again: no such thing.
for hold in (0.06, 0.0):
    r = Run(300, 0, hold=hold)
    way = turned(r, 90.0, lambda t: setattr(r, "off", (between(300, 8, t, 6, 9), 0)))[0]
    assert r.loop.is_tracking and not r.over and way > 800, \
        f"followed {way:.0f} degrees round, back at the target every few seconds, box {hold}: {r.over}"
# ... and what the last one had turned is not the next one's.
r = Run(300, 0)
turned(r, 12.0)
before = r.loop._ramps[0].turned
assert before > 150, before
r.pick()
assert r.loop._ramps[0].turned == 0.0, "somebody else picked, and it goes on counting"
print(f"   given up after {far['right']:.0f} degrees of pan, {far['down']:.0f} of tilt, either way, to and fro or lost\n"
      "   on the way; somebody walking round the camera is followed on   OK")

print("\nALL CHECKS PASSED")
