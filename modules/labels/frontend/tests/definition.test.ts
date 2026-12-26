import { describe, expect, it } from "vitest";
import {
  addElement,
  clearOverrides,
  elementFor,
  localText,
  newDefinition,
  removeElement,
  setProperty,
  stockSize,
  withLocalText,
} from "../src/definition.js";

const base = newDefinition();
const id = base.elements[0]?.id ?? "";

describe("label definitions", () => {
  it("changes a property for every size", () => {
    const changed = setProperty(base, id, null, "font_size", 14);
    expect(elementFor(changed, id, "50x30")?.font_size).toBe(14);
    expect(changed.sizes).toEqual({});
    expect(base.elements[0]?.font_size).toBe(10);
  });

  it("changes a property for one size only", () => {
    const changed = setProperty(base, id, "50x30", "font_size", 14);
    expect(changed.sizes).toEqual({ "50x30": { [id]: { font_size: 14 } } });
    expect(elementFor(changed, id, "50x30")?.font_size).toBe(14);
    expect(elementFor(changed, id, "100x50")?.font_size).toBe(10);
    expect(elementFor(changed, id, null)?.font_size).toBe(10);
  });

  it("keeps no override that says the same as the element", () => {
    const changed = setProperty(base, id, "50x30", "font_size", 14);
    expect(setProperty(changed, id, "50x30", "font_size", 10).sizes).toEqual({});
    expect(clearOverrides(changed, id, "50x30").sizes).toEqual({});
  });

  it("gives new elements free ids and removes them with their overrides", () => {
    const one = addElement(base, "barcode");
    const two = addElement(one.definition, "barcode");
    expect([one.id, two.id]).toEqual(["barcode_1", "barcode_2"]);
    const changed = setProperty(two.definition, two.id, "50x30", "height", 5);
    const removed = removeElement(changed, two.id);
    expect(removed.elements.map((item) => item.id)).toEqual([id, "barcode_1"]);
    expect(removed.sizes).toEqual({});
  });

  it("names a size the way the label is read", () => {
    const stock = { width_mm: "38.10", height_mm: "21.20", orientation: "portrait" };
    expect(stockSize(stock)).toBe("38.1x21.2");
    expect(stockSize({ ...stock, orientation: "landscape" })).toBe("21.2x38.1");
  });

  it("reads and changes the text of one language", () => {
    const texts = { en: "To: ", hu: "Ide: " };
    expect(localText(texts, "hu")).toBe("Ide: ");
    expect(localText(texts, "de")).toBe("To: ");
    expect(withLocalText(texts, "hu", "Hova: ")).toEqual({ en: "To: ", hu: "Hova: " });
    expect(withLocalText("To: ", "hu", "Ide: ")).toBe("Ide: ");
  });
});
