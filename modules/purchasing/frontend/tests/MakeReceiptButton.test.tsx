import { I18nProvider } from "@justerp/engine";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MakeReceiptButton } from "../src/MakeReceiptButton.js";
// Side-effect import: registers the module catalog loaders (issue 254 §5),
// so these tests prove the real load path, not a stubbed one.
import "../src/index.js";

const ORDER = {
  lines: [
    { id: "line-1", item: "item-b", qty: "10", rate: "100" },
    { id: "line-2", item: "item-c", qty: "2", rate: "5" },
  ],
};

const WAREHOUSES = { items: [{ id: "w1", warehouse_name: "Main" }] };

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

/** Render the button under the real i18n provider with a router. */
function renderButton(element: ReactElement): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={["/app/purchasing.PurchaseOrder/o1"]}>
      <I18nProvider initialLanguage="en">
        {element}
        <LocationProbe />
      </I18nProvider>
    </MemoryRouter>,
  );
}

const APPROVED = {
  entity: "purchasing.PurchaseOrder",
  documentId: "o1",
  doc: ORDER,
  docstatus: 1 as const,
  workflowState: "Approved",
};

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("MakeReceiptButton", () => {
  it("renders nothing for other entities", () => {
    mockFetch(() => ({}));
    renderButton(
      <MakeReceiptButton entity="purchasing.Supplier" documentId="s1" doc={{}} docstatus={null} />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("renders nothing before approval", () => {
    mockFetch(() => ({}));
    renderButton(
      <MakeReceiptButton {...APPROVED} workflowState="Pending Approval" docstatus={0} />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("renders nothing for a draft order", () => {
    mockFetch(() => ({}));
    renderButton(<MakeReceiptButton {...APPROVED} workflowState={null} docstatus={0} />);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it.each(["Draft", "Pending Approval", "Rejected", null])(
    "renders nothing for an order submitted without its approval (%s)",
    (workflowState) => {
      mockFetch(() => ({}));
      renderButton(<MakeReceiptButton {...APPROVED} workflowState={workflowState} />);
      expect(screen.queryByRole("button")).not.toBeInTheDocument();
    },
  );

  it("is offered in a company's own stage after the approval", () => {
    mockFetch(() => ({}));
    renderButton(<MakeReceiptButton {...APPROVED} workflowState="Sent" />);
    expect(screen.getByRole("button")).toBeInTheDocument();
  });

  it("receives all remaining quantities and navigates to the receipt", async () => {
    const { calls, bodies } = mockFetch((url, init) => {
      if (init?.method === "POST") {
        return {
          receipt: { id: "receipt-1", name: "PUR-RCT-00001", version: 1 },
          order: { id: "o1", name: "PUR-ORD-00001", version: 2 },
        };
      }
      return WAREHOUSES;
    });
    renderButton(<MakeReceiptButton {...APPROVED} />);
    fireEvent.click(await screen.findByText("Create Receipt"));
    // Warehouses load when the dialog opens (no request before that).
    expect(await screen.findByText("Main")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Warehouse"), { target: { value: "w1" } });
    fireEvent.click(screen.getByRole("button", { name: "Create receipt" }));
    await waitFor(() => expect(calls).toContain("POST /api/v1/purchasing/orders/o1/make-receipt"));
    const post = vi.mocked(fetch).mock.calls.find(([, init]) => init?.method === "POST");
    expect(new Headers(post?.[1]?.headers).get("Idempotency-Key")).toBeTruthy();
    // Default mode receives everything: no explicit lines travel.
    expect(JSON.parse(String(bodies[bodies.length - 1]))).toEqual({ warehouse: "w1" });
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent(
        "/app/purchasing.PurchaseReceipt/receipt-1",
      ),
    );
  });

  it("receives a partial selection with edited quantities", async () => {
    const { bodies } = mockFetch((url, init) => {
      if (init?.method === "POST") {
        return {
          receipt: { id: "receipt-2", name: "PUR-RCT-00002", version: 1 },
          order: { id: "o1", name: "PUR-ORD-00001", version: 2 },
        };
      }
      return WAREHOUSES;
    });
    renderButton(<MakeReceiptButton {...APPROVED} />);
    fireEvent.click(await screen.findByText("Create Receipt"));
    expect(await screen.findByText("Main")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Warehouse"), { target: { value: "w1" } });
    fireEvent.click(screen.getByText("Choose lines and quantities"));
    // Drop the second line, halve the first.
    fireEvent.click(screen.getByLabelText("Include 2"));
    fireEvent.change(screen.getByLabelText("Quantity 1"), { target: { value: "4" } });
    fireEvent.click(screen.getByRole("button", { name: "Create receipt" }));
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent(
        "/app/purchasing.PurchaseReceipt/receipt-2",
      ),
    );
    expect(JSON.parse(String(bodies[bodies.length - 1]))).toEqual({
      warehouse: "w1",
      lines: [{ purchase_order_line: "line-1", qty: "4" }],
    });
  });

  it("reports a 409 fully-received order in the dialog", async () => {
    mockFetch((url, init) => (init?.method === "POST" ? 409 : WAREHOUSES));
    renderButton(<MakeReceiptButton {...APPROVED} />);
    fireEvent.click(await screen.findByText("Create Receipt"));
    expect(await screen.findByText("Main")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Warehouse"), { target: { value: "w1" } });
    fireEvent.click(screen.getByRole("button", { name: "Create receipt" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByTestId("location")).toHaveTextContent("/app/purchasing.PurchaseOrder/o1");
  });
});
