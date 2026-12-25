#pragma once
/*
 * fw_places.h — the firmwares a Teensy holds, and which of them it starts.
 *
 * A Teensy 4.1 always starts what lies at the beginning of its flash.  It has no
 * bootloader to choose between two firmwares, as the ESP32 boards have, so the firmware
 * that a cable put there does the choosing.  Nothing here ever writes over that one: it
 * is what the mount falls back on when nothing else will do.
 *
 *   0x60000000  place 0    the firmware from the cable
 *   0x60100000  place 1    wireless ones, by turns: a new one goes into the place
 *   0x60200000  place 2    that is not running
 *   0x60300000  the list   a row for each one that was put there, oldest first
 *
 * A firmware works only in the place it was linked for, so the PC app builds it for the
 * place the Teensy names (tools/build.sh teensyts3-1, shared/teensy41_place.ld).
 *
 * Place 0's very first instructions (startup_early_hook in fw_teensy.h) read the list:
 *
 *   - Not claimed: this is a cable flash.  Whatever lies further up is from before it
 *     and does not count.
 *   - A new firmware was put into its place a moment ago, and the restart was for it.
 *     It gets this one start, on trial.  Whatever ends it before the firmware has
 *     proven itself, a crash, the watchdog or a power cut, the start after it is the
 *     old firmware's again.
 *   - Otherwise the last one that has proven itself, if it is still whole; or the one
 *     before it; or place 0 goes on with itself.
 *
 * So there is no moment, while a firmware is written or afterwards, at which a power cut
 * leaves a Teensy that does not start: tools/test_fw_places.py cuts it at every one.
 *
 * This file is only the reasoning, without anything of the chip in it.  Flash can only be
 * written from 1 to 0, and goes back to 1 a sector at a time, so a row counts for nothing
 * until all of it is there, and what is added to it later is a word of its own.
 *
 * What a cable put into place 0 stays there for years, and reads what later firmwares
 * write: the places, the list and its rows must never change.
 */
#include <stdint.h>
#include <string.h>

#ifndef FW_FLASH_WORD                  // tools/test_fw_places.py brings a flash of its own
#define FW_FLASH_WORD(at) (*(const volatile uint32_t *)(uintptr_t)(at))
#endif
#ifndef PROGMEM
#define PROGMEM
#endif

#define FW_PLACE_SIZE    0x00100000UL                  // six times what a firmware takes
#define FW_PLACE_AT(n)   (0x60000000UL + (uint32_t)(n) * FW_PLACE_SIZE)
#define FW_LIST_AT       FW_PLACE_AT(3)
#define FW_LIST_ROWS     128                           // one sector; the first is its head

// A row, eight words.
#define FW_ROW_WHAT      0             // FW_ROW_MARK, and the place in its low half
#define FW_ROW_BYTES     1             // how long the firmware is
#define FW_ROW_NAME      2             // the start of its SHA-256: the PC app knows it by this
#define FW_ROW_SUM       3             // CRC-32 of all of it
#define FW_ROW_CHECK     4             // CRC-32 of the four words before
#define FW_ROW_PROVEN    5             // FW_PROVEN once it has proven itself
#define FW_ROW_WORDS     8

#define FW_BLANK         0xFFFFFFFFUL
#define FW_ROW_MARK      0x50540000UL
#define FW_LIST_HEAD     0x50545331UL  // the head's first word, written when the rest is there
#define FW_PROVEN        0x5054600DUL  // no other value will do: a list whose erasing was cut
                                       // short holds anything
#define FW_CLAIM         0x5054533AUL  // in place 0's own firmware: "look at the list"
#define FW_TOKEN         0x5054A000UL  // kept through a restart: "this one is for row n"

// Place 0's first instructions run before the RAM has been filled.  Whatever they use has
// to be part of them: no calls, and no constant that lives in RAM.
#define FW_PLACES_FN static inline __attribute__((always_inline))

static const uint32_t FW_CRC_NIBBLE[16] PROGMEM = {
    0x00000000, 0x1DB71064, 0x3B6E20C8, 0x26D930AC, 0x76DC4190, 0x6B6B51F4, 0x4DB26158, 0x5005713C,
    0xEDB88320, 0xF00F9344, 0xD6D6A3E8, 0xCB61B38C, 0x9B64C2B0, 0x86D3D2D4, 0xA00AE278, 0xBDBDF21C};

// CRC-32 as zlib has it, a word at a time.  Begins with FW_BLANK, ends turned over.
FW_PLACES_FN uint32_t fw_crc_word(uint32_t crc, uint32_t w) {
    crc ^= w;
    for (int i = 0; i < 8; i++) crc = (crc >> 4) ^ FW_CRC_NIBBLE[crc & 15];
    return crc;
}

