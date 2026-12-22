#pragma once

#include "Arduino.h"
#pragma push_macro("abs")
#undef abs

#include "timers/interfaces.h"
#include "timers/timerfactory.h"
#include <algorithm>
#include <cstdint>
#include <string>

namespace TS4
{
    class StepperBase
    {
     public:
        std::string name;
        bool isMoving = false;
        void emergencyStop();
        void overrideSpeed(float factor);
        void cleanupTimer();

     protected:
        StepperBase(const int stepPin, const int dirPin);

        void startMoveTo(int32_t s_tgt, int32_t v_e, uint32_t v_max, uint32_t a);
        void startRotate(int32_t v_max, uint32_t a);
        void startStopping(int32_t va_end, uint32_t a);
        void startGlide(int32_t to, float v_max, float a, bool stop);
        float currentSpeed() const;

        // The interrupt routine that is making the steps.
        enum class by_t : uint8_t {
            stepISR,
            rotISR,
            glideISR,
        } by = by_t::stepISR;
        void takeOver(by_t routine);
        // A rotation told to stop: rotISR() ends it at its next interrupt, without
        // a step.  Until then it counts as standing still, for whoever asks how
        // fast it goes and for whoever sets it going again.
        bool stopped() const { return by == by_t::rotISR && v_tgt == 0; }

        // startMoveTo() and startRotate() start a standing motor at this speed;
        // so does a glide, which also stands still and turns round from it.
        static constexpr int32_t V_START = 200;
        static constexpr int64_t V_START_SQR = (int64_t)V_START * V_START;

        int32_t glide_tgt;      // where a glide goes ...
        int64_t glide_max_sqr;  // ... and its speed, squared
        bool    glide_stop;     // no target: come to rest


        inline void setDir(int d);
        int32_t dir;
        int32_t vDir;

        volatile int32_t pos = 0;
        volatile int32_t target;

        int32_t s_tgt;
        int32_t v_tgt, v_tgt_orig;
        int64_t v_tgt_sqr;

        int32_t twoA;
        int32_t decStart, accEnd;

        volatile int32_t s;
        volatile int32_t v;
        volatile int64_t v_sqr;

        inline void doStep();

        const int stepPin, dirPin;

        ITimer* stpTimer;
        inline void stepISR();
        inline void rotISR();
        inline void glideISR();
        inline void resetISR();

        enum class mode_t {
            target,
            rotate,
            stopping,
            glide,
        } mode = mode_t::target;

        // Bresenham:
        StepperBase* next = nullptr; // linked list of steppers, maintained from outside
        int32_t A, B;                // Bresenham parameters (https://en.wikipedia.org/wiki/Bresenham)

        friend class StepperGroupBase;

        volatile bool timerPendingReturn = false;
    };

    //========================================================================================================
    // Inline implementation
    //========================================================================================================

    void StepperBase::doStep()
    {
        digitalWriteFast(stepPin, HIGH);
        s += 1;
        pos += dir;

        StepperBase* stepper = next;
        while (stepper != nullptr) // move slave motors if required
        {
            if (stepper->B >= 0)
            {
                digitalWriteFast(stepper->stepPin, HIGH);
                stepper->pos += stepper->dir;
                stepper->B -= this->A;
            }
            stepper->B += stepper->A;
            stepper = stepper->next;
        }
    }

    void StepperBase::stepISR()
    {
        if (mode == mode_t::stopping){
            mode = mode_t::target;
            if (s < accEnd)                                     // still accelerating
            {
                accEnd = decStart = 0;                          // start deceleration
                s_tgt             = 2 * s;                      // we need the same way to decelerate as we traveled so far
            } else if (s < decStart)                            // constant speed phase
            {
                decStart = 0;                                   // start deceleration
                s_tgt    = s + accEnd;                          // normal deceleration distance  ds = distance to end
            }
        }

        if (s < accEnd) // accelerating
        {
            v = signum(v_sqr) * sqrtf(std::abs(v_sqr));
            v_sqr += twoA;
            stpTimer->updateFrequency(std::abs(v));
            doStep();
        } else if (s < decStart) // constant speed
        {
            v = std::min(sqrtf(v_sqr), sqrtf(v_tgt_sqr));
            stpTimer->updateFrequency(v);
            doStep();
        } else if (s < s_tgt) // decelerating
        {
            v_sqr -= twoA;
            v = signum(v_sqr) * sqrtf(std::abs(v_sqr));
            stpTimer->updateFrequency(std::abs(v));
            doStep();
        } else // target reached
        {
            if (stpTimer != nullptr) {
                stpTimer->stop();
            }
            
            // DO NOT call returnTimer or set stpTimer = nullptr here!
            isMoving = false;
            timerPendingReturn = true; // Mark for cleanup in the main loop

            auto *cur = this;
            while (cur != nullptr) 
            {
                auto *tmp = cur->next;
                cur->next = nullptr;
                cur = tmp;
            }
        }
        //    isMoving = false;
        //}
    }

