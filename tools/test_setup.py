"""tools/setup.py sets a computer up from nothing, and leaves one alone that is set up.

Somebody who has just watched the build video has a computer with Python and nothing else.
Here that is a folder made for this and thrown away: no Arduino CLI, no board packages, a
Python without one package.  What it fetches comes from that folder too (no internet), and
it is talked to through a terminal, as a person would.

  1. only looking                    says what is missing, and changes nothing
  2. the whole of it                 the CLI, both board packages in the tested versions, .venv
                                     with the app's packages, CV Track's, and the password
  3. once more                       nothing to do, so it asks nothing and fetches nothing;
                                     only CV Track's model is gone: that alone
  4. a download that is not the file it is refused, and the rest is done all the same
  5. a board package that fails      said so, and the next run goes on from there
  6. another version is there        it asks first: the Arduino IDE has the same one
  7. the password                    what a board could not use is refused; never on the screen;
                                     the app reads the same one; not in git
  8. nobody there, no room, an old Python
  9. a board's name in other letters is read all the same
  10. two Pythons here               the app was started with the one that has nothing, and the one
                                     that is typed has it all.  What the app says to type puts
                                     that right, and leaves the other Python alone

Run directly, or via tools/run_tests.sh.
"""
import hashlib
import io
import json
import os
import pathlib
import platform
import re
import select
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import venv
import zipfile

REPO = pathlib.Path(__file__).resolve().parent.parent
if os.name == "nt":
    print("   (needs a Mac's or Linux's terminal: skipped on Windows)\n\nALL CHECKS PASSED")
    sys.exit(0)
import pty  # noqa: E402

top = pathlib.Path(tempfile.mkdtemp(prefix="pts-setup-test-"))
HERE = platform.system(), platform.machine()

# ---- What the internet would have ------------------------------------------------
net = top / "net"
net.mkdir()


def wheel(name: str, version: str, files: dict, needs: list = ()) -> None:
    """A package as pip wants it."""
    safe = name.replace("-", "_")
    info = f"{safe}-{version}.dist-info"
    meta = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {n}\n" for n in needs)
    with zipfile.ZipFile(net / f"{safe}-{version}-py3-none-any.whl", "w") as z:
        for path, text in {**files, f"{info}/METADATA": meta,
                           f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
                           f"{info}/RECORD": ""}.items():
            z.writestr(path, text)


wheel("PyQt6", "6.12.2", {"PyQt6/__init__.py": ""})
wheel("pyserial", "3.5", {"serial/__init__.py": ""})
wheel("pygame", "2.6.1", {"pygame/__init__.py": ""})
wheel("pygame-ce", "2.5.9", {"pygame/__init__.py": ""})
for cv_name, contrib in (("opencv-python", False), ("opencv-contrib-python", True)):
    for v in ("4.14.0.94", "5.1.0.95"):
        wheel(cv_name, v, {"cv2/__init__.py": "", "cv2/version.py": f'opencv_version = "{v}"\ncontrib = {contrib}\n'})
wheel("numpy", "2.6.0", {"numpy/__init__.py": "ndarray, uint8 = list, int\n\n\ndef zeros(*a, **k):\n    return []\n"})
wheel("ultralytics", "8.4.0", {"ultralytics/__init__.py": """
import os


class YOLO:
    \"\"\"Like the real one it fetches its model into the folder it runs in, if there is internet.\"\"\"

    def __init__(self, name):
        if not os.path.exists(name):
            if os.path.exists(os.path.join(os.environ["PTS_TEST"], "no-github")):
                raise ConnectionError("Environment may be offline")
            with open(name, "w") as f:
                f.write("model")

    def __call__(self, *a, **k):
        return []
"""}, ["opencv-python", "numpy"])

