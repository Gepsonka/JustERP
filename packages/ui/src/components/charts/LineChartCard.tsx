/**
 * ERP line chart card (issue #178): one aggregate series over groups.
 *
 * A solid line with markers plus direct value labels; multi-line use goes
 * through `chartDash` so lines differ by dash as well as token colour.
 */
import * as React from "react";
import { CartesianGrid, LabelList, Line, LineChart, XAxis, YAxis } from "recharts";
import { Legend, Tooltip } from "recharts";
import {
  ChartContainer,
  ChartLegendContent,
  ChartTooltipContent,
  useChartTheme,
} from "../chart.js";
import { ChartCardShell } from "./ChartCardShell.js";
import { formatChartValue, type ChartCardProps } from "./types.js";

export interface LineChartCardProps extends ChartCardProps {
  groupLabel?: string;
}

/** Line chart with markers, value labels and a data table. */
export function LineChartCard({
  groupLabel = "Group",
  format = "number",
  formatOptions,
  ...shell
}: LineChartCardProps): React.JSX.Element {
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
          <LineChart data={data} margin={{ top: 16, right: 16, bottom: 0, left: 0 }}>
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
              cursor={{ stroke: theme.grid }}
            />
            <Legend content={<ChartLegendContent />} />
            <Line
              type="monotone"
              dataKey="value"
              name={groupLabel}
              stroke={seriesColor}
              strokeWidth={2}
              dot={{ fill: seriesColor, r: 3 }}
              activeDot={{ r: 5 }}
            >
              <LabelList
                dataKey="value"
                position="top"
                fill={theme.tick}
                fontSize={12}
                formatter={(value: React.ReactNode) =>
                  formatChartValue(Number(value), format, formatOptions)
                }
              />
            </Line>
          </LineChart>
        </ChartContainer>
      )}
    </ChartCardShell>
  );
}

export default LineChartCard;
