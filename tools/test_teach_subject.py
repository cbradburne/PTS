"""Teaching a look-at subject, from the first aim to the camera staying on it.

"Each time the camera is in the middle of the slider the camera pan is too far to the
left and the target is on the right side of the image" (the bench mount, 2026-12-22).
Set Ref had been pressed 1.7 degrees off square to the rail.  Two aims, one from each
end, cannot show that, so the mount asks for a third one in the middle, and works the
reference's error out: shared/subject_aim.h.

This runs the mount's own program, setup() and loop(), on simulated motors.  The test
is the operator: it knows where the subject really is, squares the camera up a little
wrong, and points it exactly, or a little off, from wherever the slider stands.  Then
the camera follows the subject along the whole rail, and what counts is how far it is
off, really.

  three aims  the camera stays on it, where two aims are off by degrees: with the
              axes inverted, on a climbing rail, and with a first aim taken so far in
              that the third is worth more at the end it left out.  Wherever it was
              taught it points as it was set
  the ride    to the third place the camera stays with the subject; a Set on the way
              is not taken for an aim
  the arrows  that aim the camera while the slider is still on its way leave the slider
              alone ("if I press any of the pan tilt move controls, the slider stops
              moving", 2026-12-25).  Its own arrow has it.  And on a new subject the
              head does not swing over to the one chosen before
  no third    skipped, or left for something else, the subject is what the two made
              it, and every client hears that it is done
  a wrong one a third aim at something else is left out; one from where the second
              was taken is the second again
  held up     by a stick or an E-stop on the way, the aim is taken where the slider
              stands, and not from beside the first
  gone        a subject deleted meanwhile, from whatever client, is gone for good; so
              is everything when look-at is switched off
  the others  neither the reference nor any other subject changes with what a third
              aim finds out: they point where they did, to the step

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import math
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "pc_app"))
from mount_motion_rig import CXX, LIB_NAME, LIBS, build
from comms import protocol as P
from comms.mount_manager import describe_subject_solved
from comms.protocol import Axis, AxisGroup, CalibPrompt, Cmd, MountState, NackError

if not CXX:
    print("no C++ compiler — skipping the teaching of a subject.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

MAIN = r'''
// run <EEPROM's file>: what to do comes in on stdin, what the mount sends goes out on stdout.
#include "rig.h"
#include "program.h"
EEPROMClass EEPROM;
char  _heap_end[1];
char *__brkval = _heap_end - 400000;

// The head's angles are the real ones here, 0 square to the rail and level, wherever Set
// Ref was pressed; and x is along the rail, y up, z into the room.
struct Mount : Rig {
    double X[3] = {0, 0, 1000}, climb = 0, worst = 0, worstAt = 0; int sent_[256] = {}; bool looking = false;
    Mount() : Rig(0, 100, 0, 0) {
        m.release(); m.reset(&mount); program = ::loop;
        Serial6.sent = [this](HardwareSerial &, const uint8_t *d, size_t n) {
            sent_[d[6]]++;
            if (d[6] == CMD_STATUS || d[6] == CMD_HEALTH || d[6] == CMD_ACK || d[6] == CMD_CONFIG_REPORT) return;
            printf("%.3f ", g_now);
            for (size_t i = 0; i < n; i++) printf("%02x", d[i]);
            printf("\n");
        };
        setup();
        gap = 0.04;                             // what the longest pass of loop() takes on the bench, every 2 s
        watch = [this] { if (looking && (m->movingMask() & 4)) { const double o = off(); if (o > worst) { worst = o; worstAt = along(); } } };
    }
    double sign(int i) const { return (i == 0 && _cfg.pan_invert) || (i == 1 && _cfg.tilt_invert) || (i == 2 && _cfg.slider_invert) ? -1 : 1; }
    double along() const { return at(2) * sign(2); }
    // Where the head has to be for the subject to be in the middle of the picture.
    void wants(double *pan, double *tilt) const {
        const double c = along(), dx = X[0] - c * cos(climb), dy = X[1] - c * sin(climb);
        *pan = atan2(dx, X[2]) * 180 / M_PI; *tilt = atan2(dy, hypot(dx, X[2])) * 180 / M_PI;
    }
    double off() const {
        double p, t; wants(&p, &t);
        return hypot((at(0) * sign(0) - p) * cos(t * M_PI / 180), at(1) * sign(1) - t);
    }
    void head(double pan, double tilt) { put(0, pan * sign(0)); put(1, tilt * sign(1)); }
    void rx(const uint8_t *b, size_t n) { for (size_t i = 0; i < n; i++) Serial6.rx.push_back((char)b[i]); }
    void stick(int pan, int slider) {
        uint8_t p[8] = {(uint8_t)(pan >> 8), (uint8_t)pan, 0, 0, (uint8_t)(slider >> 8), (uint8_t)slider, 0, 0}, b[64];
        rx(b, build_packet(b, 1, 1, CMD_JOG, p, 8));
    }
    bool stands(double t) { const double end = g_now + t; do { pass(); if (!turning() && m->getState() == STATE_IDLE) return true; } while (g_now < end); return false; }
};

int main(int, char **v) {
    if (FILE *f = fopen(v[1], "rb")) { const size_t n = fread(EEPROM.bytes, 1, sizeof EEPROM.bytes, f); fclose(f); if (n != sizeof EEPROM.bytes) return 2; }
    Mount s; char op[16]; double a, b, c;
    while (scanf("%15s", op) == 1) {
        const std::string o = op;
        if (o == "send")   { static char hex[1024]; if (scanf("%1000s", hex) != 1) return 2; for (char *h = hex; h[0] && h[1]; h += 2) { int x; sscanf(h, "%2x", &x); Serial6.rx.push_back((char)x); } }
        if (o == "run")    { if (scanf("%lf", &a) != 1) return 2; s.run(a); }
        if (o == "until")  { int cmd; if (scanf("%d %lf", &cmd, &a) != 2) return 2; const int had = s.sent_[cmd]; const double end = g_now + a; while (g_now < end && s.sent_[cmd] == had) s.pass(); if (s.sent_[cmd] == had) printf("! none of %d in %.0f s\n", cmd, a); }
        if (o == "stands") { if (!s.stands(120)) printf("! still at it after 120 s\n"); }
        if (o == "true")   { if (scanf("%lf %lf %lf", &a, &b, &c) != 3) return 2; s.X[0] = a; s.X[1] = b; s.X[2] = c; s.climb = _cfg.slider_tilt_deg * M_PI / 180; }
        if (o == "head")   { if (scanf("%lf %lf", &a, &b) != 2) return 2; s.head(a, b); }
        if (o == "slider") { if (scanf("%lf", &a) != 1) return 2; s.put(2, a * s.sign(2)); }
        // The operator's aim: the stick takes the head, and leaves it on the subject, or that far off it.
        if (o == "aim")    { if (scanf("%lf %lf", &a, &b) != 2) return 2; s.stick(40, 0); s.run(0.1); s.stick(0, 0); if (!s.stands(20)) printf("! the stick does not let go\n"); double p, t; s.wants(&p, &t); s.head(p + a, t + b); }
        if (o == "push")   { if (scanf("%lf", &a) != 1) return 2; const double end = g_now + a; while (g_now < end) { s.stick(0, 500); s.run(0.05); } s.stick(0, 0); }
        if (o == "watch")  { s.looking = true; s.worst = 0; }
        if (o == "say")    { printf("@ %d %d %d %.4f %.4f %.4f %.4f %.4f %.1f %d\n", (int)s.m->getState(), s.m->movingMask(), s.m->getLaSubjectId(), s.along(), s.at(0) * s.sign(0), s.at(1) * s.sign(1), s.off(), s.worst, s.worstAt, _slot_occupied); }
    }
    if (FILE *f = fopen(v[1], "wb")) { fwrite(EEPROM.bytes, 1, sizeof EEPROM.bytes, f); fclose(f); }
    return 0;
}
'''

CAM, RAIL = 1, 1270.0                                       # mm between its limits, as on the bench
STEPS_MM = 160.0
SUBJ4, SUBJ5 = (458.0, 330.0, 426.0), (670.0, -214.0, 211.0)      # where the bench mount's two were
TMP = pathlib.Path(tempfile.mkdtemp(prefix="teach-"))


class Now:
    """The mount at one `say`.  turning: which motors do, 4 for the slider's."""
    def __init__(self, line):
        f = line.split()
        self.state, self.turning, self.subject = int(f[0]), int(f[1]), int(f[2])
        self.mm, self.pan, self.tilt, self.off, self.worst, self.worst_at = map(float, f[3:9])
        self.stored = int(f[9])


