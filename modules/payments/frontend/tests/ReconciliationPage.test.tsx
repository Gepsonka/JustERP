import { I18nProvider } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import type { ReactElement, ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ReconciliationPage } from "../src/ReconciliationPage.js";
import "../src/index.js";

const ACCOUNT = {
  id: "bank-1",
  name: "BANK-00001",
  bank_name: "Main Bank",
  account_number: "123",
  iban: null,
  account: "acc-bank",
  currency_code: "USD",
  active: true,
};

const PAYMENT = {
  id: "pay-1",
  name: "PAY-2026-00001",
  payment_type: "Receive",
  party: "ACME",
  posting_date: "2026-02-15",
  amount: "50.00",
  currency_code: "USD",
  reference: "TRX-1",
  bank_account: "bank-1",
  payment_account: "acc-bank",
};

const LINE = {
  id: "line-1",
  name: "BSL-00001",
  statement: "stmt-1",
  bank_account: "bank-1",
  line_date: "2026-02-15",
  description: "ACME transfer",
  amount: "50.00",
  currency_code: "USD",
  reference: "TRX-1",
  status: "Unmatched",
  payment_entry: null,
  payment_name: null as string | null,
  matched_amount: "0",
  version: 1,
  suggestions: [{ payment_entry: PAYMENT, score: 95, remaining_amount: "50.00" }],
};

function reconciliation(status: "Unmatched" | "Matched", paymentEntry: string | null) {
  return {
    bank_account: ACCOUNT,
    statement: {
      id: "stmt-1",
      name: "BST-2026-00001",
      bank_account: "bank-1",
      version: 3,
      statement_date: "2026-02-28",
      opening_balance: "0",
      closing_balance: "50.00",
      currency_code: "USD",
      source_file_name: "statement.csv",
    },
    lines: [
      {
        ...LINE,
        status,
        payment_entry: paymentEntry,
        matched_amount: paymentEntry === null ? "0" : "50.00",
        suggestions: paymentEntry === null ? LINE.suggestions : [],
      },
    ],
    payments: [PAYMENT],
    matched_totals: {},
    unmatched_amount: paymentEntry === null ? "50.00" : "0",
    summary: {
      gl_balance: "50.00",
      statement_closing_balance: "50.00",
      difference: "0.00",
      unmatched_amount: paymentEntry === null ? "50.00" : "0",
      currency_code: "USD",
      places: 2,
      as_of: "2026-02-28",
      gl_available: true,
      unavailable_reason: null,
    },
  };
}

