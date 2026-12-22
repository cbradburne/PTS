#pragma once
/*
 * move_plan.h — how fast each axis of a move goes, whatever it is doing when the
 * move is asked for.
 *
 * The step library takes a motor from the speed it has to a position, no faster
 * than v, changing speed at a, and stands it still exactly there (glideTo() in
 * MountMotion's two step libraries).  This works out the v and the a, so that all
 * the axes of a move land together:
 *
 *   - the axis that needs longest at its full preset sets the time; every other
 *     one goes slower until it takes as long;
 *   - an axis sent at a share of its preset's speed gets the same share of its
 *     acceleration, so every axis's ramp lasts as long as the preset's own.  From
 *     a standstill pan and tilt therefore draw a straight line;
 *   - an axis already going towards its target carries on from the speed it has.
 *     If the target is too near for the preset's rate it brakes up to twice as
 *     hard.  Where that is not enough either, or it is going the other way, it is
 *     brought to rest first and then sets off as from a standstill;
 *   - below its start speed (100 or 200 steps/s) a motor has no ramps: that is
 *     most of the zoom's 711, and it would be there well before the others.
 *
 * Until 2026-12-22 a move was planned as if every axis stood still.  An axis that
 * did not got the acceleration of its share of the move, which can be next to
 * nothing: a slider caught at 40 mm/s ran 107 mm the wrong way before it turned.
 *
 * Plain arithmetic, no Arduino: tools/test_move_plan.py runs it on a computer.
 */
#include <math.h>

// An axis that has to stop, or that goes faster than its new preset ever would,
// is slowed within this time, however gentle that preset's acceleration: at
// 1 mm/s², the slowest slider preset, 40 mm/s would take 40 s and 800 mm to lose.
static constexpr float PLAN_STOP_S = 1.0f;

// How much harder than that an axis brakes for a target that is nearly too close:
// stopping firmly looks better than going past it and coming back.
static constexpr float PLAN_HARDER = 2.0f;

struct AxisMove {
    // What is asked.
    float way;           // steps from here to the target, signed
    float speed;         // the speed it has now, steps/s, signed
    float v_full;        // its preset: steps/s
    float a_full;        //             steps/s²
    float room;          // steps left to its end the way it is going (INFINITY: no end)
    float start;         // its motor starts and stops at this speed, without a ramp
    // The answer.
    bool  stop_first;    // come to rest at `a`, then set off at v and a_land
    float v;             // no faster than this
    float a;             // changing speed at this ...
    float a_land;        // ... until it is down to v, and then at this
};

// A position is read a few steps before the command made from it goes out, so
// whatever has to stop within a distance is given this much more than it needs.
static constexpr float PLAN_SPARE = 1.01f;

// The gentlest rate that brings an axis down from one speed to another, or to
// rest, within `dist` steps.
static inline float plan_rate_within(float dist, float speed, float to = 0.0f) {
    return PLAN_SPARE * (speed * speed - to * to) / (2.0f * fmaxf(dist, 0.5f));
}

// The rate at which an axis comes to rest: its preset's, or whatever stops it
// within PLAN_STOP_S and before its end.
static inline float plan_stop_rate(float speed, float a_full, float room) {
    return fmaxf(fmaxf(a_full, fabsf(speed) / PLAN_STOP_S),
                 plan_rate_within(room, speed));
}

// How far it runs on while it does, in steps.
static inline float plan_run_on(float speed, float a_full, float room) {
    return PLAN_SPARE * speed * speed / (2.0f * plan_stop_rate(speed, a_full, room));
}

// Seconds for `dist` steps with the speed `w` at the start (0 <= w <= v, and slow
// enough to stop in time) and standing still at the end.
static inline float plan_run_s(float dist, float w, float v, float a, float start) {
    if (dist <= 0.0f) return 0.0f;
    // The ramps begin at w and end at rest, or at the start speed.
    const float from = fmaxf(w, start), ends = 0.5f * (from * from + start * start);
    const float top  = fminf(fmaxf(v, start), sqrtf(a * dist + ends));
    const float rest = dist - (top * top - ends) / a;            // steps at an even speed
    return (2.0f * top - from - start) / a + fmaxf(rest, 0.0f) / v;
}