class Prompt:
    def __init__(self, payload):
        self.what, self.payload = P.decode_calib_prompt(payload), payload
        self.aim, self.at_end = (payload[1], payload[2]) if len(payload) == 3 else (None, None)

    def __repr__(self):
        return f"{self.what.name}{(self.aim, self.at_end) if self.aim else len(self.payload)}"


SAID = {Cmd.CALIB_PROMPT: Prompt, Cmd.SUBJECT_LIST: P.decode_subject_list, Cmd.NACK: P.decode_nack, Cmd.LOOK_AT_STATUS: P.decode_look_at_status}
BUSY = f"until {int(Cmd.CALIB_PROMPT)} 120"                 # until the next prompt
START = lambda slot=4: P.pkt_add_subject_start(CAM, slot, f"Subj {slot + 1}")
SET, SKIP = P.pkt_add_subject_set_b(CAM), P.pkt_add_subject_abort(CAM)
FLY = lambda way, slot=4: P.pkt_start_look_at_move(CAM, slot, way, 4)


class Mount:
    def __init__(self, exe, name, *, inverted=False, climb=0.0, off_square=1.7, off_level=0.4):
        self.exe, self.file = exe, TMP / f"{exe.parent.name}-{name}"
        # The slider's speeds are the bench mount's, and the fastest, 100 mm/s, is chosen.
        self.begin = [P.pkt_set_orientation(CAM, inverted, inverted, True, tilt_invert=inverted, look_at_mode=True, slider_tilt_deg=climb),
                      P.pkt_save_speeds(CAM, [(20, 40)] * 4, [(20, 10), (40, 20), (60, 40), (100, 40)], (100, 200)),
                      P.pkt_set_active_preset(CAM, AxisGroup.SLIDER_ZOOM, 4),
                      P.pkt_set_limits(CAM, Axis.SLIDER, *((-int(RAIL * STEPS_MM), 0) if inverted else (0, int(RAIL * STEPS_MM)))), "run 0.1",
                      f"head {off_square} {off_level}", P.pkt_set_ref(CAM, 0xFF), "run 0.1"]

    def do(self, *todo):
        """From switching it on, all of that: what it sent, in order, and a Now for every `say`."""
        lines = [f"send {w.hex()}" if isinstance(w, bytes) else w for w in (*self.begin, *todo)]
        r = subprocess.run([str(self.exe), str(self.file)], input="\n".join(lines), capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, f"{self.file.name}: its program fell over ({r.returncode}): {r.stderr[-300:]}"
        said = []
        for line in r.stdout.splitlines():
            assert not line.startswith("!"), f"{self.file.name}: {line[2:]}, after {said[-3:]}"
            if line.startswith("@"):
                said.append(Now(line[2:]))
                continue
            if line[:1].isdigit() and " fa" in line or " " in line and set(line.split()[-1]) <= set("0123456789abcdef"):
                pkt = P.parse_packet(bytes.fromhex(line.split()[-1]))
                if pkt.cmd in SAID:
                    said.append(SAID[pkt.cmd](pkt.payload))
        return said


def prompts(said):
    return [p for p in said if isinstance(p, Prompt)]


def nows(said):
    return [n for n in said if isinstance(n, Now)]


def subjects(said):
    """The last list of subjects it sent."""
    lists = [s for s in said if isinstance(s, list)]
    return lists[-1] if lists else None


MOVING, WAIT, SOLVED, ERROR = CalibPrompt.MOVING_TO_B, CalibPrompt.WAIT_SET_B, CalibPrompt.SOLVED, CalibPrompt.ERROR
TWO = P.SUBJECT_MISS_APPLIED
THREE = P.SUBJECT_MISS_APPLIED | P.SUBJECT_MISS_THREE_AIMS


def teach(subject, first=5.0, aims=((0, 0), (0, 0)), slot=4):
    """The first two aims: it is on its way to the third place."""
    return (f"true {subject[0]} {subject[1]} {subject[2]}", f"slider {first}", f"aim {aims[0][0]} {aims[0][1]}", START(slot), BUSY, BUSY,
            f"aim {aims[1][0]} {aims[1][1]}", SET, BUSY)


# Along the whole rail and back, and how far off it is, really.
FLIGHT = ("watch", FLY(0), "run 0.5", "stands", "say", FLY(1), "run 0.5", "stands", "say", FLY(0), "run 0.5", "stands", "say")


def check_three(exe, who):
    cases = [("Subj 4", dict(), SUBJ4, 5.0), ("Subj 5", dict(), SUBJ5, 5.0), ("inverted", dict(inverted=True), SUBJ5, 5.0),
             ("climbing", dict(climb=21.0), (300.0, 500.0, 500.0), 5.0), ("climbing, inverted", dict(inverted=True, climb=-12.0), (600.0, 100.0, 400.0), 5.0),
             ("from the other end", dict(), SUBJ4, RAIL - 5), ("well in", dict(), (200.0, 150.0, 350.0), 480.0)]

    def one(case):
        name, how, subject, first = case
        # On an inverted slider the logical rail is still 0 to RAIL, its home at the other end.
        at_end = name == "well in"
        m = lambda n: Mount(exe, f"three-{name}-{n}".replace(" ", "-").replace(",", ""), **how)
        two = nows(m(2).do(*teach(subject, first), SKIP, "stands", *FLIGHT))
        said = m(3).do(*teach(subject, first), "say", BUSY, "say", "aim 0 0", SET, "run 0.1", "say", *FLIGHT)
        told = f"{who}, {name}"
        steps = prompts(said)
        assert [(p.what, p.aim) for p in steps[:-1]] == [(MOVING, 2), (WAIT, 2), (MOVING, 3), (WAIT, 3)] and steps[-1].what == SOLVED, f"{told}: the steps are {steps}"
        assert [p.at_end for p in steps[2:4]] == [at_end] * 2, f"{told}: the third place is announced as {steps[2:4]}"
        solved = P.decode_subject_solved(steps[-1].payload)
        riding, there, done, *flight = nows(said)
        assert riding.state == MountState.LOOK_AT_MOVE and riding.subject == 4, f"{told}: to the third place it goes in state {riding.state}, on subject {riding.subject}"
        assert there.state == MountState.IDLE and not there.turning & 4, f"{told}: it asks for the aim before the slider stands: {vars(there)}"
        far = 0.0 if first > RAIL / 2 else RAIL
        place = (0.0 if first < RAIL / 2 else RAIL) if at_end else (first + far) / 2
        assert abs(there.mm - place) < 0.2, f"{told}: the third aim is asked for at {there.mm:.1f} mm, not {place:.1f}"
        assert solved.slot == 4 and solved.flags == THREE, f"{told}: solved with {solved}"
        assert abs(solved.square + 1.7) < 0.05 and abs(solved.level + 0.4) < 0.15, f"{told}: the reference is 1.7 and 0.4 off, and it says {solved.square:+.2f} and {solved.level:+.2f}"
        # And in the log's words: which way Set Ref was out, and the camera with two aims.
        climb = math.radians(how.get("climb", 0.0))
        dx, dy = subject[0] - there.mm * math.cos(climb), subject[1] - there.mm * math.sin(climb)
        out = there.pan - math.degrees(math.atan2(dx, subject[2])), there.tilt - math.degrees(math.atan2(dy, math.hypot(dx, subject[2])))
        words = re.search(r"pressed (\S+)° towards (.) from square to the rail and (\S+)° (\w+) level.*pointed (\S+)° towards (.) and (\S+)° (\w+) at", describe_subject_solved(CAM, solved)[1])
        ref, reflevel, pan, tilt = (float(words[i]) for i in (1, 3, 5, 7))
        assert words[2] == "▶" and abs(ref - 1.7) < 0.05 and words[4] == "above" and abs(reflevel - 0.4) < 0.15, f"{told}: Set Ref 1.7 towards ▶ and 0.4 up is told as {words[0]}"
        assert abs((pan if words[6] == "▶" else -pan) - out[0]) < 0.1 and abs((tilt if words[8] == "high" else -tilt) - out[1]) < 0.1, f"{told}: with two aims it points {out} beside it, and that is told as {words[0]}"
        got = subjects(said)[4]
        miss = math.dist((got.x_mm, got.y_mm, got.z_mm), subject)
        assert got.valid and miss < 4.0, f"{told}: the subject is {miss:.1f} mm from where it is stored: {got}"
        assert done.subject == 4 and done.stored & 16, f"{told}: it is not chosen: {vars(done)}"
        worst2, worst3 = max(n.worst for n in two[-3:]), max(n.worst for n in flight)
        told_off = math.hypot(solved.two[0] * math.cos(math.radians(there.tilt)), solved.two[1])
        assert abs(told_off - there.off) < 0.1, f"{told}: with two alone it is {there.off:.2f} off there, and it tells {told_off:.2f}, {solved.two}"
        assert worst3 < 0.1, f"{told}: with three aims the camera is up to {worst3:.2f} degrees off it"
        assert worst2 > 10 * worst3 and worst2 > 0.7, f"{told}: with two it is only {worst2:.2f} off, and this shows nothing"
        assert {round(n.mm) for n in flight} == {0, round(RAIL)}, f"{told}: it did not go the whole way: {[n.mm for n in flight]}"
        return f"{name} {worst2:.1f} -> {worst3:.2f}"

    with ThreadPoolExecutor(3) as pool:
        return "off it by, with two aims -> with three: " + ", ".join(pool.map(one, cases))


def check_as_set(exe, who):
    # A hand is not exact.  Wherever it was taught, the camera points as it was set.
    aims = ((0.25, -0.2), (-0.3, 0.15), (0.2, 0.3))
    third = lambda: ("say", f"aim {aims[2][0]} {aims[2][1]}", "say", SET, "run 0.1", "say")
    m = Mount(exe, "as-set")
    said = m.do(*teach(SUBJ4, aims=aims[:2]), BUSY, *third(), "watch", FLY(1), "run 0.2", "say", "stands",
                *(x for mm in (5.0, RAIL, 637.0) for x in (f"slider {mm}", "head 0 0", P.pkt_switch_subject(CAM, 4), "run 0.1", "stands", "say")))
    asked, set_, solved, off_we_go, *again = nows(said)
    assert solved.subject == 4 and (solved.pan, solved.tilt) == (set_.pan, set_.tilt), f"{who}: Set turned the head from {set_.pan, set_.tilt} to {solved.pan, solved.tilt}"
    assert off_we_go.state == MountState.LOOK_AT_MOVE and off_we_go.mm > asked.mm + 0.5, f"{who}: a look-at move from where it was set does not set off at once: {vars(off_we_go)}"
    for n, (pan, tilt) in zip(again, aims):
        want = [math.degrees(math.atan2(SUBJ4[0] - n.mm, SUBJ4[2])) + pan, math.degrees(math.atan2(SUBJ4[1], math.hypot(SUBJ4[0] - n.mm, SUBJ4[2]))) + tilt]
        assert abs(n.pan - want[0]) < 0.01 and abs(n.tilt - want[1]) < 0.01, f"{who}: taught at {n.mm:.0f} mm as {want}, it points to {n.pan:.3f}, {n.tilt:.3f}"
    report = P.decode_subject_solved(prompts(said)[-1].payload)
    assert [round(x) for x in report.mm] == [5, round(RAIL), 637] or abs(report.mm[2] - 637.5) < 1, f"{who}: taken at {report.mm}"
    return "taught a little off by hand, it points in all three places as it was set, and sets off from there without a swing"


def check_ride(exe, who):
    m = Mount(exe, "ride")
    # Set pressed on the way, which the hub display can: not an aim.
    said = m.do(*teach(SUBJ4)[:4], BUSY, "run 0.5", SET, "run 0.5", BUSY, "aim 0 0", SET, BUSY, "watch", "run 0.5", SET, "run 0.5", BUSY, "say", SKIP, "run 0.2")
    assert [p.what for p in prompts(said)] == [MOVING, WAIT, MOVING, WAIT, SOLVED], f"{who}: Set on the way there: {prompts(said)}"
    on_the_way = nows(said)[0].worst
    assert 0.5 < on_the_way < 4, f"{who}: on the way to the third place the camera is {on_the_way:.1f} degrees off the subject"
    # A stick on the head keeps it, and the slider goes on.
    said = m.do(*teach(SUBJ4), "run 0.5", P.pkt_jog(CAM, 300, 0, 0, 0), "run 0.3", P.pkt_jog(CAM, 0, 0, 0, 0), "run 0.5", "say", BUSY, "say", "aim 0 0", SET, "run 0.1")
    taken, there = nows(said)
    assert taken.subject == 255 and taken.turning and there.pan == taken.pan and abs(there.mm - 637.5) < 1, f"{who}: a stick on the way: {vars(taken)}, then {vars(there)}"
    assert P.decode_subject_solved(prompts(said)[-1].payload).flags == THREE, f"{who}: a stick on the way, and then: {prompts(said)[-1].payload.hex()}"
    # Two aims that do not go together: their miss is not put back, and a look-at move would
    # throw the head off the shot.  The slider goes alone.
    said = m.do(*teach(SUBJ4, aims=((0, 0), (0, 9))), "say", BUSY, "say")
    left, there = nows(said)
    assert left.subject == 4 and left.state != MountState.LOOK_AT_MOVE and (left.pan, left.tilt) == (there.pan, there.tilt) and abs(there.mm - 637.5) < 1, \
        f"{who}: after two aims that do not go together: {vars(left)}, then {vars(there)}"
    return f"on the way the camera is at most {on_the_way:.1f} degrees off, and Set does nothing; a stick keeps the head"


def check_arrows(exe, who):
    m = Mount(exe, "arrows")
    arrow = lambda pan=0, tilt=0, slider=0: P.pkt_move_rel(CAM, pan, tilt, slider, 0, 4)
    stick = tuple(x for _ in range(8) for x in (P.pkt_jog(CAM, 400, 0, 0, 0), "run 0.05")) + (P.pkt_jog(CAM, 0, 0, 0, 0),)
    deg = 360 / 768000                                      # of a step of the head
    # Two arrows on the way to the far end, the second before the first is there; and one,
    # with the stick after it, on the way to the third place.
    arrives = "stands", "run 0.1", "say"
    said = m.do(*teach(SUBJ4)[:4], "say", "run 2", arrow(pan=20000), "run 0.3", arrow(tilt=-10000), "run 0.2", "say", *arrives, "aim 0 0", SET, "run 1",
                arrow(pan=-4000), "run 0.3", *stick, "run 0.5", "say", *arrives, "aim 0 0", SET, "run 0.1", *FLIGHT)
    first, aimed, far, on, third, *flight = nows(said)
    assert abs(far.mm - RAIL) < 0.2, f"{who}: two arrows on the way to the far end, and the slider stands at {far.mm:.1f} mm"
    assert aimed.turning & 7 == 7 and [p.what for p in prompts(said)] == [MOVING, WAIT, MOVING, WAIT, SOLVED], f"{who}: aimed with the arrows, the steps are {prompts(said)}"
    turned = (far.pan - first.pan) / deg, (far.tilt - first.tilt) / deg
    assert abs(turned[0] - 20000) < 2 and abs(turned[1] + 10000) < 2, f"{who}: two arrows, of 20000 and -10000 steps, turn the head by {turned}"
    assert abs(third.mm - 637.5) < 1 and on.turning & 4 and on.subject == 255, f"{who}: an arrow and a stick on the way to the third place, and the slider stands at {third.mm:.1f} mm"
    got = subjects(said)[4]
    assert P.decode_subject_solved(prompts(said)[-1].payload).flags == THREE and math.dist((got.x_mm, got.y_mm, got.z_mm), SUBJ4) < 4, f"{who}: aimed with the arrows on the way, the subject is stored as {got}"
    assert max(n.worst for n in flight) < 0.1, f"{who}: aimed with the arrows on the way, it is {max(n.worst for n in flight):.2f} degrees off"
    # The slider's own arrow takes it, and the aim is asked for where it stands then.
    said = m.do(*teach(SUBJ4)[:4], "run 4", "say", arrow(slider=16000), *arrives)
    was, there = nows(said)
    assert [p.what for p in prompts(said)] == [MOVING, WAIT] and was.mm + 100 < there.mm < was.mm + 250 and not there.turning, f"{who}: its own arrow, of 100 mm, takes the slider from {was.mm:.0f} to {there.mm:.0f} mm: {prompts(said)}"
    # Another subject is still chosen when a new one is begun; and the zoom held for a second on the way.
    zoom = tuple(x for _ in range(20) for x in (P.pkt_jog(CAM, 0, 0, 0, 300), "run 0.05")) + (P.pkt_jog(CAM, 0, 0, 0, 0),)
    said = m.do(*teach(SUBJ5, slot=1), BUSY, "aim 0 0", SET, "run 0.2", "say", START(4), "run 1", "say", *zoom, "say", *arrives)
    chosen, begun, zoomed, there = nows(said)
    assert chosen.subject == 1 and begun.subject == 255, f"{who}: a new subject begun, and subject {begun.subject + 1} is still chosen"
    assert zoomed.turning & 4 and min(there.mm, RAIL - there.mm) < 0.2, f"{who}: the zoom held on the way, and the slider stands at {there.mm:.1f} mm"
    assert (there.pan, there.tilt) == (chosen.pan, chosen.tilt), f"{who}: with the zoom held on the way the head swings from {chosen.pan:.2f}, {chosen.tilt:.2f} to {there.pan:.2f}, {there.tilt:.2f}"
    states = [x for x in said if isinstance(x, P.LookAtStatusPayload)]
    assert states and states[-1].subject_id == 255, f"{who}: a new subject begun, and the clients still hear of subject {states and states[-1].subject_id}"
    return "aimed with the arrows on the way, the slider goes on to its place, and three aims are three aims"


def check_no_third(exe, who):
    m = Mount(exe, "no-third")
    other = ("true 700 100 900", "slider 1200", "aim 0 0", START(2), BUSY, BUSY, "aim 0 0", SET, BUSY, SKIP, "stands")
    two = subjects(m.do(*other, *teach(SUBJ4), SKIP, "run 0.1"))[4]
    way = {"skipped on the way": (SKIP,), "skipped there": (BUSY, SKIP), "a look-at move": (BUSY, FLY(1)), "one on the way": (FLY(1),),
           "a slide": (BUSY, P.pkt_start_slide(CAM, 0, 1)), "another subject": (BUSY, P.pkt_switch_subject(CAM, 2)),
           "a homing": (BUSY, P.pkt_find_home(CAM, Axis.SLIDER, 40, 25)), "a find": (P.pkt_find_limits(CAM, Axis.SLIDER, 40, 25),)}

    def one(item):
        name, then = item
        said = Mount(exe, f"no-third-{name}".replace(" ", "-")).do(*other, *teach(SUBJ4), "run 1", *then, "run 0.2", "say", SET, "run 0.2", "say")
        steps = prompts(said)[4:]
        want = [MOVING, WAIT, MOVING] + [WAIT] * (then[0] == BUSY) + [SOLVED]
        assert [p.what for p in steps] == want, f"{who}, {name}: the clients hear {steps}"
        solved = P.decode_subject_solved(steps[-1].payload)
        assert solved.flags == TWO and solved.slot == 4 and solved.mm[2] == 0 and solved.square == 0, f"{who}, {name}: {solved}"
        got = subjects(said)[4]
        assert got == two and nows(said)[-1].stored == 0b10100, f"{who}, {name}: the subject is {got}, and two aims alone made {two}"
        after = nows(said)[0]
        doing = {"a look-at move": (MountState.LOOK_AT_MOVE, 4), "one on the way": (MountState.LOOK_AT_MOVE, 4), "a slide": (MountState.LOOK_AT_MOVE, 255),
                 "another subject": (MountState.MOVING_TO_POS, 2), "a homing": (MountState.FINDING_LIMITS, 4), "a find": (MountState.FINDING_LIMITS, 4)}
        if name in doing:
            assert (after.state, after.subject) == doing[name], f"{who}, {name}: it does {vars(after)}"

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(one, way.items()))

    # Stopped at once, on the way there.
    said = m.do(*teach(SUBJ4), "run 1", SKIP, "stands", "say")
    assert nows(said)[0].mm > 700, f"{who}: skipped a second after setting off, the slider still goes to {nows(said)[0].mm:.0f}"
    # What does not end it: its own subject chosen again, and Set Ref.
    said = m.do(*teach(SUBJ4), "run 0.3", P.pkt_switch_subject(CAM, 4), BUSY, "head 1.2 0.1", P.pkt_set_ref(CAM, 0xFF), "run 0.1", P.pkt_switch_subject(CAM, 4), "run 0.1",
                "stands", "aim 0 0", SET, "run 0.1")
    solved = P.decode_subject_solved(prompts(said)[-1].payload)
    assert solved.flags == THREE and abs(solved.square + 1.2) < 0.05 and abs(solved.level + 0.1) < 0.15, f"{who}: with the reference set anew before the third aim: {solved}"
    # Another subject's teaching begun meanwhile, there or on the way: its own steps, and no word that the first is solved.
    for there in (True, False):
        said = m.do(*teach(SUBJ4), *(("run 0.5", "true 700 100 900", "aim 0 0") if there else ("run 3",)), START(2), "run 0.1", BUSY, "aim 0 0", SET, BUSY, BUSY, "aim 0 0", SET, "run 0.1", "say")
        assert [(p.what, p.aim) for p in prompts(said)[3 + there:]] == [(MOVING, 2), (WAIT, 2), (MOVING, 3), (WAIT, 3), (SOLVED, None)], f"{who}: a second teaching: {prompts(said)}"
        assert nows(said)[0].stored == 0b10100 and nows(said)[0].subject == 2 and subjects(said)[4] == two, f"{who}: a second teaching leaves {subjects(said)}"
    return "skipped, or left for a look-at move, a slide, another subject or a homing: the two aims' subject, and SOLVED for every client"


