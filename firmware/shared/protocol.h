#pragma once
/*
 * Shared packet protocol for camera mount controller.
 *
 * ── SINGLE SOURCE OF TRUTH ──────────────────────────────────────────────────
 * This header is the canonical protocol definition.  Two other sources mirror
 * parts of it and are VERIFIED AGAINST IT by tools/check_protocol.py (run
 * automatically by the pre-commit hook in .githooks/):
 *   - pc_app/comms/protocol.py           (Python enums + encoders/decoders)
 *   - firmware/shared/web_app.h       (JS constants inside the web app)
 * firmware/teensy41_mount/protocol.h is a one-line shim including this file.
 * When you change the protocol: edit HERE first, then update the mirrors —
 * the checker will list exactly what is missing or mismatched.
 * ────────────────────────────────────────────────────────────────────────────
 *
 * Packet format:
 *   [0xAA][0x55][LEN:u8][MOUNT_ID:u8][SEQ_HI:u8][SEQ_LO:u8][CMD:u8][PAYLOAD...][CRC_HI:u8][CRC_LO:u8]
 *
 *   LEN  = number of bytes from MOUNT_ID through end of PAYLOAD (does not include CRC).
 *   CRC  = CRC-16/CCITT-FALSE over bytes from LEN byte through end of PAYLOAD.
 *
 *   MOUNT_ID: 0x00 = broadcast, 0x01-0x05 = individual mounts.
 *   SEQ:      rolling u16 sequence number for ACK/NACK matching.
 */

#include <stdint.h>
#include <stdbool.h>
#include <string.h>

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

#define PKT_START_1         0xAA
#define PKT_START_2         0x55
#define MOUNT_BROADCAST     0x00
#define HUB_SENTINEL        0xFE   // mount_id of a packet to or from the hub itself
#define MOUNT_WIRE          0xFF   // ...of one that never leaves a mount: on the wire between
                                   // its round screen and its Teensy.  The round screen takes
                                   // nothing in with it, so what has it came from there
#define NUM_MOUNTS          20     // camera numbers run from 1 to this.  A screen shows up
                                   // to five of them: its location's (locations.h)
#define NUM_POSITIONS       10
#define PACKET_MIN_SIZE     9
#define PACKET_MAX_PAYLOAD  256   // raised: CMD_SUBJECT_LIST needs 232 bytes

// ---------------------------------------------------------------------------
// STATUS target_slot values
// ---------------------------------------------------------------------------
// 0-9 name the position slot a GOTO_SLOT move is heading for.
//
// On a LOOK-AT mount the grid has no position slots 9 and 10 — slots 0-7 are
// the subjects and 8/9 are the guide arrows — so 8 and 9 are free to report a
// running look-at slider move, and mean that ONLY when look_at_mode is set.
// On any other mount 8 and 9 keep their ordinary meaning of position slots 9
// and 10, so readers must check the mode before interpreting them.
//
// This exists so a client can see which arrow is genuinely running from the
// MOUNT's own telemetry.  Previously the only direction signal was
// CMD_LA_MOVE_DIR, which the hub injects when it relays the command — that
// echoes the hub's intent, so a command lost on the radio still lit the arrow
// for a move that never started.
#define TARGET_SLOT_NONE    0xFF
#define TARGET_SLOT_LA_MIN  8     // look-at slider move running toward min (left arrow)
#define TARGET_SLOT_LA_MAX  9     // look-at slider move running toward max (right arrow)

// In look-at mode slots 8 and 9 hold no stored position — they ARE the ◀/▶
// arrows.  Their slot_at_mask bits therefore carry a different fact from the
// other eight: not "the mount is at the position stored here" but "the slider
// is parked at that end of the rail".  Reported through the same mask so every
// client sees it change the instant the slider leaves the end, whoever moved
// it — a green arrow with the slider mid-rail is a lie about where the rig is.
#define SLOT_LA_LEFT_END    8
#define SLOT_LA_RIGHT_END   9

// CMD_STATE_REPORT payload size (10 slots × 16 bytes + 22 bytes metadata = 182)
#define STATE_REPORT_PAYLOAD_LEN  182
// The Teensy does not send that 182-byte form: the slot POSITIONS in it are not
// needed by anyone and are the bulk of it, so it sends a short report instead.
//
// That short report was 6 bytes — masks and presets — and carried no LIMITS.
// The mount keeps its limits in EEPROM and restores them at boot, so it has
// always known them; it just never said so, and CMD_LIMITS_FOUND only fires
// when a limit find actually runs.  A client that started afterwards therefore
// had no way to learn them: reopening the PC app greyed out every control that
// needs a calibrated rail until the operator ran find-limits again.
//
// 22 = the 6, plus slider and zoom min/max as int32.  Read length-tolerantly:
// 6 is still a valid report from an older mount and means "limits unknown",
// which is also what 0/0 means in the fields below.
#define STATE_REPORT_LITE_LEN       6
#define STATE_REPORT_LIMITS_LEN    22
// CMD_SAVE_SPEEDS payload size (4 PT + 4 SL + 1 ZM) × 8 bytes = 72
#define SAVE_SPEEDS_PAYLOAD_LEN    72
// CMD_CONFIG_REPORT payload size: 1 orientation byte + 72 speed bytes + 2 stall thresholds = 75
// 77 since the slider tilt was added at [75..76]; the decoder accepts 73 and 75
// from older firmware and reads a level rail in that case.
// 79 since the slider end margin was added at [77..78], uint16 whole mm.
#define CONFIG_REPORT_PAYLOAD_LEN  79
// 83 with the slider's and the zoom's find speed at [79..80] and [81..82],
// uint16.  A length of its own: the hub hands the display the first
// CONFIG_REPORT_PAYLOAD_LEN of whatever comes, and takes nothing shorter.
#define CONFIG_REPORT_FIND_SPEED_LEN  83

// How fast an axis runs at its end stops, in a find and in a homing: slider in
// mm/s, zoom in degrees of its motor a second, as in the speed presets.
//
// A setting for the same reason as the end margin above.  StallGuard reads the
// load from the voltage the turning motor makes, so there is a speed below which
// a stop looks much like free running, and which one that is depends on the
// motor, its current and what it moves.  The defaults are what was compiled in
// before, so a threshold found at that speed still holds.
#define FIND_SPEED_SLIDER_DEFAULT  25
#define FIND_SPEED_SLIDER_MIN      10
#define FIND_SPEED_SLIDER_MAX      50
#define FIND_SPEED_ZOOM_DEFAULT    180
#define FIND_SPEED_ZOOM_MIN        90
#define FIND_SPEED_ZOOM_MAX        900
// And the StallGuard threshold that goes with each of those two speeds, tried out on
// a mount with a 1.3 m rail and a 12-40 mm lens (2026-12-23).  The load readings rise
// with the speed, so a threshold belongs to its speed: change both, or neither.
#define STALL_THRESHOLD_SLIDER_DEFAULT  40
#define STALL_THRESHOLD_ZOOM_DEFAULT    70

// How far the usable rail is held back from EACH stall, in whole millimetres.
//
// Per-mount and settable, because finding the right value is a matter of trying
// one and listening — and a compile-time constant makes every attempt a Teensy
// flash, which on this rig means the board out, re-homed, ref 0/0 and
// recalibrated. See SLIDER_END_MARGIN_MM_MIN for why it has a floor.
#define SLIDER_END_MARGIN_MM_DEFAULT  30
// Below the jog back-off the soft limit a JOG respects would sit further out
// than the limit a GOTO drives to, and jogging could reach past where a recall
// is allowed. LIMIT_BACK_OFF is 300 steps ≈ 1.9 mm, so 3 mm clears it.
#define SLIDER_END_MARGIN_MM_MIN       3
#define SLIDER_END_MARGIN_MM_MAX     200

// Pairing management payload sizes (mirror the disp_uart.h DISP_MSG_* messages)
// The first and the last of these had five entries on a hub from before there were
// camera numbers above 5: a client takes as many as come, and one from then reads
// the five it knows.
#define MOUNT_TABLE_PAYLOAD_LEN    (NUM_MOUNTS * 6)   // MAC(6) each; an all-zero slot = unbound
#define PAIR_CONFLICT_PAYLOAD_LEN  13   // cam(1) + new_mac(6) + old_mac(6)
#define MOUNT_ROUTE_PAYLOAD_LEN    NUM_MOUNTS   // one byte per cam: 0 = direct, N = via satellite N
// Satellite location names, so a client can say "via Foyer" instead of "via
// SAT 2".  The slot number is an artefact of TCP accept order and means nothing
// to anyone standing in the building; the name is the thing an operator can act
// on.  Kept the same 12 characters + NUL the hub and satellite already agree on
// for the AP SSID (HUB_NAME_MAX), so one name works everywhere it is shown.
#define SAT_NAME_MAX               12
#define SAT_NAME_LEN               13   // SAT_NAME_MAX + NUL
// Mirrors MAX_SATELLITES in the hub sketch, which static_asserts against this.
// It lives here because it sizes a wire payload, and a payload length that only
// one end knows is how a parser starts reading the next packet's header.
#define SAT_SLOTS                   6
// kind(1) + txfail(2) + reinits(2) + rx_stale_s(2) + tx_stale_s(2)
//        + tx_refused(2) + last_tx_err(2) + wifi_restarts(1)
// The last two were added after the first real capture: txfail stayed frozen
// across a three-minute outage, which means the sends were never reaching the
// send callback at all — esp_now_send() was refusing them synchronously.  The
// count says how often, and the esp_err_t says which refusal.
#define MOUNT_EVENT_PAYLOAD_LEN     14

// CMD_MOUNT_OUTAGE: 12 bytes per mount, in mount order.
//   [0..1]  count      u16  outages since hub boot
//   [2..5]  total_s    u32  seconds uncontrollable, summed
//   [6..7]  min_s      u16  shortest outage
//   [8..9]  max_s      u16  longest outage
//   [10]    flags      bit0 = this mount is uncontrollable RIGHT NOW
//   [11]    reserved

#define MOUNT_OUTAGE_PER_MOUNT      12
#define MOUNT_OUTAGE_PAYLOAD_LEN    (NUM_MOUNTS * MOUNT_OUTAGE_PER_MOUNT)
#define MOUNT_OUTAGE_FLAG_NOW       0x01

// CMD_HUB_NET: what arrived through the hub's network port in one window, and
// the TCP connections it holds.  Big-endian.
//
// From 16:42:15 on 2026-10-12 the hub ran its loop at a third of the speed it
// had held for two weeks, and everything arriving over the wire came late — the
// PC's commands, both satellites' reports — while everything it sent left on
// time.  Its W5500 passes every frame it accepts across SPI to the processor
// that runs the rig, and nothing counted them, so nothing could say whether the
// venue's network had started sending the hub more.  Counted in
// shared/net_rx_count.h.
//   [0..3]   window_ms    u32  how long the counts below cover
//   [4..7]   to_hub       u32  frames addressed to the hub
//   [8..11]  broadcast    u32  frames to every device on the segment
//   [12..15] multicast    u32  frames to a group address
//   [16..19] not_hub      u32  frames for another device (0 while the W5500 filters)
//   [20..23] bytes        u32  all of those frames, in bytes
//   [24..25] refused      u16  frames the hub's network stack turned away (busy)
//   [26]     link         HUB_NET_LINK_ bits; 0 = no wire up (the XIAO has none).
//                         Without HUB_NET_LINK_COUNTED the counts are not counts:
//                         nothing sat in front of the interface to take them.
//   [27]     tcp_now      TCP clients now: the PC app and each satellite's web link
//   [28]     ws_now       web-app pages connected straight to the hub now
//   [29]     tcp_opened   connections accepted in the window      (stops at 255)
//   [30]     tcp_dropped  connections that ended in the window    (stops at 255)
//   [31]     tcp_refused  connections turned away, every slot full (stops at 255)
//   [32..35] tcp_last_ip  where the last accepted connection came from; 0 = none yet
//   [36..53] the busiest sender in the window, HUB_NET_TOP_LEN bytes:
//              [0..5] MAC  [6..9] IPv4 (0 = none seen)  [10] HUB_NET_TO_ of its
//              last frame  [11] HUB_NET_P_ of its last frame  [12..13] port:
//              the UDP/TCP destination port, the IPv4 protocol number (P_IP4),
//              the IPv6 next header (P_IP6), the ARP operation (P_ARP), or the
//              ethertype (P_OTHER)  [14..17] frames u32 (0 = no such sender)
//   [54..71] the next busiest, the same layout
#define HUB_NET_TOP_OFF       36
#define HUB_NET_TOP_LEN       18
#define HUB_NET_PAYLOAD_LEN   72
#define HUB_NET_LINK_UP       0x80
#define HUB_NET_LINK_FULL     0x40   // full duplex; clear on an up link = half duplex
#define HUB_NET_LINK_COUNTED  0x20   // the counter was in front of the interface
#define HUB_NET_LINK_100      0x02
#define HUB_NET_LINK_10       0x01
#define HUB_NET_TO_HUB        0
#define HUB_NET_TO_ALL        1      // broadcast
#define HUB_NET_TO_GROUP      2      // multicast
#define HUB_NET_TO_OTHER      3      // another device's unicast
#define HUB_NET_P_NONE        0
#define HUB_NET_P_ARP         1
#define HUB_NET_P_UDP4        2
#define HUB_NET_P_TCP4        3
#define HUB_NET_P_IP4         4
#define HUB_NET_P_UDP6        5
#define HUB_NET_P_IP6         6
#define HUB_NET_P_OTHER       7

// Camera and position names, held by the hub so every PC app and phone shows
// the same ones (CMD_NAMES_GET / NAME_SET / NAMES / NAMES_REV).
//
// Everything about names is keyed by CAMERA NUMBER, never by a row on somebody's
// screen: one device may show cameras 1-5 and another 6-10, and each asks for,
// and edits, its own.
// NAMES_MAX_CAMS is what the hub keeps — not NUM_MOUNTS, which is what it
// drives — and it is 32 because the hub tracks cameras in 32-bit masks.
#define NAMES_MAX_CAMS             32
#define NAMES_SLOTS                10   // position names per camera (NUM_POSITIONS)
// UTF-8 BYTES, not characters.  Real names run to a word or two ("Balcony",
// "Piano"); 20 bytes is room for three words, and it keeps one camera's whole
// record (2 + 11 × (1 + 20) = 233 bytes) inside one packet.
#define NAME_MAX_BYTES             20
#define NAME_SLOT_CAMERA         0xFF   // NAME_SET slot: the camera's own name
// rev(4, BE) + cameras with any name(1) + NAMES_MAX_CAMS(1) + NAMES_SLOTS(1)
// + NAME_MAX_BYTES(1).  The limits travel with it so a client never needs to
// guess what the hub it is talking to can hold.
#define NAMES_REV_PAYLOAD_LEN       8

