# Multicam tracker — watch only

Finds the people in every camera's window of the ATEM multiview and shows, on
a web page, who each camera would follow and which way it would move. **It
sends nothing to the hub: no mount moves.** It exists to find out, on real
shows, whether following five cameras from the multiview can work before
anything is allowed to move.

## On the Mac that runs it

1. The code: clone the repository, or `git pull` in a copy already there.

   ```bash
   git clone https://github.com/cbradburne/PTS.git
   ```

2. Python 3.11 or newer (python.org's installer), then once:

   ```bash
   python3 -m pip install ultralytics
   ```

   That brings PyTorch (with the Mac's graphics chip), OpenCV and NumPy. The
   first run fetches the pose model (`yolov8n-pose.pt`, about 6 MB) into
   `~/.cache/ultralytics`. It is the same model the PC app's tracker uses.

3. The multiview goes in as a webcam. A multiview output of the ATEM goes over
   SDI to a capture device the Mac sees as a camera: an SDI-to-USB box, or an
   SDI-to-HDMI converter and an HDMI capture stick. Use 1080p, not 1080i, if
   the ATEM offers it.

4. macOS asks before any program reads a camera. The first time, allow the
   Terminal (or whichever app runs the tracker) in System Settings → Privacy &
   Security → Camera.

## Running it

From the repository folder:

```bash
python3 multicam --list-devices
```

```bash
python3 multicam --device 0
```

Then open the page in any browser:

- on the Mac itself: `http://localhost:8770`
- from anything else on the same network (the PC's second monitor, an iPad):
  one of the addresses it prints when it starts, `http://<its IP address>:8770`
  or `http://<its name>.local:8770`

If the Mac's firewall is on, macOS asks the first time whether Python may
accept incoming network connections. Allow it, or only the Mac itself can open
the page. The page needs nothing from the hub yet, so the Mac only has to be on
a network the viewer can reach. Put it on the rig's network anyway: the next
stage talks to the hub.

Other ways to run it:

- `python3 multicam --file multiview.mov` plays a recording of the multiview
  (QuickTime's File → New Movie Recording, with the capture device chosen as
  the camera), round and round.
- `python3 multicam --demo` needs no ATEM: it builds a multiview from two
  photos, and the people in it come and go.

Ctrl-C stops it. Once a minute it writes a `MULTICAM TIMING` line: detection
rounds a second, how long a round takes, and how old a frame is when it's
looked at.

## The page

- **Layout** shows the whole multiview, with each window numbered.
  - Set the four quadrants to match the ATEM: each is one large window or four
    small ones. The rig's layout (Preview and Program across the top, eight
    small windows below) is the default.
  - Under **PTS cameras**, choose which window shows each PTS camera. The
    ATEM's inputs aren't in PTS order, so this is where they're matched up.
    Clicking a window in the multiview does the same thing, from the window's
    side.
  - Leave Preview and Program untracked: they repeat a camera that has its
    own window. Untracked windows are dimmed and never looked at.
  - **Border trim** keeps the tally border out of the picture. **Label strip**
    hides the window labels, if they're on.
- Each PTS camera's tile shows everyone found in its window. Click a person to
  follow them, or use **Follow centre**. **Release** stops following.
- The tile's header says what the mount *would* do: **Holding** while the head
  is inside the dashed hold box, or **Would pan left / tilt up**…
  - **Searching** means the person has gone.
  - **Lost** means they've been gone 2 s and the tracker has given up, as the
    PC app's tracker does.

Settings are kept in `~/Documents/PTS/multicam.json`. The demo keeps its own,
in `multicam-demo.json`. The demo's multiview is laid out like the rig's and,
like the ATEM's, doesn't change when the page's settings do.
