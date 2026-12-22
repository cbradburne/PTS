"""A subject switch's timing is forgotten once nothing reads it, before it can age into the clock wrap.

After a switch, _la_blend_start_ms and _la_blend_ms stayed set for as long as
that subject stayed selected — on a mount left on, weeks. Their readers take an
unsigned age or a signed difference from the blend's end, and both go wrong as
the stamps age:

  - 24.8 days after the end, (int32_t)(now - end) turns negative. The speed cap
    reads "still blending" and goes back to the switch's own cap; a look-at
    move's aim-finish clock is moved to the blend's end and never runs out.
  - 49.7 days after the start, the unsigned age wraps to zero, the phase starts
    again from 0, and the aim swings back towards the subject before and blends
    over once more.

MountMotion::_laRetireOldBlend(), called at the top of every update(), sets
_la_blend_ms = 0 LOOK_AT_BLEND_RETIRE_MS after the blend's end. By then every
reader already says "over", so forgetting it changes nothing that happens.

This file compiles the REAL code of every reader — _laBlendActive(),
_laBlendPhase(), _laRunOn(), the aim-finish wait in _updateLookAt() and the switch's
speed cap in _driveTowardTarget() — and the retirement itself, lifted out of
MountMotion.cpp, against a fake clock. One copy keeps the blend as the old code
did and one forgets it as update() now does:

  1. the blend is kept while anything still uses it
  2. it is forgotten once nothing does
  3. forgetting it changes nothing any reader says
  4. and the readers stay right weeks on, where the old code's go wrong
  5. the wiring: update() calls it, it touches only _la_blend_ms, and no reader
     of the stamp has been added that this file does not run

Run directly, or via tools/run_tests.sh with the rest.
"""
import pathlib, re, subprocess, tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
CPP  = (REPO / "firmware/teensy41_mount/MountMotion.cpp").read_text()
HDR  = (REPO / "firmware/teensy41_mount/MountMotion.h").read_text()
DAY  = 86_400_000
U32  = 0xFFFFFFFF


def fn_body(sig: str) -> str:
    a = CPP.index(sig)
    b = CPP.index("{", a) + 1
    return CPP[b:CPP.index("\n}\n", b)]


def braced_from(start_text: str) -> str:
    a = CPP.index(start_text)
    depth = 0
    for j in range(CPP.index("{", a), len(CPP)):
        depth += {"{": 1, "}": -1}.get(CPP[j], 0)
        if depth == 0:
            return CPP[a:j + 1]
    raise AssertionError(f"no closing brace after {start_text!r}")


def define_text(name: str) -> str:
    m = re.search(rf"^#define {name}\b(?:.*\\\n)*.*$", HDR, re.M)
    assert m, f"{name} is not #defined in MountMotion.h"
    return m.group(0)


# The aim-finish wait, as _updateLookAt() has it.
a = CPP.index("uint32_t clock_from = _la_sl_arrived_ms;")
WAIT = CPP[a:CPP.index(";", CPP.index("bool waited_long_enough", a)) + 1]
# The switch's speed cap, as _driveTowardTarget() has it.
CAP = braced_from("if (_la_blend_ms != 0 && _la_blend_brake > 0.0f) {")
BRAKE = float(re.search(r"constexpr float LOOK_AT_BRAKE_FACTOR\s*=\s*([\d.]+)f;", CPP).group(1))