#define MOUNT_EVENT_ISOLATED        1   // restarted itself: no RX and no TX
// Transmit wedged one-way — sends failing fast while RX stayed healthy, so the
// isolation restart could never fire.  Recovered with a WiFi-level restart
// rather than a reboot, and reported afterwards because a wedged mount cannot
// report at the time.  rx_stale_s is 0 by definition here: RX was fine, which
// is exactly why the old rule missed it.
#define MOUNT_EVENT_TX_WEDGE        2
// The same wedge, escalated to a full chip reboot because the WiFi-level
// restart did not hold.  Measured 2026-08-11: 99 consecutive WiFi restarts on
// one mount left the failure rate at 12/s throughout, and a single esp_restart()
// cleared it for hours at a byte-identical -76 dBm / -99 dBm noise floor.  So
// something survives esp_wifi_stop()/start() that does not survive a boot, and
// only the boot is a remedy.
#define MOUNT_EVENT_TX_WEDGE_REBOOT 3
// The stack refused sends with ESP_ERR_ESPNOW_NO_MEM for NOMEM_RESTART_MS with
// not one accepted in between, and the mount rebooted at once instead of
// climbing the reinit / WiFi-restart rungs.  Neither rung has ever cleared this
// on a mount: to 2026-09-22 all 28 mount wedges were the stack refusing sends
// (165-597 refusals each), and all 21 WiFi-level restarts among them were
// followed by a reboot 12-13 s later.  The ladder was spending 35-65 s arriving
// at the one remedy that works.
//
// The payload is the common 14 bytes above, then MOUNT_EVENT_NOMEM_SNAP_LEN
// bytes describing the moment of the FIRST refusal, taken before anything
// reacted to it — the only picture of the fault itself that any node has
// captured.  A reader that knows only the 14-byte form still reads those right.
//
//   [14..17] uptime_s at the first refusal                            u32
//   [18..21] sends the stack had accepted this boot                   u32
//   [22..23] ms since the last send-complete callback, either status  u16 sat
//   [24..25] ms since the last send the stack accepted                u16 sat
//   [26..27] ms since the last frame received                         u16 sat
//   [28..29] in flight: accepted minus callbacks                      u16 sat
//   [30..31] leak floor                                               u16 sat
//   [32..35] internal RAM free                                        u32 bytes
//   [36..39] internal RAM lowest this boot                            u32 bytes
//   [40..43] internal RAM largest free block                          u32 bytes
//   [44]     WiFi primary channel at that moment                      u8
//   [45]     the channel the hub peer is configured on                u8
//   [46..47] worst loop pass in the current health window, ms         u16
//   [48]     the loop section that owned it (MSEC_* in the mount)     u8
//   [49]     BLE activity, MOUNT_NOMEM_BLE_* bits                     u8
//   [50]     command byte of the send that was refused                u8
// ...then counted from that first refusal to the reboot (kind 4) or to the end
// of the run (kind 5):
//   [51..52] send-complete callbacks                                  u16 sat
//   [53..54] frames received                                          u16 sat
//   [55..56] sends refused                                            u16 sat
//
// Since 2026-09-23 the mount tries to end a run before it reboots, and the
// event carries what it tried after the snapshot — MOUNT_EVENT_NOMEM_LADDER_LEN
// bytes, all times in ms from the first refusal, 0xFFFF for a step not taken:
//   [57]     steps taken, MOUNT_NOMEM_STEP_* bits                     u8
//   [58]     what the BLE pause stopped, MOUNT_NOMEM_BLE_* bits       u8
//   [59..60] when BLE was taken off the radio                         u16
//   [61..62] when what the stopped scan had collected was freed       u16
//   [63..64] when the internal-RAM reserve was released               u16
//   [65..66] when the run ended (kind 5) or the reboot fired (kind 4) u16
//   [67..68] bytes of reserve released                                u16
//   [69..72] internal RAM free right after the scan was freed         u32
//   [73..76] internal RAM free right after the reserve was released   u32
#define MOUNT_EVENT_NOMEM_REBOOT        4
// A run the ladder ENDED — a send was accepted after at least one step acted —
// so the mount never rebooted.  Same payload as kind 4, sent as soon as the
// radio works again, because this time there is no reboot to report it after.
#define MOUNT_EVENT_NOMEM_CURED         5
#define MOUNT_EVENT_NOMEM_SNAP_LEN      43
#define MOUNT_EVENT_NOMEM_LADDER_LEN    20
#define MOUNT_EVENT_NOMEM_PAYLOAD_LEN   77
static_assert(MOUNT_EVENT_NOMEM_PAYLOAD_LEN ==
              MOUNT_EVENT_PAYLOAD_LEN + MOUNT_EVENT_NOMEM_SNAP_LEN +
              MOUNT_EVENT_NOMEM_LADDER_LEN,
              "the NO_MEM event is the common 14 bytes, the snapshot, the ladder");
#define MOUNT_NOMEM_STEP_BLE_PAUSED     0x01   // a scan or connect attempt was stopped
#define MOUNT_NOMEM_STEP_SCAN_FREED     0x02   // ...and what the scan held was freed
                                               // (older firmware only: the scan now keeps
                                               // nothing, so there is nothing to free)
#define MOUNT_NOMEM_STEP_RESERVE        0x04   // the internal-RAM reserve was released
#define MOUNT_NOMEM_STEP_NO_RESERVE     0x08   // its turn came and none was held
// WiFi and BLE share one radio on the S3, arbitrated in software.  Whether BLE
// was busy at the moment the stack started refusing is a question the log has
// never been able to answer, so it is asked here, not assumed either way.
#define MOUNT_NOMEM_BLE_SCANNING        0x01
#define MOUNT_NOMEM_BLE_CONNECTING      0x02
#define MOUNT_NOMEM_BLE_LINKED          0x04
#define MOUNT_NOMEM_BLE_BONDED          0x08
// A run of sends that went out and got no answer — every send-complete callback
// a failure — ended by a send getting through, with no reboot.  Measured
// 2026-10-02: every mount has these 2-4 times a day, about 7 s and 45 sends
// long, ending after exactly one ESP-NOW restart.  The hub's sends to it fail in
// the same seconds and the PC greys the mount.  The PC sees only the silence,
// and nothing at the rig reads the mount's serial port, so this is the mount's
// own account, sent as soon as it can be.  Built to tell apart:
//   kept hearing the hub, its own sends unanswered   -> the way back to the hub
//   heard nothing either                             -> its own radio, or the air
//   send results kept coming, each a failure         -> frames went out unanswered
//   send results stopped coming                      -> the transmit path stalled
//   the channel moved, or the camera's BLE link
//   dropped or was busy                              -> the shared radio
// Only runs of MOUNT_LINK_RUN_MIN_FAILS or more: a lone failure is routine.
// See shared/link_run.h, which measures it.
//
// The payload is the common 14 bytes, then MOUNT_EVENT_LINK_RUN_LEN bytes.
// Times are ms from the first failure: u16, 0xFFFE meaning "65.5 s or later",
// 0xFFFF (MOUNT_LINK_T_NEVER) meaning it did not happen in the run.
//   [14..17] uptime_s at the first failure                              u32
//   [18..21] the run: first failure to the first success, ms            u32
//   [22..23] sends that failed in the run                               u16 sat
//   [24..25] sends the stack refused outright in the run                u16 sat
//   [26..27] ms from the last good send to the first failure            u16 sat
//   [28..29] ms from the last frame heard to the first failure          u16 sat
//   [30..31] frames heard during the run                                u16 sat
//   [32..33] when the first of those was heard                          u16 time
//   [34..35] longest wait between two send results in the run, ms       u16 sat
//   [36..37] sends in flight just after the first failure               u16 sat
//   [38..39] first hub-peer refresh                                     u16 time
//   [40..41] first ESP-NOW restart                                      u16 time
//   [42..43] first WiFi-level restart                                   u16 time
//   [44..45] first scan for a base                                      u16 time
//   [46]     hub-peer refreshes in the run                              u8 sat
//   [47]     ESP-NOW restarts in the run                                u8 sat
//   [48]     WiFi channel just after the first failure (0 = not read)   u8
//   [49]     WiFi channel at the end (0 = not read)                     u8
//   [50]     the channel the hub peer is configured on                  u8
//   [51]     BLE just after the first failure, MOUNT_NOMEM_BLE_* bits   u8
//   [52]     BLE at the end                                             u8
//   [53]     times the camera's BLE link dropped in the run             u8 sat
//   [54..55] camera notifications received in the run                   u16 sat
//   [56]     rssi of the last frame heard before the run, dBm           i8
//   [57]     its noise floor, dBm                                       i8
//   [58]     rssi of the first frame heard in the run (if [32] is a time) i8
//   [59]     its noise floor                                            i8
//   [60..63] internal RAM free just after the first failure             u32
#define MOUNT_EVENT_LINK_RUN            6
#define MOUNT_EVENT_LINK_RUN_LEN        50
#define MOUNT_EVENT_LINK_PAYLOAD_LEN    64
static_assert(MOUNT_EVENT_LINK_PAYLOAD_LEN ==
              MOUNT_EVENT_PAYLOAD_LEN + MOUNT_EVENT_LINK_RUN_LEN,
              "the link-run event is the common 14 bytes and the run");
#define MOUNT_LINK_RUN_MIN_FAILS        8
#define MOUNT_LINK_T_NEVER              0xFFFF
// ...and since 2026-10-05, a tail: what the radio was doing around the run.
// cam5's first reports showed every blackout was its own radio scanning
// channels (1 -> 10 against a base on 11) while none of the mount's reasons to
// scan applied.  So the mount now keeps, all the time, the last scan its own
// code started and why, the last time its radio left the base channel for any
// reason, and the WiFi driver's last few events, and hands them to the next
// report.  A cause comes before its run, so none of this waits for one to
// open.  A reader that knows only the 64-byte form still reads that part.
//   [64..67]  the run's first failure, uptime ms: the times below are against it  u32
//   [68..71]  the last scan the mount's code started, uptime ms (0 = none)    u32
//   [72]      what started it, MOUNT_SCAN_* (0 = none since boot)             u8
//   [73..76]  the base silence that scan's decision saw, ms.  SIGNED: below  i32
//             zero is a frame stamped after the clock was read
//   [77..80]  the radio last left its base channel, uptime ms (0 = never)     u32
//   [81]      the channel it was on then                                     u8
//   [82..85]  back on the base channel, uptime ms (0 = not since)             u32
//   [86..87]  scans the mount's code started since boot                      u16 sat
//   [88..89]  scans the WiFi driver finished since boot                      u16 sat
//   [90..91]  times the radio left its base channel since boot               u16 sat
//   [92]      networks the last finished scan saw                            u8 sat
//   [93]      WiFi events in the list below, 0-MOUNT_LINK_WEV_SLOTS          u8
//   [94..123] the last WiFi events, oldest first, 6 bytes each:
//             MOUNT_WEV_* u8, the core's own event id u8, uptime ms u32
#define MOUNT_EVENT_LINK_TAIL_LEN       60
#define MOUNT_EVENT_LINK_PAYLOAD_LEN_V2 124
static_assert(MOUNT_EVENT_LINK_PAYLOAD_LEN_V2 ==
              MOUNT_EVENT_LINK_PAYLOAD_LEN + MOUNT_EVENT_LINK_TAIL_LEN,
              "the link-run event v2 is the v1 event and the radio tail");
// The stall events (MOUNT_EVENT_NOMEM_REBOOT and _CURED) carry the same radio
// tail after their ladder, since 2026-10-07, anchored at the stall's FIRST
// REFUSAL: did a scan start, did the radio leave its channel, what did the
// WiFi driver do, just before the radio stopped finishing sends?  A stall
// reboots the mount, which would wipe all of it, so for that kind it rides
// across the restart in RTC memory.  A 77-byte stall event is the old form.
#define MOUNT_EVENT_NOMEM_PAYLOAD_LEN_V2 137
static_assert(MOUNT_EVENT_NOMEM_PAYLOAD_LEN_V2 ==
              MOUNT_EVENT_NOMEM_PAYLOAD_LEN + MOUNT_EVENT_LINK_TAIL_LEN,
              "the stall event v2 is the v1 event and the radio tail");
#define MOUNT_LINK_WEV_SLOTS            5
#define MOUNT_SCAN_BOOT                 1   // the one choice of base at power-on
#define MOUNT_SCAN_SILENT               2   // the base went quiet (BASE_SILENT_MS)
#define MOUNT_SCAN_RESCAN               3   // the hub asked: a satellite came back
#define MOUNT_SCAN_SETUP                4   // the SETUP screen opened
#define MOUNT_SCAN_BUTTON               5   // SCAN pressed on the SETUP screen
#define MOUNT_WEV_OTHER                 0
#define MOUNT_WEV_SCAN_DONE             1
#define MOUNT_WEV_STA_START             2
#define MOUNT_WEV_STA_STOP              3
#define MOUNT_WEV_STA_CONNECTED         4
#define MOUNT_WEV_STA_DISCONNECTED      5
#define MOUNT_WEV_WIFI_READY            6
#define MOUNT_WEV_WIFI_OFF              7
// rssi min/mean/max (3 × int8) + noise floor min/mean/max (3 × int8)
// + frames the window was measured over (2) + frames the receive queue refused
// (2).  Signed dBm throughout; a report with frames == 0 means nothing was heard
// at all, which is itself the answer.
//
// The refused count sits here because it is the same question one layer up: a
// frame can be heard perfectly, acknowledged at the MAC layer, and then dropped
// because the application queue was full — leaving both ends reporting success
// for a command that never happened.
// ...then tx_attempts(2) + tx_failed(2) for the same window.
//
// Failures were counted and attempts were not, so a raw failure count could not
// be read: mount 5 shows ~10x the failures of the mounts beside it, and it also
// TRANSMITS about three times as much, because it is the one with a camera.
// Whether its radio is worse or merely busier is a division nobody could do.
// tx_failed here is failures AND refusals — the two halves of "did not go out".
#define RF_REPORT_PAYLOAD_LEN       14
// ── Mount presence: one number, shared, because two ends must agree ────────
// How often a mount re-sends STATUS when nothing has changed, and how long a
// hub waits before calling it gone.  These are two halves of one contract and
// they used to live in different files with no link between them: the mount
// sent STATUS at 10 Hz and the hub timed out at 3 s, which worked only because
// 3 s was thirty times the interval.
//
// Cutting the mount to a 5 s refresh made every ordinary gap exceed that
// timeout, so the hub declared a healthy mount disconnected between every pair
// of packets — the display flapped it in and out and the log filled with
// "mount N ONLINE" every five seconds.  A second threshold, the hub's own
// alive-check, broke the same way at the same time for the same reason.
//
// So they live here, together, derived from one another.  Three missed refreshes
// plus a second of slack: long enough that a lost packet is not an outage, short
// enough to notice a real one well inside any show cue.
#define MOUNT_STATUS_REFRESH_MS    5000UL
#define MOUNT_PRESENCE_TIMEOUT_MS  (3UL * MOUNT_STATUS_REFRESH_MS + 1000UL)

