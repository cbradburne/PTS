"""The multicam tracker's page and the hub's, together: its windows, each camera's Speed, and
what moves a mount.

The tracker takes its windows from the hub, until somebody assigns them by hand.  Which input of the switcher each camera is on is said once, for the on-air borders
(Config, Mounts).  The switcher itself says which input each window of its multiviews
shows.  So the hub's page can tell the tracker where every camera is, and nobody has to
set it twice; but any window can be given to any camera by hand, and then it stays.

Both real pages, together: the hub's, EXTRACTED FROM multicam_link.h, opens the tracker
(docs/multicam) in a window of its own, as it does in the browser, in WebKit, Safari's
engine.  Only the hub behind the page's WebSocket is played here, with what locations.h
says it sends.  Where each camera should be is worked out here from the picture's
geometry, not with the pages' own code.

  1. nobody has said     several locations and none chosen, or an old hub, or a hub nobody
                         has set up: the windows set on the tracker's page count
  2. the location        choosing it brings its cameras to the windows that show them; a
                         camera in no window of that multiview is said
  3. the switcher        an operator who changes the multiview changes the tracker's
                         windows with it; its second multiview can be the picture
  4. by hand             any window to any camera, 1 to 20; from then on neither the
                         switcher nor another location changes it, nor a reload; "From the
                         hub" gives it back
  5. a hub's restart     with the switcher not heard yet, and with the hub's page opened
                         anew: every window stays where it was
  6. the usual picture   a switcher that has not said, or none at all: inputs 1 to 8 are
                         the two rows along the bottom
  7. what is kept        damaged, it stops neither page
  8. the Speed           each camera's own, set by its lens, the picture it records or a hand on
                         its slider, which never moves under a finger; Auto; what is kept; only
                         where a mount can be moved
  9. the mounts          somebody in the picture, and what leaves the hub's page for the mount:
                         the jogs of the PC app's law for that lens; moved by anybody else, or
                         turned and turned without getting there, the person is let go, and why
                         is said.  Here the picture, the detector and the clock are played too

tools/wkpages.swift does the rendering (macOS: swiftc and WebKit); skips cleanly without.
Run directly, or via tools/run_tests.sh with the rest.
"""
import functools
import http.server
import json
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

