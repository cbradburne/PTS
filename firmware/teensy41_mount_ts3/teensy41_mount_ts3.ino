/*
 * teensy41_mount.ino — Camera mount main sketch (Teensy 4.1)
 *
 * Receives binary packets from ESP32 (Serial6) via the shared protocol.
 * Dispatches commands to the MountMotion library.
 * Sends STATUS packets back to ESP32 at regular intervals.
 *
 * Teensy 4.1 pin assignments:
 *   Serial6  (RX=25, TX=24)  — ESP32 comms
 *   Serial7  (RX=28, TX=29)  — LANC zoom
 *   Serial3  (RX=15, TX=14)  — TMC2209 Slider
 *   Serial4  (RX=16, TX=17)  — TMC2209 Tilt
 *   Serial5  (RX=21, TX=20)  — TMC2209 Pan
 *   Serial8  (RX=34, TX=35)  — TMC2209 Zoom
 *
 * Requires:
 *   - TeensyStep4      (https://github.com/luni64/TeensyStep4)
 *     (TS3) This test build has TeensyStep 3.0.0 under that interface instead
 *     (TS3) (ts4_on_ts3.h, libraries/TeensyStep): see README.md.
 *   - TMCStepper       (https://github.com/teemuatlut/TMCStepper)
 *   - EEPROM           (built-in Teensy)
 *
 *
 *  Pan Base 270 teeth
 *  Pan metal 30 teeth = 9
 *  Pan metal 36 teeth = 7.5
 *
 *  Tilt large 120 teeth
 *  Tilt small  15 teeth = 8
 *  Tilt small  16 teeth = 7.5
 */

#include <Arduino.h>
#include <EEPROM.h>
#include "MountMotion.h"       // also pulls in protocol.h
#if __has_include("../shared/fw_info.h")
  #include "../shared/fw_info.h"   // which firmware this is, for the health report
  #include "../shared/fw_teensy.h" // ...and a new one without a cable
#else
  #include "shared/fw_info.h"
  #include "shared/fw_teensy.h"
#endif

// ---------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------

// Placeholder identity — NOT per-unit config.  The ESP32 bridge re-stamps its
// own runtime mount ID (chosen on its touchscreen) onto every packet it
// forwards to the hub, and the UART link is point-to-point, so the Teensy
// neither needs nor uses a real identity.  One binary serves all mounts.
#define THIS_MOUNT_ID  0

#define ESP_SERIAL      Serial6    // Teensy 4.1: TX=24, RX=25
#define ESP_SERIAL_BAUD 115200

#define STATUS_INTERVAL_MS  100   // send status to PC every 100ms

// EEPROM layout (bytes)
// v10: slider_end_margin_mm added to MountCfg — how far the usable rail is held
// back from each stall, per mount and settable, so finding the right value is a
// setting rather than a Teensy flash each time.
// v9: slider_tilt_deg added to MountCfg.  The magic MUST move with the layout —
// reading old bytes into the new shape would hand every field after the change
// a value from the wrong offset.  Speeds and orientation flags fall back to
// defaults once on first boot; limits and stall thresholds are untouched, since
// they live in their own blocks whose magics never change for exactly this.
#define EEPROM_MAGIC        0xCB0C
#define EEPROM_ADDR_MAGIC   0
#define EEPROM_ADDR_CONFIG  4

// Limits are stored in a SEPARATE region with their own fixed magic so they
// survive firmware reflashes even when EEPROM_MAGIC changes.  The address is
// fixed at 512 — well clear of the main config struct which tops out ~460 B.
// EEPROM_MAGIC_LIMITS must NEVER change.
#define EEPROM_MAGIC_LIMITS      0xCBFF
#define EEPROM_ADDR_LIMITS_MAGIC 512
#define EEPROM_ADDR_LIMITS       514   // immediately after the 2-byte magic

// Stall thresholds also get their own fixed region so user-tuned values are
// preserved across firmware reflashes (same rationale as limits above).
// Limits struct is 40 bytes → ends at 554.  Place stall block at 598.
// EEPROM_MAGIC_STALL must NEVER change.
#define EEPROM_MAGIC_STALL       0xCBFE
#define EEPROM_ADDR_STALL_MAGIC  598
#define EEPROM_ADDR_STALL        600   // 4 bytes: one threshold per axis

// How fast a find runs at the end stops, a region of its own too: EepromConfig
// cannot take another field without losing everything in it.
// EEPROM_MAGIC_FIND_SPEED must NEVER change.
#define EEPROM_MAGIC_FIND_SPEED      0xCBFD
#define EEPROM_ADDR_FIND_SPEED_MAGIC 604
#define EEPROM_ADDR_FIND_SPEED       606   // 4 bytes: slider, zoom

// AT_POSITION detection thresholds (steps)
#define AT_POS_THRESHOLD_PT   427   // ~0.1 deg at 256 µstep, 15:1 gear
#define AT_POS_THRESHOLD_SZ    80   // ~0.5 mm at 32 µstep slider
// "Parked at the end of the rail" is a REGION, not a target you either hit or
// missed: a look-at move stops near the limit and the operator reads a few mm
// either way as the end.  AT_POS_THRESHOLD_SZ is 0.5 mm, right for deciding
// whether the mount reached a stored position and far too strict for this.
#define AT_END_THRESHOLD_SZ   800   // ~5 mm at 32 µstep slider

// LANC zoom (Serial7 — RX=28, TX=29)
// The LANC device expects 9600 baud, 8E1 framing.
// Commands: "#74N0*" = zoom in speed N (1-8)
//           "#75N0*" = zoom out speed N (1-8)
//           "#7590*" = stop
#define LANC_SERIAL            Serial7
#define LANC_JOG_WATCHDOG_MS   500    // stop LANC if no jog received within this window

// ---------------------------------------------------------------------------
// EEPROM config struct — v2 additions
// ---------------------------------------------------------------------------

// Wire-format subject record (29 bytes — matches SUBJECT_RECORD_LEN in protocol.h)
// Duplicated here in a plain C struct so it can live inside EepromConfig.
struct __attribute__((packed)) SubjectRecord {
    bool  valid;                       // 1B
    char  name[SUBJECT_NAME_LEN];      // 16B
    float x, y, z;                     // 12B  (world coords in mm)
    // total = 29B — matches SUBJECT_RECORD_LEN; packed to suppress float-alignment padding
};
static_assert(sizeof(SubjectRecord) == 29, "SubjectRecord size mismatch");

struct SliderMoveRecord {
    float   start_mm;     // 4B
    float   end_mm;       // 4B
    uint8_t speed_preset; // 1B  (1-4)
    bool    valid;        // 1B
};

struct EepromConfig {
    bool        pan_invert;
    bool        tilt_invert;
    bool        slider_invert;
    bool        zoom_invert;
    bool        lanc_zoom;
    bool        has_slider;
    uint8_t     stall_threshold[4];
    int32_t     min_limit[4];
    int32_t     max_limit[4];
    bool        limits_set[4];
    SpeedPreset pt_presets[5];   // index 0 unused (presets 1-4)
    SpeedPreset sl_presets[5];   // index 0 unused (presets 1-4)
    SpeedPreset zm_preset;       // single zoom preset

    // ── v2 additions ──────────────────────────────────────────────────────
    // NOTE: subjects[] and slider_moves[] intentionally NOT here — both are
    // session-only (RAM only, cleared on power cycle).  Only axis config
    // (limits, speeds, hardware flags) belongs in EEPROM.
    float            pan_deg_per_step;     // calibrated from subject 2-point solve
    float            tilt_deg_per_step;
    float            slider_mm_per_step;   // set when slider limits are found
    bool             look_at_mode;         // v2: slider uses 3D triangulation mode
    // Rail inclination in degrees, signed; 0 is level, positive means the rail
    // RISES as the slider position increases.
    //
    // The look-at solver had both calibration viewpoints on the X axis at equal
    // height.  On a tilted rail they are not: at 21 degrees the camera climbs
    // 358 mm per metre, so a 2 m baseline puts them 717 mm apart vertically.
    // Two rays anchored at the wrong heights do not meet at the subject, and
    // tracking then drifts by degrees as the slider runs.
    float            slider_tilt_deg;

    // How far the usable rail is held back from EACH end stop, in whole mm.  A
    // setting, because the right value is found by trying one and listening, and as
    // a constant every attempt cost a board removal, a re-home, a ref 0/0 and a
    // recalibration.
    uint16_t         slider_end_margin_mm;
};

// ---------------------------------------------------------------------------
// Globals
// ---------------------------------------------------------------------------

static MountMotion  mount;
static PacketParser _parser;
static uint16_t     _tx_seq         = 0;
static uint32_t     _last_status_ms = 0;

// ---------------------------------------------------------------------------
// Volatile slot state (RAM only — not persisted)
// ---------------------------------------------------------------------------

#define NUM_SLOTS 10

// Stored position coordinates for each slot (all axes)
static int32_t _slot_pos[NUM_SLOTS][4];

// Bitmask: bit N set = slot N has a stored position
static uint16_t _slot_occupied = 0;

// Look-at subjects (RAM only — volatile, cleared on power cycle)
static SubjectRecord _subjects[MAX_SUBJECTS];
// How far each subject's sightings missed its solved point, and which way round the
// head goes to it (SubjectAimFix in shared/subject_aim.h).  Beside _subjects rather
// than in it: SubjectRecord is the
// wire format of CMD_SUBJECT_LIST, byte for byte, and this never leaves the
// mount.  RAM only, like the subjects themselves.
static SubjectAimFix _subject_fix[MAX_SUBJECTS];

// Slider move records (RAM only — volatile, set fresh each session)
static SliderMoveRecord _slider_moves[MAX_SLIDER_MOVES];

// Bitmask: bit N set = mount is currently AT slot N's position
static uint16_t _slot_at       = 0;

// Active speed preset indices
static uint8_t _active_pt_preset = 2;   // 1-4
static uint8_t _active_sl_preset = 2;   // 1-4

// Target slot for in-progress CMD_GOTO_SLOT move (0xFF = none)
static uint8_t  _target_slot        = TARGET_SLOT_NONE;
static uint8_t  _prev_motion_state  = STATE_IDLE;

// ---------------------------------------------------------------------------
// v2 — Subject calibration state machine (RAM only)
// ---------------------------------------------------------------------------

enum class CalibState : uint8_t {
    IDLE,
    MOVING_TO_B,       // slider moving to opposite end after obs A recorded
    WAIT_B,            // waiting for operator to aim and send CMD_ADD_SUBJECT_SET_B
    MOVING_TO_THIRD,   // the subject is stored; slider moving to the third place
    WAIT_THIRD,        // waiting for the third aim: the same command
};

// An aim, as it was taken.  Pan and tilt are LOGICAL steps, orientation inversion
// undone, which is what getPanDeg() and getTiltDeg() count in: angle = steps *
// deg/step + reference.  Kept as steps, so that all the aims of a subject are read
// against one and the same reference, whatever was done to it in between.
struct CalibAim {
    float   mm     = 0.0f;   // along the rail
    int32_t slider = 0;      // the same, in the motor's own steps
    int32_t pan    = 0;
    int32_t tilt   = 0;
};

static int8_t        _la_last_direction = -1;   // direction of last CMD_START_LOOK_AT_MOVE (0=min, 1=max, -1=unknown)
static CalibState    _calib_state       = CalibState::IDLE;
static uint8_t       _calib_subject_id  = 0;
static char          _calib_name[SUBJECT_NAME_LEN] = {};
static CalibAim      _calib_aim[3];             // A, B and the third
static uint8_t       _calib_third_place = CALIB_IN_THE_MIDDLE;
static SubjectSolved _calib_solved      = {};   // what CALIB_SOLVED tells of it

// ---------------------------------------------------------------------------
// LANC zoom state
// ---------------------------------------------------------------------------

// LANC zoom state
static int8_t   _lanc_speed             = 0;     // last speed transmitted (-8..+8; 0=stopped)
static uint32_t _lanc_jog_last_ms       = 0;     // millis() of last non-zero zoom jog
static bool     _lanc_serial_init       = false; // true once LANC_SERIAL.begin() called
static bool     _lanc_connected         = false; // true once camera replied to our probe

// ---------------------------------------------------------------------------
// EEPROM helpers
// ---------------------------------------------------------------------------

// Shadow config — updated in place by command handlers, then flushed by save_full_config()
static EepromConfig _cfg = {};

// Limits-only record — stored at a fixed address with its own magic so that
// limits survive firmware reflashes even when the main config magic changes.
// slider_mm_per_step is included because getSliderMm() returns 0 without it,
// making triangulation fail (both xa and xb appear to be 0mm).
struct EepromLimits {
    bool    limits_set[4];
    int32_t min_limit[4];
    int32_t max_limit[4];
    float   slider_mm_per_step;   // needed for getSliderMm() to return correct values
};

static void save_limits() {
    EepromLimits lim;
    for (int i = 0; i < 4; i++) {
        lim.limits_set[i] = _cfg.limits_set[i];
        lim.min_limit[i]  = _cfg.min_limit[i];
        lim.max_limit[i]  = _cfg.max_limit[i];
    }
    lim.slider_mm_per_step = _cfg.slider_mm_per_step;
    EEPROM.put(EEPROM_ADDR_LIMITS_MAGIC, (uint16_t)EEPROM_MAGIC_LIMITS);
    EEPROM.put(EEPROM_ADDR_LIMITS, lim);
    Serial.println("[save_limits] limits written to dedicated EEPROM region");
}

static void load_limits_if_valid() {
    uint16_t magic;
    EEPROM.get(EEPROM_ADDR_LIMITS_MAGIC, magic);
    if (magic != EEPROM_MAGIC_LIMITS) {
        Serial.println("[load_limits] no valid limits block found");
        return;
    }
    EepromLimits lim;
    EEPROM.get(EEPROM_ADDR_LIMITS, lim);
    for (int i = 0; i < 4; i++) {
        if (!lim.limits_set[i]) continue;
        _cfg.limits_set[i] = true;
        _cfg.min_limit[i]  = lim.min_limit[i];
        _cfg.max_limit[i]  = lim.max_limit[i];
        if (i == AXIS_ZOOM && _cfg.zoom_invert)
            mount.setLimits((Axis)AXIS_ZOOM, -(int32_t)lim.max_limit[i], 0);
        else
            mount.setLimits((Axis)i, lim.min_limit[i], lim.max_limit[i]);
        Serial.printf("[load_limits] axis %d: min=%ld  max=%ld\n",
                      i, (long)lim.min_limit[i], (long)lim.max_limit[i]);
    }
    // Restore slider_mm_per_step so getSliderMm() returns correct values.
    // Fall back to the nominal constant if the stored value looks invalid.
    float mm_step = lim.slider_mm_per_step;
    if (mm_step <= 0.0f) mm_step = NOMINAL_SLIDER_MM_PER_STEP;
    _cfg.slider_mm_per_step = mm_step;
    mount.setSliderMmPerStep(mm_step);
    Serial.printf("[load_limits] slider_mm_per_step=%.6f\n", mm_step);
}

// Persist stall thresholds to their own fixed region so they survive a
// EEPROM_MAGIC change (firmware reflash).  Called automatically from
// save_full_config() so the region is always kept in sync.
static void save_stall_thresholds() {
    uint8_t buf[4];
    for (int i = 0; i < 4; i++) buf[i] = _cfg.stall_threshold[i];
    EEPROM.put(EEPROM_ADDR_STALL_MAGIC, (uint16_t)EEPROM_MAGIC_STALL);
    EEPROM.put(EEPROM_ADDR_STALL, buf);
    Serial.printf("[save_stall] sl=%d  zm=%d\n",
                  buf[AXIS_SLIDER], buf[AXIS_ZOOM]);
}

// Load stall thresholds from the dedicated region into _cfg and apply to
// the motor drivers.  Returns true if the region was valid.  Called during
// the magic-mismatch boot path so user-tuned values are not overwritten by
// a reflash.
static bool load_stall_thresholds_if_valid() {
    uint16_t magic;
    EEPROM.get(EEPROM_ADDR_STALL_MAGIC, magic);
    if (magic != EEPROM_MAGIC_STALL) {
        Serial.println("[load_stall] no valid stall block — using defaults");
        return false;
    }
    uint8_t buf[4];
    EEPROM.get(EEPROM_ADDR_STALL, buf);
    for (int i = 0; i < 4; i++) {
        if (buf[i] == 0) buf[i] = DEFAULT_STALL_THRESHOLD[i];  // 0 is invalid
        _cfg.stall_threshold[i] = buf[i];
        mount.setStallThreshold((Axis)i, buf[i]);
    }
    Serial.printf("[load_stall] restored: sl=%d  zm=%d\n",
                  buf[AXIS_SLIDER], buf[AXIS_ZOOM]);
    return true;
}

// How fast a find and a homing run at the end stops: slider mm/s, zoom motor
// degrees/s (FIND_SPEED_* in shared/protocol.h), 0 = the default.
static uint16_t _find_speed[2] = {};

static void save_find_speeds() {
    EEPROM.put(EEPROM_ADDR_FIND_SPEED_MAGIC, (uint16_t)EEPROM_MAGIC_FIND_SPEED);
    EEPROM.put(EEPROM_ADDR_FIND_SPEED, _find_speed);
}

static void load_find_speeds() {
    uint16_t magic;
    EEPROM.get(EEPROM_ADDR_FIND_SPEED_MAGIC, magic);
    if (magic != EEPROM_MAGIC_FIND_SPEED) return;          // never set
    EEPROM.get(EEPROM_ADDR_FIND_SPEED, _find_speed);
    mount.setFindSpeed(AXIS_SLIDER, _find_speed[0]);
    mount.setFindSpeed(AXIS_ZOOM,   _find_speed[1]);
    Serial.printf("[load_find_speeds] sl=%u mm/s  zm=%u deg/s\n",
                  (unsigned)mount.getFindSpeed(AXIS_SLIDER), (unsigned)mount.getFindSpeed(AXIS_ZOOM));
}

