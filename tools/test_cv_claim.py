"""CV Track tells the hub which camera it has: pc_app/cv/cv_claim.py.

The multicam tracker (docs/multicam) moves a camera only while the hub holds it
for it.  CV Track used to take a camera from it only by moving it, and CV Track
moves nothing while the head stays in its hold box, so for a while both could
treat the camera as theirs.  Now CV Track says when it has a camera
(CMD_MC_PC_TRACK) and the hub keeps the tracker off it (the user's choice,
2026-12-21).  The hub's side is tools/test_multicam_hold.py.

WHAT THIS TEST IS PROTECTING.

  the packet           to the hub (0xFE), never a camera: a hub too old to
                       know it sends it nowhere, where a mount would refuse it
                       once a second; the camera, and 1 or 0, byte for byte
  quiet                the bridge neither logs it every second nor waits for
                       an ACK the hub never sends (it would read as lost)
  the claim            said when CV Track takes a camera, again every
                       MC_PC_TRACK_EVERY_MS while it has it and never more
                       often; let go when it stops, or when it moves to another
                       camera (the old one first); nothing for no camera; the
                       start and the end logged, the renewals not
  the renewal          well inside the hub's lease: a lost renewal or two does
                       not let the tracker in under CV Track
  the tracking loop    claims as a person is picked, before any jog; renews on
                       every tick, with a frame or without; lets go when it
                       gives up (which does not call stop_tracking), after its
                       stop when stopped, when moved to another camera (the old
                       one stopped, and before the new one's first jog), on
                       shutdown, a stop first; after an E-STOP with no jog at all

Run directly, or via tools/run_tests.sh with the rest.
"""
import io
import logging
import os
import pathlib
import re
import sys
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

import numpy as np                                              # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

app = QApplication.instance() or QApplication([])

import comms.bridge as bridgemod                                # noqa: E402
import cv.tracking_loop as tl                                   # noqa: E402
from comms.mount_manager import MountManager                    # noqa: E402
from comms.protocol import (                                    # noqa: E402
    Cmd, HUB_SENTINEL, MC_PC_TRACK_EVERY_MS, MC_PC_TRACK_LEASE_MS, NUM_MOUNTS,
    build_packet, parse_packet, pkt_mc_pc_track)
from cv.cv_claim import CvClaim                                 # noqa: E402
from cv.tracker import TrackResult                              # noqa: E402

HUB = (REPO / "firmware" / "esp32_hub_eth" / "esp32_hub_eth.ino").read_text()


class Logged:
    """What a logger said while this is open."""
    def __init__(self, name):
        self.log, self.buf = logging.getLogger(name), io.StringIO()

    def __enter__(self):
        self.saved = (self.log.handlers, self.log.level, self.log.propagate)
        self.log.handlers, self.log.propagate = [logging.StreamHandler(self.buf)], False
        self.log.setLevel(logging.INFO)
        return self

    def __exit__(self, *a):
        self.log.handlers, self.log.level, self.log.propagate = self.saved

    def take(self):
        s = self.buf.getvalue()
        self.buf.seek(0)
        self.buf.truncate()
        return s


# ---- 1. the packet -------------------------------------------------------------------------------
print("1. the packet:")
for cam, on in ((1, True), (3, False), (5, True)):
    b = pkt_mc_pc_track(cam, on)
    pk = parse_packet(b)                           # a whole, valid packet
    assert (pk.mount_id, pk.cmd, bytes(pk.payload)) == (0xFE, 0xB4, bytes([cam, int(on)])), \
        f"CV Track's claim on {cam} ({on}): {b.hex()} — to the hub (0xFE), command 0xB4, camera, 1|0"
    assert b == build_packet(HUB_SENTINEL, Cmd.MC_PC_TRACK, bytes([cam, int(on)]), seq=(b[4] << 8) | b[5]), \
        f"CV Track's claim on {cam} ({on}): {b.hex()} — not the packet build_packet makes of it"
# An older hub knows nothing of it: its routing sends a packet on only to every
# mount (0) or to one (1-5), so one to the hub goes nowhere.  To the camera, it
# would reach the mount and be refused (NACK_UNKNOWN_CMD) once a second.
fwd = HUB[HUB.index("static void forward_to_mounts(const ParsedPacket &pkt, uint8_t src, uint32_t from) {"):]
route = fwd[fwd.index("if (pkt.mount_id == MOUNT_BROADCAST) {"):fwd.index("// Intercept JOG")]
assert re.fullmatch(r"if \(pkt\.mount_id == MOUNT_BROADCAST\) \{\s*broadcast_to_mounts_routed\(raw, raw_len, false\);\s*"
                    r"\} else if \(pkt\.mount_id >= 1 && pkt\.mount_id <= NUM_MOUNTS\) \{\s*"
                    r"send_to_mount_routed\(pkt\.mount_id - 1, raw, raw_len\);\s*\}\s*", route), \
    f"the hub's routing changed: a packet to the hub (0xFE) must go to no mount\n{route}"