FW_PLACES_FN uint32_t fw_row_at(int row)            { return FW_LIST_AT + (uint32_t)row * FW_ROW_WORDS * 4; }
FW_PLACES_FN uint32_t fw_row_word(int row, int w)   { return FW_FLASH_WORD(fw_row_at(row) + (uint32_t)w * 4); }
FW_PLACES_FN uint32_t fw_row_place(int row)         { return fw_row_word(row, FW_ROW_WHAT) & 0xFFFF; }
FW_PLACES_FN bool     fw_row_proven(int row)        { return row && fw_row_word(row, FW_ROW_PROVEN) == FW_PROVEN; }

FW_PLACES_FN bool fw_row_blank(int row) {
    for (int w = 0; w < FW_ROW_WORDS; w++)
        if (fw_row_word(row, w) != FW_BLANK) return false;
    return true;
}

FW_PLACES_FN bool fw_row_good(int row) {
    const uint32_t what = fw_row_word(row, FW_ROW_WHAT);
    if (what != (FW_ROW_MARK | 1) && what != (FW_ROW_MARK | 2)) return false;
    uint32_t crc = FW_BLANK;
    for (int w = 0; w < FW_ROW_CHECK; w++) crc = fw_crc_word(crc, fw_row_word(row, w));
    return ~crc == fw_row_word(row, FW_ROW_CHECK);
}

// The list, read.  Rows are numbered from 1; 0 stands for none.
struct FwList {
    int last;                  // the row written last
    int of[3];                 // the row written last for each place: older ones of it have
                               // been written over
    int next;                  // where the next row goes; FW_LIST_ROWS when it is full
};

FW_PLACES_FN void fw_list_read(FwList &l) {
    l.last = l.of[0] = l.of[1] = l.of[2] = 0;
    l.next = 1;
    for (int r = 1; r < FW_LIST_ROWS; r++) {
        if (fw_row_blank(r)) continue;
        l.next = r + 1;                                // half a row takes up its place too
        if (!fw_row_good(r)) continue;
        l.last = r;
        l.of[fw_row_place(r) == 1 ? 1 : 2] = r;
    }
}

// Is this a firmware for that place?  A Teensy's image says at 0x1000 where it belongs
// and where it begins, for the chip's own boot ROM: words 0, 1 and 5 there.
FW_PLACES_FN bool fw_belongs(uint32_t head, uint32_t entry, uint32_t self, uint32_t bytes,
                             uint32_t place) {
    const uint32_t at = FW_PLACE_AT(place);
    return head == 0x432000D1UL && self == at + 0x1000 && (entry & 1) &&
           entry > self && entry < at + bytes && bytes <= FW_PLACE_SIZE && !(bytes & 3);
}
FW_PLACES_FN uint32_t fw_place_entry(uint32_t place) { return FW_FLASH_WORD(FW_PLACE_AT(place) + 0x1004); }

// Is what the row speaks of still there, every byte?
FW_PLACES_FN bool fw_row_whole(int row) {
    const uint32_t place = fw_row_place(row), at = FW_PLACE_AT(place);
    const uint32_t bytes = fw_row_word(row, FW_ROW_BYTES);
    if (!fw_belongs(FW_FLASH_WORD(at + 0x1000), fw_place_entry(place), FW_FLASH_WORD(at + 0x1014),
                    bytes, place)) return false;
    uint32_t crc = FW_BLANK;
    for (uint32_t i = 0; i < bytes; i += 4) crc = fw_crc_word(crc, FW_FLASH_WORD(at + i));
    return ~crc == fw_row_word(row, FW_ROW_SUM);
}

// Which row to start, or 0 for place 0's own firmware.  token: what the restart was for.
FW_PLACES_FN int fw_choose(const FwList &l, uint32_t token) {
    if (l.last && token == (FW_TOKEN | (uint32_t)l.last) && fw_row_whole(l.last)) return l.last;
    const int a = fw_row_proven(l.of[1]) ? l.of[1] : 0;
    const int b = fw_row_proven(l.of[2]) ? l.of[2] : 0;
    const int newer = a > b ? a : b, older = a > b ? b : a;
    if (newer && fw_row_whole(newer)) return newer;
    if (older && fw_row_whole(older)) return older;
    return 0;
}

// All of it, for place 0's first instructions: the address to go on at, or 0 to go on
// with its own firmware.  claim: the word that place 0's firmware has for this.
FW_PLACES_FN uint32_t fw_start_at(uint32_t claim, uint32_t token) {
    if (claim != FW_CLAIM || FW_FLASH_WORD(FW_LIST_AT) != FW_LIST_HEAD) return 0;
    FwList l;
    fw_list_read(l);
    const int row = fw_choose(l, token);
    return row ? fw_place_entry(fw_row_place(row)) : 0;
}

// ── The running firmware's side ─────────────────────────────────────────────

// What the chip does for it (fw_teensy.h).
struct FwFlash {
    virtual void erase_64k(uint32_t at) = 0;
    virtual void erase_4k(uint32_t at) = 0;
    virtual void program(uint32_t at, const void *p, uint32_t n) = 0;   // FW_WRITE bytes at most
    virtual bool claimed() = 0;       // has place 0's firmware been told to look at the list?
    virtual void claim() = 0;
    virtual ~FwFlash() {}
};
#define FW_WRITE 128                   // what PJRC's LittleFS writes at a time

