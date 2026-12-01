// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import type { JSX } from "react";
import { describe, expect, it, vi } from "vitest";
import {
  DefaultErrorFallback,
  ErrorBoundary,
  type ErrorBoundaryFallbackProps,
} from "./error-boundary.js";

/**
 * The boundary's contract (issue 183): a throwing child degrades to a
 * themed `role="alert"` fallback while siblings keep working, Retry
 * re-renders, a `resetKeys` change resets, `onError` fires once, and
 * production never sees a stack trace.
 */
function Thrower({ message = "boom" }: { message?: string }): never {
  throw new Error(message);
}

function silenceConsole(): void {
  vi.spyOn(console, "error").mockImplementation(() => undefined);
}

describe("ErrorBoundary", () => {
  it("isolates the crash: a sibling in its own boundary keeps working", () => {
    silenceConsole();
    render(
      <>
        <ErrorBoundary name="broken">
          <Thrower />
        </ErrorBoundary>
        <ErrorBoundary name="healthy">
          <p>Sibling stays</p>
        </ErrorBoundary>
      </>,
    );
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(
      screen.getByText("Something went wrong in this section.", { exact: false }),
    ).toBeInTheDocument();
    // The sibling boundary never crashed, so its content stays mounted.
    expect(screen.getByText("Sibling stays")).toBeInTheDocument();
  });

  it("keeps siblings outside the boundary mounted", () => {
    silenceConsole();
    render(
      <>
        <ErrorBoundary name="test">
          <Thrower />
        </ErrorBoundary>
        <p>Outside sibling</p>
      </>,
    );
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.getByText("Outside sibling")).toBeInTheDocument();
  });

  it("re-renders the children when Retry is pressed", () => {
    silenceConsole();
    let shouldThrow = true;
    function Flaky(): JSX.Element {
      if (shouldThrow) throw new Error("flaky boom");
      return <p>Recovered</p>;
    }
    render(
      <ErrorBoundary name="test">
        <Flaky />
      </ErrorBoundary>,
    );
    expect(screen.getByRole("alert")).toBeInTheDocument();
    shouldThrow = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(screen.getByText("Recovered")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("resets when a reset key changes", () => {
    silenceConsole();
    let shouldThrow = true;
    function Flaky(): JSX.Element {
      if (shouldThrow) throw new Error("flaky boom");
      return <p>Recovered after navigation</p>;
    }
    const { rerender } = render(
      <ErrorBoundary name="test" resetKeys={["/before"]}>
        <Flaky />
      </ErrorBoundary>,
    );
    expect(screen.getByRole("alert")).toBeInTheDocument();
    shouldThrow = false;
    rerender(
      <ErrorBoundary name="test" resetKeys={["/after"]}>
        <Flaky />
      </ErrorBoundary>,
    );
    expect(screen.getByText("Recovered after navigation")).toBeInTheDocument();
  });

  it("calls onError exactly once with the render error", () => {
    silenceConsole();
    const onError = vi.fn();
    render(
      <ErrorBoundary name="test" onError={onError}>
        <Thrower message="once" />
      </ErrorBoundary>,
    );
    expect(onError).toHaveBeenCalledTimes(1);
    expect(onError.mock.calls[0]?.[0]).toBeInstanceOf(Error);
    expect((onError.mock.calls[0]?.[0] as Error).message).toBe("once");
  });

  it("supports a custom fallback render prop", () => {
    silenceConsole();
    function customFallback({ reset }: ErrorBoundaryFallbackProps): JSX.Element {
      return (
        <div role="alert">
          <button type="button" onClick={reset}>
            Try again
          </button>
        </div>
      );
    }
    let shouldThrow = true;
    function Flaky(): JSX.Element {
      if (shouldThrow) throw new Error("custom");
      return <p>Custom recovered</p>;
    }
    render(
      <ErrorBoundary fallback={customFallback}>
        <Flaky />
      </ErrorBoundary>,
    );
    expect(screen.getByRole("alert")).toBeInTheDocument();
    shouldThrow = false;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(screen.getByText("Custom recovered")).toBeInTheDocument();
  });
});

describe("DefaultErrorFallback", () => {
  const error = new Error("Failed to fetch dynamically imported module");

  it("names chunk load failures and offers Retry", () => {
    render(<DefaultErrorFallback error={error} reset={() => undefined} showDetails={false} />);
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(
      screen.getByText("Could not load this part of the app.", { exact: true }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("shows technical details only when asked (never raw in production)", () => {
    const production = render(
      <DefaultErrorFallback
        error={new Error("kaboom")}
        reset={() => undefined}
        showDetails={false}
      />,
    );
    expect(production.queryByText("Technical details", { exact: false })).not.toBeInTheDocument();
    expect(production.queryByText("kaboom")).not.toBeInTheDocument();
    production.unmount();

    render(
      <DefaultErrorFallback
        error={new Error("kaboom")}
        reset={() => undefined}
        showDetails
        componentStack="in Thrower (at thrower.tsx:1:1)"
      />,
    );
    expect(screen.getByText("Technical details", { exact: false })).toBeInTheDocument();
    // Collapsed by default: the message is in the DOM but not visible.
    const details = document.querySelector("details");
    expect(details).not.toBeNull();
    expect(details?.open).toBe(false);
  });
});
