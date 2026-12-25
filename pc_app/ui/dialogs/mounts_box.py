"""
Settings > Mounts, above the locations: every mount with the firmware of its two boards,
below them the hub and the satellites, and for each one button that puts on what is newer,
without a cable.

It only shows.  The hub keeps the pairing table, comms/fw_versions.py knows the boards,
comms/updater.py does the work, and all of that goes on when this page is closed.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (QGridLayout, QGroupBox, QHBoxLayout, QLabel, QProgressBar,
                             QPushButton, QVBoxLayout, QWidget)

from comms import updater as up
from comms.fw_versions import HERE_FOR_S, Board
from ui import ask

GREY, AMBER, RED, BLUE = "#8a97a8", "#e0a030", "#e06060", "#5aa0e0"

INTRO = (
    "A mount goes on working while an update is sent to it.  At the end it restarts, never in "
    "the middle of a move.  If the new firmware does not work, it goes back to the one before "
    "by itself.\n"
    "Forget is for a mount that is no longer used: one that is on pairs itself again within "
    "seconds.")

MOUNT_QUESTION = (
    "A mount's Teensy drives its motors.  When it restarts at the end, the mount is as after "
    "switching it on: its stored positions and subjects are gone, and the slider and the "
    "zoom have to be homed again.\n\n"
    "It waits until the mount stands still. Update {} now?")

HUB_QUESTION = (
    "At the end the hub restarts, and for about ten seconds no camera can be controlled: "
    "not from here, a phone or the display.\n\nIt waits until no mount is moving. "
    "Update the hub now?")

# What the button says, and what it then does.  The others are greyed out.
UPDATE, CANCEL, RESTART = "Update", "Cancel", "Restart"
CURRENT, OFFLINE, BY_CABLE, BUSY = "Current", "Offline", "By cable", "…"

_LOUD = f"color: {AMBER}; font-weight: bold;"
_GREYED = "color: #59636f; background: transparent; border: 1px solid #2a3038;"

_WORDS = {up.WAITING: "waiting for its turn", up.BUILDING: "building the firmware…",
          up.RESTARTING: "restarting…"}

ROUND_SCREEN, TEENSY = 1, 2          # HEALTH_NODE_* of a mount's two boards
_OF_A_MOUNT = {ROUND_SCREEN: "Round screen", TEENSY: "Teensy"}


def _ago(s: float) -> str:
    return f"{round(s / 60)} min" if s < 5400 else f"{round(s / 3600)} h"


def _here(b: Board) -> bool:
    return time.monotonic() - b.heard <= HERE_FOR_S


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _and(names: list[str]) -> str:
    """"Cam 1, Balcony and Cam 3"."""
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


@dataclass(frozen=True)
class _Unit:
    """What has a row and one button: a mount with its two boards, or a board by itself."""
    key:    str                      # "cam 1", or the board's name
    title:  str
    cam:    int = 0                  # a mount's number, else 0
    boards: tuple[Board, ...] = ()   # those heard so far


class _Row:
    """A unit's name, what it runs, what is under way, and its button."""

    def __init__(self, page: "MountsBox", grid: QGridLayout, at: int, unit: _Unit) -> None:
        self.title = QLabel()
        self.title.setStyleSheet("font-weight: bold;")
        self.title.setWordWrap(True)
        self.title.setMinimumWidth(84)
        self.names: list[QLabel] = []
        self.runs:  list[QLabel] = []
        lines = QGridLayout()
        lines.setHorizontalSpacing(10)
        lines.setVerticalSpacing(1)
        lines.setColumnStretch(1, 1)
        for i, what in enumerate(_OF_A_MOUNT.values() if unit.cam else ("",)):
            name, runs = QLabel(what), QLabel()
            name.setStyleSheet(f"color: {GREY};")
            runs.setWordWrap(True)
            lines.addWidget(name, i, 0, Qt.AlignmentFlag.AlignTop)
            lines.addWidget(runs, i, 1)
            self.names.append(name)
            self.runs.append(runs)
        self.state = QLabel()
        self.state.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.link = QLabel()                 # a mount's address, and the satellite it is on
        self.link.setStyleSheet(f"color: {GREY}; font-size: 11px;")
        self.button = QPushButton()
        self.button.setFixedHeight(30)
        self.button.setMinimumWidth(92)
        # By what the button said when it was pressed: an update that is over just before
        # its Cancel is pressed is not begun again by that.
        self.button.clicked.connect(lambda: page.pressed(unit.key, self.button.text()))
        middle = QVBoxLayout()
        middle.setSpacing(2)
        middle.addLayout(lines)
        for w in (self.state, self.bar, self.link):
            middle.addWidget(w)
        top = Qt.AlignmentFlag.AlignTop
        grid.addWidget(self.title, at, 0, top)
        grid.addLayout(middle, at, 1, top)
        grid.addWidget(self.button, at, 2, top)
        self.forget: Optional[QPushButton] = None
        if unit.cam:
            self.forget = QPushButton("Forget")
            self.forget.setFixedHeight(30)
            self.forget.clicked.connect(lambda: page.forget(unit.cam))
            grid.addWidget(self.forget, at, 3, top)
        self._shown: tuple = ()

    def show(self, title: str, runs: list[tuple[str, str]], state: tuple[str, str],
             fraction: Optional[float], button: str, link: str, paired: bool) -> None:
        new = (title, runs, state, fraction, button, link, paired)
        if new == self._shown:
            return
        self._shown = new
        self.title.setText(title)
        for i, (name, lbl) in enumerate(zip(self.names, self.runs)):
            text, colour = runs[i] if i < len(runs) else ("", "")
            name.setVisible(bool(name.text()) and len(runs) == len(self.runs))
            lbl.setVisible(i < len(runs))
            lbl.setText(text)
            lbl.setStyleSheet(f"color: {colour};" if colour else "")
        self.state.setText(state[0])
        self.state.setVisible(bool(state[0]))
        self.state.setStyleSheet(f"color: {state[1]}; font-size: 11px;")
        self.bar.setVisible(fraction is not None)
        self.bar.setValue(round(100 * (fraction or 0)))
        self.button.setText(button)
        self.button.setVisible(bool(button))
        self.button.setEnabled(button in (UPDATE, CANCEL, RESTART))
        self.button.setStyleSheet(_LOUD if button in (UPDATE, RESTART) else
                                  "" if button == CANCEL else _GREYED)
        self.link.setText(link)
        self.link.setVisible(bool(link))
        if self.forget is not None:
            self.forget.setVisible(paired)


