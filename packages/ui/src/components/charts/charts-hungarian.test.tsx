// @vitest-environment jsdom
/** The texts of the chart cards, their summary among them, in the reader's language (#642). */
import "@testing-library/jest-dom/vitest";
import { I18nProvider, registerKernelCatalogs } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";
import hungarian from "../../../../erp-core/src/erp_core/i18n/catalogs/hu.json";
import { BarChartCard } from "./BarChartCard.js";

const messages = Object.fromEntries(
  Object.entries(hungarian).filter(
    (entry): entry is [string, string] => typeof entry[1] === "string",
  ),
);

afterEach(() => {
  registerKernelCatalogs({});
});

it("says what a chart shows in Hungarian", async () => {
  registerKernelCatalogs({ "hu.json": () => Promise.resolve({ default: messages }) });
  const user = userEvent.setup();
  render(
    <I18nProvider initialLanguage="hu">
      <BarChartCard
        title="Jegyek"
        data={[
          { key: "open", label: "Nyitott", value: 2 },
          { key: "__other__", label: "Egyéb", value: 1, other: true },
        ]}
      />
    </I18nProvider>,
  );
  expect(
    await screen.findByText("Jegyek. 2 csoport, összesen 3. A legnagyobb: Nyitott, 2."),
  ).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Adatok mutatása" }));
  const table = screen.getByRole("table", { name: "Jegyek adatai" });
  expect(table).toHaveTextContent("CsoportÉrték");
  expect(table).toHaveTextContent("Egyéb (minden más érték)");
  expect(screen.getByRole("button", { name: "Adatok elrejtése" })).toBeInTheDocument();
});
