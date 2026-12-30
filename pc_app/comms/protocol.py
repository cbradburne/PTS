"""
Packet protocol for camera mount controller.

Packet format:
  [0xAA][0x55][LEN:u8][MOUNT_ID:u8][SEQ_HI:u8][SEQ_LO:u8][CMD:u8][PAYLOAD...][CRC_HI:u8][CRC_LO:u8]

  LEN  = number of bytes from MOUNT_ID through end of PAYLOAD (does not include CRC).
  CRC  = CRC-16/CCITT-FALSE over bytes from LEN through end of PAYLOAD.

  MOUNT_ID: 0x00 = broadcast all mounts, 0x01-0x05 = individual mounts.
  SEQ:      rolling u16 sequence number; used to match ACK/NACK replies.
"""
from __future__ import annotations

import itertools
import logging
import math
import re
import struct
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Optional

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PACKET_START_1 = 0xAA
PACKET_START_2 = 0x55
MOUNT_BROADCAST = 0x00
NUM_MOUNTS = 20          # camera numbers run from 1 to this; a screen shows up to five
                         # of them, its location's (comms/locations.py)
NUM_POSITIONS = 10

# STATUS target_slot values (mirror of shared/protocol.h).
# 0-9 name the position slot a GOTO_SLOT move is heading for.  On a LOOK-AT
# mount there are no position slots 9 and 10 — slots 0-7 are subjects and 8/9
# are the guide arrows — so 8/9 instead report a running look-at slider move,
# and mean that ONLY when the mount is in look-at mode.  Check the mode before
# reading them.
TARGET_SLOT_NONE   = 0xFF
TARGET_SLOT_LA_MIN = 8    # look-at slider move running toward min (left arrow)
TARGET_SLOT_LA_MAX = 9    # look-at slider move running toward max (right arrow)

# Look-at mode reuses slots 8 and 9 as the ◀/▶ arrows, so their slot_at_mask
# bits mean "the slider is parked at that end of the rail" rather than "the
# mount is at the position stored here".
SLOT_LA_LEFT_END = 8      # slot_at bit: slider parked at the left end
SLOT_LA_RIGHT_END = 9     # slot_at bit: slider parked at the right end

# Minimum bytes in a valid packet: start(2) + len(1) + mount_id(1) + seq(2) + cmd(1) + crc(2) = 9
PACKET_MIN_SIZE = 9
PACKET_MAX_PAYLOAD = 256   # raised: CMD_SUBJECT_LIST needs 232 bytes

# Payload sizes for fixed-length large packets
STATE_REPORT_PAYLOAD_LEN = 182   # 10 slots × 16 bytes + 22 bytes metadata
# The short report the Teensy actually sends. 6 was masks and presets only; 22
# adds the slider and zoom limits, which nothing else tells a client that
# started after the last find-limits. See shared/protocol.h.
# 79 since the end margin was added at [77..78]; the decoder still accepts 73,
# 75 and 77 from older firmware. check_protocol.py holds this equal to the C
# header, which is the point of naming it here at all.
CONFIG_REPORT_PAYLOAD_LEN    = 79
# 83 with the find speeds at [79..82].  A length of its own: see the C header.
CONFIG_REPORT_FIND_SPEED_LEN = 83
# How fast an axis runs at its end stops in a find and a homing: slider mm/s,
# zoom motor degrees/s.
FIND_SPEED_SLIDER_DEFAULT = 25
FIND_SPEED_SLIDER_MIN     = 10
FIND_SPEED_SLIDER_MAX     = 50
FIND_SPEED_ZOOM_DEFAULT   = 180
FIND_SPEED_ZOOM_MIN       = 90
FIND_SPEED_ZOOM_MAX       = 900
# And the StallGuard thresholds that go with those two default speeds.
STALL_THRESHOLD_SLIDER_DEFAULT = 40
STALL_THRESHOLD_ZOOM_DEFAULT   = 70
SLIDER_END_MARGIN_MM_DEFAULT = 30
SLIDER_END_MARGIN_MM_MIN     = 3
SLIDER_END_MARGIN_MM_MAX     = 200
STATE_REPORT_LITE_LEN    = 6
STATE_REPORT_LIMITS_LEN  = 22
SAVE_SPEEDS_PAYLOAD_LEN  = 72    # (4 PT + 4 SL + 1 ZM) × 8 bytes
NUM_SLOTS = 10

# CMD_LIMITS_FOUND's readings, appended to its 9 bytes since 2026-11-09: what
# the find measured at each end, for the Find Limits dialog.  Layout in
# shared/protocol.h; check_protocol.py holds these equal to it and decodes a
# C-built message.  9 bytes are older firmware, with none, and 34 firmware from
# before a find touched every stop twice (2026-12-23).
LIMITS_FOUND_LEN         = 9
LIMIT_LEG_REPORT_LEN     = 11
LIMITS_FOUND_REPORT_LEN  = 34
LIMITS_FOUND_TRAVEL_LEN  = 47
LIMIT_LEG_NOT_RUN        = 0     # the find ended before this leg
LIMIT_LEG_STALL          = 1     # stopped by a stall: the end, or a stiff spot
LIMIT_LEG_CAP            = 2     # went its whole travel cap with no stall
LIMIT_LEG_TIMEOUT        = 3     # ran out of time with no stall
LIMIT_SG_NONE            = 0xFFFF
LIMIT_FIND_OK            = 0
LIMIT_FIND_NO_STALL      = 1     # a run ended without one
LIMIT_FIND_STRAYS        = 2     # it kept stalling where no stop is
LIMIT_FIND_UNSURE        = 3     # stops noticed late and false ones: not told apart
LIMIT_FIND_NO_ROOM       = 4     # hardly any travel: all of it margin, or no more than a run-up
LIMIT_FIND_STOPPED       = 5     # stopped part-way

# CMD_FIND_RUN: one run at an end stop, for the log.  Flags, and its length ahead
# of the trace.
LIMIT_RUN_FAR            = 0x01  # at the far stop; clear: at the home stop
LIMIT_RUN_HOMING         = 0x02  # a homing; clear: a find
LIMIT_RUN_PULSE          = 0x04  # the pin was low again when the loop looked
LIMIT_RUN_LEVEL_ONLY     = 0x08  # from here on only a pin still high counts
LIMIT_RUN_SLOW_READS     = 0x10  # readings by the driver library, 50 ms apart
LIMIT_PULSE_MIN_US       = 20
LIMIT_RUN_LEN            = 52
LIMIT_RUN_TRACE_MAX      = 180
LIMIT_RUN_TRACE_STEPS    = 32    # one reading for each full step
# What a run was taken for (LfRun in shared/limit_find.h); 0 = no stall.
LF_RUN_ARRIVED = 1               # the first time this stop is noticed
LF_RUN_AGREES  = 2               # where it was the last time
LF_RUN_LATE    = 3               # past that, and no further than a late driver goes
LF_RUN_PASSED  = 4               # so far past that the last one was no stop
LF_RUN_SHORT   = 5               # before it: a stall on the way

# CALIB_SOLVED's tail since 2026-11-18: how far the subject's two sightings
# missed its solved point, which the Teensy now puts back into the aim.  The
# longer one since 2026-12-23, with a third aim, has all that went into it.
SUBJECT_MISS_PAYLOAD_LEN   = 11
SUBJECT_SOLVED_PAYLOAD_LEN = 47
SUBJECT_MISS_APPLIED     = 0x01   # put back: it aims exactly as set
SUBJECT_MISS_TOO_BIG     = 0x02   # bigger than aiming error: NOT put back
SUBJECT_MISS_BESIDE_RAIL = 0x04   # subject beside the rail: NOT put back
SUBJECT_MISS_THREE_AIMS  = 0x08   # solved from three
SUBJECT_MISS_THIRD_UNFIT = 0x10   # the third does not go with the two: left out

# What follows the prompt in CALIB_PROMPT since then: which aim it is about, and
# where the third is taken.  The third is asked for with the second's prompts.
CALIB_PROMPT_PAYLOAD_LEN = 3
CALIB_AIM_SECOND         = 2
CALIB_AIM_THIRD          = 3
CALIB_IN_THE_MIDDLE      = 0
CALIB_AT_AN_END          = 1

# v2 look-at subject constants
MAX_SUBJECTS           = 8
MAX_SLIDER_MOVES       = 8
SUBJECT_NAME_LEN       = 16
SUBJECT_RECORD_LEN     = 29   # valid(1) + name(16) + x_mm(4f) + y_mm(4f) + z_mm(4f)
SUBJECT_LIST_PAYLOAD_LEN = MAX_SUBJECTS * SUBJECT_RECORD_LEN  # 232


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------

class Cmd(IntEnum):
    # PC → Mount
    JOG               = 0x01
    GOTO              = 0x02
    SAVE_POS          = 0x03   # legacy alias; use STORE_POS
    SET_SPEED_PRESET  = 0x04
    SET_LIMITS        = 0x05
    FIND_LIMITS       = 0x06
    SET_ORIENTATION   = 0x07
    E_STOP            = 0x08
    GET_STATUS        = 0x09
    PING              = 0x0A
    GET_STATE         = 0x0B   # request full state dump (slots + presets + limits)
    STORE_POS         = 0x0C   # store current position in slot N (1 byte: slot 0-9)
    CLEAR_POS         = 0x0D   # clear slot N (1 byte: slot 0-9)
    SET_ACTIVE_PRESET = 0x0E   # change active preset (2 bytes: group, preset 1-4)
    SAVE_SPEEDS       = 0x0F   # write 9 speed presets to EEPROM (72 bytes)
    GOTO_SLOT         = 0x10   # recall stored position by slot index (2 bytes: slot 0-9, pt_preset 1-4)
    MOVE_REL          = 0x11   # move relative to current position — same payload as GOTO (17 bytes)
    GET_CONFIG        = 0x12   # request speed presets + orientation from mount (no payload)
    FIND_HOME             = 0x13   # home one axis to its min end stop (1 byte: axis)
    SET_STALL_THRESHOLD   = 0x14   # set + persist StallGuard threshold and find speed (axis, threshold [, speed u16])
    GET_POSITION          = 0x15   # request an immediate POSITION reply (no payload)

    # PC → Mount  (v2 — look-at tracking)
    ADD_SUBJECT_START  = 0x20   # begin subject calibration: subject_id(1) + name(16) = 17B
    ADD_SUBJECT_SET_A  = 0x21   # record point A at slider home (no payload)
    ADD_SUBJECT_SET_B  = 0x22   # record point B at slider max (no payload)
    ADD_SUBJECT_ABORT  = 0x23   # cancel calibration in progress (no payload)
    DELETE_SUBJECT     = 0x24   # delete subject: subject_id(1)
    SET_REF            = 0x25   # set pan/tilt session reference: subject_id(1)
    SET_SLIDER_MOVE    = 0x26   # store slider move: slot(1)+start_mm(4f)+end_mm(4f)+preset(1) = 10B
    START_LOOK_AT_MOVE = 0x27   # start tracking: slider_slot(1)+subject_id(1)+max_pt_deg_s(4f) = 6B
    SWITCH_SUBJECT     = 0x28   # switch tracking target mid-move: subject_id(1)
    GET_SUBJECTS       = 0x29   # request full subject list (no payload)
    START_RUN          = 0x2A   # cycle the stored positions — the MOUNT runs it (no payload)
    STOP_RUN           = 0x2B   # end the mount's run, either kind (no payload)
    START_SLIDE        = 0x2C   # ◀/▶ with no subject: direction(1) + speed_preset(1)

    # Mount → PC
    STATUS            = 0x80
    LIMITS_FOUND      = 0x81
    ACK               = 0x82
    NACK              = 0x83
    PONG              = 0x84
    STATE_REPORT      = 0x85   # full state: 10 slots + active presets + limits
    CONFIG_REPORT     = 0x86   # config: orientation flags + 9 speed presets (73 bytes)
    HOME_COMPLETE     = 0x87   # homing finished (1 byte: axis)
    FIND_RUN          = 0x88   # one run at an end stop, for the log: decode_find_run()

    # Mount → PC  (v2)
    SUBJECT_LIST      = 0x90   # all subjects: 8 × SUBJECT_RECORD_LEN bytes (232B)
    LOOK_AT_STATUS    = 0x91   # live telemetry: slider_mm(4f)+pan_deg(4f)+tilt_deg(4f)+subj_id(1)+flags(1) = 14B
    REF_CONFIRMED     = 0x92   # reference set echo: pan_deg(4f)+tilt_deg(4f) = 8B
    CALIB_PROMPT      = 0x93   # calibration step notification: sub_state(1)

    # Hub-injected (never sent by Teensy — generated by hub ESP32 for all clients)
    LA_MOVE_DIR       = 0x94   # look-at move direction: 0=min(◀), 1=max(▶), 0xFF=stopped
    HUB_DIAG          = 0x95   # hub→all, once a second: usb_rx_bytes(u32)+usb_rx_pkts(u32)+reset_reason(1)
                               # +ghost_drops(u32)+usb_tx_freed(u16) — USB wedge diagnostic
    HUB_REINIT_ESPNOW = 0x96   # PC→hub: full esp_now reinit — recovers the hub→mount ESP-NOW send wedge
    HUB_RESTART       = 0x97   # PC→hub: full esp_restart() — escalation when 0x96 doesn't clear the wedge
    HUB_EVENT         = 0x98   # hub→USB-PC only: kind(1)+mount(1)+rssi(1)+state(1)+flags(1)+uptime_s(u32)
    HEALTH            = 0x99   # node→PC log: uniform 24B health record (see HealthPayload)
    POSITION          = 0x9A   # mount→clients: live positions, 17B (see PositionPayload):
                               # the answer to GET_POSITION

    # Pairing management — hub mount-table access for all clients (hub owns the
    # table in NVS; these give the PC/web app the same view/set/clear the 7"
    # display has).  Hub-consumed or hub-originated; never forwarded to mounts.
    GET_MOUNT_TABLE   = 0x9B   # client→hub, no payload: request a MOUNT_TABLE push
    MOUNT_TABLE       = 0x9C   # hub→clients, 30B: 5 × MAC(6); all-zero slot = unbound
    PAIR_CONFLICT     = 0x9D   # hub→clients, 13B: cam(1)+new_mac(6)+old_mac(6); cam=0 = dismiss
    PAIR_DECIDE       = 0x9E   # client→hub, 8B: cam(1)+decision(1: 1=replace, 0=ignore)+new_mac(6)
    PAIR_FORGET       = 0x9F   # client→hub, 1B: cam — clear (unbind) that slot
    MOUNT_ROUTE       = 0xA0   # hub→clients, 5B: per-cam 0 = direct, N = via satellite N
    SAT_HELLO         = 0xA3   # satellite→hub, 13B: its location name
    SAT_NAMES         = 0xA4   # hub→clients, 6×13B: slot → location name
    RESCAN_BASES      = 0xA5   # hub→mounts: a satellite returned, re-pick a base
    MOUNT_EVENT       = 0xA6   # mount→clients, 14B: why it restarted/recovered
    RF_REPORT         = 0xA7   # mount→clients, 14B: rssi + noise + rx drops + tx attempts/failed
    SAT_DOWNLINK      = 0xA8   # satellite→clients, 25B: offered/attempts/sent/refused + top cmds
    MOUNT_OUTAGE      = 0xA9   # hub→clients, 12B each: how long each mount was uncontrollable
    CAM_CONTROL        = 0xA1   # client→hub→mount: Blackmagic camera command, relayed verbatim
    CAM_STATUS         = 0xA2   # mount→clients: Blackmagic status, relayed verbatim
    # Camera and position names, held by the hub (see shared/names.h).
    NAMES_GET          = 0xAB   # client→hub: camera numbers, 1B each; empty = every named one
    NAME_SET           = 0xAC   # client→hub: {cam, slot | 0xFF, len, UTF-8} repeated
    NAMES              = 0xAD   # hub→clients: one camera's names, the camera's own first
    NAMES_REV          = 0xAE   # hub→clients, 8B: rev u32 BE + named count + the hub's limits
    HUB_NET            = 0xAF   # hub→clients, 72B: what reached it over the wire, its TCP clients
    # The multicam tracker's hold on a camera (firmware/shared/multicam_hold.h).
    # Sent and answered over the hub's WebSocket only; listed so the two agree.
    MC_TAKE            = 0xB0   # client→hub, 2B tracker: hold mount_id's camera for it
    MC_LET_GO          = 0xB1   # client→hub, 2B tracker: it has finished with the camera
    MC_JOG             = 0xB2   # client→hub, 7B: pan, tilt int16 BE, preset, tracker; a CMD_JOG 0x03 if held
    MC_RELEASED        = 0xB3   # hub→clients, 4B: why, from where, tracker (0: all) — the hub let it go
    MC_PC_TRACK        = 0xB4   # PC→hub (0xFE), 2B: camera, 1|0 — CV Track has it / is done
    # A board's new firmware without a cable (firmware/shared/fw_update.h, fw_update.py)
    FW_CTRL            = 0xB5   # client→board: ask, begin, poll, go, confirm, cancel
    FW_DATA            = 0xB6   # client→board: one piece of the new firmware
    FW_STATE           = 0xB7   # board→clients, 20B: how far it is, and what it wants
    # The red and green borders (firmware/shared/on_air.h, comms/on_air.py)
    ON_AIR             = 0xB8   # hub→clients, 9B: who says so, program(4), preview(4)
    LOCATION           = 0xB9   # client→hub: ask, set, remove, test; hub→clients: one location
    MULTIVIEW          = 0xBA   # hub→clients, 36B: what is where in one of a switcher's multiviews


