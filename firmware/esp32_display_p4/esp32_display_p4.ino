/*
 * esp32_display_p4.ino — the hub display on a Waveshare ESP32-P4-WIFI6-Touch-LCD-7B
 *
 * Draws what the hub sends over UART and sends back what is touched, plus a
 * game controller in the USB-A port, driving a camera as the PC app's joystick
 * does.  No WiFi, no ESP-NOW (the board's ESP32-C6 is left asleep).
 *
 * UART wiring (3 wires, the 12-pin header P1 along the bottom edge):
 *   P1 pin 6  GPIO47 (TX)  →  hub GPIO44 (its RX, DISP_RX_PIN)
 *   P1 pin 7  GPIO46 (RX)  ←  hub GPIO43 (its TX, DISP_TX_PIN)
 *   P1 pin 8  GND          —  hub GND
 * Not the 4-pin "UART" connector: that is GPIO37/38, the P4's own console,
 * shared with the USB-to-serial chip.  And not IO34/IO36: strapping pins.
 *
 * Board settings (firmware/esp32_display_p4/build_p4.sh pins them):
 *   Board         : ESP32P4 Dev Module
 *   Chip variant  : "v3.00 or newer" (the first board here is v3.2, 400 MHz);
 *                   "Before v3.00" only for an older chip.  Wrong either way
 *                   and it flashes fine, then restarts endlessly
 *   PSRAM         : Enabled          Flash size : 32MB
 *   Partitions    : 32M Flash (4.8MB APP/22MB FATFS)
 *   USB Mode      : Hardware CDC and JTAG — NOT TinyUSB, which would take the
 *                   USB-A port the controller needs
 *   Debug output  : the "UART" Type-C (CH343P, UART0), 115200 baud
 */

#include "hub_display.h"
#include "../shared/disp_uart.h"
#include "../shared/protocol.h"
#include <esp_heap_caps.h>

// PAD_USB=0 builds it without the USB controller: the USB host never starts
// and the little controller in the top bar stays grey.
#ifndef PAD_USB
#define PAD_USB 1
#endif
#if PAD_USB
#include "usb_pad.h"
#endif

// ---- UART to hub ------------------------------------------------------------
// P1 pins 7 and 6.  Neither is used by the panel, touch, SD card or audio.
#define HUB_RX_PIN  46   // display receives from hub
#define HUB_TX_PIN  47   // display sends to hub

// ---- Forward declarations ---------------------------------------------------
static void send_cmd_to_hub(uint8_t mount_id, CmdType cmd,
                             const uint8_t *payload, uint8_t plen);
static void process_uart_byte(uint8_t b);
static void dispatch_msg(uint8_t type, uint8_t len, const uint8_t *data);


// ---- UART parser state machine ----------------------------------------------
static enum { RX_MAGIC, RX_TYPE, RX_LEN, RX_PAYLOAD, RX_CHECKSUM } _rx_state = RX_MAGIC;
static uint8_t  _rx_type = 0;
static uint8_t  _rx_len  = 0;
static uint8_t  _rx_pos  = 0;
static uint8_t  _rx_buf[DISP_UART_MAX_PAYLOAD];

// ============================================================
//  Setup / loop
// ============================================================

void setup() {
    // Debug output on UART0: the "UART" Type-C (CH343P).
    Serial.begin(115200);

    // UART link to hub.  loop() can wait 100 ms for a screen that is being drawn, and
    // the usual 256 bytes are full after 6 ms of the hub talking.
    Serial1.setRxBufferSize(4096);
    Serial1.begin(DISP_UART_BAUD, SERIAL_8N1, HUB_RX_PIN, HUB_TX_PIN);

    // Initialise display (starts LVGL task on core 1).
    // The send callback fires when the user issues a command from the UI —
    // we forward it to the hub via UART.
    hub_display_init(send_cmd_to_hub);

#if PAD_USB
    // The USB host on core 0, after the UI: the controller is read from there
    // and the LVGL task picks it up at 20 Hz.
    usb_pad_begin();
#endif
    Serial.printf("[DISP] internal RAM free %u KB, PSRAM free %u KB\n",
                  (unsigned)(heap_caps_get_free_size(MALLOC_CAP_INTERNAL) / 1024),
                  (unsigned)(heap_caps_get_free_size(MALLOC_CAP_SPIRAM) / 1024));
}

