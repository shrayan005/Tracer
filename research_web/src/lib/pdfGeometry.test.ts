import { describe, expect, it } from "vitest";
import type { NormRect } from "../api/documents";
import {
  centreOn, movePoint, normaliseRotation, pageTops, pixelsToRect, rectToPercentStyle, rectToPixels, turnRect, unionBox,
  visiblePages,
} from "./pdfGeometry";

const close = (a: number[], b: number[]) => a.forEach((v, i) => expect(v).toBeCloseTo(b[i], 6));

describe("rectToPixels", () => {
  it("scales a normalised rect to the drawn page (origin top-left)", () => {
    const box = rectToPixels([0.1, 0.2, 0.5, 0.25], { width: 600, height: 800, rotation: 0 });
    close([box.left, box.top, box.width, box.height], [60, 160, 240, 40]);
  });

  it("clamps to the page and accepts corners in any order", () => {
    const box = rectToPixels([0.5, 0.25, -0.2, 1.4], { width: 100, height: 100, rotation: 0 });
    close([box.left, box.top, box.width, box.height], [0, 25, 50, 75]);
  });

  it("turns the rect with a page rotated 90° clockwise", () => {
    // unrotated page 600x800 shown as 800x600: the top-left corner goes to the top-right
    const box = rectToPixels([0, 0, 0.25, 0.1], { width: 800, height: 600, rotation: 90 });
    close([box.left, box.top, box.width, box.height], [720, 0, 80, 150]);
  });

  it("turns the rect for 180° and 270°", () => {
    close(turnRect([0, 0, 0.25, 0.1], 180), [0.75, 0.9, 1, 1]);
    close(turnRect([0, 0, 0.25, 0.1], 270), [0, 0.75, 0.1, 1]);
  });

  it("treats odd angles as quarter turns", () => {
    expect(normaliseRotation(-90)).toBe(270);
    expect(normaliseRotation(450)).toBe(90);
    expect(normaliseRotation(360)).toBe(0);
  });
});

describe("pixelsToRect", () => {
  const rect: NormRect = [0.12, 0.3, 0.64, 0.36];
  for (const rotation of [0, 90, 180, 270]) {
    it(`is the inverse of rectToPixels at ${rotation}°`, () => {
      const page = rotation % 180 ? { width: 792, height: 612, rotation } : { width: 612, height: 792, rotation };
      close(pixelsToRect(rectToPixels(rect, page), page), rect);
    });
  }
});

describe("rectToPercentStyle", () => {
  it("gives CSS percentages, so highlights follow any zoom", () => {
    expect(rectToPercentStyle([0.1, 0.2, 0.3, 0.5], 0)).toEqual({ left: "10%", top: "20%", width: "20%", height: "30%" });
  });
});

describe("layout helpers", () => {
  it("unionBox covers a quote that spans several lines", () => {
    expect(unionBox([{ left: 10, top: 100, width: 300, height: 12 }, { left: 0, top: 114, width: 120, height: 12 }]))
      .toEqual({ left: 0, top: 100, width: 310, height: 26 });
    expect(unionBox([])).toBeNull();
  });

  it("stacks pages with gaps and padding", () => {
    expect(pageTops([100, 200, 100], 10, 16)).toEqual([16, 126, 336]);
  });

  it("draws only the pages near the view, and names the one in the middle", () => {
    const heights = Array(40).fill(1000);
    const tops = pageTops(heights, 10, 0);
    const r = visiblePages(tops, heights, 10 * 1010 + 300, 800, 1);    // pages 11-12 in view (index 10-11)
    expect(r.current).toBe(10);
    expect(r.first).toBe(9);
    expect(r.last).toBe(12);
    expect(r.last - r.first + 1).toBeLessThan(5);                     // not 40
  });

  it("centres a highlight in the view (never above the top)", () => {
    expect(centreOn({ left: 100, top: 400, width: 200, height: 20 }, 2000, 16, { width: 500, height: 600 }))
      .toEqual({ top: 2110, left: 0 });
    expect(centreOn({ left: 0, top: 10, width: 10, height: 10 }, 0, 0, { width: 500, height: 600 }).top).toBe(0);
  });
});

describe("movePoint", () => {
  const layout = (scale: number) => {
    const heights = [800 * scale, 800 * scale], widths = [600 * scale, 600 * scale];
    return { heights, widths, tops: pageTops(heights, 12, 16), lefts: widths.map(() => 16) };
  };

  it("keeps a point on the same spot of the same page after a zoom (gaps and padding don't grow)", () => {
    const fit = layout(1), double = layout(2);
    // 100px right and 200px down into page 2
    const p = movePoint(16 + 100, fit.tops[1] + 200, fit, double);
    expect(p.x).toBeCloseTo(16 + 200, 6);
    expect(p.y).toBeCloseTo(double.tops[1] + 400, 6);
    // a plain ratio would have drifted by the padding and the gap
    expect(Math.abs((fit.tops[1] + 200) * 2 - p.y)).toBeGreaterThan(10);
  });

  it("leaves the point alone when the layouts don't match", () => {
    expect(movePoint(5, 6, layout(1), { tops: [], lefts: [], widths: [], heights: [] })).toEqual({ x: 5, y: 6 });
  });
});
