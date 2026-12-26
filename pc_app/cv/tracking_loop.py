"""
TrackingLoop — detection-first closed-loop pan/tilt controller.

Architecture
------------
Two background workers run in parallel via separate ThreadPoolExecutors:

  Detector  (slow, ~50 ms per frame on the concert PC at 320 px):
    YOLOv8-nano — the pose model where it loads — runs at most every
    DETECT_MIN_GAP_S, finding all people in the frame and, with the pose
    model, where each one's head is.  Results update the detection overlay
    shown in the CV window and re-anchor the correlation tracker to prevent
    drift — and drive the mount themselves, so a tracker that cannot hold
    the person leaves it following at YOLO's rate rather than halting.

  Tracker  (fast, a few ms per frame):
    A correlation tracker (MOSSE by default) follows the selected person on
    every tick for smooth, low-latency motion.  When it loses them the mount
    is sent nothing — never driven on the last position — and brought to rest
    if YOLO has not found them again within LOST_STOP_S.  A tracker that has
    wandered onto the background instead (it reports success there for as
    long as it likes) is caught by YOLO seeing the person somewhere else —
    see UNCONFIRMED_ROUNDS.

The aim point is the HEAD: where the pose model put it, carried along with
the tracked box between detections.  Not a point down the box — the box grows
to the floor when a lectern stops hiding the legs, and up to the hands when
they are raised.  Without the pose model, 15% down the box as before.

Operator workflow
-----------------
  • Feed opens → people detected and shown as numbered blue boxes.
  • Operator clicks any box → mount starts tracking that person immediately.
  • Operator clicks a different box → smooth switch to that person.
  • "Stop Tracking" → detection continues, mount stops.  An E-STOP, from
    any device, ends it too.

Target point
------------
  target_cx / target_cy define where in the frame the tracked person's aim
  point should sit (offset from frame centre, in full-resolution pixels).
  Default: upper-third  (cy = -frame_h / 6, cx = 0 = horizontally centred).
  Operator can drag the ⊕ crosshair in the CV window to reposition it.

Fallback (YOLO unavailable)
---------------------------
  If ultralytics is not installed, detector_available is False and the CV
  window falls back to the original draw-a-box manual workflow.
"""
from __future__ import annotations

import concurrent.futures
import logging
import math
import os
import sys
import time
from dataclasses import replace

from PyQt6.QtCore import QObject, QTimer, Qt, pyqtSignal

import cv2
import numpy as np

from .capture import CaptureSource
from .company import Company, apart, inside, overlap
from .cv_claim import CvClaim
from .follow_law import (DEADBAND_FRACTION, TOO_FAR, FollowSpeed, Pace, Ramp, axis_speed,
                         fastest, jog_at)
from .glide import Glide, Slide
from .tracker import Tracker, TrackResult, PersonDetector, TrackerKind, Person
from comms.mount_manager import MountManager
from config.mount_config import MountConfig

log = logging.getLogger(__name__)

TRACK_RATE_HZ   = 30
TRACK_INTERVAL  = 1000 // TRACK_RATE_HZ   # ms between ticks
# The mount is jogged at most this often — the joystick's rate (JOG_RATE_HZ in
# motion/command_dispatcher.py, "responsiveness vs radio congestion"), and
# about what the concert PC's loop actually sent at its 21 ticks/s.  The
# tracker runs every tick; each jog carries the freshest aim.  Faster jogs buy
# little: the Teensy ramps every speed change at its acceleration anyway.
JOG_RATE_HZ     = 20
JOG_INTERVAL_S  = 1.0 / JOG_RATE_HZ
# YOLO again as soon as this long after the last one started.  It was every
# 10th tick: at the concert PC's 21 ticks/s, one result every 0.47 s for a
# ~50 ms job, with three cores idle.  Five a second re-anchors the tracker two
# and a half times as often, for about half a core more.
DETECT_MIN_GAP_S = 0.2
TRACK_SCALE     = 0.5   # downscale factor for CSRT (4× faster, small accuracy hit)
# A moment's loss is not a reason to stop.  The correlation tracker drops the
# person a few times every ten seconds (the concert PC's own counts), and YOLO
# finds them again within one DETECT_MIN_GAP_S.  So for LOST_STOP_S the mount is
# sent nothing and carries on as it was going — the Teensy's jog watchdog
# (JOG_WATCHDOG_MS, 500 ms) would stop it anyway — and only then is it brought
# to rest.  Stopping at once turned every loss into a stop-start.  Nothing is
# ever computed from the old position: the old code went on DRIVING toward it,
# for as long as the loss lasted.
#
# A picture that no longer changes is a loss too.  A capture card pulled out
# leaves its last frame behind, with the person off the target in it for ever,
# and the mount was turned toward them for as long.
LOST_STOP_S     = 0.35
# ... or sooner, on a computer whose tracker answers slowly: the watchdog counts from
# the last jog, not from the loss, and stops the motors dead, whatever their speed.  A
# mount still turning that has heard nothing for this long is brought to rest before it.
QUIET_S         = 0.4
# How long the person may stay lost, YOLO looking for them near where they
# were, before tracking is given up (tracking_lost) — once the mount rests.
MAX_LOST_S      = 2.0
IOU_REANCHOR    = 0.30  # minimum IoU to accept a YOLO detection as the same person
# The tracker has to keep being confirmed by YOLO.  A correlation tracker can
# settle on the background — the speaker's box, run to the floor beside the
# lectern, takes in a door frame and the lectern's edges — and go on
# reporting success there while the speaker walks away: in the replay of the
# operator's recording, 11 s on the wall, with YOLO seeing them every 0.2 s a
# little further off.  (The old loop did the same, at the same moment.)
#
# So when UNCONFIRMED_ROUNDS detections in a row see people but none where
# the tracker is, the tracker is dropped and the lost path takes over — unless
# the person was found, twice running, near where YOLO last saw them: within
# REACQUIRE_WIDTHS of their width, head to head.  A detection that sees NOBODY
# does not count toward that: YOLO at 320 px missed the speaker 16 times
# running in the same replay with the tracker squarely on them.
UNCONFIRMED_ROUNDS = 2
REACQUIRE_WIDTHS   = 1.5
# Nobody known to be somebody else is taken for them: see company.py.  The risk left: somebody
# who comes into the picture, that near, while they are out of sight.  And where there was
# nobody else, the only person in the picture is them, however far they could have WALKED
# meanwhile, in widths a second.
WALKED             = 2.0
# Covered all at once — a door, somebody stepping in front — the tracker can jump to anything
# like them, and is as content there.  Further than this from one picture to the next, in
# their widths and in the picture's, is no person moving, and it has lost them.
HOP_WIDTHS, HOP_PICTURE = 0.3, 0.02
# Of somebody who does not turn up where the tracker is, too little may show: their head and
# shoulders over a table, say.  At the size it sees the whole picture in, YOLO is not sure of
# those any more.  So it looks again, at the part of the picture they were in, CLOSER_WIDTHS
# of their widths across.  Measured, of people half hidden the whole picture gives 70 %, the
# closer look all but one in 200.  It costs a second look (28 ms on the iMac, 60 on the concert
# PC), and only while they are missing.
CLOSER_WIDTHS      = 2.6
# But the closer one looks at a wall, the more often there is somebody in it: one look in 700,
# though it is at least FOUND_SURE of them, as it is of nearly all the real ones.  So those
# are asked of everybody the tracker is not on; the closer look goes to somebody it is less sure
# of, near enough to be them, or else to where they were, and counts for CLOSER_REACH widths
# around; and after UNSEEN_LOG_S out of sight, or away from the tracker, they are believed when
# they are found twice running, in the same place.
FOUND_SURE         = 0.70
CLOSER_REACH       = 0.75
# ... and nobody is given up between those two looks.
AGAIN_S            = 0.5
# ...but nobody, for long enough, does.  2026-10-01 at the hall: the operator
# walked out through a door and the tracker stayed on a sliver of it — with
# the frame empty there was no one to see elsewhere, so nothing ever
# challenged it, and the mount held on the door until the operator stopped
# it.  Live, YOLO confirms the tracked person on all but a handful of its
# ~47 results every ten seconds while they are in view, so this long without
# one means they have gone: the tracker is dropped — the mount stops, YOLO
# looks for them near where it last saw them for MAX_LOST_S, then tracking
# is given up.
UNSEEN_DROP_S      = 3.0
# On a moving slider something in the room passes between them and the camera sooner or later,
# and the tracker takes hold of its edge and pulls the camera along with it.  There the head
# has something better to go by, the slide itself (glide.along), so the tracker has to be
# confirmed sooner: after two looks for them that found nobody, the closer ones included, they
# are hidden.  How long they stay out of sight is then up to the slide: it is only from its
# end that tracking is given up as anywhere else.
HIDDEN_DROP_S      = 0.5
# Out of sight for this long, they get a line in the log when they are back.
UNSEEN_LOG_S       = 1.0

