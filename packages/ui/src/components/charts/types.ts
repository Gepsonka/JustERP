/**
 * Shared shapes for the ready-made ERP chart cards (issue 178).
 *
 * Cards are presentational: data arrives as `{ key, label, value }` groups
 * (the aggregate endpoint shape), so cards never fetch and stay usable in
 * tests. Number formatting uses `Intl` with the runtime locale.
 */

/** One aggregate group: raw key, display label and reduced value. */
export interface ChartDatum {
  key: string | null;
  label: string;
  /** `null` for a group without a value: a dash in the data table, nothing to draw. */
  value: number | null;
  /** The exact value as text, for the data table: `value` rounds large amounts. */
  text?: string;
  /** True only for the folded tail group (`key` `"__other__"`). */
  other?: boolean;
  /** False keeps a group out of the drawing; the table and the total have it. */
  drawn?: boolean;
}

/** A group the chart draws. */
export interface DrawnDatum extends ChartDatum {
  value: number;
}

/** The groups to draw; the others are in the data table only. */
export function drawnData(data: ChartDatum[]): DrawnDatum[] {
  return data.filter((item): item is DrawnDatum => item.value !== null && item.drawn !== false);
}

/** Value formats with the project's number/currency rules. */
export type ChartValueFormat = "number" | "currency" | "percent";

export interface FormatValueOptions {
  currency?: string;
  locale?: string;
}

/** Formats a reduced value for labels, tooltips, legends and the data table. */
export function formatChartValue(
  value: number,
  format: ChartValueFormat = "number",
  options: FormatValueOptions = {},
): string {
  const locale = options.locale;
  if (format === "percent") {
    return new Intl.NumberFormat(locale, {
      style: "percent",
      maximumFractionDigits: 1,
    }).format(value);
  }
  if (format === "currency") {
    return new Intl.NumberFormat(locale, {
      style: "currency",
      currency: options.currency ?? "USD",
    }).format(value);
  }
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(value);
}

/**
 * One-sentence accessible summary wired to `aria-describedby`: group count,
 * whole-query total and the largest group, so screen readers get the point
 * of the chart without opening the data table.
 */
export function summarizeChartData(
  title: string,
  data: ChartDatum[],
  format: ChartValueFormat = "number",
  options: FormatValueOptions = {},
): string {
  const valued = drawnData(data.map((item) => ({ ...item, drawn: true })));
  const largest = valued.sort((a, b) => b.value - a.value)[0];
  if (largest === undefined) return `${title}. No data.`;
  const total = valued.reduce((sum, item) => sum + item.value, 0);
  const groups = `${data.length} ${data.length === 1 ? "group" : "groups"}`;
  return (
    `${title}. ${groups}, total ${formatChartValue(total, format, options)}. ` +
    `Largest: ${largest.label}, ${formatChartValue(largest.value, format, options)}.`
  );
}

/** Shared card props: title, states, formatting and text alternative. */
export interface ChartCardProps {
  title: string;
  description?: string;
  data: ChartDatum[] | undefined;
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  format?: ChartValueFormat;
  formatOptions?: FormatValueOptions;
  /** Overrides the generated accessible summary sentence. */
  summary?: string;
  className?: string;
}