# CMD_HEALTH node_type values (payload byte [0])
HEALTH_NODE_BRIDGE    = 1
HEALTH_NODE_SATELLITE = 4
HEALTH_NODE_NAMES = {0: "hub", HEALTH_NODE_BRIDGE: "bridge", 2: "teensy", 3: "display",
                     HEALTH_NODE_SATELLITE: "sat"}

# PayloadHealth.flags bits — spare bits in a byte every node already sends
# every 10 s, so no payload growth and no protocol version to think about.
HEALTH_FLAG_ANOMALY   = 0x01
HEALTH_FLAG_BLE_BUILD = 0x02   # mount firmware has camera support at all
HEALTH_FLAG_BLE_LINK  = 0x04   # ...and the camera is currently paired
HEALTH_FLAG_CAM_WR_ERR = 0x08  # a camera write failed since the last report
HEALTH_FLAG_CAM_SUBSCR = 0x10  # camera status notifications are subscribed
HEALTH_FLAG_CAM_RX     = 0x20  # at least one notification actually received
HEALTH_FLAG_CAM_UNPAIRED = 0x40  # no bond — pair on the mount (hold screen twice)
HEALTH_FLAG_CAM_CACHE_FULL = 0x80  # a camera parameter is being dropped, silently


class Axis(IntEnum):
    PAN    = 0
    TILT   = 1
    SLIDER = 2
    ZOOM   = 3


class AxisGroup(IntEnum):
    PAN_TILT    = 0
    SLIDER_ZOOM = 1   # slider presets (4 presets)
    ZOOM        = 2   # zoom has a single independent preset


class MountState(IntEnum):
    IDLE                = 0
    JOGGING             = 1
    MOVING_TO_POS       = 2
    FINDING_LIMITS      = 3
    ERROR               = 4
    LOOK_AT_MOVE        = 5   # v2: slider moving, pan/tilt tracking subject
    CALIBRATING_SUBJECT = 6   # v2: 2-point subject calibration in progress
    LOOK_AT_PRE_AIM     = 7   # v2: pre-aiming pan/tilt before slider starts
    # NOTE: keep in sync with MountState in firmware/shared/protocol.h — a
    # value missing here makes decode_status() raise and the PC app silently
    # drop every STATUS packet the mount sends while in that state.


class CalibPrompt(IntEnum):
    """Sub-state codes sent in Cmd.CALIB_PROMPT."""
    MOVING_TO_A = 0x01   # slider moving to home — wait
    WAIT_SET_A  = 0x02   # at home: aim camera then confirm
    MOVING_TO_B = 0x03   # slider moving to the far end, or for the third aim — wait
    WAIT_SET_B  = 0x04   # it is there: re-aim camera then confirm
    SOLVED      = 0x05   # 3D position solved and saved
    ERROR       = 0x06   # calibration failed (bad geometry)


class MountFlag(IntEnum):
    AT_MIN_LIMIT    = 0x01
    AT_MAX_LIMIT    = 0x02
    STALL_ERROR     = 0x04
    LIMITS_SET      = 0x08   # slider/zoom limits have been found
    HAS_SLIDER      = 0x10   # mount has a physical slider axis
    REF_SET         = 0x20   # v2: pan/tilt session reference established
    LOOK_AT_ACTIVE  = 0x40   # v2: look-at move currently running
    LOOK_AT_MODE    = 0x80   # v2: slider uses 3D triangulation mode


# STATUS byte [10], added by the mount's bridge: the runs the mount owns.  Its
# presence says the mount can run positions itself (see StatusPayload.run_flags).
STATUS_RUN_BYTE      = 10
STATUS_RUN_POSITIONS = 0x01   # cycling its stored positions (Cmd.START_RUN)
STATUS_RUN_LOOK_AT   = 0x02   # ping-ponging a subject (START_LOOK_AT_MOVE, repeat)


class EspnowRejectCode(IntEnum):
    """Why the hub's esp_now_send() refused a frame.

    A rejected send never becomes a transmission, so it moves no txfail counter.
    The hub logged this to Serial only, inside an enclosure, which is how the
    2026-09-12 outage ran 2 h 40 m with every counter that left the hub reading
    normal. NO_MEM, NOT_FOUND and IF are three different faults; the byte
    distinguishes them because a bare count cannot.
    """
    OTHER     = 0x00
    NO_MEM    = 0x01
    NOT_FOUND = 0x02
    IF        = 0x03
    ARG       = 0x04
    INTERNAL  = 0x05
    NOT_INIT  = 0x06


class NackError(IntEnum):
    BAD_CRC       = 0x01
    BAD_LENGTH    = 0x02
    UNKNOWN_CMD   = 0x03
    INVALID_PARAM = 0x04
    BUSY          = 0x05
    NO_REF        = 0x06   # v2: look-at refused — session reference not set


# ---------------------------------------------------------------------------
# CRC-16/CCITT-FALSE  (poly=0x1021, init=0xFFFF, no reflect)
# ---------------------------------------------------------------------------

def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = (crc << 1) ^ 0x1021
            else:
                crc <<= 1
        crc &= 0xFFFF
    return crc


# ---------------------------------------------------------------------------
# Packet building
# ---------------------------------------------------------------------------

_seq_counter = itertools.count(1)       # packets are built on several threads: next() is one step

def _next_seq() -> int:
    return next(_seq_counter) & 0xFFFF


def build_packet(mount_id: int, cmd: Cmd, payload: bytes = b"",
                 seq: Optional[int] = None) -> bytes:
    """Encode a complete packet ready for transmission."""
    if seq is None:
        seq = _next_seq()

    # LEN covers: mount_id(1) + seq(2) + cmd(1) + payload
    length = 1 + 2 + 1 + len(payload)
    header = bytes([mount_id, (seq >> 8) & 0xFF, seq & 0xFF, cmd]) + payload
    crc_input = bytes([length]) + header
    crc = crc16(crc_input)

    return bytes([PACKET_START_1, PACKET_START_2, length]) + header + bytes([crc >> 8, crc & 0xFF])


# The hub and the round screens go by the same list: shared/multicam_hold.h, mc_move_why().
_MOVES = frozenset({
    Cmd.GOTO, Cmd.GOTO_SLOT, Cmd.MOVE_REL, Cmd.START_LOOK_AT_MOVE, Cmd.SWITCH_SUBJECT,
    Cmd.ADD_SUBJECT_START, Cmd.ADD_SUBJECT_SET_A, Cmd.ADD_SUBJECT_SET_B,
    Cmd.START_SLIDE, Cmd.START_RUN, Cmd.FIND_HOME, Cmd.FIND_LIMITS})


def sets_moving(frame: bytes) -> bool:
    """Would this packet set its mount moving?  Not a jog of zeros: that is a stick let go,
    or a speed preset announced."""
    if len(frame) < 9 or frame[6] != Cmd.JOG:
        return len(frame) >= 9 and frame[6] in _MOVES
    p = frame[7:-2]
    mask = p[10] if len(p) > 10 and p[10] in (0x03, 0x0C) else 0x0F     # as the Teensy reads it
    return len(p) >= 8 and any(mask >> axis & 1 and any(p[2 * axis:2 * axis + 2])
                               for axis in range(4))


# ---------------------------------------------------------------------------
# Packet parsing
# ---------------------------------------------------------------------------

@dataclass
class Packet:
    mount_id: int
    seq: int
    cmd: Cmd
    payload: bytes


class ParseError(Exception):
    pass


def parse_packet(data: bytes) -> Packet:
    """
    Parse and validate a complete packet.
    Raises ParseError on any validation failure.
    """
    if len(data) < PACKET_MIN_SIZE:
        raise ParseError(f"Too short: {len(data)} bytes")

    if data[0] != PACKET_START_1 or data[1] != PACKET_START_2:
        raise ParseError("Bad start bytes")

    length = data[2]
    expected_total = 3 + length + 2  # start(2) + len(1) + length bytes + crc(2)

    if len(data) < expected_total:
        raise ParseError(f"Incomplete packet: need {expected_total}, have {len(data)}")

    crc_input = data[2 : 3 + length]          # from LEN byte through end of payload
    received_crc = (data[3 + length] << 8) | data[3 + length + 1]
    computed_crc = crc16(crc_input)

    if received_crc != computed_crc:
        raise ParseError(f"CRC mismatch: got {received_crc:#06x}, expected {computed_crc:#06x}")

    # Decode header fields inside the length-prefixed region
    body = data[3 : 3 + length]               # mount_id + seq(2) + cmd + payload
    if len(body) < 4:
        raise ParseError("Body too short")

    mount_id = body[0]
    seq = (body[1] << 8) | body[2]
    try:
        cmd = Cmd(body[3])
    except ValueError:
        raise ParseError(f"Unknown command: {body[3]:#04x}")

    payload = bytes(body[4:])

    return Packet(mount_id=mount_id, seq=seq, cmd=cmd, payload=payload)

# ---------------------------------------------------------------------------
# Packet stream reader  (reassembles packets from a byte stream)
# ---------------------------------------------------------------------------

class PacketReader:
    """
    Feed raw bytes from the serial port; call packets() to get complete
    parsed Packet objects.  Handles partial reads and framing.
    """

    # Cap on retained inter-packet bytes, so a stream that never contains a
    # newline can't grow this without bound.
    _TEXT_MAX = 4096
    # Minimum consecutive printable characters to count as a real message.
    _TEXT_MIN_RUN = 12

    def __init__(self):
        self._buf = bytearray()
        self._text = bytearray()   # bytes seen between frames — see text_lines()

    def feed(self, data: bytes) -> None:
        self._buf.extend(data)

    def packets(self) -> list[Packet]:
        results = []
        while True:
            # Find start sequence
            idx = self._find_start()
            if idx == -1:
                # No start found — discard everything except a possible
                # trailing 0xAA that might be the first byte of the next packet.
                if self._buf and self._buf[-1] == PACKET_START_1:
                    self._keep_text(self._buf[:-1])
                    self._buf = bytearray([PACKET_START_1])
                else:
                    self._keep_text(self._buf)
                    self._buf.clear()
                break
            if idx > 0:
                self._keep_text(self._buf[:idx])
                del self._buf[:idx]

            # Need at least 3 bytes to read LEN
            if len(self._buf) < 3:
                break

            length = self._buf[2]
            expected_total = 3 + length + 2

            if len(self._buf) < expected_total:
                break  # wait for more data

            packet_bytes = bytes(self._buf[:expected_total])
            del self._buf[:expected_total]

            try:
                results.append(parse_packet(packet_bytes))
            except ParseError as e:
                log.debug(f"Parse error (skipping packet): {e} — raw: {packet_bytes.hex(' ')}")
                # Don't re-raise — just skip this packet and keep reading.

        return results

    def _find_start(self) -> int:
        """Return index of first 0xAA 0x55 pair, or -1 if none found."""
        buf = self._buf
        for i in range(len(buf) - 1):
            if buf[i] == PACKET_START_1 and buf[i + 1] == PACKET_START_2:
                return i
        return -1

    def _keep_text(self, chunk) -> None:
        self._text.extend(chunk)
        if len(self._text) > self._TEXT_MAX:
            del self._text[:-self._TEXT_MAX]

    def text_lines(self) -> list[str]:
        """Drain complete lines of plain text the device printed between frames.

        The hub shares one USB serial link between this binary protocol and its
        own Serial.printf() diagnostics, so those land in the gaps between
        packets. They used to be discarded silently, which made the hub's log
        unreadable in a terminal — the interesting lines are buried in binary.
        Pulling them out here puts them in the PC app's log instead.
        """
        out = []
        while True:
            nl = self._text.find(b"\n")
            if nl == -1:
                break
            raw = bytes(self._text[:nl])
            del self._text[:nl + 1]
            # A line often has binary debris stuck to it (a truncated frame that
            # never completed), so pull out the printable runs rather than
            # judging the line as a whole. Random binary almost never produces a
            # long run of consecutive printable ASCII, real messages always do.
            run = bytearray()
            for b in raw + b"\x00":
                if 32 <= b < 127 or b == 9:
                    run.append(b)
                else:
                    if len(run) >= self._TEXT_MIN_RUN:
                        out.append(run.decode("ascii", "replace").strip())
                    run.clear()
        return out


# ---------------------------------------------------------------------------
# Payload encoders  (PC → Mount)
# ---------------------------------------------------------------------------

def encode_jog(pan_vel: int, tilt_vel: int, slider_vel: int, zoom_vel: int,
               pt_preset: int = 2, sz_preset: int = 2,
               axis_mask: int = 0x0F) -> bytes:
    """
    Encode joystick-driven velocities (clamped to [-1000, 1000])
    plus speed preset indices and an optional axis mask.

    axis_mask bits: 0=pan, 1=tilt, 2=slider, 3=zoom.  0x0F = all axes (default).
    0x03 = pan+tilt only — used in CV-tracking mode so the Teensy calls
    jogPanTilt() and leaves an in-progress moveSliderTo() undisturbed.
    The extra byte is only appended when axis_mask != 0x0F so existing
    firmware that doesn't know about it is unaffected.
    """
    def clamp(v): return max(-1000, min(1000, int(v)))
    pt = max(1, min(4, pt_preset))
    sz = max(1, min(4, sz_preset))
    base = struct.pack(">hhhhBB", clamp(pan_vel), clamp(tilt_vel),
                       clamp(slider_vel), clamp(zoom_vel), pt, sz)
    if axis_mask != 0x0F:
        return base + struct.pack("B", axis_mask & 0xFF)
    return base


def encode_goto(pan: int, tilt: int, slider: int, zoom: int,
                speed_preset: int) -> bytes:
    return struct.pack(">iiiib", pan, tilt, slider, zoom, speed_preset)


def encode_move_rel(d_pan: int, d_tilt: int, d_slider: int, d_zoom: int,
                    speed_preset: int) -> bytes:
    """Relative move — Teensy adds these deltas to its current position."""
    return struct.pack(">iiiib", d_pan, d_tilt, d_slider, d_zoom, speed_preset)


def encode_save_pos(slot: int) -> bytes:
    return struct.pack(">B", slot)


def encode_set_speed_preset(axis_group: AxisGroup, preset: int,
                             max_speed: int, accel: int) -> bytes:
    return struct.pack(">BBii", int(axis_group), preset, max_speed, accel)


def encode_set_limits(axis: Axis, min_steps: int, max_steps: int) -> bytes:
    return struct.pack(">Bii", int(axis), min_steps, max_steps)


def encode_find_settings(axis: Axis, stall_threshold: Optional[int],
                         find_speed: Optional[int] = None) -> bytes:
    """What FIND_LIMITS, FIND_HOME and SET_STALL_THRESHOLD all carry.  Without a
    find speed the mount keeps the one it has, and without a threshold both."""
    if stall_threshold is None:
        return bytes([int(axis)])
    p = struct.pack(">BB", int(axis), max(1, min(255, stall_threshold)))
    if find_speed is not None:
        p += struct.pack(">H", max(0, min(0xFFFF, int(find_speed))))
    return p


def encode_set_orientation(pan_invert: bool, slider_invert: bool,
                           has_slider: bool = True,
                           zoom_invert: bool = False,
                           lanc_zoom: bool = False,
                           tilt_invert: bool = False,
                           look_at_mode: bool = False,
                           slider_tilt_deg: float = 0.0,
                           slider_end_margin_mm: int | None = None) -> bytes:
    flags = ((0x01 if pan_invert    else 0) |
             (0x02 if slider_invert  else 0) |
             (0x04 if has_slider     else 0) |
             (0x08 if zoom_invert    else 0) |
             (0x10 if lanc_zoom      else 0) |
             (0x20 if tilt_invert    else 0) |
             (0x40 if look_at_mode   else 0))
    # Tenths of a degree, signed: 0.1 deg is far finer than a rail can be
    # shimmed, and int16 covers the full +/-90 with room to spare.
    tilt10 = int(round(max(-90.0, min(90.0, slider_tilt_deg)) * 10.0))
    if slider_end_margin_mm is None:
        # Omitted leaves the mount's stored margin alone, which is what the hub
        # display relies on: it sends the flags byte only, and an Apply from the
        # display must not reset the rail's end margin.
        return struct.pack(">Bh", flags, tilt10)
    margin = max(SLIDER_END_MARGIN_MM_MIN,
                 min(SLIDER_END_MARGIN_MM_MAX, int(slider_end_margin_mm)))
    return struct.pack(">BhH", flags, tilt10, margin)


def encode_ping(timestamp_ms: int) -> bytes:
    return struct.pack(">I", timestamp_ms & 0xFFFFFFFF)


# ---------------------------------------------------------------------------
# Payload decoders  (Mount → PC)
# ---------------------------------------------------------------------------

