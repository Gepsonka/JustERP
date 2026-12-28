import { z } from "zod";
import { decimalFromNumber, decimalToString, parseDecimal } from "./expressions/decimal.js";
import { fieldLabel } from "./labels.js";
import type { EntityMeta, FieldDef } from "./types.js";

/** What the form says about a value it cannot accept. */
export interface SchemaMessages {
  required: (label: string) => string;
  number: string;
}

const ENGLISH: SchemaMessages = {
  required: (label) => `${label} is required`,
  number: "Enter a valid number",
};

/**
 * Runtime Zod schema built from compiled field metadata (`ARCHITECTURE.md`
 * §17.2). Covers every field type in `meta.field`: text-like types are
 * strings, ints stay numbers, `decimal`/`currency`/`percent`/`quantity`
 * are exact decimal strings (the API wire form for `numeric`, §20 — never
 * JS floats), checks are booleans, dates and links travel as ISO/UUID
 * strings, `attachment` fields are id/reference arrays, `image` fields hold
 * one reference (or null), and structural types (`table`, `json`,
 * `computed`) pass through as unknown so the renderer never blocks a field
 * it cannot validate.
 *
 * Required text-like fields reject a text of nothing but spaces; optional fields accept
 * `null` because widgets report a cleared control as `null`. Read-only and
 * computed fields are optional: the form never submits them, but saved
 * documents carry them back.
 */
function isRequiredField(f: EntityMeta["fields"][number]): boolean {
  return f.required === true && f.read_only !== true && f.type !== "computed";
}

/**
 * Exact-decimal field for `decimal`/`currency`/`percent`/`quantity`.
 *
 * Money is `numeric` on the wire as strings (`ARCHITECTURE.md` §20): the
 * API sends `"42.98"` (never a JS float), so the schema accepts the
 * string form, validates it with `parseDecimal`, and outputs the exact
 * string the widgets already hold. Finite numbers still parse (fixtures
 * and programmatic defaults) and normalize to exact strings through
 * `decimalFromNumber` — never through float arithmetic on the value.
 * Required fields reject the empty string with the required message;
 * malformed decimals fail with "Enter a valid number".
 */
function decimalField(required: boolean, message: string, number: string): z.ZodType {
  const stringPart = required
    ? z
        .string({ error: message })
        .trim()
        .min(1, message)
        .refine((value) => isDecimalText(value), {
          error: number,
        })
    : z
        .string({ error: message })
        .trim()
        .refine((value) => isDecimalText(value), {
          error: number,
        });
  const numberPart = z
    .number()
    .refine((value) => Number.isFinite(value), { error: number })
    .transform((value) => decimalToString(decimalFromNumber(value)));
  if (required) return z.union([stringPart, numberPart], { error: message });
  return z.union([stringPart, numberPart]);
}

function isDecimalText(value: string): boolean {
  try {
    parseDecimal(value);
    return true;
  } catch {
    return false;
  }
}

function buildFieldSchema(f: EntityMeta["fields"][number], text: SchemaMessages): z.ZodType {
  const required = isRequiredField(f);
  // `{ error }` makes null/undefined (untouched widgets report cleared as
  // null) fail with "… is required" instead of a type error.
  const message = text.required(fieldLabel(f));
  let field: z.ZodType;
  switch (f.type) {
    case "int":
      field = required ? z.number({ error: message }).int() : z.number().int();
      break;
    case "decimal":
    case "currency":
    case "percent":
    case "quantity":
      field = decimalField(required, message, text.number);
      break;
    case "check":
      field = required ? z.boolean({ error: message }) : z.boolean();
      break;
    case "multi_select":
      field = required ? z.array(z.string(), { error: message }) : z.array(z.string());
      break;
    case "table": {
      // Child-table columns ride along in `options.fields` (§7.2); rows
      // validate per column while engine keys (`id`, `parent_id`,
      // `parent_field`, `idx`) pass through the catchall.
      const columns = f.options?.fields;
      if (columns === undefined || columns.length === 0) {
        field = z.array(z.unknown());
        break;
      }
      const rowShape: Record<string, z.ZodType> = {};
      for (const column of columns) {
        rowShape[column.name] = cellSchema(column, buildFieldSchema(column, text));
      }
      field = z.array(z.object(rowShape).catchall(z.unknown()));
      break;
    }
    case "attachment":
      // Many files: the widget holds stored references, submitted as id lists.
      field = z.array(z.unknown());
      break;
    case "image":
      // One image: a single stored reference (or null), submitted as one id.
      field = z.unknown();
      break;
    case "json":
    case "computed":
      field = z.unknown();
      break;
    default:
      field = required
        ? z.string({ error: message }).refine((value) => value.trim() !== "", { error: message })
        : z.string();
      break;
  }
  return field;
}

/**
 * Whether the form marks a field as needed and offers no way to empty it. That
 * is more than `required`: a field with a default may be left out of a new
 * document, and still not be emptied. The schema therefore lets such a field
 * pass, and the server names it if it was emptied. A `check` always has a value.
 */
export function needsValue(def: FieldDef): boolean {
  return def.required === true || (def.needs_value === true && def.type !== "check");
}

/**
 * What a cell of a row may hold. Rows are sent cell by cell, so `null` empties
 * one, which a required cell refuses. Only a cell that is not there at all gets
 * its default.
 */
function cellSchema(column: FieldDef, field: z.ZodType): z.ZodType {
  if (!isRequiredField(column)) return field.nullish();
  if (column.default == null) return field;
  // The server knows what belongs there: a new row leaves the cell empty.
  return column.server_default === true ? field.nullish() : field.optional();
}

/** Whether a person fills the field in; anything else comes from the server. */
export function isEditable(def: FieldDef): boolean {
  return def.read_only !== true && def.type !== "computed";
}

/** The metadata with the `names` read-only for this person; a column of a table is `lines.rate`. */
export function withReadOnlyFields(meta: EntityMeta, names: readonly string[]): EntityMeta {
  if (names.length === 0) return meta;
  const readOnly = new Set(names);
  const close = (def: FieldDef, path: string): FieldDef => {
    const columns = def.options?.fields;
    return {
      ...def,
      ...(readOnly.has(path) ? { read_only: true } : {}),
      ...(columns === undefined
        ? {}
        : {
            options: {
              ...def.options,
              fields: columns.map((column) => close(column, `${path}.${column.name}`)),
            },
          }),
    };
  };
  return { ...meta, fields: meta.fields.map((field) => close(field, field.name)) };
}

/**
 * What a new document or row starts with in this field, or null. A field with
 * `server_default` stays empty: the server knows better what belongs there.
 */
export function initialValue(def: FieldDef): unknown {
  if (!isEditable(def) || def.server_default === true) return null;
  return def.default ?? null;
}

/** `locked` fields may hold what is refused today: nobody can correct it, and it is not sent. */
export function buildZodSchema(
  meta: EntityMeta,
  text: SchemaMessages = ENGLISH,
  locked: ReadonlySet<string> = new Set(),
): z.ZodObject<Record<string, z.ZodType>> {
  const shape: Record<string, z.ZodType> = {};
  for (const f of meta.fields) {
    if (locked.has(f.name)) {
      shape[f.name] = z.unknown();
      continue;
    }
    const field = buildFieldSchema(f, text);
    if (isRequiredField(f)) {
      shape[f.name] = field;
    } else {
      shape[f.name] = field.nullish();
    }
  }
  return z.object(shape);
}
