#!/usr/bin/env python3
"""
Which port a board is flashed through, when nobody names one.

A Teensy straight from its packet has no serial port at all, and tools/build.sh looked for
nothing else: "no board port found", with the board plugged in.  And on Windows the port had
to be looked up and typed every time.

tools/build.sh (Mac, Linux) and tools/find_port.py (for tools/build.bat) look at the same made-up
computers here, and have to come to the same answer.

  1. one board, among what every computer lists     it is taken
  2. a Teensy: new, running, or beside another board  the right one of the two is taken
  3. none, or several                                 it says what to do, and flashes nothing
  4. no Arduino CLI on this computer                  it says how to get it; tools/bin is looked in
  5. tools/build.bat asks find_port.py, and can name a satellite

Run directly, or via tools/run_tests.sh with the rest.
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import find_port  # noqa: E402

HEAD = ("Port", "Protocol", "Type", "Board Name", "FQBN", "Core")


def serial(address, vid="", board=""):
    return {"address": address, "protocol": "serial", "label": address, "board": board,
            "protocol_label": "Serial Port (USB)" if vid else "Unknown", "vid": vid}


def teensy(address):
    return {"address": address, "protocol": "teensy", "label": "HalfKay", "board": "Teensy 4.1",
            "protocol_label": "Teensy Ports", "vid": ""}


def as_text(ports):
    """The table of "arduino-cli board list"."""
    rows = [HEAD] + [(p["address"], p["protocol"], p["protocol_label"], p["board"] or "", "", "") for p in ports]
    wide = [max(len(r[i]) for r in rows) for i in range(len(HEAD))]
    return "\n".join(" ".join(c.ljust(w) for c, w in zip(r, wide)).rstrip() for r in rows) + "\n"


def as_json(ports):
    return json.dumps({"detected_ports": [
        {"port": {"address": p["address"], "label": p["label"], "protocol": p["protocol"],
                  "protocol_label": p["protocol_label"],
                  **({"properties": {"vid": p["vid"], "pid": "0x1001"}} if p["vid"] else {})},
         **({"matching_boards": [{"name": p["board"]}]} if p["board"] else {})} for p in ports]})


# A Mac always has the first two.
MAC = [serial("/dev/cu.Bluetooth-Incoming-Port"), serial("/dev/cu.debug-console")]
XIAO = serial("/dev/cu.usbmodem1101", "0x303A", "ESP32 Family Device")
ETH = serial("/dev/cu.usbmodem2101", "0x303A", "ESP32 Family Device")
P4 = serial("/dev/cu.usbmodem5A6B0123451", "0x1A86")
NEW = teensy("usb:14100000")
RUNNING = [serial("/dev/cu.usbmodem178888801", "0x16C0", "Teensy 4.1"), teensy("/dev/cu.usbmodem178888801")]

CASES = [   # what is plugged in, what is flashed, the port (None: it has to refuse)
    ("the XIAO alone", [XIAO], "hub", "/dev/cu.usbmodem1101"),
    ("the display alone", [P4], "display", "/dev/cu.usbmodem5A6B0123451"),
    ("a new Teensy alone", [NEW], "teensy", "usb:14100000"),
    ("a running Teensy alone", RUNNING, "teensy", "/dev/cu.usbmodem178888801"),
    ("a new Teensy beside a hub", [ETH, NEW], "teensy", "usb:14100000"),
    ("the hub beside a new Teensy", [ETH, NEW], "hubeth", "/dev/cu.usbmodem2101"),
    ("a running Teensy beside a hub", [ETH, *RUNNING], "teensyts4", "/dev/cu.usbmodem178888801"),
    ("the hub beside a running Teensy", [ETH, *RUNNING], "hubeth", "/dev/cu.usbmodem2101"),
    ("a new Teensy, by the name it had", [ETH, NEW], "teensyts3", "usb:14100000"),
    ("nothing", [], "amoled", None),
    ("nothing, for a Teensy", [], "teensy", None),
    ("only a Teensy, for a hub", [NEW], "hub", None),
    ("only a running Teensy, for a hub", RUNNING, "hub", None),
    ("two boards", [XIAO, ETH], "hub", None),
    ("two Teensies", [NEW, teensy("usb:14200000")], "teensy", None),
]

top = Path(tempfile.mkdtemp())
ROOT = top / "with a space"
for d in ("tools", "bin", "libraries", "firmware/teensy41_mount", "firmware/teensy41_mount_ts3", "firmware/esp32_hub_eth",
          "firmware/esp_mount_amoled175", "firmware/esp32_display_p4", "firmware/esp32_satellite"):
    (ROOT / d).mkdir(parents=True)
for f in ("build.sh", "find_port.py", "build.bat"):
    shutil.copy(REPO / "tools" / f, ROOT / "tools" / f)
CLI = f"""#!/bin/sh
case "$*" in
    "board list") cat "{top}/list.txt" ;;
    "board list --format json") cat "{top}/list.json" ;;
    *) for a in "$@"; do printf '%s\\n' "$a"; done >> "{top}/log"; echo -- >> "{top}/log" ;;
