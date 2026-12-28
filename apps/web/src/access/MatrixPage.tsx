import { ApiError, formatList, useI18n, type RightsCell } from "@justerp/engine";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Checkbox,
  Label,
} from "@justerp/ui";
import { RotateCcw, Save } from "lucide-react";
import { useMemo, useRef, useState, type JSX, type KeyboardEvent } from "react";
import { useNavigation } from "../engine/navigation.js";
import {
  ACCESS_RIGHTS,
  aboveCeiling,
  ceilingMessage,
  cellKey,
  cellKeyOf,
  groupByLevel,
  isOverride,
  previewChanges,
} from "./matrix.js";
import { useResetMatrixCell, useRightsMatrix, useSaveMatrixCell } from "./useAccess.js";

/** Entities behind `/app/{entity}` entries (readable, so matrix-editable). */
function useMatrixEntities(): string[] {
  const navigation = useNavigation();
  const entities = (navigation.data?.entries ?? [])
    .map((entry) => /^\/app\/([^/]+)$/.exec(entry.path)?.[1])
    .filter((entity): entity is string => entity !== undefined);
  return [...new Set(entities)].sort();
}

/**
 * One matrix row: role (plus owner badge) against the 12 rights.
 * Checkboxes edit a local draft — nothing saves until the row's Save
 * button runs, so the preview section always shows what changes first.
 */
function MatrixRow({
  cell,
  draft,
  onToggle,
  onSave,
  onReset,
  saving,
  resetting,
}: {
  cell: RightsCell;
  draft: Record<string, boolean> | undefined;
  onToggle: (right: string) => void;
  onSave: () => void;
  onReset: () => void;
  saving: boolean;
  resetting: boolean;
}): JSX.Element {
  const { t, roleLabel } = useI18n();
  const values = draft ?? cell.effective;
  const blocked = aboveCeiling(cell.module, values);
  const dirty = draft !== undefined;
  const override = isOverride(cell);
  const rightId = (right: string) => `matrix-${cell.role}-${cell.permlevel}-${right}`;

  return (
    <tr className={dirty ? "bg-accent/40" : undefined}>
      <th scope="row" className="sticky start-0 min-w-36 bg-card px-2 py-1 text-start align-middle">
        <span className="block max-w-36 truncate text-sm font-medium" title={roleLabel(cell.role)}>
          {roleLabel(cell.role)}
        </span>
        <span className="flex flex-wrap gap-1 pt-0.5">
          {cell.if_owner && <Badge variant="outline">{t("access.matrix.if_owner")}</Badge>}
          {override && !dirty && <Badge variant="secondary">{t("access.matrix.override")}</Badge>}
          {dirty && <Badge variant="default">{t("access.matrix.edited")}</Badge>}
        </span>
      </th>
      {ACCESS_RIGHTS.map((right) => {
        const moduleValue = cell.module === null ? false : Boolean(cell.module[right]);
        const effectiveValue = Boolean(cell.effective[right]);
        const moduleText = moduleValue ? t("access.matrix.granted") : t("access.matrix.denied");
        const effectiveText = effectiveValue
          ? t("access.matrix.granted")
          : t("access.matrix.denied");
        return (
          <td key={right} className="px-1 py-1 text-center">
            <Checkbox
              id={rightId(right)}
              checked={Boolean(values[right])}
              disabled={saving || resetting}
              onCheckedChange={() => onToggle(right)}
              data-matrix-cell={cellKeyOf(cell)}
              data-matrix-right={right}
              aria-label={t("access.matrix.cell_label", {
                role: cell.role,
                level: cell.permlevel,
                ifOwner: cell.if_owner,
                right,
              })}
              title={t("access.matrix.cell_title", {
                module: moduleText,
                effective: effectiveText,
              })}
              className={
                draft !== undefined && Boolean(draft[right]) !== effectiveValue
                  ? "ring-2 ring-primary ring-offset-1"
                  : undefined
              }
            />
          </td>
        );
      })}
      <td className="px-2 py-1">
        <span className="flex items-center gap-1">
          <Button
            type="button"
            variant={dirty ? "default" : "ghost"}
            size="sm"
            disabled={!dirty || saving || resetting || blocked.length > 0}
            onClick={onSave}
            aria-label={t("access.matrix.save_label", {
              role: cell.role,
              level: cell.permlevel,
              ifOwner: cell.if_owner,
            })}
            title={
              blocked.length > 0
                ? ceilingMessage(blocked)
                : dirty
                  ? t("access.matrix.save_title_dirty")
                  : t("access.matrix.save_title_clean")
            }
          >
            <Save className="size-4" aria-hidden="true" />
            {t("access.matrix.save")}
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            disabled={(!dirty && !override) || saving || resetting}
            onClick={onReset}
            aria-label={t("access.matrix.reset_label", {
              role: cell.role,
              level: cell.permlevel,
              ifOwner: cell.if_owner,
            })}
            title={
              override
                ? t("access.matrix.reset_title_override")
                : t("access.matrix.reset_title_draft")
            }
          >
            <RotateCcw className="size-4" aria-hidden="true" />
          </Button>
        </span>
        {blocked.length > 0 && dirty && (
          <p role="alert" className="mt-1 max-w-48 text-xs text-destructive">
            {ceilingMessage(blocked)}
          </p>
        )}
      </td>
    </tr>
  );
}

