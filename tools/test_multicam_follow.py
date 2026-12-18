"""Watch-only following: who each camera would follow, and whether it would move.

The multicam tracker (multicam/follow.py) moves nothing yet.  What it shows is
meant to be what the PC tracker would do with the same picture, so that a
night of watching it says whether following five cameras this way can work.

WHAT THIS TEST IS PROTECTING.

  the PC tracker's numbers  the hold box, the arrival margin, the same-person
                            overlap, the re-find reach and the give-up time are
                            read from pc_app/cv/tracking_loop.py: a change made
                            there and not here fails
  a pick is who was clicked the smallest box under the click (the person in
                            front); a click beside a small figure's head picks
                            them; a click on nobody changes nothing
  the same person           kept round after round by overlap, and by the
                            nearest head when they move fast; never handed to
                            someone far away
  gone                      searching at once; given up after the PC tracker's
                            time; found again before that, and it carries on
  hold or move              each axis for itself, as the PC tracker: hold until
                            the head leaves the box, then move until it is back
                            within the arrival margin; a hold box of 0 always
                            moves; a pick re-centres

Run directly, or via tools/run_tests.sh with the rest.
"""
import json
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "pc_app"))

import multicam.follow as fl                       # noqa: E402
from cv.tracker import Person                      # noqa: E402

W, H = 960, 540
THIRD = 1 / 3


def person(hx, hy, w=100, h=300, src="face"):
    """Someone whose head is at (hx, hy), their box hanging from just above it."""
    return Person((int(hx - w / 2), int(hy - 20), w, h), (float(hx), float(hy)), src)


def follower(people, hold=fl.HOLD_FRACTION, now=0.0):
    f = fl.Follower()
    f.update(people, W, H, THIRD, hold, now)
    return f


# ---- 1. the PC tracker's numbers --------------------------------------------------
print("1. the PC tracker's numbers:")
src = (REPO / "pc_app" / "cv" / "tracking_loop.py").read_text()
for name in ("HOLD_FRACTION", "ARRIVE_FRACTION", "IOU_REANCHOR", "REACQUIRE_WIDTHS", "MAX_LOST_S"):
    m = re.search(rf"^{name}\s*=\s*([0-9.]+)", src, re.M)
    assert m, f"{name} is no longer in tracking_loop.py — what replaced it?"
    assert float(m.group(1)) == getattr(fl, name), \
        f"{name}: the PC tracker has {m.group(1)}, the multicam tracker {getattr(fl, name)}"
assert re.search(r"_target_cy\s*=\s*-self\._frame_h\s*/\s*6", src), \
    "the PC tracker's default aim is no longer a sixth above the middle (a third down)"
from multicam.layout import DEFAULT_HEAD_HEIGHT  # noqa: E402
assert abs(DEFAULT_HEAD_HEIGHT - THIRD) < 1e-9
print("   hold box, arrival, overlap, re-find reach, give-up time, aim height: the same   OK")

# ---- 2. a pick is who was clicked ---------------------------------------------------
print("\n2. a pick:")
back = Person((100, 100, 300, 420), (250.0, 140.0), "face")
front = Person((180, 160, 120, 300), (240.0, 190.0), "face")
small = Person((800, 300, 20, 60), (810.0, 305.0), "shoulders")
f = follower([back, front, small])
assert f.pick_at(220, 300) and f.state == "following" and f.picked == 1, \
    f"a click where two people overlap did not pick the one in front: picked {f.picked}"
assert f.pick_at(845, 322) and f.picked == 2, \
    "a click just beside a small figure's head did not pick them"
assert not f.pick_at(600, 40) and f.picked == 2 and f.state == "following", \
    "a click on nobody changed who was followed"
idle = follower([back])
assert not idle.pick_at(900, 500) and idle.state == "idle"
assert not follower([]).pick_central()
f = follower([person(100, 100), person(470, 190), person(900, 100)])
assert f.pick_central() and f.picked == 1, "Follow centre did not pick the head nearest the target"
print("   the one in front; beside a small figure's head; nobody: nothing changes;\n"
      "   Follow centre picks the head nearest the target   OK")

# ---- 3. the same person, round after round -------------------------------------------
print("\n3. the same person:")
a, b = person(300, 150), person(700, 150)
f = follower([a, b])
assert f.pick_at(300, 250)
t = 0.0
for step in range(1, 6):                                   # A walks right, 20 px a round
    t += 0.1
    a2, b2 = person(300 + 20 * step, 150), person(700 - 10 * step, 150)
    f.update([b2, a2], W, H, THIRD, fl.HOLD_FRACTION, t)   # listed in another order
    assert f.state == "following" and f.picked == 1 and f.aim[0] == 300 + 20 * step, \
        f"round {step}: lost A or took B ({f.state}, picked {f.picked}, aim {f.aim})"
