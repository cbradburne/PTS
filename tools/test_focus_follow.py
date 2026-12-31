"""The focus trial: the lens goes along with a look-at move, so the subject stays sharp.

2026-12-30, the operator: "could you adjust the lens focus as the mount moves to keep a stored
subject in focus? I figure you have the 3D info about look-at subjects and the lens data from
the camera."  It can: pc_app/comms/focus_follow.py, opened in Camera Control > Focus trial.

Everything here runs through the app's own mount manager, against a simulated bench: a slider
with a head on it, the camera's Bluetooth queue, and a lens that behaves as the bench's 12-40 mm
did when the operator tried the trial that evening, three times.  Zoomed in it moves over quite another part
of its travel than zoomed out; it is where it was sent 0.8 s after the command, as it says
itself; Auto Focus comes to rest somewhere else each time, by as much as is still sharp; and
seen from another side a subject's sharp side is a little nearer or farther.  The simulated lens
counts its distances a little otherwise than the app expects, and the subjects are not quite where
their aims say: the app has to find its way through that as it does on the real one.

What the numbers of the real lens mean was wrong in here at first, and in the app: a hundredth of a
foot.  So the operator's own presses are in here as well, those of all three tries.

WHAT THIS TEST IS PROTECTING.

  the lens's words       "171mm" and "Inf", from the camera's own reports
  a map                  made in about a minute, and right; and the lens is back where it was.
                         One that does not move is found out in seconds, one that says nothing
                         too; a report that got lost does no harm; and it ends at once when
                         somebody focuses or zooms, at an E-STOP, and when the camera goes
  what the camera means  learned from the presses: they lie on a line, and which one it is, is learned
                         as well, and where each subject really stands.  It knows how far out that
                         may be: hundreds of times any presses at all, against the truth
  an odd press           is one that lies off that line, like the two of the operator's that had landed
                         25 cm behind their subjects.  The window says so, and nothing goes by it
  Set                    keeps the focus as somebody sees that it is right: whenever the mount
                         stands there with that subject, whatever the line says, until it is Set again
  a focus by hand        is what the next move begins with, Set or not, however soon it sets off: "as
                         soon as it started sliding to the other end, it popped to an out of focus
                         setting".  One that is put on the way counts for no place after that
  the Focus slider       shows where the lens is, moves it, and its steps are finer than can be seen
  a press                belongs to the subject the camera is on, and to none when it is not; one
                         made while a subject is being taught belongs to that subject; one with
                         the mount moving counts for nothing
  along a slide          the subject stays sharp from end to end, zoomed out and zoomed in, where
                         a lens that is left alone does not come near that
  past what was Set      it keeps to one even curve.  By eye the same spot comes out a little otherwise
                         each time, and at the third try the lens went from each to the next: it
                         stopped twice on one slide
  between subjects       the focus goes over with the head, and does not run ahead of it or stay
                         behind, the long way round too
  where it is aimed      is known when the first look-at move after a restart has ended, and is right
                         whatever the mount does.  The mount says it a moment before it says that it
                         stands, and until 2026-12-31 that was lost, slide after slide: each change
                         of subject was in focus seconds before the camera had turned to it
  left alone             nothing at all is sent while it is off, before the lens is mapped, at a zoom
                         beyond those it was mapped at, during a recall, or for a subject not known
                         well enough at that zoom; and once somebody focuses during a move, the lens
                         is theirs until it ends
  never the mount        whatever happens, it asks the mount where it is, and nothing else
  a fault of its own     switches the trial off for that camera, once and with a line in the log;
                         the others go on, and so does the app
  the file               maps and presses are there again after a restart, and following is on for the
                         cameras that it was on for, until it is switched off: three evenings running
                         the operator forgot that it began switched off.  Started in the middle of a
                         slide it goes along from there; a damaged file does no harm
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
import threading
import time
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from PyQt6.QtWidgets import QApplication                        # noqa: E402

app = QApplication([])

import background_writer                                        # noqa: E402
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

    def __init__(self, each=4.3, ahead=85.0, zoomed=0.1, alive=True, talks=True):
        self.tele_each, self.ahead, self.zoomed = each, ahead, zoomed   # what its numbers really are, in mm from
        self.at = self.goal = 0.66                                      # the head: a little less zoomed out
        self.alive, self.talks = alive, talks       # does it move, and does it say where it is?
        self.zoom, self.f = 12, 2.8

    def tele(self):
        return max(0.0, min(1.0, math.log(self.zoom / 12) / math.log(40 / 12)))

    @property
    def each(self):
        return self.tele_each * (self.zoom / 40) ** self.zoomed

    def focused(self, number):
        """How far from the head it is focused when it says that, mm."""
        return self.ahead + self.each * number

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
        return 1000 / (self.focused(1000 / c) - ff.LENS) if c else 0.0

    def says_for(self, mm):
        """What it has to say for something so far from the head to be sharp."""
        return (mm - self.ahead) / self.each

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


LOOKS = (MountState.LOOK_AT_MOVE, MountState.LOOK_AT_PRE_AIM)


class World:
    """The bench, and the app's own mount manager on the other side of the radio."""

    DT = 0.01
    all: list = []

    def __init__(self, seed=1, zoom=12, f=2.8, invert=True, ref=(-62.61, -9.2), tilt=0.0, file=None,
                 mid=1, slider=640.0, af=1.0, depth=15.0, ref_heard=True, turned=False,
                 last=None, name="OLYMPUS M.12-40mm F2.8", recorded=None, **lens):
        World.all.append(self)
        self.rnd = random.Random(seed)
        # Settings > "Log every move", as on the operator's PC: a mount on the move is asked where
        # it is ten times a second.
        self.recorded = self.rnd.random() < 0.5 if recorded is None else recorded
        self.asks_t = clock.t + self.rnd.uniform(0, 0.1)
        self.beat, self.told_state = clock.t + self.rnd.uniform(0, 0.1), None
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
            connected, link_mode, startup = True, "tcp", None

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

        self.link, self.file = Link(), file or HOME / f"{next(files)}.json"
        self.start_app()
        # (t, rail, the lens's dioptres, the subject's; on the way from another one in between)
        self.log = []
        self.was, self.done = 0xFF, 1.0
        self.trigger = 0.0
        self.config()
        self.status()
        if ref_heard:
            self.say(Cmd.REF_CONFIRMED, struct.pack(">ff", *ref))
        for key, text in ((9, name), (11, f"{zoom}mm")):
            self.camera(12, key, text.encode())
        self.camera(0, 7, struct.pack("<h", zoom))
        self.camera(0, 2, struct.pack("<h", round(2 * math.log2(f) * 2048)))
        self.run(1.5)

    def start_app(self):
        ff.FILE = self.file
        self.mm = mount_manager.MountManager(self.link)
        self.mm._hb_timer.stop()
        self.runs = self.mm._focus_timer.isActive()             # by itself, before anybody opens it
        self.mm._focus_timer.stop()
        self.trial = self.mm._focus
        self.trial._clock = lambda: clock.t
        self.of = self.trial.of(self.mid)

    def restart(self, words=6.0):
        """The app is closed and started again, whatever the mount is doing.  That answers its
        questions, and what it knows of the camera comes one word after the other, all in so long."""
        assert background_writer.finish(60)
        self.mm._focus_timer.stop()
        self.ears.clear()
        self.start_app()
        self.config()
        self.status()
        self.list_subjects()
        for i, what in enumerate(sorted(self.cached)):
            self.later(words * (i + 1) / len(self.cached), lambda what=what: self.camera(*what, self.cached[what]))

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
        """The lens keeps its distance by itself, so it is elsewhere in its travel then."""
        close = self.lens.close()
        self.lens.zoom = mm
        self.lens.at = self.lens.goal = next(
            (i for i, x in enumerate(self.lens.table()) if x <= close), Lens.STEPS) / Lens.STEPS
        self.camera(0, 7, struct.pack("<h", mm))
        self.camera(12, 11, f"{mm}mm".encode())

    def config(self):
        self.say(Cmd.CONFIG_REPORT, bytes([0x04 | (0x02 if self.invert else 0) | (0x21 if self.turned else 0)]) + bytes(72) + bytes([40, 60])
                 + struct.pack(">hHHH", round(self.up * 10), 2, 40, 180))

    def its_state(self):
        return struct.pack(">BBBBHHBBB", self.state, self.flags | (
            MountFlag.LOOK_AT_ACTIVE if self.subject != 0xFF else 0), 3, 3, 0, 0, self.target, self.subject, 0)

    def status(self):
        self.told_state = self.its_state()
        self.say(Cmd.STATUS, self.told_state)

    def look_at_status(self):
        """Said there and then: before the word that it has set off, or that it stands."""
        flags = self.flags | MountFlag.LOOK_AT_ACTIVE * (self.state in LOOKS)
        self.say(Cmd.LOOK_AT_STATUS, struct.pack(">fffBB", self.x(), *self.head, self.subject, flags))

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
        return 1000 / (self.lens.focused(said) - ff.LENS) - 1000 / (self.away(slot) - ff.LENS)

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
            self.hand = self.turning = None
            self.stops()
        elif pkt.cmd == Cmd.CAM_CONTROL:
            category, parameter = pkt.payload[4], pkt.payload[5]
            assert category == 0 and parameter in (0, 1), f"the trial sent the camera {category}/{parameter}"
            value = struct.unpack("<h", pkt.payload[8:10])[0] / 2048 if parameter == 0 else None
            self.waiting[parameter] = value

    def go(self, job, state, target=0xFF):
        """job(seconds since it began) -> True while it goes on, and sets rail, head and moving."""
        was, self.job, self.state, self.target, self.job_t = self.state, job, state, target, clock.t
        if was in LOOKS and state not in LOOKS:
            self.look_at_status()

    def stops(self):
        self.job, self.moving = None, 0
        was, self.state, self.target = self.state, MountState.IDLE, 0xFF
        if was in LOOKS:
            self.look_at_status()
        if self.hand:                                           # the slide has ended, the stick is still held
            self.go(self.by_stick, MountState.JOGGING)

    def slide(self, to, speed=100.0, accel=40.0, slot=None, state=MountState.LOOK_AT_MOVE, hold=True, wait=0.0):
        """The slider to `to` mm, the head kept on the subject that is chosen.  If it is not on it
        yet, it turns there first."""
        a, way = self.rail, math.copysign(1.0, to - self.rail)
        speed = min(speed, math.sqrt(abs(to - a) * accel))
        end = abs(to - a) / speed + speed / accel
        first = 0.0
        if self.state != MountState.LOOK_AT_MOVE:
            self.turning = None
            if hold and state == MountState.LOOK_AT_MOVE and self.subject != 0xFF:
                goal = self.aim(self.subject)
                far = max(abs(g - h) for g, h in zip(goal, self.head))
                if far > 0.5:
                    first = max(far / 40, math.sqrt(far / 20))
                    self.turning = (clock.t, first, self.head[:], goal[0])

        def job(t):
            if first:
                self.state = MountState.LOOK_AT_PRE_AIM if t < first else state
            t = max(0.0, t - wait - first)
            left = end - t
            if left <= 0:
                self.rail = to
            elif min(t, left) < speed / accel:
                y = accel * min(t, left) ** 2 / 2
                self.rail = a + way * y if t < left else to - way * y
            else:
                self.rail = a + way * speed * (t - speed / accel / 2)
            self.keep_aim(hold)
            self.moving = 0b0111 if left > 0 else 0b0011 if self.turning is not None else 0
            if self.hand:
                self.by_stick()
            return left > 0 or self.turning is not None
        self.go(job, state, 0xFF)
        return end + wait + first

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
        self.hand = None
        if say:                                                 # it says where it is, then it goes
            self.look_at_status()
        if self.job in (None, self.by_stick):
            def job(t):
                self.moving = 0b0011
                self.keep_aim(False)
                if self.turning is None:
                    self.moving = 0
                return self.turning is not None
            self.go(job, MountState.MOVING_TO_POS)
        return over

    hand = None

    def stick(self, pan, tilt, over):
        """The head is taken along by hand, so far in so long, and lets go of its subject: that it
        says first.  If the slider is on its way, it goes on."""
        if self.subject != 0xFF:
            self.subject = 0xFF
            self.look_at_status()
        self.turning, self.hand = None, (clock.t, over, self.head[:], (pan, tilt))
        if self.state not in LOOKS:
            self.go(self.by_stick, MountState.JOGGING)

    def by_stick(self, _=0):
        t, over, start, way = self.hand
        share = min(1.0, (clock.t - t) / over)
        self.head = [a + w * share for a, w in zip(start, way)]
        self.moving |= 0b0011
        if share >= 1.0:
            self.hand, self.moving = None, self.moving & ~0b0011
        return self.hand is not None

    def recall(self, rail, pan, tilt, over=4.0, slot=2):
        """A stored position.  The subject stays chosen."""
        a, h, self.done, self.hand, self.turning = self.rail, self.head[:], 1.0, None, None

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
                self.stops()
            if clock.t >= self.beat:                            # its state every 0.1 s, if there is news
                self.beat = max(self.beat, clock.t - 0.05) + 0.1
                if self.its_state() != self.told_state:
                    self.status()
            if self.recorded and clock.t >= self.asks_t:
                self.asks_t = max(self.asks_t, clock.t - 0.05) + 0.1
                if self.mm.state(self.mid).state not in (MountState.IDLE, MountState.ERROR):
                    self.later(self.flies("down"), lambda: self.heard(parse_packet(
                        build_packet(self.mid, Cmd.GET_POSITION, b""))))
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

    def set(self):
        """The Set button."""
        self.trial.set_it(self.mid)
        self.run(12, until=lambda: self.of._pressed is None)

    def slider(self, place, wait=2.5):
        """The Focus slider, and let go."""
        self.mm.send_cam_focus(self.mid, place)
        self.run(wait)

    def by_eye(self, off=0.0, wait=2.5):
        """The slider, until the subject is sharp; or so many dioptres nearer than that."""
        d = 1000 / (self.away(self.subject) - ff.LENS) + off
        self.slider(round(self.lens.place_for(ff.LENS + 1000 / d) / ff.STEP) * ff.STEP, wait)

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


def bench(exact=False, **kw):
    """`exact`: nothing is left to learn of where they are."""
    w = World(**{**kw, "af": 0.0, "depth": 0.0} if exact else kw)
    for slot, (name, x, y, z, out, fix) in BENCH.items():
        w.teach(slot, name, x, y, z, 0.0 if exact else out, fix, list_it=False)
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


def as_good(zoom, f=2.8):
    """Half of what may pass for as good as Auto Focus, dioptres."""
    return 1.1 * ff.sharp(zoom, f) + 0.003


def share(errors, limit):
    return sum(e <= limit for e in errors) / len(errors)


def begin(title):
    """Each part has a time of its own, so that its luck does not go by what ran before it."""
    print(title)
    clock.t = 100000.0 * int(title.split(".")[0])


def words():
    begin("1. the lens's words")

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
    """Does the map send the lens where it should?  How far out it is at worst from half a metre
    on, as a share of what is still sharp at this zoom."""
    probe, worst = Lens(), 0.0
    probe.zoom = zoom
    for number in [41, 45, 50, 60, 75, 100, 130, 171, 207, 290, 400, 700, 1200, 2000, 4000, 9000]:
        probe.at = m.command(1000 / number)
        out = abs(probe.close() - 1000 / number)
        # The camera says whole numbers, and the motor has steps.
        assert out <= 0.045 + 1000 * 0.6 / number ** 2 + (0.35 if zoom < 40 else 0.05), \
            f"{when}: for {number} it sends the lens to {probe.words()}"
        right = 1000 / (probe.focused(number) - ff.LENS)
        if number >= 90:
            worst = max(worst, abs(probe.dioptres() - right) / ff.sharp(zoom, 2.8))
    assert worst < 0.5, f"{when}: out by {worst:.2f} of what is sharp"
    for number, end in ((20, 40), (math.inf, math.inf)):
        probe.at = m.command(1000 / number)
        assert probe.words() == ("Inf" if end == math.inf else "40mm"), f"{when}: {number}: {probe.words()}"
    return worst


