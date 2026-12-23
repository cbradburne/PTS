"""Find Limits shows what the axis does: a carriage on its rail, or a zoom.

Both popups had the slider's carriage, which says nothing about a lens (the
operator, 2026-12-22).  The zoom's own picture is a camera whose lens grows and
whose angle of view narrows, and what it sees: three people, then one that fills
the frame.

  1. Each axis has its own picture, both on the same frames, timing and colours.
  2. Frame by frame the zoom's goes in: a longer lens, a narrower angle, a bigger
     person, and the two at the sides leave the picture.
  3. It moves while the mount does, from the end the mount says it is at, and stops
     where the lens is: at the home end after a find, and at the far one after a find
     by firmware from before 2026-12-23, which ended there.

Run directly, or via tools/run_tests.sh with the rest.
"""
import os, sys, pathlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QImage

from comms.protocol import (Axis, LimitFindReport, LimitLegReport, LimitRunReport, LF_RUN_ARRIVED,
                            LF_RUN_AGREES, LIMIT_FIND_OK, LIMIT_LEG_STALL, LIMIT_RUN_FAR)

app = QApplication.instance() or QApplication([])
from ui.dialogs.find_limits_dialog import FindLimitsDialog
from ui.widgets.slider_travel_anim import SliderTravelAnim, TravelAnim
from ui.widgets.zoom_travel_anim import ZoomTravelAnim


class _St:
    last_config_report = None
    last_limit_find = None


class _MM(QObject):
    limits_found      = pyqtSignal(int, int, int, int)
    find_run_received = pyqtSignal(int, object)
    def __init__(self): super().__init__(); self.st = _St()
    def send_find_limits(self, *a): pass
    def send_e_stop(self, *a): pass
    def state(self, m): return self.st


def popup(axis):
    return FindLimitsDialog(1, _MM(), axis, stall_threshold=80)


# ---- 1. each its own ----------------------------------------------------------
print("1. which picture:")
for axis, want in ((Axis.SLIDER, SliderTravelAnim), (Axis.ZOOM, ZoomTravelAnim)):
    got = type(popup(axis)._anim)
    assert got is want, f"Find Limits on the {axis.name.lower()} shows {got.__name__}"
for name in ("FRAMES", "FRAME_MS", "_CARR", "_IDLE", "_RAIL", "_BG", "start", "park", "_tick", "paintEvent"):
    assert name not in vars(ZoomTravelAnim) and name not in vars(SliderTravelAnim), \
        f"{name} is one picture's own: the two are no longer the same style"
print("   the slider its rail, the zoom a zoom, in the same style     OK")

# ---- 2. the zoom's frames ---------------------------------------------------------
print("\n2. from zoomed out to zoomed in:")
MOVING, REST, DIM, BG = (c.rgb() & 0xFFFFFF for c in
                         (TravelAnim._CARR, TravelAnim._IDLE, TravelAnim._RAIL, TravelAnim._BG))
H = 48


def pixels(anim, width):
    """{(x, y): colour} of everything that is not background."""
    anim.resize(width, H)
    im = QImage(width, H, QImage.Format.Format_RGB32)
    anim.render(im)
    return {(x, y): c for y in range(H) for x in range(width) if (c := im.pixel(x, y) & 0xFFFFFF) != BG}


