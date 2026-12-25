#pragma once
/*
 * fw_esp_update.h — an ESP32 board's part of a wireless update (fw_update.h).
 *
 * The flash holds two firmwares side by side, app0 and app1, and the bootloader
 * starts one of them.  New firmware goes into the one that is not running.  When it
 * is started for the first time it is on trial: the bootloader starts the other one
 * again if the board restarts before keep() has been called, whatever the reason.
 * That needs no help from the new firmware, which may be the thing that is broken.
 *
 * A cable flash goes to app0 and points the bootloader at it, whichever was running.
 *
 * Include it from the sketch's own file only, once.
 */
#include <Arduino.h>
#include <esp_ota_ops.h>
#include <esp_random.h>
#include "fw_esp.h"
#include "fw_update.h"

// Arduino's core calls every new firmware good before setup() has run, unless this
// says that the sketch will see to it.
extern "C" bool verifyRollbackLater() { return true; }

class FwEsp : public FwBoard {
public:
    typedef uint8_t (*Why)();
    typedef void    (*Say)(const uint8_t *state, uint8_t len);

    // begin: FW_WHY_ if this is no moment to take one.  go: FW_WHY_ if this is no
    // moment to restart.  say: a CMD_FW_STATE on its way to the clients.
    FwEsp(Why begin, Why go, Say say) : _why_begin(begin), _why_go(go), _say(say) {}

    // Once, from setup().  True if this firmware runs for the first time.
    bool first_run() {
        esp_ota_img_states_t st;
        _spare     = esp_ota_get_next_update_partition(nullptr);
        _went_back = esp_ota_get_last_invalid_partition() != nullptr;
        return esp_ota_get_state_partition(esp_ota_get_running_partition(), &st) == ESP_OK &&
               st == ESP_OTA_IMG_PENDING_VERIFY;
    }

    // FW_FLAG_ bits for the health report.
    uint8_t flags(bool on_trial) const {
        return (uint8_t)((_spare ? FW_FLAG_WIRELESS : 0) | (on_trial ? FW_FLAG_ON_TRIAL : 0) |
                         (_went_back ? FW_FLAG_WENT_BACK : 0));
    }

    uint8_t  why_not_begin() override { return _why_begin(); }
    uint8_t  why_not_go() override    { return _why_go(); }
    uint32_t room() override          { return _spare ? _spare->size : 0; }

    uint8_t *begin(uint32_t size) override {
        if (!_buf) _buf = (uint8_t *)malloc(FW_BLOCK);
        // Erased a block at a time, as it is written: all at once would hold the
        // board up for seconds.
        if (!_buf || esp_ota_begin(_spare, OTA_WITH_SEQUENTIAL_WRITES, &_h) != ESP_OK)
            return nullptr;
        _open = true;
        Serial.printf("[UPDATE] %lu bytes coming, into %s\n", (unsigned long)size, _spare->label);
        return _buf;
    }

    bool write(uint32_t at, const uint8_t *p, uint32_t n) override {
        if (!_open || esp_ota_write(_h, p, n) != ESP_OK) return false;
        uint8_t back[256];
        for (uint32_t i = 0; i < n; i += sizeof(back)) {
            const uint32_t m = n - i < sizeof(back) ? n - i : (uint32_t)sizeof(back);
            if (esp_partition_read(_spare, at + i, back, m) != ESP_OK ||
                memcmp(back, p + i, m) != 0) return false;
        }
        return true;
    }

    // Every byte is what was sent.  Whether they make a firmware the bootloader will
    // start is arm()'s to find out: reading all of it takes a while, and by then the
    // mount stands still.
    uint8_t finish() override {
        _close();
        Serial.println("[UPDATE] all of it is here: waiting to be told to restart");
        return FW_WHY_OK;
    }

    uint8_t arm() override {
        const esp_err_t e = esp_ota_set_boot_partition(_spare);
        Serial.printf("[UPDATE] restarting on it: %s\n", esp_err_to_name(e));
        return e == ESP_OK ? FW_WHY_OK : FW_WHY_DAMAGED;
    }

    void drop() override    { _close(); free(_buf); _buf = nullptr; }
    void restart() override { Serial.flush(); esp_restart(); }

    void keep() override {
        const esp_err_t e = esp_ota_mark_app_valid_cancel_rollback();
        Serial.printf("[UPDATE] the new firmware stays: %s\n", esp_err_to_name(e));
    }

    void go_back() override {
        Serial.println("[UPDATE] no contact on the new firmware: back to the one before");
        Serial.flush();
        esp_ota_mark_app_invalid_rollback_and_reboot();
        keep();                       // only here if there is none to go back to
    }

    void number(uint8_t out[FW_NUMBER_LEN]) override { esp_fill_random(out, FW_NUMBER_LEN); }
    void say(const uint8_t *state, uint8_t len) override { _say(state, len); }

private:
    Why _why_begin, _why_go;
    Say _say;
    const esp_partition_t *_spare = nullptr;
    esp_ota_handle_t _h = 0;
    uint8_t *_buf = nullptr;
    bool _open = false;
    bool _went_back = false;

    void _close() {
        if (_open) esp_ota_abort(_h);      // lets go of the handle; what is written stays
        _open = false;
    }
};
