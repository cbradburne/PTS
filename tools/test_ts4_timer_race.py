"""A move started just after another finished must survive the next cleanupTimer().

Our patched TeensyStep4 keeps a finished move's timer instead of handing it back
from inside the step interrupt: stepISR() stops it, sets timerPendingReturn, and
MountMotion::update() calls cleanupTimer() at the top of every pass to return
it. The mark must therefore live exactly as long as that timer does.

It did not. startMoveTo() and emergencyStop() hand the timer back themselves
and left the mark set, so the NEXT cleanupTimer() took whatever timer the axis
had by then — the new move's — and stopped it.

    pass N    cleanupTimer()                      nothing pending yet
              ...the back-off leg arrives (ISR)   timer kept, mark set
              limit find: !isMoving -> next leg   startMoveTo(): old timer
                                                  returned, new one made,
                                                  MARK STILL SET
    pass N+1  cleanupTimer()                      returns the new leg's timer,
                                                  isMoving = false
              limit find: !isMoving               "no end stop", 0 steps

That is the report a cam1 zoom limit find gave on 2026-11-28: the far leg
"ran" 0.00 turns. This race is the code path that produces exactly that
report; it was never caught in the act, so it is the leading explanation, not
a proven one. The same window follows an E-STOP that lands as a move finishes:
emergencyStop() returned the timer with the mark still on, and startRotate()
clears the mark only while it still holds the old timer — so the next jog was
stopped too.

This compiles the library's real stepperbase.cpp and stepper.cpp on the host,
with a stand-in timer pool, and plays the step interrupt by hand. Section 5
compiles the code as it was and shows the same steps kill the leg there.

Run directly, or via tools/run_tests.sh with the rest.
"""
import os, pathlib, re, subprocess, sys, tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
LIB  = REPO / "libraries/TeensyStep4/src"
BASE = (LIB / "stepperbase.cpp").read_text()
MM   = (REPO / "firmware/teensy41_mount/MountMotion.cpp").read_text()

ARDUINO_H = r"""
#pragma once
#include <cstdint>
#include <cstdlib>
#include <cmath>
#include <string>
#define OUTPUT 1
#define HIGH   1
#define LOW    0
#define constrain(amt, low, high) ((amt) < (low) ? (low) : ((amt) > (high) ? (high) : (amt)))
inline void pinMode(int, int) {}
inline void digitalWriteFast(int, int) {}
inline void delayMicroseconds(unsigned) {}
inline void delay(unsigned) {}
inline void noInterrupts() {}
inline void interrupts() {}
"""

HARNESS = r"""
#include <cstdio>
#include "stepperbase.cpp"      // the version under test (this directory first)
#include "stepper.cpp"
using namespace TS4;

// A timer channel as TimerFactory hands it out: lent until returned.
struct FakeTimer : ITimer {
    callback_t step_cb, reset_cb;
    bool running = false;
    bool lent    = false;
    void setPulseParams(float, unsigned) override {}
    void attachCallbacks(callback_t s, callback_t r) override { step_cb = s; reset_cb = r; }
    void updateFrequency(float) override {}
    void start() override { running = true; }
    void stop()  override { running = false; }
};
static FakeTimer pool[4];
static int returned_twice = 0;

namespace TS4 { namespace TimerFactory {
    void attachModule(ITimerModule*) {}
    ITimer* makeTimer() {
        for (auto& t : pool) if (!t.lent) { t.lent = true; t.running = false; return &t; }
        return nullptr;
    }
    void returnTimer(ITimer* t) {
        FakeTimer* f = static_cast<FakeTimer*>(t);
        if (!f->lent) returned_twice++;
        f->lent = false;
        f->running = false;
    }
}}

static void fresh() { for (auto& t : pool) { t.lent = false; t.running = false; } returned_twice = 0; }
static int lent() { int n = 0; for (auto& t : pool) n += t.lent; return n; }
static FakeTimer* running_timer() { for (auto& t : pool) if (t.running) return &t; return nullptr; }

// The step interrupt, by hand: until the timer stops itself, or k times.
static void run_until_stopped() { int n = 0; while (FakeTimer* t = running_timer()) { if (++n > 100000) break; t->step_cb(); } }
static void tick(int k) { for (int i = 0; i < k; i++) if (FakeTimer* t = running_timer()) t->step_cb(); }

static void motor(Stepper& m) { m.setMaxSpeed(2000); m.setAcceleration(20000); }

int main() {
    // A: the limit find's far leg, started in the pass the back-off leg ended.
    {
        fresh(); Stepper m(1, 2); motor(m);
        m.setTargetAbs(200); m.moveAsync();
        m.cleanupTimer();                    // top of update(): nothing pending yet
        run_until_stopped();                 // the back-off leg arrives after it
        int first = m.getPosition();
        m.setTargetAbs(-300); m.moveAsync(); // the state machine starts the far leg
        int started = m.isMoving;
        m.cleanupTimer();                    // top of the next update()
        int after = m.isMoving, running = running_timer() != nullptr;
        run_until_stopped();
        int second = m.getPosition();
        m.cleanupTimer();
        printf("A first=%d started=%d after=%d running=%d second=%d lent=%d twice=%d\n",
               first, started, after, running, second, lent(), returned_twice);
    }
    // B: an E-STOP lands as a move finishes, then a jog.
    {
        fresh(); Stepper m(1, 2); motor(m);
        m.setTargetAbs(100); m.moveAsync();
        run_until_stopped();                 // finished, its timer kept for cleanup
        m.emergencyStop();                   // E-STOP before that cleanup
        m.rotateAsync(1500);                 // the next jog
        int started = m.isMoving;
        m.cleanupTimer();
        int after = m.isMoving, running = running_timer() != nullptr;
        int p0 = m.getPosition(); tick(50); int moved = m.getPosition() - p0;
        m.stopAsync(); tick(1); m.cleanupTimer();
        printf("B started=%d after=%d running=%d moved=%d lent=%d twice=%d\n",
               started, after, running, moved, lent(), returned_twice);
    }
    // C: the normal path still hands timers back, and a jog after it survives.
    {
        fresh(); Stepper m(1, 2); motor(m);
        m.setTargetAbs(100); m.moveAsync();
        run_until_stopped();
        m.cleanupTimer();                    // the finished move's timer goes back here
        int lent_after_cleanup = lent(), moving = m.isMoving;
        m.rotateAsync(1500);
        m.cleanupTimer();
        int jog = m.isMoving && running_timer() != nullptr;
        tick(20); m.stopAsync(); tick(1); m.cleanupTimer();
        printf("C lent_after_cleanup=%d moving=%d jog=%d lent=%d twice=%d\n",
               lent_after_cleanup, moving, jog, lent(), returned_twice);
    }
    return 0;
}
"""


