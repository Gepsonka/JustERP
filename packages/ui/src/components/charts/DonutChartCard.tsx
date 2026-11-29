/**
 * ERP donut chart card (issue 178): aggregate groups as slices.
 *
 * Slices cycle the theme tokens, the legend prints every slice label with
 * its formatted value, and the data table repeats it all — colour is only
 * ever a redundant cue.
 */
import * as React from "react";
import { Cell, Pie, PieChart, Legend, Tooltip } from "recharts";
import {
  ChartContainer,
  ChartLegendContent,
  ChartTooltipContent,
  chartToken,
  useChartTheme,
  type ChartConfig,
} from "../chart.js";
import { ChartCardShell } from "./ChartCardShell.js";
import { formatChartValue, type ChartCardProps } from "./types.js";

export type DonutChartCardProps = ChartCardProps;

/** Donut chart with a valued legend, themed tooltip and a data table. */
export function DonutChartCard({
  format = "number",
  formatOptions,
  ...shell
}: DonutChartCardProps): React.JSX.Element {
  const theme = useChartTheme();
  const formatValue = React.useCallback(
    (value: number | string) =>
      formatChartValue(typeof value === "number" ? value : Number(value), format, formatOptions),
    [format, formatOptions],
  );
  return (
    <ChartCardShell format={format} formatOptions={formatOptions} {...shell}>
      {({ data, summaryId }) => {
        const config: ChartConfig = Object.fromEntries(
          data.map((item, index) => [
            item.key ?? item.label,
            { label: item.label, color: chartToken(index) },
          ]),
        );
        const valuesByKey = new Map(
          data.map((item) => [item.key ?? item.label, formatValue(item.value)]),
        );
        return (
          <ChartContainer
            role="img"
            aria-label={shell.title}
            aria-describedby={summaryId}
            config={config}
          >
            <PieChart>
              <Tooltip
                content={
                  <ChartTooltipContent labelKey="label" formatter={(value) => formatValue(value)} />
                }
              />
              <Legend
                content={<ChartLegendContent formatter={(key) => valuesByKey.get(key) ?? ""} />}
              />
              <Pie
                data={data}
                dataKey="value"
                nameKey="label"
                innerRadius="55%"
                outerRadius="85%"
                paddingAngle={2}
                strokeWidth={0}
              >
                {data.map((item, index) => (
                  // eslint-disable-next-line @typescript-eslint/no-deprecated -- recharts 3 still renders <Cell>; moving the colours into the data is a separate change
                  <Cell
                    key={item.key ?? item.label}
                    fill={theme.series[index % theme.series.length]}
                  />
                ))}
              </Pie>
            </PieChart>
          </ChartContainer>
        );
      }}
    </ChartCardShell>
  );
}

export default DonutChartCard;
