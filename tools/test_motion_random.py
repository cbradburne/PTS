"""Whatever a mount is sent, in whatever order, every axis stops where it should.

Until 2026-12-22 a move to a position was a rotation without an end, steered and
stopped by a loop that ran in one state only.  Three faults of that kind were
found one at a time, each by an axis that ran away (a zoom nudge during a move, a
person picked during a recall, a tracker's stop during one); and a recall that
landed on an axis already moving could overshoot by 100 mm, crawl for a minute or
never arrive.  Now every axis has one owner at a time and a move ends by itself,
in the step interrupt.  This looks for the next one before a mount finds it.

Random sequences of everything that moves a mount: recalls at all four presets,
slider-only recalls, nudges, slides, look-at moves, subjects chosen and dropped,
stops, E-STOPs, and three senders with sticks (the joystick, a tracker on pan and
tilt, a stick on slider and zoom) who overlap, change their minds and sometimes
go quiet without letting go; on mounts with any of their axes turned round.  Run
through the mount's own MountMotion.cpp on both step libraries
(mount_motion_rig.py), and again with the pass of loop() that takes 45 ms.  In
every one of them:

  the slider and the zoom never leave their travel, by so much as a step;
  an E-STOP stops everything there and then;
  nothing else changes an axis's speed harder than twice its fastest preset would,
  whatever takes it over from whatever, but a stick let go and the end of the travel;
  when the commands end everything comes to rest, and the mount says so;
  a last recall arrives, on all four axes to the step, in the time it needs;
  on the way it turns an axis round once at most, and passes the target only
  when the axis was too close and too fast to stop at twice its preset's rate;
  a last nudge moves its own axis by what was asked, from where it would have
  come to rest, and the others end where they do without it, which a copy of the
  whole run finds out; but for a recall, which it ends, and a head that is kept
  on a subject: these ease to rest without turning back;
  a stick let go has nothing any more, whatever the mount is doing;
  a subject chosen last has the head on it in the end, from wherever the slider
  ends, and turning to it without a jolt, whoever was turning the head before.

Then the same sequences on the motion code of before, which must fail them.

python3 tools/test_motion_random.py 12000 100: that many sequences of each kind
instead, from that seed on.  Worth doing after any change to the motion code: the
last two faults it found came up once in 1500.

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import pathlib
import shutil
import sys
import tempfile

from mount_motion_rig import CXX, LIB_NAME, LIBS, build, build_both, old_motion, run_all

if not CXX:
    print("no C++ compiler — skipping the mount's motion code.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

MAIN = r'''
#include "rig.h"
#include <string>
#include <sys/wait.h>
#include <unistd.h>

struct Dice {
    uint64_t s;
    uint32_t next() { s += 0x9E3779B97F4A7C15ull; uint64_t z = s; z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull; z = (z ^ (z >> 27)) * 0x94D049BB133111EBull; return (uint32_t)((z ^ (z >> 31)) >> 32); }
    int    of(int n)                 { return (int)(next() % (uint32_t)n); }
    double in(double lo, double hi)  { return lo + (hi - lo) * next() / 4294967295.0; }
    int    preset()                  { int k = of(10); return k < 1 ? 1 : k < 2 ? 2 : k < 5 ? 3 : 4; }
    int16_t stick()                  { return of(4) == 0 ? 0 : (int16_t)in(-1000, 1000); }
};

// The commands as the sketch carries them out (teensy41_mount.ino, dispatch()).
// Positions here are the motors' own; an axis that is turned round has them the
// other way about in a command, all but the zoom.
struct Mount : Rig {
    bool lookAt = false;
    int  sign[4] = {1, 1, 1, 1};
    using Rig::Rig;
    void turnRound(int axes) {                               // CMD_SET_ORIENTATION
        m->setOrientation(axes & 1, axes & 2, axes & 4, axes & 8);
        for (int i = 0; i < 4; i++) sign[i] = axes >> i & 1 ? -1 : 1;
        if (axes & 8) { m->setLimits(AXIS_ZOOM, -(int32_t)ZOOM_END, 0); put(3, -at(3)); }
    }
    void to(double pan, double tilt, double mm, double zoom, int pt, int sl) { recall(sign[0] * pan, sign[1] * tilt, sign[2] * mm, zoom, pt, sl); }
    void step(double pan, double tilt, double mm, double zoom, int preset) {     // CMD_MOVE_REL
        if (mm != 0 && lookAt && m->getLaSubjectId() != 0xFF) {
            const int32_t from = rest(AXIS_SLIDER, preset), by = st(2, mm);
            if (m->getState() == STATE_LOOK_AT_MOVE) { m->moveSliderTo(from + by, preset); return; }
            if (m->startLookAtMove(from, from + by, preset, 47)) return;
        }
        nudge(pan, tilt, mm, zoom, preset);
        if (lookAt && (pan != 0 || tilt != 0)) m->clearLaSubject();
    }
    void jog(uint8_t mask, const int16_t (&v)[4], int preset) {
        if (mask == 0x03) { if (lookAt && m->getLaSubjectId() != 0xFF) m->clearLaSubject(); m->jogPanTilt(v[0], v[1], preset); }
        else if (mask == 0x0C) m->jogSliderZoom(v[2], v[3], preset);
        else m->jog(v[0], v[1], v[2], v[3], preset, preset);
        if (mask != 0x0C && lookAt && (v[0] || v[1])) m->clearLaSubject();
    }
    void arrow(int dir, int preset, bool subject) {
        const int32_t to = sign[2] * (dir ? m->getMaxLimit(AXIS_SLIDER) : m->getMinLimit(AXIS_SLIDER));
        if (!subject) {
            if (m->getLaSubjectId() != 0xFF) m->clearLaSubject();
            if (m->getState() == STATE_LOOK_AT_MOVE) { m->moveSliderTo(to, preset); return; }
        }
        m->startLookAtMove(sign[2] * m->getPosition(AXIS_SLIDER), to, preset, 47);
    }
    void choose(int id, int preset) {                        // CMD_SWITCH_SUBJECT
        m->setActivePtPreset(preset);                        // (the dial)
        m->setLookAtSubject(400.0f * id, 300, 1500 + 300 * id, (uint8_t)id);
        if (m->getState() != STATE_LOOK_AT_MOVE && m->getState() != STATE_LOOK_AT_PRE_AIM) m->aimAtSubject(preset);
    }
    // How far the head is off that subject, degrees.
    std::array<double, 2> off(int id) const {
        const double x = 400.0 * id - sign[2] * at(2), z = 1500 + 300 * id;
        return {sign[0] * at(0) - std::atan2(x, z) * 180 / M_PI, sign[1] * at(1) - std::atan2(300, std::sqrt(x * x + z * z)) * 180 / M_PI};
    }
    // Part of a recall; and the head is kept on a subject, or on its way there before a slide.
    // (The old code has neither to ask, and a nudge of its was about all four axes.)
    template <class T> static auto whole(const T &m, int i, int) -> decltype((bool)m._glide[i].whole) { return m._glide[i].stage != 0 && m._glide[i].whole; }
    template <class T> static bool whole(const T &, int, long) { return true; }
    template <class T> static auto follows(const T &m, int) -> decltype(m._tracking()) { return m._tracking() || (m.getState() == STATE_LOOK_AT_PRE_AIM && m.getLaSubjectId() != 0xFF); }
    template <class T> static bool follows(const T &, long) { return false; }
    // Where everything ends if nothing more is asked of it: a copy of this whole program goes on and tells.
    struct End { int32_t at[4] = {}; int turned[4] = {}; double took = -1; };
    End left_alone(double s) {
        End e; int fd[2];
        if (pipe(fd)) exit(3);
        const pid_t copy = fork();
        if (copy == 0) {
            mark(); e.took = settle(s);
            for (int i = 0; i < 4; i++) { e.at[i] = m->getPosition((Axis)i); e.turned[i] = turned[i]; }
            _exit(write(fd[1], &e, sizeof e) != sizeof e);
        }
        close(fd[1]);
        if (read(fd[0], &e, sizeof e) != sizeof e) exit(3);
        close(fd[0]); waitpid(copy, nullptr, 0);
        return e;
    }
};

struct Sender { uint8_t mask; bool on = false, says = false; int16_t v[4] = {}; int preset = 4; double until = 0, heard = -9; };

// The hardest an axis may change speed: degrees/s2 (that much for the tracker, on a head
// that has to keep up with the slider), mm/s2 and steps/s2.
static const double HARDEST[4] = {60, 60, 90, 2500};
// A stick's speed, steps/s: the mount's own curve.
static double asks(const Rig &r, int i, int stick, int preset) { const double x = std::abs(stick) / 1000.0; return (0.3 * x + 0.7 * x * x * x) * r.preset(i, preset, preset)[0]; }

static double ideal(double steps, double v, double a) {      // from a standstill
    return steps >= v * v / a ? steps / v + v / a : 2 * std::sqrt(steps / a);
}

int main(int argc, char **argv) {
    const uint64_t seed = strtoull(argv[1], nullptr, 10);
    const int runs = atoi(argv[2]);
    const double gap = atof(argv[3]);
    const bool plain = argc > 4;                             // only what the old code's sketch could send
    int bad = 0, recalls = 0, moving = 0, subjects = 0, nudges = 0, went_on = 0;
    double worstLate = 0, worstJolt = 0, hardest[4] = {};
    for (int n = 0; n < runs; n++) {
        Dice d{seed * 1000003ull + (uint64_t)n};
        Mount r(5, 795, d.of(3) ? d.in(5, 795) : d.of(2) ? d.in(5, 30) : d.in(770, 795), d.in(0, ZOOM_END));
        r.gap = gap; r.gapEvery = d.of(2) ? 2 : 0.15; r.nextGap = g_now + d.in(0, 2);
        if (d.of(3) == 0) r.turnRound(d.of(16));
        r.lookAt = d.of(2) && !plain;
        r.m->setLookAtMode(r.lookAt);
        r.m->setLookAtRef(0, 0);
        double least[2] = {1e9, 1e9}, most[2] = {-1e9, -1e9};
        auto seen = [&] { for (int i = 0; i < 2; i++) { least[i] = std::min(least[i], r.lo[i + 2]); most[i] = std::max(most[i], r.hi[i + 2]); } };
        std::string log, why; char b[160], w[260];
        #define SAY(...) do { snprintf(b, sizeof b, __VA_ARGS__); log += b; } while (0)
        Sender s[3] = {{0x0F}, {0x03}, {0x0C}};
        // An axis may change speed as it likes for a moment: it has been stopped.
        double stopped[4] = {-1, -1, -1, -1};
        auto stops = [&](int mask) { for (int i = 0; i < 4; i++) if (mask >> i & 1) stopped[i] = std::max(stopped[i], g_now + 0.13 + gap); };
        auto jog = [&](Sender &x, const int16_t (&v)[4], int preset) {
            for (int i = 0; i < 4; i++) if ((x.mask >> i & 1) && r.m->_jog_dir[i] != 0 && asks(r, i, v[i], preset) < 1.01) stops(1 << i);
            r.jog(x.mask, v, preset);
            for (int i = 0; i < 4 && !plain; i++) if ((x.mask >> i & 1) && v[i] == 0 && r.m->_jog_dir[i] != 0) { snprintf(w, sizeof w, "axis %d is still under a stick that was let go, after \"%s\"; ", i, log.c_str() + (log.size() > 60 ? log.size() - 60 : 0)); why += w; }
        };
        double worst[4] = {};
        r.watch = [&] {
            for (auto &x : s) if (g_now - x.heard > 0.45)    // gone quiet: about to be stopped
                for (int i = 0; i < 4; i++) if ((x.mask >> i & 1) && r.m->_jog_dir[i] != 0) stops(1 << i);
            for (int i = 0; i < 4; i++) {
                if (g_now < stopped[i]) continue;
                const double j = r.jolt(i);
                if (j < 0.9 * HARDEST[i]) { worst[i] = std::max(worst[i], j); continue; }
                // Close to its end an axis stops as hard as it takes, or twice that if it has to turn round;
                // and at that rate until it stands.
                const double v = std::max(std::fabs(r.speed(i)), std::fabs(r.now(i))) + j * 0.05 / UNIT[i], at = r.at(i) / UNIT[i];
                if (i > 1 && std::min(std::fabs(at - r.m->getMinLimit((Axis)i)), std::fabs(r.m->getMaxLimit((Axis)i) - at)) < v * v / (2 * r.preset(i, 4, 4)[1]) + 400) { stopped[i] = g_now + v * UNIT[i] / j; continue; }
                if (j < HARDEST[i]) { worst[i] = std::max(worst[i], j); continue; }
                snprintf(w, sizeof w, "axis %d changes speed by %.0f/s2, to %.1f/s, after \"%s\"; ", i, j, r.speed(i) * UNIT[i], log.c_str() + (log.size() > 60 ? log.size() - 60 : 0)); why += w;
                stopped[i] = g_now + 0.5;
            }
        };
        auto send = [&] {                                    // every 50 ms, all who hold a stick
            for (auto &x : s) {
                if (!x.on) continue;
                if (g_now >= x.until) { x.on = false; if (x.says) { const int16_t z[4] = {}; jog(x, z, x.preset); } continue; }
                if (d.of(6) == 0) for (auto &v : x.v) v = d.stick();
                jog(x, x.v, x.preset); x.heard = g_now;
            }
        };
        auto recall = [&](bool near) {
            const int pt = near ? d.preset() : 3 + d.of(2), sl = near ? d.preset() : 3 + d.of(2);
            double k = near ? 0.05 : 1;                      // the slow presets go short ways
            double pan = r.at(0) + k * d.in(-60, 60), tilt = r.at(1) + k * d.in(-30, 30), mm = r.at(2) + k * d.in(-500, 500), zoom = std::round(r.at(3) + k * d.in(-9000, 9000));
            if (d.of(3) == 0) tilt = r.at(1) + d.in(-0.02, 0.02);    // some axes have next to nowhere to go
            if (d.of(4) == 0) mm = r.at(2) + d.in(-1, 1);
            if (d.of(8) == 0) pan = r.at(0);
            seen(); r.to(pan, tilt, mm, zoom, pt, sl);
            SAY(" recall(%.2f,%.2f,%.1f,%.0f p%d%d)", pan, tilt, mm, zoom, pt, sl);
            struct { int32_t to[4]; int pt, sl; } t = {{Rig::st(0, pan), Rig::st(1, tilt), Rig::st(2, mm), Rig::st(3, zoom)}, pt, sl};
            for (int i = 2; i < 4; i++) t.to[i] = std::min(std::max(t.to[i], r.m->getMinLimit((Axis)i)), r.m->getMaxLimit((Axis)i));
            return t;
        };
        for (int k = 0, steps = 3 + d.of(10); k < steps; k++) {
            const int what = d.of(plain ? 9 : 14);
            if (what < 3)       recall(d.of(3) == 0);
            else if (what == 3) { double mm = d.in(-50, 850); int p = 3 + d.of(2); seen(); r.rail(r.sign[2] * mm, p); SAY(" rail(%.0f p%d)", mm, p); }
            else if (what < 7)  {
                Sender &x = s[d.of(3)];
                x.on = true; x.says = d.of(4) != 0; x.preset = d.preset(); x.until = g_now + d.in(0.02, 3);
                for (auto &v : x.v) v = d.stick();
                SAY(" stick%02x(%d,%d,%d,%d p%d %.2fs%s)", x.mask, x.v[0], x.v[1], x.v[2], x.v[3], x.preset, x.until - g_now, x.says ? "" : " then quiet");
            }
            else if (what == 7) { const int16_t z[4] = {}; Sender &x = s[d.of(3)]; jog(x, z, d.preset()); SAY(" zero"); }
            else if (what == 8) { stops(15); if (d.of(2)) { r.m->emergencyStop(); SAY(" E-STOP"); if (r.turning()) why = "an E-STOP leaves a motor turning; "; } else { r.m->stopAll(); SAY(" stop"); } }
            else if (what < 11) { int x = d.of(4), p = d.preset(); double by = d.in(-10, 10); seen(); r.step(x == 0 ? by : 0, x == 1 ? by : 0, x == 2 ? by : 0, x == 3 ? 50 * by : 0, p); SAY(" nudge(%d %.2f p%d)", x, by, p); }
            else if (what == 11) { int dir = d.of(2), p = 3 + d.of(2); r.arrow(dir, p, false); SAY(" slide(%d p%d)", dir, p); }
            else if (what == 12 && r.lookAt) { int id = d.of(4), p = 3 + d.of(2); r.choose(id, p); SAY(" subject(%d)", id); if (d.of(2)) { int dir = d.of(2); r.arrow(dir, p, true); SAY(" look-at(%d)", dir); } }
            else if (what == 13) { if (d.of(2)) { r.m->clearLaSubject(); SAY(" drop"); } else { r.m->stopLookAtMove(); SAY(" end"); } }
            double t = d.of(3) == 0 ? d.in(0.001, 0.2) : d.in(0.02, 2.5);
            r.run(t, send);
            SAY(" +%.3f", t);
        }
        // The commands end: the senders let go, or just go quiet.
        for (auto &x : s) if (x.on) { x.until = 0; if (x.says) SAY(" let go"); }
        send();
        const int last = d.of(r.lookAt ? 8 : 7);              // 0: nothing, 1 or 2: a nudge, 7: a subject, or a recall
        if (last && d.of(2)) { double t = d.in(0, 0.6); r.run(t); SAY(" +%.3f", t); }
        double sp[4], at0[4];
        bool any = false;
        for (int i = 0; i < 4; i++) { sp[i] = r.now(i); at0[i] = r.at(i) / UNIT[i]; any = any || std::fabs(sp[i]) > 200; }
        if (last == 7) {                                     // a subject
            const int id = d.of(4), p = 3 + d.of(2);
            // A slide goes on, and may still have to turn round for it; so may an axis under a stick.
            const bool slides = r.m->_jog_vel[2] || r.m->getState() == STATE_LOOK_AT_PRE_AIM || (r.m->getState() != STATE_MOVING_TO_POS && r.bound(2));
            const bool zooms = r.m->_jog_vel[3];
            for (int i = 0; i < 2; i++) { hardest[i] = std::max(hardest[i], worst[i]); worst[i] = 0; }
            seen(); r.mark(); r.choose(id, p); SAY(" subject(%d p%d)", id, p); subjects++;
            if (r.settle(100) < 0) { snprintf(w, sizeof w, "not at rest 100 s after a subject, state %d, turning %d; ", (int)r.m->getState(), r.m->movingMask()); why += w; }
            const auto off = r.off(id);
            if (std::max(std::fabs(off[0]), std::fabs(off[1])) > 0.06) { snprintf(w, sizeof w, "the head ends %.2f, %.2f degrees off the subject; ", off[0], off[1]); why += w; }
            const double jolt = std::max(worst[0], worst[1]);
            worstJolt = std::max(worstJolt, jolt);
            if (jolt > 40 + 300 * gap) { snprintf(w, sizeof w, "the head changes speed by %.0f degrees/s2 for a subject; ", jolt); why += w; }
            if (r.turned[2] > slides || r.turned[3] > zooms) { snprintf(w, sizeof w, "the slider turns round %d times on it, the zoom %d; ", r.turned[2], r.turned[3]); why += w; }
        } else if (last > 2) {                               // one last recall, on whatever is still moving
            auto t = recall(d.of(4) == 0);
            recalls++; moving += any;
            // The time it needs, each axis from a standstill, and a second to stop first.
            double need = 0;
            for (int i = 0; i < 4; i++) {
                const auto [v, a] = r.preset(i, t.pt, t.sl);
                need = std::max(need, ideal(std::fabs(t.to[i] - at0[i]) + std::fabs(sp[i]) / 2, v, a) + std::fabs(sp[i]) / std::max(v, std::fabs(sp[i])));
            }
            const double took = r.settle(need * 1.1 + 1.0);
            worstLate = std::max(worstLate, took - need);
            if (took < 0) { snprintf(w, sizeof w, "the last recall needs %.1f s and is not over after %.1f; ", need, need * 1.1 + 1.0); why += w; }
            for (int i = 0; i < 4; i++) {
                const int32_t p = r.m->getPosition((Axis)i);
                if (took >= 0 && p != t.to[i]) { snprintf(w, sizeof w, "axis %d ends %d steps off; ", i, (int)(p - t.to[i])); why += w; }
                // Between where it was and the target, and no further: but for the way it runs on
                // in when it has to turn round, or is too close to stop (at twice its preset's rate).
                const double way = t.to[i] - at0[i], v = std::fabs(sp[i]), dir = sp[i] < 0 || (sp[i] == 0 && way < 0) ? -1 : 1;
                const double a = std::max(r.preset(i, t.pt, t.sl)[1], v) * (way * dir > v * 0.001 ? 2 : 1);
                const double on = dir > 0 ? r.hi[i] / UNIT[i] - at0[i] : at0[i] - r.lo[i] / UNIT[i];      // the way it was going
                const double off = dir > 0 ? at0[i] - r.lo[i] / UNIT[i] : r.hi[i] / UNIT[i] - at0[i];     // the other way
                const double may = std::max(way * dir, v * v / (2 * a) * 1.1 + 0.06 * v);
                // (3 % more for an axis that was speeding up: it may make one more step, and be that
                // much faster, between being asked where it is and getting its command.)
                if (on > may * 1.03 + 1.5)                       { snprintf(w, sizeof w, "axis %d goes %.0f steps on, %.0f would do; ", i, on, may); why += w; }
                if (off > std::max(0.0, -way * dir) + 1.5)       { snprintf(w, sizeof w, "axis %d comes back %.0f steps, to a target %.0f behind it; ", i, off, -way * dir); why += w; }
                if (r.turned[i] > 1) { snprintf(w, sizeof w, "axis %d turns round %d times; ", i, r.turned[i]); why += w; }
            }
        } else if (last) {                                   // or a nudge
            const int x = d.of(4), p = d.preset();
            const int32_t by = Rig::st(x, x == 3 ? d.in(-500, 500) : d.in(-10, 10));
            const double u = by * UNIT[x];
            // Any but the zoom's ends a recall, and one for the head takes it off a subject.  The slider's
            // is a look-at move, if there is a subject.  All else is left alone.
            const bool followed = Mount::follows(*r.m, 0);
            const int subject = x == 2 && r.lookAt ? r.m->getLaSubjectId() : 0xFF;
            bool own[4], rests[4]; double quiet[4];
            for (int i = 0; i < 4; i++) {
                own[i]   = i == x && (by != 0 || plain);
                rests[i] = plain || (by != 0 && ((x != 3 && Mount::whole(*r.m, i, 0)) || (x < 2 && i < 2 && followed)));
                quiet[i] = r.m->_jog_dir[i] ? 1.3 * std::max(std::fabs(sp[i]), asks(r, i, r.m->_jog_vel[i], r.m->_jog_preset[i])) * (0.002 + gap) : 0;     // a stick's end may come a pass later
            }
            const Mount::End alone = plain ? Mount::End() : r.left_alone(100);
            nudges++;
            seen(); r.mark();
            if (plain) r.nudge(x == 0 ? u : 0, x == 1 ? u : 0, x == 2 ? u : 0, x == 3 ? u : 0, p);
            else       r.step(x == 0 ? u : 0, x == 1 ? u : 0, x == 2 ? u : 0, x == 3 ? u : 0, p);
            SAY(" nudge(%d %.2f p%d)", x, u, p);
            if (r.settle(100) < 0) { snprintf(w, sizeof w, "not at rest 100 s after a nudge, state %d, turning %d; ", (int)r.m->getState(), r.m->movingMask()); why += w; }
            if (subject != 0xFF && by != 0 && !plain) {
                const auto off = r.off(subject);
                if (std::max(std::fabs(off[0]), std::fabs(off[1])) > 0.06) { snprintf(w, sizeof w, "the head ends %.2f, %.2f degrees off the subject after a slider nudge; ", off[0], off[1]); why += w; }
            }
            for (int i = 0; i < 4; i++) {
                if (subject != 0xFF && by != 0 && !plain && i < 2) continue;        // on the subject
                // At its preset's rate; let go of by a subject, at that of the dial it was followed at.
                const double a = followed && i < 2 && i != x ? std::min(r.preset(i, p, p)[1], r.preset(i, r.m->_la_pt_preset, p)[1]) : r.preset(i, p, p)[1];
                const double v = std::fabs(sp[i]), dir = sp[i] < 0 ? -1 : 1, on = v * v / (2 * std::max(a, v)) * 1.1 + 0.06 * v + 1.5;
                const int32_t lo = r.m->getMinLimit((Axis)i), hi = r.m->getMaxLimit((Axis)i);
                double from = at0[i] + std::min(0.0, dir * on) - 1.5, to = at0[i] + std::max(0.0, dir * on) + 1.5;      // where it comes to rest
                if (i == x) { from += r.sign[i] * by; to += r.sign[i] * by; }
                if (i > 1) { from = std::min(std::max(from, (double)lo), (double)hi); to = std::min(std::max(to, (double)lo), (double)hi); }
                const int32_t e = r.m->getPosition((Axis)i);
                if (!own[i] && !rests[i]) {
                    went_on += alone.at[i] != (int32_t)std::lround(at0[i]);
                    if (std::abs(e - alone.at[i]) > (followed && i < 2 ? 128 : 2 + quiet[i])) { snprintf(w, sizeof w, "axis %d ends %d steps from where it does without a nudge of %d; ", i, e - alone.at[i], x); why += w; }
                    if (r.turned[i] > alone.turned[i] && !(followed && i < 2)) { snprintf(w, sizeof w, "axis %d turns round %d times beside a nudge of %d, without it %d; ", i, (int)r.turned[i], x, alone.turned[i]); why += w; }
                    continue;
                }
                if (e < from || e > to) { snprintf(w, sizeof w, "axis %d ends %.0f steps on, not %.0f to %.0f; ", i, e - at0[i], from - at0[i], to - at0[i]); why += w; }
                if (r.turned[i] > (i == x)) { snprintf(w, sizeof w, "axis %d turns round %d times on a nudge of %d; ", i, r.turned[i], x); why += w; }
            }
        } else {
            const double t0 = g_now;
            if (r.settle(100) < 0) { snprintf(w, sizeof w, "not at rest %.0f s after the last command, state %d, turning %d; ", g_now - t0, (int)r.m->getState(), r.m->movingMask()); why += w; }
        }
        // At rest it stays, a subject still selected or not, until a stick or a command moves
        // it: a jog of nothing does not, and the zoom moves the zoom.
        if (why.empty()) {
            const auto shot = r.here();
            const int16_t none[4] = {}, in[4] = {0, 0, 0, (int16_t)(d.of(2) ? 700 : -700)};
            for (auto &x : s) r.jog(x.mask, none, d.preset());
            r.run(0.2);
            if (r.here() != shot || r.turning() || r.m->getState() != STATE_IDLE) { snprintf(w, sizeof w, "jogs of nothing set a mount at rest going, state %d, turning %d; ", (int)r.m->getState(), r.m->movingMask()); why += w; }
            r.jog(d.of(2) ? 0x0F : 0x0C, in, 4);
            r.run(0.2);
            for (int i = 0; i < 3; i++) if (r.here()[i] != shot[i]) { snprintf(w, sizeof w, "the zoom's stick moves axis %d; ", i); why += w; }
        }
        seen();
        if (least[0] < 5 - 1e-3 || most[0] > 795 + 1e-3) { snprintf(w, sizeof w, "the slider went from %.3f to %.3f mm, its ends are 5 and 795; ", least[0], most[0]); why += w; }
        if (least[1] < r.m->getMinLimit(AXIS_ZOOM) || most[1] > r.m->getMaxLimit(AXIS_ZOOM)) { snprintf(w, sizeof w, "the zoom went from %.0f to %.0f, its ends are %d and %d; ", least[1], most[1], r.m->getMinLimit(AXIS_ZOOM), r.m->getMaxLimit(AXIS_ZOOM)); why += w; }
        for (int i = 0; i < 4; i++) hardest[i] = std::max(hardest[i], worst[i]);
        if (!why.empty() && ++bad <= 4 && !plain) fprintf(stderr, "   run %d: %s\n      %s\n", n, why.c_str(), log.c_str());
    }
    printf("{\"name\":\"random\",\"runs\":%d,\"bad\":%d,\"recalls\":%d,\"moving\":%d,\"late\":%.2f,\"subjects\":%d,\"nudges\":%d,\"went_on\":%d,\"jolt\":%.1f,\"hardest\":[%.0f,%.0f,%.0f,%.0f]}\n", runs, bad, recalls, moving, worstLate, subjects, nudges, went_on, worstJolt, hardest[0], hardest[1], hardest[2], hardest[3]);
}
'''

# How many of each kind: enough for a fault that comes up once in 500.  A long
# run takes its own numbers, and is worth it after a change to the motion code.
RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 600
SEED = int(sys.argv[2]) if len(sys.argv) > 2 else 1

TMP = pathlib.Path(tempfile.mkdtemp(prefix="random-"))
try:
    kinds = [(lib, gap) for lib in LIBS for gap in (0, 0.045)]
    exe = build_both(TMP, "random", MAIN)
    old_tree = old_motion(TMP)
    jobs = [(exe[lib], SEED, RUNS, gap) for lib, gap in kinds]
    if old_tree:
        jobs.append((build(TMP, "random-old", MAIN, tree=old_tree), SEED, 150, 0, "old"))
    answers = [a["random"] for a in run_all(jobs)]

    print("1. the motion code as it is:")
    for (lib, gap), a in zip(kinds, answers):
        what = f"{LIB_NAME[lib]}, " + ("with 45 ms passes of loop()" if gap else "loop() every ms")
        assert a["bad"] == 0, f"{what}: {a['bad']} of {a['runs']} sequences go wrong; the first of them are above"
        assert a["recalls"] > 0.45 * RUNS and a["moving"] > 0.22 * RUNS, \
            f"{what}: too few of the last recalls land on a moving mount for these sequences to test it: {a}"
        assert a["nudges"] > 0.2 * RUNS and a["went_on"] > 0.2 * a["nudges"], \
            f"{what}: too few of the last nudges have another axis moving beside them: {a}"
        print(f"   {what:46} {a['runs']} sequences, {a['moving']} of the last\n"
              f"   {'':46} recalls on a moving mount; {a['nudges']} last\n"
              f"   {'':46} nudges, and {a['went_on']} axes went on   OK")

    print("\n2. and as it was before 2026-12-21, on the same kind of sequence:")
    if old_tree:
        a = answers[-1]
        assert a["bad"] > 0.3 * a["runs"], f"the old code goes wrong in {a['bad']} of {a['runs']} only: can these sequences see its faults?"
        print(f"   goes wrong in {a['bad']} of {a['runs']}   OK")
    else:
        print("   not in this copy's history: skipped")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
