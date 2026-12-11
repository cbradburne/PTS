"""A camera gets one Bluetooth write at a time, a held button sends the value it
reached, and the camera's own answer to every write reaches the log.

The mount handed every CMD_CAM_CONTROL straight to NimBLE, which sends up to
four writes without waiting for the camera to answer and refuses the rest.  A
held − or + in the PC app's camera panel repeats every 120 ms; the camera
answers in 100-400 ms.  On 2026-11-27 two six-command bursts (cam3 12:08:06,
cam2 12:10:08) each ended in CAMERA WRITE FAILED.  And the writes went with no
callback, so a camera that refused one was invisible: on 2026-12-11 cam1's
camera ignored three autofocus presses and the log could only say the mount
had passed them on.

  1. shared/cam_cmd_queue.h, compiled here: which commands replace one another
     and which never do, order kept, full; then a held button against a slow
     camera — never two writes out, the camera ends on the last value pressed,
     everything else delivered once and in order;
  2. the mount sketch: the one place that writes, its callback, the pump every
     pass, the backstop, a dropped link, the health report's camera part;
  3. the PC: what the health line says about the camera's commands.

Run directly, or via tools/run_tests.sh.
"""
import os, sys, pathlib, re, shutil, struct, subprocess, tempfile, logging
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent
SHARED = REPO / "firmware" / "shared"
INO = (REPO / "firmware/esp_mount_amoled175/esp_mount_amoled175.ino").read_text()
BLE = (REPO / "firmware/esp_mount_amoled175/ble_camera.h").read_text()