REPO = pathlib.Path(__file__).resolve().parent.parent
if sys.platform != "darwin" or not shutil.which("swiftc"):
    print("swiftc and WebKit not here (macOS only): skipping the tracker's windows.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

sys.path.insert(0, str(REPO / "pc_app"))
from comms import locations as L, on_air as A  # noqa: E402
from comms.protocol import HUB_SENTINEL, Cmd, build_packet  # noqa: E402
from cv import follow_law as law  # noqa: E402

HALL_IP, FOYER_IP = "192.168.10.240", "192.168.10.241"
HALL_CAMS, HALL_INPUTS = (1, 2, 3, 4, 5), (3, 1, 4, 5, 12)
FOYER_CAMS, FOYER_INPUTS = (6, 17, 0, 8, 0), (1, 2, 0, 7, 0)


def place(which, there, cams, inputs, name, ip="", state=L.SWITCHER_NONE, saved=1):
    p = (bytes([which, there, saved, state, A.NOBODY, 0]) + bytes(map(int, (ip or "0.0.0.0").split(".")))
         + bytes(cams) + struct.pack(">5H", *inputs) + name.encode())
    assert L.decode(p).cams == tuple(cams)
    return list(build_packet(HUB_SENTINEL, Cmd.LOCATION, p))


def view(which, v, of, layout, shows):
    return list(build_packet(HUB_SENTINEL, Cmd.MULTIVIEW, bytes([which, v, of, layout]) + struct.pack(">16H", *shows)))


hall = lambda there=3, state=L.CONNECTED: place(0, there, HALL_CAMS, HALL_INPUTS, "Concert hall", HALL_IP, state)
foyer = lambda there=3, state=L.CALLING: place(1, there, FOYER_CAMS, FOYER_INPUTS, "Foyer", FOYER_IP, state)
# Multiviews: how the picture is divided, and the input in each field, four to a row.
USUAL = (0x0C, (0,) * 8 + tuple(range(1, 9)))
FIRST = (0x0C, (10011, 0, 10010, 0) + (0,) * 4 + (1, 2, 3, 4, 5, 6, 7, 8))          # preview, program, two rows
MOVED = (0x0C, (10011, 0, 10010, 0) + (0,) * 4 + (1, 2, 12, 4, 5, 6, 7, 3))         # ... camera 5 in, camera 1 last
SIXTEEN = (0x0F, tuple(range(1, 17)))
LARGE = (0x09, (1, 2, 3, 0, 4, 5, 0, 0, 12, 0, 12, 3, 0, 0, 6, 7))                  # 3 and 12 large and small: large counts
both = lambda first, second: [view(0, 0, 2, *first), view(0, 1, 2, *second)]
HUB = {
    "old": [], "new": [place(0, 1, HALL_CAMS, (1, 2, 3, 4, 5), "", saved=0)],
    "two": [hall(), foyer()], "two, calling": [hall(state=L.CALLING), foyer()],
    "one": [place(0, 1, HALL_CAMS, HALL_INPUTS, "Concert hall")],
    "none": [], "first": both(FIRST, SIXTEEN), "moved": both(MOVED, SIXTEEN), "large": both(LARGE, SIXTEEN),
}


def camera(m, category, parameter, *values):
    """A camera's report, as its mount passes it on: Blackmagic's own bytes, int16s."""
    d = struct.pack(f"<{len(values)}h", *values)
    return list(build_packet(m, Cmd.CAM_STATUS, bytes([255, 4 + len(d), 0, 0, category, parameter, 2, 0]) + d))


lens = lambda m, mm: camera(m, 0, 7, mm)
takes = lambda m, w, h, crop=False: camera(m, 1, 9, 50, 50, w, h, 0x10 if crop else 0)
FOUR = ((1, 1), (10, 5), (20, 10), (30, 15))                 # a mount's speeds; its dial is on the slowest
heard = lambda m: [list(build_packet(m, Cmd.STATUS, bytes([0, 0x10, 1, 3, 0, 7, 0, 1, 0xFF, 0xFF, 0]))),
                   list(build_packet(m, Cmd.CONFIG_REPORT, b"\0" + b"".join(struct.pack(">2I", *f) for f in FOUR)))]
HUB |= {"heard": heard(1) + heard(3), "25 UHD": [lens(1, 25), takes(1, 3840, 2160)], "40": [lens(1, 40)],
        "40 crop": [lens(1, 40), takes(1, 1920, 1080, True)], "12": [lens(1, 12)],
        "e-stop": [list(build_packet(1, Cmd.MC_RELEASED, bytes([6, 1, 0, 0])))]}

# Before the hub's page's own script: a hub behind its WebSocket, which says what
# `hub` holds, and says the multiviews again when the test changes them.
STUB = """<script>
const HUB = %s;
const hub = { locations: 'two', views: 'none', up: true, asked: [], sent: [] };
const breathe = () => new Promise(r => { const c = new MessageChannel(); c.port1.onmessage = r; c.port2.postMessage(0); });
window.WebSocket = class {
  constructor() { this.readyState = 0; this.bufferedAmount = 0; hub.ws = this;
                  breathe().then(() => { if (hub.up) { this.readyState = 1; this.onopen(); } else this.close(); }); }
  say(list) { for (const p of list) this.onmessage({ data: new Uint8Array(p).buffer }); }
  send(b) {
    if (b[6] !== 0xB9) { hub.sent.push([performance.now(), ...b]); return; }
    hub.asked.push(Array.from(b.slice(7, -2)));
    breathe().then(() => this.readyState === 1 && this.say(b[7] === 4 ? (b[8] === 0 ? HUB[hub.views] : []) : HUB[hub.locations]));
  }
  close() { this.readyState = 3; this.onclose(); }
};
</script>
""" % json.dumps(HUB)

# For the run in which a mount moves: a clock that only the test turns, for both pages...
CLOCK = """<script>
window.clock = window.opener ? window.opener.clock : { t: 5000 };
performance.now = () => clock.t;
Date.now = () => 1.8e12 + clock.t;
window.__due = [];
window.setTimeout = (f, ms = 0) => { __due.push([f, ms, clock.t + ms]); return __due.at(-1); };
window.clearTimeout = d => { __due = __due.filter(x => x !== d); };
</script>
"""
# ... and for the tracker a camera whose picture is always there, seen by a detector that finds
# whoever the test has put into each window (its room(), below).
CAMERA = """<script>
{ const wall = Object.assign(document.createElement('canvas'), { width: 1920, height: 1080, close() {} });
  const track = { label: 'Capture', readyState: 'live', muted: false, stop() {}, addEventListener() {}, getSettings: () => ({ deviceId: 'x' }) };
  const stream = { getTracks: () => [track], getVideoTracks: () => [track] };
  const V = HTMLMediaElement.prototype;
  V.play = async () => {};
  window.createImageBitmap = async () => wall;
  for (const [o, k, v] of [[window, 'isSecureContext', true], [document, 'visibilityState', 'visible'], [V, 'readyState', 4],
      [V, 'srcObject', null], [HTMLVideoElement.prototype, 'videoWidth', 1920],
      [navigator, 'mediaDevices', { getUserMedia: async () => stream, addEventListener() {},
                                    enumerateDevices: async () => [{ kind: 'videoinput', label: 'Capture', deviceId: 'x' }] }]])
    Object.defineProperty(o, k, { get: () => v, set() {}, configurable: true }); }
</script>
"""
DETECTOR = """
export const MODELS = {}, DEFAULT_MODEL = 'played';
export class Detector {
  static async create() { return new Detector(); }
  name = 'played'; backend = 'webgpu'; same = []; session = { release: async () => {} };
  async detect(frame, rects) { return rects.map(r => window.opener.room(r)); }
}
"""

SCRIPT = r"""
const $ = id => document.getElementById(id), KEPT = 'pts.multicam.settings';
let trk = null;
{ const was = window.open; window.open = (...a) => (trk = was.apply(window, a)); }
const T = id => trk.document.getElementById(id);
const $T = s => Array.from(trk.document.querySelectorAll(s));
// Turn both pages' clocks: hellos, answers, ticks, and everything they set off.
const turn = async () => {
  for (let k = 0; k < 3; k++) {
    for (const w of [window, trk]) if (w) for (const [f, ms] of w.__timers) if (ms <= 500) f();
    for (let i = 0; i < 8; i++) await breathe();
  }
};
const nap = () => fetch('/nap');
const loaded = async w => { while (!w.document || w.document.readyState !== 'complete' || !w.__timers?.length || !w.document.querySelector('#grid .cam')) await nap(); };
const settings = () => { const s = JSON.parse(localStorage.getItem(KEPT)); return s && { split: s.split, cameras: s.cameras, by_hand: s.by_hand, view: s.view }; };
const now = () => (window.__at = Object.keys(out).pop(), {
  ...settings(), says: T('from-says').textContent, pressed: $T('#from-row button').filter(b => b.offsetWidth && b.getAttribute('aria-pressed') === 'true').map(b => b.textContent),
  views: T('view-row').hidden ? 0 : T('view-row').querySelectorAll('button').length, toast: T('toast').textContent,
  map: $T('#cam-map label').map(l => l.textContent.replace(/(Not tracked|Window \d+).*/, '')), tiles: $T('#grid .cam').map(e => e.textContent),
  hub: { asks: !$('loc').hidden && $('loc').value === '', shown: !$('where').hidden, where: $('where-says').textContent,
         mounts: Array.from(document.querySelectorAll('#mounts .cam')).map(e => e.textContent) },
});
const choose = async no => { $('loc').value = no; $('loc').dispatchEvent(new Event('change', { bubbles: true })); await turn(); };
const views = async name => { hub.views = name; hub.ws.say(HUB[name]); await turn(); };
const openTracker = async (at = '/multicam/') => { $('addr').value = location.origin + at; $('open').click(); await loaded(trk); T('layout-btn').click(); await turn(); };
const press = async el => { el.click(); await turn(); };
const click = async (x, y) => {       // on the multiview, in fractions of the picture
  const r = T('mv').getBoundingClientRect();
  T('mv').dispatchEvent(new trk.MouseEvent('click', { clientX: r.left + r.width * x, clientY: r.top + r.height * y, bubbles: true }));
  await turn();
};
// Camera cam's tile: its row, and what it says.
const tile = cam => $T('#grid .tile').find(t => t.querySelector('.cam').textContent === 'PTS ' + cam);
const bar = cam => tile(cam).querySelector('.speed input'), auto = cam => tile(cam).querySelector('.speed button');
const speed = cam => { const r = tile(cam).querySelector('.speed'), q = s => r.querySelector(s);
  return { seen: r.offsetHeight > 0, bar: +bar(cam).value, says: q('output').textContent, shot: q('.shot').textContent, why: q('.shot').title,
           auto: auto(cam).disabled ? 'grey' : auto(cam).getAttribute('aria-pressed') === 'true' ? 'lit' : 'unlit',
           kept: JSON.parse(localStorage.getItem('pts.multicam.speeds')), lens: Array.from(document.querySelectorAll('#mounts tr')).map(r => r.children[2].textContent) }; };
const say = async name => { hub.ws.say(HUB[name]); await turn(); };
const pull = (cam, v, ...then) => { bar(cam).value = v; for (const e of ['input', ...then]) bar(cam).dispatchEvent(new trk.Event(e, { bubbles: true })); };
const out = {};
%s
out.errors = [window.__errors, trk ? trk.__errors : []];
return out;
"""

RUNS = {
    # A whole evening, from the first opening on.
    "evening": r"""
await openTracker(); out.untold = now();
await choose('0'); out.chosen = now();
await views('first'); out.first = now();
await views('moved'); out.moved = now();
await views('large'); out.large = now();
await views('first');
await press(T('view-row').querySelectorAll('button')[1]); out.second = now();
await click(.6, .9); out.window = $T('#assign strong, #assign button').map(e => e.textContent);
await press($T('#assign button').find(b => b.textContent === 'PTS 3')); out.hand = now();
await click(.1, .4);
{ const s = trk.document.querySelector('#assign select'); s.value = '20'; s.dispatchEvent(new trk.Event('change', { bubbles: true })); await turn(); }
out.twenty = now();
await views('moved'); await choose('1'); out.stays = now();
trk.eval("window.opener.postMessage({ pts: 'pts-multicam-link', v: 1, type: 'hello', armed: true, cams: { 20: { state: 'following' }, 6: { state: 'idle' } } }, '*')");
for (let i = 0; i < 8; i++) await breathe();
out.listed = Array.from(document.querySelectorAll('#mounts tr')).map(r => [r.firstChild.textContent, r.lastChild.textContent]);
trk.__timers.old = true; trk.location.reload(); while (!trk.__timers || trk.__timers.old) await nap();
await loaded(trk); T('layout-btn').click(); await turn(); out.reloaded = now();
await press(T('from-hub')); out.foyer = now();
await press(T('by-hand')); out.asItIs = now();
await press(T('from-hub')); await press($T('#quad button')[0]); out.quadrant = now();
""",
    # The hub restarts in the middle of a show: its switcher has not been heard yet.
    "restart": r"""
await openTracker(); await choose('0'); await views('moved'); out.before = now();
hub.views = 'none'; hub.locations = 'two, calling'; hub.up = false; hub.ws.close(); await turn(); out.gone = now();
hub.up = true; { const t = performance.now(); while (performance.now() - t < 1100) await nap(); }
await turn(); await turn(); out.back = now(); out.connected = $('hub').textContent;
out.kept = [localStorage.getItem('pts.location'), Object.keys(JSON.parse(localStorage.getItem('pts.multicam.views')))];
""",
    # The hub's page opened anew, by a browser that has seen it all before.
    "anew": r"""
await openTracker(); await turn(); out.opened = now(); out.asked = hub.asked;
""",
    "usual": "await openTracker(); out.usual = now();",
    "old": "await openTracker(); out.old = now();",
    "new": "await openTracker(); out.fresh = now();",
    # Each camera's Speed: its lens, a hand, a finger, Auto, and the page opened again.
    "speed": r"""
await openTracker(); await choose('0'); await views('first'); await say('heard'); out.none = [speed(1), speed(3)];
await say('25 UHD'); out.lens = [speed(1), speed(3)];
pull(1, 52); out.pulled = speed(1); pull(1, 52, 'change'); out.hand = speed(1);
await say('40'); out.zoomed = speed(1);
auto(1).click(); out.auto = speed(1);
bar(1).dispatchEvent(new trk.PointerEvent('pointerdown', { bubbles: true })); pull(1, 60);
await say('40 crop'); out.finger = speed(1);
bar(1).dispatchEvent(new trk.PointerEvent('pointerup', { bubbles: true })); await turn(); out.let_go = speed(1);
pull(3, 64, 'change'); await turn(); out.by_hand = speed(3);
trk.__timers.old = true; trk.location.reload(); while (!trk.__timers || trk.__timers.old) await nap();
await loaded(trk); await turn(); out.again = [speed(1), speed(3)];
""",
    # Somebody in camera 1's window, and what goes to its mount.
    "moves": r"""
let who = [];                          // in camera 1's window: heads, in shares of it from the target
const seen = {};
window.room = ([x, y, w, h]) => {
  if (Math.round(x / 480) !== 2 || Math.round(y / 270) !== 2) return [];
  seen.size = [w, h];
  return who.map(([dx, dy]) => { const p = [w * (.5 + dx), h * (seen.head + dy)]; return { box: [p[0] - 12, p[1] - 8, 24, 72], head: p, from: 'face' }; });
};
// So many seconds: each timer of both pages when it is due, and all it sets off.
const live = async secs => {
  for (const end = clock.t + 1000 * secs;;) {
    let next = null;
    for (const w of [window, trk]) for (const x of [...w.__timers, ...w.__due]) { x[2] ??= clock.t + x[1]; if (!next || x[2] < next[2]) next = x; }
    if (next[2] > end) { clock.t = end; return; }
    clock.t = Math.max(clock.t, next[2]);
    if ([window, trk].some(w => w.__timers.includes(next))) next[2] += next[1];
    else for (const w of [window, trk]) w.__due = w.__due.filter(x => x !== next);
    next[0]();
    for (let i = 0; i < 6; i++) await breathe();
  }
};
const look = () => ({ sent: hub.sent.splice(0), state: tile(1).querySelector('.state').textContent, move: tile(1).querySelector('.move').textContent,
                      badge: T('mode').textContent, toast: T('toast').textContent, speed: speed(1).says });
await openTracker('/people/multicam/'); await choose('0'); await views('first');
seen.head = JSON.parse(localStorage.getItem(KEPT)).head_height;
for (const n of ['heard', '25 UHD']) await say(n);
who = [[.2, .1]]; await live(1); out.unpicked = look();
tile(1).querySelector('[data-act="follow"]').click(); await live(1); out.off = look();
T('arm').click(); await live(1); out.wide = look();
await say('40 crop'); hub.sent.length = 0; await live(1); out.close = look();
pull(1, 100, 'change'); hub.sent.length = 0; await live(1); out.fast = look();
await say('e-stop'); await live(1); out.stopped = look(); await live(5); out.later = look();
for (const n of ['25 UHD', '12']) await say(n);
auto(1).click(); who = [[.42, 0]]; await live(1);
tile(1).querySelector('[data-act="follow"]').click(); await live(9); out.turning = look(); await live(8); out.astray = look();
out.size = seen.size;
""",
    "damaged": r"""
await openTracker(); out.damaged = now(); await choose('0'); await views('first'); out.then = now();
out.speeds = [1, 2, 3].map(c => speed(c).says);
""",
    # The tracker opened by itself, not from the hub's page.
    "alone": r"""
while (!document.querySelector('#grid .cam')) await nap();
out.rows = Array.from(document.querySelectorAll('#grid .speed')).map(e => e.offsetHeight);
""",
}
moved_kept = json.dumps({HALL_IP: [{"layout": MOVED[0], "shows": MOVED[1]}, {"layout": SIXTEEN[0], "shows": SIXTEEN[1]}]})
KEPT = {
    "anew": {"pts.location": '{"at":0,"cams":[1,2,3,4,5]}', "pts.multicam.views": moved_kept},
    "damaged": {"pts.location": '"x"', "pts.multicam.views": '{"%s": 5, "%s": [{"layout": 12, "shows": [1]}]}' % (HALL_IP, FOYER_IP),
                "pts.multicam.settings": '{"cameras": {"0": 99}}', "pts.multicam.speeds": '{"1": "x", "2": -5, "3": 900}'},
    "moves": {"pts.multicam.camera": '{"id":"x"}'},
}
LOCATIONS = {"anew": "two, calling", "usual": "one", "old": "old", "new": "new"}        # else both

m = re.search(r'R"rawhtml\((.*)\)rawhtml"', (REPO / "firmware/shared/multicam_link.h").read_text(), re.S)
assert m, "the page's raw string is not in multicam_link.h"


class Site(http.server.SimpleHTTPRequestHandler):
    """The tracker's folder, and /hub/<run>: the hub's page with the hub played behind it."""

    def do_GET(self):
        if self.path == "/nap":                                # the pages' own timers are slowed
            time.sleep(0.03)
            return self.send_error(404)
        if self.path.startswith("/multicam/vendor/"):
            return self.send_error(404)                     # the detector, 50 MB: not needed here
        kind, body = "text/html", None
        if self.path.startswith("/people/"):                    # the tracker, with somebody to see
            self.path = self.path[7:]
            if self.path == "/multicam/":
                body = (REPO / "docs/multicam/index.html").read_text().replace("<head>", "<head>" + CLOCK + CAMERA, 1)
            elif self.path == "/multicam/detect.js":
                kind, body = "text/javascript", DETECTOR
        elif self.path.startswith("/hub/"):
            run = self.path[5:]
            first = "".join(f"localStorage.setItem({json.dumps(k)}, {json.dumps(v)});" for k, v in KEPT.get(run, {}).items())
            first += f"hub.locations = {json.dumps(LOCATIONS.get(run, 'two'))};"
            body = m.group(1).replace("<head>", "<head>" + CLOCK * (run == "moves") + STUB + f"<script>{first}</script>", 1)
        if body is None:
            return super().do_GET()
        body = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 128                       # every page asks for ten files at once

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):     # a page that was closed meanwhile
            super().handle_error(request, client_address)


