"""The hub display's RUN button: the web app's Run, on the console.

Asked for on 2026-11-26, on the P4 display: a Run button on the per-camera
screen, looking like the web app's CLEAR / RUN / SET.  Neither hub display had
one; the PC app, the web app and the mount's own screen did.

1. The display could not see a run.  The mount reports one in STATUS byte [10],
   which the hub read for the phones but never passed on.  It now rides on every
   UPDATE_CAM as a seventh byte: DISP_RUN_UNKNOWN when the mount's STATUS has no
   byte [10], and a display reads a six-byte UPDATE_CAM (an older hub) the same.
2. What a press does is shared/disp_run.h, compiled here — and the same cases
   run through the web app's own toggleRun() in node must come out the same.
3. Both displays draw it from the same code: one size and one row with FOCUS,
   CLEAR and SET together on the centre line and RUN over the PAN / TILT stick
   (2026-12-04; the web app's row is CLEAR, RUN, SET); at rest a colour and an
   icon each (2026-12-03), armed and running in the web app's colours, read
   from its stylesheet rather than copied into this file.
4. The button shows what the MOUNT reports, not what was pressed: a run started
   from the PC app or a phone shows on the console, and a start that the mount
   refused never shows as running.  Since 2026-12-04 a run starts only when RUN
   is HELD five seconds, and a tap stops one: the code's shape is checked here,
   and tools/test_display_run_hold.py plays it on a clock.

Run directly, or via tools/run_tests.sh with the rest.
"""
import os, sys, pathlib, re, shutil, subprocess, tempfile, json
REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
from comms import protocol as P  # noqa: E402  the PC's own packet parser

