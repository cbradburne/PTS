"""The locations in the PC app: a concert hall's PC shows the hall's cameras, the foyer's the
foyer's.

The app's whole main window and its Config window, joined to a stand-in for the link that
speaks as the hub does.

WHAT THIS TEST IS PROTECTING.

  whose cameras   only those of this PC's own location have a row, a button, a stick and a
                  name here; what happens to another location's is no news in this window
  which is which  each row its own colour, by its place among the five, so a camera taken
                  away above it changes nothing; the numbers in the order the hub has them
  a change        SET, Clear and Run end with it: the next tap would be on another camera
  no camera       the stick drives nothing, and the window says where to go
  gone            a location that was removed is not quietly another one's
  Config          its tabs, Homing and the pairing list follow; a camera that is paired
                  and at no location is in that list, for it is nowhere else
  the settings    what is being typed is not overwritten by the hub's next answer; Enter,
                  the next field and OK each count; nothing goes out when nothing was
                  changed; half an address or a camera twice goes nowhere and says so
  a restart       it opens as it was, before the hub has said a word
  an old hub      it never answers: cameras 1 to 5, as ever, and Config says why

Skips cleanly without PyQt6.  Run directly, or via tools/run_tests.sh.
"""
import json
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
    print("no PyQt6 — skipping the locations in the PC app.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

HOME = pathlib.Path(tempfile.mkdtemp(prefix="placesapp-"))
os.environ["HOME"] = os.environ["USERPROFILE"] = str(HOME)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(REPO / "pc_app"))

from PyQt6.QtCore import QEvent, QEventLoop, QObject, Qt, QTimer
from PyQt6.QtGui import QFocusEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

from comms import locations, on_air
from comms.bridge import Bridge
from comms.mount_manager import MountManager
from comms.protocol import (HUB_SENTINEL, NAME_SLOT_CAMERA, NAMES_SLOTS, NUM_MOUNTS, Cmd, PacketReader,
                            build_packet)
from config import mount_config, name_store
from config.mount_config import load_config
from config.position_store import PositionStore
from motion import joystick
from ui import main_window
from ui.dialogs import location_box
from ui.dialogs.location_box import LocationBox
from ui.widgets.position_grid import ROW_COLORS

Bridge.connect = Bridge.connect_tcp = lambda self, *a, **k: False
joystick._Reader.ensure_running = lambda self: None         # no process looking for controllers
mount_config.CONFIG_FILE = HOME / "config.json"              # not this PC's own settings
MountManager.UNACKED_LIMIT = 10 ** 9                         # nobody here acknowledges anything
clock = [1000.0]
location_box.time = types.SimpleNamespace(monotonic=lambda: clock[0])

app = QApplication([])
app.setStyle("Fusion")


class Windows(QObject):
    """Every window that is shown: a widget made visible before it has its place flashes up
    as one, and takes the app out of full screen on a Mac."""
    shown = []

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            self.shown.append(type(obj).__name__)
        return False


windows = Windows(); app.installEventFilter(windows)


class Log(logging.Handler):
    lines = []
    def emit(self, r):
        if "LOCATION" in r.getMessage(): self.lines.append(r.getMessage())


logging.getLogger("comms").addHandler(Log())
logging.getLogger("comms").setLevel(logging.INFO)


def start():
    """The app, as it opens from its config file, with a hub that has not said a word."""
    global cfg, bridge, mm, w, store
    cfg = load_config(); cfg.numeric_keypad = False
    bridge = Bridge(); mm = MountManager(bridge); store = PositionStore()
    w = main_window.MainWindow(cfg, bridge, mm, store, joystick.JoystickHandler())
    w.resize(1500, 1000); w.show()
    bridge._transport, bridge._connected = types.SimpleNamespace(alive=True, write=lambda b: None), True
    app.processEvents()


def wait(ms):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()


def from_hub(cmd, payload, mount=HUB_SENTINEL):
    rd = PacketReader(); rd.feed(build_packet(mount, cmd, payload))
    for p in rd.packets():
        mm._on_packet(p)
    app.processEvents()


