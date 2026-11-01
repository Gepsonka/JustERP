import { describe, expect, it } from "vitest";
import definition, { PrintButton, PrintFormatEditor, PrintFormatList } from "../src/index.js";

describe("printing frontend module", () => {
  it("registers the editor routes and navigation under the printing name", () => {
    expect(definition.name).toBe("printing");
    expect(definition.routes?.map((route) => route.path)).toEqual([
      "/printing/formats",
      "/printing/formats/:formatId",
    ]);
    for (const route of definition.routes ?? []) {
      expect(route.permission).toBe("printing.PrintFormat:read");
    }
    expect(definition.navigation).toEqual([
      {
        section: "Administration",
        label: "Print Formats",
        path: "/printing/formats",
        icon: "Printer",
      },
    ]);
    expect(definition.actions ?? []).toEqual([]);
  });

  it("exports the documented form components", () => {
    expect(PrintButton).toEqual(expect.any(Function));
    expect(PrintFormatEditor).toEqual(expect.any(Function));
    expect(PrintFormatList).toEqual(expect.any(Function));
  });
});
