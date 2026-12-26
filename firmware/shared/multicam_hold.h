#pragma once
/*
 * multicam_hold.h — which cameras the hub moves for the multicam tracker, and
 * what takes one back from it.
 *
 * The tracker (docs/multicam) reaches the hub through the hub's page /multicam
 * (multicam_link.h). Its jogs arrive as CMD_MC_JOG, pan and tilt only, and the
 * hub sends each on as the PC tracker's CMD_JOG (the axis mask 0x03) at the
 * speed preset the tracker worked it out for — but only for a camera it holds
 * for the tracker: one the tracker took (CMD_MC_TAKE, when a person is picked
 * with Move mounts on, or Move mounts is switched on) and nobody has moved
 * since.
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
 * The PC app's CV Track says when it has a camera (CMD_MC_PC_TRACK), and says
 * it again every second while it does.  The tracker loses that camera at once,
 * and a pick on it is refused, told why, until CV Track lets it go or the PC
 * app falls silent for MC_PC_TRACK_LEASE_MS.  Before that existed, CV Track
 * took a camera only when it moved it, and it moves nothing while the head is
 * in its hold box, so for a while both trackers could think the camera theirs
 * (the user's choice, 2026-12-21).
 *
 * An E-STOP takes a camera from CV Track too, whichever device it is pressed on.
 * It used to stop the mount and nothing else: CV Track heard nothing of it, and
 * its next jog, 50 ms on, set the head going again (2026-12-26).  Its jogs are
 * dropped here from the E-STOP on, those already on their way with it, and it is
 * told (CMD_MC_PC_TRACK, the other way), again with every claim it goes on to
 * make: until it has let the camera go, or says nothing for the lease.  An app
 * too old to understand moves nothing either way.
 *
 * A hub that has just started holds nothing. A moving jog for a camera nobody
 * has moved since is taken back at once: the tracker had it, and nothing can
 * have moved it while the hub was down, because every command goes through the
 * hub. So tracking carries on across a hub restart. A camera that was moved, or
 * that the tracker let go, is not taken back: the hub tells the tracker again.
 *
 * Two trackers can be open at once, in two windows or on two computers. Each
 * hub page picks a number for itself when it opens and says it with every
 * command, and a camera belongs to the one that took it: another's pick is
 * refused, told why, and another closing lets go only of its own. A camera
 * whose page has gone from the hub without a word may be taken over. The page
 * is known by its number and not by its connection, so one that loses the hub
 * and comes back still has its cameras.
 *
 * Pure: tools/test_multicam_hold.py compiles it on this computer.
 */
#include <stdint.h>
#include "protocol.h"
#include "pos_run.h"      // jog_moves()
#include "clock_age.h"    // CV Track's claim: an age, safe across millis() wrapping

// Why the hub let a camera go: CMD_MC_RELEASED payload[0].
#define MC_WHY_JOG        1   // jogged
#define MC_WHY_GOTO       2   // sent to a position: goto, recall, a relative move
#define MC_WHY_SUBJECT    3   // a look-at subject: a move to one, a switch, calibrating one
#define MC_WHY_SLIDE      4   // a slide: the arrows with no subject
#define MC_WHY_RUN        5   // a run started or stopped
#define MC_WHY_ESTOP      6   // E-STOP
#define MC_WHY_HOME       7   // homing, or finding limits
#define MC_WHY_LET_GO     8   // the tracker let it go itself
#define MC_WHY_CV         9   // the PC app's CV Track has it (CMD_MC_PC_TRACK)
#define MC_WHY_TRACKER   10   // another tracker has it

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
    bool     cv[NUM_MOUNTS];      // the PC app's CV Track has claimed it...
    uint32_t cv_ms[NUM_MOUNTS];   // ...and said so last at this time
    uint8_t  cv_stop[NUM_MOUNTS]; // ...and an E-STOP has taken it back: from where,
                                  // MC_SRC_ + 1; 0: none has
    uint16_t by[NUM_MOUNTS];      // held: which tracker's (mc_tracker())...
    uint32_t via[NUM_MOUNTS];     // ...and the WebSocket client it last spoke through
};

// Which tracker is speaking: the number its hub page picked when it opened,
// after whatever the command itself says. 0: a page from before there was one.
static inline uint16_t mc_tracker(uint8_t cmd, const uint8_t *p, uint16_t n) {
    const uint16_t at = cmd == CMD_MC_JOG ? 5 : 0;
    return n >= at + 2 ? (uint16_t)(((uint16_t)p[at] << 8) | p[at + 1]) : 0;
}

