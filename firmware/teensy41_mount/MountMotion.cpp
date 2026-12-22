/*
 * MountMotion.cpp — Teensy 4.1 implementation
 *
 * Pin assignments — Teensy 4.1 PCB:
 *
 *   Axis    | STEP | DIR | DIAG | Serial | TX  | RX
 *   --------|------|-----|------|--------|-----|----
 *   PAN     |  23  |  22 |   3  |   5    |  20 |  21
 *   TILT    |  19  |  18 |   9  |   4    |  17 |  16
 *   SLIDER  |  41  |  40 |  13  |   3    |  14 |  15
 *   ZOOM    |  39  |  38 |  33  |   8    |  35 |  34
 *
 *   Note: pin 13 is also the Teensy onboard LED; used as DIAG input here.
 *
 * Reserved pins:
 *   24, 25 — Serial6 TX/RX  (ESP32 comms)
 *   28, 29 — Serial7 RX/TX  (LANC zoom)
 *
 * Each TMC2209 has its own dedicated bidirectional serial port (TX + RX).
 * All drivers use UART address 0 (MS1=GND, MS2=GND on every board).
 * Wiring per driver:  TX ─ 1kΩ ─ PDN_UART ← RX
 *
 * DIAG pin — hardware StallGuard output (push-pull):
 *   TMC2209 drives DIAG HIGH when SG_RESULT <= SGTHRS × 2 (stall).  That is
 *   StallGuard4, which works in StealthChop — the mode limit finding runs in;
 *   this used to say SpreadCycle, where the TMC2209 has no stall detection.
 *   SG_RESULT FALLS as the load rises, so a HIGHER SGTHRS trips at a LIGHTER
 *   load: a higher threshold is MORE sensitive.
 *   LOW during normal operation, HIGH on stall.
 *
 * Microstep settings (configured over UART by TMCStepper — MS1/MS2 set address only):
 *
 *   Axis    | Motor  | Gear / belt          | Microsteps | Resolution
 *   --------|--------|----------------------|------------|----------------------------
 *   PAN     | 0.9°   | 270t / 36t  = 7.5:1  |    256     | ≈ 1.69 arcsec / step
 *   TILT    | 0.9°   | 120t / 16t  = 7.5:1  |    256     | ≈ 1.69 arcsec / step
 *   SLIDER  | 1.8°   | GT2 20t = 40 mm/rev  |     32     | 6.25 µm / step
 *   ZOOM    | 1.8°   | direct               |     32     | zoom
 *
 *   This table is DESCRIPTION, not definition — the numbers live in the DRIVE
 *   GEOMETRY block at the top of MountMotion.h and everything derives from the
 *   tooth counts there.  It had drifted: it claimed 9:1 on PAN and 8:1 on TILT
 *   where the code used 7.5:1 for both (which the tooth counts confirm), and
 *   256 microsteps on ZOOM where the code used 32.  Three wrong numbers in a
 *   table nobody could act on, because none of them was what ran.
 *
 *   Note: TMC2209 has hardware 256-step MicroPlyer interpolation.  At 256 commanded
 *   microsteps the step/dir interface aligns with the internal interpolation, giving
 *   the smoothest possible motion with no additional latency.
 *   Lower microsteps on SLIDER retain more torque for the heavy mount carriage.
 */

#include "MountMotion.h"

// Static ISR flag — set by DIAG rising-edge interrupt, cleared before each move
volatile bool MountMotion::_stall_isr_fired = false;

// ---------------------------------------------------------------------------
// Pin map — Teensy 4.1 PCB
// ---------------------------------------------------------------------------

static constexpr uint8_t PIN_STEP[4] = { 23, 19, 41, 39 };  // PAN, TILT, SLIDER, ZOOM
static constexpr uint8_t PIN_DIR[4]  = { 22, 18, 40, 38 };
static constexpr uint8_t PIN_DIAG[4] = {  3,  9, 13, 33 };  // DIAG1 from each TMC2209

// ---------------------------------------------------------------------------
// TMC2209 UART — one dedicated bidirectional serial port per driver
//
//   Axis    | Serial | TX  | RX  | DIAG
//   --------|--------|-----|-----|-----
//   PAN     |   5    |  20 |  21 |   3
//   TILT    |   4    |  17 |  16 |   9
//   SLIDER  |   3    |  14 |  15 |  13
//   ZOOM    |   8    |  35 |  34 |  33
//
//   All drivers at address 0 (MS1=GND, MS2=GND — no addressing needed).
//   Bidirectional: register readback (DRV_STATUS, StallGuard) fully available.
// ---------------------------------------------------------------------------

static HardwareSerial* const TMC_SERIAL[4] = { &Serial5, &Serial4, &Serial3, &Serial8 };
static constexpr uint32_t TMC_BAUD = 115200;

// Microstep resolution per axis  { PAN, TILT, SLIDER, ZOOM }
// From the header, so the microstep counts and the step sizes derived from
// them cannot drift apart.
static constexpr uint16_t MICROSTEPS[4] = { MICROSTEPS_PAN, MICROSTEPS_TILT,
                                           MICROSTEPS_SLIDER, MICROSTEPS_ZOOM };

// Default run current (mA)
static constexpr uint16_t DEFAULT_CURRENT_MA[4] = { 1300, 1300, 3000, 1300 };


// Limit find speed (steps/sec) and back-off after stall (steps)
// NOTE: StallGuard on TMC2209 requires ~20 RPM minimum to produce reliable SG_RESULT.
// Both SLIDER and ZOOM are now 32 µsteps:
//   6000 steps/s ÷ (32 µstep × 200 steps/rev) × 60 ≈ 56 RPM  ✓
// 4000 steps/s = 25 mm/s, and 4000 / (32 µstep × 200 steps/rev) × 60 = 38 RPM,
// comfortably above the ~20 RPM StallGuard needs for a usable SG_RESULT.
// It was 6000 (37.5 mm/s, 56 RPM).  Easing it is what lets the acceleration
// come down without lengthening the settle guard — see LIMIT_FIND_ACCEL.
static constexpr uint32_t LIMIT_FIND_SPEED       = 4000;   // steps/s — slider (the zoom's is below)
// 3200 steps/s² = 20 mm/s² at 160 steps/mm.
//
// This was 150000 (938 mm/s²) and the slider buzzed without moving — a torque
// stall at the start of the ramp, not a StallGuard misread.  It then became
// 6400 (40 mm/s²), defended as "the one figure the hardware has demonstrated it
// can do under this load, every day, on preset 4".
//
// That reasoning was sound and its premise has since gone: the rail is tilted
// now, so the load it referred to no longer exists.  Starting UPHILL from a dead
// stop with the current scaled to 75% is a different demand from starting level,
// and the slider judders and fails to move — two of three limit finds on
// 2026-08-24 halted that way.  20 mm/s² is what the axis is observed to start
// cleanly from on the incline.
//
// LIMIT_FIND_SPEED came down with it, and that pairing is the point.  Halving
// the acceleration alone would have stretched the ramp from 0.94 s to 1.88 s,
// and the settle guard has to outlast the ramp — so the window in which a stall
// cannot be detected would have grown from 42 mm of travel to 55 mm.  Easing the
// speed to 25 mm/s keeps the ramp at 1.25 s, lets the settle guard stay where it
// is, and shrinks that blind window to 24 mm.  Slower, gentler, AND less of the
// rail travelled blind.
static constexpr uint32_t LIMIT_FIND_ACCEL       = 3200;   // steps/s² — ramp = 4000/3200 = 1.25 s
static constexpr int32_t  LIMIT_BACK_OFF[4]      = { 0, 0, 300, 300 };

// How often a move to a position is set off again from a standstill before it is
// given up.  Once is ordinary: an axis that has to come to rest first, because it
// was going the other way.  More than that, something else stopped it.
static constexpr uint8_t GLIDE_MAX_STARTS = 3;

// How near its aim (steps) the swing before a look-at move has to be for the
// slider to set off: 0.02 degrees, which the tracker closes without being seen.
static constexpr int32_t PRE_AIM_STEPS = 50;

// Per-axis safety margin (steps) held back from the FAR limit.  The near end
// is position 0 — the home stall itself — so only the far end takes this.
//
// SLIDER — 30 mm, and the reason is worth writing down.  The rail is tilted,
// which needed more motor current and a less twitchy StallGuard threshold to
// stop the carriage stalling part-way along a move.  A less sensitive stall
// detector notices the end stop LATER, so by the time limit-find records the
// far end the carriage has already run into it: the recorded position is not
// where the travel safely ends, it is somewhere inside the stop.  Every later
// goto to that limit then drives back to the same place and grinds.
//
// Pulling the usable end back costs that much travel at each end and means a
// move to a limit stops short of the stop rather than against it.  It is a
// workaround for late detection rather than a fix for it — the honest fix is a
// stall threshold that trips at the stop with the current the tilt demands, or
// a physical switch, either of which would let this go back to a millimetre or
// two.
//
// MEASURED, 2026-09-01: it is already down to a millimetre or two, and 30 mm
// was carrying about 28 mm of slack.  With the margin set to 10 the carriage
// parks 10 mm clear of BOTH stops, so the whole 11.9 mm inset (10 + the 1.9 mm
// back-off) is arriving at the stop with about 1.9 mm to spare — late detection
// is costing under 2 mm, not the tens this number implies.
//
// The likely reason is that 30 was chosen when the find ran at 6000 steps/s.
// LIMIT_FIND_SPEED came down to 4000 afterwards, for the tilt, and the distance
// between first contact and the StallGuard trip scales with it.  Nobody
// re-measured the margin when the speed changed, which is how a workaround
// outlives its cause.
//
// The default is left at 30 because it is per-mount and five mounts need not
// agree; a rig that has been checked can set its own.
//
// Expressed in mm and converted here, so it survives a pulley change: the
// tooth counts in MountMotion.h drive the conversion.
//
// The SLIDER entry is now only the DEFAULT and the compile-time sanity check:
// the rail's margin is a per-mount setting (_slider_end_margin_mm, see
// _updateLimitFind) so it can be tuned without a Teensy flash. The number lives
// in shared/protocol.h, once, because a second copy of it here would be free to
// drift from the one the app and the EEPROM default use.
// ZOOM — tune independently; set 0 if the zoom has no physical runout concern.
static constexpr int32_t  LIMIT_SAFETY_MARGIN[4] = {
    0, 0,
    (int32_t)(SLIDER_END_MARGIN_MM_DEFAULT / NOMINAL_SLIDER_MM_PER_STEP),
    100
};
static_assert(LIMIT_SAFETY_MARGIN[AXIS_SLIDER] > LIMIT_BACK_OFF[AXIS_SLIDER],
              "the slider safety margin should exceed the jog back-off, or the "
              "soft limit a jog respects sits further out than the goto limit");
static constexpr uint32_t LIMIT_FIND_TIMEOUT_MS  = 2000000;
// Ignore stall for this many ms after a new move starts (MUST exceed the ramp
// time).  These two are one setting in two numbers: StallGuard cannot be trusted
// while the axis is still accelerating, so the guard has to outlast the ramp.
//
// It was 300 ms against a 0.04 s ramp.  Lowering the acceleration to something
// the motor can actually deliver stretches that ramp to 0.94 s, so 300 ms would
// have expired mid-ramp and traded a real stall for a false one — a worse fault,
// because it looks like a working home that stops in the wrong place.
static constexpr uint32_t LIMIT_STALL_SETTLE_MS  = 1600;

// The zoom's own limit find.  The comment that stood here called these aliases
// of the slider's numbers, which they never were.
//
// SPEED — 3200 steps/s at 32 µsteps is half a motor turn a second, 30 RPM.  It
// was 1600, 15 RPM: below the ~20 RPM this file gives as StallGuard's floor
// (see LIMIT_FIND_SPEED, which the slider runs at 38).  Down there SG_RESULT
// has so little room between a ring that is turning and one that has hit its
// stop that no single threshold separates them — and "it either stops too
// soon or hits the end of travel and keeps going" (2026-11-09) is what that
// looks like from outside.  The threshold that worked at 1600 will not be
// right at 3200: SG_RESULT scales with speed, so re-tune after this flash.
//
// SETTLE — halved as the speed doubled, 600 -> 300 ms, so the travel during
// which a stall cannot be seen does not grow: about 0.13 of a motor turn now,
// against 0.15 before.  The same trade the slider is held to;
// test_limit_find_ramp.py checks both.  300 ms is still over four times the
// 64 ms ramp.
static constexpr uint32_t LIMIT_FIND_SPEED_ZOOM      = 3200;
static constexpr uint32_t LIMIT_FIND_ACCEL_ZOOM      = 50000;
static constexpr uint32_t LIMIT_STALL_SETTLE_ZOOM_MS = 300;

// The furthest one leg of a limit find may travel without seeing a stall, in
// motor turns (0 = no cap).  Past it the find stops and reports that it found
// no end, instead of grinding on.
//
// The zoom's only backstop was LIMIT_FIND_TIMEOUT_MS — 33 minutes — so a
// threshold that missed the lens's stop left the motor pushing against it
// until somebody pressed Stop.  Six turns is generous for a lens ring: a
// 90-degree ring through a 5:1 gear, for example, is about a turn and a
// quarter.  A lens that genuinely needs more fails the find with a message
// saying so, which is better than recording an end that is not there.
//
// The slider keeps no cap.  Its travel is the rail, and its stall detection
// has never been the problem this answers.
static constexpr float LIMIT_FIND_MAX_TURNS[4] = { 0.0f, 0.0f, 0.0f, 6.0f };

// Microsteps in one motor turn, for the axes that find limits (both 1.8°).
static inline float lfUStepsPerTurn(Axis axis) {
    return MICROSTEPS[(int)axis] * (360.0f / MOTOR_DEG_PER_STEP_SZ);
}

// The readout's "no sample" goes on the wire as it is.
static_assert(SG_READOUT_NONE == LIMIT_SG_NONE,
              "sg_readout.h and protocol.h must agree on what 'no sample' is");

// The settle guard must outlast the acceleration ramp, on BOTH axes.  That was
// written in a comment and held by hand, and a comment does not fail the build:
// lower the acceleration without raising the settle and StallGuard starts
// watching while the axis is still accelerating, where its reading means
// nothing.  The result is a home that stops early and looks like it worked.
//
//   settle_s > speed / accel   rearranged to stay in integers:
static_assert(LIMIT_STALL_SETTLE_MS * (uint64_t)LIMIT_FIND_ACCEL
                  > 1000ULL * LIMIT_FIND_SPEED,
              "LIMIT_STALL_SETTLE_MS must exceed the slider ramp time "
              "(LIMIT_FIND_SPEED / LIMIT_FIND_ACCEL)");
static_assert(LIMIT_STALL_SETTLE_ZOOM_MS * (uint64_t)LIMIT_FIND_ACCEL_ZOOM
                  > 1000ULL * LIMIT_FIND_SPEED_ZOOM,
              "LIMIT_STALL_SETTLE_ZOOM_MS must exceed the zoom ramp time "
              "(LIMIT_FIND_SPEED_ZOOM / LIMIT_FIND_ACCEL_ZOOM)");

// ── Per-axis limit-find tuning ───────────────────────────────────────────────
//
// LIMIT_FIND_CURRENT_SCALE
//   Fraction of DEFAULT_CURRENT_MA used during limit finding.
//   Lower current → lighter apparent load → higher SG_RESULT during travel →
//   wider useful SGTHRS range.  The zoom finds at 90 % of its 1300 mA run
//   current, 1170 mA.  (This said 1800 mA cut to 30 %, 540 mA — neither number
//   was what ran.)
static constexpr float LIMIT_FIND_CURRENT_SCALE[4] = { 0.75f, 0.75f, 0.75f, 0.9f };

// SGTHRS_DIVISOR
//   Divides the user-facing threshold (0-255) before writing to the SGTHRS
//   register, remapping the full UI range to the axis's effective chip range.
//   The chip calls a stall when SG_RESULT <= 2 x SGTHRS, so a HIGHER number is
//   MORE sensitive.
//
//   Slider: SG_RESULT spans 0-500+ during motion → chip range 0-255 usable → divisor 1.
//   Zoom:   divisor 5, and _applyStallThreshold() rounds, so the threshold
//           only changes in steps of 5 — 78 to 82 all give the chip 16:
//             user   80 → chip 16 → stall at SG <=  32   (the default)
//             user  250 → chip 50 → stall at SG <= 100   (most sensitive)
//           This used to describe a divisor of 25 at 540 mA; neither was true.
//   Tune SGTHRS_DIVISOR[3] if the effective chip range turns out wider or narrower.
static constexpr uint8_t SGTHRS_DIVISOR[4] = { 1, 1, 1, 5 };

// STALL_TILT_COMP
//   A tilted rail loads the slider motor differently in each direction: going
//   up it carries the carriage AND its weight down the slope, coming down that
//   weight helps.  StallGuard measures load, so one threshold cannot serve both
//   legs of a limit find — set it for the climb and the descent detects the
//   stop late (the carriage is into it before DIAG fires); set it for the
//   descent and the climb trips on the gradient alone, part-way along the rail.
//
//   SG_RESULT falls as load rises and DIAG fires when SG_RESULT < SGTHRS x 2,
//   so a HIGHER SGTHRS trips at LOWER load.  Climbing therefore wants a lower
//   threshold, descending a higher one.  The gravity component along the rail
//   goes as sin(tilt), so that is what scales it.
//
//   This is the fraction of the threshold shifted at sin(tilt) = 1 (a vertical
//   rail).  0.6 at 21 degrees works out at +/-21%: a threshold of 80 becomes 63
//   climbing and 97 descending.
//
//   TO TUNE: watch the [LimitFind] SG= prints on USB serial for both legs.  The
//   idle SG_RESULT differs between them by roughly the gravity load; this wants
//   to be large enough that each leg's threshold sits the same distance below
//   its own idle reading.  Too small and the descent still detects late; too
//   large and the climb false-trips.
static constexpr float STALL_TILT_COMP = 0.6f;

// Jog watchdog: stop an axis if no JOG packet for it arrives within this window.
// PC/web app sends at 20 Hz (50 ms); allow 10 misses before declaring lost.
static constexpr uint32_t JOG_WATCHDOG_MS = 500;

// Deceleration uses this fraction of the preset acceleration so stops feel smooth.
// 0.5 → stop time is 2× longer than the acceleration ramp-up.
static constexpr float JOG_STOP_ACCEL_SCALE = 1.0f; //0.8f;

// Joystick expo curve — RC-style weighted blend of linear and cubic responses.
// Applied to the normalised stick deflection (0–1) before setting motor speed.
//
// Formula:  output = (1 - strength) × x  +  strength × x³
//
// This is mathematically guaranteed to return exactly 1.0 at full deflection
// (x=1) regardless of the strength value — full stick always means full speed.
//
//   0.0 = linear    (no expo)
//   0.5 = mild      — 50% stick → 31% speed
//   0.7 = moderate  — 50% stick → 24% speed  (default, good for live production)
//   1.0 = cubic     — 50% stick → 12.5% speed (very pronounced)
static constexpr float JOG_EXPO_STRENGTH = 0.7f;

// ---------------------------------------------------------------------------
// Physical unit conversion constants
//
//   PAN/TILT  presets stored as deg/sec  and deg/sec²
//   SLIDER    presets stored as mm/sec   and mm/sec²
//   ZOOM      presets stored as deg/sec  and deg/sec²  (direct-drive assumption)
// ---------------------------------------------------------------------------
// All of these now come from the DRIVE GEOMETRY block at the top of
// MountMotion.h, derived from the tooth counts.  They were second copies of the
// same finished ratios that block also computes, so a pulley change had to be
// made twice and a mount could end up moving at one scale while reporting its
// position at another.  Change the teeth in the header; this file follows.

