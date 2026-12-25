#pragma once
/*
 * atem_tally.h — which inputs a Blackmagic ATEM switcher has on program and on
 * preview, and which of them each window of its multiviews shows, read from the
 * switcher itself over the network.
 *
 * It listens, and says what it has received.  It sends the switcher nothing else, so
 * it cannot switch anything.
 *
 * The switcher's own protocol, UDP port 9910, as docs.openswitcher.org describes it
 * and the Sofie project's client uses it:
 *
 *   hello   20 bytes to the switcher.  Its answer has a number in it: 2, there is
 *           room; 3, there is none (a switcher takes 5 to 8 devices, depending on the
 *           model); 4, start again.
 *   then    everything it knows, in many packets, and from there on whatever changes.
 *           Each packet has a number, and comes again until we have said we have it.
 *   TlSr    one of the things in them: for every source, whether it is on program and
 *           whether on preview.  Camera input 7 is source 7.
 *   MvPr    how a multiview is divided: each quarter of the picture is one large window
 *           or four small ones.
 *   MvIn    which source one of its windows shows.
 *   _MvC    how many windows it can have: 16, and any quarter can be divided; or 10.
 *
 * With 16, a window's number is its field in the picture, four to a row from the top
 * left, and a large one has the number of the first of its four fields: dividing one
 * quarter moves nothing in the others.  That is not in any manual, but plain to see in
 * what two 2 M/E Constellation HDs send (software 8.7 and 9.6, recorded by the Sofie
 * project).  With 10, windows 0 and 1 are the two large ones, preview and program
 * (Blackmagic's own SDK manual), and the small ones follow.
 *
 * Packets count in their order only.  "I have 40" tells the switcher that everything
 * up to 40 is here, so one that comes too early is left alone, and the switcher sends
 * again from the one that is missing.
 *
 * Nothing heard for five seconds: the connection is gone.  known() is false from then
 * on, and the screens show no border rather than an old one.
 *
 * Only the reasoning: the socket is the caller's.  tools/test_on_air.py runs it
 * against a simulated switcher, over a network that loses packets and mixes them up.
 */
#include <stdint.h>
#include <string.h>

#define ATEM_PORT          9910
#define ATEM_PACKET_MAX    2048     // its length field ends at 2047
#define ATEM_INPUTS         255     // the sources looked at: 1 to this
#define ATEM_NAME_LEN        41     // "ATEM 2 M/E Constellation HD", and the 0 at its end
#define ATEM_GONE_MS       5000UL
#define ATEM_HELLO_MS      1000UL   // to wait for an answer to the first hello; then longer
#define ATEM_HELLO_MAX_MS  5000UL
#define ATEM_FULL_MS      15000UL   // before asking again whether there is room
#define ATEM_MULTIVIEWS       4     // a 2 M/E Constellation HD has two, a 4 M/E four
#define ATEM_FIELDS          16     // of a multiview, four rows of four

enum : uint8_t {
    ATEM_OFF     = 0,               // no switcher set
    ATEM_CALLING = 1,               // no answer yet, or not any more
    ATEM_FULL    = 2,               // it answers, and has no room for another device
    ATEM_ON      = 3,
};

struct AtemMultiview {
    bool     told   = false;            // the switcher has said how it is divided
    uint8_t  layout = 0;                // four small windows: bit 0 top left, 1 top right,
                                        // 2 bottom left, 3 bottom right
    uint16_t window[ATEM_FIELDS] = {};  // the source in each window, as the switcher counts
};

class AtemTally {
public:
    // who: which of several switchers this is, handed back with everything it sends.
    typedef void (*Send)(uint8_t who, const uint8_t *p, uint16_t n);
    AtemTally(uint8_t who, Send send) : _who(who), _send(send) {}

    // Talk to the switcher, from the beginning.  seed: any number, another one after
    // every restart of the board, so that an answer to the board as it was is known.
    void start(uint32_t now, uint16_t seed) {
        _session = seed;
        _full    = false;
        _name[0] = 0;
        _wait_ms = ATEM_HELLO_MS;
        for (AtemMultiview &m : _mv) m = AtemMultiview();
        _mv_news++;
        _call(now);
    }
    void stop() { _state = ATEM_OFF; _known = false; }

    // Every pass of the loop.
    void poll(uint32_t now) {
        if (_state == ATEM_OFF) return;
        if (_state == ATEM_ON) {
            const bool silent = now - _heard_ms >= ATEM_GONE_MS;
            const bool stuck  = _ahead && now - _ahead_ms >= ATEM_GONE_MS;
            if (!silent && !stuck) return;
            _wait_ms = ATEM_HELLO_MS;
            _call(now);
        } else if (now - _called_ms >= _wait_ms) {
            if (!_answered) _full = false;          // it does not even say no any more
            _wait_ms = _wait_ms * 2 > ATEM_HELLO_MAX_MS ? ATEM_HELLO_MAX_MS : _wait_ms * 2;
            _call(now);
        }
    }

