#!/usr/bin/env python3
"""
Config > Mounts, Update: every board gets the right firmware, in the right order,
and whatever goes wrong is said in words and leaves the others alone.

pc_app/comms/updater.py in its own thread, in real time, with small files, against
made-up boards that run the real receiver (fw_sim.py), restart on what they were given
and report their version as a board does.

  1. all of them: round screens, then satellites, the hub last; each kind built once;
     each kept its new version because the app said it had heard it
  2. a satellite that comes back in another place on the hub
  3. the ones that cannot: not there, too old a firmware, a file for another board
  4. moving when it is all there: the rest goes on, and it restarts when told to
  5. a new version that does not work out, and a board that never comes back
  6. cancelled: while building, in the middle, and while it waits for its turn; and
     the hub away for a moment in the middle
  7. the build itself: what it runs, what it says when it fails, and that it stops
  8. the log calls the restart an update, not a fault
  9. a mount's Teensy, through the round screen in front of it: that one first, built for
     the place the Teensy named, and neither end mixes the two up

Run directly, or via tools/run_tests.sh with the rest.
"""
import hashlib
import logging
import os
import re
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))
sys.path.insert(0, str(REPO / "tools"))
from comms import fw_update as fu                                     # noqa: E402
from comms import fw_versions as fwv                                  # noqa: E402
from comms import protocol                                            # noqa: E402
from comms import updater as up                                       # noqa: E402
from comms.protocol import Cmd, Packet                                # noqa: E402
import fw_sim as sim                                                  # noqa: E402

fu.rig_password = lambda shared: sim.PASSWORD      # the boards' here, whatever this computer's own is
up.Updater.LEAVES_S = 0.2                   # these boards are gone at once, and back in 0.4 s
LINES = []
class Keep(logging.Handler):
    def emit(self, r): LINES.append(f"{r.levelname} {r.getMessage()}")
logging.getLogger().addHandler(Keep())
logging.getLogger().setLevel(logging.INFO)

NODE = {"hub": 0, "sat": 4, "amoled": 1, "teensy": 2}
KIND = {t: k for k, (t, _, _, _) in fwv.KINDS.items()}


class Mock:
    """A board: the receiver, what it runs, and how it behaves on a restart."""
    def __init__(self, target, who, addr, version=1, wireless=True, comes_back="new", back_addr=None):
        self.target, self.who, self.addr, self.version = target, who, addr, version
        self.wireless, self.comes_back, self.back_addr = wireless, comes_back, back_addr
        self.image, self.flags, self.away_until, self.kept, self.records = b"old!", 0, 0.0, 0, True
        self.teensy, self.wire, self.front = None, None, None
        self.chatty, self.lose_confirms = False, 0
        self.rx = self._new(False)

    def _new(self, trial):
        b = sim.Board(kind=KIND[self.target], mark=f"PTSFW1|{sim.MARK[self.target]}|", trial=trial,
                      password=None if self.target == "teensy" else sim.PASSWORD)
        b.WRITE_MS = 1
        return b

    def before(self, teensy, passes_on=True):
        """This round screen, with its Teensy behind it."""
        self.teensy, teensy.front = teensy, self
        if passes_on: self.pass_on()
        return self

    def pass_on(self):
        self.wire = sim.RoundScreen(self.teensy.rx, own=self.rx)
        self.flags |= fwv.FLAG_PASSES_ON

    def health(self):
        head = struct.pack(">BBIIIHHbBI", NODE[self.target], 3, 60, 8 << 20, 7 << 20, 10, 0, -50, 0, 0)
        tail = bytes(protocol.HEALTH_BRIDGE_TAIL_LEN) if self.target == "amoled" else b""
        rec  = struct.pack(">BHBI4s", KIND[self.target], self.version,
                           (fwv.FLAG_WIRELESS if self.wireless else 0) | self.flags, 5000, self.image)
        return head + tail + (rec if self.records else b"")

    def restarted(self, now):
        d = self.rx.flash()
        self.away_until = now + (0.4 if self.comes_back != "never" else 10**9)
        if self.comes_back == "new":
            self.image   = d[0xB0:0xB4] if not self.front else hashlib.sha256(d).digest()[:4]
            self.version = int(re.search(rb"PTSFW1\|\w+\|(\d+)\|", d)[1])
            self.flags   = fwv.FLAG_ON_TRIAL
            self.rx      = self._new(True)
            self.addr    = self.back_addr or self.addr
            if self.front:                       # it runs where that one was for
                self.ran_in = int.from_bytes(d[0x1014:0x1018], "little") >> 20 & 3
                self.flags |= fwv.FLAG_PLACE_2 if self.ran_in == 1 else fwv.FLAG_PLACE_1
        else:
            self.flags = fwv.FLAG_WENT_BACK
            self.rx    = self._new(False)
        if self.front:  self.front.wire.teensy = self.rx
        if self.teensy: self.pass_on()           # the new one can


