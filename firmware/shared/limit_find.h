/*
 * limit_find.h — how long an axis's travel is, from end stops that are noticed late.
 *
 * An axis runs into its end stop and the motor driver calls a stall.  Until it
 * does, the motor gets nowhere and the step count runs on: four full steps at a
 * time, LF_LOT microsteps, are lost.  So the count from one stop to the other is
 * the travel PLUS however late the second stop was noticed, and that is not the
 * same twice.  On the bench mount on 2026-12-22 one zoom find came out 635 steps
 * longer than another at the same setting, and a slider find 12.9 mm too long:
 * more than the 11.9 mm its limits were held back by, so once the slider had been
 * homed a run to that end drove into the stop.
 *
 * Touching the same stop again does not tell how late the first time was.  The
 * steps are lost by then, and the count with them.  It tells how late THIS touch
 * was.  So:
 *
 *   every stop is touched until two touches agree.  Run at again, a stiff spot
 *   or a disturbance is passed, and an end stop is not.  And it shows how late
 *   this driver notices, at this setting;
 *
 *   the travel is measured on several crossings, there and back.  Each comes out
 *   too long by how late it was noticed and none too short, so the shortest is
 *   the nearest to it;
 *
 *   once a touch has been late, or the crossings differ, the most of either is
 *   taken off as well, for every arrival may have been as late as that.  It costs
 *   travel and never adds any.
 *
 * Every place in here is in steps from the home stop, counted towards the far one:
 * MountMotion turns the zoom's round if it is inverted.
 *
 * No Arduino here: tools/test_limit_find_plan.py runs it against thousands of
 * motors and drivers, good and bad.
 */
#pragma once
#include <stdint.h>

#define LF_LOT             128            // what a motor loses at a time: four full steps of 32 microsteps
#define LF_AGREE           320            // touches this close are of the same place: noticed within
                                          // two lots, and a half for where the motor came to rest
#define LF_PROMPT          192            // and this close, at the first: one lot and a half
#define LF_CROSSINGS_MAX   4
#define LF_TOUCHES_MAX     4              // of one stop, if they keep coming late
#define LF_STRAYS_MAX      6              // stalls on the way to one stop, before it gives up

// What a run at a stop turned out to be.  On the wire, in CMD_FIND_RUN.
typedef enum : uint8_t {
    LF_RUN_ARRIVED = 1,     // the first time this stop is noticed
    LF_RUN_AGREES  = 2,     // where it was the last time
    LF_RUN_LATE    = 3,     // past that, and no further than a late driver goes
    LF_RUN_PASSED  = 4,     // so far past that the last one was no stop
    LF_RUN_SHORT   = 5,     // before it: a stall on the way
} LfRun;

typedef enum : uint8_t {
    LF_AGAIN,               // run at the same stop again
    LF_CROSS,               // off to the other one
    LF_DONE,                // at the home stop, all measured: lf_travel()
    LF_LOST,                // it keeps stalling where no stop is
} LfNext;

struct LimitPlan {
    // Given
    bool    homing;                     // only the home stop is wanted
    uint8_t crossings;                  // enough of them while every stall came at the first slip
    int32_t late_max;                   // further past a stop than this, and that was not it
    bool    doubt;                      // a stall or more went by a pulse that may have been none

    // Where it is
    bool    far_end;                    // the stop it is at, or on its way to
    uint8_t crossing;                   // crossings begun
    uint8_t touches;                    // of this stop; 0 on the way to it
    uint8_t agreed;                     // how many of them agreed with the one before
    uint8_t strays;                     // stalls on this visit that were not the stop
    int32_t arrived;                    // the count when this stop was first noticed
    int32_t stands;                     // the count at this stop after its last touch,
    int32_t from;                       //   and at the stop before

    // What it has seen
    uint8_t runs;
    uint8_t n_late, n_passed, n_short;
    int32_t latest;                     // the latest touch, 0 while none was late
    int32_t slack;                      // the most that touches which agree were apart
    uint8_t late_on;                    // the crossing whose arrival the first late touch was to confirm
    int32_t travel[LF_CROSSINGS_MAX];   // what each finished crossing came to
};
#define LF_LATE_ON_NONE  0xFF           // it confirmed another touch

