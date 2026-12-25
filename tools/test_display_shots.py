"""The hub display's shots: white for stored, green for there, yellow for on its way.

Stored shots were red, on the PC app, the web app and here alike, and red is also what the
frame of the camera on air is.  Changed on 2026-12-25 to a thin white border, and on Home to
a white ring; red is left to the camera on air.  Three screens show the shots, and each used
to work them out for itself.  Played on the real code (p4_host.py), and read off the picture
it draws, on all three screens:

  1  stored, there, empty: thin white, thick green, thin grey; the numbers of the empty dim
  2  and nothing among the shots is red
  3  on its way: thick, and flashing yellow twice in two seconds; the number stays bright
  4  a flash draws the button that flashes again, and nothing else; no news draws nothing
  5  arrived: green, and the one it came from white again
  6  a look-at camera's subjects and arrows; chosen on one screen, right on the others
  7  a subject being taught steady yellow; shots ticked for clearing filled orange
  8  out of look-at mode: ten numbers again
  9  a camera that is gone has no shots, on Home and on Positions
 10  "no end stop" of the homing buttons is red still: that one is a fault

Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import p4_host

PLAN = r'''
#define WHITE   0xC3CED4
#define GREEN   0x4CAF50
#define GREY    0x555555
#define DARK    0x333333
#define FILL    0x252525

static uint32_t as565(uint32_t c) { return (c >> 19 & 0x1F) << 11 | (c >> 10 & 0x3F) << 5 | (c >> 3 & 0x1F); }
static bool is(int x, int y, uint32_t c) { return _fb[y * BOARD_LCD_W + x] == as565(c); }

// One button as the glass has it, by the middle of its upper edge (4 px of the design are 5
// here): W stored, G there, Y on its way, y the same between two flashes, - empty, . an
// arrow at rest.
static char button(lv_obj_t *b) {
    if (!b) return '0';
    lv_area_t a; lv_obj_get_coords(b, &a);
    const int x = (a.x1 + a.x2) / 2;
    static const struct { char sign; uint32_t col; int thick; } LOOK[] = {
        { 'W', WHITE, 2 }, { 'G', GREEN, 5 }, { 'Y', 0xCDD619, 5 }, { 'y', DARK, 5 }, { '-', GREY, 2 }, { '.', DARK, 2 } };
    for (auto &l : LOOK) {
        int n = 0;
        while (n < 12 && is(x, a.y1 + n, l.col)) n++;
        if (n == l.thick) return l.sign;
    }
    return '?';
}
// One of Home's dots: W a white ring, G and Y filled, - neither.
static char dot(lv_obj_t *d) {
    lv_area_t a; lv_obj_get_coords(d, &a);
    const int  x = (a.x1 + a.x2) / 2, y = (a.y1 + a.y2) / 2;
    const bool ring = is(x, a.y1 + 1, WHITE);
    if (is(x, y, FILL)) return ring ? 'W' : '-';
    return ring ? '?' : is(x, y, GREEN) ? 'G' : is(x, y, 0xCCCF19) ? 'Y' : '?';
}
// A camera's ten shots on the screen that shows, and how their words are: B bright, d dim.
static const char *shots(int cam) {
    static char r[4][11]; static int k; k = (k + 1) % 4;
    lv_refr_now(_disp);
    for (int s = 0; s < 10; s++)
        r[k][s] = lv_scr_act() == _scr_positions ? button(_pos_slot_btn[cam - 1][s])
                : lv_scr_act() == _scr_detail    ? button(_det_pos_btn[s]) : dot(_tile_slot[cam - 1][s]);
    return r[k];
}
static lv_obj_t   *word(int cam, int s) {
    return lv_obj_get_child(lv_scr_act() == _scr_positions ? _pos_slot_btn[cam - 1][s] : _det_pos_btn[s], 0); }
static const char *words(int cam) {
    static char r[4][11]; static int k; k = (k + 1) % 4;
    for (int s = 0; s < 10; s++) {
        const uint32_t c = lv_color_to_u32(lv_obj_get_style_text_color(word(cam, s), LV_PART_MAIN)) & 0xFFFFFF;
        r[k][s] = c == 0xE0E0E0 ? 'B' : c == 0x777777 ? 'd' : '?';
    }
    return r[k];
}
// Home's dot while another screen shows: only LVGL can say.
static bool dot_green(int cam, int s) {
    return lv_color_eq(lv_obj_get_style_bg_color(_tile_slot[cam - 1][s], LV_PART_MAIN), lv_color_hex(GREEN)); }
static bool are(const char *a, const char *b) { return strcmp(a, b) == 0; }

// Is there anything like the old colours in a part of the glass?  (The orange edge round
// the tile of a camera that moves is not.)
static bool red_in(int x1, int y1, int x2, int y2) {
    lv_refr_now(_disp);
    for (int y = y1; y <= y2; y++)
        for (int x = x1; x <= x2; x++) {
            const uint16_t c = _fb[y * BOARD_LCD_W + x];
            const int r = (c >> 11) * 255 / 31, g = (c >> 5 & 63) * 255 / 63, b = (c & 31) * 255 / 31;
            if (r > 90 && g < r / 3 && b < r / 3) { printf("red at %d, %d: %d %d %d\n", x, y, r, g, b); return true; }
        }
    return false;
}
static bool reds() {                                   // among the shots of the screen that shows
    return lv_scr_act() == _scr_positions ? red_in(0, 64, 772, 599)
         : lv_scr_act() == _scr_detail    ? red_in(0, 64, 1023, 165) : red_in(0, 460, 1023, 560);
}

// What is drawn again, and whether all of it lies within one widget.
static lv_obj_t *_within;
static int       _inside, _outside;
static void ev_again(lv_event_t *e) {
    const lv_area_t *a = (const lv_area_t *)lv_event_get_param(e);
    if (!_within || (a->x1 == 0 && a->x2 == 0 && a->y1 == 0)) return;     // LVGL only asks how tall a piece may be
    lv_area_t w; lv_obj_get_coords(_within, &w);
    const bool in = a->x1 >= w.x1 - 1 && a->x2 <= w.x2 + 1 && a->y1 >= w.y1 - 1 && a->y2 <= w.y2 + 1;
    (in ? _inside : _outside)++;
}
static void watch(lv_obj_t *o) {
    static bool on = false;
    if (!on) lv_display_add_event_cb(_disp, ev_again, LV_EVENT_INVALIDATE_AREA, nullptr);
    on = true; _within = o; _inside = _outside = 0;
}

// How many areas are drawn again when every camera's shots are gone over with nothing new.
static int for_nothing() {
    lv_refr_now(_disp); watch(_tile_slot[0][0]);
    for (int i = 0; i < 5; i++)
        for (int s = 0; s < 10; s++) { shot_dot(i, s); shot_button(i, s, _pos_slot_btn[i][s]); }
    refresh_detail_slots();
    const int n = _inside + _outside;
    watch(nullptr);
    return n;
}

static void goto_(NavAction a, int cam = 1) { _pending_cam = (uint8_t)(cam - 1); _pending_action = a; }
static void slots(int cam, uint16_t occ, uint16_t at, uint8_t tgt = 0xFF, uint8_t state = 0) {
    hub_ui_update_slots((uint8_t)cam, occ, at, tgt, state); }
static void cam3(uint8_t flags) { hub_ui_update_cam(3, 5, flags, -67, 0, 0, 0); }

// What the shots of a camera look like every 50 ms for two seconds, each change once.
static char     _seen[64];
static uint32_t _last;
static void see(int cam, int s) {
    const char c = shots(cam)[s];
    size_t n = strlen(_seen);
    if (n && _seen[n - 1] == c) return;
    if (n > 1 && (_now_ms - _last < 400 || _now_ms - _last > 600)) c == 'Y' ? strcat(_seen, "!") : strcat(_seen, "?");
    n = strlen(_seen); _seen[n] = c; _seen[n + 1] = 0; _last = _now_ms;
}
static void watch_flash(int cam, int s) {
    then(10, [] { _seen[0] = 0; });
    for (int k = 0; k < 40; k++) then(50, [cam, s] { see(cam, s); });
}
static bool flashed() { return are(_seen, "YyYyY") || are(_seen, "yYyYy") || are(_seen, "YyYy") || are(_seen, "yYyY"); }

static void plan() {
    // 1, 2. as the evening has them: CAM 1 at 3 of five, CAM 2 at 2 of four, CAM 4 at 1 of two
    then(100, [] {
        CHECK(are(shots(1), "WWGWW-----"), "1: CAM 1's dots are %s", shots(1));
        CHECK(are(shots(2), "WG---WW---"), "1: CAM 2's dots are %s", shots(2));
        CHECK(are(shots(5), "----------"), "1: CAM 5 is off, and its dots are %s", shots(5));
        CHECK(!reds(), "2: red among Home's dots");
        CHECK(for_nothing() == 0, "4: nothing new on Home, and %d areas are drawn again", for_nothing());
        goto_(NavAction::GOTO_POSITIONS); });
    then(300, [] {
        CHECK(are(shots(1), "WWGWW-----"), "1: on Positions CAM 1's are %s", shots(1));
        CHECK(are(shots(4), "G-------W-"), "1: on Positions CAM 4's are %s", shots(4));
        CHECK(are(words(1), "BBBBBddddd"), "1: on Positions CAM 1's words are %s", words(1));
        CHECK(!reds(), "2: red among the shots on Positions");
        CHECK(for_nothing() == 0, "4: nothing new on Positions, and %d areas are drawn again", for_nothing());
        goto_(NavAction::OPEN_DETAIL, 2); });
    then(300, [] {
        CHECK(are(shots(2), "WG---WW---"), "1: on its own screen CAM 2's are %s", shots(2));
        CHECK(are(words(2), "BBdddBBddd"), "1: on its own screen CAM 2's words are %s", words(2));
        CHECK(!reds(), "2: red among the shots on CAM 2's screen");
        CHECK(for_nothing() == 0, "4: nothing new on CAM 2's screen, and %d areas are drawn again", for_nothing());

    // 3, 5. to 7 and there
        slots(2, 0x63, 0, 6, STATE_MOVING_TO_POS); });
    then(20, [] { CHECK(are(words(2), "BBdddBBddd"), "3: on its way, and the words are %s", words(2));
                  CHECK(strchr("Yy", shots(2)[6]) && shots(2)[1] == 'W', "3: off from 2 to 7, and they are %s", shots(2)); });
    watch_flash(2, 6);
    then(10, [] { CHECK(flashed(), "3: on its own screen 7 went %s", _seen);
                  goto_(NavAction::GOTO_POSITIONS); });
    then(300, [] {});
    watch_flash(2, 6);
    then(10, [] { CHECK(flashed(), "3: on Positions 7 went %s", _seen);

    // 4. what a flash costs
                  lv_refr_now(_disp); watch(_pos_slot_btn[1][6]); });
    then(1000, [] { CHECK(_inside > 1, "4: it flashes, and %d areas were drawn", _inside);
                    CHECK(_outside == 0, "4: a flash of one button draws %d areas elsewhere", _outside);
                    watch(nullptr);
                    goto_(NavAction::GOTO_STATUS_FROM_POSITIONS); });
    then(300, [] {});
    then(10, [] { _seen[0] = 0; });
    for (int k = 0; k < 40; k++) then(50, [] { see(2, 6); });
    then(10, [] { CHECK(are(_seen, "Y-Y-Y") || are(_seen, "-Y-Y-") || are(_seen, "Y-Y-") || are(_seen, "-Y-Y"), "3: on Home 7 went %s", _seen);
                  slots(2, 0x63, 0x40); });
    then(50, [] { CHECK(are(shots(2), "WW---WG---"), "5: arrived at 7, and Home's dots are %s", shots(2));
                  goto_(NavAction::GOTO_POSITIONS); });
    then(300, [] { CHECK(are(shots(2), "WW---WG---"), "5: arrived at 7, and Positions has %s", shots(2));
                   slots(2, 0x63, 0); });
    then(50, [] { CHECK(are(shots(2), "WW---WW---"), "5: moved away from 7, and Positions has %s", shots(2));
                  slots(2, 0x63, 0, 6, 0); });
    then(50, [] { CHECK(are(shots(2), "WW---WW---"), "5: it stands still with 7 as its target yet, and Positions has %s", shots(2));
                  slots(2, 0x23, 0x40); });
    then(50, [] { CHECK(are(shots(2), "WW---W----") && are(words(2), "BBdddBdddd"), "5: 7 is cleared while it is there, and Positions has %s", shots(2));

    // 6. CAM 3 looks at subjects, three taught
        CHECK(are(shots(3), "WWW-----.."), "6: CAM 3's subjects are %s", shots(3));
        CHECK(are(words(3), "BBBdddddBB"), "6: CAM 3's words are %s", words(3));
        CHECK(reads(word(3, 8), LV_SYMBOL_LEFT) && reads(word(3, 9), LV_SYMBOL_RIGHT) && reads(word(3, 7), "8"),
              "6: CAM 3's last three say %s, %s, %s", text(word(3, 7)), text(word(3, 8)), text(word(3, 9)));
        press(_pos_slot_btn[2][1]); });
    then(50, [] { CHECK(are(shots(3), "WGW-----.."), "6: subject 2 chosen, and Positions has %s", shots(3));
                  CHECK(!reds(), "2: red among a look-at camera's shots");
                  goto_(NavAction::GOTO_STATUS_FROM_POSITIONS); });
    then(300, [] { CHECK(are(shots(3), "WGW-------"), "6: chosen on Positions, and Home's dots are %s", shots(3));
                   goto_(NavAction::OPEN_DETAIL, 3); });
    then(300, [] { CHECK(are(shots(3), "WGW-----.."), "6: chosen on Positions, and its own screen has %s", shots(3));
                   press(_det_pos_btn[1]); });
    then(50, [] { CHECK(are(shots(3), "WWW-----.."), "6: let go of again, and its own screen has %s", shots(3));
                  press(_det_pos_btn[2]);
                  CHECK(are(shots(3), "WWG-----..") && dot_green(3, 2), "6: 3 chosen, and its own screen has %s, Home's dot %s green",
                        shots(3), dot_green(3, 2) ? "is" : "is not");
                  _jog_pan = 40; flush_jog();
                  CHECK(are(shots(3), "WWW-----..") && !dot_green(3, 2), "6: the stick drops the subject, and its own screen has %s, Home's dot %s green",
                        shots(3), dot_green(3, 2) ? "is" : "is not");
                  _jog_pan = 0; flush_jog();
                  hub_ui_notify_look_at_status(3, 0); });
    then(50, [] { CHECK(are(shots(3), "GWW-----.."), "6: another device chose 1, and its own screen has %s", shots(3));
                  slots(3, 0x07, 0, TARGET_SLOT_LA_MAX, 5);
                  slots(2, 0x63, 0, 6, STATE_MOVING_TO_POS); });                  // and CAM 2 is off to its 7
    then(50, [] { CHECK(strchr("Yy", shots(3)[9]) && shots(3)[8] == '.', "6: off to the right, and its own screen has %s", shots(3)); });
    watch_flash(3, 9);
    then(10, [] { CHECK(flashed(), "6: off to the right, and the arrow went %s", _seen);
                  CHECK(shots(3)[6] == '-', "6: CAM 2 is off to 7, and CAM 3's screen has %s", shots(3));
                  slots(2, 0x63, 0x40);
                  slots(3, 0x07, 1u << SLOT_LA_RIGHT_END, 0xFF, 5); });
    then(50, [] { CHECK(are(shots(3), "GWW-----.G"), "6: at the right end, and its own screen has %s", shots(3));
                  goto_(NavAction::DETAIL_BACK); });
    then(300, [] { CHECK(are(shots(3), "GWW------G"), "6: at the right end, and Home's dots are %s", shots(3));
                   slots(3, 0x07, 0, TARGET_SLOT_LA_MIN, 5); });
    then(10, [] { _seen[0] = 0; });
    for (int k = 0; k < 40; k++) then(50, [] { see(3, 8); });
    then(10, [] { CHECK(strchr(_seen, 'Y') && strchr(_seen, '-') && !strpbrk(_seen, "!?"), "6: off to the left, and Home's dot went %s", _seen);
                  slots(3, 0x07, 0, 0xFF, 5);
                  goto_(NavAction::OPEN_DETAIL, 3); });

    // 7. subject 4 is being taught, and then two are ticked for clearing
    then(300, [] { _calib_slot = 3; _calib_state = 1; refresh_detail_slots(); });
    watch_flash(3, 3);
    then(10, [] { CHECK(are(_seen, "Y"), "7: 4 is being taught, and went %s", _seen);
                  _calib_slot = 0xFF; _calib_state = 0; _det_clear_confirm = true; _det_clear_mask = 0x05; refresh_detail_slots();
                  lv_refr_now(_disp);
                  lv_area_t a; lv_obj_get_coords(_det_pos_btn[2], &a);
                  CHECK(is(a.x1 + 12, a.y1 + 12, C_ORANGE) && shots(3)[2] == 'W', "7: 3 is ticked for clearing, and its middle is not orange");
                  lv_obj_get_coords(_det_pos_btn[1], &a);
                  CHECK(is(a.x1 + 12, a.y1 + 12, C_SURF2), "7: 2 is not ticked, and its middle is orange");
                  _det_clear_confirm = false; _det_clear_mask = 0; refresh_detail_slots();

    // 8. positions again
                  cam3(FLAG_HAS_SLIDER); });
    then(50, [] { CHECK(are(shots(3), "WWW-------"), "8: out of look-at mode, and its own screen has %s", shots(3));
                  CHECK(reads(word(3, 8), "9") && reads(word(3, 9), "10") && are(words(3), "BBBddddddd"),
                        "8: out of look-at mode, and the last two say %s and %s", text(word(3, 8)), text(word(3, 9)));
                  goto_(NavAction::DETAIL_BACK); });
    then(300, [] { CHECK(are(shots(3), "WWW-------"), "8: out of look-at mode, and Home's dots are %s", shots(3));

    // 9. CAM 1 is switched off
                   hub_ui_set_disconnected(1); });
    then(50, [] { CHECK(are(shots(1), "----------"), "9: CAM 1 is gone, and Home's dots are %s", shots(1));
                  goto_(NavAction::GOTO_POSITIONS); });
    then(300, [] { CHECK(are(shots(1), "----------"), "9: CAM 1 is gone, and Positions has %s", shots(1));
                   hub_ui_set_disconnected(2); });
    then(50, [] { CHECK(are(shots(2), "----------") && are(words(2), "dddddddddd"), "9: CAM 2 goes while Positions shows, and it has %s", shots(2));

    // 10. a fault stays red
                  goto_(NavAction::GOTO_STATUS_FROM_POSITIONS); });
    then(300, [] { cam3(FLAG_HAS_SLIDER); hub_ui_update_limits(3, AXIS_SLIDER, 0, 0, true); home_open(2); });
    then(100, [] { lv_refr_now(_disp);
                   lv_area_t a; lv_obj_get_coords(_pop_home.btn[1], &a);
                   CHECK(reads(_pop_home.say[1], "no end stop") && is((a.x1 + a.x2) / 2, a.y1 + 1, 0xC62828),
                         "10: it says '%s', and its border is not red", text(_pop_home.say[1])); });
}
'''

print("the shots on the hub display: the real code, on a fake clock, read off its picture:")
n = p4_host.play("display_shots", PLAN)
for line in (" 1  stored thin white, there thick green, empty thin grey",
             " 2  and nothing among the shots is red",
             " 3  on its way: thick, flashing yellow",
             " 4  a flash draws one button again, no news draws nothing",
             " 5  arrived: green, and where it was white again",
             " 6  subjects and arrows, the same on all three screens",
             " 7  being taught, and ticked for clearing",
             " 8  out of look-at mode: ten numbers again",
             " 9  a camera that is gone has no shots",
             " 10 'no end stop' is red still"):
    print(f"   {line:60s} OK")
print(f"   {n} checks")
print("\nALL CHECKS PASSED")