DRIVER = r"""
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <vector>
#include "cam_cmd_queue.h"

// A Blackmagic command of n bytes: camera, category, parameter, type, operation,
// then one byte of value.
static void make(uint8_t *d, unsigned n, unsigned dest, unsigned cat, unsigned par,
                 unsigned type, unsigned op, unsigned val) {
    memset(d, 0, 64);
    d[0] = (uint8_t)dest;
    d[1] = (uint8_t)(n > 4 ? n - 4 : 0);
    if (n > 4) d[4] = (uint8_t)cat;
    if (n > 5) d[5] = (uint8_t)par;
    if (n > 6) d[6] = (uint8_t)type;
    if (n > 7) d[7] = (uint8_t)op;
    if (n > 8) d[8] = (uint8_t)val;
}

static int ops() {                      // one rule at a time, from stdin
    CamCmdQueue<4, 16> q;
    char op;
    while (scanf(" %c", &op) == 1) {
        if (op == 'o') {                // offer <len> <dest> <cat> <param> <type> <op> <value>
            unsigned n, de, c, p, t, o, v;
            if (scanf("%u %u %u %u %u %u %u", &n, &de, &c, &p, &t, &o, &v) != 7) return 1;
            uint8_t d[64];
            make(d, n, de, c, p, t, o, v);
            printf("%d\n", (int)q.offer(d, n));
        } else if (op == 'n') {         // next: 1 <len> <cat> <param> <op> <value>, or 0
            uint8_t d[16]; uint16_t n = 0;
            if (q.next(d, &n)) printf("1 %u %u %u %u %u\n", n, d[4], d[5], d[7], n > 8 ? d[8] : 0);
            else printf("0\n");
        } else if (op == 'c') {         // clear
            printf("%u\n", q.clear());
        } else if (op == 'k') {         // how many wait
            printf("%u\n", q.count);
        }
    }
    return 0;
}

// Eight seconds of a mount, 1 ms a step, with the sketch's rules: a command is
// offered and pumped at once; loop() pumps every 10 ms; one write is out until
// the camera answers it, 120-400 ms later, and the camera applies what it got.
// From 1 s to 4 s a held focus + repeats every 120 ms; iris, autofocus and
// tally are pressed in the middle of it; at 5 s six offsets go in a burst.
static int sim() {
    static CamCmdQueue<8, 40> q;
    uint32_t rnd = 12345;
    auto answer_ms = [&]() { rnd = rnd * 1103515245u + 12345u; return 120u + (rnd >> 16) % 281u; };
    bool out = false; uint32_t answer_at = 0;
    uint8_t cur[40]; uint16_t curn = 0;
    unsigned full = 0, replaced = 0, writes = 0;
    unsigned focus_pressed = 0, focus_writes = 0, focus_backwards = 0, cam_focus = 0;
    unsigned iris_writes = 0, cam_iris = 0, af_writes = 0, tally_writes = 0, cam_tally = 0;
    uint32_t settled_at = 0;
    std::vector<unsigned> offsets;
    // The same presses without the queue: every one written at once, answered
    // one after another, and NimBLE refusing a fifth while four are out.
    uint32_t orand = 777, old_last_answer = 0;
    std::vector<uint32_t> old_out;
    unsigned old_refused = 0;

    auto apply = [&](const uint8_t *d, uint16_t n, uint32_t t) {
        (void)n;
        if (d[4] == 0 && d[5] == 0 && d[7] == 0) {
            focus_writes++;
            if (d[8] < cam_focus) focus_backwards++;
            cam_focus = d[8];
            if (cam_focus == focus_pressed && t > 4000 && !settled_at) settled_at = t;
        } else if (d[4] == 0 && d[5] == 0 && d[7] == 1) {
            offsets.push_back(d[8]);
        } else if (d[4] == 0 && d[5] == 3) {
            iris_writes++; cam_iris = d[8];
        } else if (d[4] == 0 && d[5] == 1) {
            af_writes++;
        } else if (d[4] == 5 && d[5] == 0) {
            tally_writes++; cam_tally = d[8];
        }
    };
    auto pump = [&](uint32_t t) {
        if (out || !q.count) return;
        q.next(cur, &curn);
        out = true; writes++;
        answer_at = t + answer_ms();
    };
    auto press = [&](uint32_t t, unsigned n, unsigned cat, unsigned par, unsigned type,
                     unsigned op, unsigned val) {
        uint8_t d[64];
        make(d, n, 255, cat, par, type, op, val);
        // the old way
        unsigned busy = 0;
        for (uint32_t a : old_out) if (a > t) busy++;
        if (busy >= 4) old_refused++;
        else {
            orand = orand * 1103515245u + 12345u;
            old_last_answer = (old_last_answer > t ? old_last_answer : t) + 120u + (orand >> 16) % 281u;
            old_out.push_back(old_last_answer);
        }
        // this way
        switch (q.offer(d, n)) {
        case CamCmdQueue<8, 40>::REPLACED: replaced++; break;
        case CamCmdQueue<8, 40>::FULL:     full++;     break;
        default: break;
        }
        pump(t);
    };
    for (uint32_t t = 0; t < 8000; t++) {
        if (out && t >= answer_at) { out = false; apply(cur, curn, t); }   // the answer
        if (t >= 1000 && t <= 4000 && (t - 1000) % 120 == 0)
            press(t, 12, 0, 0, 128, 0, ++focus_pressed);                   // focus, held
        if (t == 2000) press(t, 12, 0, 3, 128, 0, 50);                     // iris
        if (t == 2500) press(t, 12, 0, 1, 1, 0, 0);                        // autofocus
        if (t == 3000) press(t, 12, 5, 0, 128, 0, 7);                      // tally
        if (t >= 5000 && t < 5720 && (t - 5000) % 120 == 0)
            press(t, 12, 0, 0, 128, 1, (t - 5000) / 120 + 1);              // six offsets
        if (t % 10 == 0) pump(t);                                          // loop()
    }
    printf("full %u\nreplaced %u\nwrites %u\nfocus_pressed %u\n"
           "focus_writes %u\nfocus_backwards %u\ncam_focus %u\nsettle_ms %d\n"
           "iris_writes %u\ncam_iris %u\naf_writes %u\ntally_writes %u\ncam_tally %u\n"
           "old_refused %u\n",
           full, replaced, writes, focus_pressed, focus_writes, focus_backwards,
           cam_focus, settled_at ? (int)(settled_at - 4000) : -1, iris_writes, cam_iris,
           af_writes, tally_writes, cam_tally, old_refused);
    printf("offsets");
    for (unsigned v : offsets) printf(" %u", v);
    printf("\n");
    return 0;
}

int main(int argc, char **argv) { return (argc > 1 && argv[1][0] == 's') ? sim() : ops(); }
"""

