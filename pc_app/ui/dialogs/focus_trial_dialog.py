"""FocusTrialDialog — the lens goes along with a look-at move (comms/focus_follow.py).

Three things to do, from top to bottom: map the lens, focus on the subjects, and switch it on.
Focusing is Auto Focus, or, where that misses, the Focus slider and then Set.  What has been
done, what is still missing and what is happening is said in words beside each, and those words
are the trial's own: this window only shows them.

Not modal, like Camera Control: the picture and the move buttons are what it is about.  And
what it has started goes on when it is closed.
"""
from __future__ import annotations

import time
from typing import Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSlider,
    QVBoxLayout,
)

from comms.focus_follow import STEP
from comms.mount_manager import MountManager
from ui.ui_scale import px, qss
from ui.widgets.position_grid import CAM_COLORS

_REFRESH_MS = 250
_WIDTH = 680
_FLASH_MS = 400                 # how long Auto Focus shows that it was sent
_PACE_MS = 200                  # the lens goes along while the slider is dragged, and gets no more than this

_HEAD = "color:#E6E8EC; font-size:17px; font-weight:bold;"
_TEXT = "color:#CFD3D8; font-size:15px;"
_NOTE = "color:#8A97A8; font-size:13px;"
_WARN = "color:#FFB74D; font-size:15px;"


def _button_style(ground: str) -> str:
    return qss(f"""
        QPushButton {{
            background: {ground}; color: white; font-size: 15px; font-weight: 600;
            border: none; border-radius: 6px; padding: 0 14px;
        }}
        QPushButton:disabled {{ background: #23272C; color: #6B7683; }}
        QPushButton:pressed  {{ background: #0D47A1; }}
    """)


class _FocusSlider(QSlider):
    """The lens from near to far.  One a finger can hit, and that the mouse wheel does not move."""

    def __init__(self) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self.setMinimumHeight(px(44))
        self.setStyleSheet(qss("""
            QSlider::groove:horizontal   { height:8px; background:#3A3F45; border-radius:4px; }
            QSlider::handle:horizontal   { width:22px; height:22px; margin:-8px 0; border-radius:12px;
                                           background:#E6E8EC; border:1px solid #10131a; }
            QSlider::handle:horizontal:pressed  { background:#BBDEFB; }
            QSlider::handle:horizontal:disabled { background:#4A525C; }
        """))

    def wheelEvent(self, event) -> None:
        event.ignore()


