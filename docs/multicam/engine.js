// The tracker's working part: take the newest multiview frame, find the people
// in every PTS camera's window, and update who each camera would follow.
//
// Nothing here sends anything anywhere. After each round, afterRound(now) lets
// the page move the mounts (drive.js, through link.js); the engine itself only
// looks.
//
// One detection ROUND takes one frame. The round rate is capped
// (Config.detect_hz) so the graphics chip is not held at full load for
// nothing; frames that arrive between rounds are skipped, never queued, so the
// picture is never behind the room. The page draws the frame each round
// looked at, so the boxes are always on the picture they were found in.
//
// The frame grabber and the detector are handed in, so tools/test_multicam_web.py
// can run rounds in node with fakes:
//   grab()                 -> { image, width, height } or null (no picture yet)
//   detector.detect(image, rects) -> people for each rect, in its own pixels
//   detector.same          for each of those rects: exactly the last round's picture

import { Follower } from './follow.js';
import { Config, windows } from './layout.js';
import { MIN_ROUNDS_PER_S } from './drive.js';

const sleep = ms => new Promise(r => setTimeout(r, ms));

export class Engine {
  constructor({ config = new Config(), save = () => {}, now = () => performance.now() / 1000,
                log = msg => console.info('[multicam] ' + msg) } = {}) {
    this.cfg = config;
    this.save = save;                 // save(config): keep the settings
    this.now = now;                   // seconds
    this.log = log;
    this.detector = null;
    this.grab = null;
    this.followers = new Map();       // PTS camera -> Follower
    this.frame = null;                // the last round's image (the page draws it)
    this.size = [1920, 1080];         // ... and its size; 1080p until one arrives
    this.round = 0;
    this.rate = 0;                    // rounds a second, smoothed
    this.detectMs = 0;
    this.lastRoundT = 0;
    this.watching = () => true;       // false while the page is hidden: its rounds crawl then
    this.times = [];                  // the last few rounds' times, for slow
    this.pace = 0;                    // rounds a second over those, as slow judges it
    this.slow = false;                // fewer rounds than it takes to steer a mount
    this.error = '';
    this.gen = 0;                     // bumped by every layout change
    this.listeners = new Set();
    this.running = false;
    this.afterRound = null;           // afterRound(now): each round's followers are fresh
  }

  onChange(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }
  _changed() { for (const fn of this.listeners) fn(this); }

  setDetector(d) { this.detector = d; this._changed(); }
  setGrab(fn) { this.grab = fn; this._changed(); }

  start() {
    if (this.running) return;
    this.running = true;
    this._loop();
  }

  stop() { this.running = false; }

  async _loop() {
    while (this.running) {
      const t0 = this.now();
      let ran = false;
      try {
        ran = await this.runRound();
        if (ran) this.error = '';
      } catch (e) {
        console.error(e);
        this.error = 'Detection failed: ' + (e && e.message || e);
        this._changed();
        await sleep(1000);
      }
      const due = 1 / Math.max(1, this.cfg.detect_hz) - (this.now() - t0);
      await sleep(ran ? Math.max(0, due * 1000) : 100);
    }
  }

  // Enough rounds to steer by? Judged by the average gap between the last few:
  // too few once it is a fifth over MIN_ROUNDS_PER_S's, enough again within a
  // twelfth of it, so it does not flicker. (Timers run late: a page set to
  // exactly that many a second never quite makes it.)
  _pace(now) {
    if (!this.watching()) { this.times = []; return; }
    this.times.push(now);
    if (this.times.length > MIN_ROUNDS_PER_S + 1) this.times.shift();
    const gaps = this.times.length - 1;
    if (!gaps) return;
    const gap = (now - this.times[0]) / gaps;
    this.pace = 1 / gap;
    this.slow = gap * MIN_ROUNDS_PER_S > (this.slow ? 13 / 12 : 1.2);
  }

  // ---- one round -------------------------------------------------------------
  // Detect in every camera's window of the newest frame and update the
  // followers. False if there was no frame to look at.
  async runRound() {
    const shot = this.grab ? await this.grab() : null;
    if (!shot) { this.times = []; return false; }
    const { image, width: W, height: H } = shot;
    const cams = this.cfg.cameraWindows(W, H);
    const headHeight = this.cfg.head_height, hold = this.cfg.hold;
    const gen = this.gen;
    let people = cams.map(() => []);
    const t0 = this.now();
    if (this.detector && cams.length) people = await this.detector.detect(image, cams.map(c => c[2]));
    const same = (this.detector && this.detector.same) || [];
    const detectMs = (this.now() - t0) * 1000;
    const now = this.now();
    if (gen !== this.gen) {             // the layout changed while it looked: the
      if (image !== this.frame && image.close) image.close();   // windows were the old ones
      return true;
    }
    this._pace(now);

    const present = new Set();
    cams.forEach(([cam, , [, , w, h]], i) => {
      present.add(cam);
      if (!this.followers.has(cam)) this.followers.set(cam, new Follower());
      const f = this.followers.get(cam), before = f.state, lostFor = f.lostFor;
      f.update(people[i] || [], w, h, headHeight, hold, now, same[i] === true);
      this._logChange(cam, before, f, lostFor);
    });
    for (const cam of [...this.followers.keys()]) if (!present.has(cam)) this.followers.delete(cam);
    if (this.afterRound) {
      try { this.afterRound(now); } catch (e) { console.error(e); }
    }

    if (this.frame && this.frame !== image && this.frame.close) this.frame.close();
    this.frame = image;
    this.size = [W, H];
    this.round += 1;
    if (this.lastRoundT) {
      const gap = now - this.lastRoundT;
      if (gap > 0) this.rate = this.rate ? 0.8 * this.rate + 0.2 / gap : 1 / gap;
    }
    this.lastRoundT = now;
    this.detectMs = this.detector ? detectMs : 0;
    this._changed();
    return true;
  }

