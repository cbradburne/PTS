"""The look-at calibration popup: the carriage while the slider travels, and the way
through the aims.

Find Limits showed the travel animation and the look-at "moving to far end"
popup did not. They are the same situation — the mount is moving, reports no
position, and the operator can only wait — so the same picture belongs in both.

There were two calibration UIs and only one had it. SubjectCalibrationDialog had
the animation all along, but nothing could reach it: the SubjectGrid that opened
it was never instantiated anywhere, and both had been broken against the current
API since the initial commit. Both have since been deleted.
main_window._CalibPopup, which is what pressing a subject slot actually opens,
was the one in use and was built without an animation.

The animation is REMOVED when the slider arrives, not parked. This popup is
small and the operator's next job is to aim the camera; a carriage sitting in
the middle of it with nothing left to report is just something to look at.

Since 2026-12-23 the mount asks for a third aim when the second is in and the subject
is saved ("the target is on the right side of the image" in the middle of the rail:
shared/subject_aim.h).  The popup leads through that too, and through it alone the
operator learns that it can be skipped, or that it did not fit.  And however it is
closed before the end, the mount hears of it once, or it would go on waiting.

Unlike most checks here this one builds the real dialog and drives its state
machine, so it tests behaviour rather than the source text.

Run directly, or via tools/run_tests.sh with the rest.
"""
import os, sys, pathlib
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from types import SimpleNamespace
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget
from comms import protocol as P
from comms.protocol import CalibPrompt, CalibStep, NackError, SubjectSolved

app = QApplication.instance() or QApplication([])

from ui.main_window import MainWindow, _CalibPopup


class StubMM:
    """Only what the popup calls on it."""
    def __init__(self):
        self.calls = []
    def send_get_subjects(self, mid):        self.calls.append(("get_subjects", mid))
    def send_add_subject_set_b(self, mid):   self.calls.append(("set_b", mid))
    def send_add_subject_abort(self, mid):   self.calls.append(("abort", mid))
    def send_add_subject_start(self, mid, slot, name): self.calls.append(("start", mid, slot))


def popup():
    return _CalibPopup(5, 2, "Lectern", StubMM())


# What a mount says; the last three, of a third aim.
FAR, WAIT, SOLVED, ERROR = (CalibStep(p) for p in (CalibPrompt.MOVING_TO_B, CalibPrompt.WAIT_SET_B,
                                                   CalibPrompt.SOLVED, CalibPrompt.ERROR))
MIDDLE, WAIT_3 = CalibStep(CalibPrompt.MOVING_TO_B, third=True), CalibStep(CalibPrompt.WAIT_SET_B, third=True)


def solved(flags, slot=2):
    return CalibStep(CalibPrompt.SOLVED, solved=SubjectSolved(slot, flags, [(0, 0)] * 3, 0, 0, (0, 0), [0, 1, 2], [(0, 0)] * 3))


TWO   = solved(P.SUBJECT_MISS_APPLIED)
THREE = solved(P.SUBJECT_MISS_APPLIED | P.SUBJECT_MISS_THREE_AIMS)
UNFIT = solved(P.SUBJECT_MISS_APPLIED | P.SUBJECT_MISS_THIRD_UNFIT)


def state(d):
    """(hidden, timer running) — 'removed' has to mean both."""
    return d._anim.isHidden(), d._anim._timer.isActive()


# ---- 1. it opens already travelling ----------------------------------------
print("1. when the popup opens:")
d = popup()
hidden, running = state(d)
assert not hidden, "the animation is hidden the moment the popup opens"
assert running, "the animation is not running — the slider is already travelling"
print("   carriage visible and moving                        OK")

# The popup exists BECAUSE the move started, so it must not sit still waiting
# for a MOVING_TO_B prompt that has probably already been and gone.
print("   does not wait for a prompt it may have missed      OK")

# ---- 2. it keeps running while the slider travels --------------------------
print("\n2. while the slider travels:")
d.update_step(FAR)
hidden, running = state(d)
assert not hidden and running, "MOVING_TO_B does not show a moving carriage"
print("   MOVING_TO_B: visible and moving                    OK")

# ---- 3. and is REMOVED on arrival ------------------------------------------
print("\n3. when the slider arrives:")
d.update_step(WAIT)
hidden, running = state(d)
assert hidden, "WAIT_SET_B still shows the carriage — it should be removed"
assert not running, "the animation timer still runs behind a hidden widget"
print("   WAIT_SET_B: removed, and the timer stopped         OK")

# The Set button is the operator's next action, and must be live.
assert d._set_btn.isEnabled(), "Set is not enabled at WAIT_SET_B"
assert d._can_set, "the popup will ignore a press of Set"
print("   Set is enabled — nothing else changed              OK")

