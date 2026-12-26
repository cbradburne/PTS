"""Home Zoom, Home Slider and Ref 0/0 in the PC app: under a camera's button that is held, and
first of all in Config.

Most of Config is set once.  These three are wanted each time the mounts have been switched
on, and they were at the end of a page that has to be scrolled (the operator, 2026-12-25).

The app's whole main window and its Config window, joined to a stand-in for the link that
speaks as the mounts do.

WHAT THIS TEST IS PROTECTING.

  the hold        half a second on a camera's button opens them for that camera, and then
                  letting go is no press: the stick stays with the camera it had.  A short
                  press selects, as ever.  Where the button runs, clears, renames or stops a
                  camera, it does that however long it is held
  the popup       right under its button, the most used first.  A press beside it closes it
                  and nothing more: what is under it moves cameras.  But the E-STOP, and
                  another camera's button, work at the first press
  what goes out   a homing with the mount's own threshold and speed; from Config with those
                  that are in its boxes
  the borders     done since the mount was switched on, going on, failed, or none of these:
                  as the mount has it, whoever asked for it.  One that an E-STOP breaks off
                  says nothing at all, and must not flash for ever
  Ref 0/0         asks first when it would move the aim of subjects that are taught

Skips cleanly without PyQt6.  Run directly, or via tools/run_tests.sh.
"""
import logging
import os
import pathlib
import struct
import sys
import tempfile
import types

REPO = pathlib.Path(__file__).resolve().parent.parent
try:
    import PyQt6  # noqa: F401
except ImportError:
    print("no PyQt6 — skipping the homing buttons in the PC app.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

HOME = pathlib.Path(tempfile.mkdtemp(prefix="homebtns-"))
os.environ["HOME"] = os.environ["USERPROFILE"] = str(HOME)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(REPO / "pc_app"))

from PyQt6.QtCore import QEventLoop, QPoint, Qt, QTimer
from PyQt6.QtGui import QContextMenuEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QGroupBox, QLabel, QPushButton

from comms.bridge import Bridge
from comms.homing import ENDS_S, STARTS_S, Homed, Homing
from comms.mount_manager import MountManager
from comms import locations
from comms.protocol import (HUB_SENTINEL, MAX_SUBJECTS, Axis, Cmd, MountFlag, MountState, PacketReader,
                            build_packet)
from config import mount_config
from config.mount_config import AppConfig
from config.position_store import PositionStore
from motion import joystick
from ui import main_window, ui_scale
from ui.widgets import home_panel
from ui.widgets.home_panel import CamButton, HomeButtons
from ui.widgets.home_panel import BORDER_FAILED
from ui.widgets.position_grid import BORDER_AT, BORDER_EMPTY, BORDER_FLASH_A, BORDER_FLASH_B

ZOOM, SLIDER = Axis.ZOOM, Axis.SLIDER
wrong = []                                                   # in a slot, where nobody else would see it
sys.excepthook = lambda *a: (wrong.append(a[1]), sys.__excepthook__(*a))

# ---------------------------------------------------------------------------
print("1. What is homed, from what a mount says:")
now = [100.0]
h = Homing(clock=lambda: now[0])
assert h.of(1, ZOOM) == Homed.NOT, "before a word from it"
h.limits(1, ZOOM, 0, 9000)
assert h.of(1, ZOOM) == Homed.NOT, "the travel it found last, kept over a power cut, is no homing"
h.asked(1, ZOOM); h.asked(1, SLIDER)
assert (h.of(1, ZOOM), h.of(1, SLIDER), h.of(2, ZOOM)) == (Homed.RUNNING, Homed.RUNNING, Homed.NOT)
h.complete(1, ZOOM)
assert (h.of(1, ZOOM), h.of(1, SLIDER)) == (Homed.YES, Homed.RUNNING), "the slider's turn comes after the zoom's"
h.limits(1, ZOOM, 310, 9000)
assert h.of(1, ZOOM) == Homed.YES
h.complete(1, SLIDER)
assert h.of(1, SLIDER) == Homed.YES
h.limits(5, SLIDER, -8000, -300)                 # one whose home end is the other way
assert h.of(5, SLIDER) == Homed.YES, "homed before this app was started"
h.limits(1, ZOOM, 0, 9000)
assert h.of(1, ZOOM) == Homed.NOT, "it has restarted without going silent, as after an update, and is not homed any more"
h.asked(1, ZOOM); h.complete(1, ZOOM)
assert h.of(1, ZOOM) == Homed.YES, "grey for a moment, until its limits come"
print("   by its limits, and one after the other                     OK")

