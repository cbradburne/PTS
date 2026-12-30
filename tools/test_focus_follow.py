"""The focus trial: the lens goes along with a look-at move, so the subject stays sharp.

2026-12-30, the operator: "could you adjust the lens focus as the mount moves to keep a stored
subject in focus? I figure you have the 3D info about look-at subjects and the lens data from
the camera."  It can: pc_app/comms/focus_follow.py, opened in Camera Control > Focus trial.

Everything here runs through the app's own mount manager, against a simulated bench: a slider
with a head on it, the camera's Bluetooth queue, and a lens that behaves as the bench's 12-40 mm
did when the operator moved the Focus slider that day (dead in the nearest quarter, at infinity
from 75.6 %, the same place from either side, and it says where it is about once a second, only
when that has changed).  The simulated lens counts its distances otherwise than the app
expects, Auto Focus is a little out every time, and the subjects are not quite where their aims
say: the app has to find its way through that as it does on the real one.

WHAT THIS TEST IS PROTECTING.

  the lens's words       "171mm" and "Inf", from the camera's own reports
  a map                  made in about a minute, and right; and the lens is back where it was.
                         One that does not move is found out in seconds, one that says nothing
                         too; a report that got lost does no harm; and it ends at once when
                         somebody focuses or zooms, at an E-STOP, and when the camera goes
  what the camera means  learned from Auto Focus on subjects, better with every press; one that
                         was focused on something else does not spoil it
  a press                belongs to the subject the camera is on, and to none when it is not; one
                         made while a subject is being taught belongs to that subject; one with
                         the mount moving counts for nothing
  along a slide          the subject stays sharp from end to end, zoomed out and zoomed in, where
                         a lens that is left alone does not come near that
  between subjects       the focus goes over with the head, and does not run ahead of it or stay
                         behind, the long way round too
  left alone             nothing at all is sent while it is off, before the lens is mapped, during
                         a recall, or for a subject not known well enough at that zoom; and once
                         somebody focuses during a move, the lens is theirs until it ends
  never the mount        whatever happens, it asks the mount where it is, and nothing else
  a fault of its own     switches the trial off for that camera, once and with a line in the log;
                         the others go on, and so does the app
  the file               maps and presses are there again after a restart, and following is off;
                         a damaged file does no harm
  the log                says what the trial would have had for every press, and how a move went
  the window             opens beside the others, and says all of it in words

Run directly, or via tools/run_tests.sh with the rest.
"""
import heapq
import itertools
import json
import logging
import math
import os
import pathlib
import random
import struct
import sys
import tempfile
import time
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from PyQt6.QtWidgets import QApplication                        # noqa: E402

app = QApplication([])

import comms.focus_follow as ff                                 # noqa: E402
import comms.mount_manager as mount_manager                     # noqa: E402
from comms.protocol import (Cmd, MountFlag, MountState,         # noqa: E402
                            bmd_command, build_packet, decode_cam_status, parse_packet)

HOME = pathlib.Path(tempfile.mkdtemp(prefix="focus-"))
ff.FILE = HOME / "nobody.json"                                  # never this PC's own


class Clock:
    t = 1000.0


clock = Clock()
mount_manager.time = types.SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if k[0] != "_"})
mount_manager.time.monotonic = lambda: clock.t


class Keep(logging.Handler):
    lines: list = []

    def emit(self, r):
        self.lines.append((r.levelname, r.getMessage()))


logging.getLogger("comms.focus_follow").addHandler(Keep())
logging.getLogger("comms.focus_follow").setLevel(logging.INFO)
logging.getLogger("comms").setLevel(logging.CRITICAL)


def said(start, since=0):
    return [m for _, m in Keep.lines[since:] if start in m]


# ---- the lens and the camera --------------------------------------------------------------
class Lens:
    """The Olympus 12-40 mm on the Pocket 4K, as it was seen to behave."""

    NEAR, FROM, TO = 1000 / 40, 0.385, 0.7565       # 1000 / its nearest; where it begins and ends to move

    def __init__(self, unit=3.2, ahead=105.0, alive=True, talks=True):
        self.unit, self.ahead = unit, ahead         # what its numbers really are, in mm from the head
        self.at = self.goal = 0.66
        self.alive, self.talks = alive, talks       # does it move, and does it say where it is?
        self.zoom, self.f = 12, 2.8

    def close(self):
        """1000 / the number it is at.  Its motor has steps, about 1400 of them."""
        at = round(self.at * 1400) / 1400
        return self.NEAR * min(1.0, max(0.0, (self.TO - at) / (self.TO - self.FROM)))

    def words(self):
        c = self.close()
        return "Inf" if c < 1000 / 2600 else f"{1000 / c:.0f}mm"

    def dioptres(self):
        """How far away it is really focused, counted from the head: also where it says "Inf"."""
        c = self.close()
        return 1000 / (self.ahead + self.unit * 1000 / c) if c else 0.0

    def place_for(self, mm):
        """Where its motor has to be for something so far from the head."""
        return self.TO - (self.TO - self.FROM) * min(1.0, 1000 * self.unit / (mm - self.ahead) / self.NEAR)

    def run(self, dt):
        if self.alive:
            self.at += max(-3 * dt, min(3 * dt, self.goal - self.at))


files = itertools.count()

# The camera's words that the trial goes by.  The zoom comes twice, as a number and as a text.
WORDS = {"the name": {(12, 9)}, "the zoom": {(0, 7), (12, 11)}, "the f-number": {(0, 2)},
         "where the lens is": {(12, 12)}}


