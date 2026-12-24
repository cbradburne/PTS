"""OK in Settings makes a new link to the hub, and the old one goes completely.

2026-12-24, found while changing Bridge._start(): OK in Settings connects if the
link is down.  Pressed just as a lost hub came back, it connected, and from then
on the app never reconnected by itself again: _start() stopped the old link the
way the operator would, which clears what to reconnect with.  And the threads of
the old link did not end.  They went by one flag, and the new link had set that
again before they looked.  So each change of the connection left three threads
more; after three changes one restart of the hub made the app connect four times
and ask the mounts for their state 16 times.

With real threads and a stand-in hub on 127.0.0.1:

  1. OK just as the lost hub comes back: connected once, one thread of each kind,
     and the next time the hub goes and comes back the app reconnects by itself;
  2. the connection changed three times while connected: the same, and one
     connection and one round of asking after the hub restarts;
  3. OK, or an end, while the old link is in the middle of connecting: what comes
     of that attempt is closed;
  4. OK with a new address while no hub is there: the app goes on trying, at the
     new address, and an attempt that was on its way to the old one is closed;
  5. what is left of the old link does no harm to the new one: a write that hangs
     (the E-STOP must not wait for it, and moves pressed meanwhile must not go out
     late), a message that comes late, commands that were never answered;
  6. on USB the old port is closed before the new one is read off;
  7. a write that fails ends in a reconnect, whatever the error;
  8. a thread that dies is still reported, one that ends on purpose is not.

Run directly, or via tools/run_tests.sh.
"""
import logging, os, pathlib, socket, struct, sys, tempfile, threading, time, types
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from comms import bridge as B
from comms.protocol import Cmd, build_packet

NOWHERE = pathlib.Path(tempfile.mkdtemp()) / "none" / "node_state.json"
B.Bridge._node_state_path = staticmethod(lambda: NOWHERE)        # never the real file
B.Bridge.RECONNECT_DELAY = 0.4
B.Bridge.MONITOR_TICK_S = 0.05
HOST = "127.0.0.1"


class Log(logging.Handler):
    def __init__(self):
        super().__init__(); self.got = []
    def emit(self, r):
        self.got.append(r.getMessage())


log = Log()
logging.getLogger("comms").addHandler(log)
logging.getLogger("comms").setLevel(logging.INFO)
logging.getLogger("comms").propagate = False


class Hub:
    """Says something to every client 50 times a second."""
    def __init__(self, port=0):
        self.door = socket.socket()
        self.door.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        for left in range(300, -1, -1):  # the one before may still be closing
            try:
                self.door.bind((HOST, port)); break
            except OSError:
                if not left: raise
                time.sleep(0.01)
        self.door.listen(9)
        self.port = self.door.getsockname()[1]
        self.on, self.accepted, self.clients = True, 0, []
        threading.Thread(target=self._open, daemon=True).start()

    def _open(self):
        while self.on:
            try:
                c, _ = self.door.accept()
            except OSError:
                return
            self.accepted += 1; self.clients.append(c)
            threading.Thread(target=self._talk, args=(c,), daemon=True).start()

    def _talk(self, c):
        try:
            while self.on:
                c.sendall(build_packet(0xFE, Cmd.HUB_DIAG, struct.pack(">IIB", 1, 1, 1)))
                time.sleep(0.02)
        except OSError:
            pass
        finally:
            self.clients.remove(c); c.close()

    def off(self):
        self.on = False
        self.door.close()
        for c in list(self.clients):
            try: c.shutdown(socket.SHUT_RDWR)
            except OSError: pass


def until(what, secs=8.0):
    end = time.monotonic() + secs
    while not what() and time.monotonic() < end:
        time.sleep(0.005)
    return what()


def threads():
    names = [t.name for t in threading.enumerate() if t.is_alive()]
    return [names.count("bridge-" + k) for k in ("rx", "tx", "mon")]


def hears(b):
    """Do messages arrive now?"""
    n = b._rx_pkt_count
    return until(lambda: b._rx_pkt_count > n + 3, 4.0)


def over(b):
    b.disconnect()
    assert until(lambda: threads() == [0, 0, 0]), \
        f"threads (rx, tx, monitor) left after disconnect(): {threads()}"