# A head out of sight.  Somebody behind a lamp is still found: the rest of them, just as
# surely, in a box that begins below the lamp and with no head in it.  Aimed at the top of
# that box the camera dived 15 degrees and came back, 2026-12-26 on the operator's slide past
# "an object between me and the camera".  So a head that is not seen stays where it was,
# carried along with the tracked box, and what does show of them only leads it.
#
# A face is believed at once, unless it is a doubtful one in a strange place: of 156 hidden
# heads 9 had a "face" found for them all the same, on the shoulder beside the lamp.  Nearly
# all of those were under SURE_FACE, and most real ones over it; a real one under it is
# believed all the same within FACE_OFF of where the head was, a share of the person's height.
#
# Without a face there are two witnesses.  The tracker keeps the head's height well, and is
# dragged sideways by whatever passes in front.  The body — where the head was above the hips
# and the shoulders when the face was last seen — is right sideways, and its points are pushed
# down by what hides the rest, up to 9 % of the person's height.  So the head is where the
# tracker has it, never further than HIDDEN_OFF of their height from where the body puts it,
# and drawn there within HIDDEN_LEAN_S: across, and up or down.
SURE_FACE     = 0.90
FACE_OFF      = 0.06
HIDDEN_OFF    = (0.05, 0.10)
HIDDEN_LEAN_S = (1.0, 6.0)

# The aim point without the pose model: this fraction of the box's height
# from its top.  0.12 ≈ top of head, 0.20 ≈ eye-line.  A fraction of the
# HEIGHT slides down the body as the box grows — face behind a lectern, chin
# beside it — which is why the pose model's head is used whenever there is one.
HEAD_TRACK_FRACTION = 0.15

# One line in comms.log every CV_TIMING_REPORT_S while the feed runs: where
# the time goes, and how often the tracker loses the person.
#
# Added 2026-09-25.  On the production PC (a 4-core 7th-gen i5) the video was
# smooth but the box moved only about every 0.8 s, and the camera went
# move-stop-move.  Slow ticks, a slow display, slow YOLO, or a tracker that
# keeps losing the person between detections could each do that, and each
# wants a different fix.  This measures; it changes nothing.
CV_TIMING_REPORT_S = 10.0


def _timed(fn, arg, stats, bucket: str):
    """Run fn(arg) on a worker thread and record its duration in ms.

    The bucket is looked up when the job ENDS, so a job that straddles a
    report lands in the window it finished in."""
    t0 = time.perf_counter()
    try:
        return fn(arg)
    finally:
        getattr(stats, bucket).append((time.perf_counter() - t0) * 1000.0)


