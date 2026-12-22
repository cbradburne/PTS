"""A mount's own motion code on its own step library, turning on this computer.

MountMotion.cpp as the Teensy compiles it, over the real TeensyStep 3
(firmware/teensy41_mount_ts3, what the mounts run) or the real TeensyStep4
(firmware/teensy41_mount).  Only the hardware underneath is a stand-in: the
Teensy core's names, the motor drivers' serial port, and the timers, whose
interrupts come on a clock that the test turns.  So every step is one the
library decided to make, when it would have made it.

A test writes a main() against rig.h, whose Rig is one mount with Find Limits
done, and builds it with build().  What the Rig measures comes out as a line of
JSON for each show(); run() reads them.

old_motion() is the motion code before 2026-12-21, from the git history: what a
mount runs that has not been flashed since.  With it a test shows that the fault
it guards against is one it would see.

Used by the tests that import it: grep mount_motion_rig tools/*.py.
"""
import json
import os
import pathlib
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

REPO = pathlib.Path(__file__).resolve().parent.parent
TS3 = REPO / "firmware" / "teensy41_mount_ts3"
TS4 = REPO / "firmware" / "teensy41_mount"
SHARED = REPO / "firmware" / "shared"
CPP = (TS3 / "MountMotion.cpp").read_text()
CXX = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
LIBS = ("ts3", "ts4")
LIB_NAME = {"ts3": "TeensyStep 3", "ts4": "TeensyStep4"}

# The last commit before the two-axis jogs' fix, and before moves to a position
# became the library's to end.
OLD = "644466b^"

