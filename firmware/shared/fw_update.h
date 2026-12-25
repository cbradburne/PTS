#pragma once
/*
 * fw_update.h — a board takes new firmware over the link it already has.
 *
 * It used to take a cable: a round screen unplugged from its mount, a satellite
 * down off its shelf.  Now the PC app sends the new firmware the way it sends
 * everything else, through the hub, and the board writes it beside the one it is
 * running.  Nothing about the board changes until all of it has arrived and has
 * been checked, so an update that is cut short costs nothing.
 *
 *   ASK      The board says what it is, and gives a number to sign with.
 *   BEGIN    What is coming: which firmware, how long, its fingerprint, signed
 *            with the rig's password.  Refused here if anything is wrong with it,
 *            before a byte of the board's flash is touched.
 *   DATA     Blocks of 4096 bytes, one after the other, each in 18 pieces that fit
 *            one radio frame.  The board writes a block when it has all of it,
 *            reads it back, and asks for the next.
 *   READY    All of it is here, and the fingerprint is right.  Still nothing has
 *            changed.
 *   GO       Restart on it.  Refused while the mount is moving.
 *   ON TRIAL The new firmware is running and the old one is still there.  The app
 *            says CONFIRM when it hears from it; or a minute in touch with its base
 *            is proof enough.  Three minutes without that, a crash or a power cut
 *            in between, and the board is back on the old one by itself: an update
 *            cannot leave a mount that has to be fetched down.
 *
 * The mount goes on working while the pieces come in: they take their turn behind
 * everything an operator sends, and writing a block holds the board up for about a
 * twentieth of a second.
 *
 * Every word is answered with a STATE: which block is wanted, which pieces of it are
 * here.  So a lost piece is sent again on its own, and a lost answer is asked for.
 *
 * A mount's Teensy has no radio.  Its firmware goes to the round screen in front of it,
 * with target 1, and from there over the wire between the two (fw_relay.h).
 *
 * This file is only the reasoning, without anything of the board in it: FwBoard is
 * what the board does for it (fw_esp_update.h, fw_teensy.h).  tools/test_fw_update.py
 * runs it on a computer against the app's own sender, over a link that loses things.
 *
 * Layouts, big-endian:
 *   CTRL   op, target, session(2)
 *     BEGIN also: kind, version(2), size(4), sha256(32), tag(16)
 *   DATA   target, session(2), block(2), piece, up to 228 bytes
 *   STATE  target, session(2), state, why, block(2), pieces(4), kind, number(8)
 *   tag    the first 16 bytes of HMAC-SHA256(key, number, target, kind, version, size, sha256)
 */
#include <stdint.h>
#include <string.h>
#include "clock_age.h"
#include "sha256.h"

#define FW_OP_ASK      1
#define FW_OP_BEGIN    2
#define FW_OP_POLL     3
#define FW_OP_GO       4
#define FW_OP_CONFIRM  5
#define FW_OP_CANCEL   6

// STATE's state
#define FW_ST_IDLE        0
#define FW_ST_TAKING      1    // pieces are coming in
#define FW_ST_READY       2    // all here and checked: waits for GO
#define FW_ST_RESTARTING  3    // about to restart on it
#define FW_ST_ON_TRIAL    4    // the new firmware, not proven yet

// STATE's why: what stood in the way of the last thing asked, 0 for nothing
#define FW_WHY_OK          0
#define FW_WHY_BUSY        1   // another app is sending it one
#define FW_WHY_NOT_NOW     2   // somebody is at its screen (SETUP, camera pairing)
#define FW_WHY_MOVING      3   // it does not restart in the middle of a move
#define FW_WHY_KIND        4   // firmware for another kind of board
#define FW_WHY_SIZE        5   // it does not fit
#define FW_WHY_KEY         6   // signed with another password
#define FW_WHY_FLASH       7   // the board could not write it
#define FW_WHY_DAMAGED     8   // all here, but it is not what BEGIN promised
#define FW_WHY_SILENCE     9   // nothing came for a minute
#define FW_WHY_ON_TRIAL   10   // still proving the last one
#define FW_WHY_CANCELLED  11
#define FW_WHY_NO_TARGET  12   // it cannot pass firmware on to what was named
#define FW_WHY_PLACE      13   // linked for the other place in the flash (a Teensy)

#define FW_TARGET_SELF     0
#define FW_TARGET_TEENSY   1   // to a mount's round screen: for the Teensy behind it

#define FW_CTRL_LEN        4
#define FW_BEGIN_LEN      59
#define FW_DATA_HDR        6
#define FW_STATE_LEN      20
#define FW_PIECE         228   // a frame of 243 bytes; ESP-NOW takes 250
#define FW_BLOCK        4096   // one sector of flash
#define FW_NUMBER_LEN      8
#define FW_TAG_LEN        16

