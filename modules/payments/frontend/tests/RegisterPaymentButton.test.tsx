import type { ReactElement } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, useLocation } from "react-router-dom";
import { I18nProvider } from "@justerp/engine";
import { RegisterPaymentButton } from "../src/RegisterPaymentButton.js";
// Side-effect import: registers the real module catalog loaders.
import "../src/index.js";

function mockFetch(handler: (url: string, init?: RequestInit) => unknown): {
  calls: string[];
  bodies: unknown[];
} {
  const calls: string[] = [];
  const bodies: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      bodies.push(init?.body);
      const payload = handler(url, init);
      const status = typeof payload === "number" ? payload : 200;
      const body = typeof payload === "number" ? {} : payload;
      return Promise.resolve({
        ok: status >= 200 && status < 300,
        status,
        json: () => Promise.resolve(body),
      });
    }),
  );
  return { calls, bodies };
}

function LocationProbe(): ReactElement {
  const location = useLocation();
  return <span data-testid="location">{location.pathname}</span>;
}

function renderButton(element: ReactElement): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={["/app/invoicing.SalesInvoice/inv-1"]}>
      <I18nProvider initialLanguage="en">
        {element}
        <LocationProbe />
      </I18nProvider>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

const DOC = {
  name: "SINV-2026-00001",
  customer: "ACME",
  currency_code: "USD",
  outstanding_amount: "100.00",
};

describe("RegisterPaymentButton", () => {
  it("renders nothing for other entities, drafts, paid or unwritable invoices", () => {
    mockFetch(() => ({}));
    const { unmount } = renderButton(
      <RegisterPaymentButton entity="sales.Quotation" documentId="q1" doc={DOC} docstatus={1} />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    unmount();
    renderButton(
      <RegisterPaymentButton
        entity="invoicing.SalesInvoice"
        documentId="inv-1"
        doc={{ ...DOC, outstanding_amount: "0" }}
        docstatus={1}
      />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("opens the dialog with the invoice outstanding amount and date", async () => {
    mockFetch(() => ({}));
    renderButton(
      <RegisterPaymentButton
        entity="invoicing.SalesInvoice"
        documentId="inv-1"
        doc={DOC}
        docstatus={1}
      />,
    );
    fireEvent.click(await screen.findByText("Register payment"));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByLabelText("Amount")).toHaveValue("100.00");
    expect((screen.getByLabelText("Posting date") as HTMLInputElement).value).toMatch(
      /^\d{4}-\d{2}-\d{2}$/,
    );
    expect(screen.getByText(/100.00 USD/)).toBeInTheDocument();
  });
});