def body(src: str, signature: str) -> tuple:
    """(start, end) of a function body in src, from its signature to its closing brace."""
    start = src.index(signature)
    end = src.index("\n    }\n", start)
    return start, end


def as_it_was(src: str) -> str:
    """The library before this fix: no clearing of the mark in these two."""
    for sig in ("void StepperBase::startMoveTo(", "void StepperBase::emergencyStop("):
        a, b = body(src, sig)
        part = src[a:b]
        assert part.count("timerPendingReturn = false;") == 1, \
            f"{sig}: expected exactly one clearing of the mark to take out"
        src = src[:a] + re.sub(r"\n[ \t]*timerPendingReturn = false;", "", part) + src[b:]
    return src


def run(base_src: str, tag: str) -> dict:
    d = pathlib.Path(tempfile.mkdtemp(prefix=f"ts4race-{tag}-"))
    (d / "Arduino.h").write_text(ARDUINO_H)
    (d / "stepperbase.cpp").write_text(base_src)
    (d / "harness.cpp").write_text(HARNESS)
    exe = d / "harness"
    cc = subprocess.run(["c++", "-std=c++17", "-O1", "-Wall", "-Werror", f"-I{d}", f"-I{LIB}",
                         "-o", str(exe), str(d / "harness.cpp")], capture_output=True, text=True)
    assert cc.returncode == 0, f"the harness does not compile ({tag}):\n{cc.stderr}"
    out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, f"the harness crashed ({tag}):\n{out.stderr}"
    res = {}
    for line in out.stdout.splitlines():
        name, *pairs = line.split()
        res[name] = {k: int(v) for k, v in (p.split("=") for p in pairs)}
    return res


def ok(text: str) -> None:
    print(f"   {text:<60}OK")


now = run(BASE, "now")
A, B, C = now["A"], now["B"], now["C"]

print("1. a limit find's far leg, started in the pass the leg before it ended:")
assert A["first"] == 200 and A["started"] == 1, f"the harness did not set up the race: {A}"
assert A["after"] == 1 and A["running"] == 1, \
    "the next cleanupTimer() stopped the leg that had just started (the far leg's 0.00 turns)"
ok("the next cleanupTimer() leaves the new leg running")
assert A["second"] == -300, f"the far leg did not reach its target: at {A['second']}, not -300"
ok("and it reaches its target")

print("\n2. an E-STOP as a move finishes, then a jog:")
assert B["started"] == 1, f"the jog did not start at all: {B}"
assert B["after"] == 1 and B["running"] == 1, \
    "after an E-STOP that came as a move finished, the next jog was stopped by cleanupTimer()"
assert B["moved"] == 50, f"the jog did not step: {B['moved']} steps for 50 interrupts"
ok("the jog survives the next cleanupTimer() and steps")

print("\n3. the normal path is unchanged:")
assert C["lent_after_cleanup"] == 0 and C["moving"] == 0, \
    "cleanupTimer() no longer hands a finished move's timer back"
ok("cleanupTimer() hands a finished move's timer back")
assert C["jog"] == 1, "a jog after a cleaned-up move was stopped by the next cleanupTimer()"
ok("a jog after it survives the next cleanupTimer()")

print("\n4. every timer handed back exactly once:")
for name, r in (("a limit find's legs", A), ("E-STOP then jog", B), ("the normal path", C)):
    assert r["lent"] == 0, f"{name}: a timer was never handed back ({r['lent']} still out)"
    assert r["twice"] == 0, f"{name}: a timer was handed back twice"
    ok(f"{name}: none kept, none returned twice")

print("\n5. the same steps on the code as it was:")
old = run(as_it_was(BASE), "old")
assert old["A"]["after"] == 0 and old["A"]["second"] == old["A"]["first"], \
    "the old code no longer loses the far leg here, so this file is not testing the race"
ok("the far leg is stopped before its first step (0.00 turns)")
assert old["B"]["after"] == 0, \
    "the old code no longer loses the jog after an E-STOP, so section 2 is not testing it"
ok("the jog after an E-STOP is stopped")

print("\n6. the rig's side of it:")
upd = MM[MM.index("void MountMotion::update() {"):]
upd = upd[:upd.index("\n}\n")]
assert "_stepper[i]->cleanupTimer();" in upd, \
    "MountMotion::update() no longer hands back finished moves' timers; re-read this test"
ok("MountMotion::update() still calls cleanupTimer() per axis")

print("\nALL CHECKS PASSED")
