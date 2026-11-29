import { describe, expect, it } from "vitest";
import type { AccountDocument } from "../src/accountingApi.js";
import { buildAccountTree } from "../src/accounts.js";

function account(overrides: Partial<AccountDocument> & { id: string }): AccountDocument {
  return {
    name: `ACC-${overrides.id}`,
    account_code: overrides.id,
    account_name: `Account ${overrides.id}`,
    root_type: "Asset",
    account_type: "none",
    parent_account: null,
    is_group: false,
    currency: null,
    disabled: false,
    ...overrides,
  };
}

describe("chart of accounts tree", () => {
  it("nests children under their parents, roots first, sorted by code", () => {
    const tree = buildAccountTree([
      account({ id: "1100", parent_account: "1000" }),
      account({ id: "1000", is_group: true }),
      account({ id: "1110", parent_account: "1000" }),
      account({ id: "4000", root_type: "Income", is_group: true }),
    ]);
    expect(tree.map((node) => node.account.account_code)).toEqual(["1000", "4000"]);
    expect(tree[0]?.children.map((node) => node.account.account_code)).toEqual(["1100", "1110"]);
    expect(tree[1]?.children).toEqual([]);
  });

  it("treats orphaned parents as roots instead of dropping them", () => {
    const tree = buildAccountTree([account({ id: "1100", parent_account: "missing" })]);
    expect(tree.map((node) => node.account.account_code)).toEqual(["1100"]);
  });

  it("builds an empty forest from an empty chart", () => {
    expect(buildAccountTree([])).toEqual([]);
  });
});
