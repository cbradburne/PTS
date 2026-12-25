#!/usr/bin/env python3
"""Every finger on the hub display's glass keeps what it holds.

Found on 2026-12-25: with a finger on the PAN / TILT stick and another on ZOOM, letting go
of the stick handed it to the finger on the zoom.  The camera swung towards that one at
nearly full speed until it lifted too, and the zoom stopped.  The touch chip closes the gap
a lifted finger leaves in its list, and the display went by the place in the list.  It now
goes by the number the chip gives a finger, and each finger has a device of its own.

  1  the numbers and places the board reads from the touch chip
  2  played on the display's own code (p4_host.py):
     A  the stick and the zoom: the one let go stops, the other goes on, whichever it is
     B  the same with the chip's list the other way round
     C  the stick, the zoom and the slider at once; and the E-STOP with a fourth finger
     D  a finger that lands as another lifts takes over nothing
     E  a second finger's tap, while the first holds on; what was let go can be taken again

Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib
import shutil
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "tools"), str(REPO / "pc_app")]
import p4_host

cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not cxx or sys.platform == "win32":
    print("no C++ compiler — skipping the display's fingers.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

# ---------------------------------------------------------------------------------------
print("1. From the touch chip:")
def cut(name, start, end):
    text = (REPO / "firmware/esp32_display_p4" / name).read_text(encoding="utf-8")
    i = text.index(start)
    return text[i:text.index(end, text.index(start) + len(start)) + len(end)]

READ = r'''
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <vector>
#define constrain(v, lo, hi) ((v) < (lo) ? (lo) : (v) > (hi) ? (hi) : (v))
static const int BOARD_LCD_W = 1024, BOARD_LCD_H = 600;
static const bool TOUCH_MIRROR_XY = MIRROR, DISPLAY_FLIP = false;
''' + cut("board_p4.h", "struct TouchPoint", "\n") + cut("board_p4.h", "#define TOUCH_POINTS", "\n") + r'''
static uint8_t  _gt_addr = 0x5D;
static uint8_t  _regs[1 + 40];              // 0x814E, and the points behind it
static bool     _fails = false;
static int      _reads = 0;
static bool gt_read(uint16_t reg, uint8_t *buf, int n) {
    _reads++;
    if (_fails && reg == 0x814F) return false;
    memcpy(buf, _regs + (reg - 0x814E), n);
    return true;
}
static void gt_write8(uint16_t reg, uint8_t v) { _regs[reg - 0x814E] = v; }
static int        _gt_n = 0;
static TouchPoint _gt[TOUCH_POINTS];
''' + cut("board_p4.cpp", "int board_touch_read(", "\n}\n") + r'''
static void chip(std::vector<TouchPoint> f, uint8_t count = 0) {
    memset(_regs, 0xEE, sizeof _regs);
    _regs[0] = 0x80 | (count ? count : (uint8_t)f.size());
    for (size_t i = 0; i < f.size(); i++) {
        uint8_t *p = _regs + 1 + i * 8;
        p[0] = f[i].id; p[1] = f[i].x & 0xFF; p[2] = f[i].x >> 8; p[3] = f[i].y & 0xFF; p[4] = f[i].y >> 8;
    }
}
static void say() {
    TouchPoint p[TOUCH_POINTS];
    const int n = board_touch_read(p);
    for (int i = 0; i < n; i++) printf("%d at %d,%d; ", p[i].id, p[i].x, p[i].y);
    printf("\n");
}
int main() {
    chip({ { 0, 100, 200 } });                                  say();
    say();                                                      // nothing new: as before
    chip({ { 0, 101, 201 }, { 1, 700, 300 } });                 say();
    chip({ { 1, 702, 303 } });                                  say();
    chip({ { 1, 703, 304 }, { 0, 5, 6 } }); _fails = true;      say();    // the bus failed: as before
    _fails = false;
    chip({ { 4, 1023, 599 }, { 2, 0, 0 }, { 0, 9, 9 }, { 3, 2000, 1000 }, { 1, 7, 7 } }, 9);  say();
    chip({});                                                   say();
}
'''
def compiled(mirror):
    tmp = pathlib.Path(tempfile.mkdtemp())
    try:
        (tmp / "t.cpp").write_text(READ)
        r = subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-DMIRROR={mirror}",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=undefined",
                            str(tmp / "t.cpp"), "-o", str(tmp / "t")], capture_output=True, text=True)
        assert r.returncode == 0, "does not compile:\n" + r.stderr[-3000:]
        r = subprocess.run([str(tmp / "t")], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, f"broke off:\n{r.stderr[-3000:]}"
        return [l.strip() for l in r.stdout.splitlines()]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
got = compiled("false")
assert got == ["0 at 100,200;"] * 2 + ["0 at 101,201; 1 at 700,300;", "1 at 702,303;", "1 at 702,303;",
               "4 at 1023,599; 2 at 0,0; 0 at 9,9; 3 at 1023,599; 1 at 7,7;", ""], "\n".join(got)
got = compiled("true")
assert got[2] == "0 at 922,398; 1 at 323,299;", got[2]
print("   each finger with its number, where the gap was closed       OK")

# ---------------------------------------------------------------------------------------
print("2. Played, with fingers on the glass:")
PLAN = r'''
static lv_point_t mid(lv_obj_t *o) { lv_area_t a; lv_obj_get_coords(o, &a); return { (a.x1 + a.x2) / 2, (a.y1 + a.y2) / 2 }; }
// Finger k lands so far from the middle of o: 0 is the chip's first.
static void land(int k, lv_obj_t *o, int dx = 0, int dy = 0) {
    const lv_point_t p = mid(o);
    if (!k) { _finger_x = (int16_t)(p.x + dx); _finger_y = (int16_t)(p.y + dy); _finger = true; }
    else    _more[k - 1] = { true, (int16_t)(p.x + dx), (int16_t)(p.y + dy) };
}
static void lift(int k) { if (!k) _finger = false; else _more[k - 1].down = false; }
static SentJog last() { return _jogs.empty() ? SentJog() : _jogs.back(); }
// Since they were last forgotten, no jog had more on an axis than this.
static bool never(int pan, int tilt, int slider, int zoom) {
    for (const SentJog &j : _jogs) if (abs(j.pan) > pan || abs(j.tilt) > tilt || abs(j.slider) > slider || abs(j.zoom) > zoom) return false;
    return true;
}
static SentJog _was;
static void both(const char *how) {
    static const char *_how;
    then(0, [how] { _how = how; });
    // the stick is let go first
    then(300, [] { land(0, _joy_pt.bg, 0, -30); });
    then(200, [] { land(1, _hsl_zoom.bg, 50); });
    then(300, [] { _was = last();
                   CHECK(_was.mount == 2 && !_was.pan && _was.tilt > 200 && _was.zoom > 200, "%s: both held: pan %d tilt %d zoom %d", _how, _was.pan, _was.tilt, _was.zoom);
                   _jogs.clear(); lift(0); });
    then(400, [] { CHECK(!last().pan && !last().tilt, "%s: the stick was let go: pan %d tilt %d", _how, last().pan, last().tilt);
                   CHECK(last().zoom == _was.zoom, "%s: the stick was let go, and the zoom went from %d to %d", _how, _was.zoom, last().zoom);
                   CHECK(never(0, _was.tilt, 0, _was.zoom), "%s: the stick was let go, and for a moment it moved otherwise", _how);
                   CHECK(!_jog_pan && !_jog_tilt && lv_obj_get_x(_joy_pt.thumb) == ui_sx(JOY_SIZE / 2 - JOY_THUMB_SIZE / 2), "%s: the stick is not back in the middle", _how);
                   land(1, _hsl_zoom.bg, -40); });
    then(200, [] { CHECK(last().zoom < -100, "%s: it does not follow the finger on the zoom any more: %d", _how, last().zoom); lift(1); });
    then(200, [] { CHECK(!last().zoom && !last().pan && !last().tilt, "%s: all let go: pan %d tilt %d zoom %d", _how, last().pan, last().tilt, last().zoom); _jogs.clear(); });
    // the zoom is let go first
    then(500, [] { land(0, _joy_pt.bg, 25, 0); });
    then(200, [] { land(1, _hsl_zoom.bg, 50); });
    then(300, [] { _was = last(); _jogs.clear(); lift(1); });
    then(400, [] { CHECK(_was.pan > 200 && last().pan == _was.pan && !last().zoom, "%s: the zoom was let go: pan %d, before %d, zoom %d", _how, last().pan, _was.pan, last().zoom);
                   CHECK(never(_was.pan, 0, 0, _was.zoom), "%s: the zoom was let go, and for a moment it moved otherwise", _how); lift(0); });
    then(200, [] { CHECK(!last().pan, "%s: the stick was let go last: pan %d", _how, last().pan); _jogs.clear(); });
}
static void plan() {
    then(200, [] { for (int m = 1; m <= 4; m++) hub_ui_update_cam((uint8_t)m, 0, FLAG_HAS_SLIDER, -50, DISP_CAM_BLE_LINKED, 0, 0);
                   hub_ui_update_slots(2, 0x3FF, 0, 0xFF, 0);
                   _pending_cam = 1; _pending_action = NavAction::OPEN_DETAIL; });
    both("A");
    then(0, [] { _backwards = true; });
    both("B: the other way round");
    then(0, [] { _backwards = false; });

    // C. three at once, and the E-STOP
    then(300, [] { land(0, _hsl_sl.bg, 60); });
    then(100, [] { land(1, _joy_pt.bg, -25, 0); });
    then(100, [] { land(2, _hsl_zoom.bg, 60); });
    then(300, [] { _was = last();
                   CHECK(_was.slider > 200 && _was.pan < -200 && _was.zoom > 200, "C: three held: slider %d pan %d zoom %d", _was.slider, _was.pan, _was.zoom);
                   _sent.clear(); land(3, _det_estop); });
    then(100, [] { CHECK(sent(CMD_E_STOP) == 1 && _sent[0].mount == 0, "C: a fourth finger on the E-STOP, and it went out %d times", sent(CMD_E_STOP)); lift(3); });
    then(300, [] { CHECK(sent(CMD_E_STOP) == 1, "C: the E-STOP let go, and it has gone out %d times", sent(CMD_E_STOP)); _jogs.clear(); lift(1); });
    then(300, [] { CHECK(!last().pan && last().slider == _was.slider && last().zoom == _was.zoom, "C: the middle one of three let go: slider %d pan %d zoom %d", last().slider, last().pan, last().zoom);
                   CHECK(never(-_was.pan, 0, _was.slider, _was.zoom), "C: for a moment it moved otherwise"); lift(0); });
    then(300, [] { CHECK(!last().slider && last().zoom == _was.zoom, "C: then the slider's: slider %d zoom %d", last().slider, last().zoom); lift(2); });
    then(300, [] { CHECK(!last().zoom, "C: then the zoom's: %d", last().zoom); _jogs.clear(); });

    // D. one lands as another lifts
    then(300, [] { land(0, _joy_pt.bg, 0, 30); });
    then(300, [] { _was = last(); CHECK(_was.tilt < -200, "D: the stick held: tilt %d", _was.tilt); _jogs.clear(); lift(0); land(1, _hsl_sl.bg, 70); });
    then(300, [] { CHECK(!last().tilt && !last().pan && last().slider > 300, "D: the slider taken as the stick was let go: pan %d tilt %d slider %d", last().pan, last().tilt, last().slider);
                   CHECK(never(0, -_was.tilt, 1000, 0), "D: for a moment the stick had the slider's finger"); lift(1); });
    then(300, [] { _jogs.clear();
                   for (int k = 0; k < 5; k++) land(k, _joy_pt.bg, 0, 30); });           // as many as there are
    then(200, [] { for (int k = 0; k < 4; k++) lift(k); });
    then(200, [] { CHECK(last().tilt == _was.tilt, "D: four of five on the stick let go: tilt %d", last().tilt); lift(4); });
    then(200, [] { CHECK(!last().tilt, "D: and the fifth: tilt %d", last().tilt); _jogs.clear(); });

    // E. a tap meanwhile, and once more
    then(300, [] { land(0, _joy_pt.bg, 30, 0); });
    then(200, [] { _was = last(); _sent.clear(); land(1, _det_pos_btn[3]); });
    then(80,  [] { lift(1); });
    then(200, [] { CHECK(sent(CMD_GOTO_SLOT, 2) == 1, "E: a position tapped with the stick held: sent %d times", sent(CMD_GOTO_SLOT, 2));
                   CHECK(last().pan == _was.pan, "E: a position tapped, and the stick went from %d to %d", _was.pan, last().pan); lift(0); });
    then(300, [] { CHECK(!last().pan, "E: the stick let go: pan %d", last().pan); });
    for (int k = 0; k < 6; k++) {                          // turn and turn about, each by the finger that is free
        then(60, [k] { land(k % 2, _joy_pt.bg, 30, 0); });
        then(60, [k] { land(1 - k % 2, _hsl_zoom.bg, 50); });
        then(120, [k] { if (last().pan < 200 || last().zoom < 200) _fails++; lift(k % 2); });
        then(60, [k] { if (last().pan || last().zoom < 200) _fails++; lift(1 - k % 2); });
        then(60, [] { if (last().zoom) _fails++; });
    }
    then(0, [] { CHECK(!_fails, "E: taken again and again, it did not hold or did not stop"); });
}
'''
n = p4_host.play("display_fingers", PLAN)
print(f"   {n} checks                                                   OK")
print("\nALL CHECKS PASSED")
