"""No timer may wait on a deadline that the 49.7-day clock wrap turns into weeks.

millis() is 32 bits and wraps to zero every 49 days 17 h.  The Foyer satellite's
did at 07:49 on 2026-12-10, which the log showed as a power-on.  Its reconnect
waited on `now < _uplink_next_try_ms`, a deadline left by a failed connect in the
12-04 hub outage, when its clock read 3.80 billion ms.  A connect never cleared
it.  So when the hub's weekly restart dropped the link at 14:55:51 on 12-11,
the satellite never tried again: on, wired, still beaconing, and cut off until
late January, its one mount out of control for 57 minutes until a scan happened
to rank the hub above it.  The Teensy's look-at slew grace was the same shape:
armed before a wrap and tested after it, it held every look-at to the gentle
caps for weeks.

  1. clock_window.h and link_retry.h, compiled here: a window is a start and a
     length tested by age, right across the wrap and against a start a moment
     ahead of the clock, and shut for good once found over; the retry waits are
     the old ones (1, 2, 4, 8, 16 s), and a connect clears them;
  2. the satellite's two links and the Teensy's slew grace (both copies) use
     them, wired where they act;
  3. nothing in the firmware compares the clock with a deadline any more, but
     for the two cases listed below with the reason each is left.

tools/test_sat_client_relink.py runs the satellite's own reconnect code through
the Foyer's week, wrap included.  Run directly, or via tools/run_tests.sh.
"""
import pathlib, re, shutil, subprocess, sys, tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
FW = REPO / "firmware"
SHARED = FW / "shared"
W = 0xFFFFFFFF


def code_of(text: str) -> str:
    """Source without comments: the comments quote the old code on purpose."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(l.split("//")[0] for l in text.splitlines())


def body(src: str, sig: str) -> str:
    """The function that starts at `sig`, braces balanced."""
    i = src.index(sig)
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        depth += {"{": 1, "}": -1}.get(src[k], 0)
        if depth == 0:
            return src[i:k + 1]
    raise AssertionError(f"unbalanced braces after {sig!r}")


# ---- 1. the helpers, compiled here ------------------------------------------------
print("1. clock_window.h and link_retry.h:")
cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not cxx:
    print("   no C++ compiler: the helpers are not run here")
else:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="clockwin-"))
    (tmp / "h.cpp").write_text(r"""