def place(which, there, cams, name, inputs=(1, 2, 3, 4, 5), ip=(192, 168, 10, 240), saved=1,
          state=locations.CONNECTED, who=on_air.ATEM, sw=b"ATEM"):
    """CMD_LOCATION, as firmware/shared/locations.h has it."""
    from_hub(Cmd.LOCATION, bytes([which, there, saved, state, who, len(sw)]) + sw + bytes(ip) + bytes(cams)
             + struct.pack(">5H", *inputs) + name.encode())


def status(mount):
    from_hub(Cmd.STATUS, struct.pack(">BBBBHHBBB", 0, 0, 2, 2, 0, 0, 0xFF, 0xFF, 0), mount)


def table(*cams):
    from_hub(Cmd.MOUNT_TABLE, b"".join(bytes([0x24, 0x6f, 0x28, 0, 1, c]) if c in cams else bytes(6)
                                       for c in range(1, NUM_MOUNTS + 1)))


def named(cam, name):
    """CMD_NAMES: a camera's own name, and none for its positions."""
    from_hub(Cmd.NAMES, bytes([cam, NAMES_SLOTS, len(name)]) + name.encode() + bytes(NAMES_SLOTS))


def to_hub(*cmds):
    """What has gone out of these commands since the last time: (mount, payload)."""
    rd = PacketReader()
    while not bridge._send_queue.empty():
        rd.feed(bridge._send_queue.get())
    return [(p.mount_id, bytes(p.payload)) for p in rd.packets() if p.cmd in cmds]


def one(pkt):
    rd = PacketReader(); rd.feed(pkt)
    return [bytes(p.payload) for p in rd.packets()][0]


rows     = lambda: list(w._grid._row_containers)
on       = lambda: [c for c, r in w._grid._row_containers.items() if not r.overlay.isVisibleTo(w)]
buttons  = lambda: list(w._cam_btns)
colours  = lambda: [main_window.CAM_COLORS[c] for c in rows()]
says     = lambda: w._grid._nothing.text() if w._grid._nothing.isVisibleTo(w) else ""
overhead = lambda: w._place_label.text()
HALL, FOYER = (0, "Concert hall"), (1, "Foyer")

# ---------------------------------------------------------------------------
print("1. Whose cameras:")
start()
assert rows() == buttons() == [1, 2, 3, 4, 5] and overhead() == "" == says(), (rows(), buttons(), overhead())
assert mm.cams == [1, 2, 3, 4, 5] == w._names.shown
print("   a hub that has said nothing: cameras 1 to 5, as ever       OK")
def beat():
    """The heartbeat, twice: how often it asks for the locations."""
    to_hub(); mm._heartbeat(); mm._heartbeat()
    return to_hub(Cmd.LOCATION)
assert beat() == [(HUB_SENTINEL, bytes([locations.OP_ASK]))], "connected, and it does not ask, or again and again"
place(0, 0b1, (1, 2, 3, 4, 5), "Concert hall")
assert rows() == [1, 2, 3, 4, 5] and overhead() == "", "a single location, and its name takes up room"
place(0, 0b11, (1, 2, 3, 4, 5), "Concert hall"); place(1, 0b11, (9, 0, 7, 20, 0), "Foyer")
assert rows() == [1, 2, 3, 4, 5] and overhead() == "Concert hall", (rows(), overhead())
h = w._grid._row_containers[1].height()
for m in (1, 2, 7): status(m)
assert w._active_mount == 1 and mm.state(7).connected and "7" not in w._conn_label.text(), \
    f"another location's camera is news here: {w._conn_label.text()!r}"
