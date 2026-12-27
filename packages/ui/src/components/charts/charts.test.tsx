// @vitest-environment jsdom
/**
 * Chart card suite (issue 178): every card renders data, loading, error,
 * empty and the data-table toggle; helpers format and summarize.
 *
 * Recharts measures its parent with `ResizeObserver`, which jsdom lacks, so
 * the suite stubs a sized observer before rendering (the repo setup only
 * installs a no-op one).
 */
import "@testing-library/jest-dom/vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { chartDash, chartToken } from "../chart.js";
import { AreaChartCard } from "./AreaChartCard.js";
import { BarChartCard } from "./BarChartCard.js";
import { DonutChartCard } from "./DonutChartCard.js";
import { LineChartCard } from "./LineChartCard.js";
import { formatChartValue, summarizeChartData, type ChartDatum } from "./types.js";

const DATA: ChartDatum[] = [
  { key: "open", label: "Open", value: 2 },
  { key: "closed", label: "Closed", value: 1 },
];

class SizedResizeObserver {
  private callback: ResizeObserverCallback;
  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
  }
  observe(): void {
    this.callback([{ contentRect: { width: 600, height: 400 } } as ResizeObserverEntry], this);
  }
  unobserve(): void {}
  disconnect(): void {}
}

globalThis.ResizeObserver = SizedResizeObserver;

const CARDS = {
  bar: BarChartCard,
  line: LineChartCard,
  area: AreaChartCard,
  donut: DonutChartCard,
} as const;

describe("chart helpers", () => {
  it("cycles tokens and dashes", () => {
    expect(chartToken(0)).toBe("chart-1");
    expect(chartToken(6)).toBe("chart-1");
    expect(chartDash(0)).toBe("");
    expect(chartDash(6)).toBe("");
  });

  it("formats numbers, currency and percent", () => {
    expect(formatChartValue(1234.5)).toBe("1,234.5");
    expect(formatChartValue(10.5, "currency", { currency: "USD", locale: "en-US" })).toBe("$10.50");
    expect(formatChartValue(0.5, "percent", { locale: "en-US" })).toBe("50%");
  });

  it("summarizes data for screen readers", () => {
    expect(summarizeChartData("Tickets by status", DATA, "number", { locale: "en-US" })).toBe(
      "Tickets by status. 2 groups, total 3. Largest: Open, 2.",
    );
    expect(summarizeChartData("Empty", [])).toBe("Empty. No data.");
  });
});

describe.each(Object.entries(CARDS))("%s card", (_name, Card) => {
  it("renders the chart with legend labels and an accessible summary", async () => {
    render(<Card title="Tickets by status" data={DATA} />);
    expect(screen.getByRole("img", { name: "Tickets by status" })).toBeInTheDocument();
    expect(screen.getByText("Largest: Open, 2.", { exact: false })).toBeInTheDocument();
    // Recharts renders tick/legend labels plus a hidden measurement span
    // with the same text, so any count >= 1 proves the label rendered.
    await waitFor(() => {
      expect(screen.getAllByText("Open").length).toBeGreaterThan(0);
      expect(screen.getAllByText("Closed").length).toBeGreaterThan(0);
    });
  });

  it("shows a loading skeleton", () => {
    render(<Card title="Tickets by status" data={undefined} loading />);
    expect(screen.getByRole("status", { name: "Tickets by status: loading" })).toBeInTheDocument();
  });

  it("shows an error with retry", async () => {
    const onRetry = vi.fn();
    const user = userEvent.setup();
    render(
      <Card title="Tickets by status" data={DATA} error="Could not load." onRetry={onRetry} />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Could not load.");
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("shows a calm empty state", () => {
    render(<Card title="Tickets by status" data={[]} />);
    expect(screen.getByText("No data yet.")).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: "Tickets by status" })).not.toBeInTheDocument();
  });

  it("toggles the underlying data table", async () => {
    const user = userEvent.setup();
    render(<Card title="Tickets by status" data={DATA} />);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show data" }));
    const table = screen.getByRole("table");
    expect(table).toHaveTextContent("Open");
    expect(table).toHaveTextContent("Closed");
    await user.click(screen.getByRole("button", { name: "Hide data" }));
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("marks the folded tail apart from a real 'other' value", async () => {
    const user = userEvent.setup();
    render(
      <Card
        title="Tickets by status"
        data={[
          { key: "other", label: "other", value: 3 },
          { key: "__other__", label: "Other", value: 2, other: true },
        ]}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Show data" }));
    expect(screen.getByRole("table")).toHaveTextContent("Other (all other values)");
  });

  it("keeps what it does not draw in the table and the total", async () => {
    const user = userEvent.setup();
    render(
      <Card
        title="Tickets by status"
        data={[
          { key: "a", label: "A", value: 3 },
          { key: "b", label: "B", value: null },
          { key: "__other__", label: "Rest", value: 4, other: true, drawn: false },
        ]}
      />,
    );
    const chart = screen.getByRole("img", { name: "Tickets by status" });
    expect(chart).toHaveAccessibleDescription(/3 groups, total 7\. Largest: Rest, 4\./);
    expect(chart).not.toHaveTextContent("Rest");
    await user.click(screen.getByRole("button", { name: "Show data" }));
    expect(screen.getByRole("row", { name: "B —" })).toBeInTheDocument();
    expect(screen.getByRole("row", { name: /^Rest.*4$/ })).toBeInTheDocument();
  });

  it("has a table but no drawing when no group has a value", async () => {
    render(<Card title="Tickets by status" data={[{ key: "a", label: "A", value: null }]} />);
    expect(screen.queryByRole("img", { name: "Tickets by status" })).toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: "Show data" }));
    expect(screen.getByRole("row", { name: "A —" })).toBeInTheDocument();
  });
});