#define FW_KEY_SALT    "PTS firmware 1"
#define FW_KEY_ROUNDS  4096

#define FW_SILENCE_MS       60000UL   // the sender is gone
#define FW_TAKEOVER_MS       5000UL   // quiet for this long, another app may begin
#define FW_PROVEN_MS        60000UL   // in touch with its base for this long
#define FW_TRIAL_MS        180000UL   // to become proven in
#define FW_GO_DELAY_MS        300UL   // so that the last STATE still leaves the board

// How many pieces a block of n bytes comes in.
static inline uint8_t fw_pieces(uint32_t n) { return (uint8_t)((n + FW_PIECE - 1) / FW_PIECE); }

// Is a BEGIN from somebody who has the rig's password?
class FwKey {
public:
    // password: AP_PASSWORD, the same on every board and in the app.  Null: whoever passed
    // it on has looked already (a Teensy, behind its round screen).
    explicit FwKey(const char *password) : _password(password) {}

    // number: the one this board gave to sign with.
    bool signs(const uint8_t *begin, const uint8_t number[FW_NUMBER_LEN]) {
        if (!_password) return true;
        if (!_have_key) {                       // a fifth of a second, so only if needed
            pbkdf2_sha256(_password, FW_KEY_SALT, FW_KEY_ROUNDS, _key);
            _have_key = true;
        }
        HmacSha256 m(_key, sizeof(_key));
        m.add(number, FW_NUMBER_LEN);
        m.add(begin + 1, 1);                    // target
        m.add(begin + 4, 39);                   // kind, version, size, sha256
        uint8_t want[32];
        m.done(want);
        uint8_t diff = 0;
        for (int i = 0; i < FW_TAG_LEN; i++) diff |= (uint8_t)(want[i] ^ begin[43 + i]);
        return diff == 0;
    }

private:
    const char *_password;
    uint8_t     _key[32] = {};
    bool        _have_key = false;
};

// What the board does for it.  Called from the loop only, as FwUpdate itself is.
struct FwBoard {
    virtual uint8_t  why_not_begin() = 0;      // FW_WHY_: is anything in the way of one?
    virtual uint8_t  why_not_go() = 0;         // FW_WHY_: may it restart this moment?
    virtual uint32_t room() = 0;               // bytes there are for a firmware, 0 if none
    virtual uint8_t *begin(uint32_t size) = 0; // FW_BLOCK bytes to collect a block in; or null
    virtual bool     write(uint32_t at, const uint8_t *p, uint32_t n) = 0;  // and read back
    virtual uint8_t  finish() = 0;             // all written.  FW_WHY_: is it a whole image?
    virtual uint8_t  arm() = 0;                // start with it next time, on trial.  FW_WHY_
    virtual void     drop() = 0;               // forget it, and give the buffer back
    virtual void     restart() = 0;
    virtual void     keep() = 0;               // proven: this one stays
    virtual void     go_back() = 0;            // not proven: restart on the one before.
                                               // Returns only if there is none, with this kept
    virtual void     number(uint8_t out[FW_NUMBER_LEN]) = 0;   // never the same twice
    virtual void     say(const uint8_t *state, uint8_t len) = 0;       // a CMD_FW_STATE
    virtual ~FwBoard() {}
};

class FwUpdate {
public:
    // password: see FwKey.
    // mark: what every image of this firmware has in it, "PTSFW1|amoled|".
    FwUpdate(FwBoard &board, uint8_t kind, const char *password, const char *mark)
        : _b(board), _kind(kind), _key(password), _mark(mark) {}

    // At start.  on_trial: this firmware runs for the first time (the bootloader
    // knows).
    void start(bool on_trial, uint32_t now) {
        _state    = on_trial ? FW_ST_ON_TRIAL : FW_ST_IDLE;
        _since_ms = now;
        _touch_ms = 0;
        _b.number(_number);
    }

    bool    on_trial() const { return _state == FW_ST_ON_TRIAL; }
    bool    taking()   const { return _state == FW_ST_TAKING; }
    uint8_t state()    const { return _state; }
    // How far, 0 to 100, for the board's own screen.
    uint8_t percent() const {
        if (_state == FW_ST_READY || _state == FW_ST_RESTARTING) return 100;
        if (_state != FW_ST_TAKING || !_size) return 0;
        return (uint8_t)((uint64_t)_block * FW_BLOCK * 100 / _size);
    }

