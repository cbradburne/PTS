"""What the PC app's main window looks like, and where Exit went.

2026-12-25, four faults seen on the real window, all in plain sight for months:

  Exit      stood 6 px from the E-STOP, in the same red, and closed the app at one press,
            while a slide went on.  The E-STOP was the one button that did not grow with
            the screen: on a 4K one Exit was twice as high.
  red       was a stored position and also the camera on air: one red of twenty.
  names     had one size for all, and "Conductor" ran into the border of its button.
  messages  "SET, tap a position", "Cam 5 connected" and the number of a speed were 10 px
            high, the number with a needle across it.

This builds the app's whole main window, joined to nothing, for seven screens from
1024 x 768 to 4K, and looks at what is drawn:

  1. the E-STOP has its corner to itself, and is the largest button there is
  2. nothing in the rows is red but the frame of the camera on air
  3. stored, there, on its way, empty: each border can be told from the others
  4. every name is whole, clear of its border, and does not change its size when the
     camera arrives; one on an empty slot can be read, a bare number stands back
  5. the speeds: a large number, nothing across it, and what it is the speed of
  6. a message is whole, moves nothing, and the one about an E-STOP is the loudest;
     what has gone well or not is said for a while, the rest for as long as it is so
  7. Exit is in Config, asks first, says which camera goes on moving, and "No" is no

Skips cleanly without PyQt6.  Run directly, or via tools/run_tests.sh.
"""
import json
import os
import pathlib
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

try:
    import PyQt6  # noqa: F401
