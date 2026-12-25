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
  5. a round screen: not while SETUP is open, not in the middle of a move or a run;
     and the pieces are not ACKed one by one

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
SAT, HUB, AMO = ((FW / p).read_text(encoding="utf-8") for p in (
    "esp32_satellite/esp32_satellite.ino", "esp32_hub_eth/esp32_hub_eth.ino",
    "esp_mount_amoled175/esp_mount_amoled175.ino"))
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
for t in ("teensy41_mount/teensy41_mount.ino", "teensy41_mount_ts3/teensy41_mount_ts3.ino",
          "esp32_display_p4/hub_display.cpp"):
    assert "FW_FLAG_WIRELESS" not in (FW / t).read_text(encoding="utf-8"), \
        f"{t} says it takes updates, and has no receiver"
if shutil.which("bash"):                   # a password given for one flash reaches every board that checks with it
    sh = (REPO / "tools/build.sh").read_text(encoding="utf-8")
    for target in ("hub", "hubeth", "sat", "amoled"):
        r = subprocess.run(["bash", "-c", block(sh, "props_for() {") + f"props_for {target}"],
                           env={"PATH": "/usr/bin:/bin", "AP_PASSWORD": "one of ours"}, capture_output=True, text=True)
        assert '-DAP_PASSWORD="one of ours"' in r.stdout, \
            f"{target} is built with another password than it was given: it would refuse every update"
print("   satellite, both hubs, round screen; the others do not claim to; one password   OK")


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
fwd = block(HUB, "static void forward_to_mounts(const ParsedPacket &pkt, uint8_t src, uint32_t ws_client) {")
assert fwd.index("fw_route(pkt); return;") < fwd.index("handle_pairing_cmd") < fwd.index("multicam_note_cmd")
stamped = HUB[HUB.index("if ((hpk.cmd == CMD_HEALTH &&"):]
assert "hpk.cmd == CMD_FW_STATE) {" in stamped[:400] and "SAT_ADDR_BASE + i + 1" in stamped[:700], \
    "a satellite's answer does not say which satellite it is"
heard = [HUB[max(0, m.start() - 700):m.start()] for m in re.finditer(r"_pc_heard_ms = ", HUB)][1:]
assert len(heard) == 2, "a PC app is not heard over both USB and the network"
print("   each to the one it is for; no restart while anything moves   OK")


print("\n5. a round screen:")
out = run("amoled", COMMON + r"""
static bool _setup_active = false, _pair_active = false, _run_active = false;
struct { bool active; } _prun = {}; struct { uint8_t state; } _ms = {};
""" + block(AMO, "static uint8_t fw_why_not_begin()") + block(AMO, "static uint8_t fw_why_not_go()") + r"""
#define SHOW(x) x = true; printf("%d%d ", fw_why_not_begin(), fw_why_not_go()); x = false
int main() {
    printf("%d%d ", fw_why_not_begin(), fw_why_not_go());
    SHOW(_setup_active); SHOW(_pair_active); SHOW(_run_active); SHOW(_prun.active);
    for (_ms.state = 0; _ms.state <= 7; _ms.state++) printf("%d%d ", fw_why_not_begin(), fw_why_not_go());
    puts("");
}
""")
assert " ".join(out).split() == ["00", "22", "22", "03", "03",
                                 "00", "03", "03", "03", "00", "03", "03", "03"], out
h = AMO[AMO.index("static void handle_hub_packet(const ParsedPacket &pkt) {"):]
own = h.index("if (pkt.cmd == CMD_FW_CTRL || pkt.cmd == CMD_FW_DATA) {")
assert own < h.index("Everything gets an ACK except JOG"), "every piece of an update is ACKed"
piece = h[own:h.index("\n    }\n", own)]
assert "if (pkt.mount_id != _mount_id) return;" in piece[:piece.index("on_ctrl")] and piece.rstrip().endswith("return;"), \
    "an update for one round screen goes on to its Teensy, or into another's flash"
print("   not in SETUP, a move or a run; its pieces go no further   OK")

print("\nALL CHECKS PASSED")
