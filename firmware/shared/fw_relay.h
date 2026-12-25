#pragma once
/*
 * fw_relay.h — a mount's round screen passes new firmware on to the Teensy behind it.
 *
 * The Teensy has no radio.  What the PC app sends it (fw_update.h, target 1) comes to the
 * round screen, and goes down the wire between the two from here.  The Teensy takes it and
 * answers for itself, so a piece that is lost on the wire is missed and sent again exactly
 * like one lost in the air.  The round screen's part is only this:
 *
 *   - It looks at who sent it.  The Teensy does not know the rig's password, so the number
 *     to sign with, in every STATE that goes out, is the round screen's own.
 *   - It sends one frame after the other, all in the order they came, no faster than the
 *     wire takes them, and leaves a third of the time for what else the mount is told.
 *   - It lets the Teensy restart only while the whole mount stands still.  Between two legs
 *     of a run the Teensy itself believes that it does.
 *
 * This file is only the reasoning, as fw_update.h is: FwRelayBoard is what the board does
 * for it.  tools/test_fw_relay.py runs it on a computer, between the app's own sender and
 * the Teensy's receiver.
 */
#include "fw_update.h"
#include "protocol.h"

#define FW_RELAY_FRAMES      10       // that can wait: the app has 8 pieces under way at once
#define FW_RELAY_AGAIN_MS 10000UL     // the same BEGIN comes again: its answer was lost
#define FW_RELAY_FRESH_MS  5000UL     // the Teensy's last word still stands

struct FwRelayBoard {
    virtual void    to_teensy(uint8_t cmd, const uint8_t *p, uint8_t n) = 0;
    virtual void    say(const uint8_t *state, uint8_t len) = 0;        // a CMD_FW_STATE
    virtual uint8_t why_not_go() = 0;       // FW_WHY_: may the Teensy restart this moment?
    virtual void    number(uint8_t out[FW_NUMBER_LEN]) = 0;            // never the same twice
    virtual ~FwRelayBoard() {}
};

class FwRelay {
public:
    FwRelay(FwRelayBoard &board, const char *password) : _b(board), _key(password) {}

    void start() { _b.number(_number); }

    // From the hub, for target 1.
    void on_ctrl(const uint8_t *p, uint8_t n, uint32_t now) {
        if (n < FW_CTRL_LEN) return;
        if (p[0] == FW_OP_BEGIN) {
            if (n < FW_BEGIN_LEN) return;
            if (!_have_begin || memcmp(p, _begin, FW_BEGIN_LEN) != 0) {
                if (!_key.signs(p, _number)) { _refuse(p, FW_WHY_KEY); return; }
                _b.number(_number);                      // that signature is used up
                memcpy(_begin, p, FW_BEGIN_LEN);
                _have_begin = true;
                _begin_ms   = now;
                _size = (uint32_t)p[7] << 24 | (uint32_t)p[8] << 16 | (uint32_t)p[9] << 8 | p[10];
            }
        } else if (p[0] == FW_OP_GO) {
            _not_go = _b.why_not_go();
            if (_not_go) {
                // How the Teensy stands, and on_state() adds why it stays that way.
                const uint8_t poll[FW_CTRL_LEN] = {FW_OP_POLL, FW_TARGET_SELF, p[2], p[3]};
                _add(CMD_FW_CTRL, poll, sizeof(poll));
                return;
            }
        }
        _add(CMD_FW_CTRL, p, n);
    }

    void on_data(const uint8_t *p, uint8_t n) {
        if (n > FW_DATA_HDR) _add(CMD_FW_DATA, p, n);
    }

    // From the Teensy: a CMD_FW_STATE.
    void on_state(const uint8_t *p, uint8_t n, uint32_t now) {
        if (n < FW_STATE_LEN) return;
        uint8_t s[FW_STATE_LEN];
        memcpy(s, p, sizeof(s));
        _state    = s[3];
        _block    = (uint16_t)(s[5] << 8 | s[6]);
        _heard    = true;
        _heard_ms = now;
        s[0] = FW_TARGET_TEENSY;
        if (_not_go && _state == FW_ST_READY) s[4] = _not_go;
        memcpy(s + 12, _number, FW_NUMBER_LEN);
        _b.say(s, sizeof(s));
    }

    // From the loop, every pass.
    void poll(uint32_t now) {
        // Stamps that have done their work are forgotten: weeks later they would look new.
        if (_have_begin && clock_silent(now, _begin_ms, FW_RELAY_AGAIN_MS)) _have_begin = false;
        if (_heard && clock_silent(now, _heard_ms, FW_RELAY_FRESH_MS))      _heard = false;
        if (_gap_ms && clock_silent(now, _sent_ms, _gap_ms))                _gap_ms = 0;
        if (_gap_ms || !_waiting) return;
        const Frame &f = _q[_first];
        _first = (uint8_t)((_first + 1) % FW_RELAY_FRAMES);
        _waiting--;
        _b.to_teensy(f.cmd, f.p, f.n);
        _sent_ms = now;
        // A byte takes the wire 0.087 ms, and a frame has nine of its own.
        _gap_ms = 2 + (uint32_t)(f.n + 9) / 8;
    }

    // How the Teensy's update stands, FW_ST_IDLE if it has not said so just now.
    uint8_t state() const { return _heard ? _state : FW_ST_IDLE; }
    bool    busy()  const {
        return state() == FW_ST_TAKING || state() == FW_ST_READY || state() == FW_ST_RESTARTING;
    }
    // How far, 0 to 100, or -1: this board has restarted since it began.
    int percent() const {
        if (_state != FW_ST_TAKING) return 100;
        return _size ? (int)((uint64_t)_block * FW_BLOCK * 100 / _size) : -1;
    }

private:
    struct Frame { uint8_t cmd, n, p[FW_DATA_HDR + FW_PIECE]; };

    FwRelayBoard &_b;
    FwKey    _key;
    uint8_t  _number[FW_NUMBER_LEN] = {};
    Frame    _q[FW_RELAY_FRAMES] = {};
    uint8_t  _first = 0, _waiting = 0;
    uint32_t _sent_ms = 0, _gap_ms = 0;
    uint8_t  _begin[FW_BEGIN_LEN] = {};         // the last one that was let through
    bool     _have_begin = false;
    uint32_t _begin_ms = 0;
    uint32_t _size = 0;
    uint8_t  _not_go = FW_WHY_OK;               // why the last GO was not passed on
    uint8_t  _state = FW_ST_IDLE;               // the Teensy's last word
    uint16_t _block = 0;
    bool     _heard = false;
    uint32_t _heard_ms = 0;

    void _add(uint8_t cmd, const uint8_t *p, uint8_t n) {
        if (_waiting == FW_RELAY_FRAMES || n > sizeof(Frame::p)) return;     // it is missed there
        Frame &f = _q[(_first + _waiting++) % FW_RELAY_FRAMES];
        f.cmd = cmd;
        f.n   = n;
        memcpy(f.p, p, n);
        f.p[cmd == CMD_FW_DATA ? 0 : 1] = FW_TARGET_SELF;        // to the Teensy it is its own
    }

    void _refuse(const uint8_t *p, uint8_t why) {
        uint8_t s[FW_STATE_LEN] = {FW_TARGET_TEENSY, p[2], p[3], state(), why};
        memcpy(s + 12, _number, FW_NUMBER_LEN);
        _b.say(s, sizeof(s));
    }
};
