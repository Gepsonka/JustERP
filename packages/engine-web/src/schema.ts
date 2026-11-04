import { z } from "zod";
import type { EntityMeta } from "./types.js";
import { decimalFromNumber, decimalToString, parseDecimal } from "./expressions/decimal.js";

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
 * Required text-like fields reject the empty string; optional fields accept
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
function decimalField(required: boolean, message: string): z.ZodTypeAny {
  const stringPart = required
    ? z
        .string({ error: message })
        .trim()
        .min(1, message)
        .refine((value) => isDecimalText(value), {
          message: "Enter a valid number",
        })
    : z
        .string({ error: message })
        .trim()
        .refine((value) => isDecimalText(value), {
          message: "Enter a valid number",
        });
  const numberPart = z
    .number()
    .refine((value) => Number.isFinite(value), { message: "Enter a valid number" })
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

function buildFieldSchema(f: EntityMeta["fields"][number]): z.ZodTypeAny {
  const required = isRequiredField(f);
  // `{ error }` makes null/undefined (untouched widgets report cleared as
  // null) fail with "… is required" instead of a type error.
  const message = `${f.label ?? f.name} is required`;
  let field: z.ZodTypeAny;
  switch (f.type) {
    case "int":
      field = required ? z.number({ error: message }).int() : z.number().int();
      break;
    case "decimal":
    case "currency":
    case "percent":
    case "quantity":
      field = decimalField(required, message);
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
      const rowShape: Record<string, z.ZodTypeAny> = {};
      for (const column of columns) {
        const columnField = buildFieldSchema(column);
        rowShape[column.name] = isRequiredField(column) ? columnField : columnField.nullish();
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
      field = required ? z.string({ error: message }).min(1, message) : z.string();
      break;
  }
  return field;
}

export function buildZodSchema(meta: EntityMeta): z.ZodObject<Record<string, z.ZodTypeAny>> {
  const shape: Record<string, z.ZodTypeAny> = {};
  for (const f of meta.fields) {
    const field = buildFieldSchema(f);
    if (isRequiredField(f)) {
      shape[f.name] = field;
    } else {
      shape[f.name] = field.nullish();
    }
  }
  return z.object(shape);
}
