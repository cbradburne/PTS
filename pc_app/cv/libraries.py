"""
The two libraries CV Track needs, and getting them when they are missing.

  ultralytics            finds the people in the picture
  opencv-contrib-python  follows the one that is clicked

The second goes missing without a word.  ultralytics brings the plain opencv-python
along, which goes into the very same folder and has no trackers: whichever of the two
was installed last is the one there.  On a computer where that was the plain one, people
had their blue boxes and a click on one did nothing (2026-12-25).

So this looks before cv2 is loaded, and does not load it: Windows lets nobody replace a
file that is in use, and anywhere else the app would go on with the old one.

No Qt in here: the question and the progress are ui/dialogs/library_dialog.py.
"""
from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

PEOPLE = "ultralytics"
OPENCV = "opencv-contrib-python"
# What ultralytics finds people, and their heads, with.  It fetches this file, 7 MB, when it
# is first used; tools/setup.py has it fetched in time, because a computer on the hub's own
# Wi-Fi has no internet.
MODEL  = "yolov8n-pose.pt"
# OpenCV 5 came out in November 2026, and nobody has tried the app with it.
BELOW  = 5                      # requirements.txt says the same
# What ultralytics works with is torch, and that has given up Macs with an Intel chip.  Its
# last one for them, 2.2, knows no Python after 3.12 and no numpy after 1.
INTEL_MAC    = sys.platform == "darwin" and platform.machine() == "x86_64"
INTEL_PYTHON = (3, 12)

RUNNING, DONE, FAILED = "running", "done", "failed"

_broken = ""                    # cv2 is there and could not be loaded: what it said


def load() -> None:
    """Loads cv2 at the app's start, where nobody waits for it, if nothing is missing.
    A cv2 that does not work is no reason to leave the cameras without the app."""
    global _broken
    if missing():
        return
    path = list(sys.path)
    try:
        import cv2  # noqa: F401
    except Exception as e:
        _broken = f"{type(e).__name__}: {e}"
        sys.path[:] = path                 # as it found them, for another try later
        if hasattr(sys, "OpenCV_LOADER"):
            del sys.OpenCV_LOADER


def report() -> None:
    """One line for the log at the start."""
    gone = missing()
    if gone:
        log.warning("CV Track: %s missing%s.  Opening it offers to install.",
                    " and ".join(gone), f" ({_broken})" if _broken else "")


def model_file() -> Path:
    return Path.home() / ".cache" / "ultralytics" / MODEL


def in_use() -> bool:
    return "cv2" in sys.modules


def opencv() -> tuple[str, bool]:
    """The version of the OpenCV that is there, and whether it can follow anybody.
    ("", False) when there is none, "?" for one that pip did not bring."""
    spec = importlib.util.find_spec("cv2")
    if spec is None or not spec.origin:
        return "", False
    try:
        text = (Path(spec.origin).parent / "version.py").read_text(encoding="utf-8")
    except OSError:
        text = ""
    version = re.search(r'^opencv_version\s*=\s*"([\w.]+)"', text, re.M)
    contrib = re.search(r"^contrib\s*=\s*(\w+)", text, re.M)
    if not version or not contrib:
        return "?", True                   # taken at its word: the CV window looks for itself
    return version[1], contrib[1] == "True"


def missing() -> list[str]:
    """What has to be installed, in this order: the first brings the plain OpenCV."""
    importlib.invalidate_caches()          # pip may have been at work since
    gone = []
    if importlib.util.find_spec("ultralytics") is None:
        gone.append(PEOPLE)
    if _broken or not opencv()[1]:
        gone.append(OPENCV)
    return gone


def never_here() -> str:
    """Why pip would look for ultralytics in vain on this computer, or ""."""
    if INTEL_MAC and sys.version_info[:2] > INTEL_PYTHON:
        return "On a Mac with an Intel chip CV Track needs Python %d.%d: nothing newer has its libraries." % INTEL_PYTHON
    return ""


def _wanted(library: str) -> list[str]:
    """What pip is told to install.  An OpenCV that is there keeps its version, so that
    the trackers are all that changes.  Without --force-reinstall pip does nothing: by its
    list the one with trackers is there, though another has been put over it."""
    version = opencv()[0].strip("?")
    if library == PEOPLE:
        return [PEOPLE, f"opencv-python<{int(version.split('.')[0]) + 1 if version else BELOW}",
                *(["numpy<2"] if INTEL_MAC else [])]
    return ["--force-reinstall", "--no-deps", OPENCV + (f"=={version}" if version else f"<{BELOW}")]


