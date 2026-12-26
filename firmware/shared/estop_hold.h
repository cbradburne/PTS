#pragma once
/*
 * estop_hold.h — after an E-STOP, a stick that is still held moves nothing.
 *
 * For as long as a stick is held, its device says ten to twenty times a second
 * where it is: that is what keeps a jog going. So an E-STOP pressed while
 * anybody held one, on the same screen or on another, stopped the mount for a
 * twentieth of a second, and the stick's next word set it going again
 * (2026-12-26).
 *
 * Every stick there is comes past the hub: the PC apps', those of the phones
 * and iPads, the hub display's and its controller's, OSC's. Here a stick that
 * is held as an E-STOP is pressed is dropped from then on, until it has been
 * let go, whichever camera it is turned to meanwhile:
 *   - let go is its stop, and no move of its within EH_LET_GO_MS of the last
 *     one. The stop alone will not do: the PC app says one when it announces a
 *     speed preset, in the middle of a push too;
 *   - or no word of it for EH_SILENT_MS: the page is closed, the cable is out.
 * One pushed within EH_JUST_MS after the E-STOP counts as held. Its first move
 * was on its way as the button went down.
 *
 * A stop always goes through. So does everything that is not a stick: a
 * position, an arrow, a slide is one press, made after the E-STOP.
 *
 * One stick, one connection: MC_SRC_ and a number (a browser's, a PC app's TCP
 * slot, 0 for the USB port and the display). So a stick that hangs on one
 * device leaves the others free to drive the mount away, and somebody else
 * letting theirs go does not set it going again. The phones at a satellite all
 * come on that satellite's connection, and are one stick.
 *
 * Not CV Track's jogs, which come the same way as the PC app's stick and would
 * be taken for it: an E-STOP ends CV Track itself (multicam_hold.h). And OSC's
 * are the hub's own to repeat, which it stops doing at an E-STOP: the button
 * that is still down says nothing more, so it need not come up first.
 *
 * Pure: tools/test_estop_hold.py compiles it on this computer.
 */
#include <stdint.h>
#include "protocol.h"
#include "pos_run.h"         // jog_moves()
#include "clock_age.h"
#include "multicam_hold.h"   // MC_SRC_, MC_JOG_LEN, MC_PAN_TILT

#define EH_JUST_MS     500UL
#define EH_LET_GO_MS   200UL
#define EH_SILENT_MS  3000UL
#define EH_STICKS       16      // the ones pushed last; far more than there are hands

struct EstopStick {
    uint32_t from;              // which connection of its kind
    uint32_t at;                // its last move
    uint8_t  src;               // MC_SRC_
    uint8_t  mount;             // ...and the mount that was for (0: all)
    bool     known;
    bool     rests;             // a stop has come since
    bool     held;              // there was an E-STOP: its moves are dropped until it has been let go
    bool     told;              // ...and that has been said
};

// Static storage is all zeros: a hub that has just started knows of no stick.
struct EstopHold {
    EstopStick stick[EH_STICKS];
    bool       stopped[NUM_MOUNTS];     // stop_ms means something
    uint32_t   stop_ms[NUM_MOUNTS];
};

enum : uint8_t {
    EH_PASS = 0,
    EH_DROP,            // it must not reach the mount
    EH_DROP_FIRST,      // the same, for the first time since the E-STOP: say so
};

// An E-STOP for mount_id, or MOUNT_BROADCAST for all of them.
static inline void eh_stop(EstopHold *h, uint8_t mount_id, uint32_t now) {
    for (int i = 0; i < NUM_MOUNTS; i++) {
        if (mount_id != MOUNT_BROADCAST && mount_id != i + 1) continue;
        h->stopped[i] = true;
        h->stop_ms[i] = now;
    }
    // Whether it is held or lies there let go shows at its next move, in eh_jog().
    for (EstopStick &s : h->stick) {
        if (!s.known || s.held || s.src == MC_SRC_OSC) continue;
        if (mount_id != MOUNT_BROADCAST && s.mount != MOUNT_BROADCAST && s.mount != mount_id) continue;
        s.held = true;
        s.told = false;
    }
}

// Has mount_id (MOUNT_BROADCAST: any of them) been stopped just now?
static inline bool eh_just_stopped(EstopHold *h, uint8_t mount_id, uint32_t now) {
    bool just = false;
    for (int i = 0; i < NUM_MOUNTS; i++) {
        if (!h->stopped[i]) continue;
        if (clock_age_ms(now, h->stop_ms[i]) >= EH_JUST_MS) h->stopped[i] = false;
        else if (mount_id == MOUNT_BROADCAST || mount_id == i + 1) just = true;
    }
    return just;
}

// A CMD_JOG's payload, from connection `from` of kind src: may it go on?
static inline uint8_t eh_jog(EstopHold *h, uint8_t mount_id, const uint8_t *p, uint16_t n,
                             uint8_t src, uint32_t from, uint32_t now) {
    if (src == MC_SRC_PC && n >= MC_JOG_LEN && p[10] == MC_PAN_TILT) return EH_PASS;  // CV Track's
    const bool moves = jog_moves(p, n);
    EstopStick *s = nullptr, *last = &h->stick[0];
    for (EstopStick &k : h->stick) {
        if (k.known && k.src == src && k.from == from) { s = &k; break; }
        // Whose place a new one takes: a free one, or the one that has said nothing for longest.
        if (last->known && (!k.known || clock_age_ms(now, k.at) > clock_age_ms(now, last->at))) last = &k;
    }
    if (!moves) {
        if (s) s->rests = true;
        return EH_PASS;
    }
    if (!s) {
        s  = last;
        *s = {};
        s->known = true;
        s->src   = src;
        s->from  = from;
    } else if (s->held && clock_age_ms(now, s->at) >= (s->rests ? EH_LET_GO_MS : EH_SILENT_MS)) {
        s->held = false;                       // it had been let go: this is a new push
    }
    s->at    = now;
    s->mount = mount_id;
    s->rests = false;
    if (!s->held) {
        if (!eh_just_stopped(h, mount_id, now)) return EH_PASS;
        s->held = true;
        s->told = false;
    }
    const bool first = !s->told;
    s->told = true;
    return first ? EH_DROP_FIRST : EH_DROP;
}
