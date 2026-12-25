"""
Config > Mounts > "Location": which cameras are where, on which inputs of which switcher,
and at which of the locations this PC is.

The hub keeps the locations, for every screen (comms/locations.py); where this PC is, it
keeps itself (config/here.py).  A change counts as soon as it is made: Enter, the next
field, or OK.
"""
from __future__ import annotations

import time
from dataclasses import replace
from typing import Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
                             QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from comms import locations, on_air
from ui.ask import yes_or_no

GREY, GREEN, AMBER, RED = "#8a97a8", "#4caf7d", "#e0a030", "#e06060"

INTRO = (
    "The cameras shown here, from the top, and the input of the switcher each of them is on.  "
    "From the switcher, a Blackmagic ATEM on the hub's network, every screen has its red border "
    "round the camera on air and its green one round the camera on preview.  Without its address "
    "Companion can tell the hub, over OSC.\n"
    "A foyer, say, with cameras and a switcher of its own is another location.  Every PC, phone "
    "and display is told once at which one it is.")


class LocationBox(QGroupBox):
    ASK_MS    = 2000
    NO_ANSWER = 5.0                      # seconds: a hub from before the locations

    def __init__(self, mm, bridge, here, parent: Optional[QWidget] = None) -> None:
        super().__init__("Location", parent)
        self._mm, self._bridge, self._here = mm, bridge, here
        self._number = here.number       # the one in the fields
        self._added  = -1                # one just asked for, to be shown when it is there
        self._wrong  = ""                # why what is in the fields was not sent
        self._asked_since = 0.0

        intro = QLabel(INTRO)
        intro.setWordWrap(True)

        self._which = QComboBox()
        self._which.setMinimumWidth(170)
        self._which.activated.connect(self._on_which)
        self._here_box = QCheckBox("This PC is here")
        self._here_box.clicked.connect(self._choose)
        self._add = QPushButton("Add")
        self._add.setToolTip("Another location, with cameras of its own")
        self._add.clicked.connect(self._on_add)
        self._remove = QPushButton("Remove")
        self._remove.clicked.connect(self._on_remove)
        top = QHBoxLayout()
        for w in (self._which, self._here_box):
            top.addWidget(w)
        top.addStretch(1)
        for b in (self._add, self._remove):
            b.setFixedHeight(30)
            top.addWidget(b)

        self._name = QLineEdit()
        self._name.setMaxLength(locations.NAME_LEN)
        self._address = QLineEdit()
        self._address.setPlaceholderText("none, for example 192.168.10.240")
        for edit in (self._name, self._address):
            edit.editingFinished.connect(self.apply)

        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        for row, text in enumerate(("Name:", "Switcher's IP address:", "Camera number:", "On input:")):
            label = QLabel(text)
            label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(label, row, 0)
        grid.addWidget(self._name, 0, 1, 1, locations.CAMS)
        grid.addWidget(self._address, 1, 1, 1, locations.CAMS)
        self._cams   = [self._spin(locations.CAM_MAX) for _ in range(locations.CAMS)]
        self._inputs = [self._spin(99) for _ in range(locations.CAMS)]
        for i in range(locations.CAMS):
            grid.addWidget(self._cams[i], 2, i + 1)
            grid.addWidget(self._inputs[i], 3, i + 1)
            grid.setColumnStretch(i + 1, 1)

        self._state = QLabel()
        self._state.setWordWrap(True)
        self._test = QPushButton("Test")
        self._test.setFixedHeight(30)
        self._test.setMinimumWidth(104)
        self._test.setToolTip("Each of its cameras in turn, green and then red, on every screen")
        self._test.clicked.connect(lambda: self._mm.test_on_air(self._number))
        last = QHBoxLayout()
        last.addWidget(self._state, 1)
        last.addWidget(self._test)

        vl = QVBoxLayout(self)
        vl.addWidget(intro)
        vl.addLayout(top)
        vl.addLayout(grid)
        vl.addLayout(last)

        self._mm.location_heard.connect(self._heard)
        self._timer = QTimer(self)
        self._timer.setInterval(self.ASK_MS)
        self._timer.timeout.connect(self._ask)
        self._heard()

    def _spin(self, most: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(0, most)
        spin.setSpecialValueText("none")
        spin.setKeyboardTracking(False)                  # at the end of it, not per digit
        spin.valueChanged.connect(self.apply)
        return spin

    # Asked only while somebody looks at it.
    def showEvent(self, event) -> None:
        self._asked_since = time.monotonic()
        self._ask()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _ask(self) -> None:
        if not self._bridge.connected:
            self._asked_since = time.monotonic()
        self._mm.ask_locations()
        self._show()

    # ---- which one ----------------------------------------------------------------------
    def _location(self) -> Optional[locations.Location]:
        """The one in the fields, as the hub last said it."""
        return self._mm.locations.all.get(self._number)

    def _on_which(self, index: int) -> None:
        number = self._which.itemData(index)
        self.apply()                     # what is being typed is for the one that was there
        self._pick(number)

    def _pick(self, number: int) -> None:
        self._number, self._wrong = number, ""
        for edit in self._edits():
            edit.setModified(False)
        self._heard()

    def _choose(self) -> None:
        self._here.choose(self._number)
        self._show()

    def _on_add(self) -> None:
        new = self._mm.locations.new("")
        if new.number >= 0:
            self._added = new.number
            self._mm.set_location(new)

    def _on_remove(self) -> None:
        loc = self._location()
        if loc and yes_or_no(self, "Remove this location?",
                             f"Remove {loc.label} from the hub, for every screen?\n"
                             "Its cameras stay paired, and can be put at another one."):
            self._mm.remove_location(loc.number)

    # ---- the fields ---------------------------------------------------------------------
    def _spins(self) -> list[QSpinBox]:
        return self._cams + self._inputs

    def _edits(self) -> list[QLineEdit]:
        return [self._name, self._address] + [s.lineEdit() for s in self._spins()]

    def _heard(self, _loc=None) -> None:
        """Into the fields, except one that is being typed in, or all while what they hold
        cannot be sent yet."""
        known = self._mm.locations.all
        if self._added in known:
            added, self._added = self._added, -1
            self._pick(added)
            self._name.setFocus()
            return
        if known and self._number not in known:
            self._pick(self._here.number if self._here.number in known else min(known))
            return
        loc = self._location()
        if loc and not self._wrong:
            for edit, text in ((self._name, loc.name), (self._address, loc.address)):
                if not edit.isModified() and edit.text() != text:
                    edit.setText(text)
            for spin, value in zip(self._spins(), loc.cams + loc.inputs):
                if not spin.lineEdit().isModified():
                    spin.blockSignals(True)
                    spin.setValue(value)
                    spin.blockSignals(False)
        self._show()

    def apply(self) -> None:
        """What the fields say goes to the hub, if it is something new."""
        loc = self._location()
        if loc is None:
            return
        for spin in self._spins():
            spin.blockSignals(True)
            spin.interpretText()                         # typed, and no Enter yet
            spin.blockSignals(False)
        cams = tuple(s.value() for s in self._cams)
        new  = replace(loc, name=locations.short(self._name.text()),
                       address=self._address.text().strip(),
                       cams=cams, inputs=tuple(s.value() for s in self._inputs))
        twice = [c for c in cams if c and cams.count(c) > 1]
        self._wrong = (
            "That is not an address: four numbers with dots between them."
            if not locations.address_ok(new.address) else
            f"Camera {twice[0]} is there twice." if twice else "")
        if not self._wrong:
            for edit in self._edits():
                edit.setModified(False)
            if new.settings() != loc.settings():
                self._mm.set_location(new)
        self._show()

    # ---- what it says -------------------------------------------------------------------
    def _show(self) -> None:
        known, loc = self._mm.locations.all, self._location()
        names = [(l.label, n) for n, l in known.items()]
        if names != [(self._which.itemText(i), self._which.itemData(i))
                     for i in range(self._which.count())]:
            self._which.clear()
            for label, n in names:
                self._which.addItem(label, n)
        self._which.setCurrentIndex(self._which.findData(self._number))

        # With a single one there is nothing to choose, unless this PC was at another.
        here = self._number == self._here.number
        self._here_box.setVisible(len(known) > 1 or self._here.gone)
        self._here_box.setChecked(here)
        self._here_box.setEnabled(not here)
        self._which.setEnabled(len(known) > 1)
        self._add.setEnabled(bool(known) and self._mm.locations.free() >= 0)
        self._remove.setEnabled(len(known) > 1)
        self._name.setPlaceholderText(f"Location {self._number + 1}")
        for w in (self._name, self._address, *self._spins()):
            w.setEnabled(loc is not None)
        # Never over what really is on air.
        self._test.setEnabled(loc is not None and not loc.who & (on_air.ATEM | on_air.OSC))

        text, colour = self._what_to_say(loc)
        self._state.setText(text)
        self._state.setStyleSheet(f"color: {colour};")

    def _what_to_say(self, loc: Optional[locations.Location]) -> tuple[str, str]:
        if not self._bridge.connected:
            return "No connection to the hub.", GREY
        if loc is None:
            waited = time.monotonic() - self._asked_since
            return (("The hub does not answer this.  It needs newer firmware: see the Firmware "
                     "page.", AMBER) if waited > self.NO_ANSWER else ("", GREY))
        if self._wrong:
            return self._wrong, RED
        if self._here.gone:
            return "The location this PC was at is gone.  Tick “This PC is here” at another one.", AMBER
        if loc.state == locations.CONNECTED:
            return f"Connected to {loc.switcher or 'the switcher'}.", GREEN
        if loc.state == locations.CALLING:
            return f"No answer from {loc.address}.  The hub goes on asking.", AMBER
        if loc.state == locations.FULL:
            return (f"{loc.address} has no connection free: too many programs and panels use it "
                    "at once.", RED)
        if loc.who & on_air.OSC:
            return "Told over OSC.", GREEN
        return "Nobody says what is on air here: no borders.", GREY
