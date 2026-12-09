// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthPage } from "./AuthPage";
import { ForgotPasswordPage, ResetPasswordPage } from "./PasswordPages";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

/** A fake backend: nobody logged in; `providers` says what the server offers. Records every call. */
function backend(providers: { google: boolean; registration_open: boolean; password_reset?: boolean },
                 routes: Record<string, (body: unknown) => Response> = {}) {
  const calls: { method: string; url: string; body?: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body });
    if (routes[url]) return routes[url](body);
    if (url === "/api/auth/me") return json({ detail: "not logged in" }, 401);
    if (url === "/api/auth/providers") return json(providers);
    if (url === "/api/auth/register") return json({ id: 1, email: "ana@example.com", display_name: "Ana" }, 201);
    return json({ detail: "wrong email or password" }, 401);
  }));
  return calls;
}

const CHALLENGE = { challenge: "ch-1", purpose: "login", email_hint: "an***@example.com", expires_in: 600, resend_after: 0 };

function show(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/login" element={<AuthPage mode="login" />} />
          <Route path="/signup" element={<AuthPage mode="signup" />} />
          <Route path="/forgot-password" element={<ForgotPasswordPage />} />
          <Route path="/reset-password" element={<ResetPasswordPage />} />
          <Route path="/app/*" element={<p>the app</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("AuthPage", () => {
  it("offers Google when the server has it, and comes back to the page asked for", async () => {
    backend({ google: true, registration_open: true });
    show("/login?next=/app/topics/3");
    const link = await screen.findByRole("link", { name: /Continue with Google/ });
    expect(link.getAttribute("href")).toBe("/api/auth/google/start?next=%2Fapp%2Ftopics%2F3");
  });

  it("hides Google when the server doesn't have it", async () => {
    const calls = backend({ google: false, registration_open: true });
    show("/login");
    await waitFor(() => expect(calls.some((c) => c.url === "/api/auth/providers")).toBe(true));
    expect(screen.queryByText(/Google/)).toBeNull();
    expect(screen.getByRole("button", { name: "Log in" })).toBeTruthy();
  });

  it("shows our sentence for a Google error code, and the server's for a wrong password", async () => {
    backend({ google: true, registration_open: true });
    show("/login?error=cancelled");
    expect(screen.getByRole("alert").textContent).toBe("Google sign-in was cancelled.");
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ana@example.com" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "not the password" } });
    fireEvent.click(screen.getByRole("button", { name: "Log in" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("wrong email or password"));
  });

  it("signs up with a name, then opens the app", async () => {
    const calls = backend({ google: false, registration_open: true });
    show("/signup");
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: " Ana " } });
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ana@example.com" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse battery" } });
    expect(screen.getByText("Long enough")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show password" }));
    expect((screen.getByLabelText("Password") as HTMLInputElement).type).toBe("text");
    fireEvent.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText("the app")).toBeTruthy();
    expect(calls.find((c) => c.url === "/api/auth/register")?.body).toEqual(
      { email: "ana@example.com", password: "correct horse battery", display_name: "Ana" });
  });

  it("says when sign-up is closed", async () => {
    backend({ google: true, registration_open: false });
    show("/signup");
    expect(await screen.findByText(/Sign-up is closed/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Create account" })).toBeNull();
  });
});

describe("emailed codes", () => {
  it("asks for the code after the password, then opens the app", async () => {
    const calls = backend({ google: false, registration_open: true }, {
      "/api/auth/login": () => json(CHALLENGE, 202),
      "/api/auth/verify": () => json({ id: 1, email: "ana@example.com" }),
    });
    show("/login");
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ana@example.com" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "the password" } });
    fireEvent.click(screen.getByRole("button", { name: "Log in" }));
    expect(await screen.findByText("Check your email")).toBeTruthy();
    expect(screen.getByText("an***@example.com")).toBeTruthy();
    const button = screen.getByRole("button", { name: "Log in" });
    expect((button as HTMLButtonElement).disabled).toBe(true); // not 6 digits yet
    fireEvent.change(screen.getByLabelText("Code"), { target: { value: "123 456" } });
    fireEvent.click(button);
    expect(await screen.findByText("the app")).toBeTruthy();
    expect(calls.find((c) => c.url === "/api/auth/verify")?.body).toEqual({ challenge: "ch-1", code: "123456" });
  });

  it("shows the server's sentence for a wrong code and can send a new one", async () => {
    const calls = backend({ google: false, registration_open: true }, {
      "/api/auth/login": () => json(CHALLENGE, 202),
      "/api/auth/verify": () => json({ detail: "wrong code: 4 tries left" }, 401),
      "/api/auth/resend": () => json({ ...CHALLENGE, resend_after: 60 }),
    });
    show("/login");
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "ana@example.com" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "the password" } });
    fireEvent.click(screen.getByRole("button", { name: "Log in" }));
    fireEvent.change(await screen.findByLabelText("Code"), { target: { value: "000000" } });
    fireEvent.click(screen.getByRole("button", { name: "Log in" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("wrong code: 4 tries left"));
    fireEvent.click(screen.getByRole("button", { name: "Send a new code" }));
    expect(await screen.findByText("A new code is on its way.")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Send a new code in \d+ s/ })).toBeTruthy();
    expect(calls.find((c) => c.url === "/api/auth/resend")?.body).toEqual({ challenge: "ch-1" });
  });
});

describe("forgotten passwords", () => {
  it("links to the reset page only when the server can send email", async () => {
    backend({ google: false, registration_open: true, password_reset: true });
    show("/login");
    expect(await screen.findByRole("link", { name: "Forgot password?" })).toBeTruthy();
    cleanup();
    const calls = backend({ google: false, registration_open: true, password_reset: false });
    show("/login");
    await waitFor(() => expect(calls.some((c) => c.url === "/api/auth/providers")).toBe(true));
    expect(screen.queryByRole("link", { name: "Forgot password?" })).toBeNull();
  });

  it("asks for a link and shows the same answer for any address", async () => {
    const calls = backend({ google: false, registration_open: true }, {
      "/api/auth/password/forgot": () => json({ detail: "If an account uses that address, a link is on its way." }, 202),
    });
    show("/forgot-password");
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: " ana@example.com " } });
    fireEvent.click(screen.getByRole("button", { name: "Send the link" }));
    expect(await screen.findByText(/a link is on its way/)).toBeTruthy();
    expect(calls.find((c) => c.url === "/api/auth/password/forgot")?.body).toEqual({ email: "ana@example.com" });
  });

  it("sets the new password with the token from the link", async () => {
    const calls = backend({ google: false, registration_open: true }, {
      "/api/auth/password/reset": () => json({ detail: "Your password is changed. Log in with the new one." }),
    });
    show("/reset-password?token=tok-123");
    fireEvent.change(await screen.findByLabelText("New password"), { target: { value: "a much better one" } });
    fireEvent.click(screen.getByRole("button", { name: "Save the new password" }));
    expect(await screen.findByText(/Your password is changed/)).toBeTruthy();
    expect(calls.find((c) => c.url === "/api/auth/password/reset")?.body)
      .toEqual({ token: "tok-123", password: "a much better one" });
  });

  it("says what to do when the page is opened without a link", () => {
    backend({ google: false, registration_open: true });
    show("/reset-password");
    expect(screen.getByRole("alert").textContent).toMatch(/needs the link from the email/);
  });
});
