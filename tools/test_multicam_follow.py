"""Watch-only following: who each camera would follow, and whether it would move.

The multicam tracker (docs/multicam/follow.js, in the browser) shows what the PC
tracker would do with the same picture, and does it while Move mounts is on
(drive.js: tools/test_multicam_drive.py).

The page's own follow.js is RUN IN NODE here, not transcribed.

WHAT THIS TEST IS PROTECTING.

  the PC tracker's numbers  the hold box, the arrival margin, the same-person
                            overlap, the re-find reach and the give-up time are
                            read from pc_app/cv/tracking_loop.py: a change made
                            there and not here fails; so does the aim height
  a pick is who was clicked the smallest box under the click (the person in
                            front); a click beside a small figure's head picks
                            them; a click on nobody changes nothing
  the same person           kept round after round by overlap, and by the
                            nearest head when they move fast; never handed to
                            someone far away
  gone                      searching at once; given up after the PC tracker's
                            time; found again before that, and it carries on
  a frozen picture          exactly the same for FROZEN_S, and the person in it
                            counts as gone since it last changed: the mount is
                            slowed down from the same round on, to a stop (it
                            would run on towards someone it can never reach),
                            given up at the usual time, followed again if it
                            moves before; two new pictures a second are enough
  hold or move              each axis for itself, as the PC tracker: hold until
                            the head leaves the box, then move until it is back
                            within the arrival margin; a hold box of 0 always
                            moves; a pick re-centres

Skips cleanly when node is absent — a missing tool, not a failure.  Run
directly, or via tools/run_tests.sh with the rest.
"""
import json
import pathlib
import re
import shutil
import subprocess
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
WEB = REPO / "docs" / "multicam"
W, H = 960, 540

