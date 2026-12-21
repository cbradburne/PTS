// Following: who each camera follows, and what its mount should do.
//
// Nothing here talks to a mount: drive.js turns these answers into jogs, and
// only while Move mounts is on. It answers the questions the page shows:
//   - which person the operator picked, and whether the tracker keeps the SAME
//     person from one detection round to the next;
//   - where that person's head is against where it should sit (the target);
//   - whether the mount WOULD move: the PC tracker's hold box, per axis, with
//     the same hysteresis (hold until the head leaves the box, then move until
//     it is back near the target);
//   - when the person is gone: searching, then lost, after the PC tracker's
//     give-up time. A picture that has frozen counts as gone.
//
// The numbers are the PC tracker's (pc_app/cv/tracking_loop.py), mirrored.
// tools/test_multicam_follow.py reads them from its source, so the two cannot
// drift apart unnoticed.
//
// Following here is by detection alone, with no correlation tracker between
// rounds: the PC tracker needed one because its detector managed about 4
// rounds a second on the concert PC's processor; here every window is
// detected about 12 times a second. Whether that is enough to keep the right
// person when people cross is one of the things this watch-only stage is for.
//
// A person is { box: [x, y, w, h], head: [x, y] or null, from: 'face' |
// 'shoulders' | '' }, in the pixels of the camera's window.
//
// Pure: no page, no browser. tools/test_multicam_follow.py runs it in node.

// Mirrored from pc_app/cv/tracking_loop.py: tools/test_multicam_follow.py checks.
export const HOLD_FRACTION = 0.06;     // hold while the head is within this share of the picture
export const ARRIVE_FRACTION = 0.015;  // once moving, until it is back within this share
export const IOU_REANCHOR = 0.30;      // boxes overlapping this much are the same person
export const REACQUIRE_WIDTHS = 1.5;   // else the nearest head within this many box widths
export const MAX_LOST_S = 2.0;         // unseen this long and the tracker gives up

// A window whose picture has been exactly the same, to the last pixel, for
// this long has frozen. A camera's picture never is: there is always noise in
// it. The feed, the capture device or the browser has stopped and is showing
// its last picture, and a mount steered by it would run on towards a person it
// can never reach. Long enough for a slow source: two new pictures a second.
export const FROZEN_S = 0.5;

// A click within this share of the picture's width of someone's head picks
// them even outside their box (a small figure in a wide shot).
export const PICK_REACH = 0.08;

export function iou(a, b) {
  const [ax, ay, aw, ah] = a, [bx, by, bw, bh] = b;
  const ix = Math.max(0, Math.min(ax + aw, bx + bw) - Math.max(ax, bx));
  const iy = Math.max(0, Math.min(ay + ah, by + bh) - Math.max(ay, by));
  const inter = ix * iy;
  const union = aw * ah + bw * bh - inter;
  return union > 0 ? inter / union : 0;
}

// The head, as the pose model places it; else the top centre of the box
// (tracking_loop._head_or_top).
export function aimOf(p) {
  if (p.head) return [p.head[0], p.head[1]];
  const [x, y, w] = p.box;
  return [x + w / 2, y];
}

const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

// One camera's window: the people in it, and the one being followed.
export class Follower {
  constructor() {
    this.people = [];
    this.size = [0, 0];
    this.state = 'idle';          // idle | following | searching | lost
    this.box = null;              // the followed person's last box
    this.aim = null;              // ... and their head
    this.picked = null;           // index into people, this round
    this.moving = [false, false]; // would the mount move: pan, tilt
    this.err = [0, 0];            // head minus target, pixels
    this.target = [0, 0];
    this.hold = HOLD_FRACTION;    // the hold box, a share of each side
    this.lostSince = null;
    this.lostFor = 0;
    this.switches = 0;            // times the followed person was found again
    this.picks = 0;               // people picked: a new one is a new person to follow
    this.note = '';               // why it was released, when not by this page's operator
    this.changedAt = null;        // when this window last showed something new
    this.frozen = false;          // nothing new for FROZEN_S
  }

  // ---- what the operator does ----------------------------------------------
  // Follow the person at (x, y) in this window's pixels: the smallest box
  // under the point (the one in front, usually), else the nearest head within
  // reach. False, and nothing changed, if nobody is there.
  pickAt(x, y) {
    const under = this.people.filter(p =>
      p.box[0] <= x && x <= p.box[0] + p.box[2] && p.box[1] <= y && y <= p.box[1] + p.box[3]);
    let chosen;
    if (under.length) {
      chosen = under.reduce((a, b) => (b.box[2] * b.box[3] < a.box[2] * a.box[3] ? b : a));
    } else {
      const reach = PICK_REACH * Math.max(1, this.size[0]);
      let best = Infinity;
      for (const p of this.people) {
        const [hx, hy] = aimOf(p);
        const d = Math.abs(hx - x) + Math.abs(hy - y);
        if (d <= reach && d < best) { best = d; chosen = p; }
      }
      if (!chosen) return false;
    }
    this._take(chosen);
    return true;
  }

