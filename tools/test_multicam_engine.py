"""The multicam tracker's engine and web page, with a pretend detector.

WHAT THIS TEST IS PROTECTING.

  watch only             a detection round, picks, releases, setting changes
                         and every page request run without the PC app's comms
                         package ever being loaded: nothing in the tracker can
                         reach the hub
  each window looked at  every PTS camera's window cut out exactly, minus
                         its border; windows of one size go together in one
                         call, at their own width (960 large, 480 small at
                         1080p); each camera given its own window's people;
                         with the rig's layout, Preview and Program never
                         handed to the detector at all
  the page's requests    the state waits for a new round and wakes the moment
                         one comes, or answers after its wait with what there
                         is; a round's picture is that round's, as a JPEG, at
                         the width asked; a pick, a release or a setting shows
                         at once, without waiting for a round; a bad setting
                         is refused and changes nothing; settings are kept in
                         the file
  starts at once         listening without first looking up this machine's
                         DNS name, which held the port deaf for 35 s on the
                         dev Mac
  only its own page      a POST without the page's header or not JSON is
                         refused, so another site in the same browser cannot
                         press the buttons; a host name nobody gave it is
                         refused; an over-long request is refused
  the detector           several pictures in one call give one list each, in
                         order; a failed call, or one that answers for the
                         wrong number of pictures, gives every picture an empty
                         list, never another's people; the device goes with
                         every call only when one was given, so the PC app's
                         calls are as they were

Run directly, or via tools/run_tests.sh with the rest.
"""
import http.client
import json
import pathlib
import sys
import tempfile
import threading
import time
import types

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "pc_app"))

import cv2                                        # noqa: E402
import numpy as np                                # noqa: E402

import multicam.server as srv_mod                 # noqa: E402
from cv.tracker import Person                     # noqa: E402
from multicam.engine import Engine, imgsz_for     # noqa: E402
from multicam.layout import Config, windows       # noqa: E402

BORDER = 250                                      # the multiview's border pixels

def multiview(split):
    """A multiview: each window filled with its own shade, its border 250.
    Returns the frame, and which window each shade is."""
    frame = np.zeros((1080, 1920, 3), np.uint8)
    shade_of = {}
    for w in windows(1920, 1080, split):
        shade = 10 * (w.index + 1)
        frame[w.y:w.y + w.h, w.x:w.x + w.w] = shade
        frame[w.y:w.y + 2, w.x:w.x + w.w] = BORDER
        frame[w.y + w.h - 2:w.y + w.h, w.x:w.x + w.w] = BORDER
        frame[w.y:w.y + w.h, w.x:w.x + 2] = BORDER
        frame[w.y:w.y + w.h, w.x + w.w - 2:w.x + w.w] = BORDER
        shade_of[shade] = w.index
    return frame, shade_of


# Most of this runs on a 7 views, three cameras large and two small, so that
# both sizes are exercised; the rig's own layout is checked in section 1.
cfg = Config()
cfg.update({"split": [False, False, False, True],
            "cameras": {"0": 1, "1": 2, "2": 3, "3": 4, "4": 5}})
FRAME, SHADE = multiview(cfg.split)


