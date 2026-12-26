// The tracker's link to the hub, through the hub's own page.
//
// This page cannot reach the hub itself: it is https, the hub is plain http,
// and a browser lets no https page open a connection to an http address. So
// the hub serves a small page of its own, http://<hub>/multicam
// (firmware/shared/multicam_link.h), which opens this one in a window of its
// own and passes each jog this page gives it to the hub. The hub turns it into
// a pan/tilt jog (the axis mask 0x03, like the PC tracker's) at the speed
// preset it was worked out for, but only for a camera it holds for this page:
// one this page has taken (a person picked with Move mounts on, or Move mounts
// switched on) and nobody else has moved since. Any other move of that camera,
// from anywhere, releases it (firmware/shared/multicam_hold.h). A second
// tracker cannot take it either, until this one lets it go.
//
// The two pages talk with postMessage, and only to each other:
//   this page -> the hub's page
//     hello   every BEAT_MS: this page is here, and what each camera is doing
//     take    { cam }: hold this camera for this page
//     jog     { cam, pan, tilt, pt, at }: one jog for one mount; pt is the
//             pan/tilt preset it was worked out for (1-4, or 0 for the mount's
//             own); at is when it was sent (Date.now(): both pages read the
//             same clock), and the hub's page drops a move that arrives late
//             (a stop, never)
//     let-go  { cam }: this page has finished with the camera
//     bye     this page is closing
//   the hub's page -> this page
//     state   in answer to every hello: { hub: connected to the hub?,
//             mounts: { cam: { pt: its pan/tilt preset 1-4, or 0 until the
//             hub has said, presets: [[deg/s, deg/s^2] x 4] or null,
//             heard: seconds since the hub last heard it, or null,
//             focal: its camera's lens in mm, format: what the camera records,
//             [width, height, a crop of the sensor or not]; each null while the
//             camera has said nothing } },
//             place: the location the hub's page is set to, { name, cams: its
//             PTS cameras, said: the switcher says what its multiviews show
//             (else it is the usual arrangement), views: one for each
//             multiview, { split: its quarters, four small windows or not,
//             cams: { field: cam }, the ATEM's 16 fields, four to a row } },
//             or null while nobody knows }
//     release { cam, why }: the hub let the camera go, and why, in words
//     stop-all  its Stop all button
//
// Opened any other way (a bookmark, a typed address) this page has no opener,
// so no link: it moves nothing, as before. Messages from any window but the
// one that opened this page are ignored, and once the hub's page has answered,
// so are messages from any other site, and this page's own go to that site
// only. Its first hello cannot name the site yet: it says only that a tracker
// is here.
//
// Pure apart from what is handed in: tools/test_multicam_link.py runs it in
// node with a fake opener.

import { MAX_CAMERAS } from './layout.js';

export const PROTOCOL = 'pts-multicam-link';
export const VERSION = 1;
export const BEAT_MS = 250;        // a hello this often; the hub's page answers each one
export const SILENT_MS = 1000;     // no answer for this long: the link is gone
export const WHY_MAX = 160;        // a release's reason, at most this long

const isCam = c => Number.isInteger(c) && c >= 1 && c <= MAX_CAMERAS;
const isPreset = p => Array.isArray(p) && p.length === 2 && p.every(v => Number.isFinite(v) && v >= 0);
const isFormat = f => Array.isArray(f) && f.length === 3 && f.slice(0, 2).every(v => Number.isInteger(v) && v > 0);

// The mounts as the hub's page describes them, kept only where well formed.
function cleanMounts(m) {
  const out = {};
  if (!m || typeof m !== 'object') return out;
  for (let cam = 1; cam <= MAX_CAMERAS; cam++) {
    const v = m[cam];
    if (!v || typeof v !== 'object') continue;
    const pt = Number.isInteger(v.pt) && v.pt >= 1 && v.pt <= 4 ? v.pt : 0;
    const presets = Array.isArray(v.presets) && v.presets.length === 4 && v.presets.every(isPreset)
      ? v.presets.map(p => p.slice()) : null;
    const heard = Number.isFinite(v.heard) && v.heard >= 0 ? v.heard : null;
    const focal = Number.isFinite(v.focal) && v.focal > 0 ? v.focal : null;
    const format = isFormat(v.format) ? [v.format[0], v.format[1], v.format[2] === true] : null;
    out[cam] = { pt, presets, heard, focal, format };
  }
  return out;
}

