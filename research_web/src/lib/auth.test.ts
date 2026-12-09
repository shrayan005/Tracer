import { describe, expect, it } from "vitest";
import { cleanCode, googleStartUrl, isChallenge, loginErrorMessage, passwordHint, resendLabel, safeNext } from "./auth";

describe("emailed codes", () => {
  it("tells a logged-in user from a code step", () => {
    expect(isChallenge({ id: 1, email: "a@b.co" })).toBe(false);
    expect(isChallenge({ challenge: "c", purpose: "login", email_hint: "a***@b.co", expires_in: 600, resend_after: 60 }))
      .toBe(true);
  });

  it("keeps only the 6 digits of whatever was typed or pasted", () => {
    expect(cleanCode("123 456")).toBe("123456");
    expect(cleanCode("Code: 987654321")).toBe("987654");
    expect(cleanCode("abc")).toBe("");
  });

  it("counts down before a new code can be sent", () => {
    expect(resendLabel(42)).toBe("Send a new code in 42 s");
    expect(resendLabel(0)).toBe("Send a new code");
  });
});

describe("safeNext", () => {
  it("keeps paths inside this site", () => {
    expect(safeNext("/app/topics/3")).toBe("/app/topics/3");
    expect(safeNext("/app?tab=ask")).toBe("/app?tab=ask");
  });

  it("sends everything else to /app", () => {
    for (const bad of [null, undefined, "", "app", "https://evil.example", "//evil.example", "/\\evil.example", "/a\nb"]) {
      expect(safeNext(bad)).toBe("/app");
    }
  });
});

describe("googleStartUrl", () => {
  it("passes the page to come back to, encoded", () => {
    expect(googleStartUrl("/app/topics/3?tab=ask")).toBe("/api/auth/google/start?next=%2Fapp%2Ftopics%2F3%3Ftab%3Dask");
    expect(googleStartUrl("//evil.example")).toBe("/api/auth/google/start?next=%2Fapp");
  });
});

describe("loginErrorMessage", () => {
  it("turns codes into our own sentences, never the URL's text", () => {
    expect(loginErrorMessage(null)).toBeNull();
    expect(loginErrorMessage("cancelled")).toBe("Google sign-in was cancelled.");
    expect(loginErrorMessage("Call +1 555 0100 to unlock your account")).toBe(loginErrorMessage("failed"));
  });
});

describe("passwordHint", () => {
  it("counts down to the minimum", () => {
    expect(passwordHint("")).toEqual({ ok: false, text: "At least 10 characters" });
    expect(passwordHint("123456789")).toEqual({ ok: false, text: "1 more character" });
    expect(passwordHint("1234567")).toEqual({ ok: false, text: "3 more characters" });
    expect(passwordHint("1234567890").ok).toBe(true);
  });
});