limits = struct.pack(">Bii", 2, 1900, 200000)
from_hub(Cmd.LIMITS_FOUND, limits, 7); assert "Limits" not in w._status_label.text(), w._status_label.text()
from_hub(Cmd.LIMITS_FOUND, limits, 2); assert "Cam 2 Slider" in w._status_label.text(), w._status_label.text()
bridge.seconds_since_tracked_tx = lambda: 1e9
to_hub(); mm._heartbeat()
assert sorted(m for m, _ in to_hub(Cmd.GET_CONFIG)) == [1, 2], "it goes on asking another location's cameras"
print("   another location's cameras: no row, no button, no news     OK")
to_hub()
w._here.choose(1); app.processEvents()
assert rows() == buttons() == [9, 7, 20] and overhead() == "Foyer", (rows(), buttons(), overhead())
assert w._active_mount == 7 == w._dispatcher.active_mount_id, f"cam{w._active_mount}, and only cam7 is on"
assert mm.cams == [9, 7, 20] == w._names.shown, (mm.cams, w._names.shown)
assert on() == [7], f"only cam7 is on, and the rows of {on()} look it"
assert [m for m, _ in to_hub(Cmd.GET_CONFIG)] == [7], "the one that is on was not asked for its settings"
print("   the foyer's instead: the one that is on is the chosen one  OK")
assert colours() == [ROW_COLORS[0], ROW_COLORS[2], ROW_COLORS[3]], colours()
wait(20)
assert abs(w._grid._row_containers[7].height() - h) <= 1, \
    f"three rows are {w._grid._row_containers[7].height()} px high, five were {h}"
place(1, 0b11, (9, 6, 7, 20, 0), "Foyer")
assert rows() == [9, 6, 7, 20] and colours() == list(ROW_COLORS[:4]), (rows(), colours())
store.set_label(7, 0, "Bar stool"); w._show_rows()
assert w._grid._buttons[(7, 0)].text() == "Bar stool", "a new row comes up without the names of its positions"
store.set_label(7, 0, "")
print("   colours by place: an empty row keeps those below it theirs OK")

# ---------------------------------------------------------------------------
print("\n2. Names:")
w._names.tick()                            # the link is up, and the hub keeps names
from_hub(Cmd.NAMES_REV, struct.pack(">IBBBB", 5, 2, 32, NAMES_SLOTS, 20))
w._here.choose(0); app.processEvents(); to_hub()
w._here.choose(1); app.processEvents()
asked = [sorted(p) for _, p in to_hub(Cmd.NAMES_GET)]
assert asked and set(sum(asked, [])) == {6, 7, 9, 20}, f"asked for the names of {asked}"
named(7, "Bar"); named(1, "Left")
assert w._cam_btns[7].text() == "Bar", w._cam_btns[7].text()
assert "Left" not in {b.text() for b in w._cam_btns.values()}, "another location's name is on a button here"
w._here.choose(0); app.processEvents()
assert w._cam_btns[1].text() == "Left", f"its name was heard, and is not there: {w._cam_btns[1].text()!r}"
kept = name_store.collect(store, cfg)
assert set(kept["cameras"]) == set(kept["positions"]) == set("12345") and kept["cameras"]["1"] == "Left", \
    f"a set of names has another location's cameras in it, or not all of this one's: {kept['cameras']}"
to_hub(); w._names.set_camera_name(2, "Right")
assert to_hub(Cmd.NAME_SET) == [(HUB_SENTINEL, bytes([2, NAME_SLOT_CAMERA, 5]) + b"Right")]
print("   asked for, shown and changed: the cameras' shown here      OK")

# ---------------------------------------------------------------------------
print("\n3. A change ends what was begun:")
w._set_btn.click(); assert w._set_armed
w._here.choose(1); app.processEvents()
assert not w._set_armed, "SET is still armed: the next tap stores over another camera's position"
w._clear_mode_btn.click(); assert w._clear_mode
w._here.choose(0); app.processEvents()
assert not w._clear_mode and w._cam_btns[1].text() == "Left", (w._clear_mode, w._cam_btns[1].text())
w._run_mode_btn.click(); assert w._run_mode
w._here.choose(1); app.processEvents()
assert not w._run_mode and w._cam_btns[7].text() == "Bar", (w._run_mode, w._cam_btns[7].text())
w._set_btn.click()
place(1, 0b11, (9, 6, 7, 20, 0), "Lobby")
assert w._set_armed and overhead() == "Lobby", "only its name was changed, and SET is gone with it"
w._set_btn.click()
print("   SET, Clear and Run are over; a new name alone ends nothing OK")

