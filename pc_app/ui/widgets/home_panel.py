"""
Home Zoom, Home Slider and Ref 0/0: the three things a mount is asked for each time it has
been switched on, the most used first.

  CamButton    a camera's button at the top of the main window: held, it opens
  HomePanel    the three buttons for that camera, right under it
  HomeButtons  what the panel and the first page of Config share: the buttons of one camera
               or of several, kept at what their mounts say

The border of each button, in the grid's colours:
  Green        — done since the mount was switched on
  Yellow/dark  — being homed, or waiting for the other axis (1 Hz flash)
  Red          — the last homing found no end stop
  Grey         — not done, or not known
"""
from __future__ import annotations

import functools

from PyQt6.QtWidgets import QFrame, QPushButton, QVBoxLayout, QWidget
from PyQt6.QtCore import QEvent, QObject, QPoint, QTimer, Qt, pyqtSignal

from comms.homing import Homed
from comms.mount_manager import MountManager
from comms.protocol import Axis, MountFlag
from ui.ask import yes_or_no
from ..ui_scale import px as _px, scaled_style as _scaled_style
from .estop_button import EStopButton
from .position_grid import (BORDER_AT, BORDER_EMPTY, BORDER_FLASH_A, BORDER_FLASH_B,
                            CAM_COLORS)

REF  = None                                   # in the place of an axis
WHAT = ((Axis.ZOOM, "Home Zoom"), (Axis.SLIDER, "Home Slider"), (REF, "Ref 0/0"))

BORDER_FAILED = "#F44336"

_BORDER = {Homed.NOT: BORDER_EMPTY, Homed.YES: BORDER_AT, Homed.FAILED: BORDER_FAILED}


class CamButton(QPushButton):
    """A camera's button.  Held for half a second it is no press: it says `held` instead,
    if `can_hold` has nothing against it.  So does a click with the right button, which is
    also what Windows can make of a long touch, once the finger is off the screen."""

    held    = pyqtSignal()
    HOLD_MS = 500
    TIP     = "Hold it for Home Zoom, Home Slider and Ref 0/0"

    def __init__(self, can_hold, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setToolTip(self.TIP)
        self._can_hold = can_hold
        self._was_held = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self.HOLD_MS)
        self._timer.timeout.connect(self._on_hold)

    def _on_hold(self) -> None:
        if self.isDown() and self._can_hold():         # neither let go of, nor slid off
            self._was_held = True
            self.setDown(False)               # so letting go of it is no click
            self.held.emit()

    def mousePressEvent(self, event) -> None:
        self._was_held = False
        super().mousePressEvent(event)
        if self.isDown():
            self._timer.start()

    def mouseMoveEvent(self, event) -> None:
        if not self._was_held:                # it would be down again
            super().mouseMoveEvent(event)

    def contextMenuEvent(self, event) -> None:
        if self._can_hold():
            self.held.emit()


class _HomeButton(QPushButton):

    def __init__(self, cam: int, axis: Axis | None, text: str, look) -> None:
        super().__init__(text)
        self.cam, self.axis = cam, axis
        self._look, self._border = look, ""

    def show_border(self, colour: str) -> None:
        if colour != self._border:
            self._border = colour
            self.setStyleSheet(self._look(colour))


class HomeButtons(QObject):
    """`home(cam, axis)` is what sends a homing."""

    FLASH_MS = 500

    def __init__(self, mm: MountManager, home, parent: QWidget) -> None:
        super().__init__(parent)
        self._mm, self._home = mm, home
        self._buttons: list[_HomeButton] = []
        self._lit = True
        self._flash = QTimer(self)
        self._flash.setInterval(self.FLASH_MS)
        self._flash.timeout.connect(self._on_flash)
        for told in (mm.homing_changed, mm.mount_status_updated,
                     mm.mount_connected, mm.mount_disconnected, mm.config_report_received):
            told.connect(self._refresh)

    def clear(self) -> None:
        self._buttons = []

    def make(self, cam: int, axis: Axis | None, text: str, look) -> QPushButton:
        """`look(border)` is its stylesheet."""
        button = _HomeButton(cam, axis, text, look)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)      # Enter and Space are for others
        button.clicked.connect(lambda _=False: self._on_click(button))
        self._buttons.append(button)
        self._show(button)
        return button

    def ask(self) -> None:
        """Have the mounts say how they stand: one may have restarted, and nobody noticed."""
        for cam in {b.cam for b in self._buttons}:
            if self._mm.state(cam).connected:
                self._mm.send_get_state(cam)

    def _on_click(self, button: _HomeButton) -> None:
        if button.axis is not REF:
            self._home(button.cam, button.axis)
        elif self._ref_is_meant(button):
            self._mm.send_set_ref(button.cam)              # here, not at a subject

    def _ref_is_meant(self, button: _HomeButton) -> bool:
        """It changes where every subject of the camera is looked for, so one tap beside
        the button that was meant must not do it.  Without a reference there are none: the
        mount has restarted since this app heard of them."""
        st = self._mm.state(button.cam)
        taught = sum(1 for s in st.subjects if s and s.valid)
        return not (taught and st.flags & MountFlag.REF_SET) or yes_or_no(
            button.window(), "Ref 0/0",
            f"Camera {button.cam} has {'a subject' if taught == 1 else f'{taught} subjects'} taught, "
            "aimed from the 0/0 it has now.\n\n"
            "With another 0/0 it will miss them, unless it points exactly where it did then.\n\n"
            "Make this 0/0?")

    def _refresh(self, cam: int, _report=None) -> None:
        for button in self._buttons:
            if button.cam == cam:
                self._show(button)

    def _on_flash(self) -> None:
        self._lit = not self._lit
        if not self._any_running():
            self._flash.stop()
        for button in self._buttons:
            self._show(button)

    def _show(self, button: _HomeButton) -> None:
        st = self._mm.state(button.cam)
        there = st.connected and not st.unresponsive
        if button.axis is REF:
            how = Homed.YES if st.flags & MountFlag.REF_SET else Homed.NOT
        else:
            # A mount without a slider, and one that zooms over LANC, home nothing.
            report = st.last_config_report
            there = there and (st.has_slider if button.axis == Axis.SLIDER
                               else not (report and report.lanc_zoom))
            how = self._mm.homed(button.cam, button.axis)
        button.setEnabled(there)
        if there and how == Homed.RUNNING:
            if not self._flash.isActive():
                self._lit = True
                self._flash.start()
            button.show_border(BORDER_FLASH_A if self._lit else BORDER_FLASH_B)
        else:
            button.show_border(_BORDER[how] if there else BORDER_EMPTY)

    def _any_running(self) -> bool:
        return any(b.axis is not REF and self._mm.homed(b.cam, b.axis) == Homed.RUNNING
                   for b in self._buttons)