class Rig:
    """The bridge as updater.py uses it, with the boards behind it."""
    def __init__(self, *boards):
        self.boards, self.cbs, self.sent = list(boards), [], []
        self.firmware = fwv.FirmwareWatch(fwv.Versions())
        self.lock, self.on, self.connected = threading.Lock(), True, True
        self.order = []
        threading.Thread(target=self._run, daemon=True).start()
        while len(self.firmware.boards()) < len([b for b in boards if b.away_until < 10**8]):
            time.sleep(0.01)

    def on_packet(self, cb): self.cbs.append(cb)

    def send(self, raw):
        assert self.connected, "sent without a hub: each one a warning in the log"
        r = protocol.PacketReader(); r.feed(raw); pkt, = r.packets()
        with self.lock:
            self.sent.append((pkt.mount_id, pkt.cmd))
            for b in self.boards:
                if b.addr == pkt.mount_id and time.monotonic() >= b.away_until and not b.front:
                    if b.lose_confirms and pkt.cmd == Cmd.FW_CTRL and pkt.payload[0] == fu.OP_CONFIRM:
                        b.lose_confirms -= 1
                        continue
                    (b.wire or b.rx).arrive(pkt.cmd, pkt.payload)

    def _run(self):
        t0 = time.monotonic(); beat = {}
        while self.on:
            now, out = time.monotonic(), []
            if not self.connected: time.sleep(0.001); continue
            with self.lock:
                for b in self.boards:
                    if now < b.away_until or b.front and now < b.front.away_until: continue
                    if not b.front:                      # a Teensy is stepped by what is before it
                        rx = b.wire or b.rx
                        rx.step(int((now - t0) * 1000))
                        out += [(b.addr, s) for s in rx.said]; rx.said.clear()
                        if b.chatty: out.append((b.addr, bytes(fu.STATE_LEN)))      # of itself: idle
                    if b.rx.get(sim.KEPT) and b.flags & fwv.FLAG_ON_TRIAL:
                        b.flags, b.kept = b.flags & ~fwv.FLAG_ON_TRIAL, b.kept + 1
                    if b.rx.get(sim.RESTARTS):
                        self.order.append(b.who); b.restarted(now); continue
                    if now - beat.get(b, 0) > 0.15:
                        beat[b] = now
                        self.firmware.note(b.who, b.addr, NODE[b.target], b.health(), now)
            for addr, s in out:
                for cb in self.cbs: cb(Packet(addr, 0, Cmd.FW_STATE, s))
            time.sleep(0.0005)


BUILDS = []
def build(target, stop):
    BUILDS.append(target)
    size = 9_000 if "-" in target else 40_000           # a Teensy's wire is slow, and so is this clock
    return fu.FwImage.of(sim.made(size, target=target, version=2, seed=len(BUILDS)), target)


def wait(until, what, limit=30.0):
    end = time.monotonic() + limit
    while not until():
        assert time.monotonic() < end, f"not in {limit:.0f} s: {what()}"
        time.sleep(0.01)

def update(rig, *names, updater=None):
    u = updater or up.Updater(rig, REPO, build)
    u.start([b for b in rig.firmware.boards() if not names or b.name in names])
    return u

