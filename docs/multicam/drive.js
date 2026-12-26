// Moving the mounts: what each PTS camera's mount is sent, round by round.
//
// How fast is law.js's, the PC app's law. The pacing, the coming to rest when a
// person is lost and the giving up on a camera that turns and turns are the PC
// tracker's too (pc_app/cv/tracking_loop.py). tools/test_multicam_drive.py reads
// its numbers from there, so the two cannot drift apart unnoticed.
//
// A jog is pan and tilt only, as the PC tracker's are (the axis mask 0x03,
// added by the hub's page): it never touches a slider or a zoom, and a slide
// under way carries on.
//
// THE STOPS. The mount stops by itself 0.5 s after its last jog
// (JOG_WATCHDOG_MS in MountMotion.cpp), so whatever happens to this page, the
// link or the hub, a mount cannot run on. The stops sent here only make it
// sooner, and gentler: a jog of nothing stops the motors dead, whatever their
// speed, so a mount is slowed down first (law.js, Ramp), except when somebody
// wants everything still at once. They are sent only to a mount this page has
// set moving, while it can still be moving: a pan/tilt jog, a zero one too,
// drops a look-at subject the operator has chosen since (the Teensy's CMD_JOG,
// mask 0x03).
//
// Pure: no page, no browser. tools/test_multicam_drive.py runs it in node.

import { ARRIVE_FRACTION } from './follow.js';
import { FollowSpeed, Pace, Ramp, TOO_FAR, axisSpeed, fastest, jogAt } from './law.js';

// Mirrored from pc_app/cv/tracking_loop.py: tools/test_multicam_drive.py checks.
export const JOG_RATE_HZ = 20;          // at most this many jogs a second to one mount
export const LOST_STOP_S = 0.35;        // lost this long: brought to rest

// A mount that hears nothing for this long stops dead by itself, whatever its
// speed (the Teensy's jog watchdog, JOG_WATCHDOG_MS in MountMotion.cpp).
export const WATCHDOG_S = 0.5;

// The mount's own pan/tilt speed presets until it reports them (deg/s,
// deg/s^2; MountMotion.cpp DEFAULT_PT_PRESETS): presets 1-4.
export const DEFAULT_PT_PRESETS = [[1, 1], [5, 5], [10, 10], [15, 15]];

// After its last moving jog a mount has stopped by itself; a stop sent later than
// this only drops a look-at subject.
export const STOP_WORTH_S = 0.75;

// One camera's mount: what to send it this round, if anything. A jog is
// [pan, tilt] in stick units; pan right and tilt UP are positive (the PC
// tracker sends the tilt error negated: a head below the target tilts down).
export class Drive {
  constructor() {
    this.follow = new FollowSpeed();       // its Speed
    this.preset = [0, 0, 0];               // the speed its jogs are worked out for: number (1-4), deg/s, deg/s^2
    this.ramps = [new Ramp(), new Ramp()]; // what its pan and tilt are doing
    this.pace = new Pace();                // how often the head's position comes
    this.last = null;         // the last jog sent, [pan, tilt]; null: none since the pick
    this.movedAt = null;      // when the last moving jog went
    this.roundAt = null;      // when its last round was
    this.due = 0;             // when the next jog may go (JOG_RATE_HZ)
    this.wantsTake = false;   // picked: the hub is asked for the camera before its next jog
    this.held = false;        // taken from the hub, and not let go or released since
    this.jogs = 0;            // sent, for the page
    this.stops = 0;
  }

  get pt() { return this.preset[0]; }

  // Could the mount still be moving on this page's account?
  moving(now) {
    return this.movedAt !== null && now - this.movedAt < STOP_WORTH_S;
  }

  // Turned as far as a camera ever has to without getting to the person: the
  // picture is another camera's.
  get astray() { return this.ramps.some((r, i) => Math.abs(r.turned) > TOO_FAR[i]); }

