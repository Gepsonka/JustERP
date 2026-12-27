import { I18nProvider } from "@justerp/engine";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MakeDeliveryButton } from "../src/MakeDeliveryButton.js";
// Side-effect import: registers the module catalog loaders (issue 254 §5),
// so these tests prove the real load path, not a stubbed one.
import "../src/index.js";

const ORDER = {
  status: "To Deliver",
  lines: [
    { id: "line-1", item: "item-a", qty: "3", rate: "40.00" },
    { id: "line-2", item: "item-b", qty: "1", rate: "7.50" },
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
    <MemoryRouter initialEntries={["/app/sales.SalesOrder/o1"]}>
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

describe("MakeDeliveryButton", () => {
  it("renders nothing for other entities", () => {
    mockFetch(() => ({}));
    renderButton(
      <MakeDeliveryButton entity="sales.Quotation" documentId="q1" doc={{}} docstatus={null} />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("renders nothing for a draft order", () => {
    mockFetch(() => ({}));
    renderButton(
      <MakeDeliveryButton
        entity="sales.SalesOrder"
        documentId="o1"
        doc={{ status: "Draft" }}
        docstatus={0}
      />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("renders nothing for a completed order", () => {
    mockFetch(() => ({}));
    renderButton(
      <MakeDeliveryButton
        entity="sales.SalesOrder"
        documentId="o1"
        doc={{ status: "Completed" }}
        docstatus={1}
      />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("ships all remaining quantities and navigates to the note", async () => {
    const { calls, bodies } = mockFetch((url, init) => {
      if (init?.method === "POST") return { id: "note-1", name: "SAL-DN-00001" };
      return WAREHOUSES;
    });
    const reloaded: string[] = [];
    renderButton(
      <MakeDeliveryButton
        entity="sales.SalesOrder"
        documentId="o1"
        doc={ORDER}
        docstatus={1}
        reload={() => {
          reloaded.push("reload");
        }}
      />,
    );
    fireEvent.click(await screen.findByText("Create Delivery Note"));
    // Warehouses load when the dialog opens (no request before that).
    expect(await screen.findByText("Main")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Warehouse"), { target: { value: "w1" } });
    fireEvent.click(screen.getByRole("button", { name: "Create delivery note" }));
    await waitFor(() => expect(calls).toContain("POST /api/v1/sales/orders/o1/make-delivery"));
    const post = vi.mocked(fetch).mock.calls.find(([, init]) => init?.method === "POST");
    expect(new Headers(post?.[1]?.headers).get("Idempotency-Key")).toBeTruthy();
    // Default mode ships everything: no explicit lines travel.
    expect(JSON.parse(String(bodies[bodies.length - 1]))).toEqual({ warehouse: "w1" });
    expect(reloaded).toEqual(["reload"]);
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent("/app/sales.DeliveryNote/note-1"),
    );
  });

  it("requires a warehouse before creating", async () => {
    const { calls } = mockFetch(() => WAREHOUSES);
    renderButton(
      <MakeDeliveryButton entity="sales.SalesOrder" documentId="o1" doc={ORDER} docstatus={1} />,
    );
    fireEvent.click(await screen.findByText("Create Delivery Note"));
    expect(await screen.findByText("Main")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Create delivery note" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/warehouse/i);
    expect(calls.filter((call) => call.startsWith("POST"))).toHaveLength(0);
  });

  it("ships a partial selection with edited quantities", async () => {
    const { bodies } = mockFetch((url, init) => {
      if (init?.method === "POST") return { id: "note-2", name: "SAL-DN-00002" };
      return WAREHOUSES;
    });
    renderButton(
      <MakeDeliveryButton entity="sales.SalesOrder" documentId="o1" doc={ORDER} docstatus={1} />,
    );
    fireEvent.click(await screen.findByText("Create Delivery Note"));
    expect(await screen.findByText("Main")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Warehouse"), { target: { value: "w1" } });
    fireEvent.click(screen.getByText("Choose lines and quantities"));
    // Drop the second line, halve the first.
    fireEvent.click(screen.getByLabelText("Include 2"));
    fireEvent.change(screen.getByLabelText("Quantity 1"), { target: { value: "1.5" } });
    fireEvent.click(screen.getByRole("button", { name: "Create delivery note" }));
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent("/app/sales.DeliveryNote/note-2"),
    );
    expect(JSON.parse(String(bodies[bodies.length - 1]))).toEqual({
      warehouse: "w1",
      lines: [{ sales_order_line: "line-1", qty: "1.5" }],
    });
  });

  it("reports a 409 fully-delivered order in the dialog", async () => {
    mockFetch((url, init) => (init?.method === "POST" ? 409 : WAREHOUSES));
    renderButton(
      <MakeDeliveryButton entity="sales.SalesOrder" documentId="o1" doc={ORDER} docstatus={1} />,
    );
    fireEvent.click(await screen.findByText("Create Delivery Note"));
    expect(await screen.findByText("Main")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Warehouse"), { target: { value: "w1" } });
    fireEvent.click(screen.getByRole("button", { name: "Create delivery note" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByTestId("location")).toHaveTextContent("/app/sales.SalesOrder/o1");
  });
});
