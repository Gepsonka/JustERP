import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App.js";
import { FakeAuthSidecar } from "./test/msw/auth.js";
import { server } from "./test/msw/server.js";

beforeEach(() => {
  // Signed out: the sidecar has no session.
  server.use(...new FakeAuthSidecar().handlers());
});

function setQuery(query: string): void {
  window.history.replaceState({}, "", query.length > 0 ? `/?${query}` : "/");
}

/** The app inside the query provider `main.tsx` mounts it in. */
function renderApp(): void {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <App />
    </QueryClientProvider>,
  );
}

describe("App", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    setQuery("");
  });

  it("redirects signed-out visitors to login", async () => {
    renderApp();
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeInTheDocument();
  });

  it("renders the gallery in dev with ?gallery", async () => {
    vi.stubEnv("DEV", true);
    setQuery("gallery");
    renderApp();
    expect(await screen.findByRole("heading", { name: "Field widgets" })).toBeInTheDocument();
  });

  it("never renders the gallery in production builds, even with ?gallery", async () => {
    vi.stubEnv("DEV", false);
    setQuery("gallery");
    renderApp();
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Field widgets" })).not.toBeInTheDocument();
  });
});
describe("useModuleRoutes", () => {
  it("follows module enablement reactively", async () => {
    const { renderHook, act } = await import("@testing-library/react");
    const { frontendRegistry } = await import("@justerp/engine");
    const { useModuleRoutes } = await import("./App.js");

    frontendRegistry.registerModule({
      name: "test-printing",
      routes: [
        {
          path: "/printing/formats/:formatId",
          component: () => null,
          permission: "printing.PrintFormat:read",
        },
      ],
    });
    try {
      const { result } = renderHook(() => useModuleRoutes());
      expect(result.current.map((route) => route.path)).toContain("/printing/formats/:formatId");
      act(() => {
        frontendRegistry.setEnabledModules(["core"]);
      });
      expect(result.current.map((route) => route.path)).not.toContain(
        "/printing/formats/:formatId",
      );
    } finally {
      frontendRegistry.setEnabledModules(null);
    }
  });
});
