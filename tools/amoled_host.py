"""Runs the screens of a mount's own round display on this computer.

    python3 tools/amoled_host.py <folder>          draws them, to PNG

The code is the sketch's own (firmware/esp_mount_amoled175), cut out of it: the main
screen and its ring, the level, SETUP with its number pad, the camera's pairing screen, what
the mount does with a finger, with what the radio hears and with what the Teensy says, its
runs, and the parts of loop() for them.  LVGL is the repo's, built with the sketch's
lv_conf.h.  The radio, the Teensy, the tilt sensor, the glass and the finger on it are
stand-ins, and the clock is a fake one.

play() gives it a script to act out: a C++ function plan(), with CHECK(what must be so,
"what is wrong when it is not") in it.  It starts as camera 2, or once for each of the
numbers asked for (0 is a mount that has none yet); _mount_id tells the script which.
Used by tools/test_amoled_ring.py, test_amoled_dots.py, test_amoled_setup.py and
test_amoled_estop.py.
"""
import concurrent.futures
import math
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

REPO = pathlib.Path(__file__).resolve().parent.parent
SKETCH = REPO / "firmware/esp_mount_amoled175"
LVGL = REPO / "libraries/lvgl"
OUT = REPO / ".build/amoled-host"

# More room than the mount's 64 KB: everything with a pointer in it is larger here.
FLAGS = ["-O1", "-w", "-DLV_CONF_INCLUDE_SIMPLE", "-DLV_MEM_SIZE=262144",
         f"-I{SKETCH}", f"-I{LVGL}"]


def lvgl_objects() -> list:
    """LVGL compiled for this computer: each file once, again when lv_conf.h changes."""
    (OUT / "obj").mkdir(parents=True, exist_ok=True)
    conf = (SKETCH / "lv_conf.h").stat().st_mtime

    def one(c):
        o = OUT / "obj" / ("_".join(c.relative_to(LVGL / "src").with_suffix("").parts) + ".o")
        if not o.exists() or o.stat().st_mtime < conf:
            tmp = o.with_name(f"{o.name}.{os.getpid()}")     # two tests can be here at once
            subprocess.run(["cc", *FLAGS, "-c", str(c), "-o", str(tmp)], check=True)
            os.replace(tmp, o)
        return str(o)

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        return list(pool.map(one, sorted((LVGL / "src").rglob("*.c"))))


def cut(src: str, start: str, end: str, with_end: bool = False) -> str:
    assert src.count(start) == 1, f"{start!r} is in the sketch {src.count(start)} times"
    a = src.index(start)
    b = src.index(end, a)
    return src[a:b + (len(end) if with_end else 0)] + "\n"


