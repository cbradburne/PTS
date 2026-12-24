"""FindLimitsDialog — drive one axis to its end stops to measure its travel.

One dialog per axis: the caller says which, so there is no axis picker and the
heading names the axis outright ("Find Slider Limits").  The choice now lives
on the camera's Config tab as separate Slider and Zoom buttons, matching the
web app's extended config.

Button behaviour is deliberately symmetrical, so whichever button is nearer
the pointer does the sane thing:

    idle      ->  [ Start ]   [ Close ]
    running   ->  [ Cancel ]  [ Cancel ]     both stop the axis; the right one
                                             also closes the dialog
    finished  ->  [ Start ]   [ Close ]      Start re-runs, so a bad result can
                                             be retried without reopening

The measured travel stays on screen after a run — it is the useful output, and
re-running replaces it rather than blanking it first.

What the find came to, and what to change if it failed, is worded in
comms/limit_find.py, which comms.log and the main window go by too.
"""
from __future__ import annotations

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame,
)
from PyQt6.QtCore import QTimer, pyqtSlot
from PyQt6.QtGui import QFont

from comms import limit_find
from comms.mount_manager import MountManager
from comms.protocol import (
    Axis, LIMIT_LEG_NOT_RUN, LIMIT_LEG_STALL, LIMIT_LEG_CAP,
    LIMIT_FIND_OK, LIMIT_FIND_STOPPED,
)
from ui.ui_scale import px, qss
from ui.widgets.slider_travel_anim import SliderTravelAnim
from ui.widgets.zoom_travel_anim import ZoomTravelAnim

# The firmware has its own timeout; this only stops the UI sitting on
# "searching" forever if nothing comes back.  10.5 min covers both ends of a
# 3-metre slider at the slowest find speed.  A mount that reports every run at an
# end has that long for each.
_TIMEOUT_MS = 630_000

_AXIS_NAME = {Axis.SLIDER: "Slider", Axis.ZOOM: "Zoom"}

# Wide enough that what a leg measured reads as one line.
_WIDTH = 600


def _bold(size: int) -> QFont:
    """In pixels like the rest: a point is a third bigger on Windows than on a Mac."""
    f = QFont("Arial")
    f.setPixelSize(px(size))
    f.setBold(True)
    return f


def _h_rule() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.Shape.HLine)
    f.setStyleSheet("color: #37474F;")
    return f


