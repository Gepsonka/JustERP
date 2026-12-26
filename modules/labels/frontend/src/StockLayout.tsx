/**
 * The orientation field of a label stock with a drawing of the sheet or the
 * roll next to it, from the measures in the form as they are typed.
 */
import { useI18n, type WidgetProps } from "@justerp/engine";
import { SelectWidget } from "@justerp/ui";
import type { JSX } from "react";

const PAGES: Record<string, readonly [number, number]> = {
  A4: [210, 297],
  Letter: [215.9, 279.4],
};
const MAX_LABELS = 1200;

function measure(value: unknown, fallback: number): number {
  const parsed = typeof value === "string" || typeof value === "number" ? Number(value) : NaN;
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : fallback;
}

export interface StockDrawing {
  width: number;
  height: number;
  labels: { x: number; y: number; width: number; height: number }[];
  /** Labels stick out of the page or lie on top of each other. */
  fits: boolean;
}

/** Where the labels are, in mm; `null` while the measures say nothing. */
export function drawStock(values: Record<string, unknown>): StockDrawing | null {
  const width = measure(values.width_mm, 0);
  const height = measure(values.height_mm, 0);
  const columns = Math.trunc(measure(values.columns, 1));
  if (width === 0 || height === 0 || columns < 1) return null;
  if (values.kind !== "sheet") {
    const gap = measure(values.gap_mm, 0);
    const labels = [0, 1].flatMap((row) =>
      Array.from({ length: columns }, (_, column) => ({
        x: column * (width + gap),
        y: row * (height + gap),
        width,
        height,
      })),
    );
    return {
      width: columns * width + (columns - 1) * gap,
      height: 2 * height + gap,
      labels,
      fits: true,
    };
  }
  const page = PAGES[typeof values.page_size === "string" ? values.page_size : "A4"] ?? [210, 297];
  const rows = Math.trunc(measure(values.rows, 1));
  if (rows < 1 || rows * columns > MAX_LABELS) return null;
  const [left, top] = [measure(values.margin_left_mm, 0), measure(values.margin_top_mm, 0)];
  const [across, down] = [measure(values.pitch_x_mm, 0), measure(values.pitch_y_mm, 0)];
  const labels = Array.from({ length: rows * columns }, (_, index) => ({
    x: left + (index % columns) * across,
    y: top + Math.floor(index / columns) * down,
    width,
    height,
  }));
  const last = labels[labels.length - 1];
  const slack = 0.01;
  return {
    width: page[0],
    height: page[1],
    labels,
    fits:
      last !== undefined &&
      last.x + width <= page[0] + slack &&
      last.y + height <= page[1] + slack &&
      (columns === 1 || across >= width - slack) &&
      (rows === 1 || down >= height - slack),
  };
}

export function OrientationWithLayout(props: WidgetProps): JSX.Element {
  const { t } = useI18n();
  const values = props.formValues ?? {};
  const drawing = drawStock(values);
  return (
    <div className="flex flex-col gap-4">
      <SelectWidget {...props} />
      {drawing === null ? null : (
        <figure className="flex flex-col gap-2">
          <svg
            role="img"
            aria-label={t("labels.stock.drawing")}
            viewBox={`-1 -1 ${drawing.width + 2} ${drawing.height + 2}`}
            className="max-h-72 w-full max-w-xs rounded-sm bg-muted p-2"
          >
            {values.kind === "sheet" ? (
              <rect
                width={drawing.width}
                height={drawing.height}
                className="fill-background stroke-border"
              />
            ) : null}
            {drawing.labels.map((label) => (
              <rect
                key={`${label.x}:${label.y}`}
                {...label}
                rx={1}
                className={
                  drawing.fits
                    ? "fill-primary-soft stroke-primary"
                    : "fill-danger-soft stroke-destructive"
                }
                strokeWidth={0.5}
              />
            ))}
            {drawing.labels.slice(0, 1).map((label) => (
              // The first letter shows which way the text runs.
              <text
                key="direction"
                x={label.x + label.width / 2}
                y={label.y + label.height / 2}
                fontSize={Math.min(label.width, label.height) * 0.6}
                textAnchor="middle"
                dominantBaseline="central"
                transform={
                  values.orientation === "landscape"
                    ? `rotate(90 ${label.x + label.width / 2} ${label.y + label.height / 2})`
                    : undefined
                }
                className="fill-foreground"
              >
                A
              </text>
            ))}
          </svg>
          <figcaption
            className={`text-sm ${drawing.fits ? "text-muted-foreground" : "text-destructive"}`}
          >
            {drawing.fits ? t("labels.stock.drawing") : t("labels.stock.does_not_fit")}
          </figcaption>
        </figure>
      )}
    </div>
  );
}