static void eeprom_load() {
    load_find_speeds();
    Serial.println("[eeprom_load] reading magic...");
    uint16_t magic;
    EEPROM.get(EEPROM_ADDR_MAGIC, magic);
    Serial.printf("[eeprom_load] magic=0x%04X (expect 0x%04X)\n", magic, (uint16_t)EEPROM_MAGIC);

    if (magic != EEPROM_MAGIC) {
        // First boot or layout change — seed _cfg with safe defaults, then
        // immediately write them to EEPROM with the new magic so that:
        //   (a) CONFIG_REPORT is truthful from the first boot, and
        //   (b) the first save_full_config() from any command doesn't burn a
        //       partially-zero _cfg (e.g. orientation flags all-false) that
        //       would silently overwrite real settings on the next load.
        Serial.println("[eeprom_load] magic mismatch — writing defaults to EEPROM");
        // Stall thresholds survive in their own fixed region; only fall back
        // to DEFAULT_STALL_THRESHOLD when that region is also uninitialised.
        if (!load_stall_thresholds_if_valid()) {
            for (int i = 0; i < 4; i++)
                _cfg.stall_threshold[i] = DEFAULT_STALL_THRESHOLD[i];
        }
        _cfg.has_slider   = true;
        _cfg.look_at_mode = false;
        _cfg.slider_end_margin_mm = SLIDER_END_MARGIN_MM_DEFAULT;
        mount.setSliderEndMarginMm(_cfg.slider_end_margin_mm);
        // Seed preset defaults to match MountMotion's DEFAULT_*_PRESETS.
        // Index 0 unused; presets 1-4 match the arrays in MountMotion.cpp.
        const SpeedPreset pt_defs[5] = {{0,0},{1,1},{5,5},{10,10},{15,15}};
        const SpeedPreset sl_defs[5] = {{0,0},{1,1},{10,10},{20,20},{40,40}};
        for (int i = 0; i < 5; i++) {
            _cfg.pt_presets[i] = pt_defs[i];
            _cfg.sl_presets[i] = sl_defs[i];
        }
        _cfg.zm_preset = {40, 40};
        // Limits survive magic changes via their own dedicated block.
        load_limits_if_valid();
        // Write defaults now so EEPROM is consistent from this point forward.
        save_full_config();
        return;
    }

    Serial.println("[eeprom_load] magic OK — reading config struct...");
    EepromConfig cfg;
    EEPROM.get(EEPROM_ADDR_CONFIG, cfg);
    Serial.printf("[eeprom_load] lanc_zoom=%d  pan_inv=%d  tilt_inv=%d  slider_inv=%d  zoom_inv=%d  has_slider=%d\n",
                  (int)cfg.lanc_zoom, (int)cfg.pan_invert, (int)cfg.tilt_invert,
                  (int)cfg.slider_invert, (int)cfg.zoom_invert, (int)cfg.has_slider);

    mount.setOrientation(cfg.pan_invert, cfg.tilt_invert, cfg.slider_invert, cfg.zoom_invert);
    mount.setHasSlider(cfg.has_slider);
    mount.setLookAtMode(cfg.look_at_mode);
    if (cfg.lanc_zoom) lanc_ensure_init();

    for (int i = 0; i < 4; i++) {
        mount.setStallThreshold((Axis)i, cfg.stall_threshold[i]);
        if (cfg.limits_set[i]) {
            // EEPROM always stores (0, +travel).  For inverted zoom the motor
            // coordinate frame runs (-travel, 0), so flip sign at load time.
            if (i == AXIS_ZOOM && cfg.zoom_invert)
                mount.setLimits((Axis)AXIS_ZOOM, -(int32_t)cfg.max_limit[i], 0);
            else
                mount.setLimits((Axis)i, cfg.min_limit[i], cfg.max_limit[i]);
        }
    }

    for (int p = 1; p <= 4; p++) {
        mount.setSpeedPreset(GROUP_PAN_TILT,    p, cfg.pt_presets[p]);
        mount.setSpeedPreset(GROUP_SLIDER_ZOOM, p, cfg.sl_presets[p]);
    }
    mount.setZoomPreset(cfg.zm_preset);

    // v2 — restore calibrated deg/step and mm/step values.
    // Validate pan/tilt dps against nominal ±25%.  A bad refinement from a
    // prior failed calibration can save a wildly wrong value that causes every
    // subsequent calibration to produce pan angles > 90° (rays pointing
    // backward) and fail.  If out of range, fall back to nominal so the next
    // calibration starts clean.
    // deg/step always comes from the drive geometry, never from EEPROM.
    //
    // The stored value only ever existed because each subject calibration used
    // to write a refined one back.  That is gone — it moved the global angular
    // frame under every subject already stored, and since subjects are kept as
    // solved POINTS rather than the observations behind them, nothing could
    // re-derive them.  A second calibration lost the first.
    //
    // So the field is vestigial, and a mount that has been calibrated under the
    // old firmware is still carrying a bent scale in EEPROM.  Ignoring it is
    // what un-bends those without making anyone wipe their config: the tooth
    // counts in MountMotion.h are the source of truth and are exact.
    cfg.pan_deg_per_step  = NOMINAL_PAN_DEG_PER_STEP;
    cfg.tilt_deg_per_step = NOMINAL_TILT_DEG_PER_STEP;
    mount.setDegPerStep(NOMINAL_PAN_DEG_PER_STEP, NOMINAL_TILT_DEG_PER_STEP);
    Serial.printf("[eeprom_load] dps from drive geometry: pan=%.8f  tilt=%.8f\n",
                  NOMINAL_PAN_DEG_PER_STEP, NOMINAL_TILT_DEG_PER_STEP);
    if (cfg.slider_mm_per_step > 0.0f) mount.setSliderMmPerStep(cfg.slider_mm_per_step);
    // The look-at maths lives in MountMotion; it needs the rail geometry too.
    mount.setSliderTiltDeg(cfg.slider_tilt_deg);
    // Clamped on the way in as well as on the way from a command: a zero here
    // means EEPROM from before this field existed, and zero margin is the
    // grinding this setting exists to prevent.
    if (cfg.slider_end_margin_mm < SLIDER_END_MARGIN_MM_MIN ||
        cfg.slider_end_margin_mm > SLIDER_END_MARGIN_MM_MAX)
        cfg.slider_end_margin_mm = SLIDER_END_MARGIN_MM_DEFAULT;
    mount.setSliderEndMarginMm(cfg.slider_end_margin_mm);
    Serial.printf("[eeprom_load] slider end margin = %u mm\n",
                  (unsigned)cfg.slider_end_margin_mm);

    Serial.printf("[eeprom_load] sl_mm_step=%.8f\n", cfg.slider_mm_per_step);

    // Mirror loaded config into _cfg so save_full_config() doesn't clobber
    // valid EEPROM data when any single command triggers a save.
    _cfg = cfg;
}

static void save_full_config() {
    EEPROM.put(EEPROM_ADDR_MAGIC,  (uint16_t)EEPROM_MAGIC);
    EEPROM.put(EEPROM_ADDR_CONFIG, _cfg);
    save_stall_thresholds();  // keep dedicated region in sync for flash-survival
}

// ---------------------------------------------------------------------------
// What a find and a homing go by
// ---------------------------------------------------------------------------

// The usual threshold and speed for the slider and the zoom (shared/protocol.h), once: at
// the first start with this on a mount that has no find speed in its EEPROM.  Its
// thresholds are from firmware that felt for the ends another way, and a threshold
// belongs to its speed.  Whatever is set after that stays.
static void take_usual_find_settings_once() {
    uint16_t magic;
    EEPROM.get(EEPROM_ADDR_FIND_SPEED_MAGIC, magic);
    if (magic == EEPROM_MAGIC_FIND_SPEED) return;
    Serial.printf("[find settings] the usual ones, for sl=%d  zm=%d\n",
                  _cfg.stall_threshold[AXIS_SLIDER], _cfg.stall_threshold[AXIS_ZOOM]);
    for (Axis axis : { AXIS_SLIDER, AXIS_ZOOM }) {
        _cfg.stall_threshold[(int)axis] = DEFAULT_STALL_THRESHOLD[(int)axis];
        mount.setStallThreshold(axis, DEFAULT_STALL_THRESHOLD[(int)axis]);
    }
    save_full_config();
    save_find_speeds();      // 0 and 0, the usual ones, and the magic: from now on its own
}

// The axis's stall threshold and find speed, as CMD_FIND_LIMITS, CMD_FIND_HOME and
// CMD_SET_STALL_THRESHOLD bring them after the axis, and kept, so that every client
// goes by the same ones: threshold(1) [ + find speed(2) ].  A threshold of 0 and a
// speed that is not there leave what there is.
static void take_find_settings(Axis axis, const uint8_t *p, uint8_t len) {
    if (len >= 2 && p[1] > 0) {
        mount.setStallThreshold(axis, p[1]);
        _cfg.stall_threshold[(int)axis] = p[1];
        save_full_config();
    }
    if (len >= 4 && (axis == AXIS_SLIDER || axis == AXIS_ZOOM)) {
        const uint16_t speed = (uint16_t)((p[2] << 8) | p[3]);
        mount.setFindSpeed(axis, speed);
        _find_speed[axis == AXIS_ZOOM ? 1 : 0] = speed;
        save_find_speeds();
    }
}

// ---------------------------------------------------------------------------
// Send a packet to the ESP32
// ---------------------------------------------------------------------------

static void send_packet(CmdType cmd, const uint8_t *payload, uint8_t len) {
    uint8_t  buf[PKT_BUF_SIZE + 4];
    uint16_t total = build_packet(buf, THIS_MOUNT_ID, ++_tx_seq, cmd, payload, len);
    ESP_SERIAL.write(buf, total);
}

// ---------------------------------------------------------------------------
// LANC zoom helpers
// ---------------------------------------------------------------------------

// Initialise LANC serial port once (safe to call multiple times).
static void lanc_ensure_init() {
    if (!_lanc_serial_init) {
        LANC_SERIAL.begin(9600, SERIAL_8E1);
        _lanc_serial_init = true;
        // Camera initiates the handshake by sending %000* — we reply &00080* each time.
        // Do NOT send proactively; just wait for the camera.
        Serial.println("[LANC] Serial7 init: 9600 8E1 — waiting for camera %000* handshake");
    }
}

// Map joystick velocity (-1000..+1000) to LANC speed (-8..+8).
// Protocol encodes speed as digit 1 (slow) to 8 (fast) in the command string.
// Any non-zero velocity produces at least speed 1 (ceiling division).
static int8_t lanc_map_speed(int16_t vel) {
    if (vel == 0) return 0;
    int abs_vel = abs((int)vel);
    int8_t spd  = (int8_t)((abs_vel * 8 + 999) / 1000);  // ceiling → 1..8
    if (spd > 8) spd = 8;
    return (vel > 0) ? spd : (int8_t)-spd;
}

// Transmit a LANC zoom command.
//   speed > 0 → zoom in  : "#74N0*"  (N = speed, 1-8)
//   speed < 0 → zoom out : "#75N0*"  (N = -speed, 1-8)
//   speed = 0 → stop     : "#7590*"
static void lanc_send_zoom(int8_t speed) {
    char cmd[8];
    if (speed > 0) {
        cmd[0]='#'; cmd[1]='7'; cmd[2]='4'; cmd[3]=(char)('0'+speed);
        cmd[4]='0'; cmd[5]='*'; cmd[6]='\0';
    } else if (speed < 0) {
        cmd[0]='#'; cmd[1]='7'; cmd[2]='5'; cmd[3]=(char)('0'+(-speed));
        cmd[4]='0'; cmd[5]='*'; cmd[6]='\0';
    } else {
        cmd[0]='#'; cmd[1]='7'; cmd[2]='5'; cmd[3]='9';
        cmd[4]='0'; cmd[5]='*'; cmd[6]='\0';
    }
    LANC_SERIAL.print(cmd);
    Serial.printf("[LANC] TX: %s\n", cmd);
}

// Service the LANC RX buffer.
// Must be called from loop() whenever lanc_zoom is active.
static void lanc_service() {
    static char    rx_buf[12];
    static uint8_t rx_len = 0;

    while (LANC_SERIAL.available()) {
        char c = (char)LANC_SERIAL.read();

        if (c == '%' || c == '$' || c == '&') {
            rx_len = 0;
        }
        if (rx_len < (uint8_t)(sizeof(rx_buf) - 1)) {
            rx_buf[rx_len++] = c;
            rx_buf[rx_len]   = '\0';
        }
        if (c == '*') {
            if (strcmp(rx_buf, "%000*") == 0) {
                // Camera handshake — must reply with &00080* every time it arrives.
                // The camera will not accept any commands until it receives this reply.
                LANC_SERIAL.print("&00080*");
                if (!_lanc_connected) {
                    _lanc_connected = true;
                    Serial.println("[LANC] Connected — replied &00080* to camera handshake");
                }
            } else {
                // Camera response to a command (e.g. "$74300*" = zoom in ack)
                Serial.printf("[LANC] RX: %s\n", rx_buf);
            }
            rx_len = 0;
        }
    }
}

// Live positions in physical units, adaptive rate (5 Hz moving / 1 Hz idle) —
// see CMD_POSITION in shared/protocol.h.  Deliberately separate from the
// 50 Hz STATUS: position is slow data and rides a slow packet.
static void send_position() {
    MountStatusSnapshot s = mount.getStatus();
    uint8_t p[17];
    write_be_float(p + 0,  mount.positionPhys(AXIS_PAN));
    write_be_float(p + 4,  mount.positionPhys(AXIS_TILT));
    write_be_float(p + 8,  _cfg.has_slider ? mount.positionPhys(AXIS_SLIDER) : 0.0f);
    write_be32(p + 12, (uint32_t)s.pos[AXIS_ZOOM]);
    p[16] = mount.movingMask();
    send_packet(CMD_POSITION, p, 17);
}

static void send_status() {
    MountStatusSnapshot s = mount.getStatus();

    // v2: keep FLAG_REF_SET and FLAG_LOOK_AT_ACTIVE in flags byte
    // (MountMotion already sets/clears these via _setFlag/_clearFlag)

    // PayloadStatus: 10 bytes.
    uint8_t payload[10];

    payload[0] = (uint8_t)s.state;           // State (e.g., IDLE, MOVING)
    payload[1] = s.flags | (_cfg.look_at_mode ? (uint8_t)FLAG_LOOK_AT_MODE : 0);  // Flags (at limits, ref_set, look_at_active, look_at_mode)
    payload[2] = _active_pt_preset;          // PT Speed preset index
    payload[3] = _active_sl_preset;          // SL Speed preset index

    // Use big-endian helpers for the 16-bit masks (as defined in protocol.h)
    write_be16(payload + 4, _slot_occupied); // Bits 0-9: which slots have data
    write_be16(payload + 6, _slot_at);       // Bits 0-9: which slots are at position

    payload[8] = _target_slot;               // The slot we are currently moving to
    payload[9] = mount.getLaSubjectId();     // Active look-at subject (0-7, 0xFF = none)

    send_packet(CMD_STATUS, payload, 10);
}

// CMD_CONFIG_REPORT — orientation flags + 9 speed presets + 2 stall thresholds,
// and what has been added since.
// Payload layout: 83 bytes
//   [0]       orientation flags (bit0=pan_invert, bit1=slider_invert, bit2=has_slider,
//                                bit3=zoom_invert, bit4=lanc_zoom, bit5=tilt_invert)
//   [1..32]   4 × PT preset: uint32 max_speed, uint32 accel (presets 1-4)
//   [33..64]  4 × SL preset: uint32 max_speed, uint32 accel (presets 1-4)
//   [65..72]  1 × ZM preset: uint32 max_speed, uint32 accel
//   [73]      stall_threshold[AXIS_SLIDER]
//   [74]      stall_threshold[AXIS_ZOOM]
//   [75..76]  slider tilt, int16, tenths of a degree, signed
//   [77..78]  slider end margin, uint16, mm
//   [79..82]  find speed, uint16: slider mm/s, zoom degrees/s
static void send_config_report() {
    uint8_t payload[CONFIG_REPORT_FIND_SPEED_LEN];
    payload[0] = (_cfg.pan_invert    ? 0x01 : 0) |
                 (_cfg.slider_invert ? 0x02 : 0) |
                 (_cfg.has_slider    ? 0x04 : 0) |
                 (_cfg.zoom_invert   ? 0x08 : 0) |
                 (_cfg.lanc_zoom     ? 0x10 : 0) |
                 (_cfg.tilt_invert   ? 0x20 : 0) |
                 (_cfg.look_at_mode  ? 0x40 : 0);
    for (int p = 1; p <= 4; p++) {
        int off = 1 + (p - 1) * 8;
        write_be32(payload + off,     _cfg.pt_presets[p].max_speed);
        write_be32(payload + off + 4, _cfg.pt_presets[p].acceleration);
    }
    for (int p = 1; p <= 4; p++) {
        int off = 33 + (p - 1) * 8;
        write_be32(payload + off,     _cfg.sl_presets[p].max_speed);
        write_be32(payload + off + 4, _cfg.sl_presets[p].acceleration);
    }
    write_be32(payload + 65, _cfg.zm_preset.max_speed);
    write_be32(payload + 69, _cfg.zm_preset.acceleration);
    payload[73] = _cfg.stall_threshold[AXIS_SLIDER];
    payload[74] = _cfg.stall_threshold[AXIS_ZOOM];
    // [75..76] rail inclination, tenths of a degree, signed.  Reported so the
    // config dialog shows what the MOUNT holds rather than what was last typed.
    {
        int16_t t10 = (int16_t)lroundf(_cfg.slider_tilt_deg * 10.0f);
        payload[75] = (uint8_t)((uint16_t)t10 >> 8);
        payload[76] = (uint8_t)((uint16_t)t10 & 0xFF);
    }
    // [77..78] slider end margin, whole mm.  Reported for the same reason as
    // the tilt: the dialog should show what the MOUNT holds, not what was last
    // typed at it.
    write_be16(payload + 77, _cfg.slider_end_margin_mm);
    write_be16(payload + 79, mount.getFindSpeed(AXIS_SLIDER));
    write_be16(payload + 81, mount.getFindSpeed(AXIS_ZOOM));
    send_packet(CMD_CONFIG_REPORT, payload, CONFIG_REPORT_FIND_SPEED_LEN);
}