def by_hand(library: str) -> str:
    """The same, for typing into a terminal."""
    args = [sys.executable, "-m", "pip", "install", *_wanted(library)]
    return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)


class Install:
    """pip at work on one missing library after the other, and then a first try of cv2.
    With get=False only that.  Each in a process of its own; look() is for a timer.

    The first try is not for the app to make: a Mac checks a new library for five seconds
    or more when it is first loaded, and all that time the E-STOP would be dead.

    They write to a file and not to a pipe: if the app is closed meanwhile, pip goes on to
    its end and leaves nothing half done.
    """

    def __init__(self, get: bool = True) -> None:
        self.get     = get
        self.state   = RUNNING
        self.library = ""                  # the one pip is getting; "" for the try
        self.says    = ""                  # the latest line
        self.why     = ""                  # it failed
        self.command = ""                  # what to type by hand then, if that can help
        self._had: list[str] = []
        self._tried  = False
        self._work: Optional[subprocess.Popen] = None
        self._dir: Optional[Path] = None
        self._since  = time.monotonic()
        self._next()

    def look(self) -> str:
        if self.state == RUNNING:
            code = self._work.poll()       # first: then what it said last is read as well
            lines = self._lines()
            self.says = lines[-1] if lines else ""
            if code == 0:
                if self.library:
                    log.info("CV Track: %s: %s", self.library, self.says)
                self._next()
            elif code is not None and self.library:
                self.command = by_hand(self.library)
                self._fail(f"{self.library} could not be installed: {_reason(lines)}", lines)
            elif code is not None:
                self._fail(f"OpenCV is there and does not load: {_reason(lines)}", lines)
        return self.state

    def _lines(self) -> list[str]:
        try:
            text = (self._dir / "said.txt").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        return [ln.strip() for ln in text.splitlines() if ln.strip()]

    def _next(self) -> None:
        global _broken
        if self.library == OPENCV:
            _broken = ""                   # that one is gone
        gone = missing() if self.get else []
        if not gone and self._tried:
            log.info("CV Track: ready after %.0f s", time.monotonic() - self._since)
            self._end(DONE)
            return
        if not gone:
            self._tried, self.library = True, ""
            self._start([sys.executable, "-c", "import cv2"])
            return
        self.library = gone[0]
        if self.library == PEOPLE and never_here():
            self._fail(never_here())
            return
        if self.library in self._had:
            self._fail(f"pip has installed {self.library}, and it is still not found.  "
                       "Start the app again.")
            return
        self._had.append(self.library)
        log.info("CV Track: installing %s: %s", self.library, by_hand(self.library))
        self._start([sys.executable, "-m", "pip", "install", "--no-input", "--no-color",
                     "--progress-bar", "off", "--disable-pip-version-check",
                     # Never an hour of compiling it.
                     "--only-binary", "opencv-python,opencv-contrib-python",
                     *_wanted(self.library)])

    def _start(self, cmd: list[str]) -> None:
        own = ({"creationflags": 0x08000000} if os.name == "nt" else      # no black window
               {"start_new_session": True})                               # not the terminal's
        try:
            if self._dir is None:
                # To run in, too: the folder it runs in is where Python looks for pip first.
                self._dir = Path(tempfile.mkdtemp(prefix="pts-pip-"))
            with open(self._dir / "said.txt", "wb") as out:
                self._work = subprocess.Popen(cmd, cwd=self._dir, stdin=subprocess.DEVNULL,
                                              stdout=out, stderr=subprocess.STDOUT, **own)
        except OSError as e:
            self._fail(f"It did not start: {e}")

    def _fail(self, why: str, lines: list[str] = ()) -> None:
        self.why = why
        log.warning("CV Track: %s\n%s", why, "\n".join(lines[-40:]))
        self._end(FAILED)

    def _end(self, state: str) -> None:
        self.state = state
        if self._dir is not None:
            shutil.rmtree(self._dir, ignore_errors=True)


def _reason(lines: list[str]) -> str:
    """Why it gave up, in one line."""
    wrong = [ln for ln in lines if ln.lower().startswith("error: ")] or lines[-1:]
    if not wrong:
        return "it said nothing."
    if "(from versions: none)" in wrong[0] and any("connection broken by" in ln for ln in lines):
        return "there is no connection to the internet (pypi.org)."
    return wrong[0][:240]
