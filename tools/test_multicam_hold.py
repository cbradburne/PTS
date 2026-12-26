"""The hub's hold on the multicam tracker's cameras: firmware/shared/multicam_hold.h.

The tracker's jogs reach the hub as CMD_MC_JOG and go on to a mount only while
the hub holds that camera for it: taken by the tracker, moved by nobody else
since.  Any other move of the camera, from anywhere, releases it and the hub
says so.  The decisions are compiled and run here; where they are wired into
the hub is read from its source.

WHAT THIS TEST IS PROTECTING.

  every command decided     each command in shared/protocol.h is listed here as
                            taking a camera back from the tracker (a move) or not
                            (a speed, a setting, a question, a report...): a new
                            command fails this test until someone decides
  only a real move          a jog takes the camera only if it moves something
                            (jog_moves(), the test that ends a run): the PC's
                            speed-preset announcement and a screen's safety stop
                            are zero jogs and do not.  The PC app has the same list
                            (comms/protocol.py, sets_moving) for what still waits in
                            it when an E-STOP is pressed
  the jog that goes         the tracker's jog leaves the hub as the PC tracker's
                            CMD_JOG, byte for byte: pan and tilt clamped to
                            ±1000, slider and zoom 0, the axis mask 0x03, at the
                            pan/tilt preset it was worked out for (its size is a
                            share of that one's speed: at the mount's own, a
                            preset changed under it made the head lurch), or at
                            the mount's own when it names none
  the hold                  taken, it moves; moved by anyone else, it is let go
                            and said; the jogs already on their way are dropped,
                            and said again at most every MC_TELL_EVERY_MS (across
                            millis() wrapping); a stop for a camera not held is
                            dropped and never said; let go by the tracker, it is
                            not taken back by a jog
  two trackers              a camera is the one's that took it: another's pick is
                            refused and said, its jogs and its stops never reach
                            the mount, and its closing lets go only of its own;
                            a page that lost the hub and came back still has its
                            cameras; one that has gone from the hub without a
                            word does not keep them from the next
  a hub restart             a moving jog for a camera nobody has moved since the
                            hub started takes it back; one moved since does not
  CV Track's claim          the PC app's CV Track says it has a camera
                            (CMD_MC_PC_TRACK): the tracker's hold is let go at
                            once and said; a pick on it is refused and said, at
                            once, every time; renewed, nothing new; let go, or
                            not renewed for MC_PC_TRACK_LEASE_MS (across millis()
                            wrapping), and a pick takes it again; a claim from
                            anything but the PC app, or for no camera, is nothing
  an E-STOP and CV Track    an E-STOP, of one camera or of all, from anywhere (the
                            PC app too), takes the cameras CV Track has claimed,
                            each said once; from then on its jogs, the PC app's
                            for pan and tilt alone, are dropped: they set the
                            head going again 50 ms after an E-STOP (2026-12-26);
                            each claim it renews meanwhile is answered with the
                            same again, in case it never heard; let go, lapsed or
                            the hub restarted, and the next claim moves its
                            camera again; no other jog is ever dropped
  the hub's words           the hub's log and its page (multicam_link.h) say the
                            same thing for each reason and source
  where it is wired         every command into the hub passes the hold: the
                            WebSocket (the web app), USB and TCP (the PC app),
                            the displays, OSC — each naming itself — before it
                            reaches a mount; the tracker's own commands are
                            handled before anything is forwarded; its jog goes
                            straight to the mount at the preset it names, past
                            the display intercept; CV Track's claim is taken
                            with where it came from, logged, said to the tracker
                            when it lets a hold go, and its lapse is looked for
                            on every pass of the hub's loop

Skips the compiled part cleanly when no C++ compiler is present.  Run directly,
or via tools/run_tests.sh with the rest.
"""
import pathlib
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
SHARED = REPO / "firmware" / "shared"
sys.path.insert(0, str(REPO / "pc_app"))
from comms.protocol import build_packet, Cmd, NUM_MOUNTS, encode_jog, sets_moving      # noqa: E402

HOLD = (SHARED / "multicam_hold.h").read_text()
PROTO = (SHARED / "protocol.h").read_text()
PAGE = (SHARED / "multicam_link.h").read_text()
HUB = (REPO / "firmware" / "esp32_hub_eth" / "esp32_hub_eth.ino").read_text()


def body(src, start):
    i = src.index(start)
    return src[i:src.index("\n}\n", i) + 2]


def defines(prefix):
    return {m.group(1): int(m.group(2), 0)
            for m in re.finditer(rf"#define ({prefix}\w+)\s+(0x[0-9A-Fa-f]+|\d+)", HOLD)}


WHY = defines("MC_WHY_")
SRC = defines("MC_SRC_")
COMMANDS = {m.group(1): int(m.group(2), 16)
            for m in re.finditer(r"^\s*(CMD_[A-Z0-9_]+)\s*=\s*0x([0-9A-Fa-f]+)", PROTO, re.M)}
ACTS = re.search(r"enum : uint8_t \{(.*?)\};", HOLD, re.S).group(1)
ACT = {name: i for i, name in enumerate(re.findall(r"^\s*(MC_[A-Z_]+)", ACTS, re.M))}
assert ACT["MC_NOT_OURS"] == 0 and len(ACT) == 14, ACT

# ---- 1. every command decided ----------------------------------------------------------------
print("1. every command decided:")
TAKES = {      # a move: it takes the camera back, for this reason
    "CMD_GOTO": "GOTO", "CMD_GOTO_SLOT": "GOTO", "CMD_MOVE_REL": "GOTO",
    "CMD_START_LOOK_AT_MOVE": "SUBJECT", "CMD_SWITCH_SUBJECT": "SUBJECT",
    "CMD_ADD_SUBJECT_START": "SUBJECT", "CMD_ADD_SUBJECT_SET_A": "SUBJECT", "CMD_ADD_SUBJECT_SET_B": "SUBJECT",
    "CMD_START_SLIDE": "SLIDE", "CMD_START_RUN": "RUN", "CMD_STOP_RUN": "RUN",
    "CMD_E_STOP": "ESTOP", "CMD_FIND_HOME": "HOME", "CMD_FIND_LIMITS": "HOME",
}
KEEPS = {      # leaves the camera where it is, and with the tracker
    "a speed": ["CMD_SET_SPEED_PRESET", "CMD_SET_ACTIVE_PRESET", "CMD_SAVE_SPEEDS"],
    "a setting": ["CMD_SET_LIMITS", "CMD_SET_ORIENTATION", "CMD_SET_STALL_THRESHOLD", "CMD_SET_REF"],
    "stores or forgets something": ["CMD_SAVE_POS", "CMD_STORE_POS", "CMD_CLEAR_POS", "CMD_SET_SLIDER_MOVE",
                                    "CMD_DELETE_SUBJECT", "CMD_ADD_SUBJECT_ABORT"],
    "a question": ["CMD_GET_STATUS", "CMD_PING", "CMD_GET_STATE", "CMD_GET_CONFIG", "CMD_GET_POSITION",
                   "CMD_GET_SUBJECTS", "CMD_GET_MOUNT_TABLE", "CMD_NAMES_GET"],
    "a report or answer": ["CMD_STATUS", "CMD_LIMITS_FOUND", "CMD_ACK", "CMD_NACK", "CMD_PONG", "CMD_STATE_REPORT",
                           "CMD_CONFIG_REPORT", "CMD_HOME_COMPLETE", "CMD_SUBJECT_LIST", "CMD_LOOK_AT_STATUS",
                           "CMD_REF_CONFIRMED", "CMD_CALIB_PROMPT", "CMD_LA_MOVE_DIR", "CMD_HUB_DIAG",
                           "CMD_HUB_EVENT", "CMD_HEALTH", "CMD_POSITION", "CMD_MOUNT_TABLE", "CMD_PAIR_CONFLICT",
                           "CMD_MOUNT_ROUTE", "CMD_CAM_STATUS", "CMD_SAT_NAMES", "CMD_MOUNT_EVENT", "CMD_RF_REPORT",
                           "CMD_SAT_DOWNLINK", "CMD_MOUNT_OUTAGE", "CMD_NAMES", "CMD_NAMES_REV", "CMD_HUB_NET",
                           "CMD_FIND_RUN"],
    "the hub's own business": ["CMD_HUB_REINIT_ESPNOW", "CMD_HUB_RESTART", "CMD_PAIR_DECIDE", "CMD_PAIR_FORGET",
                               "CMD_SAT_HELLO", "CMD_RESCAN_BASES", "CMD_NAME_SET"],
    "a camera setting": ["CMD_CAM_CONTROL"],
    "the tracker's own": ["CMD_MC_TAKE", "CMD_MC_LET_GO", "CMD_MC_JOG", "CMD_MC_RELEASED"],
    "a board's new firmware": ["CMD_FW_CTRL", "CMD_FW_DATA", "CMD_FW_STATE"],
    "which camera is on air": ["CMD_ON_AIR"],
    "where the cameras are": ["CMD_LOCATION", "CMD_MULTIVIEW"],
}
# Takes the camera, but by its own rule (mc_from_pc_track, section 4), handled
# before the hold ever sees it: never a move to mc_move_why.
CLAIMS = ["CMD_MC_PC_TRACK"]
kept = [c for cs in KEEPS.values() for c in cs]
assert len(kept) == len(set(kept)) and not set(kept) & set(TAKES), "a command is listed twice"
assert not set(CLAIMS) & (set(kept) | set(TAKES)), "a command is listed twice"
listed = set(TAKES) | set(kept) | {"CMD_JOG"} | set(CLAIMS)
undecided = sorted(set(COMMANDS) - listed)
assert not undecided, (f"decide whether these take a camera back from the multicam tracker, in\n"
                       f"    shared/multicam_hold.h mc_move_why() and here: {undecided}")
