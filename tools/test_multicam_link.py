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
                           tell two apart; it asks each mount for
                           its presets once (GET_CONFIG) and reads them from its
                           CONFIG_REPORT
  told when it is let go   the hub's CMD_MC_RELEASED reaches the tracker as a
                           release, with the hub's reason and where the move
                           came from in words; the hub's page says it once; one
                           meant for another page is not for this one's tracker
  nothing else goes        random messages, from the tracker or anyone: the hub
                           page sends nothing but those and GET_CONFIG, never a
                           slider, zoom, goto or stop of anything else, and never
                           a late move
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
                           Stop all also give every camera back to the hub,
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
import re
import shutil
import struct
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
from comms.protocol import build_packet, Cmd      # noqa: E402

HDR = (REPO / "firmware" / "shared" / "multicam_link.h").read_text()
INO = (REPO / "firmware" / "esp32_hub_eth" / "esp32_hub_eth.ino").read_text()
LINK_JS = REPO / "docs" / "multicam" / "link.js"
DRIVE_JS = REPO / "docs" / "multicam" / "drive.js"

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
const ctx = vm.createContext({ console, URL, DataView, Uint8Array, ArrayBuffer, Math, Number, Object, String, JSON });
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8') +
  '\n;globalThis.P = { createLink, buildPkt, packets, mcJogPayload, mcIdPayload, trackerOrigin, crc16, PROTOCOL, VERSION,' +
  ' STOP_WORTH_MS, TRACKER_SILENT_MS, RECONNECT_MS, LATE_MS, CMD_GET_CONFIG, CMD_MC_TAKE, CMD_MC_LET_GO,' +
  ' CMD_MC_JOG, CMD_MC_RELEASED, KEY_ADDR };', ctx);
const P = ctx.P;
let T = 1000;
const now = () => T;
const wall = () => 1.7e12 + T;          // Date.now(): the clock both pages read
const O = 'https://tracker.example';
const NO = 0xA17E;                      // the number this page picked
function rig({ addr = 'https://tracker.example/multicam/', open = true } = {}) {
  const sent = [], logs = [], sockets = [], windows = [];
  const kept = new Map(addr ? [[P.KEY_ADDR, addr]] : []);
  const store = { get: k => kept.has(k) ? kept.get(k) : null, set: (k, v) => kept.set(k, v) };
  const openSocket = () => {
    const s = { readyState: 0, bufferedAmount: 0, binaryType: '', closed: false,
                send(b) { sent.push(Array.from(b)); }, close() { this.readyState = 3; } };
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
  return { L, sent, logs, sockets, windows, kept };
}
const frame = (...pkts) => { const n = pkts.reduce((a, p) => a + p.length, 0), b = new Uint8Array(n); let o = 0; for (const p of pkts) { b.set(p, o); o += p.length; } return b.buffer; };
const status = (id, pt, sl) => P.buildPkt(9, id, 0x80, Uint8Array.from([0, 0, pt, sl, 0, 0, 0, 0, 0xFF, 0xFF]));
const released = (id, ...pl) => P.buildPkt(9, id, P.CMD_MC_RELEASED, Uint8Array.from(pl));
const msg = (src, data, origin = O) => ({ source: src, origin, data: { pts: P.PROTOCOL, v: P.VERSION, ...data } });
const cmdOf = b => [b[3], b[6]];
"""

# ---- 2. the bytes -----------------------------------------------------------------------------
print("\n2. the bytes the hub's page sends, and the releases it passes on:")
CASES = [(1, 0, 0, 0), (2, 1000, -1000, 1), (5, -1, 1, 2), (3, 345, -999, 3), (4, -700, 12, 4)]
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
o.reask = r.sent.map(b => [b[3], b[6]]);
// the hub let cameras go: each said to the tracker, in words; logged once
r = rig(); r.L.open('https://tracker.example/multicam/');
const w = r.windows[0];
r.L.message(msg(w, { type: 'hello' })); w.got.length = 0;
r.L.frame(released(2, 2, 1)); r.L.frame(released(2, 2, 1));
r.L.frame(new Uint8Array(frame(released(4, 6, 3), released(5, 99, 0), released(1, 1, 2))));
r.L.frame(released(3, 1));                         // too short
o.release = { got: w.got.map(([m, origin]) => [m.type, m.cam, m.why, origin]),
              logs: r.logs.filter(l => l.includes('released')),
              kept: [1, 2, 3, 4, 5].map(i => r.L.mounts[i].released) };
r.L.take(2); o.retaken = r.L.mounts[2].released;
// two pages open: a refusal names the one it is for, a camera moved by someone
// else names none and is for all
w.got.length = 0; r.logs.length = 0;
r.L.frame(released(1, 10, 0, 0x12, 0x34));
o.anothers = [w.got.length, r.logs.length, r.L.mounts[1].released];
r.L.frame(released(2, 10, 0, NO >> 8, NO & 0xFF)); r.L.frame(released(3, 2, 1, 0, 0));
o.mine = w.got.map(([m]) => [m.cam, m.why]);
console.log(JSON.stringify(o));
""", json.dumps(CASES))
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
assert out["reask"] == [[2, 0x12]], f"a new connection asks for the presets again: {out['reask']}"
rel = out["release"]
T = "https://tracker.example"
assert rel["got"] == [["release", 2, "sent to a position from the web app", T]] * 2 + [
    ["release", 4, "E-STOP from a hub display", T], ["release", 5, "moved", T],
    ["release", 1, "jogged from the PC app", T]], f"each release told to the tracker, in the hub's words: {rel['got']}"
