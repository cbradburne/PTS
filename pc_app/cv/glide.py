"""How CV Track follows while the slider carries the mount along.

Where the mount stands, CV Track holds the shot still until the followed person leaves a box
around the target, and then brings them back (tracking_loop.py).  On a moving slider that is a
bounce: the slide itself carries them out of the box, over and over, and each time the head
stands, hurries after them and stands again.  2026-12-26, the operator, sending the slider to
its far end: "the pan is bouncing in and out of moving".  The slide called for a steady
2 deg/s, and the pan did 0 and 9 by turns.

So while the slider moves there is no box, and the head never stands.  It turns at

    rate x the slider's speed  +  pull

`rate`, the degrees an axis has to turn for every millimetre of slide, depends on how far away
the person is and in which direction, and nobody says so.  It is learned, out of what is left
for the pull to do, in the first seconds of a slide, and kept for the next one.  With it the
head sets off, slows down and turns back together with the slider.

`pull` brings the person back to the target: half the usual speed (follow_law.py), for an
offset evened out over SMOOTH_S, so that the few pixels a detection is out by do not show as
twitches in a pan that is otherwise steady.  Somebody who walks meanwhile gets further off, and
from EASY to FAR the usual speed takes over from the pull: they are followed as ever.

Somebody the box held off the target is not fetched as the slider sets off: a pan that swings to
them first, perhaps against the slide, is what everybody would see.  They stay where they stand
in the picture, and are eased to the target along the way (EASE_MM).

And somebody hidden by something the slider passes?  The head goes on at the learned rate alone,
which keeps the place where they were in the picture, and there they are when they come out on
the other side (Glide.along).

The multicam tracker has no part in this: there a slide takes the camera away from it.

No Qt, no OpenCV.  tools/test_cv_slide.py runs it, in the tracking loop, against a simulated
slider, mount and picture.
"""
from __future__ import annotations

import math

from comms.protocol import Axis

from .follow_law import FOLLOW_RATE

# ---- the slider -------------------------------------------------------------------------

# The mount is asked where it is this often while somebody is followed: while its slider moves,
# and while it stands, which is how late the start of a slide is noticed.
ASK_MOVING_S  = 0.2
ASK_STILL_S   = 0.5
# Its speed is taken over about this long, three answers apart: from one to the next, a few
# hundredths of a second that one of them was late show in it, and in the pan.
SPEED_OVER_S  = 0.65
# Answers closer together than this were held up on the way and came in a bunch.  Only the last
# of them says where the slider is now: with all of them it seems to race.
BUNCH_S       = 0.03
# Without an answer for this long nobody knows, and it counts as standing.
GONE_S        = 1.0


class Slide:
    """What the slider of the followed camera's mount is doing: by the mount's own word, so it
    is known whichever device set it going.

    A mount says where its axes are when it is asked, and only then.  So it is asked here, but
    not while somebody else's questions (the move log's, another computer's) bring the answers
    often enough."""

    def __init__(self, mount_manager) -> None:
        self._mm = mount_manager
        self.forget()

    def forget(self) -> None:
        """It is another camera's from here."""
        self._places: list[tuple[float, float]] = []       # (when, mm), the newest last
        self._going = False                                # ... and with that one it moved
        self._heard = self._asked = -math.inf

    def watch(self, mount_id: int, now: float) -> None:
        """Every tick: take the newest answer, and ask the next question if it is time to."""
        st = self._mm.state(mount_id)
        if not st.has_slider:
            self._going = False
            return
        if st.position is not None and st.position_at > self._heard:
            self._heard = st.position_at
            self._take(st.position_at, st.position.slider_mm, st.position.axis_moving(Axis.SLIDER))
        wait = ASK_MOVING_S if self.going(now) else ASK_STILL_S
        if now - max(self._heard, self._asked) >= wait:
            self._asked = now
            self._mm.ask_position(mount_id)

    def _take(self, t: float, mm: float, going: bool) -> None:
        self._going = going
        while self._places and t - self._places[-1][0] < BUNCH_S:
            self._places.pop()
        self._places.append((t, mm))
        while len(self._places) > 2 and t - self._places[0][0] > SPEED_OVER_S:
            self._places.pop(0)

    def going(self, now: float) -> bool:
        return self._going and now - self._heard < GONE_S

    def speed(self, now: float, fastest: float) -> float:
        """mm/s, to either side; no more than `fastest`, what the slider can do."""
        if not self.going(now) or len(self._places) < 2:
            return 0.0
        (t0, a), (t1, b) = self._places[0], self._places[-1]
        return max(-fastest, min(fastest, (b - a) / (t1 - t0)))