# ---------------------------------------------------------------------------
print("\n4. No camera, and no such location:")
w._move_btn.click(); app.processEvents(); assert w._nudge_overlay.isVisible()
place(1, 0b11, (0, 0, 0, 0, 0), "Foyer")
assert rows() == buttons() == [] and "Config > Mounts" in says(), (rows(), says())
assert w._active_mount == 0 and not w._nudge_overlay.isVisible(), "the Move panel is open for no camera"
to_hub()
w._dispatcher._joy = types.SimpleNamespace(connected=True, poll=lambda: True, axes=joystick.JoystickAxes(pan=1.0))
w._dispatcher._tick()
assert to_hub(Cmd.JOG) == [], "the stick drives a camera, and none is chosen"
for button in (w._set_btn, w._clear_mode_btn, w._run_mode_btn):
    button.click(); app.processEvents(); button.click(); app.processEvents()
assert to_hub(Cmd.JOG, Cmd.STORE_POS, Cmd.CLEAR_POS, Cmd.GOTO_SLOT, Cmd.START_RUN) == []
print("   none: the stick drives nothing, and it says where to go    OK")
place(0, 0b01, (1, 2, 3, 4, 5), "Concert hall")
assert rows() == [] and w._here.gone and "no such location" in says(), (rows(), says())
assert overhead() == "", overhead()
print("   its location is gone: said, and not another one's cameras  OK")
w._here.choose(0); app.processEvents()
assert rows() == [1, 2, 3, 4, 5] and says() == "" and w._active_mount in (1, 2)

# ---------------------------------------------------------------------------
print("\n5. Config follows:")


def config(page="General"):
    """The Config window, as its button opens it, on one of its pages."""
    global dlg, tabs, box
    w._open_config(); dlg = w._config_dlg; tabs = dlg._tabs; box = dlg.findChild(LocationBox)
    tabs.setCurrentIndex(names().index(page)); app.processEvents()


def ok():
    """Its OK, which closes it; and opened again."""
    dlg._apply(); app.processEvents()
    assert w._config_dlg is None, "OK does not close it"
    config("Mounts")


names = lambda: [tabs.tabText(i) for i in range(tabs.count())]
place(0, 0b11, (1, 2, 3, 0, 0), "Concert hall"); place(1, 0b11, (9, 6, 7, 20, 0), "Foyer")
table(1, 2, 7, 12)
config()
cam_tabs = lambda: [n for n in names() if n.startswith("Camera ")]
assert cam_tabs() == ["Camera 1", "Camera 2", "Camera 3"], names()
pairs = lambda: [row.title.text() for key, row in dlg._mounts._rows.items() if key.startswith("cam ")]
assert pairs() == ["Left", "Right", "Cam 3", "Cam 7  (Foyer)", "Cam 12  (at no location)"], pairs()
ops = lambda: len([b for b in dlg._ops_grid.findChildren(QPushButton) if b.text() == "Home"])
assert ops() == 6, f"{ops()} Home buttons for three cameras"
kept = dlg._cam_tabs[3]
place(0, 0b11, (3, 1, 0, 12, 0), "Concert hall")
assert cam_tabs() == ["Camera 3", "Camera 1", "Camera 12"] and dlg._cam_tabs[3] is kept, \
    f"{cam_tabs()}; what was typed in Camera 3's is {'there' if dlg._cam_tabs.get(3) is kept else 'gone'}"
assert ops() == 6 and pairs() == ["Cam 3", "Left", "Cam 12", "Cam 2  (at no location)", "Cam 7  (Foyer)"], pairs()
for m in (3, 1, 12): status(m)
mm._hb_timer.stop()                  # it asks every camera, every few seconds: this is about the tabs
to_hub()
for i in range(tabs.count()):
    if tabs.tabText(i).startswith("Camera "):
        tabs.setCurrentIndex(i); app.processEvents()
assert [m for m, _ in to_hub(Cmd.GET_CONFIG)] == [3, 1, 12], "a tab asks another camera for its settings"
mm._hb_timer.start()
print("   a tab for each, in order; Homing; every pairing with where OK")

