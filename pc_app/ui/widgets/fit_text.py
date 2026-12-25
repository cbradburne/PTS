"""
Words as large as they fit.

  type_to_fit   the size of type for a text in a given room
  FitLabel      a message that takes the room it is given, and asks for none

One size for all had "Conductor" run into the border of its button, and a message small
enough for its longest text was too small to read (2026-12-25).
"""
from __future__ import annotations

import functools

from PyQt6.QtCore import QRectF, Qt, QTimer
from PyQt6.QtGui import QFont, QFontMetricsF
from PyQt6.QtWidgets import QLabel, QWidget


def type_to_fit(font: QFont, text: str, wide: int, high: int, most: int, least: int) -> int:
    """The size, in pixels and from `most` down to `least`, in which `text` fits into
    `wide` x `high`, broken between its words and nowhere else.  `least` if none does."""
    return _size(font.toString(), text, wide, high, most, least)


@functools.lru_cache(maxsize=1024)            # every button asks at every repaint
def _size(font: str, text: str, wide: int, high: int, most: int, least: int) -> int:
    f = QFont()
    f.fromString(font)
    wide -= 1                                 # painting may round otherwise than measuring
    for size in range(most, least, -1):
        f.setPixelSize(size)
        m = QFontMetricsF(f)
        if (max((m.horizontalAdvance(word) for word in text.split()), default=0) <= wide
                and m.boundingRect(QRectF(0, 0, wide, 10_000), int(Qt.TextFlag.TextWordWrap),
                                   text).height() <= high):
            return size
    return least


class FitLabel(QLabel):
    """A message on as many lines as it needs, in the largest type that fits.

    It asks the layout for `room` pixels whatever it says, so a long message moves
    nothing beside it.  Give it a stretch, and it takes all that is left over."""

    def __init__(self, colour: str, most: int, loud: int, least: int, room: int, high: int,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._colour = colour
        self._most, self._loud, self._least = most, loud, least
        self._is_loud = False
        self._gone = QTimer(self)
        self._gone.setSingleShot(True)
        self._gone.timeout.connect(self.clear)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setMinimumWidth(room)
        self.setFixedHeight(high)

    def setText(self, text: str) -> None:
        self.say(text)

    def say(self, text: str, colour: str = "", loud: bool = False, for_ms: int = 0) -> None:
        """`loud` is bold, and up to that size where there is the room.  `for_ms` is how
        long it stays, unless something else is said before; 0 is until then.  What goes
        by itself never takes the place of a loud one."""
        if for_ms and self._is_loud:
            return
        self._gone.stop()
        if for_ms:
            self._gone.start(for_ms)
        self._is_loud = loud
        self.setStyleSheet(f"color:{colour or self._colour};")
        super().setText(text)
        self._fit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        font, room = self.font(), self.contentsRect()
        font.setBold(self._is_loud)
        font.setPixelSize(type_to_fit(font, self.text(), room.width(), room.height(),
                                      self._loud if self._is_loud else self._most, self._least))
        self.setFont(font)