class World:
    """The bench, and the app's own mount manager on the other side of the radio."""

    DT = 0.01
    all: list = []

    def __init__(self, seed=1, zoom=12, f=2.8, invert=True, ref=(-62.61, -9.2), tilt=0.0, file=None,
                 mid=1, slider=640.0, af=0.3, ref_heard=True, turned=False, last=None, **lens):
        World.all.append(self)
        self.rnd = random.Random(seed)
        self.mid = mid
        self.lens = Lens(**lens)
        self.lens.zoom, self.lens.f = zoom, f
        self.af = af                                            # Auto Focus is out by this much of what is sharp
        self._n = itertools.count()
        self.due = []                                           # (when, n, what)
        self.air = {"up": 0.0, "down": 0.0}
        self.ears = []
        self.sent = []                                          # (when, frame) the app sent
        self.online, self.cam = True, True
        self.lose = 0                                           # so many of the camera's reports get lost,
        self.lose_answers = 0.0                                 # and this share of the mount's answers,
        self.lose_next = 0                                      # and the next so many of them
        # ---- the mount
        self.invert, self.ref, self.up = invert, ref, tilt
        self.turned = turned                                    # its pan and tilt count the other way
        self.rail = slider
        self.head = [0.0, 0.0]                                  # world pan and tilt, as the reference counts them
        self.state, self.target, self.subject = MountState.IDLE, 0xFF, 0xFF
        self.flags = MountFlag.REF_SET | MountFlag.HAS_SLIDER | MountFlag.LIMITS_SET
        self.moving = 0
        self.subjects = [None] * 8                              # (name, x, y, z, out, (pan, tilt)): out: it is
        #                                                         really so much farther; and its aim is put back
        self.job = None
        # ---- the camera's Bluetooth: one command at a time, the newest of each kind waits
        self.waiting, self.busy_until = {}, 0.0
        self.hunt = []
        self.told, self.told_t, self.look_t = None, -9.0, clock.t
        self.asleep = 0.0                                       # until then the lens does not move
        self.cached = {}
        # The app has just started, and hears this last: it comes once in 12.3 s, and got lost once.
        self.last, self.last_t = WORDS.get(last, ()), clock.t + 24.6
        if last:
            self.later(24.6, lambda: [self.camera(*k, self.cached[k]) for k in self.last])
        world = self

        class Link:
            connected, link_mode = True, "tcp"

            def on_packet(self, cb):
                world.ears.append(cb)

            def cam_ble_link(self, mount_id):
                return world.cam

            def send(self, data):
                world.sent.append((clock.t, parse_packet(data)))
                world.later(world.flies("down"), lambda p=parse_packet(data): world.heard(p))
                return True

            send_immediate = send                               # the E-STOP's way

            def __getattr__(self, name):
                if name.startswith("__"):
                    raise AttributeError(name)
                return lambda *a, **k: None

        self.file = ff.FILE = file or HOME / f"{next(files)}.json"
        self.mm = mount_manager.MountManager(Link())
        self.mm._hb_timer.stop()
        self.runs = self.mm._focus_timer.isActive()             # by itself, before anybody opens it
        self.mm._focus_timer.stop()
        self.trial = self.mm._focus
        self.trial._clock = lambda: clock.t
        self.of = self.trial.of(mid)
        # (t, rail, the lens's dioptres, the subject's; on the way from another one in between)
        self.log = []
        self.was, self.done = 0xFF, 1.0
        self.trigger = 0.0
        self.config()
        self.status()
        if ref_heard:
            self.say(Cmd.REF_CONFIRMED, struct.pack(">ff", *ref))
        for key, text in ((9, "OLYMPUS M.12-40mm F2.8"), (11, f"{zoom}mm")):
            self.camera(12, key, text.encode())
        self.camera(0, 7, struct.pack("<h", zoom))
        self.camera(0, 2, struct.pack("<h", round(2 * math.log2(f) * 2048)))
        self.run(1.5)

    # ---- the radio
    def later(self, s, what):
        heapq.heappush(self.due, (clock.t + s, next(self._n), what))

    def flies(self, way):
        """How long the next frame takes, up or down: none overtakes another."""
        self.air[way] = max(self.air[way] + 0.001, clock.t + self.rnd.uniform(0.008, 0.04))
        return self.air[way] - clock.t

    def say(self, cmd, payload):
        def arrive():
            if self.online:
                for ear in self.ears:
                    ear(parse_packet(build_packet(self.mid, cmd, payload)))
        self.later(self.flies("up"), arrive)

    def camera(self, category, parameter, data):
        self.cached[category, parameter] = data
        if (category, parameter) in self.last and clock.t < self.last_t:
            return
        self.say(Cmd.CAM_STATUS, bytes([0xFF, 4 + len(data), 0, 0, category, parameter, 5, 2]) + data)

    def just_on(self):
        """It was switched off and on, as on 2026-12-30 at 16:49:34.  Then it took the lens 5.5 s
        to say something, and here that is while it is on its way."""
        self.camera(0, 2, struct.pack("<h", -16 * 2048))
        self.lens.at = self.lens.goal = 0.2
        self.look_t, self.asleep = clock.t + 6.0, clock.t + 5.9
        self.run(0.4)

    def zoom_to(self, mm):
        self.lens.zoom = mm
        self.camera(0, 7, struct.pack("<h", mm))
        self.camera(12, 11, f"{mm}mm".encode())

    def config(self):
        self.say(Cmd.CONFIG_REPORT, bytes([0x04 | (0x02 if self.invert else 0) | (0x21 if self.turned else 0)]) + bytes(72) + bytes([40, 60])
                 + struct.pack(">hHHH", round(self.up * 10), 2, 40, 180))

    def status(self):
        self.say(Cmd.STATUS, struct.pack(">BBBBHHBBB", self.state, self.flags | (
            MountFlag.LOOK_AT_ACTIVE if self.subject != 0xFF else 0), 3, 3, 0, 0, self.target, self.subject, 0))

    def look_at_status(self):
        self.say(Cmd.LOOK_AT_STATUS, struct.pack(">fffBB", self.x(), *self.head, self.subject, self.flags))

    def list_subjects(self):
        out = b""
        for s in self.subjects:
            out += bytes([s is not None]) + (s[0] if s else "").encode().ljust(16, b"\0") + struct.pack(
                ">fff", *(s[1:4] if s else (0, 0, 0)))
        self.say(Cmd.SUBJECT_LIST, out)

    # ---- the mount
    def x(self):
        """Along the rail as subjects count it."""
        return -self.rail if self.invert else self.rail

    def raw(self):
        way = -1 if self.turned else 1
        return way * (self.head[0] - self.ref[0]), way * (self.head[1] - self.ref[1])

    def there(self, slot):
        return slot != 0xFF and self.subjects[slot] is not None

    def away(self, slot):
        """How far the subject really is from the head, mm."""
        _, x, y, z, out, _ = self.subjects[slot]
        up = math.radians(self.up)
        return math.dist((x, y, z), (self.x() * math.cos(up), self.x() * math.sin(up), 0)) + out

    def aim(self, slot, near=None):
        _, x, y, z, _, fix = self.subjects[slot]
        up = math.radians(self.up)
        dx, dy = x - self.x() * math.cos(up), y - self.x() * math.sin(up)
        pan = math.degrees(math.atan2(dx, z)) + fix[0]
        near = self.head[0] if near is None else near
        return [near + math.remainder(pan - near, 360),
                math.degrees(math.atan2(dy, math.hypot(dx, z))) + fix[1]]

    def teach(self, slot, name, x, y, z, out=0.0, fix=(0.0, 0.0), list_it=True):
        self.subjects[slot] = (name, x, y, z, out, fix)
        if list_it:
            self.list_subjects()

    def on(self, slot, rail=None, wait=1.0):
        """The slider goes there by itself, and then the subject is chosen: the camera is on it,
        and stands."""
        if rail is not None and rail != self.rail:
            self.recall(rail, *self.head, over=1.0)
            self.run(1.5)
        self.run(self.turn(slot, 60, 120, near=0.0) + wait)
        assert self.state == MountState.IDLE and self.subject == slot, (self.state, self.subject)

    def heard(self, pkt):
        if not self.online or pkt.mount_id not in (0, self.mid):
            return
        if pkt.cmd == Cmd.GET_POSITION and (self.lose_next or self.rnd.random() < self.lose_answers):
            self.lose_next = max(0, self.lose_next - 1)
            return
        if pkt.cmd == Cmd.GET_POSITION:
            pan, tilt = self.raw()
            self.say(Cmd.POSITION, struct.pack(">fffiB", pan, tilt, self.rail, 1000, self.moving))
        elif pkt.cmd == Cmd.E_STOP:
            self.job, self.moving, self.state, self.target = None, 0, MountState.IDLE, 0xFF
            self.status()
        elif pkt.cmd == Cmd.CAM_CONTROL:
            category, parameter = pkt.payload[4], pkt.payload[5]
            assert category == 0 and parameter in (0, 1), f"the trial sent the camera {category}/{parameter}"
            value = struct.unpack("<h", pkt.payload[8:10])[0] / 2048 if parameter == 0 else None
            self.waiting[parameter] = value

    def go(self, job, state, target=0xFF):
        """job(seconds since it began) -> True while it goes on, and sets rail, head and moving."""
        self.job, self.state, self.target, self.job_t = job, state, target, clock.t
        self.status()

    def slide(self, to, speed=100.0, accel=40.0, slot=None, state=MountState.LOOK_AT_MOVE, hold=True, wait=0.0):
        """The slider to `to` mm, the head kept on the subject that is chosen."""
        a, way = self.rail, math.copysign(1.0, to - self.rail)
        speed = min(speed, math.sqrt(abs(to - a) * accel))
        end = abs(to - a) / speed + speed / accel

        def job(t):
            t = max(0.0, t - wait)
            left = end - t
            if left <= 0:
                self.rail = to
            elif min(t, left) < speed / accel:
                y = accel * min(t, left) ** 2 / 2
                self.rail = a + way * y if t < left else to - way * y
            else:
                self.rail = a + way * speed * (t - speed / accel / 2)
            self.moving = 0b0111 if left > 0 else 0
            self.keep_aim(hold)
            return left > 0 or self.turning is not None
        self.turning = None
        self.go(job, state, 0xFF)
        return end + wait

    turning = None

    def keep_aim(self, hold):
        if self.turning is not None:
            t, over, start, at = self.turning
            share = min(1.0, (clock.t - t) / over)
            goal = self.aim(self.subject, near=at)
            self.done = e = share * share * (3 - 2 * share)
            self.head = [a + (b - a) * e for a, b in zip(start, goal)]
            if share >= 1.0:
                self.turning = None
        elif hold and self.subject != 0xFF:
            self.head = self.aim(self.subject)

    def turn(self, slot, v=20.0, a=10.0, long=False, near=None, say=True):
        """To another subject: by itself on a mount that stands, or along with the slide.  The
        shortest way, or the other way round, or to where its pan is nearest to `near`."""
        self.was, self.done, self.subject = self.subject if self.subject != 0xFF else slot, 0.0, slot
        goal = self.aim(slot, near=near)
        if long:
            goal[0] -= math.copysign(360, goal[0] - self.head[0])
        far = max(abs(g - h) for g, h in zip(goal, self.head))
        self.turning = (clock.t, max(1.5 * far / v, math.sqrt(6 * far / a), 0.01), self.head[:], goal[0])
        over = self.turning[1]
        if say and self.job is None:                            # it says where it is, then it goes
            self.look_at_status()
        if self.job is None:
            def job(t):
                self.moving = 0b0011
                self.keep_aim(False)
                if self.turning is None:
                    self.moving = 0
                return self.turning is not None
            self.go(job, MountState.MOVING_TO_POS)
        else:
            self.status()
        return over

    def recall(self, rail, pan, tilt, over=4.0, slot=2):
        """A stored position.  The subject stays chosen."""
        a, h, self.done = self.rail, self.head[:], 1.0

        def job(t):
            e = min(1.0, t / over)
            e = e * e * (3 - 2 * e)
            self.rail, self.head = a + (rail - a) * e, [h[0] + (pan - h[0]) * e, h[1] + (tilt - h[1]) * e]
            self.moving = 0b0111 if t < over else 0
            return t < over
        self.go(job, MountState.MOVING_TO_POS, slot)
        return over

    # ---- the camera
    def run_camera(self):
        t = clock.t
        if self.waiting and t >= self.busy_until and self.cam:
            what = next(iter(self.waiting))
            value = self.waiting.pop(what)
            self.busy_until = t + self.rnd.uniform(0.2, 0.47)
            self.later(self.rnd.uniform(0.03, 0.15), lambda: self.lens_told(what, value))
        while self.hunt and self.hunt[0][0] <= t:
            self.lens.goal = self.hunt.pop(0)[1]
        if t >= self.asleep:
            self.lens.run(self.DT)
        # It looks at its lens twice a second, and says so once a second at most.
        if t >= self.look_t and self.lens.talks:
            self.look_t = t + 0.5
            words = self.lens.words()
            if words != self.told and t - self.told_t >= 0.95 and self.cam:
                self.told, self.told_t = words, t
                if self.lose:
                    self.lose -= 1
                else:
                    self.later(self.rnd.uniform(0.1, 0.25), lambda: self.camera(12, 12, words.encode()))
            elif self.rnd.random() < 0.3 and self.cached:       # the mount repeats what it was told last
                self.camera(*(k := self.rnd.choice(list(self.cached))), self.cached[k])

    def lens_told(self, what, value):
        if what == 0:
            self.hunt, self.lens.goal = [], value
            return
        slot = self.subject
        far = self.sees if self.sees else self.away(slot) if self.there(slot) else 3000.0
        blur = self.af * ff.sharp(self.lens.zoom, self.lens.f)
        d = 1000 / far + max(-2.0, min(2.0, self.rnd.gauss(0, 1))) * blur
        goal = self.lens.place_for(1000 / max(0.05, d))
        self.hunt = [(clock.t + 0.1, goal + 0.03), (clock.t + 0.8, goal - 0.02), (clock.t + 1.2, goal)]

    sees = None                                                 # what Auto Focus has in front of it, mm

    # ---- time goes by
    def run(self, seconds, until=None):
        end = clock.t + seconds
        while clock.t < end - 1e-9:
            clock.t += self.DT
            while self.due and self.due[0][0] <= clock.t:
                heapq.heappop(self.due)[2]()
            if self.job is not None and not self.job(clock.t - self.job_t):
                self.job, self.moving = None, 0
                was, self.state, self.target = self.state, MountState.IDLE, 0xFF
                self.status()
                if was == MountState.LOOK_AT_MOVE:
                    self.look_at_status()
            self.run_camera()
            if clock.t >= self.trigger:
                self.trigger = clock.t + 0.1
                self.trial.tick()
            if self.there(self.subject):
                b = 1000 / self.away(self.subject)
                a = 1000 / self.away(self.was) if self.there(self.was) else b
                self.log.append((clock.t, self.rail, self.lens.dioptres(), a + (b - a) * self.done))
            if until and until():
                return
        return

    def focus_sent(self, since=0.0):
        return [(t, struct.unpack("<h", p.payload[8:10])[0] / 2048) for t, p in self.sent
                if p.cmd == Cmd.CAM_CONTROL and p.payload[5] == 0 and t >= since]

    def press(self):
        """The Focus button, and what comes of it."""
        self.mm.send_cam_autofocus(self.mid)
        sent = self.mm.state(self.mid).cam_sent_at["autofocus"]
        self.run(12, until=lambda: self.of._sent_at["autofocus"] == sent and self.of._pressed is None)

    def map(self):
        self.of.map_lens(clock.t)
        t = clock.t
        self.run(120, until=lambda: self.of.mapping is None)
        self.run(3.0)
        return clock.t - 3.0 - t


