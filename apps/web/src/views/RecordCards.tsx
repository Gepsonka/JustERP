import {
  recordTitle,
  stateStyleTone,
  useI18n,
  type Document,
  type EntityMeta,
  type WorkflowDefinition,
} from "@justerp/engine";
import { Checkbox, StatusBadge, formatFieldValue, type StatusTone } from "@justerp/ui";
import type { JSX } from "react";
import { Link } from "react-router-dom";
import { formatCellValue, recordName, toneForStatus, type ColumnSpec } from "./listColumns.js";
import { cardFields } from "./recordCardFields.js";
import { useLinkTitles } from "./useLinkTitles.js";

export interface RecordCardsProps {
  entity: string;
  meta: EntityMeta;
  specs: ColumnSpec[];
  workflow: WorkflowDefinition | null;
  /** Records of the current page with their stable ids. */
  records: { id: string; record: Document }[];
  selected: ReadonlySet<string>;
  onSelect: (id: string, checked: boolean) => void;
  onSelectAll: (checked: boolean) => void;
}

/**
 * Phone layout of a list: one card per record, built from the same columns
 * as the desktop table (title, state, up to four fields), with the same
 * row selection.
 */
export function RecordCards({
  entity,
  meta,
  specs,
  workflow,
  records,
  selected,
  onSelect,
  onSelectAll,
}: RecordCardsProps): JSX.Element {
  const { t, language } = useI18n();
  const { status, details } = cardFields(meta, specs);
  const linkTitle = useLinkTitles(
    details.flatMap(({ field, type, def }) => {
      const target = def?.target ?? def?.options?.target;
      if (type !== "link" || target === undefined) return [];
      const ids = records.map(({ record }) => record[field]);
      return [{ target, ids: ids.filter((id): id is string => typeof id === "string") }];
    }),
  );

  function detailText(spec: ColumnSpec, record: Document): string {
    const value: unknown = record[spec.field];
    if (spec.type === "link" && typeof value === "string") return linkTitle(value) ?? "…";
    if (spec.def === undefined) return formatCellValue(value);
    return formatFieldValue(spec.def, value, {
      locale: language,
      yes: t("ui.value.yes"),
      no: t("ui.value.no"),
      ...(typeof record.currency_code === "string" ? { currency: record.currency_code } : {}),
    });
  }

  function tone(value: string): StatusTone {
    if (status?.field !== "workflow_state" || workflow === null) return toneForStatus(value);
    return stateStyleTone(workflow.states.find((state) => state.name === value)?.style);
  }

  const selectedCount = records.filter(({ id }) => selected.has(id)).length;
  const allSelected = selectedCount === records.length;

  return (
    <div className="mt-3 flex flex-col gap-3">
      <label className="flex min-h-[44px] items-center gap-3 self-start px-4 text-sm">
        <Checkbox
          checked={allSelected ? true : selectedCount > 0 ? "indeterminate" : false}
          onCheckedChange={(checked) => onSelectAll(checked === true)}
        />
        {t("list.select_all")}
      </label>
      <ul className="flex flex-col gap-3" aria-label={`${meta.label} records`}>
        {records.map(({ id, record }) => {
          const name = recordName(record, id);
          const title = recordTitle(meta, record) ?? id;
          const state: unknown = status === undefined ? null : record[status.field];
          return (
            <li
              key={id}
              data-state={selected.has(id) ? "selected" : undefined}
              className="flex rounded-lg border border-border bg-card shadow-sm data-[state=selected]:border-primary data-[state=selected]:bg-primary-soft data-[state=selected]:text-primary-soft-foreground"
            >
              <span className="flex w-11 shrink-0 justify-center pt-4">
                <Checkbox
                  checked={selected.has(id)}
                  onCheckedChange={(checked) => onSelect(id, checked === true)}
                  aria-label={t("list.select_record", { title })}
                />
              </span>
              <Link
                to={`/app/${entity}/${encodeURIComponent(id)}`}
                className="min-w-0 flex-1 rounded-lg py-3 pe-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <span className="flex items-start justify-between gap-2">
                  <span className="min-w-0">
                    <span className="block break-words text-sm font-medium">{title}</span>
                    {name !== title && (
                      <span className="block truncate text-xs text-muted-foreground">{name}</span>
                    )}
                  </span>
                  {typeof state === "string" && state !== "" && (
                    <StatusBadge tone={tone(state)}>{state}</StatusBadge>
                  )}
                </span>
                {details.map((spec) => {
                  const text = detailText(spec, record);
                  if (text === "" || text === "—") return null;
                  return (
                    <span key={spec.field} className="mt-1 flex justify-between gap-4 text-sm">
                      <span className="shrink-0 text-muted-foreground">{spec.label}</span>
                      <span className="min-w-0 truncate text-end tabular-nums">{text}</span>
                    </span>
                  );
                })}
              </Link>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
