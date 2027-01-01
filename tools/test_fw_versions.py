#!/usr/bin/env python3
"""
Every board says which firmware it runs, and the number is never wrong.

A version number answers "is cam3 on the fix?" only if nobody has to remember to
raise it.  So this fails while a firmware's code differs from what was written down
with its number (tools/fw_version.py says how to put that right), and it checks the
rest of the way from the number in the header to the words in the PC app:

  1. every firmware's number stands for the code as it is now
  2. what counts as code: not comments or spacing, but every character of a string
  3. what a firmware is made of: its folder, the headers it reaches, its libraries
  4. a new version: the next number, its line in the list, the others untouched
  5. the list reads back, and one that contradicts itself is refused
  6. each sketch sends its own kind and number, under the name build.sh gives it
  7. the record a board builds in C is the one the app reads, from every kind of
     board, and an app from before it reads the same report as it always did
  8. when it was compiled, over every day of twelve years
  9. what the app says of a board: behind, newest, ahead, or from before numbers
 10. the log gets one line when a board is first heard and one when it changes,
     also where a satellite gets its name late or comes back in another place

Run directly, or via tools/run_tests.sh with the rest.
"""
import json
import re
import struct
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
sys.path.insert(0, str(REPO / "tools"))

import fw_version as tool                                             # noqa: E402
from comms import fw_versions as fwv                                  # noqa: E402
from comms import protocol                                            # noqa: E402


def src(path):
    return (REPO / path).read_text(encoding="utf-8")


print("1. every number stands for the code as it is:")
wrong = tool.problems()
assert not wrong, (
    "\n   " + "\n   ".join(wrong) +
    "\n\n   A board that runs the changed code must say a new number:\n"
    "       python3 tools/fw_version.py new <firmware> \"what is new, in one line\"\n"
    "   If nothing changes for that board (a constant for another one):\n"
    "       python3 tools/fw_version.py same <firmware>")
print(f"   {', '.join(tool.SKETCHES)}   OK")


print("\n2. what counts as code:")
base = 'int a = 1;\n#define X 2\nconst char *u = "http://x  y"; // where\nauto r = R"js(\n// kept\n  a  b\n)js";\n'
same = [
    'int   a = 1; /* one\n two */\n\n#define X 2   // two\nconst char *u = "http://x  y";\n'
    'auto r = R"js(\n// kept\n  a  b\n)js";\n',
    base.replace("\n", "\r\n"),
    "// a new first line\n" + base,
]
for text in same:
    assert tool.code_only(text) == tool.code_only(base), \
        f"only comments and spacing differ, but it counts as a change:\n{text}"
differ = {
    "a number":                    base.replace("a = 1", "a = 11"),
    "a space inside a string":     base.replace("x  y", "x y"),
    "a comment inside a raw string": base.replace("// kept", "// changed"),
    "a line end that ends a #define": base.replace("X 2\nconst", "X 2 const"),
    "an apostrophe before a comment": base + "char q = '\"'; int b; // \"\n",
}
for what, text in differ.items():
    assert tool.code_only(text) != tool.code_only(base), f"{what} changed, and it does not count"
print("   comments, spacing and line ends do not; strings, raw ones too, do   OK")


print("\n3. what a firmware is made of:")
parts = {name: tool.made_of(name) for name in tool.SKETCHES}
for name, sketch in tool.SKETCHES.items():
    have = set(parts[name])
    assert "firmware/shared/protocol.h" in have and "firmware/shared/fw_info.h" in have, name
    assert not [p for p in have if p.endswith(("fw_versions.h", "ap_secret.h"))], (
        f"{name}: the version list or this machine's password counts as code")
    # Every header of ours that any of its files names is there.
    for part in [p for p in have if not p.startswith("libraries/")]:
        for inc in re.findall(r'^\s*#\s*include\s*"([^"]+)"', src(part), re.M):
            near = (REPO / part).parent / inc
            if near.is_file() and near.name not in tool.NOT_COUNTED:
                key = str(near.resolve().relative_to(REPO.resolve()))
                assert key in have, f"{name}: {part} includes {inc}, which is not counted"
