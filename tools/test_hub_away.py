"""Without its hub the PC app says so, starts nothing, and comes back by itself.

2026-12-24: while the hub was away the window went on showing "Cam 1 connected" and
every camera as active.  A recall pressed then was dropped without a word, and its
button flashed as if the mount were moving, for as long as the hub was away.  An app
that was started before its hub never connected.  And when the hub came back, the first
camera to be heard was selected, whichever the operator had been on, so that the stick
drove another one.

The whole main window with its real link, and a stand-in hub on 127.0.0.1:

  1. the hub goes and comes back: what the window says, which cameras it shows as
     active, and that the selected one stays selected whoever is heard first;
  2. every button that starts something, pressed while the hub is away: nothing is
     sent, not later either, and the window says so.  SET does not stay armed;
  3. the E-STOP then, and once the hub is back;
  4. a hub that says nothing, over a connection that is still there;
  5. an app that is started before its hub, or without a port chosen for it;
  6. for how long it says so.  "Cam 1 connected" was still there days later (2026-12-29).
     News goes by itself, and what is wrong with the hub stays until it is put right.

The waiting times are cut to about a third.  Skips cleanly without PyQt6.  Run
directly, or via tools/run_tests.sh.
"""
import json, logging, os, pathlib, socket, struct, sys, tempfile, threading, time
from types import SimpleNamespace

REPO = pathlib.Path(__file__).resolve().parent.parent
try:
    import PyQt6  # noqa: F401
except ImportError:
    print("no PyQt6 — skipping the main window.")
    print("\nALL CHECKS PASSED")
    raise SystemExit(0)

HOME = pathlib.Path(tempfile.mkdtemp(prefix="hubaway-"))
(HOME / "Documents" / "PTS").mkdir(parents=True)
(HOME / "screen.json").write_text(json.dumps({"screens": [{
    "name": "big", "x": 0, "y": 0, "width": 1920, "height": 1200, "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": 1}]}))
os.environ["HOME"] = os.environ["USERPROFILE"] = str(HOME)
os.environ["QT_QPA_PLATFORM"] = f"offscreen:configfile={HOME / 'screen.json'}"
sys.path.insert(0, str(REPO / "pc_app"))

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from comms import bridge as B, locations, mount_manager as MM
from comms.protocol import Axis, Cmd, PacketReader, build_packet
from config import mount_config
from config.mount_config import AppConfig
from config.position_store import PositionStore
from motion import joystick
from ui import main_window
from ui.dialogs.find_limits_dialog import FindLimitsDialog
from ui.widgets.position_grid import MODE_MOVE

joystick._Reader.ensure_running = lambda self: None          # no process looking for controllers
mount_config.CONFIG_FILE = HOME / "config.json"              # not this PC's own settings
B.Bridge._node_state_path = staticmethod(lambda: HOME / "none" / "node_state.json")
opened = []
B._SerialTransport.__init__ = lambda self, *a: opened.append(a) or (_ for _ in ()).throw(OSError("no USB here"))
B.Bridge.RECONNECT_DELAY = 0.3
MM.HEARTBEAT_INTERVAL_MS, MM.HEARTBEAT_TIMEOUT_MS = 150, 1000
main_window.MainWindow.NO_ANSWER_S = 1.0
main_window.MainWindow.ESTOP_AGAIN_MS = 1500

RED, NOT_SENT = "#EF5350", "Not sent: no connection to the hub"
HUB_ID = 0xFE


class Log(logging.Handler):
    def __init__(self):
        super().__init__(); self.got = []
    def emit(self, r):
        self.got.append(r.getMessage())
    def take(self, *words):
        g, self.got = self.got, []
        return [l for l in g if any(x in l for x in words)]


log = Log()
logging.getLogger("comms").addHandler(log)
logging.getLogger("comms").setLevel(logging.INFO)
logging.getLogger("comms").propagate = False