assert rel["logs"] == ["PTS 2 released: sent to a position from the web app", "PTS 4 released: E-STOP from a hub display",
                       "PTS 5 released: moved", "PTS 1 released: jogged from the PC app"], f"logged once: {rel['logs']}"
assert rel["kept"] == ["jogged from the PC app", "sent to a position from the web app", "",
                       "E-STOP from a hub display", "moved"], rel["kept"]
assert out["retaken"] == "", "taken again, a camera is no longer shown released"
print("   CMD_MC_JOG (pan and tilt, clamped to the stick's range, and their preset),\n"
      "   CMD_MC_TAKE and CMD_MC_LET_GO, each with the page's own number, byte for byte\n"
      "   as the PC app builds them; presets asked once per connection and read from the\n"
      "   report; a damaged packet changes nothing; each CMD_MC_RELEASED told to the\n"
      "   tracker in the hub's words, logged once, and not when it is another page's   OK")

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
r.L.message(msg(w, { type: 'take', cam: 9 }));
o.takeLetGo = [r.sent.map(cmdOf), r.logs.slice(-2)];
// jogs: 1 moves, 2 moves, 3 holds; then 2 is left 1 s
jog(w, 1, 300, -20); jog(w, 2, -100, 0); jog(w, 3, 0, 0);
T += 1000;
jog(w, 1, 250, 0);
r.sent.length = 0;
// the tracker says bye: a stop for 1 (moved 0 s ago), none for 2 (1 s ago) or 3
// (holding); then every camera back to the hub
r.L.message(msg(w, { type: 'bye' }));
o.bye = r.sent.map(b => b[6] === P.CMD_MC_JOG ? [b[3], b[6], b[7] << 8 | b[8], b[9] << 8 | b[10]] : cmdOf(b));
o.byeNo = r.sent.map(b => b[6] === P.CMD_MC_JOG ? [b[11], b[12] << 8 | b[13]] : [b[7] << 8 | b[8]]);
o.byeLog = r.logs.filter(l => l.startsWith('Stopped')).slice(-1)[0];
// it comes back (reloaded); then its window closes, seen by the tick
hello(w); jog(w, 1, 200, 0); r.sent.length = 0;
w.closed = true; T += 100; r.L.tick();
o.closed = r.sent.map(cmdOf);
// a new window; then silence: no stop worth sending, and its cameras kept
w.closed = false; hello(w); jog(w, 2, 200, 0); r.sent.length = 0;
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
ALL_BACK = [[m, LET_GO] for m in range(1, 6)]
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
assert out["bye"] == [[1, JOG, 0, 0]] + ALL_BACK, f"bye: a stop for the mount moving now, then every camera back: {out['bye']}"
assert out["byeNo"] == [[0, PAGE_NO]] + [[PAGE_NO]] * 5, \
    f"closing, it lets go of its own cameras, by its number, and not another page's: {out['byeNo']}"
assert out["byeLog"] == "Stopped PTS 1: the tracker's window closed", out["byeLog"]
assert out["closed"] == [[1, JOG]] + ALL_BACK, out["closed"]
assert out["quiet900"] == 0 and out["quiet1100"] == [True, []], \
    f"gone quiet: no stop worth sending after 1.1 s, and its cameras kept: {out['quiet900']}, {out['quiet1100']}"
assert out["stopAll"] == [[[4, JOG]] + ALL_BACK, 0, [["stop-all", "https://tracker.example"]]], \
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

