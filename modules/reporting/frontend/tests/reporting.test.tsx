/**
 * Reporting frontend unit tests (issue #53): pure payload helpers plus
 * smoke rendering for the chart and number cards (Recharts through the
 * shared ui cards, jsdom-safe) and the result table.
 */
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { I18nProvider } from "@justerp/engine";
import { toChartData, toNumberFigure, type ReportPayload } from "../src/reportingApi.js";
// Side-effect import: registers the module catalog loaders, so these
// tests prove the real load path, not a stubbed one.
import "../src/index.js";
import { NumberCard, ReportChart } from "../src/ReportChart.js";
import { ReportResultTable } from "../src/ReportResultTable.js";

const GROUPED: ReportPayload = {
  entity: "t99.Widget",
  columns: [{ name: "status", label: "status" }],
  rows: [],
  group_by: "status",
  groups: [
    { key: "Active", label: "Active", value: 3, values: [3] },
    { key: "Lead", label: "Lead", value: 1, values: [1] },
  ],
  truncated: false,
  total_rows: 4,
};

const TABLE: ReportPayload = {
  entity: "t99.Widget",
  columns: [
    { name: "widget_name", label: "widget_name" },
    { name: "status", label: "status" },
  ],
  rows: [
    { widget_name: "Acme", status: "Active" },
    { widget_name: "Beta", status: "Lead" },
  ],
  truncated: false,
  total: 2,
};

describe("toChartData", () => {
  it("maps groups to chart data", () => {
    expect(toChartData(GROUPED)).toEqual([
      { key: "Active", label: "Active", value: 3 },
      { key: "Lead", label: "Lead", value: 1 },
    ]);
  });

  it("is empty for table payloads", () => {
    expect(toChartData(TABLE)).toEqual([]);
  });
});

describe("toNumberFigure", () => {
  it("reads the first group value", () => {
    expect(toNumberFigure(GROUPED)).toBe(3);
  });

  it("reads the first cell of table payloads", () => {
    expect(toNumberFigure(TABLE)).toBe("Acme");
  });
});

describe("NumberCard", () => {
  it("renders the figure as text", () => {
    render(
      <I18nProvider initialLanguage="en">
        <NumberCard title="Widgets" figure={42} />
      </I18nProvider>,
    );
    expect(screen.getByText("Widgets")).toBeInTheDocument();
    expect(screen.getByText("42")).toBeInTheDocument();
  });
});

describe("ReportResultTable", () => {
  it("renders groups with labels and values", () => {
    render(
      <I18nProvider initialLanguage="en">
        <ReportResultTable payload={GROUPED} title="By status" />
      </I18nProvider>,
    );
    expect(screen.getByLabelText("By status")).toBeInTheDocument();
    expect(screen.getByText("Active")).toBeInTheDocument();
    expect(screen.getByText("3")).toBeInTheDocument();
  });

  it("renders table rows and columns", () => {
    render(
      <I18nProvider initialLanguage="en">
        <ReportResultTable payload={TABLE} title="Widgets" />
      </I18nProvider>,
    );
    expect(screen.getByText("Acme")).toBeInTheDocument();
    expect(screen.getByText("Beta")).toBeInTheDocument();
  });
});

describe("ReportChart", () => {
  it("returns null without groups", () => {
    const { container } = render(<ReportChart payload={TABLE} kind="bar" title="Widgets" />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("ReportingHomeWidget", () => {
  it("links to reports and dashboards", async () => {
    const { MemoryRouter } = await import("react-router-dom");
    const { ReportingHomeWidget } = await import("../src/ReportingHomeWidget.js");
    render(
      <I18nProvider initialLanguage="en">
        <MemoryRouter>
          <ReportingHomeWidget />
        </MemoryRouter>
      </I18nProvider>,
    );
    expect(await screen.findByRole("button", { name: "Reports" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Dashboards" })).toBeInTheDocument();
  });
});
