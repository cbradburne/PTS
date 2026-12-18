"""The multicam tracker's map of the ATEM multiview: where each camera's window is.

The tracker (multicam/) finds people in every camera's window of the
multiview.  If its map is wrong it looks at the wrong picture — or at half of
one — and whatever it reports about that camera is about something else.

WHAT THIS TEST IS PROTECTING.

  the rig's layout        the default is the operator's multiview: Preview and
                          Program large across the top and never tracked;
                          window 3 is PTS 1
  every layout            the four quadrants, each one large window or four
                          small, give the Constellation's 4, 7, 10, 13 and 16
                          views: every window inside the frame, none
                          overlapping, the whole frame covered, numbered in
                          reading order; 960x540 and 480x270 at 1080p
  what is looked at       the border trimmed all round (scaled from 1080
                          lines), the label strip off the bottom, never under
                          16x16
  a layout change         each camera stays at its place in its quadrant: the
                          quadrants not changed keep their cameras where they
                          were; a split quadrant's camera goes to its top-left
                          small window and back when joined; the other three
                          small windows' cameras are let go
  one camera, one window  a camera given a second window leaves the first
  bad settings            a bad value changes nothing at all; a damaged file
                          gives the defaults, never a crash; saved settings
                          come back the same

Run directly, or via tools/run_tests.sh with the rest.
"""
import json
import pathlib
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "pc_app"))

from multicam.layout import (Config, Window, remap_cameras, usable,  # noqa: E402
                             windows)

LARGE, SMALL = (960, 540), (480, 270)

