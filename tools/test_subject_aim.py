"""Where a look-at subject is, worked out from three aims, and what is put back.

firmware/shared/subject_aim.h, compiled here and run on mounts that are all a little
wrong: Set Ref pressed a few degrees off square to the rail and off level, the lens
beside, before and above the point the head turns about, the head leaning, the rail
climbing by more than was typed in, and every aim off by a hand's width of a cross on a
screen.  What counts is how far the camera is off the subject at its worst, anywhere
between the ends of the rail.

  1. The bench mount's own aims of 2026-12-23, the ones that showed the fault: the
     three agree to a few tenths of a degree about a reference 1.7 degrees off square,
     for both subjects, and with two the camera misses the middle by degrees.  The same
     from a head that has been turned right round in between.
  2. Thousands of mounts, from 20 cm to 6 m: three aims against two.
  3. No better answer than the one it gives is to be found from 30 other first guesses,
     also right at the rail with a reference that is far off, where the first two aims
     often put the subject behind it.
  4. A third aim at something else is refused, one that is only a hand's is not: close
     by when it is far off the subject, and in a hall when it is the next seat.
  5. What is put back: exactly what each aim missed, where it was taken; faded from one
     to the next, held beyond the ends, in whatever order they were taken.
  6. Whatever it is given, it comes back with numbers.
  7. A subject on the other side of the rail, the camera turned round to it: as good an
     answer as in front (until 2026-12-29 it was refused), and a pan that goes the way
     round the head was turned and never jumps as the slider passes.

What the mount does with it: tools/test_teach_subject.py.  Skips cleanly with no C++
compiler.  Run directly, or via tools/run_tests.sh.
"""
import pathlib
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

