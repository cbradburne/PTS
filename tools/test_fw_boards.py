#!/usr/bin/env python3
"""
What each board adds to the wireless update: where it lets one in, when it will not
restart, and what must survive a restart.

fw_update.h is the same on every board and has its own test (test_fw_update.py).  This
one takes the boards' own pieces out of the sketches and runs them, over the frames
they get.

  1. each hands the receiver its own kind and mark, starts it and polls it
  2. a satellite: takes what is addressed to it and nothing else; will not restart
     while a mount on it moves; forgets one that has gone quiet
  3. a satellite's name and channel: given once by a cable flash, and still there with
     firmware built without them, which is what an update is
  4. the hub: an update goes to itself, a mount or one satellite, never to all of them;
     it will not restart while any mount moves
  5. a round screen: not while SETUP is open, not in the middle of a move or a run; what
     is for it and what is for the Teensy behind it; and no piece is ACKed
  6. a Teensy: the frames the round screen writes are the ones it takes, and only those;
     it does not restart while anything moves; and once it has, it says that its
     subjects are gone

Run directly, or via tools/run_tests.sh with the rest.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
from comms.protocol import Cmd                                        # noqa: E402

FW = REPO / "firmware"
SAT, HUB, AMO, TS4, TS3 = ((FW / p).read_text(encoding="utf-8") for p in (
    "esp32_satellite/esp32_satellite.ino", "esp32_hub_eth/esp32_hub_eth.ino",
    "esp_mount_amoled175/esp_mount_amoled175.ino", "teensy41_mount/teensy41_mount.ino",
    "teensy41_mount_ts3/teensy41_mount_ts3.ino"))
CXX = shutil.which("c++") or shutil.which("g++")
if not CXX:
    print("no C++ compiler — skipping what the boards add to an update.\n\nALL CHECKS PASSED")
    sys.exit(0)
TMP = Path(tempfile.mkdtemp())


def block(src, begins, ends="\n}\n"):
    i = src.index(begins)
    assert src.count(begins) == 1, f"{begins!r} is there {src.count(begins)} times"
    return src[i:src.index(ends, i) + len(ends)]


def run(name, code, **defines):
    f = TMP / f"{name}.cpp"
    f.write_text(code)
    r = subprocess.run([CXX, "-std=gnu++17", "-Wall", "-Wno-unused-function", "-Wno-unused-variable",
                        "-I", str(FW / "shared"), *(f"-D{k}={v}" for k, v in defines.items()),
                        str(f), "-o", str(TMP / name)], capture_output=True, text=True)
    assert r.returncode == 0, f"{name}:\n{r.stderr[:3000]}"
    r = subprocess.run([str(TMP / name)], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, f"{name} stopped with {r.returncode}:\n{r.stdout[-1500:]}{r.stderr[-500:]}"
    return r.stdout.split("\n")[:-1]


def steps(said):
    return [x.strip() for x in said.replace("\n", " ").split("> ")[1:]]


COMMON = r"""
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <string>
#include <map>
#include "protocol.h"
#include "clock_age.h"
static uint32_t g_ms = 100000;
static uint32_t millis() { return g_ms; }
enum : uint8_t { FW_WHY_OK = 0, FW_WHY_NOT_NOW = 2, FW_WHY_MOVING = 3 };
struct Heard {                              // stands in for FwUpdate: what reached it
    void on_ctrl(const uint8_t *p, uint8_t n, uint32_t) { printf("ctrl %d %d\n", p[0], n); }
    void on_data(const uint8_t *p, uint8_t n, uint32_t) { printf("data %d %d\n", p[0], n); }
};
static Heard _fw_update;
"""


print("1. its own kind and mark:")
for src, kind, name, touch in ((SAT, "FW_KIND_SAT", '"sat"', "_uplink.connected()"),
                               (HUB, "HUB_FW_KIND", "HUB_FW_NAME", "_pc_heard_ms && clock_age_ms(millis(), _pc_heard_ms) < 15000UL"),
                               (AMO, "FW_KIND_AMOLED", '"amoled"', "hub_ok")):
    mark = f'"PTSFW1|" {name} "|"' if name == "HUB_FW_NAME" else f'"PTSFW1|{name[1:-1]}|"'
    assert f"_fw_update(_fw_esp, {kind}, AP_PASSWORD, {mark});" in src, \
        f"{name} would take another board's firmware, or none"
    assert f"FW_MARK({name}, " in src and f"fw_info_now({kind}, " in src
    assert src.count("_fw_update.start(_fw_esp.first_run(), millis());") == 1
    assert src.count(f"_fw_update.poll(millis(), {touch});") == 1, f"{name}: never keeps a new version"
    assert src.index("_fw_update.start(") > src.index("void setup()") and \
        src.index("_fw_update.poll(") > src.index("void loop()")
    assert '#include "../shared/fw_esp_update.h"' in src
for src, kind, name in ((TS4, "FW_KIND_TEENSY", "teensy"), (TS3, "FW_KIND_TEENSYTS3", "teensyts3")):
    assert f'_fw_update(_fw_teensy, {kind}, nullptr, "PTSFW1|{name}|");' in src, \
        f"{name} would take the other Teensy firmware, or none"
    assert f'FW_MARK("{name}", ' in src and f"fw.kind    = {kind};" in src
    setup, loop = (src[src.index(f"void {f}() {{"):] for f in ("setup", "loop"))
    assert setup.index("_fw_update.start(_fw_teensy.first_run(), millis());") < setup.index("void loop() {")
    assert "_fw_teensy.feed(millis());" in loop, f"{name}: its watchdog would end every new version"
    assert "_fw_update.poll(millis(), _hub_pinged && !clock_silent(millis(), _hub_ping_ms, 15000UL));" in loop, \
        f"{name}: never keeps a new version"
    assert "_fw_teensy.info(fw);" in loop, f"{name}: does not say which place the next one has to be built for"
    # A turn of loop() can take 44 ms, and the wire brings 11.5 bytes in each.
    room = int(re.search(r"^static uint8_t _esp_rx\[(\d+)\];", src, re.M)[1])
    assert room >= 2 * 44 * 11.5 and "ESP_SERIAL.addMemoryForRead(_esp_rx, sizeof(_esp_rx));" in setup, \
        f"{name}: pieces of an update are lost while loop() is busy"
    assert re.search(r"_reset_reason = \(uint8_t\)\(SRC_SRSR & 0xFF\);\s+SRC_SRSR = SRC_SRSR;", setup) and \
        "h.reset_reason  = _reset_reason;" in loop, f"{name}: why it restarted is mixed with the times before"
assert AMO.index("_fw_relay.start();") > AMO.index("void setup()") and \
    AMO.index("_fw_relay.poll(millis());") > AMO.index("void loop()")
assert re.search(r"Serial1\.setTxBufferSize\(512\);\s+Serial1\.begin\(", AMO), \
    "a round screen's loop() stands still while the wire takes a piece"
assert "_fw_esp.flags(_fw_update.on_trial()) | FW_FLAG_PASSES_ON);" in AMO, \
    "a round screen does not say that it passes firmware on"
assert "FW_FLAG_WIRELESS" not in (FW / "esp32_display_p4/hub_display.cpp").read_text(encoding="utf-8"), \
    "the display says it takes updates, and has no receiver"
if shutil.which("bash"):                   # a password given for one flash reaches every board that checks with it
    sh = (REPO / "tools/build.sh").read_text(encoding="utf-8")
    for target in ("hub", "hubeth", "sat", "amoled"):
        r = subprocess.run(["bash", "-c", block(sh, "props_for() {") + f"props_for {target}"],
                           env={"PATH": "/usr/bin:/bin", "AP_PASSWORD": "one of ours"}, capture_output=True, text=True)
        assert '-DAP_PASSWORD="one of ours"' in r.stdout, \
            f"{target} is built with another password than it was given: it would refuse every update"
print("   satellite, both hubs, round screen, both Teensys; the display does not claim to;\n"
      "   one password   OK")


print("\n2. a satellite:")
out = run("sat", COMMON + r"""
struct Peer { bool used; } _peer[NUM_MOUNTS];
static uint32_t _dn_no_peer = 0;
static void dn_enqueue(uint8_t i, const uint8_t *, uint16_t) { printf("mount %d\n", i + 1); }
""" + block(SAT, "static inline uint8_t frame_mount_id(") + block(SAT, "static uint32_t _moving_ms[NUM_MOUNTS]", ";")
  + "\n" + block(SAT, "static void note_moving(") + block(SAT, "static uint8_t fw_why_not_go()")
  + block(SAT, "static void fw_frame(") + block(SAT, "static void forward_frame(") + r"""