// CMD_STATE_REPORT — bitmasks, active presets and axis limits (22 bytes)
static void send_state_report() {
    uint8_t payload[STATE_REPORT_LIMITS_LEN];
    uint8_t *p = payload;

    write_be16(p,     _slot_occupied);  // +0: Which slots have data
    write_be16(p + 2, _slot_at);        // +2: Which slots are currently at position
    p[4] = _active_pt_preset;           // +4: Active PT speed preset
    p[5] = _active_sl_preset;           // +5: Active SL speed preset

    // The limits, which this report used to leave out entirely.
    //
    // They live in EEPROM and are restored into `mount` at boot, so the mount
    // has known them since the last find-limits.  CMD_LIMITS_FOUND was the only
    // thing that ever told a client, and that fires once, when the find runs —
    // so a client started afterwards never heard.  Reopening the PC app greyed
    // out the run-to-the-end buttons on a rail that had been calibrated for
    // weeks, until find-limits was run again purely to re-announce the answer.
    //
    // An axis with no limits reports 0/0, which is what the PC already reads as
    // "unknown" — the receiving side has been waiting for these fields since
    // before they were sent.
    bool sl_known = mount.hasLimits(AXIS_SLIDER);
    bool zm_known = mount.hasLimits(AXIS_ZOOM);
    write_be32(p +  6, (uint32_t)(sl_known ? mount.getMinLimit(AXIS_SLIDER) : 0));
    write_be32(p + 10, (uint32_t)(sl_known ? mount.getMaxLimit(AXIS_SLIDER) : 0));
    write_be32(p + 14, (uint32_t)(zm_known ? mount.getMinLimit(AXIS_ZOOM)   : 0));
    write_be32(p + 18, (uint32_t)(zm_known ? mount.getMaxLimit(AXIS_ZOOM)   : 0));

    send_packet(CMD_STATE_REPORT, payload, STATE_REPORT_LIMITS_LEN);
}

// ---------------------------------------------------------------------------
// AT_POSITION detection — called from loop()
// ---------------------------------------------------------------------------

static void update_slot_at_mask() {
    MountStatusSnapshot s = mount.getStatus();

    // _slot_pos stores logical (pre-orientation) coordinates so that moveTo()
    // arrives at the correct physical position.  Convert the current physical
    // positions to the same logical space before comparing.
    int32_t cur[4];
    cur[AXIS_PAN]    = _cfg.pan_invert    ? -s.pos[AXIS_PAN]    : s.pos[AXIS_PAN];
    cur[AXIS_TILT]   = _cfg.tilt_invert   ? -s.pos[AXIS_TILT]   : s.pos[AXIS_TILT];
    cur[AXIS_SLIDER] = _cfg.slider_invert ? -s.pos[AXIS_SLIDER] : s.pos[AXIS_SLIDER];
    cur[AXIS_ZOOM]   = s.pos[AXIS_ZOOM];

    uint16_t new_at = 0;
    for (int slot = 0; slot < NUM_SLOTS; slot++) {
        if (!(_slot_occupied & (1u << slot))) continue;

        if (abs(cur[AXIS_PAN]    - _slot_pos[slot][AXIS_PAN])    <= AT_POS_THRESHOLD_PT &&
            abs(cur[AXIS_TILT]   - _slot_pos[slot][AXIS_TILT])   <= AT_POS_THRESHOLD_PT &&
            abs(cur[AXIS_SLIDER] - _slot_pos[slot][AXIS_SLIDER]) <= AT_POS_THRESHOLD_SZ &&
            abs(cur[AXIS_ZOOM]   - _slot_pos[slot][AXIS_ZOOM])   <= AT_POS_THRESHOLD_SZ) {
            new_at |= (1u << slot);
        }
    }
    // In look-at mode slots 8 and 9 hold no stored position — they ARE the
    // ◀/▶ arrows, and a lit arrow asserts "the slider is parked at that end of
    // the rail".  Report it through the same mask as every other border, so it
    // clears the moment the slider leaves the end no matter which client moved
    // it.  The PC app previously latched this locally, which meant it could
    // only notice slides it had sent itself: one driven from the hub display or
    // the web app left the arrow green with the slider mid-rail.
    //
    // Which physical limit each arrow means is exactly the mapping
    // CMD_START_LOOK_AT_MOVE uses — slider_invert flips what "left" is — and
    // the two must agree, or the arrow that takes you to an end is not the one
    // that lights when you get there.
    if (_cfg.look_at_mode && _cfg.has_slider && mount.hasLimits(AXIS_SLIDER)) {
        int32_t sl_phys   = s.pos[AXIS_SLIDER];
        int32_t phys_min  = mount.getMinLimit(AXIS_SLIDER);
        int32_t phys_max  = mount.getMaxLimit(AXIS_SLIDER);
        int32_t left_end  = _cfg.slider_invert ? phys_max : phys_min;
        int32_t right_end = _cfg.slider_invert ? phys_min : phys_max;
        if (abs(sl_phys - left_end)  <= AT_END_THRESHOLD_SZ) new_at |= (1u << 8);
        if (abs(sl_phys - right_end) <= AT_END_THRESHOLD_SZ) new_at |= (1u << 9);
    }

    _slot_at = new_at;
}

// ---------------------------------------------------------------------------
// Home-complete callback  (called by findHome() when homing finishes)
// ---------------------------------------------------------------------------

// Every run at an end stop as it ends, for the PC's log (see LimitRunReport in
// protocol.h).  The axis stands by then, so the few ms this takes cost nothing.
static void on_limit_run(const LimitRunReport &run) {
    uint8_t buf[PKT_BUF_SIZE + 4];
    uint16_t len = build_find_run(buf, THIS_MOUNT_ID, ++_tx_seq, &run);
    ESP_SERIAL.write(buf, len);
}

// A find's result, with what it measured (see LimitFindReport in protocol.h) for
// the PC's Find Limits dialog.  Clients that predate the readings read the first
// 9 bytes and never see the rest.
static void send_limits_found(Axis axis, int32_t min_steps, int32_t max_steps) {
    uint8_t buf[PKT_BUF_SIZE + 4];
    uint16_t len = build_limits_found_report(buf, THIS_MOUNT_ID, ++_tx_seq, axis,
                                             min_steps, max_steps,
                                             &mount.limitFindReport());
    ESP_SERIAL.write(buf, len);
}

// Tell every client this axis has no limits: LIMITS_FOUND 0/0, which they
// already read as "unknown".  A real result never looks like this: the home
// end of a found range is inset from its stall, so it is never 0.  The
// readings still go with it — a failed find is when they matter most.
static void send_limits_gone(Axis axis) {
    send_limits_found(axis, 0, 0);
}

static void on_home_complete(Axis axis, int32_t min_steps, int32_t max_steps) {
    int idx = (int)axis;

    // MountMotion may have cleared broken limits (min >= max from a stale
    // findLimits run), or the home itself failed and took them with it.
    // Sync EEPROM so the cleared state survives a reboot.
    if (!mount.hasLimits(axis)) {
        _cfg.limits_set[idx] = false;
        _cfg.min_limit[idx]  = 0;
        _cfg.max_limit[idx]  = 0;
        save_full_config();
        save_limits();   // keep dedicated limits block in sync
    }

    // A home that did not find its stop (MountMotion::_abandonLimitFind) says so
    // the only way the PC can hear: the limits are gone.  HOME_COMPLETE still
    // follows, because the 7" display disables its Find Home buttons until it
    // arrives — it will read "homed" there, as it has no way to show a failure.
    if (mount.limitFindFailed()) send_limits_gone(axis);

    // Notify PC — 1-byte payload: axis
    uint8_t ax = (uint8_t)axis;
    send_packet(CMD_HOME_COMPLETE, &ax, 1);
}

// ---------------------------------------------------------------------------
// Limit-found callback
// ---------------------------------------------------------------------------

static void on_limits_found(Axis axis, int32_t min_steps, int32_t max_steps) {
    // A find that ended without knowing where the ends are: MountMotion has
    // cleared the axis's limits.  Forget them here too — storing this as a
    // result would save limits_set with 0/0 — and say so.  Why is in the report.
    // See MountMotion::_abandonLimitFind().
    if (mount.limitFindFailed()) {
        _cfg.limits_set[(int)axis] = false;
        _cfg.min_limit[(int)axis]  = 0;
        _cfg.max_limit[(int)axis]  = 0;
        save_full_config();
        save_limits();
        send_limits_gone(axis);
        return;
    }

    // EEPROM always stores (0, +travel) regardless of inversion.
    // For inverted zoom the motor frame has (min=-travel, max=0); normalise.
    // So the home end comes back from a restart without its margin, and homing
    // puts that back: see MountMotion::_homeRest(), and why not sooner.
    int32_t eeprom_max = (axis == AXIS_ZOOM && _cfg.zoom_invert)
                         ? -min_steps   // travel = abs(min_steps)
                         : max_steps;
    _cfg.limits_set[(int)axis] = true;
    _cfg.min_limit[(int)axis]  = 0;
    _cfg.max_limit[(int)axis]  = eeprom_max;

    // v2 — compute and persist slider_mm_per_step from measured travel
    if (axis == AXIS_SLIDER && eeprom_max > 0) {
        // Nominal: SLIDER_MM_PER_REV / (MICROSTEPS * steps_per_rev)
        // Use the nominal constant from MountMotion.h — exact unless belt is changed.
        float mm_per_step = NOMINAL_SLIDER_MM_PER_STEP;
        _cfg.slider_mm_per_step = mm_per_step;
        mount.setSliderMmPerStep(mm_per_step);
        Serial.printf("[on_limits_found] slider_mm_per_step=%.6f  travel=%ld steps = %.1f mm\n",
                      mm_per_step, (long)eeprom_max, (float)eeprom_max * mm_per_step);
    }

    save_full_config();
    save_limits();   // also write to dedicated limits block — survives future magic changes

    // Notify PC
    send_limits_found(axis, min_steps, max_steps);
}

// ---------------------------------------------------------------------------
// v2 — Send subject list (CMD_SUBJECT_LIST, 232-byte payload)
// ---------------------------------------------------------------------------

static void send_subject_list() {
    uint8_t payload[SUBJECT_LIST_PAYLOAD_LEN];
    for (int i = 0; i < MAX_SUBJECTS; i++) {
        int off = i * SUBJECT_RECORD_LEN;
        const SubjectRecord &r = _subjects[i];
        payload[off + 0] = r.valid ? 1 : 0;
        memcpy(payload + off + 1, r.name, SUBJECT_NAME_LEN);
        write_be_float(payload + off + 17, r.x);
        write_be_float(payload + off + 21, r.y);
        write_be_float(payload + off + 25, r.z);
    }
    send_packet(CMD_SUBJECT_LIST, payload, SUBJECT_LIST_PAYLOAD_LEN);
}

// ---------------------------------------------------------------------------
// v2 — Send look-at status telemetry (CMD_LOOK_AT_STATUS, 14-byte payload)
// ---------------------------------------------------------------------------

static void send_look_at_status() {
    uint8_t payload[14];
    write_be_float(payload + 0,  mount.getSliderMm());
    write_be_float(payload + 4,  mount.getPanDeg());
    write_be_float(payload + 8,  mount.getTiltDeg());
    payload[12] = mount.getLaSubjectId();

    uint8_t flags = 0;
    if (mount.isRefSet())               flags |= FLAG_REF_SET;
    if (mount.getState() == STATE_LOOK_AT_MOVE ||
        mount.getState() == STATE_LOOK_AT_PRE_AIM) flags |= FLAG_LOOK_AT_ACTIVE;
    payload[13] = flags;

    send_packet(CMD_LOOK_AT_STATUS, payload, 14);
}

// ---------------------------------------------------------------------------
// v2 — Ray-ray closest-point solver for subject 3D position
//
// Ray A: starts at (xa, 0, 0) in direction vA (from pan_A_deg / tilt_A_deg)
// Ray B: starts at (xb, 0, 0) in direction vB (from pan_B_deg / tilt_B_deg)
// Returns false if rays are nearly parallel (sin² < 1e-6).
// ---------------------------------------------------------------------------

// Camera position for a slider coordinate, in world millimetres.
//
// The rail is not necessarily level.  x is the distance ALONG it, so the
// world position is that distance resolved into horizontal and vertical
// components — which is the whole of the fix: everything below used to treat
// the slider coordinate as a horizontal displacement with the camera at a
// constant height.
static void slider_world_pos(float x_along, float *wx, float *wy) {
    float t = _cfg.slider_tilt_deg * (float)DEG_TO_RAD;
    *wx = x_along * cosf(t);
    *wy = x_along * sinf(t);
}

static bool solve_subject_3d(float xa, float xb,
                               float pan_A_deg,  float tilt_A_deg,
                               float pan_B_deg,  float tilt_B_deg,
                               float *sx, float *sy, float *sz) {
    float pa = pan_A_deg  * (float)DEG_TO_RAD;
    float ta = tilt_A_deg * (float)DEG_TO_RAD;
    float pb = pan_B_deg  * (float)DEG_TO_RAD;
    float tb = tilt_B_deg * (float)DEG_TO_RAD;

    Serial.printf("[Solve] xa=%.1f xb=%.1f\n", xa, xb);
    Serial.printf("[Solve] pan_A=%.4f° tilt_A=%.4f°\n", pan_A_deg, tilt_A_deg);
    Serial.printf("[Solve] pan_B=%.4f° tilt_B=%.4f°\n", pan_B_deg, tilt_B_deg);

    // Unit ray directions: (sin(pan)*cos(tilt), sin(tilt), cos(pan)*cos(tilt))
    float vAx = sinf(pa) * cosf(ta);
    float vAy = sinf(ta);
    float vAz = cosf(pa) * cosf(ta);
    float vBx = sinf(pb) * cosf(tb);
    float vBy = sinf(tb);
    float vBz = cosf(pb) * cosf(tb);

    Serial.printf("[Solve] vA=(%.4f, %.4f, %.4f)\n", vAx, vAy, vAz);
    Serial.printf("[Solve] vB=(%.4f, %.4f, %.4f)\n", vBx, vBy, vBz);

    // Origins resolved onto the real rail, which may climb.  This was
    // (xa - xb, 0, 0) — both viewpoints at the same height — and on a tilted
    // rail that is simply not where the camera was.
    float oax, oay, obx, oby;
    slider_world_pos(xa, &oax, &oay);
    slider_world_pos(xb, &obx, &oby);
    float wx = oax - obx;
    float wy = oay - oby;

    float a = 1.0f;                            // dot(vA, vA) = 1
    float b = vAx*vBx + vAy*vBy + vAz*vBz;   // dot(vA, vB)
    float c = 1.0f;                            // dot(vB, vB) = 1
    float d = vAx * wx + vAy * wy;             // dot(vA, w) — wz still 0
    float e = vBx * wx + vBy * wy;             // dot(vB, w)

    float denom = a * c - b * b;              // 1 - b²
    Serial.printf("[Solve] b(dot)=%.6f  denom=%.6f\n", b, denom);
    if (fabsf(denom) < 1e-6f) {
        Serial.println("[Solve] FAIL: denom~0 (parallel rays)");
        return false;
    }

    float t = (b * e - c * d) / denom;
    float s = (a * e - b * d) / denom;
    Serial.printf("[Solve] t=%.2f  s=%.2f\n", t, s);

    // Points on each ray closest to the other
    float pAx = oax + t * vAx;  float pAy = oay + t * vAy;  float pAz = t * vAz;
    float pBx = obx + s * vBx;  float pBy = oby + s * vBy;  float pBz = s * vBz;

    Serial.printf("[Solve] pA=(%.1f, %.1f, %.1f)\n", pAx, pAy, pAz);
    Serial.printf("[Solve] pB=(%.1f, %.1f, %.1f)\n", pBx, pBy, pBz);

    // Midpoint = estimated subject position
    *sx = (pAx + pBx) * 0.5f;
    *sy = (pAy + pBy) * 0.5f;
    *sz = (pAz + pBz) * 0.5f;

    Serial.printf("[Solve] midpoint=(%.1f, %.1f, %.1f)\n", *sx, *sy, *sz);
    return true;
}

// Compute pan angle (deg) from camera position cx (mm) to subject, for a head that has
// been turned to it by so many half turns (subject_pan())
static float look_at_pan_deg(float cx, float sx, float sz, int32_t half_turns) {
    float wx, wy;
    slider_world_pos(cx, &wx, &wy);
    return subject_pan(sx - wx, sz, half_turns);
}
// Compute tilt angle (deg) from camera position cx (mm) to subject.
// The camera's HEIGHT matters and was previously taken as zero: on a tilted
// rail it climbs as the slider runs, so a subject held in frame at one end
// drifts vertically by the whole rise unless this is subtracted.
static float look_at_tilt_deg(float cx, float sx, float sy, float sz) {
    float wx, wy;
    slider_world_pos(cx, &wx, &wy);
    float dx = sx - wx;
    return atan2f(sy - wy, sqrtf(dx * dx + sz * sz)) * (float)RAD_TO_DEG;
}

