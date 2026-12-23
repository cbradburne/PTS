"""Look-at moves, slides and subject switches, run on the mount's own motion code.

What the operator asked for, a piece at a time, and what has gone wrong with it:

  the swing        before a look-at move the head turns to the subject at the
                   pan/tilt dial, pan and tilt landing together, and only then
                   does the slider set off (2026-11-18: "too fast to use on a
                   live camera")
  the move         keeps the head on the subject, and ends when the SHOT has
                   arrived, not when the rail has (2026-08-27: a switch near the
                   end of the rail left the camera between two people)
  the joystick     takes pan and tilt from a look-at move and drops the subject;
                   the slider carries on; a subject chosen again takes them back
                   without a lurch (2026-08-27)
  one slide        "set the slider moving to 1 end, select a subject ... select
                   cv tracking person ... use the joystick ... reselect a subject
                   all without the slider blipping" (2026-10-15)
  by hand          a slide with the stick keeps the head on the subject, also on
                   one chosen on the way.  Until 2026-12-22 the head did not
                   follow at all on a mount that had made no look-at move since
                   it was switched on; choosing a subject braked the slider from
                   40 mm/s to 2; and with the stick let go in the same moment the
                   head stayed where it was, every screen showing it as chosen.
                   Begun with the head elsewhere, on a recalled shot or in a turn
                   that the slide cuts short, it threw the head across to the
                   subject at 13.5 degrees/s, at any dial
  a moving head    turns to the subject chosen from the speed it has, whoever was
                   turning it.  Until 2026-12-22 it was stopped dead first, from
                   12 degrees/s in a tenth of a second; the same subject pressed
                   twice threw it across at 13.5 degrees/s, at any dial; and one
                   chosen during the swing had it finish the swing to the subject
                   given up, and then thrown across at 22
  the slider sent  somewhere else during the swing waits for the head like the
                   move it changes.  It set off at once, the head landed where
                   the slider had been, was snapped after it, and the slider then
                   went to the end it had been given first
  close and fast   a subject 21 cm from the rail, passed at 100 mm/s, turns the head
                   at 27 degrees/s, and it stays on it: in a look-at move, by hand,
                   turned round half-way, and through a switch, to it or from it.  Until 2026-12-23 the
                   head went by its distance from the aim alone.  It trailed by 0.05 s
                   at any speed, and past 12 degrees/s it was held to 13.5, as if that
                   were a switch: 28 degrees behind, and at the end of the rail it was
                   still catching up
  standing still   a subject chosen on a parked mount: pan and tilt land together
                   (2026-08-27: 5.8 s apart), and nothing else moves

Each is played over both step libraries, with and without the pass of loop() that
takes 45 ms, as the sketch carries the commands out.

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import math
import pathlib
import shutil
import tempfile

from mount_motion_rig import CXX, LIB_NAME, LIBS, build, build_both, old_motion, run_all

if not CXX:
    print("no C++ compiler — skipping the mount's motion code.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

MAIN = r'''
#include "rig.h"
static double GAP = 0;
static const float WHO[10][3] = {{400, 100, 1500}, {900, -150, 2000}, {-500, 200, 1200}, {1500, 200, 1500},    // mm: along the rail, up, away
                                {400,   0, 1500}, {900,    0, 2000}, {-500,   0, 1200}, {1500,   0, 1500},    // and all of them level with the camera
                                {400, -214, 211}, {400, 0, 100}};                                             // close: Subj 5 of the bench mount; and closer still
static void aimOf(int who, double mm, double &pan, double &tilt) {
    const double x = WHO[who][0] - mm, y = WHO[who][1], z = WHO[who][2];
    pan = std::atan2(x, z) * 180 / M_PI; tilt = std::atan2(y, std::sqrt(x * x + z * z)) * 180 / M_PI;
}
struct Mount : Rig {
    int who = -1;
    std::vector<double> rail;           // where the slider is, every 0.1 s
    double off = 0, top = 0;            // the furthest the head has been from the aim; its top speed, degrees/s
    double from = 0;
    bool left = false, idle = false;    // the state has left the move; the mount has called itself idle
    bool kept = false;                  // a stick took pan or tilt from a look-at move, and it kept its subject
    double over = -99;                  // the furthest the pan has been past the aim, to the right
    Mount(double startMm = 100, bool ref = true) : Rig(0, RAIL_MM, startMm, 1000) {
        gap = GAP; m->setLookAtMode(true); if (ref) m->setLookAtRef(0, 0); setDial(4); from = g_now;
    }
    // The sketch's commands.
    void choose(int w) {                                                // CMD_SWITCH_SUBJECT
        who = w; m->setLookAtSubject(WHO[w][0], WHO[w][1], WHO[w][2], w);
        if (m->getState() != STATE_LOOK_AT_MOVE && m->getState() != STATE_LOOK_AT_PRE_AIM) m->aimAtSubject(dial);
    }
    bool lookAt(int w, double mm, int sl = 4) {                         // CMD_START_LOOK_AT_MOVE
        who = w; m->setLookAtSubject(WHO[w][0], WHO[w][1], WHO[w][2], w); return slide(mm, sl);
    }
    void drop() { who = -1; m->clearLaSubject(); }
    void cv(int pan, int tilt) { if (m->getLaSubjectId() != 0xFF) drop(); m->jogPanTilt(pan, tilt, dial); }      // CMD_JOG, mask 0x03
    void stick(int pan, int tilt, int slider, int zoom) {               // CMD_JOG
        m->jog(pan, tilt, slider, zoom, dial, 4);
        if (!pan && !tilt) return;
        kept = kept || (m->getState() == STATE_LOOK_AT_MOVE && m->getLaSubjectId() != 0xFF);
        drop();
    }
    int dial;
    void setDial(int d) { dial = d; m->setActivePtPreset(d); }
    double error() const { if (who < 0) return 0; double p, t; aimOf(who, at(2), p, t); return std::max(std::fabs(at(0) - p), std::fabs(at(1) - t)); }
    // On for s seconds, or until done() says so; each() every 50 ms.
    double go(double s, const std::function<void()> &each = nullptr, const std::function<bool()> &done = nullptr) {
        const double t0 = g_now; double next = g_now;
        while (g_now - t0 < s - 1e-9) {
            if (each && g_now >= next - 1e-9) { each(); next += 0.05; }
            pass();
            if (g_now - from >= 0.1 * rail.size()) rail.push_back(at(2));
            off = std::max(off, error()); top = std::max(top, std::max(std::fabs(speed(0) * UNIT[0]), std::fabs(speed(1) * UNIT[1])));
            left = left || m->getState() != STATE_LOOK_AT_MOVE; idle = idle || m->getState() == STATE_IDLE;
            if (who >= 0) { double p, t; aimOf(who, at(2), p, t); over = std::max(over, at(0) - p); }
            if (done && done()) return g_now - t0;
        }
        return done ? -1 : s;
    }
    double end(double s, const std::function<void()> &each = nullptr) { return go(s, each, [&] { return m->getState() == STATE_IDLE && !turning(); }); }
    void fresh() { off = top = 0; left = idle = kept = false; over = -99; mark(); }
    void say(const std::string &name, double took = 0) {
        double p = 0, t = 0; if (who >= 0) aimOf(who, at(2), p, t);
        printf("{\"name\":\"%s\",\"took\":%.3f,\"state\":%d,\"turning\":%d,\"held\":%d,\"left\":%d,\"idle\":%d,\"kept\":%d,\"over\":%.4f,\"at\":[%.4f,%.4f,%.4f,%.1f],\"aim\":[%.4f,%.4f],\"off\":%.4f,\"top\":%.3f,"
               "\"hi\":[%.4f,%.4f],\"lo\":[%.4f,%.4f],\"rate\":%.1f,\"turned\":[%d,%d,%d],\"slow\":%.3f,\"rail\":[", name.c_str(), took, (int)m->getState(), m->movingMask(), m->getLaSubjectId(), left, idle, kept, over,
               at(0), at(1), at(2), at(3), p, t, off, top, hi[0], hi[1], lo[0], lo[1], std::max(rate[0], rate[1]), turned[0], turned[1], turned[2], now(2) * MM);
        for (size_t i = 0; i < rail.size(); i++) printf("%s%.2f", i ? "," : "", rail[i]);
        printf("]}\n");
    }
};

int main(int, char **argv) {
    GAP = atof(argv[1]);

    // The swing, at each dial; then the move.
    for (int d = 1; d <= 4; d++) {
        const std::string n = "dial " + std::to_string(d);
        Mount r; r.setDial(d); r.lookAt(0, 700);
        double landed[2] = {}; const double t0 = g_now;
        const double t = r.go(60, [&] { }, [&] { for (int i = 0; i < 2; i++) if (r.turning(i)) landed[i] = g_now - t0; return r.m->getState() != STATE_LOOK_AT_PRE_AIM; });
        r.say(n + ": the swing", t); printf("{\"name\":\"%s: pan and tilt land\",\"at\":[%.3f,%.3f]}\n", n.c_str(), landed[0], landed[1]);
        r.fresh(); const double t2 = r.end(60); r.say(n + ": the move", t2);
        r.fresh(); r.lookAt(0, 200); r.go(0.2); r.say(n + ": straight back");
    }
    { Mount r; r.recall(-20, 0, 300, 5000, 4); r.go(2); const double mm = r.at(2), zoom = r.at(3); r.fresh(); r.lookAt(0, 700);
      r.go(60, nullptr, [&] { return r.m->getState() != STATE_LOOK_AT_PRE_AIM; }); r.say("a look-at move on top of a recall");
      printf("{\"name\":\"  how far the slider and the zoom run on\",\"at\":[%.3f,%.1f]}\n", r.at(2) - mm, r.at(3) - zoom); const double t = r.end(60); r.say("  its end", t); }
    // ...on top of another: further on the way it is going.
    { Mount r; r.lookAt(0, 700); r.go(8); r.fresh(); r.slide(750, 4); double least = 99; r.go(3, nullptr, [&] { least = std::min(least, r.now(2) * MM); return false; }); r.say("sent on in a look-at move", least);
      const double t = r.end(60); r.say("  to the new end", t); }
    // ...and as the head goes past the subject at 15 degrees/s, to the right.
    { Mount r; r.recall(-20, 3.7402, 100, 1000, 4); r.end(60); r.recall(40, 3.7402, 100, 1000, 4); r.go(20, nullptr, [&] { return r.at(0) > 11.3099 - 0.02; }); r.fresh(); r.lookAt(0, 700);
      const double t = r.go(20, nullptr, [&] { return r.m->getState() != STATE_LOOK_AT_PRE_AIM; }); r.say("sent as the head goes past", t); }
    // The subject dropped in the swing.
    { Mount r; r.lookAt(3, 700); r.go(1); const double was = r.at(0), had = r.speed(0) * UNIT[0]; r.fresh(); r.drop(); const double t = r.go(20, nullptr, [&] { return r.turning(2); });
      r.go(2); r.say("dropped in the swing", t); printf("{\"name\":\"  the pan\",\"at\":[%.4f,%.3f]}\n", was, had); const double t2 = r.end(60); r.say("  and the slider goes on", t2); }

    // A switch just before the end of the rail, at a fast dial and the slowest.
    for (int d : {4, 1}) { Mount r(100); r.lookAt(0, 500); r.go(60, nullptr, [&] { return r.at(2) > 480; }); r.setDial(d); r.choose(1); r.fresh();
        const double t = r.go(60, nullptr, [&] { return !r.turning(2); }); r.say("dial " + std::to_string(d) + ": the rail has ended", t); const double t2 = r.end(90); r.say("dial " + std::to_string(d) + ": the switch has too", t2); }

    // One slide, from end to end: left alone, and with everything handed about on it.
    { Mount r; r.slide(700, 4); r.go(17); r.say("a slide left alone"); }
    { Mount r; r.slide(700, 4); r.left = false;
      r.go(1); r.choose(0); r.go(3);                    r.say("handed about: to a subject");
      r.go(2, [&] { r.cv(200, -100); });                r.say("handed about: to CV Track");
      r.cv(0, 0); r.go(0.5);                            r.say("handed about: CV Track holds");
      r.go(1, [&] { r.stick(-500, 300, 0, 0); });       r.say("handed about: to the joystick");
      r.stick(0, 0, 0, 0); r.go(0.5);                   r.say("handed about: let go");
      r.choose(1); r.fresh(); r.go(4);                  r.say("handed about: to another subject");
      r.choose(2); r.go(0.7); r.choose(0); r.go(3);     r.say("handed about: and two more");
      const double t = r.go(1.3); r.say("handed about: the end", t); }
    { Mount r; r.lookAt(0, 700); r.go(60, [&] { r.stick(0, 0, 0, 0); }, [&] { return r.at(2) > 300; }); r.fresh(); const double t = r.end(60, [&] { r.stick(0, 0, 0, 0); }); r.say("centred sticks all the way", t); }
    { Mount r; r.lookAt(0, 700); r.go(6); r.fresh(); const double t = r.end(60, [&] { if (g_now - r.since < 3) r.stick(0, 0, -1000, 0); }); r.say("the slider's stick on a look-at move", t); }
    { Mount r; r.lookAt(0, 700); r.go(6); r.fresh(); r.go(2, [&] { r.stick(500, 0, 0, 0); }); r.say("the pan's stick on a look-at move"); }
    { Mount r; r.slide(300, 4); r.fresh(); r.go(8, [&] { r.cv(300, 0); }); r.say("CV Track across the end of the rail"); r.cv(0, 0); const double t = r.end(5); r.say("  and let go", t); }
    { Mount r(300, false); r.m->_limits_set[2] = false; const bool ok = r.slide(700, 4); r.go(0.5); r.say("a slide without limits", ok); }
    { Mount r(300, false); const bool ok = r.slide(700, 4); r.go(0.5); r.say("a slide without a reference", ok); }
    { Mount r(300, false); const bool ok = r.lookAt(0, 700); r.go(0.5); r.say("a look-at move without a reference", ok); }
    { Mount r(300); r.m->findLimits(AXIS_SLIDER, nullptr); r.go(0.5); const bool ok = r.slide(700, 4); r.go(0.1); r.say("a slide in a limit find", ok); }
    { Mount r(300); r.m->findLimits(AXIS_SLIDER, nullptr); r.go(0.5); const bool ok = r.lookAt(0, 700); r.go(0.1); r.say("a look-at move in a limit find", ok); }

    // Slider nudges with a subject: each tap goes on from where the slider would
    // come to rest: 100 mm and 50; 140 a second later, and 50; 160 and 50.
    { Mount r; r.lookAt(0, 100.1); r.end(60); r.rail.clear(); r.from = g_now; r.fresh();
      auto tap = [&](double mm) { const double end = r.rest(2, 4) * MM + mm; if (r.m->getState() == STATE_LOOK_AT_MOVE) r.m->moveSliderTo(Rig::st(2, end), 4); else r.slide(end, 4); };
      tap(50); r.go(1); tap(50); r.go(0.5); tap(50); const double t = r.end(60); r.say("three taps", t); }

    // By hand.
    { Mount r; r.choose(0); r.end(20); r.fresh(); r.go(8, [&] { r.stick(0, 0, 1000, 0); }); r.say("a slide by hand, just switched on"); }
    { Mount r; r.lookAt(0, 100.1); r.end(60); r.fresh(); r.go(8, [&] { r.stick(0, 0, 1000, 0); }); r.say("a slide by hand"); r.stick(0, 0, 0, 0); const double t = r.end(20); r.say("  let go", t); }
    { Mount r; r.lookAt(0, 100.1); r.end(60); r.m->setLookAtMode(false); r.fresh(); r.go(3, [&] { r.stick(0, 0, 1000, 0); }); r.say("by hand, look-at mode off"); }
    { Mount r(100, false); r.who = 0; r.m->_la_subject_id = 0; r.go(3, [&] { r.stick(0, 0, 1000, 0); }); r.say("by hand, no reference"); }
    { Mount r; r.go(2, [&] { r.stick(0, 0, 1000, 500); }); r.fresh(); r.choose(3); double least = 99, zoom = 1e9;
      r.go(3, [&] { r.stick(0, 0, 1000, 500); }, [&] { least = std::min(least, r.now(2) * MM); zoom = std::min(zoom, r.now(3)); return false; }); r.say("a subject chosen by hand");
      printf("{\"name\":\"  the slowest the slider and the zoom get\",\"at\":[%.3f,%.3f]}\n", least, zoom); const double t = r.end(30, [&] { r.stick(0, 0, 0, 0); }); r.say("  let go later", t); }
    // The pan's stick too, before the sketch has dropped the subject for it.
    { Mount r; r.choose(0); r.end(20); r.go(1, [&] { r.stick(0, 0, 500, 0); }); r.fresh(); r.go(2, [&] { r.m->jog(500, 0, 500, 0, 4, 4); }); r.say("by hand, and the pan's stick"); }
    // Chosen while the slider is on its way to a position, the zoom's stick held.
    { Mount r; r.m->moveSliderTo(Rig::st(2, 500), 4); auto zoom = [&] { r.stick(0, 0, 0, 500); }; r.go(2, zoom); r.fresh(); r.choose(0); double least = 99;
      r.go(4, zoom, [&] { least = std::min(least, r.now(2) * MM); return false; }); r.say("chosen on the slider's own way", least); const double t = r.end(60, [&] { r.stick(0, 0, 0, 0); }); r.say("  and when it is there", t); }
    // In the moment that a recall takes the head past the subject.
    { Mount r; r.choose(0); r.end(20); r.recall(-20, 3.7402, 100, 1000, 4); r.end(60); r.recall(40, 3.7402, 100, 1000, 4); r.go(20, nullptr, [&] { return r.at(0) > 11.3099 - 0.02; });
      r.fresh(); r.go(6, [&] { r.stick(0, 0, 1000, 0); }); const double off = r.error(); r.say("by hand as the head goes past", off); }
    for (int first : {0, 1}) for (int ms : {0, 5, 20, 40, 60, 100, 200, 400}) for (int ph : {0, 13, 49}) {
        Mount r; if (first) { r.lookAt(2, 100.1); r.end(60); }
        r.go(2, [&] { r.stick(0, 0, 1000, 0); }); r.go(ph * 0.001); r.choose(3); r.go(ms * 0.001, [&] { r.stick(0, 0, 1000, 0); }); r.stick(0, 0, 0, 0);
        const double t = r.end(30); r.say("let go " + std::to_string(ms) + " ms after a choice, " + std::to_string(ph) + " " + std::to_string(first), t); }

    // On a head that is moving: still turning to another subject, or under CV
    // Track or the stick; on a slide, and by hand.
    for (int hand : {0, 1}) for (double w : {0.4, 0.8, 1.6, 2.4, 3.2}) for (int who : {0, 1, 3, 13}) {
        Mount r; auto hold = [&] { if (hand) r.m->jogSliderZoom(1000, 0, 4); };
        if (hand) r.choose(0); else r.lookAt(0, 700);
        r.end(hand ? 20 : 2); r.go(2, hold);
        if (who < 10) { r.choose(3); r.go(w, hold); r.choose(who); }                 // from subject 3 to this one, or 3 again
        else { r.go(w, [&] { hold(); r.cv(700, -300); }); r.choose(who - 10); }      // from CV Track
        const double had = r.speed(0) * UNIT[0];
        r.fresh(); r.go(7, hold); const double off = r.error(); r.say("on the move " + std::to_string(hand) + " " + std::to_string(w).substr(0, 3) + " " + std::to_string(who));
        printf("{\"name\":\"on the move %d %.1f %d: had\",\"at\":[%.3f,%.4f]}\n", hand, w, who, had, off); }
    // ...or on the way to one that was dropped, and the slider set off without it.
    for (double w : {0.3, 1.0, 1.5}) { Mount r; r.lookAt(3, 700); r.go(w); r.drop(); r.go(0.002); r.choose(2);
        const double had = r.speed(0) * UNIT[0]; r.fresh(); r.go(7); const std::string n = "on the move 2 " + std::to_string(w).substr(0, 3) + " 2"; const double off = r.error(); r.say(n);
        printf("{\"name\":\"%s: had\",\"at\":[%.3f,%.4f]}\n", n.c_str(), had, off); }
    // The same subject again, at the slowest dial.
    for (int twice : {0, 1}) { Mount r; r.lookAt(0, 700); r.end(4); r.setDial(1); r.choose(3); r.go(1); if (twice) r.choose(3); r.fresh(); r.go(4); r.say(twice ? "pressed twice at dial 1" : "pressed once at dial 1"); }
    // Just ahead of a head turning at 14 degrees/s, which takes 6.5 to stop at the dial; with some tilt to do, and level with it.
    for (int level : {0, 4}) for (double ahead : {2.0, 4.0, 5.0, 6.0, 7.0}) {
        Mount r; r.lookAt(2 + level, 700); r.end(6); r.choose(3 + level); r.go(20, nullptr, [&] { double p, t; aimOf(0, r.at(2), p, t); return r.at(0) > p - ahead; });
        const double had = r.speed(0) * UNIT[0]; r.choose(0 + level); r.fresh(); r.go(4); const double off = r.error();
        const std::string n = "just ahead " + std::to_string((int)ahead) + (level ? " level" : ""); r.say(n, off); printf("{\"name\":\"%s: had\",\"at\":[%.3f]}\n", n.c_str(), had); }
    // In the swing before a look-at move: another, and the same again.
    for (double w : {0.3, 1.0, 1.5}) for (int how : {0, 1}) {
        Mount r; r.lookAt(3, 700); r.go(w); const double had = r.speed(0) * UNIT[0], was = r.at(0);
        r.fresh(); r.choose(how ? 3 : 2); double landed[2] = {}; const double t0 = g_now;
        const double t = r.go(20, nullptr, [&] { for (int i = 0; i < 2; i++) if (r.turning(i)) landed[i] = g_now - t0; return r.m->getState() == STATE_LOOK_AT_MOVE; });
        const std::string n = "in the swing " + std::to_string(w).substr(0, 3) + " " + std::to_string(how); r.say(n, t);
        printf("{\"name\":\"%s: had\",\"at\":[%.3f,%.4f,%.3f,%.3f]}\n", n.c_str(), had, was, landed[0], landed[1]);
        r.fresh(); r.go(2); r.say(n + ": the move"); }

    // The slider sent somewhere else in the swing, by a recall of its own or a nudge.
    for (double w : {0.3, 1.0}) for (int how : {0, 1}) {
        Mount r; r.lookAt(3, 700); r.go(w); r.fresh();
        if (how) r.slide(250, 4); else r.m->moveSliderTo(Rig::st(2, 250), 4);
        const double t = r.go(20, nullptr, [&] { return r.m->getState() == STATE_LOOK_AT_MOVE; });
        const std::string n = "sent elsewhere in the swing " + std::to_string(w).substr(0, 3) + " " + std::to_string(how); r.say(n, t);
        r.fresh(); const double t2 = r.end(40); r.say(n + ": the move", t2); }

    // A slide by hand with the head somewhere else: on a recalled shot, the subject
    // still selected; and in the turn to it on a parked mount.
    for (int d : {4, 1}) { Mount r; r.lookAt(0, 100.1); r.end(60); r.recall(d == 4 ? -20 : 5, 0, 100.1, 1000, 4); r.end(60); r.setDial(d);
        r.fresh(); r.go(8, [&] { r.stick(0, 0, 1000, 0); }); const double off = r.error(); r.say("by hand from a shot, dial " + std::to_string(d), off); }
    { Mount r; r.recall(-30, -20, 100, 1000, 4); r.end(60); r.choose(0); r.go(1.2); const double had = r.speed(1) * UNIT[1]; double least = 99;
      r.fresh(); auto rail = [&] { r.stick(0, 0, 1000, 0); }; r.go(0.25, rail, [&] { least = std::min(least, r.speed(1) * UNIT[1]); return false; });
      r.go(5, rail); const double off = r.error(); r.say("by hand in a parked turn", off); printf("{\"name\":\"  its tilt\",\"at\":[%.3f,%.3f]}\n", had, least); }

    // Close and fast.
    for (int inv : {0, 1}) { Mount r(inv ? -100 : 100); const double way = inv ? -1 : 1; const std::string n = inv ? "close, inverted: " : "close: ";
        // Inverted, all three motors run the other way for the same shot.
        if (inv) { r.m->setOrientation(true, true, true); r.m->setLimits(AXIS_SLIDER, Rig::st(2, -RAIL_MM), 0); }
        r.m->_sl_presets[4] = {100, 40}; const auto off = [&] { double p, t; aimOf(8, way * r.at(2), p, t); return std::max(std::fabs(way * r.at(0) - p), std::fabs(way * r.at(1) - t)); };
        double worst = 0; const auto look = [&] { worst = std::max(worst, off()); return false; };
        const auto to = [&](double mm) { r.m->startLookAtMove((int32_t)(way * r.m->getPosition(AXIS_SLIDER)), Rig::st(2, mm), 4, 47); };
        const auto stands = [&] { look(); return r.m->getState() == STATE_IDLE && !r.turning(); };
        r.m->setLookAtSubject(WHO[8][0], WHO[8][1], WHO[8][2], 8); to(790); r.go(60, nullptr, [&] { return r.m->getState() != STATE_LOOK_AT_PRE_AIM; });
        r.fresh(); worst = 0; const double t = r.go(60, nullptr, stands); r.say(n + "a look-at move", t); printf("{\"name\":\"%soff\",\"at\":[%.4f]}\n", n.c_str(), worst);
        to(20); r.go(4.6, nullptr, look); worst = 0; r.fresh(); to(790); r.go(3, nullptr, look); r.say(n + "turned round"); printf("{\"name\":\"%sturned round, off\",\"at\":[%.4f]}\n", n.c_str(), worst);
        r.go(60, nullptr, stands); worst = 0; r.fresh(); r.go(7, [&] { r.m->jogSliderZoom(-1000, 0, 4); }, look); r.say(n + "by hand"); printf("{\"name\":\"%sby hand, off\",\"at\":[%.4f]}\n", n.c_str(), worst); }
    { Mount r; r.m->_sl_presets[4] = {100, 40}; r.lookAt(0, 790); r.go(60, nullptr, [&] { return r.at(2) > 250; }); r.choose(8); r.fresh(); const double t = r.end(30); r.say("close: a switch to it", t); }
    // Chosen on a slide, with the head standing; left for another; and one that asks for more than the head has, 57 degrees/s.
    { Mount r; r.m->_sl_presets[4] = {100, 40}; r.slide(790, 4); r.go(60, nullptr, [&] { return r.at(2) > 300; }); r.choose(8); r.fresh(); const double t = r.end(30); r.say("close: chosen on a slide", t); }
    { Mount r; r.m->_sl_presets[4] = {100, 40}; r.lookAt(8, 790); r.go(60, nullptr, [&] { return r.at(2) > 380; }); const double had = r.speed(0) * UNIT[0]; r.choose(0); r.fresh(); const double t = r.end(30); r.say("close: a switch from it", t); printf("{\"name\":\"  the pan had\",\"at\":[%.3f]}\n", had); }
    { Mount r; r.m->_sl_presets[4] = {100, 40}; r.lookAt(9, 790); r.go(60, nullptr, [&] { return r.m->getState() != STATE_LOOK_AT_PRE_AIM; }); r.fresh(); const double t = r.end(60); r.say("closer still", t); }

    // Parked.
    for (int w = 0; w < 4; w++) { Mount r(250); double landed[2] = {}; const double t0 = g_now; r.choose(w);
        const double t = r.go(60, nullptr, [&] { for (int i = 0; i < 2; i++) if (r.turning(i)) landed[i] = g_now - t0; return r.m->getState() == STATE_IDLE && !r.turning(); });
        r.say("parked " + std::to_string(w), t); printf("{\"name\":\"parked %d: pan and tilt land\",\"at\":[%.3f,%.3f]}\n", w, landed[0], landed[1]); }
    { Mount r(100); r.recall(-30, 0, 600, 5000, 4); r.go(3); r.fresh(); r.choose(0); const double t = r.end(30); r.say("chosen during a recall", t); }
}
'''

DIAL = {1: 1, 2: 5, 3: 10, 4: 15}                   # degrees/s, and /s2
TRAILS = 0.05                                       # degrees: most of it the 50 steps the swing ends with


def takes(d, v):
    """How long d degrees take at v degrees/s and /s2, from rest to rest."""
    return d / v + 1 if d >= v else 2 * math.sqrt(d / v)


def check(got, gap):
    late = 0.06 + gap

    def ends(name, on=True):
        d = got[name]
        assert d["took"] >= 0 and d["state"] == 0 and not d["turning"], f"{name}: it does not end: {d}"
        if on:
            for i, axis in enumerate(("pan", "tilt")):
                assert abs(d["at"][i] - d["aim"][i]) <= 0.055, f"{name}: the {axis} ends at {d['at'][i]}, the subject is at {d['aim'][i]}"
        return d

    # ---- the swing and the move
    for n, v in DIAL.items():
        d = got[f"dial {n}: the swing"]
        want = takes(11.31, v)
        assert d["at"][2] < 100.02, f"dial {n}: the slider sets off before the head is on the subject: {d}"
        # The slider sets off with 50 steps to go, which at dial 1 take the last 0.2 s.
        assert -0.35 < d["took"] - want < 0.1 + late, f"dial {n}: the swing of 11.3 degrees takes {d['took']:.2f} s, the dial's is {want:.2f}"
        assert d["top"] <= v * 1.03 + 0.05, f"dial {n}, {v} degrees/s: the swing gets to {d['top']}"
        assert d["hi"][0] <= 11.312 and d["hi"][1] <= 3.744, f"dial {n}: the swing goes past the subject: {d}"
        a, b = got[f"dial {n}: pan and tilt land"]["at"]
        assert abs(a - b) < 0.05 + late, f"dial {n}: pan lands {a:.2f} s into the swing, tilt {b:.2f}"
        d = ends(f"dial {n}: the move")
        assert d["hi"][0] < 11.3125, f"dial {n}: the slider sets off, and the head turns away from where the subject goes: {d}"
        assert abs(d["at"][2] - 700) < 7e-3 and abs(d["took"] - 16) < 0.5, f"dial {n}: 600 mm at 40 mm/s: {d}"
        assert d["off"] < TRAILS, f"dial {n}: the head trails the subject by {d['off']} degrees"
        assert got[f"dial {n}: straight back"]["slow"] < -5, f"dial {n}: already on the subject, and the slider waits: {got[f'dial {n}: straight back']}"
    d = got["a look-at move on top of a recall"]
    assert d["took"] == 0 and d["state"] == 5 and d["rate"] < 40, f"a look-at move sent during a recall jolts the head: {d['rate']} degrees/s2"
    mm, zoom = got["  how far the slider and the zoom run on"]["at"]        # 20 mm and 355 steps at their presets' rates
    assert 15 < mm < 22 and 250 < zoom < 380, f"a look-at move sent during a recall: the slider runs on for {mm} mm before the head is there, the zoom for {zoom} steps"
    ends("  its end")
    d = got["sent on in a look-at move"]
    assert d["took"] > 39.9 and d["off"] < TRAILS and d["state"] == 5, f"a look-at move sent further on its way: the slider slows to {d['took']} mm/s, the head is {d['off']} degrees off"
    assert abs(ends("  to the new end")["at"][2] - 750) < 7e-3, got["  to the new end"]
    # 0.02 degrees short of it: firmly to a stop in 0.5 s, and 3.75 degrees back.  Past it: at the dial, 1 s, and 7.5.
    d = got["sent as the head goes past"]
    assert 1.4 < d["took"] < 2.45 + late and d["at"][2] < 100.02 and d["rate"] < 40, f"a look-at move sent as the head goes past the subject: the slider sets off {d['took']:.2f} s later: {d}"
    d, (was, had) = got["dropped in the swing"], got["  the pan"]["at"]
    assert 0 < d["took"] < had / 15 + 0.1 + late, f"the subject dropped in the swing: the slider sets off {d['took']:.2f} s later"
    assert d["turning"] == 4 and d["hi"][0] < was + had * had / 30 * 1.1 + 0.3 + 15 * gap and d["rate"] < 20, f"the subject dropped in the swing at {was:.1f} degrees, and the head goes on: {d}"
    assert abs(ends("  and the slider goes on", on=False)["at"][2] - 700) < 7e-3, got["  and the slider goes on"]

    # ---- the end of the move is the end of the shot
    for n in (4, 1):
        d = got[f"dial {n}: the rail has ended"]
        assert d["state"] == 5 or d["turning"], f"dial {n}: {d}"
        d = ends(f"dial {n}: the switch has too")
        swing = abs(math.degrees(math.atan2(400, 2000)) - math.degrees(math.atan2(-100, 1500)))
        t = max(1.5 * swing / DIAL[n], math.sqrt(6 * swing / DIAL[n]))
        assert t - 2 < d["took"] < t + 1.5, f"dial {n}: a switch of {swing:.0f} degrees near the end of the rail is over {d['took']:.1f} s after it, the dial's switch takes {t:.1f}"

    # ---- one slide
    alone = got["a slide left alone"]
    assert abs(alone["at"][2] - 700) < 7e-3, alone
    for name in ("to a subject", "to CV Track", "CV Track holds", "to the joystick", "let go", "to another subject", "and two more", "the end"):
        d = got[f"handed about: {name}"]
        worst = max(abs(a - b) for a, b in zip(d["rail"], alone["rail"]))
        assert worst <= 40 * (0.004 + gap), f"handed {name}: the slider is {worst:.2f} mm from where it would have been"
        if name != "the end":
            assert not d["left"] and d["state"] == 5, f"handed {name}: the move has ended, state {d['state']}"
    assert got["handed about: to a subject"]["held"] == 0 and got["handed about: to CV Track"]["held"] == 255, "CV Track does not drop the subject"
    a, b, c, e, f = (got[f"handed about: {n}"]["at"][:2] for n in ("to a subject", "to CV Track", "CV Track holds", "to the joystick", "let go"))
    assert b[0] > a[0] + 1 and b[1] < a[1] - 0.2, f"CV Track does not turn the head: {a} to {b}"
    assert e[0] < c[0] - 1 and e[1] > c[1] + 0.2, f"the joystick does not turn the head: {c} to {e}"
    for x, y in ((b, c), (e, f)):
        assert max(abs(p - q) for p, q in zip(x, y)) < 0.8, f"let go, and the head turns on from {x} to {y}"
    assert got["handed about: to another subject"]["rate"] < 40, f"a subject taken back lurches: {got['handed about: to another subject']['rate']} degrees/s2"
    d = got["handed about: and two more"]
    assert abs(d["at"][0] - d["aim"][0]) < 0.3, f"a switch in the middle of a switch does not get there: {d}"
    d = ends("centred sticks all the way")
    assert d["off"] < TRAILS and abs(d["at"][2] - 700) < 7e-3 and d["held"] == 0, f"centred sticks disturb a look-at move: {d}"
    d = ends("the slider's stick on a look-at move")
    assert abs(d["at"][2] - 700) < 7e-3 and d["turned"][2] == 0 and d["off"] < TRAILS, f"the slider's stick takes the slider from a look-at move: {d}"
    d = got["the pan's stick on a look-at move"]
    assert not d["kept"] and d["held"] == 255, f"the pan's stick takes the head from a look-at move, which keeps the subject: {d}"
    assert d["state"] == 5 and d["at"][2] > 200 and d["at"][0] > d["lo"][0] + 5, f"...the head turns with the stick, and the slider goes on: {d}"
    d = got["CV Track across the end of the rail"]
    assert not d["idle"], f"the end of a slide under CV Track: the mount says that it is idle: {d}"
    assert d["state"] == 1 and d["turning"] == 1 and d["turned"][0] == 0 and abs(d["at"][2] - 300) < 7e-3, f"the end of a slide cuts CV Track off: {d}"
    ends("  and let go", on=False)
    for name, ok in (("without limits", 0), ("without a reference", 1), ("in a limit find", 0)):
        assert got[f"a slide {name}"]["took"] == ok, f"a slide {name}: {'refused' if ok else 'started'}"
    assert got["a slide in a limit find"]["state"] == 3, "a slide cuts a limit find short"
    assert got["a look-at move without a reference"]["took"] == 0 and got["a look-at move without a reference"]["at"][2] == 300, "a look-at move without a reference"
    assert got["a look-at move in a limit find"]["took"] == 1, "a look-at move no longer cuts a limit find short"

    # ---- nudges
    d = ends("three taps")
    assert abs(d["at"][2] - 211) < 1 + 40 * gap and d["turned"][2] == 0 and d["off"] < TRAILS, f"three slider nudges with a subject: {d}"
    assert min(b - a for a, b in zip(d["rail"][10:], d["rail"][11:17])) > 3.9 - 40 * gap, f"the slider hesitates between nudges: {d['rail']}"

    # ---- by hand
    for name in ("a slide by hand", "a slide by hand, just switched on"):
        d = got[name]
        assert d["at"][2] > 380 and d["off"] < TRAILS, f"{name}: the head trails the subject by {d['off']} degrees: {d}"
    ends("  let go")
    for name in ("by hand, look-at mode off", "by hand, no reference"):
        d = got[name]
        assert d["lo"] == d["hi"] and d["at"][2] > 180, f"{name}: the head moves by itself: {d}"
    least = got["  the slowest the slider and the zoom get"]["at"]
    assert least[0] > 39.9 and least[1] > 160, f"a subject chosen in a slide by hand brakes the slider to {least[0]:.1f} mm/s, the zoom to {least[1]:.0f} steps/s"
    assert got["a subject chosen by hand"]["rate"] < 40, f"...and jolts the head: {got['a subject chosen by hand']}"
    ends("  let go later")
    d = got["by hand, and the pan's stick"]
    assert 5 < d["at"][0] - d["lo"][0] < 8 and d["rate"] < 40, f"the pan's stick in a slide by hand: the tracker does not let go: {d}"
    d = got["chosen on the slider's own way"]
    assert d["took"] > 39.9 and d["state"] == 1, f"a subject chosen while the slider goes somewhere brakes it to {d['took']:.1f} mm/s"
    assert abs(ends("  and when it is there")["at"][2] - 500) < 7e-3, got["  and when it is there"]
    d = got["by hand as the head goes past"]
    assert d["took"] < 0.15 and d["rate"] < 40, f"a slide by hand begun as the head goes past the subject jolts it: {d}"
    for name in got:
        if name.startswith("let go "):
            ends(name)

    # ---- on a head that is moving
    for name, d in got.items():
        if name.startswith("on the move ") and not name.endswith(": had"):
            had, off = got[name + ": had"]["at"]
            assert d["rate"] < 50, f"{name}: a subject chosen with the head at {had:.1f} degrees/s jolts it: {d['rate']} degrees/s2"
            assert d["top"] < 16.5 and d["turned"][0] <= 2 and off < 0.15, f"{name}: {off} degrees off after 7 s: {d}"
    for ahead, level in ((a, x) for a in (2, 4, 5, 6, 7) for x in ("", " level")):
        d, (had,) = got[f"just ahead {ahead}{level}"], got[f"just ahead {ahead}{level}: had"]["at"]
        assert had > 13 and d["took"] < 0.15, f"just ahead {ahead}: the scene is not what it should be: at {had} degrees/s, {d}"
        # It brakes at twice the dial's 15 degrees/s2 at most, 0.07 s behind its aim at this
        # speed, and the slide brings the subject 1.6 degrees nearer every second.
        must = max(0, (had + 1.6) ** 2 / 60 + 0.07 * had - ahead)
        assert d["over"] < must + 0.25 + 15 * gap, f"a subject {ahead} degrees ahead of a head turning at {had:.0f} degrees/s: it goes {d['over']:.2f} past, {must:.2f} would do"
        assert d["rate"] < 55, f"a subject {ahead} degrees ahead of a head turning at {had:.0f} degrees/s jolts it: {d['rate']} degrees/s2"
    d, once = got["pressed twice at dial 1"], got["pressed once at dial 1"]
    assert max(abs(a - b) for a, b in zip(d["at"], once["at"])) < 0.03, f"the same subject pressed twice starts its turn again: {once['at']}, then {d['at']}"
    assert d["top"] < 2.6 and d["rate"] < 6, f"the same subject pressed twice at 1 degree/s: the head goes at {d['top']}"
    for w in ("0.3", "1.0", "1.5"):
        for how in (0, 1):
            n = f"in the swing {w} {how}"
            d, (had, was, a, b) = got[n], got[n + ": had"]["at"]
            assert d["at"][2] < 100.02 and d["took"] > 0, f"{n}: the slider sets off before the head is there: {d}"
            assert d["top"] < 15.5 and d["rate"] < 20, f"{n}: another subject in the swing jolts the head: {d}"
            assert abs(a - b) < 0.05 + late, f"{n}: pan lands {a:.2f} s after the choice, tilt {b:.2f}"
            if how == 0:
                assert d["hi"][0] < was + had * had / 30 * 1.1 + 0.3 + 15 * gap, f"{n}: the swing goes on to the subject given up, {d['hi'][0]:.1f} degrees: {d}"
            else:
                assert abs(float(w) + d["took"] - takes(43.03, 15)) < 0.1 + late, f"{n}: the same one pressed again takes {float(w) + d['took']:.2f} s"
            d = got[n + ": the move"]
            assert d["off"] < TRAILS and d["at"][2] > 130, f"{n}: and then: {d}"

    # ---- the slider sent somewhere else in the swing
    for w in ("0.3", "1.0"):
        for how in (0, 1):
            n = f"sent elsewhere in the swing {w} {how}"
            d = got[n]
            assert d["took"] > 0 and d["at"][2] < 100.02, f"{n}: the slider sets off before the head is there: {d}"
            assert d["top"] < 15.5 and d["rate"] < 20, f"{n}: it jolts the head: {d}"
            d = ends(n + ": the move")
            assert abs(d["at"][2] - 250) < 7e-3 and d["turned"][2] == 0, f"{n}: the slider goes to {d['at'][2]}, it was sent to 250"
            assert d["off"] < TRAILS and d["rate"] < 40, f"{n}: the head does not stay on the subject: {d}"

    # ---- a slide by hand with the head somewhere else
    d = got["by hand from a shot, dial 4"]
    assert d["took"] < 0.15 and d["top"] < 16.5 and d["rate"] < 40, f"a slide by hand from a recalled shot throws the head across: {d}"
    d = got["by hand from a shot, dial 1"]          # 1 degree/s, and the 1.5 that the slider asks for
    assert d["top"] < 2.9 and d["rate"] < 12, f"...at 1 degree/s: {d}"
    d, (had, least) = got["by hand in a parked turn"], got["  its tilt"]["at"]
    assert d["took"] < 0.15 and d["rate"] < 40, f"a slide by hand in the turn to a subject: {d}"
    assert had > 7 and least > 0.85 * had, f"...the tilt, at {had:.1f} degrees/s, falters to {least:.1f} as the slide takes the turn over"

    # ---- close and fast
    for n in ("close: ", "close, inverted: "):
        d = got[n + "a look-at move"]
        assert d["took"] > 0 and 26 < d["top"] < 28, f"{n}the scene is not what it should be: {d}"
        for what in ("off", "turned round, off", "by hand, off"):
            off, = got[n + what]["at"]
            assert off < 0.05 + 2 * gap, f"{n}{what}: the head is up to {off:.2f} degrees off a subject that asks for 27 degrees/s"
        assert abs(got[n + "by hand"]["at"][2]) < 300, f"{n}by hand: {got[n + 'by hand']}"
    d = ends("close: a switch to it")
    assert d["rate"] < 60 and d["top"] < 47, f"a switch to a close subject on a fast slide: {d}"
    d = ends("close: chosen on a slide")
    assert d["rate"] < 60 and d["top"] < 25, f"a close subject chosen on a fast slide, the head standing, jolts it: {d}"
    d, (had,) = ends("close: a switch from it"), got["  the pan had"]["at"]
    assert had < -26 and d["rate"] < 60 and d["top"] < 30, f"a switch from a close subject on a fast slide, the pan at {had:.0f} degrees/s, jolts it: {d}"
    d = ends("closer still")
    assert 46 < d["top"] < 48 and d["off"] < 8, f"a subject 10 cm from the rail asks for more than the head has: {d}"

    # ---- parked
    for w in range(4):
        d = ends(f"parked {w}")
        longest = max(abs(d["aim"][0]), abs(d["aim"][1]))
        assert abs(d["took"] - takes(longest, 15)) < 0.1 + late, f"parked: {longest:.0f} degrees take {d['took']:.2f} s, preset 4's time is {takes(longest, 15):.2f}"
        assert d["at"][2] == 250 and d["at"][3] == 1000, f"parked: choosing a subject moves the slider or the zoom: {d}"
        a, b = got[f"parked {w}: pan and tilt land"]["at"]
        assert abs(a - b) < 0.05 + late, f"parked: pan lands at {a:.2f} s, tilt at {b:.2f}"
    d = ends("chosen during a recall")
    assert d["turned"][2] == 0 and 200 < d["at"][2] < 260, f"a subject chosen during a recall: the slider eases to rest, and the head goes by where that is: {d}"


TMP = pathlib.Path(tempfile.mkdtemp(prefix="lookrun-"))
try:
    kinds = [(lib, gap) for lib in LIBS for gap in (0, 0.045)]
    exe = build_both(TMP, "look", MAIN)
    old_tree = old_motion(TMP)
    jobs = [(exe[lib], gap) for lib, gap in kinds] + ([(build(TMP, "look-old", MAIN, tree=old_tree), 0)] if old_tree else [])
    answers = run_all(jobs)
    for (lib, gap), got in zip(kinds, answers):
        check(got, gap)
        print(f"{LIB_NAME[lib]}, " + ("with 45 ms passes of loop()" if gap else "loop() every ms") + "   OK")
    print("   the swing at the dial, then the slider; the head on the subject to the end;\n"
          "   a switch near the end of the rail finished; one slide handed to a subject, CV\n"
          "   Track, the joystick and three subjects more, the slider none the wiser; taps\n"
          "   on the way; slides by hand; subjects chosen with the head moving, in the swing\n"
          "   and on a parked mount; the slider sent elsewhere in the swing; and a close\n"
          "   subject passed at 100 mm/s")

    print("\nthe code of before 2026-12-21:")
    if old_tree:
        old = answers[-1]
        trails = old["a slide by hand, just switched on"]["off"]
        least = old["  the slowest the slider and the zoom get"]["at"][0]
        far = max(abs(d["at"][0] - d["aim"][0]) for n, d in old.items() if " ms after a choice, " in n and n.endswith(" 1"))
        jolt = max(d["rate"] for n, d in old.items() if n.startswith("on the move 0 ") and "rate" in d)
        swung = old["in the swing 1.5 0: the move"]["rate"]
        twice = old["pressed twice at dial 1"]["top"]
        snapped = max(old[f"sent elsewhere in the swing {w} 0: the move"]["rate"] for w in ("0.3", "1.0"))
        thrown = old["by hand from a shot, dial 1"]["top"]
        behind = old["close: off"]["at"][0]
        assert snapped > 100 and thrown > 12 and behind > 25, f"these scenes no longer show the faults: {snapped}, {thrown}, {behind}"
        assert trails > 8 and least < 5 and far > 30 and jolt > 120 and swung > 200 and twice > 12, \
            f"these scenes no longer show the faults: {trails}, {least}, {far}, {jolt}, {swung}, {twice}"
        print(f"   by hand, just switched on, the subject gets {trails:.0f} degrees away; one chosen in a slide by\n"
              f"   hand brakes the slider to {least:.0f} mm/s; with the stick let go in that moment the head ends\n"
              f"   {far:.0f} degrees off; one chosen with the head moving jolts it at {jolt:.0f} degrees/s2, in\n"
              f"   the swing at {swung:.0f}, and pressed twice at 1 degree/s sends it at {twice:.1f}; the slider\n"
              f"   sent elsewhere in the swing snaps the head after it at {snapped:.0f}; and a slide by hand\n"
              f"   from a recalled shot throws it across at {thrown:.1f}, the dial at 1.  A close subject\n"
              f"   passed at 100 mm/s gets {behind:.0f} degrees away: these scenes show the faults   OK")
    else:
        print("   not in this copy's history: skipped")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
