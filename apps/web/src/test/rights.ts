/**
 * What the server says about somebody's rights, for tests (issue #538). Every
 * stub of such an answer comes from here: the first ones left the fields out,
 * and hid that a form took unsaved text for saved.
 */
import type { DocumentRights, EntityMeta } from "@justerp/engine";

/**
 * Why somebody may not change a record. Without a role or a share that allows
 * it, every field is above their level, and the server lists them all. A
 * record rule says nothing about fields.
 */
export type NoWrite = "rule" | "share" | "role";

type Fields = Pick<EntityMeta, "fields">;

/** The fields that only the lack of a right closes, as the server lists them. */
export function allFields(meta: Fields): string[] {
  return meta.fields
    .filter((field) => field.read_only !== true && field.type !== "computed")
    .map((field) => field.name);
}

/** The answer of `/resource/{entity}/{id}/rights`. */
export function recordRights(meta: Fields, no: NoWrite | null = null): DocumentRights {
  const isListed = no === "share" || no === "role";
  return { write: no === null, read_only_fields: isListed ? allFields(meta) : [] };
}