class Hub:
    """Reports on itself, relays `mounts` 20 times a second, and answers for them."""
    STATUS = struct.pack(">BBBBHHBB", 0, 0xB8, 2, 2, 0x000F, 0x0001, 255, 255)   # positions 1-4

    def __init__(self, *mounts, port=0):
        self.mounts, self.mute, self.on, self.links, self.got = list(mounts), False, True, [], []
        self.door = socket.socket()
        self.door.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.door.bind(("127.0.0.1", port))
        self.door.listen(5)
        self.port = self.door.getsockname()[1]
        threading.Thread(target=self.let_in, daemon=True).start()

    def let_in(self):
        while self.on:
            try:
                link, _ = self.door.accept()
            except OSError:
                return
            self.links.append(link)
            for f in self.talk, self.hear:
                threading.Thread(target=f, args=(link,), daemon=True).start()

    def talk(self, link):
        n = 0
        try:
            while self.on:
                n = n + 1 & 0xFFFF
                if not self.mute:
                    link.sendall(build_packet(HUB_ID, Cmd.HUB_DIAG, bytes(15), seq=n) +
                                 b"".join(build_packet(m, Cmd.STATUS, self.STATUS, seq=n) for m in list(self.mounts)))
                time.sleep(0.05)
        except OSError:
            pass

    def hear(self, link):
        r = PacketReader()
        while True:
            try:
                data = link.recv(512)
            except OSError:
                return
            if not data:
                return
            r.feed(data)
            for p in r.packets():
                self.got.append(p)
                if p.mount_id in self.mounts and p.cmd != Cmd.PING and not self.mute:
                    try:
                        link.sendall(build_packet(p.mount_id, Cmd.ACK, struct.pack(">H", p.seq), seq=p.seq))
                    except OSError:
                        return

    def heard(self, *cmds):
        return [(p.mount_id, Cmd(p.cmd).name) for p in list(self.got) if p.cmd in cmds]

    def off(self):
        self.on = False
        self.door.close()
        for link in self.links:
            try:
                link.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


app = QApplication([])
app.setStyle("Fusion")


def wait(what, limit=15.0, say=""):
    """Until `what()` is so.  The limit is for a computer that is busy."""
    end = time.monotonic() + limit
    while not what():
        assert time.monotonic() < end, f"{say or 'it did not happen'}: {window()}"
        app.processEvents(); time.sleep(0.004)


def go_on(s):
    end = time.monotonic() + s
    while time.monotonic() < end:
        app.processEvents(); time.sleep(0.004)


def start_app(port=0, usb=None):
    global br, mm, w
    cfg = AppConfig()
    cfg.bridge_mode, cfg.bridge_host, cfg.bridge_tcp_port, cfg.bridge_port = \
        ("tcp" if usb is None else "serial"), "127.0.0.1", port, usb or ""
    cfg.mount(1).look_at_mode = cfg.mount(1).has_slider = True
    br = B.Bridge()
    mm = MM.MountManager(br)
    w = main_window.MainWindow(cfg, br, mm, PositionStore(), joystick.JoystickHandler())
    w._grid.set_look_at_mode(1, True)                # as cam1's own report does
    w._hub_timer.setInterval(100)
    w.show()


def stop_app():
    br.disconnect(); w._hub_timer.stop(); mm._hb_timer.stop(); w.hide()
    go_on(0.05)


link = lambda: w._conn_label.text().replace(str(PORT), "PORT").replace("\n", " ")
colour = lambda: w._conn_label.styleSheet().split("color:")[1][:7]
status = lambda: w._status_label.text()
status_colour = lambda: w._status_label.styleSheet().split("color:")[1][:7]
active = lambda: [m for m in range(1, 6) if not w._cam_containers[m]._overlay.isVisibleTo(w)]
flashing = lambda m: w._grid._target_slot[m]
window = lambda: f"label {link()!r}, active {active()}, selected {w._active_mount}, status line {status()!r}"
click = lambda b: QTest.mouseClick(b, Qt.MouseButton.LeftButton)
slot = lambda m, s: w._grid._buttons[(m, s)]
AWAY = "No hub at 127.0.0.1:PORT, trying again"

