# Multicam tracker

A web page that watches the ATEM's multiview, finds people in every PTS
camera's window and follows them. Opened from the hub's own page
(`http://<hub>/multicam`) it can move the mounts: pan and tilt only, and only
while its **Move mounts** switch is on. Opened any other way it is **watch
only**: it shows who each camera would follow and whether it would pan or
tilt, and moves nothing. The page talks to nothing but the hub's page that
opened it, and the tests fail if its code fetches anything but its own files.

Everything runs in the browser. Nothing is installed, and the picture never
leaves the computer.

## Putting it on your own site

The tracker is this folder and nothing else: the page (`index.html`, `app.js`,
`detect.js`, `drive.js`, `engine.js`, `follow.js`, `law.js`, `layout.js`,
`link.js`, `offline.js` and `sw.js`) and `vendor/`, the person detector and the
runtime it runs on (130 MB, with their licences; `vendor/README.md` says where
each file came from). There is no server code and no build step. Nothing in the
page names a particular site or fetches from one, so a copy needs no site but
its own. Put the folder on a web server and the tracker is at that address.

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
  plays a recording of the multiview, to try the tracker out: a recording never
  moves a mount. Changing the picture lets every camera go.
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
  found in it (a box each, and a dot on the head, or a ring where it must be
  when the face is not seen), the hold box and, when it is following someone,
  what it would do: "Would pan left", "Holding". "Searching" counts the
  seconds since the person was last seen; after 2 s it gives up ("Lost").
  "Picture frozen" does the same for a window that has shown exactly the same
  picture, to the last pixel, for half a second: the feed has stopped, and
  nobody can be picked there until it moves again.
- **Click a person** in a tile to follow them, or **Follow centre** to take the
  person nearest the aim point. **Release** (or **Release all**) stops.
- **Layout** shows which window is which PTS camera (next section), and each
  quadrant: one large window or four small ones (the ATEM's 4, 7, 10, 13 and
  16 views). Leave Preview and Program untracked: they repeat a camera that has
  a window of its own. Below that: Border trim and Label strip (what is cut off
  each window), Head height (where the head is aimed), Hold box, Rounds (per
  second; below 4 the tracker only watches) and Detector: **RTMO-s** finds
  more, **RTMO-t** is faster. Everything is saved in this browser.

## Which window is which camera

Opened from the hub's page, the tracker knows this already. Which input of the
switcher each camera is on is set once, for the red and green borders (Config,
Mounts, in the PC app or the web app), and the switcher itself tells the hub
which input each window of its multiviews shows. Under Layout this is **From
the hub**:

- With several locations on one hub (a hall and a foyer, say, each with its own
  switcher and cameras), the hub's page asks which one this computer is at. The
  browser remembers the answer.
- When someone rearranges the multiview at the switcher, the tracker's windows
  change with it. It lets go only of a camera whose window is another one now.
- Where a switcher has more than one multiview, choose under Layout which one
  is the picture: **Multiview 1**, **2** and so on.
- As long as the switcher has said nothing (it has no address on the hub, or
  does not answer), the usual arrangement counts: Preview and Program large
  across the top, inputs 1 to 8 in the two rows below them.

**Any window can be given to any camera by hand**, all 16 of them, PTS 1 to 20:
click the window and choose the camera, or choose the window in the list of
cameras. From then on the windows stay exactly as set, whatever the switcher
shows and whichever location is chosen, until someone presses **From the hub**.

Opened on its own, without the hub, the tracker has the windows last used in
this browser. The first time, that is Preview and Program at the top and PTS 1
to 5 in windows 3 to 7.

## Moving the mounts

The tracker cannot reach the hub by itself: it is an https page, the hub is
plain http, and browsers let no https page connect to an http address. So
the hub serves a page of its own that opens the tracker and carries its moves
to the hub. It needs the hub firmware that has that page, and the computer on
the hub's network (its Wi-Fi, or the wired network of a wired hub). Which window
is which camera comes from there too, with hub firmware that knows locations.

1. Open **http://pts-hub.local/multicam** in the browser. The name works on
   the hub's Wi-Fi and on the wired network of a wired hub. Where the browser
   cannot find it, use the hub's number instead: on its Wi-Fi,
   http://192.168.4.1/multicam; on a wired network, the address the network
   gave the hub.
2. The first time, type the tracker's address: your own copy of it (above),
   https. The browser keeps it, once for each way of reaching the hub: opened
   by its name and by its number, the hub's page asks once for each.
3. **Open the tracker.** It opens in a window of its own: put that on its own
   screen. Leave the hub's page open in its window: it carries the moves.
4. The tracker says **Linked · mounts still**. Switch **Move mounts** on: each
   camera that is following someone moves, the others stay still.

What a mount is sent: pan/tilt jogs, never the slider or the zoom, by the rules
and the numbers of the PC app's CV Track (`pc_app/cv/follow_law.py` and
`tracking_loop.py`; the tests run the two against each other). It holds while
the head is inside the hold box; once out, it moves at a speed in proportion to
how far the head is from the aim point, slow enough to stop in time, until the
head is back at the aim point. Taking someone new takes the camera from a
look-at subject at once, as a pick on the PC app does. Taken while the camera
is on its way to a stored position, the tracker's first move ends that journey,
slider and zoom included, as the joystick's does.

