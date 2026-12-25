/*
 * render_main.cpp — draws the P4 display's screens on a Mac, to PNG.
 *
 * The real hub_display.cpp and the real LVGL (the repo's libraries/lvgl, its
 * lv_conf.h), with the board, the USB controller and the hub replaced by
 * stand-ins.  The UI's own task loop runs: each vTaskDelay() it makes moves a
 * fake clock on and plays the next step of the script below, so screens are
 * reached the way a tap reaches them (the same NavAction path) and drawn by the
 * same flush the panel gets.
 *
 *   firmware/esp32_display_p4/host/render.sh   (PNGs in .build/p4-host/shots)
 *
 * A test can play its own script instead of the screenshots' (HOST_SCRIPT, a
 * file that defines script(); tools/test_display_run_hold.py), every
 * SCRIPT_STEP_MS of the fake clock.
 */
#include <setjmp.h>
#include <vector>
#include <string>
#include <zlib.h>
#include "stubs/Arduino.h"
#include "../hub_display.cpp"

HostSerial Serial;
static uint32_t _now_ms = 0;
uint32_t millis() { return _now_ms; }

// ---- the board ----------------------------------------------------------------
static uint16_t           _fb[BOARD_LCD_W * BOARD_LCD_H];
static board_draw_done_fn _done_fn = nullptr;
static void              *_done_ctx = nullptr;

bool board_display_init(board_draw_done_fn done, void *ctx) { _done_fn = done; _done_ctx = ctx; return true; }
void board_display_draw(int x1, int y1, int x2, int y2, void *pixels) {
    const uint16_t *src = (const uint16_t *)pixels;
    int w = x2 - x1 + 1;
    for (int y = y1; y <= y2; y++) memcpy(&_fb[y * BOARD_LCD_W + x1], src + (y - y1) * w, w * 2);
    if (_done_fn) _done_fn(_done_ctx);
}
void board_backlight(uint8_t) {}
bool board_touch_init() { return true; }
// A finger on the glass, in the panel's pixels; and four more.
static bool    _finger = false;
static int16_t _finger_x = 0, _finger_y = 0;
static struct { bool down; int16_t x, y; } _more[TOUCH_POINTS - 1];
static bool    _backwards = false;             // the chip promises no order
int  board_touch_read(TouchPoint p[TOUCH_POINTS]) {
    int n = 0;                                 // no gaps, as the GT911 gives them
    if (_finger) p[n++] = { 0, _finger_x, _finger_y };
    for (int i = 0; i < TOUCH_POINTS - 1; i++)
        if (_more[i].down) p[n++] = { (int8_t)(i + 1), _more[i].x, _more[i].y };
    for (int i = 0; _backwards && i < n / 2; i++) { const TouchPoint q = p[i]; p[i] = p[n - 1 - i]; p[n - 1 - i] = q; }
    return n;
}

// ---- the controller -------------------------------------------------------------
static PadSnapshot _fake_pad;
void usb_pad_begin() {}
void usb_pad_get(PadSnapshot *out) { _fake_pad.reports += 5; *out = _fake_pad; }
void usb_pad_set_light(uint8_t r, uint8_t g, uint8_t b, uint8_t player) {
    fprintf(stderr, "[host] light bar #%02X%02X%02X, player %u\n", r, g, b, player);
}

// ---- the hub ---------------------------------------------------------------------
// loop() sends as the LVGL task does, and only the mutex keeps the two apart.
static bool _in_loop = false;
static void one_at_a_time() {
    if (_in_loop && !_lvgl_mux->held) { printf("FAIL loop() sends without the mutex\n"); exit(1); }
}

// The messages for the hub itself, by type, but the health reports; and the last one.
static std::vector<uint8_t> _raw, _raw_last;
void disp_send_raw(uint8_t type, const uint8_t *p, uint8_t len) {
    one_at_a_time();
    if (type != DISP_MSG_HEALTH) { _raw.push_back(type); _raw_last.assign(p, p + len); }
    fprintf(stderr, "[host] to hub: message 0x%02X, %u bytes\n", type, len);
}
// Every command but the jogs, with the fake clock's time: a test's script reads it.
struct SentCmd { uint32_t t; uint8_t mount; uint8_t cmd; std::vector<uint8_t> p; };
static std::vector<SentCmd> _sent;
struct SentJog { uint32_t t; uint8_t mount; int16_t pan, tilt, slider, zoom; };
static std::vector<SentJog> _jogs;

