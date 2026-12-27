/** Amounts in several currencies never share a number, an axis or a card (issue #539). */
import { I18nProvider, type FieldDef } from "@justerp/engine";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState, type JSX, type ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../src/index.js";
import { FiguresCard, ReportCharts } from "../src/CurrencyViews.js";
import { MeasureFieldInput } from "../src/MeasureFieldInput.js";
import { measureLabelsOf, type ReportGroup, type ReportPayload } from "../src/reportingApi.js";
import { ReportResultTable } from "../src/ReportResultTable.js";

function line(key: string, currency: string | null, value: string): ReportGroup {
  return { key, label: `Shop ${key}`, value, values: [value], currency };
}

function report(lines: ReportGroup[], more: Partial<ReportPayload> = {}): ReportPayload {
  const codes = [...new Set(lines.map((group) => group.currency ?? null))];
  return {
    columns: [],
    rows: [],
    group_by: "shop",
    measures: [{ measure: "sum", field: "total", currency: "field" }],
    currencies: codes.map((currency) => ({ currency, records: 1 })),
    groups: lines,
    ...more,
  };
}

const MIXED = report([
  line("A", "HUF", "1500.5"),
  line("A", "EUR", "7"),
  line("B", "HUF", "90000"),
  line("B", null, "3"),
]);

function show(element: ReactNode, language = "en"): void {
  render(<I18nProvider initialLanguage={language}>{element}</I18nProvider>);
}

function table(payload: ReportPayload): string[][] {
  show(
    <ReportResultTable payload={payload} title="Sales" measureLabels={measureLabelsOf(payload)} />,
  );
  return within(screen.getByRole("table", { name: "Sales" }))
    .getAllByRole("row")
    .map((row) => [...row.children].map((cell) => cell.textContent));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the table", () => {
  it("has a line and a column for the currency", async () => {
    show(<ReportResultTable payload={MIXED} title="Sales" />);
    expect(await screen.findByRole("columnheader", { name: "Currency" })).toBeInTheDocument();
    expect(screen.getByRole("row", { name: "Shop A EUR 7" })).toBeInTheDocument();
    expect(screen.getByRole("row", { name: "Shop B no currency 3" })).toBeInTheDocument();
  });

  it("looks as before with one currency, and says it once", () => {
    const one = report([line("A", "HUF", "5"), line("B", "HUF", "7")]);
    expect(table(one)).toEqual([
      [expect.any(String), "sum(total) (HUF)"],
      ["Shop A", "5"],
      ["Shop B", "7"],
    ]);
  });

  it("looks as before without amounts", () => {
    const groups = [{ key: "A", label: "Shop A", value: 2, values: [2] }];
    const counted = report([], { groups, currencies: undefined, measures: [{ measure: "count" }] });
    expect(table(counted)).toEqual([
      [expect.any(String), "count"],
      ["Shop A", "2"],
    ]);
  });

  it("says of an amount what its lines can't", async () => {
    const measures: ReportPayload["measures"] = [
      { measure: "sum", field: "base_total", currency: "company" },
      { measure: "sum", field: "rate", currency: "unknown" },
      { measure: "avg", field: "rate", currency: "unknown" },
    ];
    const payload = report([], {
      groups: [{ key: "A", label: "Shop A", value: "1", values: ["1", "2", "3"] }],
      currencies: undefined,
      measures,
    });
    show(<ReportResultTable payload={payload} title="Sales" />);
    expect(await screen.findByText("In the company's currency: base_total")).toBeInTheDocument();
    expect(screen.getByText(/^The currency of rate is not known\./)).toBeInTheDocument();
  });
});

