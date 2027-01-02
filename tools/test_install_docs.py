#!/usr/bin/env python3
"""
The guides say what the scripts do, and the 3D graphic shows what the firmware expects.

Somebody who builds one of these has nothing else to go by.  A command that does not
exist, a version that setup.py does not install or a wire on the wrong pin is found by
nobody here, because nobody here starts from nothing any more.  So:

  1. every "flash <target>" in a guide, a VS Code task, setup.py or the graphic is a target
     of the build script it is written for, and every board can be flashed from VS Code;
     an option named behind setup.py is one that it has
  2. the versions in the guides are the ones setup.py installs
  3. every page is in the manual's list, and every link leads somewhere, down to the heading,
     and to a file that git takes along: one that .gitignore hides is there only on this computer
  4. the wires between the boards: the firmware's pins, the page's tables and the graphic
  5. the graphic's chapters all play, have their still picture and their button, every lead
     ends in its plug, every radio line comes to its antenna once and passes the others by,
     and each sentence stays long enough to be read (needs node; without it these are left out)

Run directly, or via tools/run_tests.sh with the rest.  An argument names another copy of
the project to check instead.
"""
import html
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

REPO = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent
MANUAL = REPO / "docs" / "manual"
SITE = "https://cbradburne.github.io/PTS/"           # where docs/ is published
LETTERS_A_SECOND = 20                                # what subtitles allow


def read(name):
    return (REPO / name).read_text(encoding="utf-8")


def fail_unless(ok, text):
    assert ok, text


# ---- 1. the commands -------------------------------------------------------------------
sh = set(re.findall(r"^        (\w+)\)\s+echo \"\$REPO/firmware/", read("tools/build.sh"), re.M))
bat = set(re.findall(r'^if /i "%~1"=="(\w+)" \(\s*\n\s*set "FQBN=', read("tools/build.bat"), re.M))
fail_unless({"hub", "hubeth", "sat", "amoled", "display", "teensy"} <= sh & bat,
            f"the build scripts' targets were not found: {sorted(sh)} and {sorted(bat)}")

GUIDES = ([f"docs/manual/{p.name}" for p in sorted(MANUAL.glob("*.html"))]
          + ["docs/index.html", "README.md", "libraries/README.md", "tools/setup.py",
             ".vscode/tasks.json", "docs/assets/build3d/scenes.js"])
commands = 0
for name in GUIDES:
    for script, target in re.findall(r"(build\.sh|build\.bat|%\(b\)s) +flash +([a-z]\w*)", read(name)):
        commands += 1
        known = {"build.sh": sh, "build.bat": bat}.get(script, sh & bat)
        fail_unless(target in known, f"{name}: 'flash {target}' is not a target of {script}")
fail_unless(commands > 30, f"only {commands} flash commands found in the guides: is this test reading them?")

tasks = json.loads(re.sub(r"^\s*//.*$", "", read(".vscode/tasks.json"), flags=re.M))["tasks"]
offered = set()
for task in tasks:
    mac, win = task["command"], task["windows"]["command"]
    fail_unless(mac.replace("python3 ", "").replace("build.sh", "build.bat").replace("/", "\\")
                == win.replace("py ", "", 1), f"VS Code's '{task['label']}' differs between Mac and Windows")
    fail_unless((REPO / mac.replace("python3 ", "").split()[0]).is_file(), f"{mac}: there is no such file")
    offered.update(re.findall(r" flash (\w+)", mac))
BOARDS = {"hub", "hubeth", "sat", "display", "amoled", "teensy"}
fail_unless(offered == BOARDS, f"VS Code's tasks flash {sorted(offered)}, the boards are {sorted(BOARDS)}")
options = set(re.findall(r'add_argument\("(--\w+)"', read("tools/setup.py")))
for name in GUIDES + ["pc_app/own_python.py", "pc_app/main.py"]:
    told = {o for words in re.findall(r"setup\.py((?: --\w+)+)", read(name)) for o in words.split()}
    fail_unless(told <= options, f"{name}: tools/setup.py has no {' '.join(sorted(told - options))}")