class FindLimitsDialog(QDialog):

    def __init__(self, mount_id: int, mount_manager: MountManager,
                 axis: Axis, stall_threshold: int = 80, parent=None,
                 find_speed: int | None = None):
        """`find_speed` in the Config tab's unit; None leaves the mount its own."""
        super().__init__(parent)
        self._mount_id   = mount_id
        self._mm         = mount_manager
        self._axis       = axis
        self._threshold  = max(1, stall_threshold)
        self._find_speed = find_speed
        self._running    = False
        self._cancelled  = False      # stopped from here, and the mount has not answered yet
        self._not_stopped = False     # stopped from here, but there was no hub to tell
        self._homing     = False      # the mount is at a homing of this axis, and the find waits

        name = _AXIS_NAME.get(axis, "Axis")
        self.setWindowTitle(f"Find {name} Limits — Camera {mount_id}")
        self.setMinimumWidth(px(_WIDTH))
        self._build(name)

        self._mm.limits_found.connect(self._on_limits_found)
        self._mm.find_run_received.connect(self._on_find_run)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(_TIMEOUT_MS)
        self._timeout.timeout.connect(self._on_timeout)

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------

    def _build(self, name: str) -> None:
        vl = QVBoxLayout(self)
        vl.setSpacing(px(12))
        vl.setContentsMargins(px(16), px(16), px(16), px(16))

        self._heading = QLabel(f"Finding {name} Limits")
        self._heading.setFont(_bold(18))
        vl.addWidget(self._heading)
        vl.addWidget(_h_rule())

        warn = QLabel(
            f"The {name.lower()} will drive to each end stop until it stalls, more than "
            "once.  Make sure it is clear to move along its whole travel before starting."
        )
        warn.setWordWrap(True)
        warn.setStyleSheet(qss("color:#FFB74D; font-size:14px;"))
        vl.addWidget(warn)

        self._anim = (ZoomTravelAnim() if self._axis == Axis.ZOOM
                      else SliderTravelAnim())
        vl.addWidget(self._anim)

        self._status = QLabel("Ready.")
        self._status.setWordWrap(True)
        self._status.setStyleSheet(qss("font-size:14px; color:#B0BEC5;"))
        vl.addWidget(self._status)

        # Measured travel — kept on screen after a run; this is the output.
        self._result = QLabel("")
        self._result.setWordWrap(True)
        self._result.setFont(_bold(15))
        self._result.setStyleSheet("color:#4CAF50;")
        vl.addWidget(self._result)

        # What the mount measured on each leg, so a StallGuard threshold can be
        # tuned from here: it used to need a USB cable to the Teensy inside the
        # mount.  Empty for firmware that does not send the readings.
        self._readings = QLabel("")
        self._readings.setWordWrap(True)
        self._readings.setStyleSheet(qss("font-size:14px; color:#B0BEC5;"))
        self._readings.setToolTip(
            "SG is the driver's load reading. It falls as the load rises, and\n"
            "the driver calls a stall when it drops to the trip point.\n\n"
            "Lowest: the lowest reading while moving, leaving out the\n"
            "approach to the end.\n"
            "Last: the final reading. On a run that pushed into its end\n"
            "without stopping, that is the reading at the end.")
        # Room for the usual result from the outset, a line an end and three of
        # advice, so that nothing moves when it arrives.  _fit() sees to the rest.
        self._readings.ensurePolished()        # its stylesheet's font size
        self._readings.setMinimumHeight(5 * self._readings.fontMetrics().lineSpacing())
        vl.addWidget(self._readings)

        vl.addStretch(1)
        vl.addWidget(_h_rule())

        row = QHBoxLayout()
        self._action_btn = QPushButton("Start")
        self._action_btn.setFixedHeight(px(44))
        self._action_btn.setStyleSheet(qss(
            "background:#1565C0; color:white; border:none; border-radius:6px;"
            "font-size:14px; font-weight:bold;"))
        self._action_btn.clicked.connect(self._on_action)

        self._close_btn = QPushButton("Close")
        self._close_btn.setFixedHeight(px(44))
        self._close_btn.setStyleSheet(qss("font-size:14px;"))
        # Wide enough for "Stop & Close" from the outset, so the row doesn't
        # jump when the caption changes mid-run.
        self._close_btn.setMinimumWidth(px(130))
        self._close_btn.clicked.connect(self._on_close)

        row.addWidget(self._action_btn)
        row.addWidget(self._close_btn)
        vl.addLayout(row)

        self._apply_state()

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def _apply_state(self) -> None:
        """The single place that sets both captions, so they cannot disagree
        about whether a run is in progress.

        Both said "Cancel" while running, which put two identical buttons side
        by side with no way to tell which was which.  They do differ — one
        stops and stays so the run can be retried, the other stops and leaves
        — so the captions say so.
        """
        if self._running:
            self._action_btn.setText("Stop")
            # && escapes the mnemonic
            self._close_btn.setText("Close" if self._not_stopped else "Stop && Close")
        else:
            self._action_btn.setText("Start")
            self._close_btn.setText("Close")
        self._fit()

    def _fit(self) -> None:
        """As tall as the text needs.  Every change of text ends in
        _apply_state(), and so here.

        The result arrives while the popup is up, and Qt does not resize an open
        window for a word-wrapped label that has grown: it squeezes the labels.
        The readings lost their last lines that way, and after a find with no
        end the advice did too (seen 2026-12-22).

        A minimum, and for the narrowest the popup can be: so it holds when it
        is resized by hand, and the popup does not shrink again between runs.
        """
        self.layout().invalidate()
        need = self.layout().totalHeightForWidth(self.minimumWidth())
        self.setMinimumHeight(max(self.minimumHeight(), need))

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _on_action(self) -> None:
        if self._running:
            self._stop("Cancelled.")
        else:
            self._start()

    def _on_close(self) -> None:
        # While running this reads "Stop & Close": stop the axis first, then close.
        # Leaving a mount driving into a stop with nothing watching is the one
        # outcome worth going out of the way to prevent.
        again = self._not_stopped
        if self._running and not self._stop("Cancelled.") and not again:
            return                    # it says so, and this button now reads "Close"
        self._timeout.stop()
        self._anim.park()
        self.accept()

    def _start(self) -> None:
        self._not_stopped = False
        if self._mm.send_find_limits(self._mount_id, self._axis, self._threshold,
                                     self._find_speed) is False:
            self._say_no_hub("Not started")
            return
        self._running   = True
        self._cancelled = False
        self._homing    = False
        self._status.setText(
            f"Searching for {_AXIS_NAME.get(self._axis, 'axis').lower()} limits…")
        self._status.setStyleSheet(qss("font-size:14px; color:#B0BEC5;"))
        self._result.setText("")
        self._readings.setText("")
        self._anim.start(forward=True)
        self._apply_state()
        self._timeout.start()

    def _say_no_hub(self, what: str) -> None:
        self._status.setText(f"{what}: no connection to the hub.")
        self._status.setStyleSheet(qss("font-size:14px; color:#EF5350;"))
        self._apply_state()

    def _stop(self, message: str) -> bool:
        """False if there was no hub to tell: the find goes on, and is still watched."""
        if self._running:
            self._not_stopped = self._mm.send_e_stop(self._mount_id) is False
            if self._not_stopped:
                self._say_no_hub("NOT STOPPED")
                return False
            self._cancelled = True
        self._timeout.stop()
        self._running = False
        self._anim.park(at_far_end=False)
        self._status.setText(message)
        self._status.setStyleSheet(qss("font-size:14px; color:#EF5350;"))
        self._apply_state()
        return True

    # ------------------------------------------------------------------
    # Mount responses
    # ------------------------------------------------------------------

    @pyqtSlot(int, object)
    def _on_find_run(self, mount_id: int, run) -> None:
        """One run at an end is over: say what comes next.  A find takes minutes on
        a long rail, touching each end more than once, and looks stuck otherwise."""
        if mount_id != self._mount_id or run.axis != self._axis:
            return
        self._homing = run.homing
        if not self._running or run.homing:
            return
        self._timeout.start()                  # it lives
        self._not_stopped = False              # and can be told to stop
        self._status.setText(limit_find.progress(run))
        # At that end now, and about to leave it, if only to touch it again.
        self._anim.start(forward=not run.far)
        self._apply_state()

    @pyqtSlot(int, int, int, int)
    def _on_limits_found(self, mount_id: int, axis: int,
                         min_steps: int, max_steps: int) -> None:
        if mount_id != self._mount_id or Axis(axis) != self._axis:
            return
        gone = min_steps == 0 and max_steps == 0
        rep  = self._report()
        why  = limit_find.result_of(rep, gone)
        if self._homing and self._running and gone and why != LIMIT_FIND_STOPPED:
            return                             # a homing's bad news: the find comes next
        if not self._running and not self._cancelled:
            return
        what = "Cancelled" if self._cancelled else "Stopped"     # or by somebody else's E-STOP

        self._timeout.stop()
        self._running = self._cancelled = False
        if why == LIMIT_FIND_STOPPED:
            self._anim.park()
            self._say_stopped(what, gone)
            return
        if gone:
            # No limits, and the mount has cleared the axis's: 0/0 is what every
            # client already reads as that, and a found range never has its home
            # end at 0.  It used to read "Done. Travel: 0 steps".
            self._anim.park(at_far_end=False)
            status, result = limit_find.no_limits(self._axis, self._threshold, rep)
            self._status.setText(status)
            self._status.setStyleSheet(qss("font-size:14px; color:#EF5350;"))
            self._result.setStyleSheet("color:#FFB74D;")
            self._result.setText(result)
            self._readings.setText(self._describe_readings())
            self._apply_state()
            return
        # It ends at the home end, and used to end at the far one.
        self._anim.park(at_far_end=rep is None or rep.result is None)
        self._status.setText("Done.")
        self._status.setStyleSheet(qss("font-size:14px; color:#B0BEC5;"))
        self._result.setStyleSheet("color:#4CAF50;")
        self._result.setText(self._describe(min_steps, max_steps))
        self._readings.setText(self._describe_readings())
        self._apply_state()

    def _say_stopped(self, what: str, gone: bool) -> None:
        """Stopped part-way: are the limits from before still good?"""
        self._status.setStyleSheet(qss("font-size:14px; color:#EF5350;"))
        if gone:
            self._status.setText(f"{what} — no limits.")
            self._result.setStyleSheet("color:#FFB74D;")
            self._result.setText(limit_find.no_limits(self._axis, self._threshold, self._report())[1])
        else:
            self._status.setText(f"{what}. The limits are as they were.")
        self._apply_state()

    def _report(self):
        """What the mount measured in this find, or None from firmware that does
        not say.

        Read from the mount's state, where MountManager puts it before it
        signals — the same route the end margin takes below.
        """
        try:
            return getattr(self._mm.state(self._mount_id), "last_limit_find", None)
        except Exception:
            return None

    def _describe_readings(self) -> str:
        """The StallGuard readings the mount sent with this result, one line an
        end and then what to do with them.  Empty when the firmware sends none."""
        rep = self._report()
        if rep is None:
            return ""
        if rep.result is not None:
            return self._describe_ends(rep)
        lines, hint = [], ""
        for name, leg in zip(("Home end", "Far end"), rep.legs):
            if leg.outcome == LIMIT_LEG_NOT_RUN:
                continue
            dist = self._distance(leg.travelled, rep.usteps_per_turn)
            if leg.outcome == LIMIT_LEG_STALL:
                low = ("too soon for a reading" if leg.sg_lowest is None
                       else f"lowest SG while moving {leg.sg_lowest}")
                lines.append(f"{name}: stalled after {dist} — {low}, "
                             f"trips at {leg.trip}.")
                continue
            why = "its travel limit" if leg.outcome == LIMIT_LEG_CAP else "timed out"
            low  = "-" if leg.sg_lowest is None else leg.sg_lowest
            last = "-" if leg.sg_last is None else leg.sg_last
            lines.append(f"{name}: no stall in {dist} ({why}) — lowest SG {low}, "
                         f"last {last}, trips at {leg.trip}.")
            if leg.sg_last is not None and not hint:
                hint = (f"If it was pushing against its end, SG read about "
                        f"{leg.sg_last} there: raise the threshold until the trip "
                        f"point is above that.")
        if not hint:
            hint = ("If an end stopped short, lower it: the trip point has to "
                    "stay below the lowest reading while moving.")
        lines.append(f"Threshold {rep.threshold}. {hint}")
        return "\n".join(lines)

    def _describe_ends(self, rep) -> str:
        """The same from firmware that touches every end more than once: what the
        driver read, how late it was, and what that took off the travel."""
        lines = []
        for name, leg in zip(("Home end", "Far end"), rep.legs):
            if leg.outcome == LIMIT_LEG_NOT_RUN:
                continue
            low  = "-" if leg.sg_lowest is None else leg.sg_lowest
            last = "-" if leg.sg_last is None else leg.sg_last
            lines.append(f"{name}: lowest SG while moving {low}, last {last}, trips at {leg.trip}.")
        if rep.result != LIMIT_FIND_OK:
            return "\n".join(lines)
        dist = lambda steps: self._distance(steps, rep.usteps_per_turn, fine=True)
        if rep.taken_off:
            why = (f"an end was noticed up to {dist(rep.latest)} late" if rep.latest >= rep.taken_off
                   else f"the travel came out up to {dist(rep.spread)} different")
            lines.append(f"Threshold {rep.threshold}: {why}, so {dist(rep.taken_off)} was taken off "
                         f"the far end to be safe. To get it back, "
                         f"{limit_find.notice_sooner(self._axis, rep)}.")
        elif rep.strays:
            lines.append(f"Threshold {rep.threshold}: every end was noticed in time. It also stalled "
                         "where there is no end: if that goes on, lower the threshold.")
        else:
            lines.append(f"Threshold {rep.threshold}: every end was noticed in time.")
        return "\n".join(lines)

    def _distance(self, steps: int, per_turn: int, fine: bool = False) -> str:
        """How far a leg went: millimetres on the rail, motor turns on the zoom
        — the unit someone watching the axis can check."""
        if self._axis == Axis.SLIDER:
            from ui.widgets.nudge_overlay import NudgeOverlay
            return f"{steps / NudgeOverlay.SLIDER_STEPS_PER_MM:.{1 if fine else 0}f} mm"
        return f"{steps / (per_turn or 1):.2f} turns"

    def _describe(self, min_steps: int, max_steps: int) -> str:
        """The result line, in the units the axis is actually measured in.

        Millimetres for the rail: a step count is a number nobody can check
        against the rail in front of them, and this line is the one an operator
        reads after a limit find. Zoom stays in steps — it is a lens ring, not a
        distance.

        SLIDER_STEPS_PER_MM comes from the Move panel rather than a conversion
        of its own, so what this reports and what the nudge buttons send cannot
        drift apart.
        """
        travel = max_steps - min_steps
        if self._axis != Axis.SLIDER:
            return f"Travel: {travel} steps    (min {min_steps}, max {max_steps})"
        from ui.widgets.nudge_overlay import NudgeOverlay
        spmm = NudgeOverlay.SLIDER_STEPS_PER_MM
        line = (f"Travel: {travel / spmm:.0f} mm    "
                f"(min {min_steps / spmm:.0f} mm, max {max_steps / spmm:.0f} mm)")
        # And say which end margin produced them.
        #
        # The margin is a setting that only takes effect when a limit find runs,
        # so changing it and not re-running one leaves the old limits in place —
        # which looks exactly like the setting being ignored. The number was
        # already implicit in "min", but only to someone who knew to read it
        # that way. Reported from the MOUNT's own config report, so it is what
        # the find actually used rather than what the dialog last sent.
        margin = self._reported_margin_mm()
        if margin:
            line += f"    [end margin {margin} mm]"
        return line

    def _reported_margin_mm(self) -> int:
        try:
            cr = self._mm.state(self._mount_id).last_config_report
            return int(getattr(cr, "slider_end_margin_mm", 0) or 0)
        except Exception:
            # A mount on older firmware reports no margin, and a stub in a test
            # has no state at all. Neither is worth a traceback in a slot.
            return 0

    def _on_timeout(self) -> None:
        self._running = False
        self._anim.park(at_far_end=False)
        self._status.setText("Timed out — no response from the mount.")
        self._status.setStyleSheet(qss("font-size:14px; color:#EF5350;"))
        self._apply_state()

    # ------------------------------------------------------------------

    def closeEvent(self, event):
        # Covers the window's own close button, which bypasses _on_close().
        if self._running:
            self._stop("Cancelled.")
        self._anim.park()
        super().closeEvent(event)
