#!/usr/bin/env python3
"""
check_protocol.py — protocol single-source-of-truth verifier.

Canonical definition:  firmware/shared/protocol.h
Verified mirrors:      pc_app/comms/protocol.py   (Python enums/constants)
                       firmware/shared/web_app.h (JS constants in the web app)
                       firmware/teensy41_mount/protocol.h (must be a shim)

Plus a CROSS-LANGUAGE GOLDEN TEST: compiles firmware/shared/protocol.h with the
local C++ compiler, builds real packets on the C side and in Python, and
verifies both directions parse each other byte-for-byte (including CRC-16
vectors, float payloads, resync after garbage, and rejection of corrupt/truncated
packets).  If no C++ compiler is available the golden section is skipped with a
warning; the constant checks still run.

Usage:
    python3 tools/check_protocol.py          # full check, exit 1 on any failure
Run automatically by .githooks/pre-commit (git config core.hooksPath .githooks).
"""
from __future__ import annotations

import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
C_HEADER  = REPO / "firmware" / "shared" / "protocol.h"
TEENSY_H  = REPO / "firmware" / "teensy41_mount" / "protocol.h"
WEB_APP_H = REPO / "firmware" / "shared" / "web_app.h"
PC_APP    = REPO / "pc_app"
GOLDEN_C  = REPO / "tools" / "protocol_golden.cpp"

_failures: list[str] = []
_warnings: list[str] = []


def fail(msg: str) -> None:
    _failures.append(msg)
    print(f"  ✗ {msg}")


def warn(msg: str) -> None:
    _warnings.append(msg)
    print(f"  ! {msg}")


def ok(msg: str) -> None:
    print(f"  ✓ {msg}")


# ---------------------------------------------------------------------------
# Parse the canonical C header
# ---------------------------------------------------------------------------

def parse_c_header(text: str) -> dict[str, int]:
    """Return {name: value} for all #define literals and all enum members."""
    out: dict[str, int] = {}

    for m in re.finditer(r"^#define\s+(\w+)\s+(0x[0-9A-Fa-f]+|\d+)\b",
                         text, re.MULTILINE):
        out[m.group(1)] = int(m.group(2), 0)

    # Enum blocks: typedef enum : uint8_t { ... } Name;
    for em in re.finditer(
            r"typedef\s+enum\s*:\s*uint8_t\s*\{(.*?)\}\s*(\w+)\s*;",
            text, re.DOTALL):
        body = em.group(1)
        for line in body.splitlines():
            line = line.split("//")[0]
            mm = re.match(r"\s*(\w+)\s*=\s*(0x[0-9A-Fa-f]+|\d+)\s*,?", line)
            if mm:
                out[mm.group(1)] = int(mm.group(2), 0)

    # Computed constant mirrored in Python
    if "MAX_SUBJECTS" in out and "SUBJECT_RECORD_LEN" in out:
        out["SUBJECT_LIST_PAYLOAD_LEN"] = out["MAX_SUBJECTS"] * out["SUBJECT_RECORD_LEN"]

    return out


# ---------------------------------------------------------------------------
# Check 1: Python mirror
# ---------------------------------------------------------------------------

# (C prefix, python enum name) — every C member must exist in the Python enum
# with the same value.
ENUM_MAP = [
    ("CMD_",   "Cmd"),
    ("STATE_", "MountState"),
    ("FLAG_",  "MountFlag"),
    ("NACK_",  "NackError"),
    ("AXIS_",  "Axis"),
    ("GROUP_", "AxisGroup"),
    ("CALIB_", "CalibPrompt"),
    # The hub encodes one of these into a hub-event byte and the app decodes it
    # back to a name. Declaring them in both files is not the same as them
    # agreeing, and a silent disagreement here would misname the fault in the
    # one log line written to explain it.
    ("ESPNOW_REJ_", "EspnowRejectCode"),
]

