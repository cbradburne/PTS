/* Makes the see-through cases of the build graphic light enough for a web page.

     node cases.mjs OUT.js  name=part.stl:0.15  name=part.stl:0.6 ...

   Each STL (binary, as any CAD program writes it from our STEP files) is thinned out: points
   are merged as long as the surface moves by less than the millimetres after the colon.  A
   CAD model is mostly flat faces, so a tenth of its triangles is plenty.  OUT.js then holds
   the corners (16 bits each way) and the triangles, as text, so that the page also works
   from a downloaded copy, where a browser may not fetch files.                          */
import fs from "node:fs";

function read(file) {
  const d = fs.readFileSync(file), n = d.readUInt32LE(80), seen = new Map(), V = [], T = [];
  for (let k = 0; k < n; k++) {
    const t = [0, 1, 2].map(j => {
      const p = [0, 4, 8].map(o => d.readFloatLE(84 + 50 * k + 12 + 12 * j + o)), key = p.map(x => Math.round(x * 500)).join();
      if (!seen.has(key)) { seen.set(key, V.length); V.push(p); }
      return seen.get(key);
    });
    if (t[0] !== t[1] && t[1] !== t[2] && t[0] !== t[2]) T.push(t);
  }
  return { V, T };
}

const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]], cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2], len = a => Math.hypot(...a);

/* The well-known quadric error method, one end of an edge moved onto the other. */
function thin({ V, T }, most) {
  const Q = V.map(() => new Float64Array(10)), of = V.map(() => new Set()), stamp = new Int32Array(V.length);
  const normal = t => { const n = cross(sub(V[t[1]], V[t[0]]), sub(V[t[2]], V[t[0]])), l = len(n); return [n.map(x => x / (l || 1)), l]; };
  T.forEach((t, k) => {
    const [n, l] = normal(t);
    if (l > 1e-9) { const p = [...n, -dot(n, V[t[0]])]; for (const v of t) { let c = 0; for (let i = 0; i < 4; i++) for (let j = i; j < 4; j++) Q[v][c++] += p[i] * p[j]; } }
    for (const v of t) of[v].add(k);
  });
  const cost = (a, b) => {                                     // of moving a onto b
    const q = new Float64Array(10); for (let i = 0; i < 10; i++) q[i] = Q[a][i] + Q[b][i];
    const p = [...V[b], 1]; let c = 0, e = 0;
    for (let i = 0; i < 4; i++) for (let j = i; j < 4; j++) e += q[c++] * p[i] * p[j] * (i === j ? 1 : 2);
    return Math.max(0, e);
  };
  const heap = [], up = h => { let k = heap.push(h) - 1; while (k) { const p = (k - 1) >> 1; if (heap[p][0] <= heap[k][0]) break; [heap[p], heap[k]] = [heap[k], heap[p]]; k = p; } };
  const pop = () => { const r = heap[0], l = heap.pop(); if (heap.length) { heap[0] = l; let k = 0; for (;;) { let c = 2 * k + 1; if (c >= heap.length) break; if (c + 1 < heap.length && heap[c + 1][0] < heap[c][0]) c++; if (heap[k][0] <= heap[c][0]) break; [heap[c], heap[k]] = [heap[k], heap[c]]; k = c; } } return r; };
  const offer = (a, b) => { const e = cost(a, b); if (e <= most * most) up([e + 1e-7 * len(sub(V[a], V[b])) ** 2, a, b, stamp[a], stamp[b]]); };
  const near = v => { const s = new Set(); for (const k of of[v]) for (const w of T[k]) if (w !== v) s.add(w); return s; };
  for (let v = 0; v < V.length; v++) for (const w of near(v)) offer(v, w);
  while (heap.length) {
    const [, a, b, sa, sb] = pop();
    if (stamp[a] !== sa || stamp[b] !== sb || !of[a].size || !of[b].size) continue;
    const na = near(a), nb = near(b); if (!na.has(b)) continue;
    let common = 0; for (const w of na) if (nb.has(w)) common++;
    if (common !== 2) continue;
    let fine = true;
    for (const k of of[a]) {
      const t = T[k]; if (t.includes(b)) continue;
      const [n0, l0] = normal(t), [n1, l1] = normal(t.map(v => v === a ? b : v));
      if (l1 < 1e-7 || (l0 > 1e-7 && dot(n0, n1) < 0.3)) { fine = false; break; }
    }
    if (!fine) continue;
    for (const k of [...of[a]]) {
      const t = T[k];
      if (t.includes(b)) { for (const v of t) of[v].delete(k); T[k] = null; }
      else { t[t.indexOf(a)] = b; of[b].add(k); }
    }
    of[a].clear(); for (let i = 0; i < 10; i++) Q[b][i] += Q[a][i];
    stamp[a]++; stamp[b]++;
    for (const w of near(b)) { offer(b, w); offer(w, b); }
  }
  const at = new Map(), out = { V: [], T: [] };
  for (const t of T) if (t) out.T.push(t.map(v => { if (!at.has(v)) { at.set(v, out.V.length); out.V.push(V[v]); } return at.get(v); }));
  return out;
}

const [, , out, ...parts] = process.argv, all = {};
for (const arg of parts) {
  const [, name, file, most] = arg.match(/^(\w+)=(.+):([\d.]+)$/), full = read(file), few = thin(full, +most);
  const lo = [0, 1, 2].map(i => few.V.reduce((m, p) => Math.min(m, p[i]), 1e9)), hi = [0, 1, 2].map(i => few.V.reduce((m, p) => Math.max(m, p[i]), -1e9));
  const step = Math.max(...sub(hi, lo)) / 65535;
  const v = new Uint16Array(few.V.flatMap(p => p.map((x, i) => Math.round((x - lo[i]) / step)))), t = new Uint16Array(few.T.flat());
  if (few.V.length > 65535) throw new Error(name + " has too many corners");
  all[name] = { lo: lo.map(x => +x.toFixed(4)), step: +step.toPrecision(9), v: Buffer.from(v.buffer).toString("base64"), t: Buffer.from(t.buffer).toString("base64") };
  console.log(`${name}: ${full.T.length} triangles -> ${few.T.length}`);
}
fs.writeFileSync(out, "/* Made by assets-src/build-animation/cases.mjs from our STEP files: do not edit. */\nwindow.CASES = " + JSON.stringify(all, null, 0).replace(/\},"/g, '},\n"') + ";\n");
console.log(`${out}: ${Math.round(fs.statSync(out).size / 1024)} KB`);