static inline void lf_begin(LimitPlan *p, bool homing, uint8_t crossings, int32_t late_max) {
    *p = LimitPlan{};
    p->homing    = homing;
    p->crossings = crossings;
    p->late_max  = late_max;
    p->late_on   = LF_LATE_ON_NONE;
}

// Every run so far was what it should be.
static inline bool lf_clean(const LimitPlan *p) {
    return p->n_late == 0 && p->n_passed == 0 && p->n_short == 0;
}

static inline int32_t lf_shortest(const int32_t *travel, uint8_t n) {
    int32_t least = 0;
    for (uint8_t i = 0; i < n; i++)
        if (i == 0 || travel[i] < least) least = travel[i];
    return least;
}

// How far apart the crossings came out.
static inline int32_t lf_spread(const int32_t *travel, uint8_t n) {
    int32_t most = 0;
    for (uint8_t i = 0; i < n; i++) if (travel[i] > most) most = travel[i];
    return most - lf_shortest(travel, n);
}

// A run at the stop has ended in a stall, noticed at one count and standing at
// another.  Says what the run was, how far past the last touch it was noticed,
// and what to do next.
static inline LfNext lf_stalled(LimitPlan *p, int32_t noticed, int32_t stands,
                                LfRun *run, int32_t *past) {
    p->runs++;
    if (p->touches == 0) {
        *run = LF_RUN_ARRIVED;
        *past = 0;
        p->arrived = noticed;
        p->stands  = stands;
        p->touches = 1;
        p->agreed  = 0;
        return LF_AGAIN;
    }
    const int32_t d = p->far_end ? noticed - p->stands : p->stands - noticed;
    *past = d;

    // Short of a stop it has already stood at.  Nothing was lost there, so the
    // count still says where that is.
    if (d < -LF_AGREE) {
        *run = LF_RUN_SHORT;
        p->n_short++;
        return ++p->strays > LF_STRAYS_MAX ? LF_LOST : LF_AGAIN;
    }
    // Well past it: that was no stop, no steps were lost there either, and this
    // is the arrival.
    if (d > p->late_max) {
        *run = LF_RUN_PASSED;
        p->n_passed++;
        p->arrived = noticed;
        p->stands  = stands;
        p->touches = 1;
        p->agreed  = 0;
        return ++p->strays > LF_STRAYS_MAX ? LF_LOST : LF_AGAIN;
    }
    // At it.  Which of the two were false, a late touch or a stall just before
    // the stop, cannot be told yet: lf_travel() does, or else allows for the worse.
    p->stands = stands;
    if (d > LF_AGREE) {
        *run = LF_RUN_LATE;
        if (p->n_late == 0) p->late_on = p->touches == 1 ? p->crossing : LF_LATE_ON_NONE;
        if (p->n_late < 0xFF) p->n_late++;
        if (d > p->latest) p->latest = d;
        if (++p->touches < LF_TOUCHES_MAX) return LF_AGAIN;
    } else {
        *run = LF_RUN_AGREES;
        const int32_t apart = d < 0 ? -d : d;
        if (apart > p->slack) p->slack = apart;
        // Two false ones can agree by chance.  A find's crossings would tell; a homing
        // has none, and wants a third.
        if (++p->agreed < 2 && p->homing && p->doubt) return LF_AGAIN;
    }

    if (p->homing) return LF_DONE;
    if (p->crossing > 0)
        p->travel[p->crossing - 1] = p->far_end ? p->arrived - p->from : p->from - p->arrived;
    // A driver that was two slips late at one touch may have been so by a lot more at
    // every arrival so far.
    const bool    prompt = lf_clean(p) && p->slack <= LF_PROMPT && lf_spread(p->travel, p->crossing) <= LF_PROMPT;
    const uint8_t enough = prompt ? p->crossings : LF_CROSSINGS_MAX;
    if (!p->far_end && p->crossing >= enough) return LF_DONE;
    p->crossing++;
    p->from    = p->stands;
    p->far_end = !p->far_end;
    p->touches = 0;
    p->strays  = 0;
    return LF_CROSS;
}