static void got(uint8_t addr, uint8_t cmd, uint8_t n) {
    uint8_t p[250] = {7}, raw[PKT_BUF_SIZE + 4];
    printf("> %02X %02X: ", addr, cmd);
    forward_frame(raw, build_packet(raw, addr, 9, (CmdType)cmd, p, n));
    puts(".");
}
static void status(uint8_t mount, uint8_t state) {
    uint8_t raw[PKT_BUF_SIZE + 4]; PayloadStatus s = {}; s.state = state;
    note_moving(raw, build_status(raw, mount, 3, &s), millis());
}
int main() {
    _peer[1].used = true;
    got(SAT_ADDR_BASE + 1, CMD_FW_CTRL, 59); got(SAT_ADDR_BASE + SAT_SLOTS, CMD_FW_DATA, 234);
    got(2, CMD_FW_DATA, 234); got(MOUNT_BROADCAST, CMD_E_STOP, 0); got(HUB_SENTINEL, CMD_FW_CTRL, 4);
    got(3, CMD_FW_CTRL, 4);
    puts("--");
    printf("%d ", fw_why_not_go());
    for (int st = 0; st <= 7; st++) { status(4, (uint8_t)st); printf("%d", fw_why_not_go()); status(4, 0); }
    status(5, STATE_JOGGING); status(4, STATE_IDLE); printf(" %d ", fw_why_not_go());
    g_ms += 9000; printf("%d", fw_why_not_go()); g_ms += 2000; printf("%d", fw_why_not_go());
    uint8_t ping[PKT_BUF_SIZE + 4] = {}, z[4] = {2, 2, 2, 2};
    note_moving(ping, build_packet(ping, 4, 1, CMD_PING, z, 4), millis()); printf("%d\n", fw_why_not_go());
}
""")
got, states = "\n".join(out).split("--\n")
assert steps(got) == ["F1 B5: ctrl 7 59 .", "F6 B6: data 7 234 .", "02 B6: mount 2 .",
                      f"00 {Cmd.E_STOP:02X}: mount 2 .", "FE B5: .", "03 B5: ."], got
assert states.strip() == "0 03330333 3 300", \
    f"it would restart under a moving mount, or never again: {states}"
print("   its own frames, its mounts' and nobody else's; no restart under a move   OK")


print("\n3. its name and its channel:")
i = SAT.index('    char name[HUB_NAME_MAX + 1] = "";\n')
naming = SAT[i:SAT.index("\n", SAT.index("if (!hub_name_use(name))", i)) + 1]
j = SAT.index("#ifdef AP_CHANNEL\nstatic uint8_t _ap_channel")
channel = SAT[j:SAT.index("#endif\n", j) + 7]
def boot(tag, kept, **given):
    code = COMMON + r"""
