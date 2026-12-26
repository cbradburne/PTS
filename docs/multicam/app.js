// The multicam tracker's page: the picture, the detector, the tiles and the
// Layout panel. Everything runs here, in the browser: the picture comes from a
// capture device (or a recording) and never leaves this computer, and the only
// things fetched are the page's own files, the detector among them (vendor/),
// all from its own site. The browser keeps a copy of everything (offline.js),
// so the page also opens when that site cannot be reached.
//
// Opened by the hub's own page (http://<hub>/multicam), it can move the mounts:
// link.js talks to that page, the only thing this one talks to, and drive.js
// decides each jog, at the speed law.js works out. Opened any other way, it is
// watch only and moves nothing.

import { Config, fromFields, FIRST_CAMERAS, MAX_CAMERAS } from './layout.js';
import { Engine } from './engine.js';
import { Detector, MODELS, DEFAULT_MODEL } from './detect.js';
import { keepPage, openedFromCopy } from './offline.js';
import { Mover, blindness, MIN_ROUNDS_PER_S } from './drive.js';
import { SPEED_BY_HAND, SPEED_MIN, SPEED_MAX } from './law.js';
import { Link, BEAT_MS } from './link.js';

const $ = (s, el = document) => el.querySelector(s);
const grid = $('#grid'), setupEl = $('#setup'), sourceEl = $('#source'), mv = $('#mv'), video = $('#video');
const GREEN = '#66bb6a', AMBER = '#ffa726', YELLOW = '#ffc107', RED = '#ef5350';
const CAM_COLOR = '#A5D6A7', CAM_BG = '#1B3A1D', BLUE = '#2196f3';
const FIELDS = [
  { id: 'f-inset', key: 'inset_px',    scale: 1,   dp: 0 },
  { id: 'f-label', key: 'label_strip', scale: 100, dp: 0 },
  { id: 'f-head',  key: 'head_height', scale: 100, dp: 0 },
  { id: 'f-hold',  key: 'hold',        scale: 100, dp: 1 },
  { id: 'f-rate',  key: 'detect_hz',   scale: 1,   dp: 0 },
];
const KEY_SETTINGS = 'pts.multicam.settings';
const KEY_CAMERA = 'pts.multicam.camera';
const KEY_MODEL = 'pts.multicam.model';
const KEY_SPEEDS = 'pts.multicam.speeds';     // PTS camera -> its Speed, set by hand for want of a lens

const store = {
  get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private window: not kept */ } },
};

const engine = new Engine({
  config: Config.fromText(store.get(KEY_SETTINGS)),
  save: cfg => store.set(KEY_SETTINGS, cfg.toText()),
});

let S = engine.state();
let selWin = null;            // the window chosen in Layout
const tiles = new Map();

// ==== moving the mounts ==========================================================
const log = msg => console.info('[multicam] ' + msg);
const link = new Link({
  opener: window.opener,
  now: () => performance.now(),
  onChange: () => { mover.see(link.mounts); settle(); takeWindows(); render(); },
  onStopAll: () => { arm(false); toast('Stopped from the hub’s page: Move mounts is off'); },
  // Someone else moved the camera, so the hub let it go: so does this page.
  onRelease: (cam, why) => { mover.released(cam); giveUp(cam, why); },
  log,
});
const mover = new Mover({
  send: (cam, jog, pt) => link.jog(cam, jog, pt),
  take: cam => link.take(cam),
  letGo: cam => link.letGo(cam),
  giveUp,
  log,
});
try {
  const kept = JSON.parse(store.get(KEY_SPEEDS) || '{}');
  for (const [cam, v] of Object.entries(kept)) if (v > 0) mover.drive(+cam).follow.set(+v);
} catch (e) { /* none kept */ }

// Nobody is followed on camera cam any more, and why.
function giveUp(cam, why) { if (engine.release(cam, why)) toast(`PTS ${cam} released: ${why}`); }

const linkView = () => ({ ok: link.ok(), hub: link.hub, mounts: link.mounts });
const hidden = () => document.visibilityState === 'hidden';
engine.watching = () => !hidden();
// Why this page cannot see well enough to move a mount, or '' (drive.js).
function blind() {
  const track = src.stream && src.stream.getVideoTracks()[0];
  return blindness({ hidden: hidden(), kind: src.kind, slow: engine.slow,
                     live: !!track && track.readyState === 'live' && !track.muted && video.readyState >= 2 });
}
function settle() { mover.settle(engine.followers, linkView(), blind(), engine.now()); }
engine.afterRound = now => mover.round(engine.followers, linkView(), blind(), now);

// Where the cameras are, from the hub's page, unless somebody has set it here.
function takeWindows() {
  const cfg = engine.cfg, place = link.place;
  if (cfg.by_hand || !place) return;
  const { split, cams } = place.views[Math.min(cfg.view, place.views.length - 1)];
  const cameras = fromFields(split, cams);
  if (JSON.stringify([split, cameras]) === JSON.stringify([cfg.split, cfg.toJSON().cameras])) return;
  selWin = null;
  engine.setConfig({ split, cameras });
  toast('Windows from the hub: ' + place.name);
}

