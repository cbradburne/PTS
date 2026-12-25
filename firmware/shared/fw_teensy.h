#pragma once
/*
 * fw_teensy.h — a Teensy 4.1's part of an update without a cable (fw_update.h).
 *
 * fw_places.h says what lies where in its flash, what is started, and why a power cut can
 * never leave it with nothing to start.  Here is what the chip does for that:
 *
 *   startup_early_hook    Place 0's first instructions, before the RAM is filled: which
 *                         firmware to go on with.  It writes nothing.
 *   startup_middle_hook   A new firmware, on its first start, sets the watchdog on itself.
 *                         If it hangs for half a minute the chip restarts, on the one
 *                         before.
 *   FwTeensy              Collects a firmware in RAM, where a second one costs nothing, and
 *                         writes it to the flash when it is told to restart: only then
 *                         does the mount stand still for it.
 *
 * Its firmware comes from the round screen in front of it, over the wire between the two
 * (fw_relay.h).  The round screen has checked who sent it.
 *
 * Include it from the sketch's own file only, once.
 */
#include <Arduino.h>
#include "clock_age.h"
#include "fw_info.h"
#include "fw_places.h"
#include "fw_update.h"

// RAM for a firmware: twice what one takes today, out of the 512 KB that nothing else
// here uses.
#define FW_TEENSY_ROOM   0x50000UL

#define FW_WATCHDOG_S    30UL       // setup() takes about four, a turn of loop() 0.05
#define FW_WATCHDOG_FEED 500UL      // ms

extern "C" {
extern unsigned long _flashimagelen;                              // from the linker's script
void eepromemu_flash_write(void *addr, const void *data, uint32_t len);     // eeprom.c, which
void eepromemu_flash_erase_sector(void *addr);                    // PJRC's LittleFS uses the
void eepromemu_flash_erase_64K_block(void *addr);                 // same way
}

// Place 0's own word: FW_CLAIM once the list counts.  A flash with the cable puts back
// this blank, so what the cable brings always runs.  Read through FW_FLASH_WORD only: the
// compiler believes it is a constant.
__attribute__((used)) static const uint32_t FW_CLAIM_WORD PROGMEM = FW_BLANK;

// The place this firmware was linked for, from where its own constants are.
#define FW_HERE (((uint32_t)&FW_CLAIM_WORD >> 20) & 3)

// Straight after a reset.  The RAM holds nothing yet, no code and no constants, so these two
// stay in flash and call nothing outside it.  Whether the compiler kept to that is looked at
// in every firmware for a cable (tools/check_teensy_start.py), and
// tools/test_fw_teensy_start.py runs the compiled code.
extern "C" FLASHMEM __attribute__((noinline)) void fw_go_on(void) {
    const uint32_t token = SRC_GPR5;                         // kept through a restart, not
    if ((token & ~(uint32_t)(FW_LIST_ROWS - 1)) == FW_TOKEN) // through a power cut
        SRC_GPR5 = 0;                                        // it is good for one start
    const uint32_t entry = fw_start_at(FW_FLASH_WORD(&FW_CLAIM_WORD), token);
    if (!entry) return;                                      // on with place 0's own
    __asm__ volatile("dsb\n\tisb\n\tbx %0" : : "r"(entry) : "memory");
    __builtin_unreachable();
}
extern "C" FLASHMEM void startup_early_hook(void) {
    if (FW_HERE) return;                                     // it was chosen a moment ago
    SCB_CPACR = 0x00F00000;      // The core does this later.  A compiler may use the floating
    __asm__ volatile("dsb\n\tisb" : : : "memory");           // point registers to clear a few words
    fw_go_on();
}

// ── The watchdog ────────────────────────────────────────────────────────────
// WDOG3, as NXP's own driver sets it (fsl_rtwdog.c): its registers open for a moment after
// a key.  Off a clock of its own, 32768 Hz / 256.
static bool _fw_watching = false;