// ---------------------------------------------------------------------------
// v2 — Teaching a subject
// ---------------------------------------------------------------------------
//
// CMD_ADD_SUBJECT_START takes the first aim where the slider stands and sends the
// slider to the far end.  There CMD_ADD_SUBJECT_SET_B takes the second, and the two
// make the subject: it is stored, chosen, and can be used.  Then the slider goes to a
// third place with the camera on the subject, and the same command takes the aim
// there.  shared/subject_aim.h tells what the third is for.
//
// Without a third the subject stays what the two made it: CMD_ADD_SUBJECT_ABORT gives
// it up, and so does whatever shows that the operator has gone on to something else.
// Both end in CALIB_SOLVED, like a third aim that was taken, so that every client that
// was asking for one stops asking.

// A second aim nearer to the first than this is of no use: a tenth of a degree there
// moves a subject two metres away by 15 cm.
#define CALIB_MIN_APART_MM   50.0f

static CalibAim aim_here() {
    CalibAim a;
    a.mm     = mount.getSliderMm();
    a.slider = mount.getPosition(AXIS_SLIDER);
    a.pan    = _cfg.pan_invert  ? -mount.getPosition(AXIS_PAN)  : mount.getPosition(AXIS_PAN);
    a.tilt   = _cfg.tilt_invert ? -mount.getPosition(AXIS_TILT) : mount.getPosition(AXIS_TILT);
    return a;
}

// What it reads against the session reference, degrees.
static float aim_pan_deg(const CalibAim &a) {
    return (float)a.pan * mount.getPanDegPerStep() + mount.getPanRefDeg();
}
static float aim_tilt_deg(const CalibAim &a) {
    return (float)a.tilt * mount.getTiltDegPerStep() + mount.getTiltRefDeg();
}

// What this aim missed a point by, observed minus worked out: what has to be put back
// for the camera to point there as it was set.  (Which way round the head was makes no
// difference here.)
static void aim_misses(const CalibAim &a, float sx, float sy, float sz,
                       float *pan, float *tilt) {
    *pan  = remainderf(aim_pan_deg(a) - look_at_pan_deg(a.mm, sx, sz, 0), 360.0f);
    *tilt = aim_tilt_deg(a) - look_at_tilt_deg(a.mm, sx, sy, sz);
}

static void send_calib_prompt(CalibPrompt sub_state) {
    const bool third = _calib_state == CalibState::MOVING_TO_THIRD ||
                       _calib_state == CalibState::WAIT_THIRD;
    uint8_t p[CALIB_PROMPT_PAYLOAD_LEN];
    encode_calib_prompt(p, sub_state, third ? CALIB_AIM_THIRD : CALIB_AIM_SECOND,
                        third ? _calib_third_place : CALIB_IN_THE_MIDDLE);
    send_packet(CMD_CALIB_PROMPT, p, CALIB_PROMPT_PAYLOAD_LEN);
}

// SOLVED, with how far the sightings missed and all that was worked out from them.
static void send_calib_solved() {
    _calib_state = CalibState::IDLE;
    uint8_t p[SUBJECT_SOLVED_PAYLOAD_LEN];
    encode_subject_solved(p, _calib_solved);
    send_packet(CMD_CALIB_PROMPT, p, SUBJECT_SOLVED_PAYLOAD_LEN);
}

// The third aim is not going to be taken, and the two will do.  False if none was
// being waited for.
static bool leave_third_aim() {
    if (_calib_state != CalibState::MOVING_TO_THIRD &&
        _calib_state != CalibState::WAIT_THIRD) return false;
    Serial.println("[Calib] no third aim — the subject stays as the two made it");
    send_calib_solved();
    return true;
}

// Nothing comes of the teaching that is under way.
static void drop_teaching() {
    if (_calib_state == CalibState::IDLE) return;
    send_calib_prompt(CALIB_ERROR);
    _calib_state = CalibState::IDLE;
}

// The slider is going to be homed: millimetres from before do not go with any after.
static void end_teaching() {
    if (!leave_third_aim()) drop_teaching();
}

// A subject is deleted, and nothing is left of it.
static void forget_subject(uint8_t id) {
    const bool third = _calib_state == CalibState::MOVING_TO_THIRD ||
                       _calib_state == CalibState::WAIT_THIRD;
    if (third && id == _calib_subject_id) drop_teaching();
    memset(&_subjects[id], 0, sizeof(SubjectRecord));
    _subjects[id].valid = false;
    _subject_fix[id] = SubjectAimFix();
    _slot_occupied &= ~(1u << id);
    if (mount.getLaSubjectId() == id) {
        mount.clearLaSubject();
        send_look_at_status();
    }
    send_subject_list();
    send_status();
}

// The subject as it is stored now, to every client.  And it is chosen, so that all
// UIs (web app, hub display, PC app) immediately show a green border without the
// operator having to press the button again.
static void show_subject() {
    const SubjectRecord &r = _subjects[_calib_subject_id];
    send_subject_list();
    send_status();
    mount.setLookAtSubject(r.x, r.y, r.z, _calib_subject_id,
                           _subject_fix[_calib_subject_id]);
    send_look_at_status();
}

// From the aims at A and at B: where the subject is.  It is stored; false if they do
// not make one.
static bool teach_from_two() {
    const CalibAim &A = _calib_aim[0], &B = _calib_aim[1];
    if (fabsf(B.mm - A.mm) < CALIB_MIN_APART_MM) {
        Serial.printf("[Calib] SOLVE FAILED — both aims from within %.0f mm\n",
                      CALIB_MIN_APART_MM);
        return false;
    }

    // ── Solve for 3D subject position ────────────────────────────
    float dps_p = mount.getPanDegPerStep();
    float dps_t = mount.getTiltDegPerStep();
    Serial.printf("[Calib] using  dps_pan=%.8f  dps_tilt=%.8f  ref_pan=%.4f  ref_tilt=%.4f\n",
                  dps_p, dps_t, mount.getPanRefDeg(), mount.getTiltRefDeg());

    float pan_A_deg  = aim_pan_deg(A);
    float tilt_A_deg = aim_tilt_deg(A);
    float pan_B_deg  = aim_pan_deg(B);
    float tilt_B_deg = aim_tilt_deg(B);

    // Warn if tilt observations are both near zero — this almost always
    // means the Manual Ref was set while the camera was already aimed at
    // the subject (tilted upward), making that direction read as 0°.
    if (fabsf(tilt_A_deg) < 3.0f && fabsf(tilt_B_deg) < 3.0f) {
        Serial.printf("[Calib] WARNING — tilt_A=%.2f° tilt_B=%.2f° are both near zero.\n",
                      tilt_A_deg, tilt_B_deg);
        Serial.println("[Calib]   Subject height (Y) will be computed as ~0.");
        Serial.println("[Calib]   If your subject is above/below the slider, the");
        Serial.println("[Calib]   Manual Ref was probably set while the camera was");
        Serial.println("[Calib]   already aimed at the subject. Set the ref with the");
        Serial.println("[Calib]   camera truly HORIZONTAL and PERPENDICULAR to the rail.");
    }

    // ── Which side of the rail the camera looked to ──────────────
    //
    // In front of it, where it looks at Ref 0/0, or behind it, turned round.
    // Both aims are at one subject, so both look to the same side, except that
    // one along the rail can come out a little past its line.
    //
    // An aim more than 85° from Ref 0/0 used to be taken for a sign that no
    // reference had been set, and both aims were turned to look to the front.
    // Turned like that, the sightlines of a subject behind the rail part, and
    // meet behind the camera, and none was ever stored: "if the subject is on
    // the other side of the slider look at doesn't seem to work" (2026-12-29).
    // Without a reference no aim is taken at all (CMD_ADD_SUBJECT_START).
    const float in_A = cosf(pan_A_deg * (float)DEG_TO_RAD);
    const float in_B = cosf(pan_B_deg * (float)DEG_TO_RAD);
    const float side = in_A + in_B < 0.0f ? -1.0f : 1.0f;
    if (side * in_A < -0.2f || side * in_B < -0.2f) {
        Serial.printf("[Calib] SOLVE FAILED — pan %.1f° and %.1f° look to different "
                      "sides of the rail\n", pan_A_deg, pan_B_deg);
        return false;
    }

    float sx, sy, sz;
    bool ok = solve_subject_3d(A.mm, B.mm,
                                pan_A_deg, tilt_A_deg,
                                pan_B_deg, tilt_B_deg,
                                &sx, &sy, &sz);

    if (!ok) {
        Serial.println("[Calib] SOLVE FAILED — parallel rays (denom~0)");
        return false;
    }
    // How far from the rail, on the side the camera looked to.
    const float away = side * sz;
    if (away < -200.0f) {
        Serial.printf("[Calib] SOLVE FAILED — sz=%.1fmm: the sightlines part, and meet "
                      "far behind the camera\n", sz);
        return false;
    }

    // Between 200 mm behind the camera and 10 mm in front of it: the subject
    // is very close to the slider rail (nearly beside it).  The geometry is
    // near-degenerate but usable — clamp to a small depth so the look-at maths
    // can compute valid angles.  Skip dps refinement in this case
    // because the clamped sz makes the computed true angles unreliable.
    bool sz_clamped = false;
    if (away < 10.0f) {
        Serial.printf("[Calib] NOTE — sz=%.1fmm (subject very close to rail) — clamped to 10mm\n", sz);
        Serial.println("[Calib]       Tracking angles will be extreme near this end of slider.");
        sz = side * 10.0f;
        sz_clamped = true;
    }

    // The head goes back to the subject the way it was turned to it last.
    const int32_t half_turns = subject_half_turns(pan_B_deg, sz);

    Serial.printf("[Calib] SOLVED  subject=(%d) '%s'  x=%.1f  y=%.1f  z=%.1f mm\n",
                  (int)_calib_subject_id, _calib_name, sx, sy, sz);

    // Warn if sy is suspiciously small — means tilt wasn't aimed at the
    // subject during calibration, so tilt tracking will be flat/wrong.
    if (fabsf(sy) < 50.0f) {
        Serial.printf("[Calib] WARNING — sy=%.1fmm is nearly zero.\n", sy);
        Serial.println("[Calib]   Tilt will not track correctly.");
        Serial.println("[Calib]   Re-calibrate: aim tilt UP/DOWN at the subject");
        Serial.println("[Calib]   from BOTH slider positions.");
    }

    // ── Check deg/step against the geometry — REPORT, never apply ──
    //
    // The solved position implies what the pan angle should have been at
    // A and B, and dividing that by the step count gives a deg/step this
    // one subject is consistent with.  That number used to be WRITTEN
    // BACK, to _cfg and to MountMotion.
    //
    // It cannot be.  deg/step is the global scale from motor steps to
    // world angles — every subject is tracked through it.  Subjects are
    // stored as solved 3D POINTS, not as the observations they came from,
    // so moving the scale re-reads every existing point against different
    // arithmetic and nothing can re-derive them.  Calibrate a second
    // subject and the first one stops aiming where it was set.  Reported
    // on the rig on 2026-08-25: "the 1st subject set a & b is pretty much
    // lost".
    //
    // It was not even self-consistent for the subject being calibrated.
    // The solve above runs on the OLD scale and the write happened after,
    // so that subject was stored in one frame and tracked in another —
    // small enough to look fine, which is why only the second calibration
    // showed the fault.
    //
    // The operator's argument is the right one: the A and B observations
    // are facts about where the camera was pointed, and the reference is
    // what ties them to the world.  A later subject is not evidence that
    // an earlier one was measured wrongly.
    //
    // The nominal scale needs no refining anyway.  It is derived from the
    // tooth counts in MountMotion.h — 270/36 exactly, 0.9 deg per full
    // step, 256 microsteps — and a toothed belt does not slip.  If those
    // constants are ever wrong the fix is to correct them, not to have
    // each calibration quietly bend the frame towards its own subject.
    //
    // So the number is still computed and printed, because a large
    // disagreement would mean the drive geometry is genuinely wrong and
    // that is worth knowing.  It is not applied.
    // Skip if sz was clamped — the clamped z would produce unreliable angles.
    float pan_A_true  = look_at_pan_deg(A.mm, sx, sz, half_turns);
    float pan_B_true  = look_at_pan_deg(B.mm, sx, sz, half_turns);
    float tilt_A_true = look_at_tilt_deg(A.mm, sx, sy, sz);
    float tilt_B_true = look_at_tilt_deg(B.mm, sx, sy, sz);

    int32_t pan_step_diff  = B.pan  - A.pan;
    int32_t tilt_step_diff = B.tilt - A.tilt;

    // How far off nominal is worth mentioning.  Below this it is
    // measurement noise on one subject; above it, suspect the tooth
    // counts in MountMotion.h rather than this calibration.
    const float DPS_REPORT_TOL = 0.05f;   // 5%

    // Minimum angle-variation guard: if the true angle difference across
    // the slider travel is less than 3°, the dps estimate is unreliable
    // (tiny step count magnified by floating-point noise).  Specifically,
    // a near-horizontal subject gives <0.1° tilt variation — accepting
    // that dps would corrupt all subsequent tilt tracking.  Skip refinement
    // and keep the current (nominal or previously-refined) value.
    Serial.printf("[Calib] angle variation: pan=%.3f°  tilt=%.3f°"
                  "  step_diff: pan=%ld  tilt=%ld\n",
                  fabsf(pan_B_true - pan_A_true), fabsf(tilt_B_true - tilt_A_true),
                  (long)pan_step_diff, (long)tilt_step_diff);

    if (!sz_clamped && abs(pan_step_diff) > 100 &&
            fabsf(pan_B_true - pan_A_true) >= 3.0f) {
        float implied = (pan_B_true - pan_A_true) / (float)pan_step_diff;
        float err = fabsf(implied - NOMINAL_PAN_DEG_PER_STEP)
                    / NOMINAL_PAN_DEG_PER_STEP;
        if (err > DPS_REPORT_TOL) {
            Serial.printf("[Calib] NOTE pan deg/step implied by this subject is "
                          "%.8f, %.1f%% from nominal %.8f — NOT applied. If that "
                          "persists across subjects, check PAN_DRIVEN_TEETH / "
                          "PAN_DRIVER_TEETH.\n",
                          implied, err * 100.0f, NOMINAL_PAN_DEG_PER_STEP);
        }
    }
    if (!sz_clamped && abs(tilt_step_diff) > 100 &&
            fabsf(tilt_B_true - tilt_A_true) >= 3.0f) {
        float implied = (tilt_B_true - tilt_A_true) / (float)tilt_step_diff;
        float err = fabsf(implied - NOMINAL_TILT_DEG_PER_STEP)
                    / NOMINAL_TILT_DEG_PER_STEP;
        if (err > DPS_REPORT_TOL) {
            Serial.printf("[Calib] NOTE tilt deg/step implied by this subject is "
                          "%.8f, %.1f%% from nominal %.8f — NOT applied. If that "
                          "persists across subjects, check TILT_DRIVEN_TEETH / "
                          "TILT_DRIVER_TEETH.\n",
                          implied, err * 100.0f, NOMINAL_TILT_DEG_PER_STEP);
        }
    }

    // ── The reference is NOT recalibrated here ─────────────────────
    //
    // This used to derive a new pan/tilt reference from the SET_B
    // position and call mount.setLookAtRef() with it, on the grounds
    // that the solved geometry knows better than a manual 0/0.
    //
    // It is the same fault as the deg/step refinement above, and a
    // bigger one. The reference is GLOBAL — every stored subject is
    // aimed at through it — and subjects are kept as solved points, not
    // as the observations behind them. Moving it re-aims all of them and
    // nothing can re-derive them. The block's own comment said as much:
    // "All subjects share this one global reference". That was offered
    // as the benefit; it is the defect.
    //
    // It is also circular. The solve that produces pan_B_true ran on the
    // CURRENT reference, so deriving a new reference from it feeds the
    // solve's own error back in as fact, then applies it to every
    // subject calibrated before it.
    //
    // The operator's account of this is the correct one: the reference
    // is set once, deliberately, with the camera level and square to the
    // rail, and the A and B observations are facts measured against it.
    // A later subject is not evidence that an earlier one was wrong.
    //
    // The third aim does show how far off the reference is, for this
    // subject, and there it stays: teach_from_three() keeps it in what is
    // put back into this subject's aim.
    //
    // ── Store subject in RAM (volatile — not persisted to EEPROM) ──
    SubjectRecord &rec = _subjects[_calib_subject_id];
    rec.valid = true;
    rec.x = sx;  rec.y = sy;  rec.z = sz;
    memcpy(rec.name, _calib_name, SUBJECT_NAME_LEN);
    _slot_occupied |= (1u << _calib_subject_id);

    Serial.printf("[Calib] Subject %d stored  (%.1f, %.1f, %.1f)mm"
                  "  against ref (unchanged): pan=%.4f°  tilt=%.4f°\n",
                  (int)_calib_subject_id, sx, sy, sz,
                  mount.getPanRefDeg(), mount.getTiltRefDeg());

    // ── How far the sightings missed it, put back into the aim ────
    //
    // The solved point is the midpoint of the two sightlines' closest
    // approach, and two sightlines aimed by hand almost never cross —
    // so it lies on neither.  Aimed at from where Set B was just
    // pressed, it pointed the camera somewhere else, and starting a
    // look-at move from there swung it off the shot the operator had
    // just set (2026-11-18: "they are absolute values that I created").
    //
    // The miss is measured in the frame tracking uses — steps against
    // the session reference — because it is tracking that has to land on
    // A and B.
    float miss_pan_A, miss_tilt_A, miss_pan_B, miss_tilt_B;
    aim_misses(A, sx, sy, sz, &miss_pan_A, &miss_tilt_A);
    aim_misses(B, sx, sy, sz, &miss_pan_B, &miss_tilt_B);
    float worst_miss = fmaxf(fmaxf(fabsf(miss_pan_A), fabsf(miss_tilt_A)),
                             fmaxf(fabsf(miss_pan_B), fabsf(miss_tilt_B)));

    uint8_t miss_flags;
    SubjectAimFix fix;            // none, unless it is put back below
    fix.half_turns = half_turns;
    if (sz_clamped) {
        // Beside the rail the solved angles swing wildly with position;
        // a miss measured there says nothing about anywhere else.
        miss_flags = SUBJECT_MISS_BESIDE_RAIL;
    } else if (worst_miss > SUBJECT_AIM_FIX_MAX_DEG) {
        miss_flags = SUBJECT_MISS_TOO_BIG;
    } else {
        miss_flags = SUBJECT_MISS_APPLIED;
        fix.add(A.mm, miss_pan_A, miss_tilt_A);
        fix.add(B.mm, miss_pan_B, miss_tilt_B);
    }
    _subject_fix[_calib_subject_id] = fix;
    Serial.printf("[Calib] sightings missed the solved point by pan %+.2f° tilt %+.2f° "
                  "at A, pan %+.2f° tilt %+.2f° at B — %s\n",
                  miss_pan_A, miss_tilt_A, miss_pan_B, miss_tilt_B,
                  (miss_flags & SUBJECT_MISS_APPLIED) ? "put back: A and B aim as set"
                  : (miss_flags & SUBJECT_MISS_TOO_BIG) ? "TOO BIG to be aiming error, NOT put back"
                  : "subject beside the rail, NOT put back");

    SubjectSolved &told = _calib_solved;
    told = SubjectSolved();
    told.slot       = _calib_subject_id;
    told.flags      = miss_flags;
    told.miss[0][0] = miss_pan_A;      told.miss[0][1] = miss_tilt_A;
    told.miss[1][0] = miss_pan_B;      told.miss[1][1] = miss_tilt_B;
    told.mm[0]      = A.mm;            told.mm[1]      = B.mm;
    told.seen[0][0] = aim_pan_deg(A);  told.seen[0][1] = aim_tilt_deg(A);
    told.seen[1][0] = aim_pan_deg(B);  told.seen[1][1] = aim_tilt_deg(B);
    return true;
}