**Speed**, on each tile, is how fast that is: degrees a second for a head half
the picture's width from the aim point. The camera sets the slider. It reports
its focal length and what it is recording, and those say how many degrees wide
the picture is, so the slider goes up as you zoom out and down as you zoom in,
and a crop of the sensor (the Pocket 4K's windowed 1080) halves it. Move it by
hand and that camera stays as much faster or slower through every zoom;
**Auto** gives it back to the lens. A camera that reports nothing has the
slider where you put it, and this browser remembers that: higher if people get
near the edge before the camera catches up, lower if it swings past them. The
speed dials do not matter to the tracker: it uses the mount's fastest pan/tilt
speed, as set in Config. (The lens and the format need hub version 6. With an
older hub, set the slider by hand.)

**Who has the camera.** The hub moves a camera for the tracker only while it
holds it for it: from the moment someone picks a person on that camera (or
switches Move mounts on while it follows someone) until the tracker has
finished with it. Moving that camera any other way takes it back at once, from
anywhere: a jog (a zoom too, which stops the pan and tilt) from a phone, the PC
app, a hub display or OSC; a recall of a stored position; a look-at subject; a
slide; a run started or stopped; E-STOP; homing. The tracker's tile then says
**Released** and why, "sent to a position from the web app" say, and nothing
more of the tracker's reaches that mount until someone picks a person on it
again. Changing its speed, storing a position, a camera setting: none of these
takes it back.

**Two trackers at once**, in two windows or on two computers, each opened from
a hub's page of its own: a camera belongs to the one that took it. The other's
pick is refused, "another tracker has it", until the first releases the person,
switches Move mounts off or closes. Closing one lets go of its own cameras and
leaves the other's alone, and one whose page has gone without a word (the
computer lost power, say) does not keep them: once the hub notices, the next
pick takes the camera.

**CV Track on the PC app.** The PC app's CV Track tells the hub when it starts
on a camera, and keeps telling it every second while it runs. The tracker loses
that camera at once, its tile says **Released**, "taken by CV Track from the PC
app", and a pick on it is refused with the same words until CV Track stops (its
Stop Tracking, the PC joystick, a look-at subject, its window closing, or it
giving up on a lost person). Then pick the person again. If the PC app stops
telling the hub without saying it has finished (it crashed, or lost the hub),
the hub gives up on CV Track after 5 seconds and lets picks through again. This
needs the PC app and the hub both updated: an older PC app says nothing, and an
older hub ignores what it says, so the camera goes to whichever tracker moved
it last.

What stops it: **Release**, **Release all**, **Move mounts** off, **Esc**,
**Stop all** on the hub's page; someone else moving the camera; the person lost
for 0.35 s, or their window's picture frozen for half a second; the mount
having turned right round, or tilted 120 degrees, without getting to the
person, who is most likely in another camera's window; no picture arriving from
the capture device; another picture chosen; fewer than 4 detection rounds a
second, too few to steer by (the badge at the top says so, and moves start
again when there are enough); the tracker's window hidden (covered, minimised),
until it is in view again; the hub's page not answering for a second; either
page closing. **Move mounts** off, **Esc**, **Stop all** and closing a page
stop the mounts at once; when a person is released or lost they slow down
first, so that the picture does not jolt. A move that takes more than a quarter
of a second to get from the tracker to the hub's page (the computer stalled) is
dropped, not sent late; a stop is sent however late. And whatever happens to
the pages, the computer or the network, a mount stops by itself half a second
after the last move it was sent.

When the tracker's window closes, and on Stop all, every camera goes back to
the hub. While the tracker is only hidden, or the hub's page cannot reach the
hub, it keeps them, and carries on when it can.

**Phones and iPads while it moves.** The hub's Wi-Fi and its link to the
mounts share one radio, so while anyone moves a mount from a browser or OSC
(the tracker included) the hub sends the browsers less: each mount's status
once a second instead of up to five times, and each camera setting (iris,
focus and so on) at most once a second. The web app stays connected and up to
date, a little more slowly, however long the tracker follows someone.

## How it decides

The same rules as the PC app's tracker, so a night of watching says whether
following five cameras this way can work:

- **The head** comes from the 17 body keypoints by the PC tracker's rule
  (`head_from_keypoints` in `pc_app/cv/tracker.py`): the face points, or the
  shoulders when the face is turned away. Something before the head of the person
  followed leaves only their body to see: their head is then where it was to
  their hips, and the camera stays level instead of aiming at the top of what is
  left of them.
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

`layout.js` is the multiview map, `follow.js` the follower, `law.js` how fast
to turn, `drive.js` what each mount is sent, `link.js` the link to the hub's
page, `detect.js` the head rule, packing and the detector, `engine.js` the
rounds, `app.js` the page, `offline.js` and `sw.js` the offline copy. The hub's
page is `firmware/shared/multicam_link.h` in the PTS repository, and which
cameras the hub holds for the tracker `firmware/shared/multicam_hold.h`.
