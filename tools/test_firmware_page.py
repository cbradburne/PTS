#!/usr/bin/env python3
"""
Settings > Firmware says the right thing about every board, and its buttons do what
they say.

The page itself (pc_app/ui/dialogs/firmware_page.py) in the real Settings window, with
made-up boards and an updater that only writes down what it was told.

  1. what it says of a board: newest, behind, before there were numbers, gone, gone
     back, newer than this copy; and how to flash it by cable where it has to be
  2. the button for each, and what it does
  3. an update under way, from its turn to its end
  4. all at once; the hub, and a Teensy, whose mount forgets where it is, only after a
     question, and a No leaves the others
  5. boards that turn up while it is open; it rests while it is closed

Run directly, or via tools/run_tests.sh with the rest.
"""
import os
import sys
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
from PyQt6.QtWidgets import QApplication                              # noqa: E402
app = QApplication([])
from comms import fw_versions as fwv, updater as up                   # noqa: E402
from comms.bridge import Bridge                                       # noqa: E402
from comms.mount_manager import MountManager                          # noqa: E402
from config.mount_config import AppConfig                             # noqa: E402
from ui import ask                                                    # noqa: E402
from ui.dialogs.config_dialog import ConfigDialog                     # noqa: E402
from ui.dialogs.firmware_page import FirmwarePage                     # noqa: E402

R, B = fwv.Release, datetime(2026, 12, 25, 1, 2)
def rec(kind, version, flags=fwv.FLAG_WIRELESS): return fwv.FwRecord(kind, version, flags, B, b"abcd")

cfg = AppConfig(); cfg.numeric_keypad = False; cfg.mount(2).label = "Balcony"
br = Bridge(); mm = MountManager(br)
br.firmware.versions = fwv.Versions({
    "hub": [R(1, "2026-12-25", "One.")], "sat": [R(2, "2027-01-02", "Its name is kept."), R(1, "2026-12-25", "One.")],
    "amoled": [R(3, "2027-01-03", "Red."), R(2, "2027-01-02", "Green."), R(1, "2026-12-25", "One.")],
    "teensyts3": [R(1, "2026-12-25", "One.")], "p4display": [R(1, "2026-12-25", "One.")]})
DID = []
U = br.updater
U.start   = lambda boards: DID.append(("start", [b.name for b in boards]))
U.cancel  = lambda name: DID.append(("cancel", name))
U.restart = lambda name: DID.append(("restart", name))
asked = []; answer = [True]
ask.yes_or_no = lambda parent, title, text: (asked.append(text), answer[0])[1]

def put(name, addr, node, record, ago=1.0):
    br.firmware._boards[node, addr] = fwv.Board(name, addr, node, record, time.monotonic() - ago)

dlg = ConfigDialog(cfg, mm, br)
page = dlg.findChild(FirmwarePage)
tabs = [dlg._tabs.tabText(i) for i in range(dlg._tabs.count())]
assert page is not None and tabs == ["General", "Mounts", "Firmware"] + [f"Camera {n}" for n in range(1, 6)], tabs
assert {c: dlg._tabs.indexOf(t) for c, t in dlg._cam_tabs.items()} == {1: 3, 2: 4, 3: 5, 4: 6, 5: 7}, \
    "a tab asks another camera for its settings"
dlg._tabs.setCurrentIndex(2); dlg.show(); app.processEvents()

def row(name):
    page.refresh()
    r = page._rows[name]
    return (r.title.text(), r.runs.text(), r.state.text() if not r.state.isHidden() else "",
            "" if r.button.isHidden() else r.button.text(), None if r.bar.isHidden() else r.bar.value())


