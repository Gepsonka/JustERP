import { describe, expect, it } from "vitest";
import { choiceLabel } from "../src/choices.js";
import type { FieldDef } from "../src/types.js";

const field: FieldDef = {
  name: "provider",
  type: "select",
  options: { choices: [{ value: "ECB", label: "Európai Központi Bank" }, { value: "X" }, "MNB"] },
};

describe("choiceLabel", () => {
  it("translates a value that has a label", () => {
    expect(choiceLabel(field, "ECB")).toBe("Európai Központi Bank");
  });

  it("shows any other value as stored", () => {
    expect(choiceLabel(field, "X")).toBe("X");
    expect(choiceLabel(field, "MNB")).toBe("MNB");
    expect(choiceLabel(field, "gone")).toBe("gone");
    expect(choiceLabel(undefined, "ECB")).toBe("ECB");
  });
});
