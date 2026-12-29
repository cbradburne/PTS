"""A subject switch with the slider parked must land both axes together.

Reported on 2026-08-27: switching subject in look-at mode with the slider
stationary, pan and tilt do not arrive together — one stops while the other is
still running. It looks correct while the slider IS moving.

That difference is the whole diagnosis. A switch during a look-at move goes
through setLookAtSubject()'s blend, which drives pan and tilt off one phase, so
they land together by construction. Parked, the mount is not in
STATE_LOOK_AT_MOVE, so CMD_SWITCH_SUBJECT takes an entirely different path:

    mount.aimAtSubject(_active_pt_preset);   ->   moveTo(..., sync=false)

and sync=false means each axis runs at its own full preset speed. Whichever has
less to travel finishes first and sits there.

The comment defending sync=false had it backwards — it said syncing "would make
one axis crawl". Sync scales the axis that would arrive EARLY down to match the
one that takes longest; the dominant axis stays at full preset speed. The move
takes exactly as long either way. The only question is whether the short axis
spends that time moving or spends it stopped.

At preset 4 (15 deg/s) a 90 degree pan with 3 degrees of tilt had the tilt
finish 5.8 seconds before the pan.

Slot recalls have always synced. This is the same expectation applied to the
same kind of move.

test_look_at_run.py runs parked switches on the mount's own motion code: pan and
tilt land together, in the time the longer way takes at the preset, and nothing
else moves.  Here: which of the two paths a switch takes, and the blend's.

Run directly, or via tools/run_tests.sh with the rest.
"""
import os, sys, pathlib, re
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent

CPP = (REPO / "firmware/teensy41_mount/MountMotion.cpp").read_text()
INO = (REPO / "firmware/teensy41_mount/teensy41_mount.ino").read_text()


def code_only(text):
    return "\n".join(l if l.find("//") < 0 else l[:l.find("//")]
                     for l in text.splitlines())


# ---- 1. the parked path is a goto, not the blend ---------------------------
print("1. what a parked switch actually does:")
h = INO[INO.index("case CMD_SWITCH_SUBJECT:"):]
h = h[:h.index("\n        default:")]
assert "mount.setLookAtSubject(" in h, "the switch no longer tells the tracker"
assert "mount.aimAtSubject(_active_pt_preset);" in h, \
    "a parked switch no longer re-aims at all"
assert "getState() == STATE_LOOK_AT_MOVE" in h, \
    "the two cases are no longer told apart, so one of them is being handled\n" \
    "    by machinery built for the other"
print("   moving -> the blend; parked -> aimAtSubject()      OK")

# ---- 2. the moving case is untouched ---------------------------------------
# It already worked, and it works by a different mechanism. A change here must
# not have reached it.
print("\n2. a switch while the slider IS moving:")
aimnow = code_only(CPP[CPP.index("void MountMotion::_laAimNow("):])
aimnow = aimnow[:aimnow.index("\n}")]
assert "*pan_deg  = pan_a  + (pan_b  - pan_a)  * e;" in aimnow and \
       "*tilt_deg = tilt_a + (tilt_b - tilt_a) * e;" in aimnow, \
    "the blend no longer drives both axes from one phase"
assert aimnow.count("_laBlendPhase()") == 1, \
    "pan and tilt no longer share a single phase, so they would stop landing\n" \
    "    together during a slider move as well"
print("   still one phase for both axes, unchanged            OK")

print("\nALL CHECKS PASSED")