esac
"""


def put(where, name, text):
    p = ROOT / where / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    p.chmod(0o755)


put("bin", "arduino-cli", CLI)
put("bin", "python3", "#!/bin/sh\nexit 0\n")
ENV = {"PATH": f"{ROOT}/bin:/usr/bin:/bin", "HOME": str(ROOT)}
has_sh = bool(shutil.which("bash"))


def flash(target, path=ENV["PATH"], **env):
    """The port it uploads to (None if it does not), and what it says."""
    (top / "log").write_text("")
    r = subprocess.run(["bash", str(ROOT / "tools/build.sh"), "flash", target], capture_output=True, text=True,
                       env={**ENV, "PATH": path, **env})
    ran = [c.split("\n") for c in (top / "log").read_text().split("\n--\n")[:-1]]
    up = [c for c in ran if c[0] == "upload"]
    assert (r.returncode == 0) == bool(up) and len(up) <= 1, (target, r.returncode, r.stdout, r.stderr, ran)
    return (up[0][up[0].index("-p") + 1] if up else None), r.stdout + r.stderr, ran


def asked(target):
    """What build.bat would be given: stdout's only line, and what is said beside it."""
    r = subprocess.run([sys.executable, str(ROOT / "tools/find_port.py"), target], capture_output=True, text=True, env=ENV)
    lines = r.stdout.split()
    assert (r.returncode == 0) == (len(lines) == 1) and len(lines) <= 1, (target, r)
    return (lines[0] if lines else None), r.stderr


def one(case):
    name, plugged, target, want = case
    (top / "list.txt").write_text(as_text(MAC + plugged))
    (top / "list.json").write_text(as_json(MAC + plugged))
    got, said = asked(target)
    assert got == want, f"{name}: find_port.py takes {got} and not {want}\n{said}"
    texts = [said]
    if has_sh:
        got, said, _ = flash(target)
        assert got == want, f"{name}: build.sh takes {got} and not {want}\n{said}"
        texts.append(said)
    if want is None:
        several = len([p for p in plugged if target.startswith("teensy") == (p["protocol"] == "teensy")]) > 1
        for t in texts:
            if several:
                assert all(p["address"] in t for p in plugged), f"{name}: it does not say which there are\n{t}"
            else:
                assert ("button" in t) and ("Teensy" in t) == target.startswith("teensy"), f"{name}: what now?\n{t}"
    return name


