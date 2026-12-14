"""Plugging a controller into a running app does not kill it.

Start the PC app with nothing connected, plug in a DualSense, and the app died.
Start it with the controller already there and it was fine.

Two things made that a crash rather than a log line.

The open had no guard, and a device that has just appeared is not necessarily
openable yet — a DualSense over Bluetooth enumerates in stages, so get_count()
can report it a moment before SDL will hand it over and Joystick(0) raises
"Invalid joystick device number".

And the open ran from CommandDispatcher._tick, which is a QTimer slot. PyQt6
routes an unhandled exception in a slot to qFatal(), so it does not print a
warning and carry on — it aborts the process. That is not obvious from reading
the code, so section 5 carries the stack it produces; the crash report from the
rig shows the same frames.

Nothing pumped the SDL event queue while unplugged either, and SDL only notices
a device arriving while its queue is pumped.

Since 2026-12-14 the controller is read in a process of its own
(pc_app/motion/pad_reader.py), because opening one froze the whole app for five
seconds — tools/test_joystick_no_freeze.py.  The open and the reads moved there,
into Pad, and so did their guards: an error there would now end the reader, not
the app, but every Bluetooth connect passes through "not ready yet", so without
them the reader would die and restart on every connect.  What still runs in the
QTimer slot is JoystickHandler.init() and poll(), and they still must not raise.

Run directly, or via tools/run_tests.sh with the rest.
"""
import logging, pathlib, sys, types

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from motion import pad_reader
from motion.pad_reader import Pad
from motion.joystick import JoystickHandler

PAD_SRC = (REPO / "pc_app/motion/pad_reader.py").read_text()


class FakeSDL:
    """Stands in for the corner of pygame the reader uses, driven like the real thing."""

    class error(RuntimeError):
        pass

    JOYDEVICEADDED, JOYDEVICEREMOVED = 1541, 1542

    def __init__(self):
        self.count = 0
        self.openable = True
        self.pumps = 0
        self.opened = []
        self.queue = []          # events the next pump hands over
        self.axes = [0.0, 0.0, 0.0, 0.0]
        self.naxes = 4
        self.read_fails = False
        self.event = types.SimpleNamespace(get=self._get)
        self.joystick = types.SimpleNamespace(get_count=lambda: self.count,
                                              Joystick=self._open)

    def _get(self):
        self.pumps += 1
        q, self.queue = self.queue, []
        return q

    def _open(self, index):
        if index >= self.count:
            raise FakeSDL.error("Invalid joystick device number")
        if not self.openable:
            # What a half-enumerated Bluetooth pad does: counted, not yet given.
            raise FakeSDL.error("Invalid joystick device number")
        self.opened.append(index)
        return FakeJoystick(self, instance_id=100 + len(self.opened))

    def remove(self, joy):
        """The controller goes: SDL drops it from the count and queues the event."""
        self.count = 0
        self.queue.append(types.SimpleNamespace(type=self.JOYDEVICEREMOVED,
                                                instance_id=joy.instance_id))


class FakeJoystick:
    def __init__(self, sdl, instance_id):
        self.sdl, self.instance_id, self.closed = sdl, instance_id, False
    def init(self):            pass
    def quit(self):            self.closed = True
    def get_name(self):        return "Sony DualSense Wireless Controller"
    def get_instance_id(self): return self.instance_id
    def get_numaxes(self):     return self.sdl.naxes
    def get_axis(self, n):
        if self.sdl.read_fails:
            raise FakeSDL.error("Joystick not initialized")
        if n >= self.sdl.naxes:
            raise FakeSDL.error("Invalid joystick axis")
        return self.sdl.axes[n]


class Clock:
    t = 1000.0
    def __call__(self):
        return self.t


def lines_of(pad, n=1):
    out = []
    for _ in range(n):
        try:
            out += pad.sample()
        except BaseException as e:
            raise AssertionError(
                f"sample() raised {type(e).__name__}: {e}\n"
                "    Every Bluetooth connect passes through this. An error here "
                "ends the reader,\n    so the controller would drop and restart "
                "on every connect") from None
    return out


SDL, CLOCK = FakeSDL(), Clock()
pad = Pad(SDL, clock=CLOCK)

# ---- 1. nothing plugged in --------------------------------------------------
print("1. running with no controller:")
out = lines_of(pad, 5)
assert pad.joy is None, "the reader claims a controller with none connected"
assert SDL.pumps >= 5, \
    f"the event queue was pumped {SDL.pumps} times in 5 samples. SDL only notices " \
    "a\n    device arriving while its queue is pumped, and nothing else pumps it " \
    "while\n    we are unplugged — so a controller plugged in now might never " \
    "be seen"
assert out == ["NONE"], f"expected one NONE for the absence, got {out}"
print(f"   {SDL.pumps} pumps in 5 samples, so a hot-plug is seen    OK")
print("   and the absence is reported once, not every sample  OK")

# ---- 2. the moment it appears, before it is ready --------------------------
# This is the moment that used to kill the app: counted but not yet openable.
print("\n2. the controller appears but is not ready:")
SDL.count, SDL.openable = 1, False
out = lines_of(pad, 3)
assert pad.joy is None, "a device that would not open became the live handle"
assert out == ["NOTREADY Invalid joystick device number"], \
    f"expected one NOTREADY over three samples, got {out}"
print("   three samples, no exception, still not open        OK")

# ---- 3. and then it is ------------------------------------------------------
print("\n3. enumeration finishes:")
SDL.openable = True
SDL.axes = [0.0, 0.0, 0.5, 0.0]
out = lines_of(pad)
assert pad.joy is not None, "the controller never opens once it is openable"
assert len(out) == 2 and out[0].startswith("OPEN ") \
    and out[0].endswith(" Sony DualSense Wireless Controller"), \
    f"expected OPEN <seconds> <name> first, got {out}"
