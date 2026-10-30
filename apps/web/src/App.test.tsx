import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App.js";

function setQuery(query: string): void {
  window.history.replaceState({}, "", query.length > 0 ? `/?${query}` : "/");
}

describe("App", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    setQuery("");
  });

  it("renders the shell heading", () => {
    render(<App />);
    expect(screen.getByRole("heading", { name: "JustERP" })).toBeInTheDocument();
  });

  it("renders the gallery in dev with ?gallery", async () => {
    vi.stubEnv("DEV", true);
    setQuery("gallery");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Field widgets" })).toBeInTheDocument();
  });

  it("never renders the gallery in production builds, even with ?gallery", () => {
    vi.stubEnv("DEV", false);
    setQuery("gallery");
    render(<App />);
    expect(screen.getByRole("heading", { name: "JustERP" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Field widgets" })).not.toBeInTheDocument();
  });
});
