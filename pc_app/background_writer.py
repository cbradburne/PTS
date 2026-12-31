"""
Writes the log, and the small files the app keeps while it runs, in threads of their own,
so that neither a slow disk nor a stuck terminal holds up the app.

On 2026-12-31 each log line took two seconds on the iMac, once nine: macOS held back the
app's use of the disk (no_app_nap.py), and was making room for a screen recording.  Whoever
logs waits for the line, so the window, the thread that reads from the hub and the lens that
was following did next to nothing for 26 s, and an E-STOP pressed in the window would have
waited as well.

A terminal can do the same: a click into a Windows console stops the program in it until
a key is pressed, and VS Code stops one that it cannot keep up with.
"""
from __future__ import annotations

import atexit
import logging
import os
import sys
import threading
import time
from collections import deque
from datetime import timedelta
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)

HELD_UP_S = 1.0         # a write that takes longer is told in the log


class InBackground(logging.Handler):
    """Takes a line and returns.  Another thread gives it to `write`, together with all
    that came meanwhile.

    most:  this many lines may wait.  Then the oldest go, and the log says how many.
    wait:  the caller waits this many seconds for its line to be written, at most.  The last
           lines before a crash are the ones needed, so the file's are waited for: a tenth
           of a millisecond.  If it takes longer, nobody waits until it has caught up.
    end:   the app's end waits this many seconds for what is still to be written.
    """

    def __init__(self, where: str, write: Callable[[list[str]], None], most: int,
                 wait: float = 0.0, end: float = 2.0):
        super().__init__()
        self._where, self._write, self._most = where, write, most
        self._wait, self._end = wait, end
        self._lines: deque[str] = deque()
        self._taken = self._written = self._dropped = 0       # lines, since the start
        self._behind = self._ending = False
        self._held_up: Optional[tuple[float, float]] = None   # from, to
        self._change = threading.Condition()
        self._thread = threading.Thread(target=self._run, name=f"log to {where}", daemon=True)
        self._thread.start()

    def handle(self, record: logging.LogRecord) -> bool:
        """Without logging's own lock.  At the app's end logging holds that one until the
        thread has finished, and the thread may still have a line of its own to log."""
        passed = bool(self.filter(record))
        if passed:
            self.emit(record)
        return passed

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception as e:
            line = f"LOG: a line from {record.pathname}:{record.lineno} cannot be put together: {e!r}"
        with self._change:
            if len(self._lines) >= self._most:
                self._lines.popleft()
                self._dropped += 1
            self._lines.append(line)
            self._taken += 1
            mine = self._taken
            self._change.notify_all()
            if self._wait and not self._behind and threading.current_thread() is not self._thread:
                self._behind = not self._change.wait_for(lambda: self._written >= mine, self._wait)

    def _run(self) -> None:
        while True:
            with self._change:
                self._change.wait_for(lambda: self._lines or self._ending)
                if not self._lines:
                    return
                lines, upto = list(self._lines), self._taken
                self._lines.clear()
                dropped, self._dropped = self._dropped, 0
            if dropped:
                lines.insert(0, f"... {dropped} lines are missing here: {self._where} could not take them in time")
            began = time.monotonic()
            try:
                self._write(lines)
            except Exception:
                pass                # a line that cannot be written must not end the log
            took = time.monotonic() - began
            with self._change:
                self._written = upto
                self._behind = self._behind and bool(self._lines)
                self._change.notify_all()
            self._note(began, took)

    def _note(self, began: float, took: float) -> None:
        """One line when it works again, for all the time it did not."""
        if took > HELD_UP_S:
            self._held_up = (self._held_up[0] if self._held_up else began, began + took)
        elif self._held_up:
            (since, until), self._held_up = self._held_up, None
            log.warning("LOG: %s was slow or stuck for %s.  The app went on meanwhile.",
                        self._where, timedelta(seconds=round(until - since)))

    def close(self) -> None:
        """Called at the app's end, by logging itself."""
        with self._change:
            self._ending = True
            self._change.notify_all()
        if threading.current_thread() is not self._thread:
            self._thread.join(self._end)
        super().close()


def into_file(handler: logging.Handler) -> Callable[[list[str]], None]:
    """Lines into a log file, in one write however many they are."""
    def write(lines: list[str]) -> None:
        handler.handle(logging.makeLogRecord({"msg": "\n".join(lines)}))
    return write


def into_terminal() -> Optional[Callable[[list[str]], None]]:
    """Lines into the terminal the app was started from; None if there is none.

    Past Python's own buffer: if a thread is stuck in that one when the app ends, Python
    aborts instead of ending.
    """
    err = sys.stderr
    if err is None:                                     # Windows, started with pythonw
        return None
    buffer = getattr(err, "buffer", None)
    if buffer is None:                                  # an editor's own
        def write(lines: list[str]) -> None:
            err.write("\n".join(lines) + "\n")
            err.flush()
        return write
    raw = getattr(buffer, "raw", buffer)

    def write(lines: list[str]) -> None:
        for line in lines:
            text = (line + "\n").replace("\n", os.linesep)
            left = memoryview(text.encode(err.encoding or "utf-8", "backslashreplace"))
            while left:
                gone = raw.write(left)
                if not gone:                            # full, and it does not wait by itself
                    time.sleep(0.02)
                else:
                    left = left[gone:]
    return write


class _Files:
    """Small files, each written whole.  Of several versions that wait, only the last counts."""

    def __init__(self) -> None:
        self._change = threading.Condition()
        self._waiting: dict[Path, tuple[str, Callable[[Exception], None]]] = {}
        self._writing = False
        self._thread: Optional[threading.Thread] = None

    def save(self, path: Path, text: str, failed: Callable[[Exception], None]) -> None:
        with self._change:
            self._waiting[path] = (text, failed)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="small files", daemon=True)
                self._thread.start()
            self._change.notify_all()

    def _run(self) -> None:
        while True:
            with self._change:
                self._writing = False
                self._change.notify_all()
                self._change.wait_for(lambda: self._waiting)
                path = next(iter(self._waiting))
                text, failed = self._waiting.pop(path)
                self._writing = True
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, path)                   # never a file half written
            except Exception as e:
                failed(e)

    def finish(self, seconds: float = 2.0) -> bool:
        """Wait until all is written.  False if it takes longer."""
        with self._change:
            return self._change.wait_for(lambda: not self._waiting and not self._writing, seconds)


_files = _Files()
save, finish = _files.save, _files.finish
atexit.register(finish)
