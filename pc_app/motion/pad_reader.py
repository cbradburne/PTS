"""
Reads the game controller in a process of its own, for motion/joystick.py.

Why a process and not a thread
------------------------------
Connecting a PS4 controller over Bluetooth while the PC app ran froze the
whole app for five seconds (2026-12-14, the home rig): nothing in comms.log
from 19:16:03.0 to 19:16:08.0, not even from the radio thread, then
"Joystick: PS4 Controller", and cam1 greyed because the app had read nothing
from it in that time.  SDL takes its time over a controller that is arriving,
and pygame calls SDL without releasing Python's GIL (its joystick module has
no GIL release in it at all).  A thread doing this work would have held every
thread in the app just as still.  A separate process has a GIL of its own, so
when SDL takes its time, only this process waits.

What it prints, one message a line
----------------------------------
    OPEN <s> <name>           a controller was opened; the open took <s> seconds
    AXES <lx> <ly> <rx> <ry>  the sticks, -1..1: on every change, and every
                              0.1 s while nothing changes, so the app can tell
                              a still stick from a reader that has stalled
    GONE                      the open controller went away
    NONE                      nothing connected (once per absence)
    NOTREADY <message>        connected, but SDL would not open it yet (once)
    SLOW <s> <what>           an SDL call took longer than 0.25 s

It stops when its standard input closes, which happens when the app exits,
however the app exits.  To watch a controller by hand:

    python3 pc_app/motion/pad_reader.py        (Ctrl-C ends it)
"""
from __future__ import annotations

import os
import sys
import threading
import time

SAMPLE_S    = 0.02   # 50 readings a second; the app takes 20
HEARTBEAT_S = 0.1    # an unchanged reading is sent again this often
SLOW_S      = 0.25   # an SDL call that takes longer than this is reported

# Left X, left Y, right X, right Y in SDL's standard gamepad layout (Xbox,
# PlayStation and most others).  motion/joystick.py maps them to the axes.
_AXES = (0, 1, 2, 3)


class Pad:
    """The first controller: opened when SDL will hand it over, read while open.

    sample() never raises a pygame.error.  Two come up in normal use and both
    are caught: a Bluetooth pad is counted a moment before SDL will open it
    ("Invalid joystick device number"), and reading a pad that has just gone
    can fail.  Anything else ends this process, and the app starts another.
    """

    def __init__(self, pg, clock=time.monotonic):
        self.pg = pg
        self.clock = clock
        self.joy = None
        self.instance_id = None
        self.naxes = 0
        self._sent = ""            # the last AXES line sent
        self._sent_t = 0.0
        self._said_none = False
        self._said_notready = False

    def sample(self) -> list[str]:
        """Pump SDL once; return the lines to send."""
        out: list[str] = []
        t0 = self.clock()
        events = self.pg.event.get()   # pumps SDL: an arriving controller is seen here
        took = self.clock() - t0
        if took > SLOW_S:
            out.append(f"SLOW {took:.2f} event pump")

        if self.joy is not None and any(
                e.type == self.pg.JOYDEVICEREMOVED
                and getattr(e, "instance_id", None) == self.instance_id
                for e in events):
            out.append(self._lose())
        if self.joy is None:
            out += self._try_open()
        if self.joy is not None:
            try:
                # A device with fewer than four axes reads 0 on the rest: asking
                # for an axis it does not have raises, and that was being read
                # as the controller going away.
                axes = [self.joy.get_axis(i) if i < self.naxes else 0.0
                        for i in _AXES]
            except self.pg.error:
                out.append(self._lose())
            else:
                line = "AXES " + " ".join(f"{a:.4f}" for a in axes)
                now = self.clock()
                if line != self._sent or now - self._sent_t >= HEARTBEAT_S:
                    self._sent, self._sent_t = line, now
                    out.append(line)
        return out

    def _try_open(self) -> list[str]:
        pg = self.pg
        try:
            if pg.joystick.get_count() == 0:
                self._said_notready = False
                if self._said_none:
                    return []
                self._said_none = True
                return ["NONE"]
            self._said_none = False
            t0 = self.clock()
            joy = pg.joystick.Joystick(0)
            joy.init()
            took = self.clock() - t0
            name = joy.get_name()
            instance_id = joy.get_instance_id()
            naxes = joy.get_numaxes()
        except pg.error as e:
            # Counted, not yet openable: a Bluetooth pad enumerates in stages.
            # Try again on the next sample; say so once.
            if self._said_notready:
                return []
            self._said_notready = True
            return [f"NOTREADY {e}"]
        self._said_notready = False
        self.joy, self.instance_id, self.naxes = joy, instance_id, naxes
        self._sent = ""            # its first reading goes out at once
        return [f"OPEN {took:.2f} {name}"]

    def _lose(self) -> str:
        try:
            self.joy.quit()
        except self.pg.error:
            pass
        self.joy = self.instance_id = None
        self._sent = ""
        return "GONE"


def _exit_with_the_app() -> None:
    """The app holds the other end of stdin.  When the app exits, however it
    exits, the pipe closes, this read returns, and so does this process."""
    if sys.stdin is None:
        return
    try:
        sys.stdin.buffer.read()
    finally:
        os._exit(0)


def main() -> None:
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    # No window of this process ever has the focus.  Read the controller anyway.
    os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
    if sys.platform == "darwin":
        # pygame's event pump needs video started, and on macOS the default
        # driver makes this process an app of its own: it registers ("Python"
        # in the Dock), and SDL's start-up for such an app waits 300 ms and
        # brings it to the front (its first pump took 0.32 s here), which would
        # take the operator out of fullscreen.  Nothing here draws.
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    import pygame

    threading.Thread(target=_exit_with_the_app, name="exit-with-the-app",
                     daemon=True).start()
    pygame.display.init()
    pygame.joystick.init()
    pad = Pad(pygame)
    while True:
        lines = pad.sample()
        if lines:
            sys.stdout.write("\n".join(lines) + "\n")
            sys.stdout.flush()
        time.sleep(SAMPLE_S)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
