#pragma once
/*
 * disp_uart.h — UART protocol between hub ESP32 (XIAO) and display ESP32 (Waveshare)
 *
 * Packet format:  [0xDD][type:1][len:1][payload:len][xor_checksum:1]
 *
 * Hub → Display:
 *   DISP_MSG_UPDATE_CAM        (7 bytes: mount_id, state, flags, rssi, cam_flags,
 *                                        sat, run)
 *       cam_flags, sat and run are appended, not squeezed in: the mount status
 *       flags byte has all eight bits spoken for.  A display from before any of
 *       them reads what it knows and stops, so the two boards can be flashed
 *       independently.
 *       `sat` is 0 for a mount on the hub's own radio, or satellite slot + 1.
 *       It rides on every status rather than being its own message, so it
 *       cannot be missed and a mount that roams redraws within one refresh —
 *       the same reasoning as cam_flags.
 *       `run` is the mount's STATUS byte [10] (STATUS_RUN_POSITIONS,
 *       STATUS_RUN_LOOK_AT), for the display's RUN button, or DISP_RUN_UNKNOWN
 *       from a mount whose STATUS stops before it.  A display reads a six-byte
 *       UPDATE_CAM (a hub from before it) as DISP_RUN_UNKNOWN too.
 *   DISP_MSG_SET_DISCONNECTED  (1 byte)
 *   DISP_MSG_UPDATE_PRESET     (3 bytes)
 *   DISP_MSG_UPDATE_CLIENTS    (2 bytes)
 *   DISP_MSG_LIMITS_FOUND     (10 bytes)
 *   DISP_MSG_HOME_COMPLETE     (2 bytes)
 *   DISP_MSG_LIMITS           (17 bytes)
 *
 * Display → Hub:
 *   DISP_MSG_SEND_CMD          (variable: mount_id, cmd, plen, data[plen])
 */

#include <stdint.h>

#define DISP_UART_MAGIC  0xDD
#define DISP_UART_BAUD   460800

// Hub → Display
#define DISP_MSG_UPDATE_CAM        0x01
// Byte 5 of DISP_MSG_UPDATE_CAM.  Only what the DISPLAY needs to draw with —
// the full HEALTH_FLAG_* set stays on the wire to the clients, where it is read
// by people diagnosing a link rather than by a screen deciding on a button.
#define DISP_CAM_BLE_LINKED        0x01   // a camera is paired and connected
// Byte 7 of DISP_MSG_UPDATE_CAM when nothing is known about the mount's run:
// its STATUS has no byte [10].  Never a real value — byte [10] is a bit mask
// of STATUS_RUN_* and those are 0x01 and 0x02.
#define DISP_RUN_UNKNOWN           0xFF
#define DISP_MSG_SET_DISCONNECTED  0x02
#define DISP_MSG_UPDATE_PRESET     0x03
#define DISP_MSG_UPDATE_CLIENTS    0x04
#define DISP_MSG_UPDATE_SLOTS      0x05
#define DISP_MSG_CONFIG_REPORT     0x06   // mount_id(1) + CONFIG_REPORT_PAYLOAD_LEN bytes
#define DISP_MSG_LIMITS_FOUND      0x07   // 10 bytes: mount_id, axis, min(4 BE), max(4 BE)
#define DISP_MSG_HOME_COMPLETE     0x08   //  2 bytes: mount_id, axis
// v2 — look-at / triangulation support
#define DISP_MSG_SUBJECT_LIST      0x09   // 233 bytes: mount_id + 232-byte SUBJECT_LIST payload
#define DISP_MSG_LOOK_AT_STATUS    0x0A   //   2 bytes: mount_id, subject_id (0xFF=none)
#define DISP_MSG_CALIB_PROMPT      0x0B   //   2 bytes: mount_id, CalibPrompt sub_state
#define DISP_MSG_SUBJECT_MASK      0x0C   //   2 bytes: mount_id, valid_mask (bit i = subject slot i occupied)
#define DISP_MSG_LA_MOVE_DIR       0x0D   //   2 bytes: mount_id, direction (0=min/◀, 1=max/▶, 0xFF=stopped)
// v3 — touchscreen pairing (stage 3)
#define DISP_MSG_MOUNT_TABLE       0x0E   //  30 bytes: 5 × MAC(6) — paired-mount table, cameras 1-5
                                          //           (all-zero = unbound); MORE_MOUNTS has the rest
#define DISP_MOUNT_TABLE_CAMS      5
#define DISP_MSG_PAIR_CONFLICT     0x0F   //  13 bytes: cam(1) + new_mac(6) + old_mac(6); cam=0 → dismiss

// Display → Hub
#define DISP_MSG_SEND_CMD          0x10   // variable: mount_id, cmd, plen, data[plen]
#define DISP_MSG_SEL_CAM           0x11   // 1 byte: camera index 0-4 (selected joystick target)
// v3 — touchscreen pairing (stage 3)
#define DISP_MSG_PAIR_DECIDE       0x12   // 8 bytes: cam(1) + decision(1: 1=replace, 0=ignore) + new_mac(6)
#define DISP_MSG_PAIR_FORGET       0x13   // 1 byte: cam — clear that slot's binding (a live mount re-pairs
                                          //         itself within ~5 s; Forget is for retired/dead units)
