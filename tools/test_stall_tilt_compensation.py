"""A tilted rail needs a different stall threshold in each direction.

Finding the slider's limits drives to one end, then the other.  On a level rail both
ways load the motor about equally and one StallGuard threshold serves both.  On a
tilted one they do not: going up the motor carries the carriage AND its weight down
the slope, coming down that weight helps.

One threshold then cannot work.  Set it for the climb and on the way down the end
stop is noticed late.  Set it for the way down and the climb trips on the gradient
alone, part-way along the rail.

The direction of the correction is easy to get backwards.  SG_RESULT FALLS as the
load rises, and the driver calls a stall when SG_RESULT <= SGTHRS x 2, so a HIGHER
SGTHRS trips at a LOWER load:

    climbing   -> LOWER  SGTHRS -> trips at a higher load -> survives the gradient
    descending -> HIGHER SGTHRS -> trips at a lower load  -> notices the stop sooner

This runs the mount's own finds (mount_motion_rig.py) and reads the threshold out of
the driver at every run at an end stop:

  1. each way its own, the right way round, on a rail inverted or not
  2. homing the same, which it once was not: it wrote the threshold itself, and
     stalled half-way up the rail while Find Limits got there
  3. a level rail, and the zoom on a tilted mount, keep the one they were given
  4. never outside what the chip takes, whatever the tilt
  5. what the PC is told is what is in the chip.  The old readout showed the number
     in the box doubled, five times the zoom's real trip point

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import math
import pathlib
import re
import shutil
import tempfile

from mount_motion_rig import CPP, CXX, LIB_NAME, LIBS, build_both, run_all

if not CXX:
    print("no C++ compiler — skipping the mount's motion code.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

COMP = float(re.search(r"STALL_TILT_COMP = ([\d.]+)f", CPP).group(1))

MAIN = r'''
#include "stops.h"
static MountMotion *g_m; static int g_ax; static bool g_first;
static void ran(const LimitRunReport &r) {
    printf("%s[%d,%d,%d]", g_first ? "" : ",", r.flags & LIMIT_RUN_FAR, g_m->_tmc[g_ax]->trip, r.trip);
    g_first = false;
}
static void one(const char *name, Axis ax, double tilt, bool invert, int threshold, bool homing) {
    Stops r(ax, ax == AXIS_ZOOM ? 17990 : 16000, 8000);              // a rail of 100 mm
    r.m->setOrientation(false, false, invert, false);
    r.m->setSliderTiltDeg((float)tilt);
    r.m->setStallThreshold(ax, (uint8_t)threshold);
    r.m->onLimitRun(ran); g_m = r.m.get(); g_ax = ax; g_first = true;
    printf("{\"name\":\"%s\",\"runs\":[", name);
    if (homing) r.m->findHome(ax, [](Axis, int32_t, int32_t) {}); else r.m->findLimits(ax, [](Axis, int32_t, int32_t) {});
    const double t = r.finish(200);
    printf("],\"took\":%.1f,\"known\":%d}\n", t, r.m->hasLimits(ax));
}
int main() {
    one("tilted",            AXIS_SLIDER, 21, false, 80, false);
    one("tilted, inverted",  AXIS_SLIDER, 21, true,  80, false);      // mount 5
    one("the other way",     AXIS_SLIDER, -21, false, 80, false);
    one("homing",            AXIS_SLIDER, 21, false, 80, true);
    one("homing, inverted",  AXIS_SLIDER, 21, true,  80, true);
    one("level",             AXIS_SLIDER, 0, false, 80, false);
    one("level, inverted",   AXIS_SLIDER, 0, true,  80, false);
    one("zoom",              AXIS_ZOOM, 21, false, 80, false);
    one("zoom at 78",        AXIS_ZOOM, 21, false, 78, false);
    one("highest, straight up", AXIS_SLIDER, 90, false, 255, false);
    one("lowest, straight up",  AXIS_SLIDER, 90, false, 1, false);
}
'''


def trips(d, far):
    """What the driver tripped at on the runs at that end: one value, or it changed on the way."""
    seen = {trip for f, trip, _ in d["runs"] if bool(f) == far}
    assert len(seen) == 1, f"the runs at the {'far' if far else 'home'} end trip at {sorted(seen)}"
    return seen.pop()


def leg(threshold, tilt, climbs):
    return 2 * max(1, min(255, int(threshold * (1 - COMP * math.sin(math.radians(tilt)) * (1 if climbs else -1)) + 0.5)))


TMP = pathlib.Path(tempfile.mkdtemp(prefix="tiltcomp-"))
try:
    exe = build_both(TMP, "tilt", MAIN)
    for lib, got in zip(LIBS, run_all([(exe[lib],) for lib in LIBS])):
        for name, d in got.items():
            assert d["took"] > 0 and (d["known"] or "homing" in name), f"{name}: the find itself failed: {d}"
            wrong = [(chip, told) for _, chip, told in d["runs"] if chip != told]
            assert not wrong, f"{name}: the driver trips at {wrong[0][0]}, and the PC is told {wrong[0][1]}"
        up, down = leg(80, 21, True), leg(80, 21, False)
        assert up < 160 < down, f"the correction is the wrong way round: {up} climbing, {down} descending, 160 level"
        # The rail rises with the logical coordinate, and an inverted slider's runs against the motor's.
        for name, far_climbs in (("tilted", True), ("tilted, inverted", False), ("the other way", False)):
            want = (up, down) if far_climbs else (down, up)
            have = (trips(got[name], True), trips(got[name], False))
            assert have == want, f"{name}: to the far end and back it trips at {have}, not {want}: {'climbing' if far_climbs else 'descending'} first"
        for name, want in (("homing", down), ("homing, inverted", up)):
            assert trips(got[name], False) == want, f"{name}: it trips at {trips(got[name], False)}, a find's run that way at {want}"
            assert not any(f for f, *_ in got[name]["runs"]), f"{name}: goes to the far end"
        for name, want in (("level", 160), ("level, inverted", 160), ("zoom", 32), ("zoom at 78", 32)):
            have = (trips(got[name], True), trips(got[name], False))
            assert have == (want, want), f"{name}: it trips at {have}, not at {want} both ways"
        have = [trips(got[n], far) for n in ("highest, straight up", "lowest, straight up") for far in (True, False)]
        want = [leg(255, 90, True), 510, 2, leg(1, 90, False)]
        assert have == want and all(2 <= t <= 510 for t in have), f"at the limits of the chip's range it trips at {have}, not {want}"
        print(f"{LIB_NAME[lib]:<14} OK")
    print(f"   tilted 21 degrees, a threshold of 80 trips at {up} climbing and {down} descending,\n"
          "   on an inverted rail too, and homing as well; a level rail and the zoom keep\n"
          "   theirs; what the PC is told is what is in the driver")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
