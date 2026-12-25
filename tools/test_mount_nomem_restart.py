"""A mount reboots after three seconds of refused sends — and says why.

Every mount wedge on record, 28 to 2026-09-22, was esp_now_send() refusing
with ESP_ERR_ESPNOW_NO_MEM: 165-597 refusals each. Half the log called them
"isolated" and half "one-way", and the split was the ROUTE, not the fault — a
satellite keeps sending its mounts PINGs, a direct mount only hears the PC app,
and the app stops polling a mount that stops answering. All 28 ended in a
reboot. The one-way path first spent 30 s detecting and then tried a WiFi-level
restart that held for 12-13 s and failed, 21 times out of 21.

So the mount now does what the hub has done since 2026-09-12: the first NO_MEM
starts a clock, an accepted send stops it, and refusals spanning
NOMEM_RESTART_MS reboot the chip. And it records the moment of the first
refusal, because the hope is a cure that does NOT need a reboot, and nothing
has ever captured the state that would point at one.

WHAT THIS TEST IS PROTECTING.

  armed ONLY by NO_MEM       NOT_INIT is this mount's own ladder with the stack
                             torn down, NOT_FOUND a peer refresh; rebooting over
                             either would be a new fault, not a cure.
  ended ONLY by acceptance   one frame taken proves the stack is taking frames.
  a SPAN, not an age         refusals at both ends of the three seconds, so one
                             refusal and a quiet spell is not three seconds of
                             anything.
  two cores                  the camera forward sends from the NimBLE task, so
                             the clock is a critical section — and nothing that
                             can wait (the heap walks) runs inside it.
  bounded                    it shares the one-way detector's reboot quota, so a
                             fault a boot does not fix cannot boot-loop a mount.
  the snapshot survives      written to RTC before esp_restart(), sent after.
  it reads, never consumes   ble_cam_health_flags() clears a camera write error;
                             the snapshot must not swallow one the PC app has
                             not been sent.

Run directly, or via tools/run_tests.sh with the rest.
"""
import io
import logging
import os
import pathlib
import re
import struct
import sys
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

INO  = (REPO / "firmware/esp_mount_amoled175/esp_mount_amoled175.ino").read_text()
BLE  = (REPO / "firmware/esp_mount_amoled175/ble_camera.h").read_text()
FLAT = re.sub(r"\s+", " ", INO)


def body(src: str, head: str) -> str:
    """The text of one function, from its signature to its closing brace."""
    s = src[src.index(head):]
    return s[:s.index("\n}\n")]


# ---- 1. what arms the clock, and what ends it --------------------------------
print("1. the clock:")
# The radio call itself: since send pacing (2026-10-11) espnow_tx() only hands
# a send to the queue, and espnow_send_now() is the one place that sends.
tx = body(INO, "static void espnow_send_now(")
assert "if (e == ESP_ERR_ESPNOW_NO_MEM) nomem_note(" in tx, \
    "the clock is not started under an ESP_ERR_ESPNOW_NO_MEM guard in the send\n" \
    "    path. Armed by any refusal, the mount's own reinit (NOT_INIT) or a peer\n" \
    "    refresh (NOT_FOUND) would reboot it."
ok_branch = tx[tx.index("if (e == ESP_OK)"):tx.index("if (e != ESP_OK)")]
assert "nomem_heal()" in ok_branch, \
    "an accepted send does not end the run, so a queue that filled for 50 ms\n" \
    "    and drained would still reboot the mount three seconds later"
assert FLAT.count("_nomem_since_ms = now") == 1 and \
       "_nomem_since_ms = now" in body(INO, "static void nomem_note("), \
    "the clock is started somewhere other than nomem_note()"
# Assignments only — the declaration initialises it to 0 as well.
clears = re.findall(r"(?<!uint32_t )\b_nomem_since_ms = 0;", INO)
assert len(clears) == 1 and \
       "_nomem_since_ms = 0;" in body(INO, "static void nomem_heal("), \
    "the run is ended somewhere other than nomem_heal(), which only the ESP_OK\n" \
    "    branch calls — the property the whole rung rests on"
