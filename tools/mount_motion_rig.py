"""A mount's own motion code turning on this computer, for the tests.

firmware/teensy41_mount_ts3/MountMotion.cpp, the file the rig runs, compiled over
stand-ins for the Teensy core, the motor drivers and TeensyStep 3 whose motors
turn as the library's do.  A test writes a main() against rig.h, whose Rig is
one mount with Find Limits done, and builds it with build().

unguarded() is that file without the 2026-12-21 fix to the two-axis jogs: the
code on a mount that has not been flashed since.

Used by test_pt_jog_during_goto.py and test_recall_guard.py.
"""
import pathlib
import re
import shutil
import subprocess

REPO = pathlib.Path(__file__).resolve().parent.parent
TS3 = REPO / "firmware" / "teensy41_mount_ts3"
CPP = (TS3 / "MountMotion.cpp").read_text()
CXX = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")

ARDUINO_H = r'''
// The Teensy core's names: a clock the test turns, and silent serial ports.
#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
extern uint32_t g_ms;
inline uint32_t millis() { return g_ms; }
inline uint32_t micros() { return g_ms * 1000u; }
inline void delay(uint32_t) {}
inline void delayMicroseconds(uint32_t) {}
inline void noInterrupts() {}
inline void interrupts() {}
inline void pinMode(int, int) {}
inline int  digitalRead(int) { return 0; }
inline void digitalWrite(int, int) {}
inline int  digitalPinToInterrupt(int p) { return p; }
inline void attachInterrupt(int, void (*)(), int) {}
inline void detachInterrupt(int) {}
#define INPUT 0
#define OUTPUT 1
#define HIGH 1
#define LOW 0
#define RISING 3
#define FASTRUN
#define F(x) x
#define PI 3.1415926535897932384626433832795
#define DEG_TO_RAD 0.017453292519943295769236907684886
#define RAD_TO_DEG 57.295779513082320876798154814105
template <class A, class B, class C> auto constrain(A v, B lo, C hi) -> decltype(v + lo + hi) { return v < lo ? lo : (v > hi ? hi : v); }
template <class A, class B> auto max(A a, B b) -> decltype(a + b) { return a > b ? a : b; }
template <class A, class B> auto min(A a, B b) -> decltype(a + b) { return a < b ? a : b; }
struct Print {
    int printf(const char *, ...) { return 0; }
    template <class T> void println(T) {}
    void println() {}
    template <class T> void print(T) {}
};
struct HardwareSerial : Print { void begin(uint32_t) {} };
extern HardwareSerial Serial, Serial3, Serial4, Serial5, Serial8;
'''
TMCSTEPPER_H = r'''
#pragma once
#include <Arduino.h>
struct TMC2209Stepper {
    TMC2209Stepper(HardwareSerial *, float, uint8_t) {}
    void begin() {} void toff(int) {} void en_spreadCycle(bool) {} void rms_current(uint16_t) {}
    void pwm_autoscale(bool) {} void pdn_disable(bool) {} void mstep_reg_select(bool) {} void microsteps(uint16_t) {}
    void SGTHRS(uint8_t) {} uint8_t SGTHRS() { return 0; }
    void TCOOLTHRS(uint32_t) {} uint32_t TCOOLTHRS() { return 0; }
    uint16_t SG_RESULT() { return 500; } uint32_t DRV_STATUS() { return 0; } uint32_t GCONF() { return 0; }
    uint32_t GSTAT() { return 0; } uint32_t IHOLD_IRUN() { return 0; } uint32_t IOIN() { return 0; } uint32_t CHOPCONF() { return 0; }
};
'''
TEENSYSTEP_H = r'''
// TeensyStep 3 as ts4_on_ts3.h uses it, turning: rotateAsync(v) ramps to v and
// goes on for ever, moveAbsAsync() ramps down at its target, stopAsync() ramps
// to rest, emergencyStop() stands still at once.
#pragma once
#include <Arduino.h>
#include <vector>
namespace TeensyStep {
    enum class errorCode { OK = 0 };
    constexpr bool isWarning(errorCode) { return false; }
    constexpr bool isError(errorCode) { return false; }
    inline const char *describe(errorCode) { return ""; }
    inline void attachErrFunc(void (*)(errorCode)) {}
    class Stepper {
     public:
        inline static std::vector<Stepper *> made;       // in the order MountMotion makes them: pan, tilt, slider, zoom
        enum { OFF, ROTATE, STOPPING, MOVE } mode = OFF;
        double pos = 0, v = 0, want = 0, limit = 1000, acc = 1000, target = 0;
        Stepper(int, int) { made.push_back(this); }
        Stepper(const Stepper &) = delete;
        Stepper &setMaxSpeed(float s)     { limit = std::fabs(s); return *this; }
        Stepper &setAcceleration(float a) { acc = a > 1 ? a : 1; return *this; }
        void setPositionCounter(int32_t p) { pos = p; }
        errorCode rotateAsync(float s)    { want = std::max(-limit, std::min(limit, (double)s)); mode = ROTATE; return errorCode::OK; }
        errorCode moveAbsAsync(int32_t p) { target = p; mode = MOVE; return errorCode::OK; }
        errorCode stopAsync()             { if (mode != OFF) mode = STOPPING; return errorCode::OK; }
        void emergencyStop()              { v = 0; mode = OFF; }
        int32_t getPosition() const       { return (int32_t)std::lround(pos); }
        bool isMoving() const             { return mode != OFF; }
        void tick(double dt) {
            double w = mode == ROTATE ? want : 0;
            if (mode == MOVE) {
                double e = target - pos;
                if (std::fabs(e) < 1 && std::fabs(v) < 2 * acc * dt + 50) { pos = target; v = 0; mode = OFF; return; }
                w = (e > 0 ? 1 : -1) * std::min(limit, std::sqrt(2 * acc * std::fabs(e)));
            }
            double dv = acc * dt;
            v = w > v ? std::min(w, v + dv) : std::max(w, v - dv);
            pos += v * dt;
            if (mode == STOPPING && v == 0) mode = OFF;
        }
    };
}
'''
RIG_H = r'''
// One mount, its motors turning, its clock turned by the test.
#pragma once
#include "MountMotion.h"
#include <functional>
#include <memory>
#include <string>
uint32_t g_ms = 1000;
HardwareSerial Serial, Serial3, Serial4, Serial5, Serial8;

static const double RAIL_MM = 800, ZOOM_END = 20000;
// How far past an end of the rail is no runaway.  A stick thrown the other way
// turns the slider round at the preset's own acceleration, 40 mm/s at 40 mm/s2:
// thrown just short of an end, the slider dips up to 20 mm past it and comes
// back.  One that has run away goes on for ever.
static const double DIP_MM = 25;
static const double MM = NOMINAL_SLIDER_MM_PER_STEP;

struct Rig {
    std::unique_ptr<MountMotion> m{new MountMotion()};
    TeensyStep::Stepper *ax[4];
    double lowMm = 0, highMm = 0, lowZoom = 0, highZoom = 0;      // the furthest each has been
    Rig() {
        TeensyStep::Stepper::made.clear();
        m->begin();
        for (int i = 0; i < 4; i++) ax[i] = TeensyStep::Stepper::made.at(i);
        m->setLimits(AXIS_SLIDER, 0, (int32_t)(RAIL_MM / MM));       // as after Find Limits
        m->setLimits(AXIS_ZOOM, 0, (int32_t)ZOOM_END);
    }
    void run(uint32_t ms, const std::function<void()> &each = nullptr, uint32_t every = 50) {
        for (uint32_t i = 0; i < ms; i++) {
            if (each && i % every == 0) each();
            m->update();
            for (auto *a : ax) a->tick(0.001);
            g_ms++;
            double s = ax[2]->pos * MM, z = ax[3]->pos;
            lowMm = std::min(lowMm, s); highMm = std::max(highMm, s);
            lowZoom = std::min(lowZoom, z); highZoom = std::max(highZoom, z);
        }
    }
    void recall(double pan, double tilt, double mm, double zoom, int preset) {        // as CMD_GOTO_SLOT does it
        int32_t p = (int32_t)(pan / NOMINAL_PAN_DEG_PER_STEP), t = (int32_t)(tilt / NOMINAL_TILT_DEG_PER_STEP);
        if (m->getState() == STATE_MOVING_TO_POS) m->retargetTo(p, t, (int32_t)(mm / MM), (int32_t)zoom, preset, preset);
        else                                      m->moveTo(p, t, (int32_t)(mm / MM), (int32_t)zoom, preset, preset);
    }
    bool turning() const { for (auto *a : ax) if (a->isMoving()) return true; return false; }
    // Turning, and nothing will ever stop it.  (A recall still under way has
    // its axes in hand however long it takes: one with next to nowhere to go
    // creeps there, a few steps a second.)
    bool loose() const { return turning() && m->getState() != STATE_MOVING_TO_POS; }
    // The slider brought to rest, if a stick or nothing at all has it.  A
    // recall landing on one still travelling brakes it by its share of the
    // move, which can be gently: a fault of its own, not for the random tests.
    // (Bounded: a slider that has run away never does come to rest.)
    bool sliding() const { return ax[2]->v != 0 && m->getState() != STATE_MOVING_TO_POS; }
    void show(const char *name, bool brace = true) {              // a line of JSON; brace: this starts it
        printf("%s\"name\":\"%s\",\"pan\":%.2f,\"tilt\":%.2f,\"slider\":%.1f,\"zoom\":%.0f,\"state\":%d,\"turning\":%s,"
               "\"lowMm\":%.1f,\"highMm\":%.1f}\n", brace ? "{" : "", name, ax[0]->pos * NOMINAL_PAN_DEG_PER_STEP,
               ax[1]->pos * NOMINAL_TILT_DEG_PER_STEP, ax[2]->pos * MM, ax[3]->pos, (int)m->getState(),
               turning() ? "true" : "false", lowMm, highMm);
    }
};
'''