def screen_code(src: str) -> str:
    """The parts of the sketch that make its screens, in the sketch's order."""
    return "".join((
        cut(src, '#define HUB_SSID_PREFIX      "PTS-"', "// ---------------------------------------------------------------------------\n// Pin definitions"),
        cut(src, "#define HUB_TIMEOUT_MS", "\n", True),
        cut(src, "#define ESPNOW_RX_DEPTH  16", "static volatile uint32_t _estops = 0;\n", True),
        cut(src, "static volatile bool  _touch_irq = false;", "// ---------------------------------------------------------------------------\n// IMU"),
        cut(src, "static void lvgl_touch_cb(lv_indev_t *indev, lv_indev_data_t *data) {", "\n}\n", True),
        cut(src, "struct MsState {", "\n};\n\nstatic MsState _ms = {", True),
        cut(src, "    .state            = STATE_IDLE,", "\n};", True),
        cut(src, "static bool     _run_active  = false;", "static uint32_t _last_heartbeat_ms   = 0;"),
        cut(src, "static void send_estop_to_teensy() {", "\n}\n", True),
        cut(src, "static void on_espnow_recv(const esp_now_recv_info_t *recv_info,", "\n}\n", True),
        cut(src, "static const uint32_t MOUNT_ACCENT_HEX[5]", "// ---------------------------------------------------------------------------\n// ESP-NOW / Teensy helpers"),
        cut(src, "static void build_arc_strip(ArcStrip *s, lv_obj_t *scr,", "\n}\n", True),
        cut(src, "static void update_arc_strip(ArcStrip *s, uint8_t preset) {", "\n}\n", True),
        cut(src, "static RingLook ring_look() {", "\n}\n", True),
        cut(src, "static const char *state_str(uint8_t s) {", "\n}\n", True),
        cut(src, "static void _ring_obj(", "\n}\n", True),
        cut(src, "static void build_level_screen() {", "\n}\n", True),
        cut(src, "static void update_level_screen() {", "\n}\n", True),
        cut(src, "static lv_obj_t *_setup_scr        = nullptr;", "// ---------------------------------------------------------------------------\n// Hub reacquire"),
        cut(src, "#define CAMPAIR_IDLE_MS", "static void campair_build() {"),
        cut(src, "static void campair_build() {", "// ---------------------------------------------------------------------------\n// UI build"),
        cut(src, "static void ui_build() {", "\n}\n", True),
        cut(src, "static void ui_update() {", "\n}\n", True),
        cut(src, "static void lvgl_rounder_cb(lv_event_t *e) {", "\n}\n", True),
        cut(src, "static void handle_hub_packet(const ParsedPacket &pkt, uint32_t estops) {", "\n}\n", True),
        cut(src, "#define TEENSY_FWD_FILTER 1", "\n", True),
        cut(src, "#define STATE_REFRESH_MS   MOUNT", "\n}\n\nstatic void handle_teensy_packet("),
        "}\n",
        cut(src, "static void handle_teensy_packet(const ParsedPacket &pkt) {", "\n}\n", True),
    ))


def loop_code(src: str) -> str:
    """The parts of loop() that draw, watch for a long touch, see to SETUP and the level, and
    do what the radio has heard."""
    return (cut(src, "    static uint32_t _prev_ms = 0;\n    const uint32_t now = millis();", "    MARK(MSEC_LVGL);")
            + cut(src, "    if (_press_started_ms && ", "\n    }\n", True)
            + cut(src, "    setup_poll_scan();\n    campair_poll(millis());\n", "    hub_reacquire_poll();")
            + cut(src, "    if (_level_active) {\n        update_level_screen();", "\n    }\n", True)
            + cut(src, "    EspNowMsg en_msg;\n", "    MARK(MSEC_RX);"))


def boot_code(src: str) -> str:
    """The lines of setup() that say which mount this is, and open SETUP when it is none."""
    return cut(src, "    _col_accent = ", "\n", True) + "ui();\n" + cut(src, "    if (!_cfg_valid) setup_enter();", "\n", True)