class _CvStats:
    """One report window.  The two workers only append durations to their
    lists; every other field is written on the Qt thread, in _tick."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.t0             = time.monotonic()
        self.cpu0           = time.process_time()
        self.ticks          = 0
        self.no_frame       = 0      # ticks with nothing from the camera yet
        self.tick_ms: list  = []     # the whole tick, display included
        self.show_ms: list  = []     # handing the frame to the display
        self.detect_ms: list = []    # YOLO, measured on its worker
        self.track_ms: list  = []    # tracker update, measured on its worker
        self.closer: list    = []    # second looks (CLOSER_WIDTHS): was a head found?
        self.hops           = 0      # tracker updates further off than a person can move
        self.heads          = 0      # detections with their face to be seen...
        self.led            = 0      # ...and without: see _hidden_head
        self.company        = 0      # the most people about besides them
        self.detect_results = 0
        self.detect_gaps: list = []  # seconds between YOLO results
        self.track_ok       = 0
        self.track_fail     = 0
        self.tracking_ticks = 0      # ticks with a person selected
        self.lost_ticks     = 0      # ...of which the tracker had lost them
        self.stale_drives   = 0      # ...and the mount was driven anyway, on
                                     # the last position the tracker gave
        self.reanchors      = 0
        self.found_near     = 0      # ...of which near where YOLO last saw them
        self.dropped        = 0      # trackers dropped: people seen, none there
        self.dropped_unseen = 0      # ...and: nobody confirmed for UNSEEN_DROP_S
        self.aim_err: list  = []     # px from the aim point to the target, per
                                     # fresh position
        self.crossings      = 0      # times the aim crossed the target (an
                                     # overshoot, or the person turning back)
        self.drive_calls    = 0      # fresh positions the drive saw...
        self.held           = 0      # ...with both axes holding (HOLD_FRACTION)
        self.glided         = 0      # ...while the slider moved, or the head still settled
        self.slid           = 0.0    # the fastest it slid, mm/s
        self.jogs           = 0      # jogs sent to the mount (see JOG_RATE_HZ)
        self.asked          = [0.0, 0.0]   # the most it was turned at, deg/s: pan, tilt
        self.stops          = 0      # times it was brought to rest for a lost track
        self.gave_up        = 0      # tracks abandoned (tracking_lost)


def _ms(v: float) -> str:
    return f"{v:.1f}" if v < 10 else f"{v:.0f}"


def _avg_max(v: list) -> str:
    if not v:
        return "none"
    return f"{_ms(sum(v) / len(v))} ms avg / {_ms(max(v))} max"


# How fast the mount is driven toward the target is follow_law.py's: in proportion to how far
# the head is from it, by the angle the lens shows.
#
# A still subject holds the shot still.  The mount moves only when the aim
# point leaves a box around the target — HOLD_FRACTION of the frame's width
# and of its height either side, each axis deciding for itself — and then
# brings it back to the target, the middle of the box, until within
# ARRIVE_FRACTION, where it stops and holds again.
#
# 2026-10-01, the operator, on the proportional drive: "quite jittery".  The
# CV TIMING line had the aim a median 7-11 px from the target, but crossing it
# 4-12 times every ten seconds: the mount answering every few pixels of pose
# jitter, sway and tracker wobble.  Their idea: "a point where any small
# movements don't move the mount, but when a subject leaves 'an area', the
# mount starts to move and puts the subject back to the centre".  The CV
# window draws the box and sets its size (its Hold slider); 0 follows every
# movement, as before.
#
# All that is for a mount that stands.  While its slider moves there is no box:
# glide.py.
HOLD_FRACTION     = 0.06
ARRIVE_FRACTION   = 0.015


# The speeds the firmware ships, until the CV window hands over the mount's own.
_SHIPPED = MountConfig(mount_id=0)


def _head_or_top(p: Person) -> tuple[float, float]:
    """Where a detected person's head is: the pose model's, or the top centre
    of their box — which a lectern does not move."""
    if p.head is not None:
        return p.head
    x, y, w, h = p.bbox
    return (x + w / 2, y)


class TrackingLoop(QObject):
    """
    Signals
    -------
    frame_ready(np.ndarray)    annotated frame for display (BGR, 3-channel)
    tracking_lost(str)         tracking has ended by itself, and why
    tracking_active(bool)      somebody is followed / nobody is any more
    detections_updated(list)   latest list of (x, y, w, h) person bboxes
    detector_ready(bool)       True once YOLO is available
    """

    frame_ready        = pyqtSignal(object)   # np.ndarray
    tracking_lost      = pyqtSignal(str)
    tracking_active    = pyqtSignal(bool)
    detections_updated = pyqtSignal(list)
    detector_ready     = pyqtSignal(bool)

    def __init__(self, mount_manager: MountManager,
                 capture: CaptureSource, parent=None,
                 tracker_kind: str = "mosse", detect_size: int = 416,
                 detector=None):
        # `detector`: a PersonDetector already loaded.  Loading one imports
        # torch and runs a warm-up pass, seconds on the M710q; the CV window
        # does that on a worker thread so its spinner can turn, then hands the
        # result in here.  None loads one now, as before.
        super().__init__(parent)
        self._mm       = mount_manager
        self._capture  = capture
        self._mount_id = 1
        # Tells the hub which camera CV Track has, so the multicam tracker
        # cannot take it meanwhile (cv_claim.py).  Kept in step on every tick,
        # and at once where tracking starts or stops.
        self._claim    = CvClaim(mount_manager.send_mc_pc_track)
        # Perf settings (see AppConfig.cv_tracker / cv_detect_size, and
        # tools/cv_benchmark.py for measuring a given machine).
        try:
            self._tracker_kind = TrackerKind(str(tracker_kind).lower())
        except ValueError:
            log.warning("Unknown cv_tracker %r — using MOSSE", tracker_kind)
            self._tracker_kind = TrackerKind.MOSSE
        # How fast (follow_law.py): the camera's Speed, the mount's own four
        # pan/tilt speeds, what each axis is doing, and how often the head's
        # position comes.
        self.follow      = FollowSpeed()
        self._pt_presets = lambda mount_id: _SHIPPED.pan_tilt_presets.speeds()
        self._sl_presets = lambda mount_id: _SHIPPED.slider_presets.speeds()
        self._ramps      = (Ramp(), Ramp())       # pan, tilt
        self._pace       = Pace()
        self._clock      = time.monotonic
        # The hold box (HOLD_FRACTION), and whether each axis — pan, tilt — is
        # on its way back to the target rather than holding.
        self._hold      = HOLD_FRACTION
        self._moving    = [True, True]
        self._sent_zero = False       # the stop for this hold has been sent
        # What the slider does, and each axis while it moves: see glide.py.
        self._slide     = Slide(mount_manager)
        self._glides    = (Glide(), Glide())      # pan, tilt

        # ── State ──────────────────────────────────────────────────────────
        self._detections:    list[tuple] = []    # latest YOLO person bboxes
        self._people:        list[Person] = []   # ...the same, with their heads
        self._selected_bbox: tuple | None = None  # current CSRT-tracked bbox
        self._tracking    = False
        self._tick_count  = 0
        # Where the head sits in the box, in pixels: across from its centre,
        # down from its top.  Measured on the last detection that placed it,
        # and carried with the box between detections.  From the TOP because
        # a box grows down when legs come out from behind a lectern, and the
        # top stays at the head.  None: aim down the box instead.
        self._head_off: tuple[float, float] | None = None
        # The way from their shoulders and from their hips to the head, px, and how tall
        # they were, when the face was last seen; and when the head was last measured or
        # led — see HIDDEN_OFF.
        self._to_head: dict[str, tuple[float, float]] = {}
        self._tall     = 0.0
        self._head_at  = 0.0
        # Half the height of the box the tracker was last started on.  The
        # tracker's own box is not that box: MOSSE rounds it up to a size its
        # FFT likes, keeping the centre (a 514 px box came back 540 tall, its
        # top 13 px higher).  So the top is rebuilt from the tracker's centre
        # and this, not read off the tracker's box.
        self._anchor_half_h: float | None = None
        self._aim_px:   tuple[int, int] | None = None   # drawn on the frame
        self._lost_since   = 0.0      # when the person was lost; 0 = not lost
        self._lost_stopped = False    # the mount is being brought to rest for it
        self._out_of_sight = False    # for long enough that the box in the picture says so
        self._grabbed      = None     # frames the device had sent at the last tick...
        self._picture_at   = self._clock()        # ...and when that last changed
        self._track_gen    = 0        # bumped on every tracker (re)start
        # The detection YOLO last confirmed the tracked person with, and how
        # many since have seen people but none where the tracker is — see
        # UNCONFIRMED_ROUNDS.
        self._last_seen: Person | None = None
        # How wide they are, px, all of them in sight: the widest box of theirs, slowly
        # forgotten.  Behind a pole only a strip of them shows, but that is as tall as ever,
        # and nobody is narrower than a third of their height.
        self._wide = 0.0
        self._company: Company | None = None      # who else is in the picture
        self._maybe: Person | None = None         # found again, but only once so far
        self._complained: set[tuple] = set()
        self._box_at = self._track_sent = 0.0     # the pictures of the tracked box, and of the update running
        self._unconfirmed  = 0
        self._confirmed_at = 0.0      # when YOLO last confirmed it — UNSEEN_DROP_S
        self._rates = (0.0, 0.0)      # what the glides knew when all of them was in sight
        self._aim_side = (0, 0)       # which side of the target, by axis — crossings

        # Target point — offset from frame centre (full-res pixels).
        # Upper-third default is applied when the operator first selects a
        # person (frame_h is known at that point).
        self._target_cx:  float = 0.0
        self._target_cy:  float = 0.0
        self._target_set: bool  = False   # True once manually positioned

        # Frame dimensions (updated each tick)
        self._frame_w = 1280
        self._frame_h = 720

        # ── Workers ────────────────────────────────────────────────────────
        self._detector = (detector if detector is not None
                          else PersonDetector(imgsz=detect_size))
        self._tracker  = Tracker()

        # Separate executors so detection and tracking run in parallel.
        self._detect_exec = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="yolo")
        self._track_exec  = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="csrt")

        self._detect_pending: concurrent.futures.Future | None = None
        self._track_pending:  concurrent.futures.Future | None = None
        self._track_pending_gen = 0   # the tracker start that update belongs to
        self._last_track:     TrackResult | None = None
        self._last_detect_submit = 0.0
        # The tracker's box when the running detection started (None if it
        # was not tracking).  A detection describes that frame, not the one
        # it is applied to — see _catch_up().
        self._detect_ref_box: tuple | None = None
        # The pose-aware call where the detector has one; a detector with only
        # detect() (the plain model's shape, and the tests' fakes) gives boxes
        # without heads, and the loop aims down the box.
        self._detect_fn = (self._detector.detect_people
                           if hasattr(self._detector, "detect_people")
                           else lambda f: [Person(tuple(b)) for b in self._detector.detect(f)])

        # CV TIMING — see CV_TIMING_REPORT_S.
        self._stats            = _CvStats()
        self._context_logged   = False
        self._last_detect_t    = 0.0
        self._frames_at_report = getattr(capture, "frames_grabbed", None)

        # PRECISE, or Windows runs it at 21 ticks/s, not 30.  Qt hands a coarse
        # timer of 20 ms-20 s to the Windows message timer, which fires only on
        # the system clock's 15.6 ms ticks: 33 ms becomes 47 — the concert PC's
        # CV TIMING read 21.0-21.3 ticks/s, every session.  A precise one goes
        # to the 1 ms multimedia timer (qeventdispatcher_win.cpp, Qt 6.8 and
        # dev alike).  Elsewhere coarse timers already keep time.
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(TRACK_INTERVAL)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._jog_due = 0.0           # when the next jog may go — see JOG_RATE_HZ
        self._jogged_at = 0.0         # when the last one went — see QUIET_S

        self.detector_ready.emit(self._detector.available)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def is_tracking(self) -> bool:
        return self._tracking

    @property
    def detector_available(self) -> bool:
        return self._detector.available

    @property
    def target(self) -> tuple[float, float]:
        """Current target point (cx, cy) offset from frame centre."""
        return (self._target_cx, self._target_cy)

    def set_mount(self, mount_id: int) -> None:
        """The camera whose picture this is.  Changed while somebody is followed,
        the one that had the head by mistake is stopped."""
        if mount_id == self._mount_id:
            return
        if self._tracking:
            self._part()
        self._mount_id = mount_id
        self._start_over()
        self._slide.forget()
        self._glides = (Glide(), Glide())

    def set_hold(self, fraction: float) -> None:
        """The hold box's half-size, a fraction of the frame's width and
        height — see HOLD_FRACTION.  0 follows every movement."""
        self._hold = max(0.0, float(fraction))

    def set_pt_presets(self, fn) -> None:
        """fn(mount_id) -> the mount's four pan/tilt speeds, (top speed deg/s,
        acceleration deg/s^2) each.  The drive asks for SPEEDS, so it has to
        know what the one named in each jog will run at."""
        self._pt_presets = fn

    def set_sl_presets(self, fn) -> None:
        """The same for the slider, mm/s and mm/s^2: how fast it can be, at the most."""
        self._sl_presets = fn

    @property
    def gliding(self) -> bool:
        """The head goes along with the slider: there is no hold box (glide.py)."""
        return any(g.on for g in self._glides)

    def set_tracker_kind(self, kind: TrackerKind) -> None:
        """Change the correlation tracker; takes effect on the next re-anchor."""
        self._tracker_kind = kind

    def set_target(self, cx: float, cy: float) -> None:
        """Reposition the target point (offset from frame centre, full-res px)."""
        self._target_cx  = cx
        self._target_cy  = cy
        self._target_set = True

    def select_person(self, bbox: tuple[int, int, int, int]) -> bool:
        """
        Start tracking, or switch to, the person with this bbox.  False if that failed.
        Called when the operator clicks a detection box in the CV window.
        Switching while already tracking gives a smooth subject transition —
        the P-controller simply sees a new (large) error and ramps toward it.
        """
        frame = self._capture.get_frame()
        if frame is None:
            return False

        self._frame_h, self._frame_w = frame.shape[:2]

        # Apply upper-third default on first selection if not manually set.
        if not self._target_set:
            self._target_cy = -self._frame_h / 6.0
            self._target_cx = 0.0

        # Initialise CSRT on the selected bbox (downscaled for speed).
        x, y, w, h = bbox
        if TRACK_SCALE < 1.0:
            tw = int(self._frame_w * TRACK_SCALE)
            th = int(self._frame_h * TRACK_SCALE)
            small  = cv2.resize(frame, (tw, th))
            scaled = (int(x * TRACK_SCALE), int(y * TRACK_SCALE),
                      max(1, int(w * TRACK_SCALE)), max(1, int(h * TRACK_SCALE)))
        else:
            small  = frame
            scaled = bbox

        was_tracking = self._tracking
        ok = self._tracker.init(small, scaled, self._tracker_kind)
        self._track_gen += 1
        if ok:
            self._selected_bbox = bbox
            self._box_at        = self._clock()
            self._tracking      = True
            self._lost_since    = 0.0
            self._lost_stopped  = self._out_of_sight = False
            self._last_track    = None
            # A new person: their head, not the last one's.
            self._head_off      = None
            self._to_head, self._tall = {}, 0.0
            self._anchor_half_h = h / 2
            clicked = self._person_for(bbox)
            self._take_head(clicked)
            self._last_seen     = clicked if clicked is not None else Person(tuple(bbox))
            self._unconfirmed   = 0
            self._maybe         = None
            self._confirmed_at  = self._clock()
            self._rates         = tuple(g.rate for g in self._glides)
            self._wide          = max(w, h / 3)
            self._company       = Company(self._last_seen, self._confirmed_at)
            if clicked is not None:
                self._company.note(self._confirmed_at, self._people, clicked, clicked, 0.0)
            self._aim_side      = (0, 0)
            self._start_over()
            # The hub hears that CV Track has the camera before its first jog,
            # so the multicam tracker is told "taken by CV Track", not "jogged".
            self._claim.update(True, self._mount_id)
            if not was_tracking:
                self.tracking_active.emit(True)
        else:
            log.warning("Failed to initialise correlation tracker on selected person")
        return ok

    def start_tracking(self, bbox: tuple[int, int, int, int]) -> bool:
        """
        Legacy API used by the manual-mode (YOLO unavailable) workflow.
        Identical to select_person() — kept so CVWindow works in both modes.
        """
        self.select_person(bbox)
        return self._tracking

    def stop_tracking(self, at_once: bool = False) -> None:
        """Stop following the selected person.  Detection continues.  The mount
        slows down to a stop, or stands still at once if somebody else's
        command for the head comes next."""
        self._part(at_once)
        self.let_go()

    def let_go(self) -> None:
        """Nobody is followed any more, and the mount is sent nothing: not even a
        stop.  For an E-STOP, from whichever device: it has stopped the mount, and
        the next jog, 50 ms on, used to set it going again."""
        self._drop_person()
        self._claim.update(False, self._mount_id)     # after its stop: the camera is free
        self.tracking_active.emit(False)

    def shutdown(self) -> None:
        """Stop following, the timer and the background threads.  Call before discarding."""
        if self._tracking:
            self.stop_tracking(at_once=True)          # no more ticks to slow it down...
        self._claim.update(False, self._mount_id)     # ...or, having given up, to say it
        self._timer.stop()
        self._detect_exec.shutdown(wait=False, cancel_futures=True)
        self._track_exec.shutdown(wait=False, cancel_futures=True)

    def _start_over(self) -> None:
        """Another person, or another camera's mount: brought to the target straight
        away, hold box or no box, and how far it turns is counted from here."""
        self._moving    = [True, True]
        self._sent_zero = False
        for ramp in self._ramps:
            ramp.turned = 0.0

    def _drop_person(self) -> None:
        self._tracking      = False
        self._selected_bbox = None
        self._lost_since    = 0.0
        self._aim_px        = None
        self._tracker.stop()
        self._track_gen    += 1
        for ramp, glide in zip(self._ramps, self._glides):
            ramp.stopped()
            glide.on = False

    def _give_up(self, why: str) -> None:
        """Tracking ends by itself, the mount at rest."""
        self._drop_person()
        self._stats.gave_up += 1
        log.info("CV Track: gave up following on camera %d: %s", self._mount_id, why)
        self.tracking_active.emit(False)
        self.tracking_lost.emit(why)

    def _part(self, at_once: bool = False) -> None:
        """The last jog to a mount.  Still turning, it is the smallest there is: the
        mount slows down to it for half a second, until its jog watchdog stops it.
        More of them, down to a standstill, could cut off a recall pressed meanwhile.
        Otherwise a stop, for all four axes: one for the head alone would drop a
        look-at subject chosen since."""
        now = self._clock()
        pan, tilt = (0, 0) if at_once else (r.resting_jog(now) for r in self._ramps)
        if pan or tilt:
            preset, _, _ = fastest(self._pt_presets(self._mount_id))
            self._mm.send_jog(self._mount_id, pan, -tilt, 0, 0, pt_preset=preset, axis_mask=0x03)
        else:
            st = self._mm.state(self._mount_id)
            self._mm.send_jog(self._mount_id, 0, 0, 0, 0, pt_preset=st.active_pt_preset,
                              sz_preset=st.active_sl_preset)
        for ramp in self._ramps:
            ramp.stopped()

    # ------------------------------------------------------------------
    # Tick — runs on the Qt main thread, must stay non-blocking
    # ------------------------------------------------------------------

    def _tick(self) -> None:
        t0 = time.perf_counter()
        # Before anything that can return early (no frame): the claim is
        # renewed while CV Track is on, and let go once it has given up, or
        # moved to another camera, before that camera's first jog.
        self._claim.update(self._tracking, self._mount_id)
        self._tick_body()
        st = self._stats
        st.ticks += 1
        st.tick_ms.append((time.perf_counter() - t0) * 1000.0)
        if time.monotonic() - st.t0 >= CV_TIMING_REPORT_S:
            self._report_timing()

    def _tick_body(self) -> None:
        st = self._stats
        frame = self._capture.get_frame()
        if frame is None:
            st.no_frame += 1
            return

        self._frame_h, self._frame_w = frame.shape[:2]
        self._tick_count += 1
        if not self._context_logged:
            self._log_context()

        now = self._clock()
        grabbed = getattr(self._capture, "frames_grabbed", None)
        if grabbed is None or grabbed != self._grabbed:
            self._grabbed, self._picture_at = grabbed, now
        frozen = now - self._picture_at >= LOST_STOP_S        # see LOST_STOP_S
        if self._tracking:
            self._slide.watch(self._mount_id, now)

        # ── YOLO detection (at most every DETECT_MIN_GAP_S) ───────────────
        if (self._detect_pending is None and self._detector.available
                and now - self._last_detect_submit >= DETECT_MIN_GAP_S):
            self._last_detect_submit = now
            self._detect_ref_box = (self._selected_bbox
                                    if self._tracking and self._tracker.active else None)
            mine = (self._me(), self._wide, self._tracker.active) \
                if self._tracking and self._head_off is not None else None
            self._detect_pending = self._detect_exec.submit(
                _timed, lambda f: self._look(f, mine, st), frame.copy(), st, "detect_ms")

        if self._detect_pending is not None and self._detect_pending.done():
            st.detect_results += 1
            if self._last_detect_t:
                st.detect_gaps.append(now - self._last_detect_t)
            self._last_detect_t = now
            try:
                people = self._detect_pending.result()
                self._people = people
                dets = [p.bbox for p in people]
                self._detections = dets
                self.detections_updated.emit(list(dets))

                # Re-anchor the tracker on a fresh detection of the tracked
                # person — it prevents drift, it brings back a person the
                # tracker lost, and it re-measures where their head is.
                # Caught up first: the detection is of an older frame.
                if self._tracking and self._selected_bbox is not None and not frozen:
                    people = self._catch_up()
                    held  = self._tracker.active
                    free  = self._company.free(now, people)
                    match = self._person_for(self._selected_bbox,
                                             [p for p in free if held or self._surely(p)])
                    if match is None or not (held or now - self._confirmed_at < UNSEEN_LOG_S):
                        # Not where the tracker is, or out of sight for a while:
                        # found twice running, in the same place, or it is a wall
                        # that looked like somebody for a moment.
                        found = match or self._near_last_seen(free, len(people))
                        near  = match is None
                        match = found if (found is not None and self._maybe is not None
                                          and apart(found, self._maybe) <= self._wide) else None
                        self._maybe = found
                        st.found_near += near and match is not None
                    else:
                        self._maybe = None
                    if match is None and people:
                        # People, but none where the tracker is — see
                        # UNCONFIRMED_ROUNDS.
                        self._unconfirmed += 1
                        if self._unconfirmed >= UNCONFIRMED_ROUNDS and self._tracker.active:
                            st.dropped += 1
                            self._drop_tracker(now)
                    gone = now - self._confirmed_at
                    if match is not None:
                        was = self._last_seen
                        self._reinit_tracker(match, frame)
                        if gone >= UNSEEN_LOG_S:
                            self._note_found(was, gone, now)
                    self._company.note(now, free, match, self._last_seen,
                                       (REACQUIRE_WIDTHS + WALKED * gone) * self._wide)
                    st.company = max(st.company, len(self._company.others))
                    if match is not None:
                        # A detection is a fresh position in its own right:
                        # drive on it.  Fed only by the tracker, the mount
                        # halted whenever a restarted tracker could not hold
                        # the person — in the replay, a quarter of restarts
                        # failed on the very frame they started on, MOSSE
                        # finding too little to lock onto in a dim, soft
                        # picture — though YOLO had them every 0.2 s.
                        self._drive_on(match.bbox)
                    elif self._tracker.active and (
                            gone >= (HIDDEN_DROP_S if self._slide.going(now) else UNSEEN_DROP_S)
                            or self._company.before(now, _head_or_top(self._last_seen))):
                        # Not confirmed for that long, whatever YOLO saw; or somebody else
                        # is before them, and the tracker is about to go off with that one.
                        st.dropped_unseen += 1
                        self._drop_tracker(now)
            except Exception as exc:
                self._complain("detection", exc)
            self._detect_pending = None

        # ── Tracker: collect the last update, then start the next ─────────
        # Collected whether or not the tracker is still active.  A tracker
        # that loses the person switches itself off with that very update, and
        # its failure is the one result that must be read: left unread, the
        # last SUCCESS stayed in force and the mount was driven on it — 84% of
        # one ten-second window on the concert PC, 2026-09-28.
        #
        # Collected BEFORE the next update starts, so there is one update per
        # tick.  Started only on the tick after a collect, it ran every other
        # tick at best: 1-10 updates a second against 21 ticks.
        fresh: TrackResult | None = None
        if self._track_pending is not None and self._track_pending.done():
            try:
                raw = self._track_pending.result()
                if self._track_pending_gen != self._track_gen:
                    raw = None       # for a box the tracker has since left
                if raw is not None:
                    if raw.success:
                        st.track_ok += 1
                    else:
                        st.track_fail += 1
                    # Scale bbox coordinates back to full resolution.
                    if TRACK_SCALE < 1.0 and raw.bbox is not None:
                        inv = 1.0 / TRACK_SCALE
                        bx, by, bw, bh = raw.bbox
                        raw = TrackResult(
                            success=raw.success,
                            cx=raw.cx * inv,
                            cy=raw.cy * inv,
                            bbox=(int(bx * inv), int(by * inv),
                                  max(1, int(bw * inv)), max(1, int(bh * inv))),
                        )
                    if raw.success and self._hopped(raw.bbox, self._track_sent - self._box_at):
                        raw = TrackResult(success=False, cx=0.0, cy=0.0, bbox=None)
                        st.hops += 1
                        self._tracker.stop()
                        self._track_gen += 1
                    self._last_track = raw
                    fresh, fresh_at = raw, self._track_sent
            except Exception as exc:
                self._complain("tracker", exc)
            self._track_pending = None

        if self._tracking and self._tracker.active and self._track_pending is None:
            if TRACK_SCALE < 1.0:
                tw = int(self._frame_w * TRACK_SCALE)
                th = int(self._frame_h * TRACK_SCALE)
                small = cv2.resize(frame, (tw, th))
            else:
                small = frame.copy()
            self._track_pending_gen = self._track_gen
            self._track_sent = now
            self._track_pending = self._track_exec.submit(
                _timed, self._tracker.update, small, st, "track_ms")

        # ── Control law ───────────────────────────────────────────────────
        if self._tracking:
            st.tracking_ticks += 1
            if not self._tracker.active:
                st.lost_ticks += 1
            if fresh is not None and fresh.success and fresh.bbox is not None and not frozen:
                if not self._tracker.active:
                    st.stale_drives += 1     # cannot happen now; kept as the check
                self._selected_bbox, self._box_at = fresh.bbox, fresh_at
                self._drive_on(fresh.bbox)
            elif frozen or (fresh is not None and not fresh.success) or not self._tracker.active:
                # Lost the person.  Nothing is sent from the last position; YOLO
                # looks for them near where they were.  After LOST_STOP_S the
                # mount is brought to rest; after MAX_LOST_S tracking is given up.
                # While its slider moves, neither: the head goes on with the slide.
                # And while somebody else stands before them they are waited for.
                if not self._lost_since:
                    self._lost_since = self._picture_at if frozen else now
                gone = now - self._lost_since
                quiet = (now - self._jogged_at >= QUIET_S
                         and any(r.resting_jog(now) for r in self._ramps))
                if gone >= LOST_STOP_S or quiet or self._lost_stopped:
                    self._out_of_sight = True
                    sliding = self._slide.going(now) and not frozen
                    if sliding:
                        self._lost_stopped = False
                        self._turn(self._along(now), now)
                    else:
                        if not self._lost_stopped:
                            self._lost_stopped = True
                            st.stops += 1
                        self._turn((0.0, 0.0), now)
                    if sliding or (not frozen and self._company.before(now, _head_or_top(self._last_seen))):
                        self._lost_since = now - LOST_STOP_S
                        gone = 0.0
                if gone >= MAX_LOST_S + AGAIN_S * (self._maybe is not None) and self._sent_zero:
                    self._give_up("no new picture came" if frozen else "lost from sight")
            if self._tracking and any(abs(r.turned) > far for r, far in zip(self._ramps, TOO_FAR)):
                self._part()
                self._give_up("the camera turned and turned and never reached them: "
                              "this looks like another camera's picture")

        # ── Annotate frame — selected person green bbox ───────────────────
        # Detection box overlay (blue, numbered) is drawn by VideoLabel using Qt,
        # so it stays crisp at any display scale.  The selected (CSRT) bbox is
        # drawn here with OpenCV because it updates every frame — and with it
        # the point the camera is actually aimed at, the head, rather than the
        # middle of the box.  Out of sight, they are grey: where the person is
        # waited for, and nothing that is followed.
        display = frame
        if self._tracking and self._selected_bbox is not None:
            x, y, w, h = self._selected_bbox
            colour = (165, 165, 165) if self._out_of_sight else (80, 210, 80)
            cv2.rectangle(display, (x, y), (x + w, y + h), colour, 2)
            if self._aim_px is not None:
                ax, ay = self._aim_px
                cv2.line(display, (ax - 10, ay), (ax + 10, ay), colour, 2)
                cv2.line(display, (ax, ay - 10), (ax, ay + 10), colour, 2)

        # The display slot is connected directly on this thread, so the
        # emit IS the display: scaling, overlay and paint.
        t_show = time.perf_counter()
        self.frame_ready.emit(display)
        st.show_ms.append((time.perf_counter() - t_show) * 1000.0)

    def _complain(self, what: str, exc: Exception) -> None:
        """An error where none belongs: tracking goes on without that result.  Once for each
        kind, or it would fill the log four times a second."""
        kind = (what, type(exc).__name__, str(exc))
        if kind not in self._complained and len(self._complained) < 20:
            self._complained.add(kind)
            log.warning("CV Track: a %s failed", what, exc_info=exc)

    def _log_context(self) -> None:
        """Once per feed: what the timings below were measured with."""
        self._context_logged = True
        torch = sys.modules.get("torch")
        threads = torch.get_num_threads() if torch is not None else "not loaded"
        log.info("CV TIMING context: frame %dx%d, tracker %s requested, "
                 "YOLO %s at %s px (%s), torch threads %s, %s CPU cores",
                 self._frame_w, self._frame_h, self._tracker_kind.value,
                 "available" if self._detector.available else "unavailable",
                 getattr(self._detector, "_imgsz", "?"),
                 getattr(self._detector, "model_name", "?") or "?",
                 threads, os.cpu_count())

    def _report_timing(self) -> None:
        """The CV TIMING line — see CV_TIMING_REPORT_S."""
        st   = self._stats
        secs = max(1e-6, time.monotonic() - st.t0)
        cpu  = (time.process_time() - st.cpu0) / secs * 100.0

        parts = [f"{st.ticks / secs:.1f} ticks/s (target {TRACK_RATE_HZ})"
                 + (f", {st.no_frame} with no frame yet" if st.no_frame else "")]
        tick = f"tick {_avg_max(st.tick_ms)}"
        if st.show_ms:
            tick += f", of which display {_avg_max(st.show_ms)}"
        parts.append(tick)

        grabbed = getattr(self._capture, "frames_grabbed", None)
        if grabbed is not None and self._frames_at_report is not None:
            parts.append(f"camera {(grabbed - self._frames_at_report) / secs:.1f} fps")
        self._frames_at_report = grabbed

        if self._detector.available:
            yolo = (f"YOLO {st.detect_results / secs:.1f} results/s, "
                    f"{_avg_max(st.detect_ms)} each")
            if st.detect_gaps:
                yolo += (f", a result every {sum(st.detect_gaps) / len(st.detect_gaps):.2f} s"
                         f" (longest {max(st.detect_gaps):.2f})")
            parts.append(yolo)
        else:
            parts.append("YOLO unavailable")

        if st.tracking_ticks:
            name = self._tracker.kind_name or self._tracker_kind.value
            parts.append(f"tracker {name} {(st.track_ok + st.track_fail) / secs:.1f}/s, "
                         f"{_avg_max(st.track_ms)}, {st.track_ok} ok / "
                         f"{st.track_fail} lost the person")
            parts.append(f"lost {100.0 * st.lost_ticks / st.tracking_ticks:.0f}% "
                         f"of tracking time, driving on a stale position for "
                         f"{100.0 * st.stale_drives / st.tracking_ticks:.0f}%, "
                         f"{st.reanchors} re-anchors ({st.found_near} near where "
                         f"YOLO last saw them), {st.dropped} trackers dropped as "
                         f"off the person, {st.dropped_unseen} as out of sight, "
                         f"brought to rest {st.stops} times, "
                         f"{st.gave_up} tracks given up")
            parts.append(f"head seen {st.heads}, led while hidden {st.led}; looked closer "
                         f"{len(st.closer)} times, found somebody {sum(st.closer)}; "
                         f"{st.hops} trackers jumped off them; at most "
                         f"{st.company} other people")
            preset, vmax, accel = fastest(self._pt_presets(self._mount_id))
            parts.append(f"mount jogged {st.jogs / secs:.1f}/s, turned at up to "
                         f"{st.asked[0]:.1f} deg/s, tilted at {st.asked[1]:.1f}; Speed "
                         f"{self.follow.speed:.0f} ({self.follow.why}), at the mount's speed "
                         f"{preset} ({vmax:.0f} deg/s, {accel:.0f} deg/s^2), a position "
                         f"every {self._pace.gap * 1000:.0f} ms")
            if st.aim_err:
                e = sorted(st.aim_err)
                parts.append(f"aim off target: median {e[len(e) // 2]:.0f} px, 90% within "
                             f"{e[min(len(e) - 1, int(0.9 * len(e)))]:.0f} px, crossed it "
                             f"{st.crossings} times")
            if st.drive_calls:
                parts.append(f"held still {100.0 * st.held / st.drive_calls:.0f}% "
                             f"(hold box {100.0 * self._hold:.0f}%)")
            if st.glided:
                pan, tilt = self._glides
                parts.append(f"with the slider {100.0 * st.glided / st.drive_calls:.0f}% "
                             f"(up to {st.slid:.0f} mm/s; for each mm {pan.rate:+.4f} deg "
                             f"of pan, {tilt.rate:+.4f} of tilt)")
        else:
            parts.append("not tracking")

        parts.append(f"CPU {cpu:.0f}% of one core ({os.cpu_count()} cores)")
        log.info("CV TIMING %.0f s: %s", secs, " | ".join(parts))
        st.reset()

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _drive_on(self, bbox: tuple) -> None:
        """Drive the mount at the head in bbox — a fresh position of the
        tracked person, from the tracker or from a detection — ending any
        loss."""
        self._lost_since   = 0.0
        self._lost_stopped = self._out_of_sight = False
        ax, ay = self._aim(bbox)
        self._aim_px = (int(ax), int(ay))
        self._note_aim(ax - self._frame_w / 2 - self._target_cx,
                       ay - self._frame_h / 2 - self._target_cy)
        self._drive(ax - self._frame_w / 2, ay - self._frame_h / 2)

    def _note_aim(self, ex: float, ey: float) -> None:
        """For the CV TIMING line: how far the aim point is from the target,
        and each time it crosses to the other side — on either axis, clear of
        twice the deadband so pose jitter does not count.  The line can show
        how the mount closes on a person, where neither the jogs nor the
        mount's position are logged."""
        st = self._stats
        st.aim_err.append(math.hypot(ex, ey))
        clear = 2.0 * DEADBAND_FRACTION * self._frame_w
        side = tuple(0 if abs(e) <= clear else (1 if e > 0 else -1) for e in (ex, ey))
        for was, now in zip(self._aim_side, side):
            if was and now and was != now:
                st.crossings += 1
        self._aim_side = tuple(n or w for w, n in zip(self._aim_side, side))

    def _drive(self, bbox_cx: float, bbox_cy: float) -> None:
        """Drive the mount to bring the aim point onto the target: each axis at a
        speed in proportion to how far off it is (follow_law.py), or holding still
        while the aim stays in the hold box (see HOLD_FRACTION); while the slider
        moves, along with it (glide.py).  CV's jogs only — the joystick's go their
        own way, curve and all."""
        now = self._clock()
        gap = self._pace.fresh(now)
        ex, ey = float(bbox_cx - self._target_cx), float(bbox_cy - self._target_cy)   # numpy's, from a pose
        _, vmax, accel = fastest(self._pt_presets(self._mount_id))
        going = self._slide.going(now)
        slide = self._slide_speed(now)
        st, speeds = self._stats, []
        # Each axis for itself, on every fresh position (sent below at the jog rate).
        for i, (e, size) in enumerate(((ex, self._frame_w), (ey, self._frame_h))):
            glide, ramp = self._glides[i], self._ramps[i]
            v = axis_speed(e, self._frame_w, self.follow.speed, self.follow.view, vmax, accel, gap)
            if going or glide.on:
                v = glide.speed(now, e, self._frame_w, size, v, self.follow, slide, going,
                                ramp.at(now), held=not self._moving[i])
                self._moving[i] = glide.on
            else:
                # Hold or move.  A box no bigger than the arrival margin is no box:
                # follow every movement.
                if abs(e) <= max(self._hold, ARRIVE_FRACTION) * size:
                    ramp.turned = 0.0
                if self._hold <= ARRIVE_FRACTION:
                    self._moving[i] = True
                elif not self._moving[i] and abs(e) > self._hold * size:
                    self._moving[i] = True
                elif self._moving[i] and abs(e) <= ARRIVE_FRACTION * size:
                    self._moving[i] = False
            speeds.append(max(-vmax, min(vmax, v)) if self._moving[i] else 0.0)
        st.drive_calls += 1
        if not any(self._moving):
            st.held += 1
        elif self.gliding:
            st.glided += 1
            st.slid = max(st.slid, abs(slide))
        self._turn(speeds, now)

    def _turn(self, speeds, now: float) -> None:
        """Turn the head at these speeds, pan and tilt in deg/s: right and down
        are positive.  0 brings an axis to rest."""
        preset, vmax, accel = fastest(self._pt_presets(self._mount_id))
        jogs = [jog_at(v, vmax) or ramp.resting_jog(now) for v, ramp in zip(speeds, self._ramps)]
        # At rest: one stop, then nothing — the radio carries no stream of
        # zeros while the shot is still.
        if not any(jogs) and self._sent_zero:
            return

        # At most JOG_RATE_HZ.  The schedule moves on one interval per jog, so
        # at 30 ticks/s the jogs land on alternate ticks and on consecutive
        # ones by turns — 20 a second on average.  After a pause (a loss, or
        # the first jog) it restarts from now rather than catching up.
        if now < self._jog_due:
            return
        self._jog_due += JOG_INTERVAL_S
        if self._jog_due < now:
            self._jog_due = now + JOG_INTERVAL_S
        self._jogged_at = now
        st = self._stats
        st.jogs += 1
        self._sent_zero = not any(jogs)
        for i, (v, ramp) in enumerate(zip(speeds, self._ramps)):
            ramp.ask(v, accel, now)
            st.asked[i] = max(st.asked[i], abs(v))

        # axis_mask=0x03: pan + tilt only — never interrupts a slider move.
        # Below the target is positive here, and tilting down a negative jog.
        self._mm.send_jog(self._mount_id, jogs[0], -jogs[1], 0, 0,
                          pt_preset=preset, axis_mask=0x03)

    def _along(self, now: float) -> list[float]:
        """The speeds, pan and tilt in deg/s, for somebody out of sight while the slider
        moves: the place where they were stays where it is in the picture."""
        slide = self._slide_speed(now)
        for glide, rate in zip(self._glides, self._rates):
            glide.rate = rate                      # nothing learned from what hides them
        self._moving = [True, True]
        return [g.along(now, slide, r.at(now)) for g, r in zip(self._glides, self._ramps)]

    def _slide_speed(self, now: float) -> float:
        return self._slide.speed(now, max(v for v, _ in self._sl_presets(self._mount_id)))

    def _drop_tracker(self, now: float) -> None:
        """The tracker is not on the person any more: they are looked for where YOLO last saw
        them.  On a moving slider that is where the head is kept, too — see _along."""
        self._tracker.stop()
        self._track_gen += 1
        self._selected_bbox = self._last_seen.bbox
        self._anchor_half_h = self._last_seen.bbox[3] / 2
        self._aim_px = tuple(int(v) for v in self._aim(self._selected_bbox))
        if self._slide.going(now):
            self._lost_since = now - LOST_STOP_S              # on with the slide at once

    def _hopped(self, bbox: tuple, gap: float) -> bool:
        """The tracker is further from where it was, `gap` seconds before, than a person can
        be — see HOP_WIDTHS."""
        (x, y, w, h), (px, py, pw, ph) = bbox, self._selected_bbox
        return (math.hypot(x + w / 2 - px - pw / 2, y + h / 2 - py - ph / 2)
                > (HOP_WIDTHS * self._wide + HOP_PICTURE * self._frame_w) * max(1.0, gap * TRACK_RATE_HZ))

    def _person_for(self, ref: tuple, people: list[Person] | None = None) -> Person | None:
        """The detection (of the latest, or of `people`) that is the person
        in ref — the highest IoU, and at least IOU_REANCHOR — or None."""
        best_iou, best = IOU_REANCHOR, None
        for p in (self._people if people is None else people):
            score = overlap(ref, p.bbox)
            if score > best_iou:
                best_iou, best = score, p
        return best

    def _note_found(self, was: Person, gone: float, now: float) -> None:
        """One line in the log for somebody who was out of sight, `gone` seconds."""
        dx, dy = (a - b for a, b in zip(_head_or_top(self._last_seen), _head_or_top(was)))
        log.info("CV Track: camera %d sees them again after %.1f s out of sight%s, %+.0f px across and "
                 "%+.0f px down from where they were", self._mount_id, gone,
                 " on the moving slider" if self._slide.going(now) else "", dx, dy)

    def _me(self) -> Person:
        """The followed person: where the tracker has them, or had them."""
        box = self._selected_bbox
        return Person(box, self._aim(box) if self._head_off is not None else None)

    def _surely(self, person: Person) -> bool:
        """Sure enough to be somebody the tracker is not on — see FOUND_SURE.  The plain
        model gets no closer look, and has to be believed."""
        return person.score >= FOUND_SURE or self._head_off is None

    def _near_last_seen(self, free: list[Person], people: int) -> Person | None:
        """Of the detections that are nobody else's, the one nearest where
        YOLO last saw the tracked person — head to head, or the box's top
        centre where there is no head — if within REACQUIRE_WIDTHS of that
        person's width; or the only one there is, of `people` in all, if there
        was nobody else (WALKED); else None."""
        seen = self._last_seen
        if seen is None:
            return None
        there = _head_or_top(seen)
        wide  = max(self._wide, seen.bbox[2])
        best, best_d = None, REACQUIRE_WIDTHS * wide
        if people == 1 and not self._company.others:
            best_d += WALKED * (self._clock() - self._confirmed_at) * wide
        for p in free:
            d = math.dist(_head_or_top(p), there)
            if self._surely(p) and d <= best_d:
                best, best_d = p, d
        return best

    def _look(self, frame: np.ndarray, mine: tuple | None, st: _CvStats) -> list[Person]:
        """On YOLO's own thread: everybody in the picture.  mine: the followed person, how wide
        they are, and whether the tracker is on them.  Not found there, or not surely, they
        are looked for again, closer — see CLOSER_WIDTHS."""
        people = self._detect_fn(frame)
        if mine is None:
            return people
        me, wide, held = mine
        known = self._person_for(me.bbox, people)
        if known is not None and (held or known.score >= FOUND_SURE):
            return people
        # At somebody who may be them, if there is one, or at where they were.
        at = min((p for p in people if p.score < FOUND_SURE and apart(p, me) <= REACQUIRE_WIDTHS * wide),
                 key=lambda p: apart(p, me), default=me)
        fh, fw = frame.shape[:2]
        cw = int(min(max(CLOSER_WIDTHS * wide, fw / 4), 0.8 * fw))
        ch = cw * fh // fw
        (hx, hy) = _head_or_top(at)
        left = int(max(0, min(fw - cw, hx - cw / 2)))
        top  = int(max(0, min(fh - ch, hy - ch / 3)))
        closer = [p.moved(left, top) for p in self._detect_fn(frame[top:top + ch, left:left + cw].copy())
                  if p.head is not None and p.score >= FOUND_SURE]
        closer = [p for p in closer if math.dist(p.head, (hx, hy)) <= CLOSER_REACH * wide]
        st.closer.append(bool(closer))
        people = list(people)
        for p in closer:
            # Of somebody found before, it knows better where the head is, and not how tall
            # they are.
            same = next((i for i, q in enumerate(people) if (inside(p.bbox, q.bbox) > 0.5 if q.head is None
                                                             else apart(p, q) <= 0.3 * wide)), None)
            if same is None:
                people.append(p)
            else:
                people[same] = replace(p, bbox=people[same].bbox)
        return people

    def _catch_up(self) -> list[Person]:
        """The latest detections, moved on by how far the tracked person has
        moved since the detection's frame.

        YOLO runs on a frame that is 50-250 ms old by the time its answer is
        used, and the tracker is re-anchored on the CURRENT frame.  Moving —
        the camera following them, if nothing else — the person is no longer
        where the detection says: in the operator's recording, 35 px, and the
        tracker, started on the wrong spot, stayed on it until the next
        detection.  The tracker saw the frames in between, so its own motion
        since the detection started is the correction.  Nothing to go on when
        it was not tracking then, or is not now: the detections as they are."""
        ref, cur = self._detect_ref_box, self._selected_bbox
        if ref is None or cur is None or not self._tracker.active:
            return self._people
        dx = (cur[0] + cur[2] / 2) - (ref[0] + ref[2] / 2)
        dy = (cur[1] + cur[3] / 2) - (ref[1] + ref[3] / 2)
        if not dx and not dy:
            return self._people
        return [p.moved(dx, dy) for p in self._people]

    def _take_head(self, person: Person | None, carried: tuple | None = None) -> None:
        """Measure where the head sits in the box of a detection.  carried: where the head
        is by the tracker's account, for a detection that does not see the face.  The plain
        model never sees a head, and the aim stays down the box."""
        if person is None or (person.head is None and self._head_off is None):
            return
        x, y, w, h = person.bbox
        now  = self._clock()
        face = person.head is not None and person.head_from != "shoulders"
        if face and carried is not None and self._tall and person.sure < SURE_FACE:
            face = math.dist(person.head, carried) <= FACE_OFF * self._tall
        if face:
            head = person.head
            self._to_head.update({k: (head[0] - px, head[1] - py) for k, (px, py) in person.body.items()})
            self._tall = h
            self._stats.heads += 1
        else:
            head = self._hidden_head(person, carried, now - self._head_at)
            self._stats.led += 1
        self._head_at  = now
        self._head_off = (head[0] - (x + w / 2), head[1] - y)

    def _hidden_head(self, person: Person, carried: tuple | None, gap: float) -> tuple[float, float]:
        """Where the head of somebody is whose face is not seen — see HIDDEN_OFF.  gap:
        seconds since it was last measured or led."""
        part = next((k for k in ("hips", "shoulders") if k in person.body and k in self._to_head), None)
        if part:
            at = [p + d for p, d in zip(person.body[part], self._to_head[part])]
        elif person.head is not None:
            at = person.head                 # nothing better is known
        else:
            x, _, w, _ = person.bbox         # above what shows of them, somewhere
            return (min(x + w, max(x, carried[0])), carried[1])
        if carried is None:
            return at
        head = []
        for to, was, off, lean in zip(at, carried, HIDDEN_OFF, HIDDEN_LEAN_S):
            left = (was - to) * max(0.0, 1.0 - gap / lean)
            most = off * self._tall
            head.append(to + max(-most, min(most, left)))
        return tuple(head)

    def _aim(self, bbox: tuple) -> tuple[float, float]:
        """Where to aim, in frame pixels: the head, carried with the box — or,
        with no head measured, HEAD_TRACK_FRACTION down the box.

        bbox is the tracker's box.  Its centre moves with the person; its top
        is rebuilt from that centre and the height of the box it was started
        on (see _anchor_half_h), because the tracker resizes its own."""
        x, y, w, h = bbox
        half = self._anchor_half_h if self._anchor_half_h is not None else h / 2
        cx, top = x + w / 2, y + h / 2 - half
        if self._head_off is not None:
            dx, dy = self._head_off
            return (cx + dx, top + dy)
        return (cx, top + 2 * half * HEAD_TRACK_FRACTION)

    def _reinit_tracker(self, person: Person, frame: np.ndarray) -> None:
        """Re-anchor the tracker on a fresh detection of the tracked person,
        and take where their head is from it."""
        x, y, w, h = person.bbox
        if TRACK_SCALE < 1.0:
            tw = int(self._frame_w * TRACK_SCALE)
            th = int(self._frame_h * TRACK_SCALE)
            small  = cv2.resize(frame, (tw, th))
            scaled = (int(x * TRACK_SCALE), int(y * TRACK_SCALE),
                      max(1, int(w * TRACK_SCALE)), max(1, int(h * TRACK_SCALE)))
        else:
            small, scaled = frame, person.bbox
        self._tracker.init(small, scaled, self._tracker_kind)
        self._track_gen += 1
        carried = self._aim(self._selected_bbox) if self._selected_bbox is not None else None
        self._selected_bbox, self._box_at = person.bbox, self._clock()
        self._anchor_half_h = h / 2
        self._take_head(person, carried)
        self._last_seen   = (person if self._head_off is None else
                             Person(person.bbox, self._aim(person.bbox), person.head_from))
        self._unconfirmed = 0
        self._confirmed_at = self._clock()
        self._wide = max(w, h / 3, 0.99 * self._wide)
        if w > 0.8 * self._wide:         # half hidden, what shows of them moves by itself
            self._rates = tuple(g.rate for g in self._glides)
        self._stats.reanchors += 1
        log.debug(f"tracker re-anchored to YOLO detection {person.bbox}")
