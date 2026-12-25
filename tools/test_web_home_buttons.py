"""Home Zoom, Home Slider and Ref 0/0 in the web app: under a camera's button that is held.

They are wanted each time the mounts have been switched on, and were in Config only (the
operator, 2026-12-25).  tools/test_home_buttons.py has the PC app's.

The whole page in WebKit, in each of its views and at the sizes it is used at, with a finger
that is as unkind as a browser may be: what a tap clicks on is looked up when the finger is
lifted, not where it went down.  The page's own timers run, on a clock that the test moves on.

WHAT THIS TEST IS PROTECTING.

  the hold        half a second on a camera's button opens them for that camera, and then
                  letting go is no press.  A short press selects, as ever.  Where the button
                  runs, clears, renames or stops a camera, it does that however long it is held
  the popup       beside the cameras' buttons and all of it on the screen.  A press anywhere
                  beside it closes it and does nothing more: what is under it moves cameras.
                  But the E-STOP, and another camera's button, work at the first press
  what goes out   a homing with the mount's own threshold; Ref 0/0 as SET_REF_MANUAL, and not
                  without asking where it would move the aim of subjects that are taught
  the borders     done since the mount was switched on, going on, failed, or none of these.
                  The rules are pc_app/comms/homing.py's, written a second time in the page:
                  the same news in the same order gives both the same answer

Skips cleanly without swiftc (macOS only).  Run directly, or via tools/run_tests.sh.
"""
import json
import pathlib
import random
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
from comms import homing  # noqa: E402
from comms.protocol import MAX_SUBJECTS, Axis, Cmd  # noqa: E402

if sys.platform != "darwin" or not shutil.which("swiftc"):
    print("swiftc and WebKit not here (macOS only): skipping the homing buttons in the web app.")
    print("\nALL CHECKS PASSED")
    sys.exit(0)

WEB = (REPO / "firmware/shared/web_app.h").read_text()
page = re.search(r'R"rawhtml\((.*)\)rawhtml"', WEB, re.S)
assert page, "the page's raw string not found in web_app.h"

# Before the page's own script: its timers, on a clock that stands still until pass() moves it.
CLOCK = r"""<script>
(() => {
    let now = 1.8e12, n = 0;
    const due = new Map();
    Date.now = () => now;
    window.setTimeout  = (f, ms) => { due.set(++n, {at: now + (ms || 0), f}); return n; };
    window.setInterval = (f, ms) => { due.set(++n, {at: now + ms, f, every: ms}); return n; };
    window.clearTimeout = window.clearInterval = id => { due.delete(id); };
    window.requestAnimationFrame = f => window.setTimeout(f, 16);
    window.cancelAnimationFrame  = id => { due.delete(id); };
    window.pass = ms => {
        const end = now + ms;
        for (;;) {
            let id = 0;
            for (const [k, t] of due) if (t.at <= end && (!id || t.at < due.get(id).at)) id = k;
            if (!id) break;
            const t = due.get(id);
            now = Math.max(now, t.at);
            if (t.every) t.at += t.every; else due.delete(id);
            t.f();
        }
        now = end;
    };
    window.jump = ms => { now += ms; };              // and no timer runs
})();
</script>"""

COMMON = r"""
const _sent = [];                                   // [camera, command, payload ...]
wsSend = wsSendJog = b => { if (b[6] !== CMD_JOG) _sent.push([b[3], b[6]].concat(Array.from(b).slice(7, -2))); };
const asked = []; let answer = true;
window.confirm = t => { asked.push(t); return answer; };
window.prompt  = t => { asked.push(t); return null; };
window.alert   = t => { asked.push(t); };
const R = window.__results = {stepErrors: []};
window.__measure = () => Object.assign({errors: window.__errors}, window.__results);
function step(name, f) { try { R[name] = f(); } catch (e) { R.stepErrors.push(name + ': ' + e + ' ' + (e.stack || '')); } }

// ---- the mounts ----
const mounts = {};
for (const c of [1, 2, 3, 4, 5]) mounts[c] = {state: 0, flags: FLAG_HAS_SLIDER, on: true, run: 0};
function feed(cam, cmd, bytes) { _onOnePkt(buildPkt(cam, cmd, new Uint8Array(bytes || [])), 0); }
function status(c) {
    const m = mounts[c];
    feed(c, CMD_STATUS, [m.state, m.flags, 2, 2, 0, 7, 0, 1, 0xFF, 0xFF, m.run]);
}
const say = () => { for (const c in mounts) if (mounts[c].on) status(c); };
function live(ms) {                                  // time goes by, and they go on reporting
    for (; ms > 0; ms -= 500) { say(); pass(Math.min(ms, 500)); }
}
const i32 = v => [(v >> 24) & 255, (v >> 16) & 255, (v >> 8) & 255, v & 255];
const report = (c, sl, zm) => feed(c, CMD_STATE_REPORT,
    [0, 7, 0, 1, 2, 2].concat(i32(sl[0]), i32(sl[1]), i32(zm[0]), i32(zm[1])));
const found = (c, axis, lo, hi) => feed(c, CMD_LIMITS_FOUND, [axis].concat(i32(lo), i32(hi)));
const complete = (c, axis) => feed(c, CMD_HOME_COMPLETE, [axis]);
const config = (c, ori, sl, zm) => feed(c, CMD_CONFIG_REPORT, [ori].concat(Array(72).fill(1), [sl, zm, 0, 0]));
const subjects = (c, n) => {
    const p = new Uint8Array(232);
    for (let i = 0; i < n; i++) p[29 * i] = 1;
    feed(c, CMD_SUBJECT_LIST, p);
};

// ---- a finger ----
const at = (x, y) => document.elementFromPoint(x, y) || document.documentElement;
function ev(el, type, x, y, more) {
    const E = type.startsWith('pointer') ? PointerEvent : MouseEvent;
    const e = new E(type, Object.assign({bubbles: true, cancelable: true, view: window, clientX: x,
        clientY: y, button: 0, detail: 1, pointerId: 1, pointerType: 'touch', isPrimary: true}, more));
    el.dispatchEvent(e);
    return e;
}
function down(x, y) { const el = at(x, y); ev(el, 'pointerdown', x, y); return el; }
function tap(x, y, ms) {
    say();
    const el = down(x, y);
    pass(ms || 80);
    ev(el, 'pointerup', x, y);
    ev(at(x, y), 'click', x, y);                     // what is there now, not what was
}
function hold(x, y, ms) {
    say();
    const el = down(x, y);
    pass(ms);
    ev(el, 'pointerup', x, y);
    ev(el, 'click', x, y);                           // some make a click of it all the same
}

// ---- the page ----
const pop    = document.getElementById('home-pop');
const isOpen = () => getComputedStyle(pop).display !== 'none';
const whose  = () => isOpen() ? document.getElementById('home-name').textContent : '';
const box    = el => { const r = el.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
const mid    = el => { const b = box(el); return [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]; };
const home   = id => document.getElementById('home-' + id);
const button = (bar, c) => document.querySelector('#' + bar + ' .cam-btn[data-cam="' + c + '"]');
const sent   = () => _sent.splice(0);
const toastText = () => (_padToastEl ? _padToastEl.textContent : '');
const looks  = () => ['zm', 'sl', 'ref'].map(id => home(id).className.replace('home-btn', '').trim());
const border = id => getComputedStyle(home(id)).borderTopColor;
live(1000);
"""

