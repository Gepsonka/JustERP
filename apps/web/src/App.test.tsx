import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App.js";

const fakeAuth = {
  getSession: vi.fn(async () => ({ data: { session: null }, error: null })),
  onAuthStateChange: vi.fn(() => ({
    data: { subscription: { unsubscribe: () => undefined } },
  })),
  signInWithPassword: vi.fn(async () => ({
    data: { session: null },
    error: { message: "Invalid login credentials" },
  })),
  signOut: vi.fn(async () => ({ error: null })),
};

vi.mock("./app/supabaseClient.js", () => ({
  getSupabase: () => ({ auth: fakeAuth }),
  resetSupabaseForTests: () => undefined,
}));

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
