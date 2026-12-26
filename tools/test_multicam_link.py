"""The multicam tracker's link to the hub: the hub's page and the tracker's side.

The tracker (docs/multicam, https) cannot reach the hub (plain http), so the
hub serves a page of its own, /multicam (firmware/shared/multicam_link.h),
which opens the tracker and passes its jogs on.  Both halves' own JavaScript
is RUN IN NODE here: the hub page's script straight out of the header the
firmware is built from, and the tracker's docs/multicam/link.js.  What the hub
does with them is tools/test_multicam_hold.py.

WHAT THIS TEST IS PROTECTING.

  the hub serves it        esp32_hub_eth.ino includes the page and serves it at
                           /multicam, streamed from flash like the web app
  the bytes                the hub's page sends the tracker's own commands:
                           CMD_MC_TAKE, CMD_MC_LET_GO and CMD_MC_JOG (pan and
                           tilt, clamped to the stick's range, and the pan/tilt
                           preset they were worked out for), byte for byte as
                           comms/protocol.py builds them, which the hub turns
                           into the PC tracker's CMD_JOG; each ends with the
                           number the page picked when it opened, so the hub can
                           tell two apart; it asks each mount for its speeds
                           (GET_CONFIG) until it has said, once a connection after
                           that, and reads them from its CONFIG_REPORT
  what the cameras say     each camera's focal length and recording format, a crop
                           of the sensor or not, read as the PC app reads them and
                           told to the tracker, whose speed goes by them; nothing
                           made up for a camera that says nothing
  told when it is let go   the hub's CMD_MC_RELEASED reaches the tracker as a
                           release, with the hub's reason and where the move
                           came from in words; the hub's page says it once; one
                           meant for another page is not for this one's tracker
  where the cameras are    the hub's page asks for the locations and what the
                           switcher's multiviews show, and tells the tracker each
                           camera's field of the picture; nothing until this
                           computer's location is known, and no guess while a
                           connected switcher is about to say; what it said last is
                           kept, two switchers' never mixed; anything damaged, kept
                           or received, is as if it were not there; and the two
                           pages mean the same window, in every layout
  nothing else goes        random messages, from the tracker or anyone: the hub
                           page sends nothing but those, GET_CONFIG and its
                           questions about the locations, never a slider, zoom,
                           goto or stop of anything else, and never a late move
  now or never             a jog that cannot go now (no hub, a backed-up
                           socket) is dropped, never kept; so is a move that took
                           longer than LATE_MS to get here, said once a burst; a
                           stop goes however late
  who may talk             the hub page takes messages only from the tracker's
                           site, as set on it, and from the tracker's window
                           (or, reloaded under an open tracker, the window that
                           says hello from that site); the tracker takes them
                           only from the window that opened it, and once that
                           page has answered, only from its site; each speaks
                           only to the other's site once it is known
  stops                    the tracker closing, going quiet or saying bye, and
                           Stop all: a stop for each mount it set moving in the
                           last STOP_WORTH_MS, and nothing to any other (a
                           pan/tilt jog drops a look-at subject); closing and
                           Stop all also give every camera it took back to the hub,
                           going quiet does not (a hidden tracker carries on when
                           it is back); Stop all switches the tracker's Move
                           mounts off
  liveness                 the tracker says hello every BEAT_MS and the hub page
                           answers each one, so the hub page needs no timer of
                           its own to keep the link alive (a hidden page's
                           timers slow to once a minute); silence ends the link
                           on both sides
  versions                 the two speak the same protocol and version, and each
                           handles every message the other sends; another
                           version is refused and said so

Skips cleanly when node is absent — a missing tool, not a failure.  Run
directly, or via tools/run_tests.sh with the rest.
"""
import json
import pathlib
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
from comms import locations as LOC                 # noqa: E402
from comms.protocol import (BMD_FORMAT_WINDOWED, HUB_SENTINEL, NUM_MOUNTS, Cmd,  # noqa: E402
                            build_packet, decode_cam_status)

HDR = (REPO / "firmware" / "shared" / "multicam_link.h").read_text()
INO = (REPO / "firmware" / "esp32_hub_eth" / "esp32_hub_eth.ino").read_text()
LINK_JS = REPO / "docs" / "multicam" / "link.js"
DRIVE_JS = REPO / "docs" / "multicam" / "drive.js"
LAYOUT_JS = REPO / "docs" / "multicam" / "layout.js"

# ---- 1. the hub serves it -------------------------------------------------------------------
print("1. the hub serves it:")
assert '#include "../shared/multicam_link.h"' in INO, "esp32_hub_eth.ino does not include the page"
m = re.search(r'_http_server\.on\("/multicam", HTTP_GET, \[\]\(AsyncWebServerRequest \*req\) \{\s*'
              r'req->send\(200, "text/html", \(const uint8_t \*\)MULTICAM_LINK_HTML, '
              r'sizeof\(MULTICAM_LINK_HTML\) - 1\);\s*\}\);', INO)
assert m, "/multicam is not served from flash by the (uint8_t*, len) overload (the other copies it whole into RAM)"
m = re.search(r'static const char MULTICAM_LINK_HTML\[\] PROGMEM = R"rawhtml\((.*)\)rawhtml";', HDR, re.S)
assert m, "the page's raw string is not in multicam_link.h"
PAGE = m.group(1)
assert PAGE.lstrip().startswith("<!DOCTYPE html>"), "the page should start with its doctype"
scripts = re.findall(r"<script>(.*?)</script>", PAGE, re.S)
assert len(scripts) == 1 and not re.search(r"<script\s+src", PAGE), "one inline script, nothing loaded from elsewhere"
SCRIPT = scripts[0]
for pat in (r"https?://(?!…)[\w.]", r"\bfetch\s*\(", r"XMLHttpRequest", r"\bimport\s*\("):
    hit = re.search(pat, SCRIPT.replace("'https:'", "").replace("'http:'", ""))
    assert not hit, f"the hub's page fetches or names a site: {hit.group(0)!r}"
assert "cbradburne" not in PAGE and "github" not in PAGE.lower(), "the hub's page must not name anyone's copy of the tracker"
ids = set(re.findall(r'id="([\w-]+)"', PAGE))
used = set(re.findall(r"\$\('([\w-]+)'\)", SCRIPT))
assert used and used <= ids, f"the script looks up elements the page does not have: {sorted(used - ids)}"
print(f"   included, served at /multicam from flash; one inline script, no other site;\n"
      f"   its {len(used)} elements are on the page   OK")