class FakeDetector:
    available = True
    device = "test"
    model_name = "fake-pose.pt"

    def __init__(self, shade_of):
        self.shade_of = shade_of
        self.calls = []
        self.seen = []                            # the windows handed over
        self.people = {}                          # window index -> its people

    def detect_people_many(self, frames, imgsz=None):
        self.calls.append(([f.shape for f in frames], imgsz))
        out = []
        for f in frames:
            assert f.flags["C_CONTIGUOUS"], "a window was handed over as a view, not a copy"
            assert BORDER not in np.unique(f), "the window's border was handed to the detector"
            win = self.shade_of[int(f[f.shape[0] // 2, f.shape[1] // 2, 0])]
            self.seen.append(win)
            out.append(list(self.people.get(win, [])))
        return out


class FakeSource:
    name = "test pictures"
    fps = 25.0
    error = ""


def person(hx, hy, w=100, h=300):
    return Person((int(hx - w / 2), int(hy - 20), w, h), (float(hx), float(hy)), "face")


tmp = tempfile.TemporaryDirectory()
cfg_path = pathlib.Path(tmp.name) / "multicam.json"
det = FakeDetector(SHADE)
engine = Engine(cfg, FakeSource(), det, cfg_path=cfg_path)

# ---- 1. each window looked at -----------------------------------------------------
print("1. each window:")
det.people = {0: [person(300, 150), person(700, 160)], 3: [person(200, 90, 40, 120)]}
rid = engine.run_round(FRAME, time.monotonic())
shapes = sorted(det.calls, key=lambda c: -c[1])
assert shapes == [([(532, 952, 3)] * 3, 960), ([(262, 472, 3)] * 2, 480)], \
    f"windows were not sent together by size, at their own width: {det.calls}"
assert imgsz_for(952) == 960 and imgsz_for(472) == 480 and imgsz_for(100) == 320 \
    and imgsz_for(4000) == 960
snap = engine.wait_state(0, 0.1)
by_cam = {c["cam"]: c for c in snap["cams"]}
assert [len(by_cam[c]["people"]) for c in (1, 2, 3, 4, 5)] == [2, 0, 0, 1, 0], \
    f"a camera was given another window's people: {[len(by_cam[c]['people']) for c in (1, 2, 3, 4, 5)]}"
assert by_cam[1]["rect"] == [4, 4, 952, 532] and by_cam[4]["large"] is False
assert snap["status"]["watch_only"] is True and snap["round"] == rid == 1
json.dumps(snap)
print("   cut out exactly, border off; together by size at 960 and 480;\n"
      "   each camera given its own window's people   OK")

rig = Config()                                     # the rig's layout, the default
frame10, shades10 = multiview(rig.split)
d10 = FakeDetector(shades10)
Engine(rig, FakeSource(), d10).run_round(frame10)
assert d10.calls == [([(262, 472, 3)] * 5, 480)] and sorted(d10.seen) == [2, 3, 4, 5, 6], \
    f"with the rig's layout the detector was handed windows {sorted(d10.seen)} — " \
    "Preview and Program (windows 1 and 2) must never be, and every PTS camera's must"
print("   the rig's layout: the five PTS cameras' windows, never Preview or Program   OK")

# ---- 2. the page's requests ---------------------------------------------------------
print("\n2. the page's requests:")
srv_mod.STATE_WAIT_S = 0.4
import socket                                       # noqa: E402
_getfqdn = socket.getfqdn


def _no_dns_lookup(*a):
    raise AssertionError("the server looked up this machine's DNS name before listening — "
                         "35 s with the port bound and every browser hanging, on the dev Mac")


socket.getfqdn = _no_dns_lookup
try:
    server = srv_mod.serve(engine, "127.0.0.1", 0)
finally:
    socket.getfqdn = _getfqdn
port = server.server_address[1]
threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()


def req(method, path, body=None, headers=None, host=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {"Host": host or f"127.0.0.1:{port}"}
    if body is not None and headers is None:
        h.update({"Content-Type": "application/json", "X-PTS": "1"})
    h.update(headers or {})
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    out = r.status, dict(r.getheaders()), r.read()
    c.close()
    return out


def state(after=0):
    code, _, data = req("GET", f"/api/state?after={after}")
    assert code == 200, code
    return json.loads(data)


code, hdr, page = req("GET", "/")
assert code == 200 and "text/html" in hdr["Content-Type"] and b"Watch only" in page
t0 = time.monotonic()
s = state(after=1)
waited = time.monotonic() - t0
assert s["round"] == 1 and 0.3 <= waited < 2.0, \
    f"with no new round the state did not wait its time and answer ({waited:.2f} s)"
got = {}
th = threading.Thread(target=lambda: got.update(s=state(after=1), t=time.monotonic()))
t0 = time.monotonic()
th.start()
time.sleep(0.1)
engine.run_round(FRAME, time.monotonic())
th.join()
assert got["s"]["round"] == 2 and got["t"] - t0 < 0.35, \
    f"a waiting page was not woken by the new round ({got['t'] - t0:.2f} s)"
print("   waits for a new round, wakes when one comes, else answers after its wait   OK")

code, hdr, jpg = req("GET", "/api/frame?round=2")
img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
assert code == 200 and hdr["Content-Type"] == "image/jpeg" and hdr["X-Round"] == "2" \
    and img.shape == (1080, 1920, 3), (code, hdr, None if img is None else img.shape)
assert abs(int(img[540 + 270, 960 + 240, 0]) - int(FRAME[540 + 270, 960 + 240, 0])) < 8, \
    "the picture is not the round's frame"
code, hdr, jpg = req("GET", "/api/frame?round=2&w=960")
assert cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR).shape == (540, 960, 3)
code, hdr, _ = req("GET", "/api/frame?round=999")
assert code == 200 and hdr["X-Round"] == "2", "a round gone did not give the latest"
print("   a round's picture, as a JPEG, at the width asked; a round gone gives the latest   OK")

r_before = state()["round"]
code, _, data = req("POST", "/api/pick", {"cam": 1, "x": 300, "y": 250})
assert code == 200 and json.loads(data)["ok"]
s = state(after=r_before)
c1 = {c["cam"]: c for c in s["cams"]}[1]
assert s["round"] > r_before and c1["state"] == "following" and c1["picked"] == 0, \
    "a pick did not show until the next detection round"
code, _, data = req("POST", "/api/pick", {"cam": 1, "x": 900, "y": 500})
assert json.loads(data) == {"ok": False, "message": "Nobody there"}
code, _, data = req("POST", "/api/follow", {"cam": 4})
assert json.loads(data)["ok"]
code, _, data = req("POST", "/api/follow", {"cam": 2})
assert json.loads(data)["ok"] is False and "Nobody" in json.loads(data)["message"]
code, _, data = req("POST", "/api/release", {"cam": 1})
s = state()
assert [c["state"] for c in s["cams"]] == ["idle", "idle", "idle", "following", "idle"], \
    [c["state"] for c in s["cams"]]
req("POST", "/api/release", {})
assert all(c["state"] == "idle" for c in state()["cams"]), "Release all left a camera following"
print("   pick, Follow centre and Release show at once; nobody there says so   OK")

code, _, data = req("POST", "/api/config", {"hold": 0.1, "label_strip": 0.1})
assert code == 200 and json.loads(data)["config"]["hold"] == 0.1
assert json.loads(cfg_path.read_text())["hold"] == 0.1, "the setting was not kept in the file"
engine.run_round(FRAME, time.monotonic())
assert {c["cam"]: c for c in state()["cams"]}[1]["rect"] == [4, 4, 952, int(532 * 0.9)]
before = cfg_path.read_text()
code, _, data = req("POST", "/api/config", {"hold": 0.05, "cameras": {"0": 9}})
assert code == 400 and engine.cfg.hold == 0.1 and cfg_path.read_text() == before, \
    "a refused setting changed something"
req("POST", "/api/pick", {"cam": 2, "x": 1, "y": 1})
req("POST", "/api/follow", {"cam": 4})
code, _, data = req("POST", "/api/config", {"split": [False, False, False, False]})
j = json.loads(data)
assert j["ok"] and j["message"] == "PTS 5 has no window in this layout", j
s = state()
assert [c["cam"] for c in s["cams"]] == [1, 2, 3, 4] and len(s["windows"]) == 4 \
    and all(c["state"] == "idle" for c in s["cams"]), \
    "the new layout did not show at once, or a camera kept following in a changed window"
print("   settings kept; a bad one refused and nothing changed; a new layout shows\n"
      "   at once, says which camera lost its window, and lets every camera go   OK")

# ---- 3. only its own page -------------------------------------------------------------
print("\n3. only its own page:")
for hdrs in ({"Content-Type": "text/plain"}, {"Content-Type": "application/json"},
             {"Content-Type": "text/plain", "X-PTS": "1"}):
    code, _, _ = req("POST", "/api/release", b"{}", headers=hdrs)
    assert code == 403, f"a POST with {hdrs} was accepted"
code, _, _ = req("POST", "/api/release", b"x" * 70000,
                 headers={"Content-Type": "application/json", "X-PTS": "1"})
assert code == 413
for host, ok in (("evil.example", False), ("evil.example:8770", False),
                 ("localhost:8770", True), ("192.168.1.20:8770", True),
                 ("[::1]:8770", True), ("studio.local:8770", True)):
    code, _, _ = req("GET", "/", host=host)
    assert (code == 200) == ok, f"Host {host}: {code}"
print("   no X-PTS header or not JSON: refused; too long: refused;\n"
      "   a strange host name: refused   OK")

server.shutdown()
server.server_close()

# ---- 4. watch only -------------------------------------------------------------------
print("\n4. watch only:")
import importlib                                    # noqa: E402
importlib.import_module("multicam.__main__")        # everything the program itself imports
loaded = sorted(m for m in sys.modules if m == "comms" or m.startswith("comms.")
                or m == "motion" or m.startswith("motion."))
assert not loaded, f"the tracker loaded the PC app's hub code: {loaded}"
print("   nothing from the PC app's comms or motion packages was loaded   OK")

# ---- 5. the detector -----------------------------------------------------------------
print("\n5. the detector:")


class _Box:
    def __init__(self, xyxy):
        self.xyxy = [types.SimpleNamespace(tolist=lambda v=xyxy: list(v))]


class _Result:
    def __init__(self, boxes):
        self.boxes = [_Box(b) for b in boxes]
        self.keypoints = None


calls = []
answer = {"mode": "ok"}


class FakeYOLO:
    def __init__(self, name):
        self.name = name

    def __call__(self, frames, **kw):
        calls.append((frames, kw))
        if answer["mode"] == "fail":
            raise RuntimeError("out of memory")
        many = frames if isinstance(frames, list) else [frames]
        res = [_Result([(i * 10, 0, i * 10 + 5, 9)]) for i in range(len(many))]
        return res[:-1] if answer["mode"] == "short" else res


real_ultralytics = sys.modules.get("ultralytics")
sys.modules["ultralytics"] = types.SimpleNamespace(YOLO=FakeYOLO)
try:
    import cv.tracker as trk
    plain = trk.PersonDetector(imgsz=320)
    plain.detect_people(np.zeros((90, 160, 3), np.uint8))
    assert calls and all("device" not in kw for _, kw in calls), \
        f"with no device given, a call carried one: {[kw for _, kw in calls]}"
    assert plain.device == ""
    calls.clear()
    d = trk.PersonDetector(imgsz=320, device="mps")
    frames = [np.full((90, 160, 3), i, np.uint8) for i in range(3)]
    out = d.detect_people_many(frames, imgsz=960)
    assert all(kw.get("device") == "mps" for _, kw in calls), "the device did not go with every call"
    assert len(calls) == 2 and isinstance(calls[-1][0], list) and len(calls[-1][0]) == 3 \
        and calls[-1][1]["imgsz"] == 960, "three pictures were not one call at the size asked"
    assert [[p.bbox for p in ppl] for ppl in out] == [[(0, 0, 5, 9)], [(10, 0, 5, 9)], [(20, 0, 5, 9)]], \
        f"not one list per picture, in order: {out}"
    for mode in ("fail", "short"):
        answer["mode"] = mode
        assert d.detect_people_many(frames) == [[], [], []], \
            f"a {mode} call did not give every picture an empty list"
    answer["mode"] = "ok"
    n = len(calls)
    assert d.detect_people_many([]) == [] and len(calls) == n
finally:
    if real_ultralytics is not None:
        sys.modules["ultralytics"] = real_ultralytics
    else:
        del sys.modules["ultralytics"]
print("   one call for several pictures, a list each, in order; a failed or short\n"
      "   answer gives empty lists; the device only when given   OK")

tmp.cleanup()
print("\nALL CHECKS PASSED")
