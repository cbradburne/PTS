"""
Did the app itself stand still?

A mount that has not been heard for three seconds is greyed, and a hub that leaves the
commands unanswered is restarted.  Both are wrong if it was the app that did not listen:
on 2026-12-31 it was held up for 26 s, and cam1 was greyed with nothing wrong with it.
"""
from __future__ import annotations

from typing import Optional


class Rounds:
    """A loop that comes round all the time, and when it last did not for `limit` seconds."""

    # A loop that stays away longer excuses nothing any more: then nobody knows how
    # the mounts are, and the window has to say so.
    EXCUSES_S = 30.0

    def __init__(self, limit: float):
        self._limit = limit
        self._last: Optional[float] = None
        self._since = 0.0

    def come_round(self, now: float) -> float:
        """Once in every round.  The seconds it stood still before this one, or 0."""
        stood = now - self._last if self._last is not None else 0.0
        if stood > self._limit:
            self._since = now       # first this one: other threads ask at any moment
        self._last = now
        return stood if stood > self._limit else 0.0

    def since(self, now: float) -> float:
        """Since when it has come round without a break.  Now, if it is held up at the moment."""
        last = self._last
        held_up = last is not None and self._limit < now - last < self.EXCUSES_S
        return now if held_up else self._since

    def pause(self) -> None:
        """It has nothing to come round for."""
        self._last = None