print("   started on NO_MEM only, ended only by an accepted send  OK")

# ---- 2. two cores ------------------------------------------------------------
print("\n2. the send path runs on both cores:")
for fn in ("static void nomem_note(", "static void nomem_heal("):
    b = body(INO, fn)
    assert "portENTER_CRITICAL(&_nomem_mux)" in b and "portEXIT_CRITICAL(&_nomem_mux)" in b, \
        f"{fn[12:-1]}() touches the clock outside the lock. The camera forward\n" \
        "    sends from the NimBLE task on core 0 while loop() sends from core 1."
    crit = b[b.index("portENTER_CRITICAL"):b.index("portEXIT_CRITICAL")]
    for bad in ("heap_caps_", "Serial.", "nomem_snapshot_take", "esp_wifi_get_channel"):
        assert bad not in crit, \
            f"{fn[12:-1]}() calls {bad} inside the critical section — interrupts are\n" \
            "    off and a spinlock is held, and that call can wait on another lock"
note = body(INO, "static void nomem_note(")
assert note.index("portEXIT_CRITICAL") < note.index("nomem_snapshot_take"), \
    "the snapshot is taken before the lock is released"
assert "if (first) nomem_snapshot_take(" in note, \
    "the snapshot is not limited to the FIRST refusal of a run, so later ones\n" \
    "    overwrite the only picture of how it started"
assert "ble_cam_on_status" in INO and "espnow_tx(buf," in FLAT, \
    "the camera forward no longer sends from its callback — if that has moved\n" \
    "    into loop(), say so here and the lock can be reconsidered"
print("   armed and ended under _nomem_mux, heap walks outside    OK")

# ---- 3. the rung ---------------------------------------------------------------
print("\n3. the rung:")
loop = INO[INO.index("MARK(MSEC_ESPNOW);"):INO.index("MARK(MSEC_WEDGE);")]
rung = loop[loop.index("Refused sends → reboot"):loop.index("One-way transmit wedge")]
assert "NOMEM_RESTART_MS && _cfg_valid && !_setup_active && !_pair_active" in rung, \
    "the rung is not gated on being configured and off the setup and pairing\n" \
    "    screens — pairing stops WiFi on purpose"
assert re.search(r"since \? \(int32_t\)\(last - since\)", rung) and \
       "span >= (int32_t)NOMEM_RESTART_MS" in rung, \
    "the rung does not measure from the first refusal to the LATEST one. From\n" \
    "    the clock's age alone, one refusal followed by a quiet spell would count"
assert "_wedge_reboots < TXWEDGE_MAX_REBOOTS" in rung and "_wedge_reboots++" in rung, \
    "the rung has no reboot quota, so a fault a boot does not fix boot-loops"
i_stash, i_bump, i_rst = (rung.index("nomem_stash_event("), rung.index("wedge_count_bump()"),
                          rung.index("esp_restart()"))
assert i_stash < i_rst and i_bump < i_rst, \
    "esp_restart() runs before the event is stashed or the wedge counted"
assert "portENTER_CRITICAL(&_nomem_mux)" in rung, \
    "the rung reads the clock pair without the lock, so a heal on the other core\n" \
    "    between the two reads can hand it a span that never happened"
assert re.search(r"#ifndef NOMEM_RESTART_MS\s+#define NOMEM_RESTART_MS 3000UL", INO), \
    "NOMEM_RESTART_MS is not a 3 s default that can be overridden — 0 is the\n" \
    "    switch back to exactly the old ladder"
assert loop.index("Refused sends → reboot") < loop.index("One-way transmit wedge"), \
    "the rung sits after the one-way detector, which would reach its WiFi\n" \
    "    restart first"
print("   gated, span-measured, quota-bound, stashes then reboots OK")

