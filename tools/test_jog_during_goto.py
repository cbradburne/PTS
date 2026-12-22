"""A stick or a tracker during a recall: what it takes over, and what the rest does.

Twice an axis was left turning because somebody jogged another one.

On 2026-08-19 pan was nudged 10 degrees with Move, the zoom control was held
before the nudge had finished, and pan ran 59 degrees and was still turning 4.5
seconds later.  And on 2026-12-21, in simulation: a tracker (the PC app's CV
Track, the multicam tracker) jogs pan and tilt only, axis mask 0x03, and the PC
app's stick jogs slider and zoom only, 0x0C, while CV Track has the head; either
one landing during a recall left the other two axes turning.  A person picked
while that camera was still travelling sent its slider past both ends of the rail.

Both were the same fault.  A move started every axis turning with no end, one
function stopped them at the target, and it ran only while the mount's state was
"moving to a position", which a jog takes away.  Now a move's end is the step
library's business, whatever the state, and an axis nobody takes over eases to
rest or arrives.

  a stop, of any kind      asks for nothing: the recall arrives, on time
  a stick barely off its   asks for less than a step a second, which is nothing:
  centre                   the same.  (The senders count from 0 at the edge of the
                           dead zone.  It stopped every axis dead, from 33 mm/s.)
  the zoom alone           is handed over, and the rest of the move arrives
  pan, tilt or the slider  abandons the recall: the axis is the stick's (or the
                           tracker's) and the others ease to rest
  the slider alone         sent somewhere while a tracker has the head: arrives

played on the mount's own motion code, over both step libraries, with and without
the pass of loop() that takes 45 ms, and with stops that ramp down; and on the
code of before, which must run away.  Random sequences of all this are in
tools/test_motion_random.py.

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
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
struct Mount : Rig { Mount() : Rig(0, RAIL_MM, 100, 1000) { gap = GAP; } };

int main(int, char **argv) {
    GAP = atof(argv[1]);
    // Every one starts with the same recall and lets it run for 2 s: 30 degrees of
    // pan, 10 of tilt, to 500 mm and to 7000 on the zoom, at preset 4.  10.9 s.
    auto part = [](Mount &r) { r.recall(30, 10, 500, 7000, 4); r.run(2); };
    { Mount r; part(r); r.show("two seconds in"); const double t = r.settle(30); r.show("left alone", t); }

    // Stops.
    { Mount r; part(r); r.m->jogPanTilt(0, 0, 4); const double t = r.settle(30); r.show("a tracker's stop", t); }
    { Mount r; part(r); r.m->jogSliderZoom(0, 0, 4); const double t = r.settle(30); r.show("a slider/zoom stop", t); }
    { Mount r; part(r); r.m->jog(0, 0, 0, 0, 1, 1); const double t = r.settle(30); r.show("a joystick's stop", t); }
    { Mount r; part(r); r.run(30, [&] { r.m->jog(0, 0, 0, 0, 2, 3); }); r.show("stops all the way"); }
    { Mount r; part(r); r.m->jog(1, -1, 19, -3, 1, 1); r.run(0.15); r.show("a hair of stick, and then"); r.m->jog(0, 0, 0, 0, 1, 1); const double t = r.settle(30); r.show("a hair of stick", t); }
    { Mount r; part(r); r.m->jogPanTilt(1, 0, 1); r.m->jogSliderZoom(-19, 3, 1); const double t = r.settle(30); r.show("a hair from a tracker and a slider stick", t); }

    // The zoom alone.
    { Mount r; part(r); r.run(3, [&] { r.m->jogSliderZoom(0, -900, 4); }); r.m->jogSliderZoom(0, 0, 4); r.show("the zoom let go"); const double t = r.settle(30); r.show("the zoom stick", t); }
    { Mount r; part(r); r.run(3, [&] { r.m->jog(0, 0, 0, -900, 4, 4); }); r.m->jog(0, 0, 0, 0, 4, 4); r.show("the joystick's zoom let go"); const double t = r.settle(30); r.show("the joystick's zoom", t); }
    { Mount r; r.nudge(10, 0, 0, 0, 4); r.run(0.5); r.run(4, [&] { r.m->jog(0, 0, 0, 600, 4, 4); }); r.m->jog(0, 0, 0, 0, 4, 4); const double t = r.settle(30); r.show("the 19th of August", t); }

    // The head.
    { Mount r; part(r); r.m->jogPanTilt(300, 0, 4); const double t = r.settle(30); r.show("one pan jog", t); }
    { Mount r; part(r); r.run(28, [&] { r.m->jogPanTilt(60, 0, 4); }); r.show("CV Track all the way"); }
    { Mount r; part(r); int n = 0;                                      // a pick: the head swings on to them and holds
      r.run(3, [&] { r.m->jogPanTilt((int16_t)std::max(0, 300 - 8 * n++), 0, 4); });
      r.m->jogPanTilt(0, 0, 4); const double t = r.settle(30); r.show("a person picked", t); }
    { Mount r; part(r); r.run(3, [&] { r.m->jog(0, -400, 0, 0, 4, 4); }); r.m->jog(0, 0, 0, 0, 4, 4); const double t = r.settle(30); r.show("the tilt stick", t); }

    // The slider.
    { Mount r; part(r); r.run(3, [&] { r.m->jogSliderZoom(-900, 0, 4); }); r.m->jogSliderZoom(0, 0, 4); const double t = r.settle(30); r.show("the slider stick", t); }

    // The slider sent somewhere by itself, a tracker on the head.
    { Mount r; r.rail(500, 4); r.run(13, [&] { r.m->jogPanTilt(60, 0, 4); }); r.m->jogPanTilt(0, 0, 4); const double t = r.settle(30); r.show("slider-only recall under CV Track", t); }
    { Mount r; r.slide(500, 4); r.run(13, [&] { r.m->jogPanTilt(60, 0, 4); }); r.m->jogPanTilt(0, 0, 4); const double t = r.settle(30); r.show("a slide under CV Track", t); }
}
'''

AXES = ("pan", "tilt", "slider", "zoom")
TARGET = (30, 10, 500, 7000)
NEAR = (0.0005, 0.0005, 0.0063, 1)                  # a step


def check(got, soft):
    t0 = got["two seconds in"]
    assert t0["turning"] == 15 and 120 < t0["at"][2] < 200, f"the recall is not under way at 2 s: {t0}"

    def rest(name):
        d = got[name]
        assert d["took"] >= 0 and not d["turning"] and d["state"] == 0, f"{name}: something is still moving half a minute later: {d}"
        return d

    def arrives(d, *axes, name, when=None):
        for a in axes:
            i = AXES.index(a)
            assert abs(d["at"][i] - TARGET[i]) <= NEAR[i], f"{name}: the {a} ends at {d['at'][i]}, the recall's is {TARGET[i]}"
        if when:
            assert abs(d["took"] - when) < 0.1, f"{name}: it takes {d['took']:.2f} s, left alone {when:.2f}"

    def eases(d, *axes, name):
        """Came to rest from where the recall was abandoned: at its preset's rate,
        which is a share of a second's worth of the speed it had; not dead, and
        not after turning round."""
        for a in axes:
            i = AXES.index(a)
            on = d["at"][i] - t0["at"][i]
            speed = (TARGET[i] - (0, 0, 100, 1000)[i]) / 9.9      # what this recall gives the axis
            stop = speed * speed / 2 / (15, 15, 40, 711)[i]
            assert 0.75 * stop - NEAR[i] <= on <= 1.25 * stop + 0.05 * speed, \
                f"{name}: the {a} goes on for {on:.3f} after the recall is abandoned, not about {stop:.3f}: {d}"
            assert d["turned"][i] == 0, f"{name}: the {a} turns round: {d}"

    alone = rest("left alone")
    arrives(alone, *AXES, name="a recall left alone")
    for name in ("a tracker's stop", "a slider/zoom stop", "a joystick's stop", "a hair of stick", "a hair from a tracker and a slider stick"):
        arrives(rest(name), *AXES, name=name, when=alone["took"])
        assert max(d / most for d, most in zip(got[name]["rate"], (15, 15, 40))) < 1.3, f"{name}: an axis changes speed harder than its preset: {got[name]}"
    d = got["stops all the way"]
    assert not d["turning"] and d["state"] == 0, f"stops all the way: {d}"
    arrives(d, *AXES, name="stops all the way")

    for name, let_go in (("the zoom stick", "the zoom let go"), ("the joystick's zoom", "the joystick's zoom let go")):
        d = rest(name)
        arrives(d, "pan", "tilt", "slider", name=name, when=alone["took"])
        ran = got[let_go]["at"][3] - d["at"][3]
        assert d["at"][3] < t0["at"][3] - 500 and 0 <= ran <= (400 if soft else 10), \
            f"{name}: the zoom ends at {d['at'][3]:.0f}; it was at {t0['at'][3]:.0f}, and let go at {got[let_go]['at'][3]:.0f}"
    d = rest("the 19th of August")
    assert abs(d["at"][0] - 10) <= NEAR[0] and d["hi"][0] <= 10 + NEAR[0], f"a zoom held during a nudge of 10 degrees: the pan goes to {d['hi'][0]} and ends at {d['at'][0]}"
    assert d["at"][3] > 1500, f"a zoom held during a nudge does not zoom: {d}"

    # One jog and then silence: half a second at 0.3 of the stick, and the watchdog.
    d = rest("one pan jog")
    assert 0.1 < d["at"][0] - t0["at"][0] < 3, f"one pan jog: the pan goes on for {d['at'][0] - t0['at'][0]:.2f} degrees"
    eases(d, "tilt", "slider", "zoom", name="one pan jog")
    d = got["CV Track all the way"]
    assert d["turning"] == 1 and d["at"][0] > t0["at"][0] + 1, f"the head is the tracker's and nothing else moves: {d}"
    eases(d, "tilt", "slider", "zoom", name="CV Track all the way")
    d = rest("a person picked")
    assert d["at"][0] > t0["at"][0] + 1, f"the pick does not turn the head: {d}"
    eases(d, "tilt", "slider", "zoom", name="a person picked")
    d = rest("the tilt stick")
    assert d["at"][1] < t0["at"][1] - 1, f"the stick does not turn the tilt: {d}"
    eases(d, "pan", "slider", "zoom", name="the tilt stick")
    d = rest("the slider stick")
    assert (100 if soft else 120) < d["at"][2] < 140 and d["turned"][2] == 1, f"the stick, 3 s, turns the slider round and pulls it back: it ends at {d['at'][2]} mm"
    eases(d, "pan", "tilt", "zoom", name="the slider stick")

    for name in ("slider-only recall under CV Track", "a slide under CV Track"):
        d = rest(name)
        arrives(d, "slider", name=name)
        assert d["at"][0] > 1, f"{name}: the tracker does not turn the head: {d}"
        assert d["turned"][2] == 0 and d["hi"][2] <= 500.007, f"{name}: the slider does not go straight there: {d}"


TMP = pathlib.Path(tempfile.mkdtemp(prefix="jogduring-"))
try:
    exe = build_both(TMP, "jogs", MAIN)
    soft = build(TMP, "jogs-soft", MAIN, "-DTS3_SOFT_STOP=1")
    old_tree = old_motion(TMP)
    kinds = [(f"{LIB_NAME[lib]}, " + ("with 45 ms passes of loop()" if gap else "loop() every ms"), exe[lib], gap, False)
             for lib in LIBS for gap in (0, 0.045)] + [("TeensyStep 3, stops that ramp down (TS3_SOFT_STOP=1)", soft, 0, True)]
    jobs = [(program, gap) for _, program, gap, _ in kinds]
    if old_tree:
        jobs.append((build(TMP, "jogs-old", MAIN, tree=old_tree), 0))
    answers = run_all(jobs)

    print("a recall of all four axes, 2 s in, meets:")
    for (what, _, _, ramp), got in zip(kinds, answers):
        check(got, ramp)
        print(f"   {what}   OK")
    print("      a stop of any kind, or a hair of stick: it arrives, all four axes, on time\n"
          "      the zoom's stick: the zoom is the stick's, the rest arrives, on time\n"
          "      a tracker, the tilt's or the slider's stick: the others ease to rest\n"
          "   and under a tracker the slider alone arrives where it is sent")

    print("\nthe code of before 2026-12-21:")
    if old_tree:
        old = answers[-1]
        t_old = old["two seconds in"]
        for name in ("a tracker's stop", "CV Track all the way", "a person picked"):
            d = old[name]
            assert d["turning"] & 4 and d["hi"][2] > 900, f"{name}: the slider no longer runs away: {d}"
        assert old["the slider stick"]["turning"] & 1, "the slider's stick no longer leaves the pan turning"
        d = old["a hair of stick, and then"]
        assert d["rate"][2] > 300 and d["at"][2] - t_old["at"][2] < 1, f"a hair of stick no longer stops the slider dead: {d}"
        print(f"   a person picked during a recall: the slider is at {old['a person picked']['at'][2]:.0f} mm of an 800 mm\n"
              "   rail half a minute later, and still going; a stick 2 % off its centre stops the slider\n"
              f"   dead, at {d['rate'][2]:.0f} mm/s2: these scenes show the faults   OK")
    else:
        print("   not in this copy's history: skipped")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