@_scaled_style
def _button_look(cam: int, border: str) -> str:
    c = CAM_COLORS[cam]
    return f"""
        QPushButton {{
            background: {c["btn_bg"]}; color: {c["btn_text"]};
            border: 6px solid {border}; border-radius: 20px;
            font-size: 28px; font-weight: bold; padding: 6px 20px;
        }}
        QPushButton:pressed {{ background: #111111; }}
        QPushButton:disabled {{ color: #555555; }}
    """


@_scaled_style
def _panel_look(cam: int) -> str:
    c = CAM_COLORS[cam]
    return f"""
        HomePanel {{
            background: {c["row_bg"]}; border: 4px solid {c["accent"].name()};
            border-radius: 20px;
        }}
    """


class HomePanel(QFrame):
    """The popup.  It stays open after a press, for the next one.  A press beside it closes
    it and does nothing else, since what is under it moves cameras; but the E-STOP and the
    other cameras' buttons do what they are for."""

    def __init__(self, mm: MountManager, parent: QWidget) -> None:
        super().__init__(parent)
        self._under: CamButton | None = None
        self._window = None                       # the one whose presses it looks at
        self._buttons = HomeButtons(mm, mm.send_find_home, self)
        self._column = QVBoxLayout(self)
        self._column.setContentsMargins(*[_px(14)] * 4)
        self._column.setSpacing(_px(10))
        self.cam = 0
        mm.mount_disconnected.connect(self._on_gone)
        self.hide()

    def open_under(self, button: CamButton, cam: int) -> None:
        self.hide()
        self._under, self.cam = button, cam
        while self._column.count():
            old = self._column.takeAt(0).widget()
            if old:
                old.hide()
                old.deleteLater()
        for axis, text in WHAT:
            if axis is REF:
                self._column.addSpacing(_px(14))  # apart: it is not a homing
            made = self._buttons.make(cam, axis, text, functools.partial(_button_look, cam))
            made.setFixedHeight(_px(76))
            self._column.addWidget(made)
        self.setStyleSheet(_panel_look(cam))
        self._place()
        self.show()
        self.raise_()
        self._buttons.ask()

    def _place(self) -> None:
        room, gap = self.parentWidget().rect(), _px(6)
        size = self.sizeHint()
        width = max(size.width(), self._under.width())
        at = self._under.mapTo(self.parentWidget(), QPoint(0, 0))
        x = at.x() + (self._under.width() - width) // 2
        x = max(gap, min(x, room.width() - width - gap))
        self.setGeometry(x, at.y() + self._under.height() + gap, width, size.height())

    def _on_gone(self, cam: int) -> None:
        if cam == self.cam:
            self.hide()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._under.setToolTip("")                # it would lie over the first button
        self._window = self.window().windowHandle()
        if self._window is not None:
            self._window.installEventFilter(self)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._buttons.clear()                     # made anew each time it opens
        if self._under is not None:               # it is hidden once while it is being made
            self._under.setToolTip(CamButton.TIP)
        if self._window is not None:
            self._window.removeEventFilter(self)
            self._window = None

    def eventFilter(self, window, event) -> bool:
        if event.type() not in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            return False
        at = self.window().childAt(event.position().toPoint())
        if at is self or (at is not None and self.isAncestorOf(at)):
            return False
        self.hide()
        return not (isinstance(at, EStopButton)
                    or (isinstance(at, CamButton) and at is not self._under))
