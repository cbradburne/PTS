"""
Settings > Firmware: what every board runs, what is newer, and the button that puts it
on without a cable.

It only shows: comms/fw_versions.py knows the boards, comms/updater.py does the work,
and both go on when this page is closed.
"""
from __future__ import annotations

import os
import time
from typing import Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (QGridLayout, QGroupBox, QHBoxLayout, QLabel, QProgressBar,
                             QPushButton, QVBoxLayout, QWidget)

from comms import updater as up
from comms.fw_versions import HERE_FOR_S, Board
from ui import ask

GREY, GREEN, AMBER, RED, BLUE = "#8a97a8", "#4caf7d", "#e0a030", "#e06060", "#5aa0e0"

INTRO = (
    "What every board runs.  A board goes on working while its new firmware is sent to it. "
    "At the end it restarts, never in the middle of a move, and is out of reach for some "
    "seconds.  If the new one does not work, it goes back to the one before by itself.")

MOUNT_QUESTION = (
    "A Teensy drives a mount's motors.  When it restarts at the end, the mount is as after "
    "switching it on: its stored positions and subjects are gone, and the slider and the "
    "zoom have to be homed again.\n\n"
    "It waits until the mount stands still. {}")

HUB_QUESTION = (
    "At the end the hub restarts, and for about ten seconds no camera can be controlled: "
    "not from here, a phone or the display.\n\nIt waits until no mount is moving. "
    "Update the hub now?")

_WORDS = {up.WAITING: "waiting for its turn", up.BUILDING: "building the firmware…",
          up.SENDING: "sending", up.RESTARTING: "restarting…"}


def _ago(s: float) -> str:
    return f"{round(s / 60)} min" if s < 5400 else f"{round(s / 3600)} h"


class _Row:
    """One board: its name, what it runs, what is under way, and a button."""

    def __init__(self, page: "FirmwarePage", grid: QGridLayout, at: int, name: str) -> None:
        self.name  = name
        self.title = QLabel()
        self.title.setStyleSheet("font-weight: bold;")
        self.runs  = QLabel()
        self.state = QLabel()
        for lbl in (self.runs, self.state):
            lbl.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        # Its place stays free when there is nothing to show, so no row jumps.
        keep = self.bar.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self.bar.setSizePolicy(keep)
        self.button = QPushButton()
        self.button.setFixedHeight(30)
        self.button.setMinimumWidth(104)
        self.button.clicked.connect(lambda: page.pressed(self.name))
        middle = QVBoxLayout()
        middle.setSpacing(2)
        for w in (self.runs, self.state, self.bar):
            middle.addWidget(w)
        top = Qt.AlignmentFlag.AlignTop
        grid.addWidget(self.title, at, 0, top)
        grid.addLayout(middle, at, 1)
        grid.addWidget(self.button, at, 2, top)
        self._shown: tuple = ()

    def show(self, title: str, runs: str, state: str, colour: str, fraction: Optional[float],
             button: str) -> None:
        new = (title, runs, state, colour, fraction, button)
        if new == self._shown:
            return
        self._shown = new
        self.title.setText(title)
        self.runs.setText(runs)
        self.state.setText(state)
        self.state.setVisible(bool(state))
        self.state.setStyleSheet(f"color: {colour}; font-size: 11px;")
        self.bar.setVisible(fraction is not None)
        self.bar.setValue(round(100 * (fraction or 0)))
        self.button.setText(button)
        self.button.setVisible(bool(button))


