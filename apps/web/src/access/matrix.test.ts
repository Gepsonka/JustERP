import type { RightsCell } from "@justerp/engine";
import { describe, expect, it } from "vitest";
import {
  aboveCeiling,
  ceilingMessage,
  cellKey,
  diffFromModule,
  groupByLevel,
  isOverride,
  matchesModule,
  previewChanges,
} from "./matrix.js";

function cell(overrides: Partial<RightsCell> = {}): RightsCell {
  return {
    role: "Sales User",
    permlevel: 0,
    if_owner: false,
    module: { read: true, write: true, create: false },
    tenant: null,
    effective: { read: true, write: true, create: false },
    ...overrides,
  };
}

describe("cellKey", () => {
  it("distinguishes owner cells from level cells", () => {
    expect(cellKey("Sales User", 0, false)).toBe("Sales User@0");
    expect(cellKey("Sales User", 0, true)).toBe("Sales User@0:owner");
    expect(cellKey("Sales User", 1, false)).toBe("Sales User@1");
  });
});

describe("diffFromModule", () => {
  it("lists rights flipped relative to the module default", () => {
    expect(diffFromModule({ read: true, write: true }, { read: true, write: false })).toEqual([
      "write",
    ]);
  });

  it("treats a missing module grant as all-denied", () => {
    expect(diffFromModule(null, { read: true, write: false })).toEqual(["read"]);
    expect(diffFromModule(null, { read: false })).toEqual([]);
  });
});

describe("matchesModule", () => {
  it("is true when the draft equals the module grant", () => {
    expect(matchesModule({ read: true }, { read: true })).toBe(true);
    expect(matchesModule({ read: true }, { read: false })).toBe(false);
  });
});

describe("aboveCeiling", () => {
  it("lists draft rights the module never granted", () => {
    expect(aboveCeiling({ read: true }, { read: true, amend: true, write: false })).toEqual([
      "amend",
    ]);
    expect(aboveCeiling({ read: true }, { read: true })).toEqual([]);
  });

  it("explains the ceiling in plain language", () => {
    expect(ceilingMessage([])).toBe("");
    expect(ceilingMessage(["amend"])).toContain("amend");
    expect(ceilingMessage(["amend"])).toContain("tighten");
  });
});

describe("isOverride", () => {
  it("is true only with a stored tenant override", () => {
    expect(isOverride(cell())).toBe(false);
    expect(isOverride(cell({ tenant: { read: true } }))).toBe(true);
  });
});

describe("groupByLevel", () => {
  it("groups cells by permlevel in ascending order", () => {
    const groups = groupByLevel([
      cell({ permlevel: 2 }),
      cell({ role: "Admin", permlevel: 0 }),
      cell({ permlevel: 0, if_owner: true }),
    ]);
    expect([...groups.keys()]).toEqual([0, 2]);
    expect(groups.get(0)).toHaveLength(2);
  });
});

describe("previewChanges", () => {
  it("lists drafts that flip effective rights, flagging resets", () => {
    const cells = [
      cell(),
      cell({ role: "Admin", tenant: { read: false }, effective: { read: false } }),
    ];
    const changes = previewChanges(
      cells,
      new Map([
        [cellKey("Sales User", 0, false), { read: true, write: false, create: false }],
        [cellKey("Admin", 0, false), { read: true, write: true, create: false }],
      ]),
    );
    expect(changes).toHaveLength(2);
    expect(changes[0]).toMatchObject({
      role: "Admin",
      resets: true,
      changed: ["read", "write"],
    });
    expect(changes[1]).toMatchObject({ role: "Sales User", resets: false });
  });

  it("skips drafts that change nothing", () => {
    const unchanged = { read: true, write: true, create: false };
    expect(
      previewChanges([cell()], new Map([[cellKey("Sales User", 0, false), unchanged]])),
    ).toEqual([]);
  });
});