// A mount that is on answers CMD_GET_CONFIG a moment later, unless the answer gets lost.
static bool     _answers   = true;
static uint8_t  _asked     = 0;         // which mount, or 0
static uint32_t _answer_at = 0;

// Mount m's settings: its own speeds, and accelerations of ten times those.
static void config_report(uint8_t m) {
    uint8_t p[77] = {};
    p[0] = m == 4 ? 0x05 : m == 3 ? 0x44 : 0x00;      // CAM 4 pan inverted; 3 and 4 have sliders
    auto put = [&p](int at, uint32_t v) {
        for (int k = 0; k < 4; k++) p[at + k] = (uint8_t)(v >> (24 - 8 * k));
    };
    const uint32_t pt[4] = { 1, 3, 7, 15 }, sl[4] = { 5, 15, 40, 90 };
    for (int k = 0; k < 4; k++) {
        put(1  + k * 8, pt[k] + m);  put(5  + k * 8, (pt[k] + m) * 10);
        put(33 + k * 8, sl[k] + m);  put(37 + k * 8, (sl[k] + m) * 10);
    }
    hub_ui_update_config(m, p, sizeof p);
}

static void fake_send(uint8_t mount, CmdType cmd, const uint8_t *p, uint8_t n) {
    one_at_a_time();
    if (cmd != CMD_JOG) _sent.push_back({ _now_ms, mount, (uint8_t)cmd, std::vector<uint8_t>(p, p + n) });
    if (cmd == CMD_GET_CONFIG && _answers && row_of(mount) >= 0 && _cam[row_of(mount)].connected) {
        _asked = mount;
        _answer_at = _now_ms + 60;
    }
    if (cmd == CMD_JOG && n == 8) {
        const SentJog j = { _now_ms, mount, (int16_t)(p[0] << 8 | p[1]), (int16_t)(p[2] << 8 | p[3]),
                            (int16_t)(p[4] << 8 | p[5]), (int16_t)(p[6] << 8 | p[7]) };
        _jogs.push_back(j);
        fprintf(stderr, "[host] CAM %u jog pan %d tilt %d slider %d zoom %d\n", mount, j.pan, j.tilt,
                j.slider, j.zoom);
    } else
        fprintf(stderr, "[host] t=%u CAM %u command 0x%02X, %u bytes\n", _now_ms, mount,
                (unsigned)cmd, n);
}

// ---- PNG -------------------------------------------------------------------------
static void put32(std::vector<uint8_t> &v, uint32_t x) {
    v.push_back(x >> 24); v.push_back(x >> 16); v.push_back(x >> 8); v.push_back(x);
}
static void chunk(FILE *f, const char *type, const std::vector<uint8_t> &data) {
    std::vector<uint8_t> c;
    put32(c, (uint32_t)data.size());
    c.insert(c.end(), type, type + 4);
    c.insert(c.end(), data.begin(), data.end());
    uint32_t crc = crc32(0, c.data() + 4, (uInt)(c.size() - 4));
    put32(c, crc);
    fwrite(c.data(), 1, c.size(), f);
}
static std::string _outdir = ".";
static void shot(const char *name) {
    lv_refr_now(_disp);
    const int W = BOARD_LCD_W, H = BOARD_LCD_H;
    std::vector<uint8_t> raw((size_t)(W * 3 + 1) * H);
    for (int y = 0; y < H; y++) {
        uint8_t *row = &raw[(size_t)y * (W * 3 + 1)];
        row[0] = 0;
        for (int x = 0; x < W; x++) {
            uint16_t c = _fb[y * W + x];
            uint8_t r = (c >> 11) & 0x1F, g = (c >> 5) & 0x3F, b = c & 0x1F;
            row[1 + x * 3] = (r << 3) | (r >> 2);
            row[2 + x * 3] = (g << 2) | (g >> 4);
            row[3 + x * 3] = (b << 3) | (b >> 2);
        }
    }
    uLongf zn = compressBound(raw.size());
    std::vector<uint8_t> z(zn);
    compress2(z.data(), &zn, raw.data(), raw.size(), 6);
    z.resize(zn);
    std::string path = _outdir + "/" + name + ".png";
    FILE *f = fopen(path.c_str(), "wb");
    static const uint8_t SIG[8] = { 0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A };
    fwrite(SIG, 1, 8, f);
    std::vector<uint8_t> ihdr;
    put32(ihdr, W); put32(ihdr, H);
    ihdr.push_back(8); ihdr.push_back(2); ihdr.push_back(0); ihdr.push_back(0); ihdr.push_back(0);
    chunk(f, "IHDR", ihdr);
    chunk(f, "IDAT", z);
    chunk(f, "IEND", {});
    fclose(f);
    fprintf(stderr, "[host] wrote %s\n", path.c_str());
}

