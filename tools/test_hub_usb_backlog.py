"""What the hub kept for its USB port while no app was reading it is not news.

2026-12-22 to 24, the PC app on the bench hub's USB port: five starts logged
"NODE REBOOTED (while we were not watching) — hub uptime 0.90h, expected ~1.11h"
or the like.  The hub had not rebooted.  While nobody reads its port it keeps
the first 8 KB and drops the rest, so an app that starts is first told what the
hub said just after the last app closed: its uptime of then, a mount that may be
off by now, the camera's old settings.  And its report on the time before the app
was there read "77% of frames dropped — something IS reading the port and not
keeping up".

The first cure let it all through again at the first start on the bench
(2026-12-24 18:24:15): it had looked for 0.3 s and seen nothing.  The clock could end
it between two looks at the port, for which another thread that keeps Python to itself
for a moment is enough.  Now it goes by what a read brings, and the log says how long
the first byte took.

  1. _SerialTransport.read_waiting(): all that waits, however it comes, however busy
     the app is, and no endless wait;
  2. the start of 2026-12-22 20:22:07 through the real Bridge and MountManager,
     without the fix (the false lines) and with it (none, and only live messages);
  3. a hub that did restart is still reported, and what it printed is logged;
  4. nothing is lost where the old messages end and the live ones begin;
  5. a reconnect and the network link: every message is live, as before.  An app that
     was started before the hub skips them too, and its log stays short meanwhile;
  6. frames that are dropped while the app reads are still reported;
  7. the numbers agree with the hub's sketch.

Run directly, or via tools/run_tests.sh.
"""
import os, sys, json, pathlib, logging, re, socket, struct, tempfile, threading, types
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

import background_writer
import serial
from comms import bridge as B
from comms.protocol import Cmd, build_packet

# ---- a clock that only this test moves, no threads, and the hub's port ---------------
clock = [0.0]
WALL0 = 1.79e9


busy = []                                # (from when, how long) another thread keeps Python


def tick(s):
    clock[0] += s
    while busy and clock[0] >= busy[0][0]:
        clock[0] += busy.pop(0)[1]


class NoThread:                          # the test runs the receive loop itself
    def __init__(self, *a, **k): pass
    def start(self): pass
    def is_alive(self): return True


B.time = types.SimpleNamespace(monotonic=lambda: clock[0], sleep=tick,
                               time=lambda: WALL0 + clock[0])
B.threading = types.SimpleNamespace(**{**vars(threading), "Thread": NoThread})
TMP = pathlib.Path(tempfile.mkdtemp())
STATE = TMP / "node_state.json"


class Port:
    """The hub's USB port as pyserial shows it.  `plan` is what arrives, as
    (seconds after opening, bytes); it dies after `dies` seconds.  Its count of what
    waits is right (`count` "right"), or 0 until something has been read ("late"),
    or 0 for good ("never")."""
    def __init__(self, plan, dies=None, count="right"):
        self.plan, self.dies, self.here, self.count = list(plan), dies, b"", count
        self.opened, self.is_open, self.at_end = clock[0], True, lambda: None
        self.timeout = None

    def _arrive(self):
        t = clock[0] - self.opened
        if self.dies is not None and t >= self.dies:
            tick(0.001)
            raise serial.SerialException("device disconnected")
        while self.plan and self.plan[0][0] <= t + 1e-9:
            self.here += self.plan.pop(0)[1]
        if not self.plan and not self.here:
            self.at_end()

    @property
    def in_waiting(self):
        self._arrive()
        return len(self.here) if self.count == "right" else 0

    def read(self, n=1):                 # all n, or what has come in the timeout
        if self.count == "late":
            self.count = "right"
        end = clock[0] + self.timeout
        self._arrive()
        while len(self.here) < n and clock[0] < end:
            tick(0.001)
            self._arrive()
        out, self.here = self.here[:n], self.here[n:]
        return out

    def close(self):
        self.is_open = False


def usb(kept, first=0.001, live=()):
    """The hub's port once it is opened: `kept` from `first` on, a USB packet of
    64 bytes each millisecond, then each (time, frame) of `live` behind it."""
    plan, t = [], first
    for i in range(0, len(kept), 64):
        plan.append((t, kept[i:i + 64])); t += 0.001
    for at, frame in live:
        t = max(t, at)
        plan.append((t, frame))
    return plan


