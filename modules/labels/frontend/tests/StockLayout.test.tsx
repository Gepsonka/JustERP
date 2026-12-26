import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { OrientationWithLayout, drawStock } from "../src/StockLayout.js";
import { show } from "./testkit.js";

const SHEET = {
  kind: "sheet",
  width_mm: "70",
  height_mm: "37",
  columns: 3,
  rows: 8,
  margin_top_mm: "0.5",
  pitch_x_mm: "70",
  pitch_y_mm: "37",
};

describe("drawing of a label stock", () => {
  it("places the labels of a sheet by margin and pitch", () => {
    const drawing = drawStock(SHEET);
    expect(drawing?.labels).toHaveLength(24);
    expect(drawing?.labels[4]).toEqual({ x: 70, y: 37.5, width: 70, height: 37 });
    expect(drawing?.fits).toBe(true);
  });

  it.each([
    ["too many columns", { columns: 4 }],
    ["overlapping rows", { pitch_y_mm: "30" }],
    ["a wide margin", { margin_left_mm: "5" }],
  ])("notices %s", (_, change) => {
    expect(drawStock({ ...SHEET, ...change })?.fits).toBe(false);
  });

  it("follows the form and says when the labels do not fit", async () => {
    show(
      <OrientationWithLayout
        def={{ name: "orientation", type: "select", label: "Orientation" }}
        value="portrait"
        onChange={() => undefined}
        formValues={{ ...SHEET, columns: 4 }}
      />,
    );
    expect(await screen.findByText(/The labels do not fit/)).toBeInTheDocument();
  });

  it("draws nothing without measures", () => {
    expect(drawStock({ kind: "roll" })).toBeNull();
  });
});
