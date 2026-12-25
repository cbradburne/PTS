"""A move to a position lands where it should, whatever the mount was doing.

A recall was planned as if every axis stood still, and steered by a loop that
slowed an axis in proportion to what was left to go.  Pressed on a mount that was
moving, it went wrong in every way there is.  Seen in simulation on 2026-12-22, on
the code that all five mounts ran:

  a slider caught at 40 mm/s by a recall to 30 mm behind it ran 107 mm further
  before it turned;
  a second recall whose new target was near where the slider or the tilt was could
  crawl for minutes or never arrive, the mount MOVING for ever;
  so could one from rest, with a few steps of tilt beside a long pan;
  a nudge of one axis stopped the others dead from full speed;
  and from rest a pan of 10 degrees at preset 4 took 4.2 s, the last of it a
  crawl, where 1.6 s will do.

Before that, in August, a second recall kept the braking distance of the first and
overshot; that is what this file was written for.

Now shared/move_plan.h plans each axis from where it is and how fast it goes, and
the step library lands it from its interrupt (tools/test_move_plan.py and
tools/test_glide.py test those two by themselves).  This plays the scenes on the
mount's own MountMotion.cpp, over both step libraries, also with the pass of
loop() that takes 45 ms every 2 s; and then some of them on the code of before,
which must show the faults.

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
struct Mount : Rig {
    Mount(double lowMm = 0, double highMm = RAIL_MM, double startMm = 100, double startZoom = 1000) : Rig(lowMm, highMm, startMm, startZoom) { gap = GAP; }
    void stick(int pan, int tilt, int slider, int zoom, double s, int preset = 4) { run(s, [&] { m->jog(pan, tilt, slider, zoom, preset, preset); }); }
};
static void num(const char *name, double a, double b = 0) { printf("{\"name\":\"%s\",\"a\":%.4f,\"b\":%.4f}\n", name, a, b); }

int main(int, char **argv) {
    GAP = atof(argv[1]);

    // From rest.
    struct { const char *name; double pan, tilt, mm, zoom; int preset; } rest[] = {
        {"pan 60", 60, 0, 100, 1000, 4}, {"pan 10", 10, 0, 100, 1000, 4}, {"pan 3", 3, 0, 100, 1000, 4}, {"pan 1", 1, 0, 100, 1000, 4},
        {"pan 2 at preset 2", 2, 0, 100, 1000, 2}, {"slider 400", 0, 0, 500, 1000, 4}, {"slider 20", 0, 0, 120, 1000, 4}, {"slider 5", 0, 0, 105, 1000, 4},
        {"zoom 300", 0, 0, 100, 1300, 4}, {"all four", 30, 10, 300, 3000, 4}};
    for (auto &c : rest) { Mount r; r.recall(c.pan, c.tilt, c.mm, c.zoom, c.preset); const double t = r.settle(60); r.show(c.name, t); }
    {   // All four land together, and pan and tilt draw a straight line.
        Mount r; r.recall(40, 15, 300, 3000, 4);
        double landed[4] = {}, bent = 0;
        while (g_now - r.since < 20 && (r.turning() || g_now - r.since < 0.1)) {
            r.pass();
            for (int i = 0; i < 4; i++) if (r.turning(i)) landed[i] = g_now - r.since;
            bent = std::max(bent, std::fabs(r.at(0) / 40 - r.at(1) / 15));
        }
        num("together", *std::max_element(landed, landed + 4) - *std::min_element(landed, landed + 4), bent);
    }

    // On a slider that is on its way at 40 mm/s.
    auto sliding = [](Mount &r, double s) { r.m->setLookAtMode(true); r.slide(790, 4); r.run(s); r.mark(); return r.at(2); };
    { Mount r; sliding(r, 10); r.recall(60, 0, 560, 1000, 4); const double t = r.settle(60); r.show("ahead", t); }
    { Mount r; const double from = sliding(r, 10); r.recall(60, 0, from - 30, 1000, 4); const double t = r.settle(60); num("behind from", from); r.show("behind", t); }
    { Mount r; const double from = sliding(r, 8); r.recall(60, 0, from + 40, 1000, 4); const double t = r.settle(60); num("40 ahead from", from); r.show("40 ahead", t); }
    { Mount r; const double from = sliding(r, 8); r.recall(60, 0, from + 11, 1000, 4); const double t = r.settle(60); num("11 ahead from", from); r.show("11 ahead", t); }
    { Mount r; const double from = sliding(r, 8); r.recall(60, 0, from + 5, 1000, 4); const double t = r.settle(60); num("5 ahead from", from); r.show("5 ahead", t); }
    { Mount r(5, 795, 300); sliding(r, 10.5); r.recall(60, 0, 790, 1000, 4); const double t = r.settle(60); r.show("near the end", t); }
    { Mount r; r.stick(0, 0, 1000, 0, 5); const double from = r.at(2); r.recall(60, 0, from + 40, 1000, 4); const double t = r.settle(60); num("from a stick from", from); r.show("from a stick", t); }
    // Given up while the pan is braking hard for a target just ahead: 5 degrees, where it takes 7.5 to stop at the preset's rate.
    { Mount r; r.recall(90, 0, 100, 1000, 4); r.run(3); const double from = r.at(0); r.recall(from + 5, 0, 100, 1000, 4); r.run(0.1); r.stick(0, 300, 0, 0, 3); num("given up from", from); r.show("given up"); }

    // A second recall, one axis's new target about where that axis is.
    { int never = 0; double slowest = 0;
      for (double off : {-20.0, -5.0, -1.0, 0.0, 1.0, 3.0, 8.0, 15.0, 25.0}) for (double when : {1.0, 3.0, 6.0}) {
          Mount r; r.recall(40, 10, 500, 1500, 4); r.run(when); r.recall(-60, 10, r.at(2) + off, 1000, 4); const double t = r.settle(30); if (t < 0) never++; slowest = std::max(slowest, t); }
      num("second, slider near", never, slowest); }
    { int never = 0; double slowest = 0;
      for (double off : {-2.0, -0.5, -0.05, 0.0, 0.05, 0.3, 1.0, 3.0}) for (double when : {0.5, 1.5, 3.0}) {
          Mount r; r.recall(60, 20, 100, 1000, 4); r.run(when); r.recall(-60, r.at(1) + off, 100, 1000, 4); const double t = r.settle(30); if (t < 0) never++; slowest = std::max(slowest, t); }
      num("second, tilt near", never, slowest); }
    { int never = 0; double slowest = 0;                               // and from rest: a few steps of tilt
      for (int st : {1, 2, 5, 11, 12, 14, 18, 25, 40}) for (double pan : {30.0, 90.0}) {
          Mount r; r.recall(pan, st * UNIT[1], 100, 1000, 4); const double t = r.settle(30); if (t < 0 || r.m->getPosition(AXIS_TILT) != st) never++; slowest = std::max(slowest, t); }
      num("a hair of tilt", never, slowest); }

    // A second recall at another preset, and the same one again.
    { Mount r; r.recall(60, 0, 100, 1000, 4); r.run(2); const double from = r.at(0); r.recall(from + 10, 0, 100, 1000, 1); const double t = r.settle(60); num("slower from", from); r.show("slower", t); }
    { Mount r; r.recall(20, 0, 100, 1000, 1); r.run(3); r.recall(60, 0, 100, 1000, 4); const double t = r.settle(60); r.show("faster", t); }
    { Mount r; r.put(0, 60); r.recall(-60, 0, 100, 1000, 4); r.run(3); r.recall(-60, 0, 100, 1000, 4); double least = 1e9; for (int k = 0; k < 30; k++) { r.run(0.02); least = std::min(least, -r.speed(0) * UNIT[0]); } num("the same again", least); }

    // The slider alone: the PC app's recall while CV Track has the head, and the arrows.
    { Mount r; r.rail(700, 4); r.run(6); const double from = r.at(2); r.rail(from + 5, 4); int stands = 0;
      r.watch = [&] { stands += !r.turning(2) && std::fabs(r.at(2) - from - 5) > 0.01; }; r.run(8); num("rail 5 ahead from", from, stands); r.show("rail 5 ahead"); }
    { Mount r; r.stick(0, 0, 1000, 0, 5); const double from = r.at(2); r.rail(from + 50, 4); r.run(8); num("rail from a stick from", from); r.show("rail from a stick"); }
    { Mount r(5, 795, 300); r.rail(795, 4); r.run(11); const double from = r.at(2); r.rail(5, 4); r.run(25); num("rail reversed from", from); r.show("rail reversed"); }

    // Nudges.  A recall is given up: what they are not about comes to rest, and stays.  A
    // slide goes on (test_arrows_own_axis.py).
    { Mount r; const double from = sliding(r, 8); r.nudge(5, 0, 0, 0, 4); const double t = r.settle(60); num("pan nudge on a slide from", from); r.show("pan nudge on a slide", t); }
    { Mount r; r.recall(90, 0, 100, 1000, 4); r.run(3); const double from = r.at(0); r.nudge(0, 2, 0, 0, 4); const double t = r.settle(60); num("tilt nudge on a recall from", from); r.show("tilt nudge on a recall", t); }
    { Mount r; const double from = sliding(r, 8); r.nudge(0, 0, 5, 0, 4); const double t = r.settle(60); num("slider nudge on a slide from", from); r.show("slider nudge on a slide", t); }
    { Mount r; r.nudge(5, -3, 20, 100, 4); const double t = r.settle(60); r.show("nudge from rest", t); }
    { Mount r; r.m->setOrientation(true, true, true, true); r.m->setLimits(AXIS_ZOOM, -20000, 0); r.put(3, -5000);
      r.nudge(5, 0, 0, 0, 4); double t = r.settle(60); r.show("nudge, all turned round", t);
      r.nudge(0, 0, 20, 100, 4); t = r.settle(60); r.show("  and slider and zoom", t); }
    { Mount r(11.9, 780, 1.9, 300); r.m->setLimits(AXIS_ZOOM, 900, 19000); r.nudge(5, 0, 0, 0, 4); const double t = r.settle(60); r.show("pan nudge after homing", t); }
}
'''


def need(way, v, start):
    """Seconds for `way` from rest to rest at v, a ramp of 1 s and a start speed."""
    top = min(v, math.sqrt(v * way + start * start))
    return 2 * (top - start) / v + (way - (top * top - start * start) / v) / v


def near(x, want, by, what):
    assert abs(x - want) <= by, f"{what}: {x:.3f}, not {want:.3f}"


def rest_of(d, what, idle=0):
    assert d["took"] >= 0 and d["state"] == idle and not d["turning"], f"{what}: the move never ends: {d}"


def check(got, start):
    # From rest: the ramp the preset asks for and nothing else.
    deg, mm = start / 2133.33, start / 160
    for name, axis, to, s in (("pan 60", 0, 60, need(60, 15, deg)), ("pan 10", 0, 10, need(10, 15, deg)), ("pan 3", 0, 3, need(3, 15, deg)),
                              ("pan 1", 0, 1, need(1, 15, deg)), ("pan 2 at preset 2", 0, 2, need(2, 5, deg)),
                              ("slider 400", 2, 500, need(400, 40, mm)), ("slider 20", 2, 120, need(20, 40, mm)), ("slider 5", 2, 105, need(5, 40, mm)),
                              ("zoom 300", 3, 1300, need(300, 711, start)), ("all four", 0, 30, need(200, 40, mm))):
        d = got[name]
        rest_of(d, name)
        near(d["at"][axis], to, 1 if axis == 3 else 0.007, f"{name}, where it ends")
        near(d["took"], s, 0.06, f"{name}, the seconds it takes")
        assert d["turned"] == [0, 0, 0, 0], f"{name}: turns round: {d}"
        assert abs(d["hi"][axis] - d["at"][axis]) < 1e-9, f"{name}: passes its target: {d}"
    d = got["all four"]
    for i, want in enumerate((30, 10, 300, 3000)):
        near(d["at"][i], want, (0.0005, 0.0005, 0.0063, 1)[i], f"all four, axis {i}")
    d = got["together"]
    assert d["a"] < 0.03, f"the four axes of a recall land {d['a']:.2f} s apart"
    assert d["b"] < 0.01, f"from rest pan and tilt draw a bent line: {d['b']:.1%} of the way apart"

    # On a slider going at 40 mm/s, which takes 20 mm to stop at its preset's rate
    # and 10 mm at twice that.  Each has 60 degrees of pan beside it: 5 s.
    def slider(name, by, past, turns):
        d, start = got[name], got.get(f"{name} from", {}).get("a")
        rest_of(d, name)
        near(d["took"], 5.0, 0.15, f"{name}, the seconds it takes")
        near(d["at"][0], 60, 0.0005, f"{name}, the pan")
        to = by if start is None else start + by
        near(d["at"][2], to, 0.0063, f"{name}, the slider")
        near(d["hi"][2] - to, past, 1.5 if past else 0.0063, f"{name}, how far past its target the slider goes")
        assert d["turned"][2] == turns, f"{name}: the slider turns round {d['turned'][2]} times"

    slider("ahead", 560, 0, 0)
    slider("40 ahead", 40, 0, 0)
    slider("from a stick", 40, 0, 0)
    slider("11 ahead", 11, 0, 0)                 # firmly, rather than past it and back
    slider("5 ahead", 5, 5, 1)                   # past it, there is no other way
    slider("behind", -30, 50, 1)                 # 20 mm to stop, and back
    d = got["given up"]
    assert d["turned"][0] == 0 and d["hi"][0] - got["given up from"]["a"] < 5.001, f"a recall given up runs on past where it was going: {d['hi'][0] - got['given up from']['a']:.2f} degrees, it had 5 to go"
    d = got["near the end"]
    rest_of(d, "near the end")
    assert d["hi"][2] <= 790.01, f"a recall to 790 mm at 40 mm/s goes to {d['hi'][2]} of a travel that ends at 795"

    for name, most in (("second, slider near", 8), ("second, tilt near", 10.5), ("a hair of tilt", 7.2)):
        d = got[name]
        assert d["a"] == 0, f"{name}: {d['a']:.0f} of them are not over after 30 s"
        assert d["b"] < most, f"{name}: the slowest takes {d['b']:.1f} s"

    d = got["slower"]                            # from 15 deg/s, to 10 degrees on at 1 deg/s: it slows down first
    rest_of(d, "a slower preset")
    near(d["hi"][0] - got["slower from"]["a"], 10, 0.001, "a slower preset, how far it goes")
    assert d["turned"][0] == 0, f"a slower preset: {d}"
    # To 1 degree/s in 14/15 s, along, and the last half a degree at that preset's own 1 degree/s2.
    near(d["took"], 3.45, 0.1, "a slower preset, the seconds it takes")
    d = got["faster"]
    rest_of(d, "a faster preset")
    near(d["at"][0], 60, 0.0005, "a faster preset, where it ends")
    near(d["took"], 4.8, 0.15, "a faster preset, the seconds it takes")
    assert got["the same again"]["a"] > 14.5, \
        f"the same recall sent twice slows the pan down to {got['the same again']['a']:.1f} deg/s on the way"

    for name, by, past, turns in (("rail 5 ahead", 5, 5, 1), ("rail from a stick", 50, 0, 0)):
        d, start = got[name], got[f"{name} from"]["a"]
        assert not d["turning"], f"{name}: still turning: {d}"
        near(d["at"][2] - start, by, 0.0063, name)
        near(d["hi"][2] - start - by, past, 1.5 if past else 0.0063, f"{name}, how far past")
        assert d["turned"][2] == turns, f"{name}: {d}"
    assert got["rail 5 ahead from"]["b"] == 0, "a slider about to turn round is shown as standing still"
    d, start = got["rail reversed"], got["rail reversed from"]["a"]
    near(d["hi"][2] - start, 20, 1.5, "a slide turned round near the end, how far it runs on")
    near(d["at"][2], 5, 0.0063, "a slide turned round, where it ends")

    # Nudges: 20 mm and 7.5 degrees are what a stop at the preset's rate takes.
    d = got["pan nudge on a slide"]
    rest_of(d, "a pan nudge on a slide")
    near(d["at"][0], 5, 0.0005, "a pan nudge on a slide, the pan")
    near(d["at"][2], 790, 0.0063, "a pan nudge on a slide, the slider")
    assert d["turned"] == [0, 0, 0, 0], f"a pan nudge on a slide: an axis turns round: {d}"
    d = got["tilt nudge on a recall"]
    rest_of(d, "a tilt nudge on a recall")
    near(d["at"][1], 2, 0.0005, "a tilt nudge on a recall, the tilt")
    near(d["at"][0] - got["tilt nudge on a recall from"]["a"], 7.5, 0.6, "a tilt nudge on a recall, how far the pan runs on")
    assert d["turned"] == [0, 0, 0, 0], f"a tilt nudge on a recall: an axis turns round: {d}"
    d = got["slider nudge on a slide"]           # 5 mm on from where it comes to rest
    rest_of(d, "a slider nudge on a slide")
    near(d["at"][2] - got["slider nudge on a slide from"]["a"], 25, 1.5, "a slider nudge on a slide, how far it goes")
    assert d["turned"] == [0, 0, 0, 0], f"a slider nudge on a slide: goes past and comes back: {d}"
    for name, want in (("nudge from rest", (5, -3, 120, 1100)), ("nudge, all turned round", (-5, 0, 100, -5000)),
                       ("  and slider and zoom", (-5, 0, 80, -5100)), ("pan nudge after homing", (5, 0, 1.9, 300))):
        d = got[name]
        rest_of(d, name)
        for i in range(4):
            near(d["at"][i], want[i], (0.0005, 0.0005, 0.0063, 1)[i], f"{name.strip()}, axis {i}")


TMP = pathlib.Path(tempfile.mkdtemp(prefix="replan-"))
try:
    kinds = [(lib, gap) for lib in LIBS for gap in (0, 0.045)]
    exe = build_both(TMP, "replan", MAIN)
    old_tree = old_motion(TMP)
    jobs = [(exe[lib], gap) for lib, gap in kinds]
    if old_tree:
        jobs.append((build(TMP, "replan-old", MAIN, tree=old_tree), 0))
    answers = run_all(jobs)

    for (lib, gap), got in zip(kinds, answers):
        print(f"{LIB_NAME[lib]}, " + ("with 45 ms passes of loop():" if gap else "loop() every ms:"))
        check(got, {"ts3": 100, "ts4": 200}[lib])
        print("   from rest: the preset's ramp, together, in a straight line     OK\n"
              "   on a moving axis: blends in, brakes, or turns once              OK\n"
              "   next to its target, at another preset, the slider alone         OK\n"
              "   nudges: a recall is given up and eases to rest, a slide goes on OK")

    print("\nthe code of before 2026-12-21:")
    if old_tree:
        old = answers[-1]
        on = old["behind"]["hi"][2] - old["behind from"]["a"]
        assert on > 60, f"a recall behind a sliding slider no longer runs on: {on:.0f} mm"
        never = [old[k]["a"] for k in ("second, slider near", "second, tilt near", "a hair of tilt")]
        assert sum(never) >= 3, f"no recall is left hanging any more: {never}"
        assert old["pan 10"]["took"] > 3.5, f"10 degrees no longer end in a crawl: {old['pan 10']}"
        assert old["nudge, all turned round"]["at"][3] > -100, "a nudge no longer sends a zoom that is turned round to its other end"
        assert abs(old["pan nudge after homing"]["at"][2] - 11.9) < 0.1, "a pan nudge after homing no longer moves the slider"
        print(f"   {on:.0f} mm on before it turns, {sum(never):.0f} recalls still MOVING after 30 s, 10 degrees in\n"
              f"   {old['pan 10']['took']:.1f} s: these scenes show the faults                          OK")
    else:
        print("   not in this copy's history: skipped")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