class FwPlaces {
public:
    // running: the place this firmware was linked for.
    FwPlaces(FwFlash &flash, uint32_t running) : _f(flash), _running(running) {}

    void look() {
        _list = {};
        _list.next = FW_LIST_ROWS;
        // A firmware in place 1 or 2 was started from the list, so the list counts.
        if ((_running || _f.claimed()) && FW_FLASH_WORD(FW_LIST_AT) == FW_LIST_HEAD)
            fw_list_read(_list);
        _ours = _running ? _list.of[_running] : 0;
        // Place 0's own firmware runs only when there is nothing in the list to run, so
        // it always begins a new one, and never adds to what a power cut may have left.
        if (!_running) _list.next = FW_LIST_ROWS;
    }

    uint32_t running() const { return _running; }
    // Its first start, and not proven yet.
    bool on_trial() const { return _ours && !fw_row_proven(_ours); }
    // The last one that was put here did not work out.  From the start on; no longer
    // true between put() and the restart that is for it.
    bool went_back() const { return _list.last && _list.last != _ours && !fw_row_proven(_list.last); }
    // The start of its SHA-256, 0 for the one from the cable.
    uint32_t name() const { return _ours ? fw_row_word(_ours, FW_ROW_NAME) : 0; }

    // Where the next one goes: what the app has to link it for.
    uint32_t next() const { return _running == 1 ? 2 : 1; }

    // Puts a firmware there and writes it down.  image: in RAM, blank (0xFF) from its end
    // to the next multiple of FW_WRITE.  Returns what to restart with, or 0 if the flash
    // did not take it.  About a second, with the interrupts off for most of it.
    uint32_t put(const uint8_t *image, uint32_t bytes, uint32_t name) {
        const uint32_t place = next(), at = FW_PLACE_AT(place);
        if (_list.next >= FW_LIST_ROWS && !_new_list()) { look(); return 0; }
        for (uint32_t i = 0; i < bytes; i += 0x10000)  _f.erase_64k(at + i);
        for (uint32_t i = 0; i < bytes; i += FW_WRITE) _f.program(at + i, image + i, FW_WRITE);
        uint32_t crc = FW_BLANK;
        for (uint32_t i = 0; i < bytes; i += 4) {
            uint32_t w;
            memcpy(&w, image + i, 4);
            if (FW_FLASH_WORD(at + i) != w) return 0;
            crc = fw_crc_word(crc, w);
        }
        uint32_t row[FW_ROW_WORDS] = {(uint32_t)FW_ROW_MARK | place, bytes, name, ~crc,
                                      FW_BLANK, FW_BLANK, FW_BLANK, FW_BLANK};
        const int at_row = _list.next;
        if (!_write_row(at_row, row)) { look(); return 0; }
        if (!_running && !_f.claimed()) {              // the last step of the first one ever
            _f.claim();
            if (!_f.claimed()) return 0;
        }
        look();
        return _list.last == at_row ? (uint32_t)FW_TOKEN | (uint32_t)at_row : 0;
    }

    // The one that is running has proven itself, and stays.  One word, a tenth of a
    // millisecond: also while the mount moves.
    bool keep() {
        if (!on_trial()) return true;
        const uint32_t yes = FW_PROVEN;
        _f.program(fw_row_at(_ours) + FW_ROW_PROVEN * 4, &yes, 4);
        return !on_trial();
    }

private:
    FwFlash       &_f;
    const uint32_t _running;
    FwList         _list = {};
    int            _ours = 0;          // the row of the firmware that is running

    bool _write_row(int r, uint32_t row[FW_ROW_WORDS]) {
        uint32_t crc = FW_BLANK;
        for (int w = 0; w < FW_ROW_CHECK; w++) crc = fw_crc_word(crc, row[w]);
        row[FW_ROW_CHECK] = ~crc;
        _f.program(fw_row_at(r), row, FW_ROW_WORDS * 4);
        for (int w = 0; w < FW_ROW_WORDS; w++)
            if (fw_row_word(r, w) != row[w]) return false;
        return true;
    }

    // A new list, empty but for the firmware that is running: when place 0's own takes
    // one, and when the old list is full.  The head goes on last.  Cut short, the list does
    // not count, and the mount starts the firmware from the cable.
    bool _new_list() {
        uint32_t ours[FW_ROW_WORDS];
        const bool have = _ours != 0;
        for (int w = 0; w < FW_ROW_WORDS; w++) ours[w] = have ? fw_row_word(_ours, w) : FW_BLANK;
        _f.erase_4k(FW_LIST_AT);
        for (int r = 0; r < FW_LIST_ROWS; r++)
            if (!fw_row_blank(r)) return false;
        if (have && !_write_row(1, ours)) return false;
        const uint32_t head = FW_LIST_HEAD;
        _f.program(FW_LIST_AT, &head, 4);
        if (FW_FLASH_WORD(FW_LIST_AT) != FW_LIST_HEAD) return false;
        fw_list_read(_list);
        _ours = have ? 1 : 0;
        return true;
    }
};
