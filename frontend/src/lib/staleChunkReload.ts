// After a deploy the files of the previous version are gone. Someone who still has the old page open and taps
// through to a screen they haven't opened yet asks for one of those files, and the screen fails to load. Vite
// reports that as a `vite:preloadError` event; reloading fetches the current version and the screen opens.
//
// Reload at most once a minute: when the file is missing for another reason (offline, a blocked request), a
// second reload wouldn't help, and the error then reaches the error screen instead of reloading forever.

const KEY = 'ledgr:stale-chunk-reload';
const MIN_GAP_MS = 60_000;

export function shouldReload(storage: Pick<Storage, 'getItem' | 'setItem'>, now: number): boolean {
  let last = 0;
  try {
    last = Number(storage.getItem(KEY)) || 0;
  } catch {
    return false; // storage blocked: we couldn't tell a loop from a first try
  }
  if (now - last < MIN_GAP_MS) return false;
  try {
    storage.setItem(KEY, String(now));
  } catch {
    return false;
  }
  return true;
}

export function reloadOnStaleChunk(win: Window = window): void {
  win.addEventListener('vite:preloadError', (event) => {
    if (shouldReload(win.sessionStorage, Date.now())) {
      event.preventDefault();
      win.location.reload();
    }
  });
}
