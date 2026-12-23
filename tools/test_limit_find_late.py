"""Find Limits and Home with a motor driver that notices an end stop late.

On 2026-12-22 the bench mount drove its slider into the far end stop, run there
after a homing, and its zoom into the lens's.  Their drivers had noticed that stop
late when the limits were found.  Until a stall is noticed the motor pushes, gets
nowhere and is counted all the same, so the limits came out too long: the slider's
by 12.9 mm, more than the 11.9 mm they are held back by.  Neither the find nor its
report could tell.

This runs the mount's own motion code, over both step libraries, on an axis with end
stops (EndStops in mount_motion_rig.py) and hundreds of finds with each kind of
driver, of travels that differ, set off from anywhere:

  late          it notices each slip of the motor only by chance, or always a few
                late, or holds its pin for a fraction of a pass of loop(), which
                used to lose it.  Whatever limits come out, runs to both of them,
                then homed and once more, push into no stop
  too early     it calls stalls where there is no stop, or there are spikes on its
                pin: those are passed, or there are no limits, and it says why
  begun again   when what a find has measured does not hold together and some of the
                stalls were pulses, over by the time the loop looked: once, without
                such pulses, and so from then on until the settings are changed
  E-STOP        at any moment of a find or a homing: every axis stands, the driver
                has its full current back, and the limits kept are still right for
                where the axis is, or gone.  Whoever asked for a find hears of it,
                and a homing that was stopped is not called one.  Also with the end
                margin changed since the limits were found, after a restart, on a
                rail that is shorter than the one they are of, when the far stop was
                noticed late the first time and at once the second, and when what
                looked like the home stop was a stall on the way.  And limits that
                were a little too long before are not made worse by it
  cramped       at a speed that needs a longer run-up than the axis can go, there are
                no limits.  Backing off from one stop it runs into the other, and what
                it loses there hides how late the first was noticed
  two at once   what is asked of the other axis meanwhile waits its turn.  A second
                homing used to be dropped without a word
  settings      changed in the middle of a find count from the next one on, but for
                the zoom's direction: the find is over, as its ends change places.
                stopAll() does not cut a find short, which used to clear its limits

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import pathlib
import shutil
import tempfile

from mount_motion_rig import CXX, LIB_NAME, LIBS, build_both, run_all

if not CXX:
    print("no C++ compiler — skipping the mount's motion code.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

MAIN = r'''
#include "stops.h"
struct Kind { const char *name; double q, pulse; int sleeps; double strays, strayPulse, spikes; };
static const Kind KINDS[] = {                               // strays: how many to a crossing
    {"at once",                          1,     0,      0, 0,   0,      0},
    {"at every second slip",             1/2.,  0,      0, 0,   0,      0},
    {"at every third",                   1/3.,  0,      0, 0,   0,      0},
    {"at every sixth",                   1/6.,  0,      0, 0,   0,      0},
    {"always six slips late",            1,     0,      5, 0,   0,      0},
    {"at once, but for 0.1 ms",          1,     0.0001, 0, 0,   0,      0},
    {"at every third, for 0.1 ms",       1/3.,  0.0001, 0, 0,   0,      0},
    {"at once, with spikes on the pin",  1,     0,      0, 0,   0,      0.02},
    {"at once, and where no stop is",    1,     0,      0, 0.3, 0.008,  0},
    {"at every third, and with those",   1/3.,  0,      0, 0.3, 0.008,  0},
    {"at once, and very short ones often", 1,   0,      0, 6,   0.0001, 0},
};
static const int N_KINDS = sizeof KINDS / sizeof *KINDS;
static const char *WHAT[3] = {"slider", "zoom", "inverted zoom"};

struct Call { char what; Axis axis; int32_t lo, hi; int result; bool failed, turning; };
static std::vector<Call> g_calls; static MountMotion *g_m; static Rig *g_rig;
static void called(char what, Axis a, int32_t lo, int32_t hi) { g_calls.push_back({what, a, lo, hi, g_m->limitFindReport().result, g_m->limitFindFailed(), g_rig->turning()}); }
static void found(Axis a, int32_t lo, int32_t hi) { called('F', a, lo, hi); }
static void homed(Axis a, int32_t lo, int32_t hi) { called('H', a, lo, hi); }

static double pick(std::mt19937 &r, double a, double b) { return std::uniform_real_distribution<double>(a, b)(r); }

struct Mount : Stops {
    Mount(int k, std::mt19937 &r, double travel) : Stops(k ? AXIS_ZOOM : AXIS_SLIDER, travel, pick(r, 0, travel), k == 2) {
        stand(pick(r, 0, travel), (int32_t)pick(r, -30000, 30000)); rng.seed(r());
        gap = pick(r, 0, 1) < 0.5 ? 0 : pick(r, 0.005, 0.045); gapEvery = pick(r, 0.4, 2);
        g_calls.clear(); g_m = m.get(); g_rig = this;
    }
    Axis axis() const { return (Axis)ax; }
    void driver(const Kind &d) { q = d.q; pulse = d.pulse; sleeps = d.sleeps; strayEvery = d.strays ? T / d.strays : 0; strayPulse = d.strayPulse; spikeEvery = d.spikes; }
    // To both ends: what the motor lost there.
    long tour() { look(); runTo(true); runTo(false); return lost; }
    bool normal() const { return m->_tmc[ax]->milliamps == (ax == 2 ? 3000 : 1300) && m->_tmc[ax]->coolthrs == 0 && !g_pinIsr[DIAG_PIN[ax]]; }
};

static void finds(int k, int kind, int n, unsigned seed) {
    std::mt19937 r(seed * 1000 + k * 100 + kind);
    int known = 0, into = 0, homedInto = 0, outside = 0, notOnce = 0, silent = 0, abnormal = 0, results[6] = {}; double given = 0, most = 0, longest = 0, blips = 0, lostTravel = 0;
    for (int i = 0; i < n; i++) {
        Mount s(k, r, k ? pick(r, 9000, 20000) : pick(r, 35000, 80000));
        s.driver(KINDS[kind]);
        static double seen; seen = 0;
        s.m->onLimitRun([](const LimitRunReport &x) { seen += x.blips; });
        s.m->findLimits(s.axis(), found); const double t = s.finish(3000);
        if (t < 0) { printf("{\"name\":\"stuck\",\"k\":%d,\"kind\":%d,\"i\":%d}\n", k, kind, i); return; }
        blips += seen; longest = std::max(longest, t); notOnce += g_calls.size() != 1; abnormal += !s.normal();
        const Call c = g_calls.empty() ? Call{} : g_calls[0]; results[c.result]++;
        if (!s.m->hasLimits(s.axis())) { silent += c.result == 0 || c.lo || c.hi || !c.failed; continue; }
        known++;
        silent += c.result != 0 || c.failed;
        const int32_t lo = s.m->getMinLimit(s.axis()), hi = s.m->getMaxLimit(s.axis()), at = s.here()[s.ax];
        const int32_t in = std::min(300, (hi - lo) / 2);            // as near to an end as a stick gets
        outside += at < lo + in || at > hi - in;
        const double less = s.nearRoom() + s.farRoom() - (k ? 800 : 3800); given += less; lostTravel = std::max(lostTravel, less);
        // The stops are pushed at in earnest only while they are looked for.
        s.strayEvery = 0; s.strayAt.clear();
        into += s.tour() > 0;
        s.driver(KINDS[kind]); s.look(); s.m->findHome(s.axis(), homed); s.finish(300); most = std::max(most, s.most); abnormal += !s.normal();
        s.strayEvery = 0;
        homedInto += s.m->hasLimits(s.axis()) && s.tour() > 0;
    }
    printf("{\"name\":\"%s, %d\",\"n\":%d,\"known\":%d,\"into\":%d,\"homedInto\":%d,\"outside\":%d,\"notOnce\":%d,\"silent\":%d,\"abnormal\":%d,\"given\":%.1f,\"most\":%.0f,\"lostTravel\":%.0f,\"longest\":%.1f,\"blips\":%.0f,\"results\":[%d,%d,%d,%d,%d,%d]}\n",
           WHAT[k], kind, n, known, into, homedInto, outside, notOnce, silent, abnormal, known ? given / known : 0, most, lostTravel, longest, blips, results[0], results[1], results[2], results[3], results[4], results[5]);
}

// E-STOP at any moment of a find (F) or a homing (H) of an axis whose limits are right.
static void stops(int k, int n, unsigned seed) {
    std::mt19937 r(seed * 77 + k);
    int kept = 0, gone = 0, done = 0, wrong = 0, moving = 0, calls = 0, falsely = 0, abnormal = 0, after = 0, again = 0;
    for (int i = 0; i < n; i++) {
        Mount s(k, r, k ? pick(r, 9000, 20000) : pick(r, 35000, 50000));
        s.m->findLimits(s.axis(), found); s.finish(600); const int32_t lo = s.m->getMinLimit(s.axis()), hi = s.m->getMaxLimit(s.axis());
        if (pick(r, 0, 1) < 0.7) s.m->moveRel(0, 0, k ? 0 : (int32_t)pick(r, 0, hi - lo), k ? (int32_t)pick(r, 0, hi - lo) : 0, 4, 4), s.finish(60);
        g_calls.clear();
        static const int which[5] = {0, 2, 3, 6, 8};
        s.driver(KINDS[which[r() % 5]]);
        const bool homing = pick(r, 0, 1) < 0.3;
        homing ? s.m->findHome(s.axis(), homed) : s.m->findLimits(s.axis(), found);
        const double end = g_now + pick(r, 0, homing ? (k ? 8 : 25) : (k ? 35 : 90));
        const bool last = i % 6 == 0;                           // with everything measured, on its way back inside
        while (s.finding() && (last ? s.m->_lf_state != MountMotion::LimitFindState::COMING_TO_REST : g_now < end)) s.pass();
        if (!s.finding()) continue;                             // it was over already
        s.m->emergencyStop();
        moving += s.turning() || s.m->getState() != STATE_IDLE; abnormal += !s.normal();
        const bool known = s.m->hasLimits(s.axis()); kept += known; gone += !known;
        const Call c = g_calls.empty() ? Call{} : g_calls[0];
        if (homing) falsely += g_calls.size() > 1 || (g_calls.empty() && !known) || (g_calls.size() == 1 && known && std::fabs(s.nearRoom() - (k ? 400 : 1900)) > 200);
        else {
            calls += g_calls.size() != 1; done += c.result == 0;
            falsely += (c.result != 0 && c.result != 5) || known != !c.failed || (known && (c.lo != s.m->getMinLimit(s.axis()) || c.hi != s.m->getMaxLimit(s.axis()))) || (!known && (c.lo || c.hi)) || (known && c.result == 5 && (c.lo != lo || c.hi != hi));
        }
        s.strayEvery = 0;
        if (known) wrong += s.tour() > 0;
        // And everything works afterwards.
        s.driver(KINDS[0]);
        const int32_t mid = known ? (s.m->getMinLimit(s.axis()) + s.m->getMaxLimit(s.axis())) / 2 : s.here()[s.ax];
        const int32_t to[2] = {k ? 0 : mid, k ? mid : 0};
        s.m->moveTo(9000, -4000, to[0], to[1], 4, 4); s.finish(60);
        after += abs(s.here()[0] - 9000) + abs(s.here()[1] + 4000) + abs(s.here()[s.ax] - mid) != 0;
        s.m->findLimits(s.axis(), found); s.finish(600);
        again += !s.m->hasLimits(s.axis()) || s.tour() > 0;
    }
    printf("{\"name\":\"%s, E-STOP\",\"n\":%d,\"kept\":%d,\"gone\":%d,\"done\":%d,\"wrong\":%d,\"moving\":%d,\"calls\":%d,\"falsely\":%d,\"abnormal\":%d,\"after\":%d,\"again\":%d}\n",
           WHAT[k], n, kept, gone, done, wrong, moving, calls, falsely, abnormal, after, again);
}

static std::string told() { std::string s; for (const Call &c : g_calls) { if (s.size()) s += ' '; s += c.what; s += c.axis == AXIS_SLIDER ? "s" : "z"; if (c.failed) s += '!'; if (c.turning) s += '~'; } return s; }

static void others() {
    std::mt19937 r(5);
    const Axis S = AXIS_SLIDER, Z = AXIS_ZOOM;
    struct Two { Mount s; EndStops z; Two(std::mt19937 &r) : s(0, r, 40000), z(s, AXIS_ZOOM, 12000, 5000, false) { g_calls.clear(); } };
    auto say = [](const std::string &name, Two &t, double took) {
        printf("{\"name\":\"%s\",\"told\":\"%s\",\"took\":%.1f,\"slider\":[%d,%.0f,%.0f],\"zoom\":[%d,%.0f,%.0f],\"normal\":%d}\n", name.c_str(), told().c_str(), took,
               t.s.here()[2], t.s.EndStops::field(), t.s.farRoom(), t.s.here()[3], t.z.field(), t.z.farRoom(), t.s.normal() && t.s.m->_tmc[3]->coolthrs == 0);
    };
    { Two t(r); t.s.m->findHome(S, homed); t.s.m->findHome(Z, homed); say("two homings", t, t.s.finish(100)); }
    { Two t(r); t.s.m->findHome(Z, homed); t.s.run(1); t.s.m->findHome(S, homed); t.s.m->findHome(S, homed); t.s.m->findHome(Z, homed); say("each asked for twice", t, t.s.finish(100)); }
    { Two t(r); t.s.m->findHome(Z, homed); t.s.run(1); t.s.m->findLimits(Z, found); say("a homing, then a find", t, t.s.finish(200)); }
    { Two t(r); t.s.m->findLimits(S, found); t.s.run(5); t.s.m->findHome(Z, homed); t.s.m->findLimits(Z, found); t.s.m->findHome(Z, homed); say("a find is not replaced by a homing", t, t.s.finish(300)); }
    { Two t(r); t.s.m->findHome(S, homed); t.s.m->findHome(Z, homed); t.s.run(3); t.s.m->emergencyStop(); const bool stood = !t.s.turning(); t.s.run(3); say("E-STOP ends both", t, stood && !t.s.turning() ? 0 : -1); }
    { Two t(r); t.z.q = 0; t.s.m->findHome(Z, homed); t.s.run(1); t.s.m->findHome(S, homed); say("the first one fails", t, t.s.finish(200)); }

    // Settings, in the middle of a find.
    for (int k = 0; k < 2; k++) {
        const Axis a = k ? Z : S; int trip[2], runs = 0; double top[2] = {0, 0};
        Mount s(k, r, k ? 12000 : 40000); s.m->setStallThreshold(a, 100); s.m->setFindSpeed(a, k ? 180 : 25);
        s.m->findLimits(a, found);
        s.run(3); s.m->setStallThreshold(a, 50); s.m->setFindSpeed(a, k ? 360 : 40); s.m->stopAll();
        trip[0] = trip[1] = s.m->_tmc[a]->trip; bool same = true;
        s.finish(300, [&] { if (!s.finding()) return; same = same && s.m->_tmc[a]->trip == trip[0]; top[0] = std::max(top[0], std::fabs(s.now(a))); });
        runs = s.m->limitFindReport().runs; const bool known = s.m->hasLimits(a);
        s.m->findHome(a, homed); s.finish(100, [&] { top[1] = std::max(top[1], std::fabs(s.now(a))); trip[1] = s.m->_tmc[a]->trip; });
        printf("{\"name\":\"%s, settings\",\"trip\":[%d,%d],\"same\":%d,\"top\":[%.0f,%.0f],\"known\":%d,\"runs\":%d,\"told\":\"%s\"}\n", WHAT[k], trip[0], trip[1], same, top[0], top[1], known, runs, told().c_str());
    }
    // E-STOP at the far stop, the margin set anew since the limits were found, and at the other.
    enum { PUSHING, TOUCHED, RETURNING, PUSHING_HOME, TOUCHED_LATE, A_LITTLE, A_LITTLE_HOME };
    auto stopped = [&](const char *name, int was, int now, int when, int restarted, double shorter, double push = 0) {
        Mount s(0, r, 40000); s.gap = 0; s.m->setSliderEndMarginMm(was); s.m->findLimits(S, found); s.finish(300);
        if (restarted == 2) s.m->setSliderEndMarginMm(now);         // so that the homing goes by the new one
        if (restarted) { s.restart(); s.m->findHome(S, homed); s.finish(100); }
        s.m->setSliderEndMarginMm(now);
        if (restarted == 2) { s.m->findLimits(S, found); s.run(3); s.m->emergencyStop(); }     // and a find that kept them
        if (shorter < 0) { s.m->_limits_set[2] = false; s.m->_min_limit[2] = s.m->_max_limit[2] = 0; }     // never found
        else if (shorter) s.m->setLimits(S, s.m->getMinLimit(S), s.m->getMaxLimit(S) + (int32_t)shorter);      // of a longer rail, or set by hand
        s.m->findLimits(S, found);
        if (when == PUSHING_HOME || when == A_LITTLE_HOME) { s.q = 0; s.look(); while (s.pushed < (push ? push : 1200)) s.pass(); }
        else while (!(s.m->_lf_far && s.m->_lf_state == MountMotion::LimitFindState::RUNNING)) s.pass();
        if (when == PUSHING_HOME || when == A_LITTLE_HOME) ;
        else if (when == PUSHING || when == A_LITTLE) { s.q = 0; s.look(); while (s.pushed < (push ? push : 4000)) s.pass(); }      // and nobody notices
        else if (when == TOUCHED_LATE) { s.q = 0; s.look(); while (s.pushed < push) s.pass(); s.q = 1; while (s.m->_lf_state == MountMotion::LimitFindState::RUNNING) s.pass(); }
        else if (when == RETURNING) { s.q = 0; s.look(); while (s.pushed < 1200) s.pass(); s.q = 1; while (s.m->_lf_plan.crossing < 2) s.pass(); s.run(1); }
        else while (s.m->_lf_state == MountMotion::LimitFindState::RUNNING) s.pass();
        s.m->emergencyStop(); const bool known = s.m->hasLimits(S);
        const double out = s.here()[2] - s.EndStops::field();
        printf("{\"name\":\"%s\",\"known\":%d,\"near\":%.0f,\"far\":%.0f,\"out\":%.0f,\"into\":%d}\n", name, known, known ? s.nearRoom() : 0, known ? s.farRoom() : 0, out, known && s.tour() > 0);
    };
    stopped("pushing, margin wider",                3, 60, PUSHING, 0, 0);
    stopped("pushing, margin wider, restarted",     3, 60, PUSHING, 1, 0);
    stopped("... and after one that was stopped",   3, 60, PUSHING, 2, 0);
    stopped("pushing, margin narrower",             60, 3, PUSHING, 0, 0);
    stopped("touched, margin wider",                3, 60, TOUCHED, 0, 0);
    stopped("touched, margin narrower",             60, 3, TOUCHED, 0, 0);
    stopped("touched, limits of a longer rail",     10, 10, TOUCHED, 0, 6000);
    stopped("touched, of a longer rail, restarted", 10, 10, TOUCHED, 1, 6000);
    stopped("pushing, limits set by hand",          60, 60, PUSHING, 0, 9120);       // 3 mm from the far stop
    stopped("on the way home, noticed late",        3, 3, RETURNING, 0, 0);
    stopped("pushing at the home stop",             3, 3, PUSHING_HOME, 0, 0);
    stopped("touched, in the first find of all",    10, 10, TOUCHED, 0, -1);
    // Limits 600 steps too long, as a find may leave them: the margin is there for that.
    // What an E-STOP leaves the count out by must not come on top of it.
    stopped("too long, and the far stop late",      3, 3, TOUCHED_LATE,  0, 600, 800);
    stopped("too long, pushing at the far stop",    3, 3, A_LITTLE,      0, 600, 850);
    stopped("too long, pushing at the home stop",   3, 3, A_LITTLE_HOME, 0, 600, 250);
    {   // The speed was set higher since the limits were found, and its run-up is longer than
        // the travel.  Backing off from the far stop it runs into the other one, unnoticed,
        // and on its way back the count is out by what it lost there.
        Mount s(1, r, 6600); s.gap = 0; s.m->findLimits(Z, found); s.finish(300);
        s.m->setFindSpeed(Z, 880); s.sleeps = 2; s.m->findLimits(Z, found);
        for (int runs : {2, 3}) { while (s.finding() && s.m->_lf_plan.runs < runs) s.pass(); s.sleeps = 0; }
        while (s.finding() && s.m->_lf_state != MountMotion::LimitFindState::RUNNING) s.pass();
        s.run(0.5); const bool on = s.finding(); s.m->emergencyStop(); const bool known = s.m->hasLimits(Z);
        printf("{\"name\":\"no room for the run-up\",\"on\":%d,\"known\":%d,\"near\":%.0f,\"far\":%.0f,\"into\":%d}\n", on, known, known ? s.nearRoom() : 0, known ? s.farRoom() : 0, known && s.tour() > 0);
    }
    // E-STOP before the home stop has been touched often enough to be sure that it is one.
    enum { ON_THE_WAY, THE_STOP, NOTICED_LATE, TWO_BRIEF };
    static const char *HOW[] = {"a stall on the way", "the stop", "the stop, noticed late", "two brief stalls on the way"};
    for (int k = 0; k < 3; k++) for (int restarted = 0; restarted < 2; restarted++) for (int homing = 0; homing < 2; homing++) for (int how = 0; how < 4; how++) {
        const Axis a = k ? Z : S; const double T = k ? 12000 : 40000;
        Mount s(k, r, T); s.gap = 0; s.m->findLimits(a, found); s.finish(300);
        const int32_t mid = (s.m->getMinLimit(a) + s.m->getMaxLimit(a)) / 2; s.m->moveTo(0, 0, k ? 0 : mid, k ? mid : 0, 4, 4); s.finish(60);
        if (restarted) s.restart();
        if (how == ON_THE_WAY) { s.strayPulse = 0.008; s.strayAt = {T * 0.3}; }
        if (how == TWO_BRIEF)  { s.strayPulse = 0.0001; s.strayAt = {T * 0.3 + 100, T * 0.3}; }
        if (how == NOTICED_LATE) s.q = 0;
        g_calls.clear(); s.look(); homing ? s.m->findHome(a, homed) : s.m->findLimits(a, found);
        if (how == NOTICED_LATE) { while (s.pushed < 1000) s.pass(); s.q = 1; }
        while (s.m->_lf_plan.runs < (how == TWO_BRIEF ? 2 : 1)) s.pass();
        s.run(0.02); s.m->emergencyStop(); s.run(0.1);
        const bool known = s.m->hasLimits(a); const double out = s.here()[s.ax] * s.EndStops::out - s.field();
        printf("{\"name\":\"%s, %s, %s, %s\",\"known\":%d,\"told\":\"%s\",\"out\":%.0f,\"into\":%d}\n", WHAT[k], restarted ? "restarted" : "homed before", homing ? "homing" : "find", HOW[how], known, told().c_str(), out, known && s.tour() > 0);
    }
    for (int k = 0; k < 2; k++) for (int homing = 0; homing < 2; homing++) {      // the zoom turned round
        const Axis a = k ? Z : S; Mount s(k, r, k ? 12000 : 40000);
        homing ? s.m->findHome(a, homed) : s.m->findLimits(a, found); s.run(0.5); s.m->setOrientation(false, false, false, true); const bool on = s.finding(); s.finish(300);
        printf("{\"name\":\"%s, turned round in a %s\",\"on\":%d,\"told\":\"%s\",\"result\":%d,\"known\":%d,\"turning\":%d,\"normal\":%d}\n", WHAT[k], homing ? "homing" : "find", on, told().c_str(), s.m->limitFindReport().result, s.m->hasLimits(a), s.turning(), s.normal());
    }
}

// A travel that is hardly longer than a run-up at this speed, or shorter.
static void cramped(int k) {
    std::mt19937 r(11);
    for (int kind : {0, 1, 4}) for (int fast = 0; fast < 3; fast++) {
        const Axis a = k ? AXIS_ZOOM : AXIS_SLIDER; const double speed = k ? (const double[]){880, 540, 180}[fast] : (const double[]){50, 40, 25}[fast];
        for (double at = 0.55; at < 2.4; at += 0.05) {
            static double room; room = 0;
            { Mount s(k, r, k ? 20000 : 60000); s.m->setFindSpeed(a, speed); s.m->findLimits(a, found); room = s.m->_lf_run_up; }
            Mount s(k, r, at * room); s.gap = 0; s.driver(KINDS[kind]); s.m->setSliderEndMarginMm(3); s.m->setFindSpeed(a, speed);
            s.m->findLimits(a, found); const double t = s.finish(3000); const bool known = s.m->hasLimits(a);
            printf("{\"name\":\"%s, %.0f, %s, travel of %.2f run-ups\",\"took\":%.0f,\"known\":%d,\"result\":%d,\"near\":%.0f,\"far\":%.0f,\"into\":%d,\"kind\":%d,\"room\":%.2f}\n",
                   WHAT[k], speed, KINDS[kind].name, at, t, known, s.m->limitFindReport().result, known ? s.nearRoom() : 0, known ? s.farRoom() : 0, known && s.tour() > 0, kind, at);
        }
    }
}

// Stalls called at given places on the way to a stop, run by run.
static std::vector<std::pair<int, double>> g_plan; static std::vector<LimitRunReport> g_runs;
static void next(const LimitRunReport &r) {
    g_runs.push_back(r); Mount &s = *(Mount *)g_rig; s.strayAt.clear();
    for (const auto &p : g_plan) if (p.first == r.run + 1) s.strayAt.push_back(p.second);
}
static void begunAgain() {
    std::mt19937 r(9); const Axis Z = AXIS_ZOOM;
    Mount s(1, r, 18000); s.gap = 0; s.m->onLimitRun(next); s.m->setStallThreshold(Z, 100);
    auto find = [&](const char *name, std::vector<std::pair<int, double>> plan, double pulse) {
        g_plan = std::move(plan); g_runs.clear(); g_calls.clear(); s.strayPulse = pulse; s.look();
        s.m->findLimits(Z, found); const double t = s.finish(600); const double most = s.most;
        int level = 0, inOrder = 1; for (size_t i = 0; i < g_runs.size(); i++) { level += (g_runs[i].flags & LIMIT_RUN_LEVEL_ONLY) != 0; inOrder = inOrder && g_runs[i].run == (int)i + 1; }
        const LimitFindReport &f = s.m->limitFindReport(); const bool known = s.m->hasLimits(Z);
        printf("{\"name\":\"%s\",\"took\":%.1f,\"result\":%d,\"known\":%d,\"runs\":%d,\"told\":%d,\"inOrder\":%d,\"level\":%d,\"strays\":%d,\"late\":%d,\"off\":%d,\"far\":%.0f,\"most\":%.0f,\"into\":%d}\n",
               name, t, f.result, known, f.runs, (int)g_runs.size(), inOrder, level, f.strays, f.late, f.taken_off, known ? s.farRoom() : 0, most, known && s.tour() > 0);
    };
    // Home twice, then a stall 13000 steps short of the far stop: passed.  One on the way back, and one more.
    const std::vector<std::pair<int, double>> three = {{3, 5000}, {6, 12000}, {9, 5000}};
    const double BRIEF = 0.0001, LONG = 0.008;                  // over when the loop looks, and not
    find("three long ones", three, LONG);
    find("three brief ones", three, BRIEF);
    find("the next one", {}, BRIEF);
    s.m->setStallThreshold(Z, 100); s.m->setFindSpeed(Z, 0);    // as the app sends them with each find
    find("the same settings", {}, BRIEF);
    s.m->setStallThreshold(Z, 95);
    find("another threshold", {}, BRIEF);
    s.m->_pulses_doubted[Z] = true; s.m->setFindSpeed(Z, 270);
    find("another speed", {}, BRIEF); s.m->setFindSpeed(Z, 0);
    find("two brief ones agree", {{3, 2000}, {4, 2100}}, BRIEF); s.m->_pulses_doubted[Z] = false;
    s.sleeps = 5;                                               // and every stop noticed six slips late, so touched four times
    find("late, and a long one", {{5, 5000}}, LONG);
    find("late, and a brief one", {{5, 5000}}, BRIEF);
    // E-STOP as it begins once more.  The home stop was noticed late, and nothing has
    // put the count right since.
    s.sleeps = 0; s.m->_pulses_doubted[Z] = false; find("good again", {}, BRIEF);
    g_calls.clear(); g_plan = {{3, 4500}, {4, 9000}, {5, 13500}};
    s.look(); s.q = 0; s.m->findLimits(Z, found); while (s.pushed < 3000) s.pass(); s.q = 1;
    const double end = g_now + 200; while (!s.m->_lf_runs && g_now < end) s.pass();
    s.run(0.05); const double out = s.here()[Z] - s.field(); s.m->emergencyStop(); g_plan.clear(); s.strayAt.clear();
    const bool known = s.m->hasLimits(Z);
    printf("{\"name\":\"begun again, and E-STOP\",\"runs\":%d,\"out\":%.0f,\"known\":%d,\"told\":\"%s\",\"into\":%d}\n", s.m->limitFindReport().runs, out, known, told().c_str(), known && s.tour() > 0);
}

int main(int, char **v) {
    const std::string what = v[1]; const int k = atoi(v[2]), n = atoi(v[3]);
    if (what == "finds") for (int kind = 0; kind < N_KINDS; kind++) finds(k, kind, n, 1);
    if (what == "stops") stops(k, n, 1);
    if (what == "others") { others(); begunAgain(); }
    if (what == "cramped") cramped(k);
    if (what == "kinds") for (const Kind &d : KINDS) printf("{\"name\":\"%s\"}\n", d.name);
}
'''

NAMES = ("slider", "zoom", "inverted zoom")
EARLY = range(8, 11)                                  # the kinds that call stalls where no stop is
N = {"slider": 40, "zoom": 80, "inverted zoom": 40}
N_STOPS = {"slider": 60, "zoom": 120, "inverted zoom": 60}


def check_finds(lib, name, got, kinds):
    unit = (1 / 160, "mm") if name == "slider" else (1 / 6400, "turns")
    for i, kind in enumerate(kinds):
        d = got[f"{name}, {i}"]
        who = f"{LIB_NAME[lib]}, {name}, noticed {kind}"
        if lib == "ts3" and name != "inverted zoom":
            print(f"     {name:7} noticed {kind:36} into a stop {d['into']} of {d['known']:2}, homed {d['homedInto']}   "
                  f"gives away {d['given'] * unit[0]:6.2f} {unit[1]:5}   no limits {d['n'] - d['known']:2} of {d['n']}   up to {d['longest']:3.0f} s")
        assert d["into"] == 0, f"{who}: with limits found that way a run to an end drives into the stop, {d['into']} times in {d['known']}"
        assert d["homedInto"] == 0, f"{who}: homed after it, a run to an end drives into the stop, {d['homedInto']} times in {d['known']}"
        assert d["outside"] == 0, f"{who}: {d['outside']} finds leave the axis outside its limits"
        assert d["notOnce"] == 0 and d["silent"] == 0, f"{who}: {d['notOnce']} finds do not report once, {d['silent']} say nothing of having no limits, or say so with some"
        assert d["abnormal"] == 0, f"{who}: after {d['abnormal']} of them the driver is still set for a find"
        if i in (0, 5, 7):
            assert d["known"] == d["n"] and d["given"] < 60, f"{who}: that is as good as it gets, and yet {d}"
        elif i not in EARLY:
            assert d["known"] >= 0.85 * d["n"], f"{who}: {d['n'] - d['known']} of {d['n']} finds come to nothing"
            assert d["results"][3] == d["n"] - d["known"], f"{who}: no limits, for another reason than that the travel cannot be told: {d['results']}"
        assert d["results"][1] == 0 and d["results"][5] == 0, f"{who}: no limits, for a reason that is not so: {d['results']}"
    d = got[f"{name}, 7"]
    assert d["blips"] > 20 * d["n"], f"{name}: {d['blips']} spikes in {d['n']} finds are counted"
    assert got[f"{name}, 10"]["known"] >= 0.8 * N[name], \
        f"{name}: a pin that jumps all the time and holds at the stop: no limits in {N[name] - got[f'{name}, 10']['known']} of {N[name]}"


def check_stops(lib, name, d):
    who = f"{LIB_NAME[lib]}, {name}, E-STOP in a find or a homing"
    assert d["kept"] > 0.2 * d["n"] and d["gone"] > 0.05 * d["n"] and d["done"] > 0.05 * d["n"], f"{who}: {d}"
    assert d["moving"] == 0 and d["abnormal"] == 0, f"{who}: {d['moving']} times it does not stand, {d['abnormal']} times its driver is still set for a find"
    assert d["wrong"] == 0, f"{who}: {d['wrong']} times it keeps limits that no longer fit, and a run to an end drives into the stop"
    assert d["calls"] == 0 and d["falsely"] == 0, f"{who}: {d['calls']} finds do not say that they are over, {d['falsely']} say what is not so"
    assert d["after"] == 0 and d["again"] == 0, f"{who}: afterwards {d['after']} recalls do not arrive, and {d['again']} finds do not work"


def check_others(lib, got):
    who = LIB_NAME[lib]
    for name, told in (("two homings", "Hs Hz"), ("each asked for twice", "Hz Hs"), ("a homing, then a find", "Hz Fz"),
                       ("a find is not replaced by a homing", "Fs Fz"), ("the first one fails", "Hz! Hs"), ("E-STOP ends both", "")):
        d = got[name]
        assert d["took"] >= 0 and d["told"] == told and d["normal"], f"{who}, {name}: answered {d['told']!r}, not {told!r}: {d}"
    d = got["two homings"]
    assert d["slider"][0] == 2200 and abs(d["slider"][1] - 2200) <= 65 and d["zoom"][0] == 700 and abs(d["zoom"][1] - 700) <= 65, f"{who}: two homings, one after the other: {d}"
    d = got["a find is not replaced by a homing"]
    assert abs(d["slider"][2] - 1900) < 130 and abs(d["zoom"][2] - 400) < 130, f"{who}: two finds, one after the other: {d}"
    for name, trip, top in (("slider", [200, 100], [4000, 6400]), ("zoom", [40, 20], [3200, 6400])):
        d = got[f"{name}, settings"]
        assert d["same"] and d["trip"] == trip and all(abs(a - b) < 0.02 * b for a, b in zip(d["top"], top)), \
            f"{who}, {name}: settings changed in a find, and stopAll(): it trips at {d['trip']}, runs at {d['top']}; {trip} and {top} were right"
        assert d["known"] and d["runs"] == (6 if name == "slider" else 10) and d["told"] == ("Fs Hs" if name == "slider" else "Fz Hz"), f"{who}, {name}: {d}"
    for name in ("pushing, margin wider", "pushing, margin wider, restarted", "... and after one that was stopped", "pushing, margin narrower",
                 "touched, limits of a longer rail", "touched, of a longer rail, restarted", "pushing, limits set by hand", "on the way home, noticed late", "pushing at the home stop",
                 "touched, in the first find of all"):
        d = got[name]
        assert d["into"] == 0 and not d["known"], f"{who}, E-STOP in a find, {name}: it keeps limits {d['near'] / 160:.1f} and {d['far'] / 160:.1f} mm inside the stops"
    d = got["no room for the run-up"]
    assert d["on"] and not d["known"], f"{who}, E-STOP in a find with no room for its run-up: it keeps limits {d['near']:.0f} and {d['far']:.0f} steps inside the stops: {d}"
    for name in ("touched, margin wider", "touched, margin narrower"):
        d = got[name]
        assert d["known"] and d["into"] == 0, f"{who}, E-STOP in a find, {name}: every stop was noticed at once and the limits fit, and yet they go: {d}"
    for name in ("too long, and the far stop late", "too long, pushing at the far stop", "too long, pushing at the home stop"):
        d = got[name]
        assert d["known"] and d["into"] == 0 and min(d["near"], d["far"]) >= 0, \
            f"{who}, E-STOP in a find, limits {name}: they were inside both stops before, and now by {d['near']:.0f} and {d['far']:.0f} steps: {d}"
    # Kept or not, the count still says where the axis is: what it pushed is not in it.
    # Limits set by hand are 1420 steps too long here, and a longer rail's are no help.
    for name in ("pushing, margin wider", "pushing, margin wider, restarted", "... and after one that was stopped", "pushing, margin narrower", "touched, margin wider",
                 "touched, margin narrower", "touched, limits of a longer rail", "touched, of a longer rail, restarted", "on the way home, noticed late", "pushing at the home stop",
                 "touched, in the first find of all"):
        assert abs(got[name]["out"]) <= 130, f"{who}, E-STOP in a find, {name}: the count is {got[name]['out']:.0f} steps out: {got[name]}"
    for name in ("slider", "zoom", "inverted zoom"):
        for what in ("find", "homing"):
            for how in ("a stall on the way", "the stop", "the stop, noticed late", "two brief stalls on the way"):
                for was in ("homed before", "restarted"):
                    d = got[f"{name}, {was}, {what}, {how}"]
                    # It was where home was known to be, or past it.  Otherwise it says nothing by itself.
                    sure = was == "homed before" and how.startswith("the stop")
                    assert d["known"] == sure and d["into"] == 0, \
                        f"{who}, {name}, {was}, E-STOP in a {what} after {how}: limits {'kept' if d['known'] else 'gone'}, and home is {d['out']:.0f} steps out"
                    # A homing's one word means that it is homed, or that it lost the limits.
                    told = "" if sure and what == "homing" else what[0].upper() + name.split()[-1][0] + "!" * (not sure)
                    assert d["told"] == told, f"{who}, {name}, {was}, E-STOP in a {what} after {how}: whoever asked hears {d['told']!r}, not {told!r}"
                    assert was == "restarted" or abs(d["out"]) <= 130, f"{who}, {name}, E-STOP in a {what} after {how}: the count was right before, and is {d['out']:.0f} steps out now"
    for what, told in (("find", "F"), ("homing", "H")):
        d = got[f"slider, turned round in a {what}"]
        assert d["on"] and d["told"] == told + "s" and d["result"] == 0 and d["normal"], f"{who}: the zoom's direction matters to a {what} of the slider: {d}"
        d = got[f"zoom, turned round in a {what}"]
        assert not d["on"] and d["told"] == told + "z!" and (d["result"], d["known"], d["turning"]) == (5, 0, 0) and d["normal"], f"{who}: the zoom's direction changed in a {what} of it: {d}"


def check_cramped(lib, got):
    who, n = LIB_NAME[lib], {0: 0, 2: 0, 4: 0}
    for name, d in got.items():
        assert d["took"] > 0 and d["into"] == 0, f"{who}, {name}: it keeps limits {d['near']:.0f} and {d['far']:.0f} steps inside the stops: {d}"
        assert d["result"] in n and d["known"] == (d["result"] == 0), f"{who}, {name}: {d}"
        n[d["result"]] += 1
        assert d["known"] or d["room"] < 2.05, f"{who}, {name}: that is room enough, and yet it finds no limits: {d}"
        assert not d["known"] or d["room"] > 0.95, f"{who}, {name}: that is no room for a run-up, and yet it finds limits: {d}"
    assert min(n.values()) > 0.1 * len(got), f"{who}: {n}"


def check_begun_again(lib, got):
    who = LIB_NAME[lib]
    #                         runs, those by the level only, stalls that were no stop, taken off, limits
    want = {
        "three long ones":        (13,  0, 3, True),            # nothing to doubt: they were stalls
        "three brief ones":       (20, 10, 3, True),            # ten runs, and all of it once more
        "the next one":           (10, 10, 0, True),            # it knows by now
        "the same settings":      (10, 10, 0, True),
        "another threshold":      (10,  0, 0, True),
        "another speed":          (10,  0, 0, True),
        "two brief ones agree":   (20, 10, 0, True),            # a far stop at 2000 steps: no room between the margins
        "late, and a long one":   (None, 0, 1, False),
        "late, and a brief one":  (None, None, 1, True),
        "good again":             (10,  0, 0, True),
    }
    for name, (runs, level, strays, known) in want.items():
        d = got[name]
        assert d["took"] > 0 and d["known"] == known and d["into"] == 0, f"{who}, {name}: {d}"
        assert d["told"] == d["runs"] and d["inOrder"], f"{who}, {name}: {d['runs']} runs in the report, {d['told']} told of, numbered one by one: {bool(d['inOrder'])}"
        assert runs is None or d["runs"] == runs, f"{who}, {name}: {d['runs']} runs at a stop, not {runs}"
        assert level is None or d["level"] == level, f"{who}, {name}: {d['level']} runs went by the pin's level only, not {level}"
        assert d["strays"] == strays, f"{who}, {name}: {d['strays']} stalls that were no stop, not {strays}"
        if "late" not in name:
            assert d["off"] == 0 and abs(d["far"] - 400) < 130, f"{who}, {name}: every stop was noticed at once, and it costs travel: {d}"
            assert d["most"] < 200, f"{who}, {name}: it pushes against a stop for {d['most']:.0f} steps before it looks for a stall"
    d = got["late, and a long one"]
    assert d["result"] == 3, f"{who}: a stop that was none and others noticed late: {d}"
    d = got["late, and a brief one"]
    assert d["level"] >= 10 and d["off"] > 500, f"{who}: {d}"
    d = got["begun again, and E-STOP"]
    assert d["runs"] > 5 and d["out"] < -2900, f"{who}, E-STOP as a find begins again: that was not it: {d}"
    assert not d["known"] and d["told"] == "Fz!", f"{who}, E-STOP as a find begins again: the count is {-d['out']:.0f} steps out, and it keeps the limits: {d}"


TMP = pathlib.Path(tempfile.mkdtemp(prefix="findlate-"))
try:
    exe = build_both(TMP, "late", MAIN)
    jobs = [(lib, what, name) for lib in LIBS for what in ("finds", "stops") for name in NAMES] + [(lib, "others", NAMES[0]) for lib in LIBS] + [(lib, "cramped", name) for lib in LIBS for name in NAMES[:2]]
    jobs.sort(key=lambda j: (j[2] != "slider", j[1]))              # the long ones first
    size = {"finds": N, "stops": N_STOPS, "others": dict.fromkeys(NAMES, 1), "cramped": dict.fromkeys(NAMES, 1)}
    answers = run_all([(exe[lib], what, NAMES.index(name), size[what][name]) for lib, what, name in jobs] + [(exe["ts3"], "kinds", 0, 0)], at_once=8)
    kinds = list(answers.pop())
    got = dict(zip(jobs, answers))
    for lib in LIBS:
        for name in NAMES:
            assert "stuck" not in got[lib, "finds", name], f"{LIB_NAME[lib]}, {name}: a find never ends: {got[lib, 'finds', name]['stuck']}"
            check_finds(lib, name, got[lib, "finds", name], kinds)
        print(f"{LIB_NAME[lib]}: limits found by a driver that notices late, or too early, end in no stop   OK")
        for name in NAMES:
            check_stops(lib, name, got[lib, "stops", name][f"{name}, E-STOP"])
        print(f"{LIB_NAME[lib]}: E-STOP at any moment, and limits that still fit or none                   OK")
        check_others(lib, got[lib, "others", NAMES[0]])
        check_begun_again(lib, got[lib, "others", NAMES[0]])
        for name in NAMES[:2]:
            check_cramped(lib, got[lib, "cramped", name])
        print(f"{LIB_NAME[lib]}: one after the other, each with the settings it began with, and begun\n"
              "              again when stalls may have been none                                 OK")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