# The Arduino CLI, which here only writes down what it is told and remembers what is installed.
CLI = """#!/bin/sh
echo "$@" >> "$PTS_TEST/cli.txt"
case "$1 $2" in
    "core list")    sed 's/^/,/' "$PTS_TEST/boards" 2>/dev/null | tr -d '\\n' | sed 's/^,//; s/^/{"platforms":[/; s/$/]}/' ;;
    "core install") [ -f "$PTS_TEST/refuse" ] && grep -q "${3%@*}" "$PTS_TEST/refuse" && { echo "Error: connection lost"; exit 1; }
                    touch "$PTS_TEST/boards"; grep -v "\\"${3%@*}\\"" "$PTS_TEST/boards" > "$PTS_TEST/b2"; mv "$PTS_TEST/b2" "$PTS_TEST/boards"
                    echo "{\\"id\\":\\"${3%@*}\\",\\"installed_version\\":\\"${3#*@}\\"}" >> "$PTS_TEST/boards" ;;
esac
"""
packed = io.BytesIO()
with tarfile.open(fileobj=packed, mode="w:gz") as t:
    for n, text in (("LICENSE.txt", "x"), ("arduino-cli", CLI)):
        i = tarfile.TarInfo(n)
        i.size = len(text)
        t.addfile(i, io.BytesIO(text.encode()))

CURL = """#!/bin/sh
echo "$@" >> "$PTS_TEST/curl.txt"
while [ $# -gt 1 ]; do [ "$1" = "-o" ] && out="$2"; shift; done
cp "$PTS_TEST/../net/$(basename "$1")" "$out" 2>/dev/null || { echo "curl: (22) 404"; exit 22; }
"""

# ---- A computer with Python and nothing else --------------------------------------
# One bare Python for all of them: making one takes a second or two.
bare = top / "python"
venv.create(bare, with_pip=True, symlinks=True)
real = (REPO / "tools/setup.py").read_text(encoding="utf-8")
name = re.search(rf'\("{HERE[0]}", "{HERE[1]}"\):\s*\("([^"]+)",\s*"(\w+)"', real)
assert name, f"setup.py has no Arduino CLI for the computer this runs on: {HERE}"
(net / name[1]).write_bytes(packed.getvalue())


class Computer:
    def __init__(self, n: str, good_file: bool = True) -> None:
        self.home = top / n
        self.proj = self.home / "My project"                       # with a space, as the user's own has
        for f in ("tools/setup.py", "pc_app/requirements-app.txt", "pc_app/requirements.txt", "pc_app/cv/libraries.py",
                  "pc_app/cv/tracker.py", "pc_app/cv/__init__.py", "firmware/shared/ap_secret.h.example"):
            to = self.proj / f
            to.parent.mkdir(parents=True, exist_ok=True)
            if (REPO / f).exists():
                shutil.copy(REPO / f, to)
        if good_file:                                              # the made-up one is the one it asks for
            s = self.proj / "tools/setup.py"
            s.write_text(real.replace(name[2], hashlib.sha256(packed.getvalue()).hexdigest()), encoding="utf-8")
        tools = self.home / "bin"
        tools.mkdir()
        (tools / "curl").write_text(CURL)
        (tools / "curl").chmod(0o755)
        self.env = {"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(self.home), "PTS_TEST": str(self.home), "TERM": "dumb",
                    "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": str(net), "PIP_CONFIG_FILE": os.devnull, "LANG": "en_US.UTF-8"}

    def run(self, *args: str, say: list = (), python: str = "", typed: str = "") -> tuple:
        """Talks to it: say = [(what it waits for, the answer), ...].  (exit code, the whole screen)
        typed: a whole line, as somebody types it."""
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.proj)
            if typed:
                os.execve("/bin/sh", ["sh", "-c", typed], self.env)
            os.execve(python or str(bare / "bin/python"), ["python3", "tools/setup.py", *args], self.env)
        screen, since, left = "", 0, list(say)
        end = time.monotonic() + 60
        while time.monotonic() < end:
            if select.select([fd], [], [], 0.05)[0]:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    break
                if not data:
                    break
                screen += data.decode("utf-8", "replace")
            if left and left[0][0] in screen[since:]:
                since = len(screen)
                time.sleep(0.05)                                   # getpass clears what was typed before it asks
                os.write(fd, (left.pop(0)[1] + "\n").encode())
        else:
            os.kill(pid, 9)
            raise AssertionError(f"still not done after a minute:\n{screen}")
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        os.close(fd)
        assert not left, f"it never asked {left[0][0]!r}:\n{screen}"
        return code, screen.replace("\r\n", "\n")

    def told(self, which: str) -> list:
        p = self.home / f"{which}.txt"
        return p.read_text().splitlines() if p.exists() else []

    def forget(self) -> None:
        for w in ("cli", "curl"):
            (self.home / f"{w}.txt").unlink(missing_ok=True)

    def files(self) -> set:
        return {str(p.relative_to(self.proj)) for p in self.proj.rglob("*") if "__pycache__" not in p.parts}

    def python(self, code: str) -> str:
        return subprocess.run([self.proj / ".venv/bin/python", "-c", code], capture_output=True, text=True, cwd=self.home).stdout.strip()