struct Preferences {                        // the board's settings, by namespace
    std::map<std::string, std::string> kv; std::string ns; int writes = 0;
    void begin(const char *n, bool) { ns = std::string(n) + "/"; }
    void end() { ns = "closed!"; }
    size_t getString(const char *k, char *b, size_t n) {
        auto it = kv.find(ns + k); if (it == kv.end()) return 0;
        snprintf(b, n, "%s", it->second.c_str()); return it->second.size() + 1; }
    void putString(const char *k, const char *v) { kv[ns + k] = v; writes++; }
    uint8_t getUChar(const char *k, uint8_t d) { auto it = kv.find(ns + k); return it == kv.end() ? d : (uint8_t)std::stoi(it->second); }
    void putUChar(const char *k, uint8_t v) { kv[ns + k] = std::to_string(v); writes++; }
} _prefs;
#define SAT_HUB_MDNS_NAME "pts-hub"
#define HUB_NAME_MAX 12
#define HUB_NAME_FALLBACK_PREFIX "Sat-"
#define AP_SSID_PREFIX "PTS-"
#define ESP_MAC_WIFI_SOFTAP 1
static void esp_read_mac(uint8_t *m, int) { m[4] = 0xAB; m[5] = 0xCD; }
static char AP_SSID[5 + HUB_NAME_MAX], _hub_name[HUB_NAME_MAX + 1], _hub_host[64];
""" + channel + block((FW / "shared/hub_name.h").read_text(), "static void hub_name_apply()") \
      + block((FW / "shared/hub_name.h").read_text(), "static bool hub_name_use(") + r"""
