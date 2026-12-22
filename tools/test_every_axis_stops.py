"""Whatever sets an axis turning, something stops it.

A stick and the look-at tracker turn a motor with no end of its own, so each
needs somebody who ends it: the stick let go, its packets stopping, the end of
the travel, the subject going.  On the code of before 2026-12-21, in simulation:

  one dead-man clock served all four axes, so with CV Track's packets for the
  head still coming, a slider whose own packets had stopped ran on: 183 mm in 5 s
  a zoom held during a recall or a slide was not stopped at its end
  a stick thrown over just short of the slider's end was judged by the way it was
  pushed, not the way the motor was still going: 17 mm past the end
  held against the end for a minute, the slider crept on past it
  with the subject dropped during a slide by hand, the head turned for ever
  a stick on an axis that was going faster than its preset braked it at that
  preset's own rate: the dial turned from 4 to 1, the slider ran on for 39 s and
  800 mm, the stick held against it or not
  over TeensyStep4, a stick thrown over to a slow push the other way never turned
  the motor round: the zoom crept on the old way at 4 degrees/s

And something set one turning that should not have: a subject stays selected
through a recall, any jog was then taken for a slide by hand, and a touch of the
zoom swung the head off the recalled shot, to the subject.

The scenes run on the mount's own motion code, over both step libraries, with and
without the pass of loop() that takes 45 ms.  How a move to a position ends is
tools/test_goto_replan.py's, and a limit find's tools/test_limit_find_run.py's.

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import math
import pathlib
import shutil
import tempfile

from mount_motion_rig import CXX, LIB_NAME, LIBS, build, build_both, old_motion, run_all

if not CXX:
    print("no C++ compiler — skipping the mount's motion code.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

MAIN = r'''
#include "rig.h"
static double GAP = 0;
static void num(const char *name, double a, double b = 0) { printf("{\"name\":\"%s\",\"a\":%.4f,\"b\":%.4f}\n", name, a, b); }
struct Mount : Rig {
    Mount(double lowMm = 0, double highMm = RAIL_MM, double startMm = 100, double startZoom = 1000) : Rig(lowMm, highMm, startMm, startZoom) { gap = GAP; }
    void stick(int pan, int tilt, int slider, int zoom, double s, int preset = 4) { run(s, [&] { m->jog(pan, tilt, slider, zoom, preset, preset); }); }
    // How long until the axes of `mask` stand, s at most, while somebody goes on sending.
    double stands(int mask, double s, const std::function<void()> &each = nullptr) {
        const double t0 = g_now;
        double next = g_now;
        while (g_now - t0 < s) {
            if (each && g_now >= next - 1e-9) { each(); next += 0.05; }
            pass();
            if (!(m->movingMask() & mask)) return g_now - t0;
        }
        return -1;
    }
    // A subject in front of the slider, and the head kept on it while a hand moves the slider.
    void track() {
        m->setLookAtMode(true); m->setLookAtRef(0, 0); m->setActivePtPreset(4);
        m->startLookAtMove(st(2, at(2)), st(2, at(2)), 4, 47); settle(5);
        m->jog(0, 0, 1000, 0, 4, 4); m->setLookAtSubject(1500, 200, 1500, 1); m->aimAtSubject(4);
        stick(0, 0, 1000, 0, 1.0);
        mark();
    }
};

int main(int, char **argv) {
    GAP = atof(argv[1]);

    // Packets that stop coming.
    { Mount r; r.stick(600, -600, 1000, 600, 2); num("quiet: all four", r.stands(15, 5)); r.run(1); r.show("quiet: all four, a second later"); }
    { Mount r; r.run(1, [&] { r.m->jogSliderZoom(1000, 0, 4); r.m->jogPanTilt(100, 0, 4); }); const double from = r.at(2);
      num("quiet: the slider", r.stands(4, 5, [&] { r.m->jogPanTilt(100, 0, 4); }), r.at(2) - from);
      r.run(1, [&] { r.m->jogPanTilt(100, 0, 4); }); r.show("  the head still followed"); }
    { Mount r; r.run(1, [&] { r.m->jogSliderZoom(400, 0, 4); r.m->jogPanTilt(500, 500, 4); });
      num("quiet: the tracker", r.stands(3, 5, [&] { r.m->jogSliderZoom(400, 0, 4); })); r.show("  the slider still jogged"); }
    { Mount r; r.recall(60, 0, 100, 1000, 4); r.run(1, [&] { r.m->jogSliderZoom(0, 500, 4); }); num("quiet: the zoom in a recall", r.stands(8, 5)); const double t = r.settle(20); r.show("  the recall", t); }
    { Mount r; r.m->setLookAtMode(true); r.slide(300, 4); r.run(1, [&] { r.m->jogSliderZoom(0, 500, 4); }); num("quiet: the zoom in a slide", r.stands(8, 5)); const double t = r.settle(20); r.show("  the slide", t); }

    // A stick whose preset is slower than the axis: the dial has been turned down, or
    // it takes over a recall.  Pushed on (1) or back (-1), on a rail without an end.
    for (int ax : {0, 2}) for (int p : {1, 2, 3}) for (int way : {1, -1}) for (int dial : {0, 1}) {
        Mount r(0, 3000, 200);
        auto push = [&](int v, int preset) { r.m->jog(ax == 0 ? v : 0, 0, ax == 2 ? v : 0, 0, preset, preset); };
        if (dial) r.run(2, [&] { push(1000, 4); }); else { r.recall(ax == 0 ? 170 : 0, 0, ax == 2 ? 2900 : 200, 1000, 4); r.run(2); }
        const double from = r.at(ax); r.mark(); r.run(3.3, [&] { push(way * 1000, p); });
        char n[60]; snprintf(n, sizeof n, "slower stick: axis %d preset %d way %d dial %d", ax, p, way, dial); num(n, r.now(ax) * UNIT[ax], r.hi[ax] - from); }

    // The dial turned up, the stick held as it was.
    for (int ax : {0, 2}) { Mount r(0, 3000, 200); auto push = [&](int preset) { r.m->jog(ax == 0 ? 1000 : 0, 0, ax == 2 ? 1000 : 0, 0, preset, preset); };
        r.run(2, [&] { push(1); }); const double slow = r.now(ax) * UNIT[ax]; r.run(2, [&] { push(4); }); num(ax ? "the dial turned up, the slider" : "the dial turned up, the pan", r.now(ax) * UNIT[ax], slow); }

    // From full speed, a slow push the other way.
    for (int ax : {0, 2, 3}) for (int p : {1, 4}) for (int slow : {30, 100}) {
        Mount r(0, 3000, 1500, 5000);
        auto push = [&](int v) { r.m->jog(ax == 0 ? v : 0, 0, ax == 2 ? v : 0, ax == 3 ? v : 0, p, p); };
        r.run(2, [&] { push(1000); }); const double had = r.now(ax); r.run(5, [&] { push(-slow); });
        const double from = r.at(ax); r.run(2, [&] { push(-slow); });
        char n[60]; snprintf(n, sizeof n, "thrown over to a slow push: axis %d preset %d stick %d", ax, p, slow); num(n, (r.at(ax) - from) / 2 / UNIT[ax], had); }

    // The end of the travel.
    { Mount r(5, 200, 150); r.stick(0, 0, 1000, 0, 60); r.show("held at the far end"); }
    { Mount r(5, 200, 50); r.stick(0, 0, -1000, 0, 60); r.show("held at the near end"); }
    { Mount r; r.m->setLimits(AXIS_ZOOM, 0, 2000); r.stick(0, 0, 0, 1000, 5); r.show("zoom held"); }
    { Mount r; r.m->setLimits(AXIS_ZOOM, 0, 2000); r.recall(90, 0, 100, 1000, 4); r.run(0.5); r.run(5, [&] { r.m->jog(0, 0, 0, 1000, 4, 4); }); r.show("zoom held in a recall"); }
    { Mount r; r.m->setLimits(AXIS_ZOOM, 0, 2000); r.m->setLookAtMode(true); r.slide(790, 4); r.run(0.5); r.run(5, [&] { r.m->jog(0, 0, 0, 1000, 4, 4); }); r.show("zoom held in a slide"); }
    for (double at : {7.0, 8.0, 15.0, 25.0, 40.0}) {
        Mount r(5, 795, 200); for (int k = 0; k < 200 && r.at(2) > at; k++) r.stick(0, 0, -1000, 0, 0.05); r.stick(0, 0, 1000, 0, 3);
        char n[40]; snprintf(n, sizeof n, "thrown over at %.0f", at); r.show(n); }
    { Mount r(11.9, 200, 1.9); r.stick(0, 0, -1000, 0, 2); r.show("outside, pushed further out"); r.stick(0, 0, 500, 0, 2); r.show("outside, pushed back in"); }
    { Mount r(5, 200, 150); num("flags: before", r.m->getStatus().flags & (FLAG_AT_MIN_LIMIT | FLAG_AT_MAX_LIMIT));
      r.stick(0, 0, 1000, 0, 4); r.stick(0, 0, 0, 0, 0.2); num("flags: at the far end, let go", r.m->getStatus().flags & FLAG_AT_MAX_LIMIT ? 1 : 0, r.m->getStatus().flags & FLAG_AT_MIN_LIMIT ? 1 : 0);
      r.stick(0, 0, -1000, 0, 1); num("flags: on the way back", r.m->getStatus().flags & (FLAG_AT_MIN_LIMIT | FLAG_AT_MAX_LIMIT));
      r.stick(0, 0, -1000, 0, 8); num("flags: at the near end", r.m->getStatus().flags & FLAG_AT_MAX_LIMIT ? 1 : 0, r.m->getStatus().flags & FLAG_AT_MIN_LIMIT ? 1 : 0); }

    // The subject goes.
    { Mount r; r.track(); num("tracking by hand", r.speed(0) * UNIT[0], r.speed(1) * UNIT[1]); r.m->clearLaSubject();
      r.run(20, [&] { r.m->jogSliderZoom(0, 0, 4); }); r.show("subject dropped in a slide by hand"); }
    { Mount r; r.track(); r.m->jog(0, 300, 0, 0, 4, 4); r.m->clearLaSubject();
      r.stick(0, 300, 0, 0, 1); r.show("  dropped by the tilt stick, held"); r.stick(0, 0, 0, 0, 10); r.show("  and let go"); }
    { Mount r; r.track(); r.stick(0, 0, 0, 0, 0.05); const double t = r.settle(20); r.show("the slider let go, tracking by hand", t); }
    // One stored, and so selected, while a stick turns the pan; and then the stick's packets stop.
    for (int ref : {0, 1}) { Mount r; r.m->setLookAtMode(true); if (ref) r.m->setLookAtRef(0, 0); r.stick(600, 0, 0, 0, 1); r.m->setLookAtSubject(400, 100, 1500, 1);
        const double t = r.settle(20); r.show(ref ? "a subject stored under a pan stick" : "a subject stored under a pan stick, no reference", t); }
    { Mount r; r.track(); const double t = r.settle(20); r.show("everybody goes quiet, tracking by hand", t); }
    auto lookAt = [](Mount &r) { r.m->setLookAtMode(true); r.m->setLookAtRef(0, 0); r.m->setLookAtSubject(400, 100, 1500, 1); r.slide(700, 4); };
    { Mount r; lookAt(r); const double t = r.settle(60); r.show("a look-at move to its end", t); }
    { Mount r; lookAt(r); r.run(9); r.mark(); r.m->stopLookAtMove(); const double t = r.settle(5); r.show("a look-at move ended half way", t); }
    { Mount r; lookAt(r); r.run(9); r.mark(); r.m->clearLaSubject(); r.run(2); r.show("a subject dropped in a look-at move"); const double t = r.settle(60); r.show("  and the slider goes on", t); }

    // At rest on a shot, with a subject elsewhere still selected.
    auto onShot = [&](Mount &r) { lookAt(r); r.settle(60); r.recall(-20, 5, 300, 2000, 4); r.settle(60); r.mark(); };
    auto nothing = [](Mount &r) { r.m->jog(0, 0, 0, 0, 2, 2); r.m->jogSliderZoom(0, 0, 4); r.m->jogPanTilt(0, 0, 4); };
    { Mount r; onShot(r); r.run(2, [&] { nothing(r); }); r.show("jogs of nothing on a shot"); }
    { Mount r; onShot(r); r.stick(0, 0, 0, 500, 2); r.show("the zoom on a shot"); r.stick(0, 0, 0, 0, 2); r.show("  and let go"); }
    { Mount r; onShot(r); r.rail(600, 4); r.run(4, [&] { nothing(r); }); r.show("jogs of nothing while the slider goes somewhere alone"); }
    { Mount r; onShot(r); r.recall(20, 0, 300, 2000, 4); int idle = 0; r.watch = [&] { idle += r.m->getState() == STATE_IDLE; };
      r.stick(0, 0, 0, 500, 8); r.show("the zoom held while a recall arrives", idle); }
    { Mount r; onShot(r); r.stick(0, 0, 500, 0, 2); r.stick(0, 0, 0, 0, 0.1); const double t = r.settle(30); r.show("a slide by hand from a shot", t); }

    // Stop, in everything there is.
    auto stopped = [](Mount &r, const char *name) {
        r.mark(); r.m->emergencyStop(); const bool at_once = !r.turning(); r.run(2, [&] { r.m->jogSliderZoom(0, 0, 4); r.m->jog(0, 0, 0, 0, 4, 4); });
        r.show(name, at_once); };
    { Mount r; r.recall(60, 20, 500, 5000, 4); r.run(2); stopped(r, "E-STOP in a recall"); }
    { Mount r; r.stick(600, 600, 600, 600, 2); stopped(r, "E-STOP in a jog"); }
    { Mount r; lookAt(r); r.run(9); stopped(r, "E-STOP in a look-at move"); }
    { Mount r; r.track(); stopped(r, "E-STOP tracking by hand"); }
    { Mount r; r.recall(60, 20, 500, 5000, 4); r.run(2); r.mark(); r.m->stopAll(); const double t = r.settle(5); r.show("stopAll() in a recall", t); }
    { Mount r; r.stick(600, 600, 600, 600, 2); r.mark(); r.m->stopAll(); const double t = r.settle(5); r.show("stopAll() in a jog", t); }
}
'''


def check(got, gap):
    late = 0.06 + gap                               # a pass of loop() or two, and the last packet's 50 ms

    def rest(name):
        d = got[name]
        assert not d["turning"] and d["state"] == 0, f"{name}: not at rest: {d}"
        return d

    # 500 ms after its last packet a stick's axis stands, whoever else is sending.
    for name in ("quiet: all four", "quiet: the slider", "quiet: the tracker", "quiet: the zoom in a recall", "quiet: the zoom in a slide"):
        t = got[name]["a"]
        assert 0.4 < t <= 0.5 + late, f"{name} packets stop coming: the axis stands after {t:.2f} s"
    rest("quiet: all four, a second later")
    assert got["quiet: the slider"]["b"] < 40 * (0.5 + late), f"the slider runs on for {got['quiet: the slider']['b']:.0f} mm"
    assert got["  the head still followed"]["turning"] == 1 and got["  the slider still jogged"]["turning"] == 4, \
        "one stick's packets stopping has stopped another's axis"
    d = rest("  the recall")
    assert abs(d["at"][0] - 60) < 5e-4, f"a zoom stick going quiet in a recall: the pan ends at {d['at'][0]}"
    d = rest("  the slide")
    assert abs(d["at"][2] - 300) < 7e-3, f"a zoom stick going quiet in a slide: the slider ends at {d['at'][2]}"

    # A stick has its axis down to its own preset within a second, and goes on from there at
    # that preset's rate.
    for axis, unit, speeds in ((0, "degrees", (1, 5, 10, 15)), (2, "mm", (1, 10, 20, 40))):
        had = speeds[3]
        for preset, v in enumerate(speeds[:3], 1):
            for way in (1, -1):
                for dial in (0, 1):
                    d = got[f"slower stick: axis {axis} preset {preset} way {way} dial {dial}"]
                    who = f"the {'dial turned from 4 to' if dial else 'stick taking over a recall at preset'} {preset}, pushed {'on' if way > 0 else 'back'}"
                    assert abs(d["a"] - way * v) < 0.06 * v + 0.1, f"{who}: after 3.3 s the axis is at {d['a']:.1f} {unit}/s, the stick's speed is {way * v}"
                    if way < 0:                     # down to v within a second, and to 0 at the preset's v/s
                        may = min(1, (had - v) / v) * (had + v) / 2 + v / 2
                        assert d["b"] < may + (0.06 + gap) * had, f"{who}: the axis runs on for {d['b']:.1f} {unit}, {may:.1f} would do"
                        assert d["b"] > 0.95 * may, f"{who}: the axis runs on for only {d['b']:.1f} {unit}: below {v} {unit}/s it still brakes harder than the preset"
        d = got[f"the dial turned up, the {'slider' if axis else 'pan'}"]
        assert abs(d["b"] - 1) < 0.1 and abs(d["a"] - had) < 0.02 * had, f"the dial turned up from 1 to 4 with the stick held: from {d['b']:.1f} {unit}/s to {d['a']:.1f}"

    for name, d in got.items():
        if name.startswith("thrown over to a slow push"):
            x = int(name.split()[-1]) / 1000        # TeensyStep4 goes no slower than 72 steps/s
            assert -max(d["b"] * (0.3 * x + 0.7 * x ** 3) * 1.1 + 1, 73) < d["a"] < 0, f"{name}: the motor goes at {d['a']:.0f} steps/s"

    # A stick stops 300 steps short of the end: 1.875 mm.  A pass of loop() late at most.
    mm, zoom = 40 * (0.003 + gap) + 0.01, 711 * (0.003 + gap) + 1
    far, near = got["held at the far end"], got["held at the near end"]
    assert 198.12 <= far["hi"][2] <= 198.13 + mm, f"held against the far end for a minute the slider gets to {far['hi'][2]} mm; the end is at 200"
    assert 6.87 >= near["lo"][2] >= 6.87 - mm, f"held against the near end for a minute the slider gets to {near['lo'][2]} mm; the end is at 5"
    for name in ("zoom held", "zoom held in a recall", "zoom held in a slide"):
        assert 1700 <= got[name]["hi"][3] <= 1700 + zoom, f"{name} in: it gets to {got[name]['hi'][3]:.0f}, its end is at 2000"
    for at in (7, 8, 15, 25, 40):
        d = got[f"thrown over at {at}"]
        assert d["lo"][2] >= 5, f"a stick thrown over {at} mm from 0, 5 mm short of which the travel ends: the slider gets to {d['lo'][2]}"
        assert d["at"][2] > 40, f"...and does not come back: {d}"
    d = got["outside, pushed further out"]
    assert d["lo"][2] == d["hi"][2], f"outside its travel, as homing leaves it, the slider can be driven further out: {d}"
    d = got["outside, pushed back in"]
    assert d["at"][2] > 15, f"the slider cannot be brought back in: {d}"
    assert got["flags: before"]["a"] == 0 and got["flags: on the way back"]["a"] == 0, "a limit flag is set away from the ends"
    assert (got["flags: at the far end, let go"]["a"], got["flags: at the far end, let go"]["b"]) == (1, 0), "the far end is not flagged"
    assert (got["flags: at the near end"]["a"], got["flags: at the near end"]["b"]) == (0, 1), "the near end is not flagged"

    # The tracker's axes, once there is nothing to track.
    d = got["tracking by hand"]
    assert abs(d["a"]) > 5, f"the scene does not have the head tracking: {d}"
    for name in ("subject dropped in a slide by hand", "  and let go", "the slider let go, tracking by hand", "everybody goes quiet, tracking by hand",
                 "a subject stored under a pan stick", "a subject stored under a pan stick, no reference",
                 "a look-at move to its end", "a look-at move ended half way", "  and the slider goes on"):
        rest(name)
    for name in ("the slider let go, tracking by hand", "everybody goes quiet, tracking by hand"):
        d = got[name]                               # the head finishes its swing to the subject, and rests there
        aim = math.degrees(math.atan2(1500 - d["at"][2], 1500))
        assert abs(d["at"][0] - aim) < 0.05, f"{name}: the head ends at {d['at'][0]:.2f} degrees, the subject is at {aim:.2f}"
    d = got["subject dropped in a slide by hand"]
    runs_on = got["tracking by hand"]["a"] ** 2 / (2 * 15)
    assert d["hi"][0] - d["lo"][0] < runs_on * 1.05 + 0.2 + 10 * gap, f"the head goes on turning without a subject, {runs_on:.1f} degrees would do: {d}"
    assert d["rate"][0] < 20 + 300 * gap, f"a subject dropped in the middle of the turn to it stops the head dead: {d}"
    d = got["  dropped by the tilt stick, held"]
    assert d["turning"] == 2 and d["hi"][0] - d["lo"][0] < runs_on * 1.05 + 0.2 + 10 * gap, f"the tilt is the stick's and the pan comes to rest: {d}"
    d = got["a look-at move ended half way"]
    assert d["took"] < 1.5 and d["hi"][2] - d["lo"][2] < 22 and not any(d["turned"]), f"a look-at move, ended: {d}"
    d = got["a subject dropped in a look-at move"]
    assert d["turning"] == 4 and d["hi"][0] - d["lo"][0] < 0.5, f"the subject dropped, the slider goes on and the head stands: {d}"
    for name in ("a look-at move to its end", "  and the slider goes on"):
        assert abs(got[name]["at"][2] - 700) < 7e-3, f"{name}: the slider ends at {got[name]['at'][2]}, not 700"

    # Only a stick or a command sets an axis going.
    for name in ("jogs of nothing on a shot", "  and let go"):
        rest(name)
    for name in ("jogs of nothing on a shot", "the zoom on a shot", "  and let go"):
        d = got[name]
        assert d["lo"][:3] == d["hi"][:3], f"{name}, a subject elsewhere selected: the head or the slider moves: {d}"
    assert got["the zoom on a shot"]["at"][3] > 2300, f"the zoom's stick does not zoom: {got['the zoom on a shot']}"
    d = got["jogs of nothing while the slider goes somewhere alone"]
    assert d["lo"][:2] == d["hi"][:2] and d["at"][2] > 420 and d["state"] == 0, f"a preset announced while the slider goes somewhere alone turns the head, or stops the slider: {d}"
    d = got["the zoom held while a recall arrives"]
    assert d["turning"] == 8 and abs(d["at"][0] - 20) < 7e-4 and d["hi"][0] <= 20.001, f"a recall arrives with the zoom held, and the head goes on: {d}"
    assert d["took"] == 0, "a recall arrives with the zoom held, and the mount says that it is idle"
    d = rest("a slide by hand from a shot")
    aim = math.degrees(math.atan2(400 - d["at"][2], 1500))
    assert abs(d["at"][0] - aim) < 0.05, f"a slide by hand no longer brings the head to the subject: it ends at {d['at'][0]:.2f}, the subject is at {aim:.2f}"

    # Stop is stop.
    for name in ("E-STOP in a recall", "E-STOP in a jog", "E-STOP in a look-at move", "E-STOP tracking by hand"):
        d = rest(name)
        assert d["took"] == 1, f"{name}: something still turns when it returns"
        # (A step counted when it was planned, and not made, is taken off again.)
        assert all(hi - lo <= step for hi, lo, step in zip(d["hi"], d["lo"], (7e-4, 7e-4, 9e-3, 1.5))), f"{name}: an axis moves after it: {d}"
    d = rest("stopAll() in a recall")
    assert 0.5 < d["took"] < 1.1 and not any(d["turned"]), f"stopAll() in a recall brings every axis to rest: {d}"
    assert d["hi"][0] - d["lo"][0] < 1.4, f"stopAll() in a recall: the pan, at 6 degrees/s, runs on for {d['hi'][0] - d['lo'][0]:.1f}: at its share of the preset's rate, not the preset's"
    assert rest("stopAll() in a jog")["took"] < 0.1, "stopAll() in a jog"


TMP = pathlib.Path(tempfile.mkdtemp(prefix="stops-"))
try:
    kinds = [(lib, gap) for lib in LIBS for gap in (0, 0.045)]
    exe = build_both(TMP, "stops", MAIN)
    old_tree = old_motion(TMP)
    jobs = [(exe[lib], gap) for lib, gap in kinds]
    if old_tree:
        jobs.append((build(TMP, "stops-old", MAIN, tree=old_tree), 0))
    answers = run_all(jobs)

    for (lib, gap), got in zip(kinds, answers):
        print(f"{LIB_NAME[lib]}, " + ("with 45 ms passes of loop():" if gap else "loop() every ms:"))
        check(got, gap)
        print("   packets that stop: half a second, each stick by itself        OK\n"
              "   a stick slower than its axis: down to its speed in a second   OK\n"
              "   the end of the travel: held, thrown over, in a recall         OK\n"
              "   the subject dropped, or the look-at move over: the head rests OK\n"
              "   a subject selected elsewhere: only a slide turns the head     OK\n"
              "   E-STOP and stopAll() in everything                            OK")

    print("\nthe code of before 2026-12-21:")
    if old_tree:
        old = answers[-1]
        assert old["quiet: the slider"]["a"] < 0 and old["quiet: the slider"]["b"] > 150, f"the slider no longer runs on: {old['quiet: the slider']}"
        assert old["zoom held in a recall"]["hi"][3] > 3000 and old["zoom held in a slide"]["hi"][3] > 3000, "a held zoom no longer passes its end"
        assert old["thrown over at 8"]["lo"][2] < 0, f"a stick thrown over no longer passes the end: {old['thrown over at 8']}"
        d = old["subject dropped in a slide by hand"]
        assert d["turning"] & 3 and d["hi"][0] - d["lo"][0] > 3, f"the head no longer goes on turning: {d}"
        shot = old["the zoom on a shot"]
        assert shot["at"][0] - shot["lo"][0] > 5, f"the zoom no longer swings the head off a shot: {shot}"
        slow = old["slower stick: axis 2 preset 1 way -1 dial 1"]
        assert slow["a"] > 35 and slow["b"] > 120, f"a slider at 40 mm/s no longer runs on against a stick at 1 mm/s: {slow}"
        print(f"   {old['quiet: the slider']['b']:.0f} mm on without packets, the zoom {old['zoom held in a recall']['hi'][3] - 2000:.0f} steps past its end, the\n"
              f"   slider {5 - old['thrown over at 8']['lo'][2]:.0f} mm past its own, the head {d['hi'][0] - d['lo'][0]:.0f} degrees on without a subject,\n"
              f"   {shot['at'][0] - shot['lo'][0]:.0f} degrees off its shot for a touch of the zoom, and the slider still at {slow['a']:.0f} mm/s\n"
              f"   3.3 s after a stick at 1 mm/s was pushed against it: these scenes show the faults   OK")
    else:
        print("   not in this copy's history: skipped")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
