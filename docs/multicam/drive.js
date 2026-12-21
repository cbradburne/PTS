// Moving the mounts: what each PTS camera's mount is sent, round by round.
//
// The speed law, the pacing and the stop when a person is lost are the PC
// tracker's (pc_app/cv/tracking_loop.py), mirrored here; its numbers are read
// from its source by tools/test_multicam_drive.py, and the speed law is run
// against the Python function on the same inputs, so the two cannot drift
// apart unnoticed. Its notes say why each number is what it is.
//
// A jog is pan and tilt only, as the PC tracker's are (the axis mask 0x03,
// added by the hub's page): it never touches a slider or a zoom, and a slide
// under way carries on.
//
// THE STOPS. The mount stops by itself 0.5 s after its last jog
// (JOG_WATCHDOG_MS in MountMotion.cpp), so whatever happens to this page, the
// link or the hub, a mount cannot run on. The stops sent here only make it
// sooner, and are sent only to a mount this page has set moving, while it
// can still be moving: a pan/tilt jog, a zero one too, drops a look-at subject
// the operator has chosen since (the Teensy's CMD_JOG, mask 0x03).
//
// Pure: no page, no browser. tools/test_multicam_drive.py runs it in node.

// Mirrored from pc_app/cv/tracking_loop.py: tools/test_multicam_drive.py checks.
export const TRACK_SPEED_DPS = 5.0;     // deg/s for an error of half the window's width, per unit of speed
export const DEADBAND_FRACTION = 0.004; // nothing sent for an error this small (a share of the width)
export const BRAKE_PX_PER_DEG = 250.0;  // the tightest shot assumed when braking, at 1280 px wide
export const BRAKE_DELAY_S = 0.2;       // loop delay allowed for when braking
export const JOG_EXPO_STRENGTH = 0.7;   // the Teensy's joystick curve, undone (MountMotion.cpp)
export const MAX_JOG_VALUE = 1000;
export const JOG_RATE_HZ = 20;          // at most this many jogs a second to one mount
export const LOST_STOP_S = 0.35;        // lost this long: one stop
export const DEFAULT_GAIN = 2.0;        // DEFAULT_GAIN_PAN and _TILT: the CV window's sliders at 20
export const GAIN_MIN = 0.1, GAIN_MAX = 10.0;   // ... which run 1-100

// The mount's own pan/tilt speed presets until it reports them (deg/s,
// deg/s^2; MountMotion.cpp DEFAULT_PT_PRESETS): presets 1-4.
export const DEFAULT_PT_PRESETS = [[1, 1], [5, 5], [10, 10], [15, 15]];

// After its last moving jog, a mount stops by itself within the Teensy's jog
// watchdog (0.5 s); a stop sent later than this only drops a look-at subject.
export const STOP_WORTH_S = 0.75;

// Python's round(): halves to the even neighbour, as the PC tracker rounds.
function pyRound(x) {
  const r = Math.round(x);
  return Math.abs(x % 1) === 0.5 && r % 2 !== 0 ? r - 1 : r;
}

const cbrt = v => Math.sign(v) * Math.abs(v) ** (1 / 3);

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

// One axis's jog for an error of errPx in a picture frameW pixels wide: the
// speed TRACK_SPEED_DPS sets, no more than the mount can stop from or the
// preset can do (vmax deg/s, accel deg/s^2), as the stick share that makes it.
// Both axes are measured against the WIDTH: a pixel of tilt is as many degrees
// as a pixel of pan.
export function axisJog(errPx, gain, frameW, vmax, accel) {
  const d = Math.abs(errPx) - DEADBAND_FRACTION * frameW;
  if (d <= 0 || vmax <= 0) return 0;
  let v = gain * TRACK_SPEED_DPS * d / (frameW / 2);
  if (accel > 0) {
    const dDeg = d / (BRAKE_PX_PER_DEG * frameW / 1280);
    const ad = accel * BRAKE_DELAY_S;
    v = Math.min(v, Math.sqrt(2 * accel * dDeg + ad * ad) - ad);
  }
  const s = Math.min(1, v / vmax);
  const j = pyRound(MAX_JOG_VALUE * jogForSpeed(s));
  return errPx < 0 ? -j : j;
}