@dataclass
class StatusPayload:
    state: MountState
    flags: int
    # Extended fields (25-byte STATUS)
    active_pt_preset:   int = 2    # 1-4
    active_sl_preset:   int = 2    # 1-4
    slot_occupied_mask:   int = 0    # bits 0-9: slot N has stored position
    slot_at_mask:         int = 0    # bits 0-9: mount is AT slot N
    target_slot:          int = 0xFF # slot currently being moved to (0xFF = none)
    active_la_subject:    int = 0xFF # active look-at subject (0-7, 0xFF = none)
    # False when the sender used the 9-byte STATUS, which has no byte [9] and so
    # carries no look-at subject at all.  ABSENT IS NOT "NONE": the mount bridge's
    # send_status_heartbeat() hand-rolls a 9-byte STATUS while the shared
    # build_status() sends 10, so both lengths arrive from one mount.  Reading the
    # missing byte as 0xFF wiped a known subject on every short packet and made
    # the stored-location border flicker red/green several times a second.
    la_subject_present:  bool = False
    # Byte [10], appended by the mount's bridge: the runs the MOUNT owns
    # (STATUS_RUN_POSITIONS / STATUS_RUN_LOOK_AT).  None when absent — bridge
    # firmware from before mount-owned position runs, where the app drives a
    # position run itself.  Absent is a capability answer, not "no run".
    run_flags:          Optional[int] = None

    @property
    def at_min_limit(self) -> bool:
        return bool(self.flags & MountFlag.AT_MIN_LIMIT)

    @property
    def at_max_limit(self) -> bool:
        return bool(self.flags & MountFlag.AT_MAX_LIMIT)

    @property
    def stall_error(self) -> bool:
        return bool(self.flags & MountFlag.STALL_ERROR)

    @property
    def limits_set(self) -> bool:
        return bool(self.flags & MountFlag.LIMITS_SET)

    @property
    def has_slider(self) -> bool:
        return bool(self.flags & MountFlag.HAS_SLIDER)

    @property
    def look_at_mode(self) -> bool:
        return bool(self.flags & MountFlag.LOOK_AT_MODE)


@dataclass
class StateReportPayload:
    slots: list
    slot_occupied_mask: int
    slot_at_mask: int
    active_pt_preset: int
    active_sl_preset: int
    slider_min_steps: int
    slider_max_steps: int
    zoom_min_steps: int
    zoom_max_steps: int


@dataclass
class LimitLegReport:
    """One end of a limit find, as the mount measured it."""
    outcome:   int            # LIMIT_LEG_*
    travelled: int            # steps
    sg_lowest: Optional[int]  # lowest SG_RESULT while moving, the approach left out
    sg_last:   Optional[int]  # last SG_RESULT while moving
    trip:      int            # the driver calls a stall at SG_RESULT <= this


@dataclass
class LimitFindReport:
    threshold:       int      # the box's number the find ran with
    usteps_per_turn: int
    legs:            list     # [home end, far end], LimitLegReport each
    # Since 2026-12-23; None from firmware before.
    result:          Optional[int] = None   # LIMIT_FIND_*
    speed:           int = 0  # of the runs, steps/s
    crossings:       int = 0  # from one stop to the other
    runs:            int = 0  # at a stop, in all
    late:            int = 0  # touches that noticed their stop late
    strays:          int = 0  # stalls that were no stop
    latest:          int = 0  # the latest a stop was noticed, steps
    taken_off:       int = 0  # steps taken off the travel because of that
    spread:          int = 0  # how far apart the crossings came out, steps

    @property
    def both_stalled(self) -> bool:
        """Both ends were called.  With no limits to show for it they lay so
        close together that nothing was left between the end margins: the find
        stopped too soon, where any other find with no limits never stopped."""
        return all(leg.outcome == LIMIT_LEG_STALL for leg in self.legs)


@dataclass
class LimitRunReport:
    """One run at an end stop (CMD_FIND_RUN).  Places are steps from the home
    stop, counted towards the far one."""
    axis:       Axis
    run:        int            # which one of this find, from 1
    flags:      int            # LIMIT_RUN_*
    kind:       int            # LF_RUN_*, 0 = no stall
    outcome:    int            # LIMIT_LEG_*
    crossing:   int            # crossings begun
    speed:      int            # steps/s
    trip:       int            # the driver calls a stall at SG_RESULT <= this
    start:      int            # where it set off
    armed:      int            # where the stall pin was first looked at
    noticed:    int            # where the stall was noticed
    stands:     int            # where it then stood
    past:       int            # how far past the last touch of this stop
    pulses:     int            # times the pin went high while it was looked at
    longest_us: int
    last_us:    int
    blips:      int            # times it went high for less than LIMIT_PULSE_MIN_US
    sg_lowest:  Optional[int]  # while it moved freely
    sg_mean:    Optional[int]
    sg_lost:    int            # questions the driver did not answer
    trace_from: int            # the place of the first reading in the trace
    trace:      bytes          # SG_RESULT / 2 for each full step, 255 = none

    @property
    def far(self) -> bool:
        return bool(self.flags & LIMIT_RUN_FAR)

    @property
    def homing(self) -> bool:
        return bool(self.flags & LIMIT_RUN_HOMING)


@dataclass
class LimitsFoundPayload:
    axis: Axis
    min_steps: int
    max_steps: int
    report: Optional[LimitFindReport] = None   # None from firmware before the readings


@dataclass
class AckPayload:
    acked_seq: int


@dataclass
class NackPayload:
    nacked_seq: int
    error: NackError


def decode_status(payload: bytes) -> StatusPayload:
    if len(payload) < 9:
        raise ParseError(f"STATUS payload too short: {len(payload)} bytes")

    # ">BBBBHHB" = state, flags, pt_preset, sl_preset, occupied(16), at(16), target
    fields = struct.unpack(">BBBBHHB", payload[:9])

    # Byte [9] (added in v2): active look-at subject (0-7, 0xFF = none).
    # Track presence separately — a short STATUS means "not reported", which
    # callers must not confuse with "reported as none".
    has_la_subject    = len(payload) >= 10
    active_la_subject = payload[9] if has_la_subject else 0xFF

    return StatusPayload(
        state              = MountState(fields[0]),
        flags              = fields[1],
        active_pt_preset   = fields[2],
        active_sl_preset   = fields[3],
        slot_occupied_mask = fields[4],
        slot_at_mask       = fields[5],
        target_slot        = fields[6],
        active_la_subject  = active_la_subject,
        la_subject_present = has_la_subject,
        run_flags          = (payload[STATUS_RUN_BYTE]
                              if len(payload) > STATUS_RUN_BYTE else None),
    )


def decode_state_report(payload: bytes) -> StateReportPayload:
    """Decode CMD_STATE_REPORT.

    Accepts three payload sizes, longest first — length-tolerant because a
    mount on older firmware is a working mount, not a parse error:
      • 6 bytes  — the original short report:
                   occupied(H) | slot_at(H) | pt_preset(B) | sl_preset(B)
                   No slot positions and no limits; the PC app keeps whatever
                   it already holds for this mount.
      • 22 bytes — the same, plus slider and zoom min/max as int32. This is
                   what current Teensy firmware sends, and it is the only thing
                   that tells a client the limits without a find-limits running
                   while it happens to be listening.
      • 182 bytes — full format: 10 × (pan,tilt,slider,zoom) int32 +
                   masks + presets + limits.

    0/0 for an axis means its limits have not been found.
    """
    if len(payload) < STATE_REPORT_LITE_LEN:
        raise ParseError(f"STATE_REPORT payload too short: {len(payload)}")

    if len(payload) < STATE_REPORT_PAYLOAD_LEN:
        occupied, at_mask = struct.unpack(">HH", payload[0:4])
        pt_preset = payload[4]
        sl_preset = payload[5]
        if len(payload) >= STATE_REPORT_LIMITS_LEN:
            sl_min, sl_max, zm_min, zm_max = struct.unpack(">iiii", payload[6:22])
        else:
            sl_min = sl_max = zm_min = zm_max = 0
        return StateReportPayload(
            slots=[None] * NUM_SLOTS,   # positions not transmitted
            slot_occupied_mask=occupied,
            slot_at_mask=at_mask,
            active_pt_preset=pt_preset,
            active_sl_preset=sl_preset,
            slider_min_steps=sl_min,
            slider_max_steps=sl_max,
            zoom_min_steps=zm_min,
            zoom_max_steps=zm_max,
        )

    # Full 182-byte format.
    slots = []
    for i in range(NUM_SLOTS):
        off = i * 16
        pan, tilt, slider, zoom = struct.unpack(">iiii", payload[off:off + 16])
        slots.append((pan, tilt, slider, zoom))
    occupied, at_mask = struct.unpack(">HH", payload[160:164])
    pt_preset = payload[164]
    sl_preset = payload[165]
    sl_min, sl_max, zm_min, zm_max = struct.unpack(">iiii", payload[166:182])
    return StateReportPayload(
        slots=slots,
        slot_occupied_mask=occupied,
        slot_at_mask=at_mask,
        active_pt_preset=pt_preset,
        active_sl_preset=sl_preset,
        slider_min_steps=sl_min,
        slider_max_steps=sl_max,
        zoom_min_steps=zm_min,
        zoom_max_steps=zm_max,
    )


@dataclass
class ConfigReportPayload:
    """Decoded CMD_CONFIG_REPORT."""
    pan_invert:    bool
    tilt_invert:   bool
    slider_invert: bool
    has_slider:    bool
    zoom_invert:   bool
    lanc_zoom:     bool
    # Speed presets in physical units (deg/s or mm/s, deg/s² or mm/s²)
    pt_presets: list  # list of 4 (max_speed, accel) tuples, index 0 = preset 1
    sl_presets: list  # list of 4 (max_speed, accel) tuples
    zm_preset:  tuple # (max_speed, accel)
    # StallGuard thresholds stored on the mount (bytes 73-74; 0 = unknown/old firmware)
    stall_threshold_slider: int = 0
    stall_threshold_zoom:   int = 0
    look_at_mode:           bool = False
    slider_tilt_deg: float = 0.0   # rail inclination, deg; 0 = level
    # How far the usable rail is held back from EACH stall, whole mm. 0 = the
    # mount is on firmware from before the field existed.
    slider_end_margin_mm: int = 0
    # How fast a find runs at the end stops: slider mm/s, zoom motor degrees/s.
    # 0 = firmware from before it was a setting.
    find_speed_slider: int = 0
    find_speed_zoom:   int = 0


def decode_config_report(payload: bytes) -> ConfigReportPayload:
    """
    Decode CMD_CONFIG_REPORT (83-byte payload; 73 and up accepted for old firmware).
    Layout:
      [0]       orientation flags (bit0=pan_inv, bit1=slider_inv, bit2=has_slider, bit3=zoom_inv, bit4=lanc_zoom, bit5=tilt_inv)
      [1..32]   4 × PT preset: uint32 max_speed + uint32 accel (presets 1-4)
      [33..64]  4 × SL preset: uint32 max_speed + uint32 accel
      [65..72]  1 × ZM preset: uint32 max_speed + uint32 accel
      [73]      stall_threshold[AXIS_SLIDER]
      [74]      stall_threshold[AXIS_ZOOM]
      [75..76]  slider tilt, int16, TENTHS of a degree, signed (0 = level)
      [77..78]  slider end margin, uint16, mm
      [79..82]  find speed, uint16: slider mm/s, zoom degrees/s

    Older firmware sends 73 or 75 bytes; the tilt then reads 0, which is a level
    rail and the behaviour those versions already had.
    """
    if len(payload) < 73:
        raise ParseError(f"CONFIG_REPORT payload too short: {len(payload)}")
    ori = payload[0]
    pan_invert    = bool(ori & 0x01)
    slider_invert = bool(ori & 0x02)
    has_slider    = bool(ori & 0x04)
    zoom_invert   = bool(ori & 0x08)
    lanc_zoom     = bool(ori & 0x10)
    tilt_invert   = bool(ori & 0x20)
    look_at_mode  = bool(ori & 0x40)
    pt_presets = []
    for p in range(4):
        off = 1 + p * 8
        spd, acc = struct.unpack(">II", payload[off:off + 8])
        pt_presets.append((spd, acc))
    sl_presets = []
    for p in range(4):
        off = 33 + p * 8
        spd, acc = struct.unpack(">II", payload[off:off + 8])
        sl_presets.append((spd, acc))
    zm_spd, zm_acc = struct.unpack(">II", payload[65:73])
    sg_slider = payload[73] if len(payload) >= 75 else 0
    sg_zoom   = payload[74] if len(payload) >= 75 else 0
    # Tenths of a degree, signed.  Absent on older firmware — a level rail.
    slider_tilt_deg = (struct.unpack(">h", payload[75:77])[0] / 10.0
                       if len(payload) >= 77 else 0.0)
    # Whole mm. Absent on older firmware, and 0 says so — the caller keeps
    # whatever it already had rather than showing a rail with no margin.
    slider_end_margin_mm = (struct.unpack(">H", payload[77:79])[0]
                            if len(payload) >= 79 else 0)
    find_slider, find_zoom = (struct.unpack(">HH", payload[79:83])
                              if len(payload) >= CONFIG_REPORT_FIND_SPEED_LEN else (0, 0))

    return ConfigReportPayload(
        find_speed_slider=find_slider,
        find_speed_zoom=find_zoom,
        slider_tilt_deg=slider_tilt_deg,
        slider_end_margin_mm=slider_end_margin_mm,
        pan_invert=pan_invert,
        tilt_invert=tilt_invert,
        slider_invert=slider_invert,
        has_slider=has_slider,
        zoom_invert=zoom_invert,
        lanc_zoom=lanc_zoom,
        look_at_mode=look_at_mode,
        pt_presets=pt_presets,
        sl_presets=sl_presets,
        zm_preset=(zm_spd, zm_acc),
        stall_threshold_slider=sg_slider,
        stall_threshold_zoom=sg_zoom,
    )


def decode_limits_found(payload: bytes) -> LimitsFoundPayload:
    axis_raw, min_steps, max_steps = struct.unpack(">Bii", payload[:LIMITS_FOUND_LEN])
    report = None
    if len(payload) >= LIMITS_FOUND_REPORT_LEN:
        threshold, per_turn = struct.unpack(">BH", payload[9:12])
        legs = []
        for i in range(2):
            off = 12 + i * LIMIT_LEG_REPORT_LEN
            outcome, travelled, lowest, last, trip = struct.unpack(
                ">BIHHH", payload[off:off + LIMIT_LEG_REPORT_LEN])
            legs.append(LimitLegReport(
                outcome=outcome, travelled=travelled,
                sg_lowest=None if lowest == LIMIT_SG_NONE else lowest,
                sg_last=None if last == LIMIT_SG_NONE else last,
                trip=trip))
        report = LimitFindReport(threshold=threshold, usteps_per_turn=per_turn, legs=legs)
        if len(payload) >= LIMITS_FOUND_TRAVEL_LEN:
            (report.result, report.speed, report.crossings, report.runs, report.late,
             report.strays, report.latest, report.taken_off, report.spread) = struct.unpack(
                ">BHBBBBHHH", payload[LIMITS_FOUND_REPORT_LEN:LIMITS_FOUND_TRAVEL_LEN])
    return LimitsFoundPayload(axis=Axis(axis_raw), min_steps=min_steps,
                              max_steps=max_steps, report=report)


def decode_find_run(payload: bytes) -> LimitRunReport:
    if len(payload) < LIMIT_RUN_LEN:
        raise ParseError(f"FIND_RUN payload too short: {len(payload)}")
    (axis, run, flags, kind, outcome, crossing, speed, trip, start, armed, noticed,
     stands, past, pulses, longest_us, last_us, blips, lowest, mean, lost,
     trace_from) = struct.unpack(">BBBBBBHHiiiiiHIIHHHHi", payload[:LIMIT_RUN_LEN])
    return LimitRunReport(
        axis=Axis(axis), run=run, flags=flags, kind=kind, outcome=outcome,
        crossing=crossing, speed=speed, trip=trip, start=start, armed=armed,
        noticed=noticed, stands=stands, past=past, pulses=pulses,
        longest_us=longest_us, last_us=last_us, blips=blips,
        sg_lowest=None if lowest == LIMIT_SG_NONE else lowest,
        sg_mean=None if mean == LIMIT_SG_NONE else mean,
        sg_lost=lost, trace_from=trace_from, trace=bytes(payload[LIMIT_RUN_LEN:]))


def decode_home_complete(payload: bytes) -> Axis:
    """Decode CMD_HOME_COMPLETE — returns the axis that finished homing."""
    return Axis(payload[0])


@dataclass
class HealthPayload:
    """Decoded CMD_HEALTH (24-byte payload) — uniform node health record."""
    node_type:     int    # 0=hub 1=bridge 2=teensy 3=display 4=sat (HEALTH_NODE_NAMES)
    reset_reason:  int
    uptime_s:      int
    free_heap:     int
    min_free_heap: int
    loop_max_ms:   int    # worst loop/task iteration since last report
    tx_fail:       int    # cumulative link send failures (wraps)
    rssi:          int
    flags:         int    # HEALTH_FLAG_* bits
    node_u32:      int    # node-specific counter (hub=ghost drops, bridge=reinits)
    # The bridge tail (HEALTH_BRIDGE_TAIL_LEN bytes after the 24); None when the
    # sender predates it or is not a bridge.  Internal RAM because free_heap on
    # a mount counts the PSRAM and cannot move for what the radio allocates.
    iram_free:           Optional[int] = None
    iram_min:            Optional[int] = None
    iram_largest:        Optional[int] = None
    nomem_healed:        Optional[int] = None   # NO_MEM runs that ended by themselves
    nomem_healed_max_ms: Optional[int] = None
    reserve_held:        Optional[int] = None   # internal-RAM reserve held, bytes
    nomem_cured:         Optional[int] = None   # NO_MEM runs the ladder ended
    scan_devices:        Optional[int] = None   # devices the last camera scan heard
    scan_freed_kb:       Optional[int] = None   # ...and KB freeing them gave back (0 once
                                                # the scan keeps nothing)
    # Since the previous report, not since boot.  A measurement of a suspected
    # fault (see _hb_stale in the mount firmware), not of a fixed one.
    hb_sent:             Optional[int] = None   # STATUS heartbeats, any cause
    hb_stale:            Optional[int] = None   # ...sent only because `now` was stale
    hb_stale_busy:       Optional[int] = None   # ...with a send already in flight
    probe_stale:         Optional[int] = None   # Teensy probes, same stale `now`
    # The send pacing (shared/tx_pacer.h), this window: sends that waited for the
    # one in flight, and the most waiting at once (HEALTH_PACE_OFF: not paced).
    pace_waited:         Optional[int] = None
    pace_deepest:        Optional[int] = None
    # The camera's commands this window (shared/cam_cmd_queue.h on the mount):
    # written to the camera, replaced by a newer value while they waited, failed,
    # the last failure's code (CAM_FAIL_*), and the camera's slowest answer.
    cam_sent:            Optional[int] = None
    cam_replaced:        Optional[int] = None
    cam_failed:          Optional[int] = None
    cam_fail_code:       Optional[int] = None
    cam_slowest_ms:      Optional[int] = None

    @property
    def anomaly(self) -> bool:
        return bool(self.flags & 0x01)

    @property
    def node_name(self) -> str:
        return HEALTH_NODE_NAMES.get(self.node_type, f"type{self.node_type}")