VIEWS = COMMON + r"""
const BAR   = {p: 'p-cam-bar', l: 'l-cam-bar', gc: 'gc-cam-bar', ext: 'ext-pos-cam-bar', extgc: 'ext-pos-cam-bar'}[VIEW];
const ESTOP = document.getElementById({p: 'btn-estop-p', l: 'btn-estop-l', gc: 'gc-estop', ext: 'btn-estop-ext', extgc: 'btn-estop-ext'}[VIEW]);
if (VIEW.startsWith('ext')) setExtView(true);
if (VIEW === 'extgc') document.getElementById('btn-ext-gc').click();
if (VIEW === 'gc') setGcView(true);
live(500);
const cam = c => button(BAR, c);
const where = () => JSON.stringify([selCam, uiMode, _runMode, _extActive, _extPage, _gcMode, _cfgSub, _moveOpen,
    _extSetMode, _extClearMode, camPanelShown(), !!document.fullscreenElement, _jogRafHandle !== null,
    camSt[selCam].activePtPreset, camSt[selCam].activeSlPreset, asked.length]);

step('hold', () => {
    const o = {};
    for (const c of [1, 2, 3, 4, 5]) {
        sent();
        const [x, y] = mid(cam(c)), el = down(x, y);
        pass(499);
        const early = isOpen(), quiet = sent();
        pass(1);
        ev(el, 'pointerup', x, y); ev(el, 'click', x, y);
        o[c] = {early, quiet, open: whose(), sel: selCam, sent: sent(), pop: box(pop), btn: box(cam(c)),
                bar: box(cam(c).parentElement), texts: Array.from(pop.querySelectorAll('button')).map(b => b.textContent),
                tops: Array.from(pop.querySelectorAll('button')).map(b => box(b)[1]),
                fits: Array.from(pop.querySelectorAll('button')).map(b => [b.scrollWidth <= b.clientWidth, box(b)[3] - box(b)[1]]),
                reach: ['zm', 'sl', 'ref'].map(id => at(...mid(home(id))) === home(id)),
                estop: at(...mid(ESTOP)) === ESTOP,
                colours: [getComputedStyle(pop).borderTopColor, getComputedStyle(document.getElementById('home-name')).color, getComputedStyle(cam(c)).color],
                others: [1, 2, 3, 4, 5].map(k => { const e = at(...mid(cam(k))); return k + (e === cam(k) || cam(k).contains(e) ? '+' : pop.contains(e) ? '=' : '-'); }).join(' ')};
        closeHome();
    }
    return o;
});

// What a finger finds of the page, everywhere on it.
function sweep() {
    const seen = new Set();
    for (let y = 4; y < innerHeight; y += 12) for (let x = 4; x < innerWidth; x += 12) {
        const e = at(x, y);
        if (pop.contains(e) || !e.matches('.view *')) continue;
        const b = e.closest('button');
        seen.add(b === ESTOP ? 'E-STOP' : b && b.matches('.cam-btn') ? b.parentElement.id + b.dataset.cam
                 : e.id || e.className || e.tagName);
    }
    return Array.from(seen).sort();
}
step('shut', sweep);
step('open', () => { hold(...mid(cam(2)), 600); const s = [whose(), sweep()]; closeHome(); return s; });

step('beside', () => {                               // pressed everywhere, one after the other
    const bad = []; let n = 0, done = 0;
    const gap = Math.max(26, innerWidth / 24);
    for (let y = 5; y < innerHeight; y += gap) for (let x = 5; x < innerWidth; x += gap) {
        hold(...mid(cam(2)), 600);
        const e = at(x, y);
        if (whose() !== 'CAM 2') { bad.push('it did not open'); continue; }
        if (pop.contains(e) || e.closest('.cam-btn') || e === ESTOP) { closeHome(); continue; }
        sent(); n++;
        const before = where();
        tap(x, y);
        const s = sent();
        if (isOpen() || s.length || where() !== before)
            bad.push([Math.round(x), Math.round(y), isOpen(), s, before, where()]);
        closeHome();
    }
    return {n, bad: bad.slice(0, 3)};
});
step('then', () => {                                 // and the next press is one like any other
    if (VIEW === 'l') return 'no positions here';
    const pos = VIEW.startsWith('ext') ? document.querySelectorAll('.ext-pcell')[1]
                                       : Array.from(document.querySelectorAll('.pos-btn')).filter(b => b.offsetParent)[1];
    hold(...mid(cam(5)), 600); tap(...mid(pos)); const first = sent();
    tap(...mid(pos)); return [first.filter(p => p[1] === CMD_GOTO_SLOT), sent()];
});

step('keyboard', () => {                             // whose click has no press before it
    hold(...mid(cam(2)), 600); sent(); tap(...mid(cam(2))); ESTOP.click(); return sent();
});

step('estop', () => { hold(...mid(cam(2)), 600); sent(); tap(...mid(ESTOP)); return [sent(), isOpen()]; });
step('held', () => {                                 // somebody in a hurry holds on to it
    sent(); const [x, y] = mid(ESTOP), el = down(x, y), first = sent();
    pass(3000); ev(el, 'pointerup', x, y); ev(el, 'click', x, y); return [first, sent()];
});
step('other', () => {
    selectCam(1); hold(...mid(cam(2)), 600); const a = [whose(), selCam];
    tap(...mid(cam(4))); return a.concat([isOpen(), selCam]);
});
step('switch', () => {
    selectCam(1); hold(...mid(cam(2)), 600); const a = whose();
    hold(...mid(cam(4)), 600); const b = [a, whose(), selCam, document.querySelectorAll('.held').length];
    closeHome(); return b;
});
step('same', () => { selectCam(1); hold(...mid(cam(2)), 600); tap(...mid(cam(2))); return [isOpen(), selCam]; });
step('own', () => {
    hold(...mid(cam(3)), 600); sent();
    tap(...mid(home('zm'))); tap(...mid(home('sl'))); tap(...mid(home('ref')));
    const o = [whose(), sent(), selCam]; closeHome(); return o;
});
step('press', () => { tap(...mid(cam(3)), 499); return [isOpen(), selCam]; });
"""

