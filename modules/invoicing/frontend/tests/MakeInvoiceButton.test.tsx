import { I18nProvider } from "@justerp/engine";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MakeInvoiceButton } from "../src/MakeInvoiceButton.js";
// Side-effect import: registers the module catalog loaders (issue 254 §5),
// so these tests prove the real load path, not a stubbed one.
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
      return Promise.resolve(Response.json(body, { status }));
    }),
  );
  return { calls, bodies };
}

/** Current pathname probe: asserts where the dialog navigated. */
function LocationProbe(): ReactElement {
  const location = useLocation();
  return <span data-testid="location">{location.pathname}</span>;
}

function renderButton(
  element: ReactElement,
  path = "/app/sales.SalesOrder/o1",
): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={[path]}>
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

describe("MakeInvoiceButton", () => {
  it("renders nothing for other entities", () => {
    mockFetch(() => ({}));
    renderButton(
      <MakeInvoiceButton entity="sales.Quotation" documentId="q1" doc={{}} docstatus={null} />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("renders nothing for a draft source or without the write grant", () => {
    mockFetch(() => ({}));
    const { unmount } = renderButton(
      <MakeInvoiceButton entity="sales.SalesOrder" documentId="o1" doc={{}} docstatus={0} />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    unmount();
    renderButton(
      <MakeInvoiceButton
        entity="sales.SalesOrder"
        documentId="o1"
        doc={{}}
        docstatus={1}
        canWrite={false}
      />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("creates a sales invoice from a submitted order and opens it", async () => {
    const { calls, bodies } = mockFetch((url, init) => {
      if (init?.method === "POST") {
        return { invoice: { id: "inv-1", name: "SINV-00001", version: 1 }, source: {} };
      }
      return {};
    });
    const reloaded: string[] = [];
    renderButton(
      <MakeInvoiceButton
        entity="sales.SalesOrder"
        documentId="o1"
        doc={{ name: "SAL-ORD-00001" }}
        docstatus={1}
        reload={() => reloaded.push("reload")}
      />,
    );
    fireEvent.click(await screen.findByText("Create Sales Invoice"));
    expect(screen.getByLabelText("Posting date")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Due date"), { target: { value: "2026-03-10" } });
    fireEvent.change(screen.getByLabelText("Exchange rate"), { target: { value: "0.9" } });
    fireEvent.click(screen.getByRole("button", { name: "Create invoice" }));
    await waitFor(() =>
      expect(calls).toContain("POST /api/v1/invoicing/sales-orders/o1/make-invoice"),
    );
    const post = vi.mocked(fetch).mock.calls.find(([, init]) => init?.method === "POST");
    expect(new Headers(post?.[1]?.headers).get("Idempotency-Key")).toBeTruthy();
    const body = JSON.parse(String(bodies[bodies.length - 1])) as Record<string, string>;
    expect(body).toMatchObject({ due_date: "2026-03-10", exchange_rate: "0.9" });
    expect(body.posting_date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(reloaded).toEqual(["reload"]);
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent("/app/invoicing.SalesInvoice/inv-1"),
    );
  });

  it("creates a purchase invoice from a receipt", async () => {
    const { calls } = mockFetch((url, init) => {
      if (init?.method === "POST") {
        return { invoice: { id: "pinv-1", name: "PINV-00001", version: 1 }, source: {} };
      }
      return {};
    });
    renderButton(
      <MakeInvoiceButton
        entity="purchasing.PurchaseReceipt"
        documentId="r1"
        doc={{ name: "PUR-RCT-00001" }}
        docstatus={1}
      />,
      "/app/purchasing.PurchaseReceipt/r1",
    );
    fireEvent.click(await screen.findByText("Create Purchase Invoice"));
    fireEvent.click(screen.getByRole("button", { name: "Create invoice" }));
    await waitFor(() =>
      expect(calls).toContain("POST /api/v1/invoicing/purchase-receipts/r1/make-invoice"),
    );
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent(
        "/app/invoicing.PurchaseInvoice/pinv-1",
      ),
    );
  });

  it("shows the server error and stays open", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((_url: string, init?: RequestInit) => {
        const refused = init?.method === "POST";
        return Promise.resolve(
          Response.json(refused ? { title: "nothing left to invoice" } : {}, {
            status: refused ? 409 : 200,
          }),
        );
      }),
    );
    renderButton(
      <MakeInvoiceButton entity="sales.DeliveryNote" documentId="d1" doc={{}} docstatus={1} />,
      "/app/sales.DeliveryNote/d1",
    );
    fireEvent.click(await screen.findByText("Create Sales Invoice"));
    fireEvent.click(screen.getByRole("button", { name: "Create invoice" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("nothing left to invoice");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  // The page belongs to another module: it says nothing about this right.
  it.each([
    ["may not create", { caller_rights: { create: false } }],
    ["may not read", 403],
  ])("is not offered to a caller who %s the record it writes", async (_, meta) => {
    const { calls } = mockFetch(() => meta);
    renderButton(
      <MakeInvoiceButton entity="sales.SalesOrder" documentId="o1" doc={{}} docstatus={1} />,
    );
    await waitFor(() => expect(calls).toContain("GET /api/v1/meta/invoicing.SalesInvoice"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
