// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider } from "../../components/Toast";
import { AdminLayout } from "../../layout/AdminLayout";
import { AdminLoginPage } from "./AdminLoginPage";
import { UserDetailPage } from "./UserDetailPage";

const ADMIN = { id: 1, email: "boss@example.com" };
const USER = {
  id: 7, email: "ana@example.com", display_name: null, created_at: "2026-12-01T10:00:00Z", is_active: true,
  has_password: true, has_google: false, tokens_today: 1200, cost_today_usd: 0, jobs: 0, last_job_at: null,
};

type Reply = { status: number; body?: unknown };
type Handler = (method: string, url: string, body: unknown) => Reply | undefined;

/** A fake backend: `handle` answers what the test cares about, anything else is a 404. Records every call. */
function backend(handle: Handler) {
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push(`${method} ${url}`);
    const reply = handle(method, url, init?.body ? JSON.parse(String(init.body)) : undefined)
      ?? { status: 404, body: { detail: "Not found" } };
    return new Response(reply.status === 204 ? null : JSON.stringify(reply.body ?? {}),
      { status: reply.status, headers: { "content-type": "application/json" } });
  }));
  return calls;
}

function Where() {
  const l = useLocation();
  return <div data-testid="where">{l.pathname}{l.search}</div>;
}

function show(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="/admin/login" element={<><AdminLoginPage /><Where /></>} />
            <Route path="/admin" element={<AdminLayout />}>
              <Route path="users/:userId" element={<><UserDetailPage /><Where /></>} />
            </Route>
          </Routes>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const where = () => screen.getByTestId("where").textContent;

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("admin login", () => {
  it("signs in and goes to the page asked for", async () => {
    let loggedIn = false;
    const calls = backend((method, url, body) => {
      if (url === "/api/admin/auth/me") return loggedIn ? { status: 200, body: ADMIN } : { status: 401, body: { detail: "admin login required" } };
      if (method === "POST" && url === "/api/admin/auth/login") {
        expect(body).toEqual({ email: "boss@example.com", password: "a long password" });
        loggedIn = true;
        return { status: 200, body: ADMIN };
      }
      if (url === "/api/admin/users/7") return { status: 200, body: { user: USER, jobs: [], apps: [], providers: [], daily_budget: 0 } };
    });
    show("/admin/login?next=%2Fadmin%2Fusers%2F7");
    fireEvent.change(await screen.findByLabelText("Admin email"), { target: { value: "boss@example.com" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "a long password" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(where()).toBe("/admin/users/7"));
    expect(calls).toContain("POST /api/admin/auth/login");
    expect(await screen.findByText(ADMIN.email)).toBeTruthy();             // the sidebar shows who is signed in
  });

  it("shows the server's message when the login fails", async () => {
    backend((method, url) => {
      if (url === "/api/admin/auth/me") return { status: 401, body: { detail: "admin login required" } };
      if (method === "POST" && url === "/api/admin/auth/login") return { status: 401, body: { detail: "wrong email or password" } };
    });
    show("/admin/login");
    fireEvent.change(await screen.findByLabelText("Admin email"), { target: { value: "boss@example.com" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "nope nope nope" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect((await screen.findByRole("alert")).textContent).toContain("wrong email or password");
    expect(where()).toBe("/admin/login");
  });

  it("never sends a sign-in to a page outside the admin panel", async () => {
    backend((_m, url) => (url === "/api/admin/auth/me" ? { status: 200, body: ADMIN } : undefined));
    show("/admin/login?next=https%3A%2F%2Fevil.example");
    // already signed in: goes on at once, and to the panel's start, not the address in `next`
    await waitFor(() => expect(screen.queryByLabelText("Admin email")).toBeNull());
  });
});

describe("admin panel", () => {
  it("sends someone who isn't signed in to the admin login, keeping the page", async () => {
    backend((_m, url) => (url === "/api/admin/auth/me" ? { status: 401, body: { detail: "admin login required" } } : undefined));
    show("/admin/users/7");
    await waitFor(() => expect(where()).toBe("/admin/login?next=%2Fadmin%2Fusers%2F7"));
  });

  it("locks a user only after the admin confirms", async () => {
    let user = { ...USER };
    const calls = backend((method, url, body) => {
      if (url === "/api/admin/auth/me") return { status: 200, body: ADMIN };
      if (url === "/api/admin/users/7" && method === "GET") {
        return { status: 200, body: { user, jobs: [], apps: [], providers: [], daily_budget: 0 } };
      }
      if (url === "/api/admin/users/7" && method === "PATCH") {
        user = { ...user, is_active: (body as { is_active: boolean }).is_active };
        return { status: 200, body: user };
      }
    });
    show("/admin/users/7");
    fireEvent.click(await screen.findByRole("button", { name: /Lock account/ }));

    // Cancel: nothing sent
    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toContain("Lock ana@example.com?");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(calls.some((c) => c.startsWith("PATCH"))).toBe(false);

    // Confirm: locked, and the page says so
    fireEvent.click(screen.getByRole("button", { name: /Lock account/ }));
    const confirmButton = (await screen.findByRole("dialog")).querySelector(".admin-btn-danger") as HTMLButtonElement;
    fireEvent.click(confirmButton);
    await waitFor(() => expect(calls).toContain("PATCH /api/admin/users/7"));
    expect(await screen.findByRole("button", { name: /Unlock account/ })).toBeTruthy();
    expect(await screen.findByText("ana@example.com locked")).toBeTruthy();
  });

  it("goes back to the login when the admin session ends mid-way", async () => {
    let alive = true;
    backend((method, url) => {
      if (url === "/api/admin/auth/me") return alive ? { status: 200, body: ADMIN } : { status: 401, body: { detail: "admin login required" } };
      if (url === "/api/admin/users/7" && method === "GET") {
        return { status: 200, body: { user: USER, jobs: [], apps: [], providers: [], daily_budget: 0 } };
      }
      if (url === "/api/admin/users/7/logout") { alive = false; return { status: 401, body: { detail: "admin login required" } }; }
    });
    show("/admin/users/7");
    fireEvent.click(await screen.findByRole("button", { name: /Sign out everywhere/ }));
    fireEvent.click((await screen.findByRole("dialog")).querySelector(".admin-btn-primary") as HTMLButtonElement);
    await waitFor(() => expect(where()).toBe("/admin/login?expired=1&next=%2Fadmin%2Fusers%2F7"));
    expect(await screen.findByText(/Your admin session ended/)).toBeTruthy();
  });
});
