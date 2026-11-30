import { describe, expect, it } from "vitest";
import { ApiError, streamError } from "../api/client";
import { asSentence, errorKind } from "./errors";

describe("errorKind", () => {
  it("treats 429 and 503 as a limit to wait out, 409 as a conflict, the rest as errors", () => {
    expect(errorKind(new ApiError(429, "budget used up"))).toBe("limit");
    expect(errorKind(new ApiError(503, "the AI is unavailable"))).toBe("limit");
    expect(errorKind(new ApiError(409, "already running"))).toBe("conflict");
    expect(errorKind(new ApiError(500, "boom"))).toBe("other");
    expect(errorKind(new Error("network"))).toBe("other");
  });
});

describe("streamError", () => {
  it("keeps the status the server put in the error event", () => {
    const e = streamError({ detail: "the AI service is busy", status: 429, retry_after: 60 });
    expect([e.status, e.message, e.retryAfter]).toEqual([429, "the AI service is busy", 60]);
    expect(errorKind(e)).toBe("limit");
  });

  it("falls back to 500 and a generic message for an old or broken payload", () => {
    expect(streamError({ detail: "x" }).status).toBe(500);
    expect(streamError({ status: 200 }).status).toBe(500);
    expect(streamError(null).message).toBe("the answer failed");
  });
});

describe("asSentence", () => {
  it("capitalises and ends with a full stop once", () => {
    expect(asSentence("budget used up")).toBe("Budget used up.");
    expect(asSentence("try again later!")).toBe("Try again later!");
  });
});