def show(u): return lambda: {n: (j.state, j.note, j.fraction) for n, j in u._jobs.items()}


print("1. all of them:")
hub, foyer = Mock("hub", "hub", 0xFE), Mock("sat", "Foyer", 0xF1)
cams = [Mock("amoled", f"cam{n}", n) for n in (1, 2)]
rig = Rig(hub, foyer, *cams)
u = update(rig)
assert u.busy
wait(lambda: all(j.over for j in u._jobs.values()), show(u))
assert {j.state for j in u._jobs.values()} == {up.DONE}, show(u)()
assert rig.order == ["cam1", "cam2", "Foyer", "hub"], rig.order
assert BUILDS == ["amoled", "sat", "hub"], f"built {BUILDS}"
assert all(b.version == 2 and b.kept == 1 for b in rig.boards), \
    "a board was left on trial: it would have gone back by itself"
assert u.job("cam1 round screen").note == "runs version 2 now" and not u.busy
assert not [ln for ln in LINES if ln.startswith("WARN")], LINES
print(f"   {', '.join(rig.order)}: each on version 2, and it stays   OK")
rig.on = False


print("\n2. a satellite back in another place:")
rig = Rig(Mock("hub", "hub", 0xFE), Mock("sat", "Foyer", 0xF1, back_addr=0xF3))
u = update(rig, "satellite Foyer")
wait(lambda: u.job("satellite Foyer").over, show(u))
assert u.job("satellite Foyer").state == up.DONE and rig.boards[1].kept == 1, show(u)()
assert {a for a, _ in rig.sent} == {0xF1, 0xF3}
rig.on = False
print("   found again, and its new version kept   OK")


print("\n3. the ones that cannot:")
old, dumb = Mock("amoled", "cam3", 3, wireless=False), Mock("amoled", "cam4", 4)
dumb.records = False
rig = Rig(old, dumb, Mock("amoled", "cam5", 5), Mock("sat", "Hall", 0xF2))
u = update(rig, "cam3 round screen", "cam4 round screen")
wait(lambda: all(j.over for j in u._jobs.values()), show(u))
for n in (3, 4):
    assert u.job(f"cam{n} round screen").note == "its firmware cannot take an update without a cable yet"
assert not rig.sent, "something was sent to a round screen that would hand it to its Teensy"
gone = next(b for b in rig.firmware.boards() if b.name.startswith("cam5"))
rig.boards = [b for b in rig.boards if b.who != "cam5"]
rig.firmware._boards[1, 5].heard -= 60
u.start([gone]); wait(lambda: u.job(gone.name).over, show(u))
assert u.job(gone.name).note == "it is not there" and not rig.sent
u2 = up.Updater(rig, REPO, lambda t, s: fu.FwImage.of(sim.made(40_000, target="amoled"), t))
update(rig, "satellite Hall", updater=u2); wait(lambda: u2.job("satellite Hall").over, show(u2))
assert u2.job("satellite Hall").note == "the file is the firmware for amoled, not for sat" and not rig.sent
rig.on = False
print("   each said why, and nothing was sent to them   OK")


print("\n4. moving when it is all there:")
rig = Rig(Mock("amoled", "cam1", 1), Mock("amoled", "cam2", 2))
rig.boards[0].rx.set(sim.NOT_GO, fu.WHY_MOVING)
u = up.Updater(rig, REPO, build); u.GO_FOR_S = 1.5
update(rig, updater=u); one, two = (u.job(f"cam{n} round screen") for n in (1, 2))
wait(lambda: two.over, show(u))
assert two.state == up.DONE and one.state == up.READY and one.note == "it is moving", show(u)()
assert rig.boards[0].version == 1 and rig.order == ["cam2"] and not u.busy
rig.boards[0].rx.set(sim.NOT_GO, 0)
time.sleep(1.2)
assert rig.order == ["cam2"], "it restarted by itself, long after somebody pressed Update"
u.restart(one.name); wait(lambda: one.over, show(u))
assert one.state == up.DONE and rig.boards[0].version == 2 and rig.boards[0].kept == 1, show(u)()
rig.on = False
print("   the other one went on; it restarted when told   OK")