export const clampGain = g => Math.min(GAIN_MAX, Math.max(GAIN_MIN, Number.isFinite(g) ? g : DEFAULT_GAIN));

// One camera's mount: what to send it this round, if anything. A jog is
// [pan, tilt] in stick units; pan right and tilt UP are positive (the PC
// tracker sends the tilt error negated: a head below the target tilts down).
export class Drive {
  constructor() {
    this.gain = DEFAULT_GAIN;
    this.last = null;         // the last jog sent, [pan, tilt]; null: none since the pick
    this.movedAt = null;      // when the last moving jog went
    this.due = 0;             // when the next jog may go (JOG_RATE_HZ)
    this.lostStopped = false; // the stop for this loss has gone
    this.wantsTake = false;   // picked: the hub is asked for the camera before its next jog
    this.held = false;        // taken from the hub, and not let go or released since
    this.pt = 0;              // the preset its jogs are worked out for (1-4); 0: not known yet
    this.jogs = 0;            // sent, for the page
    this.stops = 0;
  }

  // Could the mount still be moving on this page's account?
  moving(now) {
    return this.movedAt !== null && now - this.movedAt < STOP_WORTH_S;
  }

  // A new person to follow: the first round sends whatever it decides, a zero
  // too, which hands the head over from a look-at subject (as a pick on the
  // PC does).
  pick() {
    this.last = null;
    this.lostStopped = false;
    this.wantsTake = true;
  }

  // The round's decision for a camera that may move. c is the follower:
  // { state, err: [ex, ey], moving: [pan, tilt], size: [w, h], lostFor };
  // preset is [vmax, accel] for the mount's active pan/tilt preset. Returns
  // the jog to send, or null to send nothing.
  round(c, preset, now) {
    if (c.state === 'following') {
      this.lostStopped = false;
      const [w] = c.size, [vmax, accel] = preset;
      const pan = c.moving[0] ? axisJog(c.err[0], this.gain, w, vmax, accel) : 0;
      const tilt = c.moving[1] ? axisJog(c.err[1], this.gain, w, vmax, accel) : 0;
      // Holding: one stop, then nothing; the radio carries no stream of zeros.
      if (!pan && !tilt && this.last && !this.last[0] && !this.last[1]) return null;
      if (now < this.due) return null;
      this.due += 1 / JOG_RATE_HZ;
      if (this.due < now) this.due = now + 1 / JOG_RATE_HZ;
      return this._sent([pan, -tilt], now);
    }
    if (c.state === 'searching') {
      // Nothing from the last position. For LOST_STOP_S the mount carries on
      // as it was going, then it is stopped, once.
      if (!this.lostStopped && c.lostFor >= LOST_STOP_S) {
        this.lostStopped = true;
        return this.stop(now);
      }
      return null;
    }
    return this.stop(now);    // idle, or given up
  }

  // A stop, if the mount may still be moving on this page's account; else null.
  stop(now) {
    if (!this.moving(now)) return null;
    this.stops += 1;
    return this._sent([0, 0], now);
  }

  // The mount stopped by itself, or can no longer be told anything: forget it
  // was moving, so no stop goes later to drop a subject chosen since.
  forget() {
    this.movedAt = null;
    this.last = null;
  }

  _sent(jog, now) {
    this.last = jog;
    if (jog[0] || jog[1]) this.movedAt = now;
    else this.movedAt = null;
    this.jogs += 1;
    return jog;
  }
}

// The pan/tilt preset a mount runs a jog at: its own, once it has said, else
// the firmware's.
export function presetOf(m) {
  const i = (m && m.pt) - 1;
  if (!(i >= 0 && i < 4)) return null;
  const own = m.presets && m.presets[i];
  return own && own[0] > 0 ? own : DEFAULT_PT_PRESETS[i];
}

