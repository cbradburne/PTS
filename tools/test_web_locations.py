"""The locations in the web app: a phone in the foyer shows the foyer's cameras.

The real page, EXTRACTED FROM web_app.h, run in WebKit and fed what a hub sends.  What it
sends back is held against pc_app/comms/locations.py, which tools/test_on_air.py holds
against firmware/shared/locations.h.

  1. whose cameras: only this device's location has buttons, rows and cards, each in the
     colour of its row; what happens at another one changes nothing on this screen;
  2. which one: with several it asks when the page opens and never while it is in use; it
     remembers, and opens with the right cameras before the hub has said a word; a
     location that was removed is not quietly another one's;
  3. a change lets go of what is moving, ends SET, EDIT, CLEAR and Run, and a controller
     that is held does not move a camera nobody chose;
  4. where there is no camera nothing is sent: number 0 on the wire is every mount, and
     only the E-STOP is for them all;
  5. the pairing list has every mount the hub knows, under its location;
  6. the Location box: what the fields show and send (byte for byte what the PC app
     sends), every state in words, a field somebody is typing in, add, remove, test;
  7. a hub that knows no locations: cameras 1 to 5, as ever;
  8. on phones and tablets, either way up, the E-STOP and every field are on the screen.

tools/wkshot.swift does the rendering (macOS: swiftc and WebKit); skips cleanly without.
Run directly, or via tools/run_tests.sh with the rest.
"""
import json, pathlib, re, shutil, struct, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

