# More than five mounts

How the rig handles more than five mounts, why it does it this way, and what to
watch as it grows. How to set it up is in the manual:
[On air & locations](manual/locations.html).

First written on 2026-09-18 as a plan; rewritten in December 2026, when it was
built.

## How it works

**A camera's number runs from 1 to 20** (`NUM_MOUNTS`). It is chosen on the
mount's own screen, and it is what every message carries.

**A screen shows five at most.** The hub keeps up to four **locations**, each
with a name, a video switcher's address and five rows, and each row has a camera
number and the switcher's input that camera is on (`firmware/shared/locations.h`).
A row can be empty, and nothing is drawn for it: a rig with two mounts has two
rows.

**Each screen keeps for itself which location it is at**: the PC app in its
settings, the web app in the browser, the hub's display in its own memory. The
hub does not know and does not need to.

**On a screen everything goes by row, on the wire by number.** Row and colour
belong together, so the first camera is green at every location; tabs, stick,
faders and dials act on a row, and the number is looked up at the last moment.

Things that follow from it:

- OSC reaches every mount by its number, shown somewhere or not.
- A mount that no screen shows is still polled, watched and recovered like any
  other. A mount that nobody can see must not become one that nobody can
  diagnose.
- A visible mount that goes offline keeps its row. Moving another one into its
  place would move cameras under the operator's hands.
- After the cameras of a screen change, a finger or a stick that is still held
  moves nothing until it has been let go once.
- **An E-STOP stops every mount**, at every location. Number 0 on the wire means
  "all", and only the E-STOP may use it.

## Why twenty

```
ESP_NOW_MAX_TOTAL_PEER_NUM = 20      partners per board
```

The hub and each satellite can have twenty mounts on their own radio, and no
more. Twenty numbers therefore fit whatever the mounts' places are, even if all
of them hang on one board. More would need the mounts to be spread over the
satellites by plan.

## Old firmware beside new

Numbers 1 to 5 work with any mix. For a number above 5:

| Board | With old firmware |
|---|---|
| Hub | ignores the mount |
| Satellite | hears the mount, but does not pass commands on to it |
| Mount's round screen | cannot be given such a number |

The hub keeps the pairing of cameras 1 to 5 where every earlier version keeps it
and the rest beside it, so going back to an older hub firmware loses none of the
first five.

## Who is driving: still open

There is no arbitration: the last command wins, and nobody is told that somebody
else has taken a camera. With one operator this never matters. With two rooms it
can: the foyer takes camera 3 for a shot, the hall jogs it a second later, and
neither screen shows the other. (The multicam tracker is the exception: it lets
go of a camera as soon as anybody else moves it.)

**The answer is to show it, not to lock it.** An operator has to be able to take a
camera at once, and a lock that somebody in another room has to release is worse
than the collision it prevents. The least that would help: the hub remembers which
client last commanded each mount, and when, and says so with the rest of the
mount's state, so that a screen can show "driven from Foyer, 2 s ago".

## Load

A satellite relaying two mounts was offered 62 frames in 10 s, about **3 a second
for each mount** of keepalive and polling. Twenty mounts are about 60 a second if
they all hang on one radio. With one frame in the air at a time, a full queue of
32 drained in 30 to 90 ms on the bench: several hundred frames a second. So there
is room, but it is four times what the rig was tuned with.

- **Measure rather than assume.** `sends held back per 10 s` on the hub and
  `offered / sent / refused` on each satellite, in every health line, show it
  first.
- **Spread the mounts over satellites** rather than putting them all on the hub's
  own radio, and by signal rather than by convenience: the way back, from the
  mount to its base, is the one that decides.

## Held in reserve: a hub without radio

Every mount reached through a satellite, and none by the hub itself. That is not
about load but about faults: a hub whose radio cannot get stuck never has to
restart for it, and a restart of the hub takes the PC app, the display, OSC and the
web app with it.

It waits because the hub now recovers from a stuck radio by itself in about
25 seconds, because it would put all the mounts on the satellites instead, and
because a rig of one or two mounts would need a satellite where the hub alone does
it today. It would be worth it if the hub's radio got stuck again in spite of that.
It can be tried without any change: give every mount a satellite, and the hub's
radio falls silent by itself.