for name, libs in {"hub": {"Async_TCP", "ESP_Async_WebServer"}, "amoled": {"lvgl", "SensorLib"},
                   "teensy": {"TeensyStep", "TMCStepper"}, "teensyts4": {"TeensyStep4"}}.items():
    for lib in libs:
        assert f"libraries/{lib}/" in parts[name], f"{name} uses {lib}, which is not counted"
assert "firmware/esp_mount_amoled175/lv_conf.h" in parts["amoled"], \
    "the round screen's lv_conf.h sets its memory pool, and is not counted"
print("   its own folder, the headers it reaches, its libraries   OK")


print("\n4. a new version:")
with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    (root / "firmware/shared").mkdir(parents=True)
    (root / "tools").mkdir()
    (root / "libraries/Lib/src").mkdir(parents=True)
    (root / "libraries/Lib/src/Lib.h").write_text("int lib;\n")
    (root / "libraries/Lib/src/deep.cpp").write_text("int deep;\n")
    (root / "firmware/shared/fw_versions.h").write_text(src(tool.VERSIONS))
    (root / "firmware/shared/one.h").write_text("int one;\n")
    (root / tool.PLACE_LD).write_text("FLASH 1\n")
    (root / "firmware/shared/ap_secret.h").write_text('#define AP_PASSWORD "x"\n')
    for sketch in tool.SKETCHES.values():
        (root / sketch).mkdir(parents=True)
        (root / sketch / "s.ino").write_text("int s;\n")
    hub = root / tool.SKETCHES["hub"] / "s.ino"
    hub.write_text('#include "../shared/one.h"\n#include "../shared/fw_versions.h"\n'
                   '#if __has_include("../shared/ap_secret.h")\n'
                   '#include "../shared/ap_secret.h"\n#endif\n#include <Lib.h>\nint s;\n')
    for n in tool.SKETCHES:
        tool.same(n, root)
    assert not tool.problems(root), tool.problems(root)
    was = {n: tool.load(root)[0][n][0].number for n in tool.SKETCHES}

    for what, change in {
        "its own code":           lambda: hub.write_text(hub.read_text() + "int t;\n"),
        "a header it includes":   lambda: (root / "firmware/shared/one.h").write_text("int two;\n"),
        "a file of its library":  lambda: (root / "libraries/Lib/src/deep.cpp").write_text("int d;\n"),
    }.items():
        change()
        tool._lib_digests.clear()
        found = tool.problems(root)
        assert len(found) == 1 and found[0].startswith("hub has changed"), (what, found)
        tool.same("hub", root)
        assert not tool.problems(root), (what, tool.problems(root))
    (root / tool.PLACE_LD).write_text("FLASH 2\n")      # how a wireless one is linked
    assert [p.split()[0] for p in tool.problems(root)] == ["teensy", "teensyts4"], tool.problems(root)
    tool.same("teensy", root); tool.same("teensyts4", root)
    (root / "firmware/shared/ap_secret.h").write_text('#define AP_PASSWORD "y"\n')
    assert not tool.problems(root), "another password on this computer counts as new firmware"

    long = ("Camera number 1 to 20 on the SETUP screen, and a keypad to put it in with, "
            "so that a mount can be the eleventh camera of a house with two rooms.")
    n = tool.new("hub", long, root, today="2027-01-04")
    versions, record = tool.load(root)
    assert n == was["hub"] + 1 and record["hub"]["version"] == n
    assert versions["hub"][0] == fwv.Release(n, "2027-01-04", long), versions["hub"][0]
    assert {k: v[0].number for k, v in versions.items()} == {**was, "hub": n}, \
        "a new version of the hub changed another firmware's number"
    text = (root / "firmware/shared/fw_versions.h").read_text()
    assert max(map(len, text.splitlines())) <= 90, "the entry was not folded"
    assert not tool.problems(root), tool.problems(root)
    # The number raised by hand: what is written down is still the old one's.
    (root / "firmware/shared/fw_versions.h").write_text(
        text.replace(f"#define FW_VERSION_HUB        {n}", f"#define FW_VERSION_HUB        {n + 1}")
            .replace(f"//   {n}  2027", f"//   {n + 1}  2027-01-05  More.\n//   {n}  2027"))
    assert "but what is written down" in "".join(tool.problems(root)), tool.problems(root)
print("   the next number, its line, the rest as it was; raised by hand is noticed   OK")


