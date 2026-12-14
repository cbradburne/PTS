// clock_window.h — "for the next N ms", in a form that survives the clock wrapping.
//
// millis() is 32 bits and wraps to zero every 2^32 ms: 49 days 17 h 2 min.  A
// window kept as an absolute deadline, `until = now + len` tested with
// `now < until`, goes wrong on both sides of the wrap:
//   - opened just before it, `now + len` itself wraps to a small number and the
//     window shuts at once;
//   - opened any time before it and still unexpired after it, the clock comes
//     back far below the deadline, and the window stays open until the clock
//     climbs back up to it: up to 49.7 days.
//
// The Foyer satellite found the second.  Its reconnect waited on
// `now < _uplink_next_try_ms`, a deadline left by a failed connect in the hub
// outage of 2026-12-04, when its clock read about 3.80 billion ms.  The clock
// wrapped on 12-10.  The hub's weekly restart at 14:55:51 on 12-11 dropped the
// link, and the satellite never tried again: on, wired, still beaconing, and
// cut off for good, its one mount (cam5) out of control for 57 minutes until a
// scan happened to rank the hub above it.  Left alone it would have retried in
// late January.
//
// So a window is a start and a length, tested by age.  `now - from` is right
// across the wrap because it is unsigned, and clock_age_ms() reads a start a
// moment AHEAD of the clock (another task's stamp) as just now, not 49 days
// old.  A window found over is shut there and then, so it cannot come back
// open when its age, too, wraps round 49.7 days later.
//
// Pure C++, no Arduino: tools/test_clock_window.py compiles it here.
#pragma once
#include <stdint.h>
#include "clock_age.h"

struct ClockWindow {
    uint32_t from = 0;    // when it opened
    uint32_t len  = 0;    // how long it stays open, ms; 0 = shut

    void open(uint32_t now, uint32_t ms) { from = now; len = ms; }
    void shut() { len = 0; }

    // Open at `now`?  The first look after it runs out shuts it for good.
    bool is_open(uint32_t now) {
        if (len == 0) return false;
        if (clock_age_ms(now, from) < len) return true;
        len = 0;
        return false;
    }
};
