# Site images

Drop photos/screenshots here with these exact filenames and the matching
slot on the site fills itself in (no HTML edits needed):

| File | Where it appears |
|---|---|
| `hero.jpg` | Hero — the rig in production (landing page) |
| `mount-pole.jpg` | Mounts — head on a clamp, built without the slider |
| `mount-home.png` | Mounts — the round AMOLED status screen |
| `hub-home.png` | Hub — the 7" touchscreen home screen |
| `phone-landscape.png` | Hub — the web app on a phone |
| `lookat-move.mp4` | Look-at — a move mid-travel (video, with `.jpg` poster) |
| `cv-window.png` | CV tracking — the tracking window with a lock-on target |
| `pc-app.png` | Control surfaces — PC app screenshot, one camera on air and one on preview |
| `move-panel.png` | Control surfaces — the Move panel |
| `cad.png` | Build it — CAD model |
| `pcb.jpg` | Build it — the mount PCB |

Landscape ~1600px wide works best; JPG for photos, PNG for screenshots.

The hub display's screens (`hub-*.png`) are its own UI, drawn on a Mac by
`firmware/esp32_display_p4/host/render.sh` (1024 × 600, into
`.build/p4-host/shots/`): re-render and copy them after a UI change. The mounts'
round screens (`mount-*.png`) come from `python3 tools/amoled_host.py <folder>`.

## Video

Clips are 960×540 H.264 MP4, no audio, `-movflags +faststart`, ~1.5 MB per
40 s — small enough to sit in the repo, and they play inline everywhere
(`muted` + `playsinline` is what lets iOS Safari play them in the page). Each
has a same-named `.jpg` poster frame, pulled from the encoded clip.

Keep the **camera master out of git** — `docs/assets/img/*.mov` is gitignored.
Binaries don't delta-compress, so a master committed once stays in history
forever. Encode to MP4 in a scratch directory, check it, then commit only the
final file. To re-encode from a master:

```
ffmpeg -ss <start> -to <end> -i master.mov -an \
  -vf "fps=24,scale=960:540:flags=lanczos" \
  -c:v libx264 -preset slow -crf 31 -pix_fmt yuv420p \
  -profile:v main -movflags +faststart -g 48 out.mp4
```

## Manual pages

Pages under `docs/manual/` use the same self-filling photo-slot convention.
So far:

| File | Where it appears |
|---|---|
| `rig-overview.jpg` | Getting started — a whole rig |
| `mount-home.png` | The mounts — round AMOLED status screen |
| `mount-level.svg` | The mounts — spirit-level screen |
| `mount-setup.png` | The mounts + Pairing — Setup screen |
| `mount-number.png` | Pairing — the number pad behind Setup's camera button |
| `mount-on-air.png` / `mount-preview.png` | On air & locations — the ring, red and green |
| `hub-home.png` | Hub touchscreen — home screen (hero) |
| `hub-positions.png` | Hub touchscreen — Positions screen |
| `hub-detail.png` | Hub touchscreen — per-camera control |
| `hub-config.png` | Hub touchscreen — Config screen |
| `hub-on-air.png` | Hub touchscreen + On air & locations — home screen in the middle of a mix |
| `hub-pairing.png` | Hub touchscreen — Config, Mounts |
| `hub-controller.png` | Hub touchscreen — the game controller panel |
| `phone-portrait.png` | Web app — phone in portrait (hero) |
| `phone-landscape.png` | Web app — phone in landscape |
| `phone-on-air.png` | Web app — the chosen camera is on air |
| `phone-where.png` | Web app + On air & locations — "Where are you?" |
| `ipad-landscape.png` | Web app — extended view on a tablet |
| `web-mounts.png` | On air & locations — Config, Mounts on a tablet |
| `lookat-move.mp4` | Look-at — a full move, camera POV |
| `lookat-reaim.mp4` | Look-at — re-aiming to a second subject mid-move |
| `slider-rail.mp4` | The mounts — the head travelling its rail |
| `mount-rail.jpg` | The mounts — the head on its slider rail |
| `mount-pole.jpg` / `mount-pole2.jpg` | The mounts — the slider-less clamp build |
| `slider-production.mp4` | The mounts — slider move during a live set |
| `slider-venue.mp4` | The mounts — the same rig from the back of the hall |

The mount's home and level screens are SVG recreations of the 1.75" round AMOLED
rather than photographs — they stay crisp at any size and are far smaller than a
photo of a panel. Its other screens are the mount's own UI, drawn on a Mac by
`python3 tools/amoled_host.py <folder>` (466 × 466, nothing outside the glass). The
hub screens are the display's own UI, rendered on a Mac (above). Round mount screens
use the `round` figure class so the square artwork is capped and centred. The
phone/tablet web-app shots are clean screen captures, so PNG. More slots will be
added as manual sections are written.