assert out[1] == "AXES 0.0000 0.0000 0.5000 0.0000", \
    f"the first reading did not go out with the open: {out}"
assert SDL.opened == [0], f"opened {SDL.opened}, expected device 0 exactly once"
out = lines_of(pad, 3)
assert SDL.opened == [0], "a later sample reopens the device instead of keeping it"
assert out == [], f"an unchanged stick was sent again before the heartbeat: {out}"
CLOCK.t += pad_reader.HEARTBEAT_S
assert lines_of(pad) == ["AXES 0.0000 0.0000 0.5000 0.0000"], \
    "an unchanged stick was not repeated after HEARTBEAT_S — the app would take a " \
    "still\n    stick for a stalled reader and centre it"
SDL.axes = [0.0, 0.0, 0.25, 0.0]
assert lines_of(pad) == ["AXES 0.0000 0.0000 0.2500 0.0000"], \
    "a moved stick was not sent at once"
print("   opens once, stays open, sends changes at once       OK")
print("   and repeats a still stick every HEARTBEAT_S         OK")

# ---- 4. unplugged mid-session -----------------------------------------------
print("\n4. the controller goes:")
joy = pad.joy
SDL.remove(joy)
out = lines_of(pad)
assert out == ["GONE", "NONE"], f"SDL's removal event did not let it go: {out}"
assert pad.joy is None and joy.closed, "the handle was kept, or never closed"
print("   SDL's removal event: GONE, and the handle closed    OK")

SDL.count = 1
lines_of(pad)
assert pad.joy is not None and SDL.opened == [0, 0], "it did not open the next one"
SDL.read_fails = True
out = lines_of(pad)
assert out == ["GONE"] and pad.joy is None, \
    f"a read that fails did not let the controller go: {out}"
SDL.read_fails = False
print("   a read that fails: GONE                             OK")

SDL.naxes = 2                                # the next one has two axes
out = lines_of(pad, 3)
assert pad.joy is not None and "GONE" not in out, \
    f"a device with two axes was taken for one that went away: {out}"
assert out[1] == "AXES 0.0000 0.0000 0.0000 0.0000", \
    f"the axes it does not have did not read 0: {out}"
SDL.naxes = 4
print("   one with fewer than four axes opens, and stays open OK")

# The guard is on the read, not around the pump: an error from the pump is not
# one of the two that come up in normal use, and hiding it would hide a broken
# SDL behind a reader that reports nothing.
body = PAD_SRC[PAD_SRC.index("    def sample(self)"):]
body = body[:body.index("\n    def ", 1)]
assert body.index("self.pg.event.get()") < body.index("try:"), \
    "sample() now guards the pump as well as the read"
print("   and only the open and the read are guarded         OK")

# ---- 5. why any of this matters --------------------------------------------
# An unhandled exception in a Qt slot is not a traceback and a carry-on, it is
# SIGABRT. This was demonstrated once, by raising in a QTimer slot: exit -6,
# and macOS raised a crash report for it. The report is not repeated here —
# a suite that pops a system crash dialog every run is worse than one that
# writes the finding down — and the operator's own report of the DualSense
# crash carries the same stack, which is the evidence that matters:
#
#     5  QtCore          QMessageLogger::fatal(char const*, ...)
#     6  QtCore.abi3.so  pyqt6_err_print() + 888
#     7  QtCore.abi3.so  PyQtSlotProxy::unislot(void**)
#     10 QtCore          QTimer::timerEvent(QTimerEvent*)
#     Termination Reason: SIGNAL 6, Abort trap: 6
#
# So init() and poll() must not raise, even when the reader cannot start at all.
print("\n5. the app side, which runs in the QTimer slot:")


class Catch(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []
    def emit(self, record):
        self.lines.append(record.getMessage())


catch = Catch()
logging.getLogger("motion.joystick").addHandler(catch)
logging.getLogger("motion.joystick").setLevel(logging.INFO)
logging.getLogger("motion.joystick").propagate = False
joy = JoystickHandler(reader=[str(REPO / "no-such-python-here")])
try:
    for _ in range(5):
        assert joy.init() is False and joy.poll() is False
except BaseException as e:
    raise AssertionError(
        f"init()/poll() raised {type(e).__name__}: {e}\n"
        "    It runs in a QTimer slot, and PyQt6 turns that into an abort") from None
assert not joy.connected
t = joy._reader._thread
t.join(5)
joy.close()
assert any("would not start" in l for l in catch.lines), \
    f"a reader that cannot start was not logged: {catch.lines}"
print("   a reader that cannot start: no exception, logged    OK")

# ---- 6. the dispatcher's unplugged path ------------------------------------
# _tick is the slot itself. Its no-joystick branch is one call to init(), so it
# inherits everything above — but check the branch is still that shape, because
# an unguarded call added beside it would land straight back in qFatal().
print("\n6. the tick that runs while unplugged:")
DISP = (REPO / "pc_app/motion/command_dispatcher.py").read_text()
tick = DISP[DISP.index("    def _tick(self) -> None:"):]
tick = tick[:tick.index("\n\n")]
assert "if not self._joy.connected:" in tick and "self._joy.init()" in tick, \
    "the unplugged branch changed shape"
assert tick.count("self._joy.") == 2, \
    f"the unplugged branch touches the joystick {tick.count('self._joy.')} times; " \
    "everything it\n    calls has to be non-raising, because this is the slot"
print("   nothing but init(), which cannot raise            OK")

print("\nALL CHECKS PASSED")
