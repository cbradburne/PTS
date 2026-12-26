// Finding the people in the PTS cameras' windows, in the browser.
//
// The model is RTMO (OpenMMLab, Apache-2.0): one network that finds every
// person in a picture and places the same 17 points on each as the PC
// tracker's YOLO pose model, so the head is found by the PC tracker's own rule
// (headFromKeypoints). It runs on the graphics chip through WebGPU, via
// Microsoft's ONNX Runtime Web (MIT). Both are in vendor/ beside this page, at
// exact versions, so nothing is fetched from anywhere but the page's own site;
// the browser keeps both (fetchModel, keepRuntime; sw.js answers the runtime
// from its copy), so later visits need not reach even that. The picture never
// leaves this computer.
//
// Measured 2026-12-18 on the dev Mac (M4 Pro, Chrome's engine), five 472x262
// windows of the demo multiview, against the PC tracker's YOLO as referee:
//   RTMO-s, two windows packed into each 640x640 picture: 51 ms a round;
//     58 of YOLO's 59 people and 55 of its 56 heads, heads within 2 px;
//   RTMO-s, one window a picture: 84 ms, the same people;
//   RTMO-t (416x416), two a picture: 33 ms, the same people;
//   MediaPipe's pose model: 45 ms, but only 22 of the 56 heads.
//
// PACKING: the model only takes a square picture (640x640 for RTMO-s), and a
// small window fills half of one. So windows of the same size go two to a
// picture, stacked with a grey gap, and the people found are handed back to
// the window their box is centred in.
//
// The pure part (headFromKeypoints, bodyFromKeypoints, packPlan, unpack) has no browser in it:
// tools/test_multicam_web.py runs it in node.

// ---- the PC tracker's head rule (pc_app/cv/tracker.py) ----------------------
// COCO keypoints, numbered as YOLOv8-pose and RTMO both number them.
export const KP_FACE = [0, 1, 2, 3, 4];      // nose, eyes, ears
export const KP_SHOULDERS = [5, 6];
export const KP_HIPS = [11, 12];
export const KP_MIN_CONF = 0.5;
// Eye level above the shoulder line, as a fraction of the shoulder width.
// Only used when the face is not seen: turned to the screen, or away.
export const EYES_ABOVE_SHOULDERS = 0.55;

// Where a person's head is, from their 17 keypoints ([x, y, score] each): the
// face points that were seen, averaged; failing those, a point above the
// middle of the shoulders; failing those, nothing. Never the box: the box
// stretches to the floor when a lectern stops hiding the legs, and the head
// does not.
export function headFromKeypoints(kp) {
  const face = KP_FACE.filter(k => seen(kp[k])).map(k => kp[k]);
  if (face.length) {
    return {
      head: [face.reduce((s, p) => s + p[0], 0) / face.length, face.reduce((s, p) => s + p[1], 0) / face.length],
      from: 'face',
    };
  }
  if (KP_SHOULDERS.every(k => seen(kp[k]))) {
    const [l, r] = [kp[KP_SHOULDERS[0]], kp[KP_SHOULDERS[1]]];
    const width = Math.abs(l[0] - r[0]);
    return { head: [(l[0] + r[0]) / 2, (l[1] + r[1]) / 2 - EYES_ABOVE_SHOULDERS * width], from: 'shoulders' };
  }
  return { head: null, from: '' };
}

const seen = ([x, y, score]) => score >= KP_MIN_CONF && (x !== 0 || y !== 0);

// The middle of the shoulders, and of the hips, where both sides are seen: they
// say where a head is that is hidden (follow.js).
export function bodyFromKeypoints(kp) {
  const body = {};
  for (const [part, [a, b]] of [['shoulders', KP_SHOULDERS], ['hips', KP_HIPS]])
    if (seen(kp[a]) && seen(kp[b])) body[part] = [(kp[a][0] + kp[b][0]) / 2, (kp[a][1] + kp[b][1]) / 2];
  return body;
}

