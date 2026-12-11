// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ActionCostTable, ResearchSteps } from "./ActionCosts";

afterEach(cleanup);

const cost = (action: string, label: string, median: number, extra = {}) => ({
  action, label, count: 2, median_tokens: median, low_tokens: median - 4000, high_tokens: median + 4000,
  median_calls: 11.5, failed_share: 0, estimated: action === "ask", ...extra,
});

describe("typical tokens per action", () => {
  it("shows the typical tokens, range, calls and count; the actions that didn't run say so", () => {
    render(<ActionCostTable actions={[cost("ask", "Ask question", 3400, { failed_share: 0.38 }),
                                      cost("research", "Research run", 42_494)]} />);
    const rows = screen.getAllByRole("row").slice(1);
    expect(within(rows[0]).getByText("Research run")).toBeTruthy();
    expect(rows[0].textContent).toContain("42k");
    expect(rows[0].textContent).toContain("38k–46k");
    expect(within(rows[1]).getByText("estimate")).toBeTruthy();             // Ask is grouped by timing
    expect(rows[1].textContent).toContain("38% retried");
    expect(screen.getAllByText("Not run in this period")).toHaveLength(6);
    expect(document.body.textContent).not.toContain("$");                     // tokens only
  });

  it("the compact version keeps only what ran, and says when nothing did", () => {
    render(<ActionCostTable actions={[cost("research", "Research run", 42_494)]} compact />);
    expect(screen.getAllByRole("row")).toHaveLength(2);
    cleanup();
    render(<ActionCostTable actions={[]} compact />);
    expect(screen.getByText("Nothing finished in this period")).toBeTruthy();
  });
});

describe("where a research run's tokens go", () => {
  it("names each step with its tokens per run and share", () => {
    render(<ResearchSteps runs={2} steps={[{ step: "read", tokens: 31_840, calls: 5, share: 0.749 },
                                            { step: "plan", tokens: 652, calls: 1, share: 0.015 }]} />);
    const items = screen.getAllByRole("listitem");
    expect(items[0].textContent).toBe("Read papers32k75%");
    expect(items[1].textContent).toBe("Plan searches6522%");
  });
});
