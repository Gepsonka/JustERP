// @vitest-environment justerp-jsdom
import "@testing-library/jest-dom/vitest";
import {
  I18nProvider,
  registerModuleCatalogs,
  type CatalogLoader,
  type FieldDef,
} from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { BaseCurrencyField } from "../src/BaseCurrencyField.js";

const def: FieldDef = { name: "base_currency", type: "data", label: "Base currency" };

beforeAll(() => {
  registerModuleCatalogs(
    "invoicing",
    import.meta.glob("../../src/erp_invoicing/i18n/*.json") as Record<string, CatalogLoader>,
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderField(body: unknown, status = 200, value = ""): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(body), { status })),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage="en">
        <BaseCurrencyField def={def} value={value} onChange={() => undefined} />
      </I18nProvider>
    </QueryClientProvider>,
  );
}

describe("BaseCurrencyField", () => {
  it.each([
    ["company", "Acme Kft", false, "HUF, the currency of Acme Kft."],
    ["company", "Acme Kft", true, "change the currency of Acme Kft first."],
    ["country_pack", "Acme Kft", true, "the next posting fixes this currency."],
    ["default", null, false, "Nobody has chosen a base currency yet."],
    ["default", null, true, "The currency you choose here is final"],
  ])("says what is in force: %s, %s, entries %s", async (source, company, entries, text) => {
    renderField({ currency: "HUF", source, company, ledger_has_entries: entries });
    const hint = await screen.findByText(text, { exact: false });
    expect(hint).toHaveTextContent(/^In force while blank: HUF/);
    expect(/ledger/i.test(hint.textContent)).toBe(entries);
    expect(screen.getByLabelText("Base currency")).toHaveAttribute("aria-describedby", hint.id);
  });

  it("says that a stored currency is fixed once the ledger has entries", async () => {
    renderField(
      { currency: "HUF", source: "settings", company: null, ledger_has_entries: true },
      200,
      "HUF",
    );
    expect(await screen.findByText(/^Fixed: /)).toBeInTheDocument();
  });

  it("stays a plain field when the currency in force cannot be read", async () => {
    renderField({ title: "Forbidden" }, 403);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(screen.getByLabelText("Base currency")).not.toHaveAttribute("aria-describedby");
  });
});
