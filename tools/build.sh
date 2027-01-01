#!/bin/sh
# build.sh — compile and flash the firmware with arduino-cli.
#
# USAGE
#   tools/build.sh                    compile the default targets (* below)
#   tools/build.sh hub display        compile only the targets named
#   tools/build.sh flash hub [port]   compile and upload one target.  The port
#                                     is found by itself when one board is
#                                     plugged in; with several, name it.
#   OPTION=value tools/build.sh ...   an option goes in front (OPTIONS below)
#
# TARGETS (* = in the default set)
#   hub        *  the hub, WiFi only (the simple kit): XIAO ESP32S3
#   hubeth     *  the hub, wired: Waveshare ESP32-S3-ETH.  Same source as hub
#   hubdemo       the XIAO hub with five made-up mounts and stored positions,
#                 for screenshots without a rig.  Flash hub to go back
#   display    *  the hub display: Waveshare ESP32-P4-WIFI6-Touch-LCD-7B
#   amoled     *  a mount's AMOLED bridge board (radio, camera Bluetooth)
#   sat        *  a satellite: Waveshare ESP32-S3-ETH
#   teensy     *  a mount's Teensy 4.1, on TeensyStep 3: what our own mounts run
#                 (firmware/teensy41_mount_ts3/README.md)
#   teensyts4  *  the same mount on our patched TeensyStep4, the older one
#   teensy-1, teensy-2, teensyts4-1, teensyts4-2
#                 the same for one of the two places in a Teensy's memory that
#                 wireless updates go to.  The PC app builds and sends them; a
#                 cable cannot put them on
#   teensyts3, p4display
#                 what teensy and display were called until January 2027.  Both
#                 still work.  teensyts4 was called teensy then
#   bench         ESP-NOW bench test, sending end: an amoled board
#   benchrx       ESP-NOW bench test, receiving end: a hubeth-type board.
#                 One sketch; set each board's role over serial (role tx/rx)
#
# OPTIONS (each is explained in full where it is used, further down)
#   hub, hubeth, hubdemo, sat (the boards that raise a WiFi access point):
#     AP_PASSWORD=...        the AP password.  Better in firmware/shared/
#                            ap_secret.h (copy the .example).  With neither,
#                            the AP gets the published placeholder
#     DIAG=1                 extra telemetry: [BCAST] on a hub, [RATE] on a sat
#   hubeth:
#     HUB_NET_COUNT=0        no frame counter in front of the network stack
#   sat:
#     SAT_NAME=Foyer         the satellite's name; _ for a space
#     SAT_CH=1               its access point's WiFi channel (default 11)
#   amoled:
#     AP_PASSWORD=...        as above: it checks wireless updates with it
#     CAM_NAME=BMPCC         the camera's Bluetooth name: one word, matched
#                            anywhere in the name (default BMPCC)
#     BLE_VERBOSE=1          Bluetooth debug logging, into .build/amoled-dbg
#     ESPNOW_TX_PACED=0      send without waiting for the send in flight
#     TEENSY_FWD_FILTER=0    forward every Teensy packet over the air, as before
#     CAM_REPLAY_MS=0        no replay of the camera's status
#     CAM_PAIR_KEEP_WIFI=1   keep WiFi on while pairing a camera (a diagnostic)
#     UI_PROFILE=1 or 2      screen timings in the health report (temporary)
#   display:
#     CHIP=prev3             a P4 older than silicon v3.00 (default: v3.x).
#                            The wrong one flashes, then restarts endlessly
#     DISPLAY_FLIP=0         the picture not turned 180° (it is by default)
#     TOUCH_MIRROR_XY=0      if taps land in the diagonally opposite corner
#     PAD_USB=0              no USB controller
#   teensy, teensyts4: none.  The Teensy toolchain ignores the compiler flags
#   this script passes, so their switches are #defines in the source:
#     TS3_SOFT_STOP          teensy, at the top of ts4_on_ts3.h.  0 (the
#                            default) stops a rotating motor at once, as
#                            teensyts4 does; 1 decelerates it
#
# On Windows, tools\build.bat builds the same targets except hubdemo, bench
# and benchrx, and takes two options only, CHIP and SAT_NAME: its top says how.
#
# Board settings from libraries/README.md are pinned in the FQBNs below, so
# there is no Tools-menu state to get wrong.  Libraries come from the repo's
# pinned libraries/ folder — the versions documented there are the versions
# compiled.  Build output goes to .build/<target>/ (gitignored).
#
# Requires: arduino-cli with the esp32 and teensy board packages.  On a computer
# without them, python3 tools/setup.py installs all three, in the versions these
# targets are tested with.  arduino-cli shares the Arduino IDE 2.x's packages in
# ~/Library/Arduino15, so an existing IDE setup needs nothing extra.

