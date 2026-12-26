"""An E-STOP ends CV Track, whichever device it is pressed on.

Until 2026-12-26 it stopped the mount and nothing else.  CV Track heard nothing of it, and
its next jog, 50 ms on, set the head going again, for as long as the person stood beside the
target: an E-STOP in the PC app and one on a phone alike.

This starts the app's whole main window, joined to nothing, with the real CV window and the
real tracking loop, and somebody beside the target, so that jogs go out.  What counts is
what leaves the PC, in its order.

  the button        the E-STOP goes out first, then CV Track lets the camera go, and no jog
                    leaves after it, however long the person stands there.  The window says
                    why, and a click on a person starts again.  So too with the CV window
                    closed (it tracks on), and with no hub to send the E-STOP to: nothing
                    moves once the hub is there again
  one camera's      stop (Find Limits has one) ends it on that camera, and on no other
  another device    the hub's message, through the app's own receiving, ends it and says
                    where the E-STOP was pressed.  For another camera, or with nobody
                    followed, it does nothing
  the codes         the hub's and the app's agree: why, and from where; a claim, on or off,
                    is never taken for it
  every E-STOP      in the app goes out through MountManager.send_e_stop, which tells CV Track
  the speed dial    of a camera that CV Track has: the zero jog that announces it leaves pan
                    and tilt alone.  For all four axes it stopped the head in mid-shot

The hub's side, which drops the jogs already on their way and sends the app that message:
tools/test_estop_hold.py.

And what else ends it, or moves it, in the same app: given up, and the window says why; a
pick that fails, and says so; another camera chosen, a subject pressed, the feed stopped: the
mount is stopped as it should be, and the app knows which camera's head is taken.

Skips cleanly without PyQt6 or OpenCV.  Run directly, or via tools/run_tests.sh.
"""
import json
import logging
import os
import pathlib
import re
import sys
import tempfile
import threading

REPO = pathlib.Path(__file__).resolve().parent.parent
APP = REPO / "pc_app"
sys.path.insert(0, str(APP))

try:
    import cv2  # noqa: F401
    import numpy as np
    import PyQt6  # noqa: F401