def maps():
    begin("2. a map")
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
        assert clock.t - t < 20 and w.of.shown().map == words_ and not w.of.maps, (clock.t - t, w.of.shown())
        assert w.of.shown().mapping is None and w.of.shown().can_map and not w.of.shown().can_follow
    print("   a lens that does not move, and one that says nothing: found out within 20 s   OK")

    class Mad(Lens):
        def words(self):                                        # but right at both ends
            return super().words() if min(self.at, 1 - self.at) < 0.01 else f"{luck.choice((41, 60, 100, 300, 1000))}mm"
    for seed in range(4):
        w, luck = World(seed=seed), random.Random(seed)
        w.lens.__class__ = Mad
        w.of.map_lens(clock.t)
        w.run(400, until=lambda: w.of.mapping is None)
        assert w.of.mapping is None and not w.of.maps and w.of.shown().map == ff.ODD, w.of.shown()
    print("   one that says anything: it is said so, and it is not tried for ever   OK")

    for seed in range(4):
        w = World(seed=seed)
        w.just_on()
        n = len(w.focus_sent())
        w.map()
        assert w.of.maps, f"the camera was switched on just before: {w.of.shown().map}"
        out_by(w.of.maps[0], "the camera was switched on just before")
        tries = len(w.focus_sent()) - n - 1
        assert tries <= 34, f"{tries} tries: the lens's first word was taken for its last, and asked again"
    print("   the camera was switched on just before, and the lens takes 6 s to say something: right   OK")

    def number(lens):
        return math.inf if lens.words() == "Inf" else float(lens.words()[:-2])

    def everywhere(m, zoom, when):
        """The whole of a map, wherever the lens can be: where it is out most, in 1000 / what it says."""
        probe, worst = Lens(), []
        probe.zoom = zoom
        for i in range(1, 60):
            probe.at = i / 60
            close = probe.close()
            probe.at = m.command(close)
            worst.append((abs(probe.close() - close), f"{when}: for {ff._word(close)} to {probe.words()}"))
        return max(worst)

    # Until 2026-12-31 one in five of these ended with "The lens does not move. Switch the camera off and
    # on" or "The lens gave answers that do not go together", and one in eight was wrong near one end.
    # First without a clock: at each try its last word is lost, and it had spoken before that on the way
    # there, or not at all.
    for zoom in (12, 40):
        for k in range(36):
            for part in (0.0, 0.25, 0.5, 0.75):
                m, lens = ff.Mapping(), Lens()
                lens.zoom, lens.at = zoom, 0.0
                told = heard = number(lens)                     # it speaks only when it has something new to say
                while m.now is not None and m.done < 200:
                    was, lens.at = lens.at, m.now
                    if m.done == k and part:
                        lens.at = was + (m.now - was) * part
                        if number(lens) != told:
                            told = heard = number(lens)
                        lens.at = m.now
                    if number(lens) != told:
                        told = number(lens)
                        heard = heard if m.done == k else told
                    m.answer(heard)
                when = f"{zoom} mm, try {k + 1} lost at {part:.0%} of the way"
                assert m.now is None and not m.failed, (when, m.done, m.failed)
                out = everywhere(ff.LensMap("", zoom, m.said.items(), ""), zoom, when)
                assert out[0] < (3 if part else 0.5), out
    for k in range(0, 36, 5):                                   # and with one: not a word at one of the tries
        w = World(seed=k, zoom=(12, 40)[k % 2])
        w.of.map_lens(clock.t)
        w.run(200, until=lambda: w.of.mapping is None or w.of.mapping.done == k)
        w.lose = 99
        w.run(200, until=lambda: w.of.mapping is None or w.of.mapping.done > k)
        w.lose = 0
        w.run(200, until=lambda: w.of.mapping is None)
        assert w.of.maps, f"silent at try {k + 1}, at {w.lens.zoom} mm: {w.of.shown().map}"
        out = everywhere(w.of.maps[0], w.lens.zoom, f"silent at try {k + 1}, at {w.lens.zoom} mm")
        assert out[0] < 0.5, out
    outs, luck = [], random.Random(5)
    for k in range(24):                                         # any one report, the lens standing anywhere
        at, zoom = luck.uniform(0, 55), (12, 40)[k % 2]
        w = World(seed=k, zoom=zoom)
        w.lens.at = w.lens.goal = luck.choice((0.0, 1.0, luck.random(), luck.random(), luck.random()))
        w.run(3)
        w.of.map_lens(clock.t)
        w.run(at, until=lambda: w.of.mapping is None)
        w.lose = 1
        w.run(200, until=lambda: w.of.mapping is None)
        assert w.of.maps, f"one lost after {at:.1f} s, at {zoom} mm: {w.of.shown().map}"
        outs.append(everywhere(w.of.maps[0], zoom, f"one lost after {at:.1f} s, at {zoom} mm"))
    # Its last word on the way to one place, and one before that passes for it: 2 in 100 are out by more
    # than 0.5 somewhere, and 2 in 1000 by more than 1.
    outs.sort(reverse=True)
    assert outs[0][0] < 4 and outs[2][0] < 1 and outs[4][0] < 0.5, f"a report lost, and it sends the lens wrong: {outs[:5]}"
    print("   a report lost on the way, be it at which try it will: right all the same   OK")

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
            assert len(mine) == 1 and abs(off) < 3.0, (name, len(mine), off)     # as well as it is mapped so far
        return w, mine

    stopped("the Stop button", lambda w: setattr(w.of, "stop_map", "Stopped."), "Stopped.")
    stopped("the Stop button", lambda w: setattr(w.of, "stop_map", "Stopped."), "Stopped.", zoom=40)
    stopped("the E-STOP", lambda w: w.mm.send_e_stop(), "E-STOP")
    stopped("this mount's E-STOP", lambda w: w.mm.send_e_stop(1), "E-STOP")
    # One more try may go out before the camera has told of the zoom.
    w, mine = stopped("the zoom", lambda w: w.zoom_to(25), "zoom", back=False)
    assert len(mine) in (1, 2) and mine[-1].payload[5] == 1, "it goes by what it found at another zoom"
    w, mine = stopped("Auto Focus", lambda w: w.mm.send_cam_autofocus(1), "Auto Focus was pressed", back=False)
    assert len(mine) == 1 and mine[0].payload[5] == 1, "somebody pressed Auto Focus, and it sent the lens elsewhere"
    w, mine = stopped("the Focus slider", lambda w: w.mm.send_cam_focus(1, 0.7), "slider", back=False)
    assert len(mine) == 1 and abs(w.lens.at - 0.7) < 0.001, "somebody moved the Focus slider, and it moved the lens"
    w, mine = stopped("no camera", lambda w: setattr(w, "cam", False), "not connected", back=False)
    assert not mine, "it sends commands to a camera that is not there"
    for zoom, mapped in ((40, True), (12, True), (12, False)):  # and ended at once, with the lens on its way to an end
        w = ready(zoom, places=(M,), slots=(0,), mapped=mapped)
        w.on(0, M)
        w.press()
        before = w.lens.dioptres()
        w.of.map_lens(clock.t)
        w.run(0.5)
        w.of.stop_map = "Stopped."
        w.run(5)
        assert w.of.mapping is None and abs(w.lens.dioptres() - before) < 4.5 * ff.sharp(zoom, 2.8), (
            f"stopped after half a second, and the lens stays {w.lens.dioptres() - before:+.2f} dioptres off")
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
    for zoom, want in ((12, wide), (40, tele), (22, (wide + tele) / 2), (41, tele), (10, None), (50, None)):
        w.zoom_to(zoom)
        w.run(0.2)
        assert (want is None) == (not w.of._maps()), f"at {zoom} mm it goes by {w.of._maps()}"
        assert want is None or abs(w.of.command(5.0) - want) < 0.001, f"at {zoom} mm: {w.of.command(5.0):.4f} for {want:.4f}"
    print("   between two zooms that are mapped: in between; and beyond them it goes by none   OK")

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


# The operator's own presses on the bench on 2026-12-30, zoomed in, at f/2.9: on which subject, where
# on the rail, and what the lens said when Auto Focus had come to rest.  At 19:22 to 19:30,
SOLVED = {0: ("Subj 1", -894.0, 284.0, 425.0), 1: ("Subj 2", -889.0, 288.0, 419.0),
          2: ("Subj 3", -223.0, -318.0, -440.0), 3: ("Subj 4", -38.0, -359.0, -283.0)}
FIRST_TRY = ((0, -1283.4, 123), (0, -11.9, 261), (0, -11.9, 264), (0, -757.6, 105), (0, -1283.4, 125),
             (0, -1283.4, 138), (0, -11.9, 264), (2, -1283.4, 253), (2, -11.9, 114), (2, -473.0, 118),
             (3, -1283.4, 279), (3, -11.9, 85), (3, -311.9, 100))
# and at 21:12 to 21:23.  From the home end Auto Focus went for something behind the first two.  With
# the slider the operator had it sharp there at 190, or at the next step of that slider, 208.
SECOND_TRY = ((3, -211.9, 91), (3, -512.2, 128), (3, -904.2, 200), (3, -1088.7, 239), (0, -1088.7, 106),
              (0, -955.1, 102), (0, -684.1, 108), (0, -489.2, 139), (0, -412.0, 145), (1, -647.7, 113),
              (1, -1283.4, 128), (1, -494.4, 130), (1, -778.7, 104), (1, -964.8, 106), (1, -1164.8, 115),
              (1, -11.9, 274))
# At 23:04 to 23:16 most of them Set, by eye: from the same place once 204 and once 212.
THIRD_TRY = ((1, -11.9, 271), (1, -11.9, 203.807, "Set"), (1, -372.8, 147.101, "Set"), (1, -646.8, 113),
             (1, -646.8, 113.0, "Set"), (1, -788.2, 105.133, "Set"), (1, -1283.4, 122.357, "Set"), (1, -802.4, 103),
             (1, -802.4, 100.719, "Set"), (1, -11.9, 344), (1, -11.9, 211.898, "Set"), (1, -111.9, 188.753, "Set"),
             (1, -211.9, 171.923, "Set"), (1, -311.9, 147.274, "Set"), (1, -512.0, 128.373, "Set"),
             (1, -612.0, 112.379, "Set"), (1, -791.6, 105.037, "Set"), (1, -1283.4, 126.817, "Set"),
             (0, -11.9, 216.556, "Set"), (0, -370.2, 138.938, "Set"), (0, -866.0, 100.305, "Set"),
             (0, -1190.3, 114.832, "Set"), (0, -1283.4, 125.299, "Set"), (3, -982.8, 219.206, "Set"),
             (3, -1283.4, 288.98, "Set"))


def points(rnd, lens):
    """A lens like that, with one to four subjects, some of them pressed on: the presses, which of them
    found something else, and of each subject where it was taught, how far away it really is from
    somewhere on the rail, and whether it was moved since."""
    (ahead, each), (a, e) = ff.LENSES.get(lens, ff.ANY)
    ahead, each = rnd.gauss(ahead, a), max(1.0, rnd.gauss(each, e))
    presses, wrong, subjects = [], set(), []
    for _ in range(rnd.randint(1, 4)):
        x, y, z = (round(rnd.uniform(-1200, 0)), round(rnd.uniform(-350, 350)),
                   rnd.choice((-1, 1)) * round(rnd.uniform(350, 1100)))
        seen = rnd.random() < 0.7
        far = seen and rnd.random() < 0.1               # somebody has moved it, and focused by eye
        along, away = (rnd.gauss(0, ff.Scale.FAR if far else ff.Scale.SIDE) for _ in "xy")

        def really(rail, x=x, side=math.hypot(y, z), along=along, away=away):
            return math.hypot(x - rail + along, side + away)
        subjects.append(((x, y, z), really, far))
        for _ in range(rnd.randint(2 * far, 6)):
            rail = rnd.uniform(-1283, 0)
            sure = far or seen and rnd.random() < 0.4
            bad = not sure and rnd.random() < 0.1
            d = 1000 / (really(rail) + bad * rnd.uniform(200, 500) - ff.LENS)
            d += rnd.gauss(0, math.hypot(ff.scatter(40, 2.8), ff.Scale.RULE))
            said_ = (ff.LENS + 1000 / d - ahead) / each if d > 0 else math.inf
            if said_ > 20:
                p = ff.Press(lens, 40.0, 2.8, said_ if said_ < ff.LAST else math.inf, rail, (x, y, z),
                             math.dist((x, y, z), (rail, 0, 0)), sure=sure)
                presses.append(p)
                wrong |= {id(p)} if bad else set()
    return presses, wrong, subjects, lambda number: 1000 / max(50.0, ahead + each * number - ff.LENS)


def learning():
    """How far out it is, and does it know that?  In times of what it says of its own doubt, and of what
    can be seen; and which ones it leaves out."""
    for lens, most, moved, found in (("OLYMPUS M.12-40mm F2.8", 1.15, 3.2, 0.9), ("Another lens", 1.9, 3.5, 0.84)):
        rnd = random.Random(7)
        doubts, outs, right, wrong = {True: [], False: []}, {True: [], False: []}, [], []
        for _ in range(600):
            presses, odd, subjects, focused = points(rnd, lens)
            s = ff.Scale(presses, lens)
            for p in presses:
                (wrong if id(p) in odd else right).append(s.odd(p))
            for subject, really, far in subjects:
                for rail in (rnd.uniform(-1283, 0) for _ in range(3)):
                    at = ff.Spot(math.dist(subject, (rail, 0, 0)), subject, rail, 40.0, 2.8)
                    out = abs(focused(s.says(at)) - 1000 / (really(rail) - ff.LENS))
                    doubts[any(p.subject == subject for p in presses)].append(min(3.0, out / s.doubt(at)))
                    outs[far].append(out / ff.sharp(40, 2.8))
        sure = {k: math.sqrt(sum(x * x for x in v) / len(v)) for k, v in doubts.items()}
        mean = {k: sum(v) / len(v) for k, v in outs.items()}
        assert 0.92 < sure[True] < 1.12 and 0.85 < sure[False] < 1.25, f"{lens}: as far out as it says, times {sure}"
        assert mean[False] < most and mean[True] < moved, f"{lens}: out by {mean} times what can be seen"
        assert sum(right) < 0.006 * len(right) and sum(wrong) > found * len(wrong), (
            f"{lens}: of {len(right)} right ones it leaves out {sum(right)}, and of {len(wrong)} others {sum(wrong)}")
        for d in (400.0, 500.0):                    # one press, and another subject as far away: in doubt are
            s = ff.Scale([ff.Press(lens, 40.0, 2.8, (d - 70) / 4.4, 0.0, (0, 0, d), d)], lens)    # that press,
            place = ff.Scale.SIDE * 1000 / (d - ff.LENS) ** 2                # and where each of the two stands
            want = math.sqrt(ff.scatter(40, 2.8) ** 2 + ff.Scale.RULE ** 2 + 2 * place ** 2)
            has = s.doubt(ff.Spot(d, (-600, 0, d), -600.0, 40.0, 2.8))
            assert 0.95 < has / want < 1.02, f"{lens}: another subject, {d:g} mm away: it says {has:.3f} for its doubt, not {want:.3f}"
        # Auto Focus finds what is behind it, again and again, always as far behind.  Nobody has looked,
        # so that is no subject that was moved.
        for behind in (100.0, 120.0, 140.0):
            for n in (2, 3, 4):
                presses = [ff.Press(lens, 40.0, 2.8, (math.dist(s, (-at, 0, 0)) + (k == 0) * behind - 70) / 4.4, -at, s,
                                    math.dist(s, (-at, 0, 0)))
                           for k, s in enumerate(x[1:4] for x in BENCH.values()) for at in (*AIMS, 300.0)[:n if k == 0 else 3]]
                s = ff.Scale(presses, lens)
                out = [s.ahead + s.each(40) * s.says(p) - p.distance for p in presses[:n]]
                assert max(map(abs, out)) < 25, f"{n} times {behind:g} mm behind it, and it is taken for {out} mm farther away"
        print(f"   {lens}, 600 times any presses on any subjects: out by {mean[False]:.1f} times what can be seen, and by\n"
              f"   {mean[True]:.1f} on one that was moved; that is {sure[True]:.2f} times what it says of its own doubt   OK")