seq = [0]


def frame(mid, cmd, payload=b""):
    seq[0] += 1
    return build_packet(mid, cmd, payload, seq=seq[0])


HUB, USB_RESET = 0xFE, 11
IDLE = struct.pack(">BBBBHHBB", 0, 0xB8, 2, 2, 0, 0, 0xFF, 0xFF)      # a mount's STATUS


def health(uptime_s, reset=USB_RESET):
    return frame(HUB, Cmd.HEALTH, struct.pack(">BBIIIHHbBI", 0, reset, int(uptime_s), 188000,
                                              186000, 1, 0, 0, 0, 0))


def loop_report(dropped):                # HUB_EVENT kind 9
    return frame(HUB, Cmd.HUB_EVENT, struct.pack(">BBHHHB", 9, 8, 0, 1, 11363, dropped))


def talk(t0, t1, up0, mounts=(1,), rate=16.0, report=None):
    """(time, bytes) of a hub's traffic: `rate` frames a second from the mounts, its
    own health every 10 s from the 2nd second on, the loop reports of `report`."""
    out, n = [], 0
    while t0 + n / rate < t1:
        out.append((t0 + n / rate, frame(mounts[n % len(mounts)], Cmd.STATUS, IDLE))); n += 1
    out += [(t, health(up0 + t)) for t in
            (t0 + 2 + 10 * i for i in range(int((t1 - t0 + 7.99) // 10)))]
    out += [(t, loop_report(d)) for t, d in (report or {}).items()]
    return sorted(out, key=lambda x: x[0])


def ids(traffic):
    return [struct.unpack(">H", f[4:6])[0] for _, f in traffic]


def keeps(traffic, room=8192):
    """What the hub's buffer holds of it: whole frames, the first that fit."""
    kept = b""
    for _, f in traffic:
        if len(kept) + len(f) <= room:
            kept += f
    return kept


class Log(logging.Handler):
    def __init__(self):
        super().__init__(); self.got = []
    def emit(self, r):
        self.got.append((clock[0], r.getMessage()))
    def timed(self, *starts):
        g, self.got = self.got, []
        return [(t, l) for t, l in g if l.startswith(starts or "")]
    def take(self, *starts):
        return [l for _, l in self.timed(*starts)]


log = Log()
logging.getLogger("comms").addHandler(log)
logging.getLogger("comms").setLevel(logging.INFO)
logging.getLogger("comms").propagate = False


class Rig(B.Bridge):
    _node_state_path = staticmethod(lambda: STATE)       # never the real file


def start(*ports, state=None, attach=lambda b: None):
    """The app starts: connect(), then the receive loop until the last port has
    nothing more to say.  A port that is not there is the reason, as text.
    -> the sequence numbers it was handed."""
    background_writer.finish(60)                         # what the last one still had to save
    STATE.unlink(missing_ok=True)
    if state:
        STATE.write_text(json.dumps(state))
    todo, timeouts = list(ports), set()
    b = Rig()

    def opens(port, baudrate, timeout):
        timeouts.add(timeout)
        p = todo.pop(0)
        if isinstance(p, str):
            raise serial.SerialException(p)
        p.opened, p.timeout = clock[0], timeout
        if not todo:
            p.at_end = lambda: setattr(b, "_running", False)
        return p
    B.serial = types.SimpleNamespace(Serial=opens, SerialException=serial.SerialException)
    got = []
    b.on_packet(lambda pkt: got.append(pkt.seq))
    keep = attach(b)                                     # noqa: F841 (kept alive)
    log.take()
    usable, aside = [], b._set_aside
    b._set_aside = lambda transport, reader: (usable.append(b.connected), aside(transport, reader),
                                              usable.append(b.connected))
    assert b.connect("/dev/hub") is isinstance(ports[0], Port) is b.connected
    b._rx_loop()
    # Or the reply to a command sent meanwhile would be skipped with the rest.
    assert usable == [False, False], f"read off {len(usable) // 2} times, connected meanwhile: {usable}"
    assert timeouts == {B.Bridge.USB_READ_TIMEOUT}, f"the port was opened with timeouts {timeouts}"
    return got


# ---- 1. reading off what waits ----------------------------------------------------------
print("1. what waits in the hub when the port is opened:")


def read_off(plan, busy_at=None, busy_for=0.0, **kw):
    """-> what read_waiting() took, how long it needed, how long the first byte took,
    and the transport.  Another thread keeps Python `busy_at` s after the opening."""
    port = Port(plan, **kw)
    B.serial = types.SimpleNamespace(Serial=lambda *a, timeout, **k: (
        setattr(port, "timeout", timeout), port)[1], SerialException=serial.SerialException)
    t = B._SerialTransport("/dev/hub", B.Bridge.USB_READ_TIMEOUT)
    port.opened = t0 = clock[0]
    busy[:] = [] if busy_at is None else [(t0 + busy_at, busy_for)]
    old, first = t.read_waiting()
    busy.clear()
    return old, clock[0] - t0, first, t


FULL = bytes(range(256)) * 32
assert len(FULL) == 8192
HOLDS = B._SerialTransport.HUB_HOLDS

got, took, _, _ = read_off([])
assert got == b"" and 1.15 < took < 1.3, f"nothing waits: {len(got)} bytes after {took:.3f} s"
print("   nothing at all: goes on after 1.2 s                         OK")
got, took, first, _ = read_off(usb(FULL))
assert got == FULL and took < 0.2, f"a full buffer: {len(got)} bytes after {took:.3f} s"
assert first < 0.010, f"the first byte came after 1 ms: {1000 * first:.0f} ms is said"
print("   a full buffer: all of it, in %3.0f ms                        OK" % (1000 * took))
for late in (0.262, 0.307, 0.900):
    got, took, first, _ = read_off(usb(FULL, first=late))
    assert got == FULL, f"the first byte after {late} s: {len(got)} of 8192 bytes were taken"
    assert -0.001 < first - late < 0.010, f"the first byte after {late} s: {first:.3f} s is said"
print("   the first byte after 262, 307 or 900 ms: still all          OK")
for ms in (80, 350):
    for at in range(0, 200):
        got, took, _, _ = read_off(usb(FULL), busy_at=at / 1000, busy_for=ms / 1000)
        assert got == FULL, (f"the app is busy for {ms} ms, {at} ms after the opening: "
                             f"{len(got)} of 8192 bytes were taken")
print("   the app busy for 80 or 350 ms, whenever that is: still all  OK")
for count in ("late", "never"):
    got, took, _, _ = read_off(usb(FULL), count=count)
    assert got == FULL, f"the port's count of what waits is {count} right: {len(got)} bytes taken"
print("   the port does not say how much waits: still all             OK")
half = [(t + (0.027 if i >= 64 else 0), d) for i, (t, d) in enumerate(usb(FULL))]
got, took, _, _ = read_off(half)
assert got == FULL, f"a pause of 27 ms halfway: {len(got)} of 8192 bytes were taken"
print("   a pause of 27 ms halfway: still all                         OK")
got, took, _, _ = read_off([(0.012 * i, b"x" * 40) for i in range(1, 2000)])
assert took < 1.1, f"with five mounts talking it went on for {took:.1f} s"
print("   five mounts talking, never a pause of 50 ms: %.1f s at most  OK" % took)
got, took, _, _ = read_off(usb(FULL * 4))
assert len(got) == HOLDS, f"{len(got)} bytes were taken, the hub can hold {HOLDS}"
print("   more than the hub can hold: that is live, and is left       OK")
try:
    got, took, _, t = read_off(usb(FULL), dies=0.050)
except serial.SerialException as e:
    raise AssertionError(f"a port that goes while it is read stops the app's start: {e}")
assert 0 < len(got) < 8192 and not t.alive, "a port that goes while it is read"
got, took, _, t = read_off(usb(FULL, first=0.5), dies=0.010)
assert got == b"" and not t.alive and took < 0.1, \
    f"a port that goes before its first byte: it went on for {took:.2f} s"
print("   the port goes while it is read: no error, and it is noticed OK")

# ---- 2. the start of 2026-12-22 20:22:07 --------------------------------------------------
print("\n2. the start of 2026-12-22 20:22:07, through the real Bridge:")
# The hub had been up 0.90 h when the app closed, and the app started 760 s later.
# cam2 was on then and is off now.  77% of the frames of the 30 s before the
# hub's next loop report were dropped, nearly all of them before the app was there.
UP_THEN, AWAY = 3240, 760
state = {"hub": {"uptime_s": UP_THEN, "reset": USB_RESET, "at": 0.0}}
manager = lambda b: None
try:
    from PyQt6.QtCore import QCoreApplication
    from comms import mount_manager as MM
    app = QCoreApplication.instance() or QCoreApplication([])
    MM.time = types.SimpleNamespace(monotonic=lambda: clock[0], time=lambda: WALL0 + clock[0])
    manager = lambda b: MM.MountManager(b)
except ImportError:
    print("   (PyQt6 not installed: without the mount manager)")


def that_start():
    kept = b"ESP-NOW peer 1 refreshed\n" + keeps(talk(0.0, 60.0, UP_THEN, mounts=(1, 2)))
    assert 8100 < len(kept) < 8300, len(kept)
    last_old = seq[0]
    live = talk(0.03, 40.0, UP_THEN + AWAY, report={3.1: 77, 33.1: 0})
    state["hub"]["at"] = WALL0 + clock[0] - AWAY
    got = start(Port(usb(kept, 0.262, live)), state=state, attach=manager)
    return got, last_old, live


SAID = ("NODE REBOOTED", "NODE UPTIME", "HUB USB", "HUB SERIAL", "PRESENCE", "HUB SILENT")
with_manager = manager(Rig()) is not None
fix = B.Bridge._set_aside, B.Bridge.HUB_LOOP_REPORT_S       # and without it, first:
B.Bridge._set_aside, B.Bridge.HUB_LOOP_REPORT_S = lambda self, transport, reader: None, 0.0
got, last_old, _ = that_start()
lines = log.take(*SAID)
for false in ["NODE REBOOTED (while we were not watching) — hub uptime 0.90h, expected ~1.11h | "
              "reset reason: USB", "HUB USB serial: 77% of frames dropped"] + \
             ["PRESENCE cam2 ACTIVE"] * with_manager:
    assert any(l.startswith(false) for l in lines), \
        f"without the fix this start no longer shows the fault: no {false!r} in {lines}"
assert min(got) <= last_old
print("   without the fix, as logged that evening: NODE REBOOTED, uptime")
print("   0.90h, expected ~1.11h; 77% dropped; and cam2, which is off,")
print("   shown as active")

B.Bridge._set_aside, B.Bridge.HUB_LOOP_REPORT_S = fix
got, last_old, live = that_start()
lines = log.take(*SAID)
assert not [l for l in lines if "REBOOTED" in l], lines
assert min(got) > last_old, "%d old messages were handed on as news" % sum(s <= last_old for s in got)
print("   with it: no NODE REBOOTED, and no old message is handed on     OK")
assert not [l for l in lines if "cam2" in l], lines
if with_manager:
    assert len([l for l in lines if l.startswith("PRESENCE cam1 ACTIVE")]) == 1, lines
print("   cam2, off since, is not shown; cam1, which is on, is           OK")
assert got == [s for s in ids(live) if s >= got[0]], "live messages were lost, or out of order"
since = live[ids(live).index(got[0])][0]
assert since < 0.5, f"the first message handed on was sent {since:.2f} s after the start"
print("   every message from %.2f s after the start on is handed on       OK" % since)
skip = [re.fullmatch(r"HUB USB: skipped (\d+) message\(s\) from before the app connected "
                     r"\((\d+) bytes in (\d+) ms, the first after (\d+) ms\)", l)
        for l in lines if "skipped" in l]
assert len(skip) == 1 and skip[0], lines
n, size, ms, first = map(int, skip[0].groups())
assert n > 200 and 8100 < size < 8400 and 300 < ms < 600 and 261 < first < 265, skip[0].group(0)
print("   one line says so: %s" % skip[0].group(0))
assert "HUB SERIAL (earlier): ESP-NOW peer 1 refreshed" in lines, lines
print("   what the hub printed is logged, as earlier                     OK")
assert [l for l in lines if l.startswith("HUB USB serial")] == \
    ["HUB USB serial: being read cleanly, no frames dropped"], lines
print("   77% dropped before the app was there: not said.  The next")
print("   report, 30 s on: read cleanly                                  OK")

# A hub that has nothing to say yet: one line for that too, so the log always tells
# which of the two it was.
start(Port([(1.5, frame(1, Cmd.STATUS, IDLE))]))
lines = log.take("HUB USB")
assert lines == ["HUB USB: the hub had nothing waiting, and said nothing in 1.2 s"], lines
print("   a hub that says nothing for that long: a line says that        OK")

# ---- 3. a hub that did restart ---------------------------------------------------------------
print("\n3. the hub was flashed while the app was closed:")
printed = ["=== PTS Camera Mount Hub (ESP32-S3-ETH) ==="] + \
          ["[CRASH] line %02d of a long account of what went wrong" % i for i in range(90)]
boot = ("\n" + "\n".join(printed) + "\n").encode()
assert len(boot) > 4096                  # more than the reader keeps at a time
boot += keeps(talk(0.0, 27.0, 1), room=8192 - len(boot))
state = {"hub": {"uptime_s": 167100, "reset": USB_RESET, "at": WALL0 + clock[0] - 760}}
start(Port(usb(boot, 0.001, talk(0.02, 25.0, 28))), state=state)
lines = log.take("NODE REBOOTED", "HUB SERIAL")
assert lines == ["HUB SERIAL (earlier): " + l for l in printed] + [
    "NODE REBOOTED (while we were not watching) — hub uptime 0.01h, expected ~46.63h | "
    "reset reason: USB"], lines
print("   NODE REBOOTED, once, and all of its start-up text is logged    OK")

# ---- 4. where the old ends and the live begins --------------------------------------------------
print("\n4. where the old messages end:")
for mounts, rate, what in (((1,), 16.0, "one mount"), ((1, 2, 3, 4, 5), 80.0, "five mounts, never a pause")):
    kept = keeps(talk(0.0, 60.0, 5000, mounts, rate))
    live = talk(0.005, 8.0, 6000, mounts, rate)
    sent = ids(live)
    got = start(Port(usb(kept, 0.001, live)))
    assert got and got == [s for s in sent if s >= got[0]], \
        f"{what}: messages were lost or damaged after the first that was handed on"
    late = live[sent.index(got[0])][0]
    assert late < 1.1, f"{what}: the first message handed on was sent {late:.2f} s after the start"
    print("   %-27s live from %.2f s on, none lost after it   OK" % (what + ":", late))
# Cut in the middle of a message: the hub's buffer is as full as it gets, and
# the read ends in the middle of a live one.
B._SerialTransport.HUB_HOLDS, was = 1000, B._SerialTransport.HUB_HOLDS
log.take()
one = [(0.001 * i, frame(1, Cmd.STATUS, IDLE)) for i in range(1, 300)]
sent = ids(one)
assert 1000 % len(one[0][1]) != 0
got = start(Port(one))
skipped = int(re.search(r"skipped (\d+)", log.take("HUB USB: skipped")[0]).group(1))
B._SerialTransport.HUB_HOLDS = was
assert skipped == 1000 // len(one[0][1]) and got == sent[skipped:], \
    f"{skipped} skipped, {len(got)} handed on, {len(sent)} sent"
print("   a message cut in two there: the other half completes it       OK")

# ---- 5. reconnects and the network ---------------------------------------------------------------
print("\n5. where everything is live:")
# The hub restarts while the app runs: the port goes and comes back, with the
# first seconds of the hub's new life waiting in it.
first_life = Port(usb(b"", 0.001, talk(0.4, 60.0, 9000)), dies=5.0)
fresh = [frame(1, Cmd.STATUS, IDLE) for _ in range(40)]
new = ids((0, f) for f in fresh)
got = start(first_life, "no such port", "no such port",
            Port(usb(b"\n=== PTS Camera Mount Hub (XIAO) ===\n" + b"".join(fresh))))
lines = log.take("HUB SERIAL", "HUB USB: skipped", "Transport lost", "No hub", "Auto-reconnect",
                 "Still no hub", "The hub is there")
assert got[-40:] == new, "messages of the hub's first seconds were skipped at a reconnect"
assert lines[-5:] == ["Transport lost — reconnecting in 1.0s", "Auto-reconnect failed: no such port",
                      "Auto-reconnect successful", "The hub is there after 0:00:03, at attempt 3",
                      "HUB SERIAL: === PTS Camera Mount Hub (XIAO) ==="], lines
print("   a reconnect after the hub restarted: nothing is skipped        OK")

# The app is started first.  25 minutes later the hub is there, or whatever had taken
# its port lets go of it, and what waits in it may be as old as at any other start.
kept = keeps(talk(0.0, 60.0, 5000))
live = talk(0.03, 8.0, 6000)
sent = ids(live)
got = start(*["no such port"] * 700, *["busy"] * 100, *["no such port"] * 700, Port(usb(kept, 0.001, live)))
lines = log.take("HUB USB: skipped", "Connect", "Transport lost", "No hub", "Auto-reconnect",
                 "Still no hub", "The hub is there")
assert got and got == [s for s in sent if s >= got[0]], "old messages, at the first connection of all"
skip = lines.pop(-3)
assert lines == [
    "Connect failed (/dev/hub): no such port", "No hub yet — trying again every 1.0s",
    "Auto-reconnect failed: no such port",
    "Still no hub after 0:10:01: 601 attempts, the last: no such port",
    "Auto-reconnect failed: busy",
    "Still no hub after 0:21:40: 1300 attempts, the last: no such port",
    "Auto-reconnect successful", "The hub is there after 0:25:00, at attempt 1500"], lines
assert skip.startswith("HUB USB: skipped "), skip
print("   started before the hub: at the first connection of all the old")
print("   is skipped, and 1500 attempts before it are five lines in the log  OK")


class Sock:                              # the hub over the network
    def __init__(self, plan):
        self.port = Port(plan)
    def getsockname(self): return ("192.168.4.2", 5000)
    def recv(self, n):
        data = self.port.read(1)
        if not data:
            raise socket.timeout()
        more = self.port.in_waiting
        return data + (self.port.read(min(n - 1, more)) if more else b"")
    def close(self): pass


b = Rig()
got = []
b.on_packet(lambda pkt: got.append(pkt.seq))
live = talk(0.001, 6.0, 5000, report={3.1: 100})
sent = ids(live)
b._reconnect_params = {"type": "tcp", "host": "hub", "port": 7777}
link = Sock(usb(b"", 0.001, live))
link.port.timeout = B.Bridge.READ_TIMEOUT
link.port.at_end = lambda: setattr(b, "_running", False)
log.take()
b._start(B._TcpTransport(link))
assert clock[0] - link.port.opened < 0.001, "the network link was made to wait"
b._rx_loop()
lines = log.take("HUB USB")
assert got == sent, f"{len(sent) - len(got)} messages were skipped on the network link"
assert len(lines) == 1 and "nothing is reading it, frames dropped (at startup)" in lines[0], lines
print("   the network link: nothing is skipped, no wait, and its USB")
print("   port that nobody reads is reported at once, as before          OK")

# ---- 6. frames dropped while the app reads ----------------------------------------------------------
print("\n6. frames dropped while the app is reading:")
for reports, want in (({29.9: 40, 59.9: 40}, [(59.9, "40% of frames dropped")]),
                      ({12.0: 100, 42.0: 100}, [(42.0, "nothing is reading it")]),
                      ({12.0: 0, 42.0: 5, 72.0: 0}, [(12.0, "being read cleanly"),
                                                     (42.0, "5% of frames dropped"),
                                                     (72.0, "being read cleanly")])):
    port = Port(usb(b"", 0.001, talk(0.02, 75.0, 5000, report=reports)))
    start(port)
    lines = [(round(t - port.opened, 1), l) for t, l in log.timed("HUB USB serial")]
    assert [t for t, _ in lines] == [t for t, _ in want] and all(
        l.startswith("HUB USB serial: " + w) for (_, l), (_, w) in zip(lines, want)), (reports, lines)
print("   said from the first report that is about the app's own time    OK")

# ---- 7. against the hub's sketch ---------------------------------------------------------------------
print("\n7. the numbers in the hub's sketch:")
ino = (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text()
buf = int(re.search(r"^#define SERIAL_TX_BUF\s+(\d+)", ino, re.M).group(1))
every = int(re.search(r"^#define LOOP_REPORT_MS\s+(\d+)UL", ino, re.M).group(1)) / 1000
assert HOLDS == buf + 128, \
    f"the hub keeps {buf} bytes and two USB packets; the app takes up to {HOLDS} as old"
assert every < B.Bridge.HUB_LOOP_REPORT_S <= every + 2, \
    f"the hub reports on its port every {every:.0f} s, the app counts on {B.Bridge.HUB_LOOP_REPORT_S:.0f}"
print("   it keeps %d bytes and reports every %d s: the app counts on that  OK" % (buf, every))

print("\nALL CHECKS PASSED")