int main() {
    _prefs.kv = {""" + ", ".join(f'{{"{k}", "{v}"}}' for k, v in kept.items()) + r"""};
""" + naming + r"""
    printf("%s|%d|%d\n", _hub_name, _ap_channel, _prefs.writes);
    for (auto &x : _prefs.kv) printf("%s=%s\n", x.first.c_str(), x.second.c_str());
}
"""
    first, *rest = run(tag, code, **given)
    name, ch, writes = first.split("|")
    return name, int(ch), int(writes), dict(x.split("=", 1) for x in rest)
named = {"SAT_NAME": '"Foyer"', "AP_CHANNEL": 1}
name, ch, _, kept = boot("sat_cable", {"mounts/hubname": "Concert Hall"}, **named)
assert (name, ch) == ("Foyer", 1) and kept == {"mounts/hubname": "Concert Hall", "sat/name": "Foyer", "sat/ch": "1"}, kept
name, ch, writes, after = boot("sat_update", kept)
assert (name, ch, writes) == ("Foyer", 1, 0) and after == kept, \
    f"after an update it is called {name} and on channel {ch}: phones would not find it"
assert boot("sat_again", kept, **named)[2] == 0, "every restart wears the flash"
assert boot("sat_other", kept, SAT_NAME='"Balcony"')[:2] == ("Balcony", 1)
assert boot("sat_new", {"mounts/hubname": "Concert Hall"})[:2] == ("Sat-ABCD", 11), \
    "a satellite that was never named takes the hub's name"
print("   given once, kept from then on; never the name a hub had   OK")


print("\n4. the hub:")
out = run("hub", COMMON + r"""
struct NetClient { int f; bool up; bool connected() { return up; } int fd() { return f; } };
struct { bool active; NetClient client; } _sat[SAT_SLOTS];
#define MAX_SATELLITES SAT_SLOTS
#define SELF_WEDGE_ALIVE_MS 6000UL
#define MSG_DONTWAIT 0
static uint32_t _mount_last_seen[NUM_MOUNTS]; static uint8_t _mount_last_state[NUM_MOUNTS];
static void send(int fd, const uint8_t *raw, uint16_t n, int) { printf("sat fd %d: %02X %d\n", fd, raw[6], n); }
static void send_to_mount_routed(int i, const uint8_t *raw, uint16_t n) { printf("mount %d: %02X %d\n", i + 1, raw[6], n); }
""" + block(HUB, "static inline bool mount_is_active(int i, uint32_t now)") + block(HUB, "static bool any_mount_moving()")
  + block(HUB, "static void fw_route(") + r"""
