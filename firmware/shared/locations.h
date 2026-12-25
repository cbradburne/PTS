#pragma once
/*
 * locations.h — the places one system has cameras in: a concert hall, its foyer.
 *
 * A location has a name, a switcher of its own and up to five cameras, each on one of
 * that switcher's inputs.  The hub keeps them.  A screen (the PC app, a phone, the
 * hub's display, the multicam tracker) is told once which location it is at, and takes
 * the rest from here: which cameras it shows, their borders (on_air.h), and which
 * window of the switcher's multiview is which camera.
 *
 * Locations are numbered 0 to 3 and keep their number, because the screens remember it.
 * One that is removed leaves a gap: no screen ever finds itself at another place.
 *
 * Layouts, big-endian:
 *   settings       the switcher's address(4), all zero for none; five cameras(1 each),
 *                  0 for an empty row; the input(2) of each, 0 for none; and the name
 *                  to the end.  The hub's memory holds the same bytes.
 *   CMD_LOCATION   to the hub: LOC_OP_; which one, for all but ASK; and the settings,
 *                  for SET.
 *                  From the hub, one for each location: which; which ones there are, bit
 *                  0 for number 0; whether anybody has set it up; its switcher (ATEM_);
 *                  who says what is on air there (ONAIR_); how long the switcher's name
 *                  is, and that name; and the settings.
 *   CMD_MULTIVIEW  from the hub, one for each multiview of a location's switcher: which
 *                  location; which multiview, from 0; how many it has; how the picture
 *                  is divided; and the source(2) in each of its 16 fields, four to a
 *                  row (atem_tally.h).
 */
#include <stdint.h>
#include <string.h>

#define LOC_MAX             4
#define LOC_CAMS            5           // the cameras one screen shows
#define LOC_CAM_MAX        20           // the highest camera number
#define LOC_NAME_LEN       16           // bytes, UTF-8
#define LOC_FIXED_LEN      19           // the settings without the name
#define LOC_SETTINGS_MAX  (LOC_FIXED_LEN + LOC_NAME_LEN)
#define LOC_REPORT_HEAD     6           // in front of the switcher's name
#define MULTIVIEW_LEN      36

#define LOC_OP_ASK          0
#define LOC_OP_SET          1
#define LOC_OP_REMOVE       2
#define LOC_OP_TEST         3           // its cameras in turn, green and then red
#define LOC_OP_MULTIVIEWS   4           // answered with CMD_MULTIVIEW

struct Location {
    bool     used  = false;
    bool     saved = false;             // somebody has set it up; until then it is a guess
    uint8_t  ip[4] = {};
    uint8_t  cam[LOC_CAMS]   = {};
    uint16_t input[LOC_CAMS] = {};
    char     name[LOC_NAME_LEN + 1] = {};

    // What a new hub starts with: camera 3 on input 3.
    void first() {
        *this = Location();
        used  = true;
        for (int i = 0; i < LOC_CAMS; i++) {
            cam[i]   = (uint8_t)(i + 1);
            input[i] = (uint16_t)(i + 1);
        }
    }

    bool     has_switcher() const { return ip[0] || ip[1] || ip[2] || ip[3]; }
    // Row i's camera in the marks: bit 0 is camera 1.
    uint32_t mark(int i) const { return cam[i] ? 1UL << (cam[i] - 1) : 0; }
    uint32_t cams() const {
        uint32_t m = 0;
        for (int i = 0; i < LOC_CAMS; i++) m |= mark(i);
        return m;
    }

    uint16_t pack(uint8_t out[LOC_SETTINGS_MAX]) const {
        memcpy(out, ip, 4);
        memcpy(out + 4, cam, LOC_CAMS);
        for (int i = 0; i < LOC_CAMS; i++) {
            out[9 + 2 * i]  = (uint8_t)(input[i] >> 8);
            out[10 + 2 * i] = (uint8_t)input[i];
        }
        const uint16_t n = (uint16_t)strlen(name);
        memcpy(out + LOC_FIXED_LEN, name, n);
        return (uint16_t)(LOC_FIXED_LEN + n);
    }
    // False if it makes no sense, and then nothing has changed.
    bool unpack(const uint8_t *p, uint16_t n) {
        if (n < LOC_FIXED_LEN || n > LOC_SETTINGS_MAX) return false;
        uint32_t seen = 0;
        for (int i = 0; i < LOC_CAMS; i++) {
            const uint8_t c = p[4 + i];
            if (c > LOC_CAM_MAX || (c && (seen & (1UL << c)))) return false;   // twice
            seen |= 1UL << c;
        }
        for (uint16_t i = LOC_FIXED_LEN; i < n; i++)
            if (p[i] < 0x20 || p[i] == 0x7F) return false;
        used = saved = true;
        memcpy(ip, p, 4);
        memcpy(cam, p + 4, LOC_CAMS);
        for (int i = 0; i < LOC_CAMS; i++)
            input[i] = (uint16_t)((p[9 + 2 * i] << 8) | p[10 + 2 * i]);
        memset(name, 0, sizeof(name));
        memcpy(name, p + LOC_FIXED_LEN, (size_t)(n - LOC_FIXED_LEN));
        return true;
    }
};
