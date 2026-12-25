"""The ring on a mount's own round screen: on air red, on preview green, and in pieces.

Asked for on 2026-12-24.  The hub's own ping (every 2 s, and at once at a change) says
which cameras are on air (shared/on_air.h); the ring of the mount that carries one goes
bright red, or bright green on preview, and wider, over the colour of what the mount is
doing.  The ring used to be one object as large as the screen, and each new colour held
the mount's loop up for about 215 ms (the health reports of 2026-09 to 2026-12), so it is
drawn in pieces now (status_ring.h).  Played on the sketch's own code (amoled_host.py),
and judged by the picture:

  1  the state's colours, 8 px wide, as they were; grey without a hub
  2  on air red and 22 px, on preview green and 13 px, whatever the mount is doing
  3  another camera's marks, and a ping without marks, change nothing
  4  the ping still gets its ACK and still goes on to the Teensy, whole
  5  a change goes from the top down both sides, and is over in a quarter of a second
  6  no pass of the loop draws more than a twelfth of the screen for it
  7  what is left is exactly what drawing the whole screen anew makes, nothing else on
     the screen has changed, and a change of mind half way ends right
  8  the hub gone: grey; nothing heard for 15 s, or nobody any more: the state again
  9  while nothing changes, nothing is drawn

Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import amoled_host

PLAN = r'''
#define GREY  0x555555
#define IDLE  0x2E7D32
#define JOG   0x0077CC
#define RED   0xFF1A1A
#define GREEN 0x00E05A

static uint16_t as565(uint32_t c) { return (c >> 19 & 0x1F) << 11 | (c >> 10 & 0x3F) << 5 | (c >> 3 & 0x1F); }
// The glass at a clock position (degrees from the top), in px from the ring's outer edge.
static uint16_t at(int deg, float in) {
    const float a = deg * 3.14159265f / 180, r = 230 - in;
    return _fb[(int)floorf(233 - r * cosf(a)) * SCR_W + (int)floorf(233 + r * sinf(a))];
}
// The ring there has this colour from its outer edge to `width` px in, and then it is over.
static bool ring_at(int deg, uint32_t color, int width) {
    for (int k = 2; k < width - 1; k++) if (at(deg, k) != as565(color)) return false;
    return at(deg, width + 2) == 0;
}
static bool ring(uint32_t color, int width) {
    for (int deg = 2; deg < 360; deg += 5) if (!ring_at(deg, color, width)) return false;
    return true;
}
static void state(uint8_t s) { _ms.state = s; ui_update(); run(400); }
static std::vector<uint16_t> glass() { return std::vector<uint16_t>(_fb, _fb + SCR_W * SCR_H); }

static void plan() {
    // 1. the state, and no hub
    run(400);
    CHECK(ring(GREY, 8), "1: without a hub the ring is %04X at the top", at(0, 4));
    _ms.hub_connected = true; _ms.slot_occupied = 0b100111; _ms.slot_at = 2; _ms.pt_preset = 2;
    struct { uint8_t s; uint32_t c; } was[] = {
        { STATE_IDLE, IDLE }, { STATE_JOGGING, JOG }, { STATE_MOVING_TO_POS, 0xF57C00 },
        { STATE_FINDING_LIMITS, 0xE65100 }, { STATE_LOOK_AT_MOVE, 0x00838F },
        { STATE_CALIBRATING_SUBJECT, 0x7B1FA2 }, { STATE_ERROR, 0xC62828 }, { STATE_IDLE, IDLE } };
    for (auto &w : was) { state(w.s); CHECK(ring(w.c, 8), "1: state %u: %04X at the top", w.s, at(0, 4)); }

    // 2. on air and on preview: CAM 2 is this mount's
    hub_ping(ONAIR_ATEM, 0b00010, 0b00100); run(400);
    CHECK(ring(RED, 22), "2: on air, and the ring is %04X at the top", at(0, 4));
    state(STATE_JOGGING);
    CHECK(ring(RED, 22), "2: on air and jogging, and the ring is %04X", at(0, 4));
    CHECK(strcmp(lv_label_get_text(_lbl_state), "JOG") == 0, "2: jogging, and it says %s", lv_label_get_text(_lbl_state));
    state(STATE_IDLE);
    hub_ping(ONAIR_OSC, 0b00100, 0b00010); run(400);
    CHECK(ring(GREEN, 13), "2: on preview, and the ring is %04X at the top", at(0, 4));
    hub_ping(ONAIR_ATEM, 0b00010, 0, 2); run(400);
    CHECK(ring(RED, 22), "2: on air in a ping for this mount alone, and the ring is %04X", at(0, 4));
    hub_ping(ONAIR_ATEM, 0, 0b00010); run(400);

    // 3. not for this mount, or no marks in it
    hub_ping(ONAIR_ATEM, 0b00010, 0, 4); run(400);
    CHECK(ring(GREEN, 13), "3: a ping for mount 4 turned this one %04X", at(0, 4));
    uint8_t old_ping[4] = { 0, 1, 2, 3 };
    from_hub(2, CMD_PING, old_ping, 4); run(400);
    CHECK(ring(GREEN, 13), "3: the PC app's ping, without marks, turned it %04X", at(0, 4));

    // 4. the ping goes its usual way
    _aired.clear(); _to_teensy.clear();
    hub_ping(ONAIR_ATEM, 0, 0);
    PacketParser pp = {}; ParsedPacket got = {};
    bool whole = false;
    for (auto &w : _to_teensy) for (uint8_t b : w) whole |= pkt_feed(&pp, b, &got);
    CHECK(_aired.size() == 1, "4: %d answers to a ping", (int)_aired.size());
    CHECK(whole && got.cmd == CMD_PING && got.payload_len == PING_MARKS_LEN && got.payload[3] == 3,
          "4: the ping does not reach the Teensy as it came");
    run(400);
    CHECK(ring(IDLE, 8), "2: neither, and the ring is %04X at the top", at(0, 4));

    // 5, 6. how a change goes on
    const uint32_t t0 = _now_ms;
    _worst = 0;
    hub_ping(ONAIR_ATEM, 0b00010, 0);
    while (!ring_at(20, RED, 22)) run(5);
    CHECK(ring_at(340, RED, 22), "5: the right side has begun and the left has not");
    CHECK(ring_at(180, IDLE, 8), "5: the foot is on already, %u ms on", (unsigned)(_now_ms - t0));
    CHECK(_now_ms - t0 <= 45, "5: it began after %u ms", (unsigned)(_now_ms - t0));
    while (!ring(RED, 22)) run(5);
    CHECK(_now_ms - t0 <= 250, "5: it took %u ms", (unsigned)(_now_ms - t0));
    run(400);
    CHECK(_worst > 1000 && _worst <= SCR_W * SCR_H / 12, "6: one pass drew %u px of the screen's %u",
          (unsigned)_worst, SCR_W * SCR_H);

    // 7. nothing left over, nothing else touched
    auto now = glass();
    lv_obj_invalidate(_main_scr); run(50);
    CHECK(now == glass(), "7: the pieces left another picture than the whole screen drawn anew");
    hub_ping(ONAIR_ATEM, 0, 0b00010); run(70);          // two steps on their way
    CHECK(ring_at(20, GREEN, 13) && ring_at(180, RED, 22), "7: that was not half way");
    hub_ping(ONAIR_ATEM, 0, 0); run(400);
    CHECK(ring(IDLE, 8), "7: a change of mind half way, and the ring is %04X at the top, %04X at the foot",
          at(0, 4), at(180, 4));
    now = glass();
    lv_obj_invalidate(_main_scr); run(50);
    CHECK(now == glass(), "7: something of the change of mind was left on the glass");
    bool same = true;
    hub_ping(ONAIR_ATEM, 0b00010, 0); run(400);
    for (int y = 0; y < SCR_H; y++) for (int x = 0; x < SCR_W; x++) {
        const float dx = x - 232.5f, dy = y - 232.5f;
        if (dx * dx + dy * dy < 200 * 200) same &= _fb[y * SCR_W + x] == now[y * SCR_W + x];
    }
    CHECK(same, "7: something inside the ring has changed");

    // 8. no hub; nothing heard; nobody any more
    _ms.hub_connected = false; ui_update(); run(400);
    CHECK(ring(GREY, 8), "8: the hub is gone, and the ring is %04X", at(0, 4));
    _ms.hub_connected = true; ui_update();
    hub_ping(ONAIR_ATEM, 0b00010, 0);
    run(14500);
    CHECK(ring(RED, 22), "8: 14.5 s after the last word the ring is %04X", at(0, 4));
    run(1000);
    CHECK(ring(IDLE, 8), "8: 15.5 s after the last word the ring is %04X", at(0, 4));
    hub_ping(ONAIR_ATEM, 0b00010, 0); run(400);
    hub_ping(ONAIR_NOBODY, 0b00010, 0); run(400);
    CHECK(ring(IDLE, 8), "8: nobody says any more, and the ring is %04X", at(0, 4));

    // 9. nothing to do
    hub_ping(ONAIR_ATEM, 0b00010, 0); run(400);
    _drawn = 0;
    for (int i = 0; i < 5; i++) { hub_ping(ONAIR_ATEM, 0b00010, 0b10000 * (i % 2)); run(400); }
    CHECK(_drawn == 0, "9: nothing new for this mount, and %u px were drawn", (unsigned)_drawn);
}
'''

print("the ring on a mount's own screen: the sketch's code, on a fake clock:")
n = amoled_host.play(PLAN)
for line in ("1  the state's colours as they were, grey without a hub",
             "2  on air red and wide, on preview green, whatever it does",
             "3  another camera's marks, a ping without marks: nothing",
             "4  the ping is still ACKed, and passed on whole",
             "5  from the top down both sides, in a quarter of a second",
             "6  no pass draws more than a twelfth of the screen",
             "7  nothing left over, nothing else touched",
             "8  no hub, not heard for 15 s, nobody any more",
             "9  while nothing changes, nothing is drawn"):
    print(f"   {line:60s} OK")
print(f"   {n} checks")
print("\nALL CHECKS PASSED")