  // Follow whoever's head is nearest where heads should sit.
  pickCentral() {
    if (!this.people.length) return false;
    let chosen = null, best = Infinity;
    for (const p of this.people) {
      const d = dist(aimOf(p), this.target);
      if (d < best) { best = d; chosen = p; }
    }
    this._take(chosen);
    return true;
  }

  release(why = '') {
    this.note = why;
    this.state = 'idle';
    this.box = this.aim = null;
    this.picked = null;
    this.moving = [false, false];
    this.err = [0, 0];
    this.lostSince = null;
    this.lostFor = 0;
  }

  _take(p) {
    this.picks += 1;
    this.note = '';
    this.state = 'following';
    this.box = p.box;
    this.aim = aimOf(p);
    this.picked = this.people.indexOf(p);
    this.lostSince = null;
    this.lostFor = 0;
    // A pick re-arms both axes: the PC tracker centres a new pick at once.
    this.moving = [true, true];
    this._judge();
  }

  // ---- each detection round ------------------------------------------------
  // same: this window's picture is exactly the last round's.
  update(people, w, h, headHeight, hold, now, same = false) {
    this.people = people.slice();
    this.size = [w, h];
    this.target = [w / 2, headHeight * h];
    this.hold = hold;
    this.picked = null;
    if (!same || this.changedAt === null) this.changedAt = now;
    this.frozen = now - this.changedAt >= FROZEN_S;
    if (this.state === 'idle' || this.state === 'lost') return;
    const match = this.frozen ? null : this._match();    // frozen: that is where they were
    if (match) {
      if (this.state === 'searching') this.switches += 1;
      this.state = 'following';
      this.picked = this.people.indexOf(match);
      this.box = match.box;
      this.aim = aimOf(match);
      this.lostSince = null;
      this.lostFor = 0;
      this._judge();
      return;
    }
    if (this.lostSince === null) this.lostSince = this.frozen ? this.changedAt : now;
    this.lostFor = now - this.lostSince;
    this.state = this.lostFor >= MAX_LOST_S ? 'lost' : 'searching';
    this.moving = [false, false];    // the PC tracker stops: nothing to aim at
  }

  // This round's detection of the person being followed: the box that overlaps
  // theirs most, if enough; else the nearest head within reach of where theirs
  // was.
  _match() {
    if (!this.box || !this.people.length) return null;
    let best = null, bestIou = -1;
    for (const p of this.people) {
      const v = iou(p.box, this.box);
      if (v > bestIou) { bestIou = v; best = p; }
    }
    if (bestIou >= IOU_REANCHOR) return best;
    const reach = REACQUIRE_WIDTHS * this.box[2];
    let near = null, nd = Infinity;
    for (const p of this.people) {
      const d = dist(aimOf(p), this.aim);
      if (d <= reach && d < nd) { nd = d; near = p; }
    }
    return near;
  }

  // Hold or move, each axis for itself (tracking_loop.TrackingLoop._drive):
  // pan against the width, tilt against the height.
  _judge() {
    const [w, h] = this.size, hold = this.hold;
    const ex = this.aim[0] - this.target[0], ey = this.aim[1] - this.target[1];
    this.err = [ex, ey];
    [[ex, w], [ey, h]].forEach(([e, size], i) => {
      if (hold <= ARRIVE_FRACTION) this.moving[i] = true;
      else if (!this.moving[i] && Math.abs(e) > hold * size) this.moving[i] = true;
      else if (this.moving[i] && Math.abs(e) <= ARRIVE_FRACTION * size) this.moving[i] = false;
    });
  }

  // ---- for the page --------------------------------------------------------
  snapshot() {
    return {
      state: this.state,
      people: this.people.map(p => ({ box: p.box.slice(), head: p.head ? p.head.slice() : null, from: p.from || '' })),
      picked: this.picked,
      box: this.box ? this.box.slice() : null,
      aim: this.aim ? this.aim.slice() : null,
      target: this.target.slice(),
      hold: this.hold,
      moving: this.moving.slice(),
      err: this.err.slice(),
      lost_for: Math.round(this.lostFor * 10) / 10,
      note: this.note,
      frozen: this.frozen,
    };
  }
}
