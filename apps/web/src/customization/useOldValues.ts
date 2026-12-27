import type { CustomFieldValues } from "@justerp/engine";
import { useEffect, useState } from "react";
import { useCustomFields, useCustomFieldValues } from "../engine/customFields.js";

/** How long the name must stand still before its values are counted. */
const TYPING_PAUSE_MS = 400;

/** `value` once it has not changed for {@link TYPING_PAUSE_MS}, null until then. */
function useSettled(value: string | null): string | null {
  const [settled, setSettled] = useState<string | null>(null);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), TYPING_PAUSE_MS);
    return () => clearTimeout(timer);
  }, [value]);
  return settled === value ? settled : null;
}

/** What a new custom field finds in the records under its name. */
export interface OldValues extends CustomFieldValues {
  name: string;
}

/**
 * The values a new field `name` would find, or null: there are none, they are
 * not counted yet, or the field exists. `name` is null while it is not valid.
 */
export function useOldValues(entity: string, name: string | null): OldValues | null {
  const settled = useSettled(name);
  const fields = useCustomFields(entity).data ?? [];
  const exists = fields.some((field) => field.name === settled);
  const { data } = useCustomFieldValues(entity, exists ? null : settled);
  if (settled === null || exists || data === undefined || data.records === 0) return null;
  return { ...data, name: settled };
}

/** Whether a new field of `type` brings them back. */
export function comeBack(old: OldValues, type: string): boolean {
  return !old.clearing && old.deleted_type === type;
}