x = f.aim[0]
t += 0.1
f.update([person(x + 140, 150), person(560, 150)], W, H, THIRD, fl.HOLD_FRACTION, t)
assert f.state == "following" and f.aim[0] == x + 140, \
    f"a fast step (no overlap, head 140 px on) was not followed: aim {f.aim}"
t += 0.1
f.update([person(60, 400)], W, H, THIRD, fl.HOLD_FRACTION, t)
assert f.state == "searching" and f.picked is None, \
    f"followed person gone, the only one left 500 px away was taken: {f.state} {f.aim}"
print("   kept by overlap in any order, and by the head on a fast step;\n"
      "   never handed to someone far away   OK")

# ---- 4. gone --------------------------------------------------------------------------
print("\n4. gone:")
f = follower([a])
assert f.pick_at(300, 250)
f.update([], W, H, THIRD, fl.HOLD_FRACTION, 10.0)
assert f.state == "searching" and f.moving == [False, False], (f.state, f.moving)
f.update([], W, H, THIRD, fl.HOLD_FRACTION, 10.0 + fl.MAX_LOST_S - 0.1)
assert f.state == "searching", f"given up before {fl.MAX_LOST_S} s"
f.update([a], W, H, THIRD, fl.HOLD_FRACTION, 10.0 + fl.MAX_LOST_S - 0.05)
assert f.state == "following" and f.lost_for == 0, "found again in time, and not followed"
f.update([], W, H, THIRD, fl.HOLD_FRACTION, 20.0)
f.update([], W, H, THIRD, fl.HOLD_FRACTION, 20.0 + fl.MAX_LOST_S)
assert f.state == "lost", f"not given up after {fl.MAX_LOST_S} s: {f.state}"
f.update([a], W, H, THIRD, fl.HOLD_FRACTION, 25.0)
assert f.state == "lost", "given up, then took whoever came along — the operator picks again"
f.release()
assert f.state == "idle" and f.box is None and f.moving == [False, False]
print(f"   searching at once; found again within {fl.MAX_LOST_S} s; given up at {fl.MAX_LOST_S} s\n"
      "   and stays so; Release clears it   OK")

# ---- 5. hold or move --------------------------------------------------------------------
print("\n5. hold or move:")
TX, TY = W / 2, H * THIRD
hold_x, hold_y = fl.HOLD_FRACTION * W, fl.HOLD_FRACTION * H          # 57.6, 32.4 px
arr_x, arr_y = fl.ARRIVE_FRACTION * W, fl.ARRIVE_FRACTION * H        # 14.4, 8.1 px


def at(f, dx, dy, t):
    """The followed person, with their head (dx, dy) from the target."""
    f.update([person(TX + dx, TY + dy)], W, H, THIRD, f.hold, t)
    return list(f.moving)


f = follower([person(TX + 30, TY + 20)])                  # inside the hold box
assert f.pick_at(TX + 30, TY + 50)
assert f.moving == [True, True], "a pick inside the hold box did not re-centre both axes"
assert at(f, 100, 5, 1) == [True, False], "tilt kept moving within the arrival margin"
assert at(f, arr_x - 1, 5, 2) == [False, False], "pan did not stop within the arrival margin"
assert at(f, hold_x - 1, hold_y - 1, 3) == [False, False], "moved while the head was in the hold box"
assert at(f, hold_x + 1, 0, 4) == [True, False], "pan did not start when the head left the box"
assert at(f, 30, -(hold_y + 1), 5) == [True, True], \
    "pan stopped short of the arrival margin, or tilt did not start"
assert f.err[0] == 30 and f.err[1] < 0, f"the error's signs are wrong: {f.err}"
f.hold = 0.0
for i in range(3):
    assert at(f, 1, 1, 6 + i) == [True, True], "a hold box of 0 did not follow every movement"
snap = f.snapshot()
json.dumps(snap)
assert snap["state"] == "following" and snap["picked"] == 0 and snap["hold"] == 0.0
print("   each axis for itself; holds in the box, moves out of it until within the\n"
      "   arrival margin; 0 follows everything; what the page is sent is JSON   OK")

print("\nALL CHECKS PASSED")