// ---- the script --------------------------------------------------------------------
// One step per SCRIPT_STEP_MS of fake time (400 ms here: long enough for LVGL to
// settle, the pad timer to run and the look-at flash to tick).
#ifndef SCRIPT_STEP_MS
#define SCRIPT_STEP_MS 400
#endif
#ifndef HOST_MORE_MOUNTS
#define HOST_MORE_MOUNTS              // more that are paired, each its number from 0 and a comma in front
#endif
static jmp_buf _done;
static int     _step = 0;
static uint32_t _next_ms = SCRIPT_STEP_MS;

// The hub hears its mounts all the time; a test that wants one forgotten turns this off.
static bool _heard_all_the_time = true;

static void pad_plugged(bool on) {
    _fake_pad = PadSnapshot();
    if (!on) return;
    _fake_pad.connected = true;
    _fake_pad.kind = PadKind::DUALSENSE;
    _fake_pad.vid = 0x054C; _fake_pad.pid = 0x0CE6;
    strcpy(_fake_pad.name, "DualSense Wireless Controller");
}

// What the hub says is on air: cameras as bits, camera 1 the lowest.
static void on_air(uint8_t who, uint32_t program, uint32_t preview) {
    OnAirMarks m;
    m.from = who; m.program = program; m.preview = preview;
    uint8_t p[ONAIR_MARKS_LEN];
    m.pack(p);
    hub_ui_update_on_air(p, sizeof p);
}

// One of the hub's locations, and which there are (as bits, number 0 the lowest).
static void location(uint8_t n, uint8_t there, std::vector<uint8_t> cams, const char *name) {
    std::vector<uint8_t> p = { n, there };
    cams.resize(LOC_CAMS);
    p.insert(p.end(), cams.begin(), cams.end());
    p.insert(p.end(), name, name + strlen(name));
    hub_ui_update_location(p.data(), (uint8_t)p.size());
}
static void two_locations() {
    location(0, 3, { 1, 2, 3, 4, 5 }, "Concert Hall");
    location(1, 3, { 6, 7, 12 }, "Foyer");
}

static void an_evening() {
    // A plausible evening: four mounts up, one off; CAM 3 has a slider in
    // look-at mode; a controller plugged in, driving CAM 2.
    hub_ui_update_clients(1, 2);
    const uint8_t  states[5] = { 0, 1, 5, 0, 0 };
    const uint8_t  flags[5]  = { 0, 0, FLAG_HAS_SLIDER | FLAG_LOOK_AT_MODE, FLAG_HAS_SLIDER, 0 };
    const int8_t   rssi[5]   = { -54, -61, -67, -72, 0 };
    const bool     linked[5] = { true, true, false, true, false };   // a Blackmagic camera paired
    for (int i = 0; i < 4; i++) {
        hub_ui_update_cam(i + 1, states[i], flags[i], rssi[i], linked[i] ? DISP_CAM_BLE_LINKED : 0, 0,
                          0);   // a hub and mounts that report runs: none going
        hub_ui_update_preset(i + 1, 1 + i % 4, flags[i] & FLAG_HAS_SLIDER ? 2 : 0);
    }
    hub_ui_update_slots(1, 0x001F, 0x0004, 0xFF, 0);
    hub_ui_update_slots(2, 0x0063, 0x0002, 0xFF, 0);
    hub_ui_update_slots(3, 0x0007, 0x0000, 0xFF, 0);
    hub_ui_update_slots(4, 0x0101, 0x0001, 0xFF, 0);
}

// A finger down in the middle of o.  Up again: _finger = false.
static void finger_on(lv_obj_t *o) {
    if (!o) { printf("FAIL t=%u nothing there to put a finger on\n", (unsigned)_now_ms); return; }
    lv_area_t a;
    lv_obj_get_coords(o, &a);
    _finger_x = (int16_t)((a.x1 + a.x2) / 2);
    _finger_y = (int16_t)((a.y1 + a.y2) / 2);
    _finger   = true;
}

// A finger on RUN and off it, as the touch panel's press and lift reach it.
static void run_press()   { lv_obj_send_event(_det_run_btn, LV_EVENT_PRESSED, nullptr); }
static void run_release() { lv_obj_send_event(_det_run_btn, LV_EVENT_RELEASED, nullptr); }