RULES = COMMON + r"""
const cam = c => button('p-cam-bar', c), P = c => mid(cam(c));
const open = c => { if (whose() !== camName(c)) { closeHome(); hold(...P(c), 600); } };

step('constants', () => [HOLD_MS, HOME_STARTS_MS, HOME_ENDS_MS]);
step('slid', () => {
    const o = {}, [x, y] = P(3), b = box(cam(3));
    let el = down(x, y); pass(300); ev(el, 'pointermove', x + 5, y + 5); pass(300); o.within = isOpen(); ev(el, 'pointerup', x, y); closeHome();
    for (const [k, dx, dy] of [['left', b[0] - 3, y], ['right', b[2] + 3, y], ['above', x, b[1] - 3], ['below', x, b[3] + 3]]) {
        el = down(x, y); pass(300); ev(el, 'pointermove', dx, dy); pass(300); o[k] = isOpen(); ev(el, 'pointerup', dx, dy); closeHome();
    }
    for (const t of ['pointercancel', 'pointerleave', 'pointerup']) {
        el = down(x, y); pass(300); ev(el, t, x, y); pass(300); o[t] = isOpen(); closeHome();
    }
    return o;
});
step('right', () => {
    const [x, y] = P(3), o = {};
    selectCam(1);
    ev(cam(3), 'pointerdown', x, y, {button: 2, pointerType: 'mouse'}); pass(700); o.button2 = isOpen();
    o.stopped = ev(cam(3), 'contextmenu', x, y, {button: 2}).defaultPrevented;
    o.open = whose(); closeHome();
    // Android: its own long touch as well, before the half second or behind it.
    let el = down(x, y); pass(400); ev(at(x, y), 'contextmenu', x, y); o.early = whose(); pass(200); o.both = whose();
    ev(el, 'pointerup', x, y); closeHome();
    o.sel = selCam;
    tap(x, y); o.after = [isOpen(), selCam];         // and a press is a press again
    ev(cam(5), 'contextmenu', ...P(5)); closeHome(); mounts[5].on = false; live(17000);
    o.offline = [ev(cam(5), 'contextmenu', ...P(5)).defaultPrevented, isOpen()];
    hold(...P(5), 700); o.offlineHold = isOpen();
    mounts[5].on = true; live(500);
    return o;
});
step('modes', () => {
    const o = {}; selectCam(1);
    setUiMode('edit'); asked.length = 0; hold(...P(3), 700); o.edit = [isOpen(), asked.length, selCam]; setUiMode('move');
    setRunMode(true); sent(); hold(...P(3), 700); o.run = [isOpen(), sent(), selCam]; setRunMode(false);
    mounts[3].run = STATUS_RUN_POSITIONS; live(500); hold(...P(3), 700); o.running = [isOpen(), sent(), selCam];
    mounts[3].run = 0; live(500);
    setUiMode('set'); hold(...P(3), 700); o.set = [whose(), uiMode]; closeHome(); setUiMode('move');
    return o;
});

step('asks', () => { sent(); open(3); const first = sent(); closeHome(); config(3, ORI_HAS_SLIDER, 40, 70); open(3);
    return [first, sent(), looks(), border('zm')]; });
step('homes', () => {
    const o = {}, G = () => looks().map(s => s.replace(/ .*/, ''));
    report(3, [0, 5000], [0, 9000]); o.travel = G();
    tap(...mid(home('zm'))); o.zoom = [sent(), G()];
    o.flash = []; for (let i = 0; i < 4; i++) { o.flash.push([looks()[0], border('zm')]); live(500); }
    complete(3, AXIS_ZOOM); o.homed = [G(), toastText(), sent(), border('zm')];
    report(3, [0, 5000], [310, 8700]); o.told = G();
    tap(...mid(home('sl'))); o.slider = [sent(), G()];
    found(3, AXIS_SLIDER, 0, 0); o.failed = [G(), toastText(), border('sl')];
    complete(3, AXIS_SLIDER); o.behind = [G(), toastText()]; sent();
    mounts[3].flags |= FLAG_REF_SET; live(500); o.ref = G();
    // One that an E-STOP breaks off, and one that never begins.
    tap(...mid(home('sl'))); mounts[3].state = STATE_FINDING_LIMITS; live(20000); o.long = G(); sent();
    mounts[3].state = 0; live(1000); o.justOver = G(); live(1500); o.brokenOff = [G(), sent()];
    tap(...mid(home('zm'))); sent(); live(5500); o.onItsWay = G(); live(1500); o.neverBegun = [G(), sent()];
    // Found by a find of its limits, asked for elsewhere: homed as well.
    found(3, AXIS_SLIDER, 300, 4700); o.find = G();
    // Homed before this page was opened; and by firmware that leaves the home end at 0.
    report(2, [0, 5000], [310, 8700]); report(5, [-8000, -300], [0, 9000]); found(1, AXIS_ZOOM, 0, 9000);
    o.before = [2, 5, 1].map(c => [homed(c, AXIS_ZOOM), homed(c, AXIS_SLIDER)]);
    // Another camera's news, and that of one which is not here.
    o.toast = toastText(); complete(4, AXIS_ZOOM); o.other = [G(), toastText()];
    complete(9, AXIS_SLIDER); found(9, AXIS_ZOOM, 0, 0); o.elsewhere = toastText();
    complete(3, AXIS_PAN); found(3, AXIS_TILT, 0, 0); feed(3, CMD_LIMITS_FOUND, [AXIS_ZOOM]); o.pan = [G(), toastText()];
    return o;
});
step('axes', () => {
    const o = {}; open(3); sent();
    config(3, ORI_HAS_SLIDER | ORI_LANC_ZOOM, 40, 70); live(500); o.lanc = [home('zm').disabled, home('sl').disabled, looks()];
    home('zm').click(); config(3, ORI_HAS_SLIDER, 40, 70);
    mounts[3].flags &= ~FLAG_HAS_SLIDER; live(500); o.noSlider = [home('zm').disabled, home('sl').disabled, looks()];
    home('sl').click(); o.sent = sent(); mounts[3].flags |= FLAG_HAS_SLIDER; live(500);
    o.back = [home('zm').disabled, home('sl').disabled, home('ref').disabled];
    return o;
});
step('ref', () => {
    const o = {}; open(3); asked.length = 0; sent(); toast('-');
    const press = () => { tap(...mid(home('ref'))); return [asked.splice(0), sent()]; };
    subjects(3, 0); o.none = press();
    subjects(3, 2); answer = false; o.no = press(); answer = true; o.yes = press();
    subjects(3, 1); o.one = press();
    mounts[3].flags &= ~FLAG_REF_SET; live(500); o.noRef = press(); mounts[3].flags |= FLAG_REF_SET; live(500);
    feed(3, CMD_REF_CONFIRMED, [0, 0, 0, 0, 0, 0, 0, 0]); o.said = toastText();
    subjects(4, 3); subjects(3, 0); o.others = press();
    return o;
});
step('goes', () => {
    const o = {};
    open(3); mounts[3].on = false; live(17000); o.offline = isOpen(); mounts[3].on = true; live(500);
    open(3); o.forgotten = looks(); sent();
    closeHome(); findHome(3, AXIS_ZOOM); o.sent = sent(); complete(3, AXIS_ZOOM); mounts[3].on = false; live(17000); sent();
    findHome(3, AXIS_ZOOM); setRefHere(3); o.toNobody = sent(); mounts[3].on = true; live(500);
    open(3); window.dispatchEvent(new Event('resize')); o.resize = isOpen();
    open(3); showRows([3, 1, 2, 4, 5]); o.location = [isOpen(), document.body.className, document.querySelectorAll('.held').length];
    showRows([1, 2, 3, 4, 5]); live(500);
    return o;
});

// The same news in the same order, here and in homing.py.
step('random', () => RANDOM.map(news => {
    camSt[7].homing = makeHoming(); camSt[7].state = 0;
    return news.map(n => {
        if (n[0] === 'asked')    homingAsked(7, n[1]);
        if (n[0] === 'limits')   homingLimits(7, n[1], n[2], n[3], n[4]);
        if (n[0] === 'complete') homingComplete(7, n[1]);
        if (n[0] === 'passes')   { jump(n[1]); camSt[7].state = n[2]; homingOver(7, Date.now()); camSt[7].state = 0; }
        if (n[0] === 'forget')   camSt[7].homing = makeHoming();
        return '' + homed(7, AXIS_ZOOM) + homed(7, AXIS_SLIDER);
    }).join(' ');
}));
"""