# ---------------------------------------------------------------------------
assert Windows.shown == ["MainWindow", "ConfigDialog"], f"windows that were shown: {Windows.shown}"
print("   and no window flashed up at any of these changes           OK")

# ---------------------------------------------------------------------------
print("\n6. Config > Mounts > Location:")
place(0, 0b1, (1, 2, 3, 4, 5), "", inputs=(1, 2, 3, 0, 12), sw=b"ATEM 2 M/E Constellation HD")
tabs.setCurrentIndex(names().index("Mounts")); to_hub()
fields = lambda: (box._name.text(), box._address.text(), tuple(s.value() for s in box._cams),
                  tuple(s.value() for s in box._inputs))
FIVE, IN = (1, 2, 3, 4, 5), (1, 2, 3, 0, 12)
assert fields() == ("", "192.168.10.240", FIVE, IN), fields()
assert box._inputs[3].text() == "none" and box._state.text() == "Connected to ATEM 2 M/E Constellation HD."
assert not box._here_box.isVisible() and not box._remove.isEnabled() and not box._which.isEnabled(), \
    "a single location, and there is something to choose"
print("   what the hub has; with one location nothing to choose      OK")


def leave(field):
    """As the next field does.  Without a window system no field has the focus to lose."""
    app.sendEvent(field, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.TabFocusReason))


def sent():
    return [p for _, p in to_hub(Cmd.LOCATION) if p[0] != locations.OP_ASK]


ok(); assert sent() == [], "nothing was changed, and it was sent"


def set_to(number=0, name="", address="192.168.10.240", cams=FIVE, inputs=IN):
    return [one(locations.pkt_set(locations.Location(number, address, cams, inputs, name)))]


def again(**has):
    """The hub's next answer, which comes every 2 s, with what it has at the time."""
    has = {"name": "", "ip": (192, 168, 10, 240), "cams": FIVE, "inputs": IN, **has}
    place(0, 0b1, has["cams"], has["name"], inputs=has["inputs"], ip=has["ip"], state=locations.CALLING,
          who=on_air.NOBODY, sw=b"")


box._address.selectAll()
QTest.keyClicks(box._address, "10.0.0")
again()
assert box._address.text() == "10.0.0", "the hub's next answer went over what is being typed"
QTest.keyClick(box._address, Qt.Key.Key_Return)
assert sent() == [] and "not an address" in box._state.text(), box._state.text()
again()
assert box._address.text() == "10.0.0" and "not an address" in box._state.text(), "it is gone, without a word"
print("   half an address: goes nowhere, says so, and stays          OK")
QTest.keyClicks(box._address, ".9"); QTest.keyClick(box._address, Qt.Key.Key_Return)
assert sent() == set_to(address="10.0.0.9"), "Enter does not send it"
again(ip=(10, 0, 0, 9))
assert box._state.text().startswith("No answer from 10.0.0.9"), box._state.text()
box._inputs[1].selectAll(); QTest.keyClicks(box._inputs[1], "7")
assert sent() == [], "sent while it is being typed"
again(ip=(10, 0, 0, 9)); leave(box._inputs[1])
assert sent() == set_to(address="10.0.0.9", inputs=(1, 7, 3, 0, 12)), "the next field does not send it"
again(ip=(10, 0, 0, 9), inputs=(1, 7, 3, 0, 12))
box._name.selectAll(); QTest.keyClicks(box._name, "Hall"); leave(box._name)
assert sent() == set_to(name="Hall", address="10.0.0.9", inputs=(1, 7, 3, 0, 12)), "its name is not sent"
again(name="Hall", ip=(10, 0, 0, 9), inputs=(1, 7, 3, 0, 12))
box._inputs[4].selectAll(); QTest.keyClicks(box._inputs[4], "5")
ok(); assert sent() == set_to(name="Hall", address="10.0.0.9", inputs=(1, 7, 3, 0, 5)), \
    "OK does not count what was being typed"
