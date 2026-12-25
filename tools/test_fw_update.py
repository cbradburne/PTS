#!/usr/bin/env python3
"""
A board's new firmware over a link that loses things: all of it, or nothing changes.

The receiver every board runs (firmware/shared/fw_update.h), compiled here, against
the app's own sender (pc_app/comms/fw_update.py), with a link between them that
loses, delays and damages, and a board that is busy while it writes its flash.  The
clock is simulated, so an update of a minute takes a second.

  1. the fingerprints and the key, against Python's own
  2. both ends mean the same by every number
  3. a whole round screen's firmware, over a clean link: how long, and nothing twice
  4. over a bad one: every byte still right, only what was lost sent again
  5. refused before the flash is touched: another board's, too big, another password,
     somebody at its screen, another app, and an overheard BEGIN played again
  6. damage, a flash that will not take it, a file without its mark: never READY
  7. the link lost in the middle: forgotten after a minute, and it can begin again
  8. the restart: only when told, never while it moves, and its last word gets out, also
     from a board that takes seconds to write it first
  9. on trial: kept when the app has heard it or after a minute in touch, back to the
     old one otherwise, but not in the middle of a move
 10. the same across the 49.7-day wrap of the clock
 11. the file: what it is, and what it is not

Run directly, or via tools/run_tests.sh with the rest.
"""
import ctypes
import hashlib
import hmac
import os
import random
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
sys.path.insert(0, str(REPO / "tools"))
from comms import fw_update as fu                                     # noqa: E402
from comms.protocol import Cmd                                        # noqa: E402
from fw_sim import (AMOLED, ARMED, BACK, BAD_ARM, BAD_IMAGE, BAD_WRITE, C, DROPS, KEPT, NOT_BEGIN, NOT_GO,  # noqa: E402
                    PASSWORD, PERCENT, REFUSE_BEGIN, RESTARTS, SIZE, SPACE, STATE, TMP, WRITES,
                    Board, Link, made, sealed)

HEADER = (REPO / "firmware/shared/fw_update.h").read_text(encoding="utf-8")

KEY = fu.key_of(PASSWORD)


def run(send, link, until, ms=0, limit_s=600):
    """Both ends, a millisecond at a time, until `until` holds.  Returns when."""
    end = ms + limit_s * 1000
    while ms < end:
        for cmd, payload in send.poll(ms / 1000):
            link.send(cmd, payload, ms)
        under_way = sum(1 for p in send._sent if not send._held >> p & 1)
        assert under_way <= fu.FwSend.WINDOW, f"{under_way} pieces under way at once"
        link.step(ms, lambda s: send.on_state(s, ms / 1000))
        if until():
            return ms
        ms += 1
    raise AssertionError(f"not there after {limit_s} s: {send.phase} {send.error!r} "
                         f"{send.fraction:.0%}, the board at {link.b.get(STATE)}")


print("1. the fingerprints and the key:")
rng = random.Random(7)
out = (ctypes.c_uint8 * 32)()
for n in [0, 1, 55, 56, 57, 63, 64, 65, 119, 120, 1000, 4096, 100_000]:
    d = rng.randbytes(n)
    for step in (1, 63, 64, 4096):
        if n > 5000 and step == 1: continue
        C.sha(d, n, step, out)
        assert bytes(out) == hashlib.sha256(d).digest(), (n, step)
for kn in (0, 8, 32, 64):
    k, d = rng.randbytes(kn), rng.randbytes(47)
    C.mac(k, kn, d, len(d), out)
    assert bytes(out) == hmac.new(k, d, hashlib.sha256).digest(), kn
for pw, rounds in [("changeme123", 4096), ("a much longer password than anybody types", 3), ("x" * 63, 1)]:
    C.key(pw.encode(), fu.KEY_SALT, rounds, out)
    assert bytes(out) == hashlib.pbkdf2_hmac("sha256", pw.encode(), fu.KEY_SALT, rounds), pw
print("   SHA-256, HMAC, PBKDF2, as Python has them   OK")


print("\n2. both ends mean the same:")
defs = {k: int(v.rstrip("UL"), 0) for k, v in
        re.findall(r"^#define (FW_\w+)\s+(\d+(?:UL)?)\b", HEADER, re.M)}
