#pragma once
/*
 * on_air.h — which cameras are on air and which are on preview: the red and the green
 * borders on every screen.
 *
 * At each location (locations.h) the hub knows it from one of two places:
 *   the switcher itself, a Blackmagic ATEM, once its address is set (atem_tally.h);
 *   without one, whatever tells it over OSC: Companion, a tally server.
 * It passes it on to the PC app, the web app, its own display and the mounts' round
 * screens, at every change and again every few seconds.  A screen that has not heard
 * for a while shows nothing: no border is better than an old one.
 *
 * The marks go by camera number, so they are the same for every location, and a camera
 * two switchers have is on air when it is on air at either.
 *
 * Layout, big-endian:
 *   marks   (CMD_ON_AIR; DISP_MSG_ON_AIR; behind the time in the hub's own CMD_PING)
 *           who says so (ONAIR_, one or more), program(4), preview(4).  Bit 0 is camera 1.
 */
#include <stdint.h>
#include <string.h>
#include "atem_tally.h"
#include "clock_age.h"
#include "locations.h"

// Who says what is on air.  With more than one location it can be more than one.
#define ONAIR_NOBODY    0           // nobody: no borders anywhere
#define ONAIR_ATEM      1
#define ONAIR_OSC       2
#define ONAIR_TEST      4

// What a camera is
#define ONAIR_OFF       0
#define ONAIR_PREVIEW   1           // green
#define ONAIR_PROGRAM   2           // red

#define ONAIR_MARKS_LEN    9
#define PING_MARKS_LEN    (4 + ONAIR_MARKS_LEN)     // the hub's CMD_PING: the time, the marks
#define ONAIR_AGAIN_MS  5000UL      // said again this often
#define ONAIR_OLD_MS   15000UL      // not heard for this long: no borders
#define ONAIR_GAP_MS      40UL      // changes closer together than this go as one
#define ONAIR_TEST_MS   1000UL      // each step of the test

struct OnAirMarks {
    uint8_t  from    = ONAIR_NOBODY;
    uint32_t program = 0;
    uint32_t preview = 0;

    bool same(const OnAirMarks &o) const {
        return from == o.from && program == o.program && preview == o.preview;
    }
    // On program and on preview at once is on air: a camera in the middle of a mix.
    uint8_t of(uint8_t cam) const {
        if (cam < 1 || cam > 32) return ONAIR_OFF;
        const uint32_t bit = 1UL << (cam - 1);
        return (program & bit) ? ONAIR_PROGRAM : (preview & bit) ? ONAIR_PREVIEW : ONAIR_OFF;
    }
    void pack(uint8_t out[ONAIR_MARKS_LEN]) const {
        out[0] = from;
        for (int i = 0; i < 4; i++) {
            out[1 + i] = (uint8_t)(program >> (24 - 8 * i));
            out[5 + i] = (uint8_t)(preview >> (24 - 8 * i));
        }
    }
};

// What a screen last heard.
struct OnAirHeard {
    OnAirMarks marks;
    uint32_t   at = 0;

    void hear(const uint8_t *p, uint16_t n, uint32_t now) {
        if (n < ONAIR_MARKS_LEN) return;
        marks.from    = p[0];
        marks.program = marks.preview = 0;
        for (int i = 0; i < 4; i++) {
            marks.program = (marks.program << 8) | p[1 + i];
            marks.preview = (marks.preview << 8) | p[5 + i];
        }
        at = now;
    }
    // Somebody says, and has said it lately.  What is too old is forgotten, or weeks later
    // it would be new again, when the clock has come round.
    bool known(uint32_t now) {
        if (clock_silent(now, at, ONAIR_OLD_MS - 1)) marks.from = ONAIR_NOBODY;
        return marks.from != ONAIR_NOBODY;
    }
    uint8_t of(uint8_t cam, uint32_t now) {
        return known(now) ? marks.of(cam) : ONAIR_OFF;
    }
};

// The hub's side.
class OnAir {
public:
    Location   loc[LOC_MAX];
    OnAirMarks marks;                   // as they were last sent

    OnAir() { loc[0].first(); }

    bool    is(uint8_t i) const { return i < LOC_MAX && loc[i].used; }
    // The locations there are, bit 0 for number 0.
    uint8_t there() const {
        uint8_t m = 0;
        for (uint8_t i = 0; i < LOC_MAX; i++) if (loc[i].used) m |= (uint8_t)(1u << i);
        return m;
    }
    // Who says what is on air at one: ONAIR_, as of the last step().
    uint8_t who(uint8_t i) const { return i < LOC_MAX ? _who[i] : ONAIR_NOBODY; }

    // Whose switcher is asked for location i: two can share one, and it is asked once.
    uint8_t asks(uint8_t i) const {
        for (uint8_t k = 0; k < i; k++)
            if (!memcmp(loc[k].ip, loc[i].ip, 4)) return k;
        return i;
    }

    // The settings of location i.  False if they make no sense, and then nothing has
    // changed.
    bool set(uint8_t i, const uint8_t *p, uint16_t n) {
        Location l;
        if (i >= LOC_MAX || !l.unpack(p, n)) return false;
        _osc_cams &= ~(loc[i].cams() | l.cams());    // now the switcher says, or OSC anew
        loc[i] = l;
        return true;
    }
    // Not the last one.
    bool remove(uint8_t i) {
        if (!is(i) || there() == (1u << i)) return false;
        _osc_cams &= ~loc[i].cams();
        loc[i] = Location();
        return true;
    }

