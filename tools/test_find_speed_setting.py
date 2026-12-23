"""How fast a find runs at the end stops is a setting, not a rebuild.

StallGuard reads the load from the voltage the turning motor makes.  At a low speed
there is little of it, and an end stop looks much like free running: on the bench's
zoom, at 180 degrees/s, the lowest reading on the way was 28 and the trip point that
noticed the stop in time 24 (2026-12-22).  A faster motor reads higher while it moves
freely.  How much faster is found by trying, and a Teensy in its mount can only be
flashed with the board out, so the speed is set from the Config tab, next to the
threshold it belongs to.

  1. on the wire: behind the threshold in the three commands that carry one, and in
     the config report.  Optional both ways: the displays and the web app send none,
     and a mount without the setting reports none
  2. in the mount: held to its range whoever sent it, kept through a power cut in a
     place of its own, and never at the price of the settings already kept there
  3. in the Config tab: the box shows what the mount holds, is greyed for one that
     has no such setting, and what it says is what Home, Find Limits and Apply use

That a find runs at the speed that is set, and what it does at the slowest and the
fastest, is test_limit_find_run.py's.

Run directly, or via tools/run_tests.sh with the rest.
"""
import os, sys, pathlib, re, shutil, struct, tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from mount_motion_rig import CXX, LIBS, build_both, run_all
from comms import protocol as P
from comms.protocol import Axis, Cmd

# ---- 1. on the wire ----------------------------------------------------------------
print("1. on the wire:")
payload = lambda pkt: pkt[7:-2]
for name, pkt, cmd in (("find limits", P.pkt_find_limits, Cmd.FIND_LIMITS), ("home", P.pkt_find_home, Cmd.FIND_HOME),
                       ("set threshold", P.pkt_set_stall_threshold, Cmd.SET_STALL_THRESHOLD)):
    assert payload(pkt(1, Axis.ZOOM, 60)) == bytes([3, 60]), \
        f"{name} without a speed is {payload(pkt(1, Axis.ZOOM, 60)).hex()}: a mount would take what follows for one"
    got = pkt(1, Axis.ZOOM, 60, 360)
    assert payload(got) == bytes([3, 60, 360 >> 8, 360 & 0xFF]) and got[6] == cmd, f"{name} at 360 degrees/s is {payload(got).hex()}"
print("   two bytes more, and only when there is a speed to set      OK")

report = bytearray(P.CONFIG_REPORT_FIND_SPEED_LEN)
report[0] = 0x04                                   # it has a slider
report[73:75] = bytes([40, 60])
report[79:83] = struct.pack(">HH", 30, 360)
cr = P.decode_config_report(bytes(report))
assert (cr.find_speed_slider, cr.find_speed_zoom) == (30, 360), cr
for older in (79, 77, 75, 73):
    cr = P.decode_config_report(bytes(report[:older]))
    assert (cr.find_speed_slider, cr.find_speed_zoom) == (0, 0), f"a {older}-byte report invents find speeds: {cr}"
print("   and in the config report; older ones claim none            OK")

# ---- 2. in the mount ---------------------------------------------------------------
print("\n2. in the mount:")
if CXX:
    TMP = pathlib.Path(tempfile.mkdtemp(prefix="findspeed-"))
    try:
        exe = build_both(TMP, "speed", r'''
#include "rig.h"
int main() {
    Rig r; auto say = [&](int set) {
        if (set >= 0) { r.m->setFindSpeed(AXIS_SLIDER, (uint16_t)set); r.m->setFindSpeed(AXIS_ZOOM, (uint16_t)set); r.m->setFindSpeed(AXIS_PAN, (uint16_t)set); }
        printf("{\"name\":\"%d\",\"speeds\":[%d,%d]}\n", set, r.m->getFindSpeed(AXIS_SLIDER), r.m->getFindSpeed(AXIS_ZOOM));
    };
    for (int set : {-1, 1, 40, 360, 65535, 0}) say(set);
}
''')
        slowest, fastest = (P.FIND_SPEED_SLIDER_MIN, P.FIND_SPEED_ZOOM_MIN), (P.FIND_SPEED_SLIDER_MAX, P.FIND_SPEED_ZOOM_MAX)
        usual = (P.FIND_SPEED_SLIDER_DEFAULT, P.FIND_SPEED_ZOOM_DEFAULT)
        want = {"-1": usual, "1": slowest, "40": (40, slowest[1]), "360": (fastest[0], 360), "65535": fastest, "0": usual}
        for lib, got in zip(LIBS, run_all([(exe[lib],) for lib in LIBS])):
            got = {k: tuple(d["speeds"]) for k, d in got.items()}
            assert got == want, f"{lib}: set to {[k for k in want if got[k] != want[k]]}, a mount goes at {got}, not {want}"
        print("   held to its range, whoever sent it; 0 is the usual one     OK")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