// Convert physical speed to µsteps/sec (or µsteps/sec² for acceleration).
// axis  0=PAN, 1=TILT → speed in deg/sec
// axis  2=SLIDER       → speed in mm/sec
// axis  3=ZOOM         → speed in deg/sec
static float physToUSteps(int axis, float speed) {
    switch (axis) {
        case AXIS_PAN:
            return speed * MICROSTEPS[AXIS_PAN]  * GEAR_RATIO_PAN  / MOTOR_DEG_PER_STEP_PT;
        case AXIS_TILT:
            return speed * MICROSTEPS[AXIS_TILT] * GEAR_RATIO_TILT / MOTOR_DEG_PER_STEP_PT;
        case AXIS_SLIDER:
            return speed * MICROSTEPS[axis] * SLIDER_FULL_STEPS_PER_REV / SLIDER_MM_PER_REV;
        case AXIS_ZOOM:
            return speed * MICROSTEPS[axis] * GEAR_RATIO_ZOOM / MOTOR_DEG_PER_STEP_SZ;
        default:
            return speed;
    }
}

// Apply expo curve to a normalised joystick deflection (0.0–1.0).
// Uses the RC-style blend formula — guaranteed to return exactly 1.0 at x=1.0.
static inline float jogExpo(float x) {
    if (x <= 0.0f) return 0.0f;
    if (x >= 1.0f) return 1.0f;
    return (1.0f - JOG_EXPO_STRENGTH) * x
         + JOG_EXPO_STRENGTH * x * x * x;
}

// Default speed presets — values are in PHYSICAL UNITS:
//   PT  : deg/sec,  deg/sec²
//   SL  : mm/sec,   mm/sec²
//   ZM  : deg/sec,  deg/sec²   (zoom motor turns a focus ring)
// Index 0 unused (presets are 1-4).
// Ramp times (speed / accel):
//   Preset 1: 0.10 s   Preset 2: 0.10 s   Preset 3: 0.25 s   Preset 4: 0.50 s
static const SpeedPreset DEFAULT_PT_PRESETS[5] = {
    {0,0}, {1, 1}, {5, 5}, {10, 10}, {15, 15}
};
static const SpeedPreset DEFAULT_SL_PRESETS[5] = {
    {0,0}, {1, 1}, {10, 10}, {20, 20}, {40, 40}
};
static const SpeedPreset DEFAULT_ZM_PRESET = {40, 40};

// ---------------------------------------------------------------------------
// Constructor
// ---------------------------------------------------------------------------

MountMotion::MountMotion()
    : _stepper{nullptr, nullptr, nullptr, nullptr}
    , _tmc{nullptr, nullptr, nullptr, nullptr}
    , _state(STATE_IDLE)
    , _flags(0)
    , _pan_invert(false)
    , _tilt_invert(false)
    , _slider_invert(false)
    , _zoom_invert(false)
    , _has_slider(true)
    , _lf_state(LimitFindState::IDLE)
    , _lf_axis(AXIS_SLIDER)
    , _lf_cb(nullptr)
    , _lf_min(0)
    , _lf_max(0)
    , _homing_only(false)
    // v2 look-at
    , _la_subject_x(0.0f), _la_subject_y(0.0f), _la_subject_z(2000.0f)
    // startLookAtMove() sets these.  At 0 until then, a manual slide with a
    // subject selected did not follow it before the first look-at move.
    , _la_max_steps_s{AXIS_MAX_STEPS_S, AXIS_MAX_STEPS_S}
    , _la_last_update_ms(0)
    , _la_subject_id(0xFF)
    // v2 calibration
    , _pan_deg_per_step(NOMINAL_PAN_DEG_PER_STEP)
    , _tilt_deg_per_step(NOMINAL_TILT_DEG_PER_STEP)
    , _slider_mm_per_step(NOMINAL_SLIDER_MM_PER_STEP)
    // v2 session reference
    , _pan_ref_deg(0.0f), _tilt_ref_deg(0.0f), _ref_set(false)
{
    for (int i = 0; i < 4; i++) {
        _position[i]          = 0;
        _min_limit[i]         = 0;
        _max_limit[i]         = 0;
        _limits_set[i]        = false;
        _stall_threshold[i]   = DEFAULT_STALL_THRESHOLD[i];
    }
    memcpy(_pt_presets, DEFAULT_PT_PRESETS, sizeof(_pt_presets));
    memcpy(_sl_presets, DEFAULT_SL_PRESETS, sizeof(_sl_presets));
    _zoom_preset = DEFAULT_ZM_PRESET;
    // Default: has slider — reflected in flags from the start
    _flags = FLAG_HAS_SLIDER;
}

// ---------------------------------------------------------------------------
// begin()
// ---------------------------------------------------------------------------

void MountMotion::begin() {
    // Initialise TeensyStep4 timer system
    TS4::begin();

    // Allocate steppers with their pin assignments and add to group
    for (int i = 0; i < 4; i++) {
        _stepper[i] = new TS4::Stepper(PIN_STEP[i], PIN_DIR[i]);
        const SpeedPreset &sp = (i < 2) ? _pt_presets[2]
                                        : (i == 2) ? _sl_presets[2]
                                        : _zoom_preset;
        _stepper[i]->setAcceleration((uint32_t)physToUSteps(i, sp.acceleration));
        _stepper[i]->setMaxSpeed(    (uint32_t)physToUSteps(i, sp.max_speed));
        _group.add(*_stepper[i]);
    }

    // TMC2209 DIAG is a push-pull output: LOW during normal operation, HIGH on stall.
    for (int i = 0; i < 4; i++) {
        pinMode(PIN_DIAG[i], INPUT);
    }

    // Initialise each TMC2209 on its own bidirectional serial port.
    // All drivers at address 0 (MS1=GND, MS2=GND).
    // RS = 0.11 ohm (standard TMC2209 sense resistor).
    for (int i = 0; i < 4; i++) {
        TMC_SERIAL[i]->begin(TMC_BAUD);
        _tmc[i] = new TMC2209Stepper(TMC_SERIAL[i], 0.11f, 0);
    }

    for (int i = 0; i < 4; i++) {
        _tmc[i]->begin();
        _tmc[i]->toff(5);
        _tmc[i]->en_spreadCycle(false);      // StealthChop for smooth/silent motion
        _tmc[i]->rms_current(DEFAULT_CURRENT_MA[i]);
        _tmc[i]->pwm_autoscale(true);
        _tmc[i]->SGTHRS(DEFAULT_STALL_THRESHOLD[i]);

        // TMC2209 DIAG pin is push-pull and goes HIGH automatically when
        // SG_RESULT < SGTHRS × 2 (stall) while SpreadCycle is active.
        // No extra register write is needed — SGTHRS above is sufficient.

        // These three registers are critical: if any one is missed (marginal solder
        // joint / intermittent UART connection), the driver falls back to its MS1/MS2
        // hardware microstep default (as low as 2-8 µsteps) and runs 32-128× too fast.
        // Send each one 3 times with a short delay so a single glitch cannot corrupt all.
        for (int attempt = 0; attempt < 3; attempt++) {
            _tmc[i]->pdn_disable(true);       // enable UART control (not PDN pin)
            delay(2);
            _tmc[i]->mstep_reg_select(true);  // use MRES register, not MS1/MS2 pins
            delay(2);
            _tmc[i]->microsteps(MICROSTEPS[i]);
            delay(2);
        }

        Serial.printf("TMC axis %d: Serial%d microsteps=%u current=%umA DIAG=%d\n",
                      i, (int[]){5,4,3,8}[i], MICROSTEPS[i], DEFAULT_CURRENT_MA[i],
                      (int)PIN_DIAG[i]);
    }
}

// ---------------------------------------------------------------------------
// update() — call every loop()
// ---------------------------------------------------------------------------

void MountMotion::update() {
    // Sync positions from TeensyStep4
    for (int i = 0; i < 4; i++) {
        _position[i] = _stepper[i]->getPosition();
        _stepper[i]->cleanupTimer();
    }
    _laRetireOldBlend(millis());   // before its stamps can age into the clock wrap

    // Periodically re-send the critical TMC2209 UART registers.
    // A motor-load brownout can reset the driver, losing pdn_disable /
    // mstep_reg_select / microsteps and causing the motor to suddenly run
    // at the MS1/MS2 hardware-default microstep rate (up to 128× too fast).
    // Re-sending every 2 s means a reset is corrected within one interval.
    // UART writes are independent of STEP/DIR — safe to send during motion.
    uint32_t now = millis();
    if (now - _tmc_refresh_ms >= 2000) {
        _tmc_refresh_ms = now;
        for (int i = 0; i < 4; i++) {
            _tmc[i]->pdn_disable(true);
            _tmc[i]->mstep_reg_select(true);
            _tmc[i]->microsteps(MICROSTEPS[i]);
        }
    }

    if (_state == STATE_FINDING_LIMITS) {
        _updateLimitFind();      // nothing else moves while it runs
        return;
    }

    // In every other state, and so for whatever is moving:
    _watchSticks();
    _guardEnds();
    _watchGlides();

    if (_state == STATE_LOOK_AT_PRE_AIM) _updatePreAim();

    if (_state == STATE_LOOK_AT_MOVE) _updateLookAt();
    else if (_tracking())             _updateLookAt(false);
    if (!_tracking()) _stopTracker();

    // Over once everything has come to rest and nobody is holding a stick.  Not
    // while the head is still to turn to another subject: that eases in, so it
    // begins by standing still.
    if (_state == STATE_MOVING_TO_POS && !_gliding())
        _state = _sticksHeld() ? STATE_JOGGING : STATE_IDLE;
    if (_state == STATE_JOGGING && !_sticksHeld() && !isMoving() &&
        !(_tracking() && _laBlendPhase() < 1.0f))
        _state = STATE_IDLE;
}

// ---------------------------------------------------------------------------
// Who moves an axis
// ---------------------------------------------------------------------------
//
// Four things can, one at a time on each axis:
//
//   a move to a position   _send(), the library's glideTo().  It ends by
//                          itself, standing still exactly on its target: every
//                          step of it is decided in the step interrupt.
//   a stick                _jogAxis(), a rotation.  It ends when the stick is
//                          let go, when its packets stop (_watchSticks) or at
//                          the end of the travel (_guardEnds).
//   the look-at tracker    _driveTowardTarget(), a rotation steered every
//                          20 ms.  It ends when there is nothing left to track
//                          (_stopTracker, from update()).
//   a limit find           its own moves; nothing else runs while it does.
//
// The newest command has the axis, and takes it over at the speed it has.
//
// _state says what the mount is doing.  Nothing depends on it to STOP an axis,
// and that is the point.  A move to a position used to be a rotation too, which
// only STATE_MOVING_TO_POS steered and stopped, so whatever changed the state
// left axes turning with nobody to stop them: a zoom nudge on 2026-08-19 (a 10
// degree pan nudge ran 59 degrees and was still going 4.5 s later), and in
// December a person picked for tracking during a recall, which ran the slider
// past both its limits.

// An axis's speed and acceleration at the dials' settings.  The zoom has one.
const SpeedPreset &MountMotion::_presetOf(int i, uint8_t pt_preset,
                                          uint8_t sl_preset) const {
    if (i == AXIS_ZOOM) return _zoom_preset;
    return (i == AXIS_SLIDER) ? _sl_presets[constrain(sl_preset, 1, 4)]
                              : _pt_presets[constrain(pt_preset, 1, 4)];
}

// Whoever had the axis no longer has it.  The motor hears nothing of this: its
// next command takes it on from the speed it has.
void MountMotion::_takeAxis(int i) {
    _glide[i].stage = Glide::NONE;
    _jog_vel[i]     = 0;
    _jog_dir[i]     = 0;
    _la_driving[i]  = false;
}

// At the end of its travel in direction `dir`, or within `margin` steps of it.
bool MountMotion::_atEnd(int i, int dir, int32_t margin) const {
    if (!_limits_set[i] || dir == 0) return false;
    const int32_t pos = _stepper[i]->getPosition();
    return dir > 0 ? pos >= _max_limit[i] - margin : pos <= _min_limit[i] + margin;
}

// ---------------------------------------------------------------------------
// jog() / jogPanTilt() / jogSliderZoom()  — the sticks
// ---------------------------------------------------------------------------
// One set of rules for all three.  They differ only in the axes their sender
// has sticks for: the joystick has all four; CV tracking has pan and tilt, and
// the operator then has the other two.  What a sender has no stick for is left
// to whoever moves it.

void MountMotion::jog(int16_t pan, int16_t tilt, int16_t slider, int16_t zoom,
                      uint8_t pt_preset, uint8_t sz_preset) {
    const int16_t stick[4] = { pan, tilt, slider, zoom };
    _jogAxes(0x0F, stick, pt_preset, sz_preset);
}

void MountMotion::jogPanTilt(int16_t pan, int16_t tilt, uint8_t pt_preset) {
    const int16_t stick[4] = { pan, tilt, 0, 0 };
    _jogAxes(0x03, stick, pt_preset, pt_preset);
}

void MountMotion::jogSliderZoom(int16_t slider, int16_t zoom, uint8_t sz_preset) {
    const int16_t stick[4] = { 0, 0, slider, zoom };
    _jogAxes(0x0C, stick, sz_preset, sz_preset);
}

// What a stick asks for: nothing, if it comes to less than a step a second.  The
// senders count from 0 at the edge of the dead zone, so a stick just leaving it
// sends such values: anything under 2 % at a slider preset of 1 mm/s.  Taken for
// a push, one stopped dead whatever the axis was doing: a recall at 40 mm/s.
int16_t MountMotion::_asked(int i, int16_t stick, uint8_t preset) const {
    const float most = physToUSteps(i, _presetOf(i, preset, preset).max_speed);
    return most * jogExpo(fabsf((float)stick) / 1000.0f) < 1.0f ? 0 : stick;
}

void MountMotion::_jogAxes(uint8_t mask, const int16_t sent[4],
                           uint8_t pt_preset, uint8_t sz_preset) {
    if (_state == STATE_FINDING_LIMITS) return;
    if (!_has_slider) mask &= ~(1u << AXIS_SLIDER);

    pt_preset = constrain(pt_preset, 1, 4);
    sz_preset = constrain(sz_preset, 1, 4);
    int16_t stick[4];
    for (int i = 0; i < 4; i++)
        stick[i] = _asked(i, sent[i], i < AXIS_SLIDER ? pt_preset : sz_preset);

    const bool head = (mask & 0x03) && (stick[AXIS_PAN] != 0 || stick[AXIS_TILT] != 0);
    const bool rail = (mask & (1u << AXIS_SLIDER)) && stick[AXIS_SLIDER] != 0;

    if (_state == STATE_LOOK_AT_MOVE || _state == STATE_LOOK_AT_PRE_AIM) {
        // The slider is the move's and the zoom is free.  Taking pan or tilt
        // means "aim somewhere else", as everywhere: the subject is dropped,
        // the head is the operator's, and the rail carries on to its end.  A
        // centred stick asks for nothing while there is a subject, and is the
        // operator letting go of the head once there is none.
        //
        // The state stays: it is what notices the slider arriving, and a
        // subject chosen again on the way picks the tracking straight back up.
        mask &= ~(1u << AXIS_SLIDER);
        if (head) clearLaSubject();
        else if (_la_subject_id != 0xFF) mask &= ~0x03;
    } else if (_state == STATE_MOVING_TO_POS && !head && !rail) {
        // On its way to a position: the zoom alone can be taken over, and the
        // rest of the move finishes.  A jog of nothing at all changes nothing:
        // it is also how a speed preset is announced, and every screen's safety
        // stop.
        mask &= 1u << AXIS_ZOOM;
    } else {
        // Grabbing pan, tilt or the slider abandons a move.  Whatever the move
        // still has comes to rest; the axes under the stick are taken over below.
        if (_state == STATE_MOVING_TO_POS) _dropMove();
        if (head || rail || stick[AXIS_ZOOM] != 0) _state = STATE_JOGGING;
    }

    for (int i = 0; i < 4; i++)
        if (mask >> i & 1) _jogAxis(i, stick[i], i < AXIS_SLIDER ? pt_preset : sz_preset);
}

// One axis under a stick.  stick: -1000..1000 as it arrives, before the axis's
// orientation; 0 = let go.
void MountMotion::_jogAxis(int i, int16_t stick, uint8_t preset) {
    preset = constrain(preset, 1, 4);
    const int16_t vel     = _applyOrientation((Axis)i, stick);
    const int8_t  dir     = (vel > 0) - (vel < 0);
    const SpeedPreset &sp = _presetOf(i, preset, preset);
    const uint32_t accel  = (uint32_t)physToUSteps(i, sp.acceleration);
    _jog_ms[i] = millis();

    // Let go, or pushing on at the end of the travel.  The motor is not started
    // there for _guardEnds() to stop it again: at a step or two for every packet
    // a stick held against the end crept 5 mm past it in a minute.
    if (dir == 0 || _atEnd(i, dir, LIMIT_BACK_OFF[i])) {
        if (_jog_dir[i] != 0) {
            noInterrupts();
            _stepper[i]->setAcceleration((uint32_t)(accel * JOG_STOP_ACCEL_SCALE));
            _stepper[i]->stopAsync();
            interrupts();
            _jog_dir[i] = 0;
        }
        _jog_vel[i] = vel;
        return;
    }

    // Faster than its preset ever is: the dial has been turned down, or the stick
    // has taken the axis from a faster move.  It comes down to the preset within a
    // second, and has the preset's own rate from there.  With that rate all the
    // way, the dial turned from 4 to 1 left the slider running on for 39 s and 800
    // mm, whichever way the stick was pushed, and the pan for 112 degrees.
    const float speed = fabsf(_stepper[i]->getSpeed());
    const float most  = fmaxf(physToUSteps(i, sp.max_speed), _stepper[i]->startSpeed());
    const bool  fast  = speed > 1.05f * most;

    // Started for a new direction or preset, or if the motor stands (the expo
    // took its speed to nothing, or it was stopped at an end).  A reversal is
    // one command: the library slows the motor through zero and up again, with
    // none of the judder of a stop and a start.
    if (_jog_dir[i] != dir || _jog_preset[i] != preset || _jog_fast[i] != fast ||
        !_stepper[i]->isMoving) {
        _takeAxis(i);
        const float down = fast ? (speed - most) / PLAN_STOP_S : 0.0f;
        noInterrupts();
        _stepper[i]->setMaxSpeed(dir * (int32_t)physToUSteps(i, sp.max_speed));
        _stepper[i]->setAcceleration(max(accel, (uint32_t)down));
        _stepper[i]->rotateAsync();
        interrupts();
        _jog_dir[i]    = dir;
        _jog_preset[i] = preset;
        _jog_fast[i]   = fast;
        _rest_acc[i]   = (float)accel;
    }
    _jog_vel[i] = vel;
    _stepper[i]->overrideSpeed(jogExpo(fabsf((float)vel) / 1000.0f));
}

bool MountMotion::_sticksHeld() const {
    for (int i = 0; i < 4; i++)
        if (_jog_vel[i] != 0) return true;
    return false;
}

// A stick that is held is sent again every 50 ms.  When its packets stop, the
// sender or the link has gone, and the axis must not carry on without them.
//
// Each axis has its own clock, because the sticks have their own senders.  With
// one clock for all four, CV tracking's packets for pan and tilt kept a slider
// running whose own packets had stopped coming.
void MountMotion::_watchSticks() {
    for (int i = 0; i < 4; i++) {
        if (_jog_vel[i] == 0 && _jog_dir[i] == 0) continue;
        if (millis() - _jog_ms[i] <= JOG_WATCHDOG_MS) continue;
        Serial.printf("JOG watchdog: no packet — stopping axis %d\n", i);
        _jogAxis(i, 0, _jog_preset[i]);
    }
}