# C scalar constant → (python attribute, required)
SCALAR_MAP = {
    "PKT_START_1":              ("PACKET_START_1", True),
    "PKT_START_2":              ("PACKET_START_2", True),
    "MOUNT_BROADCAST":          ("MOUNT_BROADCAST", True),
    "NUM_MOUNTS":               ("NUM_MOUNTS", True),
    "NUM_POSITIONS":            ("NUM_POSITIONS", True),
    "TARGET_SLOT_NONE":         ("TARGET_SLOT_NONE", True),
    "TARGET_SLOT_LA_MIN":       ("TARGET_SLOT_LA_MIN", True),
    "TARGET_SLOT_LA_MAX":       ("TARGET_SLOT_LA_MAX", True),
    "PACKET_MIN_SIZE":          ("PACKET_MIN_SIZE", True),
    "PACKET_MAX_PAYLOAD":       ("PACKET_MAX_PAYLOAD", True),
    "STATE_REPORT_PAYLOAD_LEN": ("STATE_REPORT_PAYLOAD_LEN", True),
    "STATE_REPORT_LITE_LEN":    ("STATE_REPORT_LITE_LEN", True),
    "STATE_REPORT_LIMITS_LEN":  ("STATE_REPORT_LIMITS_LEN", True),
    "SLIDER_END_MARGIN_MM_DEFAULT": ("SLIDER_END_MARGIN_MM_DEFAULT", True),
    "SLIDER_END_MARGIN_MM_MIN":     ("SLIDER_END_MARGIN_MM_MIN", True),
    "SLIDER_END_MARGIN_MM_MAX":     ("SLIDER_END_MARGIN_MM_MAX", True),
    "SAVE_SPEEDS_PAYLOAD_LEN":  ("SAVE_SPEEDS_PAYLOAD_LEN", True),
    "MAX_SUBJECTS":             ("MAX_SUBJECTS", True),
    "MAX_SLIDER_MOVES":         ("MAX_SLIDER_MOVES", True),
    "SUBJECT_NAME_LEN":         ("SUBJECT_NAME_LEN", True),
    "SUBJECT_RECORD_LEN":       ("SUBJECT_RECORD_LEN", True),
    "SUBJECT_LIST_PAYLOAD_LEN": ("SUBJECT_LIST_PAYLOAD_LEN", True),
    "CONFIG_REPORT_PAYLOAD_LEN": ("CONFIG_REPORT_PAYLOAD_LEN", False),
    # The NO_MEM snapshot and the bridge health tail are layouts two ends share
    # byte for byte, so their lengths and bits are held here and the golden
    # vectors below build them in C and decode them in Python.
    "MOUNT_EVENT_PAYLOAD_LEN":       ("MOUNT_EVENT_PAYLOAD_LEN", True),
    "MOUNT_EVENT_NOMEM_REBOOT":      ("MOUNT_EVENT_NOMEM_REBOOT", True),
    "MOUNT_EVENT_NOMEM_CURED":       ("MOUNT_EVENT_NOMEM_CURED", True),
    "MOUNT_EVENT_NOMEM_SNAP_LEN":    ("MOUNT_EVENT_NOMEM_SNAP_LEN", True),
    "MOUNT_EVENT_NOMEM_LADDER_LEN":  ("MOUNT_EVENT_NOMEM_LADDER_LEN", True),
    "MOUNT_NOMEM_STEP_BLE_PAUSED":   ("MOUNT_NOMEM_STEP_BLE_PAUSED", True),
    "MOUNT_NOMEM_STEP_SCAN_FREED":   ("MOUNT_NOMEM_STEP_SCAN_FREED", True),
    "MOUNT_NOMEM_STEP_RESERVE":      ("MOUNT_NOMEM_STEP_RESERVE", True),
    "MOUNT_NOMEM_STEP_NO_RESERVE":   ("MOUNT_NOMEM_STEP_NO_RESERVE", True),
    "MOUNT_EVENT_NOMEM_PAYLOAD_LEN": ("MOUNT_EVENT_NOMEM_PAYLOAD_LEN", True),
    "MOUNT_NOMEM_BLE_SCANNING":      ("MOUNT_NOMEM_BLE_SCANNING", True),
    "MOUNT_NOMEM_BLE_CONNECTING":    ("MOUNT_NOMEM_BLE_CONNECTING", True),
    "MOUNT_NOMEM_BLE_LINKED":        ("MOUNT_NOMEM_BLE_LINKED", True),
    "MOUNT_NOMEM_BLE_BONDED":        ("MOUNT_NOMEM_BLE_BONDED", True),
    "MOUNT_EVENT_LINK_RUN":          ("MOUNT_EVENT_LINK_RUN", True),
    "MOUNT_EVENT_LINK_RUN_LEN":      ("MOUNT_EVENT_LINK_RUN_LEN", True),
    "MOUNT_EVENT_LINK_PAYLOAD_LEN":  ("MOUNT_EVENT_LINK_PAYLOAD_LEN", True),
    "MOUNT_LINK_RUN_MIN_FAILS":      ("MOUNT_LINK_RUN_MIN_FAILS", True),
    "MOUNT_LINK_T_NEVER":            ("MOUNT_LINK_T_NEVER", True),
    "MOUNT_EVENT_LINK_TAIL_LEN":     ("MOUNT_EVENT_LINK_TAIL_LEN", True),
    "MOUNT_EVENT_LINK_PAYLOAD_LEN_V2": ("MOUNT_EVENT_LINK_PAYLOAD_LEN_V2", True),
    "MOUNT_EVENT_NOMEM_PAYLOAD_LEN_V2": ("MOUNT_EVENT_NOMEM_PAYLOAD_LEN_V2", True),
    "MOUNT_LINK_WEV_SLOTS":          ("MOUNT_LINK_WEV_SLOTS", True),
    "MOUNT_SCAN_BOOT":               ("MOUNT_SCAN_BOOT", True),
    "MOUNT_SCAN_SILENT":             ("MOUNT_SCAN_SILENT", True),
    "MOUNT_SCAN_RESCAN":             ("MOUNT_SCAN_RESCAN", True),
    "MOUNT_SCAN_SETUP":              ("MOUNT_SCAN_SETUP", True),
    "MOUNT_SCAN_BUTTON":             ("MOUNT_SCAN_BUTTON", True),
    "MOUNT_WEV_OTHER":               ("MOUNT_WEV_OTHER", True),
    "MOUNT_WEV_SCAN_DONE":           ("MOUNT_WEV_SCAN_DONE", True),
    "MOUNT_WEV_STA_START":           ("MOUNT_WEV_STA_START", True),
    "MOUNT_WEV_STA_STOP":            ("MOUNT_WEV_STA_STOP", True),
    "MOUNT_WEV_STA_CONNECTED":       ("MOUNT_WEV_STA_CONNECTED", True),
    "MOUNT_WEV_STA_DISCONNECTED":    ("MOUNT_WEV_STA_DISCONNECTED", True),
    "MOUNT_WEV_WIFI_READY":          ("MOUNT_WEV_WIFI_READY", True),
    "MOUNT_WEV_WIFI_OFF":            ("MOUNT_WEV_WIFI_OFF", True),
    "HEALTH_BRIDGE_TAIL_LEN":        ("HEALTH_BRIDGE_TAIL_LEN", True),
    "HEALTH_PACE_OFF":               ("HEALTH_PACE_OFF", True),
    # Which firmware a board runs, at the end of its health report (fw_info.h).
    "HEALTH_FW_LEN":                 ("HEALTH_FW_LEN", True),
    # The camera part of the tail: the PC names each failure code the mount sends.
    "CAM_FAIL_NOT_CONNECTED":        ("CAM_FAIL_NOT_CONNECTED", True),
    "CAM_FAIL_TIMEOUT":              ("CAM_FAIL_TIMEOUT", True),
    "CAM_FAIL_ATT_BASE":             ("CAM_FAIL_ATT_BASE", True),
    "CAM_FAIL_QUEUE_FULL":           ("CAM_FAIL_QUEUE_FULL", True),
    "CAM_FAIL_NO_ANSWER":            ("CAM_FAIL_NO_ANSWER", True),
    "MOUNT_TX_HELD":                 ("MOUNT_TX_HELD", True),
    # Names, held by the hub: the limits size a wire record at both ends, and
    # the sentinel addresses every name packet.
    "HUB_SENTINEL":                  ("HUB_SENTINEL", True),
    # CV Track's claim on a camera: the PC renews it, the hub forgets it.
    "MC_PC_TRACK_EVERY_MS":          ("MC_PC_TRACK_EVERY_MS", True),
    "MC_PC_TRACK_LEASE_MS":          ("MC_PC_TRACK_LEASE_MS", True),
    "NAMES_MAX_CAMS":                ("NAMES_MAX_CAMS", True),
    "NAMES_SLOTS":                   ("NAMES_SLOTS", True),
    "NAME_MAX_BYTES":                ("NAME_MAX_BYTES", True),
    "NAME_SLOT_CAMERA":              ("NAME_SLOT_CAMERA", True),
    "NAMES_REV_PAYLOAD_LEN":         ("NAMES_REV_PAYLOAD_LEN", True),
    # What reached the hub over the wire: a layout the hub writes and the app
    # reads, and the codes inside it that name what each sender sent.
    "HUB_NET_TOP_OFF":               ("HUB_NET_TOP_OFF", True),
    "HUB_NET_TOP_LEN":               ("HUB_NET_TOP_LEN", True),
    "HUB_NET_PAYLOAD_LEN":           ("HUB_NET_PAYLOAD_LEN", True),
    "HUB_NET_LINK_UP":               ("HUB_NET_LINK_UP", True),
    "HUB_NET_LINK_FULL":             ("HUB_NET_LINK_FULL", True),
    "HUB_NET_LINK_COUNTED":          ("HUB_NET_LINK_COUNTED", True),
    "HUB_NET_LINK_100":              ("HUB_NET_LINK_100", True),
    "HUB_NET_LINK_10":               ("HUB_NET_LINK_10", True),
    "HUB_NET_TO_HUB":                ("HUB_NET_TO_HUB", True),
    "HUB_NET_TO_ALL":                ("HUB_NET_TO_ALL", True),
    "HUB_NET_TO_GROUP":              ("HUB_NET_TO_GROUP", True),
    "HUB_NET_TO_OTHER":              ("HUB_NET_TO_OTHER", True),
    "HUB_NET_P_NONE":                ("HUB_NET_P_NONE", True),
    "HUB_NET_P_ARP":                 ("HUB_NET_P_ARP", True),
    "HUB_NET_P_UDP4":                ("HUB_NET_P_UDP4", True),
    "HUB_NET_P_TCP4":                ("HUB_NET_P_TCP4", True),
    "HUB_NET_P_IP4":                 ("HUB_NET_P_IP4", True),
    "HUB_NET_P_UDP6":                ("HUB_NET_P_UDP6", True),
    "HUB_NET_P_IP6":                 ("HUB_NET_P_IP6", True),
    "HUB_NET_P_OTHER":               ("HUB_NET_P_OTHER", True),
    # A limit find's readings, appended to LIMITS_FOUND: the Teensy writes the
    # layout, the PC's Find Limits dialog reads it.
    "LIMITS_FOUND_LEN":              ("LIMITS_FOUND_LEN", True),
    "LIMIT_LEG_REPORT_LEN":          ("LIMIT_LEG_REPORT_LEN", True),
    "LIMITS_FOUND_REPORT_LEN":       ("LIMITS_FOUND_REPORT_LEN", True),
    "LIMITS_FOUND_TRAVEL_LEN":       ("LIMITS_FOUND_TRAVEL_LEN", True),
    "LIMIT_FIND_OK":                 ("LIMIT_FIND_OK", True),
    "LIMIT_FIND_NO_STALL":           ("LIMIT_FIND_NO_STALL", True),
    "LIMIT_FIND_STRAYS":             ("LIMIT_FIND_STRAYS", True),
    "LIMIT_FIND_UNSURE":             ("LIMIT_FIND_UNSURE", True),
    "LIMIT_FIND_NO_ROOM":            ("LIMIT_FIND_NO_ROOM", True),
    "LIMIT_FIND_STOPPED":            ("LIMIT_FIND_STOPPED", True),
    # Every run at an end stop, for the PC's log.
    "LIMIT_RUN_FAR":                 ("LIMIT_RUN_FAR", True),
    "LIMIT_RUN_HOMING":              ("LIMIT_RUN_HOMING", True),
    "LIMIT_RUN_PULSE":               ("LIMIT_RUN_PULSE", True),
    "LIMIT_RUN_LEVEL_ONLY":          ("LIMIT_RUN_LEVEL_ONLY", True),
    "LIMIT_RUN_SLOW_READS":          ("LIMIT_RUN_SLOW_READS", True),
    "LIMIT_PULSE_MIN_US":            ("LIMIT_PULSE_MIN_US", True),
    "LIMIT_RUN_LEN":                 ("LIMIT_RUN_LEN", True),
    "LIMIT_RUN_TRACE_MAX":           ("LIMIT_RUN_TRACE_MAX", True),
    # The find speeds: the mount holds a number to its range, and the app offers it.
    "CONFIG_REPORT_FIND_SPEED_LEN":  ("CONFIG_REPORT_FIND_SPEED_LEN", True),
    "FIND_SPEED_SLIDER_DEFAULT":     ("FIND_SPEED_SLIDER_DEFAULT", True),
    "FIND_SPEED_SLIDER_MIN":         ("FIND_SPEED_SLIDER_MIN", True),
    "FIND_SPEED_SLIDER_MAX":         ("FIND_SPEED_SLIDER_MAX", True),
    "FIND_SPEED_ZOOM_DEFAULT":       ("FIND_SPEED_ZOOM_DEFAULT", True),
    "FIND_SPEED_ZOOM_MIN":           ("FIND_SPEED_ZOOM_MIN", True),
    "FIND_SPEED_ZOOM_MAX":           ("FIND_SPEED_ZOOM_MAX", True),
    "STALL_THRESHOLD_SLIDER_DEFAULT": ("STALL_THRESHOLD_SLIDER_DEFAULT", True),
    "STALL_THRESHOLD_ZOOM_DEFAULT":  ("STALL_THRESHOLD_ZOOM_DEFAULT", True),
    "LIMIT_LEG_NOT_RUN":             ("LIMIT_LEG_NOT_RUN", True),
    "LIMIT_LEG_STALL":               ("LIMIT_LEG_STALL", True),
    "LIMIT_LEG_CAP":                 ("LIMIT_LEG_CAP", True),
    "LIMIT_LEG_TIMEOUT":             ("LIMIT_LEG_TIMEOUT", True),
    "LIMIT_SG_NONE":                 ("LIMIT_SG_NONE", True),
    # A subject's sighting miss, on the SOLVED prompt: the Teensy writes it, the
    # PC logs it.
    "SUBJECT_MISS_PAYLOAD_LEN":      ("SUBJECT_MISS_PAYLOAD_LEN", True),
    "SUBJECT_MISS_APPLIED":          ("SUBJECT_MISS_APPLIED", True),
    "SUBJECT_MISS_TOO_BIG":          ("SUBJECT_MISS_TOO_BIG", True),
    "SUBJECT_MISS_BESIDE_RAIL":      ("SUBJECT_MISS_BESIDE_RAIL", True),
    # ...and all it was worked out from, with a third aim; and which aim a prompt
    # is about, and where.
    "SUBJECT_SOLVED_PAYLOAD_LEN":    ("SUBJECT_SOLVED_PAYLOAD_LEN", True),
    "SUBJECT_MISS_THREE_AIMS":       ("SUBJECT_MISS_THREE_AIMS", True),
    "SUBJECT_MISS_THIRD_UNFIT":      ("SUBJECT_MISS_THIRD_UNFIT", True),
    "CALIB_PROMPT_PAYLOAD_LEN":      ("CALIB_PROMPT_PAYLOAD_LEN", True),
    "CALIB_AIM_SECOND":              ("CALIB_AIM_SECOND", True),
    "CALIB_AIM_THIRD":               ("CALIB_AIM_THIRD", True),
    "CALIB_IN_THE_MIDDLE":           ("CALIB_IN_THE_MIDDLE", True),
    "CALIB_AT_AN_END":               ("CALIB_AT_AN_END", True),
    # The mount's runs, in the byte its bridge appends to STATUS.
    "STATUS_RUN_BYTE":               ("STATUS_RUN_BYTE", True),
    "STATUS_RUN_POSITIONS":          ("STATUS_RUN_POSITIONS", True),
    "STATUS_RUN_LOOK_AT":            ("STATUS_RUN_LOOK_AT", True),
}