print("1. and 2. what it says, and the button:")
assert not page._none.isHidden() and page._all.isHidden()
put("hub", 0xFE, 0, rec(2, 1)); put("hub display", 0xFD, 3, rec(7, 1, 0))
put("satellite Foyer", 0xF1, 4, rec(3, 1, 0)); put("satellite 2", 0xF2, 4, None)
put("cam1 round screen", 1, 1, rec(4, 1)); put("cam1 Teensy", 1, 2, None)
put("cam2 round screen", 2, 1, rec(4, 3)); put("cam3 round screen", 3, 1, rec(4, 1), 400)
put("cam4 round screen", 4, 1, rec(4, 3, fwv.FLAG_WIRELESS | fwv.FLAG_WENT_BACK)); put("cam5 round screen", 5, 1, rec(4, 9))
flash = "tools/build.sh flash " if os.name != "nt" else r"tools\build.bat flash "
want = {
    "hub":               ("Hub", "Version 1, built 25 Dec 01:02", "The newest", "Send again"),
    "hub display":       ("Hub display", "Version 1, built 25 Dec 01:02", "The newest", ""),
    "satellite Foyer":   ("Satellite\nFoyer", "Version 1, built 25 Dec 01:02",
                          'Version 2 is out: Its name is kept.\nBy cable: SAT_NAME="Foyer" tools/build.sh flash sat', ""),
    "satellite 2":       ("Satellite\n2", "Firmware from before there were version numbers",
                          "Version 2 is out: Its name is kept. One.\nBy cable: tools/build.sh flash sat", ""),
    "cam1 round screen": ("Cam 1\nround screen", "Version 1, built 25 Dec 01:02", "Version 3 is out: Red. Green.", "Update"),
    "cam1 Teensy":       ("Cam 1\nTeensy", "Firmware from before there were version numbers",
                          f"Version 1 is out: One.\nBy cable: {flash}teensyts3", ""),
    "cam2 round screen": ("Balcony\nround screen", "Version 3, built 25 Dec 01:02", "The newest", "Send again"),
    "cam3 round screen": ("Cam 3\nround screen", "Version 1, built 25 Dec 01:02", "Not there: last heard 7 min ago", ""),
    "cam4 round screen": ("Cam 4\nround screen", "Version 3, built 25 Dec 01:02",
                          "Back on this one: the last update did not work out", "Send again"),
    "cam5 round screen": ("Cam 5\nround screen", "Version 9, built 25 Dec 01:02",
                          "Newer than this copy of the project, which stops at version 3: pull it", ""),
}
for name, texts in want.items():
    got = row(name)
    assert got == texts + (None,), f"{name}:\n   {got}\n   instead of\n   {texts}"
assert list(page._rows) == list(want), "not in the order somebody would walk past them"
assert page._none.isHidden() and page._all.isHidden(), "Update all for one board"
put("hub", 0xFE, 0, None)
assert row("hub")[2].endswith("flash hub, or flash hubeth for the wired hub"), row("hub")
put("hub", 0xFE, 0, rec(2, 1)); page.refresh()
for name in ("cam1 round screen", "cam2 round screen"):
    page._rows[name].button.click()
assert DID == [("start", ["cam1 round screen"]), ("start", ["cam2 round screen"])] and not asked, DID
br.firmware.versions, kept = fwv.Versions(), br.firmware.versions
assert row("cam1 round screen")[2:4] == ("This app has no firmware beside it to compare with", "")
br.firmware.versions = kept
print("   ten boards, ten answers   OK")


print("\n3. an update under way:")
name = "cam1 round screen"; DID.clear()
job = U._jobs[name] = up.Job(name, version=3)
for state, fraction, note, words, button, bar in [
        (up.WAITING,    0.0,  "", "Waiting for its turn", "Cancel", None),
        (up.BUILDING,   0.0,  "", "Building the firmware…", "Cancel", None),
        (up.SENDING,    0.43, "", "Sending version 3: 43%", "Cancel", 43),
        (up.SENDING,    1.0,  "it is moving",
         "Version 3 is on it; it restarts as soon as it can: it is moving", "Cancel", 100),
        (up.READY,      1.0,  "it is moving",
         "Version 3 is on it, but it is moving.  Press Restart when it may.", "Restart", None),
        (up.RESTARTING, 1.0,  "", "Restarting…", "", 100),
        (up.FAILED,     0.3,  "the link to it was lost", "Not updated: the link to it was lost", "Update", None)]:
    job.state, job.fraction, job.note = state, fraction, note
    assert row(name)[2:] == (words, button, bar), (state, row(name))
    if button in ("Cancel", "Restart"):
        page._rows[name].button.click()
        assert DID.pop() == (button.lower(), name), DID
