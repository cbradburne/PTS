"""The E-STOP in the PC app's main window works on the first press, whatever is open.

A modal window takes every click from the window behind it.  With Find Limits open the
E-STOP was in plain sight and did nothing, on the bench on 2026-12-23, while a zoom motor
ran on into the end of its lens.  The same went for a position's name being typed, every
question, choosing a file, and the camera's Advanced window.

This starts the app's whole main window, joined to nothing, opens each of them the way
the app does, and clicks where the E-STOP is.  The click goes to whichever window is on
top there and Qt decides whether that one may have it, as with a real mouse.  What
counts is the packet that leaves the PC: one for each press.  Every time it clicks twice:
in the middle of the E-STOP, and in the very corner of the window, where a pointer comes
to rest that is thrown there in a hurry.

  on top      the E-STOP that takes over is exactly where the real one is, also once the
              window has moved or a second one has opened over the first, and is gone
              with the last of them
  typing      goes on where it was, and Enter there is not a press
  a list      pulled down gets the click that closes it, and on a Mac nobody else does.
              On the E-STOP it is a press, and just one where Qt would pass it on as well.
              A click elsewhere, or a choice from the list, is none
  the log     tells of every press, and says so when it could not be sent
  questions   are Qt's own windows, never the Mac's, which let no other window have a
              click

Skips cleanly without PyQt6.  Run directly, or via tools/run_tests.sh.
"""
import json
import logging
import os
import pathlib
import re
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
APP = REPO / "pc_app"

# ---- The questions, by the source ----------------------------------------------
# single_instance.py asks before there is a main window to block.
OWN = re.compile(r"QMessageBox\s*\(|QMessageBox\.(question|warning|information|critical|about)\s*\(|Q(Color|Font)Dialog\s*[.(]")
for path in sorted(APP.rglob("*.py")):
    if path.name in ("ask.py", "single_instance.py") or "tests" in path.parts:
        continue
    src = path.read_text(encoding="utf-8")
    for m in OWN.finditer(src):
        raise AssertionError(f"{path.relative_to(REPO)}:{src[:m.start()].count(chr(10)) + 1} opens a window that may be the "
                             f"system's own, where the E-STOP is dead: {m[0]!r}.  Ask through ui/ask.py")
    for m in re.finditer(r"QFileDialog\.get\w+\((?:[^()]|\([^()]*\))*\)", src):
        assert "DontUseNativeDialog" in m[0], f"{path.relative_to(REPO)}: a file window of the system's own: {m[0][:80]!r}"

try:
    import PyQt6  # noqa: F401