# ---- 1. the queue ----------------------------------------------------------------
print("1. shared/cam_cmd_queue.h:")
cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if cxx:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="camq-"))
    (tmp / "d.cpp").write_text(DRIVER)
    r = subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(SHARED),
                        str(tmp / "d.cpp"), "-o", str(tmp / "d")], capture_output=True, text=True)
    assert r.returncode == 0, "cam_cmd_queue.h does not compile cleanly:\n" + r.stderr[:2000]

    def run(script):
        return subprocess.run([str(tmp / "d")], input=script, capture_output=True,
                              text=True, check=True).stdout.split("\n")[:-1]

    QUEUED, REPLACED, FULL, BAD = "0", "1", "2", "3"
    FOCUS = "12 255 0 0 128 0 "          # an assign of focus; the value follows
    got = run("o " + FOCUS + "10\n" "o " + FOCUS + "20\n" "k\n" "n\n" "n\n")
    assert got == [QUEUED, REPLACED, "1", "1 12 0 0 0 20", "0"], got
    print("   a newer value of the same setting replaces the one waiting      OK")
    got = run("o " + FOCUS + "1\n" "o 12 255 0 3 128 0 1\n" "c\n" "k\n" "n\n")
    assert got == [QUEUED, QUEUED, "2", "0", "0"], \
        f"clear() does not empty the queue, or does not say how many it dropped: {got}"
    print("   clear() empties it and says how many it threw away               OK")
    got = run("o " + FOCUS + "10\n" "o 12 255 0 3 128 0 50\n" "o " + FOCUS + "30\n"
              "n\n" "n\n")
    assert got == [QUEUED, QUEUED, REPLACED, "1 12 0 0 0 30", "1 12 0 3 0 50"], got
    print("   ...in its place in the line, so other settings keep their order  OK")
    got = run("o " + FOCUS + "10\n" "n\n" "o " + FOCUS + "11\n" "n\n")
    assert got == [QUEUED, "1 12 0 0 0 10", QUEUED, "1 12 0 0 0 11"], got
    print("   one already taken for sending is never replaced                  OK")
    got = run("o 12 255 0 0 128 1 1\n" "o 12 255 0 0 128 1 2\n" "k\n")
    assert got == [QUEUED, QUEUED, "2"], f"two offsets merged: {got}"
    got = run("o " + FOCUS + "5\n" "o 12 255 0 0 128 1 1\n" "o " + FOCUS + "6\n" "k\n")
    assert got == [QUEUED, QUEUED, REPLACED, "2"], f"an assign and an offset merged: {got}"
    print("   offsets never merge, with each other or with an assign           OK")
    got = run("o 12 1 0 0 128 0 5\n" "o 12 2 0 0 128 0 6\n" "k\n")
    assert got == [QUEUED, QUEUED, "2"], f"two cameras' commands merged: {got}"
    got = run("o 12 255 0 0 128 0 5\n" "o 12 255 1 0 128 0 6\n" "k\n")
    assert got == [QUEUED, QUEUED, "2"], f"two categories merged: {got}"
    got = run("o 12 255 0 0 128 0 5\n" "o 12 255 0 0 2 0 6\n" "k\n")
    assert got == [QUEUED, QUEUED, "2"], f"two data types merged: {got}"
    got = run("o 12 255 0 0 128 0 5\n" "o 16 255 0 0 128 0 6\n" "k\n")
    assert got == [QUEUED, QUEUED, "2"], f"two lengths merged: {got}"
    # The slot first holds a whole assign, so a 6-byte command read past its
    # end would find "assign" there and merge.
    got = run("o 12 255 0 0 0 0 0\n" "c\n" "o 6 255 0 0 0 0 0\n" "o 6 255 0 0 0 0 0\n" "k\n")
    assert got == [QUEUED, "1", QUEUED, QUEUED, "2"], f"commands too short to read merged: {got}"
    print("   another camera, category, type or length, or too short: no merge  OK")
    got = run("o 12 255 0 0 128 0 1\n" "o 12 255 0 1 128 0 1\n" "o 12 255 0 2 128 0 1\n"
              "o 12 255 0 3 128 0 1\n" "o 12 255 0 4 128 0 1\n" "o 12 255 0 2 128 0 9\n"
              "k\n")
    assert got == [QUEUED] * 4 + [FULL, REPLACED, "4"], got
    print("   full: a new setting is refused, a newer value still replaces     OK")
    assert run("o 0 255 0 0 128 0 1\n" "o 17 255 0 0 128 0 1\n" "k\n") == [BAD, BAD, "0"]
    print("   empty or too long: refused                                        OK")

    out = subprocess.run([str(tmp / "d"), "sim"], capture_output=True, text=True,
                         check=True).stdout
    sim, offsets = {}, None
    for l in out.splitlines():
        k, *v = l.split()
        if k == "offsets":
            offsets = [int(x) for x in v]
        else:
            sim[k] = int(v[0])
    assert sim["full"] == 0, f"the queue filled: {sim}"
    assert sim["cam_focus"] == sim["focus_pressed"], \
        f"the camera did not end on the last value pressed: {sim}"
    assert sim["focus_backwards"] == 0, f"the camera's focus went backwards: {sim}"
    assert 0 <= sim["settle_ms"] <= 800, \
        f"the last value reached the camera {sim['settle_ms']} ms after the last press: {sim}"
    assert sim["focus_writes"] < sim["focus_pressed"] and sim["replaced"] > 0, \
        f"nothing was replaced, so a held button still sends every step: {sim}"
    assert (sim["iris_writes"], sim["cam_iris"], sim["af_writes"],
            sim["tally_writes"], sim["cam_tally"]) == (1, 50, 1, 1, 7), \
        f"a command pressed during the held button was lost or doubled: {sim}"
    assert offsets == [1, 2, 3, 4, 5, 6], f"offsets lost, merged or out of order: {offsets}"
    assert sim["old_refused"] > 0, f"the same presses without the queue were fine: {sim}"
    print("   a held focus for 3 s against a camera answering in 120-400 ms: one")
    print("   write out at a time, %d presses sent as %d writes, the camera on the"
          % (sim["focus_pressed"], sim["focus_writes"]))
    print("   last value %d ms after the last press; iris, autofocus and tally once"
          % sim["settle_ms"])
    print("   each; six offsets all, in order.  Without the queue: %d refused   OK"
          % sim["old_refused"])
    shutil.rmtree(tmp, ignore_errors=True)