// ---- packing windows into the model's square picture -------------------------
export const PACK = 2;             // windows per picture, when they are the same size
export const PACK_GAP = 8;         // grey rows between them
export const PAD_GREY = 114;       // the model's padding colour (RTMO, as YOLOX)
export const BOX_MIN_SCORE = 0.3;  // RTMO's own cut-off for a person (rtmlib)
// One box per person. This export of RTMO often gives a person a second,
// weaker box almost on top of the first (13 of 78 boxes in the demo, most
// overlapping by over 90%), sometimes with its head placed from the shoulders
// 25 px from the face. Left in, it doubles the people count and can swap
// places with the real box from one round to the next, moving the aim. The PC
// tracker's YOLO drops such boxes itself (Ultralytics' default NMS, 0.7, as
// tracker.py passes no iou), so the page does the same: a box overlapping a
// stronger one in its window by more than this is dropped.
export const NMS_IOU = 0.7;

// Which windows go into which picture, and where. `sizes` is [w, h] for each
// window; the answer is a list of pictures, each with its members:
// { i (index into sizes), dy (its top row in the picture), dw, dh (its drawn
// size), s (its scale) }. Windows of one size share pictures, in order.
export function packPlan(sizes, inputW, inputH, perInput = PACK, gap = PACK_GAP) {
  const groups = new Map();
  sizes.forEach(([w, h], i) => {
    const key = w + 'x' + h;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(i);
  });
  const plan = [];
  for (const idxs of groups.values()) {
    for (let j = 0; j < idxs.length; j += perInput) {
      const chunk = idxs.slice(j, j + perInput), k = chunk.length;
      const [w, h] = sizes[chunk[0]];
      const s = Math.min(inputW / w, (inputH - gap * (k - 1)) / (k * h));
      const dw = Math.round(w * s), dh = Math.round(h * s);
      plan.push({ members: chunk.map((i, n) => ({ i, dy: n * (dh + gap), dw, dh, s, w, h })) });
    }
  }
  return plan;
}

// The people in one packed picture, handed back to its windows in each
// window's own pixels. `dets` is the model's [x1, y1, x2, y2, score] per
// person, `kps` its 17 [x, y, score] per person, both flat. A person whose box
// is not centred on a window (in the gap, or in the grey below) is dropped;
// boxes are cut at their window's edges; then each window keeps one box per
// person (NMS_IOU), strongest first.
export function unpack(picture, dets, kps, n, minScore = BOX_MIN_SCORE) {
  const out = picture.members.map(() => []);
  for (let p = 0; p < n; p++) {
    const score = dets[5 * p + 4];
    if (!(score >= minScore)) continue;
    const cx = (dets[5 * p] + dets[5 * p + 2]) / 2, cy = (dets[5 * p + 1] + dets[5 * p + 3]) / 2;
    const j = picture.members.findIndex(m => cy >= m.dy && cy < m.dy + m.dh && cx >= 0 && cx < m.dw);
    if (j < 0) continue;
    const m = picture.members[j];
    const X = v => v / m.s, Y = v => (v - m.dy) / m.s;
    const x1 = Math.max(0, X(dets[5 * p])), y1 = Math.max(0, Y(dets[5 * p + 1]));
    const x2 = Math.min(m.w, X(dets[5 * p + 2])), y2 = Math.min(m.h, Y(dets[5 * p + 3]));
    if (x2 - x1 < 2 || y2 - y1 < 2) continue;
    const kp = [];
    for (let k = 0; k < 17; k++) {
      const o = (p * 17 + k) * 3;
      kp.push([X(kps[o]), Y(kps[o + 1]), kps[o + 2]]);
    }
    out[j].push({ box: [x1, y1, x2 - x1, y2 - y1], score, ...headFromKeypoints(kp),
                  sure: Math.max(...KP_FACE.map(k => kp[k][2])), body: bodyFromKeypoints(kp) });
  }
  return out.map(onePerPerson);
}

// Which windows of a packed picture show exactly what they did the round
// before. `now` and `was` are the two rounds' pixels, one number each, S to a
// row. A live window differs within a few pixels, so this costs next to nothing.
export function unchanged(picture, now, was, S) {
  return picture.members.map(m => {
    for (let y = m.dy; y < m.dy + m.dh; y++)
      for (let i = y * S, end = i + m.dw; i < end; i++) if (now[i] !== was[i]) return false;
    return true;
  });
}

// Strongest first; a box overlapping one already kept by more than NMS_IOU is
// the same person again.
function onePerPerson(people) {
  const kept = [];
  for (const p of [...people].sort((a, b) => b.score - a.score))
    if (kept.every(k => overlap(k.box, p.box) <= NMS_IOU)) kept.push(p);
  return kept;
}

