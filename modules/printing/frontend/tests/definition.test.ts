import { describe, expect, it } from "vitest";
import definition, {
  PrintBatchButton,
  PrintButton,
  PrintFormatEditor,
  PrintFormatList,
  PrintLogList,
} from "../src/index.js";

describe("printing frontend module", () => {
  it("registers the editor routes and navigation under the printing name", () => {
    expect(definition.name).toBe("printing");
    expect(definition.routes?.map((route) => route.path)).toEqual([
      "/printing/formats",
      "/printing/formats/:formatId",
      "/printing/logs",
    ]);
    expect(definition.navigation).toEqual([
      {
        section: "Administration",
        label: "Print Formats",
        path: "/printing/formats",
        icon: "Printer",
      },
      {
        section: "Administration",
        label: "Print Log",
        path: "/printing/logs",
        icon: "History",
      },
    ]);
    expect(definition.actions ?? []).toEqual([]);
  });

  it("exports the documented form components", () => {
    expect(PrintButton).toEqual(expect.any(Function));
    expect(PrintBatchButton).toEqual(expect.any(Function));
    expect(PrintFormatEditor).toEqual(expect.any(Function));
    expect(PrintFormatList).toEqual(expect.any(Function));
    expect(PrintLogList).toEqual(expect.any(Function));
  });
});
