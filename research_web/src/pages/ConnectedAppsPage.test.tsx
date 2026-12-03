// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConnectedAppsPage } from "./ConnectedAppsPage";

const claude = { client_id: "c-1", name: "Claude", connected_at: "2026-12-01T10:00:00Z", last_active_at: "2026-12-03T09:00:00Z" };

/** A fake backend: GET lists `apps`, DELETE removes one. Records every call. */
function backend(apps: object[]) {
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push(`${method} ${url}`);
    if (method === "DELETE") {
      apps = apps.filter((a) => !url.endsWith((a as { client_id: string }).client_id));
      return new Response(null, { status: 204 });
    }
    return new Response(JSON.stringify(apps), { status: 200, headers: { "content-type": "application/json" } });
  }));
  return calls;
}

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><ConnectedAppsPage /></QueryClientProvider>);
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe("ConnectedAppsPage", () => {
  it("lists the apps and disconnects one after confirming", async () => {
    const calls = backend([claude]);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    show();
    expect(await screen.findByText("Claude")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(screen.getByText("No apps connected")).toBeTruthy());
    expect(calls).toContain("DELETE /api/connected-apps/c-1");
  });

  it("does nothing when the user cancels", async () => {
    const calls = backend([claude]);
    vi.spyOn(window, "confirm").mockReturnValue(false);
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
    expect(calls.some((c) => c.startsWith("DELETE"))).toBe(false);
    expect(screen.getByText("Claude")).toBeTruthy();
  });

  it("says how to connect one when there are none", async () => {
    backend([]);
    show();
    expect(await screen.findByText("No apps connected")).toBeTruthy();
  });
});
