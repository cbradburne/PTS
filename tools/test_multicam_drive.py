"""Moving the mounts from the multicam tracker: what each mount is sent.

docs/multicam/drive.js decides, round by round, the pan/tilt jog for each PTS
camera's mount.  Its own JavaScript is RUN IN NODE here, not transcribed.

WHAT THIS TEST IS PROTECTING.

  the PC tracker's law     every number is read from pc_app/cv/tracking_loop.py
                           (and the joystick curve and the default speed
                           presets from the Teensy's MountMotion.cpp, both
                           builds), and the jog for an error is the PC
                           tracker's own axis_jog(), run here in Python on the
                           same inputs: the two must agree exactly
  holding                  one stop when the head comes to rest, then nothing;
                           a pick (or switching Move mounts on) sends its first
                           decision even when it is a stop, which takes the
                           camera from a look-at subject, as on the PC
  directions               a head right of the aim pans right (+), a head below
                           it tilts down (-), as the PC tracker sends them
  pacing                   no more than JOG_RATE_HZ jogs a second to a mount
  lost                     nothing from the last position; after LOST_STOP_S
                           one stop, once; given up or released, a stop
  stops are only stops     a stop goes only to a mount this page set moving
                           and that may still be moving (STOP_WORTH_S: it stops
                           by itself 0.5 s after its last jog, and a pan/tilt
                           jog, a zero one too, drops a look-at subject chosen
                           since); a link that has gone forgets, so no stop
                           arrives late when it comes back
  when nothing moves       Move mounts off, no link, the hub not connected, a
                           mount whose preset the hub has not said, a camera with
                           no window, or a page that cannot see well enough
                           (blindness(): hidden, playing a recording, no picture
                           arriving, fewer than MIN_ROUNDS_PER_S rounds a
                           second): never a move, and a stop for a mount that was
                           moving; between rounds (settle) only ever stops
  the preset               each jog goes with the pan/tilt preset it was worked
                           out for: at another one its size means another speed
  the hub's hold           the hub moves a camera only while it holds it for
                           this page: taken before the first jog after a pick
                           (or Move mounts switched on), let go after the last
                           stop once finished with (released, given up, its
                           window gone, Move mounts off), at once whatever the
                           page can see, but only once the hub can hear it: one
                           left held is refused to another tracker; kept through
                           a pause (hidden, no hub, no preset, no link); let go by the
                           hub, nothing more goes to it, a stop neither, until
                           someone picks again; a take that cannot go sends no
                           jog

Skips cleanly when node is absent — a missing tool, not a failure.  Run
directly, or via tools/run_tests.sh with the rest.
"""
import ast
import json
import math
import pathlib
import re
import shutil
import subprocess
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
WEB = REPO / "docs" / "multicam"
DRIVE = WEB / "drive.js"

