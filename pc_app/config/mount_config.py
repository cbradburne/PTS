"""
Per-mount configuration — persisted to JSON on disk.

Stores:
  - Orientation flags (pan_invert, slider_invert)
  - 4 speed presets per axis group
  - StallGuard thresholds
  - Last known limits (slider, zoom)
  - CV tracking mount assignment
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from comms.locations import CAM_MAX, CAMS
from comms.protocol import STALL_THRESHOLD_SLIDER_DEFAULT, STALL_THRESHOLD_ZOOM_DEFAULT

log = logging.getLogger(__name__)

CONFIG_FILE = Path(__file__).parent.parent / "data" / "config.json"


@dataclass
class SpeedPreset:
    max_speed: int    # physical: deg/sec (PAN/TILT/ZOOM) or mm/sec (SLIDER)
    accel:     int    # physical: deg/sec² (PAN/TILT/ZOOM) or mm/sec² (SLIDER)


@dataclass
class AxisGroupPresets:
    preset_1: SpeedPreset = field(default_factory=lambda: SpeedPreset(1,  1))
    preset_2: SpeedPreset = field(default_factory=lambda: SpeedPreset(5,  5))
    preset_3: SpeedPreset = field(default_factory=lambda: SpeedPreset(10, 10))
    preset_4: SpeedPreset = field(default_factory=lambda: SpeedPreset(15, 15))

    def get(self, preset: int) -> SpeedPreset:
        return getattr(self, f"preset_{preset}")

    def set(self, preset: int, sp: SpeedPreset) -> None:
        setattr(self, f"preset_{preset}", sp)

    def speeds(self) -> list[tuple[float, float]]:
        """The four of them, (top speed, acceleration) each, as a mount reports them."""
        return [(float(p.max_speed), float(p.accel)) for p in map(self.get, (1, 2, 3, 4))]


# Default presets for pan/tilt (deg/sec, deg/sec²)
_DEFAULT_PT_PRESETS = lambda: AxisGroupPresets(
    SpeedPreset(1, 1), SpeedPreset(5, 5), SpeedPreset(10, 10), SpeedPreset(15, 15)
)

# Default presets for slider (mm/sec, mm/sec²)
_DEFAULT_SL_PRESETS = lambda: AxisGroupPresets(
    SpeedPreset(1, 1), SpeedPreset(10, 10), SpeedPreset(20, 20), SpeedPreset(40, 40)
)

# Default zoom preset (single, independent — deg/sec, deg/sec²)
_DEFAULT_ZM_PRESET = lambda: SpeedPreset(40, 40)


@dataclass
class MountConfig:
    mount_id:       int
    label:          str  = ""     # display name; falls back to "Cam {mount_id}" if blank
    has_slider:     bool = False
    pan_invert:     bool = False
    tilt_invert:    bool = False
    slider_invert:  bool = False
    zoom_invert:    bool = False
    lanc_zoom:      bool = False
    look_at_mode:   bool = False
    # Rail inclination in degrees, signed; 0 is level, positive = the rail rises
    # as the slider position increases.  The look-at solver placed both
    # calibration viewpoints on one horizontal line at equal height; on a slope
    # they are not, and two rays anchored at the wrong heights never meet at the
    # subject.
    slider_tilt_deg: float = 0.0
    # How far the usable rail is held back from EACH stall, whole mm.
    slider_end_margin_mm: int = 30
    pan_tilt_presets: AxisGroupPresets = field(default_factory=_DEFAULT_PT_PRESETS)
    slider_presets:   AxisGroupPresets = field(default_factory=_DEFAULT_SL_PRESETS)
    zoom_preset:      SpeedPreset      = field(default_factory=_DEFAULT_ZM_PRESET)
    stall_threshold_slider: int = STALL_THRESHOLD_SLIDER_DEFAULT
    stall_threshold_zoom:   int = STALL_THRESHOLD_ZOOM_DEFAULT
    # How fast a find and a homing run at the end stops: slider mm/s, zoom motor
    # degrees/s.  0 = the mount has not said, or its firmware has no such setting.
    find_speed_slider: int = 0
    find_speed_zoom:   int = 0
    slider_min: Optional[int] = None
    slider_max: Optional[int] = None
    zoom_min:   Optional[int] = None
    zoom_max:   Optional[int] = None
    # CV Track's Speed for this camera (cv/follow_law.py): set by hand where the
    # camera does not say what its lens is, and saved; and how much more or less
    # than the lens gives, which is for this evening only.
    cv_speed:   Optional[float] = None
    cv_trim:    float = 1.0


@dataclass
class AppConfig:
    mounts: dict[int, MountConfig] = field(default_factory=dict)
    cv_mount_id: int = 1               # which mount uses CV tracking
    # CV tracking performance.  The correlation tracker runs on EVERY tick
    # (30 Hz) while YOLO only runs ~3x/s, so the tracker dominates the cost.
    # Measured on a 4-core Kaby Lake: CSRT needs 75 ms per update against a
    # 33 ms budget (343% of a core — it simply cannot keep up), while MOSSE
    # needs 0.66 ms.  MOSSE is accurate enough here because YOLO re-anchors
    # the box ~3x/s, so drift between detections is bounded.
    # Detection size: ultralytics defaults to 640, which costs 313 ms/frame on
    # that CPU vs 88 ms at 416 — and 320 gains little over 416 in quality terms.
    # Run tools/cv_benchmark.py to pick values for a specific machine.
    cv_tracker: str = "mosse"          # mosse | medianflow | kcf | csrt
    cv_detect_size: int = 416          # YOLO input size (256/320/416/512/640)
    bridge_mode: str = "tcp"           # "tcp" or "serial"
    bridge_host: str = "192.168.4.1"   # hub AP IP (TCP mode)
    bridge_tcp_port: int = 7777        # hub TCP port
    bridge_port: str = ""              # serial port name (serial mode)
    joystick_deadzone: float = 0.08
    # No osc_* settings: the OSC surface is the hub's, configured in its
    # firmware and reached on the hub's own address.  See docs/companion.md.
    virtual_keyboard: bool = True      # on-screen keyboard for text entry
                                       # (touchscreen setups with no keyboard)
    numeric_keypad: bool = True        # keypad beside Settings for spin boxes
                                       # (same setups; spin arrows are tiny)
    # A focus crosshair at the end of each camera row.  Off by default: it only
    # does anything with Blackmagic cameras paired to the mounts, and on a rig
    # without them it would be a dead control taking space from the rest.
    focus_buttons: bool = False
    # Ask every mount that moves where it is, and write it in comms.log
    # (comms/position_log.py).  For checking how the mounts move, and off
    # otherwise: each answer is radio traffic nothing else needs.
    log_moves: bool = False
    # Where this PC is (config/here.py): the number of its location, from 0, and
    # what the hub last said of it: the camera on each of its five rows, 0 for
    # none, and its name.
    location: int = 0
    rows: list[int] = field(default_factory=lambda: [1, 2, 3, 4, 5])
    location_name: str = ""

    @property
    def cams(self) -> list[int]:
        """The numbers of the cameras this PC shows, from the top."""
        return [c for c in self.rows if c]

    def mount(self, mount_id: int) -> MountConfig:
        if mount_id not in self.mounts:
            self.mounts[mount_id] = MountConfig(mount_id=mount_id)
        return self.mounts[mount_id]

    def mount_label(self, mount_id: int) -> str:
        """Return the display label, falling back to 'Cam N' if unset."""
        lbl = self.mount(mount_id).label.strip()
        return lbl if lbl else f"Cam {mount_id}"


# ---------------------------------------------------------------------------
# Load / save
# ---------------------------------------------------------------------------

def _sp_from_dict(d: dict) -> SpeedPreset:
    return SpeedPreset(max_speed=d["max_speed"], accel=d["accel"])

def _agp_from_dict(d: dict) -> AxisGroupPresets:
    return AxisGroupPresets(
        preset_1=_sp_from_dict(d["preset_1"]),
        preset_2=_sp_from_dict(d["preset_2"]),
        preset_3=_sp_from_dict(d["preset_3"]),
        preset_4=_sp_from_dict(d["preset_4"]),
    )

def _rows_from(value) -> list[int]:
    """The rows as saved, if they are any: up to five cameras, each once."""
    rows = [c if type(c) is int and 0 <= c <= CAM_MAX else 0 for c in value][:CAMS]
    return [0 if c in rows[:i] else c for i, c in enumerate(rows)]


def _mount_from_dict(d: dict) -> MountConfig:
    mc = MountConfig(mount_id=d["mount_id"])
    mc.label         = d.get("label",          "")
    mc.has_slider    = d.get("has_slider",    True)
    mc.pan_invert    = d.get("pan_invert",    False)
    mc.tilt_invert   = d.get("tilt_invert",   False)
    mc.slider_invert = d.get("slider_invert", False)
    mc.zoom_invert   = d.get("zoom_invert",   False)
    mc.lanc_zoom     = d.get("lanc_zoom",     False)
    mc.look_at_mode  = d.get("look_at_mode",  False)
    mc.slider_tilt_deg = float(d.get("slider_tilt_deg", 0.0))
    mc.slider_end_margin_mm = int(d.get("slider_end_margin_mm", 30))
    if "pan_tilt_presets" in d:
        mc.pan_tilt_presets = _agp_from_dict(d["pan_tilt_presets"])
    # New format: separate slider_presets + zoom_preset
    if "slider_presets" in d:
        mc.slider_presets = _agp_from_dict(d["slider_presets"])
    elif "slider_zoom_presets" in d:
        # Migrate old format — use slider_zoom_presets as slider_presets, keep zoom default
        mc.slider_presets = _agp_from_dict(d["slider_zoom_presets"])
    if "zoom_preset" in d:
        mc.zoom_preset = _sp_from_dict(d["zoom_preset"])
    mc.stall_threshold_slider = d.get("stall_threshold_slider", STALL_THRESHOLD_SLIDER_DEFAULT)
    mc.stall_threshold_zoom   = d.get("stall_threshold_zoom",   STALL_THRESHOLD_ZOOM_DEFAULT)
    mc.slider_min = d.get("slider_min")
    mc.slider_max = d.get("slider_max")
    mc.zoom_min   = d.get("zoom_min")
    mc.zoom_max   = d.get("zoom_max")
    return mc


def load_config() -> AppConfig:
    """Load app-level settings from JSON.

    Mount-specific settings (speed presets, orientation, stall thresholds) are
    stored exclusively in each mount's EEPROM and are fetched live via
    CMD_GET_CONFIG when the config dialog opens.  Only the display label and
    app-level connection settings are persisted here.
    """
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    # Every camera there can be, with defaults
    cfg = AppConfig()
    for i in range(1, CAM_MAX + 1):
        cfg.mounts[i] = MountConfig(mount_id=i)

    if not CONFIG_FILE.exists():
        return cfg

    try:
        with open(CONFIG_FILE) as f:
            data = json.load(f)
        cfg.cv_mount_id       = data.get("cv_mount_id", 1)
        cfg.cv_tracker        = data.get("cv_tracker", "mosse")
        cfg.cv_detect_size    = data.get("cv_detect_size", 416)
        cfg.bridge_mode       = data.get("bridge_mode", "tcp")
        cfg.bridge_host       = data.get("bridge_host", "192.168.4.1")
        cfg.bridge_tcp_port   = data.get("bridge_tcp_port", 7777)
        cfg.bridge_port       = data.get("bridge_port", "")
        cfg.joystick_deadzone = data.get("joystick_deadzone", 0.08)
        cfg.virtual_keyboard  = data.get("virtual_keyboard", True)
        cfg.numeric_keypad    = data.get("numeric_keypad", True)
        cfg.focus_buttons     = data.get("focus_buttons", False)
        cfg.log_moves         = data.get("log_moves", False)
        cfg.location          = int(data.get("location", 0))
        cfg.rows              = _rows_from(data.get("rows", cfg.rows))
        cfg.location_name     = str(data.get("location_name", ""))
        # Load only the display label for each mount — everything else is in EEPROM
        for mid_str, md in data.get("mounts", {}).items():
            mid = int(mid_str)
            if mid in cfg.mounts:
                cfg.mounts[mid].label = md.get("label", "")
                cfg.mounts[mid].cv_speed = md.get("cv_speed")
        return cfg
    except Exception as e:
        log.error(f"Failed to load config: {e}")
        return cfg


def save_config(cfg: AppConfig) -> None:
    """Save app-level settings to JSON.

    Mount-specific settings (speed presets, orientation, stall thresholds) are
    NOT saved here — they live only in each mount's EEPROM, written via the
    protocol commands CMD_SAVE_SPEEDS / CMD_SET_ORIENTATION / CMD_SET_STALL_THRESHOLD.
    """
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = {
            "cv_mount_id":       cfg.cv_mount_id,
            "cv_tracker":        cfg.cv_tracker,
            "cv_detect_size":    cfg.cv_detect_size,
            "bridge_mode":       cfg.bridge_mode,
            "bridge_host":       cfg.bridge_host,
            "bridge_tcp_port":   cfg.bridge_tcp_port,
            "bridge_port":       cfg.bridge_port,
            "joystick_deadzone": cfg.joystick_deadzone,
            "virtual_keyboard":  cfg.virtual_keyboard,
            "numeric_keypad":    cfg.numeric_keypad,
            "focus_buttons":     cfg.focus_buttons,
            "log_moves":         cfg.log_moves,
            "location":          cfg.location,
            "rows":              cfg.rows,
            "location_name":     cfg.location_name,
            # What is this app's own; all other mount settings are in EEPROM
            "mounts": {
                str(mid): {"mount_id": mc.mount_id, "label": mc.label, "cv_speed": mc.cv_speed}
                for mid, mc in cfg.mounts.items()
                if mc.label or mc.cv_speed or mid <= CAMS
            }
        }
        with open(CONFIG_FILE, "w") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        log.error(f"Failed to save config: {e}")
