#!/usr/bin/env node
/* Makes the build graphic's video clips and stills, with the code the manual's page runs.

     node assets-src/build-animation/render.mjs                  every chapter, 3840x2160 at 50 fps
     node assets-src/build-animation/render.mjs wired display    only these
     node assets-src/build-animation/render.mjs --stills         the pictures in docs/assets/img/build3d

     --size 1920x1080   --fps 25   --no-names (without the parts' names)   --samples 12
     --out FOLDER (build-video/ in the project unless given)   --jobs 3 (chapters at a time)

   A clip is called NAME.unfinished.mp4 until its last picture is in.  As soon as all the
   chapters are there, in one size, they are also joined into pts-build.mp4.

   Needs Google Chrome, ffmpeg and Node 22 or later.  Nothing is sent anywhere: Chrome loads
   the page from this computer and hands the pictures back to this script.                    */
import http from "node:http"; import fs from "node:fs"; import path from "node:path"; import os from "node:os";
import { spawn, spawnSync } from "node:child_process"; import { fileURLToPath } from "node:url";

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../.."), DOCS = path.join(REPO, "docs");
const args = process.argv.slice(2), opt = (name, or) => { const k = args.indexOf("--" + name); if (k < 0) return or; const [, v] = args.splice(k, 2); return v; }, flag = name => { const k = args.indexOf("--" + name); if (k >= 0) args.splice(k, 1); return k >= 0; };
const [W, H] = opt("size", "3840x2160").split("x").map(Number), FPS = +opt("fps", 50), SAMPLES = +opt("samples", 12), OUT = path.resolve(opt("out", path.join(REPO, "build-video"))), JOBS = +opt("jobs", 3), FROM = +opt("from", 0), TO = +opt("to", 1e9);
const NAMES = !flag("no-names"), STILLS = flag("stills"), IMG = path.join(DOCS, "assets/img/build3d");
const CHROME = [process.env.CHROME, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe", "/usr/bin/google-chrome", "/usr/bin/chromium"].find(p => p && fs.existsSync(p));
if (!CHROME) { console.error("Google Chrome not found: put its path into the variable CHROME"); process.exit(1); }

const PAGE = `<!doctype html><meta charset="utf-8"><body style="margin:0">${["engine", "boards", "pictures", "cases", "scenes", "player"].map(f => `<script src="/assets/build3d/${f}.js"></script>`).join("")}
<script>
async function film(name, o) {
  const art = await BUILD3D.pictures(), scene = SCENES.all[name](art), stage = new B3D.Stage(document.createElement("canvas")); stage.fit(o.w, o.h);
  const frame = async t => {
    const c = new OffscreenCanvas(o.w, o.h), g = c.getContext("2d", { alpha: false }), cam = BUILD3D.shoot(stage, scene, t, { times: o.samples, blur: o.fps ? 0.5 / o.fps : 0 });
    g.drawImage(stage.canvas, 0, 0); if (o.names) BUILD3D.write(g, o.w, o.h, scene, cam, t); return c;
  };
  if (!o.fps) { const c = await frame(scene.still), b = await c.convertToBlob({ type: "image/webp", quality: 0.82 }); await fetch("/still/" + name, { method: "POST", body: b }); return 1; }
  const a = Math.round(Math.max(0, o.from) * o.fps), z = Math.round(Math.min(o.to, scene.seconds) * o.fps); let busy = [];
  for (let k = a; k < z; k++) {                                   // a few pictures are packed while the next is drawn
    const c = await frame(k / o.fps), put = (async () => { const b = await c.convertToBlob({ type: "image/jpeg", quality: 0.96 }); await fetch("/frame/" + name + "/" + (k - a), { method: "POST", body: b }); })();
    busy.push(put); if (busy.length > 3) await busy.shift();
    if (stage.gl.getError()) throw new Error("WebGL error at " + k / o.fps);
  }
  await Promise.all(busy); return z - a;
}
</script>`;

/* ffmpeg gets the pictures in their order, whichever arrives first. */
const films = new Map();
function begin(name) {
  const file = path.join(OUT, name + ".unfinished.mp4"), ff = spawn("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", "-f", "image2pipe", "-framerate", String(FPS), "-c:v", "mjpeg", "-i", "-", "-vf", "scale=in_range=pc:out_range=tv:in_color_matrix=bt601:out_color_matrix=bt709,format=yuv420p",
    "-c:v", "libx264", "-preset", "medium", "-crf", "17", "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-movflags", "+faststart", file], { stdio: ["pipe", "inherit", "inherit"] });
  const f = { ff, file, next: 0, wait: new Map(), done: new Promise(r => ff.on("exit", r)) }; films.set(name, f); return f;
}
async function frame(name, k, data) {
  const f = films.get(name); f.wait.set(k, data);
  while (f.wait.has(f.next)) { const d = f.wait.get(f.next); f.wait.delete(f.next++); if (!f.ff.stdin.write(d)) await new Promise(r => f.ff.stdin.once("drain", r)); }
}
const types = { ".html": "text/html", ".js": "text/javascript" };
const server = http.createServer((q, r) => {
  const [, kind, name, k] = q.url.split("/");
  if (q.method === "POST") { const parts = []; q.on("data", d => parts.push(d)); q.on("end", async () => { const d = Buffer.concat(parts); if (kind === "still") fs.writeFileSync(path.join(IMG, path.basename(name) + ".webp"), d); else await frame(name, +k, d); r.end(); }); return; }
  if (q.url === "/film.html") { r.setHeader("content-type", "text/html"); r.end(PAGE); return; }
  const f = path.join(DOCS, path.normalize(decodeURIComponent(new URL(q.url, "http://x").pathname)));
  if (!f.startsWith(DOCS)) { r.statusCode = 403; r.end(); return; }
  fs.readFile(f, (e, d) => { if (e) { r.statusCode = 404; r.end(); return; } r.setHeader("content-type", types[path.extname(f)] || "application/octet-stream"); r.end(d); });
});
await new Promise(d => server.listen(0, "127.0.0.1", d));

