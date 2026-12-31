"""
Keeps macOS from putting the app to sleep while it runs.

macOS slows an app down once nobody can see its window ("App Nap"): because another one
covers it, it is in another Space, or a remote screen was closed.  Its timers and its
serial port are then served seconds late.  On 2026-12-23 the app stood still for 25 s
at a time and greyed a mount that was fine, one second after a remote screen closed.

Asking for that alone was half of it.  A minute after the window is out of sight macOS
still took back two things, the disk and the processor, and on 2026-12-31 the app stood
still again, for 26 s, while the lens should have followed a subject.  Those two stay if
the app says that it cannot wait for them either.  To see what macOS really does:
    log stream --predicate 'process == "runningboardd"' | grep "AppNap state"
All is well while it says disk:N and cpu:N a minute after the window has gone.

The computer's own sleep, and the display's, stay as they are set.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import logging
import sys
from ctypes import c_char_p, c_uint64, c_void_p

log = logging.getLogger(__name__)

# From NSProcessInfo.h: NSActivityUserInitiatedAllowingIdleSystemSleep and
# NSActivityLatencyCritical
_USER_INITIATED   = 0x00EFFFFF
_LATENCY_CRITICAL = 0xFF00000000


def stay_awake() -> bool:
    """For as long as the app runs.  True if macOS took it."""
    if sys.platform != "darwin":
        return False
    try:
        ctypes.cdll.LoadLibrary(ctypes.util.find_library("Foundation"))
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        objc.objc_getClass.restype = objc.sel_registerName.restype = c_void_p
        objc.objc_getClass.argtypes = objc.sel_registerName.argtypes = [c_char_p]

        def send(to, message: bytes, *args, types=()):
            call = ctypes.CFUNCTYPE(c_void_p, c_void_p, c_void_p, *types)(("objc_msgSend", objc))
            return call(to, objc.sel_registerName(message), *args)

        why = send(objc.objc_getClass(b"NSString"), b"stringWithUTF8String:",
                   b"Camera mounts are controlled from here", types=(c_char_p,))
        process = send(objc.objc_getClass(b"NSProcessInfo"), b"processInfo")
        activity = send(process, b"beginActivityWithOptions:reason:",
                        _USER_INITIATED | _LATENCY_CRITICAL, why, types=(c_uint64, c_void_p))
        # It lasts until this is let go of, and nothing ever does.
        return bool(activity and send(activity, b"retain"))
    except Exception:
        log.warning("macOS may slow the app down while its window is out of sight", exc_info=True)
        return False