except ImportError as e:
    print(f"{e} — skipping.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

# ---- 1. the codes ---------------------------------------------------------------------------
print("1. the hub's message:")
from comms.protocol import (                                    # noqa: E402
    Cmd, HUB_SENTINEL, MC_SOURCES, MC_WHY_ESTOP, MOUNT_BROADCAST, PacketReader, build_packet,
    decode_mc_pc_track_lost, parse_packet, pkt_mc_pc_track)

HOLD = (REPO / "firmware/shared/multicam_hold.h").read_text()
codes = {n: int(v) for n, v in re.findall(r"#define (MC_\w+)\s+(\d+)", HOLD)}
assert codes["MC_WHY_ESTOP"] == MC_WHY_ESTOP, f"why: the hub's E-STOP is {codes['MC_WHY_ESTOP']}, the app's {MC_WHY_ESTOP}"
words = dict(re.findall(r'case (MC_SRC_\w+):\s*return "([^"]+)";', HOLD))
theirs = {codes[n]: words.get(n, "the hub") for n in codes if n.startswith("MC_SRC_")}
assert theirs == MC_SOURCES and len(words) == 4, f"from where: the hub says {theirs}, the app {MC_SOURCES}"
for src, where in MC_SOURCES.items():
    assert decode_mc_pc_track_lost(bytes([3, 0, MC_WHY_ESTOP, src])) == (3, f"E-STOP on {where}")
assert decode_mc_pc_track_lost(bytes([3, 0, MC_WHY_ESTOP, 9])) == (3, "E-STOP on another device")
for on in (True, False):
    assert decode_mc_pc_track_lost(bytes(parse_packet(pkt_mc_pc_track(3, on)).payload)) is None, \
        "CV Track's own claim is read as an E-STOP"
assert decode_mc_pc_track_lost(bytes([3, 1, MC_WHY_ESTOP, 1])) is None and decode_mc_pc_track_lost(b"") is None
print("   why and from where are the same in both; a claim is no E-STOP   OK")

# Every E-STOP in the app goes through the one place that tells CV Track.
makers = {}
for path in sorted(APP.rglob("*.py")):
    if "tests" not in path.parts:
        n = len(re.findall(r"(?<!def )\bpkt_e_stop\(|build_packet\([^)]*Cmd\.E_STOP", path.read_text(encoding="utf-8")))
        if n:
            makers[path.relative_to(APP).as_posix()] = n
assert makers == {"comms/mount_manager.py": 1, "comms/protocol.py": 1}, \
    f"an E-STOP is made somewhere else than in MountManager.send_e_stop, so CV Track does not hear of it: {makers}"

# ---- The app, joined to nothing --------------------------------------------------------------
HOME = pathlib.Path(tempfile.mkdtemp(prefix="cv-estop-"))
(HOME / "screen.json").write_text(json.dumps({"screens": [{
    "name": "big", "x": 0, "y": 0, "width": 1920, "height": 1200, "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": 1}]}))
os.environ["HOME"] = os.environ["USERPROFILE"] = str(HOME)
os.environ["QT_QPA_PLATFORM"] = f"offscreen:configfile={HOME / 'screen.json'}"

from PyQt6.QtCore import QEventLoop, Qt, QTimer                 # noqa: E402
from PyQt6.QtTest import QTest                                  # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

import cv.capture                                               # noqa: E402
import cv.tracking_loop as tl                                   # noqa: E402
import cv.tracker as trk                                        # noqa: E402
from comms.bridge import Bridge                                 # noqa: E402
from comms.mount_manager import MountManager                    # noqa: E402
from config import mount_config                                 # noqa: E402
from config.mount_config import AppConfig                       # noqa: E402
from config.position_store import PositionStore                 # noqa: E402
from motion import joystick                                     # noqa: E402
from ui import main_window                                      # noqa: E402

Bridge.connect = Bridge.connect_tcp = lambda self, *a, **k: False
joystick._Reader.ensure_running = lambda self: None         # no process looking for controllers
mount_config.CONFIG_FILE = HOME / "config.json"             # not this PC's own settings
cv.capture.CaptureSource.list_devices = staticmethod(lambda max_test=5: [])     # nor its cameras
trk.can_follow = lambda: True
tl.TRACK_SCALE = 1.0

PERSON = (1000, 200, 80, 300)               # x, y, w, h in a 1280x720 picture: well to the right


class Wire:
    """Stands for the hub, and keeps what reaches it."""
    alive = True

    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(parse_packet(bytes(data)))

    def close(self):
        self.alive = False


class Picture:
    """A capture device that goes on sending pictures."""
    is_open = True

    def __init__(self):
        self.frames_grabbed = 0

    def get_frame(self):
        self.frames_grabbed += 1
        return np.zeros((720, 1280, 3), np.uint8)

    def close(self):
        pass


class Standing:
    """Somebody who stands where they are: the tracker, and YOLO, see them there."""
    kind_name, active = "fake", False
    available, _imgsz, model_name = True, 320, "fake"

    def init(self, frame, bbox, kind=None):
        self.active = True
        return True

    def update(self, frame):
        return trk.TrackResult(True, 0, 0, PERSON)

    def stop(self):
        self.active = False

    def detect(self, frame):
        return [PERSON]


logged = []


class Keep(logging.Handler):
    def emit(self, record):
        logged.append(record.getMessage())


for name in ("cv.tracking_loop", "ui.cv_window"):
    logging.getLogger(name).addHandler(Keep())
    logging.getLogger(name).setLevel(logging.INFO)

app = QApplication([])
app.setStyle("Fusion")
bridge, wire = Bridge(), Wire()
mm = MountManager(bridge)
w = main_window.MainWindow(AppConfig(), bridge, mm, PositionStore(), joystick.JoystickHandler())
w.showNormal()
w.setGeometry(60, 40, 1500, 900)
w.show()
bridge._go_live(bridge._link_no, wire, PacketReader())
threading.Thread(target=bridge._tx_loop, args=(bridge._link_no,), daemon=True).start()     # as it sends


def wait(until, what, ms=10000):
    """Runs the app until that is so."""
    ends, loop, look = QTimer(), QEventLoop(), QTimer()
    ends.setSingleShot(True)
    ends.timeout.connect(loop.quit)
    look.timeout.connect(lambda: loop.quit() if until() else None)
    look.start(5)
    ends.start(ms)
    loop.exec()
    look.stop()
    assert until(), what


def went(since=0):
    """What has reached the hub, in words."""
    out = []
    for p in wire.sent[since:]:
        if p.cmd == Cmd.JOG:
            pan, tilt = (int.from_bytes(p.payload[i:i + 2], "big", signed=True) for i in (0, 2))
            out.append(f"jog {p.mount_id}: {pan}, {tilt}")
        elif p.cmd == Cmd.E_STOP:
            out.append(f"E-STOP {p.mount_id}")
        elif p.cmd == Cmd.MC_PC_TRACK:
            out.append(f"{'has' if p.payload[1] else 'lets go of'} {p.payload[0]}")
    return out


print("\n2. in the app, somebody standing beside the target:")
w._show_cv()
win = w._cv_window
assert win is not None and win._mount_id == 1, "CV Track did not open on PTS 1"
win._capture = Picture()
win._starting = True
win._on_feed_opened(True, Standing())        # as the feed's own thread reports it
loop = win._tracking_loop
loop._tracker = Standing()


def follow():
    """A click on the person, and the camera is on its way to them."""
    n = len(wire.sent)
    win._on_person_clicked(PERSON)
    assert win.is_tracking, "a click on the person starts nothing"
    wait(lambda: sum(s.startswith("jog 1: ") and not s.startswith("jog 1: 0,") for s in went(n)) >= 3,
         "somebody beside the target, and no jogs: this would prove nothing")
    assert went(n)[0] == "has 1" and w._stop_track_btn.isVisibleTo(w) and win._stop_btn.isEnabled()


def pictures(k=10):
    """The app runs on for k pictures, and the time that 6 jogs take."""
    a, over = win._capture.frames_grabbed, []
    QTimer.singleShot(300, lambda: over.append(1))
    wait(lambda: over and win._capture.frames_grabbed >= a + k, "the loop has stopped looking at its pictures")


def ended(n, stops, says, where):
    """Nothing but the E-STOP and the letting go since packet n, and the window says why."""
    pictures()
    got = went(n)
    while got and got[0].startswith("jog"):   # on their way as it was pressed
        got.pop(0)
    assert not [g for g in got if g.startswith("jog")], f"{where}: the head is set going again: {got}"
    assert sorted(got) == sorted(stops + ["lets go of 1"]), f"{where}: {got} went out, not {stops} and the camera let go"
    assert not stops or got[0] == stops[0], f"{where}: something went out before the E-STOP: {got}"
    assert not win.is_tracking and not w._stop_track_btn.isVisibleTo(w) and not win._stop_btn.isEnabled(), \
        f"{where}: CV Track still says that it follows somebody"
    assert win._status.text() == f"Tracking stopped: {says}.  Click a person to start again.", \
        f"{where}: the window says {win._status.text()!r}"


ALL3 = ["E-STOP 0"] * 3                       # it goes out three times: comms/bridge.py
follow()
n = len(wire.sent)
QTest.mousePress(w._estop_btn, Qt.MouseButton.LeftButton)
QTest.mouseRelease(w._estop_btn, Qt.MouseButton.LeftButton)
ended(n, ALL3, "E-STOP", "the E-STOP button")
follow()
win.close()
assert not win.isVisible() and win.is_tracking, "closed while it follows, the window tracks on (the operator, 2026-10-15)"
n = len(wire.sent)
QTest.mousePress(w._estop_btn, Qt.MouseButton.LeftButton)
QTest.mouseRelease(w._estop_btn, Qt.MouseButton.LeftButton)
ended(n, ALL3, "E-STOP", "the E-STOP button, the CV window closed")
win.show()
print("   the E-STOP first, the camera let go, and no jog after it; the window says why,\n"
      "   and a click starts again; the same with the CV window closed   OK")

follow()
n = len(wire.sent)
mm.send_e_stop(2)
pictures()
assert win.is_tracking and "lets go of 1" not in went(n) and went(n)[-1].startswith("jog 1"), \
    f"camera 2's stop ended the tracking on camera 1: {went(n)}"
n = len(wire.sent)
mm.send_e_stop(1)                             # Find Limits' Stop
ended(n, ["E-STOP 1"] * 3, "E-STOP", "camera 1's own stop")
print("   camera 2's own stop leaves camera 1 to it, camera 1's ends it   OK")

follow()
wire.alive = False                            # the hub is unplugged
n = len(wire.sent)
QTest.mousePress(w._estop_btn, Qt.MouseButton.LeftButton)
QTest.mouseRelease(w._estop_btn, Qt.MouseButton.LeftButton)
pictures(3)
wire.alive = True                             # and there again
pictures()
assert not win.is_tracking and not [g for g in went(n) if g.startswith("jog")], \
    f"an E-STOP with no hub to send it to, and the head goes on once it is there: {went(n)}"
print("   pressed with no hub there: nothing moves once it is   OK")

# ---- 3. from another device --------------------------------------------------------------------
print("\n3. an E-STOP on another device:")


def hub_says(cam, src):
    """The hub's message, received as every packet is: on the bridge's own thread."""
    raw = build_packet(HUB_SENTINEL, Cmd.MC_PC_TRACK, bytes([cam, 0, MC_WHY_ESTOP, src]))
    t = threading.Thread(target=bridge._dispatch, args=(parse_packet(raw),))
    t.start()
    t.join()


for src in (1, 3, 4, 2):
    follow()
    n = len(wire.sent)
    hub_says(1, src)
    ended(n, [], f"E-STOP on {MC_SOURCES[src]}", f"an E-STOP on {MC_SOURCES[src]}")
n, said = len(wire.sent), win._status.text()
hub_says(1, 1)                                # said again: the camera had not been let go yet
pictures()
assert went(n) == [] and win._status.text() == said, f"nobody followed, and the hub's message did something: {went(n)}"
follow()
n = len(wire.sent)
hub_says(2, 1)
pictures()
assert win.is_tracking and "lets go of 1" not in went(n), "camera 2's E-STOP ended the tracking on camera 1"
print("   on the web app, a hub display, over OSC, on another PC: it ends, and the window\n"
      "   says where; for another camera, or said again, nothing   OK")

# ---- 4. the speed dial's announcement ----------------------------------------------------------
print("\n4. the speed dial of a camera that CV Track has:")


def announced():
    n = len(wire.sent)
    w._dispatcher.set_pt_preset(1, 3)
    wait(lambda: any(p.cmd == Cmd.SET_ACTIVE_PRESET for p in wire.sent[n:]), "the dial's speed never went out")
    return [p.payload[10] if len(p.payload) > 10 else 0x0F for p in wire.sent[n:]      # all four: left out
            if p.cmd == Cmd.JOG and not any(p.payload[:8]) and p.payload[8] == 3]


assert win.is_tracking and announced() == [0x0C], "it announces the speed with a zero for pan and tilt, which stops the head"
win.stop_tracking()
assert not win.is_tracking and announced() == [0x0F], "nobody followed: for all four axes, as ever"
print("   announced for the rail and the zoom alone: the head goes on   OK")

# ---- 5. what else ends it, or moves it -----------------------------------------------------------
print("\n5. what else ends it, or moves it:")
AGAIN = "Click a person to start again."


def status(says, where):
    """The window says so, and goes on saying it while people are counted."""
    counted = []
    loop.detections_updated.connect(counted.append)
    wait(lambda: len(counted) >= 2 and counted[-1] == [PERSON], "nobody is detected: this would prove nothing")
    loop.detections_updated.disconnect(counted.append)
    assert win._status.text() == says, f"{where}: the window says {win._status.text()!r}, not {says!r}"


def whole(p):
    """A jog's four axes, and its axis mask."""
    return [int.from_bytes(p.payload[i:i + 2], "big", signed=True) for i in (0, 2, 4, 6)], \
        p.payload[10] if len(p.payload) > 10 else 0x0F


# Given up by itself.
follow()
loop._part()
loop._give_up("lost from sight")
status(f"Tracking stopped: lost from sight.  {AGAIN}", "given up")
assert not w._stop_track_btn.isVisibleTo(w) and w._dispatcher._cv_tracking_mounts == set(), \
    f"given up, and the app still has CV Track on {w._dispatcher._cv_tracking_mounts}"
# A pick that fails.
loop._tracker.init = lambda *a: False
win._status_stays = 0.0                       # what was said before has been read
win._on_person_clicked(PERSON)
status("Could not start on that person: click again.", "a pick that failed")
del loop._tracker.init
# Another camera chosen meanwhile.
follow()
n = len(wire.sent)
win._mount_combo.setCurrentIndex(win._mount_combo.findData(2))
wait(lambda: sum(s.startswith("jog 2: ") for s in went(n)) >= 2, f"camera 2 chosen, and it is not moved: {went(n)}")
got = went(n)
assert [g for g in got if not g.startswith("jog")] == ["lets go of 1", "has 2"] and \
    got[-1].startswith("jog 2: ") and [g for g in got if g.startswith("jog 1")][-1] == "jog 1: 1, 0", \
    f"camera 2 chosen while camera 1 turned: {got}"
assert w._dispatcher._cv_tracking_mounts == {2} and w._stop_track_btn.isVisibleTo(w), \
    f"camera 2 chosen, and the app has CV Track on {w._dispatcher._cv_tracking_mounts}"
win._mount_combo.setCurrentIndex(win._mount_combo.findData(1))
wait(lambda: loop._ramps[0].at(loop._clock()) > 1.0, "back on camera 1, and it is not moved")
# A subject pressed: the head stands before it turns to them.
st = mm.state(1)
st.slot_occupied_mask |= 0x01
n = len(wire.sent)
w._on_look_at_subject_selected(1, 0)
wait(lambda: any(p.cmd == Cmd.SWITCH_SUBJECT for p in wire.sent[n:]), "a subject pressed, and nothing was sent for it")
last = [p for p in wire.sent[n:] if p.cmd in (Cmd.JOG, Cmd.SWITCH_SUBJECT)][-2:]
assert [p.cmd for p in last] == [Cmd.JOG, Cmd.SWITCH_SUBJECT] and whole(last[0]) == ([0, 0, 0, 0], 0x0F), \
    f"a subject pressed while CV Track turned the head: {went(n)}: a stop, then the subject"
assert not win.is_tracking
# The feed stopped: nothing is left to slow the mount down.
follow()
n = len(wire.sent)
win._stop_feed()
wait(lambda: "lets go of 1" in went(n), "the feed stopped, and the camera is not free")
last = [p for p in wire.sent[n:] if p.cmd == Cmd.JOG][-1]
assert whole(last) == ([0, 0, 0, 0], 0x0F) and w._dispatcher._cv_tracking_mounts == set() and \
    not w._stop_track_btn.isVisibleTo(w), f"the feed stopped while the mount turned: {went(n)}"
win._yolo_mode = False                        # where people are drawn round by hand
assert win._start_again == "Draw a new box to start again."
# An E-STOP is on its way before anything else here hears of it.
order = []
mm.e_stopped.connect(lambda mount: order.append(len(wire.sent)))
n = len(wire.sent)
mm.send_e_stop(3)
assert order == [n + 1], f"told before it was sent: {order[0] - n} packets had gone"
for said in ("stopped following on camera 1: E-STOP on the web app", "gave up following on camera 1: lost from sight"):
    assert any(said in line for line in logged), f"not in the log: {said}"
print("   given up, or a pick that failed: said, and not wiped away by the count of people;\n"
      "   another camera, a subject, the feed stopped: stopped as it should be   OK")

win.close()
w.close()
print("\nALL CHECKS PASSED")
sys.stdout.flush()
os._exit(0)                                   # with no wait for the bridge's thread
