import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App.js";
import { server } from "./test/msw/server.js";
import { FakeAuthSidecar } from "./test/msw/auth.js";

beforeEach(() => {
  // Signed out: the sidecar has no session.
  server.use(...new FakeAuthSidecar().handlers());
});

function setQuery(query: string): void {
  window.history.replaceState({}, "", query.length > 0 ? `/?${query}` : "/");
}

describe("App", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    setQuery("");
  });

  it("redirects signed-out visitors to login", async () => {
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Sign in to JustERP" })).toBeInTheDocument();
  });

  it("renders the gallery in dev with ?gallery", async () => {
    vi.stubEnv("DEV", true);
    setQuery("gallery");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Field widgets" })).toBeInTheDocument();
  });

  it("never renders the gallery in production builds, even with ?gallery", async () => {
    vi.stubEnv("DEV", false);
    setQuery("gallery");
    render(<App />);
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
          component: (() => null) as unknown as import("react").ComponentType<
            Record<string, unknown>
          >,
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