    // DIR-to-STEP setup time, microseconds.
    //
    // Was 5.  A TMC2209 needs about 20 ns, so this is 250x the requirement —
    // and it is spent inside the step ISR with all interrupts blocked.  See
    // STEP_PULSE_US in stepperbase.cpp: at the top step rate the ISR's whole
    // budget between one pulse falling and the next rising is 8.89 µs, and a
    // 5 µs busy-wait is 56% of it in one go.
    //
    // 1 µs is still 50x what the driver asks for and costs 11% instead.
    static constexpr unsigned DIR_SETTLE_US = 1;

    void StepperBase::rotISR() {
        if (v_tgt == 0) {
            // Full cleanup inline.  returnTimer() only sets isFree=true —
            // safe to call from an ISR on single-core ARM.  Doing it here
            // avoids the timerPendingReturn deferred path which introduced
            // mode/isMoving state-machine edge cases that prevented restart.
            v_sqr = 0;
            if (stpTimer != nullptr) {
                stpTimer->stop();
                TimerFactory::returnTimer(stpTimer);
                stpTimer = nullptr;
            }
            isMoving = false;
            timerPendingReturn = false;
            return;
        }
        mode = mode_t::rotate;
        int32_t v_abs;

        // Use explicit int64_t comparison — std::abs has no guaranteed int64_t
        // overload in the included headers, so it silently truncates to int32_t,
        // overflowing during direction reversals (v_sqr≈-200M, v_tgt_sqr≈4B).
        int64_t _diff = v_sqr - v_tgt_sqr;
        const bool there = _diff <= (int64_t)twoA && _diff >= -(int64_t)twoA;
        if (!there || v_sqr != v_tgt_sqr) // target speed not yet reached
        {
            // The last change is what is left of one.  It was not made at all: a
            // motor asked to go slowly the other way was still going the way it
            // came when it got that near, and went on so for as long as it was
            // asked, at up to 250 steps/s under a stick.
            v_sqr = there ? v_tgt_sqr : v_sqr + vDir * twoA;

            // Only update DIR pin (and wait for it to settle) when direction
            // actually changes.  Calling delayMicroseconds(5) on every step
            // blocks all ISRs for 5 µs each time — with 4 motors at full speed
            // that consumes ~50% of CPU time in busy-wait and causes step-pulse
            // jitter on every axis.
            // A reversal can pass through 0 exactly.  That step has no sign of
            // its own; it was made without being counted (pos += 0).
            int32_t new_dir = v_sqr == 0 ? vDir : signum(v_sqr);
            if (new_dir != dir) {
                dir = new_dir;
                digitalWriteFast(dirPin, dir > 0 ? HIGH : LOW);
                delayMicroseconds(DIR_SETTLE_US);
            }

            v_abs = sqrtf(std::abs(v_sqr));
            stpTimer->updateFrequency(v_abs);
            doStep();
        } else
        {
            // At target speed — direction is stable, no DIR write or delay needed.
            if (v_tgt != 0)
            {
                v_abs = sqrtf(std::abs(v_sqr));
                stpTimer->updateFrequency(v_abs);
                doStep();
            } else
            {
                stpTimer->stop();
                // DO NOT set stpTimer = nullptr here!
                // DO NOT call returnTimer here!
                isMoving = false; 
                timerPendingReturn = true; // Mark it for cleanup in the main loop
            }

            /*
            {
                //SerialUSB.printf("rotISR %s stopped\n", name.c_str());
                stpTimer->stop();
                TimerFactory::returnTimer(stpTimer);
                stpTimer = nullptr;
                v_sqr = 0;

                auto *cur = this;
                while (cur != nullptr) // hack, remove slave motors
                {
                    auto *tmp = cur->next;
                    cur->next = nullptr;
                    cur = tmp;
                }
                isMoving = false;
            }
            */
        }

        // {
        //     //      Serial.println("rot0");
        //     int32_t v_abs;
        //     if (vDir * (v_tgt_sqr - v_sqr) > twoA)
        //     {
        //         v_sqr += vDir * twoA;

        //         digitalWriteFast(dirPin, signum(v_sqr) > 0 ? HIGH : LOW);
        //         delayMicroseconds(DIR_SETTLE_US);

        //         v_abs = sqrtf(std::abs(v_sqr));
        //         stpTimer->updateFrequency(v_abs);
        //         doStep();
        //     } else
        //     {
        //         //      Serial.println("rot2");
        //         v_abs = sqrtf(std::abs(v_tgt_sqr));
        //         v = signum(v_tgt_sqr) * v_abs;

        //         if (mode != mode_t::stopping)
        //         {
        //             stpTimer->updateFrequency(v_abs);
        //             doStep();
        //         } else
        //         {
        //             stpTimer->stop();
        //             TimerFactory::returnTimer(stpTimer);
        //             stpTimer = nullptr;
        //             isMoving = false;
        //             v = 0;
        //             v_sqr = 0;
        //             //       Serial.println("stopped");
        //         }
        //     }

        //     pos += signum(v);
    }

