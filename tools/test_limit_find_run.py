"""Find Limits and Home, run from one end stop to the other.

The other limit-find suites read the source.  This one runs it: the mount's own
motion code, over both step libraries, with an end stop at each end that the
carriage runs into.  There the motor pushes on without getting anywhere, and
once it has pushed for a moment its driver raises the stall pin, as a TMC2209
does.  With and without the pass of loop() that takes 45 ms.

  a find        min end, back off, max end; the limits it stores are the ends
                less the back-off and the margin; the axis stops dead on a stall
  afterwards    a recall reaches both limits and never an end stop
  homing        stops 300 steps off the min end and leaves the limits alone
  meanwhile     nothing else sets anything going: jogs, recalls, nudges, slides
  no stall      gives up at the zoom's travel cap, or at the time limit, comes to
                rest and has no limits rather than wrong ones
  E-STOP        in either leg: every axis stands, and the next command works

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

DIAG = re.search(r"PIN_DIAG\[4\]\s*=\s*\{([^}]*)\}", CPP).group(1)
ZOOM_MARGIN = int(re.search(r"LIMIT_SAFETY_MARGIN\[4\] = \{(.*?)\};", re.sub(r"//.*", "", CPP), re.S).group(1).split(",")[3])

MAIN = r'''
#include "rig.h"
static double GAP = 0;
static const int DIAG[4] = {''' + DIAG + r'''};
static int   g_calls; static int32_t g_min, g_max;
static void found(Axis, int32_t lo, int32_t hi) { g_calls++; g_min = lo; g_max = hi; }

// One axis that has ends to run into, in steps from the middle of its travel.
struct Mount : Rig {
    int ax; bool deaf = false;                  // deaf: the driver never notices
    double where = 0, lo, hi, push = 0, most = 0;
    int32_t last; int stage = 0;
    Mount(int axis, double travel) : Rig(0, RAIL_MM, 100, 1000), ax(axis), lo(-travel / 2), hi(travel / 2) {
        gap = GAP; m->setSliderEndMarginMm(10); last = here()[ax]; g_diag[DIAG[ax]] = false; g_calls = 0; g_min = g_max = 1;
    }
    void go(double s, const std::function<void()> &each = nullptr) {
        const double end = g_now + s; double next = g_now;
        while (g_now < end) {
            if (each && g_now >= next - 1e-9) { each(); next += 0.05; }
            pass();
            const int now = (int)m->_lf_state;
            if (stage == 1 && now == 2) last = 0;                   // it has just called this place 0
            stage = now;
            const int32_t p = here()[ax];
            const double want = where + (p - last); last = p;
            where = std::min(std::max(want, lo), hi);
            push  = want == where ? 0 : push + std::fabs(want - where);     // steps that got nowhere
            most  = std::max(most, push);
            g_diag[DIAG[ax]] = !deaf && push > 40;
        }
    }
    bool finding() const { return m->getState() == STATE_FINDING_LIMITS; }
    double finish(double s, const std::function<void()> &each = nullptr) {
        const double t0 = g_now;
        while (g_now - t0 < s) { go(0.01, each); if (m->getState() == STATE_IDLE && !turning()) return g_now - t0; }
        return -1;
    }
    void say(const char *name, double took) {
        printf("{\"name\":\"%s\",\"took\":%.2f,\"state\":%d,\"turning\":%d,\"calls\":%d,\"min\":%d,\"max\":%d,\"known\":%d,\"lo\":%d,\"hi\":%d,\"at\":%d,\"toMin\":%.0f,\"toMax\":%.0f,\"pushed\":%.0f,\"others\":[",
               name, took, (int)m->getState(), m->movingMask(), g_calls, g_min, g_max, m->hasLimits((Axis)ax), m->getMinLimit((Axis)ax), m->getMaxLimit((Axis)ax), here()[ax], where - lo, hi - where, most);
        for (int i = 0, n = 0; i < 4; i++) if (i != ax) printf("%s%.4f", n++ ? "," : "", at(i));
        printf("]}\n");
        most = 0;
    }
};

int main(int, char **argv) {
    GAP = atof(argv[1]);
    const Axis axis[3] = {AXIS_SLIDER, AXIS_ZOOM, AXIS_ZOOM};
    const char *what[3] = {"slider", "zoom", "inverted zoom"};
    const double travel[3] = {64000, 6000, 6000};                   // 400 mm; less than the zoom's cap of 6 turns
    for (int k = 0; k < 3; k++) {
        const Axis a = axis[k];
        const std::string n = what[k];
        auto turnRound = [&](Mount &r) { if (k == 2) { r.m->setOrientation(false, false, false, true); r.m->setLimits(AXIS_ZOOM, -20000, 0); r.put(3, -5000); r.last = -5000; } };
        {   Mount r(a, travel[k]); turnRound(r);
            r.m->findLimits(a, found); double t = r.finish(120); r.say((n + ": find").c_str(), t);
            const int32_t ends[2] = {r.m->getMinLimit(a), r.m->getMaxLimit(a)};
            for (int e = 0; e < 2; e++) {
                r.recall(5, 0, a == AXIS_SLIDER ? ends[e] * MM : 100, a == AXIS_ZOOM ? ends[e] : 1000, 4); t = r.finish(60);
                r.say((n + (e ? ": recall to max" : ": recall to min")).c_str(), t);
            }
            r.m->findHome(a, found); t = r.finish(120); r.say((n + ": home").c_str(), t);
        }
        {   Mount r(a, travel[k]); turnRound(r); int j = 0;
            r.m->findLimits(a, found);
            const double t = r.finish(120, [&] {                    // all the while, everything else
                if (!r.finding()) return;
                switch (j++ % 7) {
                    case 0: r.m->jog(500, 500, 500, 500, 4, 4); break;
                    case 1: r.m->jogPanTilt(500, 500, 4); break;
                    case 2: r.m->jogSliderZoom(500, 500, 4); break;
                    case 3: r.m->moveTo(9999, 9999, 9999, 999, 4, 4); break;
                    case 4: r.m->moveRel(999, 999, 999, 99, 4, 4); break;
                    case 5: r.m->moveSliderTo(9999, 4); break;
                    case 6: r.m->startLookAtMove(0, 9999, 4, 47); break;
                }
            });
            r.say((n + ": find, commands meanwhile").c_str(), t);
        }
        {   Mount r(a, travel[k]); turnRound(r); r.recall(60, 20, 400, 2000, 4); r.go(1);
            r.m->findLimits(a, found); const bool stood = !(r.m->movingMask() & ~(1 << a)); const double t = r.finish(120); r.say((n + ": find during a recall").c_str(), stood ? t : -2);
        }
        for (int leg = 1; leg <= 3; leg++) {                        // E-STOP on the way to min, backing off, on the way to max
            Mount r(a, travel[k]); turnRound(r);
            r.m->findLimits(a, found);
            for (int i = 0; i < 12000 && (int)r.m->_lf_state != leg; i++) r.go(0.01);
            r.go(leg == 2 ? 0.02 : 0.5);
            r.m->emergencyStop(); const bool stood = !r.turning(); r.go(0.5); r.say((n + ": E-STOP " + std::to_string(leg)).c_str(), stood);
            r.recall(5, 0, 100, 1000, 4); r.m->_limits_set[a] = false; const double t = r.settle(60); r.say((n + ": after E-STOP " + std::to_string(leg)).c_str(), t);
        }
        {   Mount r(a, travel[k]); turnRound(r); r.deaf = true;
            r.m->findLimits(a, found);
            if (a == AXIS_SLIDER) { r.go(20); r.m->_lf_start_ms -= 2000000; }      // the time limit, without the wait
            const double t = r.finish(60); r.say((n + ": no stall").c_str(), t);
        }
    }
}
'''


def check(got, gap):
    late = 4000 * (0.004 + gap) + 45                # steps pushed before the stall is seen and the axis stands
    for n, travel, inset, sign in (("slider", 64000, 300 + 1600, 1), ("zoom", 6000, 300 + ZOOM_MARGIN, 1), ("inverted zoom", 6000, 300 + ZOOM_MARGIN, -1)):

        def at_rest(name):
            d = got[f"{n}: {name}"]
            assert d["took"] >= 0 and not d["turning"] and d["state"] == 0, f"{n}, {name}: it does not end at rest: {d}"
            return d

        for name in ("find", "find, commands meanwhile", "find during a recall"):
            d = at_rest(name)
            assert d["calls"] == 1 and d["known"] == 1, f"{n}, {name}: reported {d['calls']} times, limits known: {d['known']}"
            assert (d["min"], d["max"]) == (d["lo"], d["hi"]), f"{n}, {name}: reported {d['min']}..{d['max']}, stored {d['lo']}..{d['hi']}"
            near, far = (d["lo"], d["hi"]) if sign > 0 else (-d["hi"], -d["lo"])
            assert near == inset, f"{n}, {name}: the limit at the home end is {near} steps from it, not {inset}"
            # Counted from where it stalled, so out by what it pushed at each end.
            assert -1 <= far + inset - travel <= 2 * late, f"{n}, {name}: the travel comes out as {far + inset} steps; it is {travel}"
            assert 40 <= d["pushed"] <= late, f"{n}, {name}: the motor pushes on for {d['pushed']:.0f} steps against an end stop"
        assert got[f"{n}: find, commands meanwhile"]["others"] == got[f"{n}: find"]["others"], \
            f"{n}: another axis moves during a find: {got[f'{n}: find, commands meanwhile']}"
        for name, end in (("recall to min", "lo"), ("recall to max", "hi")):
            d = at_rest(name)
            assert d["at"] == d[end], f"{n}, {name}: ends at {d['at']}, the limit is {d[end]}"
            assert d["pushed"] == 0 and min(d["toMin"], d["toMax"]) > inset - 2 * late, f"{n}, {name}: into an end stop: {d}"
        d = at_rest("home")
        assert d["at"] == 300 * sign, f"{n}: homing leaves it at {d['at']}, not {300 * sign}"
        before = got[f"{n}: find"]
        assert (d["known"], d["lo"], d["hi"], d["calls"]) == (1, before["lo"], before["hi"], 2), f"{n}: homing changes the limits: {d}"

        for leg in (1, 2, 3):
            d = at_rest(f"E-STOP {leg}")
            assert d["took"] == 1 and d["calls"] == 0, f"{n}: an E-STOP in part {leg} of a find: {d}"
            d = at_rest(f"after E-STOP {leg}")
            assert abs(d["others"][0] - 5) < 7e-4, f"{n}: after an E-STOP in part {leg} of a find a recall does not arrive: {d}"
        d = at_rest("no stall")
        assert (d["calls"], d["min"], d["max"], d["known"]) == (1, 0, 0, 0), f"{n}: a find without a stall keeps or makes up limits: {d}"


TMP = pathlib.Path(tempfile.mkdtemp(prefix="findrun-"))
try:
    kinds = [(lib, gap) for lib in LIBS for gap in (0, 0.045)]
    exe = build_both(TMP, "find", MAIN)
    for (lib, gap), got in zip(kinds, run_all([(exe[lib], gap) for lib, gap in kinds])):
        check(got, gap)
        print(f"{LIB_NAME[lib]}, " + ("with 45 ms passes of loop()" if gap else "loop() every ms") + "   OK")
    print("   slider, zoom and inverted zoom: a find stores both ends less the inset, stops\n"
          "   dead on a stall and minds nobody meanwhile; recalls reach the limits and no\n"
          "   end stop; homing keeps the limits; without a stall it gives up and has none;\n"
          "   an E-STOP in any part of it ends it")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