def check_wrong(exe, who):
    m = Mount(exe, "wrong")
    far = (635.0, 300.0, 1500.0)
    two = subjects(m.do(*teach(far), SKIP, "run 0.1"))[4]
    said = m.do(*teach(far), BUSY, "aim 12 0", SET, "run 0.1", "say")
    solved = P.decode_subject_solved(prompts(said)[-1].payload)
    assert solved.flags == TWO | P.SUBJECT_MISS_THIRD_UNFIT and abs(solved.mm[2] - 637.5) < 1 and abs(math.hypot(*solved.two) - 12) < 0.6, f"{who}: a third aim 12 degrees beside it: {solved}"
    assert subjects(said)[4] == two and nows(said)[0].subject == 4, f"{who}: a third aim 12 degrees beside it: {subjects(said)[4]}, and two made {two}"
    # Driven back to where the second was taken, and pointed better.
    m = Mount(exe, "again", off_square=0.0, off_level=0.0)
    said = m.do(*teach(far, aims=((0, 0), (0.8, 0.5))), BUSY, "slider 1240", "aim 0 0", SET, "run 0.1", "say", *FLIGHT)
    solved = P.decode_subject_solved(prompts(said)[-1].payload)
    assert solved.flags == TWO and abs(solved.mm[1] - 1240) < 1 and solved.mm[2] == 0, f"{who}: the second aim taken again: {solved}"
    worst = max(n.worst for n in nows(said)[1:])
    assert worst < 0.1, f"{who}: the second aim taken again, and it is {worst:.2f} degrees off"
    return "a third aim at something else is left out; one from where the second was taken is the second again"


