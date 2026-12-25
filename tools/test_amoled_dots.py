"""The ten dots on a mount's own round screen: which shots are stored, and where the camera is.

Asked for on 2026-12-25: a stored shot was a red dot here, when red means on air on every
other screen.  Played on the sketch's own code (amoled_host.py), and judged by the picture:

  1  empty: dark, with a dim number
  2  stored: a white ring, the PC app's white, 3 px wide, and a bright number
  3  there: filled green; on its way: filled yellow; and a white ring again afterwards
  4  a look-at mount: its eight subjects, the one it looks at green, and two empty ones
  5  no red in any of them, on air or not
  6  a dot that has changed is drawn, and nothing else; while nothing changes, nothing is
  7  that is exactly what drawing the whole screen anew makes, and it takes no memory

Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import amoled_host

GRID = amoled_host.REPO / "pc_app/ui/widgets/position_grid.py"
WHITE, = re.findall(r'^\s*BORDER_STORED\s*=\s*"#(\w{6})"', GRID.read_text(encoding="utf-8"), re.M)

PLAN = f"#define WHITE  0x{WHITE}\n" + r'''
#define DARK   0x1A1A1A
#define GREEN  0x2E7D32
#define YELLOW 0xA2A500

static uint16_t as565(uint32_t c) { return (c >> 19 & 0x1F) << 11 | (c >> 10 & 0x3F) << 5 | (c >> 3 & 0x1F); }
// The glass so many px in from a dot's edge, at a clock position (degrees from the top).
static uint16_t at(int i, int deg, float in) {
    const bool  top = i < 5;
    const float a = deg * 3.14159265f / 180, r = (top ? SLOT1_DIA : SLOT2_DIA) / 2.0f - in;
    return _fb[(int)floorf((top ? SLOT1_Y : SLOT2_Y) - r * cosf(a)) * SCR_W
             + (int)floorf((top ? SLOT1_CX : SLOT2_CX)[i % 5] + r * sinf(a))];
}
static bool round(int i, float in, uint32_t color) {
    for (int deg = 5; deg < 360; deg += 10) if (at(i, deg, in) != as565(color)) return false;
    return true;
}
static bool white_edge(int i) {
    for (int deg = 5; deg < 360; deg += 10) if ((at(i, deg, 0.5) & 31) > 12 || (at(i, deg, 1) & 31) > 12) return true;
    return false;
}
// How bright its number is: 0 to 63.
static int number(int i) {
    int most = 0;
    for (int in = 11; in < 20; in++) for (int deg = 0; deg < 360; deg += 5) {
        const int g = at(i, deg, in) >> 5 & 63;
        if (g > most) most = g;
    }
    return most;
}
// All ten, a letter each: . empty, W stored, G there, Y on its way, ? none of these.
static std::string dots() {
    std::string all;
    for (int i = 0; i < 10; i++) {
        const bool bright = number(i) > 58, dim = number(i) > 28 && number(i) < 40;
        const bool white = white_edge(i);
        // The smoothed pixels are left out: a 3 px ring is solid from 1.25 to 2 px in, what
        // is inside it from 4.5, and a filled dot from 2.25.
        all += dim    && !white && round(i, 2.5, DARK)   && round(i, 5, DARK)   ? '.'
             : bright &&  white && round(i, 1.5, WHITE)  && round(i, 2, WHITE)
                                && round(i, 4.5, DARK)                          ? 'W'
             : bright && !white && round(i, 2.5, GREEN)  && round(i, 5, GREEN)  ? 'G'
             : bright && !white && round(i, 2.5, YELLOW) && round(i, 5, YELLOW) ? 'Y' : '?';
    }
    return all;
}
static bool red_in_dots() {
    for (int i = 0; i < 10; i++) for (float in = 0.5; in < 18; in++) for (int deg = 0; deg < 360; deg += 5) {
        const uint16_t c = at(i, deg, in);
        if ((c >> 11) > (c >> 6 & 31) + 4) return true;
    }
    return false;
}
static std::vector<uint16_t> glass() { return std::vector<uint16_t>(_fb, _fb + SCR_W * SCR_H); }
static void news() { ui_update(); run(100); }

static void plan() {
    // 1, 2, 3. a day's work
    run(400);
    CHECK(dots() == "..........", "1: nothing stored: %s", dots().c_str());
    _ms.hub_connected = true; _ms.slot_occupied = 0b100111; news();
    CHECK(dots() == "WWW..W....", "2: 1, 2, 3 and 6 stored: %s", dots().c_str());
    _ms.slot_at = 1 << 1; news();
    CHECK(dots() == "WGW..W....", "3: at 2: %s", dots().c_str());
    _ms.state = STATE_MOVING_TO_POS; _ms.target_slot = 2; news();
    CHECK(dots() == "WGY..W....", "3: from 2 to 3: %s", dots().c_str());
    _ms.slot_at = 0; news();
    CHECK(dots() == "WWY..W....", "3: on the way to 3: %s", dots().c_str());
    CHECK(!red_in_dots(), "5: a dot is red while the camera moves");
    _ms.slot_at = 1 << 2; news();
    CHECK(dots() == "WWY..W....", "3: within reach of 3, and still moving: %s", dots().c_str());
    _ms.state = STATE_IDLE; _ms.target_slot = 0xFF; _ms.slot_at = 1 << 2; news();
    CHECK(dots() == "WWG..W....", "3: arrived at 3: %s", dots().c_str());
    _ms.target_slot = 5; news();
    CHECK(dots() == "WWG..W....", "3: a target, and the camera is not moving to a position: %s", dots().c_str());
    _ms.target_slot = 0xFF; _ms.slot_occupied = 0b100110; news();
    CHECK(dots() == ".WG..W....", "1: 1 cleared: %s", dots().c_str());
    _ms.slot_at = 1 << 2 | 1 << 7; news();
    CHECK(dots() == ".WG..W....", "3: at 8, where nothing is stored: %s", dots().c_str());
    _ms.slot_occupied = 0x3FF; _ms.slot_at = 0; news();
    CHECK(dots() == "WWWWWWWWWW", "2: all ten stored: %s", dots().c_str());

    // 4. a look-at mount
    _ms.flags |= FLAG_LOOK_AT_MODE; _ms.slot_at = 1; news();
    CHECK(dots() == "WWWWWWWW..", "4: eight subjects, and none chosen: %s", dots().c_str());
    _ms.active_la_subject = 3; news();
    CHECK(dots() == "WWWGWWWW..", "4: it looks at subject 4: %s", dots().c_str());
    _ms.active_la_subject = 7; _ms.slot_occupied = 0b10001001; news();
    CHECK(dots() == "W..W...G..", "4: three subjects, and it looks at 8: %s", dots().c_str());
    _ms.active_la_subject = 1; news();
    CHECK(dots() == "WG.W...W..", "4: it looks at 2, which is not stored: %s", dots().c_str());
    _ms.flags &= ~FLAG_LOOK_AT_MODE; news();
    CHECK(dots() == "G..W...W..", "4: a plain mount again: %s", dots().c_str());

    // 5. on air
    hub_ping(ONAIR_ATEM, 0b00010, 0); run(400);
    CHECK(dots() == "G..W...W..", "5: on air: %s", dots().c_str());
    CHECK(_fb[8 * SCR_W + 233] == as565(0xFF1A1A), "5: on air, and the ring is %04X", _fb[8 * SCR_W + 233]);
    CHECK(!red_in_dots(), "5: a dot is red on air");

    // 6, 7. what it costs
    _drawn = 0; news();
    CHECK(_drawn == 0, "6: nothing has changed, and %u px are drawn", (unsigned)_drawn);
    _ms.slot_occupied |= 1 << 5; news();
    CHECK(dots() == "G..W.W.W..", "6: 6 stored: %s", dots().c_str());
    CHECK(_drawn >= 34 * 34 * 3 / 4 && _drawn <= 40 * 40, "6: one more stored, and %u px are drawn", (unsigned)_drawn);
    const auto now = glass();
    lv_obj_invalidate(_main_scr); run(50);
    CHECK(now == glass(), "7: the dots alone left another picture than the whole screen drawn anew");
    lv_mem_monitor_t before, after;
    lv_mem_monitor(&before);
    for (int k = 0; k < 500; k++) { _ms.slot_occupied = k * 37; _ms.slot_at = k * 11; news(); }
    lv_mem_monitor(&after);
    CHECK(after.free_size == before.free_size, "7: 500 changes took %d bytes", (int)(before.free_size - after.free_size));
}
'''

if __name__ == "__main__":
    print("the dots on a mount's own screen: the sketch's code, on a fake clock:")
    n = amoled_host.play(PLAN)
    for line in ("1  empty: dark, with a dim number",
                 "2  stored: a white ring, the PC app's white",
                 "3  there: green; on its way: yellow; then white again",
                 "4  a look-at mount's eight subjects, and two empty ones",
                 "5  no red in any of them, on air or not",
                 "6  only a dot that has changed is drawn",
                 "7  as the whole screen drawn anew, and no memory taken"):
        print(f"   {line:60s} OK")
    print(f"   {n} checks")
    print("\nALL CHECKS PASSED")
