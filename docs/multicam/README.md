# Multicam tracker (watch only)

A web page that watches the ATEM's multiview and finds people in every PTS
camera's window: who each camera would follow, and whether it would pan or
tilt. **It moves nothing.** The page has no way to reach the hub, and the tests
fail if its code ever fetches anything but its own files.

Everything runs in the browser. Nothing is installed, and the picture never
leaves the computer.

## Putting it on your own site

The tracker is this folder and nothing else: the page (`index.html`,
`app.js`, `detect.js`, `engine.js`, `follow.js`, `layout.js`, `offline.js`
and `sw.js`) and `vendor/`, the person detector and the runtime it runs on
(130 MB, with their licences; `vendor/README.md` says where each file came
from). There is no server code and no build step. Nothing in the page names a
particular site or fetches from one, so a copy needs no site but its own. Put
the folder on a web server and the tracker is at that address.

The one rule: the page has to reach the browser over **https**, or from the
computer it runs on (`localhost`). Browsers only let a page use a camera, the
graphics chip and an offline copy from such an address. Opened straight from
the disk (double-clicking `index.html`), it will not run.

**GitHub Pages, from a fork of this repository** (free, for a public
repository):

1. Fork the repository on GitHub.
2. In the fork, **Settings → Pages**: under "Build and deployment", Source
   "Deploy from a branch", then branch `main` and folder `/docs`, and Save.
3. A minute or two later the tracker is at
   `https://<your-user-name>.github.io/<repository>/multicam/`.

**GitHub Pages, the tracker alone:** make a new repository and put the
folder's contents at its top level with git or GitHub Desktop (GitHub's
website only uploads files up to 25 MB, and three in `vendor/` are bigger).
Then in Settings → Pages choose branch `main` and folder `/ (root)`. The
tracker is at `https://<your-user-name>.github.io/<repository>/`.

**Any other web server with https:** copy the folder onto it. The server has
to send `.js` and `.mjs` files as JavaScript and `.wasm` as
`application/wasm`, as current servers do.

**The tracking computer itself**, where Python is there to use: in the folder
that holds the files, run

```bash
python3 -m http.server 8770 --bind 127.0.0.1
```

and open http://localhost:8770/ in the browser on that computer.

**Everything comes from its own site**, the detector included; nothing is
fetched from anywhere else. **After the first visit it does not even need
that.** The browser keeps a copy of the page (`sw.js`), and the page keeps the
detector. Whenever the site answers, the page is the site's current one; when
it does not, the kept copy opens, and a note at the top says so and when the
copy was made.

## What it needs

- **The multiview as a camera.** The browser can only see a capture device
  that the computer treats as a webcam: SDI or HDMI to USB, one that needs no
  driver (UVC). A device that needs Blackmagic Desktop Video or another driver
  will not show up on a machine where nothing can be installed. The browser
  asks whether the page may use the camera; allowed on every visit, the page
  starts the same camera on its own next time. **Picture** chooses another, or
  plays a recording of the multiview instead.
- **A browser with WebGPU**, so the detector runs on the graphics chip: Chrome
  or Edge, or Safari on macOS 26 or later. The chip at the top shows which:
  "graphics chip · RTMO-s", or "processor" (much slower), with a note saying
  why.
- **Its site on the first visit**, for the page and the detector: about
  50 MB, or 70 MB where the graphics chip has no half-precision maths.
- **Its own screen.** Browsers slow a page down while its window is minimised,
  hidden or covered, and the tracker slows with it.

## Using it

- Each PTS camera has a tile showing its window of the multiview, the people
  found in it (a box each, and a dot on the head, or a ring when the head was
  placed from the shoulders), the hold box and, when it is following someone,
  what it would do: "Would pan left", "Holding". "Searching" counts the
  seconds since the person was last seen; after 2 s it gives up ("Lost").
- **Click a person** in a tile to follow them, or **Follow centre** to take the
  person nearest the aim point. **Release** (or **Release all**) stops.
- **Layout** sets the multiview: each quadrant is one large window or four
  small ones (the ATEM's 4, 7, 10, 13 and 16 views), which window is which PTS
  camera, and Preview and Program, which are never tracked. Below that:
  Border trim and Label strip (what is cut off each window), Head height
  (where the head is aimed), Hold box, Rounds (per second) and Detector:
  **RTMO-s** finds more, **RTMO-t** is faster. Everything is saved in this
  browser.

The defaults are the rig's multiview: Preview and Program large across the
top, eight small windows below, window 3 is PTS 1 through window 7 is PTS 5.

## How it decides

The same rules as the PC app's tracker, so a night of watching says whether
following five cameras this way can work:

- **The head** comes from the 17 body keypoints by the PC tracker's rule
  (`head_from_keypoints` in `pc_app/cv/tracker.py`): the face points, or the
  shoulders when the face is turned away.
- **One box per person.** RTMO sometimes boxes a person twice. A weaker box
  lying almost on top of a stronger one is dropped, by the overlap rule (0.7)
  the PC tracker's YOLO uses.
- **Following**: the hold box, the arrival margin, keeping the same person
  (box overlap, or the nearest head on a fast step), and giving up after 2 s
  without them, all with the numbers in `pc_app/cv/tracking_loop.py`. The
  tests fail if the two disagree.

The PC tracker's detector (Ultralytics YOLO) is AGPL-licensed, which a public
page cannot carry alongside this project's licence. The page uses **RTMO**
(OpenMMLab, Apache-2.0), which finds the same 17 keypoints, run by **ONNX
Runtime Web** (Microsoft, MIT). Both are in `vendor/` at exact versions,
with their licences.

Two windows of the same size go into each picture the detector sees, so the
rig's five small windows take three runs a round. Measured on an M4 Pro in
Chrome against YOLO on the same five windows of a test multiview (59 people,
56 heads):

| Detector | People found | Heads found | Round, benchmark |
|---|---|---|---|
| RTMO-s | 58 of 59 | 55 of 56, median 1.7 px from YOLO's | 51 ms |
| RTMO-t | 58 of 59 | 55 of 56 | 33 ms |

In the running page, which also decodes and draws the video, RTMO-s took
about 70 ms a round on the same Mac, at 12 rounds a second. Other computers'
times will differ: the page shows its own, as ms per round and rounds per
second.

## Working on it

The files are served as they are; there is no build step. From the
repository:

```bash
python3 -m http.server 8770 --bind 127.0.0.1 --directory docs
```

Then open http://localhost:8770/multicam/ (the camera works there, because
browsers treat localhost as secure). Adding `?video=` and the address of a
recording on the same server plays that instead of a camera.

The offline copy checks every file with the server on each load, so an edit
shows at the next reload; stop the server and reload to see the kept copy. A
new file also goes into `FILES` in `sw.js`, or the copy will not have it, and
into the list at the top of this page; the tests check both. A new version of
the runtime or a model goes into a new folder in `vendor/`: its README says
how.

The tests run the page's own JavaScript in node:

```bash
tools/run_tests.sh multicam
```

`layout.js` is the multiview map, `follow.js` the follower, `detect.js` the
head rule, packing and the detector, `engine.js` the rounds, `app.js` the page,
`offline.js` and `sw.js` the offline copy.