# ---- 1. the hub goes and comes back -------------------------------------------------------
print("1. the hub goes, and comes back:")
hub = Hub()
PORT = hub.port
start_app(PORT)
go_on(0.5)
assert (link(), colour()) == ("Hub: 127.0.0.1:PORT", "#4CAF50"), f"a hub, and no mount is on: {window()}"
hub.off()
wait(lambda: link() == AWAY, say="without a mount there is no word about the hub")
hub = Hub(port=PORT)
wait(lambda: link() == "Hub: 127.0.0.1:PORT (reconnected)")
hub.mounts = [1, 3]
wait(lambda: active() == [1, 3])
click(w._cam_btns[3])
click(slot(3, 1))
assert flashing(3) == 1, "a recall does not flash its button"
wait(lambda: hub.heard(Cmd.GOTO_SLOT) == [(3, "GOTO_SLOT")])
wait(lambda: flashing(3) is None)
assert w._active_mount == w._dispatcher.active_mount_id == 3 and status() == "", window()

log.take()
hub.off()
wait(lambda: not br.connected)
click(slot(3, 1))                                    # at once: cam3 is not grey yet
assert flashing(3) is None, "a recall that went nowhere flashes as if the mount moved"
assert NOT_SENT in status() and status_colour() == RED, window()
quiet = w._status_label.font()
wait(lambda: active() == [], say="cameras are shown as active without a hub")
assert (link(), colour(), w._active_mount) == (AWAY, RED, 3), window()
go_on(0.5)
assert (link(), colour(), w._active_mount) == (AWAY, RED, 3), f"and then: {window()}"
got = log.take("NOT SENT", "GREYED")
said, grey = [l for l in got if "NOT SENT" in l], [l for l in got if "GREYED" in l]
assert len(said) == 1 and said[0].endswith("NOT SENT to cam3, no connection to the hub: GOTO_SLOT, position 2"), \
    f"the log has no word of the recall: {said}"
assert len(grey) == 2 and all("The PC has no connection to the hub, so this is not cam" in l for l in grey), grey
print("   the cameras grey, the label says 'No hub at …, trying again'     OK")
print("   a recall is not sent, its button stays dark, and it says so      OK")

hub = Hub(port=PORT)                                 # and no mount yet
wait(lambda: br.connected)
wait(lambda: link() == "Hub: 127.0.0.1:PORT (reconnected)")
assert status() == "", f"it still says what was not sent: {window()}"
go_on(1.5)
assert "Hub: 127.0.0.1:PORT" in link(), f"a hub without a mount is no trouble: {window()}"
hub.mounts.append(1)
wait(lambda: active() == [1])
go_on(0.3)
assert w._active_mount == w._dispatcher.active_mount_id == 3, \
    f"cam1 was heard first, and the stick drives cam{w._dispatcher.active_mount_id} now"
hub.mounts.append(3)
wait(lambda: active() == [1, 3])
assert (link(), w._active_mount) == ("Cam 3 connected", 3), window()
assert not hub.heard(Cmd.GOTO_SLOT), "the recall was sent when the hub was back"
print("   back: cam1 is heard first, and cam3 stays selected               OK")

# ---- 2. what is pressed meanwhile ----------------------------------------------------------
print("\n2. pressed while the hub is away:")
w._store.set_label(3, 1, "Lectern")
log.take()
hub.off()
wait(lambda: not br.connected)
queued = br._tx_queued_count


def pressed(what, *buttons):
    w._status_label.setText("")
    for b in buttons:
        b() if callable(b) else click(b)
    assert status() == w._not_sent_said and NOT_SENT in status(), f"{what}: it does not say that it was not sent: {window()}"