ARDUINO_H = r'''
// The Teensy core's names, on the simulation's clock (sim.h).
#pragma once
#include <algorithm>
#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <string>
#include "sim.h"
// The program takes time too, and an interrupt can come wherever they are on:
// each of these lets a little of it pass (sim_spend).
inline uint32_t millis() { sim_spend(1e-6); return (uint32_t)(uint64_t)(g_now * 1e3 + 1e-6); }
inline uint32_t micros() { sim_spend(1e-6); return (uint32_t)(uint64_t)(g_now * 1e6 + 1e-3); }
inline void noInterrupts() { g_irqOff = true; }
inline void interrupts() { g_irqOff = false; sim_spend(2e-6); }
inline void delay(uint32_t) {}
inline void delayMicroseconds(uint32_t) {}
inline void pinMode(int, int) {}
extern bool g_diag[64];
inline int  digitalRead(int p) { return g_diag[p & 63]; }
inline void digitalWrite(int, int) {}
inline void digitalWriteFast(int p, int l) { if (g_pinHook) g_pinHook(p, l); }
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
    int printf(const char *, ...) { sim_spend(20e-6); return 0; }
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
SIM_H = r'''
// The clock, in seconds since power-on, and the timers' interrupts on it.
#pragma once
#include <cstdint>
extern double g_now;
extern bool g_irqOff, g_inIrq;
extern void (*g_pinHook)(int pin, int level);     // a test can watch the pins
void sim_until(double t);                         // to t, with every interrupt due by then
inline void sim_spend(double s) { if (!g_irqOff && !g_inIrq) sim_until(g_now + s); }
'''
SIM_CPP = r'''
#include "sim.h"
double g_now = 10.0;
bool g_irqOff = false, g_inIrq = false;
void (*g_pinHook)(int, int) = nullptr;
'''
# TeensyStep 3's hardware layer (backend/Backend.h): one event for each interrupt,
# as its Teensy4Backend.cpp makes them.
TIMERS_TS3 = r'''
#include "backend/Backend.h"
#include "sim.h"
namespace TeensyStep { namespace backend {
    struct Ch { bool open = false, running = false; double due = 0; Event cur{}; unsigned count = 0; };
    static Ch ch[maxChannels];
    float maxDelay() { return 60000.0f / 150e6f; }          // Teensy4Backend: countsPerEvent / F_BUS
    void initMotor(const MotorPins &) {}
    void setPin(uint8_t, bool) {}
    errorCode open(unsigned c, const ChannelSetup &s) { ch[c] = Ch(); ch[c].open = true; ch[c].count = s.count; return errorCode::OK; }
    static void next(unsigned c, double from) {
        Event e;
        if (fetch(c, e)) { ch[c].cur = e; ch[c].due = from + e.delay; ch[c].running = true; }
        else { ch[c].running = false; ch[c].open = false; finished(c); }
    }
    void start(unsigned c) { if (ch[c].open && !ch[c].running) next(c, g_now); }
    void halt(unsigned c, int32_t *notExecuted) {
        for (unsigned i = 0; i < ch[c].count; i++) {
            notExecuted[i] = 0;
            if (ch[c].running && (ch[c].cur.stepMask >> i & 1)) notExecuted[i] = (ch[c].cur.dirMask >> i & 1) ? 1 : -1;
        }
        ch[c].running = ch[c].open = false;
    }
    static bool wasOff[8];
    static int depth = 0;
    void lock()   { wasOff[depth++ & 7] = g_irqOff; g_irqOff = true; }
    void unlock() { g_irqOff = wasOff[--depth & 7]; }
    void idle() {} void setInterruptPriority(uint8_t) {}
}}
void sim_until(double t) {
    using namespace TeensyStep::backend;
    const double from = g_now;
    g_inIrq = true;
    for (unsigned c = 0; c < maxChannels; c++)
        while (ch[c].running && ch[c].due <= t) {
            g_now = ch[c].due > from ? ch[c].due : from;
            const double at = ch[c].due;
            if (ch[c].cur.arrived) arrived(c);
            if (!ch[c].running) break;
            next(c, at);
        }
    g_inIrq = false;
    g_now = t;
}
'''
# TeensyStep4's timers as its TmrTimer runs them: start() steps at once; a step's
# period is the one set during it, in counts of the bus clock / 32, in 16 bits.
TIMERS_TS4 = r'''
#include "teensystep4.h"
#include "timers/timerfactory.h"
#include "sim.h"
namespace {
    constexpr double HZ = 150e6 / 32;
    struct FakeTimer : TS4::ITimer {
        TS4::callback_t step, reset; uint16_t pulse = 5, period = 1000; bool on = false, lent = false; double due = 0;
        void setPulseParams(float us, unsigned) override { pulse = (uint16_t)(us * (150.0f / 32.0f) + 0.5); }
        void attachCallbacks(TS4::callback_t s, TS4::callback_t r) override { step = s; reset = r; }
        void updateFrequency(float f) override {
            if (f <= 0) return;
            float p = (float)(HZ) / f - pulse - 1.5f;
            period = (uint16_t)(p < 1.0f ? 1.0f : p > 65535.0f ? 65535.0f : p);
        }
        void tick(double at) { step(); if (on) { reset(); due = at + (pulse + period + 1.5) / HZ; } }
        void start() override { if (on) return; on = true; tick(g_now); }
        void stop() override { on = false; }
    };
    struct Module : TS4::ITimerModule {
        FakeTimer t[8];
        TS4::ITimer *getChannel() override { for (auto &x : t) if (!x.lent) { x.lent = true; return &x; } fprintf(stderr, "out of timers\n"); abort(); }
        void releaseChannel(TS4::ITimer *p) override { for (auto &x : t) if (&x == p) x.lent = false; }
    };
    Module *mod;
}
namespace TS4 { void begin(bool) { if (!mod) { mod = new Module; TimerFactory::attachModule(mod); } } }
void sim_until(double t) {
    const double from = g_now;
    const bool   was  = g_inIrq;
    if (mod && !was) {
        g_inIrq = true;
        for (auto &x : mod->t)
            while (x.on && x.due <= t) { g_now = x.due > from ? x.due : from; x.tick(x.due); }
        g_inIrq = false;
        g_irqOff = false;                          // each interrupt ends with them on
    }
    g_now = t;
}
'''
RIG_H = r'''
// One mount on the real step library, its clock turned by the test.
#pragma once
#include <Arduino.h>
#include <TMCStepper.h>
#include <array>
#include <functional>
#include <memory>
#include <new>
#include <vector>
#ifdef ON_TS4
#include <teensystep4.h>
#else
#include "ts4_on_ts3.h"
#endif
#define private public            // the rig puts an axis where a test wants it
#include "MountMotion.h"
#undef private
bool g_diag[64];
HardwareSerial Serial, Serial3, Serial4, Serial5, Serial8;

