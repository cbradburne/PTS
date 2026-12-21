"""CV Track's claim on a camera, told to the hub (CMD_MC_PC_TRACK).

The multicam tracker (docs/multicam) moves a camera only while the hub holds it
for it, and any other move of the camera takes it back.  CV Track used to take
a camera from it only by moving it, and CV Track moves nothing while the head
stays in its hold box, so for a while both trackers could treat the camera as
theirs.  Now CV Track says when it has a camera: the hub lets the multicam
tracker's hold go at once, and refuses a pick on that camera, saying why, until
CV Track says it has finished (the user's choice, 2026-12-21).

The claim is said again every MC_PC_TRACK_EVERY_MS while CV Track runs, and the
hub forgets one not renewed for MC_PC_TRACK_LEASE_MS.  So a PC app that crashes,
freezes or loses the hub cannot keep a camera from the multicam tracker.

Pure: no Qt.  tools/test_cv_claim.py drives it, alone and in the real
TrackingLoop.
"""
from __future__ import annotations

import logging
import time
from typing import Callable

from comms.protocol import MC_PC_TRACK_EVERY_MS, NUM_MOUNTS

log = logging.getLogger(__name__)


class CvClaim:
    """Which camera CV Track has, kept in step with the hub.

    Call update(tracking, mount_id) on every tick and wherever tracking starts
    or stops.  It says on when CV Track takes a camera, says it again every
    MC_PC_TRACK_EVERY_MS, and says off when tracking stops or moves to another
    camera.  send(cam, on) is MountManager.send_mc_pc_track.
    """

    def __init__(self, send: Callable[[int, bool], None],
                 now: Callable[[], float] = time.monotonic) -> None:
        self._send = send
        self._now = now
        self._cam = 0              # the camera claimed: 0, none
        self._said_at = 0.0

    @property
    def camera(self) -> int:
        """The camera CV Track has told the hub it has, or 0."""
        return self._cam

    def update(self, tracking: bool, mount_id: int) -> None:
        want = mount_id if tracking and 1 <= mount_id <= NUM_MOUNTS else 0
        t = self._now()
        if want != self._cam:
            if self._cam:
                self._send(self._cam, False)
                log.info("CV Track: told the hub it has finished with camera %d", self._cam)
            self._cam = want
            if want:
                self._send(want, True)
                self._said_at = t
                log.info("CV Track: told the hub it has camera %d; the multicam tracker "
                         "cannot take it until CV Track stops", want)
            return
        if want and t - self._said_at >= MC_PC_TRACK_EVERY_MS / 1000.0:
            self._send(want, True)
            self._said_at = t
