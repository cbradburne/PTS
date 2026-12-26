"""The multicam tracker page (docs/multicam/): detection, the engine, and that
it talks to nothing but the hub's page that opened it.

The tracker is a web page that runs in the browser of the machine that has
the multiview (the Mac Studio, where nothing can be installed).  Its own
JavaScript is RUN IN NODE here, not transcribed.

WHAT THIS TEST IS PROTECTING.

  only the hub's page      the page's code fetches nothing but its own files:
                          no WebSocket, no hub address, no window opened, and
                          no other site's address in it; the one thing it
                          sends anything to is the window that opened it (the
                          hub's own page, link.js), and only link.js does
  the detector, bundled   the runtime and the models are in vendor/, each file
                          exactly the one its row in vendor/README.md names
                          (size, SHA-256, an exact version of its source); each
                          folder has its licence and is the one the page uses;
                          every file the runtime loads is there
  the head                the page finds the head by the PC tracker's own rule
                          (pc_app/cv/tracker.py head_from_keypoints), and the
                          shoulders and hips that lead a hidden one by its
                          body_from_keypoints, checked against those Python
                          functions on the same keypoints, with their numbers
                          read from their source
  packing                 windows of one size go two to a picture and come
                          back to their own window in their own pixels: a
                          person centred in the gap or the grey is dropped, a
                          weak one too, and boxes are cut at the window's edge;
                          one box per person, by the PC tracker's YOLO overlap
                          rule
  the engine              Preview and Program are never handed to the
                          detector; picks, Follow centre, Release and the
                          layout messages say what happened; a bad setting
                          changes nothing; a layout change mid-round throws
                          that round's people away instead of giving them to
                          the wrong windows, and lets go of the cameras whose
                          window is another one now, and of no other (the
                          switcher may change it in the middle of a show); each
                          frame is let go once the next one is shown
  a frozen picture        the detector says which windows show exactly what
                          they did the round before, to the last pixel; the
                          engine tells the followers, says so in its log and
                          refuses a pick there
  enough rounds           the engine says when there are too few a second to
                          steer a mount by: not for one hiccup, nor for a page
                          set to exactly the least, nor while it is hidden or
                          has no picture, and not flickering
  the page's wiring       the mounts are told what the page can see each time,
                          its picture changing lets every camera go, and the
                          badge has words for each reason nothing moves;
                          every element the script looks up is on the page,
                          every module it imports exists (nothing constructs
                          the page in a test otherwise)
  a copy of your own      the README lists every file a copy of the tracker
                          needs, vendor/ too, and nothing in the page names a
                          particular site, so a copy depends on nobody else's
  the offline copy        sw.js keeps every file of the page (checked against
                          the folder) and nothing else: whenever the site
                          answers, the page is what it serves now, kept whole;
                          when it does not (no internet, an error, too slow),
                          the newest whole copy opens, never part of one, and
                          a copy cut short is never opened; recordings, other
                          pages and other sites are left alone; the runtime
                          comes from the copy detect.js keeps; the page says
                          when it opened from a copy; the page keeps its
                          runtime and model and lets go of its own old ones
                          only, not another copy's on the same site.  sw.js
                          RUNS IN NODE too.

Skips the node half cleanly when node is absent — a missing tool, not a
failure.  Run directly, or via tools/run_tests.sh with the rest.
"""
import hashlib
import importlib.util
import json
import pathlib
import random
import re
import shutil
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
WEB = REPO / "docs" / "multicam"
sys.path.insert(0, str(REPO / "pc_app"))

JS = {p.name: p.read_text() for p in sorted(WEB.glob("*.js"))}
HTML = (WEB / "index.html").read_text()
assert {"app.js", "detect.js", "engine.js", "follow.js", "layout.js", "offline.js", "sw.js"} <= set(JS), sorted(JS)

# ---- 1. only the hub's page ------------------------------------------------------------
print("1. only the hub's page:")
FORBIDDEN = (r"\bWebSocket\b", r"\bEventSource\b", r"sendBeacon", r"XMLHttpRequest",
             r"RTCPeerConnection", r"navigator\.(serial|usb|hid|bluetooth)", r"\bwss?://",
             r"192\.168\.", r"\bwindow\.open\b", r"\bimportScripts\b", r"\bBroadcastChannel\b",
             r"\bMessageChannel\b", r"\bSharedWorker\b", r"\bwindow\.(parent|top|frames)\b")
for name, src in list(JS.items()) + [("index.html", HTML)]:
    for pat in FORBIDDEN:
        m = re.search(pat, src)
        assert not m, f"{name} has {m.group(0)!r}: the page talks to nothing but the hub's page that opened it"
# The one thing the page sends anything to: the window that opened it, and only
# through link.js (whose behaviour tools/test_multicam_link.py runs).
posts = [(n, line.strip()) for n, s in JS.items() for line in s.splitlines() if "postMessage" in line
         and not line.strip().startswith("//")]
assert posts == [("link.js", "this.opener.postMessage({ pts: PROTOCOL, v: VERSION, ...msg }, this.origin || '*');")], \
    f"postMessage only in link.js, only to the window that opened the page: {posts}"
openers = sorted({n for n, s in JS.items() if re.search(r"\bopener\b", s)})
assert openers == ["app.js", "link.js"], f"the opener is used by app.js (handing it to link.js) and link.js only: {openers}"
assert re.findall(r"\bwindow\.opener\b", JS["app.js"]) == ["window.opener"], "app.js hands window.opener to the Link, once"
listeners = [(n, l.strip()) for n, s in JS.items() for l in s.splitlines() if re.search(r"addEventListener\('message'", l)]
assert listeners == [("app.js", "window.addEventListener('message', ev => link.receive(ev));")], \
    f"messages go to link.receive, which checks who sent them: {listeners}"
# What fetches: the detector (its model, and keeping its runtime) and the
# offline copy (the page's own files, from its own folder; section 7).
fetchers = [n for n, s in JS.items() if re.search(r"\bfetch\s*\(", s)]
assert fetchers == ["detect.js", "sw.js"], f"fetch() outside the detector and the offline copy: {fetchers}"
cachers = [n for n, s in JS.items() if re.search(r"\bcaches\b", s)]
assert set(cachers) <= {"detect.js", "offline.js", "sw.js"}, \
    f"the browser's cache (which can fetch) used outside the detector and the offline copy: {cachers}"
# No other site's address, so whatever the page fetches is its own: the
# detector is in vendor/, beside it (2).
NAMES_ONLY = {"http://www.w3.org/2000/svg"}    # the favicon's SVG namespace: a name, never fetched
for name, src in list(JS.items()) + [("index.html", HTML)]:
    for url in re.findall(r"\b[a-z][\w+.-]*://[^\s'\"`)<>]+", src, re.I):
        assert url in NAMES_ONLY, f"{name} names {url}: the page must fetch nothing from another site"
    m = re.search(r"['\"`(]//[\w-]", src)
    assert not m, f"{name} has an address with no https: in front ({m.group(0)}…), which reaches another site"
regs = [(n, a) for n, s in JS.items() for a in re.findall(r"serviceWorker\.register\(([^)]*)\)", s)]
assert regs == [("offline.js", "'./sw.js'")], f"the only service worker is the page's own sw.js: {regs}"
scripts = re.findall(r"<script\b[^>]*>", HTML)
assert scripts == ['<script type="module" src="app.js">'], \
    f"the page should run app.js and nothing else: {scripts}"
print("   nothing fetched but the page's own files, and no other site named;\n"
      "   messages only to and from the window that opened it, through link.js;\n"
      "   one script and one service worker, the page's own   OK")

# ---- 2. the detector, bundled ---------------------------------------------------------------
print("\n2. the detector, bundled:")
VENDOR = WEB / "vendor"
DET = JS["detect.js"]
ver = re.search(r"ORT_VERSION = '([^']*)'", DET)
assert ver and re.fullmatch(r"\d+\.\d+\.\d+", ver.group(1)), \
    f"the runtime must be an exact version: {ver and ver.group(1)}"
ORT_VERSION = ver.group(1)
ort_dir = re.search(r"ORT_DIR = `([^`]*)`", DET)
assert ort_dir and ort_dir.group(1) == "vendor/onnxruntime-web-${ORT_VERSION}/", \
    f"the runtime's folder must be named for its version: {ort_dir and ort_dir.group(1)}"
ORT_FOLDER = f"onnxruntime-web-{ORT_VERSION}"
MODEL_ROWS = re.findall(r"'([\w-]+)': \{ name: '([^']*)', size: \d+, dir: 'vendor/([^'/]+)/', "
                        r"mb: \{ fp16: ([\d.]+), fp32: ([\d.]+) \} \}", DET)
assert [k for k, *_ in MODEL_ROWS] == ["rtmo-s", "rtmo-t"], \
    f"detect.js's MODELS no longer reads as this test expects: {MODEL_ROWS}"

# vendor/README.md's table: a row for every file, a file for every row, each
# exactly as published.
VREADME = (VENDOR / "README.md").read_text()
rows = re.findall(r"^\| `([^`]+)` \| (\d+) \| `([0-9a-f]{64})` \| (\S+) \|$", VREADME, re.M)
table = {f: (int(n), h, src) for f, n, h, src in rows}
assert len(table) == len(rows), "vendor/README.md has two rows for one file"
on_disk = sorted(p.relative_to(VENDOR).as_posix() for p in VENDOR.rglob("*")
                 if p.is_file() and p.name != "README.md" and not p.name.startswith("."))
assert sorted(table) == on_disk, \
    f"vendor/README.md's table and the folder differ: no row for {sorted(set(on_disk) - set(table))}, " \
    f"no file for {sorted(set(table) - set(on_disk))}"
