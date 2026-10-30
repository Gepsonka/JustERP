import { z } from "zod";
import type { EntityMeta } from "./types.js";

/**
 * Runtime Zod schema built from compiled field metadata (`ARCHITECTURE.md`
 * §17.2). Covers every field type in `meta.field`: text-like types are
 * strings, numbers stay numbers, checks are booleans, dates and links travel
 * as ISO/UUID strings, and structural types (`table`, `json`, `computed`,
 * `attachment`, `image`) pass through as unknown so the renderer never
 * blocks a field it cannot validate.
 *
 * Required text-like fields reject the empty string; optional fields accept
 * `null` because widgets report a cleared control as `null`. Read-only and
 * computed fields are optional: the form never submits them, but saved
 * documents carry them back.
 */
export function buildZodSchema(meta: EntityMeta): z.ZodObject<Record<string, z.ZodTypeAny>> {
  const shape: Record<string, z.ZodTypeAny> = {};
  for (const f of meta.fields) {
    const required = f.required === true && f.read_only !== true && f.type !== "computed";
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
        field = required ? z.number({ error: message }) : z.number();
        break;
      case "check":
        field = required ? z.boolean({ error: message }) : z.boolean();
        break;
      case "multi_select":
        field = required ? z.array(z.string(), { error: message }) : z.array(z.string());
        break;
      case "table":
        field = z.array(z.unknown());
        break;
      case "attachment":
      case "image":
        field = z.array(z.unknown());
        break;
      case "json":
      case "computed":
        field = z.unknown();
        break;
      default:
        field = required ? z.string({ error: message }).min(1, message) : z.string();
        break;
    }
    if (required) {
      shape[f.name] = field;
    } else {
      shape[f.name] = field.nullish();
    }
  }
  return z.object(shape);
}
