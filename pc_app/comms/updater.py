"""
Gives the boards their new firmware, one after the other: Config > Mounts.

For each one: build it (tools/build.sh, as for a cable), send it (fw_update.py),
have the board restart on it, and see that it comes back.  The mounts first, each its
round screen and then the Teensy that is reached through it; then the satellites; the
hub last: everything else is reached through that.

One thread, one board at a time: they share the hub's radio, and an operator must not
notice.  Nothing here touches Qt; the Firmware page looks at the jobs once a second.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import fw_update as fu
from .fw_versions import HERE_FOR_S, Board, FirmwareWatch, FwRecord
from .protocol import Cmd, Packet, build_packet

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent.parent       # the project

# Job.state
WAITING, BUILDING, SENDING, READY, RESTARTING, DONE, FAILED = (
    "waiting", "building", "sending", "ready", "restarting", "done", "failed")
OVER = (DONE, FAILED)


class BuildError(Exception):
    """In words for the operator."""


@dataclass
class Job:
    """One board's update, as the Firmware page shows it."""
    name:     str                 # Board.name
    state:    str = WAITING
    fraction: float = 0.0
    note:     str = ""            # what stands in the way, what went wrong, how it ended
    version:  int = 0             # the one it is getting
    stop:     threading.Event = field(default_factory=threading.Event)
    send:     Optional[fu.FwSend] = None
    image:    Optional[fu.FwImage] = None

    @property
    def over(self) -> bool:
        return self.state in OVER


def build_firmware(target: str, stop: threading.Event, root: Path = ROOT) -> fu.FwImage:
    """Compiles it from this copy of the project, exactly as a cable flash would be.
    Raises BuildError or ImageError."""
    env = dict(os.environ)
    # An app started from a desktop icon does not have a terminal's PATH.  tools/bin is where
    # tools/setup.py puts the Arduino CLI on a computer that had none.
    env["PATH"] = os.pathsep.join([env.get("PATH", ""), "/usr/local/bin", "/opt/homebrew/bin",
                                   str(root / "tools" / "bin")])
    # One file for every satellite: each has kept its own name and channel.
    for own in ("SAT_NAME", "SAT_CH"):
        env.pop(own, None)
    if not shutil.which("arduino-cli", path=env["PATH"]):
        raise BuildError("this computer cannot build firmware: arduino-cli is not installed "
                         "(tools/setup.py installs it)")
    if os.name == "nt":
        cmd, extra = ["cmd", "/c", r"tools\build.bat", target], {"creationflags": 0x08000000}
    else:
        cmd, extra = ["/bin/bash", "tools/build.sh", target], {"start_new_session": True}
    try:
        p = subprocess.Popen(cmd, cwd=root, env=env, text=True, encoding="utf-8", errors="replace",
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, **extra)
    except OSError as e:
        raise BuildError(f"the build did not start: {e}") from e
    said: list[str] = []
    reader = threading.Thread(target=lambda: said.extend(p.stdout), daemon=True)
    reader.start()
    while p.poll() is None:
        if stop.wait(0.2):
            _end(p)
            raise BuildError(fu.WHY_TEXT[fu.WHY_CANCELLED])
    reader.join(5)
    if p.returncode:
        log.warning("UPDATE: building %s failed:\n%s", target, "".join(said[-40:]))
        missing = re.search(r"Platform '([\w.-]+:[\w.-]+)' not found", "".join(said))
        if missing:         # a computer that has flashed hubs by cable, but never a Teensy
            raise BuildError("this computer cannot build it: the board package "
                             f"{missing[1]} is not installed (tools/setup.py installs it)")
        wrong = [ln.strip() for ln in said if "error" in ln.lower()] or [ln.strip() for ln in said[-3:]]
        raise BuildError("the build failed: " + (wrong[0][:160] if wrong else "it said nothing"))
    out = root / ".build" / target
    built = sorted(out.glob("*.ino.bin")) or sorted(out.glob("*.ino.hex"))
    if len(built) != 1:
        raise BuildError(f"the build left {len(built)} files in {out}")
    return fu.FwImage.read(built[0], target)


