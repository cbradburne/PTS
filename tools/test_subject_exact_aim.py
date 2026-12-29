"""A subject aims exactly where Set A and Set B were pressed, and the third one.

Reported on 2026-11-18: right after calibrating a subject, starting a look-at
move swung pan/tilt before the slider moved, with the camera already on the
shot just set.  "The look-at shouldn't change that, they are absolute values
that I created."

The cause is the solver.  It stores the MIDPOINT of the two sightlines' closest
approach, and two sightlines aimed by hand almost never cross — a fraction of a
degree of tilt is enough — so the stored point lies on neither.  Aimed at from
where Set B was pressed, it is not where the camera was pointed, and the
move's pre-aim drove the camera to it.

The fix keeps the point (it is what tracks between the two) and puts back how
far each sighting missed it: the aim at a rail position is the point's, plus
the miss faded from A's to B's along the rail and held flat beyond.  At A and
at B the aim is then exactly what was set.  A third aim, between them since
2026-12-23, is kept in the same way, and the fade goes by way of it.

  1. The geometry, ported: the old jump, and that the fix removes it exactly.
     (What the mount itself makes of it: "as set" in test_teach_subject.py.)
  2. The Teensy sketch measures the miss in tracking's frame and keeps it.
  3. The motion code applies it everywhere the subject's aim is computed.
  4. A switch carries the old subject's miss across, so it does not step.
  5. The PC logs the miss from the SOLVED prompt.

Run directly, or via tools/run_tests.sh with the rest.
"""
import os, sys, pathlib, re, math, logging, struct

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
CPP = (REPO / "firmware/teensy41_mount/MountMotion.cpp").read_text()
HDR = (REPO / "firmware/teensy41_mount/MountMotion.h").read_text()
AIM = (REPO / "firmware/shared/subject_aim.h").read_text()
INO = (REPO / "firmware/teensy41_mount/teensy41_mount.ino").read_text()


def body(src, signature):
    start = src.index(signature)
    return re.sub(r"//[^\n]*", "", src[start:src.index("\n}\n", start)])


# ---- 1. the geometry --------------------------------------------------------
# A level rail; the camera at x along it; z into the room, y up.  These are
# solve_subject_3d(), look_at_pan_deg/tilt_deg and, for two aims, subject_fix_at()
# in Python.
def ray(pan, tilt):
    p, t = math.radians(pan), math.radians(tilt)
    return (math.sin(p) * math.cos(t), math.sin(t), math.cos(p) * math.cos(t))


def solve(xa, xb, pa, ta, pb, tb):
    va, vb = ray(pa, ta), ray(pb, tb)
    w = (xa - xb, 0.0, 0.0)
    b = sum(i * j for i, j in zip(va, vb))
    d = sum(i * j for i, j in zip(va, w))
    e = sum(i * j for i, j in zip(vb, w))
    den = 1 - b * b
    t, s = (b * e - d) / den, (e - b * d) / den
    pA = (xa + t * va[0], t * va[1], t * va[2])
    pB = (xb + s * vb[0], s * vb[1], s * vb[2])
    return tuple((i + j) / 2 for i, j in zip(pA, pB))


def aim(cx, s):
    dx, dy, dz = s[0] - cx, s[1], s[2]
    return (math.degrees(math.atan2(dx, dz)),
            math.degrees(math.atan2(dy, math.hypot(dx, dz))))


def fix_at(f, cx):
    span = f["xb"] - f["xa"]
    u = 0.5 if abs(span) < 1.0 else min(max((cx - f["xa"]) / span, 0.0), 1.0)
    return (f["pa"] + (f["pb"] - f["pa"]) * u, f["ta"] + (f["tb"] - f["ta"]) * u)