class FirmwarePage(QWidget):

    def __init__(self, bridge, config, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._watch   = bridge.firmware
        self._updater = bridge.updater
        self._config  = config
        self._rows: dict[str, _Row] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(10)
        box = QGroupBox("Firmware")
        inside = QVBoxLayout(box)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        self._all = QPushButton()
        self._all.setFixedHeight(34)
        self._all.setMinimumWidth(104)
        self._all.clicked.connect(self._press_all)
        line = QHBoxLayout()
        line.setSpacing(14)
        line.addWidget(intro, 1)
        line.addWidget(self._all, 0, Qt.AlignmentFlag.AlignTop)
        inside.addLayout(line)
        self._none = QLabel("No board has reported yet.  Each does so every ten seconds.")
        self._none.setStyleSheet(f"color: {GREY};")
        inside.addWidget(self._none)
        self._table = QWidget()
        self._grid = QGridLayout(self._table)
        self._grid.setContentsMargins(0, 8, 0, 0)
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(10)
        self._grid.setColumnStretch(1, 1)
        inside.addWidget(self._table)
        outer.addWidget(box)
        outer.addStretch()

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self.refresh()

    # Only while somebody looks at it.
    def showEvent(self, event) -> None:
        self.refresh()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    # ── What it shows ──

    def refresh(self) -> None:
        boards = self._watch.boards()
        names  = [b.name for b in boards]
        if names != list(self._rows):
            self._lay_out(names)
        for b in boards:
            self._rows[b.name].show(self._title(b), *self._texts(b))
        behind = self._behind(boards)
        self._none.setVisible(not boards)
        self._all.setVisible(len(behind) > 1)
        self._all.setText(f"Update all {len(behind)}")
        self._all.setEnabled(not self._updater.busy)

    def _lay_out(self, names: list[str]) -> None:
        for r in self._rows.values():
            for w in (r.title, r.runs, r.state, r.bar, r.button):
                w.deleteLater()
        while self._grid.count():
            item = self._grid.takeAt(0)
            if item.layout():
                item.layout().deleteLater()
        self._rows = {n: _Row(self, self._grid, i, n) for i, n in enumerate(names)}

    def _title(self, b: Board) -> str:
        """By the camera's own name: "Balcony, round screen"."""
        if b.node in (1, 2):
            what = "round screen" if b.node == 1 else "Teensy"
            return f"{self._config.mount_label(b.addr)}\n{what}"
        title = b.name.replace("satellite ", "satellite\n", 1)
        return title[:1].upper() + title[1:]

    def _texts(self, b: Board) -> tuple[str, str, str, Optional[float], str]:
        """What it runs; the line below, and its colour; how far the update is; the
        button's word."""
        rec, versions = b.record, self._watch.versions
        missing = versions.missing(rec, b.firmware)
        runs = (f"Version {rec.version}" + (f", built {rec.built_text}" if rec.built else "")
                if rec else "Firmware from before there were version numbers")
        job = self._updater.job(b.name)
        if job is not None and not job.over:
            if job.state == up.READY:
                return (runs, f"Version {job.version} is on it, but {job.note}.  Press Restart "
                              "when it may.", AMBER, None, "Restart")
            words = _WORDS[job.state]
            if job.state == up.SENDING:
                words = (f"version {job.version} is on it; it restarts as soon as it can: "
                         f"{job.note}" if job.note else
                         f"sending version {job.version}: {job.fraction:.0%}")
            bar = job.fraction if job.state in (up.SENDING, up.RESTARTING) else None
            # Once it restarts there is no way back.
            return (runs, words[:1].upper() + words[1:], BLUE, bar,
                    "" if job.state == up.RESTARTING else "Cancel")
        silent = time.monotonic() - b.heard
        gone   = silent > HERE_FOR_S
        can    = rec is not None and rec.wireless and not gone
        button = "Update" if can and missing else "Send again" if can and versions.of else ""
        if job is not None and job.state == up.FAILED:
            return runs, f"Not updated: {job.note}", RED, None, button
        if gone:
            return runs, f"Not there: last heard {_ago(silent)} ago", GREY, None, ""
        if missing:
            new = f"Version {missing[0].number} is out: " + " ".join(r.what for r in missing)
            if not can:
                new += "\nBy cable: " + self._by_cable(b)
            return runs, new, AMBER, None, button
        if rec and rec.went_back:
            return (runs, "Back on this one: the last update did not work out", RED, None, button)
        if rec and versions.newer_than_ours(rec):
            return (runs, "Newer than this copy of the project, which stops at version "
                          f"{versions.newest(rec.number_of)}: pull it", AMBER, None, "")
        if not versions.of:
            return runs, "This app has no firmware beside it to compare with", GREY, None, ""
        return runs, "The newest", GREEN, None, button

    @staticmethod
    def _by_cable(b: Board) -> str:
        build = r"tools\build.bat" if os.name == "nt" else "tools/build.sh"
        if b.node == 4:
            # Named once by its flash; it keeps the name from then on.
            name = b.name.removeprefix("satellite ")
            return ("tools/build.sh flash sat" if name.isdigit() or name.startswith("Sat-") else
                    f'SAT_NAME="{name.replace(" ", "_")}" tools/build.sh flash sat')
        if b.node == 0 and b.record is None:
            return f"{build} flash hub, or flash hubeth for the wired hub"
        return f"{build} flash {b.target}"

    # ── What is pressed ──

    def _behind(self, boards: list[Board]) -> list[Board]:
        now = time.monotonic()
        return [b for b in boards
                if b.record and b.record.wireless and now - b.heard <= HERE_FOR_S
                and self._watch.versions.missing(b.record)]

    def pressed(self, name: str) -> None:
        job = self._updater.job(name)
        if job is not None and not job.over:
            (self._updater.restart if job.state == up.READY else self._updater.cancel)(name)
        else:
            self._start([b for b in self._watch.boards() if b.name == name])
        self.refresh()

    def _press_all(self) -> None:
        self._start(self._behind(self._watch.boards()))
        self.refresh()

    def _start(self, boards: list[Board]) -> None:
        mounts = [self._config.mount_label(b.addr) for b in boards if b.node == 2]
        if mounts:
            which = ("Update them now, on " if len(mounts) > 1 else "Update it now, on ") + \
                " and ".join(filter(None, [", ".join(mounts[:-1]), mounts[-1]])) + "?"
            if not ask.yes_or_no(self, "Update the Teensy", MOUNT_QUESTION.format(which)):
                boards = [b for b in boards if b.node != 2]
        if any(b.node == 0 for b in boards) and \
                not ask.yes_or_no(self, "Update the hub", HUB_QUESTION):
            boards = [b for b in boards if b.node != 0]
        self._updater.start(boards)
