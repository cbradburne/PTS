"""CV Track gets back the library that follows a person, whatever pip has done to it.

On the iMac on 2026-12-25 people had their blue boxes and a click on one did nothing:
ultralytics had brought the plain OpenCV along, over the one that has the trackers.

  1. The real pip, in Pythons made for this and thrown away, with packages made up here
     (no internet, and nothing of this computer's own is touched):
       the plain one on top      the trackers come back, and OpenCV keeps its version
       no ultralytics            it is installed first, then the trackers once more
       nothing at all            both, and no OpenCV newer than the app was tried with
       pip thinks it is there    and the folder is gone: installed all the same
       broken                    the app starts without it, and it is repaired
       no internet, not on offer, still not found, does not load: it says why
       the app closed meanwhile  pip goes on to the end
     Another process is always the first to load it: a Mac checks a new library for five
     seconds then, and the app would stand still that long, its E-STOP too.
  2. When cv2 is loaded: at the start if all is well, and else not before it has been put
     right.  Windows lets nobody replace a file that is in use.
  3. A Mac with an Intel chip: its last torch wants an older numpy, and with a newer Python
     than it knows pip searches for minutes and gives up in riddles.  So it says so at once.

The question it asks is test_cv_library_prompt.py.  Run directly, or via tools/run_tests.sh.
"""
import ast
import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import venv
import zipfile

REPO = pathlib.Path(__file__).resolve().parent.parent
APP = REPO / "pc_app"

# ---- In one of the Pythons made below --------------------------------------------
# argv: --in-there <what>.  It says what came of it in one line of JSON.
if "--in-there" in sys.argv:
    sys.path.insert(0, str(APP))
    from cv import libraries as lib
    what = sys.argv[-1]
    lib.load()
    said = {"loaded": "cv2" in sys.modules, "path": "/half/way" in sys.path, "missing": lib.missing(), "opencv": lib.opencv()}
    if what != "look":
        i = lib.Install(get=what != "only try")
        if what == "closed":                               # the app, in the middle of it, with its terminal
            os.killpg(0, signal.SIGTERM) if hasattr(os, "killpg") else os._exit(0)
        steps, since = [i.library], time.monotonic()
        while i.look() == lib.RUNNING and time.monotonic() - since < 20:
            if i.library and i.library != steps[-1]:
                steps.append(i.library)
            time.sleep(0.02)
        who = pathlib.Path(importlib.util.find_spec("cv2").origin).parent / "who.txt"
        said |= {"state": i.state, "why": i.why, "steps": steps, "now": lib.missing(), "then": lib.opencv(),
                 "command": i.command, "tried": who.exists() and str(os.getpid()) not in who.read_text().split(),
                 "left": [p.name for p in pathlib.Path(tempfile.gettempdir()).glob("pts-pip-*")]}
        if i.state == lib.DONE:
            import cv2
            said["tracker"] = getattr(cv2.legacy, "TrackerMOSSE_create", str)()
    print(json.dumps(said))
    raise SystemExit(0)

TMP = pathlib.Path(tempfile.mkdtemp(prefix="cvlib-"))


def wheel(name, version, files, needs=()):
    """A package as pip likes it."""
    base = f"{name.replace('-', '_')}-{version}"
    meta = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {n}\n" for n in needs)
    files = {**files, f"{base}.dist-info/METADATA": meta,
             f"{base}.dist-info/WHEEL": "Wheel-Version: 1.0\nGenerator: x\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    record = "".join(f"{f},,\n" for f in files) + f"{base}.dist-info/RECORD,,\n"
    WHEELS.mkdir(exist_ok=True)
    with zipfile.ZipFile(WHEELS / f"{base}-py3-none-any.whl", "w") as z:
        for f, text in {**files, f"{base}.dist-info/RECORD": record}.items():
            z.writestr(f, text)


WHEELS = TMP / "wheels"
INIT = """import os, sys
if hasattr(sys, "OpenCV_LOADER"): raise ImportError("recursion is detected")       # as the real one
from . import legacy
with open(os.path.join(os.path.dirname(__file__), "who.txt"), "a") as f: print(os.getpid(), file=f)
"""
for v in ("4.13.0.92", "4.14.0.94", "5.1.0.95"):
    said = 'opencv_version = "{}"\ncontrib = {}\nheadless = False\n'
    wheel("opencv-python", v, {"cv2/__init__.py": INIT, "cv2/legacy/__init__.py": "",
                               "cv2/version.py": said.format(v, False)})
    wheel("opencv-contrib-python", v, {"cv2/__init__.py": INIT,
                                       "cv2/legacy/__init__.py": f"def TrackerMOSSE_create(): return 'the tracker of {v}'\n",
                                       "cv2/version.py": said.format(v, True)},
          ["numpy>=99"])                                    # it needs none of the kind: OpenCV was there before
wheel("ultralytics", "8.4.1", {"ultralytics/__init__.py": ""}, ["opencv-python>=4.7.0"])
ENV = {k: v for k, v in os.environ.items() if not k.startswith("PIP_") and k != "PYTHONPATH"}
ENV |= {"PIP_REQUIRE_VIRTUALENV": "1",                    # never this computer's own Python
        "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": str(WHEELS), "PIP_CONFIG_FILE": os.devnull}


def python(place):
    return str(place / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))


