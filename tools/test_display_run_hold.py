"""RUN on the hub displays starts a run only when it is HELD for five seconds.

Asked for on 2026-12-04: the per-camera screen's RUN was one tap from setting a
camera moving, and a brush of the screen in the middle of an event is a tap.
Now RUN has to be held five seconds to start a run: the button fills from the
left and counts down, and letting go early sends nothing and says "HOLD 5 SEC".
A tap still stops a run, at once: a stop should never wait.

Played here on the clock, not read: the P4's host harness
(firmware/esp32_display_p4/host) builds the real hub_display.cpp and the real
LVGL for this Mac, and this file's script presses and lifts RUN the way the
touch panel does, on a fake clock, and checks what reached the mount and when.
The S3's RUN is the same code, held to it by test_display_run_button.py.

  A  a tap starts nothing, and the button says to hold
  B  held: the start at five seconds, once; the mount's report turns it into
     STOP while the finger is still down, and the lift then sends nothing
  C  STOP is one tap: the stop goes on the lift, at once
  D  the touch panel missing a frame mid-hold is not letting go (the S3's
     GT911 library reports an unfinished frame as no touch at all)
  E  let go at 4.9 s: nothing, ever
  F  the run started from somewhere else under the finger: the hold ends, and
     its lift does not stop a run it did not start
  G  a camera switch mid-hold sends nothing to either camera
  H  the screen torn down mid-hold (a second finger on Positions): nothing
     sent, and the hold's timer goes with the screen
  I  a camera that is off says OFFLINE on the press, not after five seconds
  J  no report after the start: STARTING gives way to RUN after RUN_START_MS
  K  the run ends under the finger on STOP: the lift starts nothing (it is
     decided again, and only a stop may go on a lift)
  L  the camera drops off mid-hold: the screen goes to Home, and the hold goes
     with it, even with the camera back before five seconds (DISCONNECT_RETURN
     and BACK only hide the screen: the hold would go on unseen)
  M  the positions cleared mid-hold: decided again at five seconds,
     "2+ POSITIONS", nothing sent

The first run builds LVGL for the Mac (it is kept in .build/p4-host after).

Run directly, or via tools/run_tests.sh with the rest.
"""
import os, pathlib, re, shutil, subprocess, sys, tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
RENDER = REPO / "firmware/esp32_display_p4/host/render.sh"

