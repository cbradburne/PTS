#pragma once
/*
 * fw_versions.h — the version of each firmware, and what is new in it.
 *
 * Every board sends its number along with its health report, every ten seconds
 * (shared/fw_info.h).  The PC app reads this file in its own copy of the
 * project, so it can say which boards run something older, and what they are
 * missing: Config > Mounts.
 *
 * One number for each firmware, counting up from 1.  A board that sends none was
 * flashed before there were numbers.
 *
 * Not to be edited by hand.  tools/fw_version.py does it, and writes down what
 * the firmware was made of at the time:
 *
 *     python3 tools/fw_version.py                       what has changed since
 *     python3 tools/fw_version.py new amoled "..."      a new version, and what is new
 *     python3 tools/fw_version.py same amoled           changed, but not for this board
 *
 * tools/test_fw_versions.py fails while a firmware has changed and neither was
 * done, so one number never stands for two different firmwares.
 *
 * The names are the ones tools/build.sh takes.  "hub" is both hubs, hub and
 * hubeth: one source, so one number.
 */

// ── hub ─────────────────────────────────────────────────────────────────────
//   6  2026-12-26  An E-STOP, from any device, ends CV Track and the jogs of an OSC
//                  button, and a stick that is still held does nothing until it has
//                  been let go: each used to set the camera going again at once. The
//                  person tracker's page gets each camera's lens and recording format,
//                  which set how fast it follows.
//   5  2026-12-25  Stored positions have a thin white border in the web app, no longer
//                  a red one. Red is left to the camera on air.
//   4  2026-12-25  On a computer's USB port it no longer loses part of what the PC app
//                  sends while an update is going through. Updates over USB take a
//                  fraction of the time, and no command given meanwhile is lost.
//   3  2026-12-25  Home Zoom, Home Slider and Ref 0/0 in the web app: hold a camera's
//                  button for half a second. The web app's E-STOP goes out as it is
//                  touched, not when the finger lifts.
//   2  2026-12-25  A new version that has not proven itself yet waits for the end of a
//                  move before it goes back to the one before.
//   1  2026-12-25  Says which version it runs, and takes new ones without a cable. Red
//                  and green borders for the cameras on air and on preview, from an ATEM
//                  or over OSC. Locations: each with its own cameras, switcher and
//                  screens. Camera numbers up to 20. The person tracker's windows come
//                  from the switcher.
#define FW_VERSION_HUB        6

// ── sat ─────────────────────────────────────────────────────────────────────
//   4  2026-12-25  Stored positions have a thin white border in the web app, no longer
//                  a red one. Red is left to the camera on air.
//   3  2026-12-25  Home Zoom, Home Slider and Ref 0/0 in the web app: hold a camera's
//                  button for half a second. The web app's E-STOP goes out as it is
//                  touched, not when the finger lifts.
//   2  2026-12-25  A new version that has not proven itself yet waits for the end of a
//                  move before it goes back to the one before.
//   1  2026-12-25  Says which version it runs, takes new ones without a cable, and keeps
//                  the name and channel it was flashed with. Camera numbers up to 20. A
//                  mount that gets another number keeps its connection.
#define FW_VERSION_SAT        4

// ── amoled ──────────────────────────────────────────────────────────────────
//   4  2026-12-26  With the spirit level open the mount keeps up with its commands. One
//                  stray tap on the screen opens it, and used to make the mount do
//                  everything about a second late, and after a while start itself
//                  again. An E-STOP goes to the Teensy the moment the radio hears it,
//                  whatever the screen is doing, and no move that was still waiting is
//                  carried out after it.
//   3  2026-12-25  Stored positions have a white ring, no longer a red dot. Red is left
//                  to the camera on air.
//   2  2026-12-25  Passes new versions on to the Teensy behind it. One on trial waits
//                  for the end of a move before it goes back to the one before.
//   1  2026-12-25  Says which version it runs, and takes new ones without a cable. The
//                  ring is red on air and green on preview. Camera numbers up to 20,
//                  from a number pad in SETUP.
#define FW_VERSION_AMOLED     4

// ── teensy ──────────────────────────────────────────────────────────────────
//   4  2026-12-29  Look-at takes subjects behind the slider as well as in front of it:
//                  turn the camera round and teach them the same way.
//   3  2026-12-25  A pan, tilt or zoom arrow in the PC app no longer stops a slider
//                  that is on its way, while a subject is taught or on a run to an end.
//                  An arrow moves its own axis only.
//   2  2026-12-25  Takes new versions without a cable, through the round screen in
//                  front of it. After a restart it says that its subjects are gone, so
//                  no screen goes on showing them. The reason it gives for its last
//                  restart is the right one.
//   1  2026-12-25  Says which version it runs. The usual settings for finding limits are
//                  now 40 at 25 mm/s for the slider and 70 at 180 degrees a second for
//                  the zoom. A mount from before takes them over once, at its first
//                  start.
#define FW_VERSION_TEENSY     4

// ── teensyts3 ───────────────────────────────────────────────────────────────
//   4  2026-12-29  Look-at takes subjects behind the slider as well as in front of it:
//                  turn the camera round and teach them the same way.
//   3  2026-12-25  A pan, tilt or zoom arrow in the PC app no longer stops a slider
//                  that is on its way, while a subject is taught or on a run to an end.
//                  An arrow moves its own axis only.
//   2  2026-12-25  Takes new versions without a cable, through the round screen in
//                  front of it. After a restart it says that its subjects are gone, so
//                  no screen goes on showing them. The reason it gives for its last
//                  restart is the right one.
//   1  2026-12-25  Says which version it runs. The usual settings for finding limits are
//                  now 40 at 25 mm/s for the slider and 70 at 180 degrees a second for
//                  the zoom. A mount from before takes them over once, at its first
//                  start.
#define FW_VERSION_TEENSYTS3  4

// ── p4display ───────────────────────────────────────────────────────────────
//   3  2026-12-25  Stored positions have a thin white border, and on Home a white ring,
//                  no longer red. Red is left to the camera on air. A subject chosen on
//                  one screen shows on the others at once.
//   2  2026-12-25  Home Zoom, Home Slider and Ref 0/0: hold a camera's tile or button
//                  for half a second. Letting go of the stick with another finger still
//                  on the zoom no longer swings the camera. E-STOP goes out as it is
//                  touched.
//   1  2026-12-25  Says which version it runs. Red and green borders. The cameras of the
//                  location it is at, with numbers up to 20. The mounts are in Config,
//                  and the bar at the top has more room.
#define FW_VERSION_P4DISPLAY  3
