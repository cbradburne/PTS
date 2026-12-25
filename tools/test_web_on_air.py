"""The red (on air) and green (on preview) borders in the web app.

The real page, EXTRACTED FROM web_app.h, run in WebKit and fed what a hub sends, byte for
byte as firmware/shared/on_air.h lays it out (tools/test_on_air.py holds the hub to that).
Their settings are part of a location: tools/test_web_locations.py.

  1. everything that stands for a camera shows that camera's mark and no other: the
     camera buttons of all four bars, the rows of the Extended view, the rows and the
     picker of the Camera page; a camera on air and on preview at once is on air; one
     that is not shown here has its mark at once when it is;
  2. a phone's screen has a frame round it for the camera it moves, in every phone view
     and over the Move popup, not in the Extended view, not over the Camera sheet, and
     it takes no taps;
  3. nobody says, nothing heard for 15 s, no connection: no borders;
  4. where they land: nothing moves when they come, a ring is not cut off and does not
     cover the next row;
  5. Config has the pages Cameras and Mounts, and the tab Mounts is gone.

tools/wkshot.swift does the rendering (macOS: swiftc and WebKit); skips cleanly without.
Run directly, or via tools/run_tests.sh with the rest.
"""
import json, pathlib, re, shutil, struct, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

REPO = pathlib.Path(__file__).resolve().parent.parent
WEB = (REPO / "firmware/shared/web_app.h").read_text()
if sys.platform != "darwin" or not shutil.which("swiftc"):
    print("swiftc and WebKit not here (macOS only): skipping the borders in the web app.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

sys.path.insert(0, str(REPO / "pc_app"))
from comms import locations as L, on_air as A  # noqa: E402
from comms.protocol import HUB_SENTINEL, Cmd, build_packet  # noqa: E402


def marks(who, program=(), preview=()):
    bits = lambda cams: sum(1 << (c - 1) for c in cams)
    return list(build_packet(HUB_SENTINEL, Cmd.ON_AIR, struct.pack(">BII", who, bits(program), bits(preview))))


def place(which, there, cams):
    p = bytes([which, there, 1, L.SWITCHER_NONE, A.OSC, 0]) + bytes(4) + bytes(cams) + bytes(10)
    assert L.decode(p).cams == cams
    return list(build_packet(HUB_SENTINEL, Cmd.LOCATION, p))


SAYS = {
    "3 red 2 green": marks(A.ATEM, [3], [2]), "both": marks(A.OSC, [4], [4, 1]), "nobody": marks(A.NOBODY, [3], [2]),
    "7 red": marks(A.ATEM, [7, 32], []), "none": marks(A.ATEM),
    "20 red 7 green": marks(A.ATEM | A.OSC, [20], [7]), "hall": place(0, 3, (1, 2, 3, 4, 5)), "foyer": place(1, 3, (20, 0, 7, 8, 0)),
}

# Before the page's own script: its timers are kept, so the test turns the clock.
HOOK = """<script>
window.__timers = [];
window.setInterval = (f, ms) => { window.__timers.push([f, ms]); return 0; };
let __skew = 0;
{ const now = Date.now; Date.now = () => now() + __skew; }
</script>
"""

COMMON = "const SAYS = " + json.dumps(SAYS) + r""";
const $ = id => document.getElementById(id);
const say = name => onPkt(new Uint8Array(SAYS[name]));
const later = ms => { __skew += ms; window.__timers.forEach(([f, every]) => { if (ms >= every) f(); }); };
const _sent = [];
WebSocket.OPEN = 1; WebSocket.CLOSING = 2;
ws = {readyState: 1, bufferedAmount: 0, send(b) { _sent.push(Array.from(new Uint8Array(b))); }};
setWsSt(true);
const sent = cmd => _sent.splice(0).filter(b => b[6] === cmd);
const markOf = el => (el.classList.contains('on-pgm') ? 2 : 0) + (el.classList.contains('on-pvw') ? 1 : 0);
const box = e => { const b = e.getBoundingClientRect(); return [b.left, b.top, b.right, b.bottom]; };
const ring = e => { const m = getComputedStyle(e).boxShadow.match(/rgb\((\d+), (\d+), (\d+)\).*?(\d+)px( inset)?$/);
                    return m ? {rgb: [+m[1], +m[2], +m[3]], w: +m[4], inset: !!m[5]} : null; };
const frame = () => { const f = $('air-frame'), c = getComputedStyle(f);
                      return {mark: markOf(f), shown: c.display !== 'none', color: c.borderTopColor,
                              w: parseFloat(c.borderTopWidth), box: box(f)}; };
const R = window.__results = {stepErrors: [], got: {}};
window.__measure = () => Object.assign({errors: window.__errors}, R);
function step(name, f) { try { R.got[name] = f(); } catch (e) { R.stepErrors.push(name + ': ' + e); } }
"""

# ---- a tablet: the Extended view
TABLET = COMMON + r"""
setExtView(true); showExtPage('positions'); sizeExtPosControls();
const everywhere = () => {
    const o = {};
    for (let c = 1; c <= 5; c++) o[c] = Array.from(document.querySelectorAll('[data-air="' + c + '"]')).map(markOf);
    o.odd = Array.from(document.querySelectorAll('.on-pgm, .on-pvw')).filter(e => !e.dataset.air).map(e => e.id);
    return o;
};
step('places', () => ['p-cam-bar', 'l-cam-bar', 'gc-cam-bar', 'ext-pos-cam-bar'].map(
        b => document.querySelectorAll('#' + b + ' .cam-btn[data-air]').length)
    .concat(['.ext-pos-row', '.camc-row', '#camc-pick button'].map(s => document.querySelectorAll(s + '[data-air]').length)));
step('quiet', everywhere);
const rowsNow = () => Array.from(document.querySelectorAll('.ext-pos-row')).map(box);
const btnsNow = () => Array.from(document.querySelectorAll('#ext-pos-cam-bar .cam-btn')).map(box);
const rowsBefore = rowsNow(), btnsBefore = btnsNow();
step('marked', () => { say('3 red 2 green'); return everywhere(); });
step('home', () => {
    const row = n => document.querySelectorAll('.ext-pos-row')[n - 1], btn = n => btnOf(n);
    const btnOf = n => document.querySelector('#ext-pos-cam-bar .cam-btn[data-cam="' + n + '"]');
    return {still: JSON.stringify([rowsBefore, btnsBefore]) === JSON.stringify([rowsNow(), btnsNow()]),
            rows: rowsNow(), rings: [1, 2, 3, 4, 5].map(n => ring(row(n))), area: box(document.querySelector('.ext-pos-grid-area')),
            btn: [ring(btn(1)), ring(btn(2)), ring(btn(3))], frame: frame(), vw: innerWidth, vh: innerHeight};
});
step('gc', () => { setExtGc(true); const o = {rows: rowsNow(), area: box(document.querySelector('.ext-pos-grid-area'))};
                   say('7 red'); setExtGc(false); sizeExtPosControls(); return o; });
step('camera page', () => {
    say('3 red 2 green'); showExtPage('camera');
    const rows = Array.from(document.querySelectorAll('.camc-row'));
    let clip = rows[0].parentElement;
    while (clip && getComputedStyle(clip).overflowX === 'visible' && getComputedStyle(clip).overflowY === 'visible') clip = clip.parentElement;
    const o = {rows: rows.map(box), rings: rows.map(ring), area: box(clip || document.documentElement)};
    camShowMode('adv');
    o.pick = Array.from(document.querySelectorAll('#camc-pick button')).map(ring);
    camShowMode('every');
    return o;
});
step('both', () => { say('both'); return everywhere(); });
step('other rigs cameras', () => { say('7 red'); return everywhere(); });
step('nobody', () => { say('3 red 2 green'); say('nobody'); return everywhere(); });
step('again', () => { say('3 red 2 green'); later(14000); const a = everywhere(); say('3 red 2 green'); later(14000); return [a, everywhere()]; });
step('old', () => { say('3 red 2 green'); later(15000); return everywhere(); });
step('lost', () => { say('3 red 2 green'); setWsSt(false); return everywhere(); });
setWsSt(true); _sent.length = 0;
const all = () => Object.fromEntries(Array.from(document.querySelectorAll('[data-air]')).map(e => [e.dataset.air, 0])
    .map(([c]) => [c, Array.from(document.querySelectorAll('[data-air="' + c + '"]')).map(markOf)]));
step('foyer', () => { say('hall'); say('foyer'); say('20 red 7 green'); const a = all(); chooseLoc(1); return [a, all()]; });
step('hall', () => { chooseLoc(0); return all(); });
_sent.length = 0;

// ---- Config
step('tabs', () => ({tabs: Array.from(document.querySelectorAll('.ext-tab')).map(t => t.dataset.page + ':' + t.textContent.trim()),
                     pages: Array.from(document.querySelectorAll('.ext-page')).map(p => p.id)}));
const shown = id => { const e = $(id), b = e.getBoundingClientRect(); return getComputedStyle(e).display !== 'none' && b.width > 0 && b.height > 0; };
const what = () => ({cams: shown('ext-config-cams'), mounts: shown('cfg-mounts'), on: document.querySelector('#cfg-pages .active').textContent});
const tab = page => document.querySelector('.ext-tab[data-page="' + page + '"]').click();
const sub = page => document.querySelector('#cfg-pages button[data-sub="' + page + '"]').click();
step('config', () => { tab('config'); return [what(), _sent.splice(0).map(b => b[6])]; });
step('mounts', () => { sub('mounts'); return [what(), _sent.splice(0).map(b => b[6])]; });
step('pairing on it', () => $('cfg-mounts').querySelectorAll('#ext-mnt-list .mnt-row').length);
step('back again', () => { tab('positions'); _sent.length = 0; later(2000); const quiet = sent(CMD_LOCATION).length;
                           tab('config'); return [what(), quiet, sent(CMD_LOCATION).length]; });
"""

# ---- a phone, both ways up: the frame round it
PHONE = COMMON + r"""
const view = () => ['portrait-view', 'landscape-view', 'gc-view', 'ext-view'].filter(v => $(v).classList.contains('show'));
const pick = cam => { _selectCam(cam); };
const _selectCam = cam => document.querySelector('.cam-btn[data-cam="' + cam + '"]').click();
// What a tap at the edges of the screen meets.
const edges = () => [[3, innerHeight / 2], [innerWidth - 3, innerHeight / 2], [innerWidth / 2, 2], [innerWidth / 2, innerHeight - 2]]
    .map(([x, y]) => { const e = document.elementFromPoint(x, y); return e ? e.id : null; });
const now = () => Object.assign({view: view(), edges: edges(), vw: innerWidth, vh: innerHeight}, frame());
step('nothing', now);
step('unmarked', () => { say('3 red 2 green'); pick(1); return now(); });
step('green', () => { pick(2); return now(); });
step('red', () => { pick(3); return now(); });
step('red by the hub', () => { pick(4); const a = now(); say('both'); return [a, now()]; });
step('sheet', () => { openCamSheet(); const a = now(); closeCamSheet(); return [a, now()]; });
step('gc', () => { setGcView(true); return now(); });
step('move', () => { openMove(); const z = +getComputedStyle($('move-sheet')).zIndex; const a = now(); closeMove(); setGcView(false); return [a, z, +getComputedStyle($('air-frame')).zIndex]; });
step('extended', () => { setExtView(true); const a = now(); setExtView(false); return [a, now()]; });
step('old', () => { later(15000); return now(); });
"""

pm = re.search(r'R"rawhtml\((.*)\)rawhtml"', WEB, re.S)
assert pm, "the page's raw string not found in web_app.h"
tmp = pathlib.Path(tempfile.mkdtemp(prefix="wkair-"))
RUNS = {"tablet": (1376, 1008, TABLET), "small tablet": (1133, 720, TABLET), "upright tablet": (820, 1156, TABLET),
        "phone": (390, 844, PHONE), "phone on its side": (844, 390, PHONE)}
try:
    (tmp / "webapp.html").write_text(HOOK + pm.group(1))
    r = subprocess.run(["swiftc", "-O", str(REPO / "tools/wkshot.swift"), "-o", str(tmp / "wkshot")], capture_output=True, text=True)
    assert r.returncode == 0, "wkshot.swift does not compile:\n" + r.stderr[-2000:]

    def run(name):
        w, h, js = RUNS[name]
        (tmp / f"{name}.js").write_text(js)
        rr = subprocess.run([str(tmp / "wkshot"), str(tmp / "webapp.html"), str(w), str(h), "-", str(tmp / f"{name}.js")],
                            capture_output=True, text=True, timeout=60)
        assert rr.returncode == 0, f"{name}: wkshot failed ({rr.returncode}): {rr.stderr.strip()}"
        got = json.loads(rr.stdout.strip().splitlines()[-1])
        assert not got["errors"] and not got["stepErrors"], f"{name}: the page threw: {got['errors']} {got['stepErrors']}"
        return got["got"]
    with ThreadPoolExecutor(max_workers=5) as ex:
        GOT = dict(zip(RUNS, ex.map(run, RUNS)))
finally:
    shutil.rmtree(tmp, ignore_errors=True)
T = GOT["tablet"]
RED, GREEN = [255, 26, 26], [0, 224, 90]
QUIET = {str(c): [0] * 7 for c in range(1, 6)} | {"odd": []}
only = lambda **m: QUIET | {c[1:]: [v] * 7 for c, v in m.items()}

# ---- 1.
print("1. every place that stands for a camera shows its mark, and no other's:")
assert T["places"] == [5] * 7, f"camera buttons (four bars), rows, camera rows, picker: {T['places']}"
assert T["quiet"] == QUIET, f"borders before anybody said anything: {T['quiet']}"
assert T["marked"] == only(_3=2, _2=1), f"camera 3 on air, camera 2 on preview: {T['marked']}"
assert T["both"] == only(_4=2, _1=1), f"camera 4 on air and on preview at once, camera 1 on preview: {T['both']}"
assert T["other rigs cameras"] == QUIET, f"cameras 7 and 32 on air: {T['other rigs cameras']}"
five = lambda **m: {str(c): [m.get(f"_{c}", 0)] * 7 for c in range(1, 6)}
a, b = T["foyer"]
assert a == five(), f"camera 20 on air, 7 on preview, at the foyer: borders in the hall: {a}"
assert b == {"20": [2] * 7, "7": [1] * 7, "8": [0] * 7}, f"over to the foyer, they are there at once: {b}"
assert T["hall"] == five(), f"and back: {T['hall']}"
print("   four camera bars, the rows, the camera page and its picker      OK")

# ---- 2.
print("\n2. the frame round a phone's screen:")
for name in ("phone", "phone on its side"):
    P, land = GOT[name], name != "phone"
    first = ["landscape-view" if land else "portrait-view"]
    for step in ("nothing", "unmarked"):
        assert not P[step]["shown"] and P[step]["mark"] == 0, f"{name}, {step}: a frame: {P[step]}"
    for step, mark, rgb, w in (("green", 1, GREEN, 5), ("red", 2, RED, 7)):
        f = P[step]
        assert f["shown"] and f["mark"] == mark and f["color"] == "rgb(%d, %d, %d)" % tuple(rgb) and f["w"] == w, f"{name}, {step}: {f}"
        assert f["box"] == [0, 0, f["vw"], f["vh"]] and f["view"] == first, f"{name}: the frame is not round the whole screen: {f}"
        assert "air-frame" not in f["edges"], f"{name}: the frame takes the taps at the edge of the screen: {f['edges']}"
    a, b = P["red by the hub"]
    assert not a["shown"] and b["mark"] == 2, f"{name}: camera 4 goes on air while it is the chosen one: {a['mark']} -> {b['mark']}"
    a, b = P["sheet"]
    assert not a["shown"] and b["shown"], f"{name}: over the Camera sheet, which shows all cameras: {a['shown']}, then {b['shown']}"
    assert P["gc"]["view"] == ["gc-view"] and P["gc"]["mark"] == 2 and P["gc"]["shown"], f"{name}, controller view: {P['gc']}"
    f, sheet, z = P["move"]
    assert f["shown"] and z > sheet and "air-frame" not in f["edges"], f"{name}: the Move popup ({sheet}) covers the frame ({z}): {f}"
    a, b = P["extended"]
    assert a["view"] == ["ext-view"] and not a["shown"] and b["shown"], f"{name}: the Extended view shows all cameras: {a['shown']}, then {b['shown']}"
    assert not P["old"]["shown"], f"{name}: a frame 15 s after the hub's last word"
    print(f"   {name}: red, green, none; every view; no taps lost".ljust(68) + "OK")

# ---- 3.
print("\n3. no borders when nobody knows:")
assert T["nobody"] == QUIET, f"nobody says any more: {T['nobody']}"
assert T["again"] == [only(_3=2, _2=1)] * 2, f"said again every so often, it stays: {T['again']}"
assert T["old"] == QUIET, f"15 s without a word: {T['old']}"
assert T["lost"] == QUIET, f"the connection lost: {T['lost']}"
print("   nobody, 15 s without a word, no connection                       OK")

# ---- 4.
print("\n4. where they land:")
for name in ("tablet", "small tablet", "upright tablet"):
    G = GOT[name]
    h = G["home"]
    assert h["still"], f"{name}: rows or buttons move when a border comes"
    assert not h["frame"]["shown"], f"{name}: a frame round the Extended view"
    assert [bool(x) for x in h["rings"]] == [False, True, True, False, False], f"{name}: rings: {h['rings']}"
    assert h["rings"][1]["rgb"] == GREEN and h["rings"][2]["rgb"] == RED and h["rings"][2]["w"] > h["rings"][1]["w"], f"{name}: {h['rings']}"
    assert h["btn"][0] is None and h["btn"][1]["rgb"] == GREEN and h["btn"][2]["rgb"] == RED and h["btn"][2]["inset"], f"{name}: buttons: {h['btn']}"
    # On air is the thicker one, and any row can be: room for it round every row, in
    # the plain Home page, with GC on, and on the Camera page.
    w = h["rings"][2]["w"]
    cam = G["camera page"]
    assert cam["rings"][2]["rgb"] == RED and cam["rings"][2]["w"] == w and cam["rings"][1]["rgb"] == GREEN and not cam["rings"][0], f"{name}: {cam['rings']}"
    assert [bool(x) for x in cam["pick"]] == [False, True, True, False, False], f"{name}: the picker: {cam['pick']}"
    for page, d in (("Home", h), ("Home with GC", G["gc"]), ("Camera", cam)):
        al, at, ar, ab = d["area"]
        for i, (l, t, r_, b) in enumerate(d["rows"]):
            assert l - w >= al and r_ + w <= ar and t - w >= at and b + w <= ab, \
                f"{name}, {page}: camera {i + 1}'s border is cut off: row {l, t, r_, b}, {w} px round it, shown {al, at, ar, ab}"
            assert i == 0 or t - w >= d["rows"][i - 1][3], f"{name}, {page}: camera {i + 1}'s border covers the row above it"
    print(f"   {name}: nothing moves, nothing cut off or covered".ljust(68) + "OK")

# ---- 5.
print("\n5. Config:")
assert T["tabs"]["tabs"] == ["positions:Home", "camera:Camera", "config:Config"], f"the tabs: {T['tabs']['tabs']}"
assert "ext-page-mounts" not in T["tabs"]["pages"], "the old Mounts page is still there"
(cams, asked), (mounts, asked2) = T["config"], T["mounts"]
assert cams == {"cams": True, "mounts": False, "on": "Cameras"}, f"Config starts with {cams}"
assert Cmd.LOCATION not in asked, "asked for the locations although nobody looks at them"
assert mounts == {"cams": False, "mounts": True, "on": "Mounts"}, f"Mounts: {mounts}"
assert Cmd.GET_MOUNT_TABLE in asked2 and Cmd.LOCATION in asked2, f"Mounts asks the hub for {[hex(c) for c in asked2]}"
assert T["pairing on it"] == 5, f"the pairing list on it: {T['pairing on it']}"
again, quiet, asks = T["back again"]
assert again["mounts"] and not quiet and asks, f"left and opened again: {again}, asked {quiet} times while away, {asks} on return"
print("   Cameras and Mounts; Mounts holds the pairing and the borders     OK")

print("\nALL CHECKS PASSED")