# ---- 4. nothing else goes -------------------------------------------------------------------------
print("\n4. random messages: nothing but the tracker's commands and GET_CONFIG, never a late move:")
out = node(PRELUDE + r"""
let seed = 11; const rnd = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;
const pick = a => a[Math.floor(rnd() * a.length)];
const r = rig();
r.L.frame(new Uint8Array(frame(status(1, 2, 2), status(2, 3, 1), status(3, 4, 4), status(4, 1, 2), status(5, 2, 3))));
r.L.open('https://tracker.example/multicam/');
const w = r.windows[0];
const values = [0, 0, 1, -1, 999, 1000, 1001, -5000, 0.5, NaN, Infinity, '12', null, undefined, {}, [], 1e9];
let lateSent = 0, lateMoves = 0;
for (let i = 0; i < 20000; i++) {
  const at = rnd() < 0.85 ? wall() - Math.floor(rnd() * 400) : pick([undefined, null, 'x', String(wall()), wall() + 5000, NaN]);
  const data = { pts: rnd() < 0.95 ? P.PROTOCOL : 'x', v: rnd() < 0.95 ? P.VERSION : 2,
                 type: pick(['hello', 'jog', 'jog', 'jog', 'jog', 'take', 'let-go', 'bye', 'state', 'release', 'stop-all', 'goto', 'slider', 'estop']),
                 cam: pick([1, 2, 3, 4, 5, 0, 6, -1, 2.5, '2', null]), pan: pick(values), tilt: pick(values), at,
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
const ok = b => b[3] >= 1 && b[3] <= 5 && (
  (b[6] === P.CMD_GET_CONFIG && b.length === 9) ||
  ((b[6] === P.CMD_MC_TAKE || b[6] === P.CMD_MC_LET_GO) && b.length === 11 && (b[7] << 8 | b[8]) === NO) ||
  (b[6] === P.CMD_MC_JOG && b.length === 16 && Math.abs(i16(b, 7)) <= 1000 && Math.abs(i16(b, 9)) <= 1000 &&
   b[11] <= 4 && (b[12] << 8 | b[13]) === NO));
const bad = r.sent.filter(b => !ok(b));
const count = c => r.sent.filter(b => b[6] === c).length;
console.log(JSON.stringify({ jogs: count(P.CMD_MC_JOG), takes: count(P.CMD_MC_TAKE), letGos: count(P.CMD_MC_LET_GO),
                             bad: bad.slice(0, 3), nbad: bad.length, lateSent, lateMoves }));
""")
assert out["nbad"] == 0 and out["jogs"] > 500 and out["takes"] > 100 and out["letGos"] > 100, out
assert out["lateSent"] == 0 and out["lateMoves"] > 500, out
print(f"   20000 random messages, {out['jogs']} jogs, {out['takes']} takes and {out['letGos']} let-gos sent:\n"
      f"   every jog pan and tilt only, in range, at a preset there is, to mounts 1-5, all\n"
      f"   with this page's number; nothing else but GET_CONFIG; none of {out['lateMoves']} late moves sent   OK")

# ---- 5. the tracker's side ------------------------------------------------------------------------
print("\n5. the tracker's side (link.js):")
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
  mounts: { 1: { pt: 2, presets: [[1, 1], [5, 5], [10, 10], [15, 15]], heard: 0.2 }, 2: { pt: 9, presets: [[1]], heard: -1 }, 7: { pt: 1 } }, ...extra } });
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
             release({ cam: 3, why: 42 }), release({ cam: 0, why: 'a' }), release({ cam: 6 }), release({ cam: '2' }), release({ cam: 2.5 }),
             release({ cam: 1 }, { postMessage() {} }), release({ cam: 1 }, hub, 'https://evil.example')];
o.released = rel;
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
""", LINK_JS.as_uri())
assert out["alone"] == [False] * 5, "no opener: no link"
assert out["firstHello"][1] == "*" and out["firstHello"][0]["type"] == "hello", out["firstHello"]
assert set(out["firstHello"][0]) == {"pts", "v", "type", "armed", "cams"}, out["firstHello"]
assert out["before"] == [False, False, False, 1], "nothing but hellos before the hub's page has answered"
assert out["stranger"] is False
assert out["first"] is True and out["ok"] is True
assert out["mounts"] == {"1": {"pt": 2, "presets": [[1, 1], [5, 5], [10, 10], [15, 15]], "heard": 0.2},
                         "2": {"pt": 0, "presets": None, "heard": None}}, out["mounts"]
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
    f"a release only for cameras 1-5, from the opener, at its site: {out['release']}"
assert out["released"] == [[2, "sent to a position from the web app"], [4, "the hub let it go"], [5, "x" * 160],
                           [3, "the hub let it go"]], f"its reason kept short, or said for it: {out['released']}"
assert out["stillOk"] is True and out["silent"] == [False] * 4, (out["stillOk"], out["silent"])
assert "stopped answering" in out["silentLog"], out["silentLog"]
assert out["back"] is True and out["closed"] == [False] * 3
assert out["version"][0] is False and out["version"][1] == 2 and out["versionFirst"] == [False, 2], out["version"]
print("   no opener, no link; the first hello names no site, later ones the hub page's;\n"
      "   only the opener is heard, and then only from its site; no take, jog or let-go\n"
      "   until it has answered, nor after a second's silence or its window closing;\n"
      "   each jog with its preset and the clock both pages read; a release only for cameras\n"
      "   1-5, its reason kept short; Stop all from it; another version refused; the\n"
      "   mounts it describes kept only where sound   OK")

# ---- 6. the two halves agree ---------------------------------------------------------------------
print("\n6. the two halves agree:")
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
        "CMD_MC_RELEASED"} <= set(consts), sorted(consts)
for name, val in consts.items():
    assert int(val, 16) == int(Cmd[name[4:]]), f"the hub's page has {name} = {val}, protocol.py {int(Cmd[name[4:]]):#x}"
print("   one protocol and version; each handles every message the other sends; the\n"
      "   page's command numbers are the protocol's; the same stop window; a second's\n"
      "   silence is several beats; the hub's page answers every hello   OK")

print("\nALL CHECKS PASSED")
