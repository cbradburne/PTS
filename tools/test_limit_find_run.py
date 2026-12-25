"""Find Limits and Home, run from one end stop to the other.

This runs the mount's own motion code, over both step libraries, on an axis with
an end stop at each end (Stops in mount_motion_rig.py).  There the motor pushes on
without getting anywhere, loses steps, and its driver raises the stall pin.  With
and without a pass of loop() now and then that takes 45 ms.  What a driver that
notices late does to it is test_limit_find_late.py's.

  a find        to both ends and back; the limits it stores are the ends less the
                back-off and the margin; it stops dead on a stall, tells of every
                run, and says it is done once the axis stands
  a slow loop   does not matter to where a stall is taken to be
  homing        goes to the home stop and leaves the limits alone; after a
                restart, which forgets that end's margin, it puts that back
  both          leave the axis inside its limits, where a stick would have
                stopped it: a shot stored there is found again, after another
                find too, and a run to an end gets there.  Both used to leave it
                outside them, against the far stop or 300 steps off the near one,
                and a recall came back to the limit instead: 11.9 mm short, on
                the bench mount on 2026-12-22
  afterwards    a recall reaches both limits and never an end stop, homed again or
                not
  the speed     is a setting, and at any speed a stall is looked for before the
                stop comes
  meanwhile     nothing else sets anything going: jogs, recalls, nudges, slides
  the report    how many runs, what came late and by how much, what was taken off for
                it, and how low the load read while the axis turned freely, on any run.
                Broken off, it counts the crossings that were finished
  no stall      gives up at the zoom's travel cap, or at the time limit, comes to
                rest and has no limits rather than wrong ones
  no room       two ends with nothing left between their margins are no limits
  the driver    has its reduced current and StallGuard for as long as it takes and
                no longer.  Its library never uses the wire while an answer is on its
                way.  One that does not answer the quick question is asked the slow way,
                every 50 ms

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

ZOOM_MARGIN = int(re.search(r"LIMIT_SAFETY_MARGIN\[4\] = \{(.*?)\};", re.sub(r"//.*", "", CPP), re.S).group(1).split(",")[3])

MAIN = r'''
#include "stops.h"
static Stops *g_it;
static int   g_calls, g_early; static int32_t g_min, g_max;
static std::vector<LimitRunReport> g_runs; static int g_moving, g_out, g_clashes;
static int g_sleeps[20]; static double g_freely[20];                 // by run: slips the driver sleeps through, and its load reading
static void next(int run) { if (run < 20) { g_it->sleeps = g_sleeps[run]; g_it->freely = g_freely[run] ? g_freely[run] : 200; } }
static void found(Axis, int32_t lo, int32_t hi) { g_calls++; g_min = lo; g_max = hi; g_early += g_it->turning(); }
static void ran(const LimitRunReport &r) { next(r.run + 1); g_runs.push_back(r); g_moving += g_it->turning(); g_out = std::max(g_out, abs(r.noticed - g_it->slippedAt * g_it->out)); }
static double GAP = 0;
static const Axis AXIS_[3] = {AXIS_SLIDER, AXIS_ZOOM, AXIS_ZOOM};
static const char *WHAT[3] = {"slider", "zoom", "inverted zoom"};
static const double TRAVEL[3] = {64000, 17990, 17990};              // 400 mm; the bench lens

struct Mount : Stops {
    int k;
    Mount(int k_, double travel = 0) : Stops(AXIS_[k_], travel ? travel : TRAVEL[k_], (travel ? travel : TRAVEL[k_]) / 2, k_ == 2), k(k_) {
        gap = GAP; g_it = this; next(1); g_calls = g_early = g_moving = g_out = 0; g_min = g_max = 1; g_runs.clear(); m->onLimitRun(ran);
    }
    ~Mount() { g_clashes += clashes; }
    void say(const std::string &name, double took) {
        const LimitFindReport &r = m->limitFindReport();
        printf("{\"name\":\"%s: %s\",\"took\":%.2f,\"state\":%d,\"turning\":%d,\"calls\":%d,\"min\":%d,\"max\":%d,\"known\":%d,\"lo\":%d,\"hi\":%d,\"at\":%d,\"place\":%.1f,\"nearRoom\":%.1f,\"farRoom\":%.1f,\"nearest\":%.1f,\"pushed\":%.0f,\"early\":%d,\"failed\":%d,\"mA\":%d,\"cool\":%u,",
               WHAT[k], name.c_str(), took, (int)m->getState(), m->movingMask(), g_calls, g_min, g_max, m->hasLimits((Axis)ax), m->getMinLimit((Axis)ax), m->getMaxLimit((Axis)ax), here()[ax], field(), nearRoom(), farRoom(), nearest, most, g_early, m->limitFindFailed(), m->_tmc[ax]->milliamps, m->_tmc[ax]->coolthrs);
        printf("\"threshold\":%d,\"result\":%d,\"speed\":%d,\"crossings\":%d,\"runs\":%d,\"late\":%d,\"strays\":%d,\"latest\":%d,\"off\":%d,\"spread\":%d,\"legs\":[[%d,%u,%d,%d,%d],[%d,%u,%d,%d,%d]],\"told\":%d,\"movingWhenTold\":%d,\"others\":[",
               r.threshold, r.result, r.speed, r.crossings, r.runs, r.late, r.strays, r.latest, r.taken_off, r.spread, r.leg[0].outcome, r.leg[0].travelled, r.leg[0].sg_lowest, r.leg[0].sg_last, r.leg[0].trip, r.leg[1].outcome, r.leg[1].travelled, r.leg[1].sg_lowest, r.leg[1].sg_last, r.leg[1].trip, (int)g_runs.size(), g_moving);
        for (int i = 0, n = 0; i < 4; i++) if (i != ax) printf("%s%.4f", n++ ? "," : "", at(i));
        printf("]}\n");
        look();
    }
    void value(const std::string &name, double v) { printf("{\"name\":\"%s: %s\",\"v\":%.3f}\n", WHAT[k], name.c_str(), v); }
    // Recall the shot: how many steps out, all together.
    double again(const std::array<int32_t, 4> &shot) {
        m->moveTo(shot[0], shot[1], shot[2], shot[3], 4, 4);
        if (finish(60) < 0) return 1e9;
        double out = 0; for (int i = 0; i < 4; i++) out += abs(here()[i] - shot[i]);
        return out;
    }
    // Go and look at something else first.
    double back() {
        const auto shot = here();
        const int32_t mid = (m->getMinLimit((Axis)ax) + m->getMaxLimit((Axis)ax)) / 2;
        m->moveTo(shot[0] + 90000, shot[1] - 40000, ax == 2 ? mid : 9000, ax == 3 ? mid : 900, 4, 4); finish(60);
        return again(shot);
    }
};

int main(int, char **argv) {
    GAP = atof(argv[1]); const int k = atoi(argv[2]); const Axis a = AXIS_[k];
    {   Mount r(k);
        r.m->findLimits(a, found); double t = r.finish(300); r.say("find", t);
        for (size_t i = 0; i < g_runs.size(); i++) {
            const LimitRunReport &g = g_runs[i];
            printf("{\"name\":\"%s: run %d\",\"run\":%d,\"flags\":%d,\"kind\":%d,\"outcome\":%d,\"crossing\":%d,\"speed\":%d,\"trip\":%d,\"from\":%d,\"armed\":%d,\"noticed\":%d,\"stands\":%d,\"past\":%d,\"low\":%d,\"mean\":%d,\"lost\":%d,\"traceFrom\":%d,\"trace\":[",
                   WHAT[k], (int)i, g.run, g.flags, g.kind, g.outcome, g.crossing, g.speed, g.trip, g.from, g.armed, g.noticed, g.stands, g.past, g.sg_lowest, g.sg_mean, g.sg_lost, g.trace_from);
            for (int j = 0; j < g.n_trace; j++) printf("%s%d", j ? "," : "", g.trace[j]);
            printf("]}\n");
        }
        for (int homed = 0; homed < 2; homed++) {
            const std::string after = homed ? ", homed" : "";
            if (homed) {
                g_runs.clear(); r.m->findHome(a, found); t = r.finish(120); r.say("home", t);
                int said = 0; for (const LimitRunReport &g : g_runs) said += (g.flags & LIMIT_RUN_HOMING) != 0;
                r.value("runs told of as a homing's", said);
            }
            for (int e = 0; e < 2; e++) { r.runTo(e); r.say((e ? "to the far limit" : "to the near limit") + after, 0); }
        }
    }
    // Shots stored where a find and a homing leave the axis.
    for (int home = 0; home < 2; home++) {
        const std::string by = home ? "after homing, " : "after a find, ";
        Mount r(k);
        r.m->findLimits(a, found); r.finish(300);
        if (home) { r.m->findHome(a, found); r.finish(120); }
        const auto shot = r.here();
        r.value(by + "a shot", r.back());
        r.m->findLimits(a, found); r.finish(300);                    // found anew, and never twice quite the same
        r.value(by + "the shot after another find", r.again(shot));
    }
    {   Mount r(k);                                                  // power-up: the sketch restores 0 and the far end
        const int32_t far = (int32_t)r.T - 2500;
        k == 2 ? r.m->setLimits(a, -far, 0) : r.m->setLimits(a, 0, far);
        r.m->findHome(a, found); double t = r.finish(120); r.say("home after a restart", t);
        r.runTo(false); r.say("home after a restart, a run to the near end", 0);
    }
    {   Mount r(k);                                                  // the same, and it stands near its far stop
        const int32_t far = (int32_t)r.T - 2500; const double from = r.T - 900; r.stand(from, 0);
        k == 2 ? r.m->setLimits(a, -far, 0) : r.m->setLimits(a, 0, far);
        double top = 0; r.m->findHome(a, found); const double t = r.finish(200, [&] { top = std::max(top, r.field()); });
        r.say("home after a restart at the far end", t); r.value("... sets off for the far stop", top - from);
        r.m->findHome(a, found); r.say("home once more, from beside its stop", r.finish(120));
    }
    {   Mount r(k);                                                  // never found
        r.m->findHome(a, found); const double t = r.finish(120); r.say("home, no limits", t);
    }
    {   Mount r(k); k == 2 ? r.m->setLimits(a, -100, -500) : r.m->setLimits(a, 500, 100);       // as an old find could store them
        r.m->findHome(a, found); const double t = r.finish(120); r.say("home, limits the wrong way round", t);
    }
    {   Mount r(k); int j = 0;
        r.m->findLimits(a, found);
        const double t = r.finish(300, [&] {                         // all the while, everything else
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
        r.say("find, commands meanwhile", t);
    }
    {   Mount r(k); r.recall(60, 20, 200, 2000, 4); r.run(0.5);
        r.m->findLimits(a, found); const bool stood = !(r.m->movingMask() & ~(1 << a)); const double t = r.finish(300); r.say("find during a recall", stood ? t : -2);
    }
    for (int brief = 0; brief < 2; brief++) {                        // nearly every pass of loop() is a slow one
        const std::string by = brief ? ", its pin up for 8 ms" : ", its pin up";
        Mount r(k); r.gap = 0.045; r.gapEvery = 0.05; r.pulse = brief ? 0.008 : 0;
        int had[4], others = 0; for (int i = 0; i < 4; i++) had[i] = r.m->_tmc[i]->refreshed;
        r.m->findLimits(a, found); const double t = r.finish(300);
        r.value("runs" + by, t < 0 ? -1 : (double)g_runs.size()); r.value("a stall's place" + by, g_out);
        for (int i = 0; i < 4; i++) if (i != a) others += r.m->_tmc[i]->refreshed - had[i];
        r.value("refreshes of the others" + by, others); r.value("refreshes of its own" + by, (r.m->_tmc[a]->refreshed - had[a]) / (t / 2));
    }
    {   Mount r(k); r.q = 0;                                         // the driver never notices
        r.m->findLimits(a, found);
        r.run(1); r.value("mA while it runs", r.m->_tmc[a]->milliamps);
        if (a == AXIS_SLIDER) { r.run(20); r.m->_lf_start_ms -= 2000000; }      // the time limit, without the wait
        const double t = r.finish(60); r.say("no stall", t);
    }
    {   Mount r(k); g_sleeps[3] = 5; g_sleeps[6] = 3; g_freely[5] = 150;     // two stops noticed late, and one run that went hard
        r.m->findLimits(a, found); const double t = r.finish(300); r.say("find, late twice", t);
        g_sleeps[3] = g_sleeps[6] = 0; g_freely[5] = 0;
    }
    {   Mount r(k); r.m->findLimits(a, found); while (r.m->_lf_plan.crossing < 2) r.pass();
        r.run(1); r.m->emergencyStop(); r.say("E-STOP on the second crossing", 0);
    }
    {   Mount r(k); r.answers = false;                               // the driver does not answer the quick question
        r.m->findLimits(a, found); const double t = r.finish(300); r.say("find, asked the slow way", t);
        double run = 0; for (const LimitRunReport &g : g_runs) run += abs(g.stands - g.from) / (double)r.m->_lf_speed;
        r.value("asked a second", r.m->_tmc[a]->asked / run);
        int slow = 0, lost = 0; for (const LimitRunReport &g : g_runs) { slow += (g.flags & LIMIT_RUN_SLOW_READS) != 0; lost = std::max<int>(lost, g.sg_lost); }
        r.value("runs told of as read slowly", slow); r.value("questions lost", lost);
    }
    // Slow, as it was, and fast.
    const int speeds[2][3] = {{10, 25, 50}, {90, 360, 900}};
    for (int i = 0; i < 3; i++) {
        Mount r(k); const int v = speeds[a == AXIS_ZOOM][i];
        r.m->setFindSpeed(a, (uint16_t)v); r.m->findLimits(a, found);
        double top = 0; const double t = r.finish(900, [&] { if (r.finding()) top = std::max(top, std::fabs(r.now(a))); });
        int32_t least = 1 << 30;                                     // watched before it got to a stop it knew
        for (size_t j = 1; j < g_runs.size(); j++) if (g_runs[j].kind == LF_RUN_AGREES) least = std::min(least, abs(g_runs[j].noticed - g_runs[j].armed) - abs(g_runs[j].past));
        r.say("find at " + std::to_string(i), t); r.value("top speed at " + std::to_string(i), top); r.value("watched at " + std::to_string(i), least);
    }
    // The driver calls a stall too soon, and the ends come out close together.
    if (k == 0) for (int mm : {30, 11}) {
        Mount r(k, mm == 30 ? 9000 : 6300); r.m->setSliderEndMarginMm(mm == 30 ? 30 : 17);
        r.m->findLimits(a, found); const double t = r.finish(100); r.say(mm == 30 ? "no room" : "little room", t);
    }
    printf("{\"name\":\"%s: clashes\",\"v\":%d}\n", WHAT[k], g_clashes);
}
'''


def check(got, name, gap):
    travel, inset, sign, v = {"slider": (64000, 300 + 1600, 1, 4000), "zoom": (17990, 300 + ZOOM_MARGIN, 1, 3200),
                              "inverted zoom": (17990, 300 + ZOOM_MARGIN, -1, 3200)}[name]
    # Steps the motor pushes before it is noticed at the first slip and stopped.
    push = 64 + v * (0.005 + gap)

    def at_rest(what):
        d = got[f"{name}: {what}"]
        assert d["took"] >= 0 and not d["turning"] and d["state"] == 0, f"{name}, {what}: it does not end at rest: {d}"
        assert (d["mA"], d["cool"]) == ({"slider": 3000}.get(name, 1300), 0), f"{name}, {what}: the driver is left at {d['mA']} mA, StallGuard on: {d['cool'] != 0}"
        return d

    def inside(d, what):
        # As near to the home end as a stick held towards it gets.
        want = d["lo"] + 300 if sign > 0 else d["hi"] - 300
        assert d["at"] == want, f"{name}, {what}: leaves it at {d['at']}, not {want}; its limits are {d['lo']}..{d['hi']}"
        assert d["early"] == 0, f"{name}, {what}: says it is done while the axis still turns"

    for what in ("find", "find, commands meanwhile", "find during a recall"):
        d = at_rest(what)
        inside(d, what)
        assert d["calls"] == 1 and d["known"] == 1 and d["result"] == 0, f"{name}, {what}: reported {d['calls']} times, limits known: {d['known']}, result {d['result']}"
        assert (d["min"], d["max"]) == (d["lo"], d["hi"]), f"{name}, {what}: reported {d['min']}..{d['max']}, stored {d['lo']}..{d['hi']}"
        near = d["lo"] if sign > 0 else -d["hi"]
        assert near == inset, f"{name}, {what}: the limit at the home end is {near} steps from it, not {inset}"
        assert abs(d["nearRoom"] - inset) <= 66 + v * gap, f"{name}, {what}: the near limit is {d['nearRoom']:.0f} steps off its stop, not {inset}"
        assert abs(d["farRoom"] - inset) <= 130 + v * gap, f"{name}, {what}: the far limit is {d['farRoom']:.0f} steps off its stop, not {inset}"
        assert 64 <= d["pushed"] <= push, f"{name}, {what}: the motor pushes on for {d['pushed']:.0f} steps against an end stop, not {push:.0f}"
        if not gap:
            assert (d["crossings"], d["runs"]) == ((2, 6) if name == "slider" else (4, 10)), f"{name}, {what}: {d['crossings']} crossings, {d['runs']} runs at a stop"
            assert (d["late"], d["strays"], d["latest"], d["off"]) == (0, 0, 0, 0) and d["spread"] < 130, f"{name}, {what}: every stop was noticed at once, and yet: {d}"
        assert d["told"] == d["runs"] and d["movingWhenTold"] == 0, f"{name}, {what}: {d['told']} runs told of, there were {d['runs']}; the axis turned at {d['movingWhenTold']} of them"
        usual, trip = (40, 80) if name == "slider" else (70, 28)     # nobody has set anything on this mount
        assert d["threshold"] == usual, f"{name}, {what}: it ran at a threshold of {usual}, and says {d['threshold']}"
        for leg in d["legs"]:
            assert leg[0] == 1 and leg[4] == trip, f"{name}, {what}: a leg's report: {leg}"
            assert travel * 0.99 < leg[1] < travel * 1.02 + v * gap, f"{name}, {what}: the longest run at a stop was {leg[1]} steps"
            assert 200 <= leg[2] <= 240, f"{name}, {what}: the lowest reading while it moved freely is {leg[2]}; it read 200 to 240"
    assert got[f"{name}: find, commands meanwhile"]["others"] == got[f"{name}: find"]["others"], \
        f"{name}: another axis moves during a find: {got[f'{name}: find, commands meanwhile']}"

    # The runs, one by one: home, home, far, far, home, ...
    runs = [d for n, d in got.items() if n.startswith(f"{name}: run ")]
    assert [d["run"] for d in runs] == list(range(1, len(runs) + 1)), f"{name}: the runs are numbered {[d['run'] for d in runs]}"
    for i, d in enumerate(runs):
        far = bool(d["flags"] & 1)
        if not gap:
            assert far == (i // 2 % 2 == 1) and d["kind"] == 1 + i % 2 and d["outcome"] == 1 and not d["flags"] & 2, f"{name}, run {i + 1}: {d}"
        way = 1 if far else -1                          # told as places, which go up from the home stop
        # (A step that was on its way to the motor when it was halted is taken back.)
        assert (d["noticed"] - d["armed"]) * way > 0 and (d["stands"] - d["noticed"]) * way >= -1 and (d["armed"] - d["from"]) * way > 0, f"{name}, run {i + 1}: {d}"
        # One reading for each full step, the last of them where it stands.
        n, last = len(d["trace"]), d["traceFrom"] + way * 32 * (len(d["trace"]) - 1)
        assert 0 < n <= 180 and 0 <= (d["stands"] - last) * way < 200 + v * gap, f"{name}, run {i + 1}: {n} readings from {d['traceFrom']}, it stands at {d['stands']}"
        # (It reads 100 to 140 until it is up to speed.)
        real = [(d["traceFrom"] + way * 32 * j, x * 2) for j, x in enumerate(d["trace"]) if x != 255]
        assert len(real) > 0.6 * n and all(20 <= x <= 60 or 200 <= x <= 240 or 100 <= x <= 140 and (at - d["armed"]) * way < 0 for at, x in real) or gap, \
            f"{name}, run {i + 1}: {len(real)} of {n} full steps were read: {real[:9]}"
        assert d["lost"] == 0, f"{name}, run {i + 1}: the driver answered every question, and {d['lost']} count as lost"
        # A second touch knows how far its way is clear, however short it is.
        if d["low"] != 0xFFFF or d["kind"] == 2 and not gap:
            assert 200 <= d["low"] <= d["mean"] <= 240, f"{name}, run {i + 1}: lowest {d['low']}, mean {d['mean']}"

    d = at_rest("home")
    inside(d, "home")
    before = got[f"{name}: find"]
    assert (d["known"], d["lo"], d["hi"], d["calls"]) == (1, before["lo"], before["hi"], 2), f"{name}: homing changes the limits: {d}"
    assert d["pushed"] <= push, f"{name}: homed again, it pushes against its stop for {d['pushed']:.0f} steps"
    said = got[f"{name}: runs told of as a homing's"]["v"]
    assert said == d["told"] == d["runs"] == 2, f"{name}: a homing's {d['runs']} runs, {d['told']} told of, {said:.0f} as a homing's"
    for homed in ("", ", homed"):
        for what, end in (("to the near limit", "lo" if sign > 0 else "hi"), ("to the far limit", "hi" if sign > 0 else "lo")):
            d = at_rest(what + homed)
            assert d["at"] == d[end], f"{name}, {what}{homed}: ends at {d['at']}, the limit is {d[end]}"
            assert d["pushed"] == 0 and d["nearest"] > inset - 130 - v * gap, f"{name}, {what}{homed}: as near as {d['nearest']:.0f} steps to an end stop, pushing for {d['pushed']:.0f}"

    for after in ("after a find", "after homing"):
        out = got[f"{name}: {after}, a shot"]["v"]
        assert out == 0, f"{name}: a shot stored {after} comes back {out:.0f} steps out"
        out = got[f"{name}: {after}, the shot after another find"]["v"]
        assert out == 0, f"{name}: a shot stored {after} is {out:.0f} steps out once the limits are found anew"

    d = at_rest("home after a restart")
    inside(d, "home after a restart")
    near, far = (d["lo"], d["hi"]) if sign > 0 else (-d["hi"], -d["lo"])
    assert (d["known"], near, far) == (1, inset, travel - 2500), \
        f"{name}: homed after a restart its limits are {near} and {far} steps from home, not {inset} and {travel - 2500}"
    d = at_rest("home after a restart, a run to the near end")
    assert d["at"] == inset * sign and d["pushed"] == 0, f"{name}: homed after a restart, a run to that end: {d}"
    # Until it is homed the count says nothing: it may not take itself to be near home.
    inside(at_rest("home after a restart at the far end"), "home after a restart at the far end")
    out = got[f"{name}: ... sets off for the far stop"]["v"]
    assert out < 40, f"{name}: homed after a restart with the axis near its far stop, it goes {out:.0f} steps further that way first"
    # And near home, when it does know, it goes out before it runs at the stop.
    d = at_rest("home once more, from beside its stop")
    inside(d, "home once more")
    assert d["pushed"] <= push, f"{name}: homed from beside its stop, it pushes against it for {d['pushed']:.0f} steps before it looks for a stall"
    for what in ("home, no limits", "home, limits the wrong way round"):
        d = at_rest(what)
        assert d["at"] == (inset + 300) * sign and not d["known"], f"{name}, {what}: {d}"

    # The stall pin's interrupt takes the count: what the loop is busy with is no matter.
    for by in (", its pin up", ", its pin up for 8 ms"):
        runs, place, others, own = (got[f"{name}: {what}{by}"]["v"] for what in
                                    ("runs", "a stall's place", "refreshes of the others", "refreshes of its own"))
        assert runs >= (6 if name == "slider" else 10), f"{name}{by}: with a slow loop the find comes to nothing: {runs:.0f} runs"
        assert place <= 1, f"{name}{by}: with a slow loop a stall is put {place:.0f} steps from where it was called"
        # The driver's own settings are sent every 2 s, in case it lost them.  All four
        # take 40 ms: during a find only the one that is at work.
        assert others == 0, f"{name}{by}: during a find the settings of drivers that stand still are sent as well, {others:.0f} times"
        assert 0.8 < own < 1.2, f"{name}{by}: its driver's settings are sent {own:.2f} times in 2 s"

    # Two stops noticed late: the far one by five slips the first time, the home one by
    # three at a second touch.  And the load read 150 to 190 on the fifth run.
    d = at_rest("find, late twice")
    assert d["known"] and (d["crossings"], d["runs"], d["late"], d["strays"]) == (4, 11, 1, 0), f"{name}, two stops noticed late: {d}"
    assert 384 <= d["latest"] <= 514 and 638 <= d["spread"] <= 770 and d["off"] == d["spread"], \
        f"{name}: a stop noticed 640 steps late and another 384 to 512, and it reports {d['spread']} and {d['latest']}, and takes off {d['off']}"
    assert min(d["nearRoom"], d["farRoom"]) >= inset - 66, f"{name}, two stops noticed late: its limits are {d['nearRoom']:.0f} and {d['farRoom']:.0f} steps off the stops"
    # What it reads pushing at a stop it was late to notice is not how it reads on the way.
    home, far = d["legs"]
    assert 150 <= home[2] <= 160 and 200 <= far[2] <= 210, f"{name}: on the way it read 150 at the lowest towards home, 200 towards the far end, and it reports {home[2]} and {far[2]}"
    d = at_rest("E-STOP on the second crossing")
    assert (d["crossings"], d["runs"], d["result"]) == (1, 4, 5), f"{name}, broken off on the second crossing: {d}"

    # Its library puts the same questions, one in 50 ms: they take 5 ms each.
    d = at_rest("find, asked the slow way")
    asked, slow, lost = (got[f"{name}: {what}"]["v"] for what in ("asked a second", "runs told of as read slowly", "questions lost"))
    assert d["known"] and d["legs"][0][2] == d["legs"][1][2] == 500 and slow == d["runs"] and lost == 20 and 18 < asked < 22, \
        f"{name}: a driver that does not answer the quick question: {lost:.0f} of them lost, then {asked:.1f} a second; {slow:.0f} of {d['runs']} runs say so; {d['legs']}"
    assert got[f"{name}: clashes"]["v"] == 0, f"{name}: the driver's library used its port {got[f'{name}: clashes']['v']:.0f} times with an answer on its way, and could take that for its own"

    d = at_rest("no stall")
    assert (d["calls"], d["min"], d["max"], d["known"], d["failed"], d["result"]) == (1, 0, 0, 0, 1, 1), f"{name}: a find without a stall keeps or makes up limits: {d}"
    assert d["told"] == 1 and d["legs"][0][0] == (3 if name == "slider" else 2) and d["legs"][1][0] == 0, f"{name}: a find without a stall: {d['told']} runs told of, the legs ended {d['legs']}"
    # How much of that was pushing nobody knows, only that it ended so.
    assert d["legs"][0][2] == 0xFFFF and d["legs"][0][3] <= 240, f"{name}: it pushed at its stop, unnoticed, and {d['legs'][0][2]} is given as the lowest reading while it moved freely"
    assert got[f"{name}: mA while it runs"]["v"] == {"slider": 2250}.get(name, 1170), f"{name}: a find runs at {got[f'{name}: mA while it runs']['v']} mA"

    for i, steps in enumerate((1600, 4000, 8000) if name == "slider" else (1600, 6400, 16000)):
        d = at_rest(f"find at {i}")
        assert d["known"] and d["speed"] == steps, f"{name}, set to {steps} steps/s: {d}"
        top = got[f"{name}: top speed at {i}"]["v"]
        assert abs(top - steps) < 0.02 * steps, f"{name}, set to {steps} steps/s: it runs at {top:.0f}"
        assert min(d["nearRoom"], d["farRoom"]) > 60, f"{name} at {steps} steps/s: its limits are {d['nearRoom']:.0f} and {d['farRoom']:.0f} steps off the stops"
        if not gap:
            watched = got[f"{name}: watched at {i}"]["v"]
            assert watched > 320 + 64, f"{name} at {steps} steps/s: it is only {watched:.0f} steps from its stop when stalls begin to count"
            assert d["late"] == 0 and d["strays"] == 0, f"{name} at {steps} steps/s: {d}"

    if name == "slider":
        d = got["slider: no room"]
        assert d["took"] >= 0 and (d["calls"], d["min"], d["max"], d["known"], d["failed"], d["result"]) == (1, 0, 0, 0, 1, 4), \
            f"slider: ends 56 mm apart leave nothing between two margins of 31.9 mm, and yet: {d}"
        d = got["slider: little room"]
        assert d["took"] >= 0 and d["known"] and d["lo"] <= d["at"] <= d["hi"] and d["hi"] - d["lo"] < 600, \
            f"slider: with {(d['hi'] - d['lo']) * 0.00625:.1f} mm of travel left the find ends outside it: {d}"


TMP = pathlib.Path(tempfile.mkdtemp(prefix="findrun-"))
try:
    NAMES = ("slider", "zoom", "inverted zoom")
    kinds = [(lib, gap, k) for lib in LIBS for gap in (0, 0.045) for k in range(3)]
    exe = build_both(TMP, "find", MAIN)
    for (lib, gap, k), got in zip(kinds, run_all([(exe[lib], gap, k) for lib, gap, k in kinds])):
        check(got, NAMES[k], gap)
        if k == 2:
            print(f"{LIB_NAME[lib]}, " + ("with 45 ms passes of loop()" if gap else "loop() every ms") + "   OK")
    print("   slider, zoom and inverted zoom: a find stores both ends less the inset, stops\n"
          "   dead on a stall and minds nobody meanwhile, at any speed it can be set to;\n"
          "   homing keeps the limits, and after it too runs to the limits reach no end\n"
          "   stop; without a stall it gives up and has none.  A shot stored where a find or\n"
          "   a homing leaves the axis is found again")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