print("\n5. the list:")
versions = fwv.parse_versions(src(tool.VERSIONS))
assert set(versions) == set(tool.SKETCHES), set(versions) ^ set(tool.SKETCHES)
for name, releases in versions.items():
    assert all(r.what.endswith(".") and len(r.what) > 10 for r in releases), (name, releases)
    dates = [r.date for r in releases]
    assert dates == sorted(dates, reverse=True), f"{name}'s dates are out of order: {dates}"
good = "// ── hub ───\n//   2  2027-01-01  Two.\n//   1  2026-12-25  One.\n#define FW_VERSION_HUB  2\n"
assert fwv.parse_versions(good)["hub"][0].number == 2
for what, bad in {
    "a number its list does not reach": good.replace("HUB  2", "HUB  3"),
    "a number missing from the list":   good.replace("//   1  2026-12-25  One.\n", ""),
    "a number under the wrong name":    good.replace("VERSION_HUB", "VERSION_SAT"),
}.items():
    try:
        fwv.parse_versions(bad)
    except ValueError:
        continue
    raise AssertionError(f"{what} was read without a word")
missing_file = fwv.Versions.load(REPO / "no such folder" / "fw_versions.h")
assert missing_file.newest("hub") == 0 and missing_file.of == {}, "an app on its own does not start"
with tempfile.TemporaryDirectory() as td:
    broken = Path(td) / "fw_versions.h"
    broken.write_text(good.replace("HUB  2", "HUB  3"), encoding="utf-8")
    assert fwv.Versions.load(broken).of == {}, "a damaged list keeps the app from starting"
print("   every entry read, the contradictions refused   OK")


print("\n6. each sketch, its own name:")
info_h = src("firmware/shared/fw_info.h")
kinds = {k.lower(): int(v) for k, v in re.findall(r"^#define FW_KIND_(\w+)\s+(\d+)", info_h, re.M)}
assert kinds == {target: k for k, (target, _, _, _) in fwv.KINDS.items()}, \
    "fw_info.h and fw_versions.py name the kinds differently"
flags = {k: int(v, 16) for k, v in re.findall(r"^#define FW_FLAG_(\w+)\s+(0x\w+)", info_h, re.M)}
assert flags == {"WIRELESS": fwv.FLAG_WIRELESS, "ON_TRIAL": fwv.FLAG_ON_TRIAL,
                 "WENT_BACK": fwv.FLAG_WENT_BACK, "PLACE_1": fwv.FLAG_PLACE_1,
                 "PLACE_2": fwv.FLAG_PLACE_2, "PASSES_ON": fwv.FLAG_PASSES_ON}, flags
build, build_bat = src("tools/build.sh"), src("tools/build.bat").replace("\r\n", "\n")
for kind, (target, number_of, _, _) in fwv.KINDS.items():
    assert number_of in tool.SKETCHES, target
    m = re.search(rf'^\s*{target}\)\s+echo "\$REPO/(\S+?)"', build, re.M)
    assert m and m[1] == tool.SKETCHES[number_of], f"build.sh builds {target} from {m and m[1]}"
    m = re.search(rf'^if /i "%~1"=="{target}" \($(.*?)^\)$', build_bat, re.M | re.S)
    folder = m and re.search(r'set "SKETCH=(\S+)"', m[1])[1].replace("\\", "/")
    assert folder == tool.SKETCHES[number_of], f"build.bat builds {target} from {folder}"
# The name inside each firmware.  A board in use takes a wireless update only with its own,
# so these stay as they are, whatever the build scripts call them.
assert {k: v[3] for k, v in fwv.KINDS.items()} == {
    1: "hub", 2: "hubeth", 3: "sat", 4: "amoled", 5: "teensy", 6: "teensyts3", 7: "p4display"}, \
    "the boards in use would refuse their next update"
