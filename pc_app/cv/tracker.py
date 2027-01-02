"""
CV tracker — person detection + correlation tracking.

PersonDetector  wraps YOLOv8-nano for real-time person detection — the POSE
                model where it can load it, which also says where each
                person's head is (head_from_keypoints), and the plain one
                where it cannot.
                Requires ultralytics, which CV Track offers to install.
                Downloads the nano model (~7 MB) on first use.
                Degrades gracefully if ultralytics is not installed.

Tracker         wraps OpenCV CSRT for smooth between-detection tracking
                of a single selected person.  Always uses CSRT (fastest
                accurate algorithm); KCF is available as fallback.

TrackResult / TrackerKind  shared data types used by TrackingLoop.
"""
from __future__ import annotations

import logging
import os
import ssl
import subprocess
import sys
from contextlib import suppress
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

from . import libraries

log = logging.getLogger(__name__)


class TrackerKind(str, Enum):
    """Correlation trackers, cheapest first.

    Measured per update on a 640x360 frame, 4-core Kaby Lake (the slowest
    machine this runs on) — the tracker runs on EVERY tick at 30 Hz, so the
    budget is 33 ms:

        MOSSE       0.66 ms      MEDIANFLOW   1.2 ms
        KCF        16.2 ms       CSRT        75.4 ms   <- cannot keep up

    CSRT is the most accurate but by far the slowest; it is NOT a sensible
    default here.  Accuracy matters less than it looks because YOLO re-anchors
    the box ~3x/s, so drift between detections is bounded.
    """
    MOSSE      = "mosse"
    MEDIANFLOW = "medianflow"
    KCF        = "kcf"
    CSRT       = "csrt"


@dataclass
class TrackResult:
    success: bool
    cx: float         # bbox centre X offset from frame centre (+ = right)
    cy: float         # bbox centre Y offset from frame centre (+ = down)
    bbox: tuple[int, int, int, int] | None   # (x, y, w, h) in frame coords


@dataclass
class Person:
    """One person YOLO found: the box, and where the head is if it could tell."""
    bbox: tuple[int, int, int, int]           # (x, y, w, h) in frame coords
    head: tuple[float, float] | None = None   # frame coords
    head_from: str = ""                       # "face" | "shoulders" | ""
    # The middle of the "shoulders" and of the "hips", where both sides were seen: they
    # tell where a hidden head is (tracking_loop._hidden_head).
    body: dict[str, tuple[float, float]] = field(default_factory=dict)
    sure: float = 1.0                         # how sure the finder is of the surest point of the face,
    score: float = 1.0                        # and that this is a person at all

    def moved(self, dx: float, dy: float) -> "Person":
        """The same person that much further right and down."""
        x, y, w, h = self.bbox
        return Person((int(round(x + dx)), int(round(y + dy)), w, h),
                      (self.head[0] + dx, self.head[1] + dy) if self.head is not None else None,
                      self.head_from, {k: (px + dx, py + dy) for k, (px, py) in self.body.items()},
                      self.sure, self.score)


# COCO keypoints, as YOLOv8-pose numbers them.
KP_FACE       = (0, 1, 2, 3, 4)      # nose, eyes, ears
KP_SHOULDERS  = (5, 6)
KP_HIPS       = (11, 12)
KP_MIN_CONF   = 0.5
# Eye level above the shoulder line, as a fraction of the shoulder width: about
# 25 cm above for 40 cm across on an adult.  Only used when the face is not
# seen — the speaker has turned to the screen, or away.
EYES_ABOVE_SHOULDERS = 0.55


def _seen(xy, conf, k) -> bool:
    return bool((conf is None or conf[k] >= KP_MIN_CONF) and (xy[k][0] or xy[k][1]))


def body_from_keypoints(xy, conf) -> dict[str, tuple[float, float]]:
    """The middle of a person's shoulders and of their hips, from their 17 keypoints: each
    only where both sides were seen."""
    return {name: ((float(xy[a][0]) + float(xy[b][0])) / 2, (float(xy[a][1]) + float(xy[b][1])) / 2)
            for name, (a, b) in (("shoulders", KP_SHOULDERS), ("hips", KP_HIPS))
            if _seen(xy, conf, a) and _seen(xy, conf, b)}