except ImportError:
    print("no PyQt6 — skipping the main window.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

HOME = pathlib.Path(tempfile.mkdtemp(prefix="look-"))
(HOME / "screen.json").write_text(json.dumps({"screens": [{
    "name": "huge", "x": 0, "y": 0, "width": 3840, "height": 2400, "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": 1}]}))
os.environ["HOME"] = os.environ["USERPROFILE"] = str(HOME)
os.environ["QT_QPA_PLATFORM"] = f"offscreen:configfile={HOME / 'screen.json'}"

from PyQt6.QtCore import QEventLoop, QPoint, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox, QPushButton

from comms import on_air, updater
from comms.bridge import Bridge
from comms.mount_manager import MountManager
from comms.protocol import MOUNT_BROADCAST, MountState, STATUS_RUN_POSITIONS, pkt_e_stop
from config import mount_config
from config.mount_config import AppConfig
from config.position_store import PositionStore
from motion import joystick
from ui import main_window, ui_scale
from ui.widgets import position_grid as pg

Bridge.connect = Bridge.connect_tcp = lambda self, *a, **k: False
MountManager.UNACKED_LIMIT = 10 ** 9                          # no camera answers here, and none greys for it
joystick._Reader.ensure_running = lambda self: None         # no process looking for controllers
mount_config.CONFIG_FILE = HOME / "config.json"              # not this PC's own settings

app = QApplication([])
app.setStyle("Fusion")


class Wire:
    """Stands for the link, and keeps what is written to it."""
    alive = True

    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(bytes(data))


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def window(wide, high):
    """The app on a screen of that size."""
    main_window._init_ui_scale = lambda: ui_scale.init_ui_scale(high)
    bridge = Bridge()
    mm = MountManager(bridge)
    w = main_window.MainWindow(AppConfig(), bridge, mm, PositionStore(), joystick.JoystickHandler())
    w._hub_timer.stop()                                      # it would say that there is no hub,
    mm._hb_timer.stop()                                      # and this that no camera answers
    w.showNormal()
    w.setGeometry(0, 0, wide, high)
    w.show()
    bridge._transport, bridge._connected = Wire(), True
    wait(30)
    assert (w.width(), w.height()) == (wide, high), f"the window is {w.width()}x{w.height()} on a {wide}x{high} screen"
    return w


NAMES = {(1, 0): "Wide", (1, 1): "Grand Piano", (1, 2): "Conductor", (1, 3): "Drums", (1, 4): "Percussionist",
         (1, 5): "Choir Left and Right", (2, 0): "Audience", (2, 1): "Backing Vocals", (3, 0): "First Violins",
         (5, 0): "Conductor", (5, 1): "Grand Piano Keys Top"}


def fill(w):
    """Shots on all five cameras: some stored, one there, one on its way, the rest empty."""
    g = w._grid
    g._flash_timer.stop()
    g._flash_on = True
    for (m, s), name in NAMES.items():
        w._store.set_label(m, s, name)
    for m in range(1, 6):
        g.set_mount_connected(m, True)
        g.set_has_slider(m, m > 2)
        g.set_pt_preset(m, 3)
        g.set_sl_preset(m, 2)
        g.update_slot_masks(m, 0b0000011111, 0b0000000001)
    g.set_target_slot(1, 3)
    g.set_look_at_mode(4, True)
    g.update_slot_masks(4, 0b0000011111, 0)
    g.set_active_la_subject(4, 1)
    g.set_on_air(2, on_air.PROGRAM)
    g.set_on_air(3, on_air.PREVIEW)
    wait(20)


def stops(w):
    """E-STOPs that have left the PC."""
    want = pkt_e_stop(MOUNT_BROADCAST)                       # the count in a packet makes no two alike
    return sum(1 for p in w._bridge._transport.sent if len(p) == len(want) and p[3] == want[3] and p[6] == want[6])


def picture(widget):
    return widget.grab().toImage()


def at(widget, over):
    return QRect(widget.mapTo(over, QPoint(0, 0)), widget.size())


def is_red(c):
    return c.red() > 150 and c.green() < 90 and c.blue() < 90


def light(c):
    """Its luminance, as the readability rules for the web count it."""
    parts = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in (c.redF(), c.greenF(), c.blueF())]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast(a, b):
    hi, lo = sorted((light(QColor(a)), light(QColor(b))), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def near(a, b, by=40):
    return max(abs(a.red() - b.red()), abs(a.green() - b.green()), abs(a.blue() - b.blue())) <= by


WHITE, GREEN, YELLOW, GREY = (QColor(c) for c in (pg.BORDER_STORED, pg.BORDER_AT, pg.BORDER_FLASH_A, pg.BORDER_EMPTY))
assert min(WHITE.red(), WHITE.green(), WHITE.blue()) > 180, f"stored is {WHITE.name()}, not white"
assert max(GREY.red(), GREY.green(), GREY.blue()) < 100, f"empty is {GREY.name()}, not dark"
assert GREEN.green() > 1.5 * max(GREEN.red(), GREEN.blue()), f"there is {GREEN.name()}, not green"
assert min(YELLOW.red(), YELLOW.green()) > 180 > 3 * YELLOW.blue(), f"on its way is {YELLOW.name()}, not yellow"


def border_of(btn):
    """The colour in the middle of its left side, and how wide it is."""
    img = picture(btn)
    y = img.height() // 2
    colour = img.pixelColor(1, y)
    x = 1
    while near(img.pixelColor(x, y), colour, 24):
        x += 1
    return colour, x


SCREENS = [(1920, 1080), (2240, 1260), (3840, 2160), (1440, 900), (1366, 768), (1280, 800), (1024, 768)]
MESSAGES = ("SET — tap a position button to store",
            "Limits found — Cam 3 Slider: 13 → 1438 mm (1425 mm of travel)",
            "Cam 2 Slider: not sure where the ends are — limits cleared. Find them again at a higher speed.",
            "Camera 5: need 2+ saved positions to start a run sequence.")

print("the window on seven screens:")
for wide, high in SCREENS:
    here = f"{wide}x{high}"
    w = window(wide, high)
    fill(w)
    px, g, estop = ui_scale.px, w._grid, w._estop_btn

    # ---- 1. the E-STOP ---------------------------------------------------------------
    r = at(estop, w)
    buttons = [b for b in w.findChildren(QPushButton) if b.isVisible() and b is not estop]
    assert r.bottomRight() == w.rect().bottomRight(), f"{here}: the E-STOP is at {r}, not in the corner"
    for spot, want in ((r.bottomRight(), True), (r.center(), True), (r.topRight() - QPoint(0, 1), False), (r.bottomLeft() - QPoint(1, 0), False)):
        w._bridge._transport.sent.clear()
        QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, spot)
        assert bool(stops(w)) == want, f"{here}: a click at {spot} is {'no' if want else 'an'} E-STOP"
    # What is seen of it: with as much ground on its right as below it, like all the others.
    img = picture(w).copy(r)
    ink = [(x, y) for x in range(img.width()) for y in range(img.height()) if near(img.pixelColor(x, y), QColor("#FF6E6E"))]
    r = QRect(r.topLeft() + QPoint(min(x for x, _ in ink), min(y for _, y in ink)), r.topLeft() + QPoint(max(x for x, _ in ink), max(y for _, y in ink)))
    ground = (w.width() - 1 - r.right(), w.height() - 1 - r.bottom())
    assert ground[0] == ground[1] and px(8) <= ground[0] <= px(12), f"{here}: {ground} px of ground beside and below the E-STOP"
    run = at(w._run_mode_btn, w)
    assert abs(run.left() - (w.width() - 1 - run.right())) <= 1, f"{here}: Run is not in the middle: {run}"
    for o in (run, at(w._status_label, w)):
        assert abs(o.top() + o.bottom() - r.top() - r.bottom()) <= 1, f"{here}: {o} and the E-STOP at {r} are not in line"
    for b in buttons:
        o = at(b, w)
        assert o.width() * o.height() < r.width() * r.height(), f"{here}: {b.text()!r} is {o.width()}x{o.height()}, the E-STOP {r.width()}x{r.height()}"
        assert not o.intersects(r.adjusted(-px(200), 0, 0, 0)), f"{here}: {b.text()!r} is {r.left() - o.right()} px from the E-STOP"
        assert o.width() >= b.sizeHint().width() or b in g._buttons.values(), f"{here}: {b.text()!r} is cut: {o.width()} px of {b.sizeHint().width()}"
    assert not [b.text() for b in w.findChildren(QPushButton) if "exit" in b.text().lower()], f"{here}: there is an Exit in the main window"

    # ---- 2. red ------------------------------------------------------------------------
    whole = picture(w)
    grid = at(g, w)
    for m, row in g._row_containers.items():
        o = at(row, w)
        red = sum(is_red(whole.pixelColor(x, y)) for x in range(o.left(), o.right(), 2) for y in range(o.top(), o.bottom(), 2))
        if m == 2:
            assert red > 500, f"{here}: the camera on air has no red frame"
        else:
            assert red == 0, f"{here}: {red} red points in the row of camera {m}, which is not on air"

    # ---- 3. the borders ----------------------------------------------------------------
    looks = {"stored": g._buttons[(1, 1)], "there": g._buttons[(1, 0)], "on its way": g._buttons[(1, 3)], "empty": g._buttons[(1, 7)],
             "a subject stored": g._buttons[(4, 0)], "the subject it looks at": g._buttons[(4, 1)], "no subject": g._buttons[(4, 6)]}
    want = {"stored": WHITE, "there": GREEN, "on its way": YELLOW, "empty": GREY,
            "a subject stored": WHITE, "the subject it looks at": GREEN, "no subject": GREY}
    thick = {}
    for what, b in looks.items():
        colour, thick[what] = border_of(b)
        assert near(colour, want[what]), f"{here}: {what}: the border is {colour.name()}, not {want[what].name()}"
    for bold, thin in (("there", "stored"), ("on its way", "stored"), ("there", "empty"), ("the subject it looks at", "a subject stored")):
        assert thick[bold] > thick[thin], f"{here}: {bold!r} is no thicker than {thin!r}: {thick}"

    # ---- 4. the names ------------------------------------------------------------------
    for (m, s), name in NAMES.items():
        b = g._buttons[(m, s)]
        img, edge = picture(b), g._border + 1
        bg = img.pixelColor(img.width() // 2, edge + 1)
        ink = [(x, y) for x in range(edge, img.width() - edge) for y in range(edge, img.height() - edge)
               if not near(img.pixelColor(x, y), bg, 16)]
        # Not the corners: there the border is round.
        c = g._radius
        ink = [(x, y) for x, y in ink if not ((x < c or x > img.width() - c) and (y < c or y > img.height() - c))]
        assert ink, f"{here}: {name!r} is not to be seen"
        left, right = min(x for x, _ in ink) - edge, img.width() - edge - 1 - max(x for x, _ in ink)
        assert left >= 1 and right >= 1, f"{here}: {name!r} touches its border: {left} and {right} px"
        assert abs(left - right) <= 0.06 * img.width() + 2, f"{here}: {name!r} is {left} px from one side and {right} from the other: a part is cut"
        top, foot = min(y for _, y in ink), max(y for _, y in ink)
        above, below = top - edge, img.height() - edge - 1 - foot
        assert above >= 1 and below >= 1, f"{here}: {name!r} touches its border: {above} px above and {below} below"
        font = QFont(b.font()); font.setBold(True); font.setPixelSize(b.type_size())
        widest = max(QFontMetrics(font).horizontalAdvance(word) for word in name.split())
        # On the smallest screen "Percussionist" does not fit in any size that can be
        # read, and is broken.  Nowhere else, and no other.
        assert widest <= b._room().width() or (wide == 1024 and name == "Percussionist" and b.type_size() == b.LEAST), \
            f"{here}: {name!r} is broken inside a word, at {b.type_size()} px"
        # The same of what is painted: one word is one line.
        assert " " in name or widest > b._room().width() or foot - top + 1 <= 1.1 * b.type_size(), \
            f"{here}: {name!r} is {foot - top + 1} px high, in type of {b.type_size()} px"
    sizes = {}
    b = g._buttons[(1, 2)]                                      # "Conductor"
    for state, masks, target in (("stored", (0b111, 1), None), ("there", (0b111, 0b100), None), ("on its way", (0b111, 1), 2), ("empty", (0, 0), None)):
        g.update_slot_masks(1, *masks); g.set_target_slot(1, target)
        sizes[state] = (b.type_size(), b._room())
    assert len(set(map(str, sizes.values()))) == 1, f"{here}: a name changes as the camera arrives: {sizes}"
    # Seen from as far as before, a name has to be as large, and most are larger.
    was = round(round(120 / 178 * g._row_h) * 24 / 120)
    small = [(NAMES[k], g._buttons[k].type_size()) for k in NAMES if len(max(NAMES[k].split(), key=len)) <= 8 and g._buttons[k].type_size() <= was]
    assert wide * 9 < high * 16 - 9 or not small, f"{here}: no larger than the {was} px of before: {small}"
    named, bare = g._buttons[(1, 0)], g._buttons[(1, 7)]
    assert bare.type_size() < named.type_size(), f"{here}: the number of an empty slot is as large as a name"
    for m in range(1, 6):
        g.update_slot_masks(m, 0, 0)
        bg = QColor(pg.CAM_COLORS[m]["btn_bg"])
        w._store.set_label(m, 0, "Wide"); g.refresh_row(m)
        words = {s: g._buttons[(m, s)].palette().buttonText().color() for s in (0, 7)}
        assert contrast(words[0], bg) >= 4.5, f"camera {m}: the name of an empty slot cannot be read: {contrast(words[0], bg):.1f} to 1"
        assert 2 <= contrast(words[7], bg) < contrast(words[0], bg) - 1, f"camera {m}: an empty slot's number, {contrast(words[7], bg):.1f} to 1"

    # ---- 5. the speeds -------------------------------------------------------------------
    for m, dials, label in ((5, g._sl_dials, "SLIDER"), (5, g._pt_dials, "PAN/TILT")):
        d = dials[m]
        assert d._label == label, f"{here}: the dial of {label} says {d._label!r}"
        side = min(d.width(), d.height())
        g.update_slot_masks(m, 0, 0)
        img = picture(d)
        cy = round(d.height() / 2 - 0.05 * side)
        white = [(x, y) for x in range(d.width()) for y in range(round(0.8 * side)) if near(img.pixelColor(x, y), QColor("white"), 30)]
        tall = max(y for _, y in white) - min(y for _, y in white) + 1
        assert tall >= 0.22 * side, f"{here}: the number of {label} is {tall} px high in a dial of {side}"
        reach = max(abs(x - d.width() / 2) for x, _ in white)
        assert reach <= 0.2 * side, f"{here}: there is more than the number inside the dial: something white {reach:.0f} px from the middle"
        under = [1 for x in range(d.width()) for y in range(round(0.84 * side), d.height()) if light(img.pixelColor(x, y)) > 0.25]
        assert len(under) >= 12, f"{here}: nothing is written under the dial"
    d = g._pt_dials[5]
    full = {}
    for preset in (1, 2, 3, 4):
        g.set_pt_preset(5, preset)
        img = picture(d)
        full[preset] = sum(near(img.pixelColor(x, y), pg.CAM_COLORS[5]["accent"].lighter(125), 20) for x in range(d.width()) for y in range(d.height()))
    assert full[1] and full[2] > 1.6 * full[1] and full[3] > 1.3 * full[2] and full[4] > 1.2 * full[3], f"{here}: the arc does not grow with the speed: {full}"
    img = picture(g._sl_dials[1])                               # camera 1 has no slider
    lit = [c for c in (img.pixelColor(x, y) for x in range(img.width()) for y in range(img.height()))
           if near(c, pg.CAM_COLORS[1]["accent"].lighter(125), 20) or near(c, QColor("white"), 30)]
    assert not lit, f"{here}: no slider, and its dial shows a speed"

    # ---- 6. the messages -----------------------------------------------------------------
    link, status = w._conn_label, w._status_label
    said = lambda label: QFontMetrics(label.font()).boundingRect(
        QRect(0, 0, label.contentsRect().width(), 9999), int(Qt.TextFlag.TextWordWrap), label.text())
    fixed = [b for b in w.findChildren(QPushButton) if b.isVisible()]
    link.setText(""); status.setText("")
    wait(5)
    was = [at(b, w) for b in fixed]
    for text in MESSAGES:
        status.setText(text)
        w._say_link("No hub at 192.168.4.1:7777, trying again", "#EF5350")
        wait(5)
        assert [at(b, w) for b in fixed] == was, f"{here}: a message moves the buttons: {text!r}"
        assert said(status).height() <= status.contentsRect().height() and said(status).width() <= status.contentsRect().width(), \
            f"{here}: {text!r} is cut, at {status.font().pixelSize()} px"
        assert not status.font().bold() and "#EF5350" not in status.styleSheet(), f"{here}: {text!r} is as loud as an E-STOP that was not sent"
        quiet = status.font().pixelSize()
        assert quiet >= px(12), f"{here}: {text!r} is {quiet} px high"
        w._on_not_sent(True)
        wait(5)
        assert said(status).height() <= status.contentsRect().height(), f"{here}: {status.text()!r} is cut"
        assert status.font().bold() and status.font().pixelSize() >= px(22) and "#EF5350" in status.styleSheet(), \
            f"{here}: an E-STOP that was not sent is said in {status.font().pixelSize()} px"
        img = picture(w)
        o = at(status, w)
        said_to = max(x for x in range(o.left(), o.right() + 1) for y in range(o.top(), o.bottom() + 1)
                      if near(img.pixelColor(x, y), QColor("#EF5350"), 60))
        assert at(estop, w).left() - said_to <= px(30), f"{here}: that ends {at(estop, w).left() - said_to} px from the E-STOP"
        w._estop_lost = False
    w.hide()
    print(f"   {here:>9}: E-STOP {r.width()}x{r.height()}, shots {g._buttons[(1, 0)].width()}x{g._buttons[(1, 0)].height()}, "
          f"'Conductor' {sizes['stored'][0]} px   OK")

print("\nhow long a message stays:")
w = window(1920, 1080)
status = w._status_label
assert 10_000 <= w.RESULT_MS <= 60_000, f"a result is there for {w.RESULT_MS} ms"
w.RESULT_MS = 50
w._say_result(1, "Cam 1 Zoom: homed")
assert status.text() == "Cam 1 Zoom: homed"
for _ in range(100):
    if not status.text():
        break
    wait(50)
assert not status.text(), "'Cam 1 Zoom: homed' stays for good, beside the E-STOP"
w._on_set_btn()
until = status.text()
for later in (lambda: status.setText(until), lambda: w._on_not_sent(True)):
    w._say_result(1, "Cam 1 Zoom: homed")
    later()
    said = status.text()
    wait(200)
    assert said and status.text() == said, f"the end of an older message took {said!r} away"
w._on_set_btn()
print("   a result goes by itself; SET and E-STOP NOT SENT do not          OK")
w._hub_is_back()
back = status.text()
w._say_result(1, "Cam 1 Zoom: homed")
assert "press E-STOP again" in back and status.text() == back, f"{status.text()!r} stands where {back!r} was"
w._unsay(back)
w._say_result(1, "Cam 1 Zoom: homed")
assert status.text() == "Cam 1 Zoom: homed", f"after an E-STOP message it says {status.text()!r}"
print("   and no result covers 'press E-STOP again'                        OK")

# ---- 7. Exit -------------------------------------------------------------------------------
print("\nExit:")
wire, mm = w._bridge._transport, w._mm
for m, state in ((1, MountState.MOVING_TO_POS), (2, MountState.JOGGING), (3, MountState.IDLE), (4, MountState.LOOK_AT_MOVE), (9, MountState.MOVING_TO_POS)):
    mm.state(m).connected, mm.state(m).state = True, state
mm.state(4).connected = False                                # off, whatever it did last
w._config.mount(3).label = "Balcony"
asked = []


def exit_with(answer, then=None):
    """Presses Exit and answers.  `then` runs while the question is up."""
    asked.clear()

    def reply():
        box = QApplication.activeModalWidget()
        if box is None:
            return
        asked.append(box.text())
        if then:
            then()
        QTest.mouseClick(box.button(answer), Qt.MouseButton.LeftButton)
    w._open_config()
    dlg = w._config_dlg
    wait(20)
    ex = [b for b in dlg.findChildren(QPushButton) if b.text().startswith("Exit")]
    assert len(ex) == 1, f"{len(ex)} Exits in Config"
    for i in range(dlg._tabs.count()):
        dlg._tabs.setCurrentIndex(i)
        assert ex[0].isVisible() and not at(ex[0], dlg).intersects(at(dlg._tabs, dlg)), f"Exit is not to be seen on {dlg._tabs.tabText(i)}"
    QTimer.singleShot(60, reply)
    QTest.mouseClick(ex[0], Qt.MouseButton.LeftButton)
    wait(150)
    return dlg


def e_stop_works():
    wait(260)
    n, want = len(wire.sent), pkt_e_stop(MOUNT_BROADCAST)
    other = [b for b in QApplication.topLevelWidgets() if type(b) is type(w._estop_btn) and b.isVisible()]
    assert len(other) == 1, "the question blocks the E-STOP"
    QTest.mousePress(other[0], Qt.MouseButton.LeftButton)
    assert [p[6] for p in wire.sent[n:]].count(want[6]) >= 1, "the E-STOP does nothing while it asks"


sent = len(wire.sent)
dlg = exit_with(QMessageBox.StandardButton.No)
assert len(asked) == 1, "Exit did not ask"
assert "Cam 1 is moving" in asked[0] and "does not stop" in asked[0], f"cam1 is on its way to a position: {asked[0]!r}"
assert not any(c in asked[0] for c in ("Cam 2", "Balcony", "Cam 4", "Cam 9")), f"neither a jog, which ends with the app, nor cams 3, 4 and 9: {asked[0]!r}"
assert w.isVisible() and dlg.isVisible(), "No, and a window has gone"
assert not [p for p in wire.sent[sent:] if p[6] == pkt_e_stop(MOUNT_BROADCAST)[6]], "asking sends an E-STOP"
dlg.reject()
mm.state(3).run_flags = STATUS_RUN_POSITIONS
mm.state(5).connected, mm.state(5).state = True, MountState.FINDING_LIMITS
exit_with(QMessageBox.StandardButton.No, e_stop_works).reject()
assert "Cam 1, Balcony and Cam 5 are moving" in asked[0], f"cam3 runs by itself, cam5 is being homed: {asked[0]!r}"
for m in range(1, 6):
    mm.state(m).state, mm.state(m).run_flags = MountState.IDLE, None
jobs = w._bridge.updater._jobs
jobs["cam1 Teensy"] = updater.Job("cam1 Teensy", updater.SENDING, 0.4)
exit_with(QMessageBox.StandardButton.No).reject()
assert "update" in asked[0] and "moving" not in asked[0], f"an update would stop, and it says {asked[0]!r}"
jobs["cam1 Teensy"].state = updater.DONE
dlg = exit_with(QMessageBox.StandardButton.Yes)
assert asked == ["Close the app?"], f"nothing moves, and it says {asked}"
assert not w.isVisible() and w._config_dlg is None, "Yes, and the app is still open"
print("   in Config, on every page of it                                    OK")
print("   it asks, says which camera goes on and that an update would stop,")
print("   and No changes nothing                                            OK")
print("   the E-STOP works while it asks                                    OK")
print("   Yes closes the app                                                OK")

print("\nALL CHECKS PASSED")
sys.stdout.flush()
os._exit(0)                                     # no window left to take down