sends = {
    "firmware/esp32_satellite/esp32_satellite.ino": ("sat", "SAT"),
    "firmware/esp_mount_amoled175/esp_mount_amoled175.ino": ("amoled", "AMOLED"),
    "firmware/teensy41_mount_ts3/teensy41_mount_ts3.ino": ("teensyts3", "TEENSY"),
    "firmware/teensy41_mount/teensy41_mount.ino": ("teensy", "TEENSYTS4"),
    "firmware/esp32_display_p4/hub_display.cpp": ("p4display", "DISPLAY"),
}
for path, (mark, NAME) in sends.items():
    text = src(path)
    assert mark == fwv.KINDS[kinds[NAME.lower()]][3], f"{path}: the app looks for another name in it"
    assert f'FW_MARK("{mark}", FW_VERSION_{NAME})' in text, f"{path} does not print its mark"
    assert set(re.findall(r"FW_KIND_(\w+)", text)) == {NAME}, f"{path} sends another board's kind"
    assert set(re.findall(r"FW_VERSION_(\w+)", text)) == {NAME}, f"{path} sends another's number"
hub_ino = src("firmware/esp32_hub_eth/esp32_hub_eth.ino")
m = re.search(r'#if HUB_WIRED\n#define HUB_FW_KIND  (\w+)\n#define HUB_FW_NAME  "(\w+)"\n#else\n'
              r'#define HUB_FW_KIND  (\w+)\n#define HUB_FW_NAME  "(\w+)"\n#endif', hub_ino)
assert m and m.groups() == ("FW_KIND_HUBETH", "hubeth", "FW_KIND_HUB", "hub"), m and m.groups()
assert "fw_info_now(HUB_FW_KIND, FW_VERSION_HUB, FW_BUILT," in hub_ino
assert "FW_MARK(HUB_FW_NAME, FW_VERSION_HUB)" in hub_ino
print("   kind, number and mark, in all six; build.sh's names   OK")


print("\n7. from the board to the app:")
HARNESS = r"""
#include <cstdio>
#include "../firmware/shared/fw_info.h"
static void out(const char *name, const uint8_t *p, unsigned n) {
    printf("%s ", name);
    for (unsigned i = 0; i < n; i++) printf("%02x", p[i]);
    puts("");
}
int main() {
    PayloadHealth h = {};
    h.uptime_s = 5000; h.free_heap = 8000000; h.min_free_heap = 7900000;
    h.loop_max_ms = 12; h.tx_fail = 3; h.rssi = -44; h.node_u32 = 0x01020304;
    FwInfo f = {};
    f.version = 0x0102; f.flags = FW_FLAG_WIRELESS | FW_FLAG_WENT_BACK;
    f.built = fw_built_minutes("Dec 25 2026", "01:02:59");
    f.image[0] = 0xA1; f.image[1] = 0xB2; f.image[2] = 0xC3; f.image[3] = 0xD4;
    uint8_t buf[PKT_BUF_SIZE + 4];
    const uint8_t nodes[] = {HEALTH_NODE_HUB, HEALTH_NODE_TEENSY, HEALTH_NODE_DISPLAY,
                             HEALTH_NODE_SATELLITE};
    for (uint8_t node : nodes) {
        h.node_type = node; f.kind = (uint8_t)(node + 1);
        char name[16]; snprintf(name, sizeof(name), "node%d", node);
        out(name, buf, build_health_fw(buf, 0xFE, 7, &h, &f));
    }
    // A round screen, as send_health() writes it: the record after its own tail.
    h.node_type = HEALTH_NODE_BRIDGE; f.kind = FW_KIND_AMOLED;
    uint8_t p[24 + HEALTH_BRIDGE_TAIL_LEN + HEALTH_FW_LEN];
    encode_health_payload(p, &h);
    HealthBridgeTail t = {}; t.iram_free = 142000; t.cam_slowest_ms = 0x0313;
    encode_health_bridge_tail(p + 24, &t);
    encode_fw_info(p + 24 + HEALTH_BRIDGE_TAIL_LEN, &f);
    out("node1", buf, build_packet(buf, 3, 8, CMD_HEALTH, p, sizeof(p)));
    // Every day of twelve years, at a minute of its own.
    static const char *M[] = {"Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"};
    static const int L[] = {31,28,31,30,31,30,31,31,30,31,30,31};
    int n = 0;
    for (int y = 2020; y < 2032; y++) for (int m = 0; m < 12; m++)
        for (int d = 1; d <= L[m] + (m == 1 && y % 4 == 0); d++, n++) {
            char date[16], time[16];
            snprintf(date, sizeof(date), "%s %2d %d", M[m], d, y);   // as __DATE__ writes it
            snprintf(time, sizeof(time), "%02d:%02d:59", n % 24, n % 60);
            printf("day %u\n", fw_built_minutes(date, time));
        }
    printf("nonsense %u\n", fw_built_minutes("??? ?? ????", "??:??:??"));
    puts(FW_MARK("amoled", FW_VERSION_AMOLED));
}
"""
with tempfile.TemporaryDirectory() as td:
    exe = Path(td) / "t"
    r = subprocess.run(["c++", "-std=gnu++17", "-Wall", "-Wextra", "-Werror", "-x", "c++", "-",
                        "-I", str(REPO / "tools"), "-o", str(exe)],
                       input=HARNESS, capture_output=True, text=True, cwd=str(REPO / "tools"))
    assert r.returncode == 0, r.stderr[:2000]
    out = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout.splitlines()

