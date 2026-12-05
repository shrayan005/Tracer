import { describe, expect, it } from "vitest";
import type { Connection } from "../api/types";
import {
  citeEdges, labelWidth, layout, LABEL_H, linkedGroups, MIN_GAP, neighbours, placeLabels, radius, relationEdges,
  shortLabel, studyGroup, type Point,
} from "./paperMap";

const conn = (question: string, members: [number, string][]): Connection =>
  ({ question, relation: "mixed", finding: "f", members: members.map(([paper, stance], claim) => ({ paper, claim, stance })) }) as Connection;

describe("relationEdges", () => {
  it("pairs papers per question: same stance agrees, different disagrees, both across questions is mixed", () => {
    const edges = relationEdges([
      conn("Does creatine raise strength?", [[1, "supports"], [2, "supports"], [3, "opposes"]]),
      conn("Does creatine raise mass?", [[1, "supports"], [3, "supports"]]),
    ]);
    const by = Object.fromEntries(edges.map((e) => [`${e.a}-${e.b}`, e]));
    expect(by["1-2"].relation).toBe("agree");
    expect(by["2-3"].relation).toBe("disagree");
    expect(by["1-3"].relation).toBe("mixed");                      // disagree on strength, agree on mass
    expect(by["1-3"].questions).toHaveLength(2);
  });

  it("a paper with two results on one question agrees with either answer", () => {
    const [edge] = relationEdges([conn("q", [[1, "supports"], [1, "no effect"], [2, "no effect"]])]);
    expect(edge).toMatchObject({ a: 1, b: 2, relation: "agree" });
  });

  it("no connections, no lines", () => {
    expect(relationEdges([])).toEqual([]);
  });
});

describe("citeEdges", () => {
  it("keeps links between papers on the map, once, never to itself", () => {
    const links = [{ citing: 1, cited: 2 }, { citing: 1, cited: 2 }, { citing: 2, cited: 9 }, { citing: 3, cited: 3 }];
    expect(citeEdges(links, new Set([1, 2, 3]))).toEqual([{ citing: 1, cited: 2 }]);
  });
});

describe("linkedGroups", () => {
  it("groups papers joined directly or through others, biggest first, leaving out papers with no line", () => {
    const groups = linkedGroups([1, 2, 3, 4, 5, 6, 7], [[6, 7], [1, 2], [3, 2], [9, 1]]);
    expect(groups).toEqual([[1, 2, 3], [6, 7]]);                  // 4 and 5 have no line; 9 isn't on the map
  });

  it("neighbours are the papers at the other end of a line", () => {
    expect([...neighbours(2, [[1, 2], [2, 3], [4, 5]])].sort()).toEqual([1, 3]);
  });
});

const dist = (p: Map<number, Point>, x: number, y: number) => Math.hypot(p.get(x)!.x - p.get(y)!.x, p.get(x)!.y - p.get(y)!.y);