# The bench's subjects, as they were solved on 2026-12-29, and how the real ones differ from that:
# by so much farther (mm), and so much put back (degrees).
BENCH = {0: ("Subject 1", -894.0, 284.0, 425.0, 12.0, (1.2, -0.4)),
         2: ("Subject 3", -223.0, -318.0, -440.0, -15.0, (-1.8, 0.6)),
         3: ("Subject 4", -38.0, -359.0, -283.0, 8.0, (0.7, 0.9))}


def bench(**kw):
    w = World(**kw)
    for slot, s in BENCH.items():
        w.teach(slot, *s, list_it=False)
    w.list_subjects()
    w.run(0.5)
    return w


SLOTS = tuple(BENCH)
A, M, B = 11.9, 640.0, 1283.4                                   # both ends of the slider, and its middle
AIMS = (B, M, A)


def ready(zoom=12, places=AIMS, slots=SLOTS, mapped=True, on=True, **kw):
    """Mapped, Auto Focus pressed on these subjects at these places, and switched on."""
    w = bench(zoom=zoom, **kw)
    if mapped:
        w.map()
        assert w.of.maps, w.of.shown().map
    for slot in slots:
        for at in places:
            w.on(slot, at)
            w.press()
    w.of.switch(on)
    return w


def there_and_back(w, slot, speed, accel=40.0, pause=1.0):
    """Focused at the start, as anybody would.  How far out it was then all the way: dioptres,
    sorted; how long it took; and since when."""
    w.on(slot, A)
    w.press()
    t0, w.began = clock.t, len(Keep.lines)
    for to in (B, A):
        w.run(w.slide(to, speed, accel) + pause)
    return sorted(abs(a - b) for t, _, a, b in w.log if t >= t0), clock.t - t0, t0


def share(errors, limit):
    return sum(e <= limit for e in errors) / len(errors)


def words():
    print("1. the lens's words")

    def told(parameter, text):
        data = text.encode()
        return decode_cam_status(bytes([0xFF, 4 + len(data), 0, 0, 12, parameter, 5, 2]) + data)

    for text, want in (("171mm", 171.0), ("Inf", math.inf), ("2294mm\0\0", 2294.0), ("1.2m", 1200.0)):
        assert told(12, text) == {"lens_distance": want}, f"{text!r} was read as {told(12, text)}"
    for text in ("", "0mm", "??", "--"):
        assert told(12, text) == {}, f"{text!r} was read as {told(12, text)}"
    assert told(9, "OLYMPUS M.12-40mm F2.8") == {"lens": "OLYMPUS M.12-40mm F2.8"}
    assert told(11, "12mm") == {"focal_mm": 12.0}
    assert "f_stop" not in told(10, "f2.8"), "the text of the f-number is not to be used: it comes too early"
    print("   distance, lens and focal length read, nonsense left out   OK")


def out_by(m, when):
    """Does the map send the lens where it should?  By how many of its steps it is out at worst."""
    probe, step, worst = Lens(), Lens.NEAR / 1400 / (Lens.TO - Lens.FROM), 0.0
    for number in [41, 45, 50, 60, 75, 100, 130, 171, 207, 290, 400, 700, 1200, 2000, 4000, 9000]:
        probe.at = m.command(1000 / number)
        out = abs(probe.close() - 1000 / number)
        # The camera says whole millimetres, and the motor has steps.
        assert out <= 1.5 * step + 1000 * 0.6 / number ** 2, \
            f"{when}: for {number} it sends the lens to {probe.words()}"
        worst = max(worst, out / step)
    for number, end in ((20, 40), (math.inf, math.inf)):
        probe.at = m.command(1000 / number)
        assert probe.words() == ("Inf" if end == math.inf else "40mm"), f"{when}: {number}: {probe.words()}"
    return worst


