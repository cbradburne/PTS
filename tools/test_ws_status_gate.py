"""A mount's STATUS reaches the web app at the same rate as before, but is never lost.

SET a position on the iPad (2026-10-14) and its border stayed red, "stored,
not here", for 5 s before turning green, where the PC app went green at once.
The mount's store sends a STATUS at once with the old at-position bits, and the
corrected one follows 100 ms later.  The hub (and the satellite, copying it)
let one STATUS per mount through to web-app clients every 200 ms and DROPPED
the rest.  That was harmless while the mount streamed STATUS at 10 Hz, but the
mount's bridge now sends one only on a change, plus a 5 s refresh.  So the
correction was dropped, and the refresh was the next word.  The PC, not
throttled, had both.

  1. shared/ws_status_gate.h, compiled here under the address sanitizer: the
     store's correction arrives within the window and goes when it ends; the
     newest of several held wins; one that passes retires anything held; in a
     jog's hush the window is a second, not endless (2026-12-21: the multicam
     tracker's jogs never stop, and the phones heard nothing); a hush can only
     slow STATUS down; mounts are independent; a
     clock stamp a moment ahead is not a 49-day age; the rate is still at most
     one per window, and the last word always arrives;
  2. the hub: STATUS through the gate, held when it cannot go, released every
     loop, the jog hush a second;
  3. the satellite: the same gate, released every loop;
  4. the mount: the store's own STATUS already says it is at the slot, so
     there is no red to correct (from the Teensy flash after 2026-10-14).

Run directly, or via tools/run_tests.sh.
"""
import os, pathlib, re, shutil, subprocess, sys, tempfile
REPO = pathlib.Path(__file__).resolve().parent.parent
SHARED = REPO / "firmware/shared"
HUB = (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text()
SAT = (REPO / "firmware/esp32_satellite/esp32_satellite.ino").read_text()

DRIVER = r"""
#include <cstdio>
#include <cstring>
#include <cstdint>
#include "ws_status_gate.h"

int main() {
    WsStatusGate<5, 64> *g = new WsStatusGate<5, 64>(200, 1000);
    char op[16];
    while (scanf("%15s", op) == 1) {
        unsigned m, now, hush, b, n;
        if (!strcmp(op, "admit")) {                 // admit m now hush
            if (scanf("%u %u %u", &m, &now, &hush) != 3) return 1;
            printf("%d\n", (int)g->admit(m, now, hush != 0));
        } else if (!strcmp(op, "hold")) {           // hold m byte len
            if (scanf("%u %u %u", &m, &b, &n) != 3) return 1;
            uint8_t f[300];
            for (unsigned i = 0; i < n && i < sizeof(f); i++) f[i] = (uint8_t)(b + i);
            printf("%d\n", (int)g->hold(m, f, (uint16_t)n));
        } else if (!strcmp(op, "offer")) {          // what the hub and satellite do
            if (scanf("%u %u %u %u", &m, &now, &hush, &b) != 4) return 1;
            uint8_t f[20];
            for (unsigned i = 0; i < sizeof(f); i++) f[i] = (uint8_t)(b + i);
            if (g->admit(m, now, hush != 0))   printf("go %u\n", b);
            else if (g->hold(m, f, sizeof(f))) printf("held\n");
            else                              printf("go %u\n", b);   // cannot hold: send
        } else if (!strcmp(op, "due")) {            // due m now hush -> 1 first-byte len | 0
            if (scanf("%u %u %u", &m, &now, &hush) != 3) return 1;
            uint8_t out[64]; uint16_t len = 0;
            if (g->due(m, now, hush != 0, out, &len)) printf("1 %u %u\n", out[0], len);
            else printf("0\n");
        } else if (!strcmp(op, "gate")) {           // gate window hush_window -> what it kept
            unsigned w, hw;
            if (scanf("%u %u", &w, &hw) != 2) return 1;
            delete g;
            g = new WsStatusGate<5, 64>(w, hw);
            printf("%u %u\n", (unsigned)g->window_ms, (unsigned)g->hush_window_ms);
        } else return 2;
    }
    delete g;
    return 0;
}
"""

tmp = pathlib.Path(tempfile.mkdtemp())
(tmp / "d.cpp").write_text(DRIVER)
cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
assert cxx, "no C++ compiler on this machine"
base = [cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(SHARED),
        "-o", str(tmp / "d"), str(tmp / "d.cpp")]
r = subprocess.run(base[:1] + ["-fsanitize=address,undefined", "-g"] + base[1:],
                   capture_output=True, text=True)
sanitized = r.returncode == 0
if not sanitized:
    r = subprocess.run(base, capture_output=True, text=True)
assert r.returncode == 0, "shared/ws_status_gate.h does not compile:\n" + r.stderr


def run(script: str) -> list[str]:
    p = subprocess.run([str(tmp / "d")], input=script, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0 and "Sanitizer" not in p.stderr, f"the gate crashed:\n{p.stderr[-1500:]}"
    return p.stdout.split("\n")[:-1]


# ---- 1. the gate ----------------------------------------------------------------
print("1. shared/ws_status_gate.h, compiled here"
      + (" under the address sanitizer:" if sanitized else ":"))

# The store: its own STATUS (red) goes at once; the correction (green) 100 ms
# later is held, and goes when the window ends, 200 ms after the first.
out = run("admit 0 5000 0\n"           # red: goes
          "admit 0 5100 0\n"           # green: inside the window
          "hold 0 7 20\n"              # ...so held
          "due 0 5150 0\n"             # not yet
          "due 0 5200 0\n"             # now
          "admit 0 5250 0\n"           # the next: its window began at the release
          "due 0 5500 0\n")            # nothing left held: never twice
assert out[:3] == ["1", "0", "1"], f"the store's two STATUS went {out[:3]}, want go, hold"
assert out[3] == "0", "a held STATUS went before its window ended: the rate is not kept"
assert out[4] == "1 7 20", f"the held correction did not go when the window ended: {out[4]}"
assert out[5] == "0", \
    "a STATUS 50 ms after a release went at once: the release did not restart the window"
assert out[6] == "0", "a held STATUS went twice"
print("   the store: red at once, the green held, sent 200 ms after the red, once; "
      "the window restarts there")

# Several held: only the newest goes.
out = run("admit 1 6000 0\nadmit 1 6050 0\nhold 1 10 20\nadmit 1 6100 0\nhold 1 20 20\n"
          "due 1 6200 0\n")
assert out[-1] == "1 20 20", f"an older held STATUS went instead of the newest: {out[-1]}"
print("   of several held, the newest goes")

# One that passes on its own retires anything held: no stale re-send after it.
out = run("admit 2 7000 0\nadmit 2 7050 0\nhold 2 30 20\nadmit 2 7300 0\ndue 2 7400 0\n"
          "due 2 7600 0\n")
assert out[3] == "1", "a STATUS after the window was held instead of going"
assert out[4:] == ["0", "0"], \
    f"a STATUS held BEFORE a newer one went was sent after it: {out[4:]} (stale state)"
print("   one that goes on its own retires the older held one")

# The jog's hush: the window is a second, not endless.  The newest goes once a
# second while the jogs go on, and the ordinary window is back when they stop.
out = run("admit 3 8000 0\n"                  # goes
          "admit 3 8300 1\nhold 3 40 20\n"    # a jog has the radio, 300 ms on: held
          "due 3 8500 1\ndue 3 8999 1\n"      # under a second: still held
          "due 3 9000 1\n"                    # a second: goes, though the jogs go on
          "admit 3 9100 1\nhold 3 41 20\n"    # held again
          "due 3 9300 0\n"                    # the jogs stopped: 300 ms is past the 200 ms window
          "admit 3 10400 1\n")                # jogs again, 1.1 s after the last went: at once
assert out[1] == "0", "a STATUS 300 ms after the last went while a jog had the radio"
assert out[3:5] == ["0", "0"], "a held STATUS went under a second after the last, while a jog had the radio"
assert out[5] == "1 40 20", \
    f"a held STATUS did not go a second after the last while the jogs went on ({out[5]}):\n" \
    "    the multicam tracker's jogs never stop, so the phones would hear nothing and grey every mount"
assert out[6] == "0" and out[8] == "1 41 20", \
    f"once the jogs stopped, the ordinary 200 ms window did not come back: {out[6:9]}"
assert out[9] == "1", "a STATUS a second after the last was held while a jog had the radio: it goes at once"
print("   while a jog has the radio, one a second, the newest; the 200 ms window when it stops")

# A long follow: 10 Hz for 10 s, every one in a hush, then the hush lifts.
script = []
for i in range(100):
    t = 40000 + i * 100
    script.append(f"offer 4 {t} 1 {i}")
    script.append(f"due 4 {t + 50} 1")
script.append("due 4 50200 0")
out = run("\n".join(script) + "\n")
went = []
for i in range(100):
    t = 40000 + i * 100
    o, d = out[2 * i], out[2 * i + 1]
    if o.startswith("go"):
        went.append((t, int(o.split()[1])))
    if d.startswith("1"):
        went.append((t + 50, int(d.split()[1])))
if out[-1].startswith("1"):
    went.append((50200, int(out[-1].split()[1])))
gaps = [b[0] - a[0] for a, b in zip(went, went[1:])]
assert len(went) >= 10 and max(gaps[:-1]) <= 1050, \
    f"in a 10 s hush, {len(went)} went, largest gap {max(gaps)} ms: want about one a second"
assert min(gaps) >= 1000 or (min(gaps[:-1]) >= 1000 and gaps[-1] >= 200), \
    f"two STATUS {min(gaps)} ms apart in a hush: the second's window was not kept"
assert went[-1][1] == 99, f"the last STATUS to go was #{went[-1][1]}, not the final #99"
print(f"   a 10 Hz stream through a 10 s hush: {len(went)} sent, a second apart, the final among them")

# A hush only ever slows STATUS: a hush window under the window, or none (the
# satellite, which never hushes), is the window.
out = run("gate 200 50\ngate 200 0\ngate 200 1000\n")
assert out == ["200 200", "200 200", "200 1000"], f"the gate's windows: {out}"
out = run("gate 200 0\nadmit 0 1000 0\nadmit 0 1250 1\n")
assert out[1:] == ["1", "1"], "with no hush window, a hush held a STATUS past the ordinary window"
print("   a hush window under the window, or none, is the window: a hush never speeds STATUS up")

# Mounts are independent.
out = run("admit 0 9000 0\nadmit 1 9000 0\nadmit 0 9050 0\nhold 0 50 20\nadmit 4 9060 0\n")
assert out == ["1", "1", "0", "1", "1"], f"one mount's window held another's: {out}"
print("   each mount has its own window")

# A stamp a moment ahead of the clock (another task's millis()) is age 0, not
# 49 days: it must not release early.
out = run("admit 0 9000 0\nadmit 0 9050 0\nhold 0 60 20\ndue 0 8999 0\n")
assert out[-1] == "0", "a stamp a moment ahead of the clock read as 49 days: released at once"
print("   a clock stamp a moment ahead is age 0, not a 49-day wrap")

# Can't hold it: the caller must be told, and send it rather than lose it.
out = run("hold 0 70 65\nhold 9 70 20\nadmit 9 1000 0\n")
assert out == ["0", "0", "1"], f"an unholdable STATUS was not reported as such: {out}"
print("   too long to hold, or no such mount: says so, so it is sent, not lost")

# The rate, and the last word: a STATUS that changes at 10 Hz for 10 s, offered
# the way the hub and the satellite offer it, with the loop releasing between.
script = []
for i in range(100):
    t = 20000 + i * 100
    script.append(f"offer 0 {t} 0 {i}")
    script.append(f"due 0 {t + 50} 0")
script.append("due 0 31000 0")
out = run("\n".join(script) + "\n")
went = []                                        # (time, which) of every STATUS sent
for i in range(100):
    t = 20000 + i * 100
    o, d = out[2 * i], out[2 * i + 1]
    if o.startswith("go"):
        went.append((t, int(o.split()[1])))
    if d.startswith("1"):
        went.append((t + 50, int(d.split()[1])))
if out[-1].startswith("1"):
    went.append((31000, int(out[-1].split()[1])))
gaps = [b[0] - a[0] for a, b in zip(went, went[1:])]
assert min(gaps) >= 200, f"two STATUS {min(gaps)} ms apart: the 200 ms window was not kept"
assert went[-1][1] == 99, \
    f"the last STATUS to go was #{went[-1][1]}, not the final #99: the end state was lost"
print(f"   a 10 Hz stream for 10 s: {len(went)} sent, never closer than 200 ms, "
      f"and the final one among them")

# ---- 2. the hub -------------------------------------------------------------------
print("\n2. the hub:")
flat = re.sub(r"\s+", " ", HUB)
assert "_ws_status_ms" not in HUB, "the old drop-only throttle is still in the hub"
assert '#include "../shared/ws_status_gate.h"' in HUB
assert "static WsStatusGate<NUM_MOUNTS, WS_STATUS_MAX> _ws_gate(WS_STATUS_INTERVAL_MS, WS_JOG_STATUS_MS);" in HUB, \
    "the hub's gate must be built with the jog window (tools/test_ws_jog_status.py)"
assert re.search(r"if \(pkt\.cmd == CMD_STATUS\) \{ uint32_t t = millis\(\); "
                 r"bool hush = clock_age_ms\(t, _ws_last_jog_ms\) < WS_JOG_HUSH_MS; "
                 r"if \(!_ws_gate\.admit\(msg\.src_idx, t, hush\)\) \{", flat), \
    "the hub's STATUS must go through the gate, with the jog hush"
assert re.search(r"if \(_ws_gate\.hold\(msg\.src_idx, sb, sn\)\) ws_send = false;", flat), \
    "a STATUS the gate cannot hold must still be sent: never lost"
rel = HUB[HUB.find("// ---- A STATUS the gate held back goes"):HUB.find("MARK(SEC_RELAY);")]
assert re.search(r"if \(_ws_gate\.due\(i, t, hush, sb, &sn\)\) _ws\.binaryAll\(sb, \(size_t\)sn\);", rel) \
    and "clock_age_ms(t, _ws_last_jog_ms) < WS_JOG_HUSH_MS" in rel, \
    "the hub must release a held STATUS every loop, hush and all"
print("   STATUS through the gate, held when it cannot go, released every loop")

# ---- 3. the satellite ---------------------------------------------------------------
print("\n3. the satellite:")
assert "_ws_status_ms" not in SAT, "the old drop-only throttle is still in the satellite"
assert '#include "../shared/ws_status_gate.h"' in SAT
fn = SAT[SAT.find("static bool ws_should_send("):SAT.find("static void ws_release_held()")]
assert "if (_ws_gate.admit(mid - 1, millis(), false)) return true;" in fn and \
    "return !_ws_gate.hold(mid - 1, f, len);" in fn, \
    "the satellite's STATUS must go through the gate, and be sent if it cannot be held"
assert re.search(r"if \(_ws_gate\.due\(i, t, false, sb, &sn\) && _ws\.count\(\)\) ws_queue\(sb, sn\);", SAT), \
    "the satellite must queue a held STATUS when its window ends"
assert re.search(r"drain_hub_to_ws\(\);\s*ws_release_held\(\);", SAT), \
    "the satellite must release held STATUS every loop"
print("   the same gate, released every loop")

# ---- 4. the mount ---------------------------------------------------------------------
print("\n4. the mount:")
TEENSY = (REPO / "firmware/teensy41_mount/teensy41_mount.ino").read_text()
store = TEENSY[TEENSY.find("case CMD_STORE_POS: {"):TEENSY.find("case CMD_GOTO_SLOT: {")]
assert store, "CMD_STORE_POS's handler is gone"
i_occ, i_at, i_send = (store.find("_slot_occupied |= (1u << slot);"),
                       store.find("update_slot_at_mask();"), store.find("send_status();"))
assert -1 not in (i_occ, i_at, i_send) and i_occ < i_at < i_send, \
    "the store must mark the slot, then work out what the mount is at, then report:\n" \
    "    reported first, its STATUS says 'stored, not here' and a red border waits\n" \
    "    for the next STATUS to turn green"
print("   the store's STATUS already says the mount is at the slot")

print("\nALL CHECKS PASSED")