class FocusTrialDialog(QDialog):

    @classmethod
    def open(cls, mm: MountManager, mount_ids, parent) -> "FocusTrialDialog":
        """There is one of it: pressed again, it comes to the front."""
        there = parent.findChild(cls) if parent is not None else None
        dlg = there or cls(mm, mount_ids, parent)
        dlg.show()
        dlg.raise_()
        return dlg

    def __init__(self, mm: MountManager, mount_ids, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._mm = mm
        self._trial = mm.focus_trial()
        ids = list(mount_ids)
        # The first one with a camera to talk to.
        self._mount = next((i for i in ids if mm.cam_ble_state(i) is True), ids[0])
        self._asked = 0.0
        self.setWindowTitle("Focus trial")
        self.setMinimumWidth(px(_WIDTH))
        self.setStyleSheet("QDialog{background:#1b1d20;}")

        vl = QVBoxLayout(self)
        vl.setContentsMargins(px(18), px(14), px(18), px(16))
        vl.setSpacing(px(8))

        self._cams: dict[int, QPushButton] = {}
        if len(ids) > 1:
            row = QHBoxLayout()
            row.setSpacing(px(6))
            for i in ids:
                b = QPushButton(f"Cam {i}")
                b.setFixedHeight(px(48))
                b.clicked.connect(lambda _=False, i=i: self._choose(i))
                self._cams[i] = b
                row.addWidget(b)
            vl.addLayout(row)

        self._note(vl, "Keeps a look-at subject in focus while the mount moves. "
                       "It never moves the mount, only the lens.")

        self._head(vl, "Lens")
        self._lens = self._text(vl)
        self._map_btn, self._map = self._line(vl, "Map the lens", self._on_map)
        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(px(8))
        self._bar.setStyleSheet(qss(
            "QProgressBar{background:#2A3038; border:none; border-radius:4px;}"
            "QProgressBar::chunk{background:#1565C0; border-radius:4px;}"))
        # Its place stays when it is not there, so that nothing jumps.
        keep = self._bar.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self._bar.setSizePolicy(keep)
        vl.addWidget(self._bar)
        self._note(vl, "About a minute, and the picture goes in and out of focus meanwhile. "
                       "Once for each zoom you use.")

        self._head(vl, "Subjects")
        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(px(18))
        self._grid.setVerticalSpacing(px(4))
        self._grid.setColumnStretch(1, 1)
        vl.addLayout(self._grid)
        self._rows: list[tuple[QLabel, QLabel]] = []
        self._af_btn, self._press = self._line(vl, "Auto Focus", self._on_autofocus)
        self._slide(vl)
        self._set_btn, self._set = self._line(vl, "Set", self._on_set)
        self._note(vl, "Choose a subject, let the mount stand, and press Auto Focus. If that misses, move "
                       "the Focus slider until the subject is sharp, the last bit with Nearer and Farther, "
                       "and press Set. Best with the mount at both ends and in the middle, or at each of "
                       "the three aims while a subject is being taught.")

        self._head(vl, "Follow")
        self._on_btn, self._now = self._line(vl, "", self._on_follow)
        self._trouble = self._text(vl, _WARN)
        self._trouble.setMinimumHeight(2 * self._trouble.fontMetrics().lineSpacing())
        self._trouble.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        vl.addStretch(1)
        row = QHBoxLayout()
        note = QLabel("It goes on with this window closed, and after a restart of the app, until you "
                      "switch it off here.")
        note.setWordWrap(True)
        note.setStyleSheet(qss(_NOTE))
        row.addWidget(note, 1)
        close = QPushButton("Close")
        close.setFixedHeight(px(44))
        close.setMinimumWidth(px(110))
        close.setStyleSheet(_button_style("#37424F"))
        close.clicked.connect(self.close)
        row.addWidget(close)
        vl.addLayout(row)

        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)         # Return in here must not press one of them
        self._flash = QTimer(self)
        self._flash.setSingleShot(True)
        self._flash.setInterval(_FLASH_MS)
        self._flash.timeout.connect(self._show)
        self._wanted: Optional[float] = None    # where the lens is to go, and has not been sent yet
        self._pace = QTimer(self)
        self._pace.setSingleShot(True)
        self._pace.setInterval(_PACE_MS)
        self._pace.timeout.connect(self._send_focus)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._show)
        self._timer.start(_REFRESH_MS)
        self._choose(self._mount)

    # ---- built of ---------------------------------------------------------------------------

    def _head(self, vl, text: str) -> None:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet("color: #37474F;")
        vl.addWidget(line)
        label = QLabel(text)
        label.setStyleSheet(qss(_HEAD))
        vl.addWidget(label)

    def _text(self, vl, style: str = _TEXT) -> QLabel:
        label = QLabel("")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setStyleSheet(qss(style))
        label.ensurePolished()
        vl.addWidget(label)
        return label

    def _note(self, vl, text: str) -> None:
        self._text(vl, _NOTE).setText(text)

    @staticmethod
    def _button(caption: str, pressed) -> QPushButton:
        button = QPushButton(caption)
        button.setFixedSize(px(170), px(44))
        button.clicked.connect(pressed)
        return button

    def _slide(self, vl) -> None:
        """The Focus slider between its two buttons, and beside it where it is."""
        row = QHBoxLayout()
        row.setSpacing(px(14))
        self._steps = {}
        for caption, nearer in (("Nearer", True), ("Farther", False)):
            b = self._button(caption, lambda _=False, nearer=nearer: self._on_step(nearer))
            b.setFixedWidth(px(96))
            b.setAutoRepeat(True)
            b.setAutoRepeatInterval(_PACE_MS)
            self._steps[nearer] = b
        self._slider = _FocusSlider()
        self._slider.valueChanged.connect(self._on_slide)
        self._place = QLabel("")
        self._place.setStyleSheet(qss(_TEXT))
        self._place.setFixedWidth(px(108))
        self._place.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        row.addWidget(self._steps[True])
        row.addWidget(self._slider, 1)
        row.addWidget(self._steps[False])
        row.addWidget(self._place)
        vl.addLayout(row)

    def _line(self, vl, caption: str, pressed) -> tuple[QPushButton, QLabel]:
        """A button, and beside it what came of it."""
        row = QHBoxLayout()
        row.setSpacing(px(14))
        button = self._button(caption, pressed)
        row.addWidget(button)
        text = QVBoxLayout()
        row.addLayout(text, 1)
        vl.addLayout(row)
        label = self._text(text)
        label.setMinimumHeight(2 * label.fontMetrics().lineSpacing())
        label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        return button, label

    # ---- pressed ------------------------------------------------------------------------------

    @property
    def _of(self):
        return self._trial.of(self._mount)

    def _choose(self, mount_id: int) -> None:
        self._mount, self._wanted = mount_id, None
        for i, b in self._cams.items():
            col = CAM_COLORS.get(i, {"btn_bg": "#2A3038", "btn_text": "#E6E8EC"})
            border = col["accent"].name() if i == mount_id and "accent" in col else "#333333"
            b.setStyleSheet(qss(f"""
                QPushButton {{
                    background: {col['btn_bg']}; color: {col['btn_text']};
                    border: 4px solid {border}; border-radius: 12px;
                    font-size: 19px; font-weight: bold; padding: 2px 10px;
                }}
            """))
        self._show()

    def _on_map(self) -> None:
        if self._of.mapping:
            self._of.stop_map = "Stopped."
        else:
            self._trial.map_lens(self._mount)
        self._show()

    def _on_autofocus(self) -> None:
        self._wanted = None                     # the last of the slider would take the lens off again
        self._mm.send_cam_autofocus(self._mount)
        self._flash.start()
        self._show()

    def _on_slide(self, value: int) -> None:
        self._wanted = value * STEP
        self._place.setText(f"Focus {100 * self._wanted:.1f} %")
        if not self._pace.isActive():
            self._send_focus()

    def _on_step(self, nearer: bool) -> None:
        self._send_focus()                      # the last of the slider first
        place = self._of.step(nearer)
        if place is not None:
            self._mm.send_cam_focus(self._mount, place)
        self._show()

    def _send_focus(self) -> None:
        if self._wanted is not None:
            self._mm.send_cam_focus(self._mount, self._wanted)
            self._wanted = None
            self._pace.start()

    def _on_set(self) -> None:
        self._send_focus()
        self._trial.set_it(self._mount)
        self._show()

    def _on_follow(self) -> None:
        self._of.switch(not self._of.on)
        self._show()

    # ---- shown --------------------------------------------------------------------------------

    def _show(self) -> None:
        st, now = self._mm.state(self._mount), time.monotonic()
        if st.connected and now - max(st.position_at, self._asked) > 1.0:
            self._asked = now                   # how far away things are, on a mount that stands
            self._mm.ask_position(self._mount)

        of, s = self._of, self._of.shown()
        self._lens.setText(s.lens)
        self._map.setText(s.map)
        self._map_btn.setText("Stop" if s.mapping is not None else "Map the lens")
        self._map_btn.setEnabled(s.can_map or s.mapping is not None)
        self._map_btn.setStyleSheet(_button_style("#1565C0"))
        self._bar.setVisible(s.mapping is not None)
        self._bar.setValue(round(100 * (s.mapping or 0)))

        subjects = s.subjects or [("No subjects yet.", "Teach one as usual, and it is listed here.")]
        while len(self._rows) < len(subjects):
            pair = QLabel(), QLabel()
            for column, label in enumerate(pair):
                label.setTextFormat(Qt.TextFormat.PlainText)
                label.setStyleSheet(qss(_TEXT))
                self._grid.addWidget(label, len(self._rows), column)
            self._rows.append(pair)
        for i, pair in enumerate(self._rows):
            for label, text in zip(pair, subjects[i] if i < len(subjects) else ("", "")):
                label.setText(text)
                label.setVisible(i < len(subjects))
        self._af_btn.setEnabled(not s.missing)
        self._af_btn.setStyleSheet(_button_style("#43A047" if self._flash.isActive() else "#1565C0"))
        self._press.setText(s.press)
        # Where the lens is; or where somebody is taking it just now.
        place = s.focus if self._wanted is None else self._wanted
        if not self._slider.isSliderDown():
            self._slider.blockSignals(True)
            self._slider.setRange(*(round(x / STEP) for x in s.ends))
            self._slider.setValue(round((place or 0.0) / STEP))
            self._slider.blockSignals(False)
        self._place.setText("" if place is None else f"Focus {100 * place:.1f} %")
        for b in (*self._steps.values(), self._set_btn):
            b.setEnabled(s.can_focus)
            b.setStyleSheet(_button_style("#1565C0" if b is self._set_btn else "#37424F"))
        self._slider.setEnabled(s.can_focus)
        self._set.setText(s.set)

        self._on_btn.setText("Following: ON" if of.on else "Following: OFF")
        self._on_btn.setEnabled(of.on or s.can_follow)
        self._on_btn.setStyleSheet(_button_style("#1565C0" if of.on else "#37424F"))
        self._now.setText(s.now)
        self._trouble.setText(s.trouble)

        # As tall as the text needs: Qt squeezes labels that have grown in an open window.
        self.layout().invalidate()
        need = self.layout().totalHeightForWidth(self.minimumWidth())
        self.setMinimumHeight(max(self.minimumHeight(), need))