def maps():
    print("2. a map")
    for seed in range(4):
        w = World(seed=seed)
        before, n = w.lens.words(), len(w.focus_sent())
        took = w.map()
        assert w.of.maps, w.of.shown().map
        m, tries = w.of.maps[0], len(w.focus_sent()) - n - 1
        assert took < 75 and tries <= 34, f"{took:.0f} s and {tries} tries"
        worst = out_by(m, f"seed {seed}")
        assert abs(float(w.lens.words()[:-2]) - float(before[:-2])) <= 2, \
            f"it was focused at {before}, and is left at {w.lens.words()}"
    print(f"   {took:.0f} s, {tries} tries; everywhere right to {worst:.1f} steps of the lens; left where it was   OK")

    for what, words_ in (("alive", ff.DEAD), ("talks", ff.NOT_SAID)):
        w = World(**{what: False})
        if what == "talks":                                     # for two rounds it may just be late
            assert w.of.shown().missing == ff.LISTENING, w.of.shown()
            w.run(ff.ROUNDS_S)
        t = clock.t
        w.of.map_lens(clock.t)
        w.run(40, until=lambda: w.of.mapping is None)
        assert clock.t - t < 16 and w.of.shown().map == words_ and not w.of.maps, (clock.t - t, w.of.shown())
        assert w.of.shown().mapping is None and w.of.shown().can_map and not w.of.shown().can_follow
    print("   a lens that does not move, and one that says nothing: found out within 16 s   OK")

    for seed in range(4):
        w = World(seed=seed)
        w.just_on()
        n = len(w.focus_sent())
        w.map()
        assert w.of.maps, f"the camera was switched on just before: {w.of.shown().map}"
        out_by(w.of.maps[0], "the camera was switched on just before")
        assert len(w.focus_sent()) - n - 1 <= 34, f"{len(w.focus_sent()) - n - 1} tries"
    print("   the camera was switched on just before, and the lens takes 6 s to say something: right   OK")

    for at in (3, 9, 16, 27, 38, 45, 50):
        w = World(seed=at)
        w.of.map_lens(clock.t)
        w.run(at)
        w.lose = 1
        w.run(120, until=lambda: w.of.mapping is None)
        probe = Lens()
        assert w.of.maps, f"a report lost after {at} s: {w.of.shown().map}"
        for number in (60, 100, 171, 290, 700):
            probe.at = w.of.maps[0].command(1000 / number)
            out = abs(probe.close() - 1000 / number)
            assert out < 0.45, f"a report lost after {at} s: for {number} it sends the lens to {probe.words()}"
    print("   a report lost on the way, at seven moments: right all the same   OK")

    def stopped(name, what, words_, back=True, soon=0.35):
        w = World(seed=7)
        w.of.map_lens(clock.t)
        w.run(20)
        assert w.of.mapping
        t, n = clock.t, len(w.sent)
        what(w)
        w.run(soon)
        assert w.of.mapping is None, f"{name}: it goes on"
        assert words_ in w.of.shown().map, f"{name}: it says {w.of.shown().map!r}"
        w.run(5)
        mine = [p for t_, p in w.sent[n:] if p.cmd == Cmd.CAM_CONTROL]
        assert not w.of.maps
        if back:
            assert len(mine) == 1 and abs(float(w.lens.words()[:-2]) - 154) <= 3, (name, len(mine), w.lens.words())
        return w, mine

    stopped("the Stop button", lambda w: setattr(w.of, "stop_map", "Stopped."), "Stopped.")
    stopped("the E-STOP", lambda w: w.mm.send_e_stop(), "E-STOP")
    stopped("this mount's E-STOP", lambda w: w.mm.send_e_stop(1), "E-STOP")
    stopped("the zoom", lambda w: w.zoom_to(25), "zoom")
    w, mine = stopped("Auto Focus", lambda w: w.mm.send_cam_autofocus(1), "Auto Focus was pressed", back=False)
    assert len(mine) == 1 and mine[0].payload[5] == 1, "somebody pressed Auto Focus, and it sent the lens elsewhere"
    w, mine = stopped("the Focus slider", lambda w: w.mm.send_cam_focus(1, 0.7), "slider", back=False)
    assert len(mine) == 1 and abs(w.lens.at - 0.7) < 0.001, "somebody moved the Focus slider, and it moved the lens"
    w, mine = stopped("no camera", lambda w: setattr(w, "cam", False), "not connected", back=False)
    assert not mine, "it sends commands to a camera that is not there"
    w = World()
    w.of.map_lens(clock.t)
    w.run(10)
    w.mm.send_e_stop(2)
    w.run(1)
    assert w.of.mapping, "another mount's E-STOP ended it"
    print("   Stop, an E-STOP, the zoom: ended at once, and the focus is back; Auto Focus and the Focus\n"
          "   slider: ended, and the lens is theirs; nothing is sent to a camera that has gone   OK")

    w = World()
    w.map()
    w.map()
    assert len(w.of.maps) == 1, "mapped again at the same zoom, and the old map is still there"
    w.zoom_to(40)
    w.run(1)
    assert "12 mm" in w.of.shown().map, w.of.shown().map
    w.map()
    assert [m.zoom for m in w.of.maps] == [12, 40]
    print("   mapped again: the new one replaces the old; at another zoom: both are kept   OK")

    at_40 = w.of.maps[1]
    at_40._table = [(c + 0.04, u) for c, u in at_40._table]     # as if the zoom made a difference
    wide, tele = (m.command(5.0) for m in w.of.maps)
    for zoom, want in ((12, wide), (40, tele), (22, (wide + tele) / 2), (10, wide), (50, tele)):
        w.zoom_to(zoom)
        w.run(0.2)
        assert abs(w.of.command(5.0) - want) < 0.001, f"at {zoom} mm: {w.of.command(5.0):.4f} for {want:.4f}"
    print("   between two zooms that are mapped: in between   OK")

    w = World(talks=False)                                      # at its far end since before the app was
    w.lens.at = w.lens.goal = 1.0                               # started, so it has not said so
    w.run(ff.ROUNDS_S)
    w.told, w.lens.talks = "Inf", True
    w.map()
    assert w.of.maps and w.of.maps[0].said[1.0] == math.inf, w.of.shown().map
    print("   where the lens is was never said, because it was there already: asked twice   OK")


def meaning():
    print("3. what the camera means")
    for k, (unit, ahead) in enumerate(((3.2, 105.0), (3.0, 140.0), (2.8, 90.0), (3.4, 150.0))):
        w = ready(40, seed=k, unit=unit, ahead=ahead)
        s = w.of.scale()
        for slot in SLOTS:
            for at in (A, 330.0, M, 960.0, B):
                w.rail = at
                sub, right = w.of._subject(slot), (w.away(slot) - ahead) / unit
                thinks = s.says(w.of._look(w.x(), sub)[0], w.of._key(sub))
                out = abs(1000 / (ahead + unit * thinks) - 1000 / (ahead + unit * right))
                assert out < 1.6 * ff.sharp(40, 2.8), \
                    f"unit {unit}, ahead {ahead}, subject {slot} at {at}: {thinks:.0f} for {right:.0f}, {out:.3f} dioptres"
    print("   four lenses that count differently: right after three presses on each subject   OK")

    w = ready(40, places=(B, M), slots=(0,))
    w.sees = 3000.0                                             # it took the wall behind for the subject
    w.on(0, A)
    w.press()
    w.sees = None
    assert len(w.of.presses) == 3 and said("Auto Focus: the lens says")[-1].count("dioptres off")
    sub = w.of._subject(0)
    for at in (B, M, 330.0):
        w.rail = at
        right = (w.away(0) - w.lens.ahead) / w.lens.unit
        thinks = w.of.scale().says(w.of._look(w.x(), sub)[0], w.of._key(sub))
        assert abs(1000 / (105 + 3.2 * thinks) - 1000 / (105 + 3.2 * right)) < 2.5 * ff.sharp(40, 2.8), (at, thinks, right)
    print("   one press that was focused on the wall behind does not spoil the others   OK")

    near = [ff.Press("L", 40.0, 2.8, (d - 105) / 3.2, r, (1, 2, 3), float(d)) for r, d in ((0.0, 600), (500.0, 1000))]
    far = ff.Press("L", 40.0, 2.8, math.inf, 0.0, (4, 5, 6), 9700.0)
    a, b = ff.Scale(near), ff.Scale(near + [far])
    assert abs(a.unit - b.unit) < 1e-9 and b.out(9700, math.inf, (4, 5, 6)) == 0.0, (a.unit, b.unit)
    assert b.out(1000, math.inf, (1, 2, 3)) < -0.7, "it says Inf, and that is taken for sharp at one metre"
    print("   \"Inf\" is 8 m or anything beyond it: of something 9.7 m away it says nothing new   OK")