def meaning():
    begin("3. what the camera means")
    learning()
    for name in ("OLYMPUS M.12-40mm F2.8", "a lens nobody knows"):
        w = World(zoom=40, f=2.9, name=name)
        for slot, x in SOLVED.items():
            w.teach(slot, *x)
        w.run(0.5)
        of = w.of
        for n, (slot, rail, number) in enumerate(FIRST_TRY + SECOND_TRY, 1):
            p = ff.Press(of.lens, 40, 2.9, float(number), rail)
            of._note(p, slot, of._subject(slot), True)
            odd = sorted(x.said for x in of.presses if of.scale().odd(x))
            behind = [x.said for x in of.presses if x.rail == -11.9 and x.slot < 2]
            # A lens that is known gives them away at once, and another with the third subject.
            if n >= (2 if "OLYMPUS" in name else 11):
                assert odd == sorted(behind), f"{name}, after {n} presses {odd} pass for odd, and it is {behind}"
                assert of.scale().odd(p) == (p.said > 280 or p.said in behind)
                assert ("behind Subj" in of.press_said) == of.scale().odd(p), of.press_said
        s = of.scale()
        assert len(of.presses) == 25 and 60 < s.ahead < 90 and 4.3 < s.each(40) < 4.5, (len(of.presses), s._line)
        fine = [p for p in of.presses if not s.odd(p)]
        off = sorted(round(abs(s.out(p, p.said)) / ff.sharp(40, 2.9), 2) for p in fine)
        assert len(fine) == 23 and off[11] < 0.75 and off[19] < 2.3 and off[-1] < 4.0, f"it leaves them by {off} of sharp"
        there = of._spot(1, -11.9)
        first = s.says(there)
        assert 205 < first < 220, f"it was sharp at 190 to 217, and it goes to {first:.0f}"
        was = {(slot, rail): s.says(of._spot(slot, rail)) for slot in SOLVED for rail in (-1283.4, -640.0, -11.9)}
        kept = list(of.presses)
        of._note(ff.Press(of.lens, 40, 2.9, 190.0, -11.9, sure=True), 1, of._subject(1), True)
        s = of.scale()
        assert len(of.presses) == 25 and abs(1000 / of._right(ff._Move(0.0), 1, -11.9) - 190) < 0.01, \
            "Set by eye, the mount stands there, and it goes elsewhere"
        assert 190 < s.says(there) < first - 1, f"190 was Set, and it goes by {s.says(there):.1f} as before, {first:.1f}"
        for (slot, rail), number in was.items():
            now = s.says(of._spot(slot, rail))
            assert abs(now - number) < 0.02 * number, f"Set there, and {SOLVED[slot][0]} at {rail:g} goes from {number:.0f} to {now:.0f}"
        assert [x.said for x in of.presses if s.odd(x)] == [264.0], [x.said for x in of.presses if s.odd(x)]
        # The third try instead of that.
        of.presses, of._scale = kept, None
        for slot, rail, number, *set_ in THIRD_TRY:
            p = ff.Press(of.lens, 40, 2.9, float(number), rail, sure=bool(set_))
            of._note(p, slot, of._subject(slot), True)
            assert of.scale().odd(p) == (number in (271, 344)), f"{number} on {SOLVED[slot][0]}: {of.press_said}{of.set_said}"
        s = of.scale()
        assert len(of.presses) == 34 and 60 < s.ahead < 75 and 4.4 < s.each(40) < 4.65, (len(of.presses), s._line)
        for slot in (0, 1, 3):
            # By the line, all the way: it neither stops nor hurries where one was Set a little out.
            way = [of._spot(slot, -float(rail)) for rail in range(12, 1284, 10)]
            for a, b in zip(way, way[1:]):
                if abs(b.distance - a.distance) > 2:
                    rate = (s.says(b) - s.says(a)) / (b.distance - a.distance) * s.each(40)
                    assert 0.9 < rate < 1.1, f"{SOLVED[slot][0]}, at {a.rail:g}: {rate:.2f} times as quick as the line"
        # And where one was Set the lens comes to rest at that.  A hundredth of the rail away, almost.
        for p in (p for p in of.presses if p.sure):
            still, on_the_way = ff._Move(0.0), ff._Move(0.0, rest=0.0)
            assert abs(1000 / of._right(still, p.slot, p.rail) - p.said) < 0.01, (p, of._right(still, p.slot, p.rail))
            assert of._right(on_the_way, p.slot, p.rail) == s.close(of._spot(p.slot, p.rail))
    print("   the operator's 29 presses: the ones that landed behind the subject are left out, at once\n"
          "   or from the third subject on, and none that was right; Set by eye there: that, once it stands there   OK\n"
          "   the 21 that they have Set at the third try, by eye: past them along one even curve   OK")

    for k, (each, ahead, name) in enumerate((
            (4.4, 80.0, ""), (4.7, 45.0, "OLYMPUS M.12-40mm F2.8"), (4.2, 95.0, "OLYMPUS M.12-40mm F2.8"),
            (3.05, 230.0, ""), (3.0, 100.0, ""), (1.0, 60.0, ""), (6.0, 30.0, ""), (4.4, -40.0, ""))):
        lines, what = len(Keep.lines), f"{each} mm each, from {ahead}"
        w = ready(40, seed=k, each=each, ahead=ahead, name=name or "Another lens")
        assert not said("THAT PRESS IS ODD", lines), f"{what}: {w.of.scale()._line}"
        for slot in SLOTS:
            for at in (A, 330.0, M, 960.0, B):
                w.rail = at
                spot = w.of._spot(slot, w.x())
                out = w.out(slot, w.of.scale().says(spot))
                near = 1000 / (w.away(slot) - ff.LENS) ** 2
                # Auto Focus is out by twice what is sharp at most, and says whole numbers.
                most = 2 * ff.sharp(40, 2.8) + 0.6 * each * near + (0.025 if at in AIMS else 0.03 + 15 * near)
                assert abs(out) < most, \
                    f"{what}, subject {slot} at {at}: {out:+.3f} dioptres out, at most {most:.3f}"
                assert w.of.scale().known(spot), f"{what}: pressed at three places, and {slot} is not known at {at}"
    print("   eight lenses that count differently: no press is doubted, and right after three on each subject   OK")

    # Something stands in the way at the far end, or the wall behind has more to focus on.
    for sees, where in ((-260.0, "in front of"), (900.0, "behind"), (1e6, "behind")):
        w = ready(40, seed=5)
        w.on(3, B)
        before = {(slot, at): w.of.scale().says(w.of._spot(slot, -at)) for slot in SLOTS for at in (A, 330.0, M, 960.0, B)}

        def moved():
            now = {(slot, at): w.of.scale().says(w.of._spot(slot, -at)) for slot, at in before}
            return {k: round(now[k] / before[k] - 1, 3) for k in before if abs(now[k] / before[k] - 1) >= 0.03}

        def stands():
            return 1000 / w.of._right(ff._Move(0.0), 3, -B)     # where the lens comes to rest there
        n, lines = len(w.of.presses), len(Keep.lines)
        w.sees = w.away(3) + sees
        w.press()
        s = w.of.shown()
        assert f"{where} Subject 4, so it is left out" in s.press and "press Set" in s.press, s.press
        assert len(w.of.presses) == n + 1 and said("THAT PRESS IS ODD", lines), "the one that was right there is gone"
        assert "at 3 places, 1 left out" in dict(s.subjects)["Subject 4"], s.subjects
        assert not moved(), f"{sees} mm off on subject 3, and that changed {moved()}"
        # It was right: that is what somebody wants to be sharp.
        w.set()
        odd = w.of.presses[-1]
        assert odd.sure and len(w.of.presses) == n and "Focus set for Subject 4" in w.of.shown().set, (odd, len(w.of.presses))
        assert f"{where} it" in w.of.shown().set, f"nobody is told that the other points have it elsewhere: {w.of.shown().set}"
        now = stands()
        assert now == odd.said or abs(now / odd.said - 1) < 0.005, f"somebody has Set {odd.said:g}, and it goes to {now:.0f}"
        assert all(slot == 3 for slot, _ in moved()), f"Set on subject 3, and that changed {moved()}"
        # Auto Focus there again, whatever it finds now: it stays as it was Set, until it is Set again.
        for other, words_ in ((w.sees, "keeps the focus that was Set here"), (w.away(3) - 600.0, "Set here stays"),
                              (None, "keeps the focus that was Set here")):
            w.sees = other
            w.press()
            stays = stands()
            assert abs(stays / now - 1) < 0.001, f"it was Set to {now:.1f}, and Auto Focus made that {stays:.1f}"
            assert words_ in w.of.press_said, w.of.press_said
            assert "at 3 places" in dict(w.of.shown().subjects)["Subject 4"], w.of.shown().subjects
        w.set()
        now = w.of.scale().says(w.of._spot(3, -B))
        assert sum(p.sure for p in w.of.presses) == 1 and abs(now / before[3, B] - 1) < 0.08, (before[3, B], now)
        assert abs(stands() / w.of.presses[-1].said - 1) < 1e-6 and not moved(), (stands(), w.of.presses[-1].said, moved())
        assert w.of.shown().set == f"Focus set for Subject 4, {w.of.presses[-1].distance / 10:.0f} cm away.", w.of.shown().set
    print("   one that landed in front of the subject or behind it: the window says so, and nothing goes by it;\n"
          "   Set: then it does, there, and Auto Focus does not change that any more   OK")

    # The first one ever is odd.  No other is doubted for that, and by the third place it is known
    # which one was wrong; at once, if the lens is known.
    for name in ("OLYMPUS M.12-40mm F2.8", "Another lens"):
        for seed in range(3):
            for first in (AIMS, AIMS[::-1], AIMS[1:]):          # there again at once, or later, or never
                w = ready(40, places=(), slots=(), seed=seed, name=name)
                w.on(0, B)
                w.sees = w.away(0) - (220.0 if "OLYMPUS" in name else 150.0)
                w.press()
                w.sees, bad = None, w.of.presses[0]
                assert w.of.scale().odd(bad) == ("OLYMPUS" in name), (name, w.of.press_said)
                for slot in SLOTS:
                    for at in first:
                        w.on(slot, at)
                        w.press()
                        assert not w.of.scale().odd(w.of.presses[-1]), (name, seed, slot, at, w.of.press_said)
                left = [p for p in w.of.presses if w.of.scale().odd(p)]
                assert left == ([] if B in first else [bad]), (name, seed, left)
                for slot in SLOTS:
                    out = w.out(slot, w.of.scale().says(w.of._spot(slot, w.x())))
                    assert abs(out) < 0.1, f"{name}, seed {seed}: {out:+.3f} dioptres out on {slot} at the end of all"
                assert f"at {len(first)} places" in dict(w.of.shown().subjects)["Subject 1"], w.of.shown().subjects
    print("   the very first one was odd: that is found out, and no other is doubted for it   OK")

    # Two against each other: only a lens that is known tells which is wrong.  A third one does.
    pair = [ff.Press("L", 40.0, 2.8, n_, -100.0 * i, (10 * i, 0, 640), 640.0) for i, n_ in enumerate((128.0, 75.0, 129.0))]
    for name, there, wrong in (("Another lens", pair[:2], []), ("OLYMPUS M.12-40mm F2.8", pair[:2], pair[1:2]),
                               ("Another lens", pair, pair[1:2])):
        s = ff.Scale(there, name)
        assert [p for p in there if s.odd(p)] == wrong, (name, [(p.said, s.odd(p)) for p in there], s._line)
    print("   two that contradict each other: it is not said which is wrong, unless the lens is known   OK")

    # A lens whose numbers are hundredths of a foot, and the first three of its nine presses are wrong:
    # only the lines through two of them lead to the one that is right.
    nine = ((1315, 254), (915, 313), (880, 125), (1395, 382), (440, 69), (1280, 344), (485, 84), (1225, 326), (560, 108))
    ps = [ff.Press("L", 40.0, 2.8, float(n_), 0.0, (i, 0, d), float(d)) for i, (d, n_) in enumerate(nine)]
    s = ff.Scale(ps, "Another lens")
    assert [i for i, p in enumerate(ps) if s.odd(p)] == [0, 1, 2] and abs(s.each(40) - 3.05) < 0.1, (s._line, s._odd)
    far_away = ff.Spot(300000.0, (0, 0, 300000), 0.0, 40.0, 2.8)
    assert s.says(far_away) == math.inf and s.close(far_away) == 0.0, "300 m away, and not at infinity"
    print("   many wrong ones, on a lens that counts from elsewhere: those, and no others   OK")

    # Two at almost the same place are out in opposite ways.  From there on it is one or the other,
    # and never more than either of them.
    twice = [ff.Press("L", 40.0, 2.8, n_, r, (500, 0, 8000), 8000.0) for r, n_ in ((-600.0, 1650.0), (-640.0, 1980.0))]
    s = ff.Scale(twice)
    most = max(abs(s.off(p)) for p in twice)
    for rail in range(-1300, 0, 20):
        at = ff.Spot(8000.0, (500, 0, 8000), float(rail), 40.0, 2.8)
        assert abs(s.out(at, math.inf) + 1000 / (8000 - ff.LENS)) <= most + 1e-9, rail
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

    # What was Set has its hold at its place and at its zoom, and lets go little by little: a mount that
    # comes to rest near there, or is zoomed on the way, gets no jump from it.
    w = ready(40)
    w.on(0, M)
    for at, by in ((M, 0.12), (M + 45.0, -0.10)):
        w.on(0, at)
        w.by_eye(by)
        w.set()
    of, still, adv = w.of, ff._Move(0.0), w.mm.state(1).cam_adv
    s, sets = of.scale(), [p for p in of.presses if p.sure]
    assert len(sets) == 2 and all(abs(1000 / of._right(still, 0, p.rail) - p.said) < 0.01 for p in sets), sets
    line = [of._right(still, 0, -at / 2) - s.close(of._spot(0, -at / 2)) for at in range(1000, 1700)]
    most = max(abs(ff._close(p.said) - s.close(p)) for p in sets)
    assert line[0] == line[-1] == 0.0 and max(map(abs, line)) <= most + 1e-9 and most > 0.1, (most, line[0], line[-1])
    assert max(abs(a - b) for a, b in zip(line, line[1:])) < 0.06 * most, "half a mm farther, and it jumps"
    line = []
    for zoom in range(400, 280, -1):
        adv["zoom_mm"] = zoom / 10
        line.append(of._right(still, 0, -M) - of.scale().close(of._spot(0, -M)))
    assert abs(line[0]) > 0.1 and line[-1] == 0.0 and max(abs(a - b) for a, b in zip(line, line[1:])) < 0.06 * abs(line[0]), line
    # The app has just started, and the lens has not said its zoom yet; or it never says it.
    adv["zoom_mm"] = 40.0
    assert abs(1000 / of._right(still, 0, -M) - sets[0].said) < 0.01
    for zoom in (None, 40.0):
        sets[0].zoom, of._scale = zoom, None
        for now in (None, 40.0):
            adv["zoom_mm"] = adv["focal_mm"] = now
            goes = of._right(still, 0, sets[0].rail)
            assert (abs(goes - ff._close(sets[0].said)) < 1e-4) == (zoom == now), (zoom, now, goes)
    print("   what was Set has its hold there and at that zoom, and lets go of it without a jump   OK")

    # Zoomed out the numbers mean a little less.  The presses there tell that, and it is known in between.
    for zoomed in (0.2, -0.15):
        w = World(zoom=40, zoomed=zoomed)
        for slot, x in BENCH.items():
            w.teach(slot, *x)
        for zoom in (40, 12):
            w.zoom_to(zoom)
            w.run(1.0)
            for slot in SLOTS:
                for at in AIMS:
                    w.on(slot, at)
                    w.press()
        s = w.of.scale()
        for zoom in (40, 25, 12):
            w.lens.zoom = zoom
            ratio = s.each(zoom) / w.lens.each
            assert abs(ratio - 1) < (0.03 if zoom == 40 else 0.1), f"at {zoom} mm it takes them for {ratio:.2f} times that"
    print("   zoomed out the lens counts otherwise: that is learned as well   OK")


