import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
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

const ACCOUNTS = [
  { id: "acc-capital", account_name: "Share Capital", account_code: "3100" },
  { id: "acc-retained", account_name: "Retained Earnings", account_code: "3200" },
  { id: "acc-reserve", account_name: "Capital Reserve", account_code: "3300" },
];

/** While `held` is set, account searches wait for it. */
const search: { held: Promise<void> | null; answer: () => void } = {
  held: null,
  answer: () => undefined,
};

function holdSearch(): void {
  search.held = new Promise((resolve) => {
    search.answer = resolve;
  });
}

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
      if (url.includes("/accounting.Account/search")) {
        await search.held;
        const text = new URL(url, "http://localhost").searchParams.get("q") ?? "";
        const items = ACCOUNTS.filter(({ account_name }) =>
          account_name.toLowerCase().includes(text.toLowerCase()),
        );
        return Response.json({ items });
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
  search.held = null;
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

  describe("the account for the year's result", () => {
    const account = (): HTMLElement =>
      screen.getByRole("combobox", { name: "accounting.close.retained" });
    const closeYear = (): HTMLElement =>
      screen.getByRole("button", { name: "accounting.close.title" });

    async function typeAccount(user: UserEvent, text: string): Promise<void> {
      act(() => account().focus());
      await user.keyboard(`${text}{Tab}`);
    }

    async function pickShareCapital(user: UserEvent): Promise<void> {
      await screen.findByText("2026-02");
      await typeAccount(user, "share");
      await waitFor(() => expect(closeYear()).toBeEnabled());
    }

    it("is the one typed last, and known before the confirmation opens", async () => {
      const user = userEvent.setup();
      const { calls } = stubBackend();
      render(shell());
      await pickShareCapital(user);
      holdSearch();
      await typeAccount(user, "retained");
      await user.click(closeYear());
      expect(closeYear()).toBeDisabled();
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
      search.answer();
      expect(await screen.findByRole("alertdialog")).toBeVisible();
      await user.click(screen.getByRole("button", { name: "accounting.close.confirm_action" }));
      await waitFor(() =>
        expect(calls).toContain(
          "POST /api/v1/accounting/years/year-1/close?retained_earnings_account=acc-retained",
        ),
      );
    });

    it.each(["capital", "zzz"])("asks nothing while “%s” is unclear", async (text) => {
      const user = userEvent.setup();
      stubBackend();
      render(shell());
      await pickShareCapital(user);
      holdSearch();
      await typeAccount(user, text);
      await user.click(closeYear());
      search.answer();
      expect(await screen.findByRole("alert")).toBeVisible();
      await waitFor(() => expect(closeYear()).toBeEnabled());
      await user.click(closeYear());
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    });
  });
});
