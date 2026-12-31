"""The PC app does not blame a mount or the hub for its own standstill.

On 2026-12-31 the app was held up for 26 s by its own computer.  cam1 was greyed for it,
with nothing wrong with it, and a little more would have restarted the hub: the check for
a stuck hub saw commands without an answer.  The answers were there, nobody had read them.

  1. comms/rounds.py by hand: when a loop counts as held up, and since when not any more;
  2. the greying, on a clock of its own: a mount has its three seconds afresh, one that
     really went away greys all the same, and a standstill without an end hides nothing;
  3. the check for a stuck hub, on a clock of its own: nothing is done to the hub, and
     one that really is stuck is still found.  Without the excuse it is restarted;
  4. for real: the app in processes of its own with a hub on 127.0.0.1, stopped from
     outside for five seconds, or only its window, or only the thread that reads.

Run directly, or via tools/run_tests.sh.
"""
import logging, os, pathlib, re, signal, socket, struct, subprocess, sys, tempfile, threading, time, types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
APP = REPO / "pc_app"
sys.path.insert(0, str(APP))
try:
    from PyQt6.QtCore import QCoreApplication
except ImportError:
    print("PyQt6 not installed: the mount manager needs it, skipping.")
    print("\nALL CHECKS PASSED")
    sys.exit(0)

from comms import bridge as B, mount_manager as MM
from comms.protocol import Cmd, Packet, PacketReader, build_packet
from comms.rounds import Rounds

HOME = pathlib.Path(tempfile.mkdtemp(prefix="standstill-"))
HUB = 0xFE


class Log(logging.Handler):
    def __init__(self, name):
        super().__init__()
        self.got = []
        lg = logging.getLogger(name)
        lg.handlers, lg.propagate = [self], False
        lg.setLevel(logging.INFO)

    def emit(self, r):
        self.got.append(r.getMessage())

    def take(self, *words):
        g, self.got = self.got, []
        return [l for l in g if any(w in l for w in words)]


# ---- 1. by hand ------------------------------------------------------------------------------
def by_hand():
    print("1. a loop that comes round:")
    r = Rounds(1.0)
    assert r.since(5.0) == 0.0, "it has never come round, and is held up"
    assert [r.come_round(t) for t in (10.0, 10.1, 11.1, 12.0)] == [0.0] * 4 and r.since(12.5) == 0.0
    assert r.since(13.1) == 13.1, "held up at the moment, and nobody can tell"
    assert abs(r.come_round(20.0) - 8.0) < 1e-9 and r.since(20.5) == 20.0, "it does not count from when it came round"
    assert r.come_round(20.9) == 0.0 and r.since(21.0) == 20.0
    assert r.since(20.9 + Rounds.EXCUSES_S - 0.1) > 50 and r.since(20.9 + Rounds.EXCUSES_S + 0.1) == 20.0, \
        "a loop that never comes back excuses everything for ever"
    r.pause()
    assert r.since(900.0) == 20.0 and r.come_round(1000.0) == 0.0 and r.since(1000.1) == 20.0, \
        "it had nothing to come round for, and that counts as a standstill"
    # Asked by another thread just as it comes round: at no moment does it look as if all had been well.
    r = Rounds(1.0)
    r.come_round(10.0)
    seen = []
    class Watched(Rounds):
        def __setattr__(self, name, value):
            object.__setattr__(self, name, value)
            if hasattr(self, "_since") and self._last is not None:
                seen.append(self.since(30.0))
    w = Watched(1.0)
    w.come_round(10.0)
    seen.clear()
    w.come_round(30.0)
    assert seen and set(seen) == {30.0}, seen
    print("   late, held up at the moment, gone for good, and paused          OK")


# ---- 2. the greying --------------------------------------------------------------------------
class FakeLink:
    connected = True
    reading = None                                  # since when it has read; None: all the time
    idle = 0.0                                      # nothing sent for so long: 0, and nobody asks

    def __init__(self):
        self.reading_since = lambda now: self.reading(now) if self.reading else 0.0

    def on_packet(self, cb): self.cb = cb
    def off_packet(self, cb): pass
    def send(self, data): pass
    def seconds_since_tracked_tx(self): return self.idle