describe("layout", () => {
  const ids = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10];
  const links: [number, number][] = [[1, 2], [2, 3], [1, 3], [3, 4], [8, 9]];

  it("is the same every time and keeps every dot inside the box, apart from the others", () => {
    const a = layout(ids, links, 900, 600), b = layout(ids, links, 900, 600);
    expect([...a.pos.entries()]).toEqual([...b.pos.entries()]);
    const pts = [...a.pos.values()];
    for (const p of pts) {
      expect(p.x).toBeGreaterThanOrEqual(24); expect(p.x).toBeLessThanOrEqual(900 - 24);
      expect(p.y).toBeGreaterThanOrEqual(20); expect(p.y).toBeLessThanOrEqual(600 - 20);
    }
    for (let i = 0; i < pts.length; i++)
      for (let j = i + 1; j < pts.length; j++)
        expect(Math.hypot(pts[i].x - pts[j].x, pts[i].y - pts[j].y)).toBeGreaterThan(2 * radius(1) + 8);
  });

  it("puts papers with no line in a tray along the bottom, in rank order, on one row when they fit", () => {
    const { pos, tray } = layout(ids, links, 900, 600);
    expect(tray?.ids).toEqual([5, 6, 7, 10]);
    const row = tray!.ids.map((id) => pos.get(id)!);
    for (const p of row) expect(p.y).toBeGreaterThan(tray!.top!);
    expect(new Set(row.map((p) => p.y)).size).toBe(1);             // one tidy row
    expect(row.map((p) => p.x)).toEqual([...row.map((p) => p.x)].sort((x, y) => x - y));
    for (const id of [1, 2, 3, 4, 8, 9]) expect(pos.get(id)!.y).toBeLessThan(tray!.top!);
  });

  it("keeps a paper hanging off one other paper next to it, not in a far corner", () => {
    const { pos } = layout(ids, links, 900, 600);
    const step = dist(pos, 1, 2);                                  // one line between them
    expect(dist(pos, 3, 4)).toBeLessThan(step * 1.6);
    expect(dist(pos, 1, 4)).toBeGreaterThan(dist(pos, 3, 4));      // 4 is two steps from 1
  });

  it("gives separate groups their own part of the width", () => {
    const { pos } = layout(ids, links, 900, 600);
    const xs = (g: number[]) => g.map((id) => pos.get(id)!.x);
    const big = xs([1, 2, 3, 4]), pair = xs([8, 9]);
    expect(Math.max(...big) < Math.min(...pair) || Math.max(...pair) < Math.min(...big)).toBe(true);
    expect(Math.max(...big) - Math.min(...big)).toBeGreaterThan(200);   // the big group spreads out
  });

  it("stacks groups on a tall, narrow box (a phone) instead of squeezing them side by side", () => {
    const { pos } = layout(ids, links, 360, 520);
    const ys = (g: number[]) => g.map((id) => pos.get(id)!.y);
    const big = ys([1, 2, 3, 4]), pair = ys([8, 9]);
    expect(Math.max(...big) < Math.min(...pair) || Math.max(...pair) < Math.min(...big)).toBe(true);
    for (const p of pos.values()) { expect(p.x).toBeGreaterThan(0); expect(p.x).toBeLessThan(360); }
  });

  it("with no lines at all, centres every paper in a grid (a tray with no rule above it)", () => {
    const { pos, tray } = layout([1, 2, 3], [], 900, 600);
    expect(tray).toEqual({ top: null, ids: [1, 2, 3] });
    expect(layout([1, 2], [[1, 2]], 900, 600).tray).toBeNull();
    const pts = [1, 2, 3].map((id) => pos.get(id)!);
    expect(new Set(pts.map((p) => p.y)).size).toBe(1);
    expect((pts[0].x + pts[2].x) / 2).toBeCloseTo(450);
  });

  it("handles no papers", () => {
    expect(layout([], [], 800, 520).pos.size).toBe(0);
  });
});

describe("placeLabels", () => {
  it("puts a label beside its dot, never over another dot or label, and skips one that fits nowhere", () => {
    const items = [
      { id: 1, x: 100, y: 100, r: 16, text: "Chilibeck 2017" },
      { id: 2, x: 150, y: 100, r: 16, text: "Devries 2014" },      // its right side is free
      { id: 3, x: 10, y: 10, r: 8, text: "Somebody 2020", sides: ["left" as const] },   // left is off the box
    ];
    const spots = placeLabels(items, [], 400, 300);
    expect(spots.get(3)).toBeNull();
    const rect = (id: number) => {
      const s = spots.get(id)!;
      return { x0: s.x, y0: s.y, x1: s.x + labelWidth(items[id - 1].text), y1: s.y + LABEL_H };
    };
    const [a, b] = [rect(1), rect(2)];
    expect(a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1).toBe(false);
    for (const it of items.slice(0, 2)) {
      for (const r of [a, b]) {
        const nx = Math.max(r.x0, Math.min(it.x, r.x1)), ny = Math.max(r.y0, Math.min(it.y, r.y1));
        expect(Math.hypot(nx - it.x, ny - it.y)).toBeGreaterThanOrEqual(it.r);
      }
    }
  });

  it("prefers a side no line crosses", () => {
    const items = [{ id: 1, x: 200, y: 150, r: 14, text: "Pinto 2016" }];
    const line: [Point, Point] = [{ x: 200, y: 150 }, { x: 380, y: 150 }];   // a line runs off to the right
    const s = placeLabels(items, [line], 400, 300).get(1)!;
    expect(s.x).toBeLessThan(200);                                 // so the label goes left
  });
});

describe("helpers", () => {
  it("groups study types, sizes dots by score and shortens citations", () => {
    expect(studyGroup("meta_analysis")).toBe("review");
    expect(studyGroup("randomized_trial")).toBe("trial");
    expect(studyGroup("cohort")).toBe("other");
    expect(radius(0.3)).toBe(12); expect(radius(0.9)).toBe(20); expect(radius(0.7)).toBe(16);
    expect(shortLabel("(Chilibeck et al., 2017)")).toBe("Chilibeck 2017");
    expect(shortLabel("Devries & Phillips, 2014")).toBe("Devries 2014");
    expect(shortLabel("(Cañete et al., 2006)")).toBe("Cañete 2006");
    expect(shortLabel("(COSTILL et al., 1978)")).toBe("COSTILL 1978");
    expect(shortLabel("(World Health Organization)")).toBe("World Health Orga…");
    expect(MIN_GAP).toBeGreaterThan(2 * radius(1));
  });
});