#ifdef HOST_SCRIPT
#include HOST_SCRIPT
#else
static void script() {
    int s = _step++;
    switch (s) {
    case 0: shot("1_home"); break;
    case 1: _fake_pad.in.rx = 0.62f; _fake_pad.in.ly = -0.35f;   // a stick held, for the panel's bars
            ev_pad_open(nullptr); break;
    case 2: shot("2_controller_panel");
            ev_pad_close(nullptr);
            _fake_pad.in = PadInput();
            _pending_cam = 1; _pending_action = NavAction::OPEN_DETAIL; break;
    case 3: shot("3_detail_cam2");
            run_press(); break;                                    // RUN held: four positions
    case 8: shot("3j_detail_cam2_run_held"); break;               // two seconds in
    case 16: shot("3k_detail_cam2_run_starting");                 // five: the start sent
             run_release();
             hub_ui_update_cam(2, 1, 0, -61, DISP_CAM_BLE_LINKED, 0, STATUS_RUN_POSITIONS);
             break;                                                // ...and the mount says it runs
    case 17: shot("3b_detail_cam2_running");
             run_press(); run_release();                           // ■ STOP: one tap
             hub_ui_update_cam(2, 1, 0, -61, DISP_CAM_BLE_LINKED, 0, 0);
             break;
    case 18: run_press(); run_release(); break;                   // a tap on RUN starts nothing
    case 19: shot("3l_detail_cam2_run_tapped");
             ev_detail_set(nullptr);                               // SET: pick a slot
             shot("3d_detail_cam2_set_armed");
             ev_detail_set(nullptr);                               // ...changed my mind
             ev_detail_clear(nullptr);                             // CLEAR: CONTINUE? / CANCEL
             shot("3e_detail_cam2_clear_armed");
             det_cancel_clear();
             ev_detail_focus(nullptr);                             // FOCUS: green for 400 ms
             shot("3f_detail_cam2_focus_sent");
             _pending_cam = 0; _pending_action = NavAction::OPEN_DETAIL; break;
    // The row on each camera's own background colour.
    case 20: shot("3g_detail_cam1"); _pending_cam = 2; _pending_action = NavAction::OPEN_DETAIL; break;
    case 21: shot("3h_detail_cam3"); _pending_cam = 3; _pending_action = NavAction::OPEN_DETAIL; break;
    case 22: shot("3i_detail_cam4"); _pending_cam = 4; _pending_action = NavAction::OPEN_DETAIL; break;
    case 23: run_press(); run_release(); break;                   // CAM 5 is off: refused at once
    case 24: shot("3c_detail_cam5_offline"); _pending_action = NavAction::DETAIL_BACK; break;
    case 25: _pending_action = NavAction::GOTO_POSITIONS;
             _fake_pad.in.buttons = PAD_BTN_SOUTH; break;          // Cross: autofocus, pad's camera
    case 26: _fake_pad.in.buttons = 0;
             shot("4_positions"); _pending_action = NavAction::GOTO_CONFIG; break;
    case 27: shot("5_config"); ev_cfg_mounts(nullptr); break;
    case 28: shot("6_config_mounts");
             _pending_action = NavAction::GOTO_STATUS_FROM_CONFIG;
             _pad_enabled = false; pad_ui_refresh(); break;          // the controller switched off
    case 29: shot("7b_home_controller_off");
             _pad_enabled = true; pad_plugged(false); break;
    case 30: shot("7_home_no_controller"); pad_plugged(true); break;
    // A switcher says CAM 2 is on air and CAM 3 on preview; CAM 5 is off, and on air too.
    case 31: on_air(ONAIR_ATEM, 1 << 1 | 1 << 4, 1 << 2); break;
    case 32: shot("8_home_on_air"); _pending_action = NavAction::GOTO_POSITIONS; break;
    case 33: shot("8b_positions_on_air"); _pending_cam = 1; _pending_action = NavAction::OPEN_DETAIL; break;
    case 34: shot("8c_detail_on_air"); _pending_cam = 2; _pending_action = NavAction::OPEN_DETAIL; break;
    case 35: shot("8d_detail_on_preview"); _pending_action = NavAction::GOTO_CONFIG; break;
    case 36: shot("8e_config_on_air"); _pending_action = NavAction::GOTO_STATUS_FROM_CONFIG; break;
    // A second location with cameras 6, 7 and 12, and this display goes there.
    case 37: on_air(ONAIR_NOBODY, 0, 0);
             two_locations(); break;
    case 38: shot("9_home_two_locations"); _pending_action = NavAction::GOTO_CONFIG; break;
    case 39: ev_cfg_mounts(nullptr); break;
    case 40: shot("9b_mounts_two_locations");
             lv_obj_send_event(_mp_place[1], LV_EVENT_CLICKED, nullptr); break;
    case 41: for (uint8_t m : { 6, 7 }) {
                 hub_ui_update_cam(m, m == 7, 0, -58, DISP_CAM_BLE_LINKED, 0, 0);
                 hub_ui_update_preset(m, 2, 0);
                 hub_ui_update_slots(m, 0x0007, 0x0002, 0xFF, 0);
             }
             break;
    case 42: shot("9c_mounts_foyer"); _pending_action = NavAction::GOTO_STATUS_FROM_CONFIG; break;
    case 43: shot("9d_home_foyer"); _pending_action = NavAction::GOTO_POSITIONS; break;
    case 44: shot("9e_positions_foyer"); _pending_cam = 1; _pending_action = NavAction::OPEN_DETAIL; break;
    case 45: shot("9f_detail_foyer"); _pending_action = NavAction::GOTO_CONFIG; break;
    case 46: shot("9g_config_foyer"); _pending_action = NavAction::GOTO_STATUS_FROM_CONFIG;
             location(1, 3, {}, "Foyer"); break;                   // its cameras taken out
    case 47: shot("9h_home_no_cameras");
             location(0, 1, { 1, 2, 3, 4, 5 }, "Concert Hall"); break;     // and then removed
    case 48: shot("9i_home_location_gone"); _pending_action = NavAction::GOTO_CONFIG; break;
    case 49: shot("9j_mounts_location_gone");
             lv_obj_send_event(_mp_place[0], LV_EVENT_CLICKED, nullptr); break;
    // CAM 3's tile held: its zoom is homed, its slider on the way.
    case 50: an_evening(); _pending_action = NavAction::GOTO_STATUS_FROM_CONFIG; break;
    case 51: hub_ui_update_limits(3, AXIS_ZOOM, 120, 9000, false);
             home_open(2); home_press(2, AXIS_SLIDER); break;
    case 52: shot("10_home_popup"); _pending_cam = 2; _pending_action = NavAction::OPEN_DETAIL; break;
    // On its own screen: another 0/0, with three subjects taught.
    case 53: hub_ui_update_cam(3, 0, FLAG_HAS_SLIDER | FLAG_REF_SET, -52, DISP_CAM_BLE_LINKED, 0, 0);
             hub_ui_update_subject_mask(3, 0x07);
             hub_ui_update_limits(3, AXIS_SLIDER, 0, 0, true);      // and no end stop found
             home_open(2); break;
    case 54: shot("10b_detail_popup"); home_press(2, HOME_REF); break;
    case 55: shot("10c_detail_popup_asks"); _pending_action = NavAction::GOTO_CONFIG; break;
    case 56: lv_obj_send_event(_cfg_cam_btns[2], LV_EVENT_CLICKED, nullptr); break;
    case 57: shot("10d_config_homing"); home_press(2, HOME_REF); break;
    case 58: shot("10e_config_homing_asks"); break;
    default: if (s > 58) longjmp(_done, 1);                        // the rest: RUN's hold running
    }
}
#endif

