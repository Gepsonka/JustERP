import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { I18nProvider } from "@justerp/engine";
import { TaxProviderWidget } from "../src/TaxProviderWidget.js";
// Side-effect import: registers the real module catalog loaders.
import "../src/index.js";

function renderWidget(value: string, onChange: (next: unknown) => void): void {
  render(
    <I18nProvider initialLanguage="en">
      <TaxProviderWidget
        def={{ name: "provider", type: "data", label: "Tax provider" }}
        value={value}
        onChange={onChange}
      />
    </I18nProvider>,
  );
}

describe("TaxProviderWidget", () => {
  it("shows the built-in and Hungary providers by translated label", async () => {
    const onChange = vi.fn();
    renderWidget("hu", onChange);
    const trigger = screen.getByRole("combobox", { name: "Tax provider" });
    await waitFor(() => expect(trigger).toHaveTextContent("Hungary VAT (ÁFA)"));
    fireEvent.click(trigger);
    expect(
      await screen.findByRole("option", { name: "Simple percentage (built in)" }),
    ).toBeInTheDocument();
  });

  it("keeps an unknown stored provider visible and writable", async () => {
    const onChange = vi.fn();
    renderWidget("future_pack", onChange);
    const trigger = screen.getByRole("combobox", { name: "Tax provider" });
    expect(trigger).toHaveTextContent("future_pack");
    fireEvent.click(trigger);
    expect(await screen.findByRole("option", { name: "future_pack" })).toBeInTheDocument();
  });
});
