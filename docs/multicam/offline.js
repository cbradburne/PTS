// The offline copy, from the page's side. sw.js keeps this page's files, and
// detect.js the detector's, so the tracker opens without the internet, and
// without the site that serves it. Nothing here goes to the network.

// sw.js names each copy PAGE + its folder's address + ' ' + when it was made,
// and puts the folder's address + WHOLE in it once all of it is in.
const PAGE = 'pts-multicam-page ';
const WHOLE = '?whole';

// Have the browser keep the page (sw.js). Browsers only offer this on https
// or this computer; anywhere else the page runs as before, with no copy.
export function keepPage(nav = navigator) {
  if (!nav.serviceWorker) return;
  nav.serviceWorker.register('./sw.js').catch(e =>
    console.warn('[multicam] this browser will not keep a copy of the page: ' + ((e && e.message) || e)));
}

// When this visit opened from a kept copy because the site did not answer:
// when that copy was made (a Date). Otherwise null: the page is the site's own.
export async function openedFromCopy(nav = navigator, store = globalThis.caches, since = performance.timeOrigin) {
  try {
    if (!nav.serviceWorker || !nav.serviceWorker.controller || !store) return null;
    const scope = (await nav.serviceWorker.ready).scope;
    const prefix = PAGE + scope + ' ';
    const copies = (await store.keys()).filter(n => n.startsWith(prefix))
      .map(n => [Number(n.slice(prefix.length)), n]).filter(([t]) => Number.isFinite(t))
      .sort((a, b) => b[0] - a[0]);
    for (const [t, n] of copies) {
      if (!(await (await store.open(n)).match(scope + WHOLE))) continue;     // never finished
      return t < since ? new Date(t) : null;     // made by this visit: the site answered
    }
  } catch (e) { /* cannot tell: say nothing */ }
  return null;
}