for prefix, ours in (("FW_OP_", "OP_"), ("FW_ST_", "ST_"), ("FW_WHY_", "WHY_")):
    theirs = {k[len(prefix):]: v for k, v in defs.items() if k.startswith(prefix)}
    mine   = {k[len(ours):]: v for k, v in vars(fu).items() if k.startswith(ours) and isinstance(v, int)}
    assert theirs == mine and theirs, (prefix, theirs, mine)
assert set(fu.WHY_TEXT) == {v for k, v in defs.items() if k.startswith("FW_WHY_") and v}, "a reason without words"
assert (defs["FW_PIECE"], defs["FW_BLOCK"], defs["FW_STATE_LEN"], defs["FW_NUMBER_LEN"],
        defs["FW_TAG_LEN"], defs["FW_KEY_ROUNDS"]) == \
       (fu.PIECE, fu.BLOCK, fu.STATE_LEN, fu.NUMBER_LEN, fu.TAG_LEN, fu.KEY_ROUNDS)
assert f'"{fu.KEY_SALT.decode()}"' in HEADER
assert (defs["FW_TARGET_SELF"], defs["FW_TARGET_TEENSY"]) == (fu.FOR_ITSELF, fu.FOR_TEENSY)
places = (REPO / "firmware/shared/fw_places.h").read_text(encoding="utf-8")
assert int(re.search(r"#define FW_PLACE_SIZE +(0x[0-9A-F]+)UL", places)[1], 16) == fu.TEENSY_PLACE and \
    "#define FW_PLACE_AT(n)   (0x60000000UL + " in places, "the app looks for a Teensy's firmware in another place"
for mine, theirs in ((0, 1), (1, 0)):                    # a mount's two boards have one address
    s = fu.FwSend(fu.FwImage.of(made(5000), "amoled"), b"k" * 32, 7, target=mine)
    s.poll(0.0)
    s.on_state(bytes([theirs]) + bytes(19), 0.1); assert s.phase == fu.ASKING, "it listens to the other board"
    s.on_state(bytes([mine]) + bytes(19), 0.2);   assert s.phase != fu.ASKING
print("   ops, states, reasons, targets, sizes, places, salt and rounds   OK")


print("\n3. a round screen's firmware, over a clean link:")
IMG = fu.FwImage.of(made(1_692_480), "amoled")
b = Board(); link = Link(b); s = fu.FwSend(IMG, KEY, 0x1234)
seen = []
def ready():
    if not seen or seen[-1] != b.get(PERCENT): seen.append(b.get(PERCENT))
    return s.phase == fu.READY
ms = run(s, link, ready, limit_s=300)
assert b.flash() == IMG.data and b.get(STATE) == fu.ST_READY
assert s.resent == 0 and b.missed == 0 and link.lost == 0, (s.resent, b.missed)
assert not any(c == Cmd.FW_CTRL and p[0] == fu.OP_POLL for c, p in link.sent), \
    "it asked how things stand while they went well"
