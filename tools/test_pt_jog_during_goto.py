"""A two-axis jog during a recall must never leave an axis turning.

A tracker (the PC app's CV Track, the multicam tracker) jogs pan and tilt only,
axis mask 0x03; the PC app's stick jogs slider and zoom only, mask 0x0C, while
CV Track has the head.  On the Teensy those are jogPanTilt() and
jogSliderZoom(), and until 2026-12-21 either one, landing while the mount was on
its way to a position, took the state away from the move and left the other two
axes turning: a recall starts every axis with an unbounded rotateAsync() and
_updateGoto(), the only thing that stops them at the target, runs only in
STATE_MOVING_TO_POS.  The jog watchdog and the soft limits look only at an axis
somebody is jogging.  A person picked in the tracker while that camera was
still travelling sent its slider past both ends of the rail.

jog(), the joystick's own path, was cured of the same thing on 2026-08-19
(tools/test_jog_during_goto.py).  The two-axis jogs now go through it.

This compiles the mount's own MountMotion.cpp, over TeensyStep 3 as the rig runs
it (firmware/teensy41_mount_ts3), with motors that turn as the library's do, and
drives it:

  1. what a recall does when a tracker or a stick reaches it part-way: a stop
     changes nothing, a real move abandons it with every axis standing still,
     the zoom alone is handed over and the rest arrives;
  2. random sequences of recalls, jogs of all three kinds and stops: once the
     commands end nothing is left turning, and the slider never leaves its rail;
  3. the same two on the code without the fix: the runaway is there, so the
     motors here can show it.

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import json
import pathlib
import shutil
import subprocess
import tempfile

from mount_motion_rig import CPP, CXX, REPO, build, unguarded

assert CPP == (REPO / "firmware/teensy41_mount/MountMotion.cpp").read_text(), \
    "the two Teensy builds' MountMotion.cpp differ: the fix must be in both"

if not CXX:
    print("no C++ compiler — skipping the mount's motion code.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

TMP = pathlib.Path(tempfile.mkdtemp(prefix="ptjog-"))
MAIN = r'''
#include "rig.h"

// Every one starts with the same recall and lets it run for 2 s: 30 deg of pan,
// 10 of tilt, 400 mm of rail and 6000 steps of zoom, at preset 4.
static void scenes() {
    auto part = [](Rig &r) { r.recall(30, 10, 400, 6000, 4); r.run(2000); };
    { Rig r; part(r); r.show("two seconds in"); r.run(20000); r.show("left alone"); }
    { Rig r; part(r); r.m->jogPanTilt(0, 0, 4); r.run(28000); r.show("one pan/tilt stop"); }
    { Rig r; part(r); r.m->jogPanTilt(300, 0, 4); r.run(28000); r.show("one pan jog"); }
    { Rig r; part(r); r.run(28000, [&] { r.m->jogPanTilt(60, 0, 4); }); r.show("CV Track all the way"); }
    { Rig r; part(r); int n = 0;                                       // a pick: the head swings on to them and holds
      r.run(3000, [&] { r.m->jogPanTilt((int16_t)std::max(0, 300 - 8 * n++), 0, 4); });
      r.m->jogPanTilt(0, 0, 4); r.show("a person picked, just centred"); r.run(25000); r.show("a person picked"); }
    { Rig r; part(r); r.m->jogSliderZoom(0, 0, 4); r.run(28000); r.show("one slider/zoom stop"); }
    { Rig r; part(r); r.run(3000, [&] { r.m->jogSliderZoom(-900, 0, 4); }); r.m->jogSliderZoom(0, 0, 4);
      r.run(25000); r.show("slider stick for 3 s"); }
    { Rig r; part(r); r.run(3000, [&] { r.m->jogSliderZoom(0, -900, 4); }); r.m->jogSliderZoom(0, 0, 4);
      r.run(25000); r.show("zoom stick for 3 s"); }
    { Rig r; r.m->moveSliderTo((int32_t)(400 / MM), 4);                 // the PC app's recall during CV Track
      r.run(20000, [&] { r.m->jogPanTilt(60, 0, 4); }); r.m->jogPanTilt(0, 0, 4); r.run(2000); r.show("slider-only recall under CV Track"); }
    { Rig r; r.m->startLookAtMove(0, (int32_t)(400 / MM), 4, 47);       // a slide with no subject, CV Track on the head
      r.run(20000, [&] { r.m->jogPanTilt(60, 0, 4); }); r.m->jogPanTilt(0, 0, 4); r.run(2000); r.show("slide under CV Track"); }
}

// Random recalls, jogs of all three kinds and stops, then silence.  Everything
// that was started has an end, so nothing may be turning two minutes later, and
// the slider never leaves its rail (DIP_MM).  (Slides and slider-only moves are
// in the scenes above.)
static void fuzz(int runs, uint32_t seed) {
    auto rnd = [&]() { seed = seed * 1103515245u + 12345u; return (seed >> 16) & 0x7fff; };
    auto in  = [&](double lo, double hi) { return lo + (hi - lo) * rnd() / 32767.0; };
    auto vel = [&]() { return rnd() % 4 == 0 ? (int16_t)0 : (int16_t)in(-1000, 1000); };
    int bad = 0, met = 0;
    double far = 0;
    for (int n = 0; n < runs; n++) {
        Rig r;
        std::string log;
        std::function<void()> live;                                    // the stop of a jog that has not had one
        char b[120];
        for (int k = 0, steps = 3 + rnd() % 10; k < steps; k++) {
            int what = rnd() % 10, preset = 3 + rnd() % 2;
            uint32_t ms = 20 + rnd() % 1500;
            int16_t p = vel(), t = vel(), s = vel(), z = vel();
            bool held = rnd() % 2, letGo = rnd() % 4 != 0;             // most senders end with a stop, some just go quiet
            std::function<void()> cmd, stop;
            if (what < 4) {
                double pan = in(-40, 40), tilt = in(-20, 20), mm = in(0, RAIL_MM), zoom = in(0, ZOOM_END);
                for (int t = 0; t < 5 && r.sliding(); t++) { r.m->jogSliderZoom(0, 0, preset); r.run(500); }
                r.recall(pan, tilt, mm, zoom, preset);
                held = false;
                snprintf(b, sizeof b, " recall(%.0f mm)", mm);
            } else if (what < 6) {
                cmd  = [&r, p, t, preset] { r.m->jogPanTilt(p, t, preset); };
                stop = [&r, preset] { r.m->jogPanTilt(0, 0, preset); };
                snprintf(b, sizeof b, " pt(%d,%d)", p, t);
            } else if (what < 8) {
                cmd  = [&r, s, z, preset] { r.m->jogSliderZoom(s, z, preset); };
                stop = [&r, preset] { r.m->jogSliderZoom(0, 0, preset); };
                snprintf(b, sizeof b, " sz(%d,%d)", s, z);
            } else if (what == 8) {
                cmd  = [&r, p, t, s, z, preset] { r.m->jog(p, t, s, z, preset, preset); };
                stop = [&r, preset] { r.m->jog(0, 0, 0, 0, preset, preset); };
                snprintf(b, sizeof b, " all(%d,%d,%d,%d)", p, t, s, z);
            }
            else                 { held = false; if (rnd() % 2) r.m->stopAll(); else r.m->emergencyStop(); snprintf(b, sizeof b, " stop"); }
            log += b;
            if (cmd && live) live();                                   // a stick comes back through its centre
            live = nullptr;
            if ((what >= 4 && what < 8) && r.m->getState() == STATE_MOVING_TO_POS) met++;
            if (cmd && !held) cmd();
            r.run(ms, held ? cmd : nullptr);
            if (stop && letGo) stop(); else live = stop;
            snprintf(b, sizeof b, "%s%ums%s", held ? "*" : "+", ms, stop && letGo ? "|0" : "");
            log += b;
        }
        for (int s = 0; s < 120 && r.turning(); s++) r.run(1000);
        double over = std::max(r.highMm - RAIL_MM, -r.lowMm);
        far = std::max(far, over);
        if (r.loose() || over > DIP_MM) {
            if (++bad <= 3)
                fprintf(stderr, "   run %d: %s, slider %.0f..%.0f mm:%s\n", n, r.loose() ? "still turning" : "in hand",
                        r.lowMm, r.highMm, log.c_str());
        }
    }
    printf("{\"name\":\"fuzz\",\"runs\":%d,\"met\":%d,\"bad\":%d,\"far\":%.1f}\n", runs, met, bad, far);
}

int main(int argc, char **argv) {
    scenes();
    if (argc > 1) fuzz(atoi(argv[1]), 20261221u);
    return 0;
}
'''

FUZZ_RUNS = 2000


def run(exe, fuzz_runs=0):
    args = [str(fuzz_runs)] if fuzz_runs else []
    r = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr[-2000:]
    got = {}
    for line in r.stdout.splitlines():
        d = json.loads(line)
        got[d.pop("name")] = d
    return got, r.stderr


IDLE = 0
TARGET = {"pan": 30, "tilt": 10, "slider": 400, "zoom": 6000}


def arrived(d, *axes, why):
    for a in axes:
        assert abs(d[a] - TARGET[a]) <= (10 if a == "zoom" else 0.5), f"{why}: {a} at {d[a]}, the recall's is {TARGET[a]} ({d})"


def at_rest(d, why):
    assert not d["turning"], f"{why}: an axis is still turning half a minute later: {d}"
    assert d["state"] == IDLE, f"{why}: the mount never came to rest (state {d['state']}): {d}"


def check(got, soft):
    t0 = got["two seconds in"]
    assert t0["turning"] and 20 < t0["slider"] < 200, f"the recall is not under way at 2 s: {t0}"
    # A stop at once, or one that ramps down: how far an axis may run on.
    ease = {"slider": 45, "zoom": 900, "tilt": 9, "pan": 9} if soft else {"slider": 1, "zoom": 30, "tilt": 0.1, "pan": 0.1}

    def stood_still(d, *axes, why):
        for a in axes:
            assert -0.1 <= d[a] - t0[a] <= ease[a], \
                f"{why}: {a} went on to {d[a]} from {t0[a]}, where the move was abandoned"

    arrived(got["left alone"], "pan", "tilt", "slider", "zoom", why="a recall left alone")
    at_rest(got["left alone"], "a recall left alone")

    for name in ("one pan/tilt stop", "one slider/zoom stop"):         # a stop asks for nothing
        arrived(got[name], "pan", "tilt", "slider", "zoom", why=name)
        at_rest(got[name], name)

    d = got["one pan jog"]                                             # abandoned, and the dead-man stops the head
    at_rest(d, "one pan jog, then silence")
    stood_still(d, "tilt", "slider", "zoom", why="one pan jog")

    d = got["CV Track all the way"]                                    # the head is the tracker's; nothing else moves
    assert d["pan"] > t0["pan"] + 5, f"the tracker's jogs do not turn the head: {d}"
    stood_still(d, "tilt", "slider", "zoom", why="CV Track during a recall")

    d = got["a person picked"]
    at_rest(d, "a person picked during a recall")
    assert d["pan"] > t0["pan"] + 1, f"the pick did not turn the head: {d}"
    stood_still(d, "tilt", "slider", "zoom", why="a person picked during a recall")

    d = got["slider stick for 3 s"]                                    # the slider is the stick's, the head stands
    at_rest(d, "the slider stick during a recall")
    stood_still(d, "tilt", "zoom", why="the slider stick during a recall")
    assert d["slider"] < t0["slider"] - 5, f"the stick pulled the slider back, and it is at {d['slider']} mm: {d}"

    d = got["zoom stick for 3 s"]                                      # the zoom is handed over, the rest arrives
    at_rest(d, "the zoom stick during a recall")
    arrived(d, "pan", "tilt", "slider", why="the zoom stick during a recall")
    assert abs(d["zoom"] - TARGET["zoom"]) > 500, f"the recall took the zoom back from the stick: {d}"

    for name in ("slider-only recall under CV Track", "slide under CV Track"):       # not a recall: untouched
        d = got[name]
        arrived(d, "slider", why=name)
        assert d["pan"] > 5 and not d["turning"], f"{name}: {d}"


# ---- 1, 2. the code that ships ----------------------------------------------------------
FIXED = build(TMP, "fixed", MAIN)
got, err = run(FIXED, FUZZ_RUNS)
print("1. a recall, 2 s in, meets a jog of two axes:")
check(got, soft=False)
print("   a stop (pan/tilt or slider/zoom): the recall arrives, all four axes\n"
      "   a tracker's jog, one or a stream: the head is the tracker's, the slider, the\n"
      "   zoom and the tilt stand where they were\n"
      "   the slider stick: the head stands; the zoom stick: the rest of the move arrives\n"
      "   a slider-only recall and a slide run on under the tracker, as before   OK")

print("\n2. random sequences:")
fz = got["fuzz"]
assert fz["bad"] == 0, f"{fz['bad']} of {fz['runs']} sequences left an axis turning or ran off the rail:\n{err}"
assert fz["met"] > 1000, f"only {fz['met']} two-axis jogs met a recall under way: these sequences test too little"
print(f"   {fz['runs']} sequences of recalls, jogs and stops, {fz['met']} two-axis jogs during a\n"
      "   recall: nothing left turning, and the slider never past an end of its rail   OK")

# The bench option that ramps a stop down (ts4_on_ts3.h) must hand over the same way.
soft, _ = run(build(TMP, "soft", MAIN, "-DTS3_SOFT_STOP=1"))
check(soft, soft=True)
print("   and the first part again with stops that ramp down (TS3_SOFT_STOP=1)   OK")

# ---- 3. without the fix, the runaway -------------------------------------------------------
print("\n3. the same without the fix:")


old, _ = run(build(TMP, "unguarded", MAIN, cpp=unguarded()), FUZZ_RUNS // 4)
for name in ("one pan/tilt stop", "CV Track all the way", "a person picked"):
    d = old[name]
    assert d["turning"] and d["slider"] > 900, \
        f"without the fix, {name!r} no longer runs the slider away — can these motors show the fault? {d}"
assert old["slider stick for 3 s"]["turning"], "without the fix the slider stick no longer leaves the head turning"
assert old["fuzz"]["bad"] > 20, f"without the fix the random sequences find almost nothing: {old['fuzz']}"
d = old["a person picked"]
print(f"   a person picked during a recall: the slider is at {d['slider']:.0f} mm of an 800 mm rail\n"
      f"   and still going; {old['fuzz']['bad']} of {old['fuzz']['runs']} random sequences run away   OK")

shutil.rmtree(TMP, ignore_errors=True)
print("\nALL CHECKS PASSED")