    // One step of a glide: a move to a position from whatever speed the motor has.
    //
    // stepISR() counts a move out in advance, for a motor that stands still at
    // the start of it.  This decides every step again from where the motor is and
    // how fast it goes, as TeensyStep 3 does (libraries/TeensyStep, core/Axis.cpp),
    // whose rule this is: as fast as the speed and the acceleration allow, but
    // never faster than the steps that are left can still take off.  A motor going
    // the wrong way, or too fast to stop in time, brakes, turns and comes back.
    void StepperBase::glideISR()
    {
        int64_t w; // the speed, squared
        for (;;)
        {
            int32_t d     = signum(v_sqr); // the way it goes; 0: it stands still
            w             = d * v_sqr;
            int32_t to_go = glide_stop ? 0 : glide_tgt - pos;
            if (d == 0)
            {
                if (to_go == 0) // there: done.  Cleanup as in rotISR().
                {
                    if (stpTimer != nullptr) {
                        stpTimer->stop();
                        TimerFactory::returnTimer(stpTimer);
                        stpTimer = nullptr;
                    }
                    isMoving           = false;
                    timerPendingReturn = false;
                    return;
                }
                d = signum(to_go);
            }

            int64_t rho = (int64_t)d * to_go; // steps to it, going this way
            if (rho >= 1 && w - rho * twoA <= V_START_SQR)
            {
                if (w > glide_max_sqr) // faster than wanted
                {
                    w = w <= V_START_SQR ? glide_max_sqr : std::max(w - twoA, glide_max_sqr);
                } else
                {
                    w = std::min(std::max(w, V_START_SQR) + twoA, glide_max_sqr);
                }
                w     = std::min(w, V_START_SQR + (rho - 1) * twoA);
                v_sqr = rho == 1 ? 0 : d * w; // this step arrives: it stands still after it
            } else
            {
                if (w <= V_START_SQR || 2 * w <= twoA) // slow enough to stand still here
                {
                    v_sqr = 0;
                    continue; // and, unless this is where it was going, to set off again
                }
                w     = std::max(w - twoA, V_START_SQR);
                v_sqr = d * w;
            }

            if (d != dir)
            {
                dir = d;
                digitalWriteFast(dirPin, dir > 0 ? HIGH : LOW);
                delayMicroseconds(DIR_SETTLE_US);
            }
            break;
        }
        stpTimer->updateFrequency(sqrtf(w));
        doStep();
    }

    void StepperBase::resetISR()
    {
        // Serial.println("r");
        // Serial.flush();
        StepperBase* stepper = this;
        while (stepper != nullptr)
        {
            digitalWriteFast(stepper->stepPin, LOW);
            stepper = stepper->next;
        }
    }
}
#pragma pop_macro("abs")