def head_from_keypoints(xy, conf) -> tuple[tuple[float, float] | None, str]:
    """Where a person's head is, from their 17 keypoints.

    The face points that were seen, averaged; failing those, a point above the
    middle of the shoulders; failing those, nothing.  Never the box: the box
    stretches to the floor when a lectern stops hiding the legs, and up to the
    hands when they are raised, and the head does neither.  (2026-09-29: the
    old aim point, 15% down the box, sat on the face behind the lectern and on
    the chin beside it.)
    """
    face = [xy[k] for k in KP_FACE if _seen(xy, conf, k)]
    if face:
        return ((sum(p[0] for p in face) / len(face),
                 sum(p[1] for p in face) / len(face)), "face")
    if all(_seen(xy, conf, k) for k in KP_SHOULDERS):
        (lx, ly), (rx, ry) = xy[KP_SHOULDERS[0]], xy[KP_SHOULDERS[1]]
        width = abs(lx - rx)
        return (((lx + rx) / 2, (ly + ry) / 2 - EYES_ABOVE_SHOULDERS * width), "shoulders")
    return None, ""


# ---------------------------------------------------------------------------
# PersonDetector — YOLOv8-nano wrapper
# ---------------------------------------------------------------------------

def _first_in_another_process() -> None:
    """Another process loads torch before this one does.

    A Mac checks a library it has not used for a while when it is loaded, and Python
    lets no other thread run meanwhile, not from a thread of its own either: the app and
    its E-STOP stood still for 2.6 s.  After another process has been through it, 0.1 s.
    On Windows the others go on while a library is loaded."""
    if sys.platform == "win32" or "ultralytics" in sys.modules:
        return
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run([sys.executable, "-c", "from ultralytics import YOLO"], timeout=60,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)