// The slider goes to where the third aim is worth most.  That is half-way between
// the other two, as a rule: it is there that they cannot tell how far off they are.
// But if they leave out more than a quarter of the rail at one end, because the first
// was taken well in from it, the camera is further off there, and there it goes.
static void go_to_third_place() {
    const int32_t a = _calib_aim[0].slider, b = _calib_aim[1].slider;
    const int32_t lo = a < b ? a : b, hi = a < b ? b : a;
    const int32_t mn = mount.getMinLimit(AXIS_SLIDER), mx = mount.getMaxLimit(AXIS_SLIDER);
    const int32_t below = lo - mn, above = mx - hi;        // what they leave out
    int32_t dest_phys = lo + (hi - lo) / 2;
    _calib_third_place = CALIB_IN_THE_MIDDLE;
    if ((below > above ? below : above) > (mx - mn) / 4) {
        dest_phys = below > above ? mn + 10 : mx - 10;
        _calib_third_place = CALIB_AT_AN_END;
    }
    const int32_t cur_log  = _cfg.slider_invert ? -b : b;
    const int32_t dest_log = _cfg.slider_invert ? -dest_phys : dest_phys;

    // As a look-at move, so that the subject stays in the picture and there is little
    // left to correct.  It is neither arrow's: its end lights none of them.  If the
    // two aims' misses were not put back, a look-at move would open with a swing off
    // the shot just set, and the slider goes alone.
    _la_last_direction = -1;
    const bool follow = (_calib_solved.flags & SUBJECT_MISS_APPLIED) &&
                        mount.startLookAtMove(cur_log, dest_log, _active_sl_preset,
                                              LOOK_AT_MAX_DEG_S);
    if (!follow) mount.moveSliderTo(dest_log, _active_sl_preset);

    _calib_state = CalibState::MOVING_TO_THIRD;
    send_calib_prompt(CALIB_MOVING_TO_B);
    Serial.printf("[Calib] on to the third place: slider %ld -> %ld, %s\n",
                  (long)b, (long)dest_phys,
                  _calib_third_place == CALIB_AT_AN_END ? "the end left out" : "the middle");
}

// The third aim is in: the subject again, and with it how far off square to the rail
// and off level the reference is.  Both count for this subject only.  They go into
// what is put back into its aim, along with what each sighting still misses, so the
// camera points in all three places as it was set there.
static void teach_from_three() {
    const CalibAim &C = _calib_aim[2];
    SubjectSolved  &told = _calib_solved;
    Serial.printf("[Calib] third aim  x=%.1fmm  pan_steps=%ld  tilt_steps=%ld\n",
                  C.mm, (long)C.pan, (long)C.tilt);

    // Taken where one of the others was, it is that one taken again.  It would tell
    // nothing new, and what is put back would change from one's miss to the other's
    // on the spot, with a jerk.
    const float near_mm = fabsf(_calib_aim[1].mm - _calib_aim[0].mm) / 20.0f;
    for (int j = 0; j < 2; j++) {
        if (fabsf(C.mm - _calib_aim[j].mm) >= near_mm) continue;
        Serial.printf("[Calib] it is %s taken again\n", j ? "B" : "A");
        _calib_aim[j] = C;
        if (!teach_from_two()) told.flags |= SUBJECT_MISS_THIRD_UNFIT;
        send_calib_solved();
        show_subject();
        return;
    }

    SubjectRecord &rec = _subjects[_calib_subject_id];
    SubjectSight s[3];
    for (int j = 0; j < 3; j++) {
        const CalibAim &a = _calib_aim[j];
        slider_world_pos(a.mm, &s[j].wx, &s[j].wy);
        s[j].pan  = told.seen[j][0] = aim_pan_deg(a);
        s[j].tilt = told.seen[j][1] = aim_tilt_deg(a);
    }

    // How far the camera would have been off there with the two alone.
    float put_back_pan, put_back_tilt;
    aim_misses(C, rec.x, rec.y, rec.z, &told.two[0], &told.two[1]);
    subject_fix_at(_subject_fix[_calib_subject_id], C.mm, &put_back_pan, &put_back_tilt);
    told.two[0] -= put_back_pan;
    told.two[1] -= put_back_tilt;
    told.mm[2]   = C.mm;

    const SubjectFit f = fit_subject(s, rec.x, rec.y, rec.z);
    Serial.printf("[Calib] three aims: x=%.1f  y=%.1f  z=%.1f mm  off square %+.2f°  "
                  "off level %+.2f°  missed by %.2f° at most, cost %.1f\n",
                  f.x, f.y, f.z, f.square, f.level, f.worst, f.cost);

    if (!subject_fits(f)) {
        Serial.println("[Calib] the third does not go with the other two: left out");
        told.flags |= SUBJECT_MISS_THIRD_UNFIT;
    } else {
        rec.x = f.x;  rec.y = f.y;  rec.z = f.z;
        SubjectAimFix fix;
        fix.half_turns = subject_half_turns(aim_pan_deg(C), f.z);
        for (int j = 0; j < 3; j++) {
            float pan, tilt;
            aim_misses(_calib_aim[j], f.x, f.y, f.z, &pan, &tilt);
            fix.add(_calib_aim[j].mm, pan, tilt);
            told.miss[j][0] = f.left_pan[j];
            told.miss[j][1] = f.left_tilt[j];
        }
        _subject_fix[_calib_subject_id] = fix;
        told.square = f.square;
        told.level  = f.level;
        told.flags  = SUBJECT_MISS_APPLIED | SUBJECT_MISS_THREE_AIMS;
    }
    send_calib_solved();
    show_subject();
}

// The slider has come to where the next aim is to be taken, called from loop().
//
// Wherever it stands, that is.  It had to be within 50 steps of where it was sent,
// and the teaching hung there, "moving", if a stick or an E-stop had stopped it on
// the way.
static void update_calib() {
    const bool to_b = _calib_state == CalibState::MOVING_TO_B;
    if (!to_b && _calib_state != CalibState::MOVING_TO_THIRD) return;

    const MountState st = mount.getState();
    if ((mount.movingMask() & (1u << AXIS_SLIDER)) || st == STATE_LOOK_AT_MOVE ||
        st == STATE_LOOK_AT_PRE_AIM || st == STATE_FINDING_LIMITS) return;

    _calib_state = to_b ? CalibState::WAIT_B : CalibState::WAIT_THIRD;
    send_calib_prompt(CALIB_WAIT_SET_B);
    Serial.println("[Calib] Slider arrived — operator: re-aim at subject, then press SET_B");
}

// ---------------------------------------------------------------------------
// The rail end a look-at arrow heads for
// ---------------------------------------------------------------------------
// direction 0 = ◀ (left / min), 1 = ▶ (right / max), as every client sends it.
// Limits are stored in physical steps; startLookAtMove() expects logical.
//
// When slider_invert is set the physical rail is flipped: physical min (0/home)
// is at the RIGHT end and physical max at the LEFT — so with inversion the
// physical limit an arrow means swaps.  One copy, shared by
// CMD_START_LOOK_AT_MOVE and CMD_START_SLIDE, so the two can never disagree
// about which way is left.
static void arrow_dest(uint8_t direction, int32_t *cur_phys, int32_t *phys_dest,
                       int32_t *cur_log, int32_t *dest_log) {
    *cur_phys = mount.getPosition(AXIS_SLIDER);
    bool go_to_phys_max = (_cfg.slider_invert) ? (direction == 0) : (direction == 1);
    *phys_dest = go_to_phys_max ? mount.getMaxLimit(AXIS_SLIDER)
                                : mount.getMinLimit(AXIS_SLIDER);
    *cur_log   = _cfg.slider_invert ? -*cur_phys  : *cur_phys;
    *dest_log  = _cfg.slider_invert ? -*phys_dest : *phys_dest;
}

// ---------------------------------------------------------------------------
// Command dispatch
// ---------------------------------------------------------------------------

