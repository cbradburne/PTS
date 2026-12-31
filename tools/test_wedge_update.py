"""An update being sent is not a stuck hub.

2026-12-25, 20:52, on the bench: the hub got its new firmware over USB.  Until then a
hub on USB lost a quarter of what it was sent in one go, and the PC app's other commands
with it.  For the app's check for a stuck hub that looked like the fault it is there for:
the mount is heard, and answers nothing.  It had the hub start its radio afresh twice, and
its next step, a restart of the hub, was 11 s away.  That would have thrown the update
away, and taken every camera off the operator for ten seconds.

So the check waits while a board says that it is taking in new firmware.  Here the real
check runs, in the real loop, on a clock of its own:

  1. without an update it does what it always did: the harness can see it;
  2. an update of any board holds it back for as long as the board says so;
  3. afterwards it is as sharp as before, and counts afresh;
  4. nothing else that a board says holds it back.

Run directly, or via tools/run_tests.sh.
"""
import os, sys, logging, pathlib, struct, tempfile, types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

import background_writer
from comms import bridge as B
from comms import fw_update as fu
from comms.protocol import Cmd, Packet, SAT_ADDR_BASE

clock = [0.0]
B.time = types.SimpleNamespace(monotonic=lambda: clock[0], time=lambda: 1.79e9 + clock[0],
                               perf_counter=lambda: clock[0], sleep=lambda s: tick(s))
tick = None                             # the world, one step on: see play()
TMP  = pathlib.Path(tempfile.mkdtemp())
HUB  = 0xFE


class Log(logging.Handler):
    def __init__(self):
        super().__init__()
        self.got = []

    def emit(self, r):
        self.got.append(r.getMessage())


log = Log()
_lg = logging.getLogger(B.__name__)
_lg.handlers, _lg.propagate = [log], False
_lg.setLevel(logging.INFO)


class Link(B.Bridge):
    _node_state_path = staticmethod(lambda: TMP / "node_state.json")

    def send(self, data):               # what the check has the hub do, and when
        self.did.append((Cmd(data[B._PKT_OFF_CMD]).name, clock[0]))


class Port:
    alive = True

    def __init__(self, did):
        self.did = did

    def mark_dead(self):
        self.did.append(("RECONNECT", clock[0]))


def state(st, target=fu.FOR_ITSELF):
    """A board's STATE, laid out as fw_update.h says."""
    return struct.pack(">BHBBHIB", target, 0x1234, st, fu.WHY_OK, 7, 0x3F, 1) + bytes(8)


def play(until, answers, says=lambda t: None, board=HUB, how="serial", target=fu.FOR_ITSELF):
    """Runs the app's own loop for `until` seconds on one mount that is heard all the time.
    answers(t): does it answer a command sent at t.  says(t): what a board says of its
    update then, or None.  -> what the check had the hub do, and when."""
    global tick
    clock[0] = 1000.0
    background_writer.finish(60)        # what the last one still had to save
    b = Link()
    b.did, b._running = [], True
    b._transport = Port(b.did)
    b._reconnect_params = {"type": how}
    b._last_connect_t = clock[0]
    seq = [0]

    def rx(mount, cmd, payload):
        b._dispatch(Packet(mount, 0, cmd, payload))

    def step(s):
        assert s == b.MONITOR_TICK_S, "somebody else sleeps in this loop"
        for _ in range(4):                          # four times a second
            clock[0] += s / 4
            t = clock[0] - 1000.0
            rx(1, Cmd.PONG, b"")
            if says(t) is not None:
                rx(board, Cmd.FW_STATE, state(says(t), target))
            if t % 3 == 0:                          # the app's GET_CONFIG, every 3 s
                seq[0] += 1
                frame = bytearray(16)
                frame[B._PKT_OFF_CMD], frame[B._PKT_OFF_MOUNT] = Cmd.GET_CONFIG, 1
                frame[B._PKT_OFF_SEQ_LO] = seq[0]
                b._note_tx_command(bytes(frame))
                if answers(t):
                    rx(1, Cmd.ACK, bytes([0, seq[0]]))
        if clock[0] - 1000.0 >= until:
            b._running = False

    tick = step
    b._monitor_loop(b._link_no)
    return [(what, t - 1000.0) for what, t in b.did]