def greying():
    print("\n2. a mount after the window stood still:")
    qt = QCoreApplication.instance() or QCoreApplication([])        # noqa: F841 — kept alive
    log, clock = Log(MM.__name__), [1000.0]
    real, MM.time = MM.time, types.SimpleNamespace(monotonic=lambda: clock[0])
    try:
        def fresh(*cams):
            clock[0] += 1000
            link = FakeLink()
            mm = MM.MountManager(link)
            mm._hb_timer.stop()
            for c in cams: hear(link, c)
            mm._beat()
            log.take()
            return link, mm

        def hear(link, cam, cmd=Cmd.PONG):
            link.cb(Packet(mount_id=cam, seq=0, cmd=cmd, payload=b""))

        def on(seconds, link, mm, *cams):
            """The app runs, and these are heard.  -> what the log says, with its time."""
            said, t0 = [], clock[0]
            while clock[0] < t0 + seconds:
                clock[0] += 0.5
                for c in cams: hear(link, c)
                if (clock[0] - t0) % 1 == 0: mm._beat()
                said += [(clock[0] - t0, l) for l in log.take("GREYED", "PC APP")]
            return said

        link, mm = fresh(1, 2)
        assert on(5, link, mm, 1, 2) == []
        clock[0] += 26                              # the app stands still
        mm._beat()
        said = log.take("GREYED", "PC APP")
        assert said == ["PC APP: the window stood still for 26.0 s.  That was this computer, not the hub or a mount."], said
        said = on(8, link, mm, 1)                   # cam2 went away meanwhile
        assert len(said) == 1 and "cam2 GREYED" in said[0][1] and 3 < said[0][0] <= 4, said
        print("   26 s: cam1 stays, cam2 that went away meanwhile greys 4 s later OK")

        link, mm = fresh(1)
        for gap in (2.4, 2.4, 2.4):                 # harmless, and not worth a line
            hear(link, 1)
            clock[0] += gap
            mm._beat()
        assert log.take("GREYED", "PC APP") == []
        print("   a beat or two late: nothing at all                              OK")

        link, mm = fresh(1)                         # only the reading is held up
        held_from = clock[0]
        r = Rounds(1.0)
        r.come_round(held_from)
        link.reading = r.since
        said = on(28, link, mm)
        assert said == [], said
        r.come_round(clock[0])
        r.come_round(clock[0] + 0.1)
        said = on(2, link, mm) + on(3, link, mm, 1)
        assert said == [], said
        print("   nothing read for 28 s, while the window went on: it stays       OK")

        link, mm = fresh(1)                         # and it asks something each time it comes round
        link.idle = 99.0
        r = Rounds(1.0)
        r.come_round(clock[0])
        link.reading = r.since
        said = on(28, link, mm)
        assert said == [], f"answers that nobody read count as none: {said}"
        r.come_round(clock[0]); hear(link, 1); hear(link, 1, Cmd.ACK)
        link, mm = fresh(1)                         # heard all the time, and does nothing
        link.idle = 99.0
        said = on(8, link, mm, 1)
        assert len(said) == 1 and "its last 3 commands went unacknowledged" in said[0][1] and said[0][0] <= 4, said
        print("   nor for answers nobody has read; one that really gives none greys OK")

        link, mm = fresh(1)
        r = Rounds(1.0)
        r.come_round(clock[0])
        link.reading = r.since
        said = on(40, link, mm)
        assert len(said) == 1 and "cam1 GREYED" in said[0][1] and 30 <= said[0][0] <= 32, said
        print("   nothing read for longer than 30 s: then it greys                OK")

        link, mm = fresh(1)                         # a link that cannot tell
        del link.reading_since
        said = on(8, link, mm)
        assert len(said) == 1 and 3 < said[0][0] <= 5, said
    finally:
        MM.time = real


