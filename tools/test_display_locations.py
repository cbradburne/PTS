"""The hub display at one of several locations, with cameras numbered up to 20.

Asked for on 2026-12-24: the concert hall and the foyer on one system, and each display
showing the cameras of the place it is at.  Which place that is, is chosen on Config's
Mounts page and kept.  Inside the display a camera is a ROW, 0 to 4, and its number is met
only where something comes in or goes out.  Played on the real code (p4_host.py), with a
finger on the glass and a controller plugged in:

  A  a hub from before the locations: cameras 1 to 5, asked about it for 30 s and no more
  B  one location: nothing about it anywhere
  C  two: the name in the top bar, the choice on the Mounts page
  D  the choice: other cameras, in the same five colours, and nothing left of the old ones
  E  every command goes to the number in the row; the E-STOP to every mount there is
  F  an empty row, or none at all: nothing is ever sent, 0 would be every mount
  G  a held stick stops the old camera and moves nobody until it has been let go
  H  a held finger does nothing to the new camera when it is lifted
  I  a subject being set up is given up at the camera it was for
  J  a row that keeps its camera keeps everything
  K  Config follows, and sends no camera another one's settings
  L  kept over a power cut, written only when it changes, and rubbish is not believed
  M  the location is gone: no cameras, a line that says so, and the choice
  N  all paired mounts are listed, with where they are; FORGET names the right one
  O  red and green go by the camera's number
  P  names: accents go, what the font has not is a question mark
  Q  a message lost, cut short or out of range; the screen busy
  R  a hub that has stopped talking: they all go grey

Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import p4_host

SRC = (p4_host.REPO / "firmware/esp32_display_p4/hub_display.cpp").read_text(encoding="utf-8")

PLAN = r'''
static void goto_(NavAction a, int row = 0) { _pending_cam = (uint8_t)row; _pending_action = a; }
static void forget() { _sent.clear(); _jogs.clear(); _raw.clear(); }
static int  raw(uint8_t type) { int n = 0; for (uint8_t t : _raw) n += t == type; return n; }
// Everything that went to one mount, and everything there was.
static int  to(int m) { int n = 0; for (auto &c : _sent) n += c.mount == m; for (auto &j : _jogs) n += j.mount == m; return n; }
static int  all()     { return (int)(_sent.size() + _jogs.size()); }
static bool rows(int a, int b, int c, int d, int e) {
    const uint8_t w[5] = { (uint8_t)a, (uint8_t)b, (uint8_t)c, (uint8_t)d, (uint8_t)e };
    return !memcmp(_row_cam, w, 5);
}
static const char *said() {
    static char b[32];
    snprintf(b, sizeof b, "%u %u %u %u %u", _row_cam[0], _row_cam[1], _row_cam[2], _row_cam[3], _row_cam[4]);
    return b;
}
static const char *on(lv_obj_t *b) { return b ? text(lv_obj_get_child(b, 0)) : "(gone)"; }
static bool blue(lv_obj_t *b) { return lv_color_eq(lv_obj_get_style_bg_color(b, LV_PART_MAIN), lv_color_hex(C_ACCENT)); }
static void status(int m, uint8_t state = 0, uint8_t flags = 0) {
    hub_ui_update_cam((uint8_t)m, state, flags, (int8_t)(-40 - m), DISP_CAM_BLE_LINKED, 0, 0);
}
static void both(std::vector<uint8_t> hall, std::vector<uint8_t> foyer) {
    location(0, 3, hall, "Concert Hall");
    location(1, 3, foyer, "Foyer");
}
static void paired(std::vector<int> cams) {
    uint8_t macs[NUM_MOUNTS * 6] = {};
    for (int c : cams) { macs[(c - 1) * 6] = 0x24; macs[(c - 1) * 6 + 5] = (uint8_t)c; }
    hub_ui_update_mount_table(1, macs, 5);
    hub_ui_update_mount_table(6, macs + 30, 13);
    hub_ui_update_mount_table(19, macs + 108, 2);
}
static const MountLine *line_of(int cam) {
    for (auto &l : _mp_line) if (l.box && !hidden(l.box) && l.cam == cam) return &l;
    return nullptr;
}
static int lines() { int n = 0; for (auto &l : _mp_line) n += l.box && !hidden(l.box); return n; }
static const char *called(const char *utf8) { static char b[64]; plain(b, sizeof b, utf8); return b; }
// The frame round row i's tile on Home.
static int air(int i) {
    if (!lv_obj_get_style_outline_width(_tile_col[i], LV_PART_MAIN)) return ONAIR_OFF;
    return lv_color_eq(lv_obj_get_style_outline_color(_tile_col[i], LV_PART_MAIN), air_color(ONAIR_PROGRAM)) ? ONAIR_PROGRAM : ONAIR_PREVIEW;
}
static int asked_n, wrote;

static void plan() {
    // A. a hub that never says a word about locations
    then(29000, [] { CHECK(raw(DISP_MSG_GET_MOUNT_TABLE) == 10, "A: asked %d times in 29 s", raw(DISP_MSG_GET_MOUNT_TABLE)); });
    then(20000, [] {
        CHECK(raw(DISP_MSG_GET_MOUNT_TABLE) == 10, "A: still asking after 49 s: %d times", raw(DISP_MSG_GET_MOUNT_TABLE));
        CHECK(rows(1, 2, 3, 4, 5), "A: the cameras are %s", said());
        CHECK(reads(_tile_name[4], "CAM 5") && reads(_home_none, ""), "A: the last tile reads '%s'", text(_tile_name[4]));
        CHECK(reads(_top_place[0], ""), "A: the top bar says '%s'", text(_top_place[0]));
        goto_(NavAction::GOTO_CONFIG); });
    then(200, [] { press(_cfg_btn_mounts); });
    then(50, [] {
        CHECK(hidden(_mp_where) && hidden(_mp_place[0]) && hidden(_mp_place[1]), "A: asked where it is");
        CHECK(line_of(1) && reads(line_of(1)->mac, "24:58:7C:10:20:90"), "A: CAM 1's line reads '%s'", text(_mp_line[0].mac));
        CHECK(lines() == 5, "A: %d lines on the Mounts page", lines());

    // B. one location
        location(0, 1, { 1, 2, 3, 4, 5 }, "Concert Hall"); forget(); });
    then(100, [] {
        CHECK(rows(1, 2, 3, 4, 5) && all() == 0, "B: the cameras are %s, and %d commands went out", said(), all());
        CHECK(hidden(_mp_where) && hidden(_mp_place[0]), "B: one location, and it asks which");
        CHECK(reads(_top_place[2], ""), "B: one location, and the top bar says '%s'", text(_top_place[2]));
        CHECK(reads(line_of(1)->mac, "24:58:7C:10:20:90"), "B: CAM 1's line reads '%s'", text(line_of(1)->mac));
        CHECK(Preferences::writes() == 0, "B: nothing has changed, and it was written down"); });

    // C. two: heard one after the other, and not believed until both are in
    then(4000, [] { CHECK(raw(DISP_MSG_GET_MOUNT_TABLE) == 0, "B: everything is known, and it asks again");
                    location(1, 3, { 6, 7, 12 }, "Foyer"); });
    then(50, [] { CHECK(!hidden(_mp_where) && !hidden(_mp_place[0]) && !hidden(_mp_place[1]) && hidden(_mp_place[2]),
                        "C: two locations, and not two buttons");
                  CHECK(reads(_mp_where, "This Display Is At"), "C: above them stands '%s'", text(_mp_where));
                  CHECK(strcmp(on(_mp_place[0]), "Concert Hall") == 0 && strcmp(on(_mp_place[1]), "Foyer") == 0,
                        "C: the buttons read '%s' and '%s'", on(_mp_place[0]), on(_mp_place[1]));
                  CHECK(blue(_mp_place[0]) && !blue(_mp_place[1]), "C: the wrong one is blue");
                  CHECK(reads(_top_place[2], "Concert Hall") && reads(_top_place[0], "Concert Hall"),
                        "C: the top bar says '%s'", text(_top_place[2]));
                  CHECK(rows(1, 2, 3, 4, 5) && all() == 0, "C: nothing was chosen, and the cameras are %s", said());
                  goto_(NavAction::GOTO_POSITIONS); });
    then(100, [] { CHECK(reads(_top_place[1], "Concert Hall"), "C: on Positions the top bar says '%s'", text(_top_place[1]));

    // D. the foyer: 6, 7 and 12.  6 and 7 have been heard; what they said shows nowhere
        status(6); status(7, 1, FLAG_HAS_SLIDER);
        CHECK(_cam[0].rssi == -54 && _cam[1].rssi == -61, "D: CAM 6 or 7 wrote over the hall's");
        goto_(NavAction::GOTO_CONFIG); });
    then(200, [] { press(_cfg_btn_mounts); });
    then(50, [] { forget(); press(_mp_place[1]); });
    then(50, [] {
        CHECK(rows(6, 7, 12, 0, 0), "D: at the foyer the cameras are %s", said());
        CHECK(sent(CMD_GET_STATUS, 6) == 1 && sent(CMD_GET_STATUS, 7) == 1 && all() == 2,
              "D: %d commands went out, asking 6 and 7 how they are should be all", all());
        CHECK(blue(_mp_place[1]) && !blue(_mp_place[0]), "D: the foyer was pressed, and is not blue");
        CHECK(reads(_top_place[2], "Foyer") && reads(_top_place[0], "Foyer"), "D: the top bar says '%s'", text(_top_place[2]));
        CHECK(strcmp(on(_cfg_cam_btns[0]), "CAM 6") == 0 && strcmp(on(_cfg_cam_btns[2]), "CAM 12") == 0,
              "D: Config's buttons read '%s', '%s'", on(_cfg_cam_btns[0]), on(_cfg_cam_btns[2]));
        CHECK(hidden(_cfg_cam_btns[3]) && hidden(_cfg_cam_btns[4]) && !hidden(_cfg_cam_btns[2]), "D: Config has buttons for empty rows");
        CHECK(!hidden(_mp_page), "D: choosing the location left the Mounts page");
        CHECK(Preferences::writes() == 1, "D: the choice was written %d times", Preferences::writes());
        goto_(NavAction::GOTO_STATUS_FROM_CONFIG); });
    then(200, [] {
        CHECK(reads(_tile_name[0], "CAM 6") && reads(_tile_name[1], "CAM 7") && reads(_tile_name[2], "CAM 12"),
              "D: the tiles read '%s', '%s', '%s'", text(_tile_name[0]), text(_tile_name[1]), text(_tile_name[2]));
        CHECK(!hidden(_tile_obj[2]) && !hidden(_tile_top[2]) && hidden(_tile_obj[3]) && hidden(_tile_top[4]), "D: an empty row has a tile");
        for (int i = 0; i < 5; i++) {
            CHECK(!_cam[i].connected && reads(_tile_cstat[i], "OFFLINE") && reads(_tile_state[i], "") && reads(_tile_rssi[i], ""),
                  "D: row %d still shows the old camera: '%s' '%s'", i, text(_tile_cstat[i]), text(_tile_state[i]));
            CHECK(!_slots[i].slot_occupied && !_cam[i].pt_preset && !_cam[i].flags && !_cam[i].cam_linked,
                  "D: row %d still has the old camera's positions, speeds or lens", i); }
        CHECK(reads(_home_none, ""), "D: three cameras, and it says '%s'", text(_home_none));
        status(6); status(7, 1, FLAG_HAS_SLIDER); status(1, 2);
        hub_ui_update_slots(7, 0x0007, 0x0002, 0xFF, 0); hub_ui_update_slots(1, 0x03FF, 0x0001, 0xFF, 0);
        hub_ui_update_preset(7, 3, 2); hub_ui_update_preset(1, 4, 4); });
    then(50, [] {
        CHECK(reads(_tile_cstat[1], "CONNECTED") && reads(_tile_rssi[1], "-47 dBm") && reads(_tile_state[1], "JOGGING"),
              "D: CAM 7 reports, and its tile reads '%s' '%s'", text(_tile_cstat[1]), text(_tile_rssi[1]));
        CHECK(_slots[1].slot_occupied == 7 && _cam[1].pt_preset == 3, "D: CAM 7's positions or speeds went astray");
        CHECK(reads(_tile_state[0], "IDLE") && !_slots[0].slot_occupied && !_cam[0].pt_preset, "D: CAM 1 of the hall wrote on the foyer's CAM 6");

    // E. everything on CAM 7's row goes to 7
        forget(); goto_(NavAction::GOTO_POSITIONS); });
    then(200, [] { press(_pos_slot_btn[1][2]); press(_pos_focus[1]); press(_pos_pt_dial[1].arc); press(_pos_sl_dial[1].arc);
                   CHECK(!_pos_slot_btn[3][0] && !_pos_focus[4], "E: Positions has a row for an empty one"); });
    then(500, [] {
        CHECK(sent(CMD_GOTO_SLOT, 7) == 1 && sent(CMD_CAM_CONTROL, 7) == 1, "E: on Positions, %d recalls and %d autofocus went to CAM 7",
              sent(CMD_GOTO_SLOT, 7), sent(CMD_CAM_CONTROL, 7));
        CHECK(to(7) == all() && all() >= 2, "E: on Positions, %d of %d commands went to CAM 7", to(7), all());
        goto_(NavAction::OPEN_DETAIL, 1); });
    then(200, [] {
        CHECK(strcmp(on(_det_cam_btns[1]), "CAM 7") == 0 && hidden(_det_cam_btns[3]), "E: its own screen says '%s'", on(_det_cam_btns[1]));
        press(_det_pos_btn[0]);                                    // recalled
        press(_det_set_btn); press(_det_pos_btn[5]);               // stored
        press(_det_clear_btn); press(_det_pos_btn[1]); press(_det_clear_btn);
        ev_det_pt_click(nullptr); ev_det_sl_click(nullptr);
        ev_detail_focus(nullptr);
        run_press(); });
    then(5300, [] { run_release();
        finger_on(_joy_pt.bg); _finger_x += 60; });
    then(300, [] { _finger = false; });
    then(200, [] {
        for (uint8_t c : { CMD_GOTO_SLOT, CMD_STORE_POS, CMD_CLEAR_POS, CMD_SET_ACTIVE_PRESET, CMD_CAM_CONTROL, CMD_START_RUN })
            CHECK(sent(c, 7), "E: command 0x%02X did not go to CAM 7", c);
        CHECK(_jogs.size() > 5 && _jogs.back().pan == 0, "E: the stick sent %d jogs", (int)_jogs.size());
        CHECK(to(7) == all(), "E: on its own screen, %d of %d went to CAM 7", to(7), all());
        forget(); goto_(NavAction::GOTO_CONFIG); });
    then(200, [] { press(_cfg_cam_btns[1]); });
    then(200, [] {
        CHECK(sent(CMD_GET_CONFIG, 6) == 1 && sent(CMD_GET_CONFIG, 7) == 1, "E: Config asked 6 %d and 7 %d times",
              sent(CMD_GET_CONFIG, 6), sent(CMD_GET_CONFIG, 7));
        CHECK(_cfg_known, "E: CAM 7's settings came and were not shown");
        forget();
        press(_cfg_home.btn[0]); press(_cfg_home.btn[2]); press(_cfg_btn_apply); });
    then(50, [] {
        CHECK(sent(CMD_FIND_HOME, 7) == 1 && sent(CMD_SET_REF, 7) == 1 && sent(CMD_SET_SPEED_PRESET, 7) == 8 && sent(CMD_SET_ORIENTATION, 7) == 1,
              "E: Config sent CAM 7 %d homings, %d references, %d speeds", sent(CMD_FIND_HOME, 7), sent(CMD_SET_REF, 7), sent(CMD_SET_SPEED_PRESET, 7));
        CHECK(to(7) == all(), "E: on Config, %d of %d went to CAM 7", to(7), all());
        hub_ui_notify_home_complete(2, AXIS_ZOOM); hub_ui_notify_home_complete(6, AXIS_ZOOM); });
    then(50, [] {
        CHECK(reads(_cfg_home.say[0], "homing..."), "E: CAM 2 and 6 are home, and CAM 7's zoom is '%s'", text(_cfg_home.say[0]));
        hub_ui_notify_home_complete(7, AXIS_ZOOM); });
    then(50, [] {
        CHECK(reads(_cfg_home.say[0], "homed"), "E: CAM 7 is home, and its zoom is '%s'", text(_cfg_home.say[0]));
        forget(); ev_estop(nullptr);
        CHECK(_sent.size() == 1 && _sent[0].cmd == CMD_E_STOP && _sent[0].mount == 0, "E: the E-STOP did not go to every mount");

    // F. an empty row
        forget();
        const uint8_t p[8] = { 1 };
        for (int r : { 3, 4, 5, 255 }) to_cam((uint8_t)r, CMD_JOG, p, 8);
        CHECK(all() == 0, "F: an empty row was sent something");
        CHECK(row_of(0) < 0, "F: a message about no camera is taken for the empty row %d", row_of(0));
        goto_(NavAction::GOTO_STATUS_FROM_CONFIG); });
    then(200, [] { forget(); location(1, 3, {}, "Foyer"); });
    then(100, [] {
        CHECK(rows(0, 0, 0, 0, 0) && hidden(_tile_obj[0]) && hidden(_tile_top[0]), "F: no cameras, and they are %s", said());
        CHECK(strstr(text(_home_none), "No cameras here yet"), "F: no cameras, and Home says '%s'", text(_home_none));
        _fake_pad.in.rx = 0.9f; _fake_pad.in.buttons = PAD_BTN_SOUTH | PAD_BTN_UP | PAD_BTN_R1; });
    then(300, [] { _fake_pad.in = PadInput(); goto_(NavAction::GOTO_POSITIONS); });
    then(200, [] { CHECK(_pos_none && strstr(text(_pos_none), "No cameras"), "F: no cameras, and Positions says '%s'", text(_pos_none));
                   CHECK(all() == 0, "F: no cameras, and the controller sent %d", all());
                   CHECK(strcmp(text(_pad_num[1]), "") == 0, "F: no cameras, and the controller drives '%s'", text(_pad_num[1]));
                   goto_(NavAction::GOTO_CONFIG); });
    then(200, [] { CHECK(!hidden(_mp_page) && hidden(_cfg_left), "F: no cameras, and Config shows one's settings");
                   CHECK(all() == 0, "F: no cameras, and Config sent %d", all());
                   location(1, 3, { 6, 7, 12 }, "Foyer"); });
    then(100, [] { CHECK(rows(6, 7, 12, 0, 0), "F: they are back, and it shows %s", said());
                   goto_(NavAction::GOTO_POSITIONS); });
    then(200, [] { CHECK(_pos_slot_btn[2][0] && reads(_pos_none, ""), "F: they are back, and Positions says '%s'", text(_pos_none));
                   goto_(NavAction::GOTO_STATUS_FROM_POSITIONS); });

    // G. the controller's stick held while the location's cameras change: 6 was moving
    then(200, [] { status(6); status(7); _pad_cam = 0; });
    then(200, [] { forget(); _fake_pad.in.rx = 0.9f; });
    then(300, [] { CHECK(_jogs.size() > 2 && _jogs.back().mount == 6 && _jogs.back().pan > 100, "G: the controller does not move CAM 6");
                   both({ 1, 2, 3, 4, 5 }, { 8, 7, 12 }); status(8); });
    then(20, [] { CHECK(rows(8, 7, 12, 0, 0), "G: CAM 6 went out, 8 came, and it shows %s", said());
                  CHECK(!_jogs.empty() && _jogs.back().mount == 6 && _jogs.back().pan == 0, "G: CAM 6 was not stopped");
                  CHECK(reads(_pad_num[0], "8"), "G: the controller drives CAM 8, and the top bar says %s", text(_pad_num[0])); });
    then(30, [] { status(8); asked_n = (int)_jogs.size(); });
    then(500, [] { CHECK((int)_jogs.size() == asked_n, "G: the held stick moves CAM %d now", _jogs.back().mount);
                   _fake_pad.in.rx = 0; });
    then(200, [] { CHECK((int)_jogs.size() == asked_n, "G: letting the stick go sent something"); _fake_pad.in.rx = 0.9f; });
    then(300, [] { CHECK((int)_jogs.size() > asked_n && _jogs.back().mount == 8, "G: let go and pushed again, CAM 8 does not move");
                   _fake_pad.in.rx = 0; });

    // H. a finger: on the stick of CAM 8's own screen
    then(600, [] { CHECK(_jogs.back().pan == 0, "G: the stick is up and CAM 8 still moves");
                   _pad_cam = 2; both({ 1, 2, 3, 4, 5 }, { 0, 8, 0, 7 }); });
    then(100, [] { CHECK(_pad_cam == 1 && reads(_pad_num[0], "8"), "G: the controller's row is empty now, and it drives row %d, '%s'", _pad_cam, text(_pad_num[0]));
                   both({ 1, 2, 3, 4, 5 }, { 8, 7, 12 }); });
    then(100, [] { status(8); status(7); goto_(NavAction::OPEN_DETAIL, 0); });
    then(200, [] { forget(); finger_on(_joy_pt.bg); _finger_x += 60; });
    then(200, [] { CHECK(!_jogs.empty() && _jogs.back().mount == 8 && _jogs.back().pan > 0, "H: the finger does not move CAM 8");
                   both({ 1, 2, 3, 4, 5 }, { 6, 7, 12 }); });
    then(50, [] { CHECK(!_jogs.empty() && _jogs.back().mount == 8 && _jogs.back().pan == 0, "H: CAM 8 was not stopped");
                  CHECK(lv_scr_act() == _scr_status, "H: CAM 8 went out, and its screen is still up");
                  status(6); asked_n = (int)_jogs.size(); });
    then(600, [] { CHECK((int)_jogs.size() == asked_n, "H: the finger still down moves CAM %d", _jogs.back().mount); _finger = false; });
    then(200, [] { CHECK((int)_jogs.size() == asked_n, "H: lifting the finger sent something");
                   CHECK(lv_scr_act() == _scr_status, "H: lifting the finger opened a camera");
                   finger_on(_tile_obj[0]); });
    then(100, [] { _finger = false; });
    then(200, [] { CHECK(lv_scr_act() == _scr_detail && _detail_cam == 0, "H: a new tap does nothing");
                   goto_(NavAction::GOTO_POSITIONS); });
    // ... on a position of CAM 6's row
    then(200, [] { hub_ui_update_slots(6, 0x03FF, 0, 0xFF, 0); forget(); finger_on(_pos_slot_btn[0][0]); });
    then(100, [] { both({ 1, 2, 3, 4, 5 }, { 8, 7, 12 }); });
    then(50, [] { status(8); hub_ui_update_slots(8, 0x03FF, 0, 0xFF, 0); });
    then(100, [] { _finger = false; });
    then(200, [] { CHECK(lv_scr_act() == _scr_positions && sent(CMD_GOTO_SLOT) == 0, "H: lifted, and CAM %d moves to a position",
                         _sent.empty() ? 0 : _sent.back().mount);
                   finger_on(_pos_slot_btn[0][0]); });
    then(100, [] { _finger = false; });
    then(200, [] { CHECK(sent(CMD_GOTO_SLOT, 8) == 1 && sent(CMD_GOTO_SLOT) == 1, "H: a new tap does not reach CAM 8");
                   both({ 1, 2, 3, 4, 5 }, { 8, 7, 12, 13 }); });
    then(50, [] { CHECK(_pos_slot_btn[3][0] && lv_scr_act() == _scr_positions, "D: CAM 13 was added, and Positions has no row for it");
                  both({ 1, 2, 3, 4, 5 }, { 8, 7, 12 }); });
    then(50, [] { CHECK(!_pos_slot_btn[3][0], "D: CAM 13 was taken out, and Positions still has its row");
                  goto_(NavAction::GOTO_CONFIG); });
    // ... on Home Zoom in CAM 8's settings
    then(200, [] { forget(); finger_on(_cfg_home.btn[0]); });
    then(100, [] { both({ 1, 2, 3, 4, 5 }, { 6, 7, 12 }); });
    then(50, [] { status(6); });
    then(100, [] { _finger = false; });
    then(200, [] { CHECK(sent(CMD_FIND_HOME) == 0, "H: lifted, and CAM %d looks for its end stop", _sent.back().mount);
                   goto_(NavAction::GOTO_STATUS_FROM_CONFIG); });
    // ... and on RUN, held for five seconds
    then(200, [] { hub_ui_update_slots(6, 0x0007, 0, 0xFF, 0); goto_(NavAction::OPEN_DETAIL, 0); });
    then(200, [] { forget(); finger_on(_det_run_btn); });
    then(2000, [] { CHECK(_run_press == RunPress::HOLDING, "H: RUN is not being held");
                    both({ 1, 2, 3, 4, 5 }, { 8, 7, 12 }); });
    then(50, [] { status(8); hub_ui_update_slots(8, 0x0007, 0, 0xFF, 0); goto_(NavAction::OPEN_DETAIL, 0); });
    then(4000, [] { CHECK(sent(CMD_START_RUN) == 0, "H: RUN held on CAM 6 started CAM %d", _sent.back().mount); _finger = false; });
    then(300, [] { CHECK(sent(CMD_START_RUN) == 0, "H: RUN let go started something"); goto_(NavAction::DETAIL_BACK); });

    // I. a subject being set up on CAM 7, a look-at mount
    then(200, [] { status(7, 0, FLAG_HAS_SLIDER | FLAG_LOOK_AT_MODE); goto_(NavAction::OPEN_DETAIL, 1); });
    then(200, [] { forget(); press(_det_set_btn); press(_det_pos_btn[0]);
                   CHECK(sent(CMD_ADD_SUBJECT_START, 7) == 1 && _calib_state == 1, "I: no subject is being set up on CAM 7");
                   hub_ui_update_subject_mask(7, 0x07); hub_ui_notify_look_at_status(7, 2);
                   CHECK(_active_la_subject[1] == 2 && _subject_mask[1] == 7, "I: CAM 7's subjects are not shown");
                   // Its positions have come while the screen was being drawn: they wait.
                   mutex_busy() = true; hub_ui_update_slots(7, 0x03FF, 0, 0xFF, 0); mutex_busy() = false;
                   CHECK(_slots_dirty[1], "I: CAM 7's positions did not have to wait");
                   both({ 1, 2, 3, 4, 5 }, { 8, 9, 12 });
                   hub_ui_tick(); });
    then(50, [] { CHECK(sent(CMD_ADD_SUBJECT_ABORT, 7) == 1 && sent(CMD_ADD_SUBJECT_ABORT) == 1, "I: CAM 7 was not told that it is over");
                  CHECK(_calib_state == 0 && lv_scr_act() == _scr_status, "I: the set-up goes on with CAM 9");
                  CHECK(_active_la_subject[1] == -1 && _subject_mask[1] == 0, "I: CAM 9 has CAM 7's subjects");
                  CHECK(!_slots[1].slot_occupied, "I: CAM 9 has CAM 7's positions");

    // J. a row that keeps its camera: CAM 8's screen, its speeds, a slot, while the others change
        hub_ui_update_preset(8, 3, 0); hub_ui_update_slots(8, 0x0155, 0x0010, 0xFF, 0);
        goto_(NavAction::OPEN_DETAIL, 0); });
    then(200, [] { press(_det_set_btn); forget(); both({ 1, 2, 3, 4, 5 }, { 8, 7, 6, 13 }); });
    then(100, [] {
        CHECK(rows(8, 7, 6, 13, 0), "J: it shows %s", said());
        CHECK(lv_scr_act() == _scr_detail && _detail_cam == 0, "J: CAM 8 stays, and its screen went");
        CHECK(_cam[0].connected && _cam[0].pt_preset == 3 && _slots[0].slot_occupied == 0x155, "J: CAM 8 stays, and lost what it had");
        CHECK(_det_set_pending, "J: CAM 8 stays, and SET was called off");
        CHECK(to(8) == 0 && sent(CMD_GET_STATUS, 7) == 1 && sent(CMD_GET_STATUS, 6) == 1 && all() == 2, "J: %d commands for two new cameras", all());
        CHECK(!hidden(_tile_obj[3]) && strcmp(on(_det_cam_btns[3]), "CAM 13") == 0, "J: the fourth row reads '%s'", on(_det_cam_btns[3]));
        ev_detail_set(nullptr);
        goto_(NavAction::GOTO_CONFIG); });

    // K. Config: CAM 8's settings on the screen, one of them changed, and then it is another camera's
    then(300, [] { CHECK(_cfg_known && _cfg_cam == 0, "K: CAM 8's settings are not there");
                   lv_obj_send_event(_cfg_sliders[0][0], LV_EVENT_VALUE_CHANGED, nullptr);
                   CHECK(_cfg_touched, "K: a slider moved, and nothing was changed");
                   both({ 1, 2, 3, 4, 5 }, { 8, 6 }); });
    then(50, [] { CHECK(_cfg_known && _cfg_touched, "J: CAM 8 stays, and its changed settings are gone");
                  forget(); both({ 1, 2, 3, 4, 5 }, { 6, 8 }); });
    then(20, [] { CHECK(!_cfg_known && !_cfg_touched && _cfg_cam == 0, "K: CAM 6 has CAM 8's settings");
                  status(6); });
    then(1100, [] { CHECK(sent(CMD_GET_CONFIG, 6) == 1 && _cfg_known, "K: CAM 6 was asked for its own %d times", sent(CMD_GET_CONFIG, 6));
                   goto_(NavAction::GOTO_STATUS_FROM_CONFIG); });
    then(200, [] { CHECK(sent(CMD_SET_SPEED_PRESET) == 0 && sent(CMD_SET_ORIENTATION) == 0, "K: CAM %d got settings", _sent.back().mount);
                   goto_(NavAction::GOTO_CONFIG); });
    then(300, [] { status(8); press(_cfg_cam_btns[1]); });
    then(300, [] { CHECK(_cfg_cam == 1 && _cfg_known, "K: CAM 8 is not shown"); both({ 1, 2, 3, 4, 5 }, { 0, 0, 14 }); });
    then(50, [] { CHECK(_cfg_cam == 2 && hidden(_mp_page) && !_cfg_known, "K: the settings are of row %d", _cfg_cam);
                  CHECK(hidden(_cfg_cam_btns[0]) && !hidden(_cfg_cam_btns[2]), "K: only the third row has a camera");
                  goto_(NavAction::GOTO_STATUS_FROM_CONFIG); });
    then(200, [] { goto_(NavAction::GOTO_CONFIG); });
    then(200, [] { CHECK(_cfg_cam == 2, "K: Config opens on row %d, which is empty", _cfg_cam);
                   both({ 1, 2, 3, 4, 5 }, { 6, 7, 12 }); });

    // L. a power cut
    then(100, [] {
        CHECK(rows(6, 7, 12, 0, 0), "L: it shows %s", said());
        wrote = Preferences::writes();
        both({ 1, 2, 3, 4, 5 }, { 6, 7, 12 }); });
    then(100, [] {
        CHECK(Preferences::writes() == wrote, "L: the same again, and it was written again");
        auto off = [] { static const uint8_t NEW[5] = { 1, 2, 3, 4, 5 }; memcpy(_row_cam, NEW, 5); _here = 0; };
        std::string &kept = Preferences::all()["place/at"];
        CHECK(kept == std::string("\1\6\7\14\0\0", 6), "L: %d bytes were kept", (int)kept.size());
        off(); place_load();
        CHECK(_here == 1 && rows(6, 7, 12, 0, 0), "L: back on, it is at location %d with %s", _here, said());
        const std::string good = kept;
        for (std::string bad : { std::string("\1\6\7\115\0\0", 6), std::string("\11\6\7\14\0\0", 6), std::string("\1\6\7", 3), std::string("") }) {
            kept = bad; off(); place_load();
            if (_here != 0 || !rows(1, 2, 3, 4, 5)) { _fails++; printf("FAIL L: rubbish was believed: at %d with %s\n", _here, said()); }
        }
        kept = good; off(); place_load(); });

    // M. the foyer is removed
    then(100, [] { location(0, 1, { 1, 2, 3, 4, 5 }, "Concert Hall"); });
    then(100, [] {
        CHECK(rows(0, 0, 0, 0, 0), "M: its location is gone, and it shows %s", said());
        CHECK(strstr(text(_home_none), "is gone"), "M: Home says '%s'", text(_home_none));
        CHECK(reads(_top_place[0], ""), "M: the top bar says '%s'", text(_top_place[0]));
        CHECK(!hidden(_mp_page), "M: Config still shows a camera's settings");
        CHECK(!hidden(_mp_where) && reads(_mp_where, "Choose Where This Display Is"), "M: it asks '%s'", text(_mp_where));
        CHECK(!hidden(_mp_place[0]) && hidden(_mp_place[1]) && !blue(_mp_place[0]), "M: the choice is not the one that is left");
        location(0, 3, { 1, 2, 3, 4, 5 }, "Concert Hall"); });          // another one takes its number
    then(50, [] { CHECK(rows(0, 0, 0, 0, 0), "M: the new one has not been heard of yet, and it shows %s", said());
                  location(1, 3, { 16, 17 }, "Foyer"); });
    then(50, [] { CHECK(rows(16, 17, 0, 0, 0), "M: it is there again, and it shows %s", said());
                  location(1, 3, {}, "Foyer"); goto_(NavAction::GOTO_POSITIONS); });
    then(100, [] { CHECK(strstr(text(_pos_none), "No cameras here yet"), "M: Positions says '%s'", text(_pos_none));
                   location(0, 1, { 1, 2, 3, 4, 5 }, "Concert Hall"); });
    then(50, [] { CHECK(strstr(text(_pos_none), "is gone"), "M: gone, and Positions says '%s'", text(_pos_none));
                  goto_(NavAction::GOTO_CONFIG); });
    then(100, [] { press(_mp_place[0]); });
    then(100, [] { CHECK(rows(1, 2, 3, 4, 5) && _here == 0, "M: the hall was chosen, and it shows %s", said());
                   CHECK(hidden(_mp_where) && hidden(_mp_place[0]), "M: one location, chosen, and it still asks");

    // N. nine mounts paired, this display at the foyer
        both({ 1, 2, 3, 4, 5 }, { 6, 7, 12 }); paired({ 1, 2, 3, 6, 7, 12, 15, 19, 20 }); });
    then(50, [] { press(_mp_place[1]); });
    then(50, [] {
        status(15); hub_ui_set_disconnected(6); hub_ui_set_disconnected(1); });
    then(1100, [] {
        static const uint8_t WANT[9] = { 6, 7, 12, 1, 2, 3, 15, 19, 20 };
        CHECK(lines() == 9, "N: nine are paired, and %d lines are there", lines());
        for (int k = 0; k < 9; k++) CHECK(_mp_line[k].cam == WANT[k], "N: line %d is CAM %d, not %d", k, _mp_line[k].cam, WANT[k]);
        CHECK(reads(line_of(12)->name, "CAM 12") && reads(line_of(12)->mac, "24:00:00:00:00:0C"), "N: CAM 12 reads '%s'", text(line_of(12)->mac));
        CHECK(reads(line_of(1)->mac, "24:00:00:00:00:01    at Concert Hall") && reads(line_of(1)->state, "offline"),
              "N: CAM 1 reads '%s', '%s'", text(line_of(1)->mac), text(line_of(1)->state));
        CHECK(reads(line_of(15)->mac, "24:00:00:00:00:0F    at no location yet") && reads(line_of(15)->state, "ONLINE  -55 dBm"),
              "N: CAM 15 reads '%s', '%s'", text(line_of(15)->mac), text(line_of(15)->state));
        CHECK(lv_obj_get_scroll_bottom(_mp_list) > 100, "N: nine lines, and the list does not scroll");
        CHECK(lv_obj_get_scroll_top(_mp_list) == 0, "N: the list does not start at its top");
        forget(); press(line_of(20)->forget); });
    then(50, [] {
        CHECK(raw(DISP_MSG_PAIR_FORGET) == 1 && _raw_last == std::vector<uint8_t>{ 20 }, "N: FORGET on CAM 20 forgot %d",
              _raw_last.empty() ? 0 : _raw_last[0]);
        paired({ 1, 6 }); });
    then(50, [] {
        CHECK(lines() == 4, "N: two are paired, and with this location's others that is %d lines", lines());
        CHECK(reads(line_of(7)->mac, "not paired") && hidden(line_of(7)->forget) && !hidden(line_of(6)->forget), "N: CAM 7 reads '%s'", text(line_of(7)->mac));
        const uint8_t a[6] = { 1, 2, 3, 4, 5, 6 }, b[6] = { 0x24, 0, 0, 0, 0, 14 };
        hub_ui_notify_pair_conflict(14, a, b); });
    then(50, [] {
        CHECK(!hidden(_pc_panel) && strstr(text(_pc_l2), "CAM 14 "), "N: a second CAM 14, and the question reads '%s'", text(_pc_l2));
        ev_pc_replace(nullptr); });
    then(50, [] {
        CHECK(raw(DISP_MSG_PAIR_DECIDE) == 1 && _raw_last[0] == 14 && _raw_last[1] == 1, "N: REPLACE on CAM 14 went out for %d", _raw_last[0]);
        goto_(NavAction::GOTO_STATUS_FROM_CONFIG); });

    // O. CAM 7 on air, 12 on preview, 2 (at the hall) on air
    then(200, [] { status(6); status(7); on_air(ONAIR_ATEM, 1 << 6 | 1 << 1, 1 << 11); });
    then(50, [] {
        CHECK(air(1) == ONAIR_PROGRAM && air(2) == ONAIR_PREVIEW && air(0) == ONAIR_OFF, "O: the frames are %d %d %d", air(0), air(1), air(2));
        both({ 1, 2, 3, 4, 5 }, { 7, 6, 2 }); });
    then(50, [] {
        CHECK(air(0) == ONAIR_PROGRAM && air(1) == ONAIR_OFF && air(2) == ONAIR_PROGRAM, "O: the rows changed, and the frames are %d %d %d", air(0), air(1), air(2));
        on_air(ONAIR_NOBODY, 0, 0);

    // P. names
        CHECK(strcmp(called("Caf\u00e9 Z\u00fcrich"), "Cafe Zurich") == 0, "P: an accent: '%s'", called("Caf\u00e9 Z\u00fcrich"));
        CHECK(strcmp(called("\u00c5rhus \u00d8st"), "Arhus Ost") == 0, "P: a capital: '%s'", called("\u00c5rhus \u00d8st"));
        CHECK(strcmp(called("\u201cMain\u201d \u2013 it\u2019s"), "\"Main\" - it's") == 0, "P: quotes: '%s'", called("\u201cMain\u201d \u2013 it\u2019s"));
        CHECK(strcmp(called("\U0001F3AC \u0141\u00f3d"), "? ?od") == 0, "P: what the font has not: '%s'", called("\U0001F3AC \u0141\u00f3d"));
        CHECK(strcmp(called("Caf\xc3"), "Caf?") == 0 && strcmp(called("x\xe2\x80"), "x?") == 0, "P: cut in a letter: '%s'", called("Caf\xc3"));
        char five[5]; plain(five, sizeof five, "Foyer upstairs");
        CHECK(strcmp(five, "Foye") == 0, "P: too long for its place: '%s'", five);
        location(0, 7, { 1, 2, 3, 4, 5 }, ""); location(1, 7, { 6, 7, 12 }, "0123456789ABCDEF"); location(2, 7, { 8 }, "Caf\u00e9"); });
    then(50, [] {
        CHECK(reads(_top_place[0], "0123456789ABCDEF"), "P: sixteen letters read '%s'", text(_top_place[0]));
        goto_(NavAction::GOTO_CONFIG); });
    then(200, [] { press(_cfg_btn_mounts); });
    then(50, [] {
        CHECK(strcmp(on(_mp_place[0]), "Location 1") == 0 && strcmp(on(_mp_place[2]), "Cafe") == 0 && hidden(_mp_place[3]),
              "P: the buttons read '%s' and '%s'", on(_mp_place[0]), on(_mp_place[2]));

    // Q. too short, out of range, only some of them, and a screen that is busy
        forget();
        const uint8_t none[7] = { 1, 7, 1, 1, 1, 1, 1 }, four[7] = { 4, 7, 1, 2, 3, 4, 5 };
        hub_ui_update_location(none, 6); hub_ui_update_location(four, 7); });
    then(50, [] { CHECK(rows(6, 7, 12, 0, 0), "Q: half a message was believed: %s", said());
                  location(1, 7, { 6, 21, 255, 20 }, "Foyer"); });
    then(50, [] { CHECK(rows(6, 0, 0, 20, 0), "Q: cameras 21 and 255: %s", said());
                  both({ 1, 2, 3, 4, 5 }, { 6, 7, 12 }); });
    then(50, [] { forget(); location(0, 11, { 1, 2, 3, 4 }, "Hall"); location(1, 11, { 9, 10 }, "Foyer"); });      // and 3 got lost
    then(2000, [] { CHECK(rows(6, 7, 12, 0, 0), "Q: one of three is missing, and it shows %s", said());
                    CHECK(raw(DISP_MSG_GET_MOUNT_TABLE) == 0, "Q: asked again while they may still be coming"); });
    then(3000, [] { CHECK(raw(DISP_MSG_GET_MOUNT_TABLE) == 1, "Q: one of three is missing, and it was asked for %d times", raw(DISP_MSG_GET_MOUNT_TABLE));
                    location(3, 11, { 18 }, "Roof"); });
    then(50, [] { CHECK(rows(9, 10, 0, 0, 0) && !hidden(_mp_place[3]) && hidden(_mp_place[2]), "Q: all three are in, and it shows %s", said());
                  mutex_busy() = true;
                  press(_mp_place[0]); });
    then(200, [] { CHECK(rows(9, 10, 0, 0, 0), "Q: changed while the screen was being drawn"); mutex_busy() = false; });
    then(20, [] { CHECK(rows(1, 2, 3, 4, 0) && _here == 0, "Q: the choice got lost while the screen was busy: %s", said());

    // R. a hub that has stopped talking, and the mounts with it
        status(1); status(18);
        _heard_all_the_time = false; });
    then(CAM_STALE_MS - 2000, [] { CHECK(_cam[0].connected && _link[17].on, "R: given up too soon"); });
    then(3500, [] { CHECK(!_cam[0].connected && !_link[17].on, "R: nothing heard, and CAM 1 is still lit"); });
}
'''

print("the hub display at one of several locations: the real code, on a fake clock:")
# Two doors to the hub, and only one of them can send to every mount.
sends = [l.strip() for l in SRC.splitlines() if re.search(r"\b_send_cb\(", l)]
assert sends == ["if (_send_cb && row < 5 && _row_cam[row]) _send_cb(_row_cam[row], cmd, payload, plen);",
                 "_send_cb(MOUNT_BROADCAST, CMD_E_STOP, nullptr, 0);"], \
    "a command leaves the display by another way than to_cam():\n" + "\n".join(sends)
n = p4_host.play("display_locations", PLAN)
for line in ("A  a hub from before the locations: cameras 1 to 5 as ever",
             "B  one location: nothing about it anywhere",
             "C  two: its name in the top bar, the choice on the Mounts page",
             "D  the choice: other cameras, and nothing left of the old ones",
             "E  every command goes to the number in the row",
             "F  an empty row is never sent anything",
             "G  a held stick stops the old camera and moves nobody",
             "H  a held finger does nothing to the new camera",
             "I  a subject being set up is given up where it was",
             "J  a row that keeps its camera keeps everything",
             "K  Config follows, with the camera's own settings",
             "L  kept over a power cut; rubbish is not believed",
             "M  its location gone: no cameras, said so, asked",
             "N  every paired mount listed; FORGET names the right one",
             "O  red and green go by the camera's number",
             "P  names in letters the font has",
             "Q  lost, cut short, out of range; the screen busy",
             "R  a hub that has stopped: they go grey, all of them"):
    print(f"   {line:64s} OK")
print(f"   {n} checks")
print("\nALL CHECKS PASSED")
