"""ZoomTravelAnim — the same eight-frame sketch for the zoom: a camera, and the
picture it takes.

Find Limits on the zoom turns a lens ring, and the carriage on its rail said
nothing about that.  Here the lens grows and its angle of view narrows, from
three people in the picture to one that fills it, and back.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, QRectF, QPointF
from PyQt6.QtGui import QPainter, QPainterPath, QPen, QBrush, QColor

from ui.widgets.slider_travel_anim import TravelAnim


_HEAD = 0.21                # its radius, of a person's height


def _person(cx: float, top: float, h: float) -> QPainterPath:
    """Head and shoulders, `h` high, cut off straight at the bottom."""
    r    = h * _HEAD
    head = QPainterPath()
    head.addEllipse(QPointF(cx, top + r), r, r)
    body = QPainterPath()
    body.addRoundedRect(QRectF(cx - 1.95 * r, top + 2.25 * r, 3.9 * r, 6 * r),
                        1.7 * r, 1.7 * r)
    box  = QPainterPath()
    box.addRect(QRectF(cx - 2 * r, top, 4 * r, h))
    return head.united(body).intersected(box)


class ZoomTravelAnim(TravelAnim):
    """Zoomed out at the home end, zoomed in at the far one.

    That is how a find goes: home is the end against "zoom in", whichever way
    the lens is fitted (Invert zoom), and the far end comes second.  So a find
    that has finished leaves the lens zoomed in, and the picture with it.
    """

    ZOOM     = 3.4          # how many times bigger the person ends up
    PERSON_H = 15.0         # their height zoomed out
    APART    = 22.0         # how far off the two either side of them stand

    def _draw(self, p: QPainter, t: float, col: QColor) -> None:
        w, h  = self.width(), self.height()
        zoom  = self.ZOOM ** t      # the same step up from each frame to the next
        y     = h / 2.0
        # The middle half of the widget, like the slider's rail: the camera at
        # one end, its picture at the other.
        x0, x1 = w * 0.25, w * 0.75
        solid  = QPen(self._RAIL, 3)
        dotted = QPen(self._RAIL, 2, Qt.PenStyle.DotLine)

        # The camera from the side, its lens longer the further it is zoomed in.
        lens = 5.0 + 9.0 * t
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(col))
        p.drawRoundedRect(QRectF(x0, y - 8, 20, 16), 3, 3)
        p.drawRoundedRect(QRectF(x0 + 4, y - 12, 9, 6), 2, 2)
        p.drawRoundedRect(QRectF(x0 + 21, y - 5, lens, 10), 2, 2)

        # The picture: a 16:9 frame, and in it the people, growing about the
        # middle one's face.
        high  = h - 4.0
        frame = QRectF(x1 - high * 16 / 9, 2, high * 16 / 9, high)
        cx    = frame.center().x()
        size  = self.PERSON_H * zoom
        top   = y - 0.36 * size
        p.save()
        inside = frame.adjusted(2, 2, -2, -2)
        p.setClipRect(inside)
        # The two either side leave with their faces: a last bit of shoulder in
        # the corner looks like dirt at this size.
        if (self.APART - _HEAD * self.PERSON_H) * zoom < inside.width() / 2:
            p.setBrush(QBrush(self._RAIL))
            p.drawPath(_person(cx - self.APART * zoom, top, size))
            p.drawPath(_person(cx + self.APART * zoom, top, size))
        p.setBrush(QBrush(col))
        p.drawPath(_person(cx, top, size))
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(solid)
        for x, dx in ((frame.left(), 8), (frame.right(), -8)):
            for cy, dy in ((frame.top(), 8), (frame.bottom(), -8)):
                p.drawPolyline([QPointF(x + dx, cy), QPointF(x, cy), QPointF(x, cy + dy)])

        # What the lens takes in, narrowing as the picture closes in.
        a, b = QPointF(x0 + 24 + lens, y), frame.left() - 12
        half = (high / 2 - 3) / zoom
        p.setPen(dotted)
        p.drawLine(a, QPointF(b, y - half))
        p.drawLine(a, QPointF(b, y + half))
