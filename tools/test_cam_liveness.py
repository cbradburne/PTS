"""The mount notices when its camera stops answering, and gets it back.

2026-12-08: mount 1, on 24/7, lost control of its camera every few days, and
only switching the camera off and on brought it back.  Two weeks of comms.log
had its health at "BLE PAIRED (subscribed, camera reporting)" in every sample,
the drop counter at 0, and not one CAMERA WRITE FAILED.  The mount only ever
reconnected after a disconnect event, and every write went out with no
callback, so whatever the camera answered was thrown away.

ble_camera.h now checks, and acts (see the liveness note there).

WHAT THIS TEST IS PROTECTING.

  a healthy link is left alone   writes answered, the liveness read answered —
                                 no relink, however long it runs
  refusals relink                CAM_WR_REFUSED_MAX error answers in a row drop
                                 the link; one success in between resets it
  silence relinks                the read timing out (NimBLE's ETIMEOUT), or no
                                 answer at all within CAM_ANSWER_MS
  the read waits its turn        never while a write is in flight
  relinking not helping          CAM_KICKS_BEFORE_RESET relinks with no answer
                                 between restart Bluetooth — once per
                                 CAM_RESET_GAP_MS, not every minute
  a drop that hangs              restarts Bluetooth after CAM_TERM_WAIT_MS
  routine refresh                a long-lived idle link is remade; a link in use
                                 is not, and a refresh is not evidence of a fault
  on demand                      CMD_CAM_RECONNECT: relink, or restart Bluetooth
  every step reported            MOUNT_EVENT_CAM_RELINK, in the layout that
                                 shared/protocol.h gives and the PC app reads
  the in-flight count            an answer that arrives before the send returns
                                 cannot make the count wrap

The liveness code is lifted out of ble_camera.h and run against a stand-in
NimBLE.  Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
BLE = (REPO / "firmware/esp_mount_amoled175/ble_camera.h").read_text()
INO = (REPO / "firmware/esp_mount_amoled175/esp_mount_amoled175.ino").read_text()


def braced(i: int) -> str:
    j = BLE.index("{", i)
    depth = 0
    for k in range(j, len(BLE)):
        depth += {"{": 1, "}": -1}.get(BLE[k], 0)
        if depth == 0:
            return BLE[i:k + 1]
    raise AssertionError("unbalanced braces")


def between(a: str, b: str) -> str:
    return BLE[BLE.index(a):BLE.index(b)]


fails = []


def check(cond, what):
    print(("  ok    " if cond else "  FAIL  ") + what)
    if not cond:
        fails.append(what)


# ---- source facts, checked without a compiler ----
print("source:")
check("bc_on_write, nullptr)" in BLE,
      "camera writes take a callback (the answer is no longer thrown away)")
check(BLE.count("ble_gattc_write_flat(_bc_conn, _bc_ctrl_handle, cmd, len, nullptr") == 0,
      "no camera write is left without one")
check("_bc_wr_done       = _bc_wr_sent;" in braced(BLE.index("case BLE_GAP_EVENT_DISCONNECT")),
      "a disconnect clears what was in flight")
check("_bc_never_ready = _bc_never_ready + 1" in braced(BLE.index("case BLE_GAP_EVENT_DISCONNECT")),
      "a link lost before it was usable is counted")
check("bc_liveness(now);" in braced(BLE.index("static void ble_cam_poll() {")),
      "the checks run from ble_cam_poll")
cam_cmd = INO.index("if (pkt.cmd == CMD_CAM_RECONNECT)")
check(cam_cmd < INO.index("Cycle the stored positions") and
      "ble_cam_reconnect(" in INO[cam_cmd:cam_cmd + 200],
      "CMD_CAM_RECONNECT is handled on the bridge and never reaches the Teensy")
check("ble_cam_on_event(" in INO and "send_to_hub(CMD_MOUNT_EVENT, p, n);" in INO,
      "the events go to the hub as CMD_MOUNT_EVENT")

# ---- the PC app reads the event the mount builds ----
sys.path.insert(0, str(REPO / "pc_app"))
try:
    from comms import mount_manager as mm
    from comms import protocol as P
    have_py = True
except Exception as e:          # PyQt6 missing: the suite runner says so
    print(f"  (PC app not importable here: {e}; skipping its half)")
    have_py = False

if not shutil.which("c++"):
    print("no C++ compiler — skipping the behavioural check.")
    print("\nALL CHECKS PASSED" if not fails else f"\n{len(fails)} FAILED")
    raise SystemExit(1 if fails else 0)

LIFT = (
    between("#ifndef CAM_PROBE_MS", "// Reported as MOUNT_EVENT_CAM_RELINK")
    + "static void (*_bc_event_cb)(const uint8_t *, uint8_t) = nullptr;\n"
    + "void ble_cam_on_event(void (*cb)(const uint8_t *, uint8_t)) { _bc_event_cb = cb; }\n"
    + between("// The camera's answer to a write.", "static int bc_gap_event(")
    + between("// Tell the sketch, which owns the radio.", "static void ble_cam_poll() {")
)

RIG = r"""
#include <cstdint>
#include <cstdio>
#include <cstring>
#include "@PROTO@"
// ---- a stand-in NimBLE ----
#define BLE_HS_CONN_HANDLE_NONE 0xFFFF
#define BLE_HS_ENOTCONN   7
#define BLE_HS_EAPP       9
#define BLE_HS_ETIMEOUT   13
#define BLE_HS_EDONE      14
#define BLE_HS_ERR_ATT_BASE 0x100
#define BLE_ERR_REM_USER_CONN_TERM 0x13
#define CAM_STATUS "7fe8691d-95dc-4fc5-8abd-ca74339b51b9"
#define CAM_CONTROL_MAX_LEN 40
struct ble_gatt_error { uint16_t status; uint16_t att_handle; };
struct ble_gatt_attr { uint16_t handle; uint16_t offset; void *om; };
struct ble_uuid_t { uint8_t type; };
union ble_uuid_any_t { ble_uuid_t u; uint8_t raw[20]; };
typedef int ble_gatt_attr_fn(uint16_t, const ble_gatt_error *, ble_gatt_attr *, void *);
static int ble_uuid_from_str(ble_uuid_any_t *, const char *) { return 0; }
static uint32_t _millis = 1000;
static uint32_t millis() { return _millis; }
static struct {
    template <class... A> void printf(const char *, A...) {}
    void println(const char * = "") {}
} Serial;
// the link
static volatile bool _bc_connected = false, _bc_have_bond = true, _bc_pair_mode = false;
static volatile bool _bc_scanning = false;
static bool _bc_chosen = true, _bc_subscribed = false, _bc_write_err = false;
static uint16_t _bc_conn = BLE_HS_CONN_HANDLE_NONE, _bc_ctrl_handle = 0;
static uint16_t _bc_svc_start = 0, _bc_svc_end = 0;
static uint32_t _bc_since_ms = 0, _bc_retry_ms = 0, _bc_slow_at_ms = 0;
static bool bc_scan_stop() { _bc_scanning = false; return true; }
// what the stand-in saw
static int n_write = 0, n_read = 0, n_term = 0, n_reset = 0;
static ble_gatt_attr_fn *w_cb = nullptr, *r_cb = nullptr;
static int answer_now = -1;     // >= 0: the write is answered before it returns
static int ble_gattc_write_flat(uint16_t c, uint16_t, const void *, uint16_t,
                                ble_gatt_attr_fn *cb, void *) {
    n_write++; w_cb = cb;
    if (answer_now >= 0) { ble_gatt_error e = {(uint16_t)answer_now, 0}; cb(c, &e, nullptr, nullptr); }
    return 0;
}
static int ble_gattc_read_by_uuid(uint16_t, uint16_t, uint16_t, const ble_uuid_t *,
                                  ble_gatt_attr_fn *cb, void *) { n_read++; r_cb = cb; return 0; }
