"""The hub display's red and green frames: on air and on preview, and its little controller.

Asked for on 2026-12-24.  The hub says which camera is on air and which is on preview
(shared/on_air.h, DISP_MSG_ON_AIR), and the display draws a frame round it: its tile on
Home, its row on Positions, its own screen, and its CAM buttons.  Played on the real code
(p4_host.py), and looked at in the picture it draws, not only in what was asked of LVGL:

  1  nobody says: no frame anywhere, and Home's green and orange borders as ever
  2  on air is red, on preview green and thinner, an offline camera's too
  3  and while somebody says, Home's own green and orange keep out of it
  4  a cut moves the frames on every screen
  5  a camera's own screen: the frame is the one of the camera that is shown
  6  a finger goes through a frame, to what is under it
  7  nothing heard for 15 s: no frames, and Home as in 1; nobody any more: at once
  8  a message cut short changes nothing
  9  the little controller at the far left: whose colour, whose number, OFF, none
 10  and its picture is the one tools/gen_pad_icon.py draws

Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import gen_pad_icon
import p4_host

PLAN = r'''
#define RED    0xFF1A1A
#define GREEN  0x00E05A

// The colour on the glass at x, y (panel pixels), as RGB565 keeps it.
static uint32_t px(int x, int y) { lv_refr_now(_disp); return _fb[y * BOARD_LCD_W + x]; }
static uint32_t as565(uint32_t c) { return (c >> 19 & 0x1F) << 11 | (c >> 10 & 0x3F) << 5 | (c >> 3 & 0x1F); }
static bool is(int x, int y, uint32_t c) { return px(x, y) == as565(c); }
static const char *name(int x, int y) {
    static char b[4][16]; static int k; k = (k + 1) % 4;
    snprintf(b[k], sizeof b[k], "%s", is(x, y, RED) ? "red" : is(x, y, GREEN) ? "green" : "neither");
    return b[k];
}

// Home: a tile is 193 px wide from x = 10 in steps of 202.75; just left of it, half way down.
static int  tile_x(int cam) { lv_area_t a; lv_obj_get_coords(_tile_col[cam - 1], &a); return a.x1; }
static bool tile_frame(int cam, uint32_t c, int thick) {
    int x = tile_x(cam);
    for (int k = 1; k <= thick; k++) if (!is(x - k, 400, c)) return false;
    return !is(x - thick - 1, 400, c);
}
static bool tile_bare(int cam) { int x = tile_x(cam); return !is(x - 1, 400, RED) && !is(x - 1, 400, GREEN); }
static uint32_t border(int cam) { return lv_color_to_u32(lv_obj_get_style_border_color(_tile_obj[cam - 1], LV_PART_MAIN)) & 0xFFFFFF; }

// Positions: row n's frame along the left edge of the glass, half way down the row.
static bool row_frame(int cam, uint32_t c, int thick) {
    int y = ui_sy(50 + (cam - 1) * 86 + 43);
    return is(0, y, c) && is(thick - 1, y, c) && !is(thick, y, c) &&
           is(1023, y, c) && is(512, ui_sy(50 + (cam - 1) * 86), c) && is(512, ui_sy(50 + cam * 86) - 1, c);
}
static bool row_bare(int cam) {
    int y = ui_sy(50 + (cam - 1) * 86 + 43);
    return !is(0, y, RED) && !is(0, y, GREEN);
}
// A camera's own screen: all four edges of the glass.
static bool screen_frame(uint32_t c, int thick) {
    return is(0, 0, c) && is(1023, 599, c) && is(512, thick - 1, c) && !is(512, thick, c) &&
           is(thick - 1, 300, c) && !is(thick, 300, c) && is(1024 - thick, 300, c) && is(512, 600 - thick, c);
}
static bool screen_bare() { return !is(0, 300, RED) && !is(0, 300, GREEN) && !is(512, 599, RED) && !is(512, 599, GREEN); }
// The top edge of a CAM button, in its middle.
static uint32_t btn_edge(lv_obj_t *b) { lv_area_t a; lv_obj_get_coords(b, &a); return px((a.x1 + a.x2) / 2, a.y1 + 1); }

static void goto_(NavAction a, int cam = 1) { _pending_cam = (uint8_t)(cam - 1); _pending_action = a; }
static uint32_t heard;

static void plan() {
    // 1. nobody says
    then(100, [] {
        for (int c = 1; c <= 5; c++) CHECK(tile_bare(c), "1: nobody says, and CAM %d has a frame", c);
        CHECK(border(1) == C_GREEN_LIT && border(2) == C_ORANGE && border(5) == C_BORDER,
              "1: Home's own borders are %06X, %06X and %06X", border(1), border(2), border(5));
        goto_(NavAction::GOTO_POSITIONS); });
    then(300, [] { for (int c = 1; c <= 5; c++) CHECK(row_bare(c), "1: nobody says, and CAM %d's row has a frame", c);
                   goto_(NavAction::OPEN_DETAIL, 2); });
    then(300, [] { CHECK(screen_bare(), "1: nobody says, and CAM 2's screen has a frame"); goto_(NavAction::DETAIL_BACK); });

    // 2, 3. CAM 2 and CAM 5 (which is off) on air, CAM 3 on preview
    then(300, [] { on_air(ONAIR_ATEM, 0b10010, 0b00100); });
    then(50, [] {
        CHECK(tile_frame(2, RED, 6), "2: CAM 2 is on air, its tile's edge is %s", name(tile_x(2) - 1, 400));
        CHECK(tile_frame(5, RED, 6), "2: CAM 5 is off and on air, its tile's edge is %s", name(tile_x(5) - 1, 400));
        CHECK(tile_frame(3, GREEN, 4), "2: CAM 3 is on preview, its tile's edge is %s", name(tile_x(3) - 1, 400));
        CHECK(tile_bare(1) && tile_bare(4), "2: CAM 1 and CAM 4 are neither, and one has a frame");
        for (int c = 1; c <= 5; c++) CHECK(border(c) == C_BORDER, "3: CAM %d's own border is still %06X", c, border(c));
        hub_ui_update_cam(1, 2, 0, -54, 0, 0, 0);                           // CAM 1 begins to move
        CHECK(border(1) == C_BORDER, "3: CAM 1 moves, and its border goes %06X beside the reds", border(1));
        CHECK(reads(_tile_state[0], "MOVING"), "3: CAM 1 moves and says '%s'", text(_tile_state[0]));
        hub_ui_update_cam(1, 0, 0, -54, 0, 0, 0);
        goto_(NavAction::GOTO_POSITIONS); });
    then(300, [] {
        CHECK(row_frame(2, RED, 6) && row_frame(5, RED, 6), "2: on Positions CAM 2's edge is %s", name(0, 223));
        CHECK(row_frame(3, GREEN, 4), "2: on Positions CAM 3's edge is %s", name(0, 330));
        CHECK(row_bare(1) && row_bare(4), "2: on Positions CAM 1 or CAM 4 has a frame");

    // 4. a cut: 3 on air, 2 on preview
        on_air(ONAIR_ATEM, 0b00100, 0b00010); });
    then(50, [] {
        CHECK(row_frame(3, RED, 6) && row_frame(2, GREEN, 4), "4: after the cut CAM 3's row is %s, CAM 2's %s",
              name(0, 330), name(0, 223));
        CHECK(row_bare(5), "4: after the cut CAM 5's row still has a frame");
        goto_(NavAction::OPEN_DETAIL, 3); });

    // 5. a camera's own screen
    then(300, [] {
        CHECK(screen_frame(RED, 8), "5: CAM 3 is on air, its screen's edge is %s", name(0, 300));
        CHECK(btn_edge(_det_cam_btns[2]) == as565(RED) && btn_edge(_det_cam_btns[1]) == as565(GREEN),
              "5: the CAM 3 and CAM 2 buttons are not red and green");
        CHECK(btn_edge(_det_cam_btns[0]) != as565(RED) && btn_edge(_det_cam_btns[0]) != as565(GREEN),
              "5: the CAM 1 button has a mark");
        press(_det_cam_btns[1]); });
    then(50, [] { CHECK(screen_frame(GREEN, 5), "5: on to CAM 2 on preview, and the edge is %s", name(0, 300));
                  press(_det_cam_btns[3]); });
    then(50, [] { CHECK(screen_bare(), "5: on to CAM 4, which is neither, and the edge is %s", name(0, 300));
                  on_air(ONAIR_ATEM, 0b01000, 0); });
    then(50, [] { CHECK(screen_frame(RED, 8), "5: CAM 4 goes on air while it is shown, and the edge is %s", name(0, 300));
                  on_air(ONAIR_ATEM, 0b01000, 0b01000); });
    then(50, [] { CHECK(screen_frame(RED, 8), "5: on air and on preview at once, and the edge is %s", name(0, 300));

    // 6. a finger on the frame
        lv_point_t at = { 512, 598 };
        CHECK(lv_indev_search_obj(_scr_detail, &at) == _scr_detail, "6: the frame round the screen takes the press");
        goto_(NavAction::GOTO_POSITIONS); });
    then(300, [] { lv_point_t at = { 2, 440 };
                   lv_obj_t *o = lv_indev_search_obj(_scr_positions, &at);
                   CHECK(o && lv_obj_get_parent(o) == _scr_positions && lv_obj_get_height(o) > 50,
                         "6: the frame round a row takes the press");
                   goto_(NavAction::GOTO_CONFIG); });
    then(300, [] { CHECK(btn_edge(_cfg_cam_btns[3]) == as565(RED), "5: on Config the CAM 4 button is not red");
                   CHECK(btn_edge(_cfg_btn_mounts) != as565(RED), "5: on Config the Mounts button is red");
                   goto_(NavAction::GOTO_STATUS_FROM_CONFIG); });

    // 7. nothing heard any more
    then(300, [] { on_air(ONAIR_OSC, 0b00001, 0b00010); heard = _now_ms; });
    then(14800, [] { CHECK(tile_frame(1, RED, 6) && tile_frame(2, GREEN, 4), "7: gone %u ms after the last word",
                           (unsigned)(_now_ms - heard)); });
    then(400, [] {
        for (int c = 1; c <= 5; c++) CHECK(tile_bare(c), "7: not heard for 15.2 s, and CAM %d has its frame", c);
        CHECK(border(1) == C_GREEN_LIT && border(2) == C_ORANGE && border(5) == C_BORDER,
              "7: Home's own borders have come back as %06X, %06X and %06X", border(1), border(2), border(5));
        on_air(ONAIR_ATEM, 0, 0); });
    then(50, [] { CHECK(border(1) == C_BORDER, "3: a switcher with none of the cameras up, and CAM 1 is %06X", border(1));
                  on_air(ONAIR_TEST, 0b00001, 0); });
    then(50, [] { CHECK(tile_frame(1, RED, 6), "7: heard again, and CAM 1 has no frame");
                  on_air(ONAIR_NOBODY, 0b00001, 0b00010); });
    then(50, [] { CHECK(tile_bare(1) && tile_bare(2) && border(1) == C_GREEN_LIT, "7: nobody says any more, and it stays");

    // 8. cut short
                  uint8_t p[8] = { ONAIR_ATEM, 0, 0, 0, 1 };
                  hub_ui_update_on_air(p, sizeof p); });
    then(50, [] { CHECK(tile_bare(1), "8: eight bytes of nine, and CAM 1 has a frame"); });

    // 9. the little controller
    then(50, [] { press(_tile_top[1]); });
    then(50, [] {
        CHECK(_pad_cam == 1 && reads(_pad_num[0], "2"), "9: it drives CAM 2 and says '%s'", text(_pad_num[0]));
        lv_area_t a; lv_obj_get_coords(_pad_icon[0], &a);
        CHECK(a.x1 < 20 && a.x2 < 60, "9: it is at x = %d to %d, not at the far left", (int)a.x1, (int)a.x2);
        CHECK(is(a.x1 + 20, a.y1 + 4, CAM_BTN_TEXT[1]), "9: it is not in CAM 2's colour");
        CHECK(!hidden(_tile_pad[1]) && hidden(_tile_pad[0]), "9: the mark is not on CAM 2's tile alone");
        press(_tile_top[3]); });
    then(50, [] { CHECK(reads(_pad_num[0], "4") && !hidden(_tile_pad[3]) && hidden(_tile_pad[1]),
                        "9: CAM 4 chosen, and it says '%s'", text(_pad_num[0]));
                  press(lv_obj_get_parent(_pad_icon[0])); });
    then(50, [] { CHECK(!hidden(_pp_panel), "9: a tap on it does not open the controller's panel");
                  lv_obj_remove_state(_pp_sw, LV_STATE_CHECKED);
                  lv_obj_send_event(_pp_sw, LV_EVENT_VALUE_CHANGED, nullptr);
                  ev_pad_close(nullptr); });
    then(50, [] { lv_area_t a; lv_obj_get_coords(_pad_icon[0], &a);
                  CHECK(reads(_pad_num[0], "OFF") && is(a.x1 + 20, a.y1 + 4, C_ORANGE), "9: switched off, it says '%s'",
                        text(_pad_num[0]));
                  CHECK(hidden(_tile_pad[3]), "9: switched off, and the mark is still on CAM 4");
                  pad_plugged(false); });
    then(100, [] { lv_area_t a; lv_obj_get_coords(_pad_icon[0], &a);
                   CHECK(reads(_pad_num[0], "") && is(a.x1 + 20, a.y1 + 4, C_DIM), "9: none plugged in, it says '%s'",
                         text(_pad_num[0]));
                   goto_(NavAction::OPEN_DETAIL, 1); });
    then(300, [] { CHECK(hidden(_det_cam_pad[0]), "9: none plugged in, and the CAM 1 tab has the mark");
                   _pad_enabled = true; pad_plugged(true); });
    then(100, [] { CHECK(!hidden(_det_cam_pad[0]) && hidden(_det_cam_pad[1]), "9: plugged in, and the CAM 1 tab has no mark");
                   CHECK(reads(lv_obj_get_child(_det_cam_btns[0], 0), "CAM 1"), "9: the tab reads '%s'",
                         text(lv_obj_get_child(_det_cam_btns[0], 0))); });
}
'''

print("the frames on the hub display: the real code, on a fake clock:")
n = p4_host.play("display_on_air", PLAN)
for line in (" 1  nobody says: no frames, Home's borders as ever",
             " 2  on air red, on preview green, an offline camera's too",
             " 3  and Home's own green and orange keep out of it",
             " 4  a cut moves the frames",
             " 5  a camera's own screen, and the CAM buttons",
             " 6  a finger goes through a frame",
             " 7  not heard for 15 s, or nobody any more: gone",
             " 8  a message cut short changes nothing",
             " 9  the little controller: colour, number, OFF, none"):
    print(f"   {line:60s} OK")
assert gen_pad_icon.OUT.read_text() == gen_pad_icon.header(), \
    "pad_icon.h is not what tools/gen_pad_icon.py draws: run it"
print("   10  its picture is what tools/gen_pad_icon.py draws          OK")
print(f"   {n + 1} checks")
print("\nALL CHECKS PASSED")
