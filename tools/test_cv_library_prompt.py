"""CV Track says what it is missing and installs it, and a click on a person never does nothing.

  1. The question, in the app's whole main window joined to nothing: not modal, so the
     E-STOP works; Install, Not now, closing it at any time, a failure, Windows.
  2. The CV window with an OpenCV that has no trackers says so, and at a click as well.

What pip does then is test_cv_libraries.py; here somebody stands in for it.  Skips
without PyQt6 or cv2.  Run directly, or via tools/run_tests.sh.
"""
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
APP = REPO / "pc_app"
if not all(importlib.util.find_spec(m) for m in ("PyQt6", "cv2", "numpy")):      # not loaded: the app has to do that
    print("no PyQt6 or no cv2: skipping the windows.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

# ---- The app, joined to nothing ----------------------------------------------------
HOME = pathlib.Path(tempfile.mkdtemp(prefix="cvlib-app-"))
(HOME / "screen.json").write_text(json.dumps({"screens": [{
    "name": "big", "x": 0, "y": 0, "width": 1920, "height": 1200, "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": 1}]}))
os.environ["HOME"] = os.environ["USERPROFILE"] = str(HOME)
os.environ["QT_QPA_PLATFORM"] = f"offscreen:configfile={HOME / 'screen.json'}"
sys.path.insert(0, str(APP))

import numpy as np
from PyQt6.QtCore import QEventLoop, QPoint, Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton

from comms.bridge import Bridge
from comms.mount_manager import MountManager
from comms.protocol import MOUNT_BROADCAST, pkt_e_stop
from config import mount_config
from config.mount_config import AppConfig
from config.position_store import PositionStore
from cv import libraries as lib
from motion import joystick
from ui import main_window
from ui.dialogs import library_dialog

Bridge.connect = lambda self, *a, **k: False
Bridge.connect_tcp = lambda self, *a, **k: False
joystick._Reader.ensure_running = lambda self: None
mount_config.CONFIG_FILE = HOME / "config.json"


class Wire:
    alive = True

    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(bytes(data))


SAYS = "Downloading opencv_contrib_python-4.13.0.92-cp37-abi3-manylinux2014_x86_64.manylinux_2_17_x86_64.whl (52.0 MB)"


class Pip:
    """Stands for Install.  `ends` is how it will end, once it is told to."""
    made = []

    def __init__(self, get):
        self.get, self.state, self.why, self.command = get, lib.RUNNING, "", ""
        self.library, self.says = (lib.OPENCV, SAYS) if get else ("", "")
        self.ends = None
        Pip.made.append(self)

    def look(self):
        if self.ends:
            self.state, self.why = self.ends[:2]
            self.command = "".join(self.ends[2:])
            if self.state == lib.DONE and self.get:
                pc["missing"], pc["opencv"] = [], ("4.13.0.92", True)
        return self.state


pc = {"missing": [lib.OPENCV], "opencv": ("4.13.0.92", False), "in use": False}
lib.missing = lambda: list(pc["missing"])
lib.opencv = lambda: pc["opencv"]
lib.in_use = lambda: pc["in use"]
lib.Install = Pip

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
assert "cv2" not in sys.modules, "the main window loads cv2: pip could not replace it"
errors = []
sys.excepthook = lambda *e: (errors.append(e[1]), sys.__excepthook__(*e))


class Camera:                                                  # never this computer's own
    def __init__(self):
        self.frames_grabbed, self.is_open = 0, False

    @staticmethod
    def list_devices(max_test=5):
        return [0]

    def open(self, device_index=0, width=1280, height=720):
        self.is_open = True
        return True

    def close(self):
        self.is_open = False

    def get_frame(self):
        self.frames_grabbed += 1
        return np.zeros((720, 1280, 3), dtype=np.uint8) if self.is_open else None


class People:
    available, _imgsz = True, 416
    has_pose, model_name = False, "made up"

    def __init__(self, imgsz=416):
        pass

    def detect_people(self, frame):
        from cv.tracker import Person
        return [Person((400, 200, 200, 400))]

    def detect(self, frame):
        return [p.bbox for p in self.detect_people(frame)]


def pause(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    assert not errors, errors


def until(f, what, s=10.0):
    end = time.monotonic() + s
    while not f():
        assert time.monotonic() < end, what
        pause(20)


def dialog():
    return getattr(w, "_library_dialog", None)


def window():
    cv = getattr(w, "_cv_window", None)
    return cv if cv is not None and cv.isVisible() else None


def buttons(x):
    return {b.text(): b for b in x.findChildren(QPushButton) if b.isVisible()}


def text(x):
    return " ".join(q.text() for q in x.findChildren(QLabel) if q.isVisible())


def press_cv():
    next(b for b in w.findChildren(QPushButton) if "CV Track" in b.text()).click()
    pause(40)


def press_stop():
    want = pkt_e_stop(MOUNT_BROADCAST)
    n = len(wire.sent)
    QTest.mouseClick(w._estop_btn, Qt.MouseButton.LeftButton)
    pause(20)
    return sum(1 for p in wire.sent[n:] if len(p) == len(want) and p[3] == want[3] and p[6] == want[6])


opens = []
real_show = main_window.MainWindow._show_cv
main_window.MainWindow._show_cv = lambda self: opens.append(1)       # until 2 only whether it would open
pause(200)

print("1. The question:")
press_cv()
d = dialog()
assert d is not None and d.isVisible() and not opens, "CV Track opens, and does not say what is missing"
assert "opencv-contrib-python" in text(d) and "ultralytics" not in text(d) and "50 MB" in text(d), text(d)
assert set(buttons(d)) == {"Install", "Not now"}, buttons(d)
assert QApplication.activeModalWidget() is None and press_stop() == 1, "the E-STOP is dead while it asks"
middle = d.frameGeometry().center() - w.frameGeometry().center()
assert abs(middle.x()) < 40 and abs(middle.y()) < 80, f"it is not over the middle of the main window: {middle}"
press_cv()
assert dialog() is d and not Pip.made, "asked twice"
d.close()
pause(60)
assert dialog() is None and not opens, "closed: nothing opens, nothing is installed"
press_cv()
d = dialog()
buttons(d)["Not now"].click()
pause(300)
assert [p.get for p in Pip.made] == [False], "Not now, and it installs it"
assert "Opening" in text(d) and d._bar.isVisible() and not buttons(d) and not opens, "the app loads it first, and stands still"
Pip.made.pop().ends = (lib.DONE, "")
until(lambda: opens, "the window does not come up")
pause(60)
assert opens == [1] and dialog() is None and not Pip.made, (opens, dialog(), Pip.made)
pc["in use"] = True
press_cv()
assert opens == [1, 1] and dialog() is None, "asked again, now that pip could not replace it any more"
pc["in use"] = False
print("   not modal, once; Not now opens the window as it is                      OK")

opens.clear()
press_cv()
d = dialog()
buttons(d)["Install"].click()
pause(300)
assert len(Pip.made) == 1 and "Installing" in text(d) and "52.0 MB" in text(d) and not buttons(d), (text(d), buttons(d))
assert d._bar.isVisible() and press_stop() == 1, "the E-STOP is dead while it installs"
Pip.made[-1].ends = (lib.DONE, "")
until(lambda: opens, "it is installed, and the window does not come up")
pause(60)
assert opens == [1] and dialog() is None, (opens, dialog())
press_cv()
assert opens == [1, 1] and dialog() is None, "it asks for what is there"
print("   Install: says how far it is, then the window comes up by itself         OK")

pc |= {"missing": [lib.OPENCV], "opencv": ("4.13.0.92", False)}
opens.clear()
press_cv()
d = dialog()
buttons(d)["Install"].click()
pause(60)
d.close()
pause(300)
assert dialog() is d and not d.isVisible(), "closed while pip was at work: it has lost it"
press_cv()
assert dialog() is d and d.isVisible() and len(Pip.made) == 2, "a second pip beside the first"
d.close()
Pip.made[-1].ends = (lib.DONE, "")
until(lambda: dialog() is None, "it is still there")
assert not opens, "a window comes up that nobody waits for any more"
print("   closed meanwhile: it goes on, and nothing pops up at the end            OK")

pc |= {"missing": [lib.OPENCV], "opencv": ("4.13.0.92", False)}
press_cv()
d = dialog()
buttons(d)["Install"].click()
COMMAND = "python -m pip install --force-reinstall --no-deps opencv-contrib-python==4.13.0.92"
Pip.made[-1].ends = (lib.FAILED, "ERROR: No <space> left & nothing else", COMMAND)
until(lambda: "Try again" in buttons(d), f"a failure is not told: {text(d)}")
assert "No &lt;space> left &amp; nothing else" in text(d) and not d._bar.isVisible(), text(d)
assert d._command.isVisible() and d._command.text() == COMMAND and "by hand" in text(d), d._command.text()
buttons(d)["Copy"].click()
pause(500)
assert QApplication.clipboard().text() == COMMAND and "Copied" in buttons(d)
n = len(Pip.made)
buttons(d)["Try again"].click()
pause(300)
assert len(Pip.made) == n + 1 and "Installing" in text(d) and not d._command.isVisible(), text(d)
Pip.made[-1].ends = (lib.FAILED, "OpenCV is there and does not load")
until(lambda: "Not now" in buttons(d), "no way out")
assert not d._command.isVisible() and "by hand" not in text(d), "a command that would not help"
buttons(d)["Not now"].click()
Pip.made[-1].ends = (lib.FAILED, "not even that")               # the window says why, or does without
until(lambda: opens, "Not now, and nothing comes up")
pause(60)
assert opens == [1] and dialog() is None, (opens, dialog())
print("   a failure: why, how to do it by hand, and once more                     OK")

opens.clear()
press_cv()
d = dialog()
system, os.name = os.name, "nt"
buttons(d)["Install"].click()
Pip.made[-1].ends = (lib.DONE, "")
until(lambda: dialog() is None or "Close" in buttons(d), text(d))
os.name = system
assert dialog() is d, "Windows: it went on without a restart"
assert "start it again" in text(d) and not opens, "Windows: cv2 after Qt, and torch may fail"
buttons(d)["Close"].click()
pause(60)
assert dialog() is None and not opens and len(Pip.made) == n + 3
pc |= {"missing": [lib.PEOPLE], "opencv": ("?", True)}
press_cv()
assert "ultralytics" in text(dialog()) and "opencv-contrib" not in text(dialog()), text(dialog())
os.name = "nt"
buttons(dialog())["Not now"].click()
Pip.made[-1].ends = (lib.DONE, "")
until(lambda: opens, "Not now, and nothing comes up")
os.name = system
opens.clear()
pause(60)
pc |= {"missing": [lib.PEOPLE, lib.OPENCV], "opencv": ("", False)}
press_cv()
assert "two libraries" in text(dialog()) and "ultralytics" in text(dialog()) and "opencv-contrib" in text(dialog())
buttons(dialog())["Not now"].click()
pause(60)
assert not opens and dialog() is None, "no OpenCV at all: there is no window to open"
print("   Windows starts again first; without any OpenCV there is no window       OK")

# ---- 2. The CV window --------------------------------------------------------------
print("2. The CV window without trackers:")
main_window.MainWindow._show_cv = real_show
pc |= {"missing": [], "opencv": ("4.13.0.92", True)}
said_so = []


def answer():
    m = QApplication.activeModalWidget()
    if isinstance(m, QMessageBox):
        said_so.append((m.text(), press_stop_over()))
        m.done(0)


def press_stop_over():
    """The E-STOP that the guard has put over the blocked one."""
    from ui.widgets.estop_button import EStopButton
    pause(250)
    other = [b for b in QApplication.topLevelWidgets() if isinstance(b, EStopButton) and b.isVisible()]
    n = len(wire.sent)
    if other:
        QTest.mouseClick(other[0], Qt.MouseButton.LeftButton)
    return len(wire.sent) > n


real_import = __import__


def no_cv2(name, *a, **k):
    if name == "cv2":
        raise ImportError("DLL load failed")
    return real_import(name, *a, **k)


import builtins
builtins.__import__ = no_cv2
QTimer.singleShot(100, answer)
press_cv()
builtins.__import__ = real_import
assert said_so and "DLL load failed" in said_so[0][0] and window() is None, f"a cv2 that does not load, and not a word: {said_so}"
for m in [m for m in sys.modules if m.startswith("cv.") and m != "cv.libraries" or m == "ui.cv_window"]:
    del sys.modules[m]
import ui.cv_window as cw
cw.CaptureSource, cw.PersonDetector = Camera, People
said_so.clear()


def with_feed(follow):
    cw.can_follow = lambda: follow
    press_cv()
    cv = window()
    assert cv is not None, "the window does not open"
    cv._feed_btn.click()
    until(lambda: cv._video._detections, "nobody is found")
    pause(150)
    return cv


def click_person(cv):
    x, y, bw, bh = cv._video._detections[0]
    ox, oy, _, _, s, _ = cv._video._display_geometry()
    QTest.mouseClick(cv._video, Qt.MouseButton.LeftButton, pos=QPoint(int(ox + (x + bw / 2) * s), int(oy + (y + bh / 2) * s)))
    pause(60)


cv = with_feed(False)
assert cw.NOBODY_FOLLOWED in text(cv), "the window does not say that nobody can be followed"
assert "1 person detected." in text(cv) and "click" not in text(cv), text(cv)
QTimer.singleShot(100, answer)
click_person(cv)
assert said_so == [(cw.NOBODY_FOLLOWED, True)] and not cv.is_tracking, f"a click on a person, and: {said_so}"
cv._video._bbox_ready = (400, 200, 200, 400)
QTimer.singleShot(100, answer)
cv._start_tracking_manual()
assert len(said_so) == 2, "Start Tracking, and not a word"
cv.close()
until(lambda: w._cv_window is None, "it stays")
print("   it says so, and at every click; the E-STOP works over it                OK")

cv = with_feed(True)
assert cw.NOBODY_FOLLOWED not in text(cv) and "click one to start tracking" in text(cv), text(cv)
click_person(cv)
assert cv.is_tracking and len(said_so) == 2, "a click on a person does not start it"
cv.stop_tracking()
real_init = cv._tracking_loop._tracker.init
cv._tracking_loop._tracker.init = lambda *a: False
click_person(cv)
pause(700)
assert not cv.is_tracking and "click again" in text(cv), f"it failed, and the line is gone at once: {text(cv)}"
cv._status_stays = 0.0
until(lambda: "click one to start" in text(cv), text(cv))
grab, cv._capture.get_frame = cv._capture.get_frame, lambda: None
assert cv._tracking_loop.select_person((400, 200, 200, 400)) is False, "no picture, and it says it follows"
cv._capture.get_frame, cv._tracking_loop._tracker.init = grab, real_init
assert cv._tracking_loop.select_person((400, 200, 200, 400)) is True
cv.stop_tracking()
real_file, lib.model_file = lib.model_file, lambda: pathlib.Path(__file__)
cv._configure_for_detector(False)
assert "did not start" in text(cv) and "ultralytics" not in text(cv), text(cv)
lib.model_file = lambda: pathlib.Path(__file__) / "not there"
cv._configure_for_detector(False)
assert "needs the internet" in text(cv) and "did not start" not in text(cv) and "Draw a box" in text(cv), text(cv)
pc["missing"] = [lib.PEOPLE]
cv._configure_for_detector(False)
assert "ultralytics" in text(cv) and "missing" in text(cv) and "internet" not in text(cv), text(cv)
lib.model_file = real_file
pause(50)
print("   with them a click starts it; one that fails says so for a while         OK")
from cv import tracker
real = tracker.cv2
class Plain:
    class legacy:
        pass
tracker.cv2 = Plain
assert tracker.can_follow() is False
Plain.legacy.TrackerKCF_create = 1
assert tracker.can_follow() is True, "any of them will do"
tracker.cv2 = real

print("\nALL CHECKS PASSED")
sys.stdout.flush()
os._exit(0)