// A gap this long in a mount's traffic counts as an outage.
//
// The floor is set by the mount's own STATUS cadence, not by choice: a mount
// speaks every MOUNT_STATUS_REFRESH_MS, so the hub cannot resolve a gap shorter
// than one missed status however it is measured.  1.5x that is one status
// definitely missed plus margin for jitter — an interruption the operator would
// have felt, rather than a late packet.
//
// This is worth stating plainly because it bounds what the numbers can mean: a
// three-second dropout is real and this will not see it.  Reporting such an
// outage as "none" would be worse than reporting the limit.
#define MOUNT_OUTAGE_MIN_MS  (MOUNT_STATUS_REFRESH_MS + MOUNT_STATUS_REFRESH_MS / 2)
// ── Base presence: the same contract, pointing the other way ───────────────
// How often a base (hub or satellite) sends its heartbeat, and how long a mount
// waits in silence before deciding that base has gone and scanning for another.
//
// Kept together for the same reason as the pair above, which drifted apart and
// cost a day: a mount cannot know a hub's heartbeat interval unless it is
// written down somewhere both can see.
//
// Three missed heartbeats. Long enough that ordinary loss is not a failover,
// short enough that a mount whose only base has died — which is every mount in
// a room reached by one satellite — is looking for another within seconds
// rather than within half a minute.
#define BASE_HEARTBEAT_MS   2000UL
#define BASE_SILENT_MS      (3UL * BASE_HEARTBEAT_MS)
// ── Look-at RUN: owned by the mount ────────────────────────────────────────
// CMD_START_LOOK_AT_MOVE payload gained a 4th byte, `repeat`.  With it set the
// mount ping-pongs the slider itself: when a leg finishes it flips direction and
// starts the next one locally, without asking anyone.
//
// It used to ask. The mount ended a leg, streamed that fact 10 Hz across the
// radio, the PC app noticed look_at_active go false and sent the next leg back —
// a full round trip, through a satellite, for a decision the mount had already
// made. Two chances to lose a packet, and if either was lost the run stalled
// forever waiting for an instruction that was never coming.
//
// THE SAFETY NOTE THAT MATTERS: that round trip was also, accidentally, a
// deadman. The run advanced only while the PC could reach the mount, so pulling
// the hub stopped it. Owning the run locally removes that, so it is replaced
// explicitly here — and the mount's existing WATCHDOG_MS (10 s, E-STOP to the
// Teensy on total silence) remains underneath as the hard backstop. This is the
// softer one: stop repeating, let the current leg finish, no abrupt halt.
#define RUN_DEADMAN_MS      8000UL
// offered(4) + attempts(4) + sent(4) + refused(4), all cumulative since boot,
// then the three commands most offered in the last window as cmd(1)+count(2).
//
// The totals alone raised a question they could not answer: a healthy relay
// showed 312 frames offered per 10 s, dead steady, against ~3.6/s that could be
// accounted for from the hub's heartbeat and the PC app's polling. Eight times
// more traffic than anyone had ordered, and no way to see what it was — two
// guesses at it were wrong before this was written.
// 25 was offered/attempts/sent/refused (16) + three top commands (9).
// 33 since the send-callback counters were appended at [25..32]: callbacks(4),
// leak floor(2), callback-stall ms(2), sends held back(2). A client accepts any
// of these lengths and reads
// the tail only when it is there, so a satellite and a PC app updated at
// different times still talk — the same trick as the 75/77/79-byte
// CONFIG_REPORT. SAT_DOWNLINK_MIN_LEN is what a reader must require.
#define SAT_DOWNLINK_MIN_LEN       25
#define SAT_DOWNLINK_PAYLOAD_LEN   35
#define SAT_DOWNLINK_TOP_CMDS       3
#define SAT_HELLO_PAYLOAD_LEN      SAT_NAME_LEN                // satellite → hub
#define SAT_NAMES_PAYLOAD_LEN      (SAT_SLOTS * SAT_NAME_LEN)  // hub → clients
// The same packet, with each slot's IPv4 address appended after the names
// block.  Kept as a separate length rather than growing the one above, because
// both lengths have to stay meaningful: the hub sends the long form and a
// client accepts either, so a hub and a PC app updated at different times
// still talk.  Same trick as the 75/77-byte CONFIG_REPORT.
#define SAT_IP_LEN                  4                          // IPv4, network order
#define SAT_TABLE_PAYLOAD_LEN      (SAT_NAMES_PAYLOAD_LEN + SAT_SLOTS * SAT_IP_LEN)
// Longest BMD camera-control command we will relay.  Theirs are a 4-byte header
// plus payload padded to a 4-byte boundary; 40 covers everything in the
// published protocol with room to spare, and bounds the mount's buffer.
#define CAM_CONTROL_MAX_LEN        40
#define PAIR_DECIDE_PAYLOAD_LEN     8   // cam(1) + decision(1) + new_mac(6)

// v2 look-at subject constants
#define MAX_SUBJECTS            8
#define MAX_SLIDER_MOVES        8
#define SUBJECT_NAME_LEN        16
// Wire layout per subject record: valid(1) + name(16) + x_mm(4f) + y_mm(4f) + z_mm(4f) = 29 bytes
#define SUBJECT_RECORD_LEN      29
#define SUBJECT_LIST_PAYLOAD_LEN  (MAX_SUBJECTS * SUBJECT_RECORD_LEN)   // 232
// CMD_SET_REF's subject_id when it names no subject: "here is 0° / 0°", the
// manual reference behind every Set Ref 0/0 button.  0-7 instead work the
// reference out from that stored subject, assuming the camera is aimed at it,
// and refuse a subject that is not stored.  The web app sent 0 here from RC2
// until 2026-10-15, so its Set Ref 0/0 never set anything.
#define SET_REF_MANUAL          0xFF

// ---------------------------------------------------------------------------
// Commands
// ---------------------------------------------------------------------------