// Nothing runs on past the end of its travel, whoever moves it and in whatever
// state.  A stick stops LIMIT_BACK_OFF short.  A move to a position may use the
// travel to its end and is planned to stop there; for that this is a backstop.
//
// Judged by the way the motor is GOING, not the way the stick is pushed: thrown
// over just short of the end, the motor still runs on while it turns round, and
// from 40 mm/s that is 20 mm.
void MountMotion::_guardEnds() {
    bool pushing = false, at_min = false, at_max = false;
    for (int i = 0; i < 4; i++) {
        if (!_limits_set[i]) continue;

        const int push = (_jog_vel[i] > 0) - (_jog_vel[i] < 0);
        pushing = pushing || push != 0;
        if (_atEnd(i, push, LIMIT_BACK_OFF[i])) (push > 0 ? at_max : at_min) = true;

        const float speed = _stepper[i]->getSpeed();
        const int   going = (speed > 0.0f) - (speed < 0.0f);
        if (_atEnd(i, going, _jog_dir[i] != 0 ? LIMIT_BACK_OFF[i] : -1))
            _stepper[i]->emergencyStop();
    }
    // The flags say what a stick is up against, and keep saying it once it is
    // let go there.
    if (pushing) {
        if (at_min) _setFlag(FLAG_AT_MIN_LIMIT); else _clearFlag(FLAG_AT_MIN_LIMIT);
        if (at_max) _setFlag(FLAG_AT_MAX_LIMIT); else _clearFlag(FLAG_AT_MAX_LIMIT);
    }
}

// ---------------------------------------------------------------------------
// clearLaSubject()  — drop the subject, and let go of the axes with it
// ---------------------------------------------------------------------------
//
// This was an inline that cleared four fields, and that was not enough: the
// tracker turns pan and tilt with a rotation it re-commands every 20 ms.  The
// moment the subject went it stopped doing so, the last speed it had set stayed
// set, and both axes carried on turning at it.  On the rig that was the head
// wandering off the moment the joystick dropped the subject, which is the
// opposite of handing the axes over.
//
// It is still not stopped from here.  An axis the operator is taking goes over
// to the stick at the speed it has, and update() stops what nobody took.

void MountMotion::clearLaSubject() {
    bool had_subject = (_la_subject_id != 0xFF);
    _la_subject_id  = 0xFF;
    _la_blend_ms    = 0;
    _la_blend_brake = 0.0f;
    _la_blend_accel = 0.0f;
    _la_fix            = SubjectAimFix();   // nothing to aim at, nothing to correct
    _la_blend_from_fix = SubjectAimFix();
    // The swing to the subject before the slider sets off has nowhere to go now.
    if (had_subject && _state == STATE_LOOK_AT_PRE_AIM) _dropMove();
}

// Pan and tilt are being kept on the subject: during a look-at move, and during
// a manual slide with a subject selected.  There the operator owns the slider
// and the triangulation owns pan/tilt — the same split as a commanded look-at
// move, minus the arrival test, because there is no commanded destination to
// arrive at.  It requires pan/tilt to be idle: jogging either of those is the
// one thing that means "aim somewhere else", and it drops the subject.
//
// It takes a SLIDE to begin it, and then it lasts until the head has come to
// rest on the subject.  Being in STATE_JOGGING was enough once, and that is also
// a zoom on a parked mount.  A subject stays selected through a recall, so
// touching the zoom then swung the head off the recalled shot, to the subject.
bool MountMotion::_tracking() const {
    if (_la_subject_id == 0xFF) return false;
    if (_state == STATE_LOOK_AT_MOVE) return true;
    const bool sliding = _jog_vel[AXIS_SLIDER] != 0 || (movingMask() & (1u << AXIS_SLIDER));
    return _state == STATE_JOGGING && _look_at_mode && _ref_set &&
           _jog_vel[AXIS_PAN] == 0 && _jog_vel[AXIS_TILT] == 0 &&
           (sliding || _hasHead());
}

// The tracker has pan and tilt.
bool MountMotion::_hasHead() const {
    return _la_driving[AXIS_PAN] || _la_driving[AXIS_TILT];
}

// The tracker's rotation has no end of its own, so whatever ends the tracking
// has to end it: update() calls this on every pass that has nothing to track.
// Eased, like any other move given up: with the subject dropped in the middle of
// a turn it used to stop dead.
void MountMotion::_stopTracker() {
    for (int i = AXIS_PAN; i <= AXIS_TILT; i++) {
        if (!_la_driving[i]) continue;
        _rest_acc[i] = fmaxf(1.0f, physToUSteps(i, _pt_presets[_la_pt_preset].acceleration));
        _easeToRest(i);
    }
}

// ---------------------------------------------------------------------------
// _send()  — axes to positions, from whatever they are doing now
// ---------------------------------------------------------------------------
//
// mask: bit per axis (0 = pan).  target: physical (motor) steps, inside the
// limits.  together: land all at once; otherwise each at its own full preset.
//
// shared/move_plan.h works out how fast each axis goes, from where it is AND
// how fast it is moving; the library's glideTo() does the rest from the step
// interrupt.  So a recall that lands on a moving axis blends into it, one that
// lands on an axis going the other way brakes that axis first and brings it
// back, and a second recall gets the preset it was sent with.
//
// This was a loop in update() that steered a rotation towards the target with
// overrideSpeed().  It planned as if every axis stood still, and slowed an axis
// in proportion to what was left to go.  Hence, all seen in simulation on
// 2026-12-22: a slider caught at 40 mm/s by a recall to 30 mm behind it ran 107
// mm further before it turned; a pan of 10 degrees at preset 4 took 4.2 s, the
// last degree of it a crawl, where 1.6 s is all it needs; an axis with a few
// steps to go beside a long one could crawl for a minute or never arrive; and a
// move of a degree or two stopped dead from 3 degrees a second.

void MountMotion::_send(uint8_t mask, const int32_t target[4], uint8_t pt_preset,
                        uint8_t sl_preset, bool together) {
    AxisMove move[4];
    for (int i = 0; i < 4; i++) {
        move[i] = AxisMove();                 // nowhere to go: left out of the plan
        if (!(mask >> i & 1)) continue;
        const SpeedPreset &sp = _presetOf(i, pt_preset, sl_preset);
        move[i] = _whereItIs(i, target[i],
                             constrain(physToUSteps(i, sp.max_speed), 1.0f, AXIS_MAX_STEPS_S),
                             fmaxf(1.0f, physToUSteps(i, sp.acceleration)));
    }
    const float    land_s = plan_move(move, 4, together);
    const uint32_t now    = millis();

    for (int i = 0; i < 4; i++) {
        if (!(mask >> i & 1)) continue;
        const AxisMove &m = move[i];
        _takeAxis(i);
        _rest_acc[i] = m.a_full;
        Glide &g  = _glide[i];
        g.target  = target[i];
        if (m.way == 0.0f && m.speed == 0.0f) {
            // There already, unless another command has just set the motor off
            // and it has yet to make its first step: nobody has it any more, and
            // left to itself it would turn for ever.
            if (_stepper[i]->isMoving) _easeToRest(i);
            continue;
        }
        g.v_full  = m.v_full;
        g.a_full  = m.a_full;
        g.land_s  = land_s;
        g.sent_ms = now;
        g.starts  = 0;
        _setOff(i, m);
    }
}

// What the planner has to know about an axis: how far, how fast, how much room.
AxisMove MountMotion::_whereItIs(int i, int32_t target, float v_full, float a_full) const {
    AxisMove m = AxisMove();
    m.v_full = v_full;
    m.a_full = a_full;
    m.speed  = _stepper[i]->getSpeed();
    m.room   = _roomAhead(i, m.speed);
    m.start  = _stepper[i]->startSpeed();
    m.way    = (float)(target - _stepper[i]->getPosition());
    return m;
}

void MountMotion::_setOff(int i, const AxisMove &m) {
    Glide &g = _glide[i];
    g.v = m.v;
    if (m.stop_first) {
        g.stage = Glide::STOPPING;
        _stepper[i]->glideStop(m.a);
    } else {
        g.stage = (m.a != m.a_land) ? Glide::SLOWING : Glide::GOING;
        _stepper[i]->glideTo(g.target, m.v, m.a);
    }
}

void MountMotion::_sendSlider(int32_t target, uint8_t sl_preset) {
    const int32_t t[4] = { 0, 0, target, 0 };
    _send(1u << AXIS_SLIDER, t, sl_preset, sl_preset, false);
}

// The two things the step interrupt cannot do for a move by itself: set an axis
// off again once it has come to rest, and give it the gentler rate it lands at
// once it is down to its own speed.  Late is harmless: until then the axis
// stands, or runs on at a rate that stops it in time.
//
// Either way the axis is planned once more, from where it really is, to land
// when the rest of the move does.  A few steps are enough to matter: with a plan
// that covers the last few at one step a second, being those few steps behind it
// left a recall creeping for 40 seconds.
//
// An axis that stands still anywhere but on its target is sent on a few times
// and then left, so that a move always ends.
void MountMotion::_watchGlides() {
    for (int i = 0; i < 4; i++) {
        Glide &g = _glide[i];
        if (g.stage == Glide::NONE) continue;
        const bool    moving = _stepper[i]->isMoving;     // before the position, which
        const int32_t left   = g.target - _stepper[i]->getPosition();   // is then final
        if (moving) {
            if (g.stage != Glide::SLOWING ||
                fabsf(_stepper[i]->getSpeed()) > g.v * 1.001f) continue;
        } else if (left == 0) {
            g.stage = Glide::NONE;
            continue;
        } else if (g.starts >= GLIDE_MAX_STARTS) {
            g.stage = Glide::NONE;
            Serial.printf("[Move] axis %d stopped %ld steps short of its target\n",
                          i, (long)left);
            continue;
        } else {
            g.starts++;
        }
        AxisMove m = _whereItIs(i, g.target, g.v_full, g.a_full);
        plan_axis_in(&m, g.land_s - (millis() - g.sent_ms) / 1000.0f);
        _setOff(i, m);
        if (g.stage == Glide::SLOWING) g.stage = Glide::GOING;   // once is enough
    }
}

bool MountMotion::_gliding() const {
    for (int i = 0; i < 4; i++)
        if (_glide[i].stage != Glide::NONE) return true;
    return false;
}

// Steps left to the end of the travel, the way the axis is going.
float MountMotion::_roomAhead(int i, float speed) const {
    if (!_limits_set[i] || speed == 0.0f) return INFINITY;
    const int32_t pos = _stepper[i]->getPosition();
    return (float)(speed > 0.0f ? _max_limit[i] - pos : pos - _min_limit[i]);
}

// Where the axis would come to rest were it to ease off now, at the presets a
// command brings.  Where it stands, if it stands.
int32_t MountMotion::_restPos(int i, uint8_t pt_preset, uint8_t sl_preset) const {
    const float speed  = _stepper[i]->getSpeed();
    const float a_full = fmaxf(1.0f,
        physToUSteps(i, _presetOf(i, pt_preset, sl_preset).acceleration));
    const float run    = plan_run_on(speed, a_full, _roomAhead(i, speed));
    return _stepper[i]->getPosition() + (int32_t)lroundf(copysignf(run, speed));
}

// Whatever is moving the axis, it comes to rest: at its preset's rate, or
// sooner if its end, or the target it was on its way to, is nearer than that.
// Returns where.
int32_t MountMotion::_easeToRest(int i) {
    const float   speed = _stepper[i]->getSpeed();
    const int32_t pos   = _stepper[i]->getPosition();
    float room = _roomAhead(i, speed);
    if (_glide[i].stage == Glide::GOING || _glide[i].stage == Glide::SLOWING)
        room = fminf(room, fabsf((float)(_glide[i].target - pos)));
    _takeAxis(i);
    _stepper[i]->glideStop(plan_stop_rate(speed, _rest_acc[i], room));
    return pos + (int32_t)lroundf(copysignf(plan_run_on(speed, _rest_acc[i], room), speed));
}

// A move to a position is given up: every axis it still has comes to rest.
void MountMotion::_dropMove() {
    for (int i = 0; i < 4; i++)
        if (_glide[i].stage != Glide::NONE) _easeToRest(i);
}

// ---------------------------------------------------------------------------
// moveSliderTo()  — slider-only move, does not cancel a pan/tilt jog
// ---------------------------------------------------------------------------

void MountMotion::moveSliderTo(int32_t target, uint8_t sl_preset) {
    if (_state == STATE_FINDING_LIMITS) return;
    if (!_has_slider) return;

    int32_t t = _applyOrientationPos(AXIS_SLIDER, target);
    _clampToLimits(t, AXIS_SLIDER);
    if (_state == STATE_LOOK_AT_PRE_AIM) {
        // The slider waits for the head, and this is where it goes then.  It used
        // to set off at once, which put the head's target out from under it, and
        // was sent back to the first command's end when the head arrived.
        _la_stored_s_end     = t;
        _la_stored_sl_preset = constrain(sl_preset, 1, 4);
        return;
    }
    _sendSlider(t, sl_preset);
    // _state is not touched: whoever has pan and tilt, CV tracking's jog or the
    // look-at tracker, keeps them.
}

// ---------------------------------------------------------------------------
// moveTo()  — every axis to a position
// ---------------------------------------------------------------------------
// From rest, or on top of anything else that is running: see _send().

void MountMotion::moveTo(int32_t pan, int32_t tilt, int32_t slider, int32_t zoom,
                          uint8_t pt_preset, uint8_t sl_preset, bool sync) {
    if (_state == STATE_FINDING_LIMITS) return;

    // sl_preset defaults to pt_preset when not explicitly provided (sl_preset == 0).
    if (sl_preset == 0) sl_preset = pt_preset;

    // Logical (user-facing) → physical (motor) space: a sign flip on an inverted
    // axis.  Not for the zoom, whose positions are kept as its motor counts them.
    // Without slider hardware the slider stays where it is.
    int32_t target[4] = {
        _applyOrientationPos(AXIS_PAN,  pan),
        _applyOrientationPos(AXIS_TILT, tilt),
        _has_slider ? _applyOrientationPos(AXIS_SLIDER, slider)
                    : _stepper[AXIS_SLIDER]->getPosition(),
        zoom
    };
    for (int i = 0; i < 4; i++) _clampToLimits(target[i], (Axis)i);

    _send(0x0F, target, pt_preset, sl_preset, sync);
    _state = STATE_MOVING_TO_POS;
}

// ---------------------------------------------------------------------------
// moveRel() — relative move, deltas in logical (user-facing) steps
// ---------------------------------------------------------------------------
//
// Worked out in the motors' own positions, so it is only the DELTA that turns
// with an axis's orientation.  Handing moveTo() a position read from a motor
// sent an inverted axis to the mirror of where it stood: the slider sprinting
// home, and the zoom to its other end, when only a pan nudge was asked for.
//
// Relative to where each axis would come to rest, not to where it is caught:
// for one that stands still that is the same thing, and one that is moving eases
// off instead of being pulled back to where it was when the button was pressed.
//
// An axis it has no delta for is not brought inside its limits either.  One can
// stand a little outside them, after a find stopped half-way, and a pan nudge
// then moved the slider 10 mm.

void MountMotion::moveRel(int32_t d_pan, int32_t d_tilt, int32_t d_slider, int32_t d_zoom,
                           uint8_t pt_preset, uint8_t sl_preset) {
    if (_state == STATE_FINDING_LIMITS) return;
    if (sl_preset == 0) sl_preset = pt_preset;

    const int32_t by[4] = { d_pan, d_tilt, _has_slider ? d_slider : 0, d_zoom };
    int32_t target[4];
    for (int i = 0; i < 4; i++) {
        target[i] = _restPos(i, pt_preset, sl_preset);
        if (by[i] == 0) continue;
        target[i] += _applyOrientationPos((Axis)i, by[i]);
        _clampToLimits(target[i], (Axis)i);
    }
    _send(0x0F, target, pt_preset, sl_preset, /*together=*/true);
    _state = STATE_MOVING_TO_POS;
}

int32_t MountMotion::getRestPosition(Axis axis, uint8_t preset) const {
    return _applyOrientationPos(axis, _restPos((int)axis, preset, preset));
}

// ---------------------------------------------------------------------------
// stopAll() / emergencyStop()
// ---------------------------------------------------------------------------

void MountMotion::stopAll() {
    _dropMove();                     // a move to a position eases to rest ...
    for (int i = 0; i < 4; i++) {    // ... a rotation stops, as when its stick is let go
        _takeAxis(i);
        noInterrupts();
        _stepper[i]->stopAsync();
        interrupts();
    }
    if (_state != STATE_FINDING_LIMITS)
        _state = STATE_IDLE;
}

void MountMotion::emergencyStop() {
    noInterrupts();
    for (int i = 0; i < 4; i++) {
        _stepper[i]->emergencyStop();
        _takeAxis(i);
    }
    interrupts();
    // A find cancelled part-way (the app's Stop sends this) used to detach the
    // interrupt and nothing else, leaving the axis on its reduced find current
    // until the next find FINISHED — 75 % on the slider, whose tilted rail is
    // why it was given its full current in the first place.
    if (_lf_state != LimitFindState::IDLE) {
        _restoreDriverAfterFind(_lf_axis);
    }
    _lf_state     = LimitFindState::IDLE;
    _homing_only  = false;
    _state        = STATE_IDLE;
}

// ---------------------------------------------------------------------------
// Position
// ---------------------------------------------------------------------------

int32_t MountMotion::getPosition(Axis axis) const {
    return _stepper[(int)axis]->getPosition();
}

void MountMotion::zeroPosition(Axis axis) {
    _stepper[(int)axis]->setPosition(0);
    _position[(int)axis] = 0;
}

// ---------------------------------------------------------------------------
// Limits
// ---------------------------------------------------------------------------

void MountMotion::setLimits(Axis axis, int32_t min_steps, int32_t max_steps) {
    _min_limit[(int)axis]  = min_steps;
    _max_limit[(int)axis]  = max_steps;
    _limits_set[(int)axis] = true;
    _setFlag(FLAG_LIMITS_SET);
}

bool    MountMotion::hasLimits(Axis axis)    const { return _limits_set[(int)axis]; }
int32_t MountMotion::getMinLimit(Axis axis)  const { return _min_limit[(int)axis]; }
int32_t MountMotion::getMaxLimit(Axis axis)  const { return _max_limit[(int)axis]; }

