import { describe, expect, it } from "vitest";
import { safeUrl } from "./url";

describe("safeUrl", () => {
  it("keeps http and https links", () => {
    expect(safeUrl("https://doi.org/10.1000/xyz")).toBe("https://doi.org/10.1000/xyz");
    expect(safeUrl(" http://example.org/paper.pdf ")).toBe("http://example.org/paper.pdf");
  });

  it("drops script, data and other schemes, whatever their case or padding", () => {
    expect(safeUrl("javascript:alert(1)")).toBeNull();
    expect(safeUrl("  JavaScript:alert(1)")).toBeNull();
    expect(safeUrl("java\tscript:alert(1)")).toBeNull();
    expect(safeUrl("data:text/html,<script>alert(1)</script>")).toBeNull();
    expect(safeUrl("vbscript:msgbox(1)")).toBeNull();
    expect(safeUrl("file:///etc/passwd")).toBeNull();
  });

  it("drops empty and relative values", () => {
    expect(safeUrl(null)).toBeNull();
    expect(safeUrl(undefined)).toBeNull();
    expect(safeUrl("")).toBeNull();
    expect(safeUrl("/api/topics/1")).toBeNull();
    expect(safeUrl("not a url")).toBeNull();
  });
});
