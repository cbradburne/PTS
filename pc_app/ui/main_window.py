"""
MainWindow — operator interface.

Layout:

  ┌─────────────────────────────────────────────────────────────────────┐
  │ [Move][Edit]  [Cam1][Cam2][Cam3][Cam4][Cam5]  the hub  [Clear][SET] │
  ├─────────────────────────────────────────────────────────────────────┤
  │  [1][2][3][4][5][6][7][8][9][10]   slider  pan/tilt  ← green        │
  │  [1][2][3][4][5][6][7][8][9][10]   slider  pan/tilt  ← blue         │
  │  [1][2][3][4][5][6][7][8][9][10]   slider  pan/tilt  ← olive        │
  │  [1][2][3][4][5][6][7][8][9][10]   slider  pan/tilt  ← teal         │
  │  [1][2][3][4][5][6][7][8][9][10]   slider  pan/tilt  ← purple       │
  ├─────────────────────────────────────────────────────────────────────┤
  │ [Config][CC][CV Track]  the location  [Run]  what goes on  [E-STOP] │
  └─────────────────────────────────────────────────────────────────────┘

The E-STOP has its corner to itself.  Exit, which stood beside it until 2026-12-25 and
closed the app at one press, is in Config and asks first.

The cameras are those of this PC's location (config/here.py), up to five.
A camera's button at the top selects it.  Held, it opens Home Zoom, Home Slider and
Ref 0/0 for that camera (widgets/home_panel.py).

MODE — MOVE:  position buttons recall saved positions
MODE — EDIT:  position buttons store current camera position to that slot
              top bar shows camera selector (active = coloured border)
"""
from __future__ import annotations

import logging
from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QPushButton, QLabel, QSizePolicy, QFrame, QInputDialog,
    QDialog, QDialogButtonBox, QMessageBox
)
from PyQt6.QtCore import Qt, pyqtSlot, QTimer, QPoint, QRect
from PyQt6.QtGui import QFont, QColor, QPainter, QPaintEvent

from .widgets.position_grid import (
    PositionGrid, MODE_MOVE, MODE_LABEL_EDIT, MODE_SET, MODE_CLEAR, ALL_CAMS, CAM_COLORS
)
from .widgets.estop_button import EStopButton, EStopGuard
from .widgets.fit_text import FitLabel
from .widgets.home_panel import CamButton, HomePanel
from .widgets.nudge_overlay import NudgeOverlay
from .widgets.slider_travel_anim import SliderTravelAnim
from .dialogs.config_dialog import ConfigDialog
from . import virtual_keyboard
from . import ui_scale
from .ask import message_box, tell, yes_or_no
from comms import limit_find
from comms.homing import Homed
from comms.bridge import Bridge
from comms.mount_manager import MountManager
from comms.protocol import (TARGET_SLOT_LA_MIN, TARGET_SLOT_LA_MAX,
                            SLOT_LA_LEFT_END, SLOT_LA_RIGHT_END)
from comms.protocol import MountState, MountFlag, Axis, CalibPrompt, NackError
from comms.protocol import STATUS_RUN_POSITIONS, STATUS_RUN_LOOK_AT
from comms.protocol import LIMIT_FIND_STOPPED
from config.here import Here
from config.mount_config import AppConfig, save_config
from config.position_store import PositionStore
from motion.joystick import JoystickHandler
from motion.command_dispatcher import CommandDispatcher

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# UI scale — one number, so the chrome matches the grid on any screen
# ---------------------------------------------------------------------------
# The bars were 60px buttons with 28px type, which is right on the 1920x1080
# display they were drawn against and progressively smaller on anything with
# more logical pixels.  The app runs full screen, so the screen's height IS the
# window's; everything here is expressed against 1080 and scaled from it, the
# same way PositionGrid scales from the height it is given.
#
# The arithmetic lives in ui/ui_scale.py because the Move panel needs the same
# number, and it is built by this module — importing back the other way is a
# cycle.  The private aliases keep the forty call sites below reading the way
# they did.
_init_ui_scale = ui_scale.init_ui_scale
_px            = ui_scale.px
_qss           = ui_scale.qss
_scaled_style  = ui_scale.scaled_style


def _accent_hex(mount_id: int) -> str:
    return CAM_COLORS[mount_id]["accent"].name()

@_scaled_style
def _cam_btn_style(mount_id: int, active: bool) -> str:
    accent = _accent_hex(mount_id)
    bg     = CAM_COLORS[mount_id]["btn_bg"]
    text   = CAM_COLORS[mount_id]["btn_text"]
    border = accent if active else "#333333"
    bw     = 5 #if active else 2
    return f"""
        QPushButton {{
            background: {bg}; color: {text};
            border: {bw}px solid {border};
            border-radius: 20px; font-size: 28px; font-weight: bold;
            padding: 6px 14px;
        }}
    """

@_scaled_style
def _clear_btn_style(mount_id: int) -> str:
    accent = _accent_hex(mount_id)
    bg     = CAM_COLORS[mount_id]["btn_bg"]
    text   = CAM_COLORS[mount_id]["btn_text"]
    return f"""
        QPushButton {{
            background: {bg}; color: {text};
            border: 4px solid {accent};
            border-radius: 20px; font-size: 22px;
            padding: 4px 10px;
        }}
        QPushButton:pressed {{ background: #111; }}
    """

@_scaled_style
def _action_btn_style() -> str:
    return """
        QPushButton {
            background: #1E2A35; color: #90A4AE;
            border: 4px solid #37474F; border-radius: 20px;
            font-size: 28px; padding: 6px 14px;
        }
        QPushButton:pressed { background: #131C24; }
    """

@_scaled_style
def _edit_btn_style(active: bool) -> str:
    """Edit button: RED when active (label-edit mode), neutral when inactive."""
    if active:
        return """QPushButton {
            background: #B71C1C; color: #FFFFFF;
            border: 6px solid #FF1744; border-radius: 20px;
            font-size: 28px; font-weight: bold; padding: 6px 18px;
        }
        QPushButton:pressed { background: #7F0000; }"""
    return """QPushButton {
        background: #1E3A5F; color: #90CAF9;
        border: 6px solid #2962FF; border-radius: 20px;
        font-size: 28px; font-weight: bold; padding: 6px 18px;
    }
    QPushButton:pressed { background: #0D1A2B; }"""

@_scaled_style
def _move_btn_style(active: bool) -> str:
    """Style for the Move (nudge overlay) button."""
    if active:
        return """QPushButton {
            background: #827717; color: #FFF9C4;
            border: 6px solid #F9A825; border-radius: 20px;
            font-size: 28px; font-weight: bold; padding: 6px 18px;
        }"""
    return """QPushButton {
        background: #33691E; color: #DCEDC8;
        border: 6px solid #689F38; border-radius: 20px;
        font-size: 28px; font-weight: bold; padding: 6px 18px;
    }"""

@_scaled_style
def _run_btn_style(active: bool) -> str:
    """Run toggle button: green when run mode is active."""
    if active:
        return """QPushButton {
            background: #1A3A1A; color: #A5D6A7;
            border: 6px solid #4CAF50; border-radius: 20px;
            font-size: 28px; font-weight: bold; padding: 6px 18px;
        }
        QPushButton:pressed { background: #0D2410; }"""
    return """QPushButton {
        background: #1E2A35; color: #90A4AE;
        border: 4px solid #37474F; border-radius: 20px;
        font-size: 28px; padding: 6px 18px;
    }
    QPushButton:pressed { background: #131C24; }"""

@_scaled_style
def _run_cam_active_style(mount_id: int) -> str:
    """Camera button style when that camera's run sequence is active (amber border)."""
    bg = CAM_COLORS[mount_id]["btn_bg"]
    return f"""
        QPushButton {{
            background: {bg}; color: #FFF9C4;
            border: 5px solid #FF9800;
            border-radius: 20px; font-size: 28px; font-weight: bold;
            padding: 6px 14px;
        }}
        QPushButton:pressed {{ background: #111; }}
    """

@_scaled_style
def _clear_mode_btn_style(active: bool) -> str:
    """Clear toggle button: orange when active."""
    if active:
        return """QPushButton {
            background: #3E2000; color: #FFC107;
            border: 6px solid #FF6F00; border-radius: 20px;
            font-size: 28px; font-weight: bold; padding: 6px 18px;
        }
        QPushButton:pressed { background: #1A0D00; }"""
    return """QPushButton {
        background: #2A2A2A; color: #90A4AE;
        border: 6px solid #455A64; border-radius: 20px;
        font-size: 28px; font-weight: bold; padding: 6px 18px;
    }
    QPushButton:pressed { background: #1A1A1A; }"""

@_scaled_style
def _clear_cam_btn_style(mount_id: int) -> str:
    """Cam button style when clear mode is active — orange tint."""
    bg = CAM_COLORS[mount_id]["btn_bg"]
    return f"""
        QPushButton {{
            background: {bg}; color: #FFC107;
            border: 5px solid #FF6F00;
            border-radius: 20px; font-size: 24px; font-weight: bold;
            padding: 6px 14px;
        }}
        QPushButton:pressed {{ background: #111; }}
    """

@_scaled_style
def _set_btn_style(armed: bool) -> str:
    """SET button: bright amber/pulsing when armed (waiting for position tap)."""
    if armed:
        return """QPushButton {
            background: #E65100; color: #FFF9C4;
            border: 6px solid #FF9800; border-radius: 20px;
            font-size: 28px; font-weight: bold; padding: 6px 18px;
        }
        QPushButton:pressed { background: #BF360C; }"""
    return """QPushButton {
        background: #2A2A2A; color: #90A4AE;
        border: 6px solid #455A64; border-radius: 20px;
        font-size: 28px; font-weight: bold; padding: 6px 18px;
    }
    QPushButton:pressed { background: #1A1A1A; }"""


# ---------------------------------------------------------------------------
# Cam-button inactive overlay  (same concept as PositionGrid row overlay)
# ---------------------------------------------------------------------------

class _CamBtnOverlay(QWidget):
    """Semi-transparent screen over a cam selector button when mount is offline."""
    _FILL   = QColor(0, 0, 0, 150)
    _RADIUS = 20          # must match border-radius in _cam_btn_style

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setVisible(True)           # disconnected on startup

    def paintEvent(self, event: QPaintEvent) -> None:   # type: ignore[override]
        from PyQt6.QtGui import QPainterPath
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(self.rect().toRectF(), self._RADIUS, self._RADIUS)
        p.setClipPath(path)
        p.fillRect(self.rect(), self._FILL)


class _CamBtnContainer(QWidget):
    """Wraps one cam QPushButton with a floating _CamBtnOverlay child."""

    def __init__(self, btn: QPushButton, parent=None) -> None:
        super().__init__(parent)
        vl = QVBoxLayout(self)
        vl.setContentsMargins(_px(0), _px(0), _px(0), _px(0))
        vl.setSpacing(_px(0))
        vl.addWidget(btn)
        self._overlay = _CamBtnOverlay(self)
        self._overlay.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._overlay.setGeometry(self.rect())
        self._overlay.raise_()

    def set_connected(self, connected: bool) -> None:
        self._overlay.setVisible(not connected)