def build(tmp: pathlib.Path, name: str, main: str, *flags, cpp: str = CPP) -> pathlib.Path:
    """main (C++ that includes rig.h) with this MountMotion.cpp, in tmp/name: the program."""
    d = tmp / name
    d.mkdir()
    for file, text in (("Arduino.h", ARDUINO_H), ("TMCStepper.h", TMCSTEPPER_H), ("TeensyStep.h", TEENSYSTEP_H),
                       ("rig.h", RIG_H), ("main.cpp", main), ("MountMotion.cpp", cpp)):
        (d / file).write_text(text)
    r = subprocess.run([CXX, "-std=c++17", "-O1", "-w", *flags, "-I", str(d), "-I", str(TS3),
                        "-I", str(REPO / "firmware" / "shared"),
                        str(d / "main.cpp"), str(d / "MountMotion.cpp"), "-o", str(d / "run")],
                       capture_output=True, text=True)
    assert r.returncode == 0, f"{name} does not compile over the stand-ins:\n{r.stderr[:3000]}"
    return d / "run"


def unguarded(cpp: str = CPP) -> str:
    for fn in ("jogPanTilt", "jogSliderZoom"):
        i = cpp.index(f"void MountMotion::{fn}(")
        body = cpp[i:cpp.index("\n}", i)]
        blocks = re.findall(r"\n    if \(_state == STATE_MOVING_TO_POS\) \{\n(?:        .*\n|\n)*?    \}\n", body)
        assert len(blocks) == 1, f"{fn}() no longer deals with a recall under way in one block: {len(blocks)} found"
        cpp = cpp[:i] + body.replace(blocks[0], "\n") + cpp[i + len(body):]
    return cpp