// Does the PC app's CV Track have mount i + 1's camera?  Only while its claim
// is fresh: one not renewed for MC_PC_TRACK_LEASE_MS counts for nothing.
static inline bool mc_cv_has(const McHold *h, int i, uint32_t now) {
    return h->cv[i] && clock_age_ms(now, h->cv_ms[i]) < MC_PC_TRACK_LEASE_MS;
}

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
    MC_TAKEN_OVER,    // the same, and it took over a camera whose page has gone
    MC_TELL,          // not held: send CMD_MC_RELEASED with why[] and src[]
    MC_REFUSED,       // a take refused, CV Track has it: the same, and log it
    MC_ANOTHERS,      // another tracker has it: send CMD_MC_RELEASED with MC_WHY_TRACKER
    MC_CV_ON,         // CV Track claimed a camera the tracker did not have
    MC_CV_TOOK,       // ...one the tracker had: let go, send CMD_MC_RELEASED
    MC_CV_OFF,        // CV Track finished with it
    MC_CV_STOPPED,    // CV Track claims one an E-STOP took from it: tell it again
};

static inline int16_t mc_clamp(int16_t v) {
    return v > MC_JOG_MAX ? MC_JOG_MAX : v < -MC_JOG_MAX ? -MC_JOG_MAX : v;
}

// CMD_MC_TAKE, CMD_MC_LET_GO, CMD_MC_JOG, from a tracker's page.
//
// pt and sl are the presets the mount is on, from its STATUS. A jog says which
// pan/tilt preset it was worked out for, and goes at that one: its size is a
// share of that preset's top speed. It went at the mount's own until
// 2026-12-21, and when an operator changed the preset, the jogs worked out
// before the page had heard of it (up to a second's worth, while jogs keep the
// radio busy) ran at the new one: three times too fast from the second preset
// to the fourth. A jog's preset is for that jog alone: the mount stays on the
// one the operator chose.
//
// client: the WebSocket client it came through. holder_here: whether the one
// the camera's holder last spoke through is still connected.
static inline uint8_t mc_from_tracker(McHold *h, uint8_t mount_id, uint8_t cmd,
                                      const uint8_t *p, uint16_t n,
                                      uint8_t pt, uint8_t sl,
                                      uint32_t client, bool holder_here,
                                      uint32_t now, uint8_t jog[MC_JOG_LEN]) {
    if (cmd != CMD_MC_TAKE && cmd != CMD_MC_LET_GO && cmd != CMD_MC_JOG && cmd != CMD_MC_RELEASED)
        return MC_NOT_OURS;
    if (cmd == CMD_MC_RELEASED || mount_id < 1 || mount_id > NUM_MOUNTS) return MC_NOTHING;
    const int      i        = mount_id - 1;
    const uint16_t who      = mc_tracker(cmd, p, n);
    const bool     anothers = h->held[i] && h->by[i] != who;
    if (cmd == CMD_MC_TAKE) {
        if (anothers && holder_here) {
            h->told[i]    = true;
            h->told_ms[i] = now;
            return MC_ANOTHERS;
        }
        if (h->held[i] && !anothers) {
            h->via[i] = client;
            return MC_NOTHING;
        }
        if (mc_cv_has(h, i, now)) {                // CV Track has it: say so, at once
            h->why[i]     = MC_WHY_CV;
            h->src[i]     = MC_SRC_PC;
            h->told[i]    = true;
            h->told_ms[i] = now;
            return MC_REFUSED;
        }
        h->held[i] = true;
        h->by[i]   = who;
        h->via[i]  = client;
        return MC_TAKEN;
    }
    if (cmd == CMD_MC_LET_GO) {
        if (!h->held[i] || anothers) return MC_NOTHING;
        h->held[i] = false;
        h->why[i]  = MC_WHY_LET_GO;
        h->src[i]  = MC_SRC_HUB;
        return MC_LET_GO;
    }
    if (n < 4) return MC_NOTHING;
    const int16_t pan  = mc_clamp((int16_t)(((uint16_t)p[0] << 8) | p[1]));
    const int16_t tilt = mc_clamp((int16_t)(((uint16_t)p[2] << 8) | p[3]));
    uint8_t act = MC_SEND;
    if (!h->held[i] || anothers) {
        if (!pan && !tilt) return MC_NOTHING;      // a stop for a camera it does not have
        if (anothers ? !holder_here                // its page has gone: this one reloaded, say
                     : h->why[i] == 0) {           // nobody has moved it since the hub started
            h->held[i] = true;
            act = anothers ? MC_TAKEN_OVER : MC_RETAKEN;
        } else {
            if (h->told[i] && now - h->told_ms[i] < MC_TELL_EVERY_MS) return MC_NOTHING;
            h->told[i]    = true;
            h->told_ms[i] = now;
            return anothers ? MC_ANOTHERS : MC_TELL;
        }
    }
    h->by[i]  = who;
    h->via[i] = client;
    jog[0] = (uint8_t)((uint16_t)pan >> 8);  jog[1] = (uint8_t)pan;
    jog[2] = (uint8_t)((uint16_t)tilt >> 8); jog[3] = (uint8_t)tilt;
    jog[4] = jog[5] = jog[6] = jog[7] = 0;     // slider and zoom: left alone by the mask
    jog[8]  = (n >= 5 && p[4] >= 1 && p[4] <= 4) ? p[4] : pt;
    jog[9]  = sl;
    jog[10] = MC_PAN_TILT;
    return act;
}

