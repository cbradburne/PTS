/*
 * sg_readout.h — what one run at an end stop saw of StallGuard.
 *
 * Tuning a stall threshold is choosing a trip point between two readings: the
 * lowest SG_RESULT while the axis moves freely (trip above that and it stops
 * early) and the reading when it pushes against its end (trip below that and
 * it runs on).  The driver works out a new SG_RESULT at every full step.  The
 * Teensy reads as many as it can while a run lasts, one place for each full
 * step, and keeps the newest SG_READOUT_RING of them as they came.
 *
 * The lowest and the mean are of the part where the axis moved freely, and
 * pushing against the stop is not that.  Two rules, for a stall can come long
 * after the stop:
 *
 *   the stop has been touched before, and the way is clear up to a few full
 *   steps short of there (the load climbs as the ring meets its stop);
 *
 *   it has not, and all but the last 256 full steps count, 8192 microsteps: a
 *   stop is never taken to be noticed later than that.  Of a run that met no
 *   stall nothing does.  Nobody knows how much of it was pushing.
 *
 * It used to be all but the last 150 ms, and a stall noticed half a second late
 * put a reading from the stop itself into "lowest while moving": 84 on a slider
 * that never read under 136 on its way (the bench mount, 2026-12-22), as if the
 * threshold had no headroom.
 *
 * No Arduino here, so tools/test_limit_find_readings.py compiles and runs it.
 */
#pragma once
#include <stdint.h>

#define SG_READOUT_NONE   0xFFFF   // no reading (SG_RESULT is 10 bits, so never real)
#define SG_READOUT_STEP   32       // microsteps in a full step
#define SG_READOUT_RING   256      // full steps kept as they came
#define SG_READOUT_NEAR   8        // full steps short of a known stop that count for nothing
#define SG_READOUT_NOT_KNOWN 0xFFFFFFFFu
#define SG_READOUT_GAP    0xFF     // in the ring: no reading for this full step

struct SgReadout {
    uint8_t  ring[SG_READOUT_RING];     // halved: the chip's lowest bit is always 0
    uint32_t n;                         // full steps so far
    uint32_t from;                      // the first of them at speed
    uint32_t clear;                     // so many are clear of the stop, if that is known
    uint16_t lowest;                    // of those at speed, and clear, that have left the ring
    uint32_t sum, counted;
    uint16_t last;
};

// A run begins.  `to_stop`: the full steps from here to where the stop was the last
// time, or SG_READOUT_NOT_KNOWN.
static inline void sg_readout_reset(SgReadout *r, uint32_t to_stop) {
    r->n = r->from = 0;
    r->clear = to_stop == SG_READOUT_NOT_KNOWN ? to_stop
             : to_stop > SG_READOUT_NEAR ? to_stop - SG_READOUT_NEAR : 0;
    r->lowest = r->last = SG_READOUT_NONE;
    r->sum = r->counted = 0;
}

static inline void sg_readout_push(SgReadout *r, uint8_t half) {
    uint8_t *slot = &r->ring[r->n % SG_READOUT_RING];
    const uint32_t oldest = r->n - SG_READOUT_RING;      // it leaves the ring
    if (r->n >= SG_READOUT_RING && oldest >= r->from && oldest < r->clear && *slot != SG_READOUT_GAP) {
        const uint16_t old = (uint16_t)(*slot * 2);
        if (old < r->lowest) r->lowest = old;
        r->sum += old;
        r->counted++;
    }
    *slot = half;
    r->n++;
}

// The reading for one full step of the run, counted from 0.  Steps nobody asked
// about in time are left as gaps.  Before the axis is up to speed a reading means
// little: those are kept in the ring, to be looked at, and count for nothing.
static inline void sg_readout_add(SgReadout *r, uint32_t step, uint16_t sg, bool at_speed) {
    if (step < r->n) return;
    while (r->n < step) sg_readout_push(r, SG_READOUT_GAP);
    if (!at_speed) r->from = r->n + 1;
    sg_readout_push(r, (uint8_t)(sg / 2 >= SG_READOUT_GAP ? SG_READOUT_GAP - 1 : sg / 2));
    r->last = sg;
}

// While it moved freely: the lowest reading and the mean, SG_READOUT_NONE if there is
// none that is sure to be of that.  `stalled`: the run ended in a stall.
static inline void sg_readout_free(const SgReadout *r, bool stalled, uint16_t *lowest, uint16_t *mean) {
    uint16_t low = r->lowest;
    uint32_t sum = r->sum, n = r->counted;
    if (r->clear == SG_READOUT_NOT_KNOWN) {
        if (!stalled) { low = SG_READOUT_NONE; n = 0; }
    } else {
        const uint32_t oldest = r->n > SG_READOUT_RING ? r->n - SG_READOUT_RING : 0;
        for (uint32_t i = r->from > oldest ? r->from : oldest; i < r->clear && i < r->n; i++) {
            const uint8_t half = r->ring[i % SG_READOUT_RING];
            if (half == SG_READOUT_GAP) continue;
            if (half * 2 < low) low = (uint16_t)(half * 2);
            sum += (uint32_t)half * 2;
            n++;
        }
    }
    *lowest = low;
    *mean   = n ? (uint16_t)(sum / n) : SG_READOUT_NONE;
}

// The newest full steps as they are in the ring, oldest first: up to `most`.
static inline uint8_t sg_readout_tail(const SgReadout *r, uint8_t *out, uint8_t most) {
    uint32_t n = r->n < SG_READOUT_RING ? r->n : SG_READOUT_RING;
    if (n > most) n = most;
    for (uint32_t i = 0; i < n; i++) out[i] = r->ring[(r->n - n + i) % SG_READOUT_RING];
    return (uint8_t)n;
}