def site(place):
    return next(p for p in place.rglob("site-packages"))


def pip(place, *args):
    subprocess.run([python(place), "-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-deps",
                    "--force-reinstall", *args], env=ENV, check=True)


def in_there(place, what, **env):
    own = place / "tmp"
    own.mkdir(exist_ok=True)
    return subprocess.Popen([python(place), str(pathlib.Path(__file__).resolve()), "--in-there", what], text=True,
                            start_new_session=True,
                            env=ENV | {"TMPDIR": str(own), "TEMP": str(own), "TMP": str(own)} | env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def said(p):
    out, err = p.communicate(timeout=90)
    assert p.returncode == 0 and out.strip(), f"it broke off: {err[-600:]}"
    return json.loads(out.strip().splitlines()[-1]), err


print("1. The real pip, in Pythons of its own:")
venv.create(TMP / "bare", with_pip=True, symlinks=os.name != "nt")
C, P, U = "opencv-contrib-python", "opencv-python", "ultralytics"
V = "==4.13.0.92"
start = {                                                   # what each one has, in this order
    "imac": [C + V, P + V, U], "no people": [C + V], "nothing": [], "folder gone": [C + V, U],
    "broken": [C + V, U], "well": [P + V, C + V, U], "offline": [C + V, P + V, U], "not on offer": [C + V, P + V, U],
    "still not": [C + V, P + V, U], "closed": [C + V, P + V, U], "other": [C + V, U],
    "does not load": [C + V, P + V, U], "only try": [C + V, P + V, U]}
for name in start:
    shutil.copytree(TMP / "bare", TMP / name, symlinks=True)
todo = [(n, w) for n, ws in start.items() for w in [ws] if ws]
for k in range(max(len(w) for _, w in todo)):               # one after the other in each, all at the same time
    running = [subprocess.Popen([python(TMP / n), "-m", "pip", "install", "-q", "--disable-pip-version-check",
                                 "--no-deps", "--force-reinstall", w[k]], env=ENV) for n, w in todo if k < len(w)]
    assert all(p.wait(60) == 0 for p in running), "could not make them"
shutil.rmtree(site(TMP / "folder gone") / "cv2")
(site(TMP / "folder gone") / "cv2/data").mkdir(parents=True)          # what pip leaves of it sometimes
(site(TMP / "broken") / "cv2/__init__.py").write_text(
    "import sys\nsys.OpenCV_LOADER = True\nsys.path.insert(0, '/half/way')\nraise ImportError('half of it is there')\n")
(site(TMP / "other") / "cv2/version.py").unlink()
none = TMP / "none"                                          # the ones that say it, and are not it
none.mkdir()
for f in WHEELS.glob("*.whl"):
    if not f.name.startswith("opencv_contrib"):
        shutil.copy(f, none)
with tarfile.open(none / "opencv-contrib-python-4.13.0.92.tar.gz", "w:gz") as t:      # an hour of compiling
    for f, body in (("PKG-INFO", "Metadata-Version: 2.1\nName: opencv-contrib-python\nVersion: 4.13.0.92\n"),
                    ("setup.py", "raise SystemExit('it compiles')\n")):
        info = tarfile.TarInfo("opencv-contrib-python-4.13.0.92/" + f)
        info.size = len(body)
        t.addfile(info, io.BytesIO(body.encode()))
liar = TMP / "liar"
shutil.copytree(none, liar)
useless = TMP / "useless"
useless.mkdir()
keep, WHEELS = WHEELS, liar
wheel("opencv-contrib-python", "4.13.0.92", {"cv2/__init__.py": "", "cv2/version.py": 'opencv_version = "4.13.0.92"\ncontrib = False\n'})
WHEELS = useless
wheel("opencv-contrib-python", "4.13.0.92", {"cv2/__init__.py": "raise ImportError('not for this Mac')\n",
                                             "cv2/version.py": 'opencv_version = "4.13.0.92"\ncontrib = True\n'})
WHEELS = keep
special = {"offline": {"PIP_NO_INDEX": "0", "PIP_FIND_LINKS": "", "PIP_INDEX_URL": "http://127.0.0.1:9/simple", "PIP_RETRIES": "1"},
           "not on offer": {"PIP_FIND_LINKS": str(none)}, "still not": {"PIP_FIND_LINKS": str(liar)}, "does not load": {"PIP_FIND_LINKS": str(useless)}}
began = {n: in_there(TMP / n, "look" if n in ("well", "other") else n if n in ("closed", "only try") else "install",
                     **special.get(n, {})) for n in start}
r = {}
for n, p in began.items():
    if n == "closed":
        p.wait(60)
    else:
        r[n], err = said(p)
        r[n]["err"] = err

a = r["imac"]
assert a["missing"] == [C] and a["opencv"] == ["4.13.0.92", False], a
assert a["state"] == "done" and a["now"] == [] and a["steps"] == [C], a
assert a["tracker"] == "the tracker of 4.13.0.92", f"OpenCV itself is another one now: {a['tracker']}"
assert all(r[n]["tried"] for n in ("imac", "broken", "no people", "nothing")), "the app is the first to load it, and stands still"
print("   the plain one on top: the trackers are back, OpenCV is as it was      OK")
a = r["only try"]
assert a["state"] == "done" and a["steps"] == [""] and a["then"] == ["4.13.0.92", False] and a["tried"], a
print("   Not now: only tried, by another process; nothing is installed          OK")
a = r["no people"]
assert a["missing"] == [U] and a["steps"] == [U, C] and a["state"] == "done" and a["now"] == [], a
assert a["tracker"] == "the tracker of 4.14.0.94", f"a 4 became {a['tracker']}"
a = r["nothing"]
assert a["missing"] == [U, C] and a["opencv"] == ["", False] and a["steps"] == [U, C] and a["state"] == "done", a
assert a["tracker"] == "the tracker of 4.14.0.94" and a["now"] == [], f"not one that nobody has tried with the app: {a}"
print("   ultralytics first, then the trackers over what it brought              OK")
a = r["folder gone"]
assert a["missing"] == [C] and a["opencv"] == ["", False] and a["state"] == "done" and a["tracker"], a
a = r["broken"]
assert a["missing"] == [C] and not a["loaded"] and a["state"] == "done" and a["now"] == [], a
assert not a["path"], "what a cv2 that broke off has left in Python's path is still there"
assert a["tracker"] == "the tracker of 4.13.0.92", f"it does not load after the repair: {a}"
print("   the folder gone, or half of it: installed all the same                  OK")
a = r["offline"]
assert a["state"] == "failed" and "no connection to the internet" in a["why"], a
assert 0 < a["err"].find("Looking in indexes") < a["err"].find("connection broken"), \
    f"pip's words are not in the log, or not as they came: {a['err']}"
a = r["not on offer"]
assert a["state"] == "failed" and "Could not find a version" in a["why"] and "internet" not in a["why"], a
assert a["then"] == ["4.13.0.92", False], f"it took away what was there: {a}"
assert "could not be installed" in a["err"] and "No matching distribution" in a["err"], f"pip's words are not in the log: {a['err']}"
assert python(TMP / "not on offer") in a["command"], f"by hand, and into which Python? {a['command']}"
assert a["command"].endswith(" -m pip install --force-reinstall --no-deps opencv-contrib-python==4.13.0.92"), a["command"]
a = r["still not"]
assert a["state"] == "failed" and "still not found" in a["why"] and a["steps"] == [C] and not a["command"], a
a = r["does not load"]
assert a["state"] == "failed" and "does not load: ImportError: not for this Mac" in a["why"] and not a["command"], a
print("   no internet, not on offer, still not there, no use: it says which       OK")
until = time.monotonic() + 30
while "contrib = True" not in (site(TMP / "closed") / "cv2/version.py").read_text() if (site(TMP / "closed") / "cv2/version.py").exists() else True:
    assert time.monotonic() < until, "the app was closed, and pip stopped with it"
    time.sleep(0.05)
print("   the app closed meanwhile: pip goes on to its end                        OK")
assert not any(x.get("left") for x in r.values()), {n: x.get("left") for n, x in r.items() if x.get("left")}

limit = "<" + re.search(r"^BELOW\s*=\s*(\d+)", (APP / "cv/libraries.py").read_text(encoding="utf-8"), re.M)[1]
wanted = (APP / "requirements.txt").read_text(encoding="utf-8")
for package in (C, P):
    got = [l.split("#")[0].strip() for l in wanted.splitlines() if l.startswith(package)]
    assert len(got) == 1 and got[0].endswith(limit), f"requirements.txt and cv/libraries.py differ about {package}: {got}, {limit}"
print("   requirements.txt stops at the same OpenCV                              OK")

print("2. When cv2 is loaded:")
assert r["well"]["loaded"] and r["well"]["missing"] == [], r["well"]
assert not any(r[n]["loaded"] for n in r if n not in ("well", "other")), {n: x["loaded"] for n, x in r.items()}
assert r["other"]["loaded"] and r["other"]["missing"] == [] and r["other"]["opencv"][0], \
    f"one that pip did not bring is taken at its word: {r['other']}"
tree = ast.parse((APP / "main.py").read_text(encoding="utf-8"))
line = dict.fromkeys(("libraries.load", "libraries.report", "PyQt6", "logging.basicConfig"), 10 ** 6)
for node in tree.body:
    for x in ast.walk(node):
        if isinstance(x, (ast.Import, ast.ImportFrom)):
            for m in [getattr(x, "module", None) or ""] + [n.name for n in x.names]:
                line[m.split(".")[0]] = min(x.lineno, line.get(m.split(".")[0], 10 ** 6))
        if isinstance(x, ast.Call):
            line[ast.unparse(x.func)] = min(x.lineno, line.get(ast.unparse(x.func), 10 ** 6))
assert "cv2" not in line, "main.py loads cv2 itself, whatever is missing"
assert line["libraries.load"] < line["PyQt6"], "cv2 is loaded after Qt: torch may fail on Windows then"
assert line["logging.basicConfig"] < line["libraries.report"] < 10 ** 6, "it reports before there is a log, or never"
print("   at the start if all is well, otherwise not before it is put right      OK")
shutil.rmtree(TMP)

print("3. A Mac with an Intel chip:")
sys.path.insert(0, str(APP))
from cv import libraries as lib                                         # noqa: E402
lib.missing = lambda: [lib.PEOPLE, lib.OPENCV]
lib.Install._start = lambda self, cmd: started.append(cmd)
for intel, newest, numpy, goes in ((True, sys.version_info[:2], True, True), (True, (3, 10), True, False), (False, (3, 10), False, True)):
    lib.INTEL_MAC, lib.INTEL_PYTHON, started = intel, newest, []
    i = lib.Install()
    assert (i.state == lib.RUNNING) == goes == bool(started), (intel, newest, i.state, started)
    assert ("numpy<2" in lib._wanted(lib.PEOPLE)) == numpy and "numpy<2" not in lib._wanted(lib.OPENCV), (intel, lib._wanted(lib.PEOPLE))
    assert goes or "Intel" in i.why and "Python 3.10" in i.why and not i.command, (i.why, i.command)
newer = [l for l in wanted.splitlines() if l.startswith("numpy")]
assert len(newer) == 2 and [l for l in newer if "<2" in l and '== "x86_64"' in l], newer
print("   the older numpy, and a plain word at once when its Python is too new   OK")

print("\nALL CHECKS PASSED")