// ---------------------------------------------------------------------------
// findLimits() — state machine driven from update()
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// _beginLimitSeek() — everything findLimits() and findHome() do identically
// ---------------------------------------------------------------------------
// Both drive to the min end stop with StallGuard armed and differ only in what
// they do on arrival: findHome() stops there, findLimits() carries on to the
// max end.  They used to hold separate copies of this setup, and the copies
// drifted — findHome() went on writing SGTHRS raw after findLimits() started
// adjusting it for the rail's slope, so homing false-stalled on the climb that
// the adjustment exists to survive.
void MountMotion::_beginLimitSeek(Axis axis, LimitsFoundCb cb, bool homing_only) {
    if (axis != AXIS_SLIDER && axis != AXIS_ZOOM) return;
    if (_state == STATE_FINDING_LIMITS) return;

    emergencyStop();

    _lf_axis     = axis;
    _lf_cb       = cb;
    _lf_state    = LimitFindState::MOVING_TO_MIN;
    _lf_start_ms = millis();
    _homing_only = homing_only;
    _lf_failed   = false;
    _state       = STATE_FINDING_LIMITS;

    // A fresh report for the PC: the threshold this find runs with, the size
    // of a motor turn so it can show distances in turns, and neither leg run.
    _lf_report = LimitFindReport{};
    _lf_report.threshold       = _stall_threshold[(int)axis];
    _lf_report.usteps_per_turn = (uint16_t)lfUStepsPerTurn(axis);
    for (LimitLegReport &leg : _lf_report.leg) {
        leg.outcome   = LIMIT_LEG_NOT_RUN;
        leg.sg_lowest = LIMIT_SG_NONE;
        leg.sg_last   = LIMIT_SG_NONE;
    }

    // Stay in StealthChop (do NOT force SpreadCycle) — working examples show StallGuard
    // functions correctly via TCOOLTHRS even in StealthChop mode on BTT TMC2209 boards.
    // Use per-axis current scale: lower current widens the useful SGTHRS range (zoom especially).
    _tmc[(int)axis]->rms_current(DEFAULT_CURRENT_MA[(int)axis] * LIMIT_FIND_CURRENT_SCALE[(int)axis]);
    // Threshold for the first leg.  Scaled to the axis's effective chip range
    // via SGTHRS_DIVISOR, and on the slider adjusted for which way this leg
    // runs along the rail — see STALL_TILT_COMP.
    _applyStallThreshold(axis, (axis == AXIS_ZOOM && _zoom_invert));
    _tmc[(int)axis]->TCOOLTHRS(0xFFFFF);

    // Arm the DIAG rising-edge interrupt — fires when stall is detected
    _stall_isr_fired = false;
    attachInterrupt(digitalPinToInterrupt(PIN_DIAG[(int)axis]), _diag_isr, RISING);

    {
        uint32_t spd = (axis == AXIS_ZOOM) ? LIMIT_FIND_SPEED_ZOOM : LIMIT_FIND_SPEED;
        uint32_t acc = (axis == AXIS_ZOOM) ? LIMIT_FIND_ACCEL_ZOOM : LIMIT_FIND_ACCEL;
        _stepper[(int)axis]->setMaxSpeed(spd);
        _stepper[(int)axis]->setAcceleration(acc);
    }
    // For inverted zoom the home/min end is in the positive direction.
    // Both findLimits and findHome must seek the same physical end stop first
    // so that position is zeroed at the same point and limits remain valid.
    {
        bool go_positive = (axis == AXIS_ZOOM && _zoom_invert);
        _startLegReadout(axis);
        _stepper[(int)axis]->setTargetAbs(_limitSeekTarget(axis, go_positive));
    }

    // ── Diagnostic: read back chip registers to confirm writes took effect ──
    delay(5);  // brief settle for UART writes to complete
    uint32_t gconf_rb     = _tmc[(int)axis]->GCONF();
    uint32_t tcool_rb     = _tmc[(int)axis]->TCOOLTHRS();
    uint8_t  sgthrs_rb    = _tmc[(int)axis]->SGTHRS();
    bool     spread_rb    = (gconf_rb >> 2) & 0x01;
    bool     pdn_rb       = (gconf_rb >> 6) & 0x01;
    // The chip readback IS the value in force — _applyStallThreshold() has just
    // written it, and on the slider it may have been adjusted for the slope, so
    // reading it back beats reporting what was asked for.
    Serial.printf("[LimitFind] axis=%d  SGTHRS chip=%u  TCOOLTHRS=0xFFFFF (chip=0x%X)\n",
                  (int)axis, sgthrs_rb, tcool_rb);
    Serial.printf("[LimitFind] GCONF=0x%08X  en_spreadCycle=%d (want 0)  pdn_disable=%d (want 1)\n",
                  gconf_rb, (int)spread_rb, (int)pdn_rb);
    Serial.printf("[LimitFind] DIAG pin %d = %s (expect LOW at standstill — normal)\n",
                  (int)PIN_DIAG[(int)axis],
                  digitalRead(PIN_DIAG[(int)axis]) == HIGH ? "HIGH(stall)" : "LOW(ok)");
    Serial.printf("[LimitFind] SG_RESULT at standstill = %u\n",
                  _tmc[(int)axis]->SG_RESULT());
    // What the tuning is judged against, in the chip's own terms: the box's
    // number has been divided (zoom) and slope-adjusted (slider) by now.
    {
        int idx = (int)axis;
        uint32_t spd = (axis == AXIS_ZOOM) ? LIMIT_FIND_SPEED_ZOOM : LIMIT_FIND_SPEED;
        Serial.printf("[LimitFind] threshold %u -> stall when SG <= %u (higher threshold = "
                      "more sensitive) | %lu steps/s = %.0f RPM | %.0f mA",
                      (unsigned)_stall_threshold[idx], (unsigned)_lf_sgthrs * 2,
                      (unsigned long)spd, spd * 60.0f / lfUStepsPerTurn(axis),
                      DEFAULT_CURRENT_MA[idx] * LIMIT_FIND_CURRENT_SCALE[idx]);
        if (LIMIT_FIND_MAX_TURNS[idx] > 0.0f)
            Serial.printf(" | gives up after %.0f turns without a stall\n",
                          LIMIT_FIND_MAX_TURNS[idx]);
        else
            Serial.println();
    }
    Serial.println("[LimitFind] Moving to min...");

    _stepper[(int)axis]->moveAsync();
}

// ---------------------------------------------------------------------------
// findLimits() / findHome()
// ---------------------------------------------------------------------------
// findLimits(): min stop, then on to the max stop, storing both.
// findHome():   min stop only — zero there and back off.
// The seek itself is identical, so it lives in one place.

void MountMotion::findLimits(Axis axis, LimitsFoundCb cb) {
    _beginLimitSeek(axis, cb, false);
}

void MountMotion::findHome(Axis axis, LimitsFoundCb cb) {
    _beginLimitSeek(axis, cb, true);
}


// ---------------------------------------------------------------------------
// _applyStallThreshold() — SGTHRS for one leg, allowing for the rail's slope
// ---------------------------------------------------------------------------
void MountMotion::_applyStallThreshold(Axis axis, bool phys_positive) {
    int idx = (int)axis;
    float thr = (float)_stall_threshold[idx] / (float)SGTHRS_DIVISOR[idx];

    // Only the slider runs along a rail that can be tilted.  Everything else
    // keeps the threshold it was given.
    if (axis == AXIS_SLIDER && _slider_tilt_deg != 0.0f) {
        // The rail rises as the LOGICAL coordinate increases, so translate the
        // physical direction this leg travels in before comparing with the
        // tilt — slider_invert flips the two apart.
        int logical_dir = phys_positive ? 1 : -1;
        if (_slider_invert) logical_dir = -logical_dir;

        // > 0 climbing, < 0 descending, scaled by the gravity component.
        float slope = sinf(_slider_tilt_deg * (float)DEG_TO_RAD) * (float)logical_dir;
        thr *= (1.0f - STALL_TILT_COMP * slope);

        Serial.printf("[LimitFind] slider leg %s: tilt %.1f deg, slope %+.3f, "
                      "SGTHRS %u -> %u\n",
                      slope > 0 ? "CLIMBING" : "DESCENDING",
                      _slider_tilt_deg, slope,
                      (unsigned)(_stall_threshold[idx] / SGTHRS_DIVISOR[idx]),
                      (unsigned)constrain((int)(thr + 0.5f), 1, 255));
    }

    // Kept for the readout: the value in the chip, not the one in the box.
    _lf_sgthrs = (uint8_t)constrain((int)(thr + 0.5f), 1, 255);
    _tmc[idx]->SGTHRS(_lf_sgthrs);
}

void MountMotion::_updateLimitFind() {
    Axis ax  = _lf_axis;
    int  idx = (int)ax;

    uint32_t elapsed   = millis() - _lf_start_ms;
    bool timed_out     = (elapsed > LIMIT_FIND_TIMEOUT_MS);
    uint32_t settle_ms = (_lf_axis == AXIS_ZOOM) ? LIMIT_STALL_SETTLE_ZOOM_MS : LIMIT_STALL_SETTLE_MS;
    bool stall_settled = (elapsed > settle_ms);  // ignore DIAG during accel ramp

    // ── Diagnostic: print DIAG + SG_RESULT every 250 ms ──────────────────
    // "trips at SG<=" is the CHIP's trip point: the threshold after the zoom's
    // divisor and the rail's slope.  This printed the threshold doubled, which
    // for the zoom was five times the real trip point — 160 for the default 80
    // where the chip trips at 32 — so a reading of SG=60 looked well inside a
    // stall when the chip saw nothing wrong at all.
    //
    // SG_RESULT itself is read every SG_READOUT_SAMPLE_MS (50 ms) for the leg's
    // readings, and this line prints the latest.  A read is a UART round trip
    // with two fixed 2 ms waits in TMCStepper, about 5 ms; this block already
    // spent about 10 ms on two of them every 250 ms, so sampling faster makes
    // that wait more frequent, never longer — and only while a find runs.
    static uint32_t _lf_last_sample = 0;
    static uint16_t _lf_sg_now      = 0;
    if (millis() - _lf_last_sample >= SG_READOUT_SAMPLE_MS) {
        _lf_last_sample = millis();
        _lf_sg_now = _tmc[idx]->SG_RESULT();
        bool moving_leg = (_lf_state == LimitFindState::MOVING_TO_MIN ||
                           _lf_state == LimitFindState::MOVING_TO_MAX);
        // Settled samples only: before that the reading means nothing.
        if (moving_leg && stall_settled) sg_readout_add(&_lf_sg, _lf_sg_now);
    }

    static uint32_t _lf_last_print = 0;
    if (millis() - _lf_last_print > 250) {
        _lf_last_print = millis();
        int      pin_raw  = digitalRead(PIN_DIAG[idx]);
        bool     isr_flag = _stall_isr_fired;
        uint16_t sg       = _lf_sg_now;
        uint16_t trip     = (uint16_t)_lf_sgthrs * 2;
        uint32_t drv      = _tmc[idx]->DRV_STATUS();
        bool stst         = (drv >> 31) & 1;
        int32_t  pos      = _stepper[idx]->getPosition();
        Serial.printf("[LimitFind] t=%lums  settled=%d  pin=%d  isr=%d  SG=%u  trips at SG<=%u  stst=%d  pos=%ld\n",
                      elapsed, (int)stall_settled,
                      pin_raw, (int)isr_flag,
                      sg, trip, (int)stst, pos);
    }

    // A STALL IS THE END OF TRAVEL, so the axis must stop dead on one.
    //
    // Both legs used to call stopAsync(), which decelerates — and there is
    // nowhere left to decelerate into. At LIMIT_FIND_SPEED / LIMIT_FIND_ACCEL
    // that ramp is v²/2a = 4000²/6400 = 2500 steps, which on the slider at
    // 160 steps/mm is 15.6 mm of carriage driven INTO the end stop after the
    // stop has already been found. The operator can hear it.
    //
    // What this does NOT do is move the recorded limit. getPosition() and
    // setPosition(0) are on the line after the stop call, so the old
    // stopAsync() recorded the stall point too — the ramp happened after the
    // number was taken. Both ends are recorded where the stall was, before and
    // after this change.
    //
    // That matters for LIMIT_SAFETY_MARGIN below, which is sized to cover the
    // stall being NOTICED late — the recorded point already being inside the
    // stop. Nothing here makes that smaller, so this is not a reason to reduce
    // the margin. It was claimed as one on 2026-09-01 and it was wrong.
    //
    // emergencyStop() stops this axis's own timer (per-stepper, not the whole
    // rig), so the reading is taken at a standstill rather than a few steps
    // into a ramp. Worth having for its own sake; worth nothing in millimetres.
    //
    // A TIMEOUT is the opposite case: nothing was hit, the axis is mid-rail,
    // and slamming it to a halt for no reason would be worse than the ramp.
    // So the two are separated rather than sharing one stop.
    bool stalled = !timed_out && stall_settled && _checkStall(ax);
    // A moving leg that ends WITHOUT a stall has found no end.  Either it used
    // up its travel cap — the cap is the move's own target, so the motor has
    // stopped there — or it timed out.  Both used to be taken as the end being
    // found; see _abandonLimitFind().  Only the two moving legs act on this.
    bool gave_up = !stalled && (timed_out || !_stepper[idx]->isMoving);

    switch (_lf_state) {
        case LimitFindState::MOVING_TO_MIN: {
            if (stalled || gave_up) {
                if (stalled) _stepper[idx]->emergencyStop();
                else         _stepper[idx]->stopAsync();
                _reportLeg(0, stalled, timed_out);
            }
            if (gave_up) {
                _abandonLimitFind();
            } else if (stalled) {
                _stepper[idx]->setPosition(0);

                // Back off from the end stop — direction is opposite to the
                // initial move (negative for normal, positive for inverted zoom).
                // A find goes on from there; homing stays, so it goes further.
                bool go_positive = (ax == AXIS_ZOOM && _zoom_invert);
                _stepper[idx]->setTargetAbs(_homing_only ? _homeRest(ax)
                                            : go_positive ? -LIMIT_BACK_OFF[idx]
                                                          :  LIMIT_BACK_OFF[idx]);
                _stepper[idx]->moveAsync();
                _lf_state    = LimitFindState::BACKING_OFF_MIN;
                _lf_start_ms = millis();
            }
            break;
        }

        case LimitFindState::BACKING_OFF_MIN: {
            if (!_stepper[idx]->isMoving) {
                if (_homing_only) {
                    // findHome() — we have zeroed and backed off, we're done.
                    _restoreDriverAfterFind(ax);
                    _lf_state    = LimitFindState::IDLE;
                    _homing_only = false;
                    _state       = STATE_IDLE;
                    // The limits still hold: it zeroed at the same end stop they
                    // were measured from.  See _homeRest() for the two that do not.
                    if (_lf_cb) _lf_cb(_lf_axis, _min_limit[idx], _max_limit[idx]);
                } else {
                    // findLimits() — continue to max end stop.
                    // For inverted zoom the max (zoom-in) end is in the negative
                    // direction; all other axes move positive to find their max.
                    _stall_isr_fired = false;  // clear any flag from min phase
                    {
                        bool go_max_positive = !(ax == AXIS_ZOOM && _zoom_invert);
                        // This leg runs the OPPOSITE way to the last one, which
                        // on a tilted rail means the other side of the gravity
                        // load.  Re-apply the threshold for the new direction.
                        _applyStallThreshold(ax, go_max_positive);
                        _startLegReadout(ax);
                        _stepper[idx]->setTargetAbs(_limitSeekTarget(ax, go_max_positive));
                    }
                    _stepper[idx]->moveAsync();
                    _lf_state    = LimitFindState::MOVING_TO_MAX;
                    _lf_start_ms = millis();
                }
            }
            break;
        }

        case LimitFindState::MOVING_TO_MAX: {
            if (stalled || gave_up) {
                if (stalled) _stepper[idx]->emergencyStop();
                else         _stepper[idx]->stopAsync();
                _reportLeg(1, stalled, timed_out);
            }
            if (gave_up) {
                _abandonLimitFind();
            } else if (stalled) {
                // Read at a standstill now, so this is the stall point itself
                // rather than a position the carriage is still moving past.
                int32_t max_found = _stepper[idx]->getPosition();

                // Restore normal operation — full current, disable StallGuard
                _restoreDriverAfterFind(ax);

                // Position was zeroed at the min/home stall (position 0 = home).
                // For normal axes the usable range goes from 0 upward (positive).
                // For inverted zoom the range goes from 0 downward (negative), so
                // max_found is a large negative number.  Store as (negative, 0) so
                // that min_limit < max_limit and the jog soft-limit checks work correctly.
                //
                // BOTH ends take the inset, and they did not used to.  The near
                // end was left at 0 — the home stall itself — on the reasoning
                // that home is the datum, so only the far end needed pulling
                // back.  But the reason the far end needs it applies just as
                // much here: a stall is noticed late, so the position recorded
                // at each end is already inside its stop, and driving back to
                // it drives back into the stop.
                //
                // It showed as an asymmetry.  A look-at run to one end parked
                // hard against the stop while the other stopped 31.9 mm short
                // (LIMIT_BACK_OFF 300 + margin 4800 steps, at 160 steps/mm) —
                // measured on the rig as "about 32 mm".  Same inset both ends
                // now, so the two ends of a rail move behave the same way.
                const int32_t inset = _endInset(ax);
                if (ax == AXIS_ZOOM && _zoom_invert) {
                    _lf_min = max_found + inset;   // negative end
                    _lf_max =         0 - inset;   // home end
                } else {
                    _lf_min =         0 + inset;   // home end
                    _lf_max = max_found - inset;
                }

                // Two ends with nothing left between their margins: a stall was
                // called before the axis had got anywhere.  That is no travel
                // found, and limits the wrong way round sent every move to one
                // of them.
                if (_lf_min >= _lf_max) {
                    Serial.println("[LimitFind] Nothing left between the two ends' margins: no "
                                   "limits.  It stalled too soon; lower the threshold.");
                    _abandonLimitFind();
                    break;
                }

                // Back inside, and only then is the find done.  It used to be
                // done here, with the axis against its far stop: see _restInside().
                _stepper[idx]->setTargetAbs(_restInside(ax, _lf_min, _lf_max));
                _stepper[idx]->moveAsync();
                _lf_state = LimitFindState::BACKING_OFF_MAX;
            }
            break;
        }

        case LimitFindState::BACKING_OFF_MAX: {
            if (!_stepper[idx]->isMoving) {
                setLimits(ax, _lf_min, _lf_max);
                _lf_state = LimitFindState::IDLE;
                _state    = STATE_IDLE;
                if (_lf_cb) _lf_cb(ax, _min_limit[idx], _max_limit[idx]);
            }
            break;
        }

        default:
            break;
    }
}

// ---------------------------------------------------------------------------
// Where the usable travel begins, and where a find or a homing leaves the axis
// ---------------------------------------------------------------------------

// How far the limits are held back from an end stop.
//
// The slider's margin is a per-mount SETTING, not the compiled constant: the
// right value is found by trying one and listening, and as a constant every
// attempt cost a board removal, a re-home, a ref 0/0 and a recalibration.  Every
// other axis keeps its constant — only the rail has an operator with a tape
// measure and a reason to tune it.
int32_t MountMotion::_endInset(Axis axis) const {
    const int idx = (int)axis;
    const int32_t margin = (axis == AXIS_SLIDER)
        ? (int32_t)(_slider_end_margin_mm / _slider_mm_per_step)
        : LIMIT_SAFETY_MARGIN[idx];
    return LIMIT_BACK_OFF[idx] + margin;
}

// From where it stands, to as near that end of its limits as a stick gets: a
// stick held towards an end stops LIMIT_BACK_OFF short of it.
//
// A find used to end against the far stop and a homing LIMIT_BACK_OFF off the
// near one, both OUTSIDE the axis's own limits.  A position stored there kept a
// place no recall goes to, since a recall is held inside them: it stopped at the
// limit, every time, a margin away from the shot (11.9 mm on the bench mount on
// 2026-12-22, and 31.9 mm with the default margin).  And the app's run to an
// end, a nudge as long as the usable travel, stopped as far short of the other.
//
// Not at the limit itself: the next find puts it a few steps nearer or further,
// and a position stored right on it could be just outside the new one.
int32_t MountMotion::_restInside(Axis axis, int32_t lo, int32_t hi) const {
    const int32_t off = LIMIT_BACK_OFF[(int)axis];
    if (hi - lo <= 2 * off) return lo + (hi - lo) / 2;
    return constrain(_stepper[(int)axis]->getPosition(), lo + off, hi - off);
}

// Homing has just called its end stop 0: where to leave the axis.
//
// Two sets of limits do not survive this as they are:
//
//   the sketch restores the home end's as 0, the stop itself (on_limits_found).
//   Until the axis is homed the count does not say where it is, so holding it
//   off that end would only keep a recall from the place it was stored at.
//   Homed, it does say, and the limit gets its margin back: without it a run to
//   that end drove into the stop after every restart.
//
//   the wrong way round, from a find with no room between its ends.  They go, so
//   the axis moves freely and the limits can be found again.
int32_t MountMotion::_homeRest(Axis axis) {
    const int     idx   = (int)axis;
    const bool    inv   = (axis == AXIS_ZOOM && _zoom_invert);
    const int32_t inset = _endInset(axis);
    if (_limits_set[idx]) {
        if (inv  && _max_limit[idx] == 0) _max_limit[idx] = -inset;
        if (!inv && _min_limit[idx] == 0) _min_limit[idx] =  inset;
        if (_min_limit[idx] < _max_limit[idx])
            return _restInside(axis, _min_limit[idx], _max_limit[idx]);
        _limits_set[idx] = false;
        _min_limit[idx]  = 0;
        _max_limit[idx]  = 0;
    }
    // None: where they would have it stand, so a position stored now is still
    // inside them once they have been found.
    const int32_t rest = inset + LIMIT_BACK_OFF[idx];
    return inv ? -rest : rest;
}

// ---------------------------------------------------------------------------
// Limit-find legs: where each is sent, its readout, and how a find ends
// ---------------------------------------------------------------------------