mm_sent = []
mm = MountManager.__new__(MountManager)
mm._send = mm_sent.append
MountManager.send_mc_pc_track(mm, 4, True)
MountManager.send_mc_pc_track(mm, 4, False)
got = [(pk.mount_id, pk.cmd, bytes(pk.payload)) for pk in map(parse_packet, mm_sent)]
assert got == [(0xFE, 0xB4, b"\x04\x01"), (0xFE, 0xB4, b"\x04\x00")], \
    f"MountManager.send_mc_pc_track(4, on/off) sent {got}: not the claim it was asked for"
print("   to the hub, never a camera: an older hub sends it nowhere; the camera and\n"
      "   1 or 0, byte for byte; MountManager.send_mc_pc_track sends exactly that   OK")

# ---- 2. quiet ------------------------------------------------------------------------------------
print("\n2. the bridge:")
br = bridgemod.Bridge.__new__(bridgemod.Bridge)
br._diag_lock = threading.Lock()
br._pending_acks, br._cmd_ledger, br._cmd_stat = {}, {}, {}
br._tx_cmd_sent, br._last_tracked_tx_t = 0, 0.0
with Logged("comms.bridge") as said:
    for _ in range(3):
        br._note_tx_command(pkt_mc_pc_track(2, True))
    br._note_tx_command(pkt_mc_pc_track(2, False))
    quiet = said.take()
assert br._pending_acks == {} and br._cmd_stat == {} and br._tx_cmd_sent == 0, \
    f"CV Track's claim waits for an ACK the hub never sends: {br._pending_acks} {br._cmd_stat} — " \
    "once a second it would read as a lost command"
assert quiet == "", f"the bridge logs CV Track's claim, once a second while it tracks: {quiet!r}"
print("   neither logged each second nor waited on for an ACK   OK")

# ---- 3. the claim --------------------------------------------------------------------------------
print("\n3. the claim (cv_claim.CvClaim):")
assert MC_PC_TRACK_LEASE_MS >= 3 * MC_PC_TRACK_EVERY_MS, \
    f"renewed every {MC_PC_TRACK_EVERY_MS} ms, forgotten after {MC_PC_TRACK_LEASE_MS}: " \
    "two lost renewals would let the tracker in under CV Track"


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


clock, sent = Clock(), []
c = CvClaim(lambda cam, on: sent.append((cam, on)), now=clock)
every = MC_PC_TRACK_EVERY_MS / 1000.0
steps = [   # (time after the start, tracking, mount, what is said)
    (0.0, False, 1, [], "not tracking: nothing"),
    (0.0, True, 1, [(1, True)], "CV Track takes PTS 1: said at once"),
    (0.5, True, 1, [], "half a second on: nothing"),
    (every - 0.001, True, 1, [], "just short of the renewal"),
    (every, True, 1, [(1, True)], "renewed"),
    (every + 0.5, True, 1, [], "not more often"),
    (2 * every, True, 1, [(1, True)], "renewed again"),
    (2 * every + 0.2, True, 2, [(1, False), (2, True)], "moved to PTS 2: PTS 1 let go first"),
    (3 * every + 0.1, True, 2, [], "PTS 2's renewal runs from its own start"),
    (3 * every + 0.2, True, 2, [(2, True)], "renewed"),
    (3 * every + 0.5, False, 2, [(2, False)], "CV Track stops: let go"),
    (4 * every, False, 2, [], "nothing more"),
    (9.0, False, 2, [], "nothing, however long"),
    (9.0, True, 0, [], "no camera: nothing"),
    (9.0, True, NUM_MOUNTS + 1, [], "no such camera: nothing"),
    (9.1, True, 4, [(4, True)], "PTS 4"),
    (9.2, True, 0, [(4, False)], "no camera any more: let go"),
]
with Logged("cv.cv_claim") as said:
    for dt, tracking, mount, want, what in steps:
        clock.t = 100.0 + dt
        n = len(sent)
        c.update(tracking, mount)
        assert sent[n:] == want, f"{what}: at {dt:.3f} s said {sent[n:]}, not {want}"
        assert c.camera == (mount if tracking and 1 <= mount <= NUM_MOUNTS else 0), (what, c.camera)
    lines = said.take().splitlines()
assert c.camera == 0, c.camera
starts = [l for l in lines if "has camera" in l]
ends = [l for l in lines if "finished with camera" in l]
assert len(starts) == 3 and len(ends) == 3 and len(lines) == 6, \
    f"the claim's start and end are logged, once each, and its renewals not: {lines}"
assert "camera 1" in starts[0] and "camera 1" in ends[0] and "multicam tracker" in starts[0], lines
print(f"   said when CV Track takes a camera, every {every:.0f} s after, no more often; let\n"
      "   go when it stops or moves (the old camera first); no camera, nothing; the\n"
      f"   start and end logged, renewals not; renewed {MC_PC_TRACK_LEASE_MS // MC_PC_TRACK_EVERY_MS}x in the hub's lease   OK")