def presses():
    begin("4. whose a press is")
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
    w.on(2, B)
    w.mm.send_cam_autofocus(1)
    w.run(0.5)                                                  # and off it goes, with Auto Focus still hunting
    w.slide(A, 40)
    w.run(8, until=lambda: w.of._pressed is None)
    assert len(w.of.presses) == n and "was moving" in w.of.press_said, (w.of.presses[-1], w.of.press_said)
    print("   pressed while the mount moves, or just before: counts for nothing, and it says so   OK")

    # The fault that cameras get that have been on for days: a press does nothing.
    w.on(3, M)
    w.lens.alive, n, lines = False, len(w.of.presses), len(Keep.lines)
    w.press()
    assert len(w.of.presses) == n and "did not move" in w.of.press_said, (len(w.of.presses) - n, w.of.press_said)
    assert "at its own switch" in w.of.press_said and said("THE LENS SAID NOTHING", lines)
    w.lens.alive, w.cam = True, False
    w.press()
    assert len(w.of.presses) == n and w.of.press_said == ff.NOT_READY.format("Auto Focus"), w.of.press_said
    assert said("nothing learned, The camera is not connected.", lines), "the log does not say why"
    w.cam = True
    w.press()
    assert len(w.of.presses) == n + 1, w.of.press_said
    print("   the camera's Auto Focus is dead, or the camera is off: where the lens happens to be is not\n"
          "   learned, and it says what to do   OK")

    # Twice within a second, as on 2026-12-31 at 12:19:15.  The lens had said where it is before the
    # second press, had nothing new to say after it, and was called dead.
    real, luck = w.lens_told, w.af
    def at_once(what, value):                                   # no hunting: the same place, no second word
        real(what, value)
        if what == 1: w.lens.goal, w.hunt = w.hunt[-1][1], []
    w.lens_told, w.af = at_once, 0.0
    for times in (2, 3):
        w.slider(0.2)
        n, lines, before = len(w.of.presses), len(Keep.lines), w.of.said
        for _ in range(times - 1):
            t = clock.t
            w.mm.send_cam_autofocus(1)
            w.run(3, until=lambda: w.of._said_t > t or w.of.said != before and clock.t > t + 1)
        w.press()
        assert len(w.of.presses) == n and "Focus learned for Subject 4" in w.of.press_said, (times, w.of.press_said)
        assert not said("THE LENS SAID NOTHING", lines), said("THE LENS SAID NOTHING", lines)
        assert said(f"cam1 Auto Focus: the lens says {w.of.said:g} (was {before})", lines), Keep.lines[lines:]
    # The second one lands elsewhere, and is pressed just as the first has nearly come to rest.
    w.slider(0.2)
    t = clock.t
    w.mm.send_cam_autofocus(1)
    w.run(9, until=lambda: w.of._said_t > t and clock.t - w.of._said_t > ff.REST_S - 0.25)
    assert w.of._pressed and w.of._pressed.spoke, "the first one was not waited for any more"
    w.sees, first = 1.05 * w.away(3), w.of.said
    w.press()
    assert w.of.said != first and w.of.presses[-1].said == w.of.said, (first, w.of.said, w.of.presses[-1].said)
    w.sees, w.lens_told, w.af = None, real, luck
    w.lens.alive, lines = False, len(Keep.lines)
    w.mm.send_cam_autofocus(1)
    w.run(1.1)
    w.press()
    assert "at its own switch" in w.of.press_said and said("THE LENS SAID NOTHING", lines), w.of.press_said
    w.lens.alive = True
    print("   pressed twice in a second: that is one press, and not a dead lens   OK")

    w.on(3, B)
    n = len(w.of.presses)
    w.just_on()
    w.press()
    assert len(w.of.presses) == n + 1, w.of.press_said
    p = w.of.presses[-1]
    assert abs(w.out(3, p.said)) < 2.1 * ff.sharp(12, 2.8), f"not where the lens came to rest: {p.said:g}"
    assert p.f is None and ff.scatter(p.zoom, p.f) > 0.01 and "0.00" not in w.of.shown().lens, (p, w.of.shown().lens)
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
                assert w.of.press_said == ff.NOT_READY.format("Auto Focus"), (last, w.of.press_said)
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
    w.recall(M, 0.0, 0.0, over=1.0)
    w.run(3)
    w.on(3, M)
    assert w.of._zero and max(abs(a - b) for a, b in zip(w.of._zero, w.ref)) < 0.1, \
        f"a subject was chosen, so it was said where the camera is aimed: {w.of._zero}"
    # Also if it is asked where it is ten times a second, and the first answer from its way there
    # comes together with that.  Of 200 it was missed 3 times.
    for seed in range(150):
        v = bench(ref_heard=False, seed=seed, recorded=True)
        v.recall(M, 0.0, 0.0, over=1.0)
        v.run(3)
        v.on(3, M)
        assert v.of._zero, f"a subject was chosen, and it is not known where the camera is aimed (draw {seed})"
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


def by_hand():
    begin("5. focused by hand")
    near = 0.12                                                 # so many dioptres nearer than the trial has it: as on the bench

    def off(w, t0=0.0, t1=math.inf):
        """How far the lens is off the subject, from then to then: more than 0, too near."""
        return [a - b for t, _, a, b in w.log if t0 <= t <= t1]

    def start(w, to, speed=100, pause=2.0, put=None):
        """A slide: how much the focus jumps against the subject in its first second, 0.02 or 0.03 being
        the slide's own.  Or if the lens is still on its way: how far from where it was put it is then."""
        was, t0 = off(w)[-1] if put is None else put, clock.t
        w.run(w.slide(to, speed) + pause)
        first = off(w, t0 if put is None else t0 + 0.6, t0 + 1.0)
        assert w.focus_sent(t0), f"it does not follow: {w.of.shown().now} {w.of.trouble}"
        return max(abs(x - was) for x in first), max(abs(x) for x in off(w, clock.t - 0.5))

    # The curve does not go through every press.  Here a subject's sides are up to 3 cm apart, and by
    # so much the focus may be out at the other end: on the bench Auto Focus had 123 to 138 there.
    fine = 4 * ff.sharp(40, 2.8)
    # "for subject one I tried setting focus to 83 but as soon as it started sliding to the other end,
    # it popped to an out of focus setting."
    for wait in (2.5, 0.3, 0.05):                               # and off it goes, at once or a little later
        w = ready(40)
        w.on(0, A)
        w.sees = w.away(0) + 250.0
        w.press()
        w.sees = None
        assert "behind Subject 1" in w.of.press_said, w.of.press_said
        w.by_eye(near, wait)
        w.run(1.0 - min(1.0, wait), until=lambda: abs(off(w)[-1] - near) < 0.01)
        there = w.focus_sent()[-1][1]
        jump, end = start(w, B)
        assert jump < 0.04, f"{wait} s after it was focused by hand it slides, and the focus jumps by {jump:.2f} dioptres"
        assert end < fine, f"and at the other end it is {end:.3f} out"
        start(w, A)
        assert abs(w.focus_sent()[-1][1] - there) < 0.0011, "and back again it does not find where it was put"
        assert not any(p.sure for p in w.of.presses), "nobody has pressed Set"
    print("   put where somebody saw that it was sharp, and off it goes: no jump, right at the other end, and back\n"
          "   it is where it was put   OK")

    # It was Set there before.  Later somebody has it elsewhere: that is the last word, until they Set it.
    w = ready(40)
    w.on(0, A)
    w.by_eye(-near)
    w.set()
    w.by_eye(near)
    there = w.focus_sent()[-1][1]
    start(w, B)
    start(w, A)
    assert abs(w.focus_sent()[-1][1] - there) < 0.0011, "put by hand where it was Set before, and it goes back to that"
    # The subject has come 15 cm nearer to the rail.  Whoever focuses on it by hand has seen that, and
    # it counts for the next stretch of the way too, not only for that place.
    w = ready(40, depth=0.0)
    x, side = -BENCH[0][1], math.hypot(*BENCH[0][2:4]) - 150.0
    real = w.away
    w.away = lambda slot: math.hypot(w.rail - x, side) if slot == 0 else real(slot)
    w.on(0, B)
    w.by_eye(0.0)
    t0 = clock.t
    w.slide(M, 40)
    w.run(3)
    out = max(abs(x) for x in off(w, t0))
    assert out < 0.3, f"it stands 15 cm nearer than it was taught, focused by hand, and on its way it is {out:.2f} out"
    w = ready(40, places=(M,))
    for first in (0.3, 0.01):                                   # Auto Focus, and the slider before that is done
        w.on(0, A, wait=3.0)
        n = len(w.of.presses)
        w.mm.send_cam_autofocus(1)
        w.run(first)
        w.by_eye(near, 3.0)
        there = w.focus_sent()[-1][1]
        assert w.of.shown().press == "" and len(w.of.presses) == n, (w.of.shown().press, w.of.presses[-1])
        start(w, B)
        start(w, A)
        assert abs(w.focus_sent()[-1][1] - there) < 0.0011, f"the slider {first} s after Auto Focus, and it goes by that"
    w = ready(40)
    w.on(0, A)
    w.by_eye(near)
    w.press()                                                   # and then Auto Focus: that is the last word
    w.on(0, A)
    jump, _ = start(w, B)
    assert jump < 0.04 and abs(off(w)[-1]) < fine, jump
    start(w, A)
    assert abs(off(w)[-1]) < fine, "Auto Focus was pressed since, and it goes back to where the slider had it"
    w.slide(B, 100)                                             # during a move the lens is theirs,
    w.run(3)
    w.by_eye(0.0)
    w.run(40, until=lambda: w.state == MountState.IDLE)
    w.by_eye(-near, 0.0)
    w.run(3)
    jump, _ = start(w, A)                                       # and the next one begins with that
    assert jump < 0.04, f"focused at the end of a move, and the next one begins with a jump of {jump:.2f}"
    for pause in (0.1, 0.5, 1.0):                               # it has only just stood, and is off again
        w = ready(40)
        w.on(0, A)
        over = w.slide(B, 100)
        w.run(over + 1, until=lambda: w.state == MountState.IDLE)
        w.run(pause)
        w.by_eye(near, 0.4)
        jump, end = start(w, A, put=near)
        assert jump < (0.13 if pause < 0.5 else 0.05) and end < fine, (
            f"focused {pause} s after the mount stood: a jump of {jump:.2f}, and {end:.2f} out at the other end")
    # Sharp for a moment in the middle of a slide: that is not where the mount stops later.
    w = ready(40)
    w.on(0, A)
    over = w.slide(B, 100)
    w.run(2)
    w.by_eye(0.0, over + 1)
    was = off(w)[-1]
    assert abs(was) > 0.4, "left alone, and it is not out"
    start(w, A)
    _, end = start(w, B)
    assert end < fine, f"focused in the middle of a slide, and from then on it is {end:.2f} out at its end"
    print("   the last word counts, be it Auto Focus or the slider, and be it at the end of a move; but what was\n"
          "   put in the middle of a slide counts for no other place   OK")

    # Auto Focus missed, and nobody puts it right: over to the subject, but not all at once; and
    # that one press does not spoil the rest of the way, nor does one that was only a little out.
    for zoom, by in ((40, 250.0), (40, 80.0), (12, 200.0)):
        w = ready(zoom)
        w.on(0, A)
        w.sees, w.af = w.away(0) + by, 0.0                      # it misses by just so much
        w.press()
        w.sees = None
        was, t0 = off(w)[-1], clock.t
        assert zoom < 40 or was < -0.04, was
        w.run(w.slide(B, 30) + 2)
        early, late = off(w, t0, t0 + 1.0), off(w, t0 + 4.0)
        assert zoom < 40 or max(early) < 0.6 * was, f"{by:g} mm behind: {was:+.2f} dioptres, and at once {max(early):+.2f}"
        way = off(w, t0, t0 + 4.0)
        step = max(b - a for a, b in zip(way, way[1:]))
        assert step < 0.4 * abs(was) + 0.015 + 0.25 * ff.sharp(zoom, 2.8), f"{zoom} mm: a step of {step:.2f} dioptres, of {-was:.2f}"
        mean = sum(map(abs, late)) / len(late)
        assert mean < 1.8 * as_good(zoom, 2.8), f"{zoom} mm, {by:g} mm behind: {mean:.3f} dioptres out on average from there on"
    w = ready(40)                                               # and also if the mount stands long before
    w.on(0, A)
    w.sees = w.away(0) + 250.0
    w.press()
    w.sees = None
    w.run(w.slide(A + 20, 100, accel=200))
    assert w.state == MountState.IDLE and off(w)[-1] < -0.05, (w.state, off(w)[-1])
    w.run(4)
    there = w.of.command(w.of.scale().close(w.of._spot(0, w.x())))
    assert abs(w.focus_sent()[-1][1] - there) < 0.0006, (
        f"the mount stood, and the lens stayed at {w.focus_sent()[-1][1]:.4f}, on its way to {there:.4f}")
    print("   Auto Focus missed, or was a little out: over to the subject in three seconds, and not in one jump   OK")

    w = ready(40)
    w.of.switch(False)
    w.on(0, M)
    w.by_eye(near)
    there = w.focus_sent()[-1][1]
    w.of.switch(True)
    w.run(w.turn(2) + 2.0)                                      # to another subject: with the head, from there
    assert abs(off(w)[-1]) < fine, f"the slider was moved for subject 0, and subject 2 is {off(w)[-1]:+.3f} out"
    w.run(w.turn(0) + 2.0)
    assert abs(w.focus_sent()[-1][1] - there) < 0.0011, "back on the subject, and not where it was put for it"
    for gap in (0.02, 0.05, 0.08, 0.11):                        # and off to another one in the same moment
        w.on(0, M, wait=3.0)
        w.by_eye(near + gap, gap)
        there = w.focus_sent()[-1][1]
        w.run(w.turn(2) + 2.0)
        assert abs(off(w)[-1]) < fine, f"{gap} s before the turn the slider was moved, and the turn is not followed"
        w.run(w.turn(0) + 2.0)
        assert abs(w.focus_sent()[-1][1] - there) < 0.0011, f"{gap} s before the turn it was put there, and it is lost"
    w.run(w.recall(300.0, 20.0, 5.0) + 1.0)                     # away from the subject, which stays chosen
    w.slider(0.5)
    w.run(w.turn(0) + 2.0)
    assert abs(off(w)[-1]) < fine, "it was focused on something else, and passes for the focus of the subject"
    over = w.recall(300.0, 20.0, 5.0)                           # and on the way there: the next move is followed
    w.run(over / 2)
    w.slider(0.5, over)
    w.run(w.turn(0) + 2.0)
    assert abs(off(w)[-1]) < fine, f"focused during a recall, and the next move is not followed: {w.of.shown().now}"
    # The trial had it on another subject last; then Auto Focus misses this one, and off it goes
    # before that is learned.
    jumps = []
    for seed in range(6):
        w = ready(40, seed=seed)
        w.on(0, A)
        w.run(w.slide(M, 60) + 2.0)
        w.of.switch(False)
        w.run(w.turn(2) + 2.0)
        w.of.switch(True)
        w.sees, w.af = w.away(2) + 60.0, 0.0
        w.mm.send_cam_autofocus(1)
        w.run(1.6)
        w.run(5, until=lambda: not w.of._hunts(clock.t))
        was, w.sees = off(w)[-1], None
        assert w.of._pressed is not None and was < -0.1, (w.of._pressed, was)
        jump, _ = start(w, B)
        jumps.append((jump < 0.6 * -was, f"Auto Focus was {was:+.2f} out, and in its first second the slide jumps by {jump:.2f}"))
    # One in fifty: the lens has a word more to say just as it sets off, so it does still hunt.
    assert sum(good for good, _ in jumps) >= 4, jumps
    # Off it goes a second after Auto Focus was pressed, as five times on the first evening.  Nobody
    # knows yet where that comes to rest, and what the lens says is from its way there.
    def hunting(w, wait, miss=0.0):
        """It is 6 cm in front of the subject; Auto Focus takes it there, or so far behind; and so
        long goes by.  When it has come to rest."""
        w.lens.goal = w.lens.place_for(w.away(w.subject) - 60.0)
        w.run(3)
        w.sees = w.away(w.subject) + miss
        w.mm.send_cam_autofocus(1)
        w.run(wait)
        return clock.t - wait + 1.65
    late = []
    for wait, seed in itertools.product((0.3, 1.0, 1.6), range(8)):
        w = ready(40, seed=seed)
        w.on(2, M)
        w.press()
        done = hunting(w, wait, 60.0 * (seed % 2))
        w.slide(B, 40)
        w.run(done - clock.t)
        left = abs(off(w)[-1])
        w.run(2.0)
        worst = max(map(abs, off(w, done)))
        if worst >= left + fine:
            late.append(f"off it goes {wait} s after Auto Focus was pressed, that was {left:.2f} out, and then "
                        f"it is {worst:.2f} out: it began where the lens was on its way")
        assert abs(off(w)[-1]) < fine, f"and two seconds later it is {off(w)[-1]:+.2f} out"
    assert not late, f"{len(late)} of 24: {late[0]}"
    # On the bench it was silent for 1.2 s once, and then said that it had come to rest elsewhere.
    silent = 0
    for seed in range(12):
        w = ready(40, seed=seed)
        w.on(2, M)
        w.press()
        w.lens.goal = w.lens.place_for(w.away(2) - 60.0)
        w.run(3)
        t0 = clock.t
        w.mm.send_cam_autofocus(1)
        w.run(0.6, until=lambda: w.lens.words() != w.told)
        w.look_t = clock.t                                      # it is looked at once on its way,
        w.run(0.02)
        w.look_t = t0 + 2.2                                     # and then not for long
        w.run(t0 + 1.75 - clock.t)
        if clock.t - w.of._said_t < ff.QUIET_S + 0.05:
            continue
        silent, n = silent + 1, len(w.focus_sent())
        w.slide(B, 40)
        w.run(0.4)
        first, right = w.focus_sent()[n][1], w.of.command(w.of.scale().close(w.of._spot(2, w.x())))
        assert abs(first - right) < 0.004, f"it began at {first:.3f}, where the lens was on its way, not at {right:.3f}"
    assert silent > 3, silent
    outs = []
    for (a, b), wait in itertools.product(((0, 2), (2, 0), (3, 2)), (0.3, 1.0, 1.6)):
        w = ready(40, seed=len(outs))                           # or to another subject: with the head
        w.on(a, M)
        w.press()
        done = hunting(w, wait)
        w.run(w.turn(b) + 1.5)
        outs.append(max(map(abs, off(w, done))))
    assert sum(outs) < len(outs) * fine and max(outs) < 2 * fine, [round(x, 3) for x in outs]
    for seed in range(8):                                       # not known well enough: it is Auto Focus's
        w = ready(12, slots=(0,), places=(A,), seed=seed)
        w.zoom_to(40)
        w.run(1)
        w.map()
        w.on(2, M)
        w.lens.goal = w.lens.place_for(w.away(2))
        w.run(3)
        w.of._left = None
        w.mm.send_cam_autofocus(1)
        w.run(0.5)
        t0 = clock.t
        w.slide(M + 60, 15)
        w.run(3)
        assert w.of._move and w.of._move.unknown and not w.focus_sent(t0), "the lens was taken away from Auto Focus"
    w = ready(40)                                               # and with the camera on nothing that it knows, along
    w.run(w.recall(M, 90.0, 0.0) + 1)                           # the rail, it begins from where the lens is
    w.sees = 3000.0
    w.mm.send_cam_autofocus(1)
    w.run(1.0)
    w.turn(2)
    w.run(2.0, until=lambda: w.of._move and w.of._move.slot == 2)
    assert w.of.on and w.of._move, Keep.lines[-3:]
    assert w.of._move.turn.slot is None, f"Auto Focus was on something else, and it begins from {w.of._move.turn}"
    # The slider was moved since: that has the last word, also if the app does not hear for a second
    # where the mount is.
    for wait, lost in ((0.05, 0), (0.2, 0), (0.5, 0), (0.5, 6)):
        w = ready(40)
        w.on(2, M)
        hunting(w, 0.3)
        w.lose_next = lost
        w.by_eye(near, wait)
        t0 = clock.t
        w.slide(B, 15)
        w.run(4, until=lambda: w.of._move)
        assert w.of._move and not w.of._hunts(clock.t), "the slider was moved, and Auto Focus is said to have the lens still"
        w.run(4, until=lambda: w.focus_sent(t0))
        w.run(1.0)
        found = off(w, clock.t - 0.2)
        assert max(abs(x - near) for x in found) < 0.06, f"Auto Focus, then the slider, {near:+.2f}: and it begins with {found[0]:+.2f}"
    w = ready(40)                                               # and a lens that said nothing is where it was
    w.on(2, M)
    hunting(w, 9.0, 60.0)
    told, was = w.lens_told, off(w)[-1]
    w.lens_told = lambda what, value: None if what == 1 else told(what, value)
    w.mm.send_cam_autofocus(1)
    w.run(9)
    assert not w.of._hunts(clock.t), "not a word from the lens for nine seconds, and it is said to be on its way still"
    jump, _ = start(w, B)
    assert jump < 0.6 * -was, f"pressed again and it did not move, {was:+.2f} out; and it begins with a jump of {jump:.2f}"
    print("   off it goes a second after Auto Focus was pressed: right from the start, slide or turn   OK")
    # Another one that is farther away, and almost in the same direction; chosen at once.
    w = World(zoom=40)
    w.map()
    for slot, x in enumerate((("Near", -640.0, 200.0, 500.0), ("Far", -600.0, 400.0, 1000.0))):
        w.teach(slot, *x)
        w.on(slot, M)
        w.press()
    w.of.switch(True)
    w.on(0, M)
    w.by_eye(0.0, 0.2)
    for slot in (1, 0, 1):                                      # and with the head, not after it
        w.run(w.turn(slot) + 1.0)
        assert abs(off(w)[-1]) < fine, f"to {w.subjects[slot][0]}, almost in the same direction: {off(w)[-1]:+.3f} out"
    for slot in (0, 1):                                         # also while Auto Focus hunts on the one before
        w.on(1 - slot, M)
        hunting(w, 1.0)
        w.turn(slot)
        w.run(1.0, until=lambda: w.of._move and w.of._move.slot == slot)
        assert w.of._move.turn.slot == 1 - slot, f"Auto Focus was on the one, and to the other it begins from {w.of._move.turn}"
        w.run(4)
    print("   for the subject it was on, and for no other; nor if the camera was not on it   OK")

    # The lens is mapped anew just after: it goes back there, and the next move still begins with it.
    w = ready(40)
    w.on(0, A)
    w.by_eye(near, 0.1)
    w.map()
    assert abs(off(w)[-1] - near) < 0.03, f"it was {near} nearer, and after the map it is {off(w)[-1]:.3f}"
    jump, _ = start(w, B)
    assert jump < 0.04, f"mapped since, and the move begins with a jump of {jump:.2f} dioptres"
    start(w, A)
    assert abs(off(w)[-1] - near) < 0.03, f"back again, and it is {off(w)[-1]:.3f} nearer, not {near}"
    n = len(said("by hand:"))
    for i in range(12):                                         # the slider is dragged: the log has where to, only
        w.slider(0.6 + i / 100, 0.2)
    w.run(1.0)
    assert len(said("by hand:")) == n + 1 and "71.00 %" in said("by hand:")[-1], said("by hand:")[n:]
    print("   and it is still there after the lens was mapped anew   OK")

    # While a subject is being taught: at its last aim, before there is a subject.
    w = World(zoom=40)
    w.map()
    new = ("Subject 5", 300.0, -150.0, 900.0, 0.0, (0.0, 0.0))
    for seen in (True, False):
        w.subjects[4], w.subject = new, 4
        w.head = w.aim(4)
        w.subjects[4], w.subject = None, 0xFF
        w.list_subjects()
        w.status()
        w.run(3)
        w.slider(w.lens.place_for(math.dist(new[1:4], (w.x(), 0, 0)) - 60.0))
        there = w.focus_sent()[-1][1]
        if not seen:                                            # and before it is done the mount moves
            w.run(w.recall(w.rail + 300.0, *w.head, over=2.0) + 1.0)
        w.teach(4, *new)
        w.subject = 4
        w.status()
        w.run(1.0)
        assert (w.of._hand is not None) == seen, (seen, w.of._hand)
    assert w.of._put is None
    print("   while a subject is taught: for that one, if the mount has stood since   OK")


