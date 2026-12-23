"""How long an axis's travel is, from end stops that are noticed late.

firmware/shared/limit_find.h, compiled and run here against motors and drivers
good and bad.  In the model a motor that pushes against its stop loses the count
in lots of 128 steps, and the driver notices with some chance at each lot.  That
is what the bench mount showed on 2026-12-22: finds of one zoom 635 steps apart,
and a slider find 12.9 mm too long, so that once homed a run to that end drove
into the stop.

  step by step   what each run at a stop is taken for, and what comes next
  the travel     a stop noticed late does not make it longer, whichever it was
  broken off     where the home stop is in the count, part-way through a find
  by chance      thousands of finds with each kind of driver: the far limit is
                 not into its stop, and with a driver that notices at once
                 hardly any travel is given away.  Measured as it used to be,
                 the same drivers do put it past the stop
  hopeless       a driver that hardly ever notices gets no limits, not wrong ones

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import json
import pathlib
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

SHARED = pathlib.Path(__file__).resolve().parent.parent / "firmware" / "shared"
CXX = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not CXX:
    print("no C++ compiler — skipping the travel's arithmetic.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

MAIN = r'''
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <random>
#include <vector>
#include "limit_find.h"

// ---- step by step: "b homing crossings late_max", then "s noticed stands" for each stall
static int steps() {
    LimitPlan p{}; char op;
    while (scanf(" %c", &op) == 1) {
        if (op == 'b') { int homing, n, late; if (scanf("%d %d %d", &homing, &n, &late) != 3) return 1; lf_begin(&p, homing, (uint8_t)n, late); printf("[\"begun\"]\n"); }
        if (op == 's') { int a, b; if (scanf("%d %d", &a, &b) != 2) return 1; LfRun run; int32_t past; const LfNext next = lf_stalled(&p, a, b, &run, &past); printf("[%d,%d,%d,%d,%d]\n", (int)run, (int)next, past, p.crossing, p.far_end); }
        if (op == 't') { int32_t t = -1, off = -1; const bool ok = lf_travel(&p, &t, &off); printf("[%d,%d,%d,%d]\n", ok, t, off, lf_spread(p.travel, p.crossing)); }
        if (op == 'h' || op == 'H') { int far = INT32_MAX; if (op == 'H' && scanf("%d", &far) != 1) return 1; int32_t home = -999999; const bool ok = lf_home_at(&p, far, &home); printf("[%d,%d,%d]\n", ok, home, lf_clean(&p)); }
        if (op == 'r') { int travel, run_up; if (scanf("%d %d", &travel, &run_up) != 2) return 1; printf("[%d]\n", lf_had_room(travel, run_up)); }
        if (op == 'c') printf("[%d]\n", lf_crossed(&p));
        if (op == 'd') p.doubt = true;
        if (op == 'k') printf("[%d]\n", lf_confirmed(&p));
        if (op == 'f') { int far; if (scanf("%d", &far) != 1) return 1; printf("[%d]\n", lf_fits(&p, far)); }
    }
    return 0;
}

// ---- by chance -----------------------------------------------------------------
struct Axis {
    std::mt19937 rng; double T, q, late, bounce, stray, place, off = 0;
    double u(double a, double b) { return std::uniform_real_distribution<double>(a, b)(rng); }
    // One run at a stop: the count where the stall is noticed, and where it stands.
    void run(int dir, double blind, double *noticed, double *stands) {
        const double from = place + off, way = dir > 0 ? T - place : place;
        if (stray > 0) {                                             // a stall called on the way
            const double at = blind - std::log(u(1e-12, 1)) / stray;
            if (at < way) { place += dir * at; *noticed = *stands = from + dir * at; return; }
        }
        double n = u(32, 128) + late;                                // pushed before it is noticed
        while (u(0, 1) > q) n += 128;
        if (blind > way) n = std::max(n, blind - way + u(0, 128));
        *noticed = from + dir * (way + n);
        *stands  = *noticed + dir * u(0, 20);
        double e = u(-64, 64);                                       // from the stop itself
        if (bounce > 0) while (u(0, 1) < bounce) e += 128;
        place = dir > 0 ? T - e : e;
        off = *stands - place;
    }
    void moveTo(double count) { place = std::min(std::max(count - off, 0.0), T); }
};

// One find: the far limit less the far stop, as places on the axis; how much of the
// travel is missing; -1 in *kind if it gave up, -2 if it could not be told.
static bool find(Axis &a, double inset, int crossings, int late_max, double run_up, double *over, double *lost, int *runs) {
    LimitPlan p; lf_begin(&p, false, (uint8_t)crossings, late_max);
    a.place = a.u(0, a.T); a.off = a.u(-1e4, 1e4);
    const double blind = run_up - 1000;
    for (;;) {
        double n, s; a.run(p.far_end ? 1 : -1, blind, &n, &s);
        LfRun run; int32_t past; const bool far = p.far_end;
        const LfNext next = lf_stalled(&p, (int32_t)std::lround(n), (int32_t)std::lround(s), &run, &past);
        if (next == LF_LOST) return false;
        if (next == LF_DONE) break;
        if (next == LF_AGAIN) a.moveTo(far ? p.stands - run_up : p.stands + run_up);
    }
    int32_t t, off; if (!lf_travel(&p, &t, &off) || t - 2 * inset < 200) return false;
    *runs = p.runs;
    *over = t - inset + a.place - a.T;                               // the count is 0 where it stands now
    *lost = a.T - t;
    return true;
}
// As it was before: one run at each stop.
static double old(Axis &a, double inset, double run_up) {
    a.place = a.u(0, a.T); a.off = 0; double n, s;
    a.run(-1, run_up - 1000, &n, &s); a.off = -a.place;               // this is 0
    a.run(+1, run_up - 1000, &n, &s); const double limit = n - inset;
    a.moveTo(s - 20000); a.run(-1, run_up - 1000, &n, &s);             // then homed
    return limit + a.place - a.T;
}
static int chance(char **v) {
    Axis a; a.rng.seed(atoi(v[2])); const int N = atoi(v[3]); a.T = atof(v[4]); const double inset = atof(v[5]); const int crossings = atoi(v[6]), late_max = atoi(v[7]); const double run_up = atof(v[8]);
    a.q = atof(v[9]); a.late = atof(v[10]); a.bounce = atof(v[11]); a.stray = atof(v[12]);
    int in = 0, none = 0, was = 0; long runs = 0; double worst = -1e9; std::vector<double> lost;
    for (int i = 0; i < N; i++) {
        double over, l; int r;
        if (!find(a, inset, crossings, late_max, run_up, &over, &l, &r)) { none++; continue; }
        in += over > 64; worst = std::max(worst, over); lost.push_back(l); runs += r;     // 64: from there on the motor slips
    }
    for (int i = 0; i < N; i++) was += old(a, inset, run_up) > 64;
    std::sort(lost.begin(), lost.end());
    const size_t k = lost.size();
    printf("{\"n\":%d,\"in\":%d,\"none\":%d,\"was\":%d,\"worst\":%.0f,\"mid\":%.0f,\"p99\":%.0f,\"runs\":%.2f}\n", N, in, none, was, worst, k ? lost[k / 2] : 0, k ? lost[k * 99 / 100] : 0, k ? runs / (double)k : 0);
    return 0;
}
int main(int c, char **v) { return c > 1 && v[1][0] == 'c' ? chance(v) : steps(); }
'''

ARRIVED, AGREES, LATE, PASSED, SHORT = 1, 2, 3, 4, 5
AGAIN, CROSS, DONE, LOST = 0, 1, 2, 3

TMP = pathlib.Path(tempfile.mkdtemp(prefix="limitplan-"))
try:
    (TMP / "main.cpp").write_text(MAIN)
    r = subprocess.run([CXX, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", str(SHARED), str(TMP / "main.cpp"), "-o", str(TMP / "plan")],
                       capture_output=True, text=True)
    assert r.returncode == 0, "limit_find.h does not compile cleanly:\n" + r.stderr[:2000]

    def steps(text):
        r = subprocess.run([str(TMP / "plan")], input=text, capture_output=True, text=True, check=True)
        return [json.loads(line) for line in r.stdout.splitlines()][1:]          # without "begun"

    # ── step by step ─────────────────────────────────────────────────────────
    # A driver that notices at once.  The slider's travel is 10000 steps.
    got = steps("b 0 2 8192  s -60 -70  s -90 -100  s 10000 10010  s 10050 10060  s 100 90  s 40 30  t")
    assert got[0] == [ARRIVED, AGAIN, 0, 0, 0], f"the first stall: {got[0]}"
    assert got[1] == [AGREES, CROSS, 20, 1, 1], f"the home stop touched again, 20 steps on: {got[1]}"
    assert got[2][:3] == [ARRIVED, AGAIN, 0], f"the far stop: {got[2]}"
    assert got[3] == [AGREES, CROSS, 40, 2, 0], f"the far stop touched again: {got[3]}"
    assert got[5][:2] == [AGREES, DONE], f"two crossings and every touch prompt, and it goes on: {got[5]}"
    # There 10000 - -100, back 10060 - 100: the shorter is the travel.
    assert got[6] == [1, 9960, 0, 140], f"the travel from two crossings: {got[6]}"

    got = steps("b 1 2 8192  s -500 -510  s -540 -545")
    assert got[1][:2] == [AGREES, DONE], f"homing goes on after its stop was touched twice: {got[1]}"
    # If a stall may have been none, two of those can agree by chance.  A find's way
    # across would tell; a homing has none, and touches its stop once more.
    got = steps("b 1 0 8192  s 0 0  d  s 0 0  s 0 0")
    assert [g[1] for g in got] == [AGAIN, AGAIN, DONE], f"homing, when stalls may have been none: {got}"
    got = steps("b 0 2 8192  s 0 0  d  s 0 0")
    assert [g[1] for g in got] == [AGAIN, CROSS], f"a find, when stalls may have been none: {got}"

    # A travel that is hardly longer than the run-up to a stop is not to be believed.
    got = [g[0] for g in steps("b 0 2 8192  r 3140 2500  r 3139 2500  r 2500 2500  r 0 2500  r 17990 7316")]
    assert got == [1, 0, 0, 0, 1], f"was there room for a run-up of 2500 steps in 3140, 3139, 2500 and none, and for one of 7316 in 17990: {got}"

    # The far stop noticed 700 steps late, and 500 the next time: two crossings more.
    # The first came out 710 longer than the shortest, and that comes off: an arrival
    # can be as late as that.
    got = steps("b 0 2 8192  s 0 0  s 0 0  s 10700 10700  s 11200 11200  s 11230 11230  s 1240 1240  s 1240 1240  "
                "s 11240 11240  s 11240 11240  s 1250 1250  s 1250 1250  t")
    assert got[3][:2] == [LATE, AGAIN], f"a touch 500 steps past the last is late, and the stop is touched again: {got[3]}"
    assert got[4][:2] == [AGREES, CROSS], f"{got[4]}"
    assert got[6][:2] == [AGREES, CROSS], f"a touch was late, and it still makes do with two crossings: {got[6]}"
    assert got[10][:2] == [AGREES, DONE], f"after four crossings: {got[10]}"
    assert got[11][:3] == [1, 9990 - 710, 710], f"the travel, less how late an arrival was: {got[11]}"
    # Also when the two crossings come out alike.
    got = steps("b 0 2 8192  s 0 0  s 0 0  s 10000 10000  s 10500 10500  s 10500 10500  s 500 500  s 500 500")
    assert got[6][:2] == [AGREES, CROSS], f"a touch was late, and two crossings that are alike do for it: {got[6]}"
    # A touch later than they differ, and that comes off.
    got = steps("b 0 2 8192  s 0 0  s 0 0  s 10100 10100  s 10900 10900  s 10900 10900  s 900 900  s 900 900  "
                "s 10900 10900  s 10900 10900  s 900 900  s 900 900  t")
    assert got[11][:3] == [1, 10000 - 800, 800], f"the travel, less how late a touch was: {got[11]}"
    # Every touch prompt, and yet one crossing is 700 longer than the other: its far
    # stop was noticed late.  Two more, and that comes off as well.
    got = steps("b 0 2 8192  s 0 0  s 0 0  s 10700 10700  s 10710 10710  s 710 710  s 710 710  "
                "s 10710 10710  s 10710 10710  s 710 710  s 710 710  t")
    assert got[5][:2] == [AGREES, CROSS], f"two crossings that differ by 700, and it is content: {got[5]}"
    assert got[9][:2] == [AGREES, DONE] and got[10][:3] == [1, 10000 - 700, 700], f"the travel, less what the crossings differ by: {got[10]}"

    # Two crossings do only while the driver has noticed the first slip at every touch.  Two
    # slips late at one, or crossings that differ by two, and it may have been at both
    # arrivals, by a lot more: two crossings more.
    for text, what in (("s 0 0  s 0 0  s 10000 10000  s 10190 10190  s 190 190  s 190 190", DONE),
                       ("s 0 0  s 0 0  s 10000 10000  s 10000 10000  s -190 -190  s -190 -190", DONE),
                       ("s 0 0  s 0 0  s 10000 10000  s 10200 10200  s 200 200  s 200 200", CROSS),
                       ("s 0 0  s 0 0  s 10000 10000  s 10000 10000  s -200 -200  s -200 -200", CROSS)):
        got = steps("b 0 2 8192  " + text)
        assert [g[0] for g in got] == [ARRIVED, AGREES] * 3 and got[-1][1] == what, f"after two crossings, '{text}': {got[-1]}, not {what}"

    # One odd run: a stall just short of the far stop, and everything else agrees, as
    # nearly as a driver that notices the first slip can: a slip, and some.  Nothing was
    # late, so nothing comes off.
    got = steps("b 0 2 8192  s 0 0  s -140 -140  s 8860 8860  s 9860 9860  s 10000 10000  s 0 0  s -140 -140  "
                "s 9860 9860  s 10000 10000  s 0 0  s -140 -140  t")
    assert got[3][:2] == [LATE, AGAIN], f"{got[3]}"
    assert got[11][:3] == [1, 10000, 0], f"a stall just short of a stop, read as a late one, costs travel: {got[11]}"

    # A driver that is late now and then can make it look like that.  Three arrivals 512
    # to 640 late, and one at once with the touch after it 512 late: that is not one odd
    # run, for another touch was past the last by two lots, or the crossings differ by it.
    # What an arrival can be late by comes off, as ever.
    got = steps("b 0 2 8192  s 0 0  s 0 0  s 10640 10640  s 10896 10896  s 896 896  s 384 384  s 256 256  "
                "s 10768 10768  s 10896 10896  s 384 384  s 256 256  t")
    assert [g[0] for g in got[:11]] == [ARRIVED, AGREES, ARRIVED, AGREES, ARRIVED, LATE, AGREES, ARRIVED, AGREES, ARRIVED, AGREES], f"{got}"
    assert got[11][:3] == [1, 10000 - 640, 640], f"a driver that was two slips late at one touch is taken to have been prompt at all but one: {got[11]}"
    # Nor if another touch was two lots short of the last one.
    got = steps("b 0 2 8192  s 0 0  s 256 256  s 9256 9256  s 10256 10256  s 10256 10256  s 256 256  s 256 256  "
                "s 10256 10256  s 10256 10256  s 256 256  s 256 256  t")
    assert got[11][:3] == [1, 9000 - 1000, 1000], f"a touch two slips short of the last one is taken for a prompt one: {got[11]}"
    got = steps("b 0 2 8192  s 0 0  s 0 0  s 10256 10256  s 10384 10384  s 384 384  s -128 -128  s -256 -256  "
                "s 10256 10256  s 10384 10384  s -128 -128  s -256 -256  t")
    assert got[11][:3] == [1, 10000 - 512, 512], f"crossings that differ by two lots once one touch is read as a false stall are taken to agree: {got[11]}"

    # A stall mid-way is passed; the next one is the arrival.
    got = steps("b 0 2 1000  s 0 0  s 0 0  s 4000 4000  s 10000 10000  s 10000 10000  s 0 0  s 0 0  s 10000 10000  s 10000 10000  s 0 0  s 0 0  t")
    assert got[3][:3] == [PASSED, AGAIN, 6000], f"a stall 6000 steps before the stop is taken for it: {got[3]}"
    assert got[11][:3] == [1, 10000, 0], f"the travel is measured to a stall on the way: {got[11]}"
    # And one short of a stop already touched is no news of it.
    got = steps("b 0 2 1000  s 0 0  s 2000 2000  s 10 10")
    assert got[1][0] == SHORT and got[1][1] == AGAIN, f"a stall 2000 steps short of the stop: {got[1]}"
    assert got[2][:2] == [AGREES, CROSS], f"{got[2]}"
    got = steps("b 0 2 1000  s 0 0" + "  s 2000 2000" * 7)
    assert [g[1] for g in got[1:]] == [AGAIN] * 6 + [LOST], f"it never gives up on stalls that are no stop: {got}"
    # As many as that at ONE stop, not in all.
    got = steps("b 0 2 1000  s 0 0" + "  s 2000 2000" * 4 + "  s 0 0  s 10000 10000" + "  s 5000 5000" * 4 + "  s 10000 10000")
    assert [g[1] for g in got] == [AGAIN] * 5 + [CROSS] + [AGAIN] * 5 + [CROSS], f"four stalls on the way to each stop, and it gives up: {got}"
    # A touch that comes late every time: the stop has been touched often enough.
    got = steps("b 0 2 8192  s 0 0  s -2000 -2000  s -4000 -4000  s -6000 -6000")
    assert [g[1] for g in got] == [AGAIN, AGAIN, AGAIN, CROSS], f"touches that keep coming late: {got}"
    # Stops passed AND others late: which was which cannot be told, and it says so.
    got = steps("b 0 2 1000  s 0 0  s 0 0  s 4000 4000  s 10000 10000  s 10500 10500  s 11000 11000  s 11000 11000  "
                "s 1000 1000  s 1000 1000  s 11000 11000  s 11000 11000  s 1000 1000  s 1000 1000  t")
    assert got[-1][0] == 0, f"late stops and false ones together, and it still names a travel: {got[-1]}"
    print("1. step by step: a stop is touched until two touches agree, late touches\n"
          "   cost travel, stalls on the way are passed   OK")

    # ── broken off part-way ──────────────────────────────────────────────────
    def home(text, how="h"):
        return steps("b 0 2 8192  " + text + "  " + how)[-1]
    assert home("")[0] == 0, "it knows the home stop before it has touched any"
    assert home("s -500 -510") == [1, -510, 1], "at the home stop"
    assert home("s -500 -510  s -505 -508") == [1, -508, 1], "on the way to the far stop"
    assert home("s 0 0  s 0 0  s 10000 10010") == [1, 10, 1], "at the far stop"
    assert home("s 0 0  s 0 0  s 10000 10010  s 10030 10040") == [1, 40, 1], "on the way back"
    got = home("s 0 0  s 0 0  s 10000 10010  s 10900 10900")
    assert got[2] == 0, "after a late touch the count is out by an amount nobody knows, and it says all is well"
    # With limits from before that have the far stop at 10000: it is no further away than
    # that, so what is over was a late touch.  Nearer it may be.  Home itself has nothing
    # to do with them.
    for text, at in (("s 0 0  s 0 0  s 10300 10310", 310), ("s 0 0  s 0 0  s 9900 9910", 10), ("s 0 0  s 0 0  s 10300 10310  s 10330 10350", 350),
                     ("s 0 0  s 0 0  s 10300 10310  s 10330 10350  s 340 330", 330), ("s -500 -510", -510)):
        got = home(text, "H 10000")
        assert got == [1, at, 1], f"where the home stop is, by limits that have the far one at 10000, after '{text}': {got}, not at {at}"
    # And how far it was across, by what it has seen so far: the shortest.
    ones = lambda text: [g[0] for g in steps(text) if len(g) == 1 and g[0] != "begun"]
    got = ones("b 0 2 8192  c  s 0 0  c  s 0 0  c  s 10700 10700  c  s 10710 10710  c  s 510 510  c  s 510 510  c  s 10900 10900  c  s 10900 10900  c  s 900 900  c")
    assert got == [0, 0, 0, 10700, 10700, 10200, 10200, 10200, 10200, 10000], f"the shortest crossing so far, after each run: {got}"
    # Do limits from before still fit, that have the far stop at 10000?  Not when it is
    # nearer.  When it seems further away it was noticed late.  That is no matter once
    # home has been touched again; until then home is known by nothing else.
    fits = "f 10000  f 9680  f 9679  f 10320  f 10321"
    for text, want in (("", [1, 1, 1, 1, 1]), ("s 0 0", [1, 1, 1, 1, 1]),                     # nothing crossed yet
                       ("s 0 0  s 0 0", [1, 1, 1, 1, 1]),
                       ("s 0 0  s 0 0  s 10000 10000", [1, 1, 0, 1, 0]),                      # at the far stop
                       ("s 0 0  s 0 0  s 10000 10000  s 10000 10000", [1, 1, 0, 1, 0]),       # on the way home
                       ("s 0 0  s 0 0  s 10000 10000  s 10000 10000  s 0 0", [1, 1, 1, 1, 0]),    # home again
                       ("s 0 0  s 0 0  s 10700 10700  s 10700 10700  s 700 700", [1, 1, 1, 1, 0]),
                       ("s 0 0  s 0 0  s 10700 10700  s 10700 10700", [0, 0, 0, 0, 0])):
        got = ones("b 0 2 8192  " + text + "  " + fits)
        assert got == want, f"limits with the far stop at 10000, 9680, 9679, 10320, 10321, after '{text}': do they fit: {got}, not {want}"
    # Is home sure to be where it was touched?  Two touches are wanted, three when stalls
    # may have been none; and once the way across is known that tells.
    for text, want in (("b 0 2 8192  k  s 0 0  k  s 0 0  k  s 10000 10000  k", [0, 0, 1, 1]),
                       ("b 0 2 8192  s 0 0  d  s 0 0  k  s 10000 10000  k  s 10000 10000  k", [0, 1, 1]),
                       ("b 1 0 8192  k  s 0 0  k  s 0 0  k", [0, 0, 1]),
                       ("b 1 0 8192  s 0 0  d  s 0 0  k  s 0 0  k", [0, 1])):
        got = ones(text)
        assert got == want, f"is home sure to be where it was touched, '{text}': {got}, not {want}"
    print("2. broken off part-way it still knows where the home stop is in the count   OK")

    # ── by chance ────────────────────────────────────────────────────────────
    N = 24000
    ZOOM, SLIDER = ("zoom", 17990, 400, 4, 4096, 2500), ("slider", 205500, 1900, 2, 8192, 4900)
    #            notices at each lot, always so late, bounces off, a false stall every
    CASES = {
        "at once":                          (0.98, 0, 0, 0),
        "at every second slip":             (1 / 2, 0, 0, 0),
        "at every third":                   (1 / 3, 0, 0, 0),
        "at every sixth":                   (1 / 6, 0, 0, 0),
        "at every sixteenth":               (1 / 16, 0, 0, 0),
        "at every sixtieth":                (1 / 60, 0, 0, 0),
        "always 2000 steps late":           (0.6, 2000, 0, 0),
        "at once, and bounces off":         (0.9, 0, 0.1, 0),
        "at once, with a false stall now and then":  (0.98, 0, 0, 1 / 200000),
        "at every third, with false stalls too":     (1 / 3, 0, 0, 1 / 50000),
    }
    PARTS = 4

    def chance(job):
        (_, travel, inset, crossings, late_max, run_up), driver, seed = job
        r = subprocess.run([str(TMP / "plan"), "c", *map(str, (seed, N // PARTS, travel, inset, crossings, late_max, run_up, *driver))],
                           capture_output=True, text=True, check=True)
        return json.loads(r.stdout)

    jobs = [(axis, driver, 100 * i + s) for axis in (ZOOM, SLIDER) for i, driver in enumerate(CASES.values()) for s in range(PARTS)]
    with ThreadPoolExecutor(6) as pool:
        out = list(pool.map(chance, jobs))
    res = {}
    for k in range(0, len(out), PARTS):
        axis, driver, _ = jobs[k]
        name = (axis[0], list(CASES)[list(CASES.values()).index(driver)])
        g = out[k:k + PARTS]
        res[name] = {"in": sum(x["in"] for x in g) / N, "none": sum(x["none"] for x in g) / N, "was": sum(x["was"] for x in g) / N,
                     "worst": max(x["worst"] for x in g), "mid": sum(x["mid"] for x in g) / PARTS, "p99": max(x["p99"] for x in g), "runs": sum(x["runs"] for x in g) / PARTS}
    for (axis, name), d in res.items():
        print(f"     {axis:7s} notices {name:42s} into the stop {100 * d['in']:6.3f} % (was {100 * d['was']:5.1f} %)  gives away {d['mid']:6.0f} steps  no limits {100 * d['none']:5.1f} %  {d['runs']:4.1f} runs")
    for (axis, name), d in res.items():
        assert d["in"] <= 0.001, f"{axis}, a driver that notices {name}: the far limit is into its stop in {100 * d['in']:.2f} % of the finds"
    for axis in ("zoom", "slider"):
        d = res[axis, "at once"]
        assert d["in"] == 0 and d["none"] == 0, f"{axis}: a driver that notices at once: {d}"
        assert abs(d["mid"]) < 128 and d["p99"] < 256, f"{axis}: a driver that notices at once, and the find gives away {d['mid']:.0f} steps of travel, {d['p99']:.0f} at worst"
        assert res[axis, "always 2000 steps late"]["none"] < 0.01, f"{axis}: a driver that is late every time gets no limits: {res[axis, 'always 2000 steps late']}"
        assert res[axis, "at every sixth"]["none"] < 0.05, f"{axis}: {res[axis, 'at every sixth']}"
        assert res[axis, "at every sixtieth"]["none"] > 0.9, f"{axis}: a driver that hardly ever notices still gets limits: {res[axis, 'at every sixtieth']}"
    # The model has to show the fault it is there for.
    assert res["zoom", "at every third"]["was"] > 0.2, f"measured as before, the zoom's limits are fine in this model: {res['zoom', 'at every third']}"
    assert res["slider", "at every sixteenth"]["was"] > 0.2, f"measured as before, the slider's limits are fine in this model: {res['slider', 'at every sixteenth']}"
    print("3. thousands of finds with each: no far limit into its stop, hardly any travel\n"
          "   lost to a driver that notices at once, no limits from one that hardly ever does   OK")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
