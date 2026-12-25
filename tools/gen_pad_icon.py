#!/usr/bin/env python3
"""Draws the hub display's little game controller: firmware/esp32_display_p4/pad_icon.h.

    python3 tools/gen_pad_icon.py          writes the header
    python3 tools/gen_pad_icon.py --show   prints both sizes as text, writes nothing

The fonts on the display have no controller in them (tools/test_display_glyphs.py says
what they have), so it is a picture: one byte a pixel, how much of the pixel the icon
covers.  The display gives it its colour.  Change the shape here and run it again;
tools/test_display_on_air.py fails while the header is not what this draws.
"""
import pathlib
import sys

OUT = pathlib.Path(__file__).resolve().parent.parent / "firmware/esp32_display_p4/pad_icon.h"

# The shape, on a grid 40 wide and 28 high.
W, H = 40.0, 28.0
SIZES = (("PAD_ICON", 40, 28), ("PAD_ICON_SMALL", 23, 16))
FINE = 8                                    # samples each way in a pixel


def capsule(x, y, ax, ay, bx, by, r):
    """Within r of the line from a to b."""
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
    ex, ey = x - ax - t * dx, y - ay - t * dy
    return ex * ex + ey * ey <= r * r


def covered(x, y):
    m = x if x < W / 2 else W - x           # the outline is the same left and right
    body = capsule(x, y, 10.0, 10.0, 30.0, 10.0, 8.6)
    grip = capsule(m, y, 8.0, 12.5, 5.2, 22.6, 5.0)
    if not (body or grip):
        return False
    cross = (abs(x - 11.6) <= 1.5 and abs(y - 10.4) <= 4.3
             or abs(y - 10.4) <= 1.5 and abs(x - 11.6) <= 4.3)
    dots = any((x - cx) ** 2 + (y - cy) ** 2 <= 2.1 ** 2
               for cx, cy in ((26.0, 12.6), (30.6, 8.2)))
    return not (cross or dots)


def draw(w, h):
    out = bytearray()
    for py in range(h):
        for px in range(w):
            n = sum(covered((px + (i + 0.5) / FINE) * W / w, (py + (j + 0.5) / FINE) * H / h)
                    for j in range(FINE) for i in range(FINE))
            out.append(round(255 * n / (FINE * FINE)))
    return bytes(out)


def header():
    s = ["#pragma once",
         "/*",
         " * pad_icon.h: a small game controller, for the top bar and the driven camera.",
         " * Drawn by tools/gen_pad_icon.py; change it there.",
         " *",
         " * One byte a pixel, how much of it is covered: LVGL gives it the colour in",
         " * lv_obj_set_style_image_recolor().",
         " */",
         "#include <lvgl.h>",
         ""]
    for name, w, h in SIZES:
        px = draw(w, h)
        s.append(f"static const uint8_t {name}_PX[{w} * {h}] = {{")
        for y in range(h):
            s.append("    " + " ".join(f"{b}," for b in px[y * w:(y + 1) * w]))
        s.append("};")
        s.append(f"static const lv_image_dsc_t {name} = {{")
        s.append(f"    {{ LV_IMAGE_HEADER_MAGIC, LV_COLOR_FORMAT_A8, 0, {w}, {h}, {w}, 0 }},")
        s.append(f"    sizeof({name}_PX), {name}_PX, nullptr, nullptr")
        s.append("};")
        s.append("")
    return "\n".join(s)


if __name__ == "__main__":
    if "--show" in sys.argv:
        for name, w, h in SIZES:
            px = draw(w, h)
            print(name)
            for y in range(h):
                print("".join(" .:-=+*#%@"[b * 9 // 255] * 2 for b in px[y * w:(y + 1) * w]))
    else:
        OUT.write_text(header())
        print(f"wrote {OUT.relative_to(OUT.parents[2])}")