else:
    print("   no C++ compiler: its range not checked here")

for tree in ("teensy41_mount", "teensy41_mount_ts3"):
    ino = (REPO / f"firmware/{tree}/{tree}.ino").read_text()
    code = re.sub(r"//.*", "", ino)
    body = lambda sig: code[code.index(sig):code.index("\n}\n", code.index(sig))]
    for cmd in ("CMD_FIND_LIMITS", "CMD_FIND_HOME", "CMD_SET_STALL_THRESHOLD"):
        case = code[code.index(f"case {cmd}:"):]
        case = case[:case.index("break;\n        }")]
        assert "take_find_settings(axis, p, len);" in case, f"{tree}: {cmd} does not take the speed"
        go = re.search(r"mount\.find(Limits|Home)\(", case)
        assert not go or case.index("take_find_settings(") < go.start(), f"{tree}: {cmd} sets off before it takes the speed"
    take = body("static void take_find_settings(")
    assert re.search(r"if \(len >= 2 && p\[1\] > 0\)", take) and re.search(r"if \(len >= 4 &&", take), \
        f"{tree}: a command without a threshold, or without a speed, changes the mount's own"
    assert take.index("mount.setFindSpeed(") < take.index("save_find_speeds();"), f"{tree}: the speed is not kept"
    send = body("static void send_config_report(")
    assert "payload[CONFIG_REPORT_FIND_SPEED_LEN]" in send and "payload, CONFIG_REPORT_FIND_SPEED_LEN)" in send, \
        f"{tree}: the config report stops short of the speeds"
    assert re.search(r"write_be16\(payload \+ 79, mount\.getFindSpeed\(AXIS_SLIDER\)\);\s*"
                     r"write_be16\(payload \+ 81, mount\.getFindSpeed\(AXIS_ZOOM\)\);", send), \
        f"{tree}: the config report does not say what the mount goes by"

    # Kept in a region of its own.  In EepromConfig it would need a new magic number,
    # and everything a mount has learnt would be gone with the old one: its speeds,
    # its subjects, its references.
    at = {n: int(v, 0) for n, v in re.findall(r"#define EEPROM_(\w+)\s+(0x[0-9A-Fa-f]+|\d+)", code)}
    assert at["MAGIC"] == 0xCB0C, f"{tree}: EEPROM_MAGIC has moved to {at['MAGIC']:#x}: every mount flashed with this forgets its settings"
    config = code[code.index("struct EepromConfig {"):]
    assert "find_speed" not in config[:config.index("\n};")], f"{tree}: the find speed is in EepromConfig, whose layout may not change"
    regions = sorted([(at["ADDR_LIMITS_MAGIC"], "limits"), (at["ADDR_STALL_MAGIC"], "thresholds"), (at["ADDR_FIND_SPEED_MAGIC"], "find speeds")])
    assert regions[-1][1] == "find speeds" and at["ADDR_FIND_SPEED_MAGIC"] >= at["ADDR_STALL"] + 4 \
        and at["ADDR_FIND_SPEED"] == at["ADDR_FIND_SPEED_MAGIC"] + 2, f"{tree}: kept on top of something else: {at}"
    assert at["ADDR_FIND_SPEED"] + 4 <= 4284, f"{tree}: beyond the end of a Teensy 4.1's EEPROM"
    load = body("static void load_find_speeds(")
    assert load.index("if (magic != EEPROM_MAGIC_FIND_SPEED) return;") < load.index("EEPROM.get(EEPROM_ADDR_FIND_SPEED, _find_speed);"), \
        f"{tree}: a mount that was never given a speed takes whatever lies there for one"
    # First, for eeprom_load() leaves early on a mount whose config is not valid.
    first = body("static void eeprom_load(").split("{", 1)[1].strip()
    assert first.startswith("load_find_speeds();"), f"{tree}: not read at every start"
    # And before the USB cable or the PC could set one: at start-up, after the drivers.
    setup = body("void setup() {")
    assert setup.index("mount.begin();") < setup.index("eeprom_load();"), f"{tree}: begin() would put the usual speed back"
print("   taken from every command that has one, before it sets off  OK")
print("   kept through a power cut, beside the settings already there OK")

# ---- 3. in the Config tab ----------------------------------------------------------
print("\n3. in the Config tab:")
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QObject, pyqtSignal
app = QApplication.instance() or QApplication([])

import ui.dialogs.config_dialog as cd
import ui.dialogs.find_limits_dialog as fl
from config.mount_config import AppConfig

cd.save_config = lambda cfg: None                  # Apply writes the app's own file otherwise


class _Any:
    def __call__(self, *a, **k):  return None
    def connect(self, *a, **k):   return None
    def disconnect(self, *a, **k): return None