def presses():
    print("4. whose a press is")
    w = ready(12, places=(), on=False)
    w.on(2, M)
    w.press()
    p = w.of.presses[-1]
    assert (p.slot, round(p.distance), len(w.of.presses)) == (2, round(w.of._look(w.x(), w.of._subject(2))[0]), 1), p
    assert "Focus learned for Subject 3" in w.of.press_said, w.of.press_said
    w.press()
    assert len(w.of.presses) == 1, "pressed again in the same place, and the old one counts too"
    w.zoom_to(40)
    w.run(1)
    w.press()
    assert len(w.of.presses) == 2, "pressed at another zoom, and the first one is gone"
    # A recall takes the camera away, and the subject stays chosen.
    w.run(w.recall(300.0, -20.0, 5.0) + 0.5)
    assert w.mm.state(1).active_subject_id == 2
    w.press()
    assert len(w.of.presses) == 2 and "choose it first" in w.of.press_said, (len(w.of.presses), w.of.press_said)
    print("   the subject the camera is on; after a recall it is on none, whatever is chosen   OK")

    w.on(2, M)
    n = len(w.of.presses)
    w.slide(1000.0, 40)
    w.run(1.0)
    w.press()
    assert len(w.of.presses) == n and "was moving" in w.of.press_said, w.of.press_said
    print("   pressed while the mount moves: counts for nothing, and it says so   OK")

    # The fault that cameras get that have been on for days: a press does nothing.
    w.on(3, M)
    w.lens.alive, n, lines = False, len(w.of.presses), len(Keep.lines)
    w.press()
    assert len(w.of.presses) == n and "did not move" in w.of.press_said, (len(w.of.presses) - n, w.of.press_said)
    assert "at its own switch" in w.of.press_said and said("THE LENS SAID NOTHING", lines)
    w.lens.alive, w.cam = True, False
    w.press()
    assert len(w.of.presses) == n and w.of.press_said == ff.NOT_READY, w.of.press_said
    assert said("nothing learned, The camera is not connected.", lines), "the log does not say why"
    w.cam = True
    w.press()
    assert len(w.of.presses) == n + 1, w.of.press_said
    print("   the camera's Auto Focus is dead, or the camera is off: where the lens happens to be is not\n"
          "   learned, and it says what to do   OK")

    w.on(3, B)
    n = len(w.of.presses)
    w.just_on()
    w.press()
    assert len(w.of.presses) == n + 1, w.of.press_said
    p, right = w.of.presses[-1], (w.away(3) - w.lens.ahead) / w.lens.unit
    assert abs(p.said - right) < 0.05 * right, f"not where the lens came to rest: {p.said:g} for {right:.0f}"
    assert p.f is None and p.good_to() > 0.01 and "0.00" not in w.of.shown().lens, (p, w.of.shown().lens)
    print("   the camera was switched on just before, and says f/0.004: waited for   OK")

    for last in WORDS:
        for alive in (True, False):
            w = bench(last=last, alive=alive)                   # the app has just started
            w.on(3, M)
            w.of.map_lens(clock.t)
            s = w.of.shown()
            assert s.missing == s.map == ff.LISTENING and not s.can_map and not w.of.mapping, (last, s)
            for at in (clock.t, w.last_t - 1.0):
                w.run(at - clock.t)
                w.press()
                assert w.of.press_said == ff.NOT_READY, (last, w.of.press_said)
            w.run(3.0)
            assert clock.t > w.last_t and not w.of.shown().missing, (last, w.of.shown())
            assert not w.of.presses and not w.of._loose, f"{last} was not known yet, and it learned {w.of.presses}"
            w.press()
            assert len(w.of.presses) == alive, (last, alive, w.of.press_said)
        w.lens.alive = True
        w.press()
        p = w.of.presses[0]
        assert (p.lens, p.zoom, p.f) == ("OLYMPUS M.12-40mm F2.8", 12, 2.8), p
    print("   the app has just started, and the camera's words come one by one: it waits for the last   OK")

    w = ready(12, places=(), on=False)
    w.on(3, A)
    n, w.lose_next = len(w.of.presses), 1                       # where it stood when it was pressed,
    w.mm.send_cam_autofocus(1)
    w.run(10, until=lambda: w.of._pressed and w.of._pressed.rest)
    w.lose_next = 1                                             # and where it stands now
    w.run(3, until=lambda: w.of._pressed is None)
    assert len(w.of.presses) == n + 1 and not w.lose_next, w.of.press_said
    print("   the mount's answer gets lost, twice: asked again   OK")

    # Taught: Auto Focus at each of the three aims, before there is a subject.
    w = World()
    w.map()
    new = ("Subject 5", 300.0, -150.0, 900.0, 10.0, (0.0, 0.0))
    aims = {}
    for at in (A, B):
        w.subjects[4], w.subject = new, 4
        w.recall(at, *w.head, over=1.0)
        w.run(1.5)
        goal = w.aim(4)
        w.subjects[4], w.subject = None, 0xFF
        w.recall(at, *goal, over=1.5, slot=0xFF)                # by the stick, as far as this goes
        w.run(2.0)
        w.sees = math.dist(new[1:4], (w.x(), 0, 0)) + 10
        w.press()
        aims[at] = w.of.said
    assert not w.of.presses and "being taught" in w.of.press_said, (w.of.presses, w.of.press_said)
    w.sees = None
    w.teach(4, "Subject 5", 310.0, -150.0, 890.0, 10.0)         # two aims: it is there, nearly right
    w.subject = 4
    w.status()
    w.run(0.5)
    assert sorted(p.said for p in w.of.presses) == sorted(aims.values()), \
        f"pressed at its first two aims: {aims}, and it got {[p.said for p in w.of.presses]}"
    was = [p.distance for p in w.of.presses]
    w.teach(4, *new)                                            # the third: a little elsewhere
    w.run(0.5)
    assert all(p.subject == (300, -150, 900) for p in w.of.presses) and was != [p.distance for p in w.of.presses], \
        [p.subject for p in w.of.presses]
    print("   pressed while a subject is taught: its own as soon as it is there, and still its own\n"
          "   when the third aim has moved it   OK")

    # The app was started after Set Ref, so it does not know at first where the camera is aimed.
    w = bench(ref_heard=False)
    w.map()
    w.of._zero = None
    w.recall(M, 0.0, 0.0, over=1.0)
    w.subject = 0                                               # chosen, and the camera is elsewhere
    w.run(1.5)
    w.press()
    assert len(w.of.presses) == 1 and w.of._zero is None, "nothing can be known yet, and it is not trusted"
    w.on(3, M)                                                  # as it is chosen, the mount says where it is aimed
    assert w.of._zero and max(abs(a - b) for a, b in zip(w.of._zero, w.ref)) < 0.1, w.of._zero
    assert not w.of.presses, "by now it is known that the camera was not on it, and the press still counts"
    w.press()
    w.on(0, A)
    w.press()
    assert [p.slot for p in w.of.presses] == [3, 0], [p.slot for p in w.of.presses]
    print("   started after Set Ref: learned from what the mount says as a subject is chosen, and a\n"
          "   press that was trusted till then is looked at again   OK")

    w = bench(ref_heard=False)
    w.run(2)
    w.on(3, M)
    assert w.of._zero and max(abs(a - b) for a, b in zip(w.of._zero, w.ref)) < 0.1, \
        f"a subject was chosen, so it was said where the camera is aimed: {w.of._zero}"
    w.run(1)
    w.subject = 0xFF                                            # away from it with the stick, and nobody asks
    w.recall(M, 35.0, 12.0, over=1.5, slot=0xFF)                # where to
    w.run(2)
    w.on(2, M)
    w.press()
    assert [p.slot for p in w.of.presses] == [2] and max(abs(a - b) for a, b in zip(w.of._zero, w.ref)) < 0.1, \
        (w.of.press_said, w.of._zero, w.ref)
    print("   and without a press before it; and after a jog that nobody watched   OK")

    w = World()
    w.map()
    w.press()
    assert len(w.of._loose) == 1
    w.flags &= ~MountFlag.REF_SET                               # it was switched off and on
    w.status()
    w.run(0.5)
    w.flags |= MountFlag.REF_SET
    w.status()
    w.say(Cmd.REF_CONFIRMED, struct.pack(">ff", 10.0, 0.0))
    w.teach(0, *BENCH[0])
    w.run(0.5)
    assert not w.of._loose and not w.of.presses, "aimed before the mount was restarted, and compared with now"
    w = World()
    w.map()
    w.press()
    clock.t += ff.LOOSE_S
    w.trigger = 0.0
    w.teach(0, *BENCH[0])
    w.run(0.5)
    assert not w.of._loose, "half an hour old, and still waiting for a subject"
    print("   not from before a restart of the mount, nor for longer than half an hour   OK")