def check_held_up(exe, who):
    m = Mount(exe, "held-up")
    begin = teach(SUBJ4)[:4]
    stop = P.pkt_e_stop(CAM)
    # An E-stop half-way to the far end; and a stick that stops it half-way to the third place.
    said = m.do(*begin, "run 8", stop, BUSY, "say", "aim 0 0", SET, BUSY, "run 2", "push 0.6", BUSY, "say", "aim 0 0", SET, "run 0.1", *FLIGHT)
    half, third, *flight = nows(said)
    steps, solved = prompts(said), P.decode_subject_solved(prompts(said)[-1].payload)
    assert 500 < half.mm < RAIL - 200, f"{who}: E-STOP on the way to the far end leaves it at {half.mm:.0f}"
    # What was left out is then the far end, and there the third is worth most.
    assert steps[2].at_end and solved.flags == THREE and abs(solved.mm[1] - half.mm) < 0.1 and abs(solved.mm[2] - third.mm) < 0.1, f"{who}: held up twice: {steps}, {solved}"
    assert max(n.worst for n in flight) < 0.1, f"{who}: held up twice, it is {max(n.worst for n in flight):.2f} degrees off"
    # Held up soon: the second aim would be from beside the first.  Exactly aimed and
    # squared up as here there is a subject in it all the same, but nobody aims that well.
    for off in ((1.7, 0.4), (0, 0)):
        said = Mount(exe, f"beside-{off[0]}", off_square=off[0], off_level=off[1]).do(*begin, "run 1.1", stop, BUSY, "say", "aim 0 0", SET, "run 0.1", "say")
        assert 20 < nows(said)[0].mm < 50 and prompts(said)[-1].what == ERROR and nows(said)[1].stored == 0, f"{who}: a second aim from beside the first: {prompts(said)}, {vars(nows(said)[1])}"
    # Neither the slider nor its count is to be had while it is homed.
    said = m.do(P.pkt_find_home(CAM, Axis.SLIDER, 40, 25), "run 0.5", START(), "run 0.1", stop, "run 0.5", SET, "run 0.1")
    assert [p.what for p in prompts(said)] == [ERROR], f"{who}: taught during a homing: {prompts(said)}"
    said = m.do(*begin, "run 0.5", P.pkt_find_home(CAM, Axis.SLIDER, 40, 25), "run 0.1", stop, "run 0.5", SET, "run 0.1", "say")
    assert [p.what for p in prompts(said)] == [MOVING, ERROR] and nows(said)[0].stored == 0, f"{who}: homed during a teaching: {prompts(said)}"
    # Switched on, and no Set Ref yet.
    m.begin = m.begin[:3]
    said = m.do("run 0.1", START(), "run 0.1")
    refused = [n for n in said if isinstance(n, P.NackPayload)]
    assert not prompts(said) and [n.error for n in refused] == [NackError.NO_REF], f"{who}: taught without a reference: {said}"
    return "stopped on the way, the aim is taken where the slider stands; not from beside the first, and not in a homing"


