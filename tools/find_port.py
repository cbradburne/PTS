#!/usr/bin/env python3
"""
Which port a board is on, when it is the only one plugged in.  For tools\\build.bat:

    python tools\\find_port.py hubeth
    COM7

The port goes to stdout, and only the port.  When there is not exactly one, nothing does:
what there is instead, and what to do, goes to stderr.

build.sh has the same rules in shell, because on a Mac python3 may not be there yet.
"""
from __future__ import annotations

import json
import subprocess
import sys

TEENSY = 0x16C0             # the USB vendor number of every Teensy


def ports(said: str) -> list[dict]:
    """The plugged-in ones, from "arduino-cli board list --format json"."""
    data = json.loads(said or "[]")
    found = data.get("detected_ports") or [] if isinstance(data, dict) else data
    return [dict(d["port"], board=(d.get("matching_boards") or [{}])[0].get("name", ""))
            for d in found if d.get("port")]


def choose(target: str, found: list[dict]) -> dict[str, str]:
    """{address: what it is} of the ports that could be this target's board."""
    def vendor(p: dict) -> int:
        try:
            return int((p.get("properties") or {}).get("vid", ""), 16)
        except ValueError:
            return 0                    # Bluetooth, a real serial socket: no USB board

    # A Teensy that has never run anything, or whose button was pressed, has no serial port.
    # Its board package lists it all the same, as usb:...
    teensies = {p["address"]: p["board"] or "Teensy" for p in found if p.get("protocol") == "teensy"}
    if target.startswith("teensy"):
        return teensies or {p["address"]: "Teensy" for p in found if vendor(p) == TEENSY}
    return {p["address"]: p["board"] for p in found if p.get("protocol") == "serial"
            and vendor(p) not in (0, TEENSY) and p["address"] not in teensies}


def main() -> int:
    target = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        said = subprocess.run(["arduino-cli", "board", "list", "--format", "json"],
                              stdout=subprocess.PIPE, encoding="utf-8", errors="replace").stdout
        could = choose(target, ports(said))
    except (OSError, ValueError) as e:
        print(f"Cannot see what is plugged in: {e}", file=sys.stderr)
        return 1
    if len(could) == 1:
        print(next(iter(could)))
        return 0
    if could:
        print("Several boards are plugged in.  Unplug the others, or name the port:", file=sys.stderr)
        for address, what in could.items():
            print(f"    {address}  {what}", file=sys.stderr)
    elif target.startswith("teensy"):
        print("No Teensy found.  Is it plugged in?  If it is, press the small button on it once,\n"
              "and run this again.", file=sys.stderr)
    else:
        print("No board found.  Is it plugged in, with a cable that carries data and not only power?\n"
              "If it is, hold its BOOT button while you plug it in, and run this again.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