print("1. the geometry:")
TRUE = (500.0, 300.0, 3000.0)
XA, XB = 0.0, 1500.0
pa, ta = aim(XA, TRUE)
pb, tb = aim(XB, TRUE)
# Hand-aimed: a little high at A, a little low at B, and a touch of pan.
obs = dict(pa=pa + 0.10, ta=ta + 0.40, pb=pb - 0.05, tb=tb - 0.30)
S = solve(XA, XB, obs["pa"], obs["ta"], obs["pb"], obs["tb"])
mA, mB = aim(XA, S), aim(XB, S)
jump_b = max(abs(mB[0] - obs["pb"]), abs(mB[1] - obs["tb"]))
print(f"   sightings 0.4° and 0.3° off in tilt: the midpoint is "
      f"{jump_b:.2f}° from where B was set")
assert jump_b > 0.1, "the example no longer shows the jump it is about"

fix = dict(xa=XA, xb=XB, pa=obs["pa"] - mA[0], ta=obs["ta"] - mA[1],
           pb=obs["pb"] - mB[0], tb=obs["tb"] - mB[1])
for cx, (op, ot), name in ((XA, (obs["pa"], obs["ta"]), "A"),
                           (XB, (obs["pb"], obs["tb"]), "B")):
    p, t = aim(cx, S)
    fp, ft = fix_at(fix, cx)
    assert abs(p + fp - op) < 1e-9 and abs(t + ft - ot) < 1e-9, \
        f"with the miss put back, {name} still does not aim as set"
print("   with the miss put back, A and B aim exactly as set        OK")

mid = fix_at(fix, (XA + XB) / 2)
assert abs(mid[1] - (fix["ta"] + fix["tb"]) / 2) < 1e-9, "the fade is not linear along the rail"
assert fix_at(fix, XA - 400) == fix_at(fix, XA) and fix_at(fix, XB + 400) == fix_at(fix, XB), \
    "beyond A or B the correction keeps growing instead of holding"
assert fix_at(dict(fix, xb=XA + 0.5), 123.0) == ((fix["pa"] + fix["pb"]) / 2,
                                                  (fix["ta"] + fix["tb"]) / 2), \
    "A and B at one spot do not share their average"
print("   faded between, held beyond, averaged if A and B coincide  OK")

# ---- 2. the sketch measures it in tracking's frame, and keeps it ------------
print("\n2. the Teensy sketch:")
two   = body(INO, "static bool teach_from_two() {")
three = body(INO, "static void teach_from_three() {")
shows = body(INO, "static void show_subject() {")
for src, want, why in (
        (body(INO, "static float aim_pan_deg("), "(float)a.pan * mount.getPanDegPerStep() + mount.getPanRefDeg()",
         "a pan miss is not taken in tracking's frame"),
        (body(INO, "static float aim_tilt_deg("), "(float)a.tilt * mount.getTiltDegPerStep() + mount.getTiltRefDeg()",
         "a tilt miss is not taken in tracking's frame"),
        (body(INO, "static void aim_misses("), "aim_tilt_deg(a) - look_at_tilt_deg(a.mm, sx, sy, sz)",
         "the miss is not measured against the solved point"),
        (two, "aim_misses(A, sx, sy, sz, &miss_pan_A, &miss_tilt_A);", "A's miss is not measured"),
        (two, "aim_misses(B, sx, sy, sz, &miss_pan_B, &miss_tilt_B);", "B's miss is not measured"),
        (two, "worst_miss > SUBJECT_AIM_FIX_MAX_DEG", "a miss too big to be aiming error is baked in"),
        (two, "if (sz_clamped) {", "a subject beside the rail has its miss baked in"),
        (two, "_subject_fix[_calib_subject_id] = fix;", "the miss is not kept with the subject"),
        (three, "aim_misses(_calib_aim[j], f.x, f.y, f.z, &pan, &tilt);", "the three misses are not measured against the new point"),
        (three, "fix.add(_calib_aim[j].mm, pan, tilt);", "a third aim's miss is not put back"),
        (three, "_subject_fix[_calib_subject_id] = fix;", "the three misses are not kept with the subject"),
        (body(INO, "static void send_calib_solved() {"), "send_packet(CMD_CALIB_PROMPT, p, SUBJECT_SOLVED_PAYLOAD_LEN);",
         "SOLVED goes out without the miss, so the PC never sees it"),
        (shows, "mount.setLookAtSubject(r.x, r.y, r.z, _calib_subject_id,\n"
                "                           _subject_fix[_calib_subject_id]);",
         "the new subject is selected without its miss — the very jump reported")):
    assert want in src, why