else:
    print("   no C++ compiler: the queue is not run here")

# ---- 2. the mount sketch ------------------------------------------------------------
print("\n2. the mount sketch:")
ble = re.sub(r"//[^\n]*", "", BLE)
ino = re.sub(r"//[^\n]*", "", INO)


def body(code, sig):
    b = code[code.index(sig):]
    return b[:b.index("\n}\n")]


def before(code, a, b):
    """Both are there, a first."""
    i, j = code.find(a), code.find(b)
    return 0 <= i < j


def after(code, a):
    """What follows a, or nothing when a is not there."""
    i = code.find(a)
    return code[i:] if i >= 0 else ""


assert "_bc_write_err" not in ble and "_bc_write_err" not in ino, \
    "the old write-error latch is still in the sketch"
writes = re.findall(r"ble_gattc_write_flat\(_bc_conn, _bc_ctrl_handle,", ble)
pump = body(ble, "static void bc_pump() {")
assert len(writes) == 1 and "ble_gattc_write_flat(_bc_conn, _bc_ctrl_handle, d, n,\n" \
       "                                  bc_on_write, (void *)(uintptr_t)id);" in pump, \
    "camera commands are written somewhere other than bc_pump(), or without the callback"
send = body(ble, "bool ble_cam_send(const uint8_t *cmd, uint16_t len) {")
assert "ble_gattc_write_flat" not in send and "_bc_wq.offer(cmd, len)" in send \
       and "bc_pump();" in send, "ble_cam_send() does not queue the command and pump"
poll = body(ble, "static void ble_cam_poll() {")
assert poll.split("{", 1)[1].strip().startswith("bc_pump();"), \
    "ble_cam_poll() does not pump first, before its early returns"
assert "ble_cam_poll();" in body(ino, "void loop() {"), "loop() no longer polls the camera"
print("   one place writes to the camera, with a callback; every command is")
print("   queued; the pump runs first in every pass                         OK")

cb = body(ble, "static int bc_on_write(")
assert re.search(r"portENTER_CRITICAL\(&_bc_wr_mux\);\s*if \(id == _bc_wr_out\) \{\s*"
                 r"_bc_wr_out\s*= 0;", cb) and "portEXIT_CRITICAL(&_bc_wr_mux);" in cb, \
    "the callback releases a write without checking, under the lock, that it is the one out"