static int ble_gap_terminate(uint16_t, uint8_t) { n_term++; return 0; }
static void ble_hs_sched_reset(int) { n_reset++; }
// events
static uint8_t ev[8][32]; static int n_ev = 0;
static void on_ev(const uint8_t *p, uint8_t n) { if (n_ev < 8) memcpy(ev[n_ev], p, n); n_ev++; }
// ---- lifted from ble_camera.h ----
@LIFT@
// ---- the rig ----
static void up() {                       // connect, encrypt, discover, subscribe
    _bc_conn = 1; _bc_connected = true; _bc_ctrl_handle = 20;
    _bc_svc_start = 10; _bc_svc_end = 40; _bc_since_ms = millis();
    _bc_subscribed = true; _bc_was_ready = true; _bc_never_ready = 0;
    _bc_link_n = _bc_link_n + 1; _bc_probe_ms = millis();
}
static void down() {                     // BLE_GAP_EVENT_DISCONNECT, as the handler does
    _bc_conn = BLE_HS_CONN_HANDLE_NONE; _bc_connected = false; _bc_ctrl_handle = 0;
    _bc_subscribed = false;
    if (!_bc_was_ready && _bc_never_ready < 255) _bc_never_ready = _bc_never_ready + 1;
    _bc_was_ready = false; _bc_wr_done = _bc_wr_sent; _bc_wr_wait_ms = 0;
    _bc_wr_refused = 0; _bc_probe_out = false; _bc_probe_fail = 0;
}
static void answer_write(int st) { ble_gatt_error e = {(uint16_t)st, 0}; w_cb(_bc_conn, &e, nullptr, nullptr); }
static void answer_read(int st)  { ble_gatt_error e = {(uint16_t)st, 0}; r_cb(_bc_conn, &e, nullptr, nullptr); }
static bool camera_reads = false;        // a camera that answers every read at once
static void run(uint32_t ms) {
    for (uint32_t t = 0; t < ms; t += 100) {
        _millis += 100; bc_liveness(millis());
        if (camera_reads && _bc_probe_out) answer_read(0);
    }
}
static const uint8_t AF[] = {0xFF, 4, 0, 0, 0, 1, 1, 0};
static void reset_counts() { n_write = n_read = n_term = n_reset = 0; n_ev = 0; }
static void fresh() {                    // a new boot
    down(); reset_counts();
    _bc_kick_ms = 0; _bc_kick_run = 0; _bc_never_ready = 0; _bc_kicks = 0; _bc_resets = 0;
    _bc_reset_ms = 0; _bc_down_ms = 0; _bc_down_why = 0; _bc_last_err = 0;
    _bc_last_cmd_ms = millis(); answer_now = -1; camera_reads = false;
    up();
}
int main() {
    ble_cam_on_event(on_ev);

    // A. healthy: two hours, commands answered, reads answered
    fresh(); camera_reads = true;
    for (int i = 0; i < 160; i++) {
        run(45000);
        if (i % 3 == 0) { ble_cam_send(AF, sizeof AF); run(200); answer_write(0); }
    }
    printf("A %d %d %d %d\n", n_term, n_reset, n_ev, n_read > 50);

    // B. three refusals in a row relink; a success in between resets the run
    fresh();
    for (int i = 0; i < 2; i++) { ble_cam_send(AF, sizeof AF); answer_write(0x105); }
    ble_cam_send(AF, sizeof AF); answer_write(0);
    for (int i = 0; i < 2; i++) { ble_cam_send(AF, sizeof AF); answer_write(0x105); }
    run(500);
    int b1 = n_term;
    ble_cam_send(AF, sizeof AF); answer_write(0x105);
    run(500);
    printf("B %d %d %d %d %d\n", b1, n_term, n_ev, ev[0][14], ev[0][15]);

    // C. the read times out
    fresh();
    run(46000);
    int c_read = n_read;
    answer_read(BLE_HS_ETIMEOUT);
    run(200);
    printf("C %d %d %d\n", c_read, n_term, ev[0][14]);

    // D. the read is never answered at all
    fresh();
    run(46000);
    run(34000);
    int d1 = n_term;
    run(2000);
    printf("D %d %d %d\n", d1, n_term, ev[0][14]);

    // E. no read while a write is in flight
    fresh();
    run(30000);
    ble_cam_send(AF, sizeof AF);
    run(20000);                           // the read is due, the write is out
    int e1 = n_read;
    answer_write(0);
    run(200);
    printf("E %d %d\n", e1, n_read);

    // F. relinking not helping -> Bluetooth restart, then not again for 30 min
    fresh();
    for (int k = 0; k < 3; k++) {
        run(46000); answer_read(BLE_HS_ETIMEOUT); run(200);
        down(); run(1000); up(); run(200);
    }
    run(200);
    int f1 = n_reset;
    for (int k = 0; k < 3; k++) {
        run(46000); answer_read(BLE_HS_ETIMEOUT); run(200);
        down(); run(1000); up(); run(200);
    }
    run(200);
    int f2 = n_reset;
    printf("F %d %d %d\n", f1, f2, _bc_resets);

    // G. an answer after a relink means it worked: no restart
    fresh();
    for (int k = 0; k < 3; k++) {
        run(46000); answer_read(BLE_HS_ETIMEOUT); run(200);
        down(); run(1000); up(); run(200);
        ble_cam_send(AF, sizeof AF); answer_write(0); run(200);
    }
    printf("G %d %d\n", n_reset, _bc_kick_run);

    // H. the drop hangs (no DISCONNECT) -> restart after CAM_TERM_WAIT_MS
    fresh();
    run(46000); answer_read(BLE_HS_ETIMEOUT); run(200);
    int h1 = n_reset;
    run(11000);
    printf("H %d %d %d\n", h1, n_reset, ev[n_ev - 1][14]);

    // I. routine refresh: idle long-lived link remade; one in use is not;
    //    and it does not count toward a restart
    fresh(); camera_reads = true;
    for (int i = 0; i < 13 * 80; i++) {          // 13 h, a command every ~5 min
        run(45000);
        if (i % 7 == 0) { ble_cam_send(AF, sizeof AF); answer_write(0); }
    }
    int i1 = n_term;
    for (int i = 0; i < 16; i++) run(45000);     // then 12 min untouched
    printf("I %d %d %d %d\n", i1, n_term, ev[0][14], _bc_kick_run);

    // J. on demand
    fresh();
    ble_cam_reconnect(false); run(200);
    int j1 = n_term, j_why = ev[0][14];
    down(); run(200);
    ble_cam_reconnect(true); run(200);
    printf("J %d %d %d %d\n", j1, j_why, n_reset, ev[n_ev - 1][15]);

    // K. back: the event says how long it took
    fresh();
    run(46000); answer_read(BLE_HS_ETIMEOUT); run(200);
    down(); run(3000); up(); run(200);
    printf("K %d %d %d %u\n", n_ev, ev[1][15], ev[1][14],
           (unsigned)((ev[1][21] << 24) | (ev[1][22] << 16) | (ev[1][23] << 8) | ev[1][24]));

    // L. an answer before the send returns does not wrap the count
    fresh();
    answer_now = 0;
    ble_cam_send(AF, sizeof AF); ble_cam_send(AF, sizeof AF);
    answer_now = -1;
    printf("L %u\n", (unsigned)bc_wr_pending());

    // M. the layout: kind, header zeros, tail
    fresh();
    _bc_last_err = 0x105;
    ble_cam_reconnect(false); run(200);
    printf("M");
    for (int i = 0; i < MOUNT_EVENT_CAM_PAYLOAD_LEN; i++) printf(" %02x", ev[0][i]);
    printf("\n");
}
"""

src = (RIG.replace("@PROTO@", str(REPO / "firmware/shared/protocol.h"))
          .replace("@LIFT@", LIFT))
with tempfile.TemporaryDirectory() as d:
    c = pathlib.Path(d) / "rig.cpp"
    exe = pathlib.Path(d) / "rig"
    c.write_text(src)
    r = subprocess.run(["c++", "-std=c++17", "-w", "-o", str(exe), str(c)],
                       capture_output=True, text=True)
    if r.returncode:
        print(r.stderr[-4000:])
        raise SystemExit("the lifted liveness code does not compile")
    out = subprocess.run([str(exe)], capture_output=True, text=True).stdout

got = {ln.split()[0]: ln.split()[1:] for ln in out.splitlines() if ln.strip()}
print("behaviour:")
g = lambda k: [int(x, 0) if not re.fullmatch(r"[0-9a-f]{2}", x) or k != "M" else int(x, 16)
               for x in got[k]]

A = g("A"); check(A == [0, 0, 0, 1], f"a healthy link is left alone for hours {A}")
B = g("B"); check(B == [0, 1, 1, 3, 1],
                  f"three refusals in a row relink, a success in between resets {B}")
C = g("C"); check(C == [1, 1, 1], f"the read timing out relinks {C}")
D = g("D"); check(D[0] == 0 and D[1] == 1 and D[2] == 1,
                  f"no answer at all within CAM_ANSWER_MS relinks {D}")
E = g("E"); check(E == [0, 1], f"the read waits for an in-flight write {E}")
F = g("F"); check(F == [1, 1, 1], f"relinks that do not help restart Bluetooth, once per 30 min {F}")
G = g("G"); check(G == [0, 0], f"an answer after a relink means it worked {G}")
H = g("H"); check(H[0] == 0 and H[1] == 1 and H[2] == 7, f"a drop that hangs restarts Bluetooth {H}")
I = g("I"); check(I[0] == 0 and I[1] == 1 and I[2] == 4 and I[3] == 0,
                  f"routine refresh only when idle, and not counted as a fault {I}")
J = g("J"); check(J == [1, 5, 1, 2], f"CMD_CAM_RECONNECT relinks, or restarts Bluetooth {J}")
K = g("K"); check(K[0] == 2 and K[1] == 3 and K[2] == 1 and 3 <= K[3] <= 4,
                  f"coming back is reported with how long it took {K}")
L = g("L"); check(L == [0], f"an early answer does not wrap the in-flight count {L}")
M = [int(x, 16) for x in got["M"]]
check(M[0] == 7 and not any(M[1:14]) and M[14] == 5 and M[15] == 1 and M[19:21] == [1, 5],
      f"the event layout matches shared/protocol.h {M}")

if have_py:
    line = mm._cam_relink_text(bytes(M[14:25]))
    check("DROPPED THE CAMERA LINK" in line and "asked to from the app" in line
          and "last BLE status 261" in line, f"the PC app reads it: {line!r}")
    back = bytes([1, P.MOUNT_CAM_ACT_BACK, 0, 2, 0, 0, 0, 0, 0, 0, 4])
    line = mm._cam_relink_text(back)
    check(line.startswith("CAMERA LINK BACK after 4s"), f"...and the recovery: {line!r}")
    pkt = P.pkt_cam_reconnect(1, True)
    check(P.Cmd.CAM_RECONNECT == 0xB0 and bytes([0xB0]) in pkt
          and len(pkt) == len(P.pkt_cam_reconnect(1)) + 1,
          "pkt_cam_reconnect builds a CMD_CAM_RECONNECT, 1 byte for a restart")

print("\nALL CHECKS PASSED" if not fails else f"\n{len(fails)} FAILED")
raise SystemExit(1 if fails else 0)