if not shutil.which("node"):
    print("node not installed — skipping the link's behaviour checks.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)


def node(harness: str, *args) -> dict:
    with tempfile.TemporaryDirectory() as d:
        h = pathlib.Path(d) / "h.mjs"
        h.write_text(harness)
        s = pathlib.Path(d) / "page.js"
        s.write_text(SCRIPT)
        r = subprocess.run(["node", str(h), str(s), *args], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


PAGE_NO = 0xA17E                                  # the number the hub's page under test picked
NO = struct.pack(">H", PAGE_NO)


def mc_jog(mount, pan, tilt, pt, seq):
    return build_packet(mount, Cmd.MC_JOG, struct.pack(">hhB", pan, tilt, pt) + NO, seq=seq)


# The hub page's script, loaded with no document (so it does not start itself),
# and fakes for everything it is handed.
PRELUDE = r"""
import fs from 'node:fs';
import vm from 'node:vm';
const ctx = vm.createContext({ console, URL, DataView, Uint8Array, ArrayBuffer, Math, Number, Object, String, JSON, TextDecoder });
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8') +
  '\n;globalThis.P = { createLink, buildPkt, packets, mcJogPayload, mcIdPayload, trackerOrigin, crc16, PROTOCOL, VERSION,' +
  ' STOP_WORTH_MS, TRACKER_SILENT_MS, RECONNECT_MS, LATE_MS, CMD_GET_CONFIG, CMD_MC_TAKE, CMD_MC_LET_GO,' +
  ' CMD_MC_JOG, CMD_MC_RELEASED, KEY_ADDR, KEY_PLACE, KEY_VIEWS, CMD_LOCATION, WHERE_MS, VIEWS_LATE_MS,' +
  ' readLocation, readMultiview, camsIn, ASK_AGAIN_MS, CMD_CAM_STATUS };', ctx);
const P = ctx.P;
let T = 1000;
const now = () => T;
const wall = () => 1.7e12 + T;          // Date.now(): the clock both pages read
const O = 'https://tracker.example';
const NO = 0xA17E;                      // the number this page picked
function rig({ addr = 'https://tracker.example/multicam/', open = true, memory = {} } = {}) {
  const sent = [], asked = [], logs = [], sockets = [], windows = [];     // asked: about the locations
  const kept = new Map([...(addr ? [[P.KEY_ADDR, addr]] : []), ...Object.entries(memory)]);
  const store = { get: k => kept.has(k) ? kept.get(k) : null, set: (k, v) => kept.set(k, v) };
  const openSocket = () => {
    const s = { readyState: 0, bufferedAmount: 0, binaryType: '', closed: false,
                send(b) { (b[6] === P.CMD_LOCATION ? asked : sent).push(Array.from(b)); }, close() { this.readyState = 3; } };
    sockets.push(s);
    return s;
  };
  const openWindow = url => {
    const w = { url, closed: false, got: [], postMessage(msg, origin) { this.got.push([JSON.parse(JSON.stringify(msg)), origin]); } };
    windows.push(w);
    return w;
  };
  const L = P.createLink({ openSocket, openWindow, store, now, wall, log: t => logs.push(t), id: NO });
  L.connect();
  if (open) { sockets[0].readyState = 1; sockets[0].onopen(); }
  return { L, sent, asked, logs, sockets, windows, kept };
}
const frame = (...pkts) => { const n = pkts.reduce((a, p) => a + p.length, 0), b = new Uint8Array(n); let o = 0; for (const p of pkts) { b.set(p, o); o += p.length; } return b.buffer; };
const status = (id, pt, sl) => P.buildPkt(9, id, 0x80, Uint8Array.from([0, 0, pt, sl, 0, 0, 0, 0, 0xFF, 0xFF]));
const released = (id, ...pl) => P.buildPkt(9, id, P.CMD_MC_RELEASED, Uint8Array.from(pl));
const msg = (src, data, origin = O) => ({ source: src, origin, data: { pts: P.PROTOCOL, v: P.VERSION, ...data } });
const cmdOf = b => [b[3], b[6]];
"""

# ---- 2. the bytes -----------------------------------------------------------------------------
print("\n2. the bytes the hub's page sends, and the releases it passes on:")
CASES = [(1, 0, 0, 0), (2, 1000, -1000, 1), (5, -1, 1, 2), (3, 345, -999, 3), (20, -700, 12, 4)]


def report(cat, par, data):
    """A camera's report as the mount passes it on: Blackmagic's own message."""
    return [255, len(data) + 4, 0, 0, cat, par, 2, 2, *data]


def int16s(*v):
    return struct.pack(f"<{len(v)}h", *v)


said = random.Random(9)
LENS = [report(0, 7, int16s(25)), report(1, 9, int16s(50, 0, 3840, 2160, 16)), report(1, 9, int16s(30, 0, 1920, 1080, 0)),
        report(1, 9, int16s(30, 0, 1920, 1080)), report(1, 9, int16s(30, 0, 1920)), report(0, 7, b"\x19"), report(0, 7, int16s(0)),
        [], [255, 4, 0, 0, 0], *(report(said.randrange(3), said.randrange(12), said.randbytes(said.randrange(13))) for _ in range(300))]
out = node(PRELUDE + r"""
const cases = JSON.parse(process.argv[3]);
const o = {};
o.jogs = cases.map(([id, pan, tilt, pt]) => Array.from(P.buildPkt(7, id, P.CMD_MC_JOG, P.mcJogPayload(pan, tilt, pt, NO))));
o.take = Array.from(P.buildPkt(7, 4, P.CMD_MC_TAKE, P.mcIdPayload(NO)));
o.letGo = Array.from(P.buildPkt(7, 5, P.CMD_MC_LET_GO, P.mcIdPayload(NO)));
o.getConfig = Array.from(P.buildPkt(7, 3, P.CMD_GET_CONFIG, null));
// STATUS -> preset; a second STATUS asks nothing more; CONFIG_REPORT -> presets
let r = rig();
r.L.frame(new Uint8Array(frame(status(2, 3, 2))));
r.L.frame(new Uint8Array(frame(status(2, 3, 2), new Uint8Array([1, 2, 3]), status(4, 1, 4))));
o.afterStatus = { pt2: r.L.mounts[2].pt, sl2: r.L.mounts[2].sl, pt4: r.L.mounts[4].pt, sent: r.sent.map(b => [b[3], b[6]]) };
const cfg = new Uint8Array(77); const dv = new DataView(cfg.buffer);
[[3, 4], [8, 9], [20, 30], [45, 50]].forEach(([s, a], i) => { dv.setUint32(1 + i * 8, s); dv.setUint32(5 + i * 8, a); });
dv.setUint32(33, 999);
r.L.frame(P.buildPkt(9, 2, 0x86, cfg));
o.presets = r.L.mounts[2].presets;
// not said yet: asked again after a while, until it has
r = rig();
const asks = ms => { const n = r.sent.length; for (const t = T + ms; T < t; T += 100) r.L.frame(new Uint8Array(frame(status(2, 3, 2)))); return r.sent.length - n; };
o.askAgain = [asks(P.ASK_AGAIN_MS), asks(P.ASK_AGAIN_MS), asks(P.ASK_AGAIN_MS)];
r.L.frame(P.buildPkt(9, 2, 0x86, cfg)); o.askAgain.push(asks(5 * P.ASK_AGAIN_MS));
// what the cameras say of their lens and their picture
const cams = rig(), LENS = JSON.parse(process.argv[4]);
cams.L.frame(new Uint8Array(frame(status(1, 1, 1), status(20, 1, 1))));
o.lens = [cams.L.state().mounts[1]];
for (const pl of LENS) {
  cams.L.mounts[20].focal = cams.L.mounts[20].format = null;
  cams.L.frame(P.buildPkt(9, 20, P.CMD_CAM_STATUS, Uint8Array.from(pl)));
  o.lens.push([cams.L.state().mounts[20].focal, cams.L.state().mounts[20].format]);
}
cams.L.frame(new Uint8Array(frame(P.buildPkt(9, 1, P.CMD_CAM_STATUS, Uint8Array.from(LENS[0])), P.buildPkt(9, 1, P.CMD_CAM_STATUS, Uint8Array.from(LENS[1])))));
cams.L.frame(P.buildPkt(9, 1, P.CMD_CAM_STATUS, Uint8Array.from([255, 8, 0, 0, 1, 1, 2, 2, 1, 0, 0, 0])));      // of something else
o.lens.push(cams.L.state().mounts[1]);
r = rig(); r.L.frame(new Uint8Array(frame(status(2, 3, 2)))); r.L.frame(P.buildPkt(9, 2, 0x86, cfg));
// a damaged packet is not read
const bad = status(5, 4, 4); bad[9] ^= 0xFF;
r.L.frame(bad);
o.damaged = r.L.mounts[5].pt;
// through the page: a jog, clamped; a take and a let-go
r.sent.length = 0;
r.L.jog(2, 4000.4, -2.6, 3); r.L.take(3); r.L.letGo(3);
o.viaPage = r.sent.slice();
// its preset: 1-4 as said, anything else none
r.sent.length = 0;
for (const pt of [1, 4, 0, 5, -1, 2.5, '2', null, undefined, NaN]) r.L.jog(2, 1, 1, pt);
o.pts = r.sent.map(b => b[11]);
// the number a page picks for itself: 1-65535, never 0 (a page from before there was one)
const real = Math.random, picks = [];
for (const v of [0, 0.5, 1 - 2 ** -53]) {
  Math.random = () => v;
  picks.push(P.createLink({ openSocket: () => ({}), openWindow: () => null, store: { get: () => null, set() {} }, now }).id);
}
Math.random = real;
o.picks = picks;
// after a reconnect, it asks again
r.sockets[0].onclose(); r.sockets[0].readyState = 3;
T += 1000; r.L.connect(); r.sockets[1].readyState = 1; r.sockets[1].onopen();
r.sent.length = 0;
r.L.frame(new Uint8Array(frame(status(2, 3, 2))));
o.reask = [r.sent.map(b => [b[3], b[6]]), r.L.mounts[2].presets];
// the hub let cameras go: each said to the tracker, in words; logged once
r = rig(); r.L.open('https://tracker.example/multicam/');
const w = r.windows[0];
r.L.message(msg(w, { type: 'hello' })); w.got.length = 0;
r.L.frame(released(2, 2, 1)); r.L.frame(released(2, 2, 1));
r.L.frame(new Uint8Array(frame(released(4, 6, 3), released(5, 99, 0), released(1, 1, 2), released(20, 3, 4), released(21, 1, 1))));
r.L.frame(released(3, 1));                         // too short
o.release = { got: w.got.map(([m, origin]) => [m.type, m.cam, m.why, origin]),
              logs: r.logs.filter(l => l.includes('released')),
              kept: [1, 2, 3, 4, 5, 20].map(i => r.L.mounts[i].released) };
r.L.take(2); o.retaken = r.L.mounts[2].released;
// two pages open: a refusal names the one it is for, a camera moved by someone
// else names none and is for all
w.got.length = 0; r.logs.length = 0;
r.L.frame(released(1, 10, 0, 0x12, 0x34));
o.anothers = [w.got.length, r.logs.length, r.L.mounts[1].released];
r.L.frame(released(2, 10, 0, NO >> 8, NO & 0xFF)); r.L.frame(released(3, 2, 1, 0, 0));
o.mine = w.got.map(([m]) => [m.cam, m.why]);
console.log(JSON.stringify(o));
""", json.dumps(CASES), json.dumps(LENS))
for (mid, pan, tilt, pt), got in zip(CASES, out["jogs"]):
    want = mc_jog(mid, pan, tilt, pt, 7)
    assert bytes(got) == want, f"the page's CMD_MC_JOG for {mid} {pan} {tilt}: {bytes(got).hex()} vs {want.hex()}"
assert bytes(out["take"]) == build_packet(4, Cmd.MC_TAKE, NO, seq=7), bytes(out["take"]).hex()
assert bytes(out["letGo"]) == build_packet(5, Cmd.MC_LET_GO, NO, seq=7), bytes(out["letGo"]).hex()
assert bytes(out["getConfig"]) == build_packet(3, Cmd.GET_CONFIG, b"", seq=7)
a = out["afterStatus"]
assert (a["pt2"], a["sl2"], a["pt4"]) == (3, 2, 1), a
assert a["sent"] == [[2, 0x12], [4, 0x12]], f"one GET_CONFIG per mount, on its first STATUS: {a['sent']}"
assert out["presets"] == [[3, 4], [8, 9], [20, 30], [45, 50]], out["presets"]
assert out["damaged"] == 0, "a packet with a bad CRC changed a mount"
jog, take, let_go = (bytes(b) for b in out["viaPage"])
seq = lambda b: (b[4] << 8) | b[5]
assert jog == mc_jog(2, 1000, -3, 3, seq(jog)), f"a jog through the page, clamped to the stick's range, its preset with it: {jog.hex()}"
assert take == build_packet(3, Cmd.MC_TAKE, NO, seq=seq(take)) and seq(take) == seq(jog) + 1, take.hex()
assert let_go == build_packet(3, Cmd.MC_LET_GO, NO, seq=seq(let_go)), let_go.hex()
assert out["pts"] == [1, 4] + [0] * 8, f"a jog's preset: 1-4, or 0 for the mount's own: {out['pts']}"
assert out["picks"] == [1, 32768, 65535], f"a page's own number is 1-65535: {out['picks']}"
assert out["anothers"] == [0, 0, "jogged from the PC app"], \
    f"a refusal meant for another page's tracker made this one let go of its own camera: {out['anothers']}"
assert out["mine"] == [[2, "another tracker has it"], [3, "sent to a position from the web app"]], out["mine"]
assert out["reask"] == [[[2, 0x12]], out["presets"]], \
    f"a new connection asks for the presets again, and goes by the old ones until then: {out['reask']}"
assert out["askAgain"] == [1, 1, 1, 0], f"asked every 2 s until it has said: {out['askAgain']}"
first, *said_, both = out["lens"]
assert (first["focal"], first["format"]) == (None, None), f"a camera that has said nothing: {first}"
heard = {"lens": 0, "format": 0}
for pl, got in zip(LENS, said_):
    d = decode_cam_status(bytes(pl))
    want = [d.get("zoom_mm"), [*d["rec_format"][:2], d.get("windowed", False)] if "rec_format" in d else None]
    assert got == want, f"{bytes(pl).hex()}: the hub's page read {got}, the PC app {want}"
    heard["lens"] += want[0] is not None
    heard["format"] += want[1] is not None
assert min(heard.values()) >= 3, heard
assert (both["focal"], both["format"]) == (25, [3840, 2160, True]), f"both, and nothing else, kept: {both}"
rel = out["release"]
T = "https://tracker.example"
assert rel["got"] == [["release", 2, "sent to a position from the web app", T]] * 2 + [
    ["release", 4, "E-STOP from a hub display", T], ["release", 5, "moved", T],
    ["release", 1, "jogged from the PC app", T], ["release", 20, "given a look-at subject from OSC", T]], f"each release told to the tracker, in the hub's words: {rel['got']}"
assert rel["logs"] == ["PTS 2 released: sent to a position from the web app", "PTS 4 released: E-STOP from a hub display",
                       "PTS 5 released: moved", "PTS 1 released: jogged from the PC app",
                       "PTS 20 released: given a look-at subject from OSC"], f"logged once: {rel['logs']}"
assert rel["kept"] == ["jogged from the PC app", "sent to a position from the web app", "",
                       "E-STOP from a hub display", "moved", "given a look-at subject from OSC"], rel["kept"]
assert out["retaken"] == "", "taken again, a camera is no longer shown released"
print("   CMD_MC_JOG (pan and tilt, clamped to the stick's range, and their preset),\n"
      "   CMD_MC_TAKE and CMD_MC_LET_GO, each with the page's own number, byte for byte\n"
      "   as the PC app builds them; the mount's speeds asked for until it has said, and\n"
      "   once a connection; the camera's lens and format read as the PC app reads them; a\n"
      "   damaged packet changes nothing; each CMD_MC_RELEASED told to the tracker in the\n"
      "   hub's words, logged once, and not when it is another page's   OK")

# ---- 3. who may talk, and stops ----------------------------------------------------------------
print("\n3. the hub's page: who may talk, its stops, late moves:")
out = node(PRELUDE + r"""
const o = {};
let r = rig();
r.L.frame(new Uint8Array(frame(status(1, 2, 2), status(2, 2, 2), status(3, 2, 2))));
o.bad = [r.L.open('http://tracker.example/multicam/'), r.L.open('not an address'), r.windows.length];
o.okOpen = r.L.open('https://tracker.example/multicam/');
const w = r.windows[r.windows.length - 1];
const other = { closed: false, got: [], postMessage(m, origin) { this.got.push([m, origin]); } };
const hello = (src, origin = O, extra = {}) => r.L.message(msg(src, { type: 'hello', ...extra }, origin));
const jog = (src, cam, pan, tilt, origin = O) => r.L.message(msg(src, { type: 'jog', cam, pan, tilt, at: wall() }, origin));
r.sent.length = 0;
o.strangers = [hello(w, 'https://evil.example'), hello(other), jog(w, 1, 500, 0, 'http://192.168.4.1'), jog(other, 1, 500, 0),
               r.L.message({ source: w, origin: O, data: { pts: 'something-else', v: 1, type: 'jog', cam: 1, pan: 9, tilt: 9, at: wall() } }),
               r.L.message(msg(other, { type: 'take', cam: 1 })), r.L.message(msg(w, { type: 'let-go', cam: 1 }, 'http://192.168.4.1'))];
o.strangerSent = r.sent.length;
o.strayLogged = r.logs.filter(l => l.includes('evil.example')).length;
o.hello = hello(w, O, { armed: true, cams: { 1: { state: 'following', doing: 'moving' } } });
o.state = w.got[w.got.length - 1];
o.notGone = r.L.gone;
// the tracker takes a camera and lets it go
r.sent.length = 0;
r.L.message(msg(w, { type: 'take', cam: 2 })); r.L.message(msg(w, { type: 'let-go', cam: 2 }));
r.L.message(msg(w, { type: 'take', cam: 21 })); r.L.message(msg(w, { type: 'let-go', cam: 0 }));
o.takeLetGo = [r.sent.map(cmdOf), r.logs.slice(-2)];
// taken: 1, 3, 4 and 20; the hub takes 4 back.  jogs: 1 moves, 2 moves, 3 holds;
// then 2 is left 1 s
for (const cam of [1, 3, 4, 20]) r.L.message(msg(w, { type: 'take', cam }));
r.L.frame(released(4, 1, 2));
jog(w, 1, 300, -20); jog(w, 2, -100, 0); jog(w, 3, 0, 0);
T += 1000;
jog(w, 1, 250, 0);
r.sent.length = 0;
// the tracker says bye: a stop for 1 (moved 0 s ago), none for 2 (1 s ago) or 3
// (holding); then every camera it has back to the hub
r.L.message(msg(w, { type: 'bye' }));
o.bye = r.sent.map(b => b[6] === P.CMD_MC_JOG ? [b[3], b[6], b[7] << 8 | b[8], b[9] << 8 | b[10]] : cmdOf(b));
o.byeNo = r.sent.map(b => b[6] === P.CMD_MC_JOG ? [b[11], b[12] << 8 | b[13]] : [b[7] << 8 | b[8]]);
o.byeLog = r.logs.filter(l => l.startsWith('Stopped')).slice(-1)[0];
// it comes back (reloaded); then its window closes, seen by the tick
hello(w); r.L.message(msg(w, { type: 'take', cam: 1 })); jog(w, 1, 200, 0); r.sent.length = 0;
w.closed = true; T += 100; r.L.tick();
o.closed = r.sent.map(cmdOf);
// a new window; then silence: no stop worth sending, and its cameras kept
w.closed = false; hello(w); r.L.message(msg(w, { type: 'take', cam: 2 })); jog(w, 2, 200, 0); r.sent.length = 0;
T += 900; r.L.tick(); o.quiet900 = r.sent.length;
T += 200; r.L.tick(); o.quiet1100 = [r.L.gone, r.sent.map(cmdOf)];
// Stop all
hello(w); jog(w, 4, 0, 0); r.L.frame(new Uint8Array(frame(status(4, 3, 3)))); jog(w, 4, -50, 50); r.sent.length = 0; w.got.length = 0;
r.L.stopAll();
o.stopAll = [r.sent.map(cmdOf), r.sent[0][7] << 8 | r.sent[0][8], w.got.map(([m, origin]) => [m.type, origin])];
// now or never: the hub not connected, a backed-up socket
r.sent.length = 0;
r.sockets[0].bufferedAmount = 5000; jog(w, 1, 100, 0);
r.sockets[0].bufferedAmount = 0; r.sockets[0].onclose(); r.sockets[0].readyState = 3; jog(w, 1, 100, 0);
o.dropped = [r.sent.length, r.L.mounts[1].dropped];
T += 2000; hello(w);                        // its hellos reconnect the page: no timer needed
o.reconnected = r.sockets.length;
if (r.sockets[1]) { r.sockets[1].readyState = 1; r.sockets[1].onopen(); }
o.nothingKept = r.sent.length;
jog(w, 5, 100, 0);                          // no STATUS from 5 yet: the hub knows its presets
o.noPresetNeeded = [r.sent.map(cmdOf), r.L.mounts[5].dropped];
// late: a move older than LATE_MS when it gets here is dropped, said once a
// burst per camera; a stop goes however late
let z = rig(); z.L.open('https://tracker.example/multicam/');
const wz = z.windows[0];
const zj = (cam, at, pan = 100, tilt = 0) => z.L.message(msg(wz, { type: 'jog', cam, pan, tilt, ...(at === undefined ? {} : { at }) }));
const lateLogs = () => z.logs.filter(l => l.includes('dropped'));
z.sent.length = 0;
zj(2, wall() - P.LATE_MS); zj(2, wall() + P.LATE_MS);
o.lateEdge = z.sent.length;
z.sent.length = 0;
zj(2, wall() - P.LATE_MS - 1); zj(2, wall() - 5000); zj(2, wall() + P.LATE_MS + 1); zj(2); zj(2, String(wall())); zj(2, null); zj(2, NaN);
o.late = [z.sent.length, z.L.mounts[2].late, lateLogs()];
zj(2, wall() - 5000, 0, 0); zj(2, undefined, 0, 0);
o.lateStop = z.sent.map(b => [b[3], b[6], b[7] << 8 | b[8], b[9] << 8 | b[10]]);
T += 4999; zj(2, wall() - 400); o.lateQuiet = lateLogs().length;
T += 1; zj(2, wall() - 400); o.lateAgain = lateLogs().slice(-1)[0];
zj(4); o.lateOther = lateLogs().slice(-1)[0];
// reloaded under an open tracker: the first hello from its site is the tracker
let q = rig();
q.L.frame(new Uint8Array(frame(status(2, 2, 2))));
q.sent.length = 0;
const old = { closed: false, got: [], postMessage(m, origin) { this.got.push([m, origin]); } };
q.L.message(msg(old, { type: 'hello' }));
q.L.message(msg(old, { type: 'jog', cam: 2, pan: 10, tilt: 0, at: wall() }));
o.adopted = [q.sent.map(b => b[3]), old.got.length > 0 && old.got[0][1]];
// another version: refused, and told the hub is not there
const w2 = { closed: false, got: [], postMessage(m, origin) { this.got.push([m, origin]); } };
q = rig(); q.L.frame(new Uint8Array(frame(status(2, 2, 2)))); q.sent.length = 0;
q.L.message({ source: w2, origin: O, data: { pts: P.PROTOCOL, v: P.VERSION + 1, type: 'jog', cam: 2, pan: 10, tilt: 0, at: wall() } });
o.version = [q.sent.length, w2.got.map(([m]) => [m.type, m.hub]), q.logs.some(l => l.includes('version'))];
// no address set: nobody is listened to
q = rig({ addr: '' }); q.L.frame(new Uint8Array(frame(status(2, 2, 2)))); q.sent.length = 0;
q.L.message(msg(w2, { type: 'jog', cam: 2, pan: 10, tilt: 0, at: wall() }));
q.L.message(msg(w2, { type: 'take', cam: 2 }));
o.noAddr = q.sent.length;
o.origins = ['https://a.example/x/?y#z', 'http://localhost:8770/multicam/', 'http://127.0.0.1:1/', 'http://192.168.4.1/', 'ftp://a/', 'x'].map(P.trackerOrigin);
console.log(JSON.stringify(o));
""")
JOG, TAKE, LET_GO = int(Cmd.MC_JOG), int(Cmd.MC_TAKE), int(Cmd.MC_LET_GO)
back = lambda *cams: [[m, LET_GO] for m in cams]
assert out["bad"][2] == 0 and out["bad"][0] and out["bad"][1], f"a non-https address opens nothing: {out['bad']}"
assert out["okOpen"] == "", out["okOpen"]
assert out["strangers"] == [False] * 7 and out["strangerSent"] == 0, out["strangers"]
assert out["strayLogged"] == 1, "a tracker at another site is said once, so a wrong address can be seen"
assert out["hello"] is True and out["notGone"] is False
st, origin = out["state"]
assert origin == "https://tracker.example", f"the state goes to the tracker's site only: {origin}"
assert st["type"] == "state" and st["hub"] is True and st["mounts"]["1"]["pt"] == 2, st
assert out["takeLetGo"] == [[[2, TAKE], [2, LET_GO]], ["PTS 2: taken by the tracker", "PTS 2: let go by the tracker"]], \
    f"the tracker's take and let-go, passed on and said: {out['takeLetGo']}"
assert out["bye"] == [[1, JOG, 0, 0]] + back(1, 3, 20), \
    f"bye: a stop for the mount moving now, then every camera it has back, and no other: {out['bye']}"
assert out["byeNo"] == [[0, PAGE_NO]] + [[PAGE_NO]] * 3, \
    f"closing, it lets go of its own cameras, by its number, and not another page's: {out['byeNo']}"
assert out["byeLog"] == "Stopped PTS 1: the tracker's window closed", out["byeLog"]
assert out["closed"] == [[1, JOG]] + back(1), out["closed"]
assert out["quiet900"] == 0 and out["quiet1100"] == [True, []], \
    f"gone quiet: no stop worth sending after 1.1 s, and its cameras kept: {out['quiet900']}, {out['quiet1100']}"
assert out["stopAll"] == [[[4, JOG]] + back(2), 0, [["stop-all", "https://tracker.example"]]], \
    f"Stop all: a stop for the mount moving, every camera given back, the tracker switched off: {out['stopAll']}"
assert out["dropped"] == [0, 2], f"a jog that cannot go now is dropped: {out['dropped']}"
assert out["reconnected"] == 2 and out["nothingKept"] == 0, "nothing kept for later"
assert out["noPresetNeeded"] == [[[5, JOG]], 0], out["noPresetNeeded"]
assert out["lateEdge"] == 2, "a move LATE_MS old, or LATE_MS ahead, still goes"
sent, n, said = out["late"]
assert sent == 0 and n == 7, f"late moves, and moves with no time or a time that is not a number, go nowhere: {out['late']}"
assert said == ["PTS 2: a move arrived 0.25 s late: dropped"], f"said once a burst: {said}"
assert out["lateStop"] == [[2, JOG, 0, 0], [2, JOG, 0, 0]], f"a stop goes however late, timed or not: {out['lateStop']}"
assert out["lateQuiet"] == 1 and out["lateAgain"] == "PTS 2: a move arrived 0.40 s late: dropped", (out["lateQuiet"], out["lateAgain"])
assert out["lateOther"] == "PTS 4: a move arrived with no time on it: dropped", out["lateOther"]
assert out["adopted"] == [[2], "https://tracker.example"], out["adopted"]
assert out["version"] == [0, [["state", False]], True], out["version"]
assert out["noAddr"] == 0
assert out["origins"] == ["https://a.example", "http://localhost:8770", "http://127.0.0.1:1", "", "", ""], out["origins"]
print("   only the tracker's site and window are heard, a stranger said once; stops on\n"
      "   bye, a closed window and Stop all, for mounts moving in the last 0.75 s only,\n"
      "   and the cameras given back; gone quiet, they are kept; Stop all switches the\n"
      "   tracker off; nothing kept for later; a move more than LATE_MS old dropped and\n"
      "   said once a burst, a stop sent however late; the tracker's hellos reconnect\n"
      "   the hub; reloaded under a tracker, it adopts it; another version refused;\n"
      "   https, or this computer, only   OK")

# ---- 4. where the cameras are -----------------------------------------------------------------------
print("\n4. where the cameras are:")
HALL_IP, FOYER_IP = "192.168.10.240", "192.168.10.241"
HALL_CAMS, HALL_INPUTS = (1, 2, 3, 4, 5), (3, 1, 4, 5, 12)
FOYER_CAMS, FOYER_INPUTS = (6, 17, 0, 8, 0), (1, 2, 0, 7, 0)


def place(which, there, cams, inputs, name="", ip="", state=LOC.CONNECTED, saved=1, sw=""):
    """CMD_LOCATION, as the hub sends it (shared/locations.h)."""
    p = (bytes([which, there, saved, state, 0, len(sw)]) + sw.encode() + bytes(map(int, (ip or "0.0.0.0").split(".")))
         + bytes(cams) + struct.pack(">5H", *inputs) + name.encode())
    if which < 4:
        assert LOC.decode(p) == LOC.Location(which, ip, tuple(cams), tuple(inputs), name, there, bool(saved), state, 0, sw)
    return list(build_packet(HUB_SENTINEL, Cmd.LOCATION, p))


def view(which, v, of, layout, shows):
    """CMD_MULTIVIEW: how the picture is divided, and the input in each field, four to a row."""
    return list(build_packet(HUB_SENTINEL, Cmd.MULTIVIEW, bytes([which, v, of, layout]) + struct.pack(">16H", *shows)))


A1, A2 = (0x0C, [10011, 0, 10010, 0] + [0] * 4 + list(range(1, 9))), (0x0F, list(range(1, 17)))
B1, B2 = (0x0F, list(range(16, 0, -1))), (0x00, [1, 0, 2, 0, 0, 0, 0, 0, 7, 0, 8, 0, 0, 0, 0, 0])
SAYS = {
    "hall": place(0, 3, HALL_CAMS, HALL_INPUTS, "Concert hall", HALL_IP, sw="ATEM 2 M/E Constellation HD"),
    "foyer": place(1, 3, FOYER_CAMS, FOYER_INPUTS, "", FOYER_IP, LOC.CALLING),
    "hall alone": place(0, 1, HALL_CAMS, HALL_INPUTS, "Concert hall", HALL_IP),
    "foyer alone": place(1, 2, FOYER_CAMS, FOYER_INPUTS, "Foyer é", FOYER_IP, LOC.CALLING),
    "hall, no switcher": place(0, 1, HALL_CAMS, HALL_INPUTS, "Concert hall", state=LOC.SWITCHER_NONE),
    "nobody has said": place(0, 1, HALL_CAMS, (1, 2, 3, 4, 5), state=LOC.SWITCHER_NONE, saved=0),
    "empty": place(0, 1, (0,) * 5, (0,) * 5, "Empty", state=LOC.SWITCHER_NONE),
    "short": list(build_packet(HUB_SENTINEL, Cmd.LOCATION, bytes(24))), "a fifth": place(4, 1, HALL_CAMS, HALL_INPUTS),
    "a1": view(0, 0, 2, *A1), "a2": view(0, 1, 2, *A2), "a1 moved": view(0, 0, 2, 0x0C, A1[1][:8] + [3, 1, 2, 4, 5, 6, 7, 8]),
    "b1": view(1, 0, 2, *B1), "b2": view(1, 1, 2, *B2), "a third's": view(2, 0, 1, *B1),
    "short view": list(build_packet(HUB_SENTINEL, Cmd.MULTIVIEW, bytes([0, 0, 1, 12] + [0] * 31))),
}
keep = lambda ips: json.dumps({ip: [{"layout": n, "shows": shows} for n, shows in views] for ip, views in ips.items()})
one = lambda view: '{"%s":%s}' % (HALL_IP, view)              # what might be kept of the hall's switcher
MEMORY = {
    "hall": keep({HALL_IP: [A1, A2]}), "many": keep({HALL_IP: [B1]} | {f"10.0.0.{i}": [B1] for i in range(1, 12)}),
    "places": ["null", "5", '"x"', "[]", "{ no", '{"at":"constructor"}', '{"at":7}', '{"at":0.5}', '{"at":null}'],
    "views": ["null", "5", '"x"', "[1]", "{ no", one("5"), one("[]"), one("[null]"), one('[{"layout":12}]'), one('[{"layout":12,"shows":[1,2]}]'),
              one('[{"layout":"x","shows":%s}]' % A1[1]), one('[{"layout":12,"shows":%s}]' % json.dumps(["1"] * 16))],
}
out = node(PRELUDE + r"""
const SAYS = JSON.parse(process.argv[3]), MEMORY = JSON.parse(process.argv[4]), o = {};
const say = (r, ...names) => names.forEach(n => r.L.frame(Uint8Array.from(SAYS[n])));
const asked = r => r.asked.splice(0).map(b => [b[3], ...b.slice(7, -2)]);
const cams = r => { const p = r.L.place(); return p && p.views.map(v => v.cams); };
const keptOf = (r, k) => JSON.parse(r.kept.get(k) ?? 'null');
// one location: asked when connected, then for its multiviews
let r = rig();
o.first = [asked(r), r.L.place()];
say(r, 'hall alone'); o.known = [asked(r), r.L.place()];
T += P.VIEWS_LATE_MS - 1; o.waits = r.L.place(); T += 1; o.usual = r.L.place();
say(r, 'a1'); o.half = r.L.place().said;
say(r, 'a2'); o.said = r.L.place();
o.kept = [keptOf(r, P.KEY_VIEWS), keptOf(r, P.KEY_PLACE), r.logs.slice(-1)[0]];
let n = r.logs.length; say(r, 'a1', 'a2'); o.sameAgain = r.logs.length - n;
say(r, 'a1 moved', 'a2'); o.moved = cams(r)[0];
// both again every 5 s
r.L.askWhere(); asked(r); T += P.WHERE_MS - 1; r.L.tick(); o.tooSoon = asked(r); T += 1; r.L.tick(); r.L.tick(); o.again = asked(r);
// the hub restarts: asked anew, and what the switcher said last stands
r.sockets[0].onclose(); r.sockets[0].readyState = 3; T += 1000; r.L.connect(); r.sockets[1].readyState = 1; r.sockets[1].onopen();
o.restart = [asked(r), cams(r)[0]];
// two locations: nothing until one is chosen; then its own, remembered
r = rig(); say(r, 'hall'); o.halfHeard = [r.L.place(), r.L.location()];
say(r, 'foyer'); o.two = [r.L.place(), r.L.whereText()]; asked(r);
r.L.choose(2); o.noSuch = [keptOf(r, P.KEY_PLACE), asked(r)];
r.L.choose(1); o.chosen = [keptOf(r, P.KEY_PLACE), asked(r), r.L.place(), r.logs.slice(-1)[0]];
// a multiview lost on the way: two switchers' never make one
say(r, 'b1', 'a2'); say(r, 'b2'); o.mixed = [keptOf(r, P.KEY_VIEWS), r.L.place().said];
say(r, 'a1', 'a2', 'b1', 'b2'); o.both = [keptOf(r, P.KEY_VIEWS), cams(r)];
say(r, "a third's", 'short view', 'short', 'a fifth'); o.strangers = [Object.keys(r.L.locations), cams(r)];
say(r, 'hall alone'); o.removed = [r.L.location().name, Object.keys(r.L.locations)];
say(r, 'foyer', 'foyer alone'); o.back = r.L.location().name;
// what the browser kept: whole, damaged in every way, more than it keeps
r = rig({ memory: { [P.KEY_PLACE]: '{"at":0,"cams":[1,2,3,4,5]}', [P.KEY_VIEWS]: MEMORY.hall } });
say(r, 'hall', 'foyer'); o.remembered = r.L.place();
o.damaged = MEMORY.places.flatMap(at => MEMORY.views.map(v => {
  const q = rig({ memory: { [P.KEY_PLACE]: at, [P.KEY_VIEWS]: v } });
  say(q, 'hall', 'foyer');
  const before = q.L.location() === null; q.L.choose(0); T += P.VIEWS_LATE_MS;
  const usual = q.L.place().said; say(q, 'a1', 'a2');
  return JSON.stringify([before, usual, q.L.place().said, Object.keys(keptOf(q, P.KEY_VIEWS))]);
}));
r = rig({ memory: { [P.KEY_VIEWS]: MEMORY.many } }); say(r, 'hall alone', 'a1', 'a2'); o.many = Object.keys(keptOf(r, P.KEY_VIEWS));
// what this page says of it, and what the tracker is told: only mounts the hub has heard
o.texts = {};
for (const what of ['nobody has said', 'hall, no switcher', 'empty', 'hall alone', 'foyer alone']) { r = rig(); say(r, what); o.texts[what] = [r.L.place(), r.L.whereText()]; }
say(r, 'hall alone', 'a1', 'a2'); r = rig({ memory: { [P.KEY_VIEWS]: MEMORY.hall } }); say(r, 'hall'); say(r, 'hall alone'); o.texts.said = [null, r.L.whereText()];
r = rig(); r.L.open('https://tracker.example/multicam/'); say(r, 'hall, no switcher');
r.L.frame(new Uint8Array(frame(status(20, 2, 2), status(3, 1, 1), status(21, 1, 1))));
r.L.message(msg(r.windows[0], { type: 'hello' }));
o.state = r.windows[0].got.slice(-1)[0][0];
console.log(JSON.stringify(o));
""", json.dumps(SAYS), json.dumps(MEMORY))
ASK, HALL_VIEWS, FOYER_VIEWS = [0xFE, 0], [0xFE, 4, 0], [0xFE, 4, 1]
ROWS, ALL16 = [False, False, True, True], [True] * 4
usual = {"8": 2, "10": 1, "11": 3, "12": 4}                    # inputs 1 to 8 in the two rows along the bottom
assert out["first"] == [[ASK], None], f"asked for the locations when it connects: {out['first']}"
assert out["known"] == [[HALL_VIEWS], None] and out["waits"] is None, \
    f"a connected switcher is about to say what it shows: no guess meanwhile: {out['known']}, {out['waits']}"
assert out["usual"] == {"name": "Concert hall", "cams": list(HALL_CAMS), "said": False, "views": [{"split": ROWS, "cams": usual}]}, out["usual"]
assert out["half"] is False, "one of two multiviews heard, and it was taken for all of them"
said = {"name": "Concert hall", "cams": list(HALL_CAMS), "said": True,
        "views": [{"split": ROWS, "cams": usual}, {"split": ALL16, "cams": {"0": 2, "2": 1, "3": 3, "4": 4, "11": 5}}]}
assert out["said"] == said, out["said"]
as_kept = lambda *views: [{"layout": n, "shows": shows} for n, shows in views]
assert out["kept"] == [{HALL_IP: as_kept(A1, A2)}, None, "Concert hall: what the switcher's multiviews show is here"], out["kept"]
assert out["sameAgain"] == 0, "the same again is not news"
assert out["moved"] == {"8": 1, "9": 2, "11": 3, "12": 4}, f"the switcher shows its inputs elsewhere now: {out['moved']}"
assert out["tooSoon"] == [] and out["again"] == [ASK, HALL_VIEWS], f"asked again every 5 s: {out['tooSoon']}, {out['again']}"
assert out["restart"] == [[ASK, HALL_VIEWS], out["moved"]], out["restart"]
assert out["halfHeard"] == [None, None], "one of two locations heard, and it was taken for the only one"
assert out["two"][0] is None and out["two"][1].startswith("At which location is this computer?"), out["two"]
assert out["noSuch"] == [None, []], out["noSuch"]
assert out["chosen"] == [{"at": 1, "cams": list(FOYER_CAMS)}, [FOYER_VIEWS],
                         {"name": "Location 2", "cams": [6, 17, 8], "said": False, "views": [{"split": ROWS, "cams": {"8": 6, "9": 17, "14": 8}}]},
                         "This computer is at: Location 2"], out["chosen"]
assert out["mixed"] == [None, False], f"one switcher's first multiview and the other's second: {out['mixed']}"
foyer_cams = [{"15": 6, "14": 17, "9": 8}, {"0": 6, "2": 17, "8": 8}]
assert out["both"] == [{HALL_IP: as_kept(A1, A2), FOYER_IP: as_kept(B1, B2)}, foyer_cams], out["both"]
assert out["strangers"] == [["0", "1"], foyer_cams], f"damaged, or of a location there is not: {out['strangers']}"
assert out["removed"] == ["Concert hall", ["0"]] and out["back"] == "Foyer é", (out["removed"], out["back"])
assert out["remembered"] == said, f"known at once, from what the browser kept: {out['remembered']}"
assert len(out["damaged"]) == 108 and set(out["damaged"]) == {json.dumps([True, False, True, [HALL_IP]], separators=(",", ":"))}, \
    f"a damaged memory: {sorted(set(out['damaged']))[:4]}"
assert out["many"] == [f"10.0.0.{i}" for i in range(5, 12)] + [HALL_IP], f"eight switchers are kept, the newest last: {out['many']}"
X = out["texts"]
assert X["nobody has said"][0] is None and X["nobody has said"][1].startswith("Nobody has said yet"), X["nobody has said"]
assert X["hall, no switcher"][0]["views"][0]["cams"] == usual and "as no switcher's address is set" in X["hall, no switcher"][1], X["hall, no switcher"]
assert X["empty"][0] == {"name": "Empty", "cams": [], "said": False, "views": [{"split": ROWS, "cams": {}}]}, X["empty"]
assert f"until {HALL_IP} has said" in X["hall alone"][1] and f"until {FOYER_IP} has said" in X["foyer alone"][1], X
assert f"what the multiviews of {HALL_IP} show" in X["said"][1], X["said"]
st = out["state"]
quiet = {"presets": None, "heard": 0, "focal": None, "format": None}
assert st["mounts"] == {"3": {"pt": 1, **quiet}, "20": {"pt": 2, **quiet}} \
    and st["place"]["name"] == "Concert hall", f"told of the mounts the hub has heard, 1 to 20, and of the place: {st}"
print("   asked for when it connects and every 5 s; nothing told until the location is known\n"
      "   and its switcher has had 3 s to say; then each camera's field, in every multiview;\n"
      "   what a switcher said last kept through the hub's restart and in the browser, two\n"
      "   switchers' never mixed; 108 kinds of damaged memory as good as none   OK")

# ---- 5. nothing else goes -------------------------------------------------------------------------
print("\n5. random messages: nothing but the tracker's commands and GET_CONFIG, never a late move:")
out = node(PRELUDE + r"""
let seed = 11; const rnd = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;
const pick = a => a[Math.floor(rnd() * a.length)];
const r = rig();
r.L.frame(new Uint8Array(frame(status(1, 2, 2), status(2, 3, 1), status(3, 4, 4), status(4, 1, 2), status(5, 2, 3))));
r.L.frame(Uint8Array.from(JSON.parse(process.argv[3])));      // one location, with a switcher
r.L.open('https://tracker.example/multicam/');
const w = r.windows[0];
const values = [0, 0, 1, -1, 999, 1000, 1001, -5000, 0.5, NaN, Infinity, '12', null, undefined, {}, [], 1e9];
let lateSent = 0, lateMoves = 0;
for (let i = 0; i < 20000; i++) {
  const at = rnd() < 0.85 ? wall() - Math.floor(rnd() * 400) : pick([undefined, null, 'x', String(wall()), wall() + 5000, NaN]);
  const data = { pts: rnd() < 0.95 ? P.PROTOCOL : 'x', v: rnd() < 0.95 ? P.VERSION : 2,
                 type: pick(['hello', 'jog', 'jog', 'jog', 'jog', 'take', 'let-go', 'bye', 'state', 'release', 'stop-all', 'goto', 'slider', 'estop']),
                 cam: pick([1, 2, 3, 4, 5, 6, 20, 0, 21, 254, -1, 2.5, '2', null]), pan: pick(values), tilt: pick(values), at,
                 pt: pick([1, 2, 3, 4, ...values]), id: pick([0, 0x1234]),
                 slider: pick(values), zoom: pick(values), cmd: pick([2, 8, 0x10, 0x2B]) };
  const n0 = r.sent.length;
  r.L.message({ source: rnd() < 0.9 ? w : { closed: false, postMessage() {} }, origin: rnd() < 0.9 ? O : 'https://x.example', data });
  const late = !(typeof at === 'number' && Math.abs(wall() - at) <= P.LATE_MS);
  if (data.type === 'jog' && late && !(data.pan === 0 && data.tilt === 0)) { lateMoves++; if (r.sent.length > n0) lateSent++; }
  if (rnd() < 0.01) { T += 2000; r.L.tick(); }
  if (rnd() < 0.01) r.L.stopAll();
  T += 5;
}
const i16 = (b, at) => new DataView(Uint8Array.from(b).buffer).getInt16(at);
const ok = b => b[3] >= 1 && b[3] <= 20 && (
  (b[6] === P.CMD_GET_CONFIG && b.length === 9) ||
  ((b[6] === P.CMD_MC_TAKE || b[6] === P.CMD_MC_LET_GO) && b.length === 11 && (b[7] << 8 | b[8]) === NO) ||
  (b[6] === P.CMD_MC_JOG && b.length === 16 && Math.abs(i16(b, 7)) <= 1000 && Math.abs(i16(b, 9)) <= 1000 &&
   b[11] <= 4 && (b[12] << 8 | b[13]) === NO));
const asks = b => b[3] === 0xFE && ((b.length === 10 && b[7] === 0) || (b.length === 11 && b[7] === 4 && b[8] === 0));
const bad = r.sent.filter(b => !ok(b)).concat(r.asked.filter(b => !asks(b)));
const count = c => r.sent.filter(b => b[6] === c).length;
console.log(JSON.stringify({ jogs: count(P.CMD_MC_JOG), takes: count(P.CMD_MC_TAKE), letGos: count(P.CMD_MC_LET_GO),
                             asked: r.asked.length, bad: bad.slice(0, 3), nbad: bad.length, lateSent, lateMoves }));
""", json.dumps(place(0, 1, HALL_CAMS, HALL_INPUTS, "Concert hall", HALL_IP)))
assert out["nbad"] == 0 and out["jogs"] > 500 and out["takes"] > 100 and out["letGos"] > 100, out
assert out["lateSent"] == 0 and out["lateMoves"] > 500, out
assert 40 <= out["asked"] <= 200, f"asking for the locations every 5 s, however many messages come: {out['asked']} times in about 500 s"
print(f"   20000 random messages, {out['jogs']} jogs, {out['takes']} takes and {out['letGos']} let-gos sent:\n"
      f"   every jog pan and tilt only, in range, at a preset there is, to mounts 1-20, all\n"
      f"   with this page's number; nothing else but GET_CONFIG and the questions about the\n"
      f"   locations; none of {out['lateMoves']} late moves sent   OK")

# ---- 6. the tracker's side ------------------------------------------------------------------------
WHOLE = {"name": "Concert hall", "cams": [1, 2, 20], "said": True,
         "views": [{"split": [False, False, True, True], "cams": {"8": 1, "15": 20}}, {"split": [True] * 4, "cams": {}}]}
V = WHOLE["views"]
ODD = [None, 5, "x", [], {}, {**WHOLE, "cams": None}, {**WHOLE, "cams": [1, 1]}, {**WHOLE, "cams": [0]}, {**WHOLE, "cams": [21]},
       {**WHOLE, "cams": ["2"]}, {**WHOLE, "views": []}, {**WHOLE, "views": None}, {**WHOLE, "views": [None]},
       {**WHOLE, "views": [V[0], {}]}, {**WHOLE, "views": [{"split": [True] * 3, "cams": {}}]},
       *({**WHOLE, "views": [{"split": [True] * 4, "cams": c}]} for c in
         (None, 3, {"16": 1}, {"-1": 1}, {"x": 1}, {"01": 1}, {"1": 0}, {"1": 21}, {"1": "2"}, {"1": 2, "3": 2}))]
print("\n6. the tracker's side (link.js):")
out = node(r"""
const K = await import(process.argv[3]);
let T = 0;
const wall = () => 1.7e12 + T;
const o = {};
// no opener: no link, nothing sent
let L = new K.Link({ opener: null, now: () => T, wall });
L.beat({}); o.alone = [L.opened, L.ok(), L.jog(1, [5, 5]), L.take(1), L.letGo(1)];
// an opener
const hub = { closed: false, got: [], postMessage(m, origin) { this.got.push([JSON.parse(JSON.stringify(m)), origin]); } };
const logs = [], rel = []; let stops = 0, changes = 0;
L = new K.Link({ opener: hub, now: () => T, wall, log: t => logs.push(t), onStopAll: () => stops++, onChange: () => changes++,
                 onRelease: (cam, why) => rel.push([cam, why]) });
L.beat({ armed: false, cams: { 1: { state: 'idle', doing: '' } } });
o.firstHello = hub.got[0];
o.before = [L.jog(1, [100, 0]), L.take(1), L.letGo(1), hub.got.length];
const H = 'http://192.168.4.1';
const state = (extra = {}, origin = H, source = hub) => L.receive({ source, origin, data: { pts: K.PROTOCOL, v: K.VERSION, type: 'state', hub: true,
  mounts: { 1: { pt: 2, presets: [[1, 1], [5, 5], [10, 10], [15, 15]], heard: 0.2, focal: 25, format: [1920, 1080, true] },
            2: { pt: 9, presets: [[1]], heard: -1, focal: 0, format: [1920, 1080] }, 3: { pt: 1, focal: '25', format: [0, 1080, true] },
            4: { pt: 1, focal: Infinity, format: [1920.5, 1080, true] }, 20: { pt: 1, format: [3840, 2160, 1] }, 21: { pt: 1 } }, ...extra } });
o.stranger = L.receive({ source: { postMessage() {} }, origin: H, data: { pts: K.PROTOCOL, v: K.VERSION, type: 'stop-all' } });
o.first = state();
o.mounts = L.mounts;
o.ok = L.ok();
hub.got.length = 0;
T = 40;
o.sends = [L.take(3), L.jog(3, [120, -40], 4), L.jog(3, [0, 0]), L.letGo(3), hub.got.slice()];
state();                                   // the hub's page answers again, at 40 ms
L.beat({ armed: true, cams: {} });
o.hello = hub.got[4];
o.otherSite = [state({ hub: false }, 'https://evil.example'), L.hub];
o.stopAll = [L.receive({ source: hub, origin: H, data: { pts: K.PROTOCOL, v: K.VERSION, type: 'stop-all' } }), stops];
// releases: well-formed ones from the hub's page only
const release = (data, source = hub, origin = H) => L.receive({ source, origin, data: { pts: K.PROTOCOL, v: K.VERSION, type: 'release', ...data } });
o.release = [release({ cam: 2, why: 'sent to a position from the web app' }), release({ cam: 4 }), release({ cam: 5, why: 'x'.repeat(500) }),
             release({ cam: 20, why: 42 }), release({ cam: 0, why: 'a' }), release({ cam: 21 }), release({ cam: '2' }), release({ cam: 2.5 }),
             release({ cam: 1 }, { postMessage() {} }), release({ cam: 1 }, hub, 'https://evil.example')];
o.released = rel;
// the place: taken as said, or not at all; what it said last counts until it says again
const whole = JSON.parse(process.argv[4]);
o.placeNone = L.place;
o.place = [state({ place: whole }), L.place];
o.placeOdd = JSON.parse(process.argv[5]).map(p => { state({ place: p }); return JSON.stringify(L.place) === JSON.stringify(whole); });
o.placeLong = (state({ place: { ...whole, name: 'n'.repeat(99), said: 'yes', views: [{ split: [1, 0, true, 'x'], cams: {} }], cams: [] } }), L.place);
T += K.SILENT_MS - 1; o.stillOk = L.ok();
T += 2; o.silent = [L.ok(), L.jog(1, [1, 1]), L.take(1), L.letGo(1)];
L.beat({}); o.silentLog = logs[logs.length - 1];
state(); o.back = L.ok();
hub.closed = true; o.closed = [L.ok(), L.jog(1, [1, 1]), L.take(1)];
hub.closed = false;
o.version = [state({ v: K.VERSION + 1 }), L.otherVersion];
const L2 = new K.Link({ opener: hub, now: () => T });
L2.receive({ source: hub, origin: H, data: { pts: K.PROTOCOL, v: K.VERSION + 1, type: 'state', hub: true, mounts: {} } });
o.versionFirst = [L2.ok(), L2.otherVersion];
console.log(JSON.stringify(o));
""", LINK_JS.as_uri(), json.dumps(WHOLE), json.dumps(ODD))
assert out["alone"] == [False] * 5, "no opener: no link"
assert out["firstHello"][1] == "*" and out["firstHello"][0]["type"] == "hello", out["firstHello"]
assert set(out["firstHello"][0]) == {"pts", "v", "type", "armed", "cams"}, out["firstHello"]
assert out["before"] == [False, False, False, 1], "nothing but hellos before the hub's page has answered"
assert out["stranger"] is False
assert out["first"] is True and out["ok"] is True
nothing = {"presets": None, "heard": None, "focal": None, "format": None}
assert out["mounts"] == {"1": {"pt": 2, "presets": [[1, 1], [5, 5], [10, 10], [15, 15]], "heard": 0.2, "focal": 25, "format": [1920, 1080, True]},
                         "2": {"pt": 0, **nothing}, "3": {"pt": 1, **nothing}, "4": {"pt": 1, **nothing},
                         "20": {"pt": 1, **nothing, "format": [3840, 2160, False]}}, out["mounts"]
*oks, got = out["sends"]
P_ = {"pts": "pts-multicam-link", "v": 1}
assert oks == [True] * 4 and got == [
    [{**P_, "type": "take", "cam": 3}, "http://192.168.4.1"],
    [{**P_, "type": "jog", "cam": 3, "pan": 120, "tilt": -40, "pt": 4, "at": 1.7e12 + 40}, "http://192.168.4.1"],
    [{**P_, "type": "jog", "cam": 3, "pan": 0, "tilt": 0, "pt": 0, "at": 1.7e12 + 40}, "http://192.168.4.1"],
    [{**P_, "type": "let-go", "cam": 3}, "http://192.168.4.1"]], \
    f"take, jog and let-go to the hub page's site, each jog with its preset, stamped with the clock both pages read: {got}"
assert out["hello"][1] == "http://192.168.4.1", "once answered, hellos go to the hub page's site only"
assert out["otherSite"] == [False, True], "a message from another site is ignored"
assert out["stopAll"] == [True, 1]
assert out["release"] == [True, True, True, True] + [False] * 6, \
    f"a release only for cameras 1-20, from the opener, at its site: {out['release']}"
assert out["released"] == [[2, "sent to a position from the web app"], [4, "the hub let it go"], [5, "x" * 160],
                           [20, "the hub let it go"]], f"its reason kept short, or said for it: {out['released']}"
assert out["placeNone"] is None and out["place"] == [True, WHOLE], out["place"]
assert all(out["placeOdd"]), f"half an arrangement was taken: {[o for o, kept in zip(ODD, out['placeOdd']) if not kept]}"
assert out["placeLong"] == {"name": "n" * 40, "cams": [], "said": False, "views": [{"split": [False, False, True, False], "cams": {}}]}, out["placeLong"]
assert out["stillOk"] is True and out["silent"] == [False] * 4, (out["stillOk"], out["silent"])
assert "stopped answering" in out["silentLog"], out["silentLog"]
assert out["back"] is True and out["closed"] == [False] * 3
assert out["version"][0] is False and out["version"][1] == 2 and out["versionFirst"] == [False, 2], out["version"]
print("   no opener, no link; the first hello names no site, later ones the hub page's;\n"
      "   only the opener is heard, and then only from its site; no take, jog or let-go\n"
      "   until it has answered, nor after a second's silence or its window closing;\n"
      "   each jog with its preset and the clock both pages read; a release only for cameras\n"
      "   1-20, its reason kept short; Stop all from it; another version refused; the\n"
      "   mounts it describes kept only where sound; the location whole or not at all, and\n"
      "   the last one said until there is another   OK")

# ---- 7. the two halves agree ---------------------------------------------------------------------
print("\n7. the two halves agree:")
lj, dj = LINK_JS.read_text(), DRIVE_JS.read_text()
def num(src, name, pat=r"([0-9.]+)"):
    m = re.search(rf"(?:export )?const {name} = {pat}", src) or re.search(rf"\b{name} = {pat}", src)
    assert m, name
    return m.group(1)
assert num(lj, "PROTOCOL", r"'([\w-]+)'") == num(SCRIPT, "PROTOCOL", r"'([\w-]+)'")
assert num(lj, "VERSION", r"(\d+)") == re.search(r"VERSION = (\d+);", SCRIPT).group(1)
assert float(num(SCRIPT, "STOP_WORTH_MS")) == 1000 * float(num(dj, "STOP_WORTH_S")), "the two halves' stop windows"
beat, silent, hub_silent = float(num(lj, "BEAT_MS")), float(num(lj, "SILENT_MS")), float(num(SCRIPT, "TRACKER_SILENT_MS"))
assert silent >= 3 * beat and hub_silent >= 3 * beat, "a link survives a couple of late beats"
assert re.search(r"if \(d\.type === 'hello'\) \{.*?L\.post\(L\.state\(\)\);", SCRIPT, re.S), \
    "the hub's page answers every hello, so the link lives on the tracker's beat"
tracker_says = set(re.findall(r"_post\(\{ type: '([\w-]+)'", lj))
page_hears = set(re.findall(r"d\.type === '([\w-]+)'", SCRIPT))
page_says = set(re.findall(r"type: '([\w-]+)'", SCRIPT))
tracker_hears = set(re.findall(r"d\.type === '([\w-]+)'", lj))
assert tracker_says == {"hello", "take", "jog", "let-go", "bye"} and tracker_says == page_hears, (tracker_says, page_hears)
assert page_says == {"state", "release", "stop-all"} and page_says == tracker_hears, (page_says, tracker_hears)
consts = dict(re.findall(r"\b(CMD_\w+) = (0x[0-9A-Fa-f]+)", SCRIPT))
assert {"CMD_GET_CONFIG", "CMD_STATUS", "CMD_CONFIG_REPORT", "CMD_MC_TAKE", "CMD_MC_LET_GO", "CMD_MC_JOG",
        "CMD_MC_RELEASED", "CMD_LOCATION", "CMD_MULTIVIEW", "CMD_CAM_STATUS"} <= set(consts), sorted(consts)
assert int(num(SCRIPT, "FORMAT_WINDOWED", r"(0x[0-9A-F]+)"), 16) == BMD_FORMAT_WINDOWED, "the crop's flag"
for name, val in consts.items():
    assert int(val, 16) == int(Cmd[name[4:]]), f"the hub's page has {name} = {val}, protocol.py {int(Cmd[name[4:]]):#x}"
assert re.search(r"NUM_MOUNTS = (\d+), HUB_SENTINEL = 0xFE;", SCRIPT).group(1) == str(NUM_MOUNTS) \
    == num(LAYOUT_JS.read_text(), "MAX_CAMERAS", r"(\d+)"), "how many cameras there can be, on both sides and in protocol.py"
assert HUB_SENTINEL == 0xFE and "LOC_ASK = 0, LOC_MULTIVIEWS = 4" in SCRIPT, "the questions about the locations"
# Where a camera is: the hub's page says a field of the picture, the tracker finds its own
# window there.  Held against the picture's geometry, worked out here, in every layout.
rng = random.Random(20261225)


def windows(layout):
    """Every window of a picture divided so, in reading order: (x, y, size), in fields."""
    ws = [(2 * (q % 2) + i % 2, 2 * (q // 2) + i // 2, 1) if layout >> q & 1 else (2 * (q % 2), 2 * (q // 2), 2)
          for q in range(4) for i in range(4 if layout >> q & 1 else 1)]
    return sorted(ws, key=lambda w: (w[1], w[0]))


pictures = []
for n in range(480):
    ws, shows = windows(n % 16), [0] * 16
    for x, y, _ in ws:
        shows[4 * y + x] = rng.randrange(0, 12)
    pictures.append({"layout": n % 16, "shows": shows, "cams": rng.sample(range(1, NUM_MOUNTS + 1), 4) + [0],
                     "inputs": [rng.randrange(0, 12) for _ in range(5)]})
out = node(PRELUDE + r"""
const { fromFields } = await import(process.argv[4]);
console.log(JSON.stringify(JSON.parse(process.argv[3]).map(p => {
  const { split, cams } = P.camsIn(p, p);
  return [split, fromFields(split, cams)];
})));
""", json.dumps(pictures), LAYOUT_JS.as_uri())
for p, (split, at) in zip(pictures, out):
    ws, want = windows(p["layout"]), {}
    for cam, inp in zip(p["cams"], p["inputs"]):
        seen = [i for i, (x, y, _) in enumerate(ws) if inp and p["shows"][4 * y + x] == inp]
        if cam and seen:                                   # in two windows: the large one, else the first
            want[str(max(seen, key=lambda i: (ws[i][2], -i)))] = cam
    assert split == [bool(p["layout"] >> q & 1) for q in range(4)] and at == want, f"{p}: the tracker has {at}, the picture shows {want}"
assert sum(bool(at) for _, at in out) > 300, "the random pictures show too few cameras to tell"
print("   one protocol and version; each handles every message the other sends; the\n"
      "   page's command numbers are the protocol's; the same stop window; a second's\n"
      "   silence is several beats; the hub's page answers every hello; in 480 pictures,\n"
      "   all 16 layouts, both mean the same window for every camera   OK")

print("\nALL CHECKS PASSED")