static void fw_watchdog(bool on) {
    CCM_CCGR5 |= CCM_CCGR5_WDOG3(CCM_CCGR_ON);
    uint32_t primask;
    __asm__ volatile("mrs %0, primask" : "=r"(primask));
    __disable_irq();
    if (WDOG3_CS & WDOG_CS_CMD32EN) {
        WDOG3_CNT = 0xD928C520;
    } else {
        WDOG3_CNT = 0xC520;
        WDOG3_CNT = 0xD928;
    }
    for (int i = 0; i < 100000 && !(WDOG3_CS & WDOG_CS_ULK); i++) {}
    WDOG3_WIN   = 0;
    WDOG3_TOVAL = FW_WATCHDOG_S * 128;
    WDOG3_CS    = (uint32_t)WDOG_CS_CLK(1) | WDOG_CS_UPDATE | WDOG_CS_PRES | WDOG_CS_CMD32EN |
                  (on ? (uint32_t)WDOG_CS_EN : 0);
    for (int i = 0; i < 100000 && !(WDOG3_CS & WDOG_CS_RCS); i++) {}
    if (!primask) __enable_irq();
    _fw_watching = on;
}

// The RAM is filled and the clocks run, but none of the sketch has.
extern "C" void startup_middle_hook(void) {
    if (!FW_HERE) return;
    FwList l;
    fw_list_read(l);
    const int row = l.of[FW_HERE];
    if (row && !fw_row_proven(row)) fw_watchdog(true);
}

// ── A firmware coming in ────────────────────────────────────────────────────

DMAMEM static uint8_t _fw_image[FW_TEENSY_ROOM] __attribute__((aligned(32)));
DMAMEM static uint8_t _fw_block[FW_BLOCK] __attribute__((aligned(32)));

class FwTeensy : public FwBoard, public FwFlash {
public:
    typedef uint8_t (*Why)();
    typedef void    (*Say)(const uint8_t *state, uint8_t len);

    // go: FW_WHY_ if this is no moment to restart.  say: a CMD_FW_STATE for the round screen.
    FwTeensy(Why go, Say say) : _places(*this, FW_HERE), _why_go(go), _say(say) {}

    // Once, from setup().  True if this firmware runs for the first time.
    bool first_run() {
        _places.look();
        _went_back = _places.went_back();
        Serial.printf("[UPDATE] running from place %lu%s%s\n", (unsigned long)_places.running(),
                      _places.on_trial() ? ", on trial" : "",
                      _went_back ? "; the last one sent did not work out" : "");
        return _places.on_trial();
    }

    // Every turn of loop(): a firmware that no longer gets here has hung.
    void feed(uint32_t now) {
        if (!_fw_watching || !clock_silent(now, _fed_ms, FW_WATCHDOG_FEED)) return;
        WDOG3_CNT = 0xB480A602;
        _fed_ms = now;
    }

    // For the health report.  The place is the one the next firmware has to be linked for.
    void info(FwInfo &fw) const {
        fw.flags = (uint8_t)((_room() ? FW_FLAG_WIRELESS : 0) |
                             (_places.next() == 1 ? FW_FLAG_PLACE_1 : FW_FLAG_PLACE_2) |
                             (_places.on_trial() ? FW_FLAG_ON_TRIAL : 0) |
                             (_went_back ? FW_FLAG_WENT_BACK : 0));
        write_be32(fw.image, _places.name());
    }

    // ── FwBoard ──

    uint8_t  why_not_begin() override { return FW_WHY_OK; }      // it only takes up RAM
    uint8_t  why_not_go() override    { return _why_go(); }
    uint32_t room() override          { return _room(); }

    uint8_t *begin(uint32_t size) override {
        _size = size;
        memset(_fw_image, 0xFF, sizeof(_fw_image));
        Serial.printf("[UPDATE] %lu bytes coming, for place %lu\n", (unsigned long)size,
                      (unsigned long)_places.next());
        return _fw_block;
    }

    bool write(uint32_t at, const uint8_t *p, uint32_t n) override {
        if (at > _size || n > _size - at) return false;
        memcpy(_fw_image + at, p, n);
        return true;
    }

    uint8_t finish() override {
        uint32_t w[6];
        memcpy(w, _fw_image + 0x1000, sizeof(w));
        if (memcmp(_fw_image, "FCFB", 4) != 0) return FW_WHY_DAMAGED;
        _sum(_sha);
        if (fw_belongs(w[0], w[1], w[5], _size, _places.next())) {
            Serial.println("[UPDATE] all of it is here: waiting to be told to restart");
            return FW_WHY_OK;
        }
        for (uint32_t place = 0; place < 3; place++)
            if (fw_belongs(w[0], w[1], w[5], _size, place)) return FW_WHY_PLACE;
        return FW_WHY_DAMAGED;
    }

