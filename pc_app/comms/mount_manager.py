"""
MountManager — central state and command routing for all 5 mounts.

Responsibilities:
  - Maintain live state (position, connection, motion state) per mount
  - Route outgoing packets through the Bridge
  - Parse incoming STATUS / LIMITS_FOUND / ACK / NACK packets
  - Emit Qt signals for UI updates
  - Heartbeat: ping all mounts every second; mark disconnected if no pong
  - Joystick override: cancel GOTO if joystick moves while mount is MOVING_TO_POS
"""
from __future__ import annotations

import math
import time
import logging
from dataclasses import dataclass, field as dc_field
from typing import Optional, Callable

from PyQt6.QtCore import QObject, pyqtSignal, QTimer

from .protocol import (
    Packet, Cmd, MountState, Axis, AxisGroup,
    decode_status, decode_limits_found, decode_find_run, decode_home_complete,
    decode_ack, decode_nack, decode_pong, NackError,
    decode_state_report, decode_config_report,
    StatusPayload, StateReportPayload, ConfigReportPayload,
    pkt_jog, pkt_goto, pkt_save_pos, pkt_set_speed_preset,
    pkt_set_limits, pkt_find_limits, pkt_find_home, pkt_set_orientation,
    pkt_e_stop, pkt_get_status, pkt_ping,
    pkt_get_state, pkt_store_pos, pkt_clear_pos,
    pkt_set_active_preset, pkt_save_speeds, pkt_goto_slot, pkt_move_rel,
    pkt_get_config, pkt_set_stall_threshold, pkt_cam_autofocus, pkt_get_position,
    pkt_cam_iso, pkt_cam_white_balance, decode_cam_status,
    pkt_cam_lift, pkt_cam_gamma, pkt_cam_gain, pkt_cam_offset,
    pkt_cam_contrast, pkt_cam_luma_mix, pkt_cam_hue_sat, pkt_cam_cc_reset,
    pkt_cam_focus, pkt_cam_iris, pkt_cam_auto_iris, pkt_cam_zoom_norm,
    pkt_cam_zoom_speed, pkt_cam_shutter_speed, pkt_cam_transport, pkt_cam_tally, pkt_cam_tally_front, pkt_cam_tally_rear,
    describe_cam_param, TRANSPORT_RECORD, TRANSPORT_PREVIEW, CAM_MEASUREMENTS,
    BMD_TYPE_I16,
    decode_subject_miss, SUBJECT_MISS_APPLIED, SUBJECT_MISS_TOO_BIG,
    pkt_cam_shutter_angle, pkt_cam_nd, pkt_cam_auto_wb, pkt_cam_restore_auto_wb,
    MOUNT_BROADCAST, NUM_MOUNTS, NUM_SLOTS,
    # v2 — look-at tracking
    decode_subject_list, decode_look_at_status, decode_ref_confirmed,
    decode_calib_step, decode_position,
    SubjectRecord, LookAtStatusPayload, RefConfirmedPayload,
    pkt_get_subjects, pkt_add_subject_start, pkt_add_subject_set_a,
    pkt_add_subject_set_b, pkt_add_subject_abort, pkt_delete_subject,
    pkt_set_ref, pkt_set_slider_move, pkt_start_look_at_move, pkt_start_slide,
    pkt_switch_subject, pkt_start_run, pkt_stop_run,
    MAX_SUBJECTS,
    # pairing management (hub mount-table view / set / clear)
    pkt_get_mount_table, pkt_pair_decide, pkt_pair_forget,
    decode_mount_table, decode_mount_route, decode_sat_names, decode_sat_ips,
    # camera and position names (the hub's)
    pkt_names_get, pkts_name_set, decode_names, decode_names_rev,
    # CV Track's claim on a camera, against the multicam tracker
    pkt_mc_pc_track, decode_mc_pc_track_lost,
    MOUNT_EVENT_PAYLOAD_LEN, MOUNT_EVENT_ISOLATED, MOUNT_EVENT_TX_WEDGE,
    MOUNT_EVENT_TX_WEDGE_REBOOT,
    MOUNT_EVENT_NOMEM_REBOOT, MOUNT_EVENT_NOMEM_CURED,
    MOUNT_EVENT_NOMEM_PAYLOAD_LEN, MOUNT_EVENT_NOMEM_SNAP_LEN,
    MOUNT_NOMEM_BLE_SCANNING, MOUNT_NOMEM_BLE_CONNECTING,
    MOUNT_NOMEM_BLE_LINKED, MOUNT_NOMEM_BLE_BONDED,
    MOUNT_NOMEM_STEP_BLE_PAUSED, MOUNT_NOMEM_STEP_SCAN_FREED,
    MOUNT_NOMEM_STEP_RESERVE, MOUNT_NOMEM_STEP_NO_RESERVE,
    decode_mount_nomem_snapshot, decode_mount_nomem_ladder,
    RF_REPORT_PAYLOAD_LEN,
    decode_pair_conflict, PairConflictPayload,
    decode_health, bridge_reinits, ParseError,
    MOUNT_EVENT_LINK_RUN, MOUNT_EVENT_LINK_PAYLOAD_LEN, MOUNT_LINK_T_NEVER,
    decode_mount_link_run,
    MOUNT_EVENT_LINK_PAYLOAD_LEN_V2, decode_mount_link_radio,
    MOUNT_EVENT_NOMEM_PAYLOAD_LEN_V2,
    MOUNT_SCAN_BOOT, MOUNT_SCAN_SILENT, MOUNT_SCAN_RESCAN, MOUNT_SCAN_SETUP,
    MOUNT_SCAN_BUTTON, MOUNT_WEV_SCAN_DONE, MOUNT_WEV_STA_START, MOUNT_WEV_STA_STOP,
    MOUNT_WEV_STA_CONNECTED, MOUNT_WEV_STA_DISCONNECTED, MOUNT_WEV_WIFI_READY,
    MOUNT_WEV_WIFI_OFF, MOUNT_TX_HELD,
)


from . import locations, on_air
from .bridge import Bridge, _kb, _PKT_OFF_MOUNT, _PKT_OFF_CMD
from .cam_power import CamPower
from .focus_follow import FocusFollow
from .limit_find import axis_word, find_speed_unit, describe_limit_find, describe_find_run
from .homing import Homed, Homing
from .position_log import MoveLog, ASK_S
from .reboot_check import NodeReport, rebooted, held_up
from .rounds import Rounds

log = logging.getLogger(__name__)


HEARTBEAT_INTERVAL_MS  = 1000
HEARTBEAT_TIMEOUT_MS   = 3000   # mark disconnected after this

# Idle probe: if no ACK-tracked command has been sent for this long, send a
# read-only GET_CONFIG to each connected mount.  GET_CONFIG IS ack-tracked, so
# it exercises the PC→hub command path and lets the bridge detect (and recover
# from) a wedge even when the user isn't operating the system — instead of the
# wedge only surfacing the next time the user presses a button.
IDLE_PROBE_INTERVAL_S  = 3.0


# Camera-parameter logging: how many changes one parameter may report in a
# minute before it is silenced as a runaway.  Generous, because a setting
# being actively adjusted legitimately changes often and that is exactly when
# the log is worth having; the supply voltage, which prompted the limit, is left
# to comms/cam_power.py instead, by CAM_MEASUREMENTS.
_CAM_CHANGE_BUDGET   = 40
_CAM_CHANGE_WINDOW_S = 60.0


# esp_now_send() refusals, named.  ESP_ERR_ESPNOW_BASE is ESP_ERR_WIFI_BASE
# (0x3000) + 100, and these are the codes the mount can actually hit; anything
# else prints as hex rather than being guessed at.  Named here because the whole
# point of the exercise is a log line an operator can read at the rig — a bare
# 0x3067 is the same dead end as no number at all.
_ESPNOW_ERRS = {
    0x3065: "ESP-NOW not initialised",
    0x3066: "invalid argument",
    0x3067: "OUT OF MEMORY — the stack's TX queue was full",
    0x3068: "peer list full",
    0x3069: "peer not found — the base it was sending to had gone",
    0x306A: "internal error",
    0x306B: "peer already exists",
    0x306C: "wifi interface error",
    0x306D: "wrong channel",
}


def _espnow_err_text(refused: int, err: int) -> str:
    """Describe the synchronous send refusals leading up to a restart.

    These are the sends esp_now_send() rejected outright rather than queued.
    They never reach the send callback, so they move neither txfail nor the
    last-good-TX clock: the mount goes quiet with every counter frozen, which
    is precisely how mount 5 looked on 2026-08-11 — txfail pinned at 70 for the
    whole three-minute outage.  A zero here is therefore a real answer, not a
    missing one: it rules the refusal path out and points back at the radio.
    """
    if not refused:
        return "the stack accepted every send (0 refused) — TX stopped below that"
    if err == MOUNT_TX_HELD:
        # Not the stack: the mount's own pacing held them, behind a send the
        # radio never finished (shared/tx_pacer.h).
        return (f"{refused} sends HELD by the mount's pacing — the one in flight "
                f"never finished")
    name = _ESPNOW_ERRS.get(err, f"unknown error 0x{err:04X}")
    return f"{refused} sends REFUSED by the stack, last: {name}"


def _ms(v: int) -> str:
    """A snapshot interval.  65535 is the u16 ceiling, so it means 'at least'."""
    if v >= 0xFFFF:
        return ">=65 s"
    return f"{v} ms" if v < 10000 else f"{v / 1000:.1f} s"


def _human_s(s: float) -> str:
    """A duration for the PRESENCE line: 4.6 s, 12 min 03 s, 2 h 05 min."""
    if s < 60:
        return f"{s:.1f} s"
    if s < 3600:
        return f"{int(s // 60)} min {int(s % 60):02d} s"
    return f"{int(s // 3600)} h {int(s % 3600 // 60):02d} min"


def describe_subject_miss(mount_id: int, m) -> str:
    """One comms.log line for how far a subject's two sightings missed the
    point solved from them — the gap the mount now puts back into the aim so
    the camera points exactly where Set A and Set B were pressed:

    SUBJECT MISS cam5 slot 7: the sightings missed the solved point by pan
    +0.12° tilt -0.45° at A, pan -0.10° tilt +0.41° at B — put back, so A and
    B aim exactly as set
    """
    if m.flags & SUBJECT_MISS_APPLIED:
        verdict = "put back, so A and B aim exactly as set"
    elif m.flags & SUBJECT_MISS_TOO_BIG:
        verdict = ("TOO BIG to be aiming error, NOT put back — check the reference, "
                   "and that both sightings were on the same subject")
    else:
        verdict = "subject beside the rail, NOT put back"
    return (f"SUBJECT MISS cam{mount_id} slot {m.slot}: the sightings missed the "
            f"solved point by pan {m.pan_a:+.2f}° tilt {m.tilt_a:+.2f}° at A, "
            f"pan {m.pan_b:+.2f}° tilt {m.tilt_b:+.2f}° at B — {verdict}")


def describe_subject_solved(mount_id: int, s) -> list[str]:
    """What a mount that takes a third aim made of a subject (SubjectSolved):

    SUBJECT MISS cam1 slot 4: the sightings missed the solved point by pan -0.10°
    tilt +0.11° at A, pan +0.02° tilt +0.05° at B, pan +0.08° tilt -0.16° at the
    third — put back, so all three aim exactly as set
    SUBJECT REF cam1 slot 4: the aims look as if Set Ref had been pressed 1.70°
    towards ▶ from square to the rail and 0.35° above level — allowed for, in this
    subject alone. With two aims the camera would have pointed 3.72° towards ◀ and
    1.63° low at the third place
    SUBJECT AIMS cam1 slot 4: A at 5.0 mm pan +45.26° tilt +27.99°, B at 1265.0 mm
    pan -64.22° tilt +18.98°, the third at 637.5 mm pan -23.17° tilt +36.17°

    The last are what the camera read against the reference, so that the sums can
    be done again.  "As if", because whatever else is not quite true about a mount
    (the lens beside the axis it turns about, a rail that climbs) ends up in the
    same two numbers.
    """
    who = f"cam{mount_id} slot {s.slot}"

    def side(deg: float, plus: str, minus: str) -> str:
        return f"{abs(deg):.2f}° {plus if deg >= 0 else minus}"

    lines = []
    if s.three:
        missed = ", ".join(f"pan {p:+.2f}° tilt {t:+.2f}° at {at}"
                           for (p, t), at in zip(s.miss, ("A", "B", "the third")))
        lines.append(f"SUBJECT MISS {who}: the sightings missed the solved point by "
                     f"{missed} — put back, so all three aim exactly as set")
        # The reference adds to every angle what the camera was turned away by when
        # Set Ref was pressed, the other way round.
        # Turned round to a subject behind the rail, the camera goes towards ◀ where
        # in front it goes towards ▶.
        round_ = -1 if math.cos(math.radians(s.seen[2][0])) < 0 else 1
        lines.append(f"SUBJECT REF {who}: the aims look as if Set Ref had been pressed "
                     f"{side(-s.square, 'towards ▶', 'towards ◀')} from square to the rail "
                     f"and {side(-s.level, 'above', 'below')} level — allowed for, in this "
                     f"subject alone. With two aims the camera would have pointed "
                     f"{side(-s.two[0] * round_, 'towards ▶', 'towards ◀')} and "
                     f"{side(-s.two[1], 'high', 'low')} at the third place")
    elif s.third_left_out:
        lines.append(f"SUBJECT THIRD {who}: the third aim is pan {s.two[0]:+.2f}° tilt "
                     f"{s.two[1]:+.2f}° from where the two put the subject, and does "
                     f"not go with them: LEFT OUT — check that it was on the same spot")
    aims = [f"{at} at {mm:.1f} mm pan {p:+.2f}° tilt {t:+.2f}°"
            for at, mm, (p, t) in zip(("A", "B", "the third"), s.mm, s.seen)]
    lines.append(f"SUBJECT AIMS {who}: "
                 + ", ".join(aims if s.three or s.third_left_out else aims[:2]))
    return lines


def _whom(mid: int) -> str:
    return {MOUNT_BROADCAST: "every mount", 0xFE: "the hub"}.get(mid, f"cam{mid}")


