# PTS — Pan / Tilt / Slider

A five-mount motorised camera system for live video production — wireless,
self-healing, and controllable from everything in the booth: a PC app with
joystick and CV tracking, phones, a 7″ touchscreen, Stream Decks via Bitfocus
Companion, and QLab cue stacks.

![The rig in production — five mounts, hub console, one operator.](docs/assets/img/hero.jpg)

🌐 **[Project site](https://cbradburne.github.io/PTS/)** ·
📄 **[Two-page overview + OSC reference (PDF)](docs/PTS_Overview.pdf)** ·
🎛 **[Companion / QLab setup](docs/companion.md)** ·
📐 **[Look-at tracking design notes](DESIGN_V2.md)** ·
📡 **[What travels between a mount and the hub](docs/link_traffic.md)**

---

## What it does

- **Four axes per mount** — pan, tilt, slider, zoom (stepper or LANC) on
  TMC2209 silent drivers with StallGuard sensorless homing
- **Look-at tracking** — calibrate a subject's 3D position in three taps; the
  camera keeps aiming at it while the slider travels, and you can switch
  subjects mid-move from any controller
- **CV tracking** — the PC app watches the camera's feed and drives pan/tilt
  to keep a person framed: click one of the people it finds (YOLO, with
  `ultralytics`); the operator keeps manual control of slider and zoom at the
  same time via a dedicated axis-mask jog mode
- **10 stored positions per mount** — recall from any surface at any speed
  preset; positions live on the mounts, so controllers can come and go
- **Zero-config pairing** — no MAC addresses, no per-unit firmware builds:
  hold a mount's screen, tap its camera number, tap your hub. The hub learns mounts
  on first contact; conflicts resolve with one tap on the hub display
- **On air, on every screen** — the hub asks a Blackmagic ATEM on its network which
  cameras are in use: a red border round the camera on air and a green one round the
  camera on preview, on the PC app, the web app, the hub display and the mount itself
- **More than one room** — a hall and its foyer can share a hub, each with up to
  five cameras and a switcher of its own; every PC, phone and display shows the
  cameras of the location it is at. Camera numbers go up to 20
- **Self-healing** — autonomous recovery ladders on hub and mounts, idle
  maintenance restarts, watchdogs at every layer, and a motion-side dead-man:
  a mount stops within 500 ms of losing its control stream
- **Health telemetry** — every node reports heap, loop timing, link quality
  and reset cause into the PC log; degradation is visible hours before it
  becomes a symptom
- **Updates without a cable** — the PC app shows which firmware version every board
  runs and puts new ones on the hub, the satellites and both boards of every mount
  over the link they already have. A board that does not come up on the new one goes
  back to the old one by itself
- **Show-control** — an OSC server on the hub: every function on Companion
  buttons and QLab network cues

## Architecture

```mermaid
flowchart TB
    subgraph surfaces [Control surfaces]
        PC[PC app - PyQt6, joystick, CV tracking]
        WEB[Web app - phones]
        DISP[7in hub touchscreen]
        OSC[Companion / QLab - OSC]
    end
    HUB[HUB - Waveshare ESP32-S3-ETH<br/>Ethernet W5500 · WiFi AP PTS-name<br/>TCP 7777 · WebSocket · OSC 9700 · display UART]
    PC -- TCP / USB --> HUB
    WEB -- WebSocket --> HUB
    DISP -- UART --> HUB
    OSC -- UDP 9700 --> HUB
    HUB -- ESP-NOW star --> M1 & M2 & M3
    HUB -- Ethernet --> SAT[Satellite ESP32-S3-ETH<br/>one per distant room]
    SAT -- ESP-NOW --> M4 & M5
    subgraph mount [Each mount]
        M1[Bridge ESP32<br/>1.75in AMOLED]
        T1[Teensy 4.1 + TMC2209<br/>pan · tilt · slider · zoom]
        M1 -- UART --> T1
    end
    M2[CAM 2] ~~~ M3[CAM 3]
    M4[CAM 4] ~~~ M5[CAM 5]
```

| Part | Hardware | Firmware |
|---|---|---|
| Hub | Waveshare ESP32-S3-ETH (W5500 Ethernet, PoE variant) | [`firmware/esp32_hub_eth`](firmware/esp32_hub_eth) |
| Satellite | Waveshare ESP32-S3-ETH — extends ESP-NOW, and the phones' WiFi, to another room over the wire | [`firmware/esp32_satellite`](firmware/esp32_satellite) |
| Hub display | Waveshare ESP32-P4-WIFI6-Touch-LCD-7B, 7″ (1024×600, LVGL 9), game controller on its USB-A port | [`firmware/esp32_display_p4`](firmware/esp32_display_p4) |
| Mount bridge | Waveshare ESP32-S3 Touch AMOLED 1.75″ (466×466 round, LVGL 9) | [`firmware/esp_mount_amoled175`](firmware/esp_mount_amoled175) |
| Motion controller | Teensy 4.1 @ 600 MHz, TMC2209 ×4, TeensyStep 3 | [`firmware/teensy41_mount_ts3`](firmware/teensy41_mount_ts3) |
| PC app | Python 3.11+, PyQt6, OpenCV (+ optional YOLO) | [`pc_app`](pc_app) |
| Web app | Served by the hub and by every satellite — join the `PTS-<name>` WiFi of either | embedded in [`web_app.h`](firmware/shared/web_app.h) |

One binary per board type — **no per-unit configuration anywhere in source**.
Identity, pairing and settings live in NVS/EEPROM, set from touchscreens.

## Hardware

Motion is NEMA 17 and NEMA 14 pancake steppers on TMC2209 drivers, geared with
GT2 belts and pulleys, off a single 12 V 8 A supply. The
[**bill of materials**](https://cbradburne.github.io/PTS/manual/bom.html) lists
every part with a buy link, broken down by assembly — circuit, mount, slider,
hub, display — including both the HDMI and SDI variants.

| | |
|---|---|
| [Bill of materials](https://cbradburne.github.io/PTS/manual/bom.html) | Motors, drivers, belts, pulleys, power, connectors, fasteners |
| [How the boards go together](https://cbradburne.github.io/PTS/manual/wiring.html) | Every board and wire, animated in 3D |
| [`Print Files/`](Print%20Files) | STEP models — PT mount and slider |
| [`PTS_4_PCB_2026-05-26.zip`](PTS_4_PCB_2026-05-26.zip) | PCB fabrication files |

> 🔧 *Still to write: how the printed parts are assembled.*

## Installing

You need Python 3.11 or newer and this repository. One command fetches the rest: the
Arduino CLI, the board packages for the ESP32 and the Teensy, and the PC app's packages,
each in the version everything here is tested with. It says what it would fetch and asks
first.

```sh
python3 tools/setup.py              # Windows:  py tools\setup.py
```

The Arduino libraries are in [`libraries/`](libraries) and are used from there: nothing to
install, nothing to copy. The manual goes through all of it step by step, for the Mac and
for Windows: [**Installing & flashing**](https://cbradburne.github.io/PTS/manual/install.html).

## Flashing the boards

Plug one board in, on its own, and:

```sh
tools/build.sh flash hub            # the hub on a XIAO ESP32S3
tools/build.sh flash hubeth         # the wired hub
tools/build.sh flash sat            # a satellite
tools/build.sh flash display        # the 7" hub display
tools/build.sh flash amoled         # a mount's round screen
tools/build.sh flash teensy         # a mount's Teensy, before it goes onto the PCB
tools/build.sh                      # only compile, every target
```

On Windows it is `tools\build.bat`, with the same words behind it. In VS Code, all of them
are in **Terminal → Run Task**.

First-time bring-up: flash the hub and the mounts, power up, then pair each mount
from its own screen (hold ~1.5 s → CAM number → pick hub → SAVE). The hub
needs no action. See the pairing sections in the firmware sources.

## Running the PC app

```sh
python3 pc_app/main.py              # Windows:  py pc_app\main.py
```

On a computer that flashes no boards, `python3 tools/setup.py --app` fetches only what the
app needs. If CV tracking misses a library, the app says so when you press **CV Track** and
installs it.

Connects to the hub over USB serial or TCP (`Config` dialog). Includes
joystick control, position management, look-at calibration, CV tracking, and
an OSC server for Companion/QLab (UDP 9700).

## Show control (Companion / QLab)

Point a **Generic: OSC** connection at the hub (`192.168.4.1:9700`) or the
PC app machine — same `/pts/...` addresses on both, full reference in
[`docs/companion.md`](docs/companion.md) and the [PDF](docs/PTS_Overview.pdf).

```
/pts/cam/2/goto 3        recall shot 3 on camera 2
/pts/cam/1/jog -400 0 0 0   (press) … /pts/cam/1/jog/stop (release)
/pts/estop               stop everything
```

## Development

- **Protocol single source of truth** — [`firmware/shared/protocol.h`](firmware/shared/protocol.h)
  is canonical; `tools/check_protocol.py` verifies the Python and JS mirrors
  and cross-checks the *compiled C encoders* against the Python decoders
  byte-for-byte (golden vectors). Runs from the pre-commit hook:
  `git config core.hooksPath .githooks` after cloning.
- **Mount simulator** — develop the PC app with zero hardware:
  `python3 tools/mount_sim.py`, point the app at `127.0.0.1`. Includes a
  fault-injection console (link wedges, NACKs, packet loss) and `--selftest`.
- **Host test suites** — `tools/run_tests.sh` (or `tools/run_tests.sh cam` for a
  subset). No rig needed. Several of these read the FIRMWARE SOURCE and check
  the PC app against it — the command byte literals in `esp32_hub_eth.ino`, the
  loop-section enum in `esp32_satellite.ino` whose *order* is the wire
  encoding. That is deliberate: both halves of this rig have been wrong at the
  same time and agreed with each other, which is exactly what comparing one
  copy against another copy cannot catch.

  The end-to-end OSC test that lived here is gone with the PC app's OSC server —
  the OSC surface is the hub's now, so there is no host-side path to drive.

## Repository layout

```
firmware/
  shared/               canonical protocol, display UART framing, the web app
  esp32_hub_eth/        hub, for both boards: ESP-NOW star, AP, TCP/WS/OSC,
                        self-recovery — plus Ethernet and satellites on the
                        Waveshare ESP32-S3-ETH, WiFi-only on the XIAO ESP32S3
  esp32_satellite/      relay: extends ESP-NOW to another room over Ethernet
  esp32_display_p4/     7" hub touchscreen (LVGL 9) + USB game controller
  esp_mount_amoled175/  mount bridge + round touchscreen, pairing UI
  teensy41_mount_ts3/   motion control: TMC2209, StallGuard, look-at solver
  teensy41_mount/       the same on TeensyStep4, the older one
pc_app/                 PyQt6 controller: joystick, positions, look-at, CV, OSC
libraries/              pinned Arduino library versions (see its README)
tools/                  setup.py, build.sh, protocol checker, simulator, tests, PDF gen
docs/                   Companion guide, overview PDF
Print Files/            STEP models        PTS_4_PCB_*.zip   PCB fab files
```

## License

**[PolyForm Noncommercial 1.0.0](LICENSE.md)** — in plain English:

- ✅ **Fork it, modify it, build it, share it** — free for any noncommercial
  purpose (personal, hobby, research, education), as long as the license and
  the copyright notice (which links back to this repository) stay with it.
- 💬 **Selling a product that uses any part of this?** That needs a separate
  commercial license — I'm open to discussion: contact
  [@cbradburne](https://github.com/cbradburne).

The license text in [LICENSE.md](LICENSE.md) is what governs; the bullets
above are just the summary.