print("\n5. a version that does not work out:")
rig = Rig(Mock("amoled", "cam1", 1, comes_back="old"), Mock("amoled", "cam2", 2, comes_back="never"),
          Mock("amoled", "cam3", 3))
u = up.Updater(rig, REPO, build); u.BACK_WITHIN = 3.0
update(rig, updater=u); wait(lambda: all(j.over for j in u._jobs.values()), show(u))
notes = {n: (j.state, j.note) for n, j in u._jobs.items()}
assert notes["cam1 round screen"] == (up.FAILED, "the new version did not work out: it is back on version 1")
assert notes["cam2 round screen"] == (up.FAILED, "it has not been heard from since it restarted")
assert notes["cam3 round screen"][0] == up.DONE, notes
assert len([ln for ln in LINES if ln.startswith("WARNING UPDATE cam1 round screen: not done")]) == 1
rig.on = False
print("   back on the old one, never back; the third was done all the same   OK")


print("\n6. cancelled:")
rig = Rig(Mock("amoled", "cam1", 1), Mock("amoled", "cam2", 2), Mock("amoled", "cam3", 3))
def slow_build(target, stop):
    if stop.wait(1): raise up.BuildError("cancelled")
    return build(target, stop)
u = up.Updater(rig, REPO, slow_build); update(rig, updater=u)
a, b, c = (u.job(f"cam{n} round screen") for n in (1, 2, 3))
wait(lambda: a.state == up.BUILDING, show(u)); u.cancel(a.name); u.cancel(c.name)
wait(lambda: a.over, show(u), 2)
assert (a.state, a.note) == (up.FAILED, "cancelled")
wait(lambda: b.over and c.over, show(u))
assert b.state == up.DONE and (c.state, c.note) == (up.FAILED, "cancelled"), show(u)()
assert rig.order == ["cam2"], rig.order
for x in rig.boards: x.rx.WRITE_MS = 60                      # slow enough to catch in the middle
u = update(rig, "cam3 round screen"); c = u.job("cam3 round screen")
wait(lambda: 0.2 < c.fraction < 0.9, show(u)); u.cancel(c.name); wait(lambda: c.over, show(u), 2)
wait(lambda: rig.boards[2].rx.get(sim.STATE) == fu.ST_IDLE, show(u), 2)
assert c.note == "cancelled" and rig.boards[2].version == 1 and rig.boards[2].rx.get(sim.ARMED) == 0
u = update(rig, "cam3 round screen"); c = u.job("cam3 round screen")
wait(lambda: 0.2 < c.fraction < 0.9, show(u)); rig.connected = False; time.sleep(1.5); rig.connected = True
wait(lambda: c.over, show(u)); assert c.state == up.DONE, show(u)()
rig.on = False
print("   while building, waiting, and in the middle; nothing changed on those boards;\n"
      "   the hub away for a moment, and it went on   OK")


