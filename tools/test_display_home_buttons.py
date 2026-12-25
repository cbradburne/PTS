"""Home Zoom, Home Slider and Ref 0/0 on the hub display: under a camera's button that is
held, and in Config.

Asked for on 2026-12-25: these three are used each time the mounts have been switched on,
and in the hub display they were in Config, with the zoom behind the slider.  Now a tile on
Home, or a CAM button on a camera's screen, held for half a second opens them there and
then; the PC app (tools/test_home_buttons.py) and the web app (test_web_home_buttons.py)
do the same.

  1  the rules, shared/homing.h: the same news in any order gives the PC app's answers, and
     the board's clock running over (every 49.7 days) changes none
  2  the way there: a mount's limits, from the hub's own code to the display's
  3  played on the display's own code (p4_host.py), with a finger on the glass:
     A  half a second opens it, less is the press it always was, and letting go is none
     B  the three go to that camera and no other; it stays open
     C  grey, flashing yellow, green, red: how the axis stands
     D  one that an E-STOP broke off, and one that never began, do not flash for ever
     E  another 0/0 asks first, if there are subjects that it would leave aimed wrongly
     F  a press beside it closes it and does nothing else; but the E-STOP and the other
        cameras' buttons are there as ever
     G  its camera gone, another screen, another location: closed
     H  no slider, a zoom over LANC, a camera that is off
     I  Config: the same three on top of the page, never left grey
     K  a camera with a number above 5, and news from one that is not shown

Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib
import random
import re
import shutil
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "tools"), str(REPO / "pc_app")]
import p4_host
from comms import homing
from comms.protocol import Axis

cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not cxx or sys.platform == "win32":
    print("no C++ compiler — skipping the display's homing buttons.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)


def compiled(source, given=""):
    """What the program prints, line by line."""
    tmp = pathlib.Path(tempfile.mkdtemp())
    try:
        (tmp / "t.cpp").write_text(source)
        r = subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-fno-sanitize-recover=undefined", f"-I{REPO}", str(tmp / "t.cpp"), "-o", str(tmp / "t")],
                           capture_output=True, text=True)
        assert r.returncode == 0, "does not compile:\n" + r.stderr[-3000:]
        r = subprocess.run([str(tmp / "t")], input=given, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, f"broke off:\n{r.stderr[-3000:]}"
        return r.stdout.splitlines()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------------------
print("1. The rules, against the PC app's:")
homing.STARTS_S, homing.ENDS_S = 6000, 1500          # the test's clock counts ms
rng = random.Random(2512)
given, want = [], []
for _ in range(800):
    clock = [1_800_000_000_000]
    h, says = homing.Homing(clock=lambda: clock[0]), []
    # The board's clock starts anywhere, and for many of these runs over in the middle.
    given.append(f"new {rng.choice([rng.randrange(2**32), 2**32 - rng.randrange(1, 9000)])}")
    for _ in range(16):
        axis = rng.choice([Axis.ZOOM, Axis.SLIDER])
        kind = rng.choice(["asked", "asked", "complete", "limits", "passes", "passes", "forget", "other"])
        took = 1                                     # news takes a moment, each
        if kind == "asked":
            h.asked(7, axis);     given.append(f"asked {axis:d} 0 0 0")
        elif kind == "complete":
            h.complete(7, axis);  given.append(f"complete {axis:d} 0 0 0")
        elif kind == "limits":
            low, high = rng.choice([(0, 0), (0, 0), (0, 9000), (310, 9000), (-8000, -300), (-8000, 0)])
            ended = rng.random() < 0.5
            h.limits(7, axis, low, high, ended=ended)
            given.append(f"limits {axis:d} {low} {high} {ended:d}")
        elif kind == "forget":
            if rng.random() < 0.3:
                h.forget(7);      given.append("forget 0 0 0 0")
            else:
                given.append("nothing 0 0 0 0")
        elif kind == "other":                        # pan and tilt have no end stops
            given.append(f"limits {rng.choice([0, 1, 4, 255])} 5 9 1")
        else:
            took, at_it = rng.choice([300, 700, 1000, 1500, 1501, 6000, 6001]), rng.random() < 0.4
            clock[0] += took - 1
            if at_it:
                h.at_it(7)
            cams = h.over()
            given.append(f"passes {took - 1} {at_it:d} {bool(cams):d} 0")
        clock[0] += 1
        says.append(f"{h.of(7, Axis.ZOOM):d}{h.of(7, Axis.SLIDER):d}")
    want.append(" ".join(says))
assert len({s for w in want for s in w.split()}) == 16, "not every pair of answers comes up"

RULES = r'''
#include <stdio.h>
#include <string>
#include "firmware/shared/homing.h"
int main() {
    char     kind[16];
    Homing   h;
    uint32_t now = 0;
    bool     first = true;
    while (scanf("%15s", kind) == 1) {
        const std::string k = kind;
        long long a, b, c, d;
        if (k == "new") {
            if (scanf("%lld", &a) != 1) return 1;
            if (!first) printf("\n");
            h = Homing(); now = (uint32_t)a; first = false;
            continue;
        }
        if (scanf("%lld %lld %lld %lld", &a, &b, &c, &d) != 4) return 1;
        if      (k == "asked")    h.asked((uint8_t)a, now);
        else if (k == "complete") h.complete((uint8_t)a);
        else if (k == "limits")   h.limits((uint8_t)a, (int32_t)b, (int32_t)c, d != 0);
        else if (k == "forget")   h = Homing();
        else if (k == "passes") {
            now += (uint32_t)a;
            if (b) h.at_it(now);
            if (h.over(now) != (c != 0)) printf("over()!");
        }
        now++;
        printf("%d%d ", h.of(AXIS_ZOOM), h.of(AXIS_SLIDER));
        if (h.of(0) != HOMED_NOT || h.of(1) != HOMED_NOT) printf("pan or tilt!");
    }
    printf("\n");
    // Weeks after a find the clock is back at the time the mount was at it: what is asked
    // for now has not begun, and has its six seconds.
    h = Homing();
    h.at_it(1000);
    h.asked(AXIS_ZOOM, 900);
    h.over(3000);
    printf("%d", h.of(AXIS_ZOOM));
    h.over(6901);
    printf("%d\n", h.of(AXIS_ZOOM));
}
'''
got = compiled(RULES, "\n".join(given))
assert len(got) == len(want) + 1, f"{len(got)} lines for {len(want)} orders of news"
for g, w, i in zip(got, want, range(len(want))):
    if g.strip() != w:
        starts = [n for n, l in enumerate(given) if l.startswith("new")] + [len(given)]
        raise AssertionError(f"order {i}: the display says {g!r}, the PC app {w!r}, for:\n  "
                             + "\n  ".join(given[starts[i]:starts[i + 1]]))
assert got[-1] == "10", f"asked for weeks after a find: {got[-1]!r}, not running and then over"
print(f"   {len(want)} orders of news, 16 pieces each, some over the clock's end     OK")

# ---------------------------------------------------------------------------------------
print("2. From the mount's report to the display:")
HUB  = (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text(encoding="utf-8")
DISP = (REPO / "firmware/esp32_display_p4/esp32_display_p4.ino").read_text(encoding="utf-8")


def cut(code, start, end):
    assert code.count(start) == 1, f"{start!r} is there {code.count(start)} times"
    a = code.index(start)
    return code[a:code.index(end, a) + len(end)] + "\n"


hands_on = cut(HUB, "                    if (pkt.cmd == CMD_LIMITS_FOUND\n",
               "disp_home_complete(msg.src_idx + 1, pkt.payload[0]);\n" + " " * 24 + "ws_force = true;\n" + " " * 20 + "}\n")
reads = "".join(cut(DISP, f"        case {name}:\n", "            break;\n")
                for name in ("DISP_MSG_LIMITS_FOUND", "DISP_MSG_LIMITS", "DISP_MSG_HOME_COMPLETE"))
WAY = r'''
#include <stdio.h>
#include <string.h>
#include "firmware/shared/protocol.h"
#include "firmware/shared/disp_uart.h"
static int Serial1, _locked;
static void disp_lock()   { _locked++; }
static void disp_unlock() { _locked--; }
static void hub_ui_update_limits(uint8_t m, uint8_t axis, int32_t low, int32_t high, bool ended) {
    printf("CAM %u axis %u: %d to %d%s; ", m, axis, low, high, ended ? ", the end of it" : "");
}
static void hub_ui_notify_home_complete(uint8_t m, uint8_t axis) { printf("CAM %u axis %u home; ", m, axis); }
static void dispatch_msg(uint8_t type, uint8_t len, const uint8_t *d) {
    switch (type) {
''' + reads + r'''
        default: printf("message 0x%02X; ", type);
    }
}
static void disp_uart_send(int &, uint8_t type, const uint8_t *p, uint8_t n) {
    if (!_locked) printf("not locked! ");
    if (n > DISP_UART_MAX_PAYLOAD) printf("too long! ");
    dispatch_msg(type, n, p);
    if (n > 1) { printf("short: "); dispatch_msg(type, (uint8_t)(n - 1), p); }    // one byte lost
}
''' + "".join(cut(HUB, f"static void {f}(", "\n}\n") for f in ("disp_limits_found", "disp_limits", "disp_home_complete")) + r'''
static void heard(uint8_t src, uint8_t cmd, const uint8_t *p, uint8_t n) {
    struct { uint8_t src_idx; } msg = { src };
    struct { uint8_t cmd; const uint8_t *payload; uint8_t payload_len; } pkt = { cmd, p, n };
    bool ws_force = false;
''' + hands_on + r'''
    printf("%s%s\n", _locked ? "locked for good! " : "", ws_force ? "to the phones at once" : "");
}
static void be(uint8_t *p, int32_t v) { for (int i = 0; i < 4; i++) p[i] = (uint8_t)((uint32_t)v >> (24 - 8 * i)); }
int main() {
    uint8_t s[STATE_REPORT_LIMITS_LEN + 1] = { 1, 2, 3, 4, 5, 6 };
    be(s + 6, 310); be(s + 10, 70000); be(s + 14, -9000000); be(s + 18, -300);
    heard(6, CMD_STATE_REPORT, s, STATE_REPORT_LIMITS_LEN);
    heard(6, CMD_STATE_REPORT, s, STATE_REPORT_LITE_LEN);          // an older mount's: no limits in it
    heard(6, CMD_STATUS,       s, STATE_REPORT_LIMITS_LEN);
    heard(NUM_MOUNTS, CMD_STATE_REPORT, s, STATE_REPORT_LIMITS_LEN);
    uint8_t f[9] = { AXIS_ZOOM };
    be(f + 1, -8000); be(f + 5, -310);
    heard(0, CMD_LIMITS_FOUND, f, 9);
    heard(NUM_MOUNTS - 1, CMD_HOME_COMPLETE, f, 1);
}
'''
got = [l.strip() for l in compiled(WAY)]
assert got == ["CAM 7 axis 2: 310 to 70000; CAM 7 axis 3: -9000000 to -300; short:", "", "", "",
               "CAM 1 axis 3: -8000 to -310, the end of it; short: to the phones at once",
               "CAM 20 axis 3 home; short: to the phones at once"], "\n".join(got)
print("   the limits in a mount's report, a find's end, HOME_COMPLETE          OK")

# ---------------------------------------------------------------------------------------
print("3. Played, with a finger on the glass:")
PLAN = r'''
#include <string>
static void goto_(NavAction a, int row = 0) { _pending_cam = (uint8_t)row; _pending_action = a; }
static void forget() { _sent.clear(); _jogs.clear(); }
static void status(int m, uint8_t state = 0, uint8_t flags = 0) {
    hub_ui_update_cam((uint8_t)m, state, flags, -50, DISP_CAM_BLE_LINKED, 0, 0);
}
static bool is_open() { return !hidden(_home_pop); }
static bool border(lv_obj_t *o, uint32_t c) { return lv_color_eq(lv_obj_get_style_border_color(o, LV_PART_MAIN), lv_color_hex(c)); }
static bool ground(lv_obj_t *o, uint32_t c) { return lv_color_eq(lv_obj_get_style_bg_color(o, LV_PART_MAIN), lv_color_hex(c)); }
static bool ink(lv_obj_t *o, uint32_t c) { return lv_color_eq(lv_obj_get_style_text_color(o, LV_PART_MAIN), lv_color_hex(c)); }
static lv_area_t at(lv_obj_t *o) { lv_area_t a; lv_obj_update_layout(o); lv_obj_get_coords(o, &a); return a; }
static const char *name_of(uint8_t cmd) {
    switch (cmd) {
        case CMD_GET_STATE:    return "state?";
        case CMD_GET_SUBJECTS: return "subjects?";
        case CMD_GET_CONFIG:   return "config?";
        case CMD_FIND_HOME:    return "home";
        case CMD_SET_REF:      return "ref";
        case CMD_E_STOP:       return "E-STOP";
    }
    static char b[8];
    snprintf(b, sizeof b, "0x%02X", cmd);
    return b;
}
// Everything that has been sent: "3 home 03" is a homing for CAM 3, with 3 in it: its zoom.
static const char *went() {
    static std::string s;
    char b[16];
    s = "";
    for (auto &c : _sent) {
        snprintf(b, sizeof b, "%s%u ", s.empty() ? "" : ", ", c.mount); s += b; s += name_of(c.cmd);
        for (uint8_t v : c.p) { snprintf(b, sizeof b, " %02X", v); s += b; }
    }
    if (!_jogs.empty()) s += " and jogs";
    return s.c_str();
}
static bool only(const char *w) { return strcmp(went(), w) == 0; }
using Obj = std::function<lv_obj_t *()>;
static void touch(uint32_t ms, Obj o) {
    then(100, [o] { finger_on(o()); });
    then(ms, [] { _finger = false; });
    then(100, [] {});
}
static void hold(Obj o) { touch(620, o); }
static void tap(Obj o)  { touch(60, o); }
static lv_obj_t *line_of(lv_obj_t *card) {
    for (uint32_t i = 0; i < lv_obj_get_child_count(card); i++)
        if (lv_obj_get_height(lv_obj_get_child(card, (int32_t)i)) <= 3) return lv_obj_get_child(card, (int32_t)i);
    printf("FAIL no line on the card\n");
    return card;
}
// What on a camera's button would take a press away from it.
static int in_the_way(lv_obj_t *o) {
    int n = 0;
    for (uint32_t k = 0; k < lv_obj_get_child_count(o); k++) {
        lv_obj_t *c = lv_obj_get_child(o, (int32_t)k);
        n += lv_obj_has_flag(c, LV_OBJ_FLAG_CLICKABLE) + in_the_way(c);
    }
    return n;
}
static const uint8_t SL = FLAG_HAS_SLIDER;
static int _n;

static void plan() {
    // A. half a second
    then(200, [] { for (int i = 0; i < 5; i++) CHECK(!in_the_way(_tile_top[i]) && !in_the_way(_tile_obj[i]), "A: something on CAM %d's tile takes the press", i + 1);
                   status(3, 0, SL); _answers = false; forget(); finger_on(_tile_top[2]); });
    then(470, [] { CHECK(!is_open() && only(""), "A: open in less than half a second, or sent '%s'", went()); });
    then(130, [] { CHECK(is_open() && reads(_home_name, "CAM 3"), "A: held for 0.6 s: open %d, for '%s'", is_open(), text(_home_name));
                   CHECK(only("3 state?, 3 subjects?, 3 config?"), "A: it asked '%s', not its state, its subjects, its settings", went());
                   lv_area_t p = at(_home_pop), t = at(_tile_top[2]);
                   CHECK(p.y1 > t.y2 && p.y1 < t.y2 + 20 && abs((p.x1 + p.x2) - (t.x1 + t.x2)) <= 2, "A: it is not under CAM 3's tile");
                   lv_area_t a = at(_pop_home.btn[0]), b = at(_pop_home.btn[1]), c = at(_pop_home.btn[2]);
                   CHECK(reads(_pop_home.text[0], "Home Zoom") && reads(_pop_home.text[1], "Home Slider") && reads(_pop_home.text[2], "Ref 0/0"), "A: other buttons");
                   CHECK(a.y2 < b.y1 && b.y2 < c.y1 && c.y1 - b.y2 > b.y1 - a.y2 && a.y2 - a.y1 >= 60 && p.y2 > c.y2, "A: the three are not one under the other, the last apart"); });
    then(1000, [] { _finger = false; });
    then(200, [] { CHECK(is_open() && _pad_cam == 1, "A: letting go closed it, or gave the controller CAM %d", _pad_cam + 1);
                   CHECK(_sent.size() == 3, "A: held on, it sent '%s'", went());
                   home_close(); });
    tap([] { return _tile_top[2]; });
    then(0, [] { CHECK(!is_open() && _pad_cam == 2, "A: a short press: open %d, the controller has CAM %d", is_open(), _pad_cam + 1); forget(); });
    hold([] { return _tile_obj[0]; });
    then(0, [] { CHECK(is_open() && reads(_home_name, "CAM 1") && lv_screen_active() == _scr_status, "A: the lower card held: open %d, or its screen came", is_open());
                 CHECK(at(_home_pop).x1 >= 0, "A: CAM 1's hangs over the edge");
                 for (int k = 0; k < 3; k++) CHECK(ground(_pop_home.btn[k], CAM_BTN_BG[0]) && ink(_pop_home.text[k], CAM_BTN_TEXT[0]), "A: '%s' has not CAM 1's colours", text(_pop_home.text[k]));
                 home_close(); });
    then(300, [] { finger_on(_tile_top[0]); });
    then(300, [] { _finger_y += 300; });
    then(500, [] { CHECK(!is_open(), "A: the finger slid off, and it opened"); _finger = false; });
    then(100, [] { forget(); });
    hold([] { return _tile_top[4]; });
    hold([] { return _tile_obj[4]; });
    then(0, [] { CHECK(!is_open() && only(""), "A: CAM 5 is off, and it opened, or sent '%s'", went());
                 status(5); hub_ui_update_config(3, std::vector<uint8_t>(76).data(), 76); });
    hold([] { return _tile_top[4]; });
    then(0, [] { lv_area_t p = at(_home_pop);
                 CHECK(is_open() && p.x2 < BOARD_LCD_W && p.y2 < BOARD_LCD_H, "A: CAM 5's hangs over the edge");
                 home_close(); forget(); });
    hold([] { return _tile_top[2]; });
    then(0, [] { CHECK(only("3 state?, 3 subjects?"), "A: opened again, it asked '%s'", went()); home_close(); });
    tap([] { return _tile_dot[0]; });
    then(0, [] { CHECK(_pad_cam == 0, "A: a press on the tile's dot does nothing"); });
    hold([] { return line_of(_tile_obj[3]); });
    then(0, [] { CHECK(is_open() && reads(_home_name, "CAM 4"), "A: held on the line in the card: nothing"); home_close(); });
    tap([] { return line_of(_tile_obj[2]); });
    then(100, [] { CHECK(lv_screen_active() == _scr_detail && _detail_cam == 2, "A: a press on the line in the card does nothing");
                   for (lv_obj_t *b : _det_cam_btns) CHECK(!in_the_way(b), "A: something on a CAM button takes the press");
                   forget(); });
    hold([] { return _det_cam_btns[3]; });
    then(0, [] { CHECK(is_open() && reads(_home_name, "CAM 4") && _detail_cam == 2, "A: CAM 4's button held: open %d, the screen CAM %d's", is_open(), _detail_cam + 1);
                 lv_area_t p = at(_home_pop), b = at(_det_cam_btns[3]);
                 CHECK(p.y1 > b.y2 && p.y1 < b.y2 + 30 && abs((p.x1 + p.x2) - (b.x1 + b.x2)) <= 2, "A: it is not under CAM 4's button");
                 home_close(); forget(); });

    // B. they go to that camera
    hold([] { return _det_cam_btns[2]; });
    then(0, [] { forget(); });
    tap([] { return _pop_home.btn[0]; });
    then(0, [] { CHECK(only("3 home 03"), "B: Home Zoom sent '%s'", went()); forget(); });
    tap([] { return _pop_home.btn[1]; });
    then(0, [] { CHECK(only("3 home 02"), "B: Home Slider sent '%s'", went()); forget(); });
    tap([] { return _pop_home.btn[2]; });
    then(0, [] { CHECK(only("3 ref FF"), "B: Ref 0/0 sent '%s'", went());
                 CHECK(ground(_pop_home.btn[2], C_GREEN), "B: Ref 0/0 does not say that it went"); forget(); });
    tap([] { return _home_name; });                                 // on it, beside them
    then(500, [] { CHECK(is_open() && only(""), "B: after them it is open %d, and sent '%s'", is_open(), went());
                   CHECK(ground(_pop_home.btn[2], CAM_BTN_BG[2]), "B: Ref 0/0 stays green"); });

    // C. how it stands
    then(0, [] { CHECK(reads(_pop_home.say[0], "homing...") && reads(_pop_home.say[1], "homing..."), "C: asked for, and they say '%s', '%s'", text(_pop_home.say[0]), text(_pop_home.say[1]));
                 CHECK(hidden(_pop_home.say[2]) && border(_pop_home.btn[2], C_BTN_BORDER_EMPTY), "C: without a reference Ref 0/0 says '%s'", text(_pop_home.say[2]));
                 status(3, STATE_FINDING_LIMITS, SL | FLAG_REF_SET); });
    then(100, [] { CHECK(reads(_pop_home.say[2], "set") && border(_pop_home.btn[2], C_BTN_BORDER_AT), "C: with one it says '%s'", text(_pop_home.say[2])); });
    tap([] { return _pop_home.btn[0]; });
    then(0, [] { _n = 0; CHECK(border(_pop_home.btn[0], C_BTN_BORDER_TGT), "C: pressed, and it does not light up"); });
    for (int k = 0; k < 40; k++) then(50, [] { _n += border(_pop_home.btn[0], C_BTN_BORDER_TGT) + 100 * border(_pop_home.btn[0], C_BORDER); });
    then(0, [] { CHECK(_n % 100 >= 19 && _n % 100 <= 21 && _n / 100 == 40 - _n % 100, "C: of 40 looks in 2 s it is lit in %d and dark in %d", _n % 100, _n / 100); });
    then(3000, [] { CHECK(reads(_pop_home.say[0], "homing..."), "C: it goes on, and says '%s'", text(_pop_home.say[0]));
                    forget(); hub_ui_notify_home_complete(3, AXIS_ZOOM); });
    then(50, [] { CHECK(reads(_pop_home.say[0], "homed") && border(_pop_home.btn[0], C_BTN_BORDER_AT), "C: home, and it says '%s'", text(_pop_home.say[0]));
                  CHECK(only("3 state?"), "C: home, and it asked '%s', not where", went());
                  CHECK(reads(_pop_home.say[1], "homing..."), "C: the zoom is home, and the slider says '%s'", text(_pop_home.say[1]));
                  hub_ui_update_limits(3, AXIS_ZOOM, 310, 9000, false);
                  hub_ui_update_limits(3, AXIS_SLIDER, 0, 0, true); hub_ui_notify_home_complete(3, AXIS_SLIDER);
                  status(3, 0, SL | FLAG_REF_SET); });
    then(50, [] { CHECK(reads(_pop_home.say[1], "no end stop") && border(_pop_home.btn[1], C_BTN_BORDER_BAD), "C: no end stop found, and it says '%s'", text(_pop_home.say[1]));
                  hub_ui_update_limits(3, AXIS_ZOOM, 0, 9000, false); });
    then(50, [] { CHECK(hidden(_pop_home.say[0]) && border(_pop_home.btn[0], C_BTN_BORDER_EMPTY), "C: switched off and on: '%s'", text(_pop_home.say[0]));
                  mutex_busy() = true; hub_ui_notify_home_complete(3, AXIS_SLIDER);
                  hub_ui_update_limits(3, AXIS_SLIDER, 250, 9000, true); mutex_busy() = false; });
    then(50, [] { CHECK(reads(_pop_home.say[1], "homed"), "C: home while the screen was busy, and it says '%s'", text(_pop_home.say[1])); forget(); });

    // D. without a word
    tap([] { return _pop_home.btn[0]; });
    then(0, [] { status(3, STATE_FINDING_LIMITS, SL | FLAG_REF_SET); });
    then(8000, [] { CHECK(reads(_pop_home.say[0], "homing..."), "D: eight seconds of it, and it says '%s'", text(_pop_home.say[0]));
                    forget(); });
    tap([] { return _det_estop; });
    then(0, [] { CHECK(sent(CMD_E_STOP) == 1 && _sent[0].mount == 0 && !is_open(), "D: the E-STOP beside it: '%s', open %d", went(), is_open());
                 status(3, 0, SL | FLAG_REF_SET); forget(); });
    hold([] { return _det_cam_btns[2]; });
    then(0, [] { CHECK(reads(_pop_home.say[0], "homing..."), "D: a moment after the E-STOP: '%s'", text(_pop_home.say[0])); forget(); });
    then(1700, [] { CHECK(hidden(_pop_home.say[0]), "D: broken off, and it still says '%s'", text(_pop_home.say[0]));
                    CHECK(only("3 state?"), "D: broken off, and it asked '%s'", went()); forget(); });
    tap([] { return _pop_home.btn[1]; });
    then(5700, [] { CHECK(reads(_pop_home.say[1], "homing...") && only("3 home 02"), "D: not begun yet: '%s' '%s'", text(_pop_home.say[1]), went()); });
    then(900, [] { CHECK(reads(_pop_home.say[1], "homed") && only("3 home 02, 3 state?"), "D: it never began: '%s' '%s'", text(_pop_home.say[1]), went()); });

    // E. another 0/0
    then(0, [] { hub_ui_update_subject_mask(3, 0x05); forget(); });
    tap([] { return _pop_home.btn[2]; });
    then(0, [] { CHECK(only("") && reads(_pop_home.text[2], "Tap again") && ground(_pop_home.btn[2], C_ORANGE), "E: two subjects, and it sent '%s', reads '%s'", went(), text(_pop_home.text[2]));
                 CHECK(!hidden(_pop_home.note) && strstr(text(_pop_home.note), "2 subjects") && hidden(_pop_home.btn[0]) && hidden(_pop_home.btn[1]), "E: it does not say why: '%s'", text(_pop_home.note));
                 lv_area_t n = at(_pop_home.note), b = at(_pop_home.btn[2]);
                 CHECK(n.y2 < b.y1 && n.x2 < at(_home_pop).x2, "E: what it says does not fit"); });
    tap([] { return _pop_home.btn[2]; });
    then(0, [] { CHECK(only("3 ref FF") && hidden(_pop_home.note) && !hidden(_pop_home.btn[0]) && !hidden(_pop_home.btn[1]) && is_open(), "E: tapped again: '%s'", went());
                 CHECK(ground(_pop_home.btn[2], C_GREEN) && reads(_pop_home.text[2], "Ref 0/0"), "E: it went, and the button reads '%s'", text(_pop_home.text[2]));
                 hub_ui_update_subject_mask(3, 0x80); forget(); });
    tap([] { return _pop_home.btn[2]; });
    then(7500, [] { CHECK(reads(_pop_home.text[2], "Tap again") && strstr(text(_pop_home.note), "a subject taught"), "E: one subject: '%s'", text(_pop_home.note)); });
    then(500, [] { CHECK(reads(_pop_home.text[2], "Ref 0/0") && hidden(_pop_home.note) && !hidden(_pop_home.btn[0]), "E: after 8 s it still waits for the second tap"); });
    tap([] { return _pop_home.btn[2]; });
    then(0, [] { CHECK(only("") && reads(_pop_home.text[2], "Tap again"), "E: 8 s later one tap was enough: '%s'", went()); });
    tap([] { return _det_pos_btn[9]; });                            // beside it
    hold([] { return _det_cam_btns[2]; });
    then(0, [] { CHECK(reads(_pop_home.text[2], "Ref 0/0") && hidden(_pop_home.note) && !hidden(_pop_home.btn[0]), "E: closed and opened, and it still asks"); forget(); });
    tap([] { return _pop_home.btn[2]; });
    then(0, [] { CHECK(only(""), "E: closed and opened, and one tap was enough: '%s'", went()); status(3, 0, SL); home_close(); });
    hold([] { return _det_cam_btns[2]; });
    then(0, [] { forget(); });
    tap([] { return _pop_home.btn[2]; });                            // no reference: it has restarted since
    then(0, [] { CHECK(only("3 ref FF"), "E: no reference yet, and it asked first: '%s'", went());
                 status(3, 0, SL | FLAG_REF_SET); hub_ui_update_subject_mask(3, 0); forget(); });
    tap([] { return _pop_home.btn[2]; });
    then(0, [] { CHECK(only("3 ref FF"), "E: no subjects, and it asked first: '%s'", went()); forget(); });

    // F. beside it, on the camera's screen
    then(0, [] { CHECK(is_open(), "F: it is closed already"); finger_on(_joy_pt.bg); _finger_x += 60; });
    then(400, [] { CHECK(!is_open() && _jogs.empty(), "F: a finger on the stick beside it: open %d, %d jogs", is_open(), (int)_jogs.size()); _finger = false; });
    then(200, [] { CHECK(_jogs.empty() && only(""), "F: ... and letting go sent '%s'", went());
                   finger_on(_joy_pt.bg); _finger_x += 60; });
    then(300, [] { CHECK(!_jogs.empty() && _jogs.back().pan > 0, "F: it is closed, and the stick does nothing"); _finger = false; });
    then(700, [] { forget(); });
    hold([] { return _det_cam_btns[2]; });
    then(0, [] { forget(); });
    tap([] { return _det_pos_btn[0]; });
    then(0, [] { CHECK(!is_open() && only(""), "F: a position beside it: open %d, '%s'", is_open(), went()); });
    hold([] { return _det_cam_btns[2]; });
    then(0, [] { forget(); finger_on(_det_run_btn); });
    then(5500, [] { CHECK(!is_open() && only("") && _run_press == RunPress::NONE, "F: RUN beside it: open %d, '%s'", is_open(), went()); _finger = false; });
    then(100, [] {});
    hold([] { return _det_cam_btns[2]; });
    tap([] { return _det_cam_btns[2]; });
    then(0, [] { CHECK(!is_open() && _detail_cam == 2, "F: CAM 3's own button: open %d", is_open()); });
    hold([] { return _det_cam_btns[2]; });
    tap([] { return _det_cam_btns[3]; });
    then(0, [] { CHECK(!is_open() && _detail_cam == 3, "F: CAM 4's button: open %d, and the screen is CAM %d's", is_open(), _detail_cam + 1); });
    hold([] { return _det_cam_btns[3]; });
    hold([] { return _det_cam_btns[0]; });
    then(0, [] { CHECK(is_open() && reads(_home_name, "CAM 1") && _detail_cam == 3, "F: CAM 1's held instead: open %d for '%s'", is_open(), text(_home_name));
                 goto_(NavAction::DETAIL_BACK); });
    // ... and on Home
    then(200, [] { CHECK(!is_open(), "G: back on Home, and it is still open"); _pad_cam = 1; });
    hold([] { return _tile_top[2]; });
    tap([] { return _tile_top[2]; });
    then(0, [] { CHECK(!is_open() && _pad_cam == 1, "F: its own tile: open %d, the controller has CAM %d", is_open(), _pad_cam + 1); });
    hold([] { return _tile_top[2]; });
    then(0, [] { finger_on(_tile_obj[2]); _finger_y = 570; });      // where it is not over it
    then(80, [] { _finger = false; });
    then(200, [] { CHECK(!is_open() && lv_screen_active() == _scr_status, "F: its own lower card: open %d, or its screen came", is_open()); });
    hold([] { return _tile_top[2]; });
    tap([] { return _tile_top[3]; });
    then(0, [] { CHECK(!is_open() && _pad_cam == 3, "F: CAM 4's tile: open %d, the controller has CAM %d", is_open(), _pad_cam + 1); });
    hold([] { return _tile_top[2]; });
    tap([] { return _tile_obj[3]; });
    then(100, [] { CHECK(!is_open() && lv_screen_active() == _scr_status, "F: CAM 4's lower card: open %d, or its screen came", is_open()); });
    hold([] { return _tile_top[2]; });
    hold([] { return _tile_obj[3]; });
    then(100, [] { CHECK(is_open() && reads(_home_name, "CAM 4") && lv_screen_active() == _scr_status, "F: CAM 4's lower card held: open %d for '%s'", is_open(), text(_home_name)); });
    then(0, [] { finger_on(_tile_top[0]); _finger_x = 560; _finger_y = 31; });       // Positions, in the top bar
    then(80, [] { _finger = false; });
    then(200, [] { CHECK(!is_open() && lv_screen_active() == _scr_status, "F: Positions beside it: open %d, or it came", is_open()); });
    tap([] { return _tile_obj[3]; });
    then(100, [] { CHECK(lv_screen_active() == _scr_detail && _detail_cam == 3, "F: the press after that one does nothing"); goto_(NavAction::DETAIL_BACK); });
    hold([] { return _tile_top[2]; });
    then(0, [] { forget(); });
    then(0, [] { finger_on(_home_estop); });
    then(80, [] { CHECK(!is_open() && only("0 E-STOP"), "F: a finger on the E-STOP beside it: open %d, '%s'", is_open(), went()); });
    then(3000, [] { _finger = false; });
    then(100, [] { CHECK(only("0 E-STOP"), "F: held for three seconds and let go, the E-STOP sent '%s'", went()); });

    // G. it goes
    hold([] { return _tile_top[2]; });
    then(0, [] { hub_ui_set_disconnected(4); });
    then(50, [] { CHECK(is_open(), "G: CAM 4 has gone, and CAM 3's is closed"); hub_ui_update_subject_mask(3, 1); });
    tap([] { return _pop_home.btn[2]; });
    then(0, [] { CHECK(reads(_pop_home.text[2], "Tap again"), "G: it does not ask"); hub_ui_set_disconnected(3); });
    then(50, [] { CHECK(!is_open(), "G: CAM 3 has gone, and it is open"); status(3, 0, SL); status(4, 0, SL); });
    hold([] { return _tile_top[2]; });
    then(0, [] { CHECK(is_open() && hidden(_pop_home.say[0]) && hidden(_pop_home.say[1]), "G: CAM 3 is back, and is said to be '%s', '%s'", text(_pop_home.say[0]), text(_pop_home.say[1]));
                 two_locations(); });
    then(50, [] { CHECK(is_open(), "G: a location was added, the cameras here are the same, and it closed");
                  location(0, 3, { 1, 2, 3, 5, 4 }, "Concert Hall"); });
    then(50, [] { CHECK(is_open() && reads(_home_name, "CAM 3"), "G: CAM 4 and 5 changed places, and CAM 3's closed"); forget(); });
    tap([] { return _pop_home.btn[0]; });
    then(0, [] { CHECK(is_open() && only("3 home 03"), "G: ... or sent '%s'", went());
                 { HomingLock lock; _homing[2] = Homing(); }
                  location(0, 3, { 1, 2, 4, 3, 5 }, "Concert Hall"); });
    then(50, [] { CHECK(!is_open(), "G: other cameras in the rows, and it is open"); two_locations(); });

    then(50, [] { status(7); hub_ui_update_limits(7, AXIS_ZOOM, 300, 9000, false); status(3, 0, SL); hub_ui_update_limits(3, AXIS_ZOOM, 300, 9000, false); });
    hold([] { return _tile_top[2]; });
    then(0, [] { CHECK(reads(_pop_home.say[0], "homed") && _homing[6].of(AXIS_ZOOM) == HOMED_YES, "G: CAM 3 and 7 are homed, and CAM 3 says '%s'", text(_pop_home.say[0])); _heard_all_the_time = false; });
    then(CAM_STALE_MS + 1500, [] { CHECK(!is_open(), "G: the hub has said nothing for long, and it is open");
                                   CHECK(_homing[6].of(AXIS_ZOOM) == HOMED_NOT, "G: nor of CAM 7, and it counts as homed");
                                   _heard_all_the_time = true; status(3, 0, SL); });
    hold([] { return _tile_top[2]; });
    then(0, [] { CHECK(is_open() && hidden(_pop_home.say[0]), "G: CAM 3 is heard again, and says '%s'", text(_pop_home.say[0])); home_close(); });

    // H. what cannot be homed
    then(50, [] { for (int m = 1; m <= 4; m++) status(m, 0, m == 3 ? SL : 0); });
    hold([] { return _tile_top[0]; });
    then(0, [] { CHECK(is_open() && reads(_pop_home.say[1], "no slider") && lv_obj_has_state(_pop_home.btn[1], LV_STATE_DISABLED), "H: CAM 1 has no slider, and it says '%s'", text(_pop_home.say[1]));
                 CHECK(!lv_obj_has_state(_pop_home.btn[0], LV_STATE_DISABLED), "H: nor a zoom?"); forget(); });
    tap([] { return _pop_home.btn[1]; });
    then(0, [] { CHECK(is_open() && only(""), "H: the grey one pressed: open %d, '%s'", is_open(), went());
                 std::vector<uint8_t> c(76); c[0] = 0x10; hub_ui_update_config(1, c.data(), 76); });
    then(50, [] { CHECK(reads(_pop_home.say[0], "over LANC") && lv_obj_has_state(_pop_home.btn[0], LV_STATE_DISABLED), "H: its zoom goes over LANC, and it says '%s'", text(_pop_home.say[0]));
                  std::vector<uint8_t> c(76); hub_ui_update_config(1, c.data(), 76); });
    then(50, [] { CHECK(hidden(_pop_home.say[0]) && !lv_obj_has_state(_pop_home.btn[0], LV_STATE_DISABLED), "H: not any more, and it says '%s'", text(_pop_home.say[0]));
                  hub_ui_set_disconnected(1); status(1); forget(); });
    hold([] { return _tile_top[0]; });
    then(0, [] { CHECK(only("1 state?, 1 subjects?, 1 config?"), "H: it was away, and is not asked about its settings again: '%s'", went());
                 status(1, 0, FLAG_REF_SET); hub_ui_update_subject_mask(1, 1); });
    tap([] { return _pop_home.btn[2]; });
    then(0, [] { CHECK(reads(_pop_home.text[2], "Tap again"), "I: CAM 1 has a subject, and it reads '%s'", text(_pop_home.text[2])); home_close(); goto_(NavAction::GOTO_CONFIG); });
    then(200, [] { CHECK(_cfg_cam == 0 && reads(_cfg_home.text[2], "Ref 0/0") && hidden(_cfg_home.note), "I: the popup asked, was closed, and now Config asks: '%s'", text(_cfg_home.text[2])); forget(); });
    tap([] { return _cfg_home.btn[2]; });
    then(0, [] { CHECK(sent(CMD_SET_REF) == 0, "I: the popup asked, and one tap in Config was enough: '%s'", went());

    // I. Config
                 hub_ui_update_subject_mask(3, 7); status(3, 0, SL | FLAG_REF_SET); goto_(NavAction::GOTO_CONFIG); });
    then(200, [] { press(_cfg_cam_btns[2]); });
    then(100, [] { CHECK(sent(CMD_GET_STATE, 3) == 1 && sent(CMD_GET_SUBJECTS, 3) == 1, "I: CAM 3 chosen, and it was asked '%s'", went());
                   lv_area_t r = at(_cfg_right), a = at(_cfg_home.btn[0]), b = at(_cfg_home.btn[1]), c = at(_cfg_home.btn[2]);
                   CHECK(a.y1 - r.y1 < 70 && a.y1 == b.y1 && b.y1 == c.y1 && a.x2 < b.x1 && b.x2 < c.x1 && c.x2 < r.x2, "I: the three are not on top, side by side");
                   CHECK(abs((a.x2 - a.x1) - (c.x2 - c.x1)) <= 1 && a.y2 - a.y1 >= 60, "I: they are not of one size");
                   CHECK(reads(_cfg_home.say[2], "set") && hidden(_cfg_home.say[0]), "I: CAM 3 says '%s', '%s'", text(_cfg_home.say[0]), text(_cfg_home.say[2]));
                   forget(); });
    tap([] { return _cfg_home.btn[0]; });
    tap([] { return _cfg_home.btn[1]; });
    then(0, [] { CHECK(only("3 home 03, 3 home 02") && reads(_cfg_home.say[0], "homing...") && reads(_cfg_home.say[1], "homing..."), "I: '%s', '%s'", went(), text(_cfg_home.say[0]));
                 status(3, STATE_FINDING_LIMITS, SL | FLAG_REF_SET); });
    then(2000, [] { CHECK(!lv_obj_has_state(_cfg_home.btn[0], LV_STATE_DISABLED) && !lv_obj_has_state(_cfg_home.btn[1], LV_STATE_DISABLED), "I: it is at it, and they are grey");
                    hub_ui_update_limits(3, AXIS_ZOOM, 0, 0, true); hub_ui_notify_home_complete(3, AXIS_ZOOM); });
    then(100, [] { CHECK(reads(_cfg_home.say[0], "no end stop"), "I: no end stop, and it says '%s'", text(_cfg_home.say[0]));
                   ev_estop(nullptr); status(3, 0, SL | FLAG_REF_SET); });
    then(2700, [] { CHECK(hidden(_cfg_home.say[1]) && !lv_obj_has_state(_cfg_home.btn[1], LV_STATE_DISABLED), "I: after an E-STOP the slider says '%s'", text(_cfg_home.say[1])); forget(); });
    tap([] { return _cfg_home.btn[2]; });
    then(0, [] { CHECK(only("") && reads(_cfg_home.text[2], "Tap again") && !hidden(_cfg_home.note) && !hidden(_cfg_home.btn[0]), "I: three subjects, and it sent '%s'", went());
                 CHECK(at(_cfg_home.note).y1 > at(_cfg_home.btn[0]).y2 && at(_cfg_home.note).x2 < at(_cfg_right).x2, "I: what it says is not under them"); });
    tap([] { return _cfg_cam_btns[3]; });
    then(100, [] { CHECK(hidden(_cfg_home.note) && reads(_cfg_home.text[2], "Ref 0/0"), "I: another camera, and it still asks"); });
    tap([] { return _cfg_cam_btns[2]; });
    then(0, [] { forget(); });
    tap([] { return _cfg_home.btn[2]; });
    then(0, [] { CHECK(only(""), "I: there and back, and one tap was enough: '%s'", went()); hub_ui_set_disconnected(3); });
    then(50, [] { CHECK(hidden(_cfg_home.note) && lv_obj_has_state(_cfg_home.btn[2], LV_STATE_DISABLED) && lv_obj_has_state(_cfg_home.btn[0], LV_STATE_DISABLED), "I: CAM 3 has gone, and they are there");
                  CHECK(only(""), "I: CAM 3 has gone, and was sent '%s'", went());
                  status(3, 0, SL | FLAG_REF_SET); });
    then(100, [] { CHECK(!lv_obj_has_state(_cfg_home.btn[0], LV_STATE_DISABLED) && sent(CMD_GET_STATE, 3) == 1, "I: it is back, and they are not, or it asked '%s'", went()); });
    tap([] { return _cfg_home.btn[2]; });
    tap([] { return _cfg_home.btn[2]; });
    then(0, [] { CHECK(sent(CMD_SET_REF, 3) == 1, "I: tapped twice, and it sent '%s'", went());
                 forget(); hub_ui_set_disconnected(3); press(_cfg_home.btn[0]);         // in the moment before it is grey
                 CHECK(only(""), "I: CAM 3 has just gone, and it sent '%s'", went());

    // K. a number above 5; and one that is not shown yet
                 status(7); hub_ui_update_limits(7, AXIS_ZOOM, 300, 9000, false); hub_ui_update_limits(12, AXIS_ZOOM, 300, 9000, false);
                 status(12); press(_cfg_btn_mounts); });
    then(200, [] { hub_ui_set_disconnected(12);
                   std::vector<uint8_t> c(76); c[0] = 0x10; hub_ui_update_config(6, c.data(), 76);
                   press(_mp_place[1]); });
    then(200, [] { goto_(NavAction::GOTO_STATUS_FROM_CONFIG); });
    then(200, [] { status(6); status(7); status(12); });
    hold([] { return _tile_top[0]; });
    then(0, [] { CHECK(reads(_home_name, "CAM 6") && reads(_pop_home.say[0], "over LANC"), "K: CAM 6 has said that its zoom goes over LANC, and it says '%s'", text(_pop_home.say[0])); home_close(); forget(); });
    hold([] { return _tile_top[1]; });
    then(0, [] { CHECK(is_open() && reads(_home_name, "CAM 7") && reads(_pop_home.say[0], "homed"), "K: CAM 7 was homed before it was shown here: '%s' '%s'", text(_home_name), text(_pop_home.say[0]));
                 hub_ui_notify_home_complete(2, AXIS_ZOOM); hub_ui_update_limits(1, AXIS_ZOOM, 0, 0, true); });
    tap([] { return _pop_home.btn[0]; });
    then(0, [] { CHECK(only("7 state?, 7 subjects?, 7 config?, 7 home 03"), "K: for CAM 7 it sent '%s'", went());
                 CHECK(reads(_pop_home.say[0], "homing..."), "K: news of CAM 1 and 2, and CAM 7 says '%s'", text(_pop_home.say[0])); });
    hold([] { return _tile_top[2]; });
    then(0, [] { CHECK(reads(_home_name, "CAM 12") && hidden(_pop_home.say[0]), "K: CAM 12 was away, and says '%s'", text(_pop_home.say[0]));
                 hub_ui_update_limits(0, AXIS_ZOOM, 1, 9, true); hub_ui_notify_home_complete(0, AXIS_ZOOM); hub_ui_notify_home_complete(21, 3);
                 hub_ui_update_limits(21, AXIS_ZOOM, 1, 9, true); hub_ui_update_limits(12, 9, 1, 9, true); });
    then(100, [] { CHECK(hidden(_pop_home.say[0]), "K: news of nobody, and CAM 12 says '%s'", text(_pop_home.say[0])); });
}
'''
n = p4_host.play("display_home_buttons", PLAN)
print(f"   {n} checks                                                           OK")
print("\nALL CHECKS PASSED")
