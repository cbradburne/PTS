#pragma once
/*
 * recall_guard.h — a two-axis jog never reaches a mount on its way to a
 * position.
 *
 * Both trackers drive the head alone: a CMD_JOG with the axis mask 0x03 (pan
 * and tilt). While CV Track has a camera, the PC app's stick sends the other
 * half, 0x0C (slider and zoom). On a Teensy flashed before 2026-12-21 a recall
 * starts every axis turning with no end set, and one function parks each at its
 * target, but only while the mount's state is "moving to a position". A
 * two-axis jog takes that state away and leaves the other two axes turning, and
 * neither the watchdog nor the soft limits look at an axis nobody is jogging: a
 * person picked during a recall ran the slider past the end of its rail.
 *
 * The Teensy code no longer works that way: a move to a position ends by itself
 * ("Who moves an axis" in MountMotion.cpp). But flashing a Teensy means taking
 * its board out, and this works for a mount with the older code too: while a
 * mount may be travelling, the hub sends it such a jog as an ordinary one, the
 * two axes it leaves out at zero and the mask 0x0F. That is a joystick's jog,
 * which the Teensy has dealt with properly since 2026-08-19: moving the head or
 * the slider abandons the recall and every axis comes to rest, and a zero jog
 * lets it finish.
 *
 * "May be travelling": the mount's last STATUS said so, or a command that sets
 * it off has gone since and no STATUS from RG_SETTLE_MS or more after it has
 * said it is still. Being wrong the safe way costs little: for that long, a
 * tracker's jogs also hold the slider and the zoom still, so someone jogging
 * those at the same moment sees them hesitate.
 *
 * Not for a slide or a look-at move, which the mount runs in states of their
 * own and which carry on under a tracked person. There a two-axis jog must
 * arrive as it is: a zero one still drops the look-at subject (the operator,
 * 2026-10-15), and an all-axis zero does not. A subject chosen on a parked
 * mount is a move to a position, so for as long as that takes, a person picked
 * inside the hold box does not drop the subject until they first move.
 *
 * Pure: tools/test_recall_guard.py compiles it on this computer.
 */
#include <stdint.h>
#include <string.h>
#include "protocol.h"
#include "clock_age.h"

// After sending a mount off, a STATUS this much younger or less may still be
// describing it before it left: up to 400 ms waiting for the radio
// (ESPNOW_TX_DEFER_MS), the mount's own 100 ms between STATUSes, and the way
// back.
#define RG_SETTLE_MS   1000UL

#define RG_JOG_LEN     11       // a CMD_JOG with its axis mask
#define RG_MASK_AT     10

// Static storage is all zeros: a hub that has just started takes every mount
// to be travelling until it has heard from it.
struct RecallGuard {
    bool     still[NUM_MOUNTS];     // the last STATUS: not going to a position
    uint8_t  state[NUM_MOUNTS];     // ...and the state it gave
    bool     sent[NUM_MOUNTS];      // sent off, and not yet known to have stopped
    uint32_t sent_ms[NUM_MOUNTS];   // ...at this time
};

static inline bool rg_travelling(const RecallGuard *g, int i) {
    return !g->still[i] || g->sent[i];
}

// Every command to a mount (mount_id, or MOUNT_BROADCAST), as it goes.
static inline void rg_command(RecallGuard *g, uint8_t mount_id, uint8_t cmd,
                              const uint8_t *p, uint16_t n, uint32_t now) {
    switch (cmd) {
        case CMD_GOTO_SLOT:
            if (n >= 4 && p[3] == 0x04) return;   // the slider alone: the mount's state stays as it was
            break;
        case CMD_GOTO:
        case CMD_MOVE_REL:
        case CMD_START_RUN:
        case CMD_SWITCH_SUBJECT:                  // on a parked mount: it turns to the subject
            break;
        default:
            return;
    }
    for (int i = 0; i < NUM_MOUNTS; i++) {
        if (mount_id != MOUNT_BROADCAST && mount_id != i + 1) continue;
        if (cmd == CMD_SWITCH_SUBJECT && g->still[i] &&
            (g->state[i] == STATE_LOOK_AT_MOVE || g->state[i] == STATE_LOOK_AT_PRE_AIM))
            continue;                             // mid-slide: the slide carries on
        g->sent[i]    = true;
        g->sent_ms[i] = now;
    }
}

// Every STATUS from mount i + 1. running: it is cycling its stored positions
// (STATUS_RUN_POSITIONS), so between two of them it is about to set off again.
static inline void rg_status(RecallGuard *g, int i, uint8_t state, bool running,
                             uint32_t now) {
    g->state[i] = state;
    g->still[i] = state != STATE_MOVING_TO_POS && !running;
    if (g->still[i] && clock_age_ms(now, g->sent_ms[i]) >= RG_SETTLE_MS) g->sent[i] = false;
}

// A CMD_JOG's payload on its way to mount i + 1. True: send out[] instead.
static inline bool rg_jog(const RecallGuard *g, int i, const uint8_t *p, uint16_t n,
                          uint8_t out[RG_JOG_LEN]) {
    if (n < RG_JOG_LEN) return false;             // no mask: all four axes already
    const uint8_t mask = p[RG_MASK_AT];
    if (mask != 0x03 && mask != 0x0C) return false;   // as the Teensy reads it
    if (!rg_travelling(g, i)) return false;
    memcpy(out, p, RG_JOG_LEN);
    memset(out + (mask == 0x03 ? 4 : 0), 0, 4);   // the pair it leaves out: at rest
    out[RG_MASK_AT] = 0x0F;
    return true;
}