h.asked(3, ZOOM); h.complete(3, ZOOM); h.limits(3, ZOOM, 0, 9000)
assert h.of(3, ZOOM) == Homed.YES, "firmware from before 2026-12-22 leaves the home end at 0 after homing too"
h.asked(4, ZOOM); h.complete(4, ZOOM); h.limits(4, ZOOM, 0, 0)
assert h.of(4, ZOOM) == Homed.YES, "homed, and no limits to tell by"
for cam in (3, 4):
    h.forget(cam)
    assert h.of(cam, ZOOM) == Homed.NOT, "it may have been switched off while it was silent"
h.forget(1)
h.asked(1, ZOOM); h.complete(1, ZOOM); h.limits(1, ZOOM, 0, 9000)
assert h.of(1, ZOOM) == Homed.YES, "older firmware has been put on it since: its limits do not tell any more"
print("   older firmware, and an axis without limits: HOME_COMPLETE  OK")

h.complete(1, SLIDER)
h.asked(1, SLIDER); h.limits(1, SLIDER, 0, 0, ended=True)
assert h.of(1, SLIDER) == Homed.FAILED
h.complete(1, SLIDER)                            # which comes after one that failed as well
h.limits(1, SLIDER, 0, 0)
assert h.of(1, SLIDER) == Homed.FAILED, "the HOME_COMPLETE behind it makes it look homed"
h.asked(1, SLIDER)
assert h.of(1, SLIDER) == Homed.RUNNING
now[0] += STARTS_S + 0.1; h.over()
assert h.of(1, SLIDER) == Homed.NOT, "it was homed once; the last one failed, and this one never began"
h.asked(1, SLIDER)
h.limits(1, SLIDER, 300, 5000, ended=True)       # Find Limits
assert h.of(1, SLIDER) == Homed.YES, "a find homes it as well"
print("   one that failed, and Find Limits                           OK")

h = Homing(clock=lambda: now[0])
h.asked(1, ZOOM)
now[0] += STARTS_S - 0.1
assert not h.over() and h.of(1, ZOOM) == Homed.RUNNING, "it is given up while its command may still be on the way"
now[0] += 0.2
assert h.over() == {1} and h.of(1, ZOOM) == Homed.NOT and not h.over(), "one that never began goes on for ever"
h.asked(1, ZOOM); h.asked(1, SLIDER); h.asked(2, ZOOM)
for _ in range(60):
    now[0] += 1.0; h.at_it(1); h.at_it(2)
    assert not h.over(), "a long one is given up on the way"
now[0] += ENDS_S - 0.1; h.at_it(2)
assert not h.over()
now[0] += 0.2; h.at_it(2)
assert h.over() == {1} and h.of(2, ZOOM) == Homed.RUNNING, "one that an E-STOP broke off goes on for ever"
h.asked(1, SLIDER); h.forget(2)
assert h.of(2, ZOOM) == Homed.NOT and h.of(1, SLIDER) == Homed.RUNNING and not h.over()
h.forget(1)
h.asked(1, ZOOM); h.at_it(1); now[0] += 1.0; h.asked(1, ZOOM); now[0] += ENDS_S
assert h.over() == {1}, "the report on its first run makes it a new one, that has yet to begin"
print("   one that never began, one that was broken off              OK")

