"""The slider's limits are held back from each end stop by a per-mount setting.

The margin is how near its end stops a move may take the carriage: at 30 mm it
costs 30 mm of travel at each end, and a move to the limit stops short of the
stop rather than against it.

It applied to the FAR end only, on the reasoning that the near end is position
0 — the home stall itself — so there was nothing to hold back from. That was
wrong, and it showed: a look-at run parked hard against the stop at one end and
stopped about 32 mm short at the other. Both ends take the inset now.

It began as a workaround for a stop that is noticed late: the tilted rail needed
more motor current and a less twitchy StallGuard threshold, and by the time that
called the far end the recorded place was already inside the stop. No margin is
sure to cover that. On 2026-12-22 the bench slider's far stop was called 12.9 mm
late, past its whole inset of 11.9 mm, and every run to that limit hit the stop.
Since 2026-12-23 the find measures the travel so that lateness does not make it
longer (test_limit_find_late.py), and the margin is only what it says it is.

Run directly, or via tools/run_tests.sh with the rest.
"""
import os, sys, pathlib, re, shutil, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent

from mount_motion_rig import CXX, LIB_NAME, LIBS, build_both, run_all

CPP = (REPO / "firmware/teensy41_mount/MountMotion.cpp").read_text()
HDR = (REPO / "firmware/teensy41_mount/MountMotion.h").read_text()

# ---- 1. the margin, in millimetres -----------------------------------------
# It is a SETTING now, not a constant: the right value is found by trying one
# and listening, and as a constant every attempt cost a board removal, a
# re-home, a ref 0/0 and a recalibration. The constant that remains is the
# default and the compile-time sanity check.
print("1. the margin:")
PROTO = (REPO / "firmware/shared/protocol.h").read_text()
m = re.search(r"#define SLIDER_END_MARGIN_MM_DEFAULT\s+(\d+)", PROTO)
assert m, "the slider margin default is no longer stated in mm"
mm = int(m.group(1))
assert mm == 30, f"the slider margin default is {mm} mm, expected 30"
print(f"   {mm} mm default, written in mm not steps           OK")

# One home for the number. A copy in MountMotion.cpp would be free to drift
# from the one the EEPROM default and the app both use.
assert "SLIDER_SAFETY_MARGIN_MM" not in CPP, \
    "MountMotion.cpp has its own copy of the margin again — it and " \
    "protocol.h's\n    default would drift, and only the rig would notice"
assert "SLIDER_END_MARGIN_MM_DEFAULT / NOMINAL_SLIDER_MM_PER_STEP" in CPP, \
    "the default is no longer derived from the drive geometry"
print("   one definition, converted via the drive geometry   OK")

# And the limit find reads the SETTING, not the constant.
lf_use = CPP[CPP.index("const int32_t margin ="):]
lf_use = lf_use[:lf_use.index(";", lf_use.index("LIMIT_SAFETY_MARGIN"))]
assert "_slider_end_margin_mm" in lf_use and "AXIS_SLIDER" in lf_use, \
    "the limit find still uses the compiled constant for the slider, so the\n" \
    "    setting would do nothing"
print("   and the limit find uses the setting                OK")

step_mm = 40.0 / (32 * 200)          # SLIDER_MM_PER_REV / (µsteps × full steps)
steps = int(mm / step_mm)
print(f"   = {steps} steps at {step_mm*1000:.2f} µm/step")

# ---- 2. it applies to BOTH ends --------------------------------------------
# Measured: the mount's own find (mount_motion_rig.py) on a rail of 1 m, then how far
# the limits it stored are from the end stops.  In motor steps, so an inverted rail
# too, whose app counts the other way.
print("\n2. which end it applies to:")
MAIN = r'''
#include "stops.h"
int main() {
    for (int mm : {3, 10, 30, 200}) for (int invert = 0; invert < 2; invert++) {
        Stops r(AXIS_SLIDER, 160000, 20000);
        r.m->setOrientation(false, false, invert, false); r.m->setSliderEndMarginMm((uint16_t)mm); r.m->setFindSpeed(AXIS_SLIDER, 50);
        r.m->findLimits(AXIS_SLIDER, [](Axis, int32_t, int32_t) {}); const double t = r.finish(300);
        printf("{\"name\":\"%d mm%s\",\"mm\":%d,\"took\":%.0f,\"near\":%.1f,\"far\":%.1f}\n", mm, invert ? ", inverted" : "", mm, t, r.nearRoom(), r.farRoom());
    }
}
'''
if CXX:
    TMP = pathlib.Path(tempfile.mkdtemp(prefix="endmargin-"))
    try:
        exe = build_both(TMP, "margin", MAIN)
        for lib, got in zip(LIBS, run_all([(exe[lib],) for lib in LIBS])):
            assert len(got) == 8, sorted(got)
            for name, d in got.items():
                want = 300 + d["mm"] / step_mm                      # LIMIT_BACK_OFF and the margin
                for end in ("near", "far"):
                    assert d["took"] > 0 and abs(d[end] - want) < 140, \
                        f"a margin of {name}: the {end} limit is {d[end] * step_mm:.1f} mm from its end stop, not " \
                        f"{want * step_mm:.1f}.\n    An end left at the raw stall is an end a recall drives into."
            print(f"   {LIB_NAME[lib]}: both ends, at 3 to 200 mm           OK")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
else:
    print("   no C++ compiler: not measured here")

# ---- 3. the margin must exceed the jog back-off ----------------------------
# Otherwise the soft limit a JOG respects would sit further out than the limit
# a GOTO drives to, and jogging could reach past where a recall is allowed.
print("\n3. against the jog back-off:")
m = re.search(r"LIMIT_BACK_OFF\[4\]\s*=\s*\{\s*\d+,\s*\d+,\s*(\d+),", CPP)
assert m, "LIMIT_BACK_OFF changed shape"
back_off = int(m.group(1))
assert steps > back_off, \
    f"margin {steps} steps is not clear of the jog back-off {back_off}"
print(f"   {steps} steps vs {back_off} back-off ({back_off*step_mm:.1f} mm)         OK")
assert "static_assert(LIMIT_SAFETY_MARGIN[AXIS_SLIDER] > LIMIT_BACK_OFF[AXIS_SLIDER]" in CPP, \
    "nothing enforces that relationship at compile time"
print("   and a static_assert holds it there                 OK")

# ---- 4. nothing else moved -------------------------------------------------
print("\n4. the other axes:")
m = re.search(r"LIMIT_SAFETY_MARGIN\[4\] = \{\s*\n?\s*(\d+), (\d+),", CPP)
assert m and m.group(1) == "0" and m.group(2) == "0", \
    "pan/tilt gained a safety margin; they have no end stops to find"
assert re.search(r"NOMINAL_SLIDER_MM_PER_STEP\),\s*\n\s*100\s*\n?\s*\};", CPP), \
    "the zoom margin changed; this was a slider-only request"
print("   pan/tilt still 0, zoom still 100                   OK")

print("\nALL CHECKS PASSED")