# ---- 1. OK in Settings as the lost hub comes back ----------------------------------------
print("1. OK in Settings just as a lost hub comes back:")
hub = Hub(); port = hub.port
b = B.Bridge()
assert b.connect_tcp(HOST, port) and hears(b) and threads() == [1, 1, 1]
b.RECONNECT_DELAY = 1.5                  # time enough to press OK, on a slow machine too
hub.off()
assert until(lambda: any("Transport lost" in l for l in log.got)), \
    "the hub is gone, and the app does not try to reconnect"
assert not b.connected
hub = Hub(port)                          # back, while the app sleeps before its next attempt
assert b.connect_tcp(HOST, port) and b.connected       # OK in Settings
del b.RECONNECT_DELAY
time.sleep(1.5 + 0.2)                    # the old link's thread has woken up
assert until(lambda: threads() == [1, 1, 1], 2.0), \
    f"threads (rx, tx, monitor) after OK in Settings: {threads()}"
assert hub.accepted == 1, f"the app connected {hub.accepted} times"
assert b.connected and hears(b)
print("   connected, once, with one thread of each kind                  OK")
for n in (1, 2):
    hub.off(); assert until(lambda: not b.connected)
    hub = Hub(port)
    assert until(lambda: b.connected), \
        f"the hub went and came back (time {n}): the app did not reconnect by itself"
    assert hears(b)
print("   the hub goes and comes back, twice: reconnected by itself      OK")
over(b); hub.off()

# ---- 2. the connection changed while connected ----------------------------------------------
print("\n2. the connection changed three times while connected:")
hub = Hub(); port = hub.port
b = B.Bridge(); asked = []
class Window:
    def reconnected(self): asked.append(1)
window = Window()
assert b.connect_tcp(HOST, port); b.on_reconnect(window.reconnected)
for _ in range(3):                       # as MainWindow._connect_bridge() does it
    b.disconnect()
    assert b.connect_tcp(HOST, port); b.on_reconnect(window.reconnected)
assert until(lambda: threads() == [1, 1, 1], 2.0), \
    f"threads (rx, tx, monitor) after three changes: {threads()}"
hub.off(); assert until(lambda: not b.connected)
hub = Hub(port); assert until(lambda: b.connected) and hears(b)
time.sleep(B.Bridge.RECONNECT_DELAY + 0.2)
assert (hub.accepted, len(asked), threads()) == (1, 1, [1, 1, 1]), \
    f"after a restart of the hub: connected {hub.accepted} times, asked {len(asked)} times, {threads()}"
print("   one thread of each kind; after the hub restarts one connection,")
print("   and the mounts are asked for their state once                  OK")
over(b); hub.off()

# ---- 3. the old link is in the middle of connecting ----------------------------------------------
print("\n3. while the old link is in the middle of connecting:")
trying, go = threading.Event(), threading.Event()
meanwhile = []


class Slow(socket.socket):               # the app's own attempts wait for `go`
    def connect(self, where):
        if threading.current_thread().name == "bridge-rx":
            trying.set(); go.wait(10)
        else:
            for f in meanwhile:          # OK in Settings takes a while to get there
                f()
        super().connect(where)


for end, what in ((False, "OK in Settings"), (True, "an end")):
    hub = Hub(); port = hub.port
    b = B.Bridge(); assert b.connect_tcp(HOST, port)
    trying.clear(); go.clear()
    B.socket = types.SimpleNamespace(**{**vars(socket), "socket": Slow})
    hub.off(); assert trying.wait(8)
    hub = Hub(port)
    if end:
        b.disconnect()
    else:
        assert b.connect_tcp(HOST, port)
        live = b._transport
    go.set()                             # the attempt gets through only now
    assert until(lambda: hub.accepted == 2 - end)
    assert until(lambda: len(hub.clients) == 1 - end, 3.0), \
        f"{what}: the hub is left with {len(hub.clients)} connections"
    B.socket = socket
    if end:
        assert not b.connected and b._transport is None, "it connected after disconnect()"
    else:
        assert b._transport is live and b.connected and hears(b), \
            "the late attempt took the new link's place"
    print("   %-15s that attempt's connection is closed            OK" % (what + ":"))
    over(b); hub.off()

