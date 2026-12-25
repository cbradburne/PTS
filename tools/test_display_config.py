"""The hub display's Config: looking is not changing, and Mounts is part of it.

Asked for on 2026-12-24: Mounts moved out of the top bar into Config, and so did the TCP
and WS counts.  From then on people open Config without wanting anything of a camera's
settings, and the screen always opens on CAM 1's.  It used to send the whole of them back
to the mount whenever it was left:

  opened and left before the mount had answered, the numbers on it were those of the
  camera looked at before, and its switches as a new screen has them: a mount could get
  another camera's speeds, and its pan the wrong way round;
  the accelerations sent were worked out from the last report of ANY mount, also of one
  the PC app had just asked.

Now it shows nothing until the camera's own report has come, sends only what was changed
here, and works it out from that camera's numbers.  Played on the real code (p4_host.py):

  A  opened: "--" and no Apply until the answer, then that camera's own numbers
  B  left without a touch: nothing goes to the mount
  C  Mounts and back, and Mounts and away: nothing either
  D  a speed changed: all of it goes to that mount when the screen is left, once
  E  another mount's report in between changes nothing, on the screen or on the wire
  F  the answer lost: asked again every second, and nothing sent meanwhile
  G  a camera switch saves the one, and knows nothing of the other until it answers
  H  a change and then Mounts: saved then, and not again on the way out
  I  the Mounts page: the table, who is there, the counts, FORGET
  J  a mount that is off is not asked over and over; once it is on, it is

Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import p4_host

PLAN = r'''
static const char *speed(int g, int p) {          // the number beside a speed
    lv_obj_t *s = _cfg_sliders[g][p];
    return s ? text(lv_obj_get_child(lv_obj_get_parent(s), 2)) : "(gone)";
}
static void drag(int g, int p, int v) {           // a finger moves its slider
    lv_slider_set_value(_cfg_sliders[g][p], v, LV_ANIM_OFF);
    lv_obj_send_event(_cfg_sliders[g][p], LV_EVENT_VALUE_CHANGED, nullptr);
}
static const MountLine &line(int cam) {            // a camera's line on the Mounts page
    static const MountLine none = {};
    for (auto &l : _mp_line) if (l.cam == cam) return l;
    return none;
}
static bool can_apply() { return !lv_obj_has_state(_cfg_btn_apply, LV_STATE_DISABLED); }
static int  settings(uint8_t m = 0) { return sent(CMD_SET_SPEED_PRESET, m) + sent(CMD_SET_ORIENTATION, m); }
static int  raw(uint8_t type) { int n = 0; for (uint8_t t : _raw) n += t == type; return n; }
static uint32_t be32(const std::vector<uint8_t> &p, int at) {
    return (uint32_t)p[at] << 24 | (uint32_t)p[at + 1] << 16 | (uint32_t)p[at + 2] << 8 | p[at + 3];
}
// The speed and the acceleration that went out for group g, preset p (0-3).
static bool preset_sent(int g, int p, uint32_t spd, uint32_t acc) {
    for (auto &c : _sent)
        if (c.cmd == CMD_SET_SPEED_PRESET && c.p[0] == g && c.p[1] == p + 1)
            return be32(c.p, 2) == spd && be32(c.p, 6) == acc;
    return false;
}
static void open_config() { _sent.clear(); _raw.clear(); _pending_action = NavAction::GOTO_CONFIG; }
static void leave()       { _pending_action = NavAction::GOTO_STATUS_FROM_CONFIG; }

static void plan() {
    // A. opened: nothing to show until the answer
    then(100, [] { open_config(); });
    then(30, [] {
        CHECK(sent(CMD_GET_CONFIG, 1) == 1, "A: CAM 1 was asked %d times", sent(CMD_GET_CONFIG, 1));
        CHECK(strcmp(speed(0, 1), "--") == 0, "A: before the answer a speed reads '%s'", speed(0, 1));
        CHECK(!can_apply(), "A: Apply can be pressed before the mount has answered");
        press(_cfg_btn_apply);
        ev_send_config(nullptr);
        CHECK(settings() == 0, "A: Apply sent %d settings nobody knows", settings()); });
    then(200, [] {
        CHECK(strcmp(speed(0, 1), "4 deg/s") == 0, "A: CAM 1's second speed reads '%s'", speed(0, 1));
        CHECK(strcmp(speed(1, 3), "91 mm/s") == 0, "A: CAM 1's slider speed reads '%s'", speed(1, 3));
        CHECK(can_apply(), "A: the mount has answered and Apply is off"); });

    // B. left without a touch
    then(3000, [] { CHECK(sent(CMD_GET_CONFIG) == 1, "B: asked %d times", sent(CMD_GET_CONFIG)); leave(); });
    then(500, [] { CHECK(lv_scr_act() == _scr_status, "B: still on Config");
                   CHECK(settings() == 0, "B: only looked at, and %d settings went out", settings()); });

    // C. Mounts and back, Mounts and away
    then(100, [] { open_config(); });
    then(300, [] { press(_cfg_btn_mounts); });
    then(100, [] {
        CHECK(!hidden(_mp_page) && hidden(_cfg_left) && hidden(_cfg_right), "C: Mounts does not show its page");
        CHECK(raw(DISP_MSG_GET_MOUNT_TABLE) == 1, "C: the table was asked for %d times", raw(DISP_MSG_GET_MOUNT_TABLE));
        press(_cfg_cam_btns[0]); });
    then(100, [] {
        CHECK(hidden(_mp_page) && !hidden(_cfg_left) && !hidden(_cfg_right), "C: CAM 1 does not bring its settings back");
        CHECK(strcmp(speed(0, 1), "4 deg/s") == 0, "C: back from Mounts, CAM 1's speed reads '%s'", speed(0, 1));
        CHECK(sent(CMD_GET_CONFIG) == 1, "C: back from Mounts, asked again");
        press(_cfg_btn_mounts); });
    then(100, [] { leave(); });
    then(500, [] { CHECK(settings() == 0, "C: a look at Mounts sent %d settings", settings()); });

    // D. a speed changed: 4 deg/s to 8, and its 40 deg/s2 with it
    then(100, [] { open_config(); });
    then(300, [] { drag(0, 1, 8); });
    then(100, [] { CHECK(settings() == 0, "D: %d settings went out under the finger", settings()); leave(); });
    then(500, [] {
        CHECK(sent(CMD_SET_SPEED_PRESET, 1) == 8 && settings() == 9 && sent(CMD_SET_ORIENTATION, 1) == 1,
              "D: %d speeds of %d settings went to CAM 1", sent(CMD_SET_SPEED_PRESET, 1), settings());
        CHECK(preset_sent(0, 1, 8, 80), "D: the changed speed did not go out as 8 and 80");
        CHECK(preset_sent(1, 3, 91, 910), "D: a speed nobody touched went out changed"); });

    // E. the PC app asks another mount while CAM 1 is on the screen
    then(100, [] { open_config(); });
    then(300, [] { config_report(4); });
    then(50, [] { CHECK(strcmp(speed(0, 1), "4 deg/s") == 0, "E: CAM 4's report shows as CAM 1's: '%s'", speed(0, 1));
                  drag(0, 1, 8); });
    then(100, [] { config_report(4); leave(); });
    then(500, [] { CHECK(preset_sent(0, 1, 8, 80), "E: CAM 1 got an acceleration worked out from CAM 4's");
                   CHECK(preset_sent(0, 3, 16, 160), "E: CAM 1 got CAM 4's acceleration");
                   CHECK(settings(4) == 0, "E: CAM 4 got %d settings", settings(4)); });

    // F. the answer lost
    then(100, [] { _answers = false; open_config(); });
    then(3100, [] {
        CHECK(sent(CMD_GET_CONFIG, 1) == 4, "F: in 3 s without an answer CAM 1 was asked %d times", sent(CMD_GET_CONFIG, 1));
        CHECK(!can_apply(), "F: nothing known, and Apply can be pressed");
        drag(0, 1, 8); });
    then(100, [] { leave(); });
    then(500, [] { CHECK(settings() == 0, "F: without an answer %d settings went out", settings()); });
    then(100, [] { open_config(); });
    then(1500, [] { _answers = true; });
    then(1000, [] { CHECK(strcmp(speed(0, 1), "4 deg/s") == 0, "F: the answer to a later question reads '%s'", speed(0, 1));
                    CHECK(can_apply(), "F: answered, and Apply is off");
                    leave(); });

    // G. a camera switch
    then(500, [] { open_config(); });
    then(300, [] { drag(1, 0, 20); press(_cfg_cam_btns[3]); });
    then(30, [] {
        CHECK(settings(1) == 9 && settings() == 9, "G: the switch saved %d of CAM 1's settings, %d in all",
              settings(1), settings());
        CHECK(preset_sent(1, 0, 20, 200), "G: CAM 1's changed slider speed did not go out as 20 and 200");
        CHECK(sent(CMD_GET_CONFIG, 4) == 1, "G: CAM 4 was asked %d times", sent(CMD_GET_CONFIG, 4));
        CHECK(strcmp(speed(0, 1), "--") == 0 && !can_apply(), "G: CAM 4 has not answered, and reads '%s'", speed(0, 1)); });
    then(200, [] { CHECK(strcmp(speed(0, 1), "7 deg/s") == 0, "G: CAM 4's speed reads '%s'", speed(0, 1));
                   CHECK(lv_obj_has_state(_cfg_sw_paninv, LV_STATE_CHECKED), "G: CAM 4's pan is inverted, the switch is off");
                   _sent.clear(); leave(); });
    then(500, [] { CHECK(settings() == 0, "G: CAM 4 was only looked at, and got %d settings", settings()); });

    // H. a change, and then Mounts
    then(100, [] { open_config(); });
    then(300, [] { lv_obj_add_state(_cfg_sw_paninv, LV_STATE_CHECKED);
                   lv_obj_send_event(_cfg_sw_paninv, LV_EVENT_VALUE_CHANGED, nullptr);
                   press(_cfg_btn_mounts); });
    then(100, [] { CHECK(settings(1) == 9, "H: a switch turned and Mounts pressed: %d settings saved", settings(1));
                   for (auto &c : _sent)
                       if (c.cmd == CMD_SET_ORIENTATION) CHECK(c.p[0] & 1, "H: the switch did not go with them");
                   leave(); });
    then(500, [] { CHECK(settings() == 9, "H: saved again on the way out: %d", settings()); });
    then(100, [] { open_config(); });
    then(300, [] { press(lv_obj_get_child(lv_obj_get_parent(_cfg_lbl_tilt), 4)); });      // Slider Angle, +
    then(100, [] { leave(); });
    then(500, [] { CHECK(settings(1) == 9, "H: the slider's angle changed, and %d settings went", settings(1)); });

    // I. the Mounts page
    then(100, [] { open_config(); });
    then(300, [] { press(_cfg_btn_mounts); });
    then(50, [] {
        CHECK(reads(line(1).mac, "24:58:7C:10:20:90"), "I: CAM 1's address reads '%s'", text(line(1).mac));
        CHECK(reads(line(3).state, "ONLINE  -67 dBm"), "I: CAM 3 reads '%s'", text(line(3).state));
        CHECK(reads(line(5).mac, "not paired") && hidden(line(5).forget), "I: CAM 5 reads '%s'", text(line(5).mac));
        CHECK(reads(_mp_clients[0], "1") && reads(_mp_clients[1], "2"), "I: TCP %s, WS %s", text(_mp_clients[0]),
              text(_mp_clients[1]));
        hub_ui_update_clients(3, 11); });
    then(50, [] { CHECK(reads(_mp_clients[0], "3") && reads(_mp_clients[1], "11"), "I: then TCP %s, WS %s",
                        text(_mp_clients[0]), text(_mp_clients[1]));
                  hub_ui_set_disconnected(3); });
    then(1100, [] { CHECK(reads(line(3).state, "offline"), "I: CAM 3 has gone and reads '%s'", text(line(3).state));
                    press(line(3).forget); });
    then(50, [] { CHECK(raw(DISP_MSG_PAIR_FORGET) == 1, "I: FORGET sent %d messages", raw(DISP_MSG_PAIR_FORGET));
                  uint8_t none[30] = {};
                  hub_ui_update_mount_table(1, none, 5); });
    then(50, [] { CHECK(reads(line(3).mac, "not paired") && hidden(line(3).forget),
                        "I: the new table shows CAM 3 as '%s'", text(line(3).mac));
                  leave(); });
    then(500, [] { CHECK(!_mp_page && !_mp_line[0].box && !_mp_clients[0], "I: the page outlived its screen");
                   hub_ui_update_clients(4, 12); hub_ui_update_mount_table(1, (const uint8_t *)_mount_table, 5); });

    // J. a mount that is off
    then(100, [] { open_config(); });
    then(300, [] { _sent.clear(); press(_cfg_cam_btns[4]); });
    then(3000, [] { CHECK(sent(CMD_GET_CONFIG, 5) == 1, "J: CAM 5 is off and was asked %d times", sent(CMD_GET_CONFIG, 5));
                    CHECK(strcmp(speed(0, 1), "--") == 0, "J: CAM 5 is off and its speed reads '%s'", speed(0, 1));
                    hub_ui_update_cam(5, 0, 0, -50, 0, 0, 0); });
    then(300, [] { CHECK(strcmp(speed(0, 1), "8 deg/s") == 0, "J: CAM 5 is on, and its speed reads '%s'", speed(0, 1)); });
}
'''

print("Config on the hub display: the real code, on a fake clock:")
n = p4_host.play("display_config", PLAN)
for line in ("A  opened: no numbers and no Apply until the mount answers",
             "B  left without a touch: nothing sent",
             "C  Mounts and back, Mounts and away: nothing sent",
             "D  a speed changed: sent once, on leaving",
             "E  another mount's report changes nothing",
             "F  the answer lost: asked again, nothing sent meanwhile",
             "G  a camera switch saves one, waits for the other",
             "H  a change and then Mounts: saved once",
             "I  the Mounts page: table, state, counts, FORGET",
             "J  a mount that is off is asked once, and when it is on"):
    print(f"   {line:60s} OK")
print(f"   {n} checks")
print("\nALL CHECKS PASSED")
