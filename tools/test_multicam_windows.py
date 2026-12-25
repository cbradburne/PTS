"""The multicam tracker takes its windows from the hub, until somebody assigns them by hand.

Which input of the switcher each camera is on is said once, for the on-air borders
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

# Before the hub's page's own script: a hub behind its WebSocket, which says what
# `hub` holds, and says the multiviews again when the test changes them.
STUB = """<script>
const HUB = %s;
const hub = { locations: 'two', views: 'none', up: true, asked: [] };
const breathe = () => new Promise(r => { const c = new MessageChannel(); c.port1.onmessage = r; c.port2.postMessage(0); });
window.WebSocket = class {
  constructor() { this.readyState = 0; this.bufferedAmount = 0; hub.ws = this;
                  breathe().then(() => { if (hub.up) { this.readyState = 1; this.onopen(); } else this.close(); }); }
  say(list) { for (const p of list) this.onmessage({ data: new Uint8Array(p).buffer }); }
  send(b) {
    if (b[6] !== 0xB9) return;
    hub.asked.push(Array.from(b.slice(7, -2)));
    breathe().then(() => this.readyState === 1 && this.say(b[7] === 4 ? (b[8] === 0 ? HUB[hub.views] : []) : HUB[hub.locations]));
  }
  close() { this.readyState = 3; this.onclose(); }
};
</script>
""" % json.dumps(HUB)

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
const openTracker = async () => { $('addr').value = location.origin + '/multicam/'; $('open').click(); await loaded(trk); T('layout-btn').click(); await turn(); };
const press = async el => { el.click(); await turn(); };
const click = async (x, y) => {       // on the multiview, in fractions of the picture
  const r = T('mv').getBoundingClientRect();
  T('mv').dispatchEvent(new trk.MouseEvent('click', { clientX: r.left + r.width * x, clientY: r.top + r.height * y, bubbles: true }));
  await turn();
};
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
    "damaged": r"""
await openTracker(); out.damaged = now(); await choose('0'); await views('first'); out.then = now();
""",
}
moved_kept = json.dumps({HALL_IP: [{"layout": MOVED[0], "shows": MOVED[1]}, {"layout": SIXTEEN[0], "shows": SIXTEEN[1]}]})
KEPT = {
    "anew": {"pts.location": '{"at":0,"cams":[1,2,3,4,5]}', "pts.multicam.views": moved_kept},
    "damaged": {"pts.location": '"x"', "pts.multicam.views": '{"%s": 5, "%s": [{"layout": 12, "shows": [1]}]}' % (HALL_IP, FOYER_IP),
                "pts.multicam.settings": '{"cameras": {"0": 99}}'},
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
        if not self.path.startswith("/hub/"):
            return super().do_GET()
        run = self.path[5:]
        first = "".join(f"localStorage.setItem({json.dumps(k)}, {json.dumps(v)});" for k, v in KEPT.get(run, {}).items())
        first += f"hub.locations = {json.dumps(LOCATIONS.get(run, 'two'))};"
        body = m.group(1).replace("<head>", "<head>" + STUB + f"<script>{first}</script>", 1).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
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
        p = subprocess.run([str(tmp / "wkpages"), f"http://127.0.0.1:{site.server_port}/hub/{name}", str(tmp / f"{name}.js")]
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
print("   both pages open, and go on as if new   OK")

print("\nALL CHECKS PASSED")