# C enum members that are C-side only (none currently).  Add here if a value
# genuinely must not exist in Python.
PYTHON_EXEMPT: set[str] = set()


def check_python(canon: dict[str, int]):
    print("\n[python] pc_app/comms/protocol.py vs shared/protocol.h")
    sys.path.insert(0, str(PC_APP))
    try:
        import comms.protocol as pyproto  # noqa: E402
    except Exception as e:
        fail(f"cannot import pc_app/comms/protocol.py: {e}")
        return None

    for prefix, enum_name in ENUM_MAP:
        pyenum = getattr(pyproto, enum_name, None)
        if pyenum is None:
            fail(f"Python enum {enum_name} missing")
            continue
        members = {m.name: int(m.value) for m in pyenum}
        n_checked = 0
        for cname, cval in canon.items():
            if not cname.startswith(prefix) or cname in PYTHON_EXEMPT:
                continue
            # scalar #defines that share a prefix with enums (e.g. STATE_REPORT_
            # PAYLOAD_LEN) are handled by SCALAR_MAP, not here
            if cname in SCALAR_MAP:
                continue
            pyname = cname[len(prefix):]
            n_checked += 1
            if pyname not in members:
                fail(f"{enum_name}.{pyname} missing (C {cname} = 0x{cval:02X})")
            elif members[pyname] != cval:
                fail(f"{enum_name}.{pyname} = 0x{members[pyname]:02X} "
                     f"but C {cname} = 0x{cval:02X}")
        # extras in Python that the C header doesn't know
        cnames = {n[len(prefix):] for n in canon
                  if n.startswith(prefix) and n not in SCALAR_MAP}
        for extra in sorted(set(members) - cnames):
            warn(f"{enum_name}.{extra} exists in Python but not in C header")
        ok(f"{enum_name}: {n_checked} members checked")

    for cname, (pyname, required) in SCALAR_MAP.items():
        if cname not in canon:
            warn(f"C header missing scalar {cname} (expected by checker)")
            continue
        pyval = getattr(pyproto, pyname, None)
        if pyval is None:
            if required:
                fail(f"protocol.py missing {pyname} (C {cname} = {canon[cname]})")
        elif int(pyval) != canon[cname]:
            fail(f"protocol.py {pyname} = {pyval} but C {cname} = {canon[cname]}")
    ok(f"scalar constants checked")
    return pyproto