static void dispatch(const ParsedPacket &pkt) {
    const uint8_t *p   = pkt.payload;
    uint8_t        len = pkt.payload_len;

    // Send ACK first
    uint8_t ack_buf[PKT_BUF_SIZE];
    uint16_t ack_len = build_ack(ack_buf, THIS_MOUNT_ID, ++_tx_seq, pkt.seq);
    ESP_SERIAL.write(ack_buf, ack_len);

    switch (pkt.cmd) {

        case CMD_JOG: {
            if (len < 8) break;
            int16_t pan    = be16s(p + 0);
            int16_t tilt   = be16s(p + 2);
            int16_t slider = be16s(p + 4);
            int16_t zoom   = be16s(p + 6);
            uint8_t pt_preset = (len >= 9)  ? p[8] : _active_pt_preset;
            uint8_t sz_preset = (len >= 10) ? p[9] : _active_sl_preset;
            // Optional axis mask (byte 10): bit0=pan, bit1=tilt, bit2=slider, bit3=zoom.
            // 0x0F (default) = all axes.  0x03 = pan+tilt only (CV-tracking mode).
            uint8_t axis_mask = (len >= 11) ? p[10] : 0x0F;
            // Before the jog: during a look-at move it drops the subject itself,
            // and the status below must know whether there was one to drop.
            uint8_t subj_before = mount.getLaSubjectId();

            if (axis_mask == 0x03) {
                // CV-tracking mode: only drive pan/tilt; slider may be running moveSliderTo()
                // Every CV jog means CV has the head — a zero one too, which is
                // the person standing inside the hold box.  A subject still held
                // went on aiming at its 3D point until the person first moved;
                // choosing a person now hands pan/tilt over at once, and a slide
                // under way carries on (the operator, 2026-10-15).
                if (_cfg.look_at_mode && mount.getLaSubjectId() != 0xFF)
                    mount.clearLaSubject();
                mount.jogPanTilt(pan, tilt, pt_preset);
            } else if (axis_mask == 0x0C) {
                // CV-tracking mode: only drive slider/zoom; pan/tilt under CV control
                if (_cfg.lanc_zoom) {
                    int16_t eff_zoom = _cfg.zoom_invert ? (int16_t)-zoom : zoom;
                    int8_t  new_spd  = lanc_map_speed(eff_zoom);
                    if (new_spd != _lanc_speed) {
                        _lanc_speed = new_spd;
                        lanc_send_zoom(new_spd);
                    }
                    if (new_spd != 0) _lanc_jog_last_ms = millis();
                    mount.jogSliderZoom(slider, 0, sz_preset);
                } else {
                    mount.jogSliderZoom(slider, zoom, sz_preset);
                }
            } else if (_cfg.lanc_zoom) {
                // LANC zoom: map zoom velocity to LANC speed; pass zoom=0 to stepper
                int16_t eff_zoom = _cfg.zoom_invert ? (int16_t)-zoom : zoom;
                int8_t  new_spd  = lanc_map_speed(eff_zoom);
                if (new_spd != _lanc_speed) {
                    _lanc_speed = new_spd;
                    lanc_send_zoom(new_spd);
                }
                if (new_spd != 0) _lanc_jog_last_ms = millis();
                mount.jog(pan, tilt, slider, 0, pt_preset, sz_preset);
            } else {
                mount.jog(pan, tilt, slider, zoom, pt_preset, sz_preset);
            }

            // If the operator manually moves any physical axis while in look-at
            // mode (but not during an active tracking move), deselect the active
            // subject so all UIs show "not tracking" (red border).
            // Only PAN or TILT drops the subject.  Moving the slider is not
            // aiming somewhere else — it is the operator repositioning the
            // camera along the rail while the triangulation keeps the subject
            // framed, which is the point of look-at mode.  The slider used to
            // be in this list, so a manual slide both deselected the subject
            // and left pan/tilt where they were.
            // Applies DURING a look-at move too.  It used to be excluded there,
            // so a joystick did nothing while the slider was travelling; now
            // taking pan/tilt drops the subject and the rail carries on to the
            // end on its own.  jogPanTilt() does the clearing, but the status
            // has to go out from here or every client keeps its green border on
            // a subject the camera is no longer pointing at.
            // Only when this jog let a subject go — by moving pan/tilt, or by
            // being CV's (above).  It went out on every pan/tilt jog: under CV
            // tracking in look-at mode that is 20 a second, each forced out to
            // every web page — the stream loop() says was removed.
            if (_cfg.look_at_mode && (pan != 0 || tilt != 0)) {
                mount.clearLaSubject();
            }
            if (subj_before != 0xFF && mount.getLaSubjectId() == 0xFF)
                send_look_at_status();
            break;
        }

        case CMD_GOTO: {
            if (len < 17) break;
            int32_t pan    = be32s(p + 0);
            int32_t tilt   = be32s(p + 4);
            int32_t slider = be32s(p + 8);
            int32_t zoom   = _cfg.lanc_zoom ? 0 : be32s(p + 12);
            uint8_t preset = p[16];
            mount.moveTo(pan, tilt, slider, zoom, preset);
            break;
        }

        case CMD_MOVE_REL: {
            if (len < 17) break;
            int32_t d_pan    = be32s(p + 0);
            int32_t d_tilt   = be32s(p + 4);
            int32_t d_slider = be32s(p + 8);
            int32_t d_zoom   = _cfg.lanc_zoom ? 0 : be32s(p + 12);
            uint8_t preset   = p[16];

            // A slider-only nudge in look-at mode IS a look-at move — it just
            // has a relative destination instead of a rail end.
            //
            // Jogging the slider already kept pan and tilt on the subject:
            // MountMotion::update() tracks whenever the state is STATE_JOGGING
            // and neither pan nor tilt is being driven.  A MOVE_REL went through
            // moveTo() into STATE_MOVING_TO_POS instead, which takes every axis
            // to the target it is handed — and for a slider-only move that
            // target is where pan and tilt already were.
            // So the camera slid down the rail with the subject walking out of
            // frame, while the same distance on the joystick tracked perfectly.
            //
            // Routed through the same entry point every other look-at move uses
            // rather than a second implementation of the tracking gate. If it
            // cannot start — no reference, no slider limits — it says so and
            // the plain relative move below still happens.
            bool tracked = false;
            if (d_pan == 0 && d_tilt == 0 && d_slider != 0 &&
                _cfg.look_at_mode && mount.getLaSubjectId() != 0xFF &&
                mount.isRefSet() && mount.hasLimits(AXIS_SLIDER)) {
                // From where the slider would come to rest, like moveRel():
                // measured from where a moving one is caught, a short nudge at
                // speed went past its end and came back.
                int32_t cur_log = mount.getRestPosition(AXIS_SLIDER, preset);
                if (mount.getState() == STATE_LOOK_AT_MOVE) {
                    // Already tracking: move the destination instead of
                    // starting again. Retargeting keeps the rail moving and
                    // pan/tilt tracking through it, so taps add up.
                    mount.moveSliderTo(cur_log + d_slider, preset);
                    tracked = true;
                } else {
                    // startLookAtMove() clamps the destination to the rail, so a
                    // deliberate overshoot — the Move panel's run-to-the-end —
                    // ends at the limit with the subject tracked the whole way.
                    tracked = mount.startLookAtMove(cur_log, cur_log + d_slider,
                                                    preset, LOOK_AT_MAX_DEG_S);
                    if (!tracked)
                        Serial.println("[LookAt] slider nudge not tracked — "
                                       "no ref or no slider limits");
                }
            }

            if (!tracked)
                mount.moveRel(d_pan, d_tilt, d_slider, d_zoom, preset);

            // Same rule as CMD_JOG above: moving a physical axis by hand while
            // in look-at mode means we are no longer aimed at the subject, so
            // deselect it and let every UI go red.  The nudge arrows on the PC
            // app and the web app send MOVE_REL, not JOG, so without this the
            // border stayed green after the camera had been moved away — the
            // operator had no way to see that pressing the slot would re-aim.
            // Slider deliberately absent — see the CMD_JOG note above.
            // As with CMD_JOG: this now applies during a look-at move as well,
            // so the nudge arrows deselect mid-move exactly as the joystick does.
            if (_cfg.look_at_mode && (d_pan != 0 || d_tilt != 0)) {
                mount.clearLaSubject();
                send_look_at_status();
            }
            break;
        }

        case CMD_SET_SPEED_PRESET: {
            if (len < 10) break;
            uint8_t grp    = p[0];
            uint8_t preset = p[1];
            SpeedPreset sp;
            sp.max_speed    = be32(p + 2);
            sp.acceleration = be32(p + 6);
            mount.setSpeedPreset((AxisGroup)grp, preset, sp);
            if (grp == GROUP_PAN_TILT && preset >= 1 && preset <= 4)
                _cfg.pt_presets[preset] = sp;
            else if (grp == GROUP_SLIDER_ZOOM && preset >= 1 && preset <= 4)
                _cfg.sl_presets[preset] = sp;
            else if (grp == GROUP_ZOOM)
                _cfg.zm_preset = sp;
            save_full_config();
            break;
        }

        case CMD_SET_LIMITS: {
            if (len < 9) break;
            Axis    axis      = (Axis)p[0];
            int32_t min_steps = be32s(p + 1);
            int32_t max_steps = be32s(p + 5);
            mount.setLimits(axis, min_steps, max_steps);
            _cfg.limits_set[(int)axis] = true;
            _cfg.min_limit[(int)axis]  = min_steps;
            _cfg.max_limit[(int)axis]  = max_steps;
            save_full_config();
            break;
        }

        case CMD_FIND_LIMITS: {
            if (len < 1) break;
            Axis axis = (Axis)p[0];
            if (axis == AXIS_SLIDER && !_cfg.has_slider) break;  // no slider hardware
            if (axis == AXIS_ZOOM   &&  _cfg.lanc_zoom)  break;  // LANC zoom has no position motor
            take_find_settings(axis, p, len);
            if (axis == AXIS_SLIDER) end_teaching();
            mount.findLimits(axis, on_limits_found);
            break;
        }

        case CMD_FIND_HOME: {
            if (len < 1) break;
            Axis axis = (Axis)p[0];
            if (axis == AXIS_SLIDER && !_cfg.has_slider) break;  // no slider hardware
            if (axis == AXIS_ZOOM   &&  _cfg.lanc_zoom)  break;  // LANC zoom has no position motor
            take_find_settings(axis, p, len);
            if (axis == AXIS_SLIDER) end_teaching();
            mount.findHome(axis, on_home_complete);
            break;
        }

        case CMD_SET_STALL_THRESHOLD: {
            if (len < 2) break;
            Axis axis = (Axis)p[0];
            if ((int)axis < 0 || (int)axis >= 4) break;
            take_find_settings(axis, p, len);
            // Echo the full config back so the PC dialog immediately
            // sees the confirmed saved value rather than waiting for the
            // next explicit CMD_GET_CONFIG.
            send_config_report();
            break;
        }

        case CMD_SET_ORIENTATION: {
            if (len < 1) break;
            bool pan_inv      = p[0] & 0x01;
            bool slider_inv   = p[0] & 0x02;
            bool has_slider   = p[0] & 0x04;
            bool zoom_inv     = p[0] & 0x08;
            bool lanc_zoom    = p[0] & 0x10;
            bool tilt_inv     = p[0] & 0x20;
            bool look_at_mode     = p[0] & 0x40;
            // Optional int16 in tenths of a degree.  A sender that omits it
            // leaves the stored tilt ALONE rather than levelling the rail: the
            // hub display sends this packet with the flags byte only, and an
            // Apply from the display must not silently undo the rail geometry.
            if (len >= 3) {
                int16_t t10 = (int16_t)((p[1] << 8) | p[2]);
                _cfg.slider_tilt_deg = (float)t10 / 10.0f;
                mount.setSliderTiltDeg(_cfg.slider_tilt_deg);
            }
            // Optional uint16 end margin, whole mm.  Same rule as the tilt: a
            // sender that omits it leaves the stored value alone, so an Apply
            // from the hub display cannot reset it.  Clamped, because a margin
            // inside the jog back-off puts the soft limit a jog respects
            // further out than the limit a goto drives to.
            if (len >= 5) {
                uint16_t m = (uint16_t)((p[3] << 8) | p[4]);
                if (m < SLIDER_END_MARGIN_MM_MIN) m = SLIDER_END_MARGIN_MM_MIN;
                if (m > SLIDER_END_MARGIN_MM_MAX) m = SLIDER_END_MARGIN_MM_MAX;
                _cfg.slider_end_margin_mm = m;
                mount.setSliderEndMarginMm(m);
            }
            bool look_at_changed  = (look_at_mode != _cfg.look_at_mode);
            bool old_zoom_inv     = _cfg.zoom_invert;
            mount.setOrientation(pan_inv, tilt_inv, slider_inv, zoom_inv);
            mount.setHasSlider(has_slider);
            mount.setLookAtMode(look_at_mode);
            _cfg.pan_invert    = pan_inv;
            _cfg.tilt_invert   = tilt_inv;
            _cfg.slider_invert = slider_inv;
            _cfg.has_slider    = has_slider;
            _cfg.zoom_invert   = zoom_inv;
            _cfg.lanc_zoom     = lanc_zoom;
            _cfg.look_at_mode  = look_at_mode;
            // Positions saved in look-at mode (subject-relative pan/tilt steps)
            // are meaningless in standard mode and vice versa — clear all slots
            // whenever the mode changes so stale positions can't be recalled.
            // Also clear subjects so they don't reappear if look-at is re-enabled,
            // stop any active look-at or goto move, and broadcast the empty subject
            // list so all clients (hub display, web app, PC app) update immediately.
            if (look_at_changed) {
                memset(_slot_pos, 0, sizeof(_slot_pos));
                _slot_occupied = 0;
                _slot_at       = 0;
                memset(_subjects, 0, sizeof(_subjects));
                for (SubjectAimFix &f : _subject_fix) f = SubjectAimFix();
                drop_teaching();
                // The SELECTED subject too.  stopAll() does not clear it, and
                // the id outliving the mode is exactly the staleness the slot
                // and subject wipes above exist to prevent.
                mount.clearLaSubject();
                mount.stopAll();
                send_subject_list();   // broadcast empty list before send_status()
            }
            // If zoom_invert changed, re-apply the limits with the correct sign.
            // EEPROM always stores (0, +travel); only the runtime motor frame flips.
            // No EEPROM write needed — the invert flag already captures the direction.
            if (zoom_inv != old_zoom_inv && _cfg.limits_set[AXIS_ZOOM]) {
                if (zoom_inv)
                    mount.setLimits((Axis)AXIS_ZOOM, -(int32_t)_cfg.max_limit[AXIS_ZOOM], 0);
                else
                    mount.setLimits((Axis)AXIS_ZOOM, 0, _cfg.max_limit[AXIS_ZOOM]);
            }
            if (lanc_zoom) lanc_ensure_init();
            if (!lanc_zoom && _lanc_speed != 0) {
                // Turning LANC off while it was running — send stop
                _lanc_speed = 0;
                lanc_send_zoom(0);
            }
            save_full_config();
            // Always broadcast status so clients update slot bitmasks and flags
            // (especially important when look_at_mode changed and slots cleared).
            send_status();
            break;
        }

        case CMD_E_STOP: {
            mount.emergencyStop();
            break;
        }

        case CMD_GET_STATUS: {
            send_status();
            break;
        }

        case CMD_GET_POSITION: {
            send_position();
            break;
        }

        case CMD_PING: {
            if (len < 4) break;
            uint32_t ts = be32(p);
            uint8_t  buf[PKT_BUF_SIZE + 4];
            uint16_t pong_len = build_pong(buf, THIS_MOUNT_ID, ++_tx_seq, ts);
            ESP_SERIAL.write(buf, pong_len);
            break;
        }

        case CMD_GET_STATE: {
            send_state_report();
            break;
        }

        case CMD_GET_CONFIG: {
            send_config_report();
            break;
        }

        case CMD_STORE_POS: {
            if (len < 1) break;
            uint8_t slot = p[0];
            if (slot >= NUM_SLOTS) break;
            MountStatusSnapshot s = mount.getStatus();
            // getStatus() returns raw motor (physical) step coordinates.
            // moveTo() treats its inputs as logical (user-facing) coordinates and
            // applies orientation internally — so we must store the logical value.
            // For inverted axes, logical = -physical (orientation is self-inverse).
            for (int i = 0; i < 4; i++) _slot_pos[slot][i] = s.pos[i];
            if (_cfg.pan_invert)    _slot_pos[slot][AXIS_PAN]    = -_slot_pos[slot][AXIS_PAN];
            if (_cfg.tilt_invert)   _slot_pos[slot][AXIS_TILT]   = -_slot_pos[slot][AXIS_TILT];
            if (_cfg.slider_invert) _slot_pos[slot][AXIS_SLIDER] = -_slot_pos[slot][AXIS_SLIDER];
            if (_cfg.lanc_zoom)     _slot_pos[slot][AXIS_ZOOM]   =  0;  // not repeatable
            _slot_occupied |= (1u << slot);
            // The mount is AT the slot it has just stored, so say so in the
            // same STATUS.  loop() recomputes the at-position bits only after
            // this returns, so without this the store reported "stored, not
            // here" (a red border) and the green came one STATUS later — 100 ms
            // on the PC, and on the web app, until ad4b3fb, a full 5 s refresh
            // (2026-10-14: an iPad SET stayed red for 5 s).
            update_slot_at_mask();
            // Immediately report updated bitmasks so PC grid reflects the new slot
            send_status();
            break;
        }

        case CMD_GOTO_SLOT: {
            if (len < 1) break;
            uint8_t slot      = p[0];
            // Use separate active presets per axis group so a slider set to
            // speed 2 never gets driven at the pan/tilt speed 4 during recall.
            // The PC may override both via optional bytes 1 and 2.
            uint8_t pt_preset = (len >= 2) ? p[1] : _active_pt_preset;
            uint8_t sl_preset = (len >= 3) ? p[2] : _active_sl_preset;
            // Optional axis mask (byte 3).  0x0F = all axes (default).
            // 0x04 = slider only — used in CV-tracking mode so pan/tilt
            // remain under CV control while the slider moves to position.
            uint8_t axis_mask = (len >= 4) ? p[3] : 0x0F;
            if (slot >= NUM_SLOTS || !(_slot_occupied & (1u << slot))) break;
            // In look-at mode what is stored there is a subject, and _slot_pos holds
            // nothing: a goto (OSC sends one to any slot) ran every axis to its 0.
            if (_cfg.look_at_mode) break;
            _target_slot = slot;
            if (axis_mask == 0x04) {
                // Slider-only: move slider via individual moveAsync so the
                // ongoing jogPanTilt() is not interrupted.
                mount.moveSliderTo(_slot_pos[slot][AXIS_SLIDER], sl_preset);
            } else {
                // When LANC zoom is active the zoom motor has no position to recall —
                // always pass 0 so the stepper does not attempt to move.
                int32_t zoom_tgt = _cfg.lanc_zoom ? 0 : _slot_pos[slot][AXIS_ZOOM];

                // On top of anything that is still running, a recall included: every
                // axis blends out of the speed it has.
                mount.moveTo(_slot_pos[slot][AXIS_PAN],  _slot_pos[slot][AXIS_TILT],
                             _slot_pos[slot][AXIS_SLIDER], zoom_tgt, pt_preset, sl_preset);
            }
            break;
        }

        case CMD_CLEAR_POS: {
            if (len < 1) break;
            uint8_t slot = p[0];
            if (slot >= NUM_SLOTS) break;
            // In look-at mode it is a subject.  Only the PC app says so, with
            // CMD_DELETE_SUBJECT: cleared from anywhere else, it was gone from the
            // screens and still there to be aimed at.
            if (_cfg.look_at_mode && slot < MAX_SUBJECTS) {
                forget_subject(slot);
                break;
            }
            _slot_occupied &= ~(1u << slot);
            _slot_at       &= ~(1u << slot);
            memset(_slot_pos[slot], 0, sizeof(_slot_pos[slot]));
            // Immediately broadcast updated bitmasks so all clients (PC, hub display)
            // reflect the cleared slot — mirrors what CMD_STORE_POS does.
            send_status();
            break;
        }

        case CMD_SET_ACTIVE_PRESET: {
            // 2 bytes: group (0=PT, 1=SL), preset (1-4)
            if (len < 2) break;
            uint8_t grp    = p[0];
            uint8_t preset = p[1];
            if (preset < 1 || preset > 4) break;
            if (grp == GROUP_PAN_TILT)         _active_pt_preset = preset;
            else if (grp == GROUP_SLIDER_ZOOM) _active_sl_preset = preset;
            // The look-at switch and start swing run at this dial too.
            mount.setActivePtPreset(_active_pt_preset);
            break;
        }

        case CMD_SAVE_SPEEDS: {
            // 72 bytes: 4 PT + 4 SL + 1 ZM presets (see protocol.h)
            if (len < SAVE_SPEEDS_PAYLOAD_LEN) break;
            for (int i = 0; i < 4; i++) {
                SpeedPreset sp;
                sp.max_speed    = be32(p + i * 8 + 0);
                sp.acceleration = be32(p + i * 8 + 4);
                mount.setSpeedPreset(GROUP_PAN_TILT, i + 1, sp);
                _cfg.pt_presets[i + 1] = sp;
            }
            for (int i = 0; i < 4; i++) {
                SpeedPreset sp;
                sp.max_speed    = be32(p + 32 + i * 8 + 0);
                sp.acceleration = be32(p + 32 + i * 8 + 4);
                mount.setSpeedPreset(GROUP_SLIDER_ZOOM, i + 1, sp);
                _cfg.sl_presets[i + 1] = sp;
            }
            {
                SpeedPreset sp;
                sp.max_speed    = be32(p + 64);
                sp.acceleration = be32(p + 68);
                mount.setZoomPreset(sp);
                _cfg.zm_preset = sp;
            }
            save_full_config();
            // Echo confirmed values back so the PC dialog sees what was saved.
            send_config_report();
            break;
        }

        // ==================================================================
        // v2 — Look-at subject commands
        // ==================================================================

        case CMD_GET_SUBJECTS: {
            send_subject_list();
            break;
        }

        case CMD_DELETE_SUBJECT: {
            if (len < 1) break;
            forget_subject(p[0] & 0x07);
            break;
        }

        // ------------------------------------------------------------------
        // CMD_ADD_SUBJECT_START — begin teaching a subject.
        //   payload: subject_id(1) + name(16) = 17 bytes
        //
        // Operator has already positioned the slider at one end and aimed
        // the camera at the subject.  We record observation A immediately at
        // the current position, then automatically move the slider to the
        // opposite limit so the operator can record observation B.
        // ------------------------------------------------------------------
        case CMD_ADD_SUBJECT_START: {
            if (len < 17) break;
            // A calibration without a session reference cannot be right, and
            // fails SILENTLY: the two observations are measured from wherever
            // the head happened to sit when the Teensy last booted, so the solve
            // succeeds, reports SOLVED, stores a subject, and points nowhere.
            //
            // The reference is RAM-only and a flash clears it, which is exactly
            // when someone is most likely to recalibrate.  On 2026-08-24 that
            // put two subjects nearly 3 m above the rail — the same rig had
            // solved to 1.3 m BELOW it with a reference set.
            //
            // startLookAtMove() and aimAtSubject() have always refused without
            // one.  Refusing to CREATE what they will not use closes the gap
            // between "stored" and "usable".
            if (!mount.isRefSet()) {
                Serial.println("[Calib] REFUSED — no session reference; run Set Ref first");
                uint8_t nack_buf[PKT_BUF_SIZE];
                uint16_t nack_len = build_nack(nack_buf, THIS_MOUNT_ID, ++_tx_seq,
                                               pkt.seq, NACK_NO_REF);
                ESP_SERIAL.write(nack_buf, nack_len);
                break;
            }
            _calib_state = CalibState::IDLE;      // abort any previous attempt

            // The slider is being homed, or measured: it is not to be had, and what
            // it counts from is about to change.
            if (mount.getState() == STATE_FINDING_LIMITS) {
                Serial.println("[Calib] ERROR — the mount is finding its limits");
                send_calib_prompt(CALIB_ERROR);
                break;
            }

            _calib_subject_id = p[0] & 0x07;
            memcpy(_calib_name, p + 1, SUBJECT_NAME_LEN);
            _calib_name[SUBJECT_NAME_LEN - 1] = '\0';

            // Record observation A at the current position (operator has aimed).
            _calib_aim[0] = aim_here();

            Serial.printf("[Calib] START  subject=%d  name='%s'  xa=%.1fmm  pan=%ld  tilt=%ld\n",
                          (int)_calib_subject_id, _calib_name,
                          _calib_aim[0].mm, (long)_calib_aim[0].pan, (long)_calib_aim[0].tilt);

            // Move slider to whichever limit is FARTHEST from the current position.
            // This maximises the triangulation baseline regardless of where the
            // operator started, and avoids the edge case where the midpoint heuristic
            // picks the same end the slider is already near.
            if (mount.hasLimits(AXIS_SLIDER)) {
                // Limits and getPosition() are in PHYSICAL (motor) space.
                // Choose whichever physical end is farthest from current position.
                int32_t mn        = mount.getMinLimit(AXIS_SLIDER);
                int32_t mx        = mount.getMaxLimit(AXIS_SLIDER);
                int32_t cur       = mount.getPosition(AXIS_SLIDER);
                int32_t dist_min  = cur - mn;
                int32_t dist_max  = mx - cur;
                int32_t dest_phys = (dist_max >= dist_min) ? mx - 10 : mn + 10;

                // moveSliderTo() expects a LOGICAL position — it applies
                // _applyOrientationPos() internally.  Physical→logical is just a
                // sign flip when slider_invert is set.
                int32_t dest_log  = _cfg.slider_invert ? -dest_phys : dest_phys;

                Serial.printf("[Calib] slider: mn=%ld  mx=%ld  cur=%ld  dist_min=%ld  dist_max=%ld  dest_phys=%ld  dest_log=%ld  invert=%d\n",
                              (long)mn, (long)mx, (long)cur,
                              (long)dist_min, (long)dist_max,
                              (long)dest_phys, (long)dest_log, (int)_cfg.slider_invert);

                // The camera is on a new subject now, whichever is still chosen.  With
                // that one kept, the zoom held for a moment on the way made this a
                // slide by hand to the tracker, and the head swung over to it.
                if (mount.getLaSubjectId() != 0xFF) {
                    mount.clearLaSubject();
                    send_look_at_status();
                }
                mount.moveSliderTo(dest_log, _active_sl_preset);
                _calib_state = CalibState::MOVING_TO_B;
                send_calib_prompt(CALIB_MOVING_TO_B);
            } else {
                // Slider limits not found — cannot move to opposite end.
                // Send CALIB_ERROR so the PC shows a clear failure rather than
                // a misleading "Slider Arrived" with nowhere to have travelled.
                Serial.println("[Calib] ERROR — slider limits not set; run Find Limits first");
                send_calib_prompt(CALIB_ERROR);
            }
            break;
        }

        // CMD_ADD_SUBJECT_SET_A is no longer used in the simplified flow
        // (obs A is recorded immediately in CMD_ADD_SUBJECT_START).
        // Accept and silently ignore so old clients don't cause issues.
        case CMD_ADD_SUBJECT_SET_A:
            break;

        // ------------------------------------------------------------------
        // CMD_ADD_SUBJECT_SET_B — record observation B, solve, save, and on to the
        // third place.  Sent again there: record the third, and solve again.
        // ------------------------------------------------------------------
        case CMD_ADD_SUBJECT_SET_B: {
            if (_calib_state == CalibState::WAIT_THIRD) {
                _calib_aim[2] = aim_here();
                teach_from_three();
                break;
            }
            if (_calib_state != CalibState::WAIT_B) break;

            _calib_aim[1] = aim_here();
            Serial.printf("[Calib] SET_B  xb=%.1fmm  pan_steps=%ld  tilt_steps=%ld\n",
                          _calib_aim[1].mm, (long)_calib_aim[1].pan, (long)_calib_aim[1].tilt);
            if (teach_from_two()) {
                show_subject();
                go_to_third_place();
            } else {
                drop_teaching();
            }
            break;
        }

        case CMD_ADD_SUBJECT_ABORT: {
            mount.stopAll();
            if (!leave_third_aim()) _calib_state = CalibState::IDLE;
            Serial.println("[Calib] ABORTED");
            break;
        }

        // ------------------------------------------------------------------
        // CMD_SET_REF — set pan/tilt session reference using a known subject
        //   payload: subject_id(1)
        //   subject_id = 0xFF → set reference to 0/0 at current position
        // ------------------------------------------------------------------
        case CMD_SET_REF: {
            if (len < 1) break;
            uint8_t subj_id = p[0];
            float pan_ref, tilt_ref;

            if (subj_id == 0xFF) {
                // Manual reference: assume current position = 0°/0°.
                // The angle formula everywhere is:  angle = logical_steps * dps + ref
                // so ref = -(logical_steps * dps).  Physical and logical differ by sign
                // when the axis is inverted, so we MUST apply the inversion flag here —
                // using raw physical steps gives the wrong sign on inverted axes, which
                // corrupts every subsequent observation angle and breaks subject tracking.
                int32_t pan_phys  = mount.getPosition(AXIS_PAN);
                int32_t tilt_phys = mount.getPosition(AXIS_TILT);
                int32_t pan_log   = _cfg.pan_invert  ? -pan_phys  : pan_phys;
                int32_t tilt_log  = _cfg.tilt_invert ? -tilt_phys : tilt_phys;
                pan_ref  = -(float)pan_log  * mount.getPanDegPerStep();
                tilt_ref = -(float)tilt_log * mount.getTiltDegPerStep();
                Serial.printf("[SetRef] Manual 0/0 — pan_phys=%ld (log=%ld)  tilt_phys=%ld (log=%ld)"
                              "  pan_inv=%d tilt_inv=%d\n",
                              (long)pan_phys, (long)pan_log,
                              (long)tilt_phys, (long)tilt_log,
                              (int)_cfg.pan_invert, (int)_cfg.tilt_invert);
                Serial.printf("[SetRef]   → pan_ref=%.4f°  tilt_ref=%.4f°\n",
                              pan_ref, tilt_ref);
            } else if (subj_id < MAX_SUBJECTS && _subjects[subj_id].valid) {
                // Compute expected pan/tilt at current slider position for this subject
                const SubjectRecord &r = _subjects[subj_id];
                float cx        = mount.getSliderMm();
                float exp_pan   = look_at_pan_deg(cx, r.x, r.z,
                                                  _subject_fix[subj_id].half_turns);
                float exp_tilt  = look_at_tilt_deg(cx, r.x, r.y, r.z);
                // Its sighting miss too, or the reference would be set against
                // a slightly different aim from the one tracking then flies.
                float fix_pan, fix_tilt;
                subject_fix_at(_subject_fix[subj_id], cx, &fix_pan, &fix_tilt);
                exp_pan  += fix_pan;
                exp_tilt += fix_tilt;

                // Map: current_steps * deg_per_step + ref = expected_angle
                // Convert physical step counts to logical (user-facing) space by
                // applying inversion flags — same as the calibration solver does.
                int32_t pan_steps  = mount.getPosition(AXIS_PAN);
                int32_t tilt_steps = mount.getPosition(AXIS_TILT);
                if (_cfg.pan_invert)  pan_steps  = -pan_steps;
                if (_cfg.tilt_invert) tilt_steps = -tilt_steps;  // was missing — bug fix

                pan_ref  = exp_pan  - (float)pan_steps  * mount.getPanDegPerStep();
                tilt_ref = exp_tilt - (float)tilt_steps * mount.getTiltDegPerStep();
                // The head may be on it a whole turn round from where it was taught.  That
                // is not the reference's error, and must not be put into it.
                if (mount.isRefSet())
                    pan_ref = mount.getPanRefDeg()
                            + remainderf(pan_ref - mount.getPanRefDeg(), 360.0f);

                Serial.printf("[SetRef] Subject %d '%s'  cx=%.1fmm  pan=%.2f°  tilt=%.2f°"
                              "  → pan_ref=%.4f°  tilt_ref=%.4f°\n",
                              (int)subj_id, r.name, cx, exp_pan, exp_tilt, pan_ref, tilt_ref);
            } else {
                // Invalid subject
                uint8_t nack_buf[PKT_BUF_SIZE];
                uint16_t nack_len = build_nack(nack_buf, THIS_MOUNT_ID, ++_tx_seq,
                                               pkt.seq, NACK_INVALID_PARAM);
                ESP_SERIAL.write(nack_buf, nack_len);
                break;
            }

            mount.setLookAtRef(pan_ref, tilt_ref);

            // Echo confirmed reference angles
            uint8_t ref_payload[8];
            write_be_float(ref_payload + 0, pan_ref);
            write_be_float(ref_payload + 4, tilt_ref);
            send_packet(CMD_REF_CONFIRMED, ref_payload, 8);
            break;
        }

        // ------------------------------------------------------------------
        // CMD_SET_SLIDER_MOVE — store a slider move in a slot
        //   payload: slot(1) + start_mm(4f) + end_mm(4f) + preset(1) = 10B
        // ------------------------------------------------------------------
        case CMD_SET_SLIDER_MOVE: {
            if (len < 10) break;
            uint8_t slot     = p[0] & 0x07;
            float start_mm   = be_float(p + 1);
            float end_mm     = be_float(p + 5);
            uint8_t preset   = constrain((int)p[9], 1, 4);

            _slider_moves[slot].start_mm     = start_mm;
            _slider_moves[slot].end_mm       = end_mm;
            _slider_moves[slot].speed_preset = preset;
            _slider_moves[slot].valid        = true;
            Serial.printf("[SliderMove] slot=%d  %.1f → %.1f mm  preset=%d\n",
                          (int)slot, start_mm, end_mm, (int)preset);
            break;
        }

        // ------------------------------------------------------------------
        // CMD_START_LOOK_AT_MOVE — start tracking move
        //   payload: subject_id(1) + direction(1) + speed_preset(1) = 3B
        //   direction: 0 = go to min (left), 1 = go to max (right)
        // ------------------------------------------------------------------
        case CMD_START_LOOK_AT_MOVE: {
            if (len < 3) break;
            uint8_t subj_id   = p[0] & 0x07;
            uint8_t direction = p[1];          // 0=min/left, 1=max/right
            uint8_t preset    = constrain(p[2], 1, 4);

            if (!_subjects[subj_id].valid || !mount.isRefSet() ||
                !mount.hasLimits(AXIS_SLIDER)) {
                uint8_t nack_buf[PKT_BUF_SIZE];
                uint16_t nack_len = build_nack(nack_buf, THIS_MOUNT_ID, ++_tx_seq,
                                               pkt.seq, NACK_INVALID_PARAM);
                ESP_SERIAL.write(nack_buf, nack_len);
                break;
            }

            // Logical start (current) and end (the limit that arrow means,
            // inversion included) — see arrow_dest().
            int32_t cur_phys, phys_dest, cur_log, dest_log;
            arrow_dest(direction, &cur_phys, &phys_dest, &cur_log, &dest_log);

            leave_third_aim();
            const SubjectRecord &r = _subjects[subj_id];
            mount.setLookAtSubject(r.x, r.y, r.z, subj_id, _subject_fix[subj_id]);

            Serial.printf("[LookAt] CMD  subject=%d '%s'  dir=%s  invert=%d\n",
                          (int)subj_id, r.name, direction ? "RIGHT" : "LEFT",
                          (int)_cfg.slider_invert);
            Serial.printf("[LookAt]      subj=(%.1f, %.1f, %.1f)mm\n", r.x, r.y, r.z);
            Serial.printf("[LookAt]      cur_phys=%ld  phys_dest=%ld  cur_log=%ld  dest_log=%ld\n",
                          (long)cur_phys, (long)phys_dest, (long)cur_log, (long)dest_log);

            _la_last_direction = (int8_t)direction;   // remember which end we're heading to
            // Not 90: the library clamps at LOOK_AT_MAX_DEG_S and asking for
            // more only makes every cap and braking distance downstream a
            // fiction.  See AXIS_MAX_STEPS_S in MountMotion.h.
            bool started = mount.startLookAtMove(cur_log, dest_log, preset,
                                                 LOOK_AT_MAX_DEG_S);
            if (!started) {
                Serial.printf("[LookAt] FAILED to start (ref_set=%d limits_set=%d)\n",
                              (int)mount.isRefSet(), (int)mount.hasLimits(AXIS_SLIDER));
                // Name the actual cause.  This reported BUSY whatever the
                // reason, and "busy" sends someone looking for a move in
                // progress when the mount is sitting still waiting for a
                // reference it was never given.
                uint8_t nack_buf[PKT_BUF_SIZE];
                uint16_t nack_len = build_nack(nack_buf, THIS_MOUNT_ID, ++_tx_seq,
                                               pkt.seq,
                                               mount.isRefSet() ? NACK_BUSY
                                                                : NACK_NO_REF);
                ESP_SERIAL.write(nack_buf, nack_len);
            } else {
                // Report which arrow is running, from the mount's own state.
                // Only on success: a client must never see an arrow lit for a
                // move that did not start — that is the whole point of moving
                // this off CMD_LA_MOVE_DIR, which the hub injects when it
                // relays the command and so cannot know whether it arrived.
                _target_slot = direction ? TARGET_SLOT_LA_MAX : TARGET_SLOT_LA_MIN;
                Serial.printf("[LookAt] START OK  preset=%d  max_pt_dps=90\n", (int)preset);
            }
            break;
        }

        // ------------------------------------------------------------------
        // CMD_START_SLIDE — ◀ / ▶ with no subject (the operator, 2026-10-15:
        // "<> should work without a subject selected").  The slider runs to
        // that end of the rail and pan/tilt stay with whoever has them —
        // nobody, the joystick, or CV tracking.  CMD_SWITCH_SUBJECT on the way
        // takes the aim over from wherever the camera points, and the rail
        // carries on: the rest of the slide is tracked.
        //   payload: direction(1: 0 = ◀, 1 = ▶) + speed_preset(1)
        // ------------------------------------------------------------------
        case CMD_START_SLIDE: {
            if (len < 2) break;
            uint8_t direction = p[0] ? 1 : 0;
            uint8_t preset    = constrain(p[1], 1, 4);

            // Look-at mode only: the arrows exist only there, and 8/9 in
            // _target_slot mean the arrows only there — on any other mount
            // they are position slots 9 and 10.  A slide never cuts a homing
            // short; startLookAtMove() would refuse it anyway.
            bool homing = (mount.getState() == STATE_FINDING_LIMITS);
            if (!_cfg.look_at_mode || !mount.hasLimits(AXIS_SLIDER) || homing) {
                uint8_t nack_buf[PKT_BUF_SIZE];
                uint16_t nack_len = build_nack(nack_buf, THIS_MOUNT_ID, ++_tx_seq,
                                               pkt.seq,
                                               homing ? NACK_BUSY : NACK_INVALID_PARAM);
                ESP_SERIAL.write(nack_buf, nack_len);
                break;
            }

            leave_third_aim();

            // Aim at nothing.  A subject still held is let go, and with it
            // any pan/tilt the tracker was driving; every client hears it.
            if (mount.getLaSubjectId() != 0xFF) {
                mount.clearLaSubject();
                send_look_at_status();
            }

            int32_t cur_phys, phys_dest, cur_log, dest_log;
            arrow_dest(direction, &cur_phys, &phys_dest, &cur_log, &dest_log);

            bool started;
            if (mount.getState() == STATE_LOOK_AT_MOVE) {
                // Already on the move: give the rail its new end instead of
                // starting again.  It turns round on its ramp.
                mount.moveSliderTo(dest_log, preset);
                started = true;
            } else {
                started = mount.startLookAtMove(cur_log, dest_log, preset,
                                                LOOK_AT_MAX_DEG_S);
            }
            if (!started) {
                uint8_t nack_buf[PKT_BUF_SIZE];
                uint16_t nack_len = build_nack(nack_buf, THIS_MOUNT_ID, ++_tx_seq,
                                               pkt.seq, NACK_BUSY);
                ESP_SERIAL.write(nack_buf, nack_len);
                break;
            }
            _la_last_direction = (int8_t)direction;
            _target_slot = direction ? TARGET_SLOT_LA_MAX : TARGET_SLOT_LA_MIN;
            Serial.printf("[Slide] %s  preset=%d  cur_phys=%ld  phys_dest=%ld\n",
                          direction ? "RIGHT" : "LEFT", (int)preset,
                          (long)cur_phys, (long)phys_dest);
            break;
        }

        // ------------------------------------------------------------------
        // CMD_SWITCH_SUBJECT — change tracking target (mid-move or static aim)
        // ------------------------------------------------------------------
        case CMD_SWITCH_SUBJECT: {
            if (len < 1) break;
            uint8_t subj_id = p[0] & 0x07;
            if (!_subjects[subj_id].valid) break;
            // Aiming needs the session reference: without one the angles are
            // measured from a zero that means nothing, and pan/tilt drive off
            // somewhere arbitrary.  A slide runs without a reference, so a
            // subject chosen mid-slide must be refused here rather than aimed.
            // (Parked, it set the subject and then aimed nowhere, in silence.)
            // The status goes back out so a client that already showed the
            // subject as chosen puts it back.
            if (!mount.isRefSet()) {
                uint8_t nack_buf[PKT_BUF_SIZE];
                uint16_t nack_len = build_nack(nack_buf, THIS_MOUNT_ID, ++_tx_seq,
                                               pkt.seq, NACK_NO_REF);
                ESP_SERIAL.write(nack_buf, nack_len);
                send_look_at_status();
                break;
            }
            if (subj_id != _calib_subject_id) leave_third_aim();
            const SubjectRecord &r = _subjects[subj_id];
            mount.setLookAtSubject(r.x, r.y, r.z, subj_id, _subject_fix[subj_id]);
            if (mount.getState() == STATE_LOOK_AT_MOVE ||
                mount.getState() == STATE_LOOK_AT_PRE_AIM) {
                // Already in look-at sequence — new subject will be picked up
                // automatically on the next controller tick.
                Serial.printf("[LookAt] SWITCH (mid-move) to subject=%d '%s'\n",
                              (int)subj_id, r.name);
            } else {
                // Slider not moving — aim pan/tilt at the subject from current position.
                // Use the active PT preset so the move speed matches what the user
                // has selected (not a hardcoded slow preset).
                mount.aimAtSubject(_active_pt_preset);
                Serial.printf("[LookAt] AIM (static) at subject=%d '%s'\n",
                              (int)subj_id, r.name);
            }
            // Broadcast new active subject so web app, hub display, and PC app
            // all stay in sync regardless of which device sent the switch command.
            send_look_at_status();
            break;
        }

        default: {
            // NACK — unknown command
            uint8_t nack_buf[PKT_BUF_SIZE];
            uint16_t nack_len = build_nack(nack_buf, THIS_MOUNT_ID, ++_tx_seq,
                                           pkt.seq, NACK_UNKNOWN_CMD);
            ESP_SERIAL.write(nack_buf, nack_len);
            break;
        }
    }
}