def slides():
    print("5. along a slide")
    for zoom, speed, good in ((12, 100, 1.0), (25, 60, 0.985), (40, 30, 0.95)):
        limit, shares, alone, worst = ff.sharp(zoom, 2.8), [], [], 0.0
        for k, slot in enumerate(SLOTS):
            w = ready(zoom, seed=k, on=False)
            alone.append(share(there_and_back(w, slot, speed)[0], limit))
            w.of.switch(True)
            errors, took, t0 = there_and_back(w, slot, speed)
            shares.append(share(errors, limit))
            worst = max(worst, errors[-1])
            assert not w.of.trouble, w.of.trouble
            n = len(w.focus_sent(t0))
            asks = sum(p.cmd == Cmd.GET_POSITION and t >= t0 for t, p in w.sent)
            assert n / took <= 5.3 and asks / took <= 5.3, f"{n / took:.1f} commands and {asks / took:.1f} questions a second"
            w.run(3)
            n = len(w.sent)
            w.run(5)
            assert len(w.sent) == n, f"the mount stands, and it goes on sending: {w.sent[n][1]}"
        assert min(shares) >= good, f"{zoom} mm: sharp for only {100 * min(shares):.1f} % of the way"
        assert max(alone) < 0.6, "left alone it is sharp as well, so this shows nothing"
        print(f"   {zoom} mm, {speed} mm/s: sharp for {100 * min(shares):.1f} % of the way (left alone: "
              f"{', '.join(f'{100 * a:.0f}' for a in alone)} %), never more than {worst:.3f} dioptres out   OK")

    for k, slot in enumerate(SLOTS):
        w = ready(40, places=(), seed=k)
        errors, _, _ = there_and_back(w, slot, 30, pause=3.0)
        assert len(said("goes along", w.began)) == 2
        assert not said("NOT KNOWN WELL ENOUGH", w.began), "on the way back it will not touch the lens it left there itself"
        assert errors[-1] < 0.15, f"one press at the start, and it was {errors[-1]:.2f} dioptres out"
    print("   one press at one end: there and back, never far out   OK")

    w = ready(40, places=())
    w.lose_answers = 0.3
    for at in AIMS:
        w.on(0, at)
        w.press()
    assert len(w.of.presses) == 3, f"three presses, and {len(w.of.presses)} of them count: {w.of.press_said}"
    errors, _, _ = there_and_back(w, 0, 30)
    assert share(errors, ff.sharp(40, 2.8)) > 0.9 and errors[-1] < 0.12, (share(errors, ff.sharp(40, 2.8)), errors[-1])
    print("   a third of the mount's answers get lost: asked again, and hardly any worse   OK")

    w = ready(25, invert=False, tilt=6.0, turned=True, slots=(0, 2))
    assert len(w.of.presses) == 6, w.of.press_said
    errors, _, _ = there_and_back(w, 0, 60)
    assert share(errors, ff.sharp(25, 2.8)) > 0.985, f"{100 * share(errors, ff.sharp(25, 2.8)):.0f} %, {errors[-1]:.3f}"
    t0 = clock.t
    w.run(w.turn(2) + 2)
    assert max(abs(a - b) for t, _, a, b in w.log if t > t0) < 0.12, "the focus does not go along with the head"
    print("   a rail that rises, and everything counted the other way round   OK")

    # As in a hall: from 6 m on the lens knows only a few numbers, and then "Inf".
    hall = {0: ("Lectern", -2000.0, -300.0, 6000.0), 1: ("Piano", 3000.0, -400.0, 9000.0),
            2: ("Choir", 500.0, 200.0, 15000.0)}
    n = len(Keep.lines)
    for zoom, most in ((12, 0.25), (40, 0.035)):
        w = World(zoom=zoom)
        for slot, s in hall.items():
            w.teach(slot, *s)
        w.map()
        for slot in hall:
            w.on(slot, M)
            w.press()
        w.of.switch(True)
        for slot in hall:
            errors, _, _ = there_and_back(w, slot, 40)
            assert errors[-1] < most, f"{hall[slot][0]} at {zoom} mm: {errors[-1]:.3f} dioptres out"
            assert not w.of.trouble, f"{hall[slot][0]} at {zoom} mm: {w.of.trouble}"
        for slot in (0, 2, 1):
            w.run(w.turn(slot) + 8)
            _, _, is_, should = w.log[-1]
            assert abs(is_ - should) < most, f"turned to {hall[slot][0]} at {zoom} mm: {is_ - should:+.3f} dioptres out"
    assert not said("DOES NOT FOLLOW", n), said("DOES NOT FOLLOW", n)[0]
    print("   subjects 6 to 15 m away: followed as well, and no false alarm   OK")

    # The slider run by hand, with a subject chosen: the head is kept on it as well.
    w = ready(12)
    w.on(0, A)
    t0 = clock.t
    w.run(w.slide(B, 60, state=MountState.JOGGING) + 1)
    errors = sorted(abs(a - b) for t, _, a, b in w.log if t >= t0)
    assert errors[-1] < ff.sharp(12, 2.8), errors[-1]
    print("   the slider run by hand, on a subject: the same   OK")


def turns():
    print("6. between subjects")
    for zoom, most, end in ((12, 0.25, 0.20), (40, 0.12, 0.045)):
        w = ready(zoom, seed=3)
        worst = 0.0
        for a, b, v, acc, long, slide in ((0, 2, 20, 10, False, 0), (2, 3, 20, 10, False, 0), (3, 0, 30, 15, False, 0),
                                          (0, 3, 30, 15, True, 0), (3, 0, 30, 15, True, 0), (3, 0, 5, 5, False, 0),
                                          (0, 2, 20, 10, False, 40), (2, 0, 20, 10, False, 100), (0, 2, 5, 5, False, 30)):
            w.on(a, A if slide else M)
            w.press()
            if slide:
                w.slide(B, slide)
                w.run(4)
            t0 = clock.t
            over = w.turn(b, v, acc, long)
            w.run(over + 2.0)
            rows = [r for r in w.log if r[0] > t0]
            off, last = max(abs(r[2] - r[3]) for r in rows), abs(rows[-1][2] - rows[-1][3])
            worst = max(worst, off)
            what = (f"{zoom} mm, from {a} to {b} in {over:.1f} s" + (f" on a slide at {slide} mm/s" if slide else "")
                    + (", the long way" if long else ""))
            assert off < most, f"{what}: the lens was {off:.2f} dioptres off what the camera was aimed at"
            assert last < end, f"{what}: at the end it is {last:.3f} dioptres out"
            w.run(40, until=lambda: w.state == MountState.IDLE)
        print(f"   {zoom} mm: parked and on the way, quick, slow, the long way round: with the head all the\n"
              f"   way, never more than {worst:.2f} dioptres off it   OK")

    w = ready(12)
    w.on(0, M)
    w.of._zero, w.of._count = None, 9                           # nobody knows where the head is aimed
    w.of._la_t = -math.inf
    t0 = clock.t
    w.run(w.turn(3, 20, 10, say=False) + 2)
    rows = [r for r in w.log if r[0] > t0]
    assert abs(rows[-1][2] - rows[-1][3]) < 0.2, f"it ends {rows[-1][2] - rows[-1][3]:+.2f} out"
    print("   where the head is aimed is not known: over in two seconds, and right at the end   OK")