# ---------------------------------------------------------------------------
# Check 2: JS mirror (constants embedded in web_app.h)
# ---------------------------------------------------------------------------

def check_js(canon: dict[str, int]):
    print("\n[js] firmware/shared/web_app.h vs shared/protocol.h")
    text = WEB_APP_H.read_text(encoding="utf-8", errors="replace")
    n_checked = 0
    for m in re.finditer(r"^\s*const\s+([A-Z][A-Z0-9_]*)\s*=\s*"
                         r"(0x[0-9A-Fa-f]+|\d+)\s*;", text, re.MULTILINE):
        name, val = m.group(1), int(m.group(2), 0)
        if name in canon:
            n_checked += 1
            if canon[name] != val:
                fail(f"JS {name} = 0x{val:02X} but C header says 0x{canon[name]:02X}")
    ok(f"{n_checked} JS constants matched against canonical names")


# ---------------------------------------------------------------------------
# Check 3: Teensy header must be a shim
# ---------------------------------------------------------------------------

def check_teensy_shim():
    print("\n[teensy] firmware/teensy41_mount/protocol.h must be a shim")
    text = TEENSY_H.read_text(encoding="utf-8", errors="replace")
    if '#include "../shared/protocol.h"' not in text:
        fail("teensy41_mount/protocol.h does not include ../shared/protocol.h")
        return
    # Any enum/struct/#define of protocol values means it's drifted back into a copy.
    stripped = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    stripped = re.sub(r"^\s*//.*$", "", stripped, flags=re.MULTILINE)
    if re.search(r"\b(typedef\s+enum|typedef\s+struct|#define\s+CMD_|#define\s+FLAG_)",
                 stripped):
        fail("teensy41_mount/protocol.h contains protocol definitions — it must "
             "stay a one-line shim including ../shared/protocol.h")
    else:
        ok("shim only — no local protocol definitions")


# ---------------------------------------------------------------------------
# Check 4: cross-language golden vectors
# ---------------------------------------------------------------------------