function overlap([ax, ay, aw, ah], [bx, by, bw, bh]) {
  const iw = Math.min(ax + aw, bx + bw) - Math.max(ax, bx);
  const ih = Math.min(ay + ah, by + bh) - Math.max(ay, by);
  if (iw <= 0 || ih <= 0) return 0;
  const i = iw * ih;
  return i / (aw * ah + bw * bh - i);
}

// ---- the browser part -----------------------------------------------------------
// The runtime and the models are files in vendor/, in the page's own folder,
// each folder named for its exact version (vendor/README.md: where each came
// from, its hash, its licence). Browsers keep these files by address, so a new
// version takes a new folder.
export const HERE = new URL('./', import.meta.url).href;   // the page's folder
export const ORT_VERSION = '1.31.1';
export const ORT_DIR = `vendor/onnxruntime-web-${ORT_VERSION}/`;
export const ORT_BASE = HERE + ORT_DIR;

// fp16 where the graphics chip has half-precision maths, else full precision.
export const MODELS = {
  'rtmo-s': { name: 'RTMO-s', size: 640, dir: 'vendor/rtmo-s-d8c5261/', mb: { fp16: 19.9, fp32: 39.6 } },
  'rtmo-t': { name: 'RTMO-t', size: 416, dir: 'vendor/rtmo-t-f29d13c/', mb: { fp16: 13.7, fp32: 27.4 } },
};
export const DEFAULT_MODEL = 'rtmo-s';

export function modelUrl(m, fp16, here = HERE) {
  return here + m.dir + (fp16 ? 'model_fp16' : 'model') + '.onnx';
}

export const MODEL_CACHE = 'pts-multicam-models';
export const RUNTIME_CACHE = 'pts-multicam-runtime';     // sw.js answers from it

// Let go of the kept copies this version of the page does not use: in its own
// vendor/ folder, those `keep` turns down, and any from another site (the page
// once fetched its detector from elsewhere). The browser keeps one cache for a
// whole site, and another copy of the tracker on it has a vendor/ folder of
// its own: its copies stay.
async function letGo(cache, here, keep) {
  const vendor = here + 'vendor/', site = new URL(here).origin;
  for (const req of await cache.keys())
    if (req.url.startsWith(vendor) ? !keep(req.url) : new URL(req.url).origin !== site) await cache.delete(req);
}

// The model's bytes: from the browser's own copy if it has one, else fetched
// (with progress) and kept, and the copies it replaces let go (letGo).
export async function fetchModel(url, onProgress, here = HERE) {
  let cache = null;
  try {
    cache = await caches.open(MODEL_CACHE);
    const hit = await cache.match(url);
    if (hit) return new Uint8Array(await hit.arrayBuffer());
  } catch (e) { cache = null; }          // no Cache API: just fetch it
  const r = await fetch(url);
  if (!r.ok) throw new Error(`the site answered ${r.status} for ${url.split('/').slice(-2).join('/')}`);
  const total = Number(r.headers.get('content-length')) || 0;
  const reader = r.body.getReader(), parts = [];
  let got = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value);
    got += value.length;
    if (onProgress) onProgress(got, total);
  }
  const bytes = new Uint8Array(got);
  let o = 0;
  for (const p of parts) { bytes.set(p, o); o += p.length; }
  if (cache) {
    try {
      await cache.put(url, new Response(bytes, { headers: { 'Content-Type': 'application/octet-stream' } }));
      const wanted = new Set(Object.values(MODELS).flatMap(m => [modelUrl(m, true, here), modelUrl(m, false, here)]));
      await letGo(cache, here, u => wanted.has(u));
    } catch (e) { /* the browser would not keep it: fetched again next time */ }
  }
  return bytes;
}

// Keep the runtime files this visit loaded, so the page starts without its
// site next time (sw.js answers them from this copy), and let go of other
// versions' (letGo). `names` are the addresses the page has fetched. The files
// usually come from the browser's own cache of this visit, so keeping them
// costs no download.
export async function keepRuntime(names = performance.getEntriesByType('resource').map(e => e.name), here = HERE) {
  try {
    const cache = await caches.open(RUNTIME_CACHE), base = here + ORT_DIR;
    await letGo(cache, here, u => u.startsWith(base));
    const used = new Set(names.filter(u => u.startsWith(base) && /^[\w.-]+$/.test(u.slice(base.length))));
    for (const url of used) if (!(await cache.match(url))) await cache.add(url);
  } catch (e) { /* not kept: fetched again next time */ }
}