class MainWindow(QMainWindow):

    def __init__(self, config: AppConfig, bridge: Bridge,
                 mount_manager: MountManager,
                 position_store: PositionStore,
                 joystick: JoystickHandler):
        super().__init__()
        self._config  = config
        self._bridge  = bridge
        self._mm      = mount_manager
        self._store   = position_store
        self._joy     = joystick

        self._dispatcher   = CommandDispatcher(joystick, mount_manager, self)
        self._dispatcher.pan_tilt_taken.connect(self._on_pan_tilt_taken)
        # Where this PC is, and with it the cameras this window shows.
        self._here = Here(mount_manager, config, self)
        # Camera and position names are the hub's, shared by every device.
        from config.name_sync import NameSync
        self._names = NameSync(mount_manager, bridge, position_store, config, parent=self)
        self._names.changed.connect(self._reload_names_ui)
        self._active_mount = 0       # none: _connect_signals() selects the first
        self._picked       = False   # the operator has selected a camera
        self._mode         = MODE_MOVE
        self._edit_active  = False   # Edit button (label-edit) toggle
        self._set_armed    = False   # SET button armed (waiting for position tap)
        self._clear_mode   = False   # Clear button toggled

        # Run-sequence state — one entry per mount, shown here or not
        self._run_mode  = False
        self._run_states: dict[int, dict] = {
            m: {'active': False, 'slots': [], 'target_idx': 0, 'goto_ignore': 0}
            for m in ALL_CAMS
        }

        # target_slot is now tracked by the Teensy and broadcast in every STATUS packet,
        # so all connected clients (PC, phone, tablet) flash in sync automatically.

        self.setWindowTitle("Camera Mount Controller")
        self._build()
        self._connect_signals()
        self._connect_bridge()
        #self.showMaximized()
        self.showFullScreen()

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------

    def _build(self) -> None:
        # Before any widget is made: every size below is expressed against the
        # 1920x1080 screen this was drawn on and scaled from here.
        _init_ui_scale()

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(_px(6), _px(6), 0, 0)      # the corner is the E-STOP's
        root.setSpacing(_px(4))
        upper = QVBoxLayout()
        upper.setContentsMargins(0, 0, _px(6), 0)
        upper.setSpacing(_px(4))
        root.addLayout(upper, stretch=1)

        # ---- Top bar ----
        upper.addWidget(self._build_top_bar())

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color:#222;")
        upper.addWidget(sep)

        # ---- Position grid ----
        self._grid = PositionGrid(self._store, rows=())
        self._show_rows()
        self._grid.set_focus_buttons(self._config.focus_buttons)
        upper.addWidget(self._grid, stretch=1)

        # ---- Nudge overlay (child of central widget, floats above grid) ----
        self._nudge_overlay = NudgeOverlay(self._mm, parent=central)
        self._nudge_overlay.closed.connect(self._on_nudge_closed)
        self._nudge_overlay.set_focus_button(self._config.focus_buttons)

        # ---- Home Zoom, Home Slider, Ref 0/0: under the camera button that is held ----
        self._home_panel = HomePanel(self._mm, parent=central)

        sep2 = QFrame()
        sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet("color:#222;")
        upper.addWidget(sep2)

        # ---- Bottom bar ----
        root.addWidget(self._build_bottom_bar())

    def _build_top_bar(self) -> QWidget:
        # Three-column grid: left and right both stretch=1 so the centre
        # column (cam buttons) is always at the true horizontal midpoint.
        container = QWidget()
        grid = QGridLayout(container)
        grid.setContentsMargins(_px(4), _px(4), _px(4), _px(4))
        grid.setSpacing(_px(0))
        grid.setColumnStretch(0, 1)  # left  — expands to fill half the slack
        grid.setColumnStretch(1, 0)  # centre — natural width, perfectly centred
        grid.setColumnStretch(2, 1)  # right  — expands to fill half the slack

        A = Qt.AlignmentFlag

        # ---- Left: Move + Edit ----
        left = QWidget()
        left_hl = QHBoxLayout(left)
        left_hl.setContentsMargins(_px(0), _px(0), _px(0), _px(0))
        left_hl.setSpacing(_px(6))

        self._move_btn = QPushButton("Move")
        self._move_btn.setFixedHeight(_px(60))
        self._move_btn.setMinimumWidth(_px(80))
        self._move_btn.setStyleSheet(_move_btn_style(False))
        self._move_btn.clicked.connect(self._toggle_nudge)
        left_hl.addWidget(self._move_btn)

        self._mode_btn = QPushButton("Edit")
        self._mode_btn.setFixedHeight(_px(60))
        self._mode_btn.setMinimumWidth(_px(80))
        self._mode_btn.setStyleSheet(_edit_btn_style(False))
        self._mode_btn.clicked.connect(self._toggle_edit)
        left_hl.addWidget(self._mode_btn)

        left_hl.addStretch()   # push buttons to the left edge

        grid.addWidget(left, 0, 0, A.AlignVCenter | A.AlignLeft)

        # ---- Centre: cam selector ----
        self._cam_btns_widget = self._build_cam_selector()
        grid.addWidget(self._cam_btns_widget, 0, 1, A.AlignVCenter | A.AlignHCenter)

        # ---- Right: how things stand with the hub, Clear, SET ----
        right = QWidget()
        right_hl = QHBoxLayout(right)
        right_hl.setContentsMargins(_px(0), _px(0), _px(0), _px(0))
        right_hl.setSpacing(_px(6))

        self._conn_label = self._message_label()
        self._conn_label.setText("Not connected")
        right_hl.addWidget(self._conn_label, 1)

        self._clear_mode_btn = QPushButton("Clear")
        self._clear_mode_btn.setFixedHeight(_px(60))
        self._clear_mode_btn.setStyleSheet(_clear_mode_btn_style(False))
        self._clear_mode_btn.clicked.connect(self._toggle_clear_mode)
        right_hl.addWidget(self._clear_mode_btn)

        self._set_btn = QPushButton("SET")
        self._set_btn.setFixedHeight(_px(60))
        self._set_btn.setStyleSheet(_set_btn_style(False))
        self._set_btn.clicked.connect(self._on_set_btn)
        right_hl.addWidget(self._set_btn)

        grid.addWidget(right, 0, 2, A.AlignVCenter)

        return container

    def _message_label(self) -> FitLabel:
        """For what the app has to say, on the left of the last buttons in a bar."""
        label = FitLabel("#B0BEC5", most=_px(19), loud=_px(24), least=_px(10),
                         room=_px(125), high=_px(60))
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        label.setContentsMargins(_px(10), 0, _px(12), 0)
        return label

    def _build_cam_selector(self) -> QWidget:
        w  = QWidget()
        hl = QHBoxLayout(w)
        hl.setContentsMargins(_px(0), _px(0), _px(0), _px(0))
        hl.setSpacing(_px(4))
        # By camera number, those shown here.
        self._cam_btns: dict[int, QPushButton] = {}
        self._cam_containers: dict[int, _CamBtnContainer] = {}
        self._fill_cam_selector(hl)
        return w

    def _fill_cam_selector(self, hl) -> None:
        """A button for each camera this PC shows, in the order of the rows."""
        for old in self._cam_containers.values():
            hl.removeWidget(old)
            old.hide()
            old.deleteLater()
        self._cam_btns.clear()
        self._cam_containers.clear()
        for mid in self._config.cams:
            btn = CamButton(can_hold=lambda mid=mid: self._shows_camera(mid))
            btn.setFixedHeight(_px(60))
            btn.setMinimumWidth(_px(150))
            btn.clicked.connect(self._make_cam_select(mid))
            btn.held.connect(lambda btn=btn, mid=mid: self._home_panel.open_under(btn, mid))
            self._cam_btns[mid] = btn
            container = _CamBtnContainer(btn)
            self._cam_containers[mid] = container
            hl.addWidget(container)
            container.set_connected(self._mm.state(mid).connected)
            self._update_run_cam_btn(mid)

    def cam_selector_rects(self) -> list[QRect]:
        """The camera buttons as they sit on the screen, in order.  For a
        dialog that repeats this row directly under it (Camera Control —
        Advanced) to take the same sizes and line itself up."""
        return [QRect(b.mapToGlobal(QPoint(0, 0)), b.size())
                for b in self._cam_btns.values()]

    def _build_bottom_bar(self) -> QWidget:
        # Three-column grid so Run is always perfectly centred.
        container = QWidget()
        grid = QGridLayout(container)
        grid.setContentsMargins(_px(4), _px(4), 0, 0)
        grid.setSpacing(0)           # not _px(0): that is 1
        grid.setColumnStretch(0, 1)  # left
        grid.setColumnStretch(1, 0)  # centre — Run button
        grid.setColumnStretch(2, 1)  # right
        # And a strip on the right and below, up to the edges of the window: the E-STOP's.
        beyond = _px(4) + _px(6)
        self._estop_btn = EStopButton(beyond=beyond)
        high = self._estop_btn.minimumHeight() - beyond
        grid.setColumnMinimumWidth(3, beyond)
        grid.setRowMinimumHeight(0, high)
        grid.setRowMinimumHeight(1, beyond)

        A = Qt.AlignmentFlag

        # ---- Left: Config / CC / CV Track, where this PC is, Stop Tracking ----
        left = QWidget()
        left_hl = QHBoxLayout(left)
        left_hl.setContentsMargins(_px(0), _px(0), _px(0), _px(0))
        left_hl.setSpacing(_px(6))

        for label, handler in [
            ("⚙  Config",   self._open_config),
            ("◎  CC",       self._open_camera_control),
            ("◉  CV Track", self._open_cv),
        ]:
            btn = QPushButton(label)
            btn.setFixedHeight(_px(60))
            btn.setStyleSheet(_action_btn_style())
            btn.clicked.connect(handler)
            left_hl.addWidget(btn)

        # Where this PC is.  Empty while the hub knows of one location only.
        self._place_label = QLabel(self._config.location_name)
        self._place_label.setTextFormat(Qt.TextFormat.PlainText)
        self._place_label.setStyleSheet(_qss("color:#90A4AE; font-size:20px; padding:0 8px;"))
        left_hl.addWidget(self._place_label)

        # Stop Tracking — hidden until CV tracking is active
        self._stop_track_btn = QPushButton("■  Stop Tracking")
        self._stop_track_btn.setFixedHeight(_px(60))
        self._stop_track_btn.setStyleSheet(_qss("""
            QPushButton {
                background: #B71C1C; color: white; font-size: 14px;
                border: none; border-radius: 8px; padding: 0 16px;
            }
            QPushButton:pressed { background: #7F0000; }
        """))
        self._stop_track_btn.setVisible(False)
        self._stop_track_btn.clicked.connect(self._on_stop_tracking)
        left_hl.addWidget(self._stop_track_btn)

        left_hl.addStretch()

        grid.addWidget(left, 0, 0, A.AlignVCenter | A.AlignLeft)

        # ---- Centre: Run ----
        self._run_mode_btn = QPushButton("▶  Run")
        self._run_mode_btn.setFixedHeight(_px(60))
        self._run_mode_btn.setMinimumWidth(_px(120))
        self._run_mode_btn.setStyleSheet(_run_btn_style(False))
        self._run_mode_btn.clicked.connect(self._toggle_run_mode)
        grid.addWidget(self._run_mode_btn, 0, 1, A.AlignVCenter | A.AlignHCenter)

        # ---- Right: the E-STOP, no other button near it.  What the app has to say is
        # beside it: that is where one looks when an E-STOP could not be sent.
        right = QWidget()
        right_gl = QGridLayout(right)
        right_gl.setContentsMargins(0, 0, 0, 0)
        right_gl.setHorizontalSpacing(_px(6))
        right_gl.setVerticalSpacing(0)
        right_gl.setRowMinimumHeight(0, high)
        right_gl.setRowMinimumHeight(1, beyond)
        right_gl.setColumnStretch(0, 1)
        self._status_label = self._message_label()
        right_gl.addWidget(self._status_label, 0, 0)
        right_gl.addWidget(self._estop_btn, 0, 1, 2, 1)
        self._estop_guard = EStopGuard(self._estop_btn, self)

        grid.addWidget(right, 0, 2, 2, 2)

        return container

    # ------------------------------------------------------------------
    # Connect signals
    # ------------------------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_nudge_overlay") and self._nudge_overlay.isVisible():
            self._nudge_overlay._centre_on_parent()
        if hasattr(self, "_home_panel"):
            self._home_panel.hide()                   # the button it hangs from has moved

    def _connect_signals(self) -> None:
        self._estop_btn.pressed.connect(self._on_estop)

        self._pair_conflict_box = None   # open pairing-conflict QMessageBox, or None
        self._mm.mount_status_updated.connect(self._on_status_updated)
        self._mm.mount_connected.connect(self._on_mount_connected)
        self._mm.mount_disconnected.connect(self._on_mount_disconnected)
        # The bridge was connected far earlier in this constructor, so mounts
        # heard before this line had their presence emitted with nothing
        # listening.  Ask for it again now that there is.  Deferred to the event
        # loop because the handlers touch widgets this constructor has not built
        # yet.
        QTimer.singleShot(0, self._mm.resync_presence)
        self._mm.limits_found.connect(self._on_limits_found)
        self._mm.home_complete.connect(self._on_home_complete)
        self._mm.ref_confirmed.connect(self._on_ref_confirmed)
        self._mm.state_report_received.connect(self._on_state_report)
        self._mm.pair_conflict.connect(self._on_pair_conflict)
        self._mm.not_sent.connect(self._on_not_sent)
        self._mm.on_air_changed.connect(self._show_on_air)
        self._here.changed.connect(self._on_place_changed)

        self._hub_trouble_said = ""          # what the label says is wrong with the hub
        self._not_sent_said = ""             # and the status line, of what was pressed
        self._estop_lost = False             # an E-STOP too, and it may have reached nobody
        self._hub_timer = QTimer(self)
        self._hub_timer.timeout.connect(self._watch_hub)
        self._hub_timer.start(1000)

        self._grid.recall_requested.connect(self._on_recall)
        self._grid.store_requested.connect(self._on_store)
        self._grid.clear_requested.connect(self._on_clear)
        self._grid.label_edited.connect(self._on_label_edited)
        self._grid.pt_preset_changed.connect(self._on_pt_preset)
        self._grid.sl_preset_changed.connect(self._on_sl_preset)
        self._grid.calibrate_subject_requested.connect(self._on_calibrate_subject)
        self._grid.look_at_subject_selected.connect(self._on_look_at_subject_selected)
        self._grid.slider_jog_started.connect(self._on_slider_jog_start)
        self._grid.slider_jog_stopped.connect(self._on_slider_jog_stop)
        self._grid.focus_requested.connect(self._mm.send_cam_autofocus)
        self._nudge_overlay.focus_requested.connect(self._mm.send_cam_autofocus)

        # The focus crosshairs follow each camera's link.  It rides on the 10 s
        # health, so a 2 s poll is plenty — Camera Control's own cadence.
        self._cam_link_timer = QTimer(self)
        self._cam_link_timer.timeout.connect(self._refresh_cam_links)
        self._cam_link_timer.start(2000)

        # v2 — subject/calib signals from mount manager
        self._mm.subject_list_received.connect(self._on_subjects_updated)
        self._mm.calib_prompt_received.connect(self._on_calib_prompt)
        self._mm.nack_received.connect(self._on_nack)
        self._mm.config_report_received.connect(self._on_config_report)
        self._mm.look_at_status_updated.connect(self._on_look_at_status_from_mount)

        # Track the open calibration popup per mount (mount_id → QDialog or None)
        self._calib_popups: dict[int, QDialog] = {}

        # Active look-at subject per mount (-1 = none selected)
        self._active_la_subject: dict[int, int] = {m: -1 for m in ALL_CAMS}

        # Arrow-button visual state tracking for look-at mounts.
        # Mirrors PositionGrid._la_arrow_state so STATUS logic can read it without
        # accessing private grid members.
        self._la_arrow: dict[int, "str | None"] = {m: None for m in ALL_CAMS}

        # Initial camera selection
        self._select_mount(self._first_cam())

    # ------------------------------------------------------------------
    # Edit / SET mode logic
    # ------------------------------------------------------------------
    # Look-at arrow state helper
    # ------------------------------------------------------------------

    def _set_la_arrow(self, mount_id: int, state: "str | None") -> None:
        """Set the ◀/▶ border state in both the tracking dict and the grid."""
        self._la_arrow[mount_id] = state
        self._grid.set_la_arrow_state(mount_id, state)

    # ------------------------------------------------------------------

    def _toggle_edit(self) -> None:
        """Edit button: toggle label-edit mode (RED when active)."""
        self._edit_active = not self._edit_active
        self._mode_btn.setStyleSheet(_edit_btn_style(self._edit_active))

        if self._edit_active:
            # Edit always wins — disarm any competing mode so the grid reliably
            # lands in MODE_LABEL_EDIT.  _disarm_set / _exit_clear_mode both
            # read _edit_active (now True) and set status + grid mode correctly.
            if self._set_armed:
                self._disarm_set()
            elif self._clear_mode:
                self._exit_clear_mode()
            else:
                self._status_label.setText(
                    "EDIT — tap a position button to rename it")
                self._mode = MODE_LABEL_EDIT
                self._grid.set_mode(MODE_LABEL_EDIT)
        else:
            self._status_label.setText("")
            self._mode = MODE_MOVE
            self._grid.set_mode(MODE_MOVE)

    def _on_set_btn(self) -> None:
        """SET button: arm one-shot position-store.  Click again to disarm."""
        if self._set_armed:
            self._disarm_set()
        else:
            # Exit clear mode if active so modes don't overlap
            if self._clear_mode:
                self._exit_clear_mode()
            self._set_armed = True
            self._set_btn.setStyleSheet(_set_btn_style(True))
            self._status_label.setText("SET — tap a position button to store")
            self._mode = MODE_SET
            self._grid.set_mode(MODE_SET)

    def _disarm_set(self) -> None:
        self._set_armed = False
        self._set_btn.setStyleSheet(_set_btn_style(False))
        self._status_label.setText(
            "EDIT — tap a position button to rename it"
            if self._edit_active else "")
        self._mode = MODE_LABEL_EDIT if self._edit_active else MODE_MOVE
        self._grid.set_mode(self._mode)

    def _toggle_nudge(self) -> None:
        """Show or hide the nudge overlay for the active mount."""
        if self._nudge_overlay.isVisible():
            self._nudge_overlay.hide()
            self._move_btn.setStyleSheet(_move_btn_style(False))
        elif self._active_mount:
            self._nudge_overlay.show_for(
                mount_id=self._active_mount,
                pan_spd=NudgeOverlay.PAN_STEPS_PER_DEG,
                tilt_spd=NudgeOverlay.TILT_STEPS_PER_DEG,
                slider_spmm=NudgeOverlay.SLIDER_STEPS_PER_MM,
            )
            self._move_btn.setStyleSheet(_move_btn_style(True))

    def _on_nudge_closed(self) -> None:
        self._move_btn.setStyleSheet(_move_btn_style(False))

    # ------------------------------------------------------------------
    # Run sequence
    # ------------------------------------------------------------------

    def _toggle_run_mode(self) -> None:
        """Toggle the global run mode on/off."""
        self._run_mode = not self._run_mode
        if self._run_mode:
            if self._set_armed:         # SET and Run can't coexist
                self._disarm_set()
            self._run_mode_btn.setStyleSheet(_run_btn_style(True))
            for mid, btn in self._cam_btns.items():
                btn.setText("▶  Run")
                btn.setStyleSheet(_cam_btn_style(mid, mid == self._active_mount))
        else:
            # Exit run mode — leave active runs running; restore each button
            # individually (_update_run_cam_btn shows amber "■ Stop" if still active)
            self._run_mode_btn.setStyleSheet(_run_btn_style(False))
            for mid in self._cam_btns:
                self._update_run_cam_btn(mid)

    def _toggle_cam_run(self, mount_id: int) -> None:
        """Start or stop the run sequence for one camera."""
        if self._run_states[mount_id]['active']:
            self._stop_run(mount_id)
        else:
            self._start_run(mount_id)

    def _start_run(self, mount_id: int) -> None:
        if self._no_hub(mount_id, "START_RUN"):
            return
        if self._config.mount(mount_id).look_at_mode:
            self._start_look_at_run(mount_id)
            return
        st    = self._mm.state(mount_id)
        slots = [s for s in range(10) if st.slot_occupied_mask & (1 << s)]
        if len(slots) < 2:
            self._say_result(mount_id, f"Camera {mount_id}: need 2+ saved positions "
                                       "to start a run sequence.")
            return
        if st.run_flags is not None:
            # The mount runs it (CMD_START_RUN, shared/pos_run.h), so it keeps
            # going whatever happens to this app.  Nothing is set here: the
            # button waits for the mount's STATUS to say the run is going.
            self._mm.send_start_run(mount_id)
            return
        # Bridge firmware from before mount-owned runs: drive it from here.
        rs = self._run_states[mount_id]
        rs['active']      = True
        rs['slots']       = slots
        rs['target_idx']  = 0
        rs['goto_ignore'] = 3    # skip first 3 STATUS ticks to let goto arrive
        self._mm.send_goto_slot(mount_id, slots[0],
                                self._grid.get_pt_preset(mount_id),
                                self._mm.state(mount_id).active_sl_preset)
        self._update_run_cam_btn(mount_id)

    def _start_look_at_run(self, mount_id: int) -> None:
        """Run mode for look-at mounts: bounce slider end-to-end indefinitely."""
        # Use the currently selected subject; fall back to the first valid one.
        subj = self._active_la_subject.get(mount_id, -1)
        if subj < 0:
            st = self._mm.state(mount_id)
            for i, s in enumerate(st.subjects if st else []):
                if s is not None and s.valid:
                    subj = i
                    break
        if subj < 0:
            self._say_result(mount_id, f"Camera {mount_id}: select a subject before "
                                       "starting look-at run.")
            return
        rs = self._run_states[mount_id]
        rs['la_dir']  = 0        # start toward min limit
        rs['la_subj'] = subj
        rs['slots']   = []       # not used in look-at mode
        # repeat=True hands the whole ping-pong to the mount.  The app no longer
        # watches for a leg ending and sends the next one — that round trip was
        # the run's single point of failure, and it is gone.
        self._mm.send_start_look_at_move(
            mount_id, subj, 0, self._grid.get_sl_preset(mount_id), repeat=True)
        if self._mm.state(mount_id).run_flags is None:
            # Older bridge firmware says nothing about its runs: assume it.
            # A newer one reports it in STATUS, and the button waits for that.
            rs['active'] = True
            self._update_run_cam_btn(mount_id)

    def _stop_run(self, mount_id: int) -> None:
        # The mount owns the run now, so Stop has to SAY so.  Clearing a local
        # flag was enough when this app drove each leg — stopping meant simply
        # not sending the next one — but a mount that ping-pongs by itself keeps
        # going until told, and would have carried on after the button was
        # pressed.
        #
        # A mount that reports its runs (STATUS byte [10]) takes STOP_RUN, and
        # says when it has stopped; the button follows that.  It no longer
        # takes a zero jog as Stop: this app sends one to announce every speed
        # change, which ended runs nobody meant to end — see pkt_stop_run.
        if self._mm.state(mount_id).run_flags is not None:
            self._mm.send_stop_run(mount_id)
            return
        # Older bridge firmware: a zero jog, which it reads as the operator
        # taking over — the only Stop it knows for its look-at run.
        self._mm.send_jog(mount_id, 0, 0, 0, 0)
        self._run_states[mount_id]['active'] = False
        self._update_run_cam_btn(mount_id)

    def _update_run_cam_btn(self, mount_id: int) -> None:
        """Refresh the camera button text/style to reflect current run state."""
        btn = self._cam_btns.get(mount_id)
        if btn is None:
            return                                    # not shown here
        if self._run_states[mount_id]['active']:
            btn.setText("■  Stop")
            btn.setStyleSheet(_run_cam_active_style(mount_id))
        elif self._run_mode:
            btn.setText("▶  Run")
            btn.setStyleSheet(_cam_btn_style(mount_id, mount_id == self._active_mount))
        else:
            btn.setText(self._config.mount_label(mount_id))
            btn.setStyleSheet(_cam_btn_style(mount_id, mount_id == self._active_mount))

    # ------------------------------------------------------------------
    # Camera selection
    # ------------------------------------------------------------------

    def _make_cam_select(self, mount_id: int):
        def handler():
            if self._clear_mode:
                self._clear_entire_bank(mount_id)
            elif self._run_mode:
                self._toggle_cam_run(mount_id)
            elif self._run_states[mount_id]['active']:
                # Camera is still running after exiting run mode — stop it
                self._stop_run(mount_id)
            elif self._edit_active:
                self._rename_cam(mount_id)
            else:
                self._picked = True
                self._select_mount(mount_id)
        return handler

    def _shows_camera(self, mount_id: int) -> bool:
        """Does this camera's button just stand for the camera?  In these modes a press on it
        runs, clears or renames something, or stops it."""
        return not (self._clear_mode or self._run_mode or self._edit_active
                    or self._run_states[mount_id]['active'])

    def _rename_cam(self, mount_id: int) -> None:
        current = self._config.mount_label(mount_id)
        # Touchscreen-only PC: get_text() shows the on-screen keyboard while the
        # dialog is up and closes it as soon as it commits (OK / Enter / Return).
        text, ok = virtual_keyboard.get_text(
            self, "Rename Camera",
            f"Label for Camera {mount_id}:",
            current
        )
        if ok:
            # To the hub, which gives it to every device — or, with hub firmware
            # from before names, to temp.json as it always was.  See NameSync.
            self._names.set_camera_name(mount_id, text)
            self._cam_btns[mount_id].setText(self._config.mount_label(mount_id))

    def _on_label_edited(self, mount_id: int, slot: int, label: str) -> None:
        # A position name was edited: to the hub, as a camera rename is.
        self._names.set_position_name(mount_id, slot, label)

    def _reload_names_ui(self) -> None:
        """Refresh every camera button + position button after names change —
        a Load here, or an edit on any other device, which the hub passes on.
        Through _update_run_cam_btn, because a name can now arrive in the middle
        of a run sequence, and must not overwrite "■ Stop" with it."""
        for mid in self._cam_btns:
            self._update_run_cam_btn(mid)
            for slot in range(10):
                self._grid.refresh_button(mid, slot)

    def _select_mount(self, mount_id: int) -> None:
        self._active_mount         = mount_id
        self._dispatcher.active_mount_id = mount_id
        self._grid.set_active_mount(mount_id)
        if mount_id:
            self._nudge_overlay.set_mount(mount_id)
        elif self._nudge_overlay.isVisible():
            self._toggle_nudge()                      # no camera, nothing to move
        for mid, btn in self._cam_btns.items():
            btn.setStyleSheet(_cam_btn_style(mid, mid == mount_id))

    def _first_cam(self, usable=lambda mid: True) -> int:
        """The uppermost camera shown here that is, or 0."""
        return next((mid for mid in self._config.cams if usable(mid)), 0)

    # ------------------------------------------------------------------
    # Where this PC is
    # ------------------------------------------------------------------

    def _on_place_changed(self) -> None:
        """Another location, or other cameras at this one: their rows and buttons, in
        place of the old.  SET, Clear and Run end: the next tap is on other cameras."""
        self._place_label.setText(self._config.location_name)
        cams = self._config.cams
        if self._rows_shown == self._config.rows and cams:
            return                                    # only its name
        if self._set_armed:
            self._disarm_set()
        if self._clear_mode:
            self._exit_clear_mode()
        if self._run_mode:
            self._toggle_run_mode()
        for name in ("_cc_dialog", "_cv_window"):     # made for the cameras there were
            window = getattr(self, name, None)
            if window:
                window.close()
        self._home_panel.hide()
        new = [mid for mid in cams if mid not in self._cam_btns]
        self._show_rows()
        self._fill_cam_selector(self._cam_btns_widget.layout())
        self._names.show(cams)
        self._reload_names_ui()
        if self._active_mount in cams:
            self._select_mount(self._active_mount)    # on its new button
        else:
            # Not one that somebody picked for here.
            self._picked = False
            self._select_mount(self._first_cam(lambda mid: self._mm.state(mid).connected)
                               or self._first_cam())
        self._refresh_cam_links()
        self._show_on_air()
        self._say_link(f"Hub: {self._hub_name()}", "#4CAF50")     # and nothing of a camera left behind
        for mid in new:
            if self._mm.state(mid).connected:
                self._mm.send_get_config(mid)         # as when it connects

    def _show_rows(self) -> None:
        self._rows_shown = list(self._config.rows)
        self._grid.show_rows(self._rows_shown, (
            "The hub has no such location any more.\n"
            "Config > Mounts is where to say where this PC is."
            if self._here.gone else
            "No cameras here yet.\n"
            "Config > Mounts is where to say which ones there are."))

    # ------------------------------------------------------------------
    # Clear mode
    # ------------------------------------------------------------------

    def _toggle_clear_mode(self) -> None:
        if self._clear_mode:
            self._exit_clear_mode()
        else:
            # Don't allow clear mode to overlap with run mode
            if self._run_mode:
                return
            if self._set_armed:
                self._disarm_set()
            self._clear_mode = True
            self._grid.set_mode(MODE_CLEAR)
            self._clear_mode_btn.setStyleSheet(_clear_mode_btn_style(True))
            self._status_label.setText(
                "CLEAR")
            # Switch cam buttons to orange "Clear" style
            for mid, btn in self._cam_btns.items():
                btn.setText("Clear")
                btn.setStyleSheet(_clear_cam_btn_style(mid))

    def _exit_clear_mode(self) -> None:
        """Exit clear mode without executing any further deletions."""
        self._clear_mode = False
        self._grid.reset_clear_selection()
        self._grid.set_mode(MODE_LABEL_EDIT if self._edit_active else MODE_MOVE)
        self._clear_mode_btn.setStyleSheet(_clear_mode_btn_style(False))
        self._status_label.setText(
            "EDIT — tap a position button to rename it"
            if self._edit_active else "")
        # Restore cam button labels and styles
        for mid in self._cam_btns:
            self._update_run_cam_btn(mid)

    def _clear_entire_bank(self, mount_id: int) -> None:
        """Called when a Cam button is pressed while clear mode is active."""
        if self._no_hub(mount_id, "CLEAR_POS, every position", self._exit_clear_mode):
            return
        st = self._mm.state(mount_id)
        for slot in range(10):
            if st.slot_occupied_mask & (1 << slot):
                self._mm.send_clear_pos(mount_id, slot)
        # All ten names go, stored or not — the hub drops a name when it sees
        # its position cleared, but only for the positions cleared above.
        self._names.clear_positions(mount_id, range(10))
        self._exit_clear_mode()

    # ------------------------------------------------------------------
    # Store (Edit mode)
    # ------------------------------------------------------------------

    @pyqtSlot(int, int)
    def _on_store(self, mount_id: int, slot: int) -> None:
        st = self._mm.state(mount_id)
        if not st.connected:
            self._say_result(mount_id, f"Cannot store — Camera {mount_id} is not connected")
            return

        # Coordinates are stored on the Teensy via CMD_STORE_POS.
        # The slot border is NOT updated optimistically — the PC app only
        # reflects what the mount reports via STATUS packets (~100 ms later).
        # This keeps the PC app view consistent with the hub display and web app.
        if self._no_hub(mount_id, f"STORE_POS, position {slot + 1}", self._disarm_set):
            return
        self._mm.send_store_pos(mount_id, slot)
        self._status_label.setText(
            f"Stored: Camera {mount_id} → Position {slot + 1}")

        # Auto-disarm SET mode after one store
        if self._set_armed:
            self._disarm_set()

    @pyqtSlot(int, int)
    def _on_clear(self, mount_id: int, slot: int) -> None:
        look_at = self._config.mount(mount_id).look_at_mode
        if self._no_hub(mount_id, f"DELETE_SUBJECT, subject {slot + 1}" if look_at
                        else f"CLEAR_POS, position {slot + 1}"):
            return
        if look_at:
            # In look-at mode 'slot' is a subject_id — delete the subject.
            self._mm.send_delete_subject(mount_id, slot)
            self._grid.mark_subject_deleted(mount_id, slot)
            # Clear main-window active-subject state so the next LOOK_AT_STATUS
            # is processed correctly and doesn't re-highlight a deleted subject.
            if self._active_la_subject.get(mount_id) == slot:
                self._active_la_subject[mount_id] = -1
        else:
            self._mm.send_clear_pos(mount_id, slot)
            self._store.clear_slots(mount_id, {slot})
            # Don't optimistically clear the border — wait for the STATUS echo
            # so the PC app stays in sync with the hub display and web app.

    # ------------------------------------------------------------------
    # Recall (Move mode)
    # ------------------------------------------------------------------

    @pyqtSlot(int, int)
    def _on_recall(self, mount_id: int, slot: int) -> None:
        st = self._mm.state(mount_id)
        if (not st.slot_occupied_mask & (1 << slot)
                or self._no_hub(mount_id, f"GOTO_SLOT, position {slot + 1}")):
            return
        pt_preset = self._grid.get_pt_preset(mount_id)
        sl_preset = self._mm.state(mount_id).active_sl_preset

        # If CV tracking is active on this mount, only move the slider —
        # pan/tilt are under CV tracking control.
        cv = getattr(self, "_cv_window", None)
        if cv and cv.tracking_mount_id == mount_id:
            axis_mask = 0x04   # slider only
        else:
            axis_mask = 0x0F   # all axes (normal)

        self._mm.send_goto_slot(mount_id, slot, pt_preset, sl_preset, axis_mask)
        # Start flashing immediately — don't wait for the Teensy STATUS round-trip
        # (~100 ms).  The STATUS-driven path in _on_status_updated keeps the flash
        # alive and clears it automatically when target_slot returns to 0xFF.
        self._grid.set_target_slot(mount_id, slot)

    # ------------------------------------------------------------------
    # Speed preset handlers
    # ------------------------------------------------------------------

    @pyqtSlot(int, int)
    def _on_pt_preset(self, mount_id: int, preset: int) -> None:
        self._dispatcher.set_pt_preset(mount_id, preset)

    @pyqtSlot(int, int)
    def _on_sl_preset(self, mount_id: int, preset: int) -> None:
        self._dispatcher.set_sz_preset(mount_id, preset)

    # ------------------------------------------------------------------
    # Mount manager signal handlers
    # ------------------------------------------------------------------

    @pyqtSlot(int)
    def _on_state_report(self, mount_id: int) -> None:
        st = self._mm.state(mount_id)
        self._grid.update_slot_masks(mount_id, st.slot_occupied_mask, st.slot_at_mask)

        # Sync preset dials and dispatcher to what the mount actually has active.
        # Do this via sync_preset_from_mount (not set_pt/sl_preset) so we don't
        # send CMD_SET_ACTIVE_PRESET back — the mount already has the right value.
        pt = st.active_pt_preset
        sl = st.active_sl_preset
        if 1 <= pt <= 4:
            self._grid.set_pt_preset(mount_id, pt)
        if 1 <= sl <= 4:
            self._grid.set_sl_preset(mount_id, sl)
        if 1 <= pt <= 4 and 1 <= sl <= 4:
            self._dispatcher.sync_preset_from_mount(mount_id, pt, sl)

    def _on_pair_conflict(self, conflict) -> None:
        """A device is claiming a camera number already bound to another mount.
        Show a Replace/Ignore prompt — like the hub display and web app — so
        pairing can be resolved from the PC with no console.  cam 0 = the hub
        cleared the conflict (device left, or it was resolved elsewhere)."""
        cam = conflict.cam
        if cam not in ALL_CAMS:
            if self._pair_conflict_box is not None:
                self._pair_conflict_box.done(0)   # dismiss the open prompt
            return
        if self._pair_conflict_box is not None:
            return                                # a prompt is already showing

        def mac(b: bytes) -> str:
            return ":".join(f"{x:02x}" for x in b)
        box = message_box(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Pairing conflict")
        box.setText(
            f"A new device {mac(conflict.new_mac)} is claiming CAM {cam}"
            + (f",\ncurrently paired to {mac(conflict.old_mac)}."
               if any(conflict.old_mac) else "."))
        box.setInformativeText("Replace binds the new device to this camera; "
                               "Ignore keeps the current one.")
        replace_btn = box.addButton("Replace", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Ignore", QMessageBox.ButtonRole.RejectRole)
        self._pair_conflict_box = box
        box.exec()
        self._pair_conflict_box = None
        if box.clickedButton() is replace_btn:
            self._mm.send_pair_decide(cam, True, conflict.new_mac)     # set
        elif box.clickedButton() is not None:
            self._mm.send_pair_decide(cam, False, conflict.new_mac)    # ignore

    @pyqtSlot(int)
    def _on_status_updated(self, mount_id: int) -> None:
        st = self._mm.state(mount_id)
        self._grid.update_slot_masks(mount_id, st.slot_occupied_mask, st.slot_at_mask)

        # target_slot comes directly from the Teensy STATUS packet (0xFF = none).
        # All connected clients receive the same value, so flashing is synchronised
        # across PC, phone, and any other WS client automatically.
        target = st.target_slot if st.target_slot != 0xFF else None
        self._grid.set_target_slot(mount_id, target)

        # Sync preset dials whenever the mount reports a different active preset.
        # STATUS packets arrive every 100ms and already carry active_pt/sl_preset,
        # so this catches the initial connect and any changes made from another
        # control surface without needing to wait for a STATE_REPORT.
        # sync_preset_from_mount is only called when something actually changes,
        # avoiding hub-announce spam on every tick.
        pt = st.active_pt_preset
        sl = st.active_sl_preset
        if (1 <= pt <= 4 and pt != self._grid.get_pt_preset(mount_id)) or \
           (1 <= sl <= 4 and sl != self._grid.get_sl_preset(mount_id)):
            if 1 <= pt <= 4:
                self._grid.set_pt_preset(mount_id, pt)
            if 1 <= sl <= 4:
                self._grid.set_sl_preset(mount_id, sl)
            self._dispatcher.sync_preset_from_mount(mount_id, pt, sl)

        # ---- Active look-at subject (byte [9] of STATUS) ----
        # Sync on every STATUS so late-connecting devices immediately show
        # which subject is selected without waiting for a move to start.
        if st.look_at_mode and st.has_slider:
            new_subj = st.active_subject_id if st.active_subject_id <= 7 else -1
            if self._active_la_subject.get(mount_id) != new_subj:
                self._active_la_subject[mount_id] = new_subj
                self._grid.set_active_la_subject(mount_id, new_subj)

        # ---- Look-at arrow button state (◀/▶ flash/green/grey) ----
        #
        # Driven by target_slot, which the MOUNT sets when a look-at move
        # actually starts and clears when the controller releases the axes
        # (arrival, E-stop or abort alike).  See TARGET_SLOT_* in protocol.py.
        #
        # This used to come from CMD_LA_MOVE_DIR, injected by the hub as it
        # relayed the command — the hub's intent, not the mount's state, so a
        # command lost on the radio still flashed an arrow for a move that was
        # never running.  Reading the mount instead also removes the heuristics
        # that propped that up: a race window waiting for the Teensy to enter
        # LOOK_AT_MOVE, and an AT_MIN/AT_MAX flag fallback to guess direction.
        # The mount now states both facts outright.
        if st.look_at_mode and st.has_slider:
            cur_arrow = self._la_arrow[mount_id]
            # Green is no longer latched from "a move just finished". The mount
            # reports which end the slider is parked at in slot_at_mask bits 8
            # and 9 — the same mask that drives every other border — so the
            # arrow clears itself the moment the slider leaves the end, however
            # it was moved. Latching could only ever notice slides this app had
            # sent itself; one driven from the hub display or the web app left
            # the arrow green with the slider mid-rail.
            if st.target_slot == TARGET_SLOT_LA_MIN:
                self._set_la_arrow(mount_id, 'left_moving')
            elif st.target_slot == TARGET_SLOT_LA_MAX:
                self._set_la_arrow(mount_id, 'right_moving')
            elif st.slot_at_mask & (1 << SLOT_LA_LEFT_END):
                self._set_la_arrow(mount_id, 'left_done')
            elif st.slot_at_mask & (1 << SLOT_LA_RIGHT_END):
                self._set_la_arrow(mount_id, 'right_done')
            else:
                self._set_la_arrow(mount_id, None)

        # ---- Run sequence advancement ----
        rs = self._run_states[mount_id]
        if st.run_flags is not None:
            # The mount owns its runs (STATUS byte [10]): show what it reports
            # and advance nothing.  That is also how a run started on a phone
            # shows "■ Stop" here, and how one the mount ended — a jog, losing
            # the hub, a goto it could not make — stops showing it.
            running = bool(st.run_flags & (STATUS_RUN_POSITIONS | STATUS_RUN_LOOK_AT))
            if running != rs['active']:
                rs['active'] = running
                self._update_run_cam_btn(mount_id)
            return
        if not rs['active']:
            return

        # Look-at runs are advanced by _on_look_at_status_from_mount when the
        # slider reaches its limit (look_at_active goes False).  Only check for
        # joystick cancel here.
        if self._config.mount(mount_id).look_at_mode:
            if st.state == MountState.JOGGING:
                self._stop_run(mount_id)
            return

        # Rebuild the slot list if positions were added or cleared mid-run.
        current_slots = [s for s in range(10) if st.slot_occupied_mask & (1 << s)]
        if current_slots != rs['slots']:
            if len(current_slots) < 2:
                self._stop_run(mount_id)
                return
            rs['slots'] = current_slots
            if rs['target_idx'] >= len(rs['slots']):
                rs['target_idx']  = 0
                rs['goto_ignore'] = 3
                self._mm.send_goto_slot(mount_id, rs['slots'][0],
                                        self._grid.get_pt_preset(mount_id),
                                        self._mm.state(mount_id).active_sl_preset)
            return

        # Suppress checks for a few ticks after sending each goto so the
        # packet has time to reach the Teensy and the mount starts moving.
        if rs['goto_ignore'] > 0:
            rs['goto_ignore'] -= 1
            return

        # Joystick moved → cancel this camera's run.
        if st.state == MountState.JOGGING:
            self._stop_run(mount_id)
            return

        # Mount has arrived at the target slot → advance to the next one.
        target_slot = rs['slots'][rs['target_idx']]
        if st.slot_at_mask & (1 << target_slot):
            rs['target_idx']  = (rs['target_idx'] + 1) % len(rs['slots'])
            next_slot         = rs['slots'][rs['target_idx']]
            self._mm.send_goto_slot(mount_id, next_slot,
                                    self._grid.get_pt_preset(mount_id),
                                    self._mm.state(mount_id).active_sl_preset)
            rs['goto_ignore'] = 3

    @pyqtSlot(int)
    def _on_mount_connected(self, mount_id: int) -> None:
        self._watch_hub()
        shown = mount_id in self._cam_btns
        if shown:
            self._say_link(f"Cam {mount_id} connected")
            self._cam_containers[mount_id].set_connected(True)
        # Apply the slot masks from the STATUS packet that triggered this signal
        # *before* removing the overlay, so correct borders are visible immediately
        # rather than waiting for the next _on_status_updated call.
        st = self._mm.state(mount_id)
        self._grid.update_slot_masks(mount_id, st.slot_occupied_mask, st.slot_at_mask)
        # Remove the inactive overlays now that the mount is online.
        self._grid.set_mount_connected(mount_id, True)
        if not shown:
            return
        # Ask the camera for its current settings — _on_config_report will update
        # the grid and local config when the CONFIG_REPORT arrives.
        # If the camera has a slider, _on_config_report also fetches the subject list.
        self._mm.send_get_config(mount_id)

        # At startup, select the uppermost connected camera if the one that is
        # selected has not been on yet, and nobody picked it.  Otherwise it stays
        # selected while it is away: when the hub went and came back, the first camera
        # heard was selected, and the stick then drove that one (found 2026-12-24).
        if not self._picked and self._mm.state(self._active_mount).presence_since is None:
            self._select_mount(self._first_cam(lambda mid: self._mm.state(mid).connected))

        # Hub display preset will be updated once the STATE_REPORT arrives
        # (via _on_state_report → sync_preset_from_mount → send_preset_announce).

    @pyqtSlot(int)
    def _on_mount_disconnected(self, mount_id: int) -> None:
        self._watch_hub()
        if mount_id in self._cam_btns:
            # resync_presence() calls this at the start too, for all that are not on.
            if self._mm.state(mount_id).presence_since is not None:
                self._say_link(f"Cam {mount_id} disconnected", "#EF5350")
            self._cam_containers[mount_id].set_connected(False)
        # A run this app drives cannot go on without it; one the MOUNT owns
        # goes on, and stops itself if the mount loses its base.
        if (self._run_mode and self._run_states[mount_id]['active']
                and self._mm.state(mount_id).run_flags is None):
            self._stop_run(mount_id)

        # Zero slot masks immediately so all position borders go grey while the
        # mount is offline.  Labels (user-assigned names) live in PositionStore and
        # are NOT cleared — they survive any disconnect/reconnect cycle.  The real
        # masks are restored from STATUS / STATE_REPORT the moment the mount reconnects.
        self._grid.update_slot_masks(mount_id, 0, 0)

        # Clear any in-flight move flash — target_slot will be 0xFF once the
        # mount reconnects and sends STATUS again, but clear the grid immediately.
        self._grid.set_target_slot(mount_id, None)

        # Reset arrow state so stale yellow/green doesn't survive a reconnect.
        self._set_la_arrow(mount_id, None)

        # Zero speed dials so disconnected mounts are visually obvious.
        self._grid.set_mount_connected(mount_id, False)

    @pyqtSlot(int, int, int, int)
    def _on_limits_found(self, mount_id: int, axis: int,
                         min_steps: int, max_steps: int) -> None:
        mc = self._config.mount(mount_id)
        name = 'Slider' if axis == int(Axis.SLIDER) else 'Zoom'
        rep  = self._mm.state(mount_id).last_limit_find
        if min_steps == 0 and max_steps == 0:
            # The find (or a home) ended without knowing where the ends are, and
            # the mount cleared the axis's limits.  0/0 is "no limits" everywhere,
            # so record them as unknown rather than as a range from 0 to 0.
            if axis == int(Axis.SLIDER):
                mc.slider_min = mc.slider_max = None
            elif axis == int(Axis.ZOOM):
                mc.zoom_min = mc.zoom_max = None
            save_config(self._config)
            self._say_result(mount_id, f"Cam {mount_id} {name}: "
                                       f"{limit_find.no_limits_short(axis, rep)}")
            return
        if limit_find.result_of(rep, no_limits=False) == LIMIT_FIND_STOPPED:
            # Broken off in time: these are the limits it had.
            self._say_result(mount_id, f"Cam {mount_id} {name}: find stopped — "
                                       "the limits are as they were.")
            return
        if axis == int(Axis.SLIDER):
            mc.slider_min = min_steps
            mc.slider_max = max_steps
            # Millimetres, not steps. A step count is a number nobody can check
            # against the rail in front of them; "1438 mm of travel" is one you
            # can hold a tape measure to, and it is how the far-end margin and
            # the nudge steps are already expressed everywhere else.
            #
            # SLIDER_STEPS_PER_MM rather than a conversion of its own: it is the
            # number the Move panel already turns operator millimetres into
            # steps with, so the readout cannot disagree with the control.
            spmm = NudgeOverlay.SLIDER_STEPS_PER_MM
            detail = (f"{min_steps / spmm:.0f} → {max_steps / spmm:.0f} mm "
                      f"({(max_steps - min_steps) / spmm:.0f} mm of travel)")
        elif axis == int(Axis.ZOOM):
            mc.zoom_min = min_steps
            mc.zoom_max = max_steps
            # Zoom has no millimetres — it is a lens ring, not a rail.
            detail = f"{min_steps} → {max_steps} steps"
        else:
            detail = f"{min_steps} → {max_steps} steps"
        save_config(self._config)
        self._say_result(mount_id, f"Limits found — Cam {mount_id} {name}: {detail}")

    def _on_home_complete(self, mount_id: int, axis: int) -> None:
        # After one that failed too, and _on_limits_found has just said that.
        if self._mm.homed(mount_id, axis) == Homed.YES:
            name = 'Slider' if axis == int(Axis.SLIDER) else 'Zoom'
            self._say_result(mount_id, f"Cam {mount_id} {name}: homed")

    def _on_ref_confirmed(self, mount_id: int, _pan_deg: float, _tilt_deg: float) -> None:
        self._say_result(mount_id, f"Cam {mount_id}: reference set")

    RESULT_MS = 30_000            # how long it says how something went, or what is new

    def _say_result(self, mount_id: int, text: str) -> None:
        if mount_id in self._cam_btns:       # another location's is no news here
            self._status_label.say(text, for_ms=self.RESULT_MS)

    # ------------------------------------------------------------------
    # Action buttons
    # ------------------------------------------------------------------

    def _open_config(self) -> None:
        # Shown modeless with .show() rather than .exec(): a modal exec() loop
        # animates macOS out of the main window's fullscreen Space (the same
        # reason the CV window used .show()).  Result handled via the accepted
        # signal instead of exec()'s return value.
        if getattr(self, "_config_dlg", None):
            # raise_ only, for the same reason as the open path below: making
            # the window key would ask macOS to move the operator to it.
            self._config_dlg.raise_()
            return
        # Snapshot the connection settings so _on_config_accepted only tears
        # down + rebuilds the link if they actually changed — otherwise every
        # Config→OK blipped all mounts off/on (disconnect+reconnect), which is
        # both disruptive mid-show and the connected-only disturbance behind
        # the macOS fullscreen wobble.
        self._conn_snapshot = (self._config.bridge_mode, self._config.bridge_host,
                               self._config.bridge_tcp_port, self._config.bridge_port)
        dlg = ConfigDialog(self._config, self._mm, self._bridge, self._store, self,
                           name_sync=self._names, here=self._here)
        self._config_dlg = dlg
        dlg.names_changed.connect(self._reload_names_ui)
        # Shown exactly like the CV window (which floats correctly over macOS
        # fullscreen): plain modeless .show() + raise_, NO window modality.
        # WindowModal+.show() does NOT make a native sheet — it spawns a
        # separate window that lands on the desktop Space; Tool did the same.
        # The connection-dependent fullscreen wobble was the reconnect blip on
        # Config→OK, now fixed above (only reconnect if settings changed).
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.accepted.connect(self._on_config_accepted)
        dlg.finished.connect(lambda _: setattr(self, "_config_dlg", None))
        dlg.exit_requested.connect(self._on_exit)
        dlg.show()
        # raise_() ONLY — no activateWindow().  Making a window "key" at the
        # AppKit level is what asks macOS to bring the operator TO it, and with
        # the main window in a native-fullscreen Space that means being thrown
        # to the desktop.  The Sheet flag fixed WHERE the window goes; this is
        # what was still moving the user.  The CV window has always shown with
        # show()+raise_() and no activate, and has never had the problem —
        # this now matches it exactly.
        #
        # Deferred by one event-loop turn: run synchronously after show() the
        # raise is applied before the window manager has finished placing the
        # window, which is how it ended up behind everything else.
        QTimer.singleShot(0, dlg.raise_)

    # A mount goes on with these by itself.  (A jog it does not: that ends with the app.)
    _GOES_ON = (MountState.MOVING_TO_POS, MountState.LOOK_AT_PRE_AIM, MountState.LOOK_AT_MOVE,
                MountState.FINDING_LIMITS)

    def _on_exit(self) -> None:
        """Exit, in Config.  Closing the app stops no camera, so it says which one moves."""
        moving = []
        for mid in self._cam_btns:
            st = self._mm.state(mid)
            if st.connected and (st.run_flags or st.state in self._GOES_ON):
                moving.append(self._config.mount_label(mid))
        text = "Close the app?"
        if moving:
            who = " and ".join([", ".join(moving[:-1]), moving[-1]] if moving[1:] else moving)
            text += (f"\n\n{who} {'are' if moving[1:] else 'is'} moving. "
                     "Closing the app does not stop that.")
        if self._bridge.updater.busy:
            text += "\n\nAn update is being sent. Closing the app stops it."
        dlg = self._config_dlg
        if yes_or_no(dlg, "Exit", text):
            dlg.reject()
            self.close()

    def _on_config_accepted(self) -> None:
        conn_now = (self._config.bridge_mode, self._config.bridge_host,
                    self._config.bridge_tcp_port, self._config.bridge_port)
        # Only (re)connect if the connection settings changed, or we're not
        # currently connected.  An unconditional reconnect dropped every mount
        # on each Config→OK even when nothing about the link changed.
        if conn_now != getattr(self, "_conn_snapshot", None) or not self._bridge.connected:
            self._connect_bridge()
        self._grid.set_focus_buttons(self._config.focus_buttons)
        self._nudge_overlay.set_focus_button(self._config.focus_buttons)
        self._mm.set_log_moves(self._config.log_moves)
        for mid in ALL_CAMS:
            self._grid.set_has_slider(mid, self._config.mount(mid).has_slider)
            self._grid.set_look_at_mode(mid, self._config.mount(mid).look_at_mode)
            # Reset cached look-at selection so stale subjects don't persist.
            self._active_la_subject[mid] = -1

    def _refresh_cam_links(self) -> None:
        for mid in self._cam_btns:
            ready = (self._mm.state(mid).connected
                     and self._bridge.cam_ble_link(mid) is True)
            self._grid.set_cam_ready(mid, ready)
            self._nudge_overlay.set_cam_ready(mid, ready)

    def _open_camera_control(self) -> None:
        """Blackmagic camera control over each mount's BLE link.

        Modeless and remembered, like the CV window: pressing autofocus while
        watching the shot is the whole point, and a modal dialog would sit on
        top of the thing being focused.
        """
        from .dialogs.camera_control_dialog import CameraControlDialog
        if not self._cam_btns:
            return                                    # no camera to control
        if not getattr(self, "_cc_dialog", None):
            ids    = self._config.cams
            labels = {i: self._config.mount_label(i) for i in ids}
            self._cc_dialog = CameraControlDialog(ids, labels, self._mm,
                                                  self._bridge, self)
            self._cc_dialog.finished.connect(
                lambda _: setattr(self, "_cc_dialog", None))
        self._cc_dialog.show()
        self._cc_dialog.raise_()

    def _open_cv(self) -> None:
        """What CV Track needs is looked for before any of it is loaded: pip can only
        put it right then (cv/libraries.py)."""
        from cv import libraries
        ask = getattr(self, "_library_dialog", None)
        if ask is None and not libraries.in_use() and libraries.missing():
            from .dialogs.library_dialog import LibraryDialog
            ask = self._library_dialog = LibraryDialog(self)
            ask.open_cv.connect(self._show_cv)
            ask.destroyed.connect(lambda: setattr(self, "_library_dialog", None))
        if ask is not None:
            ask.show()
            ask.raise_()
        else:
            self._show_cv()

    def _show_cv(self) -> None:
        try:
            from .cv_window import CVWindow
        except ImportError as e:
            log.error("CV Track cannot open: %s", e)
            tell(self, "CV Track", f"CV Track cannot open on this computer: {e}")
            return
        # Store reference — local variable would be GC'd immediately after show()
        if not hasattr(self, "_cv_window") or not self._cv_window:
            mid = self._config.cv_mount_id
            if mid not in self._cam_btns:
                mid = self._first_cam()
            if not mid:
                return                                # no camera to track with
            self._cv_window = CVWindow(mid, self._mm, self._config, self)
            self._cv_window.destroyed.connect(lambda: setattr(self, "_cv_window", None))
            self._cv_window.tracking_changed.connect(self._on_cv_tracking_changed)
        self._cv_window.show()
        self._cv_window.raise_()

    def _on_cv_tracking_changed(self, mount_id: int, active: bool) -> None:
        """Show/hide the Stop Tracking button and update dispatcher when CV tracking changes."""
        self._stop_track_btn.setVisible(active)
        self._dispatcher.set_cv_tracking(mount_id, active)

    def _on_stop_tracking(self) -> None:
        """Stop Tracking button — stops CV tracking and hides itself."""
        cv = getattr(self, "_cv_window", None)
        if cv:
            cv.stop_tracking()
        self._stop_track_btn.setVisible(False)

    def _on_pan_tilt_taken(self, mount_id: int) -> None:
        """The joystick moved pan/tilt on the mount CV is tracking: the operator
        has the head now, so tracking stops — as pressing a subject stops it."""
        cv = getattr(self, "_cv_window", None)
        if cv and cv.tracking_mount_id == mount_id:
            cv.stop_tracking()

    # ------------------------------------------------------------------
    # Slider arrow jog (PositionGrid signals)
    # ------------------------------------------------------------------

    @pyqtSlot(int, int)
    def _on_slider_jog_start(self, mount_id: int, direction: int) -> None:
        """◀/▶ pressed — the grid sends this only in look-at mode, where those
        buttons are arrows and nothing else.  With a subject, a look-at move to
        that end, tracking it.  Without one, a slide: the slider runs to that
        end and pan/tilt stay with whoever has them — nobody, the joystick, or
        CV tracking."""
        # Arrow state comes from the mount's target_slot in _on_status()
        # back to all clients (including this one), so all devices stay in sync.
        # No local optimistic update needed — the round-trip is <10 ms over loopback.

        # direction: -1 = left = min limit (0), +1 = right = max limit (1)
        la_dir = 0 if direction < 0 else 1
        preset = self._grid.get_sl_preset(mount_id)
        subj = self._active_la_subject.get(mount_id, -1)
        if subj < 0:
            # No subject: a slide (the operator, 2026-10-15: "<> should work
            # without a subject selected").  A commanded move to the end of the
            # rail — never a jog.  A raw slider-jog fallback lived here until
            # 2026-08-19 and fired on every recall of slots 9 and 10, which are
            # the same QPushButtons: the slider set off at full speed for as
            # long as the button was held (0.5 -> 4.4 -> 0.5 mm inside one
            # press), and left the mount in a different state each time.  The
            # grid no longer sends this press outside look-at mode at all.
            self._mm.send_start_slide(mount_id, la_dir, preset)
            return
        self._mm.send_start_look_at_move(mount_id, subj, la_dir, preset)

    @pyqtSlot(int)
    def _on_slider_jog_stop(self, mount_id: int) -> None:
        """Arrow button released.  Nothing to stop: look-at moves and slides run
        to their natural end rather than being held like a jog, and with look-at
        off the press started nothing in the first place."""
        subj = self._active_la_subject.get(mount_id, -1)
        if subj < 0:
            # Nothing was started, so there is nothing to stop.  This used to
            # send a zero jog to halt the raw-jog fallback above; with that gone
            # it would be one pointless packet on every slot 9/10 recall.  Any
            # stray jog from elsewhere is stopped by the mount's own 500 ms jog
            # watchdog regardless.
            return

    @pyqtSlot(int, int)
    def _on_look_at_subject_selected(self, mount_id: int, slot: int) -> None:
        """Subject button pressed in MOVE mode — toggle look-at subject selection.

        If a look-at move is already running, also sends CMD_SWITCH_SUBJECT so
        the Teensy retargets pan/tilt immediately without stopping the slider.
        """
        if self._no_hub(mount_id, f"subject {slot + 1}"):
            return
        st = self._mm.state(mount_id)
        # Presence comes from the STATUS bitmask, which the mount re-broadcasts
        # every 100 ms, NOT from the cached SUBJECT_LIST.  That cache is a
        # one-shot reply to CMD_GET_SUBJECTS and nothing refills it once it is
        # dropped, so gating on it meant only the most recently calibrated
        # subject could be selected — every earlier one silently ignored the
        # click, with no send and no visible change.  ad80b8d moved the border
        # colour and the grid's own click test onto the bitmask; this second
        # gate was missed, so the button lit up correctly and still did nothing.
        # On a look-at mount those bits ARE the stored subjects (esp32_hub.ino:826).
        occupied = bool(st.slot_occupied_mask & (1 << slot)) if st else False
        if occupied:
            if self._active_la_subject.get(mount_id) == slot:
                # Tap again to deselect
                self._active_la_subject[mount_id] = -1
            else:
                self._active_la_subject[mount_id] = slot
                # The subject takes the head from CV tracking (the operator,
                # 2026-10-15).  Both steering pan/tilt would fight — every CV
                # jog drops the subject on the mount again — so tracking stops
                # first.  Its parting zero jog cannot drop the subject either
                # way round (a centred pan/tilt leaves a held subject alone),
                # and a slide under way carries on, now aimed at the subject.
                cv = getattr(self, "_cv_window", None)
                if cv and cv.tracking_mount_id == mount_id:
                    cv.stop_tracking(at_once=True)
                # Always send CMD_SWITCH_SUBJECT — the firmware handles both
                # states, so there is no need to gate on look_at_active (which
                # can be up to 100 ms stale).  Mid-move it retargets pan/tilt on
                # the next controller tick; when idle it calls aimAtSubject()
                # and swings pan/tilt onto the subject from where it is
                # (teensy41_mount.ino:1671-1690).  It is NOT a no-op when idle,
                # as this comment previously claimed.
                self._mm.send_switch_subject(mount_id, slot)
        self._grid.set_active_la_subject(mount_id, self._active_la_subject[mount_id])

    @pyqtSlot(int)
    def _on_look_at_status_from_mount(self, mount_id: int) -> None:
        """CMD_LOOK_AT_STATUS arrived from firmware (may originate from any device).

        Sync _active_la_subject and the PositionGrid border colours so the PC app
        stays in step with the web app and hub display when another device changes
        the selected subject.

        Also advances the look-at Run sequence: when look_at_active goes False the
        slider has reached its limit, so flip direction and fire the next move.
        """
        st = self._mm.state(mount_id)
        la = st.look_at_status if st else None
        if la is None:
            return
        new_subj = la.subject_id if la.subject_id <= 7 else -1
        if self._active_la_subject.get(mount_id) != new_subj:
            self._active_la_subject[mount_id] = new_subj
            self._grid.set_active_la_subject(mount_id, new_subj)

        # Run advancement used to live here: watch the telemetry, notice the leg
        # end, send the next leg back.  The mount owns that now — it flips
        # direction and starts the next leg itself the moment its Teensy says a
        # leg finished, with no round trip and nothing to lose in flight.
        #
        # This mattered beyond tidiness.  The "leg finished" notice is a single
        # packet the Teensy sends once; lose it and the run stalled for good,
        # waiting on an instruction that was never coming.  A decision made where
        # the information already is cannot be lost on the way to being made.
        #
        # Subject switching still works mid-run: SWITCH_SUBJECT reaches the mount
        # directly and the mount carries the new subject into its next leg.

    # ------------------------------------------------------------------
    # Subject calibration (PositionGrid signals + MountManager signals)
    # ------------------------------------------------------------------

    @pyqtSlot(int, int)
    def _on_calibrate_subject(self, mount_id: int, slot: int) -> None:
        """SET + subject button: the first aim at it is taken where the slider stands,
        and the slider sets off for the far end."""
        if (not self._config.mount(mount_id).has_slider
                or self._no_hub(mount_id, f"ADD_SUBJECT_START, subject {slot + 1}", self._disarm_set)):
            return
        name = f"Subj {slot + 1}"
        self._mm.send_add_subject_start(mount_id, slot, name)
        self._disarm_set()

        # One popup a mount.  The mount has just been told about this subject, so an
        # old one goes without a word to it: a Cancel would be taken for this one's.
        old = self._calib_popups.pop(mount_id, None)
        if old:
            old.dismiss()
        popup = _CalibPopup(mount_id, slot, name, self._mm, self)
        self._calib_popups[mount_id] = popup

        def forget(_result) -> None:
            if self._calib_popups.get(mount_id) is popup:
                del self._calib_popups[mount_id]
        popup.finished.connect(forget)
        popup.show()

    @pyqtSlot(int, object)
    def _on_calib_prompt(self, mount_id: int, step) -> None:
        popup = self._calib_popups.get(mount_id)
        if popup:
            popup.update_step(step)

    @pyqtSlot(int, int, int)
    def _on_nack(self, mount_id: int, _seq: int, error: int) -> None:
        popup = self._calib_popups.get(mount_id)
        if popup and error == NackError.NO_REF:
            popup.refused_no_ref()

    @pyqtSlot(int)
    def _on_subjects_updated(self, mount_id: int) -> None:
        st = self._mm.state(mount_id)
        self._grid.set_subjects(mount_id, st.subjects)

    @pyqtSlot(int, object)
    def _on_config_report(self, mount_id: int, cr) -> None:
        """Mount broadcast its saved config — sync local state and refresh the grid."""
        mc = self._config.mount(mount_id)
        mc.has_slider    = cr.has_slider
        mc.pan_invert    = cr.pan_invert
        mc.slider_invert = cr.slider_invert
        mc.zoom_invert   = cr.zoom_invert
        mc.lanc_zoom     = cr.lanc_zoom
        mc.look_at_mode  = cr.look_at_mode
        save_config(self._config)
        self._grid.set_has_slider(mount_id, cr.has_slider)
        # Invalidate our cached subject ONLY when the grid actually cleared its
        # own — set_look_at_mode() now reports that.  CONFIG_REPORT is not a
        # connect-time event: GET_CONFIG is polled every ~4 s, so resetting
        # unconditionally fought the operator, wiping the selection every few
        # seconds and letting the next STATUS re-assert whatever the MOUNT last
        # had, which is the most recently calibrated subject.  Without this
        # guard the two caches still diverge permanently on a real mode change,
        # because the STATUS sync only pushes to the grid on a CHANGE.
        if self._grid.set_look_at_mode(mount_id, cr.look_at_mode):
            self._active_la_subject[mount_id] = -1
        # Force a label refresh even if look_at_mode didn't change — covers the case
        # where refresh_button() was called during a disconnect/reconnect cycle and
        # overwrote ◄/► with "9"/"10" while _look_at_mode was already correct.
        self._grid.refresh_row(mount_id)
        if cr.has_slider:
            self._mm.send_get_subjects(mount_id)

    # ------------------------------------------------------------------
    # Bridge connection
    # ------------------------------------------------------------------

    def _connect_bridge(self) -> None:
        """Connect to the hub that is set in Config.  One that is not there is tried
        again and again: _on_bridge_reconnected tells when it is."""
        self._bridge.disconnect()
        self._bridge.on_reconnect(self._on_bridge_reconnected)
        cfg = self._config
        if cfg.bridge_mode == "tcp":
            self._hub_was_there = self._bridge.connect_tcp(cfg.bridge_host, cfg.bridge_tcp_port)
        else:
            self._hub_was_there = bool(cfg.bridge_port) and self._bridge.connect(cfg.bridge_port)
        self._hub_trouble_said = ""
        self._watch_hub()
        if not self._hub_trouble_said:
            self._hub_is_back()

    def _on_bridge_reconnected(self) -> None:
        """Called from the Bridge RX thread after a successful auto-reconnect.
        Updates the status label and asks all previously-seen mounts to resend
        their full state — the hub will forward CMD_GET_STATE to any mount that
        has recently been active, so the PC grid refreshes without a power cycle.
        """
        # UI update must happen on the Qt main thread
        QTimer.singleShot(0, self._on_bridge_reconnected_ui)

    def _hub_name(self) -> str:
        cfg = self._config
        return (f"{cfg.bridge_host}:{cfg.bridge_tcp_port}" if cfg.bridge_mode == "tcp"
                else cfg.bridge_port)

    NO_ANSWER_S = 3.0             # as long as a mount may be silent before it greys

    def _hub_trouble(self) -> str:
        """What keeps the window from talking to the hub, or ""."""
        if not self._bridge.connected:
            return (f"No hub at {self._hub_name()}, trying again" if self._hub_name()
                    else "No USB port chosen for the hub, see Config")
        # It reports on itself every second.  Over the network one that has lost its
        # power leaves the connection open, and a hub can hang.
        if self._bridge.no_answer_for() > self.NO_ANSWER_S:
            return f"No answer from the hub at {self._hub_name()}"
        return ""

    def _watch_hub(self) -> None:
        """Once a second, and as a mount greys: the label at the top says so when the
        hub is away.  Until 2026-12-24 it went on saying "Cam 1 connected"."""
        self._show_on_air()                    # too old to be true is a change as well
        trouble = self._hub_trouble()
        if trouble and trouble != self._hub_trouble_said:
            self._hub_trouble_said = trouble
            self._conn_label.say(trouble, "#EF5350")           # for as long as it is so
            if self._HUB_IS_BACK in self._not_sent_said:       # not any more
                self._unsay(self._not_sent_said)
        elif self._hub_trouble_said and not trouble:
            self._hub_is_back()

    def _show_on_air(self) -> None:
        """The red and green borders round the rows, from the switcher."""
        for mid in self._cam_btns:
            self._grid.set_on_air(mid, self._mm.on_air_of(mid))

    _HUB_IS_BACK = "The hub is back:\npress E-STOP again if needed"
    ESTOP_AGAIN_MS = 20_000       # how long it says that

    def _hub_is_back(self, how: str = "", colour: str = "#4CAF50") -> None:
        self._hub_trouble_said = ""
        self._say_link(f"Hub: {self._hub_name()}{how}", colour)
        if self._estop_lost:
            # It is not sent late: nobody is waiting for it by now.  So say what to do.
            self._estop_lost = False
            self._say_not_sent(self._HUB_IS_BACK, loud=True)
            QTimer.singleShot(self.ESTOP_AGAIN_MS,
                              lambda said=self._not_sent_said: self._unsay(said))
        elif self._HUB_IS_BACK not in self._not_sent_said:
            self._unsay(self._not_sent_said)

    def _say_link(self, text: str, colour: str = "") -> None:
        """What is new, at the top right.  It goes by itself: "Cam 1 connected" was still
        there days later.  What is wrong with the hub stays, and no news covers it: a
        camera can come on in the very moment in which the hub goes."""
        if not self._hub_trouble_said:
            self._conn_label.say(text, colour, for_ms=self.RESULT_MS)

    def _on_not_sent(self, estop: bool) -> None:
        if estop:
            self._estop_lost = True
            self._say_not_sent("E-STOP NOT SENT\nno connection to the hub", loud=True)
        elif not self._estop_lost:                    # that one matters more
            self._say_not_sent("Not sent: no connection to the hub")

    def _say_not_sent(self, text: str, loud: bool = False) -> None:
        self._not_sent_said = text
        self._status_label.say(text, "#EF5350", loud)

    def _unsay(self, said: str) -> None:
        """Take that message away, if it is still the one."""
        if said and said == self._not_sent_said:
            self._not_sent_said = ""
            if self._status_label.text() == said:
                self._status_label.setText("")

    def _no_hub(self, mount_id: int, what: str, end_mode=None) -> bool:
        """For a button that shows what it has started: without a hub it starts
        nothing, and says so instead.  `end_mode` ends SET or Clear, as that press does
        with a hub: left on, the next tap would store over a position."""
        if self._bridge.connected:
            return False
        if end_mode:
            end_mode()                         # empties the status line, so it goes first
        self._mm.refuse(mount_id, what)        # it is said by _on_not_sent
        return True

    def _on_estop(self) -> None:
        if not self._mm.send_e_stop():
            return                             # _on_not_sent says so
        self._estop_lost = bool(self._hub_trouble())
        if self._estop_lost:
            self._say_not_sent("E-STOP sent, but\nthe hub does not answer", loud=True)
        else:
            self._unsay(self._not_sent_said)

    def _on_bridge_reconnected_ui(self) -> None:
        if self._hub_was_there:
            self._hub_is_back(" (reconnected)", "#FFA726")
        else:
            self._hub_was_there = True
            self._hub_is_back()
        # Only re-query mounts that are actually present.  Querying absent mounts
        # produces GET_CONFIG commands that never ACK, which the bridge's wedge
        # detector then mistakes for a wedged link — causing an endless
        # reconnect loop when not every mount is on.
        present = [mid for mid in self._cam_btns if self._mm.state(mid).connected]
        log.info("Bridge auto-reconnected — requesting state from connected mounts: %s",
                 present or "none")
        for mid in present:
            self._mm.send_get_config(mid)


# ---------------------------------------------------------------------------
# Calibration popup — shown after SET + subject button
# ---------------------------------------------------------------------------

class _CalibPopup(QDialog):
    """
    Leads the operator through the aims at a subject.  It is not modal.

    The first is taken as it opens.  From then on the mount says what comes next, in
    CALIB_PROMPT packets:
      MOVING_TO_B  → "Slider moving to far end…"     (Set button disabled)
      WAIT_SET_B   → "Aim at subject and press Set"  (Set button enabled)
      SOLVED       → success label, closes by itself after 1.5 s
      ERROR        → error label, stays open for dismissal

    A mount that takes a third aim (since 2026-12-23) goes through the first two once
    more for it.  The subject is stored by then, and can be used: the other button says
    Skip instead of Cancel.

    Closed before it is done, by whatever button or key, it tells the mount, so that
    neither the mount nor any other client goes on waiting for an aim.

    The travel animation runs only while the slider is actually moving, and is
    removed — not parked — the moment it arrives.  This popup is small and the
    operator's next job is to aim the camera; a carriage still sitting in the
    middle of it is something to look at that has nothing left to say.
    """

    def __init__(self, mount_id: int, slot: int, subject_name: str,
                 mm, parent=None):
        super().__init__(parent)
        self._mm           = mm
        self._mount_id     = mount_id
        self._slot         = slot
        self._subject_name = subject_name
        self._can_set      = False
        self._begun        = False      # the mount has said something
        self._third        = False      # ...about the third aim
        self._over         = False      # and it waits for nothing any more

        self.setWindowTitle(f"Calibrate — {subject_name}")
        self.setMinimumWidth(_px(360))
        self.setWindowFlags(
            self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        vl = QVBoxLayout(self)
        vl.setSpacing(_px(12))
        vl.setContentsMargins(_px(16), _px(16), _px(16), _px(16))

        self._info = QLabel()
        self._info.setWordWrap(True)
        vl.addWidget(self._info)

        # The same carriage sketch Find Limits uses.  Both are "the mount is
        # moving and reports no position, please wait" — the one situation the
        # picture exists for.
        self._anim = SliderTravelAnim()
        vl.addWidget(self._anim)

        self._detail = QLabel()
        self._detail.setWordWrap(True)
        self._detail.setStyleSheet(_qss("color: #90A4AE; font-size: 11px;"))
        vl.addWidget(self._detail)

        btns = QDialogButtonBox()
        self._set_btn    = btns.addButton("Set",    QDialogButtonBox.ButtonRole.AcceptRole)
        self._cancel_btn = btns.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
        # Enter is Set, and nothing while there is nothing to set.
        self._set_btn.setDefault(True)
        self._cancel_btn.setAutoDefault(False)
        self._set_btn.clicked.connect(self._on_set)
        self._cancel_btn.clicked.connect(self.reject)
        vl.addWidget(btns)

        self._closing = QTimer(self)
        self._closing.setSingleShot(True)
        self._closing.timeout.connect(self.accept)

        # This popup opens because the slider has ALREADY started travelling to
        # the far end, so start moving rather than waiting for a MOVING_TO_B
        # that has in all likelihood already arrived.
        self._say("Slider moving to far end…", moving=True,
                  detail="First aim taken where the slider stood.")

    # ── what the mount says ─────────────────────────────────────────
    def update_step(self, step) -> None:
        """A CalibStep from this popup's mount."""
        if self._over:
            return
        prompt, moving = step.prompt, step.prompt == CalibPrompt.MOVING_TO_B
        # Somebody at another screen has begun to teach this mount another subject.
        if (self._third and not step.third and (moving or prompt == CalibPrompt.WAIT_SET_B)
                or step.solved and step.solved.slot != self._slot):
            self.dismiss()
            return
        name, begun, self._begun = self._subject_name, self._begun, True

        if step.third and not self._third:
            self._third = True
            self._cancel_btn.setText("Skip")

        if moving and step.third:
            where = "the other end" if step.at_end else "the middle"
            self._say(f"{name} is saved.\n\nSlider moving to {where} for one more aim…",
                      moving=True,
                      detail="It keeps the camera on the subject between the ends too, "
                             "even with Set Ref a little off. Skip does without.")

        elif moving:
            self._say("Slider moving to far end…", moving=True)

        elif prompt == CalibPrompt.WAIT_SET_B:
            self._say(f"Slider arrived.\n\nAim at  {name}  "
                      + ("once more, at the same spot,  then press Set." if step.third
                         else "then press Set."), "font-weight: bold;")
            self._can_set = True
            self._set_btn.setEnabled(True)

        elif prompt == CalibPrompt.SOLVED and step.solved and step.solved.third_left_out:
            self._end(f"{name} is saved from the first two aims.\n\n"
                      "The third did not go with them and was left out. Was it on the "
                      "same spot? To try again, press Set and the subject's button.",
                      "color: #FFB74D;")

        elif prompt == CalibPrompt.SOLVED:
            self._end("✓  Subject saved.", "color: #4CAF50; font-weight: bold;")
            # Refresh subject list on the manager
            self._mm.send_get_subjects(self._mount_id)
            self._closing.start(1500)

        elif prompt == CalibPrompt.ERROR:
            self._end("✗  The subject is gone: it was deleted, or look-at was switched off."
                      if step.third else
                      "✗  Could not solve 3D position.\n"
                      "Try with a longer slider travel and aim more precisely."
                      if begun else
                      "✗  The mount cannot move the slider.\n"
                      "It needs the slider's limits: run Find Limits, or wait until it "
                      "is done.",
                      "color: #EF5350;")

    def refused_no_ref(self) -> None:
        """The mount does not take aims before Set Ref."""
        if not self._over and not self._begun:
            self._end("✗  Set Ref first.\n"
                      "Until then the mount does not know where the camera points.",
                      "color: #EF5350;")

    # ── what it shows ───────────────────────────────────────────────
    def _say(self, text: str, style: str = "", *, moving: bool = False,
             detail: str | None = None) -> None:
        """What the operator reads, and nothing to set, until update_step() says so."""
        self._info.setText(text)
        self._info.setStyleSheet(_qss(f"font-size: 14px; {style}"))
        if detail is not None:
            self._detail.setText(f"Camera {self._mount_id}  ·  {self._subject_name}\n{detail}".rstrip())
        self._can_set = False
        self._set_btn.setEnabled(False)
        if moving:
            self._anim.show()
            self._anim.start(forward=not self._third)     # for the third it comes back
        else:
            # Stop AND hide.  park() alone leaves a 48 px carriage sitting in the
            # dialog with nothing to report, and hide() alone leaves the 2 fps timer
            # repainting a widget nobody can see.
            self._anim.park()
            self._anim.hide()
        # As tall as that needs.  Qt does not resize an open window for a label that
        # has grown, it squeezes it; and it does not get smaller again, so that it
        # does not jump about under the operator's hand.
        self.layout().invalidate()
        need = self.layout().totalHeightForWidth(self.minimumWidth())
        self.setMinimumHeight(max(self.minimumHeight(), need))

    def _end(self, text: str, style: str) -> None:
        self._over = True
        self._say(text, style, detail="")
        self._cancel_btn.setText("Close")

    # ── what the operator does ──────────────────────────────────────
    def _on_set(self) -> None:
        if self._can_set:
            self._mm.send_add_subject_set_b(self._mount_id)
            self._say("Solving…")

    def reject(self) -> None:
        """Cancel, Skip and Close, Escape and the window's own button all end here."""
        if not self._over:
            self._over = True
            self._mm.send_add_subject_abort(self._mount_id)
        self._closing.stop()
        super().reject()

    def dismiss(self) -> None:
        """Gone, and the mount need not be told."""
        self._over = True
        self.reject()