void loop() {
    // Drain the UART receive buffer; all work happens in dispatch_msg.
    while (Serial1.available()) {
        process_uart_byte((uint8_t)Serial1.read());
    }
    // LVGL runs in its own FreeRTOS task; this looks after which cameras are shown and
    // clears a tile the hub has stopped talking about.
    hub_ui_tick();
}

// ============================================================
//  UART → hub
// ============================================================

// Mount command (e.g. JOG, STORE_POS) — wrapped in DISP_MSG_SEND_CMD.
// Whoever calls it holds hub_display.cpp's mutex, so no two are in here at once.
static void send_cmd_to_hub(uint8_t mount_id, CmdType cmd,
                             const uint8_t *payload, uint8_t plen) {
    uint8_t buf[3 + plen];
    buf[0] = mount_id;
    buf[1] = (uint8_t)cmd;
    buf[2] = plen;
    if (plen) memcpy(buf + 3, payload, plen);
    disp_uart_send(Serial1, DISP_MSG_SEND_CMD, buf, 3 + plen);
}

// Raw display→hub message (pairing decisions, table requests).  Declared in
// hub_display.h so the UI code can call it; same rule as send_cmd_to_hub.
void disp_send_raw(uint8_t type, const uint8_t *payload, uint8_t len) {
    disp_uart_send(Serial1, type, payload, len);
}

// ============================================================
//  UART receive parser
// ============================================================

static void process_uart_byte(uint8_t b) {
    switch (_rx_state) {
        case RX_MAGIC:
            if (b == DISP_UART_MAGIC) _rx_state = RX_TYPE;
            break;
        case RX_TYPE:
            _rx_type  = b;
            _rx_state = RX_LEN;
            break;
        case RX_LEN:
            _rx_len  = b;
            _rx_pos  = 0;
            _rx_state = (b == 0) ? RX_CHECKSUM : RX_PAYLOAD;
            break;
        case RX_PAYLOAD:
            if (_rx_pos < DISP_UART_MAX_PAYLOAD)
                _rx_buf[_rx_pos] = b;
            _rx_pos++;
            if (_rx_pos >= _rx_len) _rx_state = RX_CHECKSUM;
            break;
        case RX_CHECKSUM: {
            uint8_t expected = disp_uart_checksum(_rx_type, _rx_len, _rx_buf);
            if (b == expected) {
                dispatch_msg(_rx_type, _rx_len, _rx_buf);
            }
            _rx_state = RX_MAGIC;
            break;
        }
    }
}