static const double RAIL_MM = 800, ZOOM_END = 20000;
// One step in the axis's own unit: degrees, degrees, mm, zoom steps.
static const double UNIT[4] = {NOMINAL_PAN_DEG_PER_STEP, NOMINAL_TILT_DEG_PER_STEP, NOMINAL_SLIDER_MM_PER_STEP, 1.0};
static const double MM = UNIT[2];

// The sketch's mount is a global, so whatever its constructor leaves alone is
// zero.  On the heap it would be what the last scene left there, and work.
struct Global {
    void operator()(MountMotion *m) const { m->~MountMotion(); std::free(m); }
    static MountMotion *make() { return new (std::calloc(1, sizeof(MountMotion))) MountMotion; }
};

struct Rig {
    std::unique_ptr<MountMotion, Global> m{Global::make()};
    double loop = 0.001;                 // one pass of loop()
    double gap = 0, gapEvery = 2.0;      // and now and then one that takes longer:
    double nextGap = g_now + 0.7;        // on the mounts 33 to 45 ms, every 2 s
    double since = g_now;                // of the last mark()
    // Since then, in units: how far each axis has been, and the hardest it changed
    // speed, over 50 ms and so without the grain of single steps.
    double lo[4], hi[4], rate[4];
    int    turned[4];                    // times it turned round, by 8 steps or more
    int32_t end_[4]; int way_[4];
    std::array<int32_t, 4> past_[101]; int at_ = 0;
    std::function<void()> watch;         // after every pass, if a test wants to look