void vTaskDelay(TickType_t ms) {
    _now_ms += ms ? ms : 1;
    if (_heard_all_the_time) {
        for (CamStatus &c : _cam) c.last_seen_ms = _now_ms;
        for (CamLink &l : _link)  l.ms = _now_ms;
    }
    _in_loop = true;
    hub_ui_tick();                                   // loop()'s, on the board
    _in_loop = false;
    if (_asked && _now_ms >= _answer_at) { uint8_t m = _asked; _asked = 0; config_report(m); }
    if (_now_ms >= _next_ms) { _next_ms += SCRIPT_STEP_MS; script(); }
}

int main(int argc, char **argv) {
    if (argc > 1) _outdir = argv[1];
    hub_display_init(fake_send);

    an_evening();
    uint8_t macs[NUM_MOUNTS * 6] = {};
    for (int i : { 0, 1, 2, 3 HOST_MORE_MOUNTS }) {
        uint8_t m[6] = { 0x24, 0x58, 0x7C, 0x10, (uint8_t)(0x20 + i), (uint8_t)(0x90 + 7 * i) };
        memcpy(macs + i * 6, m, 6);
    }
    hub_ui_update_mount_table(1, macs, 5);
    hub_ui_update_mount_table(6, macs + 30, 13);
    pad_plugged(true);
    _pad_cam = 1;

    if (!setjmp(_done)) lvgl_task_fn(nullptr);
    return 0;
}
