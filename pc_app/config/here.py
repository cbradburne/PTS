"""
here.py — where this PC is: its location, and with it the cameras it shows.

The hub keeps the locations, a concert hall and its foyer (comms/locations.py).  Which of
them this PC is at is its own setting, in its config file.  What that location last looked
like is kept beside it, so that the window opens with the right rows before the hub has
answered, and has some with a hub that knows no locations: cameras 1 to 5, as ever.
"""
from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import QObject, pyqtSignal

from comms.locations import Location
from .mount_config import AppConfig, save_config

log = logging.getLogger(__name__)


class Here(QObject):
    changed = pyqtSignal()          # AppConfig.rows, or AppConfig.location_name

    def __init__(self, mm, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._mm, self._config = mm, config
        mm.cams = config.cams
        mm.location_heard.connect(self._look)

    @property
    def number(self) -> int:
        return self._config.location

    @property
    def location(self) -> Optional[Location]:
        """The whole of it, once the hub has said."""
        return self._mm.locations.all.get(self.number)

    @property
    def gone(self) -> bool:
        """The hub has locations, and this PC's is none of them: it was removed, or this
        is another hub."""
        known = self._mm.locations.all
        return bool(known) and not next(iter(known.values())).there >> self.number & 1

    def choose(self, number: int) -> None:
        """This PC is at this one from now on."""
        if number != self.number:
            self._config.location = number
            loc = self.location
            log.info("This PC is at %s now", loc.label if loc else f"location {number + 1}")
            save_config(self._config)
            self._look()

    def _look(self, _heard=None) -> None:
        """What the hub has said, for this PC's own.  With a single location there is
        nothing to tell apart, so its name is not shown."""
        c, loc = self._config, self.location
        if loc is not None:
            several = loc.there & (loc.there - 1)
            now = list(loc.cams), loc.label if several else ""
        elif self.gone:
            now = [], ""
        else:
            return                                  # not said yet
        if now != (c.rows, c.location_name):
            c.rows, c.location_name = now
            self._mm.cams = c.cams
            log.info("Cameras shown here: %s%s", " ".join(map(str, c.cams)) or "none",
                     f"  ({c.location_name})" if c.location_name else "")
            save_config(c)
            self.changed.emit()
