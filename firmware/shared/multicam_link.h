#pragma once
/*
 * multicam_link.h — the multicam tracker's link to the hub, served by the hub
 * at http://<hub>/multicam.
 *
 * The tracker (docs/multicam) is an https page: the browser lets it use a
 * camera and the graphics chip only from https, and lets no https page open a
 * connection to the hub's plain http address. This page is the go-between. It
 * is the hub's own, so it reaches the hub's WebSocket like the web app does;
 * it opens the tracker in a window of its own, and the two talk with
 * postMessage (docs/multicam/link.js says what each sends).
 *
 * What it passes on: the tracker's pan/tilt jogs, and its taking and letting
 * go of cameras (CMD_MC_TAKE, CMD_MC_JOG, CMD_MC_LET_GO). The hub sends a jog
 * on as the PC tracker's CMD_JOG, at the speed preset the tracker worked it
 * out for, only for a camera it holds for the tracker, and any other move of
 * that camera releases it (multicam_hold.h): this page tells the tracker so,
 * and why.
 *
 * It tells the tracker what each camera says of its lens and of the picture it
 * records, and the mount's own speeds: how fast to turn after somebody depends on
 * them (docs/multicam/law.js).
 *
 * And it tells the tracker where the cameras are in the multiview, so that nobody
 * has to say it twice: the hub knows each camera's input at the switcher
 * (locations.h), and the switcher says which input each window shows. What a
 * switcher said last is kept in this browser, by its address: a hub that has just
 * restarted has not heard from it yet, and a guess for those seconds would let go
 * of everyone the tracker follows. Which location this computer is at is asked
 * once and kept where the web app keeps it.
 *
 * Each command says which page it comes from, by a number the page picks when
 * it opens. With two of these pages open, each with its own tracker, a camera
 * belongs to the one that took it, and one closing leaves the other's alone.
 *
 * Nothing is kept for later: a jog that cannot go now (no hub, a backed-up
 * socket) is dropped, and so is a move that took longer than LATE_MS to get
 * here (this page stalled, and the moves queued behind it are out of date; a
 * stop is never out of date, so it goes). The mount stops by itself 0.5 s
 * after its last jog (the Teensy's watchdog).
 *
 * Its own sends, all stops: when the tracker closes or stops answering, and
 * its Stop all button. A stop goes only to a mount the tracker set moving
 * within STOP_WORTH_MS, because a pan/tilt jog, a zero one too, drops a
 * look-at subject (the Teensy's CMD_JOG). When the tracker closes, and on Stop
 * all, it also gives every camera back to the hub; when the tracker only goes
 * quiet (hidden, say) it does not, so it carries on when it comes back.
 *
 * The tracker's address is a setting kept in this browser, never written here:
 * anyone can host the tracker (docs/multicam/README.md).
 *
 * tools/test_multicam_link.py runs this page's script in node.
 */

static const char MULTICAM_LINK_HTML[] PROGMEM = R"rawhtml(
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Multicam tracker link</title>
<style>
:root{color-scheme:dark;--bg:#121212;--surf:#1e1e1e;--surf2:#2a2a2a;--border:#333;
  --text:#e0e0e0;--text2:#b4b4b4;--dim:#808080;--green-lit:#66bb6a;--red:#b71c1c;
  --red-lit:#ef5350;--amber:#ffa726;--yellow:#ffc107;--blue:#1565c0;--blue-lit:#2196f3;
  --cam-bg:#1B3A1D;--cam-color:#A5D6A7;--mono:ui-monospace,Menlo,Consolas,monospace;}
*{box-sizing:border-box;}
[hidden]{display:none!important;}
html,body{margin:0;background:var(--bg);color:var(--text);
  font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;}
main{max-width:760px;margin:0 auto;padding:16px;display:grid;gap:14px;}
h1{font-size:16px;font-weight:650;margin:0;}
h1 span{color:var(--dim);font-weight:500;margin-right:4px;}
h2{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.1em;
  color:var(--text2);margin:0 0 8px;}
section{background:var(--surf);border:1px solid var(--border);border-radius:8px;padding:12px;}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;}
.pill{border:1px solid var(--border);border-radius:999px;padding:2px 10px;font-size:12px;
  font-weight:650;white-space:nowrap;}
