"""Connecting a controller does not halt the app.

2026-12-14, the home rig: a PS4 controller connected over Bluetooth while the
PC app ran, and the whole app stopped for five seconds.  Nothing in comms.log
from 19:16:03.0 to 19:16:08.0, not even from the radio thread; then
"Joystick: PS4 Controller", and cam1 greyed: "nothing heard from it for 4.1 s".
The app had heard nothing because it could not read anything.

SDL takes its time over an arriving controller, and pygame calls SDL without
releasing Python's GIL.  Its joystick module has no GIL release in it at all
(`nm -u joystick.cpython-*.so` lists no PyEval_SaveThread), so moving the open
to a thread would have frozen every thread just the same.  Section 1 shows that
with a call made the way pygame makes it.  The controller is now read in a
process of its own (pc_app/motion/pad_reader.py), and the app listens to it.

Here a fake reader process stands in for pygame and SDL, slow in the same way:
its open and its pump hold its GIL, through ctypes.PyDLL, for as long as the
plan says.  Its own GIL, not the app's: that is the point.

Run directly, or via tools/run_tests.sh with the rest.
"""
import atexit, ctypes, json, logging, os, pathlib, shutil, signal, subprocess, \
    sys, tempfile, textwrap, threading, time

REPO = pathlib.Path(__file__).resolve().parent.parent
APP = REPO / "pc_app"
sys.path.insert(0, str(APP))

from motion import joystick
from motion.joystick import JoystickHandler

TICK_S = 0.05          # the dispatcher's 20 Hz
MAX_PAUSE_S = 0.25     # a tick later than this is the app being held up

if sys.platform == "win32":
    _k32 = ctypes.PyDLL("kernel32")
    def hold(s):
        _k32.Sleep(int(s * 1000))
else:
    _libc = ctypes.PyDLL(None)
    def hold(s):
        # A C call that keeps the GIL until it returns, as pygame's do.
        while s > 0:
            step = min(s, 0.9)               # usleep takes under a second
            _libc.usleep(int(step * 1e6))
            s -= step

FAKE = pathlib.Path(tempfile.mkdtemp()) / "fake_pad_reader.py"
atexit.register(shutil.rmtree, FAKE.parent, ignore_errors=True)
FAKE.write_text(textwrap.dedent(f"""
    import ctypes, json, os, sys, time, types
    plan = json.loads(sys.argv[1])
    T0 = time.monotonic()
    def since():
        return time.monotonic() - T0

    if sys.platform == "win32":
        _k32 = ctypes.PyDLL("kernel32")
        def hold(s):
            _k32.Sleep(int(s * 1000))
    else:
        _libc = ctypes.PyDLL(None)
        def hold(s):
            while s > 0:
                step = min(s, 0.9)
                _libc.usleep(int(step * 1e6))
                s -= step

    class error(RuntimeError):
        pass

    state = {{"gone": False, "stalled": False, "opened": 0}}
    AXES = plan.get("axes", [0.0, 0.0, 0.0, 0.0])

    def count():
        return 1 if since() >= plan.get("count_at", 0) and not state["gone"] else 0

    class Joy:
        def __init__(self, n): self.n = n
        def init(self): pass
        def quit(self): pass
        def get_name(self): return "Fake Pad"
        def get_instance_id(self): return self.n
        def get_numaxes(self): return 4
        def get_axis(self, i): return AXES[i]

    def Joystick(i):
        if i >= count():
            raise error("Invalid joystick device number")
        if state["opened"] == 0:
            hold(plan.get("open_hold", 0))
        state["opened"] += 1
        return Joy(state["opened"])

    def get():
        t = since()
        if plan.get("exit_at") is not None and t >= plan["exit_at"]:
            sys.stdout.flush()
            os._exit(3)
        if plan.get("stall_at") is not None and t >= plan["stall_at"] \\
                and not state["stalled"]:
            state["stalled"] = True
            hold(plan["stall_hold"])
        if plan.get("gone_at") is not None and t >= plan["gone_at"] \\
                and not state["gone"]:
            state["gone"] = True
            return [types.SimpleNamespace(type=1542, instance_id=state["opened"])]
        return []

    pg = types.ModuleType("pygame")
    pg.error = error
    pg.JOYDEVICEADDED, pg.JOYDEVICEREMOVED = 1541, 1542
    pg.display = types.SimpleNamespace(init=lambda: None)
    pg.joystick = types.SimpleNamespace(init=lambda: None, get_count=count,
                                        Joystick=Joystick)
    pg.event = types.SimpleNamespace(get=get)
    sys.modules["pygame"] = pg
    sys.path.insert(0, {str(APP / "motion")!r})
    import pad_reader
    pad_reader.main()
"""))


def fake(**plan):
    return [sys.executable, str(FAKE), json.dumps(plan)]