typedef enum : uint8_t {
    // PC -> Mount
    CMD_JOG              = 0x01,
    CMD_GOTO             = 0x02,
    CMD_SAVE_POS         = 0x03,   // legacy — use CMD_STORE_POS
    CMD_SET_SPEED_PRESET = 0x04,
    CMD_SET_LIMITS       = 0x05,
    CMD_FIND_LIMITS      = 0x06,
    // 1 byte of flags, optionally followed by int16 slider tilt in TENTHS of a
    // degree, signed, positive = rail rises with increasing slider position.
    //
    // The look-at solver models both camera positions as lying on the X axis at
    // equal height — "w = origin_A - origin_B = (xa - xb, 0, 0)".  On a rail
    // that is not level that is simply untrue: at 21 degrees the camera climbs
    // 358 mm for every metre travelled, and over a 2 m calibration baseline the
    // two viewpoints differ by 717 mm VERTICALLY, which the maths places at the
    // same height.  Triangulation from two rays anchored in the wrong places
    // does not converge on the subject, and tracking then drifts by degrees.
    //
    // A mount sending only the flags byte is read as 0 (level), so old senders
    // keep working and a level rig is unaffected.
    //
    // Bytes [3..4] are uint16 slider end margin in whole millimetres, and are
    // optional in the same way and for the same reason: the hub display sends
    // the flags byte alone, and an Apply from the display must not silently
    // reset the rail's end margin any more than it may level the rail. A sender
    // that omits them leaves the stored margin alone.
    //   payload: flags(1) [ + tilt_tenths_deg(2) [ + end_margin_mm(2) ] ]
    CMD_SET_ORIENTATION  = 0x07,
    CMD_E_STOP           = 0x08,
    CMD_GET_STATUS       = 0x09,
    // 4 bytes: the sender's millis(), which the Teensy sends back in its PONG.  The
    // hub's own, every 2 s, goes on with what is on air (PING_MARKS_LEN, on_air.h) for
    // the mount's round screen.
    CMD_PING             = 0x0A,
    CMD_GET_STATE        = 0x0B,   // request full state dump (slots + presets + limits)
    CMD_STORE_POS        = 0x0C,   // store current position in slot N (1 byte: slot 0-9)
    CMD_CLEAR_POS        = 0x0D,   // clear slot N (1 byte: slot 0-9)
    CMD_SET_ACTIVE_PRESET= 0x0E,   // change active preset (2 bytes: group, preset 1-4)
    CMD_SAVE_SPEEDS      = 0x0F,   // write 9 speed presets to EEPROM (72 bytes)
    CMD_GOTO_SLOT        = 0x10,   // recall stored position by slot index (2 bytes: slot 0-9, pt_preset 1-4)
    CMD_MOVE_REL         = 0x11,   // move relative to current position — same payload as CMD_GOTO (17 bytes)
    CMD_GET_CONFIG       = 0x12,   // request speed presets + orientation from mount (no payload)
    CMD_FIND_HOME        = 0x13,   // home one axis to its min end stop (1 byte: axis)
    // Set and persist an axis's StallGuard threshold and, in two bytes more, its
    // find speed (FIND_SPEED_*): axis(1) + threshold(1) [ + find_speed(2) ].
    // CMD_FIND_LIMITS and CMD_FIND_HOME take the same two after their axis, and
    // keep them too.  A sender that leaves the speed out leaves it alone, and a
    // threshold of 0 does the same, so either can be set without the other.
    CMD_SET_STALL_THRESHOLD = 0x14,
    CMD_GET_POSITION     = 0x15,   // request an immediate CMD_POSITION reply (no payload)

    // PC -> Mount  (v2 — look-at tracking)
    CMD_ADD_SUBJECT_START  = 0x20,  // begin subject calibration: subject_id(1) + name(16) = 17B
    CMD_ADD_SUBJECT_SET_A  = 0x21,  // record point A at slider home (no payload)
    CMD_ADD_SUBJECT_SET_B  = 0x22,  // record point B at slider max (no payload)
    CMD_ADD_SUBJECT_ABORT  = 0x23,  // cancel calibration in progress (no payload)
    CMD_DELETE_SUBJECT     = 0x24,  // delete subject: subject_id(1)
    CMD_SET_REF            = 0x25,  // set pan/tilt session reference: subject_id(1) or SET_REF_MANUAL
    CMD_SET_SLIDER_MOVE    = 0x26,  // store slider move: slot(1)+start_mm(4f)+end_mm(4f)+preset(1) = 10B
    CMD_START_LOOK_AT_MOVE = 0x27,  // start tracking: subject_id(1)+direction(1)+speed_preset(1) = 3B
    CMD_SWITCH_SUBJECT     = 0x28,  // switch tracking target mid-move: subject_id(1)
    CMD_GET_SUBJECTS       = 0x29,  // request subject list (no payload)
    // Cycle this mount's stored positions until told otherwise — go to each in
    // slot order, on to the next the moment it is there.  No payload.  The
    // MOUNT runs it (its ESP32 bridge, shared/pos_run.h), not the client that
    // asked, so it carries on when a phone locks or the PC app closes, and
    // every client sees it in STATUS byte [10].  Ended by CMD_STOP_RUN, by
    // anything that means the operator has taken over — a jog that moves an
    // axis, E-STOP, a goto — or by the mount losing every base for
    // RUN_DEADMAN_MS.  Consumed by the bridge; never reaches the Teensy.
    CMD_START_RUN          = 0x2A,
    // End this mount's run, either kind, and nothing more: the leg under way
    // finishes where it was going.  No payload.  Stop was a zero jog, but a
    // zero jog is also the PC's speed-preset announcement and every screen's
    // safety stop on its way out, so it ended runs nobody meant to end.
    // Consumed by the bridge; never reaches the Teensy.
    CMD_STOP_RUN           = 0x2B,
    // ◀ / ▶ with no subject: run the slider to that end of the rail and aim at
    // nothing — pan/tilt stay with whoever has them (nobody, the joystick, CV
    // tracking).  CMD_SWITCH_SUBJECT on the way takes the aim over from wherever
    // the camera points.  direction(1: 0 = ◀ min, 1 = ▶ max) + speed_preset(1).
    // A command of its own rather than a "no subject" id in START_LOOK_AT_MOVE:
    // a Teensy from before it reads any subject byte as 0-7 and would aim at
    // that stored subject; this it refuses as unknown.
    CMD_START_SLIDE        = 0x2C,

    // Mount -> PC
    CMD_STATUS           = 0x80,
    CMD_LIMITS_FOUND     = 0x81,
    CMD_ACK              = 0x82,
    CMD_NACK             = 0x83,
    CMD_PONG             = 0x84,
    CMD_STATE_REPORT     = 0x85,   // full state: 10 slots + active presets + limits
    CMD_CONFIG_REPORT    = 0x86,   // config: orientation(1) + speeds(72: 4PT+4SL+1ZM × 8B) + stall(2) = 75 bytes
    CMD_HOME_COMPLETE    = 0x87,   // homing finished (1 byte: axis)
    CMD_FIND_RUN         = 0x88,   // one run at an end stop, for the PC's log: see LimitRunReport

    // Mount -> PC  (v2)
    CMD_SUBJECT_LIST     = 0x90,   // all subjects: 8 × SUBJECT_RECORD_LEN bytes (232B)
    CMD_LOOK_AT_STATUS   = 0x91,   // live telemetry: slider_mm(4f)+pan_deg(4f)+tilt_deg(4f)+subj_id(1)+flags(1) = 14B
    CMD_REF_CONFIRMED    = 0x92,   // reference set echo: pan_deg(4f)+tilt_deg(4f) = 8B
    CMD_CALIB_PROMPT     = 0x93,   // calibration step: sub_state(1) + which aim(1) + where(1); SOLVED: see below

    // Hub-injected (never sent by Teensy — generated by hub ESP32 for all clients)
    CMD_LA_MOVE_DIR      = 0x94,   // look-at move direction: direction(1) — 0=min(◀), 1=max(▶), 0xFF=stopped
    CMD_HUB_DIAG         = 0x95,   // hub→all clients, once a second: usb_rx_bytes(u32)+usb_rx_pkts(u32)
                                   // +reset_reason(1)+ghost_drops(u32)+usb_tx_freed(u16) = 15B.
                                   // Diagnostic for the PC↔hub USB wedge: lets the PC see whether
                                   // its bytes are still reaching the hub (hub-side stall) or not
                                   // (host-side OUT-pipe halt).  usb_tx_freed: times the hub's own
                                   // USB port stopped sending and the hub freed it (usb_tx_guard.h).
    CMD_HUB_REINIT_ESPNOW = 0x96,  // PC→hub: do a full esp_now_deinit()+init()+re-add peers.
                                   // Recovers the hub→mount ESP-NOW send wedge without a power
                                   // cycle.  Consumed by the hub, NOT forwarded to mounts.
    CMD_HUB_RESTART       = 0x97,  // PC→hub: full esp_restart() of the hub.  The escalation when
                                   // the esp_now reinit (0x96) doesn't clear the wedge — replicates
                                   // the power cycle that's the only confirmed cure.  Hub-consumed.
    CMD_HUB_EVENT         = 0x98,  // hub→all clients: notable hub event for the PC log.  9-byte
                                   // payload: kind(1)+mount_id(1)+rssi(1)+state(1)+flags(1)+uptime_s(u32).
                                   // kind 0 = mount came online (real connect; rssi/state/flags real)
                                   // kind 1 = ghost STATUS frame dropped (rssi==0 phantom-cam guard)
                                   // kind 2 = autonomous ESP-NOW reinit (wedge; state=wedge secs,
                                   //          flags=consecutive send-fail run on that mount)
                                   // kind 3 = autonomous hub restart imminent (wedge persisted;
                                   //          state=wedge secs)
                                   // kind 4 = maintenance restart imminent (long uptime + idle;
                                   //          state=uptime hours)
                                   // kind 5 = mount paired, first contact (state/flags = MAC[4]/[5])
                                   // kind 6 = mount binding moved / renumbered (mount=new cam,
                                   //          state=old cam, flags=MAC[5])
                                   // kind 7 = pairing conflict rejected (mount=claimed cam,
                                   //          state/flags = claimant MAC[4]/[5])
                                   // kind 16 = a stick held through an E-STOP: ignored until it is
                                   //          let go (mount=0 for all; state=MC_SRC_, whose)
                                   // Diagnostic, but sent to ALL clients: running the PC app
                                   // on TCP is what stops the host resetting the hub, and
                                   // Serial-only telemetry made that trade away the ability
                                   // to see the hub restart at all.
    CMD_POSITION          = 0x9A,  // mount → clients: live axis positions, 17-byte payload
                                   // (see PayloadPosition).  Adaptive rate: 5 Hz while any
                                   // axis is in motion, 1 Hz at rest; also sent immediately
                                   // on CMD_GET_POSITION.  Deliberately NOT part of the 50 Hz
                                   // STATUS — position is slow data (see CMD_HEALTH rationale).
    CMD_HEALTH            = 0x99,  // node → PC log: uniform health record, 24-byte payload
                                   // (see PayloadHealth).  Every node emits one every
                                   // HEALTH_INTERVAL_MS (10 s), deferred briefly around jog
                                   // traffic, plus an immediate anomaly-flagged send on: first
                                   // report after boot, low heap, loop stall, or a TX-fail jump.
                                   // Sender identity: packet mount_id 1-20 = that mount (byte[0]
                                   // says bridge vs teensy), 0xFE = hub, 0xFD = hub display.

    // ── Pairing management: hub mount-table access for ALL clients ──────────
    // The hub owns the paired-mount table (5 slots × MAC, in NVS).  These
    // commands give TCP / WebSocket / USB clients the same view / set / clear
    // capability the 7" display already has, so the PC app and web app can
    // manage pairing too — always operating on the hub's stored table, never a
    // local copy.  Hub-consumed (client→hub) or hub-originated (hub→clients);
    // never forwarded to mounts.  Payloads mirror the disp_uart.h DISP_MSG_*
    // pairing messages byte-for-byte, so the hub reuses one code path.
    CMD_GET_MOUNT_TABLE   = 0x9B,  // client→hub, no payload: request a CMD_MOUNT_TABLE push
    CMD_MOUNT_TABLE       = 0x9C,  // hub→clients, 30B: 5 × MAC(6); an all-zero slot = unbound
    CMD_PAIR_CONFLICT     = 0x9D,  // hub→clients, 13B: cam(1)+new_mac(6)+old_mac(6); cam=0 = dismiss
    CMD_PAIR_DECIDE       = 0x9E,  // client→hub, 8B: cam(1)+decision(1: 1=replace/set, 0=ignore)+new_mac(6)
    CMD_PAIR_FORGET       = 0x9F,  // client→hub, 1B: cam — clear (unbind) that slot (live mount re-pairs in ~5 s)
    CMD_MOUNT_ROUTE       = 0xA0,  // hub→clients, 5B: one byte per cam — how the hub reaches it.

    // ── Camera control over the mount's BLE link ────────────────────────────
    // PC app / web app → hub → mount → Blackmagic camera.
    //
    // The payload is the Blackmagic Camera Control command VERBATIM — the same
    // bytes the SDI path carries, documented in the camera's own manual.  The
    // mount does not parse it; it writes it to the camera's incoming-control
    // characteristic and nothing else.
    //
    // Deliberate.  Every future camera function — iris, zoom, white balance,
    // record — is then a new payload composed by the PC app, with no mount
    // firmware change and nothing to keep in sync across three codebases.  The
    // mount is a pipe, and the one thing it must get right is delivering the
    // bytes unaltered.
    //
    // Instantaneous autofocus, for reference:
    //   FF 04 00 00  00 01 01 00  00 00 00 00
    //   |  |  |  |   |  |  |  operation 0 = assign
    //   |  |  |  |   |  |  data type
    //   |  |  |  |   |  parameter 1 = instantaneous autofocus
    //   |  |  |  |   category 0 = lens
    //   |  |  |  reserved
    //   |  |  command id 0 = change configuration
    //   |  payload length
    //   destination 255 = broadcast (the camera on this mount)
    // Satellite → hub, SAT_HELLO_PAYLOAD_LEN: the satellite's location name,
    // sent once per uplink connection.  It travels inside a normal relay
    // envelope, so the hub must check for it BEFORE looking the envelope's MAC
    // up in the mount table — a satellite's own MAC is not a mount's, and an
    // unrecognised MAC otherwise walks straight into the pairing rules.
    CMD_SAT_HELLO         = 0xA3,
    // Hub → clients, SAT_TABLE_PAYLOAD_LEN: SAT_SLOTS × SAT_NAME_LEN, then
    // SAT_SLOTS × SAT_IP_LEN, both indexed by the same slot number
    // CMD_MOUNT_ROUTE reports.  An empty string means that slot is unoccupied,
    // or is a satellite too old to introduce itself — in both cases a client
    // should fall back to showing the slot number.
    //
    // The IP block is the address the satellite's TCP connection came FROM, so
    // the hub needs nothing from the satellite to fill it in and no satellite
    // has to be reflashed to be findable.  A satellite prints the DHCP lease it
    // was given at boot, but only to its own USB serial — which is no use once
    // the unit is up a pole, and finding it was the reason this exists.
    //
    // Read the IPs only if the payload is long enough for them: a hub from
    // before this sends SAT_NAMES_PAYLOAD_LEN and the names still parse.
    CMD_SAT_NAMES         = 0xA4,
    // Hub → all mounts, no payload: "a satellite just came up — look again".
    //
    // A mount picks its base once, at boot, and never rescans while the base it
    // has still answers.  That is deliberate (a five-minute rescan cost 174 TX
    // wedges a night) but it has one bad case: restart a satellite mid-show and
    // the mounts that fell back to the distant hub STAY there.  Seen on a rig —
    // mount 4 sat on the hub at -77 dBm when the satellite beside it was back
    // and would have given it -45, and only a power cycle moved it.
    //
    // The hub already learns the exact moment a satellite returns, because the
    // satellite introduces itself with CMD_SAT_HELLO on every connect.  This
    // passes that on.  One scan, not a schedule — the thing being avoided is a
    // standing rescan, not a rescan.
    CMD_RESCAN_BASES      = 0xA5,
    // Mount → clients, MOUNT_EVENT_PAYLOAD_LEN: why this mount restarted itself,
    // reported once after it comes back.
    //
    // The isolation restart is the mount's own last resort, and until now it
    // was invisible: while it is isolated it cannot transmit, so nothing
    // reaches comms.log, and the restart that rescues it resets every counter
    // that would have explained it.  A mount went from txfail 21 and a flat
    // -48 dBm to total silence in one step, was gone three minutes, and came
    // back with nothing to say about it.
    //
    // So the numbers are stashed in RTC_NOINIT before the restart and sent
    // afterwards.  It rides the ordinary relay path, which forwards any mount
    // packet to serial and TCP, so no hub change is needed.
    CMD_MOUNT_EVENT       = 0xA6,
    // Mount → clients, RF_REPORT_PAYLOAD_LEN: what the radio actually sees.
    //
    // rssi alone cannot answer the question that matters.  It is signal
    // strength, and a link fails on signal-to-NOISE: -59 dBm on a -95 dBm floor
    // is bulletproof, and the same -59 on a -65 dBm floor is dead.  A whole
    // afternoon went into inferring which of those was happening from where a
    // mount sat in a room, and three plausible physical explanations were
    // disproved one after another by going and looking at the hardware.
    //
    // The noise floor was available the entire time, in the same rx_ctrl struct
    // the rssi is read from, one line away and never read.
    //
    // min/mean/max over the window rather than an instantaneous sample, because
    // interference is bursty: a radio mic keying up between two 10 s samples is
    // invisible to a spot reading and obvious in a max.
    CMD_RF_REPORT         = 0xA7,
    // Satellite → clients, SAT_DOWNLINK_PAYLOAD_LEN: what the relay was ASKED
    // to do versus what the radio took.
    //
    // Only refusals were ever counted, and a refusal count alone cannot be
    // read.  The satellite restarted itself 36 times in 17 hours with nomem at
    // ~1100 before each one, and 1100 refused could be 1100 out of 1150 offered
    // (a radio that stopped) or 1100 out of a million (a relay being flooded).
    // Those are opposite diagnoses wanting opposite fixes, and the log could not
    // tell them apart.
    //
    // attempts is counted separately from offered on purpose: a NO_MEM makes the
    // pump hold the frame and try it again, so one stuck frame can raise the
    // refusal count indefinitely.  offered vs sent says whether traffic is
    // getting through; attempts vs nomem says whether the refusals are many
    // frames or one frame hammered.
    // Hub → clients, MOUNT_OUTAGE_PAYLOAD_LEN: how long each mount was
    // UNCONTROLLABLE, which is the only figure the operator actually cares
    // about.
    //
    // Everything else here measures the rig's health — uptimes, reset reasons,
    // reinit counts, tx failures.  Asked "how long could I not drive mount 4",
    // none of it could answer: the log recorded that a bridge restarted and
    // never how long the mount was deaf.  Counting events and multiplying by a
    // guessed duration would have produced a confident number that was fiction.
    //
    // Measured as the gap in a mount's own traffic, from the last packet before
    // it went quiet to the first one after — so it covers every cause at once
    // (bridge reboot, ESP-NOW reinit, radio wedge, someone unplugging it)
    // without needing to know which. The hub is the right place because it is
    // the node that survives all of them.
    // TEMPORARY — goto planning diagnostic (2026-08-19).  REMOVE WITH IT.
    //
    CMD_MOUNT_OUTAGE      = 0xA9,
    CMD_SAT_DOWNLINK      = 0xA8,
    CMD_CAM_CONTROL       = 0xA1,  // client→hub→mount, 1-40B: BMD command, sent as-is
    // Camera → mount → hub → clients: the camera's own status notifications,
    // relayed verbatim in the same framing as CMD_CAM_CONTROL.  Same reasoning
    // in reverse — the mount does not decode them, so a client can learn about
    // a new camera parameter without any firmware changing.
    //
    // This is what makes a UI able to show the camera's REAL settings rather
    // than what it last asked for.  A control that echoes its own commands
    // lies whenever the camera is also being operated by hand.
    CMD_CAM_STATUS        = 0xA2,  // mount→hub→clients, 1-40B: BMD status, as-is

    // Camera and position names — the hub's, shared by every client.  All four
    // carry the hub sentinel (0xFE) and never reach a mount.  (0xAA is skipped:
    // it is the packet's start byte.)
    //
    // client → hub, 0-32B: camera numbers, one byte each.  The hub answers with
    // one CMD_NAMES per camera, named or not, then a CMD_NAMES_REV.  Empty =
    // every camera that has any name.
    CMD_NAMES_GET         = 0xAB,
    // client → hub: one or more {cam, slot, len, UTF-8 × len}.  slot 0-9 is a
    // position, NAME_SLOT_CAMERA the camera itself; len 0 clears it back to the
    // default ("Cam N", the slot number).  Saved on the hub at once — it
    // survives a restart — and sent to every client as CMD_NAMES.
    CMD_NAME_SET          = 0xAC,
    // hub → clients: one camera's names, {cam, n_slots, then 1 + n_slots
    // × {len, UTF-8 × len}} — the camera's own name first.  Always the whole
    // camera, so applying one can never leave a client half-updated.
    CMD_NAMES             = 0xAD,
    // hub → clients, NAMES_REV_PAYLOAD_LEN: a number that changes whenever any
    // name does, every 10 s and after every change.  A client that missed a
    // CMD_NAMES — a full WebSocket queue drops frames rather than disconnect —
    // sees the number move and asks again.
    CMD_NAMES_REV         = 0xAE,
    // hub → clients, HUB_NET_PAYLOAD_LEN, with every loop report (30 s): what
    // reached the hub through its network port and who sent the most of it,
    // and the TCP connections it holds.  Layout with the HUB_NET_ constants.
    CMD_HUB_NET           = 0xAF,
    // The multicam tracker (docs/multicam), through the hub's page /multicam.
    // The hub moves a camera for it only while it holds the camera, and any
    // other move of that camera releases it: shared/multicam_hold.h.
    // Each ends with the tracker's number (u16 BE, picked by its hub page when
    // it opens), so that two open at once each have their own cameras.  Left
    // out it is 0, as is the preset of a jog that does not say one.
    // client → hub, 2B: tracker.  Hold mount_id's camera for it.
    CMD_MC_TAKE           = 0xB0,
    // client → hub, 2B: tracker.  It has finished with mount_id's camera.
    CMD_MC_LET_GO         = 0xB1,
    // client → hub, 7B: pan, tilt (int16 BE, ±1000), the pan/tilt preset they
    // were worked out for (1-4, or 0: the mount's own), tracker.  Sent on as a
    // CMD_JOG with the axis mask 0x03 at that preset, if the hub holds it.
    CMD_MC_JOG            = 0xB2,
    // hub → clients, 4B: why (MC_WHY_), from where (MC_SRC_), the tracker it is
    // for (0: all of them).  The hub let mount_id's camera go, because someone
    // else moved it; or it will not move the camera for this tracker.
    CMD_MC_RELEASED       = 0xB3,
    // PC app → hub, 2B: {camera, 1 | 0}, to the hub sentinel (0xFE), which a
    // hub too old to know this drops rather than pass to a mount.  The PC
    // app's CV Track has the camera (1, said again every MC_PC_TRACK_EVERY_MS
    // while it does) or has finished with it (0).  While it has it the tracker
    // cannot: the hub lets it go at once, and refuses a pick on it, saying why.
    // A claim not renewed for MC_PC_TRACK_LEASE_MS is forgotten, so a PC app
    // that stops without a word cannot keep the camera from the tracker.
    // hub → PC apps, 4B, from the hub sentinel: {camera, 0, why (MC_WHY_), from
    // where (MC_SRC_)}.  CV Track has lost the camera: an E-STOP, pressed on any
    // device.  Its jogs for it go nowhere until it has let the camera go and
    // somebody is picked again.
    CMD_MC_PC_TRACK       = 0xB4,
    // A board's new firmware without a cable (shared/fw_update.h, which has the
    // layouts).  To one board: a mount's round screen by its mount_id, the hub
    // 0xFE, a satellite SAT_ADDR_BASE + slot.  Only to a board whose health says
    // FW_FLAG_WIRELESS: an older round screen would pass these to its Teensy.
    // A mount's Teensy takes them from its round screen only, as MOUNT_WIRE; from
    // outside it is reached by the mount_id, with target 1 (shared/fw_relay.h).
    // None is ACKed; CMD_FW_STATE is the answer.
    CMD_FW_CTRL           = 0xB5,  // client → board: ask, begin, poll, go, confirm, cancel
    CMD_FW_DATA           = 0xB6,  // client → board: one piece of the new firmware
    CMD_FW_STATE          = 0xB7,  // board → clients, 20B: how far it is, and what it wants
    // Which cameras are on air and which on preview (shared/on_air.h, which has the
    // layouts): the red and green borders on every screen.  The hub says it at each
    // change and every 5 s; not heard for 15 s, a screen shows none.
    CMD_ON_AIR            = 0xB8,  // hub → clients, 9B: who says so, program(4), preview(4)
    // The locations: a name, a switcher, up to five cameras and the input each is on
    // (shared/locations.h, which has the layouts).  client → hub: LOC_OP_, to ask, set,
    // remove or test.  hub → clients: one for each location, when asked and when
    // anything about it changes, whether its switcher answers included.
    CMD_LOCATION          = 0xB9,
    CMD_MULTIVIEW         = 0xBA,  // hub → clients, 36B: what is where in one multiview


                                   //   0        = direct, on the hub's own ESP-NOW radio
                                   //   1..6     = relayed by that satellite (slot number)
                                   // Kept separate from CMD_MOUNT_TABLE because a route changes
                                   // whenever a mount roams, where a pairing almost never does.
                                   // Pushed on every change and on CMD_GET_MOUNT_TABLE.
                                   // Without it, RSSI is unreadable: it is measured wherever the
                                   // frame arrived, so a mount can read -40 because a satellite
                                   // is next to it, and drop to -85 for no visible reason when
                                   // that satellite dies and it falls back to the hub.
} CmdType;

