import { describe, expect, it } from "vitest";
import definition, { PrintFormatEditor, PrintFormatList, PrintLogList } from "../src/index.js";
import { PrintBatchButton } from "../src/PrintBatchButton.js";
import { PrintButton } from "../src/PrintButton.js";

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
  });

  it("adds Print to every document and to the selected rows of every list", () => {
    expect(definition.slots).toEqual({
      "{entity}.form.actions": PrintButton,
      "{entity}.list.row_actions": PrintBatchButton,
    });
  });

  it("exports its pages", () => {
    expect(PrintFormatEditor).toEqual(expect.any(Function));
    expect(PrintFormatList).toEqual(expect.any(Function));
    expect(PrintLogList).toEqual(expect.any(Function));
  });
});