for name in ("README.md", "docs/manual/install.html", "tools/setup.py"):
    there = set(re.findall(r"flash +(\w+)", read(name)))
    fail_unless(BOARDS <= there, f"{name} does not say how to flash {sorted(BOARDS - there)}")
print(f"[1] {commands} flash commands, all of them real; VS Code's tasks flash every board")

# ---- 2. the versions -------------------------------------------------------------------
setup = read("tools/setup.py")
cli = re.search(r'^CLI_VERSION = "([\d.]+)"', setup, re.M).group(1)
esp, teensy = (re.search(rf'\("{b}",\s+"([\d.]+)"', setup).group(1) for b in ("esp32:esp32", "teensy:avr"))
oldest = ".".join(re.search(r"^OLDEST_PYTHON = \((\d+), (\d+)\)", setup, re.M).groups())
building, libs = read("docs/manual/building.html"), read("libraries/README.md")
fail_unless(f"<td>Arduino CLI</td><td>{cli}</td>" in building, f"building.html: the Arduino CLI is {cli} now")
for what, version, board in (("ESP32", esp, "esp32:esp32"), ("Teensy", teensy, "teensy:avr")):
    fail_unless(f"<td>{what} board package</td><td>{version}</td>" in building, f"building.html: the {what} package is {version} now")
    fail_unless(f"{board}@{version}" in building, f"building.html: the command by hand does not install {board} {version}")
    fail_unless(f"`{board}` {version}" in libs, f"libraries/README.md: the {what} package is {version} now")
for name, words in (("docs/manual/install.html", f"{oldest} or higher"), ("docs/manual/pc-app.html", f"Python {oldest} or newer"),
                    ("README.md", f"Python {oldest} or newer"), ("README.md", f"Python {oldest}+")):
    fail_unless(words in read(name), f"{name} does not say '{words}'")
fail_unless(all(cli in f for f in re.findall(r'"(arduino-cli_[^"]+)"', setup)), "setup.py fetches another Arduino CLI than it names")
print(f"[2] the guides name what setup.py installs: Arduino CLI {cli}, ESP32 {esp}, Teensy {teensy}, Python {oldest}")

# ---- 3. pages and links ----------------------------------------------------------------
pages = re.findall(r'href: "([\w-]+\.html)"', read("docs/manual/manual.js"))
there = {p.name for p in MANUAL.glob("*.html")}
fail_unless(set(pages) == there and len(pages) == len(set(pages)),
            f"manual.js and docs/manual differ: {sorted(set(pages) ^ there)}")


def anchors(path, seen={}):
    if path not in seen:
        t = path.read_text(encoding="utf-8")
        seen[path] = set(re.findall(r'\sid="([^"]+)"', t))
        if path.name == "wiring.html":                # and #display opens that chapter of the graphic
            seen[path] |= set(re.findall(r'\["(\w+)", "', re.search(r"^const ORDER = (.*)$", read("docs/assets/build3d/player.js"), re.M).group(1)))
        if path.suffix == ".md":                      # GitHub makes one of every heading
            seen[path] |= {re.sub(r"[^\w\- ]", "", h.lower()).strip().replace(" ", "-")
                           for h in re.findall(r"^#+ (.+)$", t, re.M)}
    return seen[path]


