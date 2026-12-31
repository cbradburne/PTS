"""
Bridge — connection to the ESP32 hub.

Supports two transports:
  - Serial  : USB serial port to a directly-connected ESP32 (dev/bench use)
  - TCP     : WiFi TCP socket to the ESP32 hub AP (production use)

The public API is identical regardless of transport:

    bridge = Bridge()
    bridge.on_packet(my_callback)

    bridge.connect("COM5")                    # serial
    bridge.connect_tcp("192.168.4.1", 7777)   # TCP (hub AP default)

    bridge.send(packet_bytes)         # queued, non-blocking
    bridge.send_immediate(bytes)      # direct write, bypasses queue (E-STOP)
    bridge.disconnect()
    bridge.connected                  # bool property
"""
from __future__ import annotations

import socket
import threading
import queue
import time
import logging
from collections import Counter
from datetime import datetime, timedelta
from typing import Callable, Optional

import serial
import serial.tools.list_ports

import background_writer
from .protocol import (PacketReader, Packet, Cmd, decode_health, bridge_reinits, ParseError,
                       build_packet, sets_moving, MOUNT_BROADCAST,
                       HEALTH_FLAG_BLE_BUILD, HEALTH_FLAG_BLE_LINK,
                       HEALTH_FLAG_CAM_WR_ERR,
                       HEALTH_FLAG_CAM_SUBSCR,
                       HEALTH_FLAG_CAM_RX,
                       HEALTH_FLAG_CAM_UNPAIRED, HEALTH_FLAG_CAM_CACHE_FULL,
                       HEALTH_NODE_SATELLITE, SAT_ADDR_BASE, decode_sat_names,
                       decode_mount_route, NUM_MOUNTS, CB_STALL_MS,
                       ESPNOW_TX_QUEUE_CEILING,
                       SAT_DOWNLINK_PAYLOAD_LEN, SAT_DOWNLINK_MIN_LEN,
                       decode_mount_outage, EspnowRejectCode, HEALTH_PACE_OFF,
                       describe_cam_fail, MC_SOURCES,
                       decode_sat_ips, decode_hub_net, HUB_NET_PAYLOAD_LEN,
                       HUB_NET_LINK_UP, HUB_NET_LINK_FULL, HUB_NET_LINK_COUNTED,
                       HUB_NET_LINK_100, HUB_NET_LINK_10, HUB_NET_TO_HUB,
                       HUB_NET_TO_ALL, HUB_NET_TO_GROUP, HUB_NET_P_ARP,
                       HUB_NET_P_UDP4, HUB_NET_P_TCP4, HUB_NET_P_IP4,
                       HUB_NET_P_UDP6, HUB_NET_P_IP6, HUB_NET_P_OTHER)
from .reboot_check import NodeReport, rebooted, wrapped
from .rounds import Rounds
from .startup_quiet import StartupQuiet, start_up_reason, START_UP_S
from .fw_update import is_taking
from .fw_versions import FirmwareWatch, decode_fw_record

log = logging.getLogger(__name__)

PacketCallback = Callable[[Packet], None]

HUB_DEFAULT_HOST = "192.168.4.1"
HUB_DEFAULT_PORT = 7777

# ── Diagnostic command logging ─────────────────────────────────────────────
# High-rate periodic traffic is suppressed from the per-command TX/ACK log so
# the interesting user-initiated commands (speed presets, gotos, stores,
# look-at, etc.) stand out.  These are the only ones tracked for ACK round-trip.
_TX_QUIET_CMDS = frozenset({
    int(Cmd.JOG), int(Cmd.GET_STATUS), int(Cmd.PING), int(Cmd.GET_STATE),
    int(Cmd.GET_POSITION),   # answered with CMD_POSITION; asked 10 times a second by
                             # position_log.py, whose own log lines tell the rest
    # Hub-scoped, answered with a MOUNT_TABLE push rather than an ACK.  Tracked,
    # it reported "CMD hub 0/1 acknowledged (0.000%)" at WARNING once per
    # connection — a warning that is always wrong, which is how a log teaches
    # people to skim past warnings.
    int(Cmd.GET_MOUNT_TABLE),
    # Hub-control, fire-and-forget — the hub does not ACK these, so they must NOT
    # be ACK-tracked or they would themselves look like wedged commands.
    int(Cmd.HUB_REINIT_ESPNOW), int(Cmd.HUB_RESTART),
    # CV Track's claim on a camera: hub-scoped, never ACKed, and sent every
    # second while it tracks.  The tracking loop logs when it starts and ends.
    int(Cmd.MC_PC_TRACK),
    # A board's new firmware: hundreds a second, answered with CMD_FW_STATE.
    # updater.py logs each update.
    int(Cmd.FW_CTRL), int(Cmd.FW_DATA),
    # Answered with the settings; mount_manager.py logs a change of them.
    int(Cmd.LOCATION),
})
# Hub-scoped and answered with the names themselves (CMD_NAMES, and the
# NAMES_REV beacon moving) rather than an ACK.  Logged — the TX line is the
# only record that a rename went out — but not ACK-tracked: tracked, the
# names sync read "CMD hub 0/3 acknowledged (0.000%)" at WARNING on the bench
# (2026-09-27), the same always-wrong warning GET_MOUNT_TABLE had above.
_TX_UNACKED_CMDS = frozenset({int(Cmd.NAMES_GET), int(Cmd.NAME_SET)})

# Packet byte offsets (see protocol.py packet format)
_PKT_OFF_MOUNT = 3
_PKT_OFF_SEQ_HI = 4
_PKT_OFF_SEQ_LO = 5
_PKT_OFF_CMD = 6


def _cmd_name(cmd_val: int) -> str:
    try:
        return Cmd(cmd_val).name
    except ValueError:
        return f"0x{cmd_val:02X}"


def _kb(n: int) -> str:
    """Bytes as k, with a decimal below 10k — where a WiFi buffer (~1.6k) is
    the difference between a free block that fits one and one that does not."""
    return f"{n / 1024:.1f}k" if n < 10 * 1024 else f"{n // 1024}k"


def _where(params: dict) -> str:
    """The hub's address, as the operator set it."""
    return (params['port'] if params['type'] == 'serial'
            else f"{params['host']}:{params['port']}")


class _Away:
    """What the log says while there is no hub.  There is an attempt every second,
    all night if need be, so not each gets a line: a reason gets one when it is new,
    and then there is one every ten minutes."""

    AGAIN_S = 600.0

    def __init__(self, never: bool, every_s: float) -> None:
        self._since = self._told = time.monotonic()
        self._tries = 0
        self._reasons: set[str] = set()
        if never:
            log.warning("No hub yet — trying again every %.1fs", every_s)
        else:
            log.warning("Transport lost — reconnecting in %.1fs", every_s)

    def tried(self, why: str) -> None:
        """One more attempt, and why it failed ("" if it did not)."""
        self._tries += 1
        now = time.monotonic()
        if not why or (why in self._reasons and now - self._told < self.AGAIN_S):
            return
        if why not in self._reasons:
            log.warning(f"Auto-reconnect failed: {why}")
        else:
            log.warning("Still no hub after %s: %d attempts, the last: %s",
                        timedelta(seconds=round(now - self._since)), self._tries, why)
        self._reasons.add(why)
        self._told = now

    def over(self) -> None:
        log.info("The hub is there after %s, at attempt %d",
                 timedelta(seconds=round(time.monotonic() - self._since)), self._tries)


# ---------------------------------------------------------------------------
# Transport abstractions
# ---------------------------------------------------------------------------

class _SerialTransport:
    """Wraps a pyserial Serial object with a uniform read/write interface."""

    BAUD = 921600
    # The most the hub can have waiting for this port: SERIAL_TX_BUF in its
    # sketch, and two USB packets on their way.
    HUB_HOLDS = 8192 + 2 * 64

    def __init__(self, port: str, read_timeout: float = 0.05):
        # NOTE: pyserial asserts DTR on open, which the ESP32-S3's native USB
        # treats as "host connected" — the hub needs it to send (with
        # setTxTimeoutMs(0) it drops TX when DTR is low).  Asserting DTR also
        # resets the hub on open (reset reason USB), which is the cause of the
        # reconnect→reboot cascade — but that has to be fixed HUB-side (disable
        # the USB-CDC auto-reset), not by dropping DTR here, or the hub goes mute.
        self._s = serial.Serial(port, baudrate=self.BAUD, timeout=read_timeout)
        self._alive = True

    def read(self, n: int) -> bytes:
        try:
            # What is here, or the first byte to come.  Asked for n, pyserial waits
            # until it has all n or the timeout is over, so whatever a mount said
            # was up to 100 ms old when the app saw it.
            return self._s.read(max(1, min(n, self._s.in_waiting)))
        except (serial.SerialException, OSError, TypeError):
            # Port handle died underneath us — USB re-enumeration (hub
            # reboot / watchdog reset) or cable glitch.  Windows surfaces
            # this as "ClearCommError failed (PermissionError(13, ...))".
            # pyserial leaves is_open True after this, so we must track
            # liveness ourselves or the RX loop never reconnects.
            # (TypeError: in_waiting on a port that disconnect() has just closed.)
            self._alive = False
            return b""

    def read_waiting(self) -> tuple[bytes, float]:
        """What the hub had waiting when the port was opened (Bridge._set_aside
        says why), and how many seconds its first byte took.

        It comes in one go, so a pause ends it: a read that waited (USB_READ_TIMEOUT)
        and brought nothing.  With several mounts on there may be no pause: then the
        size of the hub's buffer ends it, or a second.  The hub reports on itself
        every second, so that is how long the first byte is waited for.

        The clock must not end it between two looks at the port.  At first it did,
        after 0.3 s without a byte.  At the start of 2026-12-24 18:24:15 none was seen
        in that time, and all the old messages came right after it, as news.  Why is
        not known, but a thread that keeps Python to itself meanwhile is enough.
        """
        old, first, opened = b"", 0.0, time.monotonic()
        while len(old) < self.HUB_HOLDS and self.alive:
            got = self.read(self.HUB_HOLDS - len(old))
            took = time.monotonic() - opened
            if got:
                first = first if old else took
                old += got
                if took > first + 1.0:
                    break
            elif old or took > 1.2:
                break
        return old, first

    def write(self, data: bytes) -> None:
        try:
            self._s.write(data)
            self._s.flush()
        except (serial.SerialException, OSError):
            self._alive = False
            raise   # callers log the TX failure; RX loop sees alive=False and reconnects

    def mark_dead(self) -> None:
        """Flag the transport as dead WITHOUT closing the OS handle.  Lets a
        thread other than the RX loop (e.g. the health monitor) request a
        reconnect without racing the RX loop's close() — pyserial's Windows
        close() is not safe to call from two threads at once."""
        self._alive = False

    def close(self) -> None:
        self._alive = False
        try:
            if self._s.is_open:
                self._s.close()
        except (serial.SerialException, OSError, AttributeError, TypeError):
            # Closing an already-dead handle can raise on Windows.  pyserial's
            # serialwin32 close() additionally throws AttributeError/TypeError
            # if its overlapped structures were already torn down (e.g. a
            # double close) — swallow those so a close never kills the caller.
            pass

    @property
    def alive(self) -> bool:
        return self._alive and self._s.is_open


class _TcpTransport:
    """Wraps a TCP socket with a uniform read/write interface."""

    def __init__(self, sock: socket.socket):
        self._sock = sock
        self._alive = True
        # This PC's own address on the hub's network, so the hub's report of
        # who is sending it traffic can name this machine.
        try:
            self.local_ip: str | None = sock.getsockname()[0]
        except OSError:
            self.local_ip = None

    def read(self, n: int) -> bytes:
        try:
            data = self._sock.recv(n)
            if not data:
                # Remote closed the connection
                self._alive = False
            return data
        except socket.timeout:
            return b""
        except OSError:
            self._alive = False
            return b""

    def write(self, data: bytes) -> None:
        try:
            self._sock.sendall(data)
        except OSError:
            self._alive = False

    def mark_dead(self) -> None:
        """See _SerialTransport.mark_dead — flag dead without closing the socket
        so only the RX loop ever calls close()."""
        self._alive = False

    def close(self) -> None:
        self._alive = False
        try:
            self._sock.close()
        except OSError:
            pass

    @property
    def alive(self) -> bool:
        return self._alive


# ---------------------------------------------------------------------------
# Bridge
# ---------------------------------------------------------------------------

