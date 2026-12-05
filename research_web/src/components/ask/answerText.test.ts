import { describe, expect, it } from "vitest";
import { splitLastWord } from "./answerText";

describe("splitLastWord", () => {
  it("keeps the last word apart from the rest", () => {
    expect(splitLastWord("The mean was 3.2%.")).toEqual(["The mean was ", "3.2%."]);
  });

  it("gives a one-word or empty text whole", () => {
    expect(splitLastWord("Yes.")).toEqual(["", "Yes."]);
    expect(splitLastWord("")).toEqual(["", ""]);
  });

  it("keeps trailing spaces with the last word", () => {
    expect(splitLastWord("It was large ")).toEqual(["It was ", "large "]);
  });
});