job.state = up.DONE; put(name, 1, 1, rec(4, 3))
assert row(name)[2:4] == ("The newest", "Send again")
print("   its words, its bar, and what Cancel and Restart do   OK")


print("\n4. all at once:")
U._jobs.clear(); DID.clear()
put("hub", 0xFE, 0, rec(1, 1)); put(name, 1, 1, rec(4, 1)); put("satellite Foyer", 0xF1, 4, rec(3, 1))
page.refresh()
assert not page._all.isHidden() and page._all.text() == "Update all 2", page._all.text()
page._all.click()
assert DID == [("start", ["satellite Foyer", name])] and not asked, DID
br.firmware.versions.of["hub"].insert(0, R(2, "2027-01-05", "Two.")); page.refresh(); DID.clear()
assert page._all.text() == "Update all 3"
page._all.click()
assert DID == [("start", ["hub", "satellite Foyer", name])] and "no camera can be controlled" in "".join(asked), DID
answer[0] = False; page._all.click(); page._rows["hub"].button.click()
assert DID[1:] == [("start", ["satellite Foyer", name]), ("start", [])] and len(asked) == 3, DID
U._jobs["x"] = up.Job("x", up.SENDING); page.refresh()
assert not page._all.isEnabled()
print("   the hub only after a Yes   OK")

U._jobs.clear(); answer[0] = True; asked.clear(); DID.clear()
teensy = fwv.FLAG_WIRELESS | fwv.FLAG_PLACE_1
put("cam1 Teensy", 1, 2, rec(6, 1, teensy))
assert row("cam1 Teensy")[2:4] == ("The newest", "Send again")
page._rows["cam1 Teensy"].button.click()
assert DID == [("start", ["cam1 Teensy"])] and len(asked) == 1, DID
assert "its stored positions and subjects are gone" in asked[0] and "homed again" in asked[0] and \
    asked[0].endswith("Update it now, on Cam 1?"), asked[0]
for n in (2, 3): put(f"cam{n} Teensy", n, 2, rec(6, 1, teensy))
br.firmware.versions.of["teensyts3"].insert(0, R(2, "2027-01-05", "Two."))
put("hub", 0xFE, 0, rec(1, 2)); page.refresh(); asked.clear(); DID.clear()
page._all.click()
assert len(asked) == 1 and asked[0].endswith("Update them now, on Cam 1, Balcony and Cam 3?"), asked
assert DID == [("start", ["satellite Foyer", name, "cam1 Teensy", "cam2 Teensy", "cam3 Teensy"])], DID
answer[0] = False; page._all.click(); page._rows["cam1 Teensy"].button.click()
assert DID[1:] == [("start", ["satellite Foyer", name]), ("start", [])], DID
for n in (1, 2, 3): del br.firmware._boards[2, n]
print("   nor a Teensy, and it says of which mounts   OK")


print("\n5. while it is open, and closed:")
U._jobs.clear()
assert page._timer.isActive()
put("satellite Hall", 0xF3, 4, rec(3, 2))
end = time.monotonic() + 3
while "satellite Hall" not in page._rows and time.monotonic() < end: app.processEvents(); time.sleep(0.01)
assert "satellite Hall" in page._rows, "a board that turned up is not shown"
dlg._tabs.setCurrentIndex(0); app.processEvents()
assert not page._timer.isActive(), "it goes on looking twice a second behind another tab"
dlg._tabs.setCurrentIndex(2); app.processEvents(); assert page._timer.isActive()
dlg.reject(); app.processEvents(); assert not page._timer.isActive()
print("   a new board has its row; it rests behind another tab and when closed   OK")

print("\nALL CHECKS PASSED")
os._exit(0) if sys.stdout.flush() is None else None