// Fills in the answer for one axis sent at v; returns the seconds it takes.
static inline float plan_axis(AxisMove *m, float v) {
    const float dist = fabsf(m->way);
    // Its speed towards the target; below 0 it is going away from it.
    const float w    = m->way > 0.0f ? m->speed : m->way < 0.0f ? -m->speed : -fabsf(m->speed);
    const float ramp = m->a_full / m->v_full;                    // 1 / the preset's ramp time
    const float most = plan_stop_rate(m->speed, m->a_full, m->room);
    // Where the ramps between here, v and rest begin and end.
    const float p    = m->start, from = fmaxf(fabsf(w), p), top = fmaxf(v, p);
    // Enough to stop at the target, were it to start braking now.
    const float need = w > p ? plan_rate_within(dist, w, p) : 0.0f;
    m->v          = v;
    m->a_land     = fmaxf(1.0f, v * ramp);
    m->stop_first = w < 0.0f || need > PLAN_HARDER * most;

    if (m->stop_first) {
        m->a = w < 0.0f ? most : PLAN_HARDER * most;
        const float on   = (from * from - p * p) / (2.0f * m->a);     // how far it runs on
        const float back = w < 0.0f ? dist + on : fabsf(on - dist);   // (it may stop just short)
        return (from - p) / m->a + plan_run_s(back, 0.0f, v, m->a_land, p);
    }

    if (w <= v) {
        m->a = m->a_land = fmaxf(m->a_land, need);
        return plan_run_s(dist, w, v, m->a, p);
    }

    // Faster than wanted: down to v first, in the preset's own ramp time, sooner
    // if it is faster than the preset or if the landing starts before that.
    const float land = (top * top - p * p) / (2.0f * m->a_land);
    float slow = fmaxf((w - v) * ramp, (w - m->v_full) / PLAN_STOP_S);
    if (dist > land) slow = fmaxf(slow, plan_rate_within(dist - land, from, top));
    m->a = fmaxf(m->a_land, fmaxf(fminf(slow, most), need));
    const float lost = (from * from - top * top) / (2.0f * m->a);     // steps spent slowing to v
    if (lost + land <= dist)
        return (from - top) / m->a + (top - p) / m->a_land + (dist - lost - land) / v;
    // No room to come down to v and then land gently: one ramp to the target, as
    // gentle as will do.  From the speed it has: told to be down to v first, it
    // would be a few steps short of the target, and go those at v, which can be a
    // step a second.
    m->v = w;
    m->a = m->a_land = fmaxf(m->a_land, need);
    return plan_run_s(dist, w, w, m->a, p);
}

// The same, but no faster than it takes to land `seconds` from now.
static inline float plan_axis_in(AxisMove *m, float seconds) {
    const float soonest = plan_axis(m, m->v_full);
    if (soonest >= seconds) return soonest;
    // The slower it goes the longer it takes: halve the span until the two meet.
    float lo = fminf(1.0f, m->v_full), hi = m->v_full;
    for (int k = 0; k < 30; k++) {
        const float mid = 0.5f * (lo + hi);
        if (plan_axis(m, mid) > seconds) lo = mid; else hi = mid;
    }
    return plan_axis(m, hi);
}

// Plans a whole move.  An axis with nowhere to go and no speed is left alone.
// together: land all at once, and returns in how many seconds; otherwise each
// axis goes at its own full preset, and returns 0.
static inline float plan_move(AxisMove *axis, int n, bool together) {
    float longest = 0.0f;
    for (int i = 0; i < n; i++) {
        if (axis[i].way == 0.0f && axis[i].speed == 0.0f) continue;
        longest = fmaxf(longest, plan_axis(&axis[i], axis[i].v_full));
    }
    if (!together) return 0.0f;
    for (int i = 0; i < n; i++) {
        if (axis[i].way == 0.0f && axis[i].speed == 0.0f) continue;
        plan_axis_in(&axis[i], longest);
    }
    return longest;
}
