"""
PositionGrid — the position recall/store grid: a row for each camera of this PC's
location, up to five, with ten positions each.

Each row has its colour.  Each position button border shows:
  Dark grey    — no position stored (slot empty on mount)
  White, thin  — position stored, camera NOT currently there
  Green        — position stored, camera IS currently there (mount reports AT_POSITION)
  Yellow/dark  — camera is actively moving to this position (1 Hz flash)
Red is for the camera on air alone (_OnAirFrame).  Stored was red until 2026-12-25, and on
a full grid the border round the row on air was one red of twenty.

Slot occupancy and AT_POSITION state come from the mount (slot_occupied_mask /
slot_at_mask in STATUS packets / STATE_REPORT).  Coordinates are never held
locally — they live in the mount's volatile RAM.

Each button's text is its slot's name, always: stored position or not, mount
on or off.  The border says whether a position is there; the name says where
a point stored there is meant to go.  It was hidden behind the slot number
until a position was stored, so storing to a named slot made a name appear
the operator had not seen (2026-10-08).  It is as large as its button allows.

Right side of each row: a FocusButton — one autofocus on that mount's camera —
then two RotaryDial widgets (Slide speed, Pan/Tilt speed).

Two modes:
  MOVE — tap a button to recall that position on that camera
  SET  — tap a button to store current camera position there (sends CMD_STORE_POS)
  LABEL_EDIT — tap a button to rename its label (right-click always works for this)
"""
from __future__ import annotations

from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QPushButton, QSpacerItem,
    QLabel, QSizePolicy, QInputDialog,
    QStyleOptionButton, QStylePainter, QStyle
)
from PyQt6.QtCore import pyqtSignal, Qt, QTimer, QRect, QRectF
from PyQt6.QtGui import (
    QColor, QFont, QPalette, QPaintEvent, QPainter, QPainterPath, QTextOption
)

from .fit_text import type_to_fit
from .rotary_dial import RotaryDial
from .focus_button import FocusButton
from comms import on_air
from comms.protocol import NUM_MOUNTS
from config.position_store import PositionStore
from ui import virtual_keyboard
from ui.ask import yes_or_no
from ui.ui_scale import qss


# ---------------------------------------------------------------------------
# Word-wrapping button
# ---------------------------------------------------------------------------

class WrappingButton(QPushButton):
    """Its text is broken between the words, and as large as it fits: `most` pixels, or
    less for a long word.  One that is too long at LEAST is broken as well."""

    LEAST = 9                      # px; below it nobody reads it anyway

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.most = 24
        self.edge = 10             # px kept free on every side, the widest border included

    def type_size(self) -> int:
        room = self._room()
        return type_to_fit(self._type(), self.text(), room.width(), room.height(),
                           self.most, self.LEAST)

    def _room(self) -> QRect:
        # The same whatever the border, so that no word moves when a camera arrives.
        return self.rect().adjusted(self.edge, self.edge, -self.edge, -self.edge)

    def _type(self) -> QFont:
        font = self.font()
        font.setBold(True)
        return font

    def paintEvent(self, event: QPaintEvent) -> None:
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text = ""
        p = QStylePainter(self)
        p.drawControl(QStyle.ControlElement.CE_PushButton, opt)
        font = self._type()
        font.setPixelSize(self.type_size())
        p.setFont(font)
        p.setPen(self.palette().color(QPalette.ColorRole.ButtonText))
        how = QTextOption(Qt.AlignmentFlag.AlignCenter)
        how.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        p.drawText(QRectF(self._room()), self.text(), how)


# ---------------------------------------------------------------------------
# Camera colour palette
# ---------------------------------------------------------------------------

# row_bg = the per-camera row strip.  Kept brighter than the original near-black
# tints so an active (online) camera's strip reads more vividly against the
# overlay-dimmed offline rows — while staying darker than btn_bg below it.
#
# By row, from the top: whichever five cameras a location has, no two look alike, and
# all screens there agree (web_app.h, hub_display.cpp).
ROW_COLORS = (
    {"row_bg": "#112B16", "btn_bg": "#1B3A1D", "btn_text": "#A5D6A7", "accent": QColor("#4CAF50")},
    {"row_bg": "#112338", "btn_bg": "#1A2E45", "btn_text": "#90CAF9", "accent": QColor("#4A7DA8")},
    {"row_bg": "#2A2200", "btn_bg": "#332B00", "btn_text": "#D4B800", "accent": QColor("#A89200")},
    {"row_bg": "#00231F", "btn_bg": "#002E2A", "btn_text": "#80CBC4", "accent": QColor("#00796B")},
    {"row_bg": "#230F34", "btn_bg": "#2E1040", "btn_text": "#CE93D8", "accent": QColor("#8B44A8")},
)
# Of the cameras shown, by their numbers and in the order of their rows.
CAM_COLORS: dict[int, dict] = {}


def colour_rows(rows) -> None:
    """The camera on each row, 0 for none."""
    CAM_COLORS.clear()
    CAM_COLORS.update((cam, ROW_COLORS[i]) for i, cam in enumerate(rows) if cam)


colour_rows((1, 2, 3, 4, 5))

ALL_CAMS = range(1, NUM_MOUNTS + 1)

BORDER_EMPTY          = "#4A4A4A"
BORDER_STORED         = "#C3CED4"
BORDER_AT             = "#4CAF50"
BORDER_FLASH_A        = "#FFC107"
BORDER_FLASH_B        = "#2A2A2A"
BORDER_CLEAR_SELECTED = "#FF9800"   # orange — slot selected for deletion
BORDER_ARROW          = "#37474F"   # ◀ and ▶, at rest

# ---------------------------------------------------------------------------
# Mode constants
# ---------------------------------------------------------------------------