    Rig(double lowMm = 0, double highMm = RAIL_MM, double startMm = 0, double startZoom = 0) {
        m->begin();
        m->setLimits(AXIS_SLIDER, st(2, lowMm), st(2, highMm));      // as after Find Limits
        m->setLimits(AXIS_ZOOM, 0, (int32_t)ZOOM_END);
        put(2, startMm); put(3, startZoom);
        mark();
    }
    ~Rig() { m->emergencyStop(); }       // a motor left turning would keep its timer from the next one
    static int32_t st(int i, double u) { return (int32_t)std::lround(u / UNIT[i]); }
    void put(int i, double u) {
        m->zeroPosition((Axis)i); m->_stepper[i]->setPosition(st(i, u));
        for (auto &p : past_) p = here();
        mark();
    }
    std::array<int32_t, 4> here() const { std::array<int32_t, 4> p; for (int i = 0; i < 4; i++) p[i] = m->_stepper[i]->getPosition(); return p; }
    double at(int i) const { return m->_stepper[i]->getPosition() * UNIT[i]; }
    void mark() {
        since = g_now;
        auto p = here();
        for (int i = 0; i < 4; i++) { lo[i] = hi[i] = p[i] * UNIT[i]; rate[i] = 0; turned[i] = 0; end_[i] = p[i]; way_[i] = 0; }
    }
    bool turning() const { return m->movingMask() != 0; }
    bool turning(int i) const { return m->movingMask() >> i & 1; }
    // Steps/s over the last 50 ms.
    double speed(int i) const { return (past_[at_][i] - past_[(at_ + 51) % 101][i]) / 0.05; }
    // Steps/s now, if the library says (it does not under the old motion code).
    template <class S> static auto ask(const S &s, double, int) -> decltype((double)s.getSpeed()) { return s.getSpeed(); }
    template <class S> static double ask(const S &, double other, long) { return other; }
    double now(int i) const { return ask(*m->_stepper[i], speed(i), 0); }
    // How hard it changes speed, units/s2: these 50 ms against the 50 before, less what
    // is no jolt: a start, a stop or a turn at the speed a motor has without a ramp, and
    // the grain of single steps.
    double jolt(int i) const {
#ifdef ON_TS4
        const double ramp = 250;
#else
        const double ramp = 125;
#endif
        const double v = speed(i), b = (past_[(at_ + 51) % 101][i] - past_[(at_ + 1) % 101][i]) / 0.05;
        const double less = 40 + (v * b < 0 ? 2 * ramp : std::min(std::fabs(v), std::fabs(b)) < ramp ? ramp : 0);
        return std::max(0.0, std::fabs(v - b) - less) / 0.05 * UNIT[i];
    }
    // Where it would come to rest, in a command's steps.  (The old code went by where it was.)
    template <class T> static auto rests(const T &m, Axis i, int p, int) -> decltype(m.getRestPosition(i, p)) { return m.getRestPosition(i, p); }
    template <class T> static int32_t rests(const T &m, Axis i, int, long) { return m._applyOrientationPos(i, m.getPosition(i)); }
    int32_t rest(int i, int preset) const { return rests(*m, (Axis)i, preset, 0); }
    // It has a position still to get to.  (The old code does not say.)
    template <class T> static auto bound(const T &m, int i, int) -> decltype(m._glide[i].stage != 0) { return m._glide[i].stage != 0; }
    template <class T> static bool bound(const T &, int, long) { return false; }
    bool bound(int i) const { return bound(*m, i, 0); }