  // A new person to follow: the first round sends whatever it decides, a zero
  // too, which hands the head over from a look-at subject (as a pick on the
  // PC does).
  pick() {
    this.last = null;
    this.wantsTake = true;
    for (const r of this.ramps) r.turned = 0;
  }

  // The round's decision for a camera that may move. c is the follower:
  // { state, err: [ex, ey], moving: [pan, tilt], hold, size: [w, h], lostFor };
  // presets are the mount's four pan/tilt speeds. Returns the jog to send, or
  // null to send nothing.
  round(c, presets, now) {
    const took = this.roundAt === null ? 0 : now - this.roundAt;
    this.preset = fastest(presets);
    this.roundAt = now;
    // Lost: nothing from the last position. For LOST_STOP_S the mount carries on
    // as it was going, then it is brought to rest; sooner, if the next round could
    // come after its own watchdog, which stops it dead, or if it is on its way to it.
    if (c.state !== 'following') {
      const late = now + 1.2 * took - this.movedAt >= WATCHDOG_S;
      return c.lostFor >= LOST_STOP_S || late || this.ramps.every(r => !r.want) ? this.rest(now) : null;
    }
    if (!this.moving(now)) for (const r of this.ramps) r.stopped();     // by itself, by now
    const gap = this.pace.fresh(now), { speed, view } = this.follow, [, vmax, accel] = this.preset;
    return this._turn(c.err.map((e, i) => {
      if (Math.abs(e) <= Math.max(c.hold, ARRIVE_FRACTION) * c.size[i]) this.ramps[i].turned = 0;
      return c.moving[i] ? axisSpeed(e, c.size[0], speed, view, vmax, accel, gap) : 0;
    }), now);
  }

  // The next jog on the way to a standstill, if the mount may still be moving on
  // this page's account; else null. atOnce: still, now.
  rest(now, atOnce = false) {
    return this.moving(now) ? this._turn([0, 0], now, atOnce) : null;
  }

  // Pan and tilt at these speeds, deg/s, right and down positive; 0 brings an
  // axis to rest.
  _turn(speeds, now, atOnce = false) {
    const [, vmax, accel] = this.preset;
    const jogs = speeds.map((v, i) => jogAt(v, vmax) || (atOnce ? 0 : this.ramps[i].restingJog(now)));
    const still = !jogs[0] && !jogs[1];
    // At rest: one stop, then nothing; the radio carries no stream of zeros.
    if (still && this.last && !this.last[0] && !this.last[1]) return null;
    if (now < this.due && !atOnce) return null;
    this.due += 1 / JOG_RATE_HZ;
    if (this.due < now) this.due = now + 1 / JOG_RATE_HZ;
    this.ramps.forEach((r, i) => r.ask(speeds[i], accel, now));
    this.last = [jogs[0], -jogs[1]];
    this.movedAt = still ? null : now;
    this.jogs += 1;
    if (still) this.stops += 1;
    return this.last;
  }

  // The mount stopped by itself, or can no longer be told anything: forget it
  // was moving, so no stop goes later to drop a subject chosen since.
  forget() {
    this.movedAt = null;
    this.last = null;
  }
}