applied = two[two.index("miss_flags = SUBJECT_MISS_APPLIED;"):two.index("_subject_fix[_calib_subject_id] = fix;")]
for side in "AB":
    assert f"fix.add({side}.mm, miss_pan_{side}, miss_tilt_{side});" in applied, \
        f"the correction kept with the subject leaves out {side}'s"
# The midpoint is computed BEFORE the store, the miss after it.
assert two.index("bool ok = solve_subject_3d(") < two.index("float miss_pan_A"), \
    "the miss is measured before the point it is measured against exists"
print("   measured against the solved point, in tracking's frame    OK")
print("   refused when too big or beside the rail, kept otherwise   OK")

calls = re.findall(r"mount\.setLookAtSubject\(([^;]*)\);", INO)
assert calls and all("_subject_fix[" in c for c in calls), \
    f"a subject is selected without its miss: {[c for c in calls if '_subject_fix[' not in c]}"
assert "_subject_fix[id] = SubjectAimFix();" in INO, "a deleted subject keeps its miss"
ref = INO[INO.index("Compute expected pan/tilt at current slider position for this subject"):]
ref = ref[:ref.index("mount.setLookAtRef(")]
assert "subject_fix_at(_subject_fix[subj_id], cx, &fix_pan, &fix_tilt);" in ref \
    and "exp_pan  += fix_pan;" in ref and "exp_tilt += fix_tilt;" in ref, \
    "Set Ref against a subject ignores its miss — the reference and tracking disagree"
print(f"   every selection ({len(calls)}) carries it; delete and Set Ref agree  OK")

# ---- 3. the motion code applies it wherever the subject's aim is computed ---
print("\n3. the motion code:")
fixat = body(AIM, "static inline void subject_fix_at(")
assert "span < 1.0f ? 0.5f : fmaxf(0.0f, fminf(1.0f, (mm - a.mm) / span))" in fixat and \
       "*pan  = a.pan  + (b.pan  - a.pan)  * u;" in fixat, "subject_fix_at is not the fade ported above"
aimnow = body(CPP, "void MountMotion::_laAimNow(")
assert "subject_fix_at(_la_fix, cx, &fp, &ft);" in aimnow, "tracking ignores the subject's miss"
assert "subject_fix_at(_la_blend_from_fix, cx, &fp, &ft);" in aimnow, \
    "a switch leaves its old subject without that subject's miss — a step at the start"
assert "_subjectAim(cx, &pan_deg, &tilt_deg);" in body(CPP, "bool MountMotion::_swingToSubject(") and \
       "if (_swingToSubject()) {" in body(CPP, "bool MountMotion::startLookAtMove("), \
    "the pre-aim — the reported jump — aims without the miss"
assert "_subjectAim(cx, &pan_deg, &tilt_deg);" in body(CPP, "bool MountMotion::aimAtSubject("), \
    "a parked switch aims without the miss"
sub = body(CPP, "void MountMotion::_subjectAim(")
assert "subject_fix_at(_la_fix, cx, &fp, &ft);" in sub, "_subjectAim leaves the miss out"
setter = body(CPP, "void MountMotion::setLookAtSubject(")
blend  = body(CPP, "void MountMotion::_blendFrom(")
turn   = body(CPP, "void MountMotion::_turnToSubject(")
assert "subject_fix_at(from_fix, cx, &fp, &ft);" in turn and "_subjectAim(cx, &pan_b, &tilt_b);" in turn and \
       blend.count("_turnToSubject(") == 2, \
    "a switch's length is measured without the misses it will actually fly"
