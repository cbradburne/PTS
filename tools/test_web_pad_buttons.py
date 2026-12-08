"""The web app's game-controller buttons do what the P4 display's do.

Colin, 2026-12-08.  The phone app read a Bluetooth pad's sticks and triggers
only; its buttons did nothing.  They now follow the P4 display
(esp32_display_p4/hub_display.cpp, pad_buttons()), so a controller works the
same on either tier:

  Cross / A          one autofocus on the selected camera
  L1 / R1            previous / next CONNECTED camera, wrapping; the camera the
                     pad was moving gets its zero jog first
  D-pad up / down    pan/tilt speed preset +1 / -1, held to 1..4
  D-pad right / left slider/zoom speed preset +1 / -1, dormant without a slider

A press acts once (held is not pressed again), and a button already held when
the pad is first read is not a press.

This runs web_app.h's own functions in node, with the page around them stubbed.
"""
import json, pathlib, re, shutil, subprocess, sys

REPO = pathlib.Path(__file__).resolve().parent.parent
WEB = (REPO / "firmware/shared/web_app.h").read_text()
P4 = (REPO / "firmware/esp32_display_p4/hub_display.cpp").read_text()


def body_of(src, signature):
    i = src.index(signature)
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


# The P4 still maps what this mirrors; if it changes, this should too.
p4 = body_of(P4, "static void pad_buttons(")
for want in ("PAD_BTN_L1) pad_step_cam(-1)", "PAD_BTN_R1) pad_step_cam(+1)",
             "PAD_BTN_SOUTH", "PAD_BTN_UP)    pad_speed(cam, GROUP_PAN_TILT, +1)",
             "PAD_BTN_DOWN)  pad_speed(cam, GROUP_PAN_TILT, -1)",
             "PAD_BTN_RIGHT) pad_speed(cam, GROUP_SLIDER_ZOOM, +1)",
             "PAD_BTN_LEFT)  pad_speed(cam, GROUP_SLIDER_ZOOM, -1)"):
    assert want in p4, f"the P4's pad_buttons() no longer has {want!r}: re-check the web app's map"
print("   the P4's button map is still the one mirrored here     OK")

if not shutil.which("node"):
    print("node not installed: skipping the web app run.")
    print("\nALL CHECKS PASSED")
    sys.exit(0)