// The mount's four pan/tilt speeds: its own once it has said, else the
// firmware's. null: the hub has not heard the mount.
export function presetsOf(m) {
  if (!m || !(m.pt >= 1 && m.pt <= 4)) return null;
  return m.presets && m.presets.some(p => p[0] > 0) ? m.presets : DEFAULT_PT_PRESETS;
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
// jerks; and the speed law allows for a picture BRAKE_DELAY_S old, not for one
// half a second old, so it would swing past the person and back.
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
//   giveUp(cam, why)           the camera is following nobody it can reach: the
//                              page releases the person
// The hub moves a camera only while it holds it for this page. This page takes
// it before the first jog after a pick (or after Move mounts is switched on),
// and lets it go when it has finished with it and it stands still: released,
// given up, its window gone from the layout, Move mounts off. A pause (this
// page hidden, the hub not connected, the mount not heard) keeps it: the same
// person, the same camera, when it ends. Moved by anyone else, the hub lets it
// go itself (released()), and nothing goes to it again until someone picks: a
// camera this page does not hold is sent nothing at all.
// link: { ok, hub, mounts: { cam: { pt, presets } } } (link.js); blind: why the
// page cannot see well enough to move anything, or '' (blindness()).
export class Mover {
  constructor({ send = () => false, take = () => false, letGo = () => false, giveUp = () => {}, log = () => {} } = {}) {
    this.send = send;
    this.take = take;
    this.letGo = letGo;
    this.giveUp = giveUp;
    this.log = log;
    this.armed = false;
    this.drives = new Map();      // PTS camera -> Drive, its Speed with it: kept over layout changes
    this.picks = new Map();       // PTS camera -> its follower's picks, last seen
    this.still = 'off';           // why nothing moves ('' when it may), a STILL key
  }

  drive(cam) {
    if (!this.drives.has(cam)) this.drives.set(cam, new Drive());
    return this.drives.get(cam);
  }

  // What the hub has said of each camera's lens and picture (link.js's mounts).
  see(mounts) {
    for (const [cam, m] of Object.entries(mounts)) this.drive(+cam).follow.see(m.focal, m.format);
  }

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

  // Finished with the camera: brought to rest if it may be moving, then the hub
  // may have it back. Let go by this page, not by the hub, it may be taken again
  // without a pick (its window back in the layout, still following). With the
  // hub not connected it is kept until it can be told: a let-go that went
  // nowhere would leave the camera held, and refused to another tracker.
  _finish(cam, d, link, now, why, atOnce = false) {
    this._send(cam, d, d.rest(now, atOnce), why);
    if (!d.held || !link.hub || d.moving(now)) return;      // slowing down: at rest, then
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
      if (why === 'off') { this._finish(cam, d, link, now, STILL.off, true); continue; }
      if (f.state === 'idle' || f.state === 'lost') {
        this._finish(cam, d, link, now, f.state === 'idle' ? 'released' : 'given up');
        continue;
      }
      const presets = presetsOf(link.mounts && link.mounts[cam]);
      if (why || !presets) { this._send(cam, d, d.rest(now), why ? STILL[why] : 'the hub has not heard it'); continue; }
      const jog = d.round(f, presets, now);
      if (jog && f.state === 'following' && d.wantsTake) {
        if (!this.take(cam)) { d.forget(); continue; }
        d.wantsTake = false;
        d.held = true;
        this.log(`PTS ${cam}: taken — the hub moves it for this page until someone else does`);
      }
      this._send(cam, d, jog, f.state === 'searching' ? `lost for ${f.lostFor.toFixed(2)} s` : '');
      if (d.astray) this.giveUp(cam, 'turned and turned: is this another camera’s window?');
    }
    this._gone(followers, link, now, why === 'off');
  }

  // Between rounds (a release, switching off, the page hidden, the link
  // changing): stops, and the slowing down to one; never a move.
  settle(followers, link, blind, now) {
    const why = this._why(link, blind);
    this._note(why);
    for (const [cam, f] of followers) {
      const d = this.drive(cam);
      if (!link || !link.ok) { d.forget(); continue; }
      if (why === 'off') this._finish(cam, d, link, now, STILL.off, true);
      else if (f.state === 'idle' || f.state === 'lost')      // whatever else: there may be no round to do it
        this._finish(cam, d, link, now, f.state === 'idle' ? 'released' : 'given up');
      else if (why) this._send(cam, d, d.rest(now), STILL[why]);
    }
    this._gone(followers, link, now, why === 'off');
  }

  // A camera with no window now (the layout changed).
  _gone(followers, link, now, atOnce) {
    for (const [cam, d] of this.drives) {
      if (followers.has(cam)) continue;
      if (!link || !link.ok) d.forget();
      else this._finish(cam, d, link, now, 'no window in the layout', atOnce);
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
