"""Finding a limit stops the axis dead; it does not decelerate into the stop.

A stall during a limit find is the end of travel.  There is nowhere left to
decelerate into, so every step of a ramp after it is a step driven into the end
stop, and on the rig you can hear it.  Both legs of a find once did that: 2500 steps
of ramp at the slider's find speed, 15.6 mm.

A TIMEOUT is the opposite case and must still ramp: nothing was hit, the axis is out
in the middle of the rail, and halting it dead there would be worse than the ramp.

Measured on the mount's own code (mount_motion_rig.py):

  1. from the step at which a stall is called to a standstill, on every run of a
     find and of a homing, on the slider and the zoom, at the slowest find speed and
     the fastest
  2. after the time limit, in the middle of the rail
  3. stopping one axis dead leaves the others turning.  A find stops them all when it
     begins, so today nothing else turns then; a library that stopped every motor
     would go unnoticed until something does

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import pathlib
import re
import shutil
import tempfile

from mount_motion_rig import CPP, CXX, LIB_NAME, LIBS, build_both, run_all

if not CXX:
    print("no C++ compiler — skipping the mount's motion code.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

ACCEL = int(re.search(r"LIMIT_FIND_ACCEL\s*=\s*(\d+);", CPP).group(1))

MAIN = r'''
#include "stops.h"
static double g_worst; static int g_runs, g_stalls;
static void ran(const LimitRunReport &r) {
    g_runs++;
    if (r.outcome == LIMIT_LEG_STALL) { g_stalls++; g_worst = std::max(g_worst, (double)abs(r.stands - r.noticed)); }
}
static void nothing(Axis, int32_t, int32_t) {}
int main() {
    // Each find speed's slowest and fastest.
    const struct { Axis ax; int v, steps; } at[] = {{AXIS_SLIDER, 10, 1600}, {AXIS_SLIDER, 50, 8000}, {AXIS_ZOOM, 90, 1600}, {AXIS_ZOOM, 900, 16000}};
    for (auto &c : at) for (int homing = 0; homing < 2; homing++) {
        Stops r(c.ax, 17990, 17000);                                 // far enough off to be watched by the time it is there
        r.m->setFindSpeed(c.ax, (uint16_t)c.v); r.m->onLimitRun(ran); g_worst = g_runs = g_stalls = 0;
        if (homing) r.m->findHome(c.ax, nothing); else r.m->findLimits(c.ax, nothing);
        const double t = r.finish(300);
        printf("{\"name\":\"%s %s at %d\",\"v\":%d,\"took\":%.1f,\"runs\":%d,\"stalls\":%d,\"worst\":%.0f,\"pushed\":%.0f}\n",
               c.ax == AXIS_ZOOM ? "zoom" : "slider", homing ? "homing" : "find", c.steps, c.steps, t, g_runs, g_stalls, g_worst, r.most);
    }
    {   Stops r(AXIS_SLIDER, 64000, 60000); r.m->findLimits(AXIS_SLIDER, nothing); r.run(3);
        r.m->_lf_start_ms -= 2000000;                                // the time limit, without the wait
        const auto from = r.here(); double hardest = 0;
        r.watch = [&] { hardest = std::max(hardest, r.jolt(2)); };
        const double t = r.finish(30);
        printf("{\"name\":\"timeout\",\"took\":%.2f,\"went\":%d,\"left\":%.0f,\"hardest\":%.1f}\n", t, abs(r.here()[2] - from[2]), r.field(), hardest);
    }
    {   Rig r; r.run(1, [&] { r.m->jog(200, 0, 200, 0, 4, 4); });     // again and again, as a stick does it
        const bool both = r.turning(0) && r.turning(2);
        r.m->_stepper[2]->emergencyStop(); r.run(0.2);
        printf("{\"name\":\"others\",\"both\":%d,\"pan\":%d,\"slider\":%d}\n", both, r.turning(0), r.turning(2));
    }
}
'''

TMP = pathlib.Path(tempfile.mkdtemp(prefix="stopsdead-"))
try:
    exe = build_both(TMP, "dead", MAIN)
    for lib, got in zip(LIBS, run_all([(exe[lib],) for lib in LIBS])):
        timeout, others = got.pop("timeout"), got.pop("others")
        assert len(got) == 8, sorted(got)
        for name, d in got.items():
            assert d["took"] > 0 and d["runs"] == d["stalls"] == (2 if "homing" in name else 6 if "slider" in name else 10), f"{name}: {d}"
            # Noticed within two passes of loop(), and then not a step more; a ramp is v²/2a.
            most = 0.003 * d["v"] + 2
            assert d["worst"] <= most, \
                f"{name}: {d['worst']:.0f} steps from the stall to a standstill, not {most:.0f}: it does not stop dead"
            # A slip comes two full steps after the stop.  Then it has been called.
            assert d["pushed"] <= 64 + 1 + most, f"{name}: the motor pushes on for {d['pushed']:.0f} steps"
        ramp = 4000 ** 2 / (2 * ACCEL)
        assert timeout["took"] > 0 and abs(timeout["went"] - ramp) < 0.1 * ramp, \
            f"after the time limit, in the middle of the rail, it goes on for {timeout['went']} steps; its ramp is {ramp:.0f}: {timeout}"
        assert timeout["left"] > 5000, f"and that was no longer the middle: {timeout}"
        # Over 50 ms, in which one step more or less makes 2.5; a dead stop would be 500.
        assert timeout["hardest"] < 2 * ACCEL * 0.00625, f"it brakes at {timeout['hardest']:.0f} mm/s² then, its ramp is {ACCEL * 0.00625:.0f}"
        assert others == {"both": 1, "pan": 1, "slider": 0}, f"one axis stopped dead, and the others: {others}"
        print(f"{LIB_NAME[lib]:<14} OK")
    print(f"   dead on a stall, slider and zoom, at any find speed; on a timeout it ramps\n"
          f"   ({ramp * 0.00625:.1f} mm); and one axis stopped dead leaves the others turning")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
