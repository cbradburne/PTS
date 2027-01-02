"""
CVWindow — live camera feed with automatic person detection and tracking.

Operator workflow (YOLO available)
-----------------------------------
  1. Select capture device and click "Start Feed".
  2. People are detected automatically — numbered blue boxes appear.
  3. Click any box to start tracking that person (green box).
  4. Click a different box to switch subjects smoothly.
  5. Toggle "Set Target" to reposition the ⊕ target point in the frame.
  6. Click "Stop Tracking" or close to revert to joystick.

Fallback workflow (ultralytics not installed)
----------------------------------------------
  Steps 1–2: same.
  3. Drag a box around the subject manually.
  4. Click "Start Tracking".
  CV Track offers to install it (cv/libraries.py).
"""
from __future__ import annotations

import logging
import threading
import time
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QSlider, QSizePolicy, QFrame
)
from PyQt6.QtCore import Qt, pyqtSignal, pyqtSlot, QPoint, QPointF, QRectF, QTimer
from PyQt6.QtGui import (
    QImage, QPixmap, QPainter, QPen, QColor, QBrush,
    QMouseEvent, QFont
)

import numpy as np
import cv2

from cv import libraries
from cv.capture import CaptureSource
from cv.follow_law import FollowSpeed, SPEED_BY_HAND, SPEED_MAX, SPEED_MIN
from cv.tracker import TrackerKind, PersonDetector, can_follow
from cv.tracking_loop import TrackingLoop, HOLD_FRACTION
from comms.mount_manager import MountManager
from comms.protocol import MOUNT_BROADCAST
from config.mount_config import AppConfig, save_config
from ui.ask import tell

log = logging.getLogger(__name__)

NOBODY_FOLLOWED = ("Nobody can be followed on this computer: the library opencv-contrib-python "
                   "is missing.  Start the app again, and CV Track offers to install it.")


# ---------------------------------------------------------------------------
# VideoLabel
# ---------------------------------------------------------------------------