// As far as the axis's travel cap allows, measured from where the leg starts.
// An axis with no cap keeps the old target, ten million steps away.
int32_t MountMotion::_limitSeekTarget(Axis axis, bool phys_positive) const {
    int idx = (int)axis;
    if (LIMIT_FIND_MAX_TURNS[idx] <= 0.0f)
        return phys_positive ? 10000000L : -10000000L;
    int32_t reach = (int32_t)(LIMIT_FIND_MAX_TURNS[idx] * lfUStepsPerTurn(axis));
    int32_t from  = _stepper[idx]->getPosition();
    return phys_positive ? from + reach : from - reach;
}

void MountMotion::_startLegReadout(Axis axis) {
    _lf_leg_start = _stepper[(int)axis]->getPosition();
    sg_readout_reset(&_lf_sg);
}

// When a leg ends: its entry in the report the PC is sent, and one line on USB
// serial.  The 250 ms lines are the detail; this is the verdict.  The distance
// tells "stopped too soon" from a real end (a stall half-way along the ring's
// throw is a stiff spot, not the stop); the SG figures say which way to move
// the threshold and roughly how far.
void MountMotion::_reportLeg(int leg, bool stalled, bool timed_out) {
    int      idx       = (int)_lf_axis;
    uint16_t trip      = (uint16_t)_lf_sgthrs * 2;
    uint32_t travelled = (uint32_t)abs(_stepper[idx]->getPosition() - _lf_leg_start);
    float    turns     = (float)travelled / lfUStepsPerTurn(_lf_axis);

    LimitLegReport &r = _lf_report.leg[leg];
    r.outcome   = stalled ? LIMIT_LEG_STALL : timed_out ? LIMIT_LEG_TIMEOUT : LIMIT_LEG_CAP;
    r.travelled = travelled;
    r.sg_lowest = _lf_sg.lowest;    // SG_READOUT_NONE and LIMIT_SG_NONE are one value
    r.sg_last   = _lf_sg.last;
    r.trip      = trip;

    const char *end = leg == 0 ? "min" : "max";
    char lo[8], last[8];
    if (_lf_sg.lowest == SG_READOUT_NONE) strcpy(lo, "-");
    else snprintf(lo, sizeof lo, "%u", (unsigned)_lf_sg.lowest);
    if (_lf_sg.last == SG_READOUT_NONE)   strcpy(last, "-");
    else snprintf(last, sizeof last, "%u", (unsigned)_lf_sg.last);

    if (stalled) {
        Serial.printf("[LimitFind] %s end: STALL after %.2f motor turns. Lowest SG while "
                      "moving (leaving out the last %u ms): %s; it trips at SG<=%u. "
                      "Stopping short of the end? Lower the threshold.\n",
                      end, turns, (unsigned)(SG_READOUT_TAIL * SG_READOUT_SAMPLE_MS),
                      lo, (unsigned)trip);
        return;
    }
    Serial.printf("[LimitFind] %s end NOT FOUND: %s after %.2f motor turns with no stall. "
                  "Stopped, and this axis's limits are cleared. SG lowest %s, last %s; it "
                  "trips at SG<=%u. If it was pushing against its end, raise the threshold "
                  "until the trip point is above what SG read there.\n",
                  end, timed_out ? "timed out" : "travel cap reached", turns,
                  lo, last, (unsigned)trip);
}

// A find that ended without a stall found no end, and now says so.
//
// It used to carry on as if it had: a timeout zeroed home wherever the axis
// happened to be and recorded the far end the same way.  Harmless while the
// only backstop was a 33-minute timeout nobody reached; wrong once a travel
// cap makes "no stall" the ordinary way a too-insensitive threshold ends.
//
// The axis's limits are CLEARED, not kept.  A leg that ran out of travel may
// have spent it pushing against a stop it never noticed, and every step lost
// there moved the step count away from the lens, so limits measured against
// the old count are now out by an amount nobody knows.  No limits is honest;
// wrong ones drive the axis into its stop.  The callback hears 0/0, which
// every client already reads as "no limits".
void MountMotion::_abandonLimitFind() {
    Axis ax  = _lf_axis;
    int  idx = (int)ax;
    _restoreDriverAfterFind(ax);
    _limits_set[idx] = false;
    _min_limit[idx]  = 0;
    _max_limit[idx]  = 0;
    _lf_failed   = true;
    _lf_state    = LimitFindState::IDLE;
    _homing_only = false;
    _state       = STATE_IDLE;
    if (_lf_cb) _lf_cb(ax, 0, 0);
}

// Normal running again after a find, however it ended: the DIAG interrupt
// off, StallGuard's velocity window shut, and the full run current back.
void MountMotion::_restoreDriverAfterFind(Axis axis) {
    int idx = (int)axis;
    detachInterrupt(digitalPinToInterrupt(PIN_DIAG[idx]));
    _tmc[idx]->TCOOLTHRS(0);
    _tmc[idx]->rms_current(DEFAULT_CURRENT_MA[idx]);
}

// ---------------------------------------------------------------------------
// _checkStall() — read DIAG1 pin (HIGH = stall detected by TMC2209)
// ---------------------------------------------------------------------------

bool MountMotion::_checkStall(Axis axis) {
    bool pin_high = (digitalRead(PIN_DIAG[(int)axis]) == HIGH);

    // ISR set on RISING edge — but only treat it as a real stall if the pin is
    // still HIGH right now.  Step-pulse EMI can fire a brief noise spike that
    // sets the flag even though the driver never actually stalled; requiring the
    // pin to still be HIGH filters those transient false positives.
    if (_stall_isr_fired) {
        _stall_isr_fired = false;
        if (pin_high) {
            Serial.printf("[_checkStall] ISR + pin HIGH → stall  axis=%d\n", (int)axis);
            return true;
        }
        Serial.printf("[_checkStall] ISR fired but pin LOW — noise, ignoring  axis=%d\n", (int)axis);
    }

    // Fallback: pin held HIGH without an ISR (e.g. edge was missed during a
    // critical section).
    if (pin_high) {
        Serial.printf("[_checkStall] pin poll HIGH → stall  axis=%d\n", (int)axis);
        return true;
    }
    return false;
}

// ---------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------

void MountMotion::setSpeedPreset(AxisGroup group, uint8_t preset, SpeedPreset params) {
    if (group == GROUP_ZOOM) { _zoom_preset = params; return; }
    preset = constrain(preset, 1, 4);
    if (group == GROUP_PAN_TILT) _pt_presets[preset] = params;
    else                         _sl_presets[preset] = params;
}

SpeedPreset MountMotion::getSpeedPreset(AxisGroup group, uint8_t preset) const {
    if (group == GROUP_ZOOM) return _zoom_preset;
    preset = constrain(preset, 1, 4);
    if (group == GROUP_PAN_TILT) return _pt_presets[preset];
    return _sl_presets[preset];
}

void MountMotion::setZoomPreset(SpeedPreset params) {
    _zoom_preset = params;
}

SpeedPreset MountMotion::getZoomPreset() const {
    return _zoom_preset;
}

void MountMotion::setOrientation(bool pan_invert, bool tilt_invert, bool slider_invert, bool zoom_invert) {
    _pan_invert    = pan_invert;
    _tilt_invert   = tilt_invert;
    _slider_invert = slider_invert;
    _zoom_invert   = zoom_invert;
}

void MountMotion::setHasSlider(bool has_slider) {
    _has_slider = has_slider;
    if (has_slider)
        _setFlag(FLAG_HAS_SLIDER);
    else
        _clearFlag(FLAG_HAS_SLIDER);
}

void MountMotion::setRunCurrent(Axis axis, uint16_t current_ma) {
    _tmc[(int)axis]->rms_current(current_ma);
}

void MountMotion::setStallThreshold(Axis axis, uint8_t threshold) {
    _stall_threshold[(int)axis] = threshold;
    // Also write to the TMC chip's SGTHRS register immediately so the next
    // findLimits() (and eeprom_load restoration) uses the correct value.
    // Apply the same per-axis divisor that findLimits() uses.
    if (_tmc[(int)axis]) {
        uint8_t sgthrs = max((uint8_t)1,
                             (uint8_t)(threshold / SGTHRS_DIVISOR[(int)axis]));
        _tmc[(int)axis]->SGTHRS(sgthrs);
    }
}

// ---------------------------------------------------------------------------
// Status
// ---------------------------------------------------------------------------

bool MountMotion::isMoving() const {
    return movingMask() != 0;
}

void MountMotion::printDriverDiagnostics() {
    static const char* AXIS_NAME[4]  = { "PAN ", "TILT", "SLDR", "ZOOM" };
    static const int   SERIAL_NUM[4] = { 5, 4, 3, 8 };

    Serial.println("\n=== TMC2209 Driver Diagnostics (bidirectional UART) ===");
    for (int i = 0; i < 4; i++) {
        Serial.printf("\n--- Axis %d (%s) | Serial%d | STEP=%d DIR=%d DIAG=%d ---\n",
                      i, AXIS_NAME[i], SERIAL_NUM[i],
                      (int)PIN_STEP[i], (int)PIN_DIR[i], (int)PIN_DIAG[i]);

        // Read all registers
        uint32_t gconf      = _tmc[i]->GCONF();
        uint32_t gstat      = _tmc[i]->GSTAT();
        uint32_t chopconf   = _tmc[i]->CHOPCONF();
        uint32_t ihold_irun = _tmc[i]->IHOLD_IRUN();
        uint32_t drv_status = _tmc[i]->DRV_STATUS();

        // Note: gconf==0xFFFFFFFF would indicate a framing error in some libraries,
        // but TMCStepper returns 0 on timeout/CRC failure for most registers.
        // Use IOIN version byte below as the authoritative read-health check.

        // ── GCONF key bits ────────────────────────────────────────────────
        bool pdn_disable     = (gconf >> 6) & 0x01;  // must be 1 for UART microstep control
        bool mstep_reg_sel   = (gconf >> 7) & 0x01;  // must be 1 to use MRES register
        bool en_spreadcycle  = (gconf >> 2) & 0x01;  // 0=StealthChop, 1=SpreadCycle
        Serial.printf("  GCONF       : 0x%08X\n", gconf);
        Serial.printf("    pdn_disable    = %d  (%s)\n", (int)pdn_disable,
                      pdn_disable   ? "OK — UART control enabled"
                                    : "*** FAIL — PDN pin controls mode, not UART ***");
        Serial.printf("    mstep_reg_sel  = %d  (%s)\n", (int)mstep_reg_sel,
                      mstep_reg_sel ? "OK — MRES register used"
                                    : "*** FAIL — MS1/MS2 pins control microsteps ***");
        Serial.printf("    en_spreadCycle = %d  (%s)\n", (int)en_spreadcycle,
                      en_spreadcycle ? "SpreadCycle" : "StealthChop");

        // ── GSTAT — driver reset / error flags ────────────────────────────
        bool reset_flag  = (gstat >> 0) & 0x01;  // 1 = driver was power-cycled/reset
        bool drv_err     = (gstat >> 1) & 0x01;
        bool uv_cp       = (gstat >> 2) & 0x01;  // undervoltage on charge-pump
        Serial.printf("  GSTAT       : 0x%08X\n", gstat);
        Serial.printf("    reset_flag = %d  (%s)\n", (int)reset_flag,
                      reset_flag ? "*** driver was reset since last readout — registers may be default ***"
                                 : "not reset");
        Serial.printf("    drv_err    = %d%s\n", (int)drv_err, drv_err ? "  *** ERROR ***" : "");
        Serial.printf("    uv_cp      = %d%s\n", (int)uv_cp,   uv_cp   ? "  *** undervoltage ***" : "");

        // ── CHOPCONF — microstep resolution ───────────────────────────────
        // MRES field bits [27:24]: 0=256, 1=128, 2=64, 3=32, 4=16, 5=8, 6=4, 7=2, 8=1
        uint8_t  mres_reg = (chopconf >> 24) & 0x0F;
        uint16_t mres_val = (uint16_t)(256 >> mres_reg);
        Serial.printf("  CHOPCONF    : 0x%08X\n", chopconf);
        Serial.printf("    MRES       = %u microsteps", mres_val);
        if (mres_val != MICROSTEPS[i])
            Serial.printf("  *** MISMATCH — expected %u ***", (int)MICROSTEPS[i]);
        Serial.println();

        // ── IHOLD_IRUN — current settings ────────────────────────────────
        uint8_t ihold = (ihold_irun >> 0) & 0x1F;   // bits [4:0]
        uint8_t irun  = (ihold_irun >> 8) & 0x1F;   // bits [12:8]
        // TMCStepper sets VSENSE (CHOPCONF bit 17) automatically:
        //   VSENSE=0 → V_FS=0.325V,  VSENSE=1 → V_FS=0.180V  (lower currents)
        // I_rms = (IRUN+1) × V_FS / (32 × √2 × (Rsense+0.02Ω))
        bool     vsense   = (chopconf >> 17) & 0x01;
        float    v_fs     = vsense ? 0.180f : 0.325f;
        uint16_t irun_ma  = (uint16_t)((irun + 1) * v_fs * 1000.0f
                                       / (32.0f * 1.41421f * (0.11f + 0.02f)));
        Serial.printf("  IHOLD_IRUN  : 0x%08X  IHOLD=%u  IRUN=%u  VSENSE=%d"
                      "  → ~%u mA rms  (configured %u mA)\n",
                      ihold_irun, (unsigned)ihold, (unsigned)irun, (int)vsense,
                      (unsigned)irun_ma, (unsigned)DEFAULT_CURRENT_MA[i]);

        // ── IOIN — hardware version register (never written by firmware) ──
        // Bits [31:24] = VERSION, always 0x21 on TMC2209.
        // This is the definitive UART-read health check: if it returns
        // non-zero with the correct version byte, reads are working;
        // if it returns 0x00000000, the Teensy RX pin has no return path.
        uint32_t ioin    = _tmc[i]->IOIN();
        uint8_t  version = (ioin >> 24) & 0xFF;
        Serial.printf("  IOIN        : 0x%08X  version=0x%02X  →  ", ioin, version);
        if (version == 0x21)
            Serial.println("TMC2209 confirmed — UART reads OK");
        else if (version == 0x00)
            Serial.println("*** 0x00 — UART reads broken (check RX wiring to PDN_UART) ***");
        else
            Serial.printf("*** unexpected version 0x%02X ***\n", version);

        // ── DRV_STATUS ────────────────────────────────────────────────────
        uint16_t sg_result = (drv_status >> 10) & 0x3FF;
        uint8_t  cs_actual = (drv_status >> 16) & 0x1F;
        bool     stst      = (drv_status >> 31) & 0x01;
        Serial.printf("  DRV_STATUS  : 0x%08X\n", drv_status);
        Serial.printf("    SG_RESULT  = %u  (%s)\n", sg_result,
                      sg_result == 0 ? "STALL" : "ok");
        Serial.printf("    CS_ACTUAL  = %u / 31\n", cs_actual);
        Serial.printf("    Standstill = %s\n", stst ? "yes" : "no");

        // ── Computed step rates for each preset ──────────────────────────
        if (i == AXIS_ZOOM) {
            // ZOOM has a single independent preset (not 4)
            uint32_t spd_st   = (uint32_t)physToUSteps(i, _zoom_preset.max_speed);
            uint32_t accel_st = (uint32_t)physToUSteps(i, _zoom_preset.acceleration);
            Serial.printf("  Zoom preset : %5lu µstep/s  %6lu µstep/s²"
                          "  (phys: %lu °/s  %lu °/s²)\n",
                          spd_st, accel_st,
                          (unsigned long)_zoom_preset.max_speed,
                          (unsigned long)_zoom_preset.acceleration);
        } else {
            Serial.println("  Preset step rates (µsteps/sec | µsteps/sec²):");
            for (int p = 1; p <= 4; p++) {
                const SpeedPreset &sp = (i < 2) ? _pt_presets[p] : _sl_presets[p];
                uint32_t spd_st   = (uint32_t)physToUSteps(i, sp.max_speed);
                uint32_t accel_st = (uint32_t)physToUSteps(i, sp.acceleration);
                Serial.printf("    preset %d: %5lu µstep/s  %6lu µstep/s²"
                              "  (phys: %lu %s  %lu %s²)\n",
                              p, spd_st, accel_st,
                              (unsigned long)sp.max_speed,
                              (i == 2) ? "mm/s" : "°/s",
                              (unsigned long)sp.acceleration,
                              (i == 2) ? "mm/s" : "°/s");
            }
        }

        // ── DIAG pin ─────────────────────────────────────────────────────
        Serial.printf("  DIAG pin %-2d : %s\n", (int)PIN_DIAG[i],
                      digitalRead(PIN_DIAG[i]) ? "HIGH (stall!)" : "LOW (ok)");
    }
    Serial.println("\n=== End Diagnostics ===\n");
}

MountStatusSnapshot MountMotion::getStatus() const {
    MountStatusSnapshot s;
    for (int i = 0; i < 4; i++)
        s.pos[i] = _stepper[i]->getPosition();
    s.state = _state;
    s.flags = _flags;
    if (_state == STATE_LOOK_AT_MOVE || _state == STATE_LOOK_AT_PRE_AIM)
        s.flags |= FLAG_LOOK_AT_ACTIVE;
    return s;
}

float MountMotion::positionPhys(uint8_t axis) const {
    if (axis > AXIS_ZOOM) return 0.0f;
    float steps_per_unit = physToUSteps(axis, 1.0f);   // usteps per deg / mm
    if (steps_per_unit == 0.0f) return 0.0f;
    return (float)_stepper[axis]->getPosition() / steps_per_unit;
}

// Still on its way, that is: an axis that turns round in a move stands still
// for a moment, and its move is not over.
uint8_t MountMotion::movingMask() const {
    uint8_t m = 0;
    for (int i = 0; i < 4; i++)
        if (_stepper[i]->isMoving || _glide[i].stage != Glide::NONE) m |= (uint8_t)(1u << i);
    return m;
}

// ---------------------------------------------------------------------------
// Private helpers
// ---------------------------------------------------------------------------

int16_t MountMotion::_applyOrientation(Axis axis, int16_t velocity) const {
    if (axis == AXIS_PAN    && _pan_invert)    return -velocity;
    if (axis == AXIS_TILT   && _tilt_invert)  return -velocity;
    if (axis == AXIS_SLIDER && _slider_invert) return -velocity;
    if (axis == AXIS_ZOOM   && _zoom_invert)   return -velocity;
    return velocity;
}

int32_t MountMotion::_applyOrientationPos(Axis axis, int32_t target) const {
    // Mirror the target about 0 when inverted
    if (axis == AXIS_PAN    && _pan_invert)    return -target;
    if (axis == AXIS_TILT   && _tilt_invert)  return -target;
    if (axis == AXIS_SLIDER && _slider_invert) return -target;
    if (axis == AXIS_ZOOM   && _zoom_invert)   return -target;
    return target;
}

void MountMotion::_clampToLimits(int32_t &target, Axis axis) const {
    if (!_limits_set[(int)axis]) return;
    target = constrain(target, _min_limit[(int)axis], _max_limit[(int)axis]);
}

// ===========================================================================
// v2 — Look-at tracking
// ===========================================================================

// ---------------------------------------------------------------------------
// setLookAtSubject()  — update the 3D world target (safe to call mid-move)
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// _laAimNow() — where to POINT right now
// ---------------------------------------------------------------------------
// The blend runs in ANGLE, not in position.
//
// It used to interpolate the subject POINT from the old one to the new one and
// take atan2 of the result.  That walks the aim along a straight chord between
// two subjects, and a chord passes nearer the camera than either end.  Two
// things follow, and both were measured on the rig on 2026-08-26:
//
//   the TILT swings out and comes back — 5.1 degrees of travel to make a 2.0
//   degree move on one switch, because the aim point dips closer mid-move and
//   a nearer subject at the same height needs more tilt.  Worst when the two
//   subjects are at similar height, which is when it is most visible.
//
//   the PEAK RATE overshoots what the blend asked for.  Angular rate is
//   v_perp / r, so as r falls toward the middle of the chord the rate rises —
//   right where the smoothstep already peaks.  Measured 43-46 deg/s against a
//   designed 39.8, sitting hard against the axis ceiling.
//
// Smoothstepping the angles instead makes the angular rate genuinely the
// smoothstep the duration was computed from, and the tilt monotonic.  Both
// endpoints are re-derived from the CURRENT rail position every tick, so the
// rail is still tracked through the switch — which is the reason the point
// form was there to begin with, and is not given up by doing this.
//
// Pan and tilt share one phase, so they still land together for free.
bool MountMotion::_laBlendActive() const {
    return _la_blend_ms != 0 &&
           (millis() - _la_blend_start_ms) < _la_blend_ms;
}

