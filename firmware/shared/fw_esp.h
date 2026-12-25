#pragma once
/*
 * fw_esp.h — an ESP32 board's side of fw_info.h: what only the board can say
 * about the firmware it runs.
 */
#include <string.h>
#include <esp_app_desc.h>
#include "fw_info.h"

// When this file's image was compiled.  A macro, so that it is the time of the
// sketch that uses it.
#define FW_BUILT  fw_built_minutes(__DATE__, __TIME__)

static inline FwInfo fw_info_now(uint8_t kind, uint16_t version, uint32_t built,
                                 uint8_t flags = 0) {
    FwInfo f = {};
    f.kind    = kind;
    f.version = version;
    f.flags   = flags;
    f.built   = built;
    // The image's own fingerprint, which the builder wrote into it and into the
    // .bin file alike: two builds of one version differ in it.
    memcpy(f.image, esp_app_get_description()->app_elf_sha256, sizeof(f.image));
    return f;
}