# ---- 1. every layout ------------------------------------------------------------
print("1. every layout:")
for n_split, views in ((0, 4), (1, 7), (2, 10), (3, 13), (4, 16)):
    split = [q < n_split for q in range(4)]
    ws = windows(1920, 1080, split)
    assert len(ws) == views, f"{n_split} quadrants split gave {len(ws)} windows, not {views}"
    assert [w.index for w in ws] == list(range(views))
    assert [(w.y, w.x) for w in ws] == sorted((w.y, w.x) for w in ws), \
        f"{views} views: not numbered in reading order: {[(w.x, w.y) for w in ws]}"
    cover = [[0] * 16 for _ in range(16)]          # 120x67.5 px cells: overlap/coverage
    for w in ws:
        assert 0 <= w.x and 0 <= w.y and w.x + w.w <= 1920 and w.y + w.h <= 1080, w
        assert (w.w, w.h) == (LARGE if w.large else SMALL), w
        assert w.slot == 0 if w.large else 0 <= w.slot <= 3, w
        for cy in range(w.y * 16 // 1080, (w.y + w.h) * 16 // 1080):
            for cx in range(w.x // 120, (w.x + w.w) // 120):
                cover[cy][cx] += 1
    assert all(v == 1 for row in cover for v in row), \
        f"{views} views: windows overlap or leave part of the frame out"
    assert sum(w.w * w.h for w in ws) == 1920 * 1080
    print(f"   {views:2d} views: in reading order, covering the frame once   OK")

for W, H in ((1280, 720), (1367, 769)):
    for w in windows(W, H, [True, False, True, False]):
        assert w.x + w.w <= W and w.y + w.h <= H, f"{W}x{H}: window {w} reaches past the frame"
print("   720p and an odd-sized frame: every window inside it   OK")

cfg = Config()
wins = windows(1920, 1080, cfg.split)
assert len(wins) == 10 and [w.large for w in wins[:2]] == [True, True] \
    and not any(w.large for w in wins[2:]), \
    f"the default is not the rig's multiview (Preview and Program large, eight small): {cfg.split}"
assert 0 not in cfg.cameras and 1 not in cfg.cameras, \
    f"Preview or Program (windows 1 and 2) is tracked by default: {cfg.cameras}"
assert cfg.cameras.get(2) == 1, f"window 3 is not PTS 1 by default: {cfg.cameras}"
assert sorted(cfg.cameras.values()) == [1, 2, 3, 4, 5]
print("   the default: the rig's 10 views; Preview and Program untracked; window 3 is PTS 1   OK")

# ---- 2. what the detector looks at -------------------------------------------------
print("\n2. what is looked at:")
big = Window(0, 960, 540, 960, 540, True)
assert usable(big, 1080, 4, 0.0) == (964, 544, 952, 532), usable(big, 1080, 4, 0.0)
w720 = Window(0, 0, 0, 640, 360, True)
assert usable(w720, 720, 4, 0.0) == (3, 3, 634, 354), \
    f"the border trim is not scaled from 1080 lines: {usable(w720, 720, 4, 0.0)}"
x, y, w, h = usable(big, 1080, 4, 0.1)
assert (x, y, w) == (964, 544, 952) and h == int(532 * 0.9), (x, y, w, h)
assert usable(Window(0, 0, 0, 10, 10, False), 1080, 4, 0.4)[2:] == (16, 16)
print("   border trimmed, scaled to the frame; label strip off the bottom; never under 16x16   OK")

# ---- 3. a layout change ---------------------------------------------------------------
print("\n3. a layout change:")


def where(cfg):
    """Each camera's window, as (quadrant, slot, x, y)."""
    return {c: (w.quadrant, w.slot, w.x, w.y) for c, w, _ in cfg.camera_windows(1920, 1080)}


cfg = Config()
cfg.update({"split": [False, False, False, True],      # 7 views, bottom right split
            "cameras": {"0": 1, "1": 2, "2": 3, "3": 4, "4": 5}})
before = where(cfg)
cfg.update({"split": [False, True, False, True]})       # split the top right
after = where(cfg)
for cam in (1, 3, 4, 5):
    assert after[cam] == before[cam], \
        f"CAM {cam} moved from {before[cam]} to {after[cam]} when another quadrant was split"
assert after[2] == (1, 0, 960, 0), f"the split quadrant's camera is not top-left in it: {after[2]}"
cfg.update({"split": [False, False, False, True]})      # and join it again
assert where(cfg) == before, f"joining the quadrant again did not put it back: {where(cfg)}"
cfg.update({"split": [False, False, False, False]})     # join the bottom right
after = where(cfg)
assert after.get(4) == (3, 0, 960, 540) and 5 not in after, \
    f"joining a quadrant: its top-left camera should take the large window and the rest go: {after}"
assert all(after[c] == before[c] for c in (1, 2, 3))
assert remap_cameras({0: 1}, [False] * 4, [False] * 4) == {0: 1}
print("   other quadrants' cameras stay; a split quadrant's goes top-left and back;\n"
      "   joining keeps the top-left one and lets the others go   OK")

# ---- 4. one camera, one window -------------------------------------------------------
print("\n4. one camera, one window:")
cfg = Config()
cfg.update({"cameras": {"0": 1, "4": 1, "2": 3}})
assert cfg.cameras == {4: 1, 2: 3}, f"CAM 1 on two windows: {cfg.cameras}"
print("   a camera given a second window leaves the first   OK")

# ---- 5. bad settings ------------------------------------------------------------------
print("\n5. bad settings:")
cfg = Config()
good = cfg.to_json()
for bad in ({"split": [True, False]}, {"cameras": {"0": 9}}, {"cameras": {"16": 1}},
            {"cameras": {"x": 1}}, {"hold": None}, {"detect_hz": "fast"},
            {"split": [True] * 4, "cameras": {"0": 6}},        # a good split with a bad camera
            {"head_height": float("nan")}, [1, 2]):
    try:
        cfg.update(bad)
    except ValueError:
        pass
    else:
        raise AssertionError(f"{bad} was accepted")
    assert cfg.to_json() == good, f"{bad} was refused but changed the settings: {cfg.to_json()}"
cfg.update({"hold": 5, "detect_hz": 0, "inset_px": -3})
assert (cfg.hold, cfg.detect_hz, cfg.inset_px) == (0.2, 1.0, 0.0), \
    f"out-of-range values were not held to their limits: {cfg.to_json()}"
print("   a bad value changes nothing, not even the good values with it;\n"
      "   out-of-range ones are held to their limits   OK")

with tempfile.TemporaryDirectory() as d:
    p = pathlib.Path(d) / "sub" / "multicam.json"
    assert Config.load(p).to_json() == Config().to_json(), "no file did not give the defaults"
    cfg = Config()
    cfg.update({"split": [True, False, False, True], "cameras": {"0": 2, "7": 5},
                "hold": 0.04, "label_strip": 0.12})
    cfg.save(p)
    assert Config.load(p).to_json() == cfg.to_json(), \
        f"saved settings came back different: {Config.load(p).to_json()}"
    assert json.loads(p.read_text())["cameras"] == {"0": 2, "7": 5}
    p.write_text("{ not json")
    assert Config.load(p).to_json() == Config().to_json(), "a damaged file did not give the defaults"
    p.write_text(json.dumps({"cameras": {"0": 99}}))
    assert Config.load(p).to_json() == Config().to_json()
print("   saved and loaded the same; no file or a damaged one gives the defaults   OK")

print("\nALL CHECKS PASSED")