// ---------------------------------------------------------------------------
// New firmware for this board, over the wire from the round screen
// (shared/fw_update.h, fw_teensy.h)
// ---------------------------------------------------------------------------

// A restart loses the stored positions and where the axes are, as every restart does.
// That is for the operator to say yes to; what the board sees to is that it does not
// happen in the middle of a move.
static uint8_t fw_why_not_go() {
    const MountState st = mount.getState();
    const bool still = (st == STATE_IDLE || st == STATE_ERROR) &&
                       !mount.isMoving() && _lanc_speed == 0;
    return still ? FW_WHY_OK : FW_WHY_MOVING;
}

static FwTeensy _fw_teensy(fw_why_not_go, [](const uint8_t *p, uint8_t n) {
    uint8_t buf[PKT_BUF_SIZE + 4];
    ESP_SERIAL.write(buf, build_packet(buf, MOUNT_WIRE, ++_tx_seq, CMD_FW_STATE, p, n));
});
// No password: the round screen has looked who sent it.
static FwUpdate _fw_update(_fw_teensy, FW_KIND_TEENSYTS3, nullptr, "PTSFW1|teensyts3|");   // (TS3)

// ---------------------------------------------------------------------------
// Setup
// ---------------------------------------------------------------------------

static uint8_t _reset_reason = 0;    // why the board started: the low byte of SRC_SRSR
static uint8_t _esp_rx[1024];        // room for what comes while a turn of loop() takes long
static bool     _hub_pinged  = false;
static uint32_t _hub_ping_ms = 0;