class VideoLabel(QLabel):
    """
    QLabel that displays video frames with two operating modes:

    Detection mode (YOLO available):
      • Shows numbered blue boxes for every detected person.
      • Click a box to emit person_clicked(bbox).
      • Shows an orange ⊕ target crosshair.
      • In "Set Target" mode, click anywhere to reposition the crosshair
        and emit target_moved(cx, cy).

    Manual mode (YOLO unavailable):
      • Drag to draw a selection box.
      • Emits bbox_selected(bbox) on mouse release.
    """

    person_clicked = pyqtSignal(tuple)         # (x, y, w, h) in frame coords
    target_moved   = pyqtSignal(float, float)  # (cx, cy) offset from centre
    bbox_selected  = pyqtSignal(tuple)         # manual-mode draw result

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(640, 360)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setStyleSheet("background: #0A0A0A;")

        # Mode
        self._detection_mode   = False
        self._move_target_mode = False

        # Detection overlay state
        self._detections: list[tuple] = []    # (x, y, w, h) per person

        # Frame dimensions
        self._frame_w = 1280
        self._frame_h = 720

        # Target crosshair — offset from frame centre in frame pixels.  Until
        # the operator moves it, the loop's own default (TrackingLoop
        # .select_person): centred across, a third of the way down, kept up to
        # date with the frame's size.  It was left at the middle while the
        # loop aimed at the upper third, a sixth of the height apart.
        self._target_cx: float = 0.0
        self._target_cy: float = -self._frame_h / 6.0
        self._target_user_set = False
        # The hold box around it — a fraction of the frame's width and height
        # either side (TrackingLoop.set_hold); 0 draws none.  Nor is it drawn
        # while there is none: the slider moves, and the head goes along.
        self._hold: float = 0.0
        self._gliding = False

        # Manual-mode draw state
        self._drawing     = False
        self._start_pt    = QPoint()
        self._end_pt      = QPoint()
        self._bbox_ready: tuple | None = None

        # "Something is happening" spinner — see set_busy().
        self._busy_text: str | None = None
        self._busy_angle = 0
        self._busy_timer = QTimer(self)
        self._busy_timer.setInterval(16)          # ~60 fps
        self._busy_timer.timeout.connect(self._busy_step)

    # ------------------------------------------------------------------
    # Public setters
    # ------------------------------------------------------------------

    def set_detection_mode(self, enabled: bool) -> None:
        """Switch between detection mode (YOLO) and manual-draw mode."""
        self._detection_mode   = enabled
        self._move_target_mode = False
        self._bbox_ready       = None
        self._detections       = []
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_detections(self, detections: list[tuple]) -> None:
        """Update the detection overlay list (called from detections_updated signal)."""
        self._detections = detections

    def set_target(self, cx: float, cy: float) -> None:
        """Set the target crosshair position (offset from frame centre, frame px)."""
        self._target_cx = cx
        self._target_cy = cy
        self._target_user_set = True

    def user_target(self) -> tuple[float, float] | None:
        """The target the operator set, or None while it is the default."""
        return (self._target_cx, self._target_cy) if self._target_user_set else None

    def set_hold(self, fraction: float) -> None:
        """Draw the hold box around the target: while the subject stays in
        it the mount holds still; once they leave it, it brings them back."""
        self._hold = max(0.0, float(fraction))

    def set_gliding(self, gliding: bool) -> None:
        """TrackingLoop.gliding: the hold box does not count at the moment."""
        self._gliding = gliding

    def set_move_target_mode(self, enabled: bool) -> None:
        """Toggle the 'click to reposition target' mode."""
        self._move_target_mode = enabled
        self.setCursor(Qt.CursorShape.CrossCursor if enabled
                       else Qt.CursorShape.ArrowCursor)

    # Manual-mode compat
    @property
    def selected_bbox(self) -> tuple | None:
        return self._bbox_ready

    def clear_bbox(self) -> None:
        self._bbox_ready = None
        self._drawing    = False

    # ------------------------------------------------------------------
    # Busy spinner
    # ------------------------------------------------------------------

    def set_busy(self, text: str | None) -> None:
        """Spin in the middle of the video area over a line of text; None stops.

        For the wait between Start Feed and the first picture — seconds on the
        M710q, while the capture device opens and person detection loads.  It
        can only turn because that work is done on another thread: anything
        slow on this one would freeze the spinner along with everything else.
        """
        self._busy_text = text
        if text:
            if not self._busy_timer.isActive():
                self._busy_timer.start()
        else:
            self._busy_timer.stop()
        self.update()

    @property
    def busy(self) -> bool:
        return self._busy_text is not None

    def _busy_step(self) -> None:
        self._busy_angle = (self._busy_angle + 6) % 360     # one turn a second
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)                           # the picture, if any
        if not self._busy_text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        r = 26.0
        track = QPen(QColor(255, 255, 255, 40), 6)
        p.setPen(track)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, r, r)
        arc = QPen(QColor("#4FC3F7"), 6)                    # the detection-box blue
        arc.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(arc)
        # Qt counts sixteenths of a degree, anticlockwise: negative turns it
        # clockwise, the way a loading wheel is expected to go.
        p.drawArc(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r),
                  -self._busy_angle * 16, 100 * 16)
        font = QFont()
        font.setPixelSize(14)
        p.setFont(font)
        p.setPen(QColor("#90A4AE"))
        p.drawText(QRectF(0, c.y() + r + 16, self.width(), 24),
                   int(Qt.AlignmentFlag.AlignHCenter), self._busy_text)
        p.end()

    # ------------------------------------------------------------------
    # Frame display
    # ------------------------------------------------------------------

    def set_frame(self, frame: np.ndarray) -> None:
        self._frame_h, self._frame_w = frame.shape[:2]
        if not self._target_user_set:               # the loop's default, as above
            self._target_cx, self._target_cy = 0.0, -self._frame_h / 6.0
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        img = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
        scaled = img.scaled(self.size(),
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        pix = QPixmap.fromImage(scaled)
        disp_w, disp_h = scaled.width(), scaled.height()

        if self._detection_mode:
            pix = self._draw_detection_overlay(pix, disp_w, disp_h)
        elif self._drawing or self._bbox_ready:
            pix = self._draw_manual_bbox(pix, disp_w, disp_h)

        self.setPixmap(pix)

    # ------------------------------------------------------------------
    # Detection-mode overlay
    # ------------------------------------------------------------------

    def _draw_detection_overlay(self, pix: QPixmap,
                                 disp_w: int, disp_h: int) -> QPixmap:
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Painted onto the picture itself, whose corner is the origin — the
        # label centres it, and clicks take that margin off (_screen_to_frame).
        # Adding the margin here too drew every box, the target and the hold
        # box shifted by it: 2026-10-01 on the remote desktop's wide window,
        # 56 px right of the people they were drawn round, the crosshair as
        # far right of where the mount was aiming.
        off_x = off_y = 0
        sx = disp_w / self._frame_w
        sy = disp_h / self._frame_h

        # ── Detection boxes (blue, numbered) ─────────────────────────
        font = QFont()
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)

        for i, (x, y, w, h) in enumerate(self._detections):
            dx = int(x * sx) + off_x
            dy = int(y * sy) + off_y
            dw = int(w * sx)
            dh = int(h * sy)

            # Box
            painter.setPen(QPen(QColor("#4FC3F7"), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(dx, dy, dw, dh)

            # Number badge
            label = str(i + 1)
            badge_w, badge_h = 20, 18
            painter.setBrush(QBrush(QColor("#4FC3F7")))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRect(dx, dy - badge_h, badge_w, badge_h)
            painter.setPen(QPen(QColor("#000000")))
            painter.drawText(dx + 2, dy - 2, label)

        # ── Target ⊕ crosshair (orange) ───────────────────────────────
        # Convert frame-centre-relative to display coordinates.
        tx = int((self._frame_w / 2 + self._target_cx) * sx) + off_x
        ty = int((self._frame_h / 2 + self._target_cy) * sy) + off_y

        pen = QPen(QColor("#FF9800"), 2)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        r = 12
        painter.drawEllipse(tx - r, ty - r, 2 * r, 2 * r)
        painter.drawLine(tx - r - 6, ty, tx + r + 6, ty)
        painter.drawLine(tx, ty - r - 6, tx, ty + r + 6)

        # Label
        painter.setPen(QPen(QColor("#FF9800")))
        font2 = QFont()
        font2.setPixelSize(10)
        painter.setFont(font2)
        painter.drawText(tx + r + 4, ty + 4, "target")

        # The hold box: inside it the mount holds still (dashed, the target's
        # orange, so it reads as the target's own).
        if self._hold > 0 and not self._gliding:
            hw = int(self._hold * self._frame_w * sx)
            hh = int(self._hold * self._frame_h * sy)
            painter.setPen(QPen(QColor("#FF9800"), 1, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(tx - hw, ty - hh, 2 * hw, 2 * hh)

        painter.end()
        return pix

    # ------------------------------------------------------------------
    # Manual-mode box drawing
    # ------------------------------------------------------------------

    def _draw_manual_bbox(self, pix: QPixmap,
                           disp_w: int, disp_h: int) -> QPixmap:
        painter = QPainter(pix)
        pen = QPen(QColor("#4FC3F7"), 2, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        off_x = (self.width()  - disp_w) // 2
        off_y = (self.height() - disp_h) // 2
        sx = self._start_pt.x() - off_x
        sy = self._start_pt.y() - off_y
        ex = self._end_pt.x()   - off_x
        ey = self._end_pt.y()   - off_y
        painter.drawRect(min(sx, ex), min(sy, ey), abs(ex - sx), abs(ey - sy))
        painter.end()
        return pix

    # ------------------------------------------------------------------
    # Mouse events
    # ------------------------------------------------------------------

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pt = event.position().toPoint()

        if self._detection_mode:
            if self._move_target_mode:
                # Reposition the target crosshair
                fx, fy = self._screen_to_frame(pt.x(), pt.y())
                cx = fx - self._frame_w / 2
                cy = fy - self._frame_h / 2
                self._target_cx = cx
                self._target_cy = cy
                self._target_user_set = True
                self.target_moved.emit(cx, cy)
            else:
                # Click-to-select a person
                fx, fy = self._screen_to_frame(pt.x(), pt.y())
                clicked = self._hit_test(fx, fy)
                if clicked is not None:
                    self.person_clicked.emit(clicked)
        else:
            # Manual mode: start drawing
            self._drawing    = True
            self._start_pt   = pt
            self._end_pt     = pt
            self._bbox_ready = None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drawing:
            self._end_pt = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._detection_mode and self._drawing and \
                event.button() == Qt.MouseButton.LeftButton:
            self._drawing  = False
            self._end_pt   = event.position().toPoint()
            bbox = self._screen_to_frame_bbox()
            if bbox:
                self._bbox_ready = bbox
                self.bbox_selected.emit(bbox)
            self.update()

    # ------------------------------------------------------------------
    # Coordinate helpers
    # ------------------------------------------------------------------

    def _display_geometry(self) -> tuple[int, int, int, int, float, float]:
        """Return (off_x, off_y, disp_w, disp_h, scale_x, scale_y)."""
        scale = min(self.width() / self._frame_w, self.height() / self._frame_h)
        disp_w = int(self._frame_w * scale)
        disp_h = int(self._frame_h * scale)
        off_x  = (self.width()  - disp_w) // 2
        off_y  = (self.height() - disp_h) // 2
        return off_x, off_y, disp_w, disp_h, scale, scale

    def _screen_to_frame(self, sx: int, sy: int) -> tuple[float, float]:
        off_x, off_y, disp_w, disp_h, _, _ = self._display_geometry()
        fx = (sx - off_x) * self._frame_w / disp_w
        fy = (sy - off_y) * self._frame_h / disp_h
        return fx, fy

    def _screen_to_frame_bbox(self) -> tuple | None:
        off_x, off_y, disp_w, disp_h, _, _ = self._display_geometry()
        sx = int((self._start_pt.x() - off_x) * self._frame_w / disp_w)
        sy = int((self._start_pt.y() - off_y) * self._frame_h / disp_h)
        ex = int((self._end_pt.x()   - off_x) * self._frame_w / disp_w)
        ey = int((self._end_pt.y()   - off_y) * self._frame_h / disp_h)
        x, y = min(sx, ex), min(sy, ey)
        w, h = abs(ex - sx), abs(ey - sy)
        if w < 10 or h < 10:
            return None
        x = max(0, min(x, self._frame_w - w))
        y = max(0, min(y, self._frame_h - h))
        return (x, y, w, h)

    def _hit_test(self, fx: float, fy: float) -> tuple | None:
        """Return the detection bbox that was clicked, or None."""
        candidates = []
        for bbox in self._detections:
            x, y, w, h = bbox
            if x <= fx <= x + w and y <= fy <= y + h:
                cx = x + w / 2
                cy = y + h / 2
                dist = ((fx - cx) ** 2 + (fy - cy) ** 2) ** 0.5
                candidates.append((dist, bbox))
        if candidates:
            candidates.sort(key=lambda t: t[0])
            return candidates[0][1]
        return None


class _Slider(QSlider):
    """One a finger can hit, and not moved by the mouse wheel: scrolled past, it
    would change how the camera moves."""

    def __init__(self, low: int, high: int, tip: str):
        super().__init__(Qt.Orientation.Horizontal)
        self.setRange(low, high)
        self.setMinimumHeight(30)
        self.setStyleSheet(_SLIDER_CSS)
        self.setToolTip(tip)

    def wheelEvent(self, event) -> None:
        event.ignore()


_SLIDER_CSS = """
QSlider::groove:horizontal { height:8px; background:#3A3F45; border-radius:4px; }
QSlider::sub-page:horizontal { background:#1565C0; border-radius:4px; }
QSlider::add-page:horizontal { background:#3A3F45; border-radius:4px; }
QSlider::handle:horizontal {
    width:22px; height:22px; margin:-8px 0; border-radius:12px;
    background:#E6E8EC; border:1px solid #10131a;
}
QSlider::handle:horizontal:pressed { background:#BBDEFB; }
"""


# ---------------------------------------------------------------------------
# CVWindow
# ---------------------------------------------------------------------------

class CVWindow(QWidget):
    """Emitted when tracking starts or stops: (mount_id, is_active)."""
    tracking_changed = pyqtSignal(int, bool)
    # From the start-up thread: (the device opened, the PersonDetector loaded).
    # A signal, so the result lands on the Qt thread whatever thread sent it.
    _feed_opened = pyqtSignal(bool, object)

    # How long the spinner waits for a first picture before saying so.  An open
    # device that sends nothing — wrong input, source unplugged — would
    # otherwise look exactly like a slow one, spinning for ever.
    FIRST_FRAME_WAIT_MS = 10000

    def __init__(self, mount_id: int, mount_manager: MountManager,
                 config: AppConfig, parent=None):
        # Dialog (not Window) type: with the main window in native fullscreen,
        # macOS gives a plain Qt.Window its own fullscreen Space — a Dialog
        # floats over the fullscreen parent instead, like ConfigDialog does.
        super().__init__(parent, Qt.WindowType.Dialog)
        self._mount_id = mount_id
        self._mm       = mount_manager
        self._config   = config
        self._capture  = CaptureSource()
        self._tracking_loop: TrackingLoop | None = None
        self._yolo_mode = False   # True once YOLO is confirmed available
        # Start Feed is in flight: the device opening and the detector loading
        # on a thread of their own.  The Event is how that thread learns the
        # window went away meanwhile, so it closes the device itself.
        self._starting = False
        self._start_cancel: threading.Event | None = None
        self._feed_opened.connect(self._on_feed_opened)
        # Each camera's Speed (cv/follow_law.py), moved by what it says of its lens.
        self._speeds: dict[int, FollowSpeed] = {}
        mount_manager.cam_status_received.connect(self._on_camera_said)
        # An E-STOP ends the tracking, pressed here or on any other device.
        mount_manager.e_stopped.connect(self._on_e_stopped)
        mount_manager.cv_track_lost.connect(self._on_cv_track_lost)
        self._first_frame_timer = QTimer(self)
        self._first_frame_timer.setSingleShot(True)
        self._first_frame_timer.setInterval(self.FIRST_FRAME_WAIT_MS)
        self._first_frame_timer.timeout.connect(self._on_no_first_frame)

        self.setWindowTitle("CV Tracking")
        self.resize(960, 640)
        self._placed = False          # centred across the main window yet (showEvent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("CVWindow { background: #121212; }")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self._build()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        layout.setContentsMargins(8, 8, 8, 8)

        # ── Video ─────────────────────────────────────────────────────
        self._video = VideoLabel()
        self._video.person_clicked.connect(self._on_person_clicked)
        self._video.target_moved.connect(self._on_target_moved)
        self._video.bbox_selected.connect(self._on_bbox_selected)
        layout.addWidget(self._video)

        # ── Controls row ──────────────────────────────────────────────
        ctrl = QHBoxLayout()
        ctrl.setSpacing(8)

        # Camera selector
        ctrl.addWidget(QLabel("Camera:"))
        self._mount_combo = QComboBox()
        self._mount_combo.setFixedWidth(150)
        for mid in self._config.cams:
            self._mount_combo.addItem(self._config.mount_label(mid), mid)
        self._mount_combo.setCurrentIndex(self._mount_combo.findData(self._mount_id))
        self._mount_combo.currentIndexChanged.connect(self._on_mount_changed)
        ctrl.addWidget(self._mount_combo)

        ctrl.addWidget(self._sep())

        # Device selector
        ctrl.addWidget(QLabel("Device:"))
        self._device_combo = QComboBox()
        self._device_combo.setFixedWidth(140)
        ctrl.addWidget(self._device_combo)

        refresh_btn = QPushButton("↺")
        refresh_btn.setFixedSize(30, 30)
        refresh_btn.setToolTip("Refresh device list")
        refresh_btn.clicked.connect(self._refresh_devices)
        ctrl.addWidget(refresh_btn)

        self._feed_btn = QPushButton()
        self._feed_btn.setFixedHeight(36)
        self._set_feed_btn("stopped")
        self._feed_btn.clicked.connect(self._toggle_feed)
        ctrl.addWidget(self._feed_btn)

        ctrl.addStretch()

        # Set Target toggle (detection mode only — hidden in manual mode)
        self._target_btn = QPushButton("Set Target")
        self._target_btn.setFixedHeight(36)
        self._target_btn.setCheckable(True)
        self._target_btn.setEnabled(False)
        self._target_btn.setToolTip(
            "Click to toggle target repositioning mode.\n"
            "When active, click anywhere in the video to move the ⊕ target point.\n"
            "Default: upper-third of frame.")
        self._target_btn.setStyleSheet(
            "QPushButton { background:#4A3000; color:#FF9800; border:1px solid #FF9800;"
            "  border-radius:5px; padding:0 10px; }"
            "QPushButton:checked { background:#FF9800; color:#000; }"
            "QPushButton:disabled { background:#1A1A1A; color:#444; border-color:#333; }")
        self._target_btn.toggled.connect(self._on_target_btn_toggled)
        ctrl.addWidget(self._target_btn)

        # Start Tracking (manual-mode only — shown when YOLO unavailable)
        self._start_btn = QPushButton("Start Tracking")
        self._start_btn.setFixedHeight(36)
        self._start_btn.setEnabled(False)
        self._start_btn.setVisible(False)   # shown only in manual mode
        self._start_btn.setStyleSheet(
            "background:#0D47A1; color:white; border:none; border-radius:5px; padding:0 10px;")
        self._start_btn.clicked.connect(self._start_tracking_manual)
        ctrl.addWidget(self._start_btn)

        # Stop Tracking
        self._stop_btn = QPushButton("Stop Tracking")
        self._stop_btn.setFixedHeight(36)
        self._stop_btn.setEnabled(False)
        self._stop_btn.setStyleSheet(
            "QPushButton { background:#B71C1C; color:white; border:none;"
            "  border-radius:5px; padding:0 10px; }"
            "QPushButton:disabled { background:#1A1A1A; color:#444; }")
        self._stop_btn.clicked.connect(self._stop_tracking)
        ctrl.addWidget(self._stop_btn)

        close_btn = QPushButton("Close")
        close_btn.setFixedHeight(36)
        close_btn.setStyleSheet(
            "background:#37474F; color:#CFD8DC; border:none; border-radius:5px; padding:0 14px;")
        close_btn.clicked.connect(self.close)
        ctrl.addWidget(close_btn)

        layout.addLayout(ctrl)
        layout.addLayout(self._speed_row())

        # ── Status bar ────────────────────────────────────────────────
        self._status = QLabel("")
        self._status.setStyleSheet("color:#78909C; font-size:10px;")
        layout.addWidget(self._status)
        self._status_stays = 0.0            # until then no count of people replaces it
        self._can_follow = can_follow()
        if not self._can_follow:
            warning = QLabel(NOBODY_FOLLOWED)
            warning.setStyleSheet("color:#FFB74D; font-size:12px; font-weight:bold;")
            layout.addWidget(warning)

        self._refresh_devices()

    def _speed_row(self) -> QHBoxLayout:
        """Speed, as wide as the window, and the hold box."""
        row = QHBoxLayout()
        row.setSpacing(8)

        # deg/s for half the picture's width.  The camera's lens moves it, and
        # the operator's hand: live, so that it can be set while somebody is
        # followed.
        row.addWidget(QLabel("Speed:"))
        self._speed = _Slider(
            round(SPEED_MIN), round(SPEED_MAX),
            "How fast the camera turns after somebody: this many degrees a second "
            "when their head is at the side of the picture, and less in proportion "
            "the nearer they are to the target.  A camera that says what its lens "
            "is sets it by itself: slower zoomed in, faster zoomed out.")
        self._speed.setMinimumWidth(240)
        row.addWidget(self._speed, 1)
        self._speed_number = QLabel()
        self._speed_number.setFixedWidth(30)
        self._speed_number.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._speed_number.setStyleSheet("color:#e6e8ec; font-size:14px; font-weight:600;")
        row.addWidget(self._speed_number)
        self._auto_btn = QPushButton("Auto")
        self._auto_btn.setFixedHeight(30)
        self._auto_btn.setCheckable(True)
        self._auto_btn.setToolTip("Let the camera's lens set the speed.")
        self._auto_btn.setStyleSheet(
            "QPushButton { background:#2A3038; color:#e6e8ec; border:1px solid #4A5058;"
            "  border-radius:5px; padding:0 12px; }"
            "QPushButton:checked { background:#1565C0; color:white; border-color:#1565C0; }"
            "QPushButton:disabled { background:#1A1A1A; color:#444; border-color:#333; }")
        self._auto_btn.clicked.connect(self._speed_auto)
        row.addWidget(self._auto_btn)
        # As wide as its longest words, or the slider would change length under the
        # operator's hand.
        self._speed_why = QLabel("40 mm, 1080 crop, x0.88 by hand")
        self._speed_why.setStyleSheet("color:#90A4AE;")
        self._speed_why.setMinimumWidth(self._speed_why.sizeHint().width() + 6)
        row.addWidget(self._speed_why)
        self._speed.valueChanged.connect(self._on_speed_moved)
        self._speed.sliderReleased.connect(self._keep_speed)
        self._show_speed()

        row.addWidget(self._sep())

        # The hold box: % of the frame either side of the target.  Inside it
        # the mount holds still; leaving it, the subject is brought back to
        # the middle.  0 follows every movement (see HOLD_FRACTION).
        row.addWidget(QLabel("Hold:"))
        self._hold_box = _Slider(
            0, 20,
            "Hold box, % of the frame either side of the target: the mount holds "
            "still while the subject stays inside it, and brings them back to the "
            "middle once they leave it.  0 follows every movement.  While the slider "
            "moves there is no box: the head turns along with it.")
        self._hold_box.setValue(round(HOLD_FRACTION * 100))
        self._hold_box.setFixedWidth(110)
        row.addWidget(self._hold_box)
        self._hold_box.valueChanged.connect(self._apply_hold)
        self._apply_hold()
        return row

    @staticmethod
    def _sep() -> QFrame:
        f = QFrame()
        f.setFrameShape(QFrame.Shape.VLine)
        f.setStyleSheet("color:#333;")
        return f

    # Green to start, red to stop — as Stop Tracking beside it is red — and a
    # quiet grey while starting, when pressing it again would do nothing.
    _FEED_BTN = {
        "stopped":  ("Start Feed",  "#1B5E20", "white"),
        "starting": ("Starting…",   "#37474F", "#90A4AE"),
        "running":  ("Stop Feed",   "#B71C1C", "white"),
    }

    def _set_feed_btn(self, state: str) -> None:
        text, bg, fg = self._FEED_BTN[state]
        self._feed_btn.setText(text)
        self._feed_btn.setEnabled(state != "starting")
        self._feed_btn.setStyleSheet(
            f"QPushButton {{ background:{bg}; color:{fg}; border:none;"
            f" border-radius:5px; padding:0 10px; }}"
            f"QPushButton:disabled {{ background:{bg}; color:{fg}; }}")

    # ------------------------------------------------------------------
    # Device list
    # ------------------------------------------------------------------

    def _refresh_devices(self) -> None:
        self._device_combo.clear()
        devices = CaptureSource.list_devices()
        if devices:
            for d in devices:
                self._device_combo.addItem(f"Camera {d}", d)
            self._status.setText("Select a device and click Start Feed.")
        else:
            self._device_combo.addItem("No devices found", None)
            self._status.setText("No capture device detected. Connect one and click ↺.")

    def _on_mount_changed(self) -> None:
        # Somebody is followed: on the other camera from now on.
        following = self.is_tracking
        if following:
            self.tracking_changed.emit(self._mount_id, False)
        self._mount_id = self._mount_combo.currentData()
        if self._tracking_loop:
            self._tracking_loop.set_mount(self._mount_id)
        if following:
            self.tracking_changed.emit(self._mount_id, True)
        self._show_speed()

    # ------------------------------------------------------------------
    # Feed
    # ------------------------------------------------------------------

    def _toggle_feed(self) -> None:
        if self._capture.is_open:
            self._stop_feed()
        else:
            self._start_feed()

    def _start_feed(self) -> None:
        """Open the device and load person detection — on a thread of their
        own, both being slow: seconds on the M710q, between opening a capture
        card and importing torch.  Done here, they froze the whole window for
        that long.  The spinner turns until the first picture arrives."""
        device = self._device_combo.currentData()
        if device is None:
            self._status.setText("No capture device found.")
            return
        if self._starting:
            return
        self._starting = True
        cancel = threading.Event()
        self._start_cancel = cancel
        self._set_feed_btn("starting")
        self._video.clear()                  # no frozen picture under the spinner
        self._video.set_busy("Starting the feed…")
        self._status.setText("Opening the capture device and loading person detection…")

        capture, imgsz, opened = self._capture, self._config.cv_detect_size, self._feed_opened

        def start() -> None:
            ok = capture.open(device_index=device)
            detector = PersonDetector(imgsz=imgsz) if ok and not cancel.is_set() else None
            if cancel.is_set():
                capture.close()              # the window went meanwhile: tidy up here
                return
            try:
                opened.emit(ok, detector)
            except RuntimeError:             # ...or went just now
                capture.close()

        threading.Thread(target=start, name="cv-start", daemon=True).start()

    @pyqtSlot(bool, object)
    def _on_feed_opened(self, ok: bool, detector) -> None:
        if not self._starting:
            return
        self._starting = False
        self._start_cancel = None
        if not ok:
            self._video.set_busy(None)
            self._set_feed_btn("stopped")
            self._status.setText("Failed to open capture device.")
            return

        self._set_feed_btn("running")
        # Still spinning: the device is open, but the picture is what the
        # operator is waiting for, and the first frame can be a while behind.
        self._video.set_busy("Waiting for the picture…")
        self._first_frame_timer.start()

        loop = TrackingLoop(self._mm, self._capture, self,
                            tracker_kind=self._config.cv_tracker,
                            detect_size=self._config.cv_detect_size,
                            detector=detector)
        loop.set_mount(self._mount_id)
        loop.follow = self._follow_speed()
        loop.set_pt_presets(self._pt_presets)
        loop.set_sl_presets(self._sl_presets)
        loop.set_hold(self._hold_box.value() / 100.0)
        # A target the operator set carries over to the new loop; a fresh loop
        # would otherwise aim at its default while the crosshair stayed put.
        if self._video.user_target() is not None:
            loop.set_target(*self._video.user_target())
        loop.frame_ready.connect(self._on_frame)
        loop.tracking_lost.connect(self._on_tracking_lost)
        loop.tracking_active.connect(self._on_tracking_active)
        loop.detections_updated.connect(self._on_detections_updated)
        loop.detector_ready.connect(self._on_detector_ready)
        self._tracking_loop = loop

        # detector_ready was emitted in __init__ — query it directly now.
        self._configure_for_detector(loop.detector_available)

    def _stop_feed(self) -> None:
        self._video.set_busy(None)
        self._first_frame_timer.stop()
        if self._starting:
            # Still opening on its own thread.  Closing the device under it
            # would race the open, so tell it instead: it closes the device
            # itself once the open returns.
            self._start_cancel.set()
            self._starting = False
            self._start_cancel = None
            self._set_feed_btn("stopped")
            return
        if self._tracking_loop:
            self._tracking_loop.shutdown()
            self._tracking_loop = None
        self._capture.close()
        self._set_feed_btn("stopped")
        self._stop_btn.setEnabled(False)
        self._start_btn.setEnabled(False)
        self._start_btn.setVisible(False)
        self._target_btn.setEnabled(False)
        self._target_btn.setChecked(False)
        self._video.clear_bbox()
        self._video.set_detection_mode(False)
        self._yolo_mode = False

    def _configure_for_detector(self, available: bool) -> None:
        """Switch the UI between YOLO detection mode and manual-draw mode."""
        self._yolo_mode = available
        self._video.set_detection_mode(available)

        if available:
            self._target_btn.setEnabled(True)
            self._start_btn.setVisible(False)
            self._status.setText("People detected automatically" + self._click_one)
        else:
            self._target_btn.setEnabled(False)
            self._start_btn.setVisible(True)
            self._start_btn.setEnabled(True)
            self._status.setText(
                ("The library ultralytics, which finds people, is missing.  "
                 if libraries.PEOPLE in libraries.missing() else
                 "The file that it finds people with (7 MB) is still to be fetched, and that "
                 "needs the internet.  "
                 if not libraries.model_file().exists() else
                 "Finding people did not start (the log says why).  ")
                + "Draw a box around the subject and click Start Tracking.")

    # ------------------------------------------------------------------
    # Tracking
    # ------------------------------------------------------------------

    def _apply_hold(self) -> None:
        f = self._hold_box.value() / 100.0
        self._video.set_hold(f)
        if self._tracking_loop is not None:
            self._tracking_loop.set_hold(f)

    # ---- Speed ----

    def _follow_speed(self) -> FollowSpeed:
        """The Speed of the camera this window is on."""
        follow = self._speeds.get(self._mount_id)
        if follow is None:
            mc = self._config.mount(self._mount_id)
            follow = FollowSpeed(by_hand=mc.cv_speed or SPEED_BY_HAND, trim=mc.cv_trim)
            self._speeds[self._mount_id] = follow
        return follow

    def _show_speed(self) -> None:
        """The slider where the camera's lens, or the operator, has the speed."""
        follow = self._follow_speed()
        said = self._mm.state(self._mount_id).cam_adv
        fmt = said.get("rec_format")
        follow.see(said.get("zoom_mm"), fmt and (fmt[0], fmt[1], said.get("windowed", False)))
        if self._tracking_loop is not None:
            self._tracking_loop.follow = follow
        if not self._speed.isSliderDown():          # not from under the finger
            self._speed.blockSignals(True)
            self._speed.setValue(round(follow.speed))
            self._speed.blockSignals(False)
        self._speed_number.setText(f"{follow.speed:.0f}")
        self._speed_why.setText(follow.why)
        self._auto_btn.setEnabled(follow.half is not None)
        self._auto_btn.setChecked(follow.automatic)

    @pyqtSlot(int)
    def _on_camera_said(self, mount_id: int) -> None:
        if mount_id == self._mount_id:
            self._show_speed()

    def _on_speed_moved(self, value: int) -> None:
        self._follow_speed().set(value)
        self._keep_speed()

    def _speed_auto(self) -> None:
        self._follow_speed().trim = 1.0
        self._keep_speed()

    def _keep_speed(self) -> None:
        """What the operator set outlives this window; set without a lens, the app too."""
        self._show_speed()
        follow, mc = self._follow_speed(), self._config.mount(self._mount_id)
        mc.cv_trim = follow.trim
        if follow.half is None and mc.cv_speed != follow.by_hand and not self._speed.isSliderDown():
            mc.cv_speed = follow.by_hand
            save_config(self._config)

    def _pt_presets(self, mount_id: int) -> list[tuple[float, float]]:
        """The mount's four pan/tilt speeds, (top speed deg/s, accel deg/s²): as it
        reports them, and until it has, as this app has them."""
        report = self._mm.state(mount_id).last_config_report
        if report is not None:
            return [(float(v), float(a)) for v, a in report.pt_presets]
        return self._config.mount(mount_id).pan_tilt_presets.speeds()

    def _sl_presets(self, mount_id: int) -> list[tuple[float, float]]:
        """The slider's four, mm/s and mm/s², likewise."""
        report = self._mm.state(mount_id).last_config_report
        if report is not None:
            return [(float(v), float(a)) for v, a in report.sl_presets]
        return self._config.mount(mount_id).slider_presets.speeds()

    @pyqtSlot(tuple)
    def _on_person_clicked(self, bbox: tuple) -> None:
        """User clicked a detection box — select that person."""
        if self._tracking_loop is None or self._nobody_followed():
            return
        if not self._tracking_loop.select_person(bbox):
            self._say("Could not start on that person: click again.", 4.0)

    @property
    def _click_one(self) -> str:
        return " — click one to start tracking." if self._can_follow else "."

    @property
    def _start_again(self) -> str:
        return ("Click a person to start again." if self._yolo_mode
                else "Draw a new box to start again.")

    def _nobody_followed(self) -> bool:
        """Says so.  On the iMac a click did nothing, and nothing said why."""
        if not self._can_follow:
            tell(self, "CV Track", NOBODY_FOLLOWED)
        return not self._can_follow

    @pyqtSlot(tuple)
    def _on_bbox_selected(self, bbox: tuple) -> None:
        """Manual mode: a box was drawn — enable the Start Tracking button."""
        self._start_btn.setEnabled(True)
        self._status.setText("Box drawn — click Start Tracking.")

    def _start_tracking_manual(self) -> None:
        """Manual-mode only: start tracking the drawn bbox."""
        bbox = self._video.selected_bbox
        if not bbox:
            self._status.setText("Draw a box around the subject first.")
            return
        if self._tracking_loop and not self._nobody_followed():
            ok = self._tracking_loop.start_tracking(bbox)
            if not ok:
                self._status.setText("Failed to initialise tracker.")

    def _stop_tracking(self) -> None:
        if self._tracking_loop:
            self._tracking_loop.stop_tracking()

    @pyqtSlot(int)
    def _on_e_stopped(self, mount_id: int) -> None:
        if mount_id in (MOUNT_BROADCAST, self._mount_id):
            self._stopped_by("E-STOP")

    @pyqtSlot(int, str)
    def _on_cv_track_lost(self, camera: int, how: str) -> None:
        if camera == self._mount_id:
            self._stopped_by(how)

    def _stopped_by(self, how: str) -> None:
        """The mount has been stopped: so is the tracking, or its next jog would
        set the mount going again."""
        if not self.is_tracking:
            return
        log.info("CV Track: stopped following on camera %d: %s", self._mount_id, how)
        self._tracking_loop.let_go()
        self._say(f"Tracking stopped: {how}.  {self._start_again}")

    def _say(self, text: str, secs: float = 10.0) -> None:
        """In the status line, where no count of people replaces it for so long."""
        self._status.setText(text)
        self._status_stays = time.monotonic() + secs

    # ------------------------------------------------------------------
    # Target repositioning
    # ------------------------------------------------------------------

    @pyqtSlot(bool)
    def _on_target_btn_toggled(self, checked: bool) -> None:
        self._video.set_move_target_mode(checked)
        if checked:
            self._status.setText(
                "Click anywhere in the video to move the ⊕ target point. "
                "Click 'Set Target' again when done.")
        else:
            self._status.setText(
                "Target repositioned.  Click a person to track them." if self._yolo_mode
                else "Target repositioned.")

    @pyqtSlot(float, float)
    def _on_target_moved(self, cx: float, cy: float) -> None:
        if self._tracking_loop:
            self._tracking_loop.set_target(cx, cy)
        # Auto-exit set-target mode after one click for convenience
        self._target_btn.setChecked(False)

    # ------------------------------------------------------------------
    # Slots from TrackingLoop
    # ------------------------------------------------------------------

    @pyqtSlot(object)
    def _on_frame(self, frame) -> None:
        if self._video.busy:                 # the first picture: the wait is over
            self._video.set_busy(None)
            self._first_frame_timer.stop()
        # Hidden while tracking carries on: nobody to show it to.  The emit is
        # the display — scaling and painting on the same thread as the tracking
        # tick — so this is time the tracking gets back, not just tidiness.
        if not self.isVisible():
            return
        loop = self._tracking_loop
        self._video.set_gliding(loop is not None and loop.gliding)
        self._video.set_frame(frame)

    def _on_no_first_frame(self) -> None:
        self._video.set_busy(None)
        self._status.setText(
            "The capture device is open but has sent no picture — check the "
            "source is on and connected.  The feed will appear if it starts.")

    @pyqtSlot(list)
    def _on_detections_updated(self, detections: list) -> None:
        self._video.set_detections(detections)
        if time.monotonic() < self._status_stays:
            return
        if self._yolo_mode and not (self._tracking_loop and
                                    self._tracking_loop.is_tracking):
            n = len(detections)
            if n == 0:
                self._status.setText("No people detected — waiting…")
            else:
                word = "person" if n == 1 else "people"
                self._status.setText(f"{n} {word} detected" + self._click_one)

    @pyqtSlot(bool)
    def _on_detector_ready(self, available: bool) -> None:
        self._configure_for_detector(available)

    @pyqtSlot(str)
    def _on_tracking_lost(self, why: str) -> None:
        self._say(f"Tracking stopped: {why}.  {self._start_again}")

    @pyqtSlot(bool)
    def _on_tracking_active(self, active: bool) -> None:
        self._stop_btn.setEnabled(active)
        if active:
            self._status.setText(
                "Tracking — click another person to switch, or Stop Tracking.")
        self.tracking_changed.emit(self._mount_id, active)

    # ------------------------------------------------------------------
    # Public interface (called from main window)
    # ------------------------------------------------------------------

    @property
    def is_tracking(self) -> bool:
        return (self._tracking_loop is not None
                and self._tracking_loop.is_tracking)

    @property
    def tracking_mount_id(self) -> int:
        return self._mount_id if self.is_tracking else 0

    def stop_tracking(self, at_once: bool = False) -> None:
        if self._tracking_loop:
            self._tracking_loop.stop_tracking(at_once)

    # ------------------------------------------------------------------
    # Open / close
    # ------------------------------------------------------------------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # Open centred across the main window — left to itself, Windows put
        # it off to one side (the operator, 2026-10-01).  Across only: the
        # height it opens at is fine.  Once, on the first showing; after that
        # it stays wherever the operator puts it.
        if self._placed:
            return
        self._placed = True
        main = self.parentWidget()
        if main is not None:
            mg = main.frameGeometry()
            x = mg.x() + (mg.width() - self.frameGeometry().width()) // 2
            self.move(max(mg.x(), x), self.y())

    def closeEvent(self, event) -> None:
        # Closed while tracking: hide instead, and keep tracking.  The operator
        # needs the main window to work the other cameras, and the picture is
        # not needed for that (the operator, 2026-10-15) — the main page's
        # Stop Tracking ends it, and the CV button brings this window back as
        # it was, feed still running, so tracking can be picked up again with
        # one click.  Closed while NOT tracking, it closes as it always did.
        # Only the operator's close: if the main window has gone, so does this.
        main = self.parentWidget()
        if self.is_tracking and main is not None and main.isVisible():
            event.ignore()
            self.hide()
            return
        self._stop_feed()
        super().closeEvent(event)
