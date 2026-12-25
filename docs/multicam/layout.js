// Where each PTS camera's window is in the ATEM multiview, and the tracker's
// settings.
//
// A "camera" here is a PTS camera, a mount, never the ATEM's own input
// numbering, which is not in the same order. Which window shows which PTS
// camera comes from the hub (link.js), until somebody sets it on the page:
// then it stays as set (by_hand). A window with no PTS camera is not looked at.
//
// An ATEM multiview is four quadrants, and each quadrant is either ONE large
// window or FOUR small ones. The Constellation's 4, 7, 10, 13 and 16-view
// layouts are just the five ways of choosing. So a layout here is four flags,
// one per quadrant: split or not. At 1080p a large window is 960x540 and a
// small one 480x270.
//
// Windows are numbered in reading order: by their top edge, then their left.
// The page draws the numbers on the multiview, so nobody needs to know the
// rule. (The ATEM counts otherwise, in fields: fieldOf below.) Splitting or
// joining a quadrant renumbers the windows after it, so a camera is carried by
// its place IN ITS QUADRANT instead (remapCameras):
//   - the quadrants that did not change keep their cameras where they were;
//   - a camera on a quadrant's large window goes to its top-left small one
//     when it is split, and back when it is joined;
//   - the other three small windows' cameras are let go.
//
// A window's picture is not all picture: the multiview draws a border round it
// (red or green for tally), and a label at the bottom if labels are on. The
// INSET trims the border; the LABEL STRIP hides the bottom of the window from
// the detector. The inset is given in pixels of a 1080-line multiview and
// scaled to whatever arrives, so a 720p capture trims the same share.
//
// Pure: no page, no browser. tools/test_multicam_layout.py runs it in node.

export const MAX_CAMERAS = 20;           // the highest PTS number (NUM_MOUNTS, shared/protocol.h)
export const FIRST_CAMERAS = [1, 2, 3, 4, 5];   // the ones offered until the hub says which are here
export const MAX_VIEWS = 4;              // multiviews of one switcher

// The rig's multiview (the operator's screenshot, 2026-12-18), the default:
//   - Preview and Program large across the top: never tracked, each repeats
//     a camera that has a window of its own;
//   - eight small windows below, the bottom quadrants split: 10 views;
//   - window 3 is PTS 1. The ATEM's inputs are not in PTS order, so PTS 2-5
//     start on windows 4-7 only until the operator sets them.
export const DEFAULT_SPLIT = [false, false, true, true];
export const DEFAULT_CAMERAS = { 2: 1, 3: 2, 4: 3, 5: 4, 6: 5 };   // window index -> PTS camera
export const DEFAULT_INSET_PX = 4;       // at 1080 lines: the tally border and a margin
// Where the head should sit, from the top of the picture. The PC tracker's
// default aim is a sixth of the height above the middle (tracking_loop.py,
// _target_cy = -frame_h / 6), which is a third of the way down.
export const DEFAULT_HEAD_HEIGHT = 1 / 3;
export const DEFAULT_HOLD = 0.06;        // the PC tracker's HOLD_FRACTION
export const DEFAULT_DETECT_HZ = 12;

// [key, lowest, highest]: a value past either end is held to it.
const LIMITS = [
  ['inset_px', 0, 40], ['label_strip', 0, 0.4], ['head_height', 0.1, 0.9],
  ['hold', 0, 0.2], ['detect_hz', 1, 30],
];

