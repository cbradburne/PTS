/* The build graphic's chapters: what stands where, what moves when, and what is said.

   A chapter is a function that sets its stage once and gives back
     root       everything on the stage
     pose(t)    puts all of it where it is t seconds in (nothing is remembered from one
                picture to the next, so any moment can be drawn by itself)
     cam(t)     where it is looked at from
     labels     [from, to, where, text, second line, how far the text stands off]
     says       [from, text] for the line under the picture
     still      the moment that stands for the whole chapter in a single picture

   Places are in millimetres and come from the real parts: the cases are our own STEP files,
   in which the boards sit as they do here.                                               */
"use strict";
window.SCENES = (() => {
const { M, Thing, Lead, Shape, paint, curve, add, sub, mul, unit, mix, clamp, RAD } = B3D;
const B = BOARDS, { S, WIRE } = B;

/* ── time ────────────────────────────────────────────────────────────────────── */
const part = (t, a, b) => clamp((t - a) / (b - a));
const ease = k => k * k * k * (k * (k * 6 - 15) + 10);
const go = (t, a, b) => ease(part(t, a, b));
/* There between a and b, coming and going within e seconds. */
const during = (t, a, b, e = 0.35) => Math.min(part(t, a, a + e), 1 - part(t, b - e, b));
/* A value that is led from key to key and rests between equal ones. */
const keys = list => t => {
  let k = 0; while (k + 1 < list.length && t >= list[k + 1][0]) k++;
  return k + 1 < list.length ? mix(list[k][1], list[k + 1][1], go(t, list[k][0], list[k + 1][0])) : list[k][1];
};
/* The camera glides through its keys without stopping: [time, at, yaw, pitch, distance]. */
function glide(list, fov = 24) {
  const row = list.map(([t, at, yaw, pitch, dist]) => [t, ...at, yaw, pitch, Math.log(dist)]), n = row.length, slope = row.map((r, k) => r.map((v, c) => {
    if (k === 0 || k === n - 1 || !c) return 0;
    const a = (v - row[k - 1][c]) / (r[0] - row[k - 1][0]), b = (row[k + 1][c] - v) / (row[k + 1][0] - r[0]);
    return a * b <= 0 ? 0 : 2 * a * b / (a + b);
  }));
  return t => {
    let k = 0; while (k + 2 < n && t >= row[k + 1][0]) k++;
    const a = row[k], b = row[Math.min(k + 1, n - 1)], d = b[0] - a[0] || 1, x = clamp((t - a[0]) / d), v = a.map((p, c) => c ?
      (2 * x ** 3 - 3 * x * x + 1) * p + (x ** 3 - 2 * x * x + x) * d * slope[k][c] + (3 * x * x - 2 * x ** 3) * b[c] + (x ** 3 - x * x) * d * slope[Math.min(k + 1, n - 1)][c] : 0);
    const at = [v[1], v[2], v[3]], yaw = v[4] * RAD, pitch = v[5] * RAD, dist = Math.exp(v[6]);
    return { at, dist, fov, yaw: v[4], pitch: v[5], eye: add(at, [dist * Math.cos(pitch) * Math.sin(yaw), -dist * Math.cos(pitch) * Math.cos(yaw), dist * Math.sin(pitch)]) };
  };
}

/* ── things ──────────────────────────────────────────────────────────────────── */
const thing = (shape, p = [0, 0, 0], t = [0, 0, 0], o) => new Thing(shape, { p, t, ...o });
const put = (x, p, t) => { x.p = p; if (t) x.t = t; return x; };
/* Which way a plug must be turned for its lead to leave along an axis. */
const OUT = { up: [0, 0, 0], down: [180, 0, 0], left: [90, 0, -90], right: [90, 0, 90], front: [90, 0, 0], back: [90, 0, 180] };
const AXIS = { up: [0, 0, 1], down: [0, 0, -1], left: [-1, 0, 0], right: [1, 0, 0], front: [0, -1, 0], back: [0, 1, 0] };
/* Comes along its axis from far off, and ends at p. */
const plugIn = (x, p, way, k, far = 40) => { x.p = add(p, mul(AXIS[way], far * (1 - k))); x.t = OUT[way]; x.a = clamp(k * 6); };

/* A lead between two ends; each is [thing, point in it, direction in it, how stiffly it leaves]. */
const tie = (lead, a, b, n = 44) => {
  const end = ([x, p, d, s]) => [x.where(p), mul(unit(M.dir(x.w, d)), s)];
  const [pa, da] = end(a), [pb, db] = end(b);
  lead.lay(curve(pa, da, pb, db, n));
};
/* A lead laid through points, leaving and arriving along the given directions. */
function through(points, n = 14) {
  const out = [];
  for (let k = 0; k + 1 < points.length; k++) {
    const p0 = points[Math.max(0, k - 1)], p1 = points[k], p2 = points[k + 1], p3 = points[Math.min(points.length - 1, k + 2)];
    for (let j = 0; j < n; j++) { const x = j / n; out.push([0, 1, 2].map(i => 0.5 * (2 * p1[i] + (p2[i] - p0[i]) * x + (2 * p0[i] - 5 * p1[i] + 4 * p2[i] - p3[i]) * x * x + (3 * p1[i] - p0[i] - 3 * p2[i] + p3[i]) * x ** 3))); }
  }
  out.push(points[points.length - 1]);
  return out;
}

const COAX = paint("#26282c", 0.5), CABLE = paint("#1d1f23", 0.62), NET = paint("#24508f", 0.5);

/* A case from cases.js, to be looked through: shaded softly round its curves, and with its edges drawn. */
function caseOf(name, tint = [0.42, 0.66, 0.95]) {
  const c = window.CASES[name], raw = b => { const s = atob(b), u = new Uint8Array(s.length); for (let k = 0; k < s.length; k++) u[k] = s.charCodeAt(k); return new Uint16Array(u.buffer); };
  if (!c.shape) {
    const v = raw(c.v), t = raw(c.t), P = [], F = [], of = [], sides = new Map(), lines = [], s = new Shape().use(paint("#9fb4cc"));
    for (let k = 0; k < v.length; k += 3) { P.push([0, 1, 2].map(i => c.lo[i] + v[k + i] * c.step)); of.push([]); }
    for (let k = 0; k < t.length; k += 3) {
      const f = [t[k], t[k + 1], t[k + 2]], n = B3D.cross(sub(P[f[1]], P[f[0]]), sub(P[f[2]], P[f[0]]));
      f.forEach((a, j) => { of[a].push(F.length); const b = f[(j + 1) % 3], key = a < b ? a * 65536 + b : b * 65536 + a; if (!sides.has(key)) sides.set(key, []); sides.get(key).push(F.length); });
      F.push({ f, n, u: unit(n) });
    }
    for (const { f, u } of F) s.i.push(...f.map(a => { let n = [0, 0, 0]; for (const k of of[a]) if (B3D.dot(F[k].u, u) > 0.8) n = add(n, F[k].n); return s.v(P[a], unit(n)); }));
    for (const [key, on] of sides) if (on.length !== 2 || B3D.dot(F[on[0]].u, F[on[1]].u) < 0.86) lines.push(...P[Math.floor(key / 65536)], ...P[key % 65536]);
    s.lines = new Float32Array(lines); c.shape = s;
  }
  return new Thing(c.shape, { ghost: true, tint, a: 0 });
}

/* ── chapter: the wired hub ──────────────────────────────────────────────────── */
function wired() {
  const hub = put(B.eth(), [22, -5, 3.6], [0, 0, 180]), shell = caseOf("console"), root = new Thing(null).add(hub, shell);
  const ufl = thing(B.plugUfl()), sma = thing(B.sma()), nut = thing(B.nut()), whip = thing(B.whip()), coax = new Lead(0.68, COAX);
  const rj = thing(B.plugRJ()), rjOut = thing(B.panelRJ()), rjLead = new Lead(2.6, NET), c = thing(B.plugC()), cOut = thing(B.panelC()), cLead = new Lead(1.9, CABLE);
  root.add(ufl, sma, nut, whip, coax, rj, rjOut, rjLead, c, cOut, cLead);
  const hole = [63, 52.77, 57.4], flat = [-32.14, 1.62, 0];
  const turn = keys([[0, [0, 180]], [8.4, [0, 180]], [9.2, [2.6, 180]], [10.1, [2.6, 90]], [10.9, [0, 90]]]);
  return {
    root, seconds: 31, still: 29.6, table: -3,
    pose(t) {
      const [lift, angle] = turn(t); put(hub.resistor, add(flat, [0, 0, lift]), [0, 0, angle]); hub.resistor.glow = 0.9 * during(t, 6.6, 11.6);
      shell.a = go(t, 14.2, 16.2);
      const on = go(t, 12.2, 13.9); ufl.p = mix([57, -22, 26], [54.5, -11.42, 4.9], on); ufl.t = [mix(-25, 0, on), 0, mix(60, 20, on)]; ufl.a = part(t, 12.1, 12.5);
      const up = go(t, 16, 18.2); sma.p = mix([104, -24, 1.6], hole, up); sma.t = [0, mix(90, 0, go(t, 16, 17.6)), 0]; sma.a = coax.a = ufl.a;
      nut.a = part(t, 17.9, 18.3); nut.p = [63, 52.77, mix(84, 60.7, go(t, 17.9, 19))]; nut.t = [0, 0, 720 * go(t, 17.9, 19.2)];
      whip.a = part(t, 18.6, 19); whip.p = [63, 52.77, mix(112, 69.2, go(t, 18.6, 20.2))]; whip.t = [0, 0, -900 * go(t, 19, 20.4)];
      const r = go(t, 20.6, 22.4), u = go(t, 23.4, 25.2);
      plugIn(rj, [-15.2, -5, 9.05], "left", r, 30); rjOut.p = [-53, mix(20, 57.4, r), 11]; rjOut.t = OUT.back; rjOut.a = rjLead.a = rj.a;
      plugIn(c, [-15.25, -5, 0.32], "left", u, 30); cOut.p = [-53, mix(20, 57.4, u), 29.2]; cOut.t = OUT.back; cOut.a = cLead.a = c.a;
      root.place();
      const s = sma.where([0, 0, -7]);
      coax.lay(through([ufl.where([3.4, 0, 0]), ufl.where([9, 0, 0.5]), mix([74, -30, 6], [72, -2, 8], up), mix([88, -36, -1.5], [70, 24, 10], up), mix([96, -30, 0.5], [60, 46, 28], up), sma.where([0, 0, -13]), s]));
      tie(rjLead, [rj, [0, 0, 18], [0, 0, 1], 42], [rjOut, [0, 0, -16], [0, 0, -1], 26]);
      tie(cLead, [c, [0, 0, 23], [0, 0, 1], 52], [cOut, [0, 0, -15], [0, 0, -1], 30]);
    },
    cam: glide([[0, [20, -4, 4], -34, 34, 205], [3.8, [20, -4, 4], -18, 38, 195], [6.6, [54.6, -7.4, 4], 16, 52, 33], [11.4, [54.6, -7.4, 4], 30, 50, 31], [13.8, [52, -10, 6], 34, 44, 78], [16.4, [14, 6, 40], 32, 22, 430],
      [20.4, [6, 8, 64], 22, 17, 520], [22.6, [-22, 14, 20], -14, 34, 300], [25.4, [-26, 16, 20], -24, 32, 290], [28.6, [-6, 20, 52], -152, 18, 450], [31, [-6, 20, 52], -160, 18, 450]]),
    labels: [
      [0.8, 4.6, [hub, [-6, 0, 3]], "ESP32-S3-ETH", "the board inside the wired hub", -190, -190], [1.3, 4.6, [hub, [34, 0, 12]], "Network", "", -150, -60], [1.7, 4.6, [hub, [35, 0, -3]], "USB-C", "underneath", -170, 110],
      [6.9, 11.4, [hub, [-35.3, 0, 1]], "Built-in antenna", "", 210, 120], [7.2, 11.4, [hub, [-32.5, 6.42, 1.3]], "Antenna socket", "for the real antenna", -260, 130], [7.6, 11.4, [hub.resistor, [0.5, 0, 0.3]], "This tiny link picks one", "a 0 Ω resistor: move it to the socket's pad", -330, -150],
      [12.6, 16, [ufl, [0, 0, 0.5]], "Antenna lead", "press the plug on, square, until it clicks", 200, -150], [18.9, 21.4, [whip, [0, 0, 34]], "Antenna", "through the hole in the top", 170, -40],
      [21.4, 24, [rj, [0, 0, 6]], "Network lead", "to the socket in the back wall", 60, -230], [24.2, 26.6, [c, [0, 0, 8]], "USB-C lead", "power and flashing", 130, 190],
      [28, 31, [rjOut, [0, 0, 0]], "Network", "", 190, 60], [28.2, 31, [cOut, [0, 0, 0]], "USB-C", "power, and flashing later on", 200, -90], [28.4, 31, [whip, [0, 0, 24]], "Antenna", "", 130, -60]],
    says: [[0, "The wired hub is one board too: a Waveshare ESP32-S3-ETH."],
      [5, "It comes set to its built-in antenna. Unsolder this tiny resistor, turn it a quarter, and solder it to the socket's pad."],
      [11.6, "Now the antenna socket is live. Press the lead on, square to the board."],
      [16, "The other end goes through the console's top, and the antenna screws on."],
      [20.5, "Two panel leads bring the network and the USB-C socket to the back wall, so the board can stay in."],
      [26.6, "From behind: network, USB-C for power and for flashing, and the antenna."]],
  };
}

/* ── chapter: the display on the wired hub ───────────────────────────────────── */
function display(art) {
  const hub = put(B.eth(), [22, -5, 3.6], [0, 0, 180]), lcd = B.p4(art.hub), shell = caseOf("console"), root = new Thing(null).add(hub, lcd, shell);
  hub.resistor.t = [0, 0, 90];
  /* the display's place: glass up against the console's frame, on its four posts */
  const open = { p: [1.8, 96, 4.6], t: [0, 0, 0] }, home = { p: [1.8, 3.81, 29.8], t: [-25, 180, 0] };
  /* the display's own leads: 12 pins, of which three are used, and 4 pins, of which two */
  const sig = thing(B.plugJST(12, 2, 6.4, 4.2)), pow = thing(B.plugJST(4, 2, 6.4, 4.2)); lcd.add(sig, pow);
  const wires = [["yellow", 7, "IO44"], ["green", 6, "IO43"], ["black", 5, "GND", 17]].map(([col, k, name, n]) => ({ lead: new Lead(0.62, WIRE[col]), from: [B.ethPin(n === undefined ? B.ETH_A.indexOf(name) : n), -8.89, 0], x: 11 - 2 * (12 - k) + 0, k, name }));
  /* counted from the left: BAT 1, GND 2, 3V3 3, VO4 4, GND 5, IO46 6, IO47 7 */
  wires.forEach(w => { w.x = 2 * (w.k - 6.5); });
  const power = [["red", 3, "VBUS", 0], ["black", 2, "GND", 2]].map(([col, k, name, n]) => ({ lead: new Lead(0.8, WIRE[col]), from: [B.ethPin(n), -8.89, 0], x: 2 * (k - 1.5), name }));
  root.add(...wires.map(w => w.lead), ...power.map(w => w.lead));
  const pad = thing(B.plugA()), padLead = new Lead(2.1, CABLE); lcd.add(pad); root.add(padLead);
  const ufl = thing(B.plugUfl(), [54.5, -11.42, 4.9], [0, 0, 20]), sma = thing(B.sma(), [63, 52.77, 57.4]), nut = thing(B.nut(), [63, 52.77, 60.7]), whip = thing(B.whip(), [63, 52.77, 69.2]), coax = new Lead(0.68, COAX);
  const rj = thing(B.plugRJ(), [-15.2, -5, 9.05], OUT.left), rjOut = thing(B.panelRJ(), [-53, 57.4, 11], OUT.back), rjLead = new Lead(2.6, NET), c = thing(B.plugC(), [-15.25, -5, 0.32], OUT.left), cOut = thing(B.panelC(), [-53, 57.4, 29.2], OUT.back), cLead = new Lead(1.9, CABLE);
  const rest = [ufl, sma, nut, whip, coax, rj, rjOut, rjLead, c, cOut, cLead]; root.add(...rest);
  const at = (w, d = 0.4) => w.from.map((v, i) => i === 2 ? d : v);
  return {
    root, seconds: 35, still: 33, table: -3,
    pose(t) {
      const lift = go(t, 24.6, 27.2), down = go(t, 26.4, 29.2);
      put(lcd, mix(mix(open.p, [1.8, 60, 120], lift), home.p, down), mix(open.t, home.t, go(t, 25, 28.4)));
      shell.a = go(t, 23.6, 25.4); for (const x of rest) x.a = go(t, 23.8, 25.2);
      whip.a = part(t, 28.9, 29.3); whip.p = [63, 52.77, mix(118, 69.2, go(t, 28.9, 30.5))]; whip.t = [0, 0, -900 * go(t, 29.3, 30.7)];       // last: the display comes in past its place
      const s = go(t, 4.6, 6.2), p = go(t, 15.4, 17), u = go(t, 20.6, 22.2);
      sig.p = [39.1, -44.3, 4.6 + 26 * (1 - s)]; sig.a = part(t, 4.6, 5); pow.p = [-78.3, -30.7, 4.6 + 26 * (1 - p)]; pow.t = [0, 0, -90]; pow.a = part(t, 15.4, 15.8);
      pad.p = [82.2 + 34 * (1 - u), -1.27, 3]; pad.t = [90, 0, 90]; pad.a = part(t, 20.6, 21); padLead.a = pad.a;
      root.place();
      const lay = (w, plug, k, far) => {
        w.lead.a = part(k, 0.02, 0.1);
        const a = plug.where([w.x, 0, 2]), da = mul(unit(M.dir(plug.w, [0, 0, 1])), mix(16, 24, lift));
        const end = hub.where(at(w)), b = mix(add(a, far), end, ease(k)), db = mul([0, 0, 1], mix(10, 16, k));
        w.lead.lay(curve(a, da, b, db, 46)); w.lead.glow = 0;
      };
      wires.forEach((w, k) => lay(w, sig, part(t, 6.6 + 2.2 * k, 8.4 + 2.2 * k), [-3, -20, 6]));
      power.forEach((w, k) => lay(w, pow, part(t, 17.2 + 1.5 * k, 18.8 + 1.5 * k), [26, -12, 4]));
      const e = pad.where([0, 0, 23]), d = M.dir(pad.w, [0, 0, 1]), side = lift > 0.5 ? -1 : 1;
      padLead.lay(curve(e, mul(unit(d), 60), add(e, mix([120, -70, -6], [-120, -80, -30], ease(clamp(lift * 1.6 - 0.3)))), mix([-40, 20, 0], [40, 30, 0], lift), 40));
      coax.lay(through([ufl.where([3.4, 0, 0]), ufl.where([9, 0, 0.5]), [72, -2, 8], [70, 24, 10], [60, 46, 28], sma.where([0, 0, -13]), sma.where([0, 0, -7])]));
      tie(rjLead, [rj, [0, 0, 18], [0, 0, 1], 42], [rjOut, [0, 0, -16], [0, 0, -1], 26]); tie(cLead, [c, [0, 0, 23], [0, 0, 1], 52], [cOut, [0, 0, -15], [0, 0, -1], 30]);
    },
    cam: glide([[0, [4, 62, 0], -22, 46, 430], [4, [8, 62, 0], -8, 52, 420], [6.6, [42, 30, 3], 10, 46, 190], [13.4, [44, 26, 3], 26, 46, 180], [16.4, [-34, 42, 3], 16, 52, 265], [20, [-30, 34, 3], 24, 56, 240], [22.8, [64, 78, 3], 32, 42, 330], [25.6, [4, 30, 50], 8, 30, 600], [30.4, [2, 6, 40], -26, 30, 500], [35, [2, 6, 40], -12, 34, 480]]),
    labels: [
      [0.8, 4.4, [lcd, [-10, 30, 2]], "ESP32-P4 7-inch display", "seen from behind", -160, -150], [1.2, 4.4, [hub, [0, 0, 4]], "The wired hub", "", 130, 160],
      [5, 8.6, [sig, [-6, 0, 2]], "P1", "the 12-pin lead from the display's box", -130, -190],
      [7.4, 9, [sig, [wires[0].x, 0, 2]], "IO47", "", 200, -120], [8, 10.6, [hub, at(wires[0])], "IO44", "display talks, hub listens", 210, 60],
      [9.6, 11.2, [sig, [wires[1].x, 0, 2]], "IO46", "", 200, -120], [10.2, 12.8, [hub, at(wires[1])], "IO43", "hub talks, display listens", 210, 60],
      [11.8, 13.4, [sig, [wires[2].x, 0, 2]], "GND", "", -200, -120], [12.4, 15, [hub, at(wires[2])], "GND", "", -190, 80],
      [15.9, 20.2, [pow, [0, 0, 2]], "RS485 socket", "only its 5V and GND pins are used", 60, -190], [18.2, 20.9, [hub, at(power[0])], "VBUS", "never VSYS, right beside it", -60, 190], [19.6, 20.9, [hub, at(power[1])], "GND", "", 170, 40],
      [21.6, 24.4, [pad, [0, 0, 8]], "Game controller", "its USB lead, in the USB-A socket", -60, 170],
      [30.6, 35, [shell, [84, -30, 12]], "The finished console", "", 110, 90]],
    says: [[0, "Five wires join the display to the wired hub. Both are shown from behind."],
      [4.4, "Three wires of the 12-pin lead from its box. Go by the printed names: the colours vary."],
      [9.6, "The two data wires cross over: IO47 to IO44, IO46 to IO43. Then ground to ground."],
      [15.2, "Power from the hub: 5V to VBUS, GND to GND. Unplug it while a computer is on the display."],
      [20.5, "A game controller plugs into the display's USB-A socket."], [23.8, "Turned over, the display sits in the console with the hub's board behind it."], [30, "One USB-C lead at the back runs all of it."]],
  };
}

/* ── chapter: the simple hub ─────────────────────────────────────────────────── */
function simple() {
  const hub = B.xiao(), low = caseOf("xiao"), lid = caseOf("xiaoLid"), root = new Thing(null).add(hub, low, lid);
  const ufl = thing(B.plugUfl()), sma = thing(B.sma()), nut = thing(B.nut()), whip = thing(B.whip()), coax = new Lead(0.68, COAX), c = thing(B.plugC()), cLead = new Lead(1.9, CABLE);
  root.add(ufl, sma, nut, whip, coax, c, cLead);
  return {
    root, seconds: 18, still: 16.6, table: -2,
    pose(t) {
      const rise = go(t, 7.2, 8.6); put(hub, [0, -0.3, mix(-0.8, 1.75, rise)], [0, 0, 180]);
      low.a = go(t, 7, 8.6); lid.a = go(t, 11, 12.2); lid.p = [0, 0, 26 * (1 - go(t, 11, 12.6))];
      const on = go(t, 3.8, 5.6), z = hub.p[2]; ufl.p = mix([16, 24, 22], [4.9, 8.7, z + 1.25], on); ufl.t = [mix(-25, 0, on), 0, mix(20, 70, on)]; ufl.a = part(t, 3.8, 4.2);
      const up = go(t, 7.8, 9.6); sma.p = mix([40, 58, -0.4], [0, 34.3, 4.61], up); sma.t = [mix(-90, -90, up), 0, mix(-40, 0, up)]; sma.a = coax.a = ufl.a;
      nut.a = part(t, 9.2, 9.6); nut.p = [0, mix(56, 37.5, go(t, 9.2, 10.2)), 4.61]; nut.t = [-90, 0, 0];
      whip.a = part(t, 9.8, 10.2); whip.p = [0, mix(84, 45.8, go(t, 9.8, 11.2)), 4.61]; whip.t = [-90, 0, 0];
      const u = go(t, 12.8, 14.4); plugIn(c, [0, -12.55, mix(0.85, 3.4, rise)], "front", u, 34); cLead.a = c.a;
      root.place();
      tie(coax, [ufl, [3.4, 0, 0], [1, 0, 0.12], mix(16, 15, up)], [sma, [0, 0, -7], [0, 0, -1], mix(16, 9, up)]);
      const e = c.where([0, 0, 24]); cLead.lay(curve(e, [0, -34, 0], add(e, [58, -70, -3.4]), [-34, 12, 0], 40));
    },
    cam: glide([[0, [0, 0, 1], 152, 44, 76], [3.6, [0, 1, 1], 166, 47, 72], [6, [4, 7, 2], 150, 44, 62], [8.6, [2, 18, 3], 112, 36, 150], [11.4, [2, 34, 4], 62, 32, 250], [14.4, [3, 12, 3], -14, 30, 195], [18, [2, 18, 4], -34, 30, 230]]),
    labels: [[0.8, 3.9, [hub, [-3.4, -4.6, 2.4]], "XIAO ESP32S3", "the whole hub is this one board", 330, 60], [1.3, 3.9, [hub, [0, 11, 3.2]], "USB-C", "", -210, -60],
      [4.8, 7.2, [ufl, [0, 0, 0.5]], "Antenna socket", "nothing to solder on this one", -190, 120], [10.4, 12.8, [whip, [0, 0, 40]], "Antenna", "same lead as on the wired hub", 120, 130],
      [13.8, 18, [c, [0, 0, 10]], "A computer or a USB-C charger", "", 150, 110]],
    says: [[0, "The simple hub is one thumb-sized board, a Seeed XIAO ESP32S3."], [3.6, "Press on the antenna lead: this board has no other antenna."],
      [7, "The board sits in its case, with the antenna at the back."], [12.4, "One USB-C lead powers it. Phones and tablets then join the hub's own Wi-Fi."]],
  };
}

/* ── chapter: a satellite ────────────────────────────────────────────────────── */
function satellite() {
  const board = B.eth(), poe = B.poe(), hook = caseOf("sat"), lid = caseOf("satLid"), root = new Thing(null).add(board, hook, lid); board.add(poe);
  const ufl = thing(B.plugUfl()), sma = thing(B.sma()), nut = thing(B.nut()), whip = thing(B.whip()), coax = new Lead(0.68, COAX); board.add(ufl);
  const net = thing(B.plugRJ()), netLead = new Lead(2.8, NET), usb = thing(B.plugC()), usbLead = new Lead(1.9, CABLE); board.add(net, usb);
  const pipe = thing(new Shape().use(paint("#8d9399", 0.34, 1)).rod([0, 0, -190], 16.6, 380, { seg: 48 }), [0, 0, 0], [90, 0, 0]);
  root.add(sma, nut, whip, coax, netLead, usbLead, pipe);
  const c = [13, 12.5, 62], inCase = (x, y, z) => [c[0] + x, c[1] - z, c[2] + y];                  // the case hangs upright: its length is up
  hook.t = lid.t = [90, 0, 0]; hook.p = lid.p = c;
  return {
    root, seconds: 27, still: 26.4, table: -2,
    pose(t) {
      const up = go(t, 10.4, 12.8), home = inCase(-10.4, 38.7, 12.5);
      put(board, mix(mix([0, 0, 3], [0, 0, 70], go(t, 10.2, 11.6)), home, go(t, 11, 12.8)), [0, 90 * up, 180]);
      board.resistor.t = [0, 0, 90];
      poe.p = [2.1, 0, 12.6 + 34 * (1 - go(t, 4, 6))]; poe.a = part(t, 4, 4.5);
      const on = go(t, 7.4, 9); ufl.p = mix([-38, 20, 22], [-32.5, 6.42, 1.3], on); ufl.t = [0, 0, mix(150, 178, on)]; ufl.a = coax.a = part(t, 7.4, 7.8);
      hook.a = go(t, 12.2, 13.8); lid.a = go(t, 14.2, 15.4); lid.p = add(c, [0, 30 * (1 - go(t, 14.2, 15.6)), 0]);
      const s = go(t, 10.6, 13), hole = inCase(-17, 118.3, 12.5); sma.p = mix([78, -26, 0.4], hole, s); sma.t = [0, mix(90, 0, s), mix(-20, 0, s)]; sma.a = ufl.a;
      nut.a = part(t, 13, 13.4); nut.p = add(hole, [0, 0, mix(26, 1.8, go(t, 13, 14))]);
      whip.a = part(t, 13.6, 14); whip.p = add(hole, [0, 0, mix(54, 10.2, go(t, 13.6, 15))]); whip.t = [0, 0, -900 * go(t, 13.9, 15.2)];
      const n = go(t, 16.4, 18), u = go(t, 21.2, 22.8);
      net.p = [37.2 + 34 * (1 - n), 0, 5.45]; net.t = OUT.right; net.a = netLead.a = part(t, 16.4, 16.8);
      usb.p = [37.25 + 46 * (1 - u), 0, -3.28]; usb.t = OUT.right; usb.a = usbLead.a = clamp(u * 5);
      pipe.a = go(t, 15.4, 16.6); pipe.p = inCase(17.2, 79, 12.5);
      root.place();
      const a = ufl.where([3.4, 0, 0]), away = M.dir(ufl.w, [1, 0, 0]);
      coax.lay(curve(a, mul(unit(away), mix(20, 26, s)), sma.where([0, 0, -7]), mul(unit(M.dir(sma.w, [0, 0, -1])), mix(24, 22, s)), 44));
      const e = net.where([0, 0, 19]); netLead.lay(curve(e, [0, 0, -46], [e[0] - 130, e[1] - 60, 1], [60, 20, 0], 44));
      const f = usb.where([0, 0, 24]); usbLead.lay(curve(f, [0, 0, -34], [f[0] + 130, f[1] + 10, 0], [-50, 0, 0], 44));
    },
    cam: glide([[0, [0, 0, 5], 30, 38, 200], [3.8, [0, 0, 6], 14, 40, 190], [6.4, [2, 0, 8], -8, 38, 185], [9, [20, -2, 6], 20, 38, 200], [11.6, [14, 0, 64], 4, 18, 440], [15, [14, 0, 128], -24, 11, 680], [18.4, [0, 0, 70], -30, 9, 420], [20.6, [0, 0, 52], -26, 5, 280], [24, [4, 0, 52], -14, 5, 270], [27, [14, 0, 122], -28, 10, 660]]),
    labels: [[0.8, 4, [board, [-8, 0, 2]], "The same board as the wired hub", "move its antenna resistor too", 60, -230],
      [5, 7.6, [poe, [-6, 0, 0.4]], "PoE module", "pushes onto the six pins", 150, -170], [8.2, 10.4, [ufl, [0, 0, 0.5]], "Antenna lead", "", 130, -150],
      [14.4, 16.4, [whip, [0, 0, 30]], "Antenna", "", 130, -20], [17.6, 21, [net, [0, 0, 10]], "One network cable", "data and power, from a PoE switch", -170, 40],
      [22.4, 25, [usb, [0, 0, 10]], "No PoE? Power it here", "USB-C charger, and the network cable stays", 150, 60], [25.4, 27, [hook, [6, 110, 12]], "Hangs near the mounts it serves", "", 190, -90]],
    says: [[0, "A satellite serves the mounts that are too far from the hub."],
      [4, "With the PoE module, the network cable brings the power too."], [7.2, "The antenna lead goes on as before."],
      [10.4, "The board slides upright into its hook, sockets down, antenna on top."], [16.2, "Then it is one cable: the network, from a switch with PoE."], [20.8, "Without PoE, a USB-C charger goes in beside the network cable."], [25, "Hang it near those mounts."]],
  };
}

/* ── chapter: a mount's circuit board ────────────────────────────────────────── */
function mount(art) {
  const pcb = B.mountBoard(art.pcb), rig = new Thing(null), root = new Thing(null).add(rig), teensy = B.teensy(); rig.add(pcb, teensy); teensy.add(teensy.legs);
  const ORDER = ["pan", "tilt", "slide", "zoom"], drivers = ORDER.map(() => B.driver()); rig.add(...drivers);
  /* the four motors, each with its own lead of four wires */
  const MOTOR = { pan: [42.3, 40, 0, [100, 92]], tilt: [42.3, 40, 0, [162, 38]], slide: [42.3, 60, 0, [160, -34]], zoom: [36, 21, 1, [98, -92]] };
  const motors = ORDER.map(k => thing(B.motor(MOTOR[k][0], MOTOR[k][1], MOTOR[k][2], 18), [0, 0, 0], [0, 0, -90])), plugs = ORDER.map(() => thing(B.plugJST(4, 2.54, 7.5, 4.6)));
  const COILS = ["black", "green", "blue", "red"], cores = ORDER.map(() => COILS.map(c => new Lead(0.62, WIRE[c], { seg: 8 })));
  rig.add(...plugs); root.add(...motors, ...cores.flat());
  /* the round screen, from behind */
  const face = B.amoled(art.mount), comms = thing(B.plugJST(4, 2.54, 7.5, 4.6)), four = [["red", "VBUS"], ["black", "GND"], ["yellow", "RXD"], ["green", "TXD"]].map(([c, n]) => ({ lead: new Lead(0.66, WIRE[c]), n }));
  rig.add(comms); root.add(face, ...four.map(w => w.lead));
  /* its antenna: the resistor that chooses it, the lead, and the hole for it in the mount's edge, as far out from the pan axis as is said */
  const ufl = thing(B.plugUfl()), coax = new Lead(0.68, COAX), sma = thing(B.sma()), nut = thing(B.nut()), whip = thing(B.whipBent()); face.add(ufl); root.add(coax, sma, nut, whip);
  const turn = keys([[0, [0, 180]], [38.8, [0, 180]], [39.6, [1.6, 180]], [40.5, [1.6, 270]], [41.3, [0, 270]]]), edge = out => [2.65 + out * Math.SQRT1_2, -0.15 - out * Math.SQRT1_2, 53.4];
  /* power, and what hangs on it */
  const fan = thing(B.fan()), fanPlug = thing(B.plugJST(2, 2.5, 7.5, 4.6)), fanWires = ["red", "black"].map(c => new Lead(0.6, WIRE[c])), inWires = ["red", "black"].map(c => new Lead(1.15, WIRE[c]));
  const camPlug = thing(B.plugJST(3, 2.5, 7.5, 4.6)), camLead = new Lead(1.9, CABLE), sdiPlug = thing(B.plugJST(2, 2.5, 7.5, 4.6)), sdiLead = new Lead(1.7, CABLE);
  rig.add(fanPlug, camPlug, sdiPlug); root.add(fan, ...fanWires, ...inWires, camLead, sdiLead);
  const usb = thing(B.plugMicro()), usbLead = new Lead(1.8, CABLE); teensy.add(usb); root.add(usbLead);
  const body = ["mBase", "mLower", "mYoke", "mSideA", "mSideB", "mCover", "mFan", "mCup", "mCam"].map(n => caseOf(n)); body.forEach(b => { b.t = [90, 0, 90]; b.p = [2.65, -0.15, -4]; }); root.add(...body);
  const drop = (x, t, a, d = 1.1, far = 34) => { x.p = [0, 0, far * (1 - go(t, a, a + d))]; x.a = part(t, a, a + 0.3); };
  return {
    root, seconds: 84, still: 61.8, table: -4,
    pose(t) {
      const into = go(t, 64.4, 67.4), gone = 1 - go(t, 63, 64.4);
      rig.p = [0, 0, 30.6 * into];
      drop(pcb.low, t, 4.6); drop(pcb.reg, t, 7.4); drop(pcb.strips, t, 7.9); drop(pcb.jacks, t, 8.5);
      const show = go(t, 11, 12.6), sit = go(t, 17.2, 19); teensy.a = part(t, 11, 11.4);
      teensy.p = [pcb.at.teensy[0], pcb.at.teensy[1], mix(mix(90, 46, show), 12.6, sit)]; teensy.t = [0, 0, 0];
      const plug = go(t, 12.9, 14) * (1 - go(t, 15.9, 16.9)); usb.p = [0, 31.2 + 34 * (1 - plug), 1.3]; usb.t = OUT.back; usb.a = usbLead.a = clamp(plug * 6);
      drivers.forEach((d, k) => { const a = 20.6 + 0.55 * k, i = go(t, a, a + 1.2), q = pcb.at.driver(ORDER[k]); d.p = [q[0], q[1], q[2] + 40 * (1 - i)]; d.t = [0, 0, -90]; d.a = part(t, a, a + 0.3); });
      /* A plug comes in level with its own socket, from beside the board, and then goes down: from
         above it would pass in front of the socket behind, and seem to belong there. */
      const side = (q, a, b, way) => [q[0] + way * 30 * (1 - go(t, a, mix(a, b, 0.72))), q[1], 7 + 9 * (1 - go(t, mix(a, b, 0.6), b))];
      ORDER.forEach((name, k) => {
        const [, l, , [x, y]] = MOTOR[name], a = Math.min(part(t, 25.2 + 1.5 * k, 25.8 + 1.5 * k), gone), j = pcb.at.jack(name);
        motors[k].p = [x, y, -4 + l]; motors[k].a = plugs[k].a = a; plugs[k].p = side(j, 26 + 1.5 * k, 27.5 + 1.5 * k, 1); plugs[k].t = [0, 0, 90]; cores[k].forEach(c => { c.a = a; });
      });
      const sa = Math.min(part(t, 32.4, 33), 1), cj = pcb.at.jack("comms"), home = [114.65, 0, 104.3];
      face.p = mix([-100, -36, 3.65], home, into); face.p = add(face.p, [0, 0, 90 * Math.sin(Math.PI * into) * 0.5]); face.t = [180 * into, 0, mix(90, -90, into)]; face.a = sa;
      const [lift, angle] = turn(t); put(face.resistor, add(face.flat, [0, 0, lift]), [0, 0, angle]); face.resistor.glow = 0.9 * during(t, 37, 42);
      const on = go(t, 43.2, 45), far = go(t, 65, 67.8); ufl.p = mix([-16, -24, 15], add(face.at.ufl, [0, 0, 0.3]), on); ufl.t = [0, mix(25, 0, on), mix(200, 45, into)]; ufl.a = coax.a = sma.a = part(t, 43.1, 43.5);
      sma.p = mix([-52, -78, 0.6], edge(mix(71, 84.8, go(t, 74, 75.2))), far); sma.t = [90, 0, mix(100, 45, far)]; whip.t = [90, 0, 45];
      nut.a = part(t, 75.4, 75.8); nut.p = edge(mix(118, 87, go(t, 75.4, 76.5))); nut.t = [90, -720 * go(t, 75.4, 76.7), 45];
      whip.a = part(t, 76.6, 77); whip.p = edge(mix(135, 95.5, go(t, 76.6, 78.2)));
      comms.p = side(cj, 47, 48.6, -1); comms.a = Math.min(part(t, 47, 47.4), gone);
      const p12 = go(t, 54.6, 56);
      const at = k => pcb.at.jack(k), set = (x, k, a, b) => { x.p = side(at(k), a, b, -1); x.t = [0, 0, 180]; x.a = Math.min(part(t, a, a + 0.4), gone); };
      set(camPlug, "out12", 56.4, 57.9); set(fanPlug, "fan", 58, 59.5); set(sdiPlug, "out5", 59.6, 60.9);
      fan.a = part(t, 57.5, 58.1); fan.p = mix([-118, 62, 8.5], [0, 0, 69.5], into); fan.p = add(fan.p, [0, 0, 110 * Math.sin(Math.PI * into) * 0.6]);
      body.forEach(b => { b.a = 0.75 * go(t, 65.2, 67.6); });
      root.place();
      ORDER.forEach((name, k) => cores[k].forEach((c, j) => {
        const [w, l, round] = MOTOR[name], a = plugs[k].where([(j - 1.5) * 2.54, 0, 3.2]), m = motors[k];           // into the connector on its side, which faces the board
        c.lay(curve(a, [6, 0, 30], m.where([(1.5 - j) * (round ? 1.6 : 2.6), -w / 2 - (round ? 1.6 : 4.8), -l + 5]), mul(unit(M.dir(m.w, [0, -1, 0])), 38), 34));
      }));
      four.forEach((w, j) => {
        w.lead.a = comms.a * part(t, 48.2, 48.6); const a = comms.where([(j - 1.5) * 2.54, 0, 3.2]), pin = face.where(face.at.pin(w.n)), k = go(t, 48.4 + 0.5 * j, 49.6 + 0.5 * j);
        w.lead.lay(curve(a, [-4, 0, 22], mix(add(a, [-26, 0, 2]), pin, k), mix([6, 0, 3], [6, 0, 16], k), 34));
      });
      fanWires.forEach((w, j) => { w.a = fanPlug.a; w.lay(curve(fanPlug.where([1.25 - 2.5 * j, 0, 3.2]), [-2, 0, 20], add(fan.p, [40, -30 + 2 * j, -10]), [26, 0, 4], 30)); });
      inWires.forEach((w, j) => { const q = at("in12"), y = q[1] + (j ? -2.54 : 2.54); w.a = Math.min(part(t, 54.4, 54.8), gone); const x = mix(-34, q[0] - 2, p12); w.lay(curve([x, y, 3], [-14, 0, 0], [-240, 12 - 4 * j + (j ? -14 : 0), -2.6], [60, 0, 0], 40)); });
      camLead.a = camPlug.a; camLead.lay(curve(camPlug.where([0, 0, 3.2]), [-2, 2, 24], [-70, 170, -2], [0, -60, 0], 40));
      sdiLead.a = sdiPlug.a; sdiLead.lay(curve(sdiPlug.where([0, 0, 3.2]), [-4, -2, 24], [-250, -14, -2.2], [70, 0, 0], 40));
      /* The antenna's lead: a loop on the table; in the mount out through the gap in the cup's rim, down behind it,
         through the notch in the cover, and along the groove under the plate into the antenna's pocket. */
      const lies = [[-92.5, -66, 2.2], [-92, -80, -3.3], [-101, -89.5, -3.3], [-111, -80.5, -3.3], [-104, -69.5, -3.3], [-91, -69, -3.3], [-79.5, -74.5, -3.3], [-72.5, -80.2, -1.8]];
      const runs = [[97.7, 3.8, 101.5], [86.2, -0.7, 98.5], [78.6, -3.2, 76], [65.6, -9.2, 58.9], [49.6, -14.7, 53], [39.6, -32.2, 49.6], [30.4, -44.2, 48.8], [46.2, -50.6, 49]];
      coax.lay(through([ufl.where([3.4, 0, 0]), ufl.where([8, 0, 0.4]), ...lies.map((q, k) => mix(q, runs[k], far)), sma.where([0, 0, mix(-10, -8, far)]), sma.where([0, 0, -6.5])]));
      const e = usb.where([0, 0, 20]); usbLead.lay(curve(e, [0, 60, 0], add(e, [150, 330, -50]), [-20, -120, 0], 40));
    },
    cam: glide([[0, [0, -3, 0], -20, 52, 222], [4.6, [0, -2, 0], -6, 50, 200], [8.6, [0, 0, 2], 12, 46, 190], [12.8, [-10, 10, 30], 24, 30, 210], [16.6, [-10, 8, 28], 14, 28, 205], [20, [0, 0, 8], -6, 44, 190], [24, [8, 2, 10], -14, 48, 150], [27.4, [66, 26, 10], -6, 50, 430], [31.4, [72, 6, 14], 6, 50, 545], [33.8, [-99, -38, 4], 2, 50, 170], [35.6, [-99, -42, 4], 0, 52, 120], [37.6, [-99.2, -53.6, 4], 8, 54, 25], [41.8, [-99.2, -53.6, 4], 20, 50, 23], [43.6, [-95, -55, 5], 14, 46, 84], [45.8, [-95, -54, 5], 10, 46, 84],
      [48, [-58, -24, 4], 4, 50, 210], [52, [-62, -28, 4], -10, 52, 170], [55.2, [-40, 12, 4], -22, 46, 260], [61.6, [-44, -7, 4], -10, 46, 396], [67.8, [22, 0, 108], 30, 26, 880], [71.6, [24, -2, 106], 42, 25, 850], [74.6, [74, -56, 66], 84, 20, 330], [78.2, [76, -52, 76], 92, 17, 340], [84, [24, -4, 104], 102, 22, 820]]),
    labels: [[0.8, 4.4, [pcb, [-10, 33, 0]], "The mount's circuit board", "made from the files in the repo", -150, -60],
      [5.2, 7.6, [pcb, [-28.1, 16.9, 2.5]], "Mind the stripes", "on the diode and the capacitors", -130, 120], [9.2, 11.2, [pcb, [30.5, 8, 7]], "Sockets and plugs", "so every board lifts out again", 130, -120],
      [12.9, 16.6, [teensy, [0, 30, 2]], "Flash the Teensy first", "micro-USB, before it goes onto the board", 130, -110], [18.2, 20.6, [teensy, [0, 31, 1.3]], "USB end at this edge", "from now on it updates without a cable", 150, -90],
      [22.6, 25.4, [drivers[0], [-6.35, -8.89, 1]], "VM at this corner", "the wrong way round kills a driver", -140, -150],
      [26.4, 32.8, [motors[0], [0, 0, 20]], "Pan", "Nema 17, 0.9°", 110, -40], [27.9, 32.8, [motors[1], [0, 0, 20]], "Tilt", "Nema 17, 0.9°", 110, -40], [29.4, 32.8, [motors[2], [0, 0, 20]], "Slider", "Nema 17, 1.8°, the long one", 110, 30], [30.9, 32.8, [motors[3], [0, 0, 20]], "Zoom", "Nema 14, round and flat", 120, 40],
      [33.2, 36, [face, [0, 8, 2]], "Round touch screen", "from behind", -60, -190],
      [37.2, 42, [face, [-21.4, 0.4, 0.9]], "Built-in antenna", "", 190, 150], [37.5, 42, [face, [-14.9, -4.5, 1.3]], "Antenna socket", "for the real antenna", 190, -160], [37.9, 42, [face.resistor, [0.33, 0, 0.3]], "This tiny link picks one", "a resistor: move it to the socket's pad", -330, -150],
      [44, 47, [ufl, [0, 0, 0.5]], "Antenna lead", "press the plug on, square, until it clicks", 200, -150],
      [48, 50, [comms, [0, 0, 3]], "COMMS", "", 110, -110],
      [50.2, 54.2, [face, face.at.pin("VBUS")], "VBUS", "COMMS pin 1, 5 V", 60, -210], [50.5, 54.2, [face, face.at.pin("GND")], "GND", "pin 2", 190, -95], [50.8, 54.2, [face, face.at.pin("TXD")], "TXD", "pin 4", 200, 75], [51.1, 54.2, [face, face.at.pin("RXD")], "RXD", "pin 3", 90, 185],
      [55.4, 63, [pcb, [-29, 8.9, 9]], "12 V in", "+ at the top", -210, 20], [57.4, 63, [camPlug, [0, 0, 3]], "12 V to the camera", "", 130, -130], [59, 63, [fan, [0, 0, 12]], "Fan", "", -90, -130], [60.5, 63, [sdiPlug, [0, 0, 3]], "5 V for an SDI converter", "if you use one", 30, 215],
      [67.8, 72.2, [rig, [31, -18, 7]], "Circuit board", "inside the pan bearing", -230, 130], [68.1, 72.2, [fan, [-20, 0, 12]], "Fan", "blowing down onto it", -210, -130], [68.4, 72.2, [face, [0, 0, -7.6]], "Round screen", "", 190, 90],
      [74.4, 77, [sma, [0, 0, 8]], "The lead's threaded end", "out through the hole beside the screen", -260, 130], [77.9, 84, [whip, [0, 52, 21.3]], "Antenna", "its rod stands upright", -200, -60], [80.4, 84, [face, [0, 0, -7.6]], "Round screen", "", 190, 90]],
    says: [[0, "Every mount has one of these. A board maker produces it from the files in the repo."], [4.6, "The small parts are soldered on first."], [7.4, "Then the 5 V regulator, the sockets and the plugs."],
      [11, "Flash the Teensy now. Once it is on the board it gets 5 V there: never plug a computer into it again."], [17, "Its USB end sits at the edge of the board."],
      [20.5, "Four TMC2209 drivers, one for each motor. Match the printed names."], [25.2, "Each motor has its own plug: pan, tilt, slide and zoom."],
      [32.4, "The round screen is also the mount's radio, and comes set to its built-in antenna."], [36.8, "Unsolder this tiny resistor, turn it a quarter, and solder it to the socket's pad."], [42.4, "Now the antenna socket is live. Press the lead on, square to the board."],
      [47, "Four wires join the screen to the plug marked COMMS: power, ground and the two data wires."], [54.2, "Power: 12 V comes in at the screw terminal and goes on to the camera. The fan and an SDI converter get 5 V."],
      [64, "In the mount, the board sits inside the pan bearing, with the fan above it and the round screen in front."],
      [72.4, "The antenna's lead runs inside the mount and comes out beside the round screen. Put the nut on, then the antenna."]],
  };
}

/* ── chapter: the whole rig ──────────────────────────────────────────────────── */
/* The same thing once more: its shapes are shared, only the places are its own. */
const again = x => { const y = new Thing(x.shape, { p: x.p, t: x.t, s: x.s, a: x.a, glow: x.glow, tint: x.tint, flow: x.flow, ghost: x.ghost }); y.kids = x.kids.map(again); return y; };
/* Edges for something made here that is to be looked through. */
const ghostBox = (a, b, tint) => { const s = new Shape().use(paint("#9fb4cc")).box(a, b, 0.5), c = k => [k & 1 ? b[0] : a[0], k & 2 ? b[1] : a[1], k & 4 ? b[2] : a[2]], l = [];
  for (let k = 0; k < 8; k++) for (const d of [1, 2, 4]) if (!(k & d)) l.push(...c(k), ...c(k | d)); s.lines = new Float32Array(l); return new Thing(s, { ghost: true, tint, a: 0 }); };
/* A whole mount, from its operator's side: the round screen in front, the camera looks away. */
function wholeMount(art) {
  const m = new Thing(null), pcb = thing(null, [0.15, 2.65, 34.6], [0, 0, -90]), board = B.mountBoard(art.pcb), teensy = B.teensy(), q = board.at.teensy;
  teensy.p = [q[0], q[1], 12.6]; pcb.add(board, teensy); for (const k of ["pan", "tilt", "slide", "zoom"]) { const d = B.driver(); d.p = board.at.driver(k); d.t = [0, 0, -90]; pcb.add(d); }
  for (const n of ["mBase", "mLower", "mYoke", "mSideA", "mSideB", "mCover", "mFan", "mCup", "mCam"]) { const c = caseOf(n); c.t = [90, 0, 0]; c.a = 0.9; m.add(c); }
  const edge = out => [-out * Math.SQRT1_2, -out * Math.SQRT1_2, 57.4], way = [90, 0, -45];            // the antenna's hole, in the edge beside the round screen
  return m.add(pcb, thing(B.fan(), [0, 0, 73.5]), put(B.camera(), [0, -4, 216]), thing(B.sma(), edge(84.8), way), thing(B.nut(), edge(87), way), thing(B.whipBent(), edge(95.5), way));
}
/* What a mount's round screen shows: its number, in its camera's colour. */
function dial(n, colour) {
  const c = document.createElement("canvas"); c.width = c.height = 256; const g = c.getContext("2d"); g.fillStyle = "#05070a"; g.fillRect(0, 0, 256, 256);
  g.strokeStyle = colour; g.lineWidth = 15; g.beginPath(); g.arc(128, 128, 112, 0, 7); g.stroke(); g.fillStyle = "#fff"; g.font = '700 132px -apple-system, "Segoe UI", Helvetica, Arial, sans-serif'; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText(n, 128, 136); return c;
}
const AIR = paint("#1f5f9e", 0.6), BLUE = [0.31, 0.61, 0.91], VIOLET = [0.62, 0.45, 1];

function overview(art) {
  const root = new Thing(null);
  const low = new Thing(null), xiao = put(B.xiao(), [0, -0.3, 1.75], [0, 0, 180]), lc = caseOf("xiao"), ll = caseOf("xiaoLid"); lc.a = ll.a = 1;
  low.add(xiao, lc, ll, thing(B.sma(), [0, 34.3, 4.61], [-90, 0, 0]), thing(B.nut(), [0, 37.5, 4.61], [-90, 0, 0]), thing(B.whip(), [0, 45.8, 4.61], [-90, 0, 0]));
  const desk = new Thing(null), box = caseOf("console"); box.a = 1;
  desk.add(put(B.eth(), [22, -5, 3.6], [0, 0, 180]), put(B.p4(art.hub), [1.8, 3.81, 29.8], [-25, 180, 0]), box, thing(B.sma(), [63, 52.77, 57.4]), thing(B.nut(), [63, 52.77, 60.7]), thing(B.whip(), [63, 52.77, 69.2]), thing(B.panelRJ(), [-53, 57.4, 11], OUT.back), thing(B.panelC(), [-53, 57.4, 29.2], OUT.back));
  const first = wholeMount(art), COLOUR = ["#7fbf72", "#4f9ce8", "#d4b83a", "#3fb8a0"], PLACE = [[170, 550, 0], [-170, 490, 0], [480, 440, 0], [1110, 465, 0]];
  const mounts = [first, again(first), again(first), again(first)]; mounts.forEach((m, k) => { m.add(m.face = put(B.amoled(dial(k + 1, COLOUR[k])), [0, -112, 108.3], [180, 0, 180])); put(m, PLACE[k], [0, 0, [-8, -8, 8, 4][k]]); });
  const phone = put(B.slab(art.phone, 74, 151, 8, 9), [188, -96, 30], [20, 0, -14]), tablet = put(B.slab(art.tablet, 250, 185, 7, 12, 7), [965, 50, 40], [24, 0, -7]), pc = put(B.laptop(art.pc), [-510, -10, 0], [0, 0, 20]);
  const pad = put(B.gamepad(), [-222, -128, 0], [0, 0, 8]), hubBox = put(B.netSwitch(), [-262, 178, 0], [0, 0, -8]);
  const sat = new Thing(null, { p: [795, 270, 150] }), post = new Shape().use(paint("#6d737a", 0.36, 1)).rod([17.2, -12.5 - 75, 79], 15.5, 0.1).at([17.2, -12.5, 79], [90, 0, 0], s => s.rod([0, 0, -95], 15.5, 190, { seg: 36 })).rod([17.2, 74, -150], 11, 215, { seg: 28 }).box([-50, 20, -150], [85, 130, -144], 2);
  const sb = put(B.eth(), [-10.4, -12.5, 38.7], [0, 90, 180]); sb.add(put(B.poe(), [2.1, 0, 12.6])); const sh = caseOf("sat"), sl = caseOf("satLid"); sh.t = sl.t = [90, 0, 0]; sh.a = sl.a = 1;
  sat.add(thing(post), sb, sh, sl, thing(B.sma(), [-17, -12.5, 118.3]), thing(B.nut(), [-17, -12.5, 120]), thing(B.whip(), [-17, -12.5, 128.5]));
  const wall = ghostBox([672, 90, 0], [684, 690, 330], [0.5, 0.56, 0.66]);
  root.add(low, desk, ...mounts, phone, tablet, pc, pad, hubBox, sat, wall);
  /* radio: blue for the hub's own, violet for Bluetooth */
  const air = (tint = BLUE) => { const l = new Lead(1.5, AIR, { seg: 8, radio: true }); l.tint = tint; l.glow = 0.5; l.flow = 150; root.add(l); return l; };
  const toMount = mounts.map(() => air()), toPhone = air(), toSat = [air(), air()], bt = mounts.map(() => air(VIOLET)); toMount[3].a = 0;
  const wire = (r, m, flow) => { const l = new Lead(r, m); l.flow = flow; root.add(l); return l; }, nets = [wire(2.8, NET, 190), wire(2.8, NET, 190), wire(2.8, NET, 190)], ends = [0, 1, 2, 3, 4, 5].map(() => { const p = thing(B.plugRJ()); root.add(p); return p; }), padLead = wire(2, CABLE, 0);
  const come = (x, t, a, far = 60) => { const k = go(t, a, a + 1.3); x.a = part(t, a, a + 0.5); x.p = add(x.rest || (x.rest = x.p), [0, 0, far * (1 - k)]); };
  return {
    root, seconds: 50, still: 48.6, table: -3,
    pose(t) {
      low.a = 1 - part(t, 11, 11.8); desk.a = part(t, 11.4, 12.2); desk.p = [0, 0, 70 * (1 - go(t, 11.4, 12.9))];
      come(first, t, 2.5); come(phone, t, 5); [1, 2].forEach(k => come(mounts[k], t, 13.7 + 0.5 * k)); come(pad, t, 15.8, 40);
      come(pc, t, 20.6); come(hubBox, t, 22, 50); wall.a = 0.6 * go(t, 29, 30.4); come(mounts[3], t, 30); come(sat, t, 31.2); come(tablet, t, 36.4);
      root.place();
      const top = mix([0, 148, 4.6], desk.where([63, 52.8, 172]), go(t, 11.4, 12.2));
      const arc = (l, a, b, high, side = 0) => { const c = [0, 1, 2].map(i => 1.5 * ((a[i] + b[i]) / 2 + [side, 0, high][i]) - 0.25 * (a[i] + b[i])); l.lay(curve(a, sub(c, a), b, sub(c, b), 56)); };
      const on = [3.9, 15.6, 16.1, 0], tip = k => mounts[k].where([-82.6, -82.6, 145]);
      [0, 1, 2].forEach(k => { toMount[k].a = part(t, on[k], on[k] + 0.5) * (k ? 1 : 1 - during(t, 10.9, 12.8, 0.4)); if (k !== 1) arc(toMount[k], top, tip(k), [100, 0, 20][k], [-60, 0, 0][k]); });
      toMount[1].lay(curve(top, [-220, -40, -60], tip(1), [-80, -150, 20], 56));      // its antenna is on the far side: around the front
      toPhone.a = part(t, 6.2, 6.7) * (1 - during(t, 10.9, 12.8, 0.4)); arc(toPhone, top, phone.where([0, 60, 2]), 70, 30);
      [8, 16.6, 16.8, 34].forEach((a, k) => { bt[k].a = part(t, a, a + 0.5); arc(bt[k], tip(k), mounts[k].where([-52, -40, 226]), 20, -22); });
      toSat[0].a = part(t, 33.6, 34.1); arc(toSat[0], sat.where([-17, -12.5, 231]), tip(3), 70);
      toSat[1].a = part(t, 37.6, 38.1); arc(toSat[1], sat.where([-17, -12.5, 231]), tablet.where([-50, 84, 2]), 30, 44);
      const plug = (p, where, way, a) => { const k = go(t, a, a + 1.1); p.t = way; p.p = add(where, mul(unit(M.dir(M.pose([0, 0, 0], way, 1), [0, 0, 1])), 46 * (1 - k))); p.a = clamp(k * 6); return p; };
      const port = k => hubBox.where([-44 + 22 * k, -34, 11.5]), front = [90, 0, -8];
      plug(ends[0], [-53, 61, 10.5], OUT.back, 23.2); plug(ends[1], port(4), front, 23.6); plug(ends[2], port(0), front, 24.6); plug(ends[3], pc.where([184, 5, 7]), [90, 0, 110], 24.9);
      plug(ends[4], port(3), front, 32.2); plug(ends[5], sb.where([37.2, 0, 5.45]), OUT.down, 32.5);
      root.place();
      const lie = (l, a, b, via, k = 60) => { l.a = Math.min(a.a, b.a); const p = a.where([0, 0, 19]), q = b.where([0, 0, 19]), dp = unit(M.dir(a.w, [0, 0, 1])), dq = unit(M.dir(b.w, [0, 0, 1])); l.lay(through([p, add(p, add(mul(dp, k * 0.5), [0, 0, -4])), ...via, add(q, add(mul(dq, k * 0.5), [0, 0, -4])), q], 12)); };
      lie(nets[0], ends[0], ends[1], [[-98, 124, 0], [-170, 96, 0]]); lie(nets[1], ends[3], ends[2], [[-300, 92, 0]]);
      lie(nets[2], ends[4], ends[5], [[-216, 74, 0], [-120, 168, 0], [60, 212, 0], [360, 205, 0], [695, 150, 0], [769, 210, 4]]);
      padLead.a = Math.min(pad.a, desk.a); padLead.lay(through([pad.where([0, 31, 18]), pad.where([0, 60, 8]), [-205, -20, 0], [-150, 20, 4], [-112, 10, 22], desk.where([-90, 8, 34])], 12));
    },
    cam: glide([[0, [0, 40, 20], 28, 30, 420], [3.2, [90, 250, 90], 18, 25, 1300], [8, [110, 215, 90], 8, 27, 1560], [11.2, [70, 215, 80], 5, 31, 1440], [13.6, [70, 220, 80], 7, 33, 1480], [18.6, [90, 230, 80], 5, 32, 1820], [25, [-70, 200, 80], -3, 34, 2080], [29, [-30, 220, 90], -1, 33, 2140], [35.4, [245, 230, 90], 3, 33, 2880], [40, [925, 180, 130], 8, 31, 1490], [43.6, [935, 175, 127], 3, 32, 1440], [48.2, [245, 200, 80], -2, 35, 2960], [50, [245, 200, 80], -3, 35, 2980]]),
    labels: [
      [0.9, 4.4, [low, [0, 12, 12]], "Simple hub", "one small board", -150, -120], [3.9, 7.6, [first, [0, -112, 118]], "Mount", "by radio, straight from the hub", 250, 40],
      [6, 10.6, [phone, [0, 30, 2]], "Phone or tablet", "joins the hub's own Wi-Fi", 130, 30], [8.2, 11, [first, [70, -36, 226]], "Camera", "by Bluetooth, from the mount", 170, -60],
      [12.6, 16.6, [desk, [-20, -22, 42]], "Wired hub with its display", "", -210, 190], [16.8, 20.4, [pad, [0, 10, 28]], "Game controller", "plugs into the display", -130, 120],
      [21.6, 28.4, [pc, [-120, 180, 200]], "PC app", "any computer on the network", -60, -150], [23, 28.4, [hubBox, [0, 0, 27]], "Network switch", "", -30, -330],
      ...[[31, 37.2], [47, 49.6]].flatMap(([a, b], k) => [[a, b, [wall, [678, 300, 330]], "Another room", "", -60, -120], [a + 1.4 * (1 - k), b, [sat, [30, 20, 80]], "Satellite", "one network cable, back to the switch", 130, -250]]),
      [38.4, 49.6, [tablet, [112, -50, 2]], "Phone or tablet", "joins the satellite's own Wi-Fi", 50, 110]],
    says: [[0, "The smallest rig: the simple hub makes its own Wi-Fi, and a phone or a tablet that joins it runs everything."],
      [7, "The mount passes focus, iris and record on to its camera by Bluetooth."],
      [11, "The wired hub takes the simple hub's place. Its touch display shows five cameras at once, and a game controller plugs straight into it."],
      [20.4, "Add the PC app on any computer on the same network. Phones and tablets carry on as before."],
      [28.8, "Mounts in another room, or too far away, get a satellite. One network cable brings it the data and the power."], [36.2, "The satellite has its own Wi-Fi too: a phone or a tablet that joins it runs every camera from there."], [43, "On a tablet, the Extended view shows all five cameras at once."], [46.8, "Now each of these parts, one by one."]],
  };
}

/* ── chapter: flashing ───────────────────────────────────────────────────────── */
function flashing(art) {
  const root = new Thing(null), list = [
    { x: put(B.xiao(), [0, 0, 0.6]), name: "Simple hub", say: "hub", usb: [0, 12.5, 1.65], way: "back", at: 2.4, look: [0, 4, 2, 128], boot: [6.2, 9, 1.6] },
    { x: put(B.eth(), [74, 0, 5.4], [0, 0, 90]), name: "Wired hub", say: "hubeth", usb: [37.25, 0, -3.28], way: "back", at: 8.6, look: [76, 10, 4, 190], boot: [25, -10.9, -2.6] },
    { x: put(B.eth(), [146, 0, 5.4], [0, 0, 90]), name: "Satellite", say: "sat", usb: [37.25, 0, -3.28], way: "back", at: 14.8, look: [148, 10, 4, 190], boot: [25, -10.9, -2.6], poe: true },
    { x: put(B.p4(art.hub), [290, 0, 7.8]), name: "7-inch display", say: "display", usb: [83.4, -34.6, 1.7], way: "right", at: 22.2, look: [304, -6, 6, 330], boot: [-82.5, 28.3, 0.9] },
    { x: put(B.amoled(art.mount), [470, 0, 7.9], [0, 0, 90]), name: "Round screen", say: "amoled", usb: [24.2, 0, 1.7], way: "back", at: 29.6, look: [470, 6, 6, 190], boot: [-20, -20, 1] },
    { x: put(B.teensy(), [560, 0, 1.6]), name: "Teensy 4.1", say: "teensy", usb: [0, 31.2, 1.3], way: "back", at: 36.2, look: [560, 8, 3, 170], boot: [0, -12.45, 2.5], micro: true }];
  for (const b of list) { root.add(b.x); if (b.poe) b.x.add(put(B.poe(), [2.1, 0, 12.6])); if (b.x.at && b.x.at.boot && b.say !== "hubeth" && b.say !== "sat") b.boot = b.x.at.boot; b.plug = thing(b.micro ? B.plugMicro() : B.plugC()); b.lead = new Lead(b.micro ? 1.8 : 1.9, CABLE); b.lead.tint = [0.42, 0.85, 0.45]; root.add(b.plug, b.lead); }
  list[5].x.add(list[5].x.legs); list[5].x.p[2] = 11; for (const k of [1, 2]) list[k].x.resistor.t = [0, 0, 90]; list[4].x.resistor.t = [0, 0, 270];
  return {
    root, seconds: 50, still: 47.6, table: -1,
    pose(t) {
      root.place();
      for (const b of list) {
        const k = go(t, b.at, b.at + 1.3), end = b.x.where(b.usb); plugIn(b.plug, end, b.way, k, 42);
        b.lead.a = b.plug.a; b.lead.flow = t > b.at + 2.2 && t < b.at + 4.9 ? (b.say === "display" ? 26 : 15) : 0;
        if (t > 43) b.plug.a = b.lead.a = 1 - part(t, 43.2, 44);
      }
      root.place();
      for (const b of list) { const e = b.plug.where([0, 0, b.micro ? 19.5 : 24]), d = AXIS[b.way]; b.lead.lay(curve(e, mul(d, b.way === "right" ? 34 : 40), b.way === "right" ? add(e, [14, 190, -e[2] + 1]) : add(e, [-46, 190, -e[2] + 1]), [b.way === "right" ? -30 : -40, 90, 0], 40)); }
    },
    cam: glide([[0, [285, 10, 0], -12, 50, 1120], [1.3, [250, 12, 0], -12, 49, 960], ...list.flatMap((b, k) => { const [x, y, z, d] = b.look, s = k % 2 ? 1 : -1; return [[b.at + 0.9, [x, y, z], -14 * s, 46, d], [b.at + 5.2, [x, y, z], 6 * s, 42, d * 0.94]]; }), [45, [285, 0, 0], -2, 56, 960], [50, [285, 0, 0], 4, 58, 950]]),
    labels: [
      ...list.flatMap(b => [[b.at + 0.5, b.at + 5.8, [b.x, b.say === "display" ? [30, 30, 2] : b.say === "xiao" ? [0, 0, 3] : [0, b.say === "amoled" ? -6 : 0, 3]], b.name, { hub: "XIAO ESP32S3", hubeth: "ESP32-S3-ETH", sat: "the same board, with PoE", display: "", amoled: "the mount's radio", teensy: "before it goes onto the circuit board" }[b.say], -250, b.say === "display" ? -160 : 150],
        [b.at + 1.4, b.at + 5.8, [b.plug, [0, 0, 6]], "$ tools/build.sh flash " + b.say, { hub: "on Windows: tools\\build.bat flash hub", hubeth: "USB-C, under the network socket", sat: 'with SAT_NAME="Foyer" in front, to name it', display: "the USB-C marked USB TO UART", amoled: "USB-C", teensy: "micro-USB" }[b.say], 130, b.way === "right" ? 120 : -70]]),
      ...list.map((b, k) => [44.6 + 0.25 * k, 49.6, [b.x, b.boot], b.micro ? "Button" : "BOOT", { hub: "simple hub", hubeth: "wired hub, underneath", sat: "satellite, underneath", display: "display, on the edge", amoled: "round screen", teensy: "Teensy: press once" }[b.say], [-40, -60, 60, 50, -50, 40][k], [190, -230, 250, -190, 210, -210][k]])],
    says: [[0, "Each board is flashed once over USB: plug in one at a time, and one command does the rest."],
      [8.2, "The wired hub is called hubeth. Later on, the console's own USB-C socket works as well."], [14.4, "A satellite runs on the same board. It can be given its name while it is flashed."],
      [21.6, "The display has two USB-C sockets: flash it through the one marked USB TO UART, with its power lead to the hub unplugged."], [29, "The round screen, which is also the mount's radio."],
      [35.8, "And the Teensy, on its own, before it is plugged into the mount's circuit board."], [43.8, "Board not found? Hold its BOOT button while you plug it in. On the Teensy, press its button."]],
  };
}

return { part, ease, go, during, keys, glide, thing, put, OUT, AXIS, plugIn, tie, through, caseOf, COAX, CABLE, NET, all: { overview, simple, wired, display, satellite, mount, flashing } };
})();