# name → (mount_id, seq, cmd_value, payload_builder)
def golden_cases(pyproto) -> dict[str, tuple[int, int, int, bytes]]:
    Cmd = pyproto.Cmd
    return {
        "empty_get_state": (0x00, 0x0000, Cmd.GET_STATE, b""),
        "calib_prompt":    (3, 0xBEEF, Cmd.CALIB_PROMPT, bytes([0x05])),
        "status_10b":      (5, 0x1234, Cmd.STATUS,
                            struct.pack(">BBBBHHBB", 7, 0xA5, 2, 3,
                                        0x03FF, 0x0001, 0xFF, 0x07)),
        "ack":             (2, 0x0102, Cmd.ACK, struct.pack(">H", 0x0304)),
        "nack_no_ref":     (4, 0x0505, Cmd.NACK, struct.pack(">HB", 0x0607, 0x06)),
        "subject_list_232b": (1, 0xFFFF, Cmd.SUBJECT_LIST,
                              bytes(i & 0xFF for i in range(232))),
        "look_at_status_floats": (3, 42, Cmd.LOOK_AT_STATUS,
                                  struct.pack(">fffBB", 123.456, -45.5, 12.25,
                                              2, 0x60)),
        "health_24b": (0xFE, 7, Cmd.HEALTH,
                       struct.pack(">BBIIIHHbBI", 1, 3, 15000, 114688, 98304,
                                   12, 3, -58, 0x01, 2)),
        "position_17b": (4, 99, Cmd.POSITION,
                         struct.pack(">fffiB", -12.5, 3.25, 456.75, -2048, 0x05)),
        "health_bridge_tail": (2, 0x0203, Cmd.HEALTH,
                               struct.pack(">BBIIIHHbBI", 1, 1, 36000, 8400000,
                                           8390000, 10, 3, -33, 0x02, 0x07010010)
                               + struct.pack(">IIIHHHHHHHHHHHH", 142000, 118000, 0xF00D,
                                             2, 0x04D2, 12288, 3, 87, 0x0102,
                                             0x0B0C, 41, 0xFFFF, 0x0D0E, 0x0E0F, 5)
                               + struct.pack(">HHHHH", 0x1112, 9, 0xFFFF,
                                             pyproto.CAM_FAIL_ATT_BASE + 0x0E, 0x0313)),
        "mount_event_nomem": (1, 0x0A0B, Cmd.MOUNT_EVENT,
                              bytes([pyproto.MOUNT_EVENT_NOMEM_REBOOT, 0x00, 0x03,
                                     0x00, 0x01, 0x00, 0x02, 0x00, 0x03, 0x00,
                                     0xC2, 0x30, 0x67, 0x00])
                              + struct.pack(">IIHHHHHIIIBBHBBBHHH",
                                            0x01020304, 0x0A0B0C0D, 0xFFFF, 110,
                                            2100, 1, 0, 41234, 38000, 30100, 1, 6,
                                            10, 1,
                                            pyproto.MOUNT_NOMEM_BLE_LINKED
                                            | pyproto.MOUNT_NOMEM_BLE_BONDED,
                                            int(Cmd.STATUS), 0, 4, 18)
                              + struct.pack(">BBHHHHHII",
                                            pyproto.MOUNT_NOMEM_STEP_BLE_PAUSED
                                            | pyproto.MOUNT_NOMEM_STEP_SCAN_FREED
                                            | pyproto.MOUNT_NOMEM_STEP_RESERVE,
                                            pyproto.MOUNT_NOMEM_BLE_SCANNING,
                                            0, 204, 1000, 0x0BBC, 12288,
                                            0x0001B8A0, 0x0001E8C0)),
        "mount_event_link_run": (2, 0x0C0D, Cmd.MOUNT_EVENT,
                                 bytes([pyproto.MOUNT_EVENT_LINK_RUN, 0x00, 0x2F, 0x00,
                                        0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
                                        0x00, 0x00])
                                 + struct.pack(">IIHHHHHHHHHHHHBBBBBBBBHbbbbI",
                                               0x00010203, 0x00012345, 45, 0x0102, 100,
                                               0xFFFF, 1, 6650, 300, 2, 450, 1650,
                                               pyproto.MOUNT_LINK_T_NEVER, 0xFFFE,
                                               2, 1, 6, 11, 6,
                                               pyproto.MOUNT_NOMEM_BLE_LINKED
                                               | pyproto.MOUNT_NOMEM_BLE_BONDED,
                                               pyproto.MOUNT_NOMEM_BLE_SCANNING
                                               | pyproto.MOUNT_NOMEM_BLE_BONDED,
                                               1, 0xABCD, -46, -92, -45, -128,
                                               0x0000EE48)),
        "mount_event_nomem_v2": (3, 0x1011, Cmd.MOUNT_EVENT,
                                 bytes([pyproto.MOUNT_EVENT_NOMEM_REBOOT] + [0] * 13)
                                 + bytes(pyproto.MOUNT_EVENT_NOMEM_SNAP_LEN
                                         + pyproto.MOUNT_EVENT_NOMEM_LADDER_LEN)
                                 + struct.pack(">IIBiIBIHHHBB", 0x00A1B2C3, 0x00A1B000,
                                               pyproto.MOUNT_SCAN_SILENT, -1, 0x00A1B100, 1,
                                               0x00A1D000, 0x0007, 0x0009, 0x000B, 26, 1)
                                 + struct.pack(">BBI", pyproto.MOUNT_WEV_SCAN_DONE, 102,
                                               0x00A1D100)
                                 + bytes(6 * (pyproto.MOUNT_LINK_WEV_SLOTS - 1))),
        "mount_event_link_v2": (5, 0x0E0F, Cmd.MOUNT_EVENT,
                                bytes([pyproto.MOUNT_EVENT_LINK_RUN] + [0] * 13)
                                + struct.pack(">IIHHHHHHHHHHHHBBBBBBBBHbbbbI",
                                              7, 5700, 36, *([0] * 25))
                                + struct.pack(">IIBiIBIHHHBB", 0x00061A80, 0x00061A10,
                                              pyproto.MOUNT_SCAN_SILENT, -3, 0x00061A20, 1,
                                              0, 0x0102, 0x0304, 0x0506, 9,
                                              pyproto.MOUNT_LINK_WEV_SLOTS)
                                + b"".join(struct.pack(">BBI", c, r, m) for c, r, m in (
                                    (pyproto.MOUNT_WEV_SCAN_DONE, 102, 0x00061000),
                                    (pyproto.MOUNT_WEV_STA_START, 110, 0x00061100),
                                    (pyproto.MOUNT_WEV_STA_DISCONNECTED, 113, 0x00061200),
                                    (pyproto.MOUNT_WEV_OTHER, 140, 0x00061300),
                                    (pyproto.MOUNT_WEV_SCAN_DONE, 102, 0x00062000)))),
        "limits_found_report": (2, 0x2122, Cmd.LIMITS_FOUND,
                                struct.pack(">Bii", 3, -9200, -400)
                                + struct.pack(">BH", 105, 6400)
                                + struct.pack(">BIHHH", pyproto.LIMIT_LEG_STALL,
                                              0x00012345, 61, 0x0102, 42)
                                + struct.pack(">BIHHH", pyproto.LIMIT_LEG_CAP,
                                              38400, pyproto.LIMIT_SG_NONE, 40, 42)
                                + struct.pack(">BHBBBBHHH", pyproto.LIMIT_FIND_UNSURE, 3200,
                                              4, 19, 3, 2, 0x0203, 0x0405, 0x0607)),
        "find_run": (1, 0x2324, Cmd.FIND_RUN,
                     struct.pack(">BBBBBBHHiiiiiHIIHHHHi", 3, 7,
                                 pyproto.LIMIT_RUN_FAR | pyproto.LIMIT_RUN_PULSE,
                                 pyproto.LF_RUN_LATE, pyproto.LIMIT_LEG_STALL, 2, 3200, 24,
                                 -1500, 0x00012345, 18122, 18130, -640, 3, 0x00010203, 512, 9,
                                 pyproto.LIMIT_SG_NONE, 61, 0x0102, -32)
                     + bytes((i + 76) & 0xFF for i in range(180))),
        "calib_solved_miss": (5, 0x3132, Cmd.CALIB_PROMPT,
                              struct.pack(">Bhhhh", int(pyproto.CalibPrompt.SOLVED),
                                          13, -45, -150, 299)
                              + bytes([7, pyproto.SUBJECT_MISS_APPLIED])),
        "calib_step": (5, 0x3334, Cmd.CALIB_PROMPT,
                       bytes([int(pyproto.CalibPrompt.WAIT_SET_B), pyproto.CALIB_AIM_THIRD,
                              pyproto.CALIB_AT_AN_END])),
        "calib_solved": (5, 0x3536, Cmd.CALIB_PROMPT,
                         struct.pack(">BhhhhBB", int(pyproto.CalibPrompt.SOLVED), 1, -2, 3, -4, 6,
                                     pyproto.SUBJECT_MISS_APPLIED | pyproto.SUBJECT_MISS_THREE_AIMS)
                         + struct.pack(">6h3f6h", 5, -6, -170, 40, 247, 70, 5.25, 1265.5, -637.75,
                                       4526, 2799, -6422, 1898, -2317, 3617)),
    }


CRC_VECTORS = [b"", b"\x00", b"123456789"]


def find_cxx() -> str | None:
    for c in ("c++", "clang++", "g++"):
        if shutil.which(c):
            return c
    return None