set -u

REPO="$(cd "$(dirname "$0")/.." && pwd)"
LIBS="$REPO/libraries"
OUT="$REPO/.build"

# The computer's own arduino-cli, else the one tools/setup.py fetched.
PATH="$PATH:$REPO/tools/bin"
if ! command -v arduino-cli >/dev/null 2>&1; then
    echo "The Arduino CLI is not installed on this computer.  This installs it, and"
    echo "whatever else is missing:"
    echo "  python3 tools/setup.py"
    exit 1
fi

# A value with a space cannot survive compiler.cpp.extra_flags, which arduino-cli
# splits on whitespace: the build then fails deep in the linker with
# "BMPCC": linker input file not found, naming neither this variable nor the
# file it came from.  The match is a SUBSTRING, so one word is always enough —
# CAM_NAME=BMPCC matches a camera called "Colin BMPCC".
case "${CAM_NAME:-}" in
    *\ *) echo "CAM_NAME must not contain spaces."
          echo "  It is a substring match, so use one word:"
          echo "  CAM_NAME=BMPCC   matches a camera named \"${CAM_NAME}\""
          exit 1 ;;
esac
case "${SAT_NAME:-}" in
    *\ *) echo "SAT_NAME must not contain spaces.  Use _ for a space:"
          echo "  SAT_NAME=Concert_Hall"
          exit 1 ;;
esac

# Same whitespace trap, and two more that only bite here.  A password is the one
# value nobody sees until a phone fails to join, so all three are caught now
# rather than at the venue.
case "${AP_PASSWORD:-}" in
    "")   ;;                       # unset is fine — the placeholder applies
    *\ *) echo "AP_PASSWORD must not contain spaces (it is passed as a compiler flag)."
          exit 1 ;;
    *\"*) echo "AP_PASSWORD must not contain a double quote."
          exit 1 ;;
    ?|??|???|????|?????|??????|???????)
          echo "AP_PASSWORD must be at least 8 characters — WPA2 rejects shorter,"
          echo "  and softAP() then brings the access point up OPEN rather than failing."
          exit 1 ;;
esac

# The XIAO ESP32S3 builds the same hub firmware as hubeth, WiFi-only (the sketch
# sees ARDUINO_XIAO_ESP32S3 and sets HUB_WIRED 0).  Hardware CDC for the same
# reason as hubeth: flashing with no BOOT button.  MIND THE XIAO'S KEYS: its
# CDCOnBoot menu is the reverse of the generic S3 board's — "default" is
# ENABLED and "cdc" is DISABLED — so "default" is right here and would be wrong
# on FQBN_HUBETH.
FQBN_HUB="esp32:esp32:XIAO_ESP32S3:USBMode=hwcdc,CDCOnBoot=default,PartitionScheme=default_8MB,FlashSize=8M"
FQBN_AMOLED="esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=16M,PartitionScheme=default_8MB,PSRAM=opi"
# Waveshare ESP32-S3-ETH.  GPIO33-37 are broken out on this board, so the module
# is NOT octal-PSRAM; PSRAM stays disabled until the exact variant is confirmed.
FQBN_SAT="esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=16M,PartitionScheme=default_8MB,PSRAM=disabled"
# Hardware CDC, deliberately: TinyUSB mode can require the BOOT button to
# flash, which is no good on a unit in an enclosure.  HWCDC has no
# reboot-on-DTR behaviour to disable, so the enableReboot() the XIAO hub needs
# is simply not required here.  See the note in esp32_hub_eth.ino.
FQBN_HUBETH="esp32:esp32:esp32s3:USBMode=hwcdc,CDCOnBoot=cdc,FlashSize=16M,PartitionScheme=default_8MB,PSRAM=disabled"
FQBN_TEENSY="teensy:avr:teensy41:usb=serial,speed=600,opt=o2std"
# The P4 hub display: Waveshare ESP32-P4-WIFI6-Touch-LCD-7B, 1024 x 600, with
# a USB-A port for a controller (firmware/esp32_display_p4).  ChipVariant is
# the P4's silicon revision: v3.x by default — the first board here is v3.2 —
# and CHIP=prev3 for one older than v3.00.  The flasher does not check: the
# wrong one flashes without complaint, then restarts endlessly.  USBMode=hwcdc
# keeps TinyUSB off the USB-A port the controller needs.
case "${CHIP:-}" in
    ""|v3|postv3) P4_VARIANT=postv3 ;;
    prev3)        P4_VARIANT=prev3 ;;
    *) echo "CHIP must be prev3 (a P4 older than v3.00), or left unset"; exit 1 ;;
