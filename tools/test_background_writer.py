"""A slow disk or a stuck terminal does not hold up the PC app.

On 2026-12-31 the iMac's disk took two seconds for each log line, once nine, and every
thread that had something to log waited for it: for 26 s the lens did not follow, and an
E-STOP pressed in the window would have waited as well.  Since then threads of their own
write the log and the small files (pc_app/background_writer.py).

  1. a terminal that takes nothing: the app goes on, everything is in the file, and it
     still closes.  The old way hangs in it, so the terminal in this test really is stuck
  2. a disk that takes a second and a half for each write: nobody waits longer than a
     moment, nothing is lost or out of order, and the log says that it was slow
  3. more than can wait: the oldest go, and the log says how many
  4. many threads at once, and a file that is full: every line there once, in order
  5. the last line before a crash is in the file, and so is all that waits at the end
  6. the small files: the newest version, never half of one, and a failure is told
  7. what a terminal can be: none, an editor's own, a pipe, one that knows no arrows
  8. the whole window with a hub on 127.0.0.1, and its E-STOP pressed while the terminal is
     stuck, or while each write takes the disk two seconds: it reaches the hub at once

It uses main.py's own set-up of the log, in processes of its own.  Run directly, or via
tools/run_tests.sh.
"""
import io, json, logging, logging.handlers, os, pathlib, re, socket, subprocess, sys, tempfile, threading, time

REPO = pathlib.Path(__file__).resolve().parent.parent
APP = REPO / "pc_app"
sys.path.insert(0, str(APP))
import background_writer
from background_writer import InBackground, into_file, into_terminal

HOME = pathlib.Path(tempfile.mkdtemp(prefix="writer-"))
main = (APP / "main.py").read_text(encoding="utf-8")
SETUP = main[main.index("_LOG_FMT ="):main.index("libraries.report()")]
OLD = '''
logging.basicConfig(level=logging.INFO, format="%(message)s", handlers=[logging.StreamHandler(),
    logging.handlers.RotatingFileHandler(__file__ + ".log", encoding="utf-8")])
'''
seq = iter(range(1000))