for f, (n, h, _) in sorted(table.items()):
    data = (VENDOR / f).read_bytes()
    assert len(data) == n, f"vendor/{f} is {len(data)} bytes; its row says {n}"
    assert hashlib.sha256(data).hexdigest() == h, f"vendor/{f} is not the file its row names: its SHA-256 differs"
gattr = VENDOR / ".gitattributes"
assert gattr.is_file() and re.search(r"^\* -text$", gattr.read_text(), re.M), \
    "vendor/.gitattributes must stop git changing line endings, or a Windows copy no longer matches its hashes"

# Each folder is one the page uses, named for the exact version its rows came from.
folders = sorted({f.split("/")[0] for f in table})
assert folders == sorted([ORT_FOLDER] + [d for _, _, d, _, _ in MODEL_ROWS]), \
    f"vendor/ should hold the runtime and the models detect.js uses, nothing more: {folders}"
LICENCE_OF = {ORT_FOLDER: ("MIT License", "Microsoft Corporation"),
              "model": ("Apache License", "Version 2.0", "Open-MMLab")}
for folder in folders:
    lic = (VENDOR / folder / "LICENSE")
    assert lic.is_file(), f"vendor/{folder} has no LICENSE"
    for words in LICENCE_OF[ORT_FOLDER if folder == ORT_FOLDER else "model"]:
        assert words in lic.read_text(), f"vendor/{folder}/LICENSE does not say {words!r}"
for f, (_, _, src) in sorted(table.items()):
    folder, name = f.split("/", 1)
    if folder == ORT_FOLDER:
        assert src in (f"https://cdn.jsdelivr.net/npm/onnxruntime-web@{ORT_VERSION}/dist/{name}",
                       f"https://raw.githubusercontent.com/microsoft/onnxruntime/v{ORT_VERSION}/{name}"), \
            f"vendor/{f} should come from onnxruntime-web {ORT_VERSION} itself, not {src}"
    elif name == "LICENSE":
        assert re.fullmatch(r"https://raw\.githubusercontent\.com/open-mmlab/mmpose/v\d+\.\d+\.\d+/LICENSE", src), \
            f"vendor/{f} should be MMPose's own licence, from a release: {src}"
    else:
        m = re.fullmatch(r"https://huggingface\.co/Xenova/([\w-]+)/resolve/([0-9a-f]{40})/onnx/([\w.-]+)", src)
        assert m and folder == f"{m.group(1).lower()}-{m.group(2)[:7]}" and m.group(3) == name, \
            f"vendor/{f} should come from the revision its folder is named for, not {src}"

# Every file the page loads is there: the runtime, and the files it names
# (followed from the one detect.js imports); both precisions of each model.
ORT = VENDOR / ORT_FOLDER
entry = re.search(r"import\(ORT_BASE \+ '([\w.-]+)'\)", DET)
assert entry, "detect.js no longer imports the runtime from ORT_BASE"
need, runtime = [entry.group(1)], set()
while need:
    f = need.pop()
    if f in runtime:
        continue
    runtime.add(f)
    assert (ORT / f).is_file(), f"the runtime loads {f}, which is not in vendor/{ORT_FOLDER}"
    if f.endswith(".mjs"):
        need += re.findall(r"\bort[-.][\w.-]*?\.(?:mjs|wasm|js)\b", (ORT / f).read_text())
assert any(f.endswith(".wasm") for f in runtime), f"the runtime names no .wasm: {sorted(runtime)}"
for key, name, d, fp16_mb, fp32_mb in MODEL_ROWS:
    for file, mb in (("model_fp16.onnx", fp16_mb), ("model.onnx", fp32_mb)):
        size = (VENDOR / d / file).stat().st_size
        assert f"{size / 1e6:.1f}" == mb, \
            f"{name}: detect.js says {file} is {mb} MB, it is {size / 1e6:.1f} (the page shows this while loading)"
print(f"   vendor/ has the runtime {ORT_VERSION} (all {len(runtime)} files it loads) and "
      f"{' and '.join(n for _, n, *_ in MODEL_ROWS)} at both\n"
      "   precisions, each byte for byte as its source published it, each with its licence   OK")

# ---- 3. the page's wiring ---------------------------------------------------------------
print("\n3. the page's wiring:")
ids = set(re.findall(r'\bid="([^"]+)"', HTML))
used = set(re.findall(r"\$\('#([\w-]+)'\)", JS["app.js"])) | \
    set(re.findall(r"getElementById\('([\w-]+)'\)", JS["app.js"]))
missing = sorted(used - ids)
assert not missing, f"app.js looks up elements the page does not have: {missing}"
tpl = re.search(r'<template id="tile-t">(.*?)</template>', HTML, re.S).group(1)
for cls in re.findall(r"\$\('\.([\w-]+)', el\)", JS["app.js"]):
    assert re.search(rf'class="[^"]*\b{cls}\b', tpl), f"the tile has no .{cls}"
for act in re.findall(r"data-act=\"(\w+)\"\]", JS["app.js"]):
    assert f'data-act="{act}"' in tpl, f"the tile has no {act} button"
for name, src in JS.items():
    for mod in re.findall(r"from '\./([\w.-]+)'", src):
        assert (WEB / mod).exists(), f"{name} imports ./{mod}, which is not there"
for q in range(4):
    assert f'data-q="{q}"' in HTML, f"no button for quadrant {q}"
print(f"   {len(used)} elements, the tile's parts and every import are there   OK")
# What the page can see, wherever the mounts are told what to do.
APP = JS["app.js"]
for need, why in (
        ("mover.settle(engine.followers, linkView(), blind(), engine.now());", "between rounds"),
        ("engine.afterRound = now => mover.round(engine.followers, linkView(), blind(), now);", "after each round"),
        ("engine.watching = () => !hidden();", "the engine judging its pace only in view"),
        ("detection rounds a second, and this page is managing ${engine.pace.toFixed(1)}. `", "the pace it is judged by, in the badge's note"),
        ("send: (cam, jog, pt) => link.jog(cam, jog, pt),", "the preset with each jog")):
    assert need in APP, f"app.js: {why}: {need}"
assert len(re.findall(r"\bmover\.(?:round|settle)\(", APP)) == 2, "the mounts are told what to do in two places only"
m = re.search(r"function blind\(\) \{(.*?)\n\}", APP, re.S)
for need in ("hidden: hidden()", "kind: src.kind", "slow: engine.slow", "track.readyState === 'live'", "!track.muted",
             "video.readyState >= 2"):
    assert m and need in m.group(1), f"app.js blind(): no {need}"
m = re.search(r"function stopSource\(\) \{(.*?)\n\}", APP, re.S)
lets_go = "if (src.kind) engine.release(null, 'the picture was changed');"
assert m and lets_go in m.group(1) and m.group(1).index(lets_go) < m.group(1).index("src.kind ="), \
    "another picture, and the page goes on following whoever is in the same place in it"
assert len(re.findall(r"\bstopSource\(\);", APP)) >= 3 and \
    all("stopSource();" in re.search(rf"function {f}\(.*?\n\}}", APP, re.S).group(0) for f in ("useCamera", "playRecording")), \
    "both ways of choosing a picture end the last one"
for ev in ("track.addEventListener('ended', () => {", "for (const ev of ['mute', 'unmute'])"):
    i = APP.index(ev)
    assert "settle();" in APP[i:i + 420], f"app.js: the camera's pictures stopping ({ev}) should stop the mounts at once"
reasons = set(re.findall(r"return (?:slow \? )?'(\w+)'", re.search(r"export function blindness\(.*?\n\}", JS["drive.js"], re.S).group(0)))
badge = set(re.findall(r"case '(\w+)': return \[", re.search(r"function mode\(\) \{.*?\n\}", APP, re.S).group(0)))
assert reasons == badge == {"hidden", "recording", "picture", "slow"}, f"the badge's words for each reason: {reasons}, {badge}"
print("   the mounts told what the page can see, each time; its picture changing lets every\n"
      "   camera go; the badge has words for each reason nothing moves   OK")

# A copy of your own: the README's list of files (the first paragraph of the
# section) is the folder's, and the page names no particular site, so a copy
# needs nobody else's.
README = (WEB / "README.md").read_text()
own = re.search(r"^## Putting it on your own site\n+(.*?)(?=\n\n|\Z)", README, re.S | re.M)
assert own, "the README has no '## Putting it on your own site' section"
listed = set(re.findall(r"`([\w.-]+\.(?:html|js))`", own.group(1)))
page_files = {"index.html"} | set(JS)
assert listed == page_files, \
    f"the README's files for a copy differ from the folder's: missing {sorted(page_files - listed)}, " \
    f"not there {sorted(listed - page_files)}"
assert "`vendor/`" in own.group(1), "the README's list for a copy leaves out vendor/, the detector"
for name, src in list(JS.items()) + [("index.html", HTML)]:
    m = re.search(r"github|cbradburne", src, re.I)
    assert not m, f"{name} names {m.group(0)!r}: a copy of the page must not depend on one site"
print(f"   the README lists the {len(page_files)} files a copy needs, and vendor/; the page names no site   OK")

