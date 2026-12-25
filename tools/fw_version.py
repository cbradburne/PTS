#!/usr/bin/env python3
"""
The version number of each firmware: what has changed since, and a new number.

    python3 tools/fw_version.py
        What each firmware is at, and which files have changed since it got there.

    python3 tools/fw_version.py new amoled "Camera number 1 to 20 in SETUP."
        A new version: the next number and the line that says what is new, into
        firmware/shared/fw_versions.h.  Several firmwares at once:
        new hub,sat "..."

    python3 tools/fw_version.py same amoled
        Its code has changed, but nothing that this board does: a constant for
        another board, a comment that moved a line.  The number stays.

A number is worth having only if it is never wrong, and one that somebody has to
remember to raise is wrong the first time it matters.  So what every firmware is
made of is written down with its number (tools/fw_made_of.json), and
tools/test_fw_versions.py fails while the two do not match.  Comments and layout do
not count: they are not in the board.

What a firmware is made of: its own folder, every header it reaches from there, the
libraries it uses, and for a Teensy's the linker's script for a wireless one.  Not
the version list itself, and not ap_secret.h, which is each machine's own.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pc_app"))

from comms.fw_versions import parse_versions  # noqa: E402

# The names in fw_versions.h, and the sketch each stands for.
SKETCHES = {
    "hub":       "firmware/esp32_hub_eth",
    "sat":       "firmware/esp32_satellite",
    "amoled":    "firmware/esp_mount_amoled175",
    "teensy":    "firmware/teensy41_mount",
    "teensyts3": "firmware/teensy41_mount_ts3",
    "p4display": "firmware/esp32_display_p4",
}
VERSIONS = "firmware/shared/fw_versions.h"
MADE_OF  = "tools/fw_made_of.json"
NOT_COUNTED = {"fw_versions.h", "ap_secret.h"}
PLACE_LD    = "firmware/shared/teensy41_place.ld"      # tools/build.sh hands it to the linker
CODE = {".ino", ".h", ".hpp", ".c", ".cpp", ".S", ".inl"}

# A string (raw ones included, which is where the web app lives), a character, or a
# comment.  Whichever begins first wins, so "http://" is no comment.
_TOKEN = re.compile(
    r'R"(?P<d>[^()\\\s]{0,16})\(.*?\)(?P=d)"'
    r'|"(?:\\.|[^"\\\n])*"'
    r"|'(?:\\.|[^'\\\n])*'"
    r'|(?P<c>//[^\n]*|/\*.*?\*/)', re.S)
_INCLUDE = re.compile(r'^\s*#\s*include\s*(?:"([^"]+)"|<([^>]+)>)', re.M)


def code_only(text: str) -> str:
    """The text without what never reaches the board: comments, empty lines, and how
    it is spaced.  What stands inside a string is left exactly as it is."""
    out, at = [], 0
    text = text.replace("\r\n", "\n")
    # A comment goes before the spacing does, so that one more line of it leaves
    # nothing behind.  The strings are put aside meanwhile.
    kept: list[str] = []
    for m in _TOKEN.finditer(text):
        out.append(text[at:m.start()])
        at = m.end()
        if m["c"] is not None:
            out.append(" ")
        else:
            out.append(f"\0{len(kept)}\0")
            kept.append(m[0])
    out.append(text[at:])
    bare = "\n".join(filter(None, (" ".join(l.split()) for l in "".join(out).split("\n"))))
    return re.sub(r"\0(\d+)\0", lambda m: kept[int(m[1])], bare)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _libraries(root: Path) -> dict[str, tuple[Path, list[Path]]]:
    """Which library each <header> comes from: {header: (its folder, its code)}."""
    found = {}
    for lib in sorted(p for p in (root / "libraries").glob("*") if p.is_dir()):
        top = lib / "src" if (lib / "src").is_dir() else lib
        code = sorted(p for p in top.rglob("*") if p.suffix in CODE and p.is_file())
        for h in code:
            if h.parent == top and h.suffix in (".h", ".hpp"):
                found.setdefault(h.name, (lib, code))
    return found


_lib_digests: dict[Path, tuple[str, set[str]]] = {}


def _library(lib: Path, code: list[Path]) -> tuple[str, set[str]]:
    """One library's fingerprint, and the <headers> it includes itself."""
    if lib not in _lib_digests:
        h, wants = hashlib.sha256(), set()
        for p in code:
            data = p.read_bytes()
            h.update(str(p.relative_to(lib)).encode() + b"\0" + data.replace(b"\r\n", b"\n"))
            wants |= {m.decode("latin-1")
                      for m in re.findall(rb'^\s*#\s*include\s*<([^>/]+)>', data, re.M)}
        _lib_digests[lib] = (h.hexdigest()[:16], wants)
    return _lib_digests[lib]