// CMD_MC_PC_TRACK's timing (above).  Renewed five times in a lease, so a lost
// renewal or two never lets the tracker in under CV Track.  No UL suffix:
// tools/check_protocol.py reads them, and pc_app/comms/protocol.py must agree.
#define MC_PC_TRACK_EVERY_MS   1000
#define MC_PC_TRACK_LEASE_MS   5000

// CMD_HEALTH node_type values (payload byte [0])
#define HEALTH_NODE_HUB      0
#define HEALTH_NODE_BRIDGE   1   // mount-side ESP32 (AMOLED)
#define HEALTH_NODE_TEENSY   2
#define HEALTH_NODE_DISPLAY  3
#define HEALTH_NODE_SATELLITE 4  // relay box; see SAT_ADDR_BASE for who it is

// A satellite's health packet is addressed SAT_ADDR_BASE + slot (1-based), so
// slots 1-6 occupy 0xF1-0xF6 — clear of mounts (1-20), the hub (0xFE) and the
// display (0xFD).  The satellite cannot fill this in itself: the slot is the
// hub's TCP accept order and is only known at the far end, so the satellite
// sends with mount_id 0 and the hub stamps it on the way past, exactly as it
// already does for the satellite's name.
#define SAT_ADDR_BASE      0xF0

// Uniform health cadence / anomaly thresholds (shared by all nodes)
#define HEALTH_INTERVAL_MS        10000UL
// How long a send callback may be missing, with sends outstanding, before it
// counts as a STALL rather than ordinary in-flight latency.
//
// Shared because three places had to agree and two of them were hand-copied:
// the hub's ladder, the satellite's TX bound, and the PC app's log line. The
// app had no threshold at all and printed every non-zero figure, so ten of the
// first twelve it reported were 0.0-0.7 s of normal latency raised to WARNING,
// and the one real 65.5 s event sat among them looking identical.
#define CB_STALL_MS               3000UL

// How many sends esp_now_send() will accept before refusing with NO_MEM.
//
// MEASURED on the bench 2026-09-11, not inferred: the ceiling probe filled it
// back to back in under a millisecond and it stopped at exactly 32 in every
// configuration — payload 8 bytes and 240 bytes both, long-range PHY and
// default both. Invariant to size, which makes it a fixed-count descriptor
// queue rather than a byte budget. All 32 callbacks came back every time, in
// 30-90 ms, so the send path does not leak.
//
// It is NOT CONFIG_ESP_WIFI_STATIC_TX_BUFFER_NUM, which is 8 on this build —
// this queue sits above those buffers. Reasoning from that config line alone
// said "32 is not a pool", which was the wrong conclusion from the right line.
//
// Why it matters to the health line: an in-flight floor AT this value means the
// queue filled and stayed full — saturation. It cannot mean anything else,
// because in_flight physically cannot climb past it however long a stall runs.
// So 32 carries no information about how long the stall lasted or how much was
// lost, and must not be reported as a count of leaked buffers.
#define ESPNOW_TX_QUEUE_CEILING     32
#define HEALTH_ANOMALY_GAP_MS      2000UL   // min spacing between anomaly-triggered sends
#define HEALTH_JOG_DEFER_MS         300UL   // hold a send this long after jog traffic
#define HEALTH_LOW_HEAP_BYTES     30720UL   // free heap below this → anomaly
#define HEALTH_LOOP_STALL_MS        500     // worst loop iteration above this → anomaly
#define HEALTH_TXFAIL_JUMP            8     // tx-fail delta since last send → anomaly

// PayloadHealth.flags bits.  Spare bits in a byte that already ships every 10 s
// from every node — no payload growth, no protocol version to think about.
#define HEALTH_FLAG_ANOMALY    0x01   // this send was triggered by a threshold
// bit1/bit2: BLE camera link on a mount bridge.  A mount on a rig cannot have
// its serial read — the USB port is inside the enclosure and the Teensy owns
// the cable — so [BLECAM] output is invisible exactly where the measurement has
// to happen.  These two bits put the state in comms.log with the rest of the
// telemetry, which is where it can be correlated with txfail anyway.
// Set by every current amoled build, so its ABSENCE is the useful signal: that
// mount is running firmware from before camera support and needs reflashing.
// Without it, old firmware and a camera that is merely switched off look
// identical from the PC app, and they need completely different actions.
#define HEALTH_FLAG_BLE_BUILD  0x02   // firmware has camera support at all
#define HEALTH_FLAG_BLE_LINK   0x04   // ...and the camera is currently paired
// Set when a camera write has failed since the last report, and cleared by
// sending it.  A mount on a rig has no readable serial, so without this a write
// that the camera rejects is indistinguishable from one it ignored — which is
// exactly the ambiguity that made a wrong characteristic look like a working
// link doing nothing.
#define HEALTH_FLAG_CAM_WR_ERR 0x08
// Set once the camera's status notifications are actually subscribed.  A link
// can be paired, discovered and writable — autofocus working proves all three —
// while notifications were never enabled, and nothing else distinguishes that
// from a camera that simply has not reported yet.
#define HEALTH_FLAG_CAM_SUBSCR 0x10
// Set once at least one camera notification has actually been RECEIVED.
// Subscribing successfully and receiving anything are different things, and
// without this they are indistinguishable: a CCCD written to the wrong
// descriptor reports success and then silence, which looks exactly like a
// relay that is dropping the packets afterwards.
#define HEALTH_FLAG_CAM_RX     0x20

// This mount has no camera bond at all.  NOT a fault — on a rig with fewer
// cameras than mounts it is the normal state for most of them, so a client
// should stay quiet about it rather than warn.
//
// It is worth a bit because it separates two things that otherwise look
// identical: a mount with no camera, and a mount whose camera is switched off.
// The second is worth saying; the first is just Tuesday.  A mount reporting
// this also never initiates a camera connection, so it cannot take the link
// from whichever mount the camera belongs to.
#define HEALTH_FLAG_CAM_UNPAIRED 0x40

// The mount's camera-status cache is full, so at least one parameter is being
// dropped and whatever it is will never appear in a client.  Measured on a
// Pocket Cinema Camera 4K: it reports 33 distinct parameters, against a cache
// that was 8 and then 32 — both too small, and both failed SILENTLY, which is
// how gain and white balance went missing twice.
//
// This is the last spare bit in the byte, spent on a silent-data-loss condition
// that has already cost three rounds of guessing.  The mount does say it on
// serial, but a mount on a rig has its USB port inside the enclosure — so
// serial is exactly where this cannot be read.
#define HEALTH_FLAG_CAM_CACHE_FULL 0x80

// ---------------------------------------------------------------------------
// Axis / group identifiers
// ---------------------------------------------------------------------------

typedef enum : uint8_t {
    AXIS_PAN    = 0,
    AXIS_TILT   = 1,
    AXIS_SLIDER = 2,
    AXIS_ZOOM   = 3,
} Axis;

typedef enum : uint8_t {
    GROUP_PAN_TILT    = 0,
    GROUP_SLIDER_ZOOM = 1,   // used for slider presets (4 presets)
    GROUP_ZOOM        = 2,   // zoom has a single independent preset
} AxisGroup;

// ---------------------------------------------------------------------------
// Mount state / flags
// ---------------------------------------------------------------------------

typedef enum : uint8_t {
    STATE_IDLE                = 0,
    STATE_JOGGING             = 1,
    STATE_MOVING_TO_POS       = 2,
    STATE_FINDING_LIMITS      = 3,
    STATE_ERROR               = 4,
    STATE_LOOK_AT_MOVE        = 5,   // v2: slider moving, pan/tilt tracking subject
    STATE_CALIBRATING_SUBJECT = 6,   // v2: 2-point subject calibration in progress
    STATE_LOOK_AT_PRE_AIM     = 7,   // v2: pre-aiming pan/tilt before slider starts
} MountState;

#define FLAG_AT_MIN_LIMIT   0x01
#define FLAG_AT_MAX_LIMIT   0x02
#define FLAG_STALL_ERROR    0x04
#define FLAG_LIMITS_SET     0x08
#define FLAG_HAS_SLIDER     0x10   // mount has a physical slider axis
#define FLAG_REF_SET        0x20   // v2: pan/tilt session reference has been established
#define FLAG_LOOK_AT_ACTIVE 0x40   // v2: look-at move is currently running
#define FLAG_LOOK_AT_MODE   0x80   // v2: slider uses 3D triangulation mode

// STATUS byte [10]: the mount's runs.  Not the Teensy's — build_status() is 10
// bytes — but appended by the mount's ESP32 bridge, which owns runs, on every
// STATUS it sends.  Every flag bit above is taken, so it is a byte of its own.
// Its PRESENCE is also a capability: a 10-byte STATUS is bridge firmware from
// before mount-owned position runs, and a client drives such a run itself, as
// the PC app always did.
#define STATUS_RUN_BYTE        10
#define STATUS_RUN_POSITIONS 0x01   // cycling its stored positions (CMD_START_RUN)
#define STATUS_RUN_LOOK_AT   0x02   // ping-ponging a subject (START_LOOK_AT_MOVE, repeat)

// ---------------------------------------------------------------------------
// Why esp_now_send() refused a frame
// ---------------------------------------------------------------------------
// A rejected send never becomes a transmission, so it moves no txfail counter
// and leaves no trace on the wire. The hub reported it to Serial only, on a box
// that lives in an enclosure — and on 2026-09-12 that cost 2 h 40 m during which
// all three directly-radioed mounts took 0 of ~85 commands each while the two
// reached through a satellite ran at 100%, with every counter that leaves the
// hub reading normal.
//
// An esp_err_t does not fit the byte available, and the exact value matters
// less than which KIND of failure it is: NO_MEM means the TX buffers are gone,
// NOT_FOUND means the peer entry has vanished, IF means the wrong interface.
// Those need different answers, so they are enumerated rather than counted.
typedef enum : uint8_t {
    ESPNOW_REJ_OTHER     = 0x00,   // anything not below — read the serial log
    ESPNOW_REJ_NO_MEM    = 0x01,   // TX buffers exhausted — THE wedge
    ESPNOW_REJ_NOT_FOUND = 0x02,   // peer not registered
    ESPNOW_REJ_IF        = 0x03,   // peer on an interface that is not up
    ESPNOW_REJ_ARG       = 0x04,   // bad argument — a caller bug, not a fault
    ESPNOW_REJ_INTERNAL  = 0x05,   // driver internal
    ESPNOW_REJ_NOT_INIT  = 0x06,   // esp_now_init() has not run, or deinit did
} EspnowRejectCode;

// One rejection per mount reaches the clients immediately; after that, one per
// this interval carrying how many happened in between. A fault the size of the
// 2026-09-12 outage would otherwise be thousands of identical lines, and the
// count is what carries the magnitude.
#define ESPNOW_REJECT_EVENT_MS    30000UL

// ---------------------------------------------------------------------------
// NACK error codes
// ---------------------------------------------------------------------------

typedef enum : uint8_t {
    NACK_BAD_CRC       = 0x01,
    NACK_BAD_LENGTH    = 0x02,
    NACK_UNKNOWN_CMD   = 0x03,
    NACK_INVALID_PARAM = 0x04,
    NACK_BUSY          = 0x05,
    NACK_NO_REF        = 0x06,   // v2: look-at refused — session reference not set
} NackError;

// ---------------------------------------------------------------------------
// Payload structs  (all fields big-endian on wire — use encode/decode helpers)
// ---------------------------------------------------------------------------

typedef struct __attribute__((packed)) {
    int16_t pan;
    int16_t tilt;
    int16_t slider;
    int16_t zoom;
} PayloadJog;           // velocities clamped [-1000, 1000]

typedef struct __attribute__((packed)) {
    int32_t pan;
    int32_t tilt;
    int32_t slider;
    int32_t zoom;
    int8_t  speed_preset;
} PayloadGoto;

typedef struct __attribute__((packed)) {
    uint8_t slot;       // 0-9
} PayloadSavePos;       // legacy alias; CMD_STORE_POS / CMD_CLEAR_POS use same layout

typedef struct __attribute__((packed)) {
    uint8_t  axis_group;
    uint8_t  preset;    // 1-4
    int32_t  max_speed;
    int32_t  accel;
} PayloadSetSpeedPreset;

typedef struct __attribute__((packed)) {
    uint8_t axis;
    int32_t min_steps;
    int32_t max_steps;
} PayloadSetLimits;

typedef struct __attribute__((packed)) {
    uint8_t axis;       // AXIS_SLIDER or AXIS_ZOOM only
} PayloadFindLimits;

typedef struct __attribute__((packed)) {
    uint8_t flags;      // bit0=pan_invert, bit1=slider_invert, bit2=has_slider, bit3=zoom_invert, bit4=lanc_zoom, bit6=look_at_mode
} PayloadSetOrientation;

typedef struct __attribute__((packed)) {
    uint32_t timestamp_ms;
} PayloadPing;

// Mount -> PC

typedef struct __attribute__((packed)) {
    uint8_t state;
    uint8_t flags;
    // Extended fields: active preset indices, slot bitmasks, active look-at subject
    uint8_t  active_pt_preset;     // 1-4; which PT speed preset is currently active
    uint8_t  active_sl_preset;     // 1-4; which SL speed preset is currently active
    uint16_t slot_occupied_mask;   // bits 0-9: slot N is STORED or AT_POSITION
    uint16_t slot_at_mask;         // bits 0-9: slot N is AT_POSITION
    uint8_t  target_slot;          // slot being moved to; see TARGET_SLOT_* below
    uint8_t  active_la_subject;    // active look-at subject (0-7, 0xFF = none)
} PayloadStatus;                   // wire: 10 bytes

typedef struct __attribute__((packed)) {
    uint8_t axis;
    int32_t min_steps;
    int32_t max_steps;
} PayloadLimitsFound;

typedef struct __attribute__((packed)) {
    uint16_t acked_seq;
} PayloadAck;

typedef struct __attribute__((packed)) {
    uint16_t nacked_seq;
    uint8_t  error;
} PayloadNack;

