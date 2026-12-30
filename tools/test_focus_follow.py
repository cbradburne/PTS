"""The focus trial: the lens goes along with a look-at move, so the subject stays sharp.

2026-12-30, the operator: "could you adjust the lens focus as the mount moves to keep a stored
subject in focus? I figure you have the 3D info about look-at subjects and the lens data from
the camera."  It can: pc_app/comms/focus_follow.py, opened in Camera Control > Focus trial.

Everything here runs through the app's own mount manager, against a simulated bench: a slider
with a head on it, the camera's Bluetooth queue, and a lens that behaves as the bench's 12-40 mm
did when the operator tried the trial that evening.  Zoomed in it moves over quite another part
of its travel than zoomed out; it is where it was sent 0.8 s after the command, as it says
itself; Auto Focus comes to rest somewhere else each time, by as much as is still sharp; and
seen from another side a subject's sharp side is a little nearer or farther.  The simulated lens
counts its distances otherwise than the app expects, and the subjects are not quite where their
aims say: the app has to find its way through that as it does on the real one.

WHAT THIS TEST IS PROTECTING.

  the lens's words       "171mm" and "Inf", from the camera's own reports
  a map                  made in about a minute, and right; and the lens is back where it was.
                         One that does not move is found out in seconds, one that says nothing
                         too; a report that got lost does no harm; and it ends at once when
                         somebody focuses or zooms, at an E-STOP, and when the camera goes
  what the camera means  learned from Auto Focus on subjects: the lens goes back to exactly what it
                         said there, and presses on other subjects do not touch that.  In the
                         operator's first try they did: two that had come to rest 20 cm in front of
                         their subjects bent the focus of all of them
  an odd press           is recognised by that, the window says so, and nothing goes by it; unless
                         somebody says that it was right, and then only for its subject from there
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
                            build_packet, decode_cam_status, parse_packet)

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
    """The Olympus 12-40 mm on the Pocket 4K, as it was seen to behave on 2026-12-30."""

    NEAR, STEPS = 1000 / 40, 1400                   # 1000 / its nearest; and its motor has steps, about so many
    # Where on its travel it is at infinity, and how 1000 / its number goes from there: the
    # bench's own two maps, at 12 and at 40 mm.
    WIDE, TELE = (0.754, 94.0, -110.0, 60.0), (0.938, 48.0, -31.0, 11.5)
    _tables: dict = {}

    def __init__(self, unit=3.1, ahead=215.0, by_zoom=15.0, alive=True, talks=True):
        self.unit, self.at_middle, self.by_zoom = unit, ahead, by_zoom  # what its numbers really are, in mm from
        self.at = self.goal = 0.66                                      # the head: that changes with the zoom
        self.alive, self.talks = alive, talks       # does it move, and does it say where it is?
        self.zoom, self.f = 12, 2.8

    def tele(self):
        return max(0.0, min(1.0, math.log(self.zoom / 12) / math.log(40 / 12)))

    @property
    def ahead(self):
        return self.at_middle + self.by_zoom * (2 * self.tele() - 1)

    def table(self):
        """1000 / its number at each step of its motor, at this zoom."""
        if self.zoom not in self._tables:
            def place(u, end, a, b, c):             # how far from infinity it is u
                x = [0.0, 0.9]
                for _ in range(30):
                    m = sum(x) / 2
                    x[m * (a + b * m + c * m * m) > u] = m
                return end - x[0]
            t, n = self.tele(), 1000
            us = [self.NEAR * i / n for i in range(n + 1)]
            # Zoomed to somewhere between the two it is not quite between them either.
            at = [(1 - t) * place(u, *self.WIDE) + t * place(u, *self.TELE) + 0.02 * t * (1 - t) * u / self.NEAR
                  for u in us]
            i, out = n, []
            for step in range(self.STEPS + 1):
                c = step / self.STEPS
                while i > 0 and at[i - 1] <= c:
                    i -= 1
                out.append(self.NEAR if i == n and c < at[n] else 0.0 if i == 0 else
                           us[i] + (us[i - 1] - us[i]) * (c - at[i]) / (at[i - 1] - at[i]) if i < n else us[n])
            self._tables[self.zoom] = out
        return self._tables[self.zoom]

    def close(self):
        """1000 / the number it is at."""
        return self.table()[round(max(0.0, min(1.0, self.at)) * self.STEPS)]

    def words(self):
        c = self.close()
        return "Inf" if c < 1000 / 40000 else f"{1000 / c:.0f}mm"

    def dioptres(self):
        """Where it is really focused, counted from the lens: also where it says "Inf"."""
        c = self.close()
        return 1000 / (self.ahead + self.unit * 1000 / c - ff.LENS) if c else 0.0

    def says_for(self, mm):
        """What it has to say for something so far from the head to be sharp."""
        return (mm - self.ahead) / self.unit

    def place_for(self, mm):
        """And where its motor has to be."""
        u, t = 1000 / max(1.0, self.says_for(mm)), self.table()
        return next((i for i, x in enumerate(t) if x <= u), self.STEPS) / self.STEPS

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
                 mid=1, slider=640.0, af=1.0, depth=15.0, ref_heard=True, turned=False,
                 last=None, **lens):
        World.all.append(self)
        self.rnd = random.Random(seed)
        self.mid = mid
        self.lens = Lens(**lens)
        self.lens.zoom, self.lens.f = zoom, f
        self.af = af                                            # Auto Focus is out by this much of what is sharp,
        self.depth = depth                                      # and a subject so much nearer from some sides, mm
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
        self.told, self.look_t = None, clock.t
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
        """How far the subject really is from the head, mm: that side of it that it shows there."""
        _, x, y, z, out, _ = self.subjects[slot]
        up = math.radians(self.up)
        side = self.depth * math.sin(2 * math.atan2(x - self.x(), math.hypot(y, z)) + slot)
        return math.dist((x, y, z), (self.x() * math.cos(up), self.x() * math.sin(up), 0)) + out + side

    def out(self, slot, said):
        """How far out the subject is when the lens says that, dioptres."""
        return (1000 / (self.lens.ahead + self.lens.unit * said - ff.LENS)
                - 1000 / (self.away(slot) - ff.LENS))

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
            self.busy_until = t + self.rnd.uniform(0.33, 0.47)          # 25 in ten seconds
            self.later(self.rnd.uniform(0.03, 0.15), lambda: self.lens_told(what, value))
        while self.hunt and self.hunt[0][0] <= t:
            self.lens.goal = self.hunt.pop(0)[1]
        if t >= self.asleep:
            self.lens.run(self.DT)
        # It looks at its lens every 0.4 s, and says so then or the next time.
        if t >= self.look_t and self.lens.talks:
            self.look_t = t + self.rnd.choice((0.4, 0.8, 0.8))
            words = self.lens.words()
            if words != self.told and self.cam:
                self.told = words
                if self.lose:
                    self.lose -= 1
                else:
                    self.later(self.rnd.uniform(0.15, 0.3), lambda: self.camera(12, 12, words.encode()))
            elif self.rnd.random() < 0.3 and self.cached:       # the mount repeats what it was told last
                self.camera(*(k := self.rnd.choice(list(self.cached))), self.cached[k])

    def lens_told(self, what, value):
        if what == 0:
            self.hunt, self.lens.goal = [], value
            return
        slot = self.subject
        far = self.sees if self.sees else self.away(slot) if self.there(slot) else 3000.0
        blur = self.af * ff.sharp(self.lens.zoom, self.lens.f)
        d = 1000 / (far - ff.LENS) + max(-2.0, min(2.0, self.rnd.gauss(0, 1))) * blur
        goal = self.lens.place_for(ff.LENS + 1000 / max(0.01, d))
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
                b = 1000 / (self.away(self.subject) - ff.LENS)
                a = 1000 / (self.away(self.was) - ff.LENS) if self.there(self.was) else b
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


def out_by(m, when, zoom=12):
    """Does the map send the lens where it should?  How far out it is at worst, as a share of
    what is still sharp at this zoom."""
    probe, worst = Lens(), 0.0
    probe.zoom = zoom
    for number in [41, 45, 50, 60, 75, 100, 130, 171, 207, 290, 400, 700, 1200, 2000, 4000, 9000]:
        probe.at = m.command(1000 / number)
        out = abs(probe.close() - 1000 / number)
        # The camera says whole numbers, and the motor has steps.
        assert out <= 0.045 + 1000 * 0.6 / number ** 2 + (0.35 if zoom < 40 else 0.05), \
            f"{when}: for {number} it sends the lens to {probe.words()}"
        right = 1000 / (probe.ahead + probe.unit * number - ff.LENS)
        worst = max(worst, abs(probe.dioptres() - right) / ff.sharp(zoom, 2.8))
    assert worst < 0.5, f"{when}: out by {worst:.2f} of what is sharp"
    for number, end in ((20, 40), (math.inf, math.inf)):
        probe.at = m.command(1000 / number)
        assert probe.words() == ("Inf" if end == math.inf else "40mm"), f"{when}: {number}: {probe.words()}"
    return worst


def maps():
    print("2. a map")
    for zoom in (12, 25, 40):
        for seed in range(3):
            w = World(seed=seed, zoom=zoom)
            before, n = w.lens.words(), len(w.focus_sent())
            took = w.map()
            assert w.of.maps, w.of.shown().map
            m, tries = w.of.maps[0], len(w.focus_sent()) - n - 1
            assert took < 75 and tries <= 34, f"{took:.0f} s and {tries} tries"
            worst = out_by(m, f"{zoom} mm, seed {seed}", zoom)
            assert abs(float(w.lens.words()[:-2]) - float(before[:-2])) <= 0.02 * float(before[:-2]) + 1, \
                f"it was focused at {before}, and is left at {w.lens.words()}"
        print(f"   {zoom} mm: {took:.0f} s, {tries} tries; right to {100 * worst:.0f} % of what is still sharp; left "
              "where it was   OK")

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
        tries = len(w.focus_sent()) - n - 1
        assert tries <= 30, f"{tries} tries: the lens's first word was taken for its last, and asked again"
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
            assert out < 0.7, f"a report lost after {at} s: for {number} it sends the lens to {probe.words()}"
    print("   a report lost on the way, at seven moments: right all the same   OK")

    def stopped(name, what, words_, back=True, soon=0.35, zoom=12):
        w = World(seed=7, zoom=zoom)
        w.run(1.0)
        before = w.lens.dioptres()
        w.of.map_lens(clock.t)
        w.run(20)
        assert w.of.mapping
        n = len(w.sent)
        what(w)
        w.run(soon)
        assert w.of.mapping is None, f"{name}: it goes on"
        assert words_ in w.of.shown().map, f"{name}: it says {w.of.shown().map!r}"
        w.run(5)
        mine = [p for _, p in w.sent[n:] if p.cmd == Cmd.CAM_CONTROL]
        assert not w.of.maps
        if back:
            off = (w.lens.dioptres() - before) / ff.sharp(zoom, 2.8)
            assert len(mine) == 1 and abs(off) < 2.0, (name, len(mine), off)
        return w, mine

    stopped("the Stop button", lambda w: setattr(w.of, "stop_map", "Stopped."), "Stopped.")
    stopped("the Stop button", lambda w: setattr(w.of, "stop_map", "Stopped."), "Stopped.", zoom=40)
    stopped("the E-STOP", lambda w: w.mm.send_e_stop(), "E-STOP")
    stopped("this mount's E-STOP", lambda w: w.mm.send_e_stop(1), "E-STOP")
    w, mine = stopped("the zoom", lambda w: w.zoom_to(25), "zoom", back=False)
    assert len(mine) == 1 and mine[0].payload[5] == 1, "it goes by what it found at another zoom"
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
    print("   Stop, an E-STOP: ended at once, and the focus is back; the zoom: ended, and focused anew; Auto\n"
          "   Focus, the Focus slider: ended, and the lens is theirs; nothing goes to a camera that has gone   OK")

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

    wide, tele = (m.command(5.0) for m in w.of.maps)
    assert tele - wide > 0.1, "the zoom makes a difference on the real lens, and here it makes none"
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

    # Two that are at infinity at 60 %: one says "Inf" from there on, the other from 56 % on already.
    m = ff.LensMap("L", 40.0, [(0.0, 40.0), (0.2, 40.0), (0.3, 1000 / 15), (0.4, 1000 / 10), (0.5, 1000 / 5),
                               (0.58, 1000 / 1), (0.6, math.inf), (0.62, math.inf), (1.0, math.inf)])
    assert abs(m.command(0.0) - 0.6) < 0.0005 and abs(m.command(1.0) - 0.58) < 1e-9, (m.command(0.0), m.command(1.0))
    m = ff.LensMap("L", 40.0, [(0.0, 40.0), (0.2, 40.0), (0.3, 1000 / 15), (0.4, 1000 / 10), (0.5, 1000 / 5),
                               (0.55, 1000 / 2.5), (0.56, math.inf), (0.62, math.inf), (1.0, math.inf)])
    assert abs(m.command(0.0) - 0.6) < 0.0005, f"by its line it is at infinity at 60 %, and not at {100 * m.command(0.0):.1f}"
    print("   a lens that says Inf long before it is there: sent on to where its line ends   OK")


# The operator's first try, on the bench, 2026-12-30, 19:22 to 19:30, zoomed in, at f/2.9: on which
# subject, where on the rail, and what the lens said when Auto Focus had come to rest.
SOLVED = {0: ("Subj 1", -894.0, 284.0, 425.0), 2: ("Subj 3", -223.0, -318.0, -440.0),
          3: ("Subj 4", -38.0, -359.0, -283.0)}
FIRST_TRY = ((0, -1283.4, 123), (0, -11.9, 261), (0, -11.9, 264), (0, -757.6, 105), (0, -1283.4, 125),
             (0, -1283.4, 138), (0, -11.9, 264), (2, -1283.4, 253), (2, -11.9, 114), (2, -473.0, 118),
             (3, -1283.4, 279), (3, -11.9, 85), (3, -311.9, 100))


def meaning():
    print("3. what the camera means")
    w = World(zoom=40, f=2.9)
    for slot, x in SOLVED.items():
        w.teach(slot, *x)
    w.run(0.5)
    of, there = w.of, {}
    for slot, rail, number in FIRST_TRY:
        p = ff.Press(of.lens, 40, 2.9, float(number), rail)
        of._note(p, slot, of._subject(slot))
        if number not in (253, 279):
            there[slot, rail] = number
        assert of.shown().odd == (number in (253, 279)), (number, of.press_said)
        for (sub, at), said_ in there.items():
            spot = of._spot(sub, at)
            assert abs(of.scale().out(spot, said_)) < ff.sharp(40, 2.9), \
                (f"Auto Focus said {said_} on {SOLVED[sub][0]} at {at}, and after {number} on {SOLVED[slot][0]} it would be "
                 f"sent to {of.scale().says(spot):.0f}")
    assert len(of.presses) == 9 and 210 < of.scale().ahead < 240, (len(of.presses), of.scale().ahead)
    assert "Auto Focus landed" in said("THAT PRESS IS ODD")[-1] and "in front of Subj 4" in said("THAT PRESS IS ODD")[-1]
    # Something 1191 and 1327 mm away cannot be sharp where something 1019 mm away is.
    far = [of.scale().says(of._spot(slot, -1283.4)) for slot in (2, 3)]
    assert 290 < far[0] < 335 and 335 < far[1] < 385, far
    print("   the operator's first try: the two that landed 20 and 26 cm in front are recognised, and after\n"
          "   every one of the thirteen the lens still goes where Auto Focus had it on the others   OK")

    for k, (unit, ahead) in enumerate(((3.1, 215.0), (3.0, 250.0), (2.9, 170.0), (3.25, 200.0), (3.05, 330.0),
                                       (3.05, 0.0), (3.05, 100.0))):
        lines = len(Keep.lines)
        w = ready(40, seed=k, unit=unit, ahead=ahead)
        assert not said("THAT PRESS IS ODD", lines), f"unit {unit}, ahead {ahead}: {w.of.scale().ahead}"
        for slot in SLOTS:
            for at in (A, 330.0, M, 960.0, B):
                w.rail = at
                out = w.out(slot, w.of.scale().says(w.of._spot(slot, w.x())))
                near = 1000 / (w.away(slot) - ff.LENS) ** 2
                # Auto Focus is out by twice what is sharp at most, and says whole numbers.
                most = 2 * ff.sharp(40, 2.8) + 2.5 * near + (0.005 if at in AIMS else 0.03 + 15 * near)
                assert abs(out) < most, \
                    f"unit {unit}, ahead {ahead}, subject {slot} at {at}: {out:+.3f} dioptres out, at most {most:.3f}"
    print("   seven lenses that count differently: no press is doubted, and right after three on each subject   OK")

    # Something stands in the way at the far end, or the wall behind has more to focus on.
    for sees, where in ((-220.0, "in front of"), (900.0, "behind"), (1e6, "behind")):
        w = ready(40, seed=5)
        w.on(3, B)
        before = {(slot, at): w.of.scale().says(w.of._spot(slot, -at)) for slot in SLOTS for at in (A, 330.0, M, 960.0, B)}
        n, lines = len(w.of.presses), len(Keep.lines)
        w.sees = w.away(3) + sees
        w.press()
        w.sees = None
        s = w.of.shown()
        assert s.odd and f"{where} Subject 4" in s.press and "does not go by it" in s.press, s.press
        assert len(w.of.presses) == n + 1 and said("THAT PRESS IS ODD", lines), "the one that was right there is gone"
        assert "at 3 places" in dict(s.subjects)["Subject 4"], s.subjects
        for (slot, at), number in before.items():
            now = w.of.scale().says(w.of._spot(slot, -at))
            assert abs(now - number) < 0.04 * number, f"{sees} mm off on subject 3, and on {slot} at {at} {number:.0f} became {now:.0f}"
        # It was right: that is what somebody wants to be sharp.
        odd = w.of.presses[-1]
        w.of.use_it()
        assert odd.sure and len(w.of.presses) == n and not w.of.shown().odd, (odd, len(w.of.presses))
        now = w.of.scale().says(w.of._spot(3, -B))
        assert now == odd.said or abs(now / odd.said - 1) < 0.005, f"somebody said that {odd.said:g} is right, and it goes to {now:.0f}"
        for (slot, at), number in before.items():
            now = w.of.scale().says(w.of._spot(slot, -at))
            if slot != 3 or at == A:
                assert abs(now - number) < 0.04 * number, f"subject 3 was overruled, and on {slot} at {at} {number:.0f} became {now:.0f}"
        w.of.use_it()                                           # pressed twice: nothing more
        for at in (B, B - 60):                                  # there again, and right beside it
            w.rail = at
            w.sees = w.away(3) + sees
            w.press()
            w.sees = None
            p = w.of.presses[-1]
            assert not w.of.shown().odd and "learned" in w.of.press_said, f"it was right, and now at {at}: {w.of.press_said}"
            # There exactly, and beside it no farther out than Auto Focus is from one time to the next.
            out = abs(w.of.scale().out(w.of._spot(3, -at), p.said))
            assert p.sure == (at == B) and out < (0.001 if p.sure else 0.1), (at, p.sure, p.said, out)
        assert len(w.of.presses) == n + 1 and w.of.presses[-2].sure and not p.sure
        w.of.presses.pop()
        w.rail = B
        w.press()                                               # and now it finds the subject after all
        p = w.of.presses[-1]
        assert len(w.of.presses) == n and not (p.sure or w.of.shown().odd) and "learned" in w.of.press_said, (p, w.of.press_said)
        assert abs(w.of.scale().says(w.of._spot(3, -B)) - before[3, B]) < 0.12 * before[3, B]
    print("   one that landed in front of the subject or behind it: the window says so, nothing goes by it,\n"
          "   and the right one from before stays; unless somebody says it is right: then there, only   OK")

    # The first one ever is odd.  No other is doubted for that, and by the third place it is known
    # which one was wrong.
    for seed in range(4):
        for first in (AIMS, AIMS[::-1], AIMS[1:]):              # there again at once, or later, or never
            w = ready(40, places=(), slots=(), seed=seed)
            w.on(0, B)
            w.sees = w.away(0) - 150.0
            w.press()
            w.sees, bad = None, w.of.presses[0]
            for slot in SLOTS:
                for at in first:
                    w.on(slot, at)
                    w.press()
                    assert not w.of.shown().odd, (seed, slot, at, w.of.press_said)
            left = [p for p in w.of.presses if w.of.scale().odd(p)]
            assert left == ([] if B in first else [bad]), (seed, left)
            assert abs(w.of.scale().ahead - 235) < 30, w.of.scale().ahead
            assert f"at {len(first)} places" in dict(w.of.shown().subjects)["Subject 1"], w.of.shown().subjects
    w = ready(40, slots=(0,))
    w.on(2, B)
    w.sees = w.away(2) - 300.0
    w.press()
    w.run(1.0)
    w.mm.send_cam_focus(1, 0.8)                                 # by hand, then: that press is over with
    w.run(1.0)
    assert not w.of.shown().odd
    n = len(w.of.presses)
    w.of.use_it()
    assert not w.of.presses[-1].sure and len(w.of.presses) == n, "said to be right, long after"
    print("   the very first one was odd: the others put that right; focused by hand since: it is too late\n"
          "   to say that it was right   OK")

    # Two at almost the same place are out in opposite ways.  From there on it is one or the other,
    # and never more than either of them.
    twice = [ff.Press("L", 40.0, 2.8, n_, r, (500, 0, 8000), 8000.0) for r, n_ in ((-600.0, 2300.0), (-640.0, 2900.0))]
    s = ff.Scale(twice)
    most = max(abs(s.off(p)) for p in twice)
    for rail in range(-1300, 0, 20):
        at = ff.Spot(8000.0, (500, 0, 8000), float(rail), 40.0, 2.8)
        assert abs(s.out(at, math.inf) - s._dioptres(math.inf) + 1000 / (8000 - ff.LENS)) <= most + 1e-9, rail
    print("   two presses side by side that contradict each other: never out by more than they are   OK")

    # At one place, at two zooms that are not alike; and now the zoom is alike both of them.
    for sure in (False, True):
        two = [ff.Press("L", z, 2.8, n_, 0.0, (100, 0, 600), 640.0, sure=sure) for z, n_ in ((40.0, 120.0), (37.0, 126.0))]
        for zoom in (40.0, 39.0, 38.5, 38.0, 37.0):
            try:
                now = ff.Scale(two).says(ff.Spot(640.0, (100, 0, 600), 0.0, zoom, 2.8))
            except ZeroDivisionError:
                now = None
            assert now and 119.5 < now < 126.5, (sure, zoom, now)
    print("   pressed at one place at two zooms, and zoomed in between   OK")

    # Zooming on the way: what was found at the zoom before is let go of little by little.
    p = ff.Press("L", 40.0, 2.8, 120.0, 0.0, (100, 0, 600), 640.0)
    s = ff.Scale([p])
    row = [s.close(ff.Spot(640.0, (100, 0, 600), 0.0, z / 10, 2.8)) for z in range(400, 260, -1)]
    assert abs(row[0] - 1000 / 120) < 0.02 and abs(row[-1] - s.close(ff.Spot(640.0, (1, 2, 3), 0.0, 25.0, 2.8))) < 1e-6
    assert max(abs(a - b) for a, b in zip(row, row[1:])) < 0.1 * abs(row[0] - row[-1]), "it jumps at some zoom"
    print("   the zoom changes on the way: from what Auto Focus found over to the rule, without a jump   OK")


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
    p = w.of.presses[-1]
    assert abs(w.out(3, p.said)) < 2.1 * ff.sharp(12, 2.8), f"not where the lens came to rest: {p.said:g}"
    assert p.f is None and ff.by_af(p.zoom, p.f) > 0.01 and "0.00" not in w.of.shown().lens, (p, w.of.shown().lens)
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
    # The last one: how far out it may be on average, in times what is still sharp.  Zoomed out the
    # presses are out by more than the rule, and going by them alone made it 0.6 to 1.0.
    for zoom, speed, good, mean in ((12, 100, 0.99, 0.57), (25, 60, 0.92, 0.9), (40, 30, 0.88, 1.2), (40, 100, 0.85, 1.4)):
        # No farther out than Auto Focus itself is now and then: zoomed in that is 0.06 dioptres.
        limit, shares, alone, means = 2 * ff.by_af(zoom, 2.8), [], [], []
        for k, slot in enumerate(SLOTS):
            w = ready(zoom, seed=k, on=False)
            left = there_and_back(w, slot, speed)[0]
            alone.append(share(left, limit))
            w.of.switch(True)
            errors, took, t0 = there_and_back(w, slot, speed)
            shares.append(share(errors, limit))
            means.append((sum(errors) / len(errors), sum(left) / len(left)))
            assert not w.of.trouble, w.of.trouble
            n = len(w.focus_sent(t0))
            asks = sum(p.cmd == Cmd.GET_POSITION and t >= t0 for t, p in w.sent)
            assert n / took <= 5.3 and asks / took <= 5.3, f"{n / took:.1f} commands and {asks / took:.1f} questions a second"
            w.run(3)
            n = len(w.sent)
            w.run(5)
            assert len(w.sent) == n, f"the mount stands, and it goes on sending: {w.sent[n][1]}"
        assert min(shares) >= good, f"{zoom} mm: as good as Auto Focus for only {100 * min(shares):.1f} % of the way"
        with_it, without = (sum(m[i] for m in means) / len(means) for i in (0, 1))
        assert with_it < mean * ff.sharp(zoom, 2.8), f"{zoom} mm: {with_it:.3f} dioptres out on average"
        assert with_it < without / (3 if zoom == 12 else 10), f"{zoom} mm: {with_it:.3f} out, and {without:.3f} left alone"
        print(f"   {zoom} mm, {speed} mm/s: as good as Auto Focus for {100 * min(shares):.0f} % of the way (left alone: "
              f"{', '.join(f'{100 * a:.0f}' for a in alone)} %); out by {with_it:.3f} dioptres on average, not {without:.2f}   OK")

    # The operator's first try again: from the far end Auto Focus landed in front of two of them, and
    # the slide on the third one was spoiled by that.  Not so far in front, it may pass for right.
    row = []
    for sees in (None, -150.0, -300.0):
        w = ready(40, places=(M, A), seed=2, on=False)
        for slot in (2, 3):
            w.on(slot, B)
            w.sees = sees and w.away(slot) + sees
            w.press()
            w.sees = None
            assert sees == -150.0 or w.of.shown().odd == (sees is not None), (sees, slot, w.of.press_said)
        w.on(0, B)
        w.press()
        w.of.switch(True)
        errors, _, _ = there_and_back(w, 0, 100)
        row.append(sum(errors) / len(errors))
    assert max(row) < row[0] + 0.004, f"{row[0]:.3f} dioptres out on average, and {row[1:]} after bad presses on others"
    print(f"   bad presses on other subjects: out by {row[2]:.3f} and {row[1]:.3f} on average, and {row[0]:.3f} without them   OK")

    for k, slot in enumerate(SLOTS):
        w = ready(40, places=(), seed=k)
        errors, _, _ = there_and_back(w, slot, 30, pause=3.0)
        assert len(said("goes along", w.began)) == 2
        assert not said("NOT KNOWN WELL ENOUGH", w.began), "on the way back it will not touch the lens it left there itself"
        assert errors[-1] < 0.25, f"one press at the start, and it was {errors[-1]:.2f} dioptres out"
    print("   one press at one end: there and back, never far out   OK")

    w = ready(40, places=())
    w.lose_answers = 0.3
    for at in AIMS:
        w.on(0, at)
        w.press()
    assert len(w.of.presses) == 3, f"three presses, and {len(w.of.presses)} of them count: {w.of.press_said}"
    errors, _, _ = there_and_back(w, 0, 30)
    assert share(errors, 2 * ff.by_af(40, 2.8)) > 0.85 and errors[-1] < 0.16, (share(errors, 2 * ff.by_af(40, 2.8)), errors[-1])
    print("   a third of the mount's answers get lost: asked again, and hardly any worse   OK")

    w = ready(25, invert=False, tilt=6.0, turned=True, slots=(0, 2))
    assert len(w.of.presses) == 6, w.of.press_said
    errors, _, _ = there_and_back(w, 0, 60)
    assert share(errors, 2 * ff.by_af(25, 2.8)) > 0.95, f"{100 * share(errors, 2 * ff.by_af(25, 2.8)):.0f} %, {errors[-1]:.3f}"
    t0 = clock.t
    w.run(w.turn(2) + 2)
    off = max(abs(a - b) for t, _, a, b in w.log if t > t0)
    assert off < 0.25, f"the focus does not go along with the head: {off:.2f} dioptres off it"
    print("   a rail that rises, and everything counted the other way round   OK")

    # As in a hall.  And there with a lens that knows only a few numbers so far away.
    class Coarse(Lens):
        def words(self):
            w = super().words()
            n = math.inf if w == "Inf" else float(w[:-2])
            return w if n < 1000 else next((f"{x}mm" for x in (1120, 1290, 1500, 1750, 2053, 2520) if n < x * 1.08), "Inf")

    hall = {0: ("Lectern", -2000.0, -300.0, 6000.0), 1: ("Piano", 3000.0, -400.0, 9000.0),
            2: ("Choir", 500.0, 200.0, 15000.0)}
    n = len(Keep.lines)
    for zoom, seed, lens in ((12, 1, Lens), (40, 1, Lens), (12, 0, Coarse), (40, 0, Coarse), (40, 2, Coarse)):
        # Auto Focus may leave it so far out; and from 8 m to infinity it is 0.13.
        most = 2 * ff.sharp(zoom, 2.8) + 0.01 if lens is Lens or zoom < 40 else 0.13
        w = World(zoom=zoom, seed=seed)
        if lens is not Lens:
            w.lens = lens()
            w.lens.zoom, w.lens.at, w.lens.goal = zoom, 0.5, 0.5
            w.run(3)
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
    assert errors[-1] < 2 * ff.by_af(12, 2.8), errors[-1]
    print("   the slider run by hand, on a subject: the same   OK")


def turns():
    print("6. between subjects")
    for zoom, seed, most, end in ((12, 3, 0.25, 0.20), (40, 3, 0.15, 0.045), (40, 2, 0.15, 0.045)):
        w = ready(zoom, seed=seed, af=0.3, depth=4.0)
        worst, means = 0.0, []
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
            means.append(sum(abs(r[2] - r[3]) for r in rows) / len(rows))
            what = (f"{zoom} mm, from {a} to {b} in {over:.1f} s" + (f" on a slide at {slide} mm/s" if slide else "")
                    + (", the long way" if long else ""))
            assert off < most, f"{what}: the lens was {off:.2f} dioptres off what the camera was aimed at"
            assert last < end, f"{what}: at the end it is {last:.3f} dioptres out"
            w.run(40, until=lambda: w.state == MountState.IDLE)
        # The same without looking ahead: 0.019 to 0.022.
        assert zoom == 12 or sum(means) / len(means) < 0.0172, f"behind the head: {sum(means) / len(means):.4f} off on average"
        print(f"   {zoom} mm: parked and on the way, quick, slow, the long way round: with the head all the\n"
              f"   way, never more than {worst:.2f} dioptres off it   OK")

    w = ready(12, af=0.3, depth=4.0)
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
    asked = lambda: sum(p.cmd == Cmd.GET_POSITION for _, p in w.sent)     # noqa: E731
    n, lines = asked(), len(Keep.lines)
    quiet(w, "switched off", slide)
    assert asked() == n and len(Keep.lines) == lines, f"it is off, and asked {asked() - n} times: {Keep.lines[lines:][:2]}"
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
    # It comes nearer than the lens can focus: that is sent to its near end, which is no fault of its.
    w = World()
    w.map()
    w.teach(0, "Close", -130.0, 0.0, 240.0)
    w.on(0, 420.0)
    w.press()
    w.of.switch(True)
    w.slide(130.0, 15)
    w.run(24)
    assert w.lens.words() in ("40mm", "41mm") and w.of.scale().says(w.of._spot(0, -130.0)) < 33, (w.lens.words(), w.of.shown())
    assert not w.of.trouble, w.of.trouble
    w.teach(1, "Beside", 300.0, 0.0, 700.0)                     # and turned to on the way
    w.on(1, 60.0)
    w.press()
    for v, a in ((30, 30), (60, 90), (90, 120)):
        w.on(1, 60.0)
        w.slide(260.0, 12)
        w.run(4)
        w.run(w.turn(0, v, a) + 9)
        assert w.lens.words() in ("40mm", "41mm") and w.of._move and w.of._move.lost_t is None, (w.lens.words(), w.of._move)
        w.run(10)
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
    assert abs(of.scale().ahead - w.of.scale().ahead) < 1e-6 and all(p.slot is None for p in of.presses)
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

    # What it kept on the day of the first try knew of no odd presses.
    old = json.loads(w.file.read_text())
    for p in old["mounts"]["1"]["presses"]:
        assert p.pop("sure") is False
    (HOME / "old.json").write_text(json.dumps(old))
    of = ff.FocusFollow(w.mm, file=HOME / "old.json").of(1)
    assert len(of.presses) == len(w.of.presses) and of.scale().ahead == w.of.scale().ahead
    print("   and what was kept before there were odd presses is read as well   OK")

    # Subjects are taught anew each time the mount is switched on, and the old ones stay in here.
    old = [ff.Press("L", 12.0, 2.8, (d - 230) / ff.UNIT, 10.0 * i, (i, 0, d), float(d))
           for i, d in enumerate(range(400, 400 + 20 * ff.KEPT, 20))]
    one = [ff.Press("L", 40.0, 2.8, (d - 230) / ff.UNIT, -31.0 * i, (0, 0, 500), float(d))
           for i, d in enumerate(range(500, 500 + 5 * ff.KEPT, 5))]
    for many, what in ((old, "as many old subjects"), (one, "one subject")):
        t = time.process_time()
        s = ff.Scale(many)
        s.doubt(many[7])
        took = time.process_time() - t
        assert took < 0.12, f"{1000 * took:.0f} ms for {ff.KEPT} presses on {what}, where the sticks are read"
        assert abs(s.ahead - 230) < 6 and abs(s.says(many[7]) - many[7].said) < 0.3, (s.ahead, s.says(many[7]), many[7].said)
        t = time.process_time()
        for _ in range(100):
            s.close(many[9])
        each = (time.process_time() - t) / 100
        assert each < 0.004, f"{1000 * each:.1f} ms to look one up, ten times a second"
        print(f"   {ff.KEPT} presses on {what}: worked out in {1000 * took:.0f} ms, looked up in {1000 * each:.2f}   OK")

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
    assert not dlg._use_btn.isVisible(), "a button to overrule a press that is right"
    w.zoom_to(40)
    w.run(1)
    w.map()
    for at in (A, M):
        w.on(3, at)
        w.press()
    w.on(3, B)
    w.sees = w.away(3) - 400.0
    dlg._af_btn.click()
    w.run(8)
    w.sees = None
    dlg._show()
    app.processEvents()
    assert "in front of Subject 4" in dlg._press.text() and dlg._use_btn.isVisible() and dlg._use_btn.text() == "Use it anyway"
    label = dlg._press
    assert label.height() >= label.heightForWidth(label.width()), "beside the button its words are cut off"
    odd = w.of.presses[-1]
    dlg._use_btn.click()
    assert odd.sure and not dlg._use_btn.isVisible() and "as Auto Focus found it" in dlg._press.text(), dlg._press.text()
    w.zoom_to(12)
    w.run(1)
    w.on(0, A)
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
    print("   opens from Camera Control, once, stays when that is closed; maps, stops, focuses, overrules,\n"
          "   switches; and what it started goes on without it   OK")


if __name__ == "__main__":
    for part in (words, maps, meaning, presses, slides, turns, alone, never_the_mount, fault, kept, window):
        part()
    sys.stdout.flush()
    print("ALL CHECKS PASSED")
    sys.stdout.flush()
    os._exit(0)