// Why the mounts may not move now, as the page says it, or '' when they may.
const STILL = {
  off: 'Move mounts is off',
  link: 'the hub’s page is not answering',
  hub: 'the hub’s page is not connected to the hub',
  hidden: 'this page is hidden',
  recording: 'the picture is a recording',
  picture: 'no picture is arriving',
  slow: 'too few detection rounds a second to steer by',
};

// Rounds a second below which no mount is moved (engine.js measures them). A
// mount stops by itself 0.5 s after its last jog, so with fewer it would go in
// jerks; and the speed law above allows for a picture BRAKE_DELAY_S old, not
// for one half a second old, so it would swing past the person and back.
export const MIN_ROUNDS_PER_S = 4;

// Why this page cannot see well enough to move a mount, a STILL key, or ''.
//   hidden  the page is: its rounds slow to a crawl
//   kind    the picture's source: 'camera', 'recording', or '' for none. The
//           people in a recording are not in the room.
//   live    the camera is sending pictures (its track neither ended nor muted)
//   slow    fewer rounds than MIN_ROUNDS_PER_S
export function blindness({ hidden, kind, live, slow }) {
  if (hidden) return 'hidden';
  if (kind === 'recording') return 'recording';
  if (kind !== 'camera' || !live) return 'picture';
  return slow ? 'slow' : '';
}

// Every camera's mount: when it may move, and the stops when it may not.
//   send(cam, [pan, tilt], pt) -> true once handed to the hub's page. pt: the
//                                 preset the jog was worked out for
//   take(cam), letGo(cam)      -> likewise
// The hub moves a camera only while it holds it for this page. This page takes
// it before the first jog after a pick (or after Move mounts is switched on),
// and lets it go when it has finished with it: released, given up, its window
// gone from the layout, Move mounts off. A pause (this page hidden, the hub
// not connected, no speed known) keeps it: the same person, the same camera,
// when it ends. Moved by anyone else, the hub lets it go itself (released()),
// and nothing goes to it again until someone picks: a camera this page does
// not hold is sent nothing at all.
// link: { ok, hub, mounts: { cam: { pt, presets } } } (link.js); blind: why the
// page cannot see well enough to move anything, or '' (blindness()).
export class Mover {
  constructor({ send = () => false, take = () => false, letGo = () => false, log = () => {} } = {}) {
    this.send = send;
    this.take = take;
    this.letGo = letGo;
    this.log = log;
    this.armed = false;
    this.drives = new Map();      // PTS camera -> Drive
    this.picks = new Map();       // PTS camera -> its follower's picks, last seen
    this.still = 'off';           // why nothing moves ('' when it may), a STILL key
    this.gains = new Map();       // PTS camera -> its speed, kept over layout changes
  }

  drive(cam) {
    if (!this.drives.has(cam)) {
      const d = new Drive();
      if (this.gains.has(cam)) d.gain = this.gains.get(cam);
      this.drives.set(cam, d);
    }
    return this.drives.get(cam);
  }

  setGain(cam, g) {
    const v = clampGain(g);
    this.gains.set(cam, v);
    this.drive(cam).gain = v;
    return v;
  }

  gain(cam) { return this.gains.has(cam) ? this.gains.get(cam) : DEFAULT_GAIN; }

  // Switched on, every camera already following hands the head over on its
  // next round, as a fresh pick does.
  arm(on, now) {
    on = !!on;
    if (on === this.armed) return;
    this.armed = on;
    if (on) for (const d of this.drives.values()) d.pick();
    this.log(on ? 'Move mounts: on' : 'Move mounts: off');
  }

  _why(link, blind) {
    if (!this.armed) return 'off';
    if (!link || !link.ok) return 'link';
    if (!link.hub) return 'hub';
    return blind;
  }

  _note(why) {
    if (why === this.still) return;
    if (this.armed && why && why !== 'off') this.log('Mounts still: ' + STILL[why]);
    else if (this.armed && !why && this.still && this.still !== 'off') this.log('Mounts may move again');
    this.still = why;
  }