  // One line for every change the page shows: what, how long, why.
  _logChange(cam, before, f, lostFor) {
    if (f.state === before) return;
    if (f.state === 'searching')
      this.log(`PTS ${cam}: searching — ` + (f.frozen ? 'its picture has frozen' : 'no detection matched the person followed'));
    else if (f.state === 'following' && before === 'searching')
      this.log(`PTS ${cam}: following again after ${lostFor.toFixed(1)} s searching`);
    else if (f.state === 'lost')
      this.log(`PTS ${cam}: lost — ` + (f.frozen ? 'its picture has been frozen' : 'not seen') +
               ` for ${f.lostFor.toFixed(1)} s; given up`);
  }

  // ---- for the page ------------------------------------------------------------
  state() {
    const [W, H] = this.size;
    const cams = this.cfg.cameraWindows(W, H);
    const byWindow = new Map(cams.map(([cam, win]) => [win.index, cam]));
    const fresh = this.lastRoundT && this.now() - this.lastRoundT < 2.5;
    return {
      round: this.round,
      frame: [W, H],
      windows: windows(W, H, this.cfg.split).map(w => ({
        index: w.index, rect: [w.x, w.y, w.w, w.h], large: w.large, cam: byWindow.get(w.index) || null,
      })),
      cams: cams.map(([cam, win, rect]) => ({
        cam, window: win.index, large: win.large, rect: rect.slice(),
        ...(this.followers.get(cam) || new Follower()).snapshot(),
      })),
      config: this.cfg.toJSON(),
      status: {
        rounds_per_s: fresh ? this.rate : 0,
        detect_ms: this.detectMs,
        detector: this.detector ? this.detector.name : '',
        backend: this.detector ? this.detector.backend : '',
        error: this.error,
      },
    };
  }

  // ---- what the operator does ----------------------------------------------------
  // The camera's follower, or why there is none.
  _follower(cam) {
    const f = this.followers.get(cam);
    if (f && f.frozen) return [null, `PTS ${cam}'s picture has frozen`];
    if (f) return [f, ''];
    const placed = this.cfg.cameraWindows(...this.size).some(c => c[0] === cam);
    return [null, placed ? 'No picture yet' : `PTS ${cam} has no window in this layout`];
  }

  pick(cam, x, y) {
    const [f, why] = this._follower(cam);
    if (!f) return { ok: false, message: why };
    if (!f.pickAt(x, y)) return { ok: false, message: 'Nobody there' };
    this.log(`PTS ${cam}: following the person clicked at (${Math.round(x)}, ${Math.round(y)})`);
    this._changed();
    return { ok: true, message: '' };
  }

  followCentral(cam) {
    const [f, why] = this._follower(cam);
    if (!f) return { ok: false, message: why };
    if (!f.pickCentral()) return { ok: false, message: `Nobody in PTS ${cam}'s window` };
    this.log(`PTS ${cam}: following the person nearest the target`);
    this._changed();
    return { ok: true, message: '' };
  }

  // Released from this page, or (why given) by the hub: someone else moved the
  // camera. True if a camera was following, searching or lost.
  release(cam = null, why = '') {
    let any = false;
    for (const [c, f] of this.followers) {
      if ((cam === null || c === cam) && f.state !== 'idle') {
        this.log(why ? `PTS ${c}: released — ${why} (was ${f.state})`
                     : `PTS ${c}: released from the page (was ${f.state})`);
        f.release(why);
        any = true;
      }
    }
    this._changed();
    return any;
  }

  // Apply settings from the page and keep them. The message says which cameras
  // a layout change left without a window. A camera whose window is another one
  // now, or gone, is let go: it is no longer the same picture. The others carry
  // on, as the change may come from the switcher in the middle of a show.
  setConfig(d) {
    const places = () => new Map(this.cfg.cameraWindows(...this.size).map(([cam, w]) => [cam, `${w.x} ${w.y} ${w.w}`]));
    const was = places();
    const old = JSON.stringify([this.cfg.split, this.cfg.toJSON().cameras]);
    const oldCams = new Set(Object.values(this.cfg.cameras));
    try {
      this.cfg.update(d);                       // an Error here changes nothing
    } catch (e) {
      return { ok: false, config: this.cfg.toJSON(), message: e.message };
    }
    const relayout = JSON.stringify([this.cfg.split, this.cfg.toJSON().cameras]) !== old;
    const now = new Set(Object.values(this.cfg.cameras));
    const gone = [...oldCams].filter(c => !now.has(c)).sort((a, b) => a - b);
    let message = '';
    if (gone.length && !('cameras' in d)) {
      message = gone.map(c => `PTS ${c}`).join(', ') + (gone.length === 1 ? ' has' : ' have') +
                ' no window in this layout';
      this.log('Layout changed: ' + message);
    }
    if (relayout) {
      const is = places();
      for (const [c, f] of [...this.followers]) {
        if (was.has(c) && was.get(c) === is.get(c)) continue;
        if (f.state !== 'idle') this.log(`PTS ${c}: released — the multiview layout changed`);
        this.followers.delete(c);
      }
      this.gen += 1;
    }
    this.log('Settings changed: ' + JSON.stringify(d));
    try { this.save(this.cfg); } catch (e) { console.warn('[multicam] could not keep the settings: ' + e.message); }
    this._changed();
    return { ok: true, config: this.cfg.toJSON(), message };
  }
}