    void pass() {                        // of loop(), and the interrupts meanwhile
        double dt = loop;
        if (gap > 0 && g_now >= nextGap) { dt = gap; nextGap = g_now + gapEvery; }
        const double end = g_now + dt;
        m->update();
        while (g_now < end - 1e-9) {
            sim_until(std::min(end, g_now + 0.001));
            const auto p = here();
            at_ = (at_ + 1) % 101; past_[at_] = p;
            for (int i = 0; i < 4; i++) {
                lo[i] = std::min(lo[i], p[i] * UNIT[i]); hi[i] = std::max(hi[i], p[i] * UNIT[i]);
                const int32_t d = p[i] - end_[i];
                if (way_[i] == 0)         { if (abs(d) >= 8) { way_[i] = d > 0 ? 1 : -1; end_[i] = p[i]; } }
                else if (d * way_[i] > 0) end_[i] = p[i];
                else if (abs(d) >= 8)     { way_[i] = -way_[i]; end_[i] = p[i]; turned[i]++; }
                if (g_now - since < 0.05) continue;     // from the first 50 ms after the mark on
                const double b = (past_[(at_ + 51) % 101][i] - past_[(at_ + 1) % 101][i]) / 0.05;
                rate[i] = std::max(rate[i], std::fabs(speed(i) - b) / 0.05 * UNIT[i]);
            }
        }
        if (watch) watch();
    }
    void run(double s, const std::function<void()> &each = nullptr, double every = 0.05) {
        double end = g_now + s, next = g_now;
        while (g_now < end - 1e-9) {
            if (each && g_now >= next - 1e-9) { each(); next += every; }
            pass();
        }
    }
    // Until every axis stands still and the state is IDLE: the time since mark(),
    // or -1 if that takes more than s from now.
    double settle(double s) {
        const double end = g_now + s;
        while (g_now < end) { pass(); if (!turning() && m->getState() == STATE_IDLE) return g_now - since; }
        return -1;
    }
    // An axis's preset in steps/s and steps/s2.
    std::array<double, 2> preset(int i, int pt, int sl) const {
        const SpeedPreset &p = i < 2 ? m->_pt_presets[pt] : i == 2 ? m->_sl_presets[sl] : m->_zoom_preset;
        const double steps = i < 3 ? 1 / UNIT[i] : MICROSTEPS_ZOOM * GEAR_RATIO_ZOOM / MOTOR_DEG_PER_STEP_SZ;
        return {p.max_speed * steps, p.acceleration * steps};
    }
    // The commands as the sketch carries them out, positions in units.
    template <class T> static auto again(T *m, const int32_t (&t)[4], int pt, int sl, int) -> decltype(m->retargetTo(t[0], t[1], t[2], t[3], pt, sl)) { m->retargetTo(t[0], t[1], t[2], t[3], pt, sl); }
    template <class T> static void again(T *m, const int32_t (&t)[4], int pt, int sl, long) { m->moveTo(t[0], t[1], t[2], t[3], pt, sl); }
    void recall(double pan, double tilt, double mm, double zoom, int pt, int sl = 0) {       // CMD_GOTO_SLOT
        const int32_t t[4] = {st(0, pan), st(1, tilt), st(2, mm), st(3, zoom)};
        if (!sl) sl = pt;
        mark();
        if (m->getState() == STATE_MOVING_TO_POS) again(m.get(), t, pt, sl, 0);   // the old code had two ways in
        else                                      m->moveTo(t[0], t[1], t[2], t[3], pt, sl);
    }
    void nudge(double pan, double tilt, double mm, double zoom, int pt, int sl = 0) {        // CMD_MOVE_REL
        mark();
        m->moveRel(st(0, pan), st(1, tilt), st(2, mm), st(3, zoom), pt, sl ? sl : pt);
    }
    void rail(double mm, int sl) { mark(); m->moveSliderTo(st(2, mm), sl); }                 // CMD_GOTO_SLOT, the slider alone
    bool slide(double mm, int sl) { mark(); return m->startLookAtMove(st(2, at(2)), st(2, mm), sl, 47); }   // CMD_START_SLIDE, CMD_START_LOOK_AT
    void show(const char *name, double took = 0) const {              // a line of JSON
        printf("{\"name\":\"%s\",\"took\":%.3f,\"state\":%d,\"turning\":%d", name, took, (int)m->getState(), m->movingMask());
        auto list = [](const char *k, const double *v) { printf(",\"%s\":[%.4f,%.4f,%.4f,%.1f]", k, v[0], v[1], v[2], v[3]); };
        double a[4], n[4]; for (int i = 0; i < 4; i++) { a[i] = at(i); n[i] = turned[i]; }
        list("at", a); list("lo", lo); list("hi", hi); list("rate", rate); list("turned", n);
        printf("}\n");
    }
};
'''


def _compile(args) -> None:
    r = subprocess.run([str(a) for a in args], capture_output=True, text=True)
    assert r.returncode == 0, f"{pathlib.Path(str(args[-1])).name} does not compile:\n{r.stderr[:3000]}"


def _all(jobs) -> None:
    with ThreadPoolExecutor(max(2, min(4, os.cpu_count() or 2))) as pool:
        list(pool.map(_compile, jobs))


def _flags(lib: str, d: pathlib.Path, tree: pathlib.Path) -> list:
    core = d.parent / f"core-{lib}"
    inc = [tree, core, SHARED]
    inc += [TS3, REPO / "libraries/TeensyStep/src"] if lib == "ts3" else [REPO / "libraries/TeensyStep4/src"]
    return ["-std=c++17", "-O1", "-w", *(["-DON_TS4"] if lib == "ts4" else []), *(x for i in inc for x in ("-I", i))]


def library(tmp: pathlib.Path, lib: str) -> list:
    """The step library and its simulated hardware, compiled once for this tmp: the object files."""
    core = tmp / f"core-{lib}"
    if not core.exists():
        core.mkdir()
        for file, text in (("Arduino.h", ARDUINO_H), ("TMCStepper.h", TMCSTEPPER_H), ("sim.h", SIM_H), ("rig.h", RIG_H),
                           ("sim.cpp", SIM_CPP), ("timers.cpp", TIMERS_TS3 if lib == "ts3" else TIMERS_TS4)):
            (core / file).write_text(text)
        if lib == "ts3":
            src = sorted((REPO / "libraries/TeensyStep/src/api").glob("*.cpp")) + \
                  sorted((REPO / "libraries/TeensyStep/src/core").glob("*.cpp"))
        else:
            src = [REPO / "libraries/TeensyStep4/src" / f for f in ("stepper.cpp", "stepperbase.cpp", "timers/timerfactory.cpp")]
        src += [core / "sim.cpp", core / "timers.cpp"]
        flags = _flags(lib, tmp / "x", TS3 if lib == "ts3" else TS4)
        _all([CXX, *flags, "-c", f, "-o", core / f"{f.stem}.o"] for f in src)
    return sorted(core.glob("*.o"))


def build(tmp: pathlib.Path, name: str, main: str, *flags, lib: str = "ts3", tree: pathlib.Path = None,
          motion: bool = True) -> pathlib.Path:
    """main (C++ that includes rig.h) with that library's MountMotion.cpp, or the
    one in `tree`: the program.  motion=False: the library alone."""
    tree = tree or (TS3 if lib == "ts3" else TS4)
    objects = library(tmp, lib)
    d = tmp / f"{name}-{lib}"
    d.mkdir()
    (d / "main.cpp").write_text(main)
    base = [CXX, *_flags(lib, d, tree), *flags]
    src = [d / "main.cpp"] + ([tree / "MountMotion.cpp"] if motion else [])
    _all([*base, "-c", f, "-o", d / f"{f.stem}.o"] for f in src)
    _compile([CXX, *(d / f"{f.stem}.o" for f in src), *objects, "-o", d / "run"])
    return d / "run"


def build_both(tmp: pathlib.Path, name: str, main: str, *flags) -> dict:
    """The same main with each of the two libraries: {"ts3": program, "ts4": program}."""
    return {lib: build(tmp, name, main, *flags, lib=lib) for lib in LIBS}


def old_motion(tmp: pathlib.Path) -> pathlib.Path:
    """A directory with the TeensyStep 3 build's motion code as it was before
    2026-12-21, for build(tree=...); None in a copy of the project that has no
    git history that far back."""
    d = tmp / "old-motion"
    if d.exists():
        return d
    files = {}
    for f in ("MountMotion.cpp", "MountMotion.h", "ts4_on_ts3.h"):
        r = subprocess.run(["git", "-C", str(REPO), "show", f"{OLD}:firmware/teensy41_mount_ts3/{f}"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            return None
        files[f] = r.stdout
    d.mkdir()
    for f, text in files.items():
        (d / f).write_text(text)
    return d


def run(exe: pathlib.Path, *args, timeout: float = 600) -> dict:
    """The program's show() lines by name, each a dict.  What it writes to stderr
    is for whoever reads the test, and is printed as it is."""
    r = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True, timeout=timeout)
    if r.stderr:
        print(r.stderr[-6000:], end="")
    assert r.returncode == 0, f"{exe.parent.name}: stopped with {r.returncode}\n{r.stdout[-1000:]}"
    got = {}
    for line in r.stdout.splitlines():
        d = json.loads(line)
        got[d.pop("name")] = d
    return got


def run_all(jobs: list, at_once: int = 6) -> list:
    """run() for each (exe, *args), several at once: the answers in the same order."""
    with ThreadPoolExecutor(at_once) as pool:
        return list(pool.map(lambda j: run(*j), jobs))