def set_and_slider():
    begin("6. Set, and the Focus slider")
    w = ready(40, places=(M,))
    for slot in (0, 3):
        w.on(slot, A)
        w.by_eye(0.08, 0.0)                                     # and at once Set, with the lens still on its way
        there = w.focus_sent()[-1][1]
        w.set()
        p = w.of.presses[-1]
        name = f"Subject {slot + 1}"
        assert p.sure and p.slot == slot and w.of.shown().set.startswith(f"Focus set for {name}"), (p, w.of.shown().set)
        assert abs(w.of.command(1000 / p.said) - there) < 0.0003, "Set, and it is not where the slider had it"
        w.run(w.slide(B, 60) + 3)
        w.run(w.slide(A, 60) + 3)
        assert w.focus_sent()[-1][1] == there, "there and back, and it is not where it was Set"
        w.slide(A + 300.0, 60)
        w.run(1.0)
        assert w.of.shown().set.startswith(f"{name} is ") and "press Set" not in w.of.shown().set, w.of.shown().set
        w.run(8)
        w.run(w.slide(A, 60) + 3)
        assert w.of.shown().set.startswith(f"{name} is "), "what was said at another place is still there"
    # Set by mistake while it is far from sharp: it says so.  Set again, sharp now: the mistake is gone,
    # and the new one is not held against it.
    for near in (0.6, -0.4):
        w.on(0, B)
        w.by_eye(near)
        w.set()
        assert f"{'in front of' if near > 0 else 'behind'} it" in w.of.shown().set, w.of.shown().set
        w.by_eye(0.0)
        w.set()
        assert w.of.shown().set == f"Focus set for Subject 1, {w.of.presses[-1].distance / 10:.0f} cm away.", w.of.shown().set
    n = len(w.of.presses)
    assert background_writer.finish(60)
    again = ff.FocusFollow(w.mm, clock=lambda: clock.t, file=w.file).of(1)
    assert sum(p.sure for p in again.presses) == 3 and len(again.presses) == n
    print("   Set right after the slider: that very place is kept, also in the file, and it goes back there   OK")

    w = ready(40, places=(M,))
    w.on(0, A)
    w.mm.send_cam_autofocus(1)                                  # Set before Auto Focus has come to rest
    w.run(0.3)
    w.set()
    p = w.of.presses[-1]
    assert p.sure and abs(w.out(0, p.said)) < 0.1, (p, w.out(0, p.said))
    w.by_eye(0.3)
    w.lens.goal = w.lens.place_for(w.away(0))                   # and then somebody turned the ring of the lens
    w.run(5)
    assert abs(w.of.place() - w.lens.at) < 0.01, f"the lens is at {w.lens.at:.3f}, and the slider at {w.of.place():.3f}"
    w.set()
    assert abs(w.out(0, w.of.presses[-1].said)) < 0.03, "it was Set where the slider had it long before"
    goes = 1000 / w.of._right(ff._Move(0.0), 0, w.x())
    assert abs(goes - w.of.presses[-1].said) < 0.1, f"{w.of.presses[-1].said:g} was Set, and it goes to {goes:.1f}"
    # The mount has only just stood, and the trial is still taking the lens over to where it should be:
    # it is Set as it is.
    w = ready(40)
    w.on(0, A)
    w.sees = w.away(0) + 250.0
    w.press()
    w.sees = None
    w.slide(A + 60, 100, accel=200)
    w.run(5, until=lambda: w.job is None and w.mm.state(1).state == MountState.IDLE)
    there = w.focus_sent()[-1][1]
    w.set()
    assert w.focus_sent()[-1][1] == there, "Set, and the lens is taken on"
    assert w.of.presses[-1].sure and abs(w.of.command(1000 / w.of.presses[-1].said) - there) < 0.001, w.of.presses[-1]
    # Set, and off it goes at once: it counts.  How soon the slider was let go of makes no difference.
    for let_go in (0.3, 0.9, 2.5):
        w = ready(40)
        w.on(0, A)
        w.by_eye(0.12, let_go)
        there = w.focus_sent()[-1][1]
        w.trial.set_it(1)
        w.run(0.3)
        w.run(w.slide(B, 100) + 4)
        p = w.of.presses[-1]
        assert p.sure and abs(p.rail + A) < 0.01 and abs(w.of.command(1000 / p.said) - there) < 0.001, (let_go, p)
    luck = random.Random(3)
    for k in range(100):                                        # also if that is to another subject
        w, gap = ready(40, seed=k, places=(M,), slots=(0,)) if k % 5 == 0 else w, luck.uniform(0.02, 0.2)
        w.on(0, M)
        w.by_eye(0.1 + gap, luck.uniform(0.3, 0.4))
        there = w.focus_sent()[-1][1]
        w.trial.set_it(1)
        w.run(gap)
        w.run(w.turn(2) + 2.0)
        p = next(p for p in reversed(w.of.presses) if p.sure)
        assert p.slot == 0 and abs(p.rail + M) < 0.01 and abs(w.of.command(1000 / p.said) - there) < 0.001, (
            f"{gap} s before the turn: ", p, w.of.shown().set)
    w.on(0, A)
    w.by_eye(0.3, 1.4)
    w.trial.set_it(1)
    w.run(0.6)
    assert w.of._pressed is None, "the lens says that it is there, and Set goes on waiting"
    w.by_eye(0.0)
    w.by_eye(0.5, 0.0)
    n, before = len(w.of.presses), list(w.of.presses)
    w.trial.set_it(1)
    w.run(0.2)
    assert w.of._pressed is not None, "Set is done, and the lens is not there yet"
    w.slider(0.7, 6.0)                                          # not that yet, then
    assert w.of.presses == before and w.of._pressed is None and w.of.shown().set.startswith("Subject 1 is "), w.of.shown().set
    w.slide(B, 60)
    w.run(2)
    w.set()
    assert len(w.of.presses) == n and w.of.shown().set == "The mount was moving. Press Set once it stands.", w.of.shown().set
    w.run(30)
    w.run(w.recall(300.0, -20.0, 5.0) + 0.5)
    w.set()
    assert len(w.of.presses) == n and "choose it first, then press Set" in w.of.shown().set, w.of.shown().set
    w.on(0, B)
    w.lens.alive = False
    w.slider(0.4)
    w.set()
    assert len(w.of.presses) == n and w.of.shown().set == ff.ELSEWHERE, w.of.shown().set
    w.slide(A, 60)
    w.run(2)
    w.trial.set_it(1)
    w.run(60, until=lambda: w.of._pressed is None)
    assert w.of.shown().set == "The mount was moving. Press Set once it stands.", w.of.shown().set
    w.cam = False
    w.run(0.3)
    w.set()
    assert len(w.of.presses) == n and w.of.set_said == ff.NOT_READY.format("Set") and not w.of.shown().can_focus
    print("   it waits for the lens; it goes by the lens if somebody has turned that since; not with the mount\n"
          "   on its way, nor off the subject, nor if the lens does not move or the camera is gone   OK")

    w = World(zoom=40)                                          # at all three aims of one that is taught
    w.map()
    new = ("Subject 5", 300.0, -150.0, 900.0, 0.0, (0.0, 0.0))
    for at in AIMS:
        w.subjects[4], w.subject = new, 4
        w.recall(at, *w.head, over=1.0)
        w.run(1.5)
        goal = w.aim(4)
        w.subjects[4], w.subject = None, 0xFF
        w.recall(at, *goal, over=1.5, slot=0xFF)
        w.run(2.0)
        w.slider(w.lens.place_for(math.dist(new[1:4], (w.x(), 0, 0))))
        w.set()
        assert "being taught" in w.of.shown().set, w.of.shown().set
    w.teach(4, *new)
    w.subject = 4
    w.status()
    w.run(0.5)
    assert [p.sure for p in w.of.presses] == [True] * 3 and all(p.slot == 4 for p in w.of.presses), w.of.presses
    print("   while a subject is taught: its own as soon as it is there   OK")

    # Zoomed since: the same place in the lens's travel is another focus then.
    w = ready(12, slots=(0,))
    w.zoom_to(40)
    w.run(1)
    w.map()
    w.on(0, M)
    same = 0
    for off in (0.0, 0.03, 0.06, 0.09, 0.12, 0.15):             # and if what it says is the very same
        w.zoom_to(40)
        w.run(3)
        w.by_eye(off)
        said_ = w.of.said
        w.zoom_to(12)
        w.run(0.5)
        same += w.of.said == said_
        assert abs(w.of.place() - w.lens.at) < 0.01, f"at {w.lens.at:.3f}, says {said_:g}, and the slider is at {w.of.place():.3f}"
    assert same, "it says something else each time"
    w.zoom_to(40)
    w.by_eye(0.0)
    w.on(0, M)
    said_ = w.of.said
    for zoom in (12, 40):
        w.zoom_to(zoom)
        w.run(1)
        assert abs(w.of.place() - w.lens.at) < 0.01, f"zoomed to {zoom} mm: at {w.lens.at:.3f}, and it says {w.of.place():.3f}"
    w.zoom_to(12)
    w.set()
    p = w.of.presses[-1]
    assert p.sure and p.zoom == 12 and abs(p.said - said_) <= 1, (p, said_)
    w.zoom_to(40)
    w.run(1)
    w.slider(w.lens.place_for(w.away(0)), 0.05)
    w.zoom_to(12)
    w.run(w.slide(A, 60) + 2)
    assert w.of._hand is None and abs(w.log[-1][2] - w.log[-1][3]) < 2 * ff.sharp(12, 2.8), w.of._hand
    for zoom in (12, 60):                                       # and while Set still waits for the lens
        w.zoom_to(40)
        w.on(0, M)
        w.by_eye(0.0)
        w.by_eye(0.5, 0.0)
        w.trial.set_it(1)
        w.run(0.3)
        assert w.of._pressed is not None, "Set is done, and the lens is not there yet"
        w.zoom_to(zoom)
        w.run(8)
        p = w.of.presses[-1]
        assert not w.of.fault and p.sure and p.zoom == zoom and p.said == w.of.said, (p, w.of.said, w.of.trouble)
    print("   zoomed since: it goes by what the lens says, not by where that was sent at another zoom   OK")

    for zoom in (12, 25, 40):
        w = ready(zoom, slots=(0,))
        w.on(0, M)
        first, last = w.of.shown().ends
        still = [i / Lens.STEPS for i, u in enumerate(w.lens.table()) if u == Lens.NEAR][-1]
        there = next(i / Lens.STEPS for i, u in enumerate(w.lens.table()) if u < 1000 / 40000)
        assert abs(first - still) < 0.02 and abs(last - there) < 0.02, (zoom, (first, last), (still, there))
        assert abs(w.of.place() - w.lens.at) < 0.004, (zoom, w.of.place(), w.lens.at)
        w.slider(0.7)
        assert w.of.place() == w.of.shown().focus == 0.7
        for number in (90, 130, 260, 1500):
            w.slider(w.of.command(1000 / number))
            for nearer in (True, False):
                here, d = w.of.place(), w.lens.dioptres()
                for _ in range(6):
                    w.mm.send_cam_focus(1, w.of.step(nearer))
                w.run(2.5)
                by = (w.lens.dioptres() - d) / 6 / ff.sharp(zoom, 2.8)
                if zoom > 12 or number < 1500:
                    assert 0.3 < (by if nearer else -by) < 0.9, f"{zoom} mm, at {number}: a step is {by:+.2f} of what is sharp"
                assert (w.of.place() < here) == nearer
        for nearer, end, says in ((True, first, "40mm"), (False, last, "Inf")):
            for _ in range(900):
                w.mm.send_cam_focus(1, w.of.step(nearer))
            w.run(2.5)
            assert w.of.place() == end and w.lens.words() == says, (zoom, nearer, w.of.place(), end, w.lens.words())
    w.slider(0.7)
    w.camera(0, 2, struct.pack("<h", 0))                        # at f/1 it needs less than its command can say
    w.run(1)
    for nearer in (True, False):
        here = w.of.place()
        w.mm.send_cam_focus(1, w.of.step(nearer))
        assert 1 <= (here - w.of.place()) / ff.STEP * (1 if nearer else -1) < 4, (nearer, here, w.of.place())
    real, ff.sharp = ff.sharp, lambda zoom, f: 1e-5             # and with a long lens far less
    try:
        assert abs(w.of.place() - w.of.step(True) - 2 * ff.STEP) < 1e-9, "Nearer does nothing at all"
        assert abs(w.of.step(False) - w.of.place() - 2 * ff.STEP) < 1e-9, "Farther does nothing at all"
    finally:
        ff.sharp = real
    print("   the slider is where the lens is; a step is about half of what can be seen, near and far, at any zoom,\n"
          "   and there are no more of them at the ends   OK")