BEFORE = r'''
#include "../esp32_display_p4/host/stubs/Arduino.h"
#include "../esp32_display_p4/host/stubs/Preferences.h"
#include <stdarg.h>
#include <deque>
#include <functional>
#include <set>
#include <string>
#include <vector>
#include <lvgl.h>
#include "../shared/protocol.h"
#include "../shared/clock_age.h"
#include "../shared/on_air.h"
#include "../shared/pos_run.h"
#include "../shared/fw_update.h"
#include "../shared/estop_first.h"
#include "ui_types.h"
#include "status_ring.h"

HostSerial Serial;
static uint32_t _now_ms = 1000;
uint32_t millis() { return _now_ms; }

#define SCR_W 466
#define SCR_H 466
static OnAirHeard _on_air;
static bool       _dimmed;
static void set_dim(bool d) { _dimmed = d; }

// The finger.
static bool       _finger;
static int16_t    _finger_x, _finger_y;
static uint32_t   _last_touch_ms;
struct TouchDrvCSTXXX {
    uint8_t getSupportTouchPoint() { return 5; }
    uint8_t getPoint(int16_t *x, int16_t *y, uint8_t) { *x = _finger_x; *y = _finger_y; return _finger; }
};

// What SETUP needs of the rest of the mount: the networks there are, and the restart.
struct Net { const char *ssid; uint8_t mac[6]; int rssi, channel; };
static std::vector<Net> _nets;                  // what a scan would find
static uint32_t _scan_ends;                     // 0: none running
static int      _scans, _scan_why, _restarts;
struct String {
    std::string s;
    bool startsWith(const char *p) const { return s.rfind(p, 0) == 0; }
    const char *c_str() const { return s.c_str(); }
};
#define WIFI_SCAN_RUNNING    (-1)
#define WIFI_SECOND_CHAN_NONE  0
static struct {
    void macAddress(uint8_t *m) { const uint8_t v[6] = { 0xA4, 0xCF, 0x12, 0x0B, 0x3E, 0x71 }; memcpy(m, v, 6); }
    void scanDelete() {}
    void scanNetworks(bool, bool) { _scan_ends = millis() + 8800; }
    int  scanComplete() { return millis() < _scan_ends ? WIFI_SCAN_RUNNING : (int)_nets.size(); }
    String SSID(int i) { return String{ _nets[i].ssid }; }
    int  RSSI(int i) { return _nets[i].rssi; }
    uint8_t *BSSID(int i) { return _nets[i].mac; }
    int  channel(int i) { return _nets[i].channel; }
} WiFi;
static void radio_scan(uint8_t why, int32_t) { _scans++; _scan_why = why; }
static void esp_wifi_set_channel(int, int) {}
static void delay(int) {}
static void esp_restart() { _restarts++; }      // and it goes on here, where the board would not
static int8_t _last_rssi = -41;
enum BcPairState : uint8_t { BCP_OFF, BCP_SEARCHING, BCP_NO_CAMERA, BCP_WANT_CODE, BCP_PAIRED, BCP_FAILED };
static BcPairState _pairing;
static BcPairState ble_cam_pair_state() { return _pairing; }
static void ble_cam_pair_begin() { _pairing = BCP_WANT_CODE; }
static void ble_cam_pair_end() { _pairing = BCP_OFF; }
static bool ble_cam_pair_submit(uint32_t) { return true; }
static void ble_cam_forget() {}

// The tilt sensor.
struct IMUdata { float x, y, z; };
static IMUdata _tilt = { 0.03f, -0.02f, 1 }, _acc;
static bool    _qmi_ok = true;
static struct {
    bool getDataReady() { return true; }
    void getAccelerometer(float &x, float &y, float &z) { x = _tilt.x; y = _tilt.y; z = _tilt.z; }
} _qmi;

// The queue between the radio's task and the loop, as FreeRTOS has it.
struct HostQueue { size_t depth; std::deque<std::vector<uint8_t>> q; };
typedef HostQueue *QueueHandle_t;
template <class T> static int host_send(HostQueue *h, const T *m, bool front) {
    if (h->q.size() >= h->depth) return pdFALSE;
    std::vector<uint8_t> b((const uint8_t *)m, (const uint8_t *)m + sizeof(T));
    if (front) h->q.push_front(b); else h->q.push_back(b);
    return pdTRUE;
}
template <class T> static int xQueueSend(HostQueue *h, const T *m, int) { return host_send(h, m, false); }
template <class T> static int xQueueSendToFront(HostQueue *h, const T *m, int) { return host_send(h, m, true); }
template <class T> static int xQueueReceive(HostQueue *h, T *m, int) {
    if (h->q.empty()) return pdFALSE;
    memcpy(m, h->q.front().data(), sizeof(T));
    h->q.pop_front();
    return pdTRUE;
}
static size_t uxQueueSpacesAvailable(HostQueue *h) { return h->depth - h->q.size(); }
static size_t uxQueueMessagesWaiting(HostQueue *h) { return h->q.size(); }

// The radio: what it has sent, and whether there is no room for more just now.
struct HostRx { int rssi, noise_floor; };
struct esp_now_recv_info_t { const HostRx *rx_ctrl; };
static std::vector<std::vector<uint8_t>> _aired;            // to the hub
static bool     _radio_full;
static uint16_t _espnow_drain_deferred, _rf_rx_dropped;
static uint32_t _espnow_rx_total;
static bool     _watchdog_fired;
static bool espnow_tx_saturated() { return _radio_full; }
static void espnow_tx(const uint8_t *p, uint8_t n) { _aired.push_back({ p, p + n }); }
static void link_heard(int8_t, int8_t) {}
static void rf_accumulate(int8_t, int8_t) {}

// The wire to the Teensy: what has gone down it, and what happens just before the next.
static std::vector<std::vector<uint8_t>> _to_teensy;
static std::function<void()> _just_before;
static struct { void write(const uint8_t *p, size_t n) {
    if (_just_before) { auto f = _just_before; _just_before = nullptr; f(); }
    _to_teensy.push_back({ p, p + n });
} } Serial1;
static struct { void on_ctrl(const uint8_t *, uint8_t, uint32_t) {}
                void on_data(const uint8_t *, uint8_t, uint32_t) {} } _fw_update;
static struct { void on_ctrl(const uint8_t *, uint8_t, uint32_t) {}
                void on_data(const uint8_t *, uint8_t) {}
                void on_state(const uint8_t *, uint8_t, uint32_t) {} } _fw_relay;
static uint32_t _last_hub_rx_ms, _last_jog_fwd_ms, _last_getpos_ms;
static uint32_t _last_teensy_st_ms, _teensy_heard_ms, _last_heartbeat_ms;
static uint16_t _tx_seq;
static PacketParser _espnow_parser;
static void ble_cam_send(const uint8_t *, uint8_t) {}
static void ui_update();

'''