# ---- 4. the snapshot ---------------------------------------------------------
print("\n4. the snapshot:")
snap = body(INO, "static void nomem_snapshot_take(")
for what, why in (("MALLOC_CAP_INTERNAL", "internal RAM, which free_heap cannot show"),
                  ("heap_caps_get_largest_free_block", "the largest block — fragmentation"),
                  ("_espnow_cb_last_ms", "when a send last COMPLETED"),
                  ("espnow_in_flight()", "what was outstanding"),
                  ("esp_wifi_get_channel", "whether the channel had moved"),
                  ("ble_cam_activity_bits()", "what BLE was doing")):
    assert what in snap, f"the snapshot does not record {why}"
assert "ble_cam_health_flags" not in snap and "ble_cam_take_cmd_window" not in snap, \
    "the snapshot reads the health report's camera part — taking its window\n" \
    "    would swallow a camera fault the PC app has not been sent"
act = body(BLE, "static uint8_t ble_cam_activity_bits(")
assert "_bc_n_" not in act and "ble_cam_take_cmd_window" not in act, \
    "ble_cam_activity_bits() touches the camera-command window"
sent = body(INO, "static void on_espnow_sent(")
assert sent.index("_espnow_cb_last_ms") < sent.index("if (s == ESP_NOW_SEND_SUCCESS)"), \
    "the completion clock is set on one status only; a FAIL returns the buffer\n" \
    "    too, and 'completing' is what the snapshot is asking about"
assert "_espnow_rx_total = _espnow_rx_total + 1" in body(INO, "static void on_espnow_recv("), \
    "frames received are not counted, so 'was it still hearing' has no answer"
assert re.search(r"RTC_NOINIT_ATTR static uint8_t _evt_snap\[MOUNT_EVENT_NOMEM_SNAP_LEN \+\s*"
                 r"MOUNT_EVENT_NOMEM_LADDER_LEN\]", INO), \
    "the snapshot and ladder are not in RTC memory, so the reboot erases them"
stash = body(INO, "static void nomem_stash_event(")
for need in ("encode_mount_nomem_snapshot(_evt_snap", "_evt_magic   = MOUNT_EVT_MAGIC",
             "_evt_kind    = MOUNT_EVENT_NOMEM_REBOOT"):
    assert need in stash, f"nomem_stash_event() is missing: {need}"
send = FLAT[FLAT.index("if (_evt_pending && hub_ok)"):]
send = send[:send.index("send_to_hub(CMD_MOUNT_EVENT")]
assert ("if (_evt_kind == MOUNT_EVENT_NOMEM_REBOOT)" in send and
        "memcpy(p + MOUNT_EVENT_PAYLOAD_LEN, _evt_snap, sizeof(_evt_snap))" in send and
        "n = MOUNT_EVENT_NOMEM_PAYLOAD_LEN" in send), \
    "the post-reboot event does not carry the snapshot and the ladder"
print("   records RAM, completions, channel, BLE; survives reboot  OK")

# ---- 5. the health tail ----------------------------------------------------------
print("\n5. the health tail:")
health = body(INO, "static void send_health(")
assert "uint8_t p[24 + HEALTH_BRIDGE_TAIL_LEN + HEALTH_FW_LEN]" in health and \
       "encode_health_bridge_tail(p + 24, &t)" in health and \
       "send_to_hub(CMD_HEALTH, p, sizeof(p))" in health, \
    "the bridge's health does not carry the tail after the uniform 24 bytes"
print("   internal RAM and healed runs follow the 24 bytes          OK")

# ---- 6. what the app makes of it ------------------------------------------------
print("\n6. the app:")
from comms import mount_manager as mm
from comms.protocol import (Cmd, MOUNT_EVENT_NOMEM_REBOOT, MOUNT_EVENT_NOMEM_CURED,
                            MOUNT_NOMEM_BLE_LINKED, MOUNT_NOMEM_BLE_BONDED,
                            MOUNT_NOMEM_BLE_SCANNING, MOUNT_NOMEM_STEP_BLE_PAUSED,
                            MOUNT_NOMEM_STEP_SCAN_FREED, MOUNT_NOMEM_STEP_RESERVE,
                            MOUNT_NOMEM_STEP_NO_RESERVE)