links, used = 0, set()
for name in [g for g in GUIDES if g.endswith((".html", ".md"))] + ["assets-src/build-animation/README.md"]:
    here, text = REPO / name, read(name)
    found = (re.findall(r"\]\(<?([^)>\s]+)>?\)", text) if name.endswith(".md")
             else [html.unescape(x) for x in re.findall(r'\s(?:href|src)="([^"]+)"', re.sub(r"<!--.*?-->", "", text, flags=re.S))])
    for link in found:
        if link.startswith(SITE):
            link, base = link[len(SITE):], REPO / "docs"
        elif urlparse(link).scheme or link.startswith("//"):
            continue                                  # somebody else's site: not ours to check here
        else:
            base = here.parent
        path, _, heading = unquote(link).partition("#")
        to = (base / path.split("?")[0]).resolve() if path else here
        to = to / "index.html" if to.is_dir() and (to / "index.html").is_file() else to
        fail_unless(to.exists(), f"{name}: the link '{link}' leads nowhere")
        if heading and to.suffix in (".html", ".md") and "multicam" not in to.parts:
            fail_unless(heading in anchors(to), f"{name}: '{link}': {to.name} has no such heading")
        links += 1
        used.add(to)
if shutil.which("git") and (REPO / ".git").exists():
    hidden = subprocess.run(["git", "check-ignore", "--stdin"], cwd=REPO, capture_output=True, text=True, encoding="utf-8",
                            input="\n".join(str(p.relative_to(REPO)) for p in sorted(used) if p != REPO)).stdout.split("\n")[:-1]
    fail_unless(not hidden, f"the pages use these, and .gitignore keeps them out of the project: {hidden}")
fail_unless(links > 150, f"only {links} links found: is this test reading them?")
print(f"[3] {len(pages)} pages in the manual's list; {links} links inside the project, all of them good")

# ---- 4. the wires ----------------------------------------------------------------------
pin = lambda name, file: int(re.search(rf"^\s*#define\s+{name}\s+(\d+)", read(file), re.M).group(1))
hub_tx, hub_rx = (pin(n, "firmware/esp32_hub_eth/esp32_hub_eth.ino") for n in ("DISP_TX_PIN", "DISP_RX_PIN"))
p4_tx, p4_rx = (pin(n, "firmware/esp32_display_p4/esp32_display_p4.ino") for n in ("HUB_TX_PIN", "HUB_RX_PIN"))
want = {f"IO{p4_tx}": f"IO{hub_rx}", f"IO{p4_rx}": f"IO{hub_tx}", "GND": "GND"}     # each one's TX on the other's RX

