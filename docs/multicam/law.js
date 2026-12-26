// How fast the multicam tracker turns a head: the PC app's law, and what the
// lens has to do with it.
//
// The speed is in proportion to how far the person's head is from the target:
// `speed` degrees a second for half the picture's width, nothing at the target.
// That number is the Speed slider on each tile. The camera's focal length and
// its recording format (the 1080 crop included) set it, because they say how
// many degrees half the picture is; for a camera that reports neither, the
// operator does.
//
// A copy of pc_app/cv/follow_law.py, which says why each number is what it is.
// tools/test_multicam_drive.py runs the two against each other.
//
// Pure: no page, no browser.

// ---- what the camera shows ------------------------------------------------------

// Pixels across and down, and millimetres across.
export const SENSORS = [[4096, 2160, 18.96], [6144, 3456, 23.10]];

// How many millimetres of the sensor's width a recording format shows.
// Windowed is a crop, as many of its pixels as the picture has.
export function pictureMm(width, height, windowed) {
  const [across, down, mm] = width <= SENSORS[0][0] ? SENSORS[0] : SENSORS[1];
  const pixels = windowed ? width : Math.min(across, down * width / height);
  return pixels * mm / across;
}

// Degrees from the middle of the picture to its side, or null if the lens is
// not known. fmt: [width, height, windowed], or null: the widest 16:9 picture.
export function halfView(focalMm, fmt = null) {
  if (!focalMm || focalMm <= 0) return null;
  const [w, h, windowed] = fmt && fmt[0] > 0 && fmt[1] > 0 ? fmt : [3840, 2160, false];
  return Math.atan(pictureMm(w, h, windowed) / 2 / focalMm) * 180 / Math.PI;
}

// A recording format as people say it, a crop named where it makes the shot closer.
export function formatName(fmt) {
  if (!fmt || fmt[0] <= 0 || fmt[1] <= 0) return '';
  const [w, h, windowed] = fmt;
  if (w === 3840 && h === 2160) return 'UHD';
  if (w === 1920 && h === 1080) return windowed ? '1080 crop' : '1080';
  return w + 'x' + h;
}

// ---- the speed ------------------------------------------------------------------

export const FOLLOW_RATE = 2.0;      // deg/s for every degree the head is off the target
export const SPEED_MIN = 1.0;        // the Speed slider: deg/s for half the picture's width
export const SPEED_MAX = 100.0;
export const SPEED_BY_HAND = 20.0;   // ... for a camera that says nothing of its lens, until it is set

export const clampSpeed = v => Math.min(SPEED_MAX, Math.max(SPEED_MIN, v));

// One camera's Speed: what its lens makes it, and what the operator made of
// that. With a lens it goes with the zoom, `trim` times what the lens alone
// gives; without one it is `byHand`.
export class FollowSpeed {
  constructor(byHand = SPEED_BY_HAND) {
    this.half = null;          // degrees from the middle of the picture to its side
    this.byHand = clampSpeed(byHand);
    this.trim = 1.0;
    this.shot = '';            // the lens and the format in words
  }

  // What the camera says of its lens and of its picture; nothing: null.
  see(focalMm, fmt = null) {
    this.half = halfView(focalMm, fmt);
    this.shot = this.half === null ? '' : [focalMm + ' mm', formatName(fmt)].filter(Boolean).join(', ');
  }

  get automatic() { return this.half !== null && this.trim === 1.0; }

  get why() {
    if (this.half === null) return 'set by hand';
    return this.automatic ? this.shot : `${this.shot}, x${this.trim.toFixed(2)} by hand`;
  }

  get speed() {
    return clampSpeed(this.half === null ? this.byHand : this.trim * FOLLOW_RATE * this.half);
  }

  // Degrees from the middle of the picture to its side, for the braking. Without
  // a lens, what the speed set by hand says about it.
  get view() { return this.half === null ? clampSpeed(this.byHand) / FOLLOW_RATE : this.half; }

  // The operator moved the slider.
  set(speed) {
    if (this.half === null) this.byHand = clampSpeed(speed);
    else this.trim = clampSpeed(speed) / (FOLLOW_RATE * this.half);
  }
}

// ---- the law --------------------------------------------------------------------

export const MAX_JOG_VALUE = 1000;
export const DEADBAND_FRACTION = 0.004;  // nothing asked for an error this small (a share of the width)
export const BRAKE_DELAY_S = 0.2;        // loop delay allowed for when braking
export const FULL_SPEED_GAP_S = 0.125;   // positions of the head at least this often, or the speed comes down
export const JOG_EXPO_STRENGTH = 0.7;    // the Teensy's joystick curve, undone (MountMotion.cpp)