class MountsBox(QWidget):

    def __init__(self, mount_manager, bridge, config, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._mm      = mount_manager
        self._watch   = bridge.firmware
        self._updater = bridge.updater
        self._config  = config
        self._units: dict[str, _Unit] = {}
        self._rows:  dict[str, _Row]  = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        self._mounts_box, self._others_box = QGroupBox("Mounts"), QGroupBox("Hub and satellites")
        inside = QVBoxLayout(self._mounts_box)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {GREY};")
        self._all = QPushButton()
        self._all.setFixedHeight(34)
        self._all.setMinimumWidth(104)
        self._all.setStyleSheet(_LOUD)
        self._all.clicked.connect(self._press_all)
        line = QHBoxLayout()
        line.setSpacing(14)
        line.addWidget(intro, 1)
        line.addWidget(self._all, 0, Qt.AlignmentFlag.AlignTop)
        inside.addLayout(line)
        QVBoxLayout(self._others_box)
        # What is new, once: five mounts that are behind miss the same.
        self._news = QLabel()
        self._news.setWordWrap(True)
        self._news.setStyleSheet(f"color: {GREY};")
        for w in (self._mounts_box, self._others_box, self._news):
            outer.addWidget(w)
        self._hosts: dict[QGroupBox, Optional[QWidget]] = {self._mounts_box: None, self._others_box: None}

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        # The pairing table, the routes and the names come one by one, in any order.  To the
        # method itself: Qt lets go of that when the window is closed, of a lambda it does not.
        for news in (mount_manager.mount_table_updated, mount_manager.mount_route_updated,
                     mount_manager.sat_names_updated, mount_manager.location_heard):
            news.connect(self.refresh)
        self.refresh()

    # Only while somebody looks at it.
    def showEvent(self, event) -> None:
        self.refresh()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    # ── What there is ──

    def _units_now(self) -> list[_Unit]:
        """The cameras shown here, paired or not; any other that is paired or has been
        heard, with the location it is at, for it is seen nowhere else; and then the hub,
        its display and the satellites."""
        boards = self._watch.boards()
        cams   = list(self._config.cams)
        places = self._mm.locations.all.values()
        paired = [n for n, mac in enumerate(self._mm.mount_table(), 1) if any(mac)]
        heard  = [b.addr for b in boards if b.node in _OF_A_MOUNT]
        units  = [_Unit(f"cam {cam}", self._config.mount_label(cam), cam) for cam in cams]
        for cam in sorted({*paired, *heard} - {*cams}):
            at = ", ".join(p.label for p in places if cam in p.cams)
            units.append(_Unit(f"cam {cam}", f"Cam {cam}  ({at or 'at no location'})" if places
                               else f"Cam {cam}", cam))
        units = [_Unit(u.key, u.title, u.cam, tuple(b for b in boards if b.addr == u.cam and
                                                    b.node in _OF_A_MOUNT)) for u in units]
        return units + [_Unit(b.name, _capital(b.name), 0, (b,)) for b in boards
                        if b.node not in _OF_A_MOUNT]

    # ── What it shows ──

    def refresh(self, *_news) -> None:
        units = self._units_now()
        if [u.key for u in units] != list(self._units):
            self._lay_out(units)
        self._units = {u.key: u for u in units}
        for u in units:
            self._rows[u.key].show(u.title, *self._texts(u))
        self._others_box.setVisible(any(not u.cam for u in units))
        news = self._what_is_new(units)
        self._news.setText(news)
        self._news.setVisible(bool(news))
        behind = [u for u in units if self._can_have(u)]
        self._all.setVisible(len(behind) > 1)
        self._all.setText(f"Update all {len(behind)}")
        self._all.setEnabled(not self._updater.busy)
        self._all.setStyleSheet(_GREYED if self._updater.busy else _LOUD)

    def _lay_out(self, units: list[_Unit]) -> None:
        self._rows = {}
        for box, those in ((self._mounts_box, [u for u in units if u.cam]),
                           (self._others_box, [u for u in units if not u.cam])):
            host, old = QWidget(box), self._hosts[box]
            grid = QGridLayout(host)
            grid.setContentsMargins(0, 6, 0, 0)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(12)
            grid.setColumnStretch(1, 1)
            for i, u in enumerate(those):
                self._rows[u.key] = _Row(self, grid, i, u)
            if old is None:
                box.layout().addWidget(host)
            else:
                box.layout().replaceWidget(old, host)
                old.hide()
                old.deleteLater()
                host.show()
            self._hosts[box] = host

    def _missing(self, b: Board) -> list:
        return self._watch.versions.missing(b.record, b.firmware)

    def _can_have(self, u: _Unit) -> list[Board]:
        """The unit's boards that an update without a cable has something for, now."""
        return [b for b in u.boards if b.record and b.record.wireless and _here(b)
                and self._missing(b)]

    def _jobs(self, u: _Unit) -> dict[str, up.Job]:
        """By board: its update under way, or its last one."""
        jobs = ((b.name, self._updater.job(b.name)) for b in u.boards)
        return {name: j for name, j in jobs if j is not None}

    def _texts(self, u: _Unit) -> tuple:
        """What its boards run; the line below them, with its colour; how far its update is;
        the button's word; its address; whether it is paired."""
        mac, link = b"", ""
        if u.cam:
            table, route = self._mm.mount_table(), self._mm.mount_route
            mac = table[u.cam - 1]
            via = route[u.cam - 1] if len(route) >= u.cam else 0
            # "via Foyer": its RSSI in the log is measured there, and jumps when it goes
            # over to another; nothing else on screen would say why.
            link = "   ".join(filter(None, [
                ":".join(f"{x:02x}" for x in mac) if any(mac) else "",
                f"via {self._mm.sat_label(via)}" if via else ""]))
        if u.cam and not any(mac) and not u.boards:
            return [("— unpaired —", GREY)], ("", ""), None, "", link, False
        state, fraction = self._state(u)
        return self._runs(u), state, fraction, self._button(u), link, any(mac)

    def _runs(self, u: _Unit) -> list[tuple[str, str]]:
        """A line for each board: "version 2, built 25 Dec 19:26"."""
        by_node = {b.node: b for b in u.boards}
        out = []
        for b in ([by_node.get(n) for n in _OF_A_MOUNT] if u.cam else u.boards):
            if b is None:
                on = self._mm.state(u.cam).connected
                out.append(("reports within ten seconds" if on else "not heard yet", GREY))
                continue
            rec, new = b.record, self._missing(b)
            text = f"version {rec.version}" if rec else "from before there were version numbers"
            if new:
                text += f", and {new[0].number} is out" if rec else f"; {new[0].number} is out"
            elif rec and rec.built:
                text += f", built {rec.built_text}"
            out.append((_capital(text) if not u.cam else text,
                        GREY if not _here(b) else AMBER if new else ""))
        return out

    def _state(self, u: _Unit) -> tuple[tuple[str, str], Optional[float]]:
        """What is under way, or else what is the matter with it: ((text, colour), how far)."""
        jobs = self._jobs(u)
        name = {b.name: f"{_OF_A_MOUNT[b.node]}: " if u.cam else "" for b in u.boards}
        going = {n: j for n, j in jobs.items() if not j.over}
        # The one in hand, before one that waits for a button, and that before one that waits
        # for its turn.
        for want in (lambda j: j.state not in (up.WAITING, up.READY),
                     lambda j: j.state == up.READY, lambda j: True):
            for n, j in going.items():
                if not want(j):
                    continue
                if j.state == up.READY:
                    return (_capital(f"{name[n]}version {j.version} is on it, but {j.note}.  "
                                     "Press Restart when it may."), AMBER), None
                words = _WORDS.get(j.state) or (
                    f"version {j.version} is on it; it restarts as soon as it can: {j.note}"
                    if j.note else f"sending version {j.version}: {j.fraction:.0%}")
                far = j.fraction if j.state in (up.SENDING, up.RESTARTING) else None
                return (_capital(name[n] + words), BLUE), far
        said: list[tuple[str, str]] = []
        gone = [b for b in u.boards if not _here(b)]
        if gone and len(gone) == len(u.boards):         # the whole of it, in one line
            ago = _ago(time.monotonic() - max(b.heard for b in gone))
            said.append((f"Not there: last heard {ago} ago", GREY))
        for b in u.boards:
            j, rec = jobs.get(b.name), b.record
            if j is not None and j.state == up.FAILED:
                said.append((_capital(f"{name[b.name]}not updated: {j.note}"), RED))
            elif not _here(b):
                if len(gone) < len(u.boards):
                    said.append((f"{name[b.name]}not there: last heard "
                                 f"{_ago(time.monotonic() - b.heard)} ago", GREY))
            elif rec and rec.went_back:
                said.append((_capital(f"{name[b.name]}back on this version: the last update "
                                      "did not work out"), RED))
            elif rec and self._watch.versions.newer_than_ours(rec):
                said.append((_capital(
                    f"{name[b.name]}newer than this copy of the project, which stops at version "
                    f"{self._watch.versions.newest(rec.number_of)}: pull it"), AMBER))
            elif self._missing(b) and not (rec and rec.wireless):
                said.append((_capital(f"{name[b.name]}by cable: {self._by_cable(b)}"), AMBER))
        worst = next((c for c in (RED, AMBER, GREY) if any(c == x for _, x in said)), GREY)
        return ("\n".join(t for t, _ in said), worst), None

    def _button(self, u: _Unit) -> str:
        going = [j.state for j in self._jobs(u).values() if not j.over]
        if any(s in (up.WAITING, up.BUILDING, up.SENDING) for s in going):
            return CANCEL
        if up.READY in going:
            return RESTART
        if going:                           # it restarts: there is no way back now
            return BUSY
        if self._can_have(u):
            return UPDATE
        if not self._watch.versions.of:     # no firmware beside this app to compare with
            return ""
        if any(self._missing(b) and _here(b) for b in u.boards):
            return BY_CABLE
        if u.cam and self._mm.state(u.cam).connected and len(u.boards) < len(_OF_A_MOUNT):
            return BUSY
        if len(u.boards) < (len(_OF_A_MOUNT) if u.cam else 1) or not all(map(_here, u.boards)):
            return OFFLINE
        return CURRENT

    def _what_is_new(self, units: list[_Unit]) -> str:
        """The releases that some board here has yet to get, each once."""
        new: dict[tuple[str, int], str] = {}
        for u in units:
            for b in filter(_here, u.boards):
                what = _OF_A_MOUNT.get(b.node) or ("Satellite" if b.node == 4 else u.title)
                for r in self._missing(b):
                    new[what, r.number] = r.what
        return "\n".join(f"New in {what} version {n}:  {text}" for (what, n), text in new.items())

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

    def forget(self, cam: int) -> None:
        self._mm.send_pair_forget(cam)

    def pressed(self, key: str, said: str) -> None:
        unit = self._units.get(key)
        if unit is None:
            return
        jobs = {n: j for n, j in self._jobs(unit).items() if not j.over}
        if said == UPDATE and not jobs:
            self._start([unit])
        elif said == CANCEL:
            for name, j in jobs.items():
                if j.state != up.RESTARTING:
                    self._updater.cancel(name)
        elif said == RESTART:
            for name, j in jobs.items():
                if j.state == up.READY:
                    self._updater.restart(name)
        self.refresh()

    def _press_all(self) -> None:
        self._start(self._units_now())
        self.refresh()

    def _start(self, units: list[_Unit]) -> None:
        want   = {u.key: self._can_have(u) for u in units}
        mounts = [u for u in units if any(b.node == TEENSY for b in want[u.key])]
        if mounts and not ask.yes_or_no(
                self, "Update the mount" + "s" * (len(mounts) > 1),
                MOUNT_QUESTION.format(_and([u.title for u in mounts]))):
            for u in mounts:
                del want[u.key]
        boards = [b for those in want.values() for b in those]
        if any(b.node == 0 for b in boards) and \
                not ask.yes_or_no(self, "Update the hub", HUB_QUESTION):
            boards = [b for b in boards if b.node != 0]
        if boards:
            self._updater.start(boards)
