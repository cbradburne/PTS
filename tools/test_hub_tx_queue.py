"""The frames waiting for the hub's own radio, and which goes next: firmware/shared/tx_queue.h.

The hub lets one ESP-NOW send out at a time, so a command that comes while one
is out waits.  Until 2026-12-21 an operator's command went to the front of that
queue, to get past the pings, and two of them waiting together went out newest
first: a recall ahead of the tracker's last jog, which then cancelled it.

WHAT THIS TEST IS PROTECTING.

  the order                 E-STOP, then what operators and trackers send, then
                            the polls and pings, then the pieces of a mount's new
                            firmware; the oldest first in each, so a mount gets
                            its commands in the order they were given
  a newer jog               takes the place of the last one waiting for the same
                            mount and axes, and only of that one: never of a
                            move by a stop, never past another command.  It
                            keeps that one's place and its wait
  E-STOP                    throws out the moves waiting for its mount, and
                            nothing else: not a stop, a setting, another mount's
  no room                   the oldest of the least important kind gives way; a
                            poll never pushes an operator's command out
  a radio that says no      an operator's command keeps its place for one more
                            try, a poll does not; the other mounts' go meanwhile
  the hub's own code        espnow_send_if_present() and espnow_tx_pump(),
                            compiled from the sketch over a radio that is quick,
                            slow, stuck or refusing: one frame out at a time but
                            for one that has waited ESPNOW_TX_DEFER_MS, each
                            mount's commands in order, and the last of them
                            always delivered
  one task                  everything that sends to a mount runs in loop(): the
                            queue has no lock, and a web page's connect used to
                            send from another task

Skips cleanly with no C++ compiler.  Run directly, or via tools/run_tests.sh.
"""
import pathlib
import random
import re
import shutil
import subprocess
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
SHARED = REPO / "firmware" / "shared"
HUB = (REPO / "firmware/esp32_hub_eth/esp32_hub_eth.ino").read_text()
PROTO = (SHARED / "protocol.h").read_text()
CMD = {n: int(v, 16) for n, v in re.findall(r"^\s*(CMD_\w+)\s*=\s*(0x[0-9A-Fa-f]+)\s*,", PROTO, re.M)}

cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
if not cxx:
    print("no C++ compiler — skipping the hub's send queue.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

TMP = pathlib.Path(tempfile.mkdtemp(prefix="txq-"))
NUM_MOUNTS = int(re.search(r"#define NUM_MOUNTS\s+(\d+)", PROTO).group(1))
DEPTH = int(re.search(r"#define ESPNOW_TX_QUEUE_DEPTH \((\d+) \* NUM_MOUNTS\)", HUB).group(1)) * NUM_MOUNTS
assert DEPTH >= NUM_MOUNTS, "an E-STOP to every mount would push out its own frames"
DEFER = int(re.search(r"#define ESPNOW_TX_DEFER_MS\s+(\d+)UL", HUB).group(1))
STOP, OPERATOR, HOUSEKEEPING, BULK = 0, 1, 2, 3


def compile_cpp(name: str, src: str) -> pathlib.Path:
    c, exe = TMP / f"{name}.cpp", TMP / name
    c.write_text(src)
    r = subprocess.run([cxx, "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                        "-I", str(SHARED), str(c), "-o", str(exe)], capture_output=True, text=True)
    assert r.returncode == 0, f"{name} does not compile:\n{r.stderr[:3000]}"
    return exe


def run(exe, script: list) -> list:
    r = subprocess.run([str(exe)], input="\n".join(script), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout.splitlines()


_seq = 0


def frame(cmd: str, payload: bytes = b"", mount: int = 1, seq=None) -> bytes:
    """As build_packet() lays it out; the queue never reads the checksum."""
    global _seq
    if seq is None:
        _seq += 1
        seq = _seq
    return bytes([0xAA, 0x55, 4 + len(payload), mount, seq >> 8 & 0xFF, seq & 0xFF, CMD[cmd]]) + payload + b"\0\0"


def jog(pan=0, slider=0, mask=0x03, mount=1, seq=None) -> bytes:
    return frame("CMD_JOG", b"".join(v.to_bytes(2, "big", signed=True) for v in (pan, 0, slider, 0)) + bytes([4, 4, mask]),
                 mount, seq)


def seq_of(raw: bytes) -> int:
    return raw[4] << 8 | raw[5]


# ---- the header, driven by a script --------------------------------------------------------------
QUEUE = compile_cpp("queue", r'''
#include "tx_queue.h"
#include <cstdio>
#include <iostream>
#include <string>
#include <vector>
static TxQueue<DEPTH, PKT_BUF_SIZE + 4> q;
int main() {
    std::string op, hex;
    while (std::cin >> op) {
        if (op == "P") {                    // push: 1 if a frame was lost
            unsigned idx, kind, now; std::cin >> idx >> kind >> now >> hex;
            std::vector<uint8_t> b;
            for (size_t i = 0; i < hex.size(); i += 2) b.push_back((uint8_t)std::stoi(hex.substr(i, 2), nullptr, 16));
            printf("%d\n", q.push((uint8_t)idx, (uint8_t)kind, b.data(), (uint16_t)b.size(), now));
        } else if (op == "N") {             // next, passing over some mounts, and what the radio says: 1 sent, 0 refused, 2 only looking
            unsigned skip, took; std::cin >> skip >> took;
            int i = q.next(skip);
            if (i < 0) { puts("-"); continue; }
            printf("%u %u ", q.f[i].idx, q.f[i].since);
            for (unsigned k = 0; k < q.f[i].len; k++) printf("%02x", q.f[i].data[k]);
            puts("");
            if (took == 1) q.sent(i); else if (took == 0) q.refused(i);
        } else if (op == "W") { std::cin >> q.turns; }       // as after years of frames
    }
}
'''.replace("DEPTH", str(DEPTH)))


class Q:
    def __init__(self, turns=0):
        self.script, self.want = [f"W {turns}"], 0
        self.now = 0

    def push(self, raw, kind=OPERATOR, now=None):
        self.now += 1
        self.script.append(f"P {raw[3] - 1} {kind} {self.now if now is None else now} {raw.hex()}")
        self.want += 1
        return self

    def next(self, skip=0, took=1):
        self.script.append(f"N {skip} {took}")
        self.want += 1
        return self

    def drain(self, n=DEPTH + 1):
        for _ in range(n):
            self.next()
        return self

    def run(self):
        out = run(QUEUE, self.script)
        assert len(out) == self.want, out
        return out

    def order(self) -> list:
        """What goes out, in order, as the frames themselves."""
        n = len(self.script)
        self.drain()
        out = run(QUEUE, self.script)[-(len(self.script) - n):]
        return [bytes.fromhex(x.split()[2]) for x in out if x != "-"]


# ---- 1. the scenes it was written for -----------------------------------------------------------------
print("1. what goes out, and in which order:")
RECALL = lambda m=1: frame("CMD_GOTO_SLOT", bytes([2, 4, 4]), m)        # noqa: E731
a, b = jog(120), RECALL()
assert Q().push(a).push(b).order() == [a, b], \
    "the tracker's last jog goes out after the recall that followed it, and cancels it"
a, b = jog(120), jog(0)
assert Q().push(a).push(b).order() == [a, b], "a stick's stop goes out ahead of its last move, or in place of it"
ping, cfg, est, spd = frame("CMD_PING", bytes(4)), frame("CMD_GET_CONFIG"), frame("CMD_E_STOP"), frame("CMD_SET_ACTIVE_PRESET", b"\1\1")
assert Q().push(ping, HOUSEKEEPING).push(cfg, HOUSEKEEPING).push(spd).push(est, STOP).order() == [est, spd, ping, cfg], \
    "E-STOP, then the operator's, then the polls, the oldest first in each"
one, two = [jog(10 * i, mount=1 + i % 2) for i in range(1, 3)], [RECALL(1), RECALL(2)]
assert Q().push(one[0]).push(one[1]).push(two[0]).push(two[1]).order() == [one[0], one[1], two[0], two[1]]
for turns in (2**32 - 2,):                       # the counter that keeps the order goes round
    fs = [frame("CMD_STORE_POS", bytes([i])) for i in range(5)]
    q = Q(turns)
    for f in fs:
        q.push(f)
    assert q.order() == fs, "the order is lost when the counter goes round"
print("   a tracker's jog, then the recall that followed it; a move, then its stop; E-STOP\n"
      "   before both and the pings after; across the counter going round   OK")

print("\n2. a newer jog in place of a waiting one:")
j = [jog(10 * i) for i in range(1, 6)]
q = Q()
for f in j:
    q.push(f)
assert q.order() == [j[-1]], "on a slow radio the mount works through old speeds instead of getting the newest"
a, b, c, d = jog(100), jog(200), jog(0), jog(300)
assert Q().push(a).push(b).push(c).order() == [b, c], "a stop takes the place of a move: nothing tells the mount the run or the recall is over"
assert Q().push(a).push(b).push(c).push(d).order() == [b, d]
for v in (200, 0):
    a, b, c = jog(100), RECALL(), jog(v)
    assert Q().push(a).push(b).push(c).order() == [a, b, c], "a jog went past a recall: it cancels it, or never does"
head, stick, both = jog(100, mask=0x03), jog(0, 200, mask=0x0C), jog(5, 5, mask=0x0F)
assert Q().push(head).push(stick).push(both).order() == [head, stick, both], "a jog took the place of one for other axes"
short = frame("CMD_JOG", bytes([0, 100, 0, 0, 0, 0, 0, 0]))         # a hub display's: no mask
assert Q().push(head).push(short).order() == [head, short], "a jog of another shape is another jog"
one, two, new = jog(10, mount=1), jog(20, mount=2), jog(30, mount=1)
assert Q().push(one).push(two).push(new).order() == [new, two], "each mount's own, in the place of the one it replaces"
out = Q().push(jog(1), now=100).push(jog(2), now=450).next().run()
assert out[-1].split()[1] == "100", "the wait starts again with every jog, so a steady stream is never overdue"
print("   the newest speed alone, in the old one's place and with its wait; a stop follows\n"
      "   its move; never past a recall, never for other axes or another mount   OK")

print("\n3. E-STOP:")
stay = [jog(0), frame("CMD_STOP_RUN"), spd, frame("CMD_CAM_CONTROL", b"\x01\x02"), RECALL(2), jog(50, mount=3)]
moves = [jog(100), RECALL(), frame("CMD_START_RUN"), frame("CMD_START_SLIDE", b"\1\4"), frame("CMD_MOVE_REL", bytes(17)),
         frame("CMD_FIND_HOME", b"\2"), frame("CMD_START_LOOK_AT_MOVE", b"\1\1\4")]
q = Q()
for f in moves[:1] + stay[:1] + moves[1:] + stay[1:]:
    q.push(f)
assert q.push(est, STOP).order() == [est] + stay, "a move asked for before an E-STOP goes out after it, or something else was thrown out"
print("   goes first, and the moves waiting for its mount are gone; stops, settings, the\n"
      "   camera and the other mounts' stay   OK")

print("\n4. no room, and a radio that says no:")
polls = [frame("CMD_PING", bytes(4), 1 + i % 5) for i in range(4)]
ops = [frame("CMD_STORE_POS", bytes([i]), 1 + i % 5) for i in range(DEPTH + 2)]
q = Q()
for f in polls:
    q.push(f, HOUSEKEEPING)
for f in ops[:DEPTH - 2]:
    q.push(f)
lost = [int(x) for x in q.run()]
assert lost == [0] * DEPTH + [1, 1], lost
assert q.order() == ops[:DEPTH - 2] + polls[2:], "full, something other than the oldest poll gave way"
q, q2 = Q(), Q()
for f in ops[:DEPTH]:
    q.push(f)
    q2.push(f)
assert q2.push(polls[0], HOUSEKEEPING).order() == ops[:DEPTH], "a poll pushed an operator's command out"
q.push(polls[0], HOUSEKEEPING).push(ops[DEPTH]).push(est, STOP)
assert [int(x) for x in q.run()][-3:] == [1, 1, 1], "a lost frame is not counted"
assert q.order() == [est] + ops[2:DEPTH + 1], "full of operators' commands, the oldest did not give way"
a, b, other = RECALL(1), jog(5, mount=1), RECALL(2)
q = Q().push(a).push(b).push(other).push(ping, HOUSEKEEPING)
q.next(0, 0).next(0b1, 1)                        # mount 1's refused: mount 2's goes in the meantime
got = [x.split()[-1] for x in q.run()[-2:]]
assert got == [a.hex(), other.hex()], got
assert q.order() == [a, b, ping], "a refused command lost its place"
q = Q().push(a).push(b).next(0, 0).next(0, 0)
assert q.order() == [b], "a command the radio refuses for good is asked for ever, and holds up the rest"
assert Q().push(ping, HOUSEKEEPING).next(0, 0).order() == [], "a poll is worth one try"
fw = [frame("CMD_FW_DATA", bytes([0, 1, 2, 0, 0, i]) + bytes(228)) for i in range(DEPTH)]
q = Q()
for f in fw:
    q.push(f, BULK)
q.push(ping, HOUSEKEEPING).push(spd).push(est, STOP)
assert q.order() == [est, spd, ping] + fw[3:], "a mount's new firmware held something else up"
assert Q().push(fw[0], BULK).next(0, 0).order() == [], "a piece of firmware is asked for again anyway"
q = Q()
for f in ops[:DEPTH]:
    q.push(f)
stops = [frame("CMD_E_STOP", mount=i + 1) for i in range(NUM_MOUNTS)]
for f in stops:
    q.push(f, STOP)
assert q.order()[:NUM_MOUNTS] == stops, "an E-STOP for every mount pushed one of its own out"
print("   a piece of new firmware gives way first, then the oldest poll, then the oldest\n"
      "   command, and neither pushes a command out; refused, a command has one more try in\n"
      "   its place while other mounts' go   OK")

# ---- 5. against a plain model of the rules ------------------------------------------------------------
print("\n5. random frames, against a plain model of the rules:")
MOVE_NAMES = ("CMD_GOTO_SLOT", "CMD_START_RUN", "CMD_START_SLIDE", "CMD_MOVE_REL", "CMD_FIND_HOME")
MOVES = {CMD[n] for n in MOVE_NAMES}


def moving(raw):                                  # a jog that moves something under its mask
    p, mask = raw[7:], raw[17]
    return any((p[0:2], p[2:4], p[4:6], p[6:8])[a] != b"\0\0" for a in range(4) if mask >> a & 1)


class Model:
    def __init__(self):
        self.q = []                               # (kind, turn, idx, raw, since, refusals), as lists

    def next(self, skip):
        c = [f for f in self.q if not skip >> f[2] & 1]
        return min(c, key=lambda f: (f[0], f[1])) if c else None

    def push(self, idx, kind, raw, now, turn):
        if kind == STOP:
            self.q = [f for f in self.q if not (f[2] == idx and (f[3][6] in MOVES or f[3][6] == CMD["CMD_JOG"] and moving(f[3])))]
        elif raw[6] == CMD["CMD_JOG"]:
            mine = [f for f in self.q if f[2] == idx and f[0] == OPERATOR]
            last = max(mine, key=lambda f: f[1]) if mine else None
            if last and last[3][6] == raw[6] and last[3][17] == raw[17] and not (moving(last[3]) and not moving(raw)):
                last[3], last[5] = raw, 0
                return 0
        lost = 0
        if len(self.q) == DEPTH:
            worst = max(f[0] for f in self.q)
            if worst < kind:
                return 1
            self.q.remove(min((f for f in self.q if f[0] == worst), key=lambda f: f[1]))
            lost = 1
        self.q.append([kind, turn, idx, raw, now, 0])
        return lost


rng = random.Random(20261221)
script, want, m, now = [], [], Model(), 2**32 - 40000
for step in range(30000):
    now += rng.randrange(4)
    if rng.random() < 0.52:
        mount, r = rng.choice((1, 2, 3, 10, NUM_MOUNTS)), rng.random()
        if r < 0.55:
            raw, kind = jog(rng.choice((0, 0, 7, -300)), rng.choice((0, 9)), rng.choice((3, 3, 12, 15)), mount), OPERATOR
        elif r < 0.68:
            raw, kind = frame(rng.choice(MOVE_NAMES), bytes(17), mount), OPERATOR
        elif r < 0.76:
            raw, kind = frame(rng.choice(("CMD_STOP_RUN", "CMD_SET_ACTIVE_PRESET", "CMD_CAM_CONTROL")), b"\1\1", mount), OPERATOR
        elif r < 0.79:
            raw, kind = frame("CMD_E_STOP", b"", mount), STOP
        elif r < 0.9:
            raw, kind = frame(rng.choice(("CMD_PING", "CMD_GET_CONFIG")), bytes(4), mount), HOUSEKEEPING
        else:
            raw, kind = frame("CMD_FW_DATA", bytes(rng.randrange(7, 235)), mount), BULK
        script.append(f"P {mount - 1} {kind} {now % 2**32} {raw.hex()}")
        want.append(str(m.push(mount - 1, kind, raw, now, step)))
    else:
        skip, took = rng.choice((0, 0, 0, rng.randrange(1 << NUM_MOUNTS))), rng.choice((1, 1, 1, 0, 2))
        script.append(f"N {skip} {took}")
        f = m.next(skip)
        want.append(f"{f[2]} {f[4] % 2**32} {f[3].hex()}" if f else "-")
        if f and took == 1:
            m.q.remove(f)
        elif f and took == 0:
            f[5] += 1
            if f[0] >= HOUSEKEEPING or f[5] >= 2:
                m.q.remove(f)
got = run(QUEUE, script)
for i, (g, w) in enumerate(zip(got, want)):
    assert g == w, f"step {i}, {script[i][:60]}: the queue says {g}, the rules say {w}"
assert len(got) == len(want) and got.count("1") > 100 and got.count("-") > 100, "these frames never filled the queue, or never emptied it"
print(f"   {len(want)} steps, full {got.count('1')} times and empty {got.count('-')}: the same   OK")

# ---- 6. the hub's own code, over a radio ------------------------------------------------------------------
print("\n6. the hub's own code, over a radio:")


def block(signature: str) -> str:
    i = HUB.index(signature)
    return HUB[i:HUB.index("\n}\n", i) + 3]


state = HUB[HUB.index("static TxQueue<ESPNOW_TX_QUEUE_DEPTH"):]
state = state[:state.index("\n", state.index("static uint32_t _entx_dropped")) + 1]
RADIO = compile_cpp("radio", r'''
#include "protocol.h"
#include "tx_queue.h"
#include "clock_age.h"
#include <algorithm>
#include <cstdio>
#include <iostream>
#include <string>
#include <vector>
#define ESPNOW_TX_QUEUE_DEPTH @DEPTH@
#define ESPNOW_TX_DEFER_MS    @DEFER@UL
#define MOUNT_PRESENT_MS      30000UL
#define ESP_NOW_MAX_TOTAL_PEER_NUM 20     // esp_now.h
static uint32_t g_ms = 0;
static uint32_t millis() { return g_ms; }
static uint32_t _mount_heard_ms[NUM_MOUNTS];
static bool     mount_mac_valid(int) { return true; }
static int      out = 0;                    // sends the radio has not finished with
static std::vector<uint32_t> ends;          // ...and when it will have, one by one
static unsigned no = 0;                     // the mounts it refuses, a bit each
static bool     espnow_tx_saturated() { return out >= 1; }
static bool     espnow_send_now(int idx, const uint8_t *raw, uint16_t len) {
    if (no & (1u << idx)) return false;
    printf("%u %d %d ", g_ms, idx, out);
    for (unsigned k = 0; k < len; k++) printf("%02x", raw[k]);
    puts("");
    out++;
    ends.push_back((ends.empty() ? g_ms : std::max(ends.back(), g_ms)) + 1 + raw[5] % 3);
    return true;
}
@STATE@
@ACTIVITY@
@PUMP@
@SEND@
int main() {
    std::string op, hex;
    while (std::cin >> op) {
        if (op == "T") {                    // a pass of loop(): the time, what has finished on air, who is refused
            unsigned done; std::cin >> g_ms >> done >> no;
            for (uint32_t &h : _mount_heard_ms) h = g_ms ? g_ms : 1;
            out -= (int)done;
            @TOP@
        } else if (op == "A") {             // the same, the radio taking 1-3 ms a frame, or hanging
            unsigned hang; std::cin >> g_ms >> hang;
            for (uint32_t &h : _mount_heard_ms) h = g_ms;
            while (!hang && !ends.empty() && ends.front() <= g_ms) ends.erase(ends.begin());
            out = (int)ends.size();
            @TOP@
        } else if (op == "S") {             // a command for a mount, in the same pass
            unsigned idx; std::cin >> idx >> hex;
            std::vector<uint8_t> b;
            for (size_t i = 0; i < hex.size(); i += 2) b.push_back((uint8_t)std::stoi(hex.substr(i, 2), nullptr, 16));
            espnow_send_if_present((int)idx, b.data(), (uint16_t)b.size());
        }
    }
    fprintf(stderr, "%u %u\n", _entx_deferred, _entx_dropped);
}
'''.replace("@DEPTH@", str(DEPTH)).replace("@DEFER@", str(DEFER)).replace("@STATE@", state)
   .replace("@ACTIVITY@", block("static inline bool cmd_is_client_activity(uint8_t cmd) {"))
   .replace("@PUMP@", block("static void espnow_tx_pump(uint32_t now) {"))
   .replace("@SEND@", block("static void espnow_send_if_present(int idx, const uint8_t *raw, uint16_t len) {"))
   .replace("@TOP@", "_entx_refused = 0; espnow_tx_pump(g_ms);"))


def on_air(script):
    return [(int(t), int(i), int(n), bytes.fromhex(h)) for t, i, n, h in (x.split() for x in run(RADIO, script))]


# An idle radio: a command goes in the pass it came in.  A busy one: it waits for
# the callback, ahead of every ping, and what followed it stays behind it.
ping, a, b = frame("CMD_PING", bytes(4)), jog(50), RECALL()
air = on_air(["T 1000 0 0", f"S 0 {ping.hex()}", f"S 0 {ping.hex()}", f"S 0 {a.hex()}", f"S 0 {b.hex()}",
              "T 1002 1 0", "T 1004 1 0", "T 1006 1 0"])
assert [(t, f) for t, _, _, f in air] == [(1000, ping), (1002, a), (1004, b), (1006, ping)], \
    f"a command waited behind a ping, or two of them went out of order: {air}"
# A mount's new firmware behind all of them.
air = on_air(["T 1000 0 0", f"S 0 {ping.hex()}", f"S 1 {fw[0].hex()}", f"S 0 {ping.hex()}", f"S 1 {a.hex()}",
              "T 1002 1 0", "T 1004 1 0", "T 1006 1 0"])
assert [f for _, _, _, f in air] == [ping, a, ping, fw[0]], f"new firmware went ahead of a command or a poll: {air}"
# E-STOP while the radio is busy: next, and the move that was waiting never goes.
est = frame("CMD_E_STOP")
air = on_air(["T 1000 0 0", f"S 0 {ping.hex()}", f"S 0 {spd.hex()}", f"S 0 {a.hex()}", f"S 0 {est.hex()}",
              "T 1002 1 0", "T 1004 1 0", "T 1006 1 0", "T 1008 1 0"])
assert [f for _, _, _, f in air] == [ping, est, spd], f"an E-STOP waited its turn, or a move went out after it: {air}"
# A callback that never comes: a frame that has waited long enough goes regardless.
air = on_air(["T 1000 0 0", f"S 0 {ping.hex()}", f"S 0 {a.hex()}", f"T {1000 + DEFER - 1} 0 0", f"T {1000 + DEFER} 0 0"])
assert [(t, n) for t, _, n, _ in air] == [(1000, 0), (1000 + DEFER, 1)], \
    f"with a send that never finishes, the next goes at once, or never: {air}"
# Refused: not asked again in the same pass, and in its place on the next.
air = on_air(["T 1000 0 1", f"S 0 {a.hex()}", f"S 0 {b.hex()}", f"S 1 {RECALL(2).hex()}", "T 1001 1 0", "T 1002 1 0"])
assert [(t, i, f[6]) for t, i, _, f in air] == [(1000, 1, b[6]), (1001, 0, a[6]), (1002, 0, b[6])], \
    f"refused, a command is asked again in the same pass and lost, or it lost its place: {air}"
air = on_air([f"T 1000 0 {1 << 16}", f"S 16 {RECALL(17).hex()}", f"S 16 {jog(50, mount=17).hex()}", "T 1001 0 0", "T 1002 1 0"])
assert [(t, i) for t, i, _, _ in air] == [(1001, 16), (1002, 16)], f"and the same for the last of twenty mounts: {air}"

# Forty seconds of traffic for as many mounts as there can be: sticks and trackers at 20 jogs a
# second, each ending with a stop, recalls, pings, over a radio that takes 1-3 ms
# a frame and every ten seconds finishes with nothing for 0.7 s.
rng, script, now = random.Random(7), [], 5000
given = {i: [] for i in range(NUM_MOUNTS)}                 # operators' commands, in the order they were given
left = {i: 0 for i in range(NUM_MOUNTS)}                   # jogs still to come from that mount's stick
for step in range(40000):
    now += 1
    script.append(f"A {now} {int(9000 <= step % 10000 < 9700)}")
    for i in range(NUM_MOUNTS):
        raw = None
        if left[i] and step % 50 == 2 * i:
            left[i] -= 1
            raw = jog(rng.choice((90, -40, 300)) if left[i] else 0, mount=i + 1)
        elif not left[i] and rng.random() < 0.002:
            left[i] = rng.randrange(4, 60)
        elif rng.random() < 0.0005:
            raw = RECALL(i + 1)
        elif rng.random() < 0.002:
            script.append(f"S {i} {frame(rng.choice(('CMD_PING', 'CMD_GET_CONFIG')), bytes(4), i + 1).hex()}")
        if raw:
            given[i].append(raw)
            script.append(f"S {i} {raw.hex()}")
script += [f"A {now + k} 0" for k in range(1, 900)]
r = subprocess.run([str(RADIO)], input="\n".join(script), capture_output=True, text=True, timeout=60)
assert r.returncode == 0, r.stderr[-2000:]
air = [(int(t), int(i), int(n), bytes.fromhex(h)) for t, i, n, h in (x.split() for x in r.stdout.splitlines())]
deferred, dropped = map(int, r.stderr.split())
JOG, replaced = CMD["CMD_JOG"], 0
for i in range(NUM_MOUNTS):
    place = {f: k for k, f in enumerate(given[i])}
    order = [place[f] for _, k, _, f in air if k == i and f in place]
    assert order == sorted(order), f"mount {i + 1} got its commands out of order"
    for k in set(range(len(given[i]))) - set(order):
        was, then = given[i][k], given[i][k + 1] if k + 1 < len(given[i]) else None
        assert was[6] == JOG and then and then[6] == JOG and not (moving(was) and not moving(then)), \
            f"mount {i + 1} never got {was.hex()}, and no newer jog had taken its place"
        replaced += 1
over = [t for t, _, n, _ in air if n > 0]
assert over and all(step_at % 10000 >= 9000 for step_at in (t - 5001 for t in over)), \
    f"more than one frame out at a time while the radio was finishing them: at {over[:5]} ms"
assert replaced > 20 and deferred > 20 and dropped, \
    f"the radio was never slow enough to matter: {replaced} replaced, {deferred} polls held, {dropped} lost"
total = sum(map(len, given.values()))
print(f"   a quiet radio sends a command in the pass it came in; a busy one, on the next\n"
      f"   callback, before every ping; a stuck one, after {DEFER} ms; refused, once more;\n"
      f"   an E-STOP before anything, and no move after it\n"
      f"   {total} commands to {NUM_MOUNTS} mounts over a radio that hangs now and then: each mount's\n"
      f"   in order, every recall and every stop delivered, {replaced} jogs overtaken by a newer\n"
      f"   one of the same stick, and nothing lost but {dropped} polls   OK")

# ---- 7. where it is used --------------------------------------------------------------------------------------
print("\n7. in the sketch:")
code = re.sub(r"//.*", "", HUB)
i = code.index("void loop() {")
top = code[i:i + 4000]
assert re.search(r"_entx_refused = 0;\s*espnow_tx_pump\(now\);", top), \
    "loop() no longer sends what is waiting, or a mount the radio refused once is never asked again"
assert len(re.findall(r"_entx_refused\s*=\s*0;", code)) == 2, \
    "besides its declaration, the refusals are forgotten somewhere other than the top of a pass"
senders = r"\b(?:ui_send_to_mount|forward_to_mounts|send_to_mount_routed|broadcast_to_mounts_routed|espnow_send_if_present|espnow_tx_pump|send_heartbeat)\("
others = {n: re.sub(r"//.*", "", block(n)) for n in
          ("static void on_ws_event(", "static void on_espnow_sent(", "static void on_espnow_recv(")}
i = code.index("_ws.onEvent(on_ws_event);")
others["the web pages' handlers"] = code[i:code.index("_http_server.begin();", i)]
for name, body in others.items():
    assert not re.search(senders, body), \
        f"{name} runs on another task and sends to a mount: the queue has no lock (leave it for loop() to do)"
print("   sent at the top of every pass; nothing on the web server's task or the radio's\n"
      "   sends to a mount   OK")

shutil.rmtree(TMP, ignore_errors=True)
print("\nALL CHECKS PASSED")
