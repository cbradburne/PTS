"""The PC app starts with whichever Python was typed, as long as one here has its packages.

tools/setup.py puts them into the project's own .venv.  "python3 pc_app/main.py" is the
computer's Python, which has none of them: that was "No module named 'PyQt6'".

Played with the app's own first lines, in a project made for this, with Pythons made for
this and packages that are empty:

  1. this Python has the packages      it goes on, and starts nothing else
  2. it has not, and .venv has         .venv's takes over: same words, same answer, once
  3. nobody has them                   which Python this is, and the line to type; no traceback
                                       (that it helps: test_setup.py types it)
  4. a .venv whose Python is gone      the same (Homebrew does that when it updates Python)
  5. main.py asks before anything else, and the game controller's process is the same Python

Run directly, or via tools/run_tests.sh.
"""
import ast
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import venv

REPO = pathlib.Path(__file__).resolve().parent.parent
top = pathlib.Path(tempfile.mkdtemp(prefix="pts-own-python-")).resolve()      # a Mac has two names for it
WIN = os.name == "nt"


def python(home):
    return home / ("Scripts/python.exe" if WIN else "bin/python")


MAIN = """import sys
if __name__ == "__main__":
    import own_python
    own_python.go_on_or_hand_over()
import PyQt6, serial
print("running in", sys.prefix, sys.argv[1:], flush=True)
sys.exit(7)
"""


def project(name, packages=True, home=True):
    p = top / name / "the project"
    (p / "pc_app").mkdir(parents=True)
    shutil.copy(REPO / "pc_app/own_python.py", p / "pc_app")
    (p / "pc_app/main.py").write_text(MAIN)
    if home:
        venv.create(p / ".venv", symlinks=not WIN)
        if packages:
            give(p / ".venv")
    return p


def give(home):
    site = next(home.rglob("site-packages"))
    for m in ("PyQt6", "serial"):
        (site / m).mkdir()
        (site / m / "__init__.py").write_text("")


def start(py, where, *args):
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    began = time.monotonic()
    r = subprocess.run([str(py), "pc_app/main.py", *args], cwd=where, env=env, capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout.strip(), r.stderr.strip(), time.monotonic() - began


try:
    bare, full = top / "bare", top / "full"
    venv.create(bare, symlinks=not WIN)
    venv.create(full, symlinks=not WIN)
    give(full)

    code, out, err, _ = start(python(full), project("one", home=False), "--x", "a b")
    assert (code, err) == (7, "") and out.startswith("running in") and "full" in out and "['--x', 'a b']" in out, (code, out, err)
    both = project("both")
    assert "full" in start(python(full), both)[1], "it has the packages itself: nobody else is needed"
    print("1. this Python has them: it goes on   OK")

    code, out, err, took = start(python(bare), both, "--x", "a b")
    assert (code, err) == (7, "") and out.count("running in") == 1 and ".venv" in out and "['--x', 'a b']" in out, (code, out, err)
    print(f"2. .venv has them: that one takes over, in {took:.1f} s   OK")

    how = f"\n\n    {'py tools' + chr(92) if WIN else 'python3 tools/'}setup.py --app --venv"
    for name, p in (("no .venv", project("none", home=False)), ("an empty .venv", project("empty", packages=False))):
        for py in (python(bare), python(p / ".venv")) if (p / ".venv").exists() else (python(bare),):
            code, out, err, _ = start(py, p)
            assert code == 1 and err.endswith(how) and "Traceback" not in err and not out, (name, py, code, out, err)
            used = p / ".venv" if (p / ".venv").exists() else bare          # the one it came to in the end
            assert f"{sys.version.split()[0]}, {python(used).parent}" in err, ("which Python is it?", used, err)
    as_nt = "import os, sys; sys.path.insert(0, 'pc_app'); import own_python; os.name = 'nt'; own_python.go_on_or_hand_over()"
    r = subprocess.run([str(python(bare)), "-c", as_nt], cwd=project("nt", home=False), capture_output=True, text=True)
    assert r.returncode == 1 and r.stderr.rstrip().endswith("\n\n    py tools\\setup.py --app --venv"), (r.returncode, r.stderr)
    print("3. nobody has them: it says which Python this is, and what to type, on Windows too   OK")

    gone = project("gone")
    python(gone / ".venv").unlink()
    if not WIN:
        python(gone / ".venv").symlink_to(top / "was/here/python3.11")
    code, out, err, _ = start(python(bare), gone)
    assert code == 1 and err.endswith(how) and "Traceback" not in err, (code, out, err)
    print("4. its Python is gone: the same   OK")
finally:
    shutil.rmtree(top, ignore_errors=True)

tree = ast.parse((REPO / "pc_app/main.py").read_text(encoding="utf-8"))
calls = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) == "own_python.go_on_or_hand_over"]
own = {"own_python"} | set(sys.stdlib_module_names)
later = [n.lineno for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
         for m in ([n.module] if isinstance(n, ast.ImportFrom) else [a.name for a in n.names]) if m.split(".")[0] not in own]
assert len(calls) == 1 and calls[0] < min(later), f"line {min(later)} of main.py needs something before own_python is asked ({calls})"
pad = (REPO / "pc_app/motion/joystick.py").read_text(encoding="utf-8")
assert "sys.executable" in pad, "the game controller's process is some other Python, without pygame"
print("5. main.py asks first of all   OK")

print("\nALL CHECKS PASSED")