def bridge_reinits(node_u32: int) -> int:
    """A mount bridge's ESP-NOW restart count, from its HEALTH node_u32.

    Bits 7-4 of the low byte; it saturates at 15 in the firmware.  One place
    for the layout, because the NODE HEALTH line and the presence log both
    read it.
    """
    return (node_u32 >> 4) & 0x0F


def decode_health(payload: bytes) -> HealthPayload:
    """Decode CMD_HEALTH (24-byte payload)."""
    if len(payload) < 24:
        raise ParseError(f"HEALTH payload too short: {len(payload)}")
    (node_type, reset_reason, uptime_s, free_heap, min_free,
     loop_max_ms, tx_fail, rssi, flags, node_u32) = struct.unpack(
        ">BBIIIHHbBI", payload[:24])
    # The bridge tail grew with the NO_MEM ladder; each part is read when the
    # payload is long enough for it, so a mount on 466477d still reads right.  No
    # other board has one: what follows their 24 bytes is which firmware they run
    # (fw_versions.py), and whatever they add after that.
    tail = {}
    payload = payload if node_type == HEALTH_NODE_BRIDGE else payload[:24]
    if len(payload) >= 24 + _HEALTH_BRIDGE_TAIL_V1:
        (tail["iram_free"], tail["iram_min"], tail["iram_largest"],
         tail["nomem_healed"], tail["nomem_healed_max_ms"]) = struct.unpack(
            ">IIIHH", payload[24:24 + _HEALTH_BRIDGE_TAIL_V1])
    if len(payload) >= 24 + _HEALTH_BRIDGE_TAIL_V2:
        (tail["reserve_held"], tail["nomem_cured"], tail["scan_devices"],
         tail["scan_freed_kb"]) = struct.unpack(
            ">HHHH", payload[24 + _HEALTH_BRIDGE_TAIL_V1:24 + _HEALTH_BRIDGE_TAIL_V2])
    if len(payload) >= 24 + _HEALTH_BRIDGE_TAIL_V3:
        (tail["hb_sent"], tail["hb_stale"], tail["hb_stale_busy"],
         tail["probe_stale"]) = struct.unpack(
            ">HHHH", payload[24 + _HEALTH_BRIDGE_TAIL_V2:24 + _HEALTH_BRIDGE_TAIL_V3])
    if len(payload) >= 24 + _HEALTH_BRIDGE_TAIL_V4:
        tail["pace_waited"], tail["pace_deepest"] = struct.unpack(
            ">HH", payload[24 + _HEALTH_BRIDGE_TAIL_V3:24 + _HEALTH_BRIDGE_TAIL_V4])
    if len(payload) >= 24 + HEALTH_BRIDGE_TAIL_LEN:
        (tail["cam_sent"], tail["cam_replaced"], tail["cam_failed"],
         tail["cam_fail_code"], tail["cam_slowest_ms"]) = struct.unpack(
            ">HHHHH", payload[24 + _HEALTH_BRIDGE_TAIL_V4:24 + HEALTH_BRIDGE_TAIL_LEN])
    return HealthPayload(
        node_type=node_type, reset_reason=reset_reason, uptime_s=uptime_s,
        free_heap=free_heap, min_free_heap=min_free, loop_max_ms=loop_max_ms,
        tx_fail=tx_fail, rssi=rssi, flags=flags, node_u32=node_u32, **tail)


# The ATT errors a camera can answer a write with (Bluetooth Core, Vol 3 Part F,
# 3.4.1.1), in the words the log should use.
_ATT_ERRORS = {
    0x01: "invalid handle", 0x02: "read not permitted", 0x03: "write not permitted",
    0x04: "invalid PDU", 0x05: "insufficient authentication",
    0x06: "request not supported", 0x07: "invalid offset",
    0x08: "insufficient authorization", 0x09: "prepare queue full",
    0x0A: "attribute not found", 0x0B: "attribute not long",
    0x0C: "encryption key too short", 0x0D: "invalid attribute value length",
    0x0E: "unlikely error", 0x0F: "insufficient encryption",
    0x10: "unsupported group type", 0x11: "insufficient resources",
}


def describe_cam_fail(code: int) -> str:
    """Why a camera command failed, from the health report's CAM_FAIL_* code."""
    if code == CAM_FAIL_QUEUE_FULL:
        return "too many different settings already waiting, so it was dropped"
    if code == CAM_FAIL_NO_ANSWER:
        return "no answer at all, not even Bluetooth's own timeout"
    if code == CAM_FAIL_NOT_CONNECTED:
        return "the camera link dropped before it was sent or answered"
    if code == CAM_FAIL_TIMEOUT:
        return "the camera did not answer within 30 s"
    if CAM_FAIL_ATT_BASE <= code < CAM_FAIL_ATT_BASE + 0x100:
        att = code - CAM_FAIL_ATT_BASE
        return "the camera refused it: %s (ATT 0x%02X)" % (
            _ATT_ERRORS.get(att, "application error" if att >= 0x80 else "error"), att)
    return "Bluetooth would not send it (NimBLE %d)" % code


@dataclass
class PositionPayload:
    """Decoded CMD_POSITION (17-byte payload) — live positions, physical units."""
    pan_deg:     float
    tilt_deg:    float
    slider_mm:   float   # 0.0 when the mount has no slider
    zoom_steps:  int     # raw steps; meaningless for LANC zoom
    moving_mask: int     # bit per axis (0=pan 1=tilt 2=slider 3=zoom)

    def axis_moving(self, axis: "Axis") -> bool:
        return bool(self.moving_mask & (1 << int(axis)))

    @property
    def any_moving(self) -> bool:
        return self.moving_mask != 0


def decode_position(payload: bytes) -> PositionPayload:
    """Decode CMD_POSITION (17-byte payload)."""
    if len(payload) < 17:
        raise ParseError(f"POSITION payload too short: {len(payload)}")
    pan, tilt, slider, zoom, mask = struct.unpack(">fffiB", payload[:17])
    return PositionPayload(pan_deg=pan, tilt_deg=tilt, slider_mm=slider,
                           zoom_steps=zoom, moving_mask=mask)


def pkt_get_position(mount_id: int) -> bytes:
    """Request an immediate CMD_POSITION reply from a mount."""
    return build_packet(mount_id, Cmd.GET_POSITION)


def decode_ack(payload: bytes) -> AckPayload:
    seq, = struct.unpack(">H", payload[:2])
    return AckPayload(acked_seq=seq)


def decode_nack(payload: bytes) -> NackPayload:
    seq, error_raw = struct.unpack(">HB", payload[:3])
    return NackPayload(nacked_seq=seq, error=NackError(error_raw))


def decode_pong(payload: bytes) -> int:
    ts, = struct.unpack(">I", payload[:4])
    return ts


# ---------------------------------------------------------------------------
# Convenience packet constructors
# ---------------------------------------------------------------------------

def pkt_jog(mount_id: int, pan_vel: int, tilt_vel: int,
            slider_vel: int, zoom_vel: int,
            pt_preset: int = 2, sz_preset: int = 2,
            axis_mask: int = 0x0F) -> bytes:
    """Sends a relative velocity command (joystick movement)."""
    return build_packet(mount_id, Cmd.JOG,
                        encode_jog(pan_vel, tilt_vel, slider_vel, zoom_vel,
                                   pt_preset, sz_preset, axis_mask))

def pkt_goto(mount_id: int, pan: int, tilt: int, slider: int, zoom: int,
             speed_preset: int) -> bytes:
    return build_packet(mount_id, Cmd.GOTO,
                        encode_goto(pan, tilt, slider, zoom, speed_preset))


def pkt_move_rel(mount_id: int, d_pan: int, d_tilt: int, d_slider: int, d_zoom: int,
                 speed_preset: int = 2) -> bytes:
    return build_packet(mount_id, Cmd.MOVE_REL,
                        encode_move_rel(d_pan, d_tilt, d_slider, d_zoom, speed_preset))

def pkt_save_pos(mount_id: int, slot: int) -> bytes:
    return build_packet(mount_id, Cmd.SAVE_POS, encode_save_pos(slot))

def pkt_set_speed_preset(mount_id: int, axis_group: AxisGroup, preset: int,
                          max_speed: int, accel: int) -> bytes:
    return build_packet(mount_id, Cmd.SET_SPEED_PRESET,
                        encode_set_speed_preset(axis_group, preset, max_speed, accel))

def pkt_set_limits(mount_id: int, axis: Axis, min_steps: int, max_steps: int) -> bytes:
    return build_packet(mount_id, Cmd.SET_LIMITS, encode_set_limits(axis, min_steps, max_steps))

def pkt_find_limits(mount_id: int, axis: Axis, stall_threshold: int,
                    find_speed: Optional[int] = None) -> bytes:
    return build_packet(mount_id, Cmd.FIND_LIMITS,
                        encode_find_settings(axis, stall_threshold, find_speed))

def pkt_find_home(mount_id: int, axis: Axis, stall_threshold: Optional[int] = None,
                  find_speed: Optional[int] = None) -> bytes:
    return build_packet(mount_id, Cmd.FIND_HOME,
                        encode_find_settings(axis, stall_threshold, find_speed))

def pkt_set_stall_threshold(mount_id: int, axis: Axis, threshold: int,
                            find_speed: Optional[int] = None) -> bytes:
    return build_packet(mount_id, Cmd.SET_STALL_THRESHOLD,
                        encode_find_settings(axis, threshold, find_speed))

def pkt_set_orientation(mount_id: int, pan_invert: bool, slider_invert: bool,
                        has_slider: bool = True,
                        zoom_invert: bool = False,
                        lanc_zoom: bool = False,
                        tilt_invert: bool = False,
                        look_at_mode: bool = False,
                        slider_tilt_deg: float = 0.0,
                        slider_end_margin_mm: int | None = None) -> bytes:
    return build_packet(mount_id, Cmd.SET_ORIENTATION,
                        encode_set_orientation(pan_invert, slider_invert,
                                               has_slider, zoom_invert, lanc_zoom,
                                               tilt_invert, look_at_mode,
                                               slider_tilt_deg,
                                               slider_end_margin_mm))

def pkt_e_stop(mount_id: int = MOUNT_BROADCAST) -> bytes:
    return build_packet(mount_id, Cmd.E_STOP)

def pkt_get_status(mount_id: int) -> bytes:
    return build_packet(mount_id, Cmd.GET_STATUS)

def pkt_ping(mount_id: int = MOUNT_BROADCAST) -> bytes:
    import time
    return build_packet(mount_id, Cmd.PING, encode_ping(int(time.monotonic() * 1000)))


def encode_store_pos(slot: int) -> bytes:
    return struct.pack(">B", slot & 0xFF)


def encode_clear_pos(slot: int) -> bytes:
    return struct.pack(">B", slot & 0xFF)


def encode_set_active_preset(axis_group: AxisGroup, preset: int) -> bytes:
    return struct.pack(">BB", int(axis_group), max(1, min(4, preset)))


def encode_save_speeds(pt_presets: list[tuple[int, int]],
                       sl_presets: list[tuple[int, int]],
                       zm_preset:  tuple[int, int]) -> bytes:
    """
    Build 72-byte CMD_SAVE_SPEEDS payload.

    pt_presets: list of 4 (max_speed, accel) tuples for presets 1-4
    sl_presets: list of 4 (max_speed, accel) tuples for presets 1-4
    zm_preset:  single (max_speed, accel) tuple
    """
    out = b""
    for spd, acc in pt_presets[:4]:
        out += struct.pack(">II", spd, acc)
    for spd, acc in sl_presets[:4]:
        out += struct.pack(">II", spd, acc)
    spd, acc = zm_preset
    out += struct.pack(">II", spd, acc)
    return out


def encode_goto_slot(slot: int, pt_preset: int = 2, sl_preset: int = 2,
                     axis_mask: int = 0x0F) -> bytes:
    """axis_mask 0x0F = all axes (default).  0x04 = slider only (CV-tracking mode).
    pt_preset and sl_preset are sent separately so each axis group respects its
    own active speed — e.g. slider on speed 2 won't be driven at pan/tilt speed 4."""
    base = struct.pack(">BBB", slot & 0xFF,
                       max(1, min(4, pt_preset)),
                       max(1, min(4, sl_preset)))
    if axis_mask != 0x0F:
        return base + struct.pack("B", axis_mask & 0xFF)
    return base


def pkt_goto_slot(mount_id: int, slot: int, pt_preset: int = 2, sl_preset: int = 2,
                  axis_mask: int = 0x0F) -> bytes:
    return build_packet(mount_id, Cmd.GOTO_SLOT,
                        encode_goto_slot(slot, pt_preset, sl_preset, axis_mask))


def pkt_get_state(mount_id: int) -> bytes:
    return build_packet(mount_id, Cmd.GET_STATE)

def pkt_store_pos(mount_id: int, slot: int) -> bytes:
    return build_packet(mount_id, Cmd.STORE_POS, encode_store_pos(slot))

def pkt_clear_pos(mount_id: int, slot: int) -> bytes:
    return build_packet(mount_id, Cmd.CLEAR_POS, encode_clear_pos(slot))

def pkt_set_active_preset(mount_id: int, axis_group: AxisGroup, preset: int) -> bytes:
    return build_packet(mount_id, Cmd.SET_ACTIVE_PRESET,
                        encode_set_active_preset(axis_group, preset))

def pkt_get_config(mount_id: int) -> bytes:
    """Request configuration (speed presets + orientation) from a mount."""
    return build_packet(mount_id, Cmd.GET_CONFIG)


# ── Blackmagic camera control, relayed by the mount over BLE ────────────────
# Commands are built HERE, not on the mount.  The mount writes whatever arrives
# straight to the camera's control characteristic without parsing it, so adding
# a camera function is a change to this file alone — no firmware, nothing to
# keep in sync across three codebases.
#
# Wire format is Blackmagic's own, from the camera manual's developer section:
#
#   [0] destination   255 = broadcast, i.e. the camera on that mount
#   [1] length        bytes of command data after this 4-byte header
#   [2] command id    0 = change configuration
#   [3] reserved
#   [4] category      0 = lens
#   [5] parameter
#   [6] data type
#   [7] operation     0 = assign
#   [8+] data, padded to a 4-byte boundary
def bmd_command(category: int, parameter: int, data_type: int = 0,
                operation: int = 0, data: bytes = b"") -> bytes:
    """Frame one Blackmagic command.

    The length byte is the body length BEFORE padding.  It used to be measured
    after, which declared the padding as real data — a fixed16 iris says six
    bytes of body, and we were telling the camera eight.

    Two things say unpadded is right.  The camera's own notifications are not
    padded at all: a transport report is 13 bytes carrying a length of 9, so
    the byte is plainly the real body length.  And jeppo7745's Magic Button 4k
    remote, which drives this camera successfully over the same BLE
    characteristic, sends 6 for a two-byte fixed16 focus or aperture and 9 for
    a five-byte transport — unpadded in both cases, in a buffer that is padded.

    The padding stays: the reference pads its buffers too, and this camera has
    been accepting our over-declared lengths on iris and focus all along, so
    the trailing bytes are evidently ignored either way.  Declaring the honest
    length simply stops relying on that.
    """
    body = bytes([category, parameter, data_type, operation]) + data
    declared = len(body)                 # before padding — see above
    while len(body) % 4:
        body += b"\x00"
    return bytes([0xFF, declared, 0x00, 0x00]) + body


def pkt_cam_autofocus(mount_id: int) -> bytes:
    """Instantaneous autofocus — lens category, parameter 1.

    Byte-for-byte what schoolpost/BlueMagic32 sends and is known to work on a
    Pocket Cinema Camera 4K:  FF 04 00 00 00 01 01 00 00 00 00 00
    """
    cmd = bmd_command(category=0, parameter=1, data_type=1) + b"\x00\x00\x00\x00"
    return build_packet(mount_id, Cmd.CAM_CONTROL, cmd)


# ISO steps the camera actually has.  Stepping through its own values rather
# than adding a fixed amount means every press lands on a setting the camera
# will accept, and the number that comes back matches the one that was asked
# for — which is how you can tell a command was applied at all.
#
# Here rather than in a dialog because both camera dialogs offer this control
# and neither can import the other: the everyday one opens the advanced one.
# 1250 and 1600 are both here because this camera has reported both, at
# 18:20 and 19:29 on 2026-08-15: its series is finer than whole stops, and a
# stop missing from the list is one the operator cannot reach.
ISO_STEPS = [100, 200, 400, 800, 1250, 1600, 3200, 6400, 12800, 25600]