# ---- the head ---------------------------------------------------------------------------

PULL      = 0.5     # the pull is this much of the usual speed,
SMOOTH_S  = 0.3     # for the offset as it was over the last moments
# From here on, a fraction of the picture's width for pan and of its height for tilt, the usual
# speed takes over from the pull, and from there on it has.
EASY      = 0.04
FAR       = 0.08
# Somebody held off the target is eased to it over about this much of the slide.
EASE_MM   = 300.0
# A head that stood, or did something else, goes over to all this in about this long: at once
# after somebody far off.
SOFT_S    = 1.0
# ... and somebody out of sight: what it did last may have been after what hides them.
ALONE_S   = 0.5
# What the pull has to do all the time goes over into the rate in about this long.  Less: it
# swings past.  More: the first slide carries the person further off before the rate is known.
LEARN_S   = 4.0
SLOW_MM_S = 25.0    # a slider slower than this teaches little: other things move the picture too
MOST_RATE = 0.2     # deg/mm: somebody 30 cm from the camera
# The slider stands again: the head goes on until this near, a fraction of the picture's width,
# so slowly by then that its stop does not show.
SETTLED   = 0.005
# Without a position of the head for this long the mount has been brought to rest meanwhile.
BREAK_S   = 0.35


class Glide:
    """One axis of the head, pan or tilt, while the slider moves, and after that until the
    person is back where they belong."""

    def __init__(self) -> None:
        self.rate = 0.0             # deg for every mm of slide
        self.on   = False
        # Shares of half the picture's width, as in follow_law.py: where the person is, evened
        # out, and where they are to be, on the way from where they were held to the target.
        self._at  = self._to = 0.0
        self._was = self._t = 0.0
        self._alone = False         # nobody in sight: see along()

    def speed(self, now: float, err_px: float, frame_w: int, size: int, usual: float, follow,
              slide: float, going: bool, doing: float, held: bool) -> float:
        """deg/s for a head err_px off the target, in a picture frame_w pixels wide.

        size: its width for pan, its height for tilt.  usual: what follow_law makes of it.
        follow: the camera's Speed.  slide: the slider's speed, mm/s.  going: it moves.
        doing: what the axis does at the moment, deg/s.  held: the hold box holds it."""
        half = frame_w / 2.0
        share = err_px / half
        dt = min(now - self._t, BREAK_S) if self.on else 0.0
        fresh = not self.on or self._alone or now - self._t > BREAK_S
        self._alone = False
        if fresh:
            self.on, self._at, self._to = True, share, share if held else 0.0
        self._t = now

        self._at += (share - self._at) * min(1.0, dt / SMOOTH_S)
        self._to *= math.exp(-abs(slide) * dt / EASE_MM)
        off = self._at - self._to
        if not going and abs(off) <= 2.0 * SETTLED:
            self.on = False
            return 0.0

        far = max(0.0, min(1.0, (abs(share - self._to) * half / size - EASY) / (FAR - EASY)))
        # Half the usual speed.  A Speed set higher by hand than the lens calls for is for
        # somebody running; here it would only pull at every pixel.
        pull = PULL * min(follow.speed, FOLLOW_RATE * follow.view) * off
        ease = self._to * abs(slide) / EASE_MM * follow.view
        self.rate += (1.0 - far) * pull / LEARN_S * slide / (slide ** 2 + SLOW_MM_S ** 2) * dt
        self.rate = max(-MOST_RATE, min(MOST_RATE, self.rate))
        v = self.rate * slide + (1.0 - far) * (pull + ease) + far * usual
        # What it did before this, going over into it.
        if fresh:
            self._was = doing - v
        self._was *= 1.0 - dt / max(dt, SOFT_S * (1.0 - far), 1e-6)
        return v + self._was

    def along(self, now: float, slide: float, doing: float) -> float:
        """deg/s while the slider moves and the person is out of sight: what keeps the place
        they were in where it is in the picture.  slide, doing: as above."""
        v = self.rate * slide
        if not self._alone:
            self.on = self._alone = True
            self._was = doing - v
        else:
            self._was *= 1.0 - min(1.0, (now - self._t) / ALONE_S)
        self._t = now
        return v + self._was