.pill.ok{border-color:var(--green-lit);color:var(--green-lit);}
.pill.bad{border-color:var(--red-lit);color:var(--red-lit);}
.pill.warn{border-color:var(--yellow);color:var(--yellow);}
.pill.go{background:var(--amber);border-color:var(--amber);color:#1a1200;}
input,select{flex:1;min-width:0;font:13px var(--mono);color:var(--text);background:var(--bg);
  border:1px solid var(--border);border-radius:4px;padding:7px 8px;}
select{flex:0 1 260px;font:inherit;}
button{font:inherit;color:var(--text);background:var(--surf2);border:1px solid var(--border);
  border-radius:6px;padding:7px 14px;cursor:pointer;}
button.primary{background:var(--blue);border-color:var(--blue-lit);color:#fff;}
button.stop{background:var(--red);border-color:var(--red-lit);color:#fff;font-weight:700;
  letter-spacing:.06em;text-transform:uppercase;padding:12px 18px;width:100%;}
button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--blue-lit);outline-offset:2px;}
.hint{color:var(--dim);font-size:12px;margin:8px 0 0;}
.err{color:var(--red-lit);font-size:13px;margin:8px 0 0;}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;}
th{text-align:left;font-size:11px;font-weight:600;color:var(--dim);padding:0 6px 6px;}
td{padding:6px;border-top:1px solid var(--border);}
td.cam span{background:var(--cam-bg);color:var(--cam-color);font-weight:700;border-radius:4px;
  padding:1px 8px;font-size:13px;}
