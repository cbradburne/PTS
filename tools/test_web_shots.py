"""The web app's shots: white for stored, green for there, yellow for on its way.

Stored shots were red, on the PC app, the web app and the hub display alike, and red is also
what the frame of the camera on air is.  Changed on 2026-12-25 to a thin white border; red is
left to the camera on air.  The real page, EXTRACTED FROM web_app.h, run in WebKit and fed
mounts' reports byte for byte, in every view that has a grid:

  1. the white is the same on the PC app, the web app and the hub display;
  2. stored: thin and white; there: thick and green; empty: thin, and its number dim;
  3. on its way: thick, yellow and dark in turn, its name as bright as the others';
  4. a look-at camera's subjects and its two arrows, in the same colours;
  5. nothing in a grid is red, whichever camera is on air;
  6. a name stays where it is when a mount leaves the shot or gets there, and a cell keeps
     its size.

tools/wkshot.swift does the rendering (macOS: swiftc and WebKit); only 1. without.
Run directly, or via tools/run_tests.sh with the rest.
"""
import json, pathlib, re, shutil, struct, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

REPO = pathlib.Path(__file__).resolve().parent.parent
WEB = (REPO / "firmware/shared/web_app.h").read_text()

# ---- 1.
one = lambda pattern, text: re.search(pattern, text).group(1).upper()
WHITE = {"PC app": one(r'BORDER_STORED\s*=\s*"#(\w{6})"', (REPO / "pc_app/ui/widgets/position_grid.py").read_text()),
         "web app": one(r"--stored:\s*#(\w{6});", WEB),
         "hub display": one(r"#define C_BTN_BORDER_OCC\s+0x(\w{6})", (REPO / "firmware/esp32_display_p4/hub_display.cpp").read_text())}
print("1. one white on the three screens:")
assert len(set(WHITE.values())) == 1, f"a stored shot's border: {WHITE}"
print(f"   #{WHITE['web app']} on the PC app, the web app and the hub display".ljust(68) + "OK")

