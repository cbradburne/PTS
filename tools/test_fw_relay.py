#!/usr/bin/env python3
"""
New firmware for a mount's Teensy, through the round screen in front of it.

The app's own sender (pc_app/comms/fw_update.py), the round screen's part
(firmware/shared/fw_relay.h) and the Teensy's receiver (fw_update.h), with the air
between the first two and a wire of 115200 baud between the last, both of which lose
things.  The clock is simulated.

  1. a whole firmware: how long, nothing twice, and the wire is left free enough for an
     operator's commands
  2. over a bad link, a bad wire, and with a screen that is busy drawing
  3. who may: another password and an overheard BEGIN are stopped at the round screen
  4. the round screen's own update at the same time: neither end mixes the two up
  5. the restart: not between two legs of a run, and the Teensy's last word gets through
     although it writes its memory for seconds before it says it
  6. what the round screen shows, and what it forgets; and if it restarts in the middle
  7. after weeks of nothing, and across the 49.7-day wrap of the clock

Run directly, or via tools/run_tests.sh with the rest.
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
sys.path.insert(0, str(REPO / "tools"))
from comms import fw_update as fu                                     # noqa: E402
from comms.protocol import Cmd                                        # noqa: E402
from fw_sim import ARMED, PASSWORD, RESTARTS, STATE, Board, Link, RoundScreen, made  # noqa: E402

KEY    = fu.key_of(PASSWORD)
TEENSY = 6


def teensy(**kw):
    """No password: its round screen looks.  A piece of its memory is RAM, and quick."""
    b = Board(password=None, kind=TEENSY, mark="PTSFW1|teensyts3|", **kw)
    b.WRITE_MS = 2
    return b


def image(size, seed=1):
    return fu.FwImage.of(made(size, target="teensyts3-1", seed=seed), "teensyts3-1")


def sender(img, key=KEY, session=None):
    return fu.FwSend(img, key, session, fu.FOR_TEENSY)


def run(send, link, until, ms=0, limit_s=300, each=lambda ms: None):
    """Everybody, a millisecond at a time, until `until` holds.  Returns when."""
    sends = send if isinstance(send, list) else [send]
    end = ms + limit_s * 1000
    while ms < end:
        for s in sends:
            for cmd, payload in s.poll(ms / 1000):
                link.send(cmd, payload, ms)
        link.step(ms, lambda p: [s.on_state(p, ms / 1000) for s in sends])
        each(ms)
        if until():
            return ms
        ms += 1
    raise AssertionError(f"not there after {limit_s} s: " + ", ".join(
        f"{s.phase} {s.error!r} {s.fraction:.0%}" for s in sends))


def pieces(img):
    return sum(-(-min(4096, len(img.data) - i) // 228) for i in range(0, len(img.data), 4096))


print("1. a whole firmware:")
IMG = image(172_032)
r = RoundScreen(teensy()); link = Link(r); s = sender(IMG)
waits, down = [], []                         # frames on the wire at each moment, and all of them
def watch(ms):
    waits.append(len(r.wire))
    down.extend(w for w in r.wire if w[0] == ms)
ms = run(s, link, lambda: s.phase == fu.READY, each=watch)
busy = sum((len(p) + 9) * r.BYTE_MS for _, _, _, p in down) / ms
assert r.teensy.flash() == IMG.data and r.teensy.get(STATE) == fu.ST_READY
assert s.resent == 0 and r.missed == 0, (s.resent, r.missed)
assert [p for c, p in link.sent if c == Cmd.FW_DATA] == \
    [bytes([1]) + p[1:] for _, _, c, p in down if c == Cmd.FW_DATA], "not passed on in the order they came"
assert max(waits) == 1, "two pieces on the wire at once: a STOP would wait for both"
assert busy < 0.70, f"the wire is busy {busy:.0%} of the time"
assert ms < 45_000, f"{ms / 1000:.0f} s"
assert r.teensy.get(ARMED) == 0
print(f"   {len(IMG.data)} bytes in {ms / 1000:.0f} s, nothing twice, the wire {busy:.0%} busy   OK")


print("\n2. over bad ones:")
SMALL = image(60_000, seed=2)
for air, wire, turn, seed in [(0.0, 0.05, 1, 1), (0.1, 0.02, 1, 2), (0.2, 0.2, 1, 3), (0.02, 0.0, 45, 4), (0.1, 0.05, 20, 5)]:
    r = RoundScreen(teensy(), loss=wire, seed=seed); r.turn = turn
    link = Link(r, air, seed=seed); s = sender(SMALL)
    ms = run(s, link, lambda: s.phase == fu.READY)
    assert r.teensy.flash() == SMALL.data
    n = sum(1 for c, _ in link.sent if c == Cmd.FW_DATA)
    assert n <= pieces(SMALL) / ((1 - air) * (1 - wire)) ** 2 * 1.2 + 5, (air, wire, turn, n, pieces(SMALL))
    print(f"   {air:.0%} lost in the air, {wire:.0%} on the wire, a turn of {turn} ms: "
          f"{ms / 1000:.0f} s, {n / pieces(SMALL):.2f} times the pieces   OK")


print("\n3. who may:")
r = RoundScreen(teensy()); link = Link(r); s = sender(SMALL, fu.key_of("another one"))
reached = []
run(s, link, lambda: s.phase == fu.FAILED, limit_s=5, each=lambda ms: reached.extend(w[2:] for w in r.wire if w[0] == ms))
assert s.why == fu.WHY_KEY and s.error == fu.WHY_TEXT[fu.WHY_KEY], s.error
assert reached and all(p[0] == fu.OP_ASK for _, p in reached), "it reached the Teensy, which cannot tell"
assert r.teensy.get(STATE) == fu.ST_IDLE
# The same, signed for the round screen itself: not good for the Teensy.
r = RoundScreen(teensy()); link = Link(r); s = sender(SMALL)
run(s, link, lambda: s.phase == fu.BEGINNING)
mine = fu.FwSend(SMALL, KEY, s.session); wrong = bytearray(mine._make_begin(bytes(8))); wrong[1] = 1
s._begin = bytes(wrong)
run(s, link, lambda: s.phase == fu.FAILED, limit_s=5); assert s.why == fu.WHY_KEY
# Overheard, and played again later.
r = RoundScreen(teensy()); link = Link(r); s = sender(SMALL)
ms = run(s, link, lambda: s.phase == fu.READY)
begin = next(p for c, p in link.sent if c == Cmd.FW_CTRL and p[0] == fu.OP_BEGIN)
for later, played in ((10, begin[:2] + b"\x77\x77" + begin[4:]), (11_000, begin)):
    r.step(ms + later - 5); r.said.clear()
    r.arrive(Cmd.FW_CTRL, played); r.step(ms + later)
    assert r.said and r.said[-1][0] == 1 and r.said[-1][4] == fu.WHY_KEY, r.said
    assert r.teensy.get(STATE) == fu.ST_READY and r.teensy.flash() == SMALL.data
# Its answer is lost, and it comes again: that is no other one.
r = RoundScreen(teensy()); link = Link(r); s = sender(SMALL)
ms = run(s, link, lambda: r.teensy.get(STATE) == fu.ST_TAKING)
link.up.clear(); r.said.clear(); r._up.clear(); r.teensy.said.clear()
ms = run(s, link, lambda: s.phase == fu.READY, ms=ms)
assert sum(1 for c, p in link.sent if c == Cmd.FW_CTRL and p[0] == fu.OP_BEGIN) == 2 and r.teensy.flash() == SMALL.data
tiny = image(9_000, seed=3); r = RoundScreen(teensy()); link = Link(r); s = sender(tiny)
ms = run(s, link, lambda: s.phase == fu.READY)            # and once more, late, when all of it is there
r.arrive(Cmd.FW_CTRL, next(p for c, p in link.sent if p[0] == fu.OP_BEGIN and c == Cmd.FW_CTRL))
for k in range(200): r.step(ms + k)
assert ms < 9_000 and r.teensy.get(STATE) == fu.ST_READY and r.teensy.flash() == tiny.data
print("   another password, one for the round screen, an old one: stopped there;\n"
      "   the same one again because its answer was lost: goes on   OK")


print("\n4. both boards of a mount at once:")
own = Board(); r = RoundScreen(teensy(), own=own); link = Link(r, 0.03, seed=8)
OWN = fu.FwImage.of(made(60_000, seed=5), "amoled")
one, two = fu.FwSend(OWN, KEY, 0x4242), sender(SMALL, session=0x4242)          # the worst: one session
run([one, two], link, lambda: one.phase == two.phase == fu.READY)
assert own.flash() == OWN.data and r.teensy.flash() == SMALL.data
assert {p[1] for c, p in link.sent if c == Cmd.FW_CTRL} == {0, 1}
b = Board(); b.take(Cmd.FW_CTRL, bytes([fu.OP_ASK, 1, 0, 1]), 5)               # one that cannot pass it on
s = sender(SMALL); s.on_state(b.said[0], 0.0)
assert s.phase == fu.FAILED and s.error == fu.WHY_TEXT[fu.WHY_NO_TARGET], (s.phase, s.error)
print("   each got its own; a round screen that cannot pass it on says so   OK")


print("\n5. the restart:")
r = RoundScreen(teensy()); r.teensy.ARM_MS = 2500; link = Link(r, 0.05, seed=4); s = sender(SMALL)
ms = run(s, link, lambda: s.phase == fu.READY)
r.not_go(fu.WHY_MOVING); s.go(ms / 1000)
seen = []
ms = run(s, link, lambda: len(seen) > 6000, ms=ms, each=lambda k: seen.append(s.why))
assert s.phase == fu.READY and s.why == fu.WHY_MOVING and set(seen[1500:]) == {fu.WHY_MOVING}, (s.phase, set(seen))
assert r.teensy.get(ARMED) == 0, "the Teensy restarted between two legs of a run"
r.not_go(0); done = {}
def note(k):
    if s.phase == fu.GOING: done.setdefault("told", k)
    if r.teensy.get(RESTARTS): done.setdefault("gone", k)
start = ms
ms = run(s, link, lambda: len(done) == 2, ms=ms, limit_s=10, each=note)
assert r.teensy.get(ARMED) == 1, f"it wrote its memory {r.teensy.get(ARMED)} times"
assert 2500 < done["told"] - start < 4300 and done["gone"] - start > 2700, done
assert r.deaf >= 1, "this did not try a GO that comes while the Teensy hears nothing"
assert r.get(2) == 1, "it would restart itself while the Teensy is about to"
print(f"   not in a run; told {(done['told'] - start) / 1000:.1f} s after GO, gone after "
      f"{(done['gone'] - start) / 1000:.1f}   OK")


print("\n6. what it shows, and forgets:")
r = RoundScreen(teensy()); link = Link(r); s = sender(IMG)
assert (r.get(0), r.get(2)) == (0, 0)
shown = []
ms = run(s, link, lambda: s.fraction > 0.5, each=lambda k: shown.append((r.get(0), r.get(1))))
percents = [p for st, p in shown if st == fu.ST_TAKING]
assert percents == sorted(percents) and percents[0] == 0 and 48 <= percents[-1] <= 55, percents[-1]
assert r.get(2) == 1
link.cut = True
gone = next((k for k in range(ms, ms + 20_000) if (r.step(k), r.get(0))[1] == 0), None)
assert gone, "it shows for ever what the Teensy said once"
assert 4900 < gone - ms < 5300 and r.get(2) == 0, f"after {gone - ms} ms of nothing"
link.cut = False
# It restarts in the middle: the Teensy has not, and the app goes on.
again = RoundScreen(r.teensy); link.b = again; link.down.clear(); link.up.clear()
first = []
ms = run(s, link, lambda: s.phase in (fu.READY, fu.FAILED), ms=gone + 10,
         each=lambda k: first.append(again.get(1)) if again.get(0) == fu.ST_TAKING else None)
assert s.phase == fu.READY and r.teensy.flash() == IMG.data, (s.phase, s.error)
assert set(first) == {-1}, f"it shows a percentage it cannot know: {set(first)}"
assert again.get(1) == 100
print("   its percentage; nothing after five seconds of nothing; and it goes on after a restart   OK")


print("\n7. weeks later:")
for t0 in (2**32 - 9_000, 2**32 - 300):
    r = RoundScreen(teensy(t0=t0), t0=t0); link = Link(r); s = sender(SMALL)
    run(s, link, lambda: s.phase == fu.READY, limit_s=60)
    assert r.teensy.flash() == SMALL.data
for idle in (2**31 + 5_000, 2**32 - 30_000, 2**32 - 2_000, 2**32 + 700):
    r = RoundScreen(teensy()); link = Link(r); s = sender(SMALL)
    ms = run(s, link, lambda: s.phase == fu.READY)
    for k in range(0, 12_000, 10): r.step(ms + k)             # the loop goes on, and time with it
    ms += 12_000
    r.t0 = (r.t0 + idle) & 0xFFFFFFFF; r.teensy.t0 = (r.teensy.t0 + idle) & 0xFFFFFFFF
    r.step(ms)
    assert (r.get(0), r.get(2)) == (0, 0), f"after {idle} ms it shows an update again"
    s = sender(SMALL, session=77); t = run(s, link, lambda: s.phase == fu.READY, ms=ms + 1, limit_s=30)
    assert r.teensy.flash() == SMALL.data
print("   nothing stands in the way of the next one   OK")

print("\nALL CHECKS PASSED")