class Catch(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []
    def emit(self, record):
        self.lines.append(record.getMessage())
    def has(self, text):
        return any(text in l for l in self.lines)
    def find(self, text):
        return next((l for l in self.lines if text in l), None)


LOG = logging.getLogger("motion.joystick")
LOG.setLevel(logging.INFO)
LOG.propagate = False


def run(joy, seconds, until=None, each=None):
    """Tick like the dispatcher: init() while unplugged, else poll().  Returns
    the longest gap between two ticks."""
    worst, last = 0.0, time.monotonic()
    end = last + seconds
    while time.monotonic() < end:
        if joy.connected:
            joy.poll()
        else:
            joy.init()
        if each:
            each()
        if until and until():
            break
        time.sleep(TICK_S)
        now = time.monotonic()
        worst, last = max(worst, now - last), now
    return worst


def fresh(plan_kwargs):
    catch = Catch()
    for h in list(LOG.handlers):
        LOG.removeHandler(h)
    LOG.addHandler(catch)
    return JoystickHandler(reader=fake(**plan_kwargs)), catch


# ---- 1. why a thread would not do -------------------------------------------
print("1. a call made the way pygame makes it, from a thread:")
worst, last = 0.0, time.monotonic()
t = threading.Thread(target=hold, args=(0.8,))
t.start()
end = last + 1.2
while time.monotonic() < end:
    time.sleep(0.01)
    now = time.monotonic()
    worst, last = max(worst, now - last), now
t.join()
assert worst > 0.6, \
    f"a GIL-holding call in a thread held the main thread only {worst:.2f} s of " \
    "0.8 s.\n    If that is now true of pygame too, a thread would do and the " \
    "reader process\n    could go — but check pygame's joystick module first"
print(f"   held the main thread {worst:.2f} s of 0.80 s: a thread is no fix  OK")

# ---- 2. a controller that takes two seconds to open ------------------------
print("\n2. a controller whose open holds SDL for 2 s:")
joy, catch = fresh(dict(count_at=0.3, open_hold=2.0, axes=[0.0, 0.0, 0.5, 0.0]))
worst = run(joy, 8, until=lambda: joy.axes.pan > 0.3)
joy.close()
assert joy.connected and joy.axes.pan > 0.3, \
    f"the controller never came through: connected={joy.connected} " \
    f"axes={joy.axes} log={catch.lines}"
assert worst < MAX_PAUSE_S, \
    f"the app was held up {worst:.2f} s while the controller opened — the freeze"
line = catch.find("Joystick: Fake Pad")
assert line and float(line.split("opened in ")[1].split()[0]) >= 1.9, \
    f"the open time is not in the connect line: {line!r}"
print(f"   longest pause {worst * 1000:.0f} ms; connected; right stick → pan  OK")
print(f"   logged: {line}")

# ---- 3. the reader stalls with the stick held over --------------------------
print("\n3. the reader stalls 1.5 s with the stick held over:")
joy, catch = fresh(dict(axes=[0.0, 0.0, 0.8, 0.0], stall_at=1.0, stall_hold=1.5))
seen = {"moving": False, "centred_after": None, "back": False}

def watch():
    pan = joy.axes.pan
    if pan > 0.5:
        if seen["centred_after"] is not None:
            seen["back"] = True
        seen["moving"] = True
    elif pan == 0.0 and seen["moving"] and seen["centred_after"] is None:
        # How old the last reading was when the stick read centred.
        seen["centred_after"] = time.monotonic() - joy._reader.reading.t

worst = run(joy, 8, until=lambda: seen["back"], each=watch)
joy.close()
assert seen["moving"], f"the stick never came through: {catch.lines}"
assert seen["centred_after"] is not None, \
    "the stick kept its last value through the stall: the mount would have " \
    "carried on\n    at that speed with nothing reading the controller"
assert seen["centred_after"] <= joystick.STALE_S + 0.15, \
    f"centred {seen['centred_after']:.2f} s after the last reading; " \
    f"STALE_S is {joystick.STALE_S}"
assert seen["back"], "the stick did not come back after the stall"
assert worst < MAX_PAUSE_S, f"the app was held up {worst:.2f} s by the stall"
back = catch.find("readings back after")
secs = float(back.split("after ")[1].split()[0]) if back else 0
assert catch.has("Controller readings stopped") and 1.2 <= secs <= 2.0, \
    f"the stall was not logged as it happened: {catch.lines}"
assert catch.has("busy for 1.5") or catch.has("busy for 1.4"), \
    f"the reader's own account of the stall is missing: {catch.lines}"
print(f"   centred {seen['centred_after']:.2f} s after the last reading, "
      f"back after the stall  OK")
print(f"   logged: {back}")

# ---- 4. a controller that goes: one stop, from the real dispatcher -------------
print("\n4. a controller that goes, through CommandDispatcher._tick:")
from PyQt6.QtCore import QCoreApplication
qapp = QCoreApplication.instance() or QCoreApplication(sys.argv)
from motion.command_dispatcher import CommandDispatcher


class FakeMM:
    def __init__(self):
        self.jogs = []
    def send_jog(self, mount, pan, tilt, slider, zoom, *a, **k):
        self.jogs.append((pan, tilt, slider, zoom))


joy, catch = fresh(dict(axes=[0.0, 0.0, 0.8, 0.0], gone_at=1.5))
mm = FakeMM()
disp = CommandDispatcher(joy, mm)
disp._timer.stop()                       # ticked by hand below
end = time.monotonic() + 6
while time.monotonic() < end and not (catch.has("disconnected")
                                      and not joy.connected and len(mm.jogs) > 3):
    disp._tick()
    time.sleep(TICK_S)
for _ in range(5):                       # and a few ticks after
    disp._tick()
    time.sleep(TICK_S)
joy.close()
moving = [j for j in mm.jogs if j[0] > 0]
assert moving, f"no jog went out while the stick was held: {mm.jogs[:5]}"
assert mm.jogs[-1] == (0, 0, 0, 0), \
    f"the last jog was {mm.jogs[-1]}, not a stop — the mount would carry on " \
    "at the\n    last speed after the controller went"
assert mm.jogs.count((0, 0, 0, 0)) == 1, \
    f"{mm.jogs.count((0, 0, 0, 0))} stops; expected the one"
assert not joy.connected and catch.has("Joystick disconnected")
print(f"   {len(moving)} jogs while held, then one stop, then nothing  OK")

# ---- 5. the reader stops: the app starts another ------------------------------
print("\n5. the reader process exits:")
saved = joystick.RETRY_S, joystick._STARTUP_S
joystick.RETRY_S, joystick._STARTUP_S = 0.3, 0.2
try:
    joy, catch = fresh(dict(axes=[0.0, 0.0, 0.8, 0.0], exit_at=1.0))
    gens = set()
    run(joy, 8, until=lambda: len(gens) >= 2,
        each=lambda: gens.add(joy._gen) if joy._gen else None)
    joy.close()
finally:
    joystick.RETRY_S, joystick._STARTUP_S = saved
assert catch.has("stopped (exit code 3)"), f"the exit was not logged: {catch.lines}"
assert len(gens) >= 2, \
    f"no second reader came up after the first exited: {catch.lines}"
print("   exit logged, and a new reader opens the controller again  OK")

# ---- 6. the app goes: so does the reader ----------------------------------------
print("\n6. the app is killed:")
if sys.platform == "win32":
    print("   skipped on Windows (POSIX process checks)")
else:
    parent = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
        import json, sys, time
        sys.path.insert(0, {str(APP)!r})
        from motion.joystick import JoystickHandler
        joy = JoystickHandler(reader={fake(count_at=999)!r})
        joy.init()
        while joy._reader.proc is None:
            time.sleep(0.01)
        print(joy._reader.proc.pid, flush=True)
        time.sleep(60)
    """)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    child = int(parent.stdout.readline())
    time.sleep(0.5)                      # it has said NONE, and is now silent
    os.kill(parent.pid, signal.SIGKILL)  # no clean-up of any kind
    parent.wait()
    end = time.monotonic() + 3
    alive = True
    while alive and time.monotonic() < end:
        try:
            os.kill(child, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            alive = False
    if alive:
        os.kill(child, signal.SIGKILL)
    assert not alive, \
        "the reader outlived the app: killed with no clean-up, the app's end of " \
        "the\n    reader's stdin closed, and the reader did not notice.  A " \
        "restarted app would\n    have two readers on one controller"
    print("   the reader exits when the app's end of its stdin closes  OK")

# ---- 7. the real reader, on this machine ---------------------------------------
print("\n7. the real reader (pygame) on this machine:")
import importlib.util
if importlib.util.find_spec("pygame") is None:
    print("   skipped: pygame not installed here")
else:
    catch = Catch()
    for h in list(LOG.handlers):
        LOG.removeHandler(h)
    LOG.addHandler(catch)
    joy = JoystickHandler()
    end = time.monotonic() + 8
    while time.monotonic() < end and not (catch.has("No joystick detected")
                                          or catch.has("Joystick: ")):
        joy.init()
        time.sleep(TICK_S)
    proc = joy._reader.proc
    registered = ""
    if sys.platform == "darwin" and proc is not None:
        registered = subprocess.run(["lsappinfo", "find", f"pid={proc.pid}"],
                                    capture_output=True, text=True).stdout.strip()
    joy.close()
    assert catch.has("No joystick detected") or catch.has("Joystick: "), \
        f"the reader said nothing in 8 s: {catch.lines}"
    stray = [l for l in catch.lines if l.startswith("Controller reader")
             and "busy" not in l]
    assert not stray, f"the reader complained: {stray}"
    assert not registered, \
        f"the reader registered as a macOS app ({registered}): a Dock icon, and " \
        "it can\n    take the focus — out of the operator's fullscreen"
    print(f"   it reports ({catch.lines[0]})  OK")
    if sys.platform == "darwin":
        print("   and is not a macOS app: no Dock icon, no focus taken  OK")

print("\nALL CHECKS PASSED")
