"""SETUP on a mount's own round screen: which camera it is, from 1 to 20, on a number pad.

Asked for on 2026-12-24, with more mounts than five: "either a keypad to select a camera
between 1 and 20...".  SETUP had a button for each of the cameras 1 to 5; now it says which
camera the mount is, and a tap on that opens the pad.  Played on the sketch's own code with
a finger on the glass (amoled_host.py), as a new mount and as cameras 2, 3 and 20:

  1  a new mount starts on the pad, and looks for hubs meanwhile; without a number nothing
     can be saved
  2  every key gives the number that is on it, in the colour of that camera, and is the
     only one lit when the pad is opened again; BACK changes nothing
  3  SAVE stores the number and the hub; without another number there is nothing to save,
     and with one no scan is needed first
  4  a finger that slides off a key chooses nothing; one that rests on it, only at the lift
  5  held for 1.5 s: SETUP, and from there the camera's pairing, but not from the pad; the
     lift is then no tap on what the finger was on (SAVE, SCAN, BACK, the number)
  6  of the numbers in a mount's memory, 1 to 20 are taken and all others are not
  7  the big number on the main screen is whole and covers nothing, also with two digits

Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import amoled_host

PLAN = r'''
static const uint32_t COLOURS[5] = { 0xA5D6A7, 0x90CAF9, 0xD4B800, 0x80CBC4, 0xCE93D8 };
static const Net HUB = { "PTS-Hub", { 0xF4, 0x12, 0xFA, 0x55, 0x3E, 0x70 }, -41, 6 };

// Where things are on the glass, as a finger finds them.
static void key(int n)     { tap(91 + (n - 1) % 5 * 71, 111 + (n - 1) / 5 * 65); }
static void pad_back()     { tap(233, 371); }
static void the_camera()   { tap(233, 126); }
static void save()         { tap(247, 392); }
static void hold(int x, int y) {
    hub_ping(ONAIR_NOBODY, 0, 0);                  // in touch with its hub, as every 2 s
    finger_down(x, y); run(1700); finger_up(); run(100);
}

static lv_obj_t   *now_on()    { return lv_screen_active(); }
static std::string says()      { return lv_label_get_text(_setup_cam_lbl); }
static bool        can_save()  { return lv_color_eq(lv_obj_get_style_bg_color(_setup_save_btn, LV_PART_MAIN), COL_SETUP_SEL); }
static std::string keyboard(const std::string &s) { return s + "  " LV_SYMBOL_KEYBOARD; }
static bool coloured(uint32_t c) { return lv_color_eq(lv_obj_get_style_border_color(_setup_cam_btn, LV_PART_MAIN), lv_color_hex(c)); }
static bool only_lit(int n) {
    for (int i = 0; i < NUM_MOUNTS + 3; i++)
        if (lv_buttonmatrix_has_button_ctrl(_num_keys, i, LV_BUTTONMATRIX_CTRL_CHECKED) != (i + 1 == n)) return false;
    return true;
}

static void new_mount() {
    CHECK(now_on() == _num_scr && _setup_active, "1: a new mount does not start on the number pad");
    CHECK(_scans == 1 && _scan_why == MOUNT_SCAN_SETUP, "1: it is not looking for hubs: %d scans", _scans);
    CHECK(only_lit(0), "1: a key is lit before a number is chosen");
    _nets = { HUB };
    run(9000);
    CHECK(now_on() == _num_scr, "1: the pad was gone when the scan ended");
    pad_back();
    CHECK(now_on() == _setup_scr && says() == keyboard("WHICH CAMERA?"), "1: BACK, and it says %s", says().c_str());
    CHECK(coloured(0x9E9E9E), "1: without a number it is not grey");
    CHECK(_setup_sel_hub == 0 && !can_save(), "1: SAVE is green without a number");
    save();
    CHECK(_restarts == 0, "1: it saved without a number");

    int wrong = 0;
    for (int n = 1; n <= 20; n++) {
        the_camera();
        if (now_on() != _num_scr || !only_lit(n - 1)) { wrong++; printf("(before %d the wrong key was lit)\n", n); }
        if (std::to_string(n) != lv_buttonmatrix_get_button_text(_num_keys, n - 1)) { wrong++; printf("(key %d has %s on it)\n", n, lv_buttonmatrix_get_button_text(_num_keys, n - 1)); }
        key(n);
        if (now_on() != _setup_scr || says() != keyboard("CAMERA " + std::to_string(n)) || !can_save() || !coloured(COLOURS[(n - 1) % 5]))
            { wrong++; printf("(key %d: %s)\n", n, says().c_str()); }
    }
    CHECK(wrong == 0, "2: %d of the pad's keys do not do what is on them", wrong);
    the_camera();
    tap(110, 371); tap(356, 371);
    CHECK(now_on() == _num_scr, "2: beside BACK there is something to tap");
    pad_back();
    CHECK(now_on() == _setup_scr && says() == keyboard("CAMERA 20"), "2: BACK from the pad changed it to %s", says().c_str());

    the_camera(); key(14); save();
    CHECK(_restarts == 1, "3: SAVE, and %d restarts", _restarts);
    cfg_load();
    CHECK(_cfg_valid && _mount_id == 14 && !memcmp(_hub_mac, HUB.mac, 6) && _hub_channel == 6,
          "3: stored were camera %d and channel %d", _mount_id, _hub_channel);
}

static void paired_mount() {
    CHECK(now_on() == _main_scr && !_setup_active, "3: a mount with a number does not start on its main screen");
    _ms.hub_connected = true; ui_update(); run(300);
    hold(233, 233);
    CHECK(now_on() == _setup_scr && !_level_active, "5: held on the main screen, and SETUP is not there");
    CHECK(says() == keyboard("CAMERA 3") && _scan_n == 1 && !can_save(), "3: it opens with %s, SAVE %s", says().c_str(),
          can_save() ? "green" : "grey");
    save();
    CHECK(_restarts == 0, "3: it saved with nothing changed");
    the_camera(); CHECK(only_lit(3), "2: the lit key is not the mount's own number");
    key(17);
    CHECK(says() == keyboard("CAMERA 17") && can_save(), "3: another number, and SAVE is grey");
    the_camera(); key(3);
    CHECK(says() == keyboard("CAMERA 3") && !can_save(), "3: its own number again, and SAVE is green");

    // 4. a finger that is not sure
    the_camera();
    finger_down(91 + 71, 111 + 65); run(100); finger_down(91 + 2 * 71, 111 + 65); run(100); finger_up(); run(100);
    CHECK(now_on() == _num_scr && _setup_sel_id == 3, "4: slid from 7 to 8, and it is camera %d", _setup_sel_id);
    finger_down(91 + 71, 111 + 65); run(3000);
    CHECK(now_on() == _num_scr && _setup_sel_id == 3 && !_pair_active, "4: resting on 7 chose %d before the lift", _setup_sel_id);
    finger_up(); run(100);
    CHECK(now_on() == _setup_scr && _setup_sel_id == 7, "4: and at the lift it is camera %d", _setup_sel_id);
    the_camera(); hold(233, 440);
    CHECK(now_on() == _num_scr && !_pair_active, "5: the camera's pairing opened from the number pad");
    pad_back();

    // 5. the lift after a hold; SAVE is green here
    struct { int x, y; const char *what; } on[] = { { 247, 392, "SAVE" }, { 135, 392, "SCAN" }, { 345, 392, "BACK" }, { 233, 126, "the number" } };
    int acted = 0;
    for (auto &o : on) {
        the_camera(); key(7);
        if (!can_save()) printf("(SAVE is not green before %s)\n", o.what), acted++;
        hold(o.x, o.y);
        if (now_on() != _pair_scr || !_pair_active || _scans || _restarts) { acted++; printf("(held on %s: it acted at the lift)\n", o.what); }
        tap(141, 358);                             // the pairing's BACK
        if (now_on() != _main_scr || _pair_active) { acted++; printf("(the pairing was not left after %s)\n", o.what); }
        hold(233, 233);
    }
    CHECK(acted == 0, "5: %d of SETUP's buttons are wrong after a hold", acted);

    the_camera(); key(12); save();
    CHECK(_restarts == 1 && _scans == 0, "3: another number: %d restarts, %d scans", _restarts, _scans);
    cfg_load();
    CHECK(_cfg_valid && _mount_id == 12 && !memcmp(_hub_mac, HUB.mac, 6) && _hub_channel == 6 && _cfg.n_hubs == 1,
          "3: stored were camera %d, channel %d and %d hubs", _mount_id, _hub_channel, _cfg.n_hubs);

    int wrong = 0;
    for (int n = 0; n < 256; n++) {
        stored(n);
        cfg_load();
        const bool good = n >= 1 && n <= 20;
        if (_cfg_valid != good || _mount_id != (good ? n : 0)) wrong++;
    }
    CHECK(wrong == 0, "6: %d of 256 numbers in the memory are taken wrongly", wrong);
}

static std::vector<uint16_t> glass() { return std::vector<uint16_t>(_fb, _fb + SCR_W * SCR_H); }
static void big_number() {
    _ms.hub_connected = true; _ms.slot_occupied = 0x3FF; ui_update(); run(400);
    CHECK(lv_color_eq(COL_ACCENT, lv_color_hex(COLOURS[(_mount_id - 1) % 5])), "7: camera %d has another colour", _mount_id);
    char own[8]; snprintf(own, sizeof own, "%d", _mount_id);
    CHECK(!strcmp(lv_label_get_text(_lbl_num), own), "7: camera %d says %s", _mount_id, lv_label_get_text(_lbl_num));

    lv_obj_set_style_opa(_lbl_num, LV_OPA_TRANSP, 0); run(100);
    const auto without = glass();
    lv_obj_set_style_opa(_lbl_num, LV_OPA_COVER, 0);
    int covers = 0, cut = 0, off = 0;
    for (int n = _mount_id < 10 ? 1 : 10; n <= (_mount_id < 10 ? 9 : 20); n++) {
        lv_label_set_text(_lbl_num, std::to_string(n).c_str()); run(100);
        const auto with = glass();
        int left = SCR_W, right = 0;
        for (int i = 0; i < SCR_W * SCR_H; i++) if (with[i] != without[i]) {
            covers += without[i] != 0;
            left = std::min(left, i % SCR_W); right = std::max(right, i % SCR_W);
        }
        if (abs(left + right - 465) > 20) { off++; printf("(%d is from %d to %d)\n", n, left, right); }
        lv_point_t text;                           // three times its size in the font, less the air at its sides
        lv_text_get_size(&text, lv_label_get_text(_lbl_num), &lv_font_montserrat_48, 0, 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);
        if (right - left < 3 * text.x - 20 || right - left > 3 * text.x) { cut++; printf("(%d is from %d to %d, and should be %d wide)\n", n, left, right, 3 * (int)text.x); }
    }
    CHECK(covers == 0, "7: the numbers cover %d px of something else", covers);
    CHECK(cut == 0, "7: %d numbers are cut off", cut);
    CHECK(off == 0, "7: %d numbers are not in the middle", off);
}

static void plan() {
    if (!_mount_id)          new_mount();
    else if (_mount_id == 3) paired_mount();
    else                     big_number();
}
'''

n = amoled_host.play(PLAN, cameras=(0, 3, 2, 20))
print(f"   {n} checks\n\nALL CHECKS PASSED")