site = Server(("127.0.0.1", 0), functools.partial(Site, directory=str(REPO / "docs")))
threading.Thread(target=site.serve_forever, daemon=True).start()
tmp = pathlib.Path(tempfile.mkdtemp(prefix="wkwin-"))
pictures = pathlib.Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else None       # a folder: the last look of each run
try:
    r = subprocess.run(["swiftc", "-O", str(REPO / "tools/wkpages.swift"), "-o", str(tmp / "wkpages")], capture_output=True, text=True)
    assert r.returncode == 0, "wkpages.swift does not compile:\n" + r.stderr[-2000:]

    def run(name):
        last = f"\nawait shot({json.dumps(name)});" if pictures else ""
        (tmp / f"{name}.js").write_text(SCRIPT % (RUNS[name] + last))
        at = "multicam/" if name == "alone" else f"hub/{name}"
        p = subprocess.run([str(tmp / "wkpages"), f"http://127.0.0.1:{site.server_port}/{at}", str(tmp / f"{name}.js")]
                           + ([str(pictures)] if pictures else []), capture_output=True, text=True, timeout=60)
        assert p.returncode == 0, f"{name}: wkpages failed ({p.returncode}): {p.stderr.strip()[-1500:]}"
        got = json.loads(p.stdout.strip().splitlines()[-1])
        assert got.pop("errors") == [[], []], f"{name}: a page threw: {p.stdout[-600:]}"
        return got
    with ThreadPoolExecutor(max_workers=4) as ex:
        G = dict(zip(RUNS, ex.map(run, RUNS)))
