import type { RightsCell } from "@justerp/engine";

/** Rights in canonical engine order (matches `RIGHTS` in `erp_core`). */
export const ACCESS_RIGHTS = [
  "read",
  "write",
  "create",
  "delete",
  "submit",
  "cancel",
  "amend",
  "email",
  "report",
  "import",
  "export",
  "print",
  "share",
  "set_user_permissions",
] as const;

export type AccessRight = (typeof ACCESS_RIGHTS)[number];

/** Stable key for one role x level x owner cell. */
export function cellKey(role: string, permlevel: number, ifOwner: boolean): string {
  return `${role}@${permlevel}${ifOwner ? ":owner" : ""}`;
}

export function cellKeyOf(cell: { role: string; permlevel: number; if_owner: boolean }): string {
  return cellKey(cell.role, cell.permlevel, cell.if_owner);
}

/** Rights the draft flips relative to the module default. */
export function diffFromModule(
  module: Record<string, boolean> | null,
  draft: Record<string, boolean>,
): string[] {
  const base = module ?? Object.fromEntries(ACCESS_RIGHTS.map((right) => [right, false]));
  return ACCESS_RIGHTS.filter((right) => Boolean(draft[right]) !== Boolean(base[right]));
}

/** True when the draft equals the module grant (saving resets the cell). */
export function matchesModule(
  module: Record<string, boolean> | null,
  draft: Record<string, boolean>,
): boolean {
  return diffFromModule(module, draft).length === 0;
}

/** Rights the draft requests above the module ceiling (tighten-only, §8). */
export function aboveCeiling(
  module: Record<string, boolean> | null,
  draft: Record<string, boolean>,
): string[] {
  const base = module ?? {};
  return ACCESS_RIGHTS.filter((right) => Boolean(draft[right]) && !Boolean(base[right]));
}

/** One-line explanation when the ceiling forbids a change. */
export function ceilingMessage(rights: string[]): string {
  if (rights.length === 0) return "";
  const names = [...rights].sort().join(", ");
  return (
    `The module never granted ${names}: customizations may tighten rights, ` +
    `never loosen them (§8). Remove ${rights.length === 1 ? "it" : "them"} to save.`
  );
}

/** True when the stored cell carries a tenant override. */
export function isOverride(cell: RightsCell): boolean {
  return cell.tenant !== null;
}

/** Cells grouped by permlevel (0–9) for the level-grouped matrix. */
export function groupByLevel(cells: RightsCell[]): Map<number, RightsCell[]> {
  const groups = new Map<number, RightsCell[]>();
  for (const cell of [...cells].sort((a, b) =>
    a.role.localeCompare(b.role) === 0
      ? Number(a.if_owner) - Number(b.if_owner)
      : a.role.localeCompare(b.role),
  )) {
    const group = groups.get(cell.permlevel) ?? [];
    group.push(cell);
    groups.set(cell.permlevel, group);
  }
  return new Map([...groups.entries()].sort(([a], [b]) => a - b));
}

export interface PendingChange {
  role: string;
  permlevel: number;
  ifOwner: boolean;
  changed: string[];
  resets: boolean;
}

/** Pending drafts as a review list: what flips, and what resets. */
export function previewChanges(
  cells: RightsCell[],
  drafts: Map<string, Record<string, boolean>>,
): PendingChange[] {
  const byKey = new Map(cells.map((cell) => [cellKeyOf(cell), cell]));
  const changes: PendingChange[] = [];
  for (const [key, draft] of drafts) {
    const cell = byKey.get(key);
    if (cell === undefined) continue;
    const changed = diffFromModule(cell.effective, draft);
    if (changed.length === 0) continue;
    changes.push({
      role: cell.role,
      permlevel: cell.permlevel,
      ifOwner: cell.if_owner,
      changed,
      resets: matchesModule(cell.module, draft),
    });
  }
  return changes.sort((a, b) =>
    a.role.localeCompare(b.role) === 0 ? a.permlevel - b.permlevel : a.role.localeCompare(b.role),
  );
}