def pkt_cam_iso(mount_id: int, iso: int) -> bytes:
    """Sensor ISO — video category, parameter 14, int32.

    Blackmagic calls this ISO and the camera displays it as ISO; the operator
    calls it gain.  The wire value is the ISO number itself (400, 1250, ...).

    This is the parameter to drive for gain, NOT category 1 parameter 13 (gain
    in dB).  The camera reports 14 unprompted and never reports 13, so 14 is
    the only one of the two that can be read back and confirmed.
    """
    data = int(iso).to_bytes(4, "little", signed=True)
    return build_packet(mount_id, Cmd.CAM_CONTROL,
                        bmd_command(category=1, parameter=14, data_type=3, data=data))


def pkt_cam_white_balance(mount_id: int, kelvin: int, tint: int = 0) -> bytes:
    """Manual white balance — video category, parameter 2, two int16s.

    Tint travels with the temperature in the same command, so it has to be sent
    even when only the temperature is changing; passing the camera's last
    reported tint keeps it where the operator left it.
    """
    data = (int(kelvin).to_bytes(2, "little", signed=True)
            + int(tint).to_bytes(2, "little", signed=True))
    return build_packet(mount_id, Cmd.CAM_CONTROL,
                        bmd_command(category=1, parameter=2, data_type=2, data=data))


# ── The rest of the Blackmagic control surface ─────────────────────────────
# Everything the ATEM Software Control colour-correction panel exposes, plus the
# lens and video controls beside it.  The mount relays CMD_CAM_CONTROL verbatim
# and never inspects it, so adding a parameter is a change to this file alone —
# no firmware, no protocol version, nothing to flash.
#
# Written from the published Blackmagic Camera Control protocol.  It has NO
# acknowledgement of any kind: the camera never reports whether it acted, so a
# wrong parameter number fails silently and looks exactly like a camera that is
# switched off.  Every value below is therefore also decoded on the way back in
# decode_cam_status(), because the camera's own report is the only confirmation
# available — if a control moves and nothing comes back, that is the evidence
# the parameter is wrong.
#
# Data types (BMD): 0 void  1 int8  2 int16  3 int32  4 int64  5 string
#                   128 signed 5.11 fixed point
BMD_TYPE_VOID, BMD_TYPE_I8, BMD_TYPE_I16, BMD_TYPE_I32 = 0, 1, 2, 3
BMD_TYPE_FIXED16 = 128

BMD_CAT_LENS, BMD_CAT_VIDEO, BMD_CAT_CC = 0, 1, 8


def _fixed16(v: float) -> bytes:
    """Signed 5.11 fixed point, as the protocol calls it: value * 2048.

    Clamped rather than wrapped.  A slider dragged past a parameter's documented
    range would otherwise arrive as a large negative number and the camera would
    do something startling with no way to see why.
    """
    n = max(-32768, min(32767, int(round(float(v) * 2048))))
    return n.to_bytes(2, "little", signed=True)


def _un_fixed16(b: bytes) -> float:
    return int.from_bytes(b, "little", signed=True) / 2048.0


def pkt_cam_raw(mount_id: int, category: int, parameter: int,
                data_type: int, data: bytes = b"") -> bytes:
    """Any parameter, for controls not worth a named helper."""
    return build_packet(mount_id, Cmd.CAM_CONTROL,
                        bmd_command(category=category, parameter=parameter,
                                    data_type=data_type, data=data))


# ---- Colour correction (category 8) ---------------------------------------
# Each wheel is four 5.11 values in R, G, B, Y order — the same order the ATEM
# panel shows them left to right with the master (Y) first in its own column.
def _cc_quad(mount_id: int, parameter: int,
             r: float, g: float, b: float, y: float) -> bytes:
    return pkt_cam_raw(mount_id, BMD_CAT_CC, parameter, BMD_TYPE_FIXED16,
                       _fixed16(r) + _fixed16(g) + _fixed16(b) + _fixed16(y))


def pkt_cam_lift(mount_id, r, g, b, y):   return _cc_quad(mount_id, 0, r, g, b, y)
def pkt_cam_gamma(mount_id, r, g, b, y):  return _cc_quad(mount_id, 1, r, g, b, y)
def pkt_cam_gain(mount_id, r, g, b, y):   return _cc_quad(mount_id, 2, r, g, b, y)
def pkt_cam_offset(mount_id, r, g, b, y): return _cc_quad(mount_id, 3, r, g, b, y)


def pkt_cam_contrast(mount_id: int, pivot: float, adjust: float) -> bytes:
    """Pivot and adjustment travel together, as with white balance and tint."""
    return pkt_cam_raw(mount_id, BMD_CAT_CC, 4, BMD_TYPE_FIXED16,
                       _fixed16(pivot) + _fixed16(adjust))


def pkt_cam_luma_mix(mount_id: int, mix: float) -> bytes:
    return pkt_cam_raw(mount_id, BMD_CAT_CC, 5, BMD_TYPE_FIXED16, _fixed16(mix))


def pkt_cam_hue_sat(mount_id: int, hue: float, sat: float) -> bytes:
    return pkt_cam_raw(mount_id, BMD_CAT_CC, 6, BMD_TYPE_FIXED16,
                       _fixed16(hue) + _fixed16(sat))


def pkt_cam_cc_reset(mount_id: int) -> bytes:
    """The circular arrow beside each wheel on the ATEM panel."""
    return pkt_cam_raw(mount_id, BMD_CAT_CC, 7, BMD_TYPE_VOID)


# ---- Lens (category 0) ----------------------------------------------------
def pkt_cam_focus(mount_id: int, pos: float) -> bytes:
    """0.0 = nearest, 1.0 = infinity."""
    return pkt_cam_raw(mount_id, BMD_CAT_LENS, 0, BMD_TYPE_FIXED16, _fixed16(pos))


def pkt_cam_iris(mount_id: int, norm: float) -> bytes:
    """Normalised aperture, 0.0 = closed .. 1.0 = open — the ATEM iris slider."""
    return pkt_cam_raw(mount_id, BMD_CAT_LENS, 3, BMD_TYPE_FIXED16, _fixed16(norm))


def pkt_cam_auto_iris(mount_id: int) -> bytes:
    return pkt_cam_raw(mount_id, BMD_CAT_LENS, 5, BMD_TYPE_VOID)


def pkt_cam_zoom_norm(mount_id: int, norm: float) -> bytes:
    """Absolute zoom, 0.0 = wide .. 1.0 = tele."""
    return pkt_cam_raw(mount_id, BMD_CAT_LENS, 8, BMD_TYPE_FIXED16, _fixed16(norm))


def pkt_cam_zoom_speed(mount_id: int, speed: float) -> bytes:
    """Continuous zoom, -1.0 = wide .. +1.0 = tele, 0 = stop."""
    return pkt_cam_raw(mount_id, BMD_CAT_LENS, 9, BMD_TYPE_FIXED16, _fixed16(speed))


# ---- Video (category 1) ---------------------------------------------------
# DELIBERATELY UNUSED by the app: gain in dB and ISO are two scales for one
# sensor amplification, and only ISO is ever reported back, so a gain control
# was a second way of setting the same thing that could never be confirmed.
# Kept because it is real protocol surface, and decode_cam_status still reads
# parameter 13 in case a camera ever does volunteer it.  Wiring it back to a
# control would recreate two controls for one setting — see ISO_STEPS above.
def pkt_cam_gain_db(mount_id: int, db: int) -> bytes:
    """Gain in dB — what the ATEM panel labels GAIN (+12db in the reference)."""
    return pkt_cam_raw(mount_id, BMD_CAT_VIDEO, 13, BMD_TYPE_I8,
                       int(db).to_bytes(1, "little", signed=True))


def pkt_cam_shutter_speed(mount_id: int, denominator: int) -> bytes:
    """Shutter as 1/denominator — 50 for the 1/50 in the reference."""
    return pkt_cam_raw(mount_id, BMD_CAT_VIDEO, 12, BMD_TYPE_I32,
                       int(denominator).to_bytes(4, "little", signed=True))


def pkt_cam_shutter_angle(mount_id: int, degrees: float) -> bytes:
    """Shutter angle, sent x100 as the protocol specifies."""
    return pkt_cam_raw(mount_id, BMD_CAT_VIDEO, 11, BMD_TYPE_I32,
                       int(round(degrees * 100)).to_bytes(4, "little", signed=True))


def pkt_cam_nd(mount_id: int, stop: float) -> bytes:
    """ND filter, in stops — the ATEM panel's FILTER."""
    return pkt_cam_raw(mount_id, BMD_CAT_VIDEO, 16, BMD_TYPE_FIXED16, _fixed16(stop))


def pkt_cam_auto_wb(mount_id: int) -> bytes:
    return pkt_cam_raw(mount_id, BMD_CAT_VIDEO, 3, BMD_TYPE_VOID)


def pkt_cam_restore_auto_wb(mount_id: int) -> bytes:
    return pkt_cam_raw(mount_id, BMD_CAT_VIDEO, 4, BMD_TYPE_VOID)


# Media is category 10, not 9 — see pkt_cam_transport() for how that was
# established.  Category 9 is a separate group this camera also reports; its
# battery parameter decodes sensibly and is kept, but nothing else in 9 has
# been verified and the names that were guessed there have been withdrawn.
BMD_CAT_MEDIA = 10
BMD_CAT_TALLY = 5


def pkt_cam_tally(mount_id: int, brightness: float) -> bytes:
    """Tally lamp brightness, both lamps — tally category, parameter 0.

    0.0 is off and 1.0 is full.  This protocol carries BRIGHTNESS, not a
    red/green program/preview state: on a Blackmagic camera that state comes
    over SDI, and nothing on this rig's Bluetooth link can set it.  So this
    turns the lamp up and down, which is what an OSC cue can usefully drive.

    Unconfirmed against this camera: it has never REPORTED category 5, so
    the parameter numbers here come from the published spec and nothing
    else.  Watch comms.log after sending one — a camera that accepts it
    generally reports it back, and silence means the number is wrong.
    """
    return pkt_cam_raw(mount_id, BMD_CAT_TALLY, 0, BMD_TYPE_FIXED16,
                       _fixed16(max(0.0, min(1.0, brightness))))


def pkt_cam_tally_front(mount_id: int, brightness: float) -> bytes:
    """Front lamp only — the one facing the talent."""
    return pkt_cam_raw(mount_id, BMD_CAT_TALLY, 1, BMD_TYPE_FIXED16,
                       _fixed16(max(0.0, min(1.0, brightness))))


def pkt_cam_tally_rear(mount_id: int, brightness: float) -> bytes:
    """Rear lamp only — the one facing the operator."""
    return pkt_cam_raw(mount_id, BMD_CAT_TALLY, 2, BMD_TYPE_FIXED16,
                       _fixed16(max(0.0, min(1.0, brightness))))


def pkt_cam_transport(mount_id: int, mode: int) -> bytes:
    """Start or stop recording — MEDIA CATEGORY 10, parameter 1, int8.

    Category 10, not 9.  This was 9 and it silently did nothing: the camera
    accepted the packet and had no reason to act, because 9/1 is not the
    transport.  Two independent sources agree on 10:

      The rig, 2026-08-17.  Recording was started and stopped by hand at the
      camera while the log ran.  Category 10 parameter 1 went 0 -> 2 at
      13:42:53 and 2 -> 0 at 13:43:00, seven seconds apart, exactly the take
      that was performed.  Category 9 parameter 1 — what this file used to
      call TRANSPORT — never left 0 through the whole of it.

      jeppo7745's "Magic Button 4k" BMPCC4k remote, which drives the same
      camera over the same BLE characteristic and is known to work:
          uint8_t record[] = {255, 9, 0, 0, 10, 1, 1, 0, 0, ...};  // [8] 0=off 2=on
      and reads the camera's notification back with the same test,
          pData[4] == 10 && pData[5] == 1  ->  pData[8] is the mode.

    FIVE data bytes, from that project's length byte of 9 (four header bytes
    plus five of data), with the trailing four left at zero.  The camera
    REPORTS more than it needs to be told — its own notification carries
    `2, 0, 64, 0, ...`, and that 64 appears in our log too — but the working
    implementation sends zeros there and this now matches it byte for byte.

    mode: 0 preview, 1 play, 2 record.
    """
    return pkt_cam_raw(mount_id, BMD_CAT_MEDIA, 1, BMD_TYPE_I8,
                       bytes([mode & 0xFF, 0, 0, 0, 0]))


# ── Decoding what the camera reports ────────────────────────────────────────
# CMD_CAM_STATUS carries a Blackmagic status message verbatim, in the same
# framing as a command:
#
#   [4] category  [5] parameter  [6] type  [7] operation  [8+] data
#
# Returns {"iso": n} / {"white_balance": k, "tint": t} / {} for anything not
# understood — an unknown parameter is normal traffic, not an error, because
# the camera reports everything it feels like reporting.
# Blackmagic's own data-type codes, from byte 6 of every report.  Decoding by
# the type the CAMERA declares beats guessing per parameter: a parameter whose
# meaning we have wrong still yields correct numbers, and the log can show
# something useful for every report instead of "not decoded".
_CAM_WIDTH = {1: 1, 2: 2, 3: 4, 4: 8, 128: 2}
_CAM_TYPE_NAME = {0: "void", 1: "int8", 2: "int16", 3: "int32",
                  4: "int64", 5: "string", 128: "fixed16"}

# What each (category, parameter) is, per the published spec.  Naming is
# separate from decoding on purpose: a wrong name here mislabels a line, it does
# not corrupt the numbers beside it.
_CAM_PARAM_NAMES = {
    (0, 0): "focus",            (0, 1): "autofocus",     (0, 2): "aperture (AV)",
    (0, 3): "iris",             (0, 5): "auto aperture", (0, 7): "zoom (mm)",
    (0, 8): "zoom",             (0, 9): "zoom speed",
    (1, 2): "white balance",    (1, 7): "dynamic range", (1, 8): "sharpening",
    (1, 9): "recording format", (1, 10): "auto exposure", (1, 11): "shutter angle",
    (1, 12): "shutter speed",   (1, 13): "gain (dB)",    (1, 14): "ISO",
    (1, 15): "display LUT",     (1, 16): "ND filter",
    (3, 0): "overlay enables",  (3, 3): "overlays",
    (5, 0): "tally brightness", (5, 1): "tally front", (5, 2): "tally rear",
    (4, 7): "display setting",
    (8, 0): "lift", (8, 1): "gamma", (8, 2): "gain", (8, 3): "offset",
    (8, 4): "contrast", (8, 5): "luma mix", (8, 6): "hue/saturation",
    # Corrected against what this camera actually sends, not the spec reading
    # that produced them.  9/0 was called "codec" and carries 11669, 98, 3 —
    # millivolts, percent, flags: it is the BATTERY.  Everything from 12/9 on
    # was shifted by one: 12/9 holds "OLYMPUS M.12-40mm F2.8" and 12/10 holds
    # "f12.5", so they are the lens type and the lens iris, not iris and focal
    # length.  Where the data does not settle what a parameter is, it gets no
    # name at all — describe_cam_param prints "?" and the values, which is more
    # use than a confident wrong label.
    # Category 9: only the battery is confirmed — it decodes as a plausible
    # voltage and percentage and tracks use.  (9,1) was called TRANSPORT and was
    # not: the camera sat at 0 there through a recording proven on (10,1).  The
    # rest of 9 stays unnamed rather than confidently mislabelled.
    (9, 0): "battery",
    (10, 0): "codec",           (10, 1): "TRANSPORT",
    (12, 0): "reel",            (12, 1): "scene tag",    (12, 2): "take",
    (12, 3): "good take",       (12, 5): "operator",
    (12, 6): "director",        (12, 7): "project",
    (12, 9): "lens type",       (12, 10): "lens iris",
    (12, 11): "lens focal length", (12, 12): "lens distance",
    (12, 15): "slate",
}

# Parameters that are MEASUREMENTS rather than settings: worth recording once
# so the value is on file, never worth a line each time they move.  "battery"
# is the voltage of whatever the camera is running on, and on this rig that is
# the mount's 12 V: it dithers 11.82-11.86V report after report.  What it does
# over time is worth having, and comms/cam_power.py keeps that.
CAM_MEASUREMENTS = {(9, 0)}

# Transport mode, byte 0 of category 9 parameter 1.
TRANSPORT_PREVIEW, TRANSPORT_PLAY, TRANSPORT_RECORD = 0, 1, 2
_TRANSPORT_NAMES = {0: "preview", 1: "play", 2: "RECORDING"}


def _cam_values(dtype: int, data: bytes):
    """Every value in the payload, by the camera's declared type.

    Returns None when the type code is one we do not know, which is itself
    worth seeing rather than hiding.
    """
    if dtype == 0:
        return []
    if dtype == 5:
        return [data.split(b"\x00")[0].decode("utf-8", "replace")]
    width = _CAM_WIDTH.get(dtype)
    if width is None:
        return None
    out = []
    for i in range(0, len(data) - width + 1, width):
        chunk = data[i:i + width]
        out.append(_un_fixed16(chunk) if dtype == BMD_TYPE_FIXED16
                   else int.from_bytes(chunk, "little", signed=True))
    return out