finally:
    site.shutdown()
    shutil.rmtree(tmp, ignore_errors=True)


def windows(layout):
    """Every window of a picture divided so, numbered in reading order: (x, y, width, height) in fields."""
    ws = []
    for q in range(4):
        x, y = 2 * (q % 2), 2 * (q // 2)
        ws += [(x + i % 2, y + i // 2, 1, 1) for i in range(4)] if layout >> q & 1 else [(x, y, 2, 2)]
    return sorted(ws, key=lambda w: (w[1], w[0]))


def wanted(picture, cams, inputs):
    """{window: camera}: each camera where its input is seen, in the largest window there is."""
    layout, shows = picture
    ws, at = windows(layout), {}
    for cam, inp in zip(cams, inputs):
        seen = [i for i, (x, y, w, h) in enumerate(ws) if inp and shows[4 * y + x] == inp]
        if cam and seen:
            at[str(max(seen, key=lambda i: (ws[i][2], -i)))] = cam
    return {"split": [bool(layout >> q & 1) for q in range(4)], "cameras": at}


def there(d, picture, cams, inputs, what, by_hand=False, view=0):
    want = wanted(picture, cams, inputs)
    got = {k: d.get(k) for k in ("split", "cameras")}
    assert got == want, f"{what}: the tracker has {got}, the picture shows {want}"
    assert (d["by_hand"], d["view"]) == (by_hand, view), f"{what}: by hand {d['by_hand']}, multiview {d['view'] + 1}"
    assert d["tiles"] == [f"PTS {c}" for c in sorted(want["cameras"].values())], f"{what}: the tiles are {d['tiles']}"


HALL, FOYER = (HALL_CAMS, HALL_INPUTS), (FOYER_CAMS, FOYER_INPUTS)
OWN = {"2": 1, "3": 2, "4": 3, "5": 4, "6": 5}
E = G["evening"]
print("1. until somebody has said:")
d = E["untold"]
assert d.get("cameras") in (None, OWN) and d["tiles"] == [f"PTS {c}" for c in range(1, 6)] and d["hub"]["asks"] and d["hub"]["shown"], d
assert d["says"].startswith("The hub has not said where the cameras are") and d["views"] == 0 and d["pressed"] == ["From the hub"], d
d = G["old"]["old"]
assert d["tiles"] == [f"PTS {c}" for c in range(1, 6)] and not d["hub"]["shown"] and d["says"].startswith("The hub has not said"), d
d = G["new"]["fresh"]
assert d["tiles"] == [f"PTS {c}" for c in range(1, 6)] and d.get("cameras") in (None, OWN) and "Nobody has said yet" in d["hub"]["where"], d
print("   two locations and none chosen, an older hub, a hub nobody has set up: the page's own\n"
      "   windows count, and it says what is missing   OK")

print("\n2. the location:")
there(E["first"], FIRST, *HALL, "the hall")
d = E["first"]
assert d["says"] == "Concert hall: as its switcher shows them. PTS 5: in no window of this multiview." and d["views"] == 2, d["says"]
assert d["pressed"] == ["From the hub", "1"] and d["toast"] == "Windows from the hub: Concert hall", (d["pressed"], d["toast"])
assert d["map"] == [f"PTS {c}" for c in HALL_CAMS] and d["hub"]["mounts"] == d["map"] and not d["hub"]["asks"], (d["map"], d["hub"])
print("   each camera in the window that shows its input; the one in no window said   OK")

print("\n3. the switcher's multiview changes:")
there(E["moved"], MOVED, *HALL, "two windows changed at the switcher")
assert E["moved"]["says"] == "Concert hall: as its switcher shows them.", E["moved"]["says"]
there(E["large"], LARGE, *HALL, "two large windows at opposite corners")
there(E["second"], SIXTEEN, *HALL, "its second multiview", view=1)
assert E["second"]["pressed"] == ["From the hub", "2"], E["second"]["pressed"]
print("   the tracker's windows with it, a large window before a small one; the second\n"
      "   multiview when that is the picture   OK")

print("\n4. by hand:")
assert E["window"] == ["Window 15 (small):", "Not tracked"] + [f"PTS {c}" for c in HALL_CAMS], E["window"]
hand = wanted(SIXTEEN, *HALL)
hand["cameras"] = {w: c for w, c in hand["cameras"].items() if c != 3} | {"14": 3}
got = {k: E["hand"][k] for k in ("split", "cameras")}
assert got == hand and E["hand"]["by_hand"] and E["hand"]["pressed"] == ["By hand"] and E["hand"]["views"] == 0, E["hand"]
hand["cameras"]["4"] = 20                                  # the window PTS 4 had
for k in ("twenty", "stays", "reloaded"):
    d = E[k]
    assert {"split": d["split"], "cameras": d["cameras"]} == hand and d["by_hand"], f"{k}: {d['cameras']}, wanted {hand['cameras']}"
    assert d["says"].startswith("Set by hand") and d["pressed"] == ["By hand"], d
assert E["stays"]["hub"]["mounts"] == ["PTS 6", "PTS 17", "PTS 8"], E["stays"]["hub"]["mounts"]
assert E["listed"] == [["PTS 6", "idle"], ["PTS 17", "—"], ["PTS 8", "—"], ["PTS 20", "following"]], \
    f"the hub's page lists the location's mounts, and any other the tracker is busy with: {E['listed']}"
there(E["foyer"], USUAL, *FOYER, "from the hub again, now in the foyer", view=1)
assert E["stays"]["map"] == [f"PTS {c}" for c in (6, 17, 8, 1, 2, 3, 5, 20)], f"the cameras here first, then the others set: {E['stays']['map']}"
assert E["foyer"]["map"] == ["PTS 6", "PTS 17", "PTS 8"], E["foyer"]["map"]
assert E["foyer"]["says"] == ("Foyer: its switcher has not said what it shows, so inputs 1 to 8 count as the two rows "
                              "along the bottom."), E["foyer"]["says"]
there(E["asItIs"], USUAL, *FOYER, "by hand, starting from what is there", by_hand=True, view=1)
q = E["quadrant"]
assert q["split"] == [True, False, True, True] and sorted(q["cameras"].values()) == [6, 8, 17] and q["by_hand"], q
print("   any window, any camera from 1 to 20; neither the switcher, nor another location, nor a\n"
      "   reload changes it; From the hub does   OK")

print("\n5. a hub that restarts:")
R = G["restart"]
there(R["before"], MOVED, *HALL, "before")
for k in ("gone", "back"):
    there(R[k], MOVED, *HALL, f"the hub {k}")
assert R["connected"] == "Hub connected" and R["kept"] == ['{"at":0,"cams":[1,2,3,4,5]}', [HALL_IP]], (R["connected"], R["kept"])
there(G["anew"]["opened"], MOVED, *HALL, "the hub's page opened anew, its switcher not heard yet")
assert [0] in G["anew"]["asked"] and [4, 0] in G["anew"]["asked"], f"it asks for the locations and the multiviews: {G['anew']['asked']}"
print("   nothing moves while its switcher has not been heard, nor when the page is opened anew   OK")

print("\n6. the usual picture:")
d = G["usual"]["usual"]
there(d, USUAL, *HALL, "one location without a switcher")
assert d["cameras"] == {"4": 1, "2": 2, "5": 3, "6": 4} and "PTS 5: in no window" in d["says"] and not d["hub"]["asks"], d
print("   camera 1 on input 3: the third window of the upper of the two rows   OK")

print("\n7. what the browser kept, damaged:")
D = G["damaged"]
assert D["damaged"]["hub"]["asks"] and D["damaged"]["tiles"] == [f"PTS {c}" for c in range(1, 6)], D["damaged"]
there(D["then"], FIRST, *HALL, "after a damaged start")
assert D["speeds"] == ["20", "20", "100"], f"a Speed that is none, one below nothing, one past the end: {D['speeds']}"
print("   both pages open, and go on as if new   OK")

print("\n8. the Speed:")
V = G["speed"]
UHD, CROP = (3840, 2160, False), (1920, 1080, True)


def row(got, follow, what, bar=None):
    want = {"seen": True, "bar": round(follow.speed) if bar is None else bar, "says": str(round(follow.speed)),
            "shot": follow.shot or follow.why, "why": follow.why,
            "auto": "grey" if follow.half is None else "lit" if follow.automatic else "unlit"}
    got = {k: got[k] for k in want}
    assert got == want, f"{what}: the row has {got}, wanted {want}"


one, three = law.FollowSpeed(), law.FollowSpeed()
unknown = ["not known"] * 5
row(V["none"][0], one, "nothing said of a lens")
assert V["none"][0]["lens"] == unknown and V["none"][0]["kept"] is None, V["none"][0]
one.see(25, UHD)
row(V["lens"][0], one, "camera 1 at 25 mm")
row(V["lens"][1], three, "camera 3, of which nothing was said")
assert V["lens"][0]["lens"] == ["25 mm, 3840×2160"] + unknown[1:], f"the hub's page: {V['lens'][0]['lens']}"
one.set(52)
row(V["pulled"], one, "the slider pulled")
row(V["hand"], one, "a hand on the lens's speed")
assert V["hand"]["kept"] == {}, f"a hand on the lens's speed is for this visit: {V['hand']['kept']}"
one.see(40, UHD)
row(V["zoomed"], one, "zoomed in since")
one.trim = 1.0
row(V["auto"], one, "Auto")
one.set(60)
one.see(40, CROP)
row(V["finger"], one, "zoomed under a finger", bar=60)
assert V["finger"]["lens"][0] == "40 mm, 1920×1080 crop", V["finger"]["lens"]
row(V["let_go"], one, "the finger gone")
three.set(64)
row(V["by_hand"], three, "camera 3 set by hand")
assert V["by_hand"]["kept"] == {"3": 64}, V["by_hand"]["kept"]
one.trim = 1.0
row(V["again"][0], one, "opened again: the lens")
row(V["again"][1], three, "opened again: set by hand")
assert G["alone"]["rows"] == [0] * 5, f"no Speed where no mount can be moved: {G['alone']['rows']}"
print("   from the lens and the picture it records, from a hand, or both; the slider stays where a\n"
      "   finger has it; one set by hand is there again next time; not on a page that only watches   OK")

print("\n9. the mounts:")
M = G["moves"]
W, H = M["size"]


def sent(name):
    """What went to the hub for the tracker: (seconds, command, camera, jog and speed preset)."""
    out = []
    for t, *b in M[name]["sent"]:
        if b[6] in (Cmd.MC_TAKE, Cmd.MC_LET_GO, Cmd.MC_JOG):
            out.append((t / 1000, b[6], b[3], struct.unpack(">hhB", bytes(b[7:12])) if b[6] == Cmd.MC_JOG else None))
    return out


def law_says(follow, x=0.2, y=0.1):
    v = [law.axis_speed(e, W, follow.speed, follow.view, *FOUR[3]) for e in (x * W, y * H)]
    return law.jog_at(v[0], FOUR[3][0]), -law.jog_at(v[1], FOUR[3][0]), 4


assert not sent("unpicked") and M["unpicked"]["state"] == "Not following", M["unpicked"]
d = M["off"]
assert not sent("off") and (d["state"], d["move"], d["badge"]) == ("Following", "Would pan right, tilt down", "Linked · mounts still"), d
d, got = M["wide"], sent("wide")
assert (d["move"], d["badge"], d["speed"]) == ("Moving pan right, tilt down", "Moving mounts", "39"), d
assert got[0][1:] == (Cmd.MC_TAKE, 1, None) and all(g[1:3] == (Cmd.MC_JOG, 1) for g in got[1:]), got[:4]
f = law.FollowSpeed()
f.see(25, UHD)
wide = law_says(f)
assert len(got) > 8 and {g[3] for g in got[1:]} == {wide}, f"at 25 mm: {set(g[3] for g in got[1:])}, the law says {wide}"
f.see(40, CROP)
close = law_says(f)
assert {g[3] for g in sent("close")} == {close} and M["close"]["speed"] == "13", f"at 40 mm, 1080: {sent('close')[:3]}, the law says {close}"
f.set(100)
fast = law_says(f)
assert {g[3] for g in sent("fast")} == {fast} and 0 < close[0] < fast[0] < wide[0] < 1000, f"by hand: {sent('fast')[:3]}, the law says {fast}"
d = M["stopped"]
assert (d["state"], d["move"], d["toast"]) == ("Released", "E-STOP from the web app", "PTS 1 released: E-STOP from the web app"), d
assert not sent("stopped") and not sent("later"), f"after an E-STOP: {sent('stopped') + sent('later')}"
f.trim = 1.0
f.see(12, UHD)
side = law_says(f, 0.42, 0)
d, got = M["turning"], sent("turning")
assert (d["state"], d["move"]) == ("Following", "Moving pan right") and got[0][1:] == (Cmd.MC_TAKE, 1, None) \
    and {g[3] for g in got[1:]} == {side}, f"picked again, at 12 mm: {d}, {got[:3]}, the law says {side}"
d, got, far = M["astray"], sent("astray"), "turned and turned: is this another camera’s window?"
assert (d["state"], d["move"]) == ("Released", far), (d["state"], d["move"])
gentle = [g[3][:2] for g in got if g[1] == Cmd.MC_JOG and g[3] != side]
assert got[-1][1:] == (Cmd.MC_LET_GO, 1, None) and gentle[-1] == (0, 0) and len(gentle) > 5 \
    and all(max(map(abs, g)) <= 1 for g in gentle), f"brought to rest, then let go: {gentle}, {got[-1]}"
print("   the hub is asked for the camera, then the PC app's jogs for that lens and picture, slower\n"
      "   the closer the shot; an E-STOP elsewhere, or a camera that never gets there, and nothing more   OK")

print("\nALL CHECKS PASSED")