assert before(pump, "if (out || !_bc_wq.count) return;", "_bc_wq.next(d, &n);"), \
    "the pump takes the next command while a write is still out"
assert before(pump, "_bc_wr_out = id;", "ble_gattc_write_flat("), \
    "the write goes before it is marked as out, so its answer could be ignored"
refused = after(pump, "if (rc) {")
assert "if (_bc_wr_out == id) _bc_wr_out = 0;" in refused and \
       "bc_cmd_failed((uint16_t)rc);" in refused, \
    "a write NimBLE refuses on the spot stays marked as out, or is not counted"
m = re.search(r"#define CAM_WR_GIVE_UP_MS\s+(\d+)UL", ble)
give_up = int(m.group(1)) if m else 0
assert give_up > 30000 and "> CAM_WR_GIVE_UP_MS" in pump and \
       "bc_cmd_failed(CAM_FAIL_NO_ANSWER);" in pump, \
    "no backstop past NimBLE's 30 s, so a lost callback would stop camera control"
gone = after(pump, "if (!_bc_connected || !_bc_ctrl_handle) {")
assert "_bc_wq.clear();" in gone and "bc_cmd_failed(CAM_FAIL_NOT_CONNECTED, n);" in gone, \
    "a dropped link's waiting commands are kept for the next link, or not counted"
for want in ("static_assert(BLE_HS_ENOTCONN == CAM_FAIL_NOT_CONNECTED",
             "static_assert(BLE_HS_ETIMEOUT == CAM_FAIL_TIMEOUT",
             "static_assert(BLE_HS_ERR_ATT_BASE == CAM_FAIL_ATT_BASE"):
    assert want in ble, f"no build check that the PC's code is NimBLE's: {want}"