#define DISP_MSG_GET_MOUNT_TABLE   0x14   // 0 bytes: display requests a DISP_MSG_MOUNT_TABLE push
#define DISP_MSG_HEALTH            0x15   // 36 bytes: display's CMD_HEALTH payload (PayloadHealth
                                          //           wire layout, then fw_info.h's record) — hub
                                          //           wraps it into a CMD_HEALTH packet (mount_id
                                          //           0xFD) and forwards to the PC.  An older hub
                                          //           takes the first 24, an older display sends them
#define DISP_MSG_SAT_NAMES         0x16   // SAT_SLOTS * SAT_NAME_LEN bytes (6*13=78): the satellite
                                          //           names, slot order, each NUL-padded. Empty slot
                                          //           = empty string, and the display then shows the
                                          //           slot number, which is what it did before names
                                          //           existed. UPDATE_CAM says WHICH satellite a
                                          //           mount is on; this says what to call it.

#define DISP_MSG_ON_AIR            0x17   // 9 bytes: which cameras are on air and on preview
                                          //          (on_air.h's marks), at each change and
                                          //          every 5 s
#define DISP_MSG_LOCATION          0x18   // 7 bytes and a name: which location (locations.h),
                                          //          which ones there are, its five cameras,
                                          //          what it is called.  One for each, on
                                          //          DISP_MSG_GET_MOUNT_TABLE and at a change

#define DISP_MSG_MORE_MOUNTS       0x19   // the paired-mount table from camera 6 on: the first
                                          //          camera's number, then up to 13 × MAC(6)
#define DISP_MORE_MOUNTS_MAX       13

#define DISP_MSG_LIMITS            0x1A   // 17 bytes: a mount's limits as it has them, with each
                                          //           of its STATE_REPORTs (LIMITS_FOUND is
                                          //           the end of a find): homed, or not?

#define DISP_UART_MAX_PAYLOAD      80

static inline uint8_t disp_uart_checksum(uint8_t type, uint8_t len,
                                         const uint8_t *data) {
    uint8_t x = type ^ len;
    for (uint8_t i = 0; i < len; i++) x ^= data[i];
    return x;
}

// Send one framed packet over any Arduino Stream.
// Safe to call from any task that owns the Serial object.
template<typename S>
static inline void disp_uart_send(S &serial, uint8_t type,
                                   const uint8_t *payload, uint8_t len) {
    uint8_t hdr[3] = { DISP_UART_MAGIC, type, len };
    serial.write(hdr, 3);
    if (len) serial.write(payload, len);
    uint8_t cs = disp_uart_checksum(type, len, payload);
    serial.write(&cs, 1);
}

/*
 * UPDATE_CAM payload layout (20 bytes, all integers big-endian):
 *   [0]      mount_id  uint8_t
 *   [1..4]   pan       int32_t
 *   [5..8]   tilt      int32_t
 *   [9..12]  slider    int32_t
 *   [13..16] zoom      int32_t
 *   [17]     state     uint8_t
 *   [18]     flags     uint8_t
 *   [19]     rssi      int8_t
 *
 * UPDATE_PRESET payload (3 bytes):
 *   [0] mount_id, [1] pt_preset, [2] sz_preset
 *
 * UPDATE_CLIENTS payload (2 bytes):
 *   [0] tcp_count, [1] ws_count
 *
 * SET_DISCONNECTED payload (1 byte):
 *   [0] mount_id
 *
 * UPDATE_SLOTS payload (7 bytes):
 *   [0]     mount_id
 *   [1..2]  slot_occupied   uint16_t big-endian  (bit i = slot i+1 has a saved position)
 *   [3..4]  slot_at         uint16_t big-endian  (bit i = mount is currently at slot i+1)
 *   [5]     target_slot     uint8_t  (0-based slot index of current move target, 0xFF = none)
 *   [6]     state           uint8_t  (MountState — needed to colour the target dot)
 *
 * SEND_CMD payload (3 + plen bytes):
 *   [0] mount_id, [1] cmd (CmdType), [2] plen, [3..] data
 *
 * SEL_CAM payload (1 byte):
 *   [0] camera index 0-4  (hub uses this to route hardware joystick JOG commands)
 *
 * LIMITS_FOUND payload (10 bytes):
 *   [0]    mount_id
 *   [1]    axis  (AXIS_SLIDER=2, AXIS_ZOOM=3)
 *   [2..5] min_steps  int32_t big-endian
 *   [6..9] max_steps  int32_t big-endian
 *
 * LIMITS payload (17 bytes), all int32_t big-endian but the first; 0 to 0 = none known:
 *   [0]      mount_id
 *   [1..8]   slider min_steps, max_steps
 *   [9..16]  zoom min_steps, max_steps
 */
