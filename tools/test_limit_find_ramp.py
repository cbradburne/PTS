"""Limit-find must start gently, and must not travel far unable to see a stall.

Two numbers pull against each other and it is easy to move one and make the other
quietly worse.

  ACCELERATION has to be low enough that the slider starts from a dead stop UPHILL,
  at 75 % current, without juddering.  On 2026-08-24 two of three limit finds halted
  that way at 40 mm/s², a figure chosen when the rail was level.

  A stall counts only once the axis has been AT SPEED for a while: StallGuard means
  nothing while it is still accelerating, nor just after.

The consequence is a stretch in which a stall CANNOT be noticed.  Halve the
acceleration on its own and the ramp doubles, and the blind stretch grows with it: a
change that reads as "gentler" makes the first run of a find push harder into a stop
that it started near.  Easing the speed alongside is what avoids that.  (Every run
after the first sets off far enough from its stop to be watched in time, at any
speed: test_limit_find_run.py.)

So the blind stretch is measured here, on the mount's own code, with the find speeds
a mount has out of the box; with a hard limit on what the slider may be asked to do.

Skips the measuring cleanly with no C++ compiler.  Run directly, or via
tools/run_tests.sh.
"""
import pathlib
import re
import shutil
import tempfile

from mount_motion_rig import CPP, CXX, LIB_NAME, LIBS, SHARED, TS3, build_both, run_all

PROTO = (SHARED / "protocol.h").read_text()
HDR   = (TS3 / "MountMotion.h").read_text()


def const(name, src=CPP):
    m = re.search(rf"\b{name}(?:\s*=\s*|\s+)(\d+)\b", src)
    assert m, f"{name} not found"
    return int(m.group(1))


MM_PER_STEP = 40.0 / (32 * 200)                    # SLIDER_MM_PER_REV / (µsteps × full steps)
Z_PER_TURN  = const("MICROSTEPS_ZOOM", HDR) * 200

# ---- 1. what they are asked to do ------------------------------------------------
print("1. the ramp and the speeds:")
a_mm = const("LIMIT_FIND_ACCEL") * MM_PER_STEP
assert a_mm <= 20.0, \
    f"a find accelerates the slider at {a_mm:.0f} mm/s²; it judders starting uphill above 20 mm/s²"
print(f"   slider {a_mm:.0f} mm/s²: within what starts cleanly uphill          OK")
RPM = {"slider": const("FIND_SPEED_SLIDER_DEFAULT", PROTO) * 60 / 40, "zoom": const("FIND_SPEED_ZOOM_DEFAULT", PROTO) / 6}
for axis, rpm in RPM.items():
    # The zoom once found its limits at 15 RPM: "it either stops too soon or hits the end
    # of travel and keeps going" (2026-11-09).  No threshold told a stiff spot on the lens
    # ring from its stop.
    assert rpm >= 25.0, f"the {axis} finds its limits at {rpm:.0f} RPM, too near the 20 RPM below which SG_RESULT is unusable"
    print(f"   {axis} {rpm:.1f} RPM: clear of the 20 RPM StallGuard needs         OK")

# ---- 2. what comes of it ---------------------------------------------------------------
MAIN = r'''
#include "stops.h"
static void nothing(Axis, int32_t, int32_t) {}
int main() {
    for (Axis ax : {AXIS_SLIDER, AXIS_ZOOM}) {
        Stops r(ax, 17990, 12000);                                   // never found: the first run sets off from here
        const double from = r.field(), t0 = g_now;
        double blind = -1, speed = 0, after = -1, atSpeed = -1;
        r.m->findLimits(ax, nothing);
        r.watch = [&] {
            const double v = std::fabs(r.now(ax));
            if (blind >= 0) return;
            if (atSpeed < 0 && v >= 0.999 * r.m->_lf_speed) atSpeed = g_now;
            if (r.m->_lf_armed) { blind = std::fabs(r.field() - from); speed = v / r.m->_lf_speed; if (atSpeed > 0) after = g_now - atSpeed; }
        };
        const double t = r.finish(200);
        printf("{\"name\":\"%s\",\"took\":%.1f,\"blind\":%.0f,\"speed\":%.4f,\"ramp\":%.3f,\"after\":%.3f}\n", ax == AXIS_ZOOM ? "zoom" : "slider", t, blind, speed, atSpeed - t0, after);
    }
}
'''
print("\n2. before a stall counts:")
if CXX:
    TMP = pathlib.Path(tempfile.mkdtemp(prefix="findramp-"))
    try:
        exe = build_both(TMP, "ramp", MAIN)
        for lib, got in zip(LIBS, run_all([(exe[lib],) for lib in LIBS])):
            for axis, d in got.items():
                assert d["took"] > 0, f"{axis}: {d}"
                assert abs(d["speed"] - 1) < 0.01 and d["after"] >= 0.2, \
                    f"{axis}: a stall counts {d['after']:.2f} s after it has got to its speed, at {d['speed']:.0%} of it: the driver has not settled"
            s, z = got["slider"], got["zoom"]
            sets_off = const("FIND_SPEED_SLIDER_DEFAULT", PROTO) / s["ramp"]        # a motor starts at 1 or 2 mm/s, not at 0
            assert sets_off <= 22, f"the slider sets off at {sets_off:.1f} mm/s²"
            blind = s["blind"] * MM_PER_STEP
            assert 0 < blind <= 30.0, f"the slider goes {blind:.0f} mm before a stall can be noticed; 42 mm was the thing being fixed"
            turns = z["blind"] / Z_PER_TURN
            assert 0 < turns <= 0.15, f"the zoom goes {turns:.2f} of a motor turn before a stall can be noticed"
            print(f"   {LIB_NAME[lib]:<14} slider {blind:.0f} mm, zoom {turns:.2f} of a turn         OK")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
else:
    print("   no C++ compiler: not measured here")

print("\nALL CHECKS PASSED")