esac
FQBN_DISPLAY="esp32:esp32:esp32p4:ChipVariant=$P4_VARIANT,PSRAM=enabled,FlashSize=32M,PartitionScheme=app5M_fat24M_32MB,USBMode=hwcdc,CDCOnBoot=default"

# A Teensy's firmware runs only from where it was linked for: "teensy-1" is
# teensy for the first of the places that wireless updates go to
# (firmware/shared/fw_places.h).
place_of() {
    case "$1" in teensy-[12]|teensyts4-[12]) echo "${1##*-}" ;; esac
}
without_place() {
    case "$1" in teensy-[12]|teensyts4-[12]) echo "${1%-*}" ;; *) echo "$1" ;; esac
}

# The names that two targets had until January 2027 still work.
name_now() {
    case "$1" in
        teensyts3)      _now=teensy ;;
        teensyts3-[12]) _now="teensy-${1##*-}" ;;
        p4display)      _now=display ;;
        *)              echo "$1"; return ;;
    esac
    echo "$1 is called $_now now" >&2
    echo "$_now"
}

# Build directory for a target.  Verbose builds get their own, because they
# compile a different core and arduino-cli cannot reuse the cached one.
out_for() {
    if [ -n "${BLE_VERBOSE:-}" ] && [ "$1" = "amoled" ]; then
        echo "$OUT/$1-dbg"; return
    fi
    # The two P4 revisions are two different cores, so two directories.
    if [ "$1" = "display" ] && [ "$P4_VARIANT" = "prev3" ]; then
        echo "$OUT/$1-prev3"; return
    fi
    echo "$OUT/$1"
}

sketch_for() {
    case "$1" in
        hub)     echo "$REPO/firmware/esp32_hub_eth" ;;   # one hub firmware, two boards
        hubdemo) echo "$REPO/firmware/esp32_hub_eth" ;;
        amoled)  echo "$REPO/firmware/esp_mount_amoled175" ;;
        bench)   echo "$REPO/firmware/espnow_bench" ;;
        benchrx) echo "$REPO/firmware/espnow_bench" ;;
        sat)     echo "$REPO/firmware/esp32_satellite" ;;
        hubeth)  echo "$REPO/firmware/esp32_hub_eth" ;;
        # The mount, on TeensyStep 3; and the same on our TeensyStep4:
        # firmware/teensy41_mount_ts3/README.md.
        teensy)  echo "$REPO/firmware/teensy41_mount_ts3" ;;
        teensyts4) echo "$REPO/firmware/teensy41_mount" ;;
        display) echo "$REPO/firmware/esp32_display_p4" ;;
        *)       echo "" ;;
    esac
}