def alone():
    print("7. left alone")

    def quiet(w, name, what, seconds=8.0, allow=0):
        t0 = clock.t
        what(w)
        w.run(seconds)
        assert len(w.focus_sent(t0)) <= allow, f"{name}: the lens was sent somewhere {len(w.focus_sent(t0))} times"

    slide = lambda w: w.slide(B, 100)                           # noqa: E731
    w = ready(12, on=False)
    w.on(0, A)
    quiet(w, "switched off", slide)
    w = ready(12, mapped=False)
    w.on(0, A)
    quiet(w, "the lens is not mapped", slide)
    w = ready(12)
    w.on(0, A)
    quiet(w, "a recall", lambda w: w.recall(B, 10.0, 0.0))
    w.on(0, A)
    quiet(w, "a jog without a subject", lambda w: (setattr(w, "subject", 0xFF), w.status(),
                                                   w.slide(B, 100, state=MountState.JOGGING, hold=False)))
    w.on(0, A)
    quiet(w, "a homing", lambda w: w.slide(B, 100, state=MountState.FINDING_LIMITS))
    w.on(0, A)

    def zoom(w):
        def job(t):
            w.moving = 0b1000
            return t < 3
        w.go(job, MountState.JOGGING)
    w.on(0, A, wait=3.0)
    quiet(w, "a zoom on a mount that stands", zoom)
    print("   switched off, not mapped, a recall, a jog without a subject, a homing, a zoom: nothing   OK")

    # Zoomed in, and nobody has pressed Auto Focus at this zoom.
    w = ready(12)
    w.zoom_to(40)
    w.run(1)
    w.map()
    w.of.switch(True)
    w.of.presses.clear()
    w.of._scale = None
    w.on(0, M)
    w.lens.goal = w.lens.place_for(w.away(0))                   # focused by somebody, but not from here
    w.run(3)
    w.of._left = None
    quiet(w, "a subject not known at this zoom", lambda w: w.slide(M + 60, 15), 3.0)
    assert "press Auto Focus" in w.of.trouble and "Subject 1" in w.of.trouble, w.of.trouble
    assert "left alone" in w.of.shown().now, w.of.shown().now
    w.run(5)
    t0 = clock.t
    w.run(w.slide(A, 60) + 1)                                   # where it is almost twice as far away
    late = [r for r in w.log if r[0] > t0][-1]
    assert w.focus_sent(t0) and abs(late[2] - late[3]) < 0.25, \
        f"left alone although it was {abs(late[2] - late[3]):.2f} dioptres out by then"
    assert said("FOCUS cam1 by now the lens")
    print("   not known well enough at this zoom: left alone, and it says what to do; but not for longer\n"
          "   than that is the better picture   OK")

    for name, hand, words_ in (("Auto Focus", lambda w: w.mm.send_cam_autofocus(1), "Auto Focus was pressed"),
                               ("the Focus slider", lambda w: w.mm.send_cam_focus(1, 0.6), "slider was moved")):
        w = ready(12)
        w.on(0, A)
        w.slide(B, 60)
        w.run(5)
        assert w.focus_sent(clock.t - 2), "it does not follow in the first place"
        t0 = clock.t
        hand(w)
        w.run(10)
        assert len(w.focus_sent(t0)) == (name != "Auto Focus"), f"{name} during a move, and it went on with the lens"
        assert words_ in w.of.shown().now, w.of.shown().now
        w.run(20)
        t0 = clock.t
        w.slide(A, 60)
        w.run(5)
        assert w.focus_sent(t0), f"{name} during a move, and it does not follow the next one either"
    print("   somebody focuses during a move: the lens is theirs until it ends, and only until then   OK")

    w = ready(12)
    w.on(0, A)
    w.slide(B, 60)
    w.run(5)
    w.mm.send_e_stop()
    w.run(2.5)
    t0 = clock.t
    w.run(10)
    assert not [p for t, p in w.sent if t >= t0], "it goes on after an E-STOP"
    w.on(0, A)
    w.slide(B, 60)
    w.run(5)
    w.of.switch(False)
    w.run(0.3)
    t0 = clock.t
    w.run(5)
    assert not w.focus_sent(t0), "switched off on the way, and it goes on"
    w.of.switch(True)
    w.run(20)
    w.on(0, A)
    w.slide(B, 60)
    w.run(4)
    w.cam = False
    w.run(0.3)
    t0 = clock.t
    w.run(3)
    assert not w.focus_sent(t0) and "not connected" in w.of.shown().now, w.of.shown().now
    w.cam = True
    w.run(2)
    assert w.focus_sent(t0), "the camera is back, and it does not follow again"
    print("   an E-STOP, switched off on the way, the camera gone: it ends; and goes on when it is back   OK")

    w = ready(12)
    w.on(0, A)
    w.slide(B, 60)
    w.run(5)
    w.lose_answers = 1.0
    w.run(1.5)
    t0 = clock.t
    w.run(4)
    assert not w.focus_sent(t0), "the mount says nothing any more, and the lens is sent on by guess"
    w.lose_answers = 0.0
    w.run(1)
    assert w.focus_sent(t0), "it answers again, and the lens stays behind"
    print("   the mount's answers stop: so does the lens; and it goes on with them   OK")

    w = ready(12)
    w.on(0, A)
    w.lens.alive = False
    w.slide(B, 60)
    w.run(16)
    assert "does not go where it is sent" in w.of.trouble, w.of.trouble
    assert len(said("DOES NOT FOLLOW")) == 1, f"said {len(said('DOES NOT FOLLOW'))} times"
    for seed in range(4):
        w = ready(12, seed=seed)
        w.on(0, A)
        w.just_on()
        t0 = clock.t
        w.slide(B, 60)
        w.run(1.0)
        w.run(w.turn(3, 30, 15) + 12)
        assert w.focus_sent(t0) and not w.of.trouble, w.of.trouble
    print("   the lens has stopped moving: it says so, once; but not of a camera that was only switched\n"
          "   off and on just before   OK")
    w.of.said = 200.0                                           # it got there once, and stays there
    m = ff._Move(0.0, close=10.0, command=0.5, lately=[(0.0, 5.0), (0.5, 10.0)])
    for t in (1.0, 3.0, 3.1 + ff.LOST_S):
        w.of._check_lens(t, m)
    assert m.lost, "that it once was where it had been sent counts for good"
    # Nearer than the lens can focus: it is sent to its near end, which is no fault of its.
    w = World()
    w.map()
    w.teach(0, "Close", 0.0, 0.0, 170.0)
    w.on(0, A)
    w.of.switch(True)
    w.slide(140.0, 10)
    w.run(20)
    assert not w.of.trouble, w.of.trouble
    print("   a subject nearer than the lens can focus: its near end, and no false alarm   OK")
    w = ready(12)
    w.on(0, A)
    w.slide(B, 60)
    w.run(4)
    w.camera(12, 9, b"Another lens")
    w.run(0.5)
    t0 = clock.t
    w.run(5)
    assert not w.focus_sent(t0) and not w.of.fault and "Map the lens first" in w.of.shown().now, w.of.shown()
    print("   another lens, which is not mapped: nothing is sent to it   OK")


def never_the_mount():
    from comms.protocol import sets_moving
    allowed = {Cmd.GET_POSITION, Cmd.CAM_CONTROL, Cmd.GET_STATE, Cmd.GET_SUBJECTS, Cmd.GET_CONFIG}
    odd = {p.cmd for w in World.all for _, p in w.sent} - allowed
    assert odd <= {Cmd.E_STOP}, f"it sent {odd}"                # the ones this test pressed
    assert not any(sets_moving(build_packet(p.mount_id, p.cmd, p.payload)) for w in World.all for _, p in w.sent)
    print(f"8. never the mount: in all of these, {sum(len(w.sent) for w in World.all)} commands, only questions "
          "and the lens   OK")


def fault():
    w = ready(12)
    other = w.trial.of(2)
    ticks = []
    other.tick = ticks.append
    w.on(0, A)
    w.of._settle = lambda now: 1 / 0
    n = len(Keep.lines)
    w.slide(B, 60)
    w.run(3)
    lines = said("THE TRIAL HAS A FAULT", n)
    assert len(lines) == 1 and not w.of.on and "switched itself off" in w.of.shown().trouble, (lines, w.of.shown())
    assert len(ticks) > 25, "a fault with one camera, and the others are left standing"
    w.run(20)
    del w.of._settle
    w.of.switch(True)
    t0 = clock.t
    w.slide(A, 60)
    w.run(4)
    assert w.focus_sent(t0) and not w.of.trouble, "switched on again, and it does nothing"
    print("9. a fault of its own: off for that camera, said once, the others go on; on again when switched   OK")