MMSRC = (REPO / "pc_app/comms/mount_manager.py").read_text()
branch = MMSRC[MMSRC.index("if kind in (MOUNT_EVENT_NOMEM_REBOOT, MOUNT_EVENT_NOMEM_CURED):"):]
branch = branch[:branch.index("return")]
assert "_nomem_event_text(kind, b, txf, rei, ref, err)" in branch, \
    "the MOUNT_EVENT handler does not route kinds 4 and 5 to the decoder"


def head14(kind=MOUNT_EVENT_NOMEM_REBOOT):
    return bytes([kind, 0, 3, 0, 0, 0, 2, 0, 3, 0, 194, 0x30, 0x67, 0])


def event(cb_during=0, in_flight=1, chan_now=1, chan_hub=1, ble=0, since_cb=0xFFFF,
          kind=MOUNT_EVENT_NOMEM_REBOOT, ladder=None):
    snap = struct.pack(">IIHHHHHIIIBBHBBBHHH", 2196, 21402, since_cb, 110, 2100,
                       in_flight, 0, 41234, 38000, 30100, chan_now, chan_hub, 10, 1,
                       ble, int(Cmd.STATUS), cb_during, 4, 18)
    return head14(kind) + snap + (struct.pack(">BBHHHHHII", *ladder) if ladder else b"")


txf, rei, ref, err = 3, 0, 194, 0x3067
# A 57-byte event is firmware from before the ladder: snapshot, no ladder.
lines = mm._nomem_event_text(MOUNT_EVENT_NOMEM_REBOOT, event(), txf, rei, ref, err)
head, detail = lines[0], lines[-1]
print("   " + head[:110] + "...")
print("   " + detail[:110] + "...")
assert len(lines) == 2, f"a pre-ladder event grew a ladder line: {lines}"
assert "REBOOTED ON REFUSED SENDS" in head, head
assert "NOT ONE completed" in head, \
    f"outstanding sends with no completion in 3 s is not read as the radio\n    stopping: {head}"
for want in ("in flight 1", "iram 40k free", "largest block 29k",
             "refused first: STATUS", "until the reboot: 18 refused, 0 completions, "
             "4 frames heard", "last completion >=65 s before", "worst loop 10 ms in 'teensy'",
             "since boot: txfail 3"):
    assert want in detail, f"missing {want!r} in: {detail}"
assert "CHANNEL MOVED" not in head, "a channel that did not move is reported as moved"


def h(**kw):
    return mm._nomem_event_text(kw.pop("kind", MOUNT_EVENT_NOMEM_REBOOT),
                                event(**kw), txf, rei, ref, err)[0]


# 21402 accepted in 2196 s is ~29 due in the 3 s. A quarter of that or more is
# a queue that is moving; fewer is a radio that has nearly stopped — the first
# real capture had ONE against ~20 due and was misreported as "not stalled".
h2 = h(cb_during=25)
assert "still COMPLETING" in h2 and "~29" in h2 and "NOT ONE" not in h2, h2
h2b = h(cb_during=1)
assert "only 1 send(s) completed" in h2b and "nearly stopped" in h2b, \
    f"one completion in 3 s against ~29 due reads as a working queue: {h2b}"
assert "still COMPLETING" not in h2b, h2b
assert "nothing was outstanding" in h(in_flight=0)
assert "CHANNEL MOVED: radio on 1, hub on 6" in h(chan_now=1, chan_hub=6)
d5 = mm._nomem_event_text(MOUNT_EVENT_NOMEM_REBOOT,
                          event(ble=MOUNT_NOMEM_BLE_SCANNING | MOUNT_NOMEM_BLE_LINKED
                                | MOUNT_NOMEM_BLE_BONDED), txf, rei, ref, err)[-1]
assert "BLE: SCANNING, camera linked" in d5, d5
print("   four verdicts, channel and BLE read correctly           OK")