# BLE_VERBOSE=1 rebuilds the core at debug level.  That is a different core, so
# it also gets a different --build-path (see out_for) — reusing one build
# directory across two core configurations is what produced
#   ar: unable to copy file '.build/amoled/core/core.a'
fqbn_for() {
    if [ -n "${BLE_VERBOSE:-}" ] && [ "$1" = "amoled" ]; then
        echo "$FQBN_AMOLED,DebugLevel=debug"; return
    fi
    case "$1" in
        hub)     echo "$FQBN_HUB" ;;
        hubdemo) echo "$FQBN_HUB" ;;
        amoled)  echo "$FQBN_AMOLED" ;;
        # Same board as a mount BRIDGE, so the fault it hunts is the fault the
        # rig has — but no display, no Teensy, no protocol.  This is the board
        # that should take the TX role: the display work it does not do here is
        # the very thing `load` exists to put back one variable at a time.
        bench)   echo "$FQBN_AMOLED" ;;
        # The RX role stands in for the hub, and the hub is not an AMOLED — no
        # octal PSRAM, hardware CDC.  Flashing the amoled build to a board with
        # no OPI PSRAM does not boot, so the receiving end gets its own target
        # rather than a footnote someone reads afterwards.
        benchrx) echo "$FQBN_HUBETH" ;;
        sat)     echo "$FQBN_SAT" ;;
        hubeth)  echo "$FQBN_HUBETH" ;;
        teensy)  echo "$FQBN_TEENSY" ;;
        teensyts4) echo "$FQBN_TEENSY" ;;
        display) echo "$FQBN_DISPLAY" ;;
    esac
}

