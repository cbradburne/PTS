"""
Camera Mount Controller — entry point.

Run with:
    python main.py
"""

# First:   python3 tools/setup.py --app, in the project's folder      (Windows: py tools\setup.py --app)
# CV Track says so if it still misses a library, and installs it: see cv/libraries.py.

from __future__ import annotations

import os
import sys
import logging
import logging.handlers
from pathlib import Path

# With the Python that has the app's packages, whichever one this was started with.
if __name__ == "__main__":
    import own_python
    own_python.go_on_or_hand_over()

# One copy at a time, decided before anything else happens: a second copy must
# not open comms.log, connect to the hub or read the joystick.  It brings the
# running copy to the front and exits.  See single_instance.py.
if __name__ == "__main__":
    import single_instance
    _INSTANCE = single_instance.claim_or_hand_over()

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")   # no stdout banner

# pygame is not loaded in this process: the controller is read in a process of
# its own (motion/pad_reader.py).  cv2 used to be imported here together with
# pygame inside an OS-level stderr quiet window, because each bundles its own
# libSDL2 and on macOS loading both printed ~17 "Class SDLxxx is implemented in
# both…" lines.  cv2 alone prints nothing.  It stays out while CV Track misses a library:
# pip cannot put right what is in use.
from cv import libraries
libraries.load()

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt

from comms.bridge import Bridge
from comms.mount_manager import MountManager
from config.mount_config import load_config
from config.position_store import PositionStore
from motion.joystick import JoystickHandler
from ui.main_window import MainWindow
import background_writer

# ── Logging: console + rotating file ────────────────────────────────────────
# Each is written by a thread of its own: see background_writer.py.
# The file persists comms diagnostics (HEALTH lines + the WEDGE host/hub verdict)
# so a wedge that happens unattended/overnight survives terminal scrollback.
# Temporary diagnostic scaffolding — once the USB wedge is root-caused this can
# revert to a plain console-only basicConfig.
_LOG_FMT = "%(asctime)s  %(levelname)-8s  %(name)s — %(message)s"
_log_handlers: list[logging.Handler] = []
_terminal = background_writer.into_terminal()
if _terminal:
    _log_handlers.append(background_writer.InBackground("the terminal", _terminal, most=2_000))
try:
    _log_dir = Path(__file__).resolve().parent / "logs"
    _log_dir.mkdir(exist_ok=True)
    # 10 MB × 60 files ≈ 10 days of 24/7 logs, and utf-8 so the →/←/— glyphs
    # write cleanly on Windows.
    #
    # This said "10 files ≈ a couple of weeks" and had drifted badly: measured
    # 2026-09-10, one 10 MB file covers 4.15 HOURS, so ten of them held 1.9 days,
    # not fourteen. The rig talks far more than when that was written — five
    # mounts, two satellites, 50 PINGs per 10 s per node, and health lines that
    # have grown several fields. Left alone, a four-day trip would have
    # overwritten the first fifty hours, which on this rig is exactly where a
    # sporadic wedge tends to be.
    #
    # 60 files is 600 MB. Sized for the fault, not the quiet case: a stalling
    # run logs roughly twice as fast, and it still covers five days at that rate.
    _log_file = logging.handlers.RotatingFileHandler(
        _log_dir / "comms.log", maxBytes=10 * 1024 * 1024, backupCount=60,
        encoding="utf-8")
    _log_handlers.append(background_writer.InBackground(
        "the disk", background_writer.into_file(_log_file), most=20_000,
        wait=0.02, end=10.0))
except OSError as e:
    # A logging-setup failure must never stop the app launching.
    print(f"WARNING: could not open log file: {e}", file=sys.stderr)

logging.basicConfig(level=logging.INFO, format=_LOG_FMT, handlers=_log_handlers)
log = logging.getLogger(__name__)

# Before anything else can fail: under PyQt6 an error that escapes a button
# handler or timer otherwise aborts the whole app.  See error_hook.py.
import error_hook
error_hook.install()
libraries.report()

def main() -> None:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    import no_app_nap
    no_app_nap.stay_awake()

    # Dark palette
    from PyQt6.QtGui import QPalette, QColor
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window,          QColor("#121212"))
    palette.setColor(QPalette.ColorRole.WindowText,      QColor("#CFD8DC"))
    palette.setColor(QPalette.ColorRole.Base,            QColor("#1E1E1E"))
    palette.setColor(QPalette.ColorRole.AlternateBase,   QColor("#2A2A2A"))
    palette.setColor(QPalette.ColorRole.ToolTipBase,     QColor("#263238"))
    palette.setColor(QPalette.ColorRole.ToolTipText,     QColor("#CFD8DC"))
    palette.setColor(QPalette.ColorRole.Text,            QColor("#CFD8DC"))
    palette.setColor(QPalette.ColorRole.Button,          QColor("#263238"))
    palette.setColor(QPalette.ColorRole.ButtonText,      QColor("#CFD8DC"))
    palette.setColor(QPalette.ColorRole.BrightText,      QColor("#FFFFFF"))
    palette.setColor(QPalette.ColorRole.Link,            QColor("#4FC3F7"))
    palette.setColor(QPalette.ColorRole.Highlight,       QColor("#1565C0"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    #palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#A2A500"))
    app.setPalette(palette)

    # Core objects
    config   = load_config()
    from ui import virtual_keyboard
    virtual_keyboard.set_enabled(config.virtual_keyboard)
    store    = PositionStore()
    # Names (50 positions + 5 cameras) are the hub's since 2026-09-26 — see
    # config/name_sync.py.  Until it answers, show what it last said
    # (Documents/PTS/hub_names.json); a PC that has never met such a hub opens
    # on Default.json as before.  See config/name_store.py.
    from config import name_store
    name_store.load_startup(store, config)
    bridge   = Bridge()
    mm       = MountManager(bridge)
    mm.set_log_moves(config.log_moves)      # comms/position_log.py; off unless ticked
    joystick = JoystickHandler(deadzone=config.joystick_deadzone)
    joystick.init()

    # No OSC server here.  It lives in the hub — see docs/companion.md.
    #
    # There were two, both on port 9700 and both answering /pts/cam/N/..., and
    # they had drifted: tally and record existed only in this one, autofocus and
    # zoom only in the hub's.  Companion talks to the hub, so a tally button
    # sent a perfectly good message to a server that had never heard of tally
    # and dropped it without a word.  Two address spaces that can disagree is
    # the fault; one that cannot is the fix.
    #
    # The hub is also the right survivor: it is always on, and this app is not.

    window = MainWindow(config, bridge, mm, store, joystick)
    window.show()

    # A later launch rings here, and this window comes forward instead of a
    # second app starting (single_instance.py).
    import single_instance
    inst = globals().get("_INSTANCE")
    if inst is not None:
        log.info("PC APP one copy: %s", inst.how)
    doorbell = single_instance.Doorbell(lambda: _bring_forward(window))  # noqa: F841 — kept alive

    sys.exit(app.exec())


def _bring_forward(window) -> None:
    """A second copy was launched and has closed: show this one instead."""
    if window.isMinimized():
        window.showNormal()
    window.show()
    window.raise_()
    window.activateWindow()
    log.info("PC APP: a second copy was started and closed itself; "
             "this window was brought to the front")

if __name__ == "__main__":
    main()