CONFIG = COMMON + r"""
setExtView(true); live(500); sent();
showExtPage('config');
step('asked', () => sent());
step('hint', () => { const h = document.getElementById('cfg-hold'), s = () => h.offsetParent !== null && box(h)[2] <= innerWidth;
    const o = [h.textContent.replace(/\s+/g, ' '), s()]; showCfgSub('mounts'); o.push(s()); showCfgSub('cameras'); o.push(s()); return o; });
step('order', () => [1, 2, 3, 4, 5].map(c => Array.from(document.querySelectorAll('.ext-config-cam')[c - 1].querySelectorAll('.ext-cfg-actions button'))
    .map(b => [b.id, b.textContent])));
step('sends', () => { sent(); const o = [];
    for (const k of ['home-zm-4', 'home-sl-4', 'ref-4', 'lim-zm-2']) { document.getElementById('ext-cfg-' + k).click(); o.push(sent()); }
    o.push([4, 2].map(c => [homed(c, AXIS_ZOOM), homed(c, AXIS_SLIDER)]), selCam); return o; });
step('ref', () => { subjects(4, 2); mounts[4].flags |= FLAG_REF_SET; live(500); asked.length = 0; sent(); answer = false;
    document.getElementById('ext-cfg-ref-4').click(); return [asked, sent()]; });
step('clears', () => { answer = true; showExtPage('positions'); live(500); _extClearMode = true; sent(); selectCam(1); sent();
    hold(...mid(button('ext-pos-cam-bar', 3)), 700); const o = [isOpen(), sent().filter(p => p[1] === CMD_CLEAR_POS).length, selCam];
    _extClearMode = false; return o; });
"""

