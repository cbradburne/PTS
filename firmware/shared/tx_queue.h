// tx_queue.h — the frames waiting for the hub's own radio, and which goes next.
//
// The hub lets one ESP-NOW send out at a time (ESPNOW_TX_INFLIGHT_CAP), so a
// frame that comes while one is out waits here. Four kinds, in this order:
//   E-STOP;
//   what an operator or a tracker sends;
//   housekeeping: the polls and pings that nobody is waiting for;
//   bulk: a mount's new firmware, which has all the time there is.
// Within a kind the oldest goes first, so a mount gets its commands in the
// order they were given.
//
// It was one ring, and an operator's frame went in at the front of it so as
// not to wait behind fifty pings. Two of them waiting together then went out
// newest first: a recall ahead of the tracker's last jog, which arrived a
// moment later and cancelled it; a stick's stop ahead of its last move, so the
// mount ran on until its watchdog.
//
// Two more rules follow from going in order:
//   - A jog takes the place of the last one waiting for the same mount and the
//     same axes, if nothing else for that mount has been queued since. On a
//     slow radio the mount gets the newest speed, not half a second of old
//     ones, and a stick's stop waits behind one move at most. A stop never
//     takes the place of a move: the move is what ends a run or a recall.
//   - An E-STOP throws out the moves waiting for its mount. They were asked for
//     before it, and arriving after it they would set the mount going again.
//
// Full, the oldest of the least important kind gives way, and a frame less
// important than everything waiting is itself turned away.
//
// Pure C++, no Arduino: tools/test_hub_tx_queue.py compiles it here. One task
// only, the sketch's loop.
#pragma once
#include <stdint.h>
#include <string.h>
#include "protocol.h"
#include "pos_run.h"         // jog_moves()
#include "multicam_hold.h"   // mc_move_why(): the commands that move a camera

enum : uint8_t { TXQ_STOP = 0, TXQ_OPERATOR, TXQ_HOUSEKEEPING, TXQ_BULK };

// A whole frame, as build_packet() lays it out: AA 55 LEN MOUNT SEQ SEQ CMD,
// the payload, the CRC.
static inline uint8_t        txq_cmd(const uint8_t *raw)     { return raw[6]; }
static inline const uint8_t *txq_payload(const uint8_t *raw) { return raw + 7; }
static inline uint16_t       txq_payload_len(const uint8_t *raw) {
    return raw[2] > 4 ? (uint16_t)(raw[2] - 4) : 0;
}

// Would this frame set its mount moving?
static inline bool txq_sets_moving(const uint8_t *raw) {
    const uint8_t cmd = txq_cmd(raw);
    if (cmd == CMD_E_STOP || cmd == CMD_STOP_RUN) return false;
    return mc_move_why(cmd, txq_payload(raw), txq_payload_len(raw)) != 0;
}

template <unsigned DEPTH, unsigned MAXLEN>
struct TxQueue {
    struct Frame {
        uint32_t since;             // when it began to wait
        uint32_t turn;              // its place among its kind: lower goes first
        uint16_t len;
        uint8_t  idx;               // which mount, from 0
        uint8_t  kind;              // TXQ_
        uint8_t  refusals;          // times the radio would not take it
        bool     waiting;
        uint8_t  data[MAXLEN];
    };
    Frame    f[DEPTH];
    uint32_t turns;

    // Which goes next, or -1. skip: bit i for mount i, passed over (the radio
    // has just refused it).
    int next(uint32_t skip = 0) const {
        int best = -1;
        for (unsigned i = 0; i < DEPTH; i++) {
            if (!f[i].waiting || (skip & (1UL << f[i].idx))) continue;
            if (best < 0 || _before(f[i], f[best])) best = (int)i;
        }
        return best;
    }

    // A frame to send. True if one was lost for want of room, this or another.
    bool push(uint8_t idx, uint8_t kind, const uint8_t *raw, uint16_t len, uint32_t now) {
        if (len > MAXLEN) return true;
        if (kind == TXQ_STOP) {
            for (unsigned i = 0; i < DEPTH; i++)
                if (f[i].waiting && f[i].idx == idx && txq_sets_moving(f[i].data))
                    f[i].waiting = false;
        } else if (_newer_jog(idx, raw, len)) {
            return false;
        }
        int  slot = -1;
        bool lost = false;
        for (unsigned i = 0; i < DEPTH && slot < 0; i++)
            if (!f[i].waiting) slot = (int)i;
        if (slot < 0) {
            lost = true;
            slot = 0;
            for (unsigned i = 1; i < DEPTH; i++)
                if (f[i].kind > f[slot].kind ||
                    (f[i].kind == f[slot].kind && _before(f[i], f[slot]))) slot = (int)i;
            if (f[slot].kind < kind) return true;
        }
        Frame &w   = f[slot];
        w.since    = now;
        w.turn     = turns++;
        w.len      = len;
        w.idx      = idx;
        w.kind     = kind;
        w.refusals = 0;
        w.waiting  = true;
        memcpy(w.data, raw, len);
        return lost;
    }

    // It went.
    void sent(int i) { f[i].waiting = false; }

    // The radio would not take it. An operator's command keeps its place for
    // one more try; a poll will come round again by itself, and a piece of firmware
    // is asked for again.
    void refused(int i) {
        if (f[i].kind >= TXQ_HOUSEKEEPING || ++f[i].refusals >= 2) f[i].waiting = false;
    }

    static bool _before(const Frame &a, const Frame &b) {
        if (a.kind != b.kind) return a.kind < b.kind;
        return (int32_t)(a.turn - b.turn) < 0;
    }

    // A jog put in place of the one it supersedes, if there is one: the last
    // thing waiting for this mount. It keeps that one's place and its wait, or
    // a steady stream on a stuck radio would never be overdue.
    bool _newer_jog(uint8_t idx, const uint8_t *raw, uint16_t len) {
        if (txq_cmd(raw) != CMD_JOG) return false;
        int last = -1;
        for (unsigned i = 0; i < DEPTH; i++)
            if (f[i].waiting && f[i].idx == idx && f[i].kind == TXQ_OPERATOR &&
                (last < 0 || _before(f[last], f[i]))) last = (int)i;
        if (last < 0) return false;
        Frame &w = f[last];
        if (txq_cmd(w.data) != CMD_JOG || w.len != len) return false;
        const uint8_t *was = txq_payload(w.data), *now = txq_payload(raw);
        const uint16_t n   = txq_payload_len(raw);
        if (n > 10 && was[10] != now[10]) return false;            // other axes
        if (jog_moves(was, n) && !jog_moves(now, n)) return false; // the stop after it
        memcpy(w.data, raw, len);
        w.refusals = 0;
        return true;
    }
};
