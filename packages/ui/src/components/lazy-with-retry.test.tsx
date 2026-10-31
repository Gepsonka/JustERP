// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { lazyWithRetry } from "./lazy-with-retry.js";

/**
 * `lazyWithRetry` (issue 183): the happy path renders the loaded
 * component, and a chunk-shaped rejection degrades to the chunk fallback
 * whose Retry issues a fresh import (the dev-only attempt counter proves
 * the loader ran again instead of replaying a cached rejection).
 */
function stubLoader(calls: { count: number }) {
  return (): Promise<{ default: () => React.JSX.Element }> => {
    calls.count += 1;
    return Promise.resolve({
      default: function Loaded(): React.JSX.Element {
        return <p>Chunk loaded</p>;
      },
    });
  };
}

afterEach(() => {
  vi.restoreAllMocks();
  window.history.replaceState(null, "", window.location.pathname);
});

describe("lazyWithRetry", () => {
  it("renders the loaded component on success", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const calls = { count: 0 };
    const Lazy = lazyWithRetry(stubLoader(calls));
    render(<Lazy />);
    expect(await screen.findByText("Chunk loaded")).toBeInTheDocument();
    expect(calls.count).toBeGreaterThanOrEqual(1);
  });

  it("shows the chunk fallback and re-imports on Retry", async () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const calls = { count: 0 };
    // Fail the first import with a chunk-shaped error, then succeed.
    let failuresLeft = 1;
    const flaky = (): Promise<{ default: () => React.JSX.Element }> => {
      calls.count += 1;
      if (failuresLeft > 0) {
        failuresLeft -= 1;
        return Promise.reject(new Error("Loading chunk 42 failed."));
      }
      return stubLoader(calls)();
    };
    const FlakyLazy = lazyWithRetry(flaky, { retries: 0 });
    render(<FlakyLazy />);
    expect(
      await screen.findByText("Could not load this part of the app.", { exact: true }),
    ).toBeInTheDocument();
    const attemptsBefore = calls.count;
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Chunk loaded")).toBeInTheDocument();
    expect(calls.count).toBeGreaterThan(attemptsBefore);
  });
});