# ---- 3. the check for a stuck hub ------------------------------------------------------------
def stuck_hub():
    print("\n3. the check for a stuck hub, nothing read from 20 s to 46 s:")
    log, clock, world = Log(B.__name__), [0.0], [None]
    real, B.time = B.time, types.SimpleNamespace(
        monotonic=lambda: clock[0], time=lambda: 1.79e9 + clock[0], perf_counter=lambda: clock[0],
        sleep=lambda s: world[0](s))

    class Link(B.Bridge):
        _node_state_path = staticmethod(lambda: HOME / "none" / "node_state.json")
        def send(self, data): self.did.append((Cmd(data[B._PKT_OFF_CMD]).name, clock[0] - 1000))

    class Port:
        alive = True
        def __init__(self, did): self.did = did
        def mark_dead(self): self.did.append(("RECONNECT", clock[0] - 1000))

    def play(until, answers, how, held=(20, 46), knows=True):
        """The app's own loop for `until` seconds.  The mount speaks all the time; a command sent
        at t is answered if answers(t), and what comes while the reading is held up waits in the
        computer: first that the mount is there, two seconds later its answers."""
        clock[0] = 1000.0
        b = Link()
        b.did, b._running = [], True
        b._transport, b._reconnect_params, b._last_connect_t = Port(b.did), {"type": how}, clock[0]
        if not knows:
            b._reads = types.SimpleNamespace(come_round=lambda now: 0.0, since=lambda now: 0.0)
        seq, waiting = [0], []

        def step(s):
            for _ in range(4):
                clock[0] += s / 4
                t = clock[0] - 1000
                reads = not held[0] <= t < held[1]
                if t % 3 == 0:
                    seq[0] += 1
                    frame = bytearray(16)
                    frame[B._PKT_OFF_CMD], frame[B._PKT_OFF_MOUNT] = Cmd.GET_CONFIG, 1
                    frame[B._PKT_OFF_SEQ_LO] = seq[0]
                    b._note_tx_command(bytes(frame))
                    if answers(t):
                        waiting.append(seq[0])
                if reads:
                    b._reads.come_round(clock[0])
                    b._dispatch(Packet(1, 0, Cmd.PONG, b""))
                    if not held[1] <= t < held[1] + 2:
                        for n in waiting: b._dispatch(Packet(1, 0, Cmd.ACK, bytes([0, n])))
                        waiting.clear()
            if clock[0] - 1000 >= until:
                b._running = False
        world[0] = step
        log.take()
        b._monitor_loop(b._link_no)
        lost.extend(re.findall(r"CMD cam1 .* lost (\d+)", "\n".join(log.take("CMD cam1"))))
        return b.did

    lost = []                                       # what the log's summary says, every five minutes
    try:
        for how, wrong in (("serial", "HUB_REINIT_ESPNOW"), ("tcp", "RECONNECT")):
            did = play(120, lambda t: True, how, knows=False)
            # Its last answer is 15 s old then, and the mount was heard less than 15 s ago.
            assert did and did[0][0] == wrong and 33 <= did[0][1] <= 48, f"nothing here to be excused: {did}"
            print(f"   {how}: without the excuse {wrong} at {did[0][1]:.0f} s", end="")
            did = play(120, lambda t: True, how)
            assert did == [], did
            print(", with it nothing".ljust(26) + "OK")
        lost.clear()
        play(320, lambda t: True, "serial", knows=False)
        play(320, lambda t: True, "serial")
        assert len(lost) == 2 and int(lost[0]) > 3 and lost[1] == "0", lost
        print("   nor are commands lost that nobody has read the answers to       OK")
        did = play(150, lambda t: t < 20, "serial")
        assert [w for w, _ in did][:2] == ["HUB_REINIT_ESPNOW", "HUB_RESTART"] and 60 <= did[0][1] <= 63, did
        print(f"   really stuck since: its radio afresh at {did[0][1]:.0f} s, a restart at {did[1][1]:.0f} s     OK")
        did = play(120, lambda t: t < 20, "serial", held=(0, 0))
        assert did and 33 <= did[0][1] <= 36, did
        print("   and as soon as ever, if the app did not stand still             OK")

        # The window's own "No answer from the hub".
        b = Link()
        b._last_connect_t, b._last_rx_t = clock[0] - 500, clock[0] - 26
        b._reads.come_round(clock[0] - 26.1)
        assert b.no_answer_for() == 0.0, "held up at this moment, and the hub is said not to answer"
        b._reads.come_round(clock[0] - 1.0)
        assert abs(b.no_answer_for() - 1.0) < 1e-6
        b._reads.come_round(clock[0])
        clock[0] += 0.2
        assert abs(b.no_answer_for() - 1.2) < 1e-6 and abs(b.silent_for() - 26.2) < 1e-6
        print("   nor does the window say that the hub does not answer            OK")
    finally:
        B.time = real