# Extra compiler flags per target.  "hubdemo" is the ordinary hub firmware built
# with DEMO_MODE=1: it invents five mounts with stored positions so the display,
# PC app and web app can all be photographed without a rig.  Flash "hub" to go
# back to a real rig.  Demo builds never persist the pairing table.
#
# A satellite is named at build time, because it has no UI to be renamed
# through — see SAT_NAME in esp32_satellite.ino:
#
#   SAT_NAME="Foyer" tools/build.sh flash sat
#
# Keeping it in the environment rather than the sketch means flashing three
# satellites in a row leaves no diff behind, and none of them can inherit the
# name of the one before it.
#
# DIAG=1 compiles IN the scaffolding telemetry — [RATE] on a satellite, [BCAST]
# on a hub — for a debugging session:
#
#   DIAG=1 tools/build.sh flash sat
#
# Off by default: a working rig should not be narrating itself.  Fault reports
# are never gated either way, so a quiet build still says when something breaks.
props_for() {
    _f=""
    # The WiFi AP password, for every target that raises an AP, and for the round
    # screen, which checks a wireless update with it.  Applied here rather than
    # per-target because all of them must agree on it.
    #
    # The repository is public, so the password cannot live in it: the source
    # carries a placeholder and the real one is baked at flash time.  Without
    # this the AP comes up as "changeme123", which is published and therefore
    # no password at all.
    case "$1" in
        hub|hubeth|hubdemo|sat|amoled)
            [ -n "${AP_PASSWORD:-}" ] && _f="$_f -DAP_PASSWORD=\"$AP_PASSWORD\"" ;;
    esac
    case "$1" in
        hubdemo) _f="$_f -DDEMO_MODE=1" ;;
        # arduino-cli hands extra_flags to the compiler verbatim — it does no
        # unquoting — so these quotes are the C string's own delimiters and must
        # NOT be escaped.  Escaping them compiles happily and bakes the quote
        # characters into the SSID: PTS-"Foyer".  Use _ for spaces; a literal
        # space here would be split into two arguments.
        sat)     [ -n "${SAT_NAME:-}" ] && _f="$_f -DSAT_NAME=\"$SAT_NAME\""
                 # Which channel this satellite's AP runs on.  Worth changing
                 # only on evidence: the boot [SURVEY] counts APs per channel,
                 # and mount txfail says whether it helped.
                 #
                 # NOT currently needed.  This was added on 2026-08-10 to chase
                 # 682 and 4053 txfail on the two satellite-attached mounts,
                 # which looked like congestion on ch11.  It was not: the hub had
                 # rebooted while those mounts were powered, and a mount with no
                 # hub fails every send it makes.  Both counters froze the moment
                 # the hub came back and did not move again in 74 minutes.  Check
                 # a failure RATE over a settled window before reaching for this;
                 # a total is not a rate, and mine wasn't.  Mounts follow a
                 # channel change on their own — they match a base by BSSID and
                 # re-learn the channel — so this needs no re-pairing.
                 #   SAT_CH=1 SAT_NAME=Foyer tools/build.sh flash sat
                 [ -n "${SAT_CH:-}" ] && _f="$_f -DAP_CHANNEL=$SAT_CH" ;;
    esac
    [ -n "${DIAG:-}" ] && _f="$_f -DPTS_DIAG=$DIAG"
    # UI_PROFILE (amoled) — temporary, packs into node_u32 (n32) and so costs the
    # reinit count from that field while it is on.  Two modes:
    #   1  (lvgl_ms << 16) | flush_ms          render vs bus
    #   2  (lvgl_ms << 20) | (buf << 17) | kpx area redrawn, and which draw
    #                                          buffer the ladder got (1=int40
    #                                          2=int20 3=PSRAM)
    [ -n "${UI_PROFILE:-}" ] && _f="$_f -DUI_PROFILE=$UI_PROFILE"
    # Blackmagic camera control and PAIRING are both in every amoled binary —
    # pairing is a screen (hold twice), not a build.  See ble_camera.h.
    #
    # CAM_PAIR_KEEP_WIFI=1 is a diagnostic only: it skips the WiFi stop during
    # pairing, to retest whether pairing ever needed the radio to itself.
    [ -n "${CAM_PAIR_KEEP_WIFI:-}" ] && _f="$_f -DCAM_PAIR_KEEP_WIFI=$CAM_PAIR_KEEP_WIFI"
    # CAM_REPLAY_MS=0 turns the camera status replay OFF, to test whether its
    # 3.3 sends/s are what tips a satellite-attached mount into isolating.
    [ -n "${CAM_REPLAY_MS:-}" ] && _f="$_f -DCAM_REPLAY_MS=${CAM_REPLAY_MS}UL"
    # TEENSY_FWD_FILTER=0 restores the old behaviour: forward every Teensy packet
    # over the air, including POSITION at 5 Hz and STATUS at 10 Hz.  Default 1
    # sends state on CHANGE plus a 5 s refresh, and drops the position stream
    # nothing subscribes to.  Here as a toggle so the two can be compared on the
    # same rig rather than argued about.
    #   TEENSY_FWD_FILTER=0 tools/build.sh flash amoled
    [ -n "${TEENSY_FWD_FILTER:-}" ] && _f="$_f -DTEENSY_FWD_FILTER=${TEENSY_FWD_FILTER}"
    # ESPNOW_TX_PACED=0 sends as before, without the queue that holds every send
    # until the one in flight has finished (shared/tx_pacer.h).  Default 1.  The
    # health line says which a mount is running: "paced ..." or nothing.
    #   ESPNOW_TX_PACED=0 tools/build.sh flash amoled
    [ -n "${ESPNOW_TX_PACED:-}" ] && _f="$_f -DESPNOW_TX_PACED=${ESPNOW_TX_PACED}"
    # HUB_NET_COUNT=0 builds the hub without the counter in front of its network
    # interface (shared/net_rx_count.h): every frame goes straight to the stack,
    # as before.  Default 1.  The log's HUB NET line says "nothing counted".
    #   HUB_NET_COUNT=0 tools/build.sh flash hubeth
    [ -n "${HUB_NET_COUNT:-}" ] && _f="$_f -DHUB_NET_COUNT=${HUB_NET_COUNT}"
    # The P4 display's options (firmware/esp32_display_p4/board_p4.h):
    #   DISPLAY_FLIP=0     the picture not turned 180° (it is, by default)
    #   TOUCH_MIRROR_XY=0  if taps land in the diagonally opposite corner
    #   PAD_USB=0          no USB controller
    #   DISPLAY_FLIP=0 tools/build.sh flash display
    case "$1" in
        display)
            [ -n "${DISPLAY_FLIP:-}" ]    && _f="$_f -DDISPLAY_FLIP=$DISPLAY_FLIP"
            [ -n "${TOUCH_MIRROR_XY:-}" ] && _f="$_f -DTOUCH_MIRROR_XY=$TOUCH_MIRROR_XY"
            [ -n "${PAD_USB:-}" ]         && _f="$_f -DPAD_USB=$PAD_USB" ;;
    esac

    # Camera's Bluetooth name (substring). Default "BMPCC" matches "Colin BMPCC".
    [ -n "${CAM_NAME:-}" ] && _f="$_f -DCAM_NAME=\"$CAM_NAME\""
    # BLE_VERBOSE=1 turns up the BLE stack's own logging.  Only CAM_VERBOSE
    # here — the log level itself is a BOARD option (DebugLevel in the FQBN),
    # and passing -DCORE_DEBUG_LEVEL as a compiler flag instead fights the
    # core's own definition: dozens of "redefined" warnings, and a build that
    # then failed outright because the cached core.a no longer matched.
    [ -n "${BLE_VERBOSE:-}" ] && _f="$_f -DCAM_VERBOSE=1"
    [ -n "$_f" ] && echo "compiler.cpp.extra_flags=${_f# }"
}