only = mm._nomem_event_text(MOUNT_EVENT_NOMEM_REBOOT, head14(), txf, rei, ref, err)
assert len(only) == 1 and "(no snapshot in this event)" in only[0], \
    "a 14-byte event of the new kind is not handled — a firmware that sends the\n" \
    "    kind without the snapshot must still log, not throw"
print("   an event without the snapshot still logs               OK")

# The ladder. A cure is named by the step the run ended SOONEST after, with the
# gap printed, because 12 ms after a step and 900 ms after it are not the same
# evidence. A reboot names what was tried and did not work.
ALL3 = MOUNT_NOMEM_STEP_BLE_PAUSED | MOUNT_NOMEM_STEP_SCAN_FREED | MOUNT_NOMEM_STEP_RESERVE
cured = mm._nomem_event_text(
    MOUNT_EVENT_NOMEM_CURED,
    event(kind=MOUNT_EVENT_NOMEM_CURED, cb_during=6,
          ladder=(ALL3, MOUNT_NOMEM_BLE_SCANNING, 0, 204, 1000, 1012, 12288, 48000, 60300)),
    txf, rei, ref, err)
print("   " + cured[0][:110] + "...")
print("   " + cured[1][:110] + "...")
assert len(cured) == 3, f"a cured run is not head, ladder, snapshot: {cured}"
assert cured[0].startswith("NO_MEM ENDED WITHOUT A REBOOT"), cured[0]
assert "1012 ms long, ending 12 ms after the reserve was released" in cured[0], \
    f"the cure is not attributed to the last step before the end: {cured[0]}"
assert "its 1012 ms" in cured[0], \
    f"completions are not judged over the cured run's own length: {cured[0]}"
for want in ("BLE scan stopped at 0 ms", "scan freed at 204 ms (iram 46k)",
             "reserve 12k released at 1000 ms (iram 58k)", "ended at 1012 ms"):
    assert want in cured[1], f"missing {want!r} in: {cured[1]}"
assert "until the end:" in cured[2], cured[2]

reboot = mm._nomem_event_text(
    MOUNT_EVENT_NOMEM_REBOOT,
    event(ladder=(MOUNT_NOMEM_STEP_NO_RESERVE, 0, 0xFFFF, 0xFFFF, 0xFFFF, 3004, 0, 0, 0)),
    txf, rei, ref, err)
assert "the ladder did not end it" in reboot[0], reboot[0]
for want in ("BLE was not scanning or connecting", "no reserve was held", "rebooted at 3004 ms"):
    assert want in reboot[1], f"missing {want!r} in: {reboot[1]}"
print("   a cure names its step and gap; a reboot what failed      OK")

# ---- 7. the health line ----------------------------------------------------------
BUF = io.StringIO()
_h = logging.StreamHandler(BUF); _h.setFormatter(logging.Formatter("%(message)s"))
_lg = logging.getLogger("comms.bridge")
_saved = (_lg.handlers, _lg.level, _lg.propagate)
_lg.handlers, _lg.propagate = [_h], False
_lg.setLevel(logging.INFO)
from comms.bridge import Bridge


class _P:
    cmd = Cmd.HEALTH
    mount_id = 1
    def __init__(self, payload): self.payload = payload


def health(tail: bytes = b""):
    b = Bridge.__new__(Bridge)
    b._diag_lock = threading.Lock(); b._node_uptime = {}; b._sat_names = {}
    b._cam_ble = {}; b._node_state_cur = {}; b._node_state_prev = {}
    b._node_state_written = 0.0; b._node_state_path = None
    BUF.truncate(0); BUF.seek(0)
    b._note_node_health(_P(struct.pack(">BBIIIHHbBI", 1, 1, 36000, 8400000, 8390000,
                                       9, 6, -33, 0, 1 << 4) + tail))
    return BUF.getvalue().strip()


print("\n7. the health line:")
old = health()
assert "iram" not in old and "NO_MEM" not in old, \
    f"a mount without the tail is shown with one: {old}"
