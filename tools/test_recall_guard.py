"""No two-axis jog reaches a mount on its way to a position: firmware/shared/recall_guard.h.

A tracker jogs pan and tilt alone (axis mask 0x03) and, while CV Track has a
camera, the PC app's stick jogs slider and zoom alone (0x0C).  On a Teensy
flashed before 2026-12-21, one of those landing during a recall left the other
two axes turning with nothing to stop them (tools/test_jog_during_goto.py).
Flashing a Teensy means taking its board out, so the hub guards every mount
meanwhile: while one may be travelling, such a jog goes out as a joystick's, all
four axes, which the Teensy has dealt with properly since 2026-08-19.

WHAT THIS TEST IS PROTECTING.

  every command decided     the commands that make the hub take a mount to be
                            travelling are exactly those that set one off, as
                            read from the mount's own source: a new command that
                            starts a move fails this test until the guard knows
  when it is on             from the command until a STATUS a second or more
                            later says the mount is still (across millis()
                            wrapping); while a STATUS says it is travelling or
                            cycling its positions; for every mount the hub has
                            not heard from since it started; each mount alone
  what it leaves alone      a jog of all four axes, one with no mask, one for a
                            mount standing still, a slide, a slider-only recall
  what goes out             the jog's own two axes as they were, the other two
                            zero, the mask 0x0F, a frame with a good checksum,
                            by radio and by satellite alike: the hub's own
                            send_to_mount_routed(), compiled and run
  it is enough              the guard, a radio with random delays, the mount's
                            bridge and its runs, and the mount's motion code as
                            it was before 2026-12-21, over its own step library:
                            random recalls, runs, stops and jogs of all three
                            kinds leave nothing turning and the slider on its
                            rail.  The same without the guard runs away; with it
                            a Teensy flashed since does as well as without

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import pathlib
import re
import shutil
import subprocess
import tempfile

from mount_motion_rig import CPP, CXX, REPO, build, old_motion, run_all

if not CXX:
    print("no C++ compiler — skipping the hub's recall guard.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

SHARED = REPO / "firmware" / "shared"
HUB = (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text()
PROTO = (SHARED / "protocol.h").read_text()
CMD = {n: int(v, 16) for n, v in re.findall(r"^\s*(CMD_\w+)\s*=\s*(0x[0-9A-Fa-f]+)\s*,", PROTO, re.M)}
STATE = {n: int(v, 0) for n, v in re.findall(r"^\s*(STATE_\w+)\s*=\s*(\w+)\s*,", PROTO, re.M)}
EVERY = int(re.search(r"#define MOUNT_BROADCAST\s+(\w+)", PROTO).group(1), 0)
SETTLE = int(re.search(r"#define RG_SETTLE_MS\s+(\d+)UL", (SHARED / "recall_guard.h").read_text()).group(1))
TMP = pathlib.Path(tempfile.mkdtemp(prefix="rguard-"))
STILL, MOVING = STATE["STATE_IDLE"], STATE["STATE_MOVING_TO_POS"]


def compile_run(name: str, src: str, stdin: str = "") -> str:
    c, exe = TMP / f"{name}.cpp", TMP / name
    c.write_text(src)
    r = subprocess.run([CXX, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                        "-I", str(SHARED), str(c), "-o", str(exe)], capture_output=True, text=True)
    assert r.returncode == 0, f"{name} does not compile:\n{r.stderr[:3000]}"
    r = subprocess.run([str(exe)], input=stdin, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout


def jog(pan=0, tilt=0, slider=0, zoom=0, mask=None, pt=2, sl=3) -> bytes:
    p = b"".join(int(v).to_bytes(2, "big", signed=True) for v in (pan, tilt, slider, zoom)) + bytes([pt, sl])
    return p if mask is None else p + bytes([mask])


# ---- the header, driven by a script of what the hub sees -------------------------------------
class Guard:
    """What the hub does, in order: a STATUS heard, a command sent, a jog on its way."""

    def __init__(self):
        self.script, self.jogs = [], 0

    def fresh(self):                       # a hub that has just started
        self.script.append("Z")
        return self

    def status(self, now, state=STILL, running=False, i=0):
        self.script.append(f"S {i} {state} {int(running)} {now % 2**32}")
        return self

    def command(self, now, cmd, payload=bytes(17), mount=1):
        self.script.append(f"C {mount} {cmd} {now % 2**32} {payload.hex() or '-'}")
        return self

    def jog(self, payload, i=0):
        self.script.append(f"J {i} {payload.hex()}")
        self.jogs += 1
        return self

    def run(self) -> list:
        out = compile_run("guard", r'''
#include "recall_guard.h"
#include <cstdio>
#include <string>
#include <iostream>
#include <vector>
static std::vector<uint8_t> unhex(const std::string &s) {
    std::vector<uint8_t> v;
    if (s != "-") for (size_t i = 0; i + 1 < s.size(); i += 2) v.push_back((uint8_t)std::stoi(s.substr(i, 2), nullptr, 16));
    return v;
}
static RecallGuard g;
int main() {
    std::string op, hex;
    while (std::cin >> op) {
        if (op == "Z") g = RecallGuard();
        else if (op == "S") { unsigned i, st, run, now; std::cin >> i >> st >> run >> now; rg_status(&g, (int)i, (uint8_t)st, run, now); }
        else if (op == "C") {
            unsigned m, c, now; std::cin >> m >> c >> now >> hex;
            std::vector<uint8_t> p = unhex(hex);
            rg_command(&g, (uint8_t)m, (uint8_t)c, p.data(), (uint16_t)p.size(), now);
        } else if (op == "J") {
            unsigned i; std::cin >> i >> hex;
            std::vector<uint8_t> p = unhex(hex);
            uint8_t out[RG_JOG_LEN];
            if (!rg_jog(&g, (int)i, p.data(), (uint16_t)p.size(), out)) { puts("-"); continue; }
            for (uint8_t b : out) printf("%02x", b);
            puts("");
        }
    }
}
''', "\n".join(self.script)).split()
        assert len(out) == self.jogs, out
        return [None if x == "-" else bytes.fromhex(x) for x in out]


HEAD = jog(300, -120, mask=0x03)            # a tracker's
STICK = jog(slider=-700, zoom=90, mask=0x0C)   # the PC app's stick under CV Track

# ---- 1. which commands set a mount off ---------------------------------------------------------
print("1. every command that sets a mount off on its way to a position:")
# In MountMotion.cpp these enter the state, or call one that does.
motion = re.sub(r"//.*", "", CPP)
bodies = {m.group(1): motion[m.end():motion.index("\n}", m.start())]
          for m in re.finditer(r"^\w+ MountMotion::(\w+)\([^;]*?\{", motion, re.M | re.S)}
ENTERS = r"_state\s*=\s*STATE_MOVING_TO_POS;"
starters = {n for n, b in bodies.items() if re.search(ENTERS, b)}
assert sum(len(re.findall(ENTERS, bodies[n])) for n in starters) == len(re.findall(r"=\s*STATE_MOVING_TO_POS\s*[;:?]", motion)), \
    "the mount is sent to a position somewhere this does not see: does the guard know?"
while True:
    more = {n for n, b in bodies.items() if re.search(r"(?<![\w.])(?:" + "|".join(starters) + r")\(", b)} - starters
    if not more:
        break
    starters |= more
assert starters == {"moveTo", "moveRel", "aimAtSubject"}, starters
CALL = re.compile(r"mount\.(?:" + "|".join(sorted(starters)) + r")\(")
for sketch in ("teensy41_mount", "teensy41_mount_ts3"):
    ino = (REPO / "firmware" / sketch / f"{sketch}.ino").read_text()
    code = re.sub(r"//.*", "", ino)
    cases = re.split(r"\n        case (CMD_\w+):", code)[1:]
    setting_off, waiting, calls = set(), [], 0
    for name, body in zip(cases[::2], cases[1::2]):
        body = body[:body.index("\n        }\n") + 1] if "\n        }\n" in body else body
        waiting.append(name)
        if not body.strip():                # falls through to the next
            continue
        n = len(CALL.findall(body))
        calls += n
        if n:
            setting_off |= set(waiting)
        waiting = []
    assert calls == len(CALL.findall(code)) and calls, \
        f"{sketch}: a move to a position starts outside the command switch: does the guard know?"
    assert setting_off == {"CMD_GOTO", "CMD_GOTO_SLOT", "CMD_MOVE_REL", "CMD_SWITCH_SUBJECT"}, setting_off
    assert "axis_mask == 0x03" in ino and "axis_mask == 0x0C" in ino, f"{sketch}: the two-axis masks changed"
# ...and the mount's bridge owns a run, whose legs the hub never sends.
setting_off |= {"CMD_START_RUN"}
g = Guard()
for c in range(256):                        # a mount at rest, then the command, then a tracker's jog
    g.fresh().status(0).command(5000, c).jog(HEAD)
got = {c for c, out in enumerate(g.run()) if out}
assert got == {CMD[n] for n in setting_off}, \
    f"the guard goes on for {sorted(n for n, c in CMD.items() if c in got)}, mounts set off on {sorted(setting_off)}"
print("   " + ", ".join(sorted(n[4:] for n in setting_off)) + ":\n"
      "   read from both Teensy sketches, and exactly those the guard goes on for   OK")

# ---- 2. what goes out ---------------------------------------------------------------------------
print("\n2. the jog that goes out instead:")
a, b, *rest = (Guard().fresh().jog(HEAD).jog(STICK).jog(jog(1, 2, 3, 4)).jog(jog(1, 2, 3, 4, mask=0x0F))
               .jog(jog(1, 2, 3, 4, mask=0x01)).jog(jog(1, 2, 3, 4)[:8]).jog(b"").run())
assert a == jog(300, -120, mask=0x0F), f"a tracker's jog to a travelling mount goes out as {a and a.hex()}"
assert b == jog(slider=-700, zoom=90, mask=0x0F), f"the stick's under CV Track goes out as {b and b.hex()}"
assert rest == [None] * 5, f"a jog that is not of two axes was changed: {rest}"
dirty = jog(300, -120, 555, -555, mask=0x03)          # what the Teensy ignores under the mask must not wake up
assert Guard().fresh().jog(dirty).run() == [jog(300, -120, mask=0x0F)], \
    "the two axes the jog leaves out are not at rest in the one that goes instead"
print("   its own two axes and presets as they were, the other two zero, all four named;\n"
      "   any other jog untouched   OK")

# ---- 3. when it is on -----------------------------------------------------------------------------
print("\n3. when the hub takes a mount to be travelling:")


def on(guard: Guard) -> list:
    return [x is not None for x in guard.run()]


GOTO, SLOT, SUBJ = CMD["CMD_GOTO"], CMD["CMD_GOTO_SLOT"], CMD["CMD_SWITCH_SUBJECT"]
g = Guard().fresh().jog(HEAD).status(10, MOVING).jog(HEAD).status(20, STILL).jog(HEAD)
assert on(g) == [True, True, False], "a hub that has just started, a mount travelling, one at rest"
g = Guard().fresh().status(10, STILL, running=True).jog(HEAD).status(20, STILL).jog(HEAD)
assert on(g) == [True, False], "between two legs of a run the mount is about to set off again"
for t0 in (5000, 2**32 - 300):              # the second across millis() wrapping
    g = (Guard().fresh().status(t0 - 100).jog(HEAD).command(t0, SLOT, bytes([2, 4, 4])).jog(HEAD)
         .status(t0 + 1).jog(HEAD).status(t0 + SETTLE - 1).jog(HEAD).status(t0 + SETTLE).jog(HEAD))
    assert on(g) == [False, True, True, True, False], \
        f"on from the command until a STATUS {SETTLE} ms later says it is still (t0 {t0}): {on(g)}"
    g = (Guard().fresh().status(t0 - 100).command(t0, SLOT, bytes([2, 4, 4])).status(t0 + 200, MOVING)
         .status(t0 + 9000, MOVING).jog(HEAD).status(t0 + 20000).jog(HEAD))
    assert on(g) == [True, False], "on for as long as the mount says it is travelling, and off once it has stopped"
g = (Guard().fresh().status(0).command(5000, SLOT, bytes([2, 4, 4, 0x04])).jog(HEAD)
     .command(5000, SLOT, bytes([2, 4, 4, 0x0F])).jog(HEAD))
assert on(g) == [False, True], "a recall of the slider alone leaves the mount's state as it was: the jog must arrive as it is"
for st in ("STATE_LOOK_AT_MOVE", "STATE_LOOK_AT_PRE_AIM", "STATE_JOGGING", "STATE_FINDING_LIMITS"):
    g = Guard().fresh().status(0, STATE[st]).jog(HEAD).command(5000, SUBJ, b"\x01").jog(HEAD)
    sliding = st.startswith("STATE_LOOK_AT")
    assert on(g) == [False, not sliding], \
        f"{st}: a jog under a slide arrives as it is (a zero one drops the subject), and a subject " \
        f"chosen then does not set the mount off; chosen otherwise it does: {on(g)}"
g = Guard().fresh()
for i in range(5):
    g.status(0, i=i)
g.command(5000, GOTO, mount=3)
for i in range(5):
    g.jog(HEAD, i=i)
assert on(g) == [False, False, True, False, False], "one mount set off, the others are left alone"
g = Guard().fresh()
for i in range(5):
    g.status(0, i=i)
g.command(5000, GOTO, mount=EVERY)
for i in range(5):
    g.jog(HEAD, i=i)
assert on(g) == [True] * 5, "a command to every mount"
assert SETTLE > int(re.search(r"#define ESPNOW_TX_DEFER_MS\s+(\d+)UL", HUB).group(1)) + 100, \
    "a STATUS from before the mount left can still arrive after RG_SETTLE_MS"
print("   from the command until a STATUS a second later says it is still; while it says\n"
      "   it is travelling or running its positions; until it is first heard from; each\n"
      "   mount alone; never for a slide or a slider-only recall   OK")

# ---- 4. the hub's own send -----------------------------------------------------------------------
print("\n4. the hub's send_to_mount_routed():")


def fn(signature: str) -> str:
    i = HUB.index(signature)
    return HUB[i:HUB.index("\n}\n", i) + 3]


out = compile_run("routed", r'''
#include "protocol.h"
#include "recall_guard.h"
#include "tx_queue.h"
#include <cstdio>
#include <cstdlib>
#define MSG_DONTWAIT 0
struct Client { bool connected() { return true; } int fd() { return 7; } };
struct SatSlot { bool active; Client client; };
static SatSlot _sat[2] = {{true, {}}, {true, {}}};
static int8_t  _mount_sat[NUM_MOUNTS] = {-1, 1, -1, -1, -1};
static RecallGuard _recall;
static void say(const char *how, const uint8_t *b, size_t n) {
    printf("%s ", how);
    for (size_t i = 0; i < n; i++) printf("%02x", b[i]);
    puts("");
}
static long send(int, const void *b, size_t n, int) { say("satellite", (const uint8_t *)b, n); return (long)n; }
static void espnow_send_if_present(int, const uint8_t *raw, uint16_t len) { say("radio", raw, len); }
''' + fn("static void send_to_mount_routed(") + r'''
int main() {
    const uint8_t head[11]  = {1, 44, 0xFF, 0x88, 0, 0, 0, 0, 2, 3, 0x03};
    const uint8_t all[11]   = {1, 44, 0xFF, 0x88, 0, 0, 0, 0, 2, 3, 0x0F};
    uint8_t raw[PKT_BUF_SIZE + 4];
    for (int i = 0; i < 2; i++) {
        send_to_mount_routed(i, raw, build_packet(raw, (uint8_t)(i + 1), 0x1234, CMD_JOG, head, 11));
        say("want", raw, build_packet(raw, (uint8_t)(i + 1), 0x1234, CMD_JOG, all, 11));
        rg_status(&_recall, i, STATE_IDLE, false, 0);
        uint16_t n = build_packet(raw, (uint8_t)(i + 1), 0x1234, CMD_JOG, head, 11);
        send_to_mount_routed(i, raw, n);
        say("want", raw, n);
        n = build_packet(raw, (uint8_t)(i + 1), 0x1234, CMD_PING, nullptr, 0);
        send_to_mount_routed(i, raw, n);
        say("want", raw, n);
    }
}
''').split("\n")
pairs = [(out[i].split(), out[i + 1].split()) for i in range(0, len(out) - 1, 2)]
assert [a[0] for a, _ in pairs] == ["radio"] * 3 + ["satellite"] * 3, pairs
for (_, sent), (_, want) in pairs:
    assert sent == want, f"sent {sent}, should be {want}"
print("   a mount travelling gets the all-axis jog, its number, sequence and checksum\n"
      "   right, by radio and by satellite; at rest, the jog as it came   OK")

# Where it is called from.  Every frame to a mount passes send_to_mount_routed(),
# and every command marks the guard before it goes.
code = re.sub(r"//.*", "", HUB)
assert len(re.findall(r"\bespnow_send_if_present\(", code)) == 2 and "espnow_send_if_present(idx, raw, len);" in \
    fn("static void send_to_mount_routed("), "something sends to a mount by radio past send_to_mount_routed()"
for f, before in (("static void ui_send_to_mount(uint8_t mount_id, CmdType cmd,\n                              const uint8_t *payload, uint8_t plen, uint8_t src) {",
                   ("broadcast_to_mounts_routed(", "send_to_mount_routed(")),
                  ("static void forward_to_mounts(const ParsedPacket &pkt, uint8_t src, uint32_t ws_client) {",
                   ("broadcast_to_mounts_routed(", "send_to_mount_routed("))):
    body = re.sub(r"//.*", "", fn(f))
    assert "rg_command(&_recall," in body, f"{f[:40]}…: a command goes without the guard knowing"
    for b in before:
        assert body.index("rg_command(&_recall,") < body.index(b), "the guard is told after the command has gone"
st = re.sub(r"//.*", "", fn("static void process_status_for_display(const RelayMsg &msg, const ParsedPacket &pkt) {"))
assert re.search(r"rg_status\(&_recall, msg\.src_idx, state,\s*pkt\.payload_len > STATUS_RUN_BYTE &&\s*"
                 r"\(pkt\.payload\[STATUS_RUN_BYTE\] & STATUS_RUN_POSITIONS\),\s*millis\(\)\);", st), \
    "the guard no longer hears each STATUS, or whether the mount is running its positions"
print("   told of every command before it goes and of every STATUS   OK")

# ---- 5. it is enough, on a mount that has not been flashed -----------------------------------------
print("\n5. the guard and the mount's old motion code:")
MAIN = r'''
#include "rig.h"
#include "recall_guard.h"
#include "pos_run.h"
#include <deque>
#include <vector>
typedef std::vector<uint8_t> Bytes;
static uint32_t ms_now() { return (uint32_t)std::llround(g_now * 1e3); }

// A recall that lands on a moving slider ran on past its target under that code,
// by up to this much past the end of the rail.  A fault of its own, which the
// guard has no part in: so the random tests let the slider stop first.
static double DIP_MM = 25;

static Bytes jog(int16_t p, int16_t t, int16_t s, int16_t z, uint8_t mask, uint8_t preset = 4) {
    Bytes b;
    for (int16_t v : {p, t, s, z}) { b.push_back((uint8_t)((uint16_t)v >> 8)); b.push_back((uint8_t)v); }
    b.push_back(preset); b.push_back(preset); b.push_back(mask);
    return b;
}
static int16_t be16(const Bytes &p, int i) { return (int16_t)((p[i] << 8) | p[i + 1]); }

// One mount with the hub in front of it: commands and STATUS each take a while
// to cross and arrive in order, the mount's bridge passes a STATUS on when it
// changes or every 5 s, and runs the stored positions itself.
struct Loop {
    Rig r;
    RecallGuard g = {};
    PosRun run = {};
    bool guard;
    std::function<uint32_t()> lag;
    struct Frame { uint32_t at; uint8_t cmd; Bytes p; };
    std::deque<Frame> down, up;
    uint32_t downAt = 0, upAt = 0, toldAt = 0, ticks = 0;
    Bytes told;
    double slot[4][4] = {{0, 0, 40, 500}, {30, 10, 400, 6000}, {-25, -8, 760, 15000}, {10, 5, 200, 3000}};
    int changed = 0;                                   // jogs the guard rewrote
    double lowMm = 0, highMm = 0;                      // the furthest the slider has been
    Loop(bool on, std::function<uint32_t()> l) : guard(on), lag(l) {}

    void send(uint8_t cmd, Bytes p = {}) {             // as the hub does: forward_to_mounts(), send_to_mount_routed()
        if (guard) {
            rg_command(&g, 1, cmd, p.data(), (uint16_t)p.size(), ms_now());
            uint8_t out[RG_JOG_LEN];
            if (cmd == CMD_JOG && rg_jog(&g, 0, p.data(), (uint16_t)p.size(), out)) { p.assign(out, out + RG_JOG_LEN); changed++; }
        }
        downAt = std::max(downAt, ms_now() + lag());
        down.push_back({downAt, cmd, p});
    }
    void recall(int s) { send(CMD_GOTO_SLOT, {(uint8_t)s, 4, 4}); }

    void go(int s) {                                   // the Teensy's CMD_GOTO_SLOT
        r.recall(slot[s][0], slot[s][1], slot[s][2], slot[s][3], 4);
    }
    void bridge(const Frame &f) {                      // the mount's bridge, then its Teensy
        if (f.cmd == CMD_START_RUN) { uint8_t first = pos_run_start(&run, 0x0F, ms_now()); if (first != 0xFF) go(first); return; }
        if (f.cmd == CMD_STOP_RUN)  { pos_run_stop(&run); return; }
        if (f.cmd == CMD_E_STOP || f.cmd == CMD_GOTO_SLOT || (f.cmd == CMD_JOG && jog_moves(f.p.data(), (uint16_t)f.p.size())))
            pos_run_stop(&run);
        if (f.cmd == CMD_E_STOP) r.m->emergencyStop();
        if (f.cmd == CMD_GOTO_SLOT) go(f.p[0]);
        if (f.cmd == CMD_JOG) {
            int16_t p = be16(f.p, 0), t = be16(f.p, 2), s = be16(f.p, 4), z = be16(f.p, 6);
            if (f.p[10] == 0x03)      r.m->jogPanTilt(p, t, f.p[8]);
            else if (f.p[10] == 0x0C) r.m->jogSliderZoom(s, z, f.p[9]);
            else                      r.m->jog(p, t, s, z, f.p[8], f.p[9]);
        }
    }
    uint16_t at() const {                              // STATUS: which stored positions the mount is standing at
        double near[4] = {0.3, 0.3, 1, 40};
        uint16_t m = 0;
        for (int s = 0; s < 4; s++) {
            bool there = true;
            for (int a = 0; a < 4; a++) there = there && std::fabs(r.at(a) - slot[s][a]) < near[a];
            if (there) m |= (uint16_t)(1u << s);
        }
        return m;
    }
    void ms(uint32_t n, const std::function<void()> &each = nullptr) {
        for (uint32_t i = 0; i < n; i++) {
            if (each && i % 50 == 0) each();           // a client sends 20 jogs a second
            while (!down.empty() && down.front().at <= ms_now()) { bridge(down.front()); down.pop_front(); }
            r.pass();                                  // a millisecond
            lowMm = std::min(lowMm, r.at(2)); highMm = std::max(highMm, r.at(2));
            if (++ticks % 100 == 0) {
                uint8_t next = 0xFF;
                if (pos_run_on_status(&run, r.m->getState(), 0x0F, at(), ms_now(), &next) == PR_GOTO) go(next);
                Bytes s = {(uint8_t)r.m->getState(), (uint8_t)run.active};
                if (s != told || ms_now() - toldAt >= 5000) {
                    told = s; toldAt = ms_now();
                    upAt = std::max(upAt, ms_now() + std::min<uint32_t>(lag(), 300));
                    up.push_back({upAt, CMD_STATUS, s});
                }
            }
            while (!up.empty() && up.front().at <= ms_now()) { rg_status(&g, 0, up.front().p[0], up.front().p[1], ms_now()); up.pop_front(); }
        }
    }
    // Turning, and nothing will ever stop it.  (A recall under way has its axes in
    // hand, however long that code takes over it.)
    bool loose() const { return r.turning() && r.m->getState() != STATE_MOVING_TO_POS; }
    bool sliding() const { return r.turning(2) && r.m->getState() != STATE_MOVING_TO_POS; }
    void show(const char *name) { r.show(name); printf("{\"name\":\"%s: all of it\",\"changed\":%d,\"low\":%.1f,\"high\":%.1f}\n", name, changed, lowMm, highMm); }
};

static uint32_t quick() { return 8; }

static void scenes(bool on) {
    auto pick = [](Loop &l) {                          // the head swings on to someone, and holds
        int n = 0;
        l.ms(3000, [&] { l.send(CMD_JOG, jog((int16_t)std::max(0, 300 - 8 * n++), 0, 0, 0, 0x03)); });
        l.send(CMD_JOG, jog(0, 0, 0, 0, 0x03));
        l.ms(28000);
    };
    { Loop l(on, quick); l.ms(200); l.recall(1); l.ms(2000); pick(l); l.show("picked during a recall"); }
    { Loop l(on, quick); l.ms(200); l.recall(1); pick(l); l.show("picked at the same moment"); }
    { Loop l(on, quick); l.ms(200); l.recall(1); l.ms(2000); l.g = {}; pick(l); l.show("picked just after a hub restart"); }
    { Loop l(on, quick); l.ms(200); l.recall(1); l.ms(2000); l.send(CMD_JOG, jog(0, 0, 0, 0, 0x03)); l.ms(28000); l.show("a stop during a recall"); }
    { Loop l(on, quick); l.ms(200); l.send(CMD_START_RUN); l.ms(9000); pick(l); l.show("picked during a run"); }
    { Loop l(on, quick); l.ms(200);                    // no recall anywhere: a person followed while the stick slides the rail
      l.ms(4000, [&] { l.send(CMD_JOG, jog(100, 0, 0, 0, 0x03)); l.send(CMD_JOG, jog(0, 0, 500, 0, 0x0C)); });
      l.send(CMD_JOG, jog(0, 0, 0, 0, 0x03)); l.send(CMD_JOG, jog(0, 0, 0, 0, 0x0C)); l.ms(3000); l.show("followed on a slide by hand"); }
}

static void fuzz(bool on, int runs, uint32_t seed) {
    auto rnd = [&]() { seed = seed * 1103515245u + 12345u; return (seed >> 16) & 0x7fff; };
    auto vel = [&]() { return rnd() % 4 == 0 ? (int16_t)0 : (int16_t)((int)(rnd() % 2001) - 1000); };
    int bad = 0, changed = 0;
    for (int n = 0; n < runs; n++) {
        // Mostly quick, now and then as slow as the hub's own queue lets a frame wait.
        Loop l(on, [&]() -> uint32_t { return rnd() % 12 == 0 ? rnd() % 400 : 2 + rnd() % 40; });
        l.ms(rnd() % 400);
        std::string log;
        char b[100];
        for (int k = 0, steps = 3 + rnd() % 9; k < steps; k++) {
            int what = rnd() % 11;
            uint32_t ms = 20 + rnd() % 1800;
            for (int t = 0; what < 5 && t < 5 && (l.sliding() || !l.down.empty()); t++) {
                l.send(CMD_JOG, jog(0, 0, 0, 0, 0x0C));
                l.ms(500);
            }
            if (what < 4)       { int s = rnd() % 4; l.recall(s); l.ms(ms); snprintf(b, sizeof b, " recall %d +%u", s, ms); }
            else if (what == 4) { bool go = rnd() % 3; l.send(go ? CMD_START_RUN : CMD_STOP_RUN); l.ms(ms); snprintf(b, sizeof b, " run %d +%u", go, ms); }
            else if (what == 5) { l.send(CMD_E_STOP); l.ms(ms); snprintf(b, sizeof b, " estop +%u", ms); }
            else {
                uint8_t mask = what < 8 ? 0x03 : what < 10 ? 0x0C : 0x0F;
                Bytes j = jog(vel(), vel(), vel(), vel(), mask);
                l.ms(ms, [&] { l.send(CMD_JOG, j); });
                if (rnd() % 4) l.send(CMD_JOG, jog(0, 0, 0, 0, mask));       // most let go with a stop, some just go quiet
                snprintf(b, sizeof b, " jog %02x +%u", mask, ms);
            }
            log += b;
        }
        l.send(CMD_STOP_RUN);
        for (int s = 0; s < 20 && (s < 3 || l.r.turning()); s++) l.ms(1000);
        changed += l.changed;
        if (l.loose() || std::max(l.highMm - RAIL_MM, -l.lowMm) > DIP_MM) {
            if (++bad <= 3 && on) fprintf(stderr, "   run %d: %s, slider %.0f..%.0f mm:%s\n", n, l.loose() ? "still turning" : "in hand", l.lowMm, l.highMm, log.c_str());
        }
    }
    printf("{\"name\":\"fuzz\",\"runs\":%d,\"changed\":%d,\"bad\":%d}\n", runs, changed, bad);
}

int main(int, char **argv) {                           // guard?, random sequences, seed, how far past the rail
    const bool on = atoi(argv[1]);
    DIP_MM = atof(argv[4]);
    scenes(on);
    fuzz(on, atoi(argv[2]), (uint32_t)atoi(argv[3]));
}
'''
JOBS, RUNS = 4, 250


def scene(got: dict, name: str) -> dict:
    d = {**got[name], **got[f"{name}: all of it"]}
    return {**d, "pan": d["at"][0], "slider": d["at"][2]}


def check(got: list) -> None:
    """The scenes and the random sequences, with the guard on."""
    for name in ("picked during a recall", "picked at the same moment", "picked just after a hub restart", "picked during a run"):
        d = scene(got[0], name)
        assert not d["turning"] and d["state"] == STILL, f"{name}: not at rest half a minute later: {d}"
        assert -1 <= d["low"] and d["high"] <= 801, f"{name}: the slider left its rail: {d}"
        assert d["changed"] > 0, f"{name}: the guard changed nothing: {d}"
    assert scene(got[0], "picked during a recall")["pan"] > 6, f"the pick did not turn the head: {got[0]['picked during a recall']}"
    d = scene(got[0], "a stop during a recall")
    assert not d["turning"] and abs(d["slider"] - 400) < 1 and abs(d["pan"] - 30) < 0.5, \
        f"a tracker's stop, which asks for nothing, ended the recall: {d}"
    d = scene(got[0], "followed on a slide by hand")
    assert d["changed"] == 0 and d["slider"] > 20 and d["pan"] > 0.5, \
        f"with no recall about, the stick and the tracker must not touch each other: {d}"
    bad, changed = (sum(g["fuzz"][k] for g in got) for k in ("bad", "changed"))
    assert bad == 0, f"{bad} of {len(got) * RUNS} sequences left an axis turning or ran off the rail (above)"
    assert changed > 5 * len(got) * RUNS, f"the guard hardly came into it: {changed} jogs changed"


now = build(TMP, "flashed", MAIN)
jobs = [(now, 1, RUNS, 20261221 + k, 0.01) for k in range(2)]
tree = old_motion(TMP)
if tree:
    old = build(TMP, "hubloop", MAIN, tree=tree)
    jobs += [(old, 1, RUNS, 20261221 + k, 25) for k in range(JOBS)] + [(old, 0, RUNS, 20261221, 25)]
got = run_all(jobs)
if tree is None:
    print("   skipped: this copy has no history to take that code from")
else:
    check(got[2:-1])
    print(f"   a person picked during a recall, at the same moment as one, during a run, just\n"
          f"   after a hub restart: all four axes come to rest, the slider on its rail; a stop\n"
          f"   lets the recall finish; with no recall about, nothing is changed\n"
          f"   {JOBS * RUNS} random sequences over a radio with random delays: none runs away   OK")
    d = scene(got[-1], "picked during a recall")
    assert d["turning"] and d["slider"] > 900, f"without the guard this no longer runs away: can the test show it? {d}"
    assert got[-1]["fuzz"]["bad"] > RUNS // 12, f"without the guard the random sequences find almost nothing: {got[-1]['fuzz']}"
    print(f"   without the guard: the slider at {d['slider']:.0f} mm of an 800 mm rail and still going, and\n"
          f"   {got[-1]['fuzz']['bad']} of {RUNS} random sequences run away   OK")
check(got[:2])
print(f"   and a mount flashed since, behind the guard: the same, and not a hundredth of a\n"
      f"   millimetre past the rail in {2 * RUNS} random sequences   OK")

shutil.rmtree(TMP, ignore_errors=True)
print("\nALL CHECKS PASSED")
