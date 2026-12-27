/**
 * Reporting frontend unit tests (issue #53): pure payload helpers plus
 * smoke rendering for the chart and number cards (Recharts through the
 * shared ui cards, jsdom-safe) and the result table.
 */
import { I18nProvider } from "@justerp/engine";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
// Side-effect import: registers the module catalog loaders, so these
// tests prove the real load path, not a stubbed one.
import "../src/index.js";
import { NumberCard, ReportChart } from "../src/ReportChart.js";
import { toChartData, toNumberFigure, type ReportPayload } from "../src/reportingApi.js";
import { ReportingHomeWidget } from "../src/ReportingHomeWidget.js";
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

  it("keeps the text of an amount, and draws nothing for a group without one", () => {
    const groups = [
      { key: "a", label: "A", value: "99999999999999.99" },
      { key: "b", label: "B", value: null },
      { key: "__other__", label: "Other", value: "7.25", other: true },
    ];
    expect(toChartData({ ...GROUPED, groups })).toEqual([
      { key: "a", label: "A", value: Number("99999999999999.99"), text: "99999999999999.99" },
      { key: "__other__", label: "Other", value: 7.25, text: "7.25", other: true },
    ]);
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
    expect(screen.queryByText(/records/)).toBeNull();
  });

  it("says that a table ends before the report does", async () => {
    render(
      <I18nProvider initialLanguage="en">
        <ReportResultTable payload={{ ...TABLE, truncated: true, total_rows: 1260 }} title="W" />
      </I18nProvider>,
    );
    expect(await screen.findByText("2 of 1,260 records")).toBeInTheDocument();
  });

  it("shows every digit of a group's amount and no note about records", () => {
    const groups = [
      { key: "a", label: "A", value: "99999999999999.99", values: ["99999999999999.99"] },
    ];
    render(
      <I18nProvider initialLanguage="en">
        <ReportResultTable payload={{ ...GROUPED, groups, truncated: true }} title="By status" />
      </I18nProvider>,
    );
    expect(screen.getByText("99999999999999.99")).toBeInTheDocument();
    expect(screen.queryByText(/records/)).toBeNull();
  });
});

describe("ReportChart", () => {
  it("returns null without groups", () => {
    const { container } = render(<ReportChart payload={TABLE} kind="bar" title="Widgets" />);
    expect(container).toBeEmptyDOMElement();
  });

  const LONG: ReportPayload = {
    ...GROUPED,
    groups: [
      { key: "2026-01-01", label: "Jan 2026", value: "99999999999999.99" },
      { key: "__other__", label: "Other", value: "5", other: true },
    ],
  };

  it.each(["bar", "line"] as const)("lists exact amounts beside a %s chart", async (kind) => {
    render(<ReportChart payload={LONG} kind={kind} title="By month" />);
    await userEvent.click(await screen.findByRole("button", { name: "Show data" }));
    const table = screen.getByRole("table");
    expect(within(table).getByText("99999999999999.99")).toBeInTheDocument();
    // The sum of all older months is no point on a line.
    expect(within(table).queryAllByText("5")).toHaveLength(kind === "line" ? 0 : 1);
  });
});

describe("ReportingHomeWidget", () => {
  afterEach(() => vi.unstubAllGlobals());

  /** Show the card to somebody who may read `entities`. */
  function showTo(...entities: string[]): { asked: () => number; container: HTMLElement } {
    const fetched = vi.fn((url: string) =>
      Promise.resolve(
        entities.some((entity) => url.endsWith(`/meta/${entity}`))
          ? Response.json({ caller_rights: { create: false } })
          : Response.json({ title: "Forbidden" }, { status: 403 }),
      ),
    );
    vi.stubGlobal("fetch", fetched);
    const { container } = render(
      <I18nProvider initialLanguage="en">
        <MemoryRouter>
          <ReportingHomeWidget />
        </MemoryRouter>
      </I18nProvider>,
    );
    return { asked: () => fetched.mock.calls.length, container };
  }

  it("links to reports and dashboards", async () => {
    showTo("reporting.Report", "reporting.Dashboard");
    expect(await screen.findByRole("link", { name: "Reports" })).toHaveAttribute(
      "href",
      "/reporting",
    );
    expect(await screen.findByRole("link", { name: "Dashboards" })).toHaveAttribute(
      "href",
      "/reporting/dashboards",
    );
  });

  it("links only to what the person may read", async () => {
    showTo("reporting.Dashboard");
    expect(await screen.findByRole("link", { name: "Dashboards" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Reports" })).toBeNull();
  });

  it("shows nothing to people who may read neither", async () => {
    const { asked, container } = showTo();
    await waitFor(() => expect(asked()).toBe(2));
    await act(async () => {});
    expect(container).toBeEmptyDOMElement();
  });
});