    // From OSC: one camera, ONAIR_OFF, _PREVIEW or _PROGRAM.  False: not taken, a
    // switcher is asked about it.
    bool osc_camera(uint8_t cam, int what) {
        if (cam < 1 || cam > LOC_CAM_MAX) return false;
        const uint32_t bit = 1UL << (cam - 1);
        if (_asked() & bit) return false;
        _osc.program = what == ONAIR_PROGRAM ? _osc.program | bit : _osc.program & ~bit;
        _osc.preview = what == ONAIR_PREVIEW ? _osc.preview | bit : _osc.preview & ~bit;
        _osc_cams   |= bit;
        return true;
    }
    // From OSC: all the inputs of location i's switcher that are on program, or on
    // preview.
    bool osc_inputs(uint8_t i, bool program, const int *in, int n) {
        if (!is(i) || loc[i].has_switcher()) return false;
        uint32_t here = 0, on = 0;
        for (int c = 0; c < LOC_CAMS; c++) {
            if (!loc[i].input[c]) continue;
            here |= loc[i].mark(c);
            for (int k = 0; k < n; k++)
                if (in[k] == loc[i].input[c]) on |= loc[i].mark(c);
        }
        uint32_t &side = program ? _osc.program : _osc.preview;
        side       = (side & ~here) | on;
        _osc_cams |= here;
        return true;
    }

    // Location i's cameras one after the other, to see the borders without a switcher.
    // Not while anybody says what really is on air there.
    bool test(uint8_t i, uint32_t now) {
        if (!is(i) || !loc[i].cams() || (_who[i] & (ONAIR_ATEM | ONAIR_OSC))) return false;
        _testing = true;
        _test    = i;
        _test_ms = now;
        return true;
    }

    // Every pass of the loop, with the switchers of the four locations.  True: the marks
    // are due, at a change or again.
    bool step(uint32_t now, const AtemTally *atem) {
        const OnAirMarks m     = _now(now, atem);
        const uint32_t   since = now - _sent_ms;
        if (m.same(marks) ? m.from == ONAIR_NOBODY || since < ONAIR_AGAIN_MS
                          : _sent && since < ONAIR_GAP_MS) return false;
        marks    = m;
        _sent    = true;
        _sent_ms = now;
        return true;
    }
    // Somebody has just connected, who does not know yet.
    void again(uint32_t now) { _sent_ms = now - ONAIR_AGAIN_MS; }

    // CMD_LOCATION about location i.  Returns its length.
    uint16_t report(uint8_t i, const AtemTally *atem,
                    uint8_t out[LOC_REPORT_HEAD + ATEM_NAME_LEN + LOC_SETTINGS_MAX]) const {
        const AtemTally &a = atem[asks(i)];
        out[0] = i;
        out[1] = there();
        out[2] = loc[i].saved;
        out[3] = loc[i].has_switcher() ? a.state() : (uint8_t)ATEM_OFF;
        out[4] = _who[i];
        const uint8_t n = loc[i].has_switcher() ? (uint8_t)strlen(a.name()) : 0;
        out[5] = n;
        memcpy(out + LOC_REPORT_HEAD, a.name(), n);
        return (uint16_t)(LOC_REPORT_HEAD + n + loc[i].pack(out + LOC_REPORT_HEAD + n));
    }

private:
    OnAirMarks _osc;
    uint32_t   _osc_cams = 0;           // the cameras OSC has spoken about
    uint8_t    _who[LOC_MAX] = {};
    bool       _sent = false, _testing = false;
    uint8_t    _test = 0;
    uint32_t   _test_ms = 0, _sent_ms = 0;

    // The cameras a switcher is asked about.
    uint32_t _asked() const {
        uint32_t m = 0;
        for (const Location &l : loc)
            for (int c = 0; l.used && l.has_switcher() && c < LOC_CAMS; c++)
                if (l.input[c]) m |= l.mark(c);
        return m;
    }

    OnAirMarks _now(uint32_t now, const AtemTally *atem) {
        OnAirMarks     m;
        const uint32_t told = _osc_cams & ~_asked();
        for (uint8_t i = 0; i < LOC_MAX; i++) {
            const Location &l = loc[i];
            _who[i] = l.used && (told & l.cams()) ? ONAIR_OSC : ONAIR_NOBODY;
            if (!l.used || !l.has_switcher()) continue;
            const AtemTally &a = atem[asks(i)];
            if (!a.known()) continue;
            _who[i] |= ONAIR_ATEM;
            for (int c = 0; c < LOC_CAMS; c++) {
                if (a.program(l.input[c])) m.program |= l.mark(c);
                if (a.preview(l.input[c])) m.preview |= l.mark(c);
            }
        }
        m.program |= _osc.program & told;
        m.preview |= _osc.preview & told;
        if (told) m.from = ONAIR_OSC;
        if (_testing) _step_test(now, m);
        for (uint8_t w : _who) m.from |= w;
        return m;
    }

    void _step_test(uint32_t now, OnAirMarks &m) {
        const Location &l = loc[_test];
        uint32_t bits[LOC_CAMS];
        uint32_t n = 0;
        for (int c = 0; c < LOC_CAMS; c++) if (l.cam[c]) bits[n++] = l.mark(c);
        const uint32_t k = (now - _test_ms) / ONAIR_TEST_MS;
        if (!l.used || !n || k > n || _who[_test]) { _testing = false; return; }
        if (k)     m.program |= bits[k - 1];
        if (k < n) m.preview |= bits[k];
        _who[_test] = ONAIR_TEST;
    }
};