# ---------------------------------------------------------------------------
assert CamButton.HOLD_MS == 500, "half a second is what the manual says, and the web app and the display have"
assert HomeButtons.FLASH_MS == 500, "the positions flash at that rate"
CamButton.HOLD_MS, HomeButtons.FLASH_MS = 80, 60
Bridge.connect = Bridge.connect_tcp = lambda self, *a, **k: False
joystick._Reader.ensure_running = lambda self: None         # no process looking for controllers
mount_config.CONFIG_FILE = HOME / "config.json"              # not this PC's own settings



class Lines(logging.Handler):
    def __init__(self):
        super().__init__(); self.lines = []
    def emit(self, record): self.lines.append(record.getMessage())


said_in_log = Lines()
logging.getLogger("comms.mount_manager").addHandler(said_in_log)
logging.getLogger("comms.mount_manager").setLevel(logging.INFO)
logging.getLogger("comms.mount_manager").propagate = False

app = QApplication([])
app.setStyle("Fusion")
cfg = AppConfig(); cfg.numeric_keypad = False
bridge = Bridge()
mm = MountManager(bridge)
mm._hb_timer.stop()                                          # beat() does it
mm.UNACKED_LIMIT = 10 ** 9                                   # nobody acknowledges anything here
w = main_window.MainWindow(cfg, bridge, mm, PositionStore(), joystick.JoystickHandler())
w.showNormal(); w.setGeometry(0, 0, 1500, 900); w.show()
wire = []
bridge._transport, bridge._connected = types.SimpleNamespace(alive=True, write=wire.append), True
panel = w._home_panel
LEFT, RIGHT, PLAIN = Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier


def wait(ms):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()


def said(cam, cmd, payload=b""):
    rd = PacketReader(); rd.feed(build_packet(cam, cmd, payload))
    for p in rd.packets():
        mm._on_packet(p)
    app.processEvents()


flags = {c: MountFlag.HAS_SLIDER for c in range(1, 6)}


def status(cam, state=MountState.IDLE):
    said(cam, Cmd.STATUS, struct.pack(">BBBBHHBBB", state, flags[cam], 2, 2, 0b1111111111, 0, 0xFF, 0xFF, 0))


def limits(cam, slider, zoom):
    said(cam, Cmd.STATE_REPORT, struct.pack(">HHBBiiii", 0b1111111111, 0, 2, 2, *slider, *zoom))


def out(*cmds):
    """What has gone out of these commands since the last time: (camera, payload)."""
    rd = PacketReader()
    while not bridge._send_queue.empty():
        rd.feed(bridge._send_queue.get()[0])
    return [(p.mount_id, bytes(p.payload)) for p in rd.packets() if p.cmd in cmds]


def at(widget):
    return widget.mapTo(w, widget.rect().center())


def press(widget, ms=0, move=0, button=LEFT):
    """On the window, where that widget is to be seen, as a finger does it."""
    window, p = w.windowHandle(), at(widget)
    QTest.mousePress(window, button, PLAIN, p)
    if ms:
        wait(ms)
    if move:
        QTest.mouseMove(window, p + QPoint(move, 0)); QTest.mouseMove(window, p)
    QTest.mouseRelease(window, button, PLAIN, p)
    app.processEvents()


asked, answer = [], [False]


def yes_or_no(parent, title, text):
    asked.append((parent, title, text)); return answer[0]


home_panel.yes_or_no = yes_or_no
HELD = 160
hold = lambda widget, move=0: press(widget, HELD, move)
cam  = lambda n: w._cam_btns[n]
names = lambda: [b.text() for b in panel.findChildren(QPushButton) if not b.isHidden()]
button = lambda text: next(b for b in panel.findChildren(QPushButton) if b.text() == text and not b.isHidden())
place = lambda n, slot: w._grid._buttons[n, slot]


def shut():
    panel.hide(); app.processEvents()


for c in range(1, 6):
    status(c); limits(c, (0, 5000), (0, 9000))
wait(50); out()
assert w._active_mount == 1 and not panel.isVisible()