function wrap(element: ReactElement): ReactNode {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <I18nProvider initialLanguage="en">{element}</I18nProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("ReconciliationPage", () => {
  it("loads the two panes and matches optimistically", async () => {
    const user = userEvent.setup();
    const calls: string[] = [];
    let didMatch = false;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        calls.push(`${init?.method ?? "GET"} ${url}`);
        let body: unknown = {};
        if (url.includes("payments.BankAccount")) body = { items: [ACCOUNT] };
        else if (url.includes("/reconciliation")) {
          body = reconciliation(didMatch ? "Matched" : "Unmatched", didMatch ? "pay-1" : null);
        } else if (url.includes("/match")) {
          didMatch = true;
          body = { line: { ...LINE, status: "Matched" } };
        }
        return Promise.resolve(Response.json(body, { status: 200 }));
      }),
    );
    render(wrap(<ReconciliationPage />));
    expect(await screen.findByText("ACME transfer")).toBeInTheDocument();
    expect(screen.getByText("Main Bank")).toBeInTheDocument();
    expect(screen.getAllByText("$50.00").length).toBeGreaterThan(0);
    expect(screen.getByText(/PAY-2026-00001/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Match" }));
    await waitFor(() =>
      expect(calls).toContain("POST /api/v1/payments/statement-lines/line-1/match"),
    );
    await waitFor(() => expect(screen.getByText("Matched")).toBeInTheDocument());
  });

  it("shows the optimistic match before the server answers, then rolls it back", async () => {
    const user = userEvent.setup();
    let finishMatch: ((value: unknown) => void) | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve(Response.json({ items: [ACCOUNT] }, { status: 200 }));
        }
        if (url.includes("/reconciliation")) {
          return Promise.resolve(Response.json(reconciliation("Unmatched", null), { status: 200 }));
        }
        if (url.includes("/match") && init?.method === "POST") {
          return new Promise((resolve) => {
            const previous = finishMatch;
            finishMatch = (value) => {
              previous?.(value);
              resolve(value);
            };
          });
        }
        return Promise.resolve(Response.json({}, { status: 200 }));
      }),
    );
    render(wrap(<ReconciliationPage />));
    expect(await screen.findByText("ACME transfer")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Match" }));
    await waitFor(() => expect(screen.getByText("Matched")).toBeInTheDocument());
    finishMatch?.(Response.json({ title: "payment is used up" }, { status: 400 }));
    expect(await screen.findByRole("alert")).toHaveTextContent("payment is used up");
    expect(screen.getByRole("option", { name: /ACME transfer/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByText("Unmatched")).toBeInTheDocument();
  });

  it("un-matches a line and shows the payment name, not its UUID", async () => {
    const user = userEvent.setup();
    let didUnmatch = false;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve(Response.json({ items: [ACCOUNT] }, { status: 200 }));
        }
        if (url.includes("/reconciliation")) {
          const body = didUnmatch
            ? reconciliation("Unmatched", null)
            : reconciliation("Matched", "pay-1");
          if (body.lines[0] !== undefined) body.lines[0].payment_name = "PAY-2026-00001";
          return Promise.resolve(Response.json(body, { status: 200 }));
        }
        if (url.includes("/unmatch") && init?.method === "POST") {
          didUnmatch = true;
          return Promise.resolve(
            Response.json({ line: { ...LINE, status: "Unmatched" } }, { status: 200 }),
          );
        }
        return Promise.resolve(Response.json({}, { status: 200 }));
      }),
    );
    render(wrap(<ReconciliationPage />));
    expect(await screen.findByText(/PAY-2026-00001/)).toBeInTheDocument();
    expect(screen.queryByText("pay-1")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Un-match" }));
    await waitFor(() => expect(screen.getByText("Unmatched")).toBeInTheDocument());
  });

  it("rolls back the optimistic un-match when the server refuses it", async () => {
    const user = userEvent.setup();
    let finishUnmatch: ((value: unknown) => void) | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve(Response.json({ items: [ACCOUNT] }, { status: 200 }));
        }
        if (url.includes("/reconciliation")) {
          const body = reconciliation("Matched", "pay-1");
          if (body.lines[0] !== undefined) body.lines[0].payment_name = "PAY-2026-00001";
          return Promise.resolve(Response.json(body, { status: 200 }));
        }
        if (url.includes("/unmatch") && init?.method === "POST") {
          return new Promise((resolve) => {
            const previous = finishUnmatch;
            finishUnmatch = (value) => {
              previous?.(value);
              resolve(value);
            };
          });
        }
        return Promise.resolve(Response.json({}, { status: 200 }));
      }),
    );
    render(wrap(<ReconciliationPage />));
    await screen.findByText(/PAY-2026-00001/);
    await user.click(screen.getByRole("button", { name: "Un-match" }));
    await waitFor(() => expect(screen.getByText("Unmatched")).toBeInTheDocument());
    const scrolled = vi.spyOn(Element.prototype, "scrollIntoView");
    finishUnmatch?.(Response.json({ title: "line is locked" }, { status: 400 }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("line is locked");
    expect(scrolled.mock.contexts).toContain(alert);
    expect(screen.getByText("Matched")).toBeInTheDocument();
  });

  it("creates and matches a payment from the selected line", async () => {
    const user = userEvent.setup();
    let didCreate = false;
    const calls: string[] = [];
    const bodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        calls.push(`${init?.method ?? "GET"} ${url}`);
        // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
        if (init?.body !== undefined) bodies.push(JSON.parse(String(init.body)));
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve(Response.json({ items: [ACCOUNT] }, { status: 200 }));
        }
        if (url.includes("/reconciliation")) {
          return Promise.resolve(
            Response.json(
              didCreate ? reconciliation("Matched", "pay-1") : reconciliation("Unmatched", null),
            ),
          );
        }
        if (url.includes("/create-payment") && init?.method === "POST") {
          didCreate = true;
          return Promise.resolve(Response.json({ payment: PAYMENT, line: LINE }, { status: 200 }));
        }
        return Promise.resolve(Response.json({}, { status: 200 }));
      }),
    );
    render(wrap(<ReconciliationPage />));
    expect(await screen.findByText("ACME transfer")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Party"), "ACME");
    await user.click(screen.getByRole("button", { name: "Create payment" }));
    await waitFor(() =>
      expect(calls).toContain("POST /api/v1/payments/statement-lines/line-1/create-payment"),
    );
    expect(bodies).toContainEqual({ party: "ACME" });
    await waitFor(() => expect(screen.getByText("Matched")).toBeInTheDocument());
    // Submitted at once: nothing waits.
    expect(screen.queryByText(/waits for its approval/)).not.toBeInTheDocument();
  });

  it("says that a payment under an approval workflow waits as a draft", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string) => {
        const body = url.includes("payments.BankAccount")
          ? { items: [ACCOUNT] }
          : url.includes("/create-payment")
            ? { payment: { id: "pay-9", name: "PAY-00009", version: 1, docstatus: 0 }, line: LINE }
            : reconciliation("Unmatched", null);
        return Promise.resolve(Response.json(body, { status: 200 }));
      }),
    );
    render(wrap(<ReconciliationPage />));
    await user.type(await screen.findByLabelText("Party"), "ACME");
    await user.click(screen.getByRole("button", { name: "Create payment" }));
    const notice = await screen.findByRole("link", { name: /PAY-00009.*waits for its approval/ });
    expect(notice).toHaveAttribute("href", "/app/payments.PaymentEntry/pay-9");
    expect(screen.queryByText("Matched")).not.toBeInTheDocument();
  });

  it("supports roving focus with Arrow keys and Enter/Space selection", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string) => {
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve(Response.json({ items: [ACCOUNT] }, { status: 200 }));
        }
        if (url.includes("/reconciliation")) {
          const body = reconciliation("Unmatched", null);
          body.lines.push({
            ...LINE,
            id: "line-2",
            name: "BSL-00002",
            description: "Second transfer",
            reference: "TRX-2",
            status: "Unmatched" as const,
            payment_entry: null,
            payment_name: null as string | null,
            matched_amount: "0",
            version: 1,
            suggestions: [],
          });
          return Promise.resolve(Response.json(body, { status: 200 }));
        }
        return Promise.resolve(Response.json({}, { status: 200 }));
      }),
    );
    render(wrap(<ReconciliationPage />));
    const first = await screen.findByRole("option", { name: /ACME transfer/ });
    const second = screen.getByRole("option", { name: /Second transfer/ });
    first.focus();
    await user.keyboard("{ArrowDown}");
    expect(second).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(second);
    first.focus();
    await user.keyboard(" ");
    expect(first).toHaveAttribute("aria-selected", "true");
    second.focus();
    await user.keyboard("{Enter}");
    expect(second).toHaveAttribute("aria-selected", "true");
  });

  const rights = (may: boolean) =>
    Response.json({ caller_rights: { create: true, delete: may } }, { status: 200 });

  it("deletes the statement shown after a question, and says why it can't", async () => {
    const user = userEvent.setup();
    const deleted: unknown[] = [];
    let fetched = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve(Response.json({ items: [ACCOUNT] }));
        }
        if (url.includes("/api/v1/meta/payments.BankStatement")) {
          return Promise.resolve(rights(true));
        }
        if (init?.method === "DELETE") {
          deleted.push([url, init.body]);
          return Promise.resolve(
            deleted.length === 1
              ? Response.json({ detail: "1 line of it has a payment." }, { status: 409 })
              : new Response(null, { status: 204 }),
          );
        }
        fetched += 1;
        return Promise.resolve(Response.json(reconciliation("Unmatched", null)));
      }),
    );
    render(wrap(<ReconciliationPage />));
    expect(await screen.findByText("Statement BST-2026-00001 of Feb 28, 2026")).toBeVisible();
    await user.click(await screen.findByRole("button", { name: "Delete statement" }));
    const question = screen.getByRole("alertdialog", { name: "Delete BST-2026-00001?" });
    expect(deleted).toEqual([]);
    const confirm = within(question).getByRole("button", { name: "Delete statement" });
    await user.click(confirm);
    expect(await within(question).findByRole("alert")).toHaveTextContent("1 line of it");
    await user.click(confirm);
    await waitFor(() => expect(question).not.toBeInTheDocument());
    const request = ["/api/v1/resource/payments.BankStatement/stmt-1", '{"version":3}'];
    expect(deleted).toEqual([request, request]);
    await waitFor(() => expect(fetched).toBe(2));
  });

  /** The page, with `answer` as what comes back when it asks for the rights. */
  async function openWithRights(answer: () => Promise<Response>) {
    const asked = vi.fn(answer);
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string) => {
        if (url.includes("/api/v1/meta/payments.BankStatement")) return asked();
        const body = url.includes("payments.BankAccount")
          ? { items: [ACCOUNT] }
          : reconciliation("Unmatched", null);
        return Promise.resolve(Response.json(body));
      }),
    );
    render(wrap(<ReconciliationPage />));
    await screen.findByText("ACME transfer");
    await waitFor(() => expect(asked).toHaveBeenCalled());
  }

  async function expectUsableWithoutDelete() {
    expect(screen.getByText("Statement BST-2026-00001 of Feb 28, 2026")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Delete statement" })).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Party"), "ACME");
    expect(screen.getByRole("button", { name: "Create payment" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Match" })).toBeEnabled();
  }

  it.each([
    ["are refused", () => Promise.resolve(Response.json({ detail: "no" }, { status: 403 }))],
    ["fail", () => Promise.resolve(new Response("broken", { status: 500 }))],
    ["get lost", () => Promise.reject(new TypeError("Failed to fetch"))],
    ["are not named", () => Promise.resolve(Response.json({}))],
  ])("stays usable, without deleting, when the rights %s", async (_name, answer) => {
    await openWithRights(answer);
    await expectUsableWithoutDelete();
  });

  it("is usable while the rights are on their way, and offers deleting afterwards", async () => {
    let arrive: (answer: Response) => void = () => undefined;
    await openWithRights(() => new Promise((resolve) => (arrive = resolve)));
    await expectUsableWithoutDelete();
    arrive(rights(true));
    expect(await screen.findByRole("button", { name: "Delete statement" })).toBeVisible();
  });

  /** The import dialog with a file and a date; `answers` are for one import each. */
  async function openImport(...answers: Response[]) {
    return openImportAs({ mayDelete: true }, ...answers);
  }

  async function openImportAs({ mayDelete }: { mayDelete: boolean }, ...answers: Response[]) {
    const user = userEvent.setup();
    const bodies: Record<string, unknown>[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url: string, init?: RequestInit) => {
        if (url.includes("payments.BankAccount")) {
          return Promise.resolve(Response.json({ items: [ACCOUNT] }, { status: 200 }));
        }
        if (url.includes("/reconciliation")) {
          return Promise.resolve(Response.json(reconciliation("Unmatched", null), { status: 200 }));
        }
        if (url.includes("/statements/import") && init?.method === "POST") {
          // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
          bodies.push(JSON.parse(String(init.body)) as Record<string, unknown>);
          return Promise.resolve(answers[bodies.length - 1]);
        }
        return Promise.resolve(rights(mayDelete));
      }),
    );
    render(wrap(<ReconciliationPage />));
    await screen.findByText("ACME transfer");
    await user.click(screen.getByRole("button", { name: "Import CSV" }));
    for (const label of ["Numbers are written", "Dates are written"]) {
      expect(screen.getByRole("combobox", { name: label })).toHaveTextContent(
        "As the file shows it",
      );
    }
    const file = new File(
      ["Date;Description;Amount;Reference\n15.02.2026;One;1.234,56;REF\n"],
      "statement.csv",
      {
        type: "text/csv",
      },
    );
    await user.upload(screen.getByLabelText("CSV file"), file);
    fireEvent.change(screen.getByLabelText("Statement date"), {
      target: { value: "2026-02-28" },
    });
    return { user, bodies };
  }

  const imported = (created: boolean, count = 1, more: Record<string, unknown> = {}) =>
    Response.json(
      {
        statement: { id: "stmt-1", name: "BST-2026-00001", currency_code: "USD" },
        created,
        line_count: count,
        lines_with_payment: 0,
        read_as: [],
        ...more,
      },
      { status: 200 },
    );

  async function choose(user: UserEvent, label: string, option: string) {
    await user.click(screen.getByRole("combobox", { name: label }));
    await user.click(screen.getByRole("option", { name: option }));
  }

  it("leaves to the file how it is written, and never takes what is usual", async () => {
    const refusal =
      "Nothing was imported. “03.04.2026” in row 2 can be read as more than one date.";
    const { user, bodies } = await openImport(
      Response.json({ detail: refusal }, { status: 400 }),
      imported(true, 2),
    );
    for (const label of ["Numbers are written", "Dates are written"]) {
      expect(screen.getByRole("combobox", { name: label })).toHaveTextContent(
        "As the file shows it",
      );
    }
    await user.click(screen.getByRole("button", { name: "Import" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(refusal);
    expect(bodies[0]).not.toHaveProperty("date_order");
    expect(bodies[0]).not.toHaveProperty("decimal_sign");
    await choose(user, "Dates are written", "Day first (31.01.2026)");
    await user.click(screen.getByRole("button", { name: "Import" }));
    expect(await screen.findByText("Imported 2 statement lines.")).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(bodies[1]).toMatchObject({ date_order: "dmy" });
    expect(bodies[1]).not.toHaveProperty("decimal_sign");
  });

  it("says that a file was imported before, and drops the last result", async () => {
    const { user } = await openImport(
      imported(true),
      Response.json({ detail: "Nothing was imported." }, { status: 400 }),
      imported(false),
    );
    const submit = screen.getByRole("button", { name: "Import" });
    await user.click(submit);
    expect(await screen.findByText("Imported 1 statement line.")).toBeVisible();
    await user.click(submit);
    expect(await screen.findByRole("alert")).toHaveTextContent("Nothing was imported.");
    expect(screen.queryByText(/Imported 1/)).not.toBeInTheDocument();
    await user.click(submit);
    expect(
      await screen.findByText(
        /This file was imported before as BST-2026-00001, and nothing changed\. If it was read/,
      ),
    ).toBeVisible();
    expect(screen.queryByText(/Imported 1/)).not.toBeInTheDocument();
  });

  it("replaces a statement that was read in the wrong way, after a question", async () => {
    const { user, bodies } = await openImport(
      imported(false, 2),
      Response.json({ detail: "Nothing was imported. Choose." }, { status: 400 }),
      imported(true, 2, { statement: { id: "stmt-2", name: "BST-2", currency_code: "USD" } }),
    );
    await user.click(screen.getByRole("button", { name: "Import" }));
    await user.click(await screen.findByRole("button", { name: "Replace statement" }));
    const question = screen.getByRole("alertdialog", { name: "Replace BST-2026-00001?" });
    expect(question).toHaveTextContent("The statement is deleted with all 2 lines");
    const confirm = within(question).getByRole("button", { name: "Replace statement" });
    await user.click(confirm);
    expect(await within(question).findByRole("alert")).toHaveTextContent("Choose.");
    await user.click(within(question).getByRole("button", { name: "Cancel" }));
    expect(bodies).toHaveLength(2);

    await choose(user, "Dates are written", "Day first (31.01.2026)");
    await user.click(screen.getByRole("button", { name: "Replace statement" }));
    await user.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "Replace statement" }),
    );
    expect(await screen.findByText("Imported 2 statement lines.")).toBeVisible();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Replace statement" })).not.toBeInTheDocument();
    expect(bodies[0]).not.toHaveProperty("replaces");
    expect(bodies[2]).toEqual({ ...bodies[0], date_order: "dmy", replaces: "stmt-1" });
  });

  it.each([
    [true, 2, /It can't be replaced, because 2 lines of it have a payment\./],
    [false, 0, /nothing changed\.$/],
  ])("offers no replacement (may delete: %s, paid lines: %i)", async (mayDelete, paid, said) => {
    const { user } = await openImportAs(
      { mayDelete },
      imported(false, 2, { lines_with_payment: paid }),
    );
    await user.click(screen.getByRole("button", { name: "Import" }));
    expect(await screen.findByText(said)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Replace statement" })).not.toBeInTheDocument();
  });

  it("shows how it read what could be another date or amount", async () => {
    const { user } = await openImport(
      imported(true, 2, {
        read_as: [
          { field: "date", row: 2, written: "03.04.2026", value: "2026-03-04" },
          { field: "amount", row: 3, written: "1.234", value: "1234" },
        ],
      }),
    );
    await user.click(screen.getByRole("button", { name: "Import" }));
    expect(
      await screen.findByText(/“03\.04\.2026” in row 2 was read as March 4, 2026\./),
    ).toBeVisible();
    expect(screen.getByText(/“1\.234” in row 3 was read as \$1,234\.00\./)).toBeVisible();
    expect(screen.getByText(/^If that is wrong, choose above/)).toBeVisible();
  });

  it("does not take the choices for the next file", async () => {
    const { user } = await openImport();
    await choose(user, "Dates are written", "Day first (31.01.2026)");
    await user.upload(screen.getByLabelText("CSV file"), new File(["Date"], "next.csv"));
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Dates are written" })).toHaveTextContent(
        "As the file shows it",
      ),
    );
  });

  it("takes the reference column only from a file that has it", async () => {
    const { user, bodies } = await openImport(imported(true), imported(true));
    const reference = screen.getByLabelText("Reference column");
    const choose = (text: string) =>
      user.upload(screen.getByLabelText("CSV file"), new File([text], "next.csv"));
    await waitFor(() => expect(reference).toHaveValue("Reference"));
    await choose("Date,Description,Amount\n2026-02-15,Reference,10.00\n");
    await waitFor(() => expect(reference).toHaveValue(""));
    await user.click(screen.getByRole("button", { name: "Import" }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]?.mapping).toEqual({
      date: "Date",
      description: "Description",
      amount: "Amount",
    });

    await choose('\n"Date";"Reference"\n');
    await waitFor(() => expect(reference).toHaveValue("Reference"));
    await user.clear(reference);
    await user.type(reference, "Note");
    await choose("Date,Amount,Reference,Note\n");
    await waitFor(async () => {
      await user.click(screen.getByRole("button", { name: "Import" }));
      expect(bodies.at(-1)?.csv_text).toBe("Date,Amount,Reference,Note\n");
    });
    expect(reference).toHaveValue("Note");
  });

  it("submits how the file writes numbers and dates, and the opening balance", async () => {
    const { user, bodies } = await openImport(imported(true));
    await user.type(screen.getByLabelText("Opening balance (optional)"), "nothing");
    await user.click(screen.getByRole("button", { name: "Import" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter the opening and closing");
    await user.clear(screen.getByLabelText("Opening balance (optional)"));
    await user.clear(screen.getByLabelText("Closing balance"));
    await user.type(screen.getByLabelText("Closing balance"), "1.234,50");
    await choose(user, "Numbers are written", "With a decimal comma (1234,56)");
    await choose(user, "Dates are written", "Day first (31.01.2026)");
    await user.click(screen.getByRole("button", { name: "Import" }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({
      opening_balance: "0",
      closing_balance: "1234.50",
      decimal_sign: ",",
      date_order: "dmy",
      mapping: {
        date: "Date",
        description: "Description",
        amount: "Amount",
        reference: "Reference",
      },
    });
    expect(await screen.findByText(/Imported 1 statement line/)).toBeInTheDocument();
  });
});