void setup() {
    // Its bits stay until they are cleared, and add up over the restarts since the power
    // came on.
    _reset_reason = (uint8_t)(SRC_SRSR & 0xFF);
    SRC_SRSR = SRC_SRSR;
    Serial.begin(115200);
    // Wait up to 2 s for the USB Serial Monitor to connect so boot output isn't lost.
    // The loop exits early once a host attaches; on bench power-only it times out cleanly.
    uint32_t t0 = millis();
    while (!Serial && (millis() - t0) < 2000) {}

    Serial.println("\n=== Teensy 4.1 Mount ===");
    Serial.println(FW_MARK("teensyts3", FW_VERSION_TEENSYTS3));   // (TS3)
    Serial.println("    TeensyStep 3 test build (firmware/teensy41_mount_ts3)");   // (TS3)
    Serial.printf("Mount ID: %d\n", THIS_MOUNT_ID);

    ESP_SERIAL.addMemoryForRead(_esp_rx, sizeof(_esp_rx));
    ESP_SERIAL.begin(ESP_SERIAL_BAUD);
    pkt_parser_init(&_parser);

    mount.begin();
    mount.printDriverDiagnostics();   // read back TMC2209 registers immediately after config

    mount.onLimitRun(on_limit_run);
    eeprom_load();
    take_usual_find_settings_once();

    // The pan/tilt dial the look-at switch and start swing run at, from the
    // one this sketch keeps — not left to two defaults happening to agree.
    mount.setActivePtPreset(_active_pt_preset);

    // _subjects[] is a separate volatile RAM array (not in EepromConfig) so it
    // starts zeroed automatically — no explicit clear needed here.

    Serial.println("--- LANC config ---");
    Serial.printf("  lanc_zoom  : %s\n", _cfg.lanc_zoom  ? "ENABLED" : "DISABLED");
    Serial.printf("  zoom_invert: %s\n", _cfg.zoom_invert ? "yes"    : "no");
    Serial.println("  cmds: 'l'=toggle LANC  's'=status  other=motor diagnostics");
    Serial.println("-------------------");

    _fw_update.start(_fw_teensy.first_run(), millis());
}

// ---------------------------------------------------------------------------
// Loop
// ---------------------------------------------------------------------------

void loop() {
    mount.update();
    TS4::reportErrors(Serial);   // (TS3) what TeensyStep 3 reported, at most once a second

    // Parse incoming packets from ESP32
    while (ESP_SERIAL.available()) {
        uint8_t byte = ESP_SERIAL.read();
        ParsedPacket pkt;
        if (pkt_feed(&_parser, byte, &pkt)) {
            // New firmware for this board: from the round screen itself, which has
            // checked it, and from nowhere else.  Not ACKed: its STATE says more.
            if (pkt.cmd == CMD_FW_CTRL || pkt.cmd == CMD_FW_DATA) {
                if (pkt.mount_id != MOUNT_WIRE) continue;
                if (pkt.cmd == CMD_FW_CTRL) _fw_update.on_ctrl(pkt.payload, pkt.payload_len, millis());
                else                        _fw_update.on_data(pkt.payload, pkt.payload_len, millis());
                continue;
            }
            // The hub's, every two seconds, through the round screen: whoever would
            // send the next update can reach this board.
            if (pkt.cmd == CMD_PING) {
                // The first since this board started, which it may have done alone.  The
                // subjects it had are gone, and nothing else tells those who show them.
                if (!_hub_pinged && _cfg.look_at_mode) send_subject_list();
                _hub_ping_ms = millis();
                _hub_pinged  = true;
            }
            // Accept every packet: the UART is point-to-point and the ESP32
            // bridge only forwards packets addressed to this mount (or
            // broadcast), so anything arriving here is by definition ours.
            // Filtering on a compiled-in ID only created a silent failure
            // mode when it disagreed with the bridge's runtime ID.
            dispatch(pkt);
        }
    }
    _fw_teensy.feed(millis());
    _fw_update.poll(millis(), _hub_pinged && !clock_silent(millis(), _hub_ping_ms, 15000UL));

    // AT_POSITION detection — update every loop (cheap bitmask compare)
    update_slot_at_mask();

    // Clear target slot when the GOTO_SLOT move has finished so all clients
    // stop flashing.  Two conditions: state left MOVING_TO_POS, or the mount
    // is now AT the target slot.
    {
        MountStatusSnapshot _s = mount.getStatus();
        uint8_t cur_state = (uint8_t)_s.state;
        if (_target_slot != TARGET_SLOT_NONE) {
            // 8 and 9 mean the look-at arrows ONLY in look-at mode.  On any
            // other mount they are ordinary position slots 9 and 10, and must
            // keep using the GOTO path below — without this gate a normal
            // recall to slot 9 or 10 would be cleared by the wrong rule.
            bool la_arrow = _cfg.look_at_mode &&
                            (_target_slot == TARGET_SLOT_LA_MIN ||
                             _target_slot == TARGET_SLOT_LA_MAX);
            if (la_arrow) {
                // Finished when the look-at controller gives up ownership,
                // whether that is arrival, an E-stop or an abort — so the
                // arrow cannot be left lit by any of them.
                bool la_running = (cur_state == STATE_LOOK_AT_MOVE ||
                                   cur_state == STATE_LOOK_AT_PRE_AIM);
                if (!la_running) _target_slot = TARGET_SLOT_NONE;
            } else {
                bool move_done = (_prev_motion_state == STATE_MOVING_TO_POS &&
                                  cur_state          != STATE_MOVING_TO_POS);
                bool arrived   = !!(_slot_at & (1u << _target_slot));
                if (move_done || arrived) _target_slot = TARGET_SLOT_NONE;
            }
        }
        _prev_motion_state = cur_state;
    }

    // LANC: read device responses / handle handshake; watchdog stops zoom if
    // no jog arrives within LANC_JOG_WATCHDOG_MS (mirrors motor jog watchdog).
    if (_cfg.lanc_zoom) {
        lanc_service();

        // Watchdog: stop if no jog received recently
        if (_lanc_speed != 0 &&
            (millis() - _lanc_jog_last_ms) > LANC_JOG_WATCHDOG_MS) {
            Serial.println("[LANC] Watchdog: no jog — sending stop");
            _lanc_speed = 0;
            lanc_send_zoom(0);
        }

    }

    // v2 — Calibration state machine
    update_calib();

    // v2 — Look-at: report the END of a move.  There is deliberately no
    // periodic send during one.
    //
    // This used to broadcast a 14-byte LOOK_AT_STATUS every STATUS_INTERVAL_MS
    // for the whole move, and every consumer read one byte of it: payload[12],
    // the subject id.  The hub forwards only that byte to the display, the web
    // app reads only that byte and acts only when it changes, and the PC app
    // reads only la.subject_id.  Nothing reads slider_mm, pan_deg, tilt_deg or
    // flags — the run advancement that once did now lives on the mount, and the
    // panel that showed them as telemetry was deleted.
    //
    // That byte is already in the ordinary STATUS packet (active_la_subject),
    // which goes out unconditionally at the same interval, move or no move.  So
    // this was a second 10 Hz stream duplicating the first, and the hub set
    // ws_force on each one — forcing a WebSocket push to every browser ten times
    // a second for a value that had not changed.
    //
    // It is not the mount's liveness signal either: STATUS is ungated and every
    // presence check upstream refreshes on ANY packet, so removing this leaves
    // "I'm alive" exactly where it was, at 10 Hz.
    //
    // The subject id still propagates the instant it changes — selection, switch
    // and both manual-deselect paths each send one, and the hub intercepts
    // CMD_SWITCH_SUBJECT directly so the display never waits on this at all.
    {
        MountState cur_state = mount.getState();
        bool la_active = (cur_state == STATE_LOOK_AT_MOVE ||
                          cur_state == STATE_LOOK_AT_PRE_AIM);
        // Send once when the look-at sequence ends entirely
        static MountState _prev_state = STATE_IDLE;
        bool prev_la = (_prev_state == STATE_LOOK_AT_MOVE ||
                        _prev_state == STATE_LOOK_AT_PRE_AIM);
        if (prev_la && !la_active) {
            send_look_at_status();  // final update
            // Persist which end the slider arrived at so all clients can restore
            // the green arrow border after a reconnect or power cycle.
            if (_la_last_direction >= 0)
                mount.setLookAtEndFlag((uint8_t)_la_last_direction);
        }
        _prev_state = cur_state;
    }

    // Periodic status broadcast
    if (millis() - _last_status_ms >= STATUS_INTERVAL_MS) {
        _last_status_ms = millis();
        send_status();
    }


    // No unsolicited position broadcast.  CMD_POSITION is answered on request
    // (see CMD_GET_POSITION above) and nothing else.
    //
    // This used to run at 5 Hz while moving and 1 Hz at rest.  The bridge has
    // dropped it since 2026-08-12 unless a GET_POSITION arrived within the last
    // two seconds, so for most of that time it was 5 Hz of UART and bridge CPU
    // spent on frames that were parsed and discarded a few centimetres away.
    //
    // Sending only on request also makes the tap explicit: whatever wants
    // positions has to ask, and is therefore visible in the log as the thing
    // that opened it.  An unsolicited stream is a producer nobody is accountable
    // for.

    // ── Uniform health telemetry (teensy node) ──────────────────────────
    // 10 s cadence + anomaly sends (first report / low RAM / loop stall).
    // No jog deferral: this rides the point-to-point UART, not the radio,
    // and the bridge re-stamps + forwards it to the hub like any packet.
    {
        static uint32_t _prev_loop_ms   = 0;
        static uint16_t _loop_max_ms    = 0;
        static uint32_t _min_free_heap  = 0xFFFFFFFF;
        static uint32_t _health_last_ms = 0;
        static uint32_t _health_anom_ms = 0;
        static bool     _health_first   = false;

        uint32_t nowh = millis();
        if (_prev_loop_ms) {
            uint32_t gap = nowh - _prev_loop_ms;
            if (gap > _loop_max_ms)
                _loop_max_ms = (gap > 65535) ? 65535 : (uint16_t)gap;
        }
        _prev_loop_ms = nowh;

        // Teensy 4.1 free RAM2 heap: distance from the break to the heap end.
        extern char _heap_end[], *__brkval;
        uint32_t free_heap = (uint32_t)(_heap_end - __brkval);
        if (free_heap < _min_free_heap) _min_free_heap = free_heap;

        bool anomaly = (!_health_first && nowh > 3000) ||
                       (free_heap < HEALTH_LOW_HEAP_BYTES) ||
                       (_loop_max_ms > HEALTH_LOOP_STALL_MS);
        bool periodic = (nowh - _health_last_ms >= HEALTH_INTERVAL_MS);
        if ((anomaly && nowh - _health_anom_ms >= HEALTH_ANOMALY_GAP_MS) || periodic) {
            PayloadHealth h = {};
            h.node_type     = HEALTH_NODE_TEENSY;
            h.reset_reason  = _reset_reason;
            h.uptime_s      = nowh / 1000UL;
            h.free_heap     = free_heap;
            h.min_free_heap = _min_free_heap;
            h.loop_max_ms   = _loop_max_ms;
            h.tx_fail       = 0;
            h.rssi          = 0;
            h.flags         = (anomaly && !periodic) ? 0x01 : 0x00;
            h.node_u32      = 0;
            FwInfo fw = {};
            fw.kind    = FW_KIND_TEENSYTS3;      // (TS3)
            fw.version = FW_VERSION_TEENSYTS3;   // (TS3)
            fw.built   = fw_built_minutes(__DATE__, __TIME__);
            _fw_teensy.info(fw);
            uint8_t p[24 + HEALTH_FW_LEN];
            encode_health_payload(p, &h);
            encode_fw_info(p + 24, &fw);
            send_packet(CMD_HEALTH, p, sizeof(p));
            _health_last_ms = nowh;
            _loop_max_ms    = 0;
            _health_first   = true;
            if (anomaly) _health_anom_ms = nowh;
        }
    }

    // Heartbeat suppressed — re-enable for debugging by uncommenting below
    // static uint32_t _last_hb_ms = 0;
    // if (millis() - _last_hb_ms >= 3000) {
    //     _last_hb_ms = millis();
    //     Serial.printf("[alive] t=%lus  LANC:%s  conn:%s  speed:%d\n",
    //                   millis() / 1000,
    //                   _cfg.lanc_zoom  ? "ON"  : "OFF",
    //                   _lanc_connected ? "YES" : "NO",
    //                   (int)_lanc_speed);
    // }

    // Serial Monitor commands:
    //   'l' / 'L'  — toggle LANC zoom on/off (for bench testing without ESP32)
    //   's' / 'S'  — print LANC status
    //   'z'        — test zoom IN  at speed 7 (fast)
    //   'x'        — test zoom OUT at speed 7 (fast)
    //   'c'        — test zoom STOP
    //   any other  — re-read TMC2209 registers on demand
    if (Serial.available() > 0) {
        char cmd = (char)Serial.read();
        while (Serial.available()) Serial.read();  // flush remainder

        if (cmd == 's' || cmd == 'S') {
            // Print current LANC status on demand
            Serial.println("--- LANC status ---");
            Serial.printf("  lanc_zoom    : %s\n", _cfg.lanc_zoom       ? "ENABLED"  : "DISABLED");
            Serial.printf("  serial_init  : %s\n", _lanc_serial_init    ? "yes"      : "no");
            Serial.printf("  zoom_invert  : %s\n", _cfg.zoom_invert     ? "yes"      : "no");
            Serial.printf("  connected    : %s\n", _lanc_connected ? "YES" : "NO");
            Serial.printf("  current_speed: %d\n", (int)_lanc_speed);
            Serial.println("  cmds: 'l'=toggle LANC  's'=status  'z'=zoom in  'x'=zoom out  'c'=stop");
            Serial.println("-------------------");
        } else if (cmd == 'z' || cmd == 'x' || cmd == 'c') {
            // Direct zoom test — bypasses jog pipeline so you can verify the
            // camera responds to commands without needing the ESP32 connected.
            if (!_cfg.lanc_zoom) {
                Serial.println("[LANC] zoom test ignored — LANC not enabled (press 'l' first)");
            } else if (!_lanc_connected) {
                Serial.println("[LANC] zoom test ignored — camera not connected yet");
            } else {
                int8_t test_spd = (cmd == 'z') ? 7 : (cmd == 'x') ? -7 : 0;
                _lanc_speed = test_spd;
                lanc_send_zoom(test_spd);
                if (test_spd != 0) _lanc_jog_last_ms = millis();
                Serial.printf("[LANC] zoom test: speed=%d (%s)\n",
                              test_spd,
                              cmd == 'z' ? "IN" : cmd == 'x' ? "OUT" : "STOP");
            }
        } else if (cmd == 'l' || cmd == 'L') {
            _cfg.lanc_zoom = !_cfg.lanc_zoom;
            Serial.printf("[LANC] Toggled → %s\n",
                          _cfg.lanc_zoom ? "ENABLED" : "DISABLED");
            if (_cfg.lanc_zoom) {
                lanc_ensure_init();
                Serial.println("[LANC] Listening on Serial7 — waiting for camera...");
            } else {
                // Stop any running zoom before disabling
                if (_lanc_speed != 0) {
                    _lanc_speed = 0;
                    lanc_send_zoom(0);
                }
                Serial.println("[LANC] Disabled — Serial7 still open but service paused");
            }
        } else {
            mount.printDriverDiagnostics();
        }
    }
}
