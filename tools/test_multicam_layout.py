"""The multicam tracker's map of the ATEM multiview: where each camera's window is.

The tracker (docs/multicam/, a page that runs in the browser) finds people in
every camera's window of the multiview.  If its map is wrong it looks at the
wrong picture — or at half of one — and whatever it reports about that camera
is about something else.

The page's own layout.js is RUN IN NODE here, not transcribed: a copy would
only prove that two copies of my understanding agree.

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
  the ATEM's own count    the switcher counts a window by its field of the picture,
                          four to a row: in every one of the 16 layouts, a camera
                          the hub puts in a field is in the window that covers it
  bad settings            a bad value changes nothing at all; a damaged saved
                          copy gives the defaults, never a dead page; saved
                          settings come back the same, those from before there
                          was a location too

Skips cleanly when node is absent — a missing tool, not a failure.  Run
directly, or via tools/run_tests.sh with the rest.
"""
import json
import pathlib
import shutil
import subprocess
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
LAYOUT = REPO / "docs" / "multicam" / "layout.js"
LARGE, SMALL = (960, 540), (480, 270)

if not shutil.which("node"):
    print("node not installed — skipping the multicam page's layout checks.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

HARNESS = r"""
const L = await import(process.argv[2]);
const out = {};
out.layouts = [0, 1, 2, 3, 4].map(n => L.windows(1920, 1080, [0, 1, 2, 3].map(q => q < n)));
out.odd = [[1280, 720], [1367, 769]].map(([W, H]) => ({ W, H, wins: L.windows(W, H, [true, false, true, false]) }));
const def = new L.Config();
out.def = { split: def.split, cameras: def.cameras, wins: L.windows(1920, 1080, def.split) };

out.usable = {
  big: L.usable({ x: 960, y: 540, w: 960, h: 540 }, 1080, 4, 0),
  w720: L.usable({ x: 0, y: 0, w: 640, h: 360 }, 720, 4, 0),
  strip: L.usable({ x: 960, y: 540, w: 960, h: 540 }, 1080, 4, 0.1),
  tiny: L.usable({ x: 0, y: 0, w: 10, h: 10 }, 1080, 4, 0.4),
};

const where = c => Object.fromEntries(c.cameraWindows(1920, 1080).map(([cam, w]) => [cam, [w.quadrant, w.slot, w.x, w.y]]));
const c3 = new L.Config();
c3.update({ split: [false, false, false, true], cameras: { 0: 1, 1: 2, 2: 3, 3: 4, 4: 5 } });   // 7 views
out.change = { before: where(c3) };
c3.update({ split: [false, true, false, true] });      // split the top right
out.change.split = where(c3);
c3.update({ split: [false, false, false, true] });     // and join it again
out.change.rejoined = where(c3);
c3.update({ split: [false, false, false, false] });    // join the bottom right
out.change.joined = where(c3);
out.change.same = L.remapCameras({ 0: 1 }, [false, false, false, false], [false, false, false, false]);

out.fields = [];
for (let bits = 0; bits < 16; bits++) {
  const split = [0, 1, 2, 3].map(q => (bits >> q & 1) === 1);
  out.fields.push({ split, wins: L.windows(1920, 1080, split), fields: L.windows(1920, 1080, split).map(L.fieldOf),
                    all: L.fromFields(split, Object.fromEntries([...Array(16).keys()].map(f => [f, f + 1]))),
                    one: L.fromFields(split, { 14: 20 }), none: L.fromFields(split, {}) });
}

const c4 = new L.Config();
c4.update({ cameras: { 0: 1, 4: 1, 2: 3 } });
out.one = c4.cameras;

const c5 = new L.Config(), good = JSON.stringify(c5.toJSON());
const bad = JSON.parse(process.argv[3]);
bad.push({ head_height: NaN }, { hold: Infinity });
out.bad = bad.map(b => {
  let refused = false;
  try { c5.update(b); } catch (e) { refused = true; }
  return { b: JSON.stringify(b), refused, unchanged: JSON.stringify(c5.toJSON()) === good };
});
c5.update({ hold: 5, detect_hz: 0, inset_px: -3 });
out.clamped = [c5.hold, c5.detect_hz, c5.inset_px];
c5.update({ hold: '0.04' });
out.numberText = c5.hold;

const saved = new L.Config();
saved.update({ split: [true, false, false, true], cameras: { 0: 2, 7: 5 }, hold: 0.04, label_strip: 0.12 });
const text = saved.toText();
out.save = {
  none: JSON.stringify(L.Config.fromText(null).toJSON()) === JSON.stringify(new L.Config().toJSON()),
  same: JSON.stringify(L.Config.fromText(text).toJSON()) === JSON.stringify(saved.toJSON()),
  cameras: JSON.parse(text).cameras,
  damaged: JSON.stringify(L.Config.fromText('{ not json').toJSON()) === JSON.stringify(new L.Config().toJSON()),
  fresh: [new L.Config().by_hand, new L.Config().view],
  hand: (() => { const c = new L.Config(); c.update({ by_hand: true, view: 1, cameras: { 3: 20 } }); return L.Config.fromText(c.toText()).toJSON(); })(),
  before: (() => { const c = L.Config.fromText('{"split":[true,false,false,true],"cameras":{"0":2}}'); return [c.cameras, c.by_hand, c.view]; })(),
  badCam: JSON.stringify(L.Config.fromText('{"cameras": {"0": 99}}').toJSON()) === JSON.stringify(new L.Config().toJSON()),
};
console.log(JSON.stringify(out));
"""

BAD = [{"split": [True, False]}, {"cameras": {"0": 21}}, {"cameras": {"0": 0}}, {"cameras": {"16": 1}},
       {"cameras": {"x": 1}}, {"hold": None}, {"detect_hz": "fast"},
       {"split": [True] * 4, "cameras": {"0": 21}},         # a good split with a bad camera
       {"by_hand": True, "view": 4}, {"view": -1}, {"view": 0.5}, {"view": None},
       {"cameras": {"0": 1.5}}, {"cameras": [1, 2]}, {"hold": True}, {"inset_px": ""},
       [1, 2], None]

with tempfile.TemporaryDirectory() as d:
    h = pathlib.Path(d) / "h.mjs"
    h.write_text(HARNESS)
    r = subprocess.run(["node", str(h), LAYOUT.as_uri(), json.dumps(BAD)],
                       capture_output=True, text=True, timeout=60)
assert r.returncode == 0, f"node failed:\n{r.stderr[:1500]}"
J = json.loads(r.stdout)

# ---- 1. every layout ------------------------------------------------------------
print("1. every layout:")
for n_split, (views, ws) in enumerate(zip((4, 7, 10, 13, 16), J["layouts"])):
    assert len(ws) == views, f"{n_split} quadrants split gave {len(ws)} windows, not {views}"
    assert [w["index"] for w in ws] == list(range(views))
    assert [(w["y"], w["x"]) for w in ws] == sorted((w["y"], w["x"]) for w in ws), \
        f"{views} views: not numbered in reading order: {[(w['x'], w['y']) for w in ws]}"
    cover = [[0] * 16 for _ in range(16)]          # 120x67.5 px cells: overlap/coverage
    for w in ws:
        assert 0 <= w["x"] and 0 <= w["y"] and w["x"] + w["w"] <= 1920 and w["y"] + w["h"] <= 1080, w
        assert (w["w"], w["h"]) == (LARGE if w["large"] else SMALL), w
        assert w["slot"] == 0 if w["large"] else 0 <= w["slot"] <= 3, w
        for cy in range(w["y"] * 16 // 1080, (w["y"] + w["h"]) * 16 // 1080):
            for cx in range(w["x"] // 120, (w["x"] + w["w"]) // 120):
                cover[cy][cx] += 1
    assert all(v == 1 for row in cover for v in row), \
        f"{views} views: windows overlap or leave part of the frame out"
    assert sum(w["w"] * w["h"] for w in ws) == 1920 * 1080
    print(f"   {views:2d} views: in reading order, covering the frame once   OK")

for o in J["odd"]:
    for w in o["wins"]:
        assert w["x"] + w["w"] <= o["W"] and w["y"] + w["h"] <= o["H"], \
            f"{o['W']}x{o['H']}: window {w} reaches past the frame"
print("   720p and an odd-sized frame: every window inside it   OK")

wins, cams = J["def"]["wins"], {int(k): v for k, v in J["def"]["cameras"].items()}
assert len(wins) == 10 and [w["large"] for w in wins[:2]] == [True, True] \
    and not any(w["large"] for w in wins[2:]), \
    f"the default is not the rig's multiview (Preview and Program large, eight small): {J['def']['split']}"
assert 0 not in cams and 1 not in cams, \
    f"Preview or Program (windows 1 and 2) is tracked by default: {cams}"
assert cams.get(2) == 1, f"window 3 is not PTS 1 by default: {cams}"
assert sorted(cams.values()) == [1, 2, 3, 4, 5]
print("   the default: the rig's 10 views; Preview and Program untracked; window 3 is PTS 1   OK")

# ---- 2. what the detector looks at -------------------------------------------------
print("\n2. what is looked at:")
U = J["usable"]
assert U["big"] == [964, 544, 952, 532], U["big"]
assert U["w720"] == [3, 3, 634, 354], f"the border trim is not scaled from 1080 lines: {U['w720']}"
x, y, w, h = U["strip"]
assert (x, y, w) == (964, 544, 952) and h == int(532 * 0.9), U["strip"]
assert U["tiny"][2:] == [16, 16], U["tiny"]
print("   border trimmed, scaled to the frame; label strip off the bottom; never under 16x16   OK")

# ---- 3. a layout change ---------------------------------------------------------------
print("\n3. a layout change:")
C = {k: {int(c): tuple(v) for c, v in J["change"][k].items()}
     for k in ("before", "split", "rejoined", "joined")}
before, after = C["before"], C["split"]
for cam in (1, 3, 4, 5):
    assert after[cam] == before[cam], \
        f"PTS {cam} moved from {before[cam]} to {after[cam]} when another quadrant was split"
assert after[2] == (1, 0, 960, 0), f"the split quadrant's camera is not top-left in it: {after[2]}"
assert C["rejoined"] == before, f"joining the quadrant again did not put it back: {C['rejoined']}"
joined = C["joined"]
assert joined.get(4) == (3, 0, 960, 540) and 5 not in joined, \
    f"joining a quadrant: its top-left camera should take the large window and the rest go: {joined}"
assert all(joined[c] == before[c] for c in (1, 2, 3))
assert J["change"]["same"] == {"0": 1}, J["change"]["same"]
print("   other quadrants' cameras stay; a split quadrant's goes top-left and back;\n"
      "   joining keeps the top-left one and lets the others go   OK")

# ---- 4. one camera, one window -------------------------------------------------------
print("\n4. one camera, one window:")
assert J["one"] == {"4": 1, "2": 3}, f"PTS 1 on two windows: {J['one']}"
print("   a camera given a second window leaves the first   OK")

# ---- 5. the ATEM's own count -----------------------------------------------------------
print("\n5. the ATEM's own count:")
for o in J["fields"]:
    # The field in the top left corner of each window, on a grid of 4 x 4.
    want = [4 * (w["y"] // 270) + w["x"] // 480 for w in o["wins"]]
    assert o["fields"] == want, f"{o['split']}: the windows' fields are {o['fields']}, by their place {want}"
    assert o["all"] == {str(i): f + 1 for i, f in enumerate(want)}, f"{o['split']}: {o['all']}"
    assert o["one"] == ({str(want.index(14)): 20} if 14 in want else {}) and o["none"] == {}, f"{o['split']}: {o['one']}"
print("   all 16 layouts: a window is counted by the field in its top left corner, and a camera\n"
      "   the hub puts in that field is in that window   OK")

# ---- 6. bad settings ------------------------------------------------------------------
print("\n6. bad settings:")
for b in J["bad"]:
    assert b["refused"], f"{b['b']} was accepted"
    assert b["unchanged"], f"{b['b']} was refused but changed the settings"
assert J["clamped"] == [0.2, 1, 0], f"out-of-range values were not held to their limits: {J['clamped']}"
assert J["numberText"] == 0.04, "a number typed as text was not taken"
print("   a bad value changes nothing, not even the good values with it (true, null,\n"
      "   a fraction of a camera, NaN included); out-of-range ones are held to their limits   OK")

S = J["save"]
assert S["none"], "nothing saved did not give the defaults"
assert S["same"], "saved settings came back different"
assert S["cameras"] == {"0": 2, "7": 5}, S["cameras"]
assert S["fresh"] == [False, 0], f"new, the windows are the hub's, of its first multiview: {S['fresh']}"
assert (S["hand"].get("by_hand"), S["hand"].get("view"), S["hand"]["cameras"]) == (True, 1, {"3": 20}), S["hand"]
assert S["before"] == [{"0": 2}, False, 0], f"settings from before there was a location: {S['before']}"
assert S["damaged"], "a damaged saved copy did not give the defaults"
assert S["badCam"], "a saved copy with a bad camera did not give the defaults"
print("   saved and loaded the same; none, or a damaged copy, gives the defaults   OK")

print("\nALL CHECKS PASSED")
