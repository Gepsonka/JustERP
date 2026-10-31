import { describe, expect, it } from "vitest";
import {
  buildMovePayload,
  cardTitle,
  columnKeyOf,
  groupChoices,
  groupRecords,
  orderColumns,
  parseKanbanConfig,
} from "./kanban.js";
import type { EntityMeta, FieldDef, KanbanConfig, LayoutNode } from "@justerp/engine";

const STATUS_FIELD: FieldDef = {
  name: "status",
  type: "select",
  label: "Status",
  options: { choices: ["Lead", "Active", "Inactive"] },
};

const META = {
  title_field: "customer_name",
} as EntityMeta;

const CONFIG: KanbanConfig = {
  id: "kb_customers",
  group_by: "status",
  title_field: "customer_name",
  card_fields: ["email"],
  badge_fields: ["status"],
  column_order: ["Active", "Lead"],
  show_empty: true,
  card_limit: 10,
};

function node(config: KanbanConfig): LayoutNode[] {
  return [{ kanban: config }];
}

describe("parseKanbanConfig", () => {
  it("returns the kanban node of a layout", () => {
    expect(parseKanbanConfig(node(CONFIG))).toEqual(CONFIG);
  });

  it("finds a kanban node nested in a section", () => {
    expect(
      parseKanbanConfig([
        { section: { id: "sec", label: "Main", columns: 1 }, children: node(CONFIG) },
      ]),
    ).toEqual(CONFIG);
  });

  it("returns null when no kanban node exists", () => {
    expect(parseKanbanConfig([])).toBeNull();
    expect(parseKanbanConfig(null)).toBeNull();
    expect(parseKanbanConfig([{ field: { id: "f", field: "status" } }])).toBeNull();
  });
});

describe("columns", () => {
  it("derives choice columns and maps empties to Unassigned", () => {
    expect(groupChoices(STATUS_FIELD)).toEqual(["Lead", "Active", "Inactive"]);
    expect(groupChoices(undefined)).toEqual([]);
    expect(columnKeyOf({ status: undefined }, "status")).toBe("Unassigned");
    expect(columnKeyOf({ status: "" }, "status")).toBe("Unassigned");
    expect(columnKeyOf({ status: "Active" }, "status")).toBe("Active");
    expect(columnKeyOf({ status: 3 }, "status")).toBe("3");
  });

  it("orders columns by config, then choices, then unseen values", () => {
    expect(
      orderColumns(CONFIG, STATUS_FIELD, ["Lead", "Active", "Inactive", "Stale"]).map((column) => [
        column.key,
        column.known,
      ]),
    ).toEqual([
      ["Active", true],
      ["Lead", true],
      ["Inactive", true],
      ["Stale", false],
      ["Unassigned", false],
    ]);
  });

  it("ignores unknown column_order entries when choices exist", () => {
    expect(
      orderColumns(
        { id: "kb", group_by: "status", column_order: ["Bogus", "Lead"] },
        STATUS_FIELD,
        [],
      ).map((column) => column.key),
    ).toEqual(["Lead", "Active", "Inactive", "Unassigned"]);
  });

  it("keeps declared empty columns in the order (the view hides them)", () => {
    expect(
      orderColumns({ id: "kb", group_by: "status", show_empty: false }, STATUS_FIELD, []).map(
        (column) => column.key,
      ),
    ).toEqual(["Lead", "Active", "Inactive", "Unassigned"]);
  });

  it("returns only seen values for fields without choices", () => {
    expect(
      orderColumns(
        { id: "kb", group_by: "state" },
        { name: "state", type: "data", label: "State" },
        ["a"],
      ).map((column) => column.key),
    ).toEqual(["a", "Unassigned"]);
  });
});

describe("records", () => {
  it("groups records by the group field", () => {
    const groups = groupRecords(
      [{ id: "1", status: "Lead" }, { id: "2" }, { id: "3", status: "Lead" }],
      "status",
    );
    expect(groups.get("Lead")?.map((record) => record["id"])).toEqual(["1", "3"]);
    expect(groups.get("Unassigned")?.map((record) => record["id"])).toEqual(["2"]);
  });

  it("falls back through title field, name, then id for card titles", () => {
    expect(cardTitle({ id: "1", customer_name: "Acme" }, META, CONFIG)).toBe("Acme");
    expect(cardTitle({ id: "1" }, META, CONFIG)).toBe("1");
    expect(
      cardTitle({ id: "1", name: "CUST-1" }, { title_field: undefined } as EntityMeta, {
        id: "kb",
        group_by: "status",
      }),
    ).toBe("CUST-1");
  });

  it("builds a move payload with the current version", () => {
    expect(buildMovePayload({ id: "1", version: 2 }, "status", "Active")).toEqual({
      values: { version: 2, status: "Active" },
      version: 2,
    });
    expect(buildMovePayload({ id: "1", version: 2 }, "status", "Unassigned")).toEqual({
      values: { version: 2, status: null },
      version: 2,
    });
    expect(buildMovePayload({ id: "1" }, "status", "Active")).toBeNull();
  });
});