  // A jog goes only to a camera the hub holds for this page.
  _send(cam, d, jog, why) {
    if (!jog) return;
    if (!d.held) { d.forget(); return; }      // the hub let it go: nothing until a pick
    if (!this.send(cam, jog, d.pt)) { d.forget(); return; }
    if (!jog[0] && !jog[1] && why) this.log(`PTS ${cam}: stopped — ${why}`);
  }

  // Finished with the camera: a stop if it may be moving, then the hub may
  // have it back. Let go by this page, not by the hub, it may be taken again
  // without a pick (its window back in the layout, still following). With the
  // hub not connected it is kept until it can be told: a let-go that went
  // nowhere would leave the camera held, and refused to another tracker.
  _finish(cam, d, link, now, why) {
    this._send(cam, d, d.stop(now), why);
    if (!d.held || !link.hub) return;
    d.held = false;
    d.wantsTake = true;
    this.letGo(cam);
    this.log(`PTS ${cam}: let go — ${why}`);
  }

  // The hub let the camera go: someone else moved it. Nothing more goes to it,
  // a stop neither (that would undo what they did).
  released(cam) {
    const d = this.drives.get(cam);
    if (!d) return;
    d.forget();
    d.held = false;
    d.wantsTake = false;
  }

  // After every detection round: followers is the engine's (PTS camera ->
  // Follower). The only place a mount is set moving.
  round(followers, link, blind, now) {
    const why = this._why(link, blind);
    this._note(why);
    for (const [cam, f] of followers) {
      const d = this.drive(cam);
      if (f.picks !== this.picks.get(cam)) { this.picks.set(cam, f.picks); d.pick(); }
      if (!link || !link.ok) { d.forget(); continue; }    // it stops by itself
      if (why === 'off') { this._finish(cam, d, link, now, STILL.off); continue; }
      if (f.state === 'idle' || f.state === 'lost') {
        this._finish(cam, d, link, now, f.state === 'idle' ? 'released' : 'given up');
        continue;
      }
      const m = link.mounts && link.mounts[cam];
      const preset = presetOf(m);
      if (why || !preset) { this._send(cam, d, d.stop(now), why ? STILL[why] : 'the hub has not said its speed'); continue; }
      d.pt = m.pt;
      const jog = d.round(f, preset, now);
      if (jog && f.state === 'following' && d.wantsTake) {
        if (!this.take(cam)) { d.forget(); continue; }
        d.wantsTake = false;
        d.held = true;
        this.log(`PTS ${cam}: taken — the hub moves it for this page until someone else does`);
      }
      this._send(cam, d, jog, f.state === 'searching' ? `lost for ${f.lostFor.toFixed(2)} s` : '');
    }
    this._gone(followers, link, now);
  }

  // Between rounds (a release, switching off, the page hidden, the link
  // changing): stops only, never a move.
  settle(followers, link, blind, now) {
    const why = this._why(link, blind);
    this._note(why);
    for (const [cam, f] of followers) {
      const d = this.drive(cam);
      if (!link || !link.ok) { d.forget(); continue; }
      if (why === 'off') this._finish(cam, d, link, now, STILL.off);
      else if (f.state === 'idle' || f.state === 'lost')      // whatever else: there may be no round to do it
        this._finish(cam, d, link, now, f.state === 'idle' ? 'released' : 'given up');
      else if (why) this._send(cam, d, d.stop(now), STILL[why]);
    }
    this._gone(followers, link, now);
  }

  // A camera with no window now (the layout changed): stopped.
  _gone(followers, link, now) {
    for (const [cam, d] of this.drives) {
      if (followers.has(cam)) continue;
      if (!link || !link.ok) d.forget();
      else this._finish(cam, d, link, now, 'no window in the layout');
    }
  }

  // For the page: what camera cam's mount is doing on this page's account.
  // 'moving' | 'holding' | '' (nothing sent since its pick).
  doing(cam, now) {
    const d = this.drives.get(cam);
    if (!d || !this.armed || this.still) return '';
    if (d.moving(now)) return 'moving';
    return d.last ? 'holding' : '';
  }
}