function arm(on) {
  mover.arm(on, engine.now());
  settle();
  render();
}

// A speed set by hand for want of a lens is kept; a hand on the lens's own is
// for this visit.
function keepSpeeds() {
  const byHand = [...mover.drives].map(([cam, d]) => [cam, d.follow.byHand]).filter(([, v]) => v !== SPEED_BY_HAND);
  store.set(KEY_SPEEDS, JSON.stringify(Object.fromEntries(byHand)));
}

// What this page tells the hub's page, every BEAT_MS: it is here, and what
// each camera is doing.
function trackerStatus() {
  const now = engine.now(), cams = {};
  for (const [cam, f] of engine.followers) cams[cam] = { state: f.state, doing: mover.doing(cam, now) };
  return { armed: mover.armed, cams };
}
if (link.opened) {
  window.addEventListener('message', ev => link.receive(ev));
  setInterval(() => link.beat(trackerStatus()), BEAT_MS);
  link.beat(trackerStatus());
}
document.addEventListener('visibilitychange', () => { settle(); render(); });
window.addEventListener('pagehide', () => {     // closing or reloading: stop first, then say so
  if (mover.armed) arm(false);
  link.bye();
});

function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove('show'), 2500);
}

// ==== the picture ===============================================================
const src = { kind: '', name: '', stream: null, objectUrl: '', fps: 0, error: '' };

function showSource(open) {
  sourceEl.hidden = !open;
  $('#source-btn').setAttribute('aria-pressed', open ? 'true' : 'false');
}

function stopSource() {
  // Whoever was being followed was in the old picture: in the new one the same
  // place is somebody else, and nobody picked them.
  if (src.kind) engine.release(null, 'the picture was changed');
  if (src.stream) for (const t of src.stream.getTracks()) t.stop();
  src.stream = null;
  if (src.objectUrl) URL.revokeObjectURL(src.objectUrl);
  src.objectUrl = '';
  video.srcObject = null;
  video.removeAttribute('src');
  video.load();
  src.kind = src.name = '';
}

function cameraError(e) {
  const name = e && e.name;
  if (name === 'NotAllowedError' || name === 'SecurityError')
    return 'The browser was not allowed to use the camera. Allow it for this page (the camera symbol in the address bar), ' +
           'and check that the computer lets this browser use cameras (on a Mac, System Settings → Privacy & Security → Camera; ' +
           'on Windows, Settings → Privacy & security → Camera).';
  if (name === 'NotFoundError' || name === 'OverconstrainedError')
    return 'That camera is not there now. Is the capture device plugged in?';
  if (name === 'NotReadableError' || name === 'AbortError')
    return 'The camera would not open: another program may be using it.';
  return 'The camera would not open: ' + ((e && e.message) || e);
}

function savedCamera() {
  try { return JSON.parse(store.get(KEY_CAMERA) || 'null'); } catch (e) { return null; }
}

// The cameras the browser offers. Their names only appear once the page has
// been allowed to use a camera, so until then it offers to ask.
async function listCameras() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) return [];
  const cams = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'videoinput');
  const named = cams.some(d => d.label);
  $('#allow-row').hidden = named;
  $('#pick-row').hidden = !named;
  const sel = $('#cam-list');
  const want = sel.value || (savedCamera() || {}).id;
  sel.textContent = '';
  for (const d of cams) sel.add(new Option(d.label || 'Camera', d.deviceId));
  if (!cams.length) sel.add(new Option('No camera found', ''));
  if (want && cams.some(d => d.deviceId === want)) sel.value = want;
  return cams;
}

async function allowCamera() {
  try {
    const s = await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
    for (const t of s.getTracks()) t.stop();
    src.error = '';
  } catch (e) {
    src.error = cameraError(e);
  }
  await listCameras();
  renderStatus();
}

async function useCamera(deviceId) {
  stopSource();
  src.error = '';
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: { deviceId: deviceId ? { exact: deviceId } : undefined,
               width: { ideal: 1920 }, height: { ideal: 1080 } },
    });
    const track = stream.getVideoTracks()[0];
    src.stream = stream;
    src.kind = 'camera';
    src.name = track.label || 'camera';
    track.addEventListener('ended', () => {
      if (src.stream !== stream) return;
      src.error = src.name + ' stopped sending pictures. Is it still plugged in?';
      showSource(true);
      settle();
      renderStatus();
    });
    for (const ev of ['mute', 'unmute'])       // the browser says none are coming, or are again
      track.addEventListener(ev, () => { if (src.stream === stream) { settle(); renderStatus(); } });
    video.srcObject = stream;
    await video.play();
    store.set(KEY_CAMERA, JSON.stringify({ id: track.getSettings().deviceId || deviceId, label: src.name }));
    showSource(false);
  } catch (e) {
    stopSource();
    src.error = cameraError(e);
    showSource(true);
  }
  await listCameras();
  renderStatus();
}

