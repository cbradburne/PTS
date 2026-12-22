"""Taking the joystick during a look-at move hands over pan/tilt, not the rail.

Asked for on 2026-08-27: while the slider is travelling locked to a subject, a
joystick should move pan and tilt off the subject — dropping it, so every
client goes red — with the slider carrying on to the end of its travel. Then
re-selecting any subject re-aims and resumes the lock, still mid-travel.

At the time a joystick did nothing at all during a move. jogPanTilt() returned
at the top ("look-at owns pan/tilt") and both deselect sites in the .ino
explicitly excluded STATE_LOOK_AT_MOVE, so the commanded move was the one place
in the system that did not honour a rule everywhere else already followed:
moving pan or tilt by hand means "I am aiming somewhere else".

That took more than one attempt.  An ordinary stick sends all four axes and went
to jog(), whose look-at branch handled the zoom and returned: the borders turned
red and the head did not move.  And with the subject dropped, the tracker only
stopped steering pan and tilt, so both kept turning at the last speed it had set.

What the mount does is now run on its own motion code: test_look_at_run.py hands
the head to the joystick in the middle of a slide and back to a subject, with the
slider carrying on; test_every_axis_stops.py drops the subject, and lets the
packets of a held stick stop coming.  Here: what the sketch tells the clients.

Run directly, or via tools/run_tests.sh with the rest.
"""
import os, sys, pathlib, re
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
REPO = pathlib.Path(__file__).resolve().parent.parent

INO = (REPO / "firmware/teensy41_mount/teensy41_mount.ino").read_text()


# The mount dropping the subject is invisible unless the status goes out.
print("what the clients are told:")
for cmd, ax in (("case CMD_JOG:", "pan"), ("case CMD_MOVE_REL:", "d_pan")):
    h = INO[INO.index(cmd):]
    h = h[:h.index("\n        case ")]
    assert f"_cfg.look_at_mode && ({ax} != 0" in h, \
        f"{cmd} no longer deselects on a manual pan/tilt"
    assert "getState() != STATE_LOOK_AT_MOVE" not in h, \
        f"{cmd} excludes a look-at move again — the joystick would stop working\n" \
        "    for exactly the case this was asked for"
    assert "send_look_at_status();" in h, \
        f"{cmd} drops the subject without telling anyone, so the borders stay green"
print("   both sites deselect and broadcast, during a move    OK")

# The slider must never be a deselect trigger: sliding by hand is the one
# manual input that means "keep holding the subject".
conds = re.findall(r"if \(_cfg\.look_at_mode && \(([^)]*)\)\) \{", INO)
assert len(conds) == 2, f"expected two deselect sites, found {len(conds)}"
for c in conds:
    assert "slider" not in c, f"the slider deselects again: ({c.strip()})"
print("   the slider still does not deselect                  OK")

print("\nALL CHECKS PASSED")