describe("the number card", () => {
  const WORLD = report(
    ["HUF", "EUR", "USD", "GBP", "CHF"].map((code, index) => line("A", code, `${index + 1}0`)),
  );
  const shown = (): string[] => screen.getAllByRole("listitem").map((item) => item.textContent);

  it("has a number for each currency, three of them and the others on demand", async () => {
    show(<FiguresCard title="Sales" payload={WORLD} />);
    const more = await screen.findByRole("button", { name: "+2 more" });
    expect(shown()).toEqual(["10 HUF", "20 EUR", "30 USD"]);
    await userEvent.click(more);
    expect(shown()).toEqual(["10 HUF", "20 EUR", "30 USD", "40 GBP", "50 CHF"]);
    await userEvent.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(shown()).toHaveLength(3);
  });

  it("shows the first group only", () => {
    show(<FiguresCard title="Sales" payload={MIXED} />);
    expect(shown()).toEqual(["1500.5 HUF", "7 EUR"]);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("does not make two records out to be two forints", () => {
    const measures: ReportPayload["measures"] = [
      { measure: "count" },
      { measure: "sum", field: "total", currency: "field" },
    ];
    show(<FiguresCard title="Bills" payload={report([line("A", "HUF", "2")], { measures })} />);
    expect(shown()).toEqual(["HUF: 2"]);
  });

  it("is what it was without amounts", () => {
    const groups = [{ key: "A", label: "Shop A", value: 42, values: [42] }];
    const payload = report([], { groups, currencies: undefined, measures: [{ measure: "count" }] });
    show(<FiguresCard title="Bills" payload={payload} />);
    expect(screen.getByText("42")).toBeInTheDocument();
    expect(screen.queryByRole("list")).toBeNull();
  });
});

describe("the chart", () => {
  it.each(["bar", "line", "pie"] as const)("draws one currency at a time as a %s", async (kind) => {
    show(<ReportCharts payload={MIXED} kind={kind} title="Sales" />);
    const choice = await screen.findByLabelText("Currency");
    expect(
      within(choice)
        .getAllByRole("option")
        .map((item) => item.textContent),
    ).toEqual(["HUF", "EUR", "no currency"]);
    expect(await screen.findByRole("img", { name: "Sales (HUF)" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show data" }));
    const rows = (): string[] => screen.getAllByRole("row").map((row) => row.textContent);
    expect(rows().slice(1)).toEqual(["Shop A1500.5", "Shop B90000"]);

    await userEvent.selectOptions(choice, "EUR");
    expect(await screen.findByRole("img", { name: "Sales (EUR)" })).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: "Sales (HUF)" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Show data" }));
    expect(rows().slice(1)).toEqual(["Shop A7"]);

    await userEvent.selectOptions(choice, "no currency");
    expect(await screen.findByRole("img", { name: "Sales (no currency)" })).toBeInTheDocument();
  });

  it("leaves older periods out of a line, and counts them in the currency shown", async () => {
    const other = { key: "__other__", label: "Other", other: true };
    const payload = report(
      [
        { ...line("2026-03-01", "HUF", "40"), label: "Mar 2026" },
        { key: null, label: "Not set", value: "600", currency: "HUF" },
        { key: null, label: "Not set", value: "700", currency: "EUR" },
        { ...other, value: "3", currency: "HUF", records: 2 },
        { ...other, value: "9", currency: "EUR", records: 1 },
      ],
      { bucket: "month" },
    );
    show(<ReportCharts payload={payload} kind="line" title="Sales" />);
    expect(await screen.findByText(/^2 older records are not in the chart/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show data" }));
    const rows = (): string[] => screen.getAllByRole("row").map((row) => row.textContent);
    expect(rows().slice(1)).toEqual(["Mar 202640", "Not set600", "Other (all other values)3"]);

    await userEvent.selectOptions(screen.getByLabelText("Currency"), "EUR");
    expect(await screen.findByText(/^1 older record is not in the chart/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show data" }));
    expect(rows().slice(1)).toEqual(["Not set700", "Other (all other values)9"]);
  });

  it("asks for no choice where there is none", async () => {
    show(<ReportCharts payload={report([line("A", "HUF", "5")])} kind="bar" title="Sales" />);
    expect(await screen.findByRole("img", { name: "Sales (HUF)" })).toBeInTheDocument();
    expect(screen.queryByRole("combobox")).toBeNull();
  });

  it("goes back to the most used currency when the chosen one is gone", async () => {
    function Page(): JSX.Element {
      const [payload, setPayload] = useState(MIXED);
      return (
        <>
          <button onClick={() => setPayload(report([line("A", "HUF", "5")]))}>Run</button>
          <ReportCharts payload={payload} kind="bar" title="Sales" />
        </>
      );
    }
    show(<Page />);
    await userEvent.selectOptions(await screen.findByLabelText("Currency"), "EUR");
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(await screen.findByRole("img", { name: "Sales (HUF)" })).toBeInTheDocument();
  });
});

describe("the field of a measure", () => {
  const FIELDS: FieldDef[] = [
    { name: "label", type: "data", label: "Label" },
    {
      name: "total",
      type: "currency",
      label: "Total",
      options: { currency_field: "currency_code" },
    },
    { name: "base", type: "decimal", label: "Base total", options: { company_currency: true } },
    { name: "rate", type: "currency", label: "Rate" },
    { name: "weight", type: "decimal", label: "Weight" },
  ];

  function Form(): JSX.Element {
    const [value, setValue] = useState("");
    return <MeasureFieldInput entity="shop.Bill" value={value} onChange={setValue} />;
  }

  function answer(status: number): ReturnType<typeof vi.fn> {
    const fetched = vi.fn(() =>
      Promise.resolve(new Response(JSON.stringify({ fields: FIELDS }), { status })),
    );
    vi.stubGlobal("fetch", fetched);
    return fetched;
  }

  it("offers the numbers and says in which currency an amount is", async () => {
    answer(200);
    show(<Form />);
    expect(await screen.findByText("Base total (company currency)")).toBeInTheDocument();
    const offered = [...document.querySelectorAll("datalist option")].map((item) => [
      item.getAttribute("value"),
      item.textContent,
    ]);
    expect(offered).toEqual([
      ["total", "Total (per currency)"],
      ["base", "Base total (company currency)"],
      ["rate", "Rate (currency not known)"],
      ["weight", "Weight"],
    ]);
    await userEvent.type(screen.getByLabelText("Measure field"), "base");
    expect(screen.getByLabelText("Measure field")).toHaveAccessibleDescription(
      "Base total (company currency)",
    );
  });

  it("takes any name where the fields can't be read", async () => {
    const fetched = answer(403);
    show(<Form />);
    await vi.waitFor(() => expect(fetched).toHaveBeenCalled());
    await userEvent.type(screen.getByLabelText("Measure field"), "total");
    expect(screen.getByLabelText("Measure field")).toHaveValue("total");
    expect(document.querySelectorAll("datalist option")).toHaveLength(0);
  });
});