if not shutil.which("node"):
    print("node not installed — skipping the multicam page's follower checks.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

HARNESS = r"""
const F = await import(process.argv[2]);
const L = await import(process.argv[3]);
const W = 960, H = 540, THIRD = 1 / 3;
// Someone whose head is at (hx, hy), their box hanging from just above it.
const person = (hx, hy, w = 100, h = 300, from = 'face') =>
  ({ box: [Math.trunc(hx - w / 2), Math.trunc(hy - 20), w, h], head: [hx, hy], from });
const follower = (people, hold = F.HOLD_FRACTION, now = 0) => {
  const f = new F.Follower(); f.update(people, W, H, THIRD, hold, now); return f;
};
const out = {
  consts: Object.fromEntries(['HOLD_FRACTION', 'ARRIVE_FRACTION', 'IOU_REANCHOR', 'REACQUIRE_WIDTHS', 'MAX_LOST_S']
                            .map(k => [k, F[k]])),
  headHeight: L.DEFAULT_HEAD_HEIGHT,
};

// 2. a pick
const back = { box: [100, 100, 300, 420], head: [250, 140], from: 'face' };
const front = { box: [180, 160, 120, 300], head: [240, 190], from: 'face' };
const small = { box: [800, 300, 20, 60], head: [810, 305], from: 'shoulders' };
let f = follower([back, front, small]);
out.pick = { overlap: [f.pickAt(220, 300), f.state, f.picked] };
out.pick.beside = [f.pickAt(845, 322), f.picked];
out.pick.nobody = [f.pickAt(600, 40), f.picked, f.state];
const idle = follower([back]);
out.pick.idle = [idle.pickAt(900, 500), idle.state];
out.pick.empty = follower([]).pickCentral();
f = follower([person(100, 100), person(470, 190), person(900, 100)]);
out.pick.central = [f.pickCentral(), f.picked];

// 3. the same person, round after round
const a = person(300, 150), b = person(700, 150);
f = follower([a, b]);
out.same = { pick: f.pickAt(300, 250), rounds: [] };
let t = 0;
for (let step = 1; step <= 5; step++) {               // A walks right, 20 px a round
  t += 0.1;
  f.update([person(700 - 10 * step, 150), person(300 + 20 * step, 150)], W, H, THIRD, F.HOLD_FRACTION, t);
  out.same.rounds.push([f.state, f.picked, f.aim[0]]);   // listed in another order
}
const x = f.aim[0];
t += 0.1;
f.update([person(x + 140, 150), person(560, 150)], W, H, THIRD, F.HOLD_FRACTION, t);
out.same.fast = [f.state, f.aim[0], x];
t += 0.1;
f.update([person(60, 400)], W, H, THIRD, F.HOLD_FRACTION, t);
out.same.far = [f.state, f.picked];

// 4. gone
const M = F.MAX_LOST_S;
f = follower([a]);
out.gone = { pick: f.pickAt(300, 250) };
f.update([], W, H, THIRD, F.HOLD_FRACTION, 10.0);
out.gone.first = [f.state, f.moving.slice()];
f.update([], W, H, THIRD, F.HOLD_FRACTION, 10.0 + M - 0.1);
out.gone.nearly = f.state;
f.update([a], W, H, THIRD, F.HOLD_FRACTION, 10.0 + M - 0.05);
out.gone.found = [f.state, f.lostFor];
f.update([], W, H, THIRD, F.HOLD_FRACTION, 20.0);
f.update([], W, H, THIRD, F.HOLD_FRACTION, 20.0 + M);
out.gone.lost = f.state;
f.update([a], W, H, THIRD, F.HOLD_FRACTION, 25.0);
out.gone.sticky = f.state;
f.release();
out.gone.released = [f.state, f.box, f.moving.slice()];

// 5. hold or move
const TX = W / 2, TY = H * THIRD;
const holdX = F.HOLD_FRACTION * W, holdY = F.HOLD_FRACTION * H, arrX = F.ARRIVE_FRACTION * W;
const at = (f, dx, dy, t) => { f.update([person(TX + dx, TY + dy)], W, H, THIRD, f.hold, t); return f.moving.slice(); };
f = follower([person(TX + 30, TY + 20)]);                  // inside the hold box
out.hold = { pick: [f.pickAt(TX + 30, TY + 50), f.moving.slice()] };
out.hold.within = at(f, 100, 5, 1);
out.hold.arrived = at(f, arrX - 1, 5, 2);
out.hold.inBox = at(f, holdX - 1, holdY - 1, 3);
out.hold.leftBox = at(f, holdX + 1, 0, 4);
out.hold.both = at(f, 30, -(holdY + 1), 5);
out.hold.err = f.err.slice();
f.hold = 0;
out.hold.zero = [0, 1, 2].map(i => at(f, 1, 1, 6 + i));
out.hold.snap = f.snapshot();

// 6. a frozen picture: the last thing it showed, over and over
const D = await import(process.argv[4]);
const right = person(TX + 200, TY);                       // someone to pan towards
const show = (f, t, same) => { f.update([right], W, H, THIRD, F.HOLD_FRACTION, t, same); return [f.state, f.frozen]; };
out.FROZEN_S = F.FROZEN_S;
f = new F.Follower();
out.frozen = { first: show(f, 100, true) };               // nothing before it to be the same as
f.pickAt(TX + 200, TY + 50);
let d = new D.Drive();
out.frozen.rounds = [];
for (let i = 1; i <= 24; i++) {                           // 10 rounds a second, all of them that first picture
  const t = 100 + i / 10, st = show(f, t, true), jog = d.round(f, D.DEFAULT_PT_PRESETS, t);
  out.frozen.rounds.push([i, ...st, Math.round(f.lostFor * 10) / 10, jog && jog[0], f.moving.some(Boolean)]);
}
out.frozen.snap = f.snapshot().frozen;
out.frozen.after = show(f, 103, false);                   // moving again, too late
f = follower([right], F.HOLD_FRACTION, 200); f.pickAt(TX + 200, TY + 50);
out.frozen.back = [show(f, 200.6, true), show(f, 200.7, false), f.lostFor];
f = follower([right], F.HOLD_FRACTION, 300); f.pickAt(TX + 200, TY + 50);
let ever = false;                                         // two new pictures a second, 12 rounds of them
for (let i = 1; i <= 60; i++) ever = show(f, 300 + i / 12, i % 6 !== 0)[1] || ever;
out.frozen.slow = [ever, f.state];
console.log(JSON.stringify(out));
"""

with tempfile.TemporaryDirectory() as d:
    h = pathlib.Path(d) / "h.mjs"
    h.write_text(HARNESS)
    r = subprocess.run(["node", str(h), (WEB / "follow.js").as_uri(), (WEB / "layout.js").as_uri(),
                        (WEB / "drive.js").as_uri()],
                       capture_output=True, text=True, timeout=60)
assert r.returncode == 0, f"node failed:\n{r.stderr[:1500]}"
J = json.loads(r.stdout)

# ---- 1. the PC tracker's numbers --------------------------------------------------
print("1. the PC tracker's numbers:")
src = (REPO / "pc_app" / "cv" / "tracking_loop.py").read_text()
for name in ("HOLD_FRACTION", "ARRIVE_FRACTION", "IOU_REANCHOR", "REACQUIRE_WIDTHS", "MAX_LOST_S"):
    m = re.search(rf"^{name}\s*=\s*([0-9.]+)", src, re.M)
    assert m, f"{name} is no longer in tracking_loop.py — what replaced it?"
    assert float(m.group(1)) == J["consts"][name], \
        f"{name}: the PC tracker has {m.group(1)}, the multicam page {J['consts'][name]}"
assert re.search(r"_target_cy\s*=\s*-self\._frame_h\s*/\s*6", src), \
    "the PC tracker's default aim is no longer a sixth above the middle (a third down)"
assert abs(J["headHeight"] - 1 / 3) < 1e-12, f"the page aims heads at {J['headHeight']} of the height, not a third"
print("   hold box, arrival, overlap, re-find reach, give-up time, aim height: the same   OK")

# ---- 2. a pick is who was clicked ---------------------------------------------------
print("\n2. a pick:")
P = J["pick"]
assert P["overlap"] == [True, "following", 1], \
    f"a click where two people overlap did not pick the one in front: {P['overlap']}"
assert P["beside"] == [True, 2], "a click just beside a small figure's head did not pick them"
assert P["nobody"] == [False, 2, "following"], "a click on nobody changed who was followed"
assert P["idle"] == [False, "idle"], P["idle"]
assert P["empty"] is False
assert P["central"] == [True, 1], "Follow centre did not pick the head nearest the target"
print("   the one in front; beside a small figure's head; nobody: nothing changes;\n"
      "   Follow centre picks the head nearest the target   OK")

# ---- 3. the same person, round after round -------------------------------------------
print("\n3. the same person:")
S = J["same"]
assert S["pick"]
for step, (state, picked, aim_x) in enumerate(S["rounds"], 1):
    assert state == "following" and picked == 1 and aim_x == 300 + 20 * step, \
        f"round {step}: lost A or took B ({state}, picked {picked}, aim x {aim_x})"
state, aim_x, x = S["fast"]
assert state == "following" and aim_x == x + 140, \
    f"a fast step (no overlap, head 140 px on) was not followed: {S['fast']}"
assert S["far"] == ["searching", None], \
    f"followed person gone, the only one left 500 px away was taken: {S['far']}"
print("   kept by overlap in any order, and by the head on a fast step;\n"
      "   never handed to someone far away   OK")

# ---- 4. gone --------------------------------------------------------------------------
print("\n4. gone:")
G = J["gone"]
assert G["pick"]
assert G["first"] == ["searching", [False, False]], G["first"]
assert G["nearly"] == "searching", "given up before MAX_LOST_S"
assert G["found"] == ["following", 0], "found again in time, and not followed"
assert G["lost"] == "lost", f"not given up after MAX_LOST_S: {G['lost']}"
assert G["sticky"] == "lost", "given up, then took whoever came along — the operator picks again"
assert G["released"] == ["idle", None, [False, False]], G["released"]
M = J["consts"]["MAX_LOST_S"]
print(f"   searching at once; found again within {M} s; given up at {M} s\n"
      "   and stays so; Release clears it   OK")

# ---- 5. hold or move --------------------------------------------------------------------
print("\n5. hold or move:")
O = J["hold"]
assert O["pick"] == [True, [True, True]], "a pick inside the hold box did not re-centre both axes"
assert O["within"] == [True, False], "tilt kept moving within the arrival margin"
assert O["arrived"] == [False, False], "pan did not stop within the arrival margin"
assert O["inBox"] == [False, False], "moved while the head was in the hold box"
assert O["leftBox"] == [True, False], "pan did not start when the head left the box"
assert O["both"] == [True, True], "pan stopped short of the arrival margin, or tilt did not start"
assert O["err"][0] == 30 and O["err"][1] < 0, f"the error's signs are wrong: {O['err']}"
assert O["zero"] == [[True, True]] * 3, "a hold box of 0 did not follow every movement"
snap = O["snap"]
assert snap["state"] == "following" and snap["picked"] == 0 and snap["hold"] == 0, snap
print("   each axis for itself; holds in the box, moves out of it until within the\n"
      "   arrival margin; 0 follows everything   OK")

# ---- 6. a frozen picture ----------------------------------------------------------------
print("\n6. a frozen picture:")
Z = J["frozen"]
assert J["FROZEN_S"] == 0.5 and Z["first"] == ["idle", False], (J["FROZEN_S"], Z["first"])
for i, state, frozen, lost_for, jog, moving in Z["rounds"]:
    if i < 5:
        assert (state, frozen, moving) == ("following", False, True) and jog > 100, Z["rounds"][i - 1]
    elif i == 5:
        assert (state, frozen, lost_for, jog, moving) == ("searching", True, 0.5, 1, False), \
            f"the round that finds it frozen should slow the mount down: {Z['rounds'][4]}"
    else:
        assert (state, frozen, moving) == ("searching" if i < 20 else "lost", True, False), Z["rounds"][i - 1]
slowing = [jog for i, _, _, _, jog, _ in Z["rounds"] if i > 5]
n = slowing.index(0)
assert 0 < n < 12 and slowing == [1] * n + [0] + [None] * (len(slowing) - n - 1), \
    f"frozen: slowed down to one stop, then nothing: {slowing}"
assert Z["snap"] is True, "the page is not told"
assert Z["after"] == ["lost", False], f"given up, it took whoever was there when the picture moved again: {Z['after']}"
assert Z["back"] == [["searching", True], ["following", False], 0], f"moving again in time, it carries on: {Z['back']}"
assert Z["slow"] == [False, "following"], f"two new pictures a second were called frozen: {Z['slow']}"
print("   half a second of exactly the same picture: the mount slowed down from that round\n"
      "   on, to a stop, the person given up at the usual time, followed again if it moves\n"
      "   before; two new pictures a second are enough   OK")

print("\nALL CHECKS PASSED")
