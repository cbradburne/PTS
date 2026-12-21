#pragma once
/*
 * multicam_hold.h — which cameras the hub moves for the multicam tracker, and
 * what takes one back from it.
 *
 * The tracker (docs/multicam) reaches the hub through the hub's page /multicam
 * (multicam_link.h). Its jogs arrive as CMD_MC_JOG, pan and tilt only, and the
 * hub sends each on as the PC tracker's CMD_JOG (the axis mask 0x03) at the
 * speed presets the mount is on — but only for a camera it holds for the
 * tracker: one the tracker took (CMD_MC_TAKE, when a person is picked with
 * Move mounts on, or Move mounts is switched on) and nobody has moved since.
 *
 * A move of that camera from anywhere else releases it: the web app, the PC
 * app, a hub display, OSC. The hub says so (CMD_MC_RELEASED: why, and from
 * where), and the tracker lets the camera go too. It has to be the hub that
 * decides: the tracker's jogs are already on their way while the operator
 * acts, and one arriving after a recall or a look-at subject would undo it (a
 * jog overrides a move, and a pan/tilt jog drops a subject). Only the hub sees
 * both, in the order they happen.
 *
 * What takes a camera back is a move, and nothing else:
 *   a jog that moves something (jog_moves(): the jog that ends a run) — a
 *     zero jog does not: it is the PC's speed-preset announcement, and every
 *     screen's safety stop on its way out;
 *   a position: goto, recall, a relative move;
 *   a look-at subject: a move to one, a switch, a calibration step;
 *   a slide, a run started or stopped, E-STOP, homing, finding limits.
 * A speed change, a stored position, a setting or a camera control leaves the
 * camera where it is, and with the tracker.
 *
 * A hub that has just started holds nothing. A moving jog for a camera nobody
 * has moved since is taken back at once: the tracker had it, and nothing can
 * have moved it while the hub was down, because every command goes through the
 * hub. So tracking carries on across a hub restart. A camera that was moved, or
 * that the tracker let go, is not taken back: the hub tells the tracker again.
 *
 * Pure: tools/test_multicam_hold.py compiles it on this computer.
 */
#include <stdint.h>
#include "protocol.h"
#include "pos_run.h"      // jog_moves()

// Why the hub let a camera go: CMD_MC_RELEASED payload[0].
#define MC_WHY_JOG        1   // jogged
#define MC_WHY_GOTO       2   // sent to a position: goto, recall, a relative move
#define MC_WHY_SUBJECT    3   // a look-at subject: a move to one, a switch, calibrating one
#define MC_WHY_SLIDE      4   // a slide: the arrows with no subject
#define MC_WHY_RUN        5   // a run started or stopped
#define MC_WHY_ESTOP      6   // E-STOP
#define MC_WHY_HOME       7   // homing, or finding limits
#define MC_WHY_LET_GO     8   // the tracker let it go itself

// Where the command came from: payload[1].
#define MC_SRC_HUB        0   // the hub itself (none of the below)
#define MC_SRC_WEB        1   // a WebSocket client: the web app, on a phone or an iPad
#define MC_SRC_PC         2   // the PC app, over USB or TCP
#define MC_SRC_DISPLAY    3   // a hub display
#define MC_SRC_OSC        4   // OSC: Companion, QLab

#define MC_JOG_LEN        11      // the CMD_JOG payload built from a CMD_MC_JOG
#define MC_PAN_TILT       0x03    // its axis mask: pan and tilt, as the PC tracker's
#define MC_JOG_MAX        1000    // a jog's full scale
#define MC_TELL_EVERY_MS  500UL   // a camera not held: said again at most this often

// Static storage is all zeros: nothing held, nothing moved — a hub just started.
struct McHold {
    bool     held[NUM_MOUNTS];
    uint8_t  why[NUM_MOUNTS];     // the last move by anyone else, or the tracker's
                                  // let-go; 0: none since the hub started
    uint8_t  src[NUM_MOUNTS];
    bool     told[NUM_MOUNTS];    // told_ms means something
    uint32_t told_ms[NUM_MOUNTS];
};

// Does this command take a camera back? The MC_WHY_ it does it for, or 0.
static inline uint8_t mc_move_why(uint8_t cmd, const uint8_t *p, uint16_t n) {
    switch (cmd) {
        case CMD_JOG:                return jog_moves(p, n) ? MC_WHY_JOG : 0;
        case CMD_GOTO:
        case CMD_GOTO_SLOT:
        case CMD_MOVE_REL:           return MC_WHY_GOTO;
        case CMD_START_LOOK_AT_MOVE:
        case CMD_SWITCH_SUBJECT:
        case CMD_ADD_SUBJECT_START:
        case CMD_ADD_SUBJECT_SET_A:
        case CMD_ADD_SUBJECT_SET_B:  return MC_WHY_SUBJECT;
        case CMD_START_SLIDE:        return MC_WHY_SLIDE;
        case CMD_START_RUN:
        case CMD_STOP_RUN:           return MC_WHY_RUN;
        case CMD_E_STOP:             return MC_WHY_ESTOP;
        case CMD_FIND_HOME:
        case CMD_FIND_LIMITS:        return MC_WHY_HOME;
        default:                     return 0;
    }
}