// Any other command, from anyone but the tracker. A move of a camera the hub
// holds releases it: the cameras released, bit i for mount i + 1, each to be
// told. A move of one it does not hold is noted all the same, so a jog after a
// hub restart cannot take back a camera someone has moved since.
static inline uint32_t mc_from_operator(McHold *h, uint8_t mount_id, uint8_t cmd,
                                        const uint8_t *p, uint16_t n, uint8_t src,
                                        uint32_t now) {
    const uint8_t why = mc_move_why(cmd, p, n);
    if (!why) return 0;
    uint32_t released = 0;
    for (int i = 0; i < NUM_MOUNTS; i++) {
        if (mount_id != MOUNT_BROADCAST && mount_id != i + 1) continue;
        h->why[i] = why;
        h->src[i] = src;
        if (!h->held[i]) continue;
        h->held[i]    = false;
        h->told[i]    = true;     // the release says it: a jog already on its way need not
        h->told_ms[i] = now;
        released |= 1UL << i;
    }
    return released;
}

// CMD_MC_PC_TRACK: {camera, 1 | 0}, and only from the PC app (src MC_SRC_PC):
// from anywhere else it would speak for CV Track, so it is dropped.  *cam: the
// camera, 0 if none.  A claim renewed says nothing new; one that is new, or
// renews a lapsed one, is CV_ON (or CV_TOOK: the tracker's camera, let go).
static inline uint8_t mc_from_pc_track(McHold *h, uint8_t src, const uint8_t *p,
                                       uint16_t n, uint32_t now, uint8_t *cam) {
    *cam = 0;
    if (src != MC_SRC_PC || n < 2 || p[0] < 1 || p[0] > NUM_MOUNTS) return MC_NOTHING;
    *cam = p[0];
    const int i = p[0] - 1;
    if (!p[1]) {
        if (!h->cv[i]) return MC_NOTHING;
        h->cv[i]      = false;
        h->cv_stop[i] = 0;
        return MC_CV_OFF;
    }
    const bool fresh = !mc_cv_has(h, i, now);
    if (fresh) h->cv_stop[i] = 0;     // somebody has been picked since
    h->cv[i]    = true;
    h->cv_ms[i] = now;
    h->why[i]   = MC_WHY_CV;          // what a refused pick is told, and never 0 again:
    h->src[i]   = MC_SRC_PC;          // no jog takes it back after a hub restart
    if (h->held[i]) {
        h->held[i]    = false;
        h->told[i]    = true;         // the release says it: a jog on its way need not
        h->told_ms[i] = now;
        return MC_CV_TOOK;
    }
    return fresh ? MC_CV_ON : h->cv_stop[i] ? MC_CV_STOPPED : MC_NOTHING;
}

// An E-STOP, from anywhere: the cameras it takes from CV Track, bit i for mount
// i + 1, each to be said.  One of all mounts takes every one it has.
static inline uint32_t mc_cv_estop(McHold *h, uint8_t mount_id, uint8_t cmd, uint8_t src,
                                   uint32_t now) {
    if (cmd != CMD_E_STOP) return 0;
    uint32_t taken = 0;
    for (int i = 0; i < NUM_MOUNTS; i++) {
        if (mount_id != MOUNT_BROADCAST && mount_id != i + 1) continue;
        if (!mc_cv_has(h, i, now) || h->cv_stop[i]) continue;
        h->cv_stop[i] = (uint8_t)(src + 1);
        taken |= 1UL << i;
    }
    return taken;
}

// Is this one of CV Track's jogs, for a camera an E-STOP has taken from it?  It
// must not reach the mount.  They are the PC app's only jogs for pan and tilt
// alone: its sticks jog all four axes, or while CV Track has the head the rail
// and the zoom.
static inline bool mc_cv_late(const McHold *h, uint8_t mount_id, uint8_t cmd,
                              const uint8_t *p, uint16_t n, uint8_t src) {
    return cmd == CMD_JOG && src == MC_SRC_PC && n >= MC_JOG_LEN && p[10] == MC_PAN_TILT
        && mount_id >= 1 && mount_id <= NUM_MOUNTS && h->cv_stop[mount_id - 1];
}

// The cameras whose CV Track claim has lapsed: the PC app stopped renewing it
// for MC_PC_TRACK_LEASE_MS.  Bit i for mount i + 1, each once: forgotten here.
static inline uint32_t mc_cv_expire(McHold *h, uint32_t now) {
    uint32_t gone = 0;
    for (int i = 0; i < NUM_MOUNTS; i++)
        if (h->cv[i] && !mc_cv_has(h, i, now)) {
            h->cv[i]      = false;
            h->cv_stop[i] = 0;
            gone |= 1UL << i;
        }
    return gone;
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
        case MC_WHY_CV:      return "taken by CV Track";
        case MC_WHY_TRACKER: return "another tracker has it";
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