SIZES = {
    "a phone":                        ("p",     390, 844),
    "a small phone":                  ("p",     375, 667),
    "a phone on its side":            ("l",     844, 390),
    "a small one on its side":        ("l",     667, 375),
    "the controller's view":          ("gc",    844, 390),
    "that on a small phone":          ("gc",    667, 375),
    "that upright":                   ("gc",    390, 844),
    "Extended":                       ("ext",   1180, 820),
    "Extended, upright":              ("ext",   820, 1180),
    "Extended on a phone":            ("ext",   390, 844),
    "Extended on an older iPad, upright": ("ext", 768, 1024),
    "Extended, controller's view":    ("extgc", 1180, 820),
}

# ---- the same news for both copies of the rules ----
homing.STARTS_S, homing.ENDS_S, seconds = 6000, 1500, (homing.STARTS_S, homing.ENDS_S)
rng = random.Random(1225)
RANDOM, WANT = [], []
for _ in range(600):
    clock = [1_800_000_000_000]
    h, news, says = homing.Homing(clock=lambda: clock[0]), [], []
    for _ in range(16):
        axis = rng.choice([Axis.ZOOM, Axis.SLIDER])
        n = rng.choice([["asked", int(axis)], ["asked", int(axis)], ["complete", int(axis)],
                        ["limits", int(axis), *rng.choice([(0, 0), (0, 0), (0, 9000), (310, 9000), (-8000, -300), (-8000, 0)]),
                         rng.random() < 0.5],
                        ["passes", rng.choice([300, 700, 1000, 1600, 6100]), rng.choice([0, 0, 3])],
                        rng.choice([["forget"], ["passes", 500, 3]])])
        news.append(n)
        if n[0] == "asked":      h.asked(7, n[1])
        elif n[0] == "complete": h.complete(7, n[1])
        elif n[0] == "limits":   h.limits(7, n[1], n[2], n[3], ended=n[4])
        elif n[0] == "forget":   h.forget(7)
        else:
            clock[0] += n[1]
            if n[2] == 3: h.at_it(7)
            h.over()
        says.append(f"{h.of(7, Axis.ZOOM):d}{h.of(7, Axis.SLIDER):d}")
    RANDOM.append(news); WANT.append(" ".join(says))
assert len({s for w in WANT for s in w.split()}) == 16, "not every pair of answers comes up"

tmp = pathlib.Path(tempfile.mkdtemp(prefix="wkhome-"))
html = tmp / "webapp.html"
html.write_text(page.group(1).replace("<script>", CLOCK + "\n<script>", 1))
tool = tmp / "wkshot"
r = subprocess.run(["swiftc", "-O", str(REPO / "tools/wkshot.swift"), "-o", str(tool)], capture_output=True, text=True)
assert r.returncode == 0, "wkshot.swift does not compile:\n" + r.stderr[-2000:]


class Steps(dict):
    """A step that threw left its results out: say why, not KeyError."""
    def __missing__(self, key):
        raise AssertionError(f"the step {key!r} did not run: {self['stepErrors']}")


