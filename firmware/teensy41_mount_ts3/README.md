# The mount's Teensy firmware

What runs on a mount's Teensy 4.1, on **TeensyStep 3.0.0**.  `tools/build.sh flash
teensy` puts it on, and our own five mounts have run it since 2026-12-15.
`firmware/teensy41_mount` is the same firmware on our TeensyStep4 copy, the older
one.  It is kept in step with this one, to go back to (`teensyts4`).

## What is in it

| File | Against the older one (`firmware/teensy41_mount`) |
|---|---|
| `MountMotion.cpp` | the same file, unchanged |
| `MountMotion.h` | the same, except that it includes `ts4_on_ts3.h` instead of `<teensystep4.h>` |
| `teensy41_mount_ts3.ino` | the same, plus the lines marked `(TS3)`: a note in the header, its own name (which firmware it is, and which it takes as an update), a second banner line, and TeensyStep 3's reports in `loop()` |
| `ts4_on_ts3.h` | **the port**: TeensyStep4's interface, as MountMotion uses it, on TeensyStep 3. Each call's mapping is described at its top |
| `protocol.h`, `shared` | the same |

So the motion code is the same in both; only the library under it differs.
`tools/test_teensy_ts3.py` keeps it that way: a change to one of them fails it
until the other has it too.  It also checks the mapping against a stand-in
for TeensyStep 3.  The suites that run the motion code (`tools/mount_motion_rig.py`)
build it over both libraries' real source.

## Build and flash

```bash
tools/build.sh flash teensy
```

On Windows: `tools\build.bat flash teensy COMxx`.  The older one is
`tools/build.sh flash teensyts4`.  Re-home and set ref 0/0 afterwards, as after any
Teensy flash.

From then on a newer version of the same firmware can come without a cable (the
manual's "Updating without a cable").  Changing between `teensy` and `teensyts4`
cannot: each takes only its own.

(Until January 2027 the two were called `teensyts3` and `teensy`.  Inside the
firmware they still are: a Teensy takes an update by that name, so it stays.)

The build uses the repo's `libraries/TeensyStep` (3.0.0).  The Arduino IDE
would use whichever TeensyStep it has installed — 2.3.4 on this Mac — and
fail, so build it with the script.

On the USB serial monitor (115200) the banner reads `TeensyStep 3
(firmware/teensy41_mount_ts3)`, and anything TeensyStep 3 reports prints as
`[TS3] … error(s), last: …` or `[TS3] … warning(s), last: …`, at most once a
second.

## Against TeensyStep4

Kept as the older one does it, so that any difference is the library's:
- how `setMaxSpeed()`, `setAcceleration()` and the speed override behave, the
  acceleration limit of v²/2 included;
- a rotation's stop, which takes effect at once (see below).

TeensyStep 3's own, the things to watch:
- **Pull-in speed: 100 steps/s**, TeensyStep 3's default, which the port sets
  because the planning of a move has to know it (`startSpeed()`).  Below it a
  motor starts, stops and reverses without a ramp.  TeensyStep4 starts every move
  at 200 steps/s.  Shows in the slowest moves: the start and end of a slow pan or
  tilt, CV tracking at low speed, the zoom.
- **The ramp** is decided again at every step from the current speed and the
  goal: speed changes during a move, reversals, a recall's landing.
- **STEP pulse and DIR setup time: 5 µs each**, TeensyStep 3's defaults, made
  by the timer rather than waited out inside the interrupt.  (Ours were cut
  from 8 and 5 µs to 1 µs because that waiting starved the interrupt.)
- **The step interrupts run at priority 48**, ahead of the serial port to the
  ESP32 and the StallGuard pins.  Watch for lost commands and for limit finds.
- **Timers** are taken at the start of a move and given back at its end by
  TeensyStep 3 itself; none of our timer fixes are needed.
- Memory: about 9 KB more code and 32 KB more RAM than the older one; 336 KB of
  RAM is still free.

## A rotation stops dead, in both

Our TeensyStep4's rotation interrupt stops a motor the moment its target speed
is 0.  So `stopAsync()` on a rotating axis never decelerates.  The acceleration
MountMotion sets just before it (`JOG_STOP_ACCEL_SCALE`, "Soft stop —
decelerate gently") is never used.  A joystick hides this, because the PC app
and the displays ease the speed down before they send the stop.  But the jog
watchdog stops the axis from full speed.  (So does a soft limit, in either build
and whatever the setting below: it must not run on.)

`TS3_SOFT_STOP`, at the top of `ts4_on_ts3.h`, chooses:
- **0, the default:** at once, as the older one;
- **1:** decelerate at that acceleration, as MountMotion's comments intend.  A
  stick let go then runs on by v²/2a.

A move to a position is not a rotation and does not depend on this: it always
eases to its target, and to rest when it is given up.

The Teensy toolchain takes no extra compiler flags from the build script, so
this is a change to the header, not an environment variable.

## What to try after changing from one to the other

- **Jog** each axis, slow and fast: reversals and letting go of the stick, from
  the PC app, a display's controller and the web app.
- **GOTO** between stored positions on slow and fast presets.  Does it land
  where it was stored?
- **Changing your mind**: a second recall in the middle of the first, ahead of
  the camera and behind it; a stick taken in the middle of a recall; the speed
  dial turned down with a stick held.  Each should blend, with nothing stopping
  dead, running on or creeping.
- **Runs**: positions, and look-at.
- **Look-at**: slides with and without a subject, switches mid-move and while
  the head is still turning to the last one, a slide by hand with a subject
  chosen, CV tracking at low speed.
- **Limit finds and homing** (slider, zoom): the `FIND RUN` lines in the PC log,
  one for each run at an end stop, and `LIMIT FIND` at the end.  Every stop is
  touched twice and noticed at once, and the crossings agree to within 320 steps
  (2 mm on the slider).  Each ends just inside the limits: a position stored right
  there, and recalled from the other end, comes back exactly.
- **E-STOP.**
- **A long session**: return to a stored position afterwards and compare, for
  lost steps.