# ---- 4. for real -----------------------------------------------------------------------------
class Hub:
    """Reports on itself ten times a second.  Its one mount only speaks when it is asked."""

    def __init__(self):
        self.mount_on = True
        self.door = socket.socket()
        self.door.bind(("127.0.0.1", 0))
        self.door.listen(5)
        self.port, self.links, self.open = self.door.getsockname()[1], 0, []
        threading.Thread(target=self.let_in, daemon=True).start()

    def let_in(self):
        while True:
            link, _ = self.door.accept()
            self.links += 1
            self.open.append(link)
            for f in self.talk, self.hear:
                threading.Thread(target=f, args=(link,), daemon=True).start()

    def talk(self, link):
        try:
            while True:
                link.sendall(build_packet(HUB, Cmd.HUB_DIAG, bytes(15)))
                time.sleep(0.1)
        except OSError:
            pass

    def hear(self, link):
        r = PacketReader()
        try:
            while data := link.recv(512):
                r.feed(data)
                for p in r.packets():
                    if self.mount_on and p.cmd == Cmd.PING:
                        link.sendall(build_packet(1, Cmd.PONG, b""))
                    elif self.mount_on and p.mount_id == 1:
                        link.sendall(build_packet(1, Cmd.ACK, struct.pack(">H", p.seq), seq=p.seq))
        except OSError:
            pass


CHILD = """
import logging, os, sys, threading, time
sys.path.insert(0, {app!r})
start = time.monotonic()
class To(logging.Handler):
    def emit(self, r): print(f"{{time.monotonic() - start:.2f}} {{r.getMessage()}}", flush=True)
logging.basicConfig(level=logging.INFO, handlers=[To()])
from PyQt6.QtCore import QCoreApplication, QTimer
from comms import bridge as B, mount_manager as MM, rounds
app = QCoreApplication([])
bridge = B.Bridge()
mm = MM.MountManager(bridge)
{what}
bridge.again = {port}
bridge.connect_tcp("127.0.0.1", {port})
QTimer.singleShot({ms}, app.quit)
app.exec()
os._exit(0)
"""
READS = """
held = []
def hold(pkt):
    if not held and time.monotonic() - start > {at}:
        held.append(1); print("0 held", flush=True); time.sleep(5)
bridge.on_packet(hold)
"""


