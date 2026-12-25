/*
 * hub_display.cpp — LVGL v9 UI for the Waveshare ESP32-P4-WIFI6-Touch-LCD-7B  (1024 × 600)
 *
 * The UI was first written for an 800 × 480 panel of the same 7", and is still
 * written in its units.  Three parts are this board's own, each marked "(P4)"
 * where it lands:
 *
 *   1. The hardware layer.  board_p4.cpp's MIPI-DSI panel and its own GT911
 *      reader: flush_cb, the touch callbacks, init_hardware(), init_lvgl().
 *   2. The layout, scaled — see "Layout scale" below.  Every coordinate in this
 *      file is written in 800 × 480 design units and drawn at the same
 *      physical size on the 7" glass, at 1.28 × the pixels.
 *   3. The USB controller: the little controller at the far left of the top
 *      bar, its panel, the same mark on the driven camera's tile and CAM tab,
 *      and pad_timer_cb(), which reads it.  The Home screen's tiles are split
 *      in two for it: the upper card chooses the controller's camera, the
 *      lower card opens the camera's screen and carries the moving/idle border.
 */

#include <Arduino.h>
#include "hub_display.h"
#include "../shared/disp_uart.h"
#include "../shared/disp_run.h"
#include "../shared/on_air.h"
#include "../shared/locations.h"
#include "../shared/homing.h"
#include "../shared/fw_esp.h"     // which firmware this is, for the health report
#include <lvgl.h>
#include <Preferences.h>
#include "esp_timer.h"
#include "esp_heap_caps.h"
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <freertos/task.h>
#include "board_p4.h"
#include "usb_pad.h"
#include "pad_map.h"
#include "pad_icon.h"

// ============================================================
//  Layout scale (P4)
// ============================================================
// The layout is drawn for 800 × 480 on 7" of glass; this panel is 1024 × 600
// on the same 7".  So the layout is scaled: x by 1024/800 = 1.28, y by
// 600/480 = 1.25, and sizes that must stay round or even (radius, borders,
// padding all round, arc widths) by 1.25 both ways.  Fonts go up a size to
// match (below).  Text, buttons and touch targets are the size they were.
//
// It is done here, once, by having this file's calls to LVGL's geometry
// functions go through the scale: the code below says lv_obj_set_pos(btn, 14,
// 58) in design units, and the button lands at (18, 73).  LCD_WIDTH and
// LCD_HEIGHT are therefore DESIGN units, not the panel's; the panel itself
// is BOARD_LCD_W × BOARD_LCD_H.
//
// What does not go through it: anything LVGL hands back — touch points and
// lv_obj_get_coords() — which is in panel pixels.  joy_update() and
// hsl_update() turn those back into design units with ui_ux() / ui_uy().

#define LCD_WIDTH   800     // design units, not the panel's pixels
#define LCD_HEIGHT  480

// Rounded DOWN (towards zero), never to nearest: a position and a size each
// rounded up can add a pixel past the screen's edge — 58 + 422 = 480 becomes
// 73 + 528 = 601 — and LVGL then gives the screen a scrollbar.
static inline int32_t ui_scale(int32_t v, int32_t to, int32_t from) {
    if (LV_COORD_IS_SPEC(v) || v == LV_RADIUS_CIRCLE) return v;   // LV_PCT(), LV_SIZE_CONTENT
    int32_t a = v < 0 ? -v : v;
    a = a * to / from;
    return v < 0 ? -a : a;
}
static inline int32_t ui_sx(int32_t v) { return ui_scale(v, BOARD_LCD_W, LCD_WIDTH); }
static inline int32_t ui_sy(int32_t v) { return ui_scale(v, BOARD_LCD_H, LCD_HEIGHT); }
static inline int32_t ui_ss(int32_t v) { return ui_scale(v, BOARD_LCD_H, LCD_HEIGHT); }
// Panel pixels back to design units.
static inline int32_t ui_ux(int32_t v) { return ui_scale(v, LCD_WIDTH, BOARD_LCD_W); }
static inline int32_t ui_uy(int32_t v) { return ui_scale(v, LCD_HEIGHT, BOARD_LCD_H); }

#define lv_obj_set_pos(o, x, y)                 (lv_obj_set_pos)((o), ui_sx(x), ui_sy(y))
#define lv_obj_set_size(o, w, h)                (lv_obj_set_size)((o), ui_sx(w), ui_sy(h))
#define lv_obj_set_width(o, w)                  (lv_obj_set_width)((o), ui_sx(w))
#define lv_obj_set_height(o, h)                 (lv_obj_set_height)((o), ui_sy(h))
#define lv_obj_set_x(o, x)                      (lv_obj_set_x)((o), ui_sx(x))
#define lv_obj_set_y(o, y)                      (lv_obj_set_y)((o), ui_sy(y))
#define lv_obj_align(o, a, x, y)                (lv_obj_align)((o), (a), ui_sx(x), ui_sy(y))
#define lv_obj_align_to(o, b, a, x, y)          (lv_obj_align_to)((o), (b), (a), ui_sx(x), ui_sy(y))
#define lv_obj_set_style_pad_all(o, v, s)       (lv_obj_set_style_pad_all)((o), ui_ss(v), (s))
#define lv_obj_set_style_pad_left(o, v, s)      (lv_obj_set_style_pad_left)((o), ui_sx(v), (s))
#define lv_obj_set_style_pad_right(o, v, s)     (lv_obj_set_style_pad_right)((o), ui_sx(v), (s))
#define lv_obj_set_style_pad_top(o, v, s)       (lv_obj_set_style_pad_top)((o), ui_sy(v), (s))
#define lv_obj_set_style_pad_bottom(o, v, s)    (lv_obj_set_style_pad_bottom)((o), ui_sy(v), (s))
#define lv_obj_set_style_pad_column(o, v, s)    (lv_obj_set_style_pad_column)((o), ui_sx(v), (s))
#define lv_obj_set_style_pad_row(o, v, s)       (lv_obj_set_style_pad_row)((o), ui_sy(v), (s))
#define lv_obj_set_style_radius(o, v, s)        (lv_obj_set_style_radius)((o), ui_ss(v), (s))
#define lv_obj_set_style_border_width(o, v, s)  (lv_obj_set_style_border_width)((o), ui_ss(v), (s))
#define lv_obj_set_style_arc_width(o, v, s)     (lv_obj_set_style_arc_width)((o), ui_ss(v), (s))

// A larger font for every size the design uses: ×1.25, to a size lv_conf.h
// builds.  12 would be 15, which Montserrat doesn't come in: 14, not 16, since
// the design's boxes were sized round 12 px text and 16 overflows some of them (a
// speed value of "100 mm/s" wraps).
// Through references, not one macro to another, which would chain 12 → 16 → 20.
static const lv_font_t &UI_FONT_10 = lv_font_montserrat_12;
static const lv_font_t &UI_FONT_12 = lv_font_montserrat_14;
static const lv_font_t &UI_FONT_14 = lv_font_montserrat_18;
static const lv_font_t &UI_FONT_16 = lv_font_montserrat_20;
static const lv_font_t &UI_FONT_18 = lv_font_montserrat_22;
static const lv_font_t &UI_FONT_20 = lv_font_montserrat_24;
static const lv_font_t &UI_FONT_22 = lv_font_montserrat_28;
static const lv_font_t &UI_FONT_24 = lv_font_montserrat_30;
#define lv_font_montserrat_10 UI_FONT_10
#define lv_font_montserrat_12 UI_FONT_12
#define lv_font_montserrat_14 UI_FONT_14
#define lv_font_montserrat_16 UI_FONT_16
#define lv_font_montserrat_18 UI_FONT_18
#define lv_font_montserrat_20 UI_FONT_20
#define lv_font_montserrat_22 UI_FONT_22
#define lv_font_montserrat_24 UI_FONT_24

// ============================================================
//  Colour palette
// ============================================================
#define C_BG        0x121212
#define C_SURF      0x1E1E1E
#define C_SURF2     0x2A2A2A
#define C_BORDER    0x333333
#define C_TEXT      0xE0E0E0
#define C_DIM       0x777777
#define C_ACCENT    0x1565C0
#define C_ACCENT2   0x2196F3
#define C_GREEN     0x388E3C
#define C_GREEN_LIT 0x4CAF50
#define C_ORANGE    0xE65100
#define C_RED       0xB71C1C
#define C_RED_LIT   0xEF5350

// Per-camera muted background colours — match PC app CAM_COLORS btn_bg hues
static const uint32_t C_CAM_BG[5] = {
    0x1B3A1D,   // cam 1 — dark green
    0x1A2E45,   // cam 2 — dark blue
    0x332B00,   // cam 3 — dark gold
    0x002E2A,   // cam 4 — dark teal
    0x2E1040,   // cam 5 — dark purple
};

// Arc dial colours (match esp_mount_s3 style)
#define C_ARC_ACCENT  0x00AEEF
#define C_ARC_TRACK   0x222222

// Slot circle colours (used for overview dots etc.)
#define C_SLOT_EMPTY  0x252525
#define C_SLOT_OCC    0x761100   // saved position exists
#define C_SLOT_AT     0x2E7D32   // mount is here now
#define C_SLOT_TGT    0xCCCF19   // moving to this slot

// Detail-screen position button border colours
// Background stays dark grey; the border carries the status colour.
#define C_BTN_BORDER_EMPTY  0x555555   // grey  — no position stored
#define C_BTN_BORDER_OCC    0xC62828   // red   — position stored
#define C_BTN_BORDER_TGT    0xCDD619   // yellow — moving to this slot
#define C_BTN_BORDER_AT     0x4CAF50   // green  — mount is at this slot
#define C_BTN_BORDER_W      3          // border width (px)

// ============================================================
//  Hardware objects
// ============================================================

// (P4) The panel and touch live in board_p4.cpp.  LVGL draws into two bands
// of DRAW_BUF_LINES lines each, which DMA2D copies into the panel's frame buffer.
#define DRAW_BUF_LINES  40
#define DRAW_BUF_INTERNAL_SPARE  (96 * 1024)   // left for the USB host, tasks and LVGL's pool

static lv_display_t      *_disp             = nullptr;
static SemaphoreHandle_t  _lvgl_mux         = nullptr;
static TaskHandle_t       _lvgl_task_handle = nullptr;
static void              *_draw_buf0        = nullptr;
static void              *_draw_buf1        = nullptr;

// Pending navigation action — set by event callbacks, executed by the task loop
// BEFORE the next lv_timer_handler call so all work happens at flat stack depth.
// Creating 60+ objects inside lv_timer_handler (nested in touch-event dispatch)
// causes LVGL to run a post-event layout pass that overflows the 32 KB stack.
enum class NavAction : uint8_t {
    NONE = 0,
    GOTO_POSITIONS,
    GOTO_CONFIG,
    GOTO_STATUS_FROM_POSITIONS, // positions back button
    GOTO_STATUS_FROM_CONFIG,    // config back button / ev_goto_status
    OPEN_DETAIL,                // tap a camera tile on the status screen
    DETAIL_BACK,                // back button on detail screen
    DISCONNECT_RETURN,          // camera disconnected while on detail screen
};
static NavAction              _pending_action = NavAction::NONE;
static uint8_t                _pending_cam    = 0;   // for OPEN_DETAIL

// Set by hub_ui_notify_look_at_status() from loop() (core 0); cleared by the
// LVGL task (core 1) at the top of each tick.  A volatile bool write/read is
// atomic on Xtensa, and xSemaphoreTake inside the LVGL task provides the
// memory barrier needed to see the latest value from core 0.
static volatile bool          _la_refresh_pending = false;

// ---- Pairing (stage 3) state ------------------------------------------------
// Data written from loop() (core 0) via the hub_ui_* API, consumed by the LVGL
// task (core 1) — same volatile-flag pattern as _la_refresh_pending.  The
// _mp_act_* flags flow the other way: set in LVGL event callbacks, processed
// in the task tick (keeps event-context work minimal, like NavAction).
static uint8_t                _mount_table[NUM_MOUNTS][6] = {};   // zero = unbound
static volatile bool          _mounts_table_pending  = false;
static uint8_t                _pc_cam                = 0;    // conflict prompt: which camera
static uint8_t                _pc_new[6], _pc_old[6];        // claimant / current owner
static volatile bool          _pc_show_pending       = false;
static volatile bool          _pc_clear_pending      = false;
static volatile uint8_t       _mp_act_forget         = 0;    // which camera
static volatile int8_t        _mp_act_decide         = -1;   // 0=ignore 1=replace

// _pending_screen is only used by direct lv_scr_load deferrals (no longer
// needed with NavAction but kept to avoid breaking the public API path at line 2727).
static lv_obj_t              *_pending_screen = nullptr;

// LVGL task stack allocated statically in BSS (link-time) so heap fragmentation
// from building 200+ LVGL objects cannot prevent the allocation.
// 8192 words × 4 bytes = 32 KB.
#define LVGL_TASK_STACK_WORDS  8192
static StackType_t  _lvgl_task_stack[LVGL_TASK_STACK_WORDS];
static StaticTask_t _lvgl_task_static_buf;

// ============================================================
//  Shared state
// ============================================================

static hub_send_fn_t    _send_cb   = nullptr;

// ---- Whose row is whose ----------------------------------------------------
// This display shows five cameras, those of its location (shared/locations.h), in five
// ROWS, and everything in this file goes by the row, 0 to 4, the colours included.  A
// camera's number, 1 to 20, is met at the edges only: what comes from the hub goes
// through row_of(), what goes to a mount through to_cam(), and what is read on the
// screen is _row_cam[].
//
// Which location it is, is this display's own choice, made on Config's Mounts page.
// The rows change on loop() only (location_tick()), which takes the hub's messages as
// well, so none of those can land in a row that has just changed; and with the mutex
// held, for the LVGL task's sake.
static uint8_t         _row_cam[5] = { 1, 2, 3, 4, 5 };   // 0 is an empty row
static uint8_t         _here  = 0;                        // the location this display is at
static uint8_t         _there = 0;                        // those there are, as bits; 0: the hub has not said
static Location        _place[LOC_MAX];                   // their names and cameras
static volatile int8_t _mp_act_here = -1;                 // one chosen on the Mounts page

static int row_of(uint8_t cam) {
    for (int i = 0; i < 5; i++) if (cam && _row_cam[i] == cam) return i;
    return -1;
}

static uint8_t first_row() {
    for (uint8_t i = 0; i < 5; i++) if (_row_cam[i]) return i;
    return 0;
}

// An empty row is sent nothing: on the wire, its 0 would be every mount there is.
static void to_cam(uint8_t row, CmdType cmd, const uint8_t *payload, uint8_t plen) {
    if (_send_cb && row < 5 && _row_cam[row]) _send_cb(_row_cam[row], cmd, payload, plen);
}

static bool several_places() { return _there & (_there - 1); }
// The hub has locations, and this display's is none of them: it was removed, or this
// is another hub.
static bool place_gone() { return _there && !(_there >> _here & 1); }

// Kept over a power cut, with the cameras it had: so it starts with the right ones, and
// has some with a hub that knows no locations.
static uint8_t _kept[6] = { 0, 1, 2, 3, 4, 5 };

static void place_load() {
    uint8_t     k[6];
    Preferences p;
    p.begin("place");
    bool good = p.getBytes("at", k, sizeof(k)) == sizeof(k) && k[0] < LOC_MAX;
    p.end();
    for (int i = 1; good && i < 6; i++) good = k[i] <= NUM_MOUNTS;
    if (!good) return;
    memcpy(_kept, k, sizeof(k));
    _here = k[0];
    memcpy(_row_cam, k + 1, 5);
}

static void place_keep() {
    uint8_t k[6] = { _here };
    memcpy(k + 1, _row_cam, 5);
    if (!memcmp(k, _kept, sizeof(k))) return;
    memcpy(_kept, k, sizeof(k));
    Preferences p;
    p.begin("place");
    p.putBytes("at", k, sizeof(k));
    p.end();
}

// The fonts here have ASCII and little else: an accented letter goes without its accent,
// a curly quote is a straight one, and any other character is a '?'.
static void plain(char *out, size_t n, const char *utf8) {
    static const char LATIN[] = "AAAAAAACEEEEIIIIDNOOOOOxOUUUUYTs"     // U+00C0 to U+00FF
                                "aaaaaaaceeeeiiiidnooooo/ouuuuyty";
    size_t k = 0;
    for (const uint8_t *p = (const uint8_t *)utf8; *p && k + 1 < n; p++) {
        if (*p < 0x80)                         out[k++] = (char)*p;
        else if (*p == 0xC3 && p[1] >= 0x80)   out[k++] = LATIN[*++p & 0x3F];
        else if (*p == 0xE2 && p[1] == 0x80 && p[2]) {
            p += 2;
            out[k++] = *p <= 0x95 ? '-' : *p <= 0x9B ? '\'' : *p <= 0x9F ? '"' : '?';
        }
        else if (*p >= 0xC0)                   out[k++] = '?';         // the rest of it follows
    }
    out[k] = 0;
}

static const char *place_name(uint8_t n) {
    static char name[LOC_NAME_LEN + 1];
    plain(name, sizeof(name), _place[n].name);
    if (!name[0]) snprintf(name, sizeof(name), "Location %u", n + 1);
    return name;
}

// In place of the cameras, where there are none.
static const char *no_cams_text() {
    for (uint8_t c : _row_cam) if (c) return "";
    return place_gone() ? "The location this display was at is gone.\n"
                          "Choose where it is under Config, Mounts."
                        : "No cameras here yet.  They are chosen in the PC app\n"
                          "or the web app, under Config, Mounts.";
}

static CamStatus      _cam[5];

// Every camera the hub hears, whichever location it is at: for the Mounts page.
struct CamLink { uint32_t ms; int8_t rssi; uint8_t sat; bool on; };
static CamLink        _link[NUM_MOUNTS] = {};

// Satellite names, slot order, learned from DISP_MSG_SAT_NAMES.  A slot the hub
// has no name for stays empty and reads as "SAT n" — a satellite too old to
// introduce itself is still worth naming by number, which is what a mount cell
// showed before any of this.
static char _sat_name[SAT_SLOTS][SAT_NAME_LEN];

// " via Foyer" for a mount reached through a satellite, "" for one on the hub's
// own radio.  Written into a caller's buffer so both the tile and the mounts
// panel format one string each rather than sharing a static.
//
// The name is clipped to 9 characters for the TILE, which is ~128px wide at
// montserrat_10: "-67 dBm via Basement" already fills 110px of it. The mounts
// panel is 620px and passes the full length.
static void sat_suffix(uint8_t sat, char *out, size_t n, int max_name) {
    if (!sat || sat > SAT_SLOTS) { out[0] = 0; return; }
    const char *nm = _sat_name[sat - 1];
    if (nm[0]) snprintf(out, n, "  via %.*s", max_name, nm);
    else       snprintf(out, n, "  via SAT %u", (unsigned)sat);
}
static TileSlots      _slots[5];
static uint8_t        _tcp_clients = 0;
static uint8_t        _ws_clients  = 0;
static uint8_t        _cfg_cam     = 0;

// Speed presets in physical units — group 0: deg/s (Pan/Tilt), group 1: mm/s (Slider)
// Both arrays are populated from CONFIG_REPORT so they always match what is in EEPROM.
static int32_t _cfg_speeds[2][4] = {
    {  1,  3,  7,  15 },   // Pan/Tilt: deg/s  (firmware defaults)
    {  5, 15, 40, 100 },   // Slider:   mm/s   (firmware defaults)
};
static int32_t _cfg_accels[2][4] = {
    {  10,  30,  40,  60 },   // Pan/Tilt: deg/s² (firmware defaults)
    {  50, 150, 160, 200 },   // Slider:   mm/s²  (firmware defaults)
};
static bool _cfg_pan_inv    = false;
static bool _cfg_slider_inv = false;
static bool _cfg_zoom_inv   = false;
static bool _cfg_has_slider = true;

// Per-camera background colours matching the PC app CAM_COLORS palette.
static const uint32_t CAM_ROW_BG[5]   = { 0x0D1F0F, 0x0D1A2B, 0x1E1800, 0x001A17, 0x1A0B27 };
static const uint32_t CAM_BTN_BG[5]   = { 0x1B3A1D, 0x1A2E45, 0x332B00, 0x002E2A, 0x2E1040 };
static const uint32_t CAM_BTN_TEXT[5] = { 0xA5D6A7, 0x90CAF9, 0xD4B800, 0x80CBC4, 0xCE93D8 };

// ============================================================
//  Positions screen state
// ============================================================

static lv_obj_t *_scr_positions       = nullptr;
static lv_obj_t *_pos_slot_btn[5][10] = {};

// The focus crosshair after each row's tenth position, where the PC app has
// it: one autofocus on that row's camera.  See pos_focus_refresh().
static lv_obj_t *_pos_focus[5]         = {};   // the cell — the finger's target
static lv_obj_t *_pos_focus_part[5][5] = {};   // [0] the ring, [1..4] the ticks
static bool      _pos_focus_sent[5]    = {};   // green for a moment after a tap

// ============================================================
//  Detail screen state
// ============================================================

#define JOY_SIZE        180
#define JOY_THUMB_SIZE   50
#define JOY_DEAD_ZONE    12   // px from centre below which zero is sent
#define JOY_PT_X        590   // the PAN / TILT stick's left edge: RUN is centred over it

#define HSL_X            10   // horizontal sliders (ZOOM, SLIDER): left edge
#define HSL_W           230   // horizontal slider: track width
#define HSL_H            64   // horizontal slider: track height
#define HSL_THUMB_W      54   // thumb width
#define HSL_THUMB_H      54   // thumb height

// CLEAR, RUN, SET and FOCUS share one row on the detail screen: same size, same
// y.  Named so they line up by construction rather than by literals that
// happen to agree — FOCUS was added at a different size and height and read as
// a different kind of control because of it.
#define DET_BTN_W       110
#define DET_BTN_H        40
#define DET_BTN_Y       180
// CLEAR and SET side by side on the screen's centre line, over the gap between
// the two speed dials; RUN on its own over the PAN / TILT stick, as FOCUS is
// over the ZOOM column (asked for 2026-12-04, so CLEAR and SET sit together in
// the middle).  The web app's row is still CLEAR, RUN, SET.
#define DET_BTN_GAP      16
#define DET_CLEAR_X     (400 - DET_BTN_GAP / 2 - DET_BTN_W)
#define DET_SET_X       (400 + DET_BTN_GAP / 2)
#define DET_RUN_X       (JOY_PT_X + (JOY_SIZE - DET_BTN_W) / 2)

struct Joystick { lv_obj_t *bg; lv_obj_t *thumb; };
struct HSlider  { lv_obj_t *bg; lv_obj_t *thumb; };

static lv_obj_t   *_scr_detail        = nullptr;
static lv_obj_t   *_det_hdr           = nullptr;
static lv_obj_t   *_det_cam_btns[5]   = {};
static lv_obj_t   *_det_pos_btn[10]   = {};
static lv_obj_t   *_det_set_btn       = nullptr;
static lv_obj_t   *_det_set_lbl       = nullptr;
static lv_obj_t   *_det_clear_btn     = nullptr;
static lv_obj_t   *_det_clear_lbl     = nullptr;
static lv_obj_t   *_det_run_btn       = nullptr;
static lv_obj_t   *_det_run_lbl       = nullptr;
static lv_timer_t *_run_msg_timer     = nullptr;   // a refusal, the hint or "STARTING" on RUN
static uint8_t     _detail_cam        = 0;     // its row
static uint8_t     _det_sel_slot      = 0xFF;  // 0xFF = none selected
static bool        _det_set_pending   = false;   // waiting for a slot tap after SET
static bool        _det_clear_confirm = false;   // clear mode active — awaiting CONTINUE?
static uint16_t    _det_clear_mask    = 0;       // bits 0-9: slots selected for clearing
static lv_timer_t *_clear_timer       = nullptr;

// ── Subject calibration state (has-slider mode) ──────────────────────────────
// Tracks where we are in the 2-point subject calibration sequence.
// 0=idle  1=moving→A  2=wait_set_A  3=moving→B  4=wait_set_B
static uint8_t _calib_state = 0;
static uint8_t _calib_slot  = 0xFF;   // subject slot (0-7) being calibrated
static uint8_t _subject_mask[5] = {};  // bit i = subject slot i stored, per mount (0-indexed)
static int8_t  _active_la_subject[5] = { -1, -1, -1, -1, -1 }; // selected look-at subject per mount (-1=none)

// Arrow button visual state per look-at mount.
// -1=grey(idle), 0=◀ moving(yellow), 1=▶ moving(yellow), 2=◀ done(green), 3=▶ done(green)
static int8_t  _la_arrow_state[5]   = { -1, -1, -1, -1, -1 };
// Flash state for yellow "moving" arrow — toggled by la_flash_timer_cb every 500 ms.
static bool    _la_flash_on         = false;
static HSlider     _hsl_sl;   // left: Slider axis (horizontal drag)
static HSlider     _hsl_zoom; // left: Zoom axis   (horizontal drag)
static lv_obj_t   *_det_focus_btn = nullptr;   // shown only with a camera paired
static lv_obj_t   *_det_focus_part[5] = {};   // its target: [0] the ring, [1..4] the ticks
static void        _detail_refresh_focus();    // defined with the detail events
static void        det_refresh_run();          // the same
static void        det_run_msg_cancel();
static void        det_run_press_cancel();
static Joystick    _joy_pt;   // right hand: Pan   / Tilt
static int16_t     _jog_pan   = 0;
static int16_t     _jog_tilt  = 0;
static int16_t     _jog_sl    = 0;
static int16_t     _jog_zoom  = 0;

// ============================================================
//  Arc dial widget group
// ============================================================

struct TileDial {
    lv_obj_t *arc;
    lv_obj_t *val_lbl;
    lv_obj_t *dots[5];
};

// Dot offsets for build_tile_dial — relative to the arc's (x,y) position within its parent.
// Dots are created as children of the PARENT (not the arc) so they are never clipped
// by the arc widget's bounds.  Radius 29 places them 1 px outside the arc outer edge (28).
// Arc centre in parent content = (x+30, y+30)  [60px arc, pad_all=2].
static const lv_coord_t TILE_DOT_DX[5] = { 16,  2, 30, 58, 45 };
static const lv_coord_t TILE_DOT_DY[5] = { 55, 23,  1, 23, 55 };

// Detail screen dials — declared here so TileDial is already defined
static TileDial _det_pt_dial;
static TileDial _det_sl_dial;

// Positions screen dials (one PT + one SL per camera row)
static TileDial _pos_pt_dial[5];
static TileDial _pos_sl_dial[5];

// ============================================================
//  LVGL widget handles
// ============================================================

static lv_obj_t *_scr_status     = nullptr;

static lv_obj_t *_tile_col  [5];           // a camera's whole tile: both of its cards
static lv_obj_t *_tile_obj  [5];
static lv_obj_t *_tile_name [5];
static lv_obj_t *_tile_dot  [5];
static lv_obj_t *_tile_cstat[5];
static lv_obj_t *_tile_state[5];
static lv_obj_t *_tile_rssi [5];
static TileDial  _tile_pt_dial[5];
static TileDial  _tile_sl_dial[5];
static lv_obj_t *_tile_slot [5][10];

static lv_obj_t *_scr_config      = nullptr;
static lv_obj_t *_cfg_cam_btns[5];
static lv_obj_t *_home_none;               // Home's and Positions' line for no cameras at all
static lv_obj_t *_pos_none;
static lv_obj_t *_cfg_btn_mounts  = nullptr;   // after the cameras: the page about all of them
static lv_obj_t *_cfg_left        = nullptr;   // a camera's settings: the two columns
static lv_obj_t *_cfg_right       = nullptr;
static lv_obj_t *_cfg_btn_apply   = nullptr;
static bool      _cfg_on_mounts   = false;     // the Mounts page is up, not a camera's
// The screen shows what the camera's own mount says, and sends it only what was
// changed here.  Until its CONFIG_REPORT has come there is nothing to show and nothing
// to send: the numbers of the camera looked at before are not this one's.
static bool      _cfg_known       = false;
static bool      _cfg_touched     = false;
static uint32_t  _cfg_asked_ms    = 0;
#define CFG_ASK_AGAIN_MS  1000                 // the question or its answer got lost
static lv_obj_t *_cfg_sliders [2][4];
static lv_obj_t *_cfg_sw_paninv   = nullptr;
static lv_obj_t *_cfg_sw_slinv    = nullptr;
static lv_obj_t *_cfg_sw_zminv    = nullptr;
static lv_obj_t *_cfg_sw_lanczm   = nullptr;
static lv_obj_t *_cfg_sw_hassl    = nullptr;
static lv_obj_t *_cfg_sw_lookAt   = nullptr;   // "Look-at Mode" toggle
static lv_obj_t *_cfg_lbl_tilt    = nullptr;   // rail inclination, editable
// The value the -/0/+ buttons edit.  Held here rather than parsed back out of
// the label, and only sent when ev_send_config runs — Apply, a camera switch,
// or leaving the screen — which is how every other control on this screen
// behaves.  Tapping + six times should not be six packets.
static float     _cfg_slider_tilt = 0.0f;
// Until a CONFIG_REPORT has actually told us the tilt, Apply must send the
// FLAGS ONLY.  The mount reads a short packet as "tilt unchanged", so a mount
// whose firmware is too old to report its angle cannot have its rail levelled.
static bool      _cfg_tilt_known  = false;

// ============================================================
//  Helpers
// ============================================================

// Returns true when this camera has slider hardware AND look-at mode is enabled.
static inline bool cam_is_look_at(int i) {
    return (_cam[i].flags & FLAG_HAS_SLIDER) && (_cam[i].flags & FLAG_LOOK_AT_MODE);
}

// Slider-less mounts render their slider dial dormant (preset 0: "-", dark dots
// — the same look as a disconnected axis) and ignore taps on it, matching the
// PC app.  Showing a live, tappable slider speed for an axis that isn't fitted
// is misleading.
static inline bool cam_has_slider(int i) {
    return (_cam[i].flags & FLAG_HAS_SLIDER) != 0;
}

static const char *state_name(uint8_t s) {
    switch (s) {
        case 0: return "IDLE";
        case 1: return "JOGGING";
        case 2: return "MOVING";
        case 3: return "FIND LIMITS";
        case 4: return "ERROR";
        case 5: return "TRACKING";
        case 6: return "CALIBRATING";
        case 7: return "PRE-AIM";
        default: return "?";
    }
}

static void card_style(lv_obj_t *obj, uint32_t bg_hex, uint32_t border_hex = C_BORDER) {
    lv_obj_set_style_bg_color(obj,     lv_color_hex(bg_hex),     0);
    lv_obj_set_style_bg_opa(obj,       LV_OPA_COVER,             0);
    lv_obj_set_style_border_color(obj, lv_color_hex(border_hex), 0);
    lv_obj_set_style_border_width(obj, 1,                         0);
    lv_obj_set_style_radius(obj,       6,                         0);
    lv_obj_set_style_pad_all(obj,      8,                         0);
}

static lv_obj_t *make_label(lv_obj_t *parent, const char *txt,
                              const lv_font_t *font, uint32_t col = C_TEXT) {
    lv_obj_t *lbl = lv_label_create(parent);
    lv_label_set_text(lbl, txt);
    lv_obj_set_style_text_font(lbl,  font,              0);
    lv_obj_set_style_text_color(lbl, lv_color_hex(col), 0);
    return lbl;
}

static lv_obj_t *make_button(lv_obj_t *parent, const char *txt,
                               uint32_t bg, lv_event_cb_t cb, void *udata = nullptr) {
    lv_obj_t *btn = lv_button_create(parent);    // v9: lv_button_create
    lv_obj_set_style_bg_color(btn, lv_color_hex(bg), 0);
    lv_obj_set_style_bg_color(btn, lv_color_hex(bg), LV_STATE_PRESSED);
    lv_obj_set_style_radius(btn, 6, 0);
    if (cb) lv_obj_add_event_cb(btn, cb, LV_EVENT_CLICKED, udata);
    lv_obj_t *lbl = lv_label_create(btn);
    lv_label_set_text(lbl, txt);
    lv_obj_set_style_text_color(lbl, lv_color_hex(C_TEXT), 0);
    lv_obj_center(lbl);
    return btn;
}

// The detail screen's action row: a colour and an icon each, so they read apart
// at a glance in the middle of an event.
//   RUN    green, two circling arrows; amber ■ STOP while the mount runs one
//   SET    blue, the save icon; orange while it waits for a slot
//   CLEAR  quiet grey, the bin.  It destroys, so it stays quiet until armed,
//          and then it is red
// A dark tint of the colour on a bright border, the icon in the colour and the
// word in white, so it holds on every camera's background.  The armed and the
// running states keep the web app's colours for the same states.  FOCUS, on
// the same line, is no button at all: the Positions screen's crosshair, bare
// (make_focus_target()).
struct BtnLook { uint32_t bg, border, text, icon; uint8_t border_w; };
static const BtnLook DET_LOOK_RUN     = { 0x1C2E1D,  0x4CAF50,  0xFFFFFF, 0x66BB6A, 2 };
static const BtnLook DET_LOOK_SET     = { 0x152A3B,  0x2196F3,  0xFFFFFF, 0x64B5F6, 2 };
static const BtnLook DET_LOOK_QUIET   = { C_SURF2,   0x555555,  0xBDBDBD, 0x9E9E9E, 1 };  // CLEAR at rest
// Grey, for a moment: a refusal on RUN, CANCEL on SET while CLEAR is armed.
static const BtnLook DET_LOOK_IDLE    = { C_SURF2,   C_BORDER,  C_TEXT,   C_TEXT,   1 };
static const BtnLook DET_LOOK_ARMED   = { C_ORANGE,  C_ORANGE,  0xFFFFFF, 0xFFFFFF, 1 };  // .armed: SET picking
static const BtnLook DET_LOOK_CLEAR   = { C_RED_LIT, C_RED_LIT, 0xFFFFFF, 0xFFFFFF, 1 };  // .clear-armed
static const BtnLook DET_LOOK_READY   = { C_GREEN,   C_GREEN,   0xFFFFFF, 0xFFFFFF, 1 };  // calibration: aim, then SET
// RUN while it is held: C_GREEN filling it from the left over RUN's own dark
// green (det_run_hold_start()), the word and the icon white on both.
static const BtnLook DET_LOOK_HOLD    = { C_GREEN,   0x4CAF50,  0xFFFFFF, 0xFFFFFF, 2 };
// A camera whose run the mount reports: the web app's .cam-btn.running, which
// reads "■ STOP" — the PC app's colours.
static const BtnLook DET_LOOK_RUNNING = { 0x3A2A00,  0xFF9800,  0xFFF9C4, 0xFF9800, 2 };