    void on_ctrl(const uint8_t *p, uint8_t n, uint32_t now) {
        if (n < FW_CTRL_LEN) return;
        const uint8_t  op = p[0];
        const uint16_t session = (uint16_t)((p[2] << 8) | p[3]);
        if (p[1] != FW_TARGET_SELF) { _answer(FW_WHY_NO_TARGET, now, p[1]); return; }
        const bool ours = session == _session;
        switch (op) {
            case FW_OP_ASK:
                _answer(_begin_allowed(now), now);
                return;
            case FW_OP_BEGIN:
                if (n >= FW_BEGIN_LEN) _begin(p, session, now);
                return;
            case FW_OP_GO:
                if (_state == FW_ST_READY && ours) _go(now);
                else _answer(FW_WHY_OK, now);
                return;
            case FW_OP_CONFIRM:
                if (_state == FW_ST_ON_TRIAL) _proven();
                _answer(FW_WHY_OK, now);
                return;
            case FW_OP_CANCEL:
                if ((_state == FW_ST_TAKING || _state == FW_ST_READY) && ours)
                    _stop(FW_WHY_CANCELLED);
                _answer(_why, now);
                return;
            default:                                    // POLL, and whatever comes later
                if (_state == FW_ST_TAKING && ours) _heard_ms = now;
                _answer(_why, now);
                return;
        }
    }

    void on_data(const uint8_t *p, uint8_t n, uint32_t now) {
        if (n <= FW_DATA_HDR || p[0] != FW_TARGET_SELF) return;
        if (_state != FW_ST_TAKING || (uint16_t)((p[1] << 8) | p[2]) != _session) {
            _answer_at_most_every(now);            // the sender has missed something
            return;
        }
        _heard_ms = now;
        const uint16_t block = (uint16_t)((p[3] << 8) | p[4]);
        const uint8_t  piece = p[5];
        const uint8_t  len   = (uint8_t)(n - FW_DATA_HDR);
        const uint32_t here  = _block_len();
        const uint8_t  of    = fw_pieces(here);
        if (block != _block) { _answer_at_most_every(now); return; }
        const uint32_t at = (uint32_t)piece * FW_PIECE;
        if (piece >= of || len != (piece + 1 == of ? here - at : FW_PIECE)) return;
        const uint32_t bit = 1UL << piece;
        if (_pieces & bit) { _answer_at_most_every(now); return; }
        memcpy(_buf + at, p + FW_DATA_HDR, len);
        _pieces |= bit;
        const bool gap = piece > _last_piece + 1;
        _last_piece = piece;
        if (_pieces == (1UL << of) - 1) {
            _block_done(here);
            _answer(_why, now);
        } else if (gap || ++_quiet >= 4) {
            _answer(_why, now);
        }
    }

    // From the loop, every pass.  in_touch: the board hears whoever would send it
    // the next update.
    void poll(uint32_t now, bool in_touch) {
        if (_state == FW_ST_TAKING && clock_silent(now, _heard_ms, FW_SILENCE_MS)) {
            _stop(FW_WHY_SILENCE);
        } else if (_state == FW_ST_RESTARTING) {
            // From the first turn after its answer: arm() may have taken seconds.
            if (!_leaving) { _leaving = true; _since_ms = now; }
            else if (clock_silent(now, _since_ms, FW_GO_DELAY_MS)) _b.restart();
        } else if (_state == FW_ST_ON_TRIAL) {
            if (!in_touch) _touch_ms = 0;
            else if (!_touch_ms) _touch_ms = now ? now : 1;
            if (_touch_ms && clock_silent(now, _touch_ms, FW_PROVEN_MS)) _proven();
            // Not in the middle of a move: a hub on trial whose PC app was closed right
            // after the update may be driving a mount for somebody with a phone.
            else if (clock_silent(now, _since_ms, FW_TRIAL_MS) && _b.why_not_go() != FW_WHY_MOVING) {
                _b.go_back();
                _state = FW_ST_IDLE;               // still here: there is none to go back to
            }
        }
    }

private:
    FwBoard       &_b;
    const uint8_t  _kind;
    FwKey          _key;
    const char    *_mark;
    uint8_t  _state = FW_ST_IDLE;
    uint8_t  _why = FW_WHY_OK;
    uint8_t  _number[FW_NUMBER_LEN] = {};
    uint16_t _session = 0;
    uint32_t _size = 0;
    uint8_t  _sha[32] = {};
    Sha256   _sum;
    uint8_t *_buf = nullptr;
    uint16_t _block = 0;            // the one being collected
    uint32_t _pieces = 0;           // which pieces of it are here
    int      _last_piece = -1;
    uint8_t  _quiet = 0;            // pieces since the last STATE
    uint8_t  _mark_at = 0;          // how much of the mark the bytes so far end in
    bool     _mark_seen = false;
    uint32_t _heard_ms = 0;
    uint32_t _since_ms = 0;
    bool     _leaving = false;      // _since_ms is the start of FW_GO_DELAY_MS
    uint32_t _touch_ms = 0;
    uint32_t _said_ms = 0;

    uint32_t _block_len() const {
        const uint32_t at = (uint32_t)_block * FW_BLOCK;
        return _size - at < FW_BLOCK ? _size - at : FW_BLOCK;
    }