# ---- 4. OK in Settings with a new address, and no hub there yet ----------------------------------------
print("\n4. OK in Settings with a new address, and no hub there yet:")
hub, other = Hub(), Hub()
port, new = hub.port, other.port; other.off(); time.sleep(0.05)
b = B.Bridge(); assert b.connect_tcp(HOST, port)
trying.clear(); go.clear()
B.socket = types.SimpleNamespace(**{**vars(socket), "socket": Slow})
hub.off(); assert trying.wait(8)         # on its way to the old address ...
hub = Hub(port)


went = []


def gets_there():                        # ... and gets there, with OK still on its way
    go.set()
    went.append(until(lambda: hub.accepted == 1) and until(lambda: not hub.clients, 3.0) and not b.connected)


meanwhile.append(gets_there)
assert b.connect_tcp(HOST, new) is False and not b.connected
meanwhile.clear()
B.socket = socket
assert went == [True], "the app is connected to the address that was replaced"
print("   an attempt on its way to the old address: closed               OK")
other = Hub(new)
assert until(lambda: b.connected) and hears(b) and (other.accepted, hub.accepted) == (1, 1), \
    "the app gave up, or went on with the old address"
print("   it goes on trying, and finds the hub at the new one            OK")
over(b); other.off(); hub.off()

# ---- 5. what is left of the old link ---------------------------------------------------------------------
print("\n5. what is left of the old link:")


class Wire:
    """A link by hand: `reads` and `writes` do what they are told."""
    def __init__(self, reads=lambda: b"", writes=lambda data: None):
        self.alive, self.reads, self.writes, self.sent = True, reads, writes, []
    def read(self, n):
        time.sleep(0.005)
        return self.reads()
    def write(self, data):
        self.writes(data); self.sent.append(data)
    def close(self):
        self.alive = False
    mark_dead = close


go = threading.Event(); hangs = threading.Event()


def hang(data):
    hangs.set(); go.wait(10); raise OSError("gone")


b = B.Bridge(); old, new = Wire(writes=hang), Wire()
b._start(old)
b.send(build_packet(1, Cmd.GET_STATE)); assert hangs.wait(5)
for slot in (1, 2, 3):                   # pressed in vain; then OK in Settings
    b.send(build_packet(1, Cmd.GOTO_SLOT, bytes([slot])))
t0 = time.monotonic(); b._start(new); took = time.monotonic() - t0
assert took < 0.5 and not go.is_set(), f"OK in Settings waited {took:.1f} s for a write that hangs"
t0 = time.monotonic(); out = b.send_immediate(b"stop"); took = time.monotonic() - t0
assert out and took < 0.5, f"the E-STOP waited {took:.1f} s for the old link's write (sent: {out})"
b.send(b"a move"); assert until(lambda: b"a move" in new.sent, 2.0), \
    "commands wait for the old link's write"
print("   a write that hangs there holds up neither OK, the E-STOP nor a")
print("   command                                                        OK")
assert new.sent == [b"stop", b"a move"], \
    f"{len(new.sent) - 2} recalls pressed while the old link hung went out on the new one"
assert [l for l in log.got if l.startswith("Not sent")] == [
    "Not sent, as it would be late now: 3 command(s) from before this connection (GOTO_SLOT)"]
print("   recalls pressed while it hung are not sent late, and logged    OK")
go.set()
assert until(lambda: threads() == [1, 1, 1])
assert any(l.startswith("TX error") for l in log.got)
assert b.connected, "a write that failed on the old link has marked the new one as down"
print("   it fails in the end: the new link stays up                     OK")
over(b)

