import { describe, expect, it } from "vitest";
import { shouldReloadForNewVersion } from "./newVersion";

const memory = () => {
  const data = new Map<string, string>();
  return { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v) };
};

describe("reload once for a new version", () => {
  it("reloads the first time, then not again within a minute, then again after", () => {
    const store = memory();
    expect(shouldReloadForNewVersion(store, true, 1_000_000)).toBe(true);
    expect(shouldReloadForNewVersion(store, true, 1_030_000)).toBe(false);    // the reload didn't help: show the error
    expect(shouldReloadForNewVersion(store, true, 1_061_000)).toBe(true);     // a later deploy
  });

  it("never reloads offline", () => {
    expect(shouldReloadForNewVersion(memory(), false, 1_000_000)).toBe(false);
  });
});