print("\n7. the build:")
with tempfile.TemporaryDirectory() as td:
    root = Path(td); (root / "tools").mkdir(); (root / "bin").mkdir()
    (root / "bin/arduino-cli").write_text("#!/bin/sh\n"); (root / "bin/arduino-cli").chmod(0o755)
    path = os.environ["PATH"]
    script = root / "tools/build.sh"
    os.environ.update(PATH=f"{root}/bin:{path}", SAT_NAME="Foyer", SAT_CH="1")
    out = root / ".build/sat"; out.mkdir(parents=True)
    (out / "esp32_satellite.ino.bin").write_bytes(sim.made(40_000, target="sat", version=7))
    script.write_text('echo "target $1, name [$SAT_NAME$SAT_CH]" > said.txt\n')
    img = up.build_firmware("sat", threading.Event(), root)
    assert img.version == 7 and (root / "said.txt").read_text() == "target sat, name []\n", \
        "a satellite's update was built with a name: every satellite would get it"
    out = root / ".build/teensy-2"; out.mkdir()
    (out / "teensy41_mount_ts3.ino.hex").write_bytes(sim.made(40_000, "teensy-2", version=3))
    script.write_text("true\n")
    img = up.build_firmware("teensy-2", threading.Event(), root)
    assert (img.version, img.place) == (3, 2)
    script.write_text("echo compiling\necho 'x.ino:7:3: error: no such thing'\necho more\nexit 1\n")
    try: up.build_firmware("sat", threading.Event(), root); raise SystemExit("a failed build passed")
    except up.BuildError as e: assert str(e) == "the build failed: x.ino:7:3: error: no such thing", e
    script.write_text("""echo "Error during build: Platform 'teensy:avr' not found: platform not installed"\nexit 1\n""")
    try: up.build_firmware("teensy-1", threading.Event(), root); raise SystemExit("built without its board package")
    except up.BuildError as e:
        assert str(e) == "this computer cannot build it: the board package teensy:avr is not installed (tools/setup.py installs it)", e
    script.write_text("sleep 8 & echo $! > child\nwait\n")
    stop = threading.Event(); threading.Timer(0.5, stop.set).start(); t = time.monotonic()
    try: up.build_firmware("sat", stop, root); raise SystemExit("a cancelled build passed")
    except up.BuildError as e: assert str(e) == "cancelled" and time.monotonic() - t < 3
    time.sleep(0.2)
    try: os.kill(int((root / "child").read_text()), 0); raise SystemExit("what the build started still runs")
    except ProcessLookupError: pass
    (root / "bin/arduino-cli").unlink(); os.environ["PATH"] = "/usr/bin:/bin"
    real = up.shutil.which
    up.shutil.which = lambda c, path=None: None
    try: up.build_firmware("sat", threading.Event(), root); raise SystemExit("built without a compiler")
    except up.BuildError as e: assert "arduino-cli is not installed" in str(e)
    up.shutil.which = real; os.environ["PATH"] = path
    del os.environ["SAT_NAME"], os.environ["SAT_CH"]
bat = (REPO / "tools/build.bat").read_text(encoding="utf-8", errors="replace")
assert ".build" in bat and all(f'"{t}"' in bat for t in ("amoled", "sat", "hub", "hubeth", "teensy", "teensyts4")), \
    "build.bat does not build what a Windows PC would ask it for"
print("   every satellite the same file; a failure in the compiler's words; stopped with all it began   OK")


print("\n8. in the log:")
from comms import bridge as bridge_mod                                # noqa: E402
from comms.bridge import Bridge                                       # noqa: E402
assert {int(Cmd.FW_CTRL), int(Cmd.FW_DATA)} <= bridge_mod._TX_QUIET_CMDS, \
    "a line for every piece, and a warning for each that is never ACKed"
br = Bridge(); br._node_state_save = lambda *a, **k: None; br._node_state_prev = {}
def report(node, addr, uptime, flags, version, image, reset=None):
    tail = bytes(protocol.HEALTH_BRIDGE_TAIL_LEN) if node == 1 else b""
    reset = reset if reset is not None else 2 if node == 2 else 3        # by its own software
    p = struct.pack(">BBIIIHHbBI", node, reset, uptime, 8 << 20, 7 << 20, 10, 0, -50, 0, 0) + tail + \
        struct.pack(">BHBI4s", {0: 1, 1: 4, 2: 6}[node], version, flags, 5000, image)
    br._note_node_health(Packet(addr, 1, Cmd.HEALTH, p))
for node, addr in ((1, 2), (0, 0xFE), (2, 3)):
    report(node, addr, 90_000, 1, 1, b"old!")
    LINES.clear()
    report(node, addr, 4, 1 | fwv.FLAG_ON_TRIAL, 2, b"new!")
    report(node, addr, 14, 1, 2, b"new!")
    assert not [ln for ln in LINES if "REBOOTED" in ln], LINES
    assert any("version 2" in ln and "on trial" in ln and "it was on version 1" in ln for ln in LINES), LINES
    LINES.clear()
    report(node, addr, 3, 1, 2, b"new!")                 # and a restart that was not one
    assert [ln for ln in LINES if "NODE REBOOTED" in ln], LINES
