import { describe, expect, it } from "vitest";
import { toAnswerDetail } from "./useAnswerDetail";

describe("toAnswerDetail", () => {
  it("restores every mode, Agent included", () => {
    expect(toAnswerDetail("short")).toBe("short");
    expect(toAnswerDetail("detailed")).toBe("detailed");
    expect(toAnswerDetail("agent")).toBe("agent");
  });

  it("falls back to Short for nothing stored or an unknown value", () => {
    expect(toAnswerDetail(null)).toBe("short");
    expect(toAnswerDetail("verbose")).toBe("short");
  });
});
