#!/usr/bin/env python3
"""
The mount's circuit board as a picture, drawn from its own fabrication files.

    python3 pcb_texture.py OUT.png [pixels per mm]

Reads the Gerber layers and the drill file out of PTS_4_PCB_*.zip in the repository's root, so
the picture shows the board that the zip makes: after a new version of it, run this again.
Only what Eagle writes is understood: round and square apertures, lines, regions, clear layers.
"""
import re
import sys
import zipfile
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

REPO = Path(__file__).resolve().parents[2]
OVER = 3                        # drawn this much larger, for smooth edges


def layer(text, size, scale):
    """One Gerber file as a mask: white where there is something."""
    img = Image.new("L", size, 0)
    d = ImageDraw.Draw(img)
    unit = scale / 10000        # X34Y34: a tenth of a micrometre
    apertures, tool, x, y, ink, region, path = {}, None, 0, 0, 255, False, []

    def at(px, py):
        return px * unit, size[1] - py * unit

    def blob(px, py):
        kind, w, h = apertures[tool]
        (cx, cy), w, h = at(px, py), w * scale / 2, h * scale / 2
        (d.ellipse if kind == "C" else d.rectangle)((cx - w, cy - h, cx + w, cy + h), fill=ink)

    for block in re.findall(r"%[^%]*%|[^*%]+\*", text):
        if block.startswith("%"):
            m = re.match(r"%ADD(\d+)([CR]),([\d.]+)(?:X([\d.]+))?", block)
            if m:
                apertures[int(m[1])] = (m[2], float(m[3]), float(m[4] or m[3]))
            elif block.startswith("%LP"):
                ink = 255 if block[3] == "D" else 0
            continue
        b = block.strip().rstrip("*")
        if b == "G36":
            region, path = True, []
        elif b == "G37":
            if len(path) > 2:
                d.polygon(path, fill=ink)
            region, path = False, []
        elif re.fullmatch(r"D\d\d+", b):
            tool = int(b[1:])
        else:
            m = re.fullmatch(r"(?:G0?1)?(?:X(-?\d+))?(?:Y(-?\d+))?D0([123])", b)
            if not m:
                continue
            nx, ny = int(m[1]) if m[1] else x, int(m[2]) if m[2] else y
            if region:
                if m[3] == "2" and len(path) > 2:
                    d.polygon(path, fill=ink)
                path = ([] if m[3] == "2" else path) + [at(nx, ny)]
            elif m[3] == "1":
                w = apertures[tool][1] * scale
                d.line([at(x, y), at(nx, ny)], fill=ink, width=max(1, round(w)))
                for p in ((x, y), (nx, ny)):
                    (cx, cy) = at(*p)
                    d.ellipse((cx - w / 2, cy - w / 2, cx + w / 2, cy + w / 2), fill=ink)
            elif m[3] == "3":
                blob(nx, ny)
            x, y = nx, ny
    return img


def holes(text, size, scale):
    img = Image.new("L", size, 0)
    d = ImageDraw.Draw(img)
    dia = {int(t): float(c) for t, c in re.findall(r"^T(\d+)C([\d.]+)", text, re.M)}
    tool = None
    for line in text.split("%", 1)[1].splitlines():
        if re.fullmatch(r"T\d+", line):
            tool = int(line[1:])
        m = re.fullmatch(r"X(-?\d+)Y(-?\d+)", line)
        if m and tool:
            x, y, r = int(m[1]) / 1000 * scale, size[1] - int(m[2]) / 1000 * scale, dia[tool] / 2 * scale
            d.ellipse((x - r, y - r, x + r, y + r), fill=255)
    return img


def main():
    out, per_mm = sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 24
    z = zipfile.ZipFile(sorted(REPO.glob("PTS_4_PCB_*.zip"))[-1])

    def read(end):
        return z.read(next(n for n in z.namelist() if n.endswith(end))).decode()

    edge = [int(v) / 10000 for v in re.findall(r"[XY](\d+)", read("profile.gbr").split("D10*")[1])]
    w, h = max(edge[0::2]), max(edge[1::2])
    scale = per_mm * OVER
    size = round(w * scale), round(h * scale)
    copper, mask, silk = (layer(read(f"{n}_top.gbr"), size, scale) for n in ("copper", "soldermask", "silkscreen"))
    drill = holes(read(".xln"), size, scale)

    img = Image.new("RGB", size, (16, 62, 40))                       # solder mask over the bare board
    img.paste((23, 84, 53), mask=copper)                             # and over copper
    edge_of = ImageChops.subtract(copper, copper.filter(ImageFilter.MinFilter(3)))
    img.paste((34, 104, 68), mask=edge_of)
    img.paste((150, 134, 88), mask=mask)                             # its openings: the board itself
    img.paste((214, 178, 104), mask=ImageChops.multiply(mask, copper))      # or a gold pad
    img.paste((236, 240, 236), mask=ImageChops.subtract(silk, mask))
    img.paste((10, 12, 12), mask=drill)
    img = img.resize((round(w * per_mm), round(h * per_mm)), Image.LANCZOS)
    img.save(out, **({"quality": 90} if out.endswith((".jpg", ".webp")) else {}))
    print(f"{w:.2f} x {h:.2f} mm, {img.size[0]} x {img.size[1]} pixels")


if __name__ == "__main__":
    main()