/* One chapter in a Chrome of its own, without a window. */
async function chrome(run) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "pts-film-")), p = spawn(CHROME, ["--headless=new", "--remote-debugging-port=0", "--user-data-dir=" + home, "--enable-gpu", ...(process.platform === "darwin" ? ["--use-angle=metal"] : []), "--no-first-run", "--disable-background-timer-throttling", "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
  try {
    const ws = await new Promise((ok, no) => { let t = ""; p.stderr.on("data", d => { t += d; const m = t.match(/DevTools listening on (ws:\S+)/); if (m) ok(m[1]); }); setTimeout(() => no(new Error("Chrome did not start: " + t)), 20000).unref(); });
    const tabs = await (await fetch(ws.replace(/^ws:\/\/([^/]+)\/.*/, "http://$1/json"))).json(), sock = new WebSocket(tabs.find(t => t.type === "page").webSocketDebuggerUrl); await new Promise(d => { sock.onopen = d; });
    let n = 0, loaded; const wait = new Map(), isLoaded = new Promise(d => { loaded = d; }), send = (method, params = {}) => new Promise((ok, no) => { wait.set(++n, [ok, no]); sock.send(JSON.stringify({ id: n, method, params })); });
    sock.onmessage = m => { const d = JSON.parse(m.data); if (d.id) { const [ok, no] = wait.get(d.id); wait.delete(d.id); d.error ? no(new Error(d.error.message)) : ok(d.result); } else if (d.method === "Page.loadEventFired") loaded(); };
    await send("Page.enable"); await send("Page.navigate", { url: `http://127.0.0.1:${server.address().port}/film.html` }); await isLoaded;
    const r = await send("Runtime.evaluate", { expression: run, awaitPromise: true, returnByValue: true }); sock.close();
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result.value;
  } finally { p.kill(); await new Promise(d => p.exitCode === null ? p.on("exit", d) : d()); fs.rmSync(home, { recursive: true, force: true, maxRetries: 8, retryDelay: 250 }); }
}

const all = ["overview", "simple", "wired", "display", "satellite", "mount", "flashing"], list = args.length ? args : all;
for (const n of list) if (!all.includes(n)) { console.error(`no chapter called ${n}; there are: ${all.join(", ")}`); process.exit(1); }
fs.mkdirSync(STILLS ? IMG : OUT, { recursive: true });
const began = Date.now(), todo = list.slice();
await Promise.all(Array.from({ length: Math.min(JOBS, todo.length) }, async () => {
  for (let name; (name = todo.shift());) {
    const f = STILLS ? null : begin(name), a = Date.now();
    const n = await chrome(`film("${name}", ${JSON.stringify(STILLS ? { w: 1600, h: 900, samples: 48, names: true, fps: 0 } : { w: W, h: H, fps: FPS, samples: SAMPLES, names: NAMES, from: FROM, to: TO })})`);
    if (f) { f.ff.stdin.end(); if (await f.done) throw new Error("ffmpeg failed on " + name); if (f.next !== n) throw new Error(`${name}: ${f.next} of ${n} pictures arrived`); fs.renameSync(f.file, f.file = path.join(OUT, name + ".mp4")); }
    console.log(STILLS ? `${name}: still` : `${name}: ${n} pictures, ${((Date.now() - a) / 1000).toFixed(0)} s, ${(fs.statSync(f.file).size / 1e6).toFixed(0)} MB`);
  }
}));
const kind = n => spawnSync("ffprobe", ["-v", "error", "-select_streams", "v", "-show_entries", "stream=codec_name,width,height,r_frame_rate", "-of", "csv=p=0", path.join(OUT, n + ".mp4")], { encoding: "utf8" }).stdout?.trim() || "missing " + n;
if (!STILLS && new Set(all.map(kind)).size === 1) {                // and all of them in one
  const txt = path.join(OUT, "all.txt"); fs.writeFileSync(txt, all.map(n => `file '${n}.mp4'`).join("\n"));
  const code = await new Promise(d => spawn("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", txt, "-c", "copy", "-movflags", "+faststart", path.join(OUT, "pts-build.mp4")], { stdio: "inherit" }).on("exit", d)); fs.rmSync(txt); if (code) process.exit(code);
}
console.log(`done in ${((Date.now() - began) / 1000).toFixed(0)} s: ${STILLS ? IMG : OUT}`);
server.closeAllConnections(); server.close(); process.exit(0);