new = health(struct.pack(">IIIHH", 142000, 118000, 60000, 0, 0))
assert "iram 138k (min 115k, largest 58k)" in new, new
assert "NO_MEM CLEARED ITSELF" not in new, \
    f"a mount on which no run ever healed claims one did: {new}"
assert "reserve" not in new, f"a 16-byte tail is shown with the ladder's fields: {new}"
healed = health(struct.pack(">IIIHH", 142000, 118000, 1500, 2, 1234))
assert "largest 1.5k" in healed, \
    f"a small block is rounded to a whole k, hiding the buffer-sized difference: {healed}"
assert "NO_MEM CLEARED ITSELF 2 (longest 1234 ms)" in healed, healed
assert new.index("n32 1") < new.index("iram"), \
    "the tail is not appended after the existing fields"
lad = health(struct.pack(">IIIHHHHHH", 142000, 118000, 60000, 0, 0, 12288, 3, 87, 58))
for want in ("reserve 12k", "NO_MEM ENDED BY THE LADDER 3", "last scan heard 87 devices (58k held)"):
    assert want in lad, f"missing {want!r} in: {lad}"
none = health(struct.pack(">IIIHHHHHH", 9800, 400, 5000, 1, 1505, 0, 0, 0, 0))
assert "no reserve" in none and "LADDER" not in none and "last scan" not in none, none
print("   " + lad[lad.index("n32"):])
print("   absent -> silent, present -> iram, the ladder's fields   OK")

_lg.handlers, _lg.level, _lg.propagate = _saved

# ---- 8. the ladder, in the firmware ---------------------------------------------
print("\n8. the ladder:")
step = body(INO, "static void nomem_ladder_step(")
i_pause, i_res = step.index("ble_cam_nomem_pause("), step.index("nomem_reserve_release_into(")
assert i_pause < i_res, "the steps are not in order: BLE, then the reserve"
# The camera scan keeps nothing now (section 9), so a step freeing what a stopped
# scan collected would free nothing — and still be recorded as the cure.
assert "ble_cam_free_scan" not in step and "MOUNT_NOMEM_STEP_SCAN_FREED" not in step, \
    "the ladder still frees the camera scan's results, which the scan no longer\n" \
    "    keeps — a step that did nothing would be credited with ending the run"
assert "age >= NOMEM_RESERVE_AFTER_MS" in step, "the reserve is released at once"
crits = [step[a:step.index("portEXIT_CRITICAL", a)]
         for a in [i for i in range(len(step)) if step.startswith("portENTER_CRITICAL", i)]]
for c in crits:
    for bad in ("ble_cam_", "heap_caps_", "Serial."):
        assert bad not in c, f"the ladder calls {bad} inside the critical section"
rung3 = INO[INO.index("Refused sends → reboot"):]
rung3 = rung3[:rung3.index("One-way transmit wedge")]
assert rung3.index("nomem_ladder_step(") < rung3.index("span >= (int32_t)NOMEM_RESTART_MS"), \
    "the reboot is checked before the ladder has had its turn"

pause = body(BLE, "static uint8_t ble_cam_nomem_pause(")
assert "ble_gap_terminate" not in pause, \
    "the pause drops an established camera link — it is meant to stop a scan or\n" \
    "    an attempt, not disconnect a working camera"
assert "bc_scan_stop()" in pause and "ble_gap_disc_cancel" not in pause, \
    "the pause cancels the scan without bc_scan_stop() — a cancelled discovery sends\n" \
    "    no completion, so bc_scan_done never runs and the mount thinks it is scanning"
poll = body(BLE, "static void ble_cam_poll(")
assert "!busy && !held &&" in poll, "the hold is not honoured when starting a scan"

heal = body(INO, "static void nomem_heal(")
# The expression, not the declaration above it ("bool cured = false;").
cexpr = heal[heal.index("cured = since =="):]
cexpr = cexpr[:cexpr.index(";")]
assert "MOUNT_NOMEM_STEP_RESERVE" in cexpr and "MOUNT_NOMEM_STEP_NO_RESERVE" not in cexpr, \
    "a run in which no reserve was HELD counts as cured by it"