def describe_cam_param(payload: bytes) -> str:
    """One readable line for ANY camera report, understood or not.

    The log used to print "not decoded" for 37 of the 41 parameters this camera
    sends, which is the same as not logging them: a record tally and the frame
    rate were both sitting in that silence.  Decoding by declared type means the
    worst case is now an unnamed parameter with correct values beside it.
    """
    if len(payload) < 8:
        return "runt packet"
    category, parameter, dtype = payload[4], payload[5], payload[6]
    vals = _cam_values(dtype, payload[8:])
    name = _CAM_PARAM_NAMES.get((category, parameter), "?")
    tname = _CAM_TYPE_NAME.get(dtype, f"type {dtype}")
    if vals is None:
        return f"{name} [{tname}] raw {payload[8:].hex()}"
    if category == BMD_CAT_MEDIA and parameter == 1 and vals:
        return f"{name} = {_TRANSPORT_NAMES.get(vals[0], vals[0])} {vals[1:]}"
    if category == 9 and parameter == 0 and len(vals) >= 2:
        return f"{name} = {vals[0] / 1000.0:.2f}V  {vals[1]}%  {vals[2:]}"
    if category == 1 and parameter == 9 and len(vals) >= 4:
        return (f"{name} = {vals[2]}x{vals[3]} @ {vals[0]}fps "
                f"(sensor {vals[1]}fps) flags {vals[4:]}")
    shown = ", ".join(f"{v}" for v in vals) if vals else "(no data)"
    return f"{name} [{tname}] = {shown}"


# Recording format (category 1, parameter 9), the fifth of its int16: flags.
BMD_FORMAT_WINDOWED = 0x10


def lens_text_mm(text: str) -> Optional[float]:
    """"171mm", "1.2m", "Inf", as a number of mm, or None.  Whose millimetres they are
    is another matter: see comms/focus_follow.py."""
    text = text.strip().lower()
    if text.startswith("inf"):
        return math.inf
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(mm|cm|m)", text)
    return (float(m[1]) * {"mm": 1, "cm": 10, "m": 1000}[m[2]] or None) if m else None


def decode_cam_status(payload: bytes) -> dict:
    if len(payload) < 8:
        return {}
    category, parameter = payload[4], payload[5]
    data = payload[8:]

    # ---- the lens, in the camera's own words (strings, for the clip's metadata) ----
    if category == 12 and parameter in (9, 11, 12):
        text = data.split(b"\x00")[0].decode("utf-8", "replace").strip()
        if parameter == 9:
            return {"lens": text} if text else {}
        mm = lens_text_mm(text)
        return {} if mm is None else {"focal_mm" if parameter == 11 else "lens_distance": mm}

    # ---- the ones worth acting on, beyond what the advanced panel drives ----
    if category == BMD_CAT_MEDIA and parameter == 1 and len(data) >= 1:
        mode = data[0]
        return {"transport": mode, "recording": mode == TRANSPORT_RECORD}
    if category == 1 and parameter == 9 and len(data) >= 8:
        v = [int.from_bytes(data[i:i + 2], "little", signed=True)
             for i in range(0, min(len(data), 10), 2)]
        out = {"rec_format": (v[2], v[3], v[0])}       # width, height, fps
        if len(v) >= 5:
            # A crop of the sensor, as many of its pixels as the picture has:
            # 1080 windowed shows half of what UHD does through the same lens.
            out["windowed"] = bool(v[4] & BMD_FORMAT_WINDOWED)
        return out
    if category == 0 and parameter == 2 and len(data) >= 2:
        # Blackmagic sends an APEX aperture value; f-number is sqrt(2^AV).
        av = _un_fixed16(data[0:2])
        return {"aperture_av": av, "f_stop": round(math.sqrt(2.0 ** av), 1)}
    # Metadata parameter 10 carries the f-number as plain text — "f2.9", "f13.5"
    # — and arrives about 2.16s sooner than the APEX aperture above.  It is
    # DELIBERATELY NOT used as a source for f_stop.  That 2.16s is not the
    # camera answering sooner, it is the camera answering while the lens is
    # still moving: on 2026-08-15 a single move reported f14.5 at 22:55:54 and
    # f9.6 two seconds later, and the APEX value at 22:55:56.946 agreed with the
    # second.  Feeding both into one display therefore showed the aperture
    # change twice, once to a value the lens was merely passing through.
    #
    # The APEX report is late BECAUSE it is measured after the lens has settled,
    # which is what makes it the right one to show.  The text is still decoded
    # for the log, where watching the lens travel is informative rather than
    # distracting.
    if category == 0 and parameter == 7 and len(data) >= 2:
        return {"zoom_mm": int.from_bytes(data[0:2], "little", signed=True)}
    if category == 1 and parameter == 7 and len(data) >= 1:
        return {"dynamic_range": data[0]}
    if category == 1 and parameter == 14 and len(data) >= 2:      # ISO
        return {"iso": int.from_bytes(data[:4].ljust(4, b"\x00"), "little", signed=True)}
    if category == 1 and parameter == 2 and len(data) >= 4:       # white balance
        return {"white_balance": int.from_bytes(data[0:2], "little", signed=True),
                "tint":          int.from_bytes(data[2:4], "little", signed=True)}

    # Everything the advanced panel drives, decoded on the way back.  The
    # protocol acknowledges nothing, so the camera's own report is the only
    # confirmation a command landed — and the only way a wrong parameter number
    # is distinguishable from a camera that is switched off.
    if category == 1:
        if parameter == 13 and len(data) >= 1:
            return {"gain_db": int.from_bytes(data[:1], "little", signed=True)}
        if parameter == 12 and len(data) >= 4:
            return {"shutter_speed": int.from_bytes(data[:4], "little", signed=True)}
        if parameter == 11 and len(data) >= 4:
            return {"shutter_angle": int.from_bytes(data[:4], "little", signed=True) / 100.0}
        if parameter == 16 and len(data) >= 2:
            return {"nd": _un_fixed16(data[0:2])}
    if category == 0:
        if parameter == 0 and len(data) >= 2:
            return {"focus": _un_fixed16(data[0:2])}
        if parameter == 3 and len(data) >= 2:
            return {"iris": _un_fixed16(data[0:2])}
        if parameter == 8 and len(data) >= 2:
            return {"zoom": _un_fixed16(data[0:2])}
    if category == 8:
        names = {0: "lift", 1: "gamma", 2: "gain_cc", 3: "offset"}
        if parameter in names and len(data) >= 8:
            return {names[parameter]: tuple(_un_fixed16(data[i:i+2])
                                            for i in (0, 2, 4, 6))}
        if parameter == 4 and len(data) >= 4:
            return {"contrast": (_un_fixed16(data[0:2]), _un_fixed16(data[2:4]))}
        if parameter == 5 and len(data) >= 2:
            return {"luma_mix": _un_fixed16(data[0:2])}
        if parameter == 6 and len(data) >= 4:
            return {"hue_sat": (_un_fixed16(data[0:2]), _un_fixed16(data[2:4]))}
    return {}


def pkt_save_speeds(mount_id: int,
                    pt_presets: list[tuple[int, int]],
                    sl_presets: list[tuple[int, int]],
                    zm_preset:  tuple[int, int]) -> bytes:
    return build_packet(mount_id, Cmd.SAVE_SPEEDS,
                        encode_save_speeds(pt_presets, sl_presets, zm_preset))


# ---------------------------------------------------------------------------
# v2 — Payload dataclasses  (decoded Mount → PC packets)
# ---------------------------------------------------------------------------

@dataclass
class SubjectRecord:
    """One entry from CMD_SUBJECT_LIST."""
    subject_id:  int          # 0–7 (position in array)
    valid:       bool
    name:        str          # up to 16 chars
    x_mm:        float = 0.0
    y_mm:        float = 0.0
    z_mm:        float = 0.0


@dataclass
class LookAtStatusPayload:
    """Decoded CMD_LOOK_AT_STATUS (14-byte payload)."""
    slider_pos_mm: float
    pan_deg:       float
    tilt_deg:      float
    subject_id:    int
    flags:         int   # bitmask — FLAG_REF_SET, FLAG_LOOK_AT_ACTIVE

    @property
    def ref_set(self) -> bool:
        return bool(self.flags & MountFlag.REF_SET)

    @property
    def look_at_active(self) -> bool:
        return bool(self.flags & MountFlag.LOOK_AT_ACTIVE)


@dataclass
class RefConfirmedPayload:
    """Decoded CMD_REF_CONFIRMED (8-byte payload)."""
    pan_deg:  float
    tilt_deg: float


# ---------------------------------------------------------------------------
# v2 — Encoders  (PC → Mount)
# ---------------------------------------------------------------------------

def encode_add_subject_start(subject_id: int, name: str) -> bytes:
    """17 bytes: subject_id(1) + name(16, null-padded)."""
    name_bytes = name.encode("utf-8")[:SUBJECT_NAME_LEN]
    name_bytes = name_bytes.ljust(SUBJECT_NAME_LEN, b"\x00")
    return struct.pack(">B", subject_id & 0x07) + name_bytes


def encode_delete_subject(subject_id: int) -> bytes:
    return struct.pack(">B", subject_id & 0x07)


def encode_set_ref(subject_id: int) -> bytes:
    # 0xFF = manual ref (sentinel) — must not be masked to 0x07
    val = 0xFF if subject_id == 0xFF else (subject_id & 0x07)
    return struct.pack(">B", val)


def encode_set_slider_move(slot: int, start_mm: float, end_mm: float,
                           speed_preset: int) -> bytes:
    """10 bytes: slot(1) + start_mm(4f BE) + end_mm(4f BE) + preset(1)."""
    return struct.pack(">BffB",
                       slot & 0x07,
                       start_mm,
                       end_mm,
                       max(1, min(4, speed_preset)))


def encode_switch_subject(subject_id: int) -> bytes:
    return struct.pack(">B", subject_id & 0x07)


# ---------------------------------------------------------------------------
# v2 — Decoders  (Mount → PC)
# ---------------------------------------------------------------------------

def decode_subject_list(payload: bytes) -> list[SubjectRecord]:
    """
    Decode CMD_SUBJECT_LIST (232-byte payload).
    Returns a list of MAX_SUBJECTS SubjectRecord objects.
    """
    if len(payload) < SUBJECT_LIST_PAYLOAD_LEN:
        raise ParseError(f"SUBJECT_LIST payload too short: {len(payload)} bytes, need {SUBJECT_LIST_PAYLOAD_LEN}")
    records = []
    for i in range(MAX_SUBJECTS):
        off = i * SUBJECT_RECORD_LEN
        valid = bool(payload[off])
        name_bytes = payload[off + 1: off + 1 + SUBJECT_NAME_LEN]
        name = name_bytes.rstrip(b"\x00").decode("utf-8", errors="replace")
        x_mm, y_mm, z_mm = struct.unpack(">fff", payload[off + 17: off + 29])
        records.append(SubjectRecord(
            subject_id=i,
            valid=valid,
            name=name,
            x_mm=x_mm,
            y_mm=y_mm,
            z_mm=z_mm,
        ))
    return records


def decode_look_at_status(payload: bytes) -> LookAtStatusPayload:
    """Decode CMD_LOOK_AT_STATUS (14-byte payload)."""
    if len(payload) < 14:
        raise ParseError(f"LOOK_AT_STATUS payload too short: {len(payload)}")
    slider_mm, pan_deg, tilt_deg = struct.unpack(">fff", payload[0:12])
    subject_id = payload[12]
    flags = payload[13]
    return LookAtStatusPayload(
        slider_pos_mm=slider_mm,
        pan_deg=pan_deg,
        tilt_deg=tilt_deg,
        subject_id=subject_id,
        flags=flags,
    )


def decode_ref_confirmed(payload: bytes) -> RefConfirmedPayload:
    """Decode CMD_REF_CONFIRMED (8-byte payload)."""
    if len(payload) < 8:
        raise ParseError(f"REF_CONFIRMED payload too short: {len(payload)}")
    pan_deg, tilt_deg = struct.unpack(">ff", payload[0:8])
    return RefConfirmedPayload(pan_deg=pan_deg, tilt_deg=tilt_deg)


def decode_calib_prompt(payload: bytes) -> CalibPrompt:
    """Which prompt a CMD_CALIB_PROMPT is; see decode_calib_step for the rest."""
    if len(payload) < 1:
        raise ParseError("CALIB_PROMPT payload empty")
    return CalibPrompt(payload[0])


@dataclass
class SubjectMiss:
    """How far a subject's two calibration sightings missed the point solved
    from them, carried by CALIB_SOLVED since 2026-11-18 (shared/protocol.h).
    Degrees, observed minus solved."""
    pan_a:  float
    tilt_a: float
    pan_b:  float
    tilt_b: float
    slot:   int
    flags:  int    # SUBJECT_MISS_*


def decode_subject_miss(payload: bytes) -> Optional[SubjectMiss]:
    """The miss on a SOLVED prompt, or None — any other prompt, or a 1-byte
    SOLVED from firmware before it was sent."""
    if len(payload) < SUBJECT_MISS_PAYLOAD_LEN or payload[0] != CalibPrompt.SOLVED:
        return None
    pa, ta, pb, tb = struct.unpack(">hhhh", payload[1:9])
    return SubjectMiss(pan_a=pa / 100.0, tilt_a=ta / 100.0,
                       pan_b=pb / 100.0, tilt_b=tb / 100.0,
                       slot=payload[9], flags=payload[10])


@dataclass
class SubjectSolved:
    """All a mount worked a subject out from, carried by CALIB_SOLVED since a
    third aim is taken (shared/protocol.h).  Degrees and mm.  A pair is (pan,
    tilt); three of anything are A, B and the third, all 0 without a third."""
    slot:   int
    flags:  int                        # SUBJECT_MISS_*
    miss:   list[tuple[float, float]]  # what each aim is off the solved point
    square: float                      # what the reference adds to every pan...
    level:  float                      # ...and to every tilt
    two:    tuple[float, float]        # how far off the first two alone were at the third
    mm:     list[float]                # where along the rail each was taken
    seen:   list[tuple[float, float]]  # what each read against the reference

    @property
    def three(self) -> bool:
        return bool(self.flags & SUBJECT_MISS_THREE_AIMS)

    @property
    def third_left_out(self) -> bool:
        return bool(self.flags & SUBJECT_MISS_THIRD_UNFIT)


def decode_subject_solved(payload: bytes) -> Optional[SubjectSolved]:
    """The long tail of a SOLVED prompt, or None: any other prompt, or a SOLVED
    from firmware that takes two aims."""
    if len(payload) < SUBJECT_SOLVED_PAYLOAD_LEN or payload[0] != CalibPrompt.SOLVED:
        return None
    def pairs(at: int, n: int) -> list[tuple[float, float]]:
        v = [c / 100.0 for c in struct.unpack_from(f">{2 * n}h", payload, at)]
        return list(zip(v[0::2], v[1::2]))
    (square, level), two = pairs(15, 2)
    return SubjectSolved(slot=payload[9], flags=payload[10],
                         miss=pairs(1, 2) + pairs(11, 1),
                         square=square, level=level, two=two,
                         mm=list(struct.unpack_from(">fff", payload, 23)),
                         seen=pairs(35, 3))


@dataclass
class CalibStep:
    """A CALIB_PROMPT in full: how far the teaching of a subject has come."""
    prompt: CalibPrompt
    third:  bool = False                     # it is about the third aim; firmware
                                             # that takes two has none
    at_end: bool = False                     # which is taken at an end of the rail
    solved: Optional[SubjectSolved] = None   # with SOLVED, from firmware that tells


def decode_calib_step(payload: bytes) -> CalibStep:
    prompt = decode_calib_prompt(payload)
    # SOLVED carries something else behind the prompt.
    third = (prompt != CalibPrompt.SOLVED and len(payload) >= CALIB_PROMPT_PAYLOAD_LEN
             and payload[1] == CALIB_AIM_THIRD)
    return CalibStep(prompt, third, third and payload[2] == CALIB_AT_AN_END,
                     decode_subject_solved(payload))


# ---------------------------------------------------------------------------
# v2 — Convenience packet constructors
# ---------------------------------------------------------------------------

def pkt_add_subject_start(mount_id: int, subject_id: int, name: str) -> bytes:
    """Begin teaching the subject in slot subject_id: the first aim is taken here
    and now, and the slider goes to the far end for the second."""
    return build_packet(mount_id, Cmd.ADD_SUBJECT_START,
                        encode_add_subject_start(subject_id, name))


def pkt_add_subject_set_a(mount_id: int) -> bytes:
    """Record observation A (slider at home, pan/tilt at current position)."""
    return build_packet(mount_id, Cmd.ADD_SUBJECT_SET_A)


def pkt_add_subject_set_b(mount_id: int) -> bytes:
    """Take the aim the mount is waiting for: the second at the far end, then the
    third."""
    return build_packet(mount_id, Cmd.ADD_SUBJECT_SET_B)


def pkt_add_subject_abort(mount_id: int) -> bytes:
    """Give up teaching a subject.  Once the second aim is taken it is stored, and
    this only does without the third."""
    return build_packet(mount_id, Cmd.ADD_SUBJECT_ABORT)


def pkt_delete_subject(mount_id: int, subject_id: int) -> bytes:
    return build_packet(mount_id, Cmd.DELETE_SUBJECT,
                        encode_delete_subject(subject_id))


def pkt_set_ref(mount_id: int, subject_id: int) -> bytes:
    """Set pan/tilt session reference by aiming at a known subject."""
    return build_packet(mount_id, Cmd.SET_REF, encode_set_ref(subject_id))


def pkt_set_slider_move(mount_id: int, slot: int, start_mm: float,
                         end_mm: float, speed_preset: int) -> bytes:
    return build_packet(mount_id, Cmd.SET_SLIDER_MOVE,
                        encode_set_slider_move(slot, start_mm, end_mm, speed_preset))