consts = re.search(r"^const PAD_CROSS[^;]*;", WEB, re.M)
assert consts, "PAD_* button constants not found in web_app.h"
js = "\n".join([
    "const NUM_MOUNTS = 5;", consts.group(0),
    "let _padPrev = null, _padDrive = false, selCam = 1;",
    "const _jr = {x: 0, y: 0}, _jl = {x: 0, y: 0};",
    body_of(WEB, "function _padHeld("), body_of(WEB, "function _padStopDrive("),
    body_of(WEB, "function _padStepCam("), body_of(WEB, "function _padSpeed("),
    body_of(WEB, "function _padButtons("), body_of(WEB, "function camAutofocus("),
    body_of(WEB, "function presetDialLive("),
    r"""
let camSt, linked, log;
function camHasSlider(c) { return !!camSt[c].slider; }
function camLinkState(c) { return camSt[c].connected && linked[c] ? 'ready' : 'off'; }
function bmdAutofocus() { return [1]; }
function camSend(m) { log.push('af ' + m); }
function setPreset(w, v, send) { log.push(w + ' ' + v + (send ? ' sent' : '')); }
function selectCam(i) { selCam = i; log.push('sel ' + i); }
function _sendJog(force) { log.push('stop ' + selCam + ' ' + _jr.x + _jr.y + _jl.x + _jl.y); }
function _padToast(m) { log.push('toast'); }
function camName(i) { return 'CAM ' + i; }
const document = { querySelectorAll() { return []; } };
function focusCamOf() { return 0; }

const pad = held => ({ buttons: Array.from({length: 17}, (_, i) =>
                       ({pressed: held.includes(i), value: held.includes(i) ? 1 : 0})) });
const out = {};
function run(name, setup, frames) {
    camSt = {}; linked = {}; log = []; _padPrev = null; _padDrive = false; selCam = 1;
    for (let i = 1; i <= 5; i++) camSt[i] = {connected: false, activePtPreset: 0, activeSlPreset: 0};
    setup();
    for (const f of frames) { if (f === 'drive') { _padDrive = true; _jr.x = .5; continue; }
                              _padButtons(pad(f)); }
    out[name] = {log, selCam};
}
const on = (...cs) => cs.forEach(c => camSt[c] = {connected: true, activePtPreset: 2,
                                                   activeSlPreset: 2, slider: true});
run('r1_next',      () => on(1, 3, 4),  [[], [5], []]);
run('r1_hold',      () => on(1, 3, 4),  [[], [5], [5], [5]]);
run('r1_twice',     () => on(1, 3, 4),  [[], [5], [], [5], [], [5]]);
run('l1_wrap',      () => on(1, 3, 4),  [[], [4]]);
run('alone',        () => on(1),        [[], [4], [], [5]]);
run('drive_switch', () => on(1, 2),     [[], 'drive', [5]]);
run('held_at_start',() => on(1, 2),     [[5], [5], []]);
run('focus',        () => { on(1); linked[1] = true; }, [[], [0]]);
run('focus_nolink', () => on(1),        [[], [0]]);
run('dpad',         () => on(1),        [[], [12], [], [13], [], [15], [], [14]]);
run('dpad_top',     () => { on(1); camSt[1].activePtPreset = 4; camSt[1].activeSlPreset = 1; },
                                        [[], [12], [], [14]]);
run('no_slider',    () => { on(1); camSt[1].slider = false; }, [[], [15], [], [12]]);
run('offline',      () => {},           [[], [12], [], [0], [], [5]]);
console.log(JSON.stringify(out));
"""])
tmp = pathlib.Path("/tmp/pts_pad_buttons.js")
tmp.write_text(js)
r = subprocess.run(["node", str(tmp)], capture_output=True, text=True)
assert r.returncode == 0, f"node failed:\n{r.stderr[:1500]}"
got = json.loads(r.stdout)


def check(name, log, sel, what):
    g = got[name]
    assert g["log"] == log and g["selCam"] == sel, f"{name}: {g}, expected {log} on CAM {sel}"
    print(f"   {what:<58} OK")


check("r1_next", ["sel 3", "toast"], 3, "R1: the next connected camera, skipping the offline one")
check("r1_hold", ["sel 3", "toast"], 3, "R1 held: one step, not one a frame")
check("r1_twice", ["sel 3", "toast", "sel 4", "toast", "sel 1", "toast"], 1,
      "R1 three times: 3, 4, round to 1")
check("l1_wrap", ["sel 4", "toast"], 4, "L1 from CAM 1: round to the last connected")
check("alone", [], 1, "L1 / R1 with no other camera: nothing")
check("drive_switch", ["stop 1 0000", "sel 2", "toast"], 2,
      "switching while the pad drives: the old camera stops first")
check("held_at_start", [], 1, "a button held as the pad appears is not a press")
check("focus", ["af 1"], 1, "Cross: one autofocus on the selected camera")
check("focus_nolink", ["toast"], 1, "Cross with no camera linked: a toast, nothing sent")
check("dpad", ["pt 3 sent", "pt 1 sent", "sz 3 sent", "sz 1 sent"], 1,
      "D-pad: pan/tilt up/down, slider/zoom right/left")
check("dpad_top", [], 1, "D-pad at 4 going up, or 1 going down: nothing")
check("no_slider", ["pt 3 sent"], 1, "no slider: the slider/zoom dial takes nothing")
check("offline", ["toast"], 1, "selected mount offline: nothing sent, Cross says why")
print("\nALL CHECKS PASSED")