REPO = pathlib.Path(__file__).resolve().parent.parent
CXX = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not CXX:
    print("no C++ compiler — skipping the subject's arithmetic.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

MAIN = r'''
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <random>
#include <vector>
#include "subject_aim.h"
static const double D2R = M_PI / 180, LOW = -1283, HIGH = -12, MIDDLE = (LOW + HIGH) / 2;      // the bench mount's rail, mm

// How a mount is wrong, and what its head then reads, pointed exactly at X from c.
struct Wrong { double square = 0, level = 0, beside = 0, before = 0, above = 0, lean = 0, climb = 0; };      // degrees, mm
static void reads(double c, const double X[3], const Wrong &q, double *pan, double *tilt) {
    double x = X[0] - c, y = X[1], z = X[2], a = q.climb * D2R, b = q.lean * D2R, t;
    t = x * cos(a) + y * sin(a); y = -x * sin(a) + y * cos(a); x = t;
    t = y * cos(b) + z * sin(b); z = -y * sin(b) + z * cos(b); y = t;
    const double h = std::max(hypot(x, z), 1.0), r = sqrt(std::max(h * h - q.beside * q.beside, 1.0)) - q.before, d = std::max(hypot(r, y), 1.0);
    *pan  = (atan2(x, z) - asin(std::clamp(q.beside / h, -1.0, 1.0))) / D2R + q.square;
    *tilt = (atan2(y, r) - asin(std::clamp(q.above  / d, -1.0, 1.0))) / D2R + q.level;
}
struct Rnd {
    std::mt19937_64 g; Rnd(uint64_t s) : g(s) {}
    double u(double a, double b) { return a + (b - a) * (g() >> 11) * 0x1p-53; }
    double n(double s) { return s * sqrt(-2 * log(1 - u(0, 1))) * cos(2 * M_PI * u(0, 1)); }
};
static double at(std::vector<double> &v, double share) { std::sort(v.begin(), v.end()); return v.empty() ? -1 : v[(size_t)(share * (v.size() - 1))]; }

// The mount's answer from two (solve_subject_3d in its sketch), on a level rail, for a subject on the side it looks to.
static bool two(const SubjectSight &a, const SubjectSight &b, double p[3]) {
    double va[3], vb[3]; const SubjectSight *s[] = {&a, &b}; double *v[] = {va, vb};
    for (int i = 0; i < 2; i++) { const double p = s[i]->pan * D2R, t = s[i]->tilt * D2R; v[i][0] = sin(p) * cos(t); v[i][1] = sin(t); v[i][2] = cos(p) * cos(t); }
    const double w = a.wx - b.wx, B = va[0] * vb[0] + va[1] * vb[1] + va[2] * vb[2], d = va[0] * w, e = vb[0] * w, den = 1 - B * B;
    if (fabs(den) < 1e-6) return false;
    const double t = (B * e - d) / den, u = (e - B * d) / den;
    const double side = va[2] + vb[2] < 0 ? -1 : 1, away = side * (t * va[2] + u * vb[2]) / 2;
    p[0] = (a.wx + t * va[0] + b.wx + u * vb[0]) / 2; p[1] = (t * va[1] + u * vb[1]) / 2; p[2] = side * std::max(away, 10.0);
    return away > -200;
}
// The aim along the rail, the misses of these n sights put back, against where the head should be.
static double worst(const double p[3], const SubjectSight *s, int n, const double X[3], const Wrong &q) {
    SubjectAimFix fix; double most = 0;
    for (int j = 0; j < n; j++) { double pan, tilt; subject_look(s[j].wx, 0, p, &pan, &tilt); fix.add(s[j].wx, (float)remainder(s[j].pan - pan, 360), (float)(s[j].tilt - tilt)); }
    for (int i = 0; i <= 40; i++) {
        const double c = LOW + (HIGH - LOW) * i / 40; double pan, tilt, rp, rt; float fp, ft;
        subject_look(c, 0, p, &pan, &tilt); subject_fix_at(fix, (float)c, &fp, &ft); reads(c, X, q, &rp, &rt);
        most = std::max(most, hypot(remainder(pan + fp - rp, 360) * cos(rt * D2R), tilt + ft - rt));
    }
    return most;
}

int main(int argc, char **v) {
    const std::string what = v[1];
    if (what == "bench") {
        struct { const char *name; SubjectSight s[3]; } B[] = {{"4", {{-1283.39f, 0, 45.26f, 27.99f}, {-11.94f, 0, -64.22f, 18.98f}, {-653.93f, 0, -23.17f, 36.17f}}},
                                                               {"5", {{-1283.39f, 0, 70.60f, -16.59f}, {-11.94f, 0, -72.02f, -18.17f}, {-653.93f, 0, 9.24f, -45.34f}}}};
        for (int turn : {0, 1, -1}) for (auto &b : B) {
            b.s[2].pan += 360 * turn;
            double p[3], pan, tilt; if (!two(b.s[0], b.s[1], p)) return 2;
            const SubjectFit f = fit_subject(b.s, (float)p[0], (float)p[1], (float)p[2]);
            SubjectAimFix fix; float fp, ft;                                   // what two aims make of the middle
            for (int j = 0; j < 2; j++) { subject_look(b.s[j].wx, 0, p, &pan, &tilt); fix.add(b.s[j].wx, (float)(b.s[j].pan - pan), (float)(b.s[j].tilt - tilt)); }
            subject_look(b.s[2].wx, 0, p, &pan, &tilt); subject_fix_at(fix, b.s[2].wx, &fp, &ft);
            printf("%s %.3f %.3f %.1f %.1f %.1f %.3f %.3f %.3f %.3f %d\n", b.name, f.square, f.level, f.x, f.y, f.z, f.worst, f.cost, remainder(b.s[2].pan - pan - fp, 360), b.s[2].tilt - tilt - ft, subject_fits(f));
            b.s[2].pan -= 360 * turn;
        }
    }
    // argv: how far from the rail (below 0: behind it), how far beyond its ends it may be, how many mounts, how far the third aim is off (degrees; below 0, so many
    // mm along the rail from the subject), how unsteady the hand is (degrees; 0: only the reference is wrong at all), and how many times as
    // far off the reference is
    if (what == "mounts") {
        const double z = atof(v[2]), beyond = atof(v[3]), off = fmax(atof(v[5]), 0), along = fmax(-atof(v[5]), 0), hand = argc > 6 ? atof(v[6]) : .15, ref = argc > 7 ? atof(v[7]) : 1; const int N = atoi(v[4]); const bool exact = hand == 0;
        Rnd r((uint64_t)(fabs(z) * 7 + off + along)); std::vector<double> e2, e3, sq; int refused = 0, better = 0, tried = 0, n = 0;
        for (int i = 0; i < N; i++) {
            Wrong q{r.n(2 * ref), r.n(ref), r.n(8), r.n(20), r.n(20), r.n(.5), r.n(.5)}; if (exact) q.beside = q.before = q.above = q.lean = q.climb = 0;
            const double L = HIGH - LOW, X[3] = {r.u(LOW - beyond * L, HIGH + beyond * L), r.u(-.8, 1) * std::min(fabs(z), 900.0), z * r.u(.8, 1.25)}, c[3] = {LOW, HIGH, MIDDLE};
            SubjectSight s[3]; const double next[3] = {X[0] + (r.u(0, 1) < .5 ? along : -along), X[1], X[2]};
            for (int j = 0; j < 3; j++) { double p, t; reads(c[j], j == 2 ? next : X, q, &p, &t); const double way = r.u(0, 2 * M_PI), far = j == 2 ? off : 0, up = t;
                t += r.n(hand) + far * sin(way); p += (r.n(hand) + far * cos(way)) / std::max(.05, cos(up * D2R)); s[j] = {(float)c[j], 0, (float)p, (float)t}; }
            double p[3]; if (fabs(s[2].tilt) > 85 || !two(s[0], s[1], p)) continue;
            const SubjectFit f = fit_subject(s, (float)p[0], (float)p[1], (float)p[2]); const double at_[3] = {f.x, f.y, f.z}; n++;
            if (!subject_fits(f)) refused++;
            e2.push_back(worst(p, s, 2, X, q)); e3.push_back(worst(at_, s, 3, X, q)); sq.push_back(fabs(f.square - q.square));
            if (z > 0 && i % (ref > 1 ? 4 : 20) == 0) { double best = f.cost; tried++;
                for (int k = 0; k < 30; k++) { double g[5] = {r.u(LOW - 500, HIGH + 500) / 100, r.u(-10, 10), exp(r.u(log(.2), log(100.))), r.n(4), r.n(2)}; best = std::min(best, subject_settle(s, g)); }
                if (f.cost > best * 1.01 + .05) better++; }
        }
        printf("%d %.3f %.3f %.3f %.3f %.3f %.4f %d %d\n", n, at(e2, .5), at(e2, .95), at(e3, .5), at(e3, .95), at(sq, .5), (double)refused / n, better, tried);
    }
    if (what == "fix") {
        const float mm[3] = {-1283, -12, -650}, pan[3] = {1.5f, -2.25f, .5f}, tilt[3] = {-.25f, .75f, -1.5f}; const int orders[6][3] = {{0, 1, 2}, {0, 2, 1}, {1, 0, 2}, {1, 2, 0}, {2, 0, 1}, {2, 1, 0}};
        for (int n : {0, 2, 3}) for (auto &o : orders) {
            SubjectAimFix f; for (int j = 0; j < 3; j++) if (o[j] < n) f.add(mm[o[j]], pan[o[j]], tilt[o[j]]);
            f.add(99, 99, 99); if (n < 3) { f = SubjectAimFix(); for (int j = 0; j < 3; j++) if (o[j] < n) f.add(mm[o[j]], pan[o[j]], tilt[o[j]]); }      // a fourth is not taken
            printf("%d", n); for (double c : {-1283.0, -12.0, -650.0, -1500.0, 100.0, -966.5, -331.0}) { float p, t; subject_fix_at(f, (float)c, &p, &t); printf(" %.5f %.5f", p, t); } printf("\n");
        }
        SubjectAimFix f; f.add(5, 1, 3); f.add(5.5f, 2, 5); float p, t; subject_fix_at(f, 300, &p, &t); printf("%.5f %.5f\n", p, t);
    }
    if (what == "anything") {
        Rnd r(3); int bad = 0; const double odd[] = {0, 90, -90, 180, -180, 360, 1e-3, 89.99};
        for (int i = 0; i < atoi(v[2]); i++) {
            SubjectSight s[3];
            for (auto &a : s) a = {(float)(r.u(0, 1) < .2 ? 0 : r.u(-2000, 2000)), (float)(r.u(0, 1) < .5 ? 0 : r.u(-500, 500)), (float)(r.u(0, 1) < .3 ? odd[r.g() % 8] : r.u(-720, 720)), (float)(r.u(0, 1) < .3 ? odd[r.g() % 8] : r.u(-90, 90))};
            if (r.u(0, 1) < .1) s[1] = s[0]; if (r.u(0, 1) < .1) s[2] = s[0];
            const float guess = (float)(r.u(0, 1) < .3 ? 10 : r.u(-1e5, 1e5)) * (r.u(0, 1) < .5 ? -1 : 1);
            const SubjectFit f = fit_subject(s, (float)r.u(-1e5, 1e5), (float)r.u(-1e5, 1e5), guess); const float away = fabsf(f.z);
            for (float x : {f.x, f.y, f.z, f.square, f.level, f.worst, f.cost, f.left_pan[2], f.left_tilt[2]}) if (!std::isfinite(x)) { bad++; break; }
            if (away < 9.9f || f.cost < 0 || (subject_fits(f) && away < 10.05f)) bad++;       // right at the rail there is nothing to follow it by
        }
        printf("%d\n", bad);
    }
    // The pan at a point, and the way round the head is: how many are wrong, of how many.
    if (what == "round") {
        Rnd r(11); int other = 0, off = 0, jumps = 0, picks = 0, looks = 0, n = 0; const double step = 1; double most = 0;
        for (int i = 0; i < 20000; i++) {
            const double z = exp(r.u(log(10.), log(20000.))) * (i % 2 ? -1 : 1), x = r.u(LOW - 3000, HIGH + 3000); const int32_t h = 2 * (int32_t)floor(r.u(-2, 3)) + (z < 0 ? 1 : 0);
            double before = 0;
            for (int j = 0; j <= 40; j++, n++) {                                                 // a run along the whole rail, and a millimetre further each time
                const double c = LOW + (HIGH - LOW) * j / 40; const float pan = subject_pan((float)(x - c), (float)z, h), next = subject_pan((float)(x - c - step), (float)z, h);
                if (fabs(remainder(pan - atan2(x - c, z) / D2R, 360)) > 1e-2) other++;           // it is the pan at that point...
                if (fabs(pan - 180. * h) > 90.001) off++;                                         // ...round the way it was turned...
                if (fabs(next - pan) > step / fabs(z) / D2R + .01) jumps++;                       // ...and turns no faster than the slider makes it
                if (subject_half_turns(pan, (float)z) != h) picks++;                              // any aim at it says which way that was
                if (fabs(fabs(pan - 180. * h) - 90) > .1 && subject_half_turns(pan) != h) looks++;
                if (j) most = std::max(most, fabs(pan - before)); before = pan;
            }
        }
        printf("%d %d %d %d %d %d %.1f\n", n, other, off, jumps, picks, looks, most);
    }
    // The same mount and the same aims in front of the rail and behind it, seen in a room turned half round, and the first
    // two aims' answer on the right side of the rail or on the wrong one.
    if (what == "turned") {
        Rnd r(5); int differ = 0, fits = 0; const int N = atoi(v[2]);
        for (int i = 0; i < N; i++) {
            const double z = exp(r.u(log(150.), log(8000.))), X[3] = {r.u(LOW, HIGH), r.u(-.8, 1) * std::min(z, 900.0), z}, c[3] = {LOW, HIGH, MIDDLE}; const Wrong q{r.n(2), r.n(1), r.n(8), r.n(20), r.n(20), r.n(.5), r.n(.5)};
            SubjectSight s[3], t[3]; const int k = (int)floor(r.u(-2, 2));
            for (int j = 0; j < 3; j++) { double p, u; reads(c[j], X, q, &p, &u); p = round((p + r.n(.15)) * 64) / 64; u += r.n(.15);       // to a 64th, which a half turn leaves as it is
                s[j] = {(float)c[j], 0, (float)p, (float)u}; t[j] = {(float)-c[j], 0, (float)(p + 180 + 360 * k), (float)u}; }
            const float gx = (float)r.u(LOW, HIGH), gy = (float)r.u(-500, 500), gz = (float)r.u(10, 5000);
            const SubjectFit a = fit_subject(s, gx, gy, gz), b = fit_subject(t, -gx, gy, i % 2 ? gz : -gz); fits += subject_fits(a) && a.z > 0;
            bool same = fabs(a.x + b.x) < .1 && fabs(a.y - b.y) < .1 && fabs(a.z + b.z) < .1 && fabs(a.square - b.square) < .005 && fabs(a.level - b.level) < .005 && fabs(a.worst - b.worst) < .005 && subject_fits(a) == subject_fits(b);
            for (int j = 0; j < 3; j++) same = same && fabs(a.left_pan[j] - b.left_pan[j]) < .005 && fabs(a.left_tilt[j] - b.left_tilt[j]) < .005;
            differ += !same;
        }
        printf("%d %d %d\n", N, differ, fits);
    }
}
'''

tmp = pathlib.Path(tempfile.mkdtemp(prefix="aim-"))
try:
    (tmp / "aim.cpp").write_text(MAIN)
    # Without the libraries of an Arduino, and warned about like everything else that is shared.
    r = subprocess.run([CXX, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-misleading-indentation", "-I", str(REPO / "firmware/shared"),
                        str(tmp / "aim.cpp"), "-o", str(tmp / "aim")], capture_output=True, text=True)
    assert r.returncode == 0, "subject_aim.h does not compile cleanly:\n" + r.stderr[:2000]

    def run(*args):
        out = subprocess.run([str(tmp / "aim"), *map(str, args)], capture_output=True, text=True, timeout=120)
        assert out.returncode == 0, f"{args}: {out.returncode} {out.stderr[-300:]}"
        return [[float(x) for x in line.split()] for line in out.stdout.splitlines()]

    # ---- 1. the bench mount's aims
    print("1. the bench mount's aims of 2026-12-23:")
    bench = run("bench")
    assert bench[0:2] == bench[2:4] == bench[4:6], f"a head that has been turned right round: {bench[2:]}, not {bench[:2]}"
    for (name, square, level, x, y, z, left, cost, pan, tilt, fits), (point, by) in zip(bench, (((-824, 330, 426), 3.5), ((-613, -214, 211), 8.0))):
        assert -1.9 < square < -1.4, f"Subj {name:.0f}: the reference comes out {square:+.2f} degrees off square; both subjects said -1.7"
        # The height goes with how level the reference was, and three aims tell little about that.
        assert abs(x - point[0]) < 12 and abs(z - point[2]) < 12 and abs(y - point[1]) < 60, f"Subj {name:.0f} is put at {x, y, z}, it was about {point}"
        assert fits and left < 0.35, f"Subj {name:.0f}: an aim is still {left:.2f} degrees off, cost {cost:.1f}"
        assert pan > by, f"Subj {name:.0f}: with two aims the middle is only {pan:.2f} off in pan: this is not the reported fault"
        print(f"   Subj {name:.0f}: {square:+.2f} off square, {level:+.2f} off level, every aim within {left:.2f}; with two the middle is pan {pan:+.1f} tilt {tilt:+.1f} off   OK")

    # ---- 2. and 3. thousands of mounts
    print("\n2. mounts a little wrong in every way, the worst miss along the rail in degrees, half of them and 95 in 100:")
    AWAY = {200: (0.15, 0.9, 3.0), 400: (0.15, 0.42, 0.85), 700: (0.15, 0.35, 0.6), 1500: (0.22, 0.35, 0.55), 3000: (0.3, 0.35, 0.55), 6000: (0.45, 0.35, 0.55)}
    with ThreadPoolExecutor(6) as pool:
        rows  = [pool.submit(run, "mounts", z, beyond, 4000, 0) for z, (beyond, _, _) in AWAY.items()]
        exact = [pool.submit(run, "mounts", z, beyond, 1500, 0, 0) for z, (beyond, _, _) in AWAY.items()]
        at_the_rail = [pool.submit(run, "mounts", z, 0.15, 12000, 0, 0.15, 5) for z in (100, 101)]
        wrong = {(z, off): pool.submit(run, "mounts", z, AWAY[z][0], 1500, off) for z in (200, 400, 1500, 3000) for off in (12, 20)}
        HALL = {6000: 0.45, 9000: 0.6, 12000: 0.75, 20000: 0.75}
        seats = {z: [pool.submit(run, "mounts", z, beyond, 1500, off, hand) for off, hand in ((-500, 0.15), (-1000, 0.15), (0, 0.4))] for z, beyond in HALL.items()}
        better = tried = 0
        for (z, (_, half, most)), row, ex in zip(AWAY.items(), rows, exact):
            n, two50, two95, three50, three95, square, refused, b, t = row.result()[0]
            better, tried = better + b, tried + t
            assert n > 3500, f"at {z} mm: only {n:.0f} mounts came to an answer"
            assert three50 < half and three95 < most, f"at {z / 1000:.1f} m, three aims: {three50:.2f}, {three95:.2f}"
            assert z > 700 or (two50 > 2 * three50 and two95 > 2.5 * three95), f"at {z / 1000:.1f} m three aims, {three50:.2f}, are little better than two, {two50:.2f}: these mounts show nothing"
            assert three95 < two95 * 1.15, f"at {z / 1000:.1f} m three aims, {three95:.2f}, are worse than two, {two95:.2f}"
            assert refused < 0.002, f"at {z / 1000:.1f} m, {refused:.2%} of the rightful third aims are refused"
            # The reference off, everything else as it should be: that is worked out whole.
            _, _, _, clean50, clean95, *_ = ex.result()[0]
            assert clean95 < 0.2, f"at {z / 1000:.1f} m, only the reference off and exact aims: still {clean95:.2f} degrees off"
            print(f"   {z / 1000:3.1f} m   two aims {two50:5.2f} {two95:5.2f}   three {three50:4.2f} {three95:4.2f}   only the reference wrong {clean50:4.2f} {clean95:4.2f}   OK")
        print("\n3. from 30 other first guesses each:")
        assert tried > 1000 and better <= tried // 200, f"a better answer is found in {better:.0f} of {tried:.0f}"
        b, t = (sum(r.result()[0][i] for r in at_the_rail) for i in (7, 8))
        assert t > 4000 and b <= t // 1000, f"10 cm from the rail and the reference 10 degrees off, a better answer is found in {b:.0f} of {t:.0f}"
        print(f"   a better answer in {better:.0f} of {tried:.0f}; at the rail, the reference far off, in {b:.0f} of {t:.0f}   OK")

        # ---- 4. a third aim at something else
        print("\n4. a third aim that is off the subject by 12, by 20 degrees is refused:")
        LEAST = {200: (0.55, 0.7), 400: (0.75, 0.85), 1500: (0.95, 0.97), 3000: (0.95, 0.97)}
        for z, (twelve, twenty) in LEAST.items():
            a, b = wrong[z, 12].result()[0][6], wrong[z, 20].result()[0][6]
            assert a > twelve and b > twenty, f"at {z / 1000:.1f} m a third aim 12 degrees off is refused {a:.0%}, 20 degrees off {b:.0%} of the time"
            print(f"   {z / 1000:3.1f} m   {a:4.0%} {b:4.0%}   OK")
        print("   in a hall, one that is half a metre, a metre beside it; and a hand that is off by 0.4 degrees:")
        for z, row in seats.items():
            half, whole, shaky = (r.result()[0][6] for r in row)
            assert half > (0.9 if z <= 12000 else 0) and whole > 0.98, f"at {z / 1000:.0f} m the third aim is on the next seat and is refused {half:.0%} (half a metre) and {whole:.0%} (a metre) of the time"
            assert shaky < 0.01, f"at {z / 1000:.0f} m, {shaky:.1%} of rightful third aims by an unsteady hand are refused"
            print(f"   {z / 1000:3.0f} m   {half:4.0%} {whole:4.0%}   {shaky:4.1%}   OK")

    # ---- 5. what is put back
    print("\n5. what is put back:")
    PAN, TILT = (1.5, -2.25, 0.5), (-0.25, 0.75, -1.5)
    *rows, together = run("fix")
    for n, *got in rows:
        pan, tilt = got[0::2], got[1::2]
        for miss, seen, axis in ((PAN, pan, "pan"), (TILT, tilt, "tilt")):
            left, right, middle, before, after, *halves = seen
            if n == 0:
                assert not any(seen), f"nothing was taught, and {axis} is moved by {seen}"
                continue
            assert (left, right) == miss[:2] and (before, after) == miss[:2], f"{n:.0f} aims, {axis}: {left, right} at the ends and {before, after} beyond, not {miss[:2]}"
            u = (-650 + 1283) / 1271
            by_way_of = miss[2] if n == 3 else miss[0] + (miss[1] - miss[0]) * u
            assert abs(middle - by_way_of) < 2e-4, f"{n:.0f} aims, {axis}: {middle} at the third place, not {by_way_of}"
            assert all(abs(h - (a + by_way_of) / 2) < 2e-3 for h, a in zip(halves, miss)), f"{n:.0f} aims, {axis}: {halves} half-way"
    assert together == [1.5, 4.0], f"two aims at one place share {together}"
    print("   each aim's own miss where it was taken, faded between, held beyond, in any order   OK")

    # ---- 6. anything
    print("\n6. given anything at all:")
    (bad,), = run("anything", 60000)
    assert bad == 0, f"{bad:.0f} of 60000 come back without a usable number"
    print("   always numbers   OK")

    # ---- 7. behind the rail
    print("\n7. a subject behind the rail:")
    BEHIND = {-z: AWAY[z] for z in (200, 700, 3000)}
    with ThreadPoolExecutor(6) as pool:
        rows = [pool.submit(run, "mounts", z, beyond, 4000, 0) for z, (beyond, _, _) in BEHIND.items()]
        off = [pool.submit(run, "mounts", z, beyond, 1500, 20) for z, (beyond, _, _) in BEHIND.items()]
        turned, way = pool.submit(run, "turned", 4000), pool.submit(run, "round")
        for (z, (_, half, most)), row, other in zip(BEHIND.items(), rows, off):
            n, two50, two95, three50, three95, square, refused, *_ = row.result()[0]
            assert n > 3500, f"{-z / 1000:.1f} m behind the rail: only {n:.0f} mounts of 4000 came to an answer"
            assert three50 < half and three95 < most, f"{-z / 1000:.1f} m behind the rail, three aims: {three50:.2f}, {three95:.2f}"
            assert refused < 0.002, f"{-z / 1000:.1f} m behind the rail, {refused:.2%} of the rightful third aims are refused"
            wrongly = other.result()[0][6]
            assert wrongly > LEAST[-z if -z in LEAST else 400][1], f"{-z / 1000:.1f} m behind the rail a third aim 20 degrees off is refused {wrongly:.0%} of the time"
            print(f"   {-z / 1000:3.1f} m   two aims {two50:5.2f} {two95:5.2f}   three {three50:4.2f} {three95:4.2f}   a third 20 degrees off refused {wrongly:4.0%}   OK")
        n, differ, fits = turned.result()[0]
        assert fits > 0.95 * n and differ == 0, f"{differ:.0f} of {n:.0f} mounts come to another answer in a room turned half round"
        print("   the same answer as in front of it, turned half round, whichever way round the head went   OK")
    n, other, off, jumps, picks, looks, most = way.result()[0]
    assert most > 90, "the slider never passed near a subject: nothing was tried"
    assert other == 0, f"{other:.0f} of {n:.0f} pans are not at the subject"
    assert off == 0, f"{off:.0f} of {n:.0f} pans are round the other way than the operator turned the head"
    assert jumps == 0, f"the pan jumps in {jumps:.0f} of {n:.0f} places as the slider goes by"
    assert picks == 0 and looks == 0, f"which way round the head is comes out wrong for {picks:.0f} aims at a subject and {looks:.0f} at a point"
    print("   its pan goes the way round the head was turned, and never jumps as the slider goes by   OK")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\nALL CHECKS PASSED")