    // A packet from the switcher's address.
    void on_packet(const uint8_t *p, uint16_t n, uint32_t now) {
        if (_state == ATEM_OFF || n < 12 || n != (uint16_t)(((p[0] & 7) << 8) | p[1])) return;
        const uint8_t flags = p[0] >> 3;
        if (flags & HELLO) { _on_answer(p, n, now); return; }
        if (_state != ATEM_ON) return;              // from a connection that is over
        _heard_ms = now;
        if (!(flags & SAY_RECEIVED)) return;
        const uint16_t id   = _be16(p + 10) & 0x7FFF;           // 15 bits, then from 0 again
        const uint16_t step = (uint16_t)(id - _last) & 0x7FFF;
        if (step == 1) {
            _last  = id;
            _ahead = false;
            _read(p + 12, (uint16_t)(n - 12));
        } else if (step != 0 && step < 0x4000) {                // one before it is missing
            if (!_ahead) { _ahead = true; _ahead_ms = now; }
            return;
        }
        _received(p);                               // this one, or again for an old one
    }

    uint8_t state() const {
        return _state == ATEM_CALLING && _full ? (uint8_t)ATEM_FULL : _state;
    }
    // Does it say, now, what is on program and on preview?
    bool known() const { return _state == ATEM_ON && _known; }
    bool program(uint16_t input) const { return known() && _has(_pgm, input); }
    bool preview(uint16_t input) const { return known() && _has(_pvw, input); }
    // What it calls itself; empty until it has said so.
    const char *name() const { return _name; }

    // Its multiviews, as it last described them.
    uint8_t multiviews() const {
        uint8_t n = 0;
        while (n < ATEM_MULTIVIEWS && _mv[n].told) n++;
        return n;
    }
    // How multiview v is divided, and the source in each field of its picture.  A large
    // window's is in the first of its four fields, and the other three are 0.
    uint8_t multiview(uint8_t v, uint16_t shows[ATEM_FIELDS]) const {
        const AtemMultiview &m = _mv[v % ATEM_MULTIVIEWS];
        uint8_t large = 0, small = 2;
        for (uint8_t f = 0; f < ATEM_FIELDS; f++) {
            const bool divided = m.layout >> (f / 8 * 2 + f % 4 / 2) & 1;
            const bool first   = f % 2 == 0 && f / 4 % 2 == 0;
            shows[f] = 0;
            if (!divided && !first) continue;
            const uint8_t w = _windows == ATEM_FIELDS ? f : divided ? small++ : large++;
            if (w < ATEM_FIELDS) shows[f] = m.window[w];
        }
        return m.layout;
    }
    uint16_t multiview_news() const { return _mv_news; }        // another one after a change

private:
    enum : uint8_t { SAY_RECEIVED = 0x01, HELLO = 0x02 };       // the header's flags

    const uint8_t _who;
    Send     _send;
    uint8_t  _state = ATEM_OFF;
    bool     _known = false, _full = false, _answered = false, _ahead = false;
    uint16_t _major = 0, _minor = 0;                // of the protocol it speaks
    uint8_t  _windows = 0;                          // that a multiview can have
    uint16_t _mv_news = 0;
    uint16_t _session = 0, _first = 0, _last = 0;
    uint32_t _called_ms = 0, _wait_ms = ATEM_HELLO_MS, _heard_ms = 0, _ahead_ms = 0;
    uint8_t  _pgm[ATEM_INPUTS / 8 + 1] = {}, _pvw[ATEM_INPUTS / 8 + 1] = {};
    char     _name[ATEM_NAME_LEN] = {};
    AtemMultiview _mv[ATEM_MULTIVIEWS];

    static uint16_t _be16(const uint8_t *p) { return (uint16_t)((p[0] << 8) | p[1]); }
    static bool _has(const uint8_t *set, uint16_t i) {
        return i >= 1 && i <= ATEM_INPUTS && (set[i / 8] & (1u << (i % 8)));
    }

    void _call(uint32_t now) {
        // Below 0x8000: the switcher gives out the numbers above it.
        _session   = (uint16_t)((_session + 1) & 0x7FFF);
        _state     = ATEM_CALLING;
        _known     = false;
        _answered  = false;
        _called_ms = now;
        const uint8_t hello[20] = { 0x10, 20, (uint8_t)(_session >> 8), (uint8_t)_session,
                                    0, 0, 0, 0, 0, 0x3A, 0, 0,
                                    1, 0, 0, 0, 0, 0, 0, 0 };
        _send(_who, hello, sizeof(hello));
    }

