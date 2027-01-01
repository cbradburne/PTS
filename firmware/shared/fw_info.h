#pragma once
/*
 * fw_info.h — which firmware this is, said by the board itself.
 *
 * Until now nobody could tell what a board was running.  Five mounts of two
 * boards each, satellites, a hub and a display are flashed from three computers
 * over weeks, and "is cam3 on the fix?" was answered from memory, or by looking
 * for a line in the log that only the newer firmware writes.
 *
 * Two things carry the answer:
 *
 *   The RECORD, HEALTH_FW_LEN bytes at the end of every CMD_HEALTH, so it comes
 *   from every board every ten seconds and needs no question, no new packet and
 *   no change to anything that relays it.  Readers from before it take the first
 *   24 bytes and never see it.
 *
 *   The MARK, a line of text inside the image itself, which the board also
 *   prints when it starts.  It says what a file is before it goes on a board.
 *
 * Pure C++, no Arduino: tools/test_fw_versions.py compiles it here.
 */
#include <stdint.h>
#include <string.h>
#include "protocol.h"
#include "fw_versions.h"

// Which firmware, on the wire: the PC app names them (pc_app/comms/fw_versions.py).
#define FW_KIND_HUB        1    // the XIAO hub           tools/build.sh flash hub
#define FW_KIND_HUBETH     2    // the wired hub          ... flash hubeth
#define FW_KIND_SAT        3    // a satellite            ... flash sat
#define FW_KIND_AMOLED     4    // a mount's round screen ... flash amoled
#define FW_KIND_TEENSYTS4  5    // a mount's Teensy, on TeensyStep4, the older one   ... flash teensyts4
#define FW_KIND_TEENSY     6    // ...on TeensyStep 3                                ... flash teensy
#define FW_KIND_DISPLAY    7    // the hub display        ... flash display

// The record's flags.
#define FW_FLAG_WIRELESS   0x01 // it can be given a new version without a cable
#define FW_FLAG_ON_TRIAL   0x02 // it was just given this one that way, and has not
                                // yet shown that it works
#define FW_FLAG_WENT_BACK  0x04 // the last version it was given that way did not
                                // work out, so it is back on the one before
#define FW_FLAG_PLACE_1    0x08 // a Teensy: which place of its flash the next version
#define FW_FLAG_PLACE_2    0x10 // has to be linked for (shared/fw_places.h)
#define FW_FLAG_PASSES_ON  0x20 // a round screen: it passes firmware on to its Teensy

typedef struct {
    uint8_t  kind;              // FW_KIND_*
    uint16_t version;           // FW_VERSION_*
    uint8_t  flags;             // FW_FLAG_*
    uint32_t built;             // when it was compiled: fw_built_minutes()
    uint8_t  image[4];          // the start of a SHA-256 that only this image has; 0
                                // where nothing knows it (a Teensy's from the cable)
} FwInfo;

//   [0]      kind
//   [1..2]   version        u16
//   [3]      flags
//   [4..7]   built          u32
//   [8..11]  image
// protocol.h's HEALTH_FW_LEN is the length, with where it sits in CMD_HEALTH.
static inline void encode_fw_info(uint8_t p[HEALTH_FW_LEN], const FwInfo *f) {
    p[0] = f->kind;
    write_be16(p + 1, f->version);
    p[3] = f->flags;
    write_be32(p + 4, f->built);
    memcpy(p + 8, f->image, 4);
}

// A CMD_HEALTH from a board with no tail of its own: the 24 uniform bytes, then
// the record.  A mount's round screen has one, and appends the record after it.
static inline uint16_t build_health_fw(uint8_t *buf, uint8_t mount_id, uint16_t seq,
                                       const PayloadHealth *h, const FwInfo *f) {
    uint8_t p[24 + HEALTH_FW_LEN];
    encode_health_payload(p, h);
    encode_fw_info(p + 24, f);
    return build_packet(buf, mount_id, seq, CMD_HEALTH, p, sizeof(p));
}

// ── When it was compiled ────────────────────────────────────────────────────
// Minutes since the start of 2020 by the clock of the computer that compiled it.
// Two builds of one version differ in this alone, and on the bench that is the
// question: has the flash I just did gone on?
//
// From __DATE__ and __TIME__, "Dec  5 2026" and "09:07:59".
static inline uint32_t fw_built_minutes(const char *date, const char *time) {
    static const char MONTHS[] = "JanFebMarAprMayJunJulAugSepOctNovDec";
    #define FW_DIGIT(c) ((c) >= '0' && (c) <= '9' ? (uint32_t)((c) - '0') : 0u)
    uint32_t month = 0;
    while (month < 11 && memcmp(MONTHS + month * 3, date, 3) != 0) month++;
    uint32_t day  = FW_DIGIT(date[4]) * 10 + FW_DIGIT(date[5]);
    uint32_t year = FW_DIGIT(date[7]) * 1000 + FW_DIGIT(date[8]) * 100
                  + FW_DIGIT(date[9]) * 10 + FW_DIGIT(date[10]);
    uint32_t mins = (FW_DIGIT(time[0]) * 10 + FW_DIGIT(time[1])) * 60
                  + FW_DIGIT(time[3]) * 10 + FW_DIGIT(time[4]);
    #undef FW_DIGIT
    if (year < 2020 || day == 0) return 0;
    static const uint16_t BEFORE[12] = {0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334};
    uint32_t days = (year - 2020) * 365 + (year - 2020 + 3) / 4   // the leap days before this year
                  + BEFORE[month] + day - 1;
    if (month > 1 && year % 4 == 0) days++;
    return days * 1440 + mins;
}

// ── The mark ────────────────────────────────────────────────────────────────
// "PTSFW1|amoled|3|Dec 25 2026|01:02:03|": what it is, its version, and when it
// was compiled.  Anything looking for it looks for FW_MARK_START.
//
// The name in it is for the boards, and never changes: a board takes a wireless update only
// if it finds the name it has itself (shared/fw_update.h).  So three of them still carry the
// name that tools/build.sh had for them until January 2027:
//     teensy    "teensyts3"      teensyts4  "teensy"      display  "p4display"
// pc_app/comms/fw_versions.py knows both names.
#define FW_MARK_START  "PTSFW1|"
#define FW_STR_(x)     #x
#define FW_STR(x)      FW_STR_(x)
#define FW_MARK(name, version) \
    FW_MARK_START name "|" FW_STR(version) "|" __DATE__ "|" __TIME__ "|"