class Bridge:

    READ_TIMEOUT     = 0.1   # seconds — TCP: its reads, and its writes too
    USB_READ_TIMEOUT = 0.05  # seconds — USB: shorter than the time between two
                             # messages of a mount, so that read_waiting() ends
    RECONNECT_DELAY  = 1.0   # seconds before an auto-reconnect attempt (enough
                             # for the OS to release the serial handle); the
                             # reconnect retries on failure, so this can be short.

    # The monitor thread ticks at this rate to check for a wedged command link.
    # Detection latency is roughly WEDGE_DETECT_S, independent of the (slower)
    # health-log cadence below.
    MONITOR_TICK_S = 1.0
    # A tracked command to a mount that has ACKed before, left unacked this long,
    # means the PC→hub command path is wedged.  Steady-state ACKs are <0.3 s, so
    # a few seconds is a large margin; the post-connect grace below covers the
    # slower cold-start ACKs (~1–3 s) seen right after a (re)connect.
    WEDGE_DETECT_S = 3.0
    # Command ledger.  A command unanswered for this long is counted lost — well
    # past any ordinary round trip (steady state is 47-80 ms) and past the late
    # answers that the wedge dict throws away.
    CMD_DEADLINE_S = 10.0
    # Acknowledged, but slowly enough that an operator would have noticed. A
    # separate count from lost, because "it worked eventually" and "it never
    # happened" feel identical at the time and want different fixes.
    CMD_SLOW_MS    = 750.0
    CMD_REPORT_S   = 300.0
    # A mount that has ACKED something within this window is NOT wedged, however
    # many other commands are outstanding.  The discriminator has to be the ACK,
    # not merely a packet arriving:
    #
    #   ACKing            → healthy.  A single lost ACK amid a steady stream is
    #                       packet loss, not a wedge; escalating it restarts the
    #                       hub and takes every mount down to cure nothing.
    #   sending, no ACKs  → hub→mount SEND wedge.  The mount is alive and its
    #                       health/STATUS keep arriving, but nothing we send
    #                       reaches it.  This is the real, dominant fault, and a
    #                       hub restart is the only confirmed cure — so this MUST
    #                       escalate.  Gating on "have we heard from it" instead
    #                       hid a rig-wide 4 h command outage on 2026-07-30 with
    #                       every mount at 0.4% ACK and not one WEDGE logged.
    #   fully silent      → mount-side fault, or gone.
    #
    # Healthy ACK cadence is one every ~3 s (the GET_CONFIG poll), so 15 s is a
    # wide margin over normal loss yet still catches a send wedge promptly.
    MOUNT_ACK_STALE_S = 15.0
    # A mount heard from within this window is PRESENT.  Beyond it, it is off or
    # gone, and nothing the hub does can help — restarting it would drop every
    # other mount to cure a camera someone has unplugged.  A live mount sends
    # STATUS at 10 Hz and health every 10 s, so 15 s of total silence is
    # unambiguous.  Without this the ladder restarted the hub whenever the only
    # deployed mount was switched off, which on a rig where mounts go out per
    # event is an ordinary end-of-day action.
    MOUNT_SILENT_S = 15.0
    # Don't run wedge detection for this long after a (re)connect — the first
    # command on a cold pipe can legitimately take 1–3 s to ACK.
    POST_CONNECT_GRACE_S = 6.0
    # Minimum gap between forced reconnects, so a reconnect that doesn't fix it
    # retries at a sane cadence instead of thrashing.
    RECONNECT_COOLDOWN_S = 8.0
    # On a serial wedge, first ask the hub to reinit its ESP-NOW (cheap, brief).
    HUB_REINIT_MIN_INTERVAL_S = 30.0
    # If the wedge persists this long, the reinit didn't clear it — escalate to a
    # full hub esp_restart() (the only confirmed cure; the wedge sits below the
    # ESP-NOW layer).  A restart drops all clients ~5s, so only as a last resort.
    HUB_RESTART_AFTER_S       = 30.0
    HUB_RESTART_MIN_INTERVAL_S = 90.0   # the hub takes several seconds to come back

    # The hub reports on itself every second, so this long with nothing at all
    # means that it has stopped sending.
    HUB_SILENT_S = 10.0

    # How often the hub reports on its loop and its USB port (LOOP_REPORT_MS in
    # its sketch), with a second to spare.
    HUB_LOOP_REPORT_S = 31.0

    # Diagnostic: how often the health-monitor thread logs a status snapshot.
    # Set to 0 to disable.  Lower it (e.g. 5) when actively reproducing a stall.
    HEALTH_LOG_INTERVAL = 30.0   # seconds

    # An E-STOP goes out at once, and again after these times: nobody answers one, so
    # one that is lost on the way, in the air for instance, would go unnoticed.  To a
    # mount that has stopped, another one is nothing new.
    STOP_AGAIN_S = (0.05, 0.15)
    _stops: tuple[tuple[float, bytes], ...] = ()      # to come: when, and what

    def _estops_for(self, data: bytes) -> int:
        """Goes up with every E-STOP for the mount that this packet is for.

        Everything queued carries the number of its moment.  An E-STOP goes past the
        queue, and a move that was still waiting there used to go out right after it and
        set the mount going again until the E-STOP's next time (2026-12-26)."""
        mount = data[_PKT_OFF_MOUNT] if len(data) > _PKT_OFF_CMD else None
        return self._estops[MOUNT_BROADCAST] + self._estops[mount]

    @property
    def startup(self) -> StartupQuiet:
        """Which mounts are starting up (powered up or flashed), so their
        grey-outs and reboots go into one START-UP line.  Made on first use,
        so a Bridge built without __init__, as the tests build it, has one."""
        s = self.__dict__.get("_startup")
        if s is None:
            s = self.__dict__["_startup"] = StartupQuiet()
        return s

    @property
    def firmware(self) -> FirmwareWatch:
        """Which firmware every board runs, from the health reports: Config >
        Mounts shows it.  Made on first use, like startup above."""
        w = self.__dict__.get("_firmware")
        if w is None:
            w = self.__dict__["_firmware"] = FirmwareWatch()
        return w

    @property
    def updater(self):
        """Gives the boards new firmware without a cable: updater.Updater."""
        u = self.__dict__.get("_updater")
        if u is None:
            from .updater import Updater
            u = self.__dict__["_updater"] = Updater(self)
        return u

    def __init__(self):
        self._transport: Optional[_SerialTransport | _TcpTransport] = None
        self._send_queue: queue.Queue[tuple[bytes, int]] = queue.Queue()   # and _estops_for() it
        self._estops: Counter = Counter()       # E-STOPs so far, by mount
        self._callbacks: list[PacketCallback] = []
        self._sent_cbs: list[Callable[[bytes, float], None]] = []
        self._reconnect_cbs: list[Callable] = []
        self._reader = PacketReader()
        self._running = False
        # The number of the link there is: one up with each new link, and with its
        # end.  The threads of a link run while it is that one (_mine).  Until
        # 2026-12-24 they went by _running alone, which a new link had set again
        # before they looked: each change of the connection in Settings left three
        # threads more, and each of those reconnected for itself.
        self._link_no = 0
        self._link_lock = threading.Lock()   # for which link that is; never held to send
        self._rx_thread: Optional[threading.Thread] = None
        self._tx_thread: Optional[threading.Thread] = None
        self._monitor_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._connected = False
        # Stored so the RX thread can auto-reconnect; cleared on explicit disconnect.
        self._reconnect_params: Optional[dict] = None

        # ── Diagnostic counters / timestamps (see _monitor_loop) ───────────
        # These let the health monitor distinguish "RX alive, TX dead" (the
        # reported "looks active but speed dials do nothing" stall) from a
        # full transport loss.  Plain ints — incremented from RX/TX threads;
        # GIL-atomic enough for diagnostics, no locking needed.
        self._rx_pkt_count    = 0       # packets successfully parsed + dispatched
        self._tx_queued_count = 0       # packets handed to send()
        self._tx_written_count = 0      # packets actually written to the wire
        self._last_rx_t: Optional[float] = None   # monotonic ts of last RX bytes
        # A read takes 0.1 s at most.  A mount is greyed after 3 s, and was last asked up to
        # a second before the reading stopped.
        self._reads = Rounds(1.0)
        self._last_tx_t: Optional[float] = None   # monotonic ts of last TX write

        # ── ACK round-trip tracking (the key stall discriminator) ──────────
        # Maps the seq of each interesting (non-periodic) command we send to
        # (sent_monotonic_ts, cmd_name).  When the matching ACK/NACK comes
        # back we log the round-trip and remove it.  If a command is written
        # to the wire but never ACKed, the hub never processed it — i.e. the
        # PC→hub link is wedged even though STATUS keeps flowing the other way.
        self._diag_lock = threading.Lock()
        # seq → (sent_monotonic_ts, cmd_name, mount_id)
        self._pending_acks: dict[int, tuple[float, str, int]] = {}
        # Command ledger — a RECORD, deliberately separate from _pending_acks.
        # That dict exists for wedge detection and prunes hard: when an ACK
        # arrives it deletes every earlier entry for the same mount, and an ACK
        # whose entry has gone is dropped without even being logged.  Sensible
        # for deciding "is this mount wedged right now"; useless as a history,
        # and reading it as one produced a 19% loss figure for a mount that had
        # simply been answering a little late.
        #
        # This answers the question that actually matters: of the commands sent
        # to a mount, how many did it acknowledge, and how quickly.  Nothing
        # prunes it but the deadline below.
        self._cmd_ledger: dict[int, tuple[float, int]] = {}   # seq -> (sent_t, mount)
        self._cmd_stat: dict[int, dict] = {}
        self._cmd_report_t = 0.0
        # Mounts known to be PRESENT (so an unacked command to them is a real
        # wedge, not just an absent mount we shouldn't reconnect-loop on).  A
        # mount counts as present if it has ACKed a command OR sent us any packet
        # (STATUS) — the latter is essential: a link that is wedged from the
        # moment we connect never lets the mount ACK, so without the STATUS
        # signal the detector would never fire and recovery would stay disabled
        # exactly when it's needed.  Phantom (non-existent) mounts send nothing,
        # so they still never appear here.
        self._acked_mounts: set[int] = set()
        self._rx_mounts: set[int] = set()   # mounts we've received any packet from
        # Wedge detection needs BOTH of these, because three situations look
        # the same from a missing ACK alone:
        #   ACKing                  -> healthy
        #   sending, but not ACKing -> hub→mount SEND wedge, must escalate
        #   not sending at all      -> the mount is off or gone; the hub is fine
        # _mount_last_ack answers the first, _mount_last_rx the third.  Keeping
        # only the ACK timestamp made a switched-off mount indistinguishable
        # from a wedge, and restarted the hub every time one was powered down.
        self._mount_last_ack: dict[int, float] = {}
        self._mount_last_rx:  dict[int, float] = {}
        self._tx_cmd_sent  = 0          # interesting commands written
        self._tx_cmd_acked = 0          # interesting commands ACKed/NACKed back
        self._last_forced_reconnect: float = 0.0
        self._last_hub_reinit_t: float = 0.0    # paces CMD_HUB_REINIT_ESPNOW sends
        self._last_hub_restart_t: float = 0.0   # paces CMD_HUB_RESTART escalation
        # last report seen per node name (uptime, failed sends, reset reason,
        # when it arrived): reboot_check.rebooted() reads a restart from it
        self._node_uptime: dict[str, NodeReport] = {}
        # mount_id -> BLE camera link state, from CMD_HEALTH; absent = no camera build
        self._cam_ble: dict[int, bool] = {}
        # Satellite slot → name, so a satellite's health line can be headed
        # "Foyer" rather than "SAT 1".  Empty until the hub sends SAT_NAMES.
        self._sat_names: dict[int, str] = {}
        # Which base each mount is on: 0 = this hub's radio, >0 = satellite slot.
        # All-zero until the hub sends MOUNT_ROUTE, which reads as "direct" and
        # so keeps the pre-existing verdict rather than suppressing it.
        self._mount_route: list[int] = [0] * NUM_MOUNTS
        # Last cumulative downlink ledger per satellite, so each line can be
        # reported as a delta rather than an ever-growing total.
        self._sat_dn_prev: dict[str, tuple] = {}
        # When each satellite last refused a downlink frame.  The wedge verdict
        # needs it: a mount behind a refusing relay is not a mount at fault, and
        # the two were being reported as the same thing.
        self._sat_refusing_t: dict[str, float] = {}
        # Same thing across restarts of THIS app: {node: {uptime_s, reset, at}}.
        self._node_state_prev: dict = self._node_state_load()
        self._node_state_cur:  dict = {}
        self._node_state_written: float = 0.0
        # Monotonic ts of the last (re)connect — starts the post-connect grace.
        self._last_connect_t: float = 0.0
        # Monotonic ts of the last ACK-tracked command written.  Lets the idle
        # probe (mount_manager) decide when to inject a probe so the OUT pipe is
        # exercised even when the user isn't operating the system.
        self._last_tracked_tx_t: float = 0.0

        # ── USB wedge host-vs-hub diagnostic (Cmd.HUB_DIAG from the hub) ────
        # The hub reports how many bytes/packets it has read from the PC.  During
        # a wedge: if these keep climbing while our commands go unacked, the stall
        # is hub-side; if they freeze while we're still sending, our bytes never
        # arrive — a host-side (Windows USB-CDC) OUT-pipe halt.
        self._hub_rx_bytes = 0
        self._hub_rx_pkts  = 0
        self._hub_diag_rx_t: Optional[float] = None         # last diag received
        self._hub_rx_last_advance_t: Optional[float] = None  # last time rx_bytes grew
        # Cumulative ghost STATUS frames the hub has dropped (rssi==0) — the
        # phantom-camera guard.  Reported in HUB_DIAG; surfaced in HEALTH.
        self._hub_ghost_drops = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def on_packet(self, cb: PacketCallback) -> None:
        """Register a callback for received packets. Called from RX thread."""
        self._callbacks.append(cb)

    def off_packet(self, cb: PacketCallback) -> None:
        """Deregister a previously registered packet callback."""
        try:
            self._callbacks.remove(cb)
        except ValueError:
            pass

    def on_sent(self, cb: Callable[[bytes, float], None]) -> None:
        """Register a callback for every frame written: the frame, and
        time.perf_counter() as it went out (monotonic() moves in steps of 16 ms on
        Windows).  Called from the TX thread, for an E-STOP from its sender's, so
        it must be quick."""
        self._sent_cbs.append(cb)

    def _tell_sent(self, data: bytes, t: float) -> None:
        for cb in self._sent_cbs:
            try:
                cb(data, t)
            except Exception as e:
                log.error(f"Sent-frame callback error: {e}")

    def on_reconnect(self, cb: Callable) -> None:
        """Register a callback invoked after a successful auto-reconnect.  Once
        is enough: the window does so at each connect."""
        if cb not in self._reconnect_cbs:
            self._reconnect_cbs.append(cb)

    def connect(self, port_name: str) -> bool:
        """Open a USB serial connection (bench / development use).  False if the hub
        is not there: from then on it is tried again and again, as after a loss."""
        return self._connect({'type': 'serial', 'port': port_name})

    def connect_tcp(self, host: str = HUB_DEFAULT_HOST,
                    port: int = HUB_DEFAULT_PORT) -> bool:
        """The same over TCP, to the ESP32 hub (production use)."""
        return self._connect({'type': 'tcp', 'host': host, 'port': port})

    def _connect(self, params: dict) -> bool:
        self._end_link()                # now: it may take 5 s to open the new one
        self._reconnect_params = params
        try:
            transport = self._open(params)
        except Exception as e:
            log.error(f"Connect failed ({_where(params)}): {e}")
            transport = None
        else:
            how = "serial" if params['type'] == 'serial' else "TCP"
            log.info(f"Connected via {how}: {_where(params)}")
        self._start(transport)
        return transport is not None

    def _open(self, params: dict) -> _SerialTransport | _TcpTransport:
        """The way to the hub.  Raises if it is not there."""
        if params['type'] == 'serial':
            return _SerialTransport(params['port'], self.USB_READ_TIMEOUT)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(5.0)
            sock.connect((params['host'], params['port']))
            sock.settimeout(self.READ_TIMEOUT)
        except Exception:
            sock.close()
            raise
        return _TcpTransport(sock)

    def disconnect(self) -> None:
        """Stop background threads and close the transport."""
        self._reconnect_params = None   # suppress auto-reconnect on intentional close
        self._end_link()

    @property
    def connected(self) -> bool:
        transport = self._transport
        return self._connected and transport is not None and transport.alive

    def send(self, packet_bytes: bytes) -> None:
        """Queue a packet for transmission. Non-blocking."""
        self._tx_queued_count += 1
        self._send_queue.put((packet_bytes, self._estops_for(packet_bytes)))

    def send_immediate(self, packet_bytes: bytes) -> bool:
        """Write directly to the transport, bypassing the queue. Use for E-STOP only.
        True if it went out; then it goes out again, see STOP_AGAIN_S."""
        if len(packet_bytes) > _PKT_OFF_CMD:
            with self._link_lock:                    # first: no move from before it goes out now
                self._estops[packet_bytes[_PKT_OFF_MOUNT]] += 1
        sent_t = self._write_stop(packet_bytes)
        if sent_t is None:
            return False
        now = time.monotonic()
        with self._link_lock:
            self._stops += tuple((now + s, packet_bytes) for s in self.STOP_AGAIN_S)
        self._tell_sent(packet_bytes, sent_t)
        return True

    def _stop_again(self) -> None:
        """From the TX thread, every pass: the E-STOP's next time, if that has come."""
        with self._link_lock:
            if not self._stops or time.monotonic() < self._stops[0][0]:
                return
            stop, self._stops = self._stops[0][1], self._stops[1:]
        self._write_stop(stop)

    def _write_stop(self, packet_bytes: bytes) -> Optional[float]:
        """When it went out (time.perf_counter), or None."""
        transport, lock = self._for_sending()
        with lock:
            if transport and transport.alive:
                try:
                    transport.write(packet_bytes)
                    return time.perf_counter()
                except Exception as e:
                    log.error(f"E-STOP send failed: {e}")
                    transport.mark_dead()
        return None

    @staticmethod
    def list_ports() -> list[str]:
        """Return available serial port names."""
        return [p.device for p in serial.tools.list_ports.comports()]

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _start(self, transport: Optional[_SerialTransport | _TcpTransport]) -> None:
        """Attach a transport and start background threads.  None: there is no hub
        yet, and _rx_loop goes on trying, as it does when a link is lost."""
        # The link before may be lost, and trying to reconnect: OK in Settings
        # connects just then too.
        self._end_link()
        link = self._link_no
        reader = PacketReader()         # fresh reader per connection
        if isinstance(transport, _SerialTransport):
            self._set_aside(transport, reader)
        self._go_live(link, transport, reader)
        self._rx_thread = threading.Thread(target=self._rx_loop, args=(link,),
                                           daemon=True, name="bridge-rx")
        self._tx_thread = threading.Thread(target=self._tx_loop, args=(link,),
                                           daemon=True, name="bridge-tx")
        self._rx_thread.start()
        self._tx_thread.start()
        # The monitor thread drives wedge detection + recovery, not just the
        # health log, so it must always run regardless of HEALTH_LOG_INTERVAL.
        self._monitor_thread = threading.Thread(target=self._monitor_loop, args=(link,),
                                                daemon=True, name="bridge-mon")
        self._monitor_thread.start()

    def _mine(self, link: int) -> bool:
        """For a thread of link number `link`: is that still the link there is?"""
        return self._running and link == self._link_no

    def _end_link(self) -> None:
        """Close the link there is, if any.  Its threads end when they next look:
        one may be asleep before an attempt to reconnect, or in the middle of it."""
        with self._link_lock:
            self._link_no += 1
            self._running = self._connected = False
            old = self._transport
            self._transport, self._lock = None, threading.Lock()
        if old:
            old.close()

    def _go_live(self, link: int, transport: Optional[_SerialTransport | _TcpTransport],
                 reader: PacketReader) -> bool:
        """Link number `link` goes through `transport` from here on (None: no hub
        yet).  False, and nothing is changed, if another link has taken its place
        meanwhile."""
        with self._link_lock:
            if link != self._link_no:
                return False
            self._transport, self._lock = transport, threading.Lock()
            self._reader = reader
            # What the link before has not sent was for then: a mount must not move
            # now for a button that was pressed while a write hung.
            late, self._send_queue = self._send_queue, queue.Queue()
            self._stops = ()
            self._running = True
            self._connected = transport is not None
        if not late.empty():
            log.warning("Not sent, as it would be late now: %d command(s) from before this "
                        "connection (%s)", late.qsize(), ", ".join(sorted(
                            {_cmd_name(d[_PKT_OFF_CMD]) for d, _ in late.queue
                             if len(d) > _PKT_OFF_CMD})))
        # Commands in flight before this are void (the transport — and possibly
        # the hub, if this followed a CMD_HUB_RESTART — was reset), and will
        # never be ACKed.  Drop them so the wedge detector starts clean and
        # doesn't immediately re-escalate on stale entries.
        with self._diag_lock:
            self._pending_acks.clear()
        if transport is not None:
            # Restart the post-connect grace and probe clock on the fresh pipe.
            self._last_connect_t = self._last_tracked_tx_t = time.monotonic()
        return True

    def _for_sending(self) -> tuple[Optional[_SerialTransport | _TcpTransport],
                                    threading.Lock]:
        """The transport there is, and the lock to hold while writing to it, so that
        one message goes out at a time.  Each has its own: a write that hangs on the
        old one must not hold up the new one, the E-STOP least of all."""
        with self._link_lock:
            return self._transport, self._lock

    def _set_aside(self, transport: _SerialTransport, reader: PacketReader) -> None:
        """Skip what the hub kept for its USB port while no app was reading it.

        It keeps the FIRST 8 KB, so this is from just after the last app closed,
        however long ago that was.  Until 2026-12-24 it was taken for news at
        every start: a false NODE REBOOTED (the uptime was minutes or hours
        short), a mount that was off shown as active, old camera readings logged
        as today's.

        What the hub printed is still logged, as earlier: its start-up, or a
        crash, can be in it.  The live stream goes on in the same reader, so a
        message cut in two here is not lost.
        """
        opened = time.monotonic()
        old, first = transport.read_waiting()
        took = time.monotonic() - opened
        skipped = 0
        for i in range(0, len(old), 256):       # in the pieces _rx_loop reads
            reader.feed(old[i:i + 256])
            skipped += len(reader.packets())
            for line in reader.text_lines():
                log.info(f"HUB SERIAL (earlier): {line}")
        if old:
            log.info("HUB USB: skipped %d message(s) from before the app connected "
                     "(%d bytes in %.0f ms, the first after %.0f ms)",
                     skipped, len(old), 1000 * took, 1000 * first)
        else:
            log.info("HUB USB: the hub had nothing waiting, and said nothing in %.1f s", took)

    def _on_usb(self) -> bool:
        return (self._reconnect_params or {}).get("type") == "serial"

    def _rx_loop(self, link: Optional[int] = None) -> None:
        # Outer guard: a daemon thread that dies silently is exactly how the
        # "looks connected but unresponsive" stall hides.  Log loudly on exit.
        link = self._link_no if link is None else link
        self._empty_reads = 0
        away: Optional[_Away] = None
        try:
            while True:
                with self._link_lock:
                    if not self._mine(link):
                        break
                    transport, reader = self._transport, self._reader
                    up = transport is not None and transport.alive
                    if not up:
                        self._connected = False
                if not up:
                    self._reads.pause()
                    self._empty_reads = 0      # the next link starts from nothing
                    if transport:
                        # Release the dead handle so the OS frees the port before
                        # we try to reopen it.  Guard it: a close() that raises
                        # must never escape and kill this thread, or auto-reconnect
                        # (which only runs here) would be lost permanently.
                        try:
                            transport.close()
                        except Exception as e:
                            log.warning(f"Transport close during reconnect raised: {e}")
                    if self._reconnect_params:
                        away = away or _Away(transport is None, self.RECONNECT_DELAY)
                        time.sleep(self.RECONNECT_DELAY)
                        if self._mine(link):
                            away.tried(self._attempt_reconnect(link))
                    else:
                        time.sleep(0.1)
                    continue
                if away:
                    away.over()
                    away = None
                stood = self._reads.come_round(time.monotonic())
                if stood:
                    log.warning("PC APP: nothing was read from the hub for %.1f s.  That was this "
                                "computer, not the hub or a mount.", stood)
                try:
                    data = transport.read(256)
                    if not self._mine(link):
                        break
                    self._note_hub_silence(bool(data))
                    if data:
                        self._last_rx_t = time.monotonic()
                        reader.feed(data)
                        for pkt in reader.packets():
                            self._rx_pkt_count += 1
                            self._dispatch(pkt)
                        # The hub's own Serial.printf() diagnostics share this
                        # link with the binary protocol, so surface them here —
                        # in a raw terminal they're unreadable amongst the frames.
                        for line in reader.text_lines():
                            log.info(f"HUB SERIAL: {line}")
                except Exception as e:
                    log.error(f"RX loop error: {e}")
                    time.sleep(0.1)   # never tight-spin if an error persists
        except Exception:
            log.exception("RX thread died with an unhandled exception")
        finally:
            self._reads.pause()
            if self._mine(link):         # it died: its link is still there
                log.warning("RX thread EXITING — no more packets will be received "
                            "until reconnect")

    def _attempt_reconnect(self, link: int) -> str:
        """Called from _rx_loop when the transport has died, or there has been none
        yet.  Tries to make the connection with the parameters saved at connect time.
        Returns why it failed, or ""."""
        params = self._reconnect_params
        if not params:
            return ""
        # The first on this link, so the hub may have old messages for it as it has at
        # a start.  After a loss everything is new.
        first = self._transport is None
        try:
            new_transport, reader = self._open(params), PacketReader()
            if first and isinstance(new_transport, _SerialTransport):
                self._set_aside(new_transport, reader)
            if not self._go_live(link, new_transport, reader):
                new_transport.close()       # Settings has made a new link, or ended this one
                return ""
            log.info("Auto-reconnect successful")
            for cb in self._reconnect_cbs:
                try:
                    cb()
                except Exception as e:
                    log.error(f"Reconnect callback error: {e}")
        except Exception as e:
            return str(e) or type(e).__name__
        return ""

    def _tx_loop(self, link: Optional[int] = None) -> None:
        # Outer guard — see _rx_loop.  A silently-dead TX thread is the prime
        # suspect for "speed dials do nothing but the camera still looks live".
        link = self._link_no if link is None else link
        try:
            while self._mine(link):
                self._stop_again()
                try:
                    data, estops = self._send_queue.get(timeout=0.01 if self._stops else 0.05)
                except queue.Empty:
                    continue
                sent_t = None
                transport, lock = self._for_sending()
                with lock:
                    if estops != self._estops_for(data) and sets_moving(data):
                        log.info("E-STOP: %s for cam%d was asked for before it, and is not sent",
                                 _cmd_name(data[_PKT_OFF_CMD]), data[_PKT_OFF_MOUNT])
                        continue
                    if transport and transport.alive:
                        try:
                            transport.write(data)
                            self._tx_written_count += 1
                            sent_t = time.perf_counter()
                            self._last_tx_t = time.monotonic()
                            self._note_tx_command(data)
                        except Exception as e:
                            log.warning(f"TX error: {e}")
                            transport.mark_dead()    # the RX loop reconnects
                    else:
                        # Transport gone but a command was queued — note it so
                        # the health line's queued/written gap is explained.
                        log.warning("TX dropped a packet — transport not alive")
                if sent_t is not None:
                    self._tell_sent(data, sent_t)
        except Exception:
            log.exception("TX thread died with an unhandled exception")
        finally:
            if self._mine(link):
                log.warning("TX thread EXITING — queued commands will NOT be sent "
                            "until reconnect")

    def _dispatch(self, pkt: Packet) -> None:
        # Any packet from a real mount proves it's present — used by the
        # wedge detector so a from-the-start wedge (mount never ACKs) is still
        # detected.  The hub sentinel (0xFE) and broadcast (0) are excluded.
        if 1 <= pkt.mount_id <= NUM_MOUNTS:
            self._rx_mounts.add(pkt.mount_id)
            self._mount_last_rx[pkt.mount_id] = time.monotonic()
        self._note_rx_ack(pkt)
        self._note_hub_diag(pkt)
        self._note_hub_event(pkt)
        self._note_sat_names(pkt)
        self._note_mount_route(pkt)
        self._note_sat_downlink(pkt)
        self._note_mount_outage(pkt)
        self._note_hub_net(pkt)
        self._note_node_health(pkt)
        self._note_update(pkt)
        for cb in self._callbacks:
            try:
                cb(pkt)
            except Exception as e:
                log.error(f"Packet callback error: {e}")

    _fw_taken_t = 0.0            # when a board last said that it is taking in new firmware

    def _note_update(self, pkt: Packet) -> None:
        """An update is under way, from this app or another: see _wedge_check."""
        if pkt.cmd == Cmd.FW_STATE and is_taking(pkt.payload):
            self._fw_taken_t = time.monotonic()

    _empty_reads = 0             # in a row on this link, each a read timeout long
    _silent_from = 0.0           # when the silence began
    _silent_told = False

    def _note_hub_silence(self, heard: bool) -> None:
        """One line when the hub goes silent on an open link, one when it is back.

        On 2026-12-24 the bench hub's USB port stopped sending for 6.6 h.  The
        window said connected, the mount was grey, and the log had nothing about
        the hub.

        Counted in reads that came back empty, not in time: while the PC itself
        is asleep nothing is read, and that is not the hub's silence.
        """
        now = time.monotonic()
        if heard:
            if self._silent_told:
                log.info("HUB HEARD AGAIN after %s of silence",
                         timedelta(seconds=round(now - self._silent_from)))
            self._empty_reads, self._silent_told = 0, False
            return
        if self._empty_reads == 0 and not self._silent_told:
            self._silent_from = now
        self._empty_reads += 1
        usb = self._on_usb()
        each = self.USB_READ_TIMEOUT if usb else self.READ_TIMEOUT
        if self._silent_told or self._empty_reads * each < self.HUB_SILENT_S:
            return
        self._silent_told = True
        log.warning("HUB SILENT — nothing at all from it for %.0f s, though the %s is open.%s",
                    now - self._silent_from, "USB port" if usb else "connection",
                    "  Phones on its WiFi may still work.  If it stays silent, unplug "
                    "the hub and plug it in again." if usb else "")

    def reading_since(self, now: float) -> float:
        """Since when the app has read from the hub without standing still itself."""
        return self._reads.since(now)

    def silent_for(self) -> float:
        """Seconds since anything at all came from the hub (0 before it has)."""
        return time.monotonic() - self._last_rx_t if self._last_rx_t is not None else 0.0

    def no_answer_for(self) -> float:
        """The same for this connection alone: from when it was made, if nothing has
        come through it yet, and only while the app has listened.  0 if there has been none."""
        now = time.monotonic()
        since = max(self._last_rx_t or 0.0, self._last_connect_t)
        return max(0.0, now - max(since, self.reading_since(now))) if since else 0.0

    # Last summary logged per mount, so the 60 s resend does not repeat an
    # unchanged line into the log forever.  A mount that is DOWN is exempt: its
    # running total climbs, and that is worth a line each time.
    _outage_last: dict[int, tuple] = {}
    _outage_down: set[int] = set()
    _outage_seen = False

    # Same idea for the hub's USB port: report the state when it CHANGES, not
    # thirty times an hour. None means nothing has been said yet, so the first
    # report states whatever it finds.
    _hub_usb_state: str | None = None

    def _note_mount_outage(self, pkt: Packet) -> None:
        """How long each mount has been uncontrollable, since the hub booted.

        The one number an operator asks for, and the one nothing else here could
        answer.  Uptimes and reinit counts say an interruption happened; this
        says for how long.

        Silent about a mount that has never been out — the interesting line is
        the one with a number in it, and five "0 outages" lines a minute would
        bury it.
        """
        if pkt.cmd != Cmd.MOUNT_OUTAGE:
            return
        try:
            stats = decode_mount_outage(pkt.payload)
        except ParseError as e:
            log.warning("MOUNT OUTAGE payload rejected: %s", e)
            return
        # Say once that the chain is alive.  Everything below is silent while
        # every mount is behaving, which is right — but a silent instrument and
        # a dead one read identically in a log, and the whole point of this one
        # is that its silence means something.  One line on first receipt makes
        # the difference legible: after it, no news IS good news.
        if not self._outage_seen:
            self._outage_seen = True
            # Whatever is already down on the first packet is the STATE OF THE
            # WORLD, not an event.  On this rig four of the five mounts are off
            # most of the time, so warning about each of them would put four
            # warnings in the log before the operator had done anything, every
            # single launch — which is the same burial as before, just once a
            # session instead of once a minute.
            #
            # So the baseline is latched silently and named in one line. A
            # warning from here means a mount went away WHILE WE WERE WATCHING,
            # which is the only version of this worth interrupting for.
            already = sorted(m for m, s in stats.items() if s["now"])
            self._outage_down.update(already)
            log.info("MOUNT OUTAGE accounting live — hub is reporting; from here "
                     "silence means no mount has been out, not a dead counter%s",
                     ("; not present right now: "
                      + ", ".join(f"cam{m}" for m in already)) if already else "")
        for mid, st in sorted(stats.items()):
            # ONCE per outage, on the edge.
            #
            # The hub re-sends these totals every minute, and while a mount is
            # down its running gap grows, so every packet carried a different
            # total and every one was logged.  A mount switched off deliberately
            # produced 461 of the 462 warnings in a 7.7 hour log and buried the
            # one that meant something.  A warning that fires sixty times an
            # hour for an unchanged condition is not a warning, it is weather.
            #
            # So: warn on the way down, say nothing while it stays down, and
            # note the recovery on the way back up — which re-arms the warning
            # for the next one.
            down_now = bool(st["now"])
            was_down = mid in self._outage_down
            if down_now:
                if was_down:
                    continue
                self._outage_down.add(mid)
            elif was_down:
                self._outage_down.discard(mid)

            key = (st["count"], st["total_s"], st["min_s"], st["max_s"], st["now"])
            if not down_now and not was_down and self._outage_last.get(mid) == key:
                continue
            self._outage_last[mid] = key
            total = st["total_s"]
            human = (f"{total // 60}m {total % 60}s" if total >= 60 else f"{total}s")
            line = ("MOUNT OUTAGE cam%d: uncontrollable %s total over %d event(s)"
                    % (mid, human, st["count"]))
            if st["count"]:
                line += ", min %ds, max %ds" % (st["min_s"], st["max_s"])
            if down_now:
                line += "  — DOWN AS OF NOW (silent until it returns)"
            elif was_down:
                line += "  — BACK"
            (log.warning if down_now else log.info)(line)

    # CMD_HUB_NET.  Traffic the hub did not ask for (broadcast, multicast,
    # another device's) above this many frames a second makes the line a
    # warning.  Set well above an ordinary network's background of ARP, mDNS and
    # SSDP, tens a second; the first logs will put a number on this one's.
    HUB_NET_BUSY_PER_S = 500
    _sat_names: dict[int, str] = {}
    _sat_ips: dict[int, str] = {}
    _hub_net_clients_last: tuple | None = None
    _hub_net_counted: bool | None = None

    _NET_PORTS = {53: "DNS", 67: "DHCP", 68: "DHCP", 80: "HTTP", 123: "NTP",
                  137: "NetBIOS", 138: "NetBIOS", 319: "PTP", 320: "PTP",
                  1900: "SSDP", 3702: "WS-Discovery", 5353: "mDNS",
                  5355: "LLMNR", 5568: "sACN", 6454: "Art-Net",
                  7777: "the hub's client port", 7778: "the satellite link",
                  9700: "the hub's OSC port"}
    _NET_IP_PROTOS = {1: "ICMP", 2: "IGMP", 89: "OSPF", 103: "PIM", 112: "VRRP"}
    _NET_IP6_NEXT = {0: "hop-by-hop options, usually MLD", 58: "ICMPv6"}
    _NET_ETHERTYPES = {0x88CC: "LLDP", 0x88F7: "PTP", 0x22F0: "AVTP",
                       0x8899: "Realtek RRCP", 0x9000: "loopback test"}

    def _net_who(self, ip: str) -> str:
        """An address, with the name the rig knows it by when it knows one."""
        if not ip:
            return ""
        if ip == getattr(getattr(self, "_transport", None), "local_ip", None):
            return f"{ip} (this PC)"
        for slot, sip in self._sat_ips.items():
            if sip == ip:
                return f"{ip} ({self._sat_names.get(slot) or f'SAT {slot}'} satellite)"
        return ip

    @classmethod
    def _net_what(cls, s: dict) -> str:
        """A sender's last frame in words: who it went to, and what it carried."""
        to = {HUB_NET_TO_HUB: "to the hub", HUB_NET_TO_ALL: "broadcast",
              HUB_NET_TO_GROUP: "multicast"}.get(s["to"], "to another device")
        p, port = s["proto"], s["port"]

        def named(text: str, table: dict, key: int) -> str:
            return f"{text} ({table[key]})" if key in table else text

        if p == HUB_NET_P_ARP:
            what = {1: "ARP request", 2: "ARP reply"}.get(port, f"ARP operation {port}")
        elif p in (HUB_NET_P_UDP4, HUB_NET_P_UDP6):
            what = named(f"UDP {port}", cls._NET_PORTS, port)
        elif p == HUB_NET_P_TCP4:
            what = named(f"TCP {port}", cls._NET_PORTS, port)
        elif p == HUB_NET_P_IP4:
            what = named(f"IPv4 protocol {port}", cls._NET_IP_PROTOS, port)
        elif p == HUB_NET_P_IP6:
            what = named(f"IPv6 next header {port}", cls._NET_IP6_NEXT, port)
        elif p == HUB_NET_P_OTHER:
            what = named(f"ethertype 0x{port:04X}", cls._NET_ETHERTYPES, port)
        else:
            what = ""
        return f"{to} {what}".strip()

    @staticmethod
    def _net_rate(count: int, window_ms: int) -> str:
        if not count:
            return "0"
        r = count * 1000.0 / max(1, window_ms)
        return f"{r:.1f}" if r < 10 else f"{r:.0f}"

    def _note_hub_net(self, pkt: Packet) -> None:
        """What reached the hub over its network port, and its TCP connections.

        From 16:42:15 on 2026-10-12 the concert hub ran its loop at a third of
        its speed and everything arriving over the wire came late, through a
        reflash.  Its W5500 passes every frame it accepts to the processor that
        runs the rig, and nothing counted them.  This does, every 30 s, so a
        busier network can be told from a busier hub, and it names the busiest
        sender by MAC and address: what the network's owners can look up.

        The connections line is said when something changes, not every report.
        """
        if pkt.cmd != Cmd.HUB_NET or len(pkt.payload) < HUB_NET_PAYLOAD_LEN:
            return
        try:
            n = decode_hub_net(pkt.payload)
        except ParseError as e:
            log.warning("HUB NET payload rejected: %s", e)
            return
        win = n["window_ms"]
        link = n["link"]
        if not link & HUB_NET_LINK_UP:
            wire = "no wired link"
        else:
            speed = ("100 Mbit" if link & HUB_NET_LINK_100 else
                     "10 Mbit" if link & HUB_NET_LINK_10 else "unknown speed")
            wire = f"link {speed} {'full' if link & HUB_NET_LINK_FULL else 'HALF'} duplex"

        if not link & HUB_NET_LINK_COUNTED:
            # Not counts at all: nothing sat in front of the interface to take
            # them.  Said once rather than every 30 s, and never as zeros, which
            # would read as a quiet network.
            if self._hub_net_counted is not False:
                self._hub_net_counted = False
                log.info("HUB NET: nothing counted — %s",
                         wire if not link & HUB_NET_LINK_UP else
                         "the counter is not in front of the hub's network port "
                         "(built with HUB_NET_COUNT=0, or not hooked in yet) | " + wire)
        else:
            self._hub_net_counted = True

            def rate(count: int) -> str:
                return self._net_rate(count, win)

            total = n["to_hub"] + n["broadcast"] + n["multicast"] + n["not_hub"]
            unasked = n["broadcast"] + n["multicast"] + n["not_hub"]
            mbit = n["bytes"] * 8 / (max(1, win) * 1000.0)
            line = (f"HUB NET: {rate(total)} frames/s arriving, {mbit:.2f} Mbit/s — "
                    f"{rate(n['to_hub'])} to the hub, {rate(n['broadcast'])} broadcast, "
                    f"{rate(n['multicast'])} multicast, {rate(n['not_hub'])} for other devices")
            tops = []
            for s in n["top"]:
                who = self._net_who(s["ip"])
                ident = f"{who} [{s['mac']}]" if who else s["mac"]
                tops.append(f"{ident} {rate(s['frames'])}/s {self._net_what(s)}")
            if tops:
                line += " | busiest: " + tops[0]
            if len(tops) > 1:
                line += "; next: " + tops[1]
            line += " | " + wire
            if n["refused"]:
                line += (f" | {n['refused']} frames TURNED AWAY by the hub's network "
                         f"stack, too busy to take them: each is a resend a second "
                         f"or more later")
            busy = unasked * 1000.0 / max(1, win) >= self.HUB_NET_BUSY_PER_S
            (log.warning if (busy or n["refused"]) else log.info)(line)

        # The connections, when they change or any came or went.
        key = (n["tcp_now"], n["ws_now"])
        moved = n["tcp_opened"] or n["tcp_dropped"] or n["tcp_refused"]
        if not moved and key == self._hub_net_clients_last:
            return
        self._hub_net_clients_last = key

        def upto(v: int) -> str:
            return f"{v}+" if v >= 255 else str(v)

        cl = (f"HUB CLIENTS: {n['tcp_now']} TCP connected (the PC app and each "
              f"satellite's web link), {n['ws_now']} web-app page(s)")
        if moved:
            cl += (f" | last {round(win / 1000)} s: {upto(n['tcp_opened'])} opened, "
                   f"{upto(n['tcp_dropped'])} dropped, "
                   f"{upto(n['tcp_refused'])} turned away (every slot full)")
        if n["tcp_last_ip"]:
            cl += f" | the last one opened came from {self._net_who(n['tcp_last_ip'])}"
        (log.warning if n["tcp_refused"] else log.info)(cl)

    def _note_sat_downlink(self, pkt: Packet) -> None:
        """What the relay was asked to do, against what its radio took.

        Refusals were the only thing counted, and a refusal count on its own
        cannot be read.  The Foyer satellite restarted 36 times in 17 hours with
        ~1100 refusals before each — which is a stopped radio if only ~1200 were
        offered, and a flooded relay if a million were.  Differencing two of
        these lines answers it directly, so the traffic question stops being an
        argument and becomes a subtraction.
        """
        if pkt.cmd != Cmd.SAT_DOWNLINK or len(pkt.payload) < SAT_DOWNLINK_MIN_LEN:
            return
        b = bytes(pkt.payload)
        offered, attempts, sent, refused = (
            int.from_bytes(b[i:i+4], "big") for i in (0, 4, 8, 12))
        # The tail is optional.  A satellite from before the send-callback
        # counters sends 25 bytes, and everything above it still reads.
        cb = leak = stall = None
        held = 0
        if len(b) >= 33:
            cb    = int.from_bytes(b[25:29], "big")
            leak  = (b[29] << 8) | b[30]
            stall = (b[31] << 8) | b[32]
        if len(b) >= SAT_DOWNLINK_PAYLOAD_LEN:
            held  = (b[33] << 8) | b[34]
        slot = pkt.mount_id - SAT_ADDR_BASE
        who  = self._sat_names.get(slot) or f"SAT {slot}"
        prev = self._sat_dn_prev.get(who)
        self._sat_dn_prev[who] = (offered, attempts, sent, refused, cb)
        if prev is None:
            return                        # nothing to difference against yet
        d_off, d_att, d_sent, d_ref = (a - b_ for a, b_ in
                                       zip((offered, attempts, sent, refused), prev))
        if d_off < 0 or d_att < 0:        # the satellite rebooted; counters reset
            return
        # A refusal burst with attempts far above offered is ONE frame being
        # retried, not many frames arriving — the pump holds the head frame on
        # NO_MEM and tries it again next pass.  That distinction is the whole
        # point of counting both.
        # What the traffic actually IS.  Windowed, straight from the satellite,
        # so it cannot be argued with from the hub's source — which was tried
        # twice and was wrong twice.
        tops = []
        for i in range(3):
            off = 16 + i*3
            if off + 3 > len(b):
                break
            c = b[off]
            n = (b[off+1] << 8) | b[off+2]
            if n:
                tops.append(f"{_cmd_name(c)}×{n}")
        breakdown = ("  [" + ", ".join(tops) + "]") if tops else ""
        note = ""
        if d_ref:
            self._sat_refusing_t[who] = time.monotonic()
            note = (" | REFUSING — %d retries per frame offered"
                    % (d_att // max(1, d_off)) if d_off else " | REFUSING")
        # Why it is refusing, which the refusal count alone cannot say.  A radio
        # that is merely busy still returns its buffers; a radio whose callback
        # has stopped never does, and every send after the pool empties is
        # refused with NO_MEM.  Foyer refused 600 of 641 send calls on
        # 2026-09-09 and the log could only report the refusals.
        d_cb = None
        if cb is not None and len(prev) >= 5 and prev[4] is not None:
            d_cb = cb - prev[4]
            if d_cb < 0:                  # rebooted, or the stack was rebuilt
                d_cb = None
        tx = ""
        if leak:
            tx += " | TX BUFFERS NOT RETURNED %d%s" % (leak,
                                                       "+" if leak >= 0xFFFF else "")
        # Only when it is actually a STALL.  Any outstanding send has some
        # latency, so the raw figure is non-zero most of the time: of the first
        # twelve this reported, ten were between 0.0 s and 0.7 s — ordinary
        # in-flight time — and one was 65.5 s, which is the real event.  Printed
        # unfiltered it raised a WARNING on nothing eleven times out of twelve,
        # and a diagnostic that cries wolf teaches the operator to skim past the
        # line that matters.  The threshold is the hub's SELF_CB_STALL_MS, so
        # both nodes call a stall the same thing.
        if stall is not None and stall >= CB_STALL_MS:
            # 0xFFFF is the firmware's ceiling, not a measurement. Until
            # 2026-09-10 the satellite computed this with an unsigned
            # subtraction, so a callback landing just after 'now' was sampled
            # underflowed and pinned it there — reported twice as a flat
            # "65.5s" on a relay passing every frame. The firmware is fixed but
            # the satellites cannot be reflashed for some days, so a pinned
            # reading is suppressed here unless something corroborates it: a
            # real stall long enough to saturate would also have stopped
            # buffers coming back, or started refusals, or both.
            pinned = stall >= 0xFFFF and not leak and not d_ref
            if not pinned:
                tx += " | no send callback for %.1fs%s" % (
                    stall / 1000.0, "+" if stall >= 0xFFFF else "")
        if d_cb is not None and d_sent and not d_cb:
            tx += (" | %d sends accepted and NOT ONE callback — the pool is emptying"
                   % d_sent)
        # Not a fault, and deliberately not a warning: it is the burst bound
        # doing its job.  It is here because a satellite that stops wedging
        # while this reads 0 did not stop because of the bound.
        quiet = ""
        if held:
            quiet = " | sends held back %d%s" % (held, "+" if held >= 0xFFFF else "")
        fn = log.warning if (d_ref or tx) else log.info
        tx += quiet
        fn("SAT DOWNLINK %-12s offered %d, sent %d, refused %d (%d send calls)%s%s%s",
           who, d_off, d_sent, d_ref, d_att, note, tx, breakdown)

    @staticmethod
    def _wedge_who(mount: int) -> str:
        """Who the hub is escalating on — a mount, or its own radio.

        mount 0 means the send callback stopped firing, which is hub-wide: no
        mount can be acknowledging while it is happening, and none is implicated.
        Older hubs cannot say this — they sent worst_i + 1 whatever the cause —
        so a "mount 1" here from one of those may still be the hub.  On
        2026-09-09 the callback stalled twice and both were logged as mount 1.
        """
        if mount == 0:
            return "the SEND CALLBACK (hub-wide — txfail cannot see this)"
        return "mount %d" % mount

    def _note_mount_route(self, pkt: Packet) -> None:
        """Track which base each mount is on, for _hub_tx_proven_ok().

        MountManager already decodes this for the UI, but the wedge verdict is
        made down here and was reading every mount's ACK as equal evidence.
        They are not: a satellite-relayed mount answers over Ethernet, so its
        ACK says nothing whatever about this hub's radio.
        """
        if pkt.cmd != Cmd.MOUNT_ROUTE:
            return
        try:
            self._mount_route = decode_mount_route(pkt.payload)
        except Exception as e:                        # pragma: no cover
            log.warning("MOUNT_ROUTE decode failed in bridge: %s", e)

    def _direct_mounts_silent(self, now: float) -> int:
        """How many mounts on the hub's OWN radio have stopped acknowledging.

        Counted only among mounts that have ACKed at some point this session, so
        a slot that was never populated and a mount that is simply switched off
        and was never seen do not inflate it.

        The count is what makes the hub-radio verdict safe. ONE direct mount
        silent while a relayed one answers is genuinely ambiguous — it is equally
        that mount's own radio, which is the common case on this rig and the
        reason the old fallback existed. TWO or more failing at the same moment,
        on the same radio, while the relay path runs clean, is not a coincidence
        worth entertaining: on 2026-09-12 it was three of three, at 0 of 81, 0 of
        80 and 0 of 78 commands, for 2 h 40 m.
        """
        n = 0
        with self._diag_lock:
            for mt, t in self._mount_last_ack.items():
                if (now - t) < self.MOUNT_ACK_STALE_S:
                    continue                   # still answering
                if 1 <= mt <= len(self._mount_route) and self._mount_route[mt - 1]:
                    continue                   # relayed — not our radio
                n += 1
        return n

    def _relay_still_acking(self, now: float) -> int:
        """A satellite-relayed mount that is answering, or 0 if none is.

        The mirror of _hub_tx_proven_ok(). That one looks for a DIRECT mount
        ACKing, to prove the hub's radio works. This looks for a RELAYED one, to
        prove the hub itself does — its Ethernet, its queues, its relay path —
        while saying nothing about the radio, because a relayed ACK never
        touches it.

        Together they answer a question neither can alone: a relayed mount
        answering while every direct one is silent means the fault is the hub's
        radio specifically, and no mount is at fault. That state ran for 2 h 40 m
        on 2026-09-12 and the verdict called it "nothing here separates them".
        """
        with self._diag_lock:
            for mt, t in self._mount_last_ack.items():
                if (now - t) >= self.MOUNT_ACK_STALE_S:
                    continue
                if 1 <= mt <= len(self._mount_route) and self._mount_route[mt - 1]:
                    return mt                  # relayed, and answering
        return 0

    def _mount_relay(self, mount: int) -> str:
        """The satellite a mount is reached through, or "" if it is on our radio.

        The counterpart to the exclusion in _hub_tx_proven_ok(), and the half
        that was missing.  That one stops a satellite-relayed mount being used
        as EVIDENCE that this hub's radio works.  This one stops the same fact
        being ignored about the mount actually in trouble.

        Costed on 2026-09-11 17:40.  Foyer relays cam4 and cam5 and was refusing
        every frame it was offered — "offered 72, sent 0, refused 72" logged in
        the same second — while the verdict read:

            Mount 4 unreachable 8.8s, but mount 1 is still ACKing — hub TX is
            healthy, so this is mount-side. Not touching the hub; mount 4
            likely needs a power cycle.

        Mount 1 is direct, so its ACK proves the hub's radio works, and that is
        exactly the wrong question: nothing reaches mount 4 by that radio.  The
        advice it produced costs a trip to a truss, a re-home and a full
        recalibration, for a mount that was answering fine the moment its relay
        came back.  Ten of those went out today.
        """
        if 1 <= mount <= len(self._mount_route):
            slot = self._mount_route[mount - 1]
            if slot:
                return self._sat_names.get(slot) or f"SAT {slot}"
        return ""

    def _relay_refusing_age(self, name: str, now: float) -> float:
        """Seconds since that satellite last refused a downlink, or -1 if never.

        Turns "check the relay" into "the relay was refusing a second ago",
        which is the difference between a direction to look in and an answer.
        """
        t = self._sat_refusing_t.get(name)
        return (now - t) if t is not None else -1.0

    def _note_sat_names(self, pkt: Packet) -> None:
        """Learn satellite names here rather than borrowing MountManager's copy.

        The names arrive on this packet stream anyway, and the health line needs
        them at the moment it is formatted — reaching across to the UI layer for
        a label would couple logging to a component that may not exist yet when
        the first health packet lands.
        """
        if pkt.cmd != Cmd.SAT_NAMES:
            return
        try:
            self._sat_names = decode_sat_names(pkt.payload)
            self._sat_ips = decode_sat_ips(pkt.payload)
        except Exception as e:
            log.warning("SAT_NAMES decode failed in bridge: %s", e)

    # A node up X seconds when we last looked must be up at least X + elapsed
    # now.  The slack absorbs clock skew and the couple of seconds between a
    # health packet being built on the node and timestamped here; it is far
    # smaller than any real reboot, which resets uptime to zero.
    NODE_UPTIME_TOLERANCE_S = 120.0
    NODE_STATE_WRITE_EVERY_S = 30.0

    @staticmethod
    def _node_state_path():
        from pathlib import Path
        return Path.home() / "Documents" / "PTS" / "node_state.json"

    def _node_state_load(self) -> dict:
        """Last-seen uptime per node from previous runs.  Best effort: a missing
        or corrupt file simply means the first report after start is not
        checked, which is the behaviour we had before."""
        try:
            import json
            with open(self._node_state_path(), "r") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _node_state_save(self, who: str, uptime_s: int, reset_reason: int) -> None:
        """Record and periodically persist.  Throttled because health arrives
        every few seconds per node and this is a convenience, not a ledger —
        losing the last few seconds of it costs nothing."""
        self._node_state_cur[who] = {"uptime_s": int(uptime_s),
                                     "reset": int(reset_reason),
                                     "at": time.time()}
        now = time.monotonic()
        if now - self._node_state_written < self.NODE_STATE_WRITE_EVERY_S:
            return
        self._node_state_written = now
        def failed(e):
            log.debug("node_state save skipped: %s", e)
        try:
            import json
            background_writer.save(self._node_state_path(), json.dumps(self._node_state_cur), failed)
        except Exception as e:
            failed(e)

    # Satellite loop sections, matching the SSEC_* enum in esp32_satellite.ino.
    # A satellite reporting a slow pass says which of these it was inside; the
    # order here IS the wire encoding, so it must not be reordered.
    _SAT_SECTION_NAMES = {
        0: "top",      1: "uplink",   2: "espnow_up", 3: "espnow_dn",
        4: "peers",    5: "dnpump",   6: "clink",     7: "ws_up",
        8: "ws_dn",    9: "ws_flush", 10: "reports",
    }
    # Below this a "worst section" is noise — see where it is used.
    _SAT_LOOP_NOTE_MS = 100

    # A mount reporting a slow pass says which of these it was inside; the order
    # here IS the wire encoding, so it must not be reordered. Mirrors MSEC_NAME
    # in esp_mount_amoled175.ino.
    _MOUNT_SECTION_NAMES = {
        0: "top",     1: "teensy",  2: "lvgl",  3: "teensy2",
        4: "ui",      5: "espnow",  6: "wedge", 7: "hub",
        8: "wdt",     9: "rx",     10: "tail",
    }
    # A mount idles at 9-11 ms, so this is well clear of the noise and well
    # below both slow passes seen so far: the ~218 ms LVGL redraw around a jog,
    # and the ~415 ms of the mount's own WiFi-level restart.
    _MOUNT_LOOP_NOTE_MS = 50

    # esp_reset_reason() codes (ESP-IDF) → name, for the hub reboot log.
    _RESET_REASON_NAMES = {
        0: "UNKNOWN", 1: "POWERON", 2: "EXT", 3: "SW(esp_restart)",
        4: "PANIC(crash)", 5: "INT_WDT", 6: "TASK_WDT", 7: "WDT(other)",
        8: "DEEPSLEEP", 9: "BROWNOUT(power)", 10: "SDIO", 11: "USB",
        12: "JTAG", 13: "EFUSE", 14: "PWR_GLITCH", 15: "CPU_LOCKUP",
    }
    # A Teensy's are bits (SRC_SRSR).  In its firmware up to version 1 they add up until
    # the power goes.
    _TEENSY_RESET_BITS = ("POWERON", "SW(restart or crash)", "CSU", "RESET pin", "WDT",
                          "JTAG", "JTAG(SW)", "WDT(hung)")

    def _reset_name(self, node_name: str, reason: int) -> str:
        if node_name == "teensy":
            on = [n for i, n in enumerate(self._TEENSY_RESET_BITS) if reason >> i & 1]
            return " + ".join(on) or f"code {reason}"
        return self._RESET_REASON_NAMES.get(reason, f"code {reason}")

    def _note_hub_diag(self, pkt: Packet) -> None:
        """Record the hub's USB-RX counters (Cmd.HUB_DIAG).  Used to split a
        wedge into host-side (bytes never reach the hub) vs hub-side (bytes
        arrive but aren't forwarded).  Also detects hub reboots: the counter is
        monotonic on the hub, so any drop means it reset — and the payload's
        reset-reason byte then tells us why (brownout / panic / watchdog…)."""
        if pkt.cmd != Cmd.HUB_DIAG or len(pkt.payload) < 8:
            return
        rx_bytes = int.from_bytes(pkt.payload[0:4], "big")
        rx_pkts  = int.from_bytes(pkt.payload[4:8], "big")
        reason   = pkt.payload[8] if len(pkt.payload) >= 9 else None
        now = time.monotonic()
        # A drop in the hub's monotonic byte counter means the hub rebooted.
        if self._hub_rx_bytes > 0 and rx_bytes < self._hub_rx_bytes:
            rname = (self._RESET_REASON_NAMES.get(reason, f"code {reason}")
                     if reason is not None else "unknown (pre-diag firmware)")
            log.warning("HUB REBOOTED — rx counter reset %d → %d | reset reason: %s",
                        self._hub_rx_bytes, rx_bytes, rname)
        if rx_bytes > self._hub_rx_bytes:
            self._hub_rx_last_advance_t = now
        self._hub_rx_bytes  = rx_bytes
        self._hub_rx_pkts   = rx_pkts
        self._hub_diag_rx_t = now
        # Optional trailing ghost-drop counter (firmware ≥ the phantom-cam guard).
        if len(pkt.payload) >= 13:
            self._hub_ghost_drops = int.from_bytes(pkt.payload[9:13], "big")
        # Times the hub's USB port stopped sending and the hub started it again
        # (firmware/shared/usb_tx_guard.h).
        if len(pkt.payload) >= 15:
            freed = int.from_bytes(pkt.payload[13:15], "big")
            if freed > self._hub_usb_freed:
                log.warning("HUB USB: the hub's USB port had stopped sending, and the hub "
                            "started it again by itself — %d time(s) since the hub started",
                            freed)
            self._hub_usb_freed = freed

    _hub_usb_freed = 0

    # Mount state names for the hub-event log (mirrors MountState).
    _STATE_NAMES = {
        0: "IDLE", 1: "JOGGING", 2: "MOVING", 3: "FINDING_LIMITS",
        4: "ERROR", 5: "LOOK_AT_MOVE", 6: "CALIBRATING", 7: "LOOK_AT_PRE_AIM",
    }

    def _note_node_health(self, pkt: Packet) -> None:
        """Log a CMD_HEALTH record (uniform node telemetry).

        Senders: mount_id 1-5 = that mount (payload says bridge vs teensy),
        0xFE = hub, 0xFD = hub display.  Anomaly-flagged records (first boot
        report, low heap, loop stall, TX-fail jump) log as WARNING; routine
        10 s reports log as INFO.  Grep 'NODE HEALTH' to trend any node —
        a falling min-heap or climbing txfail hours before symptoms is the
        early warning this exists for.
        """
        if pkt.cmd != Cmd.HEALTH:
            return
        try:
            h = decode_health(pkt.payload)
        except ParseError as e:
            log.warning("NODE HEALTH undecodable from mount_id=%d: %s",
                        pkt.mount_id, e)
            return
        mount = 0                      # a mount's node, or 0: hub, display, satellite
        if pkt.mount_id == 0xFE:
            who = "hub"
        elif pkt.mount_id == 0xFD:
            who = "display"
        elif h.node_type == HEALTH_NODE_SATELLITE:
            # Named, not numbered, for the same reason the route line is: the
            # slot is TCP accept order and means nothing to someone standing in
            # the building, whereas "Foyer" is the box they can go and look at.
            slot = pkt.mount_id - SAT_ADDR_BASE
            who  = self._sat_names.get(slot) or f"SAT {slot}"
        else:
            who = f"cam{pkt.mount_id}/{h.node_name}"
            mount = pkt.mount_id
        # Which firmware it runs: one line when it is first heard, and when it changes.
        news = self.firmware.note(f"cam{mount}" if mount else who, pkt.mount_id,
                                  h.node_type, pkt.payload, time.monotonic())
        if news:
            log.info(news)
        # BLE camera state, on builds that have it.  A mount on a rig has no
        # readable serial port, so this is the only place its BLE link is
        # visible — and it sits next to txfail, which is exactly what it has to
        # be compared against.
        ble = ""
        if h.flags & HEALTH_FLAG_BLE_BUILD:
            linked = bool(h.flags & HEALTH_FLAG_BLE_LINK)
            unpaired = bool(h.flags & HEALTH_FLAG_CAM_UNPAIRED)
            # No bond: say NOTHING.  This is the normal state for every mount
            # without a camera of its own, and on a five-mount rig with one
            # camera that was four nodes each repeating a non-event every ten
            # seconds — 486 lines in one 93-minute log. A health line should
            # carry what changed or what is wrong, and this is neither.
            if unpaired:
                ble = ""
            else:
                ble = " | BLE PAIRED" if linked else " | BLE down"
            if linked:
                if not h.flags & HEALTH_FLAG_CAM_SUBSCR:
                    ble += " (NOT subscribed — no gain/WB)"
                elif h.flags & HEALTH_FLAG_CAM_RX:
                    ble += " (subscribed, camera reporting)"
                else:
                    # Subscribed but silent: the CCCD write succeeded and
                    # nothing has ever arrived.  Different fault from a relay
                    # that drops what it receives, and they look the same
                    # without this.
                    ble += " (subscribed but camera has never reported)"
            # The camera's commands this window, on firmware that queues them
            # (shared/cam_cmd_queue.h): only when there were any, so a quiet
            # mount's line stays as it was.  "Replaced" is a held button doing
            # its job — the camera got the value it reached, not every step.
            if h.cam_sent is not None and (h.cam_sent or h.cam_replaced):
                ble += " | camera commands: %d sent%s, slowest answer %d ms" % (
                    h.cam_sent,
                    (", %d replaced by a newer value" % h.cam_replaced
                     if h.cam_replaced else ""),
                    h.cam_slowest_ms)
            if h.flags & HEALTH_FLAG_CAM_WR_ERR:
                ble += " | CAMERA WRITE FAILED"
                # How many, and why the last one did — the camera's own refusal
                # included, which no firmware before the queue could see.
                if h.cam_failed:
                    ble += " — %d command%s; the last: %s" % (
                        h.cam_failed, "" if h.cam_failed == 1 else "s",
                        describe_cam_fail(h.cam_fail_code))
            if h.flags & HEALTH_FLAG_CAM_CACHE_FULL:
                # Silent data loss otherwise: some camera value simply never
                # arrives, and the only symptom is a dash where a number
                # belongs — which has already been misdiagnosed twice.
                ble += " | CAM CACHE FULL — a parameter is being dropped"
            # Kept so the camera-control dialog can grey a button rather than
            # firing into a link that is not there.  A plain dict read by the
            # UI on a timer: health arrives every 10 s, so a signal would add
            # plumbing for an update rate nothing can perceive.
            if 1 <= pkt.mount_id <= NUM_MOUNTS:
                self._cam_ble[pkt.mount_id] = "unpaired" if unpaired else linked
        # A bridge packs two counters into the node-specific u32: refusals in the
        # high half, ESP-NOW reinits in the low half.  Refusals are sends that
        # esp_now_send() rejected outright, so they never reach the send callback
        # and never move txfail — a mount can go completely silent with txfail
        # frozen, which is what mount 5 did on 2026-08-11.  Shown next to txfail
        # because that is the number it has to be read against.  The low half is
        # unchanged, so older logs still read the same.
        n32 = h.node_u32
        if h.node_name == "bridge":
            # High half is the bridge's PERSISTENT isolation-restart count, kept
            # in its NVS so it survives both the restart that rescues it and a
            # power cycle. Every other counter on a wedged mount is reset by the
            # very restart that ends the wedge, which is why cam1 wedging twice
            # in 44 hours was only visible to someone willing to read 44 hours
            # of log.
            #
            # It used to carry the refused-send count, on the reasoning that a
            # refusal climbing is the wedge starting. The field log disproved
            # that: zero in every health report, including cam1's own 18 seconds
            # before it went down. A refusal means the radio will not accept a
            # send, so the report carrying the number is the one thing that
            # cannot get out. It survives in the post-mortem MOUNT_EVENT, which
            # is the only place it has ever actually been read.
            # wedges(8) | leak floor(8) | drain deferrals(8) | reinit(8).
            # All four saturate; reinit gave up its top byte when the drain
            # bound went in, having never exceeded 3.
            wedges = (n32 >> 24) & 0xFF
            leak   = (n32 >> 16) & 0xFF
            defer  = (n32 >> 8) & 0xFF
            # The low byte is the ESP-NOW reinit count, and it SATURATES at 255
            # in the firmware — so it has to say when it has, or a reader takes
            # a cap for a measurement. Not hypothetical: on 2026-09-12 cam1 went
            # from 22 to 252 in 2 h 40 m of a hub-side outage its own reinits
            # could not fix, and cam3 reached 247. The next such event on those
            # mounts is invisible to this number until they reboot.
            # Low byte is reinit(4) | worst loop section(4). It was reinit alone
            # in eight bits until 2026-09-20; nothing else in node_u32 had room.
            # Four bits saturate at 15 — reachable, since cam4 reached 7 in 27 h
            # on 2026-09-22 — and "(at cap)" below says so rather than wrapping.
            reinit = bridge_reinits(n32)
            sect   = n32 & 0x0F
            n32txt = "n32 %d%s" % (reinit, "+ (at cap)" if reinit == 15 else "")
            # Which part of the loop owned the worst pass. Only worth printing
            # when the pass was slow enough to mean something: on a 9 ms loop
            # the winning section is whichever one took 3 ms instead of 2, which
            # is noise dressed as a finding. Above the threshold it is the one
            # number that says what a slow pass actually was — the 414 ms ones
            # turned out to be the recovery, not a precursor; see MSEC_NAME in
            # the mount firmware.
            if h.loop_max_ms >= self._MOUNT_LOOP_NOTE_MS:
                n32txt += " | worst section '%s'" % self._MOUNT_SECTION_NAMES.get(
                    sect, str(sect))
            if wedges:
                n32txt += " | WEDGES %d" % wedges
            # Whether the burst bound ever engaged. A mount that stops wedging
            # while this reads 0 did NOT stop because of the bound, and that is
            # worth knowing before anyone calls the fault fixed.
            if defer:
                n32txt += " | sends held back %d%s" % (defer,
                                                      "+" if defer == 255 else "")
            # The leak, and the only number here that moves BEFORE the fault.
            # esp_now_send() takes a buffer from a small pool and the send
            # callback returns it; this is how many were taken and never given
            # back. Every other counter on a wedged mount moves only once the
            # pool is already empty, and by then the radio cannot report it —
            # cam1's own health read a clean zero 18 seconds before it went.
            #
            # Anything but 0 is worth knowing. A floor that climbs across
            # reports is the wedge arriving in slow motion.
            if leak:
                n32txt += " | TX BUFFERS LEAKED %d" % leak
            # The bridge tail, when the firmware sends one. Internal RAM is the
            # memory the WiFi driver allocates from; "heap" above counts the
            # 8 MB of PSRAM as well and could not have moved for it. Appended
            # here, after everything that was already on the line, so no reader
            # of the old field order has to change.
            if h.iram_free is not None:
                n32txt += " | iram %s (min %s, largest %s)" % (
                    _kb(h.iram_free), _kb(h.iram_min), _kb(h.iram_largest))
                # A NO_MEM run that ended with a send accepted, short of the
                # 3 s reboot. None had ever been seen, because nothing could
                # see one. Any at all means a cure without a reboot exists.
                if h.nomem_healed:
                    n32txt += " | NO_MEM CLEARED ITSELF %d%s (longest %d ms)" % (
                        h.nomem_healed, "+" if h.nomem_healed == 0xFFFF else "",
                        h.nomem_healed_max_ms)
            # The ladder's part of the tail, on firmware that has it.
            if h.reserve_held is not None:
                # Held only while there is RAM to spare and no scan running, so
                # "no reserve" on a mount that is not mid-run says RAM is short.
                n32txt += (" | reserve %s" % _kb(h.reserve_held) if h.reserve_held
                           else " | no reserve")
                if h.nomem_cured:
                    n32txt += " | NO_MEM ENDED BY THE LADDER %d%s" % (
                        h.nomem_cured, "+" if h.nomem_cured == 0xFFFF else "")
                # How many devices the camera scan heard, and how much internal
                # RAM holding them cost: forty students' phones cost cam5 ~60 KB.
                # Since the scan stopped keeping what it hears the cost is 0k,
                # and the count stays as the size of the crowd.  "heard ...
                # held" reads true for a mount on either firmware.
                if h.scan_devices:
                    n32txt += " | last scan heard %d devices (%dk held)" % (
                        h.scan_devices, h.scan_freed_kb)
            # Heartbeats since the last report, on firmware that counts them:
            # a measurement of a suspected fault, not a fixed one (see
            # _hb_stale in the mount firmware). Printed at zero too, because
            # zero is the reading that clears the suspicion. While the Teensy
            # sends STATUS every 100 ms the 5 s beat never falls due, so on a
            # healthy mount this reads about zero.
            if h.hb_sent is not None:
                n32txt += " | heartbeats %d" % h.hb_sent
                if h.hb_stale or h.probe_stale:
                    n32txt += (" (%d on a stale clock, %d with a send in flight)"
                               " | stale Teensy probes %d") % (
                        h.hb_stale, h.hb_stale_busy, h.probe_stale)
            # Send pacing (shared/tx_pacer.h), on firmware that has it: says the
            # mount is on the paced build, and how often a send had to wait for
            # the one in flight this window.  Nothing on a build without it.
            if h.pace_deepest is not None and h.pace_deepest != HEALTH_PACE_OFF:
                n32txt += (" | paced: %d%s waited (queue up to %d)" % (
                               h.pace_waited, "+" if h.pace_waited == 0xFFFF else "",
                               h.pace_deepest)
                           if h.pace_waited else " | paced, none waited")
        elif h.node_type == HEALTH_NODE_SATELLITE:
            # Same packing, different pair: refusals high, self-restart streak
            # low.  The streak is spelled out rather than left as a number
            # because a satellite sitting at its cap has stopped trying to fix
            # itself, and that is the state that left two mounts unreachable
            # with every other counter reading zero.
            nomem  = (n32 >> 16) & 0xFFFF
            sect   = (n32 >> 8) & 0xFF
            streak = n32 & 0xFF
            n32txt = "nomem %d" % nomem
            if streak:
                n32txt += " | SELF-RESTARTS %d" % streak
            # Which part of the satellite's loop owned the worst pass this
            # window.  Only worth printing when the pass was slow enough to
            # mean something: on an idle loop the winning section is whichever
            # one happened to take 3ms instead of 2, which is noise dressed as
            # a finding.  The satellite windows loop_max_ms now, so this
            # section always belongs to the number beside it.
            if h.loop_max_ms >= self._SAT_LOOP_NOTE_MS:
                n32txt += " | worst section '%s'" % self._SAT_SECTION_NAMES.get(
                    sect, str(sect))
        elif who == "hub":
            # sends held back(8) | ring overflows(8) | ghost drops(16).
            #
            # "held back" is not a fault — it is the TX burst bound doing its
            # job, and it is here because a hub that stops wedging while this
            # reads 0 did not stop because of the bound.  Ghosts are in the LOW
            # half so a hub running older firmware, which sends the bare count
            # in the whole word, still reads as exactly that many ghosts.
            ghosts = n32 & 0xFF
            gheld  = (n32 >> 24) & 0xFF
            gdrop  = (n32 >> 16) & 0xFF
            gleak  = (n32 >> 8) & 0xFF
            n32txt = "n32 %d" % ghosts
            # Windowed, unlike the mount's, and it has to SAY so: cumulative it
            # saturated four minutes into a boot, and a reader who takes a
            # windowed 17 for a since-boot total concludes the bound is barely
            # firing when it is firing constantly.
            if gheld:
                n32txt += " | sends held back %d%s per 10s" % (
                    gheld, "+" if gheld == 255 else "")
            # This one IS a fault: sixteen deep behind a 400 ms escape means the
            # radio stopped entirely, and a command was thrown away.
            if gdrop:
                n32txt += " | TX QUEUE OVERFLOWED %d%s" % (gdrop,
                                                           "+" if gdrop == 255 else "")
            # Buffers the radio took and never returned. It is subtracted from
            # in_flight before the bound is applied, so a rising floor is a
            # permanent loss and NOT a reason for the cap to hold everything.
            # AT the ceiling this is saturation, not loss: the bench measured
            # esp_now_send() refusing at exactly that many, with all of them
            # draining, so in_flight cannot climb past it however long a stall
            # runs. Calling a full queue "leaked" invited exactly the wrong
            # reading — that the hub had lost 32 buffers, when it had lost none.
            if gleak >= ESPNOW_TX_QUEUE_CEILING:
                n32txt += " | TX QUEUE SATURATED (%d, the ceiling)" % gleak
            elif gleak:
                n32txt += " | TX BUFFERS OUTSTANDING %d" % gleak
        else:
            n32txt = "n32 %d" % n32
        # The hub has no link RSSI to report and has always sent 0 there, so it
        # carries its associated-station count in that field instead — see the
        # note at the assignment in esp32_hub_eth.ino. Printed under its real
        # meaning, because "rssi 2" on a hub is worse than useless.
        #
        # Written to survive a hub that predates it: such a hub sends 0, which
        # prints "stations 0", and that is true of it as well — it had no way to
        # have any. Nothing here can tell the two apart, so nothing here claims
        # to.
        rssi_txt = ("stations %d" % h.rssi) if who == "hub" else ("rssi %d" % h.rssi)
        line = ("NODE HEALTH %-12s up %6.2fh | heap %5dk (min %5dk) | "
                "loopmax %4dms | txfail %d | %s | %s | reset %d%s") % (
            who, h.uptime_s / 3600.0,
            h.free_heap // 1024, h.min_free_heap // 1024,
            h.loop_max_ms, h.tx_fail, rssi_txt, n32txt, h.reset_reason, ble)
        # Any node whose uptime goes BACKWARDS has restarted.  Derived from
        # CMD_HEALTH rather than the hub's USB byte counter, so it works on
        # every transport and for every node — the counter-based HUB REBOOTED
        # is USB-only, which meant that switching to TCP (the thing that stops
        # the host resetting the hub) silently removed the only way to notice
        # the hub rebooting.  This also covers reboots that happen while the
        # app is closed: the first report after reconnecting shows a low uptime
        # against the last one we saw.
        rname = self._reset_name(h.node_name, h.reset_reason)

        # Within this session: uptime going DOWN was the only test, and it
        # misses a node that boots twice inside one report interval — a flash
        # then a power cycle, where the second boot reports about the uptime
        # the first one did (2026-10-07).  See reboot_check for the others.
        cur  = NodeReport(h.uptime_s, h.tx_fail, h.reset_reason, time.monotonic())
        prev = self._node_uptime.get(who)
        why  = (rebooted(prev, cur, {r: self._reset_name(h.node_name, r)
                                     for r in (prev.reset, cur.reset) if r is not None})
                if prev is not None else None)
        # A mount powered up or flashed is starting up, not failing: its boots
        # go into one START-UP line when it is done (startup_quiet).  A boot
        # this session has not seen counts too — the app opened mid-flash, or
        # the mount switched on while it ran — if it is recent.
        start = start_up_reason(h.node_name, h.reset_reason) if mount else None
        # So is one that has just restarted on a wireless update, and says so.
        rec = decode_fw_record(pkt.payload)
        if rec is not None and rec.on_trial:
            start, why = ("updated" if mount and h.uptime_s < START_UP_S else start), \
                         (why if mount else None)
        if start and (why or prev is None) and h.uptime_s < START_UP_S:
            self.startup.boot(mount, cur.at, h.uptime_s, start,
                              datetime.fromtimestamp(time.time() - h.uptime_s)
                              .strftime("%H:%M:%S"))
            why = None
        elif mount and why:
            ended = self.startup.end(mount)      # a fault cuts a start-up short
            if ended:
                log.info(ended)
        if why:
            log.warning("NODE REBOOTED — %s uptime %.2fh -> %.2fh | reset reason: %s | %s",
                        who, prev.uptime_s / 3600.0, h.uptime_s / 3600.0, rname, why)
        elif prev is None and not start and not (rec is not None and rec.on_trial):
            # First report this session.  Compare against what was persisted,
            # allowing for the wall-clock time since: a node up X seconds then,
            # and still running, must be up at least X + elapsed now.
            #
            # Without this a reboot during any gap in our own coverage is
            # invisible — and the gap that matters most is the app being closed
            # or restarted.  One capture missed a mount self-restarting and
            # vanishing for 57 minutes purely because the app was reopened in
            # the middle of it, which is exactly when you least want the
            # detector to go quiet.
            was = self._node_state_prev.get(who)
            if was:
                elapsed  = max(0.0, time.time() - was.get("at", 0.0))
                expected = was.get("uptime_s", 0) + elapsed
                if wrapped(was.get("uptime_s", 0), elapsed, h.uptime_s):
                    self._note_uptime_wrap(who)
                elif h.uptime_s + self.NODE_UPTIME_TOLERANCE_S < expected:
                    log.warning("NODE REBOOTED (while we were not watching) — %s "
                                "uptime %.2fh, expected ~%.2fh | reset reason: %s",
                                who, h.uptime_s / 3600.0, expected / 3600.0, rname)
        elif prev is not None and wrapped(prev.uptime_s, cur.at - prev.at, h.uptime_s):
            self._note_uptime_wrap(who)
        self._node_uptime[who] = cur
        self._node_state_save(who, h.uptime_s, h.reset_reason)

        # A mount's first reports after a boot are flagged, as are its boot's
        # slow passes: while it is starting up that is every boot, not news.
        if h.anomaly and not (mount and self.startup.quiet(mount, cur.at)):
            log.warning("%s [ANOMALY]", line)
        else:
            log.info(line)

    def _note_uptime_wrap(self, who: str) -> None:
        """Said, so that "up 0.00h" in the log is not taken for a reboot."""
        log.info("NODE UPTIME — %s: its uptime has started again from 0, as it does "
                 "every 49.7 days.  It did not reboot", who)

    def _note_hub_event(self, pkt: Packet) -> None:
        """Log a hub event (Cmd.HUB_EVENT).

        kind 0: mount online (real connect — negative RSSI, real state)
        kind 1: ghost STATUS frame dropped (rssi==0 phantom-camera guard)
        kind 2: hub ran an AUTONOMOUS ESP-NOW reinit (wedge; state=wedge secs,
                flags=send-fail run)
        kind 3: hub is about to AUTONOMOUSLY RESTART (wedge persisted;
                state=wedge secs) — expect a brief disconnect + HUB REBOOTED
        kind 4: hub is about to do a MAINTENANCE restart (state=uptime hours)
        kind 16: a stick held through an E-STOP moves nothing until it is let go
        """
        if pkt.cmd != Cmd.HUB_EVENT or len(pkt.payload) < 9:
            return
        kind   = pkt.payload[0]
        mount  = pkt.payload[1]
        rssi   = pkt.payload[2] - 256 if pkt.payload[2] >= 128 else pkt.payload[2]
        state  = pkt.payload[3]
        flags  = pkt.payload[4]
        uptime = int.from_bytes(pkt.payload[5:9], "big")
        hrs    = uptime / 3600.0
        if kind == 1:
            sname = self._STATE_NAMES.get(state, f"0x{state:02X}")
            log.warning("HUB EVENT: GHOST frame dropped — mount=%d rssi=%d dBm "
                        "state=%s flags=0x%02X | hub uptime %.1fh (%ds) | total ghost drops=%d",
                        mount, rssi, sname, flags, hrs, uptime, self._hub_ghost_drops)
        elif kind == 2:
            log.warning("HUB EVENT: hub SELF-REINIT of ESP-NOW — TX wedge on %s "
                        "for %ds (fail run %d) | hub uptime %.1fh",
                        self._wedge_who(mount), state, flags, hrs)
        elif kind == 3:
            log.warning("HUB EVENT: hub SELF-RESTART imminent — TX wedge on %s "
                        "persisted %ds despite reinit | hub uptime %.1fh "
                        "(brief disconnect expected)",
                        self._wedge_who(mount), state, hrs)
        elif kind == 4:
            log.info("HUB EVENT: hub MAINTENANCE RESTART at %dh uptime (system idle) "
                     "— brief disconnect expected", state)
        elif kind == 5:
            log.info("HUB EVENT: mount PAIRED — CAM %d bound to MAC ..:%02X:%02X "
                     "(rssi=%d dBm) | hub uptime %.1fh",
                     mount, state, flags, rssi, hrs)
        elif kind == 6:
            log.info("HUB EVENT: mount RENUMBERED — CAM %d → CAM %d (MAC ..:%02X) "
                     "| hub uptime %.1fh",
                     state, mount, flags, hrs)
        elif kind == 7:
            log.warning("HUB EVENT: PAIRING CONFLICT — device ..:%02X:%02X claims "
                        "CAM %d but that slot is bound to another mount; claim "
                        "rejected (renumber one of them on its setup screen)",
                        state, flags, mount)
        elif kind == 8:
            # Own layout: [1..4] peer IP, [5..6] reply port, [7..8] messages
            # sent since the last report.  The hub's USB serial carries the
            # binary packet stream, so this is the only readable place to say
            # where OSC feedback is going — and UDP reports no error, so a
            # count climbing next to dark buttons is the distinguishing symptom.
            ip   = ".".join(str(b) for b in pkt.payload[1:5])
            port = int.from_bytes(pkt.payload[5:7], "big")
            sent = int.from_bytes(pkt.payload[7:9], "big")
            log.info("HUB EVENT: OSC feedback → %s:%d — %d message(s) sent%s",
                     ip, port, sent,
                     "" if sent else "  (nothing sent since last report)")
        elif kind == 9:
            # Own layout: [1] worst loop section, [2..3] that section's worst
            # pass (ms), [4..5] worst whole pass (ms), [6..7] loops/s,
            # [8] serial frames dropped.  The hub had no loop timing at all
            # until a 13.8 s stall wedged a mount and nothing could say where
            # the time had gone.
            names = ("top", "accept", "sat", "osc", "tcp", "usb", "ws",
                     "disp", "relay")
            sec  = names[pkt.payload[1]] if pkt.payload[1] < len(names) else "?"
            sms  = int.from_bytes(pkt.payload[2:4], "big")
            pms  = int.from_bytes(pkt.payload[4:6], "big")
            lps  = int.from_bytes(pkt.payload[6:8], "big")
            drop = pkt.payload[8]          # percent of serial frames dropped
            fn = log.warning if pms >= 1000 else log.info
            fn("HUB LOOP: %d loops/s | worst pass %d ms | worst section '%s' "
               "%d ms", lps, pms, sec, sms)

            # Said on a CHANGE, not on every report.
            #
            # It used to ride on the line above, every 30 s, for ever: the hub's
            # USB port has nothing reading it because the app is on TCP and USB
            # is power and flashing only, so "all frames dropped" was the
            # permanent normal state. A warning that is always on is not a
            # warning — it trains the eye past the line, and the case that
            # matters (something IS reading and losing frames) would have
            # scrolled by in the same words.
            #
            # The first report after a restart states the state whatever it is,
            # so a rotated log always establishes its baseline rather than
            # leaving it to be inferred from silence.
            state = "unread" if drop >= 100 else ("partial" if drop else "clean")
            # It counts over the 30 s before the report.  What was dropped before
            # this app opened the port is not its doing: the next report tells.
            if (drop and self._on_usb()
                    and time.monotonic() - self._last_connect_t < self.HUB_LOOP_REPORT_S):
                state = self._hub_usb_state
            if state != self._hub_usb_state:
                first = self._hub_usb_state is None
                self._hub_usb_state = state
                if state == "unread":
                    log.info("HUB USB serial: nothing is reading it, frames "
                             "dropped%s — normal when the app is on TCP and USB "
                             "is power and flashing only", " (at startup)" if first else "")
                elif state == "partial":
                    log.warning("HUB USB serial: %d%% of frames dropped — "
                                "something IS reading the port and not keeping "
                                "up, which loses hub diagnostics", drop)
                else:
                    log.info("HUB USB serial: being read cleanly, no frames "
                             "dropped")
        elif kind == 10:
            # Frames the hub SHED to a slow TCP client — counted since 2026-06,
            # reported only to a serial port nothing reads, in a build where the
            # report was compiled out.  It is the hub's one deliberate
            # frame-discard path, and it does not distinguish a STATUS (replaced
            # 200 ms later, safe to drop) from an ACK (never repeated, so a
            # dropped one looks exactly like a command the mount ignored).
            drop = int.from_bytes(pkt.payload[1:5], "big")
            sent = int.from_bytes(pkt.payload[5:9], "big")
            log.warning("HUB SHED %d of %d client writes (%.1f%%) — a dropped ACK "
                        "is indistinguishable from a command that never landed",
                        drop, sent, 100.0 * drop / max(1, sent))
        elif kind == 11:
            # The relay queue refusing a frame — until now the one discard on
            # this rig with no counter at all: xQueueSend() with a zero timeout
            # and its result thrown away.  It only bites mounts on the hub's own
            # radio, whose frames are enqueued by the WiFi task asynchronously;
            # satellite frames are enqueued inside loop() in the same pass that
            # drains the queue, so they never find it full.
            drop = int.from_bytes(pkt.payload[1:5], "big")
            q    = int.from_bytes(pkt.payload[5:9], "big")
            log.warning("HUB RELAY QUEUE FULL — dropped %d of %d frames (%.1f%%) "
                        "arriving from mounts; a dropped ACK reads as a command "
                        "the mount ignored",
                        drop, q, 100.0 * drop / max(1, q))
        elif kind == 12:
            # The hub rebinding a mount.  Every one of these zeroes the hub's
            # last-seen for that slot, so the next STATUS reads as a fresh
            # connect: the display flaps the mount in and out and the log fills
            # with "mount N ONLINE" for no stated reason.  Until now these were
            # announced only by Serial.printf — on a bench rig the PC app owns
            # that port and reads it as a packet stream, so they were discarded
            # as noise between frames.
            acts = {1: "RENUMBERED to an empty slot", 2: "REPLACED (rebound)",
                    3: "FORGOTTEN (unbound)"}
            mac = ":".join(f"{b:02X}" for b in pkt.payload[3:9])
            log.warning("HUB PAIRING: cam%d %s — %s | this resets the hub's "
                        "last-seen, so the next STATUS looks like a new connect",
                        pkt.payload[1], acts.get(pkt.payload[2], f"action {pkt.payload[2]}"), mac)
        elif kind == 15:
            # The hub's radio refused a frame outright.
            #
            # This never reached anyone before. A rejected send is not a failed
            # send: it never becomes a transmission, so txfail cannot move and
            # every counter that leaves the hub reads normal. On 2026-09-12 all
            # three directly-radioed mounts took 0 of ~85 commands each for
            # 2 h 40 m, the two reached through a satellite ran at 100%
            # throughout, and the hub reported txfail flat at 23, nothing held
            # back, no overflow, a steady leak floor and a 10-20 ms loop. The
            # only line that said otherwise went to a serial port inside an
            # enclosure.
            #
            # The error name is the point. NO_MEM is the TX-buffer wedge;
            # NOT_FOUND means the peer entry is gone, which a peer refresh
            # fixes and a reboot is overkill for; IF means the interface is
            # down. They are not the same fault and the count alone cannot
            # separate them.
            code = pkt.payload[3]
            runs = pkt.payload[4]
            try:
                why = EspnowRejectCode(code).name
            except ValueError:          # a hub newer than this app
                why = "code %d" % code
            more = (" (+%d%s since the last report)"
                    % (runs, "+" if runs == 255 else "")) if runs else ""
            log.warning("HUB EVENT: ESP-NOW REFUSED a send to cam%d — %s%s. "
                        "A refused send never goes on air, so txfail cannot "
                        "see this.", mount, why, more)
        elif kind == 14:
            # One outage, as it ends.  The duration is the gap in that mount's
            # own traffic — last packet before it went quiet to first packet
            # after — so it counts a bridge reboot, an ESP-NOW reinit, a radio
            # wedge and a pulled plug alike.  From the operator's chair those
            # are the same event: the mount did not answer.
            secs = (pkt.payload[3] << 8) | pkt.payload[4]
            if not self.startup.quiet(mount, time.monotonic()):   # not a start-up
                log.warning("MOUNT OUTAGE: cam%d was uncontrollable for %ds", mount, secs)
        elif kind == 13:
            # An OSC camera command, by name.
            #
            # Every camera command travels as one CMD_CAM_CONTROL, so the
            # satellite's per-type counter cannot tell a tally from a focus, and
            # that counter is printed as a top-3-per-window summary — so a few
            # camera commands disappear behind PING and JOG completely.  Asked
            # which commands had gone out, the log could only say "at least 3,
            # some of them CAM_CONTROL".  This is the hub naming each one.
            #
            # Tally arrives as the raw 5.11 fixed-point value that goes to the
            # camera, so what is logged is what was sent, not what was meant.
            verb  = pkt.payload[2]
            value = (pkt.payload[3] << 8) | pkt.payload[4]
            if verb == 0:
                what = "autofocus"
            elif verb in (1, 2, 3):
                lamp = {1: "both", 2: "front", 3: "rear"}[verb]
                what = f"tally {lamp} = {value / 2048.0:.2f}"
            elif verb == 4:
                what = "record START" if value == 2 else "record STOP"
            elif verb == 5:
                # TEMPORARY — an OSC jog, which the PC app cannot otherwise see:
                # these reach the mounts through the hub and never pass through
                # this app at all.
                mask, neg = value & 0x0F, (value >> 8) & 0x0F
                if not mask:
                    what = "jog STOP"
                else:
                    ax = [n for b, n in ((1, "pan"), (2, "tilt"),
                                         (4, "slider"), (8, "zoom")) if mask & b]
                    sign = ["-" if neg & b else "+"
                            for b, _ in ((1, 0), (2, 0), (4, 0), (8, 0)) if mask & b]
                    what = "jog " + ", ".join(f"{n}{s}" for n, s in zip(ax, sign))
            else:
                what = f"verb {verb} = {value}"
            log.info("OSC CMD: cam%d %s", mount, what)
        elif kind == 16:
            # Somebody will wonder why their stick does nothing.  Once for each stick.
            log.warning("E-STOP: the stick held on %s, for %s, is ignored until it has been "
                        "let go", MC_SOURCES.get(state, "another device"),
                        f"cam{mount}" if mount else "every mount")
        else:
            sname = self._STATE_NAMES.get(state, f"0x{state:02X}")
            log.info("HUB EVENT: mount %d ONLINE — rssi=%d dBm state=%s flags=0x%02X "
                     "| hub uptime %.1fh (%ds)",
                     mount, rssi, sname, flags, hrs, uptime)

    def _log_wedge_side(self, now: float, mount: int = 0) -> None:
        """At wedge time, say WHERE the stall is — with only the evidence to hand.

        The hub's USB-RX counters answer one question: are our bytes reaching
        the hub?  Frozen means they are not (host-side, a Windows USB-CDC OUT
        halt).  Climbing means they are.

        Climbing does NOT mean the hub is at fault, and this used to say it did:
        "HUB-SIDE — bytes ARE reaching the hub but aren't forwarded; fix is in
        hub firmware".  That is a false dichotomy — it rules out the host and
        then blames the hub without ever having looked past it.  The mount is
        the third possibility and, on this rig, the usual one.

        Logged on 2026-09-04 19:47, one line apart:

            → HUB-SIDE — ... fix is in hub firmware
            Mount 1 unreachable 12.8s, but mount 4 is still ACKing — ...
            this is mount-side. Not touching the hub; mount 1 likely needs a
            power cycle.

        The second was right: cam1's bridge had run its ESP-NOW stack out of
        memory and rebooted itself a second later.  The first was the more
        alarming of the two and would have sent someone into hub firmware.

        So the mount is ruled out before the hub is blamed, using the check
        that already existed for it — an ACK from any OTHER mount proves the
        hub's transmit path works, which leaves the silent mount as the fault."""
        if self._hub_diag_rx_t is None:
            # Say what is actually unknown.  "Firmware may predate the
            # diagnostic" was written when USB was the only transport and was
            # simply wrong once the hub was current but the packet was still
            # Serial-only — it sent people looking at the wrong thing.
            log.warning("WEDGE mount=%d host/hub: no HUB_DIAG received, so we cannot "
                        "tell whether our bytes are reaching the hub. Either the hub "
                        "predates the diagnostic, or it is current but not sending it "
                        "on this transport (it was Serial-only before 2026-08-04).",
                        mount)
            return
        since_diag = now - self._hub_diag_rx_t
        since_adv  = (now - self._hub_rx_last_advance_t
                      if self._hub_rx_last_advance_t is not None else 1e9)
        if since_diag > 3.0:
            verdict = "INCONCLUSIVE — hub diag itself stale (hub→PC also affected?)"
        elif since_adv >= 2.5:
            verdict = ("HOST-SIDE — our bytes are NOT reaching the hub "
                       "(Windows USB-CDC OUT halt); fix is host port/cable/driver")
        else:
            peer  = self._hub_tx_proven_ok(now, mount) if mount else 0
            relay = self._mount_relay(mount) if mount else ""
            if relay:
                # The route decides this before any ACK does.  Another mount
                # ACKing proves the hub's radio works, and this mount is not on
                # it — the frames go out over Ethernet to the relay and onto a
                # different radio entirely.
                age = self._relay_refusing_age(relay, now)
                when = (f"and {relay} last refused a downlink {age:.1f}s ago"
                        if age >= 0 else
                        f"and {relay} has not been seen refusing, so check its "
                        f"downlink line anyway")
                verdict = (f"SATELLITE-SIDE — our bytes reach the hub, but mount "
                           f"{mount} is relayed by {relay} and not by this hub's "
                           f"radio, {when}. Check {relay} before the mount")
            elif peer:
                verdict = (f"MOUNT-SIDE — our bytes reach the hub, and mount {peer} "
                           f"is still ACKing, so the hub forwards fine. Mount {mount} "
                           "is the fault; check its bridge, not the hub")
            elif (mount and self._relay_still_acking(now)
                    and self._direct_mounts_silent(now) >= 2):
                # Several mounts on the hub's OWN radio are silent at once while
                # one reached through a satellite is answering. The relayed ACK
                # crosses Ethernet and never touches the radio, so it proves the
                # hub, its link and its relay path are all fine — and the only
                # thing left that every silent mount shares is the radio.
                #
                # 2026-09-12 is what this is for. cam1/2/3 are direct and took
                # 0 of 81, 0 of 80 and 0 of 78 commands; cam4 and cam5 go through
                # Foyer and ran 100% throughout. It lasted 2 h 40 m and this line
                # said "nothing here separates them" for all of it, while the
                # route table separated them completely.
                #
                # The >= 2 is the whole safety of it. One direct mount silent is
                # equally its own radio — the common case here — which is why
                # the ambiguous verdict below still exists and still fires.
                who_ok = self._relay_still_acking(now)
                n_out  = self._direct_mounts_silent(now)
                verdict = (f"HUB RADIO — {n_out} mounts on the hub's own radio have "
                           f"stopped answering together, while mount {who_ok} is "
                           f"still ACKing through a satellite. That reply crosses "
                           f"Ethernet and never touches the radio, so the hub, its "
                           f"link and its relay path are all fine and the radio is "
                           f"what they share. No mount needs touching")
            elif mount:
                verdict = ("HUB-SIDE OR MOUNT-SIDE — our bytes reach the hub, but no "
                           "other mount is ACKing either, so nothing here separates a "
                           "hub that has stopped forwarding from a mount that has "
                           "stopped answering. Power one other mount on to tell them "
                           "apart")
            else:
                verdict = ("PAST THE HUB — our bytes reach the hub, so the host and "
                           "the OUT pipe are fine; the fault is downstream of it")
        log.warning("WEDGE mount=%d host/hub: hub_rx_bytes=%d pkts=%d | hub last received "
                    "PC bytes %.1fs ago | last diag %.1fs ago → %s",
                    mount, self._hub_rx_bytes, self._hub_rx_pkts, since_adv, since_diag, verdict)

    # ------------------------------------------------------------------
    # Diagnostic helpers — TX command / ACK round-trip tracking
    # ------------------------------------------------------------------

    @staticmethod
    def _new_cmd_stat() -> dict:
        return {"sent": 0, "acked": 0, "lost": 0, "slow": 0,
                "rtt_sum": 0.0, "rtt_max": 0.0}

    def _cmd_ledger_tick(self, now: float) -> None:
        """Age out commands nothing answered, and report per mount.

        The report is what the operator actually asked for: not "did anything
        reboot", but what fraction of what the app asked a mount to do, the
        mount did.  Those are different questions and a rig can pass the first
        while failing the second — mount 4 spent an hour looking perfectly
        connected while dropping 79% of its commands.
        """
        listening = self.reading_since(now)     # what nobody has read yet is not lost
        with self._diag_lock:
            for seq in [q for q, (t, _m) in self._cmd_ledger.items()
                        if now - max(t, listening) > self.CMD_DEADLINE_S]:
                t, mnt = self._cmd_ledger.pop(seq)
                if self.startup.quiet(mnt, t):
                    self.startup.fold(mnt, "lost")   # sent while it started up
                    continue
                self._cmd_stat.setdefault(mnt, self._new_cmd_stat())["lost"] += 1
            if now - self._cmd_report_t < self.CMD_REPORT_S:
                return
            self._cmd_report_t = now
            snapshot = {m: dict(v) for m, v in self._cmd_stat.items()}
            self._cmd_stat = {}
        for mnt in sorted(snapshot):
            v = snapshot[mnt]
            done = v["acked"]
            # In flight at the cut-off: neither answered nor yet late.  Excluded
            # from the denominator rather than counted as either.
            settled = done + v["lost"]
            if not settled:
                continue
            pct  = 100.0 * done / settled
            mean = (v["rtt_sum"] / done) if done else 0.0
            who  = "hub" if mnt == 0xFE else f"cam{mnt}"
            fn = log.warning if v["lost"] or v["slow"] else log.info
            fn("CMD %-5s %d/%d acknowledged (%.3f%%) | lost %d, slow %d | "
               "rtt mean %.0f ms, worst %.0f ms",
               who, done, settled, pct, v["lost"], v["slow"], mean, v["rtt_max"])

    def _note_tx_command(self, data: bytes) -> None:
        """Called from the TX thread after an interesting command is written.
        Logs it and records its seq so the matching ACK can be timed."""
        if len(data) <= _PKT_OFF_CMD:
            return
        cmd_val = data[_PKT_OFF_CMD]
        if cmd_val in _TX_QUIET_CMDS:
            return
        seq = (data[_PKT_OFF_SEQ_HI] << 8) | data[_PKT_OFF_SEQ_LO]
        mount = data[_PKT_OFF_MOUNT]
        name = _cmd_name(cmd_val)
        if cmd_val in _TX_UNACKED_CMDS:
            log.info("TX → %-18s mount=%d seq=%d (%d bytes) — answered with names, "
                     "not an ACK", name, mount, seq, len(data))
            return
        now = time.monotonic()
        self._tx_cmd_sent += 1
        self._last_tracked_tx_t = now
        with self._diag_lock:
            self._pending_acks[seq] = (now, name, mount)
            self._cmd_ledger[seq] = (now, mount)
            self._cmd_stat.setdefault(mount, self._new_cmd_stat())["sent"] += 1
        log.info("TX → %-18s mount=%d seq=%d (%d bytes) — awaiting ACK",
                 name, mount, seq, len(data))

    def seconds_since_tracked_tx(self) -> float:
        """Seconds since the last ACK-tracked command was written.  The idle
        probe uses this to inject a probe only when the user isn't operating."""
        return time.monotonic() - self._last_tracked_tx_t

    def _note_rx_ack(self, pkt: Packet) -> None:
        """Called from the RX thread for every received packet.  If it's an
        ACK/NACK matching a tracked command, logs the round-trip time."""
        if pkt.cmd not in (Cmd.ACK, Cmd.NACK):
            return
        if len(pkt.payload) < 2:
            return
        acked_seq = (pkt.payload[0] << 8) | pkt.payload[1]
        # Ledger first, and unconditionally: this must not inherit the pruning
        # below, which is what hid late answers from the record.
        with self._diag_lock:
            rec = self._cmd_ledger.pop(acked_seq, None)
            if rec is not None and self.startup.quiet(rec[1], rec[0]):
                rec = None                 # sent while it started up: not in the figures
            if rec is not None:
                sent_t, mnt = rec
                st = self._cmd_stat.setdefault(mnt, self._new_cmd_stat())
                rtt = (time.monotonic() - sent_t) * 1000.0
                st["acked"] += 1
                st["rtt_sum"] += rtt
                if rtt > st["rtt_max"]: st["rtt_max"] = rtt
                if rtt > self.CMD_SLOW_MS: st["slow"] += 1
        with self._diag_lock:
            entry = self._pending_acks.pop(acked_seq, None)
            # An ACK proves the mount is responding *now*, so anything we sent it
            # earlier is lost, not outstanding.  Drop those too.
            #
            # Without this, one dropped ACK left a stale entry ageing for the full
            # 60 s prune window, _oldest_overdue() reported it as an unacked
            # command, and the wedge logic escalated to reinit-then-restart the
            # hub — while that mount was demonstrably healthy and ACKing every
            # subsequent command.  A single lost packet rebooted the hub, and the
            # reboot is what actually dropped the mounts.
            if entry is not None:
                sent_at = entry[0]
                for s in [s for s, (t, _n, m) in self._pending_acks.items()
                          if m == entry[2] and t <= sent_at]:
                    del self._pending_acks[s]
        if entry is None:
            return   # ACK for a periodic/quiet command we didn't track
        sent_t, name, mount = entry
        now_t = time.monotonic()
        dt_ms = (now_t - sent_t) * 1000.0
        self._tx_cmd_acked += 1
        self._mount_last_ack[mount] = now_t
        # This mount has now proven it can respond — its future silence is a real
        # wedge signal, unlike a mount that has never been heard from.  (The ACK
        # also removes this seq from _pending_acks above, so it no longer counts
        # toward the wedge age — that is what clears a suspected wedge.)
        self._acked_mounts.add(mount)
        if pkt.cmd == Cmd.NACK and len(pkt.payload) >= 3:
            log.warning("RX ← NACK  %-18s seq=%d err=%d (%.0f ms)",
                        name, acked_seq, pkt.payload[2], dt_ms)
        else:
            log.info("RX ← ACK   %-18s seq=%d (%.0f ms)", name, acked_seq, dt_ms)

    def _wedge_check(self, now: float) -> tuple[float, int, int]:
        """Inspect in-flight tracked commands for a wedged command link.

        Returns (oldest_overdue_age, oldest_mount, pending):
          oldest_overdue_age — age (s) of the oldest unacked command to a mount
                               that has ACKed before.  When this exceeds
                               WEDGE_DETECT_S the PC→hub command path is wedged.
                               Commands to mounts never heard from (absent) are
                               ignored — they would otherwise force a reconnect
                               loop when not all mounts are connected.  Mounts
                               that ACKed inside MOUNT_ACK_STALE_S are ignored
                               too: a live mount with one lost ACK is not a
                               wedge, and treating it as one restarts the hub
                               (all mounts down) to cure a mount that was never
                               ill.  A mount that is sending but not ACKing is
                               NOT excused — that is the hub→mount send wedge
                               and it has to escalate.
          oldest_mount       — mount_id that owns that oldest command (0 if none).
                               Lets the log attribute a wedge to a specific mount,
                               so with several connected we can see whether wedges
                               cluster on one unit or spread across the shared link.
          pending            — total commands still awaiting an ACK.

        While a board takes in new firmware, every mount counts as having answered.
        Answers can be late or lost then without the link being stuck, and restarting
        the hub would throw the update away: on 2026-12-25 it was 11 s short of that.
        The board says so several times a second, so this ends with the update, or
        with the link to that board; from then on everything counts afresh.  The same
        after the app itself stood still: the answers were there, nobody read them.

        Also prunes entries older than 60 s so the dict can't grow without bound
        (e.g. a permanently-absent mount queried every few seconds).
        """
        oldest = 0.0
        oldest_mount = 0
        taken = max(self._fw_taken_t, self.reading_since(now))
        with self._diag_lock:
            for s in [s for s, (t, _n, _m) in self._pending_acks.items()
                      if now - t > 60.0]:
                del self._pending_acks[s]
            for t, _name, mt in self._pending_acks.values():
                if mt not in self._acked_mounts and mt not in self._rx_mounts:
                    continue                      # absent mount — never escalate
                if now - max(self._mount_last_ack.get(mt, 0.0), taken) < self.MOUNT_ACK_STALE_S:
                    continue                      # still ACKing — not wedged
                if now - self._mount_last_rx.get(mt, 0.0) > self.MOUNT_SILENT_S:
                    continue                      # not talking at all — it is
                                                  # switched off, not wedged
                if self.startup.quiet(mt, now):
                    continue                      # being powered up or flashed:
                                                  # on 2026-10-07 cam1's flash
                                                  # forced a reconnect of the hub
                age = now - max(t, taken)
                if age > oldest:
                    oldest = age
                    oldest_mount = mt
            pending = len(self._pending_acks)
        return oldest, oldest_mount, pending

    def cam_ble_link(self, mount_id: int):
        """One of True, False, "unpaired", or None.

        Four states because each wants a different sentence from the UI:
        True = usable; False = camera off or out of range, try the camera;
        "unpaired" = the mount has no bond and has given up, reflash it;
        None = firmware predates camera support, reflash it with anything
        current.  Collapsing any pair of these sends someone to check the
        wrong thing.
        """
        return self._cam_ble.get(mount_id)

    def _hub_tx_proven_ok(self, now: float, exclude_mount: int) -> int:
        """Return a mount_id (other than exclude_mount) that has ACKed inside
        MOUNT_ACK_STALE_S over the HUB'S OWN RADIO, or 0 if none has.

        An ACK from another mount on this radio is proof the hub's ESP-NOW
        transmit path works — the command reached that mount and its reply came
        back.  So a single unreachable mount alongside a healthy one is a
        MOUNT-side fault, and no hub-level recovery can help: reinit and restart
        both take every other mount down for nothing.

        A SATELLITE-RELAYED mount is not that proof and never was.  Its commands
        go out over Ethernet to the satellite, which transmits them on its own
        radio; the hub's ESP-NOW path is not involved at any point, so its ACK
        is silent on the only question being asked.  On 2026-09-09 the hub's
        send callback stalled twice, and both times this said:

            Mount 1 unreachable 8.5s, but mount 4 is still ACKing —
            hub TX is healthy, so this is mount-side.  Not touching the hub;
            mount 1 likely needs a power cycle.

        cam4 was via Foyer.  The verdict was exactly backwards, and the hub's own
        detector — which does make this distinction — was reinitialising its
        radio at that moment.  The hub firmware learned it the same way, after a
        rig logged 61 escalations all naming the satellite-attached mount
        (esp32_hub_eth.ino, "A satellite-relayed mount is NOT judged by this
        radio"); this copy of the judgement never got the exclusion.

        Seen 2026-07-30 14:37: mount 4 went silent (bridge and Teensy together,
        never returned, needed a power cycle) while mounts 1 and 5 sat at 100%
        ACK throughout.  The ladder restarted a demonstrably healthy hub anyway.
        The hub-wedge signature is different and unmistakable: EVERY mount stops
        ACKing at once and the hub's own txfail counter stops advancing.
        """
        with self._diag_lock:
            for mt, t in self._mount_last_ack.items():
                if mt == exclude_mount or (now - t) >= self.MOUNT_ACK_STALE_S:
                    continue
                # Unknown route reads as direct: that is what an older hub, or
                # the first seconds of a session, look like, and it keeps the
                # old behaviour rather than silently answering 0 for everything.
                if 1 <= mt <= len(self._mount_route) and self._mount_route[mt - 1]:
                    continue                       # via a satellite — not our radio
                return mt
        return 0

    def _monitor_loop(self, link: Optional[int] = None) -> None:
        """Periodic health snapshot — diagnostic aid for the stall where the UI
        still shows the camera connected but commands stop reaching the hub.

        Reading the HEALTH line:
          - tx_thread=False                  → TX thread died (root cause found)
          - rx_thread=False                  → RX thread died
          - qdepth climbing, tx_written flat → TX thread stuck/dead; commands
                                               pile up unsent (the reported bug)
          - rx 'last' age keeps growing       → no packets arriving (hub/link)
          - transport_alive=False            → port/socket dropped
          - everything healthy but unresponsive → look upstream of the bridge
                                               (UI not calling send(), or the
                                               mount_manager not dispatching)
        """
        link = self._link_no if link is None else link
        last_health = 0.0
        while self._mine(link):
            time.sleep(self.MONITOR_TICK_S)
            if not self._mine(link):
                break
            now = time.monotonic()

            # ── Wedge detection (every tick) ──────────────────────────────
            oldest, wedged_mount, pending = self._wedge_check(now)
            wedged     = oldest > self.WEDGE_DETECT_S
            in_grace   = (now - self._last_connect_t) < self.POST_CONNECT_GRACE_S
            off_cool   = (now - self._last_forced_reconnect) >= self.RECONNECT_COOLDOWN_S
            if wedged and not in_grace and off_cool and self._reconnect_params:
                self._last_forced_reconnect = now   # paces this block to the cooldown
                is_tcp = self._reconnect_params.get('type') == 'tcp'
                self._log_wedge_side(now, wedged_mount)
                # "Link or mount?" is asked FIRST, before anything
                # transport-specific.  This check used to sit AFTER the is_tcp
                # branch, so on TCP a single dead mount forced a reconnect every
                # cooldown while every other mount ACKed normally — 456 of them
                # in one hour, each tearing down a working socket and re-running
                # the hub's accept path to reach a mount whose own radio is the
                # fault.  Reconnecting cannot fix a mount-side problem on any
                # transport, so the discrimination must not be transport-specific.
                witness = self._hub_tx_proven_ok(now, wedged_mount)
                if witness:
                    # Another mount is ACKing, so the hub can transmit.  This is
                    # one dead mount, not a hub wedge; no hub-level action can
                    # reach it and every rung below would drop the healthy mounts
                    # too — including, on TCP, whatever a satellite is relaying.
                    #
                    # Unless this mount is not on that radio at all.  See
                    # _mount_relay(): the witness proves the hub's own transmit
                    # path, and a relayed mount is not reached by it, so the
                    # conclusion does not follow and the advice it gave —
                    # power-cycle the mount — is expensive and wrong.
                    relay = self._mount_relay(wedged_mount)
                    if relay:
                        age = self._relay_refusing_age(relay, now)
                        log.warning("Mount %d unreachable %.1fs. It is relayed by %s, "
                                    "not by the hub's radio, so mount %d still ACKing "
                                    "proves nothing about this path%s. Check %s's "
                                    "downlink before touching the mount.",
                                    wedged_mount, oldest, relay, witness,
                                    (" — and %s last refused a downlink %.1fs ago"
                                     % (relay, age)) if age >= 0 else "",
                                    relay)
                    else:
                        log.warning("Mount %d unreachable %.1fs, but mount %d is still "
                                    "ACKing — hub TX is healthy, so this is mount-side. "
                                    "Not touching the hub; mount %d likely needs a power "
                                    "cycle.", wedged_mount, oldest, witness, wedged_mount)
                elif is_tcp:
                    # TCP: reconnecting re-runs the hub's accept() path, which
                    # refreshes the mount ESP-NOW peers — a real recovery action,
                    # but only once the fault is known NOT to be mount-side.
                    log.warning("Command link wedged on mount %d — oldest tracked command "
                                "unacked %.1fs (> %.1fs); forcing reconnect",
                                wedged_mount, oldest, self.WEDGE_DETECT_S)
                    # Only MARK it dead — the RX loop is the single owner of
                    # close()+reconnect; closing here too races pyserial's Windows
                    # close() and can crash the RX thread.
                    transport = self._transport
                    if transport:
                        transport.mark_dead()
                else:
                    # Serial: the USB link is healthy when this fires (hub_rx still
                    # climbing) — this is a hub→mount ESP-NOW send wedge that reopening
                    # COM can't fix.  PC→hub works, so command the hub to recover.
                    # Escalate: first a cheap ESP-NOW reinit; if the wedge persists
                    # past HUB_RESTART_AFTER_S the reinit didn't clear it, so command
                    # a full hub esp_restart() — the only confirmed cure.
                    if (oldest >= self.HUB_RESTART_AFTER_S
                            and now - self._last_hub_restart_t >= self.HUB_RESTART_MIN_INTERVAL_S):
                        self._last_hub_restart_t = now
                        try:
                            self.send(build_packet(0xFE, Cmd.HUB_RESTART))
                            log.warning("Command link wedged on mount %d %.1fs despite "
                                        "ESP-NOW reinit — commanding full hub restart "
                                        "(CMD_HUB_RESTART)", wedged_mount, oldest)
                        except Exception as e:
                            log.error("Failed to send hub restart: %s", e)
                    elif now - self._last_hub_reinit_t >= self.HUB_REINIT_MIN_INTERVAL_S:
                        self._last_hub_reinit_t = now
                        try:
                            self.send(build_packet(0xFE, Cmd.HUB_REINIT_ESPNOW))
                            log.warning("Command link wedged on mount %d %.1fs — sent "
                                        "CMD_HUB_REINIT_ESPNOW to clear the hub→mount "
                                        "ESP-NOW wedge", wedged_mount, oldest)
                        except Exception as e:
                            log.error("Failed to send hub ESP-NOW reinit: %s", e)
                    else:
                        log.warning("Command link wedged on mount %d — oldest tracked command "
                                    "unacked %.1fs (> %.1fs); awaiting hub recovery effect",
                                    wedged_mount, oldest, self.WEDGE_DETECT_S)

            # ── Health snapshot (slow cadence) ────────────────────────────
            self._cmd_ledger_tick(now)

            if self.HEALTH_LOG_INTERVAL > 0 and (now - last_health) >= self.HEALTH_LOG_INTERVAL:
                last_health = now
                rx_age = (now - self._last_rx_t) if self._last_rx_t is not None else -1.0
                tx_age = (now - self._last_tx_t) if self._last_tx_t is not None else -1.0
                rx_alive = self._rx_thread.is_alive() if self._rx_thread else False
                tx_alive = self._tx_thread.is_alive() if self._tx_thread else False
                transport = self._transport
                transport_alive = bool(transport and transport.alive)
                hub_diag_age = (now - self._hub_diag_rx_t
                                if self._hub_diag_rx_t is not None else -1.0)
                log.info(
                    "HEALTH connected=%s transport_alive=%s rx_thread=%s tx_thread=%s "
                    "qdepth=%d | rx_pkts=%d (last %.1fs ago) | "
                    "tx_queued=%d tx_written=%d (last %.1fs ago) | "
                    "cmds sent=%d acked=%d pending=%d | "
                    "hub_rx_bytes=%d pkts=%d (diag %.1fs ago) | ghost_drops=%d",
                    self._connected, transport_alive, rx_alive, tx_alive,
                    self._send_queue.qsize(),
                    self._rx_pkt_count, rx_age,
                    self._tx_queued_count, self._tx_written_count, tx_age,
                    self._tx_cmd_sent, self._tx_cmd_acked, pending,
                    self._hub_rx_bytes, self._hub_rx_pkts, hub_diag_age,
                    self._hub_ghost_drops,
                )
