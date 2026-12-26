// @vitest-environment justerp-jsdom
import "@testing-library/jest-dom/vitest";
import { I18nProvider, type FieldDef } from "@justerp/engine";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi, afterEach } from "vitest";
import { CountryField } from "./CountryField.js";

const def: FieldDef = { name: "country", type: "data", label: "Country" };

function stubCountries(countries: unknown[]): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify({ countries, selected: null, selected_pack: null }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    ),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderField(onChange = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <I18nProvider initialLanguage="hu">
        <CountryField def={def} value="" onChange={onChange} />
      </I18nProvider>
    </QueryClientProvider>,
  );
  return onChange;
}

describe("CountryField", () => {
  it("falls back to free text when no country pack exists", async () => {
    stubCountries([]);
    const onChange = renderField();
    const input = await screen.findByLabelText("Country");
    expect(input.tagName).toBe("INPUT");
    fireEvent.change(input, { target: { value: "DE" } });
    expect(onChange).toHaveBeenLastCalledWith("DE");
  });

  it("offers ISO countries with available packs first and flagged", async () => {
    stubCountries([
      { available: true, defaults: { code: "DE", name: "Germany", locale: "de-DE" } },
      { available: false, defaults: { code: "HU", name: "Hungary", locale: "hu-HU" } },
    ]);
    renderField();
    const trigger = await screen.findByRole("combobox", { name: "Country" });
    await userEvent.click(trigger);
    const options = await screen.findAllByRole("option");
    expect(options[0]).toHaveTextContent("Nincs érték");
    expect(options[1]).toHaveTextContent("Németország · országcsomag");
    const hungary = screen.getByRole("option", { name: "Magyarország" });
    expect(hungary).not.toHaveTextContent("országcsomag");
    expect(screen.getByRole("option", { name: "Afganisztán" })).toBeVisible();
  });
});