// CMD_HEALTH payload (24 bytes) — uniform across all node types.
typedef struct __attribute__((packed)) {
    uint8_t  node_type;       // HEALTH_NODE_*
    uint8_t  reset_reason;    // esp_reset_reason() / Teensy SRC_SRSR low byte
    uint32_t uptime_s;
    uint32_t free_heap;       // bytes free now
    uint32_t min_free_heap;   // lowest ever seen this boot (leak/fragmentation trend)
    uint16_t loop_max_ms;     // worst loop/task iteration since the last report
    uint16_t tx_fail;         // cumulative link send failures (wraps; deltas matter)
    int8_t   rssi;            // last link RSSI where meaningful, else 0
    uint8_t  flags;           // HEALTH_FLAG_* — bit0 anomaly, bit1/2 BLE camera
    uint32_t node_u32;        // node-specific: hub=ghost_rx_drops, bridge=reinit count
} PayloadHealth;              // wire: 24 bytes, all multi-byte fields big-endian
                              // (build_health() is with the other builders below)

// ...and then which firmware the board runs, HEALTH_FW_LEN bytes: shared/fw_info.h.
// Straight after the 24 from every board but a mount's bridge, whose tail below
// comes in between.  Those two places are fixed: anything a board adds later goes
// after the record.
#define HEALTH_FW_LEN           12

// A bridge's CMD_HEALTH carries this tail after the uniform 24 bytes.  Every
// reader takes the first 24 after a length >= 24 check — decode_health() in the
// app, the hub's camera-link read at offset 19 — and the hub and satellites
// forward mount frames whole, so the tail is invisible to anything that does
// not know it is there and no other node needs a reflash.
//
// Internal RAM, because free_heap cannot show it.  On a mount that field is
// esp_get_free_heap_size(), which counts the 8 MB of PSRAM, while the WiFi
// driver allocates from internal RAM only.  "heap 8204k" was the one memory
// number the rig had, and it could not move for the memory that matters.
//
//   [24..27] internal RAM free now                         u32 bytes
//   [28..31] internal RAM lowest this boot                 u32 bytes
//   [32..35] internal RAM largest free block now           u32 bytes
//   [36..37] NO_MEM runs that ended by THEMSELVES — before  u16 sat, since boot
//            any ladder step acted
//   [38..39] the longest of those, ms                      u16 sat
// ...added 2026-09-23 with the NO_MEM ladder; a reader takes these when the
// payload is long enough, so a 16-byte tail still reads as it always did:
//   [40..41] internal-RAM reserve held now, bytes (0 = none) u16
//   [42..43] NO_MEM runs the ladder ENDED, since boot        u16 sat
//   [44..45] devices the last finished camera scan heard     u16
//   [46..47] internal RAM freeing them gave back, KB — 0 from u16
//            firmware whose scan keeps nothing (ble_camera.h)
// ...added 2026-09-27 to measure a suspected fault before anything fixes it
// (see _hb_stale in esp_mount_amoled175.ino).  Counted since the PREVIOUS
// health report, not since boot, so each line reads as one window:
//   [48..49] STATUS heartbeats sent, any cause               u16 sat
//   [50..51] ...of those, sent only because loop()'s `now`   u16 sat
//            was older than the stamp it was aged against
//   [52..53] ...of those, sent with a send already in        u16 sat
//            flight — through the cap the guard enforces
//   [54..55] Teensy probes sent for the same stale `now`     u16 sat
// ...added 2026-10-11 with send pacing (shared/tx_pacer.h), since the previous
// report like the four above:
//   [56..57] sends that waited for the one in flight         u16 sat
//   [58..59] the most waiting at once; 0xFFFF from a build    u16
//            that does not pace (ESPNOW_TX_PACED 0)
// ...added 2026-12-11 with the camera's command queue (shared/cam_cmd_queue.h),
// since the previous report like the six above.  Before it a write went to the
// camera with no callback, so a camera that refused one was invisible:
//   [60..61] camera commands written to the camera            u16 sat
//   [62..63] ...replaced by a newer value while they waited    u16 sat
//   [64..65] camera commands that failed — refused, never       u16 sat
//            answered, not taken by Bluetooth, the link gone
//            first, or too many waiting
//   [66..67] the last failure's code, CAM_FAIL_* below          u16
//   [68..69] the camera's slowest answer to a write, ms         u16 sat
#define HEALTH_BRIDGE_TAIL_LEN  46
#define HEALTH_PACE_OFF         0xFFFF
// What [66..67] holds.  NimBLE's own status, so the mount reports what it was
// told: CAM_FAIL_ATT_BASE + n is the camera's own ATT error n, and the two small
// ones are NimBLE's ENOTCONN and ETIMEOUT (ble_camera.h checks that they still
// are).  Any other code under 0x100 is NimBLE refusing the write on the spot.
// The last two are the mount's own.
#define CAM_FAIL_NOT_CONNECTED  7        // the camera link dropped before it answered
#define CAM_FAIL_TIMEOUT        13       // NimBLE had no answer in 30 s
#define CAM_FAIL_ATT_BASE       0x100    // + the ATT error the camera answered with
#define CAM_FAIL_QUEUE_FULL     0xFF01   // too many different settings already waiting
#define CAM_FAIL_NO_ANSWER      0xFF02   // not even NimBLE's timeout came back
typedef struct {
    uint32_t iram_free;
    uint32_t iram_min;
    uint32_t iram_largest;
    uint16_t nomem_healed;
    uint16_t nomem_healed_max_ms;
    uint16_t reserve_held;
    uint16_t nomem_cured;
    uint16_t scan_devices;
    uint16_t scan_freed_kb;
    uint16_t hb_sent;
    uint16_t hb_stale;
    uint16_t hb_stale_busy;
    uint16_t probe_stale;
    uint16_t pace_waited;
    uint16_t pace_deepest;
    uint16_t cam_sent;
    uint16_t cam_replaced;
    uint16_t cam_failed;
    uint16_t cam_fail_code;
    uint16_t cam_slowest_ms;
} HealthBridgeTail;

// Not an esp_err_t: the mount's own pacing held a send because the one before it
// never finished (see shared/tx_pacer.h).  Reported where esp_now_send()'s error
// goes — the last refusal — so a stall under pacing reads as what it is, and not
// as the stack running out of memory.  ESP-NOW's own codes are 0x3065-0x306D.
#define MOUNT_TX_HELD           0xF0F0

// The moment of a mount's first NO_MEM refusal — see MOUNT_EVENT_NOMEM_REBOOT
// for what each field is for.  The last three are filled in at the reboot.
typedef struct {
    uint32_t uptime_s;
    uint32_t accepted;
    uint16_t since_cb_ms;
    uint16_t since_ok_ms;
    uint16_t since_rx_ms;
    uint16_t in_flight;
    uint16_t leak_floor;
    uint32_t iram_free;
    uint32_t iram_min;
    uint32_t iram_largest;
    uint8_t  chan_now;
    uint8_t  chan_hub;
    uint16_t loop_max_ms;
    uint8_t  loop_section;
    uint8_t  ble;
    uint8_t  first_cmd;
    uint16_t cb_during;
    uint16_t rx_during;
    uint16_t refused_during;
} MountNomemSnapshot;

// What the ladder tried during a run — see MOUNT_EVENT_NOMEM_REBOOT.
typedef struct {
    uint8_t  steps;
    uint8_t  ble_stopped;
    uint16_t t_pause_ms;
    uint16_t t_free_ms;
    uint16_t t_reserve_ms;
    uint16_t t_end_ms;
    uint16_t reserve_bytes;
    uint32_t iram_after_free;
    uint32_t iram_after_reserve;
} MountNomemLadder;

// A run of unanswered sends — see MOUNT_EVENT_LINK_RUN.  Measured by
// shared/link_run.h; times are ms from the first failure.
typedef struct {
    uint32_t uptime_s;
    uint32_t dur_ms;
    uint16_t fails;
    uint16_t refused;
    uint16_t since_ok_ms;
    uint16_t since_rx_ms;
    uint16_t rx_during;
    uint16_t t_first_rx;
    uint16_t max_cb_gap_ms;
    uint16_t in_flight;
    uint16_t t_refresh;
    uint16_t t_reinit;
    uint16_t t_wifi;
    uint16_t t_scan;
    uint8_t  n_refresh;
    uint8_t  n_reinit;
    uint8_t  chan_start;
    uint8_t  chan_end;
    uint8_t  chan_hub;
    uint8_t  ble_start;
    uint8_t  ble_end;
    uint8_t  ble_drops;
    uint16_t cam_notifies;
    int8_t   rssi_before;
    int8_t   noise_before;
    int8_t   rssi_first;
    int8_t   noise_first;
    uint32_t iram_free;
} MountLinkRun;

// The radio around a link run — the v2 tail of MOUNT_EVENT_LINK_RUN.  Times
// are uptime ms; first_fail_ms is what a reader measures them against.
typedef struct {
    uint32_t first_fail_ms;
    uint32_t scan_ms;
    uint8_t  scan_why;
    int32_t  scan_silence_ms;
    uint32_t off_ms;
    uint8_t  off_chan;
    uint32_t back_ms;
    uint16_t scans;
    uint16_t scans_done;
    uint16_t offs;
    uint8_t  scan_aps;
    uint8_t  n_wev;
    uint8_t  wev_code[MOUNT_LINK_WEV_SLOTS];
    uint8_t  wev_raw[MOUNT_LINK_WEV_SLOTS];
    uint32_t wev_ms[MOUNT_LINK_WEV_SLOTS];
} MountLinkRadio;

// CMD_POSITION payload (17 bytes) — live axis positions in physical units.
typedef struct __attribute__((packed)) {
    uint8_t pan_deg[4];       // BE float — degrees
    uint8_t tilt_deg[4];      // BE float — degrees
    uint8_t slider_mm[4];     // BE float — millimetres (0 when no slider)
    int32_t zoom_steps;       // BE int32 — raw steps (zoom has no physical unit;
                              //            meaningless for LANC zoom)
    uint8_t moving_mask;      // bit per axis (0=pan 1=tilt 2=slider 3=zoom):
                              //   stepper still in motion — lets a client (or a
                              //   future VISCA gateway) detect true arrival
} PayloadPosition;            // wire: 17 bytes

// CMD_STATE_REPORT layout (182 bytes, decoded inline — too large for a stack struct):
//   +000..+159  10 × (int32 pan, int32 tilt, int32 slider, int32 zoom) BE = 160 bytes
//   +160        slot_occupied_mask  uint16 BE  (bits 0-9)
//   +162        slot_at_mask        uint16 BE  (bits 0-9)
//   +164        active_pt_preset    uint8
//   +165        active_sl_preset    uint8
//   +166        slider_min_steps    int32 BE
//   +170        slider_max_steps    int32 BE
//   +174        zoom_min_steps      int32 BE
//   +178        zoom_max_steps      int32 BE

// CMD_STATE_REPORT, short form — what the Teensy actually sends
// (STATE_REPORT_LIMITS_LEN = 22; the first 6 bytes alone are the older report):
//   +00         slot_occupied_mask  uint16 BE  (bits 0-9)
//   +02         slot_at_mask        uint16 BE  (bits 0-9)
//   +04         active_pt_preset    uint8
//   +05         active_sl_preset    uint8
//   +06         slider_min_steps    int32 BE   0/0 = limits not found
//   +10         slider_max_steps    int32 BE
//   +14         zoom_min_steps      int32 BE   0/0 = limits not found
//   +18         zoom_max_steps      int32 BE

// CMD_SAVE_SPEEDS layout (72 bytes, decoded inline):
//   +00..+31  4 × PT preset: uint32 max_speed, uint32 accel (presets 1-4)
//   +32..+63  4 × SL preset: uint32 max_speed, uint32 accel (presets 1-4)
//   +64..+71  1 × ZM preset: uint32 max_speed, uint32 accel

// ---------------------------------------------------------------------------
// CRC-16/CCITT-FALSE  (poly=0x1021, init=0xFFFF)
// ---------------------------------------------------------------------------

static inline uint16_t crc16(const uint8_t *data, uint16_t len) {
    uint16_t crc = 0xFFFF;
    for (uint16_t i = 0; i < len; i++) {
        crc ^= (uint16_t)data[i] << 8;
        for (uint8_t bit = 0; bit < 8; bit++) {
            if (crc & 0x8000)
                crc = (crc << 1) ^ 0x1021;
            else
                crc <<= 1;
        }
    }
    return crc;
}

// ---------------------------------------------------------------------------
// Big-endian helpers
// ---------------------------------------------------------------------------

static inline uint16_t be16(const uint8_t *p) {
    return ((uint16_t)p[0] << 8) | p[1];
}
static inline uint32_t be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] <<  8) |  (uint32_t)p[3];
}
static inline int32_t be32s(const uint8_t *p) {
    return (int32_t)be32(p);
}
static inline int16_t be16s(const uint8_t *p) {
    return (int16_t)be16(p);
}
static inline void write_be16(uint8_t *p, uint16_t v) {
    p[0] = (v >> 8) & 0xFF; p[1] = v & 0xFF;
}
static inline void write_be32(uint8_t *p, uint32_t v) {
    p[0] = (v >> 24) & 0xFF; p[1] = (v >> 16) & 0xFF;
    p[2] = (v >>  8) & 0xFF; p[3] =  v & 0xFF;
}
// Float big-endian helpers (IEEE 754, avoids strict-aliasing UB via memcpy)
static inline float be_float(const uint8_t *p) {
    uint32_t u = be32(p);
    float f;
    memcpy(&f, &u, 4);
    return f;
}
static inline void write_be_float(uint8_t *p, float f) {
    uint32_t u;
    memcpy(&u, &f, 4);
    write_be32(p, u);
}

// ---------------------------------------------------------------------------
// Packet builder
// ---------------------------------------------------------------------------

// buf must be at least PACKET_MIN_SIZE + payload_len bytes.
// Returns total bytes written.
static inline uint16_t build_packet(uint8_t *buf, uint8_t mount_id,
                                     uint16_t seq, CmdType cmd,
                                     const uint8_t *payload, uint8_t payload_len) {
    uint8_t length = 1 + 2 + 1 + payload_len;  // mount_id + seq + cmd + payload

    buf[0] = PKT_START_1;
    buf[1] = PKT_START_2;
    buf[2] = length;
    buf[3] = mount_id;
    buf[4] = (seq >> 8) & 0xFF;
    buf[5] =  seq & 0xFF;
    buf[6] = (uint8_t)cmd;
    if (payload && payload_len > 0)
        memcpy(&buf[7], payload, payload_len);

    uint16_t crc = crc16(&buf[2], 1 + length);  // from LEN byte through payload
    buf[7 + payload_len] = (crc >> 8) & 0xFF;
    buf[8 + payload_len] =  crc & 0xFF;

    return 9 + payload_len;
}

// ---------------------------------------------------------------------------
// Packet parser state machine  (call pkt_feed() byte by byte)
// ---------------------------------------------------------------------------

#define PKT_BUF_SIZE (PACKET_MIN_SIZE + PACKET_MAX_PAYLOAD)

typedef struct {
    uint8_t  buf[PKT_BUF_SIZE];
    uint16_t pos;
    bool     synced;
} PacketParser;

typedef struct {
    bool     valid;
    uint8_t  mount_id;
    uint16_t seq;
    CmdType  cmd;
    uint8_t *payload;
    uint8_t  payload_len;
} ParsedPacket;

