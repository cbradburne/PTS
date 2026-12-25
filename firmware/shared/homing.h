// homing.h — which axes of a mount are homed, for the hub display's buttons that do it.
//
// A mount says neither "homed" nor "not homed".  pc_app/comms/homing.py tells what does say
// it, and works it out in the same way; so does web_app.h.  The same news in the same order
// has to give all of them the same answer: tools/test_display_home_buttons.py compiles this
// and compares.
//
// Pure C++, no Arduino.
#pragma once
#include <stdint.h>
#include "clock_age.h"
#include "protocol.h"

enum Homed : uint8_t {
    HOMED_NOT     = 0,      // not since the mount was switched on, or not known
    HOMED_RUNNING = 1,      // or waiting for the other axis
    HOMED_YES     = 2,
    HOMED_FAILED  = 3,
};

#define HOMING_STARTS_MS  6000UL    // asked for, and not begun by then: it got lost
#define HOMING_ENDS_MS    1500UL    // not at it any more for so long, without a word: broken off

// One mount's.  A new one knows nothing: that is how a mount that has gone is forgotten.
class Homing {
public:
    Homed of(uint8_t axis) const {
        const One *o = one(axis);
        if (!o)        return HOMED_NOT;
        if (o->asked)  return HOMED_RUNNING;
        if (o->failed) return HOMED_FAILED;
        return (o->known && o->inside) || (o->heard && !(o->known && o->tells)) ? HOMED_YES : HOMED_NOT;
    }

    void asked(uint8_t axis, uint32_t now) {
        One *o = one(axis);
        if (!o) return;
        o->failed = false;
        if (o->asked) return;
        o->asked = true;
        o->begun = false;
        o->since = now;
    }

    // What the mount says its limits are.  `ended`: at the end of a find, or of a homing
    // that came to nothing.
    void limits(uint8_t axis, int32_t low, int32_t high, bool ended) {
        One *o = one(axis);
        if (!o) return;
        o->known = low || high;
        if (o->known) {
            o->inside = low > 0 || high < 0;
            if (o->inside) o->tells = true;
            o->failed = false;
        } else if (ended) {
            o->failed = true;
            o->heard  = false;
        }
        if (ended) o->asked = false;
    }

    // HOME_COMPLETE.  It comes behind one that failed, too.
    void complete(uint8_t axis) {
        One *o = one(axis);
        if (!o) return;
        o->asked = false;
        if (o->failed) return;
        o->heard = true;
        o->known = false;                   // they have moved: until it says where to
    }

    // The mount's state says that it is finding a stop, of whichever axis.
    void at_it(uint32_t now) {
        _at_it = now;
        for (One &o : _axis) o.begun = true;
    }

    // One that an E-STOP broke off, and one that never began, end without a word.  True if
    // there was one: the mount's limits say where that leaves it.
    bool over(uint32_t now) {
        bool any = false;
        for (One &o : _axis) {
            if (!o.asked || !(o.begun ? clock_silent(now, _at_it, HOMING_ENDS_MS)
                                      : clock_silent(now, o.since, HOMING_STARTS_MS))) continue;
            o.asked = false;
            any = true;
        }
        return any;
    }

private:
    struct One {
        bool     asked  = false;    // it goes on
        bool     begun  = false;    // and since it was asked for, the mount has been at it
        bool     known  = false;    // its limits
        bool     inside = false;    // both of them inside the stops
        bool     tells  = false;    // limits of the kind that say it
        bool     heard  = false;    // HOME_COMPLETE
        bool     failed = false;
        uint32_t since  = 0;
    };
    One      _axis[2];
    uint32_t _at_it = 0;

    const One *one(uint8_t axis) const {
        return axis == AXIS_SLIDER ? &_axis[0] : axis == AXIS_ZOOM ? &_axis[1] : nullptr;
    }
    One *one(uint8_t axis) { return const_cast<One *>(static_cast<const Homing *>(this)->one(axis)); }
};