SCRIPT = r'''
// RUN's hold, on the clock — written by tools/test_display_run_hold.py and
// played by the harness every SCRIPT_STEP_MS.
#include <functional>
static int _checks = 0, _fails = 0;
#define CHECK(cond, ...) do { _checks++; if (!(cond)) { _fails++;                 \
    printf("FAIL t=%u ", (unsigned)_now_ms); printf(__VA_ARGS__); printf("\n"); } \
} while (0)

static const char *run_text() { return _det_run_lbl ? lv_label_get_text(_det_run_lbl) : "(gone)"; }
static bool reads(const char *s) { return strcmp(run_text(), s) == 0; }
static int sent(uint8_t cmd) { int n = 0; for (auto &c : _sent) n += c.cmd == cmd; return n; }
static uint32_t sent_at(uint8_t cmd) { for (auto &c : _sent) if (c.cmd == cmd) return c.t; return 0; }
static int runs() { return sent(CMD_START_RUN) + sent(CMD_START_LOOK_AT_MOVE) + sent(CMD_STOP_RUN); }
static void report(uint8_t run) { hub_ui_update_cam(2, 1, 0, -61, DISP_CAM_BLE_LINKED, 0, run); }

struct Act { uint32_t at; std::function<void()> fn; };
static std::vector<Act> _plan;
static size_t   _pi = 0;
static uint32_t _w  = 0;      // where the plan is being written, ms
static uint32_t _T  = 0;      // the press a scenario times from

static void then(uint32_t after, std::function<void()> fn) { _w += after; _plan.push_back({ _w, fn }); }

static void plan() {
    then(20, [] { _pending_cam = 1; _pending_action = NavAction::OPEN_DETAIL; });   // CAM 2: 4 positions

    // A. a tap starts nothing, and says to hold
    then(500, [] { _sent.clear(); run_press(); });
    then(200, [] { run_release(); });
    then(400, [] { CHECK(reads("HOLD 5 SEC"), "A: after a tap RUN reads '%s', not the hint", run_text()); });
    then(6000, [] { CHECK(runs() == 0, "A: a tap sent %d run command(s)", runs());
                    CHECK(reads("RUN"), "A: after the hint RUN reads '%s'", run_text()); });

    // B. held: the start at five seconds, once; the lift sends nothing
    then(500, [] { _sent.clear(); _T = _now_ms; run_press(); });
    then(2500, [] { CHECK(reads("HOLD 3"), "B: 2.5 s in RUN reads '%s'", run_text()); });
    then(2400, [] { CHECK(runs() == 0, "B: %d run command(s) before 5 s", runs());
                    CHECK(reads("HOLD 1"), "B: 4.9 s in RUN reads '%s'", run_text()); });
    then(200, [] {
        CHECK(sent(CMD_START_RUN) == 1 && runs() == 1, "B: held 5.1 s: %d start(s), %d run command(s)",
              sent(CMD_START_RUN), runs());
        uint32_t after = sent_at(CMD_START_RUN) - _T;
        CHECK(after >= RUN_HOLD_MS && after <= RUN_HOLD_MS + RUN_TICK_MS + 20,
              "B: the start went %u ms after the press", (unsigned)after);
        CHECK(reads("STARTING"), "B: started, RUN reads '%s'", run_text()); });
    then(100, [] { report(STATUS_RUN_POSITIONS); });        // the mount runs, the finger still down
    then(10, [] { CHECK(reads("STOP"), "B: the mount runs, RUN reads '%s'", run_text()); });
    then(200, [] { run_release(); });
    then(1000, [] { CHECK(runs() == 1, "B: the lift after the start sent %d more", runs() - 1);
                    CHECK(reads("STOP"), "B: after the lift RUN reads '%s'", run_text()); });

    // C. STOP is one tap, sent on the lift at once
    then(500, [] { _sent.clear(); run_press(); });
    then(100, [] {
        CHECK(runs() == 0, "C: the press on STOP sent %d before the lift", runs());
        run_release();
        CHECK(sent(CMD_STOP_RUN) == 1 && runs() == 1, "C: a tap on STOP sent %d stop(s), %d run command(s)",
              sent(CMD_STOP_RUN), runs());
        CHECK(sent_at(CMD_STOP_RUN) == _now_ms, "C: the stop waited %u ms",
              (unsigned)(_now_ms - sent_at(CMD_STOP_RUN))); });
    then(10, [] { report(0); });
    then(10, [] { CHECK(reads("RUN"), "C: stopped, RUN reads '%s'", run_text()); });

    // D. a frame the touch panel missed, mid-hold, is not letting go
    then(500, [] { _sent.clear(); _T = _now_ms; run_press(); });
    then(2000, [] { run_release(); });
    then(40, [] { run_press(); });
    then(460, [] { CHECK(reads("HOLD 3"), "D: 2.5 s into a hold that lost a frame RUN reads '%s'", run_text()); });
    then(2600, [] { CHECK(sent(CMD_START_RUN) == 1 && runs() == 1, "D: a lost frame: %d start(s)",
                          sent(CMD_START_RUN)); run_release(); });
    then(10, [] { report(STATUS_RUN_POSITIONS); });
    then(10, [] { report(0); });

    // E. let go at 4.9 s: nothing, ever
    then(500, [] { _sent.clear(); run_press(); });
    then(4900, [] { run_release(); });
    then(400, [] { CHECK(runs() == 0, "E: let go at 4.9 s and %d run command(s) went", runs());
                   CHECK(reads("HOLD 5 SEC"), "E: let go at 4.9 s, RUN reads '%s'", run_text()); });
    then(3000, [] { CHECK(runs() == 0, "E: ...and later %d", runs()); });

    // F. started from somewhere else under the finger
    then(500, [] { _sent.clear(); run_press(); });
    then(2000, [] { report(STATUS_RUN_POSITIONS); });
    then(10, [] { CHECK(reads("STOP"), "F: run started elsewhere mid-hold, RUN reads '%s'", run_text()); });
    then(1000, [] { run_release(); });
    then(400, [] { CHECK(reads("STOP"), "F: after the lift RUN reads '%s'", run_text()); });
    then(5000, [] { CHECK(runs() == 0, "F: the hold's lift sent %d run command(s)", runs()); });
    then(10, [] { report(0); });

    // G. a camera switch mid-hold
    then(500, [] { _sent.clear(); run_press(); });
    then(1000, [] { _pending_cam = 0; _pending_action = NavAction::OPEN_DETAIL; });   // CAM 1
    then(5500, [] { run_release(); });                     // held on past five seconds
    then(2000, [] { CHECK(runs() == 0, "G: a hold across a camera switch sent %d", runs()); });

    // H. the screen torn down mid-hold
    then(500, [] { _pending_cam = 1; _pending_action = NavAction::OPEN_DETAIL; });
    then(500, [] { _sent.clear(); run_press(); });
    then(1000, [] { _pending_action = NavAction::GOTO_POSITIONS; });
    then(6000, [] { CHECK(runs() == 0, "H: a hold across a screen change sent %d", runs());
                    CHECK(_run_hold_timer == nullptr, "H: the hold's timer outlived its screen"); });
    then(10, [] { _pending_action = NavAction::GOTO_STATUS_FROM_POSITIONS; });

    // I. a camera that is off refuses on the press
    then(500, [] { _pending_cam = 4; _pending_action = NavAction::OPEN_DETAIL; });   // CAM 5
    then(500, [] { _sent.clear(); run_press(); });
    then(50, [] { CHECK(reads("OFFLINE"), "I: RUN on a camera that is off reads '%s'", run_text());
                  run_release(); });
    then(6000, [] { CHECK(runs() == 0, "I: %d run command(s) to a camera that is off", runs()); });

    // J. no report after the start: STARTING gives way to RUN
    then(10, [] { _pending_cam = 1; _pending_action = NavAction::OPEN_DETAIL; });
    then(500, [] { _sent.clear(); run_press(); });
    then(5100, [] { CHECK(sent(CMD_START_RUN) == 1, "J: %d start(s)", sent(CMD_START_RUN));
                    run_release(); });
    then(RUN_START_MS, [] { CHECK(reads("RUN"), "J: no report %u ms after the start, RUN reads '%s'",
                                  (unsigned)RUN_START_MS, run_text()); });

    // K. the run ends under the finger on STOP: the lift starts nothing
    then(500, [] { report(STATUS_RUN_POSITIONS); });
    then(10, [] { CHECK(reads("STOP"), "K: running, RUN reads '%s'", run_text()); _sent.clear(); run_press(); });
    then(100, [] { report(0); });                           // the run ends, the finger still down
    then(10, [] {
        CHECK(reads("RUN"), "K: the run ended under the finger, RUN reads '%s'", run_text());
        // ...on a camera that a lift could start: else this proves nothing
        CHECK(det_run_decide(1).act == DispRunAct::START_POSITIONS, "K: CAM 2 could not start a run");
        run_release(); });
    then(10, [] { CHECK(runs() == 0, "K: the lift on a run that had ended sent %d run command(s)", runs()); });
    then(RUN_HOLD_MS + 500, [] { CHECK(runs() == 0, "K: ...and later %d", runs()); });

    // L. the camera drops off mid-hold: the screen goes to Home, and the hold
    // with it, though the camera is back, positions and all, before five seconds
    then(500, [] { _sent.clear(); run_press(); });
    then(2000, [] { hub_ui_set_disconnected(2); });
    then(100, [] { CHECK(lv_scr_act() == _scr_status, "L: CAM 2 dropped off, and its screen stayed");
                   CHECK(_run_hold_timer == nullptr, "L: the hold went on behind Home"); });
    then(900, [] { report(0); hub_ui_update_slots(2, 0x0063, 0x0002, 0xFF, 0); });   // back
    then(1900, [] {
        CHECK(det_run_decide(1).act == DispRunAct::START_POSITIONS, "L: CAM 2 could not start a run");
    });
    then(1100, [] { CHECK(runs() == 0, "L: a hold behind Home sent %d run command(s)", runs());
                    run_release(); });
    then(10, [] { CHECK(runs() == 0, "L: ...and its lift %d", runs()); });

    // M. the positions cleared mid-hold: decided again at five seconds
    then(500, [] { _pending_cam = 1; _pending_action = NavAction::OPEN_DETAIL; });
    then(500, [] { _sent.clear(); run_press(); });
    then(2000, [] { hub_ui_update_slots(2, 0x0001, 0x0002, 0xFF, 0); });            // one left
    then(3100, [] { CHECK(runs() == 0, "M: one position left mid-hold, and %d run command(s) went", runs());
                    CHECK(reads("2+ POSITIONS"), "M: one position left mid-hold, at 5 s RUN reads '%s'",
                          run_text());
                    run_release(); });
    then(10, [] { hub_ui_update_slots(2, 0x0063, 0x0002, 0xFF, 0); });
}

static void script() {
    if (_plan.empty()) plan();
    while (_pi < _plan.size() && _now_ms >= _plan[_pi].at) _plan[_pi++].fn();
    if (_pi == _plan.size()) {
        printf("RUN HOLD: %d checks, %d failed\n", _checks, _fails);
        fflush(stdout);
        longjmp(_done, 1);
    }
}
'''