static void got(uint8_t addr, uint8_t cmd, uint8_t n) {
    uint8_t bytes[250] = {7}; ParsedPacket p = {}; p.mount_id = addr; p.cmd = (CmdType)cmd;
    p.payload_len = n; p.payload = bytes;
    printf("> %02X: ", addr); fw_route(p); puts(".");
}
int main() {
    _sat[1].active = true; _sat[1].client = {40, true}; _sat[2].active = true; _sat[2].client = {41, false};
    got(HUB_SENTINEL, CMD_FW_CTRL, 59); got(HUB_SENTINEL, CMD_FW_DATA, 234); got(1, CMD_FW_DATA, 234); got(5, CMD_FW_CTRL, 4);
    got(SAT_ADDR_BASE + 2, CMD_FW_DATA, 234); got(SAT_ADDR_BASE + 1, CMD_FW_DATA, 234); got(SAT_ADDR_BASE + 3, CMD_FW_CTRL, 4);
    got(SAT_ADDR_BASE, CMD_FW_CTRL, 4); got(0xFF, CMD_FW_CTRL, 4); got(MOUNT_BROADCAST, CMD_FW_CTRL, 4); got(0xFD, CMD_FW_CTRL, 4);
    puts("--");
    printf("%d", any_mount_moving());
    for (int st = 0; st <= 7; st++) { _mount_last_seen[2] = millis() - 500; _mount_last_state[2] = (uint8_t)st; printf("%d", any_mount_moving()); }
    _mount_last_seen[2] = millis() - 9000; printf("%d\n", any_mount_moving());
}
""")
got, moving = "\n".join(out).split("--\n")
assert steps(got) == [
    "FE: ctrl 7 59 .", "FE: data 7 234 .", "01: mount 1: B6 243 .", "05: mount 5: B5 13 .",
    "F2: sat fd 40: B6 243 .", "F1: .", "F3: .", "F0: .", "FF: .", "00: .", "FD: ."], got
assert moving.strip() == "0" + "01110111" + "0", f"it would restart under a moving mount, or never: {moving}"
fwd = block(HUB, "static void forward_to_mounts(const ParsedPacket &pkt, uint8_t src, uint32_t from) {")
assert fwd.index("fw_route(pkt); return;") < fwd.index("handle_pairing_cmd") < fwd.index("multicam_note_cmd")
stamped = HUB[HUB.index("if ((hpk.cmd == CMD_HEALTH &&"):]
assert "hpk.cmd == CMD_FW_STATE) {" in stamped[:400] and "SAT_ADDR_BASE + i + 1" in stamped[:700], \
    "a satellite's answer does not say which satellite it is"
heard = [HUB[max(0, m.start() - 700):m.start()] for m in re.finditer(r"_pc_heard_ms = ", HUB)][1:]
assert len(heard) == 2, "a PC app is not heard over both USB and the network"
print("   each to the one it is for; no restart while anything moves   OK")


print("\n5. a round screen:")
h = AMO[AMO.index("static void handle_hub_packet(const ParsedPacket &pkt, uint32_t estops) {"):]
own = h.index("if (pkt.cmd == CMD_FW_CTRL || pkt.cmd == CMD_FW_DATA) {")
assert own < h.index("Everything gets an ACK except JOG"), "every piece of an update is ACKed"
taking = h[own:h.index("\n    }\n", own) + 7]
states = AMO[AMO.index("static void handle_teensy_packet(const ParsedPacket &pkt) {"):]
states = states[states.index("{\n") + 2:states.index("    if (pkt.cmd == CMD_STATUS")]
out = run("amoled", COMMON + r"""
static bool _setup_active = false, _pair_active = false, _run_active = false;
struct { bool active; } _prun = {}; struct { uint8_t state; } _ms = {};
static uint32_t _teensy_heard_ms = 0; static uint8_t _mount_id = 3;
enum { FW_WHY_BUSY = 1, FW_TARGET_TEENSY = 1 };
struct {
    bool on = false;
    bool busy() { return on; }
    void on_ctrl(const uint8_t *p, uint8_t n, uint32_t) { printf("on: ctrl %d %d\n", p[0], n); }
    void on_data(const uint8_t *p, uint8_t n) { printf("on: data %d %d\n", p[0], n); }
    void on_state(const uint8_t *p, uint8_t n, uint32_t) { printf("back: %d %d\n", p[0], n); }
} _fw_relay;
""" + block(AMO, "static uint8_t fw_why_not_begin()") + block(AMO, "static uint8_t mount_why_not_go()")
  + "static bool fw_passing_on() { return _fw_relay.busy(); }\n"
  + block(AMO, "static uint8_t fw_why_not_go()", "\n") + r"""
