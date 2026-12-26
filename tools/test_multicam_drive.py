"""Moving the mounts from the multicam tracker: what each mount is sent.

docs/multicam/law.js says how fast, docs/multicam/drive.js what goes to each PTS
camera's mount, round by round.  Their own JavaScript is RUN IN NODE here, not
transcribed.

WHAT THIS TEST IS PROTECTING.

  the PC tracker's law     law.js is a copy of pc_app/cv/follow_law.py: what a
                           lens shows, the Speed and its words, the speed asked
                           for and the jog that makes it, what an axis is doing,
                           how often positions come: the two are run on the same
                           inputs and must agree.  And Drive, shown the same
                           person at the same moments, sends the very jogs the PC
                           tracker's own _drive() sends
  its numbers              the pacing and the lost stop are read from
                           pc_app/cv/tracking_loop.py, the joystick curve and the
                           default speeds from the Teensy's MountMotion.cpp, both
                           builds
  people walking           simulated, at this page's rounds and with its picture,
                           later than the PC's: they stay in the picture, the
                           mount does not swing past them, and is never stopped
                           dead while it turns; at the fewest rounds it steers by,
                           still steady
  holding                  one stop when the head comes to rest, then nothing;
                           a pick (or switching Move mounts on) sends its first
                           decision even when it is a stop, which takes the
                           camera from a look-at subject, as on the PC
  directions               a head right of the aim pans right (+), a head below
                           it tilts down (-), as the PC tracker sends them
  pacing                   no more than JOG_RATE_HZ jogs a second to a mount
  gentle stops             a jog of nothing stops the motors dead, whatever their
                           speed.  So a mount comes to rest on the smallest jog
                           there is, and one stop goes once it stands: lost for
                           LOST_STOP_S, given up, released, no picture.  At once
                           only for Move mounts off (Esc, Stop all).  Lost at few
                           rounds a second it begins sooner, before the mount's own
                           watchdog (WATCHDOG_S), which stops it dead too
  stops are only stops     they go only to a mount this page set moving and that
                           may still be moving (STOP_WORTH_S: it stops by itself
                           0.5 s after its last jog, and a pan/tilt jog, a zero
                           one too, drops a look-at subject chosen since); a link
                           that has gone forgets, so no stop arrives late when it
                           comes back
  another camera's window  a mount that turns right round, or tilts as far as one
                           can, without the person coming near is following
                           somebody in another camera's picture: they are given
                           up, and why is said
  when nothing moves       Move mounts off, no link, the hub not connected, a
                           mount the hub has not heard, a camera with no window,
                           or a page that cannot see well enough (blindness():
                           hidden, playing a recording, no picture arriving, fewer
                           than MIN_ROUNDS_PER_S rounds a second): never a move,
                           and a mount that was moving comes to rest; between
                           rounds (settle) only ever stops
  the preset               each jog goes with the mount's fastest pan/tilt preset,
                           whatever its dial says, and is worked out for that one:
                           at another its size means another speed
  the Speed                each camera's own: its lens sets it as the hub says it,
                           a hand on the slider stays through a zoom
  the hub's hold           the hub moves a camera only while it holds it for
                           this page: taken before the first jog after a pick
                           (or Move mounts switched on), let go once finished with
                           (released, given up, its window gone, Move mounts off)
                           and standing still, whatever the page can see, but only
                           once the hub can hear it: one left held is refused to
                           another tracker; kept through a pause (hidden, no hub,
                           not heard, no link); let go by the hub, nothing more
                           goes to it, a stop neither, until someone picks again;
                           a take that cannot go sends no jog

Skips cleanly when node is absent — a missing tool, not a failure.  Run
directly, or via tools/run_tests.sh with the rest.
"""
import json
import math
import os
import pathlib
import random
import re
import shutil
import subprocess
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
WEB = REPO / "docs" / "multicam"
DRIVE, LAW, FOLLOW = (WEB / f"{m}.js" for m in ("drive", "law", "follow"))
sys.path.insert(0, str(REPO / "pc_app"))

