#pragma once

#include "stepperbase.h"

namespace TS4
{
    class Stepper : public StepperBase
    {
     public:
        Stepper(int stepPin, int dirPin)
            : StepperBase(stepPin, dirPin)
        {}

        int32_t getPosition() const { return pos; }
        void setPosition(int32_t p) { pos = p; }

        Stepper& setMaxSpeed(int32_t speed);          // steps/s
                                                       // StepperBase& setVStart(int32_t vIn);              // steps/s
                                                       // StepperBase& setVStop(int32_t vIn);               // steps/s
        Stepper& setAcceleration(uint32_t _a);         // steps/s^2
                                                       //
        void setTargetAbs(int32_t pos) { target = pos; }; // Set target position absolute
                                                       // void setTargetRel(int32_t delta);                 // Set target position relative to current position

        void moveAsync();
        void moveAbsAsync(int32_t target, uint32_t v = 0);
        void moveAbs(int32_t target, uint32_t v = 0);

        void moveRelAsync(int32_t delta, uint32_t v = 0);
        void moveRel(int32_t delta, uint32_t v = 0);

        void rotateAsync(int32_t v = 0);
        void stopAsync();
        void stop();

        // From whatever speed the motor has: to `target`, no faster than v
        // (steps/s), changing speed at a (steps/s²), and stand still exactly
        // there; or just come to rest at a.  Not limited by setMaxSpeed() and
        // setAcceleration().
        void glideTo(int32_t target, float v, float a) { startGlide(target, v, a, false); }
        void glideStop(float a) { startGlide(0, 1.0f, a, true); }

        // The speed now, steps/s, signed; 0 when the motor stands still.
        float getSpeed() const { return currentSpeed(); }

        // Up to this speed a glide starts and stops without a ramp, steps/s.
        static constexpr float startSpeed() { return V_START; }


        int32_t vMax = vMaxDefault;
        uint32_t acc  = aDefault;
        uint32_t avMax;
       // uint32_t s_t  = 0;
     protected:

        static constexpr int32_t vMaxMax       = 100'000; // largest speed possible (steps/s)
        static constexpr uint32_t aMax          = 999'999; // speed up to 500kHz within 1 s (steps/s^2)
        static constexpr uint32_t vMaxDefault   = 1'000;   // should work with every motor (1 rev/sec in 1/4-step mode)
        static constexpr uint32_t vStartDefault = 100;     // start speed
        static constexpr uint32_t vStopDefault  = 100;     // stop speed
        static constexpr uint32_t aDefault      = 1'000;   // reasonably low (~1s for reaching the default speed)

        friend class StepperGroup;
        // compare functions
        //     static bool cmpDelta(const StepperBase* a, const StepperBase* b) { return a->A > b->A; }
        //     static bool cmpAcc(const StepperBase* a, const StepperBase* b) { return a->a < b->a; }
        //     static bool cmpVmin(const StepperBase* a, const StepperBase* b) { return std::abs(a->vMax) < std::abs(b->vMax); }
        //    static bool cmpVmax(const StepperBase* a, const StepperBase* b) { return std::abs(a->vMax) > std::abs(b->vMax); }
    };
}