// link_retry.h — when a dropped TCP link may be tried again.
//
// The satellite's two links to the hub, the relay link and the standby
// web-app connection, wait between failed connects: 1 s, then 2, 4, 8 and 16 s,
// staying at 16 s, and back to 1 s once one connects.
//
// The wait used to be a deadline, `next_try = now + backoff` tested with
// `now < next_try`, and a connect never cleared it.  The last failure's
// deadline lay there for as long as the link stayed up, and once the 49.7-day
// clock wrapped it was weeks ahead: the Foyer satellite never retried after the
// hub restarted (see clock_window.h).  Now the wait is a ClockWindow opened at
// the failure, and a connect shuts it, so nothing from an old failure is left
// to meet the wrap.
//
// Pure C++, no Arduino: tools/test_clock_window.py compiles it here.
#pragma once
#include <stdint.h>
#include "clock_window.h"

#define LINK_RETRY_FIRST_MS   1000UL
#define LINK_RETRY_DOUBLE_MS 15000UL   // the wait doubles while under this: 1, 2, 4, 8, 16 s

struct LinkRetry {
    ClockWindow hold;                          // no attempt while it is open
    uint32_t    next_wait = LINK_RETRY_FIRST_MS;

    bool may_try(uint32_t now) { return !hold.is_open(now); }

    // A connect failed at `now`.  Returns how long until the next attempt.
    uint32_t failed(uint32_t now) {
        uint32_t wait = next_wait;
        hold.open(now, wait);
        if (next_wait < LINK_RETRY_DOUBLE_MS) next_wait *= 2;
        return wait;
    }

    // Connected: nothing to wait for, and the next failure starts again at 1 s.
    void connected() { hold.shut(); next_wait = LINK_RETRY_FIRST_MS; }
};