// A row button's icon is child 0 and its word child 1 (make_action_button());
// any other button has only the word.
static void det_btn_look(lv_obj_t *btn, const BtnLook &k) {
    if (!btn) return;
    lv_obj_set_style_bg_color(btn, lv_color_hex(k.bg), 0);
    lv_obj_set_style_bg_color(btn, lv_color_hex(k.bg), LV_STATE_PRESSED);
    lv_obj_set_style_border_color(btn, lv_color_hex(k.border), 0);
    lv_obj_set_style_border_opa(btn, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(btn, k.border_w, 0);
    uint32_t  n  = lv_obj_get_child_count(btn);
    lv_obj_t *ic = n > 1 ? lv_obj_get_child(btn, 0) : nullptr;
    lv_obj_t *lb = lv_obj_get_child(btn, n > 1 ? 1 : 0);
    if (lb) lv_obj_set_style_text_color(lb, lv_color_hex(k.text), 0);
    if (ic) lv_obj_set_style_text_color(ic, lv_color_hex(k.icon), 0);
}

// The icon a row button shows, or none (nullptr) where its word needs the room.
static void det_btn_icon(lv_obj_t *btn, const char *symbol) {
    if (!btn || lv_obj_get_child_count(btn) < 2) return;
    lv_obj_t *ic = lv_obj_get_child(btn, 0);
    if (!symbol) { lv_obj_add_flag(ic, LV_OBJ_FLAG_HIDDEN); return; }
    lv_obj_remove_flag(ic, LV_OBJ_FLAG_HIDDEN);
    lv_label_set_text(ic, symbol);
}

// The focus crosshair, the PC app's icon: a ring, and four ticks pointing in
// from 12, 3, 6 and 9 o'clock to 40% of the way to the centre, D across with a
// W stroke.  Drawn bare, as the PC app and the web app draw it, centred in a
// cell that takes the tap, so the whole cell is there to aim at: the Positions
// screen's, and the detail screen's FOCUS.  The caller sizes and places the
// cell, which clips: D no more than its height.  The five parts go to parts[],
// for pos_focus_refresh() to colour.
static lv_obj_t *make_focus_target(lv_obj_t *parent, int D, int W, lv_obj_t **parts,
                                   lv_event_cb_t cb, void *udata) {
    lv_obj_t *cell = lv_obj_create(parent);
    lv_obj_set_style_bg_opa(cell, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(cell, 0, 0);
    lv_obj_set_style_radius(cell, 0, 0);
    lv_obj_set_style_pad_all(cell, 0, 0);
    lv_obj_remove_flag(cell, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_event_cb(cell, cb, LV_EVENT_CLICKED, udata);

    lv_obj_t *box = lv_obj_create(cell);
    lv_obj_set_size(box, D, D);
    lv_obj_center(box);
    lv_obj_set_style_bg_opa(box, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(box, 0, 0);
    lv_obj_set_style_pad_all(box, 0, 0);
    lv_obj_remove_flag(box, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE));
    const int c  = D / 2;
    const int r  = (D - W) / 2;             // the stroke's centre line
    const int in = r * 2 / 5;               // where a tick ends, from the centre
    lv_obj_t *ring = lv_arc_create(box);
    lv_obj_set_size(ring, D, D);
    lv_obj_set_pos(ring, 0, 0);
    lv_arc_set_bg_angles(ring, 0, 360);
    lv_obj_remove_style(ring, NULL, LV_PART_KNOB);
    lv_obj_set_style_arc_opa(ring, LV_OPA_TRANSP, LV_PART_INDICATOR);
    lv_obj_set_style_arc_width(ring, W, LV_PART_MAIN);
    lv_obj_set_style_arc_rounded(ring, false, LV_PART_MAIN);
    lv_obj_set_style_bg_opa(ring, LV_OPA_TRANSP, 0);
    lv_obj_set_style_pad_all(ring, 0, 0);
    lv_obj_remove_flag(ring, LV_OBJ_FLAG_CLICKABLE);
    parts[0] = ring;
    // top, right, bottom, left: from the ring's centre line in to `in`
    const int tx[4] = { c - W / 2, c + in,    c - W / 2, c - r     };
    const int ty[4] = { c - r,     c - W / 2, c + in,    c - W / 2 };
    const int tw[4] = { W,         r - in,    W,         r - in    };
    const int th[4] = { r - in,    W,         r - in,    W         };
    for (int k = 0; k < 4; k++) {
        lv_obj_t *t = lv_obj_create(box);
        lv_obj_set_size(t, tw[k], th[k]);
        lv_obj_set_pos(t, tx[k], ty[k]);
        lv_obj_set_style_radius(t, W / 2, 0);
        lv_obj_set_style_bg_opa(t, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(t, 0, 0);
        lv_obj_set_style_pad_all(t, 0, 0);
        lv_obj_remove_flag(t, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE));
        parts[k + 1] = t;
    }
    return cell;
}

static void target_color(lv_obj_t *const *parts, lv_color_t c) {
    if (!parts[0]) return;
    lv_obj_set_style_arc_color(parts[0], c, LV_PART_MAIN);
    for (int k = 1; k < 5; k++) lv_obj_set_style_bg_color(parts[k], c, 0);
}

// One button of the detail screen's row: its icon, then its word, centred
// together.  The word's label goes to *word.
static lv_obj_t *make_action_button(lv_obj_t *parent, const char *symbol, const char *txt,
                                    lv_event_cb_t cb, lv_obj_t **word) {
    lv_obj_t *btn = lv_button_create(parent);
    lv_obj_set_style_radius(btn, 6, 0);
    lv_obj_set_style_pad_all(btn, 0, 0);
    lv_obj_set_flex_flow(btn, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(btn, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_style_pad_column(btn, 7, 0);
    if (cb) lv_obj_add_event_cb(btn, cb, LV_EVENT_CLICKED, nullptr);
    lv_obj_t *ic = lv_label_create(btn);
    lv_label_set_text(ic, symbol);
    lv_obj_t *lb = lv_label_create(btn);
    lv_label_set_text(lb, txt);
    if (word) *word = lb;
    return btn;
}

static void make_hdivider(lv_obj_t *parent, int y) {
    lv_obj_t *d = lv_obj_create(parent);
    lv_obj_set_size(d, LV_PCT(100), 1);
    lv_obj_set_pos(d, 0, y);
    lv_obj_set_style_bg_color(d, lv_color_hex(C_BORDER), 0);
    lv_obj_set_style_bg_opa(d, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(d, 0, 0);
    lv_obj_set_style_radius(d, 0, 0);
    lv_obj_set_style_pad_all(d, 0, 0);
    lv_obj_remove_flag(d, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE));
}

// ============================================================
//  Arc dial helper
// ============================================================

static void build_tile_dial(TileDial *d, lv_obj_t *parent, int x, int y,
                            uint32_t bg_hex = C_BG, bool show_dots = true) {
    lv_obj_t *arc = lv_arc_create(parent);
    lv_obj_set_size(arc, 60, 60);
    lv_obj_set_pos(arc, x, y);
    lv_arc_set_rotation(arc, 120);
    lv_arc_set_bg_angles(arc, 0, 300);
    lv_arc_set_range(arc, 0, 4);   // 0 = disconnected, 1-4 = active presets
    lv_arc_set_value(arc, 0);
    lv_arc_set_mode(arc, LV_ARC_MODE_NORMAL);
    lv_obj_remove_style(arc, NULL, LV_PART_KNOB);          // v9: hide knob
    lv_obj_remove_flag(arc, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_flag(arc, LV_OBJ_FLAG_OVERFLOW_VISIBLE);    // allow dots to overflow

    lv_obj_set_style_arc_color(arc, lv_color_hex(C_ARC_TRACK),  LV_PART_MAIN);
    lv_obj_set_style_arc_width(arc, 6,                           LV_PART_MAIN);
    lv_obj_set_style_arc_rounded(arc, true,                      LV_PART_MAIN);
    lv_obj_set_style_arc_color(arc, lv_color_hex(C_ARC_ACCENT),  LV_PART_INDICATOR);
    lv_obj_set_style_arc_width(arc, 8,                            LV_PART_INDICATOR);
    lv_obj_set_style_arc_rounded(arc, true,                       LV_PART_INDICATOR);
    lv_obj_set_style_bg_color(arc, lv_color_hex(bg_hex), 0);
    lv_obj_set_style_bg_opa(arc,  LV_OPA_COVER,         0);
    lv_obj_set_style_border_width(arc, 0,                0);
    lv_obj_set_style_pad_all(arc, 2,                     0);

    lv_obj_t *lbl = lv_label_create(arc);
    lv_label_set_text(lbl, "-");   // "–" (en-dash) = disconnected
    lv_obj_set_style_text_font(lbl,  &lv_font_montserrat_16,     0);
    lv_obj_set_style_text_color(lbl, lv_color_hex(C_DIM),        0);
    lv_obj_center(lbl);
    d->arc     = arc;
    d->val_lbl = lbl;

    // Dots are children of parent (not arc) so no arc clipping applies.
    for (int j = 0; j < 5; j++) {
        if (show_dots) {
            lv_obj_t *dot = lv_obj_create(parent);
            lv_obj_set_size(dot, 4, 4);
            lv_obj_set_style_radius(dot, LV_RADIUS_CIRCLE,          0);
            lv_obj_set_style_bg_color(dot, lv_color_hex(C_ARC_TRACK), 0);
            lv_obj_set_style_bg_opa(dot, LV_OPA_COVER,              0);
            lv_obj_set_style_border_width(dot, 0,                   0);
            lv_obj_set_style_pad_all(dot, 0,                        0);
            lv_obj_remove_flag(dot, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE));
            lv_obj_set_pos(dot, x + TILE_DOT_DX[j] - 2, y + TILE_DOT_DY[j] - 2);
            d->dots[j] = dot;
        } else {
            d->dots[j] = nullptr;
        }
    }
}

// 120 px arc dial for the detail screen — 2× the status tile size.
// Dots are children of parent (not arc) at radius 64, just outside the arc outer edge (56).
static void build_detail_dial(TileDial *d, lv_obj_t *parent, int x, int y,
                              uint32_t bg_hex = C_BG) {
    lv_obj_t *arc = lv_arc_create(parent);
    lv_obj_set_size(arc, 120, 120);
    lv_obj_set_pos(arc, x, y);
    lv_arc_set_rotation(arc, 120);
    lv_arc_set_bg_angles(arc, 0, 300);
    lv_arc_set_range(arc, 0, 4);   // 0 = disconnected, 1-4 = active presets
    lv_arc_set_value(arc, 0);
    lv_arc_set_mode(arc, LV_ARC_MODE_NORMAL);
    lv_obj_remove_style(arc, NULL, LV_PART_KNOB);
    lv_obj_remove_flag(arc, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_flag(arc, LV_OBJ_FLAG_OVERFLOW_VISIBLE);

    lv_obj_set_style_arc_color(arc, lv_color_hex(C_ARC_TRACK),  LV_PART_MAIN);
    lv_obj_set_style_arc_width(arc, 12,                          LV_PART_MAIN);
    lv_obj_set_style_arc_rounded(arc, true,                      LV_PART_MAIN);
    lv_obj_set_style_arc_color(arc, lv_color_hex(C_ARC_ACCENT),  LV_PART_INDICATOR);
    lv_obj_set_style_arc_width(arc, 16,                           LV_PART_INDICATOR);
    lv_obj_set_style_arc_rounded(arc, true,                       LV_PART_INDICATOR);
    lv_obj_set_style_bg_color(arc, lv_color_hex(bg_hex), 0);
    lv_obj_set_style_bg_opa(arc,  LV_OPA_COVER,         0);
    lv_obj_set_style_border_width(arc, 0,                0);
    lv_obj_set_style_pad_all(arc, 4,                     0);

    lv_obj_t *lbl = lv_label_create(arc);
    lv_label_set_text(lbl, "-");   // "–" (en-dash) = disconnected
    lv_obj_set_style_text_font(lbl,  &lv_font_montserrat_22,     0);
    lv_obj_set_style_text_color(lbl, lv_color_hex(C_DIM),        0);
    lv_obj_center(lbl);
    d->arc     = arc;
    d->val_lbl = lbl;

    // 5 dots at 75° intervals, radius 58 from arc centre (x+60, y+60) in parent coords.
    // 2 px outside the arc outer edge (56); dots are children of parent — no arc clipping.
    static const lv_coord_t DX[5] = {  31,   4,  60, 116,  89 };
    static const lv_coord_t DY[5] = { 110,  45,   2,  45, 110 };
    for (int j = 0; j < 5; j++) {
        lv_obj_t *dot = lv_obj_create(parent);
        lv_obj_set_size(dot, 8, 8);
        lv_obj_set_style_radius(dot, LV_RADIUS_CIRCLE,            0);
        lv_obj_set_style_bg_color(dot, lv_color_hex(C_ARC_TRACK), 0);
        lv_obj_set_style_bg_opa(dot, LV_OPA_COVER,                0);
        lv_obj_set_style_border_width(dot, 0,                     0);
        lv_obj_set_style_pad_all(dot, 0,                          0);
        lv_obj_remove_flag(dot, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE));
        lv_obj_set_pos(dot, x + DX[j] - 4, y + DY[j] - 4);
        d->dots[j] = dot;
    }
}

static void update_tile_dial(TileDial *d, uint8_t preset) {
    if (!d->arc) return;
    if (preset > 4) preset = 4;
    lv_arc_set_value(d->arc, preset);
    if (preset == 0) {
        lv_label_set_text(d->val_lbl, "-");   // "–" = disconnected
        lv_obj_set_style_text_color(d->val_lbl, lv_color_hex(C_DIM), 0);
    } else {
        char buf[3];
        snprintf(buf, sizeof(buf), "%d", preset);
        lv_label_set_text(d->val_lbl, buf);
        lv_obj_set_style_text_color(d->val_lbl, lv_color_hex(C_ARC_ACCENT), 0);
    }
    // 5 dots: dots 0..preset lit when connected (preset>0), all dark when preset=0
    for (int j = 0; j < 5; j++) {
        if (!d->dots[j]) continue;
        lv_color_t col = (preset > 0 && j <= (int)preset)
            ? lv_color_hex(C_ARC_ACCENT) : lv_color_hex(C_ARC_TRACK);
        lv_obj_set_style_bg_color(d->dots[j], col, 0);
    }
}

// ============================================================
//  LVGL callbacks  (v9 signatures)
// ============================================================

// (P4) Partial mode: each band LVGL finishes goes to the frame buffer by
// DMA2D, and the panel says when it has it (draw_done_cb, from an interrupt).
static void IRAM_ATTR draw_done_cb(void *) {
    if (_disp) lv_display_flush_ready(_disp);
}

static void flush_cb(lv_display_t *disp, const lv_area_t *area, uint8_t *px_map) {
    board_display_draw(area->x1, area->y1, area->x2, area->y2, px_map);
}

// Every finger on the glass has a pointer device of its own, from when it lands until it
// lifts, and so keeps what it holds.  By the chip's number for it, not by its place in the
// chip's list: when the first of two fingers lifts, the second moves up into its place, and
// the stick that was just let go went over to the finger on the zoom.  The camera swung
// towards it at nearly full speed until that one lifted too, and the zoom stopped (found
// 2026-12-25).
struct Finger {
    int8_t  id    = -1;                     // the chip's number, or -1: none
    bool    ready = true;                   // LVGL has been told that the last one lifted
    int16_t x = 0, y = 0;
};
static Finger _fingers[TOUCH_POINTS];

static void fingers_read() {
    TouchPoint p[TOUCH_POINTS];
    const int  n = board_touch_read(p);
    for (Finger &f : _fingers) {
        if (f.id < 0) continue;
        int k = 0;
        while (k < n && p[k].id != f.id) k++;
        if (k < n) { f.x = p[k].x; f.y = p[k].y; }
        else       f.id = -1;
    }
    for (int k = 0; k < n; k++) {
        Finger *to = nullptr;
        for (Finger &f : _fingers) {
            if (f.id == p[k].id) { to = nullptr; break; }               // it has one
            if (!to && f.id < 0 && f.ready) to = &f;
        }
        if (!to) continue;
        to->id = p[k].id;  to->ready = false;
        to->x  = p[k].x;   to->y     = p[k].y;
        // The first few presses go to the log with where they landed, to check the
        // touch's orientation on a new board (TOUCH_MIRROR_XY in board_p4.h).
        static uint8_t shown = 0;
        if (shown < 5) { shown++; Serial.printf("[TOUCH] press at (%d, %d)\n", to->x, to->y); }
    }
}

// The last device reads the chip for all of them: LVGL asks the one made last first.
static void finger_cb(lv_indev_t *dev, lv_indev_data_t *data) {
    Finger &f = _fingers[(intptr_t)lv_indev_get_user_data(dev)];
    if (&f == &_fingers[TOUCH_POINTS - 1]) fingers_read();
    data->state = f.id < 0 ? LV_INDEV_STATE_RELEASED : LV_INDEV_STATE_PRESSED;
    if (f.id < 0) { f.ready = true; return; }
    data->point.x = f.x;
    data->point.y = f.y;
}

// ============================================================
//  USB controller (P4) — what the top bar and tiles need
// ============================================================
// The panel and the 20 Hz tick that reads the controller come later, after
// everything they call: see "USB controller (P4) — panel and tick".

static lv_obj_t *_pad_icon[3]    = {};   // the controller, per top bar: [0]=Home, [1]=Positions, [2]=Config
static lv_obj_t *_pad_num[3]     = {};   // and the camera it drives, beside it
static lv_obj_t *_top_place[3]   = {};   // and where this display is, with more than one location
static lv_obj_t *_tile_pad[5]    = {};   // the same mark, small, on that camera's tile
static lv_obj_t *_det_cam_pad[5] = {};   // and on its CAM tab
static lv_obj_t *_tile_top[5]    = {};   // a Home tile's upper card: tap = this camera for the controller
static void      ev_pad_open(lv_event_t *e);
static void      ev_tile_pad_select(lv_event_t *e);
static void      pad_ui_refresh();

static lv_obj_t *make_pad_mark(lv_obj_t *parent, uint32_t col) {
    lv_obj_t *im = lv_image_create(parent);
    lv_image_set_src(im, &PAD_ICON_SMALL);
    lv_obj_set_style_image_recolor(im, lv_color_hex(col), 0);
    lv_obj_add_flag(im, LV_OBJ_FLAG_HIDDEN);
    return im;
}

// ============================================================
//  On air: which camera is live, and which is next
// ============================================================
// The hub's marks (shared/on_air.h), from the switcher or from OSC.  Red is on air,
// green is on preview: a frame round the camera's tile on Home, round its row on
// Positions, round its own screen, and round its CAM buttons.  While nobody says,
// there are none, and every screen looks as it did before they existed.
//
// Red is the thicker, so the two differ without their colour as well, and both are
// brighter than any red or green the positions and the states are drawn in.  The
// widths are in the panel's pixels, not design units: a frame has to meet the edge of
// the glass exactly.
#define C_AIR_PROGRAM  0xFF1A1A
#define C_AIR_PREVIEW  0x00E05A

static OnAirHeard     _air;                            // the LVGL task's own
static uint8_t        _air_in[ONAIR_MARKS_LEN] = {};   // from loop() (core 0): the bytes
static volatile bool  _air_pending  = false;           // first, then this
static bool           _air_known    = false;           // as the screens show it now
static uint8_t        _air_cam[5]   = {};              // ONAIR_OFF, _PREVIEW or _PROGRAM

// Four bars along the edges, on top of what they go round.  A change draws those
// strips again and not the whole screen, and a finger goes through them.
struct AirFrame { lv_obj_t *bar[4]; int x0, y0, x1, y1; };
static AirFrame _pos_air[5] = {};       // round the rows of Positions
static AirFrame _det_air    = {};       // round a camera's own screen

static int air_width(uint8_t air, int program, int preview) {
    return air == ONAIR_PROGRAM ? program : air == ONAIR_PREVIEW ? preview : 0;
}
static lv_color_t air_color(uint8_t air) {
    return lv_color_hex(air == ONAIR_PROGRAM ? C_AIR_PROGRAM : C_AIR_PREVIEW);
}

// Along the inside of a box in the parent, in design units like everything else.
static void make_air_frame(AirFrame *f, lv_obj_t *parent, int x, int y, int w, int h) {
    f->x0 = ui_sx(x);  f->x1 = ui_sx(x + w);
    f->y0 = ui_sy(y);  f->y1 = ui_sy(y + h);
    for (lv_obj_t *&b : f->bar) {
        b = lv_obj_create(parent);
        lv_obj_remove_style_all(b);
        lv_obj_set_style_bg_opa(b, LV_OPA_COVER, 0);
        lv_obj_remove_flag(b, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE));
        lv_obj_add_flag(b, LV_OBJ_FLAG_HIDDEN);
    }
}

static void set_air_frame(const AirFrame &f, uint8_t air, int program, int preview) {
    if (!f.bar[0]) return;
    const int t = air_width(air, program, preview);
    const int w = f.x1 - f.x0, h = f.y1 - f.y0;
    const int at[4][4] = { { f.x0,     f.y0,     w, t         },
                           { f.x0,     f.y1 - t, w, t         },
                           { f.x0,     f.y0 + t, t, h - 2 * t },
                           { f.x1 - t, f.y0 + t, t, h - 2 * t } };
    for (int k = 0; k < 4; k++) {
        if (!t) { lv_obj_add_flag(f.bar[k], LV_OBJ_FLAG_HIDDEN); continue; }
        (lv_obj_set_pos)(f.bar[k], at[k][0], at[k][1]);        // pixels already: not scaled
        (lv_obj_set_size)(f.bar[k], at[k][2], at[k][3]);
        lv_obj_set_style_bg_color(f.bar[k], air_color(air), 0);
        lv_obj_remove_flag(f.bar[k], LV_OBJ_FLAG_HIDDEN);
    }
}

static void show(lv_obj_t *o, bool on) {
    if (!o || lv_obj_has_flag(o, LV_OBJ_FLAG_HIDDEN) != on) return;      // as it is already
    if (on) lv_obj_remove_flag(o, LV_OBJ_FLAG_HIDDEN);
    else    lv_obj_add_flag(o, LV_OBJ_FLAG_HIDDEN);
}

// Row i's camera on whatever screens there are now: its number; an empty row, nothing.  A
// tile keeps its place, so that taking a camera out moves none of the others.
static void row_show(int i) {
    char name[8];
    snprintf(name, sizeof(name), "CAM %u", _row_cam[i]);
    if (_tile_name[i]) lv_label_set_text(_tile_name[i], name);
    for (lv_obj_t *b : { _det_cam_btns[i], _cfg_cam_btns[i] })
        if (b) lv_label_set_text(lv_obj_get_child(b, 0), name);
    for (lv_obj_t *o : { _tile_top[i], _tile_obj[i], _det_cam_btns[i], _cfg_cam_btns[i] })
        show(o, _row_cam[i] != 0);
}

static lv_obj_t *make_none(lv_obj_t *screen) {
    lv_obj_t *l = make_label(screen, no_cams_text(), &lv_font_montserrat_16, C_DIM);
    lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_align(l, LV_ALIGN_CENTER, 0, 25);
    return l;
}

// Camera i's mark, on whatever screens there are now.
static void air_show(int i) {
    const uint8_t a = _air_cam[i];
    if (_tile_col[i]) {
        lv_obj_set_style_outline_color(_tile_col[i], air_color(a), 0);
        lv_obj_set_style_outline_width(_tile_col[i], air_width(a, 6, 4), 0);
    }
    set_air_frame(_pos_air[i], a, 6, 4);
    if (i == _detail_cam) set_air_frame(_det_air, a, 8, 5);
    for (lv_obj_t *b : { _det_cam_btns[i], _cfg_cam_btns[i] }) {
        if (!b) continue;
        lv_obj_set_style_border_color(b, air_color(a), 0);
        (lv_obj_set_style_border_width)(b, air_width(a, 4, 3), 0);
    }
}

// The border of a tile's lower card: orange while the mount moves, green when it is
// there and still.  Once somebody says which camera is live, red and green mean that
// and nothing else, so this one keeps quiet; the upper card still says MOVING.
static void tile_border_refresh(int i) {
    const uint8_t st     = _cam[i].state;
    const bool    moving = st == STATE_JOGGING || st == STATE_MOVING_TO_POS ||
                           st == STATE_FINDING_LIMITS;
    const bool    quiet  = !_cam[i].connected || _air_known;
    lv_obj_set_style_border_color(_tile_obj[i],
        lv_color_hex(quiet ? C_BORDER : moving ? C_ORANGE : C_GREEN_LIT), 0);
    lv_obj_set_style_border_width(_tile_obj[i], quiet ? 1 : 2, 0);
}

// The LVGL task, every pass: what came in, and what is too old to be shown any more.
static void air_tick() {
    const uint32_t now = millis();
    if (_air_pending) {
        _air_pending = false;
        _air.hear(_air_in, sizeof(_air_in), now);
    }
    for (int i = 0; i < 5; i++) {
        const uint8_t a = _air.of(_row_cam[i], now);
        if (a == _air_cam[i]) continue;
        _air_cam[i] = a;
        air_show(i);
    }
    const bool known = _air.known(now);
    if (known == _air_known) return;
    _air_known = known;
    for (int i = 0; i < 5; i++) tile_border_refresh(i);
}

// ============================================================
// ============================================================
//  Home Zoom, Home Slider, Ref 0/0
// ============================================================
// What a mount is asked for each time it has been switched on, the most used first.  They
// are in Config, and under a camera's own button that is held for half a second: its tile
// on Home, its CAM button on a camera's screen.  The PC app and the web app have the same.
//
// Each says how it stands, in a small line and with its border, in the positions' colours:
// green for done since the mount was switched on, flashing yellow while it goes on, red for
// one that found no end stop.

#define HOME_HOLD_MS  500                    // held for so long, it is no press any more
#define HOME_REF      0xFF                   // in the place of an axis
#define REF_ASKS_MS   8000                   // CLEAR waits for its CONTINUE? as long
#define REF_SENT_MS   600                    // green for a moment, as the crosshair is
#define HOME_POP_W    190
#define HOME_POP_H    242

static const uint8_t     HOME_WHAT[3] = { AXIS_ZOOM, AXIS_SLIDER, HOME_REF };
static const char *const HOME_TEXT[3] = { "Home Zoom", "Home Slider", "Ref 0/0" };

// By camera, not by row.  What the mounts say of it comes in on loop(), which can not wait
// for the screen, and none of it may be lost: so this has a lock of its own.
static Homing       _homing[NUM_MOUNTS];
static portMUX_TYPE _homing_lock = portMUX_INITIALIZER_UNLOCKED;
struct HomingLock {
    HomingLock()  { taskENTER_CRITICAL(&_homing_lock); }
    ~HomingLock() { taskEXIT_CRITICAL(&_homing_lock); }
};
static volatile bool _home_ended[NUM_MOUNTS] = {};     // one has: where are its limits now?

enum LancZoom : uint8_t { LANC_NOT_SAID, LANC_NO, LANC_YES };
static LancZoom _lanc_zoom[NUM_MOUNTS] = {};           // it has no zoom motor, so nothing to home

// How one of them stands.
struct HomeLook {
    bool        there  = false;              // it can be pressed
    uint32_t    border = C_BTN_BORDER_EMPTY;
    uint32_t    bg     = 0;                  // 0: its own
    const char *text   = "";
    const char *say    = "";
    bool operator==(const HomeLook &o) const {
        return there == o.there && border == o.border && bg == o.bg && text == o.text && say == o.say;
    }
};

// The three buttons, twice: the popup's, and those in Config.
struct HomeButtons {
    lv_obj_t *btn[3], *text[3], *say[3];
    lv_obj_t *note;                          // what another 0/0 would do
    uint32_t  bg, fg;
    HomeLook  shown[3];
    uint8_t   cam;                           // whose they are; 0: nobody's yet, or it is off
};
static HomeButtons _pop_home = {}, _cfg_home = {};

static lv_obj_t   *_home_pop    = nullptr;
static lv_obj_t   *_home_name   = nullptr;
static int8_t      _home_row    = -1;        // whose it is; -1: it is closed
static lv_indev_t *_home_closer = nullptr;   // the finger that closed it, until it is down again
static lv_timer_t *_home_timer  = nullptr;
static bool        _home_lit    = true;      // the flash
static lv_obj_t   *_home_estop  = nullptr;   // the E-STOPs of the two screens it opens on
static lv_obj_t   *_det_estop   = nullptr;

enum RefState : uint8_t { REF_REST, REF_ASKS, REF_SENT };
static RefState _ref    = REF_REST;
static uint32_t _ref_ms = 0;

static HomeLook home_look(int i, int k) {
    const uint8_t what = HOME_WHAT[k];
    HomeLook l;
    l.text = HOME_TEXT[k];
    if (!_cam[i].connected) return l;
    l.there = true;
    if (what == HOME_REF) {
        if (_cam[i].flags & FLAG_REF_SET) { l.border = C_BTN_BORDER_AT; l.say = "set"; }
        if (_ref == REF_SENT)   l.bg = C_GREEN;
        if (_ref == REF_ASKS) { l.bg = C_ORANGE; l.text = "Tap again"; l.say = ""; }
        return l;
    }
    if (what == AXIS_SLIDER ? !cam_has_slider(i) : _lanc_zoom[_row_cam[i] - 1] == LANC_YES) {
        l.there = false;
        l.say   = what == AXIS_SLIDER ? "no slider" : "over LANC";
        return l;
    }
    Homed how;
    { HomingLock lock; how = _homing[_row_cam[i] - 1].of(what); }
    switch (how) {
        case HOMED_RUNNING: l.border = _home_lit ? C_BTN_BORDER_TGT : C_BORDER; l.say = "homing...";  break;
        case HOMED_YES:     l.border = C_BTN_BORDER_AT;                         l.say = "homed";      break;
        case HOMED_FAILED:  l.border = C_BTN_BORDER_OCC;                        l.say = "no end stop"; break;
        case HOMED_NOT:     break;
    }
    return l;
}

// How many subjects another 0/0 would leave aimed wrongly.  Without a reference there are
// none: the mount has restarted since this display heard of them.
static int subjects_at_stake(int i) {
    return _cam[i].flags & FLAG_REF_SET ? __builtin_popcount(_subject_mask[i]) : 0;
}

// Row i's, as they stand now.  Every pass, so it touches only what is different.
static void home_show(HomeButtons &set, int i) {
    const uint8_t cam = _cam[i].connected ? _row_cam[i] : 0;
    if (cam != set.cam) {
        set.cam = cam;
        if (cam) {                           // it may have restarted, and nobody noticed
            to_cam(i, CMD_GET_STATE,    nullptr, 0);
            to_cam(i, CMD_GET_SUBJECTS, nullptr, 0);
            if (&set == &_pop_home && _lanc_zoom[cam - 1] == LANC_NOT_SAID)
                to_cam(i, CMD_GET_CONFIG, nullptr, 0);       // Config asks that itself
        }
    }
    for (int k = 0; k < 3; k++) {
        const HomeLook l = home_look(i, k);
        if (l == set.shown[k]) continue;
        set.shown[k] = l;
        if (l.there) lv_obj_remove_state(set.btn[k], LV_STATE_DISABLED);
        else         lv_obj_add_state(set.btn[k], LV_STATE_DISABLED);
        lv_obj_set_style_border_color(set.btn[k], lv_color_hex(l.border), 0);
        lv_obj_set_style_bg_color(set.btn[k], lv_color_hex(l.bg ? l.bg : set.bg), 0);
        lv_obj_set_style_text_color(set.text[k], lv_color_hex(l.bg ? 0xFFFFFF : set.fg), 0);
        lv_label_set_text(set.text[k], l.text);
        lv_label_set_text(set.say[k], l.say);
        show(set.say[k], l.say[0] != 0);
    }
    const bool asks = _ref == REF_ASKS;
    if (lv_obj_has_flag(set.note, LV_OBJ_FLAG_HIDDEN) == asks) {
        const int n = subjects_at_stake(i);
        char buf[160];
        snprintf(buf, sizeof(buf), n == 1
                 ? "It has a subject taught, aimed from the 0/0 it has now. With another 0/0 it will miss it, "
                   "unless it points exactly where it did then."
                 : "It has %d subjects taught, aimed from the 0/0 it has now. With another 0/0 it will miss "
                   "them, unless it points exactly where it did then.", n);
        lv_label_set_text(set.note, buf);
        show(set.note, asks);
        if (&set == &_pop_home) for (int k = 0; k < 2; k++) show(set.btn[k], !asks);   // in their place
    }
}

static void home_press(int i, uint8_t what) {
    const bool sure = _ref == REF_ASKS;
    _ref = REF_REST;
    if (i < 0 || !_cam[i].connected) return;
    if (what != HOME_REF) {
        to_cam(i, CMD_FIND_HOME, &what, 1);              // with the mount's own threshold and speed
        { HomingLock lock; _homing[_row_cam[i] - 1].asked(what, millis()); }
        _home_lit = true;
        lv_timer_reset(_home_timer);
        return;
    }
    // Another 0/0 changes where every subject of the camera is looked for: one tap beside
    // the button that was meant must not do it.
    _ref_ms = millis();
    if (subjects_at_stake(i) && !sure) { _ref = REF_ASKS; return; }
    const uint8_t here = SET_REF_MANUAL;
    to_cam(i, CMD_SET_REF, &here, 1);
    _ref = REF_SENT;
}

static void ev_pop_home(lv_event_t *e) { home_press(_home_row, HOME_WHAT[(intptr_t)lv_event_get_user_data(e)]); }
static void ev_cfg_home(lv_event_t *e) { home_press(_cfg_cam,  HOME_WHAT[(intptr_t)lv_event_get_user_data(e)]); }

static void make_home_buttons(HomeButtons &set, lv_obj_t *parent, const lv_font_t *font, uint32_t bg,
                              lv_event_cb_t cb) {
    set = HomeButtons();
    set.bg = bg;
    set.fg = 0xFFFFFF;
    for (int k = 0; k < 3; k++) {
        lv_obj_t *b = set.btn[k] = lv_button_create(parent);
        lv_obj_set_style_bg_color(b, lv_color_hex(bg), 0);
        lv_obj_set_style_border_color(b, lv_color_hex(set.shown[k].border), 0);
        lv_obj_set_style_border_width(b, C_BTN_BORDER_W, 0);
        lv_obj_set_style_radius(b, 6, 0);
        lv_obj_set_style_pad_all(b, 0, 0);
        lv_obj_set_style_pad_row(b, 0, 0);
        lv_obj_set_flex_flow(b, LV_FLEX_FLOW_COLUMN);
        lv_obj_set_flex_align(b, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
        lv_obj_add_event_cb(b, cb, LV_EVENT_CLICKED, (void *)(intptr_t)k);
        set.text[k] = make_label(b, HOME_TEXT[k], font, 0xFFFFFF);
        set.say[k]  = make_label(b, "", &lv_font_montserrat_10, 0xFFFFFF);
        show(set.say[k], false);
    }
}

static void home_close() {
    if (_home_row < 0) return;
    _home_row = -1;
    _ref      = REF_REST;
    show(_home_pop, false);
}

// For row i, under its button.
static void home_open(int i) {
    lv_area_t a;
    const bool tile = lv_screen_active() == _scr_status;
    lv_obj_get_coords(tile ? _tile_top[i] : _det_cam_btns[i], &a);
    char name[8];
    snprintf(name, sizeof(name), "CAM %u", _row_cam[i]);
    lv_label_set_text(_home_name, name);
    lv_obj_set_style_text_color(_home_name, lv_color_hex(CAM_BTN_TEXT[i]), 0);
    lv_obj_set_style_bg_color(_home_pop, lv_color_hex(CAM_ROW_BG[i]), 0);
    lv_obj_set_style_border_color(_home_pop, lv_color_hex(CAM_BTN_TEXT[i]), 0);
    _pop_home.bg  = CAM_BTN_BG[i];
    _pop_home.fg  = CAM_BTN_TEXT[i];
    _pop_home.cam = 0;                       // it is asked again, each time
    for (HomeLook &l : _pop_home.shown) l = HomeLook();
    const int w = ui_sx(HOME_POP_W), gap = ui_ss(6), right = ui_sx(LCD_WIDTH) - gap - w;
    const int x = (a.x1 + a.x2) / 2 - w / 2, y = (tile ? a.y2 : ui_sy(50)) + gap;
    (lv_obj_set_pos)(_home_pop, x < gap ? gap : x > right ? right : x, y);      // pixels already
    _ref      = REF_REST;
    _home_row = (int8_t)i;
    home_show(_pop_home, i);
    show(_home_pop, true);
}

// A finger on a camera's button for half a second.  Letting go of it is no press then.
static void ev_home_hold(lv_event_t *e) {
    const int   i      = (int)(intptr_t)lv_event_get_user_data(e);
    lv_indev_t *finger = lv_indev_active();
    lv_point_t  p;
    lv_area_t   a;
    lv_indev_get_point(finger, &p);
    lv_obj_get_coords(lv_event_get_target_obj(e), &a);
    const bool off = p.x < a.x1 || p.x > a.x2 || p.y < a.y1 || p.y > a.y2;      // it has slid off
    if (off || !_cam[i].connected) return;
    lv_indev_wait_release(finger);
    home_open(i);
}

static void holds_for_home(lv_obj_t *o, int i) {
    lv_obj_add_event_cb(o, ev_home_hold, LV_EVENT_LONG_PRESSED, (void *)(intptr_t)i);
}

// Every press there is, before what it is on hears of it.  While the popup is open one
// beside it closes it, and does nothing else: what is there moves cameras.  But the E-STOP
// and the other cameras' buttons are there as ever.
static void ev_finger_down(lv_event_t *e) {
    lv_indev_t *finger = lv_indev_active();
    if (_home_closer == finger) _home_closer = nullptr;
    if (_home_row < 0) return;
    bool there = false;
    for (lv_obj_t *o = (lv_obj_t *)lv_event_get_param(e); o; o = lv_obj_get_parent(o)) {
        if (o == _home_pop) return;
        if (o == _home_estop || o == _det_estop) there = true;
        for (int i = 0; i < 5; i++)
            if (i != _home_row && (o == _tile_top[i] || o == _tile_obj[i] || o == _det_cam_btns[i])) there = true;
    }
    home_close();
    _home_closer = finger;
    if (there) return;
    lv_indev_stop_processing(finger);        // what it is on hears nothing
    lv_indev_wait_release(finger);           // nor of its way up again
}

static void build_home_popup() {
    _home_pop = lv_obj_create(lv_layer_top());
    lv_obj_add_flag(_home_pop, LV_OBJ_FLAG_HIDDEN);
    lv_obj_set_size(_home_pop, HOME_POP_W, HOME_POP_H);
    card_style(_home_pop, C_SURF);
    lv_obj_set_style_border_width(_home_pop, 2, 0);
    lv_obj_set_style_pad_all(_home_pop, 10, 0);
    lv_obj_remove_flag(_home_pop, LV_OBJ_FLAG_SCROLLABLE);
    _home_name = make_label(_home_pop, "", &lv_font_montserrat_16, C_TEXT);
    make_home_buttons(_pop_home, _home_pop, &lv_font_montserrat_16, C_SURF2, ev_pop_home);
    static const int Y[3] = { 26, 90, 162 };             // the last apart: it is no homing
    for (int k = 0; k < 3; k++) {
        lv_obj_set_size(_pop_home.btn[k], LV_PCT(100), 56);
        lv_obj_set_pos(_pop_home.btn[k], 0, Y[k]);
    }
    _pop_home.note = make_label(_home_pop, "", &lv_font_montserrat_12, C_TEXT);
    lv_obj_set_width(_pop_home.note, LV_PCT(100));
    lv_obj_set_pos(_pop_home.note, 0, 30);
    lv_obj_add_flag(_pop_home.note, LV_OBJ_FLAG_HIDDEN);
}

// Twice a second: the flash, and those that ended without a word.
static void home_timer_cb(lv_timer_t *) {
    _home_lit = !_home_lit;
    const uint32_t now = millis();
    HomingLock lock;
    for (int i = 0; i < 5; i++)
        if (_cam[i].connected && _cam[i].state == STATE_FINDING_LIMITS) _homing[_row_cam[i] - 1].at_it(now);
    for (int m = 0; m < NUM_MOUNTS; m++)
        if (_homing[m].over(now)) _home_ended[m] = true;
}

// The LVGL task, every pass.
static void home_tick() {
    const uint32_t since = millis() - _ref_ms;
    if ((_ref == REF_ASKS && since >= REF_ASKS_MS) || (_ref == REF_SENT && since >= REF_SENT_MS)) _ref = REF_REST;
    for (int m = 0; m < NUM_MOUNTS; m++) {
        if (!_home_ended[m]) continue;
        _home_ended[m] = false;
        const int i = row_of((uint8_t)(m + 1));
        if (i >= 0 && _cam[i].connected) to_cam(i, CMD_GET_STATE, nullptr, 0);
    }
    if (_home_row >= 0) home_show(_pop_home, _home_row);
    if (_scr_config)    home_show(_cfg_home, _cfg_cam);
}

// ============================================================
//  Shared top bar — forward declarations + build helper
// ============================================================

// Tab navigation callbacks (implemented after ev_send_config below)
static void ev_tab_home      (lv_event_t *e);
static void ev_tab_positions (lv_event_t *e);
static void ev_tab_config    (lv_event_t *e);
// E-STOP callback (implemented in the navigation section)
static void ev_estop         (lv_event_t *e);

// It goes out as the finger comes down, not when it lifts: somebody in a hurry may well
// hold on to it.
static lv_obj_t *make_estop(lv_obj_t *header) {
    lv_obj_t *b = make_button(header, LV_SYMBOL_STOP "  E-STOP", C_RED, nullptr);
    lv_obj_add_event_cb(b, ev_estop, LV_EVENT_PRESSED, nullptr);
    return b;
}

static void top_place_refresh() {
    const char *name = several_places() && !place_gone() ? place_name(_here) : "";
    for (lv_obj_t *l : _top_place) if (l) lv_label_set_text(l, name);
}

// active_tab: 0 = Home, 1 = Positions, 2 = Config
// The 50px header: the controller at the far left, the three screens in the middle,
// E-STOP at the right.
static void build_top_bar(lv_obj_t *screen, int active_tab) {
    lv_obj_t *hdr = lv_obj_create(screen);
    lv_obj_set_size(hdr, LCD_WIDTH, 50);
    lv_obj_set_pos(hdr, 0, 0);
    lv_obj_set_style_bg_color(hdr, lv_color_hex(C_SURF), 0);
    lv_obj_set_style_bg_opa(hdr, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(hdr, 0, 0);
    lv_obj_set_style_radius(hdr, 0, 0);
    lv_obj_set_style_pad_left(hdr,  12, 0);
    lv_obj_set_style_pad_right(hdr, 12, 0);
    lv_obj_set_style_pad_top(hdr,    0, 0);
    lv_obj_set_style_pad_bottom(hdr, 0, 0);
    lv_obj_remove_flag(hdr, LV_OBJ_FLAG_SCROLLABLE);

    // USB controller (P4): a little one at the far left, and beside it the camera it
    // drives.  A tap opens its panel; the whole corner of the bar takes the tap.
    {
        lv_obj_t *pb = lv_button_create(hdr);
        lv_obj_remove_style_all(pb);
        lv_obj_set_size(pb, 84, 50);
        lv_obj_set_pos(pb, -12, 0);                       // over the bar's own padding
        lv_obj_set_style_bg_color(pb, lv_color_hex(0xFFFFFF), LV_STATE_PRESSED);
        lv_obj_set_style_bg_opa(pb, LV_OPA_10, LV_STATE_PRESSED);
        lv_obj_add_event_cb(pb, ev_pad_open, LV_EVENT_CLICKED, nullptr);
        _pad_icon[active_tab] = lv_image_create(pb);
        lv_image_set_src(_pad_icon[active_tab], &PAD_ICON);
        lv_obj_align(_pad_icon[active_tab], LV_ALIGN_LEFT_MID, 12, 0);
        _pad_num[active_tab] = make_label(pb, "", &lv_font_montserrat_14, C_DIM);
        lv_obj_align(_pad_num[active_tab], LV_ALIGN_LEFT_MID, 49, 0);
        pad_ui_refresh();
    }

    // Where this display is, once there is more than one place it could be.
    _top_place[active_tab] = make_label(hdr, "", &lv_font_montserrat_12, C_TEXT);
    lv_label_set_long_mode(_top_place[active_tab], LV_LABEL_LONG_MODE_DOTS);
    lv_obj_set_size(_top_place[active_tab], 144, 16);
    lv_obj_align(_top_place[active_tab], LV_ALIGN_LEFT_MID, 76, 1);
    top_place_refresh();

    // Navigation tabs — centred in the header
    lv_obj_t *tabs = lv_obj_create(hdr);
    lv_obj_set_size(tabs, 330, 38);
    lv_obj_align(tabs, LV_ALIGN_CENTER, 0, 0);
    lv_obj_set_style_bg_opa(tabs, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(tabs, 0, 0);
    lv_obj_set_style_pad_all(tabs, 0, 0);
    lv_obj_set_style_pad_column(tabs, 6, 0);
    lv_obj_set_flex_flow(tabs, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(tabs, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(tabs, LV_OBJ_FLAG_SCROLLABLE);

    // Home tab
    {
        bool active = (active_tab == 0);
        lv_obj_t *btn = make_button(tabs, "Home",
                                    active ? C_ACCENT : C_SURF2,
                                    active ? nullptr : ev_tab_home);
        lv_obj_set_size(btn, 100, 34);
        lv_obj_set_style_text_color(lv_obj_get_child(btn, 0),
                                    lv_color_hex(active ? 0xFFFFFF : C_TEXT), 0);
    }
    // Positions tab
    {
        bool active = (active_tab == 1);
        lv_obj_t *btn = make_button(tabs, "Positions",
                                    active ? C_ACCENT : C_SURF2,
                                    active ? nullptr : ev_tab_positions);
        lv_obj_set_size(btn, 110, 34);
        lv_obj_set_style_text_color(lv_obj_get_child(btn, 0),
                                    lv_color_hex(active ? 0xFFFFFF : C_TEXT), 0);
    }
    // Config tab
    {
        bool active = (active_tab == 2);
        lv_obj_t *btn = make_button(tabs, "Config",
                                    active ? C_ACCENT : C_SURF2,
                                    active ? nullptr : ev_tab_config);
        lv_obj_set_size(btn, 100, 34);
        lv_obj_set_style_text_color(lv_obj_get_child(btn, 0),
                                    lv_color_hex(active ? 0xFFFFFF : C_TEXT), 0);
    }

    // E-STOP — top-right
    lv_obj_t *estop_btn = make_estop(hdr);
    if (active_tab == 0) _home_estop = estop_btn;
    lv_obj_set_size(estop_btn, 150, 34);
    lv_obj_align(estop_btn, LV_ALIGN_RIGHT_MID, 0, 0);
    lv_obj_set_style_text_color(lv_obj_get_child(estop_btn, 0), lv_color_hex(0xFFFFFF), 0);
}

// ============================================================
//  Positions screen — slot / dial refresh
// ============================================================

// Repaint ONE camera's row.  Split out of refresh_positions_slots() so a STATUS
// update can refresh just the camera that changed: the full sweep touches all 50
// buttons (~350 LVGL style calls) and re-renders the whole screen, which is far
// too heavy to run on every incoming STATUS.
// The crosshair's colours are the PC app's FocusButton's: red when the row's
// camera can take an autofocus, grey and untappable when it cannot, and green
// for as long as the PC app flashes it after a tap — which says the command
// LEFT and nothing more: the Blackmagic protocol has no answer.
#define C_FOCUS_READY   0xF44336
#define C_FOCUS_SENT    0x4CAF50
#define C_FOCUS_OFF     0x555555
#define FOCUS_FLASH_MS  400

static void pos_focus_refresh(int i) {
    if (i < 0 || i >= 5) return;
    bool ready = _cam[i].connected && _cam[i].cam_linked;
    lv_color_t c = lv_color_hex(!ready ? C_FOCUS_OFF : _pos_focus_sent[i] ? C_FOCUS_SENT : C_FOCUS_READY);
    // The detail screen's FOCUS wears the same target, for the camera it shows,
    // so a press flashes it green there too.
    if (i == _detail_cam) target_color(_det_focus_part, c);
    if (!_pos_focus[i]) return;
    lv_obj_set_style_arc_color(_pos_focus_part[i][0], c, LV_PART_MAIN);
    for (int k = 1; k < 5; k++) lv_obj_set_style_bg_color(_pos_focus_part[i][k], c, 0);
}

static void pos_focus_flash_end(lv_timer_t *t) {
    int i = (int)(intptr_t)lv_timer_get_user_data(t);
    _pos_focus_sent[i] = false;
    pos_focus_refresh(i);     // a no-op if the screen has gone meanwhile
}

// One instantaneous autofocus on camera i (0-4) — the crosshair's, and the
// detail screen's FOCUS.  False when there is no camera to take it.
//
// The twelve bytes ARE the Blackmagic command and nothing between here and the
// camera reinterprets them — CMD_CAM_CONTROL is a verbatim pipe, which is the
// whole reason a display can drive a camera at all without knowing anything
// about cameras.  Same sequence the PC app and the hub's OSC handler send; see
// the note by CMD_CAM_CONTROL in protocol.h.  If the Positions screen is up,
// the row's crosshair flashes green for it.
static bool cam_autofocus(int i) {
    if (i < 0 || i >= 5 || !_cam[i].connected || !_cam[i].cam_linked) return false;
    static const uint8_t AF[12] = { 0xFF, 0x04, 0x00, 0x00,
                                    0x00, 0x01, 0x01, 0x00,
                                    0x00, 0x00, 0x00, 0x00 };
    to_cam((uint8_t)i, CMD_CAM_CONTROL, AF, sizeof(AF));
    _pos_focus_sent[i] = true;
    pos_focus_refresh(i);
    lv_timer_t *t = lv_timer_create(pos_focus_flash_end, FOCUS_FLASH_MS, (void *)(intptr_t)i);
    lv_timer_set_repeat_count(t, 1);
    return true;
}

static void ev_pos_focus(lv_event_t *e) {
    cam_autofocus((int)(intptr_t)lv_event_get_user_data(e));
}

static void refresh_positions_row(int i) {
    if (!_scr_positions || i < 0 || i >= 5) return;
    pos_focus_refresh(i);
    {
        uint16_t occ = _slots[i].slot_occupied;
        uint16_t at  = _slots[i].slot_at;
        uint8_t  tgt = _slots[i].target_slot;
        uint8_t  st  = _slots[i].state;
        bool     la  = cam_is_look_at(i);
        for (int s = 0; s < 10; s++) {
            if (!_pos_slot_btn[i][s]) continue;
            lv_obj_t *lbl = lv_obj_get_child(_pos_slot_btn[i][s], 0);
            uint16_t bit = (uint16_t)(1u << s);
            uint32_t border_col;

            if (la && s >= 8) {
                // Arrow buttons — border reflects look-at move state.
                int8_t arr = _la_arrow_state[i];
                bool moving = (arr == 0 && s == 8) || (arr == 1 && s == 9);
                bool done   = (arr == 2 && s == 8) || (arr == 3 && s == 9);
                if (moving)
                    border_col = _la_flash_on ? C_BTN_BORDER_TGT : C_BORDER;
                else if (done)
                    border_col = C_BTN_BORDER_AT;    // green  — slider arrived
                else
                    border_col = C_BORDER;            // grey   — idle
                lv_obj_set_style_bg_color(_pos_slot_btn[i][s], lv_color_hex(C_SURF2), 0);
                lv_obj_set_style_bg_color(_pos_slot_btn[i][s], lv_color_hex(C_SURF2), LV_STATE_PRESSED);
                lv_obj_set_style_border_color(_pos_slot_btn[i][s], lv_color_hex(border_col), 0);
                lv_obj_set_style_border_width(_pos_slot_btn[i][s], 2, 0);
                if (lbl) {
                    lv_label_set_text(lbl, (s == 8) ? LV_SYMBOL_LEFT : LV_SYMBOL_RIGHT);
                    lv_obj_set_style_text_color(lbl, lv_color_hex(C_TEXT), 0);
                }
                continue;
            }

            if (la && s < 8) {
                // Subject buttons — green=active subject, red=stored, grey=empty
                if (s == (int)_active_la_subject[i])
                    border_col = C_BTN_BORDER_AT;
                else if (occ & bit)
                    border_col = C_BTN_BORDER_OCC;
                else
                    border_col = C_BTN_BORDER_EMPTY;
                lv_obj_set_style_bg_color(_pos_slot_btn[i][s], lv_color_hex(C_SURF2), 0);
                lv_obj_set_style_bg_color(_pos_slot_btn[i][s], lv_color_hex(C_SURF2), LV_STATE_PRESSED);
                lv_obj_set_style_border_color(_pos_slot_btn[i][s], lv_color_hex(border_col), 0);
                lv_obj_set_style_border_width(_pos_slot_btn[i][s], C_BTN_BORDER_W, 0);
                if (lbl) {
                    char nb[4]; snprintf(nb, sizeof(nb), "%d", s + 1);
                    lv_label_set_text(lbl, nb);
                    lv_obj_set_style_text_font(lbl,  &lv_font_montserrat_12, 0);
                    lv_obj_set_style_text_color(lbl, lv_color_hex(C_DIM), 0);
                }
                continue;
            }

            // Normal position-slot buttons.  The target flashes while the mount
            // travels — same behaviour as the PC app and the web app.
            if (tgt != 0xFF && s == (int)tgt && st == STATE_MOVING_TO_POS)
                border_col = _la_flash_on ? C_BTN_BORDER_TGT : C_BORDER;
            else if ((at & bit) && (occ & bit)) border_col = C_BTN_BORDER_AT;
            else if (occ & bit)                 border_col = C_BTN_BORDER_OCC;
            else                                border_col = C_BTN_BORDER_EMPTY;

            lv_obj_set_style_bg_color(_pos_slot_btn[i][s], lv_color_hex(C_SURF2), 0);
            lv_obj_set_style_bg_color(_pos_slot_btn[i][s], lv_color_hex(C_SURF2), LV_STATE_PRESSED);
            lv_obj_set_style_border_color(_pos_slot_btn[i][s], lv_color_hex(border_col), 0);
            lv_obj_set_style_border_width(_pos_slot_btn[i][s], C_BTN_BORDER_W, 0);
            if (lbl) {
                char nb[4]; snprintf(nb, sizeof(nb), "%d", s + 1);
                lv_label_set_text(lbl, nb);
                lv_obj_set_style_text_font(lbl,  &lv_font_montserrat_12, 0);
                lv_obj_set_style_text_color(lbl, lv_color_hex(C_DIM), 0);
            }
        }
    }
}

static void refresh_positions_slots() {
    if (!_scr_positions) return;
    for (int i = 0; i < 5; i++) refresh_positions_row(i);
}

static void refresh_positions_dials() {
    if (!_scr_positions) return;
    for (int i = 0; i < 5; i++) {
        update_tile_dial(&_pos_pt_dial[i], _cam[i].pt_preset);
        update_tile_dial(&_pos_sl_dial[i],
                         cam_has_slider(i) ? _cam[i].sl_preset : 0);
    }
}

// ============================================================
//  Positions screen — event callbacks
// ============================================================

static void ev_pos_slot_btn(lv_event_t *e) {
    uint32_t ud   = (uint32_t)(uintptr_t)lv_event_get_user_data(e);
    uint8_t  cam  = (uint8_t)((ud >> 8) & 0xFF);
    uint8_t  slot = (uint8_t)(ud & 0xFF);

    // Arrow buttons (slots 8-9) on look-at cameras use pressed/released — ignore click.
    if (cam_is_look_at(cam) && slot >= 8) return;

    // Subject tap (slots 0-7) on look-at cameras: toggle selection, send switch command.
    if (cam_is_look_at(cam) && slot < 8) {
        if (_active_la_subject[cam] == (int8_t)slot) {
            _active_la_subject[cam] = -1;   // deselect
        } else if ((_slots[cam].slot_occupied >> slot) & 1) {
            _active_la_subject[cam] = (int8_t)slot;
            uint8_t sid = slot;
            to_cam(cam, CMD_SWITCH_SUBJECT, &sid, 1);
        }
        refresh_positions_slots();
        return;
    }

    if (!(_slots[cam].slot_occupied & (uint16_t)(1u << slot))) return;
    uint8_t payload[2] = { slot, _cam[cam].pt_preset };
    to_cam(cam, CMD_GOTO_SLOT, payload, 2);
}

// Arrow buttons (slots 8-9) on look-at rows — mirror the detail screen logic.
// user_data = (cam << 8) | slot,  slot 8 = ◄ (dir=0/min),  slot 9 = ► (dir=1/max).

static void ev_pos_arrow_pressed(lv_event_t *e) {
    uint32_t ud   = (uint32_t)(uintptr_t)lv_event_get_user_data(e);
    uint8_t  cam  = (uint8_t)((ud >> 8) & 0xFF);
    uint8_t  slot = (uint8_t)(ud & 0xFF);
    if (!cam_is_look_at(cam)) return;

    int8_t subj = _active_la_subject[cam];
    if (subj < 0) {
        for (int b = 0; b < 8; b++)
            if (_slots[cam].slot_occupied & (1u << b)) { subj = (int8_t)b; break; }
    }
    if (subj < 0) return;

    uint8_t direction  = (slot == 8) ? 0 : 1;
    uint8_t speed_pset = (_cam[cam].sl_preset > 0) ? _cam[cam].sl_preset : 2;
    uint8_t payload[3] = { (uint8_t)subj, direction, speed_pset };
    to_cam(cam, CMD_START_LOOK_AT_MOVE, payload, 3);
}

static void ev_pos_arrow_pressing(lv_event_t *e) {
    uint32_t ud   = (uint32_t)(uintptr_t)lv_event_get_user_data(e);
    uint8_t  cam  = (uint8_t)((ud >> 8) & 0xFF);
    uint8_t  slot = (uint8_t)(ud & 0xFF);
    if (!(_cam[cam].flags & FLAG_HAS_SLIDER)) return;
    if (cam_is_look_at(cam)) return;   // look-at fires once on press, not continuously

    int16_t vel = (slot == 8) ? -500 : 500;
    uint8_t p[8] = {};
    p[4] = (uint8_t)((uint16_t)vel >> 8); p[5] = (uint8_t)vel;
    to_cam(cam, CMD_JOG, p, 8);
}

static void ev_pos_arrow_released(lv_event_t *e) {
    uint32_t ud  = (uint32_t)(uintptr_t)lv_event_get_user_data(e);
    uint8_t  cam = (uint8_t)((ud >> 8) & 0xFF);
    if (!(_cam[cam].flags & FLAG_HAS_SLIDER)) return;
    if (cam_is_look_at(cam)) return;   // look-at moves run to their natural end

    uint8_t p[8] = {};   // all zeros — stop jog
    to_cam(cam, CMD_JOG, p, 8);
}

static void ev_pos_pt_click(lv_event_t *e) {
    uint8_t cam = (uint8_t)(uintptr_t)lv_event_get_user_data(e);
    uint8_t np  = (_cam[cam].pt_preset % 4) + 1;
    uint8_t payload[2] = { GROUP_PAN_TILT, np };
    to_cam(cam, CMD_SET_ACTIVE_PRESET, payload, 2);
    // Do NOT update local state or dials here — wait for STATUS echo from camera
}

static void ev_pos_sl_click(lv_event_t *e) {
    uint8_t cam = (uint8_t)(uintptr_t)lv_event_get_user_data(e);
    if (!cam_has_slider(cam)) return;         // dormant — no slider fitted
    uint8_t np  = (_cam[cam].sl_preset % 4) + 1;
    uint8_t payload[2] = { GROUP_SLIDER_ZOOM, np };
    to_cam(cam, CMD_SET_ACTIVE_PRESET, payload, 2);
    // Do NOT update local state or dials here — wait for STATUS echo from camera
}

// ============================================================
//  Positions screen — build / destroy / navigation
// ============================================================

static void destroy_positions_screen();   // forward declaration
static void build_positions_screen();     // forward declaration
static void destroy_detail_screen();      // forward declaration
static void build_detail_screen();        // forward declaration
// Slot data staged by loop() (core 0) and applied by whichever side next holds
// the LVGL mutex.
//
// hub_ui_update_slots() must never block: a wait there stalls Serial1.read()
// and overflows the UART at 460800.  But it used to take the mutex BEFORE
// recording anything, so a failed take discarded the mount's new state
// outright — not deferred, lost.  The next update that did win the lock was
// then compared against state from before the drop, so the screen converged
// only when one happened to get through.
//
// The detail screen re-renders most and therefore holds the mutex longest,
// which is why its borders lagged ~10 s while the home dots and Positions
// screen — cheaper to repaint, so losing far fewer updates — looked instant.
//
// Payload first, flag last; the mutex acquisition is the barrier.  Same pattern
// as _subject_mask and _mount_table.
struct StagedSlots { uint16_t occ, at; uint8_t tgt, state; };
static StagedSlots    _slots_in[5]    = {};
static volatile bool  _slots_dirty[5] = { false, false, false, false, false };

static void apply_slots_locked(int i);    // forward declaration
static void refresh_detail_slots();       // forward declaration
static void refresh_detail_dials();       // forward declaration

static void ev_goto_positions(lv_event_t *e) {
    _pending_action = NavAction::GOTO_POSITIONS;   // task loop does the work
}

static void ev_positions_back(lv_event_t *e) {
    _pending_action = NavAction::GOTO_STATUS_FROM_POSITIONS;
}

static void destroy_positions_screen() {
    if (!_scr_positions) return;
    lv_obj_delete(_scr_positions);
    _scr_positions = _pos_none = nullptr;
    _pad_icon[1] = _pad_num[1] = _top_place[1] = nullptr;   // deleted above: no dangling writes
    for (int i = 0; i < 5; i++) {
        _pos_air[i] = {};
        for (int s = 0; s < 10; s++) _pos_slot_btn[i][s] = nullptr;
        _pos_pt_dial[i] = {};
        _pos_sl_dial[i] = {};
        _pos_focus[i] = nullptr;
        for (int k = 0; k < 5; k++) _pos_focus_part[i][k] = nullptr;
        _pos_focus_sent[i] = false;
    }
}

static void build_positions_screen() {
    _scr_positions = lv_obj_create(nullptr);
    lv_obj_set_size(_scr_positions, LCD_WIDTH, LCD_HEIGHT);
    lv_obj_set_style_bg_color(_scr_positions, lv_color_hex(C_BG), 0);
    lv_obj_set_style_pad_all(_scr_positions, 0, 0);
    lv_obj_remove_flag(_scr_positions, LV_OBJ_FLAG_SCROLLABLE);

    // ── Shared top bar (Positions tab active) ───────────────────
    build_top_bar(_scr_positions, 1);

    // ── 5 camera rows ────────────────────────────────────────────
    // Header h=50 → remaining 430px split equally: 430/5 = 86px per row, no gaps.
    //
    // Per-row layout (content area = 792px wide, after pad_all=4, moved 3px to the
    // right so the on-air frame along the row's edge stays clear of slot 1):
    //   10 slot buttons and the focus crosshair, eleven cells: w=56, gap=4px
    //   → 656px; x=0..655 — the span the ten buttons had at w=62, so the
    //   dials stay where they were
    //   gap 8px
    //   PT arc 60×60:  x=664
    //   gap 4px
    //   SL arc 60×60:  x=728  → ends x=788 ≤ 792 ✓
    //   content_h = 86-8 = 78px; vertical centre of 60px: (78-60)/2 = 9

    const int NUM_ROWS  = 5;
    const int ROW_H    = (LCD_HEIGHT - 50) / 5;    // keep same height as 5-row layout
    const int ROW_Y0   = 50;
    const int ROW_GAP  = 0;
    const int BTN_W    = 56;    // 62 before the crosshair: six each make its cell
    const int BTN_GAP  = 4;
    const int BTN_H    = 60;
    const int DIAL_SL_X = 664;
    const int DIAL_PT_X = 728;
    const int DIAL_Y    = (ROW_H - 8 - 60) / 2;

    for (int i = 0; i < NUM_ROWS; i++) {
        if (!_row_cam[i]) continue;              // an empty row stays dark
        int row_y = ROW_Y0 + i * ROW_H;

        lv_obj_t *row = lv_obj_create(_scr_positions);
        lv_obj_set_pos(row, 0, row_y);
        lv_obj_set_size(row, LCD_WIDTH, ROW_H);
        lv_obj_set_style_bg_color(row, lv_color_hex(CAM_ROW_BG[i]), 0);
        lv_obj_set_style_bg_opa(row, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(row, 0, 0);
        lv_obj_set_style_radius(row, 0, 0);
        lv_obj_set_style_pad_all(row, 4, 0);
        lv_obj_set_style_pad_left(row, 7, 0);
        lv_obj_set_style_pad_right(row, 1, 0);
        lv_obj_remove_flag(row, LV_OBJ_FLAG_SCROLLABLE);

        // 10 position buttons
        for (int s = 0; s < 10; s++) {
            int bx = s * (BTN_W + BTN_GAP);
            int by = (ROW_H - 8 - BTN_H) / 2;   // 8 = 2×pad_all
            lv_obj_t *btn = lv_button_create(row);
            lv_obj_set_size(btn, BTN_W, BTN_H);
            lv_obj_set_pos(btn, bx, by);
            lv_obj_set_style_bg_color(btn, lv_color_hex(C_SURF2), 0);
            lv_obj_set_style_bg_color(btn, lv_color_hex(C_SURF2), LV_STATE_PRESSED);
            lv_obj_set_style_border_color(btn, lv_color_hex(C_BTN_BORDER_EMPTY), 0);
            lv_obj_set_style_border_width(btn, C_BTN_BORDER_W, 0);
            lv_obj_set_style_radius(btn, 6, 0);
            uint32_t ud = ((uint32_t)i << 8) | (uint32_t)s;
            lv_obj_add_event_cb(btn, ev_pos_slot_btn, LV_EVENT_CLICKED, (void *)(uintptr_t)ud);
            // Arrow pressed/pressing/released only needed on the two arrow slots.
            if (s >= 8) {
                lv_obj_add_event_cb(btn, ev_pos_arrow_pressed,  LV_EVENT_PRESSED,  (void *)(uintptr_t)ud);
                lv_obj_add_event_cb(btn, ev_pos_arrow_pressing, LV_EVENT_PRESSING, (void *)(uintptr_t)ud);
                lv_obj_add_event_cb(btn, ev_pos_arrow_released, LV_EVENT_RELEASED, (void *)(uintptr_t)ud);
            }
            char nb[4];
            snprintf(nb, sizeof(nb), "%d", s + 1);
            lv_obj_t *lbl = lv_label_create(btn);
            lv_label_set_text(lbl, nb);
            lv_obj_set_style_text_font(lbl,  &lv_font_montserrat_12, 0);
            lv_obj_set_style_text_color(lbl, lv_color_hex(C_DIM), 0);
            lv_obj_center(lbl);
            _pos_slot_btn[i][s] = btn;
        }

        // ── The focus crosshair: the eleventh cell ──────────────────
        // The PC app's icon — a ring, and four ticks pointing in from 12, 3,
        // 6 and 9 o'clock to 40% of the way to the centre — drawn bare as the
        // PC app and the web app draw it, with the whole cell to aim at.
        {
            lv_obj_t *cell = make_focus_target(row, 44, 4, _pos_focus_part[i],   // diameter, stroke
                                               ev_pos_focus, (void *)(uintptr_t)i);
            lv_obj_set_size(cell, BTN_W, BTN_H);
            lv_obj_set_pos(cell, 10 * (BTN_W + BTN_GAP), (ROW_H - 8 - BTN_H) / 2);
            _pos_focus[i] = cell;
            pos_focus_refresh(i);
        }

        // SL arc dial (left) — use row background so dial blends in
        build_tile_dial(&_pos_sl_dial[i], row, DIAL_SL_X, DIAL_Y, CAM_ROW_BG[i], false);
        lv_obj_add_flag(_pos_sl_dial[i].arc, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_add_event_cb(_pos_sl_dial[i].arc, ev_pos_sl_click, LV_EVENT_CLICKED,
                            (void *)(uintptr_t)i);

        // PT arc dial (right) — use row background so dial blends in
        build_tile_dial(&_pos_pt_dial[i], row, DIAL_PT_X, DIAL_Y, CAM_ROW_BG[i], false);
        lv_obj_add_flag(_pos_pt_dial[i].arc, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_add_event_cb(_pos_pt_dial[i].arc, ev_pos_pt_click, LV_EVENT_CLICKED,
                            (void *)(uintptr_t)i);

        make_air_frame(&_pos_air[i], _scr_positions, 0, row_y, LCD_WIDTH, ROW_H);
        air_show(i);
    }
    _pos_none = make_none(_scr_positions);

    // Do NOT call lv_obj_update_layout here — this function is called from inside
    // ev_tab_positions, which runs inside lv_timer_handler on the LVGL task.
    // The call stack is already deep (task → timer → touch → event → here), and
    // lv_obj_update_layout adds enough depth to overflow the 32 KB LVGL task stack.
    // LVGL marks all the new objects dirty automatically; the layout pass runs on
    // the next lv_timer_handler tick (~5 ms later) with a flat call stack.
}

// ============================================================
//  Screen lifecycle helpers  (lazy swap — only 2 screens in RAM at once)
// ============================================================

// Forward declarations needed by the lifecycle helpers and event callbacks
static void det_cancel_set();
static void det_cancel_clear();
static void build_config_screen();
static void build_mounts_page();                  // Config's Mounts page, defined with the pairing
static void mounts_page_refresh();
static void mounts_page_show(bool on);
static void mounts_page_gone();
static void ev_send_config(lv_event_t *e);
// Slider angle -/0/+.  Half a degree a tap, clamped to the range the wire
// format carries (int16 tenths, but +/-90 is the only meaningful span for a
// rail).  These only move the local value; ev_send_config puts it on the wire.
static void _cfg_tilt_show();
static void ev_cfg_tilt_minus(lv_event_t *e);
static void ev_cfg_tilt_zero(lv_event_t *e);
static void ev_cfg_tilt_plus(lv_event_t *e);  // save current camera config to mount EEPROM
static void build_detail_screen();
static void refresh_detail_slots();
static void refresh_detail_dials();

// Destroy the detail screen and clear all its widget handles.
// Safe to call even if the screen has never been built (_scr_detail == nullptr).
static void destroy_detail_screen() {
    if (!_scr_detail) return;
    // Abort any in-progress subject calibration before tearing the screen down.
    if (_calib_state != 0)
        to_cam(_detail_cam, CMD_ADD_SUBJECT_ABORT, nullptr, 0);
    _calib_state = 0;
    _calib_slot  = 0xFF;
    det_cancel_set();
    det_cancel_clear();              // kills _clear_timer, resets _det_clear_confirm
    det_run_msg_cancel();            // its timer would write to a deleted label
    det_run_press_cancel();          // and so would a hold's
    lv_obj_delete(_scr_detail);
    _scr_detail    = nullptr;
    _det_hdr       = nullptr;
    for (int i = 0; i < 5; i++) _det_cam_btns[i] = _det_cam_pad[i] = nullptr;
    _det_air       = {};
    _det_estop     = nullptr;
    for (int s = 0; s < 10; s++) _det_pos_btn[s] = nullptr;
    _det_set_btn   = nullptr;
    _det_set_lbl   = nullptr;
    _det_clear_btn = nullptr;
    _det_clear_lbl = nullptr;
    _det_run_btn   = nullptr;
    _det_run_lbl   = nullptr;
    // FOCUS too: it used to be left pointing at the deleted screen, and a
    // camera pairing or dropping while the Config screen was up wrote to it.
    _det_focus_btn = nullptr;
    for (int k = 0; k < 5; k++) _det_focus_part[k] = nullptr;
    _det_pt_dial   = {};
    _det_sl_dial   = {};
    _hsl_sl        = {};
    _hsl_zoom      = {};
    _joy_pt        = {};
}

// Destroy the config screen and clear its handles.
static void destroy_config_screen() {
    if (!_scr_config) return;
    lv_obj_delete(_scr_config);
    _scr_config    = nullptr;
    _pad_icon[2] = _pad_num[2] = _top_place[2] = nullptr;   // deleted above: no dangling writes
    _cfg_btn_mounts  = nullptr;
    _cfg_left        = nullptr;
    _cfg_right       = nullptr;
    _cfg_btn_apply   = nullptr;
    _cfg_known       = false;
    _cfg_touched     = false;
    mounts_page_gone();
    _cfg_sw_paninv   = nullptr;
    _cfg_sw_slinv    = nullptr;
    _cfg_sw_zminv    = nullptr;
    _cfg_sw_lanczm   = nullptr;
    _cfg_sw_hassl    = nullptr;
    _cfg_sw_lookAt   = nullptr;
    _cfg_lbl_tilt    = nullptr;
    _cfg_tilt_known  = false;
    _cfg_home        = {};
    for (int i = 0; i < 5; i++) _cfg_cam_btns[i] = nullptr;
    for (int g = 0; g < 2; g++)
        for (int p = 0; p < 4; p++) _cfg_sliders[g][p] = nullptr;
}

// ============================================================
//  Event callbacks
// ============================================================

// CONFIG button on status header: swap detail out, config in.
static void ev_goto_config(lv_event_t *e)    { _pending_action = NavAction::GOTO_CONFIG; }

// Back button on config screen.
static void ev_goto_status(lv_event_t *e)    { _pending_action = NavAction::GOTO_STATUS_FROM_CONFIG; }

static void ev_estop(lv_event_t *e) {
    if (!_send_cb) return;
    _send_cb(MOUNT_BROADCAST, CMD_E_STOP, nullptr, 0);
}

// ── Tab navigation callbacks (implementations) ────────────────────────────
static void ev_tab_home     (lv_event_t *e)  { _pending_action = NavAction::GOTO_STATUS_FROM_POSITIONS; }
static void ev_tab_positions(lv_event_t *e)  { _pending_action = NavAction::GOTO_POSITIONS; }
static void ev_tab_config   (lv_event_t *e)  { _pending_action = NavAction::GOTO_CONFIG; }

// Leaving a camera's settings saves what was changed there, and only that.  Mounts is
// part of this screen, so people come here without touching a camera's settings, and a
// mount they did not mean must not be sent anything; least of all before it has said
// what its settings are, when the screen has nothing of its own to send.
static void cfg_save_changes() {
    if (_cfg_known && _cfg_touched) ev_send_config(nullptr);
    _cfg_touched = false;
}

static void cfg_ask() {
    _cfg_asked_ms = millis();
    to_cam(_cfg_cam, CMD_GET_CONFIG, nullptr, 0);
}

// The camera's settings are not known yet: no numbers, and no Apply.
static void cfg_show_unknown() {
    _cfg_known = _cfg_touched = false;
    for (int g = 0; g < 2; g++)
        for (int p = 0; p < 4; p++) {
            lv_obj_t *s = _cfg_sliders[g][p];
            if (!s) continue;
            lv_slider_set_value(s, lv_slider_get_min_value(s), LV_ANIM_OFF);
            lv_label_set_text(lv_obj_get_child(lv_obj_get_parent(s), 2), "--");
        }
    if (_cfg_btn_apply) lv_obj_add_state(_cfg_btn_apply, LV_STATE_DISABLED);
}

// A camera's settings, or the page about all the mounts, and its button lit.
static void cfg_show_page(bool mounts) {
    _cfg_on_mounts = mounts;
    _ref = REF_REST;                             // it asked about another camera
    for (lv_obj_t *col : { _cfg_left, _cfg_right }) {
        if (mounts) lv_obj_add_flag(col, LV_OBJ_FLAG_HIDDEN);
        else        lv_obj_remove_flag(col, LV_OBJ_FLAG_HIDDEN);
    }
    mounts_page_show(mounts);
    for (int i = 0; i < 6; i++) {
        lv_obj_t *b  = i < 5 ? _cfg_cam_btns[i] : _cfg_btn_mounts;
        bool      on = i < 5 ? !mounts && i == _cfg_cam : mounts;
        for (lv_style_selector_t st : { (lv_style_selector_t)0, (lv_style_selector_t)LV_STATE_PRESSED })
            lv_obj_set_style_bg_color(b, lv_color_hex(on ? C_ACCENT : C_SURF2), st);
    }
}

static void ev_cfg_mounts(lv_event_t *) {
    if (_cfg_on_mounts) return;
    cfg_save_changes();
    cfg_show_page(true);
    disp_send_raw(DISP_MSG_GET_MOUNT_TABLE, nullptr, 0);   // a fresh copy
}

static void cfg_next_cam(uint8_t idx);

static void ev_cfg_cam_select(lv_event_t *e) {
    uint8_t idx = (uint8_t)(uintptr_t)lv_event_get_user_data(e);
    if (idx == _cfg_cam) {                       // the same one: back from Mounts, or nothing
        if (_cfg_on_mounts) cfg_show_page(false);
        return;
    }
    // Save what was changed on the current camera before switching.
    // Sliders still reflect that camera so ev_send_config reads correctly.
    cfg_save_changes();
    cfg_next_cam(idx);
    cfg_show_page(false);
    cfg_ask();
}

// The settings on the screen are camera idx's from now on: none of the last one's are
// left to be seen, or sent.
static void cfg_next_cam(uint8_t idx) {
    _cfg_cam = idx;
    cfg_show_unknown();
    // Request live config from mount — hub_ui_update_config() will populate fields
    // when the reply arrives.  Pre-fill orientation from cached flags as a fallback.
    _cfg_pan_inv    = (_cam[idx].flags >> 0) & 1;
    _cfg_slider_inv = (_cam[idx].flags >> 1) & 1;
    _cfg_has_slider = (_cam[idx].flags & FLAG_HAS_SLIDER) != 0;
    // zoom_invert / lanc_zoom are not in STATUS flags — clear now, CONFIG_REPORT fills them.
    _cfg_zoom_inv   = false;
    if (_cfg_pan_inv)    lv_obj_add_state(_cfg_sw_paninv, LV_STATE_CHECKED);
    else                 lv_obj_clear_state(_cfg_sw_paninv, LV_STATE_CHECKED);
    if (_cfg_slider_inv) lv_obj_add_state(_cfg_sw_slinv, LV_STATE_CHECKED);
    else                 lv_obj_clear_state(_cfg_sw_slinv, LV_STATE_CHECKED);
    lv_obj_clear_state(_cfg_sw_zminv,  LV_STATE_CHECKED);  // updated by CONFIG_REPORT
    lv_obj_clear_state(_cfg_sw_lanczm, LV_STATE_CHECKED);  // updated by CONFIG_REPORT
    if (_cfg_has_slider) lv_obj_add_state(_cfg_sw_hassl, LV_STATE_CHECKED);
    else                 lv_obj_clear_state(_cfg_sw_hassl, LV_STATE_CHECKED);
    if ((_cam[idx].flags & FLAG_LOOK_AT_MODE)) lv_obj_add_state(_cfg_sw_lookAt, LV_STATE_CHECKED);
    else lv_obj_clear_state(_cfg_sw_lookAt, LV_STATE_CHECKED);
    // The new camera's angle is unknown until its CONFIG_REPORT lands, and the
    // one on screen belongs to the camera we just left.
    _cfg_tilt_known = false;
    _cfg_tilt_show();
}

static void _cfg_tilt_show() {
    if (!_cfg_lbl_tilt) return;
    if (!_cfg_tilt_known) { lv_label_set_text(_cfg_lbl_tilt, "--"); return; }
    int t10 = (int)lroundf(_cfg_slider_tilt * 10.0f);
    lv_label_set_text_fmt(_cfg_lbl_tilt, "%s%d.%d\u00B0",
                          t10 < 0 ? "-" : "", abs(t10) / 10, abs(t10) % 10);
}

static void _cfg_tilt_nudge(float delta) {
    // Editing it is also learning it: for a mount too old to report its angle
    // it starts from level rather than refusing to move.
    _cfg_tilt_known  = true;
    _cfg_touched     = true;
    _cfg_slider_tilt += delta;
    if (_cfg_slider_tilt >  90.0f) _cfg_slider_tilt =  90.0f;
    if (_cfg_slider_tilt < -90.0f) _cfg_slider_tilt = -90.0f;
    _cfg_tilt_show();
}

static void ev_cfg_tilt_minus(lv_event_t *e) { (void)e; _cfg_tilt_nudge(-0.5f); }
static void ev_cfg_tilt_plus (lv_event_t *e) { (void)e; _cfg_tilt_nudge( 0.5f); }
static void ev_cfg_tilt_zero (lv_event_t *e) {
    (void)e;
    _cfg_tilt_known  = true;
    _cfg_touched     = true;
    _cfg_slider_tilt = 0.0f;
    _cfg_tilt_show();
}

static void ev_send_config(lv_event_t *e) {
    if (!_cfg_known) return;
    uint8_t ori = 0;
    if (lv_obj_has_state(_cfg_sw_paninv, LV_STATE_CHECKED)) ori |= 0x01;
    if (lv_obj_has_state(_cfg_sw_slinv,  LV_STATE_CHECKED)) ori |= 0x02;
    if (lv_obj_has_state(_cfg_sw_hassl,  LV_STATE_CHECKED)) ori |= 0x04;
    if (lv_obj_has_state(_cfg_sw_zminv,  LV_STATE_CHECKED)) ori |= 0x08;
    if (lv_obj_has_state(_cfg_sw_lanczm, LV_STATE_CHECKED)) ori |= 0x10;
    if (lv_obj_has_state(_cfg_sw_lookAt, LV_STATE_CHECKED)) ori |= 0x40;
    // Flags plus the slider angle, as int16 tenths — but ONLY once a
    // CONFIG_REPORT has told us what the angle is.  Before that, send the flags
    // alone: the mount reads a short packet as "tilt unchanged", so pressing
    // Apply on a screen that has not yet heard from the mount cannot level a
    // rail it never knew was tilted.
    if (_cfg_tilt_known) {
        int16_t t10 = (int16_t)lroundf(_cfg_slider_tilt * 10.0f);
        uint8_t p3[3] = { ori,
                          (uint8_t)((uint16_t)t10 >> 8),
                          (uint8_t)((uint16_t)t10 & 0xFF) };
        to_cam(_cfg_cam, CMD_SET_ORIENTATION, p3, 3);
    } else {
        to_cam(_cfg_cam, CMD_SET_ORIENTATION, &ori, 1);
    }

    for (uint8_t grp = 0; grp < 2; grp++) {
        for (uint8_t pr = 0; pr < 4; pr++) {
            int32_t spd = lv_slider_get_value(_cfg_sliders[grp][pr]);
            // Use the acceleration cached from the last CONFIG_REPORT so we
            // never overwrite carefully-tuned accel values with spd × 10.
            // Scale proportionally if the user moved the speed slider.
            int32_t old_spd = _cfg_speeds[grp][pr];
            int32_t acc = _cfg_accels[grp][pr];
            if (old_spd > 0 && spd != old_spd) {
                // Keep the same speed/accel ratio — scale accel with speed change.
                acc = (int32_t)((float)acc * (float)spd / (float)old_spd);
                if (acc < 1) acc = 1;
            }
            uint8_t payload[10];
            payload[0] = grp;
            payload[1] = pr + 1;
            payload[2] = (spd >> 24) & 0xFF;
            payload[3] = (spd >> 16) & 0xFF;
            payload[4] = (spd >>  8) & 0xFF;
            payload[5] =  spd & 0xFF;
            payload[6] = (acc >> 24) & 0xFF;
            payload[7] = (acc >> 16) & 0xFF;
            payload[8] = (acc >>  8) & 0xFF;
            payload[9] =  acc & 0xFF;
            to_cam(_cfg_cam, CMD_SET_SPEED_PRESET, payload, 10);
        }
    }
}

// ============================================================
//  Detail screen — jog helpers
// ============================================================

static void flush_jog() {
    uint8_t p[8];
    p[0] = (uint8_t)((uint16_t)_jog_pan  >> 8); p[1] = (uint8_t)_jog_pan;
    p[2] = (uint8_t)((uint16_t)_jog_tilt >> 8); p[3] = (uint8_t)_jog_tilt;
    p[4] = (uint8_t)((uint16_t)_jog_sl   >> 8); p[5] = (uint8_t)_jog_sl;
    p[6] = (uint8_t)((uint16_t)_jog_zoom >> 8); p[7] = (uint8_t)_jog_zoom;
    to_cam(_detail_cam, CMD_JOG, p, 8);

    // In look-at mode, any physical axis movement deselects the active subject
    // immediately so the display doesn't wait for a Teensy round-trip.
    if (cam_is_look_at(_detail_cam) &&
            (_jog_pan != 0 || _jog_tilt != 0 || _jog_sl != 0)) {
        if (_active_la_subject[_detail_cam] != -1) {
            _active_la_subject[_detail_cam] = -1;
            refresh_detail_slots();
            if (_scr_positions) refresh_positions_slots();
        }
    }
}

static void det_cancel_set() {
    _det_set_pending = false;
    det_btn_look(_det_set_btn, DET_LOOK_SET);
    det_btn_icon(_det_set_btn, LV_SYMBOL_SAVE);
    if (_det_set_lbl) lv_label_set_text(_det_set_lbl, "SET");
}

static void det_cancel_clear() {
    if (_clear_timer) { lv_timer_delete(_clear_timer); _clear_timer = nullptr; }
    _det_clear_confirm = false;
    _det_clear_mask    = 0;
    if (_det_clear_lbl) lv_label_set_text(_det_clear_lbl, "CLEAR");
    det_btn_look(_det_clear_btn, DET_LOOK_QUIET);
    det_btn_icon(_det_clear_btn, LV_SYMBOL_TRASH);
    // Restore SET button from CANCEL back to its normal state
    if (_det_set_lbl) lv_label_set_text(_det_set_lbl, "SET");
    det_btn_look(_det_set_btn, DET_LOOK_SET);
    det_btn_icon(_det_set_btn, LV_SYMBOL_SAVE);
    refresh_detail_slots();
}

// Update SET button colour/label to reflect the current calibration sub-state.
// Call while holding _lvgl_mux or from within the LVGL task.
static void det_update_calib_ui() {
    if (!_det_set_btn || !_det_set_lbl) return;
    switch (_calib_state) {
        case 1:   // moving to A (rare — slider already at home when calibration starts)
            lv_label_set_text(_det_set_lbl, "MOVING...");
            det_btn_look(_det_set_btn, DET_LOOK_ARMED);
            det_btn_icon(_det_set_btn, nullptr);
            break;
        case 3:   // slider moving to B — press SET when it stops
            lv_label_set_text(_det_set_lbl, "MOVING...");
            det_btn_look(_det_set_btn, DET_LOOK_ARMED);
            det_btn_icon(_det_set_btn, nullptr);
            break;
        case 2:   // arrived at A — user aims and presses SET
        case 4:   // arrived at B — user aims and presses SET
            lv_label_set_text(_det_set_lbl, "SET");
            det_btn_look(_det_set_btn, DET_LOOK_READY);
            det_btn_icon(_det_set_btn, LV_SYMBOL_SAVE);
            break;
        default:  // idle — the normal SET button
            lv_label_set_text(_det_set_lbl, "SET");
            det_btn_look(_det_set_btn, DET_LOOK_SET);
            det_btn_icon(_det_set_btn, LV_SYMBOL_SAVE);
            break;
    }
}

// Reset calibration state and restore the detail-screen UI to idle.
static void det_reset_calib() {
    _calib_state     = 0;
    _calib_slot      = 0xFF;
    _det_set_pending = false;
    det_update_calib_ui();
    refresh_detail_slots();
}

static void refresh_detail_slots() {
    if (!_scr_detail) return;
    int  i = _detail_cam;
    uint16_t occ = _slots[i].slot_occupied;
    uint16_t at  = _slots[i].slot_at;
    uint8_t  tgt = _slots[i].target_slot;
    uint8_t  st  = _slots[i].state;
    for (int s = 0; s < 10; s++) {
        if (!_det_pos_btn[s]) continue;
        uint16_t bit = (uint16_t)(1u << s);

        // In clear-select mode, slots toggled into the clear mask get an orange fill.
        bool pending_clear = _det_clear_confirm && (_det_clear_mask & bit);
        uint32_t bg_col = pending_clear ? C_ORANGE : C_SURF2;

        uint32_t border_col;
        if (tgt != 0xFF && s == (int)tgt && st == STATE_MOVING_TO_POS) {
            // Follow the flash phase, not a solid colour: this runs on every
            // STATUS (~10 Hz), so painting solid yellow here overrode the flash
            // timer's grey phase — the border sat yellow ~90% of the time.
            border_col = _la_flash_on ? C_BTN_BORDER_TGT : C_BORDER;
        } else if (cam_is_look_at(i) && s < 8) {
            // Look-at mode: slots 0-7 are subjects — green=active subject, red=stored.
            if (s == (int)_active_la_subject[i])
                border_col = C_BTN_BORDER_AT;    // green — camera targeting this subject
            else if (occ & bit)
                border_col = C_BTN_BORDER_OCC;   // red — subject stored, not targeting
            else
                border_col = C_BTN_BORDER_EMPTY; // grey — no subject
        } else if ((at & bit) && (occ & bit)) {
            border_col = C_BTN_BORDER_AT;    // green  — at this slot
        } else if (occ & bit) {
            border_col = C_BTN_BORDER_OCC;   // red    — stored
        } else {
            border_col = C_BTN_BORDER_EMPTY;  // grey   — empty
        }

        lv_obj_set_style_bg_color(_det_pos_btn[s], lv_color_hex(bg_col), 0);
        lv_obj_set_style_bg_color(_det_pos_btn[s], lv_color_hex(bg_col), LV_STATE_PRESSED);
        lv_obj_set_style_border_color(_det_pos_btn[s], lv_color_hex(border_col), 0);
        lv_obj_set_style_border_width(_det_pos_btn[s], C_BTN_BORDER_W, 0);
    }

    // Slots 8-9: ◄/► arrows in look-at mode, numeric "9"/"10" otherwise.
    // The border loop above handles border colour for all slots; this block
    // only needs to manage the label text and font.
    if (cam_is_look_at(i)) {
        for (int s = 8; s <= 9; s++) {
            if (!_det_pos_btn[s]) continue;
            lv_obj_t *lbl = lv_obj_get_child(_det_pos_btn[s], 0);
            if (lbl) {
                lv_label_set_text(lbl, (s == 8) ? LV_SYMBOL_LEFT : LV_SYMBOL_RIGHT);
                lv_obj_set_style_text_color(lbl, lv_color_hex(C_TEXT), 0);
            }
            lv_obj_set_style_bg_color(_det_pos_btn[s], lv_color_hex(C_SURF2), 0);
            lv_obj_set_style_bg_color(_det_pos_btn[s], lv_color_hex(C_SURF2), LV_STATE_PRESSED);
            // Apply look-at arrow state: yellow=moving, green=arrived, grey=idle.
            int8_t arr = _la_arrow_state[i];
            bool arr_moving = (arr == 0 && s == 8) || (arr == 1 && s == 9);
            bool arr_done   = (arr == 2 && s == 8) || (arr == 3 && s == 9);
            uint32_t arr_bc = arr_moving ? (_la_flash_on ? C_BTN_BORDER_TGT : C_BORDER) :
                              arr_done   ? C_BTN_BORDER_AT  : C_BORDER;
            lv_obj_set_style_border_color(_det_pos_btn[s], lv_color_hex(arr_bc), 0);
            lv_obj_set_style_border_width(_det_pos_btn[s], 2, 0);
        }
        // Highlight the subject slot currently being calibrated (yellow border).
        if (_calib_slot < 8 && _calib_state > 0 && _det_pos_btn[_calib_slot]) {
            lv_obj_set_style_border_color(_det_pos_btn[_calib_slot],
                                          lv_color_hex(C_BTN_BORDER_TGT), 0);
            lv_obj_set_style_border_width(_det_pos_btn[_calib_slot], 4, 0);
        }
    } else {
        // Not in look-at mode — restore slots 8/9 to numeric labels.
        // Use montserrat_16 / C_TEXT to match how all 10 buttons are created.
        for (int s = 8; s <= 9; s++) {
            if (!_det_pos_btn[s]) continue;
            lv_obj_t *lbl = lv_obj_get_child(_det_pos_btn[s], 0);
            if (lbl) {
                char nb[4]; snprintf(nb, sizeof(nb), "%d", s + 1);
                lv_label_set_text(lbl, nb);
                lv_obj_set_style_text_font(lbl,  &lv_font_montserrat_16, 0);
                lv_obj_set_style_text_color(lbl, lv_color_hex(C_TEXT), 0);
            }
        }
    }
}

static void refresh_detail_dials() {
    if (!_scr_detail) return;
    int i = _detail_cam;
    update_tile_dial(&_det_pt_dial, _cam[i].pt_preset);
    update_tile_dial(&_det_sl_dial, cam_has_slider(i) ? _cam[i].sl_preset : 0);
}

// ============================================================
//  Detail screen — joystick event callbacks
// ============================================================

static void joy_update(Joystick *joy, bool is_pt) {
    lv_indev_t *indev = lv_indev_get_act();
    if (!indev) return;
    lv_point_t p;
    lv_indev_get_point(indev, &p);

    lv_area_t area;
    lv_obj_get_coords(joy->bg, &area);
    int32_t cx = (area.x1 + area.x2) / 2;
    int32_t cy = (area.y1 + area.y2) / 2;
    // (P4) The touch point and the widget's coordinates are panel pixels; the
    // joystick's sizes below are design units.  Back to design units here,
    // so the arithmetic below stays in design units.
    int32_t dx = ui_ux(p.x - cx);
    int32_t dy = ui_uy(p.y - cy);

    // Clamp to inner radius (leaves thumb centred when at boundary)
    const int32_t r = JOY_SIZE / 2 - JOY_THUMB_SIZE / 2;
    float dist = sqrtf((float)(dx * dx + dy * dy));
    if (dist > (float)r) {
        float sc = (float)r / dist;
        dx = (int32_t)((float)dx * sc);
        dy = (int32_t)((float)dy * sc);
    }

    lv_obj_set_pos(joy->thumb,
                   JOY_SIZE / 2 + dx - JOY_THUMB_SIZE / 2,
                   JOY_SIZE / 2 + dy - JOY_THUMB_SIZE / 2);

    int16_t jx = (int16_t)((float)dx * 1000.0f / (float)r);
    int16_t jy = (int16_t)((float)dy * 1000.0f / (float)r);
    if (abs(dx) < JOY_DEAD_ZONE) jx = 0;
    if (abs(dy) < JOY_DEAD_ZONE) jy = 0;

    // Circular-to-square: at 45° full deflection both axes reach ±1000
    if (jx != 0 || jy != 0) {
        float mag  = sqrtf((float)jx * (float)jx + (float)jy * (float)jy);
        float maxC = (float)(abs(jx) > abs(jy) ? abs(jx) : abs(jy));
        jx = (int16_t)((float)jx / maxC * mag);
        jy = (int16_t)((float)jy / maxC * mag);
    }

    if (is_pt) { _jog_pan = jx; _jog_tilt = -jy; }  // negate: screen-up = negative dy, but tilt-up should be positive
    else        { _jog_sl  = jx; _jog_zoom =  jy; }
    flush_jog();
}

static void joy_reset(Joystick *joy, bool is_pt) {
    lv_obj_set_pos(joy->thumb,
                   JOY_SIZE / 2 - JOY_THUMB_SIZE / 2,
                   JOY_SIZE / 2 - JOY_THUMB_SIZE / 2);
    if (is_pt) { _jog_pan = 0; _jog_tilt = 0; }
    flush_jog();
}

// ---- Horizontal slider helpers ----

static void hsl_update(HSlider *hsl, int16_t *jog_val) {
    lv_indev_t *indev = lv_indev_get_act();
    if (!indev) return;
    lv_point_t p;
    lv_indev_get_point(indev, &p);

    lv_area_t area;
    lv_obj_get_coords(hsl->bg, &area);

    const int32_t r = (HSL_W - HSL_THUMB_W) / 2;   // max deflection in px
    int32_t dx = ui_ux(p.x - (area.x1 + area.x2) / 2);   // (P4) design units, as in joy_update()
    if (dx > r) dx = r;
    if (dx < -r) dx = -r;

    lv_obj_set_pos(hsl->thumb,
                   HSL_W / 2 + dx - HSL_THUMB_W / 2,
                   (HSL_H - HSL_THUMB_H) / 2);

    if (abs(dx) < JOY_DEAD_ZONE) *jog_val = 0;
    else *jog_val = (int16_t)((float)dx * 1000.0f / (float)r);
    flush_jog();
}

static void hsl_reset(HSlider *hsl, int16_t *jog_val) {
    lv_obj_set_pos(hsl->thumb,
                   (HSL_W - HSL_THUMB_W) / 2,
                   (HSL_H - HSL_THUMB_H) / 2);
    *jog_val = 0;
    flush_jog();
}

static void ev_hsl_sl_pressing  (lv_event_t *e) { hsl_update(&_hsl_sl,   &_jog_sl);   }
static void ev_hsl_sl_release   (lv_event_t *e) { hsl_reset (&_hsl_sl,   &_jog_sl);   }
static void ev_hsl_zoom_pressing(lv_event_t *e) { hsl_update(&_hsl_zoom, &_jog_zoom); }
static void ev_hsl_zoom_release (lv_event_t *e) { hsl_reset (&_hsl_zoom, &_jog_zoom); }

static void ev_joy_pt_pressing(lv_event_t *e) { joy_update(&_joy_pt, true); }
static void ev_joy_pt_release (lv_event_t *e) { joy_reset (&_joy_pt, true); }

// ============================================================
//  Detail screen — button event callbacks
// ============================================================

// Shared helper — update the detail screen to show camera `idx`.
// Assumes _calib_state has already been cleaned up by the caller if necessary.
static void det_switch_cam(uint8_t idx) {
    _detail_cam   = idx;
    _det_sel_slot = 0xFF;
    det_cancel_set();
    det_cancel_clear();

    // Screen and dial background colours follow the active camera.
    lv_obj_set_style_bg_color(_scr_detail,      lv_color_hex(C_CAM_BG[idx]), 0);
    lv_obj_set_style_bg_color(_det_hdr,          lv_color_hex(C_SURF),        0);
    lv_obj_set_style_bg_color(_det_sl_dial.arc,  lv_color_hex(C_CAM_BG[idx]), 0);
    lv_obj_set_style_bg_color(_det_pt_dial.arc,  lv_color_hex(C_CAM_BG[idx]), 0);

    _detail_refresh_focus();   // the new camera may not have one paired
    det_run_msg_cancel();      // a refusal on RUN was about the last camera
    det_run_press_cancel();    // and so was a press on it
    det_refresh_run();         // and RUN shows this one's run

    // Highlight active camera button; reset all others.
    for (int i = 0; i < 5; i++) {
        if (!_det_cam_btns[i]) continue;
        bool active = (i == (int)idx);
        lv_obj_set_style_bg_color(_det_cam_btns[i],
            lv_color_hex(active ? CAM_BTN_BG[idx]   : C_SURF2), 0);
        lv_obj_set_style_bg_color(_det_cam_btns[i],
            lv_color_hex(active ? CAM_BTN_BG[idx]   : C_SURF2), LV_STATE_PRESSED);
        lv_obj_set_style_text_color(lv_obj_get_child(_det_cam_btns[i], 0),
            lv_color_hex(active ? CAM_BTN_TEXT[idx] : C_TEXT), 0);
    }
    air_show(idx);             // the frame round the screen is this camera's now

    refresh_detail_slots();
    refresh_detail_dials();

    // Request fresh subject list when entering a look-at camera.
    if (cam_is_look_at(idx))
        to_cam(idx, CMD_GET_SUBJECTS, nullptr, 0);
}

// Camera selector button in the detail header — switches to another camera directly.
static void ev_det_cam_select(lv_event_t *e) {
    uint8_t idx = (uint8_t)(uintptr_t)lv_event_get_user_data(e);
    if (!_cam[idx].connected) return;   // ignore disconnected cameras
    if (idx == _detail_cam) return;     // already on this camera

    // Stop any active jog using the OLD camera before switching.
    if (_jog_pan || _jog_tilt || _jog_sl || _jog_zoom) {
        _jog_pan = _jog_tilt = _jog_sl = _jog_zoom = 0;
        flush_jog();   // still sends to _detail_cam (old camera) ✓
    }
    // Abort subject calibration on the OLD camera.
    if (_calib_state != 0)
        to_cam(_detail_cam, CMD_ADD_SUBJECT_ABORT, nullptr, 0);
    _calib_state = 0;
    _calib_slot  = 0xFF;

    det_switch_cam(idx);
}

static void ev_open_detail(lv_event_t *e) {
    uint8_t idx = (uint8_t)(uintptr_t)lv_event_get_user_data(e);
    if (!_cam[idx].connected) return;
    if (_home_closer && _home_closer == lv_indev_active()) return;     // that press closed the homing popup
    _pending_cam    = idx;
    _pending_action = NavAction::OPEN_DETAIL;
}

static void ev_detail_back(lv_event_t *e) {
    // Stop any active jog immediately (safe to do in the callback — no LVGL calls).
    if (_jog_pan || _jog_tilt || _jog_sl || _jog_zoom) {
        _jog_pan = _jog_tilt = _jog_sl = _jog_zoom = 0;
        flush_jog();   // sends a network packet only, no LVGL
    }
    _pending_action = NavAction::DETAIL_BACK;
}

// Arrow-button callbacks for the detail screen — only active when FLAG_HAS_SLIDER is set.
//
// Two separate event types are used to avoid look-at commands being spammed:
//
//   LV_EVENT_PRESSED  → ev_det_arrow_pressed  (fires ONCE per finger-down)
//       In look-at mode: sends CMD_START_LOOK_AT_MOVE.  The move runs to the
//       slider limit by itself — holding the button has no extra effect.
//       Uses the selected subject if one is active, otherwise the first
//       calibrated subject in the mask.  If no subjects exist, does nothing.
//
//   LV_EVENT_PRESSING → ev_det_arrow_pressing (fires continuously while held)
//       In standard slider mode only (not look-at): raw slider jog.
//
//   LV_EVENT_RELEASED → ev_det_arrow_released
//       Stops the jog if one was running.
//
// user_data = slot index (8 = left ◄  direction=0/min,  9 = right ►  direction=1/max).

static void ev_det_arrow_pressed(lv_event_t *e) {
    uint8_t slot = (uint8_t)(uintptr_t)lv_event_get_user_data(e);
    int     i    = _detail_cam;
    if (!(_cam[i].flags & FLAG_HAS_SLIDER)) return;
    if (!cam_is_look_at(i)) return;   // standard mode handled by ev_det_arrow_pressing

    // Resolve which subject to use for the look-at tracking move.
    int8_t subj = _active_la_subject[i];
    if (subj < 0) {
        // No subject explicitly selected — find the first calibrated subject.
        for (int b = 0; b < 8; b++) {
            if (_slots[i].slot_occupied & (1u << b)) { subj = (int8_t)b; break; }
        }
    }
    if (subj < 0) return;   // no calibrated subjects at all — nothing to do

    uint8_t direction  = (slot == 8) ? 0 : 1;   // 0=min/◄  1=max/►
    uint8_t speed_pset = (_cam[i].sl_preset > 0) ? _cam[i].sl_preset : 2;
    uint8_t payload[3] = { (uint8_t)subj, direction, speed_pset };
    to_cam(i, CMD_START_LOOK_AT_MOVE, payload, 3);
}

static void ev_det_arrow_pressing(lv_event_t *e) {
    uint8_t slot = (uint8_t)(uintptr_t)lv_event_get_user_data(e);
    int     i    = _detail_cam;
    if (!(_cam[i].flags & FLAG_HAS_SLIDER)) return;
    if (cam_is_look_at(i)) return;   // look-at mode handled by ev_det_arrow_pressed (single fire)

    // Standard slider mode — jog continuously while held.
    _jog_sl = (slot == 8) ? -500 : 500;
    flush_jog();
}

static void ev_det_arrow_released(lv_event_t *e) {
    (void)e;
    int i = _detail_cam;
    if (!(_cam[i].flags & FLAG_HAS_SLIDER)) return;

    // Only stop if we were raw-jogging; look-at moves run to their natural end.
    if (!cam_is_look_at(i) && _jog_sl != 0) {
        _jog_sl = 0;
        flush_jog();
    }
}

static void ev_detail_pos_btn(lv_event_t *e) {
    uint8_t slot = (uint8_t)(uintptr_t)lv_event_get_user_data(e);
    int i = _detail_cam;

    // Arrow buttons in look-at mode are driven by pressing/released — ignore the click event.
    if (cam_is_look_at(i) && slot >= 8) return;

    // In look-at mode with SET pending: start subject calibration for the chosen slot.
    if (cam_is_look_at(i) && _det_set_pending && slot < 8) {
        _det_set_pending = false;
        _calib_slot  = slot;
        _calib_state = 1;   // moving to slider end A
        uint8_t payload[1 + SUBJECT_NAME_LEN] = {};
        payload[0] = slot;
        // Name field left empty — labels are managed by each UI independently
        to_cam(i, CMD_ADD_SUBJECT_START, payload, sizeof(payload));
        det_update_calib_ui();
        refresh_detail_slots();
        return;
    }

    if (_det_clear_confirm) {
        // ── Clear-select mode: toggle this slot in the pending-clear mask ─────
        _det_clear_mask ^= (uint16_t)(1u << slot);
        // Reset the safety timeout on each tap so it doesn't expire mid-selection
        if (_clear_timer) {
            lv_timer_reset(_clear_timer);
        }
        refresh_detail_slots();
        return;
    }

    // In look-at mode, slots 0-7 are subjects: tap to select/deselect for look-at.
    if (cam_is_look_at(i) && slot < 8) {
        if (_active_la_subject[i] == (int8_t)slot) {
            _active_la_subject[i] = -1;   // deselect
        } else if ((_slots[i].slot_occupied >> slot) & 1) {
            _active_la_subject[i] = (int8_t)slot;  // select only if stored
            // Always send CMD_SWITCH_SUBJECT so the Teensy retargets pan/tilt
            // immediately if a look-at move is already running (no-op otherwise).
            uint8_t sid = slot;
            to_cam(i, CMD_SWITCH_SUBJECT, &sid, 1);
        }
        refresh_detail_slots();
        return;
    }

    if (_det_set_pending) {
        // SET was pressed first — store current position to this slot
        to_cam(i, CMD_STORE_POS, &slot, 1);
        det_cancel_set();
        _det_sel_slot = slot;
    } else {
        _det_sel_slot = slot;
        if (_slots[i].slot_occupied & (uint16_t)(1u << slot)) {
            uint8_t payload[2] = { slot, _cam[i].pt_preset };
            to_cam(i, CMD_GOTO_SLOT, payload, 2);
        }
    }
    refresh_detail_slots();
}

static void ev_detail_set(lv_event_t *e) {
    int i = _detail_cam;

    if (_det_clear_confirm) {
        det_cancel_clear();
        return;
    }

    if (cam_is_look_at(i)) {
        // ── Look-at mode: SET drives the subject calibration state machine ──
        if (_calib_state == 0) {
            // Idle — enter "pick a subject slot" mode (or cancel if already pending).
            if (_det_set_pending) {
                det_cancel_set();
            } else {
                _det_set_pending = true;
                if (_det_set_lbl) lv_label_set_text(_det_set_lbl, "SELECT");
                det_btn_look(_det_set_btn, DET_LOOK_ARMED);
                det_btn_icon(_det_set_btn, nullptr);
            }
        } else if (_calib_state == 2) {
            // Arrived at slider end A — record point A, camera will move to end B.
            to_cam(i, CMD_ADD_SUBJECT_SET_A, nullptr, 0);
            _calib_state = 3;
            det_update_calib_ui();
        } else if (_calib_state == 3 || _calib_state == 4) {
            // Slider has moved to end B (or sub=4 was received confirming arrival).
            // The Teensy does not send sub=4, so we accept SET in state 3 too —
            // the user physically sees the slider stop, aims the camera, then presses SET.
            to_cam(i, CMD_ADD_SUBJECT_SET_B, nullptr, 0);
            det_reset_calib();   // wait for CALIB_SOLVED / CALIB_ERROR to confirm
        } else {
            // Moving state 1 (moving to A) — abort calibration.
            to_cam(i, CMD_ADD_SUBJECT_ABORT, nullptr, 0);
            det_reset_calib();
        }
        return;
    }

    // ── Normal (non-slider) mode ──────────────────────────────────────────────
    if (_det_set_pending) {
        det_cancel_set();
    } else {
        _det_set_pending = true;
        det_btn_look(_det_set_btn, DET_LOOK_ARMED);
    }
}

static void clear_timer_cb(lv_timer_t *) { det_cancel_clear(); }

// The detail screen's FOCUS: one autofocus on the camera it shows (see
// cam_autofocus(), with the Positions screen's crosshair).
static void ev_detail_focus(lv_event_t *) {
    if (_detail_cam < 5) cam_autofocus(_detail_cam);
}

// Show or hide the Focus button for whichever camera the detail screen is on.
static void _detail_refresh_focus() {
    if (!_det_focus_btn || _detail_cam >= 5) return;
    bool show = _cam[_detail_cam].cam_linked;
    if (show) lv_obj_remove_flag(_det_focus_btn, LV_OBJ_FLAG_HIDDEN);
    else      lv_obj_add_flag(_det_focus_btn,    LV_OBJ_FLAG_HIDDEN);
    pos_focus_refresh(_detail_cam);   // its target: red, green a moment after a press
}

// ── RUN — the web app's and the PC app's, run BY THE MOUNT ─────────────────
// HELD for RUN_HOLD_MS, RUN starts this camera's run — its stored positions in
// turn, or on a look-at mount the slider back and forth following its subject;
// a TAP stops it.  The hold is so that a brush of the screen in the middle of
// an event cannot set a camera moving (asked for 2026-12-04): the button fills
// from the left and counts the seconds down, and letting go early sends
// nothing and says to hold.  Stopping stays one tap, as a stop should.
//
// What a press is for is shared/disp_run.h's decision, the web app's own: made
// when the finger comes down, and again when the hold completes — five seconds
// is long enough for the camera to drop off, or for its run to be started from
// somewhere else.  The button shows what the MOUNT reports (UPDATE_CAM's
// seventh byte), not what was pressed, so a run started from the PC app, a
// phone or the mount's own screen shows here too.  A press that cannot start
// one says why on the button at once: the display has no toasts, and the eye
// is there.
#define RUN_HOLD_MS   5000   // RUN held this long starts a run
#define RUN_LIFT_MS    150   // a lift shorter than this is not letting go (run_hold_tick())
#define RUN_TICK_MS     30   // the fill's step
#define RUN_MSG_MS    1500   // a refusal, or the hint after letting go early
#define RUN_START_MS  3000   // how long "STARTING" waits for the mount's report

// What the finger on RUN is doing.
enum class RunPress : uint8_t {
    NONE,      // nothing, or nothing left to do: its lift sends nothing
    STOP,      // a run is going: the lift stops it
    HOLDING,   // filling; at RUN_HOLD_MS the run starts
};
static RunPress    _run_press        = RunPress::NONE;
static lv_timer_t *_run_hold_timer   = nullptr;
static uint32_t    _run_hold_t0      = 0;       // lv_tick at the press
static bool        _run_lifted       = false;   // no finger on it since _run_lift_t0
static uint32_t    _run_lift_t0      = 0;
static int         _run_hold_left    = -1;      // the seconds shown, redrawn on a change
static bool        _run_msg_starting = false;   // the message up is "STARTING"

static DispRunDecision det_run_decide(int i) {
    return disp_run_decide(_cam[i].connected, _cam[i].run, cam_is_look_at(i),
                           _slots[i].slot_occupied, _active_la_subject[i], _cam[i].sl_preset);
}

// Why the run cannot start, in the button's words; nullptr for a start or a stop.
static const char *det_run_why(DispRunAct act) {
    switch (act) {
        case DispRunAct::OFFLINE:      return "OFFLINE";
        case DispRunAct::OLD_FIRMWARE: return "UPDATE FW";
        case DispRunAct::TOO_FEW:      return "2+ POSITIONS";
        case DispRunAct::NO_SUBJECT:   return "NO SUBJECT";
        default:                       return nullptr;
    }
}

// What d says, to camera i: a stop, or a start.  Nothing for a refusal.
static void det_run_send(int i, const DispRunDecision &d) {
    switch (d.act) {
        case DispRunAct::STOP:
            to_cam(i, CMD_STOP_RUN, nullptr, 0);
            break;
        case DispRunAct::START_POSITIONS:
            to_cam(i, CMD_START_RUN, nullptr, 0);
            break;
        case DispRunAct::START_LOOK_AT:
            to_cam(i, CMD_START_LOOK_AT_MOVE, d.payload, (uint8_t)sizeof(d.payload));
            break;
        default:
            break;
    }
}

static void run_msg_end(lv_timer_t *) {
    _run_msg_timer    = nullptr;         // one-shot: LVGL deletes it after this
    _run_msg_starting = false;
    det_refresh_run();
}

static void det_run_msg_cancel() {
    if (_run_msg_timer) { lv_timer_delete(_run_msg_timer); _run_msg_timer = nullptr; }
    _run_msg_starting = false;
}

// Something on RUN for ms, in place of what the mount reports; then its timer
// redraws from the report.
static void det_run_msg(const char *txt, const BtnLook &look, uint32_t ms, bool starting) {
    if (!_det_run_btn || !_det_run_lbl) return;
    det_run_msg_cancel();
    det_btn_look(_det_run_btn, look);
    det_btn_icon(_det_run_btn, nullptr);
    lv_label_set_text(_det_run_lbl, txt);
    _run_msg_starting = starting;
    _run_msg_timer = lv_timer_create(run_msg_end, ms, nullptr);
    lv_timer_set_repeat_count(_run_msg_timer, 1);
}

// Grey, for a moment: why a run cannot start, or that RUN has to be held.
static void det_run_refuse(const char *why) { det_run_msg(why, DET_LOOK_IDLE, RUN_MSG_MS, false); }

// The fill off and its timer gone; the caller says what the button shows next.
static void det_run_hold_end() {
    if (_run_hold_timer) { lv_timer_delete(_run_hold_timer); _run_hold_timer = nullptr; }
    if (_det_run_btn) lv_obj_set_style_bg_grad_dir(_det_run_btn, LV_GRAD_DIR_NONE, 0);
    _run_hold_left = -1;
}

// The hold so far: ms of RUN_HOLD_MS, filled from the left in C_GREEN, and the
// seconds still to go.
static void det_run_hold_draw(uint32_t ms) {
    if (!_det_run_btn || !_det_run_lbl) return;
    int32_t at = (int32_t)(ms * 255 / RUN_HOLD_MS);    // both stops at one place: a hard edge
    lv_obj_set_style_bg_main_stop(_det_run_btn, at, 0);
    lv_obj_set_style_bg_grad_stop(_det_run_btn, at, 0);
    int left = (int)((RUN_HOLD_MS - ms + 999) / 1000);
    if (left > 0 && left != _run_hold_left) {
        _run_hold_left = left;
        lv_label_set_text_fmt(_det_run_lbl, "HOLD %d", left);
    }
}

// Held to the end: the run starts, decided again first.
static void det_run_hold_done() {
    det_run_hold_end();
    _run_press = RunPress::NONE;         // the lift that follows sends nothing
    int i = _detail_cam;
    if (i >= 5) return;
    DispRunDecision d = det_run_decide(i);
    const char *why = det_run_why(d.act);
    if (d.act == DispRunAct::START_POSITIONS || d.act == DispRunAct::START_LOOK_AT) {
        det_run_send(i, d);
        // Solid green until the mount reports the run, or for RUN_START_MS if
        // it never does, and then RUN again: it is not running.
        det_run_msg("STARTING", DET_LOOK_READY, RUN_START_MS, true);
    } else if (why) {
        det_run_refuse(why);
    } else {
        det_refresh_run();               // started from somewhere else: STOP
    }
    Serial.printf("[DISP] RUN on CAM %d: held %d s, %s\n", _row_cam[i], RUN_HOLD_MS / 1000,
                  why ? why : d.act == DispRunAct::STOP ? "already running" : "start sent");
}

// Every RUN_TICK_MS while RUN is held.  The finger's lifts come from
// ev_detail_run(); one shorter than RUN_LIFT_MS is not letting go.  A GT911
// reader can report a frame the chip has not finished as no touch at all (the
// TAMC library did; board_touch_read() keeps the last points instead), and
// that must not throw away five seconds of holding.  While the finger
// is up the fill waits, so letting go never shows it full.
static void run_hold_tick(lv_timer_t *) {
    // A hold whose button has gone, or has left the screen — BACK, or the
    // camera dropping off (DISCONNECT_RETURN), which only hide it — is over,
    // and so is its press: left HOLDING, the next press on RUN would be taken
    // for it, and a camera back within the five seconds would start unseen.
    if (_run_press != RunPress::HOLDING || !_det_run_btn || lv_scr_act() != _scr_detail) {
        det_run_press_cancel();
        return;
    }
    // How long the finger has been down: until the lift, while it is up.
    uint32_t down = _run_lifted ? _run_lift_t0 - _run_hold_t0 : lv_tick_elaps(_run_hold_t0);
    if (down >= RUN_HOLD_MS) { det_run_hold_done(); return; }
    if (_run_lifted && lv_tick_elaps(_run_lift_t0) >= RUN_LIFT_MS) {   // let go: nothing starts
        det_run_hold_end();
        _run_press = RunPress::NONE;
        char hint[16];
        snprintf(hint, sizeof(hint), "HOLD %d SEC", RUN_HOLD_MS / 1000);
        det_run_refuse(hint);
        Serial.printf("[DISP] RUN on CAM %d: let go after %lu ms, nothing sent\n",
                      _row_cam[_detail_cam], (unsigned long)down);
        return;
    }
    det_run_hold_draw(down);
}

static void det_run_hold_start() {
    det_run_msg_cancel();
    _run_press     = RunPress::HOLDING;
    _run_hold_t0   = lv_tick_get();
    _run_lifted    = false;
    _run_hold_left = -1;
    // C_GREEN from the left over RUN's own dark green; the word and the icon
    // white on both.
    det_btn_look(_det_run_btn, DET_LOOK_HOLD);
    det_btn_icon(_det_run_btn, LV_SYMBOL_REFRESH);
    lv_obj_set_style_bg_grad_color(_det_run_btn, lv_color_hex(DET_LOOK_RUN.bg), 0);
    lv_obj_set_style_bg_grad_dir(_det_run_btn, LV_GRAD_DIR_HOR, 0);
    det_run_hold_draw(0);
    _run_hold_timer = lv_timer_create(run_hold_tick, RUN_TICK_MS, nullptr);
}

// Whatever the finger on RUN was doing is over and sends nothing: a camera
// switch, or the screen going.
static void det_run_press_cancel() {
    det_run_hold_end();
    _run_press = RunPress::NONE;
}

static void det_refresh_run() {
    if (!_det_run_btn || !_det_run_lbl || _detail_cam >= 5) return;
    bool on = disp_run_active(_cam[_detail_cam].run);
    if (_run_press == RunPress::HOLDING) {
        if (!on) return;                 // nothing new to show: the hold carries on
        // Started from somewhere else under the finger: the hold has nothing
        // left to start, and its lift must not stop what it did not start.
        det_run_press_cancel();
    }
    if (_run_msg_timer) {
        // A refusal or the hint has its moment; "STARTING" gives way to the
        // run it was waiting for.
        if (!(_run_msg_starting && on)) return;
        det_run_msg_cancel();
    }
    det_btn_look(_det_run_btn, on ? DET_LOOK_RUNNING : DET_LOOK_RUN);
    det_btn_icon(_det_run_btn, on ? LV_SYMBOL_STOP : LV_SYMBOL_REFRESH);
    lv_label_set_text(_det_run_lbl, on ? "STOP" : "RUN");
}

// RUN's press, lift, and lost press (LVGL taking a press away, as a screen
// change does).  Never the click: a hold starts a run on its own timer
// (run_hold_tick()), and a tap's stop goes on the lift.
static void ev_detail_run(lv_event_t *e) {
    lv_event_code_t code = lv_event_get_code(e);
    int i = _detail_cam;
    if (code == LV_EVENT_PRESSED) {
        if (_run_press == RunPress::HOLDING) {   // back within RUN_LIFT_MS: the same hold
            _run_lifted = false;
            return;
        }
        det_run_press_cancel();
        if (i >= 5 || _calib_state != 0) return;   // not while a subject is being set up
        // RUN, SET and CLEAR exclude one another, as on the web app.
        det_cancel_set();
        det_cancel_clear();
        DispRunDecision d = det_run_decide(i);
        const char *why = det_run_why(d.act);
        if (d.act == DispRunAct::STOP) {
            _run_press = RunPress::STOP;           // one tap: it goes on the lift
        } else if (why) {
            det_run_refuse(why);                   // at once, not after the hold
            Serial.printf("[DISP] RUN on CAM %d: %s\n", _row_cam[i], why);
        } else {
            det_run_hold_start();
        }
        return;
    }
    // The finger up.  A hold's lift is run_hold_tick()'s to judge.
    if (_run_press == RunPress::HOLDING) {
        if (!_run_lifted) { _run_lifted = true; _run_lift_t0 = lv_tick_get(); }
        return;
    }
    if (_run_press != RunPress::STOP) return;
    _run_press = RunPress::NONE;
    if (code != LV_EVENT_RELEASED || i >= 5) return;   // a lost press stops nothing
    // Decided again: a run that has ended meanwhile must not be started by the
    // tap that was meant to stop it.
    DispRunDecision d = det_run_decide(i);
    if (d.act == DispRunAct::STOP) det_run_send(i, d);
    // The stop changes nothing on screen yet: the button follows the mount's
    // report, within a status.
    Serial.printf("[DISP] RUN on CAM %d: %s\n", _row_cam[i],
                  d.act == DispRunAct::STOP ? "stop sent" : "had already stopped");
}

static void ev_detail_clear(lv_event_t *e) {
    if (_calib_state != 0) return;   // CLEAR is inactive during subject calibration
    if (!_det_clear_confirm) {
        // ── First press: enter clear-select mode ──────────────────────────────
        _det_clear_confirm = true;
        _det_clear_mask    = 0;
        lv_label_set_text(_det_clear_lbl, "CONTINUE?");
        det_btn_look(_det_clear_btn, DET_LOOK_CLEAR);
        det_btn_icon(_det_clear_btn, nullptr);
        det_cancel_set();   // cancel any in-progress SET mode
        // Repurpose SET button as CANCEL for clear mode
        if (_det_set_lbl) lv_label_set_text(_det_set_lbl, "CANCEL");
        det_btn_look(_det_set_btn, DET_LOOK_IDLE);
        det_btn_icon(_det_set_btn, LV_SYMBOL_CLOSE);
        // 8-second safety timeout in case the operator walks away
        if (_clear_timer) lv_timer_delete(_clear_timer);
        _clear_timer = lv_timer_create(clear_timer_cb, 8000, nullptr);
        lv_timer_set_repeat_count(_clear_timer, 1);
        refresh_detail_slots();
    } else {
        // ── Second press: execute ─────────────────────────────────────────────
        if (_clear_timer) { lv_timer_delete(_clear_timer); _clear_timer = nullptr; }
        // The tapped slots; with none tapped, everything that is occupied.
        const uint16_t which = _det_clear_mask ? _det_clear_mask : _slots[_detail_cam].slot_occupied;
        for (uint8_t sl = 0; sl < 10; sl++)
            if (which >> sl & 1) to_cam(_detail_cam, CMD_CLEAR_POS, &sl, 1);
        det_cancel_clear();
    }
}

static void ev_det_pt_click(lv_event_t *e) {
    uint8_t np = (_cam[_detail_cam].pt_preset % 4) + 1;
    uint8_t payload[2] = { GROUP_PAN_TILT, np };
    to_cam(_detail_cam, CMD_SET_ACTIVE_PRESET, payload, 2);
    // Do NOT update local state or dial here — wait for the camera's STATUS
    // echo to confirm the change.  Updating immediately caused a visible
    // double-move: once on press, again when STATUS arrived.
}

static void ev_det_sl_click(lv_event_t *e) {
    if (!cam_has_slider(_detail_cam)) return;  // dormant — no slider fitted
    uint8_t np = (_cam[_detail_cam].sl_preset % 4) + 1;
    uint8_t payload[2] = { GROUP_SLIDER_ZOOM, np };
    to_cam(_detail_cam, CMD_SET_ACTIVE_PRESET, payload, 2);
    // Do NOT update local state or dial here — wait for the camera's STATUS echo.
}

// ============================================================
//  Build STATUS screen
// ============================================================
//
// Tile inner content (after pad_all=10, border=1):
//   ~128px wide × ~342px tall  (800px screen, 5 flex-grow tiles, 8px gaps)
//
// Per-tile layout (y values from inner top-left):
//   y=0   "CAM N" montserrat_16                    connection dot x=116,y=5
//   y=22  flex row: "CONNECTED/OFFLINE"  …  RSSI
//   y=40  state text
//   y=56  divider
//   y=64  PT arc (60×60) x=4    SL arc (60×60) x=68
//   y=126 "PAN / TILT" x=4,w=60  "SLIDER" x=68,w=60
//   y=142 divider
//   y=148 "POSITIONS" centered
//   y=166 slot row 1: slots 1-5  (22px circles, 4px gap, x=1,27,53,79,105)
//   y=194 slot row 2: slots 6-10

static void build_status_screen() {
    _scr_status = lv_obj_create(nullptr);
    lv_obj_set_size(_scr_status, LCD_WIDTH, LCD_HEIGHT);
    lv_obj_set_style_bg_color(_scr_status, lv_color_hex(C_BG), 0);
    lv_obj_set_style_pad_all(_scr_status, 0, 0);

    // ── Shared top bar (Home tab active) ────────────────────────
    build_top_bar(_scr_status, 0);

    // ── Tile container — everything below the header ──
    // Its padding, and the 8 between the tiles, is where the on-air frame round a tile
    // goes (air_show()): an outline, which this container would clip at its edge.
    const int TILES_H = LCD_HEIGHT - 50, TILES_TOP = 8, TILES_BOTTOM = 5;
    lv_obj_t *tiles = lv_obj_create(_scr_status);
    lv_obj_set_pos(tiles, 0, 50);
    lv_obj_set_size(tiles, LCD_WIDTH, TILES_H);
    lv_obj_set_style_bg_opa(tiles, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(tiles, 0, 0);
    lv_obj_set_style_radius(tiles, 0, 0);
    lv_obj_set_style_pad_all(tiles, 8, 0);
    lv_obj_set_style_pad_top(tiles, TILES_TOP, 0);
    lv_obj_set_style_pad_bottom(tiles, TILES_BOTTOM, 0);
    lv_obj_set_style_pad_column(tiles, 8, 0);
    lv_obj_remove_flag(tiles, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_flex_flow(tiles, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(tiles, LV_FLEX_ALIGN_START,
                          LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_START);

    for (int i = 0; i < 5; i++) {
        // (P4) Each tile is two cards, one above the other.
        //   upper — the camera's name and link: a tap points the USB
        //           controller at this camera, and its border says which
        //           camera the controller drives (pad_ui_refresh());
        //   lower — the dials and positions: a tap opens the camera's screen,
        //           as the whole tile did, and it wears the moving / idle
        //           ("action") border that was the whole tile's.
        // _tile_obj[] is the LOWER card, so everything that colours the
        // action border — hub_ui_update_cam(), hub_ui_set_disconnected() —
        // lands there unchanged.  The one-card tile's divider between the two
        // halves is the gap between the cards now.
        const int TILE_TOP_H  = 96;              // 10 + the 76 its labels need + 10
        const int TILE_GAP    = 6;
        const int TILE_LOWER  = 100;             // the one-card tile's y for the lower block, less this
        lv_obj_t *col = lv_obj_create(tiles);
        lv_obj_set_flex_grow(col, 1);
        lv_obj_set_height(col, LV_PCT(100));
        lv_obj_set_style_bg_opa(col, LV_OPA_TRANSP, 0);
        lv_obj_set_style_border_width(col, 0, 0);
        lv_obj_set_style_radius(col, 6, 0);         // its cards' corners, for the on-air frame
        lv_obj_set_style_pad_all(col, 0, 0);
        lv_obj_remove_flag(col, LV_OBJ_FLAG_SCROLLABLE);
        _tile_col[i] = col;

        lv_obj_t *top = lv_obj_create(col);
        lv_obj_set_size(top, LV_PCT(100), TILE_TOP_H);
        lv_obj_set_pos(top, 0, 0);
        card_style(top, C_CAM_BG[i]);
        lv_obj_set_style_pad_all(top, 10, 0);
        lv_obj_remove_flag(top, LV_OBJ_FLAG_SCROLLABLE);
        lv_obj_add_flag(top, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_add_event_cb(top, ev_tile_pad_select, LV_EVENT_CLICKED, (void *)(uintptr_t)i);
        holds_for_home(top, i);
        _tile_top[i] = top;

        lv_obj_t *tile = lv_obj_create(col);
        // To the pixel: the frame goes round the column, and must meet this card's end.
        (lv_obj_set_size)(tile, LV_PCT(100), ui_sy(TILES_H) - ui_sy(TILES_TOP) - ui_sy(TILES_BOTTOM)
                                             - ui_sy(TILE_TOP_H + TILE_GAP));
        lv_obj_set_pos(tile, 0, TILE_TOP_H + TILE_GAP);
        card_style(tile, C_CAM_BG[i]);
        lv_obj_set_style_pad_all(tile, 10, 0);
        lv_obj_remove_flag(tile, LV_OBJ_FLAG_SCROLLABLE);
        lv_obj_add_flag(tile, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_add_event_cb(tile, ev_open_detail, LV_EVENT_CLICKED, (void *)(uintptr_t)i);
        holds_for_home(tile, i);
        _tile_obj[i] = tile;

        // ── CAM N label (row_show()) ─────────────────────────────
        _tile_name[i] = make_label(top, "", &lv_font_montserrat_22, C_TEXT);
        lv_obj_set_size(_tile_name[i], 90, 20);
        lv_obj_set_pos(_tile_name[i], 0, 0);

        // ── Connection dot (top-right of tile) ───────────────────
        lv_obj_t *dot = lv_obj_create(top);
        lv_obj_set_size(dot, 10, 10);
        lv_obj_set_pos(dot, 116, 5);
        lv_obj_set_style_radius(dot, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(dot, lv_color_hex(C_DIM), 0);
        lv_obj_set_style_bg_opa(dot, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(dot, 0, 0);
        lv_obj_set_style_pad_all(dot, 0, 0);
        lv_obj_remove_flag(dot, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE));
        _tile_dot[i] = dot;

        // ── USB controller mark (P4): the camera a controller drives ──
        _tile_pad[i] = make_pad_mark(top, C_ACCENT2);
        lv_obj_set_pos(_tile_pad[i], 93, 4);

        // ── Status / RSSI / State ─────────────────────────────────
        _tile_cstat[i] = make_label(top, "OFFLINE", &lv_font_montserrat_12, C_DIM);
        lv_obj_set_pos(_tile_cstat[i], 0, 30);

        _tile_rssi[i] = make_label(top, "", &lv_font_montserrat_10, C_DIM);
        lv_obj_set_pos(_tile_rssi[i], 0, 46);

        _tile_state[i] = make_label(top, "", &lv_font_montserrat_12, C_DIM);
        lv_obj_set_size(_tile_state[i], LV_PCT(100), 14);
        lv_obj_set_pos(_tile_state[i], 0, 62);

        // ── Arc dials — SL left, PT right ────────────────────────
        // (P4) In the lower card: the one-card tile's y, less TILE_LOWER, from here down.
        build_tile_dial(&_tile_sl_dial[i], tile,  4, 126 - TILE_LOWER, C_CAM_BG[i]);
        build_tile_dial(&_tile_pt_dial[i], tile, 68, 126 - TILE_LOWER, C_CAM_BG[i]);

        // ── Dial name labels (arc bottom = 126+60=166; labels at 200) ──
        lv_obj_t *sl_lbl = make_label(tile, "SLIDER", &lv_font_montserrat_10, C_DIM);
        lv_obj_set_size(sl_lbl, 60, 14);
        lv_obj_set_pos(sl_lbl, 4, 200 - TILE_LOWER);
        lv_obj_set_style_text_align(sl_lbl, LV_TEXT_ALIGN_CENTER, 0);

        lv_obj_t *pt_lbl = make_label(tile, "PAN / TILT", &lv_font_montserrat_10, C_DIM);
        lv_obj_set_size(pt_lbl, 60, 14);
        lv_obj_set_pos(pt_lbl, 68, 200 - TILE_LOWER);
        lv_obj_set_style_text_align(pt_lbl, LV_TEXT_ALIGN_CENTER, 0);

        // ── Divider 2 ────────────────────────────────────────────
        make_hdivider(tile, 240 - TILE_LOWER);

        // ── Positions label ──────────────────────────────────────
        lv_obj_t *pos_lbl = make_label(tile, "POSITIONS", &lv_font_montserrat_12, C_DIM);
        lv_obj_set_size(pos_lbl, LV_PCT(100), 14);
        lv_obj_set_pos(pos_lbl, 0, 275 - TILE_LOWER);
        lv_obj_set_style_text_align(pos_lbl, LV_TEXT_ALIGN_CENTER, 0);

        // ── Slot circles — 2 rows of 5, 22px dia, 26px step ─────
        // Row 0 at y=322, row 1 at y=350
        for (int s = 0; s < 10; s++) {
            int col_s = s % 5;
            int row_s = s / 5;
            lv_coord_t sx = 1 + col_s * 26;
            lv_coord_t sy = ((row_s == 0) ? 312 : 350) - TILE_LOWER;
            lv_obj_t *circle = lv_obj_create(tile);
            lv_obj_set_size(circle, 22, 22);
            lv_obj_set_pos(circle, sx, sy);
            lv_obj_set_style_radius(circle, LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_bg_color(circle, lv_color_hex(C_SLOT_EMPTY), 0);
            lv_obj_set_style_bg_opa(circle, LV_OPA_COVER, 0);
            lv_obj_set_style_border_color(circle, lv_color_hex(C_BORDER), 0);
            lv_obj_set_style_border_width(circle, 1, 0);
            lv_obj_set_style_pad_all(circle, 0, 0);
            lv_obj_remove_flag(circle, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE |
                                                        LV_OBJ_FLAG_CLICKABLE));
            _tile_slot[i][s] = circle;
        }
        row_show(i);
    }
    _home_none = make_none(_scr_status);

    // Force layout resolution before first render
    lv_obj_update_layout(_scr_status);
}

// ============================================================
//  Build CONFIG screen
// ============================================================

static lv_obj_t *make_speed_slider(lv_obj_t *parent, int group, int preset,
                                    const char *label_txt,
                                    int range_min, int range_max,
                                    const char *unit) {
    lv_obj_t *row = lv_obj_create(parent);
    lv_obj_set_size(row, LV_PCT(100), 32);
    lv_obj_set_style_bg_opa(row, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(row, 0, 0);
    lv_obj_set_style_pad_all(row, 0, 0);
    lv_obj_set_flex_flow(row, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(row, LV_FLEX_ALIGN_START,
                          LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_START);
    lv_obj_set_style_pad_column(row, 8, 0);

    lv_obj_t *lbl = make_label(row, label_txt, &lv_font_montserrat_12, C_DIM);
    lv_obj_set_width(lbl, 60);

    lv_obj_t *slider = lv_slider_create(row);
    lv_obj_set_flex_grow(slider, 1);
    lv_obj_set_height(slider, 6);
    lv_slider_set_range(slider, range_min, range_max);
    lv_obj_set_style_bg_color(slider, lv_color_hex(C_ACCENT),  LV_PART_INDICATOR);
    lv_obj_set_style_bg_color(slider, lv_color_hex(C_ACCENT2), LV_PART_KNOB);
    _cfg_sliders[group][preset] = slider;

    lv_obj_t *val_lbl = make_label(row, "--", &lv_font_montserrat_12, C_TEXT);
    lv_obj_set_width(val_lbl, 60);

    // Pass the unit string as the event callback's own user_data — avoids
    // touching lv_obj user_data, which some LVGL widgets use internally.
    lv_obj_add_event_cb(slider, [](lv_event_t *ev) {
        lv_obj_t   *s = (lv_obj_t *)lv_event_get_target(ev);
        lv_obj_t   *r = lv_obj_get_parent(s);
        lv_obj_t   *v = lv_obj_get_child(r, 2);
        const char *u = (const char *)lv_event_get_user_data(ev);
        char buf[16];
        snprintf(buf, sizeof(buf), "%ld %s", (long)lv_slider_get_value(s), u ? u : "");
        lv_label_set_text(v, buf);
        _cfg_touched = true;
    }, LV_EVENT_VALUE_CHANGED, (void *)unit);

    return slider;
}

static void build_config_screen() {
    _scr_config = lv_obj_create(nullptr);
    lv_obj_set_size(_scr_config, LCD_WIDTH, LCD_HEIGHT);
    lv_obj_set_style_bg_color(_scr_config, lv_color_hex(C_BG), 0);
    lv_obj_set_style_pad_all(_scr_config, 0, 0);

    // ── Shared top bar (Config tab active) ──────────────────────
    build_top_bar(_scr_config, 2);

    lv_obj_t *cam_bar = lv_obj_create(_scr_config);
    lv_obj_set_pos(cam_bar, 8, 56);
    lv_obj_set_size(cam_bar, LCD_WIDTH - 16, 42);
    lv_obj_set_style_bg_opa(cam_bar, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(cam_bar, 0, 0);
    lv_obj_set_style_pad_all(cam_bar, 0, 0);
    lv_obj_set_style_pad_column(cam_bar, 8, 0);
    lv_obj_remove_flag(cam_bar, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_flex_flow(cam_bar, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(cam_bar, LV_FLEX_ALIGN_START,
                          LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_START);

    for (int i = 0; i < 5; i++) {
        lv_obj_t *btn = make_button(cam_bar, "", C_SURF2,
                                    ev_cfg_cam_select, (void *)(uintptr_t)i);
        lv_obj_set_size(btn, 112, 36);
        _cfg_cam_btns[i] = btn;
        row_show(i);
        air_show(i);
    }
    // Not a camera, so not next to them: the page about all the mounts, at the far end.
    lv_obj_t *gap = lv_obj_create(cam_bar);
    lv_obj_remove_style_all(gap);
    lv_obj_set_height(gap, 1);
    lv_obj_set_flex_grow(gap, 1);
    _cfg_btn_mounts = make_button(cam_bar, "Mounts", C_SURF2, ev_cfg_mounts);
    lv_obj_set_size(_cfg_btn_mounts, 140, 36);

    int content_y = 106;
    int content_h = LCD_HEIGHT - content_y - 8;
    int col_w     = (LCD_WIDTH - 24) / 2;

    lv_obj_t *left = _cfg_left = lv_obj_create(_scr_config);
    lv_obj_set_pos(left, 8, content_y);
    lv_obj_set_size(left, col_w, content_h);
    card_style(left, C_SURF);
    lv_obj_set_style_pad_all(left, 12, 0);
    lv_obj_set_flex_flow(left, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_flex_align(left, LV_FLEX_ALIGN_START,
                          LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START);
    lv_obj_set_style_pad_row(left, 6, 0);

    // Group 0: Pan/Tilt in deg/s,  Group 1: Slider in mm/s
    const char *group_names[]  = { "Pan / Tilt Speeds (deg/s)", "Slider Speeds (mm/s)" };
    const char *preset_names[] = { "Speed 1:", "Speed 2:", "Speed 3:", "Speed 4:" };
    // Slider widget ranges per group (physical units)
    const int   range_min[2]   = { 1,   1   };
    const int   range_max[2]   = { 50,  100 };
    const char *units[2]       = { "deg/s", "mm/s" };

    for (int g = 0; g < 2; g++) {
        lv_obj_t *grp_lbl = make_label(left, group_names[g],
                                        &lv_font_montserrat_12, C_ACCENT2);
        if (g > 0) lv_obj_set_style_pad_top(grp_lbl, 10, 0);
        for (int p = 0; p < 4; p++)
            make_speed_slider(left, g, p, preset_names[p],
                              range_min[g], range_max[g], units[g]);
    }

    lv_obj_t *right = _cfg_right = lv_obj_create(_scr_config);
    lv_obj_set_pos(right, 8 + col_w + 8, content_y);
    lv_obj_set_size(right, col_w, content_h);
    card_style(right, C_SURF);
    lv_obj_set_style_pad_all(right, 16, 0);
    lv_obj_set_flex_flow(right, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_flex_align(right, LV_FLEX_ALIGN_START,
                          LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_START);
    lv_obj_set_style_pad_row(right, 14, 0);

    // ── Home Zoom, Home Slider, Ref 0/0 ─────────────────────────────────────
    make_label(right, "Homing & Reference", &lv_font_montserrat_12, C_ACCENT2);
    lv_obj_t *home_row = lv_obj_create(right);
    lv_obj_remove_style_all(home_row);
    lv_obj_set_size(home_row, LV_PCT(100), 56);
    lv_obj_set_style_pad_column(home_row, 8, 0);
    lv_obj_set_flex_flow(home_row, LV_FLEX_FLOW_ROW);
    make_home_buttons(_cfg_home, home_row, &lv_font_montserrat_14, C_ACCENT, ev_cfg_home);
    for (lv_obj_t *btn : _cfg_home.btn) {
        lv_obj_set_flex_grow(btn, 1);
        lv_obj_set_height(btn, LV_PCT(100));
    }
    _cfg_home.note = make_label(right, "", &lv_font_montserrat_12, C_TEXT);
    lv_obj_set_width(_cfg_home.note, LV_PCT(100));
    lv_obj_add_flag(_cfg_home.note, LV_OBJ_FLAG_HIDDEN);

    // ── Divider ─────────────────────────────────────────────────────────────
    lv_obj_t *div = lv_obj_create(right);
    lv_obj_set_size(div, LV_PCT(100), 1);
    lv_obj_set_style_bg_color(div, lv_color_hex(C_BORDER), 0);
    lv_obj_set_style_bg_opa(div, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(div, 0, 0);
    lv_obj_set_style_radius(div, 0, 0);

    // ── Mount Options ────────────────────────────────────────────────────────
    make_label(right, "Mount Options", &lv_font_montserrat_12, C_ACCENT2);

    auto make_toggle_row = [&](lv_obj_t *parent, const char *txt) -> lv_obj_t * {
        lv_obj_t *row = lv_obj_create(parent);
        lv_obj_set_size(row, LV_PCT(100), 36);
        lv_obj_set_style_bg_opa(row, LV_OPA_TRANSP, 0);
        lv_obj_set_style_border_width(row, 0, 0);
        lv_obj_set_style_pad_all(row, 0, 0);
        lv_obj_set_flex_flow(row, LV_FLEX_FLOW_ROW);
        lv_obj_set_flex_align(row, LV_FLEX_ALIGN_SPACE_BETWEEN,
                              LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_START);
        make_label(row, txt, &lv_font_montserrat_12, C_TEXT);
        lv_obj_t *sw = lv_switch_create(row);
        lv_obj_set_style_bg_color(sw, lv_color_hex(C_ACCENT), LV_STATE_CHECKED);
        lv_obj_add_event_cb(sw, [](lv_event_t *) { _cfg_touched = true; },
                            LV_EVENT_VALUE_CHANGED, nullptr);
        return sw;
    };

    _cfg_sw_paninv = make_toggle_row(right, "Pan Invert");
    _cfg_sw_slinv  = make_toggle_row(right, "Slider Invert");
    _cfg_sw_zminv  = make_toggle_row(right, "Zoom Invert");
    _cfg_sw_lanczm = make_toggle_row(right, "LANC Zoom");
    _cfg_sw_hassl  = make_toggle_row(right, "Has Slider");
    lv_obj_add_state(_cfg_sw_hassl, LV_STATE_CHECKED);
    _cfg_sw_lookAt = make_toggle_row(right, "Look-at Mode");

    // Rail inclination, reported by the mount.  Read-only: it describes how the
    // rig is physically rigged, is set once in the PC app, and is shown here so
    // it can be checked at the rig without the PC app to hand.  Note that this
    // screen's Apply sends the flags byte alone, which the mount treats as
    // "tilt unchanged" — so viewing it here can never overwrite it.
    {
        lv_obj_t *row = lv_obj_create(right);
        lv_obj_remove_style_all(row);
        lv_obj_set_size(row, LV_PCT(100), LV_SIZE_CONTENT);
        lv_obj_set_flex_flow(row, LV_FLEX_FLOW_ROW);
        lv_obj_set_flex_align(row, LV_FLEX_ALIGN_SPACE_BETWEEN,
                              LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_START);
        make_label(row, "Slider Angle", &lv_font_montserrat_12, C_TEXT);
        _cfg_lbl_tilt = make_label(row, "--", &lv_font_montserrat_12, C_TEXT);

        // Buttons rather than a keypad: this is an adjustment, not an entry.
        // TILT_BTN is sized for a fingertip on a 7" panel — the surrounding
        // toggles are switches, which are forgiving; a 0.5 degree step is not,
        // so the target has to be big enough to hit without looking.
        const int TILT_BTN = 44;
        lv_obj_t *bm = make_button(row, "-", C_SURF2, ev_cfg_tilt_minus);
        lv_obj_set_size(bm, TILT_BTN, TILT_BTN);
        lv_obj_t *bz = make_button(row, "0", C_SURF2, ev_cfg_tilt_zero);
        lv_obj_set_size(bz, TILT_BTN, TILT_BTN);
        lv_obj_t *bp = make_button(row, "+", C_SURF2, ev_cfg_tilt_plus);
        lv_obj_set_size(bp, TILT_BTN, TILT_BTN);
    }

    lv_obj_t *div2 = lv_obj_create(right);
    lv_obj_set_size(div2, LV_PCT(100), 1);
    lv_obj_set_style_bg_color(div2, lv_color_hex(C_BORDER), 0);
    lv_obj_set_style_bg_opa(div2, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(div2, 0, 0);
    lv_obj_set_style_radius(div2, 0, 0);

    lv_obj_t *send_btn = make_button(right, LV_SYMBOL_UPLOAD "  Apply to Mount",
                                      C_GREEN, ev_send_config);
    lv_obj_set_width(send_btn, LV_PCT(100));
    lv_obj_set_height(send_btn, 44);
    lv_obj_set_style_text_color(lv_obj_get_child(send_btn, 0),
                                 lv_color_hex(0xFFFFFF), 0);
    _cfg_btn_apply = send_btn;

    build_mounts_page();
    cfg_show_page(false);
    cfg_show_unknown();
}

// ============================================================
//  Build DETAIL screen  (800 × 480 design units, opened from a camera tile's lower card)
// ============================================================
//
//  y=  0  Header: [← Back]  CAM N                               h=50
//  y= 58  10 position buttons  (w=70, gap=8, left_margin=14)    h=70
//  y=180  FOCUS (x=70)  CLEAR SET (x=282, 408)  RUN (x=625)     h=40
//  y=248  Right joy label "PAN / TILT" (x=590)                  h=14
//  y=260  Speed dials: PT (x=270) SL (x=410)                   h=120
//  y=266  "ZOOM" label (x=10)  Right joy (x=590, PAN/TILT)     h=14/180
//  y=284  ZOOM  hslider (x=10, w=230)                           h=64
//  y=364  "SLIDER" label (x=10)                                  h=14
//  y=382  SLIDER hslider (x=10, w=230)                          h=64  → y=446
//  y=388  Dial labels (below speed dials, x=270/410)             h=14

static void build_joystick_widget(lv_obj_t *parent, int x, int y,
                                   Joystick *joy,
                                   lv_event_cb_t press_cb,
                                   lv_event_cb_t rel_cb) {
    lv_obj_t *bg = lv_obj_create(parent);
    lv_obj_set_size(bg, JOY_SIZE, JOY_SIZE);
    lv_obj_set_pos(bg, x, y);
    lv_obj_set_style_radius(bg, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(bg, lv_color_hex(C_SURF2), 0);
    lv_obj_set_style_bg_opa(bg, LV_OPA_COVER, 0);
    lv_obj_set_style_border_color(bg, lv_color_hex(C_BORDER), 0);
    lv_obj_set_style_border_width(bg, 2, 0);
    lv_obj_set_style_pad_all(bg, 0, 0);
    lv_obj_remove_flag(bg, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(bg, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(bg, press_cb, LV_EVENT_PRESSING, nullptr);
    lv_obj_add_event_cb(bg, rel_cb,   LV_EVENT_RELEASED, nullptr);

    const int tc = JOY_SIZE / 2 - JOY_THUMB_SIZE / 2;
    lv_obj_t *thumb = lv_obj_create(bg);
    lv_obj_set_size(thumb, JOY_THUMB_SIZE, JOY_THUMB_SIZE);
    lv_obj_set_pos(thumb, tc, tc);
    lv_obj_set_style_radius(thumb, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(thumb, lv_color_hex(C_ACCENT2), 0);
    lv_obj_set_style_bg_opa(thumb, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(thumb, 0, 0);
    lv_obj_set_style_pad_all(thumb, 0, 0);
    lv_obj_remove_flag(thumb, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE));
    joy->bg    = bg;
    joy->thumb = thumb;
}

static void build_hslider(lv_obj_t *parent, int x, int y,
                           HSlider *hsl,
                           lv_event_cb_t press_cb, lv_event_cb_t rel_cb) {
    lv_obj_t *bg = lv_obj_create(parent);
    lv_obj_set_size(bg, HSL_W, HSL_H);
    lv_obj_set_pos(bg, x, y);
    lv_obj_set_style_radius(bg, 10, 0);
    lv_obj_set_style_bg_color(bg, lv_color_hex(C_SURF2), 0);
    lv_obj_set_style_bg_opa(bg, LV_OPA_COVER, 0);
    lv_obj_set_style_border_color(bg, lv_color_hex(C_BORDER), 0);
    lv_obj_set_style_border_width(bg, 2, 0);
    lv_obj_set_style_pad_all(bg, 0, 0);
    lv_obj_remove_flag(bg, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(bg, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(bg, press_cb, LV_EVENT_PRESSING, nullptr);
    lv_obj_add_event_cb(bg, rel_cb,   LV_EVENT_RELEASED, nullptr);

    // Centre-line marker — visual reference for the neutral position
    lv_obj_t *ctr = lv_obj_create(bg);
    lv_obj_set_size(ctr, 2, HSL_H - 16);
    lv_obj_set_pos(ctr, HSL_W / 2 - 1, 8);
    lv_obj_set_style_bg_color(ctr, lv_color_hex(C_BORDER), 0);
    lv_obj_set_style_bg_opa(ctr, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(ctr, 0, 0);
    lv_obj_set_style_radius(ctr, 1, 0);
    lv_obj_set_style_pad_all(ctr, 0, 0);
    lv_obj_remove_flag(ctr, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE));

    lv_obj_t *thumb = lv_obj_create(bg);
    lv_obj_set_size(thumb, HSL_THUMB_W, HSL_THUMB_H);
    lv_obj_set_pos(thumb, (HSL_W - HSL_THUMB_W) / 2, (HSL_H - HSL_THUMB_H) / 2);
    lv_obj_set_style_radius(thumb, 8, 0);
    lv_obj_set_style_bg_color(thumb, lv_color_hex(C_ACCENT2), 0);
    lv_obj_set_style_bg_opa(thumb, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(thumb, 0, 0);
    lv_obj_set_style_pad_all(thumb, 0, 0);
    lv_obj_remove_flag(thumb, (lv_obj_flag_t)(LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE));
    hsl->bg    = bg;
    hsl->thumb = thumb;
}

static void build_detail_screen() {
    _scr_detail = lv_obj_create(nullptr);
    lv_obj_set_size(_scr_detail, LCD_WIDTH, LCD_HEIGHT);
    lv_obj_set_style_bg_color(_scr_detail, lv_color_hex(C_BG), 0);
    lv_obj_set_style_pad_all(_scr_detail, 0, 0);

    // ── Header ──────────────────────────────────────────────────
    _det_hdr = lv_obj_create(_scr_detail);
    lv_obj_t *hdr = _det_hdr;
    lv_obj_set_size(hdr, LCD_WIDTH, 50);
    lv_obj_set_pos(hdr, 0, 0);
    lv_obj_set_style_bg_color(hdr, lv_color_hex(C_SURF), 0);
    lv_obj_set_style_bg_opa(hdr, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(hdr, 0, 0);
    lv_obj_set_style_radius(hdr, 0, 0);
    lv_obj_set_style_pad_left(hdr,  12, 0);
    lv_obj_set_style_pad_right(hdr, 12, 0);
    lv_obj_set_style_pad_top(hdr,    0, 0);
    lv_obj_set_style_pad_bottom(hdr, 0, 0);
    lv_obj_remove_flag(hdr, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t *back_btn = make_button(hdr, LV_SYMBOL_LEFT "  Back", C_SURF2, ev_detail_back);
    lv_obj_set_size(back_btn, 100, 34);
    lv_obj_align(back_btn, LV_ALIGN_LEFT_MID, 0, 0);

    // Camera selector — 5 buttons centred in the header.
    // Each "CAM X" button: 84px wide, 6px gap → 5×84 + 4×6 = 444px container.
    lv_obj_t *cam_tabs = lv_obj_create(hdr);
    lv_obj_set_size(cam_tabs, 444, 38);
    lv_obj_align(cam_tabs, LV_ALIGN_CENTER, 0, 0);
    lv_obj_set_style_bg_opa(cam_tabs, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(cam_tabs, 0, 0);
    lv_obj_set_style_pad_all(cam_tabs, 0, 0);
    lv_obj_set_style_pad_column(cam_tabs, 6, 0);
    lv_obj_set_flex_flow(cam_tabs, LV_FLEX_FLOW_ROW);
    lv_obj_set_flex_align(cam_tabs, LV_FLEX_ALIGN_CENTER,
                          LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_remove_flag(cam_tabs, LV_OBJ_FLAG_SCROLLABLE);
    for (int i = 0; i < 5; i++) {
        lv_obj_t *btn = make_button(cam_tabs, "", C_SURF2,
                                    ev_det_cam_select, (void *)(uintptr_t)i);
        lv_obj_set_size(btn, 84, 34);
        _det_cam_btns[i] = btn;
        holds_for_home(btn, i);
        // (P4) After its name, the controller's mark while it drives this camera.
        lv_obj_set_style_pad_all(btn, 0, 0);
        lv_obj_set_style_pad_column(btn, 5, 0);
        lv_obj_set_flex_flow(btn, LV_FLEX_FLOW_ROW);
        lv_obj_set_flex_align(btn, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
        _det_cam_pad[i] = make_pad_mark(btn, CAM_BTN_TEXT[i]);
        row_show(i);
    }

    // E-STOP — top-right (matches build_top_bar)
    lv_obj_t *estop_btn = _det_estop = make_estop(hdr);
    lv_obj_set_size(estop_btn, 150, 34);
    lv_obj_align(estop_btn, LV_ALIGN_RIGHT_MID, 0, 0);
    lv_obj_set_style_text_color(lv_obj_get_child(estop_btn, 0), lv_color_hex(0xFFFFFF), 0);

    // ── 10 position buttons ──────────────────────────────────────
    // 10 × 70px + 9 × 8px gap = 772px, left_margin = 14px
    for (int s = 0; s < 10; s++) {
        lv_obj_t *btn = lv_button_create(_scr_detail);
        lv_obj_set_size(btn, 70, 70);
        lv_obj_set_pos(btn, 14 + s * 78, 58);
        lv_obj_set_style_bg_color(btn, lv_color_hex(C_SURF2), 0);
        lv_obj_set_style_bg_color(btn, lv_color_hex(C_SURF2), LV_STATE_PRESSED);
        lv_obj_set_style_border_color(btn, lv_color_hex(C_BTN_BORDER_EMPTY), 0);
        lv_obj_set_style_border_width(btn, C_BTN_BORDER_W, 0);
        lv_obj_set_style_radius(btn, 6, 0);
        lv_obj_add_event_cb(btn, ev_detail_pos_btn, LV_EVENT_CLICKED, (void *)(uintptr_t)s);
        if (s == 8 || s == 9) {
            lv_obj_add_event_cb(btn, ev_det_arrow_pressed,  LV_EVENT_PRESSED,   (void *)(uintptr_t)s);
            lv_obj_add_event_cb(btn, ev_det_arrow_pressing, LV_EVENT_PRESSING,  (void *)(uintptr_t)s);
            lv_obj_add_event_cb(btn, ev_det_arrow_released, LV_EVENT_RELEASED,  (void *)(uintptr_t)s);
        }
        char nb[4];
        snprintf(nb, sizeof(nb), "%d", s + 1);
        lv_obj_t *lbl = lv_label_create(btn);
        lv_label_set_text(lbl, nb);
        lv_obj_set_style_text_font(lbl,  &lv_font_montserrat_16, 0);
        lv_obj_set_style_text_color(lbl, lv_color_hex(C_TEXT),   0);
        lv_obj_center(lbl);
        _det_pos_btn[s] = btn;
    }

    // ── CLEAR + SET, and RUN ──────────────────────────────────────
    // CLEAR and SET centred together: (800 - (110+16+110)) / 2 = 282; RUN over
    // the PAN / TILT stick (DET_RUN_X).  A colour and an icon each (see
    // DET_LOOK_*); FOCUS, the fourth, is built further down.
    _det_clear_btn = make_action_button(_scr_detail, LV_SYMBOL_TRASH, "CLEAR", ev_detail_clear,
                                        &_det_clear_lbl);
    lv_obj_set_size(_det_clear_btn, DET_BTN_W, DET_BTN_H);
    lv_obj_set_pos(_det_clear_btn, DET_CLEAR_X, DET_BTN_Y);
    det_btn_look(_det_clear_btn, DET_LOOK_QUIET);

    // RUN acts on the press and the lift, not the click (ev_detail_run()).
    _det_run_btn = make_action_button(_scr_detail, LV_SYMBOL_REFRESH, "RUN", nullptr,
                                      &_det_run_lbl);
    for (lv_event_code_t c : { LV_EVENT_PRESSED, LV_EVENT_RELEASED, LV_EVENT_PRESS_LOST })
        lv_obj_add_event_cb(_det_run_btn, ev_detail_run, c, nullptr);
    lv_obj_set_size(_det_run_btn, DET_BTN_W, DET_BTN_H);
    lv_obj_set_pos(_det_run_btn, DET_RUN_X, DET_BTN_Y);
    det_btn_look(_det_run_btn, DET_LOOK_RUN);

    _det_set_btn = make_action_button(_scr_detail, LV_SYMBOL_SAVE, "SET", ev_detail_set,
                                      &_det_set_lbl);
    lv_obj_set_size(_det_set_btn, DET_BTN_W, DET_BTN_H);
    lv_obj_set_pos(_det_set_btn, DET_SET_X, DET_BTN_Y);
    det_btn_look(_det_set_btn, DET_LOOK_SET);

    // ── Speed dials ───────────────────────────────────────────────
    // Two 120×120 arcs centred between the joysticks (x=190-590 free).
    // Total width = 120+20+120 = 260 px → x = (800-260)/2 = 270 (SL), 410 (PT).
    build_detail_dial(&_det_sl_dial, _scr_detail, 270, 260);
    lv_obj_add_flag(_det_sl_dial.arc, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(_det_sl_dial.arc, ev_det_sl_click, LV_EVENT_CLICKED, nullptr);

    build_detail_dial(&_det_pt_dial, _scr_detail, 410, 260);
    lv_obj_add_flag(_det_pt_dial.arc, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(_det_pt_dial.arc, ev_det_pt_click, LV_EVENT_CLICKED, nullptr);

    lv_obj_t *sl_dlbl = make_label(_scr_detail, "SLIDER", &lv_font_montserrat_12, C_DIM);
    lv_obj_set_size(sl_dlbl, 120, 14);
    lv_obj_set_pos(sl_dlbl, 270, 388);
    lv_obj_set_style_text_align(sl_dlbl, LV_TEXT_ALIGN_CENTER, 0);

    lv_obj_t *pt_dlbl = make_label(_scr_detail, "PAN / TILT", &lv_font_montserrat_12, C_DIM);
    lv_obj_set_size(pt_dlbl, 120, 14);
    lv_obj_set_pos(pt_dlbl, 410, 388);
    lv_obj_set_style_text_align(pt_dlbl, LV_TEXT_ALIGN_CENTER, 0);

    // ── Right joystick label + widget (PAN / TILT) ───────────────
    lv_obj_t *jlbl_pt = make_label(_scr_detail, "PAN / TILT", &lv_font_montserrat_12, C_DIM);
    lv_obj_set_size(jlbl_pt, JOY_SIZE, 14);
    lv_obj_set_pos(jlbl_pt, JOY_PT_X, 248);
    lv_obj_set_style_text_align(jlbl_pt, LV_TEXT_ALIGN_CENTER, 0);

    // JOY_SIZE=180 → joy ends at y=266+180=446, within 480px screen ✓
    build_joystick_widget(_scr_detail, JOY_PT_X, 266, &_joy_pt,
                          ev_joy_pt_pressing, ev_joy_pt_release);

    // ── FOCUS — only with a camera paired ────────────────────────
    // The Positions screen's crosshair, bare — no box and no word (asked for
    // 2026-12-03): red, green for a moment after a press.  As tall as the
    // buttons beside it and in a cell their size, on their line, the whole of
    // which takes the tap; centred on the ZOOM column below it, so it is
    // obviously the camera's control and not a third position button.
    // Hidden rather than greyed when no camera is paired: there is nothing to
    // focus, and a disabled button invites a press and a question about why
    // nothing happened.
    _det_focus_btn = make_focus_target(_scr_detail, DET_BTN_H, 4, _det_focus_part,
                                       ev_detail_focus, nullptr);
    lv_obj_set_size(_det_focus_btn, DET_BTN_W, DET_BTN_H);
    lv_obj_set_pos(_det_focus_btn, HSL_X + (HSL_W - DET_BTN_W) / 2, DET_BTN_Y);
    lv_obj_add_flag(_det_focus_btn, LV_OBJ_FLAG_HIDDEN);

    // ── Left horizontal sliders (ZOOM top, SLIDER bottom) ────────
    // Each 230×64 px, x=10; bottom of last slider = 382+64 = 446 ✓
    lv_obj_t *zlbl = make_label(_scr_detail, "ZOOM", &lv_font_montserrat_12, C_DIM);
    lv_obj_set_size(zlbl, HSL_W, 14);
    lv_obj_set_pos(zlbl, HSL_X, 266);
    lv_obj_set_style_text_align(zlbl, LV_TEXT_ALIGN_CENTER, 0);

    build_hslider(_scr_detail, HSL_X, 284, &_hsl_zoom,
                  ev_hsl_zoom_pressing, ev_hsl_zoom_release);

    lv_obj_t *sllbl = make_label(_scr_detail, "SLIDER", &lv_font_montserrat_12, C_DIM);
    lv_obj_set_size(sllbl, HSL_W, 14);
    lv_obj_set_pos(sllbl, HSL_X, 364);
    lv_obj_set_style_text_align(sllbl, LV_TEXT_ALIGN_CENTER, 0);

    build_hslider(_scr_detail, HSL_X, 382, &_hsl_sl,
                  ev_hsl_sl_pressing, ev_hsl_sl_release);

    // Last, so it lies over everything: on air or on preview.
    make_air_frame(&_det_air, _scr_detail, 0, 0, LCD_WIDTH, LCD_HEIGHT);
    for (int i = 0; i < 5; i++) air_show(i);

    // Do NOT call lv_obj_update_layout here — this function can be called from inside
    // ev_tab_home (inside lv_timer_handler on the LVGL task). Calling it from that
    // nested context adds enough stack depth to risk overflow. LVGL marks all new
    // objects dirty automatically; the layout pass runs on the next tick (~5 ms later).
}

// ============================================================
//  Hardware init (P4)
// ============================================================

static void init_hardware() {
    if (!board_display_init(draw_done_cb, nullptr))
        Serial.println("[DISP] ERROR: the panel did not start (see [BOARD] above)");
    if (!board_touch_init())
        Serial.println("[DISP] WARNING: no touch");
}

// ============================================================
//  LVGL init  (v9 API, P4)
// ============================================================

static uint32_t lvgl_tick_ms() { return (uint32_t)(esp_timer_get_time() / 1000); }

static void init_lvgl() {
    lv_init();
    lv_tick_set_cb(lvgl_tick_ms);

    // LVGL's heap: 32 KB more from internal RAM, then 32 KB overflow pools in
    // PSRAM, which TLSF fills only once the earlier pools are full.  32 KB,
    // never one big pool, because of the build cache: libraries/lv_conf.h sets
    // LV_MEM_SIZE, but a stale .build/ (or Arduino IDE cache) compiled before
    // it bakes in LVGL's 64 KB default, and a TLSF built for a pool of 64 KB or
    // less silently REJECTS any added pool larger than that.  32 KB registers
    // under either build.  After changing lv_conf.h, rebuild clean.  The P4 has
    // 32 MB of PSRAM, so up to sixteen.
    void *extra_heap = malloc(32 * 1024);
    if (extra_heap) lv_mem_add_pool(extra_heap, 32 * 1024);
    int pools_ok = 0;
    for (int p = 0; p < 16; p++) {
        void *pool = heap_caps_malloc(32 * 1024, MALLOC_CAP_SPIRAM);
        if (!pool) break;
        if (!lv_mem_add_pool(pool, 32 * 1024)) { heap_caps_free(pool); break; }
        pools_ok++;
    }
    Serial.printf("[DISP] LVGL: +%d x 32 KB PSRAM overflow pools\n", pools_ok);
    if (pools_ok == 0) Serial.println("[DISP] WARNING: no LVGL PSRAM pools added");

    // Display: partial mode, two bands.  Internal RAM draws fastest, but the
    // USB host, the tasks and LVGL's own pool come out of it after this, so
    // the bands only go there with DRAW_BUF_INTERNAL_SPARE left over; else
    // PSRAM, which DMA2D reads as well.
    _disp = lv_display_create(BOARD_LCD_W, BOARD_LCD_H);
    lv_display_set_flush_cb(_disp, flush_cb);
    size_t band = BOARD_LCD_W * DRAW_BUF_LINES * sizeof(uint16_t);
    const char *where = "internal RAM";
    if (heap_caps_get_free_size(MALLOC_CAP_INTERNAL) > 2 * band + DRAW_BUF_INTERNAL_SPARE) {
        _draw_buf0 = heap_caps_aligned_alloc(64, band, MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA);
        _draw_buf1 = heap_caps_aligned_alloc(64, band, MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA);
    }
    if (!_draw_buf0 || !_draw_buf1) {
        where = "PSRAM";
        if (_draw_buf0) heap_caps_free(_draw_buf0);
        if (_draw_buf1) heap_caps_free(_draw_buf1);
        _draw_buf0 = heap_caps_aligned_alloc(64, band, MALLOC_CAP_SPIRAM);
        _draw_buf1 = heap_caps_aligned_alloc(64, band, MALLOC_CAP_SPIRAM);
    }
    Serial.printf("[DISP] draw bands: 2 x %u KB in %s\n", (unsigned)(band / 1024), where);
    lv_display_set_buffers(_disp, _draw_buf0, _draw_buf1, band, LV_DISPLAY_RENDER_MODE_PARTIAL);

    // Dark theme
    lv_theme_t *theme = lv_theme_default_init(_disp,
                            lv_color_hex(C_ACCENT), lv_color_hex(C_GREEN),
                            true, &lv_font_montserrat_12);
    lv_display_set_theme(_disp, theme);

    // A pointer device for each finger the chip follows.  LVGL keeps what each of them
    // holds: the stick, the zoom and the slider together, and the E-STOP besides.
    for (int i = 0; i < TOUCH_POINTS; i++) {
        lv_indev_t *finger = lv_indev_create();
        lv_indev_set_type(finger, LV_INDEV_TYPE_POINTER);
        lv_indev_set_user_data(finger, (void *)(intptr_t)i);
        lv_indev_set_read_cb(finger, finger_cb);
        lv_indev_set_display(finger, _disp);
        lv_indev_set_long_press_time(finger, HOME_HOLD_MS);          // nothing else goes by it
        lv_indev_add_event_cb(finger, ev_finger_down, LV_EVENT_PRESSED, nullptr);
    }

    // 33 ms (30 fps): only the dirty bands are drawn, and DMA2D carries them.
    lv_timer_t *render_timer = lv_display_get_refr_timer(_disp);
    if (render_timer) lv_timer_set_period(render_timer, 33);
}

// ============================================================
//  Look-at arrow flash timer (500 ms, driven by lv_timer_handler)
// ============================================================

// True while this camera is travelling to a stored position (not look-at).
static inline bool cam_moving_to_pos(int i) {
    return _slots[i].state == STATE_MOVING_TO_POS && _slots[i].target_slot != 0xFF;
}

static void la_flash_timer_cb(lv_timer_t *) {
    // Act if any look-at arrow is moving OR any mount is travelling to a stored
    // position — the target slot flashes in both cases, matching the PC and web
    // apps.  (Position targets were previously left out, so they never flashed.)
    bool any_moving = false;
    for (int i = 0; i < 5; i++) {
        if ((cam_is_look_at(i) &&
                (_la_arrow_state[i] == 0 || _la_arrow_state[i] == 1))
            || cam_moving_to_pos(i)) {
            any_moving = true;
            break;
        }
    }
    if (!any_moving) return;

    _la_flash_on = !_la_flash_on;

    lv_obj_t *active_scr = lv_scr_act();

    if (active_scr == _scr_positions && _scr_positions) {
        // Positions screen — flash the border on moving arrow buttons.
        uint32_t bc = _la_flash_on ? C_BTN_BORDER_TGT : C_BORDER;
        for (int i = 0; i < 5; i++) {
            // Normal recall: flash the slot being travelled to.
            if (!cam_is_look_at(i) && cam_moving_to_pos(i)) {
                lv_obj_t *btn = _pos_slot_btn[i][_slots[i].target_slot];
                if (btn) lv_obj_set_style_border_color(btn, lv_color_hex(bc), 0);
                continue;
            }
            if (!cam_is_look_at(i)) continue;
            int8_t arr = _la_arrow_state[i];
            for (int s = 8; s <= 9; s++) {
                lv_obj_t *btn = _pos_slot_btn[i][s];
                if (!btn) continue;
                if ((arr == 0 && s == 8) || (arr == 1 && s == 9))
                    lv_obj_set_style_border_color(btn, lv_color_hex(bc), 0);
            }
        }
    } else if (active_scr == _scr_detail && _scr_detail) {
        // Detail screen — flash the border on the moving arrow button.
        int i = _detail_cam;
        uint32_t bc = _la_flash_on ? C_BTN_BORDER_TGT : C_BORDER;
        if (!cam_is_look_at(i)) {
            if (cam_moving_to_pos(i)) {          // normal recall in progress
                lv_obj_t *btn = _det_pos_btn[_slots[i].target_slot];
                if (btn) lv_obj_set_style_border_color(btn, lv_color_hex(bc), 0);
            }
            return;
        }
        int8_t arr = _la_arrow_state[i];
        for (int s = 8; s <= 9; s++) {
            if (!_det_pos_btn[s]) continue;
            if ((arr == 0 && s == 8) || (arr == 1 && s == 9))
                lv_obj_set_style_border_color(_det_pos_btn[s], lv_color_hex(bc), 0);
        }
    } else {
        // Home/status screen — flash the tile dot bg colour.
        uint32_t dot_col = _la_flash_on ? C_SLOT_TGT : C_SLOT_EMPTY;
        for (int i = 0; i < 5; i++) {
            if (!cam_is_look_at(i)) {
                if (cam_moving_to_pos(i)) {      // normal recall in progress
                    lv_obj_t *dot = _tile_slot[i][_slots[i].target_slot];
                    if (dot) lv_obj_set_style_bg_color(dot, lv_color_hex(dot_col), 0);
                }
                continue;
            }
            int8_t arr = _la_arrow_state[i];
            for (int s = 8; s <= 9; s++) {
                if (!_tile_slot[i][s]) continue;
                if ((arr == 0 && s == 8) || (arr == 1 && s == 9))
                    lv_obj_set_style_bg_color(_tile_slot[i][s], lv_color_hex(dot_col), 0);
            }
        }
    }
}

// ============================================================
//  LVGL FreeRTOS task
// ============================================================

// ============================================================
//  Pairing (stage 3) — Config's Mounts page, and the conflict prompt
// ============================================================
// The page is part of the Config screen, built and deleted with it.  The prompt lives on
// lv_layer_top() so it floats above whichever screen is active; it is built once at
// init.  FORGET and the prompt's buttons only set _mp_act_* flags, and the sends happen
// in the lvgl task tick.

static lv_obj_t *_mp_page         = nullptr;   // Config's Mounts page
static lv_obj_t *_mp_list         = nullptr;
// A line for each mount, made when it is first needed: this location's cameras in their
// rows' order, and then every other one that is paired.
struct MountLine { uint8_t cam; lv_obj_t *box, *name, *mac, *state, *forget; };
static MountLine _mp_line[NUM_MOUNTS] = {};
static lv_obj_t *_mp_clients[2]   = {};        // how many are connected: [0] TCP, [1] WS
static lv_obj_t *_mp_where        = nullptr;   // where this display is: the heading,
static lv_obj_t *_mp_place[LOC_MAX] = {};      // and a button for each location
static lv_obj_t *_pc_panel        = nullptr;   // conflict prompt
static lv_obj_t *_pc_l1           = nullptr;
static lv_obj_t *_pc_l2           = nullptr;

static void ev_mounts_forget(lv_event_t *e) {
    _mp_act_forget = _mp_line[(uintptr_t)lv_event_get_user_data(e)].cam;
}
static void ev_mounts_here(lv_event_t *e) {
    _mp_act_here = (int8_t)(intptr_t)lv_event_get_user_data(e);
}
static void ev_pc_replace(lv_event_t *)     { _mp_act_decide = 1; }
static void ev_pc_ignore (lv_event_t *)     { _mp_act_decide = 0; }

static void fmt_mac(char *out, size_t n, const uint8_t *m) {
    snprintf(out, n, "%02X:%02X:%02X:%02X:%02X:%02X",
             m[0], m[1], m[2], m[3], m[4], m[5]);
}

static bool table_mac_valid(int i) {
    const uint8_t *m = _mount_table[i];
    return (m[0] | m[1] | m[2] | m[3] | m[4] | m[5]) != 0;
}

// Only what has changed is drawn again: the page is gone over once a second.
static void set_text(lv_obj_t *lbl, const char *txt, uint32_t col) {
    if (strcmp(lv_label_get_text(lbl), txt) != 0) lv_label_set_text(lbl, txt);
    if (!lv_color_eq(lv_obj_get_style_text_color(lbl, LV_PART_MAIN), lv_color_hex(col)))
        lv_obj_set_style_text_color(lbl, lv_color_hex(col), 0);
}

static void mount_line_make(int k) {
    MountLine &l = _mp_line[k];
    l.box = lv_obj_create(_mp_list);
    lv_obj_remove_style_all(l.box);
    lv_obj_set_size(l.box, 452, 50);
    lv_obj_remove_flag(l.box, LV_OBJ_FLAG_SCROLLABLE);
    l.name = make_label(l.box, "", &lv_font_montserrat_16, C_TEXT);
    lv_obj_set_pos(l.name, 0, 12);
    l.mac = make_label(l.box, "", &lv_font_montserrat_12, C_TEXT);
    lv_label_set_long_mode(l.mac, LV_LABEL_LONG_MODE_DOTS);
    lv_obj_set_size(l.mac, 264, 16);
    lv_obj_set_pos(l.mac, 88, 6);
    l.state = make_label(l.box, "", &lv_font_montserrat_12, C_DIM);
    lv_obj_set_pos(l.state, 88, 24);
    l.forget = make_button(l.box, "FORGET", C_RED, ev_mounts_forget, (void *)(uintptr_t)k);
    lv_obj_set_size(l.forget, 92, 36);
    lv_obj_set_pos(l.forget, 356, 4);
}

// Where a camera is that this display does not show.
static const char *place_of(uint8_t cam) {
    for (uint8_t n = 0; n < LOC_MAX; n++)
        if (_there >> n & 1)
            for (uint8_t c : _place[n].cam) if (c == cam) return place_name(n);
    return "no location yet";
}

// Caller must hold _lvgl_mux.
static void mounts_page_refresh() {
    if (!_mp_page || !_cfg_on_mounts) return;
    uint8_t cams[NUM_MOUNTS];
    int     lines = 0;
    for (uint8_t c : _row_cam) if (c) cams[lines++] = c;
    for (uint8_t c = 1; c <= NUM_MOUNTS; c++)
        if (row_of(c) < 0 && table_mac_valid(c - 1)) cams[lines++] = c;
    for (int k = 0; k < NUM_MOUNTS; k++) {
        MountLine &l = _mp_line[k];
        if (k < lines && !l.box) mount_line_make(k);
        show(l.box, k < lines);
        if (k >= lines) continue;
        l.cam = cams[k];
        const bool     here  = row_of(l.cam) >= 0;
        const bool     bound = table_mac_valid(l.cam - 1);
        const CamLink &link  = _link[l.cam - 1];
        char buf[64];
        snprintf(buf, sizeof(buf), "CAM %u", l.cam);
        set_text(l.name, buf, here ? C_TEXT : C_DIM);

        if (bound) fmt_mac(buf, sizeof(buf), _mount_table[l.cam - 1]);
        else       snprintf(buf, sizeof(buf), "not paired");
        if (!here && _there) {
            const size_t n = strlen(buf);
            snprintf(buf + n, sizeof(buf) - n, "    at %s", place_of(l.cam));
        }
        set_text(l.mac, buf, bound && here ? C_TEXT : C_DIM);

        if (link.on) {
            char via[24];
            sat_suffix(link.sat, via, sizeof(via), SAT_NAME_LEN - 1);
            snprintf(buf, sizeof(buf), "ONLINE  %d dBm%s", (int)link.rssi, via);
        }
        else
            snprintf(buf, sizeof(buf), "%s", bound ? "offline" : "");
        set_text(l.state, buf, link.on ? C_GREEN_LIT : C_DIM);
        show(l.forget, bound);
    }
    const uint8_t n[2] = { _tcp_clients, _ws_clients };
    for (int k = 0; k < 2; k++) {
        char buf[8];
        snprintf(buf, sizeof(buf), "%u", n[k]);
        set_text(_mp_clients[k], buf, C_TEXT);
    }
}

// Where this display is: asked only where there is more than one answer, or the one it had
// is gone.  Caller must hold _lvgl_mux.
static void mounts_page_places() {
    if (!_mp_page) return;
    const bool ask = several_places() || place_gone();
    show(_mp_where, ask);
    lv_label_set_text(_mp_where, place_gone() ? "Choose Where This Display Is" : "This Display Is At");
    int at = 0;
    for (uint8_t n = 0; n < LOC_MAX; n++) {
        const bool there = ask && (_there >> n & 1);
        show(_mp_place[n], there);
        if (!there) continue;
        lv_obj_set_pos(_mp_place[n], 500 + at % 2 * 128, 190 + at / 2 * 52);
        at++;
        lv_label_set_text(lv_obj_get_child(_mp_place[n], 0), place_name(n));
        for (lv_style_selector_t st : { (lv_style_selector_t)0, (lv_style_selector_t)LV_STATE_PRESSED })
            lv_obj_set_style_bg_color(_mp_place[n], lv_color_hex(n == _here ? C_ACCENT : C_SURF2), st);
    }
}

static void mounts_page_show(bool on) {
    show(_mp_page, on);
    if (on) mounts_page_refresh();
}

// Its widgets went with the Config screen.
static void mounts_page_gone() {
    _mp_page = _mp_list = _mp_where = nullptr;
    _cfg_on_mounts = false;
    for (MountLine &l : _mp_line) l = {};
    for (lv_obj_t *&b : _mp_place) b = nullptr;
    _mp_clients[0] = _mp_clients[1] = nullptr;
}

// LVGL-task context only.
static void conflict_panel_fill() {
    if (!_pc_panel) return;
    char m1[20], m2[20], buf[64];
    fmt_mac(m1, sizeof(m1), _pc_new);
    fmt_mac(m2, sizeof(m2), _pc_old);
    snprintf(buf, sizeof(buf), "New device %s", m1);
    lv_label_set_text(_pc_l1, buf);
    snprintf(buf, sizeof(buf), "claims CAM %u - bound to %s", (unsigned)_pc_cam, m2);
    lv_label_set_text(_pc_l2, buf);
}

// Where a camera's two columns are, when they are not shown.
static void build_mounts_page() {
    _mp_page = lv_obj_create(_scr_config);
    lv_obj_set_pos(_mp_page, 8, 106);
    lv_obj_set_size(_mp_page, LCD_WIDTH - 16, LCD_HEIGHT - 106 - 8);
    card_style(_mp_page, C_SURF);
    lv_obj_set_style_pad_all(_mp_page, 16, 0);
    lv_obj_remove_flag(_mp_page, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t *t = make_label(_mp_page, "Paired Mounts", &lv_font_montserrat_12, C_ACCENT2);
    lv_obj_set_pos(t, 0, 0);
    // Five lines fit; more of them scroll under a finger.
    _mp_list = lv_obj_create(_mp_page);
    lv_obj_remove_style_all(_mp_list);
    lv_obj_set_pos(_mp_list, 0, 24);
    lv_obj_set_size(_mp_list, 466, 252);
    lv_obj_set_flex_flow(_mp_list, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_scroll_dir(_mp_list, LV_DIR_VER);
    lv_obj_set_style_width(_mp_list, 6, LV_PART_SCROLLBAR);
    lv_obj_set_style_radius(_mp_list, 3, LV_PART_SCROLLBAR);
    lv_obj_set_style_bg_color(_mp_list, lv_color_hex(C_DIM), LV_PART_SCROLLBAR);
    lv_obj_set_style_bg_opa(_mp_list, LV_OPA_COVER, LV_PART_SCROLLBAR);
    lv_obj_t *hint = make_label(_mp_page,
        "Forget is for hardware that is gone or replaced:\n"
        "a mount that is still on pairs itself again in about 5 s.",
        &lv_font_montserrat_12, C_DIM);
    lv_obj_set_pos(hint, 0, 288);

    lv_obj_t *line = lv_obj_create(_mp_page);
    lv_obj_remove_style_all(line);
    lv_obj_set_size(line, 1, 334);
    lv_obj_set_pos(line, 474, 0);
    lv_obj_set_style_bg_color(line, lv_color_hex(C_BORDER), 0);
    lv_obj_set_style_bg_opa(line, LV_OPA_COVER, 0);

    t = make_label(_mp_page, "Connected to the Hub", &lv_font_montserrat_12, C_ACCENT2);
    lv_obj_set_pos(t, 500, 0);
    static const char *const KIND[2] = { "TCP", "WS" };
    static const char *const WHAT[2] = { "PC apps on the network,\nand satellites",
                                         "Web pages: phones, tablets" };
    for (int k = 0; k < 2; k++) {
        int y = 28 + k * 66;
        lv_obj_t *n = make_label(_mp_page, KIND[k], &lv_font_montserrat_16, C_TEXT);
        lv_obj_set_pos(n, 500, y + 8);
        _mp_clients[k] = make_label(_mp_page, "", &lv_font_montserrat_16, C_TEXT);
        lv_obj_set_pos(_mp_clients[k], 556, y + 8);
        lv_obj_t *w = make_label(_mp_page, WHAT[k], &lv_font_montserrat_12, C_DIM);
        lv_obj_set_pos(w, 500, y + 30);
    }

    _mp_where = make_label(_mp_page, "", &lv_font_montserrat_12, C_ACCENT2);
    lv_obj_set_pos(_mp_where, 500, 166);
    for (int n = 0; n < LOC_MAX; n++) {
        _mp_place[n] = make_button(_mp_page, "", C_SURF2, ev_mounts_here, (void *)(intptr_t)n);
        lv_obj_set_size(_mp_place[n], 120, 44);
        lv_obj_set_style_pad_all(_mp_place[n], 0, 0);
        lv_obj_t *l = lv_obj_get_child(_mp_place[n], 0);
        lv_label_set_long_mode(l, LV_LABEL_LONG_MODE_DOTS);
        lv_obj_set_size(l, 112, 16);
        lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_CENTER, 0);
    }
    mounts_page_places();
}

static void build_pairing_overlays() {
    // ── Conflict prompt ──────────────────────────────────────────────────
    _pc_panel = lv_obj_create(lv_layer_top());
    lv_obj_set_size(_pc_panel, 520, 220);
    lv_obj_center(_pc_panel);
    card_style(_pc_panel, C_SURF, C_RED_LIT);
    lv_obj_set_style_border_width(_pc_panel, 2, 0);
    lv_obj_set_style_pad_all(_pc_panel, 16, 0);
    lv_obj_remove_flag(_pc_panel, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(_pc_panel, LV_OBJ_FLAG_HIDDEN);

    lv_obj_t *pt = make_label(_pc_panel, "PAIRING CONFLICT",
                              &lv_font_montserrat_16, C_RED_LIT);
    lv_obj_set_pos(pt, 4, 0);
    _pc_l1 = make_label(_pc_panel, "", &lv_font_montserrat_12, C_TEXT);
    lv_obj_set_pos(_pc_l1, 4, 34);
    _pc_l2 = make_label(_pc_panel, "", &lv_font_montserrat_12, C_TEXT);
    lv_obj_set_pos(_pc_l2, 4, 56);
    lv_obj_t *ph = make_label(_pc_panel,
        "REPLACE re-pairs the slot to the new device.\n"
        "IGNORE suppresses this device until the hub restarts.",
        &lv_font_montserrat_12, C_DIM);
    lv_obj_set_pos(ph, 4, 84);

    lv_obj_t *rb = make_button(_pc_panel, "REPLACE", C_RED, ev_pc_replace);
    lv_obj_set_size(rb, 150, 44);
    lv_obj_set_pos(rb, 160, 136);
    lv_obj_t *ib = make_button(_pc_panel, "IGNORE", C_SURF2, ev_pc_ignore);
    lv_obj_set_size(ib, 150, 44);
    lv_obj_set_pos(ib, 330, 136);
}

// ============================================================
//  USB controller (P4) — panel and tick
// ============================================================
// A controller in the USB-A port drives one camera, as the PC app's joystick
// does: right stick pan/tilt, left stick slider (X) and zoom (Y), with the PC
// app's deadzone, smoothing and 20 Hz jogs (pad_map.h).  Which camera:
//   - on a camera's detail screen, that camera; L1/R1 switch it, as the CAM
//     tabs do;
//   - anywhere else, the camera it last drove; L1/R1 step through the
//     connected ones, and that camera's tile wears the controller mark.
// The D-pad moves that camera's speed dials, as a tap on a dial does: up/down
// pan/tilt, left/right slider/zoom.  Cross / A is one autofocus, as the
// Positions screen's crosshair.
// A finger on the touch joystick or a slider has the camera; the pad waits.

static PadJogMapper _pad_map;
static PadSnapshot  _pad;                 // the controller, as last read
static bool         _pad_enabled  = true;
static uint8_t      _pad_cam      = 0;    // the row it drives off the detail screen
static uint32_t     _pad_btn_prev = 0;
static bool         _pad_seen     = false;
static int16_t      _pad_jog[4]   = {};   // the last jog it sent, for the panel
static uint8_t      _pad_jog_to   = 0;    // and the row it went to
static bool         _pad_wait     = false;   // the rows have changed: not before its sticks are let go

static lv_obj_t *_pp_panel = nullptr;
static lv_obj_t *_pp_dev   = nullptr;
static lv_obj_t *_pp_state = nullptr;
static lv_obj_t *_pp_cam   = nullptr;
static lv_obj_t *_pp_sw    = nullptr;
static lv_obj_t *_pp_raw   = nullptr;
static lv_obj_t *_pp_bar[4] = {};
static lv_obj_t *_pp_val[4] = {};

// Saturated versions of the camera colours: the light bar is an LED, and the
// UI's pastels come out white on it.
static const uint32_t PAD_LIGHT[5] = { 0x00E040, 0x2060FF, 0xFFB000, 0x00D0B0, 0xB000FF };

static bool pad_on_detail() { return _scr_detail && lv_scr_act() == _scr_detail; }
static uint8_t pad_target() { return pad_on_detail() ? _detail_cam : _pad_cam; }

static void pad_send_jog(uint8_t cam, const int16_t j[4]) {
    uint8_t p[8];
    for (int i = 0; i < 4; i++) {
        p[2 * i]     = (uint8_t)((uint16_t)j[i] >> 8);
        p[2 * i + 1] = (uint8_t)j[i];
    }
    to_cam(cam, CMD_JOG, p, 8);
    memcpy(_pad_jog, j, sizeof _pad_jog);
    _pad_jog_to = cam;
    // As flush_jog(): moving a look-at camera's head or rail drops its subject.
    if (cam_is_look_at(cam) && (j[PAD_PAN] || j[PAD_TILT] || j[PAD_SLIDER]) &&
            _active_la_subject[cam] != -1) {
        _active_la_subject[cam] = -1;
        _la_refresh_pending = true;
    }
}

// The camera it was moving gets its zero jog, if it was moving one.
static void pad_stop() {
    if (_pad_map.moving()) {
        static const int16_t zero[4] = {};
        pad_send_jog(_pad_jog_to, zero);
    }
    _pad_map.reset();
}

static void pad_light() {
    if (!_pad.connected) return;
    if (!_pad_enabled) { usb_pad_set_light(0, 0, 0, 0); return; }
    uint8_t cam = pad_target();
    uint32_t c = PAD_LIGHT[cam];
    usb_pad_set_light((c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF, cam + 1);   // the row: it has five
}

// The parts that say which camera it drives: the top bar's icon, the marks on that
// camera's tile and on its CAM tab, and the panel's own lines.
static void pad_ui_refresh() {
    bool live = _pad.connected && _pad_enabled;
    uint8_t cam = pad_target();
    char buf[64];
    for (int t = 0; t < 3; t++) {
        if (!_pad_icon[t]) continue;
        // In the camera's colour with its number; grey with none plugged in; orange and
        // OFF while it is switched off.
        uint32_t fg = C_DIM;
        buf[0] = 0;
        if (live && _row_cam[cam]) { snprintf(buf, sizeof buf, "%u", _row_cam[cam]); fg = CAM_BTN_TEXT[cam]; }
        else if (live) { }                       // no camera here to drive
        else if (_pad.connected) { snprintf(buf, sizeof buf, "OFF"); fg = C_ORANGE; }
        lv_label_set_text(_pad_num[t], buf);
        lv_obj_set_style_text_color(_pad_num[t], lv_color_hex(fg), 0);
        lv_obj_set_style_image_recolor(_pad_icon[t], lv_color_hex(fg), 0);
    }
    for (int i = 0; i < 5; i++)
        for (lv_obj_t *mark : { _tile_pad[i], _det_cam_pad[i] }) {
            if (!mark) continue;
            if (live && i == cam) lv_obj_remove_flag(mark, LV_OBJ_FLAG_HIDDEN);
            else                  lv_obj_add_flag(mark, LV_OBJ_FLAG_HIDDEN);
        }
    // A Home tile's upper card: blue round the camera the controller drives,
    // dim grey round it while no controller is attached (or it is switched
    // off) — the camera it WILL drive — and the plain border on the rest.
    for (int i = 0; i < 5; i++) {
        if (!_tile_top[i]) continue;
        bool sel = i == cam;
        lv_obj_set_style_border_color(_tile_top[i],
            lv_color_hex(!sel ? C_BORDER : live ? C_ACCENT2 : C_DIM), 0);
        lv_obj_set_style_border_width(_tile_top[i], sel ? 3 : 1, 0);
        // LVGL lays the contents out inside the border, so the wider one gets
        // that much less padding: the name stays put as the choice moves.
        lv_obj_set_style_pad_all(_tile_top[i], sel ? 8 : 10, 0);
    }
    if (_pp_panel) {
        if (_pad.connected) {
            snprintf(buf, sizeof buf, "%s  (%04x:%04x)", _pad.name, _pad.vid, _pad.pid);
            lv_label_set_text(_pp_dev, buf);
        } else {
            lv_label_set_text(_pp_dev, "No controller: plug one into the USB-A port");
        }
        if (_row_cam[cam]) snprintf(buf, sizeof buf, "CAM %u", _row_cam[cam]);
        else               snprintf(buf, sizeof buf, "none");
        lv_label_set_text(_pp_cam, buf);
        lv_obj_set_style_text_color(_pp_cam, lv_color_hex(live ? CAM_BTN_TEXT[cam] : C_DIM), 0);
        if (_pad_enabled) lv_obj_add_state(_pp_sw, LV_STATE_CHECKED);
        else              lv_obj_remove_state(_pp_sw, LV_STATE_CHECKED);
    }
}

// What changes ten times a second: the jog it is sending, the sticks as read,
// the buttons held.  Only while the panel is open.
static void pad_panel_live() {
    static const char *const NAMES[18] = {
        "S", "E", "W", "N", "L1", "R1", "L2", "R2", "L3", "R3",
        "HOME", "SELECT", "START", "CAPTURE", "UP", "DOWN", "LEFT", "RIGHT",
    };
    char buf[96];
    bool here = _pad.connected && _pad_jog_to == pad_target();
    for (int i = 0; i < 4; i++) {
        int v = here ? _pad_jog[i] : 0;
        lv_bar_set_value(_pp_bar[i], v, LV_ANIM_OFF);
        snprintf(buf, sizeof buf, "%+d", v);
        lv_label_set_text(_pp_val[i], buf);
    }
    if (!_pad.connected) {
        lv_label_set_text(_pp_state, _pad.refused[0] ? "" : "Waiting for a controller");
        if (_pad.refused[0]) {
            snprintf(buf, sizeof buf, "Last plugged in, not a controller it reads: %s", _pad.refused);
            lv_label_set_text(_pp_state, buf);
        }
        lv_label_set_text(_pp_raw, "");
        return;
    }
    static uint32_t last_reports = 0, last_ms = 0;
    static unsigned rate = 0;
    uint32_t now = millis();
    if (now - last_ms >= 1000) {
        rate = (unsigned)((_pad.reports - last_reports) * 1000UL / (now - last_ms ? now - last_ms : 1));
        last_reports = _pad.reports;
        last_ms = now;
    }
    snprintf(buf, sizeof buf, "%s, %u reports a second%s", pad_kind_name(_pad.kind), rate,
             _pad_enabled ? "" : "  -  switched off: it moves nothing");
    lv_label_set_text(_pp_state, buf);
    int k = snprintf(buf, sizeof buf, "Sticks  L %+.2f %+.2f   R %+.2f %+.2f   ",
                     _pad.in.lx, _pad.in.ly, _pad.in.rx, _pad.in.ry);
    for (int b = 0; b < 18 && k < (int)sizeof buf - 8; b++)
        if (_pad.in.buttons & (1UL << b)) k += snprintf(buf + k, sizeof buf - k, "%s ", NAMES[b]);
    lv_label_set_text(_pp_raw, buf);
}

// Steps the driven camera through the connected ones.
static void pad_step_cam(int step) {
    uint8_t from = pad_target();
    int next = -1;
    for (int k = 1; k <= 5 && next < 0; k++) {
        int c = (from + step * k + 10) % 5;
        if (_cam[c].connected) next = c;
    }
    if (next < 0 || next == from) return;
    pad_stop();                                   // the old camera stops first
    if (pad_on_detail()) {
        // The same steps as ev_det_cam_select(): the touch jog on the old
        // camera stops, its subject calibration is abandoned, then the switch.
        if (_jog_pan || _jog_tilt || _jog_sl || _jog_zoom) {
            _jog_pan = _jog_tilt = _jog_sl = _jog_zoom = 0;
            flush_jog();
        }
        if (_calib_state != 0)
            to_cam(_detail_cam, CMD_ADD_SUBJECT_ABORT, nullptr, 0);
        _calib_state = 0;
        _calib_slot  = 0xFF;
        det_switch_cam((uint8_t)next);
    }
    _pad_cam = (uint8_t)next;
    pad_light();
    pad_ui_refresh();
}

// Points the controller at camera i: a tap on a Home tile's upper card.  Any
// camera, on or off — an operator's choice, and the pad simply waits while
// that camera is offline.  The camera it was moving stops first.
static void pad_select_cam(uint8_t i) {
    if (i >= 5 || i == _pad_cam) return;
    pad_stop();
    _pad_cam = i;
    Serial.printf("[PAD] CAM %u chosen for the controller\n", _row_cam[i]);
    pad_light();
    pad_ui_refresh();
}

static void ev_tile_pad_select(lv_event_t *e) {
    pad_select_cam((uint8_t)(uintptr_t)lv_event_get_user_data(e));
}

// A speed dial one step, as a tap on it: the dial itself moves when the
// mount's STATUS says it has.
static void pad_speed(uint8_t cam, uint8_t group, int step) {
    uint8_t cur = group == GROUP_PAN_TILT ? _cam[cam].pt_preset : _cam[cam].sl_preset;
    if (!_cam[cam].connected || cur == 0) return;
    if (group == GROUP_SLIDER_ZOOM && !cam_has_slider(cam)) return;   // dormant, as the dial is
    int np = (int)cur + step;
    if (np < 1 || np > 4) return;
    uint8_t payload[2] = { group, (uint8_t)np };
    to_cam(cam, CMD_SET_ACTIVE_PRESET, payload, 2);
}

static void pad_buttons(uint32_t pressed) {
    if (pressed & PAD_BTN_L1) pad_step_cam(-1);
    if (pressed & PAD_BTN_R1) pad_step_cam(+1);
    uint8_t cam = pad_target();
    // The bottom face button (Cross / A): one autofocus, as the crosshair.
    // Not a stick click — R3 goes down by accident in the middle of a pan.
    if (pressed & PAD_BTN_SOUTH) {
        if (cam_autofocus(cam)) Serial.printf("[PAD] autofocus CAM %u\n", _row_cam[cam]);
        else Serial.printf("[PAD] autofocus: CAM %u has no camera linked\n", _row_cam[cam]);
    }
    if (pressed & PAD_BTN_UP)    pad_speed(cam, GROUP_PAN_TILT, +1);
    if (pressed & PAD_BTN_DOWN)  pad_speed(cam, GROUP_PAN_TILT, -1);
    if (pressed & PAD_BTN_RIGHT) pad_speed(cam, GROUP_SLIDER_ZOOM, +1);
    if (pressed & PAD_BTN_LEFT)  pad_speed(cam, GROUP_SLIDER_ZOOM, -1);
}

// PAD_JOG_RATE_HZ, on the LVGL task like every other send to the hub.
static void pad_timer_cb(lv_timer_t *) {
    usb_pad_get(&_pad);
    if (pad_on_detail()) _pad_cam = _detail_cam;  // leaving the detail screen keeps its camera

    if (_pad.connected != _pad_seen) {
        _pad_seen = _pad.connected;
        pad_stop();                               // unplugged mid-move: that camera stops
        // A button held while it is plugged in is not a press.
        _pad_btn_prev = _pad.connected ? _pad.in.buttons : 0;
        // Plugged in while its camera is off: the first one that is on.
        if (_pad.connected && !pad_on_detail() && !_cam[_pad_cam].connected)
            for (int i = 0; i < 5; i++) if (_cam[i].connected) { _pad_cam = (uint8_t)i; break; }
        if (_pad.connected) Serial.printf("[PAD] %s drives CAM %u\n", _pad.name, _row_cam[pad_target()]);
        else                Serial.println("[PAD] controller gone");
        pad_light();
        pad_ui_refresh();
    }

    // The target can change under it — a CAM tab, a screen change, a camera
    // dropping out.  The camera it was moving stops; the marks follow.
    static int shown = -1;
    uint8_t cam = pad_target();
    if (cam != shown) {
        shown = cam;
        if (_pad_jog_to != cam) pad_stop();
        pad_light();
        pad_ui_refresh();
    }

    if (_pad.connected) {
        uint32_t held = _pad.in.buttons;
        uint32_t pressed = held & ~_pad_btn_prev;
        _pad_btn_prev = held;
        if (_pad_enabled && pressed) {
            pad_buttons(pressed);
            cam = pad_target();
            shown = cam;
        }
        bool touch = _jog_pan || _jog_tilt || _jog_sl || _jog_zoom;
        int16_t j[4];
        if (_pad_wait) {
            _pad_wait = false;
            for (float v : { _pad.in.lx, _pad.in.ly, _pad.in.rx, _pad.in.ry })
                if (fabs(v) >= PAD_DEADZONE) _pad_wait = true;
            _pad_map.reset();
        }
        else if (touch)                                _pad_map.reset();   // the finger's jogs rule
        else if (!_pad_enabled || !_cam[cam].connected) pad_stop();
        else if (_pad_map.tick(_pad.in, j))              pad_send_jog(cam, j);
    }

    if (_pp_panel && !lv_obj_has_flag(_pp_panel, LV_OBJ_FLAG_HIDDEN)) {
        static uint8_t div = 0;
        if (++div >= 2) { div = 0; pad_panel_live(); }   // 10 Hz is plenty to read
    }
}

static void ev_pad_open(lv_event_t *) {
    if (!_pp_panel) return;
    pad_ui_refresh();
    pad_panel_live();
    lv_obj_remove_flag(_pp_panel, LV_OBJ_FLAG_HIDDEN);
}
static void ev_pad_close(lv_event_t *) {
    if (_pp_panel) lv_obj_add_flag(_pp_panel, LV_OBJ_FLAG_HIDDEN);
}
static void ev_pad_enable(lv_event_t *e) {
    bool on = lv_obj_has_state((lv_obj_t *)lv_event_get_target(e), LV_STATE_CHECKED);
    if (on == _pad_enabled) return;
    if (!on) pad_stop();
    _pad_enabled = on;
    Serial.printf("[PAD] controller %s\n", on ? "on" : "off");
    pad_light();
    pad_ui_refresh();
}
static void ev_pad_cam(lv_event_t *e) {
    pad_step_cam((int)(intptr_t)lv_event_get_user_data(e));
}

// Built once, on lv_layer_top(), so it floats above whichever screen is active.
static void build_pad_panel() {
    _pp_panel = lv_obj_create(lv_layer_top());
    lv_obj_set_size(_pp_panel, 620, 424);
    lv_obj_center(_pp_panel);
    card_style(_pp_panel, C_SURF, C_ACCENT);
    lv_obj_set_style_border_width(_pp_panel, 2, 0);
    lv_obj_set_style_pad_all(_pp_panel, 16, 0);
    lv_obj_remove_flag(_pp_panel, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(_pp_panel, LV_OBJ_FLAG_HIDDEN);

    lv_obj_t *t = make_label(_pp_panel, "CONTROLLER", &lv_font_montserrat_16, C_ACCENT2);
    lv_obj_set_pos(t, 4, 0);

    lv_obj_t *on_lbl = make_label(_pp_panel, "On", &lv_font_montserrat_12, C_TEXT);
    lv_obj_set_pos(on_lbl, 470, 4);
    _pp_sw = lv_switch_create(_pp_panel);
    lv_obj_set_size(_pp_sw, 60, 28);
    lv_obj_set_pos(_pp_sw, 508, -2);
    lv_obj_add_state(_pp_sw, LV_STATE_CHECKED);
    lv_obj_add_event_cb(_pp_sw, ev_pad_enable, LV_EVENT_VALUE_CHANGED, nullptr);

    _pp_dev = make_label(_pp_panel, "", &lv_font_montserrat_16, C_TEXT);
    lv_obj_set_pos(_pp_dev, 4, 36);
    _pp_state = make_label(_pp_panel, "", &lv_font_montserrat_12, C_DIM);
    lv_obj_set_pos(_pp_state, 4, 60);

    lv_obj_t *d = make_label(_pp_panel, "DRIVES", &lv_font_montserrat_12, C_DIM);
    lv_obj_set_pos(d, 4, 104);
    _pp_cam = make_label(_pp_panel, "CAM 1", &lv_font_montserrat_22, C_DIM);
    lv_obj_set_pos(_pp_cam, 76, 96);
    lv_obj_t *prev = make_button(_pp_panel, LV_SYMBOL_LEFT, C_SURF2, ev_pad_cam, (void *)(intptr_t)-1);
    lv_obj_set_size(prev, 70, 40);
    lv_obj_set_pos(prev, 422, 92);
    lv_obj_t *next = make_button(_pp_panel, LV_SYMBOL_RIGHT, C_SURF2, ev_pad_cam, (void *)(intptr_t)1);
    lv_obj_set_size(next, 70, 40);
    lv_obj_set_pos(next, 502, 92);

    static const char *const AXES[4] = { "PAN", "TILT", "SLIDER", "ZOOM" };
    for (int i = 0; i < 4; i++) {
        int y = 150 + i * 30;
        lv_obj_t *n = make_label(_pp_panel, AXES[i], &lv_font_montserrat_12, C_DIM);
        lv_obj_set_pos(n, 4, y);
        lv_obj_t *bar = lv_bar_create(_pp_panel);
        lv_obj_set_size(bar, 380, 14);
        lv_obj_set_pos(bar, 86, y + 2);
        lv_bar_set_range(bar, -PAD_JOG_FULL, PAD_JOG_FULL);
        lv_bar_set_mode(bar, LV_BAR_MODE_SYMMETRICAL);
        lv_obj_set_style_bg_color(bar, lv_color_hex(C_BORDER), LV_PART_MAIN);
        lv_obj_set_style_bg_opa(bar, LV_OPA_COVER, LV_PART_MAIN);
        lv_obj_set_style_bg_color(bar, lv_color_hex(C_ARC_ACCENT), LV_PART_INDICATOR);
        _pp_bar[i] = bar;
        _pp_val[i] = make_label(_pp_panel, "+0", &lv_font_montserrat_12, C_TEXT);
        lv_obj_set_pos(_pp_val[i], 486, y);
    }
    _pp_raw = make_label(_pp_panel, "", &lv_font_montserrat_10, C_DIM);
    lv_obj_set_pos(_pp_raw, 4, 272);

    lv_obj_t *map = make_label(_pp_panel,
        "Right stick: pan / tilt.   Left stick: slider (left/right), zoom (up/down).\n"
        "L1 / R1: camera.   D-pad up/down: pan/tilt speed,  left/right: slider/zoom speed.\n"
        "Cross / A: autofocus.",
        &lv_font_montserrat_10, C_DIM);
    lv_obj_set_pos(map, 4, 300);

    lv_obj_t *close = make_button(_pp_panel, "CLOSE", C_SURF2, ev_pad_close);
    lv_obj_set_size(close, 110, 40);
    lv_obj_set_pos(close, 462, 340);
}

static void lvgl_task_fn(void *arg) {
    lv_timer_create(la_flash_timer_cb, 500, nullptr);
    _home_timer = lv_timer_create(home_timer_cb, 500, nullptr);
    lv_timer_create(pad_timer_cb, 1000 / PAD_JOG_RATE_HZ, nullptr);   // (P4) the USB controller
    for (;;) {
        if (xSemaphoreTake(_lvgl_mux, portMAX_DELAY)) {

            // ── Execute any pending navigation action ─────────────────────
            // All screen building and lv_scr_load calls happen HERE, outside
            // lv_timer_handler, so the call stack is flat and there is no risk
            // of overflowing the 32 KB task stack due to nested event dispatch.
            if (_pending_action != NavAction::NONE) {
                NavAction act  = _pending_action;
                _pending_action = NavAction::NONE;
                home_close();
                switch (act) {
                case NavAction::GOTO_POSITIONS:
                    if (lv_scr_act() == _scr_config) cfg_save_changes();
                    destroy_detail_screen();
                    destroy_config_screen();
                    destroy_positions_screen();
                    build_positions_screen();
                    refresh_positions_slots();
                    refresh_positions_dials();
                    lv_obj_update_layout(_scr_positions);
                    lv_scr_load(_scr_positions);
                    break;
                case NavAction::GOTO_CONFIG:
                    destroy_detail_screen();
                    destroy_positions_screen();
                    _cfg_cam = first_row();
                    if (!_scr_config) build_config_screen();
                    if (!_row_cam[_cfg_cam]) cfg_show_page(true);     // no cameras: the mounts
                    lv_obj_update_layout(_scr_config);
                    lv_scr_load(_scr_config);
                    cfg_ask();
                    break;
                case NavAction::GOTO_STATUS_FROM_POSITIONS:
                    if (lv_scr_act() == _scr_config) cfg_save_changes();
                    lv_scr_load(_scr_status);
                    destroy_positions_screen();
                    destroy_config_screen();
                    if (!_scr_detail) {
                        build_detail_screen();
                        lv_obj_update_layout(_scr_detail);
                        refresh_detail_slots();
                        refresh_detail_dials();
                    }
                    break;
                case NavAction::GOTO_STATUS_FROM_CONFIG:
                    cfg_save_changes();        // sliders still exist, save first
                    lv_scr_load(_scr_status);
                    destroy_config_screen();
                    if (!_scr_detail) {
                        build_detail_screen();
                        lv_obj_update_layout(_scr_detail);
                        refresh_detail_slots();
                        refresh_detail_dials();
                    }
                    break;
                case NavAction::OPEN_DETAIL: {
                    uint8_t idx = _pending_cam;
                    if (!_scr_detail) {
                        build_detail_screen();
                        lv_obj_update_layout(_scr_detail);
                    }
                    det_switch_cam(idx);
                    lv_scr_load(_scr_detail);
                    break;
                }
                case NavAction::DETAIL_BACK:
                    if (_calib_state != 0)
                        to_cam(_detail_cam, CMD_ADD_SUBJECT_ABORT, nullptr, 0);
                    _calib_state = 0;
                    _calib_slot  = 0xFF;
                    det_cancel_set();
                    det_cancel_clear();
                    lv_scr_load(_scr_status);
                    break;
                case NavAction::DISCONNECT_RETURN:
                    lv_scr_load(_scr_status);
                    break;
                default: break;
                }
            }

            // ── Legacy _pending_screen (public API disconnect path) ───────
            if (_pending_screen) {
                lv_scr_load(_pending_screen);
                _pending_screen = nullptr;
            }

            // ── Pending look-at subject refresh ───────────────────────────
            // hub_ui_notify_look_at_status() writes _active_la_subject[] and
            // sets this flag from loop() (core 0) without taking the mutex.
            // We apply the refresh here, inside the mutex, so there is no
            // contention and no 100 ms timeout risk.
            //
            // Targeted refresh: only update the 8 subject border colours per
            // look-at mount row that actually changed.  The full
            // refresh_positions_slots() marks all 50 buttons dirty (~350 LVGL
            // style calls) and drives a full-screen re-render every time; the
            // targeted path makes ≤ 8 border-colour calls per look-at mount
            // and only touches the currently active screen.
            // ── Slot updates that could not take the mutex ───────────────
            // hub_ui_update_slots() stages and flags rather than blocking, so
            // anything it could not apply is applied here, inside the mutex we
            // already hold.  Without this the update is simply lost and the
            // screen shows the mount's previous state until some later update
            // happens to win the lock.
            for (int i = 0; i < 5; i++)
                if (_slots_dirty[i]) apply_slots_locked(i);

            if (_la_refresh_pending) {
                _la_refresh_pending = false;
                lv_obj_t *active_scr = lv_scr_act();

                if (active_scr == _scr_positions && _scr_positions) {
                    // Update only the subject slot border colours — leave bg,
                    // label, and non-look-at rows completely untouched.
                    for (int i = 0; i < 5; i++) {
                        if (!cam_is_look_at(i)) continue;
                        uint16_t occ = _slots[i].slot_occupied;
                        for (int s = 0; s < 10; s++) {
                            lv_obj_t *btn = _pos_slot_btn[i][s];
                            if (!btn) continue;
                            uint32_t bc;
                            if (s >= 8) {
                                // Arrow buttons (◀ = slot 8, ▶ = slot 9)
                                int8_t arr = _la_arrow_state[i];
                                bool moving = (arr == 0 && s == 8) || (arr == 1 && s == 9);
                                bool done   = (arr == 2 && s == 8) || (arr == 3 && s == 9);
                                if (moving)
                                    bc = _la_flash_on ? C_BTN_BORDER_TGT : C_BORDER;
                                else if (done)
                                    bc = C_BTN_BORDER_AT;    // green  — arrived
                                else
                                    bc = C_BORDER;            // grey   — idle
                            } else {
                                bc = (s == (int)_active_la_subject[i]) ? C_BTN_BORDER_AT :
                                     ((occ & (1u << s))                ? C_BTN_BORDER_OCC :
                                                                         C_BTN_BORDER_EMPTY);
                            }
                            lv_obj_set_style_border_color(btn, lv_color_hex(bc), 0);
                        }
                    }
                } else if (active_scr == _scr_detail && _scr_detail) {
                    refresh_detail_slots();
                } else {
                    // Home / status screen — refresh tile dot colours.
                    for (int i = 0; i < 5; i++) {
                        // Never repaint slots for an offline camera — its _slots
                        // data may be stale and would show phantom saved-position dots.
                        if (!_cam[i].connected || !cam_is_look_at(i) || !_tile_slot[i][0]) continue;
                        const TileSlots &sl = _slots[i];
                        for (int s = 0; s < 10; s++) {
                            uint16_t bit = (uint16_t)(1u << s);
                            lv_color_t col;
                            if (s >= 8) {
                                // Arrow dots — reflect look-at move direction state.
                                int8_t arr = _la_arrow_state[i];
                                bool arr_m = (arr == 0 && s == 8) || (arr == 1 && s == 9);
                                bool arr_d = (arr == 2 && s == 8) || (arr == 3 && s == 9);
                                col = lv_color_hex(arr_m ? (_la_flash_on ? C_SLOT_TGT : C_SLOT_EMPTY) :
                                                   arr_d ? C_SLOT_AT  : C_SLOT_EMPTY);
                            } else if (s == (int)_active_la_subject[i])
                                col = lv_color_hex(C_SLOT_AT);
                            else if (sl.slot_occupied & bit)
                                col = lv_color_hex(C_SLOT_OCC);
                            else
                                col = lv_color_hex(C_SLOT_EMPTY);
                            lv_obj_set_style_bg_color(_tile_slot[i][s], col, 0);
                        }
                    }
                }
            }

            // ── On-air marks ──────────────────────────────────────────────
            air_tick();

            // ── Home Zoom, Home Slider, Ref 0/0 ───────────────────────────
            home_tick();

            // ── A camera's settings that have not come: ask again ─────────
            // The question or the answer was lost, or the mount has only just come on.
            if (_scr_config && lv_scr_act() == _scr_config && !_cfg_known && !_cfg_on_mounts &&
                    _cam[_cfg_cam].connected && millis() - _cfg_asked_ms >= CFG_ASK_AGAIN_MS)
                cfg_ask();

            // ── Pairing UI (stage 3) — actions + hub messages ─────────────
            if (_mp_act_forget) {
                uint8_t cam = _mp_act_forget;
                _mp_act_forget = 0;
                disp_send_raw(DISP_MSG_PAIR_FORGET, &cam, 1);
                // hub replies with a MOUNT_TABLE push → row refreshes below
            }
            {
                // At a new table or new counts, and once a second for the signal.
                static uint32_t _mp_last_ms = 0;
                if (_mounts_table_pending || millis() - _mp_last_ms >= 1000) {
                    _mounts_table_pending = false;
                    _mp_last_ms = millis();
                    mounts_page_refresh();
                }
            }
            if (_pc_show_pending) {
                _pc_show_pending = false;
                conflict_panel_fill();
                lv_obj_remove_flag(_pc_panel, LV_OBJ_FLAG_HIDDEN);
            }
            if (_pc_clear_pending) {
                _pc_clear_pending = false;
                lv_obj_add_flag(_pc_panel, LV_OBJ_FLAG_HIDDEN);
            }
            if (_mp_act_decide >= 0) {
                uint8_t buf[8];
                buf[0] = _pc_cam;
                buf[1] = (uint8_t)_mp_act_decide;
                memcpy(buf + 2, _pc_new, 6);
                _mp_act_decide = -1;
                disp_send_raw(DISP_MSG_PAIR_DECIDE, buf, 8);
                lv_obj_add_flag(_pc_panel, LV_OBJ_FLAG_HIDDEN);
            }

            // ── Uniform health telemetry (display node) ───────────────────
            // Worst gap between LVGL task iterations is exactly the signal
            // that matters here — it is what froze in the old UI-lockup bug.
            // Sent over the display UART; the hub wraps it into CMD_HEALTH
            // (sender 0xFD) for the PC log.
            {
                static uint32_t _prev_tick_ms   = 0;
                static uint16_t _tick_max_ms    = 0;
                static uint32_t _health_last_ms = 0;
                static uint32_t _health_anom_ms = 0;
                static bool     _health_first   = false;

                uint32_t nowh = millis();
                if (_prev_tick_ms) {
                    uint32_t gap = nowh - _prev_tick_ms;
                    if (gap > _tick_max_ms)
                        _tick_max_ms = (gap > 65535) ? 65535 : (uint16_t)gap;
                }
                _prev_tick_ms = nowh;

                uint32_t free_heap = (uint32_t)esp_get_free_heap_size();
                bool anomaly = (!_health_first && nowh > 3000) ||
                               (free_heap < HEALTH_LOW_HEAP_BYTES) ||
                               (_tick_max_ms > HEALTH_LOOP_STALL_MS);
                bool periodic = (nowh - _health_last_ms >= HEALTH_INTERVAL_MS);
                if ((anomaly && nowh - _health_anom_ms >= HEALTH_ANOMALY_GAP_MS)
                        || periodic) {
                    PayloadHealth h = {};
                    h.node_type     = HEALTH_NODE_DISPLAY;
                    h.reset_reason  = (uint8_t)esp_reset_reason();
                    h.uptime_s      = nowh / 1000UL;
                    h.free_heap     = free_heap;
                    h.min_free_heap = (uint32_t)esp_get_minimum_free_heap_size();
                    h.loop_max_ms   = _tick_max_ms;
                    h.tx_fail       = 0;
                    h.rssi          = 0;
                    h.flags         = (anomaly && !periodic) ? 0x01 : 0x00;
                    h.node_u32      = 0;
                    const FwInfo fw = fw_info_now(FW_KIND_P4DISPLAY, FW_VERSION_P4DISPLAY,
                                                  FW_BUILT);
                    uint8_t p[24 + HEALTH_FW_LEN];
                    encode_health_payload(p, &h);
                    encode_fw_info(p + 24, &fw);
                    disp_send_raw(DISP_MSG_HEALTH, p, sizeof(p));
                    _health_last_ms = nowh;
                    _tick_max_ms    = 0;
                    _health_first   = true;
                    if (anomaly) _health_anom_ms = nowh;
                }
            }

            uint32_t delay_ms = lv_timer_handler();
            xSemaphoreGive(_lvgl_mux);
            vTaskDelay(pdMS_TO_TICKS(delay_ms < 1 ? 1 : delay_ms > 5 ? 5 : delay_ms));
        }
    }
}

// ============================================================
//  Public API
// ============================================================

void hub_display_init(hub_send_fn_t send_cb) {
    Serial.println(FW_MARK("p4display", FW_VERSION_P4DISPLAY));
    Serial.println("[DISP] hub_display_init start");
    _send_cb  = send_cb;
    _lvgl_mux = xSemaphoreCreateMutex();
    place_load();

    Serial.println("[DISP] init_hardware...");
    init_hardware();
    Serial.println("[DISP] init_lvgl...");
    init_lvgl();
    Serial.println("[DISP] build_status_screen...");
    build_status_screen();
    Serial.println("[DISP] status screen built");

    lv_scr_load(_scr_status);
    Serial.println("[DISP] lv_refr_now...");
    lv_refr_now(lv_display_get_default());
    Serial.println("[DISP] lv_refr_now done");
    board_backlight(100);   // (P4) lit once there is a first picture, never a blank one

    Serial.println("[DISP] build_detail_screen...");
    build_detail_screen();
    Serial.println("[DISP] detail screen built");

    build_pairing_overlays();   // the conflict prompt (lv_layer_top)
    build_pad_panel();          // (P4) the USB controller's panel (lv_layer_top)
    build_home_popup();         // over all of these

    Serial.printf("[DISP] free heap before task: %u bytes\n", esp_get_free_heap_size());
    Serial.flush();   // drain USB CDC so LVGL task output isn't dropped
    Serial.println("[DISP] starting LVGL task (static stack)...");
    _lvgl_task_handle = xTaskCreateStaticPinnedToCore(
        lvgl_task_fn, "lvgl",
        LVGL_TASK_STACK_WORDS,   // words (4 KB × 4 = 16 KB), static BSS allocation
        nullptr, 2,
        _lvgl_task_stack, &_lvgl_task_static_buf, 1);
    Serial.printf("[DISP] LVGL task: %s\n", _lvgl_task_handle ? "OK" : "FAILED");
    Serial.println("[DISP] hub_display_init complete");
}

// How long a tile the hub has stopped updating stays lit.  The hub is the one
// that decides a mount has gone — after MOUNT_PRESENCE_TIMEOUT_MS of silence —
// and says so with SET_DISCONNECTED, then repeats it every 5 s for every mount
// it considers offline (the reconciliation sweep in esp32_hub_eth.ino).  So
// this is only for a hub that has stopped talking to the display, and it waits
// out the hub's verdict and one repeat of it.
//
// It was 5000 ms, from when mounts streamed STATUS many times a second.  An idle
// mount now sends one every MOUNT_STATUS_REFRESH_MS — also 5 s — so a single
// late or lost STATUS, or an update dropped while LVGL held its mutex, blanked a
// working mount's tile for a second while the hub and the PC saw nothing wrong
// (the 2026-10-09 concert).  The third timeout that the 5 s refresh broke.
#define CAM_STALE_MS  (MOUNT_PRESENCE_TIMEOUT_MS + 5000UL)

// ============================================================
//  Where this display is, and with it which cameras it shows
// ============================================================

static Location _loc_in[LOC_MAX];          // what the hub has said: loop()'s own...
static uint8_t  _loc_in_there = 0;
static bool     _loc_news     = false;     // ...and it is not on the screens yet

// The hub says all this at its own start, too: this display can be on before it or after.
#define LOC_ASK_MS  3000UL     // asked again this often until they are all in, and not for
#define LOC_ASKS    10         // ever: a hub from before the locations never says
static uint32_t _loc_asked_ms = 0;
static uint8_t  _loc_asks     = 0;

// Nothing of row i's mount stays: it is offline, or the row is another camera's now.  The
// caller holds the mutex.
static void row_clear(int i);

// Nothing is heard of a camera's mount any more, wherever it is.  When it is back it may
// have been switched off, and have other firmware.
static void link_gone(uint8_t cam) {
    _link[cam - 1].on   = false;
    _lanc_zoom[cam - 1] = LANC_NOT_SAID;
    HomingLock lock;
    _homing[cam - 1] = Homing();
}

// The five cameras are these from now on: another location was chosen, or its cameras
// were changed in one of the apps.  A row that keeps its camera keeps everything.  On
// loop(), with the mutex held.
static void set_rows(const uint8_t cams[5]) {
    uint8_t other = 0;                      // the rows that change, as bits
    for (int i = 0; i < 5; i++) if (cams[i] != _row_cam[i]) other |= (uint8_t)(1u << i);
    if (!other) return;

    // What is moving from here stops first, while its row is still that camera's.  A
    // finger or a stick that is held moves nobody until it has been let go once.
    if (other >> _pad_jog_to & 1) pad_stop();
    _pad_wait = true;
    if ((other >> _detail_cam & 1) && _calib_state != 0)
        to_cam(_detail_cam, CMD_ADD_SUBJECT_ABORT, nullptr, 0);
    for (lv_indev_t *d = lv_indev_get_next(nullptr); d; d = lv_indev_get_next(d))
        lv_indev_wait_release(d);

    for (int i = 0; i < 5; i++) {
        if (!(other >> i & 1)) continue;
        row_clear(i);                       // it leaves that camera's screen, too
        _slots_dirty[i]       = false;
        _active_la_subject[i] = _la_arrow_state[i] = -1;
        _subject_mask[i]      = 0;
        _cam[i]               = CamStatus();
    }
    memcpy(_row_cam, cams, 5);
    Serial.printf("[DISP] cameras here: %u %u %u %u %u\n", cams[0], cams[1], cams[2], cams[3], cams[4]);

    for (int i = 0; i < 5; i++) if (other >> i & 1) row_show(i);
    if (_scr_positions) _pending_action = NavAction::GOTO_POSITIONS;       // built anew
    if (_scr_config && (other >> _cfg_cam & 1)) {
        cfg_next_cam(_row_cam[_cfg_cam] ? _cfg_cam : first_row());         // the LVGL task asks it
        cfg_show_page(_cfg_on_mounts || !_row_cam[_cfg_cam]);
    }
    if (!_row_cam[_pad_cam]) _pad_cam = first_row();
    pad_light();
    pad_ui_refresh();
    // Those that are on say how they are at once, not with their next STATUS.
    for (int i = 0; i < 5; i++)
        if ((other >> i & 1) && _row_cam[i] && _link[_row_cam[i] - 1].on)
            to_cam(i, CMD_GET_STATUS, nullptr, 0);
}

// On loop(), every pass: a location chosen on the screen, and what the hub has said.
static void location_tick(uint32_t now) {
    bool all_in = _loc_in_there != 0;
    for (int n = 0; n < LOC_MAX; n++) if (_loc_in_there >> n & 1 && !_loc_in[n].used) all_in = false;

    const int8_t chosen = _mp_act_here;
    if ((_loc_news && all_in) || chosen >= 0) {
        if (!xSemaphoreTake(_lvgl_mux, 0)) return;            // the next pass, then
        if (_loc_news && all_in) {
            for (int n = 0; n < LOC_MAX; n++) _place[n] = _loc_in[n];
            _there    = _loc_in_there;
            _loc_news = false;
        }
        if (chosen >= 0) {
            _here        = (uint8_t)chosen;
            _mp_act_here = -1;
            Serial.printf("[DISP] this display is at %s\n", place_name(_here));
        }
        static const uint8_t NONE[5] = {};
        if (_there) set_rows(place_gone() ? NONE : _place[_here].cam);
        if (_home_none) lv_label_set_text(_home_none, no_cams_text());
        if (_pos_none)  lv_label_set_text(_pos_none, no_cams_text());
        top_place_refresh();
        mounts_page_places();
        mounts_page_refresh();
        xSemaphoreGive(_lvgl_mux);
        place_keep();
    } else if (!all_in && _loc_asks < LOC_ASKS && (!_loc_asks || now - _loc_asked_ms >= LOC_ASK_MS)) {
        if (!xSemaphoreTake(_lvgl_mux, 0)) return;            // the LVGL task sends as well
        disp_send_raw(DISP_MSG_GET_MOUNT_TABLE, nullptr, 0);
        xSemaphoreGive(_lvgl_mux);
        _loc_asked_ms = now;
        _loc_asks++;
    }
}

void hub_ui_update_location(const uint8_t *p, uint8_t len) {
    if (len < 2 + LOC_CAMS || p[0] >= LOC_MAX) return;
    Location &l = _loc_in[p[0]];
    l = Location();
    l.used = true;
    for (int i = 0; i < LOC_CAMS; i++) l.cam[i] = p[2 + i] <= NUM_MOUNTS ? p[2 + i] : 0;
    const int n = len - (2 + LOC_CAMS);
    memcpy(l.name, p + 2 + LOC_CAMS, n < LOC_NAME_LEN ? n : LOC_NAME_LEN);
    _loc_in_there = p[1];
    for (int i = 0; i < LOC_MAX; i++) if (!(p[1] >> i & 1)) _loc_in[i].used = false;
    _loc_news     = true;
    _loc_asks     = 1;                     // it does say: one that got lost is asked for
    _loc_asked_ms = millis();
}

void hub_ui_tick() {
    // lv_timer_handler() is driven by lvgl_task_fn — no LVGL work here.
    //
    // Staleness sweep: a cam tile is cleared by SET_DISCONNECTED from the hub,
    // which can be lost (this side drops it if the LVGL mutex is busy >100 ms)
    // or never come (a hub that has stopped).  A lost clear used to latch a
    // phantom "connected" tile forever — the ghost cam3 0 dBm/JOGGING bug — so
    // a tile not refreshed for CAM_STALE_MS is cleared here as well.
    static uint32_t _last_stale_check_ms = 0;
    uint32_t now = millis();
    location_tick(now);
    if (now - _last_stale_check_ms < 1000) return;
    _last_stale_check_ms = now;
    for (int i = 0; i < 5; i++) {
        if (_cam[i].connected && now - _cam[i].last_seen_ms > CAM_STALE_MS)
            hub_ui_set_disconnected(_row_cam[i]);
    }
    for (int m = 0; m < NUM_MOUNTS; m++)
        if (_link[m].on && now - _link[m].ms > CAM_STALE_MS) link_gone((uint8_t)(m + 1));
}

void hub_ui_update_cam(uint8_t mount_id,
                       uint8_t state, uint8_t flags, int8_t rssi,
                       uint8_t cam_flags, uint8_t sat, uint8_t run) {
    if (mount_id < 1 || mount_id > NUM_MOUNTS) return;
    _link[mount_id - 1] = { millis(), rssi, sat, true };
    const int i = row_of(mount_id);
    if (i < 0) return;                      // at another location
    if (!xSemaphoreTake(_lvgl_mux, pdMS_TO_TICKS(100))) return;

    // Snapshot old values before overwriting — used to gate LVGL calls so we
    // only touch the render tree when something actually changed.  When the
    // mount is idle for hours this drops from ~10 LVGL calls/STATUS to zero.
    bool    was_linked      = _cam[i].cam_linked;
    bool    was_connected   = _cam[i].connected;
    uint8_t old_state       = _cam[i].state;
    uint8_t old_flags       = _cam[i].flags;
    int8_t  old_rssi        = _cam[i].rssi;
    uint8_t old_sat         = _cam[i].sat;
    uint8_t old_run         = _cam[i].run;
    bool look_at_changed    = (old_flags & FLAG_LOOK_AT_MODE) != (flags & FLAG_LOOK_AT_MODE);

    _cam[i].connected    = true;
    _cam[i].state        = state;
    _cam[i].flags        = flags;
    _cam[i].rssi         = rssi;
    _cam[i].cam_linked   = (cam_flags & DISP_CAM_BLE_LINKED) != 0;
    _cam[i].sat          = sat;
    _cam[i].run          = run;
    _cam[i].last_seen_ms = millis();   // feeds the staleness sweep in hub_ui_tick()

    // A camera pairing or dropping is the only thing that changes whether the
    // Focus button belongs on screen, and it only matters for the camera whose
    // detail screen is open.
    if (_cam[i].cam_linked != was_linked && _detail_cam == i) _detail_refresh_focus();
    // RUN follows the mount's own report of its run, for the camera on screen.
    if (_cam[i].run != old_run && _detail_cam == i) det_refresh_run();
    // And the Positions screen's crosshair, for any row: a camera linking or
    // dropping, or its mount coming back.
    if (_cam[i].cam_linked != was_linked || !was_connected) pos_focus_refresh(i);

    bool state_changed = !was_connected || (old_state != state) || (old_flags != flags);
    // The route rides on the RSSI line, so a mount roaming to another satellite
    // has to redraw it even when the signal number has not moved.
    bool rssi_changed  = !was_connected || (old_rssi  != rssi) || (old_sat != sat);

    // First connect: set all static "CONNECTED" elements once.
    if (!was_connected) {
        lv_obj_set_style_bg_color(_tile_dot[i], lv_color_hex(C_GREEN_LIT), 0);
        lv_label_set_text(_tile_cstat[i], "CONNECTED");
        lv_obj_set_style_text_color(_tile_cstat[i], lv_color_hex(C_GREEN_LIT), 0);
    }

    // State / motion — only update border and label when state or flags change.
    if (state_changed) {
        tile_border_refresh(i);
        lv_label_set_text(_tile_state[i], state_name(state));
        lv_obj_set_style_text_color(_tile_state[i],
            lv_color_hex(state == STATE_ERROR   ? C_RED_LIT :
                         state >= STATE_JOGGING ? C_ORANGE  : C_DIM), 0);
    }

    // RSSI — only update text when value changed; only update colour when
    // threshold band changes (green/amber/red).
    if (rssi_changed) {
        char via[20];
        sat_suffix(sat, via, sizeof(via), 9);
        char rssi_buf[32];
        snprintf(rssi_buf, sizeof(rssi_buf), "%d dBm%s", (int)rssi, via);
        lv_label_set_text(_tile_rssi[i], rssi_buf);

        uint32_t rssi_col     = (rssi     >= -65) ? C_GREEN_LIT :
                                (rssi     >= -75) ? C_ORANGE    : C_RED_LIT;
        uint32_t old_rssi_col = (old_rssi >= -65) ? C_GREEN_LIT :
                                (old_rssi >= -75) ? C_ORANGE    : C_RED_LIT;
        if (!was_connected || rssi_col != old_rssi_col)
            lv_obj_set_style_text_color(_tile_rssi[i], lv_color_hex(rssi_col), 0);
    }

    // Restore look-at arrow state from limit flags on power-on / reconnect.
    // Only acts when the arrow is in the unknown-idle state (-1) so it never
    // overwrites an active flash (0/1) or an already-known green (2/3).
    // The AT_MIN/AT_MAX seeding that used to sit here is gone: slot_at bits 8/9
    // carry the fact outright, on every STATUS, so there is no unknown-idle
    // state left to guess at on a fresh boot.

    // If Look-at mode toggled, clear the active subject selection and refresh
    // whichever position view is currently open.
    if (look_at_changed) {
        _active_la_subject[i] = -1;
        if (_scr_detail && _detail_cam == i)
            refresh_detail_slots();
        if (_scr_positions)
            refresh_positions_slots();
    }

    xSemaphoreGive(_lvgl_mux);
}

// Names change when a satellite introduces itself or drops off, which is rare
// and cheap to redraw wholesale — both surfaces that show a name are rebuilt
// from _cam[] anyway.
void hub_ui_update_sat_names(const uint8_t *names, uint8_t len) {
    if (!xSemaphoreTake(_lvgl_mux, pdMS_TO_TICKS(100))) return;
    memset(_sat_name, 0, sizeof(_sat_name));
    for (int i = 0; i < SAT_SLOTS; i++) {
        int off = i * SAT_NAME_LEN;
        if (off + SAT_NAME_LEN > len) break;
        memcpy(_sat_name[i], names + off, SAT_NAME_LEN);
        _sat_name[i][SAT_NAME_LEN - 1] = 0;
    }
    // The RSSI line carries the name, so every connected tile is stale now.
    for (int i = 0; i < 5; i++) {
        if (!_cam[i].connected) continue;
        char via[20];
        sat_suffix(_cam[i].sat, via, sizeof(via), 9);
        char buf[32];
        snprintf(buf, sizeof(buf), "%d dBm%s", (int)_cam[i].rssi, via);
        lv_label_set_text(_tile_rssi[i], buf);
    }
    mounts_page_refresh();
    xSemaphoreGive(_lvgl_mux);
}

void hub_ui_set_disconnected(uint8_t mount_id) {
    if (mount_id < 1 || mount_id > NUM_MOUNTS) return;
    link_gone(mount_id);
    const int i = row_of(mount_id);
    // Idempotence gate: the hub re-sends SET_DISCONNECTED for offline mounts
    // every 5 s (reconciliation sweep) — skip the LVGL re-render when the tile
    // is already showing OFFLINE.
    if (i < 0 || !_cam[i].connected) return;
    if (!xSemaphoreTake(_lvgl_mux, pdMS_TO_TICKS(100))) return;
    row_clear(i);
    xSemaphoreGive(_lvgl_mux);
}

static void row_clear(int i) {
    _cam[i].connected = false;
    if (i == _home_row) home_close();
    if (i == _cfg_cam)  _ref = REF_REST;
    pos_focus_refresh(i);   // an offline mount's crosshair goes grey
    // Nothing is known of an offline mount's run: RUN reads RUN, and a tap
    // says OFFLINE.  Its next UPDATE_CAM says what it is doing.
    _cam[i].run = DISP_RUN_UNKNOWN;
    if (_detail_cam == i) det_refresh_run();

    tile_border_refresh(i);
    lv_obj_set_style_bg_color(_tile_dot[i], lv_color_hex(C_DIM), 0);
    lv_label_set_text(_tile_cstat[i], "OFFLINE");
    lv_obj_set_style_text_color(_tile_cstat[i], lv_color_hex(C_DIM), 0);
    lv_label_set_text(_tile_state[i], "");
    lv_label_set_text(_tile_rssi[i], "");

    _cam[i].pt_preset = 0;
    _cam[i].sl_preset = 0;
    update_tile_dial(&_tile_pt_dial[i], 0);
    update_tile_dial(&_tile_sl_dial[i], 0);
    update_tile_dial(&_pos_pt_dial[i], 0);
    update_tile_dial(&_pos_sl_dial[i], 0);

    for (int s = 0; s < 10; s++)
        lv_obj_set_style_bg_color(_tile_slot[i][s], lv_color_hex(C_SLOT_EMPTY), 0);

    // Clear the stale slot DATA and flags too — not just the visual tiles.
    // Otherwise a periodic re-render (the look-at flash keys on cam_is_look_at(),
    // which reads _cam[i].flags) repaints phantom saved-position dots from this
    // leftover data for a camera that's been offline for months.  Both are
    // repopulated by hub_ui_update_cam() the moment the mount reconnects.
    _slots[i]     = {};
    _cam[i].flags = 0;

    // If the detail screen for this camera is currently displayed, return to
    // the main status screen — there is nothing useful to show for an offline mount.
    if (lv_scr_act() == _scr_detail && _detail_cam == (uint8_t)i) {
        if (_jog_pan || _jog_tilt || _jog_sl || _jog_zoom) {
            _jog_pan = _jog_tilt = _jog_sl = _jog_zoom = 0;
            flush_jog();
        }
        _calib_state = 0;
        _calib_slot  = 0xFF;
        det_cancel_set();
        det_cancel_clear();
        _pending_action = NavAction::DISCONNECT_RETURN;   // task loop handles lv_scr_load
    }
}

void hub_ui_update_preset(uint8_t mount_id, uint8_t pt_preset, uint8_t sz_preset) {
    const int i = row_of(mount_id);
    if (i < 0) return;
    // Ignore preset updates for a camera we don't believe is connected.  The hub
    // emits disp_update_preset() on every JOG (incl. to the PC's default-selected
    // mount), so without this gate a jog aimed at an offline camera leaves a
    // phantom dial value that never clears (SET_DISCONNECTED is only sent for
    // cameras that were previously seen).  A real camera is marked connected by
    // hub_ui_update_cam() before its presets arrive, so this never suppresses a
    // legitimate update.
    if (!_cam[i].connected) return;
    if (!xSemaphoreTake(_lvgl_mux, pdMS_TO_TICKS(100))) return;
    _cam[i].pt_preset = pt_preset;
    _cam[i].sl_preset = sz_preset;
    update_tile_dial(&_tile_pt_dial[i], pt_preset);
    // Slider-less mount → slider dial dormant, same as the positions/detail
    // screens.  (Must gate here too: the home-screen dial is updated by this
    // function, not by refresh_positions_dials/refresh_detail_dials.)
    update_tile_dial(&_tile_sl_dial[i], cam_has_slider(i) ? sz_preset : 0);
    if (lv_scr_act() == _scr_detail && _detail_cam == (uint8_t)i)
        refresh_detail_dials();
    if (_scr_positions && lv_scr_act() == _scr_positions)
        refresh_positions_dials();
    xSemaphoreGive(_lvgl_mux);
}


// Caller must hold _lvgl_mux.
static void apply_slots_locked(int i) {
    uint16_t slot_occupied = _slots_in[i].occ;
    uint16_t slot_at       = _slots_in[i].at;
    uint8_t  target_slot   = _slots_in[i].tgt;
    uint8_t  state         = _slots_in[i].state;
    _slots_dirty[i] = false;

    // Snapshot old slot values before overwriting.
    bool     la        = cam_is_look_at(i);
    uint16_t old_occ   = _slots[i].slot_occupied;
    uint16_t old_at    = _slots[i].slot_at;
    uint8_t  old_tgt   = _slots[i].target_slot;
    uint8_t  old_state = _slots[i].state;
    bool slots_changed = (slot_occupied != old_occ || slot_at != old_at ||
                          target_slot   != old_tgt || state   != old_state);
    _slots[i] = { slot_occupied, slot_at, target_slot, state };

    if (la) {
        // Arrow state from target_slot, which the MOUNT sets when a look-at
        // move genuinely starts and clears when the controller releases the
        // axes (arrival, E-stop or abort alike).  It used to be fed by
        // hub_ui_notify_la_move_dir() from CMD_LA_MOVE_DIR — the hub echoing
        // the command it had just relayed — so a press lost on the radio left
        // an arrow flashing here for a move that never ran, with nothing able
        // to correct it.  Deriving it from the relayed STATUS means the
        // display cannot show motion the mount is not reporting.
        // Green comes from the mount now.  slot_at bits 8/9 report that the
        // slider IS parked at that end of the rail, so the arrow clears when it
        // leaves — however it was moved.  Latching "a move finished" could only
        // ever reflect moves this display had watched.
        int8_t want;
        if      (target_slot == TARGET_SLOT_LA_MIN)         want = 0;   // ◀ moving
        else if (target_slot == TARGET_SLOT_LA_MAX)         want = 1;   // ▶ moving
        else if (slot_at & (1u << SLOT_LA_LEFT_END))        want = 2;   // ◀ at end
        else if (slot_at & (1u << SLOT_LA_RIGHT_END))       want = 3;   // ▶ at end
        else                                                want = -1;  // away from both
        if (want != _la_arrow_state[i]) {
            _la_arrow_state[i]  = want;
            _la_refresh_pending = true;
        }
        // No jog special-case any more.  It existed to clear a stale "moving"
        // arrow, and had to carefully avoid clearing green because a brief
        // post-move deceleration jog would have wiped a correct indicator.
        // Both cases now follow from the mount's own report.
    }
    // Only push LVGL updates when slot data actually changed.  When the mount
    // is idle for hours these values are constant, reducing LVGL work from
    // ~40 calls/STATUS to zero and preventing progressive heap fragmentation.
    if (slots_changed) {
        for (int s = 0; s < 10; s++) {
            uint16_t bit = (uint16_t)(1u << s);
            lv_color_t col;
            // In LA mode: green = currently tracked subject; slots 8-9 = ◀/▶ arrow dots.
            // In normal mode: green = physically at that stored position (slot_at).
            bool is_active = la ? (s < 8 && s == (int)_active_la_subject[i])
                                : ((slot_at & bit) && (slot_occupied & bit));
            if (la && s >= 8) {
                // Arrow dots — reflect look-at move direction state.
                int8_t arr = _la_arrow_state[i];
                bool arr_moving = (arr == 0 && s == 8) || (arr == 1 && s == 9);
                bool arr_done   = (arr == 2 && s == 8) || (arr == 3 && s == 9);
                col = lv_color_hex(arr_moving ? (_la_flash_on ? C_SLOT_TGT : C_SLOT_EMPTY) :
                                   arr_done   ? C_SLOT_AT  : C_SLOT_EMPTY);
            } else if (target_slot != 0xFF && s == (int)target_slot &&
                    state == STATE_MOVING_TO_POS)
                col = lv_color_hex(_la_flash_on ? C_SLOT_TGT : C_SLOT_EMPTY);  // flash, don't sit solid
            else if (is_active)
                col = lv_color_hex(C_SLOT_AT);
            else if (slot_occupied & bit)
                col = lv_color_hex(C_SLOT_OCC);
            else
                col = lv_color_hex(C_SLOT_EMPTY);
            lv_obj_set_style_bg_color(_tile_slot[i][s], col, 0);
        }

        // Refresh the detail screen only when slot data changed.  Calling
        // refresh_detail_slots() unconditionally at 50 Hz was the primary cause
        // of progressive ESP32 heap fragmentation that froze the UI after hours.
        if (_scr_detail && _detail_cam == (int)i)
            refresh_detail_slots();

        // ...and the Positions screen, which was previously never repainted from
        // here — so its borders only updated when the page was opened, and a
        // recall's amber "moving" / green "arrived" transitions were invisible.
        // Only this camera's row, for the same cost reason as above.
        if (_scr_positions && lv_scr_act() == _scr_positions)
            refresh_positions_row((int)i);
    }

}

void hub_ui_update_slots(uint8_t mount_id, uint16_t slot_occupied,
                         uint16_t slot_at, uint8_t target_slot, uint8_t state) {
    const int i = row_of(mount_id);
    if (i < 0) return;
    // Same gate as hub_ui_update_preset(): ignore slot data for a camera we
    // don't believe is connected, so stray/stale frames can't paint phantom
    // saved-position dots that outlive the (idempotence-gated) disconnect.
    // A real camera is always marked connected by hub_ui_update_cam() first —
    // the hub sends UPDATE_CAM before UPDATE_SLOTS from the same STATUS packet.
    if (!_cam[i].connected) return;

    _slots_in[i].occ   = slot_occupied;
    _slots_in[i].at    = slot_at;
    _slots_in[i].tgt   = target_slot;
    _slots_in[i].state = state;
    _slots_dirty[i]    = true;          // flag last — see above

    // Best effort: apply now if the mutex is free, otherwise the LVGL task
    // picks it up from the dirty flag.  Either way the update is not lost.
    if (!xSemaphoreTake(_lvgl_mux, pdMS_TO_TICKS(100))) return;
    apply_slots_locked(i);
    xSemaphoreGive(_lvgl_mux);
}

// Shown on Config's Mounts page; the LVGL task puts them there.
void hub_ui_update_clients(uint8_t tcp_count, uint8_t ws_count) {
    _tcp_clients = tcp_count;
    _ws_clients  = ws_count;
    _mounts_table_pending = true;
}

// Which cameras are on air and on preview.  The bytes first, the flag last; air_tick()
// does the rest.
void hub_ui_update_on_air(const uint8_t *marks, uint8_t len) {
    if (len < sizeof(_air_in)) return;
    memcpy(_air_in, marks, sizeof(_air_in));
    _air_pending = true;
}

// ============================================================
//  hub_ui_update_config
//  Called when the hub forwards a CMD_CONFIG_REPORT to the display.
//  payload:     CONFIG_REPORT payload (75 bytes: orientation + speeds + stall thresholds).
//  payload_len: actual payload length — must be >= 75.
//  Shows them on the Config screen if it is up on this mount's settings.
//  Every report comes here, also of a mount another app has asked: those are
//  not kept, because ev_send_config() works out this camera's accelerations
//  from the numbers kept.
// ============================================================

void hub_ui_update_config(uint8_t mount_id, const uint8_t *payload, uint8_t payload_len) {
    if (mount_id < 1 || mount_id > NUM_MOUNTS || payload_len < 75) return;
    _lanc_zoom[mount_id - 1] = payload[0] & 0x10 ? LANC_YES : LANC_NO;
    const int idx = row_of(mount_id);
    if (idx < 0) return;

    // Decode orientation flags
    uint8_t ori_flags   = payload[0];
    bool pan_inv      = (ori_flags & 0x01) != 0;
    bool slider_inv   = (ori_flags & 0x02) != 0;
    bool has_slider   = (ori_flags & 0x04) != 0;
    bool zoom_inv     = (ori_flags & 0x08) != 0;
    bool lanc_zoom    = (ori_flags & 0x10) != 0;
    bool look_at_mode = (ori_flags & 0x40) != 0;

    // Decode PT presets [1..32] — group 0, presets 1-4
    // Decode SL presets [33..64] — group 1, presets 1-4
    // Each preset is 8 bytes: uint32 max_speed then uint32 accel.
    // Both are cached so ev_send_config can preserve accel when only speed changes.
    int32_t new_speeds[2][4];
    int32_t new_accels[2][4];
    for (int p = 0; p < 4; p++) {
        int off_pt = 1  + p * 8;
        int off_sl = 33 + p * 8;
        new_speeds[0][p] = (int32_t)( ((uint32_t)payload[off_pt]     << 24) |
                                      ((uint32_t)payload[off_pt + 1] << 16) |
                                      ((uint32_t)payload[off_pt + 2] <<  8) |
                                       (uint32_t)payload[off_pt + 3] );
        new_accels[0][p] = (int32_t)( ((uint32_t)payload[off_pt + 4] << 24) |
                                      ((uint32_t)payload[off_pt + 5] << 16) |
                                      ((uint32_t)payload[off_pt + 6] <<  8) |
                                       (uint32_t)payload[off_pt + 7] );
        new_speeds[1][p] = (int32_t)( ((uint32_t)payload[off_sl]     << 24) |
                                      ((uint32_t)payload[off_sl + 1] << 16) |
                                      ((uint32_t)payload[off_sl + 2] <<  8) |
                                       (uint32_t)payload[off_sl + 3] );
        new_accels[1][p] = (int32_t)( ((uint32_t)payload[off_sl + 4] << 24) |
                                      ((uint32_t)payload[off_sl + 5] << 16) |
                                      ((uint32_t)payload[off_sl + 6] <<  8) |
                                       (uint32_t)payload[off_sl + 7] );
    }

    // Clamp to slider widget ranges: PT 1-50 deg/s, SL 1-100 mm/s
    const int32_t range_min[2] = {  1,   1 };
    const int32_t range_max[2] = { 50, 100 };
    for (int g = 0; g < 2; g++)
        for (int p = 0; p < 4; p++) {
            if (new_speeds[g][p] < range_min[g]) new_speeds[g][p] = range_min[g];
            if (new_speeds[g][p] > range_max[g]) new_speeds[g][p] = range_max[g];
        }

    if (!xSemaphoreTake(_lvgl_mux, pdMS_TO_TICKS(100))) return;

    if (idx == _cfg_cam) {
        for (int g = 0; g < 2; g++)
            for (int p = 0; p < 4; p++) {
                _cfg_speeds[g][p] = new_speeds[g][p];
                if (new_accels[g][p] > 0)
                    _cfg_accels[g][p] = new_accels[g][p];
            }
        _cfg_pan_inv    = pan_inv;
        _cfg_slider_inv = slider_inv;
        _cfg_zoom_inv   = zoom_inv;
        _cfg_has_slider = has_slider;
    }

    // If the config screen is visible and showing this camera, update the widgets
    if (_scr_config && lv_scr_act() == _scr_config && idx == _cfg_cam) {
        // Update speed sliders
        for (int g = 0; g < 2; g++) {
            for (int p = 0; p < 4; p++) {
                if (_cfg_sliders[g][p]) {
                    lv_slider_set_value(_cfg_sliders[g][p], new_speeds[g][p], LV_ANIM_OFF);
                    // Trigger VALUE_CHANGED so the numeric label updates
                    lv_obj_send_event(_cfg_sliders[g][p], LV_EVENT_VALUE_CHANGED, nullptr);
                }
            }
        }
        // Update orientation toggles
        if (_cfg_sw_paninv) {
            if (pan_inv) lv_obj_add_state(_cfg_sw_paninv, LV_STATE_CHECKED);
            else         lv_obj_clear_state(_cfg_sw_paninv, LV_STATE_CHECKED);
        }
        if (_cfg_sw_slinv) {
            if (slider_inv) lv_obj_add_state(_cfg_sw_slinv, LV_STATE_CHECKED);
            else            lv_obj_clear_state(_cfg_sw_slinv, LV_STATE_CHECKED);
        }
        if (_cfg_sw_zminv) {
            if (zoom_inv) lv_obj_add_state(_cfg_sw_zminv, LV_STATE_CHECKED);
            else          lv_obj_clear_state(_cfg_sw_zminv, LV_STATE_CHECKED);
        }
        if (_cfg_sw_lanczm) {
            if (lanc_zoom) lv_obj_add_state(_cfg_sw_lanczm, LV_STATE_CHECKED);
            else           lv_obj_clear_state(_cfg_sw_lanczm, LV_STATE_CHECKED);
        }
        if (_cfg_sw_hassl) {
            if (has_slider) lv_obj_add_state(_cfg_sw_hassl, LV_STATE_CHECKED);
            else            lv_obj_clear_state(_cfg_sw_hassl, LV_STATE_CHECKED);
        }
        if (_cfg_sw_lookAt) {
            if (look_at_mode) lv_obj_add_state(_cfg_sw_lookAt, LV_STATE_CHECKED);
            else              lv_obj_clear_state(_cfg_sw_lookAt, LV_STATE_CHECKED);
        }
        // Rail inclination — int16, tenths of a degree, signed.  Older mount
        // firmware sends a 75-byte report with no tilt in it; show "--" rather
        // than a made-up 0.0, so an un-updated mount cannot read as a level rail.
        if (payload_len >= 77) {
            int16_t t10 = (int16_t)(((uint16_t)payload[75] << 8) | payload[76]);
            _cfg_slider_tilt = (float)t10 / 10.0f;
            _cfg_tilt_known  = true;
        } else {
            // Older mount firmware sends 75 bytes and says nothing about tilt.
            _cfg_tilt_known  = false;
        }
        _cfg_tilt_show();
        // The screen is this mount's own settings now, and nothing on it is changed.
        _cfg_known   = true;
        _cfg_touched = false;
        if (_cfg_btn_apply) lv_obj_remove_state(_cfg_btn_apply, LV_STATE_DISABLED);
    }

    xSemaphoreGive(_lvgl_mux);
}

// ============================================================
//  Homing: what the mounts say of it (shared/homing.h)
// ============================================================
// Without the mutex, so that none of it can get lost.  home_tick() shows it.

void hub_ui_update_limits(uint8_t mount_id, uint8_t axis, int32_t low, int32_t high, bool ended) {
    if (mount_id < 1 || mount_id > NUM_MOUNTS) return;
    HomingLock lock;
    _homing[mount_id - 1].limits(axis, low, high, ended);
}

void hub_ui_notify_home_complete(uint8_t mount_id, uint8_t axis) {
    if (mount_id < 1 || mount_id > NUM_MOUNTS) return;
    { HomingLock lock; _homing[mount_id - 1].complete(axis); }
    _home_ended[mount_id - 1] = true;
}

// ============================================================
//  hub_ui_notify_calib_prompt
//  Called when the hub forwards CMD_CALIB_PROMPT from a mount.
//  Advances the calibration state machine and updates the SET button colour.
// ============================================================

void hub_ui_notify_calib_prompt(uint8_t mount_id, uint8_t sub_state) {
    const int i = row_of(mount_id);
    if (i < 0) return;
    if (!xSemaphoreTake(_lvgl_mux, pdMS_TO_TICKS(100))) return;

    // Only act if the detail screen is showing this camera.
    if (lv_scr_act() == _scr_detail && _detail_cam == (uint8_t)i) {
        switch ((CalibPrompt)sub_state) {
            case CALIB_MOVING_TO_A:
                _calib_state = 1;
                det_update_calib_ui();
                break;
            case CALIB_WAIT_SET_A:
                _calib_state = 2;
                det_update_calib_ui();
                break;
            case CALIB_MOVING_TO_B:
                _calib_state = 3;
                det_update_calib_ui();
                break;
            case CALIB_WAIT_SET_B:
                _calib_state = 4;
                det_update_calib_ui();
                break;
            case CALIB_SOLVED:
                // Request an updated subject list so slot buttons reflect the new entry.
                to_cam(_detail_cam, CMD_GET_SUBJECTS, nullptr, 0);
                det_reset_calib();
                break;
            case CALIB_ERROR:
                det_reset_calib();
                break;
            default:
                break;
        }
    }

    xSemaphoreGive(_lvgl_mux);
}

// ============================================================
//  Look-at status — sync active subject across all devices
// ============================================================

void hub_ui_notify_look_at_status(uint8_t mount_id, uint8_t subject_id) {
    const int idx = row_of(mount_id);
    if (idx < 0) return;
    // int8_t write is atomic on Xtensa — safe to do from loop() without the mutex.
    _active_la_subject[idx] = (subject_id <= 7) ? (int8_t)subject_id : -1;
    // Signal the LVGL task to refresh on its next tick (every 1-5 ms).
    // The LVGL task reads this flag inside its mutex-hold section, so there is
    // no contention and no risk of the 100 ms timeout that previously caused
    // missed refreshes on the render-heavy positions screen.
    _la_refresh_pending = true;
}

// ============================================================
//  Subject mask — update slot button colours for slider cameras
// ============================================================

void hub_ui_update_subject_mask(uint8_t mount_id, uint8_t mask) {
    const int idx = row_of(mount_id);
    if (idx < 0) return;

    // Atomic byte write — safe on ESP32 without mutex.
    // Must happen before the semaphore attempt so the value is visible even
    // if the semaphore is held (LVGL will read it on the next scheduled refresh).
    _subject_mask[idx] = mask;

    // Zero-timeout — never block loop(). Blocking loop() prevents Serial1.read()
    // from being called, causing UART RX buffer overflow at 460800 baud.
    if (!xSemaphoreTake(_lvgl_mux, 0)) return;

    // Refresh slot buttons on whichever position view is currently open.
    if (_scr_detail && _detail_cam == (int)idx)
        refresh_detail_slots();
    if (_scr_positions)
        refresh_positions_slots();

    xSemaphoreGive(_lvgl_mux);
}

// ============================================================
//  Pairing (stage 3) — public API (called from loop(), core 0)
// ============================================================

void hub_ui_update_mount_table(uint8_t first, const uint8_t *macs, uint8_t n) {
    if (first < 1 || first - 1 + n > NUM_MOUNTS) return;
    // Payload copy first, flag last — the LVGL task's semaphore acquisition
    // provides the barrier (same pattern as _la_refresh_pending).
    memcpy(_mount_table[first - 1], macs, (size_t)n * 6);
    _mounts_table_pending = true;
}

void hub_ui_notify_pair_conflict(uint8_t cam, const uint8_t *new_mac,
                                 const uint8_t *old_mac) {
    if (cam == 0) {                 // hub says: claimant gone / decided
        _pc_clear_pending = true;
        return;
    }
    if (cam > NUM_MOUNTS) return;
    memcpy(_pc_new, new_mac, 6);
    memcpy(_pc_old, old_mac, 6);
    _pc_cam = cam;
    _pc_show_pending = true;
}