float MountMotion::_laBlendPhase() const {
    if (_la_blend_ms == 0) return 1.0f;
    uint32_t elapsed = millis() - _la_blend_start_ms;
    if (elapsed >= _la_blend_ms) return 1.0f;
    if (elapsed <= _la_blend_wait_ms) return 0.0f;     // the head comes to rest first
    float t = (float)(elapsed - _la_blend_wait_ms) / (float)(_la_blend_ms - _la_blend_wait_ms);
    return t * t * (3.0f - 2.0f * t);            // smoothstep
}

// A switch's timing outlives the switch: _la_blend_start_ms and _la_blend_ms
// stay set for as long as that subject stays selected, which on a mount left
// on can be weeks.  Their readers take an unsigned age or a signed difference
// from the blend's end, and both go wrong in time.  24.8 days after the end the
// signed ones flip: the speed cap goes back to the switch's, and a look-at
// move's aim-finish clock never runs out.  49.7 days after the start the age
// wraps to zero and the phase begins again, so the aim swings back towards the
// subject before and blends over once more.
//
// Long before that nothing reads them for anything: the phase is 1, the cap
// handed back, the aim-finish clock past its limit.  So the blend is forgotten
// LOOK_AT_BLEND_RETIRE_MS after its end, which changes nothing that happens
// and leaves no stamp to be read wrong (tools/test_look_at_blend_retire.py).
// _la_blend_brake is read only while _la_blend_ms is set, and _la_blend_accel
// is not timed at all, so both are left as they are.
void MountMotion::_laRetireOldBlend(uint32_t now) {
    if (_la_blend_ms != 0 &&
        clock_age_ms(now, _la_blend_start_ms) >= _la_blend_ms + LOOK_AT_BLEND_RETIRE_MS) {
        _la_blend_ms = 0;
    }
}

// A switch takes the head over at the speed it has, which runs out evenly.  This
// is how far each degree per second of it carries the head off the curve above, e
// of the way along: the curve is left with the rest of the way.
//
// That curve starts from a standstill.  Laid under a head that was turning — to
// the subject chosen before, or under CV tracking or the stick — it stopped it
// dead: from 12 degrees/s in a tenth of a second (2026-12-22).
float MountMotion::_laRunOn(float e) const {
    if (_la_run_on_ms == 0) return 0.0f;
    float all = 0.001f * (float)_la_run_on_ms;                          // seconds
    float t   = fminf(0.001f * (float)(millis() - _la_blend_start_ms), all);
    return t * (1.0f - 0.5f * t / all) - 0.5f * all * e;
}

void MountMotion::_aimFrom(float sx, float sy, float sz, float wx, float wy,
                           float *pan_deg, float *tilt_deg) const {
    float dx = sx - wx;
    float dy = sy - wy;
    float dz = sz;                                // Z positive = into the room
    *pan_deg  = atan2f(dx, dz) * (180.0f / (float)M_PI);
    *tilt_deg = atan2f(dy, sqrtf(dx * dx + dz * dz)) * (180.0f / (float)M_PI);
}

// Where the head is actually pointing — the inverse of the target arithmetic
// in _updateLookAt().  Needed when tracking resumes after the operator has had
// the joystick: the blend has to start from where they left the camera, not
// from a subject that was dropped some time ago.
void MountMotion::_headAimAngles(float *pan_deg, float *tilt_deg) const {
    int32_t pan_log  = _stepper[AXIS_PAN ]->getPosition();
    int32_t tilt_log = _stepper[AXIS_TILT]->getPosition();
    if (_pan_invert)  pan_log  = -pan_log;
    if (_tilt_invert) tilt_log = -tilt_log;
    *pan_deg  = (float)pan_log  * _pan_deg_per_step  + _pan_ref_deg;
    *tilt_deg = (float)tilt_log * _tilt_deg_per_step + _tilt_ref_deg;
}

// How fast it is turning, whoever is turning it, deg/s.
void MountMotion::_headSpeed(float *pan_dps, float *tilt_dps) const {
    *pan_dps  = _stepper[AXIS_PAN ]->getSpeed() * _pan_deg_per_step;
    *tilt_dps = _stepper[AXIS_TILT]->getSpeed() * _tilt_deg_per_step;
    if (_pan_invert)  *pan_dps  = -*pan_dps;
    if (_tilt_invert) *tilt_dps = -*tilt_dps;
}

// One copy of "a point looked at from here, at these angles, this far away".
// Two callers need it, and a third hand-rolled projection is exactly how the
// aim geometry drifted apart before.
void MountMotion::_pointFromAim(float wx, float wy, float pan_deg, float tilt_deg,
                                float h, float *sx, float *sy, float *sz) const {
    float pan_r  = pan_deg  * ((float)M_PI / 180.0f);
    float tilt_r = tilt_deg * ((float)M_PI / 180.0f);
    *sx = wx + h * sinf(pan_r);
    *sy = wy + h * tanf(tilt_r);
    *sz =      h * cosf(pan_r);
}

// A subject's sighting miss at one rail position: A's at and before A, B's at
// and beyond B, faded in between.  A and B pressed in the same place leave no
// span to fade across, so they share their average.
void MountMotion::aimFixAt(const SubjectAimFix &f, float cx_mm,
                           float *dpan_deg, float *dtilt_deg) {
    float span = f.xb_mm - f.xa_mm;
    float u    = (fabsf(span) < 1.0f) ? 0.5f
                                      : constrain((cx_mm - f.xa_mm) / span, 0.0f, 1.0f);
    *dpan_deg  = f.pan_a  + (f.pan_b  - f.pan_a)  * u;
    *dtilt_deg = f.tilt_a + (f.tilt_b - f.tilt_a) * u;
}

void MountMotion::_subjectAim(float cx, float *pan_deg, float *tilt_deg) const {
    float wx, wy;
    _railWorldPos(cx, &wx, &wy);
    _aimFrom(_la_subject_x, _la_subject_y, _la_subject_z, wx, wy, pan_deg, tilt_deg);
    float fp, ft;
    aimFixAt(_la_fix, cx, &fp, &ft);
    *pan_deg  += fp;
    *tilt_deg += ft;
}

void MountMotion::_laAimNow(float cx, float wx, float wy,
                            float *pan_deg, float *tilt_deg) const {
    float pan_b, tilt_b;
    _aimFrom(_la_subject_x, _la_subject_y, _la_subject_z, wx, wy,
             &pan_b, &tilt_b);
    float fp, ft;
    aimFixAt(_la_fix, cx, &fp, &ft);           // so A and B aim as they were set
    pan_b  += fp;
    tilt_b += ft;

    float e = _laBlendPhase();
    if (e >= 1.0f) {                              // no blend, or it has finished
        *pan_deg = pan_b;  *tilt_deg = tilt_b;
        return;
    }

    float pan_a, tilt_a;
    _aimFrom(_la_blend_from[0], _la_blend_from[1], _la_blend_from[2], wx, wy,
             &pan_a, &tilt_a);
    // The side the blend leaves from keeps ITS miss too, or the first tick of
    // a switch would step the aim by it — the very jump the blend is for.
    aimFixAt(_la_blend_from_fix, cx, &fp, &ft);
    pan_a  += fp;
    tilt_a += ft;

    // Shortest way round.  dz is positive for anything in front of the rail so
    // both angles land in (-90, 90) and this never fires in practice, but a
    // wrapped difference here would be a 358 degree spin rather than a 2
    // degree correction, and that is not a failure worth discovering on air.
    float dpan = pan_b - pan_a;
    while (dpan > 180.0f)  dpan -= 360.0f;
    while (dpan < -180.0f) dpan += 360.0f;

    *pan_deg  = pan_a  + dpan * e;
    *tilt_deg = tilt_a + (tilt_b - tilt_a) * e;

    const float on = _laRunOn(e);
    *pan_deg  += _la_run_on[0] * on;
    *tilt_deg += _la_run_on[1] * on;
}

// The aim expressed as a POINT, for the one caller that needs one: starting a
// new switch while a switch is running.  Reconstructed from the blended ANGLE
// at the blended range, so the next blend begins exactly where the camera is
// pointing rather than somewhere along the old chord.
void MountMotion::_laSubjectNow(float *sx, float *sy, float *sz,
                                SubjectAimFix *fix) const {
    float e = _laBlendPhase();
    if (e >= 1.0f) {
        *sx = _la_subject_x;  *sy = _la_subject_y;  *sz = _la_subject_z;
        if (fix) *fix = _la_fix;          // the subject's own miss goes with it
        return;
    }
    // Rebuilt from where the camera aims NOW, misses included — so the point
    // carries none of its own.
    if (fix) *fix = SubjectAimFix();

    int32_t sl_phys = _stepper[AXIS_SLIDER]->getPosition();
    float   cx      = (float)sl_phys * _slider_mm_per_step;
    if (_slider_invert) cx = -cx;
    float wx, wy;
    _railWorldPos(cx, &wx, &wy);

    float pan_deg, tilt_deg;
    _laAimNow(cx, wx, wy, &pan_deg, &tilt_deg);

    // Horizontal range, blended the same way, so a switch-during-switch does
    // not jump the subject nearer or further as well as sideways.
    float ax = _la_blend_from[0] - wx, az = _la_blend_from[2];
    float bx = _la_subject_x    - wx, bz = _la_subject_z;
    float h  = sqrtf(ax * ax + az * az) * (1.0f - e)
             + sqrtf(bx * bx + bz * bz) * e;

    _pointFromAim(wx, wy, pan_deg, tilt_deg, h, sx, sy, sz);
}

void MountMotion::setLookAtSubject(float sx, float sy, float sz, uint8_t subject_id,
                                   const SubjectAimFix &fix) {
    bool tracking_now = (_look_at_mode &&
                         (_state == STATE_LOOK_AT_MOVE ||
                          _state == STATE_LOOK_AT_PRE_AIM ||
                          _state == STATE_JOGGING));

    // Chosen already, so the head is on it or on its way, and stays so.  A second
    // press used to give up the turn under way and throw the head across at 13.5
    // degrees/s, whatever the dial said.
    if (tracking_now && subject_id == _la_subject_id &&
        sx == _la_subject_x && sy == _la_subject_y && sz == _la_subject_z &&
        memcmp(&fix, &_la_fix, sizeof(fix)) == 0) return;

    // Switching subject while already tracking one: ease the target across
    // instead of stepping it.  Start from where we are aiming NOW, which may
    // itself be part-way through an earlier blend, so a switch during a switch
    // stays continuous rather than snapping back to the previous subject.
    const bool switching = (tracking_now && _hasHead() && _la_subject_id != 0xFF);
    float from_x = 0.f, from_y = 0.f, from_z = 0.f;
    SubjectAimFix from_fix;              // none, unless leaving a subject that has one
    if (switching) _laSubjectNow(&from_x, &from_y, &from_z, &from_fix);

    // Whatever the operator was doing with pan/tilt, the tracker owns them
    // again from this moment.  Leaving the jog bookkeeping set would have
    // _driveTowardTarget() and the jog both believing they hold the axes.
    //
    // An axis still turning under the stick goes over to it as it is, so that
    // it is steered, or stopped if nothing comes of the tracking after all.
    if (tracking_now && _la_subject_id == 0xFF) {
        for (int i = AXIS_PAN; i <= AXIS_TILT; i++) {
            const bool turning = _jog_dir[i] != 0;
            _takeAxis(i);
            _la_driving[i] = turning;
        }
    }

    // Atomic write — update atomically enough for Teensy (no ISR touches these)
    _la_subject_x  = sx;
    _la_subject_y  = sy;
    _la_subject_z  = sz;
    _la_subject_id = subject_id;
    _la_fix        = fix;

    if (switching) {
        _blendFrom(from_x, from_y, from_z, from_fix);
    } else if (_tracking() && _ref_set) {
        _takeHead();                 // from the joystick, or wherever it was left
    } else {
        // Nothing is tracking: whoever asked sends the head there.
        _la_blend_ms    = 0;
        _la_blend_brake = 0.0f;      // and the fixed caps govern again
        _la_blend_accel = 0.0f;
        // In the swing before a look-at move it is sent on to this one.  The
        // swing used to be finished first, all the way to the subject given up;
        // then the slider set off, and the head was thrown across.
        if (_state == STATE_LOOK_AT_PRE_AIM) _swingToSubject();
    }
}

// ---------------------------------------------------------------------------
// _takeHead()  — the tracker takes pan and tilt over, from whoever had them
// ---------------------------------------------------------------------------
// The operator has had the joystick; or a slide by hand begins with the subject
// chosen and the head elsewhere, on the shot a recall left it at or in the middle
// of a turn the slide has cut short.  There is no previous subject to blend FROM,
// but the camera is pointing somewhere definite, and easing from there is
// exactly the same problem as a switch.  Without this the target jumps to
// the subject and the controller chases a step, which is the lurch the
// blend exists to remove.
void MountMotion::_takeHead() {
    for (int i = AXIS_PAN; i <= AXIS_TILT; i++) {
        _takeAxis(i);
        _la_driving[i] = true;
    }
    _la_blend_ms    = 0;             // whatever is left of an earlier one
    _la_blend_brake = 0.0f;
    _la_blend_accel = 0.0f;

    const float cx = getSliderMm();
    float hpan, htilt, pan_dps, tilt_dps, pan_b, tilt_b;
    _headAimAngles(&hpan, &htilt);
    _headSpeed(&pan_dps, &tilt_dps);
    _subjectAim(cx, &pan_b, &tilt_b);

    // On the subject, and staying there: as at the end of the swing before a
    // look-at move, or when a slide sets off from a shot that is on it.
    const float dial_a = (float)_pt_presets[_la_pt_preset].acceleration;
    const float off  = fmaxf(fabsf(pan_b - hpan), fabsf(tilt_b - htilt));
    const float runs = plan_run_on(fmaxf(fabsf(pan_dps), fabsf(tilt_dps)), dial_a, INFINITY);
    if (off <= LOOK_AT_AIM_ARRIVE_DEG && runs <= LOOK_AT_AIM_ARRIVE_DEG) return;

    // As far ahead of a turning head as the tracker keeps the aim of one at
    // that speed, or its first tick would brake it: _driveTowardTarget()'s
    // two profiles, turned round.
    const float kp_s = _la_max_steps_s[0] > 0.0f
                     ? LOOK_AT_KP_STEPS / _la_max_steps_s[0] : 0.0f;
    hpan  += pan_dps  * fmaxf(kp_s, fabsf(pan_dps)  / (2.0f * LOOK_AT_TRACK_ACCEL_MIN));
    htilt += tilt_dps * fmaxf(kp_s, fabsf(tilt_dps) / (2.0f * LOOK_AT_TRACK_ACCEL_MIN));

    // At the subject's range: the blend interpolates angles, so the range only
    // has to be sane, and matching the destination keeps the start and end of
    // the turn the same distance away.
    float wx, wy, x, y, z;
    _railWorldPos(cx, &wx, &wy);
    const float bx = _la_subject_x - wx, bz = _la_subject_z;
    _pointFromAim(wx, wy, hpan, htilt, sqrtf(bx * bx + bz * bz), &x, &y, &z);
    _blendFrom(x, y, z, SubjectAimFix());
}

// ---------------------------------------------------------------------------
// _blendFrom()  — ease the aim from that point across to the subject
// ---------------------------------------------------------------------------
// The tracker has the head, and that point is where it is aimed.

void MountMotion::_blendFrom(float from_x, float from_y, float from_z,
                             const SubjectAimFix &from_fix) {
    // Duration from how far the camera actually has to turn, measured at the
    // current rail position: a nudge between two people standing together
    // should not take as long as a sweep across the room.
    const float cx = getSliderMm();
    float wx, wy;
    _railWorldPos(cx, &wx, &wy);

    // Same helper the tracker uses, so the travel this duration is computed
    // from cannot drift away from the angles actually flown — sighting misses
    // included, on both sides, exactly as _laAimNow() will fly them.
    float pan_a, tilt_a, pan_b, tilt_b, fp, ft;
    _aimFrom(from_x, from_y, from_z, wx, wy, &pan_a, &tilt_a);
    aimFixAt(from_fix, cx, &fp, &ft);
    pan_a += fp;  tilt_a += ft;
    _subjectAim(cx, &pan_b, &tilt_b);

    // The speed the head has over what it takes to stay on the point it leaves
    // from: on a moving rail that is a speed too, and it is in the aim already.
    float pan_dps, tilt_dps;
    _headSpeed(&pan_dps, &tilt_dps);
    float cx_soon = cx + 0.1f * _stepper[AXIS_SLIDER]->getSpeed() *
                         (_slider_invert ? -_slider_mm_per_step : _slider_mm_per_step);
    float pan_soon, tilt_soon;
    _railWorldPos(cx_soon, &wx, &wy);
    _aimFrom(from_x, from_y, from_z, wx, wy, &pan_soon, &tilt_soon);
    aimFixAt(from_fix, cx_soon, &fp, &ft);
    _la_run_on[0] = pan_dps  - (pan_soon  + fp - pan_a)  / 0.1f;
    _la_run_on[1] = tilt_dps - (tilt_soon + ft - tilt_a) / 0.1f;

    // It runs out as in any other move: at the dial's acceleration, within a
    // second at a gentle one, and up to twice as hard for a subject just ahead,
    // so as not to go past it, or no further than it must (shared/move_plan.h).
    float left[2] = { pan_b - pan_a, tilt_b - tilt_a };
    const int   most   = fabsf(_la_run_on[1]) > fabsf(_la_run_on[0]) ? 1 : 0;
    const float run_on = fabsf(_la_run_on[most]);
    const float ahead  = _la_run_on[most] > 0.0f ? left[most] : -left[most];
    float       run_on_a = fmaxf((float)_pt_presets[_la_pt_preset].acceleration,
                                 run_on / PLAN_STOP_S);
    if (ahead > 0.0f)
        run_on_a = constrain(run_on * run_on / (2.0f * ahead), run_on_a, PLAN_HARDER * run_on_a);
    const float run_on_ms = run_on > 0.0f ? 1000.0f * run_on / run_on_a : 0.0f;
    _la_run_on_ms = (uint32_t)run_on_ms;

    // The turn covers what is left from there: on the way if that lies ahead,
    // and once the head has come to rest if it lies behind.
    for (int i = 0; i < 2; i++) left[i] -= _la_run_on[i] * 0.0005f * (float)_la_run_on_ms;
    const float travel = fmaxf(fabsf(left[0]), fabsf(left[1]));
    const bool  behind = left[0] * _la_run_on[0] + left[1] * _la_run_on[1] < 0.0f;
    _la_blend_wait_ms  = behind ? _la_run_on_ms : 0;

    // As long as the pan/tilt dial's speed and acceleration need — see
    // _switchMs().  The floor keeps a nudge from being a twitch.
    float ms = _switchMs(travel);
    if (ms < (float)LOOK_AT_BLEND_MIN_MS) ms = (float)LOOK_AT_BLEND_MIN_MS;
    // Speeding up for as long as the head slows down, they never add up.
    if (!behind && ms < 2.0f * run_on_ms) ms = 2.0f * run_on_ms;

    // The ceiling sets a FLOOR on how long the turn takes.
    //
    // A smoothstep peaks at 1.5x its average rate.  Ask for a peak the axis
    // cannot deliver and the curve is not slowed, it is CLIPPED: the camera
    // saturates at the clamp, runs flat, and stops dead on arrival.  That is
    // what LOOK_AT_BLEND_MAX_MS was doing to every turn over about 58 degrees
    // — the 2200 ms ceiling demanded 49–63 deg/s from an axis that gives
    // 46.9, and all three switches measured on 2026-08-26 came back as
    // rectangles because of it.
    //
    // So a big turn takes LONGER rather than going faster.  It has to: a bell
    // covers two thirds the ground of a rectangle at the same peak speed, so
    // keeping the peak means spending the time.  Turns small enough to already
    // fit are not touched.
    float ceiling_dps = _la_max_steps_s[0] * _pan_deg_per_step;
    if (ceiling_dps > 0.0f) {
        float fit_ms = 1.5f * travel * 1000.0f
                     / (ceiling_dps * LOOK_AT_BLEND_FILL);
        if (ms < fit_ms) ms = fit_ms;
    }

    _la_blend_from[0] = from_x;
    _la_blend_from[1] = from_y;
    _la_blend_from[2] = from_z;
    _la_blend_from_fix = from_fix;
    _la_blend_start_ms = millis();
    _la_blend_ms       = _la_blend_wait_ms + (uint32_t)ms;

    // Let the camera actually follow the curve.  A smoothstep peaks at 1.5x its
    // average rate; the fixed slew cap is a flat fraction of the look-at max and
    // knows nothing about the blend, so it was clamping the peak to less than
    // half of what the curve asks for.  The result was constant speed for the
    // whole move and a dead stop at the end — the shape the blend exists to
    // remove.
    float max_dps  = _la_max_steps_s[0] * _pan_deg_per_step;   // = max_pt_deg_s
    float peak_dps = 1.5f * travel / (ms / 1000.0f);
    peak_dps = fmaxf(peak_dps, run_on);
    _la_blend_brake = (max_dps > 0.f)
                      ? constrain((peak_dps * LOOK_AT_BLEND_HEADROOM) / max_dps,
                                  0.0f, 1.0f)
                      : 0.0f;

    // What the curve itself asks for, which is what bounds the motor's
    // acceleration while it runs.  A smoothstep peaks at 6 x travel /
    // duration^2 — small turns demand the most, because their duration is
    // short, which is why this cannot be a fixed number.
    _la_blend_accel = LOOK_AT_ACCEL_HEADROOM * 6.0f * travel
                    / ((ms / 1000.0f) * (ms / 1000.0f));
    // And what the speed it came with asks for, running out.
    _la_blend_accel = fmaxf(_la_blend_accel, LOOK_AT_ACCEL_HEADROOM * run_on_a);
    // But never below what tracking needs.  At a slow dial the curve asks for
    // almost nothing — 0.4 deg/s^2 for 15 degrees at 1 deg/s — and this limit
    // outlives the blend, so left alone it would hold the camera to it for the
    // rest of the move.  See LOOK_AT_TRACK_ACCEL_MIN.
    if (_la_blend_accel < LOOK_AT_TRACK_ACCEL_MIN) _la_blend_accel = LOOK_AT_TRACK_ACCEL_MIN;

    // Hold the gentle slew cap for the whole blend AND the settling after it.
    // The cap comes off in a step, so it has to come off when the camera is
    // already still — not while it is closing the last of its following error,
    // which is where a fixed grace put it and why the ease OUT kicked.
    _la_slew_grace.open(millis(), _la_blend_ms + LOOK_AT_SLEW_SETTLE_MS);

    Serial.printf("[LA] subject switch at dial %u (%lu deg/s, %lu deg/s^2): "
                  "%.1f deg over %lums, peak %.1f deg/s, cap %.2f, held %lums\n",
                  (unsigned)_la_pt_preset,
                  (unsigned long)_pt_presets[_la_pt_preset].max_speed,
                  (unsigned long)_pt_presets[_la_pt_preset].acceleration,
                  travel, (unsigned long)_la_blend_ms, peak_dps, _la_blend_brake,
                  (unsigned long)(_la_blend_ms + LOOK_AT_SLEW_SETTLE_MS));
}