try:
    want = dict(re.findall(r'\("([a-z0-9]+:[a-z0-9]+)",\s*"([\d.]+)"', real))
    assert set(want) == {"esp32:esp32", "teensy:avr"}, want

    print("1. only looking:")
    c = Computer("one")
    before = c.files()
    code, said = c.run("--check")
    assert code == 1, (code, said)
    for line in ("Arduino CLI        not here", "ESP32 boards       not here", "Teensy boards      not here",
                 "PC app             its packages are not here", "Wi-Fi password     not set"):
        assert line in said, (line, said)
    assert c.files() == before and not c.told("curl") and not c.told("cli"), "it was only to look"
    print("   everything is missing, and nothing was touched   OK")

    print("2. the whole of it:")
    secret = "a-Long_pass!1"
    code, said = c.run(say=[("CV Track needs as well", ""), ("Go on?", "y"), ("Password", secret), ("Once more", secret)])
    assert code == 0, (code, said)
    assert said.index("Once more") < said.index("-- Arduino CLI"), "every question has to come before the long part"
    installs = [l for l in c.told("cli") if l.startswith("core install")]
    assert installs == [f"core install esp32:esp32@{want['esp32:esp32']}",
                        f"core install teensy:avr@{want['teensy:avr']} --additional-urls https://www.pjrc.com/teensy/package_teensy_index.json"], installs
    assert os.access(c.proj / "tools/bin/arduino-cli", os.X_OK)
    assert c.python("import PyQt6, serial, pygame, ultralytics, cv2; print('all there')") == "all there", said
    assert c.python("from cv2 import version as v; print(v.contrib, v.opencv_version)") == "True 4.14.0.94", \
        "CV Track needs the OpenCV with the trackers, and not a version nobody has tried"
    assert secret not in said, "the password was on the screen"
    model = c.home / ".cache/ultralytics/yolov8n-pose.pt"
    assert model.exists() and "CV Track           ok" in said, ("its model would be fetched at the first Start Feed", said)
    after = said[said.index("This computer, now"):]
    assert "<--" not in after and "What next" in after and "flash hub" in after, after
    print("   Arduino CLI, both board packages as tested, .venv with the app's and CV Track's, the password   OK")

    print("3. once more:")
    c.forget()
    before = c.files()
    code, said = c.run()
    assert code == 0 and "What next" in said and "To fetch" not in said and "[" not in said, (code, said)
    assert c.files() == before and not c.told("curl") and not [l for l in c.told("cli") if "install" in l], said
    assert c.run("--check")[0] == 0
    print("   nothing to do: it asks nothing and fetches nothing   OK")
    model.unlink()
    code, said = c.run("--check")
    assert code == 0 and "its model is not here" in said and "<--" not in said, ("the rig runs without it", code, said)
    code, said = c.run(say=[("finds people with (7 MB)", "")])
    assert code == 0 and "To fetch" not in said and not model.exists(), (code, said)
    (c.home / "no-github").write_text("")
    code, said = c.run(say=[("finds people with (7 MB)", "y"), ("Go on?", "")])
    assert code == 1 and "may be offline" in said and "a first look with CV Track's model did not work" in said and "GB" not in said, (code, said)
    (c.home / "no-github").unlink()
    code, said = c.run(say=[("finds people with (7 MB)", "y"), ("Go on?", "")])
    assert code == 0 and model.exists() and "Collecting" not in said and not c.told("curl"), (code, said)
    assert c.run()[1].count("CV Track           ok") == 1 and c.files() == before
    print("   without CV Track's model it offers that alone, and says so when it cannot be had   OK")

    print("4. a download that is not the file:")
    d = Computer("two", good_file=False)                           # the real checksum, and another file
    code, said = d.run(say=[("CV Track needs as well", "n"), ("Go on?", ""), ("Password", "")])
    assert code == 1 and "not the file that was asked for" in said and "Run it again" in said, (code, said)
    assert not (d.proj / "tools/bin/arduino-cli").exists() and not d.told("cli"), "it used the wrong file"
    assert d.python("import PyQt6, serial, pygame; print('there')") == "there", "the app's packages do not need it"
    assert d.python("import importlib.util as u; print(u.find_spec('cv2'))") == "None", "CV Track's were not wanted"
    print("   refused, not used, and the PC app's part is done all the same   OK")

    print("5. a board package that fails:")
    shutil.copy(c.proj / "tools/setup.py", d.proj / "tools/setup.py")
    (d.home / "refuse").write_text("esp32:esp32")
    code, said = d.run(say=[("CV Track needs as well", "n"), ("Go on?", ""), ("Password", "")])
    assert code == 1 and "ESP32 boards 3" in said[said.index("Not done"):] and "connection lost" in said, (code, said)
    assert "teensy:avr@" in " ".join(d.told("cli")), "the other one can be installed all the same"
    (d.home / "refuse").unlink()
    d.forget()
    code, said = d.run(say=[("CV Track needs as well", "n"), ("Go on?", ""), ("Password", "")])
    assert code == 0, (code, said)
    assert [l.split("@")[0] for l in d.told("cli") if "install" in l] == ["core install esp32:esp32"] and not d.told("curl"), d.told("cli")
    print("   it says so, does the rest, and goes on from there the next time   OK")

    print("6. another version is there:")
    (d.home / "boards").write_text('{"id":"esp32:esp32","installed_version":"3.2.0"}\n{"id":"teensy:avr","installed_version":"1.62.0"}\n')
    d.forget()
    code, said = d.run(say=[("change 3.2.0 to", ""), ("CV Track needs as well", "n"), ("Password", "")])
    assert code == 0 and "everything is tested with" in said and not [l for l in d.told("cli") if "install" in l], (code, said, d.told("cli"))
    code, said = d.run("--yes")
    assert code == 0 and not [l for l in d.told("cli") if "install" in l], "--yes is no yes to that"
    code, said = d.run(say=[("change 3.2.0 to", "y"), ("CV Track needs as well", "n"), ("Go on?", ""), ("Password", "")])
    assert code == 0 and f"core install esp32:esp32@{want['esp32:esp32']}" in d.told("cli"), (code, said)
    print("   only Enter keeps it, a y changes it   OK")

    print("7. the password:")
    bad = [("short", "8 to 63"), ("with space", "No spaces"), ('quote"quote', "No spaces"), ("back\\slash", "No spaces"), ("größer-als-8", "No spaces")]
    talk = [("Password", bad[0][0])]
    for (_, why), (next_one, _) in zip(bad, bad[1:] + [("first-try", "")]):
        talk.append((why, next_one))
    talk += [("Once more", "other-try"), ("not the same", "Right=one#2"), ("Once more", "Right=one#2")]
    code, said = d.run("--password", say=talk)
    assert code == 0 and "Set." in said, (code, said)
    assert not any(p in said for p in ("first-try", "Right=one#2", "größer")), "a password was on the screen"
    f = d.proj / "firmware/shared/ap_secret.h"
    assert f.stat().st_mode & 0o77 == 0, "anybody on this computer could read it"
    sys.path.insert(0, str(REPO / "pc_app"))
    os.environ.pop("AP_PASSWORD", None)
    from comms.fw_update import rig_password
    assert rig_password(f.parent) == "Right=one#2", "the app has to find the same one"
    cc = shutil.which("cc")
    if cc:                                                         # and so has the compiler
        (top / "p.c").write_text(f'#include "{f}"\n#include <stdio.h>\nint main(void){{puts(AP_PASSWORD);}}\n')
        subprocess.run([cc, "-o", top / "p", top / "p.c"], check=True)
        assert subprocess.run([top / "p"], capture_output=True, text=True).stdout.strip() == "Right=one#2"
    shutil.copy(REPO / "firmware/shared/ap_secret.h.example", f)
    assert "still the published placeholder" in d.run("--check")[1]
    for ignored in ("firmware/shared/ap_secret.h", "tools/bin/arduino-cli", ".venv/pyvenv.cfg"):
        assert subprocess.run(["git", "check-ignore", "-q", ignored], cwd=REPO).returncode == 0, f"{ignored} could get into git"
    print("   five that no board could use, one mistyped, then the right one; the app and the compiler read the same   OK")

    print("8. nobody there, no room, an old Python:")
    e = Computer("three")
    before = e.files()
    p = subprocess.run([bare / "bin/python", "tools/setup.py"], cwd=e.proj, env=e.env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert p.returncode == 0 and e.files() == before and not e.told("curl"), ("it went on without a yes", p.stdout, p.stderr)
    s = e.proj / "tools/setup.py"
    good = s.read_text(encoding="utf-8")
    def with_room(gb: float, *say: tuple) -> tuple:
        s.write_text(good.replace("if __name__ ==", "import collections\nshutil.disk_usage = lambda p: "
                                  f"collections.namedtuple('U', 'free')({gb}e9)\nif __name__ ==", 1), encoding="utf-8")
        return e.run(say=say)

    code, said = with_room(4, ("CV Track needs as well", "n"))
    assert code == 1 and "only 4 GB free" in said and e.files() == before, (code, said)
    # What the guide tells people to have free is enough, and what everything takes is not:
    # it needs some for itself while it unpacks.
    guide = float(re.search(r"about (\d+)&nbsp;GB free", (REPO / "docs/manual/install.html").read_text(encoding="utf-8"))[1])
    code, said = with_room(guide, ("CV Track needs as well", "y"), ("Go on?", "n"))
    takes = float(re.search(r"takes (\d+) GB on the disk", said)[1])
    assert code == 0 and e.files() == before and guide >= takes + 2, ("the guide asks for too little room", guide, said)
    code, said = with_room(takes + 0.5, ("CV Track needs as well", "y"))
    assert code == 1 and "That is not enough" in said and e.files() == before, ("it would fill the disk", code, said)
    (e.home / "bin/arduino-cli").write_text(CLI)
    (e.home / "bin/arduino-cli").chmod(0o755)
    (e.home / "boards").write_text('{"id":"esp32:esp32","installed_version":"3.2.0"}\n{"id":"teensy:avr","installed_version":"1.62.0"}\n')
    code, said = with_room(6, ("change 3.2.0 to", "y"), ("CV Track needs as well", "n"))
    assert code == 1 and "That is not enough" in said and not [l for l in e.told("cli") if "install" in l], ("the old one goes last", code, said)
    s.write_text(good, encoding="utf-8")
    its = e.proj / "pc_app/cv/libraries.py"                        # a Mac with an Intel chip, and a Python too new for it
    was = its.read_text(encoding="utf-8")
    its.write_text(re.sub(r"(?m)^INTEL_PYTHON = .*", "INTEL_PYTHON = (3, 10)", re.sub(r"(?m)^INTEL_MAC .*", "INTEL_MAC = True", was)), encoding="utf-8")
    code, said = e.run(say=[("change 3.2.0 to", ""), ("Go on?", "n")])
    assert code == 0 and "an Intel chip" in said and "CV Track's" not in said, ("it offers what cannot be had", code, said)
    said = e.run("--check", "--venv")[1]
    assert "an Intel chip" in said, ("nor can it be had in a .venv that is still to be made", said)
    its.write_text(was, encoding="utf-8")
    old = "/usr/bin/python3"                                       # a Mac's own, 3.9
    has = subprocess.run([old, "-c", "import sys; print(sys.version_info[:2] < (3, 11))"], capture_output=True, text=True).stdout.strip() \
        if os.path.exists(old) else ""
    if has == "True":
        code, said = e.run(python=old)
        assert code == 1 and "needs 3.11 or newer" in said and "python.org/downloads" in said, (code, said)
    print(f"   nothing happens without a yes, nor on a full disk; an old Python is told which one it needs"
          f"{'' if has == 'True' else ' (not tried: there is none here)'}   OK")

    print("9. a board whose name has letters that this computer does not know:")
    f = Computer("four")
    (f.home / "bin/arduino-cli").write_text(CLI)
    (f.home / "bin/arduino-cli").chmod(0o755)
    have = dict(re.findall(r'^    \("(esp32:esp32|teensy:avr)",\s+"([\d.]+)"', real, re.M))
    (f.home / "boards").write_text("".join(json.dumps({"id": b, "installed_version": v, "name": "Grú “S3”"}, ensure_ascii=False) + "\n"
                                           for b, v in have.items()), encoding="utf-8")
    f.env.update(LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
    said = f.run("--check")[1]
    assert len(have) == 2 and all(f"ok ({v})" in said for v in have.values()), said
    print("   it reads the answer as it is written   OK")

    print("10. two Pythons, and the one that is typed has all of it already:")
    full = top / "the other"                                       # bare is the one that VS Code took
    venv.create(full, with_pip=True, symlinks=True)
    g = Computer("five")
    g.env["PATH"] = f"{full}/bin:" + g.env["PATH"]
    give = lambda *names: subprocess.run([full / "bin/python", "-m", "pip", "install", "-q", "--disable-pip-version-check", *names],
                                         env=g.env, check=True)
    give("PyQt6", "pyserial", "pygame")
    shutil.copy(REPO / "pc_app/own_python.py", g.proj / "pc_app")
    (g.proj / "pc_app/main.py").write_text("import own_python, sys\nown_python.go_on_or_hand_over()\nimport PyQt6, serial\n"
                                           "print('running in', sys.prefix)\n")
    its = lambda: {str(p) for p in full.rglob("*") if "__pycache__" not in p.parts}
    alone, before = its(), g.files()

    def start() -> tuple:
        p = subprocess.run([bare / "bin/python", "pc_app/main.py"], cwd=g.proj, env=g.env, capture_output=True, text=True)
        return p.returncode, p.stdout.strip(), p.stderr

    code, out, err = start()
    assert code == 1 and not out and len(re.findall(r"^ {4}\S", err, re.M)) == 1, (code, out, err)
    how = re.search(r"^ {4}(\S.*)$", err, re.M)[1]
    code, said = g.run(typed=how.replace(" --venv", "") + " --check")
    assert code == 0 and "ok (in the Python you have)" in said, ("the one that is typed was to have it all", code, said)
    code, said = g.run(typed=how + " --check")
    assert code == 1 and "its packages are not here" in said and g.files() == before, (code, said)
    code, said = g.run(typed=how, say=[("CV Track needs as well", "n"), ("Go on?", "")])
    assert code == 0 and "ok (in .venv)" in said, ("what the app says to type does not help", how, code, said)
    code, out, err = start()
    assert code == 0 and out == f"running in {(g.proj / '.venv').resolve()}", ("and now it starts", code, out, err)
    assert its() == alone, "it was to leave the other Python alone"
    assert g.run(typed=how, say=[("CV Track needs as well", "n")])[0] == 0 and its() == alone
    print(f"   typed '{how}', and then the app starts   OK")

    code, said = g.run(typed=how, say=[("CV Track needs as well", "y"), ("Go on?", "")])
    assert code == 0 and g.python("import ultralytics, cv2; print('there')") == "there" and its() == alone, (code, said)
    shutil.rmtree(g.proj / ".venv")
    code, said = g.run(typed=how, say=[("CV Track needs as well", "y"), ("Go on?", "")])
    assert code == 0 and g.python("import PyQt6, ultralytics, cv2; print('there')") == "there" and its() == alone, (code, said)
    shutil.rmtree(g.proj / ".venv")
    (g.proj / ".venv").write_text("in the way")                    # no .venv to be had: then nowhere else, either
    code, said = g.run(typed=how, say=[("CV Track needs as well", "y"), ("Go on?", "")])
    assert code == 1 and its() == alone, ("it went into the other Python", code, said)
    assert re.search(r"Run it again.*:  (.*)", said)[1] == how, ("another line than the one that was typed", said)
    (g.proj / ".venv").unlink()
    give("ultralytics", "opencv-contrib-python<5")
    assert "CV Track           ok" in g.run(typed="python3 tools/setup.py --app --check")[1]
    said = g.run(typed=how + " --check")[1]
    assert said.count("its packages are not here") == 2, ("what the other Python has is not in .venv", said)
    print("   CV Track's packages go there as well, and nothing ever into the other Python   OK")
finally:
    shutil.rmtree(top, ignore_errors=True)

print("\nALL CHECKS PASSED")