def run(name, w, h, script):
    js = tmp / (re.sub(r"\W", "_", name) + ".js")
    js.write_text(script)
    rr = subprocess.run([str(tool), str(html), str(w), str(h), "-", str(js)], capture_output=True, text=True, timeout=120)
    assert rr.returncode == 0, f"{name}: wkshot failed ({rr.returncode}): {rr.stderr.strip()}"
    got = Steps(json.loads(rr.stdout.strip().splitlines()[-1]))
    assert not got["errors"], f"{name}: the page threw: {got['errors']}"
    return got


jobs = {name: (w, h, f"const VIEW = '{v}';\n" + VIEWS) for name, (v, w, h) in SIZES.items()}
jobs["rules"]  = (390, 844, f"const RANDOM = {json.dumps(RANDOM)};\n" + RULES)
jobs["config"] = (1180, 820, CONFIG)
with ThreadPoolExecutor(6) as ex:
    got = dict(zip(jobs, ex.map(lambda n: run(n, *jobs[n]), jobs)))
shutil.rmtree(tmp, ignore_errors=True)

FIND, REF, GOTO = int(Cmd.FIND_HOME), int(Cmd.SET_REF), int(Cmd.GOTO_SLOT)
STATE, SUBJECTS, CONF = int(Cmd.GET_STATE), int(Cmd.GET_SUBJECTS), int(Cmd.GET_CONFIG)
ZOOM, SLIDER = int(Axis.ZOOM), int(Axis.SLIDER)
GREEN, YELLOW, RED = "rgb(102, 187, 106)", "rgb(255, 193, 7)", "rgb(239, 83, 80)"
assert MAX_SUBJECTS * 29 == 232, "the page counts 8 records of 29 bytes"

# ---------------------------------------------------------------------------
print("1. Held for half a second, in every view:")
columns = set()
for name, (view, W, H) in SIZES.items():
    g = got[name]
    for c, o in g["hold"].items():
        who = f"{name}, CAM {c}"
        assert not o["early"] and o["quiet"] == [], f"{who}: open before the half second is over"
        assert o["open"] == f"CAM {c}", f"{who}: held for half a second it shows {o['open']!r}"
        assert o["sel"] == 1, f"{who}: letting go selected it as well"
        assert o["sent"][:2] == [[int(c), STATE], [int(c), SUBJECTS]], f"{who}: the mount is not asked how it is: {o['sent']}"
        assert o["texts"] == ["Home Zoom", "Home Slider", "Ref 0/0"] and o["tops"] == sorted(o["tops"]), \
            f"{who}: the most used is not first: {o['texts']}"
        assert o["tops"][2] - o["tops"][1] > o["tops"][1] - o["tops"][0] + 4, f"{who}: Ref 0/0 does not stand apart"
        l, t, rr, b = o["pop"]
        assert l >= 4 and t >= 4 and rr <= W - 4 and b <= H - 4, f"{who}: not all of it on the {W}x{H} screen: {o['pop']}"
        assert all(ok and high >= 40 for ok, high in o["fits"]), f"{who}: buttons too small for a finger: {o['fits']}"
        assert all(o["reach"]), f"{who}: something lies over its buttons"
        bl, bt, br, bb = o["btn"]
        assert rr <= bl or l >= br or b <= bt or t >= bb, f"{who}: it covers the button that is held"
        Bl, Bt, Br, Bb = o["bar"]
        apart = max(Bl - rr, l - Br, Bt - b, t - Bb)
        assert 0 <= apart <= 12, f"{who}: {apart:.0f} px from the cameras' buttons"
        if Br - Bl >= Bb - Bt:
            assert apart in (Bt - b, t - Bb), f"{who}: beside a row of buttons: {o['pop']} and {o['bar']}"
            assert l <= (bl + br) / 2 <= rr, f"{who}: not at its own button: {o['pop']} and {o['btn']}"
        else:                                        # they stand one under the other
            columns.add(name)
            assert t <= (bt + bb) / 2 <= b, f"{who}: not at its own button: {o['pop']} and {o['btn']}"
        assert o["estop"], f"{who}: the E-STOP cannot be pressed while it is open"
        assert o["colours"][0] == o["colours"][1], f"{who}: {o['colours']}"
        want = " ".join(f"{k}{'-' if str(k) == c else '+'}" for k in range(1, 6))
        assert o["others"] == want, f"{who}: the other cameras' buttons: {o['others']}, want {want}"
    assert g["press"] == [False, 3], f"{name}: a press of less than that no longer selects: {g['press']}"
    assert len({o["colours"][0] for o in g["hold"].values()}) == 5, f"{name}: not each in its camera's own colour"
assert columns == {"Extended on a phone", "Extended on an older iPad, upright"}, f"cameras in a column: {columns}"
print(f"   under, over or beside its button, all of it on the screen  OK   ({len(SIZES)} screens)")

