/**
 * ERP bar chart card (issue #178): one aggregate series over groups.
 *
 * Direct value labels sit on every bar and the legend carries the series
 * text, so the token colour is never the only encoding. Animations stay
 * off so server-rendered and tested output is deterministic.
 */
import * as React from "react";
import { Bar, BarChart, CartesianGrid, LabelList, XAxis, YAxis } from "recharts";
import { Legend, Tooltip } from "recharts";
import {
  ChartContainer,
  ChartLegendContent,
  ChartTooltipContent,
  useChartTheme,
} from "../chart.js";
import { ChartCardShell } from "./ChartCardShell.js";
import { formatChartValue, type ChartCardProps } from "./types.js";

export interface BarChartCardProps extends ChartCardProps {
  /** X-axis label shown to sighted users (the table carries it for SR). */
  groupLabel?: string;
}

/** Bar chart with value labels, themed tooltip/legend and a data table. */
export function BarChartCard({
  groupLabel = "Group",
  format = "number",
  formatOptions,
  ...shell
}: BarChartCardProps): React.JSX.Element {
  const theme = useChartTheme();
  const [seriesColor] = theme.series;
  const formatValue = React.useCallback(
    (value: number | string) =>
      formatChartValue(typeof value === "number" ? value : Number(value), format, formatOptions),
    [format, formatOptions],
  );
  return (
    <ChartCardShell format={format} formatOptions={formatOptions} {...shell}>
      {({ data, summaryId }) => (
        <ChartContainer
          role="img"
          aria-label={shell.title}
          aria-describedby={summaryId}
          config={{ value: { label: shell.title, color: "chart-1" } }}
        >
          <BarChart data={data} margin={{ top: 16, right: 8, bottom: 0, left: 0 }}>
            <CartesianGrid vertical={false} stroke={theme.grid} />
            <XAxis
              dataKey="label"
              tickLine={false}
              axisLine={false}
              tick={{ fill: theme.tick, fontSize: 12 }}
              interval={0}
              height={48}
              angle={data.length > 4 ? -24 : 0}
              textAnchor={data.length > 4 ? "end" : "middle"}
            />
            <YAxis
              tickLine={false}
              axisLine={false}
              tick={{ fill: theme.tick, fontSize: 12 }}
              tickFormatter={(value: number) => formatChartValue(value, format, formatOptions)}
              width={56}
            />
            <Tooltip
              content={<ChartTooltipContent labelKey="label" formatter={formatValue} />}
              cursor={{ fill: theme.grid, opacity: 0.4 }}
            />
            <Legend content={<ChartLegendContent />} />
            <Bar dataKey="value" name={groupLabel} fill={seriesColor} radius={[4, 4, 0, 0]}>
              <LabelList
                dataKey="value"
                position="top"
                fill={theme.tick}
                fontSize={12}
                formatter={(value: React.ReactNode) =>
                  formatChartValue(Number(value), format, formatOptions)
                }
              />
            </Bar>
          </BarChart>
        </ChartContainer>
      )}
    </ChartCardShell>
  );
}

export default BarChartCard;