except ImportError:
    print("no PyQt6 — skipping the main window.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

# ---- The app, joined to nothing ------------------------------------------------
HOME = pathlib.Path(tempfile.mkdtemp(prefix="estop-"))
(HOME / "screen.json").write_text(json.dumps({"screens": [{
    "name": "big", "x": 0, "y": 0, "width": 1920, "height": 1200, "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": 1}]}))
os.environ["HOME"] = os.environ["USERPROFILE"] = str(HOME)
os.environ["QT_QPA_PLATFORM"] = f"offscreen:configfile={HOME / 'screen.json'}"
sys.path.insert(0, str(APP))

from PyQt6.QtCore import QEventLoop, QPoint, Qt, QTimer
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit, QMessageBox

from comms.bridge import Bridge
from comms.mount_manager import MountManager
from comms.protocol import Axis, MOUNT_BROADCAST, pkt_e_stop
from config import mount_config
from config.mount_config import AppConfig
from config.position_store import PositionStore
from motion import joystick
from ui import main_window, virtual_keyboard
from ui.ask import message_box, yes_or_no
from ui.dialogs.camera_advanced_dialog import CameraAdvancedDialog
from ui.dialogs.config_dialog import ConfigDialog
from ui.dialogs.focus_trial_dialog import FocusTrialDialog
from ui.widgets.estop_button import EStopButton

asked = []
Bridge.connect = lambda self, *a, **k: bool(asked.append(a))
Bridge.connect_tcp = lambda self, *a, **k: bool(asked.append(a))
joystick._Reader.ensure_running = lambda self: None         # no process looking for controllers
mount_config.CONFIG_FILE = HOME / "config.json"              # not this PC's own settings


class Wire:
    """Stands for the link, and keeps what is written to it."""
    alive = True

    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(bytes(data))


def stops():
    """E-STOPs that have left the PC.  (The count in a packet makes no two alike.)"""
    want = pkt_e_stop(MOUNT_BROADCAST)
    return sum(1 for p in wire.sent if len(p) == len(want) and p[3] == want[3] and p[6] == want[6])


class Keep(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, r):
        self.lines.append((r.levelname, r.getMessage()))


log = Keep()
logging.getLogger("comms").addHandler(log)
logging.getLogger("comms").setLevel(logging.INFO)

app = QApplication([])
app.setStyle("Fusion")
bridge = Bridge()
wire = Wire()
mm = MountManager(bridge)
w = main_window.MainWindow(AppConfig(), bridge, mm, PositionStore(), joystick.JoystickHandler())
w.showNormal()
w.setGeometry(60, 40, 1500, 900)
w.show()
bridge._transport, bridge._connected = wire, True
real, guard = w._estop_btn, w._estop_guard


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def place(b):
    at = b.mapToGlobal(QPoint(0, 0))
    return at.x(), at.y(), b.width(), b.height()


failed = []


def press(what, blocked):
    """Two clicks where the E-STOP is, on whichever window is on top there."""
    assert real.mapTo(w, real.rect().bottomRight()) == w.rect().bottomRight(), "the E-STOP does not reach the corner of the window"
    press_at(what, blocked, real.rect().center())
    press_at(f"{what}, in the corner", blocked, real.rect().bottomRight())


def press_at(what, blocked, spot):
    wait(260)                                   # it looks for windows ten times a second
    top = QApplication.activeModalWidget()
    if blocked:
        other = [b for b in QApplication.topLevelWidgets() if isinstance(b, EStopButton) and b.isVisible()]
        assert top is not None, f"{what}: nothing blocks the main window, so this shows nothing"
        assert len(other) == 1, f"{what}: {len(other)} E-STOPs over the blocked one"
        assert place(other[0]) == place(real), f"{what}: the E-STOP that works is at {place(other[0])}, the one to be seen at {place(real)}"
        paint = other[0].grab().toImage().pixelColor(spot).alpha()
        assert paint > 0, f"{what}: nothing is painted there, so the click goes to the window below"
        assert (paint == 255) if spot == real.rect().center() else (paint < 4), f"{what}: it is painted there with alpha {paint}"
    else:
        assert top is None, f"{what}: {type(top).__name__} is still open"
    g, n = real.mapToGlobal(spot), stops()
    window = QGuiApplication.topLevelAt(g)
    assert window is not None, f"{what}: there is no window where the E-STOP is, at {g.x()}, {g.y()}"
    QTest.mousePress(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, window.mapFromGlobal(g))
    wait(20)
    sent = stops() - n                          # before the finger comes off again
    assert QApplication.activePopupWidget() is None, f"{what}: the E-STOP was pressed, and the list is still down"
    QTest.mouseRelease(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, window.mapFromGlobal(g))
    wait(20)
    assert sent == 1, f"{what}: the E-STOP was pressed, and {sent} went out"
    assert stops() - n == 1, f"{what}: one press, {stops() - n} E-STOPs"


def during(opens, *then):
    """Runs `then` while the window that `opens` opens is up.  It has a loop of its own,
    in which an AssertionError would end the program without a word."""
    def run():
        try:
            for f in then:
                f()
        except AssertionError as e:
            failed.append(e)
        finally:
            while QApplication.activeModalWidget() is not None:
                QApplication.activeModalWidget().reject()
    QTimer.singleShot(150, run)
    opens()
    if failed:
        raise failed[0]


def shut():
    QApplication.activeModalWidget().reject()


wait(300)
assert w.isVisible() and place(real)[2] > 100, "the main window did not come up"
press("nothing open", False)

# ---- Config, and what opens over it ---------------------------------------------
w._open_config()
config = next(x for x in QApplication.topLevelWidgets() if isinstance(x, ConfigDialog))
press("Config", False)


def moved():
    was = place(real)
    w.move(w.x() + 90, w.y() + 60)
    wait(20)
    assert place(real) != was, "the window did not move"
    press("Find Limits, and the window has moved", True)


def over_it():
    popup = QApplication.activeModalWidget()
    during(lambda: yes_or_no(popup, "Really?", "A question over Find Limits"),
           lambda: press("a question over Find Limits", True))


# `during` closes everything that is modal, so what goes on afterwards has its own turn.
during(lambda: config._open_find_limits(1, Axis.ZOOM), lambda: press("Find Limits", True), moved)
press("Find Limits closed", False)
during(lambda: config._open_find_limits(1, Axis.SLIDER), over_it)
during(lambda: yes_or_no(config, "Load Names", "Send this set to the hub?"), lambda: press("a question over Config", True))

# ---- A list pulled down ----------------------------------------------------------
lists = [c for c in config.findChildren(QComboBox) if c.isVisible() and c.count() > 1]
assert lists, "Config has no list to pull down"
pulled = lists[0]


def click(at):
    # A click outside the app goes to the list too, wherever it is.
    window = QGuiApplication.topLevelAt(at) or QApplication.activePopupWidget().windowHandle()
    QTest.mouseClick(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, window.mapFromGlobal(at))
    wait(30)


for spot in (real.rect().center(), real.rect().bottomRight()):
    pulled.showPopup()
    popup = pulled.view().window()
    press_at("a list pulled down in Config", False, spot)
    # Off screen Qt passes no click on, so this is all there is to be seen of it here.
    assert popup.testAttribute(Qt.WidgetAttribute.WA_NoMouseReplay), "a list pulled down in Config: one press would be two E-STOPs, except on a Mac"
for what, at in (("beside the E-STOP", w.mapToGlobal(QPoint(5, 5))), ("outside the app", QPoint(1915, 1195)), ("on the list", None)):
    pulled.setCurrentIndex(0)
    pulled.showPopup()
    wait(260)
    view, n = pulled.view(), stops()
    click(at or view.viewport().mapToGlobal(view.visualRect(view.model().index(1, 0)).center()))
    assert QApplication.activePopupWidget() is None, f"a click {what}, and the list is still down"
    assert stops() == n, f"a click {what} with the list down was an E-STOP"
    assert pulled.currentIndex() == (0 if at else 1), f"a click {what} chose number {pulled.currentIndex()}"
config.reject()
wait(50)


# ---- The main window's own -------------------------------------------------------
def typed():
    QApplication.activeModalWidget().activateWindow()
    wait(50)
    edit = QApplication.focusWidget()
    assert isinstance(edit, QLineEdit), f"typing goes to {type(edit).__name__}"
    press("typing a name", True)
    assert QApplication.focusWidget() is edit, f"the E-STOP took the typing away: it goes to {type(QApplication.focusWidget()).__name__}"
    n = stops()
    QTest.keyClicks(edit, "Lectern")
    assert edit.text().endswith("Lectern"), f"typed Lectern, it says {edit.text()!r}"
    QTest.keyClick(edit, Qt.Key.Key_Return)
    assert stops() == n, "Enter in the name was an E-STOP"


during(lambda: virtual_keyboard.get_text(w, "Edit Label", "Label:", ""), typed)
during(lambda: yes_or_no(w, "Delete slot?", "Clear it?"), lambda: press("a question", True))
during(lambda: w._on_pair_conflict(type("C", (), {"cam": 2, "new_mac": bytes(6), "old_mac": bytes(6)})()),
       lambda: press("a pairing conflict", True))
during(lambda: CameraAdvancedDialog(mm, w, mount_id=1).exec(), lambda: press("the camera's Advanced window", True))
plain = QDialog(w)
during(plain.exec, lambda: press("any other window", True))

# Camera Control and its Focus trial stay open during a show.
w._open_camera_control()
press("Camera Control", False)
w._cc_dialog._open_focus_trial()
trial = next(x for x in QApplication.topLevelWidgets() if isinstance(x, FocusTrialDialog))
assert trial.isVisible()
press("the Focus trial", False)
w._cc_dialog.reject()
press("the Focus trial, and Camera Control has gone", False)
assert trial.isVisible(), "the Focus trial went with Camera Control"
trial.close()

press("everything closed", False)
wait(120)
assert not [b for b in QApplication.topLevelWidgets() if isinstance(b, EStopButton) and b.isVisible()], "an E-STOP is left over"

# ---- The answers to a question --------------------------------------------------
assert message_box(w).testOption(QMessageBox.Option.DontUseNativeDialog), "on a Mac the question would be the system's own window"
for button, want in ((QMessageBox.StandardButton.Yes, True), (QMessageBox.StandardButton.No, False), (None, False)):
    said = []

    def answer():
        box = QApplication.activeModalWidget()
        box.reject() if button is None else QTest.mouseClick(box.button(button), Qt.MouseButton.LeftButton)
    QTimer.singleShot(120, answer)
    said.append(yes_or_no(w, "Delete slot?", "Clear it?"))
    assert said == [want], f"{button} to a question: {said}"

# ---- The log ---------------------------------------------------------------------
told = [t for _, t in log.lines if t.startswith("E-STOP")]
assert len(told) == stops() and set(told) == {"E-STOP sent to every mount"}, f"{stops()} E-STOPs, the log has {len(told)}: {set(told)}"
log.lines.clear()
mm.send_e_stop(3)
assert ("INFO", "E-STOP sent to cam3") in log.lines, f"an E-STOP to one mount: {log.lines}"
log.lines.clear()
wire.alive, n = False, len(wire.sent)
press_at = real.rect().center()
QTest.mouseClick(real, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, press_at)
told = [l for l in log.lines if "E-STOP" in l[1]]
assert len(wire.sent) == n and told == [("WARNING", "E-STOP pressed, but NOT SENT to every mount: no connection to the hub")], f"with no link: {told}"

print("the E-STOP goes out on the first press, whatever is open,")
print("   and from the very corner of the window too                    OK")
print("the one that takes over is on top of it exactly, and then gone   OK")
print("typing goes on; a list closed on the E-STOP counts, once          OK")
print("every press is in the log, sent or not                           OK")
print("\nALL CHECKS PASSED")
sys.stdout.flush()
os._exit(0)                                     # no window left to take down