r = got["rules"]
assert r["constants"] == [500, seconds[0] * 1000, seconds[1] * 1000], f"not the PC app's times: {r['constants']}"
s = r["slid"]
assert s.pop("within"), "a finger that moves a little on the button stops it"
assert not any(s.values()), f"a finger that slid off, or went away, opens it: {s}"
o = r["right"]
assert not o["button2"] and o["stopped"] and o["open"] == "CAM 3", f"a click with the right button: {o}"
assert o["early"] == o["both"] == "CAM 3" and o["sel"] == 1, f"Android's own long touch: {o}"
assert o["after"] == [False, 3], f"after that a press on it is still ignored: {o['after']}"
assert o["offline"] == [True, False] and not o["offlineHold"], "it opens for a camera that is not there"
o = r["modes"]
assert o["edit"] == [False, 1, 1], f"with EDIT armed the button renames: {o['edit']}"
assert o["run"][0] is False and [p[:2] for p in o["run"][1]] == [[3, int(Cmd.START_RUN)]] and o["run"][2] == 1, \
    f"with RUN armed the button runs it: {o['run']}"
assert o["running"][0] is False and [p[:2] for p in o["running"][1]] == [[3, int(Cmd.STOP_RUN)]], \
    f"the button of a camera that runs stops it, however long it is held: {o['running']}"
assert o["set"] == ["CAM 3", "set"], f"SET is for the positions, not for these buttons: {o['set']}"
assert got["config"]["clears"] == [False, 3, 1], f"with CLEAR armed the button clears: {got['config']['clears']}"
print("   where the button selects; where it does not, never         OK")

# ---------------------------------------------------------------------------
print("\n2. While it is open:")
for name, (view, W, H) in SIZES.items():
    g = got[name]
    bar = {"p": "p-cam-bar", "l": "l-cam-bar", "gc": "gc-cam-bar"}.get(view, "ext-pos-cam-bar")
    free = ["E-STOP"] + [f"{bar}{k}" for k in (1, 3, 4, 5)]
    assert set(free) < set(g["shut"]) and len(g["shut"]) > len(free) + 1, f"{name}: the sweep misses the page: {g['shut']}"
    assert g["open"][0] == "CAM 2" and set(g["open"][1]) == set(free), \
        f"{name}: a finger finds {sorted(set(g['open'][1]) ^ set(free))}"
    b = g["beside"]
    assert b["n"] > 60, f"{name}: only {b['n']} places tried"
    assert not b["bad"], f"{name}: a press beside it does something else, or leaves it open: {b['bad']}"
    if view != "l":
        first, second = g["then"]
        assert first == [] and [p[:2] for p in second if p[1] == GOTO] == [[1, GOTO]], \
            f"{name}: the press after it: {g['then']}"
    assert g["keyboard"] == [[0, int(Cmd.E_STOP)]], f"{name}: the E-STOP from a keyboard after that: {g['keyboard']}"
    assert g["estop"] == [[[0, int(Cmd.E_STOP)]], False], f"{name}: the E-STOP at the first press: {g['estop']}"
    assert g["held"] == [[[0, int(Cmd.E_STOP)]], []], f"{name}: the E-STOP held, and only then let go: {g['held']}"
    assert g["other"] == ["CAM 2", 1, False, 4], f"{name}: another camera's button at the first press: {g['other']}"
    assert g["switch"] == ["CAM 2", "CAM 4", 1, 1], f"{name}: another one held: {g['switch']}"
    assert g["same"] == [False, 1], f"{name}: its own button only closes it: {g['same']}"
    assert g["own"][0] == "CAM 3" and [p[:2] for p in g["own"][1]] == [[3, FIND], [3, FIND], [3, REF]], \
        f"{name}: its buttons, one after the other: {g['own']}"
print(f"   beside it nothing works, tried in {sum(g['beside']['n'] for n, g in got.items() if n in SIZES)} places          OK")
print("   but the E-STOP and the other cameras' buttons              OK")
o = r["goes"]
assert o["offline"] is False, "it stays for a camera that has gone"
assert o["resize"] is False and o["location"] == [False, "", 0], f"turned, or another location: {o}"
assert o["sent"] and o["toNobody"] == [], f"sent to a camera that is not there: {o['toNobody']}"
print("   gone with its camera, a turned screen, another location    OK")

# ---------------------------------------------------------------------------
print("\n3. What goes out:")
first, second, plain, _ = r["asks"]
assert first == [[3, STATE], [3, SUBJECTS], [3, CONF]], f"what it has not said: {first}"
assert second == [[3, STATE], [3, SUBJECTS]], f"its settings are known: {second}"
assert plain == ["", "", ""], f"before a word from it: {plain}"
o = r["homes"]
assert o["zoom"][0] == [[3, FIND, ZOOM, 70]] and o["slider"][0] == [[3, FIND, SLIDER, 40]], \
    f"not with the mount's own threshold: {o['zoom'][0]} {o['slider'][0]}"
own = got["a phone"]["own"][1]
assert own[:2] == [[3, FIND, ZOOM, 0], [3, FIND, SLIDER, 0]], f"0 is the mount's own, where it is not known: {own}"
assert own[2] == [3, REF, 0xFF], f"Ref 0/0: {own[2]}"
a = r["axes"]
assert a["lanc"][:2] == [True, False] and a["noSlider"][:2] == [False, True] and a["sent"] == [], \
    f"an axis that is not there: {a}"