def slides():
    begin("7. along a slide")
    # How much of the way it is as good as Auto Focus, and how far out on average, in times what is
    # still sharp.  Over 60 runs of luck, nine slides each, the worst were 100, 94, 68 and 65 % and
    # 0.45, 0.62, 1.06 and 1.16; and in the middle 100, 100, 81 and 86 %, 0.31, 0.48, 0.90 and 0.98.
    for zoom, speed, good, mean in ((12, 100, 0.98, 0.55), (25, 60, 0.85, 0.75), (40, 30, 0.60, 1.2), (40, 100, 0.60, 1.3)):
        # No farther out than Auto Focus itself is now and then: zoomed in that is 0.06 dioptres.
        limit, shares, alone, means = 2 * as_good(zoom, 2.8), [], [], []
        for k in range(9):
            slot = SLOTS[k % 3]
            w = ready(zoom, seed=k, on=False)
            left = there_and_back(w, slot, speed)[0] if k < 3 else left
            if k < 3:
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
            assert sees == -150.0 or w.of.scale().odd(w.of.presses[-1]) == (sees is not None), (sees, slot, w.of.press_said)
        w.on(0, B)
        w.press()
        w.of.switch(True)
        errors, _, _ = there_and_back(w, 0, 100)
        row.append(sum(errors) / len(errors))
    assert max(row) < row[0] + 0.02, f"{row[0]:.3f} dioptres out on average, and {row[1:]} after bad presses on others"
    print(f"   bad presses on other subjects: out by {row[2]:.3f} and {row[1]:.3f} on average, and {row[0]:.3f} without them   OK")

    for k, slot in enumerate(SLOTS):
        w = ready(40, places=(), seed=k)
        w.lens.at = w.lens.goal = 0.5                           # somewhere else: so it has something to say
        w.run(1.0)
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
    assert share(errors, 2 * as_good(40, 2.8)) > 0.65 and errors[-1] < 0.16, (share(errors, 2 * as_good(40, 2.8)), errors[-1])
    print("   a third of the mount's answers get lost: asked again, and hardly any worse   OK")

    w = ready(25, invert=False, tilt=6.0, turned=True, slots=(0, 2))
    assert len(w.of.presses) == 6, w.of.press_said
    errors, _, _ = there_and_back(w, 0, 60)
    assert share(errors, 2 * as_good(25, 2.8)) > 0.95, f"{100 * share(errors, 2 * as_good(25, 2.8)):.0f} %, {errors[-1]:.3f}"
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

    # Its map can be out by such a step, and then the lens is where it was sent all the same.
    steps = (990, 1120, 1290, 1500, 1750, 2053, 2520, math.inf)
    for a, b, c in zip(steps, steps[1:], steps[2:]):
        assert ff._there(ff._close(a), ff._close(b)) and ff._there(ff._close(b), ff._close(a)), (a, b)
        assert c > 1500 or not ff._there(ff._close(a), ff._close(c)), (a, c)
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
    assert errors[-1] < 2 * as_good(12, 2.8), errors[-1]
    print("   the slider run by hand, on a subject: the same   OK")


def even():
    begin("8. past what was Set")
    # "I'm assuming there should be an obvious curve when enough points are put in."  With all that the
    # operator has Set the lens stopped twice on this very slide, 0.6 and 0.9 s long, and went back a
    # little, because one place was Set at 147 and the next one at 147 too.
    w = World(zoom=40, f=2.9, depth=0.0)
    for slot, (name, *at) in SOLVED.items():
        w.teach(slot, name, *at)
    w.map()
    for slot, rail, number, *set_ in FIRST_TRY + SECOND_TRY + THIRD_TRY:
        w.of._note(ff.Press(w.of.lens, 40, 2.9, float(number), rail, sure=bool(set_)), slot, w.of._subject(slot), True)
    w.of.switch(True)
    for slot, near in ((1, 889.0), (0, 894.0)):
        for speed in (100, 40):
            w.on(slot, B)
            w.slider(w.of.command(1000 / w.of.presses[-1].said if slot else w.of.scale().close(w.of._spot(0, -B))))
            t0 = clock.t
            over = w.slide(A, speed)
            w.run(over + 3)
            sent = w.focus_sent(t0)
            rail = {round(t, 2): r for t, r, _, _ in w.log if t >= t0}
            going = [(t, c) for t, c in sent if near - 60 > rail[round(t, 2)] > 160 and t < t0 + over]
            assert len(going) > 10, len(going)
            back = [(round(rail[round(t, 2)]), b - a) for (_, a), (t, b) in zip(going, going[1:]) if b < a]
            assert not back, f"{SOLVED[slot][0]} at {speed} mm/s gets farther away all the time, and the lens goes back at {back}"
            longest = max(b - a for (a, _), (b, _) in zip(going, going[1:]))
            assert longest < (0.45 if speed == 100 else 1.0), f"{SOLVED[slot][0]} at {speed} mm/s: the lens stands still for {longest:.1f} s"
            # And at its end it is what was Set there; the greater part of that before the mount stands.
            goes = w.of.command(ff._close(next(p.said for p in w.of.presses if p.sure and p.slot == slot and p.rail == -A)))
            assert abs(sent[-1][1] - goes) <= ff.STEP, (sent[-1][1], goes)
            stands = [c for t, c in sent if t <= t0 + over][-1]     # there five steps are what can be seen
            assert abs(stands - goes) < 5 * ff.STEP, f"as the mount stops the lens is still {abs(stands - goes) / ff.STEP:.1f} steps away"
    print("   the operator's own points: from one end to the other the lens never stops nor goes back, and\n"
          "   comes to rest where it was Set   OK")

    # Set a little out in the middle, too: there it stops for it, and past it it does not.
    for by in (0.10, -0.10):
        w = ready(40)
        w.on(0, 500.0)
        w.by_eye(by)
        w.set()
        p = w.of.presses[-1]
        off = ff._close(p.said) - w.of.scale().close(p)
        assert p.sure and abs(off) > 0.15, (p, off)

        def beside(t0, t1=math.inf):
            """How far the lens was sent from the curve then, as a share of what the Set one is off it."""
            rail = {round(t, 2): r for t, r, _, _ in w.log if t >= t0}
            row = []
            for t, c in w.focus_sent(t0):
                ahead = min(t + ff.LEAD_S, max(rail))       # it is sent to where the mount will be
                at = rail.get(round(ahead, 2), w.rail)
                row.append((round(at), (w.of._close_at(c) - w.of.scale().close(w.of._spot(0, -at))) / off))
            return [x for x in row if t1 > 0]
        w.on(0, A)
        w.press()
        t0 = clock.t
        w.run(w.slide(B, 60) + 3)
        past = [x for at, x in beside(t0) if 350 < at < 650]
        assert len(past) > 5 and max(map(abs, past)) < 0.35, f"on its way past it goes along with it: {past}"

        # By stick, which starts quick and goes on slower: that is no braking, all the way from there.
        def stick(t):
            w.rail = B - 100 * min(t, 3.0) - 40 * max(0.0, t - 3.0)
            w.moving = 0b0111 if w.rail > 200 else 0
            w.keep_aim(True)
            return w.rail > 200
        t0 = clock.t
        w.go(stick, MountState.JOGGING)
        w.run(27)
        past = [x for at, x in beside(t0) if 350 < at < 650]
        assert len(past) > 5 and max(map(abs, past)) < 0.35, f"slower, but not to stop there, and it goes along with it: {past}"
        w.on(0, B)
        t0 = clock.t
        over = w.slide(500.0, 60)
        w.run(over + 0.5)
        there = w.of.command(ff._close(p.said))
        curve = w.of.command(w.of.scale().close(p))
        gone = (w.focus_sent()[-1][1] - curve) / (there - curve)
        assert gone > 0.8, (f"half a second after the mount has stopped the lens has gone {100 * gone:.0f} % of the way "
                            f"over to what was Set there")
        w.run(2.5)
        assert abs(w.focus_sent()[-1][1] - there) <= ff.STEP, f"it stands where one was Set, and comes to rest at {beside(t0)[-1]}"
        # A little nudge from there, and back: straight over to where it has to be there.
        for to in (520.0, 500.0, 470.0, 500.0):
            t0, was = clock.t, w.focus_sent()[-1][1]
            w.run(w.slide(to, 40) + 3)
            row = [c for _, c in w.focus_sent(t0)]
            # Where the mount will be is only guessed, to 2 cm when it is that quick.
            near = [w.of.command(w.of.scale().close(w.of._spot(0, -to + x))) for x in (-20, 0, 20)]
            most = 0.001 + max(near) - min(near)
            assert row and min(was, row[-1]) - most < min(row) and max(row) < max(was, row[-1]) + most, (
                f"nudged to {to:g}, by way of {[round(100 * c, 2) for c in row]} % from {100 * was:.2f} %")
        assert abs(row[-1] - there) <= ff.STEP, row
        # To another subject and back, with the slider where it is; from where it is, and not with a jump.
        t0, before = clock.t, w.log[-1][2]
        over = w.turn(2, v=10.0)
        w.run(0.6)
        assert abs(w.log[-1][2] - before) < 0.4 * abs(by), f"the head has hardly begun to turn, and the lens has gone {w.log[-1][2] - before:+.3f}"
        w.run(over + 1.4)
        w.run(w.turn(0) + 2.0)
        assert abs(w.focus_sent()[-1][1] - there) <= ff.STEP, "back on it, and not as it was Set"
        # The slider has just come to that place, and at once another subject is chosen.
        w.on(0, B)
        w.run(w.slide(500.0, 60) + 0.5)
        t0, was = clock.t, w.focus_sent()[-1][1]
        w.turn(2, v=5.0)
        w.run(1.5)
        row = [c for _, c in w.focus_sent(t0)] or [was]
        assert max(abs(c - was) for c in row) < 0.35 * abs(there - curve), (
            f"another subject, just as it stops: from {100 * was:.2f} % to {[round(100 * c, 2) for c in row]} %")
        w.run(60)
    print("   Set out of line with the others: past it the lens keeps to the curve; standing there, or after a\n"
          "   nudge, or back from another subject, it is what was Set   OK")

    # It stands a hand's breadth from where it was taught.  Auto Focus alone does not tell that from
    # having found something else; whoever Sets it there has seen it.
    for along, away in ((0.0, 120.0), (100.0, 0.0), (-90.0, -80.0)):
        w = ready(40, slots=(2, 3), depth=5.0)
        x, y, z = BENCH[0][1:4]
        out = 1 + away / math.hypot(y, z)
        real = w.away
        w.away = lambda slot: (math.dist((x + along, y * out, z * out), (w.x(), 0, 0)) if slot == 0 else real(slot))
        for at in AIMS:
            w.on(0, at)
            w.by_eye(0.0)
            w.set()
        for at in (A, 330.0, M, 960.0, B):
            w.rail = at
            off = w.out(0, w.of.scale().says(w.of._spot(0, w.x()))) / ff.sharp(40, 2.8)
            assert abs(off) < 3.5, f"it stands {along:g}, {away:g} mm from there, and at {at:g} it is {off:.1f} times what is sharp out"
        assert not [p for p in w.of.presses if w.of.scale().odd(p)], "and the others pass for odd"
    # And one Auto Focus that found something else moves nothing, also if it is the only one there.
    for behind in (120.0, 180.0, 260.0):
        w = ready(40, slots=(2, 3))
        w.on(0, A)
        was = [w.of.scale().close(w.of._spot(0, -at)) for at in AIMS]
        w.sees = w.away(0) + behind
        w.press()
        now = [w.of.scale().close(w.of._spot(0, -at)) for at in AIMS]
        assert max(abs(a - b) / b for a, b in zip(now, was)) < 0.045, (behind, was, now)
    print("   a subject that stands 10 cm from where it was taught: Set at three places, and it is known   OK")