class PersonDetector:
    """
    Detects all people in a frame using YOLOv8-nano.
    Thread-safe: detect() can be called from a background executor.

    The pose model first: the same network with a head that also places 17
    keypoints per person, at about the same cost — so the loop can aim at the
    head rather than at a point down the box.  If it cannot be had (no
    internet for the first download, say), the plain model, and the loop
    aims down the box as it always has.
    """

    CONF_THRESHOLD = 0.45
    PERSON_CLASS   = 0          # COCO class 0 = person
    POSE_MODEL     = libraries.MODEL
    MODEL_NAME     = "yolov8n.pt"
    DEFAULT_IMGSZ  = 416

    def __init__(self, imgsz: int = DEFAULT_IMGSZ):
        # Inference size.  Left unset, ultralytics uses 640 — which costs
        # 313 ms/frame on a 4-core Kaby Lake vs 88 ms at 416.  Below 320 the
        # curve flattens, so there is little to gain and detail to lose.
        self._imgsz     = int(imgsz)
        self._model     = None
        self._available = False
        self.model_name = ""        # which one loaded, for the CV TIMING line
        self.has_pose   = False
        self._try_load()

    def _try_load(self) -> None:
        try:
            # ── Writable cache directory ───────────────────────────────────
            # ultralytics downloads the model into the *current working
            # directory* by default, which may be read-only (e.g. inside an
            # app bundle or /Applications).  Chdir to a guaranteed-writable
            # location so the first-run download always succeeds.
            cache_dir = libraries.model_file().parent
            cache_dir.mkdir(parents=True, exist_ok=True)
            prev_cwd = os.getcwd()
            os.chdir(cache_dir)

            # ── macOS SSL certificates ─────────────────────────────────────
            # Python on macOS ships without the system CA bundle, so HTTPS
            # downloads fail with "certificate verify failed".  Temporarily
            # allow unverified context just for the model download; this is
            # safe because the checksum is verified by ultralytics afterward.
            orig_ctx = ssl._create_default_https_context
            ssl._create_default_https_context = ssl._create_unverified_context

            try:
                _first_in_another_process()
                from ultralytics import YOLO  # type: ignore
                for name in (self.POSE_MODEL, self.MODEL_NAME):
                    try:
                        self._model = YOLO(name)
                        self.model_name = name
                        break
                    except ImportError:
                        raise
                    except Exception as exc:
                        log.warning("Could not load %s (%s)%s", name, exc,
                                    " — trying the plain detector"
                                    if name == self.POSE_MODEL else "")
                if self._model is None:
                    raise RuntimeError("no YOLO model could be loaded")
                self.has_pose = self.model_name == self.POSE_MODEL
            finally:
                os.chdir(prev_cwd)
                ssl._create_default_https_context = orig_ctx

            # Warmup pass so the first real detection is not slow
            dummy = np.zeros((self._imgsz, self._imgsz, 3), dtype=np.uint8)
            self._model(dummy, verbose=False, imgsz=self._imgsz,
                        classes=[self.PERSON_CLASS])
            self._available = True
            log.info("YOLOv8-nano person detector ready: %s (imgsz=%d)%s",
                     self.model_name, self._imgsz,
                     "" if self.has_pose else " — no pose model, aiming down the box")
        except ImportError:
            log.warning("ultralytics not installed — auto-detection unavailable")
        except Exception as exc:
            log.error(f"Failed to load YOLO model: {exc}")

    @property
    def available(self) -> bool:
        return self._available

    def detect(self, frame: np.ndarray) -> list[tuple[int, int, int, int]]:
        """
        Detect all people in frame.
        Returns list of (x, y, w, h) bboxes in frame pixel coordinates.
        """
        return [p.bbox for p in self.detect_people(frame)]

    def detect_people(self, frame: np.ndarray) -> list[Person]:
        """Every person in frame: the box, and the head where the pose model
        could place it (None with the plain model)."""
        if not self._available or self._model is None:
            return []
        try:
            results = self._model(
                frame, verbose=False,
                imgsz=self._imgsz,
                classes=[self.PERSON_CLASS],
                conf=self.CONF_THRESHOLD,
            )
            people = []
            for r in results:
                kps = getattr(r, "keypoints", None) if self.has_pose else None
                xy = kps.xy.cpu().numpy() if kps is not None else None
                cf = (kps.conf.cpu().numpy()
                      if kps is not None and kps.conf is not None else None)
                for i, box in enumerate(r.boxes):
                    x1, y1, x2, y2 = [int(v) for v in box.xyxy[0].tolist()]
                    head, src, body, sure = None, "", {}, 1.0
                    if xy is not None and i < len(xy):
                        points = xy[i], cf[i] if cf is not None else None
                        head, src = head_from_keypoints(*points)
                        body = body_from_keypoints(*points)
                        if points[1] is not None:
                            sure = float(max(points[1][k] for k in KP_FACE))
                    people.append(Person((x1, y1, x2 - x1, y2 - y1), head, src, body, sure,
                                         float(box.conf[0])))
            return people
        except Exception as exc:
            log.warning(f"Detection error: {exc}")
            return []


# ---------------------------------------------------------------------------
# Tracker — OpenCV CSRT correlation tracker
# ---------------------------------------------------------------------------

def _attr_exists(dotted: str) -> bool:
    """Return True if the dotted attribute path exists on cv2."""
    obj = cv2
    try:
        for part in dotted.split(".")[1:]:
            obj = getattr(obj, part)
        return True
    except AttributeError:
        return False


# Constructors per kind, in preference order.  The legacy.* variants live in
# opencv-contrib-python; MOSSE and MedianFlow exist ONLY there, so a plain
# opencv-python install silently falls back to the slower kinds below.
_FACTORIES = {
    TrackerKind.MOSSE: [
        ("cv2.legacy.TrackerMOSSE_create", lambda: cv2.legacy.TrackerMOSSE_create()),
    ],
    TrackerKind.MEDIANFLOW: [
        ("cv2.legacy.TrackerMedianFlow_create",
         lambda: cv2.legacy.TrackerMedianFlow_create()),
    ],
    TrackerKind.KCF: [
        ("cv2.TrackerKCF.create",        lambda: cv2.TrackerKCF.create()),
        ("cv2.legacy.TrackerKCF_create", lambda: cv2.legacy.TrackerKCF_create()),
    ],
    TrackerKind.CSRT: [
        ("cv2.legacy.TrackerCSRT_create", lambda: cv2.legacy.TrackerCSRT_create()),
        ("cv2.TrackerCSRT.create",        lambda: cv2.TrackerCSRT.create()),
    ],
}

