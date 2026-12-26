// The offline copy. This service worker keeps the tracker's own files, and
// answers the detector runtime from the copy detect.js keeps, so the page
// opens even when the site that serves it cannot be reached.
//
// THE PAGE. Whenever the site answers, the page is what the site serves now:
// each visit first fetches all of FILES (revalidated, so a few hundred bytes
// when nothing has changed), keeps them as one copy, whole or not at all, and
// opens the page from that copy. When the site does not answer within
// WAIT_MS, the page opens from the newest whole copy instead, so it is never
// part one version and part another. A file the site no longer has (404) is
// left out of the copy; any other failure keeps the old copy.
//
// THE RUNTIME (ONNX Runtime Web, in vendor/ in a folder named for its exact
// version, so a file there never changes): from the copy detect.js keeps
// (keepRuntime), else the site. This file never stores it. The detector model
// is not answered here: detect.js keeps that itself.
//
// Nothing else is touched: not a recording, another page or another site
// (tools/test_multicam_web.py).

// The page's files, all but this one. A new file goes here too: the tests check.
const FILES = ['./', 'app.js', 'detect.js', 'drive.js', 'engine.js', 'follow.js', 'law.js', 'layout.js', 'link.js', 'offline.js'];
const SCOPE = self.registration.scope;                // this folder's address, ending in /
const PAGE = 'pts-multicam-page ' + SCOPE + ' ';      // + when the copy was made (offline.js reads it)
const WHOLE = SCOPE + '?whole';                       // put in a copy last, once all of it is in
const RUNTIME = 'pts-multicam-runtime';               // detect.js fills it
const RUNTIME_AT = SCOPE + 'vendor/onnxruntime-web-'; // + its version, '/', a file
const WAIT_MS = 4000;                                 // for the site, when there is a copy to open instead

const isRuntime = url => url.startsWith(RUNTIME_AT) &&
  /^\d+\.\d+\.\d+\/[\w.-]+$/.test(url.slice(RUNTIME_AT.length));

self.addEventListener('install', e => {
  self.skipWaiting();
  e.waitUntil(refresh(60000).catch(err => console.warn('[multicam] no offline copy yet: ' + err.message)));
});

self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET' || req.headers.has('range')) return;        // a recording, seeking
  if (isRuntime(req.url)) { e.respondWith(fromRuntime(req)); return; }
  const url = new URL(req.url), path = url.origin + url.pathname;
  if (!path.startsWith(SCOPE)) return;
  const name = path.slice(SCOPE.length);
  if (req.mode === 'navigate') {
    if (name === '' || name === 'index.html') e.respondWith(openPage(req));   // with any ?video=
  } else if (name && !url.search && FILES.includes(name)) {
    e.respondWith(fromCopy(req, name));
  }
});

// The page: fresh from the site, kept as a new copy; failing that, the newest
// copy; failing that, whatever the network says, as if this file were not here.
async function openPage(req) {
  let page = null;
  try {
    const kept = await newestCopy();
    try {
      page = await (await refresh(kept ? WAIT_MS : 60000)).match(SCOPE);
    } catch (err) {
      if (kept) {
        page = await kept.match(SCOPE);
        console.warn('[multicam] the site did not answer (' + err.message + '): opening the kept copy');
      }
    }
  } catch (err) { /* the browser keeps nothing here */ }
  return page || fetch(req);
}

// The page's other files: from the copy the page itself came from (the newest;
// a visit with the site answering has just made it).
async function fromCopy(req, name) {
  try {
    const copy = await newestCopy();
    const hit = copy && await copy.match(SCOPE + name);
    if (hit) return hit;
  } catch (err) { /* the network, then */ }
  return fetch(req);
}

async function fromRuntime(req) {
  try {
    const hit = await caches.match(req.url, { cacheName: RUNTIME, ignoreVary: true });
    if (hit) return hit;
  } catch (err) { /* the network, then */ }
  return fetch(req);
}

async function newestCopy() {
  const names = (await caches.keys()).filter(n => n.startsWith(PAGE)).sort().reverse();
  for (const n of names) {
    const copy = await caches.open(n);
    if (await copy.match(WHOLE)) return copy;
  }
  return null;
}

// Every file, fresh from the site, kept as a new whole copy; older copies are
// then let go. Throws, keeping nothing, when the site does not answer within
// `ms` or answers with an error.
async function refresh(ms) {
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), ms);
  let got;
  try {
    got = await Promise.all(FILES.map(async file => {
      const at = new URL(file, SCOPE).href;
      const r = await fetch(at, { cache: 'no-cache', signal: stop.signal });
      if (r.status === 404 && file !== './') return null;               // gone from the site
      if (!r.ok) throw new Error(file + ': the site answered ' + r.status);
      const headers = new Headers(r.headers);              // the site's, less those about the transfer
      for (const h of ['content-encoding', 'content-length', 'transfer-encoding', 'vary']) headers.delete(h);
      return [at, new Response(await r.blob(), { headers })];           // a plain copy, even of a redirect
    }));
  } finally {
    clearTimeout(timer);                       // the waiting is over; keeping the copy is not timed
  }
  const name = PAGE + Date.now();
  const copy = await caches.open(name);
  for (const f of got) if (f) await copy.put(f[0], f[1]);
  await copy.put(WHOLE, new Response(''));
  for (const n of await caches.keys()) if (n.startsWith(PAGE) && n < name) await caches.delete(n);
  return copy;
}