if sys.platform != "darwin" or not shutil.which("swiftc"):
    print("swiftc and WebKit not here (macOS only): skipping the page itself.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

sys.path.insert(0, str(REPO / "pc_app"))
from comms import on_air as A  # noqa: E402
from comms.protocol import HUB_SENTINEL, Cmd, MountState, build_packet  # noqa: E402

HAS_SLIDER, LOOK_AT_MODE, NONE = 0x10, 0x80, 0xFF
MOVING = int(MountState.MOVING_TO_POS)
bits = lambda *shots: sum(1 << (s - 1) for s in shots)


def report(cam, stored=(), there=(), to=None, looks_at=None, arrow=NONE):
    """A mount's STATUS.  to: the shot it is on its way to; looks_at: the subject it follows
    (0: none), for a look-at camera; arrow: 8 or 9, the end its slider is running to."""
    la = looks_at is not None
    return list(build_packet(cam, Cmd.STATUS, struct.pack(
        ">BBBBHHBBB", MOVING if to else 0, HAS_SLIDER | (LOOK_AT_MODE if la else 0), 2, 2, bits(*stored), bits(*there),
        to - 1 if to else arrow, looks_at - 1 if looks_at else NONE, 0)))


SAYS = {
    "1 at 3":      report(1, (1, 2, 3, 5), (3,)),        "1 at 2":  report(1, (1, 2, 3, 5), (2,)),
    "1 nowhere":   report(1, (1, 2, 3, 5)),              "1 to 2":  report(1, (1, 2, 3, 5), to=2),
    "2 to 7":      report(2, (1, 2, 6, 7), to=7),        "4 at 1":  report(4, (1, 9), (1,)),
    "3 at 2 and right": report(3, (1, 2, 3, 5), looks_at=2, arrow=9),
    "3 at 2, left end": report(3, (1, 2, 3, 5), (9,), looks_at=2),
    "3 at nobody": report(3, (1, 2, 3, 5), looks_at=0),
    "all on air":  list(build_packet(HUB_SENTINEL, Cmd.ON_AIR, struct.pack(">BII", A.ATEM, 0b11111, 0))),
}
NAMES = {1: {0: "Wide", 1: "Podium", 2: "Left stage", 4: "Conductor", 7: "Forgotten"}, 3: {0: "Lectern", 1: "Soloist"}}

# Before the page's own script: its timers are kept, so the test turns the clock.
HOOK = """<script>
window.__timers = [];
window.setInterval = (f, ms) => { window.__timers.push([f, ms]); return 0; };
</script>
"""

COMMON = "const SAYS = " + json.dumps(SAYS) + ", NAMES = " + json.dumps(NAMES) + r""";
const $ = id => document.getElementById(id);
const say = (...names) => names.forEach(n => onPkt(new Uint8Array(SAYS[n])));
const flash = () => window.__timers.forEach(([f, every]) => { if (every === 500) f(); });
WebSocket.OPEN = 1; WebSocket.CLOSING = 2;
ws = {readyState: 1, bufferedAmount: 0, send() {}};
setWsSt(true);
for (const c in NAMES) for (const s in NAMES[c]) saveLabel(+c, +s, NAMES[c][s]);
const rgb = c => (c.match(/[\d.]+/g) || []).map(Number);
const hex = c => rgb(c).slice(0, 3).map(v => v.toString(16).padStart(2, '0')).join('').toUpperCase();
const box = b => [b.left, b.top, b.right, b.bottom].map(v => Math.round(v * 100) / 100);
const look = e => {
    const c = getComputedStyle(e), r = document.createRange(); r.selectNodeContents(e);
    return {w: ['Top', 'Right', 'Bottom', 'Left'].map(s => parseFloat(c['border' + s + 'Width'])),
            c: ['Top', 'Right', 'Bottom', 'Left'].map(s => hex(c['border' + s + 'Color'])),
            says: e.textContent, ink: hex(c.color), all: [c.borderTopColor, c.backgroundColor, c.color, c.boxShadow, c.outlineColor].join(' '),
            box: box(e.getBoundingClientRect()), text: box(r.getBoundingClientRect())};
};
const VARS = Object.fromEntries(['--text', '--dim', '--border', '--surf2', '--yellow', '--green-lit', '--stored']
    .map(v => [v, getComputedStyle(document.documentElement).getPropertyValue(v).trim().replace('#', '')
                 .replace(/^(.)(.)(.)$/, '$1$1$2$2$3$3').toUpperCase()]));
const R = window.__results = {stepErrors: [], got: {vars: VARS}};
window.__measure = () => Object.assign({errors: window.__errors}, R);
function step(name, f) { try { R.got[name] = f(); } catch (e) { R.stepErrors.push(name + ': ' + e); } }
// Both halves of a flash, the yellow one first.
const both = f => { if (!_flashOn) flash(); const a = f(); flash(); const b = f(); flash(); return [a, b]; };
"""

SCRIPT = r"""
step('rest', () => { say('1 at 3', '2 to 7', '3 at 2, left end', '4 at 1'); return [1, 3, 4, 5].map(shots); });
step('2 to 7', () => both(() => shots(2)));
step('subjects', () => { say('3 at nobody'); const a = shots(3); say('3 at 2 and right'); return [a, both(() => shots(3))]; });
step('names', () => ['1 at 3', '1 at 2', '1 nowhere', '1 to 2'].map(n => { say(n); return shots(1); }));
step('on air', () => { say('1 at 3', '3 at 2, left end', 'all on air'); return [1, 2, 3, 4].map(shots); });
"""
TABLET = COMMON + r"""
setExtView(true); showExtPage('positions'); sizeExtPosControls();
const shots = cam => Array.from({length: 10}, (_, s) => look($('ext-pcell-' + cam + '-' + s)));
""" + SCRIPT
PHONE = COMMON + r"""
const grid = 'p-pos-grid';
const shots = cam => { selectCam(cam); return Array.from({length: 10}, (_, s) => look(document.querySelector('#' + grid + ' [data-slot="' + s + '"]'))); };
""" + SCRIPT
PAD = COMMON + r"""
setGcView(true);
const shots = cam => { selectCam(cam); return Array.from({length: 10}, (_, s) => look(document.querySelector('#gc-pos-grid [data-slot="' + s + '"]'))); };
""" + SCRIPT

pm = re.search(r'R"rawhtml\((.*)\)rawhtml"', WEB, re.S)
assert pm, "the page's raw string not found in web_app.h"
tmp = pathlib.Path(tempfile.mkdtemp(prefix="wkshots-"))
RUNS = {"Extended view, tablet": (1376, 1008, TABLET), "Extended view, small tablet": (1133, 720, TABLET),
        "phone": (390, 844, PHONE), "small phone": (320, 568, PHONE), "controller view": (844, 390, PAD)}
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

THIN, FULL = {}, {}
for name, G in GOT.items():
    THIN[name], FULL[name] = ((2, 4) if name.startswith("Extended") else (3, 6))


def row(name, shots):
    """W stored, G there, Y on its way, y the same between two flashes, - empty, . an arrow."""
    v, out = GOT[name]["vars"], ""
    for s in shots:
        assert len(set(s["w"])) == 1 and len(set(s["c"])) == 1, f"{name}: {s['says']!r} has a border of {s['w']} px in {s['c']}"
        w, c = s["w"][0], s["c"][0]
        arrow = s["says"] in "◀▶"
        out += {(THIN[name], v["--stored"]): "W", (FULL[name], v["--green-lit"]): "G", (FULL[name], v["--yellow"]): "Y",
                (FULL[name], v["--border" if arrow else "--surf2"]): "y",
                (THIN[name], v["--border"]): "." if arrow else "-"}.get((w, c), f"<{w} {c}>")
    return out


def ink(name, shots):
    v = GOT[name]["vars"]
    return "".join({v["--text"]: "B", v["--dim"]: "d"}.get(s["ink"], "?") for s in shots)


for name, G in GOT.items():
    assert G["vars"]["--stored"] == WHITE["web app"], f"{name}: the page's own white is {G['vars']['--stored']}"

print("\n2. stored, there and empty:")
for name, G in GOT.items():
    one_, three, four, five = G["rest"]
    assert row(name, one_) == "WWG-W-----", f"{name}: at 3, 1 2 3 5 stored: {row(name, one_)}"
    assert ink(name, one_) == "BBBdBddddd", f"{name}: the words of 1 2 3 5 bright, the rest dim: {ink(name, one_)}"
    assert [s["says"] for s in one_] == ["Wide", "Podium", "Left stage", "4", "Conductor", "6", "7", "8", "9", "10"], \
        f"{name}: {[s['says'] for s in one_]}"
    assert row(name, four) == "G-------W-", f"{name}: at 1, 1 and 9 stored: {row(name, four)}"
    assert row(name, five) == "-" * 10 and ink(name, five) == "d" * 10, f"{name}: never heard: {row(name, five)}"
    print(f"   {name}: white, green, dim".ljust(68) + "OK")

print("\n3. on its way:")
for name, G in GOT.items():
    on, off = G["2 to 7"]
    assert row(name, on) == "WW---WY---" and row(name, off) == "WW---Wy---", f"{name}: to 7: {row(name, on)}, then {row(name, off)}"
    assert ink(name, on) == ink(name, off) == "BBdddBBddd", f"{name}: the number of 7 goes dim: {ink(name, on)}, {ink(name, off)}"
print("   thick, yellow and dark in turn, and the word bright              OK")

print("\n4. a look-at camera:")
for name, G in GOT.items():
    left_end = G["rest"][1]
    nobody, (on, off) = G["subjects"]
    assert row(name, left_end) == "WGW-W---G.", f"{name}: following 2, the slider at the left end: {row(name, left_end)}"
    assert row(name, nobody) == "WWW-W---..", f"{name}: following nobody: {row(name, nobody)}"
    # The Extended view's arrow has its thin border back between two flashes.
    rest = "." if name.startswith("Extended") else "y"
    assert row(name, on) == "WGW-W---.Y" and row(name, off) == "WGW-W---." + rest, \
        f"{name}: the slider off to the right: {row(name, on)}, then {row(name, off)}"
    assert ink(name, nobody) == "BBBdBdddBB", f"{name}: the words of a look-at camera: {ink(name, nobody)}"
print("   subjects white, the one it follows green, the arrows as a shot   OK")

print("\n5. nothing in a grid is red:")
seen = n = 0
for name, G in GOT.items():
    for shots in G["rest"] + G["2 to 7"] + G["on air"] + [G["subjects"][0]] + G["subjects"][1] + G["names"]:
        for s in shots:
            seen += 1
            for r_, g, b, *a in (tuple(map(float, re.findall(r"[\d.]+", c))) for c in re.findall(r"rgba?\([^)]*\)", s["all"])):
                n += 1
                assert (a and a[0] == 0) or not (r_ > 90 and g < r_ / 2 and b < r_ / 2), f"{name}: {s['says']!r} is red somewhere: {s['all']}"
assert seen == 5 * 170 and n >= 4 * seen, f"{n} colours of {seen} shots looked at"
print("   borders, grounds, words and glows, with every camera on air      OK")

print("\n6. what stays where it is:")
for name, G in GOT.items():
    for k, says in ((1, "Podium"), (2, "Left stage"), (4, "Conductor")):
        states = [shots[k] for shots in G["names"]]
        assert {s["says"] for s in states} == {says}
        assert len({tuple(s["text"]) for s in states}) == 1, f"{name}: {says!r} moves: {[s['text'] for s in states]}"
        assert len({tuple(s["box"]) for s in states}) == 1, f"{name}: the cell of {says!r} moves: {[s['box'] for s in states]}"
    rows = [row(name, shots) for shots in G["names"]]
    assert rows[:3] == ["WWG-W-----", "WGW-W-----", "WWW-W-----"] and rows[3] in ("WYW-W-----", "WyW-W-----"), f"{name}: {rows}"
print("   names and cells, wherever the mount is                           OK")

print("\nALL CHECKS PASSED")