// The travel, once it is all measured, and how much of it was taken off because
// a stop may have been noticed as late as that.  Never longer than it is, as far
// as this can be made sure of: false when it cannot.
static inline bool lf_travel(const LimitPlan *p, int32_t *travel, int32_t *off) {
    int32_t t[LF_CROSSINGS_MAX];
    for (uint8_t i = 0; i < p->crossing; i++) t[i] = p->travel[i];
    *travel = lf_shortest(t, p->crossing);
    *off    = p->latest;
    // Every one is too long by how late its stop was noticed, so the longest was by
    // as much as they differ, or more.
    const int32_t spread = lf_spread(t, p->crossing);
    if (spread > LF_AGREE && spread > *off) *off = spread;
    // Some stops were passed and others noticed late.  Then a late one and a
    // stall on the way look alike, and an arrival may be out by any amount.
    if (p->n_passed && p->n_late >= 2) return false;
    // One odd run, and all the others noticed at the first slip.  If the crossings come
    // out alike once it is read as a stall just before the stop, then that is what it was.
    // A driver that is late now and then can make it look like that by chance: three
    // arrivals late, all by about as much as one touch after the fourth.
    if (p->n_late == 1 && p->late_on != LF_LATE_ON_NONE && p->slack <= LF_PROMPT) {
        if (p->late_on > 0) t[p->late_on - 1] += p->latest;
        if (lf_spread(t, p->crossing) <= LF_PROMPT) { *travel = lf_shortest(t, p->crossing); *off = 0; }
    }
    *travel -= *off;
    return true;
}

// Was there room for the run-up between the stops?  Without it the axis, backing off for
// the next touch, runs into the other stop, and the steps lost there hide how late this
// one was noticed.  However short the travel is, such a find comes to about one run-up.
static inline bool lf_had_room(int32_t travel, int32_t run_up) {
    return travel >= run_up + 2 * LF_AGREE;
}

// The shortest crossing so far, the one under way as well once it has arrived; 0 before
// any has.
static inline int32_t lf_crossed(const LimitPlan *p) {
    if (!p->crossing) return 0;
    const uint8_t done = p->crossing - 1;       // the last one is not in yet
    int32_t least = lf_shortest(p->travel, done);
    if (p->touches) {
        const int32_t last = p->far_end ? p->arrived - p->from : p->from - p->arrived;
        if (done == 0 || last < least) least = last;
    }
    return least;
}

// Which stop was touched last, once one was.
static inline bool lf_last_was_far(const LimitPlan *p) {
    return p->touches ? p->far_end : !p->far_end;
}

// Broken off part-way: the count at the home stop, going by the stop touched
// last.  false before any was.
//
// The far stop is as far from there as it was measured, and no further than the limits
// from before have it (`far`; INT32_MAX without any).  Both are too long if anything, and
// so by the less: the limits held back from there are inside both stops again.
static inline bool lf_home_at(const LimitPlan *p, int32_t far, int32_t *home) {
    if (!p->touches && !p->crossing) return false;
    const int32_t at = p->touches ? p->stands : p->from;
    const int32_t crossed = lf_crossed(p);
    *home = lf_last_was_far(p) ? at - (far < crossed ? far : crossed) : at;
    return true;
}

// Broken off part-way: is what was touched for the home stop sure to be it?  A single
// touch may have been a stall on the way.  So may two, if there was any doubt.  Once
// the way across is known it tells: see lf_fits().
static inline bool lf_confirmed(const LimitPlan *p) {
    return lf_crossed(p) || p->agreed >= (p->doubt ? 2 : 1);
}

// Broken off part-way, with limits from before that have the far stop at `far`: does
// what was crossed so far agree with them?  If it is shorter, they are of another rail.
// If it is longer the far stop was noticed late, which every touch of it since can have
// missed: the steps are lost only once.  That is no matter once home has been touched
// again, but on the way there home is known by nothing else.
static inline bool lf_fits(const LimitPlan *p, int32_t far) {
    const int32_t crossed = lf_crossed(p);
    if (!crossed) return true;
    return crossed >= far - LF_AGREE && (!lf_last_was_far(p) || crossed <= far + LF_AGREE);
}