static void from_hub(const ParsedPacket &pkt) {
""" + taking + r"""
    puts("and further");
}
static void from_teensy(const ParsedPacket &pkt) {
""" + states + r"""
    puts("and further");
}
static void show() { printf("%d%d%d ", fw_why_not_begin(), fw_why_not_go(), mount_why_not_go()); }
#define SHOW(x) x = true; show(); x = false
static void got(void (*to)(const ParsedPacket &), uint8_t mount, uint8_t cmd, uint8_t n, uint8_t a, uint8_t b) {
    uint8_t bytes[250] = {a, b}; ParsedPacket p = {}; p.mount_id = mount; p.cmd = (CmdType)cmd;
    p.payload_len = n; p.payload = bytes;
    printf("> "); to(p); puts(".");
}
int main() {
    _teensy_heard_ms = millis();
    show(); SHOW(_setup_active); SHOW(_pair_active); SHOW(_run_active); SHOW(_prun.active); SHOW(_fw_relay.on);
    for (_ms.state = 0; _ms.state <= 7; _ms.state++) show();
    _ms.state = STATE_JOGGING; g_ms += 6000; show();        // its last word, and then none
    SHOW(_run_active);
    puts("\n--");
    got(from_hub, 3, CMD_FW_CTRL, 59, 2, 0); got(from_hub, 3, CMD_FW_DATA, 234, 0, 9);
    got(from_hub, 3, CMD_FW_CTRL, 59, 2, 1); got(from_hub, 3, CMD_FW_DATA, 234, 1, 9);
    got(from_hub, 3, CMD_FW_CTRL, 4, 1, 7);  got(from_hub, 3, CMD_FW_DATA, 234, 7, 9);     // for whom?
    got(from_hub, 4, CMD_FW_CTRL, 59, 2, 0); got(from_hub, 0, CMD_FW_DATA, 234, 1, 9); got(from_hub, 3, CMD_FW_CTRL, 1, 2, 1);
    got(from_hub, 3, CMD_PING, 4, 1, 1);
    got(from_teensy, MOUNT_WIRE, CMD_FW_STATE, 20, 0, 9); got(from_teensy, 3, CMD_STATUS, 7, 0, 9);
    printf("%d\n", _teensy_heard_ms == millis());
}
""")
when, got = "\n".join(out).split("--\n")
assert when.split() == ["000", "222", "222", "033", "033", "010",
                        "000", "033", "033", "033", "000", "033", "033", "033", "000", "033"], when
assert steps(got) == ["ctrl 2 59 .", "data 0 234 .", "on: ctrl 2 59 .", "on: data 1 234 .",
                      "ctrl 1 4 .", "data 7 234 .", ".", ".", ".", "and further .",
                      "back: 0 20 .", "and further . 1"], got
print("   not in SETUP, a move or a run, nor while its Teensy takes one; each piece to the\n"
      "   one it is for, and no further   OK")


print("\n6. a Teensy:")
for tag, src in (("ts4", TS4), ("ts3", TS3)):
    loop = src[src.index("void loop() {"):]
    i = loop.index("if (pkt.cmd == CMD_FW_CTRL || pkt.cmd == CMD_FW_DATA) {")
    taking = loop[i:loop.index("dispatch(pkt);", i)]
    out = run(tag, COMMON.replace("enum : uint8_t { FW_WHY_OK = 0, FW_WHY_NOT_NOW = 2, FW_WHY_MOVING = 3 };", "") + r"""