// Every window of a multiview frame, in reading order. Odd sizes are floored,
// so windows never reach past the frame.
export function windows(frameW, frameH, split) {
  const qw = Math.floor(frameW / 2), qh = Math.floor(frameH / 2);
  const rects = [];
  [[0, 0], [qw, 0], [0, qh], [qw, qh]].forEach(([qx, qy], q) => {
    if (split[q]) {
      const sw = Math.floor(qw / 2), sh = Math.floor(qh / 2);
      for (let r = 0; r < 2; r++)
        for (let c = 0; c < 2; c++)
          rects.push({ x: qx + c * sw, y: qy + r * sh, w: sw, h: sh, large: false, quadrant: q, slot: 2 * r + c });
    } else {
      rects.push({ x: qx, y: qy, w: qw, h: qh, large: true, quadrant: q, slot: 0 });
    }
  });
  rects.sort((a, b) => a.y - b.y || a.x - b.x);
  return rects.map((r, index) => ({ index, ...r }));
}

// The ATEM's own number for a window: its field, four to a row from the top left
// (firmware/shared/atem_tally.h); a large one has the first of its four.
export const fieldOf = w => 4 * (2 * (w.quadrant >> 1) + (w.slot >> 1)) + 2 * (w.quadrant & 1) + (w.slot & 1);

// { field: camera } as { window index: camera }.
export function fromFields(split, byField) {
  const out = {};
  for (const w of windows(1920, 1080, split)) {
    const cam = byField[fieldOf(w)];
    if (cam) out[w.index] = cam;
  }
  return out;
}

// The cameras' windows after a layout change, each kept at its place in its
// quadrant (see the top of this file). A camera whose place is gone is let go.
export function remapCameras(cameras, oldSplit, newSplit) {
  const oldPlace = new Map(windows(1920, 1080, oldSplit).map(w => [w.index, w.quadrant + ':' + w.slot]));
  const newIndex = new Map(windows(1920, 1080, newSplit).map(w => [w.quadrant + ':' + w.slot, w.index]));
  const out = {};
  for (const [idx, cam] of Object.entries(cameras)) {
    const place = oldPlace.get(Number(idx));
    if (place !== undefined && newIndex.has(place)) out[newIndex.get(place)] = cam;
  }
  return out;
}

// The part of a window the detector looks at: the border trimmed all round,
// and the label strip off the bottom. Never smaller than 16x16.
// (Rounded as Python's round() and int(), as the first, Python version of this
// tracker did in 9d6a8f3, so a layout gives the same windows in both.)
export function usable(win, frameH, insetPx, labelStrip) {
  const inset = roundHalfEven(insetPx * frameH / 1080);
  const x = win.x + inset, y = win.y + inset;
  const w = Math.max(16, win.w - 2 * inset);
  let h = Math.max(16, win.h - 2 * inset);
  h = Math.max(16, Math.trunc(h * (1 - labelStrip)));
  return [x, y, w, h];
}

function roundHalfEven(v) {
  const f = Math.floor(v), d = v - f;
  if (d > 0.5) return f + 1;
  if (d < 0.5) return f;
  return f % 2 === 0 ? f : f + 1;
}

// A whole number: a JS integer, or a string of digits (as JSON keys are).
function wholeNumber(v) {
  if (typeof v === 'number') return Number.isInteger(v) ? v : NaN;
  if (typeof v === 'string' && /^\s*[+-]?\d+\s*$/.test(v)) return parseInt(v, 10);
  return NaN;
}

function finiteNumber(v) {
  if (typeof v === 'number') return v;
  if (typeof v === 'string' && v.trim() !== '') return Number(v);
  return NaN;                            // null, true, objects: not numbers
}

const isObject = v => v !== null && typeof v === 'object' && !Array.isArray(v);

// What the operator sets on the page, kept between visits in this browser.
export class Config {
  constructor() {
    this.split = DEFAULT_SPLIT.slice();
    // window index -> PTS camera, in this layout (see remapCameras for what a
    // layout change does to it). A window not in it is not looked at.
    this.cameras = { ...DEFAULT_CAMERAS };
    this.by_hand = false;                // set here, and not to be changed from the hub
    this.view = 0;                       // which of the switcher's multiviews is the picture
    this.inset_px = DEFAULT_INSET_PX;
    this.label_strip = 0;
    this.head_height = DEFAULT_HEAD_HEIGHT;
    this.hold = DEFAULT_HOLD;
    this.detect_hz = DEFAULT_DETECT_HZ;
  }

