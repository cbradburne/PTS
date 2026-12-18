"""
PTS multicam tracker — finds people in every camera's window of the ATEM
multiview and shows, on a web page, who each camera would follow.

WATCH ONLY: nothing in this package sends anything to the hub or to a mount.
Run it with `python3 multicam --demo` from the repository (see __main__.py).

It shares the PC app's person detector (pc_app/cv/tracker.py), so the PC app's
folder is put on the import path here, once, for every module in the package.
"""
import sys
from pathlib import Path

_PC_APP = str(Path(__file__).resolve().parent.parent / "pc_app")
if _PC_APP not in sys.path:
    sys.path.insert(0, _PC_APP)