assert not listed - set(COMMANDS), f"listed here but not in protocol.h: {sorted(listed - set(COMMANDS))}"
assert set(WHY) == {"MC_WHY_" + w for w in set(TAKES.values())} | {"MC_WHY_JOG", "MC_WHY_LET_GO", "MC_WHY_CV",
                                                                      "MC_WHY_TRACKER"}, \
    sorted(WHY)
print(f"   each of protocol.h's {len(COMMANDS)} commands is a move or is not, by name   OK")

cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not cxx:
    print("no C++ compiler — skipping the compiled checks.")
    raise SystemExit(0)

HARNESS = r"""
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <string>
#include <iostream>
#include <sstream>
#include "multicam_hold.h"
static McHold H;
static int bytes_of(const std::string &s, uint8_t *out) {
    if (s == "-") return 0;
    int n = 0;
    for (size_t i = 0; i + 1 < s.size(); i += 2) out[n++] = (uint8_t)strtoul(s.substr(i, 2).c_str(), nullptr, 16);
    return n;
}
static void hex(const uint8_t *b, int n) { if (!n) printf("-"); for (int i = 0; i < n; i++) printf("%02x", b[i]); }
int main() {
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream in(line);
        std::string op, c, ph;
        in >> op;
        uint8_t p[300];
        if (op == "WHY") {
            in >> c >> ph; int n = bytes_of(ph, p);
            printf("%u\n", mc_move_why((uint8_t)strtoul(c.c_str(), nullptr, 16), p, (uint16_t)n));
        } else if (op == "T") {
            unsigned m, pt, sl; unsigned long now; in >> m >> c >> ph >> pt >> sl >> now;
            unsigned client = 1, here = 1; in >> client >> here;      // the page it came through; the holder's is there
            int n = bytes_of(ph, p); uint8_t jog[MC_JOG_LEN];
            uint8_t a = mc_from_tracker(&H, (uint8_t)m, (uint8_t)strtoul(c.c_str(), nullptr, 16), p, (uint16_t)n,
                                        (uint8_t)pt, (uint8_t)sl, client, here != 0, (uint32_t)now, jog);
            printf("%u ", a);
            if (a == MC_SEND || a == MC_RETAKEN || a == MC_TAKEN_OVER) hex(jog, MC_JOG_LEN); else printf("-");
            printf("\n");
        } else if (op == "O") {
            unsigned m, src; unsigned long now; in >> m >> c >> ph >> src >> now;
            int n = bytes_of(ph, p);
            printf("%u\n", mc_from_operator(&H, (uint8_t)m, (uint8_t)strtoul(c.c_str(), nullptr, 16), p,
                                            (uint16_t)n, (uint8_t)src, (uint32_t)now));
        } else if (op == "S") {
            for (int i = 0; i < NUM_MOUNTS; i++) printf("%d:%u:%u ", H.held[i] ? 1 : 0, H.why[i], H.src[i]);
            printf("\n");
        } else if (op == "B") {
            for (int i = 0; i < NUM_MOUNTS; i++)
                if (H.held[i]) printf("%04x/%u ", H.by[i], (unsigned)H.via[i]); else printf("- ");
            printf("\n");
        } else if (op == "C") {
            unsigned src; unsigned long now; in >> src >> ph >> now;
            int n = bytes_of(ph, p); uint8_t cam = 99;
            uint8_t a = mc_from_pc_track(&H, (uint8_t)src, p, (uint16_t)n, (uint32_t)now, &cam);
            printf("%u %u\n", a, cam);
        } else if (op == "X") {
            unsigned long now; in >> now;
            printf("%u\n", mc_cv_expire(&H, (uint32_t)now));
        } else if (op == "CV") {
            unsigned long now; in >> now;
            for (int i = 0; i < NUM_MOUNTS; i++) printf("%d ", mc_cv_has(&H, i, (uint32_t)now) ? 1 : 0);
            printf("\n");
        } else if (op == "E") {
            unsigned m, src; unsigned long now; in >> m >> c >> src >> now;
            printf("%u\n", mc_cv_estop(&H, (uint8_t)m, (uint8_t)strtoul(c.c_str(), nullptr, 16), (uint8_t)src, (uint32_t)now));
        } else if (op == "J") {
            unsigned m, src; in >> m >> c >> ph >> src; int n = bytes_of(ph, p);
            printf("%d\n", mc_cv_late(&H, (uint8_t)m, (uint8_t)strtoul(c.c_str(), nullptr, 16), p, (uint16_t)n, (uint8_t)src) ? 1 : 0);
        } else if (op == "ST") {
            for (int i = 0; i < NUM_MOUNTS; i++) printf("%u ", H.cv_stop[i]);
            printf("\n");
        } else if (op == "RESET") {
            memset(&H, 0, sizeof H); printf("ok\n");
        } else if (op == "PKT") {
            unsigned m, seq; in >> m >> seq >> c >> ph; int n = bytes_of(ph, p);
            uint8_t b[320];
            uint16_t len = build_packet(b, (uint8_t)m, (uint16_t)seq, (CmdType)strtoul(c.c_str(), nullptr, 16), p, (uint8_t)n);
            hex(b, len); printf("\n");
        } else if (op == "TXT") {
            for (unsigned w = 0; w <= 11; w++) printf("%s|", mc_why_text((uint8_t)w));
            printf("\n");
            for (unsigned s = 0; s <= 5; s++) printf("%s|", mc_src_text((uint8_t)s));
            printf("\n");
        }
    }
}
"""
TMP = pathlib.Path(tempfile.mkdtemp())
(TMP / "h.cpp").write_text(HARNESS)
r = subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                    "-I", str(SHARED), str(TMP / "h.cpp"), "-o", str(TMP / "h")],
                   capture_output=True, text=True)