go = threading.Event(); hangs = threading.Event()
b = B.Bridge(); old, new = Wire(writes=hang), Wire(); b._start(old)
b._reconnect_params = {"type": "serial", "port": "none"}
b._attempt_reconnect = lambda link: b._go_live(link, new, B.PacketReader())
b.send(build_packet(1, Cmd.GET_STATE)); assert hangs.wait(5)
old.mark_dead()                          # the port is gone, the write still hangs
assert until(lambda: b._transport is new)
t0 = time.monotonic(); out = b.send_immediate(b"stop"); took = time.monotonic() - t0
assert out and took < 0.5, f"after a reconnect the E-STOP waited {took:.1f} s (sent: {out})"
go.clear(); hangs.clear(); b._start(Wire(writes=hang))
b.send(build_packet(1, Cmd.GET_STATE)); assert hangs.wait(5)
b.disconnect()
t0 = time.monotonic(); out = b.send_immediate(b"stop"); took = time.monotonic() - t0
assert out is False and took < 0.5, f"with no link the E-STOP waited {took:.1f} s (sent: {out})"
print("   nor the E-STOP after a reconnect, or when no link follows      OK")
go.set(); over(b)

b = B.Bridge(); go = threading.Event(); reading = threading.Event(); got = []
b.on_packet(lambda pkt: got.append(pkt.seq))
def late():
    reading.set(); go.wait(10)
    return build_packet(1, Cmd.PONG, seq=77)
b._start(Wire(reads=late)); assert reading.wait(5)
b._pending_acks[5] = (time.monotonic() - 20, "GET_STATE", 1)
b._last_connect_t = b._last_tracked_tx_t = 0.0
b._start(Wire()); go.set()
assert until(lambda: threads() == [1, 1, 1])
assert got == [], "a message of the old link was handed on as the new link's"
print("   a message that comes late is not handed on                     OK")
assert not b._pending_acks and min(b._last_connect_t, b._last_tracked_tx_t) > t0, \
    "commands the old link never got an answer to are held against the new one"
print("   commands it had no answer to are not waited for                OK")
over(b)

# ---- 6. USB --------------------------------------------------------------------------------------------------
print("\n6. on USB:")
b = B.Bridge(); old = Wire(); b._start(old); b._connected = False
usb = B._SerialTransport.__new__(B._SerialTransport)
usb._alive, usb._s = True, types.SimpleNamespace(is_open=True, close=lambda: None, read=lambda n: b"",
                                                 in_waiting=0)
seen = []
usb.read_waiting = lambda: (seen.append((old.alive, b._transport, b.connected)), (b"", 0.0))[1]
b._start(usb)
assert seen == [(False, None, False)], f"when the new port is read off (old open, link, connected): {seen}"
assert b.connected and b._transport is usb
print("   the old port is closed before the new one is read off          OK")
over(b)

# ---- 7. a write that fails -----------------------------------------------------------------------------------------
print("\n7. a write that fails, with an error the port does not expect:")


class Odd(Exception):
    """Like termios.error, which draining a port can raise: it is no OSError."""


def fail(data): raise Odd("Device not configured")


for how in ("send", "send_immediate"):
    b = B.Bridge(); tried = []; b._attempt_reconnect = tried.append
    link = Wire(writes=fail); b._start(link)
    b._reconnect_params = {"type": "serial", "port": "none"}
    assert getattr(b, how)(b"x") in (None, False)
    assert until(lambda: not b.connected, 2.0), f"{how}(): the app still says it is connected"
    assert until(lambda: tried, 3.0), f"{how}(): the app says not connected, and does not reconnect"
    over(b)
print("   a command, the E-STOP: not connected, and it reconnects        OK")

# ---- 8. the log -------------------------------------------------------------------------------------------------
print("\n8. what the log says:")
ends = [l for l in log.got if "EXITING" in l or "died" in l]
assert ends == [], ends
print("   nothing about threads that end because their link did          OK")


class Broken(Wire):
    who = ""                             # the thread that meets a fault in the app
    @property
    def alive(self):
        if threading.current_thread().name == self.who:
            raise RuntimeError("a fault in the app")
        return True
    @alive.setter
    def alive(self, v): pass


for who, says in (("bridge-rx", "RX"), ("bridge-tx", "TX")):
    b = B.Bridge(); link = Broken(); link.who = who; b._start(link); b.send(b"x")
    assert until(lambda: any(l.startswith(says + " thread EXITING") for l in log.got), 3.0), \
        f"the {says} thread died, and it was not reported"
    assert says + " thread died with an unhandled exception" in log.got
    over(b)
print("   a thread that dies while its link is there: reported           OK")

print("\nALL CHECKS PASSED")
