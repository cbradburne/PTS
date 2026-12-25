"""An arrow of the Move panel moves its own axis, and what the others do goes on.

"When creating a subject map and the slider is moving to the other end, if I press any
of the pan tilt move controls, the slider stops moving" (2026-12-25).  The arrows send
CMD_MOVE_REL, which was a move of all four axes: those it had nothing for were sent to
rest.  So the slider stopped a quarter of the way along, and the mount asked for the
second aim there.  A stick had always left the slider alone, but not after an arrow.

  the slider    on its way by itself (to where a subject's next aim is taken, to an end
                of the rail, on a slide) gets there when it would have, whatever arrow,
                stick or both are pressed for the other axes
  the state     a slide stays one until the slider stands, so nothing that waits for its
                end hears it early; and an arrow pressed just before that is not cut short
  a subject     the head's arrow lets go of it, and in the swing before a look-at move
                the slider sets off at once; the zoom's arrow leaves both alone
  a recall      is one thing: an arrow for pan, tilt or the slider gives it up
                (test_goto_replan.py), and the zoom's leaves the rest of it to arrive
  CV Track      keeps the head without a falter while the slider goes where its arrow says
  two arrows    one after the other: both get there
  a stick       let go just after an arrow for another axis still stops its own at once

played on the mount's own motion code, over both step libraries, with and without the
pass of loop() that takes 45 ms; and on the code of before 2026-12-21, which must stop
the slider.  The teaching itself, through the mount's whole program: test_teach_subject.py;
random sequences: test_motion_random.py.

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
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
struct Mount : Rig {
    Mount(double mm = 5) : Rig(0, 1270, mm, 5000) { gap = GAP; }
    // As the app and a controller send them, 20 times a second.
    void stick(double s, int pan, int tilt, int slider, int zoom) { run(s, [&] { m->jog(pan, tilt, slider, zoom, 4, 4); }); }
    void let_go() { m->jog(0, 0, 0, 0, 4, 4); }
    void subject(double x, double y, double z, int id = 1) { m->setLookAtMode(true); m->setLookAtRef(0, 0); m->setActivePtPreset(4); m->setLookAtSubject(x, y, z, id); }
    // How far the head is off that subject, degrees.
    double off(double x, double y, double z) const { const double dx = x - at(2); return std::max(std::fabs(at(0) - std::atan2(dx, z) * 180 / M_PI), std::fabs(at(1) - std::atan2(y, std::hypot(dx, z)) * 180 / M_PI)); }
};
static void num(const char *name, double a, double b = 0) { printf("{\"name\":\"%s\",\"a\":%.4f,\"b\":%.4f}\n", name, a, b); }

int main(int, char **argv) {
    GAP = atof(argv[1]);

    // The slider on its way to the other end, as the teaching sends it (moveSliderTo), as the panel's
    // "to the end" does (a nudge longer than the rail), and on a slide.  3 s in, something else is asked for.
    const char *ways[] = {"teaching", "to the end", "a slide"};
    for (int way = 0; way < 3; way++) {
        auto off = [&](Mount &r) {
            if (way == 0) r.rail(1265, 4); else if (way == 1) r.nudge(0, 0, 5000, 0, 4); else r.slide(1265, 4);
            r.since = g_now; r.run(3);
        };
        auto was = [&](const char *what, Mount &r) { char n[64]; snprintf(n, sizeof n, "%s: %s from", ways[way], what); num(n, r.at(2), r.at(0)); };
        auto say = [&](const char *what, Mount &r, double t0) {
            const double t = r.settle(60); char n[64]; snprintf(n, sizeof n, "%s: %s", ways[way], what); r.show(n, t < 0 ? t : g_now - t0);
        };
        // (Rig::nudge() starts the measuring anew, so the way before it is not in lo and hi: the time tells.)
        { Mount r; const double a = g_now; off(r); say("alone", r, a); }
        { Mount r; const double a = g_now; off(r); r.nudge(10, 0, 0, 0, 4); say("pan arrow", r, a); }
        { Mount r; const double a = g_now; off(r); r.nudge(0, -5, 0, 0, 2); say("tilt arrow", r, a); }
        { Mount r; const double a = g_now; off(r); r.nudge(0, 0, 0, 300, 4); say("zoom arrow", r, a); }
        { Mount r; const double a = g_now; off(r); r.nudge(10, 0, 0, 0, 4); r.run(0.4); r.nudge(0, 10, 0, 0, 4); say("pan, then tilt", r, a); }
        { Mount r; const double a = g_now; off(r); r.stick(1, 400, 0, 0, 0); r.let_go(); say("pan stick", r, a); }
        { Mount r; const double a = g_now; off(r); r.nudge(10, 0, 0, 0, 4); r.run(0.3); r.stick(1, 0, 400, 0, 0); r.let_go(); say("arrow, then stick", r, a); }
        { Mount r; const double a = g_now; off(r); r.stick(1, 400, 0, 0, 0); r.nudge(0, 5, 0, 0, 4); r.let_go(); say("stick, then arrow", r, a); }
        { Mount r; const double a = g_now; off(r); r.stick(1, 0, 0, 0, 500); r.nudge(10, 0, 0, 0, 4); r.let_go(); say("zoom stick, then arrow", r, a); }
        // Its own arrow and its own stick are for the slider, of course; and a stop is a stop.
        { Mount r; const double a = g_now; off(r); was("its own arrow", r); r.nudge(0, 0, 5, 0, 4); say("its own arrow", r, a); }
        { Mount r; const double a = g_now; off(r); r.nudge(10, 0, 0, 0, 4); r.run(0.2); was("a stop", r); r.m->stopAll(); say("a stop", r, a); }
        { Mount r; const double a = g_now; off(r); r.nudge(10, 0, 0, 0, 4); r.run(0.2); was("an E-STOP", r); r.m->emergencyStop(); say("an E-STOP", r, a); }
    }

    // A slide says it is one until the slider stands, and then what the head still does.
    { Mount r(1100); r.slide(1265, 4); r.run(1); r.nudge(20, 0, 0, 0, 2);
      double left = -1; int then = -1; const double t0 = g_now;
      while (g_now < t0 + 60 && (r.turning() || r.m->getState() != STATE_IDLE)) { r.pass(); if (left < 0 && r.m->getState() != STATE_LOOK_AT_MOVE) { left = r.at(2); then = r.m->getState(); } }
      num("a slide ends at", left, then); r.show("an arrow that outlasts the slide"); }

    // With a subject: 600 mm along, 200 up, 900 away.
    auto look = [](Mount &r) { r.subject(600, 200, 900); r.m->aimAtSubject(4); r.settle(30); r.slide(1265, 4); r.run(4); };
    { Mount r; look(r); num("tilt arrow from", r.at(1), r.m->getState()); r.nudge(0, 5, 0, 0, 4); num("subject after it", r.m->getLaSubjectId(), r.m->getState()); const double t = r.settle(60); r.show("tilt arrow on a look-at move", t); }
    { Mount r; look(r); r.nudge(0, 0, 0, 300, 4); num("subject after the zoom's", r.m->getLaSubjectId(), r.m->getState()); const double t = r.settle(60); num("off the subject after the zoom's", r.off(600, 200, 900)); r.show("zoom arrow on a look-at move", t); }
    // In the swing before one, which takes 4 s here.
    auto swing = [](Mount &r) { r.put(0, -60); r.subject(600, 200, 900); r.slide(1265, 4); r.run(1); };
    auto sets_off = [](Mount &r) { const double t0 = g_now, from = r.at(2); while (g_now < t0 + 30 && r.at(2) < from + 1) r.pass(); return g_now - t0; };
    { Mount r; swing(r); num("in the swing", r.m->getState(), r.at(2)); num("the slider waits", sets_off(r)); }
    { Mount r; swing(r); const double from = r.at(0); r.nudge(0, 5, 0, 0, 4); num("the slider sets off", sets_off(r), r.m->getLaSubjectId()); const double t = r.settle(60); num("pan in the swing from", from); r.show("tilt arrow in the swing", t); }
    { Mount r; swing(r); r.nudge(0, 0, 0, 300, 4); num("the slider still waits", sets_off(r), r.m->getLaSubjectId()); const double t = r.settle(60); num("off the subject after the swing", r.off(600, 200, 900)); r.show("zoom arrow in the swing", t); }
    // A slide by hand keeps the head on the subject; the zoom's arrow must not make it falter.
    for (int k = 0; k < 2; k++) {
        Mount r; r.subject(600, 200, 900); r.m->aimAtSubject(4); r.settle(30);
        r.stick(6, 0, 0, 800, 0); if (k) r.nudge(0, 0, 0, 300, 4);
        double least = 1e9; for (int i = 0; i < 60; i++) { if (i % 5 == 4) r.m->jog(0, 0, 800, 0, 4, 4); r.run(0.01); least = std::min(least, std::fabs(r.speed(0)) * UNIT[0]); }
        num(k ? "head with the zoom's arrow" : "head without", least, r.m->getLaSubjectId());
        if (k) { r.let_go(); const double t = r.settle(60); r.show("zoom arrow on a slide by hand", t); }
    }
    // The head's arrow on one: it takes the head, and that is not taken back while the slider still moves.
    { Mount r; r.subject(600, 200, 900); r.m->aimAtSubject(4); r.settle(30); r.stick(4, 0, 0, 800, 0); const double from = r.at(1);
      r.nudge(0, 5, 0, 0, 4); num("tilt on a slide by hand from", from, r.m->getLaSubjectId()); r.stick(3, 0, 0, 800, 0); r.let_go(); const double t = r.settle(60); r.show("tilt arrow on a slide by hand", t); }

    // What the mount says it is doing: on its way to a place, and on no slide any more once the slider's own
    // arrow has taken it out of one.
    { Mount r; r.nudge(10, 0, 0, 0, 4); r.run(0.05); num("an arrow's state", r.m->getState()); r.settle(30); }
    { Mount r; r.slide(1265, 4); r.run(3); r.nudge(0, 0, 5, 0, 4); num("a slide after the slider's own", r.m->getState()); r.settle(30); }
    // A slide sets off just after an arrow, and a look-at move just after the zoom's.
    { Mount r; r.nudge(10, 0, 0, 300, 4); r.run(0.3); r.slide(1265, 4); const double t = r.settle(60); r.show("a slide just after arrows", t); }
    { Mount r; r.subject(600, 200, 900); r.nudge(0, 0, 0, 300, 4); r.run(0.1); r.slide(1265, 4); const double t = r.settle(60); num("off the subject after that", r.off(600, 200, 900)); r.show("a look-at move just after the zoom's", t); }
    // But a recall is over with it.
    { Mount r; r.recall(60, 10, 500, 15000, 4); r.run(2); num("pan and zoom before the slide", r.at(0), r.at(3)); r.slide(1265, 4); const double t = r.settle(60); r.show("a slide on a recall", t); }
    // A turn to a subject is one thing, like a recall.
    { Mount r; r.subject(600, 200, 900); r.m->aimAtSubject(4); r.run(1.2); num("pan on a turn from", r.at(0), r.speed(0) * UNIT[0]); r.nudge(0, 5, 0, 0, 4); const double t = r.settle(60); r.show("tilt arrow on a turn to a subject", t); }

    // A recall, and the zoom's arrow or stick.
    { Mount r; r.recall(30, 10, 500, 7000, 4); r.run(2); r.stick(1, 0, 0, 0, -400); num("state under the zoom's stick", r.m->getState()); r.let_go(); const double t = r.settle(60); r.show("zoom stick on a recall", t); }
    { Mount r; r.recall(30, 10, 500, 7000, 4); const double t = r.settle(60); r.show("recall alone", t); }
    { Mount r; r.recall(30, 10, 500, 7000, 4); const double a = g_now; r.run(2); num("zoom from", r.at(3)); r.nudge(0, 0, 0, -400, 4); num("state after it", r.m->getState()); const double t = r.settle(60); r.show("zoom arrow on a recall", t < 0 ? t : g_now - a); }

    // CV Track has the head.  A slider arrow, and the head's speed in the second after it.
    { Mount r(100); auto cv = [&] { r.m->jogPanTilt(300, 0, 4); }; r.run(2, cv); const double steady = r.speed(0) * UNIT[0]; r.nudge(0, 0, 100, 0, 4);
      double least = 1e9; for (int i = 0; i < 100; i++) { if (i % 5 == 4) cv(); r.run(0.01); least = std::min(least, r.speed(0) * UNIT[0]); }
      num("CV Track's pan", steady, least); r.run(6, cv); r.m->jogPanTilt(0, 0, 4); const double t = r.settle(30); r.show("slider arrow under CV Track", t); }

    // The pan stick is held, another axis's arrow pressed, and the stick let go before its next packet: by a
    // controller, by CV Track with the person in the middle, and by the hub for it (all four axes, recall_guard.h).
    for (int who = 0; who < 3; who++) for (int which = 1; which < 4; which++) for (int slide = 0; slide < 2; slide++) {
        Mount r(100); if (slide) r.slide(1265, 4);
        auto pan = [&](int v) { if (who == 1) r.m->jogPanTilt(v, 0, 4); else r.m->jog(v, 0, 0, 0, 4, 4); };
        r.run(2, [&] { pan(700); });
        r.nudge(0, which == 1 ? 5 : 0, which == 2 ? 50 : 0, which == 3 ? 300 : 0, 4); r.run(0.02);
        const double was = r.at(0); pan(0); r.run(1);
        char n[64]; snprintf(n, sizeof n, "let go %d%d%d", who, which, slide); num(n, r.at(0) - was, r.m->_jog_dir[0]);
        if (!slide) { const double t = r.settle(30); snprintf(n, sizeof n, "after it %d%d", who, which); r.show(n, t); }
    }
    // An arrow the slider has to turn round for: with a stick in use before it, the mount does not call itself
    // at rest while the slider stands for a moment on the way.
    { Mount r(400); r.stick(2, 0, 0, 1000, 0); r.nudge(0, 0, -200, 0, 4); r.m->jogSliderZoom(0, 0, 4);
      int idle = 0; for (int i = 0; i < 3000; i++) { r.pass(); idle += r.m->getState() == STATE_IDLE && r.bound(2); } num("at rest on its way", idle, r.turned[2]); r.settle(30); }
}
'''

AXES = ("pan", "tilt", "slider", "zoom")
NEAR = (0.0005, 0.0005, 0.0063, 1)                  # a step
WHERE = {"alone": (0, 0, 5000), "pan arrow": (10, 0, 5000), "tilt arrow": (0, -5, 5000), "zoom arrow": (0, 0, 5300),
         "pan, then tilt": (10, 10, 5000), "pan stick": None, "arrow, then stick": None, "stick, then arrow": None, "zoom stick, then arrow": None}


def at(d, name, **want):
    for a, x in want.items():
        i = AXES.index(a)
        assert abs(d["at"][i] - x) <= NEAR[i], f"{name}: the {a} ends at {d['at'][i]}, not {x}: {d}"


def rests(d, name):
    assert d["took"] >= 0 and not d["turning"] and d["state"] == 0, f"{name}: a minute later something still moves: {d}"
    return d


def check(got, gap):
    late = 0.1 + 2 * gap
    for way, end in (("teaching", 1265), ("to the end", 1270), ("a slide", 1265)):
        alone = rests(got[f"{way}: alone"], way)
        assert 30 < alone["took"] < 36, f"{way}: alone it takes {alone['took']} s"
        for what, where in WHERE.items():
            name = f"{way}, {what}"
            d = rests(got[f"{way}: {what}"], name)
            at(d, name, slider=end)
            assert abs(d["took"] - alone["took"]) < late, f"{name}: the slider is there after {d['took']:.2f} s, alone after {alone['took']:.2f}"
            assert d["turned"][2] == 0 and d["rate"][2] < 60, f"{name}: the slider does not run on evenly: {d}"
            if where:
                at(d, name, pan=where[0], tilt=where[1], zoom=where[2])
        d = got[f"{way}: arrow, then stick"]            # the stick takes the head: the arrow's 10 degrees are cut short
        assert 0.5 < d["at"][0] < 9 and d["at"][1] > 0.5, f"{way}: a tilt stick after a pan arrow: {d}"
        d = got[f"{way}: stick, then arrow"]
        assert d["at"][0] > 0.5 and abs(d["at"][1] - 5) <= NEAR[1], f"{way}: a tilt arrow after a pan stick: {d}"
        d = got[f"{way}: zoom stick, then arrow"]
        assert abs(d["at"][0] - 10) <= NEAR[0] and d["at"][3] > 5100, f"{way}: a pan arrow after a zoom stick: {d}"
        # The slider's own: 5 mm on from where it would come to rest, which is 20 mm on.  And a stop is one.
        d, was = rests(got[f"{way}: its own arrow"], f"{way}, its own arrow"), got[f"{way}: its own arrow from"]["a"]
        assert abs(d["at"][2] - was - 25) < 1.5, f"{way}: the slider's own arrow, from {was}: {d}"
        for stop, on in (("a stop", 20), ("an E-STOP", 0)):
            d, was = rests(got[f"{way}: {stop}"], f"{way}, {stop}"), got[f"{way}: {stop} from"]
            assert abs(d["at"][2] - was["a"] - on) < 0.01 + on * 0.1 and -0.001 < d["at"][0] - was["b"] < 1, f"{way}: {stop} does not stop everything, from {was}: {d}"

    d = got["a slide ends at"]
    assert abs(d["a"] - 1265) < NEAR[2] and d["b"] == 2, f"a slide with an arrow on it: over at {d['a']} mm, and then in state {d['b']:.0f}"
    at(got["an arrow that outlasts the slide"], "an arrow that outlasts the slide", pan=20, slider=1265)

    # A subject.
    assert got["tilt arrow from"]["b"] == 5, f"no look-at move under way: {got['tilt arrow from']}"
    d = got["subject after it"]
    assert (d["a"], d["b"]) == (255, 5), f"a tilt arrow on a look-at move: subject {d['a']:.0f}, state {d['b']:.0f}"
    d = rests(got["tilt arrow on a look-at move"], "a tilt arrow on a look-at move")
    at(d, "a tilt arrow on a look-at move", slider=1265)
    assert abs(d["at"][1] - got["tilt arrow from"]["a"] - 5) < 0.3, f"a tilt arrow on a look-at move, from {got['tilt arrow from']['a']}: {d}"
    for where, what in (("subject after the zoom's", "zoom arrow on a look-at move"), ("the slider still waits", "zoom arrow in the swing")):
        d = rests(got[what], what)
        at(d, what, slider=1265, zoom=5300)
        assert 1 in (got[where]["a"], got[where]["b"]), f"{what}: the subject is let go: {got[where]}"
    for name in ("off the subject after the zoom's", "off the subject after the swing"):
        assert got[name]["a"] < 0.06, f"{name}: {got[name]['a']} degrees"
    assert got["in the swing"]["a"] == 7 and got["the slider waits"]["a"] > 2, f"no swing under way: {got['in the swing']}, {got['the slider waits']}"
    d = got["the slider sets off"]
    assert d["a"] < 0.35 + 2 * gap and d["b"] == 255, f"a tilt arrow in the swing: the slider sets off after {d['a']:.2f} s, subject {d['b']:.0f}"
    assert got["the slider still waits"]["a"] > 2, f"a zoom arrow ends the swing: {got['the slider still waits']}"
    d = rests(got["tilt arrow in the swing"], "a tilt arrow in the swing")
    at(d, "a tilt arrow in the swing", slider=1265)
    assert 0 <= d["at"][0] - got["pan in the swing from"]["a"] < 8, f"a tilt arrow in the swing: the pan does not come to rest, from {got['pan in the swing from']['a']}: {d}"
    a, b = got["head without"]["a"], got["head with the zoom's arrow"]
    assert a > 1 and b["a"] > a - 0.05 and b["b"] == 1, f"a zoom arrow on a slide by hand: the head slows from {a:.2f} to {b['a']:.2f} degrees/s, subject {b['b']:.0f}"
    at(rests(got["zoom arrow on a slide by hand"], "a zoom arrow on a slide by hand"), "a zoom arrow on a slide by hand", zoom=5300)
    d, was = rests(got["tilt arrow on a slide by hand"], "a tilt arrow on a slide by hand"), got["tilt on a slide by hand from"]
    assert was["b"] == 255 and abs(d["at"][1] - was["a"] - 5) < 0.3, f"a tilt arrow on a slide by hand, from {was}: {d}"

    # The state, and what sets off just after an arrow.
    for name in ("an arrow's state", "a slide after the slider's own", "state under the zoom's stick"):
        assert got[name]["a"] == 2, f"{name}: the mount is on its way to a place, and says {got[name]['a']:.0f}"
    at(rests(got["a slide just after arrows"], "a slide just after arrows"), "a slide just after arrows", pan=10, slider=1265, zoom=5300)
    d, was = rests(got["a slide on a recall"], "a slide on a recall"), got["pan and zoom before the slide"]
    assert d["at"][2] == 1265 and 0 < d["at"][0] - was["a"] < 8 and 0 < d["at"][3] - was["b"] < 1500, f"a slide on a recall, from {was}: the recall goes on: {d}"
    at(rests(got["a look-at move just after the zoom's"], "a look-at move just after the zoom's"), "a look-at move just after the zoom's", slider=1265, zoom=5300)
    assert got["off the subject after that"]["a"] < 0.06, f"a look-at move just after the zoom's arrow: {got['off the subject after that']['a']} degrees off"
    d, was = rests(got["tilt arrow on a turn to a subject"], "a tilt arrow on a turn to a subject"), got["pan on a turn from"]
    assert was["b"] > 5 and 0 < d["at"][0] - was["a"] < 8, f"a tilt arrow on a turn to a subject: the pan does not come to rest, from {was}: {d}"

    # A recall.
    d = rests(got["zoom stick on a recall"], "the zoom's stick on a recall")
    at(d, "the zoom's stick on a recall", pan=30, tilt=10, slider=500)
    alone, d = rests(got["recall alone"], "a recall"), rests(got["zoom arrow on a recall"], "a zoom arrow on a recall")
    at(d, "a zoom arrow on a recall", pan=30, tilt=10, slider=500)
    assert got["state after it"]["a"] == 2 and abs(d["took"] - alone["took"]) < late, f"a zoom arrow on a recall: {d}, alone {alone['took']:.2f} s"
    assert abs(d["at"][3] - got["zoom from"]["a"] + 400) < 60, f"a zoom arrow on a recall, from {got['zoom from']['a']}: {d}"

    # CV Track, and sticks let go.
    d = got["CV Track's pan"]
    assert d["a"] > 1 and d["b"] > 0.97 * d["a"], f"a slider arrow under CV Track: the head slows from {d['a']:.2f} to {d['b']:.2f} degrees/s"
    at(rests(got["slider arrow under CV Track"], "a slider arrow under CV Track"), "a slider arrow under CV Track", slider=200)
    for who in range(3):
        for which in range(1, 4):
            for slide in range(2):
                d = got[f"let go {who}{which}{slide}"]
                assert abs(d["a"]) < 0.2 and d["b"] == 0, f"{('a controller', 'CV Track', 'the hub')[who]} lets go just after the {AXES[which]}'s arrow" \
                    f"{', on a slide' if slide else ''}: the pan runs on {d['a']:.2f} degrees"
            d = rests(got[f"after it {who}{which}"], f"let go after the {AXES[which]}'s arrow")
            at(d, f"let go after the {AXES[which]}'s arrow", **{AXES[which]: {1: 5, 2: 150, 3: 5300}[which]})
    d = got["at rest on its way"]
    assert d["a"] == 0 and d["b"] == 1, f"a slider that turns round for its arrow: {d['a']:.0f} times called at rest on the way, turned {d['b']:.0f} times"


TMP = pathlib.Path(tempfile.mkdtemp(prefix="arrows-"))
try:
    kinds = [(lib, gap) for lib in LIBS for gap in (0, 0.045)]
    exe = build_both(TMP, "arrows", MAIN)
    old_tree = old_motion(TMP)
    jobs = [(exe[lib], gap) for lib, gap in kinds]
    if old_tree:
        jobs.append((build(TMP, "arrows-old", MAIN, tree=old_tree), 0))
    answers = run_all(jobs)
    for (lib, gap), got in zip(kinds, answers):
        print(f"{LIB_NAME[lib]}, " + ("with 45 ms passes of loop():" if gap else "loop() every ms:"))
        check(got, gap)
        print("   the slider gets there, on time, whatever is pressed for the head or the zoom   OK\n"
              "   a slide, a subject, a recall, CV Track: what the arrow is not about goes on    OK\n"
              "   a stick let go just after an arrow stops at once                                OK")

    print("\nthe code of before 2026-12-21:")
    if old_tree:
        old = answers[-1]
        short = [old[f"teaching: {what}"]["at"][2] for what in ("pan arrow", "tilt arrow", "arrow, then stick")]
        assert max(short) < 200, f"the old code no longer stops the slider: {short}"
        assert abs(old["teaching: pan stick"]["at"][2] - 1265) < 0.1, f"the old code stops it for a stick, too: {old['teaching: pan stick']}"
        print(f"   the slider stops at {short[0]:.0f} mm for a pan arrow, and goes on under a stick          OK")
    else:
        print("   not in this copy's history: skipped")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