again(name="Hall", ip=(10, 0, 0, 9), inputs=(1, 7, 3, 0, 5))
box._address.selectAll(); QTest.keyClick(box._address, Qt.Key.Key_Delete)
QTest.keyClick(box._address, Qt.Key.Key_Return)
assert sent() == set_to(name="Hall", address="", inputs=(1, 7, 3, 0, 5)), "the address cannot be taken away"
again(); box._name.setText("")
print("   Enter, the next field and OK; no address is one as well    OK")
box._cams[4].selectAll(); QTest.keyClicks(box._cams[4], "2"); leave(box._cams[4])
assert sent() == [] and box._state.text() == "Camera 2 is there twice.", box._state.text()
again()
assert box._cams[4].value() == 2, "it is gone, without a word"
again(); box._cams[4].setValue(3)                              # with its arrows
assert sent() == [] and box._state.text() == "Camera 3 is there twice.", box._state.text()
again()
assert box._cams[4].value() == 3, "the hub's next answer went over it, without a word"
box._cams[4].selectAll(); QTest.keyClicks(box._cams[4], "20"); leave(box._cams[4])
assert sent() == set_to(cams=(1, 2, 3, 4, 20)), "camera 20 cannot be put here"
again(cams=(1, 2, 3, 4, 20))
assert rows() == [1, 2, 3, 4, 20] and cam_tabs()[-1] == "Camera 20", (rows(), cam_tabs())
again()
print("   a camera twice: not sent, and said; any up to 20           OK")

# ---------------------------------------------------------------------------
print("\n7. Another location:")
box._add.click()
assert sent() == [one(locations.pkt_set(mm.locations.new("")))] and mm.locations.new("").number == 1
place(0, 0b11, FIVE, "", inputs=IN); place(1, 0b11, (0,) * 5, "", inputs=(0,) * 5, ip=(0,) * 4, state=0, who=0, sw=b"")
assert box._number == 1 and box._which.currentText() == "Location 2", (box._number, box._which.currentText())
assert box._here_box.isVisible() and not box._here_box.isChecked() and rows() == [1, 2, 3, 4, 5], \
    "looking at another one is not being there"
box._cams[0].selectAll(); QTest.keyClicks(box._cams[0], "6"); leave(box._cams[0])
assert sent() == [one(locations.pkt_set(locations.Location(1, "", (6, 0, 0, 0, 0), (0,) * 5, "")))]
place(1, 0b11, (6, 0, 0, 0, 0), "Foyer", inputs=(0,) * 5, ip=(0,) * 4, state=0, who=0, sw=b"")
box._here_box.click(); app.processEvents()
assert rows() == [6] and overhead() == "Foyer" and cam_tabs() == ["Camera 6"] and box._here_box.isChecked()
assert not box._here_box.isEnabled(), "a PC can be nowhere"
print("   added, looked at, and then this PC is there                OK")
box._which.setCurrentIndex(0); box._which.activated.emit(0)
assert fields()[2] == FIVE and rows() == [6]
box._address.selectAll(); QTest.keyClicks(box._address, "10.0.0.7")
box._which.setCurrentIndex(1); box._which.activated.emit(1)
assert sent() == set_to(address="10.0.0.7") and box._number == 1 and box._address.text() == "", \
    "what was being typed went to the other one, or nowhere"
print("   what was being typed goes to the one it was typed for      OK")
asked = []
location_box.yes_or_no = lambda parent, title, text: asked.append(text) or len(asked) > 1
box._remove.click(); assert sent() == [] and "Foyer" in asked[0], "removed without a yes"
box._remove.click(); assert sent() == [one(locations.pkt_remove(1))]
place(0, 0b1, FIVE, "", ip=(10, 0, 0, 7))
assert box._number == 0 and rows() == [] and "gone" in box._state.text() and box._here_box.isVisible(), \
    (box._number, rows(), box._state.text())
box._here_box.click(); app.processEvents()
assert rows() == [1, 2, 3, 4, 5]
print("   removed after a yes; a PC that was there says so           OK")