if not shutil.which("node"):
    print("\nnode not installed — skipping the checks that run the page's JavaScript.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

# ---- 4..6 run in node ------------------------------------------------------------------
from cv import tracker as T                                     # noqa: E402

rng = random.Random(20261218)
HEADS = []                         # (xy, conf) sets, in the Python function's shape
for _ in range(400):
    xy = [[round(rng.uniform(0, 470), 2), round(rng.uniform(0, 260), 2)] for _ in range(17)]
    conf = [rng.choice((0.0, 0.2, 0.49, 0.5, 0.51, 0.9, 1.0)) for _ in range(17)]
    if rng.random() < 0.2:
        k = rng.choice(T.KP_FACE)
        xy[k] = [0.0, 0.0]          # a point at the corner is not seen, whatever its score
    if rng.random() < 0.3:
        for k in T.KP_FACE:
            conf[k] = 0.1           # face turned away: shoulders, or nothing
    HEADS.append((xy, conf))

HARNESS = r"""
const [detectUrl, engineUrl, layoutUrl, headsPath] = process.argv.slice(2);
const D = await import(detectUrl), E = await import(engineUrl), L = await import(layoutUrl);
const fs = await import('node:fs');
const out = { consts: { KP_FACE: D.KP_FACE, KP_SHOULDERS: D.KP_SHOULDERS, KP_HIPS: D.KP_HIPS, KP_MIN_CONF: D.KP_MIN_CONF,
                        EYES_ABOVE_SHOULDERS: D.EYES_ABOVE_SHOULDERS } };

// the head rule, on the Python side's keypoints
const points = JSON.parse(fs.readFileSync(headsPath, 'utf8')).map(([xy, conf]) => xy.map((p, k) => [p[0], p[1], conf[k]]));
out.heads = points.map(D.headFromKeypoints);
out.bodies = points.map(D.bodyFromKeypoints);

// packing
const small = [472, 262], large = [952, 532];
out.rig = D.packPlan([small, small, small, small, small], 640, 640);
out.mixed = D.packPlan([large, small, large, small, small], 640, 640);
out.t416 = D.packPlan([small, small, small, small, small], 416, 416);

// unpacking: people placed in the packed picture, read back
const pair = D.packPlan([small, small], 640, 640)[0];
const [m0, m1] = pair.members;
const place = (m, [x1, y1, x2, y2], score, face) => {        // window px -> picture px
  const det = [x1 * m.s, y1 * m.s + m.dy, x2 * m.s, y2 * m.s + m.dy, score];
  const kp = [];
  for (let k = 0; k < 17; k++) {
    const [fx, fy] = face ? [face[0] + k, face[1]] : [0, 0];
    const c = face && k < 5 ? 0.9 : 0.1;
    kp.push(fx * m.s, fy * m.s + m.dy, c);
  }
  return [det, kp];
};
const people = [
  place(m0, [100, 50, 200, 250], 0.9, [140, 70]),     // in the top window
  place(m1, [300, 20, 400, 200], 0.8, [340, 40]),     // in the bottom one
  place(m1, [-30, 100, 60, 400], 0.7, null),          // past the bottom window's edges
  place(m0, [10, 10, 50, 50], 0.29, null),            // too weak
  place(m0, [10, 10, 50, 50], 0.3, null),             // just strong enough
  place(m0, [10, 10, 50, 50], NaN, null),             // no score at all
];
const gapY = m0.dy + m0.dh + 4;                       // centred in the grey gap
people.push([[100, gapY - 10, 200, gapY + 10, 0.95], new Array(51).fill(0)]);
const dets = people.flatMap(p => p[0]), kps = people.flatMap(p => p[1]);
out.unpacked = D.unpack(pair, dets, kps, people.length);
const single = D.packPlan([small], 640, 640)[0], s0 = single.members[0];
const below = [100, s0.dh + 20, 200, s0.dh + 60, 0.95];          // in the grey below the window
out.below = D.unpack(single, below, new Array(51).fill(0), 1);

// one box per person: corners in window pixels
const dupes = [
  place(s0, [102, 15, 200, 201], 0.4, null),    // a weaker second box on A (overlap 0.95), listed first
  place(s0, [100, 20, 200, 200], 0.8, null),    // A
  place(s0, [119, 20, 219, 200], 0.5, null),    // overlaps A by 0.68: someone else
  place(s0, [84, 20, 184, 200], 0.45, null),    // overlaps A by 0.72: A again
  place(s0, [300, 30, 360, 180], 0.35, null),   // nobody near
];
out.nms = D.unpack(single, dupes.flatMap(p => p[0]), dupes.flatMap(p => p[1]), dupes.length)[0].map(p => p.score);
out.NMS_IOU = D.NMS_IOU;
out.pairMembers = [m0, m1];

// ---- the engine, with a fake detector and fake frames --------------------------
let clock = 100;
const logs = [], saves = [];
const img = name => ({ name, width: 1920, height: 1080, closed: false, close() { this.closed = true; } });
const someone = (x = 200) => [{ box: [x, 40, 80, 200], head: [x + 40, 60], from: 'face' }];
const det = {
  name: 'fake', backend: 'webgpu', calls: [], next: null,
  async detect(image, rects) {
    this.calls.push(rects.map(r => r.slice()));
    if (this.next) { const p = this.next; this.next = null; await p; }
    return rects.map(() => someone());
  },
};
const eng = new E.Engine({ now: () => clock, log: m => logs.push(m), save: c => saves.push(c.toText()) });
out.e = {};
out.e.beforePicture = [eng.followCentral(1), eng.pick(1, 10, 10)];
let frame = img('A');
eng.setGrab(async () => ({ image: frame, width: 1920, height: 1080 }));
out.e.noDetector = await eng.runRound();
out.e.noDetectorPeople = eng.state().cams.map(c => c.people.length);
eng.setDetector(det);
const frameA = frame;
clock += 0.1; frame = img('B');
await eng.runRound();
out.e.rects = det.calls[0];
out.e.expected = new L.Config().cameraWindows(1920, 1080).map(c => c[2]);
out.e.frames = [eng.frame.name, frame.closed, frameA.closed];
out.e.pick = eng.pick(1, 240, 100);
out.e.nobody = eng.pick(2, 5, 250);
out.e.central = eng.followCentral(3);
out.e.state = eng.state();
out.e.statusAfter2 = eng.state().status;
out.e.bad = eng.setConfig({ hold: null });
out.e.savesAfterBad = saves.length;
out.e.release = (eng.release(3), eng.state().cams.find(c => c.cam === 3).state);

// a layout change while a round is out: that round's people are thrown away
const prev = eng.frame;
let open; det.next = new Promise(r => { open = r; });
clock += 0.1; frame = img('C');
const pending = eng.runRound();
await new Promise(r => setTimeout(r, 0));
out.e.repick = [eng.pick(3, 240, 100), eng.pick(4, 240, 100)];
const f3 = eng.followers.get(3), people3 = f3.people, round = eng.round;
out.e.moved = eng.setConfig({ cameras: { 7: 1, 3: 2, 4: 3, 5: 4, 6: 5 } });
open();
await pending;
out.e.midRound = { followers: [...eng.followers].map(([c, f]) => [c, f.state]), round: eng.round - round, samePeople: f3.people === people3, frame: eng.frame === prev, closedC: frame.closed };
clock += 0.1; frame = img('D');
await eng.runRound();
out.e.afterMove = { rects: det.calls.at(-1), cams: eng.state().cams.map(c => [c.cam, c.window]) };
out.e.carriesOn = [eng.followers.get(3) === f3, eng.state().cams.map(c => [c.cam, c.state])];
// from the hub: a camera to another window, one gone, one new, the split with it
out.e.fromHub = [eng.setConfig({ split: [false, false, true, true], cameras: { 7: 1, 3: 2, 4: 3, 6: 20 } }), [...eng.followers].map(([c, f]) => [c, f.state])];
eng.pick(3, 240, 100);
out.e.sameAgain = [eng.setConfig({ split: [false, false, true, true], cameras: { 7: 1, 3: 2, 4: 3, 6: 20 }, by_hand: true }).ok, eng.followers.get(3).state];
// the same number, but the window has moved in the picture: another picture
out.e.renumbered = [eng.setConfig({ split: [true, false, true, true], cameras: { 7: 1, 3: 2, 4: 3, 6: 20 } }).ok, [...eng.followers.keys()]];
eng.setConfig({ split: [false, false, true, true], cameras: { 7: 1, 3: 2, 4: 3, 5: 4, 6: 5 } });
const savedBefore = saves.length;
out.e.join = eng.setConfig({ split: [false, false, true, false] });
out.e.unplaced = eng.pick(4, 10, 10);
out.e.saves = saves.length - savedBefore;
out.e.lastSaved = JSON.parse(saves.at(-1));
out.e.logs = logs;

// ---- the same picture again: the detector's own check, over a fake canvas -------
// Each window is painted one colour, the frame's for it, with one pixel of its
// own: the last, in the corner.
const S = 64;
class Canvas {
  constructor(w, h) { this.px = new Uint32Array(w * h); }
  getContext() {
    const px = this.px;
    return {
      fillRect() { px.fill(0xff727272); },
      drawImage(f, x, y, w, h, dx, dy, dw, dh) {
        for (let r = dy; r < dy + dh; r++) px.fill(f.paint[x + ',' + y], r * S + dx, r * S + dx + dw);
        px[(dy + dh - 1) * S + dx + dw - 1] = f.dot[x + ',' + y] || 0;
      },
      getImageData: () => ({ data: new Uint8ClampedArray(px.slice().buffer) }),
    };
  }
}
globalThis.OffscreenCanvas = Canvas;
const nobody = { run: async () => ({ dets: { data: [], dims: [1, 0, 5] }, keypoints: { data: [] } }) };
const five = [[0, 540, 472, 262], [480, 540, 472, 262], [0, 810, 472, 262], [480, 810, 472, 262], [960, 540, 472, 262]];
const paint = v => Object.fromEntries(five.map(([x, y], i) => [x + ',' + y, v + i]));
const D1 = new D.Detector({ Tensor: class {} }, nobody, { size: S, name: 'fake' }, 'wasm', false);
out.same = [];
const look = async (frame, rects = five) => { await D1.detect(frame, rects); out.same.push(D1.same.map(Number).join('')); };
await look({ paint: paint(1), dot: {} });                        // the first round: nothing to compare with
await look({ paint: paint(1), dot: {} });                        // the same again
await look({ paint: paint(1), dot: { '480,810': 7 } });          // one pixel of the fourth, in its corner
await look({ paint: paint(1), dot: { '480,810': 7 } });          // that one again
await look({ paint: paint(9), dot: {} });                        // everything new
const shifted = five.map(r => r.slice()); shifted[0][0] = 4;     // the first window moved: it and its pair start again
await look({ paint: { ...paint(9), '4,540': 9 }, dot: {} }, shifted);
await look({ paint: { ...paint(9), '4,540': 9 }, dot: {} }, shifted);
await look({ paint: paint(9), dot: {} }, five.slice(0, 2));      // fewer windows

// ---- ... and what the engine does with it -----------------------------------------
const still = { name: 'fake', backend: 'webgpu', same: [], async detect(image, rects) { this.same = rects.map((_, i) => this.now.includes(i)); return rects.map(() => someone()); }, now: [] };
const logs2 = [];
let clock2 = 50;
const eng2 = new E.Engine({ now: () => clock2, log: m => logs2.push(m) });
eng2.setGrab(async () => ({ image: img('x'), width: 1920, height: 1080 }));
eng2.setDetector(still);
const step2 = async (dt, now = []) => { clock2 += dt; still.now = now; await eng2.runRound(); return eng2.state().cams.map(c => c.state + (c.frozen ? '*' : '')); };
await step2(0.1); eng2.followCentral(1); eng2.followCentral(2);
out.froze = [];
for (let i = 0; i < 6; i++) out.froze.push((await step2(0.1, [1])).slice(0, 2).join(' '));      // PTS 2's window stands still
out.refused = [eng2.pick(2, 240, 100), eng2.followCentral(2), eng2.pick(1, 240, 100).ok];
out.froze.push((await step2(0.1)).slice(0, 2).join(' '));                                       // ... and moves again
for (let i = 0; i < 21; i++) await step2(0.1, [0, 1, 2, 3, 4]);                                 // the whole feed stops
out.froze.push(eng2.state().cams.map(c => c.state + (c.frozen ? '*' : '')).join(' '));
out.frozeLogs = logs2.filter(l => /searching|again|lost/.test(l));

// ---- enough rounds to steer by ------------------------------------------------------
async function pace(gaps, { view = () => true, shots = () => true, told = null } = {}) {
  let t = 10, i = 0;
  const e = new E.Engine({ now: () => t, log() {} });
  e.watching = () => view(i);
  e.setGrab(async () => shots(i) ? { image: img('x'), width: 1920, height: 1080 } : null);
  await e.runRound();
  let s = '';
  for (const g of gaps) { t += g; i++; await e.runRound(); s += e.slow ? 'S' : '.'; if (told) told.push([e.slow, e.pace]); }
  return s;
}
const many = (g, n) => Array(n).fill(g);
out.told = [];                                    // what the badge's note quotes, going slow and coming back
await pace([...many(1 / 12, 20), ...many(0.4, 6), ...many(1 / 12, 6)], { told: out.told });
out.pace = {
  twelve: await pace(many(1 / 12, 20)),
  four: await pace([0.25, 0.26, 0.255, 0.25, 0.27, 0.25, 0.26, 0.25, 0.265, 0.25]),      // timers run late
  three: await pace(many(1 / 3, 6)),
  recovers: await pace([...many(1 / 3, 5), ...many(1 / 12, 6)]),
  between: await pace([...many(0.285, 6), ...many(0.4, 5), ...many(0.285, 6)]),
  hiccup: await pace([...many(1 / 12, 5), 0.9, ...many(1 / 12, 5)]),
  stall: await pace([...many(1 / 12, 5), 3, ...many(1 / 12, 6)]),
  hidden: await pace([...many(1 / 12, 5), ...many(1, 5), ...many(1 / 12, 5)], { view: i => i < 6 || i > 10 }),
  noPicture: await pace([...many(1 / 12, 5), ...many(0.5, 5), ...many(1 / 12, 5)], { shots: i => i < 6 || i > 10 }),
};
console.log(JSON.stringify(out));
"""

with tempfile.TemporaryDirectory() as d:
    d = pathlib.Path(d)
    (d / "h.mjs").write_text(HARNESS)
    (d / "heads.json").write_text(json.dumps(HEADS))
    r = subprocess.run(["node", str(d / "h.mjs"), (WEB / "detect.js").as_uri(),
                        (WEB / "engine.js").as_uri(), (WEB / "layout.js").as_uri(),
                        str(d / "heads.json")], capture_output=True, text=True, timeout=120)
assert r.returncode == 0, f"node failed:\n{r.stderr[:2000]}"
J = json.loads(r.stdout)

# ---- 4. the head ---------------------------------------------------------------------
print("\n4. the head:")
C = J["consts"]
assert C["KP_FACE"] == list(T.KP_FACE) and C["KP_SHOULDERS"] == list(T.KP_SHOULDERS), C
assert C["KP_HIPS"] == list(T.KP_HIPS), C
assert C["KP_MIN_CONF"] == T.KP_MIN_CONF and C["EYES_ABOVE_SHOULDERS"] == T.EYES_ABOVE_SHOULDERS, \
    f"the page's head numbers differ from the PC tracker's: {C}"
kinds = {"face": 0, "shoulders": 0, "": 0}
parts = set()
for (xy, conf), got, body in zip(HEADS, J["heads"], J["bodies"]):
    must = T.body_from_keypoints(xy, conf)
    parts.add(tuple(sorted(must)))
    assert set(body) == set(must) and all(abs(a - b) < 1e-9 for k in must for a, b in zip(must[k], body[k])), \
        f"PC tracker: body {must}, page: {body}, for {xy}, {conf}"
    head, src = T.head_from_keypoints(xy, conf)
    kinds[src] += 1
    assert got["from"] == src, f"PC tracker: {src!r}, page: {got['from']!r} for {xy}, {conf}"
    if head is None:
        assert got["head"] is None, f"PC tracker: no head, page: {got['head']} for {xy}, {conf}"
    else:
        assert all(abs(a - b) < 1e-9 for a, b in zip(head, got["head"])), \
            f"PC tracker: head at {head}, page: at {got['head']}, for {xy}, {conf}"
assert all(kinds.values()), f"the cases did not reach every rule: {kinds}"
assert len(parts) == 4, f"the cases did not reach shoulders and hips, one of them, and neither: {parts}"
print(f"   the PC tracker's rule and numbers, on {len(HEADS)} sets of keypoints "
      f"({kinds['face']} face, {kinds['shoulders']} shoulders, {kinds['']} none)   OK")

# ---- 5. packing -------------------------------------------------------------------------
print("\n5. packing:")


def check_plan(plan, sizes, S, label):
    seen = []
    for pic in plan:
        ms = pic["members"]
        assert len({(sizes[m["i"]][0], sizes[m["i"]][1]) for m in ms}) == 1, \
            f"{label}: windows of different sizes share a picture: {ms}"
        assert len(ms) <= 2, f"{label}: {len(ms)} windows in one picture, each shrunk to fit: {ms}"
        for a, b in zip(ms, ms[1:]):
            assert b["dy"] >= a["dy"] + a["dh"] + 8, f"{label}: windows touch or overlap: {ms}"
        for m in ms:
            assert m["dw"] <= S and m["dy"] + m["dh"] <= S, f"{label}: a window is drawn off the picture: {m}"
            seen.append(m["i"])
    assert sorted(seen) == list(range(len(sizes))), f"{label}: windows missed or doubled: {seen}"


small, large = [472, 262], [952, 532]
assert [len(p["members"]) for p in J["rig"]] == [2, 2, 1], \
    f"five small windows should take three pictures (2, 2, 1): {[len(p['members']) for p in J['rig']]}"
check_plan(J["rig"], [small] * 5, 640, "the rig")
pair_s = J["rig"][0]["members"][0]["s"]
assert pair_s >= 1.0, f"a pair of small windows is shrunk ({pair_s:.2f}): RTMO-s would see less than the multiview"
check_plan(J["mixed"], [large, small, large, small, small], 640, "mixed sizes")
check_plan(J["t416"], [small] * 5, 416, "RTMO-t")

U = J["unpacked"]
assert len(U) == 2, U
top, bottom = U
assert len(top) == 2 and len(bottom) == 2, \
    f"people went to the wrong window, or the gap/weak ones were kept: top {len(top)}, bottom {len(bottom)}"
a = top[0]
assert all(abs(p - q) < 1e-6 for p, q in zip(a["box"], [100, 50, 100, 200])), a["box"]
assert a["from"] == "face" and abs(a["head"][0] - 142) < 1e-6 and abs(a["head"][1] - 70) < 1e-6, a
assert abs(a["sure"] - 0.9) < 1e-9 and a.get("body") == {}, a
assert abs(top[1]["score"] - 0.3) < 1e-9, "the person just at the cut-off was dropped, or a weaker one kept"
b, edge = bottom
assert abs(edge["sure"] - 0.1) < 1e-9, edge
assert all(abs(p - q) < 1e-6 for p, q in zip(b["box"], [300, 20, 100, 180])), b["box"]
m1 = J["pairMembers"][1]
assert edge["box"][0] == 0 and abs(edge["box"][1] + edge["box"][3] - m1["h"]) < 1e-6, \
    f"a box past the window's edges was not cut at them: {edge['box']}"
assert J["below"] == [[]], f"a person in the grey below the window was kept: {J['below']}"

# One box per person, as the PC tracker's YOLO gives: its overlap threshold is
# the iou its model call passes, else Ultralytics' own default.
pc_iou, why = 0.7, "Ultralytics' default (not installed here to check)"
tracker_src = (REPO / "pc_app" / "cv" / "tracker.py").read_text()
m = re.search(r"\biou\s*=\s*([0-9.]+)", tracker_src)
if m:
    pc_iou, why = float(m.group(1)), "the iou tracker.py passes"
else:
    spec = importlib.util.find_spec("ultralytics")
    y = spec and spec.submodule_search_locations and \
        pathlib.Path(list(spec.submodule_search_locations)[0]) / "cfg" / "default.yaml"
    mm = y and y.exists() and re.search(r"^iou:\s*([0-9.]+)", y.read_text(), re.M)
    if mm:
        pc_iou, why = float(mm.group(1)), "Ultralytics' default, as tracker.py passes no iou"
assert J["NMS_IOU"] == pc_iou, \
    f"the page drops a box overlapping another by more than {J['NMS_IOU']}; the PC tracker's YOLO by {pc_iou} ({why})"
assert J["nms"] == [0.8, 0.5, 0.35], \
    f"one box per person: wanted A, the neighbour overlapping it by 0.68 and the one apart " \
    f"(scores 0.8, 0.5, 0.35), got {J['nms']}"
print("   2 + 2 + 1 for the rig, never shrunk; sizes never mixed; people back in their own\n"
      "   window and pixels; the gap, the grey, the weak and no-score dropped; boxes cut at the edge   OK")
print(f"   one box per person: a weaker box overlapping a stronger one by more than {pc_iou}\n"
      f"   is dropped, as the PC tracker's YOLO does ({why})   OK")

# ---- 6. the engine ------------------------------------------------------------------------
print("\n6. the engine:")
E = J["e"]
assert [m["message"] for m in E["beforePicture"]] == ["No picture yet"] * 2, E["beforePicture"]
assert E["noDetector"] is True and E["noDetectorPeople"] == [0] * 5, \
    "with no detector yet, the rounds should still show the picture, with nobody in it"
assert E["rects"] == E["expected"], f"the detector was handed {E['rects']}, not the cameras' windows"
assert all(y >= 540 for _, y, _, _ in E["rects"]), \
    f"Preview or Program (the top half) was handed to the detector: {E['rects']}"
assert len(E["rects"]) == 5
assert E["frames"] == ["B", False, True], \
    f"the new frame is not the one shown, or it was let go, or the old one was kept: {E['frames']}"
assert E["pick"]["ok"], E["pick"]
assert E["nobody"] == {"ok": False, "message": "Nobody there"}, E["nobody"]
assert E["central"]["ok"]
cams = {c["cam"]: c for c in E["state"]["cams"]}
assert cams[1]["state"] == "following" and cams[3]["state"] == "following", \
    {c: v["state"] for c, v in cams.items()}
wins = E["state"]["windows"]
assert [w["cam"] for w in wins] == [None, None, 1, 2, 3, 4, 5, None, None, None], [w["cam"] for w in wins]
assert E["statusAfter2"]["detector"] == "fake" and E["statusAfter2"]["rounds_per_s"] > 0, E["statusAfter2"]
assert E["bad"]["ok"] is False and "hold" in E["bad"]["message"] and E["savesAfterBad"] == 0, \
    f"a bad setting was taken, or kept: {E['bad']}, saves {E['savesAfterBad']}"
assert E["release"] == "idle"
assert all(p["ok"] for p in E["repick"]) and E["moved"]["ok"] and E["moved"]["message"] == "", (E["repick"], E["moved"])
mid = E["midRound"]
assert mid.pop("followers") == [[2, "idle"], [3, "following"], [4, "following"], [5, "idle"]], \
    f"PTS 1 has another window: it is let go, and the others go on: {mid}"
assert mid == {"round": 0, "samePeople": True, "frame": True, "closedC": True}, \
    f"a round still out when the layout changed handed its people on (or kept its frame): {mid}"
assert E["carriesOn"] == [True, [[1, "idle"], [2, "idle"], [3, "following"], [4, "following"], [5, "idle"]]], E["carriesOn"]
j, left = E["fromHub"]
assert j["ok"] and left == [[2, "idle"], [3, "following"], [1, "idle"]], \
    f"PTS 4 and 5 have no window any more, PTS 3 has the one it had: {left}"
assert E["sameAgain"] == [True, "following"], f"the same windows again let a camera go: {E['sameAgain']}"
assert E["renumbered"] == [True, []], f"window 5 is another part of the picture now, whatever its number: {E['renumbered']}"
assert [c for c in E["afterMove"]["cams"] if c[0] == 1] == [[1, 7]], E["afterMove"]["cams"]
assert E["join"]["ok"] and E["join"]["message"] == "PTS 4 has no window in this layout", E["join"]
assert E["unplaced"]["message"] == "PTS 4 has no window in this layout", E["unplaced"]
assert E["saves"] == 1 and E["lastSaved"]["split"] == [False, False, True, False], (E["saves"], E["lastSaved"])
logs = "\n".join(E["logs"])
for want in ("PTS 1: following the person clicked at", "PTS 3: following the person nearest the target",
             "PTS 3: released from the page", "PTS 1: released — the multiview layout changed",
             "Layout changed: PTS 4 has no window in this layout"):
    assert want in logs, f"no log line for {want!r}:\n{logs}"
assert re.findall(r"PTS (\d+): released — the multiview layout changed", logs) == ["1", "4", "3"], logs
print("   only the PTS cameras' windows are looked at; picks, Follow centre, Release and the\n"
      "   layout messages; a bad setting changes and keeps nothing; a round out during a\n"
      "   layout change is thrown away; each frame let go once the next is shown   OK")

# Five windows go 2 + 2 + 1 to a picture; 1: exactly as the round before.
assert J["same"] == ["00000", "11111", "11101", "11111", "00000", "00111", "11111", "00"], \
    f"which windows show the last round's picture again, to the last pixel: {J['same']}"
assert J["froze"] == ["following following"] * 4 + ["following searching*"] * 2 + ["following following", " ".join(["lost*"] * 2 + ["idle*"] * 3)], \
    f"a window standing still for half a second has frozen; moving again, it carries on: {J['froze']}"
assert J["refused"] == [{"ok": False, "message": "PTS 2's picture has frozen"}] * 2 + [True], J["refused"]
assert J["frozeLogs"] == ["PTS 2: searching — its picture has frozen", "PTS 2: following again after 0.6 s searching",
                          "PTS 1: searching — its picture has frozen", "PTS 2: searching — its picture has frozen",
                          "PTS 1: lost — its picture has been frozen for 2.0 s; given up",
                          "PTS 2: lost — its picture has been frozen for 2.0 s; given up"], J["frozeLogs"]
P = J["pace"]
assert P["twelve"] == "." * 20 and P["four"] == "." * 10, f"12 a second, or the least there is with timers running late: {P}"
assert P["three"] == "S" * 6 and P["recovers"][:5] == "S" * 5 and P["recovers"].endswith("...") and "S." in P["recovers"] \
    and ".S" not in P["recovers"], f"three a second is too few from the start, twelve soon enough again: {P}"
assert P["between"][:6] == "......" and P["between"][-6:] == "SSSSSS", f"it flickers between the two: {P['between']}"
assert P["hiccup"] == "." * 11, f"one round 0.9 s late stopped the mounts: {P['hiccup']}"
assert P["stall"] == "....." + "SSSS" + "...", f"3 s with nothing: still until four rounds have come: {P['stall']}"
assert P["hidden"] == "." * 15 and P["noPicture"] == "." * 15, f"hidden, or with no picture, it is not the rounds that are slow: {P}"
said = [round(p, 1) for slow, p in J["told"] if slow]
assert said == [3.1, 2.5, 2.5, 2.5, 3.1], \
    f"too few rounds to steer by, at least 4 it says, and then it quotes a number that is enough: {said}"
print("   a window showing exactly what it did, to the last pixel, for half a second has\n"
      "   frozen: the person in it is gone until it moves again, and nobody is picked there;\n"
      "   too few rounds a second to steer by: said at once at three, not at four, nor for\n"
      "   one hiccup, nor hidden or with no picture   OK")

# ---- 7. the offline copy ------------------------------------------------------------------
# sw.js runs in node, in a context of its own, against a fake site, network and
# browser cache. Its waits run 100 times faster.
SW_HARNESS = r"""
import vm from 'node:vm';
import fs from 'node:fs';
const [swPath, detectUrl, offlineUrl, namesJson] = process.argv.slice(2);
const D = await import(detectUrl), O = await import(offlineUrl);
const SW = fs.readFileSync(swPath, 'utf8');
const NAMES = JSON.parse(namesJson);                  // the folder's .js files
const ORIGIN = 'https://example.test';
const SCOPE = ORIGIN + '/rig/multicam/';              // the tracker
const OTHER = ORIGIN + '/demo/multicam/';             // another copy of it, on the same site (sorting first)
const RT = SCOPE + D.ORT_DIR;                         // the tracker's runtime, in its vendor/

// ---- the site, and a network that can fail ----
const site = new Map();
function publish(scope, v, { drop = [], status = {}, redirected = [] } = {}) {
  for (const [n, body] of [['', 'page ' + v], ['index.html', 'page ' + v], ...NAMES.map(n => [n, n + ' ' + v])]) {
    if (drop.includes(n)) { site.delete(scope + n); continue; }
    site.set(scope + n, { body, status: status[n] || 200, redirected: redirected.includes(n),
                          type: n.endsWith('.js') ? 'text/javascript' : 'text/html; charset=utf-8' });
  }
}
for (const n of ['ort.webgpu.min.mjs', 'ort-wasm-simd-threaded.asyncify.mjs', 'ort-wasm-simd-threaded.asyncify.wasm'])
  site.set(RT + n, { body: 'runtime ' + n, status: 200, type: n.endsWith('.wasm') ? 'application/wasm' : 'text/javascript' });
let net = 'up';
const reached = [];                                   // [address, cache mode] of each request that went out
async function network(input, init = {}) {
  const url = typeof input === 'string' ? input : input.url;
  reached.push([url, init.cache || null]);
  if (net === 'down') throw new TypeError('Failed to fetch');
  if (net === 'hang') return new Promise((_, no) => {      // until aborted, or 1.5 s
    const t = setTimeout(() => no(new TypeError('still waiting')), 1500);
    if (init.signal) init.signal.addEventListener('abort', () => { clearTimeout(t); no(new DOMException('aborted', 'AbortError')); });
  });
  const f = site.get(url.split('?')[0]);              // a site of files ignores a query
  if (!f) return new Response('Not Found', { status: 404 });
  const r = new Response(f.body, { status: f.status, headers: {
    'Content-Type': f.type, 'Content-Encoding': 'gzip', 'Content-Length': '17', Vary: 'Accept-Encoding', 'X-Site': 'yes' } });
  if (f.redirected) Object.defineProperty(r, 'redirected', { value: true });
  return r;
}

// ---- the browser's cache: one for the site, shared by both copies of the tracker ----
let putsLeft = Infinity;                              // the disk filling up
class Cache {
  constructor() { this.m = new Map(); }
  static at(r) { return typeof r === 'string' ? r : r.url; }
  async match(r) {
    const e = this.m.get(Cache.at(r));
    if (!e) return undefined;
    const res = new Response(new Uint8Array(e.body), { status: e.status, headers: e.headers });
    if (e.redirected) Object.defineProperty(res, 'redirected', { value: true });
    return res;
  }
  async put(r, res) {
    if (putsLeft-- <= 0) throw new DOMException('the disk is full', 'QuotaExceededError');
    this.m.set(Cache.at(r), { body: Buffer.from(await res.arrayBuffer()), status: res.status,
                              headers: [...res.headers], redirected: res.redirected });
  }
  async add(url) {
    const res = await network(url);
    if (!res.ok) throw new TypeError('Cache.add: ' + res.status);
    await this.put(url, res);
  }
  async keys() { return [...this.m.keys()].map(url => ({ url })); }
  async delete(r) { return this.m.delete(Cache.at(r)); }
}
const store = new Map();
const caches = {
  async open(n) { if (!store.has(n)) store.set(n, new Cache()); return store.get(n); },
  async keys() { return [...store.keys()]; },
  async has(n) { return store.has(n); },
  async delete(n) { return store.delete(n); },
  async match(r, o = {}) {
    for (const [n, c] of store) {
      if (o.cacheName !== undefined && o.cacheName !== n) continue;
      const hit = await c.match(r);
      if (hit) return hit;
    }
  },
};
globalThis.caches = caches;                           // for detect.js's keepRuntime and fetchModel
globalThis.fetch = network;

// ---- a service worker running sw.js ----
function worker(scope) {
  const on = {}, said = [];
  const w = { said, skipped: false, claimed: false };
  const self = {
    registration: { scope },
    addEventListener: (type, f) => { on[type] = f; },
    skipWaiting: async () => { w.skipped = true; },
    clients: { claim: async () => { w.claimed = true; } },
  };
  vm.runInContext(SW, vm.createContext({
    self, caches, fetch: network, Response, Request, Headers, URL, AbortController, DOMException,
    setTimeout: (f, ms) => setTimeout(f, ms / 100), clearTimeout,
    console: { warn: m => said.push(String(m)), log: m => said.push(String(m)), error: m => said.push(String(m)) },
  }), { filename: 'sw.js' });
  // [the promise given to respondWith, or null when there was none]
  w.fire = async (type, fields = {}) => {
    let answer = null;
    const waits = [];
    on[type](Object.assign({ waitUntil: p => waits.push(p), respondWith: p => { answer = p; } }, fields));
    await Promise.all(waits);
    return [answer];
  };
  // A request from the page: null if the worker leaves it to the browser, else its answer.
  w.get = async (url, { mode = 'cors', method = 'GET', headers = {} } = {}) => {
    const [answer] = await w.fire('fetch', { request: { url, mode, method, headers: new Headers(headers) } });
    if (answer === null) return null;
    try {
      const r = await answer;
      return { status: r.status, body: await r.text(), redirected: !!r.redirected, type: r.headers.get('content-type') };
    } catch (e) { return { failed: String((e && e.message) || e) }; }
  };
  return w;
}

const pause = () => new Promise(r => setTimeout(r, 3));      // copies are named by the millisecond
const copyNames = scope => [...store.keys()].filter(n => n.includes(scope)).sort();
const files = n => Object.fromEntries([...store.get(n).m].map(([k, e]) => [k, e.body.toString()]));
const newest = scope => { const n = copyNames(scope).at(-1); return n ? files(n) : null; };
const nav = { mode: 'navigate' };
const seed = (cache, url) => cache.m.set(url, { body: Buffer.from('old'), status: 200, headers: [], redirected: false });
const out = { RT, SCOPE };
out.paths = { here: D.HERE, detect: detectUrl, ortBase: D.ORT_BASE, ortDir: D.ORT_DIR,
              models: Object.values(D.MODELS).map(m => [m.dir, D.modelUrl(m, true), D.modelUrl(m, false)]) };

// 1. installed: the page is kept before it is opened again
publish(SCOPE, 'v1');
const A = worker(SCOPE);
await A.fire('install');
const first = copyNames(SCOPE).at(-1);
out.install = { skipped: A.skipped, reached: reached.splice(0), copies: copyNames(SCOPE).length,
                kept: newest(SCOPE),
                appHeaders: first && Object.fromEntries(store.get(first).m.get(SCOPE + 'app.js').headers),
                pageHeaders: first && Object.fromEntries(store.get(first).m.get(SCOPE).headers) };
await A.fire('activate');
out.install.claimed = A.claimed;

// 2. the site answers: the page is what it serves now, and the page's files
// come from the copy just made, not the network again
await pause(); publish(SCOPE, 'v2');
out.online = { page: await A.get(SCOPE, nav) };
out.online.reachedForPage = reached.splice(0).map(r => r[0]);
out.online.app = await A.get(SCOPE + 'app.js');
out.online.engine = await A.get(SCOPE + 'engine.js');
out.online.reachedForFiles = reached.splice(0).map(r => r[0]);
out.online.copies = copyNames(SCOPE).length;
await pause(); out.online.video = await A.get(SCOPE + '?video=demo.mp4', nav);
await pause(); out.online.indexHtml = await A.get(SCOPE + 'index.html', nav);
reached.splice(0);

// 3. no internet: the kept copy, all of it
await pause(); net = 'down'; publish(SCOPE, 'v3');
out.offline = { page: await A.get(SCOPE, nav), app: await A.get(SCOPE + 'app.js'),
                said: A.said.splice(0), copies: copyNames(SCOPE).length };

// 4. a site that never answers: the kept copy, after WAIT_MS
net = 'hang';
let t0 = Date.now();
out.hang = { page: await A.get(SCOPE, nav) };
out.hang.ms = Date.now() - t0;
out.hang.app = await A.get(SCOPE + 'app.js');
A.said.splice(0);

// 5. a file the site no longer has: left out of the copy
await pause(); net = 'up'; publish(SCOPE, 'v4', { drop: ['follow.js'] });
out.gone = { page: await A.get(SCOPE, nav), kept: newest(SCOPE), follow: await A.get(SCOPE + 'follow.js'),
             copies: copyNames(SCOPE).length };

// 6. the site answers with an error: the old copy, whole
await pause(); publish(SCOPE, 'v5', { status: { 'engine.js': 500 } });
out.error = { page: await A.get(SCOPE, nav), app: await A.get(SCOPE + 'app.js'), said: A.said.splice(0),
              copies: copyNames(SCOPE).length };

// 7. the site has lost the page itself
await pause(); publish(SCOPE, 'v6', { drop: ['', 'index.html'] });
out.noPage = { page: await A.get(SCOPE, nav), copies: copyNames(SCOPE).length };
A.said.splice(0);

// 8. the site sends the page by a redirect: kept as a plain answer, which a
// page can be opened with (browsers refuse to open one with a redirect)
await pause(); publish(SCOPE, 'v7', { redirected: [''] });
out.redirect = { page: await A.get(SCOPE, nav) };

// 9. left to the browser
const LEFT = [
  ['a form sent', SCOPE + 'app.js', { method: 'POST' }],
  ['a recording', SCOPE + 'demo.mp4', {}],
  ['part of a file (a recording, seeking)', SCOPE + 'app.js', { headers: { Range: 'bytes=0-' } }],
  ['the README, opened', SCOPE + 'README.md', nav],
  ['this worker itself', SCOPE + 'sw.js', {}],
  ['a file with a query', SCOPE + 'app.js?v=2', {}],
  ['a page elsewhere on the site', ORIGIN + '/rig/index.html', nav],
  ['a file elsewhere on the site', ORIGIN + '/rig/app.js', {}],
  ['the detector model', SCOPE + D.MODELS['rtmo-s'].dir + 'model_fp16.onnx', {}],
  ['the runtime, no version', SCOPE + 'vendor/onnxruntime-web/ort.webgpu.min.mjs', {}],
  ['the runtime, latest', SCOPE + 'vendor/onnxruntime-web-latest/ort.webgpu.min.mjs', {}],
  ['the runtime, with a query', RT + 'ort.webgpu.min.mjs?import', {}],
  ['the runtime, a sub-folder', RT + 'esm/ort.min.mjs', {}],
  ["another tracker's runtime", OTHER + D.ORT_DIR + 'ort.webgpu.min.mjs', {}],
  ['a site named like this one', 'https://example.test.other.test/rig/multicam/' + D.ORT_DIR + 'ort.webgpu.min.mjs', {}],
  ['the runtime where the page once got it', 'https://cdn.jsdelivr.net/npm/onnxruntime-web@1.31.1/dist/ort.webgpu.min.mjs', {}],
];
out.left = [];
for (const [what, url, o] of LEFT) out.left.push([what, url, await A.get(url, o)]);

// 10. the runtime: from the copy detect.js keeps; the worker never keeps it
await pause(); net = 'up'; reached.splice(0);
out.rt = { first: await A.get(RT + 'ort.webgpu.min.mjs') };
out.rt.keptByWorker = !!(await caches.match(RT + 'ort.webgpu.min.mjs'));
const rtCache = await caches.open(D.RUNTIME_CACHE);
const RT_GOES = ['https://cdn.jsdelivr.net/npm/onnxruntime-web@1.31.1/dist/ort.webgpu.min.mjs',  // where the page once got it
                 SCOPE + 'vendor/onnxruntime-web-1.30.0/ort.webgpu.min.mjs'];                    // this tracker's, an older one
const RT_STAYS = [OTHER + D.ORT_DIR + 'ort.webgpu.min.mjs',                    // another tracker's on the site
                  SCOPE + 'inner/' + D.ORT_DIR + 'ort.webgpu.min.mjs'];         // one in a folder inside this one
for (const u of [...RT_GOES, ...RT_STAYS]) seed(rtCache, u);
reached.splice(0);
await D.keepRuntime([RT + 'ort.webgpu.min.mjs', RT + 'ort-wasm-simd-threaded.asyncify.wasm',
                     RT + 'ort-wasm-simd-threaded.asyncify.wasm', RT + 'ort.webgpu.min.mjs?import',
                     SCOPE + D.MODELS['rtmo-s'].dir + 'model_fp16.onnx', SCOPE + 'app.js',
                     'https://cdn.jsdelivr.net/npm/onnxruntime-web@1.31.1/dist/ort-wasm-simd-threaded.asyncify.mjs'], SCOPE);
out.rt.keptByPage = (await rtCache.keys()).map(r => r.url).sort();
out.rt.stays = RT_STAYS;
out.rt.fetchedToKeep = reached.splice(0).map(r => r[0]).sort();
await D.keepRuntime([RT + 'ort.webgpu.min.mjs'], SCOPE);
out.rt.fetchedAgain = reached.splice(0).map(r => r[0]);
net = 'down';
out.rt.offline = await A.get(RT + 'ort.webgpu.min.mjs');
out.rt.offlineWasm = await A.get(RT + 'ort-wasm-simd-threaded.asyncify.wasm');
out.rt.offlineNotKept = await A.get(RT + 'ort-wasm-simd-threaded.asyncify.mjs');

// 10b. the model: kept by the page (fetchModel), never by sw.js; this tracker's
// older ones, and copies from where the page once got it, let go; others stay
net = 'up';
const MS = D.modelUrl(D.MODELS['rtmo-s'], true, SCOPE);
site.set(MS, { body: 'model s', status: 200, type: 'application/octet-stream' });
const mCache = await caches.open(D.MODEL_CACHE);
const M_GOES = ['https://huggingface.co/Xenova/RTMO-s/resolve/d8c526187f341d287753831c9c8b1ecc4855bba1/onnx/model_fp16.onnx',
                SCOPE + 'vendor/rtmo-s-0000000/model_fp16.onnx'];
const M_STAYS = [D.modelUrl(D.MODELS['rtmo-t'], false, SCOPE),      // this tracker's other model
                 D.modelUrl(D.MODELS['rtmo-s'], true, OTHER)];      // another tracker's
for (const u of [...M_GOES, ...M_STAYS]) seed(mCache, u);
reached.splice(0);
const progress = [];
out.model = { ms: MS, stays: M_STAYS,
              bytes: Buffer.from(await D.fetchModel(MS, (got, total) => progress.push([got, total]), SCOPE)).toString() };
out.model.progress = progress;
out.model.reached = reached.splice(0).map(r => r[0]);
out.model.kept = (await mCache.keys()).map(r => r.url).sort();
net = 'down';
out.model.offline = await D.fetchModel(MS, null, SCOPE).then(b => Buffer.from(b).toString(), e => 'failed: ' + e.message);
out.model.reachedOffline = reached.splice(0).map(r => r[0]);

// 11. another copy of the tracker on the same site keeps its own copy
await pause(); net = 'up'; publish(OTHER, 'b1');
const B = worker(OTHER);
const aBefore = copyNames(SCOPE).length;
const tB0 = Date.now(); await B.fire('install'); const tB1 = Date.now();
await pause();
const tA0 = Date.now(); await A.get(SCOPE, nav); const tA1 = Date.now();
net = 'down';
out.two = { aBefore, a: copyNames(SCOPE).length, b: copyNames(OTHER).length,
            bPage: await B.get(OTHER, nav), aPage: await A.get(SCOPE, nav) };

// 12. a copy cut short (the disk full) is never opened, and goes at the next whole one
await pause(); net = 'up'; publish(SCOPE, 'v8');
putsLeft = 3;
out.cut = { page: await A.get(SCOPE, nav) };
putsLeft = Infinity;
out.cut.copies = copyNames(SCOPE).length;
net = 'down';
out.cut.offline = await A.get(SCOPE, nav);
out.cut.app = await A.get(SCOPE + 'app.js');
A.said.splice(0);

// 13. the page's side (offline.js): did this visit open from a kept copy?
const ctl = scope => ({ serviceWorker: { controller: {}, ready: Promise.resolve({ scope }) } });
const later = Date.now() + 1;
const when = d => (d instanceof Date ? d.getTime() : d);
out.from = {
  tA0, tA1, tB0, tB1,
  noWorkers: when(await O.openedFromCopy({}, caches, later)),
  notControlled: when(await O.openedFromCopy({ serviceWorker: { controller: null, ready: Promise.resolve({ scope: SCOPE }) } }, caches, later)),
  noCache: when(await O.openedFromCopy(ctl(SCOPE), null, later)),
  kept: when(await O.openedFromCopy(ctl(SCOPE), caches, later)),
  thisVisit: when(await O.openedFromCopy(ctl(SCOPE), caches, tA0)),
  other: when(await O.openedFromCopy(ctl(OTHER), caches, later)),
};
await pause(); net = 'up';
await A.get(SCOPE, nav);
out.cut.after = copyNames(SCOPE).length;

// 14. keepPage
const regs = [];
O.keepPage({ serviceWorker: { register: u => { regs.push(u); return Promise.resolve(); } } });
O.keepPage({});
O.keepPage({ serviceWorker: { register: () => Promise.reject(new Error('refused')) } });
await pause();
out.keepPage = regs;

// 15. nothing kept yet, and no internet: as if there were no worker
store.clear(); net = 'down';
const C = worker(SCOPE);
await C.fire('install');
out.none = { copies: copyNames(SCOPE).length, said: C.said.splice(0), page: await C.get(SCOPE, nav) };
console.log(JSON.stringify(out));
"""

with tempfile.TemporaryDirectory() as d:
    d = pathlib.Path(d)
    (d / "sw.mjs").write_text(SW_HARNESS)
    r = subprocess.run(["node", str(d / "sw.mjs"), str(WEB / "sw.js"), (WEB / "detect.js").as_uri(),
                        (WEB / "offline.js").as_uri(), json.dumps(sorted(JS))],
                       capture_output=True, text=True, timeout=120)
assert r.returncode == 0, f"node failed:\n{r.stderr[:2000]}"
W = json.loads(r.stdout)

print("\n7. the offline copy:")


def got_(answer, field):
    """A field of sw.js's answer; None when it left the request alone or its answer failed."""
    return (answer or {}).get(field)


assert re.search(r"\n\s*keepRuntime\(\);", JS["detect.js"]), "the detector no longer keeps its runtime when it starts"
assert re.search(r"\n\s*keepPage\(\);", JS["app.js"]) and "openedFromCopy()" in JS["app.js"], \
    "the page no longer asks for its offline copy, or no longer says when it opened from one"
SCOPE, RT = W["SCOPE"], W["RT"]
want = [""] + sorted(n for n in JS if n != "sw.js")          # the page, and every file but sw.js
I = W["install"]
got = sorted(u[len(SCOPE):] for u, _ in I["reached"])
assert got == want, f"installing kept {got}, not the page's files {want}"
assert all(c == "no-cache" for _, c in I["reached"]), \
    f"the page's files were taken from the browser's own cache, unchecked: {I['reached']}"
assert I["skipped"] and I["claimed"], "a new sw.js should take over at once, this visit included"
assert I["copies"] == 1, f"installing should make one copy, made {I['copies']}"
kept = {k[len(SCOPE):]: v for k, v in (I["kept"] or {}).items() if "?" not in k}
assert sorted(kept) == want and all(v == ("page v1" if k == "" else k + " v1") for k, v in kept.items()), kept
app_h, page_h = I["appHeaders"] or {}, I["pageHeaders"] or {}
for h in ("content-encoding", "content-length", "vary"):
    assert h not in app_h, f"the copy keeps {h!r}, which described the transfer, not the file"
assert app_h.get("content-type") == "text/javascript" and app_h.get("x-site") == "yes", \
    f"the copy should keep the site's own headers: {app_h}"
assert page_h.get("content-type") == "text/html; charset=utf-8", page_h
print(f"   installing keeps the page and its {len(want) - 1} files (all the folder has but sw.js),\n"
      "   each checked with the site, with the site's headers   OK")

O_ = W["online"]
assert got_(O_["page"], "body") == "page v2", f"the site answered, but the page was not its own: {O_['page']}"
assert sorted(u[len(SCOPE):] for u in O_["reachedForPage"]) == want, \
    f"opening the page should fetch each file once, and only those: {O_['reachedForPage']}"
assert got_(O_["app"], "body") == "app.js v2" and got_(O_["engine"], "body") == "engine.js v2", \
    f"the page's files should be the ones the site serves now: {O_['app']}, {O_['engine']}"
assert O_["reachedForFiles"] == [], \
    f"the page's files went to the network again, though just kept: {O_['reachedForFiles']}"
assert O_["copies"] == 1, f"older copies were not let go: {O_['copies']}"
assert got_(O_["video"], "body") == "page v2", f"the page with ?video= was not opened: {O_['video']}"
assert got_(O_["indexHtml"], "body") == "page v2", f"the page opened as index.html was not answered: {O_['indexHtml']}"
print("   the site answering: the page is what it serves now, its files from the copy just made\n"
      "   (also opened as index.html, or with ?video=)   OK")

F = W["offline"]
assert got_(F["page"], "body") == "page v2" and got_(F["app"], "body") == "app.js v2", \
    f"no internet: the kept copy should open, all of it: {F}"
assert any("opening the kept copy" in m for m in F["said"]), f"opening the kept copy should be logged: {F['said']}"
assert F["copies"] == 1, f"no internet should not change the copies: {F['copies']}"
wait_ms = int(re.search(r"const WAIT_MS = (\d+);", JS["sw.js"]).group(1))
assert 2000 <= wait_ms <= 8000, f"WAIT_MS {wait_ms}: long enough for a slow day, short enough not to keep an operator waiting"
H = W["hang"]
assert got_(H["page"], "body") == "page v2" and got_(H["app"], "body") == "app.js v2", f"a site that never answers: {H}"
assert 0.8 * wait_ms / 100 <= H["ms"] < wait_ms / 100 + 1000, \
    f"a site that never answers should be given up on after WAIT_MS ({wait_ms / 100:.0f} ms here), took {H['ms']} ms"
print(f"   no internet, or no answer within {wait_ms / 1000:g} s: the kept copy, all of it   OK")

G = W["gone"]
gone_files = {k[len(SCOPE):]: v for k, v in (G["kept"] or {}).items() if "?" not in k}
assert got_(G["page"], "body") == "page v4" and "follow.js" not in gone_files \
    and all(v.endswith("v4") for v in gone_files.values()), f"a file the site no longer has: {G}"
assert (G["follow"] or {}).get("status") == 404, \
    f"a file left out of the copy should come from the site (404 there): {G['follow']}"
E_ = W["error"]
assert got_(E_["page"], "body") == "page v4" and got_(E_["app"], "body") == "app.js v4" and E_["copies"] == 1, \
    f"the site answering with an error should leave the old copy whole, and open it: {E_}"
assert any("engine.js: the site answered 500" in m for m in E_["said"]), f"the site's error should be logged: {E_['said']}"
N_ = W["noPage"]
assert got_(N_["page"], "body") == "page v4" and N_["copies"] == 1, f"the site lost the page: {N_}"
R_ = W["redirect"]
assert got_(R_["page"], "body") == "page v7" and got_(R_["page"], "redirected") is False, \
    f"a page sent by a redirect was kept as one, which browsers refuse to open a page with: {R_}"
print("   a file the site no longer has is left out; an error, or the page itself missing,\n"
      "   opens the old copy; a redirect is kept as a plain answer   OK")

for what, url, ans in W["left"]:
    assert ans is None, f"{what} ({url}) should be left to the browser, but sw.js answered it: {ans}"
print(f"   {len(W['left'])} kinds of request left to the browser: recordings, other pages and sites, the model,\n"
      "   another tracker's runtime, and any runtime address that is not an exact version   OK")

T_ = W["rt"]
assert got_(T_["first"], "body") == "runtime ort.webgpu.min.mjs", f"sw.js should pass the runtime on: {T_['first']}"
assert not T_["keptByWorker"], "sw.js kept the runtime itself: only the page keeps it (detect.js), letting old versions go"
keep = sorted([RT + "ort-wasm-simd-threaded.asyncify.wasm", RT + "ort.webgpu.min.mjs"])
assert T_["keptByPage"] == sorted(keep + T_["stays"]), \
    f"the page should keep this version's runtime files it loaded, and let go of only its own older ones and those " \
    f"from where it once got them, not another tracker's on the site: {T_['keptByPage']}"
assert T_["fetchedToKeep"] == keep and T_["fetchedAgain"] == [], \
    f"the page should fetch each runtime file once to keep it, and not again: {T_['fetchedToKeep']}, then {T_['fetchedAgain']}"
assert got_(T_["offline"], "body") == "runtime ort.webgpu.min.mjs", \
    f"no internet: the runtime should come from the copy the page keeps: {T_['offline']}"
assert got_(T_["offlineWasm"], "type") == "application/wasm", \
    f"the runtime's .wasm must keep its type, or the browser will not start it: {T_['offlineWasm']}"
assert "failed" in (T_["offlineNotKept"] or {}), \
    f"a runtime file the page did not keep should go to the network (down here): {T_['offlineNotKept']}"
print("   the runtime: answered from the copy the page keeps (this version's files, once each),\n"
      "   never kept by sw.js itself   OK")

MO = W["model"]
assert MO["bytes"] == "model s" and MO["reached"] == [MO["ms"]], \
    f"the model should be fetched from the site, once: {MO['bytes']!r}, {MO['reached']}"
assert MO["progress"] and MO["progress"][-1][0] == len("model s"), f"loading the model should report progress: {MO['progress']}"
assert MO["kept"] == sorted([MO["ms"]] + MO["stays"]), \
    f"the page should keep the model, and let go of only its own older ones and those from where it once got " \
    f"them, not its other model or another tracker's: {MO['kept']}"
assert MO["offline"] == "model s" and MO["reachedOffline"] == [], \
    f"the kept model should load without the site: {MO['offline']!r}, {MO['reachedOffline']}"
PA = W["paths"]
assert PA["here"] == PA["detect"].rsplit("/", 1)[0] + "/", f"the page's folder should be detect.js's: {PA}"
assert PA["ortBase"] == PA["here"] + PA["ortDir"], f"the runtime should load from the page's own vendor/: {PA['ortBase']}"
for d, half, full in PA["models"]:
    assert (half, full) == (PA["here"] + d + "model_fp16.onnx", PA["here"] + d + "model.onnx"), \
        f"a model should load from the page's own vendor/: {half}, {full}"
print("   the model: kept by the page, which lets go of only its own older copies and those from\n"
      "   where it once got them; the runtime and models load from the page's own folder   OK")

TW = W["two"]
assert TW["aBefore"] == 1 and TW["a"] == 1 and TW["b"] == 1, f"two trackers on one site let go of each other's copies: {TW}"
assert got_(TW["bPage"], "body") == "page b1" and got_(TW["aPage"], "body") == "page v7", \
    f"each tracker on the site should open its own copy: {TW}"
CU = W["cut"]
assert got_(CU["page"], "body") == "page v7" and CU["copies"] == 2, f"a copy cut short: {CU}"
assert got_(CU["offline"], "body") == "page v7" and got_(CU["app"], "body") == "app.js v7", \
    f"a copy cut short (page v8) was opened: {CU}"
assert CU["after"] == 1, f"a copy cut short was not let go at the next whole one: {CU['after']} copies"
print("   two trackers on one site keep their own copies; a copy cut short is never opened   OK")

FR = W["from"]
assert FR["noWorkers"] is None and FR["notControlled"] is None and FR["noCache"] is None, \
    f"no worker, a page it does not control, or no cache: no note can be right: {FR}"
assert FR["kept"] is not None and FR["tA0"] <= FR["kept"] <= FR["tA1"], \
    f"the page should name the newest whole copy (made {FR['tA0']}..{FR['tA1']}), got {FR['kept']}"
assert FR["thisVisit"] is None, "a copy this visit made means the site answered: no note"
assert FR["other"] is not None and FR["tB0"] <= FR["other"] <= FR["tB1"], \
    f"the other tracker on the site should name its own copy: {FR}"
assert W["keepPage"] == ["./sw.js"], f"keepPage should ask for ./sw.js, once: {W['keepPage']}"
NO = W["none"]
assert NO["copies"] == 0 and any("no offline copy yet" in m for m in NO["said"]) and "failed" in (NO["page"] or {}), \
    f"nothing kept and no internet should be as if there were no sw.js: {NO}"
print("   the page notes when it opened from a kept copy, and when it was made; nothing kept and\n"
      "   no internet is as if there were no sw.js   OK")

print("\nALL CHECKS PASSED")
