#!/usr/bin/env python3
"""The pictures on the boards of the build graphic, packed into one script.

    python3 pictures.py OUT.js

The circuit board is drawn from its fabrication files (pcb_texture.py); the screens are
the manual's own screenshots.  They are text inside a script so that the page also works
from a downloaded copy: a browser does not let a page opened from the disk put picture
files onto a 3D model."""
import base64, io, json, pathlib, subprocess, sys, tempfile
from PIL import Image

HERE = pathlib.Path(__file__).resolve().parent
IMG = HERE.parents[1] / "docs" / "assets" / "img"
WANT = {"hub": ("hub-home.png", 768, 82), "mount": ("mount-home.png", 360, 84), "pc": ("pc-app.png", 900, 80), "phone": ("phone-portrait.png", 300, 80), "tablet": ("ipad-landscape.png", 900, 80)}

out = {}
with tempfile.TemporaryDirectory() as tmp:
    pcb = pathlib.Path(tmp) / "pcb.png"
    subprocess.run([sys.executable, str(HERE / "pcb_texture.py"), str(pcb), "12"], check=True)
    pictures = {"pcb": (Image.open(pcb).convert("RGB"), 82)}
    for name, (file, width, quality) in WANT.items():
        im = Image.open(IMG / file).convert("RGB")
        pictures[name] = (im.resize((width, round(im.height * width / im.width)), Image.LANCZOS), quality)
    for name, (im, quality) in pictures.items():
        b = io.BytesIO()
        im.save(b, "WEBP", quality=quality, method=6)
        out[name] = "data:image/webp;base64," + base64.b64encode(b.getvalue()).decode()
        print(f"{name}: {im.width} x {im.height}, {len(b.getvalue()) // 1024} KB")
text = "/* Made by assets-src/build-animation/pictures.py: do not edit. */\nwindow.PICTURES = " + json.dumps(out, indent=0) + ";\n"
pathlib.Path(sys.argv[1]).write_text(text, encoding="utf-8")