// How long a switch of `travel` degrees takes at the pan/tilt dial.
//
// A smoothstep across D degrees in T seconds peaks at 1.5·D/T deg/s, and its
// acceleration peaks at 6·D/T² deg/s².  So T is the longer of what keeps the
// first within the dial's speed and the second within its acceleration — the
// two numbers a parked switch (aimAtSubject) has always run at.  At
// the default presets a 15 degree switch takes 2.4 s at 4, 3.0 s at 3, 4.5 s
// at 2 and 22 s at 1, where the fixed law took 0.8 s at every one of them.
//
// A dial with no usable speed in it falls back on that fixed law, ceiling and
// all, rather than dividing by zero.
float MountMotion::_switchMs(float travel) const {
    const SpeedPreset &dial = _pt_presets[_la_pt_preset];
    float v = (float)dial.max_speed;       // deg/s
    float a = (float)dial.acceleration;    // deg/s^2
    if (v <= 0.0f || a <= 0.0f) {
        float ms = travel * LOOK_AT_BLEND_MS_PER_DEG;
        return (ms > (float)LOOK_AT_BLEND_MAX_MS) ? (float)LOOK_AT_BLEND_MAX_MS : ms;
    }
    float t_speed = 1.5f * travel / v;
    float t_accel = sqrtf(6.0f * travel / a);
    return 1000.0f * fmaxf(t_speed, t_accel);
}

// ---------------------------------------------------------------------------
// startLookAtMove()
//   Slider moves from slider_start_steps → slider_end_steps at sl_preset.
//   Pan and tilt are driven by the look-at controller at up to max_pt_deg_s.
//   Returns false if the reference is not set or slider limits not found.
// ---------------------------------------------------------------------------

bool MountMotion::startLookAtMove(int32_t slider_start_steps, int32_t slider_end_steps,
                                   uint8_t sl_preset, float max_pt_deg_s) {
    // No subject: a SLIDE.  The rail runs to its end and pan/tilt are left to
    // whoever has them — nobody, the joystick, or CV tracking.  _updateLookAt()
    // has always run a move whose subject was dropped as exactly this; now one
    // can also start that way (◀ / ▶ with no subject, CMD_START_SLIDE).
    // Choosing a subject on the way picks the aim up from wherever the camera
    // points (setLookAtSubject's reacquire), and only then is a reference
    // needed — there is nothing to aim before it.
    bool aiming = (_la_subject_id != 0xFF);
    if (aiming && !_ref_set)       return false;
    if (!_limits_set[AXIS_SLIDER]) return false;
    // A slide never cuts a homing short.  (A look-at move always has, and still
    // does — unchanged.)
    if (_state == STATE_FINDING_LIMITS) {
        if (!aiming) return false;
        emergencyStop();
    }

    // Nothing else is stopped dead for it.  It used to open with an emergency
    // stop of every axis, a jolt on a live shot whenever anything was moving.
    // Pan and tilt already on the subject stay on it and only the rail is sent
    // somewhere new; otherwise a move that was running eases to rest.  A stick
    // keeps its axis: the zoom, and in a slide pan and tilt too, which may be
    // CV tracking's.
    const bool on_subject = _tracking();
    int32_t sl_rest = _stepper[AXIS_SLIDER]->getPosition();
    if (!on_subject) {
        if (aiming) sl_rest = _easeToRest(AXIS_SLIDER);   // it waits for the swing, below
        _dropMove();
    }

    sl_preset = constrain(sl_preset, 1, 4);

    // Apply orientation / clamp slider targets
    int32_t s_start = _applyOrientationPos(AXIS_SLIDER, slider_start_steps);
    int32_t s_end   = _applyOrientationPos(AXIS_SLIDER, slider_end_steps);
    _clampToLimits(s_start, AXIS_SLIDER);
    _clampToLimits(s_end,   AXIS_SLIDER);

    // ── Convert deg/s → µstep/s for look-at speed limits ────────────────────
    // Uses each axis's own calibrated deg/µstep so they scale independently
    // if calibration refinement nudges the values apart.
    _la_max_steps_s[0] = max_pt_deg_s / _pan_deg_per_step;   // pan
    _la_max_steps_s[1] = max_pt_deg_s / _tilt_deg_per_step;  // tilt
    _la_sl_arrived_ms = 0;

    // ── PRE-AIM PHASE ────────────────────────────────────────────────────────
    // Pan and tilt swing to the subject BEFORE the slider moves.  This
    // eliminates the visible jerk at look-at start caused by any position error
    // left over from calibration (e.g. camera at SET_B tilt != look-at formula
    // tilt).
    // Not for a slide: there is no subject to aim at, and pan/tilt are not ours.
    if (aiming && !on_subject) {
        _la_stored_s_start    = sl_rest;
        if (_swingToSubject()) {
            // Store slider move params — slider will start once pre-aim settles
            _la_stored_s_end      = s_end;
            _la_stored_sl_preset  = sl_preset;

            _state = STATE_LOOK_AT_PRE_AIM;
            return true;
        }
    }

    // ── Slider starts immediately (pre-aim was not needed) ───────────────────
    _sendSlider(s_end, sl_preset);
    _la_last_update_ms = millis();
    _state = STATE_LOOK_AT_MOVE;
    return true;
}

// Pan and tilt to the subject as the slider will see it when it sets off, from
// where it stands or is coming to rest.  Sent again when another subject is chosen
// on the way.  False: the head is on it already, and nothing is sent.
bool MountMotion::_swingToSubject() {
    float cx = (float)_la_stored_s_start * _slider_mm_per_step;
    if (_slider_invert) cx = -cx;

    // The subject's aim from here, sighting miss included: started from
    // where Set A or Set B was pressed, this IS that shot, so the camera
    // is already on it and the swing below does not happen at all.
    float pan_deg, tilt_deg;
    _subjectAim(cx, &pan_deg, &tilt_deg);

    int32_t pan_tgt  = (int32_t)((pan_deg  - _pan_ref_deg)  / _pan_deg_per_step);
    int32_t tilt_tgt = (int32_t)((tilt_deg - _tilt_ref_deg) / _tilt_deg_per_step);
    if (_pan_invert)  pan_tgt  = -pan_tgt;
    if (_tilt_invert) tilt_tgt = -tilt_tgt;

    int32_t pan_err  = pan_tgt  - _stepper[AXIS_PAN ]->getPosition();
    int32_t tilt_err = tilt_tgt - _stepper[AXIS_TILT]->getPosition();

    Serial.printf("[LookAt] PRE-AIM: pan_tgt=%ld (err=%ld)  tilt_tgt=%ld (err=%ld)\n",
                  (long)pan_tgt, (long)pan_err, (long)tilt_tgt, (long)tilt_err);

    if (labs(pan_err)  <= PRE_AIM_STEPS && !_stepper[AXIS_PAN ]->isMoving &&
        labs(tilt_err) <= PRE_AIM_STEPS && !_stepper[AXIS_TILT]->isMoving) {
        // Already close enough — the slider can start at once.
        Serial.printf("[LookAt] PRE-AIM skipped (already on target)\n");
        return false;
    }

    // At the pan/tilt DIAL's speed and acceleration.  This was a "crisp, fast
    // snap" at the axis's full look-at speed, 47 deg/s with three times that in
    // acceleration — on a live camera, the same complaint as a subject switch,
    // and the same answer (2026-11-18): the dial the operator set.
    //
    // Synced like a parked aim (moveTo), so that they land together
    // instead of drawing an L.
    Serial.printf("[LookAt] PRE-AIM at dial %u: %lu deg/s, %lu deg/s^2\n",
                  (unsigned)_la_pt_preset,
                  (unsigned long)_pt_presets[_la_pt_preset].max_speed,
                  (unsigned long)_pt_presets[_la_pt_preset].acceleration);
    const int32_t aim[4] = { pan_tgt, tilt_tgt, 0, 0 };
    _send((1u << AXIS_PAN) | (1u << AXIS_TILT), aim, _la_pt_preset, _la_pt_preset,
          /*together=*/true);
    return true;
}

// ---------------------------------------------------------------------------
// aimAtSubject()
//   Compute the pan/tilt angles needed to point at the current look-at subject
//   from where the slider stands, then send pan and tilt there like any other
//   move to a position (slider and zoom stay where they are; one that is moving
//   comes to rest, and the aim is from there).  No STATE_LOOK_AT_MOVE transition
//   — the axes just drive to the computed target and stop.
// ---------------------------------------------------------------------------

bool MountMotion::aimAtSubject(uint8_t pt_preset) {
    if (!_ref_set || _state == STATE_FINDING_LIMITS) return false;

    // In a slide by hand the tracker turns the head to it, and is still at it
    // when the slider is let go.  The slider stays the stick's: sent along with
    // the others below, it would hesitate until the stick's next packet.
    if (_tracking()) {
        if (!_hasHead()) _takeHead();
        return true;
    }

    // Slider position in world-frame mm (undo motor-frame inversion): where it
    // stands, or is about to.
    int32_t sl_phys = _restPos(AXIS_SLIDER, pt_preset, pt_preset);
    float cx = (float)sl_phys * _slider_mm_per_step;
    if (_slider_invert) cx = -cx;

    // Vector from camera to subject, both on the real (possibly climbing) rail,
    // with the subject's sighting miss put back — the same aim tracking flies.
    float wx, wy;
    _railWorldPos(cx, &wx, &wy);
    float pan_deg, tilt_deg;
    _subjectAim(cx, &pan_deg, &tilt_deg);

    // The logical step targets.
    int32_t pan_target  = (int32_t)((pan_deg  - _pan_ref_deg)  / _pan_deg_per_step);
    int32_t tilt_target = (int32_t)((tilt_deg - _tilt_ref_deg) / _tilt_deg_per_step);

    Serial.printf("[Aim] sl_phys=%ld cx=%.1fmm  subj=(%.1f, %.1f, %.1f)mm\n",
                  (long)sl_phys, cx, _la_subject_x, _la_subject_y, _la_subject_z);
    Serial.printf("[Aim] rail=(%.1f, %.1f)mm  pan=%.2f° tilt=%.2f°\n",
                  wx, wy, pan_deg, tilt_deg);
    Serial.printf("[Aim] ref: pan_ref=%.4f° tilt_ref=%.4f°\n",
                  _pan_ref_deg, _tilt_ref_deg);
    Serial.printf("[Aim] target: pan=%ld  tilt=%ld  (logical steps)\n",
                  (long)pan_target, (long)tilt_target);

    // Pan and tilt to their aim; the slider and the zoom stay where they are, or
    // come to rest there.
    const int32_t target[4] = {
        _applyOrientationPos(AXIS_PAN,  pan_target),
        _applyOrientationPos(AXIS_TILT, tilt_target),
        sl_phys,
        _restPos(AXIS_ZOOM, pt_preset, pt_preset)
    };

    // Together, so pan and tilt arrive at the same time.
    //
    // This used to pass false, reasoning that syncing "would make one axis
    // crawl".  It is the wrong way round: sync scales the axis that would
    // arrive EARLY down to match the one that takes longest, and leaves the
    // dominant axis at full preset speed.  The move therefore takes exactly as
    // long either way — the only difference is whether the short axis spends
    // that time moving or spends it stopped.
    //
    // Unsynced it spent it stopped, and visibly: at preset 4 (15 deg/s) a 90
    // degree pan with 3 degrees of tilt had the tilt finish 5.8 seconds before
    // the pan, so the shot swung in two separate movements.  Reported from the
    // rig on 2026-08-27, and only when parked — during a slider move the
    // subject-switch blend drives both axes off one phase and this path is
    // never taken, which is why it looked correct there.
    //
    // Slot recalls have always synced. This is the same expectation applied to
    // the same kind of move.
    _send(0x0F, target, pt_preset, pt_preset, /*together=*/true);
    _state = STATE_MOVING_TO_POS;
    return true;
}

// ---------------------------------------------------------------------------
// stopLookAtMove()
// ---------------------------------------------------------------------------

void MountMotion::stopLookAtMove() {
    if (_state != STATE_LOOK_AT_MOVE && _state != STATE_LOOK_AT_PRE_AIM) return;
    _la_sl_arrived_ms = 0;   // or the next move inherits this one's clock
    // An axis being jogged belongs to the jog — CV tracking or the joystick —
    // not to this move, so the move ending does not stop it.  This stopped all
    // four: under CV tracking that cut pan/tilt off at every rail end until the
    // next jog restarted them, a stutter in a live shot.  Left running, the
    // mount carries on as a jog, under the jog's own dead-man (_watchSticks).
    //
    // The tracker's axes are update()'s to stop, now that the state has changed
    // (see _tracking()).
    _dropMove();
    _state = _sticksHeld() ? STATE_JOGGING : STATE_IDLE;
}

// ---------------------------------------------------------------------------
// _updatePreAim()  — called from update() while STATE_LOOK_AT_PRE_AIM
//
// Waits for pan and tilt to reach the start positions startLookAtMove() sent
// them to, then starts the slider and transitions to STATE_LOOK_AT_MOVE.
// ---------------------------------------------------------------------------

void MountMotion::_updatePreAim() {
    int32_t err[2];
    for (int i = AXIS_PAN; i <= AXIS_TILT; i++) {
        err[i] = labs(_glide[i].target - _stepper[i]->getPosition());
        // Settled = arrived, or as good as.  (No move left at all: the subject
        // was dropped on the way, and the slider goes without one.  Not GOING
        // yet: it is on its way through, to come back from the other side.)
        if (_glide[i].stage == Glide::NONE) continue;
        if (err[i] > PRE_AIM_STEPS || _glide[i].stage != Glide::GOING) return;
    }

    // Pan/tilt are on target.  Start the slider.
    Serial.printf("[LookAt] Pre-aim done (pan_err=%ld tilt_err=%ld) — starting slider\n",
                  (long)err[AXIS_PAN], (long)err[AXIS_TILT]);
    _sendSlider(_la_stored_s_end, _la_stored_sl_preset);
    _la_last_update_ms = millis();
    _state             = STATE_LOOK_AT_MOVE;
}

// ---------------------------------------------------------------------------
// _updateLookAt()  — called from update() every LOOK_AT_INTERVAL_MS
// ---------------------------------------------------------------------------

// Where the camera sits when the slider reads cx mm along the rail.  The rail
// may climb: at 21 degrees it rises 358 mm per metre, so the camera is neither
// at the along-rail distance the slider reports nor at a constant height.  The
// solver in the .ino resolves this the same way (slider_world_pos); both must
// agree or a subject is solved in one frame and tracked in another.
void MountMotion::_railWorldPos(float cx, float *wx, float *wy) const {
    float t = _slider_tilt_deg * (float)DEG_TO_RAD;
    *wx = cx * cosf(t);
    *wy = cx * sinf(t);
}