assert a["lanc"][2][0] == "" and a["noSlider"][2][1] == "", f"a border on what is not there: {a}"
assert a["back"] == [False, False, False]
print("   each axis with the mount's own threshold, or not at all    OK")
o = r["ref"]
assert o["none"] == [[], [[3, REF, 0xFF]]], f"asks without a subject: {o['none']}"
assert len(o["no"][0]) == 1 and o["no"][1] == [], f"goes out after a no: {o['no']}"
assert "CAM 3 has 2 subjects taught" in o["no"][0][0] and o["yes"][1] == [[3, REF, 0xFF]], f"{o['no']} {o['yes']}"
assert "has a subject taught" in o["one"][0][0], f"{o['one']}"
assert o["noRef"] == [[], [[3, REF, 0xFF]]], f"asks where there is no 0/0 yet, so no subject either: {o['noRef']}"
assert o["others"][0] == [], "asks for another camera's subjects"
assert o["said"] == "CAM 3: reference set", f"what the mount made of it: {o['said']!r}"
print("   Ref 0/0 asks first when subjects are aimed from it         OK")

# ---------------------------------------------------------------------------
print("\n4. The borders:")
o = r["homes"]
assert o["travel"] == ["", "", ""], "the travel it found last, kept over a power cut, is no homing"
assert o["zoom"][1] == ["busy", "", ""], f"while it is homing: {o['zoom'][1]}"
f = o["flash"]
assert [x[0] for x in f[:2]] in (["busy", "busy flash-off"], ["busy flash-off", "busy"]) and f[0] == f[2] and f[1] == f[3], \
    f"it does not flash as the positions do: {f}"
assert YELLOW in (f[0][1], f[1][1]) and f[0][1] != f[1][1], f"{f}"
assert o["homed"] == [["done", "", ""], "CAM 3 zoom: homed", [[3, STATE]], GREEN], f"homed: {o['homed']}"
assert o["told"] == ["done", "", ""] and o["slider"][1] == ["done", "busy", ""], f"{o['told']} {o['slider']}"
assert o["failed"] == [["done", "failed", ""], "CAM 3 slider: no end stop found", RED], f"failed: {o['failed']}"
assert o["behind"] == [["done", "failed", ""], "CAM 3 slider: no end stop found"], \
    f"the HOME_COMPLETE behind it makes it look homed: {o['behind']}"
assert o["ref"] == ["done", "failed", "done"], f"the reference: {o['ref']}"
assert o["long"][1] == "busy" and o["justOver"][1] == "busy", f"a long one is given up on the way: {o['long']} {o['justOver']}"
assert o["brokenOff"][0][1] == "" and [3, STATE] in o["brokenOff"][1], f"one that an E-STOP broke off: {o['brokenOff']}"
assert o["onItsWay"][0] == "busy" and o["neverBegun"][0][0] == "done" and [3, STATE] in o["neverBegun"][1], \
    f"one that never began, and the axis is as it was: {o['onItsWay']} {o['neverBegun']}"
assert o["find"] == ["done", "done", "done"], f"a find homes it as well: {o['find']}"
assert o["before"] == [[2, 0], [0, 2], [0, 0]], f"homed before the page was opened, by its limits: {o['before']}"
assert o["other"] == [["done", "done", "done"], "CAM 4 zoom: homed"], f"another camera's: {o['other']}"
assert o["elsewhere"] == "CAM 4 zoom: homed", f"said of a camera that is not here: {o['elsewhere']!r}"
assert o["pan"] == [["done", "done", "done"], "CAM 4 zoom: homed"], f"pan and tilt have no home: {o['pan']}"
assert r["goes"]["forgotten"] == ["", "", "done"], f"it may have been switched off while it was silent: {r['goes']['forgotten']}"
print("   homed, homing, failed, broken off, never begun             OK")
for news, want, have in zip(RANDOM, WANT, r["random"]):
    if want != have:
        i = next(i for i, (x, y) in enumerate(zip(want.split(), have.split())) if x != y)
        raise AssertionError(f"zoom and slider are {want.split()[i]} by homing.py and {have.split()[i]} by the page, after {news[:i + 1]}")
assert len(r["random"]) == len(WANT)
print(f"   the page and the PC app of one mind, in {len(WANT)} random orders     OK")

# ---------------------------------------------------------------------------
print("\n5. Config:")
g = got["config"]
for c in range(1, 6):
    assert [c, CONF] in g["asked"] and [c, SUBJECTS] in g["asked"], f"CAM {c} is not asked: {g['asked']}"
    assert [x[0] for x in g["order"][c - 1]] == [f"ext-cfg-home-zm-{c}", f"ext-cfg-home-sl-{c}", f"ext-cfg-ref-{c}"], \
        f"not in the order of the popup: {g['order'][c - 1]}"
    assert [re.sub(r"^\W+", "", x[1]) for x in g["order"][c - 1]] == ["Home Zoom", "Home Slider", "Set Ref 0/0"], g["order"][c - 1]
text, *shown = g["hint"]
assert "hold a camera" in text and shown == [True, False, True], f"the hint: {g['hint']}"
zm, sl, ref, lim, now, sel = g["sends"]
assert zm == [[4, FIND, ZOOM, 0]] and sl == [[4, FIND, SLIDER, 0]] and ref == [[4, REF, 0xFF]], f"{g['sends']}"
assert [p[:3] for p in lim] == [[2, int(Cmd.FIND_LIMITS), ZOOM]] and now == [[1, 1], [1, 0]], f"seen under its button as well: {lim} {now}"
assert sel == 1, "a button in Config moved the sticks to that camera"
assert len(g["ref"][0]) == 1 and g["ref"][1] == [], f"Ref 0/0 does not ask here: {g['ref']}"
print("   the same three in the same order, and it says where else   OK")

print("\nALL CHECKS PASSED")
