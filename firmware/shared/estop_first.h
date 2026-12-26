#pragma once
/*
 * estop_first.h — on a mount, the E-STOP waits for nothing.
 *
 * What the radio hears waits in a queue for the round screen's loop, which also draws the
 * screen.  On 2026-12-26 a stray tap had opened the spirit level, which drew the whole
 * screen again and again: every pass took 100 ms, the queue was full, and the mount did
 * everything about a second late.  An E-STOP would have waited in that same queue.
 *
 * So the radio's own task passes an E-STOP on to the Teensy the moment it is heard,
 * whatever the loop is doing, and counts it.  Everything else that comes in carries the
 * count of its moment, and so does a run (the mount's own cycling of positions, or of a
 * look-at slide).  A move with an older count was asked for before the E-STOP: it is not
 * passed on any more, or it would set the mount going again.
 *
 * One of them can be on its way to the Teensy at that very moment.  Two tasks, one wire:
 *
 *     the radio's task     counts the E-STOP, then writes it
 *     the loop             looks at the count, writes the move, looks at the count again
 *
 * The wire takes one after the other.  If the move got in first, the E-STOP behind it stops
 * it.  If the E-STOP got in first it had been counted before that, so the loop's second look
 * sees it, and another E-STOP goes after the move.
 *
 * Pure C++, no Arduino: tools/test_amoled_estop.py plays it with the round screen's own code.
 */
#include <stdint.h>
#include "protocol.h"
#include "tx_queue.h"        // txq_sets_moving(): the hub's own rule for a waiting move

// Is this a whole E-STOP, undamaged, for mount `me` or for all of them?  A frame from the
// hub is one packet, no more and no less.
static inline bool estop_frame(const uint8_t *d, int len, uint8_t me) {
    if (len < PACKET_MIN_SIZE || d[6] != CMD_E_STOP) return false;
    if (d[0] != PKT_START_1 || d[1] != PKT_START_2 || len != 3 + d[2] + 2) return false;
    if (d[3] != me && d[3] != MOUNT_BROADCAST) return false;
    return crc16(d + 2, (uint16_t)(1 + d[2])) == be16(d + 3 + d[2]);
}

// Passes a frame on to the Teensy, unless it is a move from before an E-STOP.  `then`: how
// many E-STOPs had been heard when it was asked for.  `heard`: how many by now, which the
// radio's task counts.  write(frame, n) and stop() talk to the Teensy.
template <class Write, class Stop>
static inline void estop_pass_on(const uint8_t *frame, uint16_t n, uint32_t then,
                                 const volatile uint32_t &heard, Write write, Stop stop) {
    const bool moves = txq_sets_moving(frame);
    if (moves && then != heard) return;
    write(frame, n);
    if (moves && then != heard) stop();
}