// Python's round(): halves to the even neighbour, as the PC tracker rounds.
function pyRound(x) {
  const r = Math.round(x);
  return Math.abs(x % 1) === 0.5 && r % 2 !== 0 ? r - 1 : r;
}

const cbrt = v => Math.sign(v) * Math.abs(v) ** (1 / 3);

// The mount's fastest pan/tilt speed, of its four ([deg/s, deg/s^2] each): its
// number (1-4), top speed and acceleration. Always this one: a dial left on
// the slowest would let anybody walk out of the picture.
export function fastest(presets) {
  let n = 0;
  presets.forEach(([v, a], i) => { if (v > presets[n][0] || (v === presets[n][0] && a >= presets[n][1])) n = i; });
  return [n + 1, presets[n][0], presets[n][1]];
}

// The Teensy's joystick curve: a jog's share of full stick (0-1) to the share
// of the preset's top speed it runs at.
export function jogExpo(x) {
  return (1 - JOG_EXPO_STRENGTH) * x + JOG_EXPO_STRENGTH * x ** 3;
}

// The share of full stick the Teensy turns into speed share s (0-1).
export function jogForSpeed(s) {
  if (s <= 0) return 0;
  if (s >= 1) return 1;
  const a = JOG_EXPO_STRENGTH, b = 1 - JOG_EXPO_STRENGTH;
  if (a <= 0) return s;
  const p = b / a, q = -s / a;                 // a x^3 + b x = s: one real root (Cardano)
  const r = Math.sqrt((q / 2) ** 2 + (p / 3) ** 3);
  return cbrt(-q / 2 + r) + cbrt(-q / 2 - r);
}

// deg/s for one axis whose head is errPx off the target, in a picture frameW
// pixels wide: `speed` for half the picture, no more than the mount can stop
// from or do (vmax deg/s, accel deg/s^2). view: degrees from the middle of the
// picture to its side; gap: seconds between positions of the head. Both axes
// are measured against the WIDTH: a pixel of tilt is as many degrees as one of
// pan.
export function axisSpeed(errPx, frameW, speed, view, vmax, accel, gap = 0) {
  const share = (Math.abs(errPx) - DEADBAND_FRACTION * frameW) / (frameW / 2);
  if (share <= 0 || vmax <= 0) return 0;
  let v = speed * share;
  if (gap > FULL_SPEED_GAP_S) v *= FULL_SPEED_GAP_S / gap;
  if (accel > 0) {
    const ad = accel * BRAKE_DELAY_S;
    v = Math.min(v, Math.sqrt(2 * accel * share * view + ad * ad) - ad);
  }
  return Math.sign(errPx) * Math.min(v, vmax);
}

// The jog that runs an axis at v deg/s, at a preset whose top speed is vmax.
export function jogAt(v, vmax) {
  if (vmax <= 0) return 0;
  return Math.sign(v) * pyRound(MAX_JOG_VALUE * jogForSpeed(Math.abs(v) / vmax));
}

// ---- what the mount is doing ----------------------------------------------------

export const AT_REST_DPS = 0.1;          // slower than this, deg/s, it is as good as standing
// Turned this far (pan, tilt, in degrees) since the person was last at the
// target: they are in another camera's picture.
export const TOO_FAR = [360.0, 120.0];

// What one axis is doing, going by the speeds it was asked for. It is for
// stopping: a jog of nothing stops the motors dead, whatever their speed, so an
// axis is brought to rest with the smallest jog there is, which the mount slows
// down to at its own acceleration.
export class Ramp {
  constructor() {
    this.v = this.want = this.accel = this.t = 0;
    this.turned = 0;           // degrees, since it was last set to 0: see TOO_FAR
  }

  // deg/s at the moment.
  at(now) {
    const dt = Math.max(0, now - this.t), was = this.v, most = this.accel * dt;
    this.t = now;
    this.v += Math.min(most, Math.max(-most, this.want - was));
    this.turned += (was + this.v) / 2 * dt;
    return this.v;
  }

  // It has been sent a jog for v deg/s, to be reached at accel.
  ask(v, accel, now) {
    this.at(now);
    this.want = v;
    this.accel = accel;
    if (accel <= 0) this.v = v;
  }

  // It was stopped dead, or has stopped by itself.
  stopped() { this.v = this.want = 0; }

  // The jog that brings it to rest: 0 once it is.
  restingJog(now) {
    const v = this.at(now);
    return Math.abs(v) < AT_REST_DPS ? 0 : Math.sign(v);
  }
}

// How often positions of the head come: the seconds from one to the next,
// evened out.
export class Pace {
  constructor() { this.gap = 0; this.last = null; }

  fresh(now) {
    if (this.last !== null) this.gap += 0.3 * (Math.min(0.5, now - this.last) - this.gap);
    this.last = now;
    return this.gap;
  }
}
