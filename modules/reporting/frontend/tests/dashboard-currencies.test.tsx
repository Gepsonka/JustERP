/** A dashboard keeps currencies apart on its cards and charts (issue #539). */
import { I18nProvider } from "@justerp/engine";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import "../src/index.js";
import { DashboardPage } from "../src/DashboardsPage.js";
import type { ReportPayload } from "../src/reportingApi.js";

const SALES: ReportPayload = {
  columns: [],
  rows: [],
  measures: [{ measure: "sum", field: "total", currency: "field" }],
  currencies: [
    { currency: "HUF", records: 2 },
    { currency: "EUR", records: 1 },
  ],
  groups: [
    { key: "A", label: "Shop A", value: "900", values: ["900"], currency: "HUF" },
    { key: "A", label: "Shop A", value: "7", values: ["7"], currency: "EUR" },
  ],
};
const WIDGETS = [
  { id: "w1", title: "Sales", kind: "number", params: {} },
  { id: "w2", title: "By shop", kind: "bar", params: {} },
];

afterEach(() => {
  vi.unstubAllGlobals();
});

it("shows a number per currency on a card, and one currency in a chart", async () => {
  const layout = JSON.stringify({ widgets: WIDGETS });
  const answers = {
    run: { widgets: WIDGETS.map((widget) => ({ ...widget, result: SALES, error: null })) },
    dashboard: { id: "d1", title: "Ops", version: 1, layout },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      Promise.resolve(Response.json(url.endsWith("/run") ? answers.run : answers.dashboard)),
    ),
  );
  render(
    <I18nProvider initialLanguage="en">
      <MemoryRouter initialEntries={["/reporting/dashboards/d1"]}>
        <Routes>
          <Route path="/reporting/dashboards/:id" element={<DashboardPage />} />
        </Routes>
      </MemoryRouter>
    </I18nProvider>,
  );
  expect(await screen.findByText("900 HUF")).toBeInTheDocument();
  expect(screen.getByText("7 EUR")).toBeInTheDocument();
  expect(screen.getByRole("img", { name: "By shop (HUF)" })).toBeInTheDocument();
  expect(screen.queryByRole("img", { name: "By shop" })).toBeNull();
});