if not shutil.which("node"):
    print("node not installed — skipping the multicam page's drive checks.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)


def node(harness: str, *args) -> dict:
    with tempfile.TemporaryDirectory() as d:
        h = pathlib.Path(d) / "h.mjs"
        h.write_text(harness)
        r = subprocess.run(["node", str(h), *args], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


JS = DRIVE.read_text()


def js_const(name: str) -> float:
    m = re.search(rf"export const {name} = ([0-9.]+);", JS)
    assert m, f"drive.js has no {name}"
    return float(m.group(1))


# ---- 1. the PC tracker's numbers ---------------------------------------------------------
print("1. the PC tracker's numbers:")
TL = (REPO / "pc_app" / "cv" / "tracking_loop.py").read_text()


def py_const(name: str) -> float:
    m = re.search(rf"^{name}\s*=\s*([0-9.]+)", TL, re.M)
    assert m, f"{name} is no longer in tracking_loop.py — what replaced it?"
    return float(m.group(1))


for name in ("TRACK_SPEED_DPS", "DEADBAND_FRACTION", "BRAKE_PX_PER_DEG", "BRAKE_DELAY_S",
             "JOG_EXPO_STRENGTH", "MAX_JOG_VALUE", "JOG_RATE_HZ", "LOST_STOP_S"):
    assert js_const(name) == py_const(name), f"{name}: drive.js {js_const(name)}, tracking_loop.py {py_const(name)}"
assert py_const("DEFAULT_GAIN_PAN") == py_const("DEFAULT_GAIN_TILT") == js_const("DEFAULT_GAIN"), \
    "the default speed is the PC tracker's pan and tilt gain"
CV = (REPO / "pc_app" / "ui" / "cv_window.py").read_text()
ranges = re.findall(r"_(pan|tilt)_gain\.setRange\((\d+),\s*(\d+)\)", CV)
assert sorted(ranges) == [("pan", "1", "100"), ("tilt", "1", "100")], ranges
assert re.search(r"export const GAIN_MIN = 0\.1, GAIN_MAX = 10\.0;", JS), \
    "the speed runs as the CV window's sliders: 1-100, a tenth each"
assert re.search(r"set_gains\(\s*self\._pan_gain\.value\(\)\s*/\s*10", CV) or \
    re.search(r"_pan_gain\.value\(\)\s*/\s*10", CV), "the CV window's slider is tenths of a gain"
for build in ("teensy41_mount", "teensy41_mount_ts3"):
    mm = (REPO / "firmware" / build / "MountMotion.cpp").read_text()
    m = re.search(r"JOG_EXPO_STRENGTH = ([0-9.]+)f;", mm)
    assert m and float(m.group(1)) == js_const("JOG_EXPO_STRENGTH"), f"{build}: the joystick curve"
    m = re.search(r"DEFAULT_PT_PRESETS\[5\] = \{\s*\{0,\s*0\},\s*((?:\{\s*\d+,\s*\d+\s*\},?\s*){4})\}", mm)
    assert m, f"{build}: DEFAULT_PT_PRESETS"
    fw = [[int(a), int(b)] for a, b in re.findall(r"\{\s*(\d+),\s*(\d+)\s*\}", m.group(1))]
    js = json.loads(re.search(r"DEFAULT_PT_PRESETS = (\[\[.*?\]\]);", JS).group(1))
    assert fw == js, f"{build}: the default pan/tilt presets {fw}, drive.js {js}"
    m = re.search(r"JOG_WATCHDOG_MS = (\d+);", mm)
    assert m and 0.5 < js_const("STOP_WORTH_S") <= 1.0 and int(m.group(1)) == 500, \
        f"{build}: a stop is worth sending only a little past the jog watchdog"
    # Fewest rounds a second that steer: at a fifth more than its gap (engine.js,
    # _pace) the page stops, well before the mounts would by themselves.
    assert 1.2 / js_const("MIN_ROUNDS_PER_S") <= 0.7 * int(m.group(1)) / 1000, \
        f"{build}: at MIN_ROUNDS_PER_S a mount stops by itself between one jog and the next"
    # The reason stops are rationed: a pan/tilt jog drops a held subject.
    ino = (REPO / "firmware" / build / f"{build}.ino").read_text()
    assert re.search(r"axis_mask == 0x03\)\s*\{.*?clearLaSubject\(\)", ino, re.S), \
        f"{build}: a CV jog (mask 0x03) no longer drops the look-at subject — is rationing stops still needed?"
print("   the law, pacing, lost stop and default speed from tracking_loop.py; the speed's\n"
      "   range from the CV window; the joystick curve and default presets from both\n"
      "   Teensy builds   OK")

# ---- 2. the jog for an error is the PC tracker's ------------------------------------------
print("\n2. the jog for an error, against the PC tracker's axis_jog():")
tree = ast.parse(TL)
WANT_FN = {"_cbrt", "jog_expo", "jog_for_speed", "axis_jog"}
WANT_C = {"TRACK_SPEED_DPS", "DEADBAND_FRACTION", "BRAKE_PX_PER_DEG", "BRAKE_DELAY_S",
          "JOG_EXPO_STRENGTH", "MAX_JOG_VALUE"}
code = []
for n in tree.body:
    if isinstance(n, ast.FunctionDef) and n.name in WANT_FN:
        code.append(ast.get_source_segment(TL, n))
    elif isinstance(n, ast.Assign) and len(n.targets) == 1 and getattr(n.targets[0], "id", "") in WANT_C:
        code.append(ast.get_source_segment(TL, n))
ns = {"math": math}
exec("\n".join(code), ns)
assert WANT_FN <= set(ns), sorted(set(ns))
cases = []
for fw in (480, 640, 960, 1280, 1920):
    for gain in (0.1, 0.5, 1.0, 2.0, 3.7, 10.0):
        for vmax, accel in ((1, 1), (5, 5), (10, 10), (15, 15), (7, 0), (0, 5), (30, 60)):
            for e in (-900, -321.5, -100, -40, -12, -3, -1.9, 0, 1.9, 2.1, 5, 17.25, 40, 99.9, 250, 640, 900):
                cases.append([e, gain, fw, vmax, accel])
py = [ns["axis_jog"](*c) for c in cases]
shares = [i / 200 for i in range(-10, 211)]
out = node("""
const D = await import(process.argv[2]);
const cases = JSON.parse(process.argv[3]), shares = JSON.parse(process.argv[4]);
console.log(JSON.stringify({
  jogs: cases.map(c => D.axisJog(...c)),
  inv: shares.map(s => D.jogForSpeed(s)),
  round: shares.map(s => D.jogExpo(D.jogForSpeed(s))),
}));
""", DRIVE.as_uri(), json.dumps(cases), json.dumps(shares))
diff = [(c, p, j) for c, p, j in zip(cases, py, out["jogs"]) if p != j]
assert not diff, f"{len(diff)} of {len(cases)} differ from the PC tracker's, e.g. {diff[:5]}"
for s, j in zip(shares, out["inv"]):
    assert abs(j - ns["jog_for_speed"](s)) < 1e-12, (s, j)
for s, r in zip(shares, out["round"]):
    assert abs(r - min(1.0, max(0.0, s))) < 1e-9 or not 0 <= s <= 1, (s, r)
print(f"   {len(cases)} errors, widths, speeds and presets: the same jog as axis_jog();\n"
      "   the joystick curve undone exactly   OK")

# ---- 3. one mount, round by round -------------------------------------------------------------
print("\n3. one mount, round by round:")
out = node(r"""
const D = await import(process.argv[2]);
const W = 480, P = [5, 5];
const f = (state, ex = 0, ey = 0, moving = [true, true], lostFor = 0) =>
  ({ state, err: [ex, ey], moving, size: [W, 270], lostFor });
const o = {};
let d = new D.Drive(), t = 0;
// holding: the first decision goes (it takes the head), then nothing
o.hold = [d.round(f('following', 2, 1, [false, false]), P, t),
          d.round(f('following', 2, 1, [false, false]), P, t += 0.1),
          d.round(f('following', 3, 1, [false, false]), P, t += 0.1)];
// directions
d = new D.Drive();
o.right = d.round(f('following', 100, 0), P, t += 0.1);
o.belowLeft = d.round(f('following', -100, 60), P, t += 0.1);
o.law = [D.axisJog(100, 2, W, 5, 5), D.axisJog(60, 2, W, 5, 5)];
// moving on, then to rest: one zero, then nothing
o.rest = [d.round(f('following', 1, 1, [false, false]), P, t += 0.1),
          d.round(f('following', 1, 1, [false, false]), P, t += 0.1)];
// pacing: 40 rounds a second for 2 s
d = new D.Drive(); t = 10; let n = 0;
for (let i = 0; i < 80; i++) if (d.round(f('following', 200, 0), P, t + i / 40)) n++;
o.paced = n;
d = new D.Drive(); t = 20; n = 0;
for (let i = 0; i < 24; i++) if (d.round(f('following', 200, 0), P, t + i / 12)) n++;
o.unpaced = n;
// lost while moving: nothing until LOST_STOP_S, then one stop, once
d = new D.Drive(); t = 30;
d.round(f('following', 200, 0), P, t);
o.lost = [0.1, 0.2, 0.34, 0.35, 0.4, 0.6].map(s => d.round(f('searching', 0, 0, [false, false], s), P, t + s));
// lost while holding: no stop at all
d = new D.Drive(); t = 40;
d.round(f('following', 1, 0, [false, false]), P, t);
o.lostHolding = [0.2, 0.36, 0.5].map(s => d.round(f('searching', 0, 0, [false, false], s), P, t + s));
// given up / released while moving: a stop, once; long after the last move: none
d = new D.Drive(); t = 50;
d.round(f('following', 200, 0), P, t);
o.gaveUp = [d.round(f('lost'), P, t + 0.1), d.round(f('lost'), P, t + 0.2)];
d = new D.Drive(); t = 60;
d.round(f('following', 200, 0), P, t);
o.late = d.round(f('idle'), P, t + D.STOP_WORTH_S + 0.01);
o.inTime = (() => { const e = new D.Drive(); e.round(f('following', 200, 0), P, 70); return e.round(f('idle'), P, 70 + D.STOP_WORTH_S - 0.01); })();
// forgotten (the link went): no stop later
d = new D.Drive(); t = 80;
d.round(f('following', 200, 0), P, t);
d.forget();
o.forgot = d.stop(t + 0.1);
// a pick sends its first decision even when it is a stop
d = new D.Drive(); t = 90;
d.round(f('following', 1, 0, [false, false]), P, t);
d.pick();
o.repick = d.round(f('following', 1, 0, [false, false]), P, t + 0.1);
// speed
o.gain = [1, 2, 4].map(g => { const e = new D.Drive(); e.gain = g; return e.round(f('following', 40, 0), [15, 15], 100)[0]; });
o.clamp = [D.clampGain(0), D.clampGain(99), D.clampGain(NaN), D.clampGain(3.3)];
o.preset = [D.presetOf({ pt: 3, presets: [[2, 2], [6, 7], [11, 12], [20, 25]] }), D.presetOf({ pt: 3, presets: null }),
            D.presetOf({ pt: 0 }), D.presetOf(null), D.presetOf({ pt: 2, presets: [[2, 2], [0, 0], [1, 1], [1, 1]] })];
console.log(JSON.stringify(o));
""", DRIVE.as_uri())
assert out["hold"] == [[0, 0], None, None], out["hold"]
p, t = out["law"]
assert out["right"] == [p, 0] and p > 0, (out["right"], p)
assert out["belowLeft"] == [-p, -t] and t > 0, "a head left of and below the aim: pan left (-), tilt down (-)"
assert out["rest"] == [[0, 0], None], out["rest"]
assert out["paced"] == 40, f"40 rounds a second for 2 s at most 20 a second: {out['paced']}"
assert out["unpaced"] == 24, "12 rounds a second, a jog each"
assert out["lost"] == [None, None, None, [0, 0], None, None], out["lost"]
assert out["lostHolding"] == [None, None, None], out["lostHolding"]
assert out["gaveUp"] == [[0, 0], None], out["gaveUp"]
assert out["late"] is None and out["inTime"] == [0, 0], (out["late"], out["inTime"])
assert out["forgot"] is None, out["forgot"]
assert out["repick"] == [0, 0], out["repick"]
g1, g2, g4 = out["gain"]
assert 0 < g1 < g2 < g4, out["gain"]
assert out["clamp"] == [0.1, 10, 2, 3.3], out["clamp"]
assert out["preset"] == [[11, 12], [10, 10], None, None, [5, 5]], out["preset"]
print("   holding: one stop, then nothing; a pick sends its first decision, a stop too\n"
      "   right is +pan, below is -tilt; at most 20 jogs a second\n"
      "   lost: nothing for 0.35 s, then one stop, and none if it was holding; given up,\n"
      "   a stop, once; a stop only while the mount may still be moving, and none once\n"
      "   forgotten; more speed, a bigger jog; the mount's own preset when it has said   OK")

# ---- 4. every camera: when nothing moves, and the hub's hold ------------------------------------
print("\n4. every camera: when nothing moves, and the hub's hold:")
out = node(r"""
const D = await import(process.argv[2]);
const W = 480;
const fol = (state, ex = 200, ey = 0, moving = [true, true], lostFor = 0, picks = 1) =>
  ({ state, err: [ex, ey], moving, size: [W, 270], lostFor, picks });
const mounts = { 1: { pt: 2, presets: null }, 2: { pt: 2, presets: null }, 3: { pt: 0, presets: null } };
const LINK = { ok: true, hub: true, mounts };
// What the hub's page is handed, in order: [cam, jog], [cam, 'take'], [cam, 'let-go'];
// and the preset with each jog
function rig({ take = () => true } = {}) {
  const sent = [], pts = [], logs = [];
  const m = new D.Mover({ send: (cam, jog, pt) => { sent.push([cam, jog]); pts.push(pt); return true; },
                          take: cam => { if (!take(cam)) return false; sent.push([cam, 'take']); return true; },
                          letGo: cam => { sent.push([cam, 'let-go']); return true; }, log: t => logs.push(t) });
  return { m, sent, pts, logs };
}
const o = {};
// why the page cannot see well enough: the worst first
const sees = { hidden: false, kind: 'camera', live: true, slow: false };
o.blind = [{}, { slow: true }, { live: false }, { live: false, slow: true }, { kind: '' }, { kind: 'recording' },
           { kind: 'recording', live: false, slow: true }, { hidden: true, kind: 'recording' }].map(x => D.blindness({ ...sees, ...x }));
// each of those: the mount stopped, once, and kept; nothing moved until it is
// over, then on with no new take; released meanwhile, given back at once,
// though no round comes
o.each = {};
for (const why of ['hidden', 'recording', 'picture', 'slow']) {
  const a = rig(), f1 = new Map([[1, fol('following')]]), got = [];
  const step = () => { got.push(a.sent.slice()); a.sent.length = 0; };
  a.m.arm(true, 0);
  a.m.round(f1, LINK, '', 0); step();
  a.m.settle(f1, LINK, why, 0.05); a.m.round(f1, LINK, why, 0.1); a.m.round(f1, LINK, why, 0.2); step();
  a.m.round(f1, LINK, '', 0.3); step();
  f1.set(1, fol('idle')); a.m.settle(f1, LINK, why, 0.35); a.m.settle(f1, LINK, why, 0.4); step();
  o.each[why] = [got, a.logs.filter(l => /still|again/.test(l)), a.m.doing(1, 0.35)];
}
// released with the hub not connected: given back when it can be told, once
{
  const a = rig(), f1 = new Map([[1, fol('following')]]);
  a.m.arm(true, 0); a.m.round(f1, LINK, '', 0); a.sent.length = 0;
  f1.set(1, fol('idle'));
  a.m.settle(f1, { ...LINK, hub: false }, '', 0.05); a.m.round(f1, { ...LINK, hub: false }, '', 0.1);
  o.releasedNoHub = [a.sent.slice()]; a.sent.length = 0;
  a.m.settle(f1, LINK, '', 5); a.m.round(f1, LINK, '', 5.1);
  o.releasedNoHub.push(a.sent.slice(), a.logs.filter(l => l.includes('let go')).length);
  // ... picked again before it came back: taken, and not given back under them
  const b = rig(), f2 = new Map([[1, fol('following')]]);
  b.m.arm(true, 0); b.m.round(f2, LINK, '', 0);
  f2.set(1, fol('idle')); b.m.settle(f2, { ...LINK, hub: false }, '', 0.05); b.sent.length = 0;
  f2.set(1, fol('following', 200, 0, [true, true], 0, 2)); b.m.round(f2, LINK, '', 5);
  o.releasedNoHub.push(b.sent.slice());
}
// the preset each jog is worked out for goes with it, and its stop
{
  const a = rig(), f1 = new Map([[1, fol('following')]]);
  const at = pt => ({ ok: true, hub: true, mounts: { 1: { pt, presets: null } } });
  a.m.arm(true, 0);
  a.m.round(f1, at(2), '', 0); a.m.round(f1, at(4), '', 0.1);
  f1.set(1, fol('idle')); a.m.settle(f1, at(4), '', 0.15);
  o.presets = [a.pts, a.sent.filter(x => Array.isArray(x[1])).map(x => x[1][0]),
               [2, 4].map(pt => D.axisJog(200, D.DEFAULT_GAIN, W, ...D.DEFAULT_PT_PRESETS[pt - 1]))];
}
// off: nothing, ever
let { m, sent } = rig();
let fs = new Map([[1, fol('following')], [2, fol('idle')]]);
m.round(fs, LINK, '', 0); m.settle(fs, LINK, '', 0.01); m.round(fs, LINK, '', 0.1);
o.off = sent.slice();
// on: the following camera is taken and moves, the idle one is left alone, the silent mount too
({ m, sent } = rig());
m.arm(true, 0);
fs = new Map([[1, fol('following')], [2, fol('idle')], [3, fol('following')]]);
m.round(fs, LINK, '', 0);
o.on = sent.slice();
// hidden: a stop, then nothing, and still held; in view again, moves on the next round, not before
sent.length = 0;
m.settle(fs, LINK, 'hidden', 0.05); m.round(fs, LINK, 'hidden', 0.1); m.round(fs, LINK, 'hidden', 0.2);
o.hidden = sent.slice(); sent.length = 0;
m.settle(fs, LINK, '', 0.25);
o.backSettle = sent.slice();
m.round(fs, LINK, '', 0.3);
o.back = sent.slice(); sent.length = 0;
// the hub not connected: a stop
m.settle(fs, { ...LINK, hub: false }, '', 0.35);
o.noHub = sent.slice(); sent.length = 0;
m.round(fs, LINK, '', 0.4);                 // moving again
sent.length = 0;
// the link gone: nothing at all, and no stop when it comes back; released then: let go
m.round(fs, { ...LINK, ok: false }, '', 0.45);
m.settle(fs, { ...LINK, ok: false }, '', 0.5);
o.noLink = sent.slice();
m.settle(fs, LINK, '', 0.55);
fs.set(1, fol('idle'));
m.settle(fs, LINK, '', 0.6);
o.linkBack = sent.slice(); sent.length = 0;
// released between rounds: a stop at once, then let go
fs.set(1, fol('following', 200, 0, [true, true], 0, 2));
m.round(fs, LINK, '', 1.0);
sent.length = 0;
fs.set(1, fol('idle', 0, 0, [false, false], 0, 2));
m.settle(fs, LINK, '', 1.02);
o.release = sent.slice(); sent.length = 0;
// off while one moves and one holds: a stop for the moving one only, both let go
fs = new Map([[1, fol('following', 200, 0, [true, true], 0, 3)], [2, fol('following', 1, 1, [false, false], 0, 1)]]);
m.round(fs, LINK, '', 2.0);
sent.length = 0;
m.arm(false, 2.02); m.settle(fs, LINK, '', 2.02);
o.disarm = sent.slice(); sent.length = 0;
// on again: both taken; the holding camera's first round takes the head (a zero)
m.arm(true, 3); m.round(fs, LINK, '', 3);
o.rearm = sent.slice(); sent.length = 0;
// a camera whose window has gone: stopped, let go
m.round(new Map([[2, fs.get(2)]]), LINK, '', 3.05);
o.gone = sent.slice(); sent.length = 0;
// ... and back, still following: taken again, with no new pick
m.round(fs, LINK, '', 3.1);
o.windowBack = sent.slice(); sent.length = 0;
// a mount whose preset is not known any more: stopped, then nothing, and still held
fs = new Map([[1, fol('following', 200, 0, [true, true], 0, 4)]]);
m.round(fs, LINK, '', 4.0); sent.length = 0;
const mute = { ok: true, hub: true, mounts: { 1: { pt: 0, presets: null } } };
m.round(fs, mute, '', 4.08); m.round(fs, mute, '', 4.16);
o.noPreset = sent.slice(); sent.length = 0;
// the link refusing a jog: forgotten, so no stop later; still given back
({ m, sent } = rig());
let refuse = true;
m.send = (cam, jog) => { sent.push([cam, jog]); return !refuse; };
m.arm(true, 0);
fs = new Map([[1, fol('following')]]);
m.round(fs, LINK, '', 5.0);
refuse = false;
fs.set(1, fol('idle'));
m.settle(fs, LINK, '', 5.05);
o.refused = sent.slice();
// a take that cannot go: no jog, and asked again next round
let takeOk = false;
({ m, sent } = rig({ take: () => takeOk }));
m.arm(true, 0);
fs = new Map([[1, fol('following')]]);
o.takeRefused = [];
for (const t of [7.0, 7.1]) { m.round(fs, LINK, '', t); o.takeRefused.push(sent.slice()); sent.length = 0; }
takeOk = true; m.round(fs, LINK, '', 7.2); o.takeRefused.push(sent.slice());
// let go by the hub: nothing more to it, a stop neither, until someone picks again
({ m, sent } = rig());
m.arm(true, 0);
fs = new Map([[1, fol('following')]]);
m.round(fs, LINK, '', 8.0); sent.length = 0;
m.released(1);
o.doingReleased = m.doing(1, 8.05);
m.settle(fs, LINK, 'hidden', 8.05);
m.round(fs, LINK, '', 8.1); m.settle(fs, LINK, 'hidden', 8.15); m.round(fs, LINK, '', 8.2);
fs.set(1, fol('idle')); m.round(fs, LINK, '', 8.25); m.settle(fs, LINK, '', 8.3);
m.arm(false, 8.35); m.settle(fs, LINK, '', 8.35);
o.hubReleased = sent.slice(); sent.length = 0;
m.arm(true, 8.4); fs.set(1, fol('following', 200, 0, [true, true], 0, 2)); m.round(fs, LINK, '', 8.4);
o.repicked = sent.slice();
// let go by the hub between a pick and its take: not taken
({ m, sent } = rig());
m.arm(true, 0);
fs = new Map([[1, fol('following')]]);
m.round(fs, { ...LINK, ok: false }, '', 8.5);      // picked; no link, so not taken yet
m.released(1);
m.round(fs, LINK, '', 8.6);
o.releasedBeforeTake = sent.slice();
// given up: a stop, then let go
({ m, sent } = rig());
m.arm(true, 0);
fs = new Map([[1, fol('following')]]);
m.round(fs, LINK, '', 9.0); sent.length = 0;
fs.set(1, fol('lost', 0, 0, [false, false], 2));
m.round(fs, LINK, '', 9.1); m.round(fs, LINK, '', 9.2);
o.gaveUp = sent.slice();
// the link found gone by a round, before any settle: forgotten there too, still given back
({ m, sent } = rig());
m.arm(true, 0);
fs = new Map([[1, fol('following', 200, 0, [true, true], 0, 2)]]);
m.round(fs, LINK, '', 6.0);
m.round(fs, { ...LINK, ok: false }, '', 6.05);
sent.length = 0;
fs.set(1, fol('idle'));
m.settle(fs, LINK, '', 6.1);
o.roundForgets = sent.slice();
// random states, links, views, times, switches and releases by the hub: settle
// never moves anything; every jog goes to a camera taken and not let go since;
// nothing taken that the hub let go until a pick or Move mounts switched on;
// nothing let go that was not held
({ m, sent } = rig());
m.arm(true, 0);
let seed = 7; const rnd = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;
const STATES = ['idle', 'following', 'searching', 'lost'];
let moves = 0, settleMoves = 0, blindMoves = 0, takes = 0, letGos = 0, hubReleases = 0;
const held = new Map(), mayTake = new Map(), seenPicks = new Map(), bad = [];
for (let i = 0; i < 6000; i++) {
  const now = 10 + i * 0.03;
  const f2 = new Map();
  for (let c = 1; c <= 5; c++) if (rnd() < 0.9)
    f2.set(c, fol(STATES[Math.floor(rnd() * 4)], (rnd() - 0.5) * 600, (rnd() - 0.5) * 300,
                  [rnd() < 0.7, rnd() < 0.7], rnd() * 2, Math.floor(rnd() * 3)));
  const L = { ok: rnd() < 0.9, hub: rnd() < 0.9, mounts: { 1: { pt: 2 }, 2: { pt: 3 }, 3: { pt: 1 }, 4: { pt: 4 }, 5: { pt: rnd() < 0.8 ? 2 : 0 } } };
  if (rnd() < 0.05) {
    const on = !m.armed; m.arm(on, now);
    if (on) for (const c of m.drives.keys()) mayTake.set(c, true);
  }
  if (rnd() < 0.03) { const c = 1 + Math.floor(rnd() * 5); m.released(c); held.set(c, false); mayTake.set(c, false); hubReleases++; }
  const before = sent.length, isRound = rnd() < 0.5;
  const blind = rnd() < 0.85 ? '' : ['hidden', 'recording', 'picture', 'slow'][Math.floor(rnd() * 4)];
  if (isRound) {
    for (const [c, f] of f2) if (f.picks !== seenPicks.get(c)) { seenPicks.set(c, f.picks); mayTake.set(c, true); }
    m.round(f2, L, blind, now);
  } else m.settle(f2, L, blind, now);
  for (const [c, what] of sent.slice(before)) {
    if (what === 'take') { if (!mayTake.get(c)) bad.push(['taken after the hub let it go, with no pick', c, i]); held.set(c, true); takes++; }
    else if (what === 'let-go') { if (!held.get(c)) bad.push(['let go, not held', c, i]); held.set(c, false); letGos++; }
    else {
      if (!held.get(c)) bad.push(['a jog for a camera not held', c, what, i]);
      if (what[0] || what[1]) { moves++; if (!isRound) settleMoves++; if (blind || !L.hub || !L.ok || !m.armed) blindMoves++; }
    }
  }
}
o.fuzz = { moves, settleMoves, blindMoves, takes, letGos, hubReleases, bad: bad.slice(0, 5), nbad: bad.length };
console.log(JSON.stringify(o));
""", DRIVE.as_uri())


def shape(seq):
    return [[c, j if isinstance(j, str) else ("move" if j[0] or j[1] else "stop")] for c, j in seq]


assert out["blind"] == ["", "slow", "picture", "picture", "picture", "recording", "recording", "hidden"], out["blind"]
WORDS = {"hidden": "this page is hidden", "recording": "the picture is a recording",
         "picture": "no picture is arriving", "slow": "too few detection rounds a second to steer by"}
for why, (got, logs, doing) in out["each"].items():
    assert [shape(x) for x in got] == [[[1, "take"], [1, "move"]], [[1, "stop"]], [[1, "move"]], [[1, "stop"], [1, "let-go"]]], \
        f"{why}: one stop and kept, then on; released meanwhile, a stop and given back at once: {got}"
    assert logs == [f"Mounts still: {WORDS[why]}", "Mounts may move again", f"Mounts still: {WORDS[why]}"] and doing == "", (why, logs, doing)
stop, back, logged, again = out["releasedNoHub"]
assert shape(stop) == [[1, "stop"]] and shape(back) == [[1, "let-go"]] and logged == 1, \
    f"released with the hub not connected: the let-go goes when it can, once, or the camera stays held: {out['releasedNoHub']}"
assert shape(again) == [[1, "take"], [1, "move"]], f"picked again before the hub was back: {again}"
pts, pans, want = out["presets"]
assert pts == [2, 4, 4] and pans == want + [0] and want[0] > want[1] > 0, \
    f"each jog goes with the preset it was worked out for, or it runs at another speed: {out['presets']}"
assert out["off"] == [], f"Move mounts off sends nothing: {out['off']}"
assert shape(out["on"]) == [[1, "take"], [1, "move"]] and out["on"][1][1][0] > 0, \
    f"only the following camera with a known preset, taken before it moves: {out['on']}"
assert shape(out["hidden"]) == [[1, "stop"]], f"hidden: one stop, then nothing, and still held: {out['hidden']}"
assert out["backSettle"] == [], "in view again, nothing moves before a round"
assert shape(out["back"]) == [[1, "move"]], f"in view again: moving, with no new take: {out['back']}"
assert shape(out["noHub"]) == [[1, "stop"]], out["noHub"]
assert out["noLink"] == [] and shape(out["linkBack"]) == [[1, "let-go"]], \
    f"no link: nothing, and no stop later; released then, given back: {out['noLink']}, {out['linkBack']}"
assert shape(out["release"]) == [[1, "stop"], [1, "let-go"]], f"a release stops its mount at once, then gives it back: {out['release']}"
assert shape(out["disarm"]) == [[1, "stop"], [1, "let-go"], [2, "let-go"]], \
    f"switched off: a stop for the moving mount only, every camera given back: {out['disarm']}"
assert shape(out["rearm"]) == [[1, "take"], [1, "move"], [2, "take"], [2, "stop"]], \
    f"switched on: each following camera taken, its first round sent, a holding one's zero too: {out['rearm']}"
assert shape(out["gone"]) == [[1, "stop"], [1, "let-go"]], f"a camera with no window is stopped and given back: {out['gone']}"
assert shape(out["windowBack"]) == [[1, "take"], [1, "move"]], f"its window back, still following: taken again: {out['windowBack']}"
assert shape(out["noPreset"]) == [[1, "stop"]], f"no preset: a stop, and still held: {out['noPreset']}"
assert shape(out["refused"]) == [[1, "take"], [1, "move"], [1, "let-go"]], \
    f"a jog the link refused is forgotten: no stop later, the camera still given back: {out['refused']}"
assert [shape(x) for x in out["takeRefused"]] == [[], [], [[1, "take"], [1, "move"]]], \
    f"a take that cannot go: no jog, and asked again: {out['takeRefused']}"
assert out["hubReleased"] == [], f"let go by the hub: nothing more to it, not a stop, not a let-go: {out['hubReleased']}"
assert out["doingReleased"] == "", f"let go by the hub, the page shows it doing nothing: {out['doingReleased']!r}"
assert shape(out["repicked"]) == [[1, "take"], [1, "move"]], out["repicked"]
assert out["releasedBeforeTake"] == [], f"let go by the hub before its take: not taken: {out['releasedBeforeTake']}"
assert shape(out["gaveUp"]) == [[1, "stop"], [1, "let-go"]], f"given up: a stop, then given back: {out['gaveUp']}"
assert shape(out["roundForgets"]) == [[1, "let-go"]], \
    f"a round that finds the link gone forgets the move: no stop for it later, still given back: {out['roundForgets']}"
fz = out["fuzz"]
assert fz["settleMoves"] == 0, f"a settle moved a mount: {fz}"
assert fz["blindMoves"] == 0, f"a mount moved with Move mounts off, no link or hub, or the page unable to see: {fz}"
assert fz["nbad"] == 0, fz["bad"]
assert fz["moves"] > 100 and fz["takes"] > 20 and fz["letGos"] > 20 and fz["hubReleases"] > 50, fz
print("   off: nothing; on: only cameras following someone, on mounts the hub has heard,\n"
      "   each taken from the hub before its first jog, at the preset it was worked out\n"
      "   for; hidden, a recording, no picture, too few rounds, the hub not connected,\n"
      "   no preset: a stop for a moving mount, and the camera kept; switched off,\n"
      "   released, given up, no window: a stop, then the camera given back; its window\n"
      "   back, taken again; no link: nothing, and no late stop; a take that cannot go,\n"
      "   no jog; let go by the hub, nothing at all until a pick; switched on, each\n"
      f"   camera's first round takes the head again; {fz['moves']} moves, {fz['takes']} takes and\n"
      f"   {fz['letGos']} let-gos in 6000 random rounds and settles with {fz['hubReleases']} releases by the hub:\n"
      "   none from a settle, every jog to a camera held, none taken back without a pick   OK")

print("\nALL CHECKS PASSED")