AFTER = r'''
// ---- the glass -------------------------------------------------------------------
static uint16_t _fb[SCR_W * SCR_H];
static uint32_t _drawn = 0;                    // pixels drawn since it was last set to 0
static void flush(lv_display_t *d, const lv_area_t *a, uint8_t *px) {
    const int w = a->x2 - a->x1 + 1;
    for (int y = a->y1; y <= a->y2; y++, px += 2 * w) memcpy(_fb + y * SCR_W + a->x1, px, 2 * w);
    _drawn += w * (a->y2 - a->y1 + 1);
    lv_display_flush_ready(d);
}

static void loop_pass() {                      // the parts of loop() for the screens
#include "loop.inc"
}
static uint32_t _worst = 0;                    // the most pixels one pass has drawn
static void run(uint32_t ms) {                 // loop() goes round every 5 ms
    for (uint32_t end = _now_ms + ms; _now_ms < end; ) {
        _now_ms += 5;
        const uint32_t before = _drawn;
        loop_pass();
        if (_drawn - before > _worst) _worst = _drawn - before;
    }
}

static void picture(const char *name) {
    char path[600];
    snprintf(path, sizeof path, "%s/%s.raw", getenv("AMOLED_OUT"), name);
    if (FILE *f = fopen(path, "wb")) { fwrite(_fb, 1, sizeof _fb, f); fclose(f); }
}

// A frame from the hub is heard, and waits for the loop.
static void heard(const uint8_t *frame, int n) {
    static const HostRx rx = { -50, -95 };
    const esp_now_recv_info_t info = { &rx };
    on_espnow_recv(&info, frame, n);
}
static void hears(uint8_t mount, CmdType cmd, const uint8_t *p = nullptr, uint8_t n = 0) {
    uint8_t b[PKT_BUF_SIZE];
    heard(b, build_packet(b, mount, 7, cmd, p, n));
}
// ...and the loop goes round.
static void from_hub(uint8_t mount, CmdType cmd, const uint8_t *p, uint8_t n) {
    hears(mount, cmd, p, n);
    loop_pass();
}
// The Teensy says this.
static void from_teensy(CmdType cmd, const uint8_t *p, uint8_t n) {
    ParsedPacket pkt = {};
    pkt.mount_id = _mount_id; pkt.cmd = cmd; pkt.seq = 9;
    pkt.payload = (uint8_t *)p; pkt.payload_len = n;
    handle_teensy_packet(pkt);
}
// The hub's own ping, to every mount: the time, and who is on air and on preview, as bits.
static void hub_ping(uint8_t who, uint32_t program, uint32_t preview, uint8_t mount = MOUNT_BROADCAST) {
    uint8_t p[PING_MARKS_LEN] = { 0, 1, 2, 3 };
    OnAirMarks m;
    m.from = who; m.program = program; m.preview = preview;
    m.pack(p + 4);
    from_hub(mount, CMD_PING, p, sizeof p);
}

static void finger_down(int x, int y) { _finger = true; _finger_x = x; _finger_y = y; _touch_irq = true; }
static void finger_up() { _finger = false; }
static void tap(int x, int y) { finger_down(x, y); run(80); finger_up(); run(80); }

static int           _fails = 0;
static std::set<int> _checked;                 // the CHECKs that were reached, by line
#define CHECK(cond, ...) do { _checked.insert(__LINE__); if (!(cond)) { _fails++;     \
    printf("FAIL "); printf(__VA_ARGS__); printf("\n"); } } while (0)

// The board's memory as SETUP leaves it: this number, paired with the hub.
static void stored(uint8_t number) {
    MountCfg c = {};
    c.magic = CFG_MAGIC; c.mount_id = number; c.n_hubs = 1;
    const uint8_t mac[6] = { 0xF4, 0x12, 0xFA, 0x55, 0x3E, 0x70 };
    memcpy(c.hubs[0].mac, mac, 6);
    c.hubs[0].channel = 6;
    strcpy(c.hubs[0].ssid, "PTS-Hub");
    _mount_prefs.begin("mcfg", false);
    _mount_prefs.putBytes("cfg", &c, sizeof c);
}

static void plan();
static void ui();
static lv_display_t *disp;
int main() {
    const int number = atoi(getenv("AMOLED_CAMERA"));
    if (number) stored(number);
    cfg_load();
    _last_hub_rx_ms = millis();
    _espnow_rx_q = new HostQueue{ ESPNOW_RX_DEPTH };
    pkt_parser_init(&_espnow_parser);
#include "boot.inc"
    plan();
    for (int line : _checked) printf("REACHED %d\n", line);
    printf("PLAYED: %d failed\n", _fails);
    return 0;
}

static void ui() {                             // setup(), as far as the screens go
    lv_init();
    disp = lv_display_create(SCR_W, SCR_H);
    lv_display_set_color_format(disp, LV_COLOR_FORMAT_RGB565);
    static uint8_t buf[SCR_W * 40 * 2];
    lv_display_set_flush_cb(disp, flush);
    lv_display_add_event_cb(disp, lvgl_rounder_cb, LV_EVENT_INVALIDATE_AREA, NULL);
    lv_display_set_buffers(disp, buf, nullptr, sizeof buf, LV_DISPLAY_RENDER_MODE_PARTIAL);
    lv_indev_t *finger = lv_indev_create();
    lv_indev_set_type(finger, LV_INDEV_TYPE_POINTER);
    lv_indev_set_read_cb(finger, lvgl_touch_cb);
    lv_display_set_theme(disp, lv_theme_default_init(disp, COL_ACCENT, COL_ACCENT, true, &lv_font_montserrat_16));
    ui_build();
    ui_update();
}
'''


