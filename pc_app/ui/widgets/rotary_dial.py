"""
RotaryDial — a camera's speed, one of four presets.

Visual: a large number in an arc of the camera's colour that grows with the speed, and
what it is the speed of under it.  The web app has the same dial.
Interaction: tap anywhere to advance preset 1→2→3→4→1.
             right-click to go backwards.

The arc sweeps from ~7 o'clock to ~5 o'clock (300° range).
"""
from __future__ import annotations

from PyQt6.QtWidgets import QWidget
from PyQt6.QtCore import pyqtSignal, Qt, QEvent, QRectF
from PyQt6.QtGui import QPainter, QColor, QPen


# Arc extents in degrees, measured clockwise from 12 o'clock
ARC_START  = 210   # 7 o'clock
ARC_SPAN   = 300   # total sweep, to 5 o'clock

TRACK_COLOUR   = QColor("#3A3A3A")
ACTIVE_COLOUR  = QColor("#4FC3F7")
NUMBER_COLOUR  = QColor("#FFFFFF")
LABEL_COLOUR   = QColor("#A9B4B9")
OFF_COLOUR     = QColor("#555555")

# Of the dial's side.
_R_FRAC      = 0.36                # the middle of the arc
_ARC_FRAC    = 0.10                # its thickness
_UP_FRAC     = 0.05                # how far it stands above the middle, for the label
_NUMBER_FRAC = 0.36
_LABEL_FRAC  = 0.135
_LABEL_MIN   = 8                   # px


class RotaryDial(QWidget):
    """
    4-preset dial. Emits preset_changed(int) when it is tapped.
    preset is 1–4 (1 = slowest, 4 = fastest).
    """

    preset_changed = pyqtSignal(int)

    def __init__(self, accent_colour: QColor = ACTIVE_COLOUR, label: str = "", parent=None):
        super().__init__(parent)
        self._label   = label
        self._preset  = 0          # 0 = disconnected/unknown, 1-4 = active
        self._accent  = accent_colour
        # A floor, not a size.  72 was large enough to set the whole grid's
        # minimum height once the dials started scaling with the row, which
        # stopped a window shrinking after it had been shown on a big screen.
        self.setMinimumSize(48, 48)
        self.setMaximumSize(90, 90)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    @property
    def preset(self) -> int:
        return self._preset

    @preset.setter
    def preset(self, value: int) -> None:
        value = max(0, min(4, value))
        if value != self._preset:
            self._preset = value
            self.update()

    # ------------------------------------------------------------------
    # Paint
    # ------------------------------------------------------------------

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Disabled (e.g. the slider dial on a mount with no slider) renders
        # exactly like a disconnected dial: preset 0 — grey track, no fill, "–"
        # in the centre.  Qt also blocks mouse events on a disabled widget, so
        # it can't be tapped.  _preset is left untouched so the real value
        # returns if the dial is ever re-enabled.
        preset = self._preset if self.isEnabled() else 0

        side   = min(self.width(), self.height())
        cx, cy = self.width() / 2, self.height() / 2 - side * _UP_FRAC
        r      = side * _R_FRAC

        self._draw_arc(p, cx, cy, r, side * _ARC_FRAC, TRACK_COLOUR, ARC_SPAN)
        # 4 equal segments; preset=1 fills the first so it never looks zero.
        if preset:
            self._draw_arc(p, cx, cy, r, side * _ARC_FRAC, self._accent.lighter(125),
                           preset * ARC_SPAN / 4)

        font = self.font()
        font.setBold(True)
        font.setPixelSize(round(side * _NUMBER_FRAC))
        p.setFont(font)
        p.setPen(NUMBER_COLOUR if preset else OFF_COLOUR)
        p.drawText(QRectF(cx - r, cy - r, 2 * r, 2 * r), Qt.AlignmentFlag.AlignCenter,
                   str(preset) if preset else "–")

        font.setBold(False)
        font.setPixelSize(max(_LABEL_MIN, round(side * _LABEL_FRAC)))
        p.setFont(font)
        p.setPen(LABEL_COLOUR if preset else OFF_COLOUR)
        p.drawText(QRectF(0, cy + r, self.width(), self.height() - cy - r),
                   Qt.AlignmentFlag.AlignCenter, self._label)

    @staticmethod
    def _draw_arc(p: QPainter, cx: float, cy: float, r: float, thick: float,
                  colour: QColor, span: float) -> None:
        """`span` degrees of it, clockwise from its start."""
        p.setPen(QPen(colour, thick, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        # Qt counts in 16ths of a degree, from 3 o'clock and anticlockwise.
        p.drawArc(QRectF(cx - r, cy - r, 2 * r, 2 * r),
                  round((90 - ARC_START) * 16), round(-span * 16))

    # ------------------------------------------------------------------
    # Interaction
    # ------------------------------------------------------------------

    def changeEvent(self, event):
        # Repaint when enabled/disabled toggles so the greyed (preset-0) look
        # applies immediately.
        if event.type() == QEvent.Type.EnabledChange:
            self.update()
        super().changeEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._advance(+1)
        elif event.button() == Qt.MouseButton.RightButton:
            self._advance(-1)

    def _advance(self, direction: int) -> None:
        new_preset = (self._preset - 1 + direction) % 4 + 1
        # Don't update self._preset here — the dial only moves when the mount
        # confirms the change via a STATUS packet (active_pt/sl_preset field).
        # That drives set_pt_preset / set_sl_preset → dial.preset setter → repaint.
        self.preset_changed.emit(new_preset)
