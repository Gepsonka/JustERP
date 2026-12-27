// @vitest-environment justerp-jsdom
import "@testing-library/jest-dom/vitest";
import { I18nProvider } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { JSX, ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { CompanyHints } from "./CompanyHints.js";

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

it("names what the company lacks", async () => {
  stubHints([
    { code: "company.hint.tax_id_shape", params: { label: "Tax", value: "123", example: "X-1" } },
  ]);
  show(<CompanyHints documentId="c1" doc={{ version: 1 }} />);

  const hint = await screen.findByText(/123/);
  expect(hint).toHaveTextContent("X-1");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("shows nothing when nothing is missing", async () => {
  stubHints([]);
  const { container } = show(<CompanyHints documentId="c1" doc={{ version: 1 }} />);

  await vi.waitFor(() => expect(fetch).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

it("asks again after a save", async () => {
  const shape = { code: "company.hint.tax_id_shape", params: { label: "Tax", example: "X-1" } };
  stubHints([{ ...shape, params: { ...shape.params, value: "123" } }]);
  const { container, rerender } = show(<CompanyHints documentId="c1" doc={{ version: 1 }} />);
  await screen.findByText(/123/);

  stubHints([]);
  rerender(<CompanyHints documentId="c1" doc={{ version: 2 }} />);

  await vi.waitFor(() => expect(container).toBeEmptyDOMElement());
});
