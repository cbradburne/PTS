"""
The app starts with the Python that has its packages.

tools/setup.py puts them into .venv beside pc_app, and not into the computer's own Python.
Whoever then starts main.py the usual way, or with VS Code's run button before .venv is
chosen there, would get "No module named 'PyQt6'".  So main.py asks here first, before
anything else: it goes on if this Python has them, passes over to .venv's if that is there,
and otherwise says which Python this is, and the one line to type.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NEEDED = ("PyQt6", "serial")            # without a game controller's pygame it does start


def _here() -> bool:
    return all(importlib.util.find_spec(m) for m in NEEDED)


def go_on_or_hand_over() -> None:
    if _here():
        return
    home = ROOT / ".venv"
    python = home / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    # Not once more from .venv's own Python: that would go round for ever.
    if python.exists() and Path(sys.prefix).resolve() != home.resolve():
        cmd = [str(python), *sys.argv]
        if os.name == "nt":             # execv there leaves the terminal at once: wait instead
            sys.exit(subprocess.call(cmd))
        sys.stdout.flush()
        os.execv(cmd[0], cmd)
    # The python3 that somebody types need not be this one (VS Code picks one by itself), and it may
    # have the packages: without --venv the setup would find nothing to do.
    how = r"py tools\setup.py --app --venv" if os.name == "nt" else "python3 tools/setup.py --app --venv"
    print(f"This Python does not have the PC app's packages ({sys.version.split()[0]}, {sys.executable}).\n"
          f"In the project's folder, this installs them:\n\n    {how}\n", file=sys.stderr)
    sys.exit(1)