def check_golden(pyproto):
    print("\n[golden] cross-language wire-format test (C ↔ Python)")
    cxx = find_cxx()
    if cxx is None:
        warn("no C++ compiler found — golden vectors SKIPPED "
             "(constants were still checked)")
        return

    with tempfile.TemporaryDirectory() as td:
        exe = str(Path(td) / "golden")
        r = subprocess.run([cxx, "-std=gnu++17", "-O1", "-o", exe, str(GOLDEN_C)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            fail(f"golden harness failed to compile:\n{r.stderr.strip()[:800]}")
            return
        ok(f"harness compiled with {cxx} (includes the real shared/protocol.h)")

        # ── emit: C builds packets, Python must build identical bytes ───────
        r = subprocess.run([exe, "emit"], capture_output=True, text=True)
        if r.returncode != 0:
            fail("golden harness 'emit' failed to run")
            return
        c_pkts: dict[str, bytes] = {}
        c_crcs: list[tuple[bytes, int]] = []
        for line in r.stdout.splitlines():
            parts = line.split()
            if parts[0] == "CRC":
                data = b"" if parts[1] == "-" else bytes.fromhex(parts[1])
                c_crcs.append((data, int(parts[2], 16)))
            elif parts[0] == "PKT":
                c_pkts[parts[1]] = bytes.fromhex(parts[2])

        # CRC vectors (includes the classic CCITT-FALSE check value 0x29B1)
        for data, c_val in c_crcs:
            py_val = pyproto.crc16(data)
            if py_val != c_val:
                fail(f"crc16({data!r}): C=0x{c_val:04X} Python=0x{py_val:04X}")
        if pyproto.crc16(b"123456789") != 0x29B1:
            fail("Python crc16 known-answer test failed (expected 0x29B1)")
        ok(f"{len(c_crcs)} CRC vectors match (incl. known-answer 0x29B1)")

        cases = golden_cases(pyproto)
        if set(cases) != set(c_pkts):
            fail(f"case tables differ: python={sorted(cases)} c={sorted(c_pkts)}")
            return

        for name, (mount, seq, cmd, payload) in cases.items():
            py_bytes = pyproto.build_packet(mount, cmd, payload, seq=seq)
            if py_bytes != c_pkts[name]:
                fail(f"build mismatch [{name}]:\n"
                     f"      C:  {c_pkts[name].hex()}\n"
                     f"      Py: {py_bytes.hex()}")
        ok(f"{len(cases)} packets built identically by C and Python")

        # Python must parse every C-built packet back to the same fields
        for name, (mount, seq, cmd, payload) in cases.items():
            reader = pyproto.PacketReader()
            reader.feed(c_pkts[name])
            pkts = reader.packets()
            if len(pkts) != 1:
                fail(f"Python failed to parse C packet [{name}]")
                continue
            p = pkts[0]
            if (p.mount_id, p.seq, int(p.cmd), p.payload) != (mount, seq, int(cmd), payload):
                fail(f"Python parse fields differ for [{name}]")
        ok("Python parses all C-built packets back to identical fields")

        # Semantic decoders on C-built payloads
        st = pyproto.decode_status(cases["status_10b"][3])
        if (int(st.state) != 7 or st.flags != 0xA5 or st.active_pt_preset != 2
                or st.slot_occupied_mask != 0x03FF or st.slot_at_mask != 0x0001
                or st.target_slot != 0xFF or st.active_la_subject != 0x07):
            fail("decode_status() gave wrong fields for the C-built STATUS "
                 "(is MountState missing a value?)")
        las = pyproto.decode_look_at_status(cases["look_at_status_floats"][3])
        if (abs(las.slider_pos_mm - 123.456) > 1e-3 or las.pan_deg != -45.5
                or las.tilt_deg != 12.25 or las.subject_id != 2 or las.flags != 0x60):
            fail("decode_look_at_status() float fields differ from C-built payload")
        hh = pyproto.decode_health(c_pkts["health_24b"][7:-2])
        if (hh.node_type != 1 or hh.uptime_s != 15000 or hh.free_heap != 114688
                or hh.min_free_heap != 98304 or hh.loop_max_ms != 12
                or hh.tx_fail != 3 or hh.rssi != -58 or not hh.anomaly
                or hh.node_u32 != 2):
            fail("decode_health() fields differ from the C-built HEALTH payload")
        pp = pyproto.decode_position(c_pkts["position_17b"][7:-2])
        if (pp.pan_deg != -12.5 or pp.tilt_deg != 3.25 or pp.slider_mm != 456.75
                or pp.zoom_steps != -2048 or pp.moving_mask != 0x05
                or not pp.axis_moving(pyproto.Axis.PAN) or not pp.any_moving):
            fail("decode_position() fields differ from the C-built POSITION payload")
        ok("semantic decoders (STATUS, LOOK_AT_STATUS, HEALTH, POSITION) verified on C bytes")

        # The bridge tail and the NO_MEM snapshot, decoded from C-built bytes.
        # A 24-byte health must still decode with no tail at all.
        if hh.iram_free is not None:
            fail("decode_health() invented a bridge tail on a 24-byte payload")
        ht = pyproto.decode_health(c_pkts["health_bridge_tail"][7:-2])
        if (ht.uptime_s != 36000 or ht.node_u32 != 0x07010010
                or (ht.iram_free, ht.iram_min, ht.iram_largest,
                    ht.nomem_healed, ht.nomem_healed_max_ms, ht.reserve_held,
                    ht.nomem_cured, ht.scan_devices, ht.scan_freed_kb)
                != (142000, 118000, 0xF00D, 2, 0x04D2, 12288, 3, 87, 0x0102)):
            fail("decode_health() misread the C-built bridge tail")
        if ((ht.hb_sent, ht.hb_stale, ht.hb_stale_busy, ht.probe_stale)
                != (0x0B0C, 41, 0xFFFF, 0x0D0E)):
            fail("decode_health() misread the heartbeat counts in the C-built tail")
        if (ht.pace_waited, ht.pace_deepest) != (0x0E0F, 5):
            fail("decode_health() misread the pacing counts in the C-built tail")
        if ((ht.cam_sent, ht.cam_replaced, ht.cam_failed, ht.cam_fail_code,
             ht.cam_slowest_ms) != (0x1112, 9, 0xFFFF, 0x10E, 0x0313)):
            fail("decode_health() misread the camera-command counts in the C-built tail")
        # The pacing firmware (36 bytes), every mount until the camera queue
        # ships, keeps its pacing and gains no camera counts.
        h36 = pyproto.decode_health(c_pkts["health_bridge_tail"][7:-2][:24 + 36])
        if h36.pace_deepest != 5 or h36.cam_sent is not None:
            fail("decode_health() mishandles the 36-byte tail of the pacing firmware")
        # The heartbeats' firmware (32 bytes), every mount until pacing ships,
        # keeps its fields and gains no pacing.
        h32 = pyproto.decode_health(c_pkts["health_bridge_tail"][7:-2][:24 + 32])
        if h32.probe_stale != 0x0D0E or h32.pace_deepest is not None:
            fail("decode_health() mishandles the 32-byte tail of the heartbeats' firmware")
        # A tail from 466477d (16 bytes) must still read its fields, and none
        # of the ladder's.
        h16 = pyproto.decode_health(c_pkts["health_bridge_tail"][7:-2][:24 + 16])
        if h16.iram_free != 142000 or h16.reserve_held is not None:
            fail("decode_health() mishandles the 16-byte tail of the older firmware")
        # And one from the ladder's firmware (24 bytes) — every mount on the rig
        # until the heartbeat counts ship — keeps its fields and gains none.
        h24 = pyproto.decode_health(c_pkts["health_bridge_tail"][7:-2][:24 + 24])
        if (h24.reserve_held, h24.nomem_cured, h24.scan_devices,
                h24.scan_freed_kb) != (12288, 3, 87, 0x0102) or h24.hb_sent is not None:
            fail("decode_health() mishandles the 24-byte tail of the ladder's firmware")
        ev = c_pkts["mount_event_nomem"][7:-2]
        if len(ev) != pyproto.MOUNT_EVENT_NOMEM_PAYLOAD_LEN or ev[0] != 4:
            fail("the C-built NO_MEM event is not the length or kind Python expects")
        sn = pyproto.decode_mount_nomem_snapshot(ev[pyproto.MOUNT_EVENT_PAYLOAD_LEN:])
        if ((sn.uptime_s, sn.accepted, sn.since_cb_ms, sn.since_ok_ms, sn.since_rx_ms,
             sn.in_flight, sn.leak_floor, sn.iram_free, sn.iram_min, sn.iram_largest,
             sn.chan_now, sn.chan_hub, sn.loop_max_ms, sn.loop_section, sn.ble,
             sn.first_cmd, sn.cb_during, sn.rx_during, sn.refused_during)
                != (0x01020304, 0x0A0B0C0D, 0xFFFF, 110, 2100, 1, 0, 41234, 38000,
                    30100, 1, 6, 10, 1, 0x0C, int(pyproto.Cmd.STATUS), 0, 4, 18)):
            fail("decode_mount_nomem_snapshot() misread the C-built snapshot")
        ld = pyproto.decode_mount_nomem_ladder(
            ev[pyproto.MOUNT_EVENT_PAYLOAD_LEN + pyproto.MOUNT_EVENT_NOMEM_SNAP_LEN:])
        if ((ld.steps, ld.ble_stopped, ld.t_pause_ms, ld.t_free_ms, ld.t_reserve_ms,
             ld.t_end_ms, ld.reserve_bytes, ld.iram_after_free, ld.iram_after_reserve)
                != (0x07, 0x01, 0, 204, 1000, 0x0BBC, 12288, 0x0001B8A0, 0x0001E8C0)):
            fail("decode_mount_nomem_ladder() misread the C-built ladder")
        ok("bridge health tail, NO_MEM snapshot and ladder verified on C bytes")
        ev = c_pkts["mount_event_link_run"][7:-2]
        if (len(ev) != pyproto.MOUNT_EVENT_LINK_PAYLOAD_LEN
                or ev[0] != pyproto.MOUNT_EVENT_LINK_RUN):
            fail("the C-built link-run event is not the length or kind Python expects")
        lr = pyproto.decode_mount_link_run(ev[pyproto.MOUNT_EVENT_PAYLOAD_LEN:])
        if ((lr.uptime_s, lr.dur_ms, lr.fails, lr.refused, lr.since_ok_ms, lr.since_rx_ms,
             lr.rx_during, lr.t_first_rx, lr.max_cb_gap_ms, lr.in_flight, lr.t_refresh,
             lr.t_reinit, lr.t_wifi, lr.t_scan, lr.n_refresh, lr.n_reinit, lr.chan_start,
             lr.chan_end, lr.chan_hub, lr.ble_start, lr.ble_end, lr.ble_drops,
             lr.cam_notifies, lr.rssi_before, lr.noise_before, lr.rssi_first,
             lr.noise_first, lr.iram_free)
                != (0x00010203, 0x00012345, 45, 0x0102, 100, 0xFFFF, 1, 6650, 300, 2,
                    450, 1650, 0xFFFF, 0xFFFE, 2, 1, 6, 11, 6, 0x0C, 0x09, 1, 0xABCD,
                    -46, -92, -45, -128, 0x0000EE48)):
            fail("decode_mount_link_run() misread the C-built link run")
        ok("link-run event verified on C bytes")
        ev = c_pkts["mount_event_link_v2"][7:-2]
        if len(ev) != pyproto.MOUNT_EVENT_LINK_PAYLOAD_LEN_V2:
            fail("the C-built link-run v2 event is not the length Python expects")
        rd = pyproto.decode_mount_link_radio(ev[pyproto.MOUNT_EVENT_LINK_PAYLOAD_LEN:])
        if ((rd.first_fail_ms, rd.scan_ms, rd.scan_why, rd.scan_silence_ms, rd.off_ms,
             rd.off_chan, rd.back_ms, rd.scans, rd.scans_done, rd.offs, rd.scan_aps,
             rd.events)
                != (0x00061A80, 0x00061A10, 2, -3, 0x00061A20, 1, 0, 0x0102, 0x0304,
                    0x0506, 9, [(1, 102, 0x00061000), (2, 110, 0x00061100),
                                (5, 113, 0x00061200), (0, 140, 0x00061300),
                                (1, 102, 0x00062000)])):
            fail("decode_mount_link_radio() misread the C-built radio tail")
        ok("link-run radio tail verified on C bytes")
        ev = c_pkts["mount_event_nomem_v2"][7:-2]
        if len(ev) != pyproto.MOUNT_EVENT_NOMEM_PAYLOAD_LEN_V2:
            fail("the C-built stall event v2 is not the length Python expects")
        sr = pyproto.decode_mount_link_radio(ev[pyproto.MOUNT_EVENT_NOMEM_PAYLOAD_LEN:])
        if ((sr.first_fail_ms, sr.scan_ms, sr.scan_why, sr.scan_silence_ms, sr.off_ms,
             sr.off_chan, sr.back_ms, sr.scans, sr.scans_done, sr.offs, sr.scan_aps,
             sr.events)
                != (0x00A1B2C3, 0x00A1B000, 2, -1, 0x00A1B100, 1, 0x00A1D000, 7, 9, 11,
                    26, [(1, 102, 0x00A1D100)])):
            fail("the radio tail after a C-built stall event was misread")
        ok("stall event v2 radio tail verified on C bytes")

        # A limit find's readings: the C-built message decodes to every field,
        # the 0xFFFF "no sample" arrives as None, and the same first 9 bytes on
        # their own (older firmware) decode with no readings at all.  The first 34,
        # from firmware before a find touched every stop twice, have no result.
        lp = c_pkts["limits_found_report"][7:-2]
        if len(lp) != pyproto.LIMITS_FOUND_TRAVEL_LEN:
            fail("the C-built LIMITS_FOUND with readings is not the length Python expects")
        lf = pyproto.decode_limits_found(lp)
        rp = lf.report
        legs = [] if rp is None else [(g.outcome, g.travelled, g.sg_lowest, g.sg_last, g.trip)
                                      for g in rp.legs]
        if ((int(lf.axis), lf.min_steps, lf.max_steps) != (3, -9200, -400) or rp is None
                or (rp.threshold, rp.usteps_per_turn) != (105, 6400)
                or legs != [(pyproto.LIMIT_LEG_STALL, 0x00012345, 61, 0x0102, 42),
                            (pyproto.LIMIT_LEG_CAP, 38400, None, 40, 42)]):
            fail("decode_limits_found() misread the C-built readings")
        if rp is not None and ((rp.result, rp.speed, rp.crossings, rp.runs, rp.late, rp.strays,
                                rp.latest, rp.taken_off, rp.spread)
                               != (pyproto.LIMIT_FIND_UNSURE, 3200, 4, 19, 3, 2, 0x0203, 0x0405, 0x0607)):
            fail("decode_limits_found() misread what came of the C-built find")
        if pyproto.decode_limits_found(lp[:pyproto.LIMITS_FOUND_LEN]).report is not None:
            fail("decode_limits_found() invented readings for a 9-byte message")
        before = pyproto.decode_limits_found(lp[:pyproto.LIMITS_FOUND_REPORT_LEN]).report
        if before is None or before.legs != rp.legs or before.result is not None:
            fail("decode_limits_found() mishandles the 34-byte message of older firmware")
        ok("limit-find readings verified on C bytes")
        fr = pyproto.decode_find_run(c_pkts["find_run"][7:-2])
        if ((int(fr.axis), fr.run, fr.far, fr.homing, fr.flags, fr.kind, fr.outcome, fr.crossing,
             fr.speed, fr.trip, fr.start, fr.armed, fr.noticed, fr.stands, fr.past, fr.pulses,
             fr.longest_us, fr.last_us, fr.blips, fr.sg_lowest, fr.sg_mean, fr.sg_lost, fr.trace_from)
                != (3, 7, True, False, 5, pyproto.LF_RUN_LATE, pyproto.LIMIT_LEG_STALL, 2, 3200, 24,
                    -1500, 0x00012345, 18122, 18130, -640, 3, 0x00010203, 512, 9, None, 61, 0x0102, -32)
                or fr.trace != bytes((i + 76) & 0xFF for i in range(pyproto.LIMIT_RUN_TRACE_MAX))):
            fail("decode_find_run() misread the C-built run")
        ok("a run at an end stop verified on C bytes")

        # A subject's sighting miss on SOLVED: hundredths of a degree, rounded
        # to nearest by the C side, read back as degrees; the prompt itself
        # still decodes as SOLVED; and a 1-byte SOLVED carries no miss.
        sp = c_pkts["calib_solved_miss"][7:-2]
        if len(sp) != pyproto.SUBJECT_MISS_PAYLOAD_LEN:
            fail("the C-built SOLVED with a miss is not the length Python expects")
        sm = pyproto.decode_subject_miss(sp)
        if (sm is None or pyproto.decode_calib_prompt(sp) != pyproto.CalibPrompt.SOLVED
                or (sm.pan_a, sm.tilt_a, sm.pan_b, sm.tilt_b, sm.slot, sm.flags)
                != (0.13, -0.45, -1.5, 2.99, 7, pyproto.SUBJECT_MISS_APPLIED)):
            fail("decode_subject_miss() misread the C-built miss")
        if pyproto.decode_subject_miss(sp[:1]) is not None:
            fail("decode_subject_miss() invented a miss for a 1-byte SOLVED")
        if pyproto.decode_subject_solved(sp) is not None or pyproto.decode_calib_step(sp).solved is not None:
            fail("decode_subject_solved() takes the short tail for the long one")
        ok("subject sighting miss verified on C bytes")

        # Which aim the mount asks for, and where; the bare prompt of older firmware
        # is about no third; and all that a SOLVED tells since there is one.
        Prompt = pyproto.CalibPrompt
        st = pyproto.decode_calib_step(c_pkts["calib_step"][7:-2])
        if (st.prompt, st.third, st.at_end, st.solved) != (Prompt.WAIT_SET_B, True, True, None):
            fail("decode_calib_step() misread the C-built step")
        st = pyproto.decode_calib_step(bytes([int(Prompt.WAIT_SET_B)]))
        if (st.prompt, st.third, st.at_end) != (Prompt.WAIT_SET_B, False, False):
            fail("decode_calib_step() makes a third aim of an old prompt")
        sp = c_pkts["calib_solved"][7:-2]
        st = pyproto.decode_calib_step(sp)
        if len(sp) != pyproto.SUBJECT_SOLVED_PAYLOAD_LEN or st.prompt != Prompt.SOLVED or st.third or st.solved is None:
            fail("the C-built SOLVED with all its aims is not read as one")
        s3 = st.solved
        if ((s3.slot, s3.three, s3.third_left_out, s3.square, s3.level, s3.two) != (6, True, False, -1.7, 0.4, (2.47, 0.7))
                or s3.miss != [(0.01, -0.02), (0.03, -0.04), (0.05, -0.06)] or s3.mm != [5.25, 1265.5, -637.75]
                or s3.seen != [(45.26, 27.99), (-64.22, 18.98), (-23.17, 36.17)]):
            fail(f"decode_subject_solved() misread the C-built one: {s3}")
        sm = pyproto.decode_subject_miss(sp)
        if (sm.pan_a, sm.tilt_b, sm.slot, sm.flags) != (0.01, -0.04, 6, s3.flags):
            fail("the long SOLVED does not begin like the short one")
        ok("a subject's third aim verified on C bytes")

        # ── parse: Python builds / mangles packets, C must agree ────────────
        AxisGroup = pyproto.AxisGroup
        status_bytes = c_pkts["status_10b"]
        corrupted = bytearray(status_bytes); corrupted[9] ^= 0xFF  # payload byte, CRC stale
        inputs: list[tuple[str, bytes, bool]] = [   # (label, bytes, expect_ok)
            ("jog",          pyproto.pkt_jog(2, 100, -100, 500, -500), True),
            ("set_preset",   pyproto.pkt_set_active_preset(3, AxisGroup.SLIDER_ZOOM, 4), True),
            ("store_pos",    pyproto.pkt_store_pos(1, 9), True),
            ("start_la",     pyproto.pkt_start_look_at_move(5, 2, 1, 3), True),
            ("resync_junk",  b"\xAA\x00\xFF" + status_bytes, True),
            ("corrupt_crc",  bytes(corrupted), False),
            ("truncated",    status_bytes[:-2], False),
        ]
        stdin_data = "\n".join(x[1].hex() for x in inputs) + "\n"
        r = subprocess.run([exe, "parse"], input=stdin_data,
                           capture_output=True, text=True)
        lines = r.stdout.splitlines()
        if len(lines) != len(inputs):
            fail(f"harness 'parse' returned {len(lines)} lines for {len(inputs)} inputs")
            return
        for (label, raw, expect_ok), line in zip(inputs, lines):
            parts = line.split()
            got_ok = parts[2] == "OK"
            if got_ok != expect_ok:
                fail(f"C parser [{label}]: expected {'OK' if expect_ok else 'REJ'}, "
                     f"got {parts[2]}")
                continue
            # Python must agree with itself AND with C on every accepted packet
            reader = pyproto.PacketReader()
            reader.feed(raw)
            pkts = reader.packets()
            if expect_ok:
                if len(pkts) != 1:
                    fail(f"Python parser [{label}]: expected 1 packet, got {len(pkts)}")
                    continue
                p = pkts[0]
                c_mount, c_seq = int(parts[3]), int(parts[4])
                c_cmd, c_plen  = int(parts[5], 16), int(parts[6])
                c_payload = b"" if parts[7] == "-" else bytes.fromhex(parts[7])
                if (p.mount_id, p.seq, int(p.cmd), len(p.payload), p.payload) != \
                        (c_mount, c_seq, c_cmd, c_plen, c_payload):
                    fail(f"C and Python disagree on parsed fields [{label}]")
            else:
                if pkts:
                    fail(f"Python parser [{label}]: accepted a packet C rejected")
        ok(f"{len(inputs)} parse cases agree in both parsers "
           "(incl. resync, corrupt-CRC reject, truncation)")


# ---------------------------------------------------------------------------

def main() -> int:
    print(f"protocol check — canonical: {C_HEADER.relative_to(REPO)}")
    canon = parse_c_header(C_HEADER.read_text(encoding="utf-8", errors="replace"))
    n_cmds = sum(1 for k in canon if k.startswith("CMD_"))
    print(f"  parsed {len(canon)} canonical names ({n_cmds} commands)")

    pyproto = check_python(canon)
    check_js(canon)
    check_teensy_shim()
    if pyproto is not None:
        check_golden(pyproto)

    print()
    if _failures:
        print(f"FAILED — {len(_failures)} problem(s), {len(_warnings)} warning(s)")
        return 1
    print(f"OK — all protocol sources in sync ({len(_warnings)} warning(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