    // A second or two, with nothing else going on: the mount stands still.
    uint8_t arm() override {
        uint8_t now[32];
        _sum(now);
        if (memcmp(now, _sha, sizeof(now)) != 0) return FW_WHY_DAMAGED;    // it waited in RAM
        const uint32_t t = millis();
        const uint32_t name = (uint32_t)_sha[0] << 24 | (uint32_t)_sha[1] << 16 |
                              (uint32_t)_sha[2] << 8  | _sha[3];
        _token = _places.put(_fw_image, _size, name);
        Serial.printf("[UPDATE] written to place %lu: %s (%lu ms and what the clock missed)\n",
                      (unsigned long)_places.next(), _token ? "restarting on it" : "the flash did not take it",
                      (unsigned long)(millis() - t));
        return _token ? FW_WHY_OK : FW_WHY_FLASH;
    }

    void drop() override { _size = 0; }

    void restart() override {
        Serial.flush();
        __disable_irq();
        SRC_GPR5 = _token;
        __asm__ volatile("dsb");
        SCB_AIRCR = 0x05FA0004;
        while (1) {}
    }

    void keep() override {
        const bool kept = _places.keep();
        if (_fw_watching) fw_watchdog(false);
        Serial.printf("[UPDATE] the new firmware stays: %s\n", kept ? "ok" : "the flash did not take it");
    }

    // There is always one to go back to: the one from the cable.
    void go_back() override {
        Serial.println("[UPDATE] no contact on the new firmware: back to the one before");
        _token = 0;
        restart();
    }

    // Nobody signs with it: the round screen gives out its own.
    void number(uint8_t out[FW_NUMBER_LEN]) override {
        write_be32(out, micros());
        write_be32(out + 4, ARM_DWT_CYCCNT);
    }
    void say(const uint8_t *state, uint8_t len) override { _say(state, len); }

    // ── FwFlash ──

    void erase_64k(uint32_t at) override {
        if (!_ours_to_write(at, 0x10000)) return;
        eepromemu_flash_erase_64K_block((void *)at);
        arm_dcache_delete((void *)at, 0x10000);
    }
    void erase_4k(uint32_t at) override {
        if (!_ours_to_write(at, 0x1000)) return;
        eepromemu_flash_erase_sector((void *)at);
        arm_dcache_delete((void *)at, 0x1000);
    }
    void program(uint32_t at, const void *p, uint32_t n) override {
        if (!_ours_to_write(at, n)) return;
        eepromemu_flash_write((void *)at, p, n);
        arm_dcache_delete((void *)at, n);
    }
    bool claimed() override { return FW_FLASH_WORD(&FW_CLAIM_WORD) == FW_CLAIM; }
    void claim() override {
        const uint32_t word = FW_CLAIM;
        eepromemu_flash_write((void *)&FW_CLAIM_WORD, &word, 4);
        arm_dcache_delete((void *)&FW_CLAIM_WORD, 4);
    }

private:
    FwPlaces _places;
    Why      _why_go;
    Say      _say;
    uint32_t _size = 0;
    uint32_t _token = 0;                // for the start after restart()
    uint32_t _fed_ms = 0;
    uint8_t  _sha[32] = {};
    bool     _went_back = false;

    // None if the firmware from the cable reaches into place 1.
    static uint32_t _room() {
        return (uint32_t)&_flashimagelen <= FW_PLACE_SIZE ? FW_TEENSY_ROOM : 0;
    }

    void _sum(uint8_t out[32]) const {
        Sha256 s;
        s.add(_fw_image, _size);
        s.done(out);
    }

    // The two places and the list, never the firmware from the cable nor the one that runs.
    bool _ours_to_write(uint32_t at, uint32_t n) const {
        const uint32_t end = at + n - 1;
        return at >= FW_PLACE_AT(1) && end < FW_LIST_AT + 0x1000 &&
               (!_places.running() || end < FW_PLACE_AT(_places.running()) ||
                at >= FW_PLACE_AT(_places.running() + 1));
    }
};
