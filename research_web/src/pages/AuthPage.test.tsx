// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthPage } from "./AuthPage";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

/** A fake backend: nobody logged in; `providers` says what the server offers. Records every call. */
function backend(providers: { google: boolean; registration_open: boolean }) {
  const calls: { method: string; url: string; body?: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (url === "/api/auth/me") return json({ detail: "not logged in" }, 401);
    if (url === "/api/auth/providers") return json(providers);
    if (url === "/api/auth/register") return json({ id: 1, email: "ana@example.com", display_name: "Ana" }, 201);
    return json({ detail: "wrong email or password" }, 401);
  }));
  return calls;
}

function show(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/login" element={<AuthPage mode="login" />} />
          <Route path="/signup" element={<AuthPage mode="signup" />} />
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
