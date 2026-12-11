// The topics open as tabs, remembered in this browser (localStorage) so they survive a refresh.
// Only a convenience: if storage is blocked (private window), tabs simply aren't remembered.
// The saved list names its owner (user id): another user logging in on the same browser starts with no tabs
// instead of seeing the last user's topic titles (11 Dec 2026). Logging out clears the list.
import { useCallback, useSyncExternalStore } from "react";

export type OpenTopic = { id: number; title: string };
export type SavedTabs = { owner: number | null; topics: OpenTopic[] };
const KEY = "research.openTopics";
const MAX = 8;
const listeners = new Set<() => void>();
let saved: SavedTabs = parseSaved(load());

/** The stored value -> owner + tabs. A list saved before owners were stored (a bare array) has no owner. */
export function parseSaved(raw: string | null): SavedTabs {
  try {
    const value = JSON.parse(raw ?? "null");
    const list = Array.isArray(value) ? value : value?.topics;
    const owner = !Array.isArray(value) && typeof value?.owner === "number" ? value.owner : null;
    const topics = Array.isArray(list) ? list.filter((t) => typeof t?.id === "number").slice(0, MAX) : [];
    return { owner, topics };
  } catch {
    return { owner: null, topics: [] };
  }
}

/** The tabs as `userId` should see them: their own list, or none when it belonged to someone else (or nobody). */
export function claimFor(current: SavedTabs, userId: number): SavedTabs {
  return current.owner === userId ? current : { owner: userId, topics: [] };
}

function load(): string | null {
  try { return localStorage.getItem(KEY); } catch { return null; }
}

function save(next: SavedTabs, notify = true) {
  saved = next;
  try {
    localStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    /* storage blocked: keep them in memory only */
  }
  if (notify) listeners.forEach((listener) => listener());
}

/** Call with the logged-in user before the tabs render. Called while rendering, so it tells no listeners: the tab
 *  strip renders after it and reads the claimed list. */
export function claimOpenTopics(userId: number) {
  if (saved.owner !== userId) save(claimFor(saved, userId), false);
}

/** On logout: forget the tabs (titles of the user's topics) in this browser. */
export function forgetOpenTopics() {
  save({ owner: null, topics: [] });
}

export function useOpenTopics() {
  const topics = useSyncExternalStore(
    (notify) => { listeners.add(notify); return () => listeners.delete(notify); },
    () => saved.topics,
  );
  const open = useCallback((topic: OpenTopic) => {
    const known = saved.topics.find((t) => t.id === topic.id);
    if (known && known.title === topic.title) return;
    const topics = known
      ? saved.topics.map((t) => (t.id === topic.id ? topic : t))
      : [...saved.topics, topic].slice(-MAX);
    save({ ...saved, topics });
  }, []);
  const close = useCallback((id: number) => save({ ...saved, topics: saved.topics.filter((t) => t.id !== id) }), []);
  const clear = useCallback(() => save({ ...saved, topics: [] }), []);
  return { topics, open, close, clear };
}