pressed("SET, position 6", w._set_btn, slot(3, 5))
assert not w._set_armed and w._grid._mode == MODE_MOVE, \
    "SET is still armed: the next recall, once the hub is back, would store over that position"
pressed("Clear, position 2", w._clear_mode_btn, slot(3, 1))
assert w._store.get_label(3, 1) == "Lectern", "the name went, and the position is still there"
pressed("Clear, the whole of cam3", w._cam_btns[3])
assert w._store.get_label(3, 1) == "Lectern", "the names went, and the positions are still there"
assert not w._clear_mode and w._cam_btns[3].text() != "Clear", "Clear is still on"
pressed("Run", w._run_mode_btn, w._cam_btns[3])
assert not w._run_states[3]["active"], "a run is shown that nobody has started"
w._run_states[3]["active"] = True                    # one that the app itself drives
pressed("Stop", w._cam_btns[3])
assert not w._run_states[3]["active"], "the run goes on when the hub is back"
click(w._run_mode_btn)
pressed("a subject", slot(1, 0))
assert w._active_la_subject[1] == -1, "a subject is shown as selected"
pressed("SET, a subject", w._set_btn, slot(1, 4))
assert not w._calib_popups and not w._set_armed, "teaching a subject has begun, without the mount"
pressed("homing", lambda: mm.send_find_home(3, Axis.SLIDER, 40, 25))
limits = FindLimitsDialog(3, mm, Axis.ZOOM, stall_threshold=60, parent=w)
pressed("Find Limits", limits._action_btn)
assert "Not started" in limits._status.text(), limits._status.text()
pressed("the stick", *[lambda: mm.send_jog(3, 100, 0, 0, 0)] * 30)
said = [l.split("NOT SENT to ")[1].replace(", no connection to the hub", "") for l in log.take("NOT SENT")]
assert said == ["cam3: STORE_POS, position 6", "cam3: CLEAR_POS, position 2", "cam3: CLEAR_POS, every position",
                "cam3: START_RUN", "cam3: JOG", "cam1: subject 1", "cam1: ADD_SUBJECT_START, subject 5",
                "cam3: FIND_HOME", "cam3: FIND_LIMITS"], f"one line in the log for each: {said}"
st = mm.state(1)
st.look_at_mode, st.look_at_status = True, SimpleNamespace(subject_id=2)
mm.send_jog(1, 100, 0, 0, 0)
assert st.look_at_status.subject_id == 2, "the stick lets go of a subject that the mount still holds"
w._status_label.setText(""); log.take()
mm.send_get_config(3); mm.send_get_status(3)         # nobody pressed anything
assert status() == "" and not log.take("NOT SENT"), f"it says so of its own questions: {window()}"
assert br._tx_queued_count == queued, "something is waiting to be sent"
w._names.set_position_name(3, 2, "Piano")            # a name is not a move: it may be late
hub = Hub(1, 3, port=PORT)
wait(lambda: active() == [1, 3])
wait(lambda: hub.heard(Cmd.NAME_SET), say="a name that was given meanwhile did not reach the hub")
go_on(0.5)
late = {n for _, n in hub.heard(*Cmd) if n not in ("PING", "NAME_SET", "LOCATION") and "GET" not in n.split("_")}
assert not late, f"sent when the hub was back: {late}"
assert {bytes(p.payload) for p in hub.got if p.cmd == Cmd.LOCATION} == {bytes([locations.OP_ASK])}, \
    "of the locations it only asks"
assert status() == "" and w._active_mount == 3, window()
print("   recall, store, clear, run, subjects, homing, the stick: nothing")
print("   is sent, not later either, and it says so                        OK")
print("   SET and Clear do not stay on, and names stay                     OK")
print("   the log has one line for each command                            OK")