def pkt_start_look_at_move(mount_id: int, subject_id: int,
                            direction: int, speed_preset: int = 2,
                            repeat: bool = False) -> bytes:
    """4 bytes: subject_id(1) + direction(1) + speed_preset(1) + repeat(1).

    direction: 0 = go to min/left limit, 1 = go to max/right limit.
    speed_preset: 1-4.
    repeat: the MOUNT ping-pongs the slider itself, flipping direction when a
    leg ends.  Without it the app had to watch look-at telemetry, notice the
    leg finish and send the next one back — a round trip for a decision the
    mount had already made, which stalled the run for good if either half was
    lost.  The mount stops repeating on E-STOP, on any operator jog or move,
    and after RUN_DEADMAN_MS with no contact."""
    payload = bytes([subject_id & 0x07, direction & 0x01,
                     max(1, min(4, speed_preset)), 1 if repeat else 0])
    return build_packet(mount_id, Cmd.START_LOOK_AT_MOVE, payload)


def pkt_start_slide(mount_id: int, direction: int, speed_preset: int = 2) -> bytes:
    """2 bytes: direction(1) + speed_preset(1) — ◀/▶ with no subject.

    The slider runs to that end of the rail and pan/tilt stay with whoever has
    them (nobody, the joystick, CV tracking).  A subject switched to on the way
    takes the aim over and the rest of the slide is tracked.  A command of its
    own, not a "no subject" id in START_LOOK_AT_MOVE: a Teensy from before it
    reads any subject byte as 0-7 and would aim at that subject; this one it
    refuses as unknown."""
    payload = bytes([direction & 0x01, max(1, min(4, speed_preset))])
    return build_packet(mount_id, Cmd.START_SLIDE, payload)


def pkt_switch_subject(mount_id: int, subject_id: int) -> bytes:
    """Switch tracking target while a look-at move is running."""
    return build_packet(mount_id, Cmd.SWITCH_SUBJECT,
                        encode_switch_subject(subject_id))


def pkt_get_subjects(mount_id: int) -> bytes:
    """Request the full subject list from the mount."""
    return build_packet(mount_id, Cmd.GET_SUBJECTS)


def pkt_start_run(mount_id: int) -> bytes:
    """Cycle the mount's stored positions — run BY the mount (shared/pos_run.h).
    pkt_stop_run ends it, as it ends the look-at run."""
    return build_packet(mount_id, Cmd.START_RUN)


def pkt_stop_run(mount_id: int) -> bytes:
    """End the mount's run, either kind; the leg under way finishes.

    Stop used to be a zero jog.  But this app also sends a zero jog to announce
    a speed preset (CommandDispatcher.send_preset_announce) — on every speed
    change and every mount connect — so a run ended whenever a speed was
    changed, and a mount the app saw reconnect lost the run it had kept going.
    Only for a mount whose STATUS carries byte [10]; older bridge firmware
    still takes the zero jog."""
    return build_packet(mount_id, Cmd.STOP_RUN)


# ---------------------------------------------------------------------------
# Pairing management — the hub owns the mount table; clients view/set/clear it.
# Hub-scoped, so these carry the hub sentinel mount_id (like HUB_RESTART).
# ---------------------------------------------------------------------------
HUB_SENTINEL              = 0xFE

# Camera and position names — the hub's, shown by every client.  Keyed by
# camera NUMBER, and NAMES_MAX_CAMS is more than NUM_MOUNTS on purpose: a
# device may show cameras 1-5 and another 6-10, each asking for its own.
NAMES_MAX_CAMS            = 32
NAMES_SLOTS               = 10   # position names per camera
NAME_MAX_BYTES            = 20   # UTF-8 bytes, not characters
NAME_SLOT_CAMERA          = 0xFF # NAME_SET slot: the camera's own name
NAMES_REV_PAYLOAD_LEN     = 8
# How much of a CMD_NAME_SET to fill before starting another.  NOT
# PACKET_MAX_PAYLOAD: the length byte counts the 4 header bytes too, so no
# payload can pass 251, and 256 would wrap it into a corrupt packet.
NAME_SET_BUDGET           = 250
MOUNT_TABLE_PAYLOAD_LEN   = NUM_MOUNTS * 6   # MAC(6) each
PAIR_CONFLICT_PAYLOAD_LEN = 13   # cam(1) + new_mac(6) + old_mac(6)
MOUNT_ROUTE_PAYLOAD_LEN   = NUM_MOUNTS       # one byte per cam
# A hub from before there were camera numbers above 5 sends these two, and
# CMD_MOUNT_OUTAGE, about its five: what it does not say is read as nothing there.
OLD_HUB_MOUNTS            = 5

# CMD_MOUNT_OUTAGE, 12 bytes per mount: count u16, total_s u32, min_s u16,
# max_s u16, flags u8, reserved u8.

MOUNT_OUTAGE_PER_MOUNT    = 12
MOUNT_OUTAGE_PAYLOAD_LEN  = NUM_MOUNTS * MOUNT_OUTAGE_PER_MOUNT
MOUNT_OUTAGE_FLAG_NOW     = 0x01

# CMD_HUB_NET — what reached the hub through its network port in one window,
# and its TCP connections.  Layout in shared/protocol.h.
HUB_NET_TOP_OFF           = 36
HUB_NET_TOP_LEN           = 18
HUB_NET_PAYLOAD_LEN       = 72
HUB_NET_LINK_UP           = 0x80
HUB_NET_LINK_FULL         = 0x40
HUB_NET_LINK_COUNTED      = 0x20
HUB_NET_LINK_100          = 0x02
HUB_NET_LINK_10           = 0x01
HUB_NET_TO_HUB            = 0
HUB_NET_TO_ALL            = 1
HUB_NET_TO_GROUP          = 2
HUB_NET_TO_OTHER          = 3
HUB_NET_P_NONE            = 0
HUB_NET_P_ARP             = 1
HUB_NET_P_UDP4            = 2
HUB_NET_P_TCP4            = 3
HUB_NET_P_IP4             = 4
HUB_NET_P_UDP6            = 5
HUB_NET_P_IP6             = 6
HUB_NET_P_OTHER           = 7
SAT_NAME_LEN              = 13   # 12 characters + NUL, as in the AP SSID
SAT_SLOTS                 = 6
SAT_NAMES_PAYLOAD_LEN     = SAT_SLOTS * SAT_NAME_LEN
SAT_IP_LEN                = 4    # IPv4, one per slot, appended after the names
SAT_TABLE_PAYLOAD_LEN     = SAT_NAMES_PAYLOAD_LEN + SAT_SLOTS * SAT_IP_LEN
MOUNT_EVENT_PAYLOAD_LEN   = 14
# Satellite health arrives addressed SAT_ADDR_BASE + slot (1-based): the
# satellite cannot know its own slot, so the hub stamps it on the way past.
SAT_ADDR_BASE             = 0xF0
# rssi min/mean/max + noise floor min/mean/max (6 × int8) + frames (2).
RF_REPORT_PAYLOAD_LEN     = 14
# Mount presence — two halves of one contract, kept together so they cannot
# drift apart again (a 3 s hub timeout against a 5 s mount refresh declared
# every healthy mount disconnected between packets).
MOUNT_STATUS_REFRESH_MS   = 5000
# The floor on what can be measured, set by the mount's STATUS cadence rather
# than by choice — a gap shorter than one missed status is invisible to the hub
# however it is counted.  Stated here so a reader knows what "0 outages" means.
MOUNT_OUTAGE_MIN_MS       = MOUNT_STATUS_REFRESH_MS + MOUNT_STATUS_REFRESH_MS // 2
MOUNT_PRESENCE_TIMEOUT_MS = 3 * MOUNT_STATUS_REFRESH_MS + 1000
# Base presence — how often a hub/satellite beats, and how long a mount waits
# in silence before scanning for another base.  Three missed heartbeats.
CB_STALL_MS               = 3000   # a missing send callback this long is a STALL
# Measured on the bench 2026-09-11: esp_now_send() accepts exactly 32 before
# NO_MEM, size- and PHY-invariant, and all 32 drain. A floor AT this value is
# SATURATION, not a leak count — in_flight cannot exceed it.
ESPNOW_TX_QUEUE_CEILING   = 32
BASE_HEARTBEAT_MS         = 2000
BASE_SILENT_MS            = 3 * BASE_HEARTBEAT_MS
# 25 was offered/attempts/sent/refused + three top commands; 33 since the
# send-callback counters were appended at [25..32].  Require the MIN and read
# the tail only when it is there, so a satellite and a PC app updated at
# different times still talk.
SAT_DOWNLINK_MIN_LEN      = 25
SAT_DOWNLINK_PAYLOAD_LEN  = 35
SAT_DOWNLINK_TOP_CMDS     = 3
MOUNT_EVENT_ISOLATED      = 1
MOUNT_EVENT_TX_WEDGE      = 2
MOUNT_EVENT_TX_WEDGE_REBOOT = 3
# The stack refused every send with NO_MEM for 3 s and the mount rebooted at
# once, skipping the reinit and WiFi-restart rungs that have never cleared it.
# The payload is the common 14 bytes plus a snapshot of the FIRST refusal —
# layout and reasoning in shared/protocol.h.
MOUNT_EVENT_NOMEM_REBOOT      = 4
# A run the mount's ladder ENDED without a reboot; same payload as kind 4.
MOUNT_EVENT_NOMEM_CURED       = 5
MOUNT_EVENT_NOMEM_SNAP_LEN    = 43
MOUNT_EVENT_NOMEM_LADDER_LEN  = 20
MOUNT_EVENT_NOMEM_PAYLOAD_LEN = (MOUNT_EVENT_PAYLOAD_LEN + MOUNT_EVENT_NOMEM_SNAP_LEN
                                 + MOUNT_EVENT_NOMEM_LADDER_LEN)
MOUNT_NOMEM_BLE_SCANNING      = 0x01
MOUNT_NOMEM_BLE_CONNECTING    = 0x02
MOUNT_NOMEM_BLE_LINKED        = 0x04
MOUNT_NOMEM_BLE_BONDED        = 0x08
MOUNT_NOMEM_STEP_BLE_PAUSED   = 0x01   # a scan or connect attempt was stopped
MOUNT_NOMEM_STEP_SCAN_FREED   = 0x02   # ...and what the scan held was freed
MOUNT_NOMEM_STEP_RESERVE      = 0x04   # the internal-RAM reserve was released
MOUNT_NOMEM_STEP_NO_RESERVE   = 0x08   # its turn came and none was held
# A run of a mount's sends that went out and got no answer, ended by one getting
# through, with no reboot: the ~7 s blackouts every mount has a few times a day
# (2026-10-02).  The common 14 bytes and MOUNT_EVENT_LINK_RUN_LEN more; layout
# and reasoning in shared/protocol.h, measured by shared/link_run.h.
MOUNT_EVENT_LINK_RUN          = 6
MOUNT_EVENT_LINK_RUN_LEN      = 50
MOUNT_EVENT_LINK_PAYLOAD_LEN  = MOUNT_EVENT_PAYLOAD_LEN + MOUNT_EVENT_LINK_RUN_LEN
MOUNT_LINK_RUN_MIN_FAILS      = 8
MOUNT_LINK_T_NEVER            = 0xFFFF
# ...and since 2026-10-05 a tail: the radio around the run (scans the mount's
# code started and why, the radio leaving its base channel, the WiFi driver's
# events).  A 64-byte event is the first version, and still reads.
MOUNT_EVENT_LINK_TAIL_LEN       = 60
MOUNT_EVENT_LINK_PAYLOAD_LEN_V2 = MOUNT_EVENT_LINK_PAYLOAD_LEN + MOUNT_EVENT_LINK_TAIL_LEN
# The stall events (kinds 4 and 5) carry the same radio tail after their ladder
# since 2026-10-07, timed against the stall's first refusal.
MOUNT_EVENT_NOMEM_PAYLOAD_LEN_V2 = MOUNT_EVENT_NOMEM_PAYLOAD_LEN + MOUNT_EVENT_LINK_TAIL_LEN
MOUNT_LINK_WEV_SLOTS            = 5
MOUNT_SCAN_BOOT                 = 1   # the one choice of base at power-on
MOUNT_SCAN_SILENT               = 2   # the base went quiet
MOUNT_SCAN_RESCAN               = 3   # the hub asked: a satellite came back
MOUNT_SCAN_SETUP                = 4   # the SETUP screen opened
MOUNT_SCAN_BUTTON               = 5   # SCAN pressed on the SETUP screen
MOUNT_WEV_OTHER                 = 0
MOUNT_WEV_SCAN_DONE             = 1
MOUNT_WEV_STA_START             = 2
MOUNT_WEV_STA_STOP              = 3
MOUNT_WEV_STA_CONNECTED         = 4
MOUNT_WEV_STA_DISCONNECTED      = 5
MOUNT_WEV_WIFI_READY            = 6
MOUNT_WEV_WIFI_OFF              = 7
# A bridge's CMD_HEALTH carries this many bytes after the uniform 24: internal
# RAM free / lowest / largest block and NO_MEM runs that ended by themselves
# (the first 16, since 466477d), then the reserve held, runs the ladder ended,
# and what the last camera scan held and gave back (to 24, since the ladder),
# then the heartbeats and probes sent since the last report and how many went
# on a stale clock (to 32, since 2026-09-27).
HEALTH_BRIDGE_TAIL_LEN        = 46
# Which firmware the board runs, after the tail in a mount's bridge and straight
# after the 24 bytes in every other board: fw_versions.py reads it.
HEALTH_FW_LEN                 = 12
_HEALTH_BRIDGE_TAIL_V1        = 16
_HEALTH_BRIDGE_TAIL_V2        = 24
_HEALTH_BRIDGE_TAIL_V3        = 32
_HEALTH_BRIDGE_TAIL_V4        = 36
# ...then, since 2026-10-11, what the send pacing held this window (to 36):
# sends that waited, and the most waiting at once — HEALTH_PACE_OFF from a build
# that does not pace.
HEALTH_PACE_OFF               = 0xFFFF
# ...then, since 2026-12-11, the camera's commands this window (to 46): written,
# replaced by a newer value while they waited, failed, the last failure's code,
# and the camera's slowest answer.  The codes are NimBLE's, as the mount was told
# them, plus two of the mount's own (protocol.h names each).
CAM_FAIL_NOT_CONNECTED        = 7
CAM_FAIL_TIMEOUT              = 13
CAM_FAIL_ATT_BASE             = 0x100
CAM_FAIL_QUEUE_FULL           = 0xFF01
CAM_FAIL_NO_ANSWER            = 0xFF02
# Not an esp_err_t: the mount's own pacing held a send behind one that never
# finished (shared/tx_pacer.h).  ESP-NOW's own codes are 0x3065-0x306D.
MOUNT_TX_HELD                 = 0xF0F0
CAM_CONTROL_MAX_LEN     = 40   # longest BMD command we relay


@dataclass
class MountNomemSnapshot:
    """The moment a mount's stack first refused a send with NO_MEM.

    Taken before anything reacted to it, carried across the reboot in RTC
    memory, and the only picture of the fault itself that any node captures.
    The last three fields count from that refusal to the reboot.
    """
    uptime_s:       int
    accepted:       int    # sends the stack had accepted this boot
    since_cb_ms:    int    # since the last send-complete callback (saturates 65535)
    since_ok_ms:    int    # since the last accepted send
    since_rx_ms:    int    # since the last frame received
    in_flight:      int    # accepted minus callbacks
    leak_floor:     int
    iram_free:      int
    iram_min:       int
    iram_largest:   int
    chan_now:       int    # WiFi primary channel at that moment
    chan_hub:       int    # the channel the hub peer is configured on
    loop_max_ms:    int
    loop_section:   int    # MSEC_* in the mount firmware
    ble:            int    # MOUNT_NOMEM_BLE_* bits
    first_cmd:      int    # command byte of the refused send
    cb_during:      int
    rx_during:      int
    refused_during: int


_NOMEM_SNAP_FMT = ">IIHHHHHIIIBBHBBBHHH"
assert struct.calcsize(_NOMEM_SNAP_FMT) == MOUNT_EVENT_NOMEM_SNAP_LEN


def decode_mount_nomem_snapshot(snap: bytes) -> MountNomemSnapshot:
    """Decode the MOUNT_EVENT_NOMEM_SNAP_LEN bytes after the common 14."""
    if len(snap) < MOUNT_EVENT_NOMEM_SNAP_LEN:
        raise ParseError(f"NO_MEM snapshot too short: {len(snap)}")
    return MountNomemSnapshot(
        *struct.unpack(_NOMEM_SNAP_FMT, snap[:MOUNT_EVENT_NOMEM_SNAP_LEN]))


@dataclass
class MountNomemLadder:
    """What a mount tried during a NO_MEM run before rebooting — or instead.

    Times are ms from the first refusal; 0xFFFF is a step that was not taken.
    """
    steps:              int    # MOUNT_NOMEM_STEP_* bits
    ble_stopped:        int    # MOUNT_NOMEM_BLE_* bits of what the pause stopped
    t_pause_ms:         int
    t_free_ms:          int
    t_reserve_ms:       int
    t_end_ms:           int    # the run's end (kind 5) or the reboot (kind 4)
    reserve_bytes:      int
    iram_after_free:    int
    iram_after_reserve: int


_NOMEM_LADDER_FMT = ">BBHHHHHII"
assert struct.calcsize(_NOMEM_LADDER_FMT) == MOUNT_EVENT_NOMEM_LADDER_LEN


