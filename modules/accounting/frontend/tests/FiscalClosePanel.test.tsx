import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { JSX, ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@justerp/engine", async (importOriginal) => {
  const mod = await importOriginal<typeof import("@justerp/engine")>();
  return {
    ...mod,
    useI18n: () => ({
      t: (key: string, args?: Record<string, unknown>) =>
        // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
        args?.period !== undefined ? `${key} ${String(args.period)}` : key,
    }),
    useSessionStore: {
      getState: () => ({ accessToken: "test-token" }),
    },
  };
});

const { FiscalClosePanel } = await import("../src/FiscalClosePanel.js");

const STATUS = {
  id: "year-1",
  year_name: "FY26",
  start_date: "2026-01-01",
  end_date: "2026-12-31",
  is_closed: false,
  closed_by: null,
  closed_at: null,
  periods: [
    {
      id: "period-1",
      period_name: "2026-01",
      start_date: "2026-01-01",
      end_date: "2026-01-31",
      is_closed: true,
    },
    {
      id: "period-2",
      period_name: "2026-02",
      start_date: "2026-02-01",
      end_date: "2026-02-29",
      is_closed: false,
    },
  ],
};

function stubBackend(failures: Record<string, string> = {}): { calls: string[] } {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      for (const [suffix, detail] of Object.entries(failures)) {
        if (url.endsWith(suffix)) {
          return {
            status: 400,
            ok: false,
            headers: new Headers(),
            json: async () => ({ detail }),
          };
        }
      }
      if (url.endsWith("/status")) {
        return {
          status: 200,
          ok: true,
          headers: new Headers(),
          json: async () => STATUS,
        };
      }
      return {
        status: 200,
        ok: true,
        headers: new Headers(),
        json: async () => ({}),
      };
    }),
  );
  return { calls };
}

function shell(props: Record<string, unknown> = {}): JSX.Element {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={client}>
      <FiscalClosePanel entity="accounting.FiscalYear" documentId="year-1" {...props} />
    </QueryClientProvider>
  );
}

function shellFor(node: ReactNode): JSX.Element {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{node}</QueryClientProvider>;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("FiscalClosePanel", () => {
  it("renders nothing for other entities", () => {
    const { container } = render(
      shellFor(<FiscalClosePanel entity="accounting.Account" documentId="x" />),
    );
    expect(container.textContent).toBe("");
  });

  it("names per-period buttons with the period and confirms before closing", async () => {
    const user = userEvent.setup();
    const { calls } = stubBackend();
    render(shell());
    const close = await screen.findByRole("button", {
      name: "accounting.close.period_close 2026-02",
    });
    expect(close).not.toBeDisabled();
    await user.click(close);
    // The confirmation dialog names the action before anything posts.
    expect(await screen.findByRole("alertdialog")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "accounting.close.confirm_action" }));
    await waitFor(() => {
      expect(calls).toContain("POST /api/v1/accounting/periods/period-2/close");
    });
  });

  it("shows the server message in an alert on failure", async () => {
    const user = userEvent.setup();
    stubBackend({ "/periods/period-2/close": "close earlier periods first" });
    render(shell());
    await user.click(
      await screen.findByRole("button", {
        name: "accounting.close.period_close 2026-02",
      }),
    );
    await user.click(screen.getByRole("button", { name: "accounting.close.confirm_action" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("close earlier periods first");
  });

  it("disables the year close while busy or without a retained account", async () => {
    stubBackend();
    render(shell());
    await screen.findByText("2026-02");
    const closeYear = screen.getByRole("button", { name: "accounting.close.title" });
    expect(closeYear).toBeDisabled();
  });
});