try:
    print("1. and 2. one board, and Teensies:")
    for c in CASES:
        if c[3]:
            print(f"   {one(c)}: {c[3]}   OK")
    print("3. none, or several:")
    for c in CASES:
        if not c[3]:
            one(c)
    print("   it says what to do, and nothing is flashed   OK")
    # Windows names them COM3 and so on, and a Bluetooth one among them has no vendor.
    win = [serial("COM3"), serial("COM7", "303A"), teensy("usb:0/140000/0/1")]
    assert find_port.choose("hubeth", find_port.ports(as_json(win))) == {"COM7": ""}
    assert find_port.choose("teensy", find_port.ports(as_json(win))) == {"usb:0/140000/0/1": "Teensy 4.1"}
    assert find_port.ports('{"detected_ports": null}') == [] == find_port.ports("")
    assert find_port.ports(json.dumps([{"port": {"address": "COM4", "protocol": "serial"}}]))[0]["address"] == "COM4", "as older ones say it"

    # The CLI writes UTF-8 whatever alphabet the computer has: here one that knows no “ and no ú.
    odd = json.loads(as_json(MAC + [{**XIAO, "board": "Grú “S3”"}]))
    (top / "list.json").write_bytes(json.dumps(odd, ensure_ascii=False).encode("utf-8"))
    ENV.update(LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
    assert asked("hub") == ("/dev/cu.usbmodem1101", ""), "a board's name with an accent keeps it from being found"
    for k in ("LC_ALL", "PYTHONUTF8", "PYTHONCOERCECLOCALE"): del ENV[k]

    if has_sh:
        print("4. no Arduino CLI:")
        (top / "list.txt").write_text(as_text(MAC + [XIAO]))
        none = "/usr/bin:/bin"
        got, said, ran = flash("hub", path=none)
        assert got is None and not ran and "python3 tools/setup.py" in said, said
        put("tools/bin", "arduino-cli", CLI)
        assert flash("hub", path=none)[0] == "/dev/cu.usbmodem1101", "the one that setup.py fetched is not found"
        put("tools/bin", "arduino-cli", "#!/bin/sh\necho the fetched one; exit 1\n")
        assert flash("hub")[0] == "/dev/cu.usbmodem1101", "the computer's own comes first"
        got, said, ran = flash("sat", SAT_NAME="Concert Hall")
        assert got is None and not ran and "SAT_NAME must not contain spaces" in said, said
        assert any('-DSAT_NAME="Foyer"' in a for c in flash("sat", SAT_NAME="Foyer")[2] for a in c)
        assert not any("SAT_NAME" in a for c in flash("sat", SAT_NAME="")[2] for a in c)
        print("   it says how to get it, and finds it in tools/bin; a satellite's name with a space is refused   OK")
finally:
    shutil.rmtree(top, ignore_errors=True)

print("5. tools/build.bat (read, not run: that takes a Windows PC):")
bat = (REPO / "tools/build.bat").read_text(encoding="utf-8")
code = "\n".join(l for l in bat.splitlines() if not l.upper().startswith("REM"))
assert re.search(r'''if "%PORT%"=="" for /f "delims=" %%p in \('%PY% "%REPO%\\tools\\find_port\.py" %TARGET%'\) do set "PORT=%%p"''', code)
assert code.index("find_port.py") < code.index("no port given"), "it gives up before it has looked"
assert code.index(r'set "PATH=%PATH%;%REPO%\tools\bin"') < code.index("where arduino-cli") < code.index("arduino-cli compile")
assert "-DSAT_NAME_PLAIN=%SAT_NAME%" in code
labels = {m.lower() for m in re.findall(r"^:(\w+)", bat, re.M)}
used = {m.lower() for m in re.findall(r"(?:goto|call)\s+:(\w+)", code, re.I)}
assert used <= labels, f"no such place in build.bat: {used - labels}"
ino = (REPO / "firmware/esp32_satellite/esp32_satellite.ino").read_text(encoding="utf-8")
assert re.search(r"defined\(SAT_NAME_PLAIN\) && !defined\(SAT_NAME\)", ino), "the satellite does not know that name"
assert subprocess.run(["git", "check-attr", "eol", "tools/build.bat"], cwd=REPO, capture_output=True, text=True).stdout.strip().endswith("crlf"), \
    "cmd can miss a label in a .bat with a Mac's line ends, and GitHub's ZIP would have them"
print("   it asks find_port.py, looks in tools\\bin, and hands a satellite its name   OK")

print("\nALL CHECKS PASSED")