    uint8_t _begin_allowed(uint32_t now) {
        if (_state == FW_ST_ON_TRIAL)   return FW_WHY_ON_TRIAL;
        if (_state == FW_ST_RESTARTING) return FW_WHY_BUSY;
        if (_state == FW_ST_TAKING && !clock_silent(now, _heard_ms, FW_TAKEOVER_MS)) return FW_WHY_BUSY;
        return _b.why_not_begin();
    }

    void _begin(const uint8_t *p, uint16_t session, uint32_t now) {
        // The one that is running, sent again because its answer was lost.
        if ((_state == FW_ST_TAKING || _state == FW_ST_READY) && session == _session &&
                memcmp(p + 11, _sha, sizeof(_sha)) == 0) {
            _heard_ms = now;
            _answer(_why, now);
            return;
        }
        uint8_t why = _begin_allowed(now);
        const uint32_t size = ((uint32_t)p[7] << 24) | ((uint32_t)p[8] << 16) |
                              ((uint32_t)p[9] << 8) | p[10];
        if (!why && p[4] != _kind) why = FW_WHY_KIND;
        if (!why && (size == 0 || size > _b.room())) why = FW_WHY_SIZE;
        if (!why && !_key.signs(p, _number)) why = FW_WHY_KEY;
        if (why) { _answer(why, now); return; }
        _stop(FW_WHY_OK);
        _buf = _b.begin(size);
        if (!_buf) { _b.drop(); _answer(FW_WHY_FLASH, now); return; }
        _session    = session;
        _size       = size;
        memcpy(_sha, p + 11, sizeof(_sha));
        _sum.reset();
        _block      = 0;
        _pieces     = 0;
        _last_piece = -1;
        _mark_at    = 0;
        _mark_seen  = false;
        _heard_ms   = now;
        _state      = FW_ST_TAKING;
        _b.number(_number);             // that signature is used up
        _answer(FW_WHY_OK, now);
    }

    void _block_done(uint32_t n) {
        _sum.add(_buf, n);
        for (uint32_t i = 0; i < n && !_mark_seen; i++) {
            // The mark starts with a letter that comes only once in "PTSFW1|", so
            // a run that breaks can only begin again at this very byte.
            const char c = (char)_buf[i];
            if (c == _mark[_mark_at]) _mark_at++;
            else                      _mark_at = (c == _mark[0]) ? 1 : 0;
            if (!_mark[_mark_at]) _mark_seen = true;
        }
        if (!_b.write((uint32_t)_block * FW_BLOCK, _buf, n)) { _stop(FW_WHY_FLASH); return; }
        _block++;
        _pieces     = 0;
        _last_piece = -1;
        if ((uint32_t)_block * FW_BLOCK < _size) return;
        uint8_t sum[32];
        _sum.done(sum);
        if (memcmp(sum, _sha, sizeof(sum)) != 0) { _stop(FW_WHY_DAMAGED); return; }
        if (!_mark_seen)                         { _stop(FW_WHY_KIND);    return; }
        const uint8_t why = _b.finish();
        if (why)                                 { _stop(why);            return; }
        _state = FW_ST_READY;
    }

    void _go(uint32_t now) {
        uint8_t why = _b.why_not_go();
        if (why) { _answer(why, now); return; }
        why = _b.arm();
        if (why) { _stop(why); _answer(why, now); return; }
        _state   = FW_ST_RESTARTING;
        _leaving = false;
        _answer(FW_WHY_OK, now);
    }

    void _proven() {
        _b.keep();
        _state = FW_ST_IDLE;
        _why   = FW_WHY_OK;
    }

    // Back to how it was, saying why until the next one begins.
    void _stop(uint8_t why) {
        if (_state == FW_ST_TAKING || _state == FW_ST_READY) {
            _b.drop();
            _buf   = nullptr;
            _state = FW_ST_IDLE;
        }
        _why = why;
    }

    void _answer(uint8_t why, uint32_t now, uint8_t target = FW_TARGET_SELF) {
        uint8_t s[FW_STATE_LEN];
        s[0] = target;
        s[1] = (uint8_t)(_session >> 8);
        s[2] = (uint8_t)_session;
        s[3] = _state;
        s[4] = why;
        s[5] = (uint8_t)(_block >> 8);
        s[6] = (uint8_t)_block;
        for (int i = 0; i < 4; i++) s[7 + i] = (uint8_t)(_pieces >> (24 - 8 * i));
        s[11] = _kind;
        memcpy(s + 12, _number, FW_NUMBER_LEN);
        _quiet   = 0;
        _said_ms = now;
        _b.say(s, sizeof(s));
    }

    void _answer_at_most_every(uint32_t now) {
        if (clock_silent(now, _said_ms, 30)) _answer(_why, now);
    }
};
