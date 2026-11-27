import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { http, HttpResponse } from "msw";
import { server } from "../test/msw/server.js";
import { renderWithProviders, testI18nMessages } from "../test/render.js";
import { TaxProviderField } from "./TaxProviderField.js";

const PROVIDERS = {
  providers: [
    { code: "simple", label: "Simple percentage", available: true },
    { code: "hu", label: "Hungary VAT (ÁFA)", available: true },
  ],
};

function renderField(value: string, onChange = vi.fn()) {
  renderWithProviders(
    <TaxProviderField
      def={{ name: "provider", type: "data", label: "Tax provider" }}
      value={value}
      onChange={onChange}
    />,
  );
  return onChange;
}

describe("TaxProviderField", () => {
  it("loads the kernel provider catalog and reports the chosen code", async () => {
    server.use(http.get("/api/v1/tax/providers", () => HttpResponse.json(PROVIDERS)));
    const user = userEvent.setup();
    const onChange = renderField("simple");
    const trigger = screen.getByRole("combobox", { name: "Tax provider" });
    await waitFor(() =>
      expect(trigger).toHaveTextContent(String(testI18nMessages()["tax.provider.simple"])),
    );
    await user.click(trigger);
    await user.click(await screen.findByRole("option", { name: "Hungary VAT (ÁFA)" }));
    expect(onChange).toHaveBeenCalledWith("hu");
  });

  it("keeps the stored code selectable when the catalog is empty", async () => {
    server.use(http.get("/api/v1/tax/providers", () => HttpResponse.json({ providers: [] })));
    renderField("future-pack");
    const trigger = screen.getByRole("combobox", { name: "Tax provider" });
    await waitFor(() => expect(trigger).toHaveTextContent("future-pack"));
    await userEvent.setup().click(trigger);
    expect(await screen.findByRole("option", { name: "future-pack" })).toBeInTheDocument();
  });

  it("shows a calm status when the catalog request is forbidden", async () => {
    server.use(
      http.get("/api/v1/tax/providers", () =>
        HttpResponse.json({ title: "not allowed" }, { status: 403 }),
      ),
    );
    renderField("hu");
    const trigger = screen.getByRole("combobox", { name: "Tax provider" });
    await waitFor(() => expect(trigger).toHaveTextContent("hu"));
    expect(await screen.findByRole("status")).toHaveTextContent(
      String(testI18nMessages()["tax.provider.load_failed"]),
    );
  });
});