# If the requested kind isn't in this OpenCV build, try the rest cheapest-first
# so a missing contrib package degrades to "slower" rather than "broken".
_FALLBACK_ORDER = [TrackerKind.MOSSE, TrackerKind.MEDIANFLOW,
                   TrackerKind.KCF, TrackerKind.CSRT]


def can_follow() -> bool:
    """Whether this OpenCV has any of them.  The plain one has none."""
    return any(_attr_exists(name) for made in _FACTORIES.values() for name, _ in made)


def _factories_for(kind: TrackerKind) -> list:
    ordered = [kind] + [k for k in _FALLBACK_ORDER if k != kind]
    out = []
    for k in ordered:
        out.extend(_FACTORIES.get(k, []))
    return out


class Tracker:
    """
    Wraps an OpenCV correlation tracker for smooth per-frame tracking between
    YOLO detections.  The requested kind is honoured; if this OpenCV build
    lacks it, the remaining kinds are tried cheapest-first.
    """

    def __init__(self):
        self._tracker: Optional[cv2.Tracker] = None
        self._active  = False
        # Which constructor actually started, for the CV TIMING line — the
        # requested kind is not always the one this OpenCV build has.
        self.kind_name = ""
        self._frame_w = 0
        self._frame_h = 0

    @property
    def active(self) -> bool:
        return self._active

    def init(self, frame: np.ndarray,
             bbox: tuple[int, int, int, int],
             kind: TrackerKind = TrackerKind.MOSSE) -> bool:
        """Initialise tracker on bbox (x, y, w, h) in frame coordinates."""
        self._tracker = None
        self._active  = False

        for name, factory in _factories_for(kind):
            try:
                candidate = factory()
                result = candidate.init(frame, bbox)
                # OpenCV ≤4.7: init() returns bool.  OpenCV ≥4.8: init() returns
                # None (C++ void).  Treat None as success — exception = failure.
                if result is not False:
                    self._tracker = candidate
                    self._active  = True
                    self.kind_name = name
                    log.debug(f"Correlation tracker started: {name}")
                    break
                else:
                    log.warning(f"Tracker init returned False: {name} bbox={bbox}")
            except AttributeError:
                log.debug(f"Tracker not present in this OpenCV build: {name}")
            except Exception as exc:
                log.warning(f"Tracker init error: {name}: {type(exc).__name__}: {exc}")

        if not self._active:
            # Probe what is actually available to help diagnose the failure.
            _available = [s for s in [
                "cv2.legacy", "cv2.legacy.TrackerMOSSE_create",
                "cv2.legacy.TrackerMedianFlow_create",
                "cv2.legacy.TrackerCSRT_create",
                "cv2.legacy.TrackerKCF_create", "cv2.TrackerCSRT", "cv2.TrackerKCF",
            ] if _attr_exists(s)]
            log.error(
                "All correlation tracker constructors failed. "
                "Available cv2 tracker symbols: %s",
                _available or ["(none)"],
            )

        self._frame_h, self._frame_w = frame.shape[:2]
        return self._active

    def update(self, frame: np.ndarray) -> TrackResult:
        """Update tracker with new frame. Safe to call from background thread."""
        if not self._active or self._tracker is None:
            return TrackResult(success=False, cx=0.0, cy=0.0, bbox=None)

        ok, bbox = self._tracker.update(frame)
        if not ok:
            self._active = False
            return TrackResult(success=False, cx=0.0, cy=0.0, bbox=None)

        x, y, w, h = [int(v) for v in bbox]
        subj_cx = x + w / 2
        subj_cy = y + h / 2
        return TrackResult(
            success=True,
            cx=subj_cx - self._frame_w / 2,
            cy=subj_cy - self._frame_h / 2,
            bbox=(x, y, w, h),
        )

    def stop(self) -> None:
        self._active  = False
        self._tracker = None