HARNESS = f"""
#include <cstdint>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <initializer_list>
#include "clock_age.h"
static uint32_t g_now;
static uint32_t millis() {{ return g_now; }}
{define_text("LOOK_AT_SLEW_SETTLE_MS")}
{define_text("LOOK_AT_AIM_FINISH_MAX_MS")}
{define_text("LOOK_AT_BLEND_RETIRE_MS")}

struct LookAt {{
    uint32_t _la_blend_start_ms = 0;
    uint32_t _la_blend_ms       = 0;
    float    _la_blend_brake    = 0.0f;
    float    _la_blend_accel    = 0.0f;   // no reader here; declared so a retirement that
                                         // touched it compiles, and section 5 says why it must not
    uint32_t _la_sl_arrived_ms  = 0;
    uint32_t _la_run_on_ms      = 0;
    uint32_t _la_blend_wait_ms  = 0;
    bool  _laBlendActive() const {{
        {fn_body("bool MountMotion::_laBlendActive() const {")}
    }}
    float _laBlendPhase() const {{
        {fn_body("float MountMotion::_laBlendPhase() const {")}
    }}
    float _laRunOn(float e) const {{
        {fn_body("float MountMotion::_laRunOn(float e) const {")}
    }}
    float run_on() const {{                       // as _laAimNow() asks
        const float e = _laBlendPhase();
        return e >= 1.0f ? 0.0f : _laRunOn(e);
    }}
    void  _laRetireOldBlend(uint32_t now) {{
        {fn_body("void MountMotion::_laRetireOldBlend(uint32_t now) {")}
    }}
    bool waited(uint32_t now) {{
        {WAIT}
        return waited_long_enough;
    }}
    float brake(float fixed_brake) {{
        constexpr float LOOK_AT_BRAKE_FACTOR = {BRAKE}f;
        float effective_brake = fixed_brake;
        {CAP}
        return effective_brake;
    }}
}};

int main() {{
    LookAt K, F;              // K keeps every blend, as before; F is forgotten as update() forgets it
    char cmd[16];
    while (scanf("%15s", cmd) == 1) {{
        if (!strcmp(cmd, "consts")) {{
            printf("consts retire=%lu settle=%lu aim=%lu\\n", (unsigned long)LOOK_AT_BLEND_RETIRE_MS,
                   (unsigned long)LOOK_AT_SLEW_SETTLE_MS, (unsigned long)LOOK_AT_AIM_FINISH_MAX_MS);
        }} else if (!strcmp(cmd, "switch")) {{
            unsigned s, b; float br;
            if (scanf("%u %u %f", &s, &b, &br) != 3) return 1;
            for (LookAt* m : {{&K, &F}}) {{ m->_la_blend_start_ms = s; m->_la_blend_ms = b; m->_la_run_on_ms = m->_la_blend_wait_ms = b / 3; m->_la_blend_brake = br; }}
        }} else if (!strcmp(cmd, "retire")) {{
            unsigned n;
            if (scanf("%u", &n) != 1) return 1;
            F._laRetireOldBlend(n);
            printf("ms %u\\n", F._la_blend_ms);
        }} else if (!strcmp(cmd, "at")) {{
            unsigned t, a1, a2, a3; float fixed;
            if (scanf("%u %u %u %u %f", &t, &a1, &a2, &a3, &fixed) != 5) return 1;
            g_now = t;
            F._laRetireOldBlend(t);                    // update() runs it every pass
            for (LookAt* m : {{&K, &F}}) {{
                unsigned arr[3] = {{a1, a2, a3}}, w[3];
                for (int i = 0; i < 3; i++) {{ m->_la_sl_arrived_ms = arr[i]; w[i] = m->waited(t); }}
                printf("%s active=%d phase=%.6f on=%.6f brake=%.6f w13=%u w5=%u wpre=%u ms=%u\\n",
                       m == &K ? "K" : "F", (int)m->_laBlendActive(), m->_laBlendPhase(), m->run_on(),
                       m->brake(fixed), w[0], w[1], w[2], m->_la_blend_ms);
            }}
        }}
    }}
    return 0;
}}
"""

tmp = pathlib.Path(tempfile.mkdtemp(prefix="blendretire-"))
(tmp / "h.cpp").write_text(HARNESS)
cc = subprocess.run(["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
                     f"-I{REPO / 'firmware/shared'}", "-o", str(tmp / "h"), str(tmp / "h.cpp")],
                    capture_output=True, text=True)
assert cc.returncode == 0, f"the readers lifted from MountMotion.cpp do not compile:\n{cc.stderr}"