def run(plan: str, out: pathlib.Path, src: str = None, cameras: tuple = (2,)) -> str:
    """Builds it with this plan and runs it, once as each of these cameras; pictures go to
    out.  Returns what it printed."""
    assert shutil.which("c++") and shutil.which("cc"), "no C/C++ compiler"
    src = src or (SKETCH / "esp_mount_amoled175.ino").read_text(encoding="utf-8")
    objects = lvgl_objects()
    tmp = pathlib.Path(tempfile.mkdtemp())
    try:
        (tmp / "loop.inc").write_text(loop_code(src), encoding="utf-8")
        (tmp / "boot.inc").write_text(boot_code(src), encoding="utf-8")
        (tmp / "main.cpp").write_text(BEFORE + screen_code(src) + AFTER + plan, encoding="utf-8")
        r = subprocess.run(["c++", "-std=c++20", *FLAGS, f"-I{tmp}", str(tmp / "main.cpp"), *objects,
                            "-o", str(tmp / "screen")], capture_output=True, text=True)
        assert r.returncode == 0, f"it does not compile:\n{r.stderr[-3000:]}"
        said = ""
        for camera in cameras:
            try:
                r = subprocess.run([str(tmp / "screen")], capture_output=True, text=True, timeout=60,
                                   env=dict(os.environ, AMOLED_OUT=str(out), AMOLED_CAMERA=str(camera)))
            except subprocess.TimeoutExpired:          # LVGL's own checks end in an endless loop
                raise AssertionError(f"as camera {camera} it stands still") from None
            assert r.returncode == 0, \
                f"as camera {camera} it ended with {r.returncode}:\n{(r.stdout + r.stderr)[-3000:]}"
            said += r.stdout
        return said
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def play(plan: str, cameras: tuple = (2,)) -> int:
    """Plays it; raises AssertionError with what went wrong.  Returns how many checks."""
    with tempfile.TemporaryDirectory() as out:
        said = run(plan, pathlib.Path(out), cameras=cameras)
    fails = [l for l in said.splitlines() if l.startswith("FAIL")]
    assert not fails, "\n".join(fails[:20])
    assert len(re.findall(r"^PLAYED: 0 failed$", said, re.M)) == len(cameras), \
        f"it never finished:\n{said[-3000:]}"
    reached, want = len(set(re.findall(r"^REACHED (\d+)$", said, re.M))), plan.count("CHECK(")
    assert reached == want, f"{reached} of the script's {want} checks ran"
    return want