# ---- 1. without an update ----------------------------------------------------------------
print("1. without an update:")
assert play(200, lambda t: True) == [], "it acted on a mount that answers everything"
STUCK = play(120, lambda t: t <= 20)
print("   last answer at 18 s:", ", ".join(f"{w} at {t:.0f} s" for w, t in STUCK))
assert [w for w, _ in STUCK][:2] == ["HUB_REINIT_ESPNOW", "HUB_RESTART"], STUCK
assert 33 <= STUCK[0][1] <= 35 and 50 <= STUCK[1][1] <= 60, STUCK
print("   the radio afresh 15 s after the last answer, a restart later   OK")

# ---- 2. during one --------------------------------------------------------------------------
print("\n2. an update from 20 s to 170 s, and nothing answered meanwhile:")
def during(t): return fu.ST_TAKING if 20 <= t <= 170 else None
def but_then(t): return not 20 <= t <= 171
for board, who in ((HUB, "the hub"), (1, "that mount's own round screen"), (3, "another mount"),
                   (SAT_ADDR_BASE + 1, "a satellite")):
    did = play(230, but_then, during, board)
    assert did == [], f"{who} was taking in firmware, and the check did this: {did}"
assert play(230, but_then, during, 1, target=fu.FOR_TEENSY) == [], "a Teensy's does not count"
print("   the hub's, a round screen's, a Teensy's, a satellite's: left alone OK")
assert play(120, lambda t: t <= 20, how="tcp")[:1] and play(230, but_then, during, how="tcp") == [], \
    "over the network the connection is dropped in the middle of an update"
print("   over the network the connection stays, too                     OK")
assert not [m for m in log.got if "Traceback" in m or "error" in m.lower()], log.got

# ---- 3. afterwards --------------------------------------------------------------------------
# Whatever went unanswered during the update is as old as the update: were it counted, the
# first thing to come would be the restart.
print("\n3. the update is over at 170 s, and the hub really is stuck:")
AFTER = play(300, lambda t: t < 20, during)
print("   " + ", ".join(f"{w} at {t:.0f} s" for w, t in AFTER[:3]))
assert [w for w, _ in AFTER][:2] == ["HUB_REINIT_ESPNOW", "HUB_RESTART"], AFTER
assert 185 <= AFTER[0][1] <= 187, f"the check is not back 15 s after the update: {AFTER}"
assert 200 <= AFTER[1][1] <= 210, f"it did not count afresh: {AFTER}"
print("   again the radio first, 15 s after the last piece, then a restart  OK")
CUT = play(300, lambda t: t < 20, lambda t: during(t) if t < 60 else None)
assert 75 <= CUT[0][1] <= 77, f"the board fell silent at 60 s, and the check slept on: {CUT}"
print("   and the same once the board falls silent in the middle         OK")

# ---- 4. the other things a board says ------------------------------------------------------
# READY is an update that waits for its Restart button, perhaps for hours.
print("\n4. what else a board says does not hold it back:")
for st in (fu.ST_IDLE, fu.ST_READY, fu.ST_RESTARTING, fu.ST_ON_TRIAL):
    assert play(120, lambda t: t <= 20, lambda t: st) == STUCK, f"state {st} holds the check back"
for target in (fu.FOR_ITSELF, fu.FOR_TEENSY):
    for st in range(5):
        p = state(st, target)
        assert fu.is_taking(p) == (fu._State.read(p, target).state == fu.ST_TAKING), (st, target)
        assert not fu.is_taking(p[:fu.STATE_LEN - 1]), "half a STATE is taken for a whole one"
print("   idle, ready, restarting, on trial, half a message             OK")

print("\nALL CHECKS PASSED")