  toJSON() {
    const cams = {};
    for (const k of Object.keys(this.cameras).map(Number).sort((a, b) => a - b))
      cams[String(k)] = this.cameras[k];
    return {
      split: this.split.map(Boolean),
      cameras: cams,
      by_hand: this.by_hand,
      view: this.view,
      inset_px: this.inset_px,
      label_strip: this.label_strip,
      head_height: this.head_height,
      hold: this.hold,
      detect_hz: this.detect_hz,
    };
  }

  clone() {
    const c = new Config();
    Object.assign(c, this, { split: this.split.slice(), cameras: { ...this.cameras } });
    return c;
  }

  // Take what the page or the saved copy says: all of it, or (an Error) none
  // of it. A camera given to a second window leaves the first: one camera,
  // one window.
  update(d) {
    const trial = this.clone();
    trial._apply(d);
    Object.assign(this, trial);
  }

  _apply(d) {
    if (!isObject(d)) throw new Error('settings must be an object');
    if ('split' in d) {
      const s = d.split;
      if (!Array.isArray(s) || s.length !== 4) throw new Error('split must list four quadrants');
      const newSplit = s.map(Boolean);
      if (!('cameras' in d))             // cameras given with it are already placed
        this.cameras = remapCameras(this.cameras, this.split, newSplit);
      this.split = newSplit;
    }
    if ('cameras' in d) {
      const c = d.cameras;
      if (!isObject(c)) throw new Error('cameras must map windows to cameras');
      const cams = {};
      for (const [k, v] of Object.entries(c)) {
        const win = wholeNumber(k), cam = wholeNumber(v);
        if (Number.isNaN(win) || Number.isNaN(cam))
          throw new Error(`window ${k}: camera ${JSON.stringify(v)} is not a number`);
        if (win < 0 || win > 15) throw new Error(`no window ${win} in any layout`);
        if (cam < 1 || cam > MAX_CAMERAS) throw new Error(`no camera ${cam}`);
        for (const [wOld, cOld] of Object.entries(cams)) if (cOld === cam) delete cams[wOld];
        cams[win] = cam;
      }
      this.cameras = cams;
    }
    if ('by_hand' in d) this.by_hand = d.by_hand === true;
    if ('view' in d) {
      const v = wholeNumber(d.view);
      if (!(v >= 0 && v < MAX_VIEWS)) throw new Error(`no multiview ${d.view}`);
      this.view = v;
    }
    for (const [key, lo, hi] of LIMITS) {
      if (!(key in d)) continue;
      const v = finiteNumber(d[key]);
      if (!Number.isFinite(v)) throw new Error(`${key} must be a number`);
      this[key] = Math.min(hi, Math.max(lo, v));
    }
  }

  // The settings from their saved text: the defaults if there is none, or if
  // it is damaged (a bad copy must not stop the tracker).
  static fromText(text) {
    const cfg = new Config();
    if (!text) return cfg;
    try {
      cfg.update(JSON.parse(text));
      return cfg;
    } catch (e) {
      console.warn('Ignoring the saved multicam settings (' + e.message + '); using the defaults');
      return new Config();
    }
  }

  toText() { return JSON.stringify(this.toJSON()); }

  // [camera, window, usable rect] for every camera whose window this layout
  // has, by camera number.
  cameraWindows(frameW, frameH) {
    const wins = windows(frameW, frameH, this.split);
    const out = [];
    for (const [idx, cam] of Object.entries(this.cameras)) {
      const w = wins[Number(idx)];
      if (w) out.push([cam, w, usable(w, frameH, this.inset_px, this.label_strip)]);
    }
    out.sort((a, b) => a[0] - b[0]);
    return out;
  }
}