def made_of(name: str, root: Path = REPO) -> dict[str, str]:
    """What a firmware is made of: {file or library: its fingerprint}."""
    sketch = root / SKETCHES[name]
    libs = _libraries(root)
    todo = sorted(p for p in sketch.iterdir() if p.is_file() and p.suffix in CODE)
    if (sketch / "src").is_dir():
        todo += sorted(p for p in (sketch / "src").rglob("*") if p.suffix in CODE)
    out: dict[str, str] = {}
    if "teensy" in name:
        out[PLACE_LD] = _digest(code_only((root / PLACE_LD).read_text(encoding="utf-8")).encode())
    seen: set[Path] = set()
    want_libs: list[str] = []
    while todo:
        path = todo.pop().resolve()
        if path in seen or path.name in NOT_COUNTED:
            continue
        seen.add(path)
        text = path.read_text(encoding="utf-8", errors="replace")
        out[str(path.relative_to(root.resolve()))] = _digest(code_only(text).encode())
        for quoted, angled in _INCLUDE.findall(text):
            if quoted:
                near = path.parent / quoted
                if near.is_file():
                    todo.append(near)
                elif quoted in libs:
                    want_libs.append(quoted)
            elif angled in libs:
                want_libs.append(angled)
    while want_libs:
        header = want_libs.pop()
        if header not in libs:
            continue
        lib, code = libs[header]
        key = str(lib.relative_to(root)) + "/"
        if key in out:
            continue
        out[key], wants = _library(lib, code)
        want_libs += wants
        if lib.name == "lvgl" and not (sketch / "lv_conf.h").is_file():
            conf = root / "libraries" / "lv_conf.h"
            out[str(conf.relative_to(root))] = _digest(
                code_only(conf.read_text(encoding="utf-8")).encode())
    return dict(sorted(out.items()))


def changed(then: dict[str, str], now: dict[str, str]) -> list[str]:
    """Which parts differ, in words: "firmware/shared/names.h", "... (gone)"."""
    return ([f"{k}" for k in now if k in then and then[k] != now[k]]
            + [f"{k} (new)" for k in now if k not in then]
            + [f"{k} (gone)" for k in then if k not in now])


def load(root: Path = REPO):
    versions = parse_versions((root / VERSIONS).read_text(encoding="utf-8"))
    path = root / MADE_OF
    record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return versions, record


def problems(root: Path = REPO) -> list[str]:
    """What stands between the numbers and the code, in words.  Empty: all is well."""
    versions, record = load(root)
    out = [f"{n} has no entry in {VERSIONS}" for n in SKETCHES if n not in versions]
    out += [f"{VERSIONS} lists {n}, which is no firmware here" for n in versions
            if n not in SKETCHES]
    for name in SKETCHES:
        if name not in versions:
            continue
        number = versions[name][0].number
        was = record.get(name, {"version": 0, "made_of": {}})
        diff = changed(was["made_of"], made_of(name, root))
        if was["version"] != number:
            out.append(f"{name} is at version {number}, but what is written down is "
                       f"version {was['version']}")
        elif diff:
            out.append(f"{name} has changed since version {number}: " + ", ".join(diff[:6])
                       + (f" and {len(diff) - 6} more" if len(diff) > 6 else ""))
    return out


def _write_down(root: Path, record: dict, name: str, number: int) -> None:
    record[name] = {"version": number, "made_of": made_of(name, root)}
    ordered = {n: record[n] for n in SKETCHES if n in record}
    (root / MADE_OF).write_text(json.dumps(ordered, indent=1) + "\n", encoding="utf-8")


def new(name: str, what: str, root: Path = REPO, today: str = "") -> int:
    """The next version of a firmware, and what is new in it.  Returns its number."""
    versions, record = load(root)
    number = versions[name][0].number + 1 if versions.get(name) else 1
    today = today or datetime.date.today().isoformat()
    path = root / VERSIONS
    text = path.read_text(encoding="utf-8")
    # The entry, folded to the width of the file, above the newest one.
    lines, line = [], f"//   {number}  {today}  "
    width = len(line)
    for word in what.split():
        if len(line) + len(word) > 88 and len(line) > width:
            lines.append(line.rstrip())
            line = "//" + " " * (width - 2)
        line += word + " "
    lines.append(line.rstrip())
    head = re.search(rf"^// ── {name} ─+\n", text, re.M)
    if head is None:
        raise SystemExit(f"{VERSIONS} has no heading for {name}")
    text = text[:head.end()] + "\n".join(lines) + "\n" + text[head.end():]
    text, n = re.subn(rf"(?m)^(#define FW_VERSION_{name.upper()}\s+)\d+$",
                      rf"\g<1>{number}", text)
    if n != 1:
        raise SystemExit(f"{VERSIONS} has no single FW_VERSION_{name.upper()}")
    parse_versions(text)                    # it still reads
    path.write_text(text, encoding="utf-8")
    _write_down(root, record, name, number)
    return number


def same(name: str, root: Path = REPO) -> int:
    """The code changed, the board's behaviour did not: the number stands."""
    versions, record = load(root)
    number = versions[name][0].number
    _write_down(root, record, name, number)
    return number


def main(argv: list[str]) -> int:
    if not argv:
        versions, record = load()
        for name in SKETCHES:
            newest = versions[name][0]
            diff = changed(record.get(name, {}).get("made_of", {}), made_of(name))
            print(f"{name:10s} version {newest.number}, {newest.date}: {newest.what}")
            for d in diff:
                print(f"{'':10s}   changed since: {d}")
        return 1 if problems() else 0
    verb, names = argv[0], (argv[1].split(",") if len(argv) > 1 else [])
    unknown = [n for n in names if n not in SKETCHES]
    if verb not in ("new", "same") or not names or unknown or (verb == "new") != (len(argv) == 3):
        print(__doc__.strip())
        if unknown:
            print(f"\nNo such firmware: {', '.join(unknown)}.  "
                  f"They are {', '.join(SKETCHES)}.")
        return 2
    for name in names:
        if verb == "new":
            print(f"{name} is now version {new(name, argv[2])}")
        else:
            print(f"{name} stays at version {same(name)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
