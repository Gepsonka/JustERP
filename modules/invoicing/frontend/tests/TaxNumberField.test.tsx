// @vitest-environment justerp-jsdom
import "@testing-library/jest-dom/vitest";
import { I18nProvider, type FieldDef } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TaxNumberField } from "../src/TaxNumberField.js";

const def: FieldDef = { name: "tax_number", type: "data", label: "Tax number" };

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderField(formValues: Record<string, unknown>): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            countries: [
              {
                available: true,
                defaults: {
                  code: "HU",
                  name: "Hungary",
                  language: "hu",
                  locale: "hu-HU",
                  currency: "HUF",
                  tax_id_label: "Adószám",
                  tax_id_hint: "10773381-2-44 / HU10773381",
                  default_tax_provider: "hu",
                },
              },
            ],
            selected: null,
            selected_pack: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    ),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage="hu">
        <TaxNumberField def={def} value="" onChange={() => undefined} formValues={formValues} />
      </I18nProvider>
    </QueryClientProvider>,
  );
}

describe("TaxNumberField", () => {
  it("uses the pack label and ties the hint to the input", async () => {
    renderField({ party_country: "HU" });
    const input = await screen.findByLabelText("Adószám");
    const hint = await screen.findByText("10773381-2-44 / HU10773381");
    await waitFor(() => expect(input).toHaveAttribute("aria-describedby", hint.id));
  });

  it("ignores the seller tax country when the party country is absent", async () => {
    renderField({ tax_country: "HU" });
    expect(await screen.findByLabelText("Tax number")).toBeInTheDocument();
    expect(screen.queryByText("10773381-2-44 / HU10773381")).not.toBeInTheDocument();
  });

  it("does not apply the HU pack to another explicit country", async () => {
    renderField({ party_country: "DE", tax_country: "HU" });
    expect(await screen.findByLabelText("Tax number")).toBeInTheDocument();
    expect(screen.queryByText("10773381-2-44 / HU10773381")).not.toBeInTheDocument();
  });
});