def app(body, setup=SETUP, before="", **how):
    """The app's log in a process of its own.  -> the process, and its folder"""
    here = HOME / f"app{next(seq)}"
    here.mkdir()
    script = f"""
import logging, logging.handlers, os, sys, threading, time
from pathlib import Path
sys.path.insert(0, {str(APP)!r})
import background_writer
__file__ = {str(here / "main.py")!r}
{before}
{setup}
log = logging.getLogger("app")
{body}
"""
    how = {"stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL, "text": True, "encoding": "utf-8"} | how
    p = subprocess.Popen([sys.executable, "-c", script], **how)
    limit = threading.Timer(60, p.kill)         # one that hangs must not hang this test
    limit.daemon = True
    limit.start()
    return p, here


def logged(here):
    return (here / "logs" / "comms.log").read_text(encoding="utf-8").splitlines()


def numbers(lines):
    return [int(m[1]) for m in (re.search(r"line (\d+)", l) for l in lines) if m]


TIMED = """
times = []
for n in range({many}):
    t = time.perf_counter()
    log.info("line %d %s", n, "." * {long})
    times.append(time.perf_counter() - t)
    time.sleep({pause})
print(max(times), sum(times), flush=True)
"""


def the_terminal():
    print("1. a terminal that takes nothing:")
    many = 3000
    p, here = app(TIMED.format(many=many, pause=0, long=100), stderr=subprocess.PIPE)     # and nobody reads it
    old, _ = app(TIMED.format(many=many, pause=0, long=100), OLD, stderr=subprocess.PIPE)
    slowest, _ = map(float, p.stdout.readline().split())
    began = time.monotonic()
    assert p.wait(20) == 0, f"it does not close: {p.returncode}"
    took = time.monotonic() - began
    assert old.poll() is None, "the old way got through: this terminal is not stuck, and nothing here was tested"
    old.kill()
    came = p.stderr.read()
    assert len(numbers(came.splitlines())) < many / 2, "it took everything after all"
    assert numbers(logged(here)) == list(range(many)), "the file is not complete"
    assert slowest < 0.5, f"one line held up the app for {slowest:.2f} s"
    assert took < 5, f"it took {took:.1f} s to close"
    print(f"   {many} lines, the slowest {1000 * slowest:.0f} ms, all of them in the file; closed in {took:.1f} s     OK")
    print("   the old way is still stuck in it                              OK")


def the_disk():
    print("\n2. a disk that takes 1.5 s for each write, three times:")
    slow = """
real, left = _log_file.emit, [1.5] * 3
def emit(record):
    time.sleep(left.pop() if left else 0)
    real(record)
_log_file.emit = emit
"""
    p, here = app(slow + TIMED.format(many=100, pause=0.06, long=100))
    slowest, together = map(float, p.stdout.readline().split())
    assert p.wait(20) == 0
    lines = logged(here)
    assert numbers(lines) == list(range(100)), "lines are missing, or out of order"
    assert slowest < 0.3, f"one line held up the app for {slowest:.2f} s"
    assert together < 0.6, f"every line waits a little: {together:.2f} s in 6"
    told = [l for l in lines if "LOG: " in l]
    assert len(told) == 1 and re.search(r"LOG: the disk was slow or stuck for 0:00:0[45]\.  The app went on meanwhile\.$",
                                        told[0]), told
    print(f"   100 lines in 6 s, the slowest {1000 * slowest:.0f} ms, none lost, and the log says so   OK")

    # Slow once, and then nothing to log for a while: the while is not the disk's.
    got, clock = [], [100.0]
    real, background_writer.time = background_writer.time, type("T", (), {
        "monotonic": staticmethod(lambda: clock[0]), "sleep": time.sleep})
    try:
        def write(lines):
            got.extend(lines)
            clock[0] += 3 if "slow" in lines[0] else 0
        h = InBackground("the disk", write, most=9, wait=2.0)
        notes = Notes()
        for text, later in (("slow", 600), ("quick", 1), ("slow", 1), ("slow", 1), ("quick", 1), ("quick", 1)):
            h.handle(logging.makeLogRecord({"msg": text}))
            settle(h)
            clock[0] += later
        assert notes.take() == [
            "LOG: the disk was slow or stuck for 0:00:03.  The app went on meanwhile.",
            "LOG: the disk was slow or stuck for 0:00:07.  The app went on meanwhile."]
        h.close()
    finally:
        background_writer.time = real
    print("   for as long as it was, not for as long as nothing was logged    OK")


class Notes(logging.Handler):
    """What background_writer itself says."""
    def __init__(self):
        super().__init__(); self.got = []
        lg = logging.getLogger("background_writer")
        lg.handlers, lg.propagate = [self], False
        lg.setLevel(logging.INFO)
    def emit(self, r): self.got.append(r.getMessage())
    def take(self):
        g, self.got = self.got, []
        return g


def settle(h):
    """Until it has written all, and has said what it has to say."""
    end = time.monotonic() + 5
    while time.monotonic() < end:
        with h._change:
            if not h._lines and h._written == h._taken:
                break
        time.sleep(0.002)
    time.sleep(0.02)


def too_many():
    print("\n3. more than can wait:")
    got, free, inside = [], threading.Event(), threading.Event()
    def write(lines):
        inside.set()
        assert free.wait(10)
        got.append(lines)
    notes = Notes()
    h = InBackground("the terminal", write, most=50)
    h.handle(logging.makeLogRecord({"msg": "0"}))
    assert inside.wait(5)
    began = time.monotonic()
    for n in range(1, 201):
        h.handle(logging.makeLogRecord({"msg": str(n)}))
    assert time.monotonic() - began < 0.5, "it waits for a terminal"
    free.set()
    settle(h)
    assert got == [["0"], ["... 150 lines are missing here: the terminal could not take them in time",
                           *map(str, range(151, 201))]], got
    h.addFilter(lambda r: r.msg != "not this one")
    h.handle(logging.makeLogRecord({"msg": "not this one"}))
    h.handle(logging.makeLogRecord({"msg": "after"}))
    settle(h)
    assert got[-1] == ["after"], "it goes on counting lines that were told already"

    # What cannot be written, or not even be put into words, ends nothing.
    fails = [OSError("disk full")]
    h2 = InBackground("the disk", lambda lines: got.append(lines) if not fails else (_ for _ in ()).throw(fails.pop()),
                      most=50, wait=1.0)
    h2.handle(logging.makeLogRecord({"msg": "lost"}))
    h2.handle(logging.makeLogRecord({"msg": "%d", "args": ("no number",), "pathname": "here.py", "lineno": 7}))
    assert got[-1][0].startswith("LOG: a line from here.py:7 cannot be put together: TypeError"), got[-1]
    h2.handle(logging.makeLogRecord({"msg": "there"}))
    settle(h2)
    assert got[-1] == ["there"], got[-1]
    h.close(); h2.close()
    assert not notes.take()
    print("   the oldest go, and how many is said where they are missing      OK")
    print("   one that cannot be written, or not be put together: it goes on  OK")


def many_at_once():
    print("\n4. eight threads at once, into files of 20 kB:")
    here = HOME / "many"
    here.mkdir()
    inner = logging.handlers.RotatingFileHandler(here / "x.log", maxBytes=20_000, backupCount=500, encoding="utf-8")
    write, writes, times = into_file(inner), [], []
    def noted(lines):
        writes.append(sum(len(l.encode()) + 1 for l in lines))
        write(lines)
    h = InBackground("the disk", noted, most=20_000, wait=0.02)
    def talk(who):
        for n in range(700):
            t = time.perf_counter()
            h.handle(logging.makeLogRecord({"msg": f"{who} {n} → a line\nand what belongs to it"}))
            times.append(time.perf_counter() - t)
    threads = [threading.Thread(target=talk, args=(w,)) for w in range(8)]
    for t in threads: t.start()
    for t in threads: t.join()
    h.close(); inner.close()
    files = sorted(here.glob("x.log*"), key=lambda f: -int(f.suffix[1:]) if f.suffix != ".log" else 1)
    text = "".join(f.read_text(encoding="utf-8") for f in files)
    lines = text.split("\n")
    assert lines.pop() == "" and all(l == "and what belongs to it" for l in lines[1::2]), "lines got mixed up"
    for who in range(8):
        assert [int(l.split()[1]) for l in lines[::2] if l.split()[0] == str(who)] == list(range(700)), who
    # What waited together is written together: on a busy computer that can be more than a file holds.
    assert len(files) > 1 and all(f.stat().st_size < 1.25 * max(20_000, *writes) for f in files), \
        ([f.stat().st_size for f in files], max(writes))
    print(f"   5600 there, each thread's in its order, in {len(files)} files; half of them took "
          f"{1000 * sorted(times)[len(times) // 2]:.2f} ms   OK")


def the_end():
    print("\n5. the last lines:")
    runs = [app("log.info('line %d', 7)\nos._exit(3)") for _ in range(8)]
    for p, here in runs:
        assert p.wait(20) == 3 and numbers(logged(here)) == [7], "the last line before a crash is not in the file"
    runs = [app("real = _log_file.emit; left = [0.2]\n"
                "_log_file.emit = lambda r: (time.sleep(left.pop() if left else 0), real(r))\n"
                "log.info('line %d', 6); time.sleep(0.6); log.info('line %d', 7)\nos._exit(3)") for _ in range(8)]
    for p, here in runs:
        assert p.wait(20) == 3 and numbers(logged(here)) == [6, 7], "slow once, and the last lines are not waited for any more"
    print("   the one right before a crash is in the file                     OK")
    slow = "real = _log_file.emit\n_log_file.emit = lambda r: (time.sleep(1), real(r))\n"
    many = "for n in range(500): log.info('line %d', n)\n"
    p, here = app(slow + many)
    q, there = app(many + "raise SystemExit(5)")
    assert p.wait(20) == 0 and numbers(logged(here)) == list(range(500)), "what waited at the end is lost"
    assert q.wait(20) == 5 and numbers(logged(there)) == list(range(500))
    print("   closed with 500 lines still to be written: they are all there   OK")
    # Slow until just then: the line that says so is logged while logging closes the log.
    p, here = app("real = _log_file.emit\nleft = [1.3]\n"
                  "_log_file.emit = lambda r: (time.sleep(left.pop() if left else 0), real(r))\n" + many +
                  "print('closing', flush=True)")
    p.stdout.readline()
    began = time.monotonic()
    assert p.wait(20) == 0
    took = time.monotonic() - began
    lines = logged(here)
    assert numbers(lines) == list(range(500)) and "LOG: the disk was slow or stuck for 0:00:01" in lines[-1], lines[-1]
    assert took < 5, f"{took:.1f} s to close, with a disk that is quick again after 1.3"
    print(f"   slow until just then: closed in {took:.1f} s, and the log still says so    OK")


def small_files():
    print("\n6. the small files:")
    save, finish, failed = background_writer.save, background_writer.finish, []
    f = HOME / "new" / "folder" / "state.json"
    real, free, inside, times = background_writer.os.replace, threading.Event(), threading.Event(), []
    def replace(a, b):
        times.append(pathlib.Path(a).read_text(encoding="utf-8"))
        inside.set()
        assert free.wait(10)
        real(a, b)
    background_writer.os.replace = replace
    try:
        began = time.monotonic()
        save(f, '"1 →"', failed.append)
        assert inside.wait(5) and not f.exists()
        for n in range(2, 50):
            save(f, str(n), failed.append)
        save(HOME / "other.json", "x", failed.append)
        assert time.monotonic() - began < 1, "it waits for the disk"
        assert finish(0.05) is False, "it says all is written, and it is not"
        free.set()
        assert finish() is True
    finally:
        background_writer.os.replace = real
    assert f.read_text() == "49" and (HOME / "other.json").read_text() == "x" and times == ['"1 →"', "49", "x"], times
    assert not failed and not list(HOME.rglob("*.tmp"))
    print("   the caller does not wait, and the newest version is what counts OK")
    (HOME / "file").write_text("no folder")
    save(HOME / "file" / "in it.json", "x", failed.append)
    assert finish() and isinstance(failed.pop(), OSError) and not failed
    save(None, "x", failed.append)
    assert finish() and isinstance(failed.pop(), AttributeError) and not failed
    save(f, "50", failed.append)
    assert finish() and f.read_text() == "50" and not failed, "after a failure nothing is written any more"
    print("   a failure is told, and does not keep the next one from it       OK")
    p, here = app("real = os.replace; os.replace = lambda a, b: (time.sleep(0.5), real(a, b))\n"
                  "background_writer.save(Path(__file__).with_name('s.json'), '[1]', print)")
    assert p.wait(20) == 0 and json.loads((here / "s.json").read_text()) == [1]
    print("   closed right after: it is written                               OK")

    # The mounts' run times, saved by the thread that reads from the hub.  What the focus trial
    # has learned is saved by the window's: see test_focus_follow.py.
    try:
        from comms.bridge import Bridge
    except ImportError as e:
        print(f"   who saves them: not looked at, {e}")
        return
    free.clear(); inside.clear()
    background_writer.os.replace = replace
    try:
        b = Bridge()
        b._node_state_path = lambda: HOME / "node_state.json"
        began = time.monotonic()
        b._node_state_written = began - 1000
        b._node_state_save("hub", 5, 1)
        assert time.monotonic() - began < 1, "the thread that reads from the hub waits for the disk"
        assert inside.wait(5)
    finally:
        free.set()
        assert finish(5)
        background_writer.os.replace = real
    assert json.loads((HOME / "node_state.json").read_text())["hub"]["uptime_s"] == 5
    print("   and the thread that reads from the hub does not wait for them   OK")


def terminals():
    print("\n7. what a terminal can be:")
    line = "log.info('line %d → end', 1)\n"
    p, here = app(line, before="sys.stderr = None", stderr=subprocess.PIPE)
    q, there = app(line, before="sys.stderr = None; sys.stdout = None")
    assert p.wait(20) == 0 and q.wait(20) == 0 and p.stderr.read() == ""
    assert numbers(logged(here)) == numbers(logged(there)) == [1]
    print("   none at all, as on Windows without a console: the file is there OK")
    env = os.environ | {"PYTHONIOENCODING": "ascii"}
    p, here = app(line, stderr=subprocess.PIPE, env=env)
    text = p.stderr.read()
    assert p.wait(20) == 0 and "line 1 \\u2192 end" in text and "→" in logged(here)[0], text
    print("   one that knows no arrows gets them described                    OK")
    err, sys.stderr = sys.stderr, None
    try:
        assert into_terminal() is None
        sys.stderr = io.StringIO()
        write = into_terminal()
        write(["a", "b"])
        assert sys.stderr.getvalue() == "a\nb\n"
    finally:
        sys.stderr = err
    print("   an editor's own                                                 OK")
    if os.name == "posix":
        # One that is full says so instead of waiting, or takes a part of a line.  Nothing is
        # lost, and nothing runs hot.
        many = 700
        p, here = app("os.set_blocking(2, False)\n" + TIMED.format(many=many, pause=0, long=3000) +
                      "t = time.process_time()\ntime.sleep(1.1)\nprint(time.process_time() - t, flush=True)",
                      SETUP.replace("most=2_000", "most=9_000"), stderr=subprocess.PIPE)
        p.stdout.readline()                             # the times
        busy = float(p.stdout.readline())
        began = time.monotonic()
        text = p.stderr.read()
        assert p.wait(20) == 0 and numbers(logged(here)) == list(range(many))
        shown, kept = ([l for l in lines if " LOG: the terminal was slow" not in l]
                       for lines in (text.splitlines(), logged(here)))
        assert shown == kept, "lines are missing or torn"
        took = time.monotonic() - began
        assert busy < 0.3, f"{busy:.2f} s of the processor's time for a second of waiting"
        assert took < 1.5, f"{took:.1f} s to close, with a terminal that takes everything again"
        print("   one that does not wait when it is full: all of it comes         OK")


WINDOW = """
from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from comms import bridge as B, mount_manager as MM
from config import mount_config
from config.position_store import PositionStore
from motion import joystick
from ui import main_window
joystick._Reader.ensure_running = lambda self: None          # no process looking for controllers
{first}
app = QApplication([])
cfg = mount_config.AppConfig()
cfg.bridge_mode, cfg.bridge_host, cfg.bridge_tcp_port = "tcp", "127.0.0.1", {port}
br = B.Bridge()
mm = MM.MountManager(br)
w = main_window.MainWindow(cfg, br, mm, PositionStore(), joystick.JoystickHandler())
w.show()
talk = QTimer(); talk.timeout.connect(lambda: log.info("line")); talk.start(100)    # it always has something to log
class Hand(QObject):
    down = pyqtSignal()
    def press(self):                    # from a thread: a hand does not wait until the window is free
        print(time.time(), flush=True)
        self.down.emit()
hand = Hand()
hand.down.connect(lambda: QTest.mouseClick(w._estop_btn, Qt.MouseButton.LeftButton), Qt.ConnectionType.QueuedConnection)
def ready():
    if br.connected:
        wait.stop()
        {then}
        threading.Timer(0.5, hand.press).start()
wait = QTimer(); wait.timeout.connect(ready); wait.start(50)
app.exec()
"""


class Hub:
    """Takes what comes, and notes when an E-STOP came."""

    def __init__(self):
        self.stopped, self.links = [], 0
        self.door = socket.socket()
        self.door.bind(("127.0.0.1", 0))
        self.door.listen(5)
        self.port = self.door.getsockname()[1]
        threading.Thread(target=self.let_in, daemon=True).start()

    def let_in(self):
        while True:
            link, _ = self.door.accept()
            self.links += 1
            threading.Thread(target=self.hear, args=(link,), daemon=True).start()

    def hear(self, link):
        r = PacketReader()
        try:
            while data := link.recv(512):
                r.feed(data)
                self.stopped += [time.time() for p in r.packets() if p.cmd == Cmd.E_STOP]
        except OSError:
            pass


def whole_app():
    print("\n8. the E-STOP in the window:")
    full = 'for n in range(3000): log.info("line %d %s", n, "." * 100)'
    slow = "real = _log_file.emit; _log_file.emit = lambda r: (time.sleep(2), real(r))"
    env = os.environ | {"HOME": str(HOME), "USERPROFILE": str(HOME), "QT_QPA_PLATFORM": "offscreen"}
    # The old way with a file of its own that the scene can make slow.
    old = OLD.replace("logging.basicConfig(", "_log_file = logging.handlers.RotatingFileHandler(__file__ + '.log', encoding='utf-8')\n"
                      "logging.basicConfig(").replace('logging.handlers.RotatingFileHandler(__file__ + ".log", encoding="utf-8")]', "_log_file]")
    assert old.count("_log_file]") == 1
    scenes = {}
    for name, setup, first, then, err in (
            ("terminal", SETUP, full, "", subprocess.PIPE), ("terminal, the old way", old, full, "", subprocess.PIPE),
            ("disk", SETUP, "", slow, subprocess.DEVNULL), ("disk, the old way", old, "", slow, subprocess.DEVNULL)):
        hub = Hub()
        scenes[name] = hub, app(WINDOW.format(port=hub.port, first=first, then=then), setup, stderr=err, env=env)[0]
    late = {}
    try:
        for name in ("terminal", "disk", "disk, the old way"):
            hub, p = scenes[name]
            pressed = float(p.stdout.readline())
            end = time.monotonic() + 20
            while not hub.stopped and time.monotonic() < end: time.sleep(0.005)
            assert hub.stopped, f"{name}: the E-STOP never came"
            late[name] = hub.stopped[0] - pressed
        assert late["terminal"] < 0.5 and late["disk"] < 0.5, late
        assert late["disk, the old way"] > 1, f"nothing was slow here: {late}"
        assert scenes["terminal, the old way"][0].links == 0, "the terminal is not stuck"
    finally:
        for _, p in scenes.values(): p.kill()
    print(f"   the terminal stuck: at the hub {1000 * late['terminal']:.0f} ms after the press; the old way never got so far")
    print(f"   the disk slow: {1000 * late['disk']:.0f} ms; the old way {late['disk, the old way']:.1f} s".ljust(66) + "OK")


parts = [the_terminal, the_disk, too_many, many_at_once, the_end, small_files, terminals]
try:
    import PyQt6                                                    # noqa: F401
    from comms.protocol import Cmd, PacketReader
    parts.append(whole_app)
except ImportError:
    print("no PyQt6: without the window")
for part in [parts[int(sys.argv[1]) - 1]] if len(sys.argv) > 1 else parts:
    part()
print("\nALL CHECKS PASSED")