td.dim{color:var(--dim);}
td.go{color:var(--amber);font-weight:650;}
td.warn{color:var(--yellow);}
ol{margin:0;padding:0;list-style:none;font:12px var(--mono);color:var(--text2);}
ol li{padding:2px 0;border-top:1px solid #262626;}
ol li:first-child{border-top:0;}
</style>
</head>
<body>
<main>
  <div class="row">
    <h1><span>PTS</span>Multicam tracker link</h1>
    <span class="pill" id="hub">Connecting to the hub…</span>
    <span class="pill" id="trk">Tracker not open</span>
  </div>

  <section>
    <h2>Tracker</h2>
    <div class="row">
      <input id="addr" type="url" spellcheck="false" autocomplete="off"
             placeholder="https://…/multicam/" aria-label="The tracker's address">
      <button id="open" class="primary" type="button">Open the tracker</button>
    </div>
    <p class="err" id="addr-err" role="alert" hidden></p>
    <p class="hint">The address of the tracker page: your own copy of it (docs/multicam/README.md in the PTS repository says how to host one). This browser keeps it. Keep this page open, in a window of its own: it carries the tracker's moves to the hub.</p>
  </section>

  <section id="where" hidden>
    <h2>Location</h2>
    <div class="row"><select id="loc" aria-label="The location this computer is at"></select></div>
    <p class="hint" id="where-says"></p>
  </section>

  <section>
    <h2>Mounts</h2>
    <table>
      <thead><tr><th>Camera</th><th>Hub last heard it</th><th>Lens</th><th>Tracker</th></tr></thead>
      <tbody id="mounts"></tbody>
    </table>
    <p class="hint">Only pan and tilt, and only while the tracker's Move mounts is on. A mount stops by itself half a second after its last move. Moving a camera any other way (a jog, a position, a look-at subject, a slide, a run, E-STOP), from anywhere, takes it back from the tracker, and so does CV Track on the PC app, for as long as it runs.</p>
  </section>

  <button id="stop-all" class="stop" type="button">Stop all</button>

  <section>
    <h2>Recent</h2>
    <ol id="events"></ol>
  </section>
</main>
<script>
'use strict';
const PROTOCOL = 'pts-multicam-link', VERSION = 1;   // docs/multicam/link.js
const NUM_MOUNTS = 20, HUB_SENTINEL = 0xFE;         // shared/protocol.h
const CMD_GET_CONFIG = 0x12, CMD_STATUS = 0x80, CMD_CONFIG_REPORT = 0x86;
const CMD_MC_TAKE = 0xB0, CMD_MC_LET_GO = 0xB1, CMD_MC_JOG = 0xB2, CMD_MC_RELEASED = 0xB3;
const CMD_LOCATION = 0xB9, CMD_MULTIVIEW = 0xBA, CMD_CAM_STATUS = 0xA2;
const LOC_ASK = 0, LOC_MULTIVIEWS = 4, LOC_MAX = 4, LOC_FIXED = 19, ATEM_CONNECTED = 3;   // shared/locations.h
const STOP_WORTH_MS = 750;         // after its last moving jog, a mount has stopped by itself
const LATE_MS = 250;               // a jog this old when it gets here is out of date: dropped
const TRACKER_SILENT_MS = 1000;    // no hello for this long: the tracker has gone
const RECONNECT_MS = 1000;
const BACKED_UP = 2048;            // bytes waiting in the socket: drop a jog, never queue it
const WHERE_MS = 5000;             // the locations and multiviews are asked for this often
const ASK_AGAIN_MS = 2000;         // a mount's speeds not said for this long: asked again
const VIEWS_LATE_MS = 3000;        // a connected switcher's multiviews not heard for this long: it has none
const VIEWS_KEPT = 8;              // switchers whose multiviews this browser keeps
const KEY_ADDR = 'pts.multicam.trackerAddress';
const KEY_PLACE = 'pts.location';           // the web app's own: a browser is at one location
const KEY_VIEWS = 'pts.multicam.views';     // a switcher's address -> what its multiviews showed last
const WINDOW_NAME = 'pts-multicam-tracker';

function crc16(buf, s, e) {        // CRC-16/CCITT-FALSE, as shared/protocol.h
  let c = 0xFFFF;
  for (let i = s; i < e; i++) {
    c ^= buf[i] << 8;
    for (let b = 0; b < 8; b++) c = (c & 0x8000) ? ((c << 1) ^ 0x1021) & 0xFFFF : (c << 1) & 0xFFFF;
  }
  return c;
}

function buildPkt(seq, mountId, cmd, payload) {
  const plen = payload ? payload.length : 0;
  const buf = new Uint8Array(9 + plen);
  buf[0] = 0xAA; buf[1] = 0x55; buf[2] = 4 + plen;
  buf[3] = mountId; buf[4] = (seq >> 8) & 0xFF; buf[5] = seq & 0xFF; buf[6] = cmd;
  if (payload) buf.set(payload, 7);
  const crc = crc16(buf, 2, 7 + plen);
  buf[7 + plen] = (crc >> 8) & 0xFF; buf[8 + plen] = crc & 0xFF;
  return buf;
}

// The tracker's jog: pan, tilt (int16, big-endian), the pan/tilt preset they
// were worked out for (0: it did not say), and this page's number. The hub adds
// the rest.
function mcJogPayload(pan, tilt, pt, id) {
  const p = new Uint8Array(7), v = new DataView(p.buffer);
  v.setInt16(0, pan, false);
  v.setInt16(2, tilt, false);
  p[4] = pt;
  v.setUint16(5, id, false);
  return p;
}

// Taking a camera or letting it go: this page's number.
function mcIdPayload(id) { return new Uint8Array([id >> 8, id & 0xFF]); }

// Why the hub let a camera go, and from where: CMD_MC_RELEASED, in the hub's
// own words (shared/multicam_hold.h, mc_why_text and mc_src_text).
const MC_WHY = { 1: 'jogged', 2: 'sent to a position', 3: 'given a look-at subject',
                 4: 'slid along its rail', 5: 'a run started or stopped', 6: 'E-STOP',
                 7: 'homed', 8: 'let go by the tracker', 9: 'taken by CV Track',
                 10: 'another tracker has it' };
const MC_SRC = { 1: 'the web app', 2: 'the PC app', 3: 'a hub display', 4: 'OSC' };
function releaseText(why, src) {
  return (MC_WHY[why] || 'moved') + (MC_SRC[src] ? ' from ' + MC_SRC[src] : '');
}

// Every whole packet in a WebSocket frame (the hub may send several in one).
function packets(buf) {
  const out = [];
  let off = 0;
  while (off + 9 <= buf.length) {
    if (buf[off] !== 0xAA || buf[off + 1] !== 0x55) { off++; continue; }
    const plen = buf[off + 2] - 4;
    if (plen < 0 || off + 9 + plen > buf.length) { off++; continue; }
    const crc = (buf[off + 7 + plen] << 8) | buf[off + 8 + plen];
    if (crc16(buf, off + 2, off + 7 + plen) !== crc) { off++; continue; }
    out.push({ mount: buf[off + 3], cmd: buf[off + 6], payload: buf.subarray(off + 7, off + 7 + plen) });
    off += 9 + plen;
  }
  return out;
}

// What a camera says of its lens or of the picture it records, from its own report
// passed on in CMD_CAM_STATUS ([4] the category, [5] the parameter, int16s from
// [8], little-endian); {} for all its others. windowed: a crop of the sensor, so a
// closer shot through the same lens.
const FORMAT_WINDOWED = 0x10;                // as pc_app/comms/protocol.py
function readCamera(p) {
  const v = new DataView(p.buffer, p.byteOffset, p.byteLength), at = i => v.getInt16(8 + 2 * i, true);
  if (p[4] === 0 && p[5] === 7 && p.length >= 10) return { focal: at(0) };
  if (p[4] === 1 && p[5] === 9 && p.length >= 16)
    return { format: [at(2), at(3), p.length >= 18 && (at(4) & FORMAT_WINDOWED) !== 0] };
  return {};
}

// A location, from CMD_LOCATION, or null.
function readLocation(p) {
  const a = 6 + p[5];                       // its settings, behind the switcher's name
  if (p.length < 6 || p.length < a + LOC_FIXED || p[0] >= LOC_MAX) return null;
  const words = (from, to) => new TextDecoder().decode(p.subarray(from, to));
  const bytes = (from, n) => Array.from(p.subarray(from, from + n)), ip = bytes(a, 4);
  return { no: p[0], there: p[1], saved: p[2] !== 0, state: p[3], switcher: words(6, a),
           ip: ip.some(b => b) ? ip.join('.') : '', cams: bytes(a + 4, 5),
           inputs: [9, 11, 13, 15, 17].map(k => (p[a + k] << 8) | p[a + k + 1]),
           name: words(a + LOC_FIXED) || 'Location ' + (p[0] + 1) };
}

// One of the multiviews of a location's switcher, from CMD_MULTIVIEW, or null.
// shows: the input in each of its 16 fields, four to a row; a large window's is
// in the first of its four fields. layout: its quarters, bit 0 top left, 1 top
// right, 2 and 3 below; a set bit is four small windows.
function readMultiview(p) {
  if (p.length < 36 || p[0] >= LOC_MAX || p[1] >= p[2]) return null;
  const shows = [];
  for (let f = 0; f < 16; f++) shows.push((p[4 + 2 * f] << 8) | p[5 + 2 * f]);
  return { no: p[0], view: p[1], of: p[2], layout: p[3], shows };
}

// What a multiview usually shows, for as long as the switcher has not said:
// preview and program large at the top, inputs 1 to 8 in two rows below them.
const USUAL = { layout: 0x0C, shows: [0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8] };

// A multiview as the tracker takes it: which quarters have four small windows,
// and the field each camera of the location is in. An input in two windows
// counts in the large one: there is more of the picture in it.
function camsIn(view, loc) {
  const split = [0, 1, 2, 3].map(q => (view.layout >> q & 1) === 1), cams = {};
  const small = f => split[2 * (f >> 3) + (f >> 1 & 1)];
  loc.cams.forEach((cam, i) => {
    if (!cam || !loc.inputs[i]) return;
    const fields = view.shows.map((input, f) => f).filter(f => view.shows[f] === loc.inputs[i]);
    fields.sort((a, b) => small(a) - small(b) || a - b);
    if (fields.length) cams[fields[0]] = cam;
  });
  return { split, cams };
}

// What this browser kept, or {}: it may be damaged, and the page must open anyway.
function readKept(text) { try { return JSON.parse(text) || {}; } catch (e) { return {}; } }
function readKeptViews(text) {
  const whole = m => m && Number.isInteger(m.layout) && Array.isArray(m.shows) && m.shows.length === 16 && m.shows.every(Number.isInteger);
  return Object.fromEntries(Object.entries(readKept(text)).filter(([, v]) => Array.isArray(v) && v.length && v.every(whole)));
}

// The tracker's site, from its address, or '' if the address cannot be the
// tracker's: it must be https, or this computer's own address.
function trackerOrigin(addr) {
  let u;
  try { u = new URL(addr); } catch (e) { return ''; }
  if (u.protocol === 'https:') return u.origin;
  if (u.protocol === 'http:' && /^(localhost|127\.0\.0\.1|\[::1\])$/.test(u.hostname)) return u.origin;
  return '';
}

// The link itself. Everything it needs is handed in, so the test can run it:
//   openSocket()       -> a WebSocket-like object (binaryType, send, close,
//                         readyState, bufferedAmount, onopen/onclose/onmessage)
//   openWindow(url)    -> the tracker's window, or null if the browser refused
//   store              { get(k), set(k, v) }
//   now()              ms, for this page's own timing
//   wall()             ms, Date.now(): the clock the tracker stamps its jogs with
//   log(text)          one line for the page's Recent list
//   changed()          redraw
//   id                 this page's number, 1-65535, for the hub to tell two apart
function createLink({ openSocket, openWindow, store, now, wall = () => Date.now(), log = () => {}, changed = () => {},
                      id = 1 + Math.floor(Math.random() * 0xFFFF) }) {
  const mounts = {};
  for (let i = 1; i <= NUM_MOUNTS; i++)
    mounts[i] = { pt: 0, sl: 0, heardAt: null, presets: null, askedAt: -Infinity, movedAt: null,
                  focal: null, format: null,
                  jogs: 0, dropped: 0, late: 0, lateSaidAt: -Infinity, released: '', taken: false };
  const at = readKept(store.get(KEY_PLACE)).at;
  const L = {
    mounts, id,
    ws: null, wsOpen: false, lastTry: -Infinity, seq: 0,
    address: (store.get(KEY_ADDR) || ''),
    tracker: null,          // the tracker's window
    helloAt: -Infinity,     // its last hello
    trackerSaid: {},        // ... and what it said
    gone: true,             // no tracker answering
    locations: {},          // number -> as the hub last said it
    at: Number.isInteger(at) ? at : null,       // the location this computer is at
    views: readKeptViews(store.get(KEY_VIEWS)), // address -> [{ layout, shows }], the newest last
    arriving: { no: -1, views: [] },            // a switcher's multiviews, until the last of them is here
    whereAskedAt: -Infinity, viewsOf: null, viewsSince: 0,
  };
  L.origin = trackerOrigin(L.address);

  // ---- the hub --------------------------------------------------------------
  L.connect = () => {
    if (L.ws && L.ws.readyState <= 1) return;     // connecting or open
    L.lastTry = now();
    let ws;
    try { ws = openSocket(); } catch (e) { return; }
    L.ws = ws;
    ws.binaryType = 'arraybuffer';
    ws.onopen = () => {
      if (L.ws !== ws) return;
      L.wsOpen = true;
      for (const m of Object.values(mounts)) m.askedAt = -Infinity;
      log('Connected to the hub');
      L.viewsOf = null;
      L.askWhere();
      changed();
    };
    ws.onclose = () => {
      if (L.ws !== ws) return;
      const was = L.wsOpen;
      L.wsOpen = false;
      L.ws = null;
      if (was) log('The hub connection closed; trying again');
      changed();
    };
    ws.onerror = () => {};
    ws.onmessage = ev => { if (L.ws === ws && ev.data instanceof ArrayBuffer) L.frame(new Uint8Array(ev.data)); };
  };

  L.sendBytes = bytes => {
    if (!L.ws || !L.wsOpen || L.ws.readyState !== 1 || L.ws.bufferedAmount > BACKED_UP) return false;
    try { L.ws.send(bytes); return true; } catch (e) { return false; }
  };

  L.frame = buf => {
    for (const p of packets(buf)) {
      if (p.cmd === CMD_LOCATION) L.heardLocation(readLocation(p.payload));
      if (p.cmd === CMD_MULTIVIEW) L.heardMultiview(readMultiview(p.payload));
      const m = mounts[p.mount];
      if (!m) continue;
      if (p.cmd === CMD_STATUS && p.payload.length >= 4) {
        const pt = p.payload[2], sl = p.payload[3];
        if (pt >= 1 && pt <= 4) m.pt = pt;
        if (sl >= 1 && sl <= 4) m.sl = sl;
        m.heardAt = now();
        // Its speeds, in a CONFIG_REPORT: asked once a connection, and again until it has said.
        if (now() - m.askedAt >= (m.presets ? Infinity : ASK_AGAIN_MS) &&
            L.sendBytes(buildPkt(nextSeq(), p.mount, CMD_GET_CONFIG, null))) m.askedAt = now();
      } else if (p.cmd === CMD_CAM_STATUS) {
        Object.assign(m, readCamera(p.payload));
      } else if (p.cmd === CMD_CONFIG_REPORT && p.payload.length >= 33) {
        const v = new DataView(p.payload.buffer, p.payload.byteOffset);
        m.presets = [0, 1, 2, 3].map(i => [v.getUint32(1 + i * 8, false), v.getUint32(5 + i * 8, false)]);
        m.heardAt = now();
      } else if (p.cmd === CMD_MC_RELEASED && p.payload.length >= 2) {
        // The hub let the camera go: someone else moved it. Or it will not move
        // it for one page, which it names: another page's tracker has it, say.
        // Said once here; the tracker is told every time (it ignores a camera
        // it is not following).
        const only = p.payload.length >= 4 ? (p.payload[2] << 8) | p.payload[3] : 0;
        if (only && only !== L.id) continue;
        const why = releaseText(p.payload[0], p.payload[1]);
        if (m.released !== why) log(`PTS ${p.mount} released: ${why}`);
        m.released = why;
        m.movedAt = null;
        m.taken = false;
        L.post({ pts: PROTOCOL, v: VERSION, type: 'release', cam: p.mount, why });
      }
    }
    changed();
  };

  // ---- where the cameras are ------------------------------------------------
  // The location this computer is at; null if there are several and nobody has
  // said, or the hub has not said them all yet.
  L.location = () => {
    const all = Object.values(L.locations);
    if (!all.length || all.reduce((bits, l) => bits | 1 << l.no, 0) !== all[0].there) return null;
    return L.locations[L.at] || (all.length === 1 ? all[0] : null);
  };

  L.choose = no => {
    if (!L.locations[no]) return;
    L.at = no;
    store.set(KEY_PLACE, JSON.stringify({ at: no, cams: L.locations[no].cams }));
    log('This computer is at: ' + L.locations[no].name);
    L.askViews();
    changed();
  };

  const askHub = (...op) => L.sendBytes(buildPkt(nextSeq(), HUB_SENTINEL, CMD_LOCATION, new Uint8Array(op)));
  L.askWhere = () => {
    L.whereAskedAt = now();
    askHub(LOC_ASK);
    L.askViews();
  };
  L.askViews = () => {
    const loc = L.location();
    if (!loc) return;
    if (L.viewsOf !== loc.no) L.viewsSince = now();
    L.viewsOf = loc.no;
    askHub(LOC_MULTIVIEWS, loc.no);
  };

  L.heardLocation = l => {
    if (!l) return;
    L.locations[l.no] = l;
    for (const no in L.locations) if (!(l.there >> no & 1)) delete L.locations[no];
    for (const other of Object.values(L.locations)) other.there = l.there;
    const loc = L.location();
    if (loc && loc.no !== L.viewsOf) L.askViews();
  };

  // Kept only when all of a switcher's multiviews are here.
  L.heardMultiview = v => {
    const loc = v && L.locations[v.no];
    if (!loc || !loc.ip) return;
    if (v.view === 0 || L.arriving.no !== v.no) L.arriving = { no: v.no, views: [] };
    const all = L.arriving.views;
    all[v.view] = { layout: v.layout, shows: v.shows };
    if (v.view !== v.of - 1 || all.filter(Boolean).length !== v.of) return;
    L.arriving = { no: -1, views: [] };
    if (JSON.stringify(L.views[loc.ip]) === JSON.stringify(all)) return;
    delete L.views[loc.ip];
    L.views[loc.ip] = all;
    L.views = Object.fromEntries(Object.entries(L.views).slice(-VIEWS_KEPT));
    store.set(KEY_VIEWS, JSON.stringify(L.views));
    log(`${loc.name}: what the switcher's multiview${v.of === 1 ? ' shows' : 's show'} is here`);
  };

  // For the tracker: the cameras here, and where each is in the picture, one of
  // views for each multiview. said: by the switcher, not the usual arrangement.
  // null: nobody knows yet, and the tracker keeps the windows it has.
  L.place = () => {
    const loc = L.location();
    if (!loc || !loc.saved) return null;
    const said = loc.ip ? L.views[loc.ip] : null;
    if (!said && loc.state === ATEM_CONNECTED && now() - L.viewsSince < VIEWS_LATE_MS) return null;
    return { name: loc.name, cams: loc.cams.filter(c => c), said: !!said,
             views: (said || [USUAL]).map(v => camsIn(v, loc)) };
  };

  L.whereText = () => {
    const loc = L.location();
    if (!loc) return 'At which location is this computer? The tracker takes that one\'s cameras.';
    if (!loc.saved) return 'Nobody has said yet which camera is on which input of the switcher: Config, Mounts, in the PC app or the web app. Until then the windows set on the tracker\'s own page count.';
    const from = L.views[loc.ip] ? 'what the multiviews of ' + (loc.switcher || loc.ip) + ' show'
      : 'the usual multiview, inputs 1 to 8 in two rows along the bottom, ' +
        (loc.ip ? 'until ' + loc.ip + ' has said what its own show' : 'as no switcher\'s address is set');
    return 'The tracker knows its windows from here: each camera\'s input, and ' + from + '. Any window can be given to any camera by hand on its own page, under Layout.';
  };

  // ---- the tracker ----------------------------------------------------------
  L.setAddress = addr => {
    addr = String(addr || '').trim();
    const origin = trackerOrigin(addr);
    if (!origin) return 'That is not an https:// address. The tracker has to be opened over https for the browser to let it use a camera.';
    if (addr !== L.address) {
      L.address = addr;
      L.origin = origin;
      store.set(KEY_ADDR, addr);
    }
    return '';
  };

  L.open = addr => {
    const why = L.setAddress(addr);
    if (why) return why;
    const w = openWindow(L.address);
    if (!w) return 'The browser did not open the tracker\'s window. Allow pop-ups for this page (the symbol at the right of the address bar), then press Open again.';
    L.tracker = w;
    log('Opened the tracker: ' + L.address);
    changed();
    return '';
  };

  L.state = () => {
    const t = now(), out = {};
    for (const [cam, m] of Object.entries(mounts))
      if (m.heardAt !== null) out[cam] = { pt: m.pt, presets: m.presets, heard: Math.round(t - m.heardAt) / 1000,
                                           focal: m.focal, format: m.format };
    return { pts: PROTOCOL, v: VERSION, type: 'state', hub: L.wsOpen, mounts: out, place: L.place() };
  };

  L.post = msg => {
    if (!L.tracker || L.tracker.closed) return;
    try { L.tracker.postMessage(msg, L.origin); } catch (e) { /* gone */ }
  };

  // A message event: only from the tracker, and only from its site.
  L.message = ev => {
    const d = ev.data;
    if (!d || typeof d !== 'object' || d.pts !== PROTOCOL) return false;
    if (!L.origin || ev.origin !== L.origin) {
      if (L.strayFrom !== ev.origin)       // say so once: the address set here is not where it is
        log(`A tracker at ${ev.origin} said hello, but the address set here is ${L.origin || 'none'}: it is ignored`);
      L.strayFrom = ev.origin;
      return false;
    }
    if (L.tracker && ev.source !== L.tracker && !L.tracker.closed) return false;
    if (!ev.source || typeof ev.source.postMessage !== 'function') return false;
    if (!L.tracker || L.tracker.closed) L.tracker = ev.source;    // this page reloaded under it
    if (d.v !== VERSION) {
      if (L.otherVersion !== d.v) log(`The tracker speaks version ${d.v} of the link and this page ${VERSION}: update the one that is older`);
      L.otherVersion = d.v;
      L.post({ pts: PROTOCOL, v: VERSION, type: 'state', hub: false, mounts: {} });
      return false;
    }
    L.otherVersion = 0;
    if (d.type === 'hello') {
      if (L.gone) log('The tracker is answering');
      L.gone = false;
      L.helloAt = now();
      L.trackerSaid = { armed: d.armed === true, cams: (d.cams && typeof d.cams === 'object') ? d.cams : {} };
      if (!L.wsOpen && now() - L.lastTry >= RECONNECT_MS) L.connect();   // its hellos keep this page going
      L.post(L.state());
    } else if (d.type === 'jog') {
      // A late move is out of date: this page stalled and they queued behind
      // it. A stop never is, so it goes however late.
      const age = typeof d.at === 'number' ? wall() - d.at : NaN;
      if (Math.abs(age) <= LATE_MS || (d.pan === 0 && d.tilt === 0)) L.jog(d.cam, d.pan, d.tilt, d.pt);
      else L.late(d.cam, age);
    } else if (d.type === 'take') {
      L.take(d.cam);
    } else if (d.type === 'let-go') {
      L.letGo(d.cam);
    } else if (d.type === 'bye') {
      L.trackerGone('the tracker\'s window closed', true);
    }
    changed();
    return true;
  };

  const clamp = v => Math.max(-1000, Math.min(1000, Math.round(v)));

  const nextSeq = () => (L.seq = (L.seq + 1) & 0xFFFF);
  const isCam = cam => Number.isInteger(cam) && !!mounts[cam];

  // One jog for mount `cam`, now or never. '' when it went, else why not.
  // pt: the preset it was worked out for, if the tracker said (one from before
  // it did says nothing, and the hub uses the mount's own).
  L.jog = (cam, pan, tilt, pt) => {
    if (!isCam(cam)) return 'no such camera';
    if (!Number.isFinite(pan) || !Number.isFinite(tilt)) return 'not a jog';
    const m = mounts[cam];
    pan = clamp(pan); tilt = clamp(tilt);
    if (!(Number.isInteger(pt) && pt >= 1 && pt <= 4)) pt = 0;
    if (!L.sendBytes(buildPkt(nextSeq(), cam, CMD_MC_JOG, mcJogPayload(pan, tilt, pt, id)))) {
      m.dropped++;
      return 'the hub is not connected';
    }
    m.jogs++;
    m.movedAt = (pan || tilt) ? now() : null;
    return '';
  };

  // A move that took too long to get here (age ms; NaN if it said no time).
  L.late = (cam, age) => {
    if (!isCam(cam)) return;
    const m = mounts[cam];
    m.late++;
    if (now() - m.lateSaidAt < 5000) return;     // said once per burst
    m.lateSaidAt = now();
    log(`PTS ${cam}: a move arrived ${Number.isFinite(age) ? (age / 1000).toFixed(2) + ' s late' : 'with no time on it'}: dropped`);
  };

  L.take = cam => {
    if (!isCam(cam)) return 'no such camera';
    if (!L.sendBytes(buildPkt(nextSeq(), cam, CMD_MC_TAKE, mcIdPayload(id)))) return 'the hub is not connected';
    mounts[cam].released = '';
    mounts[cam].taken = true;
    log(`PTS ${cam}: taken by the tracker`);
    return '';
  };

  L.letGo = cam => {
    if (!isCam(cam)) return 'no such camera';
    if (!L.sendBytes(buildPkt(nextSeq(), cam, CMD_MC_LET_GO, mcIdPayload(id)))) return 'the hub is not connected';
    mounts[cam].taken = false;
    log(`PTS ${cam}: let go by the tracker`);
    return '';
  };

  // Every camera this page's tracker has, back to the hub (it has closed, or
  // Stop all).
  L.letGoAll = () => {
    for (const [cam, m] of Object.entries(mounts))
      if (m.taken && L.sendBytes(buildPkt(nextSeq(), +cam, CMD_MC_LET_GO, mcIdPayload(id)))) m.taken = false;
  };

  // Stops for every mount the tracker set moving and that may be moving still.
  L.stopMoving = why => {
    const t = now(), stopped = [];
    for (const [cam, m] of Object.entries(mounts)) {
      if (m.movedAt === null) continue;
      if (t - m.movedAt < STOP_WORTH_MS && L.jog(+cam, 0, 0) === '') stopped.push('PTS ' + cam);
      m.movedAt = null;
    }
    if (stopped.length) log('Stopped ' + stopped.join(', ') + ': ' + why);
    return stopped;
  };

  // closed: the tracker's window has gone, so its cameras go back to the hub
  // too. Only quiet (hidden, say), it keeps them, and carries on when it is back.
  L.trackerGone = (why, closed) => {
    if (L.gone) return;
    L.gone = true;
    log('The tracker has gone: ' + why);
    L.stopMoving(why);
    if (closed) L.letGoAll();
    changed();
  };

  L.stopAll = () => {
    const stopped = L.stopMoving('Stop all');
    L.letGoAll();
    L.post({ pts: PROTOCOL, v: VERSION, type: 'stop-all' });
    if (!stopped.length) log('Stop all: nothing was moving; the tracker\'s Move mounts is off');
    changed();
  };

  // Every half second: a tracker that has gone quiet, and the hub's socket.
  L.tick = () => {
    if (!L.gone) {
      if (!L.tracker || L.tracker.closed) L.trackerGone('the tracker\'s window closed', true);
      else if (now() - L.helloAt > TRACKER_SILENT_MS) L.trackerGone('the tracker stopped answering', false);
    }
    if (!L.wsOpen && now() - L.lastTry >= RECONNECT_MS) L.connect();
    if (L.wsOpen && now() - L.whereAskedAt >= WHERE_MS) L.askWhere();
    changed();
  };

  return L;
}

// ---- the page ------------------------------------------------------------------
function boot() {
  const $ = id => document.getElementById(id);
  const events = [];
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* not kept */ } },
  };
  let queued = false;
  const L = createLink({
    openSocket: () => new WebSocket('ws://' + location.host + '/ws'),
    openWindow: url => window.open(url, WINDOW_NAME, 'popup,width=1440,height=900'),
    store,
    now: () => performance.now(),
    wall: () => Date.now(),
    log: text => {
      const t = new Date().toLocaleTimeString(undefined, { hour12: false });
      console.info('[multicam link] ' + text);
      events.unshift(t + '  ' + text);
      events.length = Math.min(events.length, 12);
    },
    changed: () => { if (!queued) { queued = true; requestAnimationFrame(draw); } },
  });

  function cell(text, cls) {
    const td = document.createElement('td');
    if (cls) td.className = cls;
    td.textContent = text;
    return td;
  }

  function draw() {
    queued = false;
    const hub = $('hub');
    hub.textContent = L.wsOpen ? 'Hub connected' : 'Hub not connected';
    hub.className = 'pill ' + (L.wsOpen ? 'ok' : 'bad');
    const trk = $('trk'), said = L.trackerSaid || {};
    if (L.gone) { trk.textContent = L.tracker && !L.tracker.closed ? 'Tracker not answering' : 'Tracker not open'; trk.className = 'pill' + (L.tracker && !L.tracker.closed ? ' warn' : ''); }
    else if (said.armed) { trk.textContent = 'Tracker moving mounts'; trk.className = 'pill go'; }
    else { trk.textContent = 'Tracker linked · mounts still'; trk.className = 'pill ok'; }
    drawWhere();
    // This location's cameras, and any other one the tracker has something to say of.
    const loc = L.location(), here = loc ? loc.cams.filter(c => c) : [1, 2, 3, 4, 5];
    const cams = L.gone || !said.cams ? {} : said.cams;
    const others = Object.keys(cams).map(Number).filter(c => L.mounts[c] && !here.includes(c));
    const t = performance.now(), body = $('mounts');
    body.textContent = '';
    for (const i of here.concat(others)) {
      const m = L.mounts[i], c = cams[i] || null;
      const tr = document.createElement('tr');
      const cam = document.createElement('td');
      cam.className = 'cam';
      const chip = document.createElement('span');
      chip.textContent = 'PTS ' + i;
      cam.appendChild(chip);
      tr.appendChild(cam);
      tr.appendChild(m.heardAt === null ? cell('not yet', 'dim') : cell(((t - m.heardAt) / 1000).toFixed(1) + ' s ago'));
      const f = m.format;
      tr.appendChild(m.focal > 0 ? cell(`${m.focal} mm${f ? `, ${f[0]}×${f[1]}${f[2] ? ' crop' : ''}` : ''}`) : cell('not known', 'dim'));
      const moving = m.movedAt !== null && t - m.movedAt < STOP_WORTH_MS;
      const busy = c && c.state && c.state !== 'idle';
      tr.appendChild(busy ? cell(c.state + (moving ? ' · moving' : ''), moving ? 'go' : '')
                   : m.released ? cell('released: ' + m.released, 'warn')
                   : c ? cell(c.state || '—') : cell('—', 'dim'));
      body.appendChild(tr);
    }
    const ol = $('events');
    ol.textContent = '';
    for (const e of events) { const li = document.createElement('li'); li.textContent = e; ol.appendChild(li); }
  }

  function drawWhere() {
    const all = Object.values(L.locations), loc = L.location(), sel = $('loc');
    $('where').hidden = !all.length;
    sel.hidden = all.length < 2;
    const key = JSON.stringify([all.map(l => [l.no, l.name]), loc && loc.no]);
    if (sel.key !== key && document.activeElement !== sel) {
      sel.key = key;
      sel.textContent = '';
      if (!loc) sel.add(new Option('Choose…', ''));
      for (const l of all) sel.add(new Option(l.name, l.no));
      sel.value = loc ? String(loc.no) : '';
    }
    $('where-says').textContent = L.whereText();
  }

  $('loc').addEventListener('change', () => { const no = $('loc').value; $('loc').blur(); if (no !== '') L.choose(+no); });
  $('addr').value = L.address;
  const showErr = msg => { $('addr-err').textContent = msg; $('addr-err').hidden = !msg; };
  $('addr').addEventListener('change', () => showErr(L.setAddress($('addr').value)));
  $('open').addEventListener('click', () => showErr(L.open($('addr').value)));
  $('stop-all').addEventListener('click', () => L.stopAll());
  document.addEventListener('keydown', ev => { if (ev.key === 'Escape') L.stopAll(); });
  window.addEventListener('message', ev => L.message(ev));
  L.connect();
  setInterval(L.tick, 500);
  draw();
}

if (typeof document !== 'undefined') boot();
</script>
</body>
</html>
)rawhtml";
