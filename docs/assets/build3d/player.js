/* Shows the chapters: on the manual's page, and (without the page around it) for the videos. */
"use strict";
window.BUILD3D = (() => {
const { Stage, project, clamp, RAD } = B3D;
const ORDER = [["overview", "The whole rig"], ["simple", "Simple hub"], ["wired", "Wired hub"], ["display", "Display"], ["satellite", "Satellite"], ["mount", "Mount"], ["flashing", "Flashing"]];

/* The names of the parts, drawn over the picture: a dot, a thin line, and the text.
   scale: how much larger than in a film the letters are, for a small picture. */
function write(g, w, h, scene, cam, t, scale = 1) {
  const px = h / 1080 * scale, off = h / 1080 * (1 + (scale - 1) * 0.4), placed = [];
  g.lineJoin = "round";
  for (const [from, to, where, text, more, dx, dy] of scene.labels) {
    const a = SCENES.during(t, from, to, 0.4);
    if (a <= 0) continue;
    const [x0, y0, z] = project(cam, w / h, where[0].where(where[1]));
    if (z < 1) continue;
    const grow = SCENES.ease(a), x = x0 * w, y = y0 * h, big = 31 * px, small = 23 * px, face = '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif';
    const typed = text.startsWith("$ "), say = typed ? text.slice(2) : text, first = typed ? `600 ${big * 0.9}px ui-monospace, "SF Mono", Menlo, Consolas, monospace` : `650 ${big}px ${face}`;
    g.font = first; let tw = g.measureText(say).width;
    g.font = `450 ${small}px ${face}`; if (more) tw = Math.max(tw, g.measureText(more).width);
    const pad = 15 * px, bw = tw + 2 * pad, bh = (more ? 78 : 50) * px, edge = 22 * h / 1080;
    const bx = clamp(x + dx * off - (dx < 0 ? bw : 0), edge, Math.max(edge, w - bw - edge)), room = Math.max(edge, h - bh - edge);
    let by = clamp(y + dy * off - bh / 2, edge, room);
    for (const q of placed) if (bx < q[0] + q[2] && q[0] < bx + bw && by < q[1] + q[3] && q[1] < by + bh) by = clamp(dy < 0 ? q[1] - bh - 6 * px : q[1] + q[3] + 6 * px, edge, room);
    placed.push([bx, by, bw, bh]);
    const ex = clamp(x, bx, bx + bw), ey = clamp(y, by, by + bh);
    g.globalAlpha = a; g.strokeStyle = "rgba(0,0,0,.45)"; g.lineWidth = 5 * px;
    const line = () => { g.beginPath(); g.moveTo(x, y); g.lineTo(x + (ex - x) * grow, y + (ey - y) * grow); g.stroke(); };
    line(); g.strokeStyle = "#dbe8f6"; g.lineWidth = 2.2 * px; line();
    g.fillStyle = "#fff"; g.beginPath(); g.arc(x, y, 5.5 * px, 0, 7); g.fill();
    g.globalAlpha = a * a; g.fillStyle = "rgba(13,18,25,.86)"; g.beginPath(); g.roundRect(bx, by, bw, bh, 9 * px); g.fill();
    g.strokeStyle = "rgba(120,150,185,.38)"; g.lineWidth = 1.3 * px; g.stroke();
    g.textBaseline = "middle"; g.textAlign = "left"; g.fillStyle = typed ? "#9fe08c" : "#f3f7fb"; g.font = first; g.fillText(say, bx + pad, by + (more ? 27 : 25.5) * px);
    if (more) { g.fillStyle = "#a9bace"; g.font = `450 ${small}px ${face}`; g.fillText(more, bx + pad, by + 57 * px); }
    g.globalAlpha = 1;
  }
}

/* One moment of a chapter.  turn: how far the viewer has dragged it round.  A picture that is
   less wide than a film shows as much from left to right, and more above and below. */
function shoot(stage, scene, t, { times = 1, blur = 0, turn = [0, 0], keep = 0, few } = {}) {
  const cam = {}, aspect = stage.size[0] / stage.size[1];
  const at = k => {
    const now = clamp(t + (k - 0.5) * blur, 0, scene.seconds);
    scene.pose(now);
    const c = scene.cam(now), yaw = (c.yaw + turn[0]) * RAD, pitch = clamp(c.pitch + turn[1], 3, 88) * RAD, d = c.dist;
    const eye = B3D.add(c.at, [d * Math.cos(pitch) * Math.sin(yaw), -d * Math.cos(pitch) * Math.cos(yaw), d * Math.sin(pitch)]);
    const fov = aspect > 16 / 9 ? c.fov : 2 * Math.atan(Math.tan(c.fov * RAD / 2) * (16 / 9) / aspect) / RAD;
    Object.assign(cam, { at: c.at, eye, fov, mid: c.at.slice(), wide: Math.max(26, d * 0.52), table: scene.table, dist: d });
  };
  at(0.5);
  stage.draw(scene.root, cam, { time: t, times, soft: times > 1 || keep ? cam.dist * 0.0035 : 0, pose: blur ? at : null, keep, few });
  if (blur) { at(0.5); scene.root.place(); }
  return cam;
}

/* The pictures on the screens and the circuit board, ready to use. */
async function pictures() {
  const art = {};
  await Promise.all(Object.entries(PICTURES).map(async ([k, v]) => { const i = new Image(); i.src = v; await i.decode(); art[k] = i; }));
  return art;
}

/* ── on a page ───────────────────────────────────────────────────────────────── */
/* box holds a still of the first chapter in .b3d-view.  If this browser cannot draw in 3D,
   the stills and the lines stay, and everything else is left out. */
function page(box, stills) {
  const make = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; };
  const view = box.querySelector(".b3d-view"), still = view.querySelector("img"), pick = make("div", "b3d-pick"), says = make("p", "b3d-says"), bar = make("div", "b3d-bar");
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches, button = (text, on) => { const b = make("button", "", text); b.type = "button"; b.onclick = on; return b; };
  const play = button("Play", () => now.playing ? stop() : start()), time = make("input"), next = button("", () => open(after(), true)), straight = button("Reset view", () => { now.turn = [0, 0]; wake(); }), full = button("Full screen", () => document.fullscreenElement ? document.exitFullscreen() : box.requestFullscreen());
  const now = { name: null, scene: null, t: 0, playing: false, turn: [0, 0], held: false, kept: 0, seen: true };
  let stage, art, ink, loop = 0, last = 0, slow = { level: 0, sum: 0, n: 0, best: 0, done: false };

  pick.setAttribute("role", "group"); pick.setAttribute("aria-label", "Chapters"); says.setAttribute("aria-live", "polite");
  time.type = "range"; time.min = 0; time.step = 0.02; time.setAttribute("aria-label", "Where in the chapter");
  for (const [name, title] of ORDER) { const b = button(title, () => open(name, !calm)); b.dataset.name = name; pick.append(b); }
  box.prepend(pick); view.after(says);
  const after = () => { const k = ORDER.findIndex(o => o[0] === now.name); return ORDER[(k + 1) % ORDER.length][0]; };
  const line = (scene, t) => scene.says.reduce((a, s) => t >= s[0] - 0.01 ? s[1] : a, scene.says[0][1]);

  try { stage = new Stage(Object.assign(make("canvas"), { className: "b3d-canvas" })); } catch { stage = null; }
  const asked = location.hash.slice(1), first = SCENES.all[asked] ? asked : "overview";
  if (!stage || !stage.fine) {
    const show = name => { mark(name); still.src = stills[name]; };
    for (const b of pick.children) b.onclick = () => show(b.dataset.name);
    says.remove(); show(first); return { open: show };
  }

  const names = make("canvas", "b3d-names"); ink = names.getContext("2d");
  view.append(stage.canvas, names); says.after(bar); bar.append(play, time, next, straight); if (box.requestFullscreen) bar.append(full);
  view.tabIndex = 0; view.setAttribute("aria-label", "A 3D picture. Drag it, or press the arrow keys, to look round it.");

  function mark(name) { for (const b of pick.children) b.setAttribute("aria-pressed", b.dataset.name === name); }
  function fit() {
    const css = view.getBoundingClientRect(), dpr = Math.min(2, devicePixelRatio || 1); if (!css.width) return false;
    const s = dpr * [1, 1, 0.72, 0.5][slow.level], w = Math.max(64, Math.round(css.width * s)), h = Math.max(36, Math.round(css.height * s));
    if (stage.size[0] !== w || stage.size[1] !== h) { stage.fit(w, h); now.kept = 0; }
    const nw = Math.round(css.width * dpr), nh = Math.round(css.height * dpr); if (names.width !== nw || names.height !== nh) { names.width = nw; names.height = nh; }
    now.scale = Math.max(1, 12.5 * 1080 / (31 * css.height));
    return true;
  }
  /* A device that can't keep up gets fewer new shadows, then fewer pixels, for as long as that helps. */
  function judge(dt) {
    if (slow.done || dt > 400) return;
    slow.sum += dt; if (++slow.n < 40) return;
    const mean = slow.sum / slow.n; slow.sum = slow.n = 0;
    if (slow.level && mean > slow.best * 0.88) { slow.level--; slow.done = true; }
    else if (mean > 27 && slow.level < 3) { slow.best = mean; slow.level++; }
    else slow.done = mean <= 27;
  }
  function draw() {
    if (!now.scene || !fit()) return;
    const more = now.playing || now.held ? 0 : now.kept, cam = shoot(stage, now.scene, now.t, { times: more ? 2 : 1, keep: more, turn: now.turn, few: now.playing && slow.level ? 2 : undefined });
    now.kept = more ? more + 2 : 1;
    ink.clearRect(0, 0, names.width, names.height); write(ink, names.width, names.height, now.scene, cam, now.t, now.scale);
    box.classList.add("b3d-live");
  }
  function tick(ms) {
    loop = 0;
    const dt = last ? ms - last : 16; last = ms;
    if (now.playing) {
      judge(dt); now.t += Math.min(dt, 100) / 1000;
      now.turn = now.turn.map(v => Math.abs(v) < 0.05 ? 0 : v * Math.exp(-dt / 420));      // back to the film's own view
      if (now.t >= now.scene.seconds) { now.t = now.scene.seconds; stop(); }
      tell();
    }
    draw();
    if (now.seen && (now.playing || now.kept < 33)) go(); else last = 0;
  }
  const go = () => { if (!loop && now.scene) loop = requestAnimationFrame(tick); };
  function wake() { now.kept = 0; tell(); go(); }
  function tell() {
    const s = now.scene, ended = now.t >= s.seconds - 0.01, text = line(s, now.t); if (says.textContent !== text) says.textContent = text;
    if (document.activeElement !== time || now.playing) time.value = now.t;
    time.setAttribute("aria-valuetext", `${Math.floor(now.t)} of ${Math.round(s.seconds)} seconds`); time.style.setProperty("--done", now.t / s.seconds * 100 + "%");
    play.textContent = now.playing ? "Pause" : ended ? "Play again" : "Play"; next.classList.toggle("b3d-on", ended); straight.hidden = now.playing || !now.turn.some(v => v);
  }
  function start() { if (!now.scene) return; if (now.t >= now.scene.seconds - 0.01) now.t = 0; now.playing = true; last = 0; slow.sum = slow.n = 0; now.touched = true; wake(); }
  function stop() { now.playing = false; wake(); }
  async function open(name, playing, t = 0) {
    if (!SCENES.all[name]) return;
    now.touched = true; now.playing = false; mark(name); now.name = name; still.src = stills[name]; still.alt = "Still: " + ORDER.find(o => o[0] === name)[1];
    art = art || await pictures(); if (now.name !== name) return;
    if (now.scene) stage.drop(now.scene.root);
    now.scene = SCENES.all[name](art); now.turn = [0, 0]; now.t = t; time.max = now.scene.seconds; next.textContent = "Next: " + ORDER.find(o => o[0] === after())[1];
    if (playing) start(); else wake();
  }

  time.oninput = () => { now.playing = false; now.t = +time.value; wake(); };
  view.onkeydown = e => {
    const d = { ArrowLeft: [6, 0], ArrowRight: [-6, 0], ArrowUp: [0, 4], ArrowDown: [0, -4] }[e.key];
    if (e.key === " ") now.playing ? stop() : start(); else if (d) { now.playing = false; now.turn = B3D.add([...now.turn, 0], [...d, 0]).slice(0, 2); wake(); } else return;
    e.preventDefault();
  };
  let from = null; still.draggable = false;                        // or the browser drags the still beneath and ends ours
  view.onpointerdown = e => { if (e.button || !now.scene) return; from = [e.clientX, e.clientY, ...now.turn]; view.setPointerCapture(e.pointerId); };
  view.onpointermove = e => {
    if (!from) return;
    const dx = e.clientX - from[0], dy = e.clientY - from[1]; if (!now.held && Math.hypot(dx, dy) < 4) return;
    now.held = true; now.playing = false; now.turn = [from[2] - dx * 0.28, clamp(from[3] + dy * 0.22, -60, 60)]; now.kept = 0; tell(); go();
  };
  view.onpointerup = view.onpointercancel = () => { from = null; if (now.held) { now.held = false; wake(); } };
  view.ondblclick = () => { now.turn = [0, 0]; wake(); };
  stage.canvas.addEventListener("webglcontextlost", e => { e.preventDefault(); cancelAnimationFrame(loop); loop = 0; box.classList.remove("b3d-live"); if (now.scene) stage.drop(now.scene.root, true); now.scene = null; });
  stage.canvas.addEventListener("webglcontextrestored", () => { stage = new Stage(stage.canvas); open(now.name, false, now.t); });
  new ResizeObserver(() => { if (now.scene) { now.kept = 0; go(); } }).observe(view);
  /* It begins by itself once it can be seen, unless the reader has asked for less movement, and rests out of sight. */
  new IntersectionObserver(([e]) => { now.seen = e.isIntersecting; if (now.seen && !now.touched && !calm) start(); else if (now.seen) go(); }, { threshold: 0.35 }).observe(view);
  (async () => { await open(first, false); now.touched = false; if (calm) { now.t = now.scene.still; wake(); } else if (now.seen) start(); })();
  return { open, now, stage: () => stage };
}

return { ORDER, write, shoot, pictures, page };
})();
