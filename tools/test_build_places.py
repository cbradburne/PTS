#!/usr/bin/env python3
"""
A Teensy's firmware for a wireless update, and what stands before a flash with the cable.

tools/build.sh itself runs here, with a stand-in for arduino-cli that writes down what it
is asked for.

  1. teensyts3-1 and the like: the same board settings, linked for their place, in a folder
     of their own, and never handed to the Teensy Loader
  2. a cable cannot put one on: refused before anything is built
  3. one for the cable: its first instructions are tried, and one that fails goes nowhere
  4. tools/build.bat does the same

Run directly, or via tools/run_tests.sh with the rest.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if not shutil.which("bash"):
    print("no bash: skipping what tools/build.sh does.\n\nALL CHECKS PASSED")
    sys.exit(0)

ROOT = Path(tempfile.mkdtemp()) / "with a space"
for d in ("tools", "bin", "libraries", "firmware/teensy41_mount", "firmware/teensy41_mount_ts3",
          "firmware/esp_mount_amoled175"):
    (ROOT / d).mkdir(parents=True)
shutil.copy(REPO / "tools/build.sh", ROOT / "tools/build.sh")
LOG = ROOT / "log"


def stand_in(name, text):
    p = ROOT / "bin" / name
    p.write_text("#!/bin/sh\n" + text)
    p.chmod(0o755)


stand_in("arduino-cli", r"""
[ "$1" = board ] && { printf 'Port Protocol\n/dev/cu.usbmodem77 serial\n'; exit 0; }
for a in "$@"; do printf '%s\n' "$a"; done >> "$OUT_LOG"; echo -- >> "$OUT_LOG"
""")
PYTHON = r"""
[ "$1" = -c ] && exit 0
printf 'python3\n%s\n%s\n--\n' "$1" "$2" >> "$OUT_LOG"; exit VERDICT
"""


def build(*args, python=PYTHON.replace("VERDICT", "0")):
    """What was run, and how it ended."""
    stand_in("python3", python)
    LOG.write_text("")
    r = subprocess.run(["bash", str(ROOT / "tools/build.sh"), *args], capture_output=True, text=True,
                       env={"PATH": f"{ROOT}/bin:/usr/bin:/bin", "OUT_LOG": str(LOG), "HOME": str(ROOT)})
    return [c.split("\n") for c in LOG.read_text().split("\n--\n")[:-1]], r.returncode, r.stdout + r.stderr


def props(cmd):
    return [cmd[i + 1] for i, a in enumerate(cmd) if a == "--build-property"]


def after(cmd, flag):
    return cmd[cmd.index(flag) + 1]


print("1. one for a place:")
for board, sketch in (("teensy", "teensy41_mount"), ("teensyts3", "teensy41_mount_ts3")):
    (plain, check), code, said = build(board)
    assert code == 0, said
    assert plain[0] == "compile" and not props(plain) and plain[-1] == f"{ROOT}/firmware/{sketch}", plain
    for place in "12":
        (cmd,), code, said = build(f"{board}-{place}")
        assert code == 0 and "ALL TARGETS COMPILE OK" in said, said
        assert after(cmd, "--build-path") == f"{ROOT}/.build/{board}-{place}"
        assert props(cmd) == [
            f'build.flags.ldspecs=-Wl,--defsym=FW_PLACE={place} "-T{{build.source.path}}/../shared/teensy41_place.ld"',
            "recipe.hooks.postbuild.1.pattern="], props(cmd)
        assert after(cmd, "--fqbn") == after(plain, "--fqbn") and cmd[-1] == plain[-1], \
            "a wireless one is another firmware than the one from the cable"
assert (REPO / "firmware/shared/teensy41_place.ld").is_file()
for wrong in ("teensyts3-0", "teensyts3-3", "amoled-1", "teensy-1-2"):
    ran, code, said = build(wrong)
    assert code == 1 and not ran and f"unknown target: {wrong}" in said, (wrong, ran, said)
print("   the same firmware, linked for its place, in its own folder   OK")


print("\n2. not with a cable:")
for t in ("teensy-1", "teensyts3-2"):
    ran, code, said = build("flash", t)
    assert code == 1 and not ran and f"tools/build.sh flash {t[:-2]}" in said, (ran, said)
print("   refused, with what to type instead   OK")


print("\n3. before a cable:")
(one, check, up), code, said = build("flash", "teensyts3")
assert code == 0 and check == ["python3", f"{ROOT}/tools/check_teensy_start.py", f"{ROOT}/.build/teensyts3"], check
assert up[0] == "upload" and after(up, "-p") == "/dev/cu.usbmodem77" and not props(up), up
for args in (("flash", "teensy"), ("teensy",)):
    ran, code, said = build(*args, python=PYTHON.replace("VERDICT", "1"))
    assert code == 1 and [c[0] for c in ran] == ["compile", "python3"], \
        f"a firmware that fails goes onto the Teensy all the same: {ran}"
ran, code, said = build("flash", "teensyts3", python="exit 1\n")       # a Mac's own python3, not installed
assert code == 0 and [c[0] for c in ran] == ["compile", "upload"] and "start  not checked" in said, (ran, said)
ran, code, said = build("flash", "amoled")
assert code == 0 and [c[0] for c in ran] == ["compile", "upload"] and "start" not in said, (ran, said)
stand_in("arduino-cli", "exit 1\n")
ran, code, said = build("flash", "teensyts3")
assert code == 1 and not ran, "a build that failed is checked, or flashed"
print("   tried first; one that fails goes nowhere; without Python it says so   OK")


print("\n4. on Windows:")
sh, bat = ((REPO / f"tools/build.{x}").read_text(encoding="utf-8") for x in ("sh", "bat"))
flags = [re.findall(r'--build-property ("(?:build|recipe)\.(?:\\"|[^"])*")', x) for x in (sh, bat)]
assert len(flags[0]) == 2 and [f.replace("$place", "%PLACE%") for f in flags[0]] == flags[1], flags
line = next(x for x in bat.split("\n") if x.startswith("arduino-cli compile"))
assert " %EXTRA% " in line and '--build-path "%OUT%\\%TARGET%"' in line, line
assert "for %%t in (teensy teensyts3) do for %%p in (1 2) do" in bat and 'call :resolve "%BASE%"' in bat
order = [bat.index(x) for x in ("if defined DO_FLASH if defined PLACE (", "\narduino-cli compile",
                                "check_teensy_start.py\" \"%OUT%\\%TARGET%\"\n        if errorlevel 1 goto :fail",
                                "\narduino-cli upload")]
assert order == sorted(order), order
print("   the same flags, the same order   OK")

print("\nALL CHECKS PASSED")