# ---- 4. in the tracking loop ---------------------------------------------------------------------
print("\n4. the tracking loop:")


class St:
    active_pt_preset = active_sl_preset = 2


class FakeMM:
    def __init__(self):
        self.sent = []

    def state(self, m):
        return St()

    def send_mc_pc_track(self, cam, on):
        self.sent.append(("claim", cam, on))

    def send_jog(self, mid, pan, tilt, *a, **k):
        self.sent.append(("jog", mid, pan, tilt))


class Cap:
    def __init__(self):
        self.frame = np.zeros((720, 1280, 3), np.uint8)

    def get_frame(self):
        return self.frame


class FakeTracker:
    kind_name = "fake"

    def __init__(self):
        self.active = False

    def init(self, frame, bbox, kind=None):
        self.active = True
        return True

    def update(self, frame):
        return TrackResult(False, 0, 0, None)

    def stop(self):
        self.active = False


class NoYolo:
    available, _imgsz, model_name = False, 320, "none"

    def detect(self, frame):
        return []


tl.TRACK_SCALE = 1.0
mmf, cap = FakeMM(), Cap()
loop = tl.TrackingLoop(mmf, cap, detector=NoYolo())
loop._timer.stop()
loop._tracker = FakeTracker()
loop._claim._now = clock
clock.t = 200.0
sent = mmf.sent
assert sent == [], f"built, before anyone is picked: {sent}"


def tick(body=None):
    """One tick of the real _tick: the real body, or a stand-in for it."""
    n = len(sent)
    if body:
        real, loop._tick_body = loop._tick_body, body
    try:
        loop._tick()
    finally:
        if body:
            loop._tick_body = real
    return sent[n:]


assert tick() == [] and not loop._tracking, "not tracking: a tick says nothing"
loop.select_person((600, 200, 80, 300))
assert loop._tracking and sent == [("claim", 1, True)], \
    f"a person picked on PTS 1: the hub is told before anything else goes, {sent}"
cap.frame = None                                   # ticks with no frame: the body returns at once
clock.t += 0.5
assert tick() == [], "half a second on: nothing"
clock.t += every
assert tick() == [("claim", 1, True)], \
    "renewed on a tick with no frame: the claim is kept before anything in a tick can return"
n = len(sent)
loop.set_mount(2)
assert sent[n:] == [("jog", 1, 0, 0)], f"moved to PTS 2, and PTS 1 not stopped: {sent[n:]}"
got = tick(lambda: loop._mm.send_jog(loop._mount_id, 300, 0))
assert got == [("claim", 1, False), ("claim", 2, True), ("jog", 2, 300, 0)], \
    f"moved to PTS 2: PTS 1 let go and PTS 2 claimed before PTS 2's first jog, {got}"
loop._tracking = False                             # as it gives up after MAX_LOST_S (no stop_tracking)
clock.t += 0.1
assert tick() == [("claim", 2, False)], "given up: let go on the next tick"
clock.t += 5
assert tick() == [], "and nothing more"
cap.frame = np.zeros((720, 1280, 3), np.uint8)
loop.select_person((600, 200, 80, 300))
assert sent[-1] == ("claim", 2, True), sent[-3:]
n = len(sent)
loop.stop_tracking()
assert sent[n:] == [("jog", 2, 0, 0), ("claim", 2, False)], \
    f"stopped: its stop first, then the camera let go, {sent[n:]}"
loop.select_person((600, 200, 80, 300))
n = len(sent)
loop.stop_tracking()
loop.shutdown()                                    # as the CV window closes: stop, then shut down
assert sent[n:] == [("jog", 2, 0, 0), ("claim", 2, False)], f"stopped and shut down: let go once, {sent[n:]}"
loop.select_person((600, 200, 80, 300))
n = len(sent)
loop.let_go()                                      # an E-STOP has stopped the mount
assert sent[n:] == [("claim", 2, False)] and not loop.is_tracking, \
    f"after an E-STOP: the camera let go, and nothing else sent, {sent[n:]}"
loop2 = tl.TrackingLoop(mmf, cap, detector=NoYolo())
loop2._timer.stop()
loop2._tracker = FakeTracker()
loop2.set_mount(3)
loop2.select_person((600, 200, 80, 300))
n = len(sent)
loop2.shutdown()
assert sent[n:] == [("jog", 3, 0, 0), ("claim", 3, False)], \
    f"shut down while tracking: stopped and let go, {sent[n:]}"
print("   claims as a person is picked; renews on ticks with no frame; moved to another\n"
      "   camera, lets the old one go and claims the new before its first jog; lets go\n"
      "   when it gives up, after its stop when stopped, once on stop + shutdown, and\n"
      "   on a shutdown while tracking   OK")

print("\nALL CHECKS PASSED")
