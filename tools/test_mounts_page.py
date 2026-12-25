#!/usr/bin/env python3
"""
Settings > Mounts lists every mount with the firmware of its two boards, the hub and the
satellites, says the right thing about each, and its buttons do what they say.

The page itself (pc_app/ui/dialogs/mounts_box.py) in the real Settings window, with
made-up boards and an updater that only writes down what it was told.

  1. what it says of a mount, and the one button: Update where something is newer, else a
     greyed-out Current, or why not: off, or only by cable
  2. the hub, its display and the satellites in the same way
  3. what is new, once, however many boards have yet to get it
  4. an update under way, from its turn to its end: a mount's two boards, one after the other
  5. what Update, Cancel, Restart and Forget do; a mount or the hub restarts only after a
     question, and a No leaves the others
  6. mounts and boards that turn up while it is open; it rests while nobody looks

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
from ui.dialogs.mounts_box import AMBER, BLUE, GREY, RED, MountsBox   # noqa: E402

R, B = fwv.Release, datetime(2026, 12, 25, 1, 2)
AIR, T = fwv.FLAG_WIRELESS, fwv.FLAG_WIRELESS | fwv.FLAG_PLACE_1
def rec(kind, version, flags=AIR): return fwv.FwRecord(kind, version, flags, B, b"abcd")
def screen(version, flags=AIR): return rec(4, version, flags)
def teensy(version, flags=T):   return rec(6, version, flags)

cfg = AppConfig(); cfg.numeric_keypad = False; cfg.mount(2).label = "Balcony"
br = Bridge(); mm = MountManager(br)
br.firmware.versions = fwv.Versions({
    "hub": [R(1, "2026-12-25", "One.")], "sat": [R(2, "2027-01-02", "Its name is kept."), R(1, "2026-12-25", "One.")],
    "amoled": [R(3, "2027-01-03", "Red."), R(2, "2027-01-02", "Green."), R(1, "2026-12-25", "One.")],
    "teensyts3": [R(2, "2027-01-02", "Softer."), R(1, "2026-12-25", "One.")], "p4display": [R(1, "2026-12-25", "One.")]})
DID = []
U = br.updater
U.start   = lambda boards: DID.append(("start", [b.name for b in boards]))
U.cancel  = lambda name: DID.append(("cancel", name))
U.restart = lambda name: DID.append(("restart", name))
mm.send_pair_forget = lambda cam: DID.append(("forget", cam))
asked = []; answer = [True]
ask.yes_or_no = lambda parent, title, text: (asked.append((title, text)), answer[0])[1]

def put(name, addr, node, record, ago=1.0):
    br.firmware._boards[node, addr] = fwv.Board(name, addr, node, record, time.monotonic() - ago)
def mount(cam, on_screen, on_teensy, ago=1.0, teensy_ago=None):
    put(f"cam{cam} round screen", cam, 1, on_screen, ago)
    put(f"cam{cam} Teensy", cam, 2, on_teensy, ago if teensy_ago is None else teensy_ago)
def pair(*cams):
    mm._mount_table[:] = [bytes([0xAA, 0, 0, 0, 0, n]) if n in cams else bytes(6) for n in range(1, len(mm._mount_table) + 1)]
    mm.mount_table_updated.emit(mm.mount_table()); app.processEvents()

dlg = ConfigDialog(cfg, mm, br)
page = dlg.findChild(MountsBox)
tabs = [dlg._tabs.tabText(i) for i in range(dlg._tabs.count())]
assert page is not None and tabs == ["General", "Mounts"] + [f"Camera {n}" for n in range(1, 6)], tabs
assert {c: dlg._tabs.indexOf(t) for c, t in dlg._cam_tabs.items()} == {1: 2, 2: 3, 3: 4, 4: 5, 5: 6}, \
    "a tab asks another camera for its settings"
dlg._tabs.setCurrentIndex(1); dlg.show(); app.processEvents()

COLOUR = {AMBER: "amber", BLUE: "blue", RED: "red", GREY: "grey"}
def look(lbl):
    """What a label says, with its colour when it is not the ordinary one; "" if it is not to be seen."""
    colour = next((n for c, n in COLOUR.items() if c in lbl.styleSheet()), "")
    return "" if not lbl.isVisible() else f"{lbl.text()} [{colour}]" if colour else lbl.text()
def row(key):
    page.refresh(); app.processEvents()
    r = page._rows[key]
    b = r.button
    said = "" if not b.isVisible() else b.text() if b.isEnabled() else f"({b.text()})"
    assert not b.isVisible() or ("#59636f" in b.styleSheet()) == (not b.isEnabled()), f"{key}: {said} does not look it"
    names = [n.text() for n in r.names if n.isVisible()]
    assert names in ([], ["Round screen", "Teensy"]), names
    return [look(x) for x in r.runs if x.isVisible()], look(r.state), said, r.bar.value() if r.bar.isVisible() else None
def button(key): return row(key)[2]
def press(key, forget=False):
    r = page._rows[key]
    (r.forget if forget else r.button).click(); app.processEvents()


print("1. a mount, and its button:")
assert [r.title.text() for r in page._rows.values()] == ["Cam 1", "Balcony", "Cam 3", "Cam 4", "Cam 5"]
assert row("cam 3") == (["— unpaired — [grey]"], "", "", None) and not page._rows["cam 3"].forget.isVisible()
assert not page._others_box.isVisible() and not page._news.isVisible() and not page._all.isVisible()
assert row("cam 3")[0] and not [n for n in page._rows["cam 3"].names if n.isVisible()], "it names boards that are not there"
pair(1, 2, 3, 4)
assert row("cam 1") == (["not heard yet [grey]"] * 2, "", "(Offline)", None), row("cam 1")
assert page._rows["cam 1"].forget.isVisible() and not page._rows["cam 5"].forget.isVisible()
assert page._rows["cam 1"].link.text() == "aa:00:00:00:00:01" and page._rows["cam 1"].link.isVisible()
mm.state(1).connected = True
assert row("cam 1") == (["reports within ten seconds [grey]"] * 2, "", "(…)", None), row("cam 1")
put("cam1 round screen", 1, 1, screen(3))
assert button("cam 1") == "(…)", "it is called current before its Teensy has said a word"
mm.state(1).connected = False
assert button("cam 1") == "(Offline)"
BUILT, OLD = ", built 25 Dec 01:02", "from before there were version numbers"
flash = "tools/build.sh flash " if os.name != "nt" else r"tools\build.bat flash "
for (s, t), runs, state, said in [
    ((screen(3), teensy(2)), [f"version 3{BUILT}", f"version 2{BUILT}"], "", "(Current)"),
    ((screen(3), teensy(1)), [f"version 3{BUILT}", "version 1, and 2 is out [amber]"], "", "Update"),
    ((screen(1), teensy(2)), ["version 1, and 3 is out [amber]", f"version 2{BUILT}"], "", "Update"),
    ((screen(1), teensy(1)), ["version 1, and 3 is out [amber]", "version 1, and 2 is out [amber]"], "", "Update"),
    ((screen(3), None),      [f"version 3{BUILT}", f"{OLD}; 2 is out [amber]"], f"Teensy: by cable: {flash}teensyts3 [amber]", "(By cable)"),
    ((None, None),           [f"{OLD}; 3 is out [amber]", f"{OLD}; 2 is out [amber]"],
     f"Round screen: by cable: {flash}amoled\nTeensy: by cable: {flash}teensyts3 [amber]", "(By cable)"),
    ((screen(1), None),      ["version 1, and 3 is out [amber]", f"{OLD}; 2 is out [amber]"], f"Teensy: by cable: {flash}teensyts3 [amber]", "Update"),
    ((screen(3), teensy(1, T | fwv.FLAG_WENT_BACK)), [f"version 3{BUILT}", "version 1, and 2 is out [amber]"],
     "Teensy: back on this version: the last update did not work out [red]", "Update"),
    ((screen(9), teensy(2)), [f"version 9{BUILT}", f"version 2{BUILT}"],
     "Round screen: newer than this copy of the project, which stops at version 3: pull it [amber]", "(Current)"),
]:
    mount(1, s, t)
    assert row("cam 1") == (runs, state, said, None), (row("cam 1"), "instead of", (runs, state, said))
mount(1, screen(1), teensy(1), 400)
assert row("cam 1") == (["version 1, and 3 is out [grey]", "version 1, and 2 is out [grey]"], "Not there: last heard 7 min ago [grey]", "(Offline)", None), row("cam 1")
mount(1, screen(3), teensy(1), 1, 7200)
assert row("cam 1")[1:3] == ("Teensy: not there: last heard 2 h ago [grey]", "(Offline)"), row("cam 1")
mount(1, screen(2), teensy(1), 1, 400)
assert button("cam 1") == "Update", "its round screen can have the newer one meanwhile"
mount(1, screen(3), teensy(2))
br.firmware.versions, kept = fwv.Versions(), br.firmware.versions
assert row("cam 1")[1:3] == ("", ""), "no firmware beside this app, and it knows which is the newest"
br.firmware.versions = kept
print("   up to date it is greyed out and reads Current, behind it reads Update    OK\n"
      "   off, by cable, gone back, ahead of this copy, not heard yet              OK")

print("\n2. the hub and the satellites:")
put("hub", 0xFE, 0, rec(2, 1)); put("hub display", 0xFD, 3, rec(7, 1, 0))
put("satellite Foyer", 0xF1, 4, rec(3, 1, 0)); put("satellite 2", 0xF2, 4, None); put("satellite Hall", 0xF3, 4, rec(3, 1))
for name, want in {
    "hub":             ([f"Version 1{BUILT}"], "", "(Current)", None),
    "hub display":     ([f"Version 1{BUILT}"], "", "(Current)", None),
    "satellite Foyer": (["Version 1, and 2 is out [amber]"], 'By cable: SAT_NAME="Foyer" tools/build.sh flash sat [amber]', "(By cable)", None),
    "satellite 2":     ([f"F{OLD[1:]}; 2 is out [amber]"], "By cable: tools/build.sh flash sat [amber]", "(By cable)", None),
    "satellite Hall":  (["Version 1, and 2 is out [amber]"], "", "Update", None)}.items():
    assert row(name) == want, f"{name}: {row(name)} instead of {want}"
assert page._others_box.isVisible() and [r.title.text() for k, r in page._rows.items() if not k.startswith("cam ")] == \
    ["Hub", "Hub display", "Satellite Foyer", "Satellite 2", "Satellite Hall"], "not in the order somebody would walk past them"
assert all(page._rows[k].forget is None for k in ("hub", "satellite 2"))
put("hub", 0xFE, 0, None)
assert row("hub")[1].startswith("By cable: ") and "flash hub, or flash hubeth for the wired hub" in row("hub")[1], row("hub")
put("hub", 0xFE, 0, rec(2, 1))
print("   each with its version and its button   OK")

print("\n3. what is new:")
page.refresh()
assert page._news.text() == "New in Satellite version 2:  Its name is kept.\nNew in Satellite version 1:  One.", page._news.text()
for n in (1, 2, 3): mount(n, screen(1 if n != 2 else 2), teensy(1))
page.refresh()
assert page._news.text().split("\n")[:3] == ["New in Round screen version 3:  Red.", "New in Round screen version 2:  Green.",
                                             "New in Teensy version 2:  Softer."] and page._news.text().count("Softer") == 1, page._news.text()
for n in (1, 2, 3): mount(n, screen(3), teensy(2), 400)
mount(2, screen(1), teensy(2), 400); page.refresh()
assert "Red" not in page._news.text(), "it tells of what a mount that is off has yet to get"
print("   once for all of them, and none of a mount that is off   OK")

print("\n4. an update under way:")
for k in [k for k in br.firmware._boards if k[0] == 4]: del br.firmware._boards[k]
mount(1, screen(1), teensy(1))
s, t = "cam1 round screen", "cam1 Teensy"
one, two = U._jobs[s], U._jobs[t] = up.Job(s, version=3), up.Job(t, version=2)
for state, fraction, note, after, words, said, bar in [
        (up.WAITING,    0.0,  "", up.WAITING, "Round screen: waiting for its turn [blue]", "Cancel", None),
        (up.BUILDING,   0.0,  "", up.WAITING, "Round screen: building the firmware… [blue]", "Cancel", None),
        (up.SENDING,    0.43, "", up.WAITING, "Round screen: sending version 3: 43% [blue]", "Cancel", 43),
        (up.SENDING,    1.0,  "it is moving", up.WAITING,
         "Round screen: version 3 is on it; it restarts as soon as it can: it is moving [blue]", "Cancel", 100),
        (up.READY,      1.0,  "it is moving", up.DONE,
         "Round screen: version 3 is on it, but it is moving.  Press Restart when it may. [amber]", "Restart", None),
        (up.READY,      1.0,  "it is moving", up.RESTARTING, "Teensy: restarting… [blue]", "Restart", 0),
        (up.RESTARTING, 1.0,  "", up.WAITING, "Round screen: restarting… [blue]", "Cancel", 100),
        (up.RESTARTING, 1.0,  "", up.DONE, "Round screen: restarting… [blue]", "(…)", 100),
        (up.FAILED,     0.3,  "the link to it was lost", up.SENDING, "Teensy: sending version 2: 0% [blue]", "Cancel", 0),
        (up.FAILED,     0.3,  "the link to it was lost", up.DONE, "Round screen: not updated: the link to it was lost [red]", "Update", None)]:
    one.state, one.fraction, one.note, two.state = state, fraction, note, after
    assert row("cam 1")[1:] == (words, said, bar), (state, row("cam 1"))
one.state = two.state = up.DONE; mount(1, screen(3), teensy(2))
assert row("cam 1")[1:] == ("", "(Current)", None), row("cam 1")
print("   its words, its bar, and at the end Current   OK")

print("\n5. what a press does:")
mount(1, screen(1), teensy(1)); U._jobs.clear(); DID.clear(); page.refresh()
press("cam 1")
assert DID == [("start", [s, t])] and len(asked) == 1, (DID, asked)
assert asked[0][0] == "Update the mount" and "stored positions and subjects are gone" in asked[0][1] and \
    "homed again" in asked[0][1] and asked[0][1].endswith("Update Cam 1 now?"), asked
answer[0] = False; DID.clear(); press("cam 1")
assert not DID and len(asked) == 2, "after a No something was started"
mount(1, screen(1), teensy(2)); page.refresh(); asked.clear(); press("cam 1")
assert DID == [("start", [s])] and not asked, "the round screen by itself moves nothing: no question"
DID.clear(); answer[0] = True
one, two = U._jobs[s], U._jobs[t] = up.Job(s, up.SENDING, version=3), up.Job(t, up.WAITING, version=2)
page.refresh(); press("cam 1")
assert DID == [("cancel", s), ("cancel", t)], DID
DID.clear(); one.state = up.RESTARTING; page.refresh(); press("cam 1")
assert DID == [("cancel", t)], "there is no way back for the one that restarts"
DID.clear(); one.state, two.state = up.DONE, up.READY; two.note = "it is moving"; page.refresh(); press("cam 1")
assert DID == [("restart", t)], DID
DID.clear(); one.state, one.note = up.RESTARTING, ""; page.refresh(); press("cam 1")
assert DID == [("restart", t)], f"the round screen restarts already: {DID}"
DID.clear(); one.state, two.state = up.DONE, up.SENDING; mount(1, screen(3), teensy(1)); page.refresh()
two.state = up.FAILED                       # just before the press, and the button still says Cancel
press("cam 1")
assert not DID and not asked and button("cam 1") == "Update", f"a Cancel that came too late: {DID}"
press("cam 2", forget=True)
assert DID == [("forget", 2)], DID
print("   Update after a question, Cancel, Restart, Forget                         OK")

U._jobs.clear(); DID.clear(); asked.clear()
mount(1, screen(1), teensy(1)); mount(2, screen(3), teensy(1)); mount(3, screen(1), teensy(2)); mount(4, screen(1), teensy(1), 400)
put("satellite Hall", 0xF3, 4, rec(3, 1))
page.refresh()
assert page._all.isVisible() and page._all.text() == "Update all 4" and "#59636f" not in page._all.styleSheet(), page._all.text()
page._all.click()
assert DID == [("start", [s, t, "cam2 Teensy", "cam3 round screen", "satellite Hall"])], DID
assert len(asked) == 1 and asked[0][0] == "Update the mounts" and asked[0][1].endswith("Update Cam 1 and Balcony now?"), asked
br.firmware.versions.of["hub"].insert(0, R(2, "2027-01-05", "Two.")); page.refresh(); DID.clear(); asked.clear()
assert page._all.text() == "Update all 5"
page._all.click()
assert DID[0][1][-2:] == ["hub", "satellite Hall"] and "no camera can be controlled" in asked[1][1], (DID, asked)
answer[0] = False; DID.clear(); page._all.click(); press("hub")
assert DID == [("start", ["cam3 round screen", "satellite Hall"])], DID
U._jobs["x"] = up.Job("x", up.SENDING); page.refresh()
assert not page._all.isEnabled() and "#59636f" in page._all.styleSheet(), "it cannot be pressed now, and does not look it"
U._jobs.clear(); answer[0] = True
for n in (2, 3): mount(n, screen(3), teensy(2))
put("hub", 0xFE, 0, rec(1, 2)); put("satellite Hall", 0xF3, 4, rec(3, 2)); page.refresh()
assert not page._all.isVisible(), "Update all for a single one"
print("   all at once; a mount or the hub only after a Yes                         OK")

print("\n6. while it is open, and closed:")
def until(what, text):
    end = time.monotonic() + 3
    while not what() and time.monotonic() < end: app.processEvents(); time.sleep(0.01)
    assert what(), text
assert page._timer.isActive()
put("satellite Attic", 0xF4, 4, rec(3, 2))
until(lambda: "satellite Attic" in page._rows, "a board that turned up is not shown")
put("cam7 Teensy", 7, 2, teensy(2))
until(lambda: "cam 7" in page._rows and page._rows["cam 7"].title.text() == "Cam 7", "a mount that is on is not shown")
assert not page._rows["cam 7"].forget.isVisible(), "Forget for one that is not in the hub's table"
assert [r.title.text() for r in page._rows.values()][5] == "Cam 7", "it is not below the ones shown here"
pair(1, 2, 3, 4, 7)
assert page._rows["cam 7"].forget.isVisible()
dlg._tabs.setCurrentIndex(0); app.processEvents()
assert not page._timer.isActive(), "it goes on looking twice a second behind another tab"
dlg._tabs.setCurrentIndex(1); app.processEvents(); assert page._timer.isActive()
dlg.reject(); app.processEvents(); assert not page._timer.isActive()
print("   a new one has its row; it rests behind another tab and when closed   OK")

print("\nALL CHECKS PASSED")
os._exit(0) if sys.stdout.flush() is None else None