static inline void pkt_parser_init(PacketParser *p) {
    p->pos    = 0;
    p->synced = false;
}

// Returns true when a complete, valid packet is ready in *out.
// out->payload points into p->buf — copy it before the next call.
static inline bool pkt_feed(PacketParser *p, uint8_t byte, ParsedPacket *out) {
    if (!p->synced) {
        if (p->pos == 0 && byte == PKT_START_1) {
            p->buf[p->pos++] = byte;
        } else if (p->pos == 1 && byte == PKT_START_2) {
            p->buf[p->pos++] = byte;
            p->synced = true;
        } else {
            p->pos = 0;
        }
        return false;
    }

    if (p->pos < PKT_BUF_SIZE)
        p->buf[p->pos++] = byte;

    // Once we have 3 bytes we know the length
    if (p->pos < 3) return false;

    uint8_t length      = p->buf[2];
    uint16_t total_size = 3 + length + 2;

    if (p->pos < total_size) return false;

    // Validate CRC
    uint16_t calc_crc = crc16(&p->buf[2], 1 + length);
    uint16_t recv_crc = be16(&p->buf[3 + length]);

    p->pos    = 0;
    p->synced = false;

    if (calc_crc != recv_crc) return false;
    if (length < 4)           return false;

    out->valid       = true;
    out->mount_id    = p->buf[3];
    out->seq         = be16(&p->buf[4]);
    out->cmd         = (CmdType)p->buf[6];
    out->payload     = &p->buf[7];
    out->payload_len = length - 4;

    return true;
}

// ---------------------------------------------------------------------------
// ACK / NACK helpers for firmware
// ---------------------------------------------------------------------------

static inline uint16_t build_ack(uint8_t *buf, uint8_t mount_id,
                                  uint16_t reply_seq, uint16_t acked_seq) {
    uint8_t payload[2];
    write_be16(payload, acked_seq);
    return build_packet(buf, mount_id, reply_seq, CMD_ACK, payload, 2);
}

static inline uint16_t build_nack(uint8_t *buf, uint8_t mount_id,
                                   uint16_t reply_seq, uint16_t nacked_seq,
                                   NackError error) {
    uint8_t payload[3];
    write_be16(payload, nacked_seq);
    payload[2] = (uint8_t)error;
    return build_packet(buf, mount_id, reply_seq, CMD_NACK, payload, 3);
}

// Build a STATUS packet (10-byte payload).
static inline uint16_t build_status(uint8_t *buf, uint8_t mount_id,
                                     uint16_t seq, const PayloadStatus *s) {
    uint8_t payload[10];
    payload[0] = s->state;
    payload[1] = s->flags;
    payload[2] = s->active_pt_preset;
    payload[3] = s->active_sl_preset;
    write_be16(payload + 4, s->slot_occupied_mask);
    write_be16(payload + 6, s->slot_at_mask);
    payload[8] = s->target_slot;
    payload[9] = s->active_la_subject;

    return build_packet(buf, mount_id, seq, CMD_STATUS, payload, 10);
}

// Encode a PayloadHealth into its 24-byte wire form (big-endian fields).
// Split out so nodes that ship the payload through another framing (the
// display's DISP_MSG_HEALTH, the bridge's send_to_hub) can reuse it.
static inline void encode_health_payload(uint8_t p[24], const PayloadHealth *h) {
    p[0] = h->node_type;
    p[1] = h->reset_reason;
    write_be32(p + 2,  h->uptime_s);
    write_be32(p + 6,  h->free_heap);
    write_be32(p + 10, h->min_free_heap);
    write_be16(p + 14, h->loop_max_ms);
    write_be16(p + 16, h->tx_fail);
    p[18] = (uint8_t)h->rssi;
    p[19] = h->flags;
    write_be32(p + 20, h->node_u32);
}

// Build a CMD_HEALTH packet (24-byte payload) — uniform for every node type.
static inline uint16_t build_health(uint8_t *buf, uint8_t mount_id, uint16_t seq,
                                     const PayloadHealth *h) {
    uint8_t p[24];
    encode_health_payload(p, h);
    return build_packet(buf, mount_id, seq, CMD_HEALTH, p, 24);
}

// The bridge tail, written straight after the 24 bytes above.
static inline void encode_health_bridge_tail(uint8_t p[HEALTH_BRIDGE_TAIL_LEN],
                                             const HealthBridgeTail *t) {
    write_be32(p + 0,  t->iram_free);
    write_be32(p + 4,  t->iram_min);
    write_be32(p + 8,  t->iram_largest);
    write_be16(p + 12, t->nomem_healed);
    write_be16(p + 14, t->nomem_healed_max_ms);
    write_be16(p + 16, t->reserve_held);
    write_be16(p + 18, t->nomem_cured);
    write_be16(p + 20, t->scan_devices);
    write_be16(p + 22, t->scan_freed_kb);
    write_be16(p + 24, t->hb_sent);
    write_be16(p + 26, t->hb_stale);
    write_be16(p + 28, t->hb_stale_busy);
    write_be16(p + 30, t->probe_stale);
    write_be16(p + 32, t->pace_waited);
    write_be16(p + 34, t->pace_deepest);
    write_be16(p + 36, t->cam_sent);
    write_be16(p + 38, t->cam_replaced);
    write_be16(p + 40, t->cam_failed);
    write_be16(p + 42, t->cam_fail_code);
    write_be16(p + 44, t->cam_slowest_ms);
}

// The ladder, written straight after the snapshot.
static inline void encode_mount_nomem_ladder(uint8_t p[MOUNT_EVENT_NOMEM_LADDER_LEN],
                                             const MountNomemLadder *l) {
    p[0] = l->steps;
    p[1] = l->ble_stopped;
    write_be16(p + 2,  l->t_pause_ms);
    write_be16(p + 4,  l->t_free_ms);
    write_be16(p + 6,  l->t_reserve_ms);
    write_be16(p + 8,  l->t_end_ms);
    write_be16(p + 10, l->reserve_bytes);
    write_be32(p + 12, l->iram_after_free);
    write_be32(p + 16, l->iram_after_reserve);
}

// The NO_MEM snapshot, written straight after the common 14 event bytes.
static inline void encode_mount_nomem_snapshot(uint8_t p[MOUNT_EVENT_NOMEM_SNAP_LEN],
                                               const MountNomemSnapshot *s) {
    write_be32(p + 0,  s->uptime_s);
    write_be32(p + 4,  s->accepted);
    write_be16(p + 8,  s->since_cb_ms);
    write_be16(p + 10, s->since_ok_ms);
    write_be16(p + 12, s->since_rx_ms);
    write_be16(p + 14, s->in_flight);
    write_be16(p + 16, s->leak_floor);
    write_be32(p + 18, s->iram_free);
    write_be32(p + 22, s->iram_min);
    write_be32(p + 26, s->iram_largest);
    p[30] = s->chan_now;
    p[31] = s->chan_hub;
    write_be16(p + 32, s->loop_max_ms);
    p[34] = s->loop_section;
    p[35] = s->ble;
    p[36] = s->first_cmd;
    write_be16(p + 37, s->cb_during);
    write_be16(p + 39, s->rx_during);
    write_be16(p + 41, s->refused_during);
}

// The link run, written straight after the common 14 event bytes.
static inline void encode_mount_link_run(uint8_t p[MOUNT_EVENT_LINK_RUN_LEN],
                                         const MountLinkRun *r) {
    write_be32(p + 0,  r->uptime_s);
    write_be32(p + 4,  r->dur_ms);
    write_be16(p + 8,  r->fails);
    write_be16(p + 10, r->refused);
    write_be16(p + 12, r->since_ok_ms);
    write_be16(p + 14, r->since_rx_ms);
    write_be16(p + 16, r->rx_during);
    write_be16(p + 18, r->t_first_rx);
    write_be16(p + 20, r->max_cb_gap_ms);
    write_be16(p + 22, r->in_flight);
    write_be16(p + 24, r->t_refresh);
    write_be16(p + 26, r->t_reinit);
    write_be16(p + 28, r->t_wifi);
    write_be16(p + 30, r->t_scan);
    p[32] = r->n_refresh;
    p[33] = r->n_reinit;
    p[34] = r->chan_start;
    p[35] = r->chan_end;
    p[36] = r->chan_hub;
    p[37] = r->ble_start;
    p[38] = r->ble_end;
    p[39] = r->ble_drops;
    write_be16(p + 40, r->cam_notifies);
    p[42] = (uint8_t)r->rssi_before;
    p[43] = (uint8_t)r->noise_before;
    p[44] = (uint8_t)r->rssi_first;
    p[45] = (uint8_t)r->noise_first;
    write_be32(p + 46, r->iram_free);
}

// The radio tail, written straight after the 64-byte link-run event.
static inline void encode_mount_link_radio(uint8_t p[MOUNT_EVENT_LINK_TAIL_LEN],
                                           const MountLinkRadio *t) {
    write_be32(p + 0,  t->first_fail_ms);
    write_be32(p + 4,  t->scan_ms);
    p[8] = t->scan_why;
    write_be32(p + 9,  (uint32_t)t->scan_silence_ms);
    write_be32(p + 13, t->off_ms);
    p[17] = t->off_chan;
    write_be32(p + 18, t->back_ms);
    write_be16(p + 22, t->scans);
    write_be16(p + 24, t->scans_done);
    write_be16(p + 26, t->offs);
    p[28] = t->scan_aps;
    p[29] = t->n_wev;
    for (int i = 0; i < MOUNT_LINK_WEV_SLOTS; i++) {
        p[30 + 6 * i] = t->wev_code[i];
        p[31 + 6 * i] = t->wev_raw[i];
        write_be32(p + 32 + 6 * i, t->wev_ms[i]);
    }
}

// Build a CMD_POSITION packet (17-byte payload, physical units).
static inline uint16_t build_position(uint8_t *buf, uint8_t mount_id, uint16_t seq,
                                       float pan_deg, float tilt_deg,
                                       float slider_mm, int32_t zoom_steps,
                                       uint8_t moving_mask) {
    uint8_t p[17];
    write_be_float(p + 0,  pan_deg);
    write_be_float(p + 4,  tilt_deg);
    write_be_float(p + 8,  slider_mm);
    write_be32(p + 12, (uint32_t)zoom_steps);
    p[16] = moving_mask;
    return build_packet(buf, mount_id, seq, CMD_POSITION, p, 17);
}

static inline uint16_t build_limits_found(uint8_t *buf, uint8_t mount_id,
                                           uint16_t seq, Axis axis,
                                           int32_t min_s, int32_t max_s) {
    uint8_t payload[9];
    payload[0] = (uint8_t)axis;
    write_be32(payload + 1, (uint32_t)min_s);
    write_be32(payload + 5, (uint32_t)max_s);
    return build_packet(buf, mount_id, seq, CMD_LIMITS_FOUND, payload, 9);
}

// ── CMD_LIMITS_FOUND with the find's readings ────────────────────────────────
// Since 2026-11-09 a limit find appends what it measured to the 9 bytes above,
// so the PC's Find Limits dialog can show it.  Tuning StallGuard used to need a
// USB cable to the Teensy inside the mount.  Every client reads the first 9
// bytes exactly as before (the hub hands only those to the 7" display), and a
// 9-byte message is a mount on older firmware: no readings.
//
//   [0..8]    axis, min, max — as build_limits_found()
//   [9]       the threshold the find used (the box's number, 0-255)
//   [10..11]  microsteps per motor turn on this axis
//   [12..22]  the runs at the home end, then [23..33] those at the far end:
//     +0      outcome, LIMIT_LEG_*, of the last of them
//     +1..4   steps travelled on the longest of them
//     +5..6   lowest SG_RESULT while it moved freely, of all of them (see
//             sg_readout.h); 0xFFFF = none
//     +7..8   last SG_RESULT of the last of them; 0xFFFF = none
//     +9..10  trip point: the chip calls a stall at SG_RESULT <= this
// and since a find touches every stop twice and measures the travel more than
// once (see limit_find.h), what came of that:
//   [34]      LIMIT_FIND_*: it worked, or why there are no limits
//   [35..36]  the speed of the runs, steps/s
//   [37]      crossings from one stop to the other
//   [38]      runs at a stop, in all
//   [39]      touches that noticed their stop late
//   [40]      stalls that were no stop
//   [41..42]  the latest a stop was noticed, steps
//   [43..44]  steps taken off the travel because of that
//   [45..46]  how far apart the crossings came out, steps
#define LIMIT_LEG_NOT_RUN        0    // the find ended before this leg
#define LIMIT_LEG_STALL          1    // stopped by a stall: the end, or a stiff spot
#define LIMIT_LEG_CAP            2    // went its whole travel cap with no stall
#define LIMIT_LEG_TIMEOUT        3    // ran out of time with no stall
#define LIMIT_SG_NONE            0xFFFF
#define LIMIT_FIND_OK            0
#define LIMIT_FIND_NO_STALL      1    // a run ended without one
#define LIMIT_FIND_STRAYS        2    // it kept stalling where no stop is
#define LIMIT_FIND_UNSURE        3    // stops noticed late and false ones: not told apart
#define LIMIT_FIND_NO_ROOM       4    // hardly any travel: all of it margin, or no more than a run-up
#define LIMIT_FIND_STOPPED       5    // stopped part-way, with the count no longer sure
#define LIMITS_FOUND_LEN         9
#define LIMIT_LEG_REPORT_LEN     11
#define LIMITS_FOUND_REPORT_LEN  34
#define LIMITS_FOUND_TRAVEL_LEN  47
static_assert(LIMITS_FOUND_REPORT_LEN == LIMITS_FOUND_LEN + 3 + 2 * LIMIT_LEG_REPORT_LEN,
              "the readings are the 9 bytes, threshold + turn size, and two legs");

typedef struct {
    uint8_t  outcome;      // LIMIT_LEG_*
    uint32_t travelled;    // steps
    uint16_t sg_lowest;
    uint16_t sg_last;
    uint16_t trip;
} LimitLegReport;

typedef struct {
    uint8_t        threshold;
    uint16_t       usteps_per_turn;
    LimitLegReport leg[2];  // [0] the home end (found first), [1] the far end
    uint8_t        result;  // LIMIT_FIND_*
    uint16_t       speed;   // steps/s
    uint8_t        crossings, runs, late, strays;
    uint16_t       latest, taken_off, spread;   // steps
} LimitFindReport;

static inline uint16_t build_limits_found_report(uint8_t *buf, uint8_t mount_id,
                                                 uint16_t seq, Axis axis,
                                                 int32_t min_s, int32_t max_s,
                                                 const LimitFindReport *r) {
    uint8_t p[LIMITS_FOUND_TRAVEL_LEN];
    p[0] = (uint8_t)axis;
    write_be32(p + 1, (uint32_t)min_s);
    write_be32(p + 5, (uint32_t)max_s);
    p[9] = r->threshold;
    write_be16(p + 10, r->usteps_per_turn);
    for (int i = 0; i < 2; i++) {
        uint8_t *q = p + 12 + i * LIMIT_LEG_REPORT_LEN;
        q[0] = r->leg[i].outcome;
        write_be32(q + 1, r->leg[i].travelled);
        write_be16(q + 5, r->leg[i].sg_lowest);
        write_be16(q + 7, r->leg[i].sg_last);
        write_be16(q + 9, r->leg[i].trip);
    }
    p[34] = r->result;
    write_be16(p + 35, r->speed);
    p[37] = r->crossings;
    p[38] = r->runs;
    p[39] = r->late;
    p[40] = r->strays;
    write_be16(p + 41, r->latest);
    write_be16(p + 43, r->taken_off);
    write_be16(p + 45, r->spread);
    return build_packet(buf, mount_id, seq, CMD_LIMITS_FOUND, p,
                        LIMITS_FOUND_TRAVEL_LEN);
}