void MountMotion::_updateLookAt(bool check_slider_arrival) {
    uint32_t now = millis();
    if (now - _la_last_update_ms < LOOK_AT_INTERVAL_MS) return;
    _la_last_update_ms = now;

    // 1. Current slider position in mm
    int32_t sl_phys = _stepper[AXIS_SLIDER]->getPosition();
    float cx = (float)sl_phys * _slider_mm_per_step;
    // Undo orientation: the stepper position is in motor-frame (possibly inverted).
    // We want world-frame mm along the rail (always positive from home).
    if (_slider_invert) cx = -cx;

    // No subject: the operator has the joystick and owns pan/tilt.  Everything
    // between here and the slider-arrival check is about aiming, and aiming at
    // nothing would fight the jog for the axes — so skip it and let the move
    // run on as a slider move that happens to have started as a look-at.
    bool aiming = (_la_subject_id != 0xFF);

    // The first tick of a slide by hand, or after the swing.
    if (aiming && !_hasHead()) _takeHead();

    // 2. Where the camera has to point, from this rail position
    float wx, wy;
    _railWorldPos(cx, &wx, &wy);

    // 3. Required pan/tilt angles (world frame).  During a subject switch this
    //    is the smoothstep applied to the ANGLES rather than to the subject
    //    point — see _laAimNow().  Both endpoints are re-derived at the rail
    //    position just computed, so the rail is still tracked throughout.
    float pan_deg, tilt_deg;
    _laAimNow(cx, wx, wy, &pan_deg, &tilt_deg);

    // 4. Convert world-frame angles to target step counts via session reference
    int32_t pan_target  = (int32_t)((pan_deg  - _pan_ref_deg)  / _pan_deg_per_step);
    int32_t tilt_target = (int32_t)((tilt_deg - _tilt_ref_deg) / _tilt_deg_per_step);

    // Apply orientation inversions
    if (_pan_invert)  pan_target  = -pan_target;
    if (_tilt_invert) tilt_target = -tilt_target;

    // ── Rate-limited serial debug (every 500 ms) ─────────────────────────────
    static uint32_t _la_dbg_ms = 0;
    if (now - _la_dbg_ms >= 500) {
        _la_dbg_ms = now;
        int32_t pan_pos  = _stepper[AXIS_PAN ]->getPosition();
        int32_t tilt_pos = _stepper[AXIS_TILT]->getPosition();
        float pan_err  = (float)(pan_target  - pan_pos);
        float tilt_err = (float)(tilt_target - tilt_pos);
        float sx_now, sy_now, sz_now;
        _laSubjectNow(&sx_now, &sy_now, &sz_now, nullptr);
        Serial.printf("[LA] sl_phys=%ld  cx=%.1fmm  subj=(%.1f,%.1f,%.1f)\n",
                      (long)sl_phys, cx,
                      sx_now, sy_now, sz_now);
        Serial.printf("[LA] rail=(%.1f,%.1f)  pan=%.3f° tilt=%.3f°  blend=%.2f\n",
                      wx, wy, pan_deg, tilt_deg, _laBlendPhase());
        Serial.printf("[LA] ref: pan_ref=%.3f° tilt_ref=%.3f°\n",
                      _pan_ref_deg, _tilt_ref_deg);
        Serial.printf("[LA] pan_tgt=%ld pos=%ld err=%.0f | tilt_tgt=%ld pos=%ld err=%.0f\n",
                      (long)pan_target, (long)pan_pos, pan_err,
                      (long)tilt_target, (long)tilt_pos, tilt_err);
        Serial.printf("[LA] slider moving=%d\n", (int)_stepper[AXIS_SLIDER]->isMoving);
    }
    // ─────────────────────────────────────────────────────────────────────────

    // 5. Drive both axes toward it.  A switch of subject needs nothing more to
    //    keep pan and tilt together: they follow one curve.  Until 2026-12-22 the
    //    axis with less left to go was also held back in proportion.  From the
    //    days when the aim stepped to the new subject, that let it trail further
    //    behind than the tracker otherwise does, so the tilt dipped and surged as
    //    a switch took over a head that was moving: 9.2 deg/s, 4.6, 8.8.
    if (aiming) {
        _driveTowardTarget(AXIS_PAN,  pan_target,  _la_max_steps_s[0]);
        _driveTowardTarget(AXIS_TILT, tilt_target, _la_max_steps_s[1]);
    }

    // 6. Detect slider arrival — transition to IDLE when slider finishes.
    // Its move is over once it stands on its destination, which it may do from
    // the very first tick (the arrow toward the limit the slider is already at).
    if (check_slider_arrival) {
        if (_glide[AXIS_SLIDER].stage == Glide::NONE) {
            // The slider arriving does not mean the SHOT has arrived.
            //
            // The tracking ends with the move, so ending here cut pan and tilt
            // off wherever they happened to be.  Switch subject near
            // the end of a rail move and the slider would reach the limit
            // part-way through the turn, leaving the camera pointing between
            // two people — which on a panel is a shot of nobody.
            //
            // So the move ends when the AIM has arrived, not when the rail has.
            // The slider is stationary by now, so the target angles are static
            // apart from the blend, and pan/tilt close on them in their own
            // time.  In ordinary use the aim is already there — the camera has
            // been tracking all the way along — so this changes nothing about a
            // move that had no switch in it.
            const int32_t aim_tol =
                (int32_t)(LOOK_AT_AIM_ARRIVE_DEG / _pan_deg_per_step);
            int32_t pan_err  = labs(pan_target  - _stepper[AXIS_PAN ]->getPosition());
            int32_t tilt_err = labs(tilt_target - _stepper[AXIS_TILT]->getPosition());
            bool blending    = aiming && _laBlendPhase() < 1.0f;
            // With no subject there is nothing for the aim to arrive AT, so the
            // move ends on the rail alone — waiting would hang until the
            // timeout while the operator held a perfectly deliberate frame.
            bool aim_there   = !aiming ||
                               (pan_err <= aim_tol && tilt_err <= aim_tol);

            if (_la_sl_arrived_ms == 0) _la_sl_arrived_ms = now;
            // The wait is counted from whichever came LAST, the rail arriving
            // or the switch's own end.  It used to start on the rail alone and
            // be sized to outlast the longest switch there was, 6.8 s; with the
            // dial timing a switch, a slow one can run for half a minute, and a
            // clock started on the rail would cut it off part-way through —
            // the camera left between two people that this wait exists to
            // prevent.  Waiting for the blend itself costs nothing: it ends at
            // a time known in advance.
            uint32_t clock_from = _la_sl_arrived_ms;
            if (_la_blend_ms != 0) {
                uint32_t blend_end = _la_blend_start_ms + _la_blend_ms;
                if ((int32_t)(blend_end - clock_from) > 0) clock_from = blend_end;
            }
            bool waited_long_enough =
                (int32_t)(now - clock_from) >= (int32_t)LOOK_AT_AIM_FINISH_MAX_MS;

            if ((!blending && aim_there) || waited_long_enough) {
                Serial.printf("[LA] Slider arrived at phys=%ld (dest=%ld); "
                              "aim pan_err=%ld tilt_err=%ld after %lums%s — ending look-at\n",
                              (long)sl_phys, (long)_glide[AXIS_SLIDER].target,
                              (long)pan_err, (long)tilt_err,
                              (unsigned long)(now - _la_sl_arrived_ms),
                              waited_long_enough && !aim_there ? " (TIMED OUT)" : "");
                stopLookAtMove();
            }
        } else {
            _la_sl_arrived_ms = 0;   // still travelling; the clock starts on arrival
        }
    }
}

// ---------------------------------------------------------------------------
// _driveTowardTarget()  — velocity controller for one axis (PAN or TILT)
//
// Called every 20 ms.  Computes a signed speed and applies it via
// setMaxSpeed(signed) + rotateAsync() — see earlier note on why this pattern
// is used instead of overrideSpeed().
//
// Speed selection — the minimum of two profiles:
//
//   v_p   = (|err| / KP_STEPS) × max_speed   [P-proportional]
//   v_sqrt = sqrt(2 × acc × |err|)            [constant-deceleration stopping]
//
//   • For small errors (< ~156 steps): v_p < v_sqrt → P wins.
//     Motor speed is proportional to error — steady-state tracking of a
//     slowly-moving geometric target.
//
//   • For large errors (subject switch, > ~156 steps): v_sqrt < v_p → sqrt wins.
//     Speed is exactly what is needed to decelerate and arrive at the target
//     without overshoot.  The camera sweeps quickly to the new subject and
//     stops cleanly — no bounce.
//
// The crossover point (v_p == v_sqrt) is at:
//   err_crossover = 2·acc·KP_STEPS² / max_steps_s²
//                = v_max_braking · KP_STEPS / max_steps_s   (substituting acc formula)
//                = KP_STEPS · BRAKE_FACTOR                  (simplifying)
//
// Example (normal): KP_STEPS=5000, BRAKE_FACTOR=0.25 → crossover = 1250 steps ≈ 0.59°
//   • err > 1250: v_sqrt > v_p — motor runs at exactly v_max_braking toward target
//   • err < 1250: v_p < v_sqrt — speed is proportional to error (P-tracking)
//
// Because the braking distance from v_max_braking equals the crossover distance
// (by construction), the motor joins the P-region exactly as it reaches v_p speed
// — zero excess velocity, no overshoot.
//
// During a subject switch (slew mode), SLEW_BRAKE_FACTOR replaces BRAKE_FACTOR.
// Both v_max_braking and acc scale down proportionally so the profile stays
// self-consistent — the motor moves slower but still stops cleanly.
// (Reducing motor_acc while keeping v_max_braking the same would break stopping.)
// ---------------------------------------------------------------------------

void MountMotion::_driveTowardTarget(int axis, int32_t target, float max_steps_s) {
    float err     = (float)(target - _stepper[axis]->getPosition());
    float abs_err = fabsf(err);

    // Proportional speed: tracks a slowly-moving target; clamped to max.
    float v_p = (abs_err / (float)LOOK_AT_KP_STEPS) * max_steps_s;
    if (v_p > max_steps_s) v_p = max_steps_s;

    // Square-root braking speed: fastest speed that allows stopping at target
    // without overshoot.
    //
    // LOOK_AT_BRAKE_FACTOR caps the peak speed for subject switches / large
    // corrections as a fraction of max_pt_dps (90 deg/s).  Tracking during
    // a slider move is governed by the P-gain, not this cap, so raising it
    // does not make continuous tracking feel faster or more jerky.
    //   0.10 → ~9 deg/s,   very smooth (but can't track fast sliders)
    //   0.20 → ~18 deg/s,  smooth broadcast pan
    //   0.25 → ~22.5 deg/s (current — enough margin for 80 mm/s slider)
    //   0.40 → ~36 deg/s,  fast subject switch
    // During a subject switch (slew mode), limit peak speed so the camera ramps
    // up gently rather than lurching to the new target.
    //
    // IMPORTANT: we reduce v_max_braking (not motor_acc) so that acc scales
    // down proportionally.  The v_sqrt stopping profile assumes deceleration = acc;
    // if we instead set motor_acc = acc * small_factor while keeping v_max_braking
    // the same, the motor needs (1/factor)× the designed braking distance to stop,
    // causing massive overshoot.  Reducing v_max_braking keeps the physics
    // self-consistent: the motor moves slower but always stops cleanly at target.
    //
    // LOOK_AT_BRAKE_FACTOR      = 0.25  → normal peak ≈ 22.5 deg/s
    // LOOK_AT_SLEW_BRAKE_FACTOR = 0.10  → slew peak   ≈  9   deg/s  (gentle)
    //
    // Two conditions trigger slew mode — either is sufficient:
    //   1. abs_err > KP_STEPS × BRAKE_FACTOR (1250 steps) — catches the full
    //      sqrt-braking phase; the old KP_STEPS threshold left 1250–5000 steps
    //      at full speed, causing jerk during mid-move subject switches.
    //   2. _la_slew_grace is open — from a switch of subject until it has
    //      settled (_blendFrom()), keeps motion gentle as error shrinks into the
    //      P-control region.
    // These are FRACTIONS of max_pt_deg_s, and max_pt_deg_s just halved: the
    // controller used to be handed 90 deg/s, a speed the library silently
    // clamps away (see AXIS_MAX_STEPS_S), and is now handed the 46.875 it can
    // actually reach.  Left at 0.25 and 0.15 the absolute caps would have
    // halved with it — 22.5 -> 11.7 deg/s for ordinary tracking, which is
    // below what an 80 mm/s slider needs and would have shown up as the camera
    // falling behind the rail rather than as anything to do with switching.
    //
    // Re-expressed to keep the same deg/s they have always meant:
    //     0.48  x 46.875 = 22.5 deg/s   (was 0.25 x 90)
    //     0.288 x 46.875 = 13.5 deg/s   (was 0.15 x 90)
    constexpr float LOOK_AT_BRAKE_FACTOR       = 0.48f;
    constexpr float LOOK_AT_SLEW_BRAKE_FACTOR  = 0.288f;

    // 1250 steps, stated outright.  It used to be KP x BRAKE_FACTOR, which
    // silently rode along with any change to the cap above — the threshold is
    // a distance and has no reason to move when a speed does.
    constexpr float LOOK_AT_SLEW_ERR_THRESHOLD = 1250.0f;

    // How much faster the motor ramps UP to peak speed compared to the braking
    // curve's deceleration rate.  The braking curve (v_sqrt) is computed from acc
    // and governs the final approach — it is unaffected by this multiplier.
    // A higher value lets the camera get moving immediately after a subject switch
    // without reducing peak speed.  Safe to raise because:
    //   • Higher stepper acc makes the braking curve more conservative (shorter
    //     braking distance needed), so it cannot cause overshoot.
    //   • During an active slider move the angular target shifts every 20 ms,
    //     so any transient overshoot self-corrects on the very next tick.
    // 3.0 = ramps to peak speed ~3× faster than the minimum needed to stop cleanly.
    constexpr float LOOK_AT_SLEW_ACCEL_BOOST   = 3.0f;

    bool in_slew = (abs_err > LOOK_AT_SLEW_ERR_THRESHOLD)
                || _la_slew_grace.is_open(millis());

    // While a blend is running the BLEND governs.  Its cap is derived from the
    // curve's own peak rate, so the camera can follow the shape instead of
    // saturating against a flat limit and turning it back into a rectangle.
    // The fixed caps still apply everywhere else, where a step input is still
    // possible and there is a lurch to prevent.
    float fixed_brake = in_slew ? LOOK_AT_SLEW_BRAKE_FACTOR : LOOK_AT_BRAKE_FACTOR;
    float effective_brake = fixed_brake;

    // The blend's cap does not simply STOP when the blend does.
    //
    // Letting it revert on the instant was a cliff: for a 25 degree switch the
    // cap went from 0.394 to 0.15 in one tick — 35.5 deg/s to 13.5 — at exactly
    // the moment the setpoint stopped moving and while the camera was still
    // running to close its following error.  The camera was clamped from full
    // speed to a third of it between two control ticks.  One speed, then the
    // next, with nothing in between: which is what an operator sees as a sharp
    // ease OUT, and is the same fault as the step it replaced, moved to the
    // other end of the move.
    //
    // So it hands back gradually, on the same smoothstep the aim itself uses,
    // across the settle window.  By the time the fixed cap is fully in force the
    // camera has arrived and the cap does not bind, so the handover is invisible
    // whichever way it goes — and it does go both ways: a very small turn blends
    // slowly enough that its cap is BELOW the fixed one, and then this ramps up.
    //
    // And it is never below the cap ordinary tracking runs at.  The dial times
    // the SWITCH; the rail still moves underneath it, and the camera has to
    // keep up with that too.  A cap sized for a slow dial's peak alone — 6.5
    // deg/s at 5 deg/s — would let tracking fall behind for the whole of a
    // switch that can now last half a minute.  The setpoint is smooth, so the
    // extra room is only ever used to follow it, never to rush ahead of it.
    if (_la_blend_ms != 0 && _la_blend_brake > 0.0f) {
        float blend_brake  = fmaxf(_la_blend_brake, LOOK_AT_BRAKE_FACTOR);
        uint32_t now_ms    = millis();
        uint32_t blend_end = _la_blend_start_ms + _la_blend_ms;
        if ((int32_t)(now_ms - blend_end) < 0) {
            effective_brake = blend_brake;                      // still blending
        } else {
            uint32_t since = now_ms - blend_end;
            if (since < LOOK_AT_SLEW_SETTLE_MS) {
                float u = (float)since / (float)LOOK_AT_SLEW_SETTLE_MS;
                float e = u * u * (3.0f - 2.0f * u);            // smoothstep
                effective_brake = blend_brake
                                + (fixed_brake - blend_brake) * e;
            }
        }
    }
    float v_max_braking   = max_steps_s * effective_brake;

    // acc is derived so braking_distance == P/sqrt crossover distance.
    //   acc = v_max_braking · max_steps_s / (2·KP_STEPS)
    // This value is used for the v_sqrt braking curve only.  The stepper itself
    // is given a boosted acceleration so it reaches v_max_braking faster, while
    // the braking profile (and therefore stopping accuracy) is unchanged.
    float acc        = (v_max_braking * max_steps_s) / (2.0f * LOOK_AT_KP_STEPS);

    // Bounded by what the CURVE needs, while a curve is running.
    //
    // acc above comes from the braking geometry alone and knows nothing about
    // the trajectory: it is 469 deg/s^2, and x3 for the slew boost, 1406.  A
    // 90 degree switch's smoothstep peaks at 47.  So the motor is allowed to
    // change speed thirty times faster than anything is asking it to, and at
    // 1406 deg/s^2 one 20 ms control tick permits a 28 deg/s step — the whole
    // plateau, between two ticks.
    //
    // A FLAT limit was the obvious fix and is the wrong one.  What a smoothstep
    // demands is 6 x travel / duration^2, and small turns are the greedy ones
    // because their duration is short: a 5 degree switch needs 333 deg/s^2
    // where a 90 degree one needs 47.  Any flat number low enough to help the
    // big turns clips the small ones — reintroducing at the small end exactly
    // the clipping just removed at the large end.
    //
    // So it is derived per switch from that curve, with headroom, and only ever
    // taken when it is the SMALLER of the two.  It cannot clip: it is computed
    // from the very trajectory it is bounding.
    //
    // The limit applies to the braking curve as well as the stepper, because
    // v_sqrt assumes deceleration == acc; hold the motor to less than the curve
    // assumed and it overshoots the target instead of stopping on it.  That is
    // also where the benefit shows up — a gentler acc means braking starts
    // further out, which is a longer, softer arrival.
    float dps_axis = (axis == AXIS_PAN) ? _pan_deg_per_step : _tilt_deg_per_step;
    if (_la_blend_accel > 0.0f && dps_axis > 0.0f) {
        float acc_limit = _la_blend_accel / dps_axis;      // deg/s^2 -> steps/s^2
        if (acc > acc_limit) acc = acc_limit;
    }

    float stepper_acc = in_slew ? (acc * LOOK_AT_SLEW_ACCEL_BOOST) : acc;

    float v_sqrt = sqrtf(2.0f * acc * abs_err);
    if (v_sqrt > v_max_braking) v_sqrt = v_max_braking;

    // Use the smaller of the two: P for steady tracking, sqrt for large-error braking.
    float abs_speed = (v_p < v_sqrt) ? v_p : v_sqrt;

    int32_t signed_spd;
    if      (err >  0.5f) signed_spd =  (int32_t)abs_speed;
    else if (err < -0.5f) signed_spd = -(int32_t)abs_speed;
    else                  signed_spd = 0;

    _takeAxis(axis);
    _la_driving[axis] = true;
    noInterrupts();
    _stepper[axis]->setMaxSpeed(signed_spd);
    _stepper[axis]->setAcceleration((uint32_t)(stepper_acc > 0.0f ? stepper_acc : 1.0f));
    _stepper[axis]->rotateAsync();
    interrupts();
}

// ===========================================================================
// v2 — Calibration support setters / getters
// ===========================================================================

void MountMotion::setDegPerStep(float pan_dps, float tilt_dps) {
    if (pan_dps  > 0.0f) _pan_deg_per_step  = pan_dps;
    if (tilt_dps > 0.0f) _tilt_deg_per_step = tilt_dps;
}

void MountMotion::setSliderMmPerStep(float mm_per_step) {
    if (mm_per_step > 0.0f) _slider_mm_per_step = mm_per_step;
}

void MountMotion::setLookAtRef(float pan_ref_deg, float tilt_ref_deg) {
    _pan_ref_deg  = pan_ref_deg;
    _tilt_ref_deg = tilt_ref_deg;
    _ref_set      = true;
    _setFlag(FLAG_REF_SET);
    Serial.printf("[SetRef] pan_ref=%.4f°  tilt_ref=%.4f°\n",
                  pan_ref_deg, tilt_ref_deg);
}

float MountMotion::getPanDeg() const {
    if (!_ref_set) return 0.0f;
    float steps = (float)_stepper[AXIS_PAN]->getPosition();
    if (_pan_invert) steps = -steps;
    return _pan_ref_deg + steps * _pan_deg_per_step;
}

float MountMotion::getTiltDeg() const {
    if (!_ref_set) return 0.0f;
    float steps = (float)_stepper[AXIS_TILT]->getPosition();
    if (_tilt_invert) steps = -steps;
    return _tilt_ref_deg + steps * _tilt_deg_per_step;
}

float MountMotion::getSliderMm() const {
    float steps = (float)_stepper[AXIS_SLIDER]->getPosition();
    if (_slider_invert) steps = -steps;
    return steps * _slider_mm_per_step;
}