# ---- 4. every other end state also removes it ------------------------------
print("\n4. the states after the move:")
for step, label in ((SOLVED, "SOLVED"), (ERROR, "ERROR ")):
    d = popup()
    assert not state(d)[0], "precondition: the animation starts visible"
    d.update_step(step)
    hidden, running = state(d)
    assert hidden and not running, f"{label} leaves the carriage on screen"
    print(f"   {label}: removed                                OK")

# Pressing Set puts it into "Solving…", which is also not travelling.
d = popup()
d.update_step(WAIT)
d._on_set()
assert state(d)[0], "the carriage returns while solving"
assert d._mm.calls[-1] == ("set_b", 5), "Set no longer sends the observation"
print("   Solving…: removed, and Set still sends set_b       OK")

# ---- 5. this is the only calibration UI ------------------------------------
# The second one and the panel that opened it are gone. If either comes back,
# the two need to agree about the picture — an operator who learns one rule and
# then meets another has been given a worse UI than either on its own.
print("\n5. no second calibration UI:")
for gone in ("pc_app/ui/widgets/subject_grid.py",
             "pc_app/ui/dialogs/subject_calibration_dialog.py"):
    assert not (REPO / gone).exists(), f"{gone} is back — make it agree with this one"
print("   _CalibPopup is the only one                        OK")

# ---- 6. the third aim ------------------------------------------------------
print("\n6. a third aim:")


def through(*steps):
    """A popup that is on the screen, and these said to it; Set pressed when it can be."""
    d = popup()
    d.show()
    for step in steps:
        d.update_step(step)
        if step.prompt == CalibPrompt.WAIT_SET_B and step is not steps[-1]:
            assert d._set_btn.isEnabled(), f"Set is not to be had: {d._info.text()!r}"
            d._set_btn.click()
    return d


def tells(d, *words):
    text = d._info.text()
    assert all(w in text for w in words), f"it says {text!r}, and nothing of {words}"


d = through(FAR, WAIT, MIDDLE)
tells(d, "Lectern is saved", "the middle", "one more aim")
assert state(d) == (False, True) and d._anim._step == -1, "the slider goes back to the middle, and the picture does not show it"
assert not d._set_btn.isEnabled() and d._cancel_btn.text() == "Skip", "on the way to the third place"
d.update_step(WAIT_3)
tells(d, "arrived", "Lectern", "once more")
assert state(d) == (True, False) and d._set_btn.isEnabled() and d._cancel_btn.text() == "Skip", "at the third place"
d._set_btn.click()
assert d._mm.calls == [("set_b", 5)] * 2, f"two aims set: {d._mm.calls}"
assert "between the ends" in d._detail.text(), f"what the third is for: {d._detail.text()!r}"
d.update_step(THREE)
tells(d, "Subject saved")
assert d._closing.isActive() and d._cancel_btn.text() == "Close", "saved, and it does not close by itself"
assert d._detail.text() == "Camera 5  ·  Lectern", f"it is over, and it still says {d._detail.text()!r}"
assert ("get_subjects", 5) in d._mm.calls, "saved, and the mount is not asked for its subjects"
d._closing.timeout.emit()
assert not d.isVisible() and ("abort", 5) not in d._mm.calls, f"it closes, saved, and takes it back: {d._mm.calls}"
tells(through(FAR, WAIT, CalibStep(CalibPrompt.MOVING_TO_B, third=True, at_end=True)), "the other end")
print("   saved, on to the middle, once more, saved          OK")

d = through(FAR, WAIT, MIDDLE, WAIT_3, UNFIT)
tells(d, "saved from the first two", "left out")
assert d.isVisible() and not d._closing.isActive() and not d._set_btn.isEnabled(), "the third did not fit, and it does not stay to say so"
d._cancel_btn.click()
assert not d.isVisible() and ("abort", 5) not in d._mm.calls, d._mm.calls
print("   one that does not fit: it says so, and stays       OK")

d = through(FAR, WAIT, MIDDLE, CalibStep(CalibPrompt.ERROR, third=True))
tells(d, "gone")
d = through(FAR, WAIT, MIDDLE, TWO)                 # left for a look-at move, say
tells(d, "Subject saved")
assert d._closing.isActive(), "left by some other way, it stays open"
d = through(FAR, WAIT, TWO)
tells(d, "Subject saved")
print("   its subject deleted; left by another way; and a\n"
      "   mount that takes two aims                          OK")

