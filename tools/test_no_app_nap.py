#!/usr/bin/env python3
"""
macOS must not slow the PC app down while nobody can see its window.

It does that ("App Nap") to an app whose window is covered, in another Space, or on a
remote screen that was just closed: timers and the serial port are then served seconds
late.  On 2026-12-23 the app stood still for 25 s and greyed a mount that was fine.

What macOS then does with it takes a minute on a real screen to see, so it is not
measured here: only that the app asks, asks for the right thing, asks in time, and
starts whatever the answer is.  How to see it is in no_app_nap.py, and it was seen on
2026-12-31: without LATENCY_CRITICAL the disk and the processor were held back after 31 s
out of sight, and with it nothing was.
"""
import logging, os, pathlib, re, subprocess, sys

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
import no_app_nap

print("1. what it asks for:")
IDLE_SLEEP_OFF   = 1 << 20                        # NSProcessInfo.h
LATENCY_CRITICAL = 0xFF00000000
assert no_app_nap._USER_INITIATED == 0x00FFFFFF & ~IDLE_SLEEP_OFF, \
    f"{no_app_nap._USER_INITIATED:#x} is not 'the user asked for this, and the computer may still sleep'"
print("   no App Nap, and the computer's own sleep left alone        OK")

print("\n2. the answer:")
if sys.platform == "darwin":
    # In a process of its own: a mistake in talking to macOS ends the process, not an exception.
    # Qt empties the autorelease pool after every event, and a request nobody holds on to goes
    # with it.  pmset lists only requests that keep the computer awake too, so this one does.
    HELD = """
import ctypes, ctypes.util, os, subprocess
import no_app_nap
no_app_nap._USER_INITIATED |= 1 << 20
real, asked = ctypes.CFUNCTYPE, []
def noting(*types):
    def bind(function):
        call = real(*types)(function)
        def sent(*args):
            asked.append(args[2:])
            return call(*args)
        return sent
    return bind
ctypes.CFUNCTYPE = noting
objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
objc.objc_autoreleasePoolPush.restype = ctypes.c_void_p
objc.objc_autoreleasePoolPop.argtypes = [ctypes.c_void_p]
pool = objc.objc_autoreleasePoolPush()
took = no_app_nap.stay_awake()
objc.objc_autoreleasePoolPop(pool)
held = subprocess.run(["pmset", "-g", "assertions"], capture_output=True, text=True).stdout
print(took, any(f"pid {os.getpid()}(" in line for line in held.splitlines()),
      *(args[0] for args in asked if len(args) == 2))
"""
    got = subprocess.run([sys.executable, "-c", HELD], cwd=REPO / "pc_app", capture_output=True, text=True, timeout=60)
    said = got.stdout.split()
    assert got.returncode == 0 and said[:2] == ["True", "True"], \
        f"took it, still holds it: {got.stdout!r}, exit {got.returncode} {got.stderr[-400:]!r}"
    assert said[2:] == [str(0x00FFFFFF | LATENCY_CRITICAL)], \
        f"asked for {[hex(int(n)) for n in said[2:]]}: the disk and the processor can still be held back"
    print("   macOS takes it, and it lasts                               OK")
else:
    print("   macOS takes it                                             SKIPPED, this is not a Mac")


class Lines(logging.Handler):
    def __init__(self): super().__init__(); self.got = []
    def emit(self, rec): self.got.append((rec.levelno, rec.getMessage()))


lines = Lines(); no_app_nap.log.addHandler(lines); no_app_nap.log.propagate = False
load, platform = no_app_nap.ctypes.cdll.LoadLibrary, sys.platform
asked = []


def refuses(name):
    asked.append(name)
    raise OSError("no such library")


no_app_nap.ctypes.cdll.LoadLibrary = refuses
try:
    sys.platform = "win32"
    assert no_app_nap.stay_awake() is False and not asked and not lines.got, f"on Windows it looks for {asked}, and says {lines.got}"
    sys.platform = "darwin"
    assert no_app_nap.stay_awake() is False and asked, "it did not even try"
    assert [level for level, _ in lines.got] == [logging.WARNING], f"a refusal is logged as {lines.got}"
finally:
    no_app_nap.ctypes.cdll.LoadLibrary, sys.platform = load, platform
print("   not asked on Windows; refused, the app starts all the same OK")

print("\n3. the app asks:")
main = (REPO / "pc_app/main.py").read_text()
body = main[main.index("def main()"):]
asks = re.search(r"^    no_app_nap\.stay_awake\(\)$", body, re.M)
assert asks, "main() never asks macOS to leave the app alone"
assert body.index("QApplication(sys.argv)") < asks.start() < body.index("Bridge()"), \
    "it is asked too late: the hub is already being talked to"
print("   before it talks to the hub                                 OK")

print("\nALL CHECKS PASSED")
