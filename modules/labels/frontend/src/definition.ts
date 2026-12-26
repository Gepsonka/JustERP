/**
 * Label definitions in the editor: pure functions that return a new
 * definition. A property is either changed for every label size or, as an
 * override, for one size only; the server lays the overrides over the element.
 */

/** One text, or one per language (shipped templates). */
export type LocalText = string | Record<string, string>;

export type ElementType = "text" | "field" | "barcode" | "line" | "box";

export interface LabelElement {
  id: string;
  type: ElementType;
  [property: string]: unknown;
}

/** A copy of `record` without one key. */
function without<T>(record: Record<string, T>, key: string): Record<string, T> {
  return Object.fromEntries(Object.entries(record).filter(([name]) => name !== key));
}

type Overrides = Record<string, Record<string, unknown>>;

export interface Definition {
  rows: string | null;
  quantity: string | null;
  elements: LabelElement[];
  /** `"50x30"` -> element id -> properties that differ on that size. */
  sizes: Record<string, Overrides>;
}

export const ELEMENT_TYPES: readonly ElementType[] = ["field", "barcode", "text", "line", "box"];
export const SYMBOLOGIES = ["code128", "ean13", "qr", "datamatrix"] as const;

/** The text in `language`, else English, else the first one there is. */
export function localText(value: unknown, language: string): string {
  if (typeof value === "string") return value;
  if (typeof value !== "object" || value === null) return "";
  const texts = value as Record<string, string>;
  return (
    texts[language] ??
    texts[language.split("-")[0] ?? ""] ??
    texts.en ??
    Object.values(texts)[0] ??
    ""
  );
}

/** Change the text of one language; a plain text stays plain. */
export function withLocalText(value: unknown, language: string, text: string): LocalText {
  if (typeof value !== "object" || value === null) return text;
  const texts = value as Record<string, string>;
  const base = language.split("-")[0] ?? language;
  return { ...texts, [language in texts ? language : base]: text };
}

/** The `sizes` key of a label, as the server builds it. */
export function sizeKey(width: number, height: number): string {
  const short = (value: number): string => String(Math.round(value * 100) / 100);
  return `${short(width)}x${short(height)}`;
}

/** The size of a stock as it is read, after the landscape turn. */
export function stockSize(stock: {
  width_mm: string;
  height_mm: string;
  orientation: string;
}): string {
  const [width, height] = [Number(stock.width_mm), Number(stock.height_mm)];
  return stock.orientation === "landscape" ? sizeKey(height, width) : sizeKey(width, height);
}

/** An element as it looks on one size (`null`: on sizes without overrides). */
export function elementFor(
  definition: Definition,
  id: string,
  size: string | null,
): LabelElement | null {
  const element = definition.elements.find((item) => item.id === id);
  if (element === undefined) return null;
  const overrides = size === null ? undefined : definition.sizes[size]?.[id];
  return { ...element, ...overrides, id: element.id, type: element.type };
}

export function isOverridden(
  definition: Definition,
  id: string,
  size: string,
  property: string,
): boolean {
  return property in (definition.sizes[size]?.[id] ?? {});
}

function withOverrides(
  definition: Definition,
  size: string,
  id: string,
  changes: Record<string, unknown>,
): Definition {
  const others = without(definition.sizes[size] ?? {}, id);
  const ofSize: Overrides = Object.keys(changes).length > 0 ? { ...others, [id]: changes } : others;
  const sizes = without(definition.sizes, size);
  return {
    ...definition,
    sizes: Object.keys(ofSize).length > 0 ? { ...sizes, [size]: ofSize } : sizes,
  };
}

/**
 * Set a property for every size (`size` null) or for one size. A size value
 * equal to the general one is no override, so it is dropped.
 */
export function setProperty(
  definition: Definition,
  id: string,
  size: string | null,
  property: string,
  value: unknown,
): Definition {
  const element = definition.elements.find((item) => item.id === id);
  if (element === undefined) return definition;
  if (size === null) {
    return {
      ...definition,
      elements: definition.elements.map((item) =>
        item.id === id ? { ...item, [property]: value } : item,
      ),
    };
  }
  const others = without(definition.sizes[size]?.[id] ?? {}, property);
  const changes = element[property] === value ? others : { ...others, [property]: value };
  return withOverrides(definition, size, id, changes);
}

/** Forget what one size changed on an element. */
export function clearOverrides(definition: Definition, id: string, size: string): Definition {
  return withOverrides(definition, size, id, {});
}

const NEW_ELEMENTS: Record<ElementType, Record<string, unknown>> = {
  text: { text: "", width: 30, height: 5, font_size: 10 },
  field: {
    value: "doc.name",
    prefix: "",
    suffix: "",
    anchor_x: "stretch",
    x: 2,
    margin_end_x: 2,
    height: 5,
    font_size: 10,
    min_font_size: 6,
  },
  barcode: {
    value: "doc.name",
    symbology: "code128",
    show_text: true,
    align: "center",
    anchor_x: "stretch",
    anchor_y: "bottom",
    x: 1,
    y: 1,
    margin_end_x: 1,
    height: 12,
  },
  line: { anchor_x: "stretch", x: 1, y: 10, margin_end_x: 1, thickness: 0.3 },
  box: {
    anchor_x: "stretch",
    anchor_y: "stretch",
    x: 1,
    y: 1,
    margin_end_x: 1,
    margin_end_y: 1,
    thickness: 0.3,
  },
};

const DEFAULTS: Record<string, unknown> = {
  anchor_x: "left",
  anchor_y: "top",
  x: 0,
  y: 0,
  width: 0,
  height: 0,
  margin_end_x: 0,
  margin_end_y: 0,
  hidden: false,
};

const TEXT_DEFAULTS: Record<string, unknown> = {
  bold: false,
  align: "left",
  valign: "top",
  wrap: false,
  max_lines: null,
  min_font_size: null,
};

/** Add an element with sensible measures; returns the new id as well. */
export function addElement(
  definition: Definition,
  type: ElementType,
): { definition: Definition; id: string } {
  const taken = new Set(definition.elements.map((item) => item.id));
  let number = 1;
  while (taken.has(`${type}_${number}`)) number += 1;
  const id = `${type}_${number}`;
  const element: LabelElement = {
    id,
    type,
    ...DEFAULTS,
    ...(type === "text" || type === "field" ? TEXT_DEFAULTS : {}),
    ...NEW_ELEMENTS[type],
  };
  return { definition: { ...definition, elements: [...definition.elements, element] }, id };
}

export function removeElement(definition: Definition, id: string): Definition {
  let result = { ...definition, elements: definition.elements.filter((item) => item.id !== id) };
  for (const size of Object.keys(definition.sizes)) result = clearOverrides(result, id, size);
  return result;
}

export function newDefinition(): Definition {
  return addElement({ rows: null, quantity: null, elements: [], sizes: {} }, "field").definition;
}