SHARED = REPO / "firmware/shared"
PROTO = (SHARED / "protocol.h").read_text()
UART = (SHARED / "disp_uart.h").read_text()
WEB = (SHARED / "web_app.h").read_text()
HUB = (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text()
DISPLAYS = {
    "S3": REPO / "firmware/esp32_display",
    "P4": REPO / "firmware/esp32_display_p4",
}
SRC = {k: (d / "hub_display.cpp").read_text() for k, d in DISPLAYS.items()}
HDR = {k: (d / "hub_display.h").read_text() for k, d in DISPLAYS.items()}
INO = {"S3": (DISPLAYS["S3"] / "esp32_display.ino").read_text(),
       "P4": (DISPLAYS["P4"] / "esp32_display_p4.ino").read_text()}
TMP = pathlib.Path(tempfile.mkdtemp())


def code_only(src):
    """Comments out, so a sentence about a call is never taken for the call."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def body_of(src, signature):
    """The block whose opening starts with `signature`, skipping a forward
    declaration (a ';' before its '{')."""
    i = src.index(signature)
    while ";" in src[i:src.index("{", i)]:
        i = src.index(signature, i + 1)
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[i:k + 1]
    raise AssertionError(f"unbalanced braces after {signature!r}")


def define(src, name):
    m = re.search(rf"^#define\s+{name}\s+(0x[0-9A-Fa-f]+|\d+)\b", src, re.M)
    assert m, f"no #define {name}"
    return int(m.group(1), 0)


def mask(*bits):
    return sum(1 << b for b in bits)


# ---- 1. the run byte, hub to display -------------------------------------------
print("1. the mount's run, from its STATUS to the display:")
RUN_BYTE = define(PROTO, "STATUS_RUN_BYTE")
RUN_POS = define(PROTO, "STATUS_RUN_POSITIONS")
RUN_LA = define(PROTO, "STATUS_RUN_LOOK_AT")
UNKNOWN = define(UART, "DISP_RUN_UNKNOWN")
assert UNKNOWN not in (0, RUN_POS, RUN_LA, RUN_POS | RUN_LA), \
    f"DISP_RUN_UNKNOWN is {UNKNOWN:#x}, a value byte [10] can really take"
print(f"   DISP_RUN_UNKNOWN {UNKNOWN:#x} is no real byte [10]            OK")

upd = code_only(body_of(HUB, "static void disp_update_cam("))
m = re.search(r"uint8_t buf\[(\d+)\] = \{ mount_id, state, flags, \(uint8_t\)rssi, "
              r"cf, sat, run \};", upd)
assert m and m.group(1) == "7", \
    "the hub's UPDATE_CAM does not carry the run as its seventh byte"
st = code_only(body_of(HUB, "static void process_status_for_display("))
assert re.search(r"uint8_t run = \(pkt\.payload_len > STATUS_RUN_BYTE\) \? "
                 r"pkt\.payload\[STATUS_RUN_BYTE\]\s*: DISP_RUN_UNKNOWN;", st), \
    "the hub does not take the run from STATUS byte [10], or reads a short\n" \
    "    STATUS's byte [10] anyway — whatever follows the payload"
assert "disp_update_cam(mount_id, state, flags, msg.rssi, run);" in st, \
    "the run the hub read is not the one it sends"
print(f"   the hub sends STATUS byte [{RUN_BYTE}] as UPDATE_CAM byte 7         OK")

for k in DISPLAYS:
    disp = code_only(INO[k])
    case = disp[disp.index("case DISP_MSG_UPDATE_CAM:"):]
    case = case[:case.index("case DISP_MSG_", 10)]
    assert "(len >= 7) ? d[6] : DISP_RUN_UNKNOWN" in case, \
        f"the {k} display reads a seventh byte an older hub never sends"
    assert "uint8_t run = DISP_RUN_UNKNOWN" in HDR[k] and \
           re.search(r"uint8_t\s+run\s+= DISP_RUN_UNKNOWN;", HDR[k]), \
        f"the {k} display's run does not start unknown"
print("   both displays read six bytes as 'unknown', not 'idle'  OK")

# ---- 2. what a press does: shared/disp_run.h, against the web app -------------
print("\n2. what a press does — shared/disp_run.h, compiled here:")
cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
assert cxx, "no C++ compiler"
(TMP / "d.cpp").write_text(r'''
#include <stdio.h>
#include "disp_run.h"
static const char *NAME[] = { "STOP", "START_POSITIONS", "START_LOOK_AT",
                              "OFFLINE", "OLD_FIRMWARE", "TOO_FEW", "NO_SUBJECT" };
int main() {
    int conn, run, la, occ, subj, pre;
    while (scanf("%d %d %d %d %d %d", &conn, &run, &la, &occ, &subj, &pre) == 6) {
        DispRunDecision d = disp_run_decide(conn != 0, (uint8_t)run, la != 0,
                                            (uint16_t)occ, (int8_t)subj, (uint8_t)pre);
        printf("%s %d %d %d %d %d\n", NAME[(int)d.act], d.payload[0], d.payload[1],
               d.payload[2], d.payload[3], disp_run_active((uint8_t)run) ? 1 : 0);
    }
}
''')
r = subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                    "-I", str(SHARED), str(TMP / "d.cpp"), "-o", str(TMP / "d")],
                   capture_output=True, text=True)
assert r.returncode == 0, f"disp_run.h does not compile on its own:\n{r.stderr[:2000]}"


def decide(cases):
    lines = [f"{int(c['conn'])} {c['run']} {int(c['la'])} {c['occ']} {c['subj']} {c['pre']}"
             for c in cases]
    out = subprocess.run([str(TMP / "d")], input="\n".join(lines) + "\n",
                         capture_output=True, text=True, check=True).stdout.split("\n")
    res = []
    for line in out[:len(cases)]:
        f = line.split()
        res.append((f[0], tuple(int(x) for x in f[1:5]), f[5] == "1"))
    return res


def case(conn=True, run=0, la=False, occ=0, subj=-1, pre=2):
    return dict(conn=conn, run=run, la=la, occ=occ, subj=subj, pre=pre)


CASES = [
    # (case, the act, the look-at payload) — the web app's toggleRun, by hand
    (case(conn=False, run=UNKNOWN),                   "OFFLINE", None),
    (case(conn=False, run=RUN_POS),                   "OFFLINE", None),
    (case(run=RUN_POS, occ=mask(0, 1)),               "STOP", None),
    (case(run=RUN_LA, la=True, subj=1),               "STOP", None),
    (case(run=UNKNOWN, occ=mask(0, 1)),               "OLD_FIRMWARE", None),
    (case(run=0, la=True, subj=3, pre=4),             "START_LOOK_AT", (3, 0, 4, 1)),
    (case(run=0, la=True, occ=mask(2, 5), pre=0),     "START_LOOK_AT", (2, 0, 2, 1)),
    (case(run=0, la=True),                            "NO_SUBJECT", None),
    (case(run=0, occ=mask(7)),                        "TOO_FEW", None),
    (case(run=0, occ=mask(0, 9)),                     "START_POSITIONS", None),
    # Only the ten position slots count: bits above them are not positions.
    (case(run=0, occ=mask(3, 10, 11, 15)),            "TOO_FEW", None),
]
got = decide([c for c, _, _ in CASES])
for (c, act, pl), (gact, gpl, _) in zip(CASES, got):
    assert gact == act, f"{c}: {gact}, expected {act}"
    if pl is not None:
        assert gpl == pl, f"{c}: look-at payload {gpl}, expected {pl} " \
                          "(subject, ◄ first, the slider preset, repeat)"
print(f"   {len(CASES)} cases, each decided as the web app decides     OK")

# Every occupancy, positions mode: a run needs two stored positions of the ten.
occs = list(range(1 << 12))
res = decide([case(run=0, occ=o) for o in occs])
for o, (gact, _, _) in zip(occs, res):
    want = "START_POSITIONS" if bin(o & 0x3FF).count("1") >= 2 else "TOO_FEW"
    assert gact == want, f"occupancy {o:#06x}: {gact}, expected {want}"
print(f"   all {len(occs)} occupancies: two of the ten positions to run     OK")

# disp_run_active: the bits, and never the sentinel.
act = decide([case(run=v) for v in (0, RUN_POS, RUN_LA, RUN_POS | RUN_LA, UNKNOWN, 0x04)])
assert [a for _, _, a in act] == [False, True, True, True, False, False], \
    f"run byte -> running: {[a for _, _, a in act]}"
print("   'running' is byte [10]'s two run bits, never 0xFF     OK")

print("\n   the same cases through web_app.h's toggleRun, in node:")
if not shutil.which("node"):
    print("   node not installed — skipped")
else:
    def js_const(name):
        mm = re.search(rf"^const {name}\s*=[^;]*;", WEB, re.M)
        assert mm, name
        return mm.group(0)
    FLAG_LA = define(PROTO, "FLAG_HAS_SLIDER") | define(PROTO, "FLAG_LOOK_AT_MODE")
    js = "\n".join([js_const(n) for n in (
        "CMD_JOG", "CMD_START_LOOK_AT_MOVE", "CMD_START_RUN", "CMD_STOP_RUN",
        "STATUS_RUN_POSITIONS", "STATUS_RUN_LOOK_AT", "NUM_SLOTS", "FLAG_HAS_SLIDER",
        "FLAG_LOOK_AT_MODE")] + [
        "let _ptPreset = 2, _szPreset = 2;", "let _seq = 0;",
        body_of(WEB, "function nextSeq("), body_of(WEB, "function crc16("),
        body_of(WEB, "function buildPkt("), body_of(WEB, "function clamp("),
        body_of(WEB, "function mkJog("), body_of(WEB, "function mkStartLookAtMove("),
        body_of(WEB, "function camIsLookAt("), body_of(WEB, "function camRunning("),
        body_of(WEB, "function toggleRun("),
        r"""
let camSt = {}; const sent = [], toasts = [];
function wsSend(b) { sent.push(Array.from(b)); }
function toast(m) { toasts.push(m); }
function camName(i) { return 'CAM ' + i; }
const out = [];
for (const c of JSON.parse(require('fs').readFileSync(process.argv[2]))) {
    sent.length = 0; toasts.length = 0;
    camSt[1] = c;
    toggleRun(1);
    out.push({sent: sent.slice(), toasts: toasts.slice()});
}
console.log(JSON.stringify(out));
"""])
    (TMP / "run.js").write_text(js)
    web_cases = [dict(connected=c["conn"], runFlags=None if c["run"] == UNKNOWN else c["run"],
                      flags=FLAG_LA if c["la"] else 0, slotOccupied=c["occ"],
                      activeLaSubject=c["subj"], activeSlPreset=c["pre"])
                 for c, _, _ in CASES]
    (TMP / "cases.json").write_text(json.dumps(web_cases))
    r = subprocess.run(["node", str(TMP / "run.js"), str(TMP / "cases.json")],
                       capture_output=True, text=True)
    assert r.returncode == 0, f"node failed:\n{r.stderr[:1500]}"

    def cmd_value(name):
        mm = re.search(rf"\b{name}\s*=\s*(0x[0-9A-Fa-f]+)", PROTO)
        assert mm, f"no {name} in protocol.h"
        return int(mm.group(1), 16)

    CMD_ACT = {cmd_value("CMD_STOP_RUN"): "STOP",
               cmd_value("CMD_START_RUN"): "START_POSITIONS",
               cmd_value("CMD_START_LOOK_AT_MOVE"): "START_LOOK_AT"}

    def web_act(res):
        """The web app's result in disp_run.h's words."""
        if res["sent"]:
            p = P.parse_packet(bytes(res["sent"][0]))   # framing and CRC, the PC's way
            act = CMD_ACT.get(int(p.cmd), f"sent {int(p.cmd):#x}")
            return act, tuple(p.payload) if act == "START_LOOK_AT" else None
        t = " ".join(res["toasts"])
        for word, act in (("offline", "OFFLINE"), ("firmware", "OLD_FIRMWARE"),
                          ("subject", "NO_SUBJECT"), ("two or more", "TOO_FEW")):
            if word in t:
                return act, None
        return f"toast {t!r}", None

    for (c, _, _), (gact, gpl, _), wres in zip(CASES, got, json.loads(r.stdout)):
        wact, wpl = web_act(wres)
        assert gact == wact, f"{c}: the display does {gact}, the web app {wact} ({wres})"
        if wpl is not None:
            assert gpl == wpl, f"{c}: the display sends {gpl}, the web app {wpl}"
    print(f"   {len(CASES)} of {len(CASES)} the same as the phone's Run            OK")

# ---- 3. drawn the same on both displays, as the web app draws it ---------------
print("\n3. the row, on both displays:")
RUN_CODE = {}
for k, src in SRC.items():
    code = code_only(src)
    assert '#include "../shared/disp_run.h"' in src, f"the {k} display decides for itself"
    assert re.search(r'_det_run_btn = make_action_button\(_scr_detail, LV_SYMBOL_REFRESH, "RUN", '
                     r'nullptr,\s*&_det_run_lbl\);', code), \
        f"the {k} display has no RUN button"
    assert re.search(r"for \(lv_event_code_t c : \{ LV_EVENT_PRESSED, LV_EVENT_RELEASED, "
                     r"LV_EVENT_PRESS_LOST \}\)\s*lv_obj_add_event_cb\(_det_run_btn, ev_detail_run, c, "
                     r"nullptr\);", code) and "LV_EVENT_CLICKED" not in body_of(code, "static void ev_detail_run("), \
        f"the {k} display's RUN is not worked by the press and the lift"
    D, todo = {}, {}
    for name in ("JOY_SIZE", "JOY_PT_X", "HSL_X", "HSL_W", "DET_BTN_W", "DET_BTN_H",
                 "DET_BTN_Y", "DET_BTN_GAP", "DET_CLEAR_X", "DET_SET_X", "DET_RUN_X"):
        mm = re.search(rf"^#define\s+{name}\s+(.+?)\s*(?://.*)?$", src, re.M)
        assert mm, f"{k}: no #define {name}"
        todo[name] = mm.group(1)
    while todo:   # each once the ones it is written in terms of are known
        ready = [n for n, e in todo.items() if set(re.findall(r"\b[A-Z_][A-Z0-9_]+\b", e)) <= set(D)]
        assert ready, f"{k}: {sorted(todo)} are written in terms of something else"
        for n in ready:
            D[n] = int(eval(todo.pop(n).replace("/", "//"), {}, dict(D)))

    def geom(name, kind):
        mm = re.search(rf"lv_obj_set_{kind}\({name},\s*([^,]+),\s*([^)]+)\);", code)
        assert mm, f"{k}: no lv_obj_set_{kind} for {name}"
        return tuple(int(eval(g.strip().replace("/", "//"), {}, dict(D))) for g in mm.groups())

    box = {b: geom(f"_det_{b}_btn", "pos") + geom(f"_det_{b}_btn", "size")
           for b in ("focus", "clear", "run", "set")}
    sizes = {b: v[2:] for b, v in box.items()}
    assert len(set(sizes.values())) == 1, f"{k}: one row, different sizes: {sizes}"
    assert len({v[1] for v in box.values()}) == 1, f"{k}: the row is not one row: {box}"
    order = sorted(box, key=lambda b: box[b][0])
    assert order == ["focus", "clear", "set", "run"], \
        f"{k}: left to right the row reads {order}, not FOCUS, CLEAR, SET, RUN"
    for a, b in zip(order, order[1:]):
        assert box[a][0] + box[a][2] < box[b][0], f"{k}: {a} and {b} overlap: {box}"
    # CLEAR and SET side by side, the pair on the centre line...
    assert box["set"][0] - (box["clear"][0] + box["clear"][2]) == D["DET_BTN_GAP"], \
        f"{k}: CLEAR and SET are not side by side: {box}"
    pair_centre = (box["clear"][0] + box["set"][0] + box["set"][2]) / 2
    assert pair_centre == 400, f"{k}: CLEAR and SET are centred at x={pair_centre}, not the centre line"
    # ...and RUN over the PAN / TILT stick, above its label, the pair clear of it.
    jm = re.search(r"build_joystick_widget\(_scr_detail, ([^,]+), ([^,]+), &_joy_pt,", code)
    assert jm, f"{k}: no PAN / TILT stick"
    jx, jy = (int(eval(g.strip().replace("/", "//"), {}, dict(D))) for g in jm.groups())
    run_centre = box["run"][0] + box["run"][2] / 2
    assert run_centre == jx + D["JOY_SIZE"] / 2, \
        f"{k}: RUN is centred at x={run_centre}, the PAN / TILT stick at x={jx + D['JOY_SIZE'] / 2}"
    _, label_y = geom("jlbl_pt", "pos")
    assert box["run"][1] + box["run"][3] < label_y < jy, \
        f"{k}: RUN (y={box['run'][1]}..{box['run'][1] + box['run'][3]}) runs into the stick's " \
        f"label at y={label_y}"
    assert box["set"][0] + box["set"][2] < jx, f"{k}: SET runs into the PAN / TILT stick at x={jx}"
    # The code that decides and draws RUN, for the parity check below.
    start = src.index("// ── RUN — the web app's and the PC app's")
    RUN_CODE[k] = src[start:src.index("\n}\n", src.index("static void ev_detail_run(")) + 3]
    # ...and the row's looks and the helpers that build and colour it.
    start = src.index("// The detail screen's action row")
    RUN_CODE[k] += src[start:src.index("\n}\n", src.index("static lv_obj_t *make_action_button(")) + 3]
    print(f"   {k}: FOCUS | CLEAR SET | RUN, {sizes['run'][0]}x{sizes['run'][1]}, the pair on "
          f"x=400, RUN over the stick on x={run_centre:.0f}  OK")
assert RUN_CODE["S3"] == RUN_CODE["P4"], \
    "the two displays' RUN code has drifted apart — port the change to both"
print("   the same RUN code in both files                    OK")

# The colours: the web app's stylesheet, resolved, against the display's looks.
css_var = dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{3,6})", WEB))


def rgb(v):
    v = v.strip()
    if v.startswith("var(--"):
        v = css_var[v[6:-1]]
    v = v.lstrip("#")
    if len(v) == 3:
        v = "".join(ch * 2 for ch in v)
    return int(v, 16)


def css_rule(selector):
    mm = re.search(re.escape(selector) + r"\{([^}]*)\}", WEB)
    assert mm, f"no {selector} in the web app's stylesheet"
    decl = dict(re.findall(r"([a-z-]+):([^;]+);", mm.group(1)))
    border = decl["border"].split() if "border" in decl else None
    out = {}
    if "background" in decl:
        out["bg"] = rgb(decl["background"])
    if "border-color" in decl:
        out["border"] = rgb(decl["border-color"])
    if border:
        out["border"] = rgb(border[-1])
        out["border_w"] = int(border[0].rstrip("px"))
    if "color" in decl:
        out["text"] = rgb(decl["color"])
    return out


base = css_rule(".ctrl-btn")
want = {
    "DET_LOOK_IDLE": base,
    "DET_LOOK_ARMED": {**base, **css_rule(".ctrl-btn.armed")},
    "DET_LOOK_CLEAR": {**base, **css_rule(".ctrl-btn.clear-armed")},
    "DET_LOOK_RUNNING": css_rule(".cam-btn.running"),
}
src = SRC["S3"]
CDEF = {n: int(v, 16) for n, v in re.findall(r"^#define\s+(C_[A-Z0-9_]+)\s+0x([0-9A-Fa-f]+)",
                                             src, re.M)}
for look, w in want.items():
    mm = re.search(rf"static const BtnLook {look}\s*=\s*\{{\s*([^}}]+)\}};", src)
    assert mm, f"no {look}"
    vals = [v.strip() for v in mm.group(1).split(",")]
    have = dict(zip(("bg", "border", "text", "icon", "border_w"),
                    [CDEF[v] if v in CDEF else int(v, 0) for v in vals]))
    for key, value in w.items():
        assert have[key] == value, \
            f"{look}.{key} is {have[key]:#08x}, the web app's is {value:#08x}"
print("   rest, armed SET, armed CLEAR, running: the web app's colours   OK")


# At rest CLEAR, RUN and SET are three colours and three icons, so they read
# apart in the middle of an event: asked for 2026-12-03, when the row was four
# grey buttons alike ("too dull / boring / similar").  The states above stay the
# web app's.  FOCUS, the fourth, became the Positions screen's crosshair, bare
# (test_display_focus_button.py).
def look(name, src=SRC["S3"]):
    mm = re.search(rf"static const BtnLook {name}\s*=\s*\{{\s*([^}}]+)\}};", src)
    assert mm, f"no {name}"
    vals = [v.strip() for v in mm.group(1).split(",")]
    return dict(zip(("bg", "border", "text", "icon", "border_w"),
                    [CDEF[v] if v in CDEF else int(v, 0) for v in vals]))


ROW = {  # button: its icon at rest, its look at rest, its word
    "clear": ("LV_SYMBOL_TRASH",   "DET_LOOK_QUIET", "CLEAR"),
    "run":   ("LV_SYMBOL_REFRESH", "DET_LOOK_RUN",   "RUN"),
    "set":   ("LV_SYMBOL_SAVE",    "DET_LOOK_SET",   "SET"),
}
for k, src in SRC.items():
    code = code_only(src)
    for b, (icon, rest, word) in ROW.items():
        cb = "nullptr" if b == "run" else f"ev_detail_{b}"      # RUN: press and lift, above
        assert re.search(rf'_det_{b}_btn = make_action_button\(_scr_detail, {icon}, "{word}", '
                         rf'{cb},\s*&_det_{b}_lbl\);', code), \
            f"{k}: {word} is not built with its icon ({icon})"
        assert f"det_btn_look(_det_{b}_btn, {rest});" in code, f"{k}: {word} does not rest in {rest}"
rest = {b: look(r) for b, (_, r, _) in ROW.items()}
for key in ("bg", "border"):
    seen = {b: f"{v[key]:#08x}" for b, v in rest.items()}
    assert len(set(seen.values())) == 3, f"two of the row rest in the same {key}: {seen}"
for b in ("run", "set"):
    assert rest[b]["border_w"] == 2 and rest[b]["text"] == 0xFFFFFF, \
        f"{b}: the coloured two are a 2 px border and a white word"
print("   at rest: three colours, three icons                  OK")

# Back to rest after every state, with the icon the state hid.  Grey (IDLE) is
# for a moment only: a refusal on RUN, and SET standing in as CANCEL.
for k, src in SRC.items():
    code = code_only(src)
    cs = body_of(code, "static void det_cancel_set(")
    assert "det_btn_look(_det_set_btn, DET_LOOK_SET);" in cs and \
           "det_btn_icon(_det_set_btn, LV_SYMBOL_SAVE);" in cs, \
        f"{k}: a cancelled SET does not go back to its blue and its icon"
    cc = body_of(code, "static void det_cancel_clear(")
    for need in ("det_btn_look(_det_clear_btn, DET_LOOK_QUIET);",
                 "det_btn_icon(_det_clear_btn, LV_SYMBOL_TRASH);",
                 "det_btn_look(_det_set_btn, DET_LOOK_SET);",
                 "det_btn_icon(_det_set_btn, LV_SYMBOL_SAVE);"):
        assert need in cc, f"{k}: a cancelled CLEAR leaves the row without {need}"
    rr = body_of(code, "static void det_refresh_run(")
    assert "on ? DET_LOOK_RUNNING : DET_LOOK_RUN" in rr and \
           "on ? LV_SYMBOL_STOP : LV_SYMBOL_REFRESH" in rr, f"{k}: RUN's two looks are not its own"
    call = "det_btn_look(_det_set_btn, DET_LOOK_IDLE);"
    assert code.count(call) == body_of(code, "static void ev_detail_clear(").count(call) == 1, \
        f"{k}: _det_set_btn turns grey outside ev_detail_clear()"
    run = code[code.index("static DispRunDecision det_run_decide("):]
    run = run[:run.index("static void ev_detail_clear(")]
    assert run.count("DET_LOOK_IDLE") == \
           body_of(code, "static void det_run_refuse(").count("DET_LOOK_IDLE") == 1, \
        f"{k}: _det_run_btn turns grey outside det_run_refuse()"
    assert "det_btn_look(_det_clear_btn, DET_LOOK_IDLE);" not in code, f"{k}: CLEAR rests grey"
print("   back to rest after each state; grey only for a moment          OK")

# ---- 4. it shows the mount's run, not the last tap -----------------------------
print("\n4. what the button shows:")
for k, src in SRC.items():
    code = code_only(src)
    refresh = body_of(code, "static void det_refresh_run(")
    assert "disp_run_active(_cam[_detail_cam].run)" in refresh, \
        f"{k}: RUN is not drawn from what the mount reports"
    ev = body_of(code, "static void ev_detail_run(")
    assert "det_btn_look(_det_run_btn" not in ev and "_det_run_lbl" not in ev and \
           "det_btn_icon(_det_run_btn" not in ev, \
        f"{k}: a press redraws RUN itself, so a start the mount ignored shows as running"
    send = body_of(code, "static void det_run_send(")
    assert all(c in send for c in ("CMD_STOP_RUN", "CMD_START_RUN", "CMD_START_LOOK_AT_MOVE"))
    # Two places send, each after deciding again: the lift of a tap on a run
    # (a stop and nothing else), and the hold's end (a start and nothing else).
    assert code.count("det_run_send(") == 3, f"{k}: RUN sends from somewhere new"
    assert "if (d.act == DispRunAct::STOP) det_run_send(i, d);" in ev, \
        f"{k}: the lift of a tap can send something other than a stop"
    done = body_of(code, "static void det_run_hold_done(")
    assert re.search(r"if \(d\.act == DispRunAct::START_POSITIONS \|\| d\.act == "
                     r"DispRunAct::START_LOOK_AT\) \{\s*det_run_send\(i, d\);", done), \
        f"{k}: the end of a hold can send something other than a start"
    tick = body_of(code, "static void run_hold_tick(")
    assert code.count("det_run_hold_done();") == 1 and \
           "if (down >= RUN_HOLD_MS) { det_run_hold_done(); return; }" in tick, \
        f"{k}: a run can start before RUN has been held RUN_HOLD_MS"
    assert re.search(r"^#define RUN_HOLD_MS\s+5000\b", src, re.M), f"{k}: the hold is not five seconds"
    upd = body_of(code, "void hub_ui_update_cam(")
    assert "_cam[i].run          = run;" in upd and \
        re.search(r"if \(_cam\[i\]\.run != old_run && _detail_cam == i\) det_refresh_run\(\);",
                  upd), f"{k}: RUN does not change when the mount's report does"
    gone = body_of(code, "void hub_ui_set_disconnected(")
    assert "_cam[i].run = DISP_RUN_UNKNOWN;" in gone, \
        f"{k}: an offline mount keeps showing the run it had"
    switch = body_of(code, "static void det_switch_cam(")
    assert "det_refresh_run();" in switch, f"{k}: RUN shows the last camera's run"
print("   drawn from the mount's report; a press only sends     OK")
print("   a start only at the end of a 5 s hold, a stop on a tap's lift  OK")
print("   follows each report, a camera switch and a disconnect OK")

print("\nALL CHECKS PASSED")