# ---- 7. however it is closed -----------------------------------------------
print("\n7. however it is closed:")
WAYS = {"its button": lambda d: d._cancel_btn.click(), "Escape": lambda d: QTest.keyClick(d, Qt.Key.Key_Escape), "the window's own": lambda d: d.close()}
for way, close in WAYS.items():
    for steps in ((), (FAR,), (FAR, WAIT), (FAR, WAIT, MIDDLE), (FAR, WAIT, MIDDLE, WAIT_3)):
        d = through(*steps)
        close(d)
        assert not d.isVisible() and d._mm.calls.count(("abort", 5)) == 1, f"closed by {way} after {len(steps)} steps, the mount hears {d._mm.calls}"
        text = d._info.text()
        d.update_step(MIDDLE); d.update_step(THREE)
        assert d._info.text() == text and not d._closing.isActive() and not d.isVisible(), "closed, and it still answers"
    for steps in ((FAR, WAIT, TWO), (ERROR,), (FAR, WAIT, MIDDLE, WAIT_3, UNFIT)):
        d = through(*steps)
        close(d)
        assert not d.isVisible() and ("abort", 5) not in d._mm.calls and not d._closing.isActive(), f"closed by {way} when it was over: {d._mm.calls}"
print("   the mount hears of it once, and not when it is over OK")

d = through(FAR, WAIT)
QTest.keyClick(d, Qt.Key.Key_Return)
assert d._mm.calls == [("set_b", 5)], f"Enter sets nothing: {d._mm.calls}"
for steps in ((FAR,), (FAR, WAIT, MIDDLE)):
    d = through(*steps)
    had = list(d._mm.calls)
    QTest.keyClick(d, Qt.Key.Key_Return)
    assert d.isVisible() and d._mm.calls == had, f"Enter on the way: {d._mm.calls}"
    assert d._set_btn.isDefault() and not d._cancel_btn.isDefault() and not d._cancel_btn.autoDefault(), "Enter is the other button"
print("   Enter is Set, and nothing on the way               OK")

# ---- 8. from the main window -----------------------------------------------
print("\n8. one popup a mount:")


class Window(QWidget):
    """As much of the main window as opens them."""
    def __init__(self):
        super().__init__()
        self._mm, self._calib_popups = StubMM(), {}
        self._config = SimpleNamespace(mount=lambda mid: SimpleNamespace(has_slider=True))
    def _disarm_set(self): pass
    def _no_hub(self, *a): return False
    start, prompt, nack = MainWindow._on_calibrate_subject, MainWindow._on_calib_prompt, MainWindow._on_nack


for first in ((FAR,), (FAR, WAIT, MIDDLE), (FAR, WAIT, THREE)):
    w = Window()
    w.start(5, 2)
    old = w._calib_popups[5]
    for step in first:
        w.prompt(5, step)
    w.start(5, 3)
    new = w._calib_popups[5]
    assert new is not old and not old.isVisible() and w._mm.calls[-1] == ("start", 5, 3), f"the next subject is started, and the mount hears {w._mm.calls}"
    assert not old._closing.isActive(), "the old one's time runs on"
    old.accept()                                    # and if it did
    w.prompt(5, WAIT)
    assert w._calib_popups.get(5) is new and new._can_set, "the mount's answer does not reach the new popup"
    new.close()
    assert not w._calib_popups, w._calib_popups
print("   the next subject's hears the mount, which hears no\n"
      "   Cancel of the old one                              OK")

w = Window()
w.start(5, 2)
w.nack(5, 77, int(NackError.BUSY)); w.nack(4, 77, int(NackError.NO_REF))
tells(w._calib_popups[5], "moving")
w.nack(5, 77, int(NackError.NO_REF))
tells(w._calib_popups[5], "Set Ref first")
assert state(w._calib_popups[5]) == (True, False), "refused, and the carriage goes on"
w = Window()
w.start(5, 2)
w.prompt(5, ERROR)
tells(w._calib_popups[5], "cannot move the slider", "Find Limits")
w = Window()
w.start(5, 2)
w.prompt(5, FAR); w.nack(5, 78, int(NackError.NO_REF)); w.prompt(5, WAIT); w.prompt(5, ERROR)
tells(w._calib_popups[5], "Could not solve")
print("   without Set Ref, or limits: it says what is missing OK")

# Another screen teaches the same mount another subject.
for steps in ((FAR, WAIT, MIDDLE, FAR), (FAR, WAIT, MIDDLE, WAIT_3, WAIT), (FAR, WAIT, solved(1, slot=6))):
    d = through(*steps)
    assert not d.isVisible() and ("abort", 5) not in d._mm.calls, f"it goes on about a subject that is not its own: {d._info.text()!r}, {d._mm.calls}"
print("   another screen's subject: it goes, without a word  OK")

# ---- 9. all of it is to be read --------------------------------------------
print("\n9. it is as tall as its text:")
STEPS = (FAR, WAIT, MIDDLE, WAIT_3, UNFIT)
for n in range(len(STEPS) + 1):
    d = through(*STEPS[:n])
    app.processEvents()
    need = d.layout().totalHeightForWidth(d.width())
    assert d.height() >= need, f"after {n} steps it is {d.height()} high and needs {need}: {d._info.text()!r}"
    d.dismiss()
print("   at every step                                      OK")

print("\nALL CHECKS PASSED")