def _cmd_name(cmd) -> str:
    """A packet's command by name, or its number when this app has no name."""
    try:
        return Cmd(cmd).name
    except ValueError:
        return f"0x{int(cmd):02X}"


def _ble_activity(bits: int) -> str:
    parts = []
    if bits & MOUNT_NOMEM_BLE_SCANNING:
        parts.append("SCANNING")
    if bits & MOUNT_NOMEM_BLE_CONNECTING:
        parts.append("CONNECTING")
    if bits & MOUNT_NOMEM_BLE_LINKED:
        parts.append("camera linked")
    elif bits & MOUNT_NOMEM_BLE_BONDED:
        parts.append("camera bonded, not linked")
    else:
        parts.append("no camera")
    return ", ".join(parts)


def _link_run_text(r) -> list[str]:
    """A mount's account of a run of unanswered sends, as log lines.

    In order: what happened; the radio just before; during; what the mount
    tried and when; and a reading — which way each of the tests the report
    was built for points (see MOUNT_EVENT_LINK_RUN in shared/protocol.h).
    The reading states observations, not a verdict: the point of the report
    is to collect them until the cause is plain.
    """
    def at(t):
        if t == MOUNT_LINK_T_NEVER:
            return None
        return "65 s or later" if t >= 0xFFFE else f"{t / 1000:.1f} s"

    def ago(ms):
        return "over 65 s" if ms >= 0xFFFF else f"{ms} ms"

    def ch(c):
        return str(c) if c else "?"

    def n(k, what):
        return f"{k} {what}{'' if k == 1 else 's'}"

    sampled = r.chan_start != 0          # loop() read the radio just after the start
    head = (f"LINK RUN: {r.fails} sends went out unanswered over "
            f"{_human_s(r.dur_ms / 1000)}, then one got through — no reboot")
    if r.refused:
        head += f"; the stack refused {r.refused} more outright"

    # Up-time first: a run at power-up, before the mount has found its base,
    # is reported like any other and must read as what it is.
    before = (f"before (up {_human_s(r.uptime_s)}): last send through "
              f"{ago(r.since_ok_ms)} before the first failure, last frame heard "
              f"{ago(r.since_rx_ms)} before")
    if r.since_rx_ms < 0xFFFF:
        before += f" ({r.rssi_before} dBm, noise {r.noise_before})"
    if sampled:
        before += f"; {r.in_flight} in flight, {r.iram_free // 1024} KB internal RAM free"

    heard = (f"heard {n(r.rx_during, 'frame')}, the first at {at(r.t_first_rx)} "
             f"({r.rssi_first} dBm, noise {r.noise_first})" if r.rx_during
             else "heard nothing")
    during = f"during: {heard}; longest wait for a send result {r.max_cb_gap_ms} ms"

    radio = (f"radio: channel {ch(r.chan_start)} -> {ch(r.chan_end)} (hub on "
             f"{ch(r.chan_hub)}); BLE {_ble_activity(r.ble_start) if sampled else '?'}"
             f" -> {_ble_activity(r.ble_end)}")
    if sampled:
        radio += (f"; the camera link dropped {n(r.ble_drops, 'time')}, "
                  f"{n(r.cam_notifies, 'camera notification')}")
    else:
        radio += " (the run ended before the mount read its radio)"

    steps = []
    for t, k, what in ((r.t_refresh, r.n_refresh, "hub-peer refresh"),
                       (r.t_reinit, r.n_reinit, "ESP-NOW restart"),
                       (r.t_wifi, 1, "WiFi restart"), (r.t_scan, 1, "scan for a base")):
        if at(t):
            steps.append(f"{what} at {at(t)}" + (f" ({k} times)" if k > 1 else ""))
    tried = "it tried: " + ("; ".join(steps) if steps
                            else "nothing — it ended before the first step")

    reading = []
    # On this rig a mount whose receiver works hears something every few
    # hundred ms (PINGs, heartbeats, probes), so a second of nothing is deafness.
    if not r.rx_during:
        reading.append("deaf and mute together: it heard nothing in the run")
    elif r.t_first_rx >= 1000:
        reading.append(f"deaf and mute together for {at(r.t_first_rx)}: its receiver "
                       f"came back {_human_s((r.dur_ms - r.t_first_rx) / 1000)} "
                       "before its sends did")
    else:
        reading.append(f"it kept hearing ({n(r.rx_during, 'frame')}, the first "
                       f"{at(r.t_first_rx)} in) while its sends went unanswered, so "
                       "its receiver worked and the failure was on the way to the hub")
    if r.max_cb_gap_ms >= 1000:
        reading.append(f"send results stopped for {r.max_cb_gap_ms / 1000:.1f} s, "
                       "so its transmit path stalled")
    else:
        reading.append("send results kept coming, each a failure, so the frames "
                       "went out and nothing answered")
    if r.chan_hub and ((r.chan_start and r.chan_start != r.chan_hub)
                       or (r.chan_end and r.chan_end != r.chan_hub)):
        reading.append("its channel was not the hub's")
    if r.ble_drops:
        reading.append("its camera link dropped too")
    elif r.ble_start & (MOUNT_NOMEM_BLE_SCANNING | MOUNT_NOMEM_BLE_CONNECTING):
        reading.append("BLE was looking for the camera when it started")
    if at(r.t_reinit) and r.t_reinit < 0xFFFE:
        reading.append(f"back {_human_s((r.dur_ms - r.t_reinit) / 1000)} after its "
                       "ESP-NOW restart")
    return [head, before, during, radio, tried, "reading: " + "; ".join(reading)]


_SCAN_WHY = {MOUNT_SCAN_BOOT: "at power-on, choosing its base",
             MOUNT_SCAN_SILENT: "because its base seemed silent",
             MOUNT_SCAN_RESCAN: "because the hub asked (a satellite came back)",
             MOUNT_SCAN_SETUP: "because the SETUP screen opened",
             MOUNT_SCAN_BUTTON: "because SCAN was pressed on the SETUP screen"}
_WEV_NAME = {MOUNT_WEV_SCAN_DONE: "scan finished", MOUNT_WEV_STA_START: "station started",
             MOUNT_WEV_STA_STOP: "station stopped", MOUNT_WEV_STA_CONNECTED: "connected",
             MOUNT_WEV_STA_DISCONNECTED: "disconnected", MOUNT_WEV_WIFI_READY: "WiFi ready",
             MOUNT_WEV_WIFI_OFF: "WiFi off"}


def _link_radio_text(t, anchor: str = "the first failure", what: str = "run") -> list[str]:
    """The radio tail of a link run or a stall: what the radio was doing
    around it, and which way that points — a scan this mount's own code
    started (and why), a scan nothing in its code started, or no scan at all.
    `anchor` names the moment the times are against, `what` the event."""
    def rel(ms):
        """ms relative to the first failure, across the 32-bit wrap."""
        return ((ms - t.first_fail_ms + 0x80000000) & 0xFFFFFFFF) - 0x80000000

    def when(ms):
        d = rel(ms)
        if abs(d) < 1000:
            return f"{abs(d)} ms {'before' if d < 0 else 'after'} {anchor}"
        return f"{abs(d) / 1000:.1f} s {'before' if d < 0 else 'after'} {anchor}"

    why = _SCAN_WHY.get(t.scan_why, f"for reason {t.scan_why}")
    if t.scan_why == MOUNT_SCAN_SILENT:
        why += f" (the silence it saw: {t.scan_silence_ms} ms)"
    scans = (f"scans: its own code last started one {when(t.scan_ms)}, {why}"
             if t.scan_ms else "scans: its own code has started none since boot")
    scans += (f"; {t.scans} started by its code and {t.scans_done} finished by the "
              f"WiFi driver since boot, the last seeing {t.scan_aps} networks")

    if t.off_ms:
        chan = (f"channel: the radio last left its base channel {when(t.off_ms)}, "
                f"for channel {t.off_chan}, and "
                + (f"was back {when(t.back_ms)}" if t.back_ms else "had not come back")
                + f"; {t.offs} departure{'' if t.offs == 1 else 's'} since boot")
    else:
        chan = "channel: the radio has never left its base channel since boot"

    evs = "; ".join(f"{_WEV_NAME.get(c, f'event {raw}')} {when(ms)}"
                    for c, raw, ms in t.events)
    events = "WiFi events: " + (evs if evs else "none since boot")

    # Which way it points.  A departure within 15 s before the first failure,
    # or just after it (the channel is looked at every 25 ms), is this run's.
    reading = []
    near = t.off_ms and -15000 <= rel(t.off_ms) <= 1000
    if not near:
        reading.append(f"the radio stayed on its base channel around this {what}, so "
                       "it was not a scan")
    else:
        started = t.scan_ms and -2000 <= rel(t.scan_ms) - rel(t.off_ms) <= 100
        if started:
            reading.append(f"its own code started the scan that took it off the channel, "
                           f"{_SCAN_WHY.get(t.scan_why, f'for reason {t.scan_why}')}")
            if t.scan_why == MOUNT_SCAN_SILENT and t.scan_silence_ms < 0:
                reading.append(f"and the silence it acted on was {t.scan_silence_ms} ms, "
                               "below zero: a frame stamped after the clock was read, "
                               "the race 3d92492 fixed elsewhere")
        else:
            done = [ms for c, _, ms in t.events
                    if c == MOUNT_WEV_SCAN_DONE and rel(ms) >= rel(t.off_ms)]
            reading.append("nothing in its own code started a scan before it left the "
                           "channel")
            reading.append(f"yet the WiFi driver finished one {when(done[0])}, so the "
                           "driver scanned by itself" if done else
                           "and no scan was reported finished, so something moved the "
                           "channel without a scan")
    return [scans, chan, events, "reading (radio): " + "; ".join(reading)]


def _nomem_ladder_text(l, kind: int) -> tuple[str, Optional[tuple[int, str]]]:
    """The ladder as one line, and the last step taken before the run ended.

    The step a run ended soonest after is the candidate cure — printed with
    the gap, because a run that ends 12 ms after a step and one that ends
    900 ms after it are not the same evidence, and nothing here should
    pretend they are.
    """
    parts = []
    if l.steps & MOUNT_NOMEM_STEP_BLE_PAUSED:
        what = " and ".join(w for bit, w in ((MOUNT_NOMEM_BLE_SCANNING, "scan"),
                                             (MOUNT_NOMEM_BLE_CONNECTING, "connect attempt"))
                            if l.ble_stopped & bit) or "activity"
        parts.append(f"BLE {what} stopped at {_ms(l.t_pause_ms)}")
    else:
        parts.append("BLE was not scanning or connecting")
    if l.steps & MOUNT_NOMEM_STEP_SCAN_FREED:
        parts.append(f"scan freed at {_ms(l.t_free_ms)} (iram {_kb(l.iram_after_free)})")
    if l.steps & MOUNT_NOMEM_STEP_RESERVE:
        parts.append(f"reserve {_kb(l.reserve_bytes)} released at {_ms(l.t_reserve_ms)} "
                     f"(iram {_kb(l.iram_after_reserve)})")
    elif l.steps & MOUNT_NOMEM_STEP_NO_RESERVE:
        parts.append("no reserve was held")
    ended = "ended" if kind == MOUNT_EVENT_NOMEM_CURED else "rebooted"
    parts.append(f"{ended} at {_ms(l.t_end_ms)}")
    taken = [(t, name) for t, name, bit in (
                 (l.t_pause_ms,   "BLE was stopped",           MOUNT_NOMEM_STEP_BLE_PAUSED),
                 (l.t_free_ms,    "the scan was freed",        MOUNT_NOMEM_STEP_SCAN_FREED),
                 (l.t_reserve_ms, "the reserve was released",  MOUNT_NOMEM_STEP_RESERVE))
             if l.steps & bit and t != 0xFFFF and t <= l.t_end_ms]
    return "ladder: " + " -> ".join(parts), (max(taken) if taken else None)


