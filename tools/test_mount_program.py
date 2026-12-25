"""A mount's whole main program, from switching it on: what it keeps, and what it tells.

The other tests of the mount run its motion code.  This one runs the sketch around it,
its own setup() and loop(), on the same simulated motors and end stops, with an EEPROM
that outlives a power cut.  The commands are the ones the PC app sends, and the app's
own code reads the answers.  A Teensy can only be flashed with its board out of the
mount, so what goes wrong in here is dear to put right.

  settings    a stall threshold and a find speed are taken from every command that
              brings them, reported, kept through a power cut, and left alone by a
              client that sends neither.  A new mount has the usual ones (asked for on
              2026-12-24 for every camera: the slider 40 at 25 mm/s, the zoom 70 at 180
              degrees/s), and so has one flashed over firmware that had no find speed:
              once, and it keeps all the rest it had learnt
  a find      runs at the threshold and speed that came with it, tells of every run
              at an end stop as it ends, and of the result.  The limits outlive a
              power cut: after a homing, which takes its own, runs to both ends reach
              no stop
  none        a find that comes to nothing says why, and leaves no limits behind, not
              after a power cut either: the axis can be driven anywhere
  E-STOP      in a find that has not touched anything keeps the limits, and says that
              it was stopped.  In a homing that has taken a stall on the way for the
              stop it does not, and says so
  an update   new firmware from the round screen is taken while the slider drives, and
              the restart waits until it stands.  What comes with the mount's own number
              is not for the Teensy.  And after a start everybody hears, once, that the
              subjects are gone

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import hashlib
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "pc_app"))
from mount_motion_rig import CXX, LIB_NAME, LIBS, build
from comms import fw_update as fu
from comms import protocol as P
from comms.protocol import Axis, Cmd

if not CXX:
    print("no C++ compiler — skipping the mount's main program.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

MAIN = r'''
// run <EEPROM's file> <slider's travel> <where it stands> <zoom's travel> <where it stands> <zoom inverted>
// One power-on.  What to do comes in on stdin, what the mount sends goes out on stdout.
#include "stops.h"
#include "program.h"
EEPROMClass EEPROM;
char  _heap_end[1];
char *__brkval = _heap_end - 400000;

struct Mount : Stops {
    EndStops zoom; int sent_[256] = {}; int seq = 0;
    Mount(char **v) : Stops(AXIS_SLIDER, atof(v[2]), atof(v[3])), zoom(*this, AXIS_ZOOM, atof(v[4]), atof(v[5]), atoi(v[6])) {
        m.release(); m.reset(&mount); program = ::loop;
        Serial6.sent = [this](HardwareSerial &, const uint8_t *d, size_t n) {
            sent_[d[6]]++;
            if (((d[4] << 8) | d[5]) != ++seq) printf("! number %d after %d\n", (d[4] << 8) | d[5], seq - 1);
            if (d[6] == CMD_STATUS || d[6] == CMD_HEALTH) return;            // every 100 ms, and every 10 s
            printf("%.3f %d ", g_now, Rig::turning());
            for (size_t i = 0; i < n; i++) printf("%02x", d[i]);
            printf("\n");
        };
        setup();
        _fw_teensy.restarts = [this] { printf("%.3f %d RESTART\n", g_now, Rig::turning()); };
        look(); zoom.look();
    }
    EndStops &end(char c) { return c == 'z' ? zoom : *this; }
};

int main(int, char **v) {
    if (FILE *f = fopen(v[1], "rb")) { const size_t n = fread(EEPROM.bytes, 1, sizeof EEPROM.bytes, f); fclose(f); if (n != sizeof EEPROM.bytes) return 2; }
    Mount s(v); char op[16], c;
    while (scanf("%15s", op) == 1) {
        const std::string o = op;
        if (o == "send")   { static char hex[1024]; if (scanf("%1000s", hex) != 1) return 2; for (char *h = hex; h[0] && h[1]; h += 2) { int b; sscanf(h, "%2x", &b); Serial6.rx.push_back((char)b); } }
        if (o == "run")    { double t; if (scanf("%lf", &t) != 1) return 2; s.run(t); }
        if (o == "until")  { int cmd; double t; if (scanf("%d %lf", &cmd, &t) != 2) return 2; const int had = s.sent_[cmd]; const double end = g_now + t; while (g_now < end && s.sent_[cmd] == had) s.pass(); if (s.sent_[cmd] == had) printf("! none of %d in %.0f s\n", cmd, t); }
        if (o == "stands") { double t; if (scanf("%lf", &t) != 1) return 2; if (s.finish(t) < 0) printf("! still at it after %.0f s\n", t); }
        if (o == "driver") { double q; if (scanf(" %c %lf", &c, &q) != 2) return 2; s.end(c).q = q; }
        if (o == "stray")  { double at; if (scanf(" %c %lf", &c, &at) != 2) return 2; s.end(c).strayAt.push_back(at); }
        if (o == "look")   { s.look(); s.zoom.look(); }
        if (o == "where")  printf("@ %.0f %.0f %ld %ld\n", s.field(), s.zoom.field(), s.lost, s.zoom.lost);
    }
    if (FILE *f = fopen(v[1], "wb")) { fwrite(EEPROM.bytes, 1, sizeof EEPROM.bytes, f); fclose(f); }
    return 0;
}
'''

CAM = 1
SLIDER, ZOOM = 24000, 9000                                  # steps from one end stop to the other
INSET = {Axis.SLIDER: 300 + 10 * 160, Axis.ZOOM: 400}       # of the limits, at an end margin of 10 mm
TMP = pathlib.Path(tempfile.mkdtemp(prefix="mountprogram-"))


class Mount:
    """A mount and its EEPROM, between one power-on and the next."""

    def __init__(self, exe, name, inverted=False, slider=9000, zoom=4000):
        self.exe, self.file, self.inverted, self.at = exe, TMP / f"{exe.parent.name}-{name}", inverted, (slider, zoom)

    def on(self, *todo):
        """Switches it on, does all that, and switches it off: what it sent, as (command,
        decoded payload, turning), but for the STATUS and HEALTH that come all the time and
        the ACK of each command."""
        lines = []
        for what in todo + ("run 0.1", "where"):
            lines.append(f"send {what.hex()}" if isinstance(what, bytes) else what)
        r = subprocess.run([str(self.exe), str(self.file), str(SLIDER), str(self.at[0]), str(ZOOM), str(self.at[1]), str(int(self.inverted))],
                           input="\n".join(lines), capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, f"{self.name}: its program fell over ({r.returncode}): {r.stderr[-300:]}"
        said, self.lost = [], []
        for line in r.stdout.splitlines():
            assert not line.startswith("!"), f"{self.name}: {line[2:]}"
            if line.startswith("@"):
                *at, a, b = map(int, line.split()[1:])
                self.at = at
                self.lost.append((a, b))
                continue
            _, turning, data = line.split()
            if data == "RESTART":
                said.append((data, None, int(turning)))
                continue
            pkt = P.parse_packet(bytes.fromhex(data))
            assert pkt.cmd != Cmd.NACK, f"{self.name}: a command is refused: {P.decode_nack(pkt.payload)}"
            if pkt.cmd == Cmd.ACK:
                continue
            decode = {Cmd.CONFIG_REPORT: P.decode_config_report, Cmd.LIMITS_FOUND: P.decode_limits_found, Cmd.FIND_RUN: P.decode_find_run,
                      Cmd.STATE_REPORT: P.decode_state_report, Cmd.HOME_COMPLETE: P.decode_home_complete,
                      Cmd.SUBJECT_LIST: P.decode_subject_list, Cmd.FW_STATE: lambda p: (pkt.mount_id, p[3], p[4])}.get(pkt.cmd, bytes)
            said.append((pkt.cmd, decode(pkt.payload), int(turning)))
        return said

    name = property(lambda self: self.file.name)

    def config(self, *first):
        return self.on(*first, P.pkt_get_config(CAM), "run 0.1")[-1][1]


def goes_by(cr):
    """(threshold, find speed) of the slider and of the zoom."""
    return (cr.stall_threshold_slider, cr.find_speed_slider), (cr.stall_threshold_zoom, cr.find_speed_zoom)


def check_settings(exe, who):
    m = Mount(exe, "settings")
    said = m.on(P.pkt_get_config(CAM), "run 0.1")
    assert [c for c, *_ in said] == [Cmd.CONFIG_REPORT], f"{who}: asked for its config, a new mount says {said}"
    new = goes_by(said[0][1])
    usual = (P.STALL_THRESHOLD_SLIDER_DEFAULT, P.FIND_SPEED_SLIDER_DEFAULT), (P.STALL_THRESHOLD_ZOOM_DEFAULT, P.FIND_SPEED_ZOOM_DEFAULT)
    assert new == usual == ((40, 25), (70, 180)), f"{who}: a new mount goes by {new}, not {usual}"

    # Everything else a mount has learnt, to see that it is still there afterwards.
    m.on(P.pkt_set_orientation(CAM, True, False, True, slider_end_margin_mm=17),
         P.pkt_save_speeds(CAM, [(1, 2), (3, 4), (5, 6), (7, 8)], [(9, 10), (11, 12), (13, 14), (15, 16)], (17, 18)),
         P.pkt_set_limits(CAM, Axis.SLIDER, 0, 20000), "run 0.2")
    before = m.config()
    assert before.pan_invert and before.slider_end_margin_mm == 17 and before.sl_presets[3] != before.sl_presets[2], f"{who}: {before}"

    said = m.on(P.pkt_set_stall_threshold(CAM, Axis.SLIDER, 41, 30), "run 0.1", P.pkt_set_stall_threshold(CAM, Axis.ZOOM, 62, 360), "run 0.1")
    assert [c for c, *_ in said] == [Cmd.CONFIG_REPORT] * 2, f"{who}: a setting is answered with the config: {said}"
    assert goes_by(said[0][1]) == ((41, 30), new[1]), f"{who}: the slider's set to 41 at 30 mm/s: {goes_by(said[0][1])}"
    assert goes_by(said[1][1]) == ((41, 30), (62, 360)), f"{who}: then the zoom's to 62 at 360 degrees/s: {goes_by(said[1][1])}"
    after = m.config()
    assert goes_by(after) == ((41, 30), (62, 360)), f"{who}: after a power cut a mount goes by {goes_by(after)}"

    # The displays and the web app send a threshold and no speed, and a threshold of 0
    # leaves that alone.
    said = m.on(P.pkt_set_stall_threshold(CAM, Axis.ZOOM, 77), "run 0.1", P.build_packet(CAM, Cmd.SET_STALL_THRESHOLD, bytes([Axis.SLIDER, 0, 0, 44])), "run 0.1")
    assert goes_by(said[-1][1]) == ((41, 44), (77, 360)), f"{who}: a threshold alone, then a speed alone: {goes_by(said[-1][1])}"
    after = m.config()
    assert goes_by(after) == ((41, 44), (77, 360)), f"{who}: and after a power cut: {goes_by(after)}"

    # Nothing else moved.
    for kept in vars(before):
        if kept not in ("stall_threshold_slider", "stall_threshold_zoom", "find_speed_slider", "find_speed_zoom"):
            assert getattr(after, kept) == getattr(before, kept), f"{who}: setting a find speed changed {kept}: {getattr(before, kept)} is {getattr(after, kept)}"
    state = m.on(P.pkt_get_state(CAM), "run 0.1")[-1][1]
    assert state.slider_max_steps == 20000, f"{who}: and the slider's limits: {state}"

    # Flashed over firmware that had no find speed: the EEPROM is as it was, but for that.
    # Its thresholds were for another way of finding the ends, so they go with it.
    image = bytearray(m.file.read_bytes())
    for lies_there in (b"\xff" * 6, b"\x00" * 6, b"\x12\x34\x56\x78\x9a\xbc"):
        image[604:610] = lies_there
        m.file.write_bytes(image)
        m.on("run 0.1")
        got = m.config()                         # at the start after that, so it was kept
        assert goes_by(got) == usual, f"{who}: flashed over older firmware, with {lies_there.hex()} where the find speeds go: {goes_by(got)}"
        for kept in vars(after):
            if kept not in ("stall_threshold_slider", "stall_threshold_zoom", "find_speed_slider", "find_speed_zoom"):
                assert getattr(got, kept) == getattr(after, kept), f"{who}: and with it went {kept}: {getattr(after, kept)} is {getattr(got, kept)}"
        state = m.on(P.pkt_get_state(CAM), "run 0.1")[-1][1]
        assert state.slider_max_steps == 20000, f"{who}: and the slider's limits: {state}"
        # Once: what a client sets after that stays, though it sends no speed.
        m.on(P.pkt_set_stall_threshold(CAM, Axis.SLIDER, 52), "run 0.1")
        got = m.config()
        assert goes_by(got) == ((52, usual[0][1]), usual[1]), f"{who}: the slider's set to 52 afterwards, and after a power cut: {goes_by(got)}"

    # And they count from that first start on: homed at once, as a display asks for it.
    image[604:610] = b"\xff" * 6
    m.file.write_bytes(image)
    said = m.on(*(p for axis in (Axis.SLIDER, Axis.ZOOM) for p in (P.build_packet(CAM, Cmd.FIND_HOME, bytes([axis])), f"until {int(Cmd.HOME_COMPLETE)} 100", "stands 20")))
    runs = {d.axis: (d.trip, d.speed) for c, d, _ in said if c == Cmd.FIND_RUN}
    assert runs == {Axis.SLIDER: (2 * 40, 25 * 160), Axis.ZOOM: (2 * 70 // 5, 180 * 6400 // 360)}, \
        f"{who}: flashed over older firmware, and homed at once: trip points and steps a second {runs}"
    m.on(P.pkt_set_stall_threshold(CAM, Axis.SLIDER, 52), "run 0.1")

    # A layout of the settings that this firmware does not know: they start afresh, but
    # the thresholds and speeds have a place of their own.
    image = bytearray(m.file.read_bytes())
    image[0:2] = b"\x0b\xcb"
    m.file.write_bytes(image)
    got = m.config()
    assert not got.pan_invert and goes_by(got) == ((52, usual[0][1]), usual[1]), f"{who}: with settings of another layout: {got}"


def find(m, axis, threshold, speed, **more):
    """A find by itself: its runs and its result."""
    said = m.on(P.pkt_find_limits(CAM, axis, threshold, speed), f"until {int(Cmd.LIMITS_FOUND)} 200", "stands 20")
    runs = [d for c, d, _ in said if c == Cmd.FIND_RUN]
    assert not any(t for c, _, t in said if c == Cmd.FIND_RUN), f"{m.name}: it tells of a run while the axis still turns"
    results = [d for c, d, _ in said if c == Cmd.LIMITS_FOUND]
    assert len(results) == 1, f"{m.name}: {len(results)} results of one find"
    return runs, results[0]


def check_find(exe, who):
    for axis, inverted, threshold, speed, steps, count in ((Axis.SLIDER, False, 40, 30, 4800, 6), (Axis.ZOOM, False, 60, 270, 4800, 10), (Axis.ZOOM, True, 60, 270, 4800, 10)):
        what = ("inverted zoom" if inverted else axis.name.lower())
        m = Mount(exe, f"find-{what}".replace(" ", "-"), inverted)
        m.on(P.pkt_set_orientation(CAM, False, False, True, zoom_invert=inverted, slider_end_margin_mm=10), "run 0.1")
        runs, found = find(m, axis, threshold, speed)
        r, travel, inset = found.report, SLIDER if axis == Axis.SLIDER else ZOOM, INSET[axis]
        assert (r.result, r.threshold, r.speed, r.runs) == (P.LIMIT_FIND_OK, threshold, steps, count), f"{who}, {what}: found by {r}"
        assert [x.run for x in runs] == list(range(1, count + 1)), f"{who}, {what}: {count} runs, and it tells of {[x.run for x in runs]}"
        assert all(x.axis == axis and x.speed == steps and x.trace for x in runs), f"{who}, {what}: {runs[0]}"
        far = -found.min_steps if inverted else found.max_steps
        near = -found.max_steps if inverted else found.min_steps
        assert near == inset and abs(far - (travel - inset)) <= 130, f"{who}, {what}: limits {near} to {far} on {travel} steps"

        # A power cut, wherever it stands.  Then homed, a little slower, and run to both ends.
        config = m.config()
        kept = goes_by(config)[0 if axis == Axis.SLIDER else 1]
        assert kept == (threshold, speed), f"{who}, {what}: what came with the find is not kept: {kept}"
        by = far - near
        run = lambda way: P.pkt_move_rel(CAM, 0, 0, *((way * by, 0) if axis == Axis.SLIDER else (0, way * by)), 4)
        said = m.on(P.pkt_get_state(CAM), "run 0.1", P.pkt_find_home(CAM, axis, threshold + 2, speed * 2 // 3), f"until {int(Cmd.HOME_COMPLETE)} 100", "stands 20",
                    "look", run(1), "run 0.1", "stands 60", "where", run(-1), "run 0.1", "stands 60")
        state = said[0][1]
        edges = (state.slider_min_steps, state.slider_max_steps) if axis == Axis.SLIDER else (state.zoom_min_steps, state.zoom_max_steps)
        assert edges == ((-far, 0) if inverted else (0, far)), f"{who}, {what}: after a power cut its limits are {edges}, not up to {far}"
        homed = [(c, d) for c, d, _ in said[1:]]
        assert [c for c, _ in homed] == [Cmd.FIND_RUN, Cmd.FIND_RUN, Cmd.HOME_COMPLETE] and homed[-1][1] == axis, f"{who}, {what}: a homing says {homed}"
        assert all(d.flags & P.LIMIT_RUN_HOMING for _, d in homed[:2]), f"{who}, {what}: a homing's runs pass for a find's: {homed[:2]}"
        assert [d.speed for _, d in homed[:2]] == [steps * 2 // 3] * 2, f"{who}, {what}: a homing does not run at the speed sent with it: {homed[:2]}"
        assert m.lost[-1] == (0, 0), f"{who}, {what}: homed after a power cut, the runs to both ends drive into a stop: {m.lost}"
        kept = goes_by(m.config())[0 if axis == Axis.SLIDER else 1]
        assert kept == (threshold + 2, speed * 2 // 3), f"{who}, {what}: what came with the homing is not kept: {kept}"


def check_none(exe, who):
    m = Mount(exe, "none")
    m.on(P.pkt_set_orientation(CAM, False, False, True, slider_end_margin_mm=10), "run 0.1")
    _, found = find(m, Axis.ZOOM, 60, 180)
    assert found.max_steps > 0, f"{who}: {found}"
    said = m.on("driver z 0", P.pkt_find_limits(CAM, Axis.ZOOM, 60, 180), f"until {int(Cmd.LIMITS_FOUND)} 200", "stands 20")
    d = said[-1][1]
    assert (d.min_steps, d.max_steps, d.report.result) == (0, 0, P.LIMIT_FIND_NO_STALL), f"{who}: a zoom whose driver notices nothing: {d}"
    state = m.on(P.pkt_get_state(CAM), "run 0.1")[-1][1]
    assert not state.zoom_max_steps, f"{who}: a find came to nothing, and after a power cut there are limits: {state}"
    # It stands at one of the stops.
    from_ = m.at[1]
    way = 1 if from_ < ZOOM / 2 else -1
    m.on(P.pkt_move_rel(CAM, 0, 0, 0, way * 3000, 4), "run 0.1", "stands 60")
    assert abs(m.at[1] - from_ - way * 3000) < 130, f"{who}: a find came to nothing, and after a power cut the zoom does not move: from {from_} to {m.at[1]}"


def check_stop(exe, who):
    m = Mount(exe, "stop", slider=12000)
    m.on(P.pkt_set_orientation(CAM, False, False, True, slider_end_margin_mm=10), "run 0.1")
    _, found = find(m, Axis.SLIDER, 40, 25)
    away = P.pkt_move_rel(CAM, 0, 0, 9000, 0, 4), "run 0.1", "stands 60"
    d = m.on(P.pkt_find_home(CAM, Axis.SLIDER, 40, 25), f"until {int(Cmd.HOME_COMPLETE)} 100", "stands 20", *away,
             P.pkt_find_limits(CAM, Axis.SLIDER, 40, 25), "run 1", P.pkt_e_stop(CAM), "run 0.3")[-1]
    assert d[0] == Cmd.LIMITS_FOUND and (d[1].min_steps, d[1].max_steps, d[1].report.result) == (found.min_steps, found.max_steps, P.LIMIT_FIND_STOPPED), \
        f"{who}: E-STOP in a find on its way to the home stop: {d}"
    state = m.on(P.pkt_get_state(CAM), "run 0.1")[-1][1]
    assert state.slider_max_steps == found.max_steps, f"{who}: and after a power cut: {state}"
    # After that power cut nobody knows where the slider stands.
    said = m.on("stray s 6000", P.pkt_find_home(CAM, Axis.SLIDER, 40, 25), f"until {int(Cmd.FIND_RUN)} 100", P.pkt_e_stop(CAM), "run 0.3")
    assert [c for c, *_ in said] == [Cmd.FIND_RUN, Cmd.LIMITS_FOUND, Cmd.HOME_COMPLETE], f"{who}: E-STOP in a homing after a stall on the way: {said}"
    d = said[1][1]
    assert (d.min_steps, d.max_steps, d.report.result) == (0, 0, P.LIMIT_FIND_STOPPED), f"{who}: E-STOP in a homing after a stall on the way: {d}"
    state = m.on(P.pkt_get_state(CAM), "run 0.1")[-1][1]
    assert not state.slider_max_steps, f"{who}: and after a power cut the limits are back: {state}"


def check_update(exe, who):
    m = Mount(exe, "update", slider=3000)
    kind, name = (6, b"teensyts3") if who == LIB_NAME["ts3"] else (5, b"teensy")
    d = bytes(5000) + b"PTSFW1|" + name + b"|9|Dec 25 2026|01:02:03|" + bytes(4000)
    begin = struct.pack(">BBHBHI", fu.OP_BEGIN, 0, 5, kind, 9, len(d)) + hashlib.sha256(d).digest() + bytes(fu.TAG_LEN)
    sent = [(Cmd.FW_CTRL, begin)] + [
        (Cmd.FW_DATA, struct.pack(">BHHB", 0, 5, at // fu.BLOCK, i) + d[at:at + fu.BLOCK][i * fu.PIECE:(i + 1) * fu.PIECE])
        for at in range(0, len(d), fu.BLOCK) for i in range(-(-len(d[at:at + fu.BLOCK]) // fu.PIECE))]
    go = (Cmd.FW_CTRL, struct.pack(">BBH", fu.OP_GO, 0, 5))
    wire = lambda *what, by=0xFF: [P.build_packet(by, cmd, p) for cmd, p in what]
    said = m.on(*wire(*sent, go, by=CAM), "run 0.5")
    assert not said, f"{who}: what comes with the mount's number is taken for firmware: {said}"
    said = m.on(P.pkt_move_rel(CAM, 0, 0, 9000, 0, 4), "run 0.3", *wire(*sent), "run 0.2", *wire(go), "run 0.2", "stands 60",
                "run 1", *wire(go), "run 1")
    assert {s[0] for c, s, _ in said if c == Cmd.FW_STATE} == {0xFF}, f"{who}: {said}"
    said = [(c if c == "RESTART" else s[1:], turning) for c, s, turning in said if c in (Cmd.FW_STATE, "RESTART")]
    held = ((fu.ST_READY, fu.WHY_MOVING), 1)
    assert held in said, f"{who}: told to restart while the slider drives, it says {said}"
    moving = said.index(held)
    assert ((fu.ST_TAKING, 0), 1) in said[:moving] and said[moving + 1:] == [((fu.ST_RESTARTING, 0), 0), ("RESTART", 0)], \
        f"{who}: an update while the slider drives: {said}"
    m.on(P.pkt_set_orientation(CAM, False, False, True, look_at_mode=True), "run 0.2")
    ping = P.pkt_ping(CAM), "run 0.2"
    lists = [d for c, d, _ in m.on(*ping, *ping, *ping) if c == Cmd.SUBJECT_LIST]
    assert len(lists) == 1 and not any(r.valid for r in lists[0]), f"{who}: after a start it tells of its subjects: {lists}"


CHECKS = [("settings", check_settings), ("a find", check_find), ("none", check_none), ("E-STOP", check_stop), ("an update", check_update)]
try:
    with ThreadPoolExecutor(2) as pool:
        exe = dict(zip(LIBS, pool.map(lambda lib: build(TMP, "program", MAIN, "-I", str(TMP / f"core-{lib}"), lib=lib), LIBS)))
    with ThreadPoolExecutor(4) as pool:
        jobs = [(lib, name, pool.submit(check, exe[lib], LIB_NAME[lib])) for lib in LIBS for name, check in CHECKS]
        for lib, name, job in jobs:
            job.result()
            print(f"{LIB_NAME[lib]}, {name:<10} OK")
finally:
    shutil.rmtree(TMP, ignore_errors=True)
print("   the main program itself: settings and limits outlive a power cut, every run at an\n"
      "   end stop reaches the app, what comes to nothing leaves nothing behind, and new\n"
      "   firmware waits for the mount to stand still")
print("\nALL CHECKS PASSED")
