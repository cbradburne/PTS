#pragma once
/*
 * fw_versions.h — the version of each firmware, and what is new in it.
 *
 * Every board sends its number along with its health report, every ten seconds
 * (shared/fw_info.h).  The PC app reads this file in its own copy of the
 * project, so it can say which boards run something older, and what they are
 * missing: Settings > Firmware.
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
//   2  2026-12-25  A new version that has not proven itself yet waits for the end of a
//                  move before it goes back to the one before.
//   1  2026-12-25  Says which version it runs, and takes new ones without a cable. Red
//                  and green borders for the cameras on air and on preview, from an ATEM
//                  or over OSC. Locations: each with its own cameras, switcher and
//                  screens. Camera numbers up to 20. The person tracker's windows come
//                  from the switcher.
#define FW_VERSION_HUB        2

// ── sat ─────────────────────────────────────────────────────────────────────
//   2  2026-12-25  A new version that has not proven itself yet waits for the end of a
//                  move before it goes back to the one before.
//   1  2026-12-25  Says which version it runs, takes new ones without a cable, and keeps
//                  the name and channel it was flashed with. Camera numbers up to 20. A
//                  mount that gets another number keeps its connection.
#define FW_VERSION_SAT        2

// ── amoled ──────────────────────────────────────────────────────────────────
//   2  2026-12-25  Passes new versions on to the Teensy behind it. One on trial waits
//                  for the end of a move before it goes back to the one before.
//   1  2026-12-25  Says which version it runs, and takes new ones without a cable. The
//                  ring is red on air and green on preview. Camera numbers up to 20,
//                  from a number pad in SETUP.
#define FW_VERSION_AMOLED     2

// ── teensy ──────────────────────────────────────────────────────────────────
//   2  2026-12-25  Takes new versions without a cable, through the round screen in
//                  front of it. After a restart it says that its subjects are gone, so
//                  no screen goes on showing them. The reason it gives for its last
//                  restart is the right one.
//   1  2026-12-25  Says which version it runs. The usual settings for finding limits are
//                  now 40 at 25 mm/s for the slider and 70 at 180 degrees a second for
//                  the zoom. A mount from before takes them over once, at its first
//                  start.
#define FW_VERSION_TEENSY     2

// ── teensyts3 ───────────────────────────────────────────────────────────────
//   2  2026-12-25  Takes new versions without a cable, through the round screen in
//                  front of it. After a restart it says that its subjects are gone, so
//                  no screen goes on showing them. The reason it gives for its last
//                  restart is the right one.
//   1  2026-12-25  Says which version it runs. The usual settings for finding limits are
//                  now 40 at 25 mm/s for the slider and 70 at 180 degrees a second for
//                  the zoom. A mount from before takes them over once, at its first
//                  start.
#define FW_VERSION_TEENSYTS3  2

// ── p4display ───────────────────────────────────────────────────────────────
//   1  2026-12-25  Says which version it runs. Red and green borders. The cameras of the
//                  location it is at, with numbers up to 20. The mounts are in Config,
//                  and the bar at the top has more room.
#define FW_VERSION_P4DISPLAY  1