def _nomem_event_text(kind: int, b: bytes, txf: int, rei: int, ref: int,
                      err: int) -> list[str]:
    """A NO_MEM run as up to three lines: what happened, the ladder, the snapshot.

    The first line carries the ONE reading the numbers support on their own —
    whether sends were completing after the first refusal — because that is
    the split between a radio that stopped finishing sends and a refusal that
    is not our sends backing up at all.  Everything else is printed as
    measured, with no thresholds: nobody knows yet what a normal value is, and
    a verdict written before the first capture would be a guess.

    kind 4 rebooted; kind 5 is a run the ladder ended, so there was no reboot.
    A 57-byte event is from firmware before the ladder, and a 14-byte one from
    firmware that sent the kind without a snapshot; both still read.
    """
    since_boot = "since boot: txfail %d, %d stack reinits, %s" % (
        txf, rei, _espnow_err_text(ref, err))
    snap_end = MOUNT_EVENT_PAYLOAD_LEN + MOUNT_EVENT_NOMEM_SNAP_LEN
    lad = (decode_mount_nomem_ladder(b[snap_end:])
           if len(b) >= MOUNT_EVENT_NOMEM_PAYLOAD_LEN else None)
    # On a paced mount (shared/tx_pacer.h) the stack is never asked for a second
    # send while one is out, so it does not refuse: the mount HOLDS the sends
    # behind one the radio never finished, and says so with MOUNT_TX_HELD.  The
    # run, the ladder and the reboot are the same; the words must not be.
    held = err == MOUNT_TX_HELD
    first_ev = "the first held send" if held else "the first refusal"
    if kind == MOUNT_EVENT_NOMEM_CURED:
        head = ("A STALLED RADIO RECOVERED WITHOUT A REBOOT" if held
                else "NO_MEM ENDED WITHOUT A REBOOT")
    elif lad is not None and held:
        head = ("REBOOTED ON A STALLED RADIO — a send went out and never finished, "
                "every send after it was held for 3 s, and the ladder did not end it")
    elif lad is not None:
        head = ("REBOOTED ON REFUSED SENDS — every send refused for lack of memory "
                "(NO_MEM) for 3 s, and the ladder did not end it")
    else:
        head = ("REBOOTED ON REFUSED SENDS — every send refused for lack of memory "
                "(NO_MEM), none accepted for 3 s, so it rebooted without the reinit "
                "or the WiFi restart, neither of which has ever cleared this on a mount")
    lines_ladder = ""
    if lad is not None:
        lines_ladder, last = _nomem_ladder_text(lad, kind)
        if kind == MOUNT_EVENT_NOMEM_CURED:
            if last is not None:
                head += (f" — {_ms(lad.t_end_ms)} long, ending {lad.t_end_ms - last[0]} ms "
                         f"after {last[1]}")
            else:
                head += f" — {_ms(lad.t_end_ms)} long"
    if len(b) < snap_end:
        return [f"{head} | {since_boot} | (no snapshot in this event)"]
    s = decode_mount_nomem_snapshot(b[MOUNT_EVENT_PAYLOAD_LEN:])
    # "Completing" is judged against this boot's own average send rate, not a
    # fixed number, because cam5 sends nearly twice what cam1 does. The first
    # capture (cam5, 2026-09-23 10:27) had ONE completion in the 3 s against
    # ~20 due, and the first version of this line called that "not stalled".
    # Over the run's own length: 3 s for a reboot, whatever it was for a cure.
    secs = (lad.t_end_ms / 1000.0 if lad is not None and lad.t_end_ms != 0xFFFF
            else 3.0)
    span = "the 3 s" if kind != MOUNT_EVENT_NOMEM_CURED else f"its {_ms(round(secs * 1000))}"
    due = s.accepted * secs / s.uptime_s if s.uptime_s else 0.0
    if s.cb_during and due and s.cb_during < due / 4:
        verdict = (f"only {s.cb_during} send(s) completed in {span}, against "
                   f"~{due:.0f} at this boot's average rate — the radio had "
                   f"nearly stopped finishing sends")
    elif s.cb_during:
        verdict = (f"sends were still COMPLETING after {first_ev} "
                   f"({s.cb_during} in {span}, ~{due:.0f} at this boot's "
                   f"average rate) — the queue was moving")
    elif s.in_flight:
        verdict = (f"{s.in_flight} send(s) outstanding and NOT ONE completed in "
                   f"{span} — the radio had stopped finishing sends")
    else:
        verdict = ("by this mount's count nothing was outstanding, yet the stack "
                   "refused for lack of memory — not our sends backing up")
    head += " | " + verdict
    if s.chan_now and s.chan_now != s.chan_hub:
        head += f" | CHANNEL MOVED: radio on {s.chan_now}, hub on {s.chan_hub}"
    try:
        first = Cmd(s.first_cmd).name
    except ValueError:
        first = f"0x{s.first_cmd:02X}"
    sect = Bridge._MOUNT_SECTION_NAMES.get(s.loop_section, str(s.loop_section))
    until = "the reboot" if kind != MOUNT_EVENT_NOMEM_CURED else "the end"
    detail = (
        f"at {first_ev}: up {s.uptime_s / 3600:.2f}h, {s.accepted} sends "
        f"accepted | last completion {_ms(s.since_cb_ms)} before, last accepted "
        f"send {_ms(s.since_ok_ms)} before, last frame heard {_ms(s.since_rx_ms)} "
        f"before | in flight {s.in_flight}, leak floor {s.leak_floor} | iram "
        f"{_kb(s.iram_free)} free (lowest {_kb(s.iram_min)}), largest block "
        f"{_kb(s.iram_largest)} | WiFi channel {s.chan_now} (hub {s.chan_hub}) | "
        f"worst loop {s.loop_max_ms} ms in '{sect}' | BLE: {_ble_activity(s.ble)} "
        f"| {'held' if held else 'refused'} first: {first} || until {until}: "
        f"{s.refused_during} {'held' if held else 'refused'}, {s.cb_during} "
        f"completions, {s.rx_during} frames heard || "
        f"{since_boot}")
    return [line for line in (head, lines_ladder, detail) if line]


@dataclass
class MountState_:
    """Live state for one mount."""
    mount_id:    int
    connected:   bool = False
    last_pong_ms: float = 0.0
    # Heard-but-not-obeying.  Presence and RESPONSIVENESS are different things,
    # and conflating them cost a whole session: "any packet proves it is alive"
    # fixed cameras loading greyed out, and in doing so pinned mount 4 to
    # "connected" while 79% of its commands went unacknowledged — its health
    # packets still trickling through were enough to keep it looking perfect.
    # The rule it replaced flapped the mount on and off every few seconds, and
    # that flapping was HONEST.  A mount that shows offline is annoying; one
    # that shows connected and ignores four commands in five is something you
    # find out about mid-shot.
    unacked:      int = 0
    unresponsive: bool = False
    # For the PRESENCE log line (see _set_mount_online): when the operator's
    # view last changed, and what the mount last sent, so a grey-out can say
    # what the silence followed.
    presence_since: Optional[float] = None    # time.monotonic(); None until the first change
    last_heard_cmd: Optional[int] = None
    # The bridge's own counters from its latest HEALTH, (its NodeReport:
    # uptime, sends that failed, reset reason, when it arrived; then its
    # ESP-NOW restarts), and a copy taken when the mount greyed out: its first
    # report after coming back says what its radio went through.
    radio_now:    Optional[tuple] = None
    radio_before: Optional[tuple] = None
    greyed_s:     float = 0.0                 # the grey-out(s) that account covers
    grey_untold:  bool = False                # greyed while starting up, so not logged

    # Motion
    state:       MountState = MountState.IDLE
    flags:       int = 0

    # Hardware config (read from STATUS flags)
    has_slider:   bool = True
    look_at_mode: bool = False

    # Limits
    slider_min:  Optional[int] = None
    slider_max:  Optional[int] = None
    zoom_min:    Optional[int] = None
    zoom_max:    Optional[int] = None
    # What the last find or home measured (protocol.LimitFindReport), for the
    # Find Limits dialog; None until one reports, or from older firmware.
    last_limit_find: Optional[object] = None

    # The runs the MOUNT has going (STATUS byte [10], STATUS_RUN_*), or None
    # for bridge firmware that predates mount-owned position runs — in which
    # case the main window drives a position run itself, as it always did.
    run_flags:   Optional[int] = None

    # Active speed presets (from STATUS extended fields / STATE_REPORT)
    # Blackmagic camera, as REPORTED by the camera — never what we last sent.
    # None until the camera says so, which is what lets the UI grey a control
    # rather than invent a starting value and drift from the real one.
    # Recording, as the camera reports it (media category, transport mode).
    # None until it has said so — greying a Record button is honest, and a
    # tally that guesses is worse than no tally.
    cam_recording: Optional[bool] = None
    cam_iso:  Optional[int] = None
    cam_wb:   Optional[int] = None
    cam_tint: Optional[int] = None
    # Everything else the camera reports, by name, for the advanced panel.  A
    # dict rather than named fields because the camera volunteers whatever it
    # feels like and the set grows: a parameter this app does not yet drive
    # still arrives, and is still worth having when someone comes looking.
    cam_adv: dict = dc_field(default_factory=dict)
    # What this app last SENT the camera, by the same names.  Needed because the
    # camera reports only a handful of the parameters the advanced panel drives
    # — iris, ISO and white balance come back; shutter, ND and the whole of
    # colour correction never do.  Without this the panel has no way to show a
    # setting it made itself once its dialog has been closed, and every one of
    # those controls reads neutral on reopen however the camera is actually set.
    # The more RECENT of the two accounts wins; see cam_known().
    cam_sent: dict = dc_field(default_factory=dict)
    # When each parameter was last sent, and last heard from the camera.  Needed
    # because "the camera always wins" is wrong once the camera has gone quiet:
    # a report from an hour ago would otherwise override a setting made a second
    # ago, for ever, and the control would spring back every time the panel
    # refreshed.  A camera that has genuinely changed since reports again, and
    # then it is the newer of the two and wins on its own merit.
    cam_sent_at:  dict = dc_field(default_factory=dict)
    cam_heard_at: dict = dc_field(default_factory=dict)

    active_pt_preset: int = 2
    active_sl_preset: int = 2

    # Position slot state (from STATUS bitmasks / STATE_REPORT)
    slot_occupied_mask: int = 0   # bits 0-9
    slot_at_mask:       int = 0   # bits 0-9
    target_slot:        int = 0xFF  # slot being moved to (0xFF = none)
    slots: list = dc_field(default_factory=lambda: [0] * NUM_SLOTS)

    # v2 — look-at tracking
    subjects:          list = dc_field(default_factory=lambda: [None] * MAX_SUBJECTS)
    look_at_status:    Optional[LookAtStatusPayload] = None
    active_subject_id: int = 0xFF   # currently tracked subject (0xFF = none)

    # Cached last CONFIG_REPORT — used to pre-populate the config dialog so
    # user edits are never overwritten by a late-arriving response.
    last_config_report: Optional[object] = None   # ConfigReportPayload

    # Where its axes were when it was last asked (ask_position), and when that answer
    # came, time.monotonic().  None until the first one.
    position:    Optional[object] = None   # PositionPayload
    position_at: float = 0.0
    # (pan, tilt) that its angles are counted up by since Set Ref, degrees, or None if
    # this app was not running when that was pressed.
    ref_deg:     Optional[tuple] = None