for width in (328, 568, 1168):                    # the popup's, on small and big screens
    frames = []
    for k in range(TravelAnim.FRAMES):
        a = ZoomTravelAnim()
        a._frame, a._moving = k, True
        px = pixels(a, width)
        left, right = width * 0.75 - (H - 4) * 16 / 9, width * 0.75        # of the picture it takes
        assert all(width * 0.25 - 3 <= x <= right + 3 for x, _ in px), \
            f"frame {k}, {width} wide: drawn outside the slider rail's half of the popup"
        lens   = max(x for (x, _), c in px.items() if c == MOVING and x < left)
        angle  = [y for (x, y), c in px.items() if c == DIM and left - 30 < x < left - 8]
        person = sum(c == MOVING and x > left for (x, _), c in px.items())
        sides  = [abs(x - (left + right) / 2) for (x, y), c in px.items()
                  if c == DIM and left + 5 < x < right - 5 and 5 < y < H - 5]
        frames.append((lens, -(max(angle) - min(angle)), person, len(sides), min(sides, default=0)))
    for what, i in (("the lens does not grow", 0), ("the angle does not narrow", 1), ("the person does not grow", 2)):
        seen = [abs(f[i]) for f in frames]
        assert all(b[i] > a[i] for a, b in zip(frames, frames[1:])), f"{width} wide: {what}, frame by frame: {seen}"
    others = [f[3] for f in frames]
    assert min(others[:4]) > 60 and not any(others[4:]), f"{width} wide: the two at the sides do not leave the picture: {others}"
    apart = [f[4] for f in frames[:4]]
    assert apart == sorted(set(apart)), f"{width} wide: the two at the sides do not move apart as they grow: {apart}"
    assert frames[-1][2] > 8 * frames[0][2], f"{width} wide: hardly a zoom: {[f[2] for f in frames]}"
print("   the lens grows, the angle narrows, one person fills it      OK")

# ---- 3. it goes with the mount --------------------------------------------------
print("\n3. while it looks, and after:")
FAR = TravelAnim.FRAMES - 1
d = popup(Axis.ZOOM)
a = d._anim
assert (a._frame, a._timer.isActive()) == (0, False), "it moves before Start"
d._on_action()
assert a._timer.isActive() and MOVING in pixels(a, 568).values(), "it does not move while the mount looks"
seen = [a._frame]
for _ in range(2 * FAR):
    a._tick()
    seen.append(a._frame)
assert seen == [*range(FAR + 1), *range(FAR - 1, -1, -1)], f"not in and out again, a frame at a time: {seen}"
leg = LimitLegReport(LIMIT_LEG_STALL, 18122, 30, 12, 24)
for firmware, report, end in (("older firmware, without readings", None, FAR),
                              ("older firmware", LimitFindReport(60, 6400, [leg, leg]), FAR),
                              ("this one", LimitFindReport(60, 6400, [leg, leg], result=LIMIT_FIND_OK), 0)):
    d._running = True; a.start(forward=True); a._tick()
    d._mm.st.last_limit_find = report
    d._mm.limits_found.emit(1, int(Axis.ZOOM), -17649, -400)
    shown = set(pixels(a, 568).values())
    assert not a._timer.isActive() and a._frame == end, f"{firmware}: a find leaves the lens at frame {end}, and the picture at {a._frame}"
    assert MOVING not in shown and REST in shown, f"{firmware}: it is still in the colour of something moving"
# Every run at an end says where the lens is, and that it is about to leave there.
d._start()
for _ in range(3): a._tick()
for far, kind in ((False, LF_RUN_ARRIVED), (True, LF_RUN_ARRIVED), (True, LF_RUN_AGREES), (False, LF_RUN_AGREES)):
    d._mm.find_run_received.emit(1, LimitRunReport(Axis.ZOOM, 1, LIMIT_RUN_FAR if far else 0, kind, LIMIT_LEG_STALL, *[0] * 16, b""))
    assert a._timer.isActive() and (a._frame, a._step) == ((FAR, -1) if far else (0, 1)), \
        f"the mount is at its {'far' if far else 'home'} end, the picture at frame {a._frame}, going {'out' if a._step > 0 else 'back'}"
for name, end in (("no end found", lambda: d._mm.limits_found.emit(1, int(Axis.ZOOM), 0, 0)),
                  ("Stop", d._on_action), ("no answer", d._on_timeout), ("closed", d.close)):
    d._start()
    end()
    assert not a._timer.isActive(), f"{name}: it goes on moving"
print("   in and out while it looks, and where the lens is after      OK")

print("\nALL CHECKS PASSED")