def turns():
    begin("9. between subjects")
    for zoom, seed, exact, most, end in ((12, 3, False, 0.25, 0.20), (40, 3, False, 0.18, 0.08), (40, 2, True, 0.11, 0.035)):
        w = ready(zoom, seed=seed, af=0.3, depth=4.0, exact=exact)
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
        # The same without looking ahead: 0.022 to 0.023.
        assert not exact or sum(means) / len(means) < 0.015, f"behind the head: {sum(means) / len(means):.4f} off on average"
        print(f"   {zoom} mm{', where they are exactly known' if exact else ''}: parked and on the way, quick, slow, the long\n"
              f"   way round: with the head all the way, never more than {worst:.2f} dioptres off it   OK")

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
    begin("10. left alone")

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

    # Mapped zoomed out, and then zoomed in: by that map it would be far out.
    w = ready(12)
    lines = len(Keep.lines)
    w.zoom_to(40)
    w.run(1)
    w.on(0, A)
    w.press()
    quiet(w, "the lens is not mapped at this zoom", slide)
    assert w.of.shown().now == "Map the lens at this zoom first." and not w.of.shown().can_follow, w.of.shown().now
    assert w.of.shown().map == "Mapped at 12 mm. Map it at this zoom too.", w.of.shown().map
    w.on(0, A)
    assert len(said("FOCUS cam1 does not go along: OLYMPUS M.12-40mm F2.8, 40 mm", lines)) == 1, Keep.lines[lines:]
    w.set()
    p = w.of.presses[-1]
    assert p.sure and p.said == w.of.said and not w.of.shown().can_focus, (p, w.of.said)
    w.map()
    for zoom, goes in ((40, True), (25, True), (12, True), (41, True), (60, False), (11, False), (40, True)):
        w.zoom_to(zoom)
        w.run(1)
        w.on(0, A)
        w.press()
        t0 = clock.t
        w.run(w.slide(B, 60) + 2)
        assert bool(w.focus_sent(t0)) == goes, f"mapped at 12 and 40 mm, and zoomed to {zoom}: {w.of.shown().now}"
        if zoom in (12, 40):
            assert w.of.shown().map.startswith("Mapped at this zoom, ")
            assert abs(w.log[-1][2] - w.log[-1][3]) < 0.45, w.log[-1]
        elif goes and zoom == 25:
            assert w.of.shown().map == "Mapped at 12 mm and 40 mm. Best to map it at this zoom too.", w.of.shown().map
    print("   zoomed to where it is not mapped, nor to both sides of that: nothing; what is Set there counts   OK")

    # And also if that is before the mount has said the first time where it is on its way.
    for hand in (lambda w: w.mm.send_cam_autofocus(1), lambda w: w.mm.send_cam_focus(1, 0.6)):
        w = ready(12, recorded=False)                           # or the move recorder's answers are the ones lost
        w.on(0, A, wait=3.0)
        w.lose_next = 2
        w.slide(B, 60)
        w.run(0.25)
        assert w.of._move is None
        hand(w)
        n = len(w.focus_sent())
        w.run(8)
        assert len(w.focus_sent()) == n and "left alone" not in w.of.trouble and w.of._move.held, (
            f"focused as the mount set off, and it sent {len(w.focus_sent()) - n}: {w.of.shown().now}")
        w.run(30, until=lambda: w.state == MountState.IDLE)
        w.run(3)
        w.slide(A, 60)
        w.run(4)
        assert len(w.focus_sent()) > n, "and the next move is not followed either"

    # The slider is moved in the very moment in which the trial has sent something: Windows' clock
    # stands still in between.
    w = ready(12)
    w.on(0, A)
    w.slide(B, 60)
    w.run(3)
    n = len(w.focus_sent())
    w.run(5, until=lambda: len(w.focus_sent()) > n)
    assert w.focus_sent()[-1][0] == clock.t
    w.mm.send_cam_focus(1, 0.6)
    n = len(w.focus_sent())
    w.run(6)
    assert len(w.focus_sent()) == n and "slider was moved" in w.of.shown().now, f"it went on: {w.of.shown().now}"
    print("   the slider in the same moment as a command of its own: the lens is theirs   OK")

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
    n = len(said("DOES NOT FOLLOW"))
    w.slide(B, 60)
    w.run(16)
    assert "does not go where it is sent" in w.of.trouble, w.of.trouble
    assert len(said("DOES NOT FOLLOW")) == n + 1, f"said {len(said('DOES NOT FOLLOW')) - n} times"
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
    w.teach(0, "Close", -130.0, 0.0, 140.0)
    w.on(0, 420.0)
    w.press()
    w.of.switch(True)
    w.slide(130.0, 15)
    w.run(24)
    assert w.lens.words() in ("40mm", "41mm") and w.of.scale().says(w.of._spot(0, -130.0)) < 37, (w.lens.words(), w.of.shown())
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
    print(f"11. never the mount: in all of these, {sum(len(w.sent) for w in World.all)} commands, only questions "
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
    w.trial._save()                                             # as Auto Focus on another camera does
    w.restart()
    assert w.of.on and not w.of.fault, "a fault of its own, and the app forgot that following was on"
    w.run(8)
    w.of._settle = lambda now: 1 / 0
    w.run(1)
    assert not w.of.on
    del w.of._settle
    w.of.switch(True)
    t0 = clock.t
    w.slide(A, 60)
    w.run(4)
    assert w.focus_sent(t0) and not w.of.trouble, "switched on again, and it does nothing"
    print("12. a fault of its own: off for that camera, said once, the others go on; on again when switched, "
          "or at the next start   OK")


def kept():
    begin("13. the file, and the log")
    w = World()
    w.map()
    assert background_writer.finish(60)                         # another thread writes it
    assert w.file.exists() and json.loads(w.file.read_text())["mounts"]["1"]["maps"], "mapped, and not kept"
    w = ready(40, slots=(0, 2))
    assert background_writer.finish(60)
    again = ff.FocusFollow(w.mm, clock=lambda: clock.t, file=w.file)
    of = again.of(1)
    assert again.used and of.on, "following was on, and is off at the start"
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
    replace, free = background_writer.os.replace, threading.Event()
    background_writer.os.replace = lambda a, b: free.wait(10) and replace(a, b)
    try:
        t = time.monotonic()
        nothing._save()
        assert time.monotonic() - t < 1, "the window waits for the disk"
        free.set()
        assert background_writer.finish(60)
    finally:
        background_writer.os.replace = replace
    assert json.loads((HOME / "none" / "there.json").read_text())["mounts"]["1"]["maps"][0]["zoom"] == 40
    assert World().runs is False, "nobody has ever opened it on this PC, and it runs"
    there = World(file=w.file)
    assert there.runs is True, "a lens has been mapped, and it does not run: Auto Focus in the app goes unheard"
    assert there.of.on and there.of.maps
    for damaged in (None, 1, "true", [True], {}):
        old = json.loads(w.file.read_text())
        old["mounts"]["1"]["following"] = damaged
        (HOME / "bad.json").write_text(json.dumps(old))
        of = ff.FocusFollow(w.mm, file=HOME / "bad.json").of(1)
        assert not of.on and len(of.maps) == len(w.of.maps) and len(of.presses) == len(w.of.presses), damaged
    old["mounts"]["1"].update(following=True, maps=[{"lens": 3}])
    (HOME / "bad.json").write_text(json.dumps(old))
    assert not ff.FocusFollow(w.mm, file=HOME / "bad.json").of(1).on, "nothing of it can be read, and it is on"
    print("   maps and presses are there again, and following is on again; a damaged file does no harm   OK")

    # What it kept on the day of the first try knew of no odd presses, nor whether it was on.
    old = json.loads(w.file.read_text())
    assert old["mounts"]["1"].pop("following") is True
    for p in old["mounts"]["1"]["presses"]:
        assert p.pop("sure") is False
    (HOME / "old.json").write_text(json.dumps(old))
    n = len(Keep.lines)
    of = ff.FocusFollow(w.mm, file=HOME / "old.json").of(1)
    assert len(Keep.lines) == n, f"a file from an earlier version, and the log complains: {Keep.lines[n:]}"
    assert len(of.presses) == len(w.of.presses) and of.scale().ahead == w.of.scale().ahead
    assert not of.on, "nobody has said yet that it is to stay on, and it is"
    print("   and what was kept before there were odd presses is read as well   OK")

    # Subjects are taught anew each time the mount is switched on, and the old ones stay in here.
    old = [ff.Press("L", 12.0, 2.8, (d - 90) / 4.2, 10.0 * i, (i, 0, d), float(d))
           for i, d in enumerate(range(400, 400 + 20 * ff.KEPT, 20))]
    one = [ff.Press("L", 40.0, 2.8, (d - 90) / 4.2, -31.0 * i, (0, 0, 500), float(d))
           for i, d in enumerate(range(500, 500 + 5 * ff.KEPT, 5))]
    for many, what in ((old, "as many old subjects"), (one, "one subject")):
        t = time.process_time()
        s = ff.Scale(many)
        s.doubt(many[7])
        took = time.process_time() - t
        assert took < 0.12, f"{1000 * took:.0f} ms for {ff.KEPT} presses on {what}, where the sticks are read"
        assert abs(s.ahead - 90) < 10 and abs(s.says(many[7]) - many[7].said) < 0.3, (s.ahead, s.says(many[7]), many[7].said)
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
    assert said("FOCUS cam1 line: distance =", n)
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


def left_on():
    """"I must admit, at the start I forgot that "Following" started as OFF." (2026-12-30)"""
    begin("14. the app is closed, and started again")

    def knows(w):
        """Where the camera is aimed: right, or not known.  Pressed twice within a tenth of a second,
        and it may have turned a degree by the time that it says where it is."""
        zero = w.of._zero
        assert zero is None or max(abs(a - b) for a, b in zip(zero, w.ref)) < 1.5, (
            f"it takes the camera to be aimed {[round(a - b, 1) for a, b in zip(zero, w.ref)]} degrees beside where it is")
    w = ready(12)
    for left in ((True, False), (False, True), (False, False), (True, True), (True, False)):
        for i, on in zip((1, 2), left):
            w.trial.of(i).switch(on)
        n = len(Keep.lines)
        w.restart()
        found = tuple(w.trial.of(i).on for i in (1, 2))
        assert found == left, f"cameras 1 and 2 were left {left}, and are {found} after a restart"
        assert tuple(bool(said(f"FOCUS cam{i} following is ON, as it was left", n)) for i in (1, 2)) == left
    w.on(0, A)
    w.press()                                                   # that goes to the same file
    n = len(Keep.lines) + 1
    w.restart()
    assert w.of.on, "it was on after a restart, Auto Focus was pressed, and after the next it is off"
    t0 = clock.t
    w.run(60)
    w.run(w.recall(B, 10.0, 0.0) + 2)
    assert not w.focus_sent(t0), "the app was started, and the lens moves, on a mount that stands or is recalled"
    assert len(Keep.lines) == n, Keep.lines[n:]
    print("   each camera follows again if it did; and nothing is sent before there is a move to follow   OK")

    # In the middle of a slide.  Once it has heard which lens that is, it goes along from where the
    # lens is; and three seconds later it is as good as an app that was there all the time.
    began, waited, more = clock.t, [], []
    for zoom, speed, at in ((12, 100, 3.0), (25, 60, 5.0), (40, 40, 6.0), (40, 15, 45.0)):
        for seed in (1, 2):
            errors = []
            for restart in (True, False):
                clock.t = began
                w = ready(zoom, seed=seed)
                w.on(0, A)
                w.press()
                w.slide(B, speed)
                w.run(at)
                if restart:
                    n = len(Keep.lines)
                    w.restart()
                    t0 = clock.t + 0.005
                    w.run(20, until=lambda: w.focus_sent(t0))
                    assert w.focus_sent(t0) and w.state == MountState.LOOK_AT_MOVE, "it was left on, and does not go along"
                    heard, (_, _, lens, subject) = clock.t, w.log[-1]
                    for line in ("following is ON, as it was left", "does not go along: " + ff.LISTENING, "goes along, OLYMPUS"):
                        assert len(said("FOCUS cam1 " + line, n)) == 1, (line, Keep.lines[n:])
                    w.run(0.3)
                    assert abs(w.log[-1][2] - lens) < 0.3 * abs(subject - lens) + ff.sharp(zoom, 2.8) / 2, (
                        f"{zoom} mm: it was {subject - lens:+.2f} dioptres out, and leapt by {w.log[-1][2] - lens:+.2f}")
                    waited.append(heard - t0)
                w.run(90, until=lambda: w.state == MountState.IDLE)
                late = [abs(lens - subject) for t, _, lens, subject in w.log if t > heard + ff.TURN_S + 1]
                errors.append(sum(late) / len(late) / ff.sharp(zoom, 2.8))
            more.append(errors[0] - errors[1])
            assert more[-1] < 0.15, f"{zoom} mm, {speed} mm/s: out by {errors[0]:.2f} on average after a restart, else {errors[1]:.2f}"
    print(f"   in the middle of a slide: it goes along {max(waited):.0f} s later, without a leap, and soon as well as ever   OK")

    # It does not know yet where the camera is aimed.  Auto Focus, and off it goes a second later.
    w = ready(40)
    w.on(2, M)
    w.restart()
    w.run(8)
    w.mm.send_cam_autofocus(1)
    w.run(1.0)
    t0 = clock.t
    w.slide(B, 40)
    w.run(5)
    assert w.of._zero is None and w.of.on and w.focus_sent(t0), f"it does not go along: {Keep.lines[-3:]}"
    assert abs(w.log[-1][2] - w.log[-1][3]) < 3 * ff.sharp(40, 2.8), f"and it is {w.log[-1][2] - w.log[-1][3]:+.2f} out"

    # But when that slide has ended it does, whatever is on its way at that moment.
    for seed in range(24):
        w = ready(12, slots=(), seed=seed, recorded=seed % 2 == 0)
        w.on(2, B)
        w.restart(1.0)
        w.run(2.0)
        assert w.of._zero is None
        n, w.lose_answers = len(Keep.lines), 0.3 * (seed % 3 == 0)
        w.run(w.slide(B - 30 - 7 * seed, 100, accel=400) + (2.5 if w.lose_answers else 0.8))
        knows(w)
        assert w.of._zero and len(said("known from now on where the camera is aimed", n)) == 1, (
            f"a look-at slide has ended, {'and it is asked all the time where it is, ' if w.recorded else ''}"
            f"and it is not known where the camera is aimed (draw {seed})")
    # And what is known of it is right, whatever the mount does, also if the app does not hear all of it.
    known = 0
    for seed in range(8):
        w = ready(12, slots=(), seed=seed)
        luck = random.Random(seed)
        w.lose_answers = 0.3 * (seed % 2)
        for _ in range(40):
            what = luck.choice(("slide", "slide", "turn", "turn", "turn", "stick", "recall", "stop", "restart", "nothing"))
            if what == "slide" and w.subject != 0xFF:
                w.slide(luck.uniform(A, B), luck.choice((15, 40, 100)), accel=luck.choice((40, 400)))
            elif what == "turn":
                for i in range(luck.choice((1, 1, 1, 2, 3))):   # pressed twice, or another one at once
                    if i:
                        w.run(luck.uniform(0.05, 0.3), until=lambda: knows(w))
                    w.turn(luck.choice(SLOTS), luck.choice((20, 60, 200)), luck.choice((10, 60, 400)))
            elif what == "stick":
                over = luck.choice((0.03, 0.1, 0.3, 1.0, 3.0))  # a tap, or held
                far = min(60 * over, 100 * over * over)
                w.stick(luck.uniform(-far, far), luck.uniform(-far, far) / 3, over)
            elif what == "recall":
                w.recall(luck.uniform(A, B), luck.uniform(-90, 90), luck.uniform(-20, 20), over=luck.uniform(0.5, 4))
            elif what == "stop":
                w.mm.send_e_stop()
            elif what == "restart":
                w.restart(luck.uniform(0.2, 5))
            w.run(luck.choice((0.3, 0.4, 0.6, 1.0, 2.0, 5.0)), until=lambda: knows(w))
            known += w.of._zero is not None
    assert known > 100, f"it was known only {known} times of 320"

    # What the mount says on its way has nothing to do with where it stands in the end.
    def moments(n, **kw):
        for seed in range(n):
            w = bench(seed=seed, ref_heard=False, **kw)
            w.recall(B, 0.0, 0.0, over=1.0)
            w.run(3)
            w.turn(2)
            w.run(20, until=lambda: w.job is None)
            w.run(1)
            w.restart(1.0)
            w.run(0.3)
            yield w, random.Random(seed)

    def then(w, seconds=3.0):
        w.run(seconds)
        knows(w)

    for w, luck in moments(40):                                 # one is chosen, and another one at once
        w.run(1)                                                # where it stands was asked, and said
        assert w.of._stands_at()
        w.turn(0, 200, 400)                                     # half round
        w.run(luck.uniform(0.1, 0.25), until=lambda: knows(w))
        w.turn(luck.choice((0, 3)), 200, 400)
        w.run(0.5, until=lambda: knows(w))
        then(w)
    for w, luck in moments(30):                                 # chosen again while it turns there, E-STOP
        w.lose_answers = 1.0
        w.turn(0, 200, 400)                                     # half round
        w.run(luck.uniform(0.5, 0.6))
        assert w.job is not None
        w.look_at_status()
        w.run(luck.uniform(0.0, 0.1))
        w.lose_answers = 0.0
        w.mm.send_e_stop()
        then(w)
    for w, luck in moments(12):                                 # the stick has the head as the slider arrives
        over = w.slide(A, 100)
        w.run(over - 1)
        w.stick(50, 0, 1 + luck.uniform(0.02, 0.15))
        then(w, 5)
    for w, luck in moments(6):                                  # it turns to it for a slide, and is recalled
        w.lose_answers = 1.0
        w.turn(3)
        w.run(20, until=lambda: w.job is None)
        w.subject = 0
        w.slide(A, 40)
        w.run(0.6)
        assert w.state == MountState.LOOK_AT_PRE_AIM
        w.recall(w.rail, 70.0, 5.0, over=1.0)
        w.run(0.5)
        w.lose_answers = 0.0
        then(w)
    # And if the app does not hear for a while where it goes: it stands elsewhere when it is back.
    for long, rail in ((False, M), (True, B)):
        for w, luck in moments(4):
            w.run(2)                                            # where it stands was asked, and said
            assert w.of._stands_at()
            w.online = False
            w.recall(rail, 60.0, 5.0, over=1.0)
            w.run(1.5)
            if long:
                w.mm.state(1).connected = False                 # nothing for three seconds: that is noticed
                w.run(0.5)
            w.online = True
            w.told_state = None
            w.run(0.3)
            w.turn(0)
            then(w, 0.5)
    for w, luck in moments(4):                                  # or that the slide has ended, and what came then
        w.run(w.slide(A, 100) + 0.02, until=lambda: w.job is None)
        w.run(0.06)
        w.online = False
        w.run(0.5)
        w.mm.state(1).connected = False
        w.recall(w.rail, 60.0, 5.0, over=1.0)
        w.run(1.5)
        w.online, w.told_state = True, None
        then(w)
    # Wrong all the same: the end of the next slide puts it right.
    for on in (True, False):
        w = ready(12, slots=(), on=on, recorded=False)
        w.on(2, B)
        w.of._zero = (w.ref[0] + 5.0, w.ref[1])
        w.run(w.slide(A, 100) + 1)
        knows(w)
    print("   where the camera is aimed: known by the end of its first look-at move, and always right   OK")

    # And so from then on it is as if the app had been there all the time: off it goes two seconds after
    # Auto Focus, and it begins with its own focus for that subject and not with the last word of the
    # lens; and to another subject the focus goes with the head.  On 2026-12-31 neither was so.
    for seed in range(4):
        worst = []
        for restart in (True, False):
            w = ready(40, seed=seed)
            w.on(2, B)
            if restart:
                w.restart(1.0)
                w.run(2.0)
            w.run(w.slide(A, 100) + 3.0)
            w.lens.goal = w.lens.place_for(w.away(2) - 60.0)
            w.run(2)
            w.mm.send_cam_autofocus(1)
            w.run(1.9)
            n = len(w.focus_sent())
            w.slide(A + 60, 15)
            w.run(0.5)
            first, right = w.focus_sent()[n][1], w.of.command(w.of.scale().close(w.of._spot(2, w.x())))
            assert abs(first - right) < 0.004, (
                f"{'after a restart, ' * restart}two seconds after Auto Focus: it begins at {first:.3f}, not at {right:.3f}")
            w.run(20, until=lambda: w.job is None)
            w.run(4)
            t0 = clock.t
            w.run(w.turn(0) + 1)
            worst.append(max(abs(lens - subject) for t, _, lens, subject in w.log if t > t0))
        assert worst[0] < 1.2 * worst[1] + 0.03, (
            f"to another subject after a restart, and the focus is {worst[0]:.2f} dioptres off where the head is "
            f"turned to, without one {worst[1]:.2f}")
    print("   after that: two seconds after Auto Focus, and to another subject, as good as without a restart   OK")

    w = ready(12, on=False)
    w.on(0, A)
    w.slide(B, 60)
    w.run(5)
    n = len(Keep.lines)
    w.restart()
    t0 = clock.t
    w.run(15)
    assert not w.focus_sent(t0) and len(Keep.lines) == n, f"it was left off, and goes along after a restart: {Keep.lines[n:]}"

    # Why it does not go along is in the log, once, until it does.
    w = ready(12)
    w.on(0, A)
    w.slide(B, 60)
    w.run(5)
    n = len(Keep.lines)
    w.cam = False
    w.run(30)
    w.run(w.slide(A, 60) + 3)
    lines = [m for _, m in Keep.lines[n:] if "trace: " not in m]
    assert len(lines) == 1 and "ended early (The camera is not connected.)" in lines[0], lines
    w.cam = True
    w.run(w.slide(B, 60) + 3)
    assert len(said("goes along, ", n)) == 1, Keep.lines[n:]
    w.cam, n = False, len(Keep.lines)
    for to in (A, B):
        w.run(w.slide(to, 60) + 3)
    lines = [m for _, m in Keep.lines[n:]]
    assert lines == ["FOCUS cam1 does not go along: The camera is not connected."], lines
    w.of.switch(False)
    w.of.switch(True)
    w.run(w.slide(A, 60) + 3)
    assert len(said("does not go along: ", n)) == 2, "switched on again, and the log does not say why nothing comes of it"
    w.cam, n = True, len(Keep.lines)
    w.of.map_lens(clock.t)
    w.slide(B, 60)
    w.run(5)
    assert w.of.mapping and not said("does not go along: ", n), "it is being mapped, and the log says that it is not"
    print("   left off, it stays off; and why it does not go along is in the log, once   OK")


def window():
    begin("15. the window")
    from PyQt6.QtCore import QPoint, QPointF, Qt
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QLabel, QPushButton, QWidget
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
    focusing = (dlg._slider, dlg._set_btn, *dlg._steps.values())
    assert not any(b.isEnabled() for b in focusing) and not (dlg._place.text() or dlg._set.text())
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

    # The Focus slider: it is where the lens is, and the lens goes along while it is dragged.
    slider = dlg._slider

    def shows():
        """The number the lens would say where the handle is, less the one where it is itself."""
        a, b = (1000 / max(0.01, w.lens.table()[round(p * w.lens.STEPS)]) for p in (slider.value() * ff.STEP, w.lens.at))
        return a - b
    assert all(b.isEnabled() for b in focusing) and abs(shows()) < 1, shows()
    assert dlg._place.text() == f"Focus {100 * w.of.place():.1f} %" and dlg._set.text().startswith("Subject 1 is ")
    assert (slider.minimum(), slider.maximum()) == tuple(round(x / ff.STEP) for x in w.of.shown().ends)
    slider.setSliderDown(True)
    n = len(w.focus_sent())
    for v in range(1000, 1060):
        slider.setSliderPosition(v)
    assert len(w.focus_sent()) == n + 1 and w.focus_sent()[-1][1] == 1000 * ff.STEP, "sixty commands in one stroke"
    assert dlg._place.text() == f"Focus {100 * 1059 * ff.STEP:.1f} %", dlg._place.text()
    QTest.qWait(260)
    assert [x for _, x in w.focus_sent()[n + 1:]] == [1059 * ff.STEP], "the last of it was not sent"
    w.run(3)
    w.lens.goal = 0.45                                          # the lens goes elsewhere, and it is still held
    w.run(6)
    dlg._show()
    assert slider.value() == 1059, "it was pulled out from under the finger"
    slider.setSliderDown(False)
    dlg._show()
    assert abs(shows()) < 1, shows()
    event = QWheelEvent(QPointF(9, 9), QPointF(9, 9), QPoint(0, 120), QPoint(0, 120), Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    n, was = len(w.focus_sent()), slider.value()
    QApplication.sendEvent(slider, event)
    assert slider.value() == was and len(w.focus_sent()) == n, "the mouse wheel moved the lens"
    for nearer, caption in ((True, "Nearer"), (False, "Farther")):
        here = w.of.place()
        button(dlg, caption).click()
        w.run(0.1)
        assert (w.of.place() < here) == nearer and len(w.focus_sent()) == (n := n + 1), caption
        assert button(dlg, caption).autoRepeat() and slider.value() == round(w.of.place() / ff.STEP)
    QTest.qWait(260)
    slider.setSliderDown(True)
    for v in (1000, 1100):
        slider.setSliderPosition(v)
    slider.setSliderDown(False)
    button(dlg, "Nearer").click()                               # from where the slider was let go of
    QTest.qWait(260)
    assert 1060 < w.focus_sent()[-1][1] / ff.STEP < 1100, [x / ff.STEP for _, x in w.focus_sent()[-4:]]
    QTest.qWait(260)
    slider.setSliderDown(True)
    for v in (1000, 1100):
        slider.setSliderPosition(v)
    slider.setSliderDown(False)
    dlg._af_btn.click()
    n = len(w.focus_sent())
    QTest.qWait(260)
    assert len(w.focus_sent()) == n, "the last of the slider went out after Auto Focus"
    w.run(6)
    # Dragged to where it is sharp, let go, and Set at once.
    slider.setSliderDown(True)
    sharp = round(w.lens.place_for(w.away(0)) / ff.STEP)
    for v in (sharp - 30, sharp):
        slider.setSliderPosition(v)
    slider.setSliderDown(False)
    dlg._set_btn.click()
    assert dlg._set.text() == "Set…" and w.focus_sent()[-1][1] == sharp * ff.STEP, dlg._set.text()
    w.run(4)
    dlg._show()
    p = w.of.presses[-1]
    assert p.sure and abs(w.of.command(1000 / p.said) - sharp * ff.STEP) < 0.0003 and dlg._press.text() == ""
    assert dlg._set.text().startswith("Focus set for Subject 1, "), dlg._set.text()
    QTest.qWait(260)
    slider.setSliderDown(True)                                  # and what was not sent yet when another camera
    for v in (900, 950):                                        # is chosen, is not for that one
        slider.setSliderPosition(v)
    slider.setSliderDown(False)
    dlg._cams[2].click()
    QTest.qWait(260)
    assert all(q.mount_id != 2 for _, q in w.sent if q.cmd == Cmd.CAM_CONTROL) and w.focus_sent()[-1][1] == 900 * ff.STEP
    assert not any(b.isEnabled() for b in focusing) and dlg._place.text() == ""
    dlg._cams[1].click()
    w.run(3)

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
    assert "in front of Subject 4, so it is left out" in dlg._press.text(), dlg._press.text()
    assert "1 left out" in dlg._rows[2][1].text(), dlg._rows[2][1].text()
    note = next(x for x in dlg.findChildren(QLabel) if "until you switch it off here" in x.text())
    for label in (dlg._press, dlg._set, note):
        assert label.wordWrap() and label.height() >= label.heightForWidth(label.width()), f"its words are cut off: {label.text()}"
    assert all(row[1].width() >= row[1].sizeHint().width() for row in dlg._rows[:3]), "a subject's words are cut off"
    dlg._set_btn.click()
    w.run(4)
    dlg._show()
    assert w.of.presses[-1].sure and "in front of it" in dlg._set.text(), dlg._set.text()
    assert "left out" not in dlg._rows[2][1].text(), dlg._rows[2][1].text()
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
    print("   opens from Camera Control, once, stays when that is closed; maps, stops, focuses, sets, switches;\n"
          "   the lens goes along with its slider, five times a second; and what it started goes on without it   OK")

    # The app is started again, and the mount is not switched on yet.
    w.online = False
    w.restart()
    dlg = dialog.FocusTrialDialog.open(w.mm, [1, 2, 3], main)
    assert dlg._on_btn.text() == "Following: ON" and dlg._on_btn.isEnabled() and dlg._now.text() == "The mount is offline."
    dlg._cams[2].click()
    assert dlg._on_btn.text() == "Following: OFF" and not dlg._on_btn.isEnabled()
    dlg._cams[1].click()
    dlg._on_btn.click()
    assert dlg._on_btn.text() == "Following: OFF" and not dlg._on_btn.isEnabled()
    dlg.close()
    w.restart()
    assert not w.of.on, "switched off in the window, and on again after the next start"
    print("   after a restart it shows which cameras are on, and one that is offline can be switched off   OK")


if __name__ == "__main__":
    for part in (words, maps, meaning, presses, by_hand, set_and_slider, slides, even, turns, alone, never_the_mount,
                 fault, kept, left_on, window):
        part()
    sys.stdout.flush()
    print("ALL CHECKS PASSED")
    sys.stdout.flush()
    os._exit(0)