assert r.returncode == 0, r.stderr[-3000:]


def run(lines):
    r = subprocess.run([str(TMP / "h")], input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def jog_hex(pan=0, tilt=0, slider=0, zoom=0, pt=2, sl=2, mask=None):
    return encode_jog(pan, tilt, slider, zoom, pt, sl, mask).hex() if mask is not None \
        else encode_jog(pan, tilt, slider, zoom, pt, sl).hex()


# every non-jog command, with a payload long enough for any of them
names = sorted(c for c in COMMANDS if c != "CMD_JOG")
got = run([f"WHY {COMMANDS[c]:02x} {'00' * 40}" for c in names])
for c, g in zip(names, got):
    want = WHY["MC_WHY_" + TAKES[c]] if c in TAKES else 0
    assert int(g) == want, f"{c}: mc_move_why gave {g}, the decision here is {want}"
    for n in (0, 40):                    # what stops a mount is no move that an E-STOP calls off
        assert sets_moving(build_packet(1, COMMANDS[c], bytes(n))) == (c in TAKES and c not in ("CMD_E_STOP", "CMD_STOP_RUN")), \
            f"{c}: the PC app's sets_moving says otherwise"
# a jog: only one that moves something.  From real packets, as test_mount_run.py
JOGS = [
    (jog_hex(0, 0, 0, 0, 4, 1), 0, "the PC's speed-preset announcement"),
    ("00" * 8 + "0202", 0, "the web app's safety stop"),
    (jog_hex(0, 0, 0, 0, 2, 2, 0x03), 0, "another tracker holding"),
    (jog_hex(1, 0, 0, 0), WHY["MC_WHY_JOG"], "pan at 1"),
    (jog_hex(0, -400, 0, 0, 2, 2, 0x03), WHY["MC_WHY_JOG"], "the PC's CV tracker moving"),
    (jog_hex(0, 0, 0, -1), WHY["MC_WHY_JOG"], "zoom from a phone (all axes: it sets pan and tilt to 0)"),
    (jog_hex(0, 0, 500, 0, 2, 2, 0x0C), WHY["MC_WHY_JOG"], "the rail under the slider/zoom mask"),
    (jog_hex(0, 0, 500, 0, 2, 2, 0x03), 0, "the rail under the pan/tilt mask, which leaves it"),
    ("00050000000000", 0, "7 bytes, which the Teensy ignores"),
]
got = run([f"WHY 01 {h}" for h, _, _ in JOGS])
for (h, want, what), g in zip(JOGS, got):
    assert int(g) == want, f"a jog, {what} ({h}): mc_move_why gave {g}, not {want}"
    assert sets_moving(build_packet(1, Cmd.JOG, bytes.fromhex(h))) == bool(want), f"a jog, {what} ({h}): the PC app's sets_moving"
print("   compiled, mc_move_why agrees for every one; a jog takes the camera only if it\n"
      "   moves something: not the PC's preset announcement, a safety stop, a zero;\n"
      "   the PC app's own list is the same   OK")

# ---- 2. the jog that goes -----------------------------------------------------------------------
print("\n2. the tracker's jog, as the hub sends it on:")
CASES = [(1, 0, 0, 1, 1), (2, 1000, -1000, 3, 2), (5, -1, 1, 4, 4), (3, 345, -999, 2, 1),
         (4, 4000, -32768, 1, 3), (2, 32767, 1001, 2, 2)]
lines = []
for i, (m, pan, tilt, pt, sl) in enumerate(CASES):
    lines += ["RESET", f"T {m} b0 - 0 0 {i}", f"T {m} b2 {struct.pack('>hh', pan, tilt).hex()} {pt} {sl} {i}"]
out = run(lines)
pkts = []
for i, (m, pan, tilt, pt, sl) in enumerate(CASES):
    taken, sent = out[3 * i + 1], out[3 * i + 2]
    assert taken.split()[0] == str(ACT["MC_TAKEN"]), taken
    act, payload = sent.split()
    assert act == str(ACT["MC_SEND"]), sent
    cp, ct = max(-1000, min(1000, pan)), max(-1000, min(1000, tilt))
    want = encode_jog(cp, ct, 0, 0, pt, sl, 0x03)
    assert bytes.fromhex(payload) == want, f"{m} {pan} {tilt}: {payload} vs the PC's {want.hex()}"
    pkts.append((m, payload, build_packet(m, Cmd.JOG, want, seq=40 + i)))
got = run([f"PKT {m} {40 + i} 01 {pl}" for i, (m, pl, _) in enumerate(pkts)])
for (m, _, want), g in zip(pkts, got):
    assert bytes.fromhex(g) == want, f"mount {m}: the hub's packet {g} vs the PC's {want.hex()}"
# It names the pan/tilt preset it was worked out for, and goes at that one: 1000
# is that preset's top speed.  The mount is on 4 and 2 here.
lines, wants = ["RESET", "T 1 b0 - 4 2 0"], []
for says, goes, what in [(b"\1", 1, "worked out for preset 1"), (b"\3", 3, "for 3"), (b"\4", 4, "for 4"),
                         (b"\0", 4, "naming none"), (b"\5", 4, "naming one there is not"), (b"", 4, "from an older page")]:
    lines.append(f"T 1 b2 {(struct.pack('>hh', 500, -250) + says).hex()} 4 2 10")
    wants.append((encode_jog(500, -250, 0, 0, goes, 2, 0x03).hex(), what))
for g, (want, what) in zip(run(lines)[2:], wants):
    assert g.split() == [str(ACT["MC_SEND"]), want], f"a jog {what}, the mount on 4: {g}, not {want}"
print("   the PC tracker's CMD_JOG, byte for byte, packet and all: pan and tilt clamped\n"
      "   to ±1000, slider and zoom 0, the mask 0x03, at the pan/tilt preset it was\n"
      "   worked out for, or the mount's own when it names none   OK")

# ---- 3. the hold --------------------------------------------------------------------------------
print("\n3. the hold:")
A = {k[3:].lower(): str(v) for k, v in ACT.items()}       # not_ours, nothing, taken, ...
MOVE = struct.pack(">hh", 300, -120).hex()
ZERO = "00000000"
W, P, D, O = SRC["MC_SRC_WEB"], SRC["MC_SRC_PC"], SRC["MC_SRC_DISPLAY"], SRC["MC_SRC_OSC"]
script = [
    ("RESET", None, "a hub just started"),
    ("T 1 b0 - 0 0 100", A["taken"], "taken"),
    ("T 1 b0 - 0 0 101", A["nothing"], "taken twice: nothing new"),
    (f"T 1 b2 {MOVE} 3 2 110", A["send"], "held: its jog goes"),
    (f"T 1 b2 {ZERO} 3 2 120", A["send"], "held: its stop goes"),
    (f"O 1 01 {jog_hex(0, 0, 0, 0, 4, 1)} {P} 130", "0", "the PC announcing a speed: still held"),
    (f"O 1 0e 0104 {W} 131", "0", "a speed preset chosen on a phone: still held"),
    (f"O 1 0c 03 {D} 132", "0", "a position stored from a display: still held"),
    (f"O 1 a1 {'00' * 8} {O} 133", "0", "a camera control from OSC: still held"),
    (f"O 2 10 0302 {W} 134", "0", "a recall on another camera: still held"),
    ("S", "1:0:0", "held, nothing moved it"),
    (f"O 1 10 0302 {W} 140", "1", "a recall from a phone: released"),
    ("S", f"0:{WHY['MC_WHY_GOTO']}:{W}", "released, by a recall, from the web app"),
    (f"T 1 b2 {MOVE} 3 2 150", A["nothing"], "a jog already on its way: dropped, the release said it"),
    (f"T 1 b2 {MOVE} 3 2 639", A["nothing"], "... and again, 499 ms on"),
    (f"T 1 b2 {MOVE} 3 2 640", A["tell"], "500 ms on: said again"),
    (f"T 1 b2 {MOVE} 3 2 900", A["nothing"], "and not again for 500 ms"),
    (f"T 1 b2 {ZERO} 3 2 2000", A["nothing"], "a stop for a camera not held: dropped, never said"),
    ("T 1 b0 - 0 0 2100", A["taken"], "picked again: taken"),
    (f"T 1 b2 {MOVE} 3 2 2110", A["send"], "and moved"),
    ("T 1 b1 - 0 0 2200", A["let_go"], "let go by the tracker"),
    ("T 1 b1 - 0 0 2201", A["nothing"], "let go twice: nothing new"),
    ("S", f"0:{WHY['MC_WHY_LET_GO']}:0", "let go, said as the tracker's own"),
    (f"T 1 b2 {MOVE} 3 2 2900", A["tell"], "a jog after a let-go: said, not taken back"),
    ("RESET", None, "the hub restarts"),
    (f"T 2 b2 {ZERO} 2 2 10", A["nothing"], "a stop takes nothing back"),
    (f"T 2 b2 {MOVE} 2 2 20", A["retaken"], "a move for a camera nobody has moved: taken back"),
    ("S", "0:0:0 1:0:0", "held again"),
    (f"O 4 02 {'00' * 17} {P} 30", "0", "a goto from the PC on a camera not held: nothing to release..."),
    (f"T 4 b2 {MOVE} 2 2 40", A["tell"], "... but noted, so a jog does not take it back"),
    ("T 1 b0 - 0 0 50", A["taken"], "PTS 1 taken"),
    (f"O 0 08 - {D} 60", "3", "E-STOP for every mount, from a display: both held ones released"),
    ("S", f"0:{WHY['MC_WHY_ESTOP']}:{D} 0:{WHY['MC_WHY_ESTOP']}:{D} 0:{WHY['MC_WHY_ESTOP']}:{D}",
     "every camera noted"),
    ("T 3 b0 - 0 0 70", A["taken"], "PTS 3 taken"),
    (f"O 3 01 {jog_hex(0, 0, 0, 0, 2, 2, 0x03)} {P} 71", "0", "the PC's CV tracker holding (a zero): still held"),
    (f"O 3 01 {jog_hex(200, 0, 0, 0, 2, 2, 0x03)} {P} 72", "4", "the PC's CV tracker moving it: released"),
    ("T 0 b0 - 0 0 80", A["nothing"], "no camera 0"),
    (f"T {NUM_MOUNTS + 1} b2 {MOVE} 2 2 81", A["nothing"], "no such camera"),
    (f"T {NUM_MOUNTS} b0 - 0 0 81", A["taken"], "the last one there can be: taken"),
    ("T 5 b3 012c0000 0 0 82", A["nothing"], "a client sending CMD_MC_RELEASED, jog-sized: nothing"),
    ("T 5 b0 - 0 0 83", A["taken"], "PTS 5 taken"),
    ("T 5 b2 0001ff 2 2 84", A["nothing"], "a jog too short"),
    (f"T 5 02 {'00' * 17} 2 2 85", A["not_ours"], "a goto is not the tracker's: carry on"),
    (f"T 5 01 {jog_hex(9, 9)} 2 2 86", A["not_ours"], "a jog is not the tracker's either"),
    ("RESET", None, "across millis() wrapping"),
    ("T 1 b0 - 0 0 1", A["taken"], ""),
    (f"O 1 2c 01 {W} 4294967040", "1", "a slide, just before the wrap"),
    (f"T 1 b2 {MOVE} 2 2 80", A["nothing"], "336 ms on, past the wrap: not yet"),
    (f"T 1 b2 {MOVE} 2 2 244", A["tell"], "500 ms on: said"),
]
out = run([c for c, _, _ in script])
for (c, want, what), g in zip(script, out):
    if want is None:
        continue
    got = g.split()[0] if c.startswith("T") else g.strip()
    if c == "S":
        got = " ".join(g.split()[:len(want.split())])
    assert got == want, f"{what}: `{c}` gave {g!r}, not {want!r}"
print("   taken, its jogs go; a speed, a stored position, a camera control keep it; a\n"
      "   move (a recall, E-STOP for all, another tracker) lets it go, and is said; the\n"
      "   jogs on their way are dropped, said again at most every 0.5 s, across the\n"
      "   millis() wrap; stops never said; let go, a jog does not take it back; after a\n"
      "   hub restart a jog takes back a camera nobody has moved, not one moved since   OK")

# Two trackers.  T <PTS> <cmd> <payload> <presets> <now> <the page it came through> <the holder's page is there>
TA, TB, TC = 0x1234, 0xBEEF, 0x0007


def take(cam, who, now, page, here=1):
    return f"T {cam} b0 {who:04x} 2 2 {now} {page} {here}"


def let_go(cam, who, now, page, here=1):
    return f"T {cam} b1 {who:04x} 2 2 {now} {page} {here}"


def move(cam, who, now, page, here=1, pan=300):
    return f"T {cam} b2 {struct.pack('>hhBH', pan, 0, 2, who).hex()} 2 2 {now} {page} {here}"


two = [
    ("RESET", None, "a hub just started"),
    (take(1, TA, 100, 71), A["taken"], "the first picks PTS 1"),
    (take(2, TB, 110, 82), A["taken"], "the second PTS 2"),
    (move(1, TA, 120, 71), A["send"], "each moves its own"),
    (move(2, TB, 121, 82), A["send"], "each moves its own"),
    (take(1, TB, 200, 82), A["anothers"], "the second picks PTS 1: refused, and told"),
    (take(1, TB, 210, 82), A["anothers"], "and again: every pick is answered"),
    ("B", "1234/71 beef/82 - - -", "each still has its own"),
    (move(1, TB, 300, 82), A["nothing"], "its jogs for it go nowhere: the refusal said it"),
    (move(1, TB, 710, 82), A["anothers"], "... said again after 500 ms"),
    (move(1, TB, 5000, 82, pan=0), A["nothing"], "nor does its stop, which would stop the first's camera"),
    (move(1, TA, 5001, 71), A["send"], "the first's go on"),
    (let_go(1, TB, 5100, 82), A["nothing"], "the second closes, letting go of all five: not of PTS 1..."),
    (let_go(2, TB, 5101, 82), A["let_go"], "... but of its own"),
    (move(1, TA, 5110, 71), A["send"], "and the first still has PTS 1"),
    ("B", "1234/71 - - - -", "the first's alone"),
    (move(1, TA, 6000, 73, 0), A["send"], "the first loses the hub and comes back: still its own, through its new page"),
    ("B", "1234/73 - - - -", "known by its number, not its connection"),
    (take(1, TA, 6010, 74, 0), A["nothing"], "a pick after another such loss: nothing new..."),
    ("B", "1234/74 - - - -", "... but where it speaks from is"),
    (take(1, TB, 6100, 82), A["anothers"], "with its page there, the second is refused"),
    (take(1, TB, 6200, 82, 0), A["taken"], "with it gone without a word, it may have it"),
    ("B", "beef/82 - - - -", "the second's"),
    (move(1, TC, 7000, 95, 0, pan=0), A["nothing"], "a third's stop takes nothing over"),
    (move(1, TC, 7001, 95, 0), A["taken_over"], "its move does, from a page that has gone"),
    ("B", "0007/95 - - - -", "the third's"),
    (f"O 1 10 0302 {W} 7100", "1", "a recall from a phone: released, whoever's it was"),
    (take(1, TA, 7200, 74), A["taken"], "and the first to pick it has it"),
    (move(1, TC, 7601, 95), A["anothers"], "the third, still jogging, is told whose it is"),
    (f"{'C'} {P} 0101 7700", f"{A['cv_took']} 1", "CV Track starts on it: let go"),
    (take(1, TB, 7800, 82), A["refused"], "and neither tracker can pick it"),
    ("RESET", None, "the hub restarts"),
    (move(3, TB, 10, 11), A["retaken"], "the second's jog takes its own back"),
    (move(3, TA, 20, 12), A["anothers"], "the first's does not take it from there"),
    ("B", "- - beef/11 - -", "the second's"),
    ("RESET", None, "a page from before there was a number"),
    ("T 1 b0 - 2 2 10 5 1", A["taken"], "is number 0"),
    ("T 1 b2 012c0000 2 2 20 5 1", A["send"], "and moves its camera"),
    (take(1, TA, 30, 6), A["anothers"], "which is not the first's"),
]
out = run([c for c, _, _ in two])
for (c, want, what), g in zip(two, out):
    if want is None:
        continue
    got = g.split()[0] if c.startswith("T") else g.strip()
    if c == "B":
        want += " -" * (NUM_MOUNTS - 5)                      # the cameras after those: nobody's
    assert got == want, f"{what}: `{c}` gave {g!r}, not {want!r}"

# Three trackers, their pages coming and going, and operators, at random.
rng = random.Random(20261221)
page = {w: 10 + k for k, w in enumerate((TA, TB, TC))}       # through which page each speaks now
here, fresh = set(page.values()), 100
script, checks, owner, now = ["RESET"], [None], [None] * NUM_MOUNTS, 0
since = [False] * NUM_MOUNTS                                          # moved by an operator or let go since the hub started
for _ in range(12000):
    now += rng.randrange(120)
    who, cam, r = rng.choice((TA, TB, TC)), rng.choice((1, 2, 3, 6, NUM_MOUNTS)), rng.random()
    if r < 0.04:                                             # its page goes, and maybe comes back as another
        here.discard(page[who])
        continue
    if page[who] not in here:
        fresh += 1
        page[who] = fresh
        here.add(fresh)
    had = owner[cam - 1]                                     # (tracker, page) or None, by the rules above
    there = int(had is not None and had[1] in here)
    mine = had is not None and had[0] == who
    if r < 0.30:
        script.append(take(cam, who, now, page[who], there))
        ok = had is None or mine or not there
        checks.append((ok, "a pick"))
    elif r < 0.40:
        script.append(let_go(cam, who, now, page[who], there))
        if mine:
            owner[cam - 1], since[cam - 1] = None, True
        checks.append((False, "a let-go"))
        ok = False
    elif r < 0.50:
        script.append(f"O {cam} 10 0302 {W} {now}")
        owner[cam - 1], since[cam - 1] = None, True
        checks.append(None)
        ok = False
    else:
        script.append(move(cam, who, now, page[who], there))
        ok = mine or (not there if had else not since[cam - 1])
        checks.append((ok, "a jog"))
    if ok:
        owner[cam - 1] = (who, page[who])
    script.append("B")
    checks.append(" ".join(f"{o[0]:04x}/{o[1]}" if o else "-" for o in owner))
GOES = {A["send"], A["retaken"], A["taken_over"]}
moved = refused = 0
for c, want, g in zip(script, checks, run(script)):
    if isinstance(want, str):
        assert g.strip() == want, f"after `{last}`: {g!r}, not {want!r}"
    elif want:
        ok, what = want
        act = g.split()[0]
        if what == "a jog":
            assert (act in GOES) == ok, f"`{c}`: {g!r}: a jog reached the mount from the wrong tracker, or not from the right one"
            moved, refused = moved + ok, refused + (not ok)
        elif what == "a pick":
            assert (act in (A["taken"], A["nothing"])) == ok and (ok or act == A["anothers"]), f"`{c}`: {g!r}"
    last = c
assert moved > 500 and refused > 500, (moved, refused)
print(f"   two trackers: each has the cameras it took, and only its own jogs reach them; a\n"
      f"   pick on the other's is refused and said; closing lets go of its own alone; back\n"
      f"   after losing the hub it still has them, gone without a word it does not keep\n"
      f"   them; and three at random, their pages coming and going: the same   OK")

# ---- 4. CV Track's claim ------------------------------------------------------------------------
print("\n4. CV Track's claim (CMD_MC_PC_TRACK):")
CVW, JOGW, H0 = WHY["MC_WHY_CV"], WHY["MC_WHY_JOG"], SRC["MC_SRC_HUB"]


def on(cam, src=P, byte=1):
    return f"C {src} {cam:02x}{byte:02x}"


def said(act, cam):
    return f"{A[act]} {cam}"


claim = [
    ("RESET", None, "a hub just started"),
    ("T 1 b0 - 0 0 100", A["taken"], "PTS 1 taken by the tracker"),
    (f"T 1 b2 {MOVE} 3 2 105", A["send"], "and moving"),
    (f"{on(1)} 110", said("cv_took", 1), "CV Track starts on it: the tracker's hold let go, to be said"),
    ("S", f"0:{CVW}:{P}", "let go: taken by CV Track, from the PC app"),
    ("CV 110", "1 0 0 0 0", "CV Track has PTS 1"),
    (f"T 1 b2 {MOVE} 3 2 150", A["nothing"], "a jog already on its way: dropped, the release said it"),
    (f"T 1 b2 {MOVE} 3 2 609", A["nothing"], "... and 499 ms on"),
    (f"T 1 b2 {MOVE} 3 2 610", A["tell"], "500 ms on: said again"),
    ("T 1 b0 - 0 0 700", A["refused"], "picked while CV Track has it: refused, and said at once"),
    ("S", f"0:{CVW}:{P}", "not taken"),
    (f"T 1 b2 {MOVE} 3 2 750", A["nothing"], "its jog: dropped, the refusal said it"),
    ("T 1 b0 - 0 0 760", A["refused"], "picked again 60 ms on: refused and said again, every pick answered"),
    (f"{on(1)} 1110", said("nothing", 1), "renewed: nothing new to say"),
    (f"O 1 01 {jog_hex(200, 0, 0, 0, 2, 2, 0x03)} {P} 1150", "0", "CV Track's own jog: nothing held to let go"),
    ("S", f"0:{JOGW}:{P}", "noted as a jog from the PC app"),
    ("T 1 b0 - 0 0 1160", A["refused"], "a pick: still refused..."),
    ("S", f"0:{CVW}:{P}", "... and said as CV Track's"),
    ("X 6109", "0", "4999 ms after the last renewal: still CV Track's"),
    ("CV 6109", "1 0 0 0 0", "still CV Track's"),
    ("X 6110", "1", "5000 ms with no word from the PC app: forgotten, PTS 1 (bit 0)"),
    ("X 6111", "0", "forgotten once"),
    ("CV 6110", "0 0 0 0 0", "forgotten"),
    (f"T 1 b2 {MOVE} 3 2 6200", A["tell"], "a jog for it now: said, not taken back"),
    ("T 1 b0 - 0 0 6300", A["taken"], "picked again: taken"),
    (f"T 1 b2 {MOVE} 3 2 6310", A["send"], "and moved"),
    (f"{on(1, byte=0)} 6400", said("nothing", 1), "CV Track letting go of a claim already forgotten: nothing"),
    (f"{on(2)} 7000", said("cv_on", 2), "CV Track on PTS 2, which the tracker does not have"),
    ("S", f"1:{CVW}:{P} 0:{CVW}:{P}", "PTS 1 still the tracker's (held: the last reason it was let go stays)"),
    (f"{on(2)} 7500", said("nothing", 2), "renewed"),
    ("T 2 b0 - 0 0 7600", A["refused"], "picked: refused"),
    (f"T 2 b2 {MOVE} 3 2 7650", A["nothing"], "its jog, never told before: dropped, the refusal said it"),
    (f"{on(2, byte=0)} 7700", said("cv_off", 2), "CV Track stops"),
    (f"{on(2, byte=0)} 7701", said("nothing", 2), "stopped twice: nothing new"),
    ("CV 7700", "0 0 0 0 0", "nobody's"),
    ("T 2 b0 - 0 0 7800", A["taken"], "picked: taken"),
    (f"{on(3, W)} 7900", said("nothing", 0), "a claim from the web app: it cannot speak for CV Track"),
    (f"{on(3, D)} 7901", said("nothing", 0), "nor one from a display"),
    (f"{on(3, O)} 7902", said("nothing", 0), "nor from OSC"),
    (f"{on(3, H0)} 7903", said("nothing", 0), "nor the hub's own"),
    (f"C {P} 03 7910", said("nothing", 0), "one byte: nothing"),
    (f"C {P} - 7911", said("nothing", 0), "no bytes: nothing"),
    (f"{on(0)} 7912", said("nothing", 0), "camera 0: nothing"),
    (f"{on(NUM_MOUNTS + 1)} 7913", said("nothing", 0), "a camera there cannot be: nothing"),
    ("CV 7913", "0 0 0 0 0", "none of them claimed anything"),
    (f"{on(5, byte=2)} 7920", said("cv_on", 5), "any byte but 0 is on"),
    ("RESET", None, "the hub restarts while CV Track runs"),
    (f"{on(3)} 10", said("cv_on", 3), "its next renewal claims PTS 3 afresh"),
    (f"T 3 b2 {ZERO} 2 2 20", A["nothing"], "a stop takes nothing back"),
    (f"T 3 b2 {MOVE} 2 2 30", A["tell"], "nor does a move, CV Track has it: said"),
    ("S", f"0:0:0 0:0:0 0:{CVW}:{P}", "CV Track's"),
    ("RESET", None, "a claim lapsed, before the hub has looked"),
    (f"{on(4)} 0", said("cv_on", 4), "claimed"),
    ("T 4 b0 - 0 0 4999", A["refused"], "4999 ms on: refused"),
    ("T 4 b0 - 0 0 5000", A["taken"], "5000 ms with no word: taken, looked for or not"),
    (f"{on(4)} 5001", said("cv_took", 4), "CV Track says it again: the tracker's hold let go"),
    ("RESET", None, "two claims lapsing"),
    (f"{on(2)} 1000", said("cv_on", 2), "PTS 2"),
    (f"{on(5)} 1500", said("cv_on", 5), "PTS 5"),
    ("X 5999", "0", "neither yet"),
    ("X 6000", "2", "PTS 2 (bit 1), 5000 ms on"),
    ("X 6500", "16", "PTS 5 (bit 4), 5000 ms on"),
    ("RESET", None, "a claim stamped after the hub's loop read its clock"),
    (f"{on(3)} 1000", said("cv_on", 3), "claimed at 1000"),
    ("X 999", "0", "looked for at 999: fresh, not 49 days old"),
    ("CV 999", "0 0 1 0 0", "CV Track's"),
    ("RESET", None, "across millis() wrapping"),
    (f"{on(1)} 4294967000", said("cv_on", 1), "claimed just before the wrap"),
    ("T 1 b0 - 0 0 100", A["refused"], "396 ms on, past the wrap: refused"),
    ("X 4703", "0", "4999 ms on: still CV Track's"),
    ("X 4704", "1", "5000 ms on: forgotten"),
]
out = run([c for c, _, _ in claim])
for (c, want, what), g in zip(claim, out):
    if want is None:
        continue
    got = g.split()[0] if c.startswith("T") else g.strip()
    if c == "S":
        got = " ".join(g.split()[:len(want.split())])
    if c.startswith("CV"):
        want += " 0" * (NUM_MOUNTS - 5)                      # the cameras after those: not CV Track's
    assert got == want, f"{what}: `{c}` gave {g!r}, not {want!r}"
print("   CV Track starting on a camera lets the tracker's hold go, said; a pick on it is\n"
      "   refused and said, every time; renewed, nothing new; stopped, or silent for\n"
      "   5 s (across the millis() wrap), and a pick takes it; after a hub restart a\n"
      "   move does not take it back; only the PC app can claim, and only a camera   OK")

# ---- 5. an E-STOP takes a camera from CV Track --------------------------------------------------------
print("\n5. an E-STOP takes a camera from CV Track:")
CVJOG = jog_hex(200, -40, 0, 0, 4, 2, 0x03)
late = lambda cam, src=P, h=CVJOG, cmd="01": f"J {cam} {cmd} {h} {src}"
estop = [
    ("RESET", None, "a hub just started"),
    (f"E 0 08 {W} 5", "0", "an E-STOP with nobody followed: nothing to say"),
    (late(1), "0", "a jog for pan and tilt from the PC: goes, as ever"),
    (f"{on(1)} 100", said("cv_on", 1), "CV Track on PTS 1"),
    (late(1), "0", "its jogs go"),
    (f"E 0 10 {W} 110", "0", "a recall is not an E-STOP"),
    (f"E 0 08 {W} 120", "1", "E-STOP on the web app, of all mounts: PTS 1 (bit 0), to be said"),
    ("ST", f"{W + 1} 0 0 0 0", "from the web app"),
    (f"E 0 08 {W} 125", "0", "its second copy: said once"),
    (f"E 1 08 {D} 126", "0", "another, from a display: still once"),
    (late(1), "1", "CV Track's jogs, 50 ms on: dropped"),
    (late(1, h=jog_hex(0, 0, 0, 0, 4, 2, 0x03)), "1", "its stop too: the E-STOP was one"),
    (late(2), "0", "PTS 2's go"),
    (late(1, h=jog_hex(0, 0, 0, 0, 4, 2, 0x0C)), "0", "a speed preset announced while it runs goes"),
    (late(1, h=jog_hex(0, 0, 300, 0, 4, 2, 0x0C)), "0", "the stick on the rail goes"),
    (late(1, h=jog_hex(300, 0, 0, 0, 4, 2, 0x0F)), "0", "the stick on the head, all four axes, goes"),
    (late(1, h=jog_hex(300, 0, 0, 0, 4, 2)[:20]), "0", "a jog with no mask, from an older app, goes"),
    (late(1, W), "0", "nobody else's jog for pan and tilt is CV Track's: the web app's goes"),
    (late(1, D), "0", "a display's goes"),
    (late(1, cmd="02"), "0", "a goto goes"),
    (late(0), "0", "no camera 0"),
    (late(NUM_MOUNTS + 1), "0", "no such camera"),
    (f"{on(1)} 1100", said("cv_stopped", 1), "CV Track says it again, so it never heard: told again"),
    (late(1), "1", "and its jogs still go nowhere"),
    ("T 1 b0 - 0 0 1200", A["refused"], "the camera is still CV Track's: the tracker cannot have it"),
    (f"{on(1, byte=0)} 1300", said("cv_off", 1), "CV Track lets it go"),
    ("ST", "0 0 0 0 0", "over"),
    (late(1), "0", "nothing to drop now"),
    (f"{on(1)} 2000", said("cv_on", 1), "somebody picked again"),
    (late(1), "0", "and followed"),
    (f"E 1 08 {P} 2100", "1", "E-STOP on the PC app itself, of PTS 1 alone"),
    ("ST", f"{P + 1} 0 0 0 0", "from the PC app"),
    (late(1), "1", "a jog already on its way: dropped"),
    ("X 6999", "0", "no word from the PC app for 4999 ms: still stopped"),
    (late(1), "1", "still stopped"),
    ("X 7000", "1", "5000 ms: the claim lapses..."),
    ("ST", "0 0 0 0 0", "... and the stop with it"),
    (late(1), "0", "nothing to drop"),
    (f"{on(1)} 8000", said("cv_on", 1), "the PC app back after 6 s: a fresh claim"),
    (late(1), "0", "moves its camera"),
    (f"E 1 08 {O} 8100", "1", "stopped from OSC"),
    (f"{on(1)} 13001", said("cv_on", 1), "a claim after the last one had lapsed, before the hub looked: a fresh one"),
    (late(1), "0", "moves its camera"),
    (f"{on(2)} 13100", said("cv_on", 2), "a second PC app's CV Track, on PTS 2"),
    (f"{on(5)} 13100", said("cv_on", 5), "and a third's, on PTS 5"),
    (f"E 2 08 {D} 13200", "2", "E-STOP of PTS 2 alone"),
    (late(1), "0", "PTS 1 goes on"),
    (late(2), "1", "PTS 2 does not"),
    (f"E 0 08 {W} 13300", str(1 | 1 << 4), "E-STOP of all: the other two, PTS 2 was said"),
    ("ST", f"{W + 1} {D + 1} 0 0 {W + 1}", "each from where it was stopped first"),
    ("RESET", None, "the hub restarts"),
    (late(1), "0", "nothing claimed, nothing dropped"),
    (f"{on(NUM_MOUNTS)} 10", said("cv_on", NUM_MOUNTS), "the last camera there can be"),
    (f"E 0 08 {W} 20", str(1 << (NUM_MOUNTS - 1)), "taken like any other"),
    (late(NUM_MOUNTS), "1", "its jogs dropped"),
    ("RESET", None, "across millis() wrapping"),
    (f"{on(1)} 4294967000", said("cv_on", 1), "claimed just before the wrap"),
    (f"E 0 08 {W} 50", "1", "stopped 346 ms on, past it"),
]
out = run([c for c, _, _ in estop])
for (c, want, what), g in zip(estop, out):
    if want is None:
        continue
    got = g.split()[0] if c.startswith("T ") else g.strip()
    if c == "ST":
        want += " 0" * (NUM_MOUNTS - 5)
    assert got == want, f"{what}: `{c}` gave {g!r}, not {want!r}"
print("   from anywhere, of one or of all: each camera CV Track has is said once; its jogs\n"
      "   go nowhere from then on and every other jog goes; told again with each claim it\n"
      "   goes on to make; let go, lapsed or claimed afresh, its camera moves again   OK")

# ---- 6. the hub's words ---------------------------------------------------------------------------
print("\n6. the hub's words:")
why_c, src_c = (l.split("|")[:-1] for l in run(["TXT"]))
page_why = dict((int(k), v) for k, v in re.findall(r"(\d+): '([^']+)'", re.search(r"const MC_WHY = \{(.*?)\};", PAGE, re.S).group(1)))
page_src = dict((int(k), v) for k, v in re.findall(r"(\d+): '([^']+)'", re.search(r"const MC_SRC = \{(.*?)\};", PAGE, re.S).group(1)))
assert set(page_why) == set(WHY.values()), (sorted(page_why), sorted(WHY.values()))
for code, text in page_why.items():
    assert why_c[code] == text, f"why {code}: the hub says {why_c[code]!r}, its page {text!r}"
assert set(page_src) == set(SRC.values()) - {SRC["MC_SRC_HUB"]}, page_src
for code, text in page_src.items():
    assert src_c[code] == text, f"source {code}: the hub says {src_c[code]!r}, its page {text!r}"
assert src_c[SRC["MC_SRC_HUB"]] == "" and why_c[0] == "moved" and why_c[11] == "moved"
for name, val in COMMANDS.items():
    if name.startswith("CMD_MC_") and name not in CLAIMS:     # CV Track's is the PC app's, not the page's
        m = re.search(rf"\b{name} = 0x([0-9A-F]+)", PAGE)
        assert m and int(m.group(1), 16) == val, f"the hub's page has {name} wrong or missing"
print("   the hub's log and its page say the same words for every reason and source;\n"
      "   the page's command numbers are protocol.h's   OK")

# ---- 7. where it is wired ---------------------------------------------------------------------------
print("\n7. where it is wired (esp32_hub_eth.ino):")
assert '#include "../shared/multicam_hold.h"' in HUB
fwd = body(HUB, "static void forward_to_mounts(const ParsedPacket &pkt, uint8_t src, uint32_t from) {")
order = ["handle_names_cmd(pkt)", "if (handle_multicam_cmd(pkt, src, src == MC_SRC_WEB ? from : 0)) return;",
         "if (mc_cv_late(&_mc, pkt.mount_id, pkt.cmd, pkt.payload, pkt.payload_len, src))\n        return;",
         "if (estop_note_cmd(pkt.mount_id, pkt.cmd, pkt.payload, pkt.payload_len, src, from))\n        return;",
         "multicam_note_cmd(pkt.mount_id, pkt.cmd, pkt.payload, pkt.payload_len, src);", "send_to_mount_routed("]
missing = [x for x in order if x not in fwd]
assert not missing, f"forward_to_mounts lost {missing}"
at = [fwd.index(x) for x in order]
assert at == sorted(at), "forward_to_mounts: the tracker's commands, then the hold, before anything reaches a mount"
assert fwd.index("multicam_note_cmd(") < fwd.index("broadcast_to_mounts_routed("), "a broadcast passes the hold too"
assert re.search(r"if \(pkt\.cmd == CMD_JOG && pkt\.payload_len >= 10 &&\s*"
                 r"!\(pkt\.payload_len >= MC_JOG_LEN && pkt\.payload\[10\] == MC_PAN_TILT\)\) \{\s*uint8_t pt = ", fwd), \
    "CV Track runs at the mount's fastest speed: its jogs would turn the displays' speed dials to it"
calls = re.findall(r"forward_to_mounts\(pkt(?:, ([\w.]+(?:, [^;]+)?))?\);", HUB)
assert sorted(calls) == ["MC_SRC_PC", "MC_SRC_PC, (uint32_t)i + 1", "MC_SRC_WEB, ws_msg.client"], \
    f"the WebSocket is the web app, USB and TCP the PC app, each connection by its number: {calls}"
ws = HUB[HUB.index("// ---- WebSocket RX → mounts"):]
assert "forward_to_mounts(pkt, MC_SRC_WEB, ws_msg.client);" in ws[:ws.index("MARK(SEC_WS);")]
assert re.search(r"msg\.client\s*=\s*client->id\(\);", body(HUB, "static void on_ws_event(")), \
    "a page's command no longer says which page: a camera's holder cannot be told from one that has gone"
ui = body(HUB, "static void ui_send_to_mount(uint8_t mount_id, CmdType cmd,\n"
               "                              const uint8_t *payload, uint8_t plen, uint8_t src) {")
said = [l.strip() for l in ui.split("{", 1)[1].splitlines() if l.strip() and not l.strip().startswith("//")]
assert said[0].startswith("if (estop_note_cmd(mount_id, cmd, payload, plen, src, ") and said[0].endswith(")) return;") and \
    said[1].startswith("multicam_note_cmd(mount_id, cmd, payload, plen, src);"), \
    f"ui_send_to_mount: the E-STOP's rule and the hold first, as forward_to_mounts: {said[:2]}"
assert "uint8_t src = MC_SRC_HUB);" in HUB, "ui_send_to_mount's source defaults to the hub's own"
assert "ui_send_to_mount(mount_id, cmd, d + 3, plen, MC_SRC_DISPLAY);" in HUB, "a display's command names itself"
osc = HUB[HUB.index("static void osc_send_jog_pkt(uint8_t mid) {"):HUB.index("static void osc_handle_message(")]
osc_calls = re.findall(r"ui_send_to_mount\(([^;\n]*)\);", osc)
assert osc_calls and all(c.rstrip().endswith("MC_SRC_OSC") for c in osc_calls), \
    f"every OSC command names itself: {[c for c in osc_calls if not c.endswith('MC_SRC_OSC')]}"
others = [c for c in re.findall(r"^[^/\n]*\bui_send_to_mount\(([^;\n]*)\);", HUB.replace(osc, ""), re.M)
          if "MC_SRC_" not in c]
assert len(others) >= 5, others
for c in others:
    cmd = c.split(",")[1].strip()
    assert cmd in kept, f"ui_send_to_mount({c}) sends {cmd}, a move, as the hub's own: name where it came from"
mc = body(HUB, "static bool handle_multicam_cmd(const ParsedPacket &pkt, uint8_t src, uint32_t client) {")
for need in ("cam ? pkt.mount_id - 1 : 0;", "cam ? _mount_pt_preset[i] : 0;", "cam ? _mount_sl_preset[i] : 0;",
             "build_packet(raw, pkt.mount_id, pkt.seq, CMD_JOG, jog, MC_JOG_LEN)",
             "send_to_mount_routed(pkt.mount_id - 1, raw, raw_len)",
             "_mc.held[i] && _ws.hasClient(_mc.via[i])",
             "const uint16_t who = mc_tracker(pkt.cmd, pkt.payload, pkt.payload_len);"):
    assert need in mc, f"handle_multicam_cmd: no {need}"
assert "forward_to_mounts" not in mc and "disp_update_preset" not in mc, \
    "the tracker's jog must go straight to the mount: through the display intercept it puts 100 a second on its UART"
tell = body(HUB, "static void mc_tell(uint8_t mount_id, uint8_t why, uint8_t src, uint16_t tracker = 0) {")
assert "{ why, src, (uint8_t)(tracker >> 8), (uint8_t)tracker }" in tell and "CMD_MC_RELEASED, pl, sizeof(pl))" in tell \
    and "_ws.binaryAll(" in tell
assert "_ws.client(" not in re.sub(r"//.*", "", HUB), \
    "one WebSocket client by its pointer: the library gives up the lock that keeps it alive before handing it over"
note = body(HUB, "static void multicam_note_cmd(uint8_t mount_id, uint8_t cmd, const uint8_t *payload,\n"
                 "                              uint8_t plen, uint8_t src) {")
assert "mc_from_operator(&_mc, mount_id, cmd, payload, plen, src, millis())" in note \
    and "mc_tell((uint8_t)(i + 1), _mc.why[i], _mc.src[i]);" in note \
    and "[MULTICAM]" in note, "a release is logged and said"
assert "if (pkt.cmd == CMD_JOG || pkt.cmd == CMD_MC_JOG) _ws_last_jog_ms = millis();" in ws, \
    "the tracker's jogs load the radio as a phone's do: they slow STATUS to the web app the same way\n" \
    "    (once a second per mount: tools/test_ws_jog_status.py)"
pc = mc[mc.index("{") + 1:mc.index("const bool    cam = pkt.mount_id")]     # CV Track's claim, ahead of the rest
assert pc.lstrip().startswith("if (pkt.cmd == CMD_MC_PC_TRACK) {") and pc.rstrip().endswith("return true;\n    }"), \
    "handle_multicam_cmd: CV Track's claim first, and always consumed: it is the hub's, never a mount's"
assert "mc_from_pc_track(&_mc, src, pkt.payload, pkt.payload_len, millis(), &cam)" in pc, \
    "handle_multicam_cmd: the claim judged with where it came from"


def branch(src, act):
    i = src.index(f"act == {act}")
    j = src.find("} else if", i)
    return src[i:j if j >= 0 else len(src)]


for act, need in (("MC_CV_TOOK", "mc_tell(cam, MC_WHY_CV, MC_SRC_PC);"), ("MC_CV_ON", ""), ("MC_CV_OFF", "")):
    b = branch(pc, act)
    assert "[MULTICAM]" in b and need in b, f"handle_multicam_cmd: {act} logged{' and said' if need else ''}"
for act, need in (("MC_REFUSED", "mc_tell(pkt.mount_id, _mc.why[i], _mc.src[i], who);"),
                  ("MC_ANOTHERS", "mc_tell(pkt.mount_id, MC_WHY_TRACKER, MC_SRC_HUB, who);")):
    b = branch(mc, act)
    assert "[MULTICAM]" in b and need in b, \
        f"handle_multicam_cmd: {act} logged, and said to the one that asked: told to all, the other would let go of its own"
assert "mc_tell(pkt.mount_id, _mc.why[i], _mc.src[i], who);" in branch(mc, "MC_TELL"), "handle_multicam_cmd: said to the one that asked"
m = re.search(r"else if \(([^{}]*)\) \{(?=[^\n]*\n)(?:(?!\n    \}).)*?send_to_mount_routed\(", mc, re.S)
assert m and set(re.findall(r"act == (\w+)", m.group(1))) == {"MC_SEND", "MC_RETAKEN", "MC_TAKEN_OVER"}, \
    f"handle_multicam_cmd: the jogs that go on to the mount: {m and m.group(1)}"
loop = body(HUB, "void loop() {")
assert "mc_cv_expire(&_mc, now)" in loop, "loop(): a lapsed CV Track claim is never looked for"
at = loop.index("mc_cv_expire(&_mc, now)")
code = re.sub(r"/\*.*?\*/", "", re.sub(r"//[^\n]*", "", loop[:at]), flags=re.S)      # its comments say "return"
assert not re.search(r"\breturn\b", code), "the lapse is looked for on every pass: nothing in loop() may return first"
assert "now = millis();" in loop[:at], "loop(): the lapse judged at a fresh millis()"
assert "[MULTICAM] PTS %d: no word from CV Track" in loop[at:at + 600] and "MC_PC_TRACK_LEASE_MS" in loop[at:at + 600], \
    "a lapsed claim is logged"
print("   the WebSocket, USB, TCP, the displays and OSC each name themselves and pass\n"
      "   the hold before a mount; the tracker's commands first; its jog straight to the\n"
      "   mount at the preset it names; a release logged and said; CV Track's claim\n"
      "   judged by where it came from, logged, said; its lapse looked for every pass; its\n"
      "   late jogs dropped before they reach anything, an E-STOP that takes it told to\n"
      "   the PC apps   OK")

print("\nALL CHECKS PASSED")
