import { I18nProvider } from "@justerp/engine";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RegisterPaymentButton } from "../src/RegisterPaymentButton.js";
// Side-effect import: registers the real module catalog loaders.
import "../src/index.js";

// The real LinkWidget opens a portalled combobox that jsdom keeps hidden
// inside a modal dialog; this test is about the dialog submit payload, so
// replace only that widget with a plain labelled input.
vi.mock("@justerp/ui", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@justerp/ui")>();
  const React = await import("react");
  return {
    ...actual,
    LinkWidget: (props: {
      def: { label: string };
      onChange: (value: unknown) => void;
      disabled?: boolean;
    }) =>
      React.createElement("input", {
        "aria-label": props.def.label,
        disabled: props.disabled,
        onChange: (event: { target: { value: string } }) => props.onChange(event.target.value),
      }),
  };
});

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

  it("still renders nothing for a draft or read-only invoice", () => {
    mockFetch(() => ({}));
    const { unmount } = renderButton(
      <RegisterPaymentButton
        entity="invoicing.SalesInvoice"
        documentId="inv-1"
        doc={DOC}
        docstatus={0}
      />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    unmount();
    renderButton(
      <RegisterPaymentButton
        entity="invoicing.SalesInvoice"
        documentId="inv-1"
        doc={DOC}
        docstatus={1}
        canWrite={false}
      />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("submits the dialog with a blank reference omitted", async () => {
    const user = userEvent.setup();
    const { calls, bodies } = mockFetch((url, init) => {
      if (url.includes("/register-payment") && init?.method === "POST") {
        return {
          payment: { id: "pay-1", name: "PAY-2026-00001", version: 1 },
          invoice: { id: "inv-1" },
        };
      }
      return {};
    });
    renderButton(
      <RegisterPaymentButton
        entity="invoicing.SalesInvoice"
        documentId="inv-1"
        doc={DOC}
        docstatus={1}
      />,
    );
    fireEvent.click(await screen.findByText("Register payment"));
    await user.type(screen.getByLabelText("Payment account"), "acc-1");
    fireEvent.click(screen.getByRole("button", { name: "Record payment" }));
    await waitFor(() =>
      expect(calls).toContain(
        "POST /api/v1/payments/invoices/invoicing.SalesInvoice/inv-1/register-payment",
      ),
    );
    const body = JSON.parse(String(bodies[bodies.length - 1])) as Record<string, unknown>;
    expect(body.payment_account).toBe("acc-1");
    expect("reference" in body).toBe(false);
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent("/app/payments.PaymentEntry/pay-1"),
    );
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
    expect(screen.getByLabelText<HTMLInputElement>("Posting date").value).toMatch(
      /^\d{4}-\d{2}-\d{2}$/,
    );
    expect(screen.getByText(/100.00 USD/)).toBeInTheDocument();
  });

  // The page belongs to another module: it says nothing about this right.
  it.each([
    ["may not create", { caller_rights: { create: false } }],
    ["may not read", 403],
  ])("is not offered to a caller who %s the record it writes", async (_, meta) => {
    const { calls } = mockFetch(() => meta);
    renderButton(
      <RegisterPaymentButton
        entity="invoicing.SalesInvoice"
        documentId="inv-1"
        doc={DOC}
        docstatus={1}
      />,
    );
    await waitFor(() => expect(calls).toContain("GET /api/v1/meta/payments.PaymentEntry"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