function playRecording(url, name, objectUrl) {
  stopSource();
  src.error = '';
  src.kind = 'recording';
  src.name = name;
  if (objectUrl) src.objectUrl = url;
  video.loop = true;
  video.src = url;
  video.play().catch(e => { src.error = 'The recording would not play: ' + e.message; renderStatus(); });
  showSource(false);
  renderStatus();
}

video.addEventListener('error', () => {
  if (src.kind !== 'recording') return;
  src.error = 'The recording would not play' + (video.error && video.error.message ? ': ' + video.error.message : '') +
              '. The browser may not read that kind of file: QuickTime (.mov, H.264) or .mp4 is safest.';
  renderStatus();
});

// Frames a second arriving. The video element is out of sight, so the browser
// may present few of them: count the frames it decodes, else those it shows,
// else take the camera's word for it.
let shown = 0, lastDecoded = null, fpsT0 = performance.now();
if ('requestVideoFrameCallback' in HTMLVideoElement.prototype) {
  const tick = () => { shown++; video.requestVideoFrameCallback(tick); };
  video.requestVideoFrameCallback(tick);
}
setInterval(() => {
  const t = performance.now(), span = (t - fpsT0) / 1000;
  const decoded = video.getVideoPlaybackQuality ? video.getVideoPlaybackQuality().totalVideoFrames : null;
  const byDecode = decoded !== null && lastDecoded !== null && decoded >= lastDecoded ? (decoded - lastDecoded) / span : 0;
  src.fps = Math.max(byDecode, shown / span);
  if (!src.fps && src.stream) src.fps = src.stream.getVideoTracks()[0].getSettings().frameRate || 0;
  if (video.paused) src.fps = 0;
  shown = 0;
  lastDecoded = decoded;
  fpsT0 = t;
  renderStatus();
}, 1000);

engine.setGrab(async () => {
  if (video.readyState < 2 || !video.videoWidth) return null;
  const image = await createImageBitmap(video);
  return { image, width: image.width, height: image.height };
});

$('#cam-allow').addEventListener('click', allowCamera);
$('#cam-use').addEventListener('click', () => { const id = $('#cam-list').value; if (id) useCamera(id); });
$('#file').addEventListener('change', ev => {
  const f = ev.target.files && ev.target.files[0];
  if (f) playRecording(URL.createObjectURL(f), f.name, true);
  ev.target.value = '';
});
if (navigator.mediaDevices && navigator.mediaDevices.addEventListener)
  navigator.mediaDevices.addEventListener('devicechange', () => listCameras());
$('#source-btn').addEventListener('click', () => {
  showSource(sourceEl.hidden);
  if (!sourceEl.hidden) listCameras();
});

// ==== the detector ===============================================================
let modelKey = MODELS[store.get(KEY_MODEL)] ? store.get(KEY_MODEL) : DEFAULT_MODEL;
let loading = '', detError = '', backendNote = '', keptNote = '';

async function loadDetector() {
  const key = modelKey, old = engine.detector;
  engine.setDetector(null);
  if (old) setTimeout(() => old.session.release().catch(() => {}), 2000);   // after any round still using it
  detError = backendNote = '';
  try {
    const d = await Detector.create(key, text => { loading = text; renderStatus(); });
    if (key !== modelKey) { d.session.release().catch(() => {}); return; }   // changed meanwhile
    engine.setDetector(d);
    if (d.backend !== 'webgpu')
      backendNote = 'This browser does not offer WebGPU, so the detector runs on the processor: slowly. ' +
                    'Chrome or Edge, or Safari on macOS 26 or later, uses the graphics chip.';
  } catch (e) {
    console.error(e);
    detError = 'The person detector did not load (' + ((e && e.message) || e) + '). ' +
               'It comes from the vendor folder beside this page: on a copy of the tracker, check that folder was copied too.';
  }
  loading = '';
  renderStatus();
}

$('#f-model').addEventListener('change', ev => {
  modelKey = ev.target.value;
  store.set(KEY_MODEL, modelKey);
  loadDetector();
});

// ==== status =======================================================================
// What the badge says: whether, and why not, this page moves mounts.
function mode() {
  if (!link.opened) return ['watch', 'Watch only · no mount moves',
    'This tracker finds people and shows what each camera would do. Opened from the hub’s page (http://<hub>/multicam), it can move the mounts.'];
  if (link.otherVersion) return ['bad', 'Hub link out of date', 'The hub’s page and this one speak different versions of the link: update the older one.'];
  if (!link.ok()) return ['bad', 'Hub link not answering', 'The hub’s page that opened this one is not answering: is it still open?'];
  if (!link.hub) return ['bad', 'Hub not connected', 'The hub’s page is open but not connected to the hub.'];
  if (!mover.armed) return ['ok', 'Linked · mounts still', 'Linked to the hub. Switch Move mounts on to let the cameras that are following someone move.'];
  switch (blind()) {
    case 'hidden': return ['watch', 'Mounts paused', 'This page is hidden, so it moves nothing until it is in view again.'];
    case 'recording': return ['watch', 'Recording · mounts still',
      'The people in a recording are not in the room, so nothing moves. Choose the capture device under Picture.'];
    case 'picture': return ['bad', 'No picture · mounts still', 'No picture is arriving, so nothing moves. See Picture.'];
    case 'slow': return ['bad', 'Too slow · mounts still',
      `Steering a mount takes at least ${MIN_ROUNDS_PER_S} detection rounds a second, and this page is managing ${engine.pace.toFixed(1)}. ` +
      'In Layout, raise Rounds or choose the smaller detector.'];
  }
  return ['go', 'Moving mounts', 'The cameras following someone move. Esc, or Move mounts, stops them.'];
}