REPO = pathlib.Path(__file__).resolve().parent.parent
WEB = (REPO / "firmware/shared/web_app.h").read_text()
if sys.platform != "darwin" or not shutil.which("swiftc"):
    print("swiftc and WebKit not here (macOS only): skipping the locations in the web app.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

sys.path.insert(0, str(REPO / "pc_app"))
from comms import locations as L, on_air as A  # noqa: E402
from comms.protocol import HUB_SENTINEL, NUM_MOUNTS, Cmd, build_packet  # noqa: E402


def place(which, there, cams, name="", inputs=(1, 2, 3, 4, 5), ip="", state=L.SWITCHER_NONE, who=A.NOBODY, sw=""):
    """CMD_LOCATION from the hub, as locations.h has it."""
    p = (bytes([which, there, 1, state, who, len(sw.encode())]) + sw.encode()
         + bytes(map(int, (ip or "0.0.0.0").split("."))) + bytes(cams) + struct.pack(">5H", *inputs) + name.encode())
    assert L.decode(p) == L.Location(which, ip, tuple(cams), tuple(inputs), name, there, True, state, who, sw)
    return list(build_packet(HUB_SENTINEL, Cmd.LOCATION, p))


IP, IP2 = "192.168.10.240", "192.168.10.241"
ATEM = "ATEM 2 M/E Constellation HD"
hall = lambda there, cams=(1, 2, 3, 4, 5), **kw: place(0, there, cams, **{
    "name": "Concert hall", "inputs": (1, 2, 3, 0, 12), "ip": IP, "state": L.CONNECTED, "who": A.ATEM, "sw": ATEM} | kw)
foyer = lambda there, cams=(6, 7, 0, 8, 0), **kw: place(1, there, cams, **{
    "name": "Foyer", "inputs": (1, 2, 0, 300, 0), "ip": IP2, "state": L.CALLING} | kw)
EMPTY = (0,) * 5
SAYS = {
    "new hub": place(0, 1, (1, 2, 3, 4, 5)), "hall/1": hall(1), "hall/2": hall(3), "foyer/2": foyer(3),
    "foyer 6 9 8": foyer(3, (6, 9, 0, 8, 0)), "foyer alone": foyer(2), "hall 3 first": hall(1, (3, 1, 2, 4, 5)),
    "hall/3": hall(7), "foyer/3": foyer(7), "third/3": place(2, 7, EMPTY, inputs=EMPTY), "hall/03": hall(5), "third/03": place(2, 5, EMPTY, inputs=EMPTY),
    "none": place(0, 1, EMPTY, inputs=EMPTY), "one": place(0, 1, (0, 14, 0, 0, 0)), "odd name": hall(3, name='<b>"&\'x</b> é'),
    "on, no name": hall(1, sw=""), "full": hall(1, state=L.FULL, who=A.NOBODY), "calling": hall(1, state=L.CALLING, who=A.NOBODY),
    "osc": hall(1, ip="", state=L.SWITCHER_NONE, who=A.OSC), "nobody": hall(1, ip="", state=L.SWITCHER_NONE, who=A.NOBODY),
    "test": hall(1, ip="", state=L.SWITCHER_NONE, who=A.TEST),
    "status 1": list(build_packet(1, Cmd.STATUS, bytes([0, 0x10, 2, 3, 0, 7, 0, 1, 0xFF, 0xFF, 0]))),
    "status 6": list(build_packet(6, Cmd.STATUS, bytes([0, 0x10, 4, 3, 0, 1, 0, 1, 0xFF, 0xFF, 0]))),
    "ref 1": list(build_packet(1, Cmd.REF_CONFIRMED, bytes(8))), "ref 6": list(build_packet(6, Cmd.REF_CONFIRMED, bytes(8))),
    "name 7": list(build_packet(HUB_SENTINEL, Cmd.NAMES, bytes([7, 10, 3]) + b"Bar" + bytes(10))),
    "table": list(build_packet(HUB_SENTINEL, Cmd.MOUNT_TABLE, b"".join(
        bytes([0x24, 0x6F, 0x28, 0, 0, c]) if c in (1, 2, 6, 7, 11) else bytes(6) for c in range(1, NUM_MOUNTS + 1)))),
    "route": list(build_packet(HUB_SENTINEL, Cmd.MOUNT_ROUTE, bytes([0, 2, 0, 0, 0, 0, 1] + [0] * (NUM_MOUNTS - 7)))),
    "old table": list(build_packet(HUB_SENTINEL, Cmd.MOUNT_TABLE, b"".join(bytes([0x24, 0x6F, 0x28, 0, 0, c]) for c in range(1, 6)))),
    "old route": list(build_packet(HUB_SENTINEL, Cmd.MOUNT_ROUTE, bytes([0, 0, 0, 0, 2]))),
}

# Before the page's own script: its timers are kept, so the test turns the clock.
HOOK = """<script>
window.__timers = [];
window.setInterval = (f, ms) => { window.__timers.push([f, ms]); return 0; };
let __skew = 0;
{ const now = Date.now; Date.now = () => now() + __skew; }
%s
</script>
"""

COMMON = "const SAYS = " + json.dumps(SAYS) + r""";
Element.prototype.setPointerCapture = Element.prototype.releasePointerCapture = function () {};
const $ = id => document.getElementById(id), $$ = s => Array.from(document.querySelectorAll(s));
const say = (...names) => names.forEach(n => onPkt(new Uint8Array(SAYS[n])));
const later = ms => { __skew += ms; window.__timers.forEach(([f, every]) => { if (ms >= every) f(); }); };
const _sent = [], _toasts = [];
WebSocket.OPEN = 1; WebSocket.CLOSING = 2;
ws = {readyState: 1, bufferedAmount: 0, send(b) { _sent.push(Array.from(new Uint8Array(b))); }};
{ const was = _padToast; _padToast = m => { _toasts.push(m); was(m); }; }
setWsSt(true);
const sent = cmd => _sent.splice(0).filter(b => cmd === undefined || b[6] === cmd);
const visible = e => { const b = e.getBoundingClientRect(); return b.width > 0 && b.height > 0 && getComputedStyle(e).display !== 'none'; };
const num = e => parseInt(e.dataset.cam || e.dataset.air, 10);
const hex = c => '#' + c.match(/\d+/g).slice(0, 3).map(n => (+n).toString(16).padStart(2, '0')).join('').toUpperCase();
// Everything that says which cameras this page has.
const cams = () => ({
    bars: ['p-cam-bar', 'l-cam-bar', 'gc-cam-bar', 'ext-pos-cam-bar'].map(b => $$('#' + b + ' .cam-btn').map(num)),
    rows: $$('.ext-pos-row').map(num), cards: $$('.ext-config-cam').length,
    panel: $$('.camc-row').map(num), pick: $$('#camc-pick button').map(num),
    names: $$('.ext-pos-cam-lbl').map(e => e.textContent), colors: $$('.ext-pos-cam-lbl').map(e => hex(getComputedStyle(e).color)),
    card: $$('.ext-config-cam').map(e => hex(getComputedStyle(e).borderLeftColor)),
    sel: selCam, tile: getComputedStyle(document.documentElement).getPropertyValue('--cam-bg').trim(),
    on: $$('#p-cam-bar .cam-btn.sel').map(num), up: $$('#p-cam-bar .dot').map(e => e.classList.contains('on'))});
const where = () => ({says: ['p-stat', 'l-stat', 'gc-stat'].map(i => $(i).textContent), tap: $$('.place.pick').length,
    ext: $('ext-place').hidden ? null : $('ext-place').textContent, asks: visible($('place-sheet')),
    list: $$('#place-list button').map(e => [e.firstChild.textContent, e.lastChild.textContent, e.classList.contains('on')]),
    saved: saved()});
const saved = () => { try { return JSON.parse(localStorage.getItem('pts.location')); } catch (e) { return 'damaged'; } };
const all = () => Object.assign(cams(), where());
const R = window.__results = {stepErrors: [], got: {}};
window.__measure = () => Object.assign({errors: window.__errors}, R);
function step(name, f) { try { R.got[name] = f(); } catch (e) { R.stepErrors.push(name + ': ' + e + ' ' + (e.stack || '').split('\n')[0]); } }
let _pid = 100;
const fire = (type, el, x, y, pid) => el.dispatchEvent(new PointerEvent(type, {pointerId: pid, pointerType: 'touch', isPrimary: true,
    clientX: x, clientY: y, bubbles: true, cancelable: true}));
const press = w => { const b = w.cv.getBoundingClientRect(); fire('pointerdown', w.cv, b.left + b.width * .8, b.top + b.height / 2, ++_pid); return w.active; };
const jogs = () => sent(CMD_JOG).map(b => [b[3], b.slice(7, 15).some(v => v)]);      // [camera, moving]
let _pad = null;
navigator.getGamepads = () => [_pad];
const stick = v => { _pad = {connected: true, axes: [0, 0, v, 0], buttons: Array(8).fill({value: 0})}; _lastJogSent = -1e9; _padPoll(); };
"""

RUNS = {}
# ---- 1, 2: a page that is open, and a second location is set up ---------------------------
RUNS["in use"] = (1376, 1008, "", COMMON + r"""
step('opens', all);
step('new hub', () => { say('new hub'); return all(); });
step('half', () => { say('hall/2'); return [all(), locAll()]; });
step('second', () => { say('foyer/2'); return all(); });
step('asked for names', () => sent(CMD_NAMES_GET).map(b => b.slice(7, -2)));
step('tap', () => { $('ext-place').click(); return all(); });
step('beside it', () => { $('place-sheet').click(); return where().asks; });
step('foyer', () => { $('ext-place').click(); $$('#place-list button')[1].click(); return all(); });
step('names now', () => sent(CMD_NAMES_GET).map(b => b.slice(7, -2)));
step('elsewhere', () => {
    setExtView(true); showExtPage('positions');
    const page = () => document.body.innerHTML; say('status 6');
    const a = page(); say('status 1'); return [a === page(), camSt[1].connected, camSt[1].slotOccupied, up()];
    function up() { return cams().up; } });
step('toasts', () => { _toasts.length = 0; say('ref 1', 'ref 6'); return _toasts.splice(0); });
step('another camera there', () => { say('foyer 6 9 8'); return all(); });
step('back', () => { chooseLoc(0); return all(); });
step('odd name', () => { say('odd name', 'foyer/2'); openPlaces(); const w = where(); $('place-sheet').click();
                         return [w, $$('#place-list b, #loc-tabs b, #ext-mnt-list b').length]; });
""")
# ---- 2: which one it is at ----------------------------------------------------------------
RUNS["first visit"] = (390, 844, "", COMMON + r"""
sizePortraitControls();
step('held', () => { const a = press(pJoy); _lastJogSent = -1e9; _jogFrame(); return [a, jogs()]; });
step('asks', () => { say('foyer/2'); const early = where().asks; say('hall/2'); return [early, all(), pJoy.active, jogs()]; });
step('no way round it', () => { $('place-sheet').click(); return where().asks; });
step('same buttons', () => { const b = $$('#place-list button')[1]; say('hall/2', 'foyer/2'); return b === $$('#place-list button')[1]; });
step('new one while it asks', () => { say('hall/3', 'foyer/3', 'third/3'); return where(); });
step('chosen', () => { $$('#place-list button')[1].click(); return all(); });
step('lost', () => { ws.readyState = 3; setWsSt(false); return all(); });
step('again', () => { ws.readyState = 1; setWsSt(true); say('hall/2', 'foyer/2'); return all(); });
step('tap', () => { $('p-stat').click(); return where().asks; });
""")
KNOWN = "localStorage.setItem('pts.location', JSON.stringify(%s));"
RUNS["comes back"] = (390, 844, KNOWN % "{at: 1, cams: [6, 7, 0, 8, 0]}", COMMON + r"""
step('before a word', all);
step('said', () => { say('hall/2', 'foyer/2'); return all(); });
step('one left', () => { say('hall/1'); return all(); });
step('there again', () => { say('hall/2', 'foyer/2'); return all(); });
step('two left', () => { say('hall/3', 'foyer/3', 'third/3'); const a = where().asks; say('hall/03', 'third/03'); return [a, all()]; });
""")
RUNS["another hub"] = (390, 844, KNOWN % "{at: 3, cams: [9, 0, 0, 0, 0]}", COMMON + r"""
step('before a word', all); step('said', () => { say('new hub'); return all(); });""")
for i, bad in enumerate(("'nonsense{'", "'5'", "JSON.stringify({at: '1', cams: [1, 2]})", "JSON.stringify({at: null, cams: [1, 2, 99, 0, 0]})")):
    RUNS[f"damaged {i}"] = (390, 844, f"localStorage.setItem('pts.location', {bad});", COMMON + "step('opens', all);")

# ---- 3: a change while something is going on ----------------------------------------------
RUNS["change"] = (390, 844, KNOWN % "{at: 0, cams: [1, 2, 3, 4, 5]}", COMMON + r"""
sizePortraitControls(); say('hall/2', 'foyer/2', 'status 1', 'status 6'); sent();
step('held stick', () => { press(pJoy); press(pHslZoom); _lastJogSent = -1e9; _jogFrame(); const a = jogs();
    chooseLoc(1); const b = jogs(); _lastJogSent = -1e9;
    return [a, b, pJoy.active, pHslZoom.active, _jogRafHandle, selCam]; });
step('held pad', () => { chooseLoc(0); stick(0); sent(); stick(.9); const a = jogs(); chooseLoc(1); const b = jogs();
    stick(.9); stick(.9); const c = jogs(); stick(0); const d = jogs(); stick(.9); const e = jogs(); stick(0); return [a, b, c, d, e]; });
step('modes', () => ['set', 'edit', 'clear'].map(m => { chooseLoc(0); setUiMode(m); chooseLoc(1); return uiMode; }));
step('more modes', () => { chooseLoc(0); setRunMode(true); const a = _runMode; chooseLoc(1); const b = _runMode;
    chooseLoc(0); _extSetMode = _extClearMode = _extLaSetMode = true; chooseLoc(1); return [a, b, _extSetMode, _extClearMode, _extLaSetMode]; });
step('calibration sheet', () => { chooseLoc(0); $('calib-sheet').classList.add('show'); chooseLoc(1); return visible($('calib-sheet')); });
step('stays', () => { setWsSt(false); setWsSt(true); myLoc = shownLoc = 0; say('hall/1'); selectCam(3); setUiMode('set'); sent(); press(pJoy);
    _lastJogSent = -1e9; _jogFrame(); jogs(); say('hall 3 first'); return [cams(), uiMode, pJoy.active, jogs()]; });
step('the one that is on', () => { pJoy.cancel(); camSt[8].connected = true; camSt[6].connected = false; say('hall/2', 'foyer/2'); chooseLoc(1); return selCam; });
""")

# ---- 4: no camera -------------------------------------------------------------------------
RUNS["no camera"] = (390, 844, "", COMMON + r"""
sizePortraitControls();
step('none', () => { say('none'); return [all(), $$('.cam-none').map(e => [e.parentElement.id, e.textContent])]; });
step('everything pressed', () => {
    sent();
    window.prompt = () => 'x'; window.alert = () => {}; window.confirm = () => true;
    const touch = w => { press(w); _lastJogSent = -1e9; _sendJog(false); _jogFrame(); w.cancel(); };
    [pJoy, pHslZoom, pHslSlider, joyRight, hslZoom, hslSlider].forEach(w => { ['portrait', 'landscape'].forEach(v => { _curView = v; touch(w); }); });
    setGcView(true); openMove(); sizeMoveControls(); [mvJoy, mvHslZoom, mvHslSlider].forEach(touch); closeMove(); setGcView(false);
    setExtView(true); showExtPage('positions'); sizeExtPosControls(); [extPosJoy, extPosHslZoom, extPosHslSlider].forEach(touch);
    stick(0); stick(1); stick(0);
    ['move', 'set', 'clear', 'edit'].forEach(m => { setUiMode(m); $$('.pos-btn').forEach(b => b.click()); setUiMode(m); });
    setUiMode('move');
    $$('button').filter(b => !/estop|loc-|btn-cam|gc-cam|exit|toggle|btn-to|btn-ext|cam-sheet|fs/.test(b.id) && !b.closest('#cfg-mounts, #place-sheet, #pair-sheet')).forEach(b => b.click());
    $$('canvas').forEach(c => c.click());
    [0, 1].forEach(d => laArrow(0, d)); setPreset('pt', 3, true); setPreset('sz', 3, true); toggleRun(0);
    showExtPage('config'); showExtPage('camera'); advSelect(0); camShowMode('adv'); camShowMode('every'); setExtView(false);
    return _sent.splice(0).filter(b => b[3] === 0); });
step('e-stop', () => { ['btn-estop-p', 'btn-estop-l', 'gc-estop', 'btn-estop-ext'].forEach(i => $(i).click()); return sent().map(b => [b[3], b[6]]); });
step('one comes', () => { say('one'); return all(); });
step('nobody is not nameless', () => [camName(0), camName(14)]);
""")

# ---- 5, 6: Config > Mounts ------------------------------------------------------------------
RUNS["config"] = (1376, 1008, KNOWN % "{at: 0, cams: [1, 2, 3, 4, 5]}", COMMON + r"""
const list = () => $$('#ext-mnt-list > *').map(e => e.className === 'mnt-where' ? e.textContent : [e.querySelector('.mnt-cam').firstChild.textContent,
    e.querySelector('small') ? e.querySelector('small').textContent : '', e.querySelector('.mnt-mac').textContent.slice(-2), !!e.querySelector('button'),
    hex(getComputedStyle(e.querySelector('.mnt-dot')).backgroundColor), e.querySelector('.mnt-via') ? e.querySelector('.mnt-via').textContent : '']);
const F = () => locFields(), fields = () => F().map(e => e.value);
const box = () => ({tabs: $$('#loc-tabs button').map(b => [b.textContent, b.className]), several: !$('loc-several').hidden,
    here: [$('loc-here').checked, $('loc-here').disabled], fields: fields(), off: F().map(e => e.disabled), heads: $$('#loc-cams b').map(b => b.textContent),
    hint: $('loc-name').placeholder, test: !$('loc-test').disabled, says: $('loc-state').textContent, color: getComputedStyle($('loc-state')).color});
const type = (el, text) => { el.focus(); el.value = text; el.dispatchEvent(new Event('input', {bubbles: true})); };
const leave = el => { el.dispatchEvent(new Event('change', {bubbles: true})); el.blur(); };
const put = (i, text) => { type(F()[i], text); leave(F()[i]); };
const locs_sent = () => sent(CMD_LOCATION);
const NAME = 0, ADDRESS = 1, CAM = 2, INPUT = 7;

setExtView(true); showExtPage('config');
step('quiet', () => { sent(); later(2000); later(2000); return [box(), locs_sent().length]; });       // the start's questions
step('opened', () => { showCfgSub('mounts'); return locs_sent(); });
step('one', () => { say('table', 'route', 'hall/1'); satNames = {1: '<i>Bar</i>'}; refreshMounts(); return [box(), list(), $$('#ext-mnt-list i').length]; });
step('two', () => { say('hall/2', 'foyer/2'); return [box(), list()]; });
step('names', () => { const a = _sent.splice(0).filter(b => b[6] === CMD_NAMES_GET).map(b => b.slice(7, -2)); say('name 7'); return [a, list()]; });
step('forget', () => { $$('#ext-mnt-list button').find(b => b.dataset.cam === '7').click(); return sent(CMD_PAIR_FORGET).map(b => [b[3], b[7]]); });
step('the other', () => { $$('#loc-tabs button')[1].click(); return [box(), shownLoc]; });
step('same nodes', () => { const a = [$$('#loc-tabs button')[0], $$('#ext-mnt-list button')[0]]; say('hall/2', 'foyer/2', 'table');
                           return [a[0] === $$('#loc-tabs button')[0], a[1] === $$('#ext-mnt-list button')[0]]; });
step('typing', () => { sent(); type(F()[NAME], 'Fo'); say('hall/2', 'foyer/2'); return [fields(), locs_sent()]; });
step('left', () => { leave(F()[NAME]); return locs_sent(); });
step('as it was', () => { put(NAME, 'Foyer'); return locs_sent(); });
step('long name', () => { put(NAME, '  Zweites Foyer Mitte ganz '); return locs_sent(); });
step('here', () => { say('hall/2', 'foyer/2'); $('loc-here').click(); return [box(), all()]; });
step('back', () => { $$('#loc-tabs button')[0].click(); sent(); return [box(), fields()]; });
step('address', () => { type(F()[ADDRESS], '10.0'); say('hall/2'); leave(F()[ADDRESS]); const a = [locs_sent(), box()]; say('hall/2');
                        const b = fields(); put(CAM, '9'); const c = locs_sent(); put(ADDRESS, ' 10,0.0,7 '); return [a, b, c, locs_sent(), (say('hall/2'), box())]; });
step('twice', () => { put(CAM + 1, '3'); const a = [locs_sent(), box().says]; put(CAM + 2, '2'); const b = locs_sent(); say('hall/2'); return [a, b, fields()]; });
step('odd numbers', () => [[CAM, '99'], [CAM + 4, ''], [INPUT, '250'], [INPUT, '-3'], [INPUT + 3, '7']].map(([i, v]) => { say('hall/2'); put(i, v); return locs_sent(); }));
step('nothing new', () => { say('hall/2'); put(CAM, '01'); put(NAME, ' Concert hall '); const s = locs_sent(); say('hall/2'); return [s, fields()]; });
step('look away', () => { say('hall/2'); type(F()[NAME], 'Hal'); leave(F()[NAME]); $$('#loc-tabs button')[1].click(); return [locs_sent(), fields(), box().says]; });
step('wrong and away', () => { lookAtLoc(0); put(ADDRESS, '1.2'); lookAtLoc(1); const a = box(); lookAtLoc(0); return [locs_sent(), a.says, fields()[ADDRESS]]; });
step('test', () => { lookAtLoc(1); $('loc-test').click(); return locs_sent(); });
step('add', () => { $$('#loc-tabs button')[2].click(); const s = locs_sent(), before = _locLook; say('hall/3', 'foyer/3', 'third/3'); return [s, before, box()]; });
step('full house', () => { const l = locs[2]; [0, 1, 2, 3].forEach(n => locHeard(Object.assign({}, l, {no: n, there: 15, cams: [0, 0, 0, 0, 0]}))); return box().tabs; });
step('remove', () => { say('hall/2', 'foyer/2'); lookAtLoc(1); sent(); const asked = []; window.confirm = t => { asked.push(t); return asked.length > 1; };
    $('loc-remove').click(); const a = locs_sent(); $('loc-remove').click(); const b = locs_sent(); say('hall/1'); return [asked, a, b, box(), all()]; });
for (const n of ['hall/1', 'on, no name', 'calling', 'full', 'osc', 'nobody', 'test'])
    step('state ' + n, () => { say(n); return box(); });
step('cut short', () => { const was = locs[0]; [[], [0, 1], [0, 1, 1, 3, 1, 40, 1, 2], [9, 1, 1, 0, 0, 0].concat(Array(19).fill(0))].forEach(
    p => onPkt(buildPkt(HUB_SENTINEL, CMD_LOCATION, p))); return locs[0] === was; });
step('addresses', () => ['1.2.3.4', '255.255.255.255', '256.1.1.1', '1.2.3', '1.2.3.4.5', 'a.b.c.d', '1..2.3', '', '  '].map(ipBytes));
step('asks', () => { sent(); later(2000); const a = locs_sent().length; showCfgSub('cameras'); later(2000); later(2000); return [a, locs_sent().length]; });
step('no hub', () => { showCfgSub('mounts'); ws.readyState = 3; setWsSt(false); return box(); });
""")

# ---- 7: a hub from before the locations -----------------------------------------------------
RUNS["old hub"] = (1376, 1008, "", COMMON + r"""
step('asks', () => { let n = 0; for (let i = 0; i < 20; i++) { later(2000); n += sent(CMD_LOCATION).length; } return n; });
step('cameras', all);
setExtView(true); showExtPage('config'); showCfgSub('mounts');
step('list', () => { say('old table', 'old route'); return [$$('.mnt-row').length, mountTable.length, mountRoute.length, $$('.mnt-where').length, $$('.mnt-via').length]; });
step('says', () => { later(2000); return [$('loc-state').textContent, locFields().every(e => e.disabled), $$('#loc-tabs button').length]; });
""")

# ---- 8: on the screen ---------------------------------------------------------------------------
SIZES = {"phone": (390, 844), "small phone": (360, 640), "phone on its side": (844, 390), "tablet": (1376, 1008), "small tablet": (1133, 720), "upright tablet": (820, 1156)}
for name, (w, h) in SIZES.items():
    RUNS["size " + name] = (w, h, KNOWN % "{at: 1, cams: [6, 7, 0, 8, 0]}", COMMON + r"""
const off = els => els.map(e => [e, e.getBoundingClientRect()]).filter(([e, b]) => b.width <= 0 || b.height <= 0 || b.left < 0 || b.right > innerWidth + .5)
    .map(([e, b]) => [e.id || e.textContent.trim().slice(0, 20) || e.tagName, Math.round(b.left), Math.round(b.right)]);
say('table', 'route', 'hall/2', 'foyer/2'); satNames = {1: 'Stage left 1'};
step('place', () => { const b = $$('.place').find(visible).getBoundingClientRect(); return [b.width, b.height, b.left >= 0 && b.right <= innerWidth && b.bottom <= innerHeight]; });
step('sheet', () => { openPlaces(); const b = $('place-card').getBoundingClientRect(); const o = [off($$('#place-list button')), b.top >= 0 && b.bottom <= innerHeight]; closePlaces(); return o; });
setExtView(true); showExtPage('config'); showCfgSub('mounts');
step('header', () => { const b = $('btn-estop-ext').getBoundingClientRect(); return [off($$('.ext-header button').filter(e => !e.hidden)), b.top >= 0 && b.bottom < innerHeight / 2]; });
step('mounts', () => [off($$('#cfg-mounts button, #cfg-mounts input, #cfg-mounts .mnt-mac, #cfg-mounts .mnt-via')), $$('#cfg-mounts .mnt-via').length]);
""")

pm = re.search(r'R"rawhtml\((.*)\)rawhtml"', WEB, re.S)
assert pm, "the page's raw string not found in web_app.h"
tmp = pathlib.Path(tempfile.mkdtemp(prefix="wkloc-"))
try:
    r = subprocess.run(["swiftc", "-O", str(REPO / "tools/wkshot.swift"), "-o", str(tmp / "wkshot")], capture_output=True, text=True)
    assert r.returncode == 0, "wkshot.swift does not compile:\n" + r.stderr[-2000:]

    def run(name):
        w, h, before, js = RUNS[name]
        (tmp / f"{name}.html").write_text(HOOK % before + pm.group(1))
        (tmp / f"{name}.js").write_text(js)
        rr = subprocess.run([str(tmp / "wkshot"), str(tmp / f"{name}.html"), str(w), str(h), "-", str(tmp / f"{name}.js")],
                            capture_output=True, text=True, timeout=60)
        assert rr.returncode == 0, f"{name}: wkshot failed ({rr.returncode}): {rr.stderr.strip()}"
        got = json.loads(rr.stdout.strip().splitlines()[-1])
        assert not got["errors"] and not got["stepErrors"], f"{name}: the page threw: {got['errors']} {got['stepErrors']}"
        return got["got"]
    with ThreadPoolExecutor(max_workers=6) as ex:
        G = dict(zip(RUNS, ex.map(run, RUNS)))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

ROW = ["#A5D6A7", "#90CAF9", "#D4B800", "#80CBC4", "#CE93D8"]
TILE = ["#1B3A1D", "#1A2E45", "#332B00", "#002E2A", "#2E1040"]
HUB = ["Connected to hub"] * 3


def shows(d, rows, sel, what):
    """Every place on the page has these cameras, in the colours of their rows."""
    cams = [c for c in rows if c]
    colors = [ROW[i] for i, c in enumerate(rows) if c]
    assert d["bars"] == [cams] * 4 and d["rows"] == d["panel"] == d["pick"] == cams and d["cards"] == len(cams), \
        f"{what}: buttons {d['bars']}, rows {d['rows']}, cards {d['cards']}, Camera page {d['panel']}, its picker {d['pick']}"
    assert d["colors"] == d["card"] == colors, f"{what}: colours {d['colors']}, cards {d['card']}"
    assert d["sel"] == sel and d["on"] == ([sel] if sel else []), f"{what}: chosen {d['sel']}, its button {d['on']}"
    if sel:
        assert d["tile"] == TILE[rows.index(sel)], f"{what}: the tiles' colour {d['tile']}"


FIVE, FOYER = [1, 2, 3, 4, 5], [6, 7, 0, 8, 0]
bare = lambda pkt: [pkt[2], pkt[3]] + list(pkt[6:-2])             # without the running number and the checksum
same = lambda got, want: [bare(g) for g in got] == [bare(w) for w in want]

# ---- 1.
print("1. whose cameras:")
U = G["in use"]
for step in ("opens", "new hub"):
    shows(U[step], FIVE, 1, step)
    assert U[step]["says"] == HUB and U[step]["ext"] is None and not U[step]["asks"] and not U[step]["tap"], f"{step}: one location is nothing to talk about: {U[step]}"
d, whole = U["half"]
shows(d, FIVE, 1, "one of two said")
assert not whole and d["ext"] is None, f"one of the two heard: {d['ext']}"
d = U["foyer"]
shows(d, FOYER, 6, "over to the foyer")
assert d["says"] == ["Foyer"] * 3 and d["ext"] == "Foyer" and not d["asks"], f"it says where it is: {d['says']}, {d['ext']}"
assert U["asked for names"] == [], f"names of cameras nobody looks at: {U['asked for names']}"
assert U["names now"] == [[6, 7, 8]], f"asked for the names of {U['names now']}"
same_page, up, occupied, dots = U["elsewhere"]
assert same_page, "a word from the hall's camera 1 changes the foyer's page"
assert up and occupied == 7 and dots == [True, False, False], f"and is not forgotten: {up}, {occupied}; the foyer's own {dots}"
assert U["toasts"] == ["CAM 6: reference set"], f"messages about another location's cameras: {U['toasts']}"
shows(U["another camera there"], [6, 9, 0, 8, 0], 6, "camera 9 instead of 7")
d = U["back"]
shows(d, FIVE, 1, "back to the hall")
assert d["up"] == [True] + [False] * 4, f"camera 1 was heard meanwhile: {d['up']}"
w, bold = U["odd name"]
assert w["ext"] == '<b>"&\'x</b> é' and w["list"][0][0] == w["ext"] and not bold, f"a name is text, never markup: {w['ext']}, {w['list']}"
print("   buttons, rows, cards, the Camera page: this location's, by row    OK")

# ---- 2.
print("\n2. which one:")
d = U["second"]
shows(d, FIVE, 1, "a second one is set up")
assert not d["asks"] and d["ext"] == "Concert hall" and d["says"] == ["Concert hall"] * 3 and d["tap"] == 3, f"a page in use is not interrupted, only told: {d['asks']}, {d['ext']}"
assert U["tap"]["asks"] and U["tap"]["list"] == [["Concert hall", "Camera 1, 2, 3, 4, 5", False], ["Foyer", "Camera 6, 7, 8", False]], f"a tap on its name: {U['tap']['list']}"
assert U["beside it"], "a device that was never told: a tap beside the question ends it"
assert U["foyer"]["saved"] == {"at": 1, "cams": FOYER}, f"remembered: {U['foyer']['saved']}"
V = G["first visit"]
took, moving = V["held"]
assert took and moving == [[1, True]], f"the stick, before the hub answers: {took}, {moving}"
early, d, active, stop = V["asks"]
assert not early and d["asks"] and len(d["list"]) == 2, f"it asks once it has heard both: {early}, {d['asks']}, {d['list']}"
assert not active and stop and all(m == [1, False] for m in stop), f"the question covers the stick, which lets go: {active}, {stop}"
assert V["no way round it"], "a tap beside the question ends it although nobody has answered"
assert V["same buttons"], "the buttons are built again at every word of the hub: a tap can be lost"
d = V["new one while it asks"]
assert d["asks"] and d["list"][2] == ["Location 3", "No cameras yet", False], f"a third one while it asks: {d['list']}"
d = V["chosen"]
shows(d, FOYER, 6, "chosen")
assert not d["asks"] and d["saved"]["at"] == 1, d
d = V["lost"]
shows(d, FOYER, 6, "no connection")
assert d["says"] == ["Reconnecting…"] * 3 and d["ext"] is None and not d["tap"], d
shows(V["again"], FOYER, 6, "connected again")
assert not V["again"]["asks"] and V["again"]["says"] == ["Foyer"] * 3, V["again"]
assert V["tap"], "a tap on the phone's status line does not ask"
B = G["comes back"]
shows(B["before a word"], FOYER, 6, "opened again, before the hub has said a word")
for step in ("said", "there again"):
    shows(B[step], FOYER, 6, step)
    assert not B[step]["asks"] and B[step]["says"][0] == "Foyer", f"{step}: {B[step]}"
shows(B["one left"], FIVE, 1, "its location removed, one left")
assert not B["one left"]["asks"] and B["one left"]["says"] == HUB, B["one left"]
before, d = B["two left"]
shows(d, FIVE, 1, "its location removed, two left")
assert not before and d["asks"] and [x[0] for x in d["list"]] == ["Concert hall", "Location 3"], f"two left: which of them? {d['list']}"
H = G["another hub"]
shows(H["before a word"], [9, 0, 0, 0, 0], 9, "at another hub")
shows(H["said"], FIVE, 1, "that knows one location")
assert H["said"]["saved"]["at"] == 3, f"what was chosen for the other hub is kept: {H['said']['saved']}"
for i in range(4):
    shows(G[f"damaged {i}"]["opens"], FIVE, 1, f"a memory that makes no sense ({i})")
print("   asked when the page opens, never in use; remembered; gone is gone  OK")

# ---- 3.
print("\n3. a change:")
C = G["change"]
moving, after, stick_on, fader_on, loop, sel = C["held stick"]
assert moving == [[1, True]] and after and all(m == [1, False] for m in after) and not stick_on and not fader_on and loop is None and sel == 6, \
    f"a stick held at the change: {moving}, then {after}; still held {stick_on} {fader_on}"
a, b, c, d, e = C["held pad"]
assert a == [[1, True]] and b and all(m == [1, False] for m in b), f"a controller held at the change: {a}, then {b}"
assert c == [] and d == [], f"it moves a camera nobody chose: {c} {d}"
assert e == [[6, True]], f"let go and pushed again it moves the new one: {e}"
assert C["modes"] == ["move"] * 3, f"SET, EDIT, CLEAR after a change: {C['modes']}"
assert C["more modes"] == [True, False, False, False, False], f"Run and the Extended view's SET, CLEAR: {C['more modes']}"
assert not C["calibration sheet"], "the other camera's calibration stays on the screen"
d, mode, held, sentjogs = C["stays"]
shows(d, [3, 1, 2, 4, 5], 3, "the same cameras in another order")
assert mode == "move" and held and not sentjogs, f"the chosen camera is still there and goes on: {mode}, {held}, {sentjogs}"
assert C["the one that is on"] == 8, f"of the new ones, one that is on is chosen: {C['the one that is on']}"
print("   what moves stops, SET and Run end, a held controller waits          OK")

# ---- 4.
print("\n4. no camera:")
N = G["no camera"]
d, says = N["none"]
shows(d, [0] * 5, 0, "a location without cameras")
bars = {i: t for i, t in says}
assert set(bars) == {"p-cam-bar", "l-cam-bar", "gc-cam-bar", "ext-pos-cam-bar", "ext-pos-table", "ext-config-cams", "camc-rows"}, bars
assert "in the Extended view, under Config, Mounts" in bars["p-cam-bar"] and "Extended" not in bars["ext-pos-table"] and "Config, Mounts" in bars["ext-pos-table"], bars
assert N["everything pressed"] == [], f"sent to number 0, which is every mount: {N['everything pressed']}"
assert N["e-stop"] == [[0, int(Cmd.E_STOP)]] * 4, f"the E-STOP is for them all: {N['e-stop']}"
shows(N["one comes"], [0, 14, 0, 0, 0], 14, "a camera is put there")
assert N["nobody is not nameless"] == ["No camera", "CAM 14"]
print("   nothing goes out for number 0 but the E-STOP; it says where to go   OK")

# ---- 5.
print("\n5. the pairing list:")
K = G["config"]
first, asks = K["quiet"]
assert asks == 2 and first["fields"] == [""] * 12 and all(first["off"]) and not first["tabs"] and not first["test"], f"before the hub answers: {first}, asked {asks} times"
assert same(K["opened"], [L.pkt_ask()]), f"opened, it asks: {K['opened']}"
one, mounts, italics = K["one"]
un = lambda c, color: [f"CAM {c}", "", " —", False, color, ""]
GREY = "#888888"
assert mounts == [["CAM 1", "", "01", True, ROW[0], ""], ["CAM 2", "", "02", True, ROW[1], "via SAT 2"], un(3, ROW[2]), un(4, ROW[3]), un(5, ROW[4]),
                  "At no location yet", ["CAM 6", "", "06", True, GREY, ""], ["CAM 7", "", "07", True, GREY, "via <i>Bar</i>"], ["CAM 11", "", "0b", True, GREY, ""]], mounts
assert not italics, "a satellite's name is taken for markup"
two, mounts = K["two"]
assert [m for m in mounts if isinstance(m, str)] == ["Concert hall", "Foyer", "At no location yet"], f"its groups: {mounts}"
assert [m[0] if isinstance(m, list) else m for m in mounts[6:]] == ["Foyer", "CAM 6", "CAM 7", "At no location yet", "CAM 11"], mounts
asked, mounts = K["names"]
assert sorted(sum(asked, [])) == [1, 2, 3, 4, 5, 6, 7, 8, 11], f"the names this page has not heard, each asked for once: {asked}"
assert ["CAM 7", "Bar"] in [m[:2] for m in mounts], f"and shown: {mounts}"
assert K["forget"] == [[HUB_SENTINEL, 7]], f"Forget on another location's camera: {K['forget']}"
assert K["same nodes"] == [True, True], f"built again at every word of the hub, and a tap can be lost: tabs, Forget: {K['same nodes']}"
print("   every mount the hub knows, under its location                     OK")

# ---- 6.
print("\n6. the Location box:")
HF = ["Concert hall", IP, "1", "2", "3", "4", "5", "1", "2", "3", "", "12"]
FF = ["Foyer", IP2, "6", "7", "", "8", "", "1", "2", "", "300", ""]
assert one["fields"] == HF and not any(one["off"]) and not one["several"] and one["tabs"] == [["Concert hall", "active"], ["+ Add", "add"]], one
assert one["heads"] == ["CAM 1", "CAM 2", "CAM 3", "CAM 4", "CAM 5"] and one["hint"] == "Location 1" and one["says"] == f"Connected to {ATEM}." and not one["test"], one
assert two["several"] and two["here"] == [True, True] and two["tabs"] == [["Concert hall", "active"], ["Foyer", ""], ["+ Add", "add"]] and two["fields"] == HF, two
o, shown = K["the other"]
assert o["fields"] == FF and o["here"] == [False, False] and o["heads"] == ["CAM 6", "Bar", "—", "CAM 8", "—"] and o["says"].startswith(f"No answer from {IP2}") and o["test"], o
assert shown == 0, "looking at another location moves this device there"
f, s = K["typing"]
assert f == ["Fo"] + FF[1:] and not s, f"while somebody types: {f}, sent {s}"
hall_ = L.Location(0, IP, (1, 2, 3, 4, 5), (1, 2, 3, 0, 12), "Concert hall")
foyer_ = L.Location(1, IP2, (6, 7, 0, 8, 0), (1, 2, 0, 300, 0), "Foyer")
from dataclasses import replace  # noqa: E402
# 300 is an input no switcher here has; what is sent is what the field allows
f99 = replace(foyer_, inputs=(1, 2, 0, 99, 0))
assert same(K["left"], [L.pkt_set(replace(f99, name="Fo"))]), f"the name, when the field is left: {K['left']}"
assert same(K["as it was"], [L.pkt_set(f99)]) and same(K["long name"], [L.pkt_set(replace(f99, name="Zweites Foyer Mi"))]), \
    f"{K['as it was']}, 16 bytes at most: {K['long name']}"
b_, d = K["here"]
shows(d, FOYER, 6, "This device is here")
assert b_["here"] == [True, True] and d["saved"]["at"] == 1 and d["ext"] == "Foyer", b_
b_, f = K["back"]
assert f == HF and b_["here"] == [False, False], b_
(s, b_), f, c, right, after = K["address"]
assert not s and b_["fields"][1] == "10.0" and "not an address" in b_["says"] and f[1] == "10.0", f"half an address: sent {s}, {b_['says']}"
assert not c, f"another field while the address is wrong: {c}"
assert same(right, [L.pkt_set(replace(hall_, address="10.0.0.7", cams=(9, 2, 3, 4, 5)))]), f"put right, with commas from a number pad: {right}"
assert after["fields"] == HF and after["says"].startswith("Connected"), f"then the hub's word counts again: {after}"
(s, says), b, f = K["twice"]
assert not s and says == "Camera 3 is there twice.", f"a camera twice: sent {s}, {says!r}"
assert same(b, [L.pkt_set(replace(hall_, cams=(1, 3, 2, 4, 5)))]) and f == HF, f"two of them exchanged: {b}"
c99, none, i250, minus, i7 = K["odd numbers"]
assert same(c99, [L.pkt_set(replace(hall_, cams=(NUM_MOUNTS, 2, 3, 4, 5)))]), f"camera 99: {c99}"
assert same(none, [L.pkt_set(replace(hall_, cams=(1, 2, 3, 4, 0)))]), f"no camera in row 5: {none}"
assert same(i250, [L.pkt_set(replace(hall_, inputs=(99, 2, 3, 0, 12)))]) and same(minus, [L.pkt_set(replace(hall_, inputs=(0, 2, 3, 0, 12)))]), f"inputs 250 and -3: {i250} {minus}"
assert same(i7, [L.pkt_set(replace(hall_, inputs=(1, 2, 3, 7, 12)))]), f"camera 4 on input 7: {i7}"
s, f = K["nothing new"]
assert not s and f == HF, f"01 for 1, and the name with a space behind it: sent {s}, {f}"
s, f, says = K["look away"]
assert same(s, [L.pkt_set(replace(hall_, name="Hal"))]) and f == FF and says.startswith("No answer"), f"typed, then another tab: {s}, {f}"
s, says, address = K["wrong and away"]
assert not s and says.startswith("No answer") and address == IP, f"half an address left behind: {s}, {says!r}, {address!r}"
assert same(K["test"], [L.pkt_test(1)]), f"Test: {K['test']}"
s, before, b_ = K["add"]
assert same(s, [L.pkt_set(L.Location(2, "", EMPTY, EMPTY, ""))]), f"Add: {s}"
assert before == 1 and b_["tabs"][2] == ["Location 3", "active"] and b_["fields"] == [""] * 12 and b_["hint"] == "Location 3", f"shown when the hub has it: {before}, {b_}"
assert len(K["full house"]) == 4 and ["+ Add", "add"] not in K["full house"], f"four are all there can be: {K['full house']}"
asked, no, yes, b_, d = K["remove"]
assert len(asked) == 2 and "Remove Foyer from the hub, for every screen?" in asked[0] and "stay paired" in asked[0] and not no, f"asked first, and No is no: {asked}, {no}"
assert same(yes, [L.pkt_remove(1)]) and b_["tabs"][0] == ["Concert hall", "active"] and not b_["several"], f"Remove: {yes}, {b_}"
shows(d, FIVE, 1, "its location removed in the box")
WANT = {"hall/1": (f"Connected to {ATEM}.", False), "on, no name": ("Connected to the switcher.", False),
        "calling": (f"No answer from {IP}. The hub goes on asking.", True), "full": (f"{IP} has no connection free: too many programs and panels use it at once.", True),
        "osc": ("Told over OSC.", False), "nobody": ("Nobody says what is on air here: no borders.", True), "test": ("Nobody says what is on air here: no borders.", True)}
for n, (says, can_test) in WANT.items():
    assert K["state " + n]["says"] == says and K["state " + n]["test"] == can_test, f"{n}: {K['state ' + n]}"
assert len({K["state " + n]["color"] for n in ("hall/1", "calling", "full", "nobody")}) == 4, "connected, no answer, refused and nobody in the same colour"
assert K["cut short"], "an answer that is cut short changes what is shown"
assert K["addresses"] == [[1, 2, 3, 4], [255] * 4, None, None, None, None, None, [0] * 4, [0] * 4], f"addresses: {K['addresses']}"
assert K["asks"] == [1, 0], f"asked every 2 s while somebody looks, and only then: {K['asks']}"
b_ = K["no hub"]
assert b_["says"] == "No connection to the hub." and all(b_["off"]) and not b_["test"] and not b_["tabs"], b_
print("   sent as the PC app sends it; what is typed is not overwritten       OK")

# ---- 7.
print("\n7. a hub that knows no locations:")
O = G["old hub"]
assert 3 <= O["asks"] <= 8, f"asked {O['asks']} times in 40 s although nobody looks at them"
shows(O["cameras"], FIVE, 1, "an old hub")
assert O["cameras"]["says"] == HUB and not O["cameras"]["asks"]
assert O["list"] == [5, 5, 5, 0, 1], f"its table and routes of five: {O['list']}"
says, off, tabs = O["says"]
assert "newer firmware" in says and off and not tabs, f"the box: {says!r}, fields off {off}, {tabs} tabs"
print("   cameras 1 to 5, and the box says why                               OK")

# ---- 8.
print("\n8. on the screen:")
for name in SIZES:
    s = G["size " + name]
    w, h, inside = s["place"]
    assert inside and w >= 44 and h >= 22, f"{name}: the location's name, to be tapped: {w} x {h}, on the screen: {inside}"
    assert s["sheet"] == [[], True], f"{name}: the question: {s['sheet']}"
    assert s["header"] == [[], True], f"{name}: the Extended view's top line, with the E-STOP: {s['header']}"
    assert s["mounts"] == [[], 2], f"{name}: off the screen on Config's Mounts page: {s['mounts']}"
print("   " + ", ".join(SIZES) + "  OK")
print("\nALL CHECKS PASSED")
