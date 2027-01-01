# Arduino Libraries

The third-party libraries the firmware in this project is compiled with. **Nothing here has
to be installed or copied:** `tools/build.sh` and `tools\build.bat` take them from this
folder, and leave alone whatever is in your own Arduino `libraries` folder.

(With the Arduino IDE instead of those scripts, copy each folder, and `lv_conf.h`, into your
Arduino `libraries` directory, usually `~/Documents/Arduino/libraries/`. It is not the way
this project is built or tested.)

## Library Versions

| Library | Version | Used by | Notes |
|---------|---------|---------|-------|
| [GFX_Library_for_Arduino](https://github.com/moononournation/Arduino_GFX) | 1.6.5 | esp_mount_amoled175 | Display driver |
| [lvgl](https://github.com/lvgl/lvgl) | 9.5.0 | esp32_display_p4, esp_mount_amoled175 | LVGL v9 UI framework |
| [ESP_Async_WebServer](https://github.com/mathieucarbou/ESPAsyncWebServer) | 3.10.3 | esp32_hub_eth | Async HTTP + WebSocket server |
| [Async_TCP](https://github.com/mathieucarbou/AsyncTCP) | 3.4.10 | esp32_hub_eth | Dependency of ESP_Async_WebServer |
| [SensorLib](https://github.com/lewisxhe/SensorsLib) | 0.4.1 | esp_mount_amoled175 | QMI8658 IMU + the round screen's CST touch (TouchDrv.hpp, SensorQMI8658.hpp) |
| [TMCStepper](https://github.com/teemuatlut/TMCStepper) | 0.7.3 | teensy41_mount, teensy41_mount_ts3 | TMC2209 stepper driver communication |
| [TeensyStep4](https://github.com/luni64/TeensyStep4) | 0.0.3 | teensy41_mount | Non-blocking stepper motion for Teensy 4.1.  Our copy carries fixes (timer races, 1 µs STEP pulse and DIR wait, a rotation reversed to a slow speed that never turned round) and additions (`glideTo()`: from any speed to a position, exactly; `glideStop()`, `getSpeed()`) that exist nowhere upstream, and upstream has moved on to TeensyStep 3: build it with `tools/build.sh teensyts4`, which uses this copy |
| [TeensyStep](https://github.com/luni64/TeensyStep) | 3.0.0 (tag `v3.0.0`, a472de5) | teensy41_mount_ts3 | What our mounts run, `tools/build.sh teensy`: TeensyStep 3 under TeensyStep4's interface (`ts4_on_ts3.h`).  `src/`, the licence and the notes only; examples and manual at the link.  Not the TeensyStep 2.3.4 the Arduino IDE may have installed under the same name |

## Board Packages Required

`python3 tools/setup.py` installs both, in the versions named here. They bring these
libraries along:

### ESP32 (`esp32:esp32` 3.3.11)
- `WiFi.h`, `Wire.h`, `EEPROM.h`, `Preferences.h` (NVS — pairing/config storage)
- `esp_now.h`, `esp_wifi.h`, `esp_timer.h`
- `esp_heap_caps.h`, `esp_lcd_panel_ops.h`, `esp_lcd_mipi_dsi.h`, `esp_ldo_regulator.h`
- `usb/usb_host.h` (the hub display's game controller)
- `freertos/FreeRTOS.h`, `freertos/queue.h`, `freertos/semphr.h`, `freertos/task.h`

### Teensy (`teensy:avr` 1.62.0)
- `Wire.h`, `EEPROM.h`, `Arduino.h`

## Board Settings

Both build scripts have these written in.

### esp32_hub_eth on the XIAO ESP32S3 (target `hub`)
- Board: `XIAO_ESP32S3`
- Flash: 8MB, Partition: `Default with spiffs (3MB APP/1.5MB SPIFFS)` — the
  board default (`default_8MB`); the XIAO offers no 4MB scheme
- USB CDC On Boot: Enabled

### esp32_display_p4 (Waveshare ESP32-P4-WIFI6-Touch-LCD-7B)
- Board: `ESP32P4 Dev Module`
- Chip variant: `v3.00 or newer` (`Before v3.00` only for an older chip: the
  wrong one flashes, then restarts endlessly)
- Flash: 32MB, Partition: `32M Flash (4.8MB APP/22MB FATFS)`
- PSRAM: Enabled
- USB Mode: `Hardware CDC and JTAG` (not TinyUSB, which takes the USB-A port the
  controller needs)

### teensy41_mount (Teensy 4.1)
- Board: `Teensy 4.1`
- CPU Speed: `600 MHz`

## Notes

- `examples/`, `tests/`, `demos/`, `docs/` subfolders have been removed from
  libraries to reduce repository size. Only the source files needed to compile
  are included.
- `lvgl` is configured by [`lv_conf.h`](lv_conf.h) in this folder — LVGL finds
  it next to the `lvgl/` library directory (both for `tools/build.sh` and for
  an Arduino IDE setup that copies `libraries/` wholesale, including this
  file). Exception: `esp_mount_amoled175` defines `LV_CONF_INCLUDE_SIMPLE` and
  carries its own sketch-folder `lv_conf.h` (PSRAM-pool setup for the bridge
  board); the hub display has no sketch-local config.
- After changing `lv_conf.h`, rebuild **clean** — and note that `arduino-cli`
  caches compiled libraries *outside* `.build/`, so `rm -rf .build` alone is not
  enough: use `arduino-cli cache clean` (or, in the IDE, quit and
  `rm -rf ~/Library/Caches/arduino/sketches`). A stale build silently keeps the
  old config, which hides real breakage until someone finally builds clean.
- If your copy of `lv_conf.h` is out of date, the usual symptom is a compile
  error naming a font, e.g. `'lv_font_montserrat_22' was not declared in this
  scope`. Copy this folder's `lv_conf.h` over the one next to your Arduino
  `lvgl/` directory. (Re-copy it whenever this file changes in the repo.)
- **Keep `LV_MEM_SIZE` small.** It is a *static internal-RAM* pool. The hub
  display draws fastest with its two draw bands in internal RAM, and puts them
  there only when enough is left after the pool and the USB host; a large pool
  sends them to slower PSRAM. Big-UI capacity comes from the PSRAM overflow
  pools in `init_lvgl()` instead.
