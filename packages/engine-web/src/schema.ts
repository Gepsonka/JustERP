import { z } from "zod";
import type { EntityMeta } from "./types.js";

export function buildZodSchema(meta: EntityMeta): z.ZodObject<Record<string, z.ZodTypeAny>> {
  const shape: Record<string, z.ZodTypeAny> = {};
  for (const f of meta.fields) {
    let field: z.ZodTypeAny = z.unknown();
    if (f.type === "text" || f.type === "data" || f.type === "select") field = z.string();
    if (f.type === "check") field = z.boolean();
    if (f.type === "number") field = z.number();
    shape[f.name] = f.required ? field : field.optional();
  }
  return z.object(shape);
}
