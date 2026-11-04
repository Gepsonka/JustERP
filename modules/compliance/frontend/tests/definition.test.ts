import { describe, expect, it } from "vitest";
import definition, { AnonymizationWizard, ExportList, SubjectRequest } from "../src/index.js";

describe("compliance frontend module", () => {
  it("registers the admin routes and navigation under the compliance name", () => {
    expect(definition.name).toBe("compliance");
    expect(definition.routes?.map((route) => route.path)).toEqual([
      "/compliance/exports",
      "/compliance/anonymization",
      "/compliance/subject",
    ]);
    expect(definition.navigation).toEqual([
      {
        section: "Administration",
        label: "Data exports",
        path: "/compliance/exports",
        icon: "ShieldCheck",
      },
      {
        section: "Administration",
        label: "Anonymization",
        path: "/compliance/anonymization",
        icon: "ShieldAlert",
      },
      {
        section: "Administration",
        label: "Subject request",
        path: "/compliance/subject",
        icon: "FileJson",
      },
    ]);
    expect(definition.actions ?? []).toEqual([]);
  });

  it("exports the documented admin components", () => {
    expect(ExportList).toEqual(expect.any(Function));
    expect(AnonymizationWizard).toEqual(expect.any(Function));
    expect(SubjectRequest).toEqual(expect.any(Function));
  });
});