assert "_nomem_cured_due          = true" in heal and "_nomem_cured_snap = _nomem_snap" in heal, \
    "a cured run is not copied out before the next run can overwrite it"
cured_send = body(INO, "static void nomem_send_cured(")
assert "MOUNT_EVENT_NOMEM_CURED" in cured_send and "sizeof(p)" in cured_send, \
    "a cured run is not reported as kind 5 with the full payload"
assert "nomem_send_cured();" in INO[INO.index("if (_evt_pending && hub_ok)"):], \
    "nothing in loop() sends the cured-run report"

tend = body(INO, "static void nomem_reserve_tend(")
for need, why in (("_nomem_since_ms) return", "while a run is open"),
                  ("ble_gap_disc_active()", "while a scan is at its peak"),
                  ("NOMEM_RESERVE_BYTES + NOMEM_RESERVE_MARGIN", "without the margin"),
                  ("NOMEM_RESERVE_RETAKE_MS", "straight after a release"),
                  ("MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA", "from outside the WiFi driver's pool")):
    assert need in tend, f"the reserve can be taken {why}"
print("   BLE, then reserve; outside the lock; no link dropped    OK")

# ---- 9. the scan keeps nothing ------------------------------------------------------
# 2026-09-28, the Foyer: cam5's camera off from 11:39 to 13:42, and every scan
# BLEScan ran held the crowd — 130-210 devices, 40-67 KB of internal RAM — until
# the NO_MEM ladder had run 194 times. Freeing a scan once it ended could not help
# while one ran. The scan is NimBLE's own discovery now and keeps a dozen fixed
# slots; tools/test_ble_scan_no_hoard.py runs it. This is what it must not use.
print("\n9. what the camera scan keeps:")
BLE_CODE = "\n".join(l.split("//")[0] for l in BLE.splitlines())
for gone in ("BLEScan", "BLEAdvertisedDevice", "getScan(", "clearResults", "ble_cam_free_scan"):
    assert gone not in BLE_CODE, \
        f"{gone} is back in ble_camera.h — BLEScan keeps every advertiser it hears"
start = body(BLE, "static bool bc_scan_start(")
assert "ble_gap_disc(" in start and "bc_disc_event" in start, \
    "the camera scan is not NimBLE's own discovery"
ev = "\n".join(l.split("//")[0] for l in body(BLE, "static int bc_disc_event(").splitlines())
for alloc in ("new ", "malloc(", "String", "std::", "BLEAddress"):
    assert alloc not in ev, \
        f"the scan's report handler allocates ({alloc.strip()}) — once for every\n" \
        "    advertiser in the room, which is the hoard this replaced"
assert "t.scan_devices        = _bc_scan_heard;" in INO and \
       "t.scan_freed_kb       = 0;" in INO, \
    "the health report no longer carries the size of the crowd the scan heard, or\n" \
    "    claims a scan that keeps nothing freed something"
print("   no BLEScan, and nothing allocated per report                 OK")

# ---- 10. a camera switched off must not send the mount scanning ------------------
# The foyer test on 2026-09-23: camera off for ten minutes, and the mount
# scanned 5 s in every 20 because its 10 s retry landed inside a 15 s connect
# attempt, NimBLE refused it (EALREADY), and that read as "could not start —
# rescan". Every scan held 127-165 devices; all eight NO_MEM runs came out of
# them.
print("\n10. an absent camera, and a scan's end:")
FLATB = re.sub(r"\s+", " ", BLE)
assert re.search(r"bool busy = _bc_connected \|\| _bc_conn != BLE_HS_CONN_HANDLE_NONE "
                 r"\|\| _bc_scanning \|\| ble_gap_conn_active\(\);", FLATB), \
    "a connection attempt in progress is not busy, so the 10 s retry lands inside\n" \
    "    the 15 s attempt, fails, and drops the camera into a scan"