compile_one() {
    t="$1"
    place="$(place_of "$t")"
    sk="$(sketch_for "$(without_place "$t")")"
    if [ -z "$sk" ]; then echo "unknown target: $t"; return 2; fi
    fqbn="$(fqbn_for "$(without_place "$t")")"
    printf '── %-8s %s\n' "$t" "$fqbn"
    props="$(props_for "$t")"
    # Say what is actually being compiled in.  A build whose flags were dropped
    # produces a binary that looks normal and behaves normally — the BLE spike
    # simply is not there, and the only symptom is an absence of output, which
    # is a miserable thing to debug from.  One line removes the whole class.
    if [ -n "$props" ]; then
        printf '   flags  %s\n' "${props#compiler.cpp.extra_flags=}"
    else
        printf '   flags  (none — plain build)\n'
    fi
    # ap_secret.h is reached through __has_include, and arduino-cli cannot see
    # that: the sketch's recorded dependencies come from the LAST build, so a
    # header that did not exist then is not on the list and its appearance
    # triggers no rebuild.  The result is the one failure this file exists to
    # prevent — you create the password header, flash, and the binary still
    # carries the published placeholder, silently.  Cheap to rule out: if the
    # header is newer than what we built, build it again from nothing.
    #
    # arduino-cli names the binary after the .ino — esp_mount_amoled175.ino.bin,
    # and .hex for the Teensy.  Looking for esp_mount_amoled175.bin, which never
    # exists, made every build on a machine with the header a clean one: the
    # whole core and every library recompiled each time, about ten times the
    # work, with every warning printed again.
    _sec="$REPO/firmware/shared/ap_secret.h"
    _bin="$(out_for "$t")/$(basename "$sk").ino.bin"
    [ -f "$_bin" ] || _bin="$(out_for "$t")/$(basename "$sk").ino.hex"
    if [ -f "$_sec" ] && [ ! -f "$_bin" -o "$_sec" -nt "$_bin" ]; then
        if [ -d "$(out_for "$t")" ]; then
            printf '   note   ap_secret.h is newer than the last build — rebuilding clean\n'
            rm -rf "$(out_for "$t")"
        fi
    fi
    set -- --fqbn "$fqbn" --libraries "$LIBS" --build-path "$(out_for "$t")" --warnings default
    [ -n "$props" ] && set -- "$@" --build-property "$props"
    # Linked for its place.  The core's postbuild.1 hands every build to the Teensy
    # Loader, whose next press of the board's button would flash it: not this one.
    [ -n "$place" ] && set -- "$@" \
        --build-property "build.flags.ldspecs=-Wl,--defsym=FW_PLACE=$place \"-T{build.source.path}/../shared/teensy41_place.ld\"" \
        --build-property "recipe.hooks.postbuild.1.pattern="
    arduino-cli compile "$@" "$sk" || return 1
    # What a Teensy does first at every start, only a cable can mend.  So those
    # instructions are run here before they go onto one.
    case "$t" in
        teensy|teensyts4)
            if python3 -c "" >/dev/null 2>&1; then
                python3 "$REPO/tools/check_teensy_start.py" "$(out_for "$t")"
            else
                echo "   start  not checked: python3 is not installed"
            fi ;;
    esac
}

