/**
 * shadcn `Chart` primitives for JustERP (`skills/REACT.md`, issue 178).
 *
 * The only plotting library is `recharts`, and every series colour comes
 * from the theme chart tokens (`--chart-1` to `--chart-6`): `useChartTheme`
 * reads the live CSS variables at render (plus a mutation observer so
 * light/dark and tenant themes re-resolve), so no literal colour is ever
 * copied into component code and tenant themes work without rebuilds.
 * Tooltip and legend chrome uses the `popover`/`muted` tokens. Colour is
 * never the only encoding: every legend entry carries a text label, lines
 * cycle dash styles, and the ERP cards add direct value labels plus a data
 * table behind a toggle.
 */
import type { LucideIcon } from "lucide-react";
import * as React from "react";
import { ResponsiveContainer } from "recharts";
import { cn } from "../cn.js";

/** Theme chart tokens, in series order (`packages/ui/themes/justerp.theme.json`). */
export const CHART_TOKENS = [
  "chart-1",
  "chart-2",
  "chart-3",
  "chart-4",
  "chart-5",
  "chart-6",
] as const;

/** A theme chart token name — never a literal colour. */
export type ChartToken = (typeof CHART_TOKENS)[number];

/** Series token by index, cycling when there are more series than tokens. */
export function chartToken(index: number): ChartToken {
  return CHART_TOKENS[index % CHART_TOKENS.length] ?? "chart-1";
}

/** Dash styles cycled by multi-line charts so lines differ by more than colour. */
export const CHART_LINE_DASHES = ["", "7 4", "3 3", "10 3 3 3", "1 4", "8 4 1 4"] as const;

/** Dash style for one line series by index ("" is solid). */
export function chartDash(index: number): string {
  return CHART_LINE_DASHES[index % CHART_LINE_DASHES.length] ?? "";
}

/** Per-series config entry: label, optional icon and token by name. */
export interface ChartSeriesConfig {
  label?: React.ReactNode;
  icon?: LucideIcon;
  color?: ChartToken;
}

/** Series config keyed by data key, following the shadcn `Chart` pattern. */
export type ChartConfig = Record<string, ChartSeriesConfig>;

const ChartConfigContext = React.createContext<ChartConfig>({});

/** Series config for tooltip/legend content inside a `ChartContainer`. */
export function useChartConfig(): ChartConfig {
  return React.useContext(ChartConfigContext);
}

/** Live theme colours for chart chrome, read from CSS variables at render. */
export interface ChartTheme {
  /** Resolved `--chart-1`..`--chart-6` (or `var(--…)` when unresolvable, e.g. jsdom). */
  series: string[];
  /** Resolved `--muted-foreground` for axis ticks. */
  tick: string;
  /** Resolved `--border` for grid lines. */
  grid: string;
}

function resolveToken(name: string): string {
  if (typeof document === "undefined") return `var(--${name})`;
  const value = getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();
  return value === "" ? `var(--${name})` : value;
}

function readChartTheme(): ChartTheme {
  return {
    series: CHART_TOKENS.map((token) => resolveToken(token)),
    tick: resolveToken("muted-foreground"),
    grid: resolveToken("border"),
  };
}

/**
 * Theme colours for recharts props, re-resolved whenever the theme changes
 * (`data-theme`/`data-brand`/class on `<html>`, or the OS colour scheme).
 */
export function useChartTheme(): ChartTheme {
  const [theme, setTheme] = React.useState<ChartTheme>(readChartTheme);
  React.useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    setTheme(readChartTheme());
    if (typeof document === "undefined") return;
    const observer = new MutationObserver(() => setTheme(readChartTheme()));
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme", "data-brand", "class", "style"],
    });
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
    const media = window.matchMedia?.("(prefers-color-scheme: dark)");
    const onMedia = (): void => setTheme(readChartTheme());
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
    media?.addEventListener("change", onMedia);
    return () => {
      observer.disconnect();
      // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
      media?.removeEventListener("change", onMedia);
    };
  }, []);
  return theme;
}

export interface ChartContainerProps extends React.HTMLAttributes<HTMLDivElement> {
  /** Series config for tooltip/legend labels, icons and token colours. */
  config?: ChartConfig;
}

/**
 * Responsive recharts host with an accessible name. Children are the
 * recharts chart element; tooltip and legend content come from
 * `ChartTooltipContent` / `ChartLegendContent` below.
 */