#include "fw_relay.h"
static uint32_t _hub_ping_ms = 0; static bool _hub_pinged = false; static uint8_t _tx_seq = 0;
struct { uint8_t st; bool moving; MountState getState() { return (MountState)st; } bool isMoving() { return moving; } } mount = {};
static int _lanc_speed = 0;
struct { bool look_at_mode; } _cfg = {};
static void send_subject_list() { printf("subjects "); }
static void arrives(uint8_t byte) {                 // a byte at the Teensy, as its loop() takes it
    static PacketParser parser; static bool begun = false;
    if (!begun) { pkt_parser_init(&parser); begun = true; }
    for (int once = 1; once; once = 0) {
        ParsedPacket pkt;
        if (!pkt_feed(&parser, byte, &pkt)) break;
        """ + taking + r"""
        printf("%02X further ", pkt.cmd);
    }
}
struct { void write(const uint8_t *p, size_t n) { while (n--) arrives(*p++); } } Serial1;
static void send_to_hub(CmdType, const uint8_t *, uint8_t) {}
static uint8_t mount_why_not_go() { return 0; }
struct { void number(uint8_t *) {} } _fw_esp;
""" + block(AMO, "struct FwWire : FwRelayBoard {", "\n};\n") + block(src, "static uint8_t fw_why_not_go()") + r"""
int main() {
    FwWire wire; FwRelay relay(wire, nullptr); relay.start();
    uint8_t ctrl[59] = {FW_OP_BEGIN, FW_TARGET_TEENSY, 1, 2}, data[234] = {FW_TARGET_TEENSY, 1, 2, 0, 0, 5};
    for (int i = 6; i < 234; i++) data[i] = (uint8_t)(i * 7);
    printf("> "); relay.on_ctrl(ctrl, sizeof(ctrl), millis()); relay.poll(g_ms += 100); puts(".");
    printf("> "); relay.on_data(data, sizeof(data)); relay.poll(g_ms += 100); puts(".");
    uint8_t raw[PKT_BUF_SIZE + 4];                  // what the round screen passes on from the hub
    for (uint8_t to : {(uint8_t)3, (uint8_t)MOUNT_BROADCAST}) {
        printf("> "); Serial1.write(raw, build_packet(raw, to, 9, CMD_FW_CTRL, ctrl, sizeof(ctrl))); puts(".");
    }
    printf("> %d ", _hub_pinged); Serial1.write(raw, build_packet(raw, 3, 9, CMD_PING, data, 4));
    printf("%d %d .", _hub_pinged, _hub_ping_ms == millis());
    for (int look_at = 0; look_at < 2; look_at++) {     // the first since a start, and the next
        _cfg.look_at_mode = look_at; _hub_pinged = false; printf("> ");
        for (int k = 0; k < 2; k++) Serial1.write(raw, build_packet(raw, 3, 9, CMD_PING, data, 4));
        puts(".");
    }
    puts("--");
    for (mount.st = 0; mount.st <= 7; mount.st++) printf("%d", fw_why_not_go());
    mount.st = STATE_IDLE;
    mount.moving = true; printf(" %d", fw_why_not_go()); mount.moving = false;
    _lanc_speed = -3; printf("%d", fw_why_not_go()); _lanc_speed = 0; printf("%d\n", fw_why_not_go());
}
""")
    got, moving = "\n".join(out).split("--\n")
    ping = f"{Cmd.PING:02X} further"
    assert steps(got) == ["ctrl 2 59 .", "data 0 234 .", ".", ".", f"0 {ping} 1 1 .",
                          f"{ping} {ping} .", f"subjects {ping} {ping} ."], got
    assert moving.strip() == "03330333 330", f"it would restart in a move, or never: {moving}"
print("   what the round screen writes, and nothing that only came through it; not in a\n"
      "   move, nor while the camera zooms; and after a start it says that its subjects\n"
      "   are gone   OK")

print("\nALL CHECKS PASSED")