// What the hub does with one of the tracker's commands.
enum : uint8_t {
    MC_NOT_OURS = 0,  // not a CMD_MC_ command: carry on with it
    MC_NOTHING,       // ours, and nothing to do
    MC_TAKEN,         // the tracker took the camera
    MC_LET_GO,        // the tracker let it go
    MC_SEND,          // send jog[] to the mount as a CMD_JOG
    MC_RETAKEN,       // the same, and the jog took the camera back after a hub restart
    MC_TELL,          // not held: send CMD_MC_RELEASED with why[] and src[]
};

static inline int16_t mc_clamp(int16_t v) {
    return v > MC_JOG_MAX ? MC_JOG_MAX : v < -MC_JOG_MAX ? -MC_JOG_MAX : v;
}

// CMD_MC_TAKE, CMD_MC_LET_GO, CMD_MC_JOG, from the tracker's page. pt and sl
// are the presets the mount is on, from its STATUS; a jog carries them, and
// one carrying any others would change the mount's speed under the operator.
static inline uint8_t mc_from_tracker(McHold *h, uint8_t mount_id, uint8_t cmd,
                                      const uint8_t *p, uint16_t n,
                                      uint8_t pt, uint8_t sl, uint32_t now,
                                      uint8_t jog[MC_JOG_LEN]) {
    if (cmd != CMD_MC_TAKE && cmd != CMD_MC_LET_GO && cmd != CMD_MC_JOG && cmd != CMD_MC_RELEASED)
        return MC_NOT_OURS;
    if (cmd == CMD_MC_RELEASED || mount_id < 1 || mount_id > NUM_MOUNTS) return MC_NOTHING;
    const int i = mount_id - 1;
    if (cmd == CMD_MC_TAKE) {
        if (h->held[i]) return MC_NOTHING;
        h->held[i] = true;
        return MC_TAKEN;
    }
    if (cmd == CMD_MC_LET_GO) {
        if (!h->held[i]) return MC_NOTHING;
        h->held[i] = false;
        h->why[i]  = MC_WHY_LET_GO;
        h->src[i]  = MC_SRC_HUB;
        return MC_LET_GO;
    }
    if (n < 4) return MC_NOTHING;
    const int16_t pan  = mc_clamp((int16_t)(((uint16_t)p[0] << 8) | p[1]));
    const int16_t tilt = mc_clamp((int16_t)(((uint16_t)p[2] << 8) | p[3]));
    uint8_t act = MC_SEND;
    if (!h->held[i]) {
        if (!pan && !tilt) return MC_NOTHING;      // a stop for a camera it does not have
        if (h->why[i] == 0) {                      // nobody has moved it since the hub started
            h->held[i] = true;
            act = MC_RETAKEN;
        } else {
            if (h->told[i] && now - h->told_ms[i] < MC_TELL_EVERY_MS) return MC_NOTHING;
            h->told[i]    = true;
            h->told_ms[i] = now;
            return MC_TELL;
        }
    }
    jog[0] = (uint8_t)((uint16_t)pan >> 8);  jog[1] = (uint8_t)pan;
    jog[2] = (uint8_t)((uint16_t)tilt >> 8); jog[3] = (uint8_t)tilt;
    jog[4] = jog[5] = jog[6] = jog[7] = 0;     // slider and zoom: left alone by the mask
    jog[8]  = pt;
    jog[9]  = sl;
    jog[10] = MC_PAN_TILT;
    return act;
}

// Any other command, from anyone but the tracker. A move of a camera the hub
// holds releases it: the cameras released, bit i for mount i + 1, each to be
// told. A move of one it does not hold is noted all the same, so a jog after a
// hub restart cannot take back a camera someone has moved since.
static inline uint8_t mc_from_operator(McHold *h, uint8_t mount_id, uint8_t cmd,
                                       const uint8_t *p, uint16_t n, uint8_t src,
                                       uint32_t now) {
    const uint8_t why = mc_move_why(cmd, p, n);
    if (!why) return 0;
    uint8_t released = 0;
    for (int i = 0; i < NUM_MOUNTS; i++) {
        if (mount_id != MOUNT_BROADCAST && mount_id != i + 1) continue;
        h->why[i] = why;
        h->src[i] = src;
        if (!h->held[i]) continue;
        h->held[i]    = false;
        h->told[i]    = true;     // the release says it: a jog already on its way need not
        h->told_ms[i] = now;
        released |= (uint8_t)(1u << i);
    }
    return released;
}

// For the hub's log. The hub's page says the same words (multicam_link.h).
static inline const char *mc_why_text(uint8_t why) {
    switch (why) {
        case MC_WHY_JOG:     return "jogged";
        case MC_WHY_GOTO:    return "sent to a position";
        case MC_WHY_SUBJECT: return "given a look-at subject";
        case MC_WHY_SLIDE:   return "slid along its rail";
        case MC_WHY_RUN:     return "a run started or stopped";
        case MC_WHY_ESTOP:   return "E-STOP";
        case MC_WHY_HOME:    return "homed";
        case MC_WHY_LET_GO:  return "let go by the tracker";
        default:             return "moved";
    }
}

static inline const char *mc_src_text(uint8_t src) {
    switch (src) {
        case MC_SRC_WEB:     return "the web app";
        case MC_SRC_PC:      return "the PC app";
        case MC_SRC_DISPLAY: return "a hub display";
        case MC_SRC_OSC:     return "OSC";
        default:             return "";
    }
}