print("RUN held to start, tapped to stop — the real display code, on a fake clock:")
assert shutil.which("c++") and shutil.which("cc"), "no C/C++ compiler"
tmp = pathlib.Path(tempfile.mkdtemp())
try:
    (tmp / "run_hold.inc").write_text(SCRIPT)
    env = dict(os.environ,
               HOST_CFLAGS=f'-I{tmp} -DHOST_SCRIPT="run_hold.inc" -DSCRIPT_STEP_MS=10',
               HOST_BIN="run_hold_test")
    r = subprocess.run(["sh", str(RENDER), str(tmp)], env=env, capture_output=True, text=True,
                       timeout=1800)
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"the harness failed ({r.returncode}):\n{out[-3000:]}"
    fails = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
    summary = re.search(r"^RUN HOLD: (\d+) checks, (\d+) failed$", r.stdout, re.M)
    assert summary, f"the script never finished:\n{out[-3000:]}"
    want = SCRIPT.count("CHECK(") - 1                      # less the macro's own line
    ran, failed = int(summary.group(1)), int(summary.group(2))
    assert not fails and failed == 0, "\n".join(fails)
    assert ran == want, f"{ran} of the script's {want} checks ran"
finally:
    shutil.rmtree(tmp, ignore_errors=True)

for line in ("A  a tap starts nothing; RUN says HOLD 5 SEC",
             "B  held: one start at 5 s, the lift sends no stop",
             "C  a tap on STOP stops at once",
             "D  a frame the touch panel missed is not a let-go",
             "E  let go at 4.9 s: nothing",
             "F  started elsewhere mid-hold: the lift stops nothing",
             "G  a camera switch mid-hold: nothing",
             "H  the screen gone mid-hold: nothing, timer gone",
             "I  a camera that is off: OFFLINE on the press",
             "J  no report: STARTING gives way to RUN",
             "K  the run over under a finger on STOP: nothing",
             "L  the camera gone mid-hold: the hold goes too",
             "M  positions cleared mid-hold: 2+ POSITIONS at 5 s"):
    print(f"   {line:52s} OK")
print(f"   {ran} checks")
print("\nALL CHECKS PASSED")