export class Detector {
  // Load the model, on the graphics chip if the browser offers WebGPU, else on
  // the processor (much slower). onProgress(text) is told what is happening.
  static async create(key, onProgress = () => {}) {
    const m = MODELS[key] || MODELS[DEFAULT_MODEL];
    onProgress('Loading the detector…');
    const ort = await import(ORT_BASE + 'ort.webgpu.min.mjs');
    ort.env.wasm.wasmPaths = ORT_BASE;
    ort.env.logLevel = 'error';        // not its note that shape sums run on the processor
    let backend = 'wasm', fp16 = false;
    if (navigator.gpu) {
      try {
        const adapter = await navigator.gpu.requestAdapter();
        if (adapter) { backend = 'webgpu'; fp16 = adapter.features.has('shader-f16'); }
      } catch (e) { /* no usable GPU: the processor */ }
    }
    const load = async half => {
      const mb = half ? m.mb.fp16 : m.mb.fp32;
      const bytes = await fetchModel(modelUrl(m, half), (got, total) =>
        onProgress(`Loading the detector… ${(got / 1e6).toFixed(0)} of ${total ? (total / 1e6).toFixed(0) : mb} MB`));
      onProgress('Starting the detector…');
      return ort.InferenceSession.create(bytes, { executionProviders: [backend], logSeverityLevel: 3 });
    };
    let session;
    try {
      session = await load(fp16);
    } catch (e) {
      if (!fp16) throw e;
      console.warn('[multicam] the half-precision model would not start (' + (e.message || e) + '); using the full one');
      fp16 = false;
      session = await load(false);
    }
    keepRuntime();                     // in the background
    return new Detector(ort, session, m, backend, fp16);
  }

  constructor(ort, session, model, backend, fp16) {
    this.ort = ort;
    this.session = session;
    this.model = model;
    this.backend = backend;            // 'webgpu' | 'wasm'
    this.fp16 = fp16;
    const S = model.size;
    this.canvas = typeof OffscreenCanvas !== 'undefined'
      ? new OffscreenCanvas(S, S) : Object.assign(document.createElement('canvas'), { width: S, height: S });
    this.g = this.canvas.getContext('2d', { willReadFrequently: true });
    this.input = new Float32Array(3 * S * S);
    this.last = [];                    // the last round's pixels, each packed picture's
    this.same = [];                    // for each of the last round's rects: exactly as the round before
  }

  get name() { return this.model.name; }

  // People in each of `rects` ([x, y, w, h] in the frame) of `frame` (any
  // image the canvas can draw), in each rect's own pixels. Then `same` says
  // which of them showed exactly the last round's picture (follow.js, FROZEN_S).
  async detect(frame, rects) {
    const S = this.model.size, g = this.g, f = this.input, n = S * S;
    const out = rects.map(() => []), same = rects.map(() => false), last = [];
    for (const [k, picture] of packPlan(rects.map(r => [r[2], r[3]]), S, S).entries()) {
      g.fillStyle = `rgb(${PAD_GREY},${PAD_GREY},${PAD_GREY})`;
      g.fillRect(0, 0, S, S);
      for (const m of picture.members) {
        const [x, y, w, h] = rects[m.i];
        g.drawImage(frame, x, y, w, h, 0, m.dy, m.dw, m.dh);
      }
      const d = g.getImageData(0, 0, S, S).data;
      const pixels = new Uint32Array(d.buffer), was = this.last[k];
      const where = JSON.stringify(picture.members.map(m => rects[m.i]));
      if (was && was.where === where)
        unchanged(picture, pixels, was.pixels, S).forEach((v, j) => { same[picture.members[j].i] = v; });
      last.push({ where, pixels });
      for (let i = 0; i < n; i++) {          // BGR planes, 0-255: as RTMO was trained
        f[i] = d[4 * i + 2]; f[n + i] = d[4 * i + 1]; f[2 * n + i] = d[4 * i];
      }
      const o = await this.session.run({ input: new this.ort.Tensor('float32', f, [1, 3, S, S]) });
      const dets = o.dets, kps = o.keypoints;
      unpack(picture, dets.data, kps.data, dets.dims[1]).forEach((people, j) => {
        out[picture.members[j].i] = people;
      });
    }
    this.last = last;
    this.same = same;
    return out;
  }
}