def png(raw: pathlib.Path, w: int = 466, h: int = 466) -> None:
    """A dump of the glass as a PNG, transparent outside the round of it."""
    px = struct.unpack(f"<{w * h}H", raw.read_bytes())
    rows = bytearray()
    for y in range(h):
        rows.append(0)
        for x in range(w):
            c = px[y * w + x]
            glass = min(1, max(0, 233.5 - math.hypot(x - 232.5, y - 232.5)))
            rows += bytes((((c >> 11) * 527 + 23) >> 6, ((c >> 5 & 63) * 259 + 33) >> 6,
                           ((c & 31) * 527 + 23) >> 6, round(255 * glass))) if glass else b"\0\0\0\0"

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw.with_suffix(".png").write_bytes(
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))
    raw.unlink()


PICTURES = r'''
static void setup_pictures() {
    _nets = { { "PTS-Hub", { 0xF4, 0x12, 0xFA, 0x55, 0x3E, 0x70 }, -41, 6 }, { "PTS-Sat-Foyer-1", { 1, 2, 3, 4, 0x3E, 0x71 }, -50, 6 },
              { "PTS-Sat-Foyer-2", { 1, 2, 3, 4, 0x3E, 0x72 }, -59, 6 }, { "Somebody", { 9, 9, 9, 9, 9, 9 }, -30, 11 },
              { "PTS-Sat-Foyer-3", { 1, 2, 3, 4, 0x3E, 0x73 }, -68, 6 } };
    if (!_mount_id) {
        run(200); picture("a_setup_new_mount");
        tap(233, 370); picture("b_setup_no_number_yet");
        run(9000); picture("c_setup_hubs_found");
        return;
    }
    _ms.hub_connected = true; ui_update(); run(400); picture("d_camera_20");
    tap(233, 233); picture("i_level"); tap(233, 233);
    finger_down(233, 233); run(1600); finger_up(); run(100); picture("e_setup_in_touch");
    tap(233, 126); picture("f_setup_which_camera");
    tap(91 + 71, 111 + 2 * 65); picture("g_setup_another_number");
    finger_down(60, 233); run(1600); finger_up(); run(100); picture("h_camera_pairing");
}
static void plan() {
    if (_mount_id != 2) return setup_pictures();
    run(200); picture("1_no_hub");
    _ms.hub_connected = true; _ms.slot_occupied = 0b0000100111; _ms.slot_at = 2; _ms.pt_preset = 2; _ms.sl_preset = 3;
    ui_update(); run(400); picture("2_idle");
    hub_ping(ONAIR_ATEM, 0, 2); run(100); picture("3_going_on_preview");
    run(400); picture("4_preview");
    hub_ping(ONAIR_ATEM, 2, 0); run(400); picture("5_on_air");
    _ms.state = STATE_MOVING_TO_POS; _ms.slot_at = 0; _ms.target_slot = 2; ui_update();
    hub_ping(ONAIR_ATEM, 1, 0); run(400); picture("6_moving");
}
'''

if __name__ == "__main__":
    folder = pathlib.Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    run(PICTURES, folder, cameras=(2, 0, 20))
    for f in sorted(folder.glob("*.raw")):
        png(f)
        print(f.with_suffix(".png"))