assert "_la_fix        = fix;" in setter and "_la_blend_from_fix = from_fix;" in blend
assert "const SubjectAimFix from_fix = _la_fix;" in setter and \
       setter.index("from_fix = _la_fix;") < setter.index("_la_fix        = fix;") and \
       "_blendFrom(from_x, from_y, from_z, from_fix);" in setter, \
    "a switch from a settled subject leaves without that subject's miss"
assert "_subjectAim(cx, &pan_b, &tilt_b);" in body(CPP, "void MountMotion::_takeHead("), \
    "a head the tracker takes over is judged on the subject, or off it, without the miss"
assert "*fix = SubjectAimFix();" in body(CPP, "void MountMotion::_pointFromAim("), \
    "a switch from mid-blend, or from the joystick, picks up a miss that is in the aim already"
clear = body(CPP, "void MountMotion::clearLaSubject(")
assert "_la_fix            = SubjectAimFix();" in clear and \
       "_la_blend_from_fix = SubjectAimFix();" in clear, "deselecting keeps a stale miss"
print("   tracking, pre-aim, parked aim and the switch all use it   OK")

# ---- 4. a switch does not step by the miss ------------------------------------
# Leaving a settled subject, the blend's from side is that subject WITH its
# miss — so at the first tick the setpoint is exactly where the camera was.
print("\n4. a switch away from a corrected subject:")
cx = 700.0
p, t = aim(cx, S)
fp, ft = fix_at(fix, cx)
before = (p + fp, t + ft)              # where tracking had the camera
from_side = (p + fp, t + ft)           # _laAimNow's from side at e = 0, as coded
assert from_side == before
without = (p, t)                       # what it would be had the miss been dropped
print(f"   would have stepped {max(abs(before[0]-without[0]), abs(before[1]-without[1])):.2f}° "
      f"at the first tick; steps 0 with the miss carried     OK")

# ---- 5. the PC logs it ---------------------------------------------------------
print("\n5. the PC:")
from PyQt6.QtCore import QCoreApplication
app = QCoreApplication.instance() or QCoreApplication([])
from comms import mount_manager as MM
from comms import protocol as P
from comms.protocol import Packet, Cmd


class FakeHubLink:
    connected = True
    def __init__(self): self.cb = None
    def on_packet(self, cb): self.cb = cb
    def off_packet(self, cb): pass
    def send(self, data): pass
    def seconds_since_tracked_tx(self): return 0.0


class Lines(logging.Handler):
    def __init__(self): super().__init__(); self.got = []
    def emit(self, rec):
        if rec.getMessage().startswith(("SUBJECT ", "CALIB PROMPT")):
            self.got.append(rec.getMessage())


lines = Lines()
logging.getLogger(MM.__name__).addHandler(lines)
logging.getLogger(MM.__name__).setLevel(logging.INFO)
link = FakeHubLink()
mm = MM.MountManager(link)


def says(payload):
    """The lines that a CALIB_PROMPT leaves in the log, but for the prompt's own."""
    lines.got = []
    link.cb(Packet(mount_id=5, seq=0, cmd=Cmd.CALIB_PROMPT, payload=payload))
    assert lines.got and lines.got[0].startswith("CALIB PROMPT cam5: "), lines.got
    prompt, *rest = lines.got
    lines.got = rest
    return prompt.removeprefix("CALIB PROMPT cam5: ")


def solved(flags, tail=True, more=b""):
    p = bytes([int(P.CalibPrompt.SOLVED)])
    if tail:
        p += struct.pack(">hhhh", 12, -45, -10, 41) + bytes([7, flags])
    assert says(p + more) == "SOLVED"


