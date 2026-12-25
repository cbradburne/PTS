"""
CV Track is missing a library: what it is for, and a button that installs it.

Not modal: the cameras and the E-STOP stay in reach, also while pip is at work.
"""
from __future__ import annotations

import os

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QLayout, QLineEdit, QProgressBar,
                             QPushButton, QVBoxLayout, QWidget)

from cv import libraries as lib

WIDTH = 460

FOR = {lib.PEOPLE: "finds the people in the picture (250 MB or more)",
       lib.OPENCV: "follows the person you click (about 50 MB)"}

_BTN = "QPushButton {{ background:{}; color:{}; border:none; border-radius:5px; padding:0 18px; }}"
MAIN_BTN, OTHER_BTN = _BTN.format("#1565C0", "white"), _BTN.format("#37474F", "#CFD8DC")


class LibraryDialog(QWidget):

    open_cv = pyqtSignal()                  # the CV window can come up now

    def __init__(self, parent: QWidget | None = None) -> None:
        # A QWidget with the Dialog flag, shown with show() and raise_(), as the CV window
        # is: that floats over a full-screen main window on a Mac.
        super().__init__(parent, Qt.WindowType.Dialog)
        self.setWindowTitle("CV Track")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("LibraryDialog { background: #1A1A1A; }")
        self._install: lib.Install | None = None
        self._placed = False
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._look)

        self._text = QLabel()
        self._text.setTextFormat(Qt.TextFormat.RichText)
        self._text.setWordWrap(True)
        self._text.setFixedWidth(WIDTH)
        self._text.setStyleSheet("font-size:14px;")
        self._bar = QProgressBar()
        self._bar.setRange(0, 0)            # it moves, but promises no end
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(6)
        self._says = QLabel()               # pip's own words
        self._says.setFixedWidth(WIDTH)
        self._says.setStyleSheet("color:#78909C; font-size:11px;")
        self._command = QLineEdit()
        self._command.setReadOnly(True)
        self._copy = self._button("Copy", OTHER_BTN, self._copy_command)
        by_hand = QHBoxLayout()
        by_hand.addWidget(self._command)
        by_hand.addWidget(self._copy)
        self._yes = self._button("Install", MAIN_BTN, self._start)
        self._no  = self._button("Not now", OTHER_BTN, self._without)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addStretch()
        buttons.addWidget(self._no)
        buttons.addWidget(self._yes)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
        for w in (self._text, self._bar, self._says):
            layout.addWidget(w)
        layout.addLayout(by_hand)
        layout.addLayout(buttons)
        self._ask()

    @staticmethod
    def _button(text: str, style: str, does) -> QPushButton:
        b = QPushButton(text)
        b.setFixedHeight(36)
        b.setStyleSheet(style)
        b.clicked.connect(does)
        return b

    # ---- What it shows ------------------------------------------------------------

    def _show(self, text: str, yes: str = "", no: str = "", busy: bool = False,
              command: str = "") -> None:
        self._text.setText(text)
        self._bar.setVisible(busy)
        self._says.setVisible(busy)
        self._command.setVisible(bool(command))
        self._command.setText(command)
        self._command.setCursorPosition(0)
        self._copy.setVisible(bool(command))
        self._copy.setText("Copy")
        for b, words in ((self._yes, yes), (self._no, no)):
            b.setText(words)
            b.setVisible(bool(words))

    def _ask(self) -> None:
        gone = lib.missing()
        one = len(gone) == 1
        items = "".join(f"<p style='margin:8px 0 0 14px'><b>{g}</b><br>{FOR[g]}</p>" for g in gone)
        self._show(f"CV Track needs {'a library that is' if one else 'two libraries that are'} "
                   f"not on this computer:{items}<p>Install {'it' if one else 'them'} from the "
                   f"internet (pypi.org) now?  The cameras stay under control meanwhile.</p>",
                   yes="Install", no="Not now")

    # ---- The buttons --------------------------------------------------------------

    def _start(self) -> None:
        if self._install is not None and self._install.state == lib.DONE:      # "Close"
            self.close()
        else:
            self._begin(get=True)

    def _without(self) -> None:
        """The picture and the target are of use without it.  Without any OpenCV there
        is no picture."""
        if lib.opencv()[0]:
            self._begin(get=False)
        else:
            self.close()

    def _begin(self, get: bool) -> None:
        self._says.setText("")
        self._install = lib.Install(get)
        self._timer.start()
        self._look()

    def _copy_command(self) -> None:
        QApplication.clipboard().setText(self._command.text())
        self._copy.setText("Copied")

    # ---- pip at work --------------------------------------------------------------

    def _look(self) -> None:
        at = self._install
        state = at.look()
        if state == lib.RUNNING:
            self._show(f"Installing <b>{at.library}</b>…" if at.library else "Opening CV Track…",
                       busy=True)
            self._says.setText(self._says.fontMetrics().elidedText(
                at.says, Qt.TextElideMode.ElideMiddle, WIDTH))
            return
        self._timer.stop()
        if state == lib.FAILED and at.get:
            by_hand = "<p>To do it by hand, close the app and type this in a terminal:</p>"
            self._show(_plain(at.why) + (by_hand if at.command else ""),
                       yes="Try again", no="Not now", command=at.command)
        elif not self.isVisible():
            self.deleteLater()              # closed meanwhile: nothing pops up now
        elif os.name == "nt" and at.get:
            # There, torch may fail when cv2 was not loaded before Qt, as it is at a start of
            # the app: Qt brings an older C++ library along (WinError 1114).
            self._show("Installed.<p>Close the app and start it again, then press CV Track.</p>",
                       yes="Close")
        else:
            self.close()
            self.open_cv.emit()

    # ---- Opening and closing ------------------------------------------------------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        main = self.parentWidget()
        if not self._placed and main is not None:
            self._placed = True
            at = main.frameGeometry().center() - self.rect().center()
            self.move(at.x(), at.y())

    def closeEvent(self, event) -> None:
        """While pip is at work this only hides: it goes on, and CV Track shows it again."""
        super().closeEvent(event)
        if self._install is None or self._install.state != lib.RUNNING:
            self.deleteLater()


def _plain(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;")
