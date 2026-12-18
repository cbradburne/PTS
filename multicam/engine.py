"""
The tracker's working part: take the newest multiview frame, cut out each
camera's window, find the people in all of them at once, and update who each
camera would follow.

WATCH ONLY.  Nothing here, or anywhere in this package, sends anything to the
hub or to a mount; tools/test_multicam_engine.py checks that the PC app's
comms package is never even loaded.

One detection ROUND takes one frame.  Windows of the same size go through the
network together, at their own width, so nothing is shrunk before it is
looked at: at 1080p the large windows at 960 and the small ones at 480.  The
round rate is capped (Config.detect_hz) so the graphics chip is not held at
full load for nothing; frames that arrive between rounds are skipped, never
queued, so the picture on the page is never behind the room.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict

import cv2
import numpy as np

from multicam.follow import Follower
from multicam.layout import Config, windows

log = logging.getLogger(__name__)

IMGSZ_STEP  = 32     # the network's stride: its input sizes are multiples of this
IMGSZ_MIN   = 320
IMGSZ_MAX   = 960    # a large window's width at 1080p: the most detail there is
KEEP_ROUNDS = 6      # rounds whose frame the page can still fetch
TIMING_EVERY_S = 60.0
JPEG_QUALITY = 80


def imgsz_for(width: int) -> int:
    """The network's input size for windows this wide: their own width, up
    to the next multiple of 32, within 320-960."""
    n = -(-int(width) // IMGSZ_STEP) * IMGSZ_STEP
    return max(IMGSZ_MIN, min(IMGSZ_MAX, n))


class _Timing:
    """What the MULTICAM TIMING line reports, once a minute."""

    def __init__(self) -> None:
        self.reset(time.monotonic())

    def reset(self, now: float) -> None:
        self.t0 = now
        self.rounds = 0
        self.detect_ms: list[float] = []
        self.age_ms: list[float] = []

    def line(self, now: float, source_fps: float) -> str:
        span = max(1e-6, now - self.t0)

        def med_max(v: list[float]) -> str:
            if not v:
                return "-"
            s = sorted(v)
            return f"{s[len(s) // 2]:.0f} ms (max {s[-1]:.0f})"
        return (f"MULTICAM TIMING: {self.rounds / span:.1f} rounds/s over {span:.0f} s, "
                f"detection {med_max(self.detect_ms)}, frame age {med_max(self.age_ms)}, "
                f"source {source_fps:.1f} fps")


class Engine:
    def __init__(self, cfg: Config, source, detector, cfg_path=None) -> None:
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.source = source
        self.detector = detector
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._jpeg_lock = threading.Lock()
        self._followers: dict[int, Follower] = {}
        self._round = 0
        self._snap: dict = {}
        self._frames: "OrderedDict[int, np.ndarray]" = OrderedDict()
        self._jpegs: "OrderedDict[tuple, bytes]" = OrderedDict()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="multicam-detect", daemon=True)
        self.error = ""
        # For the page: the last round's figures.
        self._detect_ms = 0.0
        self._rate = 0.0
        self._last_round_t = 0.0
        self._timing = _Timing()

    # ---- running ----------------------------------------------------------------
    def start(self) -> "Engine":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        last_id = 0
        due = 0.0
        while not self._stop.is_set():
            wait = due - time.monotonic()
            if wait > 0 and self._stop.wait(wait):
                break
            frame = self.source.wait_newer(last_id, timeout=1.0)
            if frame is None:
                with self._cond:            # let a waiting page see the source's error
                    self._cond.notify_all()
                continue
            last_id = frame.id
            start = time.monotonic()
            due = start + 1.0 / max(1.0, self.cfg.detect_hz)
            try:
                self.run_round(frame.image, frame.t)
                self.error = ""
            except Exception as exc:
                log.exception("Detection round failed")
                self.error = f"Detection failed: {exc}"
                self._stop.wait(1.0)
            now = time.monotonic()
            if now - self._timing.t0 >= TIMING_EVERY_S:
                log.info(self._timing.line(now, self.source.fps))
                self._timing.reset(now)

    # ---- one round --------------------------------------------------------------
    def run_round(self, image: np.ndarray, frame_t: float | None = None) -> int:
        """Detect in every camera's window of this frame and update the
        followers.  Returns the round's number."""
        t_start = time.monotonic()
        H, W = image.shape[:2]
        with self._lock:
            cams = self.cfg.camera_windows(W, H)
            head_height, hold = self.cfg.head_height, self.cfg.hold
        crops, groups = [], {}
        for i, (_, _, (x, y, w, h)) in enumerate(cams):
            crops.append(np.ascontiguousarray(image[y:y + h, x:x + w]))
            groups.setdefault((w, h), []).append(i)
        people: list[list] = [[] for _ in cams]
        t0 = time.perf_counter()
        for (w, h), idxs in groups.items():
            found = self.detector.detect_people_many([crops[i] for i in idxs],
                                                     imgsz=imgsz_for(max(w, h)))
            for i, ppl in zip(idxs, found):
                people[i] = ppl
        detect_ms = (time.perf_counter() - t0) * 1000.0
        now = time.monotonic()

        with self._cond:
            present = set()
            for i, (cam, win, (x, y, w, h)) in enumerate(cams):
                present.add(cam)
                f = self._followers.setdefault(cam, Follower())
                before, lost_for = f.state, f.lost_for
                f.update(people[i], w, h, head_height, hold, now)
                self._log_change(cam, before, f, lost_for)
            for cam in list(self._followers):
                if cam not in present:              # its window left the layout
                    del self._followers[cam]
            self._round += 1
            rid = self._round
            self._snap = self._snapshot(rid, W, H, cams)
            self._frames[rid] = image
            while len(self._frames) > KEEP_ROUNDS:
                self._frames.popitem(last=False)
            if self._last_round_t:
                gap = now - self._last_round_t
                self._rate = 0.8 * self._rate + 0.2 * (1.0 / gap) if self._rate else 1.0 / gap
            self._last_round_t = now
            self._detect_ms = detect_ms
            self._timing.rounds += 1
            self._timing.detect_ms.append(detect_ms)
            if frame_t is not None:
                self._timing.age_ms.append((t_start - frame_t) * 1000.0)
            self._cond.notify_all()
        return rid

    def _log_change(self, cam: int, before: str, f: Follower, lost_for: float) -> None:
        """One line for every change the page shows (feedback: log what the
        operator sees change — what, how long, why)."""
        if f.state == before:
            return
        if f.state == "searching":
            log.info("PTS %d: searching — no detection matched the person followed", cam)
        elif f.state == "following" and before == "searching":
            log.info("PTS %d: following again after %.1f s searching", cam, lost_for)
        elif f.state == "lost":
            log.info("PTS %d: lost — not seen for %.1f s; given up", cam, f.lost_for)

    def _snapshot(self, rid: int, W: int, H: int, cams) -> dict:
        by_window = {win.index: cam for cam, win, _ in cams}
        return {
            "round": rid,
            "frame": [W, H],
            "windows": [{"index": w.index, "rect": [w.x, w.y, w.w, w.h],
                         "large": w.large, "cam": by_window.get(w.index)}
                        for w in windows(W, H, self.cfg.split)],
            "cams": [dict(cam=cam, window=win.index, large=win.large, rect=list(rect),
                          **self._followers.setdefault(cam, Follower()).snapshot())
                     for cam, win, rect in cams],
        }

    # ---- for the page -----------------------------------------------------------
    def wait_state(self, after: int, timeout: float) -> dict:
        """The latest round once it is newer than `after`, or after `timeout`
        whatever there is — so the page still hears about a dead source."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._round <= after and not self._stop.is_set():
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            snap = dict(self._snap) if self._snap else {"round": self._round}
            snap["config"] = self.cfg.to_json()
        snap["status"] = self.status()
        return snap

    def status(self) -> dict:
        fresh = self._last_round_t and time.monotonic() - self._last_round_t < 2.5
        return {
            "watch_only": True,
            "source": getattr(self.source, "name", "source"),
            "source_fps": round(self.source.fps, 1),
            "rounds_per_s": round(self._rate, 1) if fresh else 0.0,
            "detect_ms": round(self._detect_ms, 1),
            "device": getattr(self.detector, "device", "") or "",
            "model": getattr(self.detector, "model_name", "") or "",
            "detector_ready": bool(getattr(self.detector, "available", True)),
            "error": self.error or getattr(self.source, "error", ""),
        }

    def frame_jpeg(self, rid: int, width: int = 0) -> tuple[int, bytes] | None:
        """A round's frame as a JPEG, `width` pixels wide (0: as captured).
        The latest round if that one has gone.  Encoded once per round and
        width, whoever asks."""
        with self._lock:
            if rid not in self._frames:
                if not self._frames:
                    return None
                rid = next(reversed(self._frames))
            img = self._frames[rid]
        h, w = img.shape[:2]
        width = int(width) if width and 0 < int(width) < w else w
        key = (rid, width)
        with self._jpeg_lock:
            data = self._jpegs.get(key)
            if data is None:
                if width != w:
                    img = cv2.resize(img, (width, max(1, round(h * width / w))),
                                     interpolation=cv2.INTER_AREA)
                ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
                if not ok:
                    return None
                data = buf.tobytes()
                self._jpegs[key] = data
                while len(self._jpegs) > 2 * KEEP_ROUNDS:
                    self._jpegs.popitem(last=False)
        return rid, data

    # ---- what the operator does -----------------------------------------------
    def pick(self, cam: int, x: float, y: float) -> tuple[bool, str]:
        with self._cond:
            f = self._followers.get(cam)
            if f is None:
                return False, f"PTS {cam} has no window in this layout"
            if not f.pick_at(x, y):
                return False, "Nobody there"
            log.info("PTS %d: following the person clicked at (%.0f, %.0f)", cam, x, y)
            self._touch()
        return True, ""

    def follow_central(self, cam: int) -> tuple[bool, str]:
        with self._cond:
            f = self._followers.get(cam)
            if f is None:
                return False, f"PTS {cam} has no window in this layout"
            if not f.pick_central():
                return False, f"Nobody in PTS {cam}'s window"
            log.info("PTS %d: following the person nearest the target", cam)
            self._touch()
        return True, ""

    def release(self, cam: int | None = None) -> None:
        with self._cond:
            for c, f in self._followers.items():
                if (cam is None or c == cam) and f.state != "idle":
                    log.info("PTS %d: released from the page (was %s)", c, f.state)
                    f.release()
            self._touch()

    def set_config(self, d: dict) -> tuple[dict, str]:
        """Apply settings from the page and keep them.  Returns the settings
        and, when a layout change left cameras without a window, which.
        A new layout or a camera moved to another window lets every camera
        go: the window it was following someone in is no longer the same
        picture."""
        with self._cond:
            old_layout = (list(self.cfg.split), dict(self.cfg.cameras))
            self.cfg.update(d)                       # a ValueError here changes nothing
            relayout = (list(self.cfg.split), dict(self.cfg.cameras)) != old_layout
            message = ""
            gone = sorted(set(old_layout[1].values()) - set(self.cfg.cameras.values()))
            if gone and "cameras" not in d:
                message = (", ".join(f"PTS {c}" for c in gone)
                           + (" has" if len(gone) == 1 else " have")
                           + " no window in this layout")
                log.info("Layout changed: %s", message)
            if relayout:
                for c, f in self._followers.items():
                    if f.state != "idle":
                        log.info("PTS %d: released — the multiview layout changed", c)
                self._followers.clear()
            log.info("Settings changed: %s", d)
            if self.cfg_path:
                try:
                    self.cfg.save(self.cfg_path)
                except OSError as exc:
                    log.warning("Could not keep the settings in %s: %s", self.cfg_path, exc)
            self._touch(relayout)
            return self.cfg.to_json(), message

    def _touch(self, relayout: bool = False) -> None:
        """Re-issue the latest round's state with the change in it, so every
        page shows a pick, a release or a new layout at once rather than at
        the next round (which never comes while the source is down).
        Called with the lock held."""
        if not self._snap:
            return
        self._round += 1
        if relayout:
            W, H = self._snap["frame"]
            snap = self._snapshot(self._round, W, H, self.cfg.camera_windows(W, H))
        else:
            cams = []
            for c in self._snap.get("cams", []):
                f = self._followers.get(c["cam"])
                cams.append({**c, **f.snapshot()} if f else c)
            snap = {**self._snap, "round": self._round, "cams": cams}
        self._snap = snap
        if self._frames:                    # the same picture, under the new number
            self._frames[self._round] = self._frames[next(reversed(self._frames))]
            while len(self._frames) > KEEP_ROUNDS:
                self._frames.popitem(last=False)
        self._cond.notify_all()
