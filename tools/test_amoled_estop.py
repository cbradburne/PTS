"""On a mount an E-STOP waits for nothing, and the spirit level leaves the loop its time.

2026-12-26: a stray tap on a mount's round screen had opened the spirit level.  It drew the
whole screen again 12 times a second, so every pass of the loop took 100 ms.  What the radio
heard piled up in its queue, the mount did everything about a second late, and after a minute
of that it restarted itself.  An E-STOP would have waited in the same queue.

Now the level draws its dot and nothing else, and the radio's own task hands an E-STOP to the
Teensy whatever the loop is doing (shared/estop_first.h).  Played on the sketch's own code
(amoled_host.py):

  1  the open level draws nothing while the mount stands still, and next to nothing while it
     leans about; what is on the glass is what drawing it all anew makes
  2  an E-STOP is on the wire to the Teensy before the loop goes round at all, byte for byte,
     for this mount and for all of them
  3  not one for another mount, not a damaged one, not a cut one; nothing else jumps the queue
  4  a move that was still waiting when it came is not passed on after it, whichever command
     it is; what does not move the mount still is, and everything gets its ACK
  5  what is asked for after it is passed on after it
  6  with the queue full it still gets in, and the loop sees to it first
  7  a run, of either kind, sends no more legs: to it, the E-STOP looks like an arrival; the
     next run goes as ever
  8  the two tasks at the same moment: whatever gets onto the wire last, it is an E-STOP
  9  nothing in the sketch writes a move to the Teensy past all this

Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import amoled_host

PLAN = r'''
typedef std::vector<uint8_t> Bytes;
static Bytes packet(uint8_t mount, int cmd, Bytes p = {}, uint16_t seq = 7) {
    Bytes b(PKT_BUF_SIZE);
    b.resize(build_packet(b.data(), mount, seq, (CmdType)cmd, p.data(), p.size()));
    return b;
}
static void hear(const Bytes &b) { heard(b.data(), b.size()); }
static void loop_done() { do loop_pass(); while (!_espnow_rx_q->q.empty()); }
static void fresh() { loop_done(); _to_teensy.clear(); _aired.clear(); }

// What has gone down the wire to the Teensy, command by command.
static std::string wire() {
    std::string s;
    for (auto &f : _to_teensy) {
        char b[8];
        const int c = f.size() > 6 ? f[6] : 0;
        snprintf(b, sizeof b, "%s%s", s.empty() ? "" : " ", c == CMD_E_STOP ? "STOP" : "");
        s += b;
        if (c != CMD_E_STOP) { snprintf(b, sizeof b, "%02X", c); s += b; }
    }
    return s;
}
static bool on_wire(int cmd) {
    for (auto &f : _to_teensy) if (f.size() > 6 && f[6] == cmd) return true;
    return false;
}
// The numbers of the packets that have been ACKed, in order.
static std::vector<int> acked() {
    std::vector<int> v;
    for (auto &f : _aired) if (f[6] == CMD_ACK) v.push_back(f[7] << 8 | f[8]);
    return v;
}

// Everything that sets the mount moving, and what it takes: written down here once more, so
// that a change to the firmware's own list shows.
static const std::vector<std::pair<int, Bytes>> MOVES = {
    { CMD_JOG,                { 0, 0, 0, 0, 1, 0, 0, 0, 2, 2 } },
    { CMD_JOG,                { 0xFF, 0x80, 0, 0, 0, 0, 0, 0, 4, 2, 3 } },      // CV Track's
    { CMD_GOTO,               Bytes(18) },
    { CMD_GOTO_SLOT,          { 3 } },
    { CMD_MOVE_REL,           Bytes(7) },
    { CMD_START_LOOK_AT_MOVE, { 1, 0, 2, 0 } },
    { CMD_START_LOOK_AT_MOVE, { 1, 0, 2, 1 } },                                  // a run
    { CMD_SWITCH_SUBJECT,     { 1 } },
    { CMD_ADD_SUBJECT_START,  { 1 } },
    { CMD_ADD_SUBJECT_SET_A,  {} },
    { CMD_ADD_SUBJECT_SET_B,  {} },
    { CMD_START_SLIDE,        { 1, 2 } },
    { CMD_START_RUN,          {} },
    { CMD_FIND_HOME,          { 2 } },
    { CMD_FIND_LIMITS,        { 2 } } };
static bool a_move(int cmd) {
    for (auto &m : MOVES) if (m.first == cmd) return true;
    return false;
}
// Those that end on the round screen: its own runs, the camera, the search for a base.
static bool ends_here(int cmd) {
    return cmd == CMD_START_RUN || cmd == CMD_STOP_RUN || cmd == CMD_CAM_CONTROL || cmd == CMD_RESCAN_BASES;
}

static void teensy_status(uint8_t state, uint16_t at) {
    const uint8_t p[10] = { state, 0, 2, 2, 0, 0b0111, (uint8_t)(at >> 8), (uint8_t)at, 0xFF, 0xFF };
    from_teensy(CMD_STATUS, p, sizeof p);
}
static void teensy_look_at(bool active) {
    uint8_t p[14] = {};
    p[12] = 1; p[13] = active ? FLAG_LOOK_AT_ACTIVE : 0;
    from_teensy(CMD_LOOK_AT_STATUS, p, sizeof p);
}

static void the_level() {
    _ms.hub_connected = true; ui_update(); run(400);
    tap(233, 233); run(300);
    CHECK(lv_screen_active() == _level_scr, "1: a tap does not open the level");
    _drawn = 0;
    run(5000);
    CHECK(_drawn == 0, "1: it stands still, and %u px were drawn in 5 s", (unsigned)_drawn);
    _worst = 0;
    int most = 0;
    for (int i = 0; i < 150; i++) {                      // an arm's length up and down, and round
        _tilt.x = 0.3f * sinf(i / 6.f); _tilt.y = 0.3f * cosf(i / 7.f);
        run(80);
        most = LV_MAX(most, abs(lv_obj_get_x(_level_dot) - (LEVEL_CX - LEVEL_DOT_R)));
    }
    CHECK(most > 80, "1: the dot goes only %d px from the middle", most);
    CHECK(_worst > 100 && _worst <= SCR_W * SCR_H / 100, "1: it leans about, and one pass of the loop draws %u px of %u",
          (unsigned)_worst, SCR_W * SCR_H);
    auto glass = std::vector<uint16_t>(_fb, _fb + SCR_W * SCR_H);
    _qmi_ok = false;                                     // the dot stays where it is
    lv_obj_invalidate(_level_scr); run(50);
    CHECK(glass == std::vector<uint16_t>(_fb, _fb + SCR_W * SCR_H), "1: the dot has left something behind on the glass");
    _qmi_ok = true;
    tap(233, 233); run(300);
    CHECK(lv_screen_active() == _main_scr, "1: a tap does not close the level");
}

static void past_the_loop() {
    // 2. at once, as it came
    for (uint8_t mount : { (uint8_t)2, (uint8_t)MOUNT_BROADCAST }) {
        fresh();
        const Bytes stop = packet(mount, CMD_E_STOP, {}, 0x1234);
        hear(stop);
        CHECK(_to_teensy.size() == 1 && _to_teensy[0] == stop,
              "2: an E-STOP for %u, and before the loop goes round the Teensy has [%s]", mount, wire().c_str());
        loop_done();
        CHECK(acked() == std::vector<int>{ 0x1234 }, "2: an E-STOP for %u gets %d ACKs", mount, (int)acked().size());
    }
    // 3. nothing else does
    fresh();
    hear(packet(4, CMD_E_STOP));
    CHECK(_to_teensy.empty(), "3: mount 4's E-STOP stops this one");
    const Bytes stop = packet(2, CMD_E_STOP);
    fresh();
    for (size_t i = 0; i < stop.size(); i++) for (int bit = 0; bit < 8; bit++) {
        Bytes bad = stop;
        bad[i] ^= 1 << bit;
        hear(bad); loop_done();
        pkt_parser_init(&_espnow_parser);
        CHECK(_to_teensy.empty(), "3: bit %d of byte %d is wrong, and it is still an E-STOP", bit, (int)i);
    }
    for (size_t n = 1; n < stop.size(); n++) {
        hear(Bytes(stop.begin(), stop.begin() + n)); loop_done();
        pkt_parser_init(&_espnow_parser);
        CHECK(_to_teensy.empty(), "3: %d of its bytes are enough for an E-STOP", (int)n);
    }
    Bytes two = stop;                                     // with something else behind it
    for (uint8_t b : packet(2, CMD_GOTO_SLOT, { 3 })) two.push_back(b);
    hear(two);
    CHECK(_to_teensy.empty(), "3: what stands behind an E-STOP in its frame goes past the loop too");
    fresh();
    for (int c = 0; c < 256; c++) {
        if (c == CMD_E_STOP) continue;
        hear(packet(2, c, Bytes(11, 1)));
        CHECK(_to_teensy.empty(), "3: command %02X goes past the loop", c);
        fresh();
    }
}

static void before_and_after() {
    _ms.slot_occupied = 0b0111;
    // 4. waiting when the E-STOP comes, and 5. asked for after it
    for (auto &m : MOVES) {
        prun_stop(""); run_stop(""); fresh();
        hear(packet(2, m.first, m.second, 41));
        hear(packet(2, CMD_E_STOP, {}, 42));
        loop_done();
        CHECK(wire() == "STOP STOP", "4: command %02X was waiting, then the E-STOP: the Teensy gets [%s]", m.first, wire().c_str());
        CHECK(!_run_active && !_prun.active, "4: command %02X was waiting, then the E-STOP, and a run has begun", m.first);
        CHECK(acked() == (m.first == CMD_JOG ? std::vector<int>{ 42 } : std::vector<int>{ 42, 41 }),
              "4: command %02X and the E-STOP got %d ACKs", m.first, (int)acked().size());
        fresh();
        hear(packet(2, CMD_E_STOP));
        hear(packet(2, m.first, m.second));
        loop_done();
        const int sent = m.first == CMD_START_RUN ? CMD_GOTO_SLOT : m.first;
        CHECK(_to_teensy.size() == 3 && _to_teensy[2][6] == sent, "5: the E-STOP, then command %02X: the Teensy gets [%s]",
              m.first, wire().c_str());
    }
    prun_stop(""); run_stop("");
    for (int c = 0; c < 256; c++) {
        if (a_move(c) || ends_here(c) || c == CMD_E_STOP || c == CMD_FW_CTRL || c == CMD_FW_DATA) continue;
        fresh();
        const Bytes b = packet(2, c, { 9, 8, 7 });
        hear(b);
        hear(packet(2, CMD_E_STOP));
        loop_done();
        CHECK(_to_teensy.size() == 3 && _to_teensy[2] == b, "4: command %02X moves nothing, and is lost with the moves", c);
    }
    fresh();
    const Bytes still = packet(2, CMD_JOG, Bytes(10));    // the stop when a stick is let go
    hear(still); hear(packet(2, CMD_E_STOP)); loop_done();
    CHECK(_to_teensy.size() == 3 && _to_teensy[2] == still, "4: the stop of a stick is lost with the moves");
    // Without an E-STOP nothing is any different.
    for (auto &m : MOVES) {
        prun_stop(""); run_stop(""); fresh();
        const Bytes b = packet(2, m.first, m.second);
        hear(b); loop_done();
        CHECK(_to_teensy.size() == 1 && (m.first == CMD_START_RUN || _to_teensy[0] == b),
              "5: no E-STOP, and command %02X makes [%s]", m.first, wire().c_str());
    }
    prun_stop(""); run_stop("");
}

static void a_full_queue() {
    fresh();
    _rf_rx_dropped = 0;
    for (int i = 0; i < ESPNOW_RX_DEPTH; i++) hear(packet(2, CMD_GET_STATUS, {}, 100 + i));
    CHECK(_rf_rx_dropped == 0 && uxQueueSpacesAvailable(_espnow_rx_q) == 0, "6: that was not a full queue");
    hear(packet(2, CMD_E_STOP, {}, 200));
    CHECK(wire() == "STOP", "6: the queue is full, and the Teensy gets [%s]", wire().c_str());
    _radio_full = true;                                   // one at a time, then
    loop_pass();
    CHECK(acked() == std::vector<int>{ 200 }, "6: the loop does something else before the E-STOP");
    _radio_full = false;
    loop_done();
    const std::vector<int> a = acked();
    CHECK(a.size() == ESPNOW_RX_DEPTH && a[1] == 101 && a.back() == 100 + ESPNOW_RX_DEPTH - 1 && _rf_rx_dropped == 1,
          "6: %d ACKs, from %d to %d, %u lost", (int)a.size(), a.size() > 1 ? a[1] : -1, a.empty() ? -1 : a.back(), _rf_rx_dropped);
}

static void the_runs() {
    // The look-at run: a leg that is over is followed by the next, the other way.
    for (int estop = 0; estop < 2; estop++) {
        fresh();
        from_hub(2, CMD_START_LOOK_AT_MOVE, Bytes{ 1, 0, 2, 1 }.data(), 4);
        teensy_look_at(true);
        _to_teensy.clear();
        if (estop) hear(packet(2, CMD_E_STOP));           // the loop has not seen it yet...
        teensy_look_at(false);                            // ...and this is its doing
        if (!estop) CHECK(wire() == "27", "7: no next leg of a look-at run: [%s]", wire().c_str());
        if (estop) CHECK(wire() == "STOP", "7: an E-STOP in a look-at run, and the Teensy gets [%s]", wire().c_str());
        loop_done();
        CHECK(_run_active == !estop, "7: a look-at run, E-STOP %d, and it goes on: %d", estop, _run_active);
    }
    // The next one goes as ever.
    from_hub(2, CMD_START_LOOK_AT_MOVE, Bytes{ 1, 1, 2, 1 }.data(), 4);
    teensy_look_at(true); _to_teensy.clear(); teensy_look_at(false);
    CHECK(on_wire(CMD_START_LOOK_AT_MOVE), "7: after an E-STOP the next look-at run stands still after one leg");
    run_stop("");

    // The run through the positions.
    for (int estop = 0; estop < 2; estop++) {
        fresh();
        from_hub(2, CMD_START_RUN, nullptr, 0);
        CHECK(_prun.active && on_wire(CMD_GOTO_SLOT), "7: the run through the positions does not start");
        run(500);
        _to_teensy.clear();
        if (estop) hear(packet(MOUNT_BROADCAST, CMD_E_STOP));
        teensy_status(STATE_IDLE, 1 << _prun.target);     // it has just arrived
        if (!estop) CHECK(on_wire(CMD_GOTO_SLOT), "7: no next leg of a run through the positions");
        if (estop) CHECK(wire() == "STOP", "7: an E-STOP in a run through the positions, and the Teensy gets [%s]", wire().c_str());
        loop_done();
        CHECK(_prun.active == !estop, "7: a run through the positions, E-STOP %d, and it goes on: %d", estop, _prun.active);
        prun_stop("");
    }
}

static void at_the_same_moment() {
    // The E-STOP is counted before it is written: the loop's second look relies on it.
    fresh();
    static uint32_t before, then;
    before = _estops;
    _just_before = [] { then = _estops; };
    hear(packet(2, CMD_E_STOP));
    CHECK(then == before + 1, "8: the E-STOP is written, and only then counted");
    // The loop has looked, and is about to write, when the radio's task hears an E-STOP.
    const auto now = [] { _just_before = [] { hear(packet(2, CMD_E_STOP)); }; };
    for (auto &m : MOVES) {
        prun_stop(""); run_stop(""); fresh();
        hear(packet(2, m.first, m.second));
        now();
        loop_pass();
        CHECK(!_just_before && _to_teensy.size() >= 3 && _to_teensy[0][6] == CMD_E_STOP && _to_teensy[1][6] != CMD_E_STOP,
              "8: the script did not hit the moment: [%s]", wire().c_str());
        CHECK(_to_teensy.back()[6] == CMD_E_STOP, "8: command %02X and an E-STOP at once: [%s]", m.first, wire().c_str());
        const size_t n = _to_teensy.size();
        loop_done();
        CHECK(_to_teensy.size() == n || _to_teensy.back()[6] == CMD_E_STOP, "8: and later [%s]", wire().c_str());
        CHECK(!_run_active && !_prun.active, "8: command %02X and an E-STOP at once, and a run goes on", m.first);
    }
    prun_stop(""); run_stop(""); fresh();
    from_hub(2, CMD_START_LOOK_AT_MOVE, Bytes{ 1, 0, 2, 1 }.data(), 4);
    teensy_look_at(true);
    fresh();
    now();
    teensy_look_at(false);
    CHECK(wire() == "STOP 27 STOP", "8: the next leg of a run and an E-STOP at once: [%s]", wire().c_str());
    loop_done();
}

static void plan() {
    the_level();
    past_the_loop();
    before_and_after();
    a_full_queue();
    the_runs();
    at_the_same_moment();
}
'''

print("an E-STOP on a mount, and its spirit level: the sketch's code, on a fake clock:")
n = amoled_host.play(PLAN)

# 9. Who writes to the Teensy, by function.  A new one must be looked at: can it move the mount?
src = (amoled_host.SKETCH / "esp_mount_amoled175.ino").read_text(encoding="utf-8")
writers = set()
for m in re.finditer(r"\bSerial1\.write\(", src):
    line = src[src.rfind("\n", 0, m.start()) + 1:m.start()]
    if "//" in line:
        continue
    heads = re.findall(r"^(?: {4})?(?:static )?(?:inline )?(?:void|bool|uint8_t) +(\w+)\([^;{]*\)(?: override)? *\{",
                       src[:m.start()], re.M)
    writers.add(heads[-1])
assert writers == {"pass_to_teensy", "on_espnow_recv", "send_estop_to_teensy", "send_preset_to_teensy",
                   "to_teensy", "loop"}, f"9: written to the Teensy from {sorted(writers)}"
probe = src[src.index("Serial1.write(probe, plen);") - 700:src.index("Serial1.write(probe, plen);")]
assert "CMD_GET_STATUS" in probe, "9: the loop writes something else to the Teensy than its question"

for line in ("1  the open level draws its dot, and nothing while it stands still",
             "2  an E-STOP is with the Teensy before the loop goes round",
             "3  not another mount's, not a damaged one, and nothing else",
             "4  a move from before it is not passed on after it",
             "5  what is asked for after it is",
             "6  a full queue does not keep it out",
             "7  a run sends no more legs, and the next run goes as ever",
             "8  both tasks at once: an E-STOP has the last word",
             "9  no move goes to the Teensy past all this"):
    print(f"   {line:66s} OK")
print(f"   {n} checks")
print("\nALL CHECKS PASSED")