    void _on_answer(const uint8_t *p, uint16_t n, uint32_t now) {
        if (n < 13 || _be16(p + 2) != _session) return;         // an answer to an earlier hello
        const uint8_t says = p[12];
        if (_state == ATEM_ON) {
            if (says == 4) _wait(now, ATEM_HELLO_MS);
            else if (_last == _first) _received(p);             // ours was lost: once more
            return;
        }
        _answered = true;
        _full     = says == 3;
        if (says != 2) { _wait(now, _full ? ATEM_FULL_MS : ATEM_HELLO_MS); return; }
        _state    = ATEM_ON;
        _first    = _last = _be16(p + 10) & 0x7FFF;
        _ahead    = false;
        _heard_ms = now;
        _received(p);
    }

    void _wait(uint32_t now, uint32_t ms) {
        _state     = ATEM_CALLING;
        _known     = false;
        _called_ms = now;
        _wait_ms   = ms;
    }

    // "I have everything up to _last", to the connection p came on.
    void _received(const uint8_t *p) {
        const uint8_t ack[12] = { 0x80, 12, p[2], p[3], (uint8_t)(_last >> 8), (uint8_t)_last,
                                  0, 0, 0, 0, 0, 0 };
        _send(_who, ack, sizeof(ack));
    }

    // What a packet holds: length (2, these 8 bytes included), 2 unused, a name of
    // four letters, and what goes with it.
    void _read(const uint8_t *d, uint16_t n) {
        while (n >= 8) {
            const uint16_t len = _be16(d);
            if (len < 8 || len > n) return;
            const uint8_t *what = d + 8;
            const uint16_t size = (uint16_t)(len - 8);
            if      (!memcmp(d + 4, "TlSr", 4)) _tally(what, size);
            else if (!memcmp(d + 4, "MvIn", 4)) _window(what, size);
            else if (!memcmp(d + 4, "MvPr", 4)) _layout(what, size);
            else if (!memcmp(d + 4, "_pin", 4)) _model(what, size);
            else if (!memcmp(d + 4, "_ver", 4)) _version(what, size);
            else if (!memcmp(d + 4, "_MvC", 4)) _capable(what, size);
            d += len;
            n  = (uint16_t)(n - len);
        }
    }

    // How many sources, then three bytes for each: which, and bit 0 for program,
    // bit 1 for preview.
    void _tally(const uint8_t *d, uint16_t n) {
        if (n < 2) return;
        const uint16_t count = _be16(d);
        if ((uint32_t)count * 3 + 2 > n) return;
        memset(_pgm, 0, sizeof(_pgm));
        memset(_pvw, 0, sizeof(_pvw));
        d += 2;
        for (uint16_t i = 0; i < count; i++, d += 3) {
            const uint16_t src = _be16(d);
            if (src < 1 || src > ATEM_INPUTS) continue;
            if (d[2] & 1) _pgm[src / 8] |= (uint8_t)(1u << (src % 8));
            if (d[2] & 2) _pvw[src / 8] |= (uint8_t)(1u << (src % 8));
        }
        _known = true;
    }

    void _version(const uint8_t *d, uint16_t n) {
        if (n < 4) return;
        _major = _be16(d);
        _minor = _be16(d + 2);
    }
    bool _since(uint16_t minor) const { return _major > 2 || (_major == 2 && _minor >= minor); }

    // The number of windows is in front since protocol 2.30, behind another one before.
    void _capable(const uint8_t *d, uint16_t n) {
        const uint8_t at = _since(30) ? 0 : 1;
        if (n > at) _windows = d[at];
    }

    // Which multiview, and its layout: since 2.28, software 8.0, a bit for each quarter.
    void _layout(const uint8_t *d, uint16_t n) {
        if (n < 2 || d[0] >= ATEM_MULTIVIEWS || !_since(28)) return;
        AtemMultiview &m = _mv[d[0]];
        if (m.told && m.layout == (d[1] & 0x0F)) return;
        m.told   = true;
        m.layout = d[1] & 0x0F;
        _mv_news++;
    }

    // Which multiview, which of its windows, and the source(2) there.
    void _window(const uint8_t *d, uint16_t n) {
        if (n < 4 || d[0] >= ATEM_MULTIVIEWS || d[1] >= ATEM_FIELDS) return;
        uint16_t &shows = _mv[d[0]].window[d[1]];
        if (shows == _be16(d + 2)) return;
        shows = _be16(d + 2);
        _mv_news++;
    }

    void _model(const uint8_t *d, uint16_t n) {
        uint8_t i = 0;
        while (i < n && i < ATEM_NAME_LEN - 1 && d[i] >= 0x20 && d[i] < 0x7F) {
            _name[i] = (char)d[i];
            i++;
        }
        _name[i] = 0;
    }
};