gap = body(BLE, "static int bc_gap_event(")
fail_blk = gap[gap.index("if (ev->connect.status != 0) {"):]
fail_blk = fail_blk[:fail_blk.index("return 0;")]
assert "_bc_retry_ms = t ? t : 1;" in fail_blk, \
    "a failed attempt does not restart the retry clock, so with the busy fix the\n" \
    "    next attempt is already due and BLE holds the radio back to back"
done = body(BLE, "static void bc_scan_done(")
assert "_bc_scan_heard" in done and \
       done.index("_bc_scan_heard") < done.index("_bc_scan_ready  = true"), \
    "the scan's count is not recorded before the scan is announced as over, so the\n" \
    "    health report can carry the previous scan's"
stop = body(BLE, "static bool bc_scan_stop(")
assert "ble_gap_disc_cancel()" in stop and "bc_scan_done();" in stop, \
    "stopping a scan does not say it is over — a cancelled discovery sends no\n" \
    "    completion, so the mount would believe it was still scanning"
guard = poll[poll.index("if (_bc_scanning && !ble_gap_disc_active() &&"):]
guard = guard[:guard.index(";") + 1]
assert "BC_SCAN_MS + 2000UL" in guard and "bc_scan_done()" in guard, \
    "a scan whose end never came (the host reset under it) leaves the mount\n" \
    "    believing it is scanning, and it never looks for its camera again"
assert poll.index("if (_bc_scanning && !ble_gap_disc_active() &&") < \
       poll.index("if (!busy && !held &&"), \
    "the stuck-scan guard sits behind the retry gate, which a scanning mount never passes"
print("   an attempt in progress is busy; every scan ends, even a lost one  OK")

# ---- 11. a reconnect attempt must leave WiFi the radio ----------------------------
# With cam5's camera off for ten minutes on 2026-09-24, and the mount retrying it
# rather than scanning, the Foyer satellite's sends to cam5 failed 53 times — from
# 20 s after the camera went off to the moment it re-paired — and 7 of 295
# commands were lost. The attempts passed no parameters, so NimBLE listened by
# its own default on a radio WiFi shares.
print("\n11. how a reconnect attempt listens:")
conn = body(BLE, "static bool bc_connect(")
assert "_bc_pair_mode ? nullptr : &cp" in conn, \
    "the connect attempt passes no listening pattern outside pairing, so NimBLE's\n" \
    "    default decides how much of the shared radio BLE takes"
itv = int(re.search(r"#define BC_CONN_SCAN_ITVL_MS\s+(\d+)", BLE).group(1))
win = int(re.search(r"#define BC_CONN_SCAN_WIN_MS\s+(\d+)", BLE).group(1))
assert 0 < win <= itv // 2, \
    f"the attempt listens {win} ms in every {itv} — more than half the radio, the\n" \
    "    condition that cost cam5 7 commands in ten minutes"
assert "cp.scan_itvl           = BLE_GAP_SCAN_ITVL_MS(BC_CONN_SCAN_ITVL_MS);" in conn and \
       "cp.scan_window         = BLE_GAP_SCAN_WIN_MS(BC_CONN_SCAN_WIN_MS);" in conn, \
    "the listening pattern is not built from the two named numbers"
for f, v in (("itvl_min", "BLE_GAP_INITIAL_CONN_ITVL_MIN"), ("itvl_max", "BLE_GAP_INITIAL_CONN_ITVL_MAX"),
             ("latency", "BLE_GAP_INITIAL_CONN_LATENCY"),
             ("supervision_timeout", "BLE_GAP_INITIAL_SUPERVISION_TIMEOUT"),
             ("min_ce_len", "BLE_GAP_INITIAL_CONN_MIN_CE_LEN"),
             ("max_ce_len", "BLE_GAP_INITIAL_CONN_MAX_CE_LEN")):
    assert re.search(rf"cp\.{f}\s*=\s*{v};", conn), \
        f"the connection's own {f} is no longer NimBLE's {v} — the change was meant\n" \
        "    to alter how the camera is FOUND, not how the link behaves once it is"
print(f"   {win} ms in every {itv} outside pairing; the link itself unchanged  OK")

print("\nALL CHECKS PASSED")