# ---- 3. the E-STOP ---------------------------------------------------------------------------
print("\n3. the E-STOP:")
click(limits._action_btn)
wait(lambda: hub.heard(Cmd.FIND_LIMITS))
log.take()
hub.off()
wait(lambda: not br.connected)
click(limits._action_btn)
assert "NOT STOPPED" in limits._status.text() and "E-STOP NOT SENT" in status(), limits._status.text()
limits._on_close(); limits._on_close()
w._status_label.setText("")
click(w._estop_btn)
assert "E-STOP NOT SENT" in status() and status_colour() == RED, window()
loud = w._status_label.font()
assert loud.bold() and not quiet.bold() and loud.pixelSize() > quiet.pixelSize(), \
    f"an E-STOP that was not sent looks like any other message: {loud.pixelSize()} px against {quiet.pixelSize()}"
mm.send_jog(3, 100, 0, 0, 0)
assert "E-STOP NOT SENT" in status(), f"what the stick could not send took its place: {window()}"
assert len(log.take("NOT SENT to cam3, no connection to the hub: JOG")) == 1, "the log leaves out the second time"
hub = Hub(1, 3, port=PORT)
wait(lambda: "The hub is back" in status() and "press E-STOP again" in status())
go_on(0.3)
assert not hub.heard(Cmd.E_STOP), "it was sent late"
click(w._estop_btn)
wait(lambda: hub.heard(Cmd.E_STOP))
assert status() == "", f"it was sent, and: {window()}"
hub.off()
wait(lambda: not br.connected)
click(w._estop_btn)
hub = Hub(1, 3, port=PORT)
wait(lambda: "press E-STOP again" in status())
hub.off()
wait(lambda: link() == AWAY)
assert status() == "", f"the hub is gone again, and: {window()}"
mm.send_jog(3, 100, 0, 0, 0)
assert NOT_SENT in status(), window()
click(w._estop_btn)
w._config.bridge_tcp_port = PORT                     # OK in Config finds the hub
hub = Hub(1, 3, port=PORT)
w._connect_bridge()
assert br.connected and "press E-STOP again" in status() and link() == "Hub: 127.0.0.1:PORT", window()
wait(lambda: status() == "", say="the advice stays for good")
hub.off()
wait(lambda: not br.connected)
mm.send_jog(3, 100, 0, 0, 0)
hub = Hub(1, 3, port=PORT)
w._connect_bridge()
assert br.connected and status() == "", f"OK in Config, the hub is there, and: {window()}"
print("   not sent, and it says so; never sent late; once the hub is back,")
print("   for a while: press it again                                      OK")

# ---- 4. a hub that says nothing ---------------------------------------------------------------
print("\n4. the hub says nothing, and the connection is still there:")
wait(lambda: active() == [1, 3])
hub.got.clear()
hub.mute = True
wait(lambda: link() == "No answer from the hub at 127.0.0.1:PORT")
wait(lambda: active() == [])
assert br.connected and colour() == RED and w._active_mount == 3, window()
click(w._estop_btn)
wait(lambda: hub.heard(Cmd.E_STOP))
assert "E-STOP sent, but" in status() and "does not answer" in status(), window()
hub.mounts = [1]
hub.mute = False
wait(lambda: active() == [1])
go_on(0.3)
assert link() == "Cam 1 connected" and "press E-STOP again" in status(), window()
assert w._active_mount == 3, "cam1 was heard first, and is selected now"
hub.mounts = [1, 3]
wait(lambda: active() == [1, 3])
print("   'No answer from the hub at …', and the E-STOP says that too      OK")
stop_app(); hub.off()

