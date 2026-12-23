"""glideTo() and glideStop(): a motor to a position, from whatever it is doing.

Every move to a position and every stop at a preset's rate is one of these
(MountMotion.cpp, _setOff() and _easeToRest()).  On TeensyStep 3, which the mounts
run, ts4_on_ts3.h makes them of the library's own moveAbsAsync() and stopAsync().
TeensyStep4 had nothing of the kind: its move to a position counts itself out in
advance for a motor that stands still.  Our copy got glideISR(), which decides
every step from where the motor is and how fast it goes, by TeensyStep 3's rule.

Here one motor on each real library, its timers on a simulated clock
(mount_motion_rig.py), is sent on random glides out of random rotations, moves,
glides and stops, and each is held against the arithmetic:

  it ends by itself, standing still, exactly on its target;
  it passes the target only as far as it cannot help, and turns once at most;
  it takes the time the speed and the acceleration allow, no more and no less;
  it is never faster than asked, unless it started faster;
  it changes speed no harder than asked, from the moment it is asked;
  glideStop() brings it to rest in v^2 / 2a;
  getSpeed() is the speed the steps come at, with its sign, and 0 at rest;
  a rotation takes a gliding motor over, and a glide a rotating one;
  a rotation told to stop stands still, for whoever asks its speed and for the next
  command.  TeensyStep4 stops it at its next interrupt, and what came before that
  carried on from the speed it had.

On TeensyStep4 the STEP and DIR pins are watched as well: as many pulses each way
as the library counted, and DIR never changing while STEP is high.

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import pathlib
import shutil
import tempfile

from mount_motion_rig import CXX, LIB_NAME, LIBS, build, run_all

if not CXX:
    print("no C++ compiler — skipping the step libraries.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

MAIN = r'''
#include <Arduino.h>
#ifdef ON_TS4
#include <teensystep4.h>
#else
#include "ts4_on_ts3.h"
#endif
#include <random>
bool g_diag[64];
void (*g_pinIsr[64])();
HardwareSerial Serial, Serial3, Serial4, Serial5, Serial8;

static int pins = 0, dirLevel = 0, stepLevel = 0, dirUnderPulse = 0;
static void watch(int pin, int l) {
    if (pin == 2) { if (stepLevel && l != dirLevel) dirUnderPulse++; dirLevel = l; }
    if (pin == 1) { if (l && !stepLevel) pins += dirLevel ? 1 : -1; stepLevel = l; }
}

int main(int argc, char **argv) {
    g_pinHook = watch;
    TS4::begin();
    std::mt19937 rng(atoi(argv[1]));
    const int runs = atoi(argv[2]);
    auto U = [&](double a, double b) { return a + (b - a) * (rng() / 4294967296.0); };
    TS4::Stepper m(1, 2);
    auto wait = [&](double s) { sim_until(g_now + s); m.cleanupTimer(); };
    int bad = 0, fromMoving = 0;
    double past = 0, late = 0, hard = 0, speedOff = 0;
    for (int n = 0; n < runs; n++) {
        // An axis of the mount: its preset's speed, and up to four times that in
        // acceleration.
        const double V = std::exp(U(std::log(300), std::log(34000))), A = V * std::exp(U(std::log(0.7), std::log(4)));
        for (int j = rng() % 4; j > 0; j--) {
            switch (rng() % 10) {
            default: m.setMaxSpeed((int32_t)U(-V, V)); m.setAcceleration((uint32_t)A); m.rotateAsync(); break;
            case 0: case 1: m.glideTo(m.getPosition() + (int32_t)U(-3 * V, 3 * V), U(50, V), A); break;
            case 2: m.glideStop(A); break;
            case 3: m.stopAsync(); break;
            case 4: m.emergencyStop(); break;
            case 5:                                          // a limit find's move, from rest
                m.emergencyStop(); m.setMaxSpeed((int32_t)U(300, V)); m.setAcceleration((uint32_t)A);
                m.setTargetAbs(m.getPosition() + (int32_t)U(-3 * V, 3 * V)); m.moveAsync(); break;
            }
            wait(U(0, 1.5));
        }
        const double u = m.getSpeed();
        fromMoving += std::fabs(u) > 200;
        const int32_t p0 = m.getPosition();
        if (n % 4 == 0) {                                    // to rest
            m.glideStop(A);
            const double t0 = g_now;
            while (m.isMoving && g_now - t0 < 10) wait(0.001);
            // Shorter by the last of it: below their start speed both libraries
            // stop at once.
            const double ran = (m.getPosition() - p0) * (u < 0 ? -1 : 1), should = u * u / (2 * A), cut = std::min(should, 200 * 200 / (2 * A));
            const bool wrong = m.isMoving || m.getSpeed() != 0 || ran > should * 1.03 + 3 + 0.002 * std::fabs(u) || ran < (should - cut) * 0.97 - 3;
            if (wrong && ++bad <= 4) fprintf(stderr, "   stop %d: from %.0f steps/s at %.0f runs on %.0f, not %.0f; moving %d\n", n, u, A, ran, should, (int)(bool)m.isMoving);
            continue;
        }
        const int32_t way = (int32_t)(U(0, 1) < 0.2 ? U(-40, 40) : U(-3 * V, 3 * V)), to = p0 + way;
        const double v = std::max(80.0, U(0.02, 1) * V);     // TeensyStep4 goes no slower than 72 steps/s
        m.glideTo(to, v, A);
        // What it should take: to rest first if it goes the wrong way or cannot
        // stop in time; then up to speed, along, and down again.
        const double t0 = g_now;
        double w = u * (way < 0 ? -1 : 1), room = std::abs(way), T = 0;
        const double cannotHelp = w > 0 ? std::max(0.0, w * w / (2 * A) - room) : 0;
        if (w < 0)                        { T = -w / A; room += w * w / (2 * A); w = 0; }
        else if (w * w / (2 * A) > room)  { T = w / A; room = w * w / (2 * A) - room; w = 0; }
        const double top = std::min(v, std::sqrt(A * room + w * w / 2));
        T += w > v ? (w - v) / A + v / A + std::max(0.0, room - w * w / (2 * A)) / v
                   : (2 * top - w) / A + (room - (top * top - w * w / 2) / A) / std::max(top, 1.0);
        double over = 0, fastest = 0, change = 0, ago[20]; int turns = 0, dir = u < 0 ? -1 : u > 0 ? 1 : 0, k = 0;
        std::fill(ago, ago + 20, u);
        while (m.isMoving && g_now - t0 < 3 * T + 5) {
            wait(0.001);
            const double s = m.getSpeed();
            over = std::max(over, (double)(m.getPosition() - to) * (way < 0 ? -1 : 1) - cannotHelp);
            fastest = std::max(fastest, std::fabs(s));
            const int d = s < 0 ? -1 : s > 0 ? 1 : 0;
            if (d && dir && d != dir) turns++;
            if (d) dir = d;
            // Over 20 ms, and above 1000 steps/s: slower, one step is a jump.
            const double then = ago[k % 20]; ago[k++ % 20] = s;
            if (std::fabs(s) > 1000 && std::fabs(then) > 1000 && s * then > 0) change = std::max(change, std::fabs(s - then) / 0.02);
        }
        const double took = g_now - t0;
        // Sooner by what it need not ramp below its start speed: to a stand, off again, and at the end.
        const bool wrong = m.isMoving || m.getSpeed() != 0 || m.getPosition() != to || over > 3 || turns > 1 || took > T * 1.15 + 0.12 || took < T * 0.95 - 3 * 200 / A - 0.02 ||
                           fastest > std::max(v, std::fabs(u)) * 1.02 || change > A * 1.1;
        past = std::max(past, over); late = std::max(late, took - T); hard = std::max(hard, change / A);
        if (wrong && ++bad <= 4)
            fprintf(stderr, "   glide %d: from %.0f steps/s, %d steps, v %.0f a %.0f: ends %+d off, %.0f past, %d turns, %.3f s (%.3f would do), up to %.0f steps/s, changes at %.0f; moving %d\n",
                    n, u, way, v, A, (int)(m.getPosition() - to), over, turns, took, T, fastest, change, (int)(bool)m.isMoving);
    }

    // The speed it says, against the steps it makes.
    for (int k = 0; k < 40; k++) {
        const double v = U(1000, 30000) * (k & 1 ? -1 : 1);
        m.setMaxSpeed((int32_t)v); m.setAcceleration(100000); m.rotateAsync();
        wait(1.0);
        const int32_t p = m.getPosition(); const double says = m.getSpeed();
        wait(0.1);
        speedOff = std::max(speedOff, std::fabs((m.getPosition() - p) / 0.1 / says - 1));
    }
    // Told to stop, and told something else in the same moment: that starts from
    // a standstill, and 20 ms on it has made the first few steps.
    int says = 0; double leapt = 0;
    for (int k = 0; k < 40; k++) {
        const int way = k & 1 ? -1 : 1, on = k & 2 ? 1 : -1;
        m.setMaxSpeed((int32_t)(way * U(3000, 20000))); m.setAcceleration(50000); m.rotateAsync(); wait(0.7);
        m.stopAsync(); says += m.getSpeed() != 0;
        const int32_t p = m.getPosition();
        if (k & 4) m.glideTo(p + on * way * 5000, 10000, 2000);
        else { m.setMaxSpeed(on * way * 10000); m.setAcceleration(2000); m.rotateAsync(); }
        wait(0.02);
        leapt = std::max(leapt, std::fabs((double)(m.getPosition() - p)));
        m.emergencyStop();
    }
    const int zero = m.getSpeed() == 0 && !m.isMoving;
    m.glideStop(1000); wait(0.1);                            // nothing to stop
    const int still = !m.isMoving;

    // A stick on a motor that is on its way, and a recall on one under a stick.
    m.glideTo(m.getPosition() + 100000, 5000, 20000); wait(1.0);
    m.setMaxSpeed(-3000); m.setAcceleration(20000); m.rotateAsync(); wait(1.0);
    const double stick = m.getSpeed();
    m.overrideSpeed(0.5f); wait(0.5);
    const double half = m.getSpeed();
    const int32_t to = m.getPosition() - 9000;
    m.glideTo(to, 4000, 8000); wait(6);
    const int there = m.getPosition() == to && !m.isMoving;
    printf("{\"name\":\"glide\",\"runs\":%d,\"bad\":%d,\"moving\":%d,\"past\":%.1f,\"late\":%.3f,\"hard\":%.2f,\"speedOff\":%.4f,\"zero\":%d,\"still\":%d,\"says\":%d,\"leapt\":%.0f,"
           "\"stick\":%.0f,\"half\":%.0f,\"there\":%d,\"count\":%d,\"pins\":%d,\"dirUnderPulse\":%d}\n",
           runs, bad, fromMoving, past, late, hard, speedOff, zero, still, says, leapt, stick, half, there, (int)m.getPosition(), pins, dirUnderPulse);
}
'''

RUNS, SEEDS = 1500, (1, 2)

TMP = pathlib.Path(tempfile.mkdtemp(prefix="glide-"))
try:
    exe = {lib: build(TMP, "glide", MAIN, lib=lib, motion=False) for lib in LIBS}
    answers = iter(run_all([(exe[lib], seed, RUNS) for lib in LIBS for seed in SEEDS]))
    for lib in LIBS:
        print(f"{LIB_NAME[lib]}:")
        for seed in SEEDS:
            a = next(answers)["glide"]
            assert a["moving"] > RUNS / 3, f"too few of these start from a moving motor: {a}"
            assert a["bad"] == 0, f"{a['bad']} of {a['runs']} glides and stops go wrong, the first of them above (seed {seed})"
            assert a["speedOff"] < 0.02, f"getSpeed() is {a['speedOff']:.1%} off the steps the motor makes"
            assert a["zero"] and a["still"], f"a motor at rest has a speed, or glideStop() starts it: {a}"
            assert a["says"] == 0, f"told to stop, a rotation still says that it goes, {a['says']} times of 40"
            assert a["leapt"] < 12, f"told to stop and then to go, a motor carries on from the speed it had: {a['leapt']:.0f} steps in 20 ms"
            assert abs(a["stick"] + 3000) < 60 and abs(a["half"] + 1500) < 30, \
                f"a rotation does not take over a motor on its way to a position: {a}"
            assert a["there"], f"a glide does not take over a rotating motor: {a}"
            if lib == "ts4":
                assert a["pins"] == a["count"], f"counted {a['count']} steps, and made {a['pins']} (seed {seed})"
                assert a["dirUnderPulse"] == 0, f"DIR changed under a pulse {a['dirUnderPulse']} times"
        print(f"   {len(SEEDS) * RUNS} glides and stops, from rest and from any speed: on the step,\n"
              "   in time, no faster, no harder, round once at most       OK")
        print("   getSpeed(); a rotation takes over a glide, and back;\n"
              "   a rotation told to stop stands                           OK")
        if lib == "ts4":
            print("   the pins made every step that was counted                OK")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\nALL CHECKS PASSED")