def check_others(exe, who):
    m = Mount(exe, "others")
    look = tuple(x for slot in (1, 2) for mm in (5.0, 637.0, RAIL) for x in (f"slider {mm}", "head 0 0", P.pkt_switch_subject(CAM, slot), "run 0.1", "stands", "say"))
    # One taught with three aims and one with two, before a third is taught, with a hand less sure.
    said = m.do(*teach((700.0, 100.0, 900.0), slot=1), BUSY, "aim 0 0", SET, "stands", *teach((300.0, -50.0, 600.0), slot=2), SKIP, "stands", *look,
                *teach(SUBJ4, aims=((0.5, 0.3), (-0.4, 0.5))), BUSY, "aim 0.6 -0.5", SET, "stands", *look)
    aims, lists = [(n.mm, n.pan, n.tilt) for n in nows(said)], [x for x in said if isinstance(x, list)]
    before, after = next(x for x in lists if x[2].valid), lists[-1]
    assert after[4].valid and P.decode_subject_solved(prompts(said)[-1].payload).flags == THREE, f"{who}: the third subject is not taught: {prompts(said)[-1]}"
    assert before[1:3] == after[1:3], f"{who}: another subject's point moves: {before[1:3]} to {after[1:3]}"
    assert aims[:6] == aims[6:], f"{who}: another subject's aim moves: {aims[:6]} to {aims[6:]}"
    return "they point where they did, to the step"


