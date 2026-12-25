#pragma once
// What the image says about itself: none here.
#include <stdint.h>
typedef struct { uint8_t app_elf_sha256[32]; } esp_app_desc_t;
static inline const esp_app_desc_t *esp_app_get_description() {
    static const esp_app_desc_t none = {};
    return &none;
}
