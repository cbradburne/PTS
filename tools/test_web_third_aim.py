"""Teaching a look-at subject from the web app, with a third aim.

The mount asks for the third as it did for the second (CALIB_MOVING_TO_B, then
CALIB_WAIT_SET_B), with a byte behind the phase that says which aim it is and one that
says where.  The real page is run in WebKit and fed what a mount sends:

  1. slot in SET mode, SET at the far end, SET in the middle: what it sends, what it
     shows at each step, and that SET is armed exactly while an aim is waited for;
  2. in the third stage the subject is stored: the button reads Skip, not Cancel, and
     sends the same abort, which the mount takes as "leave it as it is";
  3. finished or skipped from another screen, the sheet goes away; a third aim that did
     not fit is told; an aim at the other end instead of the middle is named;
  4. a mount from before the third aim (one-byte prompts): as it was.

tools/wkshot.swift does the rendering (macOS: swiftc and WebKit); skips cleanly without.
Run directly, or via tools/run_tests.sh with the rest.
"""
import json, pathlib, re, shutil, struct, subprocess, sys, tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
WEB = (REPO / "firmware/shared/web_app.h").read_text()
if sys.platform != "darwin" or not shutil.which("swiftc"):
    print("swiftc and WebKit not here — skipping the web app's third aim.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

sys.path.insert(0, str(REPO / "pc_app"))
from comms import protocol as P  # noqa: E402
from comms.protocol import CalibPrompt as C  # noqa: E402

solved = lambda flags: list(bytes([int(C.SOLVED)]) + struct.pack(">4h", 3, -7, 2, 4) + bytes([4, flags])
                            + struct.pack(">6h", 1, 2, -170, 35, 372, -163) + struct.pack(">3f", 5, 1265, 637.5)
                            + struct.pack(">6h", 1, 2, 3, 4, 5, 6))
SECOND, THIRD, THIRD_END = ([P.CALIB_AIM_SECOND, 0], [P.CALIB_AIM_THIRD, P.CALIB_IN_THE_MIDDLE], [P.CALIB_AIM_THIRD, P.CALIB_AT_AN_END])
SAYS = {"toA": [int(C.MOVING_TO_A)], "setA": [int(C.WAIT_SET_A)],
        "to2": [int(C.MOVING_TO_B)] + SECOND, "set2": [int(C.WAIT_SET_B)] + SECOND,
        "to3": [int(C.MOVING_TO_B)] + THIRD, "set3": [int(C.WAIT_SET_B)] + THIRD, "toEnd": [int(C.MOVING_TO_B)] + THIRD_END,
        "old2": [int(C.MOVING_TO_B)], "oldSet2": [int(C.WAIT_SET_B)], "oldDone": [int(C.SOLVED)],
        "done": solved(P.SUBJECT_MISS_APPLIED | P.SUBJECT_MISS_THREE_AIMS), "unfit": solved(P.SUBJECT_MISS_APPLIED | P.SUBJECT_MISS_THIRD_UNFIT),
        "error": [int(C.ERROR)]}

SETUP = "const SAYS = " + json.dumps(SAYS) + r""";
const _sent = [];
wsSend = b => _sent.push(Array.from(b));
const _toasts = [];
{ const was = _padToast; _padToast = m => { _toasts.push(m); was(m); }; }
const $ = id => document.getElementById(id);
function feed(cam, cmd, bytes) { _onOnePkt(buildPkt(cam, cmd, new Uint8Array(bytes)), 0); }
function look() {
    const sheet = $('calib-sheet').classList.contains('show');
    const card = $('calib-card').getBoundingClientRect(), btn = $('calib-cancel-btn').getBoundingClientRect();
    return {sheet, title: sheet ? $('calib-title').textContent : '', detail: sheet ? $('calib-detail').textContent : '',
            button: sheet ? $('calib-cancel-btn').textContent : '', armed: $('btn-set').classList.contains('armed'),
            fits: !sheet || (card.left >= 0 && card.right <= innerWidth && card.top > 0 && card.bottom <= innerHeight + 1 && btn.height > 30 && btn.right <= innerWidth),
            sent: _sent.splice(0).filter(b => b[6] >= 0x20 && b[6] <= 0x23).map(b => [b[3], b[6], b[2] > 4 ? b[7] : -1]),
            toasts: _toasts.splice(0), subject: camSt[1].activeLaSubject, slot: camSt[1].calibSubjectId};
}
const R = window.__results = {stepErrors: [], got: {}};
window.__measure = () => Object.assign({errors: window.__errors}, window.__results);
const status = (state, subj) => feed(1, CMD_STATUS, [state, FLAG_HAS_SLIDER | FLAG_LOOK_AT_MODE, 2, 2, 0, 0x10, 0, 0, 0xFF, subj, 0]);
function run(name, steps) {
    try {
        status(0, 0xFF); hideCalibSheet(); camSt[1].calibPhase = 0; camSt[1].calibSubjectId = -1; setUiMode('move'); look();
        R.got[name] = steps.map(s => {
            if (s === 'slot') { setUiMode('set'); onPosClick(4); }
            else if (s === 'SET') $('btn-set').click();
            else if (s === 'BUTTON') $('calib-cancel-btn').click();
            else if (s.startsWith('state')) status(+s.slice(5), 0xFF);
            else feed(1, CMD_CALIB_PROMPT, SAYS[s]);
            return Object.assign({step: s}, look());
        });
    } catch (e) { R.stepErrors.push(name + ': ' + e); }
}
run('three', ['slot', 'toA', 'setA', 'to2', 'set2', 'SET', 'to3', 'set3', 'SET', 'done']);
run('skip', ['slot', 'setA', 'to2', 'set2', 'SET', 'to3', 'BUTTON', 'done']);
run('elsewhere', ['slot', 'setA', 'to2', 'set2', 'SET', 'to3', 'done']);
run('gone', ['slot', 'setA', 'to2', 'set2', 'SET', 'to3', 'error']);
run('unfit', ['slot', 'setA', 'to2', 'set2', 'SET', 'toEnd', 'set3', 'SET', 'unfit']);
run('cancel', ['slot', 'setA', 'to2', 'BUTTON']);
run('again', ['slot', 'setA', 'to2']);
run('byStatus', ['slot', 'setA', 'to2', 'set2', 'SET', 'to3', 'state2', 'state0']);
run('old', ['slot', 'toA', 'setA', 'old2', 'oldSet2', 'SET', 'oldDone']);
""" + ("""run('shown', ['slot', 'setA', 'to2', 'set2', 'SET', 'to3']);
""" if "--shot" in sys.argv else "")

pm = re.search(r'R"rawhtml\((.*)\)rawhtml"', WEB, re.S)
assert pm, "the page's raw string not found in web_app.h"
tmp = pathlib.Path(tempfile.mkdtemp(prefix="wkthird-"))
try:
    (tmp / "webapp.html").write_text(pm.group(1))
    (tmp / "setup.js").write_text(SETUP)
    r = subprocess.run(["swiftc", "-O", str(REPO / "tools/wkshot.swift"), "-o", str(tmp / "wkshot")], capture_output=True, text=True)
    assert r.returncode == 0, "wkshot.swift does not compile:\n" + r.stderr[-2000:]
    shot = sys.argv[sys.argv.index("--shot") + 1] if "--shot" in sys.argv else "-"
    rr = subprocess.run([str(tmp / "wkshot"), str(tmp / "webapp.html"), "390", "760", shot, str(tmp / "setup.js")], capture_output=True, text=True, timeout=60)
    assert rr.returncode == 0, f"wkshot failed ({rr.returncode}): {rr.stderr.strip()}"
    R = json.loads(rr.stdout.strip().splitlines()[-1])
finally:
    shutil.rmtree(tmp, ignore_errors=True)
assert not R["errors"] and not R["stepErrors"], f"the page threw: {R['errors']} {R['stepErrors']}"
G = R["got"]
START, SET_A, SET_B, ABORT = 0x20, 0x21, 0x22, 0x23


def at(name, i, step):
    got = G[name][i]
    assert got["step"] == step
    assert got["fits"], f"{name}, {step}: the sheet does not fit a phone: {got}"
    return got


# ---- 1.
print("1. slot, SET at the far end, SET in the middle:")
three = G["three"]
assert [g["sent"] for g in three] == [[[1, START, 4]], [], [[1, SET_A, -1]], [], [], [[1, SET_B, -1]], [], [], [[1, SET_B, -1]], []], \
    f"the page sent {[(g['step'], g['sent']) for g in three]}"
print("   it sends START, A by itself, B, B again                          OK")
#  slot   toA    setA   to2    set2   SET    to3    set3   SET    done
assert [g["armed"] for g in three] == [False, False, False, False, True, True, False, True, True, False], \
    f"SET is armed at {[(g['step'], g['armed']) for g in three]}"
assert [g["sheet"] for g in three] == [False, True, True, True, False, False, True, False, False, False], \
    f"the sheet is up at {[(g['step'], g['sheet']) for g in three]}"
to2, to3 = at("three", 3, "to2"), at("three", 6, "to3")
assert to2["button"] == "Cancel" and "Moving slider" in to2["title"], f"on the way to the second aim: {to2}"
assert "saved" in to3["title"] and "the middle" in to3["detail"] and "Skip" in to3["detail"], f"on the way to the third aim: {to3}"
assert not three[4]["toasts"] and any("once more" in t for t in three[7]["toasts"]), f"at the third place it says {three[7]['toasts']}"
assert not three[9]["toasts"] and three[9]["subject"] == 4 and three[9]["slot"] == -1, f"once it is solved: {three[9]}"
print("   the sheet while the slider moves, SET armed while it waits       OK")

# ---- 2.
print("\n2. nothing is lost by leaving the third out:")
assert to3["button"] == "Skip", f"the button reads {to3['button']!r} once the subject is stored"
skip = at("skip", 6, "BUTTON")
assert skip["sent"] == [[1, ABORT, -1]] and not skip["sheet"] and not skip["armed"], f"Skip: {skip}"
assert not at("skip", 7, "done")["sheet"] and not G["skip"][7]["armed"], f"after Skip: {G['skip'][7]}"
cancel, again = at("cancel", 3, "BUTTON"), at("again", 2, "to2")
assert cancel["sent"] == [[1, ABORT, -1]] and not cancel["sheet"], f"Cancel: {cancel}"
assert again["button"] == "Cancel", f"the next subject's first ride has a button that reads {again['button']!r}"
print("   Skip sends the abort; the next subject starts with Cancel again  OK")

# ---- 3.
print("\n3. told by the mount:")
assert not at("elsewhere", 6, "done")["sheet"] and G["elsewhere"][6]["slot"] == -1, f"finished from another screen: {G['elsewhere'][6]}"
assert not at("gone", 6, "error")["sheet"] and not G["gone"][6]["armed"], f"given up from another screen: {G['gone'][6]}"
end, unfit = at("unfit", 5, "toEnd"), at("unfit", 8, "unfit")
assert "the other end" in end["detail"] and "middle" not in end["detail"], f"on the way to the end left out: {end['detail']!r}"
assert any("two aims" in t for t in unfit["toasts"]), f"a third aim that did not fit is told as {unfit['toasts']}"
arrived = at("byStatus", 7, "state0")
assert not arrived["sheet"] and arrived["armed"], f"the slider is there, by its status: {arrived}"
print("   done or given up elsewhere, one that did not fit, the other end  OK")

# ---- 4.
print("\n4. a mount from before the third aim:")
old = G["old"]
assert [g["sent"] for g in old] == [[[1, START, 4]], [], [[1, SET_A, -1]], [], [], [[1, SET_B, -1]], []], f"it sent {[g['sent'] for g in old]}"
assert old[3]["button"] == "Cancel" and "Moving slider" in old[3]["title"] and old[4]["armed"] and not old[6]["armed"], f"it reads {old}"
assert not any(g["toasts"] for g in old), f"it says {[g['toasts'] for g in old]}"
print("   as it was                                                        OK")
print("\nALL CHECKS PASSED")
