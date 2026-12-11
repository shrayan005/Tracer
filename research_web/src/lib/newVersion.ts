// After a deploy, a tab opened before it still runs the OLD app. Its lazy files (old hashed names) are gone from
// the server, so the first import() of one fails: "The PDF viewer couldn't be loaded" (seen 11 Dec 2026 right after
// a deploy). The cure is to load the new app. At most one reload a minute, so a real outage can't loop.

const KEY = "tracer:new-version-reload-at";
const MIN_GAP_MS = 60_000;

type Store = Pick<Storage, "getItem" | "setItem">;

/** Should a failed lazy import reload the page (and so get the new app)? Records the reload when it says yes. */
export function shouldReloadForNewVersion(store: Store, online: boolean, now: number = Date.now()): boolean {
  if (!online) return false;                                   // offline: a reload can't help, show Try again
  const last = Number(store.getItem(KEY) ?? 0);
  if (Number.isFinite(last) && now - last < MIN_GAP_MS) return false;
  store.setItem(KEY, String(now));
  return true;
}

/** Wrap a lazy import: when it fails because the app was redeployed, reload once instead of showing an error. */
export function importOrReload<T>(load: () => Promise<T>): () => Promise<T> {
  return () => load().catch((error: unknown) => {
    let store: Store | null = null;
    try { store = window.sessionStorage; } catch { /* storage blocked: just show the error */ }
    if (store && shouldReloadForNewVersion(store, navigator.onLine)) {
      window.location.reload();
      return new Promise<T>(() => {});                          // keep the skeleton up until the page reloads
    }
    throw error;
  });
}