# ---- 5. started before the hub -----------------------------------------------------------------
print("\n5. started before its hub:")
for pick, selected in ((None, 1), (3, 3)):
    log.take()
    hub = Hub(); PORT = hub.port; hub.off()          # a port where nobody is
    start_app(PORT)
    assert (link(), colour()) == (AWAY, RED), f"at the start: {window()}"
    go_on(1.0)
    assert (link(), colour(), active(), status()) == (AWAY, RED, [], ""), f"and then: {window()}"
    if pick:
        click(w._cam_btns[pick])
    hub = Hub(port=PORT)
    wait(lambda: br.connected, say="it never connects")
    wait(lambda: link() == "Hub: 127.0.0.1:PORT")
    hub.mounts.append(1)
    wait(lambda: active() == [1])
    go_on(0.3)
    assert w._active_mount == selected, window()
    hub.mounts.append(3)
    wait(lambda: active() == [1, 3])
    assert w._active_mount == selected, window()
    assert not log.take("NOT SENT"), "it says that something was not sent, and nobody pressed anything"
    hub.off()                                        # and later, whoever is heard first
    wait(lambda: not br.connected and active() == [])
    hub = Hub(port=PORT)
    wait(lambda: link() == "Hub: 127.0.0.1:PORT (reconnected)")
    hub.mounts.append(4 - selected)
    wait(lambda: active() == [4 - selected])
    go_on(0.3)
    assert w._active_mount == selected, f"cam{4 - selected} was heard first, and is selected now"
    stop_app(); hub.off()
print("   it says so, and connects when the hub is there                   OK")
print("   it selects the first camera, or the one that was picked          OK")
start_app(usb="")
assert (link(), colour()) == ("No USB port chosen for the hub, see Config", RED), window()
go_on(1.0)
assert link().startswith("No USB port chosen") and not opened, f"it tries {opened}"
stop_app()
print("   no USB port chosen: it says where to                             OK")

# ---- 6. for how long -----------------------------------------------------------------------------
print("\n6. for how long it says so:")
assert main_window.MainWindow.RESULT_MS == 30_000, "half a minute, as the user asked"
main_window.MainWindow.RESULT_MS = 250
said = []


def news(text):
    """It says that, and after a while nothing.  What it said is kept: a busy computer can
    let the whole of it go by between two looks."""
    said.clear()
    wait(lambda: text in said, say=f"it never says {text!r}")
    wait(lambda: link() == "", say=f"{text!r} is there for good")


def stays(text):
    wait(lambda: link() == text, say=f"it does not say {text!r}")
    go_on(0.8)
    assert (link(), colour()) == (text, RED), f"it says {text!r} for a while only: {window()}"


def busy(what):
    """As `wait`, and the window hears of nothing meanwhile."""
    end = time.monotonic() + 15
    while not what():
        assert time.monotonic() < end, "it did not happen"
        time.sleep(0.004)


hub = Hub()
PORT = hub.port
start_app(PORT)
assert link() == "Hub: 127.0.0.1:PORT", window()
wait(lambda: link() == "", say="'Hub: …' is there for good")
say = w._conn_label.say
w._conn_label.say = lambda text, *a, **k: (said.append(text.replace(str(PORT), "PORT")), say(text, *a, **k))
hub.mounts.append(1)
news("Cam 1 connected")
hub.mounts.clear()
news("Cam 1 disconnected")
print("   'Hub: …', 'Cam 1 connected', 'Cam 1 disconnected': for a while   OK")
hub.mute = True
stays("No answer from the hub at 127.0.0.1:PORT")
hub.mute = False
news("Hub: 127.0.0.1:PORT")
hub.mounts.append(3)
wait(lambda: "Cam 3 connected" in said)
hub.off()                                            # and the end of that news is still to come
stays(AWAY)
hub = Hub(port=PORT)
news("Hub: 127.0.0.1:PORT (reconnected)")
hub.mounts.append(4)                                 # it comes on, and the hub goes:
busy(lambda: mm.state(4).connected)                  # the window hears of both at once
hub.off()
busy(lambda: not br.connected)
stays(AWAY)
stop_app()
start_app(usb="")
stays("No USB port chosen for the hub, see Config")
stop_app()
print("   what is wrong with the hub: until it is put right, and no news")
print("   covers it, not even of a camera that came on as the hub went     OK")

print("\nALL CHECKS PASSED")
