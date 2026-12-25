"""The red and green borders in the PC app.

The app's whole main window, joined to a stand-in for the link.  Which cameras it shows, and
the switcher's settings in Config: tools/test_locations_app.py.

WHAT THIS TEST IS PROTECTING.

  the borders     red round the row of the camera on air and green round the one on
                  preview, by the picture; on top of the grey of a mount that is off,
                  since its camera can still be on air; and no press ends in them
  old news        nothing heard for 15 s, nobody any more, no hub: no border
  the log         one line at each change, none for a repeat: that is where it is looked
                  up which camera was on air when something went wrong
  another room    the borders go with the camera, whichever row it is on, and a camera
                  that is not shown here has none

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
    print("no PyQt6 — skipping the borders in the PC app.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

HOME = pathlib.Path(tempfile.mkdtemp(prefix="onairapp-"))
os.environ["HOME"] = os.environ["USERPROFILE"] = str(HOME)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(REPO / "pc_app"))

from PyQt6.QtCore import QEventLoop, QPoint, QTimer
from PyQt6.QtWidgets import QApplication

from comms import on_air
from comms.bridge import Bridge
from comms.mount_manager import MountManager
from comms.protocol import HUB_SENTINEL, Cmd, PacketReader, build_packet
from config import mount_config
from config.mount_config import AppConfig
from config.position_store import PositionStore
from motion import joystick
from ui import main_window

Bridge.connect = Bridge.connect_tcp = lambda self, *a, **k: False
joystick._Reader.ensure_running = lambda self: None         # no process looking for controllers
mount_config.CONFIG_FILE = HOME / "config.json"              # not this PC's own settings
clock = [1000.0]
on_air.time = types.SimpleNamespace(monotonic=lambda: clock[0])


class Keep(logging.Handler):
    lines = []
    def emit(self, r): self.lines.append(r.getMessage())


logging.getLogger("comms").addHandler(Keep())
logging.getLogger("comms").setLevel(logging.INFO)

app = QApplication([])
app.setStyle("Fusion")
cfg = AppConfig(); cfg.numeric_keypad = False
bridge = Bridge()
mm = MountManager(bridge)
w = main_window.MainWindow(cfg, bridge, mm, PositionStore(), joystick.JoystickHandler())
w.resize(1500, 1000); w.show()
bridge._transport, bridge._connected = types.SimpleNamespace(alive=True, write=lambda b: None), True


def wait(ms):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()


def from_hub(cmd, payload):
    rd = PacketReader(); rd.feed(build_packet(HUB_SENTINEL, cmd, payload))
    for p in rd.packets():
        mm._on_packet(p)
    app.processEvents()


def say(who, program=(), preview=()):
    bits = lambda cams: sum(1 << (c - 1) for c in cams)
    from_hub(Cmd.ON_AIR, struct.pack(">BII", who, bits(program), bits(preview)))


RED, GREEN = "#ff1a1a", "#00e05a"
rows = w._grid._row_containers


def edge(cam, px):
    """The picture of its row, so many pixels in from the left edge, half way down."""
    r = rows[cam]
    return r.grab().toImage().pixelColor(px, r.height() // 2).name()


def borders():
    return "".join({RED: "R", GREEN: "G"}.get(edge(c, 1), ".") for c in range(1, 6))


# ---------------------------------------------------------------------------
print("1. The borders round the rows:")
wait(20)
assert borders() == ".....", f"before anybody says anything: {borders()}"
say(on_air.ATEM, [3], [2])
assert borders() == ".GR..", borders()
h = rows[3].height()
wide = [sum(edge(c, k) == colour for k in range(40)) for c, colour in ((3, RED), (2, GREEN))]
assert abs(wide[0] - 11 * h / 178) <= 1 and abs(wide[1] - 6 * h / 178) <= 1 and wide[0] > wide[1], (h, wide)
say(on_air.ATEM, [3, 1], [3, 5])
assert borders() == "R.R.G", f"on both at once is on air: {borders()}"
print(f"   red {wide[0]} px, green {wide[1]} px, on rows {h} px high           OK")
assert not mm.state(3).connected and rows[3]._overlay.isVisible(), "no mount is on here, so its row is grey"
print("   on top of the grey of a mount that is off           OK")
for at in (QPoint(3, h // 2), QPoint(rows[3].width() // 2, 3)):
    assert rows[3].childAt(at) is not rows[3].on_air, "a press ends in the border"
print("   a press goes through to what is under it            OK")

# ---------------------------------------------------------------------------
print("\n2. No border rather than an old one:")
clock[0] += 14.9; w._watch_hub()
assert borders() == "R.R.G"
clock[0] += 0.2; w._watch_hub()
assert borders() == ".....", f"15.1 s after the last word: {borders()}"
say(on_air.OSC, [4]); assert borders() == "...R."
say(on_air.NOBODY, [4]); assert borders() == ".....", "nobody says any more"
say(on_air.ATEM, [4]); assert borders() == "...R."
bridge._connected = False; w._watch_hub()
assert borders() == ".....", "the hub is gone, and the border stays"
mm._heartbeat(); bridge._connected = True; w._watch_hub()
assert borders() == ".....", "another hub, or the same again, has not said anything yet"
print("   not heard for 15 s, nobody any more, no hub         OK")

# ---------------------------------------------------------------------------
print("\n3. The log:")
Keep.lines.clear()
for _ in range(3): say(on_air.ATEM, [2], [1])
say(on_air.ATEM, [1], [2]); say(on_air.NOBODY)
lines = [l for l in Keep.lines if l.startswith("ON AIR")]
assert lines == ["ON AIR: cam2, on preview: cam1  (the switcher)", "ON AIR: cam1, on preview: cam2  (the switcher)",
                 "ON AIR: nobody says any more what is on air: no borders"], lines
print("   a line at each change, none for a repeat            OK")

# ---------------------------------------------------------------------------
print("\n4. Another location's cameras:")
say(on_air.ATEM, [2, 9], [20])
assert borders() == ".R..."
cfg.rows, cfg.location_name = [9, 0, 2, 20, 0], "Foyer"
w._on_place_changed(); app.processEvents(); wait(20)
rows = w._grid._row_containers
now = {c: {RED: "R", GREEN: "G"}.get(edge(c, 1), ".") for c in rows}
assert now == {9: "R", 2: "R", 20: "G"}, f"its rows are there, without what is on air: {now}"
say(on_air.ATEM, [1], [3])
assert {edge(c, 1) for c in rows} & {RED, GREEN} == set(), "a camera that is not here has a border here"
print("   with the camera, on any row, at once; none for others OK")

print("\nALL CHECKS PASSED", flush=True)
os._exit(0)
