"""shared/move_plan.h: how fast each axis of a move goes, whatever it was doing.

Until 2026-12-22 a move was planned as if every axis stood still.  A recall that
landed on a moving one planned the wrong time for it and gave it the acceleration
of its share of the move, which could be next to nothing: a slider caught at 40
mm/s ran 107 mm the wrong way before it turned.

The planner answers with a speed and an acceleration for each axis, which the step
library then follows (glideTo()).  Here a few lines of arithmetic follow them
instead, for thousands of moves at the mount's own presets and at others: axes
that stand, that are on their way already, that go the wrong way, that are too
fast to stop, next to their targets and next to the end of their travel.

  every axis stands still on its target, no later than the plan says, and no
  sooner either, so that all of them land together; but for one that is so close
  that all it has to do is brake, and one with so little to go that it would take
  less than a step a second;
  from rest pan and tilt draw a straight line;
  no axis goes faster than its preset, unless it was faster already;
  none brakes harder than twice what its preset stops at, unless the end of its
  travel is nearer than that, and none passes that end;
  none is sent past its target that could have stopped at it;
  plan_axis_in() lands one axis when it is told to, or as soon as it can.

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import json
import pathlib
import shutil
import subprocess
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
CXX = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not CXX:
    print("no C++ compiler — skipping the planner.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

MAIN = r'''
#include "move_plan.h"
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <random>

struct Ran { double took, past, on, fastest, hardest, off; };      // of one axis

// Follows the answer, a stretch at one rate after another: to rest first if it
// says so, down to v at `a`, up to v or as fast as there is room for, along, and
// down at a_land.  Below its start speed the motor changes speed at once.  An axis
// that could not stop in time comes back.
static Ran follow(const AxisMove &m) {
    double x = 0, s = m.speed, t = 0;                    // steps, steps/s, s
    const int d = m.way < 0 || (m.way == 0 && m.speed > 0) ? -1 : 1, went = s < 0 ? -1 : 1;
    Ran r{0, 0, 0, std::fabs(s), 0, 0};
    auto go = [&](double dx, double dt) {
        x += dx; t += dt;
        r.past = std::max(r.past, d * (x - m.way));
        r.on   = std::max(r.on, went * x);
        r.fastest = std::max(r.fastest, std::fabs(s));
    };
    auto change = [&](double to, double a) {             // the speed, at a; never through 0
        const int e = s < 0 || to < 0 ? -1 : 1;
        const double from = std::max(std::fabs(s), (double)m.start), til = std::max(std::fabs(to), (double)m.start);
        const double dt = std::fabs(til - from) / a;
        if (til < from) r.hardest = std::max(r.hardest, a);
        s = to;
        go(e * (from + til) / 2 * dt, dt);
    };
    if (m.stop_first) change(0, m.a);
    for (int pass = 0; pass < 3 && std::fabs(m.way - x) > 0.05; pass++) {
        const int e = m.way < x ? -1 : 1;                // the way to it
        const double p = m.start;
        auto left = [&] { return std::fabs(m.way - x); };
        auto stops = [&](double a) { return std::max(0.0, s * s - p * p) / (2 * a); };   // in how many steps
        if (s * e > m.v * 1.0001) {
            if (s * e > p && stops(m.a) >= left() * 0.9999) { change(0, m.a); continue; }
            change(e * m.v, m.a);
        }
        const double a = m.a_land;
        if (stops(a) > left() * 1.0001 + 0.01) { change(0, a); continue; }
        const double from = std::max(std::fabs(s), p);
        const double top = m.v <= p ? m.v : std::min((double)m.v, std::sqrt(a * left() + (from * from + p * p) / 2));
        change(e * std::max(std::fabs(s), top), a);
        const double along = left() - stops(a);
        if (along > 0) go(e * along, along / std::fabs(s));
        change(0, a);
    }
    r.took = t; r.off = x - m.way;
    return r;
}

int main(int, char **argv) {
    std::mt19937 rng(atoi(argv[1]));
    const int runs = atoi(argv[2]);
    auto U = [&](double a, double b) { return a + (b - a) * (rng() / 4294967296.0); };
    // The mount's presets, steps/s: pan, tilt, slider, zoom.
    const double DEG = 2133.33, MM = 160;
    const double V[4][4] = {{DEG, 5 * DEG, 10 * DEG, 15 * DEG}, {DEG, 5 * DEG, 10 * DEG, 15 * DEG}, {MM, 10 * MM, 20 * MM, 40 * MM}, {711, 711, 711, 711}};
    int bad = 0, stopFirst = 0, slowing = 0;
    double worst = 0, bent = 0;
    char w[240];
    for (int n = 0; n < runs; n++) {
        AxisMove m[4];
        const int pt = rng() % 4, sl = rng() % 4;
        const bool own = rng() % 3 != 0;                 // the mount's own presets, or somebody's
        const bool rest = rng() % 3 == 0;
        double far = own ? 1 : U(0.3, 2);
        for (int i = 0; i < 4; i++) {
            m[i] = AxisMove();
            m[i].v_full = (float)(V[i][i < 2 ? pt : sl] * far);
            m[i].a_full = (float)(m[i].v_full * (own ? 1 : U(0.4, 4)));
            const double top = V[i][3], s = rest || rng() % 4 == 0 ? 0 : U(-top, top);
            m[i].speed = (float)s;
            // Somewhere the preset gets to in half a minute, or next door.
            double way = U(-1, 1) * m[i].v_full * std::exp(U(std::log(0.05), std::log(20)));
            if (rng() % 6 == 0) way = std::round(U(-30, 30));
            if (rng() % 12 == 0) way = 0;
            // The end of its travel is behind the target, and in front of the axis.
            const double room = rng() % 3 ? INFINITY : std::max(s * way > 0 ? std::fabs(way) : 0.0, U(0, 1) * s * s / m[i].a_full + 1);
            m[i].way = (float)std::round(way); m[i].room = s == 0 ? INFINITY : (float)room;
            m[i].start = n % 3 * 100;                    // none, TeensyStep 3's, TeensyStep4's
        }
        if (rest) { m[1].a_full = m[0].a_full; m[1].v_full = m[0].v_full; }       // one dial for both
        const bool together = rng() % 5 != 0;
        const double land = plan_move(m, 4, together);
        for (int i = 0; i < 4; i++) {
            if (m[i].way == 0 && m[i].speed == 0) continue;
            const double full = m[i].v_full, s = std::fabs(m[i].speed);
            const Ran r = follow(m[i]);
            stopFirst += m[i].stop_first; slowing += !m[i].stop_first && s > m[i].v * 1.0001;
            const double stops = std::max({(double)m[i].a_full, s, 1.01 * s * s / (2 * std::max((double)m[i].room, 0.5))});
            const bool towards = m[i].way * m[i].speed > 0;
            // In one ramp from here to the target it takes 2 x way / speed, and
            // longer only if it brakes harder than that and creeps the rest.
            const bool ramp = towards && r.took > 1.97 * std::fabs(m[i].way) / (s + m[i].start);
            const char *why = nullptr;
            if (std::fabs(r.off) > 1 + 1e-4 * std::fabs(m[i].way))               why = "does not land on its target";
            else if (together && r.took > land * 1.01 + 0.01)                   why = "lands late";
            else if (together && !ramp && m[i].v > 1.01 && r.took < land * 0.99 - 0.01) why = "lands early";
            else if (r.fastest > std::max(full, s) * 1.001)                     why = "goes faster than its preset";
            else if (r.hardest > stops * 2.001 + 1)                             why = "brakes too hard";
            else if (r.on > m[i].room * 1.01 + 1)                               why = "runs past the end of its travel";
            else if (towards && r.past > 1 && s * s / (2 * std::fabs(m[i].way)) < 1.9 * stops) why = "passes a target it could have stopped at";
            else if (!towards && r.past > 1 && !m[i].stop_first)                why = "passes its target";
            if (together) worst = std::max(worst, r.took - land);
            if (why && ++bad <= 4) {
                snprintf(w, sizeof w, "   move %d, axis %d %s: %.0f steps at %.0f/s, preset %.0f/s %.0f/s2, room %.0f; plan v %.1f a %.1f land %.1f stop %d", n, i, why,
                         m[i].way, m[i].speed, m[i].v_full, m[i].a_full, m[i].room, m[i].v, m[i].a, m[i].a_land, m[i].stop_first);
                fprintf(stderr, "%s\n      took %.3f of %.3f s, off %.1f, past %.1f, on %.0f, up to %.0f/s, braked at %.0f\n", w, r.took, land, r.off, r.past, r.on, r.fastest, r.hardest);
            }
        }
        // From rest pan and tilt go the same share of their way at every moment, but
        // for what the start speed gives them at the beginning and the end: with the
        // mount's own presets.  In degrees, on the axis that has less to go.
        if (rest && own && together && std::min(std::fabs(m[0].way), std::fabs(m[1].way)) > 200) {
            double x[2] = {0, 0}, s[2] = {m[0].start, m[1].start};
            const double way[2] = {std::fabs(m[0].way), std::fabs(m[1].way)};
            for (double t = 0; t < land; t += 1e-3) {
                for (int i = 0; i < 2; i++) {
                    const double p = m[i].start, a = m[i].a_land, stops = std::max(0.0, s[i] * s[i] - p * p) / (2 * a);
                    s[i] = stops >= way[i] - x[i] ? std::max(p, s[i] - a * 1e-3) : std::min((double)m[i].v, s[i] + a * 1e-3);
                    x[i] = std::min(way[i], x[i] + s[i] * 1e-3);
                }
                bent = std::max(bent, std::fabs(x[0] / way[0] - x[1] / way[1]) * std::min(way[0], way[1]) / DEG);
            }
        }
        // One axis by itself, told when to land.
        AxisMove one = m[2]; one.way = (float)(U(0.1, 10) * one.v_full);
        AxisMove soon = one;
        const double can = plan_axis(&soon, soon.v_full), told = can * U(0.3, 6);
        plan_axis_in(&one, (float)told);
        const Ran r = follow(one);
        const double by = std::max(can, told);
        const bool ramp = one.speed > 0 && r.took > 1.97 * one.way / (one.speed + one.start);
        if ((std::fabs(r.off) > 1 + 1e-4 * std::fabs(one.way) || r.took > by * 1.01 + 0.01 || (!ramp && one.v > 1.01 && r.took < by * 0.99 - 0.01)) && ++bad <= 4)
            fprintf(stderr, "   move %d: told to land in %.2f s (can in %.2f), lands in %.2f, %.1f off\n", n, told, can, r.took, r.off);
    }
    // Nothing to do.
    AxisMove none[2] = {AxisMove(), AxisMove()};
    const int idle = plan_move(none, 2, true) == 0;
    printf("{\"runs\":%d,\"bad\":%d,\"stopFirst\":%d,\"slowing\":%d,\"worst\":%.3f,\"bent\":%.4f,\"idle\":%d}\n", runs, bad, stopFirst, slowing, worst, bent, idle);
}
'''

TMP = pathlib.Path(tempfile.mkdtemp(prefix="plan-"))
try:
    (TMP / "main.cpp").write_text(MAIN)
    r = subprocess.run([CXX, "-std=c++17", "-O2", "-Wall", "-Wextra", "-I", str(REPO / "firmware/shared"),
                        str(TMP / "main.cpp"), "-o", str(TMP / "plan")], capture_output=True, text=True)
    assert r.returncode == 0, f"does not compile:\n{r.stderr[:3000]}"
    assert "warning" not in r.stderr, f"compiles with warnings:\n{r.stderr[:3000]}"
    r = subprocess.run([str(TMP / "plan"), "1", "2500"], capture_output=True, text=True, timeout=300)
    print(r.stderr, end="")
    assert r.returncode == 0, f"stopped with {r.returncode}"
    a = json.loads(r.stdout)
    assert a["bad"] == 0, f"{a['bad']} plans of {a['runs']} moves are wrong; the first of them are above"
    assert a["stopFirst"] > 500 and a["slowing"] > 500, f"these moves test too little: {a}"
    assert a["bent"] < 0.1, f"from rest pan and tilt draw a bent line: {a['bent']:.2f} degrees off"
    assert a["idle"], "a move of nothing takes time"
    print(f"{a['runs']} moves of four axes, {a['stopFirst']} of the axes brought to rest first and\n"
          f"{a['slowing']} slowed down on the way:\n"
          f"   on the target, together, the latest {max(a['worst'], 0) * 1000:.0f} ms after the plan      OK\n"
          "   within the preset, the braking limit and the travel        OK\n"
          "   from rest in a straight line                               OK\n"
          "   and one axis when it is told to land                       OK")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