def _end(p: subprocess.Popen) -> None:
    """The build and what it started: arduino-cli, and its compilers."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        else:
            os.killpg(p.pid, 15)
        p.wait(5)
    except (OSError, subprocess.TimeoutExpired):
        p.kill()


def _target(board: Board) -> int:
    return fu.FOR_TEENSY if board.node == 2 else fu.FOR_ITSELF


class Updater:
    GO_FOR_S    = 60.0      # this long it is told to restart, then it waits for a button
    LEAVES_S    = 1.0       # what is heard within this it said before it restarted
    BACK_WITHIN = 260.0     # a board that hears nobody goes back after 180 s by itself

    def __init__(self, bridge, root: Path = ROOT,
                 build: Callable[[str, threading.Event], fu.FwImage] = None) -> None:
        self._bridge = bridge
        self._root   = root
        self._build  = build or (lambda target, stop: build_firmware(target, stop, root))
        self._jobs: dict[str, Job] = {}
        self._todo: queue.Queue[Job] = queue.Queue()
        self._in:   queue.Queue[tuple[int, bytes]] = queue.Queue()
        self._built: dict[str, fu.FwImage] = {}
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        bridge.on_packet(self._on_packet)

    # ── For the page ──

    def job(self, name: str) -> Optional[Job]:
        """The board's update under way, or its last one."""
        return self._jobs.get(name)

    @property
    def busy(self) -> bool:
        return any(not j.over and j.state != READY for j in list(self._jobs.values()))

    def start(self, boards: Iterable[Board]) -> None:
        """Updates these, one after the other."""
        # Whatever is reached through another board goes before it.
        for b in sorted(boards, key=lambda b: ({0: 2, 4: 1}.get(b.node, 0), b.order)):
            j = self._jobs.get(b.name)
            if j is not None and not j.over and j.state != READY:
                continue
            self._queue(Job(b.name))

    def restart(self, name: str) -> None:
        """A board that has all of it and was moving: have it restart now."""
        j = self._jobs.get(name)
        if j is not None and j.state == READY:
            j.state, j.note = WAITING, ""
            self._queue(j)

    def cancel(self, name: str) -> None:
        j = self._jobs.get(name)
        if j is None or j.over:
            return
        j.stop.set()
        if j.state == READY:                    # no thread has it in hand
            self._queue(j)

    # ── The thread ──

    def _queue(self, job: Job) -> None:
        with self._lock:
            self._jobs[job.name] = job
            self._todo.put(job)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True, name="updater")
                self._thread.start()

    def _run(self) -> None:
        while True:
            with self._lock:
                if self._todo.empty():
                    self._built.clear()         # by the next time the code may be another
                    self._thread = None
                    return
                job = self._todo.get()
            try:
                self._one(job)
            except (BuildError, fu.ImageError) as e:
                self._fail(job, str(e))
            except Exception:
                log.exception("UPDATE %s: the update thread hit an error", job.name)
                self._fail(job, "an error in the app: its log has the details")

    def _on_packet(self, pkt: Packet) -> None:
        if pkt.cmd == Cmd.FW_STATE:
            self._in.put((pkt.mount_id, pkt.payload))

    def _board(self, name: str) -> Optional[Board]:
        return next((b for b in self._watch.boards() if b.name == name), None)

    @property
    def _watch(self) -> FirmwareWatch:
        return self._bridge.firmware

    def _out(self, name: str, packets: Iterable[tuple[Cmd, bytes]]) -> None:
        # Its address each time: a satellite's is its place on the hub, which may be
        # another one after the hub, or it, has restarted.
        board = self._board(name)
        if board is None or not self._bridge.connected:
            return
        for cmd, payload in packets:
            self._bridge.send(build_packet(board.addr, cmd, payload))

    def _answers(self, name: str, wait_s: float) -> list[bytes]:
        """What the board has said, after waiting for the first word a little."""
        out: list[bytes] = []
        try:
            got = self._in.get(timeout=wait_s)
            while True:
                board = self._board(name)
                # A round screen and its Teensy have one address between them.
                if board is not None and got[0] == board.addr and got[1][:1] == bytes([_target(board)]):
                    out.append(got[1])
                got = self._in.get_nowait()
        except queue.Empty:
            return out

    def _one(self, job: Job) -> None:
        if job.send is None:
            board = self._board(job.name)
            if board is None or time.monotonic() - board.heard > HERE_FOR_S:
                return self._fail(job, "it is not there")
            if board.record is None or not board.record.wireless:
                return self._fail(job, "its firmware cannot take an update without a cable yet")
            build = board.target
            if _target(board) == fu.FOR_TEENSY:
                before = self._through(board)
                if before is None or not before.passes_on:
                    return self._fail(job, fu.WHY_TEXT[fu.WHY_NO_TARGET])
                build += f"-{board.record.place}"
            if build not in self._built:
                job.state = BUILDING
                self._built[build] = self._build(build, job.stop)
            job.image   = self._built[build]
            job.version = job.image.version
            key = fu.key_of(fu.rig_password(self._root / "firmware" / "shared"))
            job.send    = fu.FwSend(job.image, key, target=_target(board))
            log.info("UPDATE %s: sending version %d, %d KB", job.name, job.version,
                     len(job.image.data) // 1024)
        self._send(job)

    def _through(self, teensy: Board) -> Optional[FwRecord]:
        """What the round screen in front of it runs."""
        return next((b.record for b in self._watch.boards()
                     if b.node == 1 and b.addr == teensy.addr), None)

    def _send(self, job: Job) -> None:
        send, began, going = job.send, time.monotonic(), None
        job.state = SENDING
        while send.phase not in (fu.FAILED, fu.GOING):
            now = time.monotonic()
            if job.stop.is_set():
                self._out(job.name, send.cancel())
                break
            if send.phase == fu.READY:
                if going is None:
                    going = now
                    log.info("UPDATE %s: all of it is there after %.0f s, %d pieces sent twice",
                             job.name, now - began, send.resent)
                    send.go(now)
                elif send.why in (fu.WHY_MOVING, fu.WHY_NOT_NOW):
                    job.note = fu.WHY_TEXT[send.why]
                    if now - going > self.GO_FOR_S:
                        # Whoever pressed Update may have left the room by now, and a
                        # restart later on would be a surprise.
                        send.hold()
                        job.state = READY
                        log.info("UPDATE %s: ready, but %s: it waits for Restart", job.name, job.note)
                        return
                elif now - going > self.GO_FOR_S:
                    send._fail("it did not restart")
            self._out(job.name, send.poll(now))
            job.fraction = send.fraction
            for payload in self._answers(job.name, 0.01):
                send.on_state(payload, time.monotonic())
        if send.phase == fu.FAILED:
            return self._fail(job, send.error)
        self._come_back(job)

    def _come_back(self, job: Job) -> None:
        """It restarts.  Wait to hear from it, and tell it that it was heard: until
        then the new firmware is on trial."""
        job.state, job.note, job.fraction = RESTARTING, "", 1.0
        left = time.monotonic()
        want = job.image.image
        while time.monotonic() - left < self.BACK_WITHIN:
            self._answers(job.name, 0.2)
            b = self._board(job.name)
            if b is None or b.heard < left + self.LEAVES_S or b.record is None:
                continue                                    # nothing since it left
            if b.record.image != want:
                if b.record.went_back:
                    return self._fail(job, "the new version did not work out: it is back on "
                                           f"version {b.record.version}")
                if b.heard > left + 30.0:
                    return self._fail(job, "it did not restart on the new version")
                continue
            back = b.heard - left
            for _ in range(20):
                self._out(job.name, [fu.FwSend.confirm(_target(b))])
                said = [p for p in self._answers(job.name, 1.0) if len(p) >= fu.STATE_LEN]
                if said and said[-1][3] != fu.ST_ON_TRIAL:
                    break
            else:
                return self._fail(job, "it runs the new version, but does not answer")
            job.state = DONE
            job.note  = f"runs version {b.record.version} now"
            log.info("UPDATE %s: done, it runs version %d and was back after %.0f s",
                     job.name, b.record.version, back)
            return
        self._fail(job, "it has not been heard from since it restarted")

    def _fail(self, job: Job, why: str) -> None:
        job.state, job.note, job.send = FAILED, why, None
        (log.info if job.stop.is_set() else log.warning)("UPDATE %s: %s", job.name,
            why if job.stop.is_set() else f"not done: {why}")