OLD_APP = r"""
import struct, sys
# decode_health() as it was before the record (ced9e0d): by length alone.
def old(payload):
    assert len(payload) >= 24
    head = struct.unpack(">BBIIIHHbBI", payload[:24])
    tail = struct.unpack(">IIIHH", payload[24:40]) if len(payload) >= 40 else None
    return head, tail
"""
scope = {}
exec(OLD_APP, scope)
built = datetime(2026, 12, 25, 1, 2)
for node in range(5):
    raw = bytes.fromhex(next(l.split()[1] for l in out if l.startswith(f"node{node} ")))
    reader = protocol.PacketReader()
    reader.feed(raw)
    pkts = reader.packets()
    assert len(pkts) == 1 and pkts[0].cmd == protocol.Cmd.HEALTH, node
    payload = pkts[0].payload
    rec = fwv.decode_fw_record(payload)
    kind = 4 if node == 1 else node + 1
    assert rec == fwv.FwRecord(kind, 0x0102, fwv.FLAG_WIRELESS | fwv.FLAG_WENT_BACK, built,
                               b"\xA1\xB2\xC3\xD4"), (node, rec)
    assert rec.wireless and rec.went_back and not rec.on_trial
    h = protocol.decode_health(payload)
    assert (h.node_type, h.uptime_s, h.tx_fail, h.rssi, h.node_u32) == (node, 5000, 3, -44, 0x01020304)
    assert (h.iram_free, h.cam_slowest_ms) == ((142000, 0x0313) if node == 1 else (None, None)), (
        f"board type {node}: the record was read as a round screen's memory figures: {h}")
    head, tail = scope["old"](payload)
    assert head[2] == 5000 and (tail is None) == (node != 1), \
        f"an app from before the record misreads board type {node}"
    # The same board on older firmware: no record, and nothing made up.
    assert fwv.decode_fw_record(payload[:-12]) is None, node
    # Whatever a board appends later goes after the record, which stays where it is.
    assert fwv.decode_fw_record(payload + b"\x99" * 20) == rec, node
print("   hub, satellite, display, Teensy, round screen; and to an older app   OK")


print("\n8. when it was compiled:")
got = [int(l.split()[1]) for l in out if l.startswith("day ")]
day, n = datetime(2020, 1, 1), 0
for minutes in got:
    want = day + timedelta(days=n, hours=n % 24, minutes=n % 60)
    assert fwv._EPOCH + timedelta(minutes=minutes) == want, (want, minutes)
    n += 1
assert n == 4383, n
assert "nonsense 0" in out
mark = out[-1]
assert re.fullmatch(r"PTSFW1\|amoled\|\d+\|[A-Z][a-z]{2} [ \d]\d \d{4}\|\d\d:\d\d:\d\d\|", mark), mark
print(f"   {n} days, and the mark: {mark}   OK")


print("\n9. what the app says of a board:")
V = fwv.Versions({"amoled": [fwv.Release(3, "2027-01-03", "Three."), fwv.Release(2, "2027-01-02", "Two."),
                             fwv.Release(1, "2026-12-25", "One.")],
                  "hub": [fwv.Release(1, "2026-12-25", "One.")],
                  "sat": [fwv.Release(1, "2026-12-25", "One.")]})
