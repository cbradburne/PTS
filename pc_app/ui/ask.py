"""
Questions the app asks and things it has to say, in a window of Qt's own.

On a Mac, QMessageBox is the system's alert, and while that is up no other window of the
app gets a click: not even the E-STOP that EStopGuard (widgets/estop_button.py) puts on
top of the blocked one.  So ask through here, never with QMessageBox's own functions.
"""
from __future__ import annotations

from PyQt6.QtWidgets import QMessageBox, QWidget


def message_box(parent: QWidget | None) -> QMessageBox:
    box = QMessageBox(parent)
    box.setOption(QMessageBox.Option.DontUseNativeDialog)
    return box


def tell(parent: QWidget | None, title: str, text: str) -> None:
    box = message_box(parent)
    box.setIcon(QMessageBox.Icon.Information)
    box.setWindowTitle(title)
    box.setText(text)
    box.exec()
    box.deleteLater()


def yes_or_no(parent: QWidget | None, title: str, text: str) -> bool:
    box = message_box(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle(title)
    box.setText(text)
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.exec()
    yes = box.standardButton(box.clickedButton()) == QMessageBox.StandardButton.Yes
    box.deleteLater()
    return yes