static void dispatch_msg(uint8_t type, uint8_t len, const uint8_t *d) {
    switch (type) {

        case DISP_MSG_UPDATE_CAM:
            if (len < 3) break;
            // Fifth byte is optional: a hub from before the camera flag sends
            // four, and the display then simply never shows a Focus button.
            hub_ui_update_cam(d[0], d[1], d[2],
                              (len >= 4) ? (int8_t)d[3] : 0,
                              (len >= 5) ? d[4] : 0,
                              (len >= 6) ? d[5] : 0,
                              // Seventh, the mount's run: a hub from before it
                              // sends six, and RUN says so rather than guess.
                              (len >= 7) ? d[6] : DISP_RUN_UNKNOWN);
            break;

        case DISP_MSG_SAT_NAMES:
            hub_ui_update_sat_names(d, len);
            break;

        case DISP_MSG_SET_DISCONNECTED:
            if (len < 1) break;
            hub_ui_set_disconnected(d[0]);
            break;

        case DISP_MSG_UPDATE_PRESET:
            if (len < 3) break;
            hub_ui_update_preset(d[0], d[1], d[2]);
            break;

        case DISP_MSG_UPDATE_CLIENTS:
            if (len < 2) break;
            hub_ui_update_clients(d[0], d[1]);
            break;

        case DISP_MSG_ON_AIR:
            hub_ui_update_on_air(d, len);
            break;

        case DISP_MSG_UPDATE_SLOTS:
            if (len < 7) break;
            hub_ui_update_slots(d[0],
                                ((uint16_t)d[1] << 8) | d[2],
                                ((uint16_t)d[3] << 8) | d[4],
                                d[5], d[6]);
            break;

        case DISP_MSG_CONFIG_REPORT:
            // payload: [0] mount_id, [1..75] 75-byte config report (orientation + speeds + stall thresholds)
            if (len < 76) break;
            hub_ui_update_config(d[0], d + 1, len - 1);
            break;

        case DISP_MSG_LIMITS_FOUND:
            // payload: [0] mount_id, [1] axis, [2..5] min, [6..9] max.  The end of a find,
            // or of a homing that found no end stop: 0 to 0
            if (len < 10) break;
            hub_ui_update_limits(d[0], d[1], be32s(d + 2), be32s(d + 6), true);
            break;

        case DISP_MSG_LIMITS:
            // payload: [0] mount_id, [1..8] the slider's min and max, [9..16] the zoom's
            if (len < 17) break;
            hub_ui_update_limits(d[0], AXIS_SLIDER, be32s(d + 1), be32s(d + 5),  false);
            hub_ui_update_limits(d[0], AXIS_ZOOM,   be32s(d + 9), be32s(d + 13), false);
            break;

        case DISP_MSG_HOME_COMPLETE:
            // payload: [0] mount_id, [1] axis
            if (len < 2) break;
            hub_ui_notify_home_complete(d[0], d[1]);
            break;

        case DISP_MSG_CALIB_PROMPT:
            // payload: [0] mount_id, [1] CalibPrompt sub_state
            if (len < 2) break;
            hub_ui_notify_calib_prompt(d[0], d[1]);
            break;

        case DISP_MSG_LOOK_AT_STATUS:
            // payload: [0] mount_id, [1] subject_id (0-7 active, 0xFF = none)
            if (len < 2) break;
            hub_ui_notify_look_at_status(d[0], d[1]);
            break;
        case DISP_MSG_SUBJECT_MASK:
            // payload: [0] mount_id, [1] valid_mask (bit i = subject slot i stored)
            if (len < 2) break;
            hub_ui_update_subject_mask(d[0], d[1]);
            break;

        case DISP_MSG_LA_MOVE_DIR:
            // Ignored.  This carried the hub's echo of a look-at command it had
            // just relayed, which asserted motion the hub could not verify — a
            // press lost on the radio still lit an arrow here.  The arrows now
            // come from target_slot in the mount's own STATUS
            // (hub_ui_update_slots), so consuming this as well would let the
            // unverifiable source overwrite the verified one.
            break;

        case DISP_MSG_MOUNT_TABLE:
            // payload: 5 × MAC(6) — paired-mount table (all-zero = unbound)
            if (len < DISP_MOUNT_TABLE_CAMS * 6) break;
            hub_ui_update_mount_table(1, d, DISP_MOUNT_TABLE_CAMS);
            break;

        case DISP_MSG_MORE_MOUNTS:
            // payload: [0] the first camera, n × MAC(6) — the table from camera 6 on
            if (len < 1) break;
            hub_ui_update_mount_table(d[0], d + 1, (len - 1) / 6);
            break;

        case DISP_MSG_LOCATION:
            hub_ui_update_location(d, len);
            break;

        case DISP_MSG_PAIR_CONFLICT:
            // payload: [0] cam (0 = dismiss), [1..6] new MAC, [7..12] old MAC
            if (len < 13) break;
            hub_ui_notify_pair_conflict(d[0], d + 1, d + 7);
            break;
    }
}