print("   only the write out is released; the next waits for it; a refusal")
print("   is counted; a %d s backstop; a dropped link's leftovers counted   OK"
      % (give_up // 1000))

flags = body(ble, "static uint8_t ble_cam_health_flags() {")
assert "(_bc_n_failed   ? HEALTH_FLAG_CAM_WR_ERR : 0)" in flags and \
       not re.search(r"_bc_n_failed\s*=", flags), \
    "CAMERA WRITE FAILED does not come from this window's failures, or the flags clear them"
health = body(ino, "static void send_health(bool anomaly) {")
take = ("ble_cam_take_cmd_window(&t.cam_sent, &t.cam_replaced, &t.cam_failed,\n"
        "                            &t.cam_fail_code, &t.cam_slowest_ms);")
assert health.count(take) == 1 and before(health, "ble_cam_health_flags()", take) \
       and before(health, take, "encode_health_bridge_tail(p + 24, &t);"), \
    "the health report does not take the camera window once, after the flags read it"
win = body(ble, "static void ble_cam_take_cmd_window(")
assert "_bc_n_sent = _bc_n_replaced = _bc_n_failed = 0;" in win, \
    "the camera counts are not cleared per report"
assert before(ino, '#include "../shared/cam_cmd_queue.h"', '#include "ble_camera.h"'), \
    "ble_camera.h is included before the queue it uses"
print("   the flag and the counts describe the same window, taken once a report OK")

# ---- 3. the PC ----------------------------------------------------------------------
print("\n3. what the PC says:")
sys.path.insert(0, str(REPO / "pc_app"))
from comms import protocol as P
for code, words in (
        (P.CAM_FAIL_ATT_BASE + 0x03, "the camera refused it: write not permitted (ATT 0x03)"),
        (P.CAM_FAIL_ATT_BASE + 0x80, "the camera refused it: application error (ATT 0x80)"),
        (P.CAM_FAIL_TIMEOUT, "the camera did not answer within 30 s"),
        (P.CAM_FAIL_NOT_CONNECTED, "the camera link dropped before it was sent or answered"),
        (6, "Bluetooth would not send it (NimBLE 6)"),
        (P.CAM_FAIL_QUEUE_FULL, "too many different settings already waiting, so it was dropped"),
        (P.CAM_FAIL_NO_ANSWER, "no answer at all, not even Bluetooth's own timeout")):
    assert P.describe_cam_fail(code) == words, \
        f"failure code 0x{code:X} is named {P.describe_cam_fail(code)!r}, not {words!r}"
print("   every failure code has its own words                              OK")
try:
    from PyQt6.QtCore import QCoreApplication
except ImportError:
    print("   PyQt6 not installed: the bridge needs it, skipping the health line.")
    print("\nALL CHECKS PASSED")
    sys.exit(0)
import threading
from comms import bridge as B
from comms.protocol import Packet, Cmd
app = QCoreApplication.instance() or QCoreApplication([])


class Lines(logging.Handler):
    def __init__(self): super().__init__(); self.got = []
    def emit(self, r): self.got.append(r.getMessage())


lines = Lines()
logging.getLogger(B.__name__).addHandler(lines)
logging.getLogger(B.__name__).setLevel(logging.INFO)
b = B.Bridge.__new__(B.Bridge)
b._diag_lock = threading.Lock()
b._node_uptime = {}; b._sat_names = {}; b._cam_ble = {}
b._node_state_cur = {}; b._node_state_prev = {}
b._node_state_written = 0.0; b._node_state_path = None
TAIL36 = struct.pack(">IIIHHHHHHHHHHHH", 65000, 58000, 30000, 0, 0, 12288, 0, 13, 0,
                     0, 0, 0, 0, 0, 0)
LINKED = P.HEALTH_FLAG_BLE_BUILD | P.HEALTH_FLAG_BLE_LINK | P.HEALTH_FLAG_CAM_SUBSCR \
         | P.HEALTH_FLAG_CAM_RX


def health_line(flags, tail):
    lines.got = []
    pl = struct.pack(">BBIIIHHbBI", 1, 1, 36000, 8400000, 8390000, 10, 1, -40, flags, 0) + tail
    b._note_node_health(Packet(mount_id=1, seq=0, cmd=Cmd.HEALTH, payload=pl))
    return [l for l in lines.got if l.startswith("NODE HEALTH")][-1]


def cam(sent, replaced, failed, code, slowest):
    return TAIL36 + struct.pack(">HHHHH", sent, replaced, failed, code, slowest)


line = health_line(LINKED, cam(3, 7, 0, 0, 212))
assert line.endswith("| BLE PAIRED (subscribed, camera reporting) | camera commands: "
                     "3 sent, 7 replaced by a newer value, slowest answer 212 ms"), \
    "the window's camera commands are missing from the line, or misread: " + line
line = health_line(LINKED, cam(2, 0, 0, 0, 150))
assert line.endswith("| camera commands: 2 sent, slowest answer 150 ms"), \
    "a window with nothing replaced still talks of replacing: " + line
assert health_line(LINKED, cam(0, 0, 0, 0, 0)).endswith(
    "| BLE PAIRED (subscribed, camera reporting)"), "a quiet window still talks"
print("   \"camera commands: 3 sent, 7 replaced by a newer value, slowest")
print("   answer 212 ms\", and nothing at all in a window with none         OK")
line = health_line(LINKED | P.HEALTH_FLAG_CAM_WR_ERR, cam(3, 0, 1, P.CAM_FAIL_ATT_BASE + 0x0E, 90))
assert line.endswith("| camera commands: 3 sent, slowest answer 90 ms | CAMERA WRITE FAILED "
                     "— 1 command; the last: the camera refused it: unlikely error "
                     "(ATT 0x0E)"), "a refusal does not say how many and why: " + line
line = health_line(LINKED | P.HEALTH_FLAG_CAM_WR_ERR, cam(0, 0, 3, P.CAM_FAIL_QUEUE_FULL, 0))
assert line.endswith("| CAMERA WRITE FAILED — 3 commands; the last: too many different "
                     "settings already waiting, so it was dropped"), \
    "a full queue does not say so: " + line
assert health_line(LINKED | P.HEALTH_FLAG_CAM_WR_ERR, TAIL36).endswith(
    "| BLE PAIRED (subscribed, camera reporting) | CAMERA WRITE FAILED"), \
    "firmware from before the queue no longer reads as it did"
print("   a failure says how many and why the last one did; a mount from")
print("   before the queue reads exactly as it did                         OK")

print("\nALL CHECKS PASSED")
