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
int  board_touch_read(int16_t *, int16_t *, int) { return 0; }

// ---- the controller -------------------------------------------------------------
static PadSnapshot _fake_pad;
void usb_pad_begin() {}
void usb_pad_get(PadSnapshot *out) { _fake_pad.reports += 5; *out = _fake_pad; }
void usb_pad_set_light(uint8_t r, uint8_t g, uint8_t b, uint8_t player) {
    fprintf(stderr, "[host] light bar #%02X%02X%02X, player %u\n", r, g, b, player);
}

// ---- the hub ---------------------------------------------------------------------
void disp_send_raw(uint8_t type, const uint8_t *, uint8_t len) {
    fprintf(stderr, "[host] to hub: message 0x%02X, %u bytes\n", type, len);
}
// Every command but the jogs, with the fake clock's time: a test's script reads it.
struct SentCmd { uint32_t t; uint8_t mount; uint8_t cmd; };
static std::vector<SentCmd> _sent;

static void fake_send(uint8_t mount, CmdType cmd, const uint8_t *p, uint8_t n) {
    if (cmd != CMD_JOG) _sent.push_back({ _now_ms, mount, (uint8_t)cmd });
    if (cmd == CMD_JOG && n == 8)
        fprintf(stderr, "[host] CAM %u jog pan %d tilt %d slider %d zoom %d\n", mount,
                (int16_t)(p[0] << 8 | p[1]), (int16_t)(p[2] << 8 | p[3]),
                (int16_t)(p[4] << 8 | p[5]), (int16_t)(p[6] << 8 | p[7]));
    else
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
static jmp_buf _done;
static int     _step = 0;
static uint32_t _next_ms = SCRIPT_STEP_MS;

static void pad_plugged(bool on) {
    _fake_pad = PadSnapshot();
    if (!on) return;
    _fake_pad.connected = true;
    _fake_pad.kind = PadKind::DUALSENSE;
    _fake_pad.vid = 0x054C; _fake_pad.pid = 0x0CE6;
    strcpy(_fake_pad.name, "DualSense Wireless Controller");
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
    case 2: _pending_cam = 1; _pending_action = NavAction::OPEN_DETAIL; break;
            // (the controller panel is behind Config now: 6b_pad_page)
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
    case 27: shot("5_config_landing_no_hub_info");
             { // the hub's answer to DISP_MSG_GET_HUB_INFO: a wired hub, link up
                 uint8_t h[DISP_HUB_INFO_LEN] = {};
                 h[0] = DISP_HUB_WIRED | DISP_HUB_ETH_UP | DISP_HUB_ETH_100M | DISP_HUB_ETH_FULL;
                 const uint8_t emac[6] = { 0x24, 0x58, 0x7C, 0x0A, 0x11, 0x23 }, eip[4] = { 192, 168, 1, 50 };
                 const uint8_t amac[6] = { 0x24, 0x58, 0x7C, 0x0A, 0x11, 0x21 }, aip[4] = { 192, 168, 4, 1 };
                 memcpy(h + 1, emac, 6); memcpy(h + 7, eip, 4);
                 memcpy(h + 11, amac, 6); memcpy(h + 17, aip, 4);
                 h[21] = 1; h[24] = 0x0E; h[25] = 0x10;           // up an hour
                 strcpy((char *)h + 26, "PTS-Hub");
                 hub_ui_update_hub_info(h, sizeof h);
                 hub_ui_set_board_info("ESP32-P4 v3.2,  PSRAM 32 MB,  412 KB RAM free at boot");
             }
             break;
    case 29: shot("5_config_landing"); _pending_action = NavAction::GOTO_CAM_SETUP; break;
    case 30: shot("5b_config_camera_setup"); _pending_action = NavAction::GOTO_CONFIG; break;
    case 31: _mp_act_open = true; break;
    case 32: shot("6_mounts_page"); _mp_act_close = true;
             _fake_pad.in.rx = 0.62f; _fake_pad.in.ly = -0.35f;
             ev_pad_open(nullptr); break;
    case 33: shot("6b_pad_page"); ev_pad_close(nullptr); _fake_pad.in = PadInput();
             ev_sys_open(nullptr); break;
    case 35: shot("6c_system_page");
             _pending_action = NavAction::GOTO_STATUS_FROM_CONFIG; break;   // Home, from a page: it hides
    case 36: shot("6d_home_after_system_page"); pad_plugged(false); break;
    case 37: shot("7_home_no_controller"); break;
    default: if (s > 37) longjmp(_done, 1);                        // the rest: RUN's hold running
    }
}
#endif

void vTaskDelay(TickType_t ms) {
    _now_ms += ms ? ms : 1;
    if (_now_ms >= _next_ms) { _next_ms += SCRIPT_STEP_MS; script(); }
}

int main(int argc, char **argv) {
    if (argc > 1) _outdir = argv[1];
    hub_display_init(fake_send);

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
    uint8_t macs[30] = {};
    for (int i = 0; i < 4; i++) {
        uint8_t m[6] = { 0x24, 0x58, 0x7C, 0x10, (uint8_t)(0x20 + i), (uint8_t)(0x90 + 7 * i) };
        memcpy(macs + i * 6, m, 6);
    }
    hub_ui_update_mount_table(macs);
    pad_plugged(true);
    _pad_cam = 1;

    if (!setjmp(_done)) lvgl_task_fn(nullptr);
    return 0;
}
