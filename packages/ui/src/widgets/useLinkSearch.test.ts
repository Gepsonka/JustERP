import { describe, expect, it } from "vitest";
import type { LinkOption } from "./LinkWidget.js";
import { recordMeant } from "./useLinkSearch.js";

const option = (label: string, name: string | null = null): LinkOption => ({
  id: `${label}/${name ?? ""}`,
  label,
  name,
});

describe("the record a text means when nobody saw the matches", () => {
  it.each([
    ["the whole name", "widget red", option("Widget Red", "ITEM-1")],
    ["the whole code", "item-1", option("Widget Red", "ITEM-1")],
    ["a code of its own", "sku-1", { ...option("Widget Red", "ITEM-1"), codes: ["SKU-1"] }],
    ["the beginning of the name", "wid", option("Widget Red", "ITEM-1")],
    ["the beginning of a later word", "re", option("Widget Red", "ITEM-1")],
    ["several words, the last one begun", "widget r", option("Widget Red", "ITEM-1")],
    ["a whole word with a digit", "m8", option("Nut M8, zinc", "ITEM-1")],
    ["a word behind one with a digit", "m8, z", option("Nut M8, zinc", "ITEM-1")],
    ["a word in brackets", "red", option("Widget (Red)", "ITEM-1")],
    ["accented letters", "ár", option("Bolti Ár", "ITEM-1")],
  ])("takes %s", (_, text, only) => {
    expect(recordMeant([only], text)).toBe(only);
  });

  it.each([
    ["a code that goes on", "item-1", option("Widget Red", "ITEM-10")],
    ["a code that goes on, where it is the name", "sku-1", option("SKU-10", "SKU-10")],
    ["a code without its number", "sku", option("SKU-10", "SKU-10")],
    ["a code of its own that goes on", "sku-1", { ...option("Red"), codes: ["SKU-10"] }],
    ["a size that goes on", "m1", option("Bolt M10", "ITEM-1")],
    ["a variant of a code", "sku-1", option("SKU-1-XL", "SKU-1-XL")],
    ["the middle of a word", "idget", option("Widget Red", "ITEM-1")],
    ["a match by something the name does not say", "4006381", option("Widget Red", "ITEM-1")],
  ])("does not take %s", (_, text, only) => {
    expect(recordMeant([only], text)).toBe("unlike");
  });

  it("takes the exact one of several, and otherwise none of them", () => {
    const red = option("Widget Red", "SKU-1");
    const others = [option("Widget Blue", "SKU-10"), option("Widget Green", "SKU-11")];
    expect(recordMeant([others[0]!, red, others[1]!], "sku-1")).toBe(red);
    expect(recordMeant(others, "widget")).toBe("several");
    expect(recordMeant([], "widget")).toBe("none");
  });
});