function renderMode() {
  const [kind, text, title] = mode(), b = $('#mode');
  b.className = 'watch ' + kind;
  b.textContent = text;
  b.title = title;
  const a = $('#arm');
  a.hidden = !link.opened;
  a.disabled = !mover.armed && !(link.ok() && link.hub);
  a.setAttribute('aria-pressed', mover.armed ? 'true' : 'false');
  const c = $('#c-link');
  c.hidden = !link.opened || !link.origin;
  c.textContent = link.origin ? 'hub · ' + link.origin.replace(/^https?:\/\//, '') : '';
}

function renderStatus() {
  renderMode();
  const st = S.status || {};
  $('#c-source').textContent = src.name ? src.name + ' · ' + (src.fps ? src.fps.toFixed(1) + ' fps' : 'no frames') : 'no picture';
  const d = engine.detector;
  $('#c-detect').textContent = d && st.rounds_per_s
    ? st.rounds_per_s.toFixed(1) + ' rounds/s · ' + Math.round(st.detect_ms) + ' ms'
    : 'not detecting';
  $('#c-device').textContent = d ? (d.backend === 'webgpu' ? 'graphics chip' : 'processor') + ' · ' + d.name
                                 : (detError ? 'no detector' : 'detector loading');
  let msg = '';
  if (!window.isSecureContext || !navigator.mediaDevices)
    msg = 'This page has to be opened from its https:// address (or from this computer) for the browser to let it use a camera.';
  else msg = src.error || detError || st.error || '';
  const a = $('#alert');
  a.textContent = msg;
  a.hidden = !msg;
  const n = $('#notice'), note = loading || [backendNote, keptNote].filter(Boolean).join(' ');
  n.textContent = note;
  n.hidden = !note;
}

// ==== drawing ======================================================================
let drawQueued = false;
function render() {
  if (drawQueued) return;
  drawQueued = true;
  requestAnimationFrame(() => {
    drawQueued = false;
    S = engine.state();
    renderStatus();
    renderTiles(S);
    if (!setupEl.hidden) renderSetup(S);
  });
}
engine.onChange(() => { settle(); render(); });   // a release stops its mount at once
window.addEventListener('resize', render);

// ---- camera tiles ------------------------------------------------------------------
function makeTile(cam) {
  const el = $('#tile-t').content.firstElementChild.cloneNode(true);
  const t = {
    cam, el,
    canvas: $('canvas', el), note: $('.note', el),
    state: $('.state', el), move: $('.move', el), count: $('.count', el),
    where: $('.where', el), release: $('[data-act="release"]', el),
    speed: $('.speed', el), speedIn: $('.speed input', el), speedOut: $('.speed output', el),
    auto: $('.speed button', el), shot: $('.speed .shot', el),
  };
  t.ctx = t.canvas.getContext('2d');
  $('.cam', el).textContent = 'PTS ' + cam;
  t.canvas.setAttribute('aria-label', 'PTS ' + cam + '. Click a person to follow them.');
  t.canvas.addEventListener('click', ev => {
    const c = camState(cam);
    if (!c) return;
    const r = t.canvas.getBoundingClientRect();
    const j = engine.pick(cam, (ev.clientX - r.left) / r.width * c.rect[2],
                               (ev.clientY - r.top) / r.height * c.rect[3]);
    if (!j.ok) toast(j.message);
  });
  $('[data-act="follow"]', el).addEventListener('click', () => {
    const j = engine.followCentral(cam);
    if (!j.ok) toast(j.message);
  });
  t.release.addEventListener('click', () => engine.release(cam));
  t.follow = mover.drive(cam).follow;
  t.speedIn.min = SPEED_MIN;
  t.speedIn.max = SPEED_MAX;
  t.speedIn.setAttribute('aria-label', 'PTS ' + cam + ' speed');
  t.speedIn.addEventListener('pointerdown', () => { sliding = t; });
  t.speedIn.addEventListener('input', () => { t.follow.set(+t.speedIn.value); showSpeed(t); });
  t.speedIn.addEventListener('change', () => keepSpeed(t));
  t.auto.addEventListener('click', () => { t.follow.trim = 1; keepSpeed(t); });
  return t;
}

// ---- each camera's Speed ----
let sliding = null;             // the tile whose slider is under somebody's finger
for (const ev of ['pointerup', 'pointercancel']) window.addEventListener(ev, () => { sliding = null; }, true);

// The slider where the camera's lens, or the operator, has the speed: never
// moved from under a finger.
function showSpeed(t) {
  const f = t.follow;
  if (sliding !== t) t.speedIn.value = Math.round(f.speed);
  t.speedOut.textContent = Math.round(f.speed);
  t.auto.disabled = f.half === null;
  t.auto.setAttribute('aria-pressed', f.automatic ? 'true' : 'false');
  t.shot.textContent = f.shot || f.why;
  t.shot.title = f.why;
}

function keepSpeed(t) {
  log(`PTS ${t.cam}: speed ${Math.round(t.follow.speed)} (${t.follow.why})`);
  keepSpeeds();
  showSpeed(t);
}

const camState = cam => (S.cams || []).find(c => c.cam === cam);

function renderTiles(s) {
  const cams = (s.cams || []).slice().sort((a, b) => a.cam - b.cam);
  const seen = new Set(cams.map(c => c.cam));
  for (const [cam, t] of tiles) if (!seen.has(cam)) { t.el.remove(); tiles.delete(cam); }
  for (const c of cams) if (!tiles.has(c.cam)) tiles.set(c.cam, makeTile(c.cam));
  const order = cams.map(c => tiles.get(c.cam).el);
  if (order.some((el, i) => grid.children[i] !== el)) order.forEach(el => grid.appendChild(el));
  for (const c of cams) updateTile(tiles.get(c.cam), c);
  $('#empty').hidden = cams.length > 0;
}

function stateText(c) {
  if (c.state === 'following') return 'Following';
  if (c.state === 'searching') return (c.frozen ? 'Picture frozen ' : 'Searching ') + c.lost_for.toFixed(1) + ' s';
  if (c.state === 'lost') return c.frozen ? 'Picture frozen · given up' : 'Lost · given up';
  return c.note ? 'Released' : 'Not following';
}

// What the tile says the mount is doing: 'Moving …' only when this page has it
// moving; 'Would …' when it would, were Move mounts on.
function moveText(c) {
  if (c.state === 'idle' && c.note) return c.note;     // why the hub let it go
  if (c.state !== 'following') return '';
  const doing = mover.doing(c.cam, engine.now());
  const [mp, mt] = c.moving, [ex, ey] = c.err;
  if (!mp && !mt) return 'Holding';
  const parts = [];
  if (mp) parts.push(ex > 0 ? 'pan right' : 'pan left');
  if (mt) parts.push(ey > 0 ? 'tilt down' : 'tilt up');
  return (doing === 'moving' ? 'Moving ' : 'Would ') + parts.join(', ');
}

// What the hub has said of camera cam's mount, when it matters.
function mountNote(cam) {
  if (!link.ok()) return '';
  const m = link.mounts[cam];
  return m && m.pt ? '' : ' · not heard from the hub';
}

function updateTile(t, c) {
  t.el.dataset.state = c.state;
  t.state.textContent = stateText(c);
  const mvText = moveText(c);
  t.move.textContent = mvText;
  t.move.classList.toggle('go', mvText.startsWith('Would'));
  t.move.classList.toggle('live', mvText.startsWith('Moving'));
  t.count.textContent = c.people.length === 1 ? '1 person' : c.people.length + ' people';
  t.where.textContent = 'Window ' + (c.window + 1) + (c.large ? ' · large' : ' · small') + mountNote(c.cam);
  t.speed.hidden = !link.opened;
  showSpeed(t);
  t.release.disabled = c.state === 'idle';
  t.note.hidden = !!engine.frame;
  drawTile(t, c);
}

function fitCanvas(cv, ratio) {
  if (cv.style.aspectRatio !== ratio) cv.style.aspectRatio = ratio;
  const dpr = window.devicePixelRatio || 1;
  const W = Math.max(1, Math.round(cv.clientWidth * dpr));
  const H = Math.max(1, Math.round(cv.clientHeight * dpr));
  if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
  return [W, H, dpr];
}

function strokeBox(g, b, k, color, width) {
  const [x, y, w, h] = b;
  g.lineWidth = width + 2;
  g.strokeStyle = 'rgba(0,0,0,.55)';
  g.strokeRect(x * k, y * k, w * k, h * k);
  g.lineWidth = width;
  g.strokeStyle = color;
  g.strokeRect(x * k, y * k, w * k, h * k);
}

function drawHead(g, p, k, color, dpr, big) {
  const r = (big ? 5 : 3.5) * dpr;
  g.lineWidth = 2 * dpr;
  if (p.head) {
    const [hx, hy] = p.head;
    g.beginPath();
    g.arc(hx * k, hy * k, r, 0, Math.PI * 2);
    g.strokeStyle = 'rgba(0,0,0,.6)';
    g.stroke();
    if (p.from === 'face') { g.fillStyle = color; g.fill(); }
    else { g.strokeStyle = color; g.lineWidth = 1.5 * dpr; g.stroke(); }  // from the shoulders
  } else {                                                          // no head seen: top of the box
    const [x, y, w] = p.box;
    g.fillStyle = color;
    g.fillRect((x + w / 2) * k - r, y * k - r / 2, 2 * r, r);
  }
}

function drawTile(t, c) {
  const [rx, ry, rw, rh] = c.rect;
  const [W, H, dpr] = fitCanvas(t.canvas, rw + ' / ' + rh);
  const g = t.ctx;
  g.fillStyle = '#000';
  g.fillRect(0, 0, W, H);
  if (engine.frame) g.drawImage(engine.frame, rx, ry, rw, rh, 0, 0, W, H);
  const k = W / rw;
  const [tx, ty] = c.target[0] ? c.target : [rw / 2, rh / 3];
  const going = c.state === 'following' && (c.moving[0] || c.moving[1]);

  if (c.state !== 'idle' && c.hold > 0) {                 // the hold box
    g.setLineDash([6 * dpr, 5 * dpr]);
    g.lineWidth = 1.5 * dpr;
    g.strokeStyle = 'rgba(255,255,255,.5)';
    g.strokeRect((tx - c.hold * rw) * k, (ty - c.hold * rh) * k, 2 * c.hold * rw * k, 2 * c.hold * rh * k);
    g.setLineDash([]);
  }
  const a = 9 * dpr;                                       // the target
  g.lineWidth = 1.5 * dpr;
  g.strokeStyle = 'rgba(255,255,255,.85)';
  g.beginPath();
  g.moveTo(tx * k - a, ty * k); g.lineTo(tx * k + a, ty * k);
  g.moveTo(tx * k, ty * k - a); g.lineTo(tx * k, ty * k + a);
  g.stroke();

  c.people.forEach((p, i) => {                              // everyone found
    const mine = i === c.picked;
    const color = mine ? (going ? AMBER : GREEN) : 'rgba(255,255,255,.8)';
    strokeBox(g, p.box, k, color, (mine ? 3 : 1.5) * dpr);
    drawHead(g, p, k, color, dpr, mine);
  });
  if ((c.state === 'searching' || c.state === 'lost') && c.box) {   // where they were last
    g.setLineDash([8 * dpr, 6 * dpr]);
    strokeBox(g, c.box, k, c.state === 'lost' ? RED : YELLOW, 2.5 * dpr);
    g.setLineDash([]);
  }
  if (going && c.aim) {                                     // the way the mount would go
    g.strokeStyle = AMBER;
    g.lineWidth = 2 * dpr;
    g.beginPath();
    g.moveTo(c.aim[0] * k, c.aim[1] * k);
    g.lineTo(tx * k, ty * k);
    g.stroke();
  }
}

// ---- layout panel ------------------------------------------------------------------
function renderSetup(s) {
  const cfg = s.config;
  document.querySelectorAll('#quad button').forEach(b => {
    const on = !!cfg.split[+b.dataset.q];
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
    b.textContent = on ? '4 small' : '1 large';
  });
  $('#views').textContent = (4 + 3 * cfg.split.filter(Boolean).length) + ' views';
  for (const f of FIELDS) {
    const el = $('#' + f.id);
    if (document.activeElement !== el) el.value = (cfg[f.key] * f.scale).toFixed(f.dp);
  }
  $('#f-model').value = modelKey;
  renderFrom(cfg);
  drawMultiview(s);
  renderAssign(s);
  renderCamMap(s);
}

// Whether the windows come from the hub or were set here, which of the
// switcher's multiviews is the picture, and what is not in it.
function renderFrom(cfg) {
  const p = link.place, views = p ? p.views.length : 0, row = $('#view-row');
  $('#from-row').hidden = !link.opened;
  $('#from-hub').setAttribute('aria-pressed', cfg.by_hand ? 'false' : 'true');
  $('#by-hand').setAttribute('aria-pressed', cfg.by_hand ? 'true' : 'false');
  row.hidden = cfg.by_hand || views < 2;
  if (row.children.length !== views + 1) {
    while (row.children.length > 1) row.lastChild.remove();
    for (let v = 0; v < views; v++) {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = String(v + 1);
      b.setAttribute('aria-label', 'Multiview ' + (v + 1));
      b.addEventListener('click', () => { engine.setConfig({ view: v }); takeWindows(); });
      row.appendChild(b);
    }
  }
  [...row.children].slice(1).forEach((b, v) => b.setAttribute('aria-pressed', v === Math.min(cfg.view, views - 1) ? 'true' : 'false'));
  let says = '';
  if (link.opened && cfg.by_hand) says = 'Set by hand. It stays like this, whatever the switcher shows.';
  else if (link.opened && !p) says = 'The hub has not said where the cameras are. Until it does, what is set here counts.';
  else if (p && !cfg.by_hand) {
    const out = p.cams.filter(c => !Object.values(cfg.cameras).includes(c)).map(c => 'PTS ' + c);
    says = p.name + (p.said ? ': as its switcher shows them.'
                            : ': its switcher has not said what it shows, so inputs 1 to 8 count as the two rows along the bottom.') +
           (out.length ? ` ${out.join(', ')}: in no window of this multiview.` : '');
  }
  $('#from-says').textContent = says;
}

// The PTS cameras to choose from: the ones at this location, and any other that
// has a window.
function choices(cams) {
  const here = link.place ? link.place.cams : FIRST_CAMERAS;
  return here.concat(Object.values(cams).filter(c => !here.includes(c)).sort((a, b) => a - b));
}

// A list of the camera numbers that are not among those.
function otherCams(shown, pick) {
  const sel = document.createElement('select');
  sel.setAttribute('aria-label', 'Another PTS camera');
  sel.add(new Option('Another…', ''));
  for (let cam = 1; cam <= MAX_CAMERAS; cam++) if (!shown.includes(cam)) sel.add(new Option('PTS ' + cam, String(cam)));
  sel.addEventListener('change', () => { if (sel.value) pick(+sel.value); });
  return sel;
}

function drawMultiview(s) {
  const [FW, FH] = s.frame;
  const [W, H, dpr] = fitCanvas(mv, FW + ' / ' + FH);
  const g = mv.getContext('2d');
  const k = W / FW;
  g.fillStyle = '#000';
  g.fillRect(0, 0, W, H);
  if (engine.frame) g.drawImage(engine.frame, 0, 0, W, H);
  g.fillStyle = 'rgba(0,0,0,.25)';
  g.fillRect(0, 0, W, H);
  g.font = `600 ${12 * dpr}px system-ui, sans-serif`;
  g.textBaseline = 'middle';
  for (const w of s.windows) {
    const [x, y, ww, hh] = w.rect;
    const sel = w.index === selWin;
    if (!w.cam) {                                            // not tracked: dimmed
      g.fillStyle = 'rgba(0,0,0,.55)';
      g.fillRect(x * k, y * k, ww * k, hh * k);
    }
    g.lineWidth = (sel ? 3 : 1) * dpr;
    g.strokeStyle = sel ? BLUE : 'rgba(255,255,255,.6)';
    g.strokeRect(x * k + g.lineWidth / 2, y * k + g.lineWidth / 2, ww * k - g.lineWidth, hh * k - g.lineWidth);
    const n = String(w.index + 1);
    const pad = 5 * dpr, bw = g.measureText(n).width + 2 * pad, bh = 18 * dpr;
    g.fillStyle = 'rgba(0,0,0,.7)';
    g.fillRect(x * k + 4 * dpr, y * k + 4 * dpr, bw, bh);
    g.fillStyle = '#fff';
    g.fillText(n, x * k + 4 * dpr + pad, y * k + 4 * dpr + bh / 2);
    if (w.cam) {                       // centred, but never over the window's number
      const label = 'PTS ' + w.cam;
      const lw = g.measureText(label).width + 2 * pad;
      const lx = Math.max(x * k + ww * k / 2 - lw / 2, x * k + 8 * dpr + bw);
      const ly = y * k + 4 * dpr;
      g.fillStyle = CAM_BG;
      g.fillRect(lx, ly, lw, bh);
      g.fillStyle = CAM_COLOR;
      g.fillText(label, lx + pad, ly + bh / 2);
    } else {                           // in the middle, clear of the number
      const label = 'not tracked';
      g.fillStyle = 'rgba(255,255,255,.6)';
      g.fillText(label, x * k + ww * k / 2 - g.measureText(label).width / 2, y * k + hh * k / 2);
    }
  }
  g.setLineDash([5 * dpr, 4 * dpr]);                         // what the detector sees
  g.lineWidth = 1.5 * dpr;
  g.strokeStyle = CAM_COLOR;
  for (const c of s.cams) {
    const [x, y, w, h] = c.rect;
    g.strokeRect(x * k, y * k, w * k, h * k);
  }
  g.setLineDash([]);
}

let assignKey = '';
function renderAssign(s) {
  const box = $('#assign');
  const wins = s.windows;
  const cams = s.config.cameras;
  const list = choices(cams);
  const key = [selWin, JSON.stringify(cams), wins.length, list].join('|');
  if (key === assignKey) return;
  assignKey = key;
  box.textContent = '';
  if (selWin === null || selWin >= wins.length) {
    const p = document.createElement('span');
    p.className = 'hint';
    p.textContent = 'Click a window above to choose which PTS camera it shows.';
    box.appendChild(p);
    return;
  }
  const w = wins[selWin];
  const head = document.createElement('strong');
  head.textContent = 'Window ' + (selWin + 1) + (w.large ? ' (large):' : ' (small):');
  box.appendChild(head);
  const where = windowOf(cams);
  for (const cam of [null, ...list]) {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = cam ? 'PTS ' + cam : 'Not tracked';
    b.setAttribute('aria-pressed', (cam ? w.cam === cam : !w.cam) ? 'true' : 'false');
    if (cam && where[cam] !== undefined && where[cam] !== selWin)
      b.title = 'PTS ' + cam + ' is on window ' + (where[cam] + 1) + ' now; this moves it here';
    b.addEventListener('click', () => setWindow(selWin, cam));
    box.appendChild(b);
  }
  box.appendChild(otherCams(list, cam => setWindow(selWin, cam)));
}

// PTS camera -> window index, from the settings' window -> PTS camera.
function windowOf(cams) {
  const where = {};
  for (const [k, v] of Object.entries(cams)) where[v] = +k;
  return where;
}

let mapKey = '';
function renderCamMap(s) {
  const box = $('#cam-map');
  const wins = s.windows;
  const cams = s.config.cameras;
  const list = choices(cams);
  const key = JSON.stringify(cams) + '|' + wins.map(w => (w.large ? 'L' : 's')).join('') + '|' + list;
  if (key === mapKey || box.contains(document.activeElement)) return;
  mapKey = key;
  const where = windowOf(cams);
  box.textContent = '';
  for (const cam of list) {
    const lab = document.createElement('label');
    lab.htmlFor = 'map-' + cam;
    const chip = document.createElement('span');
    chip.className = 'cam';
    chip.textContent = 'PTS ' + cam;
    lab.appendChild(chip);
    const sel = document.createElement('select');
    sel.id = 'map-' + cam;
    sel.add(new Option('Not tracked', ''));
    for (const w of wins) {
      const other = cams[w.index];
      sel.add(new Option('Window ' + (w.index + 1) + (w.large ? ' (large)' : '') +
                         (other && other !== cam ? ' · now PTS ' + other : ''), String(w.index)));
    }
    sel.value = where[cam] !== undefined && where[cam] < wins.length ? String(where[cam]) : '';
    sel.addEventListener('change', () => {
      sel.blur();                         // so the list redraws with the change
      setWindow(sel.value === '' ? null : +sel.value, cam, sel.value === '');
    });
    box.append(lab, sel);
  }
}

// Show PTS camera `cam` in window `win` (win null: `cam` not tracked), or with
// cam null, leave window `win` untracked. One camera, one window: the camera
// leaves its old window, and whatever the window showed is no longer tracked.
// From here on the windows are set by hand: the hub's no longer change them.
function setWindow(win, cam, untrack) {
  const cams = Object.assign({}, S.config.cameras);
  const bumped = win !== null && cam && cams[win] && cams[win] !== cam ? cams[win] : null;
  for (const k of Object.keys(cams))
    if ((cam && cams[k] === cam) || (win !== null && +k === win)) delete cams[k];
  if (cam && win !== null && !untrack) cams[win] = cam;
  const j = engine.setConfig({ cameras: cams, by_hand: true });
  if (!j.ok) { toast(j.message); return; }
  if (!cam) toast('Window ' + (win + 1) + ' is not tracked');
  else if (win === null || untrack) toast('PTS ' + cam + ' is not tracked');
  else toast('PTS ' + cam + ' is window ' + (win + 1) + (bumped ? '; PTS ' + bumped + ' is not tracked now' : ''));
}

mv.addEventListener('click', ev => {
  const r = mv.getBoundingClientRect();
  const [FW, FH] = S.frame;
  const x = (ev.clientX - r.left) / r.width * FW, y = (ev.clientY - r.top) / r.height * FH;
  const w = S.windows.find(w => x >= w.rect[0] && x < w.rect[0] + w.rect[2] &&
                                y >= w.rect[1] && y < w.rect[1] + w.rect[3]);
  selWin = w ? w.index : null;
  renderSetup(S);
});

document.querySelectorAll('#quad button').forEach(b => b.addEventListener('click', () => {
  const split = S.config.split.slice();
  split[+b.dataset.q] = !split[+b.dataset.q];
  selWin = null;
  const j = engine.setConfig({ split, by_hand: true });
  if (j.message) toast(j.message);
}));
$('#from-hub').addEventListener('click', () => { engine.setConfig({ by_hand: false }); takeWindows(); });
$('#by-hand').addEventListener('click', () => engine.setConfig({ by_hand: true }));

for (const f of FIELDS) {
  $('#' + f.id).addEventListener('change', ev => {
    const v = parseFloat(ev.target.value);
    if (!Number.isFinite(v)) return;
    const j = engine.setConfig({ [f.key]: v / f.scale });
    if (!j.ok) toast(j.message);
  });
}

$('#layout-btn').addEventListener('click', ev => {
  setupEl.hidden = !setupEl.hidden;
  ev.currentTarget.setAttribute('aria-pressed', setupEl.hidden ? 'false' : 'true');
  render();
});
$('#release-all').addEventListener('click', () => engine.release());
$('#arm').addEventListener('click', () => {
  arm(!mover.armed);
  if (mover.armed) toast('Move mounts on: cameras following someone move');
});
document.addEventListener('keydown', ev => {       // Esc: everything still, at once
  if (ev.key === 'Escape' && mover.armed) { arm(false); toast('Move mounts off'); }
});

// ==== start ==========================================================================
async function start() {
  render();
  engine.start();
  loadDetector();
  keepPage();
  openedFromCopy().then(t => {
    if (!t) return;
    keptNote = 'The site did not answer, so this is the copy this browser kept on ' +
      t.toLocaleString(undefined, { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) + '.';
    renderStatus();
  });
  const asked = new URLSearchParams(location.search).get('video');    // a recording by address
  if (asked) {
    playRecording(asked, decodeURIComponent(asked.split('/').pop() || 'recording'), false);
    return;
  }
  if (!window.isSecureContext || !navigator.mediaDevices) { showSource(true); renderStatus(); return; }
  const cams = await listCameras();
  const saved = savedCamera();
  if (saved && cams.some(d => d.deviceId === saved.id && d.label)) await useCamera(saved.id);
  else showSource(true);
  renderStatus();
}

start();