def kept():
    print("10. the file, and the log")
    w = World()
    w.map()
    assert w.file.exists() and json.loads(w.file.read_text())["mounts"]["1"]["maps"], "mapped, and not kept"
    w = ready(40, slots=(0, 2))
    again = ff.FocusFollow(w.mm, clock=lambda: clock.t, file=w.file)
    of = again.of(1)
    assert again.used and not of.on, "following is on at the start"
    assert [(m.lens, m.zoom, m._table) for m in of.maps] == [(m.lens, m.zoom, m._table) for m in w.of.maps]
    assert [(p.said, p.subject, p.distance) for p in of.presses] == [(p.said, p.subject, p.distance) for p in w.of.presses]
    assert abs(of.scale().unit - w.of.scale().unit) < 1e-6 and all(p.slot is None for p in of.presses)
    assert math.inf in of.maps[0].said.values(), "infinity did not survive the file"
    nothing = ff.FocusFollow(w.mm, file=HOME / "none" / "there.json")
    assert not nothing.used, "nothing was ever mapped, and it runs"
    n = len(Keep.lines)
    for text in ("", "{", "[]", '{"mounts": 3}', '{"mounts": {"1": {"maps": [{"lens": 3}]}}}', '{"mounts": {"x": 1}}',
                 "\xff\xfe\x00"):
        (HOME / "bad.json").write_bytes(text.encode("latin-1"))
        try:
            ff.FocusFollow(w.mm, file=HOME / "bad.json")
        except Exception as e:
            raise AssertionError(f"a file that says {text!r} keeps the whole app from starting: {e!r}")
        assert len(Keep.lines) > n and Keep.lines[-1][0] == "WARNING", f"{text!r}: not a word in the log"
        n = len(Keep.lines)
    nothing.of(1).maps = w.of.maps
    nothing._save()
    assert json.loads((HOME / "none" / "there.json").read_text())["mounts"]["1"]["maps"][0]["zoom"] == 40
    assert World().runs is False, "nobody has ever opened it on this PC, and it runs"
    there = World(file=w.file)
    assert there.runs is True, "a lens has been mapped, and it does not run: Auto Focus in the app goes unheard"
    assert not there.of.on and there.of.maps
    print("   maps and presses are there again, following is off, a damaged file does no harm   OK")

    # Subjects are taught anew each time the mount is switched on, and the old ones stay in here.
    old = [ff.Press("L", 12.0, 2.8, (d - 110) / 3.1, 10.0 * i, (i, 0, d), float(d))
           for i, d in enumerate(range(400, 400 + 20 * ff.KEPT, 20))]
    t = time.process_time()
    s = ff.Scale(old)
    took = time.process_time() - t
    assert took < 0.12, f"{1000 * took:.0f} ms for {ff.KEPT} subjects, where the sticks are read"
    assert abs(s.unit - 3.1) < 0.05 and abs(s.ahead - 110) < 8, (s.unit, s.ahead)
    print(f"   {ff.KEPT} presses on as many old subjects: worked out in {1000 * took:.0f} ms   OK")

    n = len(Keep.lines)
    w.on(0, M + 100)
    w.press()
    line = said("FOCUS cam1 Auto Focus", n)[-1]
    for want in ("on 'Subject 1'", "mm from the head", "The trial would have had", "dioptres", "40 mm"):
        assert want in line, f"{want!r} is not in: {line}"
    assert said("FOCUS cam1 scale: distance =", n)
    w.of.switch(True)
    w.on(0, A, wait=3.0)                                        # so that this move has ended
    for to, speed in ((B, 60), (A, 50), (M, 40)):
        n = len(Keep.lines)
        w.run(w.slide(to, speed) + 3)
        for want in ("goes along", "on 'Subject 1'", "trace: ", "ended: "):
            assert said("FOCUS cam1 " + want, n), f"no line with {want!r} about a move"
        commands = sum(line.count("%") for line in said("FOCUS cam1 trace: ", n))
        assert f"ended: {commands} commands" in said("ended: ", n)[-1], (commands, said("ended: ", n)[-1])
    print("   the log has every press with what the trial would have had, and every command of a move   OK")


def window():
    print("11. the window")
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QPushButton, QWidget
    import ui.dialogs.focus_trial_dialog as dialog
    from ui.dialogs.camera_control_dialog import CameraControlDialog
    from ui.widgets import position_grid
    dialog.time = mount_manager.time
    position_grid.colour_rows([1, 2, 3])
    w = World()
    main = QWidget()
    cc = CameraControlDialog([1, 2, 3], {}, w.mm, w.mm._bridge, main)
    cc.show()

    def button(within, text):
        return next(b for b in within.findChildren(QPushButton) if b.text() == text)

    offline = CameraControlDialog([2, 3], {}, w.mm, w.mm._bridge)
    offline.show()
    app.processEvents()
    first = offline.focusWidget()
    assert first is button(offline, "Advanced..."), f"the keyboard starts on {first and first.text()!r}, not where it did"
    offline.reject()

    button(cc, "Focus trial...").click()
    dlg = main.findChild(dialog.FocusTrialDialog)
    assert dlg is not None and dlg.isVisible() and not dlg.isModal(), "it does not open, or stands in the way"
    button(cc, "Focus trial...").click()
    assert len(main.findChildren(dialog.FocusTrialDialog)) == 1, "pressed twice, and there are two of it"
    assert dlg._mount == 1 and w.mm._focus_timer.isActive()
    cc.accept()
    app.processEvents()
    assert dlg.isVisible(), "Camera Control was closed, and took it along"
    cc = CameraControlDialog([1, 2, 3], {}, w.mm, w.mm._bridge, main)
    button(cc, "Focus trial...").click()
    assert len(main.findChildren(dialog.FocusTrialDialog)) == 1, "opened from Camera Control once more, and there are two"
    cc.accept()

    assert not dlg._on_btn.isEnabled() and dlg._now.text() == "Map the lens first."
    for where in (dlg, dlg._map_btn):
        where.setFocus()
        QTest.keyClick(where, Qt.Key.Key_Return)
        assert w.of.mapping is None, "Return pressed one of its buttons"
    dlg._map_btn.click()
    assert w.of.mapping and dlg._map_btn.text() == "Stop" and dlg._bar.isVisible()
    w.run(10)
    dlg._map_btn.click()
    w.run(3)
    dlg._show()
    assert w.of.mapping is None and dlg._map.text() == "Stopped." and dlg._map_btn.text() == "Map the lens", dlg._map.text()
    dlg._map_btn.click()
    w.run(70)
    for slot, s in BENCH.items():
        w.teach(slot, *s, list_it=False)
    w.list_subjects()
    w.run(0.5)
    dlg._show()
    assert "Mapped at this zoom" in dlg._map.text() and not dlg._bar.isVisible() and dlg._on_btn.isEnabled()
    assert [r[0].text() for r in dlg._rows if not r[0].isHidden()] == ["Subject 1", "Subject 3", "Subject 4"]
    w.on(0, A)
    dlg._af_btn.click()
    w.run(5)
    dlg._show()
    assert "Focus learned for Subject 1" in dlg._press.text() and "at 1 place" in dlg._rows[0][1].text(), dlg._press.text()
    assert "cm away" in dlg._rows[1][1].text()
    dlg._on_btn.click()
    assert w.of.on and dlg._on_btn.text() == "Following: ON"
    dlg._cams[2].click()
    assert dlg._lens.text() == "The mount is offline." and dlg._on_btn.text() == "Following: OFF"
    assert not (dlg._map_btn.isEnabled() or dlg._af_btn.isEnabled() or dlg._on_btn.isEnabled()), "nothing there to press for"
    dlg._cams[1].click()
    w.slide(B, 60)
    w.run(4)
    dlg._show()
    assert dlg._now.text().startswith("On Subject 1: the lens is sent to"), dlg._now.text()
    dlg.close()
    app.processEvents()
    assert w.of.on and w.focus_sent(clock.t - 1), "the window was closed, and that ended it"
    w.run(1)
    assert w.focus_sent(clock.t - 0.9)
    print("   opens from Camera Control, once, stays when that is closed; maps, stops, focuses, switches;\n"
          "   and what it started goes on without it   OK")


if __name__ == "__main__":
    for part in (words, maps, meaning, presses, slides, turns, alone, never_the_mount, fault, kept, window):
        part()
    sys.stdout.flush()
    print("ALL CHECKS PASSED")
    sys.stdout.flush()
    os._exit(0)