# ---------------------------------------------------------------------------
print("\n8. The test, and a hub that says nothing:")
for who, may in ((on_air.NOBODY, True), (on_air.TEST, True), (on_air.OSC, False), (on_air.ATEM, False),
                 (on_air.ATEM | on_air.TEST, False)):
    place(0, 0b1, FIVE, "", who=who, state=locations.SWITCHER_NONE, ip=(0,) * 4, sw=b"")
    assert box._test.isEnabled() == may, f"{who}: the button is {box._test.isEnabled()}"
place(0, 0b1, FIVE, "", who=on_air.NOBODY, state=locations.SWITCHER_NONE, ip=(0,) * 4, sw=b"")
to_hub(); QTest.mouseClick(box._test, Qt.MouseButton.LeftButton)
assert sent() == [one(locations.pkt_test(0))]
print("   not over what a switcher or OSC says                       OK")
bridge._connected = False; mm._heartbeat(); box._ask()
assert mm.locations.all == {}, "the hub is gone, and the next one's locations are mixed with its"
assert box._state.text() == "No connection to the hub." and not box._test.isEnabled() \
    and not box._address.isEnabled() and not box._add.isEnabled(), box._state.text()
assert rows() == [1, 2, 3, 4, 5], "without a hub the rows are gone"
bridge._connected = True; box._ask(); clock[0] += 5.1; box._ask()
assert "newer firmware" in box._state.text(), box._state.text()
print("   no hub, or an old one that never answers: said             OK")
dlg.hide()
assert not box._timer.isActive(), "it goes on asking while it is closed"

# ---------------------------------------------------------------------------
print("\n9. The next start:")
place(0, 0b11, FIVE, "Concert hall"); place(1, 0b11, (6, 0, 7, 0, 0), "Foyer")
w._here.choose(1); app.processEvents()
saved = json.loads(mount_config.CONFIG_FILE.read_text())
assert (saved["location"], saved["rows"], saved["location_name"]) == (1, [6, 0, 7, 0, 0], "Foyer"), saved
w.hide(); start()
assert rows() == [6, 7] and overhead() == "Foyer" and colours() == [ROW_COLORS[0], ROW_COLORS[2]], (rows(), overhead())
assert w._names.shown == [6, 7] == mm.cams
print("   opens as it was, before the hub has said a word            OK")
place(0, 0b11, (6, 0, 7, 0, 0), "Foyer"); place(1, 0b11, (6, 0, 7, 0, 0), "Foyer")
w._here.choose(0); app.processEvents()
assert json.loads(mount_config.CONFIG_FILE.read_text())["location"] == 0, "two that look the same, and the choice is not kept"
saved.update(rows=[6, 6, "x", 21, -1, 3], location=1)
mount_config.CONFIG_FILE.write_text(json.dumps(saved))
assert load_config().rows == [6, 0, 0, 0, 0], load_config().rows
del saved["rows"], saved["location"], saved["location_name"]
mount_config.CONFIG_FILE.write_text(json.dumps(saved))
old = load_config()
assert (old.location, old.rows, old.location_name) == (0, [1, 2, 3, 4, 5], "")
print("   a file from before this, or a damaged one: a usable one    OK")

# ---------------------------------------------------------------------------
print("\n10. In the log:")
Log.lines.clear()
for _ in range(2):
    place(0, 0b11, (1, 0, 3, 0, 0), "Hall", inputs=(7, 0, 0, 0, 0))
    place(1, 0b11, (0,) * 5, "", state=locations.SWITCHER_NONE, ip=(0,) * 4, sw=b"")
place(0, 0b01, (1, 0, 3, 0, 0), "Hall", inputs=(7, 0, 0, 0, 0), state=locations.CALLING)
assert Log.lines == ["LOCATION 1: Hall: cam1 on input 7, cam3; switcher: connected to ATEM at 192.168.10.240",
                     "LOCATION 2: Location 2: no cameras; switcher: no address set",
                     "LOCATION 2 is no longer there",
                     "LOCATION 1: Hall: cam1 on input 7, cam3; switcher: no answer from 192.168.10.240"], Log.lines
print("   a line at each change, none for a repeat                   OK")

print("\nALL CHECKS PASSED", flush=True)
os._exit(0)