// ── CMD_FIND_RUN ─────────────────────────────────────────────────────────────
// One run at an end stop, sent as it ends, in a find and in a homing alike.  For
// the PC app's log: with these a threshold and a find speed can be chosen from
// what the driver reported, on a mount nobody can get a cable to.  No client
// needs one, and nothing is lost if one goes missing.
//
//   [0]       axis
//   [1]       which run of this find it was, from 1
//   [2]       flags, LIMIT_RUN_*
//   [3]       what it was taken for: LfRun in limit_find.h, 0 = no stall
//   [4]       outcome, LIMIT_LEG_*
//   [5]       crossings begun
//   [6..7]    speed, steps/s
//   [8..9]    trip point: the chip calls a stall at SG_RESULT <= this
//   [10..25]  the count, steps from the home stop, four int32: where it set
//             off, where the stall pin was first looked at, where the stall was
//             noticed, and where it then stood
//   [26..29]  int32, how far past the last touch of this stop it was noticed
//   [30..31]  times the stall pin went high while it was looked at; saturates
//   [32..35]  the longest of those, and [36..39] the last, in microseconds
//   [40..41]  times it went high for less than LIMIT_PULSE_MIN_US: no stall
//   [42..43]  lowest SG_RESULT while it moved freely; 0xFFFF = none
//   [44..45]  and the mean
//   [46..47]  questions the driver did not answer
//   [48..51]  the count at the first of the readings that follow
//   [52..]    the newest readings, oldest first, one byte for each full step (32
//             steps of the count), up to LIMIT_RUN_TRACE_MAX: SG_RESULT / 2, or
//             255 where there was none
#define LIMIT_RUN_FAR            0x01   // at the far stop; clear: at the home stop
#define LIMIT_RUN_HOMING         0x02   // a homing; clear: a find
#define LIMIT_RUN_PULSE          0x04   // the pin was low again when the loop looked
#define LIMIT_RUN_LEVEL_ONLY     0x08   // from here on only a pin still high counts
#define LIMIT_RUN_SLOW_READS     0x10   // readings by the driver library, 50 ms apart
#define LIMIT_PULSE_MIN_US       20
#define LIMIT_RUN_LEN            52
#define LIMIT_RUN_TRACE_MAX      180    // LIMIT_RUN_LEN + this = CMD_SUBJECT_LIST's 232 bytes

typedef struct {
    uint8_t  axis, run, flags, kind, outcome, crossing;
    uint16_t speed, trip;
    int32_t  from, armed, noticed, stands, past;
    uint16_t pulses;
    uint32_t longest_us, last_us;
    uint16_t blips;
    uint16_t sg_lowest, sg_mean, sg_lost;
    int32_t  trace_from;
    uint8_t  n_trace;
    uint8_t  trace[LIMIT_RUN_TRACE_MAX];
} LimitRunReport;

static inline uint16_t build_find_run(uint8_t *buf, uint8_t mount_id, uint16_t seq,
                                      const LimitRunReport *r) {
    uint8_t p[LIMIT_RUN_LEN + LIMIT_RUN_TRACE_MAX];
    p[0] = r->axis;  p[1] = r->run;     p[2] = r->flags;
    p[3] = r->kind;  p[4] = r->outcome; p[5] = r->crossing;
    write_be16(p + 6,  r->speed);
    write_be16(p + 8,  r->trip);
    write_be32(p + 10, (uint32_t)r->from);
    write_be32(p + 14, (uint32_t)r->armed);
    write_be32(p + 18, (uint32_t)r->noticed);
    write_be32(p + 22, (uint32_t)r->stands);
    write_be32(p + 26, (uint32_t)r->past);
    write_be16(p + 30, r->pulses);
    write_be32(p + 32, r->longest_us);
    write_be32(p + 36, r->last_us);
    write_be16(p + 40, r->blips);
    write_be16(p + 42, r->sg_lowest);
    write_be16(p + 44, r->sg_mean);
    write_be16(p + 46, r->sg_lost);
    write_be32(p + 48, (uint32_t)r->trace_from);
    const uint8_t n = r->n_trace < LIMIT_RUN_TRACE_MAX ? r->n_trace : LIMIT_RUN_TRACE_MAX;
    memcpy(p + LIMIT_RUN_LEN, r->trace, n);
    return build_packet(buf, mount_id, seq, CMD_FIND_RUN, p, (uint8_t)(LIMIT_RUN_LEN + n));
}

static inline uint16_t build_pong(uint8_t *buf, uint8_t mount_id,
                                   uint16_t seq, uint32_t timestamp_ms) {
    uint8_t payload[4];
    write_be32(payload, timestamp_ms);
    return build_packet(buf, mount_id, seq, CMD_PONG, payload, 4);
}

// ---------------------------------------------------------------------------
// v2 — Calibration sub-state notifications  (sent in CMD_CALIB_PROMPT)
// ---------------------------------------------------------------------------

typedef enum : uint8_t {
    CALIB_MOVING_TO_A  = 0x01,   // slider is moving to home — wait
    CALIB_WAIT_SET_A   = 0x02,   // at home: aim camera then send CMD_ADD_SUBJECT_SET_A
    CALIB_MOVING_TO_B  = 0x03,   // slider is moving to the far end, or for the third aim — wait
    CALIB_WAIT_SET_B   = 0x04,   // it is there: re-aim camera then send CMD_ADD_SUBJECT_SET_B
    CALIB_SOLVED       = 0x05,   // 3D position solved and stored, in RAM
    CALIB_ERROR        = 0x06,   // calibration failed (parallel rays / bad geometry)
} CalibPrompt;

// A subject is taught with three aims since 2026-12-23: at one end, at the other, and
// in between (shared/subject_aim.h says what the third is for).  The third is asked
// for with the same two prompts as the second, MOVING_TO_B and WAIT_SET_B, and taken
// with the same CMD_ADD_SUBJECT_SET_B, so that a client that knows of two aims only
// leads its operator through all three.  The bytes behind the prompt tell them apart:
//   [1] which aim it is about
//   [2] with the third, where: a first aim taken well in from its end of the rail
//       leaves that end unseen, and then the third is taken there
// The two are enough for a subject.  It is stored before the slider sets off for the
// third place, and CMD_ADD_SUBJECT_ABORT from then on only does without the third:
// the answer is CALIB_SOLVED.
#define CALIB_PROMPT_PAYLOAD_LEN   3
#define CALIB_AIM_SECOND           2
#define CALIB_AIM_THIRD            3
#define CALIB_IN_THE_MIDDLE        0
#define CALIB_AT_AN_END            1

static inline void encode_calib_prompt(uint8_t *p, CalibPrompt sub_state,
                                       uint8_t aim, uint8_t where) {
    p[0] = (uint8_t)sub_state;
    p[1] = aim;
    p[2] = where;
}

// ---------------------------------------------------------------------------
// v2 — Payload structs
// ---------------------------------------------------------------------------

// CMD_ADD_SUBJECT_START payload (17 bytes)
typedef struct __attribute__((packed)) {
    uint8_t subject_id;                  // 0–7
    char    name[SUBJECT_NAME_LEN];      // up to 16 bytes, null-padded
} PayloadAddSubjectStart;

// CMD_SET_SLIDER_MOVE payload (10 bytes)
typedef struct __attribute__((packed)) {
    uint8_t slot;          // 0–7
    // start_mm and end_mm stored as BE float (use write_be_float / be_float)
    uint8_t start_mm[4];
    uint8_t end_mm[4];
    uint8_t speed_preset;  // 1–4
} PayloadSetSliderMove;

// CMD_START_LOOK_AT_MOVE payload (3 bytes)
typedef struct __attribute__((packed)) {
    uint8_t subject_id;    // 0–7
    uint8_t direction;     // 0 = go to min/left limit, 1 = go to max/right limit
    uint8_t speed_preset;  // 1–4
} PayloadStartLookAtMove;

// ---------------------------------------------------------------------------
// v2 — Build helpers  (Mount → PC)
// ---------------------------------------------------------------------------

// CMD_LOOK_AT_STATUS  (14 bytes)
static inline uint16_t build_look_at_status(uint8_t *buf, uint8_t mount_id,
                                             uint16_t seq,
                                             float slider_pos_mm, float pan_deg,
                                             float tilt_deg, uint8_t subject_id,
                                             uint8_t flags) {
    uint8_t payload[14];
    write_be_float(payload + 0,  slider_pos_mm);
    write_be_float(payload + 4,  pan_deg);
    write_be_float(payload + 8,  tilt_deg);
    payload[12] = subject_id;
    payload[13] = flags;
    return build_packet(buf, mount_id, seq, CMD_LOOK_AT_STATUS, payload, 14);
}

// CMD_REF_CONFIRMED  (8 bytes)
static inline uint16_t build_ref_confirmed(uint8_t *buf, uint8_t mount_id,
                                            uint16_t seq,
                                            float pan_deg, float tilt_deg) {
    uint8_t payload[8];
    write_be_float(payload + 0, pan_deg);
    write_be_float(payload + 4, tilt_deg);
    return build_packet(buf, mount_id, seq, CMD_REF_CONFIRMED, payload, 8);
}

// CMD_CALIB_PROMPT  (1 byte, as before there was a third aim)
static inline uint16_t build_calib_prompt(uint8_t *buf, uint8_t mount_id,
                                           uint16_t seq, CalibPrompt sub_state) {
    uint8_t b = (uint8_t)sub_state;
    return build_packet(buf, mount_id, seq, CMD_CALIB_PROMPT, &b, 1);
}

// ── CALIB_SOLVED, with how far the sightings missed ─────────────────────────
// Since 2026-11-18 the SOLVED prompt carries, after its state byte, how far the
// subject's calibration sightings missed the point solved from them.  Sightlines
// aimed by hand almost never cross, so the solved point lies on none of them; the
// Teensy puts the miss back into the aim (SubjectAimFix), so the camera points
// exactly where Set was pressed.  This says how big that was, in the PC's log,
// where the Teensy's serial port is not.
// Every client reads byte 0 as before; a 1-byte SOLVED is older firmware.
//   [0]      CALIB_SOLVED
//   [1..8]   pan at A, tilt at A, pan at B, tilt at B — observed minus solved,
//            int16 hundredths of a degree
//   [9]      the subject's slot
//   [10]     SUBJECT_MISS_* flags
// And since 2026-12-23 all it was worked out from, so that the log can tell what the
// third aim was good for, and the sums can be done again:
//   [11..14] pan and tilt at the third place, like [1..8]
//   [15..18] how far off square to the rail, and off level, the reference proved to
//            be: what the misses above are left over from
//   [19..22] how far off the two aims alone would have pointed there: pan, tilt
//   [23..34] where A, B and the third were taken: mm along the rail, floats
//   [35..46] what they read against the reference: pan and tilt of A, of B, of the third
// Angles are int16 hundredths of a degree.  What there was no third aim for is 0.
#define SUBJECT_MISS_PAYLOAD_LEN   11
#define SUBJECT_SOLVED_PAYLOAD_LEN 47
#define SUBJECT_MISS_APPLIED       0x01   // put back: it aims exactly as set
#define SUBJECT_MISS_TOO_BIG       0x02   // bigger than aiming error: NOT put back
#define SUBJECT_MISS_BESIDE_RAIL   0x04   // subject beside the rail: NOT put back
#define SUBJECT_MISS_THREE_AIMS    0x08   // solved from three
#define SUBJECT_MISS_THIRD_UNFIT   0x10   // the third does not go with the two: left out

static inline int16_t subject_miss_centideg(float deg) {
    float c = deg * 100.0f;
    if (c >  32767.0f) c =  32767.0f;
    if (c < -32767.0f) c = -32767.0f;
    return (int16_t)(c >= 0.0f ? c + 0.5f : c - 0.5f);
}

static inline void encode_subject_miss(uint8_t *p, float pan_a, float tilt_a,
                                       float pan_b, float tilt_b,
                                       uint8_t slot, uint8_t flags) {
    p[0] = (uint8_t)CALIB_SOLVED;
    write_be16(p + 1, (uint16_t)subject_miss_centideg(pan_a));
    write_be16(p + 3, (uint16_t)subject_miss_centideg(tilt_a));
    write_be16(p + 5, (uint16_t)subject_miss_centideg(pan_b));
    write_be16(p + 7, (uint16_t)subject_miss_centideg(tilt_b));
    p[9]  = slot;
    p[10] = flags;
}

// All of it.  Each pair is pan, tilt; each three A, B, the third.
typedef struct {
    uint8_t slot, flags;
    float   miss[3][2];
    float   square, level;
    float   two[2];
    float   mm[3];
    float   seen[3][2];
} SubjectSolved;

static inline void encode_subject_solved(uint8_t *p, const SubjectSolved &s) {
    encode_subject_miss(p, s.miss[0][0], s.miss[0][1], s.miss[1][0], s.miss[1][1],
                        s.slot, s.flags);
    const float more[6] = { s.miss[2][0], s.miss[2][1], s.square, s.level, s.two[0], s.two[1] };
    for (int i = 0; i < 6; i++) write_be16(p + 11 + 2 * i, (uint16_t)subject_miss_centideg(more[i]));
    for (int i = 0; i < 3; i++) write_be_float(p + 23 + 4 * i, s.mm[i]);
    for (int i = 0; i < 6; i++) write_be16(p + 35 + 2 * i, (uint16_t)subject_miss_centideg(s.seen[i / 2][i % 2]));
}

static inline uint16_t build_calib_solved_miss(uint8_t *buf, uint8_t mount_id,
                                               uint16_t seq, float pan_a, float tilt_a,
                                               float pan_b, float tilt_b,
                                               uint8_t slot, uint8_t flags) {
    uint8_t p[SUBJECT_MISS_PAYLOAD_LEN];
    encode_subject_miss(p, pan_a, tilt_a, pan_b, tilt_b, slot, flags);
    return build_packet(buf, mount_id, seq, CMD_CALIB_PROMPT, p, SUBJECT_MISS_PAYLOAD_LEN);
}

// CMD_SUBJECT_LIST  (232 bytes)
// subjects[] must be an array of MAX_SUBJECTS entries; use valid=false for empty slots.
// The caller fills the buffer: valid(1) + name[16] + x_mm(4f) + y_mm(4f) + z_mm(4f) per record.
// This helper writes a pre-encoded 232-byte payload directly.
static inline uint16_t build_subject_list(uint8_t *buf, uint8_t mount_id,
                                           uint16_t seq,
                                           const uint8_t payload[SUBJECT_LIST_PAYLOAD_LEN]) {
    return build_packet(buf, mount_id, seq, CMD_SUBJECT_LIST,
                        payload, SUBJECT_LIST_PAYLOAD_LEN);
}
