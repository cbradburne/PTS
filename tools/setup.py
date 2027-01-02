#!/usr/bin/env python3
"""
Sets this computer up for the project, from nothing.  Mac, Windows or Linux:

    python3 tools/setup.py             (Windows:  py tools\\setup.py)

It looks for what is missing, says what it would fetch and how much that is, and asks first:

  Arduino CLI          builds and flashes the boards.  Into tools/bin, unless this computer has one
  the board packages   the compilers for the ESP32 and the Teensy
  the app's packages   into .venv, a Python for this project alone
  the Wi-Fi password   into firmware/shared/ap_secret.h, which is never committed

Run it again whenever you like: what is there already stays as it is, and after a broken
download it goes on with what is still missing.

    --check       only look, change nothing
    --app         only what the PC app needs, for a computer that flashes no boards
    --venv        the app's packages into .venv, even if the Python running this has them already
    --password    only set the Wi-Fi password
    --yes         do not ask (CV Track's packages and the password are left for later)

The Arduino libraries need no installing: they come with the project, in libraries/, and
tools/build.sh and tools\\build.bat take them from there.

Nothing newer than Python 3.7 in here: the first thing it does is tell somebody with an old
Python that it is too old, and the old one has to get through this file to do that.
"""
import argparse
import getpass
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = os.name == "nt"

OLDEST_PYTHON = (3, 11)

# The versions everything here is built and tested with.  Newer ones come out every month,
# and now and then one of them breaks a build: a new version is taken on purpose, after it
# has compiled every board, and not because somebody happened to install on that day.
CLI_VERSION = "1.5.1"
CLI_FROM    = "https://downloads.arduino.cc/arduino-cli/"
CLI_FILES   = {         # the file, its SHA-256 from the release's own list, its size in MB
    ("Darwin", "arm64"):   ("arduino-cli_1.5.1_macOS_ARM64.tar.gz",
                            "cb952e8c1621c95ef5f1d17831c945e3d0ec5973f89c557a7ec8feb9c4f7d4c9", 17),
    ("Darwin", "x86_64"):  ("arduino-cli_1.5.1_macOS_64bit.tar.gz",
                            "c982e940027996bea9901050e95fae99c59c1dcfee54beedecaf28141e7bf2e7", 19),
    ("Windows", "AMD64"):  ("arduino-cli_1.5.1_Windows_64bit.zip",
                            "fabe42e0eb04d00e776a66178299ff95a46c623dbc260f997e58fd514853dd40", 18),
    ("Linux", "x86_64"):   ("arduino-cli_1.5.1_Linux_64bit.tar.gz",
                            "28a8e119c498a25607821c36cb2dc49e8463941b261a0d99091baa7bc692dd2b", 18),
    ("Linux", "aarch64"):  ("arduino-cli_1.5.1_Linux_ARM64.tar.gz",
                            "1e69e077479f300614d4551334e0a33f08ee40b04315d83b8e7e0e94f0d0ee62", 16),
}
CLI_FILES["Windows", "ARM64"] = CLI_FILES["Windows", "AMD64"]       # Windows runs it all the same

# What is fetched stays on the disk as well: the Arduino CLI and pip keep it.  Measured on a Mac.
BOARDS = [              # id, version, where it is listed if not at Arduino, MB to fetch, GB on the disk
    ("esp32:esp32", "3.3.11", "", 1900 if WINDOWS else 1700, 7.7),
    ("teensy:avr",  "1.62.0", "https://www.pjrc.com/teensy/package_teensy_index.json", 78, 0.6),
]
BOARD_NAMES = {"esp32:esp32": "ESP32 boards", "teensy:avr": "Teensy boards"}

APP_MB, CV_MB, MODEL_MB = 95, 270, 7

PLACEHOLDER = "changeme123"         # published with the source, so no password at all


# ---- The computer as it is -------------------------------------------------------

def cli():
    """The Arduino CLI to use: the computer's own, else the one this put into tools/bin."""
    return shutil.which("arduino-cli") or shutil.which("arduino-cli", path=str(ROOT / "tools" / "bin"))


