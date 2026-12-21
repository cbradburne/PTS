"""While someone jogs, the web app still hears from every mount, once a second.

The hub shares one radio between its Wi-Fi and ESP-NOW.  While a jog from a
browser or OSC has it (the "hush": until 200 ms after the last jog), the hub
sends the browsers less.  Until 2026-12-21 the hush held back EVERY mount's
STATUS and every camera report until it lifted.  A phone's jog ends.  The
multicam tracker's do not while it follows someone: it moves cameras for
minutes.  So the phones heard nothing, and the web app greys out a mount after
16 s without a STATUS.  The phones join the hub's own Wi-Fi, so that is the
path that has to keep talking: once a second per mount, and once a second per
camera setting.

Compiled here from the hub's own source, with the hub's own numbers:
  1. the numbers: the jog window a second, and a phone's longest silence (a
     still mount's 5 s refresh plus that second), twice over for a lost frame,
     inside the web app's 16 s;
  2. a minute's follow at the tracker's 84 ms between jogs, with
     shared/ws_status_gate.h fed as the hub feeds it: the phone hears the
     moving mount once a second and never closer, the still one at each
     refresh, and the final STATUS when the jogs stop;
  3. the camera reports, cam_ws_due() lifted out of the hub: focus hunting
     through the follow reaches the phone once a second, and the value it
     settles on arrives; a recording starting reaches it at once; a phone that
     joins mid-follow gets every setting on the mount's next replay; with no
     jogs, the 200 ms rule as before; with no browser, nothing;
  4. a phone that drops while jogs have the radio says so in the hub's log, in
     a line the PC app keeps.

Run directly, or via tools/run_tests.sh.
"""
import pathlib, re, shutil, subprocess, sys, tempfile
REPO = pathlib.Path(__file__).resolve().parent.parent
SHARED = REPO / "firmware/shared"
HUB = (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text()
WEB = (SHARED / "web_app.h").read_text()
PROTO_H = (SHARED / "protocol.h").read_text()


def define(name: str) -> str:
    """The hub's own #define line for `name`, without its comment."""
    m = re.search(rf"^#define\s+{name}\s+\S+", HUB, re.M)
    assert m, f"the hub has no #define {name}"
    return m.group(0)


def number(name: str) -> int:
    return int(re.sub(r"[UL]+$", "", define(name).split()[2]))


# ---- 1. the numbers -------------------------------------------------------------
print("1. the numbers:")
STATUS_MS, HUSH_MS, JOG_STATUS_MS = (number("WS_STATUS_INTERVAL_MS"), number("WS_JOG_HUSH_MS"),
                                     number("WS_JOG_STATUS_MS"))
assert (STATUS_MS, HUSH_MS) == (200, 200), \
    f"STATUS window {STATUS_MS} ms, jog hush {HUSH_MS} ms: this test was written for 200 and 200"
assert JOG_STATUS_MS == 1000, \
    f"WS_JOG_STATUS_MS is {JOG_STATUS_MS}: one STATUS a second per mount while a jog has the radio"
GATE = re.search(r"^static WsStatusGate<[^;]*;", HUB, re.M)
assert GATE and GATE.group(0) == \
    "static WsStatusGate<NUM_MOUNTS, WS_STATUS_MAX> _ws_gate(WS_STATUS_INTERVAL_MS, WS_JOG_STATUS_MS);", \
    "the hub's gate must be built with the jog window, or a hush holds STATUS for as long as it lasts"
web_timeout = int(re.search(r"const MOUNT_PRESENCE_TIMEOUT_MS = (\d+);", WEB).group(1))
refresh = int(re.search(r"#define MOUNT_STATUS_REFRESH_MS\s+(\d+)UL", PROTO_H).group(1))
worst = refresh + JOG_STATUS_MS             # a still mount: its refresh, then the jog window
assert 2 * worst < web_timeout, \
    f"a phone can wait {worst} ms for a still mount's STATUS during jogs; one lost frame makes it\n" \
    f"    {2 * worst} ms, past the web app's {web_timeout} ms, and the mount greys out"
print(f"   STATUS once a second per mount while a jog has the radio; a phone's longest\n"
      f"   wait {worst / 1000:.0f} s, {2 * worst / 1000:.0f} s with a frame lost, inside the web app's "
      f"{web_timeout / 1000:.0f} s   OK")

# ---- the hub's code, compiled ---------------------------------------------------------
cam_start = HUB.find("static const uint8_t CAM_WS_PARAMS[][2] = {")
fn = HUB.find("static bool cam_ws_due(")
cam_end = HUB.find("\n}\n", fn) + 3
assert -1 < cam_start < fn < cam_end, "cam_ws_due() and its table are not where this test looks"
CAM = HUB[cam_start:cam_end]

DRIVER = r"""
#include <cstdio>
#include <cstring>
#include <cstdint>
#include "clock_age.h"
#include "ws_status_gate.h"

#define NUM_MOUNTS   5
#define PKT_BUF_SIZE 256
struct WsStub { unsigned n = 0; unsigned count() const { return n; } };
static WsStub   _ws;
static uint32_t _ws_last_jog_ms = 0;
""" + "\n".join(define(n) for n in ("WS_STATUS_INTERVAL_MS", "WS_JOG_HUSH_MS",
                                    "WS_JOG_STATUS_MS", "WS_STATUS_MAX")) + "\n" + GATE.group(0) + "\n" \
    + CAM + r"""
static void put32(uint8_t *f, uint32_t v) { f[0] = v >> 24; f[1] = v >> 16; f[2] = v >> 8; f[3] = v; }
static uint32_t get32(const uint8_t *f) {
    return (uint32_t)f[0] << 24 | (uint32_t)f[1] << 16 | (uint32_t)f[2] << 8 | f[3];
}

int main() {
    char op[16];
    while (scanf("%15s", op) == 1) {
        unsigned m, t, cat, par, val;
        if (!strcmp(op, "jog")) {                  // jog t: a jog from a browser or OSC
            if (scanf("%u", &t) != 1) return 1;
            _ws_last_jog_ms = t;
        } else if (!strcmp(op, "status")) {        // status m t: mount m's STATUS, made at t,
            if (scanf("%u %u", &m, &t) != 2) return 1;   // taken as the relay loop takes it
            bool hush = clock_age_ms(t, _ws_last_jog_ms) < WS_JOG_HUSH_MS;
            uint8_t f[20] = {0};
            put32(f, t);
            if (_ws_gate.admit(m, t, hush) || !_ws_gate.hold(m, f, sizeof f))
                printf("S %u %u %u\n", m, t, t);
        } else if (!strcmp(op, "loop")) {          // loop t: the end of loop(), held ones released
            if (scanf("%u", &t) != 1) return 1;
            bool hush = clock_age_ms(t, _ws_last_jog_ms) < WS_JOG_HUSH_MS;
            uint8_t sb[WS_STATUS_MAX]; uint16_t sn;
            for (unsigned i = 0; i < NUM_MOUNTS; i++)
                if (_ws_gate.due(i, t, hush, sb, &sn)) printf("S %u %u %u\n", i, t, get32(sb));
        } else if (!strcmp(op, "cam")) {           // cam m cat par val t: a camera report
            if (scanf("%u %u %u %u %u", &m, &cat, &par, &val, &t) != 5) return 1;
            uint8_t p[12] = {0};
            p[0] = 255; p[1] = 8;
            p[4] = (uint8_t)cat; p[5] = (uint8_t)par;
            p[8] = (uint8_t)val; p[9] = (uint8_t)(val >> 8);
            if (cam_ws_due((int)m, p, sizeof p, t)) printf("C %u %u %u %u %u\n", m, cat, par, val, t);
        } else if (!strcmp(op, "clients")) {       // clients n: browsers connected
            if (scanf("%u", &_ws.n) != 1) return 1;
        } else if (!strcmp(op, "connect")) {       // a browser joins
            _ws_connects = _ws_connects + 1;
        } else return 2;
    }
    return 0;
}
"""

tmp = pathlib.Path(tempfile.mkdtemp())
(tmp / "d.cpp").write_text(DRIVER)
cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
assert cxx, "no C++ compiler on this machine"
base = [cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-Wno-unused-variable", "-Wno-unused-function",
        "-I", str(SHARED), "-o", str(tmp / "d"), str(tmp / "d.cpp")]
r = subprocess.run(base[:1] + ["-fsanitize=address,undefined", "-g"] + base[1:], capture_output=True, text=True)
sanitized = r.returncode == 0
if not sanitized:
    r = subprocess.run(base, capture_output=True, text=True)
assert r.returncode == 0, "the hub's STATUS gate and cam_ws_due() do not compile here:\n" + r.stderr


def run(lines: list[str]) -> list[str]:
    p = subprocess.run([str(tmp / "d")], input="\n".join(lines) + "\n", capture_output=True, text=True,
                       timeout=120)
    assert p.returncode == 0 and "Sanitizer" not in p.stderr, f"the harness crashed:\n{p.stderr[-1500:]}"
    return p.stdout.split("\n")[:-1]


T0, T1 = 10_000, 70_000     # a minute's follow
JOG_GAP = 84                # the tracker's median gap between moves (2026-12-21, headless Chrome)
LOOP = 10                   # loop() releases what the gate held


def gaps(ts):
    return [b - a for a, b in zip(ts, ts[1:])]


# ---- 2. STATUS through a follow ------------------------------------------------------
print("\n2. a minute's follow, STATUS"
      + (" (compiled under the address sanitizer):" if sanitized else ":"))
ev = [(t, 0, f"jog {t}") for t in range(T0, T1 + 1, JOG_GAP)]
ev += [(t, 1, f"status 0 {t}") for t in range(T0, T1 + 301, 100)]      # PTS 1 moves, 10 a second
ev += [(t, 1, f"status 1 {t}") for t in range(1234, T1 + 6000, 5000)]  # PTS 2 stands still: its refresh
ev += [(t, 2, f"loop {t}") for t in range(0, T1 + 6000, LOOP)]
ev.sort()
out = run([e[2] for e in ev])
sent = [tuple(map(int, line.split()[1:])) for line in out if line.startswith("S ")]   # (mount, at, made)
moving = [(at, made) for m, at, made in sent if m == 0]
still = [at for m, at, made in sent if m == 1]
during = [at for at, _ in moving if T0 <= at <= T1]
g = gaps(during)
assert len(during) >= 59 and max(g) <= JOG_STATUS_MS + LOOP, \
    f"through a minute of jogs the phone heard the moving mount {len(during)} times, longest gap\n" \
    f"    {max(g, default=60000)} ms: want about once a second (the old hush: never, and a grey mount at 16 s)"
assert min(g) >= JOG_STATUS_MS, \
    f"two STATUS {min(g)} ms apart while the jogs went on: the radio is not given its second"
assert max(gaps(still)) <= refresh + LOOP, \
    f"the still mount's refresh was held during the follow: gaps {sorted(set(gaps(still)))}"
assert moving[-1][1] == T1 + 300 and moving[-1][0] - moving[-1][1] <= STATUS_MS + LOOP, \
    f"the moving mount's final STATUS (made {T1 + 300}) went at {moving[-1]}: the phone shows where it\n" \
    "    stopped late, or never"
print(f"   the moving mount {len(during)} times in the minute, {min(g)}-{max(g)} ms apart; the still one\n"
      f"   at each {refresh / 1000:.0f} s refresh; the final STATUS {moving[-1][0] - moving[-1][1]} ms after "
      f"the mount sent it   OK")

# ---- 3. camera reports through a follow --------------------------------------------------
print("\n3. a minute's follow, camera reports (cam_ws_due() from the hub):")
KEYS = [(0, 0), (0, 2), (0, 3), (1, 2), (1, 14), (10, 1)]   # focus, aperture, iris, white balance, ISO,
cache = {k: 100 + i for i, k in enumerate(KEYS)}             # transport: what the mount replays
REPLAY = 300                                                  # CAM_REPLAY_MS: one cached report
ROUND = REPLAY * len(KEYS)
HUNT = (T0 + 5000, T0 + 25000)                                # autofocus hunting, every 130 ms
REC_AT, JOIN_AT = T0 + 30037, T0 + 40000
IDLE = [T1 + 1000, T1 + 1100, T1 + 1350]                      # focus moves with no jogs

acts = [(t, 0, "jog", None) for t in range(T0, T1 + 1, JOG_GAP)]
acts += [(t, 1, "focus", 2000 + i) for i, t in enumerate(range(HUNT[0], HUNT[1] + 1, 130))]
acts += [(REC_AT, 1, "rec", 2), (JOIN_AT, 1, "join", None)]
acts += [(t, 1, "focus", 5000 + i) for i, t in enumerate(IDLE)]
acts += [(t, 2, "replay", i % len(KEYS)) for i, t in enumerate(range(150, T1 + 5000, REPLAY))]
acts.sort(key=lambda a: (a[0], a[1]))
lines = ["clients 1", "connect"]
last_hunt = None
for t, _, what, arg in acts:
    if what == "jog":
        lines.append(f"jog {t}")
    elif what in ("focus", "rec"):
        k = (0, 0) if what == "focus" else (10, 1)
        cache[k] = arg
        lines.append(f"cam 0 {k[0]} {k[1]} {arg} {t}")
        if what == "focus" and t <= HUNT[1]:
            last_hunt = (t, arg)
    elif what == "join":
        lines.append("connect")
    else:
        k = KEYS[arg]
        lines.append(f"cam 0 {k[0]} {k[1]} {cache[k]} {t}")
out = run(lines)
cams = [tuple(map(int, line.split()[1:])) for line in out if line.startswith("C ")]   # (m, cat, par, val, t)
by_key: dict = {}
for _, c, p, v, t in cams:
    by_key.setdefault((c, p), []).append((t, v))

for k, xs in by_key.items():
    ts = [t for t, _ in xs]
    close = [(a, b) for a, b in zip(ts, ts[1:]) if b < T1 and b - a < JOG_STATUS_MS]
    assert not close, f"camera setting {k} went twice inside a second while the jogs went on: {close[:3]}"

focus = by_key[(0, 0)]
hunt = [t for t, _ in focus if HUNT[0] <= t <= HUNT[1]]
assert len(hunt) >= 18 and max(gaps(hunt)) <= JOG_STATUS_MS + 130, \
    f"focus hunting for 20 s during the follow reached the phone {len(hunt)} times, longest gap\n" \
    f"    {max(gaps(hunt), default=20000)} ms: want about once a second (the old hush: never)"
settled = [t for t, v in focus if v == last_hunt[1]]
assert settled and settled[0] - last_hunt[0] <= JOG_STATUS_MS + ROUND + LOOP, \
    f"the focus the camera settled on ({last_hunt[1]}, at {last_hunt[0]}) reached the phone at {settled}:\n" \
    "    a report skipped in the jog's second must go on the mount's next replay"
assert (REC_AT, 2) in by_key[(10, 1)], \
    f"recording started during the follow, and the phone was not told at once: {by_key[(10, 1)]}"
for k in KEYS:
    assert any(JOIN_AT <= t <= JOIN_AT + ROUND for t, _ in by_key[k]), \
        f"a phone that joined mid-follow did not get camera setting {k} on the mount's next replay"
idle = [t for t, v in focus if t >= T1 + HUSH_MS]
assert idle[:2] == [IDLE[0], IDLE[2]], \
    f"with the jogs over, focus moves at {IDLE} went at {idle[:3]}: want the first and the third\n" \
    "    (the second is 100 ms after the first, inside the 200 ms rule)"
out = run(["clients 1", "connect", "cam 0 0 0 7 5000", "clients 0", "cam 0 0 0 8 9000", "jog 9900",
           "cam 0 0 0 9 10000"])
assert out == ["C 0 0 0 7 5000"], f"with no browser connected, camera reports still went: {out}"
print(f"   focus hunting reached the phone {len(hunt)} times in 20 s, the value it settled on\n"
      f"   {settled[0] - last_hunt[0]} ms later; a recording start at once; a phone joining mid-follow got all\n"
      f"   {len(KEYS)} settings within a replay round; no jogs: the 200 ms rule; no browser: nothing   OK")

# ---- 4. a phone dropping under the jogs says so ------------------------------------------
print("\n4. the hub's log:")
ev_fn = HUB[HUB.find("static void on_ws_event("):HUB.find("#define HW_WDT_TIMEOUT_MS")]
disc = ev_fn[ev_fn.find("} else if (type == WS_EVT_DISCONNECT) {"):ev_fn.find("} else if (type == WS_EVT_DATA) {")]
m = re.search(r'if \(clock_age_ms\(millis\(\), _ws_last_jog_ms\) < WS_JOG_HUSH_MS\)\s*'
              r'Serial\.printf\("(WS client %u disconnected, during jogs\\n)", client->id\(\)\);\s*'
              r'else\s*Serial\.printf\("WS client %u disconnected\\n", client->id\(\)\);', disc)
assert m, "a browser that drops while jogs have the radio must say so: that is how a long follow\n" \
          "    shows whether the old phone drops came back with STATUS going once a second"
line = m.group(1).replace("%u", "7").replace("\\n", "\n").encode()
sys.path.insert(0, str(REPO / "pc_app"))
from comms import protocol as P
rd = P.PacketReader()
rd.feed(P.build_packet(1, P.Cmd.STATUS, bytes(12), seq=1) + line + P.build_packet(2, P.Cmd.STATUS, bytes(12), seq=2))
assert len(rd.packets()) == 2 and rd.text_lines() == ["WS client 7 disconnected, during jogs"], \
    "the PC app does not keep the hub's 'disconnected, during jogs' line (HUB SERIAL in comms.log)"
print("   'WS client N disconnected, during jogs' when jogs had the radio, and the PC app\n"
      "   keeps it between the hub's packets (HUB SERIAL in comms.log)   OK")

print("\nALL CHECKS PASSED")