# ---------------------------------------------------------------------------
print("\n2. The hold:")
press(cam(2))
assert w._active_mount == 2 and not panel.isVisible(), "a short press does not just select the camera"
hold(cam(3), move=2)                                         # a finger is never quite still
assert panel.isVisible() and panel.cam == 3, "half a second on Cam 3 opens nothing"
assert w._active_mount == 2, "letting go after the hold selects the camera: the stick now drives it"
print("   opens them for that camera, which it does not select       OK")
shut(); wait(HELD)
assert not panel.isVisible() and w._active_mount == 2
QTest.mousePress(w.windowHandle(), LEFT, PLAIN, at(cam(4)))
QTest.mouseMove(w.windowHandle(), at(cam(4)) + QPoint(0, 300)); wait(HELD)
QTest.mouseRelease(w.windowHandle(), LEFT, PLAIN, at(cam(4)) + QPoint(0, 300)); app.processEvents()
assert not panel.isVisible() and w._active_mount == 2, "a finger that has slid off the button opens or selects something"


def menu(widget):
    """What a click with the right button ends in: on Windows after the release, elsewhere
    with the press."""
    spot = widget.rect().center()
    QApplication.sendEvent(widget, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, spot, widget.mapToGlobal(spot)))


menu(cam(4))
assert panel.isVisible() and panel.cam == 4 and w._active_mount == 2, "a click with the right button does not open them"
shut()
hold(cam(4)); press(cam(4), button=RIGHT); menu(cam(4))
assert panel.isVisible(), "Windows makes a right click of a long touch on top of it, and that closes them again"
shut()
print("   slid off it: nothing; the right button: the same           OK")

done = []
w._toggle_cam_run    = lambda n: done.append(("run", n))
w._clear_entire_bank = lambda n: done.append(("clear", n))
w._rename_cam        = lambda n: done.append(("rename", n))
w._stop_run          = lambda n: done.append(("stop", n))
for what, on, off in (("run", w._toggle_run_mode, w._toggle_run_mode), ("clear", w._toggle_clear_mode, w._exit_clear_mode),
                      ("rename", w._toggle_edit, w._toggle_edit),
                      ("stop", lambda: w._run_states[3].update(active=True), lambda: w._run_states[3].update(active=False))):
    done.clear(); on()
    hold(cam(3))
    assert done == [(what, 3)] and not panel.isVisible(), f"held where it would {what}: it did {done}, and the popup is {panel.isVisible()}"
    off()
print("   where the button does something else, it does that         OK")
del w._toggle_cam_run, w._clear_entire_bank, w._rename_cam, w._stop_run

mm._set_mount_online(5, connected=False, why="for this test"); app.processEvents()
hold(cam(5))
assert not panel.isVisible(), "a camera that is off can be told to home"
status(5)
hold(cam(5)); assert panel.isVisible() and panel.cam == 5
mm._set_mount_online(4, connected=False, why="for this test"); app.processEvents()
assert panel.isVisible(), "another camera going off closes it"
mm._set_mount_online(5, connected=False, why="for this test"); app.processEvents()
assert not panel.isVisible(), "it stays open for a camera that is not there any more"
status(4); status(5)
print("   not for a camera that is off, or goes off                  OK")