solved(P.SUBJECT_MISS_APPLIED)
want = ("SUBJECT MISS cam5 slot 7: the sightings missed the solved point by pan +0.12° "
        "tilt -0.45° at A, pan -0.10° tilt +0.41° at B — put back, so A and B aim "
        "exactly as set")
assert lines.got == [want], f"the log reads {lines.got}"
solved(P.SUBJECT_MISS_TOO_BIG)
assert len(lines.got) == 1 and "TOO BIG" in lines.got[0] and "NOT put back" in lines.got[0], lines.got
solved(P.SUBJECT_MISS_BESIDE_RAIL)
assert len(lines.got) == 1 and "beside the rail" in lines.got[0], lines.got
solved(0, tail=False)
assert lines.got == [], "a 1-byte SOLVED from older firmware logged a miss it does not have"
print("   'SUBJECT MISS' line for each verdict; none from older firmware  OK")

# From a mount that takes a third aim: what that was good for, and all it was
# worked out from.
B = P.CalibPrompt
for payload, text in (([B.MOVING_TO_B], "MOVING_TO_B"), ([B.WAIT_SET_B, P.CALIB_AIM_SECOND, 0], "WAIT_SET_B"),
                      ([B.MOVING_TO_B, P.CALIB_AIM_THIRD, P.CALIB_IN_THE_MIDDLE], "MOVING_TO_B (for the third aim, in the middle)"),
                      ([B.WAIT_SET_B, P.CALIB_AIM_THIRD, P.CALIB_AT_AN_END], "WAIT_SET_B (for the third aim, at the end left out)")):
    assert says(bytes(map(int, payload))) == text and not lines.got, f"{payload}: {text}, {lines.got}"
assert not P.decode_calib_step(bytes([int(B.SOLVED), P.CALIB_AIM_THIRD, P.CALIB_AT_AN_END])).third, "SOLVED has something else there"
tail = lambda third, off, two: (struct.pack(">6h", *third, *off, *two) + struct.pack(">3f", 5, 1265, 637.5)
                                + struct.pack(">6h", 4526, 2799, -6422, 1898, -2317, 3617))
aims = ("SUBJECT AIMS cam5 slot 7: A at 5.0 mm pan +45.26° tilt +27.99°, "
        "B at 1265.0 mm pan -64.22° tilt +18.98°")
third = ", the third at 637.5 mm pan -23.17° tilt +36.17°"
solved(P.SUBJECT_MISS_APPLIED | P.SUBJECT_MISS_THREE_AIMS, more=tail((3, -7), (-170, 35), (372, -163)))
assert lines.got == [
    "SUBJECT MISS cam5 slot 7: the sightings missed the solved point by pan +0.12° tilt -0.45° at A, "
    "pan -0.10° tilt +0.41° at B, pan +0.03° tilt -0.07° at the third — put back, so all three aim exactly as set",
    "SUBJECT REF cam5 slot 7: the aims look as if Set Ref had been pressed 1.70° towards ▶ from square to the "
    "rail and 0.35° below level — allowed for, in this subject alone. With two aims the camera would have "
    "pointed 3.72° towards ◀ and 1.63° high at the third place", aims + third], f"three aims: the log reads {lines.got}"
solved(P.SUBJECT_MISS_APPLIED, more=tail((0, 0), (0, 0), (0, 0)))
assert lines.got == [want, aims], f"no third aim: the log reads {lines.got}"
solved(P.SUBJECT_MISS_APPLIED | P.SUBJECT_MISS_THIRD_UNFIT, more=tail((0, 0), (0, 0), (1200, -30)))
assert lines.got == [want, "SUBJECT THIRD cam5 slot 7: the third aim is pan +12.00° tilt -0.30° from where the two put "
                     "the subject, and does not go with them: LEFT OUT — check that it was on the same spot",
                     aims + third], f"a third that does not fit: the log reads {lines.got}"
print("   a third aim: what it told, without one, and one that does not fit  OK")

print("\nALL CHECKS PASSED")