def check_gone(exe, who):
    m = Mount(exe, "gone")
    clear, off = P.pkt_clear_pos(CAM, 4), P.pkt_set_orientation(CAM, False, False, True, look_at_mode=False)
    for name, then in {"deleted": P.pkt_delete_subject(CAM, 4), "cleared from another client": clear, "look-at off": off}.items():
        said = m.do(*teach(SUBJ4), BUSY, then, "run 0.2", "say", SET, P.pkt_get_subjects(CAM), "run 0.2", "say")
        steps = prompts(said)
        assert (steps[-1].what, steps[-1].aim) == (ERROR, 3) and len(steps) == 5, f"{who}, {name}: the clients hear {steps}"
        for n in nows(said):
            assert n.stored == 0 and n.subject == 255, f"{who}, {name}: it still has it: {vars(n)}"
        assert not any(s.valid for s in subjects(said)), f"{who}, {name}: the list still has it: {subjects(said)}"
    # Another one deleted: that is no reason to stop.
    said = m.do(*teach((700.0, 100.0, 900.0), slot=1), SKIP, "stands", *teach(SUBJ4), BUSY, P.pkt_delete_subject(CAM, 1), "run 0.2", "aim 0 0", SET, "run 0.1", "say")
    assert prompts(said)[-1].what == SOLVED and P.decode_subject_solved(prompts(said)[-1].payload).flags == THREE, f"{who}: another subject deleted before the third aim: {prompts(said)[-2:]}"
    assert [i for i, s in enumerate(subjects(said)) if s.valid] == [4], f"{who}: another subject deleted before the third aim: {subjects(said)}"
    # And with nothing being taught: no word about teaching.
    said = m.do(*teach(SUBJ4), SKIP, "stands", clear, "run 0.2", FLY(1), "run 0.3", "say")
    assert prompts(said)[-1].what == SOLVED and nows(said)[0].state == MountState.IDLE, f"{who}: cleared, and it can still be followed: {vars(nows(said)[0])}"
    # A position recalled where a subject is stored: there is none there.
    said = m.do(*teach(SUBJ4), SKIP, "stands", "say", P.pkt_goto_slot(CAM, 4, 2), "run 1", "say")
    was, is_ = nows(said)
    assert (is_.mm, is_.pan, is_.tilt, is_.state) == (was.mm, was.pan, was.tilt, MountState.IDLE), f"{who}: a subject's slot recalled as a position: {vars(is_)}"
    return "deleted meanwhile from any client, or look-at switched off: gone, and the clients stop asking"


CHECKS = [("three aims", check_three), ("as set", check_as_set), ("the ride", check_ride), ("the arrows", check_arrows), ("no third", check_no_third),
          ("a wrong one", check_wrong), ("held up", check_held_up), ("gone", check_gone), ("the others", check_others)]
if __name__ == "__main__":
    only = [n for n, _ in CHECKS if not sys.argv[1:] or n in sys.argv[1:]]
    try:
        with ThreadPoolExecutor(2) as pool:
            exe = dict(zip(LIBS, pool.map(lambda lib: build(TMP, "teach", MAIN, "-I", str(TMP / f"core-{lib}"), lib=lib), LIBS)))
        with ThreadPoolExecutor(4) as pool:
            jobs = [(lib, name, pool.submit(check, exe[lib], LIB_NAME[lib])) for lib in LIBS for name, check in CHECKS if name in only]
            for lib, name, job in jobs:
                print(f"{LIB_NAME[lib]}, {name:<11}: {job.result()}")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print("\nALL CHECKS PASSED")