/**
 * Role Permission Manager (issue #92, slice 2): pick an entity, see every
 * role x right x level cell with the module default beside the tenant
 * override, edit rights as drafts, preview everything, then save per row
 * through the §8 ceiling (tighten-only). Arrow keys move between cells;
 * Space toggles.
 */
export function MatrixPage(): JSX.Element {
  const { t, language, roleLabel } = useI18n();
  const entities = useMatrixEntities();
  const [entity, setEntity] = useState("");
  const active = entity !== "" ? entity : (entities[0] ?? "");
  const matrixQuery = useRightsMatrix(active);
  const saveCell = useSaveMatrixCell(active);
  const resetCell = useResetMatrixCell(active);
  const [drafts, setDrafts] = useState<Map<string, Record<string, boolean>>>(new Map());
  const tableRef = useRef<HTMLDivElement>(null);

  const groups = useMemo<Map<number, RightsCell[]>>(
    () =>
      matrixQuery.data ? groupByLevel(matrixQuery.data.cells) : new Map<number, RightsCell[]>(),
    [matrixQuery.data],
  );
  const pending = useMemo(
    () => (matrixQuery.data ? previewChanges(matrixQuery.data.cells, drafts) : []),
    [matrixQuery.data, drafts],
  );

  function toggle(cell: RightsCell, right: string): void {
    setDrafts((current) => {
      const next = new Map(current);
      const key = cellKeyOf(cell);
      const base = next.get(key) ?? { ...cell.effective };
      const flipped = { ...base, [right]: !base[right] };
      const same = ACCESS_RIGHTS.every(
        (name) => Boolean(flipped[name]) === Boolean(cell.effective[name]),
      );
      if (same) next.delete(key);
      else next.set(key, flipped);
      return next;
    });
  }

  async function onSave(cell: RightsCell): Promise<void> {
    const draft = drafts.get(cellKeyOf(cell));
    if (draft === undefined) return;
    await saveCell.mutateAsync({
      role: cell.role,
      permlevel: cell.permlevel,
      if_owner: cell.if_owner,
      rights: Object.fromEntries(ACCESS_RIGHTS.map((right) => [right, Boolean(draft[right])])),
    });
    setDrafts((current) => {
      const next = new Map(current);
      next.delete(cellKeyOf(cell));
      return next;
    });
  }

  async function onReset(cell: RightsCell): Promise<void> {
    const key = cellKeyOf(cell);
    if (drafts.has(key) && !isOverride(cell)) {
      setDrafts((current) => {
        const next = new Map(current);
        next.delete(key);
        return next;
      });
      return;
    }
    await resetCell.mutateAsync({
      role: cell.role,
      permlevel: cell.permlevel,
      if_owner: cell.if_owner,
    });
    setDrafts((current) => {
      const next = new Map(current);
      next.delete(key);
      return next;
    });
  }

  /** Arrow-key travel between cell checkboxes (grid semantics). */
  function onTableKeyDown(event: KeyboardEvent<HTMLDivElement>): void {
    const target = event.target as HTMLElement | null;
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- jsdom and older browsers can lack this API although lib.dom types it as always present
    const box = target?.closest?.("[data-matrix-cell]");
    if (box === null || box === undefined) return;
    const key = box.getAttribute("data-matrix-cell") ?? "";
    const boxes = [...(tableRef.current?.querySelectorAll("[data-matrix-cell]") ?? [])];
    const here = boxes.indexOf(box);
    if (here < 0) return;
    // Row order: first-seen cell key per checkbox, in DOM order.
    const order: string[] = [];
    const positions = new Map<string, number[]>();
    boxes.forEach((node, index) => {
      const cellKey = node.getAttribute("data-matrix-cell") ?? "";
      if (!positions.has(cellKey)) {
        order.push(cellKey);
        positions.set(cellKey, []);
      }
      positions.get(cellKey)?.push(index);
    });
    const column = (positions.get(key) ?? []).indexOf(here);
    let next = -1;
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      const row = positions.get(key) ?? [];
      next = row[column + (event.key === "ArrowRight" ? 1 : -1)] ?? -1;
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const rowIndex = order.indexOf(key);
      const row = order[rowIndex + (event.key === "ArrowDown" ? 1 : -1)];
      const slots = row === undefined ? [] : (positions.get(row) ?? []);
      next = slots[Math.min(column, slots.length - 1)] ?? -1;
    } else {
      return;
    }
    const candidate = boxes[next];
    if (candidate === undefined) return;
    event.preventDefault();
    (candidate as HTMLElement).focus();
  }

  return (
    <div className="flex flex-col gap-4">
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-end justify-between gap-3 space-y-0">
          <div>
            <CardTitle>{t("access.matrix.title")}</CardTitle>
            <CardDescription>{t("access.matrix.description")}</CardDescription>
          </div>
          <div className="flex min-h-[44px] min-w-0 max-w-full items-center gap-2">
            <Label htmlFor="matrix-entity">{t("access.matrix.entity_label")}</Label>
            <select
              id="matrix-entity"
              className="h-11 min-w-44 max-md:min-w-0 max-md:flex-1 rounded-md border border-input bg-background px-3 text-sm"
              value={active}
              onChange={(event) => {
                setEntity(event.target.value);
                setDrafts(new Map());
              }}
            >
              {entities.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          </div>
        </CardHeader>
        <CardContent ref={tableRef} onKeyDown={onTableKeyDown} className="flex flex-col gap-4">
          {matrixQuery.isPending && (
            <p role="status" className="text-sm text-muted-foreground">
              {t("access.matrix.loading")}
            </p>
          )}
          {matrixQuery.isError && (
            <p role="alert" className="text-sm text-destructive">
              {matrixQuery.error instanceof ApiError && matrixQuery.error.isForbidden()
                ? t("access.matrix.load_forbidden")
                : t("access.matrix.load_failed")}{" "}
              <Button variant="outline" size="sm" onClick={() => void matrixQuery.refetch()}>
                {t("access.common.retry")}
              </Button>
            </p>
          )}
          {matrixQuery.data?.cells.length === 0 && (
            <p className="text-sm text-muted-foreground">
              {t("access.matrix.empty", { entity: active })}
            </p>
          )}
          {[...groups.entries()].map(([level, cells]) => (
            <section key={level} aria-label={t("access.matrix.level_section", { level })}>
              <h2 className="mb-1 text-sm font-semibold">
                {t("access.matrix.level_heading", { level })}
              </h2>
              <div className="overflow-x-auto rounded-md border">
                <table
                  className="w-full min-w-max border-collapse"
                  aria-label={t("access.matrix.rights_table", { level })}
                >
                  <thead>
                    <tr>
                      <th
                        scope="col"
                        className="sticky start-0 min-w-36 bg-card px-2 py-1 text-start text-xs font-medium text-muted-foreground"
                      >
                        {t("access.matrix.col_role")}
                      </th>
                      {ACCESS_RIGHTS.map((right) => (
                        <th
                          key={right}
                          scope="col"
                          className="min-w-11 px-1 py-1 text-center text-xs font-medium text-muted-foreground"
                          title={right}
                        >
                          {right.slice(0, 4)}
                        </th>
                      ))}
                      <th
                        scope="col"
                        className="px-2 py-1 text-start text-xs font-medium text-muted-foreground"
                      >
                        {t("access.matrix.col_save")}
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {cells.map((cell) => (
                      <MatrixRow
                        key={cellKeyOf(cell)}
                        cell={cell}
                        draft={drafts.get(cellKeyOf(cell))}
                        onToggle={(right) => toggle(cell, right)}
                        onSave={() => void onSave(cell)}
                        onReset={() => void onReset(cell)}
                        saving={saveCell.isPending}
                        resetting={resetCell.isPending}
                      />
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          ))}
        </CardContent>
      </Card>

      <Card aria-live="polite">
        <CardHeader>
          <CardTitle>{t("access.matrix.preview_title", { count: pending.length })}</CardTitle>
          <CardDescription>{t("access.matrix.preview_description")}</CardDescription>
        </CardHeader>
        <CardContent>
          {pending.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("access.matrix.preview_empty")}</p>
          ) : (
            <ul className="flex flex-col gap-1.5" aria-label={t("access.matrix.pending_label")}>
              {pending.map((change) => (
                <li
                  key={cellKey(change.role, change.permlevel, change.ifOwner)}
                  className="flex min-h-[44px] flex-wrap items-center gap-2 rounded-md border px-3 py-1 text-sm"
                >
                  <span className="font-medium">{roleLabel(change.role)}</span>
                  <span className="text-muted-foreground">
                    {t("access.matrix.preview_level", {
                      level: change.permlevel,
                      ifOwner: change.ifOwner,
                    })}
                  </span>
                  <span className="min-w-0 flex-1 text-muted-foreground">
                    {formatList(change.changed, language)}
                  </span>
                  {change.resets && (
                    <Badge variant="secondary">{t("access.matrix.resets_badge")}</Badge>
                  )}
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