def boards_there():
    """{"esp32:esp32": "3.3.11"}: the board packages that are installed."""
    if not cli():
        return {}
    # It answers in UTF-8, and Windows would read it in an alphabet of its own.
    p = subprocess.run([cli(), "core", "list", "--format", "json"], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    try:
        said = json.loads(p.stdout or "[]")
    except ValueError:
        return {}
    said = said.get("platforms") or [] if isinstance(said, dict) else said
    return {b["id"]: b.get("installed_version") or b.get("installed") or "" for b in said if b.get("id")}


def own_python():
    return ROOT / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


def runs(python):
    try:
        return subprocess.run([str(python), "-c", ""], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0
    except OSError:
        return False


only_venv = False                   # --venv


def app_python():
    """The Python the app runs on here: .venv's once there is one, else the one running this.
    With --venv always .venv's, which then may still have to be made."""
    return own_python() if only_venv or runs(own_python()) else Path(sys.executable)


def has_app(python):
    """pygame by either of its packages: both are called that inside."""
    look = ("import importlib.util as u, sys; "
            "sys.exit(any(u.find_spec(m) is None for m in ('PyQt6', 'serial', 'pygame')))")
    return runs(python) and subprocess.run([str(python), "-c", look], stderr=subprocess.DEVNULL).returncode == 0


# Judged, and fetched, by the app's own code for it, which CV Track uses as well.
CV_LOOK = """
import sys
sys.path.insert(0, {app!r})
from cv import libraries
gone = libraries.missing()
if libraries.PEOPLE in gone and libraries.never_here():
    sys.exit(3)
sys.exit(1 if gone else 0 if libraries.model_file().exists() else 2)
"""
CV_GET = """
import sys, time
sys.path.insert(0, {app!r})
from cv import libraries
work, said = libraries.Install(), ""
while work.look() == libraries.RUNNING:
    if work.says != said:
        said = work.says
        print("   ", said[:110], flush=True)
    time.sleep(0.3)
if work.state != libraries.DONE:
    sys.exit(work.why + ("\\n" + work.command if work.command else ""))
"""
# The app's finder fetches its model when it has none, and then it looks at a picture with it.
CV_TRY = """
import sys
sys.path.insert(0, {app!r})
from cv import libraries, tracker
sys.exit(not (tracker.PersonDetector().available and libraries.model_file().exists()))
"""


def cv_lacks(python):
    """What CV Track does not have yet: "packages", "model" or "".  "never": nor can it here."""
    there = runs(python)            # one that is still to be made will be like the one running this
    code = subprocess.run([str(python) if there else sys.executable, "-c", CV_LOOK.format(app=str(ROOT / "pc_app"))],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    lacks = {0: "", 2: "model", 3: "never"}.get(code, "packages")
    return lacks if there or lacks == "never" else "packages"


def secret():
    return ROOT / "firmware" / "shared" / "ap_secret.h"


def password_state():
    """"" when it is set, else what is the matter.  The password itself is never shown."""
    try:
        m = re.search(r'^\s*#\s*define\s+AP_PASSWORD\s+"([^"]*)"', secret().read_text(encoding="utf-8"), re.M)
    except OSError:
        return "not set"
    return "" if m and m.group(1) != PLACEHOLDER else "still the published placeholder"


# ---- Fetching --------------------------------------------------------------------

class Failed(Exception):
    """In words for whoever sits at the computer."""


def run(what, cmd):
    print("\n-- " + what, flush=True)
    try:
        code = subprocess.run([str(c) for c in cmd]).returncode
    except OSError as e:
        raise Failed("%s: it did not start: %s" % (what, e))
    if code:
        raise Failed("%s did not work (the lines above say why)" % what)


def get_cli():
    here = platform.system(), platform.machine()
    if here not in CLI_FILES:
        raise Failed("Arduino CLI: there is none for this kind of computer (%s %s) in here. "
                     "https://docs.arduino.cc/arduino-cli/installation/ has more" % here)
    name, sha, _ = CLI_FILES[here]
    with tempfile.TemporaryDirectory(prefix="pts-setup-") as d:
        packed = Path(d) / name
        # curl: it comes with every Mac and with Windows, and it knows whom to trust.  The Mac's
        # Python from python.org does not, until its "Install Certificates" has been run.
        run("Arduino CLI " + CLI_VERSION, ["curl", "-fL", "--retry", "3", "--progress-bar",
                                           "-o", packed, CLI_FROM + name])
        if hashlib.sha256(packed.read_bytes()).hexdigest() != sha:
            raise Failed("Arduino CLI: what arrived is not the file that was asked for. Nothing was "
                         "installed. Try again, and if it says so again, do not use it")
        exe = "arduino-cli.exe" if name.endswith(".zip") else "arduino-cli"
        to = ROOT / "tools" / "bin" / exe
        to.parent.mkdir(parents=True, exist_ok=True)
        if name.endswith(".zip"):
            with zipfile.ZipFile(str(packed)) as z:
                data = z.read(exe)
        else:
            with tarfile.open(str(packed)) as t:
                data = t.extractfile(exe).read()
        to.write_bytes(data)
        to.chmod(0o755)
    print("   in " + str(to))


def get_board(board, version, index):
    also = ["--additional-urls", index] if index else []
    # The list this computer has may be older than the version that is wanted.
    run("the list of " + BOARD_NAMES[board], [cli(), "core", "update-index"] + also)
    run("%s %s" % (BOARD_NAMES[board], version), [cli(), "core", "install", board + "@" + version] + also)


def get_app():
    python = own_python()
    if not (python.exists() and runs(python)):
        again = ["--clear"] if python.parent.parent.exists() else []     # its Python is gone from this computer
        run("a Python for this project alone, in .venv",
            [sys.executable, "-m", "venv"] + again + [python.parent.parent])
    # Never an hour of compiling: a Python too new for a package should say so at once.
    run("the PC app's packages", [python, "-m", "pip", "install", "--disable-pip-version-check",
                                  "--only-binary", ":all:", "-r", ROOT / "pc_app" / "requirements-app.txt"])


def get_cv():
    run("the packages for CV Track", [app_python(), "-c", CV_GET.format(app=str(ROOT / "pc_app"))])
    get_model()


def get_model():
    run("a first look with CV Track's model", [app_python(), "-c", CV_TRY.format(app=str(ROOT / "pc_app"))])


# ---- The Wi-Fi password ----------------------------------------------------------

def password_wrong(text):
    """Why a board could not use it, or ""."""
    if not 8 <= len(text) <= 63:
        return "It has to have 8 to 63 characters: with fewer the hub's network would be open to everybody."
    if re.search(r'[^!-~]|["\\]', text):
        return 'No spaces, no " and no \\, and only letters, digits and signs that every keyboard has.'
    return ""


def write_password(text):
    p = secret()
    p.write_text("// The rig's own Wi-Fi password, by tools/setup.py.  Not in git: ap_secret.h.example\n"
                 "// says what it is for.  Have the same file on every computer that flashes a board.\n"
                 "#ifndef AP_PASSWORD\n"
                 '#define AP_PASSWORD "%s"\n'
                 "#endif\n" % text, encoding="utf-8")
    try:
        p.chmod(0o600)
    except OSError:
        pass
    # build.sh sees that the file is newer than its last build.  build.bat does not, and would
    # go on putting the old password into the boards.
    if WINDOWS:
        for target in ("hub", "hubeth", "sat", "amoled"):
            shutil.rmtree(str(ROOT / ".build" / target), ignore_errors=True)


def ask_password():
    print("""
The Wi-Fi password.  The hub makes a network of its own; a phone or a tablet needs the
password to join it, and a board takes an update without a cable only from a computer that
has the same one.  At least 8 characters.  It is not shown while you type.
""")
    while True:
        try:
            one = getpass.getpass("  Password (only Enter: later): ")
        except EOFError:
            one = ""
        if not one:
            print("  Left for later:  %s --password" % HOW)
            return
        why = password_wrong(one)
        if why:
            print("  " + why)
        elif getpass.getpass("  Once more: ") != one:
            print("  Those two were not the same.")
        else:
            write_password(one)
            print("  Set.  Every board flashed from now on has it.")
            return


# ---- The whole of it -------------------------------------------------------------

HOW = ("py tools\\setup.py" if WINDOWS else "python3 tools/setup.py")
AGAIN = " ".join([HOW] + sys.argv[1:])      # with the same options: without --app it would fetch the compilers, too


def yes(question, default=True):
    try:
        said = input("%s [%s] " % (question, "Y/n" if default else "y/N")).strip().lower()
    except EOFError:                    # nobody is there
        return False
    return said.startswith("y") if said else default


class Missing:
    """One thing that is not here: how much it is to fetch and on the disk, and what gets it."""

    def __init__(self, what, mb, gb, get, question="", cli=False, room=0):
        self.what, self.mb, self.gb, self.get = what, mb, gb, get
        self.room = room or gb          # free while it is put in: the old version goes last
        self.question = question        # it can do without this one, so it is asked by itself
        self.cli = cli                  # comes through the Arduino CLI


def look(boards=True):
    """A line for each part, and what is missing."""
    todo = []

    def line(name, state, fine):
        print("   %-18s %s" % (name, state if fine else state + "   <--"))

    line("Python", "%d.%d.%d" % sys.version_info[:3], True)
    if boards:
        if cli():
            line("Arduino CLI", "ok", True)
        else:
            mb = CLI_FILES.get((platform.system(), platform.machine()), ("", "", 18))[2]
            line("Arduino CLI", "not here", False)
            todo.append(Missing("Arduino CLI", mb, 0.05, get_cli))
        there = boards_there()
        for board, version, index, mb, gb in BOARDS:
            name, has = BOARD_NAMES[board], there.get(board)
            get = lambda b=board, v=version, i=index: get_board(b, v, i)
            if has == version:
                line(name, "ok (%s)" % has, True)
            elif has:
                line(name, "%s is here; everything is tested with %s" % (has, version), False)
                # Somebody's own Arduino projects may count on the one that is there.
                todo.append(Missing(name, mb, 0, get, cli=True, room=gb, question=(
                    "%s: change %s to %s (%d MB)?  The Arduino IDE on this computer uses the same one."
                    % (name, has, version, mb))))
            else:
                line(name, "not here", False)
                todo.append(Missing(name, mb, gb, get, cli=True))
    python = app_python()
    if has_app(python):
        line("PC app", "ok (in %s)" % (".venv" if python == own_python() else "the Python you have"), True)
    else:
        line("PC app", "its packages are not here", False)
        todo.append(Missing("the PC app's packages", APP_MB, 0.4, get_app))
    lacks = cv_lacks(python)
    if not lacks:
        line("CV Track", "ok", True)
    elif lacks == "never":
        line("CV Track", "on a Mac with an Intel chip only with Python 3.12; the rest works", True)
    elif lacks == "model":
        line("CV Track", "its model is not here; the app fetches it when you press Start Feed", True)
        todo.append(Missing("CV Track's model", MODEL_MB, 0.01, get_model, question=(
            "Fetch the model that CV Track finds people with (%d MB)?  The app can do it later, too." % MODEL_MB)))
    else:
        line("CV Track", "its packages are not here; the app offers to fetch them when you press it", True)
        todo.append(Missing("CV Track's packages", CV_MB, 1.3, get_cv, question=(
            "Fetch what CV Track needs as well (%d MB)?  The app can do it later, too." % CV_MB)))
    if boards:
        why = password_state()
        line("Wi-Fi password", why or "ok", not why)
    return todo


def next_steps():
    build = "tools\\build.bat" if WINDOWS else "tools/build.sh"
    print("""
What next
   Flash a board: plug it in, then one of
      %(b)s flash hub          the hub on a XIAO ESP32S3
      %(b)s flash hubeth       the wired hub
      %(b)s flash sat          a satellite
      %(b)s flash display      the 7-inch display, by its socket marked UART
      %(b)s flash amoled       a mount's round screen
      %(b)s flash teensy       a mount's Teensy, before it goes onto its circuit board
   Start the PC app:
      %(p)s
   In VS Code all of them are in Terminal > Run Task...""" % {
        "b": build, "p": "py pc_app\\main.py" if WINDOWS else "python3 pc_app/main.py"})


def main(argv=None):
    ap = argparse.ArgumentParser(prog="setup.py", description="Sets this computer up for the project.")
    ap.add_argument("--check", action="store_true", help="only look, change nothing")
    ap.add_argument("--app", action="store_true", help="only what the PC app needs")
    ap.add_argument("--venv", action="store_true", help="the app's packages into .venv, even if this Python has them already")
    ap.add_argument("--password", action="store_true", help="only set the Wi-Fi password")
    ap.add_argument("--yes", action="store_true", help="do not ask")
    a = ap.parse_args(argv)
    global only_venv
    only_venv = a.venv

    if sys.version_info[:2] < OLDEST_PYTHON:
        print("This is Python %d.%d, and the PC app needs %d.%d or newer." % (sys.version_info[:2] + OLDEST_PYTHON))
        print("Get it from https://www.python.org/downloads/ and run this again.")
        print("Just installed it?  Close this window (and VS Code) and open it again first.")
        return 1
    if a.password:
        ask_password()
        return 0

    print("This computer")
    todo = look(boards=not a.app)
    needed = [m for m in todo if not m.question]
    if a.check:
        return 1 if needed else 0

    # Every question comes before the long part: nobody has to sit and wait for one.
    print()
    want = needed + [m for m in todo if m.question and not a.yes
                     and yes(m.question, default=bool(needed) and not m.cli)]
    if want:
        mb, gb = sum(m.mb for m in want), sum(m.gb for m in want)
        print("To fetch: %s.\nThat is about %s%s."
              % (", ".join(m.what for m in want), "%.1f GB" % (mb / 1000.0) if mb > 999 else "%d MB" % mb,
                 ", and takes %.0f GB on the disk" % gb if gb >= 1 else ""))
        free = shutil.disk_usage(str(Path.home())).free / 1e9
        if free < sum(m.room for m in want) + 1:
            print("This disk has only %.0f GB free.  That is not enough." % free)
            return 1
        if not a.yes and not yes("Go on?"):
            return 0
    if not a.app and not a.yes and password_state():
        ask_password()

    wrong = []
    for m in want:
        if m.cli and not cli():
            continue
        try:
            m.get()
        except Failed as e:
            wrong.append(str(e))
    if want:
        print("\n" + "=" * 78 + "\nThis computer, now")
        look(boards=not a.app)
    if wrong:
        print("\nNot done:\n   " + "\n   ".join(wrong))
        print("\nRun it again to go on from here:  " + AGAIN)
        return 1
    next_steps()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped.  Run it again to go on:  " + AGAIN)
        sys.exit(1)
