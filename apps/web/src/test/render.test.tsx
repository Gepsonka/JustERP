import { registerKernelCatalogs, useI18n } from "@justerp/engine";
import { screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { renderWithProviders } from "./render.js";

const realCatalogs = import.meta.glob<Record<string, string>>(
  "../../../../packages/erp-core/src/erp_core/i18n/catalogs/*.json",
);
afterEach(() => registerKernelCatalogs(realCatalogs));

it("renders a page in another language only once its texts are there", async () => {
  let arrive: ((texts: Record<string, string>) => void) | undefined;
  registerKernelCatalogs({
    "hu.json": () => new Promise((resolve) => (arrive = resolve)),
    "en.json": () => Promise.resolve({}),
  });
  const seen = vi.fn();
  function Page(): string {
    const text = useI18n().t("form.actions.save");
    seen(text);
    return text;
  }
  renderWithProviders(<Page />, { language: "hu" });
  await vi.waitFor(() => expect(arrive).toBeDefined());
  expect(seen).not.toHaveBeenCalled();
  arrive?.({ "form.actions.save": "Mentés" });
  expect(await screen.findByText("Mentés")).toBeInTheDocument();
  expect(seen).not.toHaveBeenCalledWith("form.actions.save");
});