#include <cstdio>
#include "link_retry.h"
// One window and one retry, driven a line at a time:
//   o FROM LEN   open the window     s   shut it      i NOW   is it open?
//   f NOW        a connect failed    c   connected    m NOW   may it try?
//   n            start both afresh
int main() {
    ClockWindow w;  LinkRetry r;
    char op;  unsigned a, b;
    while (scanf(" %c", &op) == 1) {
        switch (op) {
        case 'o': if (scanf("%u %u", &a, &b) != 2) return 2; w.open(a, b); break;
        case 's': w.shut(); break;
        case 'i': if (scanf("%u", &a) != 1) return 2; printf("%d\n", (int)w.is_open(a)); break;
        case 'f': if (scanf("%u", &a) != 1) return 2; printf("%u\n", r.failed(a)); break;
        case 'c': r.connected(); break;
        case 'm': if (scanf("%u", &a) != 1) return 2; printf("%d\n", (int)r.may_try(a)); break;
        case 'n': w = ClockWindow(); r = LinkRetry(); break;
        default: return 3;
        }
    }
}
""")
    r = subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(SHARED),
                        str(tmp / "h.cpp"), "-o", str(tmp / "h")], capture_output=True, text=True)
    assert r.returncode == 0, "the helpers do not compile cleanly:\n" + r.stderr[:1500]

    def answers(script: str) -> list:
        out = subprocess.run([str(tmp / "h")], input=script, capture_output=True,
                             text=True, timeout=30)
        assert out.returncode == 0, f"the driver stopped ({out.returncode}) on:\n{script}"
        return [int(x) for x in out.stdout.split()]

    def case(what: str, script: str, want: list):
        got = answers("n\n" + script)
        assert got == want, f"{what}: got {got}, want {want}"
        print(f"   {what:66} OK")

    # The window.
    case("shut until opened", "i 0\ni 5000\n", [0, 0])
    case("open for its length, shut at the end of it",
         "o 1000 2000\ni 1000\ni 2999\ni 3000\n", [1, 1, 0])
    case("found over, it stays shut (even at a time inside the old span)",
         "o 1000 2000\ni 3000\ni 1500\n", [0, 0])
    case("opened 500 ms before the wrap: open across it, for 2 s, then shut",
         f"o {W - 500} 2000\ni {W}\ni 0\ni 1498\ni 1499\n", [1, 1, 1, 0])
    case("opened 100 s before the wrap, looked at after it: shut",
         f"o {W - 99999} 2000\ni 5000\n", [0])
    case("a start 1 ms AHEAD of the clock (another task's stamp): just opened",
         "o 5000 2000\ni 4999\n", [1])
    case("opening for 0 ms leaves it shut", "o 1000 0\ni 1000\n", [0])
    case("shut() shuts an open window", "o 1000 2000\ns\ni 1500\n", [0])
    case("opened again, it runs from the second opening",
         "o 1000 2000\no 2500 2000\ni 4000\ni 4499\ni 4500\n", [1, 1, 0])
    # The two old deadlines failed exactly here, one on each side of the wrap.
    old_shut_at_once = not ((W - 900) < ((W - 1000 + 2000) & W))
    old_open_weeks = 5000 < ((W - 99999 + 2000) & W)
    assert old_shut_at_once and old_open_weeks, "the old deadline's two failures are not reproduced"
    print("   (the old `now < until` was shut at once in the first of these,")
    print("    and open for 49.7 days in the second)")

    # The retry.
    case("may try at first", "m 0\n", [1])
    case("the waits after failures: 1, 2, 4, 8, 16, 16 s, as before",
         "f 0\nf 0\nf 0\nf 0\nf 0\nf 0\n", [1000, 2000, 4000, 8000, 16000, 16000])
    case("held for its wait after a failure, then free",
         "f 10000\nm 10000\nm 10999\nm 11000\n", [1000, 0, 0, 1])
    case("a connect clears the wait at once",
         "f 0\nf 0\nf 0\nc\nm 1\n", [1000, 2000, 4000, 1])
    case("after a connect, the next failure waits 1 s again",
         "f 0\nf 0\nf 0\nc\nf 2\n", [1000, 2000, 4000, 1000])
    case("failed 500 ms before the wrap: held across it, free 1 s later",
         f"f {W - 500}\nm {W - 400}\nm 498\nm 499\n", [1000, 0, 0, 1])
    # The Foyer: failures in the 12-04 outage at 3.80 billion ms, connected, the
    # clock wrapped, and the hub's restart 31.1 h into the second lap.
    case("the Foyer's week: free to reconnect the moment the hub restarts",
         "f 3802584000\nf 3802585000\nf 3802587000\nf 3802591000\nf 3802599000\n"
         "c\nm 111960000\n", [1000, 2000, 4000, 8000, 16000, 1])
    old_deadline = 3802599000 + 16000
    assert 111960000 < old_deadline, "the old deadline would not have held the Foyer"
    print(f"   (the old deadline, {old_deadline:,} ms, held it until the clock came")
    print("    round to it again: late January)")
    shutil.rmtree(tmp, ignore_errors=True)

# ---- 2. where they are used -----------------------------------------------------
print("\n2. the satellite and the Teensy:")
SAT = (FW / "esp32_satellite/esp32_satellite.ino").read_text()
sat = code_of(SAT)
assert '#include "../shared/link_retry.h"' in sat, "the satellite does not include link_retry.h"
assert re.search(r"static LinkRetry\s+_uplink_retry;", sat) and \
       re.search(r"static LinkRetry\s+_cl_retry;", sat), \
    "the satellite's two links do not each have a LinkRetry"
for name, sig, retry in (
        ("the relay link", "static void uplink_service(uint32_t now)", "_uplink_retry"),
        ("the client link", "static void client_link_service(uint32_t now)", "_cl_retry")):
    f = body(sat, sig)
    gate = f"if (!eth_is_up() || !{retry}.may_try(now)) return;"
    assert gate in f, f"{name} does not wait on {retry}.may_try(now) before connecting"
    assert f.index(gate) < f.index("hub_connect("), f"{name} connects before asking whether it may"
    ok, failed = f.split("} else {", 1)
    assert f"{retry}.connected();" in ok, \
        f"{name}'s connect does not clear its wait: the next failure would not start at 1 s"
    assert f"{retry}.failed(now)" in failed, f"{name}'s failed connect does not start a wait"
    print(f"   {name:15} waits on {retry}: a failure starts it, a connect clears it  OK")
assert "_next_try_ms" not in sat and "_backoff_ms" not in sat, \
    "the satellite still keeps a retry deadline of its own"
print("   no retry deadline left in the satellite                               OK")

for d in ("teensy41_mount", "teensy41_mount_ts3"):
    h = code_of((FW / d / "MountMotion.h").read_text())
    cpp = code_of((FW / d / "MountMotion.cpp").read_text())
    assert '#include "../shared/clock_window.h"' in h and '#include "shared/clock_window.h"' in h, \
        f"{d}: MountMotion.h does not include clock_window.h by both paths (the Teensy builds a copy)"
    assert re.search(r"ClockWindow\s+_la_slew_grace;", h), f"{d}: the slew grace is not a ClockWindow"
    assert "_la_slew_until_ms" not in h + cpp, f"{d}: the slew deadline is still there"
    sel = body(cpp, "void MountMotion::setLookAtSubject(")
    first = sel[sel.index("if (!switching) {"):]
    first = first[:first.index("return;")]
    assert "if (_state == STATE_LOOK_AT_MOVE || _state == STATE_LOOK_AT_PRE_AIM) {\n" \
           "            _la_slew_grace.open(millis(), LOOK_AT_SLEW_DURATION_MS);" in first, \
        f"{d}: a first pick mid-move does not open the 2 s grace"
    assert "_la_slew_grace.open(millis(), _la_blend_ms + LOOK_AT_SLEW_SETTLE_MS);" in sel, \
        f"{d}: a switch does not hold the grace for the blend and its settling"
    assert sel.count("_la_slew_grace.open(") == 2, f"{d}: the grace is opened somewhere unexpected"
    look = body(cpp, "void MountMotion::_updateLookAt(bool check_slider_arrival)")
    assert "if (_la_slew_grace.is_open(millis())) {" in look, \
        f"{d}: the look-at's axis coordination does not ask the grace"
    drive = body(cpp, "void MountMotion::_driveTowardTarget(int axis, int32_t target, float max_steps_s)")
    assert "|| _la_slew_grace.is_open(millis());" in drive, \
        f"{d}: the slew caps do not ask the grace"
    print(f"   {d:18} slew grace: a ClockWindow, opened at both picks, asked twice  OK")

# ---- 3. no deadline anywhere else ------------------------------------------------
print("\n3. the clock compared with a deadline, anywhere in the firmware:")
CLOCK = r"(?:millis\(\)|micros\(\)|\bnow\b|\bnowm\b|\bnow_ms\b|\bsince_boot_ms\b)"
VAR = r"_?[a-z][A-Za-z0-9_]*(?:\[[^\]]*\])?"
FWD = re.compile(CLOCK + r"\s*(?:<=|>=|<|>)\s*" + VAR + r"(?![\w(])")
REV = re.compile(VAR + r"\s*(?:<=|>=|<|>)\s*" + CLOCK)
# Left as they are, and why.  A line here that is fixed should leave the list.
KNOWN = {
    ("esp32_hub_eth/esp32_hub_eth.ino", "if (now >= _osc_jog_until[i]) {"):
        "the hub restarts itself weekly (MAINT_RESTART_HOURS), 1,000 h short of the wrap",
    ("shared/board_eth.h", "if (since_boot_ms < warn_after_ms) return;"):
        "a serial warning held back for the first 8 s of uptime",
    ("shared/board_eth.h", "if (next_ms && since_boot_ms < next_ms) return;"):
        "how often that serial warning repeats while the cable is out",
}
found, seen = [], set()
for p in sorted(FW.rglob("*")):
    if p.suffix not in (".ino", ".h", ".cpp") or not p.is_file():
        continue
    rel = p.relative_to(FW).as_posix()
    if "/host/" in "/" + rel or rel.split("/")[0] in ("espnow_bench", "elf 20260731"):
        continue
    for n, line in enumerate(code_of(p.read_text(errors="replace")).splitlines(), 1):
        if not (FWD.search(line) or REV.search(line)):
            continue
        key = (rel, line.strip())
        if key in KNOWN:
            seen.add(key)
        else:
            found.append(f"{rel}:{n}: {line.strip()}")
assert not found, "the clock is compared with a deadline — after the 49.7-day wrap it reads\n" \
                  "    wrong for weeks; use clock_window.h (or a signed difference):\n    " \
                  + "\n    ".join(found)
gone = [f"{k[0]}: {k[1]}" for k in KNOWN if k not in seen]
assert not gone, "a deadline listed as left alone is no longer there — drop it from KNOWN:\n    " \
                 + "\n    ".join(gone)
print("   none, but for these, left on purpose:")
for (rel, line), why in KNOWN.items():
    print(f"     {rel}: {line}\n       {why}")
print("   OK")

print("\nALL CHECKS PASSED")