class MountManager(QObject):
    """
    Signals emitted via direct cross-thread emission (Qt auto-connection queues
    connect them directly without cross-thread marshalling.
    """

    # mount_id (1-5)
    mount_status_updated  = pyqtSignal(int)       # new STATUS packet processed
    mount_connected       = pyqtSignal(int)
    mount_disconnected    = pyqtSignal(int)
    limits_found          = pyqtSignal(int, int, int, int)  # mount_id, axis, min, max
    find_run_received     = pyqtSignal(int, object)         # mount_id, LimitRunReport
    home_complete         = pyqtSignal(int, int)            # mount_id, axis
    homing_changed        = pyqtSignal(int)                 # mount_id: homed() may have something new
    nack_received         = pyqtSignal(int, int, int)       # mount_id, seq, error
    state_report_received = pyqtSignal(int)        # mount_id — state fully synced
    config_report_received = pyqtSignal(int, object)  # mount_id, ConfigReportPayload

    # v2 — look-at tracking
    subject_list_received  = pyqtSignal(int)           # mount_id — subjects updated
    cam_status_received    = pyqtSignal(int)           # mount_id — camera settings updated
    # Fired only on a CHANGE of transport mode, so anything downstream — the
    # Record button, the OSC tally — reacts to the camera starting or stopping,
    # not to it repeating itself every few seconds.
    cam_recording_changed  = pyqtSignal(int, bool)     # mount_id, recording
    look_at_status_updated = pyqtSignal(int)           # mount_id — LookAtStatusPayload updated
    calib_prompt_received  = pyqtSignal(int, object)   # mount_id, CalibStep
    ref_confirmed          = pyqtSignal(int, float, float)  # mount_id, pan_deg, tilt_deg
    la_move_dir_received   = pyqtSignal(int, int)      # mount_id, direction (0=◀, 1=▶, 0xFF=stopped)
    position_updated       = pyqtSignal(int, object)   # mount_id, PositionPayload

    # No connection to the hub, so a command was dropped (True: an E-STOP)
    not_sent               = pyqtSignal(bool)
    # E-STOP was pressed in this app, sent or not (mount_id, 0: all of them)
    e_stopped              = pyqtSignal(int)
    # The hub took a camera from CV Track: an E-STOP on another device (camera, how)
    cv_track_lost          = pyqtSignal(int, str)

    # Pairing management (hub-owned mount table; nothing stored locally)
    mount_table_updated    = pyqtSignal(list)          # a 6-byte MAC per camera; all-zero = unbound
    mount_route_updated    = pyqtSignal(list)          # an int per camera; 0 = direct, N = via satellite N
    sat_names_updated      = pyqtSignal(dict)          # {slot: name} for slots that gave one
    pair_conflict          = pyqtSignal(object)        # PairConflictPayload; cam 0 = dismiss
    # Camera and position names, held by the hub (config/name_sync.py owns them)
    names_received         = pyqtSignal(int, str, list)  # cam, its name, [position names]; "" = none
    names_rev_received     = pyqtSignal(dict)          # decode_names_rev(): rev, named, limits
    on_air_changed         = pyqtSignal()              # on_air_of() has something new
    location_heard         = pyqtSignal(object)        # locations.Location, each time the hub says it

    def __init__(self, bridge: Bridge, parent=None):
        super().__init__(parent)
        self._bridge = bridge
        self._states: dict[int, MountState_] = {
            i: MountState_(mount_id=i) for i in range(1, NUM_MOUNTS + 1)
        }
        # Last mount table pushed by the hub (a 6-byte MAC each; all-zero = unbound).
        # Mirror only — the hub is the source of truth.
        self._mount_table: list[bytes] = [b"\x00" * 6 for _ in range(NUM_MOUNTS)]
        # 0 = the hub reaches that cam directly, N = relayed by satellite N.
        self._mount_route: list[int] = [0] * NUM_MOUNTS
        self._route_logged = False
        self._asked_for_table = False
        self._on_air = on_air.Heard()
        self._homing = Homing()
        self.locations = locations.Known()             # as the hub last described them
        # The cameras this PC shows (config/here.py), the only ones it goes on asking.
        self.cams: list[int] = [1, 2, 3, 4, 5]
        self._sat_names: dict[int, str] = {}
        # slot -> (name, ip), as last logged.  None until the first report, so
        # that report happens even when there is nothing to report — see
        # _log_satellites.
        self._sat_table: dict | None = None
        # (mount, category, parameter) -> the value last logged for it.
        self._cam_params_seen: dict[tuple[int, int, int], object] = {}
        # key -> (window start, changes this window, gone quiet)
        self._cam_param_rate: dict[tuple[int, int, int], tuple] = {}
        self._cam_power: dict[int, CamPower] = {}      # one per camera heard from
        self._dropped: set[tuple[int, str]] = set()    # (mount, what) logged by refuse()

        bridge.on_packet(self._on_packet)
        self.destroyed.connect(lambda: bridge.off_packet(self._on_packet))

        # Heartbeat timer
        self._hb_timer = QTimer(self)
        self._hb_timer.setInterval(HEARTBEAT_INTERVAL_MS)
        self._hb_timer.timeout.connect(self._beat)
        # A shorter stop greys nobody: that takes three seconds without an answer.
        self._beats = Rounds(HEARTBEAT_TIMEOUT_MS / 1000 - 0.5)
        self._hb_timer.start()

        # Settings > "Log every move": where each axis goes, in comms.log.
        self._moves = MoveLog(bridge, lambda mid: self._states[mid].last_config_report)
        self._moves_timer = QTimer(self)
        self._moves_timer.setInterval(int(ASK_S * 1000))
        self._moves_timer.timeout.connect(self._moves.tick)

        # Camera Control > Focus trial: the lens goes along with a look-at move.  It has no
        # part in anything until a lens has been mapped there.
        self._focus = FocusFollow(self)
        self._focus_timer = QTimer(self)
        self._focus_timer.setInterval(100)
        self._focus_timer.timeout.connect(self._focus.tick)
        self.e_stopped.connect(self._focus.stop_maps)
        if self._focus.used:
            self._focus_timer.start()

    # ------------------------------------------------------------------
    # Public — read state
    # ------------------------------------------------------------------

    def state(self, mount_id: int) -> MountState_:
        return self._states[mount_id]

    def homed(self, mount_id: int, axis: Axis) -> Homed:
        """Is this axis homed, is it being homed, did that fail?  See comms/homing.py."""
        return self._homing.of(mount_id, axis)

    def all_states(self) -> list[MountState_]:
        return list(self._states.values())

    def focus_trial(self) -> FocusFollow:
        """See comms/focus_follow.py.  It runs from here on."""
        self._focus_timer.start()
        return self._focus

    def set_log_moves(self, on: bool) -> None:
        """Settings > "Log every move": see comms/position_log.py."""
        self._moves.set_on(on)
        if on:
            self._moves_timer.start()
        else:
            self._moves_timer.stop()

    # ------------------------------------------------------------------
    # Public — send commands
    # ------------------------------------------------------------------

    def send_jog(self, mount_id: int, pan: int, tilt: int,
                 slider: int, zoom: int,
                 pt_preset: int = 2, sz_preset: int = 2,
                 axis_mask: int = 0x0F) -> None:
        """Send a jog command.
        axis_mask 0x0F = all axes (default).
        axis_mask 0x03 = pan+tilt only — used in CV-tracking mode.
        """
        if self._send(pkt_jog(mount_id, pan, tilt, slider, zoom,
                              pt_preset, sz_preset, axis_mask)) is False:
            return

        # In look-at mode, any physical axis movement deselects the active
        # subject immediately so the UI doesn't wait for a Teensy round-trip.
        if pan != 0 or tilt != 0 or slider != 0:
            st = self._states.get(mount_id)
            if st and st.look_at_mode and st.look_at_status is not None:
                if st.look_at_status.subject_id != 0xFF:
                    st.look_at_status.subject_id = 0xFF
                    self.look_at_status_updated.emit(mount_id)

    def send_goto(self, mount_id: int, pan: int, tilt: int,
                  slider: int, zoom: int, speed_preset: int) -> None:
        self._send(pkt_goto(mount_id, pan, tilt, slider, zoom, speed_preset))

    def send_move_rel(self, mount_id: int, d_pan: int, d_tilt: int,
                      d_slider: int, d_zoom: int, speed_preset: int = 2) -> None:
        """Send a relative move — Teensy adds deltas to its current position."""
        self._send(pkt_move_rel(mount_id, d_pan, d_tilt, d_slider, d_zoom, speed_preset))

    def send_save_pos(self, mount_id: int, slot: int) -> None:
        self._send(pkt_save_pos(mount_id, slot))

    def send_set_speed_preset(self, mount_id: int, axis_group: AxisGroup,
                               preset: int, max_speed: int, accel: int) -> None:
        self._send(pkt_set_speed_preset(mount_id, axis_group, preset, max_speed, accel))

    def send_find_limits(self, mount_id: int, axis: Axis, stall_threshold: int,
                         find_speed: int | None = None) -> bool:
        self._log_find_asked("find limits", mount_id, axis, stall_threshold, find_speed)
        return self._find_asked(mount_id, axis,
                                pkt_find_limits(mount_id, axis, stall_threshold, find_speed))

    def send_find_home(self, mount_id: int, axis: Axis, stall_threshold: int | None = None,
                       find_speed: int | None = None) -> bool:
        """Without a threshold the mount goes by its own, and by its own speed."""
        self._log_find_asked("home", mount_id, axis, stall_threshold, find_speed)
        return self._find_asked(mount_id, axis,
                                pkt_find_home(mount_id, axis, stall_threshold, find_speed))

    def _find_asked(self, mount_id: int, axis: Axis, pkt: bytes) -> bool:
        if self._send(pkt) is False:
            return False
        self._homing.asked(mount_id, axis)
        self.homing_changed.emit(mount_id)
        return True

    @staticmethod
    def _log_find_asked(what: str, mount_id: int, axis: Axis, threshold: int | None,
                        find_speed: int | None) -> None:
        """The command's own TX line has no room for the axis, and two homings one
        after the other then look like the same one sent twice."""
        how = "with its own threshold and speed" if threshold is None else f"threshold {threshold}"
        if find_speed is not None:
            how += f", {find_speed} {find_speed_unit(axis)}"
        log.info(f"ASKED cam{mount_id} to {what}: {axis_word(axis)}, {how}")

    # ---- CV Track's claim on a camera (CMD_MC_PC_TRACK; cv/cv_claim.py) ----
    def send_mc_pc_track(self, cam: int, on: bool) -> None:
        """Tell the hub that CV Track has camera `cam` (on), or is done with it,
        so the multicam tracker cannot take it meanwhile."""
        self._send(pkt_mc_pc_track(cam, on))

    # ---- Camera and position names (the hub keeps them; see name_sync.py) ----
    def request_names(self, cams) -> None:
        """Ask the hub for these cameras' names: a CMD_NAMES each, then the rev."""
        self._send(pkt_names_get(list(cams)))

    def send_names(self, entries) -> None:
        """(cam, slot, name) entries to the hub — slot NAME_SLOT_CAMERA for the
        camera itself, "" to clear.  The hub sends every client the result."""
        for pkt in pkts_name_set(entries):
            self._send(pkt)

    # ---- Pairing management (hub owns the table; view / set / clear it) ----
    def request_mount_table(self) -> None:
        """Ask the hub to push its current pairing table (CMD_MOUNT_TABLE)."""
        self._send(pkt_get_mount_table())

    def send_pair_decide(self, cam: int, replace: bool, mac: bytes) -> None:
        """Resolve a conflict on a camera: replace=True binds the new device to
        the slot (set); replace=False ignores the claim (keep current)."""
        self._send(pkt_pair_decide(cam, 1 if replace else 0, mac))

    def send_pair_forget(self, cam: int) -> None:
        """Clear (unbind) a camera's pairing on the hub."""
        self._send(pkt_pair_forget(cam))

    # The red and green borders: comms/on_air.py.
    def on_air_of(self, cam: int) -> int:
        """on_air.OFF, PREVIEW or PROGRAM.  Without the hub nobody knows."""
        return self._on_air.marks().of(cam) if self._bridge.connected else on_air.OFF

    # The locations, each with its cameras and its switcher: comms/locations.py.
    def ask_locations(self) -> None:
        if self._bridge.connected:
            self._send(locations.pkt_ask())

    def set_location(self, loc: locations.Location) -> None:
        if self._send(locations.pkt_set(loc)):
            log.info("LOCATION sent to the hub: %s", loc)

    def remove_location(self, number: int) -> None:
        if self._send(locations.pkt_remove(number)):
            log.info("LOCATION %d: the hub was asked to remove it", number + 1)

    def test_on_air(self, number: int) -> None:
        if self._send(locations.pkt_test(number)):
            log.info("ON AIR test asked for at location %d", number + 1)

    def mount_table(self) -> list[bytes]:
        """Last table the hub pushed, a 6-byte MAC per camera; all-zero = unbound."""
        return list(self._mount_table)

    @property
    def mount_route(self) -> list[int]:
        """How the hub currently reaches each mount: 0 = its own radio,
        N = relayed by satellite N.  The missing half of RSSI — that figure is
        measured wherever the frame arrived, so it says nothing about distance
        from the hub once satellites are in play."""
        return list(self._mount_route)

    def _log_route(self) -> None:
        """Say which base every mount is on, using the best labels we have yet.

        Which base a mount is on had only ever existed in the UI, which left
        comms.log unable to tell a mount whose signal is DEGRADING from one
        that is ALTERNATING between two bases — identical in the rssi column,
        and opposite in what they need doing about them.
        """
        self._route_logged = True
        log.info("MOUNT ROUTE: %s", ", ".join(
            "cam%d %s" % (i + 1, "direct" if s == 0 else "via " + self.sat_label(s))
            for i, s in enumerate(self._mount_route)))

    def _log_satellites(self, names: dict, ips: dict) -> None:
        """One line naming every connected satellite and where it lives.

        A satellite prints the DHCP lease it was given at boot, but only to its
        own USB serial — which is no use once the unit is rigged, and finding
        one meant getting a laptop to it. The hub already knew the address each
        satellite connected FROM; this is that, written down where the operator
        is already looking.

        Separate from the route line rather than folded into it, because a
        satellite serving no mounts does not appear in a route at all, and one
        that has just come up with nothing attached yet is exactly the one
        somebody is trying to find.
        """
        table = {s: (names.get(s, ""), ips.get(s, "")) for s in set(names) | set(ips)}
        # Report the FIRST one whatever it says, then only on change.  An empty
        # table is a real answer — "this hub has no satellites on it" — and
        # staying silent for it is indistinguishable from the hub being too old
        # to report, the app never having asked, or this being broken.  Someone
        # reading the log to find a satellite needs to be able to tell those
        # apart, and an absent line cannot.
        if self._sat_table is not None and table == self._sat_table:
            return
        self._sat_table = table
        if not table:
            log.info("SATELLITES: none connected")
            return
        log.info("SATELLITES: %s", ",  ".join(
            "%s %s" % (name or f"SAT {slot}", ip or "address unknown")
            for slot, (name, ip) in sorted(table.items())))

    def sat_label(self, slot: int) -> str:
        """How to refer to satellite `slot` (1-based, as mount_route reports).

        The name if the satellite gave one, otherwise "SAT N".  The fallback is
        not cosmetic: a satellite running firmware from before names existed
        never introduces itself, and a blank label would read as a bug in the
        route rather than an out-of-date box.
        """
        return self._sat_names.get(slot) or f"SAT {slot}"

    def send_set_limits(self, mount_id: int, axis: Axis,
                        min_steps: int, max_steps: int) -> None:
        self._send(pkt_set_limits(mount_id, axis, min_steps, max_steps))

    def send_set_orientation(self, mount_id: int, pan_invert: bool,
                              slider_invert: bool, has_slider: bool = True,
                              zoom_invert: bool = False,
                              lanc_zoom: bool = False,
                              tilt_invert: bool = False,
                              look_at_mode: bool = False,
                              slider_tilt_deg: float = 0.0,
                              slider_end_margin_mm: int | None = None) -> None:
        self._send(pkt_set_orientation(mount_id, pan_invert, slider_invert,
                                       has_slider, zoom_invert, lanc_zoom,
                                       tilt_invert, look_at_mode,
                                       slider_tilt_deg, slider_end_margin_mm))

    def send_e_stop(self, mount_id: int = MOUNT_BROADCAST) -> bool:
        """E-STOP bypasses the send queue for minimum latency.  False if it could not
        be sent.

        Logged, sent or not.  An E-STOP that did nothing used to look in the log like
        one that was never pressed (2026-12-23)."""
        sent = self._bridge.send_immediate(pkt_e_stop(mount_id))
        self.e_stopped.emit(mount_id)          # after it: nothing here may delay it
        if sent is False:
            log.warning("E-STOP pressed, but NOT SENT to %s: no connection to the hub",
                        _whom(mount_id))
            self.not_sent.emit(True)
            return False
        log.info("E-STOP sent to %s", _whom(mount_id))
        return True

    def send_get_status(self, mount_id: int) -> None:
        self._send(pkt_get_status(mount_id))

    def send_get_state(self, mount_id: int) -> None:
        self._send(pkt_get_state(mount_id))

    def ask_position(self, mount_id: int) -> None:
        """Where are its axes?  The answer is state(mount_id).position: a mount says it when
        it is asked, and only then."""
        self._send(pkt_get_position(mount_id))

    def send_store_pos(self, mount_id: int, slot: int) -> None:
        self._send(pkt_store_pos(mount_id, slot))

    def send_clear_pos(self, mount_id: int, slot: int) -> None:
        self._send(pkt_clear_pos(mount_id, slot))

    def send_goto_slot(self, mount_id: int, slot: int, pt_preset: int = 2,
                       sl_preset: int = 2, axis_mask: int = 0x0F) -> None:
        """Recall a stored position by slot index.
        pt_preset / sl_preset: speed presets for pan/tilt and slider/zoom respectively,
          so each axis group moves at its own configured speed rather than sharing one.
        axis_mask 0x0F = all axes (default).
        axis_mask 0x04 = slider only — CV-tracking mode, leaves pan/tilt under CV control.
        """
        self._send(pkt_goto_slot(mount_id, slot, pt_preset, sl_preset, axis_mask))

    def send_set_active_preset(self, mount_id: int, axis_group: AxisGroup,
                                preset: int) -> None:
        self._send(pkt_set_active_preset(mount_id, axis_group, preset))

    # Consecutive unacknowledged ack-tracked commands before a mount is called
    # unresponsive.  Three, against a ~4 s idle probe, means ~12 s of being told
    # things and doing none of them — long enough not to trip on one lost frame,
    # short enough to notice before an operator reaches for the joystick.
    UNACKED_LIMIT = 3

    @staticmethod
    def _subject_key(s):
        """Identity of a solved subject: its name and where it solved to."""
        return (s.name, round(s.x_mm), round(s.y_mm), round(s.z_mm))

    def _log_solved_subjects(self, mid: int, prev: list, now: list) -> None:
        """Say where a subject solved, when that changes.

        The mount's own account of a solve goes to its USB serial, which nothing
        reads at the rig, so a calibration that landed 5 m in front and one that
        landed behind the rail looked identical from here.  SUBJECT_LIST is
        polled every few seconds, hence "on change" rather than on arrival.

        `prev` may still be the initial [None] * MAX_SUBJECTS — a mount that has
        not sent a list yet — so entries are checked before use rather than
        assumed to be records.
        """
        try:
            was = {self._subject_key(s) for s in (prev or []) if s and s.valid}
            for s in now:
                if s and s.valid and self._subject_key(s) not in was:
                    log.info(f"SUBJECT cam{mid}: '{s.name}' solved at "
                             f"x={s.x_mm:.0f} y={s.y_mm:.0f} z={s.z_mm:.0f} mm "
                             f"({abs(s.z_mm):.0f} mm {'behind' if s.z_mm < 0 else 'in front of'} the rail)")
        except Exception as e:
            # Never let a log line cost the caller anything.  Reported as this
            # app's fault, which is what it would be.
            log.warning("SUBJECT logging failed for mount %d: %s", mid, e)

    def _set_mount_online(self, mount_id: int, *,
                          connected: bool | None = None,
                          unresponsive: bool | None = None,
                          why: str) -> bool:
        """Update presence, emitting only when the EFFECTIVE state changes.

        A mount is online to the operator when it is both heard (connected) and
        acting on what it is told (not unresponsive).  Those two flags were
        written at six separate sites, each deciding for itself whether to
        signal — and one of them set connected = True while skipping the signal
        whenever unresponsive happened to be set.  From that point the mount was
        online internally and greyed on screen, and neither "if not st.connected"
        nor "if not was_connected" could ever fire again to correct it, because
        both had just been satisfied.  A genuinely active mount stayed greyed
        for the rest of the session — a different one each launch, depending on
        which mount's first packet landed inside that window.

        Note `connected` still means HEARD.  The idle probe deliberately keeps
        polling a heard-but-unresponsive mount, because an ACK is the only thing
        that clears unresponsive.

        Every change is logged as one PRESENCE line: what the operator now sees,
        how long the last state lasted, and `why`, which the caller says.  On
        2026-10-02 the operator watched cam2 grey out mid-concert and the log
        held nothing about it: it had to be dug out of which mounts the idle
        probe skipped.  Greying out is WARNING, coming back is INFO.

        Returns True if the effective state changed.
        """
        st = self._states.get(mount_id)
        if st is None:
            return False
        before = st.connected and not st.unresponsive
        if connected is not None:
            if st.connected and not connected:         # when it is back it may have been off
                self._homing.forget(mount_id)
            st.connected = connected
        if unresponsive is not None:
            st.unresponsive = unresponsive
        after = st.connected and not st.unresponsive
        if after == before:
            return False
        now = time.monotonic()
        lasted = ""
        held = 0.0
        if st.presence_since is not None:
            held = now - st.presence_since
            lasted = " after %s %s" % (_human_s(held), "active" if before else "greyed")
            if after and st.radio_before is not None:
                st.greyed_s += held
        st.presence_since = now
        # A mount being powered up or flashed greys and comes back as it boots:
        # counted for its START-UP line, not logged.  Its first appearance is.
        quiet = bool(lasted) and self._starting_up(mount_id, now)
        st.grey_untold = quiet and not after
        if after:
            if quiet:
                self._bridge.startup.fold(mount_id, "back", held)
            else:
                log.info("PRESENCE cam%d ACTIVE%s — %s", mount_id, lasted, why)
        else:
            # Kept from the FIRST grey-out until the mount's next HEALTH, so
            # flapping twice before it reports is one account of both.
            if st.radio_before is None:
                st.radio_before = st.radio_now
                st.greyed_s = 0.0
            if not quiet:              # quiet: counted when it ends (grey_untold)
                log.warning("PRESENCE cam%d GREYED%s — %s", mount_id, lasted, why)
        (self.mount_connected if after else self.mount_disconnected).emit(mount_id)
        return True

    def _starting_up(self, mid: int, at: float) -> bool:
        """Was this mount being powered up or flashed at `at`?  What it does
        then goes into one START-UP line (startup_quiet), not the log.  False
        on a link that does not keep track, as the tests' stand-in hub."""
        s = getattr(self._bridge, "startup", None)
        return bool(s and s.quiet(mid, at))

    def _why_silent(self, mid: int, now_ms: float) -> str:
        """Why a mount that stopped answering greyed out, as far as the PC can
        tell at that moment: how long it has been silent, what it last sent,
        and whether the others are still answering.  That last part is the
        one that places the fault — this mount's own link, or the hub and
        the PC's way to it."""
        st = self._states[mid]
        last = (" — the last thing it sent was %s" % _cmd_name(st.last_heard_cmd)
                if st.last_heard_cmd is not None else "")
        what = ("nothing heard from it for %.1f s (the limit is %.1f s%s)"
                % ((now_ms - st.last_pong_ms) / 1000, HEARTBEAT_TIMEOUT_MS / 1000, last))
        if not self._bridge.connected:
            return "%s.  The PC has no connection to the hub, so this is not cam%d." % (what, mid)
        others = [m for m, o in self._states.items() if m != mid and o.connected]
        answering = [m for m in others
                     if (now_ms - self._states[m].last_pong_ms) <= HEARTBEAT_TIMEOUT_MS]
        if answering:
            names = ", ".join("cam%d" % m for m in answering)
            return ("%s.  %s still answering, so the PC and the hub are fine: "
                    "this is cam%d's own link." % (what, names, mid))
        if others:
            return ("%s.  No other mount is answering either, so this is the hub "
                    "or the PC's link to it, not cam%d." % (what, mid))
        # The hub reports on itself every second, so it can be the comparison.
        hub = getattr(self._bridge, "silent_for", None)
        if hub and hub() > 2.5:
            return ("%s.  The hub itself has gone silent too, so this is the hub "
                    "or the PC's link to it, not cam%d." % (what, mid))
        return "%s.  No other mount is on to compare with." % what

    def _note_radio_health(self, mid: int, pkt: Packet) -> None:
        """Keep the mount bridge's own counters, and after a grey-out, log what
        they say its radio went through in the gap.

        The PC sees only silence; the mount knows whether its sends were
        failing, whether it restarted ESP-NOW, whether it rebooted.  Its first
        HEALTH after coming back carries all three, so the presence log gets
        the mount's side as well as the PC's.
        """
        try:
            h = decode_health(pkt.payload)
        except ParseError:
            return                     # bridge.py logs the undecodable report
        if h.node_name != "bridge":
            return
        st = self._states[mid]
        rep = NodeReport(h.uptime_s, h.tx_fail, h.reset_reason, time.monotonic())
        now = (rep, bridge_reinits(h.node_u32))
        st.radio_now = now
        was = st.radio_before
        if was is None or not (st.connected and not st.unresponsive):
            return                     # no account owed, or still greyed
        st.radio_before = None
        if self._starting_up(mid, rep.at):
            return                     # a grey-out of its start-up: not told
        gap = _human_s(st.greyed_s)
        # Not just "uptime went down": a flash then a power cycle boots twice
        # inside one report, and was told as "no reboot" (2026-10-07).
        why = rebooted(was[0], rep)
        if not why and held_up(was[0], rep, st.presence_since):
            # Built before it came back, and delivered late with a satellite's
            # backlog (2026-10-08): it cannot say what happened after it was
            # built.  The next report can.
            st.radio_before = was
            return
        if why:
            log.info("PRESENCE cam%d — its own account of the %s greyed: it "
                     "rebooted in the gap (up %d s now)", mid, gap, rep.uptime_s)
            return
        failed = (rep.tx_fail - was[0].tx_fail) % 0x10000      # tx_fail is 16 bits
        restarts = now[1] - was[1]
        if now[1] == 15 and restarts == 0:
            restarted = "ESP-NOW restarts unknown (its count is at the 15 cap)"
        elif restarts:
            restarted = ("ESP-NOW restarted once" if restarts == 1
                         else "ESP-NOW restarted %d times" % restarts)
        else:
            restarted = "no ESP-NOW restart"
        tail = ("" if failed or restarts else
                ": its radio saw nothing wrong, so the silence was on the way to it")
        log.info("PRESENCE cam%d — its own account of the %s greyed: %d send%s "
                 "failed, %s, no reboot%s", mid, gap, failed,
                 "" if failed == 1 else "s", restarted, tail)

    def resync_presence(self) -> None:
        """Re-announce every mount's presence as it currently stands.

        Presence reaches the UI as transitions, and the UI subscribes to those
        signals AFTER the bridge is already connected — MainWindow.__init__
        connects the bridge around 230 lines before it connects these signals.
        A mount whose first packet lands inside that window has its transition
        emitted into a void, and since presence only changes on a transition,
        nothing afterwards corrects it: the row stays greyed for the whole
        session with the mount plainly working and its data arriving.

        This makes the UI's view a function of the current state rather than of
        an event it had to be present to hear.  Call it once the signals are
        wired, and on reconnect.
        """
        for mid, st in self._states.items():
            online = st.connected and not st.unresponsive
            (self.mount_connected if online else self.mount_disconnected).emit(mid)

    def _note_tracked_send(self, mount_id: int) -> None:
        st = self._states.get(mount_id)
        if not st or not st.connected:
            return
        now = time.monotonic()
        if self._listening_since(now) >= now:
            return                     # its answers may be there, and nobody reads them
        st.unacked += 1
        if st.unacked >= self.UNACKED_LIMIT and not st.unresponsive:
            self._set_mount_online(
                mount_id, unresponsive=True,
                why=("still heard, but its last %d commands went unacknowledged: "
                     "it is not acting on what it is told.  It will keep sending "
                     "health, which alone would make it look connected"
                     % st.unacked))

    def send_get_config(self, mount_id: int) -> None:
        """Request speed presets and orientation from a mount."""
        self._send(pkt_get_config(mount_id))
        self._note_tracked_send(mount_id)

    def send_cam_autofocus(self, mount_id: int) -> None:
        """Instantaneous autofocus on that mount's Blackmagic camera.

        Fire-and-forget: the mount ACKs receiving the command, but there is no
        acknowledgement from the CAMERA — the Blackmagic control protocol has
        none.  Whether the camera link is up at all is in CMD_HEALTH, logged as
        "BLE PAIRED", so a camera that is off does not look like a dead mount.
        """
        self._note_cam(mount_id, "autofocus", True)
        self._send(pkt_cam_autofocus(mount_id))

    def _log_cam_param(self, mount_id: int, raw: bytes, upd: dict) -> None:
        """Name every distinct camera parameter this mount reports, once each.

        Gain and white balance have now gone missing twice, and both times the
        question "is the camera even reporting them?" was answered by reasoning
        rather than by looking — wrongly, both times.  The frames are already
        arriving here, so the answer costs one dict and one log line per
        parameter, and lands in comms.log where it can actually be read: the
        mount's serial port is inside the enclosure on a rig.

        Logged when the VALUE changes, not once per parameter.  It was once per
        parameter, and that turned this instrument into a third way of being
        misled: asked "did the camera report ISO while gain was being changed?"
        the log said nothing, so ISO was diagnosed twice as an app-side fault
        when the camera had in fact been reporting every step.  A parameter
        re-reported unchanged still stays quiet, which is all the flood control
        the 5 s replay needed.
        """
        if len(raw) < 6:
            return
        if raw[4:6] == bytes((9, 0)):
            self._log_cam_power(mount_id, raw)       # every one, repeats included
        key = (mount_id, raw[4], raw[5])
        value = describe_cam_param(raw)
        first = key not in self._cam_params_seen
        if not first and self._cam_params_seen[key] == value:
            return
        self._cam_params_seen[key] = value
        if not first and (raw[4], raw[5]) in CAM_MEASUREMENTS:
            return          # recorded once here; _log_cam_power() has the rest

        # Logging on change is right for a setting and useless for a MEASUREMENT.
        # The battery voltage ticks by a millivolt every few seconds, and on its
        # own it was 215 of 328 lines — two thirds of the log, burying the ISO
        # and aperture changes it exists to show.  A parameter is allowed a few
        # changes a minute; past that it says so once and goes quiet until the
        # minute rolls, so a chatty measurement cannot drown a real event.
        now = time.monotonic()
        start, count, quiet = self._cam_param_rate.get(key, (now, 0, False))
        if now - start >= _CAM_CHANGE_WINDOW_S:
            start, count, quiet = now, 0, False
        count += 1
        if count > _CAM_CHANGE_BUDGET:
            self._cam_param_rate[key] = (start, count, True)
            if not quiet:
                log.info("CAM PARAM cam%d category=%d parameter=%d — changing "
                         "continuously (%s); further changes quiet for %ds",
                         mount_id, raw[4], raw[5], value, int(_CAM_CHANGE_WINDOW_S))
            return
        self._cam_param_rate[key] = (start, count, quiet)
        log.info("CAM PARAM cam%d category=%d parameter=%d len=%d — %s%s",
                 mount_id, raw[4], raw[5], len(raw), describe_cam_param(raw),
                 "" if first else "   (changed)")

    def _log_cam_power(self, mount_id: int, raw: bytes) -> None:
        """The camera's supply voltage: see comms/cam_power.py."""
        if len(raw) < 14 or raw[6] != BMD_TYPE_I16:
            return
        v = [int.from_bytes(raw[i:i + 2], "little", signed=True) for i in (8, 10, 12)]
        power = self._cam_power.setdefault(mount_id, CamPower())
        for line in power.note(*v, time.monotonic(), time.strftime("%H:%M:%S")):
            log.log(logging.WARNING if line.low else logging.INFO,
                    "CAM POWER cam%d — %s", mount_id, line.text)

    def send_cam_iso(self, mount_id: int, iso: int) -> None:
        self._note_cam(mount_id, "iso", int(iso))
        self._send(pkt_cam_iso(mount_id, iso))

    def send_cam_white_balance(self, mount_id: int, kelvin: int,
                               tint: int | None = None) -> None:
        """Temperature, and tint if the caller has one.

        Tint is carried in the same command as the temperature, so it has to be
        sent either way. Callers with no tint control (the everyday dialog) omit
        it and the camera's last reported tint is resent unchanged rather than
        zeroed; the Advanced panel owns a tint box and passes it explicitly.
        """
        if tint is None:
            st = self._states.get(mount_id)
            tint = st.cam_tint if st and st.cam_tint is not None else 0
        self._note_cam(mount_id, "white_balance", int(kelvin))
        self._note_cam(mount_id, "tint", int(tint))
        self._send(pkt_cam_white_balance(mount_id, kelvin, int(tint)))

    def send_set_stall_threshold(self, mount_id: int, axis: Axis,
                                  threshold: int, find_speed: int | None = None) -> None:
        """Set and persist a StallGuard threshold on the mount, and the speed a find
        runs at if there is one."""
        self._send(pkt_set_stall_threshold(mount_id, axis, threshold, find_speed))

    def send_save_speeds(self, mount_id: int,
                         pt_presets: list[tuple[int, int]],
                         sl_presets: list[tuple[int, int]],
                         zm_preset:  tuple[int, int]) -> None:
        self._send(pkt_save_speeds(mount_id, pt_presets, sl_presets, zm_preset))

    # ------------------------------------------------------------------
    # Public — v2 look-at / subject commands
    # ------------------------------------------------------------------

    def send_get_subjects(self, mount_id: int) -> None:
        """Request the full subject list from a mount."""
        self._send(pkt_get_subjects(mount_id))

    def send_add_subject_start(self, mount_id: int, subject_id: int, name: str) -> None:
        """Begin a 2-point subject calibration (moves slider to home)."""
        self._send(pkt_add_subject_start(mount_id, subject_id, name))

    def send_add_subject_set_a(self, mount_id: int) -> None:
        """Record observation A (at slider home) and move to slider max."""
        self._send(pkt_add_subject_set_a(mount_id))

    def send_add_subject_set_b(self, mount_id: int) -> None:
        """Record observation B (at slider max) and solve subject 3D position."""
        self._send(pkt_add_subject_set_b(mount_id))

    def send_add_subject_abort(self, mount_id: int) -> None:
        """Abort an in-progress subject calibration."""
        self._send(pkt_add_subject_abort(mount_id))

    def send_delete_subject(self, mount_id: int, subject_id: int) -> None:
        """Delete a subject by ID (0-7) from the mount's EEPROM."""
        self._send(pkt_delete_subject(mount_id, subject_id))

    def send_set_ref(self, mount_id: int, subject_id: int = 0xFF) -> None:
        """Set the angular reference frame.
        subject_id 0xFF → manual reference (pan=0°, tilt=0° at current position).
        subject_id 0-7  → compute reference from geometry using known subject.
        """
        self._send(pkt_set_ref(mount_id, subject_id))

    def send_set_slider_move(self, mount_id: int,
                              start_mm: float, end_mm: float,
                              speed_preset: int = 2) -> None:
        """Define the slider traversal for the next look-at move (stored in EEPROM)."""
        self._send(pkt_set_slider_move(mount_id, start_mm, end_mm, speed_preset))

    # ── Blackmagic camera control, full surface ──────────────────────────
    # Fire-and-forget, every one of them.  The protocol has no acknowledgement,
    # so there is nothing to await and nothing to retry against — see the note
    # at the top of camera_advanced_dialog.py.
    # Axis bits in PositionPayload.moving_mask.
    _AX_PAN, _AX_TILT, _AX_SLIDER, _AX_ZOOM = 1, 2, 4, 8

    def _note_cam(self, m: int, key: str, value) -> None:
        """Remember a value we sent, under the name the camera would report it by.

        Same names as decode_cam_status produces, so cam_known() can merge the
        two dicts and let anything the camera actually said win.
        """
        st = self._states.get(m)
        if st is not None:
            st.cam_sent[key] = value
            st.cam_sent_at[key] = time.monotonic()

    def send_cam_lift(self, m, r, g, b, y):
        self._note_cam(m, "lift", (r, g, b, y));    self._send(pkt_cam_lift(m, r, g, b, y))

    def send_cam_gamma(self, m, r, g, b, y):
        self._note_cam(m, "gamma", (r, g, b, y));   self._send(pkt_cam_gamma(m, r, g, b, y))

    def send_cam_gain_cc(self, m, r, g, b, y):
        self._note_cam(m, "gain_cc", (r, g, b, y)); self._send(pkt_cam_gain(m, r, g, b, y))

    def send_cam_offset(self, m, r, g, b, y):
        self._note_cam(m, "offset", (r, g, b, y));  self._send(pkt_cam_offset(m, r, g, b, y))

    def send_cam_contrast(self, m, pivot, adj):
        self._note_cam(m, "contrast", (pivot, adj)); self._send(pkt_cam_contrast(m, pivot, adj))

    def send_cam_luma_mix(self, m, mix):
        self._note_cam(m, "luma_mix", mix);         self._send(pkt_cam_luma_mix(m, mix))

    def send_cam_hue_sat(self, m, hue, sat):
        self._note_cam(m, "hue_sat", (hue, sat));   self._send(pkt_cam_hue_sat(m, hue, sat))

    def send_cam_focus(self, m, pos):
        self._note_cam(m, "focus", pos);            self._send(pkt_cam_focus(m, pos))

    def send_cam_iris(self, m, norm):
        self._note_cam(m, "iris", norm);            self._send(pkt_cam_iris(m, norm))

    def send_cam_zoom_norm(self, m, norm):
        self._note_cam(m, "zoom", norm);            self._send(pkt_cam_zoom_norm(m, norm))

    def send_cam_shutter_speed(self, m, den):
        self._note_cam(m, "shutter_speed", den);    self._send(pkt_cam_shutter_speed(m, den))

    def send_cam_shutter_angle(self, m, deg):
        self._note_cam(m, "shutter_angle", deg);    self._send(pkt_cam_shutter_angle(m, deg))

    # Not on the Advanced panel: the Pocket 4K has no built-in ND filters.
    # Kept for camera bodies that do.
    def send_cam_nd(self, m, stop):
        self._note_cam(m, "nd", stop);              self._send(pkt_cam_nd(m, stop))

    def send_cam_cc_reset(self, m):
        # The camera returns every correction parameter to its neutral, so the
        # remembered values have to go too, or the panel would show the old
        # grade next time it opened.
        st = self._states.get(m)
        if st is not None:
            for k in ("lift", "gamma", "gain_cc", "offset", "contrast",
                      "luma_mix", "hue_sat"):
                st.cam_sent.pop(k, None)
                st.cam_adv.pop(k, None)
        self._send(pkt_cam_cc_reset(m))

    def send_cam_zoom_speed(self, m, spd):      self._send(pkt_cam_zoom_speed(m, spd))
    def send_cam_auto_iris(self, m):            self._send(pkt_cam_auto_iris(m))
    def send_cam_record(self, m, on: bool) -> None:
        """Start or stop recording.  Nothing is assumed about the result:
        cam_recording only moves when the camera reports the transport mode,
        so a Record button that lights up is a camera that IS rolling, not one
        that was asked to."""
        self._send(pkt_cam_transport(m, TRANSPORT_RECORD if on else TRANSPORT_PREVIEW))

    def send_cam_tally(self, m, brightness: float, lamp: str = "both") -> None:
        """Tally lamp brightness, 0.0 off to 1.0 full.

        BRIGHTNESS, not a program/preview colour: the red/green state on a
        Blackmagic camera arrives over SDI and this rig has no SDI path to
        it.  Turning the lamp up and down is what the Bluetooth link offers.
        """
        fn = {"front": pkt_cam_tally_front,
              "rear":  pkt_cam_tally_rear}.get(lamp, pkt_cam_tally)
        self._note_cam(m, f"tally_{lamp}", float(brightness))
        self._send(fn(m, brightness))

    def send_cam_auto_wb(self, m):              self._send(pkt_cam_auto_wb(m))
    def send_cam_restore_auto_wb(self, m):      self._send(pkt_cam_restore_auto_wb(m))

    def cam_known(self, mount_id: int) -> dict:
        """Everything known about this camera's settings, most recent account wins.

        Per parameter, whichever is newer: what the camera last reported, or
        what this app last sent.  Not "the camera always wins" — the camera
        reports only a few of these parameters and then falls silent, so an old
        report would override a new setting for ever and the control would
        spring back to it every time the panel refreshed.  A camera that really
        has moved since reports again, and wins by being newer.
        """
        st = self._states.get(mount_id)
        if st is None:
            return {}
        heard = dict(st.cam_adv)
        # These three live in named fields rather than cam_adv, because the
        # everyday dialog reads them; fold them in so a caller has one dict.
        if st.cam_wb is not None:
            heard["white_balance"] = st.cam_wb
        if st.cam_tint is not None:
            heard["tint"] = st.cam_tint
        if st.cam_iso is not None:
            heard["iso"] = st.cam_iso

        known = dict(st.cam_sent)
        for k, v in heard.items():
            if k not in known or st.cam_heard_at.get(k, 0.0) >= st.cam_sent_at.get(k, 0.0):
                known[k] = v
        return known

    def cam_ble_state(self, mount_id: int):
        """None = no camera support, "unpaired", False = link down, True = ready.

        Same source the ordinary camera dialog reads, so the two cannot disagree
        about whether a camera is there — which they would if this asked a
        different question of a different object.
        """
        b = getattr(self, "_bridge", None)
        return b.cam_ble_link(mount_id) if b is not None else None

    def send_start_look_at_move(self, mount_id: int, subject_id: int,
                                 direction: int, speed_preset: int = 2,
                                 repeat: bool = False) -> None:
        """Start a look-at move toward the min (direction=0) or max (direction=1) limit.

        repeat=True hands the whole run to the mount: it flips direction and
        starts the next leg itself when one ends.  This app then does nothing
        further — see _on_look_at_status_from_mount, which used to drive it.
        """
        self._send(pkt_start_look_at_move(mount_id, subject_id, direction,
                                          speed_preset, repeat))

    def send_start_slide(self, mount_id: int, direction: int,
                         speed_preset: int = 2) -> None:
        """◀/▶ with no subject: run the slider to the min (direction=0) or max
        (direction=1) end and leave pan/tilt alone — see pkt_start_slide."""
        self._send(pkt_start_slide(mount_id, direction, speed_preset))

    def send_start_run(self, mount_id: int) -> None:
        """Have the MOUNT cycle its stored positions (STATUS byte [10] says it is).
        Only for a mount whose STATUS carries that byte — see run_flags."""
        self._send(pkt_start_run(mount_id))

    def send_stop_run(self, mount_id: int) -> None:
        """End the mount's run, either kind — see pkt_stop_run."""
        self._send(pkt_stop_run(mount_id))

    def send_switch_subject(self, mount_id: int, subject_id: int) -> None:
        """Switch to a different subject mid look-at move."""
        self._send(pkt_switch_subject(mount_id, subject_id))

    # ------------------------------------------------------------------
    # Incoming packet handler  (called from bridge RX thread)
    # ------------------------------------------------------------------

    def _on_packet(self, pkt: Packet) -> None:
        # Guard against packets arriving after the Qt C++ object has been
        # destroyed during app shutdown (bridge RX thread outlives the QObject).
        try:
            self._states  # cheap attribute access — raises RuntimeError if deleted
        except RuntimeError:
            return

        # Hub-level pairing packets carry the hub sentinel (0xFE), so they must
        # be handled BEFORE the 1-5 mount guard below.
        if pkt.cmd == Cmd.MC_PC_TRACK:
            lost = decode_mc_pc_track_lost(pkt.payload)
            if lost is not None:
                self.cv_track_lost.emit(*lost)
            return
        if pkt.cmd == Cmd.MOUNT_TABLE:
            try:
                self._mount_table = decode_mount_table(pkt.payload)
                self.mount_table_updated.emit(list(self._mount_table))
            except Exception as e:
                log.error(f"MOUNT_TABLE decode failed: {e}")
            return
        if pkt.cmd == Cmd.MOUNT_ROUTE:
            try:
                route = decode_mount_route(pkt.payload)
                changed = (route != self._mount_route)
                first   = not self._route_logged
                self._mount_route = route
                if changed:
                    self.mount_route_updated.emit(list(route))
                # Which base each mount is on has only ever existed in the UI.
                # That left comms.log unable to tell a mount whose signal is
                # DEGRADING from one that is ALTERNATING between two bases —
                # they look identical in the rssi column, and mount 5 swinging
                # 13 dB between consecutive samples on 2026-08-11 could have
                # been either.  Logged on change, plus once at startup so a log
                # that begins mid-session still says where everything is.
                if changed or first:
                    self._log_route()
            except Exception as e:
                log.error(f"MOUNT_ROUTE decode failed: {e}")
            return
        if pkt.cmd == Cmd.SAT_NAMES:
            try:
                names = decode_sat_names(pkt.payload)
                self._log_satellites(names, decode_sat_ips(pkt.payload))
                if names != self._sat_names:
                    self._sat_names = names
                    self.sat_names_updated.emit(dict(names))
                    # The route almost always arrives BEFORE the names — the hub
                    # sends both in answer to one request, routes first — so the
                    # first route line reads "via SAT 1" for a satellite that is
                    # perfectly well named a moment later.  Say it again now
                    # that it can be said properly; "via Foyer" is the whole
                    # point of the names existing.
                    if self._route_logged and any(self._mount_route):
                        self._log_route()
            except Exception as e:
                log.error(f"SAT_NAMES decode failed: {e}")
            return
        if pkt.cmd == Cmd.PAIR_CONFLICT:
            try:
                self.pair_conflict.emit(decode_pair_conflict(pkt.payload))
            except Exception as e:
                log.error(f"PAIR_CONFLICT decode failed: {e}")
            return
        # Names are the hub's, for any camera number — including ones this app
        # does not show, which NameSync keeps and ignores.
        if pkt.cmd == Cmd.NAMES:
            try:
                cam, name, slots = decode_names(pkt.payload)
                self.names_received.emit(cam, name, slots)
            except Exception as e:
                log.error(f"NAMES decode failed: {e}")
            return
        if pkt.cmd == Cmd.NAMES_REV:
            try:
                self.names_rev_received.emit(decode_names_rev(pkt.payload))
            except Exception as e:
                log.error(f"NAMES_REV decode failed: {e}")
            return

        # A line for each change: which camera was on air is what a fault at a show is
        # looked up against afterwards.
        if pkt.cmd == Cmd.ON_AIR:
            try:
                marks = on_air.decode_marks(pkt.payload)
                if self._on_air.hear(marks):
                    log.info("ON AIR: %s", marks)
                    self.on_air_changed.emit()
            except Exception as e:
                log.error(f"ON_AIR decode failed: {e}")
            return
        if pkt.cmd == Cmd.LOCATION:
            try:
                loc = locations.decode(pkt.payload)
                before = self.locations.all
                if self.locations.hear(loc):
                    for n in sorted(set(before) - set(self.locations.all)):
                        log.info("LOCATION %d is no longer there", n + 1)
                    if str(before.get(loc.number)) != str(loc):
                        log.info("LOCATION %d: %s", loc.number + 1, loc)
                self.location_heard.emit(loc)
            except Exception as e:
                log.error(f"LOCATION decode failed: {e}")
            return
        if pkt.cmd == Cmd.MULTIVIEW:
            return                                     # for the multicam tracker

        mid = pkt.mount_id
        if mid < 1 or mid > NUM_MOUNTS:
            return

        st = self._states[mid]

        # ANY packet from a mount proves it is alive.  Until now only STATUS and
        # PONG set this, so a mount could sit ACKing GET_CONFIG every four
        # seconds — its speeds populating the UI perfectly — while the app still
        # showed it greyed out as disconnected.  That is what the dimmed camera
        # rows were: the app had the data and was ignoring the evidence.
        #
        # It also could not recover on its own, because the idle probe only
        # polls mounts already believed connected, so a mount that missed the
        # one PONG at startup was skipped by the very thing that would have
        # noticed it.  Restarting the app was the only cure.
        #
        # Deliberately before the per-command handling, so it covers ACK, NACK,
        # POSITION, CAM_STATUS and anything added later.
        # ...but "alive" is not "usable".  A mount that is heard and does not
        # ACK stays greyed until an ACK arrives, or its own health packets would
        # walk it straight back to looking connected — which is exactly how 79%
        # command loss displayed as a perfectly healthy mount 4.
        if not st.connected:
            self._set_mount_online(
                mid, connected=True,
                why=("first heard since the app started (%s)" if st.presence_since is None
                     else "heard from again (%s)") % _cmd_name(pkt.cmd))
            self._send(pkt_get_state(mid))     # as the STATUS path does
        st.last_pong_ms = time.monotonic() * 1000
        st.last_heard_cmd = pkt.cmd
        if pkt.cmd == Cmd.HEALTH:
            self._note_radio_health(mid, pkt)

        if pkt.cmd == Cmd.MOUNT_EVENT and len(pkt.payload) >= MOUNT_EVENT_PAYLOAD_LEN:
            # A mount explaining, after the fact, why it restarted itself.  It
            # cannot say so at the time — while isolated it cannot transmit at
            # all, and the restart clears the counters — so this is carried
            # across the reboot in RTC memory.  WARNING level: a mount that had
            # to rescue itself is worth noticing even when it came back.
            b = bytes(pkt.payload)
            kind = b[0]
            txf  = (b[1] << 8) | b[2]
            rei  = (b[3] << 8) | b[4]
            rx_s = (b[5] << 8) | b[6]
            tx_s = (b[7] << 8) | b[8]
            ref  = (b[9] << 8) | b[10]
            err  = (b[11] << 8) | b[12]
            wifi = b[13]
            if kind == MOUNT_EVENT_LINK_RUN:
                # Not a restart: a run of unanswered sends the mount came out of
                # by itself, told the moment a send got through again.
                if len(b) < MOUNT_EVENT_LINK_PAYLOAD_LEN:
                    log.warning("MOUNT EVENT cam%d link-run report too short "
                                "(%d bytes)", mid, len(b))
                    return
                if self._starting_up(mid, time.monotonic()):
                    return             # sends lost while it booted: not news
                lines = _link_run_text(decode_mount_link_run(b[MOUNT_EVENT_PAYLOAD_LEN:]))
                if len(b) >= MOUNT_EVENT_LINK_PAYLOAD_LEN_V2:
                    lines += _link_radio_text(
                        decode_mount_link_radio(b[MOUNT_EVENT_LINK_PAYLOAD_LEN:]))
                log.warning("MOUNT EVENT cam%d %s", mid, lines[0])
                for more in lines[1:]:
                    log.warning("MOUNT EVENT cam%d   %s", mid, more)
                return
            if kind in (MOUNT_EVENT_NOMEM_REBOOT, MOUNT_EVENT_NOMEM_CURED):
                lines = _nomem_event_text(kind, b, txf, rei, ref, err)
                # The radio up to the stall (since 2026-10-07): carried across
                # the reboot, and timed against the first refusal.
                if len(b) >= MOUNT_EVENT_NOMEM_PAYLOAD_LEN_V2:
                    lines += _link_radio_text(
                        decode_mount_link_radio(b[MOUNT_EVENT_NOMEM_PAYLOAD_LEN:]),
                        anchor="the first refusal", what="stall")
                log.warning("MOUNT EVENT cam%d %s", mid, lines[0])
                for more in lines[1:]:
                    log.warning("MOUNT EVENT cam%d   %s", mid, more)
                return
            if kind == MOUNT_EVENT_TX_WEDGE_REBOOT:
                # The escalation, and the only remedy with evidence behind it:
                # 99 WiFi-level restarts on one mount changed nothing, and one
                # reboot cleared the same fault for hours at identical signal.
                log.warning(
                    "MOUNT EVENT cam%d REBOOTED to clear a TX wedge — the "
                    "WiFi-level restart did not hold (%d tried since boot) | "
                    "%d sends failed, %d stack reinits | %s",
                    mid, wifi, txf, rei, _espnow_err_text(ref, err))
                return
            if kind == MOUNT_EVENT_TX_WEDGE:
                # Not a restart: the mount recovered itself without rebooting.
                # Worth a WARNING all the same — this is the failure that used
                # to persist silently for an hour because the mount was only
                # half-dead and the isolation rule needed it fully dead.
                log.warning(
                    "MOUNT EVENT cam%d RECOVERED A ONE-WAY TX WEDGE with a "
                    "WiFi-level restart (%d since boot) | it was still "
                    "receiving normally, so the isolation restart could never "
                    "have fired | %d sends failed over %ds, %d stack reinits "
                    "| %s",
                    mid, wifi, txf, tx_s, rei, _espnow_err_text(ref, err))
                return
            what = ("isolated — no RX and no TX" if kind == MOUNT_EVENT_ISOLATED
                    else f"kind {kind}")
            # RX silence is pinned to the mount's 2-minute restart threshold by
            # construction, so it is the GAP that means something: TX dying
            # first, then RX following, is a stack going down in stages rather
            # than a mount driving out of range.
            gap = tx_s - rx_s
            when = (f", TX died {gap}s before RX" if gap > 0 else "")
            log.warning("MOUNT EVENT cam%d RESTARTED ITSELF: %s | at the time: "
                        "txfail %d, %d stack reinits, RX silent %ds, TX silent %ds%s"
                        " | %s",
                        mid, what, txf, rei, rx_s, tx_s, when,
                        _espnow_err_text(ref, err))
            return

        if pkt.cmd == Cmd.RF_REPORT and len(pkt.payload) >= RF_REPORT_PAYLOAD_LEN:
            b = bytes(pkt.payload)
            sig = [int.from_bytes(b[i:i+1], "big", signed=True) for i in range(6)]
            rmin, rmean, rmax, nmin, nmean, nmax = sig
            n    = (b[6] << 8) | b[7]
            drop = (b[8] << 8) | b[9]  if len(b) >= 10 else 0
            txa  = (b[10] << 8) | b[11] if len(b) >= 14 else 0
            txf  = (b[12] << 8) | b[13] if len(b) >= 14 else 0
            # Every line stays, but a mount powered up or flashed lately is
            # booting, so what would be a warning is not.
            warn = log.info if self._starting_up(mid, time.monotonic()) else log.warning
            if drop:
                # Heard, MAC-acknowledged, then thrown away because the
                # application queue was full.  The sender sees a successful send
                # and the command never happens — both ends reporting success
                # for something that did not occur.
                warn("RF cam%d: receive queue FULL — %d frames dropped "
                     "after being received (a dropped command is never "
                     "acknowledged, so it reads as a mount ignoring it)",
                     mid, drop)
            if not n:
                warn("RF cam%d: heard NOTHING in the last window", mid)
                return
            # SNR is the number that decides it.  A link fails on signal-to-
            # noise, not signal: -59 dBm on a -95 dBm floor has 36 dB of margin
            # and the same -59 on a -65 dBm floor has six.  Those are identical
            # in the rssi column and want opposite remedies.
            snr = rmean - nmean
            worst = rmin - nmax          # the moment the frames actually died
            # The floor is AGC-relative, not absolute: on 2026-08-11 mount 4
            # reported -99 while hearing -79, and mounts 1 and 5 reported -90
            # while hearing -48 and -41.  A receiver at high gain reports a
            # different floor from one turned down.  So this reads as "high in
            # any gain state", and the number to watch is a mount's own floor
            # MOVING, not one mount against another.
            verdict = ("interference — the noise floor is up, not the signal down"
                       if nmax > -75 else
                       "quiet band — the noise floor is where it should be")
            # 10 dB, not 20.  20 was a guess and it cried wolf immediately:
            # mount 4 sat at 18-19 dB for an hour, warning on every line, while
            # failing 4 sends in 160 s.  802.11b at 1 Mbps needs roughly 4-10 dB,
            # so below 10 is genuinely thin and above it is not worth a colour.
            fn = warn if worst < 10 else log.info
            # TX as a RATE.  Only failures were counted before, which cannot be
            # read on a mount that transmits more than its neighbours — and the
            # one with a camera does, by roughly three times.  A percentage
            # compares across mounts; a raw count only compares across time on
            # the same mount.
            tx = ""
            if txa:
                tx = "  | TX %d sent, %d did not go out (%.2f%%)" % (
                    txa, txf, 100.0 * txf / txa)
            fn("RF cam%d: rssi %d/%d/%d  noise %d/%d/%d  (min/mean/max, dBm) "
               "| SNR %d dB, worst %d dB over %d frames | %s%s",
               mid, rmin, rmean, rmax, nmin, nmean, nmax, snr, worst, n, verdict, tx)
            return

        if pkt.cmd == Cmd.STATUS:
            try:
                s = decode_status(pkt.payload)
                was_online = st.connected and not st.unresponsive
                self._set_mount_online(mid, connected=True, why="heard from (STATUS)")
                st.last_pong_ms = time.monotonic() * 1000
                st.state       = s.state
                st.flags       = s.flags
                st.has_slider  = s.has_slider
                st.look_at_mode = s.look_at_mode

                # REMOVED: Assignment of pan, tilt, slider, zoom 
                # as they are no longer in the decoded StatusPayload.

                # Extended STATUS fields (these are still present!)
                st.active_pt_preset   = s.active_pt_preset
                st.active_sl_preset   = s.active_sl_preset
                st.slot_occupied_mask = s.slot_occupied_mask
                st.slot_at_mask       = s.slot_at_mask
                st.target_slot        = s.target_slot
                # Only when this STATUS actually carried byte [9].  A 9-byte
                # STATUS says nothing about the look-at subject, so leave the
                # last known value alone rather than clobbering it with "none".
                if s.la_subject_present:
                    st.active_subject_id = s.active_la_subject  # 0-7 or 0xFF (none)
                st.run_flags = s.run_flags

                if not was_online:
                    # Request full state so slot coordinates are populated via STATE_REPORT
                    self._send(pkt_get_state(mid))
                    # Request subject list for mounts in look-at mode so the UI
                    # shows which subject slots are already stored on the Teensy.
                    if st.has_slider and st.look_at_mode:
                        self._send(pkt_get_subjects(mid))
                self.mount_status_updated.emit(mid)
            except Exception as e:
                log.warning(f"Bad STATUS from mount {mid}: {e}")

        elif pkt.cmd == Cmd.CAM_STATUS:

            # The camera reports whatever it likes, whenever it likes — including

            # changes made on the camera body.  That is the point: the UI shows the

            # camera's truth, not an echo of our own commands.

            raw = bytes(pkt.payload)

            upd = decode_cam_status(raw)

            self._log_cam_param(pkt.mount_id, raw, upd)

            if upd:

                st = self._states.get(pkt.mount_id)

                if st:

                    if "recording" in upd:
                        was = st.cam_recording
                        st.cam_recording = upd["recording"]
                        if was != st.cam_recording:
                            log.info("CAM%d %s", pkt.mount_id,
                                     "RECORDING" if st.cam_recording else "stopped recording")
                            self.cam_recording_changed.emit(pkt.mount_id,
                                                           bool(st.cam_recording))
                    if "iso" in upd:           st.cam_iso  = upd["iso"]

                    if "white_balance" in upd: st.cam_wb   = upd["white_balance"]

                    if "tint" in upd:          st.cam_tint = upd["tint"]

                    # Everything else the camera volunteers, kept by name for
                    # the advanced panel.  Stored even when nothing is currently
                    # displaying it: the camera reports what it likes, and a
                    # parameter nobody reads today is still the only evidence
                    # that a command landed, because the protocol acknowledges
                    # nothing.

                    for k, v in upd.items():

                        if k not in ("iso", "white_balance", "tint"):

                            st.cam_adv[k] = v

                    # When the camera said it, for every key including the three
                    # above.  cam_known() compares this against cam_sent_at to
                    # decide which is the more recent account of a parameter.

                    now = time.monotonic()

                    for k in upd:

                        st.cam_heard_at[k] = now

                    self.cam_status_received.emit(pkt.mount_id)


        elif pkt.cmd == Cmd.LIMITS_FOUND:
            try:
                lf = decode_limits_found(pkt.payload)
                if lf.axis == Axis.SLIDER:
                    st.slider_min = lf.min_steps
                    st.slider_max = lf.max_steps
                elif lf.axis == Axis.ZOOM:
                    st.zoom_min = lf.min_steps
                    st.zoom_max = lf.max_steps
                # The readings go in before the signal, so a slot that reads
                # them sees this find's and not the last one's.  And into the
                # log: a tuning session is otherwise only on the operator's
                # screen, and "what did the zoom read at its end on Tuesday"
                # is the question a log check gets asked.
                st.last_limit_find = lf.report
                if lf.report is not None:
                    log.info(describe_limit_find(mid, lf))
                self._homing.limits(mid, lf.axis, lf.min_steps, lf.max_steps, ended=True)
                self.homing_changed.emit(mid)
                self.limits_found.emit(mid, int(lf.axis), lf.min_steps, lf.max_steps)
            except Exception as e:
                log.warning(f"Bad LIMITS_FOUND from mount {mid}: {e}")

        elif pkt.cmd == Cmd.FIND_RUN:
            try:
                run = decode_find_run(pkt.payload)
                log.info(describe_find_run(mid, run))
                self._homing.asked(mid, run.axis)      # by whom does not matter
                self.homing_changed.emit(mid)
                self.find_run_received.emit(mid, run)
            except Exception as e:
                log.warning(f"Bad FIND_RUN from mount {mid}: {e}")

        elif pkt.cmd == Cmd.HOME_COMPLETE:
            try:
                axis = decode_home_complete(pkt.payload)
                # It comes after a homing that failed too, which has just said that
                # the limits are gone.  So they are in the line.
                lo, hi = ((st.slider_min, st.slider_max) if axis == Axis.SLIDER
                          else (st.zoom_min, st.zoom_max))
                log.info(f"HOME COMPLETE cam{mid} {axis_word(axis)}: "
                         + (f"limits {lo} to {hi}" if lo or hi else "it has no limits"))
                self._homing.complete(mid, axis)
                self.homing_changed.emit(mid)
                self.home_complete.emit(mid, int(axis))
                self._send(pkt_get_state(mid))         # where its limits are now
            except Exception as e:
                log.warning(f"Bad HOME_COMPLETE from mount {mid}: {e}")

        elif pkt.cmd == Cmd.STATE_REPORT:
            try:
                sr = decode_state_report(pkt.payload)
                # Lightweight 6-byte STATE_REPORT has slots=[None]*10 —
                # preserve existing slot coordinates rather than overwriting.
                if any(s is not None for s in sr.slots):
                    st.slots = list(sr.slots)
                st.slot_occupied_mask = sr.slot_occupied_mask
                st.slot_at_mask       = sr.slot_at_mask
                st.active_pt_preset   = sr.active_pt_preset
                st.active_sl_preset   = sr.active_sl_preset
                if sr.slider_min_steps != 0 or sr.slider_max_steps != 0:
                    st.slider_min = sr.slider_min_steps
                    st.slider_max = sr.slider_max_steps
                if sr.zoom_min_steps != 0 or sr.zoom_max_steps != 0:
                    st.zoom_min = sr.zoom_min_steps
                    st.zoom_max = sr.zoom_max_steps
                self._homing.limits(mid, Axis.SLIDER, sr.slider_min_steps, sr.slider_max_steps)
                self._homing.limits(mid, Axis.ZOOM,   sr.zoom_min_steps,   sr.zoom_max_steps)
                self.homing_changed.emit(mid)
                self.state_report_received.emit(mid)
            except Exception as e:
                log.warning(f"Bad STATE_REPORT from mount {mid}: {e}")

        elif pkt.cmd == Cmd.CONFIG_REPORT:
            try:
                cr = decode_config_report(pkt.payload)
                # Report the rail geometry when it changes.  A flash bumps
                # EEPROM_MAGIC and silently resets the tilt to 0, which leaves
                # pan tracking fine and tilt almost flat — a failure that looks
                # like bad tracking rather than lost config.  GET_CONFIG is
                # polled every ~2 s, so log only on change.
                prev_cr = st.last_config_report
                if (prev_cr is None
                        or abs(prev_cr.slider_tilt_deg - cr.slider_tilt_deg) > 0.05):
                    note = ("level — correct for a horizontal rail; if this rail "
                            "is inclined, a flash has reset it"
                            if abs(cr.slider_tilt_deg) < 0.05 else "inclined")
                    log.info(f"RAIL cam{mid}: slider tilt {cr.slider_tilt_deg:+.1f}° ({note})")
                st.look_at_mode = cr.look_at_mode
                st.last_config_report = cr   # cache for config dialog pre-population
                self.config_report_received.emit(mid, cr)
            except Exception as e:
                log.warning(f"Bad CONFIG_REPORT from mount {mid}: {e}")

        # ── v2 look-at packets ──────────────────────────────────────────
        elif pkt.cmd == Cmd.SUBJECT_LIST:
            try:
                subjects = decode_subject_list(pkt.payload)
            except Exception as e:
                log.warning(f"Bad SUBJECT_LIST from mount {mid}: {e}")
            else:
                # Store and publish FIRST.  Logging is a nicety; the subject
                # list is what the UI draws its borders from, and an exception
                # raised while logging must not cost the app the packet.  It
                # did: a crash here skipped both lines below, so st.subjects
                # kept its initial [None] * 8, which then crashed the next one
                # the same way — a permanent loop that also blamed the mount
                # for a fault in this file.
                prev = st.subjects
                st.subjects = subjects
                self.subject_list_received.emit(mid)
                self._log_solved_subjects(mid, prev, subjects)

        elif pkt.cmd == Cmd.LOOK_AT_STATUS:
            try:
                la = decode_look_at_status(pkt.payload)
                st.look_at_status = la
                st.active_subject_id = la.subject_id
                self.look_at_status_updated.emit(mid)
            except Exception as e:
                log.warning(f"Bad LOOK_AT_STATUS from mount {mid}: {e}")

        elif pkt.cmd == Cmd.REF_CONFIRMED:
            try:
                rc = decode_ref_confirmed(pkt.payload)
                # Fields are pan_deg/tilt_deg — this read pan_ref_deg and threw
                # every single time, since the initial commit.  The signal's own
                # comment names them correctly; only these two reads were wrong.
                log.info("REF CONFIRMED cam%d: pan=%.2fdeg tilt=%.2fdeg",
                         mid, rc.pan_deg, rc.tilt_deg)
                st.ref_deg = (rc.pan_deg, rc.tilt_deg)
                self.ref_confirmed.emit(mid, rc.pan_deg, rc.tilt_deg)
            except Exception as e:
                log.warning(f"Bad REF_CONFIRMED from mount {mid}: {e}")

        elif pkt.cmd == Cmd.CALIB_PROMPT:
            try:
                step = decode_calib_step(pkt.payload)
                # Subject calibration is a handshake — the mount prompts, the
                # operator acts, the app answers — and only the app's half was
                # ever recorded.  A setup that stalls therefore shows SET_B with
                # no SET_A before it and nothing to say why, which is exactly
                # what the 2026-08-19 attempt left behind.
                log.info("CALIB PROMPT cam%d: %s%s", mid, step.prompt.name,
                         "" if not step.third else
                         " (for the third aim, at the end left out)" if step.at_end else
                         " (for the third aim, in the middle)")
                miss = decode_subject_miss(pkt.payload)
                if miss is not None and not (step.solved and step.solved.three):
                    log.info(describe_subject_miss(mid, miss))
                for line in describe_subject_solved(mid, step.solved) if step.solved else ():
                    log.info(line)
                self.calib_prompt_received.emit(mid, step)
            except Exception as e:
                log.warning(f"Bad CALIB_PROMPT from mount {mid}: {e}")

        elif pkt.cmd == Cmd.LA_MOVE_DIR:
            # Hub-injected packet: direction byte 0=◀(min), 1=▶(max), 0xFF=stopped
            if pkt.payload:
                self.la_move_dir_received.emit(mid, pkt.payload[0])

        elif pkt.cmd == Cmd.POSITION:
            try:
                pos = decode_position(pkt.payload)
                st.position = pos
                st.position_at = time.monotonic()      # after it: another thread reads the two
                self.position_updated.emit(mid, pos)
            except Exception as e:
                log.warning(f"Bad POSITION from mount {mid}: {e}")

        elif pkt.cmd == Cmd.ACK:
            # Proof the mount is not just audible but ACTING on what it is told.
            st.unacked = 0
            if st.unresponsive:
                self._set_mount_online(mid, unresponsive=False,
                                       why="acknowledged a command again")

        elif pkt.cmd == Cmd.PONG:
            self._set_mount_online(mid, connected=True, why="answered the heartbeat (PONG)")
            st.last_pong_ms = time.monotonic() * 1000
            # No GET_STATUS here.  This turned one heartbeat into two downlink
            # frames per mount — ping out, pong back, status request out — and
            # measuring the relay showed the two of them were 95% of everything
            # it carried: PING x60 and GET_STATUS x60 per 10 s against 126 frames
            # total.  Half of that was the app asking a question it had just
            # provoked itself into asking.
            #
            # It is also now redundant: the mount sends STATUS when state
            # CHANGES, plus a 5 s refresh, so polling on every pong asks for
            # something already volunteered.  A pong proves the mount is alive,
            # which is all a pong was ever for.

        elif pkt.cmd == Cmd.NACK:
            try:
                n = decode_nack(pkt.payload)
                # Name the refusal.  NO_REF in particular has an action attached
                # to it, and "err=6" does not carry that to whoever is at the
                # rig wondering why a calibration will not start.
                if int(n.error) == int(NackError.NO_REF):
                    log.warning("NACK from mount %d: no session reference — "
                                "run Set Ref (0/0) before calibrating a subject "
                                "or starting a look-at move. The reference is "
                                "cleared by a reboot or a firmware flash.", mid)
                else:
                    log.warning(f"NACK from mount {mid}: seq={n.nacked_seq} err={n.error}")
                self.nack_received.emit(mid, n.nacked_seq, int(n.error))
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Heartbeat
    # ------------------------------------------------------------------

    def _listening_since(self, now: float) -> float:
        """Since when the app has asked and read without standing still itself (rounds.py).
        `now` if it is held up at this moment."""
        reads = getattr(self._bridge, "reading_since", None)
        return max(self._beats.since(now), reads(now) if reads else 0.0)

    def _beat(self) -> None:
        """The heartbeat's timer.  It comes late only if the window itself stood still."""
        stood = self._beats.come_round(time.monotonic())
        if stood:
            log.warning("PC APP: the window stood still for %.1f s.  That was this computer, "
                        "not the hub or a mount.", stood)
        self._heartbeat()

    def _heartbeat(self) -> None:
        if self._bridge.connected:
            self._dropped.clear()
            self._ask_the_mounts()
        else:
            # Ask again on the next connection, and say the route again with
            # it: a reconnect is exactly when the layout may have changed
            # underneath us, and repeating it costs one line.
            self._asked_for_table = False
            self._route_logged    = False
            self._on_air.forget()
            self.locations.forget()

        # With or without a hub.  Until 2026-12-24 this was left out without one,
        # so every mount went on showing active for as long as the hub was away.
        now_ms = time.monotonic() * 1000
        # What stood still before that was the app: each mount has its three seconds afresh.
        listening_ms = 1000 * self._listening_since(now_ms / 1000)
        silent = [mid for mid, st in self._states.items()
                  if st.connected
                  and now_ms - max(st.last_pong_ms, listening_ms) > HEARTBEAT_TIMEOUT_MS]
        # Every reason first, against the states as they stood: when the hub
        # goes, all five time out in this one pass, and judged one by one the
        # last would find no mount left "on" to compare with.
        whys = {mid: self._why_silent(mid, now_ms) for mid in silent}
        for mid in silent:
            # unresponsive is cleared too: it describes a mount that is
            # heard and not acting.  Leaving it set on one that has gone
            # silent means the next packet re-enters as "heard but still
            # unresponsive" and cannot come back online until an ACK, which
            # is exactly how a live mount used to stay greyed.
            self._set_mount_online(mid, connected=False, unresponsive=False, why=whys[mid])

        # A homing that an E-STOP broke off, and one that never began, say nothing.
        for mid, st in self._states.items():
            if st.connected and st.state == MountState.FINDING_LIMITS:
                self._homing.at_it(mid)
        for mid in self._homing.over():
            self.homing_changed.emit(mid)
            self._send(pkt_get_state(mid))

        # Each start-up that is over, in one line; then, since a start-up's
        # grey-outs are not logged, one still going when it ends is said now:
        # switched off again, or it never came up properly.
        startup = getattr(self._bridge, "startup", None)
        for line in (startup.poll(now_ms / 1000) if startup else []):
            log.info(line)
        for mid, st in self._states.items():
            if st.grey_untold and not self._starting_up(mid, now_ms / 1000):
                st.grey_untold = False
                log.warning("PRESENCE cam%d GREYED at the end of its start-up — %s",
                            mid, self._why_silent(mid, now_ms))

    def _ask_the_mounts(self) -> None:
        """What the heartbeat sends."""
        # Ask once per connection for the hub's pairing table.  The hub answers
        # with the table, the ROUTES and the satellite names together, and until
        # now nothing requested any of it except the pairing dialog — so a
        # session where nobody opened that dialog never learned which base each
        # mount was on, and the route logging added for exactly that question
        # sat waiting for a packet that was never going to arrive.
        if not self._asked_for_table:
            self._asked_for_table = True
            self.request_mount_table()
            self.ask_locations()

        self._send(pkt_ping(MOUNT_BROADCAST))

        # Idle probe — keep the OUT pipe exercised so a wedge is detected while
        # the system sits unattended, not only when the user next acts.  Only
        # fires when no tracked command has gone out recently, so it adds nothing
        # during active operation.  GET_CONFIG is read-only and ack-tracked.
        if self._bridge.seconds_since_tracked_tx() >= IDLE_PROBE_INTERVAL_S:
            for mid in self.cams:
                if self._states[mid].connected:
                    self.send_get_config(mid)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _send(self, data: bytes) -> bool:
        """False without a connection to the hub.  The command is dropped then: a
        mount must not move later for a button pressed now."""
        if self._bridge.connected:
            self._bridge.send(data)
            return True
        mid, name = data[_PKT_OFF_MOUNT], _cmd_name(data[_PKT_OFF_CMD])
        if name == "PING" or "GET" in name.split("_"):
            return False           # nobody pressed anything: the app asks again by itself
        self.refuse(mid, name)
        return False

    def refuse(self, mount_id: int, what: str) -> None:
        """Say that something pressed was not sent, for want of a hub."""
        if (mount_id, what) not in self._dropped:      # a stick sends twenty a second
            self._dropped.add((mount_id, what))
            log.warning("NOT SENT to %s, no connection to the hub: %s", _whom(mount_id), what)
        self.not_sent.emit(False)