// The location as the hub's page describes it, or null if any of it is odd: half
// an arrangement would put a camera on somebody else's window.
const areCams = list => list.every(isCam) && new Set(list).size === list.length;    // each once
function cleanPlace(p) {
  if (!p || typeof p !== 'object' || !Array.isArray(p.cams) || !areCams(p.cams)) return null;
  if (!Array.isArray(p.views) || !p.views.length) return null;
  const views = [];
  for (const v of p.views) {
    if (!v || !Array.isArray(v.split) || v.split.length !== 4 || !v.cams || typeof v.cams !== 'object') return null;
    if (!Object.keys(v.cams).every(f => /^(\d|1[0-5])$/.test(f)) || !areCams(Object.values(v.cams))) return null;
    views.push({ split: v.split.map(s => s === true), cams: { ...v.cams } });
  }
  return { name: String(p.name || '').slice(0, 40), cams: p.cams.slice(), said: p.said === true, views };
}

export class Link {
  constructor({ opener = null, now = () => performance.now(), wall = () => Date.now(),
                onChange = () => {}, onStopAll = () => {}, onRelease = () => {}, log = () => {} } = {}) {
    this.opener = opener;
    this.now = now;                 // ms
    this.wall = wall;               // ms, the clock the hub's page reads too
    this.onChange = onChange;
    this.onStopAll = onStopAll;
    this.onRelease = onRelease;     // (cam, why)
    this.log = log;
    this.origin = '';               // the hub's page's site, from its first answer
    this.hub = false;               // ... and whether it is connected to the hub
    this.mounts = {};
    this.place = null;              // the location, and where its cameras are
    this.heardAt = -Infinity;
    this.wasOk = false;
    this.otherVersion = 0;          // a hub page speaking another version of this
  }

  // Opened by another window at all (else there can never be a link).
  get opened() { return !!this.opener; }

  // The hub's page is there and answering.
  ok(now = this.now()) {
    return !!this.opener && !this.opener.closed && !!this.origin && now - this.heardAt < SILENT_MS;
  }

  // Every BEAT_MS: say this page is here, and notice a link that has gone.
  beat(status = {}) {
    this._post({ type: 'hello', ...status });
    this._check();
  }

  take(cam) {
    if (!this.ok()) return false;
    return this._post({ type: 'take', cam });
  }

  jog(cam, jog, pt = 0) {
    if (!this.ok()) return false;
    return this._post({ type: 'jog', cam, pan: jog[0], tilt: jog[1], pt, at: this.wall() });
  }

  letGo(cam) {
    if (!this.ok()) return false;
    return this._post({ type: 'let-go', cam });
  }

  bye() { this._post({ type: 'bye' }); }

  _post(msg) {
    if (!this.opener || this.opener.closed) return false;
    try {
      this.opener.postMessage({ pts: PROTOCOL, v: VERSION, ...msg }, this.origin || '*');
      return true;
    } catch (e) {
      return false;
    }
  }

  // A message event. True if it was the hub's page speaking.
  receive(ev) {
    if (!this.opener || ev.source !== this.opener) return false;
    const d = ev.data;
    if (!d || typeof d !== 'object' || d.pts !== PROTOCOL) return false;
    if (this.origin && ev.origin !== this.origin) return false;
    if (d.v !== VERSION) {
      if (this.otherVersion !== d.v) {
        this.otherVersion = d.v;
        this.log(`The hub's page speaks version ${d.v} of the link and this page ${VERSION}: ` +
                 'one of them is out of date, so the link is off');
        this.onChange();
      }
      return false;
    }
    this.otherVersion = 0;
    if (d.type === 'state') {
      this.origin = ev.origin;
      this.hub = d.hub === true;
      this.mounts = cleanMounts(d.mounts);
      this.place = cleanPlace(d.place) || this.place;   // as last said: the hub may be restarting
      this.heardAt = this.now();
      this._check();
      this.onChange();
    } else if (d.type === 'stop-all') {
      this.log("Stop all, from the hub's page");
      this.onStopAll();
    } else if (d.type === 'release') {
      if (!isCam(d.cam)) return false;
      const why = typeof d.why === 'string' && d.why ? d.why.slice(0, WHY_MAX) : 'the hub let it go';
      this.onRelease(d.cam, why);
    }
    return true;
  }

  _check() {
    const ok = this.ok();
    if (ok === this.wasOk) return;
    this.wasOk = ok;
    this.log(ok ? `Linked to the hub's page at ${this.origin}`
                : `The hub's page at ${this.origin} stopped answering`);
    this.onChange();
  }
}