MODE_MOVE       = "move"
MODE_LABEL_EDIT = "label_edit"
MODE_SET        = "set"
MODE_CLEAR      = "clear"


# Metrics scale with the button, so the grid looks the same on any screen.
#
# These were fixed pixel counts once, right on a 1920x1080 screen and wrong on
# every other one: the app runs full screen, so a display with more logical
# pixels got the same size grid in a bigger space and it read as small and
# over-spaced.  Set from the height the row actually gets — see
# PositionGrid._relayout().
# The button is not the whole row: it floats in the camera's coloured band,
# and that band is as much of the look as the button is.  120 in a 178px row on
# the screen this was designed against.
_BTN_H_FRAC      = 120.0 / 178.0
# The button's own shape.  It was 130 x 120 with 30px gaps until 2026-12-25; the
# gaps went to the words, which are what an operator reads.  It is a cap: where
# the row has not the width for it, the buttons are narrower, never the gaps.
_BTN_ASPECT      = 1.30
_GAP_FRAC        = 0.10            # of button height, the least between two buttons
_DIAL_FRAC       = 0.78            # of button height
# The focus crosshair between button 10 and the dials: small beside them, and
# still a comfortable touch target (48px on the 1920x1080 screen).
_FOCUS_FRAC      = 0.42            # of button height
# The row's own inset, as a fraction of the button height.  The coloured band
# is not meant to start where the first button does: the reference screen leaves
# a clear margin before button 1 and after the last dial, and at a fixed 4px
# that margin vanished as the buttons grew.
_ROW_MARGIN_FRAC = 0.25
# With the focus buttons shown the row's ends pull in — the buttons move left and
# the dials right — and the room they give up goes either side of the focus
# button, so the crosshair gets space round it instead of the band's ends.
# Hidden, the row is exactly the layout it was before they existed.
# (The first cut, 2026-09-24, used 0.20 and even gaps; on a MacBook screen that
# left more room at the ends of the row than around the crosshair.  The second,
# 0.10, had button 1 touch the frame of a camera on air: that is 0.09 wide.)
_ROW_MARGIN_FRAC_FOCUS = 0.15
_FOCUS_PAD_FRAC        = 0.10      # extra gap each side of the focus button
_ROW_MARGIN      = 4     # the value used before _relayout() has run once
_BTN_RADIUS_FRAC = 22.0 / 120.0    # of the BUTTON height, as originally tuned
_BTN_BORDER_FRAC =  8.0 / 120.0
_THIN_FRAC       = 0.55            # of that border: one that is only there to be found
_NAME_FRAC       = 0.27            # the type, at most; a long name has less
_NUMBER_FRAC     = 0.20            # an empty slot's number
_WORD_PAD_FRAC   = 0.045           # between the border and the words

# How much of the camera's colour is left in the words of an empty slot.  A name says
# where to store which shot, and after a power cut that is all there is: every slot is
# empty then.  A bare number says nothing, and stands back.
_NAME_DIM, _NUMBER_DIM = 0.80, 0.55


def _dimmed(colour: str, part: float) -> str:
    c = QColor(colour)
    return QColor.fromRgbF(c.redF() * part, c.greenF() * part, c.blueF() * part).name()


def _btn_stylesheet(bg: str, text: str, border: str, border_w: int, radius: int) -> str:
    return f"""
        QPushButton {{
            background: {bg};
            color: {text};
            border: {border_w}px solid {border};
            border-radius: {radius}px;
        }}
        QPushButton:pressed {{
            background: #111111;
        }}
    """


# ---------------------------------------------------------------------------
# Inactive mount overlay
# ---------------------------------------------------------------------------

class _InactiveOverlay(QWidget):
    """
    Semi-transparent screen that sits on top of a camera row while the mount
    is offline.  Blocks mouse events so controls beneath cannot be activated.
    Removed automatically once the mount connects.
    """
    _FILL = QColor(0, 0, 0, 150)   # ~59 % opaque black — controls still visible

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        # Visible by default — mount is disconnected on startup
        self.setVisible(True)

    def paintEvent(self, event: QPaintEvent) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.fillRect(self.rect(), self._FILL)


class _OnAirFrame(QWidget):
    """
    The red or the green border round a camera's row: on air, or on preview.

    Red is the thicker one, so the two differ in more than their colour.  It lies on
    top of the grey of an offline mount too, since that camera can still be on air,
    and lets every press through to what is under it.
    """
    # Colour, and thickness on a row 178 px high.  Both are brighter than the red and
    # the green round the positions.
    LOOK   = {on_air.PROGRAM: (QColor("#FF1A1A"), 11), on_air.PREVIEW: (QColor("#00E05A"), 6)}
    CORNER = 6                       # the row's own

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.what = on_air.OFF
        self.hide()

    def show_what(self, what: int) -> None:
        if what != self.what:
            self.what = what
            self.setVisible(what in self.LOOK)
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # type: ignore[override]
        colour, px = self.LOOK[self.what]
        w = max(px / 2, px * self.height() / 178)
        outer = QRectF(self.rect())
        path = QPainterPath()                          # the area between the two
        path.addRoundedRect(outer, self.CORNER, self.CORNER)
        path.addRoundedRect(outer.adjusted(w, w, -w, -w), self.CORNER, self.CORNER)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillPath(path, colour)


class _RowContainer(QWidget):
    """
    Thin wrapper that stacks the camera row widget with a floating
    _InactiveOverlay child, and the _OnAirFrame on top of that.  Both cover
    the full row geometry and are kept in sync via resizeEvent.
    """

    def __init__(self, row: QWidget, parent=None) -> None:
        super().__init__(parent)
        vl = QVBoxLayout(self)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(0)
        vl.addWidget(row)

        self._overlay = _InactiveOverlay(self)
        self.on_air   = _OnAirFrame(self)

    # keep both covering the full container, in this order
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        for w in (self._overlay, self.on_air):
            w.setGeometry(self.rect())
            w.raise_()

    @property
    def overlay(self) -> _InactiveOverlay:
        return self._overlay