class Scene:
    def __init__(self, what="", ms=11000):
        self.hub, self.lines = Hub(), []
        env = os.environ | {"HOME": str(HOME), "USERPROFILE": str(HOME)}
        self.p = subprocess.Popen([sys.executable, "-c", CHILD.format(app=str(APP), what=what, port=self.hub.port, ms=ms)],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for l in self.p.stdout: self.lines.append(l.rstrip())

    def wait_for(self, text, seconds=30):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if any(text in l for l in self.lines): return
            time.sleep(0.02)
        raise AssertionError(f"never came: {text!r}\n" + "\n".join(self.lines[-20:]))

    def over(self):
        assert self.p.wait(40) == 0, "\n".join(self.lines[-20:])
        time.sleep(0.1)
        return self

    def said(self, *words):
        return [l for l in self.lines if any(w in l for w in words)]

    def seconds(self, text):
        """How long it says that something stood still."""
        return [float(m[1]) for m in (re.search(r"for (\d+\.\d) s\.  That was this computer", l) for l in self.said(text)) if m]


def for_real():
    print("\n4. for real, five seconds long:")
    scenes = {
        "window": Scene("QTimer.singleShot(3000, lambda: (print('0 held', flush=True), time.sleep(5)))"),
        "reads": Scene(READS.format(at=3)),
        "for long": Scene("rounds.Rounds.EXCUSES_S = 2.0\n" + READS.format(at=3)),
        "went away": Scene("QTimer.singleShot(3000, lambda: (print('0 held', flush=True), time.sleep(5)))", ms=14000),
        "cut off": Scene(),
        "closed": Scene("QTimer.singleShot(3000, bridge.disconnect)\n"
                        "QTimer.singleShot(6000, lambda: bridge.connect_tcp('127.0.0.1', bridge.again))")}
    if os.name == "posix":
        scenes["all of it"] = Scene()
    for name, s in scenes.items():
        s.wait_for("PRESENCE cam1 ACTIVE")
    time.sleep(1.5)
    if "all of it" in scenes:
        p = scenes["all of it"].p
        p.send_signal(signal.SIGSTOP)
        threading.Timer(5.0, p.send_signal, [signal.SIGCONT]).start()
    scenes["cut off"].hub.open[0].shutdown(socket.SHUT_RDWR)
    scenes["went away"].wait_for("0 held")
    scenes["went away"].hub.mount_on = False
    for s in scenes.values(): s.over()

    for name, what in (("window", "the window stood still"), ("reads", "nothing was read from the hub"),
                       ("all of it", "PC APP")):
        if name not in scenes:
            continue
        s = scenes[name]
        assert not s.said("GREYED"), f"{name}: " + "\n".join(s.said("PRESENCE", "PC APP"))
        long = [t for t in s.seconds(what) if t > 4.5]
        assert long and max(long) < 8, f"{name}: not a word about it: " + "\n".join(s.said("PC APP", "PRESENCE"))
        assert s.hub.links == 1 and not s.said("wedged"), f"{name}: it went for the hub: " + "\n".join(s.said("wedged"))
    for name in "cut off", "closed":
        s = scenes[name]
        assert s.hub.links == 2, f"{name}: it never was, or never came back: {s.hub.links}\n" + "\n".join(s.lines[-20:])
        assert not s.said("PC APP"), f"{name}: no link for a while counts as a standstill: " + "\n".join(s.said("PC APP"))
    print("   no link for a while is no standstill                            OK")
    print("   only the window, only the reading" + (", all of it" if "all of it" in scenes else "") +
          ": the mount stays, and the log says why")
    s = scenes["for long"]
    assert len(s.said("cam1 GREYED")) == 1 and len(s.said("cam1 ACTIVE")) == 2, "\n".join(s.said("PRESENCE", "PC APP"))
    print("   the reading for longer than is excused: greyed, and back again  OK")
    s = scenes["went away"]
    grey, stood = s.said("cam1 GREYED"), s.said("the window stood still")
    assert len(grey) == 1 and stood, "\n".join(s.said("PRESENCE", "PC APP"))
    later = float(grey[0].split()[0]) - float(stood[0].split()[0])
    assert 1.5 < later < 6, f"greyed {later:.1f} s after the standstill"
    print(f"   one that went away meanwhile: greyed {later:.1f} s after it            OK")


if len(sys.argv) > 1:                                               # one part, by its number
    [by_hand, greying, stuck_hub, for_real][int(sys.argv[1]) - 1]()
else:
    for part in by_hand, greying, stuck_hub, for_real:
        part()
print("\nALL CHECKS PASSED")