pieces = [p for c, p in link.sent if c == Cmd.FW_DATA]
assert len(pieces) == sum(-(-min(4096, len(IMG.data) - i) // 228) for i in range(0, len(IMG.data), 4096))
assert seen == sorted(seen) and seen[0] == 0 and seen[-1] == 100, "its own screen's percentage jumps about"
assert b.get(ARMED) == b.get(RESTARTS) == 0, "something changed before GO"
assert 20_000 < ms < 90_000, f"{ms / 1000:.0f} s"
FULL_S = ms / 1000
print(f"   {len(IMG.data)} bytes in {FULL_S:.0f} s, nothing sent twice, nothing changed yet   OK")


print("\n4. over a bad link:")
SMALL = fu.FwImage.of(made(150_000, seed=2), "amoled")
for loss, frame, delay, seed in [(0.02, 3, 4, 1), (0.10, 3, 4, 2), (0.30, 3, 4, 3), (0.10, 3, 60, 4),
                                 (0.05, 12, 2, 5), (0.45, 3, 10, 6)]:
    b = Board(); link = Link(b, loss, frame, delay, seed); s = fu.FwSend(SMALL, KEY)
    ms = run(s, link, lambda: s.phase == fu.READY, limit_s=240)
    assert b.flash() == SMALL.data, f"{loss:.0%} lost: it arrived wrong"
    n = sum(1 for c, _ in link.sent if c == Cmd.FW_DATA)
    whole = sum(-(-min(4096, len(SMALL.data) - i) // 228) for i in range(0, len(SMALL.data), 4096))
    # Each piece has to go 1/(1-loss) times on average; a STATE lost costs a few more.
    assert n <= whole / (1 - loss) ** 2 * 1.15 + 5, f"{loss:.0%} lost, but {n} sent for {whole}"
    print(f"   {loss:.0%} lost, {delay} ms away: {ms / 1000:.1f} s, {n / whole:.2f} times the pieces   OK")


print("\n5. refused before the flash is touched:")
def refused(why, board=None, image=SMALL, key=KEY, before=None):
    b = board or Board(); link = Link(b); s = fu.FwSend(image, key)
    if before: before(b)
    run(s, link, lambda: s.phase == fu.FAILED, limit_s=30)
    assert s.why == why and s.error == fu.WHY_TEXT[why], (s.why, s.error)
    assert b.get(WRITES) == 0 and b.get(STATE) == fu.ST_IDLE and b.get(SIZE) == 0, "the flash was touched"
refused(fu.WHY_KEY, key=fu.key_of("another one"))
refused(fu.WHY_SIZE, before=lambda b: b.set(SPACE, 100_000))
refused(fu.WHY_SIZE, before=lambda b: b.set(SPACE, 0))
refused(fu.WHY_NOT_NOW, before=lambda b: b.set(NOT_BEGIN, fu.WHY_NOT_NOW))
refused(fu.WHY_FLASH, before=lambda b: b.set(REFUSE_BEGIN, 1))
# Another board's firmware: the app notices; and if the app did not, the board would.
b = Board(kind=3, mark="PTSFW1|sat|"); link = Link(b); s = fu.FwSend(SMALL, KEY)
run(s, link, lambda: s.phase == fu.FAILED, limit_s=5)
assert s.error == fu.WHY_TEXT[fu.WHY_KIND] and not any(p[0] == fu.OP_BEGIN for c, p in link.sent)
b.take(Cmd.FW_CTRL, bytes([fu.OP_ASK, 0, 0, 1]), 100); number = b.said.pop()[12:20]
b.take(Cmd.FW_CTRL, s._make_begin(number), 100)
assert b.said.pop()[4] == fu.WHY_KIND and b.get(STATE) == fu.ST_IDLE
# Overheard, and played again: the number it was signed with is used up.
b = Board(); link = Link(b); s = fu.FwSend(SMALL, KEY)
run(s, link, lambda: s.phase == fu.READY)
begin = next(p for c, p in link.sent if c == Cmd.FW_CTRL and p[0] == fu.OP_BEGIN)
again = begin[:2] + b"\x77\x77" + begin[4:]
b.take(Cmd.FW_CTRL, again, 10**6)
assert b.said.pop()[4] == fu.WHY_KEY and b.get(STATE) == fu.ST_READY, "an old BEGIN was taken again"
# Every byte of what is signed counts.
for i in [4, 5, 8, 11, 42, 43, 58]:
    b = Board()
    b.take(Cmd.FW_CTRL, bytes([fu.OP_ASK, 0, 0, 1]), 0); number = b.said.pop()[12:20]
    p = bytearray(s._make_begin(number)); p[i] ^= 1
    b.take(Cmd.FW_CTRL, bytes(p), 1)
    assert b.get(STATE) == fu.ST_IDLE, f"byte {i} of BEGIN changed, and it was taken"
# A Teensy has no password: its round screen has looked.  All the rest it looks at itself.
b = Board(password=None); s = fu.FwSend(SMALL, fu.key_of("whatever")); run(s, Link(b), lambda: s.phase == fu.READY)
assert b.flash() == SMALL.data
refused(fu.WHY_SIZE, board=Board(password=None), before=lambda b: b.set(SPACE, 100_000))
# Two apps: the second is told, and may take over once the first has gone quiet.
b = Board(); link = Link(b); one = fu.FwSend(SMALL, KEY, 1)
ms = run(one, link, lambda: one.fraction > 0.3)
two = fu.FwSend(SMALL, KEY, 2); l2 = Link(b)
b.q.clear(); link.down.clear(); b.said.clear()
t = run(two, l2, lambda: two.phase == fu.FAILED, ms=ms + 200)
assert two.error == fu.WHY_TEXT[fu.WHY_BUSY], two.error
three = fu.FwSend(SMALL, KEY, 3)
run(three, Link(b), lambda: three.phase == fu.READY, ms=ms + 6000)
assert b.flash() == SMALL.data
print("   password, size, kind, screen in use, another app, a replay, any byte changed   OK")


print("\n6. damaged on the way, or a flash that will not take it:")
def spoiled(why, spoil=None, image=SMALL, before=None):
    b = Board(); link = Link(b, spoil=spoil); s = fu.FwSend(image, KEY)
    if before: before(b)
    run(s, link, lambda: s.phase in (fu.FAILED, fu.READY), limit_s=60)
    assert s.phase == fu.FAILED and s.error == fu.WHY_TEXT[why], (s.phase, s.error)
    assert b.get(STATE) == fu.ST_IDLE and b.get(ARMED) == 0 and b.get(DROPS) >= 1
    s2 = fu.FwSend(SMALL, KEY)                          # and the next try is a clean one
    b.set(BAD_WRITE, -1); b.set(BAD_IMAGE, 0)
    run(s2, Link(b), lambda: s2.phase == fu.READY, ms=10**6)
    assert b.flash() == SMALL.data
hit = []
def one_bit(cmd, p):
    if cmd == Cmd.FW_DATA and p[3:6] == b"\0\x05\x07" and not hit:
        hit.append(1); return p[:50] + bytes([p[50] ^ 4]) + p[51:]
    return p
spoiled(fu.WHY_DAMAGED, one_bit)
spoiled(fu.WHY_DAMAGED, before=lambda b: b.set(BAD_IMAGE, 1))
spoiled(fu.WHY_FLASH, before=lambda b: b.set(BAD_WRITE, 9))
unmarked = fu.FwImage(made(150_000, mark=False), AMOLED, 2, "", b"")
spoiled(fu.WHY_KIND, image=unmarked)
# The mark wherever it falls against the blocks, and after a false start.
for at in range(4096 - 14, 4096 + 1):
    d = bytearray(made(9000, mark=False)); d[at - 3:at + 14] = b"PTSPTSFW1|amoled|"
    b = Board(); s = fu.FwSend(fu.FwImage(bytes(d), AMOLED, 2, "", b""), KEY)
    run(s, Link(b), lambda: s.phase in (fu.READY, fu.FAILED), limit_s=10)
    assert s.phase == fu.READY, f"the mark at {at} was not seen"
print("   never READY, nothing armed, and the next try is a clean one   OK")


print("\n7. the link lost in the middle:")
b = Board(); link = Link(b); s = fu.FwSend(SMALL, KEY)
ms = run(s, link, lambda: s.fraction > 0.5)
link.cut = True
t = run(s, link, lambda: s.phase == fu.FAILED, ms=ms)
assert s.error == "the link to it was lost" and 19 <= (t - ms) / 1000 <= 22, (s.error, (t - ms) / 1000)
gone = next((k for k in range(ms, ms + 70_000, 50) if (b.step(k), b.get(STATE))[1] == fu.ST_IDLE), None)
assert gone, "an update nobody goes on with is never forgotten"
assert 59 <= (gone - ms) / 1000 <= 61 and b.get(DROPS) >= 1, (gone - ms) / 1000
s = fu.FwSend(SMALL, KEY)
run(s, Link(b), lambda: s.phase == fu.READY, ms=gone + 1000)
assert b.flash() == SMALL.data
# Ten seconds of nothing, and it goes on where it was.
b = Board(); link = Link(b); s = fu.FwSend(SMALL, KEY)
ms = run(s, link, lambda: s.fraction > 0.5)
link.cut = True
for k in range(ms, ms + 10_000):
    for cmd, p in s.poll(k / 1000): link.send(cmd, p, k)
    link.step(k, lambda x: s.on_state(x, k / 1000))
link.cut = False
run(s, link, lambda: s.phase == fu.READY, ms=ms + 10_000)
assert b.flash() == SMALL.data
# The board restarts in the middle: said at once, not after twenty seconds.
b = Board(); link = Link(b); s = fu.FwSend(SMALL, KEY)
ms = run(s, link, lambda: s.fraction > 0.5)
link.b = Board()
t = run(s, link, lambda: s.phase == fu.FAILED, ms=ms)
assert s.error == "it restarted in the middle of it" and t - ms < 1000, (s.error, t - ms)
# A board that is not there, or does not know how.
b = Board(); link = Link(b); link.cut = True; s = fu.FwSend(SMALL, KEY)
run(s, link, lambda: s.phase == fu.FAILED, limit_s=30)
assert s.error == "it does not answer"
print("   forgotten after a minute, taken up after ten seconds, a restart noticed at once   OK")


print("\n8. the restart:")
b = Board(); link = Link(b, 0.2, seed=9); s = fu.FwSend(SMALL, KEY)
ms = run(s, link, lambda: s.phase == fu.READY)
for k in range(ms, ms + 100_000, 20):                  # nobody says GO
    for cmd, p in s.poll(k / 1000): link.send(cmd, p, k)
    link.step(k, lambda x: s.on_state(x, k / 1000))
assert s.phase == fu.READY and b.get(STATE) == fu.ST_READY and b.get(RESTARTS) == b.get(ARMED) == 0
ms += 100_000
b.set(NOT_GO, fu.WHY_MOVING); s.go(ms / 1000)
for k in range(ms, ms + 5000):
    for cmd, p in s.poll(k / 1000): link.send(cmd, p, k)
    link.step(k, lambda x: s.on_state(x, k / 1000))
assert s.phase == fu.READY and s.why == fu.WHY_MOVING and b.get(ARMED) == 0, "it restarted while it moved"
b.set(NOT_GO, 0)
ms = run(s, link, lambda: s.phase == fu.GOING, ms=ms + 5000)
assert b.get(ARMED) == 1
t = run(s, link, lambda: b.get(RESTARTS) > 0, ms=ms)
assert b.get(ARMED) == 1, "armed more than once"
# Its last word leaves before it does.
b = Board(); b.take(Cmd.FW_CTRL, bytes([fu.OP_ASK, 0, 0, 1]), 0); b.said.clear()
s = fu.FwSend(SMALL, KEY); link = Link(b); ms = run(s, link, lambda: s.phase == fu.READY)
b.take(Cmd.FW_CTRL, bytes([fu.OP_GO, 0]) + s.session.to_bytes(2, "big"), ms)
assert b.said[-1][3] == fu.ST_RESTARTING
b.step(ms + 100)                                        # the last block is written by now
b.step(ms + 390); assert b.get(RESTARTS) == 0, "it restarted before its answer was on the air"
b.step(ms + 401); assert b.get(RESTARTS) == 1
# A Teensy writes all of it first, for seconds: its answer comes after that, and still leaves.
b = Board(); b.ARM_MS = 2500; s = fu.FwSend(SMALL, KEY); link = Link(b); ms = run(s, link, lambda: s.phase == fu.READY)
s.go(ms / 1000); link.sent.clear(); said = None
for k in range(ms, ms + 6000):
    for cmd, p in s.poll(k / 1000): link.send(cmd, p, k)
    link.step(k, lambda x: s.on_state(x, k / 1000))
    if s.phase == fu.GOING and said is None: said = k
    if b.get(RESTARTS): break
assert said and said - ms < 2700 and k - ms > 2750, f"told after {said and said - ms} ms, gone after {k - ms}"
assert b.get(ARMED) == 1 and len(link.sent) >= 2, "a GO that came while it was writing had it write again"
# It could not be written: it says why, and goes on with what it has.
b = Board(); b.set(BAD_ARM, fu.WHY_FLASH); s = fu.FwSend(SMALL, KEY); link = Link(b)
ms = run(s, link, lambda: s.phase == fu.READY); s.go(ms / 1000)
ms = run(s, link, lambda: s.phase == fu.FAILED, ms=ms, limit_s=5)
assert s.error == fu.WHY_TEXT[fu.WHY_FLASH] and b.get(STATE) == fu.ST_IDLE and b.get(DROPS) >= 1, s.error
for k in range(ms, ms + 2000, 10): b.step(k)
assert b.get(RESTARTS) == 0
# That word is lost: the board is silent, and then it is there again, on trial.
for back_after in (3000, None):
    b = Board(); s = fu.FwSend(SMALL, KEY); link = Link(b)
    ms = run(s, link, lambda: s.phase == fu.READY)
    s.go(ms / 1000)
    link.up.clear(); link.cut = True
    b.take(Cmd.FW_CTRL, bytes([fu.OP_GO, 0]) + s.session.to_bytes(2, "big"), ms); b.said.clear()
    for k in range(ms, ms + 7000):
        if k == ms + (back_after or 10**9): link.b, link.cut = Board(trial=True), False
        for cmd, p in s.poll(k / 1000): link.send(cmd, p, k)
        link.step(k, lambda x: s.on_state(x, k / 1000))
        if s.phase == fu.GOING: break
    assert s.phase == fu.GOING and not s.error, (back_after, s.phase, s.error)
    assert (k - ms < 5000) == (back_after is not None), (back_after, k - ms)
# Another session's GO, or a cancel, does nothing to it.
b = Board(); s = fu.FwSend(SMALL, KEY, 5); ms = run(s, Link(b), lambda: s.phase == fu.READY)
for op in (fu.OP_GO, fu.OP_CANCEL):
    b.take(Cmd.FW_CTRL, bytes([op, 0, 0, 6]), ms)
    assert b.get(STATE) == fu.ST_READY and b.get(ARMED) == 0
for cmd, p in s.cancel(): b.take(cmd, p, ms)
assert b.get(STATE) == fu.ST_IDLE and s.error == "cancelled" and b.get(DROPS) >= 1
print("   when told, not while it moves, and after its last word   OK")


print("\n9. on trial:")
def trial(touch, confirm=None, seconds=200):
    """Seconds until it is kept, and until it goes back."""
    b = Board(trial=True)
    kept = back = None
    for k in range(0, seconds * 1000, 100):
        b.touch = touch(k / 1000)
        if confirm is not None and k == confirm * 1000:
            b.take(*fu.FwSend.confirm(), k)
        b.step(k)
        if kept is None and b.get(KEPT): kept = k / 1000
        if back is None and b.get(BACK): back = k / 1000; break
    return kept, back
kept, back = trial(lambda t: t > 4, confirm=9);      assert kept == 9 and back is None, (kept, back)
kept, back = trial(lambda t: t > 4);                 assert 64 <= kept <= 65 and back is None, (kept, back)
kept, back = trial(lambda t: False);                 assert kept is None and back and 180 <= back <= 181, (kept, back)
kept, back = trial(lambda t: t % 50 > 1);            assert kept is None and back and 180 <= back <= 181, \
    f"touch that comes and goes was taken for a minute of it: {kept}"
kept, back = trial(lambda t: t > 100);               assert 160 <= kept <= 161 and back is None, (kept, back)
# Somebody is driving the mount with a phone when the three minutes are over: not now.
b = Board(trial=True); b.touch = False
for k in range(0, 260_000, 100):
    b.set(NOT_GO, fu.WHY_MOVING if k < 250_000 else fu.WHY_NOT_NOW)
    b.step(k)
    if b.get(BACK): break
assert k == 250_000, f"it went back {k / 1000:.0f} s after its start, in the middle of a move"
b = Board(trial=True)
s = fu.FwSend(SMALL, KEY); run(s, Link(b), lambda: s.phase == fu.FAILED, limit_s=5)
assert s.error == fu.WHY_TEXT[fu.WHY_ON_TRIAL] and b.get(WRITES) == 0, \
    "an update on trial let the next one write over the firmware it would go back to"
b = Board(); b.take(*fu.FwSend.confirm(), 5); assert b.get(KEPT) == 0
# The one before cannot be started any more.  Asking for that reads all of it, so it is
# asked once; then the board goes on with this one, and takes the next.
b = Board(trial=True); b.touch = False
for k in range(0, 300_000, 100): b.step(k)
assert b.get(BACK) == 1, f"it tried to go back {b.get(BACK)} times"
assert b.get(STATE) == fu.ST_IDLE
b.touch = True; s = fu.FwSend(SMALL, KEY); run(s, Link(b), lambda: s.phase == fu.READY, ms=300_000)
assert b.flash() == SMALL.data
print("   kept when heard or after a minute in touch, else back after three   OK")


print("\n10. across the wrap of the clock:")
for t0 in (2**32 - 3000, 2**32 - 40_000):
    b = Board(t0=t0); link = Link(b, 0.05, seed=3); s = fu.FwSend(SMALL, KEY)
    ms = run(s, link, lambda: s.phase == fu.READY)
    assert b.flash() == SMALL.data
    s.go(ms / 1000); run(s, link, lambda: b.get(RESTARTS) > 0, ms=ms)
for ago in (1000, 100_000):                             # on trial while it wraps
    b = Board(t0=2**32 - ago, trial=True); b.touch = False
    back = next((k for k in range(0, 300_000, 100) if (b.step(k), b.get(BACK))[1]), None)
    assert back and 180_000 <= back <= 181_000, back
print("   an update, its restart and a trial   OK")


print("\n11. the file:")
for what, data, words in [
        ("something else",     b"#!/bin/sh\n" * 100,                    "not an ESP32 firmware"),
        ("nearly nothing",     made(2000)[:300],                        "not an ESP32 firmware"),
        ("cut off",            made(50_000)[:30_000],                   "not all there"),
        ("a byte wrong",       made(50_000)[:999] + b"!" + made(50_000)[1000:], "damaged"),
        ("an old one",         made(50_000, mark=False),                "does not say which"),
        ("a satellite's",      made(50_000, target="sat"),              "is the firmware for sat"),
        ("two in one",         sealed(made(50_000) + made(50_000, version=9)), "2 different firmwares")]:
    try:
        fu.FwImage.of(data, "amoled")
    except fu.ImageError as e:
        assert words in str(e), (what, e)
    else:
        raise AssertionError(f"{what} was taken for a round screen's firmware")
try:
    fu.FwImage.read(Path(TMP) / "none.bin", "amoled")
except fu.ImageError as e:
    assert "no built firmware" in str(e)
# A Teensy's is a .hex, linked for one place in its flash.
good = made(170_000, "teensyts3-2", version=7)
img = fu.FwImage.of(good, "teensyts3-2")
assert (img.kind, img.version, img.place, img.target) == (6, 7, 2, "teensyts3")
assert len(img.data) == 167 * 1024 and img.data[:4] == b"FCFB" and img.data[170_000:] == b"\xFF" * (167 * 1024 - 170_000)
assert img.image == img.sha256[:4], "it would not know its own firmware again"
lines = good.split(b"\r\n")
def changed(at, new): return b"\r\n".join(lines[:at] + new + lines[at + 1:])
for what, data, target, words in [
        ("one for the other place", good,                          "teensyts3-1", "built for another place"),
        ("one for the cable",   made(170_000, "teensyts3-0"),      "teensyts3-1", "built for another place"),
        ("the other library's", good,                              "teensy-2",    "is the firmware for teensyts3, not for teensy"),
        ("half of one",         good[:200_000 - 200_000 % 45],     "teensyts3-2", "damaged"),
        ("one without its end", b"\r\n".join(lines[:-2]),          "teensyts3-2", "not all there"),
        ("a bit flipped",       changed(77, [lines[77][:20] + (b"0" if lines[77][20:21] != b"0" else b"1") + lines[77][21:]]),
                                                                   "teensyts3-2", "damaged"),
        ("an ESP32's",          made(50_000),                      "teensyts3-2", "not a Teensy's firmware"),
        ("a text",              b"hello\nthere\n",                 "teensyts3-2", "not a Teensy's firmware"),
        ("a big one",           made(1_100_000, "teensyts3-2"),    "teensyts3-2", "too big"),
        ("another chip's",      made(170_000, "teensyts3-2").replace(lines[1], b":10000000" + b"00" * 16 + b"F0", 1),
                                                                   "teensyts3-2", "not a Teensy 4.1's")]:
    try:
        fu.FwImage.of(data, target)
    except fu.ImageError as e:
        assert words in str(e), (what, e)
    else:
        raise AssertionError(f"{what} was taken for a Teensy's firmware")
img = fu.FwImage.of(made(50_000, version=12), "amoled")
assert (img.kind, img.version, img.built, img.target) == (4, 12, "Dec 25 2026 01:02:03", "amoled")
shared = Path(TMP) / "shared"; shared.mkdir()
os.environ.pop("AP_PASSWORD", None)
assert fu.rig_password(shared) == "changeme123"
example = (REPO / "firmware/shared/ap_secret.h.example").read_text()
(shared / "ap_secret.h").write_text(example.replace("changeme123", "one of ours"))
assert fu.rig_password(shared) == "one of ours"
for sketch in ("esp32_hub_eth/esp32_hub_eth.ino", "esp32_satellite/esp32_satellite.ino",
               "esp_mount_amoled175/esp_mount_amoled175.ino"):
    src = (REPO / "firmware" / sketch).read_text(encoding="utf-8")
    assert '#define AP_PASSWORD  "changeme123"' in src and "ap_secret.h" in src, \
        f"{sketch} has no password to check an update with, or another placeholder"
print("   what it is, what it is not, and the rig's password   OK")

print("\nALL CHECKS PASSED")
