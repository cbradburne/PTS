"""
EStopButton — large, always-visible emergency stop button.

Sends E-STOP broadcast to all mounts immediately (bypasses send queue).
Connect to `pressed`: a stop does not wait for the finger to come off again, and is
not taken back if it slides away first.

EStopGuard — keeps it working while its own window gets no clicks.
"""
from __future__ import annotations

from PyQt6 import sip
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget
from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PyQt6.QtGui import QFont

_LOOK_MS = 100


class EStopButton(QPushButton):

    def __init__(self, parent=None):
        super().__init__("■  E-STOP", parent)
        self.setFixedHeight(52)
        self.setMinimumWidth(120)
        font = QFont()
        font.setPointSize(13)
        font.setBold(True)
        self.setFont(font)
        self.setStyleSheet("""
            QPushButton {
                background: #B71C1C;
                color: white;
                border: 2px solid #FF1744;
                border-radius: 8px;
            }
            QPushButton:pressed {
                background: #7F0000;
                border-color: #B71C1C;
            }
        """)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def stand_in(self, owner: QWidget) -> EStopButton:
        """Another one just like it, in a window of its own that belongs to `owner`.
        Pressing it presses this one."""
        b = EStopButton(owner)
        b.setWindowFlags(Qt.WindowType.Tool
                         | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        b.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        b.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        # macOS hides a Tool window while another app is in front, and the click that
        # brings this app back would be lost on the blocked window.
        b.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)
        # Enter and Space belong to the window it stands in for, never to it.
        b.setAutoDefault(False)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.pressed.connect(self.click)
        return b


class EStopGuard(QObject):
    """Keeps the E-STOP alive while the window it is in gets no clicks.

    A modal window takes them all: with Find Limits open the E-STOP was in plain sight
    and did nothing (2026-12-23, with a zoom motor running into the end of its lens).
    Only what belongs to the modal window still gets them.  So an E-STOP that does is
    put exactly on top of the blocked one, whichever window it is that blocks it.

    And a Mac uses up the click that closes a pulled-down list.  On the E-STOP, it
    is a press all the same.
    """

    def __init__(self, button: EStopButton, window: QWidget) -> None:
        super().__init__(window)
        self._button = button
        self._window = window
        self._stand_in: EStopButton | None = None
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._look)
        self._timer.start(_LOOK_MS)

    def _look(self) -> None:
        pulled_down = QApplication.activePopupWidget()
        if pulled_down is not None:
            pulled_down.installEventFilter(self)      # is on it once, however often
        if self._stand_in is not None and sip.isdeleted(self._stand_in):
            self._stand_in = None                     # it went with its owner
        by = QApplication.activeModalWidget()
        if by is None or not self._button.isVisible() or self._window.isMinimized():
            self._drop()
            return
        # Python has no lasting object for a window it did not make, so "is" would call
        # it another one every time.
        if (self._stand_in is None
                or sip.unwrapinstance(self._stand_in.parentWidget()) != sip.unwrapinstance(by)):
            self._drop()
            self._stand_in = self._button.stand_in(by)
        at = QRect(self._button.mapToGlobal(QPoint(0, 0)), self._button.size())
        if self._stand_in.geometry() != at:
            # Not move(): before it is shown that leaves room for a title bar it has not got.
            self._stand_in.setGeometry(at)
        if not self._stand_in.isVisible():
            self._stand_in.show()

    def _drop(self) -> None:
        if self._stand_in is not None:
            self._stand_in.hide()
            self._stand_in.deleteLater()
            self._stand_in = None

    def eventFilter(self, pulled_down, event) -> bool:
        # A press outside the list comes here first, and on a Mac nowhere else.
        if event.type() != QEvent.Type.MouseButtonPress:
            return False
        at = QApplication.widgetAt(event.globalPosition().toPoint())
        if at is None or at not in (self._button, self._stand_in):
            return False
        self._button.click()
        # Elsewhere Qt gives it to the button as well, once the list is gone: not twice.
        pulled_down.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay, True)
        pulled_down.close()
        return True