def session(lines):
    out = subprocess.run([str(tmp / "h")], input="\n".join(lines) + "\n",
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, f"the harness failed:\n{out.stderr}"
    return out.stdout.splitlines()


def fields(line):
    who, *kv = line.split()
    return who, {k: float(v) for k, v in (p.split("=") for p in kv)}


consts = dict(p.split("=") for p in session(["consts"])[0].split()[1:])
R, SETTLE, AIM = (int(consts[k]) for k in ("retire", "settle", "aim"))

# A 3 s switch 83 minutes after boot, with a cap above the fixed one so the
# two can be told apart.
S, B, CAP_SW = 5_000_000, 3000, 0.6
E = S + B
assert CAP_SW > BRAKE


def at(t):
    t &= U32
    return f"at {t} {(t - 13000) & U32} {(t - 5000) & U32} {(E - 2000) & U32} {BRAKE}"


def readers(t):
    """K's and F's answers at time t, in a fresh session where F retires as update() would."""
    out = session([f"switch {S} {B} {CAP_SW}", at(t)])
    return dict(fields(l) for l in out)


def ok(text):
    print(f"   {text:<62}OK")


print("1. kept while anything still uses it:")
for label, t in (("as it starts", S), ("halfway", S + B // 2), ("as it ends", E),
                 ("when the cap is fully handed back", E + SETTLE),
                 ("1 ms before it may go", E + R - 1)):
    out = session([f"switch {S} {B} {CAP_SW}", f"retire {t}"])
    assert out == [f"ms {B}"], f"the blend was forgotten {label}, while a reader still uses it"
    ok(f"kept {label}")
out = session([f"switch {S} {B} {CAP_SW}", f"retire {S - 100}"])
assert out == [f"ms {B}"], \
    "a switch made after this pass read its clock was forgotten at once (a raw age wraps)"
ok("kept when the switch is newer than the pass's clock")

print("\n2. forgotten once nothing does:")
assert R >= SETTLE and R >= AIM, f"LOOK_AT_BLEND_RETIRE_MS {R} is shorter than a reader's own wait"
out = session([f"switch {S} {B} {CAP_SW}", f"retire {E + R}"])
assert out == ["ms 0"], f"the blend is not forgotten {R} ms after its end"
ok(f"forgotten {R / 1000:g} s after its end")

print("\n3. forgetting it changes nothing any reader says:")
grid = list(range(E - 1000, E + R + 3001, 250))
far_but_safe = [E + R + 3_600_000, E + DAY, E + 24 * DAY]
lines = [f"switch {S} {B} {CAP_SW}"] + [at(t) for t in grid + far_but_safe]
out = session(lines)
pairs = [dict((fields(out[i]), fields(out[i + 1]))) for i in range(0, len(out), 2)]
for t, pair in zip(grid + far_but_safe, pairs):
    k, f = pair["K"], pair["F"]
    for reader in ("active", "phase", "on", "brake", "w13", "w5", "wpre"):
        assert k[reader] == f[reader], \
            f"forgetting the blend changed what {reader} says {t - E} ms after its end " \
            f"({k[reader]} kept, {f[reader]} forgotten)"
ok(f"all seven answers identical at {len(grid)} times around it")
ok("and an hour, a day and 24 days on")

print("\n4. weeks on, where the old code's readers go wrong:")
for label, t in (("25 days after the switch", E + 25 * DAY), ("30 days after", E + 30 * DAY),
                 ("49.7 days after (the age wraps)", S + 2**32 + 500), ("60 days after", E + 60 * DAY)):
    out = session([f"switch {S} {B} {CAP_SW}", at(E + R), at(t)])
    f = fields(out[3])[1]
    assert f["active"] == 0 and f["phase"] == 1.0 and f["on"] == 0, f"{label}: the blend runs again"
    assert abs(f["brake"] - BRAKE) < 1e-6, f"{label}: the speed cap is not the fixed one"
    assert f["w13"] == 1 and f["w5"] == 0, f"{label}: the aim-finish clock is wrong"
    ok(f"{label}: right")
old25 = readers(E + 25 * DAY)["K"]
assert abs(old25["brake"] - CAP_SW) < 1e-6 and old25["w13"] == 0, \
    "the old code no longer goes wrong 25 days on, so section 4 is not testing the wrap"
ok("(the old code, 25 days on: the switch's cap, no time-out)")
old49 = readers(S + 2**32 + 500)["K"]
assert old49["phase"] < 1.0 and old49["active"] == 1 and old49["on"] > 0, \
    "the old code no longer restarts the blend at 49.7 days, so section 4 is not testing it"
ok(f"(the old code, 49.7 days on: the blend restarts, phase {old49['phase']:.2f})")

print("\n5. the wiring:")
upd = CPP[CPP.index("void MountMotion::update() {"):]
upd = upd[:upd.index("\n}\n")]
assert "_laRetireOldBlend(millis());" in upd, "update() does not forget old blends"
ok("update() forgets old blends, every pass")
retire = fn_body("void MountMotion::_laRetireOldBlend(uint32_t now) {")
assigned = set(re.findall(r"\b(_la_\w+)\s*=(?!=)", retire))
assert assigned == {"_la_blend_ms"}, \
    f"the retirement changes {sorted(assigned)}, not just _la_blend_ms: that is no longer behaviour-free"
ok("it changes _la_blend_ms and nothing else")
code = re.sub(r"//[^\n]*", "", CPP)
readers_of_start = len(re.findall(r"\b_la_blend_start_ms\b(?!\s*=[^=])", code))
assert readers_of_start == 6, \
    f"_la_blend_start_ms is read in {readers_of_start} places, not the 6 this file runs: check that the " \
    "new one reads right once the blend is forgotten, then add it here"
ok("every reader of the switch's start is one this file runs")
aim = fn_body("void MountMotion::_laAimNow(")
assert aim.count("_laRunOn(e)") == 1 and len(re.findall(r"\b_laRunOn\(", code)) == 2 and \
       aim.index("if (e >= 1.0f) {") < aim.index("return;") < aim.index("_laRunOn(e)"), \
    "the speed that runs out over a switch is asked for once the switch is over"
ok("the run-on is asked for during a switch only")

print("\nALL CHECKS PASSED")
