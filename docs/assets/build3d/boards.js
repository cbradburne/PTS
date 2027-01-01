/* The boards of the build graphic, in millimetres.

   Every size and place here is measured: from Waveshare's, Seeed's and PJRC's dimension
   drawings, and for the mount's own circuit board from its fabrication files (pcb.webp is
   drawn from them by assets-src/build-animation/pcb_texture.py).  The makers' boards are
   plain models of our own, not their pictures.

   Each board lies flat, its middle at 0, and says in .at where things plug in.          */
"use strict";
window.BOARDS = (() => {
const { Shape, Thing, paint, roundRect, ring, RAD } = B3D;

/* ── surfaces ────────────────────────────────────────────────────────────────── */
const S = {
  chip: paint("#1b1c1f", 0.45), dull: paint("#141517", 0.62), tin: paint("#c6c8ca", 0.36, 1), steel: paint("#b4b6b8", 0.28, 1),
  gold: paint("#dcae55", 0.3, 1), hole: paint("#050506", 0.9), white: paint("#e8e6df", 0.5), cream: paint("#e4dcc2", 0.48),
  red: paint("#b02a20", 0.4), tan: paint("#a98058", 0.5), grey: paint("#8d9196", 0.5), black: paint("#101113", 0.5),
  rubber: paint("#1c1d20", 0.72), glass: paint("#0a0b0d", 0.08), clear: paint("#cfd6dc", 0.18), blue: paint("#2c5fae", 0.5),
  orange: paint("#c97a1e", 0.45), green: paint("#14502f", 0.5),
};
/* A lit screen on the underside of a board, which is the front of both displays. */
const lit = paint("#ffffff", 0.16, 0, 1);
const screenOf = image => { const c = document.createElement("canvas"); c.width = image.width; c.height = 2 * image.height; c.getContext("2d").drawImage(image, 0, image.height); return c; };
const WIRE = { red: paint("#c0281e", 0.45), black: paint("#232529", 0.5), yellow: paint("#d9b51c", 0.45), white: paint("#dcdcd6", 0.45),
  blue: paint("#2b62b8", 0.45), green: paint("#2c8a4a", 0.45), orange: paint("#d8761c", 0.45), grey: paint("#6f757c", 0.45) };
const EDGE = { black: paint("#8a7442", 0.7), blue: paint("#7b8a5c", 0.7), green: paint("#9a8f58", 0.7) };

/* ── a board's two faces, drawn ──────────────────────────────────────────────── */
function faces(w, h, px, mask, top, under) {
  const c = document.createElement("canvas"), W = c.width = Math.round(w * px), H = Math.round(h * px);
  c.height = 2 * H;
  const g = c.getContext("2d");
  [top, under].forEach((draw, low) => {
    const flip = low ? -1 : 1;
    g.save();
    g.beginPath(); g.rect(0, low * H, W, H); g.clip();
    g.fillStyle = mask; g.fillRect(0, low * H, W, H);
    g.translate(W / 2, low * H + H / 2); g.scale(flip * px, -px);
    const pen = {
      g,
      box(x, y, bw, bh, fill) { g.fillStyle = fill; g.fillRect(x - bw / 2, y - bh / 2, bw, bh); },
      frame(x, y, bw, bh, t = 0.15, col = "#d9dbd6") { g.strokeStyle = col; g.lineWidth = t; g.strokeRect(x - bw / 2, y - bh / 2, bw, bh); },
      dot(x, y, d, fill) { g.fillStyle = fill; g.beginPath(); g.arc(x, y, d / 2, 0, 7); g.fill(); },
      pad(x, y, d = 1.6, hole = 0.95, long = 0) {
        g.fillStyle = "#d6b268"; g.beginPath(); g.ellipse(x, y, d / 2, d / 2 + long, 0, 0, 7); g.fill();
        if (hole) pen.dot(x, y, hole, "#0a0b0c");
      },
      line(pts, t, col) { g.strokeStyle = col; g.lineWidth = t; g.lineJoin = g.lineCap = "round"; g.beginPath(); pts.forEach((p, k) => k ? g.lineTo(...p) : g.moveTo(...p)); g.stroke(); },
      text(s, x, y, size, { turn = 0, align = "center", col = "#e3e6e2", weight = 600 } = {}) {
        g.save(); g.translate(x, y); g.scale(flip, -1); g.rotate(-turn * RAD); g.scale(0.1, 0.1);
        g.font = `${weight} ${size * 10}px -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif`;
        g.fillStyle = col; g.textAlign = align; g.textBaseline = "middle"; g.fillText(s, 0, 0); g.restore();
      },
      /* Faint copper under the mask, so that a board does not look like painted wood. */
      traces(n, col, seed = 1, area = [w, h]) {
        let r = seed; const rnd = () => (r = (r * 16807) % 2147483647) / 2147483647;
        for (let k = 0; k < n; k++) {
          let x = (rnd() - 0.5) * area[0], y = (rnd() - 0.5) * area[1]; const pts = [[x, y]];
          for (let j = 0; j < 4; j++) { const a = Math.round(rnd() * 8) * Math.PI / 4, l = 1 + rnd() * 6; x += Math.cos(a) * l; y += Math.sin(a) * l; pts.push([x, y]); }
          pen.line(pts, 0.18, col); if (k % 2) pen.dot(x, y, 0.5, col);
        }
      },
    };
    if (draw) draw(pen);
    g.restore();
  });
  return c;
}

/* ── parts ───────────────────────────────────────────────────────────────────── */
const chip = (s, x, y, w, h, t = 1, z = 0, surface = S.chip) => s.use(surface).box([x - w / 2, y - h / 2, z], [x + w / 2, y + h / 2, z + t], 0.12);

/* A chip with legs: n on each of two sides, or of all four. */
function legged(s, x, y, w, h, t, z, n, pitch, four, reach = 1) {
  s.use(S.tin);
  for (let k = 0; k < n; k++) {
    const q = (k - (n - 1) / 2) * pitch, a = pitch * 0.24;
    for (const d of [-1, 1]) {
      s.box([x + q - a, y + d * (h / 2 - 0.1), z + 0.05], [x + q + a, y + d * (h / 2 + reach), z + 0.3], 0.04);
      if (four) s.box([x + d * (w / 2 - 0.1), y + q - a, z + 0.05], [x + d * (w / 2 + reach), y + q + a, z + 0.3], 0.04);
    }
  }
  chip(s, x, y, w, h, t, z);
}

/* The little ones: [x, y, turned, size, surface]. */
function crumbs(s, list, z = 0) {
  for (const [x, y, turned, size = 1, surface = S.tan] of list)
    s.at([x, y, z], [0, 0, turned ? 90 : 0], q => {
      q.use(S.tin).box([-0.8 * size, -0.4 * size, 0], [0.8 * size, 0.4 * size, 0.42 * size], 0.05);
      q.use(surface).box([-0.5 * size, -0.42 * size, 0], [0.5 * size, 0.42 * size, 0.46 * size], 0.05);
    });
}

/* A tube of any outline: open at the far end, closed behind.  For sockets.  Opens towards +z. */
function socket(s, outer, inner, depth, floor, shell, inside = S.hole) {
  const wall = (o, z0, z1, out) => o.forEach((p, k) => {
    const q = o[(k + 1) % o.length], l = Math.hypot(q[0] - p[0], q[1] - p[1]) || 1, n = [(q[1] - p[1]) / l * out, (p[0] - q[0]) / l * out, 0];
    s.quad(s.v([...p, z0], n), s.v([...q, z0], n), s.v([...q, z1], n), s.v([...p, z1], n));
  });
  const lid = (o, z, n) => { const m = s.v([0, 0, z], [0, 0, n]); const r = o.map(p => s.v([...p, z], [0, 0, n])); r.forEach((a, k) => s.i.push(m, a, r[(k + 1) % r.length])); };
  s.use(shell); wall(outer, 0, depth, 1); lid(outer, 0, -1);
  outer.forEach((p, k) => { const j = (k + 1) % outer.length; s.quad(...[p, outer[j], inner[j], inner[k]].map(c => s.v([...c, depth], [0, 0, 1]))); });
  s.use(inside); wall(inner, depth - floor, depth, -1); lid(inner, depth - floor, 1);
}
const usbC = s => {                                                 // 8.94 x 3.26, opening towards +z, its middle at 0
  socket(s, roundRect(8.94, 3.26, 1.55), roundRect(8.3, 2.6, 1.25), 7.35, 6.2, S.steel);
  s.use(S.black).box([-3.3, -0.35, 1.5], [3.3, 0.35, 6.4], 0.1);
  s.use(S.gold); for (let k = -4; k <= 4; k++) s.box([k * 0.62 - 0.16, -0.4, 2.5], [k * 0.62 + 0.16, 0.4, 6.1], 0.02);
};
const usbA = s => {                                                 // 13.1 x 5.7
  socket(s, roundRect(13.1, 5.7, 0.4), roundRect(12.3, 4.9, 0.2), 14, 11, S.steel);
  s.use(S.white).box([-5.6, 0.2, 3], [5.6, 2.0, 12.5], 0.1);
  s.use(S.gold); for (const x of [-3.5, -1.2, 1.2, 3.5]) s.box([x - 0.5, 0, 4], [x + 0.5, 0.25, 11.5], 0.03);
};
const microB = s => {
  socket(s, roundRect(7.5, 2.5, 0.5), roundRect(6.9, 1.9, 0.5), 5.6, 4.6, S.steel);
  s.use(S.black).box([-1.9, -0.25, 1], [1.9, 0.3, 4.6], 0.05);
};
/* 16 wide, 13.3 tall, 16 long, standing on y = 0. */
const rj45 = s => {
  const o = roundRect(16.2, 13.3, 0.3, 0, 6.65), i = [[-5.9, 1.9], [5.9, 1.9], [5.9, 9], [3, 9], [3, 11.4], [-3, 11.4], [-3, 9], [-5.9, 9]];
  const front = 16;
  s.use(S.steel).box([-8.1, 0, 0], [8.1, 13.3, front - 0.05], 0.25);
  s.use(S.black).box([-7.4, 0.6, front - 0.3], [7.4, 12.6, front + 0.02], 0.05);
  s.use(S.hole).box([i[0][0], i[0][1], front - 9], [i[1][0], 9, front + 0.06], 0.02).box([-3, 9, front - 9], [3, 11.4, front + 0.06], 0.02);
  s.use(S.gold); for (let k = 0; k < 8; k++) s.box([(k - 3.5) * 1.02 - 0.2, 2.1, front - 2.5], [(k - 3.5) * 1.02 + 0.2, 3.1, front + 0.12], 0.03);
  s.use(paint("#3fae55", 0.3, 0, 0.25)).box([-6.9, 10.1, front - 0.2], [-4.4, 11.8, front + 0.1], 0.1);
  s.use(paint("#d29a2a", 0.3, 0, 0.2)).box([4.4, 10.1, front - 0.2], [6.9, 11.8, front + 0.1], 0.1);
  return o;
};
/* The round antenna socket, and the plug that is pressed onto it. */
const ufl = (s, x, y, z = 0) => {
  s.use(S.white).box([x - 1.5, y - 1.3, z], [x + 1.5, y + 1.3, z + 0.45], 0.1);
  s.use(S.tin).box([x - 1.9, y - 0.5, z], [x + 1.9, y + 0.5, z + 0.2], 0.05);
  s.use(S.gold).turn([x, y, z], [[1.0, 0.3], [1.0, 1.25], [0.75, 1.25], [0.75, 0.5], [0.22, 0.5], [0.22, 1.1], [0, 1.15]], 24);
};
/* A row of n pins in a white box that is open at the top, as on both displays and the mount's board. */
function jst(s, n, pitch, { h = 6, deep = 5.8, z = 0, pin = 0.6, wall = 0.8, side = 2.4, colour = S.cream } = {}) {
  const w = (n - 1) * pitch + 2 * side;
  s.use(colour).box([-w / 2, -deep / 2, z], [w / 2, deep / 2, z + 1.2], 0.1)
    .box([-w / 2, -deep / 2, z], [-w / 2 + wall, deep / 2, z + h], 0.1).box([w / 2 - wall, -deep / 2, z], [w / 2, deep / 2, z + h], 0.1)
    .box([-w / 2, deep / 2 - wall, z], [w / 2, deep / 2, z + h], 0.1)
    .box([-w / 2, -deep / 2, z], [-w / 4, -deep / 2 + wall, z + h], 0.1).box([w / 4, -deep / 2, z], [w / 2, -deep / 2 + wall, z + h], 0.1)
    .box([-w / 4, -deep / 2, z], [w / 4, -deep / 2 + wall, z + h * 0.45], 0.1);
  s.use(S.tin); for (let k = 0; k < n; k++) { const x = (k - (n - 1) / 2) * pitch; s.box([x - pin / 2, -pin / 2, z + 1], [x + pin / 2, pin / 2, z + h - 1.2], 0.1); }
}
/* A strip of sockets for pins, 8.5 tall. */
const strip = (s, x, y0, n, z = 0, h = 8.5) => {
  s.use(S.dull).box([x - 1.25, y0 - 1.27, z], [x + 1.25, y0 + (n - 1) * 2.54 + 1.27, z + h], 0.1);
  s.use(S.hole); for (let k = 0; k < n; k++) s.box([x - 0.4, y0 + k * 2.54 - 0.4, z + h - 0.5], [x + 0.4, y0 + k * 2.54 + 0.4, z + h + 0.02], 0.02);
};
const pins = (s, x, y0, n, z0, z1, body) => {
  if (body) s.use(S.dull).box([x - 1.25, y0 - 1.27, body[0]], [x + 1.25, y0 + (n - 1) * 2.54 + 1.27, body[1]], 0.15);
  s.use(S.gold); for (let k = 0; k < n; k++) s.box([x - 0.32, y0 + k * 2.54 - 0.32, z0], [x + 0.32, y0 + k * 2.54 + 0.32, z1], 0.12);
};

/* A board as a thing: the plate with its picture, and its parts on both faces. */
function board(outline, thick, w, h, picture, edge, top, under) {
  const plate = new Shape().board(outline, -thick, 0, w, h, edge), parts = new Shape();
  plate.picture = picture;
  if (top) top(parts);
  if (under) parts.at([0, 0, -thick], [180, 0, 0], under);           // turned over about x: there y runs the other way
  return new Thing(null, {}).add(new Thing(plate), new Thing(parts));
}

/* ── Waveshare ESP32-S3-ETH: the wired hub and the satellites ────────────────── */
const ETH_A = ["VBUS", "VSYS", "GND", "3V3_EN", "3V3", "IO21", "IO17", "GND", "IO16", "IO18", "RUN", "IO15", "GND", "IO3", "IO2", "IO1", "IO0", "GND", "IO44", "IO43"];
const ETH_B = ["IO20", "IO19", "GND", "IO48", "IO47", "IO46", "IO45", "GND", "IO42", "IO41", "IO40", "IO39", "GND", "IO38", "IO37", "IO36", "IO35", "GND", "IO34", "IO33"];
const ethPin = k => 16.53 - 2.54 * k;
function eth() {
  const face = low => p => {
    p.traces(70, "#171b21", low ? 77 : 5);
    for (let k = 0; k < 20; k++) {
      const x = ethPin(k);
      p.pad(x, -8.89, 1.5, 0.9, 0.25); p.pad(x, 8.89, 1.5, 0.9, 0.25);
      const size = n => n.length > 5 ? 0.66 : 0.84, y = low ? 7.15 : 9.98;                     // as they are printed on it
      p.text(ETH_A[k], x, -y, size(ETH_A[k])); p.text(ETH_B[k], x, y, size(ETH_B[k]));
    }
    for (const x of [-34.82, 19.33]) for (const y of [-9.12, 9.12]) { p.pad(x, y, 2.5, 1.7); }
    if (low) { p.text("ESP32-S3-ETH", -13.4, 0, 1.7, { turn: 90 }); p.text("BOOT", 25, -6.1, 0.95); p.text("RESET", 25, 6.1, 0.95); p.text("PoE", 19.3, 0, 1.0, { turn: 90 }); }
    else {
      for (let k = 0; k < 6; k++) p.text("1234+−"[k], 16.1, 6.35 - k * 2.54, 1.0);
      for (const [x, y] of [[-32.14, 1.62], [-33.11, 1.62], [-32.14, 2.67]]) p.box(x, y, 0.62, 0.62, "#d6d8d6");      // the antenna's three pads
      p.line([[-32.14, 2.9], [-32.4, 4.9]], 0.25, "#2a2f37"); p.line([[-33.3, 1.62], [-34.2, 1.62]], 0.25, "#2a2f37"); p.line([[-31.9, 1.62], [-27.2, 1.0]], 0.25, "#2a2f37");
    }
  };
  const t = board(roundRect(72.8, 21, 0.4), 1.6, 72.8, 21, faces(72.8, 21, 28, "#0c0e11", face(0), face(1)), EDGE.black, s => {
    s.at([21.2, 0, 0], [90, 0, 90], rj45);
    s.use(S.dull).box([17.9, -7.9, 0], [20.3, 7.9, 4.6], 0.1);                                 // the header the PoE module goes onto
    s.use(S.hole); for (let k = 0; k < 6; k++) s.box([18.7, 6.35 - k * 2.54 - 0.4, 4.3], [19.5, 6.35 - k * 2.54 + 0.4, 4.63], 0.02);
    s.at([11, 0, 0], [0, 0, 90], q => legged(q, 0, 0, 13, 7.4, 5.6, 0, 8, 1.27, false, 1.3));
    for (const y of [4.75, 0.15, -4.1]) s.at([-0.2, y, 0], [0, 0, 90], q => legged(q, 0, 0, 2.9, 1.4, 1.0, 0, 3, 0.95, false, 0.5));
    s.at([-7.6, 0, 0], [0, 0, 0], q => legged(q, 0, 0, 5.4, 5.2, 1.7, 0, 4, 1.27, false, 1.2));
    s.use(S.cream).box([-15.9, -9, 0], [-13.4, 9, 2], 0.1); s.use(S.black).box([-13.4, -9, 0.4], [-12.2, 9, 2.1], 0.1);   // the camera's socket, unused
    chip(s, -23.4, -1.1, 7.2, 7.2, 0.85);
    s.use(S.tin).box([-24.1, 5.4, 0], [-22.1, 7.1, 0.7], 0.1);
    ufl(s, -32.5, 6.42);
    s.use(S.white).box([-36.3, -3.6, 0], [-34.3, 3.4, 0.9], 0.08); s.use(S.red).box([-36.3, -2.5, 0.02], [-34.3, 0.9, 0.95], 0.08);
    crumbs(s, [[3.4, 3, 0], [3.4, 1.4, 0], [3.4, -0.6, 0], [3.4, -3.6, 1], [-3.8, 4, 1], [-4.3, 0.4, 0], [-4.3, -1, 0], [-11.2, 5.6, 0], [-17.5, 0.5, 1, 0.9], [-17.7, -5.6, 0, 0.9], [-19.6, 5.6, 1, 0.9],
      [-26, 4.9, 0, 0.9], [-27.3, 5, 0, 0.9], [-24, -7.0, 1, 0.9], [-29.4, -0.2, 1, 0.8], [-29.4, -1.3, 1, 0.8], [-29.4, -2.4, 1, 0.8], [-31.9, -0.2, 1, 0.8], [-31.9, -1.3, 1, 0.8], [-31.9, -2.4, 1, 0.8]]);
  }, s => {                                                                                    // x stays, y runs the other way
    s.at([29.9, 0, 1.68], [0, 90, 0], q => q.at([0, 0, 0], [0, 0, 90], usbC));
    for (const d of [-1, 1]) { s.use(S.dull).box([22.7, d * 6.8, 0], [27.3, d * 9.7, 2], 0.1); s.use(S.white).box([23.8, d * 9.7, 0.4], [26.2, d * 11.1, 1.6], 0.15); }
    legged(s, 0.7, 0, 7, 7, 1.4, 0, 12, 0.5, true, 1);
    s.use(S.tin).box([-8.2, -0.2, 0], [-5.7, 1.8, 0.6], 0.1); s.use(S.orange).box([9.6, -1, 0], [13, 1, 1.6], 0.2);
    s.use(S.tin).box([-27, -5.8, 0], [-21.6, 5.9, 1.4], 0.15);
    s.use(paint("#eef2f6", 0.3, 0, 0.15)).box([21.2, -5.2, 0], [22.8, -3.6, 0.9], 0.1);
    crumbs(s, [[14.2, 3.6, 1], [14.2, 1.9, 1], [14.2, -2, 1], [14.2, -3.8, 1], [8, 2.6, 0], [8, -2.6, 0], [-12, 1.6, 1], [-12, -1, 1], [23, 1.6, 0], [23, -1.4, 0], [26, 3, 1], [26, -3, 1]]);
  });
  const resistor = new Thing(new Shape().use(S.tin).box([-0.15, -0.26, 0], [1.2, 0.26, 0.34], 0.04).use(S.chip).box([0.18, -0.27, 0.02], [0.87, 0.27, 0.38], 0.04), { p: [-32.14, 1.62, 0], t: [0, 0, 180] });
  t.add(resistor);
  return Object.assign(t, { resistor, at: {
    rj45: [37.2, 0, 6], usb: [37.25, 0, -3.28], ufl: [-32.5, 6.42, 1.0], antenna: [-35.3, -0.8, 0.9], pin: n => [ethPin(ETH_A.indexOf(n)), -8.89, 0],
    gnd: [ethPin(17), -8.89, 0], boot: [25, -10.9, -2.6], reset: [25, 10.9, -2.6], poe: [19.1, 0, 4.6], chip: [-23.4, -1.1, 0.85] } });
}

/* The PoE module sits over the board, on its six-pin header and two screws. */
function poe() {
  const w = 37.5, h = 21, mid = 0;
  const t = board(roundRect(w, h, 0.5), 1.6, w, h, faces(w, h, 26, "#0c0e11", p => {
    p.traces(40, "#171b21", 31); for (let k = 0; k < 6; k++) { p.pad(w / 2 - 1.75, 6.35 - k * 2.54, 1.7, 0); p.text("1234+−"[k], w / 2 - 4, 6.35 - k * 2.54, 1.3); }
    for (const x of [-w / 2 + 1.7, w / 2 - 1.75]) for (const y of [-9.1, 9.1]) p.pad(x, y, 2.6, 1.6);
    p.text("PoE module", -11, 0, 2, { turn: 90 });
  }, p => p.traces(30, "#171b21", 12)), EDGE.black, s => {
    for (const y of [-9.1, 9.1]) s.use(S.black).rod([w / 2 - 1.75, y, 0], 1.8, 1.3);
    s.use(S.tin); for (let k = 0; k < 6; k++) s.rod([w / 2 - 1.75, 6.35 - k * 2.54, 0], 0.7, 0.8, { seg: 12 });
    chip(s, 5, 1, 5, 4.2, 1.6); chip(s, -8.5, -6, 5, 4.4, 1.2); s.use(S.orange).box([10.5, -4.5, 0], [13, -1.5, 1.8], 0.2);
    crumbs(s, [[9, 4, 0, 1.4], [9, 7, 0, 1.4, S.chip], [0, 5, 1, 1.2], [0, 2, 1, 1.2, S.chip], [-2, -5, 0, 1.3], [-4, 4, 0, 1.2], [-13, 6, 0, 1.3], [-13, -7, 1, 1.3]]);
  }, s => { s.use(paint("#8f7a3a", 0.5)).box([-12, -6.5, 0], [0, 6.5, 7.5], 0.4); s.use(S.dull).box([-14.5, -5.5, 0], [-12, 5.5, 6.5], 0.2); pins(s, w / 2 - 1.75, -6.35, 6, 0, 8.6, [0, 2.4]); });
  for (const y of [-9.1, 9.1]) t.kids[1].shape.use(S.black).rod([w / 2 - 1.75, y, -12.6], 1.1, 11, { seg: 14 });
  t.half = w / 2 - 1.75;
  return t;
}

/* ── Seeed XIAO ESP32S3: the simple hub ──────────────────────────────────────── */
function xiao() {
  const face = low => p => {
    p.traces(18, "#171b21", low + 3);
    for (let k = 0; k < 7; k++) for (const d of [-1, 1]) { p.box(d * 8, 7.6 - 2.54 * k, 1.9, 1.5, "#d6b268"); p.dot(d * 7.5, 7.6 - 2.54 * k, 0.85, "#0a0b0c"); }
    if (!low) { p.text("R", -7.2, 9.5, 1.1); p.text("B", 7.2, 9.5, 1.1); } else ["5V", "GND", "3V3"].forEach((n, k) => p.text(n, 4.6, 7.6 - 2.54 * k, 1.1));
  };
  const t = board(roundRect(17.8, 21, 2.2), 1.2, 17.8, 21, faces(17.8, 21, 48, "#0c0e11", face(0), face(1)), EDGE.black, s => {
    s.at([0, 5.1, 1.65], [-90, 0, 0], usbC);
    s.use(S.steel).box([-6.3, -7.2, 0], [6.2, 3.9, 2.3], 0.25); s.use(S.white).box([-5.9, -6.8, 2.28], [5.8, 3.5, 2.36], 0.02);
    ufl(s, -4.9, -9);
    s.use(S.cream).box([-1.8, -10.2, 0], [6.4, -7.9, 1], 0.1); s.use(S.dull).box([-1, -9.7, 0.1], [5.6, -8.4, 1.1], 0.05);
    for (const d of [-1, 1]) { s.use(S.tin).box([d * 6.2 - 0.8, 8.1, 0], [d * 6.2 + 0.8, 9.9, 0.7], 0.1); s.use(S.dull).rod([d * 6.2, 9, 0.6], 0.5, 0.25, { seg: 14 }); }
  });
  const label = document.createElement("canvas"); label.width = 468; label.height = 412 * 2;
  const g = label.getContext("2d"); g.fillStyle = "#e9e9e6"; g.fillRect(0, 0, 468, 824); g.fillStyle = "#26282b"; g.textAlign = "center";
  g.font = "700 74px -apple-system, 'Segoe UI', Roboto, Arial, sans-serif"; g.fillText("XIAO", 234, 150); g.font = "600 50px -apple-system, 'Segoe UI', Roboto, Arial, sans-serif"; g.fillText("ESP32S3", 234, 232);
  const sticker = new Shape().board(roundRect(11.7, 10.3, 0.3), 2.36, 2.4, 11.7, 10.3, S.white); sticker.picture = label;
  t.add(new Thing(sticker, { p: [-0.05, -1.65, 0] }));
  return Object.assign(t, { at: { usb: [0, 12.5, 1.65], ufl: [-4.9, -9, 1.0], boot: [6.2, 9, 0.9], reset: [-6.2, 9, 0.9] } });
}

/* ── Waveshare ESP32-P4-WIFI6-Touch-LCD-7B: the hub's display, seen from behind ─ */
const P1 = ["BAT", "GND", "3V3", "VO4", "GND", "IO46", "IO47", "IO48", "IO49", "IO50", "IO51", "IO52"];
function p4(screen) {
  const px = x => -82 + (x - 252) / 4.274, py = y => 48.5 - (y - 265) / 4.3;                   // from the drawing's pixels
  const four = [["I2C", 412, "SCL SDA GND VCC"], ["UART", 477.5, "TXD RXD GND VCC"], ["CAN", 541, "L H GND 5V"], ["RS485", 605.5, "B A GND 5V"]];
  const t = board(roundRect(164, 97, 2), 1.6, 164, 97, faces(164, 97, 12, "#0c2c50", p => {
    p.traces(170, "#113a63", 9); p.frame(px(767.5), py(486), 42, 60, 0.35);
    P1.forEach((n, k) => p.text(n, 28.1 + 2 * k, -37.3, 1.25, { turn: 90 }));
    ["3V3", "GND", "IO2", "IO3", "IO4", "IO5", "IO28", "IO29", "IO30", "IO31", "IO34", "IO35"].forEach((n, k) => p.text(n, px(439.5) - 11 + 2 * k, -37.3, 1.25, { turn: 90 }));
    for (const [n, y, legs] of four) { p.box(-70.5, py(y) + 7.6, 0.9 * n.length + 1.6, 2.2, "#dfe3e0"); p.text(n, -70.5, py(y) + 7.6, 1.5, { col: "#0c2c50", weight: 700 }); legs.split(" ").forEach((l, k) => p.text(l, -72.6, py(y) + 3 - 2 * k, 1.3, { align: "left" })); }
    p.text("USB-OTG", 69.3, py(478), 1.5, { turn: 90 }); p.text("USB", 69.3, py(557), 1.5, { turn: 90 }); p.text("USB TO UART", 71.3, py(620), 1.5, { turn: 90 });
    p.text("ESP32-P4-WIFI6-Touch-LCD-7B", px(560), py(595), 2.1); p.text("RESET", -75, py(310), 1.2, { turn: 90 }); p.text("BOOT", -75, py(351), 1.2, { turn: 90 }); p.text("ON  OFF", 76, py(329), 1.2, { turn: 90 });
  }, null), EDGE.blue, s => {
    for (const x of [-78, 78]) for (const y of [-44.5, 44.5]) s.use(S.steel).turn([x, y, 0], [[3, 0], [3, 5], [1.6, 5], [1.6, 1], [0, 1]], 24);
    s.at([39.1, -44.3, 0], null, q => jst(q, 12, 2, { h: 6, deep: 5.4 })); s.at([px(439.5), -44.3, 0], null, q => jst(q, 12, 2, { h: 6, deep: 5.4 }));
    for (const [, y] of four) s.at([-78.3, py(y), 0], [0, 0, 90], q => jst(q, 4, 2, { h: 6, deep: 5.4 }));
    s.use(S.steel).box([px(456), py(522), 0], [px(547), py(447), 3], 0.3);
    s.use(S.steel).box([px(796), py(334), 0], [px(850), py(290), 2.6], 0.3); s.use(S.dull).box([px(793), py(337), 0], [px(852), py(265), 0.8], 0.1);
    s.use(S.steel).box([px(582), py(668), 0], [px(650), py(612), 1.9], 0.2);
    s.at([68, py(479), 3.0], [0, 90, 0], q => q.at([0, 0, 0], [0, 0, 90], usbA));
    for (const y of [557.5, 622.5]) s.at([75.6, py(y), 1.7], [0, 90, 0], q => q.at([0, 0, 0], [0, 0, 90], usbC));
    s.use(S.dull).rod([px(327), py(318), 0], 7, 4.2); s.use(S.gold).box([px(322), py(352), 4], [px(332), py(282), 4.5], 0.1);
    s.use(S.dull).box([78.4, py(342), 0], [81.6, py(316), 3], 0.2); s.use(S.black).box([81.4, py(332), 1], [83.4, py(326), 2.2], 0.2);
    for (const y of [312, 352]) { s.use(S.tin).box([-82, py(y) - 2, 0], [-79, py(y) + 2, 1.6], 0.1); s.use(S.dull).box([-82.9, py(y) - 1, 0.4], [-81.8, py(y) + 1, 1.3], 0.1); }
    s.use(S.cream).box([px(555), py(394), 0], [px(651), py(362), 1.8], 0.15); s.use(S.cream).box([px(572), py(470), 0], [px(655), py(446), 1.8], 0.15); s.use(S.orange).box([px(581), py(504), 0.02], [px(649), py(470), 0.3], 0.05);
    s.use(S.tin).box([px(865), py(436), 0], [px(896), py(404), 3], 0.4); chip(s, px(915), py(415), 4.6, 4.6, 0.9); chip(s, px(494), py(302), 5, 5, 0.9); chip(s, px(497), py(386), 4, 4, 0.9);
    legged(s, px(360), py(540), 5, 4, 1.5, 0, 4, 1.27, false); legged(s, px(414), py(588), 5, 4, 1.5, 0, 4, 1.27, false); chip(s, px(383), py(588), 6, 9.5, 2.2); chip(s, px(661), py(560), 4, 4, 0.9);
    s.use(S.cream).box([px(377), py(298), 0], [px(417), py(268), 4], 0.2).box([px(694), py(296), 0], [px(729), py(276), 3.5], 0.2).box([px(873), py(279), 0], [px(899), py(266), 3], 0.2);
    const few = []; let r = 11; const rnd = () => (r = r * 16807 % 2147483647) / 2147483647;
    for (const [x0, x1, y0, y1, n] of [[445, 560, 275, 420, 46], [560, 655, 515, 590, 26], [750, 780, 270, 345, 12], [865, 905, 300, 400, 20], [865, 900, 530, 640, 16], [325, 440, 375, 400, 10], [325, 380, 480, 520, 10], [330, 370, 560, 655, 12], [525, 575, 600, 650, 10], [840, 880, 645, 675, 10]])
      for (let k = 0; k < n; k++) few.push([px(x0 + rnd() * (x1 - x0)), py(y0 + rnd() * (y1 - y0)), rnd() > 0.5, 0.9, rnd() > 0.45 ? S.tan : S.chip]);
    crumbs(s, few);
  }, null);
  const glass = new Shape().use(S.dull).box([-81, -48.4, -1.7], [81, 48.4, -6.2], 0.4).use(S.glass).box([-82.14, -49.58, -6.2], [82.14, 49.58, -7.6], 0.5);
  t.add(new Thing(glass));
  if (screen) { const s = new Shape().use(lit).board(roundRect(154.58, 86.42, 0.2), -7.75, -7.62, 154.58, 86.42, S.glass); s.picture = screenOf(screen); t.add(new Thing(s)); }
  return Object.assign(t, { at: {
    p1: k => [50.1 - 2 * (k - 1), -44.3, 4.8], p1mid: [39.1, -44.3, 6], rs485: k => [-78.3, py(605.5) + 3 - 2 * (k - 1), 4.8], rsMid: [-78.3, py(605.5), 6],
    uart: [83, py(622.5), 1.7], usb: [83, py(557.5), 1.7], otg: [82.1, py(479), 3], boot: [-82.5, py(352), 0.9], power: [83, py(329), 1.6] } });
}

/* ── Waveshare ESP32-S3-Touch-AMOLED-1.75: a mount's round screen, from behind ── */
const AM = ["IO18", "IO17", "IO16", "RXD", "TXD", "3V3", "GND", "VBUS"];
/* Three tiny pads in an L say which antenna its radio uses. The chip's line comes in at the corner,
   where this is; the built-in antenna is to the left, the antenna socket below. */
const AM_FLAT = [-17.2, 2.5, 0], MASK = paint("#1c5793", 0.45);
const amoledFlat = s => s.at(AM_FLAT, null, q => {
  const track = (a, b) => q.use(MASK).box([...a, 0], [...b, 0.012], 0), silk = (a, b) => q.use(S.white).box([...a, 0], [...b, 0.014], 0);
  track([-0.07, 0], [0.07, 2.63]); track([-0.07, 2.49], [5.2, 2.63]);                       // from the chip
  track([-3.2, -0.07], [-0.65, 0.07]); track([-0.07, -7], [0.07, -0.6]); track([-0.07, -7.07], [0.5, -6.93]);
  crumbs(q, [[0, 2.25, 1, 0.45], [1.13, 2.25, 1, 0.45], [2.4, 2.1, 0, 0.45, S.chip], [3.77, 2.25, 1, 0.45, S.chip], [2.4, 0.8, 0, 0.45], [2.4, -0.2, 0, 0.45], [2.4, -1.3, 0, 0.75], [2.4, -2.35, 0, 0.45], [2.4, -3.2, 0, 0.45]]);
  for (const [x, y] of [[0, 0], [-0.65, 0], [0, -0.6]]) q.use(S.tin).box([x - 0.17, y - 0.17, 0], [x + 0.17, y + 0.17, 0.03], 0.01);
  silk([-1.05, 0.28], [-0.72, 0.36]); silk([-1.05, -0.36], [-0.97, 0.36]); silk([-1.05, -0.36], [-0.72, -0.28]);
  silk([0.12, 0.28], [0.37, 0.36]); silk([0.29, 0.05], [0.37, 0.36]); silk([-0.37, -0.99], [0.37, -0.91]); silk([-0.37, -0.99], [-0.29, -0.7]); silk([0.29, -0.99], [0.37, -0.7]);
});
function amoled(screen) {
  const px = x => (x - 605) / 11.56, py = y => (418 - y) / 11.56;
  const t = board(ring(23, 90), 1.2, 46, 46, faces(46, 46, 26, "#0c2d54", p => {
    p.traces(70, "#123e6e", 21);
    AM.forEach((n, k) => p.text(n, -8.89 + 2.54 * k, -16.4, 0.98)); p.text("ESP32-S3-Touch-AMOLED-1.75", 0, -14.9, 1.25);
    p.text("BOOT", px(372), py(516), 1.05); p.text("PWR", px(372), py(316), 1.05); p.text("GPS", px(765), py(475), 1.0);
  }, null), EDGE.blue, s => {
    s.at([16.2, 0, 1.7], [0, 90, 0], q => q.at([0, 0, 0], [0, 0, 90], usbC));
    s.use(S.dull).box([-10.2, -20, 0], [10.2, -17.4, 3.5], 0.1); s.use(S.hole); AM.forEach((_, k) => s.box([-8.89 + 2.54 * k - 0.38, -19.08, 3.2], [-8.89 + 2.54 * k + 0.38, -18.32, 3.53], 0.02));
    chip(s, px(507), py(398), 7.2, 7.2, 0.85); chip(s, px(688), py(331), 4.6, 4.6, 0.8); chip(s, px(700), py(430), 5.4, 5.4, 0.8); chip(s, px(593), py(418), 2.6, 3.4, 0.9); chip(s, px(529), py(574), 2.8, 2.8, 0.8);
    s.at([px(519), py(510), 0], [0, 0, 90], q => legged(q, 0, 0, 5.3, 4.8, 1.6, 0, 7, 0.75, false, 1)); s.at([px(609), py(262), 0], null, q => legged(q, 0, 0, 2.8, 2.7, 1, 0, 4, 0.65, false, 0.9));
    ufl(s, px(433), py(470)); ufl(s, px(767), py(512));
    s.use(S.white).box([px(345), py(447), 0], [px(369), py(379), 0.8], 0.08); s.use(S.red).box([px(344.5), py(440), 0.02], [px(369.5), py(399), 0.86], 0.08);
    for (const [x, y, a] of [[405, 282, -34], [405, 551, 34]]) s.at([px(x), py(y), 0], [0, 0, a + 90], q => { q.use(S.tin).box([-2, -1.3, 0], [2, 1.3, 1.5], 0.15); q.use(S.white).box([-1, 1.2, 0.3], [1, 2.3, 1.2], 0.15); });
    for (const x of [532, 692]) s.at([px(x), py(210), 0], null, q => jst(q, 2, 1.25, { h: 2.6, deep: 3.6, pin: 0.3, wall: 0.5, side: 2.6 }));
    for (const [x, y] of [[0, 20.5], [-13.75, -14.7], [13.75, -14.7]]) s.use(S.gold).turn([x, y, 0], [[1.75, 0], [1.75, 3.5], [1.0, 3.5], [1.0, 0.6], [0, 0.6]], 20);
    for (const [x, y, a] of [[818, 288, -30], [814, 558, 30]]) s.at([px(x), py(y), 0], [0, 0, a], q => q.use(S.tin).box([-1.5, -1.9, 0], [1.5, 1.9, 1], 0.15));
    s.use(S.tin).box([px(449), py(320), 0], [px(484), py(288), 0.7], 0.1); s.use(S.orange).box([px(634), py(412), 0], [px(660), py(375), 1.8], 0.3);
    const few = []; let r = 5; const rnd = () => (r = r * 16807 % 2147483647) / 2147483647;
    for (const [x0, x1, y0, y1, n] of [[555, 655, 300, 325, 9], [635, 740, 300, 380, 18], [640, 660, 400, 470, 7], [650, 735, 490, 580, 16], [425, 470, 510, 540, 5], [800, 855, 485, 515, 6]])
      for (let k = 0; k < n; k++) few.push([px(x0 + rnd() * (x1 - x0)), py(y0 + rnd() * (y1 - y0)), rnd() > 0.5, 0.75, rnd() > 0.4 ? S.tan : S.chip]);
    crumbs(s, few); amoledFlat(s);
  }, null);
  const resistor = new Thing(new Shape().use(S.tin).box([-0.15, -0.15, 0.02], [0.8, 0.15, 0.24], 0.03).use(S.chip).box([0.12, -0.16, 0.03], [0.53, 0.16, 0.27], 0.03), { p: AM_FLAT, t: [0, 0, 180] });
  t.add(resistor);
  const back = new Shape().use(S.dull).rod([0, 0, -6.2], 22.6, 5, { seg: 80, e: 0.3 }).use(S.glass).rod([0, 0, -7.65], 24.48, 1.5, { seg: 96, e: 0.6 });
  t.add(new Thing(back));
  if (screen) { const s = new Shape().use(lit).board(ring(21.88, 90), -7.78, -7.67, 43.76, 43.76, S.glass); s.picture = screenOf(screen); t.add(new Thing(s)); }
  return Object.assign(t, { resistor, flat: AM_FLAT, at: { usb: [23.8, 0, 1.7], ufl: [px(433), py(470), 1], gps: [px(767), py(512), 1], boot: [px(385), py(556), 1], pin: n => [-8.89 + 2.54 * AM.indexOf(n), -18.7, 3.5], head: [0, -18.7, 3.5] } });
}

/* ── PJRC Teensy 4.1, lying with its USB end at +y as on the mount's board ───── */
const TEENSY_L = ["GND", ..."0 1 2 3 4 5 6 7 8 9 10 11 12 3V 24 25 26 27 28 29 30 31 32".split(" ")], TEENSY_R = "5V GND 3V 23 22 21 20 19 18 17 16 15 14 13 GND 41 40 39 38 37 36 35 34 33".split(" ");
function teensy() {
  const t = board(roundRect(17.78, 60.96, 0.4), 1.57, 17.78, 60.96, faces(17.78, 60.96, 30, "#175a34", p => {
    p.traces(60, "#1d6a3f", 3);
    for (let k = 0; k < 24; k++) { const y = 29.21 - 2.54 * k; p.pad(-7.62, y, 1.65, 1); p.pad(7.62, y, 1.65, 1); p.text(TEENSY_L[k], -5.9, y, 1.05); p.text(TEENSY_R[k], 5.9, y, 1.05); }
    for (let k = 0; k < 5; k++) { p.pad(-4.57, 22.9 - 2.54 * k, 1.5, 0.9); p.pad(-5.08 + 2.54 * k, -16.5, 1.5, 0.9); }
    for (let k = 0; k < 6; k++) p.pad(k % 2 ? 1.2 : 3.2, 17.3 - 2 * (k >> 1), 1.3, 0.8);
  }, null), EDGE.green, s => {
    s.at([0, 25.6, 1.3], [-90, 0, 0], microB);
    chip(s, 0, 2.1, 12, 12, 1.3); chip(s, 4, 21.7, 3.9, 3.9, 0.8); chip(s, 4, 11.2, 3.6, 3.6, 0.8); chip(s, -1.4, 18.2, 2.5, 2.5, 0.8); legged(s, -1.3, 14, 2.9, 1.7, 1, 0, 3, 0.95, false, 0.6); legged(s, -1, 22.4, 2.9, 1.4, 1, 0, 2, 1.9, false, 0.6);
    s.use(S.tan).box([-4.2, 9, 0], [-0.2, 11, 1.4], 0.1); s.use(S.tin).box([1.6, -8.9, 0], [4.9, -6.6, 0.7], 0.1).box([2.4, -13.9, 0], [4, -10.6, 0.7], 0.1);
    chip(s, -4.1, -10.9, 3.9, 3.9, 0.8); s.use(S.tin).box([-5.9, -7.5, 0], [-3.4, -5.6, 1.2], 0.15);
    s.use(S.tin).box([-1.6, -14.35, 0], [1.6, -10.55, 1.8], 0.15); s.use(paint("#eadfb8", 0.4)).box([-1.1, -13.7, 1.7], [1.1, -11.2, 2.5], 0.25);      // the button
    s.use(paint("#a79a90", 0.3, 1)).box([-5.9, -29.6, 0], [5.9, -18.9, 1.7], 0.15);
    crumbs(s, [[6, 9, 0, 0.8], [-3.5, -4.6, 1, 0.8], [0.4, -5.6, 1, 0.9], [0.4, -7, 1, 0.9], [2, -9.8, 0, 0.8], [-1.9, 24.8, 1, 0.9], [-4.2, 7.4, 0, 0.8]]);
  }, null);
  return Object.assign(t, { at: { usb: [0, 31.2, 1.3], button: [0, -12.45, 2.5], chip: [0, 2, 1.3], sd: [0, -25, 1.7] },
    legs: new Thing(new Shape().at([0, 0, 0], null, s => { for (const x of [-7.62, 7.62]) pins(s, x, -29.21, 24, -11.5, 1.2, [-4.1, -1.6]); })) });
}

/* A stepper driver: the chip's side down, a heat sink on top.  The pins are where the mount's
   copper wants them: VM and EN at one end, GND and DIR at the other. */
const DRV = ["GND VIO B2 B1 A1 A2 GND VM".split(" "), "DIR STEP CLK TX RX MS2 MS1 EN".split(" ")];
function driver() {
  const t = board(roundRect(15.24, 20.32, 0.3), 1.6, 15.24, 20.32, faces(15.24, 20.32, 30, "#14161a", p => { p.traces(24, "#20242b", 8);
    for (let k = 0; k < 8; k++) for (const d of [0, 1]) { const x = d ? 6.35 : -6.35, y = 8.89 - 2.54 * k, n = DRV[d][k]; p.pad(x, y, 1.6, 0.9); p.text(n, x + (d ? -1.1 : 1.1), y, 0.95, { align: d ? "right" : "left", col: n === "VM" ? "#ffd75e" : "#e3e6e2" }); } }, null), EDGE.black, s => {
    s.use(paint("#2d62b0", 0.38, 0.75)); for (let k = 0; k < 5; k++) s.box([-2.4, -5.2 + k * 2.3, 0], [2.4, -4.2 + k * 2.3, 6.5], 0.1); s.box([-2.4, -5.2, 0], [2.4, 5, 1.8], 0.1);
    for (const x of [-6.35, 6.35]) pins(s, x, -8.89, 8, -11.5, 1.2, [-4.1, -1.6]);
  }, null);
  return t;
}

/* ── the mount's own circuit board ───────────────────────────────────────────── */
const PCB_W = 71.12, PCB_H = 74.676, at = (x, y) => [x - PCB_W / 2, y - PCB_H / 2];            // from the fabrication files' corner
const JACKS = { pan: [66.04, 60.33], tilt: [66.04, 45.09], slide: [66.04, 29.21], zoom: [66.04, 14.61], comms: [7.49, 22.86], lanc: [7.62, 13.97], fan: [8.91, 37.47], out5: [8.91, 29.85], out12: [7.58, 59.69], in12: [8.89, 46.28] };
function mountBoard(picture) {
  const c = document.createElement("canvas"); c.width = picture ? picture.width : 64; c.height = 2 * (picture ? picture.height : 64);
  const g = c.getContext("2d"); g.fillStyle = "#103e28"; g.fillRect(0, 0, c.width, c.height); if (picture) g.drawImage(picture, 0, 0);
  const plate = new Shape().board(roundRect(PCB_W, PCB_H, 0.3), -1.6, 0, PCB_W, PCB_H, EDGE.green); plate.picture = c;
  const t = new Thing(plate);
  const can = (s, x, y, turned) => s.at([...at(x, y), 0], [0, 0, turned ? 90 : 0], q => { q.use(paint("#1e2430", 0.4)).rod([0, 0, 0.3], 3.1, 7.4, { e: 0.4 }); q.use(S.tin).rod([0, 0, 7.6], 2.6, 0.15); q.use(paint("#aeb6c2", 0.4)).box([-3.14, -1, 1], [-2.5, 1, 7.2], 0.1); });
  const res = (s, x, y) => s.at([...at(x, y), 1.2], [90, 0, 0], q => { q.use(S.tin).rod([0, 0, -3.8], 0.3, 7.6, { seg: 8 }); q.use(paint("#5f93b4", 0.45)).turn([0, 0, -2.6], [[0, 0], [0.8, 0.1], [1.1, 0.5], [1.1, 1.3], [0.92, 1.6], [0.92, 3.6], [1.1, 3.9], [1.1, 4.7], [0.8, 5.1], [0, 5.2]], 16);
    for (const [z, col] of [[1.7, "#5a3a1e"], [2.3, "#111111"], [2.9, "#111111"]]) q.use(paint(col, 0.5)).rod([0, 0, -2.6 + z], 0.96, 0.3, { seg: 16, e: 0.02 }); });
  t.low = new Thing(new Shape().at([0, 0, 0], null, s => {                                       // what sits under the boards that plug in
    can(s, 20.96, 44.2); can(s, 20.96, 6.35); for (const y of [64.39, 47.63, 30.86, 13.97]) can(s, 41.27, y, 1);
    for (const y of [44.68, 33.66, 22.23, 10.79]) res(s, 26.67, y); res(s, 23.5, 22.23);
    s.at([...at(7.44, 54.23), 1.6], [0, 90, 0], q => { q.use(S.tin).rod([0, 0, -5], 0.4, 10, { seg: 10 }); q.use(S.black).rod([0, 0, -2.6], 1.35, 5.2, { seg: 20 }); q.use(S.grey).rod([0, 0, -2.2], 1.38, 0.8, { seg: 20, e: 0.02 }); });
  }));
  t.reg = new Thing(new Shape().at([...at(22.86, 62.6), 0], null, s => { s.use(S.dull).box([-4.5, -7.2, 0.6], [4.5, 7.3, 7.4], 0.3); s.use(S.tin); for (const x of [-2.54, 0, 2.54]) s.box([x - 0.3, 5.1, -1.2], [x + 0.3, 5.6, 1], 0.05); s.use(paint("#d7dadd", 0.5)).box([-3.2, -3.5, 7.38], [3.2, 2.5, 7.44], 0.02); }));
  t.strips = new Thing(new Shape().at([...at(0, 0), 0], null, s => { strip(s, 15.24, 6.35, 24); strip(s, 30.48, 6.35, 24);
    for (const y of [62.48, 45.72, 28.96, 12.19]) for (const d of [-6.35, 6.35]) s.at([46.36, y + d, 0], [0, 0, 90], q => strip(q, 0, -8.89, 8)); }));
  t.jacks = new Thing(new Shape().at([0, 0, 0], null, s => {
    for (const k of ["pan", "tilt", "slide", "zoom"]) s.at([...at(...JACKS[k]), 0], [0, 0, 90], q => q.at([0, 0, 0], [0, 0, 0], r => jst(r, 4, 2.54, { h: 7, colour: S.white })));
    for (const k of ["comms", "lanc"]) s.at([...at(...JACKS[k]), 0], null, q => jst(q, 4, 2.54, { h: 7, colour: S.white }));
    s.at([...at(...JACKS.out12), 0], [0, 0, 180], q => jst(q, 3, 2.5, { h: 7, colour: S.white }));
    for (const k of ["fan", "out5"]) s.at([...at(...JACKS[k]), 0], [0, 0, 180], q => jst(q, 2, 2.5, { h: 7, colour: S.white }));
    s.at([...at(...JACKS.in12), 0], [0, 0, 90], q => { q.use(S.green).box([-5.1, -4, 0], [5.1, 4, 8], 0.3).box([-5.1, -2.6, 8], [5.1, 2.6, 10], 0.3);
      for (const x of [-2.54, 2.54]) { q.use(S.hole).rod([x, 0, 9.6], 1.9, 0.42, { seg: 20, e: 0.02 }); q.use(S.steel).rod([x, 0, 9.5], 1.6, 0.4, { seg: 18 }); q.use(S.hole).box([x - 1.5, -0.25, 9.8], [x + 1.5, 0.25, 9.95], 0.02).box([x - 1.7, 3.9, 1], [x + 1.7, 4.05, 5], 0.02); } });
  }));
  t.add(t.low, t.reg, t.strips, t.jacks);
  return Object.assign(t, { at: { jack: (k, z = 6.2) => [...at(...JACKS[k]), z], xy: at, teensy: [...at(22.86, 35.56), 12.6], driver: k => [...at(46.36, { pan: 62.48, tilt: 45.72, slide: 28.96, zoom: 12.19 }[k]), 12.6] } });
}

/* ── plugs, antennas and the things around the boards ────────────────────────── */
/* Each plug points to -z: it goes in downwards, and its lead leaves at the top. */
const plugC = (colour = S.rubber) => new Shape().at([0, 0, 0], null, s => { const o = roundRect(8.25, 2.4, 1.15);
  const sh = (r, z0, z1, m) => { s.use(m); r.forEach((p, k) => { const q = r[(k + 1) % r.length], l = Math.hypot(q[0] - p[0], q[1] - p[1]) || 1, n = [(q[1] - p[1]) / l, (p[0] - q[0]) / l, 0]; s.quad(s.v([...p, z0], n), s.v([...q, z0], n), s.v([...q, z1], n), s.v([...p, z1], n)); });
    for (const [z, d] of [[z0, -1], [z1, 1]]) { const c = s.v([0, 0, z], [0, 0, d]), e = r.map(p => s.v([...p, z], [0, 0, d])); e.forEach((a, k) => s.i.push(c, a, e[(k + 1) % e.length])); } };
  sh(o, -6.4, 0, S.steel); sh(roundRect(11.4, 6.2, 2.4), 0, 17, colour); sh(roundRect(9.4, 5, 2.2), 17, 20, colour); s.rod([0, 0, 20], 2.5, 5, { top: 1.9 }); });
const plugMicro = () => new Shape().use(S.steel).box([-3.4, -0.9, -5], [3.4, 0.9, 0], 0.25).use(S.rubber).box([-5.2, -3.4, 0], [5.2, 3.4, 15], 1).rod([0, 0, 15], 2.5, 5, { top: 1.8 });
const plugA = () => new Shape().use(S.steel).box([-6, -2.25, -12], [6, 2.25, 0], 0.2).use(S.rubber).box([-7.8, -4, 0], [7.8, 4, 18], 1).rod([0, 0, 18], 2.8, 6, { top: 2 });
const plugRJ = (boot = S.blue) => new Shape().use(S.clear).box([-5.85, -4, -11], [5.85, 4, 4], 0.3).box([-3, 4, -8], [3, 5.6, 2], 0.2).use(S.gold).box([-4, -4.1, -10.8], [4, -3, -9], 0.05).use(boot).box([-5.6, -3.9, 3], [5.6, 3.9, 13], 1).rod([0, 0, 13], 3.2, 7, { top: 2.7 });
const plugUfl = () => new Shape().use(S.gold).rod([0, 0, -0.7], 1.35, 1.3, { seg: 24, e: 0.15 }).box([0, -0.9, -0.5], [3.6, 0.9, 0.5], 0.2);
/* The white housing on a lead's end, for n wires. */
const plugJST = (n, pitch, h = 6.4, deep = 4) => new Shape().use(S.white).box([-(n - 1) * pitch / 2 - 1.5, -deep / 2, -4.2], [(n - 1) * pitch / 2 + 1.5, deep / 2, h - 4.2], 0.25).at([0, 0, h - 4.3], null, s => { s.use(S.hole); for (let k = 0; k < n; k++) s.box([(k - (n - 1) / 2) * pitch - 0.7, -0.7, 0], [(k - (n - 1) / 2) * pitch + 0.7, 0.7, 0.14], 0.02); });
/* The threaded socket that goes through a case's wall, pointing to +z, and its nut. */
const sma = () => new Shape().use(S.gold).rod([0, 0, -7], 2.1, 6, { seg: 20 }).turn([0, 0, -1.2], [[0, 0], [4.6, 0], [4.6, 1.4], [0, 1.4]], 6).at([0, 0, 0.2], null, s => { for (let k = 0; k < 9; k++) s.turn([0, 0, 0], [[2.85, k], [3.15, k + 0.45], [2.85, k + 0.9]], 24); s.turn([0, 0, 0], [[2.85, 0], [2.85, 9.2], [1.9, 9.2], [1.9, 4]], 24); });
const nut = () => new Shape().use(S.gold).turn([0, 0, 0], [[3.2, 0], [4.6, 0], [4.6, 1.8], [3.2, 1.8]], 6);
const whip = (l = 108) => new Shape().use(S.gold).turn([0, 0, -6.5], [[3.3, 0], [4, 0], [4, 6], [3.3, 6]], 8).use(S.rubber).rod([0, 0, -0.6], 4.9, 11, { e: 0.5 }).turn([0, 0, 10.4], [[4.9, 0], [4.7, 4], [4.7, 12], [4.1, l * 0.55], [3.4, l - 14], [2.9, l - 11.5], [0, l - 10.6]], 26);
/* The same antenna with its knee bent: it is screwed on along z, and its rod stands up along y. */
const whipBent = (l = 84) => new Shape().use(S.gold).turn([0, 0, -6.5], [[3.3, 0], [4, 0], [4, 6], [3.3, 6]], 8).use(S.rubber).rod([0, 0, -0.6], 4.9, 8, { e: 0.5 }).rod([0, 0, 7.2], 4.2, 11, { e: 0.4 })
  .box([-3.5, -4.4, 17], [3.5, 4.4, 25.6], 1.4).at([0, 3.6, 21.3], [-90, 0, 0], s => s.turn([0, 0, 0], [[4.2, 0], [4.1, 9], [3.6, 15], [3.3, l - 15], [2.9, l - 14], [2.9, l - 12.8], [3.3, l - 12], [3.2, l - 2.4], [2.2, l - 0.6], [0, l]], 26));
/* A panel lead's far end: the socket in the case's wall, opening towards +z. */
const panelRJ = () => new Shape().use(S.black).box([-13.5, -8.3, -3], [13.5, 8.3, 0], 0.6).at([0, -6.6, -17], null, rj45);
const panelC = () => new Shape().use(S.rubber).box([-11, -5, -2.5], [11, 5, 0], 0.8).box([-6, -4, -16], [6, 4, -2.5], 0.8).at([0, 0, -6.9], null, usbC).use(S.steel).rod([-8.4, 0, -0.2], 1.6, 1.2, { seg: 18 }).rod([8.4, 0, -0.2], 1.6, 1.2, { seg: 18 });

/* An 80 mm fan, blowing along z, its middle at 0. */
const fan = () => new Shape().at([0, 0, -12.5], null, s => {
  s.use(S.dull); for (const [a, b] of [[[-40, -40, 0], [40, -37.6, 25]], [[-40, 37.6, 0], [40, 40, 25]], [[-40, -40, 0], [-37.6, 40, 25]], [[37.6, -40, 0], [40, 40, 25]]]) s.box(a, b, 0.6);
  for (const x of [-35.75, 35.75]) for (const y of [-35.75, 35.75]) s.rod([x, y, 0], 4.2, 25, { seg: 20 });
  s.turn([0, 0, 0], [[38.2, 0], [37.4, 0], [37.4, 25], [38.2, 25]], 60); s.rod([0, 0, 2], 16, 21, { seg: 40, e: 1.2 });
  for (let k = 0; k < 4; k++) s.at([0, 0, 1.5], [0, 0, 45 + 90 * k], q => q.box([14, -1.6, 0], [46, 1.6, 2.4], 0.3));
  for (let k = 0; k < 7; k++) s.at([0, 0, 12.5], [0, 0, k * 360 / 7], q => q.at([26, 0, 0], [0, 38, 0], r => r.at([0, 0, 0], [38, 0, 0], v => v.box([-11, -11, -0.7], [10, 11, 0.7], 0.4)))); });

const motor = (w, l, round, shaft = 20) => new Shape().at([0, 0, 0], null, s => {
  if (round) s.use(S.dull).rod([0, 0, -l], w / 2, l, { seg: 44, e: 0.6 }).use(S.rubber).box([-4.6, -w / 2 - 1.8, -l + 2.6], [4.6, -w / 2 + 3, -l + 7.4], 0.8);
  else { s.use(S.dull).box([-w / 2, -w / 2, -l + 9], [w / 2, w / 2, -9], 0.5); s.use(S.tin).box([-w / 2, -w / 2, -l], [w / 2, w / 2, -l + 9], 2).box([-w / 2, -w / 2, -9], [w / 2, w / 2, 0], 2); }
  s.use(S.steel).rod([0, 0, 0], 11, 2, { seg: 36 }).rod([0, 0, 2], 2.5, shaft, { seg: 20 }); if (!round) s.use(S.white).box([-8, -w / 2 - 5, -l + 2], [8, -w / 2, -l + 8], 0.3); });

/* ── what stands around them ─────────────────────────────────────────────────── */
/* A flat thing with a lit picture on its top: a phone, a monitor. */
function slab(image, w, h, deep, round, rim = 3, body = S.dull) {
  const back = new Shape().use(body).board(roundRect(w, h, round), -deep, -0.2, w, h, body), c = document.createElement("canvas"), t = new Thing(new Shape().use(body));
  back.picture = (() => { const k = document.createElement("canvas"); k.width = k.height = 4; const g = k.getContext("2d"); g.fillStyle = "#17191d"; g.fillRect(0, 0, 4, 4); return k; })();
  c.width = image.width; c.height = 2 * image.height; c.getContext("2d").drawImage(image, 0, 0);
  const s = new Shape().use(lit).board(roundRect(w - 2 * rim, h - 2 * rim, Math.max(0.3, round - rim)), -0.2, 0, w - 2 * rim, h - 2 * rim, S.glass); s.picture = c;
  return t.add(new Thing(back), new Thing(s));
}
/* A laptop, seen from -y; its hinge at y = 120. */
function laptop(image) {
  const t = new Thing(new Shape().use(S.grey).box([-184, -122, 0], [184, 124, 13], 3).use(S.black).box([-160, -22, 12.6], [160, 92, 13.3], 1).use(S.dull).box([-52, -108, 12.6], [52, -38, 13.3], 1)), lid = slab(image, 368, 236, 7, 7, 6);
  const keys = new Shape().use(paint("#2a2e35", 0.6)); for (let r = 0; r < 5; r++) for (let k = 0; k < 14; k++) keys.box([-155 + k * 22.3, -18 + r * 22, 13.2], [-136 + k * 22.3, 0.5 + r * 22, 14.4], 0.5);
  lid.t = [74, 0, 0]; lid.p = [0, 122 + 118 * Math.cos(74 * RAD), 13 + 118 * Math.sin(74 * RAD)]; t.screen = lid; return t.add(lid, new Thing(keys));
}
/* A cinema camera with its lens, seen from behind when it points to +y; its middle at 0. */
function camera() {
  const t = new Thing(new Shape().at([0, 0, 0], null, s => {
    s.use(S.dull).box([-89, -30, -48], [89, 14, 40], 9).box([-34, -24, 36], [34, 12, 50], 6).box([52, 6, -44], [89, 34, 38], 10);
    s.use(S.black).box([-70, -31.4, -34], [44, -29, 32], 1.5); s.use(S.grey); for (let k = 0; k < 4; k++) s.box([58, -31, -30 + 16 * k], [70, -29.4, -22 + 16 * k], 0.6);
    s.at([-6, 14, 0], [-90, 0, 0], q => { q.use(S.steel).rod([0, 0, 0], 36, 5, { seg: 48, e: 0.6 }); q.use(S.black).rod([0, 0, 5], 33, 26, { seg: 48, e: 1 }).rod([0, 0, 31], 35.5, 20, { seg: 60, e: 1 }).rod([0, 0, 51], 32, 24, { seg: 48, e: 1 }); q.use(S.glass).rod([0, 0, 75], 27, 0.6, { seg: 48, e: 0.2 }); }); }));
  return t;
}
/* A game controller, held from -y. */
const gamepad = () => new Thing(new Shape().at([0, 0, 15], null, s => {
  s.use(S.clear).box([-58, -22, -13], [58, 32, 12], 11); for (const d of [-1, 1]) s.at([d * 57, 2, -1], [72, 0, d * 20], q => q.rod([0, 0, -26], 19, 30, { seg: 36, e: 8 }).rod([0, 0, 2], 18, 52, { seg: 36, e: 11, top: 13 }));
  s.use(S.dull).box([-27, 2, 11], [27, 29, 13], 1);
  for (const d of [-1, 1]) s.use(S.dull).rod([d * 25, -9, 9], 11, 4, { seg: 32, e: 0.8 }).rod([d * 25, -9, 12], 5, 6, { seg: 20 }).rod([d * 25, -9, 17], 9, 3, { seg: 32, e: 1 });
  s.box([-62, 12, 11], [-44, 18, 15], 1).box([-56, 6, 11], [-50, 24, 15], 1); for (const [x, y] of [[53, 23], [53, 7], [45, 15], [61, 15]]) s.rod([x, y, 11], 3.6, 4, { seg: 20, e: 0.6 }); }));
/* A small network switch: five sockets towards -y. */
const netSwitch = () => new Thing(new Shape().use(S.dull).box([-62, -34, 0], [62, 40, 27], 2.5).use(S.green).box([-57, -34.3, 21.5], [-55, -33.9, 23], 0.1)
  .at([0, -18.4, 11.5], [90, 0, 0], s => { for (let k = 0; k < 5; k++) s.at([-44 + 22 * k, 0, 0], null, rj45); }));

return { S, WIRE, slab, laptop, camera, gamepad, netSwitch, lit, screenOf, faces, fan, eth, poe, xiao, p4, amoled, teensy, driver, mountBoard, plugC, plugMicro, plugA, plugRJ, plugUfl, plugJST, sma, nut, whip, whipBent, panelRJ, panelC, motor, legged, chip, jst, usbC, rj45, ethPin, ETH_A, P1, AM, JACKS };
})();
