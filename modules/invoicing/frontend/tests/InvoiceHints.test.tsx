// @vitest-environment justerp-jsdom
import "@testing-library/jest-dom/vitest";
import { I18nProvider } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { JSX, ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { InvoiceHints } from "../src/InvoiceHints.js";
import "../src/index.js";

function stubHints(hints: unknown[]): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify({ hints }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    ),
  );
}

function show(panel: JSX.Element): ReturnType<typeof render> {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(panel, {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>
        <I18nProvider initialLanguage="en">{children}</I18nProvider>
      </QueryClientProvider>
    ),
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

it("names what a draft lacks", async () => {
  stubHints([{ code: "invoicing.hint.tax_number", params: { number: "TAX-A" } }]);
  show(<InvoiceHints documentId="i1" doc={{ version: 1 }} docstatus={0} />);

  expect(await screen.findByText(/TAX-A/)).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("asks nothing about a submitted invoice", () => {
  stubHints([]);
  const { container } = show(<InvoiceHints documentId="i1" doc={{ version: 2 }} docstatus={1} />);

  expect(container).toBeEmptyDOMElement();
  expect(fetch).not.toHaveBeenCalled();
});

it("takes the hints away when the draft is submitted", async () => {
  stubHints([{ code: "invoicing.hint.tax_number", params: { number: "TAX-A" } }]);
  const { container, rerender } = show(
    <InvoiceHints documentId="i1" doc={{ version: 1 }} docstatus={0} />,
  );
  await screen.findByText(/TAX-A/);

  rerender(<InvoiceHints documentId="i1" doc={{ version: 2 }} docstatus={1} />);

  expect(container).toBeEmptyDOMElement();
});
