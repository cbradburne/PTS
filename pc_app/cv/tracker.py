"""
CV tracker — person detection + correlation tracking.

PersonDetector  wraps YOLOv8-nano for real-time person detection — the POSE
                model where it can load it, which also says where each
                person's head is (head_from_keypoints), and the plain one
                where it cannot.
                Requires: pip install ultralytics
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
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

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


# COCO keypoints, as YOLOv8-pose numbers them.
KP_FACE       = (0, 1, 2, 3, 4)      # nose, eyes, ears
KP_SHOULDERS  = (5, 6)
KP_MIN_CONF   = 0.5
# Eye level above the shoulder line, as a fraction of the shoulder width: about
# 25 cm above for 40 cm across on an adult.  Only used when the face is not
# seen — the speaker has turned to the screen, or away.
EYES_ABOVE_SHOULDERS = 0.55


def head_from_keypoints(xy, conf) -> tuple[tuple[float, float] | None, str]:
    """Where a person's head is, from their 17 keypoints.

    The face points that were seen, averaged; failing those, a point above the
    middle of the shoulders; failing those, nothing.  Never the box: the box
    stretches to the floor when a lectern stops hiding the legs, and up to the
    hands when they are raised, and the head does neither.  (2026-09-29: the
    old aim point, 15% down the box, sat on the face behind the lectern and on
    the chin beside it.)
    """
    def seen(k):
        return (conf is None or conf[k] >= KP_MIN_CONF) and (xy[k][0] or xy[k][1])
    face = [xy[k] for k in KP_FACE if seen(k)]
    if face:
        return ((sum(p[0] for p in face) / len(face),
                 sum(p[1] for p in face) / len(face)), "face")
    if all(seen(k) for k in KP_SHOULDERS):
        (lx, ly), (rx, ry) = xy[KP_SHOULDERS[0]], xy[KP_SHOULDERS[1]]
        width = abs(lx - rx)
        return (((lx + rx) / 2, (ly + ry) / 2 - EYES_ABOVE_SHOULDERS * width), "shoulders")
    return None, ""


# ---------------------------------------------------------------------------
# PersonDetector — YOLOv8-nano wrapper
# ---------------------------------------------------------------------------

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
    POSE_MODEL     = "yolov8n-pose.pt"
    MODEL_NAME     = "yolov8n.pt"
    DEFAULT_IMGSZ  = 416

    def __init__(self, imgsz: int = DEFAULT_IMGSZ, device: str | None = None):
        # Inference size.  Left unset, ultralytics uses 640 — which costs
        # 313 ms/frame on a 4-core Kaby Lake vs 88 ms at 416.  Below 320 the
        # curve flattens, so there is little to gain and detail to lose.
        self._imgsz     = int(imgsz)
        # Where the network runs.  None leaves it to ultralytics — an NVIDIA
        # card if there is one, else the processor — which is all the PC app
        # has ever had, and its calls carry no device at all.  The multicam
        # tracker passes "mps" for a Mac's graphics chip, which ultralytics
        # never picks by itself: five windows take 12 ms there, 49 ms on the
        # processor (an M4 Pro, 2026-12-18).
        self._device    = device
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
            cache_dir = Path.home() / ".cache" / "ultralytics"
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
                        classes=[self.PERSON_CLASS], **self._run_kw())
            self._available = True
            log.info("YOLOv8-nano person detector ready: %s (imgsz=%d)%s",
                     self.model_name, self._imgsz,
                     "" if self.has_pose else " — no pose model, aiming down the box")
        except ImportError:
            log.warning(
                "ultralytics not installed — auto-detection unavailable.  "
                "Run:  pip install ultralytics"
            )
        except Exception as exc:
            log.error(f"Failed to load YOLO model: {exc}")

    @property
    def available(self) -> bool:
        return self._available

    @property
    def device(self) -> str:
        """Where the network runs, as given — "" when left to ultralytics."""
        return self._device or ""

    def _run_kw(self) -> dict:
        """The device for every call — nothing at all when none was given, so
        the PC app's calls are exactly what they always were."""
        return {"device": self._device} if self._device else {}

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
                **self._run_kw(),
            )
            people = []
            for r in results:
                people.extend(self._people_from(r))
            return people
        except Exception as exc:
            log.warning(f"Detection error: {exc}")
            return []

    def detect_people_many(self, frames: list[np.ndarray],
                           imgsz: int | None = None) -> list[list[Person]]:
        """Every person in each of several pictures, in ONE call to the
        network — the multicam tracker's windows of one size go through
        together, for far less than a call each.  One list per picture, in
        order; every list empty when the model is missing or the call fails,
        never one picture's people handed to another."""
        if not frames:
            return []
        if not self._available or self._model is None:
            return [[] for _ in frames]
        try:
            results = self._model(
                list(frames), verbose=False,
                imgsz=int(imgsz or self._imgsz),
                classes=[self.PERSON_CLASS],
                conf=self.CONF_THRESHOLD,
                **self._run_kw(),
            )
            out = [self._people_from(r) for r in results]
            if len(out) != len(frames):
                raise RuntimeError(f"{len(out)} results for {len(frames)} pictures")
            return out
        except Exception as exc:
            log.warning(f"Detection error: {exc}")
            return [[] for _ in frames]

    def _people_from(self, r) -> list[Person]:
        """One picture's result as Persons: each box, and its head where the
        pose model could place it."""
        kps = getattr(r, "keypoints", None) if self.has_pose else None
        xy = kps.xy.cpu().numpy() if kps is not None else None
        cf = (kps.conf.cpu().numpy()
              if kps is not None and kps.conf is not None else None)
        people = []
        for i, box in enumerate(r.boxes):
            x1, y1, x2, y2 = [int(v) for v in box.xyxy[0].tolist()]
            head, src = (None, "")
            if xy is not None and i < len(xy):
                head, src = head_from_keypoints(
                    xy[i], cf[i] if cf is not None else None)
            people.append(Person((x1, y1, x2 - x1, y2 - y1), head, src))
        return people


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
                "Available cv2 tracker symbols: %s. "
                "If empty: pip uninstall opencv-python && pip install opencv-contrib-python",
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