rec = lambda kind, version, flags=0: fwv.FwRecord(kind, version, flags, built)
assert [r.number for r in V.missing(rec(4, 1))] == [3, 2]
assert V.missing(rec(4, 3)) == [] and [r.number for r in V.missing(None, "amoled")] == [3, 2, 1]
assert V.newer_than_ours(rec(4, 4)) and not V.newer_than_ours(rec(4, 3))
assert not fwv.Versions().newer_than_ours(rec(4, 4)), "an app that knows no versions calls one newer"
watch = fwv.FirmwareWatch(V)
say = lambda node, r: watch.describe(fwv.Board("x", 1, node, r, 0.0))
assert say(1, rec(4, 3)) == "version 3, built 25 Dec 01:02"
assert say(1, rec(4, 1)) == "version 1, built 25 Dec 01:02 — needs flashing: version 3 is out"
assert say(1, None) == "from before there were version numbers — needs flashing: version 3 is out"
assert "newer than this copy of the project, which stops at 3" in say(1, rec(4, 5))
assert "on trial" in say(1, rec(4, 3, fwv.FLAG_ON_TRIAL))
assert "did not work out" in say(1, rec(4, 2, fwv.FLAG_WENT_BACK))
assert say(0, rec(2, 1)) == say(0, rec(1, 1)), "the wired hub and the XIAO hub share a number"
print("   behind, newest, ahead, from before numbers, on trial, gone back   OK")


print("\n10. one line, when there is news:")
def health(node, r):
    head = struct.pack(">BBIIIHHbBI", node, 1, 5000, 8 << 20, 7 << 20, 10, 0, -50, 0, 0)
    tail = bytes(protocol.HEALTH_BRIDGE_TAIL_LEN) if node == 1 else b""
    if r is None:
        return head + tail
    minutes = int((r.built - fwv._EPOCH).total_seconds() // 60)
    return head + tail + struct.pack(">BHBI4s", r.kind, r.version, r.flags, minutes, r.image)
w = fwv.FirmwareWatch(V)
note = lambda who, addr, node, r, t=0.0: w.note(who, addr, node, health(node, r), t)
assert note("cam1", 1, 1, rec(4, 1)).startswith("FIRMWARE cam1 round screen: version 1")
assert note("cam1", 1, 1, rec(4, 1), 10.0) is None, "said again every ten seconds"
assert note("cam1", 1, 2, None).startswith("FIRMWARE cam1 Teensy: from before"), \
    "a mount's two boards are taken for one"
assert "(it was on version 1)" in note("cam1", 1, 1, rec(4, 3))
assert note("cam2", 2, 1, rec(4, 3)).startswith("FIRMWARE cam2 round screen")
rebuilt = fwv.FwRecord(4, 3, 0, built + timedelta(minutes=5))
assert "built 25 Dec 01:07" in note("cam2", 2, 1, rebuilt), "the same number, flashed again: no word"
assert note("hub", 0xFE, 0, rec(1, 1)).startswith("FIRMWARE hub: ")
assert note("display", 0xFD, 3, None).startswith("FIRMWARE hub display: ")
# A satellite: nameless at first, then named; after a restart of the hub it is in
# another place, and another one is in its old one.
assert note("SAT 1", 0xF1, 4, rec(3, 1)).startswith("FIRMWARE satellite 1: ")
assert note("Foyer", 0xF1, 4, rec(3, 1)).startswith("FIRMWARE satellite Foyer: ")
assert note("Hall", 0xF2, 4, rec(3, 1)) is not None
names = lambda: [b.name for b in w.boards()]
assert names() == ["hub", "hub display", "satellite Foyer", "satellite Hall", "cam1 round screen",
                   "cam1 Teensy", "cam2 round screen"], names()
assert note("Hall", 0xF1, 4, rec(3, 1)) is None and note("Foyer", 0xF2, 4, rec(3, 1)) is None, \
    "the satellites changed places, and that was called news"
assert [(b.name, b.addr) for b in w.boards() if b.node == 4] == [("satellite Hall", 0xF1),
                                                                ("satellite Foyer", 0xF2)]
assert note("Foyer", 0xF3, 4, rec(3, 1)) is None
assert [(b.name, b.addr) for b in w.boards() if b.node == 4] == [("satellite Hall", 0xF1),
                                                                ("satellite Foyer", 0xF3)], \
    "a satellite that came back in another place is listed twice"
assert next(b for b in w.boards() if b.name == "cam1 round screen").heard == 0.0
print("   first heard, changed, flashed again; satellites by name   OK")

print("\nALL CHECKS PASSED")
