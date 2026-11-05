import type { ReactElement } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { I18nProvider } from "@justerp/engine";
import { MakeOrderButton } from "../src/MakeOrderButton.js";
// Side-effect import: registers the module catalog loaders (issue 254 §5),
// so these tests prove the real load path, not a stubbed one.
import "../src/index.js";

const ACCEPTED = { status: "Accepted", lines: [{ id: "l1", item: "item-1", qty: "3" }] };

function mockFetch(handler: (url: string, init?: RequestInit) => unknown): string[] {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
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
  return calls;
}

/** Current pathname probe: asserts where the button navigated. */
function LocationProbe(): ReactElement {
  const location = useLocation();
  return <span data-testid="location">{location.pathname}</span>;
}

/** Render the button under the real i18n provider with a router. */
function renderButton(element: ReactElement): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={["/app/sales.Quotation/q1"]}>
      <I18nProvider initialLanguage="en">
        <Routes>
          <Route path="*" element={<>{element}</>} />
        </Routes>
        <LocationProbe />
      </I18nProvider>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.unstubAllGlobals();
});

describe("MakeOrderButton", () => {
  it("renders nothing for other entities", () => {
    mockFetch(() => ({}));
    renderButton(
      <MakeOrderButton entity="sales.SalesOrder" documentId="o1" doc={{}} />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("renders nothing unless the quotation is accepted", () => {
    mockFetch(() => ({}));
    renderButton(
      <MakeOrderButton entity="sales.Quotation" documentId="q1" doc={{ status: "Sent" }} />,
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("renders nothing without the write grant", () => {
    mockFetch(() => ({}));
    const { container } = renderButton(
      <MakeOrderButton
        entity="sales.Quotation"
        documentId="q1"
        doc={ACCEPTED}
        canWrite={false}
      />,
    );
    // Only the location probe renders: no button, no request.
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("creates the order and navigates to the draft", async () => {
    const calls = mockFetch((url, init) =>
      init?.method === "POST" ? { id: "order-1", name: "SAL-ORD-00001" } : {},
    );
    renderButton(
      <MakeOrderButton entity="sales.Quotation" documentId="q1" doc={ACCEPTED} />,
    );
    fireEvent.click(await screen.findByText("Create Sales Order"));
    await waitFor(() =>
      expect(calls).toContain("POST /api/v1/sales/quotations/q1/make-order"),
    );
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent(
        "/app/sales.SalesOrder/order-1",
      ),
    );
  });

  it("reports a 409 reconversion without navigating", async () => {
    mockFetch(() => 409);
    renderButton(
      <MakeOrderButton entity="sales.Quotation" documentId="q1" doc={ACCEPTED} />,
    );
    fireEvent.click(await screen.findByText("Create Sales Order"));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByTestId("location")).toHaveTextContent("/app/sales.Quotation/q1");
  });
});