if not shutil.which("node"):
    print("node not installed — skipping the multicam page's drive checks.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

from cv import follow_law as law                                # noqa: E402

PRELUDE = f"""
const L = await import({json.dumps(LAW.as_uri())});
const D = await import({json.dumps(DRIVE.as_uri())});
const F = await import({json.dumps(FOLLOW.as_uri())});
const IN = JSON.parse((await import('node:fs')).readFileSync(process.argv[2], 'utf8'));
"""


def node(harness: str, given=None) -> dict:
    with tempfile.TemporaryDirectory() as d:
        h, g = pathlib.Path(d) / "h.mjs", pathlib.Path(d) / "in.json"
        h.write_text(PRELUDE + harness)
        g.write_text(json.dumps(given))
        r = subprocess.run(["node", str(h), str(g)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


JS = DRIVE.read_text()
TL = (REPO / "pc_app" / "cv" / "tracking_loop.py").read_text()


def js_const(name: str) -> float:
    m = re.search(rf"export const {name} = ([0-9.]+);", JS)
    assert m, f"drive.js has no {name}"
    return float(m.group(1))


def py_const(name: str) -> float:
    m = re.search(rf"^{name}\s*=\s*([0-9.]+)", TL, re.M)
    assert m, f"{name} is no longer in tracking_loop.py — what replaced it?"
    return float(m.group(1))


def near(a, b, tol=1e-9):
    return a == b or (a is not None and b is not None and abs(a - b) <= tol * max(1.0, abs(a), abs(b)))


# ---- 1. the numbers ------------------------------------------------------------------------
print("1. the numbers:")
for name in ("JOG_RATE_HZ", "LOST_STOP_S"):
    assert js_const(name) == py_const(name), f"{name}: drive.js {js_const(name)}, tracking_loop.py {py_const(name)}"
consts = {n: getattr(law, n) for n in dir(law) if n.isupper()}
theirs = node("""
const out = {};
for (const [k, v] of Object.entries(L)) if (k === k.toUpperCase()) out[k] = v;
console.log(JSON.stringify(out));
""")
assert json.loads(json.dumps(consts)) == theirs, \
    f"law.js and follow_law.py part: {({k: (consts.get(k), theirs.get(k)) for k in consts | theirs if json.loads(json.dumps(consts.get(k))) != theirs.get(k)})}"
for build in ("teensy41_mount", "teensy41_mount_ts3"):
    mm = (REPO / "firmware" / build / "MountMotion.cpp").read_text()
    m = re.search(r"JOG_EXPO_STRENGTH = ([0-9.]+)f;", mm)
    assert m and float(m.group(1)) == theirs["JOG_EXPO_STRENGTH"], f"{build}: the joystick curve"
    m = re.search(r"DEFAULT_PT_PRESETS\[5\] = \{\s*\{0,\s*0\},\s*((?:\{\s*\d+,\s*\d+\s*\},?\s*){4})\}", mm)
    assert m, f"{build}: DEFAULT_PT_PRESETS"
    fw = [[int(a), int(b)] for a, b in re.findall(r"\{\s*(\d+),\s*(\d+)\s*\}", m.group(1))]
    js = json.loads(re.search(r"DEFAULT_PT_PRESETS = (\[\[.*?\]\]);", JS).group(1))
    assert fw == js, f"{build}: the default pan/tilt presets {fw}, drive.js {js}"
    m = re.search(r"JOG_WATCHDOG_MS = (\d+);", mm)
    assert m and int(m.group(1)) == 1000 * js_const("WATCHDOG_S"), f"{build}: when a mount stops by itself"
    assert js_const("WATCHDOG_S") < js_const("STOP_WORTH_S") <= 1.0, \
        "a stop is worth sending only a little past the jog watchdog"
    # Fewest rounds a second that steer: at a fifth more than its gap (engine.js,
    # _pace) the page stops, well before the mounts would by themselves.
    assert 1.2 / js_const("MIN_ROUNDS_PER_S") <= 0.7 * int(m.group(1)) / 1000, \
        f"{build}: at MIN_ROUNDS_PER_S a mount stops by itself between one jog and the next"
    # The reason stops are rationed: a pan/tilt jog drops a held subject.
    ino = (REPO / "firmware" / build / f"{build}.ino").read_text()
    assert re.search(r"axis_mask == 0x03\)\s*\{.*?clearLaSubject\(\)", ino, re.S), \
        f"{build}: a CV jog (mask 0x03) no longer drops the look-at subject — is rationing stops still needed?"
print("   the pacing and the lost stop from tracking_loop.py, every number of the law from\n"
      "   follow_law.py, the joystick curve and default presets from both Teensy builds   OK")

# ---- 2. law.js is follow_law.py ---------------------------------------------------------------
print("\n2. law.js against follow_law.py, on the same inputs:")
rng = random.Random(20261226)
FORMATS = [None, [3840, 2160, False], [3840, 2160, True], [1920, 1080, False], [1920, 1080, True],
           [4096, 2160, False], [4096, 1720, True], [2868, 1512, True], [2880, 2160, False], [1280, 720, True],
           [6144, 3456, False], [5744, 3024, True], [6144, 2560, True], [0, 1080, False], [1920, 0, True]]
FOCALS = [None, 0, -3, 5, 12, 14.5, 25, 40, 100, 300]
optics = [[f, fmt] for f in FOCALS for fmt in FORMATS]

# An operator and a camera at random: a lens said, or gone; the slider moved; Auto pressed.
steps = []
for _ in range(400):
    r = rng.random()
    steps.append(["see", rng.choice(FOCALS), rng.choice(FORMATS)] if r < 0.45 else
                 ["set", rng.choice([0, 1, 3, 20, 37, 64, 99, 100, 500, 12.5])] if r < 0.85 else ["auto"])

speeds = [[e, fw, speed, view, vmax, accel, gap]
          for fw in (480, 640, 960, 1280)
          for speed, view in ((73.0, 36.6), (39.2, 19.6), (13.4, 6.7), (20.0, 10.0), (100.0, 3.0), (1.0, 0.5))
          for vmax, accel in ((1, 1), (15, 15), (30, 15), (50, 60), (7, 0), (0, 5))
          for gap in (0.0, 0.125, 0.2)
          for e in (-900, -321.5, -100, -12, -3, -1.9, 0, 1.9, 2.1, 5, 17.25, 40, 99.9, 250, 640)]
shares = [i / 200 for i in range(-10, 211)]
fours = [[[1, 1], [10, 5], [30, 15], [20, 40]], [[30, 5], [30, 15], [30, 10], [1, 1]], [[5, 5]] * 4,
         [[1, 1], [5, 5], [10, 10], [15, 15]], [[9, 1], [0, 0], [0, 9], [9, 0]]]

# One axis: asked, looked at, stopped, brought to rest, at uneven times.
axis, t = [], 0.0
for _ in range(1500):
    t += rng.choice((0.0, 0.05, 0.08, 0.3, 1.0)) * rng.random()
    r = rng.random()
    axis.append(["ask", rng.choice((-30, -4.4, -0.01, 0.01, 2.0, 30)), rng.choice((15, 15, 60, 0)), t] if r < 0.4 else
                ["stopped"] if r < 0.45 else ["rest", t] if r < 0.7 else ["at", t])
paces, t = [], 5.0
for _ in range(200):
    t += rng.choice((0.05, 0.08, 0.25, 0.9)) * (0.5 + rng.random())
    paces.append(t)

got = node("""
const o = {};
o.optics = IN.optics.map(([f, fmt]) => [L.halfView(f, fmt), L.formatName(fmt), fmt && fmt[1] ? L.pictureMm(...fmt) : null]);
const g = new L.FollowSpeed();
o.steps = IN.steps.map(([what, ...a]) => {
  if (what === 'see') g.see(...a); else if (what === 'set') g.set(...a); else g.trim = 1;
  return [g.speed, g.view, g.automatic, g.why, g.shot];
});
o.made = [new L.FollowSpeed(500).byHand, new L.FollowSpeed(0).byHand, new L.FollowSpeed().speed];
o.speeds = IN.speeds.map(c => { const v = L.axisSpeed(...c); return [v, L.jogAt(v, c[4])]; });
o.jogs = IN.shares.map(s => [L.jogForSpeed(s), L.jogExpo(L.jogForSpeed(s))]);
o.fastest = IN.fours.map(p => L.fastest(p));
const r = new L.Ramp();
o.axis = IN.axis.map(([what, ...a]) => {
  const jog = what === 'ask' ? r.ask(...a) : what === 'stopped' ? r.stopped() : what === 'rest' ? r.restingJog(a[0]) : r.at(a[0]);
  return [r.v, r.turned, jog === undefined ? null : jog];
});
const p = new L.Pace();
o.paces = IN.paces.map(t => p.fresh(t));
console.log(JSON.stringify(o));
""", {"optics": optics, "steps": steps, "speeds": speeds, "shares": shares, "fours": fours, "axis": axis, "paces": paces})

for (focal, fmt), (half, name, mm) in zip(optics, got["optics"]):
    assert near(half, law.half_view(focal, fmt)) and name == law.format_name(fmt), \
        f"{focal} mm {fmt}: law.js {half} {name!r}, follow_law.py {law.half_view(focal, fmt)} {law.format_name(fmt)!r}"
    assert mm is None or near(mm, law.picture_mm(*fmt)), (fmt, mm)
g = law.FollowSpeed()
for step, (speed, view, automatic, why, shot) in zip(steps, got["steps"]):
    if step[0] == "see":
        g.see(*step[1:])
    elif step[0] == "set":
        g.set(step[1])
    else:
        g.trim = 1.0
    assert near(speed, g.speed) and near(view, g.view) and (automatic, why, shot) == (g.automatic, g.why, g.shot), \
        f"after {step}: law.js {speed}, {view}, {automatic}, {why!r}; follow_law.py {g.speed}, {g.view}, {g.automatic}, {g.why!r}"
assert got["made"] == [law.SPEED_MAX, law.SPEED_MIN, law.SPEED_BY_HAND], got["made"]
for c, (v, jog) in zip(speeds, got["speeds"]):
    want = law.axis_speed(*c)
    assert near(v, want) and jog == law.jog_at(want, c[4]), \
        f"axis_speed{tuple(c)}: law.js {v} deg/s, jog {jog}; follow_law.py {want}, {law.jog_at(want, c[4])}"
for s, (jog, back) in zip(shares, got["jogs"]):
    assert near(jog, law.jog_for_speed(s)) and near(back, min(1.0, max(0.0, s))), (s, jog, back)
assert [tuple(f) for f in got["fastest"]] == [law.fastest(p) for p in fours], got["fastest"]
ramp = law.Ramp()
for step, (v, turned, jog) in zip(axis, got["axis"]):
    want = {"ask": ramp.ask, "at": ramp.at, "rest": ramp.resting_jog, "stopped": ramp.stopped}[step[0]](*step[1:])
    assert near(v, ramp._v) and near(turned, ramp.turned) and near(jog, want), \
        f"an axis after {step}: law.js {v} deg/s, turned {turned}, {jog}; follow_law.py {ramp._v}, {ramp.turned}, {want}"
pace = law.Pace()
assert all(near(a, pace.fresh(t)) for a, t in zip(got["paces"], paces)), "how often positions come"
print(f"   {len(optics)} lenses and formats, a Speed through {len(steps)} zooms, hands and Autos,\n"
      f"   {len(speeds)} speeds and their jogs, an axis through {len(axis)} steps: the same   OK")

# ---- 3. Drive is the PC tracker's _drive() ------------------------------------------------------
print("\n3. Drive against the PC tracker's own _drive(), shown the same person:")
from PyQt6.QtWidgets import QApplication                       # noqa: E402

app = QApplication.instance() or QApplication([])
import cv.tracking_loop as tl                                  # noqa: E402

W, H = 960, 540
BENCH = [[1, 1], [10, 5], [20, 10], [30, 15]]                  # a mount's four speeds: deg/s, deg/s^2


class FakeMM:
    def __init__(self):
        self.jogs = []

    def send_mc_pc_track(self, cam, on):
        pass

    def send_jog(self, mid, pan, tilt, *a, pt_preset=None, axis_mask=0x0F, **k):
        assert axis_mask == 0x03
        self.jogs.append([pan, tilt, pt_preset])


class NoYolo:
    available, _imgsz, model_name = False, 320, "none"

    def detect(self, frame):
        return []


class NoCap:
    def get_frame(self):
        return None


# Somebody walking about: away, back, standing still with a pose's jitter, away again; now and
# then the zoom moves, the operator's hand is on the slider, or somebody else is picked.
walk, t, x, y, gx, gy = [], 3.0, 0.0, 0.0, 300.0, 40.0
for k in range(1600):
    t += rng.choice((0.07, 0.08, 0.09, 0.2))
    if rng.random() < 0.05:
        gx, gy = rng.choice(((0, 0), (0, 0), (rng.uniform(-450, 450), rng.uniform(-200, 200)), (gx, 0)))
    x += 0.15 * (gx - x) + rng.gauss(0, 2)
    y += 0.15 * (gy - y) + rng.gauss(0, 2)
    r = rng.random()
    what = (["see", rng.choice([12, 25, 40, None]), rng.choice([[3840, 2160, False], [1920, 1080, True], None])] if r < 0.01 else
            ["set", rng.choice([5, 20, 60])] if r < 0.02 else ["auto"] if r < 0.03 else
            ["presets", rng.choice([BENCH, [[1, 1], [5, 5], [10, 10], [15, 15]], [[60, 60], [2, 2], [3, 3], [4, 4]]])] if r < 0.035
            else ["pick"] if k == 0 or r < 0.045 else None)
    walk.append([t, x, y, what])
lp = tl.TrackingLoop(FakeMM(), NoCap(), detector=NoYolo())
lp._timer.stop()
lp._frame_w, lp._frame_h, lp._target_cx, lp._target_cy = W, H, 0.0, 0.0
clock, presets = [0.0], [BENCH]
lp._clock = lambda: clock[0]
lp.set_pt_presets(lambda mid: presets[0])
theirs = []
for t, x, y, what in walk:
    clock[0] = t
    if what and what[0] == "see":
        lp.follow.see(*what[1:])
    elif what and what[0] == "set":
        lp.follow.set(what[1])
    elif what and what[0] == "auto":
        lp.follow.trim = 1.0
    elif what and what[0] == "presets":
        presets[0] = what[1]
    elif what:                                                 # what a pick does (select_person)
        lp._moving, lp._sent_zero = [True, True], False
    lp._mm.jogs.clear()
    lp._drive(x, y)
    theirs.append(lp._mm.jogs[0] if lp._mm.jogs else None)
lp.shutdown()
ours = node("""
const { W, H, walk } = IN;
let presets = IN.bench;
const f = new F.Follower(), d = new D.Drive();
console.log(JSON.stringify(walk.map(([t, x, y, what]) => {
  f.update([{ box: [0, 0, W, H], head: [W / 2 + x, H / 2 + y], from: 'face' }], W, H, 0.5, F.HOLD_FRACTION, t);
  if (what && what[0] === 'see') d.follow.see(what[1], what[2]);
  else if (what && what[0] === 'set') d.follow.set(what[1]);
  else if (what && what[0] === 'auto') d.follow.trim = 1;
  else if (what && what[0] === 'presets') presets = what[1];
  else if (what) { f.pickAt(W / 2, H / 2); d.pick(); }
  const jog = d.round(f, presets, t);
  return jog && [jog[0], jog[1], d.pt];
})));
""", {"W": W, "H": H, "walk": walk, "bench": BENCH})
part = [(i, w, a, b) for i, (w, a, b) in enumerate(zip(walk, theirs, ours)) if a != b]
assert not part, f"{len(part)} of {len(walk)} rounds: the PC tracker and the page part, first at round " \
    f"{part[0][0]} {part[0][1]}: {part[0][2]} there, {part[0][3]} here"
sent = [j for j in ours if j]
assert len(sent) > 500 and sum(j[:2] == [0, 0] for j in sent) > 5 and sum(j is None for j in ours) > 100 \
    and {j[2] for j in sent} == {1, 4} and min(max(abs(j[0]), abs(j[1])) for j in sent if j[:2] != [0, 0]) == 1, \
    "the walk never came to rest, held, slowed down and changed presets, so it proves little"
print(f"   {len(walk)} rounds of somebody walking, standing, zoomed and picked again: the same\n"
      f"   {len(sent)} jogs, at the same preset, and the same silences   OK")

# ---- 4. people walking, simulated -----------------------------------------------------------------
print("\n4. people walking, on a simulated mount:")
SIM = r"""
// A mount that ramps as the Teensy's does and stops itself half a second after its
// last jog; person(t) in degrees; the picture `late` s old when a round uses it.
const W = 480, H = 270, dt = 0.001;
let seed = 3;
const rnd = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;
const gauss = s => s * Math.sqrt(-2 * Math.log(1 - rnd())) * Math.cos(2 * Math.PI * rnd());
function follow(person, focal, fmt, { late = 0.3, rate = 12, secs = 10, noise = 1.2, presets = IN.bench, lens = focal,
                                      metres = 5, aimed = person(0), gone = Infinity } = {}) {
  const f = new F.Follower(), d = new D.Drive();
  d.follow.see(lens, fmt);
  const vmax = presets[3][0], accel = presets[3][1];
  const px = W / 2 / Math.tan(L.halfView(focal, fmt) * Math.PI / 180);
  const wide = Math.max(8, 0.5 / metres * px);           // their shoulders
  let th = aimed, v = 0, want = 0, due = 0, heard = 0, jolt = 0, picked = false, turns = 0, way = 0;
  const seen = [], coming = [];
  let worst = 0, out = 0, past = 0, fastest = 0;
  const n = Math.round(secs / dt);
  for (let k = 0; k < n; k++) {
    const t = k * dt, off = Math.max(-89, Math.min(89, person(t) - th));
    seen.push(Math.tan(off * Math.PI / 180) * px);
    if (t >= due) {
      due += 1 / rate;
      const e = seen[Math.max(0, k - Math.round((late - 0.03) / dt))] + gauss(noise);
      const people = Math.abs(e) < W / 2 && t < gone ?
        [{ box: [W / 2 + e - wide / 2, H / 2 - wide / 3, wide, 3 * wide], head: [W / 2 + e, H / 2], from: 'face' }] : [];
      f.update(people, W, H, 0.5, F.HOLD_FRACTION, t);
      if (!picked && people.length) { picked = f.pickAt(W / 2 + e, H / 2); d.pick(); }
      const jog = picked && d.round(f, presets, t);
      if (jog) coming.push([t + 0.03, jog[0]]);
    }
    while (coming.length && coming[0][0] <= t) {
      const jog = coming.shift()[1];
      heard = t;
      if (jog) want = Math.sign(jog) * L.jogExpo(Math.abs(jog) / 1000) * vmax;
      else { jolt = Math.max(jolt, Math.abs(v)); v = want = 0; }
    }
    if (t - heard > 0.5 && v) { jolt = Math.max(jolt, Math.abs(v)); v = want = 0; }
    v += Math.max(-accel * dt, Math.min(accel * dt, want - v));
    th += v * dt;
    const s = seen[k] / (W / 2);
    worst = Math.max(worst, Math.abs(s)); out += Math.abs(s) > 1; past = Math.max(past, -s);
    fastest = Math.max(fastest, Math.abs(v));
    const w = Math.abs(v) < 0.15 ? 0 : Math.sign(v);
    if (w && way && w !== way) turns++;
    way = w || way;
  }
  return { worst, out: out / n, past, jolt, turns, fastest, end: seen[n - 1] / (W / 2), v };
}
const walking = (metres, speed = 1.4, start = 1, stop = 6) => t => {
  t = Math.max(0, Math.min(t, stop) - start);
  return Math.atan((t > 0.5 ? speed * (t - 0.25) : speed * t * t) / metres) * 180 / Math.PI;
};
"""
UHD, CROP = [3840, 2160, False], [1920, 1080, True]
SHOTS = [[12, UHD, 3], [12, UHD, 5], [25, UHD, 5], [25, UHD, 10], [40, UHD, 10], [40, CROP, 10], [40, CROP, 20]]
LATE = [0.2, 0.3, 0.35]
sim = node(SIM + """
const o = {};
o.walks = IN.shots.map(([focal, fmt, m]) => IN.late.map(late => follow(walking(m), focal, fmt, { late, metres: m })));
o.few = IN.shots.map(([focal, fmt, m]) => follow(walking(m), focal, fmt, { late: 0.35, rate: D.MIN_ROUNDS_PER_S, metres: m }));
o.picks = [[12, IN.shots[0][1]], [25, IN.shots[0][1]], [40, IN.shots[5][1]]].flatMap(([focal, fmt]) =>
  [0.3, 0.8].flatMap(share => [12, D.MIN_ROUNDS_PER_S].map(rate => {
    const there = share * L.halfView(focal, fmt);
    return [focal, share, rate, follow(() => there, focal, fmt, { rate, late: 0.35, secs: 7, aimed: 0 })];
  })));
o.lens = [0.5, 0.7, 1.4, 2].map(x => follow(walking(8), 25, IN.shots[0][1], { lens: 25 * x, metres: 8 }));
o.gone = [12, 10, 8, 6, 5, D.MIN_ROUNDS_PER_S].map(rate =>
  [rate, follow(walking(4), 12, IN.shots[0][1], { rate, metres: 4, gone: 3 })]);
console.log(JSON.stringify(o));
""", {"bench": BENCH, "shots": SHOTS, "late": LATE})
REST = 2 * tl.HOLD_FRACTION                                     # a share of half the picture
for (focal, fmt, metres), runs in zip(SHOTS, sim["walks"]):
    name = f"{focal} mm {law.format_name(fmt)}, {metres} m away"
    for late, r in zip(LATE, runs):
        assert r["out"] == 0 and r["worst"] < 0.97, f"{name}, {late} s late: {100 * r['worst']:.0f}% of the way to the edge"
        assert abs(r["end"]) <= REST and r["turns"] <= 1 and r["jolt"] <= 0.2, f"{name}, {late} s late: {r}"
    print(f"   {focal} mm {law.format_name(fmt):9s} {metres:2d} m: {100 * max(r['worst'] for r in runs):3.0f}% of the way to the edge")
for (focal, fmt, metres), r in zip(SHOTS, sim["few"]):
    assert r["turns"] <= 2 and r["jolt"] <= 0.2, f"{focal} mm, {metres} m, {js_const('MIN_ROUNDS_PER_S')} rounds a second: {r}"
for focal, share, rate, r in sim["picks"]:
    assert r["past"] < 0.35 and r["turns"] <= 1 and abs(r["v"]) < 0.02 and abs(r["end"]) <= REST and \
        r["jolt"] <= 0.2, f"picked {100 * share:.0f}% of the way to the side, {focal} mm, {rate} rounds a second: {r}"
for r in sim["lens"]:
    assert r["turns"] <= 2 and abs(r["v"]) < 0.05, f"a lens figure wrong by up to double: {r}"
for rate, r in sim["gone"]:
    assert r["fastest"] > 5 and r["v"] == 0 and r["jolt"] <= 0.2, \
        f"lost while the mount turned at {r['fastest']:.0f} deg/s, {rate} rounds a second: stopped dead at {r['jolt']:.1f}"
print("   never stopped dead while turning; somebody picked at the side, too few rounds, a\n"
      "   lens figure wrong by half or double: no swinging to and fro   OK")

# What a jog is: a move; the smallest there is, on which a mount slows down; or a stop.
KIND = r"""
const kind = j => typeof j === 'string' ? j : !j ? null : Math.max(Math.abs(j[0]), Math.abs(j[1])) > 1 ? 'move' : j[0] || j[1] ? 'slow' : 'stop';
"""

# ---- 5. one mount, round by round -------------------------------------------------------------
print("\n5. one mount, round by round:")
out = node(KIND + r"""
const W = 480, P = D.DEFAULT_PT_PRESETS;
const f = (state, ex = 0, ey = 0, moving = [true, true], lostFor = 0) =>
  ({ state, err: [ex, ey], moving, hold: F.HOLD_FRACTION, size: [W, 270], lostFor });
const STILL = [false, false];
const o = {};
let d = new D.Drive(), t = 0;
// holding: the first decision goes (it takes the head), then nothing
o.hold = [d.round(f('following', 2, 1, STILL), P, t),
          d.round(f('following', 2, 1, STILL), P, t += 0.1),
          d.round(f('following', 3, 1, STILL), P, t += 0.1)];
// directions, and the law's own jog for them, at the mount's fastest
const law = e => L.jogAt(L.axisSpeed(e, W, L.SPEED_BY_HAND, L.SPEED_BY_HAND / 2, 15, 15), 15);
o.right = new D.Drive().round(f('following', 100, 0), P, 1);
o.belowLeft = new D.Drive().round(f('following', -100, 60), P, 1);
o.law = [law(100), law(60)];
// a run of rounds, `rate` a second: turned after someone for a second, then as `then` says
const run = (rate, then, n = 40) => {
  const e = new D.Drive(), out = [];
  let t = 50, last = 0;
  for (let i = 0; i < rate; i++) { if (e.round(f('following', 200, 0), P, t)) last = t; t += 1 / rate; }
  for (let i = 0; i < n; i++, t += 1 / rate) out.push([+(t - last).toFixed(3), kind(then(e, t, i / rate))]);
  return out;
};
o.rest = run(12, (e, t) => e.round(f('following', 1, 1, STILL), P, t));
o.lost = Object.fromEntries([20, 12, 10, 6, 4].map(rate => [rate, run(rate, (e, t, s) => e.round(f('searching', 0, 0, STILL, s), P, t))]));
o.found = run(12, (e, t, s) => e.round(s < 0.2 ? f('searching', 0, 0, STILL, s) : f('following', 200, 0), P, t), 5);
o.atOnce = run(12, (e, t) => e.rest(t - 0.08, true), 2);
o.forgot = run(12, (e, t, s) => { if (!s) e.forget(); return e.rest(t) || e.rest(t, true); }, 3);
// lost while holding: nothing at all
d = new D.Drive(); t = 40;
d.round(f('following', 1, 0, STILL), P, t);
o.lostHolding = [0.2, 0.36, 0.5].map(s => d.round(f('searching', 0, 0, STILL, s), P, t + s));
// a stop only while the mount may still be moving
const after = s => { const e = new D.Drive(); e.round(f('following', 200, 0), P, 60); return e.rest(60 + s, true); };
o.late = [after(D.STOP_WORTH_S - 0.01), after(D.STOP_WORTH_S + 0.01)];
// heard nothing for a second, it stopped by itself: nothing left to slow down
d = new D.Drive();
d.round(f('following', 200, 0), P, 70); d.round(f('following', 200, 0), P, 70.4);
o.byItself = kind(d.round(f('following', 1, 0, STILL), P, 71.4));
// pacing: 40 rounds a second for 2 s, and 12
o.paced = [40, 12].map(rate => {
  const e = new D.Drive(); let n = 0;
  for (let i = 0; i < 2 * rate; i++) if (e.round(f('following', 200, 0), P, 10 + i / rate)) n++;
  return n;
});
// a pick sends its first decision even when it is a stop
d = new D.Drive(); d.round(f('following', 1, 0, STILL), P, 90); d.pick();
o.repick = d.round(f('following', 1, 0, STILL), P, 90.1);
// the Speed, by hand and by the lens; the preset
const jogs = set => { const e = new D.Drive(); set(e.follow); return e.round(f('following', 40, 0), P, 100)[0]; };
o.speed = [5, 20, 60].map(v => jogs(s => s.set(v)));
o.lens = [40, 25, 12].map(mm => jogs(s => s.see(mm)));
o.pt = [IN.bench, [[60, 60], [2, 2], [3, 3], [4, 4]], P].map(p => { const e = new D.Drive(); e.round(f('following', 200, 0), p, 1); return e.pt; });
o.presets = [D.presetsOf({ pt: 3, presets: IN.bench }), D.presetsOf({ pt: 3, presets: null }), D.presetsOf({ pt: 0, presets: IN.bench }),
             D.presetsOf(null), D.presetsOf({ pt: 2, presets: [[0, 0], [0, 0], [0, 0], [0, 0]] })];
// turned and turned: how far before it is taken for another camera's window; near: where they
// are every other ten seconds; hold 0: no hold box
const far = (err, near = err, hold = F.HOLD_FRACTION) => {
  const e = new D.Drive(); let turned = 0, t = 0;
  for (; t < 200 && !e.astray; t += 0.08) {
    e.round({ ...f('following', ...(Math.floor(t / 10) % 2 ? near : err)), hold }, IN.bench, t);
    turned += Math.abs(e.ramps[err[0] ? 0 : 1].v) * 0.08;
  }
  return [e.astray, Math.round(turned)];
};
o.far = [far([200, 0]), far([-200, 0]), far([0, 100]), far([200, 0], [10, 10]), far([200, 0], [6, 3], 0), far([200, 0], [10, 10], 0)];
// ... and picked again on the way: counted from there
o.farAgain = [0, 1, 1].map((picked, k, a) => {
  if (!k) { a.e = new D.Drive(); a.t = 0; }
  if (picked && k === 1) a.e.pick();
  for (const end = a.t + 15; a.t < end; a.t += 0.08) a.e.round(f('following', 200, 0), IN.bench, a.t);
  return a.e.astray;
});
console.log(JSON.stringify(o));
""", {"bench": BENCH})
assert out["hold"] == [[0, 0], None, None], out["hold"]
p, t = out["law"]
assert out["right"] == [p, 0] and p > 0, (out["right"], p)
assert out["belowLeft"] == [-p, -t] and t > 0, "a head left of and below the aim: pan left (-), tilt down (-)"


def gently(run, what, first=0.0, by=0.5):
    """Nothing, then slowing down, one stop, and nothing more; when it began, after the last jog."""
    kinds = [k for _, k in run]
    n = next(i for i, k in enumerate(kinds) if k)
    m = kinds.index("stop")
    assert kinds == [None] * n + ["slow"] * (m - n) + ["stop"] + [None] * (len(kinds) - m - 1) and m > n, f"{what}: {run}"
    assert first <= run[n][0] < by, f"{what}: slowed down {run[n][0]} s after the last jog; the mount stops dead by itself at 0.5"
    assert all(b[0] - a[0] < 0.5 for a, b in zip(run[n:m + 1], run[n + 1:m + 1])), f"{what}: {run}"


gently(out["rest"], "arrived")
for rate, run in out["lost"].items():
    gently(run, f"lost, {rate} rounds a second", first=0.3 if int(rate) > 6 else 0.0)
assert out["lost"]["20"][6][1] is None and out["lost"]["20"][7][1] == "slow", \
    f"lost at 20 rounds a second: carried on for {js_const('LOST_STOP_S')} s, then slowed down: {out['lost']['20'][:10]}"
assert [k for _, k in out["found"]] == [None, None, None, "move", "move"], f"lost for a moment, found again: {out['found']}"
assert [k for _, k in out["atOnce"]] == ["stop", None], f"at once, not waiting for the next jog's turn: {out['atOnce']}"
assert [k for _, k in out["forgot"]] == [None] * 3, f"forgotten, and stopped all the same: {out['forgot']}"
assert out["lostHolding"] == [None, None, None], out["lostHolding"]
assert out["late"] == [[0, 0], None], out["late"]
assert out["byItself"] == "stop", f"a mount that stopped by itself was {out['byItself']}ed down"
assert out["paced"] == [40, 24], f"40 rounds a second for 2 s, at most 20 jogs a second; 12, a jog each: {out['paced']}"
assert out["repick"] == [0, 0], out["repick"]
assert 0 < out["speed"][0] < out["speed"][1] < out["speed"][2], f"more Speed, a bigger jog: {out['speed']}"
assert 0 < out["lens"][0] < out["lens"][1] < out["lens"][2], f"the wider the shot, the bigger the jog: {out['lens']}"
assert out["pt"] == [4, 1, 4], f"the mount's fastest preset, whatever its dial: {out['pt']}"
firmware = json.loads(re.search(r"DEFAULT_PT_PRESETS = (\[\[.*?\]\]);", JS).group(1))
assert out["presets"] == [BENCH, firmware, None, None, firmware], out["presets"]
right, left, down, met, met_bare, passed_bare = out["far"]
assert right[0] and left[0] and 350 < right[1] == left[1] < 375, f"right round and never met: {right}, {left}"
assert down[0] and 115 < down[1] < 130, f"tilted as far as a camera can: {down}"
for box, m in (("the", met), ("no", met_bare)):
    assert not m[0] and m[1] > 700, f"met on the way every time, with {box} hold box, and given up all the same: {m}"
assert passed_bare[0], f"with no hold box, near is where it would come to rest: {passed_bare}"
assert out["farAgain"] == [False, False, True], f"250 degrees after one person, then a new pick: from there: {out['farAgain']}"
print("   holding: one stop, then nothing; a pick sends its first decision, a stop too;\n"
      "   right is +pan, below is -tilt; at most 20 jogs a second, at the mount's fastest\n"
      "   preset; arrived or lost, slowed down and stopped once, in time for the mount's\n"
      "   own watchdog at every rate; found again within a moment, on it goes; at once\n"
      "   when asked; no stop for a mount that has stopped by itself; more Speed or a\n"
      "   wider lens, a bigger jog; right round without meeting them: not their camera   OK")

# ---- 6. every camera: when nothing moves, and the hub's hold ------------------------------------
print("\n6. every camera: when nothing moves, and the hub's hold:")
out = node(KIND + r"""
const W = 480;
const fol = (state, ex = 200, ey = 0, moving = [true, true], lostFor = 0, picks = 1) =>
  ({ state, err: [ex, ey], moving, hold: F.HOLD_FRACTION, size: [W, 270], lostFor, picks });
const mounts = { 1: { pt: 2, presets: null }, 2: { pt: 2, presets: null }, 3: { pt: 0, presets: null } };
const LINK = { ok: true, hub: true, mounts };
// What the hub's page is handed, in order, [cam, 'take' | 'move' | 'slow' | 'stop' |
// 'let-go'], the same again left out; and the jogs themselves, with their preset
function rig({ take = () => true, send = () => true, giveUp = () => {} } = {}) {
  const sent = [], jogs = [], logs = [], gaveUp = [];
  const say = (cam, what) => { const l = sent[sent.length - 1]; if (!l || l[0] !== cam || l[1] !== what) sent.push([cam, what]); };
  const m = new D.Mover({ send: (cam, jog, pt) => { say(cam, kind(jog)); jogs.push([...jog, pt]); return send(); },
                          take: cam => { if (!take(cam)) return false; say(cam, 'take'); return true; },
                          letGo: cam => { say(cam, 'let-go'); return true; },
                          giveUp: (cam, why) => { gaveUp.push([cam, why]); giveUp(cam); }, log: t => logs.push(t) });
  const taken = () => sent.splice(0);                    // ... since it was last asked
  return { m, sent, jogs, logs, gaveUp, taken };
}
// rounds (or settles) from t on, 12 a second for `secs`
const rounds = (r, fs, link, blind, t, secs, what = 'round') => { for (let i = 0; i < secs * 12; i++) r.m[what](fs, link, blind, t + i / 12); };
const o = {};
// why the page cannot see well enough: the worst first
const sees = { hidden: false, kind: 'camera', live: true, slow: false };
o.blind = [{}, { slow: true }, { live: false }, { live: false, slow: true }, { kind: '' }, { kind: 'recording' },
           { kind: 'recording', live: false, slow: true }, { hidden: true, kind: 'recording' }].map(x => D.blindness({ ...sees, ...x }));
// each of those: the mount brought to rest and kept; nothing moved until it is
// over, then on with no new take; released meanwhile, given back once at rest,
// though no round comes
o.each = {};
for (const why of ['hidden', 'recording', 'picture', 'slow']) {
  const a = rig(), f1 = new Map([[1, fol('following')]]), got = [];
  a.m.arm(true, 0);
  rounds(a, f1, LINK, '', 0, 1); got.push(a.taken());
  a.m.settle(f1, LINK, why, 1.0); got.push(a.taken());
  rounds(a, f1, LINK, why, 1.05, 2); got.push(a.taken());
  rounds(a, f1, LINK, '', 4, 1); got.push(a.taken());
  f1.set(1, fol('idle')); a.m.settle(f1, LINK, why, 5); got.push(a.taken());
  rounds(a, f1, LINK, why, 5.05, 2, 'settle'); got.push(a.taken());
  o.each[why] = [got, a.logs.filter(l => /still|again/.test(l)), a.m.doing(1, 0.35)];
}
// released with the hub not connected: brought to rest, given back when it can be told, once
{
  const NOHUB = { ...LINK, hub: false };
  const a = rig(), f1 = new Map([[1, fol('following')]]);
  a.m.arm(true, 0); rounds(a, f1, LINK, '', 0, 1); a.taken();
  f1.set(1, fol('idle'));
  rounds(a, f1, NOHUB, '', 1, 2, 'settle'); rounds(a, f1, NOHUB, '', 3, 1);
  o.releasedNoHub = [a.taken()];
  a.m.settle(f1, LINK, '', 5); a.m.round(f1, LINK, '', 5.1);
  o.releasedNoHub.push(a.taken(), a.logs.filter(l => l.includes('let go')).length);
  // ... picked again before it came back: taken, and not given back under them
  const b = rig(), f2 = new Map([[1, fol('following')]]);
  b.m.arm(true, 0); b.m.round(f2, LINK, '', 0);
  f2.set(1, fol('idle')); b.m.settle(f2, NOHUB, '', 0.06); b.taken();
  f2.set(1, fol('following', 200, 0, [true, true], 0, 2)); b.m.round(f2, LINK, '', 5);
  o.releasedNoHub.push(b.taken());
}
// the preset: the mount's fastest, its own as soon as it has said, whatever its dial
{
  const a = rig(), f1 = new Map([[1, fol('following')]]);
  const at = (pt, presets = null) => ({ ok: true, hub: true, mounts: { 1: { pt, presets } } });
  a.m.arm(true, 0);
  a.m.round(f1, at(1), '', 0); a.m.round(f1, at(2, IN.bench), '', 0.1); a.m.round(f1, at(1, [[50, 40], [1, 1], [2, 2], [3, 3]]), '', 0.2);
  o.presets = [a.jogs, [[15, 15], [30, 15], [50, 40]].map(([v, acc]) => L.jogAt(L.axisSpeed(200, W, 20, 10, v, acc), v))];
}
// off: nothing, ever
let r = rig(), fs = new Map([[1, fol('following')], [2, fol('idle')]]);
r.m.round(fs, LINK, '', 0); r.m.settle(fs, LINK, '', 0.01); r.m.round(fs, LINK, '', 0.1);
o.off = r.taken();
// on: the following camera is taken and moves, the idle one is left alone, the silent mount too
r = rig(); r.m.arm(true, 0);
fs = new Map([[1, fol('following')], [2, fol('idle')], [3, fol('following')]]);
rounds(r, fs, LINK, '', 0, 1);
o.on = [r.taken(), r.jogs[0]];
// hidden, in view again: nothing before a round
rounds(r, fs, LINK, 'hidden', 1, 2); r.taken();
r.m.settle(fs, LINK, '', 3); o.backSettle = r.taken();
rounds(r, fs, LINK, '', 3.1, 1); o.back = r.taken();
// the hub not connected
rounds(r, fs, { ...LINK, hub: false }, '', 4.1, 2); o.noHub = r.taken();
rounds(r, fs, LINK, '', 6.1, 1); r.taken();
// the link gone: nothing at all, and no stop when it comes back; released then: let go
r.m.round(fs, { ...LINK, ok: false }, '', 7.15); r.m.settle(fs, { ...LINK, ok: false }, '', 7.2);
o.noLink = r.taken();
r.m.settle(fs, LINK, '', 7.25);
fs.set(1, fol('idle')); r.m.settle(fs, LINK, '', 7.3);
o.linkBack = r.taken();
// released between rounds: slowed down at once, given back only at rest
fs.set(1, fol('following', 200, 0, [true, true], 0, 2));
rounds(r, fs, LINK, '', 8, 1); r.taken();
fs.set(1, fol('idle', 0, 0, [false, false], 0, 2));
r.m.settle(fs, LINK, '', 9); o.release = [r.taken()];
rounds(r, fs, LINK, '', 9.05, 2); o.release.push(r.taken());
// off while one moves and one holds: a stop for the moving one only, at once, and both let go
fs = new Map([[1, fol('following', 200, 0, [true, true], 0, 3)], [2, fol('following', 1, 1, [false, false], 0, 1)]]);
rounds(r, fs, LINK, '', 12, 1); r.taken();
r.m.arm(false, 12.93); r.m.settle(fs, LINK, '', 12.93);
o.disarm = r.taken();
// on again: both taken; the holding camera's first round takes the head (a zero)
r.m.arm(true, 14); r.m.round(fs, LINK, '', 14);
o.rearm = r.taken();
// a camera whose window has gone: brought to rest, let go
const alone = new Map([[2, fs.get(2)]]);
r.m.round(alone, LINK, '', 14.08); o.gone = [r.taken()];
rounds(r, alone, LINK, '', 14.16, 1); o.gone.push(r.taken());
// ... and back, still following: taken again, with no new pick
r.m.round(fs, LINK, '', 15.5);
o.windowBack = r.taken();
// Move mounts off at the very moment its window has gone: stopped at once, by whichever comes first
o.goneOff = ['settle', 'round'].map(what => {
  const a = rig(), f1 = new Map([[1, fol('following')]]);
  a.m.arm(true, 0); rounds(a, f1, LINK, '', 0, 1); a.taken();
  a.m.round(new Map(), LINK, '', 1); a.m.arm(false, 1.05); a.m[what](new Map(), LINK, '', 1.05);
  return a.taken();
});
// a mount the hub has not heard any more: brought to rest, then nothing, and still held
fs = new Map([[1, fol('following', 200, 0, [true, true], 0, 4)]]);
rounds(r, fs, LINK, '', 20, 1); r.taken();
rounds(r, fs, { ok: true, hub: true, mounts: { 1: { pt: 0, presets: null } } }, '', 21, 2);
o.notHeard = r.taken();
// the link refusing a jog: forgotten, so no stop later; still given back
let refuse = true;
r = rig({ send: () => !refuse }); r.m.arm(true, 0);
fs = new Map([[1, fol('following')]]);
r.m.round(fs, LINK, '', 5);
refuse = false;
fs.set(1, fol('idle')); r.m.settle(fs, LINK, '', 5.05);
o.refused = r.taken();
// a take that cannot go: no jog, and asked again next round
let takeOk = false;
r = rig({ take: () => takeOk }); r.m.arm(true, 0);
fs = new Map([[1, fol('following')]]);
o.takeRefused = [];
for (const t of [7.0, 7.1]) { r.m.round(fs, LINK, '', t); o.takeRefused.push(r.taken()); }
takeOk = true; r.m.round(fs, LINK, '', 7.2); o.takeRefused.push(r.taken());
// let go by the hub: nothing more to it, a stop neither, until someone picks again
r = rig(); r.m.arm(true, 0);
fs = new Map([[1, fol('following')]]);
rounds(r, fs, LINK, '', 8, 1); r.taken();
r.m.released(1);
o.doingReleased = r.m.doing(1, 9);
r.m.settle(fs, LINK, 'hidden', 9.05);
rounds(r, fs, LINK, '', 9.1, 1); r.m.settle(fs, LINK, 'hidden', 10.1);
fs.set(1, fol('idle')); r.m.round(fs, LINK, '', 10.2); r.m.settle(fs, LINK, '', 10.3);
r.m.arm(false, 10.35); r.m.settle(fs, LINK, '', 10.35);
o.hubReleased = r.taken();
r.m.arm(true, 10.4); fs.set(1, fol('following', 200, 0, [true, true], 0, 2)); r.m.round(fs, LINK, '', 10.4);
o.repicked = r.taken();
// let go by the hub between a pick and its take: not taken
r = rig(); r.m.arm(true, 0);
fs = new Map([[1, fol('following')]]);
r.m.round(fs, { ...LINK, ok: false }, '', 8.5);      // picked; no link, so not taken yet
r.m.released(1);
r.m.round(fs, LINK, '', 8.6);
o.releasedBeforeTake = r.taken();
// lost, then given up: brought to rest, then let go
r = rig(); r.m.arm(true, 0);
fs = new Map([[1, fol('following')]]);
rounds(r, fs, LINK, '', 9, 1); r.taken();
for (let i = 0; i < 24; i++) { fs.set(1, fol('searching', 0, 0, [false, false], i / 12)); r.m.round(fs, LINK, '', 10 + i / 12); }
o.lost = [r.taken(), r.logs.slice(-1)];
fs.set(1, fol('lost', 0, 0, [false, false], 2)); r.m.round(fs, LINK, '', 12);
o.gaveUp = r.taken();
// the link found gone by a round, before any settle: forgotten there too, still given back
r = rig(); r.m.arm(true, 0);
fs = new Map([[1, fol('following', 200, 0, [true, true], 0, 2)]]);
r.m.round(fs, LINK, '', 6.0);
r.m.round(fs, { ...LINK, ok: false }, '', 6.05); r.taken();
fs.set(1, fol('idle')); r.m.settle(fs, LINK, '', 6.1);
o.roundForgets = r.taken();
// turned right round after somebody it never reaches: the page is told to give them up
r = rig({ giveUp: cam => fs.set(cam, fol('idle')) }); r.m.arm(true, 0);
fs = new Map([[1, fol('following')]]);
rounds(r, fs, LINK, '', 0, 60);
o.astray = [r.taken(), r.gaveUp];
// each camera's Speed: its lens's as the hub says it, the hand's kept, its own through everything
r = rig();
const say = m => { r.m.see(m); return [1, 2].map(c => Math.round(r.m.drive(c).follow.speed)); };
o.see = [say({ 1: { focal: 12, format: [3840, 2160, false] }, 2: { focal: null, format: null } })];
r.m.drive(1).follow.set(36); r.m.drive(2).follow.set(50);
o.see.push(say({ 1: { focal: 12, format: [3840, 2160, false] }, 2: { focal: null, format: null } }),
           say({ 1: { focal: 40, format: [1920, 1080, true] }, 2: { focal: null, format: null } }),
           say({ 2: { focal: 25, format: null } }), say({ 1: { focal: null, format: null }, 2: { focal: null, format: null } }));
// random states, links, views, times, switches and releases by the hub
r = rig(); r.m.arm(true, 0);
let seed = 7; const rnd = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;
const STATES = ['idle', 'following', 'following', 'searching', 'lost'];
const n = { moves: 0, slows: 0, takes: 0, letGos: 0, hubReleases: 0 }, bad = [];
const held = new Map(), mayTake = new Map(), seenPicks = new Map(), going = new Map();    // going: its last jog that moved it
const states = new Map([1, 2, 3, 4, 5].map(c => [c, fol('idle')]));
let now = 10;
for (let i = 0; i < 9000; i++) {
  now += 0.02 + 0.08 * rnd();
  for (const c of states.keys()) if (rnd() < 0.1)
    states.set(c, fol(STATES[Math.floor(rnd() * 5)], (rnd() - 0.5) * 600, (rnd() - 0.5) * 300,
                      [rnd() < 0.7, rnd() < 0.7], rnd() * 2, Math.floor(rnd() * 3)));
  const f2 = new Map([...states].filter(() => rnd() < 0.98));
  const link = { ok: rnd() < 0.97, hub: rnd() < 0.95, mounts: { 1: { pt: 2 }, 2: { pt: 3 }, 3: { pt: 1 }, 4: { pt: 4 }, 5: { pt: rnd() < 0.9 ? 2 : 0 } } };
  if (rnd() < 0.02) { const on = !r.m.armed; r.m.arm(on, now); if (on) for (const c of r.m.drives.keys()) mayTake.set(c, true); }
  if (rnd() < 0.02) { const c = 1 + Math.floor(rnd() * 5); r.m.released(c); held.set(c, false); mayTake.set(c, false); going.delete(c); n.hubReleases++; }
  const isRound = rnd() < 0.6, blind = rnd() < 0.95 ? '' : ['hidden', 'recording', 'picture', 'slow'][Math.floor(rnd() * 4)];
  const may = r.m.armed && link.ok && link.hub && !blind && isRound;
  if (!link.ok) going.clear();                            // it forgets what may be moving
  const all = [];
  r.m.send = (c, jog) => { all.push([c, kind(jog)]); return true; };
  r.m.take = c => { all.push([c, 'take']); return true; };
  r.m.letGo = c => { all.push([c, 'let-go']); return true; };
  if (isRound) for (const [c, f] of f2) if (f.picks !== seenPicks.get(c)) { seenPicks.set(c, f.picks); mayTake.set(c, true); }
  r.m[isRound ? 'round' : 'settle'](f2, link, blind, now);
  const no = (why, c) => bad.push([why, c, i]);
  for (const [c, what] of all) {
    const turning = going.has(c) && now - going.get(c) < D.STOP_WORTH_S;
    if (what === 'take') { if (!mayTake.get(c)) no('taken after the hub let it go, with no pick', c); held.set(c, true); n.takes++; continue; }
    if (!held.get(c)) no(what === 'let-go' ? 'let go, not held' : 'a jog for a camera not held', c);
    if (what === 'let-go') { if (turning) no('let go while it was turning', c); held.set(c, false); n.letGos++; continue; }
    if (what === 'move') { if (!may) no('moved, and it may not', c); n.moves++; }
    if (what === 'slow') { if (!r.m.armed) no('Move mounts off, and it was only slowed down', c); n.slows++; }
    if (what !== 'move' && !may && !turning) no('a stop for a mount that was not moving', c);
    if (what === 'stop') going.delete(c); else going.set(c, now);
  }
  if (!r.m.armed && link.ok) for (const [c, at] of going) if (now - at < D.STOP_WORTH_S) no('Move mounts off, and still turning', c);
}
o.fuzz = { ...n, bad: bad.slice(0, 5), nbad: bad.length };
console.log(JSON.stringify(o));
""", {"bench": BENCH})

assert out["blind"] == ["", "slow", "picture", "picture", "picture", "recording", "recording", "hidden"], out["blind"]
WORDS = {"hidden": "this page is hidden", "recording": "the picture is a recording",
         "picture": "no picture is arriving", "slow": "too few detection rounds a second to steer by"}
MOVED, REST = [[1, "take"], [1, "move"]], [[1, "slow"], [1, "stop"]]
for why, (got, logs, doing) in out["each"].items():
    assert got == [MOVED, REST[:1], REST, [[1, "move"]], REST[:1], REST + [[1, "let-go"]]], \
        f"{why}: brought to rest and kept, then on; released meanwhile, brought to rest and given back: {got}"
    assert logs == [f"Mounts still: {WORDS[why]}", "Mounts may move again", f"Mounts still: {WORDS[why]}"] and doing == "", (why, logs, doing)
stop, back, logged, again = out["releasedNoHub"]
assert stop == REST and back == [[1, "let-go"]] and logged == 1, \
    f"released with the hub not connected: the let-go goes when it can, once, or the camera stays held: {out['releasedNoHub']}"
assert again == MOVED, f"picked again before the hub was back: {again}"
jogs, want = out["presets"]
assert jogs == [[want[0], 0, 4], [want[1], 0, 4], [want[2], 0, 1]], \
    f"each jog worked out for the mount's fastest preset, and sent with it: {out['presets']}"
assert out["off"] == [], f"Move mounts off sends nothing: {out['off']}"
assert out["on"][0] == MOVED and out["on"][1][0] > 0, \
    f"only the following camera, on a mount the hub has heard, taken before it moves: {out['on']}"
assert out["backSettle"] == [], "in view again, nothing moves before a round"
assert out["back"] == [[1, "move"]], f"in view again: moving, with no new take: {out['back']}"
assert out["noHub"] == REST, out["noHub"]
assert out["noLink"] == [] and out["linkBack"] == [[1, "let-go"]], \
    f"no link: nothing, and no stop later; released then, given back: {out['noLink']}, {out['linkBack']}"
assert out["release"] == [REST[:1], REST + [[1, "let-go"]]], \
    f"a release slows its mount down at once, and gives it back when it stands: {out['release']}"
assert out["disarm"] == [[1, "stop"], [1, "let-go"], [2, "let-go"]], \
    f"switched off: the moving mount stopped at once, the other sent nothing, both given back: {out['disarm']}"
assert out["rearm"] == [[1, "take"], [1, "move"], [2, "take"], [2, "stop"]], \
    f"switched on: each following camera taken, its first round sent, a holding one's zero too: {out['rearm']}"
assert out["gone"] == [REST[:1], REST[1:] + [[1, "let-go"]]], \
    f"a camera with no window is brought to rest and given back: {out['gone']}"
assert out["goneOff"] == [REST + [[1, "let-go"]]] * 2, f"no window, and Move mounts off: {out['goneOff']}"
assert out["windowBack"] == MOVED, f"its window back, still following: taken again: {out['windowBack']}"
assert out["notHeard"] == REST, f"not heard by the hub: brought to rest, and still held: {out['notHeard']}"
assert out["refused"] == MOVED + [[1, "let-go"]], \
    f"a jog the link refused is forgotten: no stop later, the camera still given back: {out['refused']}"
assert out["takeRefused"] == [[], [], MOVED], f"a take that cannot go: no jog, and asked again: {out['takeRefused']}"
assert out["hubReleased"] == [], f"let go by the hub: nothing more to it, not a stop, not a let-go: {out['hubReleased']}"
assert out["doingReleased"] == "", f"let go by the hub, the page shows it doing nothing: {out['doingReleased']!r}"
assert out["repicked"] == MOVED, out["repicked"]
assert out["releasedBeforeTake"] == [], f"let go by the hub before its take: not taken: {out['releasedBeforeTake']}"
lost, words = out["lost"]
assert lost == REST and re.fullmatch(r"PTS 1: stopped — lost for \d\.\d\d s", words[0]), f"lost: {lost}, {words}"
assert out["gaveUp"] == [[1, "let-go"]], f"given up, standing: given back: {out['gaveUp']}"
assert out["roundForgets"] == [[1, "let-go"]], \
    f"a round that finds the link gone forgets the move: no stop for it later, still given back: {out['roundForgets']}"
sent, gave = out["astray"]
assert sent == MOVED + REST + [[1, "let-go"]] and len(gave) == 1 and gave[0][0] == 1 and "another camera’s window" in gave[0][1], \
    f"right round without meeting them: given up once, brought to rest, given back: {sent}, {gave}"
wide = 2 * law.half_view(12, (3840, 2160, False))
assert out["see"] == [[round(wide), 20], [36, 50], [round(36 / wide * 2 * law.half_view(40, (1920, 1080, True))), 50],
                      [out["see"][2][0], round(2 * law.half_view(25))], [20, 50]], \
    f"each camera's own Speed: its lens's, the hand kept through a zoom, by hand without one: {out['see']}"
fz = out["fuzz"]
assert fz["nbad"] == 0, f"{fz['nbad']} of 9000 rounds and settles: {fz['bad']}"
assert fz["moves"] > 800 and fz["slows"] > 200 and fz["takes"] > 50 and fz["letGos"] > 50 and fz["hubReleases"] > 100, fz
print("   off: nothing; on: only cameras following someone, on mounts the hub has heard,\n"
      "   each taken from the hub before its first jog; hidden, a recording, no picture,\n"
      "   too few rounds, the hub not connected, the mount not heard: brought to rest, and\n"
      "   the camera kept; released, given up, no window: brought to rest, then given\n"
      "   back; switched off: stopped at once; its window back, taken again; no link:\n"
      "   nothing, and no late stop; a take that cannot go, no jog; let go by the hub,\n"
      "   nothing at all until a pick; right round after somebody it never meets: given\n"
      f"   up; each camera's own Speed; {fz['moves']} moves, {fz['slows']} slowing downs, {fz['takes']} takes and\n"
      f"   {fz['letGos']} let-gos in 9000 random rounds and settles with {fz['hubReleases']} releases by the hub:\n"
      "   none let go while turning, none moved from a settle or unseen   OK")

print("\nALL CHECKS PASSED")