boards_js, scenes_js, wiring = read("docs/assets/build3d/boards.js"), read("docs/assets/build3d/scenes.js"), read("docs/manual/wiring.html")
P1 = json.loads(re.search(r"^const P1 = (\[.*?\]);", boards_js, re.M).group(1))      # from the left, seen from behind
drawn = {P1[int(k) - 1]: to for k, to in re.findall(r'\["\w+", (\d+), "(\w+)"(?:, \d+)?\]', re.search(r"const wires = \[(.*?)\]\.map", scenes_js).group(1))}
fail_unless(drawn == want, f"the graphic joins display and hub like this: {drawn}; the firmware wants {want}")
cells = [[re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td>(.*?)</td>", row, re.S)] for row in re.findall(r"<tr>(.*?)</tr>", wiring, re.S)]
table = {}
for row in cells:
    m = row and re.fullmatch(r"P1 socket, pin (\d+): (\w+)", row[0])
    if m:
        fail_unless(P1[len(P1) - int(m[1])] == m[2], f"wiring.html: pin {m[1]} of P1, counted from the IO52 end, is {P1[len(P1) - int(m[1])]}")
        table[m[2]] = row[1]
fail_unless(table == want, f"wiring.html joins display and hub like this: {table}; the firmware wants {want}")
power = {row[0].split(": ")[1]: row[1] for row in cells if row and row[0].startswith("RS485 socket")}
fail_unless(power == {"5V": "VBUS", "GND": "GND"}, f"wiring.html powers the display like this: {power}")
shown = dict(zip(("5V", "GND"), re.findall(r'\["\w+", \d+, "(\w+)", \d+\]', re.search(r"const power = \[(.*?)\]\.map", scenes_js).group(1))))
fail_unless(shown == power, f"the graphic powers the display like this: {shown}")

# The mount's plug for the round screen.  Its copper: 5 V, ground, the Teensy's transmit, its receive.
COMMS = ["VBUS", "GND", "RXD", "TXD"]
fail_unless(re.search(r"^#define\s+ESP_SERIAL\s+Serial6\b", read("firmware/teensy41_mount_ts3/teensy41_mount_ts3.ino"), re.M),
            "the Teensy no longer talks to the round screen on Serial6, which is where the circuit board's COMMS plug is")
shown = re.findall(r'"(\w+)"\]', re.search(r'four = \[(\["red".*?\])\]\.map', scenes_js).group(1))
fail_unless(shown == COMMS, f"the graphic wires COMMS as {shown}")
page = [row[1].split()[-1] for n in range(1, 5) for row in cells if row and row[0] == f"COMMS pin {n}"]
fail_unless(page == COMMS, f"wiring.html wires COMMS as {page}")
for n, name in enumerate(COMMS, 1):
    label = re.search(rf'pin\("{name}"\)\], "{name}", "([^"]*)"', scenes_js)
    fail_unless(label and f"pin {n}" in label[1], f"the graphic's label at {name} does not say pin {n}")
print(f"[4] display and hub: {', '.join(a + ' to ' + b for a, b in want.items())}; COMMS: {', '.join(COMMS)}")

# ---- 5. the chapters -------------------------------------------------------------------
if not shutil.which("node"):
    print("[5] node is not installed: the graphic's chapters were not played")
    print("ALL CHECKS PASSED")
    sys.exit(0)
JS = r"""
const fs = require("fs"), vm = require("vm"), D = process.argv[2] + "/docs/assets/build3d/";
const ink = new Proxy({}, { get: (o, k) => k in o ? o[k] : k === "measureText" ? s => ({ width: s.length * 10 }) : () => ({ addColorStop() {} }), set: (o, k, v) => (o[k] = v, true) });
globalThis.window = globalThis; globalThis.document = { createElement: () => ({ width: 1, height: 1, getContext: () => ink }) };
for (const f of ["engine", "boards", "pictures", "cases", "scenes", "player"]) vm.runInThisContext(fs.readFileSync(D + f + ".js", "utf8"), f + ".js");
const art = Object.fromEntries(Object.keys(PICTURES).map(k => [k, { width: 900, height: 560 }])), out = {};
const good = m => m.every(Number.isFinite), walk = (x, see) => { see(x); for (const k of x.kids || []) walk(k, see); };
/* How far a point is from a triangle, and from everything in the picture that is not itself a lead. */
const sub = (a, b) => a.map((v, k) => v - b[k]), dot = (a, b) => a.reduce((s, v, k) => s + v * b[k], 0), hit = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
function toLine(p, a, b) { const d = sub(b, a), q = sub(p, a), k = hit(dot(q, d) / (dot(d, d) || 1), 0, 1); return Math.hypot(...q.map((v, i) => v - k * d[i])); }
function toTriangle(p, a, b, c) {
  const u = sub(b, a), v = sub(c, a), w = sub(p, a), uu = dot(u, u), uv = dot(u, v), vv = dot(v, v), wu = dot(w, u), wv = dot(w, v), d = uu * vv - uv * uv;
  const s = (vv * wu - uv * wv) / d, r = (uu * wv - uv * wu) / d;
  return d > 1e-12 && s >= 0 && r >= 0 && s + r <= 1 ? Math.hypot(...w.map((q, i) => q - s * u[i] - r * v[i])) : Math.min(toLine(p, a, b), toLine(p, b, c), toLine(p, c, a));
}
function nearest(p, things) {
  let best = Infinity;
  for (const x of things) {
    const m = x.w, size = Math.hypot(m[0], m[1], m[2]), d = [p[0] - m[12], p[1] - m[13], p[2] - m[14]], q = [0, 4, 8].map(k => (d[0] * m[k] + d[1] * m[k + 1] + d[2] * m[k + 2]) / size ** 2);
    const f = x.shape.f, ids = x.shape.i, at = k => [f[8 * ids[k]], f[8 * ids[k] + 1], f[8 * ids[k] + 2]];
    if (!x.shape.ball) { const lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9]; for (let k = 0; k < f.length; k++) if (k % 8 < 3) { lo[k % 8] = Math.min(lo[k % 8], f[k]); hi[k % 8] = Math.max(hi[k % 8], f[k]); } x.shape.ball = [lo, hi]; }
    if (Math.hypot(...q.map((v, k) => v - hit(v, x.shape.ball[0][k], x.shape.ball[1][k]))) * size >= Math.min(best, 60)) continue;
    for (let k = 0; k < ids.length; k += 3) best = Math.min(best, toTriangle(q, at(k), at(k + 1), at(k + 2)) * size);
  }
  return best;
}
/* Every lead ends in something, or leaves the picture.  (A radio beam stops up to 3.1 mm short.) */
function loose(s, t) {
  const things = [], leads = [], look = (x, a) => { a *= x.a; if (a < 0.05) return; if (x instanceof B3D.Lead) { if (a > 0.95) leads.push(x); } else if (x.shape) things.push(x); x.kids.forEach(k => look(k, a)); };
  s.pose(t); s.root.place(); look(s.root, 1);
  seen += leads.length;
  for (const l of leads) for (const p of [l.points[0], l.points[l.points.length - 1]]) { const far = nearest(l.w ? B3D.M.point(l.w, p) : p, things) - l.r; if (far > 3.5 && far < 50) return `a lead hangs in the air ${far.toFixed(1)} mm from anything at ${t} s, at ${p.map(Math.round)}`; }
  return "";
}
/* A radio line meets its own antenna once, at the tip, and keeps clear of the others: as seen in a picture 1280 wide. */
const like = (a, b) => a.f.length === b.f.length && a.f.slice(0, 40).every((v, k) => v === b.f[k]), WHIPS = [BOARDS.whip(), BOARDS.whipBent()];
function beams(s, t, cam) {
  const lines = [], whips = [], look = (x, a) => { a *= x.a; if (a < 0.3) return; if (x.radio) lines.push(x); else if (x.shape) { const k = WHIPS.findIndex(w => like(w, x.shape)); if (k >= 0) whips.push([x, k]); } x.kids.forEach(q => look(q, a)); };
  look(s.root, 1); radio += lines.length;
  const draw = p => { const q = B3D.project(cam, 16 / 9, p); return [1280 * q[0], 720 * q[1]]; }, seen = p => p[0] > 0 && p[0] < 1280 && p[1] > 0 && p[1] < 720, far = (a, b) => Math.hypot(...sub(a, b));
  const rods = whips.map(([x, k]) => [[[0, 0, 0], [0, 0, 103]], [[0, 0, 0], [0, 0, 21.3], [0, 87.6, 21.3]]][k].map(p => x.where(p)));
  for (const l of lines) {
    const p = l.points, n = p.length, end = p[n - 1], flat = p.map(draw); let own = 0;
    for (let k = Math.ceil(n * 0.6); k < n; k++) if (far(p[k], end) > far(p[k - 1], end)) return `a radio line runs past its end and comes back, at ${t} s`;
    for (const rod of rods) {
      const r = rod.map(draw), tip = rod[rod.length - 1], mine = Math.min(far(p[0], tip), far(end, tip)) < 9; own += mine; if (!r.some(seen)) continue;
      const near = flat.map(q => seen(q) ? Math.min(...r.slice(1).map((b, k) => toLine(q, r[k], b))) : Infinity), times = near.filter((v, k) => v < 7 && !(near[k - 1] < 7)).length;
      if (mine ? times > 1 : Math.min(...near) < 12) return `a radio line ${times > 1 ? "touches an antenna " + times + " times" : "runs through an antenna that is not its own"}, at ${t} s`;
    }
    if (!own) return `a radio line belongs to no antenna, at ${t} s`;
  }
  return "";
}
let seen = 0, radio = 0;
for (const [name, make] of Object.entries(SCENES.all)) {
  const s = make(art); let bad = "";
  for (let t = 0; t <= s.seconds + 1e-6 && !bad; t += 0.25) {
    s.pose(t); s.root.place(); const c = s.cam(t);
    if (!good([...c.at, c.dist, c.yaw, c.pitch, c.fov])) bad = "the camera is nowhere at " + t;
    walk(s.root, x => { if (x.w && !good([...x.w])) bad = "a part is nowhere at " + t; });
    bad = bad || beams(s, t, c);
  }
  bad = bad || loose(s, s.still) || loose(s, s.seconds - 1);
  out[name] = { seconds: s.seconds, still: s.still, says: s.says, bad };
}
console.log(JSON.stringify({ order: BUILD3D.ORDER, out, seen, radio }));
"""
r = subprocess.run(["node", "-", str(REPO)], input=JS, capture_output=True, text=True, encoding="utf-8", timeout=120)
fail_unless(r.returncode == 0, f"the graphic's scripts do not run:\n{r.stderr[:2000]}")
told = json.loads(r.stdout)
order, chapters = [n for n, _ in told["order"]], told["out"]
fail_unless(sorted(order) == sorted(chapters), f"the player's chapters {order} are not the scenes' {sorted(chapters)}")
buttons = re.findall(r'data-show="(\w+)"', wiring)
fail_unless(set(buttons) <= set(order) and len(buttons) >= 5, f"wiring.html has buttons for {buttons}")
steps = re.findall(r'data-show="(\w+)" data-at="([\d.]+)"', wiring)
fail_unless([name for name, _ in steps] == ["wired", "mount"], f"wiring.html has buttons for single steps of {steps}")
for name, at in steps:                                          # a chapter that gets longer moves its steps
    spoken = [text for begin, text in chapters[name]["says"] if begin <= float(at) + 1][-1]
    fail_unless("resistor" in spoken, f"wiring.html shows the antenna resistor at {at} s of {name}, where it says: {spoken}")
fail_unless(re.findall(r'build3d/(\w+)\.js"', wiring) == ["engine", "boards", "pictures", "cases", "scenes", "player"],
            "wiring.html loads the graphic's scripts in another order than they need")
render = re.search(r"const all = (\[.*?\])", read("assets-src/build-animation/render.mjs")).group(1)
fail_unless(json.loads(render) == order, f"render.mjs films {render}, the player shows {order}")
for name in order:
    s = chapters[name]
    fail_unless(not s["bad"], f"{name}: {s['bad']}")
    fail_unless(0 <= s["still"] <= s["seconds"], f"{name}: its still picture is taken at {s['still']} s of {s['seconds']}")
    fail_unless((REPO / f"docs/assets/img/build3d/{name}.webp").is_file(), f"{name} has no still picture: render.mjs --stills")
    fail_unless(s["says"][0][0] == 0, f"{name} begins without a sentence")
    for k, (begin, text) in enumerate(s["says"]):
        end = s["says"][k + 1][0] if k + 1 < len(s["says"]) else s["seconds"]
        fail_unless(end > begin, f"{name}: the sentences are out of order at {begin} s")
        fail_unless(len(text) / (end - begin) <= LETTERS_A_SECOND,
                    f"{name}: nobody can read this in {end - begin:.1f} s: {text}")
fail_unless(told["seen"] >= 50 and told["radio"] >= 1000, f"only {told['seen']} leads and {told['radio']} radio lines were looked at")
print(f"[5] {len(order)} chapters play from end to end, every lead ends in its plug, every radio line comes to its antenna once, and every sentence can be read")
print("ALL CHECKS PASSED")