if [ "${1:-}" = "flash" ]; then
    t="${2:?usage: build.sh flash <target> [port]}"
    t="$(name_now "$t")"
    port="${3:-}"
    if [ -n "$(place_of "$t")" ]; then
        echo "$t is for a wireless update: the PC app builds it and sends it."
        echo "By cable:  tools/build.sh flash $(without_place "$t")"
        exit 1
    fi
    compile_one "$t" || exit 1
    if [ -z "$port" ]; then
        # macOS always exposes /dev/cu.debug-console and
        # /dev/cu.Bluetooth-Incoming-Port.  arduino-cli lists both as serial
        # ports, they sort ahead of every real board, and the old "first /dev/
        # line wins" therefore picked one of them on every Mac.  Neither is
        # ever a flash target, so drop them by name.
        #
        # A Teensy is listed by its own board package: one that runs as its serial
        # port, and one that has never run anything, or whose button was pressed, as
        # usb:...  A new one has no serial port at all, so it is not looked for
        # among those.  Nor is a Teensy a candidate for any other board.
        # (tools/find_port.py has the same rules, for build.bat.)
        list="$(arduino-cli board list 2>/dev/null)"
        teensies="$(printf '%s\n' "$list" | awk 'NR>1 && $2 == "teensy" { print $1 }' | sort -u)"
        cands="$(printf '%s\n' "$list" \
                 | awk 'NR>1 && $1 ~ /^\/dev\// { print $1 }' | sort -u \
                 | grep -Ev 'debug-console|Bluetooth-Incoming-Port|wlan-debug|\.BLTH')"
        [ -n "$teensies" ] && cands="$(printf '%s\n' "$cands" | grep -vxF -e "$teensies")"
        case "$t" in teensy|teensyts4) [ -n "$teensies" ] && cands="$teensies" ;; esac
        # A real board is a USB serial device.  If any are present, ignore
        # whatever else is still in the list.
        usb="$(printf '%s\n' "$cands" \
               | grep -E 'usbmodem|usbserial|wchusbserial|SLAB_USBtoUART|^usb:')"
        [ -n "$usb" ] && cands="$usb"
        # A CH34x chip with WCH's own driver installed appears twice — as
        # usbmodemX (Apple's driver) and wchusbserialX (WCH's) — and is one
        # board: the P4 display's is.  Keep WCH's, the one that flashes at
        # full speed.
        for w in $(printf '%s\n' "$cands" | sed -n 's#^/dev/cu\.wchusbserial##p'); do
            cands="$(printf '%s\n' "$cands" | grep -v "^/dev/cu\.usbmodem$w\$")"
        done
        n="$(printf '%s\n' "$cands" | grep -c '[^[:space:]]')"
        if [ "$n" -eq 0 ]; then
            case "$t" in
                teensy|teensyts4)
                    echo "no Teensy found — is it plugged in?  If it is, press the small button"
                    echo "on it once, and run this again." ;;
                *)  echo "no board port found — is it plugged in, with a cable that carries data and"
                    echo "not only power, and not held by a serial monitor?  If it is, hold its BOOT"
                    echo "button while you plug it in, and run this again." ;;
            esac
            echo "With the port named:  tools/build.sh flash $t /dev/cu.usbmodemXXXX"
            exit 1
        fi
        if [ "$n" -gt 1 ]; then
            # Several boards attached: guessing risks flashing the wrong one,
            # which on this rig means a mount running the hub's firmware.
            echo "several candidate ports — pass one explicitly:"
            printf '%s\n' "$cands" | sed 's/^/  /'
            exit 1
        fi
        port="$cands"
        echo "auto-detected port: $port"
    fi
    exec arduino-cli upload --fqbn "$(fqbn_for "$t")" \
        --input-dir "$(out_for "$t")" -p "$port" "$(sketch_for "$t")"
fi

targets="${*:-hub hubeth display amoled sat teensy teensyts4}"
fails=""
for t in $targets; do
    t="$(name_now "$t")"
    compile_one "$t" || fails="$fails $t"
    echo ""
done

if [ -n "$fails" ]; then
    echo "FAILED:$fails"
    exit 1
fi
echo "ALL TARGETS COMPILE OK ($targets)"