def decode_mount_nomem_ladder(lad: bytes) -> MountNomemLadder:
    """Decode the MOUNT_EVENT_NOMEM_LADDER_LEN bytes after the snapshot."""
    if len(lad) < MOUNT_EVENT_NOMEM_LADDER_LEN:
        raise ParseError(f"NO_MEM ladder too short: {len(lad)}")
    return MountNomemLadder(
        *struct.unpack(_NOMEM_LADDER_FMT, lad[:MOUNT_EVENT_NOMEM_LADDER_LEN]))


@dataclass
class MountLinkRun:
    """A run of a mount's sends that went out unanswered, from the first failure
    to the first send that got through.  Times are ms from the first failure;
    MOUNT_LINK_T_NEVER is something that did not happen in the run, 0xFFFE
    something that happened 65.5 s in or later.  A channel of 0 was not read.
    """
    uptime_s:      int
    dur_ms:        int    # first failure to first success
    fails:         int    # sends that went out and failed
    refused:       int    # sends the stack would not take at all
    since_ok_ms:   int    # last send through -> first failure
    since_rx_ms:   int    # last frame heard -> first failure
    rx_during:     int    # frames heard in the run
    t_first_rx:    int
    max_cb_gap_ms: int    # longest wait between two send results
    in_flight:     int
    t_refresh:     int    # first hub-peer refresh
    t_reinit:      int    # first ESP-NOW restart
    t_wifi:        int    # first WiFi-level restart
    t_scan:        int    # first scan for a base
    n_refresh:     int
    n_reinit:      int
    chan_start:    int
    chan_end:      int
    chan_hub:      int
    ble_start:     int    # MOUNT_NOMEM_BLE_* bits
    ble_end:       int
    ble_drops:     int    # the camera's BLE link dropped
    cam_notifies:  int    # camera notifications in the run
    rssi_before:   int
    noise_before:  int
    rssi_first:    int    # of the first frame heard in the run
    noise_first:   int
    iram_free:     int


_LINK_RUN_FMT = ">II" + "H" * 12 + "B" * 8 + "H" + "b" * 4 + "I"
assert struct.calcsize(_LINK_RUN_FMT) == MOUNT_EVENT_LINK_RUN_LEN


def decode_mount_link_run(run: bytes) -> MountLinkRun:
    """Decode the MOUNT_EVENT_LINK_RUN_LEN bytes after the common 14."""
    if len(run) < MOUNT_EVENT_LINK_RUN_LEN:
        raise ParseError(f"link run too short: {len(run)}")
    return MountLinkRun(*struct.unpack(_LINK_RUN_FMT, run[:MOUNT_EVENT_LINK_RUN_LEN]))


@dataclass
class MountLinkRadio:
    """What the radio was doing around a link run: the v2 tail.  Times are the
    mount's uptime in ms, 0 for never; first_fail_ms is the run's first failure,
    what the others are measured against.  `events` is the driver's last few,
    oldest first, as (MOUNT_WEV_* code, the core's own event id, uptime ms)."""
    first_fail_ms:   int
    scan_ms:         int    # the last scan the mount's own code started
    scan_why:        int    # MOUNT_SCAN_*, 0 = none since boot
    scan_silence_ms: int    # the base silence that decision saw — SIGNED
    off_ms:          int    # the radio last left its base channel
    off_chan:        int    # ...for this channel
    back_ms:         int    # ...and was back (0 = not since)
    scans:           int    # started by the mount's code since boot
    scans_done:      int    # finished, as the driver reports them, since boot
    offs:            int    # departures from the base channel since boot
    scan_aps:        int    # networks the last finished scan saw
    events:          list


_LINK_RADIO_FMT = ">IIBiIBIHHHBB"
assert struct.calcsize(_LINK_RADIO_FMT) + 6 * MOUNT_LINK_WEV_SLOTS == MOUNT_EVENT_LINK_TAIL_LEN


def decode_mount_link_radio(tail: bytes) -> MountLinkRadio:
    """Decode the MOUNT_EVENT_LINK_TAIL_LEN bytes after the 64-byte event."""
    if len(tail) < MOUNT_EVENT_LINK_TAIL_LEN:
        raise ParseError(f"link-run radio tail too short: {len(tail)}")
    head = struct.unpack(_LINK_RADIO_FMT, tail[:30])
    n = min(head[-1], MOUNT_LINK_WEV_SLOTS)
    events = [struct.unpack(">BBI", tail[30 + 6 * i:36 + 6 * i]) for i in range(n)]
    return MountLinkRadio(*head[:-1], events=events)


def pkt_get_mount_table() -> bytes:
    """Ask the hub to push its current CMD_MOUNT_TABLE."""
    return build_packet(HUB_SENTINEL, Cmd.GET_MOUNT_TABLE)


# ---- Camera and position names (the hub's) ---------------------------------

def fit_name(name: str) -> bytes:
    """A name as the hub will keep it: control characters out, trimmed, and
    no more than NAME_MAX_BYTES of UTF-8 — cut at a whole character.

    The hub does the same to anything it is sent, so this is not a gate; it is
    so the name this app shows while the edit is in flight is the one that
    comes back, not a longer one that silently shrinks a moment later.
    """
    # Byte for byte what names_clean() in shared/names.h does, in its order.
    raw = bytes(b for b in str(name).encode("utf-8") if b >= 0x20 and b != 0x7F)
    raw = raw.strip(b" ")
    if len(raw) > NAME_MAX_BYTES:
        cut = NAME_MAX_BYTES
        while cut > 0 and (raw[cut] & 0xC0) == 0x80:   # mid-character: back off
            cut -= 1
        raw = raw[:cut].rstrip(b" ")
    return raw


# The PC app's CV Track claiming a camera from the multicam tracker
# (CMD_MC_PC_TRACK: firmware/shared/protocol.h, multicam_hold.h).
MC_PC_TRACK_EVERY_MS      = 1000   # said again this often while CV Track has it
MC_PC_TRACK_LEASE_MS      = 5000   # the hub forgets a claim not renewed for this long


def pkt_mc_pc_track(cam: int, on: bool) -> bytes:
    """CV Track has camera `cam` (on), or has finished with it.  Sent to the
    hub sentinel with the camera inside: a hub too old to know the command
    drops it, where one addressed to the camera would reach the mount and be
    refused, once a second, for as long as CV Track ran."""
    return build_packet(HUB_SENTINEL, Cmd.MC_PC_TRACK, bytes([cam & 0xFF, 1 if on else 0]))


# The same command from the hub: CV Track has lost a camera, why, and from where.  The codes
# are multicam_hold.h's; tools/test_cv_estop.py compares them.
MC_PC_TRACK_LOST_LEN      = 4
MC_WHY_ESTOP              = 6
MC_SOURCES = {0: "the hub", 1: "the web app", 2: "the PC app", 3: "a hub display", 4: "OSC"}


def decode_mc_pc_track_lost(payload: bytes) -> tuple[int, str] | None:
    """(the camera CV Track has lost, how, in words), or None."""
    if len(payload) < MC_PC_TRACK_LOST_LEN or payload[1]:
        return None
    cam, _, why, src = payload[:4]
    what = "E-STOP" if why == MC_WHY_ESTOP else "somebody else's command"
    return cam, f"{what} on {MC_SOURCES.get(src, 'another device')}"


def pkt_names_get(cams) -> bytes:
    """Ask the hub for these cameras' names — one CMD_NAMES each, named or
    not, then a CMD_NAMES_REV.  An empty list asks for every named camera."""
    return build_packet(HUB_SENTINEL, Cmd.NAMES_GET,
                        bytes(c for c in cams if 1 <= c <= NAMES_MAX_CAMS))


def pkts_name_set(entries) -> list[bytes]:
    """CMD_NAME_SET packets for (cam, slot, name) entries — slot 0-9 or
    NAME_SLOT_CAMERA, and "" clears back to the default.  As many packets as
    it takes: a whole name set is 55 names, more than one packet holds."""
    pkts, body = [], b""
    for cam, slot, name in entries:
        raw = fit_name(name)
        entry = bytes([cam & 0xFF, slot & 0xFF, len(raw)]) + raw
        if len(body) + len(entry) > NAME_SET_BUDGET:
            pkts.append(build_packet(HUB_SENTINEL, Cmd.NAME_SET, body))
            body = b""
        body += entry
    if body:
        pkts.append(build_packet(HUB_SENTINEL, Cmd.NAME_SET, body))
    return pkts


def decode_names(payload: bytes) -> tuple[int, str, list[str]]:
    """CMD_NAMES → (camera, its own name, [position names]).  "" = no name.

    Takes however many slots the hub sent, so a hub with more or fewer than
    this app expects still decodes; the caller keeps the ones it shows.
    """
    if len(payload) < 2:
        raise ParseError(f"NAMES payload too short: {len(payload)}")
    cam, slots = payload[0], payload[1]
    names, i = [], 2
    for _ in range(1 + slots):
        if i >= len(payload):
            raise ParseError("NAMES payload ends mid-record")
        n = payload[i]
        if i + 1 + n > len(payload):
            raise ParseError("NAMES payload name runs past the end")
        names.append(payload[i + 1:i + 1 + n].decode("utf-8", "replace"))
        i += 1 + n
    return cam, names[0], names[1:]


def decode_names_rev(payload: bytes) -> dict:
    """CMD_NAMES_REV → rev, how many cameras have a name, and the hub's limits."""
    if len(payload) < NAMES_REV_PAYLOAD_LEN:
        raise ParseError(f"NAMES_REV payload too short: {len(payload)}")
    rev, named, max_cams, slots, name_max = struct.unpack(">IBBBB", payload[:8])
    return {"rev": rev, "named": named, "max_cams": max_cams,
            "slots": slots, "name_max": name_max}


def pkt_pair_decide(cam: int, decision: int, mac: bytes) -> bytes:
    """Resolve a pairing conflict on a camera.  decision: 1 = replace (bind the
    new device to this slot), 0 = ignore (keep the current one)."""
    payload = bytes([cam & 0xFF, decision & 0x01]) + bytes(mac[:6]).ljust(6, b"\x00")
    return build_packet(HUB_SENTINEL, Cmd.PAIR_DECIDE, payload)


def pkt_pair_forget(cam: int) -> bytes:
    """Clear (unbind) a camera's pairing."""
    return build_packet(HUB_SENTINEL, Cmd.PAIR_FORGET, bytes([cam & 0xFF]))


def _per_mount(name: str, payload: bytes, each: int) -> bytes:
    """A table with `each` bytes per camera, whole: filled up with nothing where it
    comes from a hub with fewer camera numbers."""
    if len(payload) < OLD_HUB_MOUNTS * each:
        raise ParseError(f"{name} payload too short: {len(payload)}")
    payload = payload[:len(payload) // each * each]
    return bytes(payload[:NUM_MOUNTS * each]).ljust(NUM_MOUNTS * each, b"\x00")


def decode_mount_table(payload: bytes) -> list[bytes]:
    """CMD_MOUNT_TABLE → a 6-byte MAC per camera number; an all-zero entry means
    unbound."""
    table = _per_mount("MOUNT_TABLE", payload, 6)
    return [bytes(table[i * 6:i * 6 + 6]) for i in range(NUM_MOUNTS)]


def decode_mount_route(payload: bytes) -> list[int]:
    """CMD_MOUNT_ROUTE → an int per camera number: 0 = the hub reaches that cam on
    its own radio, N = relayed by satellite N.

    Worth surfacing because it is the missing half of RSSI.  Signal strength is
    measured wherever the frame actually arrived, so a mount reads -40 when a
    satellite is beside it and -85 when that satellite drops and it falls back
    to the hub — the same mount, unmoved, with no other indication why."""
    return list(_per_mount("MOUNT_ROUTE", payload, 1))


def decode_mount_outage(payload: bytes) -> dict[int, dict]:
    """CMD_MOUNT_OUTAGE → {mount_id: {count, total_s, min_s, max_s, now}}.

    How long each mount was UNCONTROLLABLE, which is the figure an operator
    actually asks for and the one thing none of the other counters could give.
    Uptimes and reinit counts say an interruption happened; only this says for
    how long, and a count multiplied by an assumed duration is a fiction.

    Measured by the hub as the gap in a mount's own traffic, so it covers a
    bridge reboot, an ESP-NOW reinit, a radio wedge and a pulled plug without
    distinguishing them — from the operator's chair they are the same event.

    Resolution is bounded by the mount's STATUS cadence: gaps shorter than
    MOUNT_OUTAGE_MIN_MS are invisible however they are measured.  A three-second
    dropout is real and will not appear here.
    """
    payload = _per_mount("MOUNT_OUTAGE", payload, MOUNT_OUTAGE_PER_MOUNT)
    out: dict[int, dict] = {}
    for i in range(NUM_MOUNTS):
        e = payload[i * MOUNT_OUTAGE_PER_MOUNT:(i + 1) * MOUNT_OUTAGE_PER_MOUNT]
        count = int.from_bytes(e[0:2], "big")
        now_down = bool(e[10] & MOUNT_OUTAGE_FLAG_NOW)
        if not count and not now_down:
            continue                      # this mount has never been out
        out[i + 1] = {
            "count":   count,
            "total_s": int.from_bytes(e[2:6], "big"),
            "min_s":   int.from_bytes(e[6:8], "big"),
            "max_s":   int.from_bytes(e[8:10], "big"),
            "now":     now_down,
        }
    return out


def decode_hub_net(payload: bytes) -> dict:
    """CMD_HUB_NET → the counts, the link, the TCP connections, and up to two
    senders (busiest first; a slot with no frames is left out).

    Every frame the hub's W5500 accepts crosses SPI to the processor that runs
    the rig.  These say how many arrived and from whom, so a hub that slows down
    while its own traffic is unchanged can be told apart from one the network
    around it has started to load.
    """
    if len(payload) < HUB_NET_PAYLOAD_LEN:
        raise ParseError(f"HUB_NET payload too short: {len(payload)}")

    def u(a: int, b: int) -> int:
        return int.from_bytes(payload[a:b], "big")

    def ip(b: bytes) -> str:
        return ".".join(str(x) for x in b) if any(b) else ""

    out = {
        "window_ms": u(0, 4),
        "to_hub":    u(4, 8),
        "broadcast": u(8, 12),
        "multicast": u(12, 16),
        "not_hub":   u(16, 20),
        "bytes":     u(20, 24),
        "refused":   u(24, 26),
        "link":      payload[26],
        "tcp_now":     payload[27],
        "ws_now":      payload[28],
        "tcp_opened":  payload[29],
        "tcp_dropped": payload[30],
        "tcp_refused": payload[31],
        "tcp_last_ip": ip(payload[32:36]),
        "top": [],
    }
    for k in range(2):
        e = payload[HUB_NET_TOP_OFF + k * HUB_NET_TOP_LEN:
                    HUB_NET_TOP_OFF + (k + 1) * HUB_NET_TOP_LEN]
        frames = int.from_bytes(e[14:18], "big")
        if not frames:
            continue
        out["top"].append({
            "mac":    ":".join(f"{b:02x}" for b in e[0:6]),
            "ip":     ip(e[6:10]),
            "to":     e[10],
            "proto":  e[11],
            "port":   int.from_bytes(e[12:14], "big"),
            "frames": frames,
        })
    return out


def decode_sat_names(payload: bytes) -> dict[int, str]:
    """CMD_SAT_NAMES → {slot number (1-based, as CMD_MOUNT_ROUTE reports): name}.

    Only slots that actually gave a name appear.  An empty string means the slot
    is unoccupied, or holds a satellite too old to introduce itself; both want
    the caller to fall back to the bare slot number rather than invent a label.
    """
    if len(payload) < SAT_NAMES_PAYLOAD_LEN:
        raise ParseError(f"SAT_NAMES payload too short: {len(payload)}")
    out: dict[int, str] = {}
    for i in range(SAT_SLOTS):
        raw = bytes(payload[i * SAT_NAME_LEN:(i + 1) * SAT_NAME_LEN])
        name = raw.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
        if name:
            out[i + 1] = name
    return out


def decode_sat_ips(payload: bytes) -> dict[int, str]:
    """CMD_SAT_NAMES → {slot number (1-based): dotted-quad address}.

    The addresses are appended after the names block, so a hub from before they
    existed sends a short payload and this returns nothing rather than raising —
    the names still decode either way. Slots with no satellite read 0.0.0.0 and
    are left out, the same way an unnamed slot is left out of the names.

    Why this exists: a satellite prints the DHCP lease it was given at boot, but
    only to its own USB serial, which is no use once the unit is rigged. The hub
    reports the address each satellite's TCP connection came from instead, so
    nothing has to be asked of the satellite and none has to be reflashed.
    """
    if len(payload) < SAT_TABLE_PAYLOAD_LEN:
        return {}
    out: dict[int, str] = {}
    for i in range(SAT_SLOTS):
        off = SAT_NAMES_PAYLOAD_LEN + i * SAT_IP_LEN
        quad = tuple(payload[off:off + SAT_IP_LEN])
        if any(quad):
            out[i + 1] = ".".join(str(b) for b in quad)
    return out


@dataclass
class PairConflictPayload:
    cam: int        # camera 1-5, or 0 = dismiss the prompt
    new_mac: bytes  # the device now claiming the slot
    old_mac: bytes  # the device currently bound to it


def decode_pair_conflict(payload: bytes) -> PairConflictPayload:
    """CMD_PAIR_CONFLICT → (cam, new_mac, old_mac); cam 0 dismisses."""
    if len(payload) < PAIR_CONFLICT_PAYLOAD_LEN:
        raise ParseError(f"PAIR_CONFLICT payload too short: {len(payload)}")
    return PairConflictPayload(cam=payload[0],
                               new_mac=bytes(payload[1:7]),
                               old_mac=bytes(payload[7:13]))
