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
    let field: z.ZodTypeAny;
    switch (f.type) {
      case "int":
        field = z.number().int();
        break;
      case "decimal":
      case "currency":
      case "percent":
      case "quantity":
        field = z.number();
        break;
      case "check":
        field = z.boolean();
        break;
      case "multi_select":
        field = z.array(z.string());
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
        field = z.string();
        break;
    }
    if (f.required === true && f.read_only !== true && f.type !== "computed") {
      if (f.type === "data" || f.type === "text" || f.type === "select") {
        field = (field as z.ZodString).min(1, `${f.label ?? f.name} is required`);
      }
    } else {
      field = field.nullish();
    }
    shape[f.name] = field;
  }
  return z.object(shape);
}