# ---------------------------------------------------------------------------
print("\n3. The popup:")
for n in range(1, 6):
    hold(cam(n))
    r = panel.geometry()
    b = cam(n).mapTo(panel.parentWidget(), QPoint(0, 0))
    stop = w._estop_btn.mapTo(panel.parentWidget(), QPoint(0, 0))
    assert names() == ["Home Zoom", "Home Slider", "Ref 0/0"], f"{names()}: the most used comes first"
    assert 0 < r.top() - (b.y() + cam(n).height()) <= 12 and abs(r.center().x() - (b.x() + cam(n).width() // 2)) <= 2, \
        f"cam {n}: at {r}, and its button ends at {b.y() + cam(n).height()}"
    assert panel.parentWidget().rect().contains(r) and r.bottom() < stop.y(), f"cam {n}: {r} covers the E-STOP or leaves the window"
    ys = [x.mapTo(panel, QPoint(0, 0)).y() for x in map(button, names())]
    assert ys == sorted(ys) and all(button(t).height() >= ui_scale.px(70) and button(t).width() >= ui_scale.px(190) for t in names()), ys
    shut()
print("   under its button; Zoom, Slider, Ref 0/0                    OK")

out()
hold(cam(3)); out(Cmd.GET_STATE)
press(place(1, 6))
assert not panel.isVisible() and out(Cmd.GOTO_SLOT) == [], "a tap beside it, to close it, sends a camera to a position"
press(place(1, 6))
assert out(Cmd.GOTO_SLOT), "and the next one does nothing either"
hold(cam(3)); press(cam(3))
assert not panel.isVisible() and w._active_mount == 2, "its own button closes it, and nothing more"
print("   a press beside it closes it, and does nothing else         OK")
hold(cam(3)); wire.clear()
QTest.mousePress(w.windowHandle(), LEFT, PLAIN, at(w._estop_btn))
assert [p[6] for p in wire] == [Cmd.E_STOP], "with the popup open the E-STOP does not work at the first press"
QTest.mouseRelease(w.windowHandle(), LEFT, PLAIN, at(w._estop_btn)); app.processEvents()
assert [p[6] for p in wire] == [Cmd.E_STOP] and not panel.isVisible()
hold(cam(3))
assert cam(3).toolTip() == "" and cam(4).toolTip() != "", "what the button can do is written over the popup"
press(cam(4))
assert not panel.isVisible() and w._active_mount == 4, "another camera's button does not select it at the first press"
assert cam(3).toolTip() == cam(4).toolTip()
hold(cam(3)); hold(cam(1))
assert panel.isVisible() and panel.cam == 1 and w._active_mount == 4, "from one camera's popup to another's takes two holds"
shut()
print("   but the E-STOP and the other cameras' buttons work         OK")
hold(cam(3)); w.resize(1400, 900); app.processEvents()
assert not panel.isVisible(), "the button has moved away from under it"
w.resize(1500, 900); app.processEvents()


def location(name, *cams):
    """CMD_LOCATION, as firmware/shared/locations.h has it: this PC's, with these cameras."""
    said(HUB_SENTINEL, Cmd.LOCATION, bytes([0, 1, 1, locations.SWITCHER_NONE, 0, 0, 0, 0, 0, 0]) + bytes(cams)
         + struct.pack(">5H", 1, 2, 3, 4, 5) + name.encode())


hold(cam(3)); location("Foyer", 6, 7, 8, 9, 10)
assert not panel.isVisible() and list(w._cam_btns) == [6, 7, 8, 9, 10], (panel.isVisible(), list(w._cam_btns))
flags_3 = MountFlag.HAS_SLIDER | MountFlag.REF_SET
said(3, Cmd.STATUS, struct.pack(">BBBBHHBBB", 0, flags_3, 2, 2, 0, 0, 0xFF, 0xFF, 0)); said(3, Cmd.HOME_COMPLETE, bytes([ZOOM]))
for c in range(6, 11):
    flags[c] = MountFlag.HAS_SLIDER; status(c)
hold(cam(8))
assert panel.isVisible() and panel.cam == 8
shut(); location("Hall", 1, 2, 3, 4, 5); mm._homing.forget(3); status(3)
assert not wrong, f"after a change of the location: {wrong}"
print("   it goes with a resize, and with a change of the location   OK")

# ---------------------------------------------------------------------------
print("\n4. What goes out:")
out()
hold(cam(3))
assert out(Cmd.GET_STATE) == [(3, b"")], "it is not asked how it stands"
press(button("Home Zoom")); press(button("Home Slider")); press(button("Ref 0/0"))
assert panel.isVisible(), "it closes after a press, with the next one to come"
assert out(Cmd.FIND_HOME, Cmd.SET_REF) == [(3, bytes([ZOOM])), (3, bytes([SLIDER])), (3, b"\xff")], \
    "the mount goes by its own threshold and speed, and 0xFF is 0/0"
assert [x for x in said_in_log.lines if x.startswith("ASKED cam3")][-2:] == [
    f"ASKED cam3 to home: {a}, with its own threshold and speed" for a in ("zoom", "slider")], said_in_log.lines[-4:]
assert all(b.focusPolicy() == Qt.FocusPolicy.NoFocus for b in panel.findChildren(QPushButton)), "Enter or the space bar presses it once more"
print("   the axis alone, and 0/0                                    OK")
said(3, Cmd.HOME_COMPLETE, bytes([ZOOM]))
assert out(Cmd.GET_STATE) == [(3, b"")], "homing moves its limits, and nobody asks where they are now"
print("   and after a homing, where its limits are now               OK")
said(3, Cmd.HOME_COMPLETE, bytes([SLIDER])); shut()

def subjects(cam, *taught):
    mm.state(cam).subjects = [types.SimpleNamespace(valid=i in taught) for i in range(MAX_SUBJECTS)]


assert not asked, "it asks where nothing is taught"
subjects(3, 0, 4); hold(cam(3)); out()
press(button("Ref 0/0"))
assert out(Cmd.SET_REF) == [(3, b"\xff")] and not asked, "it has no reference, so it has restarted, and its subjects are gone"
flags[3] |= MountFlag.REF_SET; status(3)
press(button("Ref 0/0"))
assert out(Cmd.SET_REF) == [] and len(asked) == 1 and asked[0][0] is w and "2 subjects" in asked[0][2], (asked, "No, and it is set all the same")
answer[0] = True; press(button("Ref 0/0"))
assert out(Cmd.SET_REF) == [(3, b"\xff")]
shut(); asked.clear(); flags[4] |= MountFlag.REF_SET; status(4); hold(cam(4)); out(); press(button("Ref 0/0"))
assert out(Cmd.SET_REF) == [(4, b"\xff")] and not asked, "it asks where there is nothing to lose"
flags[4] = MountFlag.HAS_SLIDER; status(4)
print("   with subjects taught, 0/0 only after a question            OK")
shut()

# ---------------------------------------------------------------------------
print("\n5. The borders:")
GREY, GREEN, RED = BORDER_EMPTY.lower(), BORDER_AT.lower(), BORDER_FAILED.lower()
YELLOW, DARK = BORDER_FLASH_A.lower(), BORDER_FLASH_B.lower()


def edge(b):
    """By the picture: a little in from its left end, half way down."""
    return b.grab().toImage().pixelColor(2, b.height() // 2).name()


def borders():
    app.processEvents()
    return [edge(button(t)) for t in ("Home Zoom", "Home Slider", "Ref 0/0")]


def flashes(b):
    seen = set()
    for _ in range(8):
        seen.add(edge(b)); wait(35)
    return seen == {YELLOW, DARK}


t = [500.0]


def clock():
    t[0] += 0.001                                            # no two things at the same time
    return t[0]


mm._homing._clock = clock


def beat(seconds, **state):
    """So much later, and the app's own look at things that it takes each second."""
    for _ in range(seconds):
        t[0] += 1.0
        for c in range(1, 6):
            status(c, state.get(f"cam{c}", MountState.IDLE))
        mm._heartbeat()
    app.processEvents()


beat(1)
hold(cam(2))
assert borders() == [GREY] * 3, f"nothing has been done yet: {borders()}"
limits(2, (300, 5000), (0, 9000)); assert borders() == [GREY, GREEN, GREY], borders()
limits(2, (0, 5000), (300, 9000)); assert borders() == [GREEN, GREY, GREY], "homed before this app was started"
limits(2, (0, 5000), (0, 9000));   assert borders() == [GREY] * 3
press(button("Home Zoom")); status(2, MountState.FINDING_LIMITS)
assert flashes(button("Home Zoom")) and edge(button("Home Slider")) == GREY, "a homing that goes on does not flash, or another one does"
said(2, Cmd.HOME_COMPLETE, bytes([ZOOM]))
assert borders() == [GREEN, GREY, GREY], borders()
limits(2, (0, 5000), (310, 9000)); status(2)
assert borders() == [GREEN, GREY, GREY] and w._status_label.text() == "Cam 2 Zoom: homed", (borders(), w._status_label.text())
flags[2] |= MountFlag.REF_SET; status(2); said(2, Cmd.REF_CONFIRMED, struct.pack(">ff", 0.0, 0.0))
assert borders() == [GREEN, GREY, GREEN] and w._status_label.text() == "Cam 2: reference set", (borders(), w._status_label.text())
wait(150)
assert not panel._buttons._flash.isActive(), "it goes on flashing nothing"
print("   grey, flashing yellow, green                               OK")

press(button("Home Slider")); beat(3, cam2=MountState.FINDING_LIMITS)
said(2, Cmd.LIMITS_FOUND, struct.pack(">Bii", SLIDER, 0, 0))
no_limits = w._status_label.text()
said(2, Cmd.HOME_COMPLETE, bytes([SLIDER])); limits(2, (0, 0), (310, 9000)); status(2)
assert borders() == [GREEN, RED, GREEN], f"it found no end stop: {borders()}"
assert w._status_label.text() == no_limits != "" and "homed" not in no_limits, "the reason is written over"
press(button("Home Slider")); said(2, Cmd.HOME_COMPLETE, bytes([SLIDER]))
assert borders()[1] == GREEN, "the next one went well"
print("   red when it found no end, and why is in the status line    OK")

out(); press(button("Home Zoom")); press(button("Home Slider")); beat(4)
assert flashes(button("Home Zoom")), "given up while the command may still be on its way"
beat(10, cam2=MountState.FINDING_LIMITS)
assert flashes(button("Home Zoom")) and flashes(button("Home Slider")), "a long one is given up on the way"
said(2, Cmd.HOME_COMPLETE, bytes([ZOOM])); beat(1)
assert flashes(button("Home Slider")), "between one axis and the other it is at neither"
beat(2, cam2=MountState.FINDING_LIMITS); said(2, Cmd.HOME_COMPLETE, bytes([SLIDER]))
assert borders() == [GREEN] * 3
press(button("Home Zoom")); beat(5, cam2=MountState.FINDING_LIMITS); out()
beat(1); assert flashes(button("Home Zoom"))                  # an E-STOP: only its state says so
told = []; mm.homing_changed.connect(told.append)
beat(1)
mm.homing_changed.disconnect(told.append)
assert told == [2], f"that it is over is not said: {told}"
assert out(Cmd.GET_STATE) == [(2, b"")] and borders()[0] != YELLOW and not flashes(button("Home Zoom"))
limits(2, (0, 0), (310, 9000))
assert borders()[0] == GREEN, f"broken off, with the limits it had: {borders()}"
limits(1, (0, 5000), (0, 9000)); shut(); hold(cam(1))
press(button("Home Zoom")); beat(5, cam1=MountState.FINDING_LIMITS); beat(3)
assert borders()[0] == GREY, f"broken off before it was ever homed: {borders()}"
press(button("Home Slider")); beat(8)
assert borders()[1] == GREY, "one that the mount never began goes on for ever"
print("   and none that an E-STOP broke off, or that never began     OK")

said(1, Cmd.FIND_RUN, struct.pack(">BBBBBBHHiiiiiHIIHHHHi", ZOOM, 1, 0, 1, 2, 5, 180, 70, 20000, 19000, 300, 290, 10,
                                  900, 1200, 900, 0, 60, 200, 0, 0))
status(1, MountState.FINDING_LIMITS)
assert flashes(button("Home Zoom")), "one that a phone has asked for does not show"
said(1, Cmd.HOME_COMPLETE, bytes([ZOOM]))
assert borders()[0] == GREEN
print("   whoever asked for it                                       OK")
mm._set_mount_online(1, unresponsive=True, why="for this test"); app.processEvents()
assert mm.homed(1, ZOOM) == Homed.YES, "it is heard all the time, and has not been off"
mm._set_mount_online(1, connected=False, unresponsive=False, why="for this test"); app.processEvents()
status(1); hold(cam(1))
assert borders()[0] == GREY, "it may have been switched off, and is shown as homed"
shut()

flags[4] = 0; status(4); hold(cam(4))
assert [button(x).isEnabled() for x in ("Home Zoom", "Home Slider", "Ref 0/0")] == [True, False, True], "there is no slider on this one"
flags[4] = MountFlag.HAS_SLIDER; status(4)
assert button("Home Slider").isEnabled()
mm.state(4).last_config_report = types.SimpleNamespace(lanc_zoom=True)
panel._buttons._refresh(4)
assert not button("Home Zoom").isEnabled() and button("Home Slider").isEnabled(), "a zoom over LANC has nothing to home"
mm.state(4).last_config_report = None; shut()
print("   what a mount has not got can not be pressed                OK")

# ---------------------------------------------------------------------------
print("\n6. Config, first page:")
out(); w._open_config(); app.processEvents()
dlg = w._config_dlg
assert sorted(out(Cmd.GET_STATE)) == [(c, b"") for c in range(1, 6)], "the mounts are not asked how they stand"
dlg.resize(dlg.minimumSize()); app.processEvents()
page = dlg._tabs.widget(0)
assert dlg._tabs.currentIndex() == 0 and dlg._tabs.tabText(0) == "General"
view = page.viewport()
spot = lambda x: x.mapTo(view, QPoint(0, 0))
first = min(page.findChildren(QGroupBox), key=lambda g: spot(g).y())
assert first.title() == "Homing && Reference" and first.isAncestorOf(dlg._ops_grid), f"the page begins with {first.title()}"
btns = dlg._ops_grid.findChildren(QPushButton)
assert len(btns) == 15 and all(view.rect().contains(b.geometry().translated(spot(dlg._ops_grid))) for b in btns), \
    "not all fifteen are to be seen without scrolling, in the smallest window there is"
rows = {}
for b in btns:
    rows.setdefault(spot(b).y(), []).append(b)
rows = [sorted(r, key=lambda b: spot(b).x()) for _, r in sorted(rows.items())]
assert [[b.text() for b in r] for r in rows] == [["Home"] * 5, ["Home"] * 5, ["Ref"] * 5], rows
heads = sorted((spot(x).y(), spot(x).x(), x.text()) for x in dlg._ops_grid.findChildren(QLabel))
assert [x for *_, x in heads if x.startswith("Cam")] == [f"Cam {c}" for c in range(1, 6)]
assert [x for *_, x in heads if not x.startswith("Cam")] == ["Home Zoom", "Home Slider", "Ref 0/0"], heads
print("   all fifteen at the top; Zoom, Slider, Ref 0/0              OK")
rows[0][1].click(); rows[1][3].click(); rows[2][4].click()
assert out(Cmd.FIND_HOME, Cmd.SET_REF) == [(2, bytes([ZOOM, 70])), (4, bytes([SLIDER, 40])), (5, b"\xff")], \
    "from here with what is in the boxes of that camera's page"
status(2, MountState.FINDING_LIMITS); status(4, MountState.FINDING_LIMITS)
assert flashes(rows[0][1]) and flashes(rows[1][3])
said(2, Cmd.HOME_COMPLETE, bytes([ZOOM])); said(4, Cmd.LIMITS_FOUND, struct.pack(">Bii", SLIDER, 0, 0))
app.processEvents()
assert (edge(rows[0][1]), edge(rows[1][3]), edge(rows[2][1]), edge(rows[0][4])) == (GREEN, RED, GREEN, GREY)
print("   their borders are those of the popup                       OK")
asked.clear(); answer[0] = False; rows[2][2].click()
assert out(Cmd.SET_REF) == [] and asked[0][0] is dlg, "and 0/0 asks here as well"
dlg.reject(); app.processEvents()
status(3); said(3, Cmd.HOME_COMPLETE, bytes([ZOOM]))         # nothing of the window that was closed is told
print("   0/0 asks here as well; and closed, it is gone              OK")
assert not wrong, wrong

print("\nALL CHECKS PASSED")
sys.stdout.flush()
os._exit(0)