export function ChartContainer({
  config = {},
  className,
  children,
  ...props
}: ChartContainerProps): React.JSX.Element {
  return (
    <ChartConfigContext.Provider value={config}>
      <div
        data-slot="chart"
        className={cn("flex aspect-video w-full justify-center", className)}
        {...props}
      >
        <ResponsiveContainer>{children as React.ReactElement}</ResponsiveContainer>
      </div>
    </ChartConfigContext.Provider>
  );
}

interface TooltipPayloadEntry {
  name?: string;
  value?: number | string;
  color?: string;
  dataKey?: string | number;
  payload?: Record<string, unknown>;
}

interface ChartTooltipContentProps {
  active?: boolean;
  payload?: TooltipPayloadEntry[];
  label?: unknown;
  /** Overrides the label row (donut tooltips pass the slice label). */
  labelKey?: string;
  /** Formats values; defaults to the raw value. */
  formatter?: (value: number | string, name: string) => React.ReactNode;
}

/**
 * Themed tooltip: `popover` tokens, per-series swatch plus text label.
 * The swatch colour comes from the series fill/stroke, so the label text —
 * never the colour alone — carries the meaning.
 */
export function ChartTooltipContent({
  active,
  payload,
  label,
  labelKey,
  formatter,
}: ChartTooltipContentProps): React.JSX.Element | null {
  const config = useChartConfig();
  if (active !== true || payload === undefined || payload.length === 0) return null;
  const labelText =
    labelKey !== undefined
      ? // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
        String(payload[0]?.payload?.[labelKey] ?? payload[0]?.name ?? "")
      : // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
        String(label ?? payload[0]?.name ?? "");
  return (
    <div className="rounded-lg border border-border bg-popover px-3 py-1.5 text-xs shadow-lg">
      {labelText !== "" && (
        <div className="mb-1 font-medium text-popover-foreground">{labelText}</div>
      )}
      <div className="grid gap-1">
        {payload.map((entry, index) => {
          // Recharts repeats one dataKey across Pie legend entries, so the
          // index keeps sibling keys unique.
          const key = `${String(entry.dataKey ?? entry.name ?? "series")}-${index}`;
          const series = config[String(entry.dataKey ?? entry.name ?? key)];
          const name = series?.label ?? entry.name ?? key;
          const Icon = series?.icon;
          return (
            <div key={key} className="flex items-center gap-2 text-popover-foreground">
              <span
                aria-hidden="true"
                className="size-2 shrink-0 rounded-xs"
                style={{ backgroundColor: entry.color }}
              />
              {Icon === undefined ? null : <Icon aria-hidden="true" className="size-3 shrink-0" />}
              <span>{name}</span>
              <span className="ml-auto pl-4 font-medium tabular-nums">
                {formatter === undefined
                  ? String(entry.value ?? "")
                  : formatter(entry.value ?? "", key)}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

interface LegendPayloadEntry {
  value?: string;
  color?: string;
  dataKey?: string | number;
}

interface ChartLegendContentProps {
  payload?: LegendPayloadEntry[];
  /** Appends the formatted value to each legend label (donut cards). */
  formatter?: (value: string) => React.ReactNode;
}

/** Themed legend: text labels (plus optional icons/values), never colour alone. */
export function ChartLegendContent({
  payload,
  formatter,
}: ChartLegendContentProps): React.JSX.Element | null {
  const config = useChartConfig();
  if (payload === undefined || payload.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center justify-center gap-x-4 gap-y-1 pt-2 text-xs text-muted-foreground">
      {payload.map((entry, index) => {
        // Recharts repeats one dataKey across Pie legend entries, so the
        // index keeps sibling keys unique.
        const key = `${String(entry.dataKey ?? entry.value ?? "series")}-${index}`;
        const series = config[String(entry.dataKey ?? entry.value ?? key)];
        const name = series?.label ?? entry.value ?? key;
        const Icon = series?.icon;
        return (
          <span key={key} className="flex items-center gap-1.5">
            <span
              aria-hidden="true"
              className="size-2 shrink-0 rounded-xs"
              style={{ backgroundColor: entry.color }}
            />
            {Icon === undefined ? null : <Icon aria-hidden="true" className="size-3 shrink-0" />}
            <span>{name}</span>
            {formatter === undefined ? null : (
              <span className="font-medium tabular-nums">{formatter(key)}</span>
            )}
          </span>
        );
      })}
    </div>
  );
}