LINES.clear()                                            # a Teensy's reasons are its own
for reset, words in ((2, "SW(restart or crash)"), (0x80, "WDT(hung)"), (3, "POWERON + SW(restart or crash)")):
    report(2, 4, 90_000, 1, 2, b"new!", 1); LINES.clear()
    report(2, 4, 300, 1, 2, b"new!", reset)
    line, = [ln for ln in LINES if "NODE REBOOTED" in ln]
    assert f"reset reason: {words} |" in line, line
print("   an update is not a fault, and the next restart is; a Teensy's reason in its own words   OK")


print("\n9. a mount's Teensy:")
BUILDS.clear(); LINES.clear()
def teensy(n, next_place, **kw):
    t = Mock("teensy", f"cam{n}", n, **kw)
    t.flags = fwv.FLAG_PLACE_1 if next_place == 1 else fwv.FLAG_PLACE_2
    return t
t1, t2, t3 = teensy(1, 1), teensy(2, 2), teensy(3, 1)
r1, r2, r3 = (Mock("amoled", f"cam{n}", n).before(t, passes_on=n != 1) for n, t in ((1, t1), (2, t2), (3, t3)))
rig = Rig(Mock("hub", "hub", 0xFE), r1, t1, r2, t2, r3, t3)
r3.wire.not_go(fu.WHY_MOVING)
r2.chatty, r2.lose_confirms = True, 2      # it speaks of itself, while its Teensy has not heard yet
u = up.Updater(rig, REPO, build); u.GO_FOR_S = 1.5
# cam1's round screen is one from before it could pass anything on, and is asked for too.
names = ["cam1 round screen", "cam1 Teensy", "cam2 Teensy", "cam3 Teensy"]
update(rig, *names, updater=u)
wait(lambda: all(u.job(n).over or u.job(n).state == up.READY for n in names), show(u))
assert [u.job(n).state for n in names] == [up.DONE] * 3 + [up.READY], show(u)()
assert BUILDS == ["amoled", "teensy-1", "teensy-2"], f"built {BUILDS}"
assert rig.order == ["cam1", "cam1", "cam2"] and (t1.ran_in, t2.ran_in) == (1, 2)
assert (r1.version, t1.version, t2.version, t3.version, r2.version) == (2, 2, 2, 1, 1), "the wrong board of a mount"
assert (r1.kept, t1.kept, t2.kept, r2.kept) == (1, 1, 1, 0)
assert next(b.record.place for b in rig.firmware.boards() if b.name == "cam1 Teensy") == 2
assert u.job("cam3 Teensy").note == "it is moving" and t3.rx.get(sim.ARMED) == 0
r3.wire.not_go(0); u.restart("cam3 Teensy"); wait(lambda: u.job("cam3 Teensy").over, show(u))
assert u.job("cam3 Teensy").state == up.DONE and t3.version == 2, show(u)()
assert not [ln for ln in LINES if ln.startswith("WARN")], LINES
u = update(rig, "cam1 Teensy"); wait(lambda: u.job("cam1 Teensy").over, show(u))          # and again: by turns
assert u.job("cam1 Teensy").state == up.DONE and t1.ran_in == 2 and BUILDS[-1] == "teensy-2", show(u)()
rig.on = False
t4 = teensy(4, 1); rig = Rig(Mock("amoled", "cam4", 4).before(t4, passes_on=False), t4)
u = update(rig, "cam4 Teensy"); wait(lambda: u.job("cam4 Teensy").over, show(u))
assert u.job("cam4 Teensy").note == "the round screen in front of it has to have its new version first" and not rig.sent
rig.on = False
t5 = teensy(5, 1, comes_back="old"); rig = Rig(Mock("amoled", "cam5", 5).before(t5), t5)
u = update(rig, "cam5 Teensy"); wait(lambda: u.job("cam5 Teensy").over, show(u))
assert u.job("cam5 Teensy").note == "the new version did not work out: it is back on version 1", show(u)()
rig.on = False
print("   its round screen first, then through it, each for its place; not while it moves   OK")

print("\nALL CHECKS PASSED")