class PositionGrid(QWidget):
    """
    Signals:
        store_requested(mount_id, slot)     — SET mode: send CMD_STORE_POS to mount
        recall_requested(mount_id, slot)    — MOVE mode: send CMD_GOTO to mount
        clear_requested(mount_id, slot)     — user deleted slot: send CMD_CLEAR_POS
        label_edited(mount_id, slot, label) — user renamed a button (label only)
        pt_preset_changed(mount_id, preset)
        sl_preset_changed(mount_id, preset)
    """

    store_requested    = pyqtSignal(int, int)
    recall_requested   = pyqtSignal(int, int)
    clear_requested    = pyqtSignal(int, int)
    label_edited       = pyqtSignal(int, int, str)
    pt_preset_changed  = pyqtSignal(int, int)
    sl_preset_changed  = pyqtSignal(int, int)
    # Emitted whenever a slot's clear-selection state changes (mount_id, slot, selected)
    clear_selection_changed = pyqtSignal(int, int, bool)

    # v2 — slider-equipped mounts
    calibrate_subject_requested = pyqtSignal(int, int)  # mount_id, subject_slot (0-7)
    look_at_subject_selected    = pyqtSignal(int, int)  # mount_id, subject_slot — activate look-at
    slider_jog_started          = pyqtSignal(int, int)  # mount_id, direction (+1 right / -1 left)
    slider_jog_stopped          = pyqtSignal(int)       # mount_id

    # One autofocus on that mount's camera, from the crosshair at the row's end.
    focus_requested             = pyqtSignal(int)       # mount_id

    def __init__(self, position_store: PositionStore, parent=None, rows=(1, 2, 3, 4, 5)):
        super().__init__(parent)
        self._store  = position_store
        self._mode   = MODE_MOVE
        self._active = 1

        # Live layout metrics.  Seeded with the values the grid was designed at
        # so the very first paint is right even before any resize arrives, then
        # recomputed from the height actually granted — see _relayout().
        self._row_layouts: dict[int, object] = {}
        self._row_h   = self._REF_ROW_H
        self._btn_h   = self._REF_ROW_H
        self._radius  = round(self._REF_ROW_H * _BTN_RADIUS_FRAC)
        self._border  = round(self._REF_ROW_H * _BTN_BORDER_FRAC)
        self._laid_out: tuple | None = None      # the size _relayout() has done

        # What is known of every camera there can be, shown or not, so that a row
        # is right from its first moment.  The widgets further down are only those
        # of the cameras shown.

        # Slot state from mount (bitmasks, bits 0-9)
        self._slot_occupied: dict[int, int] = {mid: 0 for mid in ALL_CAMS}
        self._slot_at:       dict[int, int] = {mid: 0 for mid in ALL_CAMS}
        # Every mount starts offline, so a freshly-opened app looks exactly like
        # a disconnect rather than a third, half-lit state of its own.
        self._connected:     dict[int, bool] = {mid: False for mid in ALL_CAMS}
        # The presets the mount actually has active.  Held separately from the
        # dials because an offline row shows 0 while these keep the real value:
        # main_window compares get_*_preset() against the mount's reported
        # preset to decide whether to send a change, and a blanked DISPLAY must
        # not be mistaken for the mount having changed speed.
        self._pt_preset:     dict[int, int]  = {mid: 0 for mid in ALL_CAMS}
        self._sl_preset:     dict[int, int]  = {mid: 0 for mid in ALL_CAMS}

        # Which slot each mount is moving toward (None = not moving)
        self._target_slot: dict[int, int | None] = {mid: None for mid in ALL_CAMS}

        # Slots selected for clearing in MODE_CLEAR (set of slot indices per mount)
        self._clear_selected: dict[int, set[int]] = {mid: set() for mid in ALL_CAMS}

        # v2 — slider mounts repurpose buttons 0-7 as subjects, 8-9 as jog arrows
        self._has_slider:       dict[int, bool] = {mid: False for mid in ALL_CAMS}
        self._look_at_mode:     dict[int, bool] = {mid: False for mid in ALL_CAMS}
        self._subjects:         dict[int, list] = {mid: [None] * 8 for mid in ALL_CAMS}
        self._active_la_subj:   dict[int, int]  = {mid: -1 for mid in ALL_CAMS}

        # Arrow button (slots 8/9) visual state for look-at moves.
        # None             → both grey  (idle, not at a limit)
        # 'left_moving'    → ◀ flashes yellow  (look-at move toward min running)
        # 'right_moving'   → ▶ flashes yellow  (look-at move toward max running)
        # 'left_done'      → ◀ green  (slider arrived at / is at min limit)
        # 'right_done'     → ▶ green  (slider arrived at / is at max limit)
        self._la_arrow_state: dict[int, str | None] = {mid: None for mid in ALL_CAMS}

        self._flash_on = False
        self._flash_timer = QTimer(self)
        self._flash_timer.setInterval(500)
        self._flash_timer.timeout.connect(self._on_flash)
        self._flash_timer.start()

        self._buttons: dict[tuple[int, int], QPushButton] = {}
        self._pt_dials: dict[int, RotaryDial] = {}
        self._sl_dials: dict[int, RotaryDial] = {}
        self._focus_btns: dict[int, FocusButton] = {}
        # The extra room either side of each focus button — see _relayout().
        self._focus_pads: dict[int, tuple[QSpacerItem, QSpacerItem]] = {}
        # Whether each mount's camera can take a command.  Starts False, so the
        # crosshair is grey until the first health report says otherwise.
        self._cam_ready: dict[int, bool] = {mid: False for mid in ALL_CAMS}
        # The focus buttons are a Config option (AppConfig.focus_buttons), off
        # unless the rig has Blackmagic cameras.  See set_focus_buttons().
        self._show_focus = False
        self._row_containers: dict[int, _RowContainer] = {}

        root = QVBoxLayout(self)
        root.setSpacing(8)
        root.setContentsMargins(6, 6, 6, 6)
        self._nothing = QLabel(self)             # what it says without a camera
        self._nothing.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._nothing.setStyleSheet(qss("color: #90A4AE; font-size: 22px;"))
        self.show_rows(rows)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def show_rows(self, rows, nothing: str = "") -> None:
        """These cameras from now on, from the top.  A 0 is a row left out: the ones
        below it keep their colours.  Without any there is a text, `nothing`."""
        colour_rows(rows)
        root = self.layout()
        while root.count():
            root.takeAt(0)
        for old in self._row_containers.values():
            old.hide()
            old.deleteLater()
        for widgets in (self._row_containers, self._row_layouts, self._buttons,
                        self._pt_dials, self._sl_dials, self._focus_btns, self._focus_pads):
            widgets.clear()

        for cam in CAM_COLORS:
            self._row_containers[cam] = _RowContainer(self._build_camera_row(cam))
            root.addWidget(self._row_containers[cam], 1)
            self.set_mount_connected(cam, self._connected[cam])
        self._nothing.setText(nothing)
        self._nothing.setVisible(not CAM_COLORS)
        left_out = len(ROW_COLORS) - len(CAM_COLORS)
        if not CAM_COLORS:
            root.addWidget(self._nothing)
        elif left_out:
            # Fewer than five are as high as five would be: it is the width that
            # limits the buttons, and a higher row would only be emptier.
            root.addSpacing(left_out * root.spacing())
            root.addStretch(left_out)
        self._laid_out = None    # _relayout() skips a size it has already done
        self._relayout()

    def set_mode(self, mode: str) -> None:
        self._mode = mode

    def set_active_mount(self, mount_id: int) -> None:
        self._active = mount_id
        self._refresh_all_rows()

    def update_slot_masks(self, mount_id: int,
                          occupied_mask: int, at_mask: int) -> None:
        """Call when STATUS / STATE_REPORT arrives with updated slot bitmasks."""
        self._slot_occupied[mount_id] = occupied_mask
        self._slot_at[mount_id]       = at_mask
        self.refresh_row(mount_id)

    def mark_subject_deleted(self, mount_id: int, subject_id: int) -> None:
        """Optimistically remove a look-at subject after a local delete.
        Refreshes the button to grey immediately without waiting for the subject list echo."""
        if subject_id < len(self._subjects[mount_id]):
            self._subjects[mount_id][subject_id] = None
        # If this was the active look-at target, deselect it so the border goes grey.
        if self._active_la_subj[mount_id] == subject_id:
            self._active_la_subj[mount_id] = -1
        self.refresh_button(mount_id, subject_id)

    def set_target_slot(self, mount_id: int, slot: int | None) -> None:
        self._target_slot[mount_id] = slot
        self.refresh_row(mount_id)

    def refresh_button(self, mount_id: int, slot: int) -> None:
        btn = self._buttons.get((mount_id, slot))
        if not btn:
            return
        self._apply_border(btn, mount_id, slot)
        btn.setText(self._label_text(mount_id, slot))

    def _label_text(self, mount_id: int, slot: int) -> str:
        """What a button says: the slot's name, whether or not a position is
        stored there and whether or not the mount is on — or, in look-at mode,
        the ◀/▶ arrows on slots 9 and 10, which must not become "9"/"10"."""
        if self._look_at_mode[mount_id] and slot >= 8:
            return "◀" if slot == 8 else "▶"
        return self._store.get_label(mount_id, slot) or str(slot + 1)

    def set_la_arrow_state(self, mount_id: int,
                           state: "str | None") -> None:
        """Update the ◀/▶ border state for a look-at mount and redraw the buttons.

        state values:
          None           – both arrows grey  (idle, not at a limit)
          'left_moving'  – ◀ flashes yellow  (look-at move toward min running)
          'right_moving' – ▶ flashes yellow  (look-at move toward max running)
          'left_done'    – ◀ green  (slider at / arrived at min limit)
          'right_done'   – ▶ green  (slider at / arrived at max limit)
        """
        if self._la_arrow_state[mount_id] == state:
            return
        self._la_arrow_state[mount_id] = state
        self.refresh_button(mount_id, 8)
        self.refresh_button(mount_id, 9)

    def get_clear_selected(self) -> dict[int, set[int]]:
        """Return a copy of the current clear-mode selection (mount_id → set of slots)."""
        return {mid: set(s) for mid, s in self._clear_selected.items()}

    def reset_clear_selection(self) -> None:
        """Clear all selections and refresh borders (called when exiting clear mode)."""
        for selected in self._clear_selected.values():
            selected.clear()
        self._refresh_all_rows()

    def set_mount_connected(self, mount_id: int, connected: bool) -> None:
        """Show/hide the inactive overlay, and blank the row while it is offline."""
        self._connected[mount_id] = connected
        # Repaint either way: coming online reveals the masks that arrived while
        # offline, going offline blanks whatever was on screen.
        self.refresh_row(mount_id)
        if not connected:
            # Clear arrow flash state so stale yellow/green doesn't persist after
            # a reconnect.  State will be re-derived from the first STATUS packet.
            self.set_la_arrow_state(mount_id, None)
        container = self._row_containers.get(mount_id)
        if container:
            # Online, the speeds that arrived while the row was blanked.
            self._pt_dials[mount_id].preset = self._pt_preset[mount_id] if connected else 0
            self._sl_dials[mount_id].preset = self._sl_preset[mount_id] if connected else 0
            container.overlay.setVisible(not connected)

    def set_on_air(self, mount_id: int, what: int) -> None:
        """The border round its row: on_air.PROGRAM red, on_air.PREVIEW green."""
        self._row_containers[mount_id].on_air.show_what(what)

    def set_focus_buttons(self, show: bool) -> None:
        """Show or hide the focus crosshair on every row, and re-lay the rows.

        Hidden widgets take no room in a QHBoxLayout, so hiding them returns
        the row to its old twelve items — and _relayout() returns the old
        margins with it, which is what makes "off" the layout from before.
        """
        if show == self._show_focus:
            return
        self._show_focus = show
        for btn in self._focus_btns.values():
            btn.setVisible(show)
        self._laid_out = None    # _relayout() skips a size it has already done
        self._relayout()

    def set_cam_ready(self, mount_id: int, ready: bool) -> None:
        """Whether that mount's camera is linked and can take an autofocus.

        Not ready is grey and untappable, like the slider dial on a mount with
        no slider.  Offline mounts are covered by the row overlay regardless.
        """
        if self._cam_ready.get(mount_id) == ready:
            return
        self._cam_ready[mount_id] = ready
        btn = self._focus_btns.get(mount_id)
        if btn:
            btn.setEnabled(ready)
            btn.setToolTip("Auto focus" if ready else "Auto focus — no camera link")

    def set_pt_preset(self, mount_id: int, preset: int) -> None:
        self._pt_preset[mount_id] = preset
        if self._connected[mount_id] and mount_id in self._pt_dials:
            self._pt_dials[mount_id].preset = preset

    def set_sl_preset(self, mount_id: int, preset: int) -> None:
        self._sl_preset[mount_id] = preset
        if self._connected[mount_id] and mount_id in self._sl_dials:
            self._sl_dials[mount_id].preset = preset

    def get_pt_preset(self, mount_id: int) -> int:
        return self._pt_preset[mount_id]

    def get_sl_preset(self, mount_id: int) -> int:
        return self._sl_preset[mount_id]

    # v2 — slider / subject awareness --------------------------------

    def set_has_slider(self, mount_id: int, has_slider: bool) -> None:
        """Switch between position-slot mode and subject/arrow mode for one row."""
        # Grey out the slider speed dial when this mount has no slider (done
        # before the change guard so it always reflects the current flag).
        sl_dial = self._sl_dials.get(mount_id)
        if sl_dial is not None:
            sl_dial.setEnabled(has_slider)
        if self._has_slider[mount_id] == has_slider:
            return
        self._has_slider[mount_id] = has_slider
        self.refresh_row(mount_id)

    def set_look_at_mode(self, mount_id: int, look_at_mode: bool) -> bool:
        """Switch between look-at subject mode and standard position-slot mode.

        Returns True if the mode actually changed (and this therefore cleared
        the cached subject state below).  Callers mirroring that state need to
        know: this is called on every CONFIG_REPORT, which arrives every few
        seconds from the GET_CONFIG poll, not just when something changes.
        """
        if self._look_at_mode[mount_id] == look_at_mode:
            return False
        # Clear stale subject state so it doesn't linger if look-at is re-enabled.
        self._active_la_subj[mount_id] = -1
        self._subjects[mount_id] = [None] * 8
        self._look_at_mode[mount_id] = look_at_mode
        self.refresh_row(mount_id)
        return True

    def _has_subject(self, mount_id: int, slot: int) -> bool:
        """Is a look-at subject stored in this slot?

        Taken from the slot_occupied bitmask, not the cached subject list. On a
        look-at camera those bits ARE the stored subjects (see the hub's own
        comment at esp32_hub.ino:826), and STATUS re-broadcasts them every
        100 ms — so a dropped or discarded packet self-corrects on the next one.

        The subject list is a one-shot reply to CMD_GET_SUBJECTS: lose that copy
        and nothing refills it. set_look_at_mode() discards it whenever the mode
        changes, which left every slot grey while the mount genuinely held the
        subjects and look-at moves ran correctly — the web app and the hub
        display, both reading the bitmask, showed them properly throughout.

        Nothing in this widget reads the subject list for display any more —
        names come from the label store. It is still cached (set_subjects) for
        callers that want the coordinates, so it stays, but no on-screen state
        depends on a one-shot packet arriving and surviving.
        """
        return bool(self._slot_occupied[mount_id] & (1 << slot))

    def set_subjects(self, mount_id: int, subjects: list) -> None:
        """Update the cached subject list for a slider mount (list of SubjectRecord or None)."""
        self._subjects[mount_id] = list(subjects[:8]) + [None] * max(0, 8 - len(subjects))
        if self._look_at_mode[mount_id]:
            self.refresh_row(mount_id)

    def set_active_la_subject(self, mount_id: int, slot: int) -> None:
        """Highlight the selected look-at subject (-1 = none).  Refreshes borders."""
        self._active_la_subj[mount_id] = slot
        if self._look_at_mode[mount_id]:
            self.refresh_row(mount_id)

    # ------------------------------------------------------------------
    # Build layout
    # ------------------------------------------------------------------

    # Never narrower than this, whatever the screen: below it the two-digit
    # labels start to crowd their border radius.
    _BTN_MIN_W = 64
    # The proportions the layout was designed at, and the size the row is given
    # on the 1920x1080 screen it was tuned on.  _relayout() scales from these,
    # so that screen is unchanged by construction and every other one matches it.
    _REF_ROW_H = 120

    def _relayout(self) -> None:
        """Size the rows, and the type inside them, from the height available.

        The app runs full screen, so the height it gets is the screen's. Fixed
        pixel sizes therefore meant the grid occupied a different FRACTION of
        the screen on every machine: right on the display it was tuned on,
        small and over-spaced on a larger one. Everything here is derived from
        one number instead, so the proportions hold everywhere.
        """
        if not self._row_containers:
            return
        m = self.layout().contentsMargins()
        avail = self.height() - m.top() - m.bottom() \
                - self.layout().spacing() * (len(ROW_COLORS) - 1)
        row_h = max(self._MIN_ROW_H, avail // len(ROW_COLORS))
        if self._laid_out == (row_h, self.width()):
            return                      # nothing moved; don't churn stylesheets
        self._laid_out = (row_h, self.width())
        self._row_h    = row_h

        # Height sets the size; the leftover WIDTH becomes even spacing.
        # Collecting the surplus in one place instead put a 300px hole between
        # button 10 and the dials, and sizing from the width stretched the
        # buttons out of shape.  Neither is what a bigger screen should do: it
        # should give the same picture, larger.
        btn_h = max(self._MIN_BTN_H, round(row_h * _BTN_H_FRAC))
        dial  = max(48, round(btn_h * _DIAL_FRAC))
        focus = max(28, round(btn_h * _FOCUS_FRAC))

        # Type, corners and border all scale with the button, or a 4K screen
        # gets 265px buttons with 24px digits rattling around inside them.
        self._btn_h  = btn_h
        self._radius = max(4, round(btn_h * _BTN_RADIUS_FRAC))
        self._border = max(2, round(btn_h * _BTN_BORDER_FRAC))

        # Ten buttons and two dials, so 11 gaps.  With the focus button between
        # them, 13 items and 12 gaps, the ends tighter, and a pad either side
        # of the focus button on top of its two gaps.
        show_focus = self._show_focus
        row_margin = max(4, round(btn_h * (_ROW_MARGIN_FRAC_FOCUS if show_focus
                                           else _ROW_MARGIN_FRAC)))
        pad      = round(btn_h * _FOCUS_PAD_FRAC) if show_focus else 0
        usable   = self.width() - m.left() - m.right() - row_margin * 2
        gaps     = 12 if show_focus else 11
        for_btns = usable - 2 * dial - (focus + 2 * pad if show_focus else 0)
        # What fits, worked out here: left to the layout, buttons that do not
        # fit are squeezed without a word, and the gaps with them.
        btn_w    = min(round(btn_h * _BTN_ASPECT),
                       (for_btns - gaps * max(3, round(btn_h * _GAP_FRAC))) // 10)
        btn_w    = max(self._BTN_MIN_W, btn_w)
        leftover = for_btns - 10 * btn_w
        spacing  = int(min(max(leftover / gaps, 3), btn_w * 0.35))
        # Whole-pixel gaps leave up to a pixel per gap over, and it collects at
        # the right-hand end.  With the focus button shown the ends are meant
        # to match, so the spare goes into its pads instead.
        pad_l = pad_r = pad
        if show_focus:
            spare  = max(0, min(leftover - gaps * spacing, gaps - 1))
            pad_l += spare // 2
            pad_r += spare - spare // 2

        edge = self._border + round(btn_h * _WORD_PAD_FRAC)
        for btn in self._buttons.values():
            btn.setMaximumHeight(btn_h)
            btn.setMaximumWidth(btn_w)
            btn.edge = edge

        # The dials scale with the row too.  They had a 72px minimum and no
        # maximum, so with the buttons expanding they were pushed to that floor
        # and sat almost touching.
        # A MAXIMUM again, for the same reason as the buttons: setFixedSize
        # here made the row's minimum height the dial's size, so after being
        # shown on a 4K screen the grid could not shrink and a 1366x768 window
        # kept 215px rows.  Every constraint in this method has to be an upper
        # bound, or the layout ratchets.
        for d in list(self._pt_dials.values()) + list(self._sl_dials.values()):
            d.setMaximumSize(dial, dial)
        for f in self._focus_btns.values():
            f.setMaximumSize(focus, focus)
        for left, right in self._focus_pads.values():
            left.changeSize(pad_l, 0, QSizePolicy.Policy.Fixed,
                            QSizePolicy.Policy.Minimum)
            right.changeSize(pad_r, 0, QSizePolicy.Policy.Fixed,
                             QSizePolicy.Policy.Minimum)
        for hl in self._row_layouts.values():
            hl.setSpacing(spacing)
            cm = hl.contentsMargins()
            hl.setContentsMargins(row_margin, cm.top(), row_margin, cm.bottom())
            hl.invalidate()              # the pads changed size under it

        for mid in list(self._row_containers):
            self.refresh_row(mid)

    _MIN_ROW_H = 56     # below this the digits stop being readable across a room
    _MIN_BTN_H = 38

    def resizeEvent(self, event):        # type: ignore[override]
        super().resizeEvent(event)
        self._relayout()

    def _build_camera_row(self, mount_id: int) -> QWidget:
        col = CAM_COLORS[mount_id]
        row = QWidget()
        row.setStyleSheet(f"background: {col['row_bg']}; border-radius: 6px;")
        hl  = QHBoxLayout(row)
        hl.setSpacing(3)
        hl.setContentsMargins(_ROW_MARGIN, 4, _ROW_MARGIN, 4)
        self._row_layouts[mount_id] = hl

        for slot in range(10):
            btn = WrappingButton(self._label_text(mount_id, slot))
            # Expanding, not fixed: the ten buttons and the two dials divide
            # whatever width the row has, so the grid fills the screen the same
            # way whatever its resolution.  A fixed width left the surplus as
            # gaps, which is why a bigger display looked sparse rather than
            # bigger.  The minimum keeps the digits legible on a small one.
            btn.setMinimumSize(self._BTN_MIN_W, self._MIN_BTN_H)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding,
                              QSizePolicy.Policy.Expanding)
            hl.setAlignment(btn, Qt.AlignmentFlag.AlignVCenter)
            self._apply_border(btn, mount_id, slot)
            btn.clicked.connect(self._make_click_handler(mount_id, slot))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                self._make_edit_handler(mount_id, slot))
            # Arrow-mode: press/release for continuous slider jog (only active
            # when _has_slider[mount_id] is True and slot ∈ {8, 9})
            btn.pressed.connect(self._make_arrow_press(mount_id, slot))
            btn.released.connect(self._make_arrow_release(mount_id, slot))
            self._buttons[(mount_id, slot)] = btn
            # Stretch 1, same as the spacer below.  An Expanding policy alone
            # loses to any item that has an explicit stretch factor, so without
            # this the spacer took every spare pixel and the buttons collapsed
            # onto their minimum width.  With it they grow first, stop at their
            # aspect cap, and the remainder goes to the spacer.
            hl.addWidget(btn, 1)

        # No stretch here: the surplus is spread across every gap in the row by
        # _relayout(), which is how the original spacing came about. A collector
        # at this point instead put the whole surplus between button 10 and the
        # dials.

        # The focus crosshair: grey until set_cam_ready() says the camera is
        # linked.  Stretch 1 and an Expanding policy for the same reason as the
        # buttons and dials; _relayout() caps its size.
        focus = FocusButton()
        focus.setEnabled(self._cam_ready[mount_id])
        if not self._show_focus:
            focus.hide()
        focus.setSizePolicy(QSizePolicy.Policy.Expanding,
                            QSizePolicy.Policy.Expanding)
        focus.clicked.connect(lambda _=False, m=mount_id: self.focus_requested.emit(m))
        self._focus_btns[mount_id] = focus
        # The room either side of it.  Spacer items take no layout spacing of
        # their own, so each side is the row's gap plus the pad — and while the
        # button is hidden the pads are 0 and the row is the old one exactly.
        pads = (QSpacerItem(0, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum),
                QSpacerItem(0, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum))
        self._focus_pads[mount_id] = pads
        hl.addItem(pads[0])
        hl.addWidget(focus, 1)
        hl.addItem(pads[1])

        accent  = col["accent"]
        pt_dial = RotaryDial(accent_colour=accent, label="PAN/TILT")
        sl_dial = RotaryDial(accent_colour=accent, label="SLIDER")
        pt_dial.preset_changed.connect(self._make_pt_handler(mount_id))
        sl_dial.preset_changed.connect(self._make_sl_handler(mount_id))
        self._pt_dials[mount_id] = pt_dial
        self._sl_dials[mount_id] = sl_dial
        # Slider dial starts greyed until a mount reports it has a slider
        # (set_has_slider, driven by CONFIG_REPORT / config).
        sl_dial.setEnabled(self._has_slider[mount_id])
        # Stretch 1, like the buttons: an Expanding policy with no stretch
        # factor loses to the spacer and the dial collapses onto its minimum.
        for d in (sl_dial, pt_dial):
            d.setSizePolicy(QSizePolicy.Policy.Expanding,
                            QSizePolicy.Policy.Expanding)
        hl.addWidget(sl_dial, 1)   # Slider  — left
        hl.addWidget(pt_dial, 1)   # Pan/Tilt — right

        return row

    # ------------------------------------------------------------------
    # Button state / border
    # ------------------------------------------------------------------

    def _apply_border(self, btn: QPushButton, mount_id: int, slot: int) -> None:
        """What the button looks like, all but the text on it."""
        col = CAM_COLORS[mount_id]
        border, full, there = self._state_of(mount_id, slot)

        named = self._label_text(mount_id, slot) != str(slot + 1)
        empty = border == BORDER_EMPTY
        if there:
            words = "#FFFFFF"
        elif not empty or (named and not self._connected[mount_id]):
            words = col["btn_text"]             # an offline row is darkened as a whole
        else:
            words = _dimmed(col["btn_text"], _NAME_DIM if named else _NUMBER_DIM)

        most  = max(btn.LEAST, round(self._btn_h * (_NUMBER_FRAC if empty and not named
                                                    else _NAME_FRAC)))
        width = self._border if full else max(2, round(self._border * _THIN_FRAC))
        sheet = _btn_stylesheet(col["btn_bg"], words, border, width, self._radius)
        # Mostly nothing is new, and the statuses come ten times a second.
        if sheet != btn.styleSheet():
            btn.setStyleSheet(sheet)
        if most != btn.most:
            btn.most = most
            btn.update()

    def _state_of(self, mount_id: int, slot: int) -> tuple[str, bool, bool]:
        """Its border's colour, whether that has its full width, and whether the camera is
        there, or looks at the subject."""
        # An offline mount shows nothing.  The overlay is only ~59% opaque, so
        # anything painted underneath stays legible through it, and STATUS is
        # relayed by the hub whether or not this app considers the mount
        # connected — so a row could sit dimmed while displaying real stored
        # positions and a real speed.  Half-lit is the one state the operator
        # cannot read: it looks like a mount they can drive.
        #
        # The masks are still stored by update_slot_masks(); only the drawing
        # waits.  set_mount_connected(True) repaints from them immediately.
        if not self._connected.get(mount_id, False):
            return BORDER_EMPTY, False, False

        flash = BORDER_FLASH_A if self._flash_on else BORDER_FLASH_B

        if self._look_at_mode[mount_id]:
            if slot >= 8:                       # the arrows, ◀ and ▶
                side = 'left' if slot == 8 else 'right'
                now  = self._la_arrow_state[mount_id]
                if now == side + '_moving':
                    return flash, False, False
                return (BORDER_AT if now == side + '_done' else BORDER_ARROW), False, False
            # The subjects.  Border colour only — the background never changes.
            if not self._has_subject(mount_id, slot):
                return BORDER_EMPTY, False, False
            if self._active_la_subj[mount_id] == slot:
                return BORDER_AT, True, True
            return BORDER_STORED, False, False

        # Positions
        if self._mode == MODE_CLEAR and slot in self._clear_selected[mount_id]:
            return BORDER_CLEAR_SELECTED, True, False
        if not self._slot_occupied[mount_id] & (1 << slot):
            return BORDER_EMPTY, False, False
        if self._target_slot[mount_id] == slot:
            return flash, True, False
        if self._slot_at[mount_id] & (1 << slot):
            return BORDER_AT, True, True
        return BORDER_STORED, False, False

    def refresh_row(self, mount_id: int) -> None:
        for slot in range(10):
            self.refresh_button(mount_id, slot)

    def _refresh_all_rows(self) -> None:
        for mid in self._row_containers:
            self.refresh_row(mid)

    # ------------------------------------------------------------------
    # Flash timer
    # ------------------------------------------------------------------

    def _on_flash(self) -> None:
        self._flash_on = not self._flash_on
        for mid in self._row_containers:
            if self._target_slot[mid] is not None or \
               self._la_arrow_state[mid] in ('left_moving', 'right_moving'):
                self.refresh_row(mid)

    # ------------------------------------------------------------------
    # Click handlers
    # ------------------------------------------------------------------

    def _make_click_handler(self, mount_id: int, slot: int):
        def handler():
            # Arrow buttons (slots 8-9) are handled by pressed/released — ignore click
            if self._look_at_mode[mount_id] and slot >= 8:
                return

            # Subject buttons (slots 0-7 on look-at mounts)
            if self._look_at_mode[mount_id]:
                has_subj = self._has_subject(mount_id, slot)
                if self._mode == MODE_CLEAR:
                    if has_subj:
                        self.clear_requested.emit(mount_id, slot)
                elif self._mode == MODE_LABEL_EDIT:
                    self._edit_label(mount_id, slot, has_subj)
                elif self._mode == MODE_SET:
                    self.calibrate_subject_requested.emit(mount_id, slot)
                elif self._mode == MODE_MOVE:
                    self.look_at_subject_selected.emit(mount_id, slot)
                return

            # Normal position-slot behaviour
            occupied = bool(self._slot_occupied[mount_id] & (1 << slot))
            if self._mode == MODE_CLEAR:
                # Immediate delete — only act on occupied slots.
                if occupied:
                    self.clear_requested.emit(mount_id, slot)
            elif self._mode == MODE_MOVE:
                if occupied:
                    self.recall_requested.emit(mount_id, slot)
            elif self._mode == MODE_SET:
                self.store_requested.emit(mount_id, slot)
            elif self._mode == MODE_LABEL_EDIT:
                self._edit_label(mount_id, slot, occupied)
        return handler

    def _make_arrow_press(self, mount_id: int, slot: int):
        def handler():
            if not self._has_slider[mount_id] or slot not in (8, 9):
                return
            # ◀/▶ exist only in look-at mode.  Anywhere else this same button
            # is slot 9 or 10, its click recalls, and nothing else may happen:
            # with look-at off a press used to reach the arrow handler too,
            # which then had to guess look-at was off from there being no
            # subject — and a press now starts a slide even without one.
            if not self._look_at_mode[mount_id]:
                return
            direction = -1 if slot == 8 else +1
            self.slider_jog_started.emit(mount_id, direction)
        return handler

    def _make_arrow_release(self, mount_id: int, slot: int):
        def handler():
            if not self._has_slider[mount_id] or slot not in (8, 9):
                return
            self.slider_jog_stopped.emit(mount_id)
        return handler

    def _make_edit_handler(self, mount_id: int, slot: int):
        def handler(_pos):
            occupied = bool(self._slot_occupied[mount_id] & (1 << slot))
            self._edit_label(mount_id, slot, occupied)
        return handler

    def _edit_label(self, mount_id: int, slot: int, occupied: bool) -> None:
        # The name the button shows, stored position or not.  It comes up
        # selected, so typing replaces it.
        cur = self._store.get_label(mount_id, slot)
        # Touchscreen-only PC: get_text() shows the on-screen keyboard for the
        # dialog and closes it as soon as it commits (OK / Enter / Return).
        text, ok = virtual_keyboard.get_text(
            self, "Edit Label",
            f"Label for Camera {mount_id}, Position {slot + 1}:\n"
            f"(Clear to delete slot)",
            cur)
        if not ok:
            return
        if text.strip() == "" and occupied:
            # Blank input on an occupied slot → confirm delete
            if yes_or_no(self, "Delete slot?",
                         f"Clear Camera {mount_id} position {slot + 1} from the mount?"):
                self._store.set_label(mount_id, slot, str(slot + 1))
                self.clear_requested.emit(mount_id, slot)
        else:
            # Never store an empty string — fall back to the numeric default.
            label = text.strip() or str(slot + 1)
            self._store.set_label(mount_id, slot, label)
            self.refresh_button(mount_id, slot)
            self.label_edited.emit(mount_id, slot, label)

    def _make_pt_handler(self, mount_id: int):
        def handler(preset: int):
            self.pt_preset_changed.emit(mount_id, preset)
        return handler

    def _make_sl_handler(self, mount_id: int):
        def handler(preset: int):
            # Never act on the slider dial for a mount with no slider (the dial
            # is disabled too, so this is belt-and-braces).
            if not self._has_slider[mount_id]:
                return
            self.sl_preset_changed.emit(mount_id, preset)
        return handler
