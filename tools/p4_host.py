"""Plays a test's script on the hub display's own code, on this computer.

firmware/esp32_display_p4/host builds the real hub_display.cpp and the real LVGL for the
Mac, with the board, the controller and the hub replaced by stand-ins and the clock a fake
one (render_main.cpp).  play() gives it a script to act out: a C++ function plan() made of
then(ms, [] { ... }) steps, each so long after the one before it, with CHECK(what must be
so, "what is wrong when it is not") in them.

Used by tools/test_display_config.py and tools/test_display_on_air.py.
"""
import os
import pathlib
import re
import shutil
import subprocess
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
RENDER = REPO / "firmware/esp32_display_p4/host/render.sh"

BEFORE = r'''
#include <functional>
#include <set>
static int           _fails = 0;
static std::set<int> _checked;                 // the CHECKs that were reached, by line
#define CHECK(cond, ...) do { _checked.insert(__LINE__); if (!(cond)) { _fails++;     \
    printf("FAIL t=%u ", (unsigned)_now_ms); printf(__VA_ARGS__); printf("\n"); } \
} while (0)

struct Act { uint32_t at; std::function<void()> fn; };
static std::vector<Act> _plan;
static size_t   _pi = 0;
static uint32_t _w  = 0;                       // where the plan is being written, ms
static void then(uint32_t after, std::function<void()> fn) { _w += after; _plan.push_back({ _w, fn }); }

static void        press(lv_obj_t *o) { lv_obj_send_event(o, LV_EVENT_CLICKED, nullptr); }
static const char *text(lv_obj_t *l)  { return l ? lv_label_get_text(l) : "(gone)"; }
static bool        reads(lv_obj_t *l, const char *s) { return strcmp(text(l), s) == 0; }
static bool        hidden(lv_obj_t *o) { return !o || lv_obj_has_flag(o, LV_OBJ_FLAG_HIDDEN); }
static int sent(uint8_t cmd, uint8_t mount = 0) {
    int n = 0;
    for (auto &c : _sent) n += c.cmd == cmd && (!mount || c.mount == mount);
    return n;
}
'''

AFTER = r'''
static void script() {
    if (_plan.empty()) plan();
    while (_pi < _plan.size() && _now_ms >= _plan[_pi].at) _plan[_pi++].fn();
    if (_pi == _plan.size()) {
        printf("PLAYED: %d checks, %d failed\n", (int)_checked.size(), _fails);
        fflush(stdout);
        longjmp(_done, 1);
    }
}
'''


def play(name: str, plan: str) -> int:
    """Plays it; raises AssertionError with what went wrong.  Returns how many checks."""
    assert shutil.which("c++") and shutil.which("cc"), "no C/C++ compiler"
    tmp = pathlib.Path(tempfile.mkdtemp())
    try:
        (tmp / f"{name}.inc").write_text(BEFORE + plan + AFTER)
        env = dict(os.environ, HOST_BIN=f"{name}_test",
                   HOST_CFLAGS=f'-I{tmp} -DHOST_SCRIPT="{name}.inc" -DSCRIPT_STEP_MS=10 '
                               '-g -fsanitize=address,undefined -fno-sanitize-recover=undefined')
        r = subprocess.run(["sh", str(RENDER), str(tmp)], env=env, capture_output=True,
                           text=True, timeout=1800)
        out = r.stdout + r.stderr
        assert r.returncode == 0, f"the harness failed ({r.returncode}):\n{out[-3000:]}"
        fails = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
        done = re.search(r"^PLAYED: (\d+) checks, (\d+) failed$", r.stdout, re.M)
        assert not fails, "\n".join(fails[:20])
        assert done, f"the script never finished:\n{out[-3000:]}"
        want = plan.count("CHECK(")
        assert int(done.group(1)) == want, f"{done.group(1)} of the script's {want} checks ran"
        return want
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