class _St:
    last_config_report = None
    active_pt_preset = 2; active_sl_preset = 2
    slider_min = None; slider_max = None
    def __init__(self, connected): self.connected = connected


class _MM(QObject):
    limits_found           = pyqtSignal(int, int, int, int)
    config_report_received = pyqtSignal(int, object)
    mount_status_updated   = pyqtSignal(int)
    def __init__(self): super().__init__(); self.mount_route = [0] * 5; self.asked = []
    def state(self, m):    return _St(m <= 2)
    def mount_table(self): return [b"\x00" * 6] * 5
    def sat_names(self):   return {}
    def send_find_home(self, *a):            self.asked.append(("home", *a))
    def send_set_stall_threshold(self, *a):  self.asked.append(("set", *a))
    def __getattr__(self, n): return _Any()


class _Popup:                                      # Find Limits, as the Config tab opens it
    def __init__(self, mount_id, mm, axis, stall_threshold=80, parent=None, find_speed=None):
        mm.asked.append(("find", mount_id, axis, stall_threshold, find_speed))
    def __getattr__(self, n): return _Any()


fl.FindLimitsDialog = _Popup


def dialog():
    mm = _MM()
    d = cd.ConfigDialog(AppConfig(), mm, _MM())
    app.processEvents()
    return d, mm


def boxes(d, cam):
    return getattr(d, f"_m{cam}_find_speed_slider"), getattr(d, f"_m{cam}_find_speed_zoom")


d, mm = dialog()
for cam in range(1, 6):
    for box, lo, hi, usual in zip(boxes(d, cam), slowest if CXX else (10, 90), fastest if CXX else (50, 900), (25, 180)):
        assert (box.minimum(), box.maximum()) == (lo, hi), f"cam{cam}: offers {box.minimum()} to {box.maximum()}, the mount takes {lo} to {hi}"
        assert not box.isEnabled() and box.value() == usual, f"cam{cam}: a number can be typed before the mount has said it has the setting"
d._do_home_slider(1); d._do_home_zoom(1); d._open_find_limits(1, Axis.ZOOM)
assert [a[-1] for a in mm.asked] == [None] * 3, f"a speed is sent to a mount that has reported none: {mm.asked}"
print("   greyed until the mount says it has one                     OK")

mm.config_report_received.emit(1, P.decode_config_report(bytes(report)))
mm.config_report_received.emit(2, P.decode_config_report(bytes(report[:79])))      # not flashed yet
assert [(b.value(), b.isEnabled()) for b in boxes(d, 1)] == [(30, True), (360, True)], "the boxes do not show what the mount holds"
assert not any(b.isEnabled() for b in boxes(d, 2)), "a mount with older firmware is offered the setting"
mm.asked.clear()
d._do_home_slider(1); d._do_home_zoom(1)
assert mm.asked == [("home", 1, Axis.SLIDER, 40, 30), ("home", 1, Axis.ZOOM, 60, 360)], mm.asked
print("   then what the mount holds                                  OK")

# A number just typed counts at once, with no Apply: tuning is typing one and pressing
# Find Limits, again and again.
mm.asked.clear()
boxes(d, 1)[0].setValue(35); boxes(d, 1)[1].setValue(540); d._m1_sg_zoom.setValue(75)
d._do_home_slider(1); d._do_home_zoom(1); d._open_find_limits(1, Axis.SLIDER); d._open_find_limits(1, Axis.ZOOM)
assert mm.asked == [("home", 1, Axis.SLIDER, 40, 35), ("home", 1, Axis.ZOOM, 75, 540),
                    ("find", 1, Axis.SLIDER, 40, 35), ("find", 1, Axis.ZOOM, 75, 540)], mm.asked
mm.asked.clear()
d._apply()
assert mm.asked == [("set", 1, Axis.SLIDER, 40, 35), ("set", 1, Axis.ZOOM, 75, 540),
                    ("set", 2, Axis.SLIDER, 40, None), ("set", 2, Axis.ZOOM, 60, None)], \
    f"Apply sends {mm.asked}"
print("   what is typed is what Home, Find Limits and Apply use      OK")

# Opened again: from the report the app already has, before the mount answers anew.
class _Known(_St):
    last_config_report = P.decode_config_report(bytes(report))


mm2 = _MM(); mm2.state = lambda m: _Known(True) if m == 1 else _St(False)
d2 = cd.ConfigDialog(AppConfig(), mm2, _MM()); app.processEvents()
assert [(b.value(), b.isEnabled()) for b in boxes(d2, 1)] == [(30, True), (360, True)], "opened again, the boxes do not show what the mount last said"
print("   and it is there when the window is opened again            OK")

print("\nALL CHECKS PASSED")
