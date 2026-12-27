import {
  formatList,
  useI18n,
  type Document,
  type FieldDef,
  type ServiceAccountLimit,
  type ServiceAccountRecordType,
  type ServiceAccountScope,
} from "@justerp/engine";
import { Badge, Label } from "@justerp/ui";
import { X } from "lucide-react";
import { useMemo, type JSX } from "react";
import { useTitledRecords } from "../views/useTitledRecords.js";
import { RecordPicker } from "./RecordPicker.js";

export const SELECT_CLASS = "h-11 rounded-md border border-input bg-background px-3 text-sm";

/** Records a summary names before it only counts. */
const NAMED_RECORDS = 3;

/** The options of a select of record types, under a heading for each module. */
export function RecordTypeOptions({ types }: { types: ServiceAccountRecordType[] }): JSX.Element {
  const modules = new Map<string, ServiceAccountRecordType[]>();
  for (const type of types) {
    modules.set(type.module_label, [...(modules.get(type.module_label) ?? []), type]);
  }
  return (
    <>
      {[...modules].map(([module, ofModule]) => (
        <optgroup key={module} label={module}>
          {ofModule.map((type) => (
            <option key={type.entity} value={type.entity}>
              {type.label}
            </option>
          ))}
        </optgroup>
      ))}
    </>
  );
}

/** `values` with `value` added or taken away. */
export function toggled<Value>(values: Value[], value: Value): Value[] {
  return values.includes(value) ? values.filter((item) => item !== value) : [...values, value];
}

/** The titles of the picked records, by id; the text says so where there is none to show. */
function useLimitTitles(limits: ServiceAccountLimit[]): Map<string, string> {
  // A limit reads like a link to its record, so the loading of a list serves here too.
  const [fields, links] = useMemo<[FieldDef[], Document[]]>(
    () => [
      limits.map(({ entity }) => ({ name: entity, type: "link", target: entity })),
      limits.flatMap(({ entity, values }) => values.map((id) => ({ id, [entity]: id }))),
    ],
    [limits],
  );
  const titled = useTitledRecords(fields, links);
  return new Map(
    limits
      .flatMap(({ entity, values }) => values.map(() => entity))
      .map((entity, index) => [String(links[index]?.id), String(titled[index]?.[entity])]),
  );
}

/** One line per limit, with the records it keeps the account to. */
export function LimitsSummary({
  limits,
  labelOf,
}: {
  limits: ServiceAccountLimit[];
  labelOf: (entity: string) => string;
}): JSX.Element {
  const { t, language } = useI18n();
  const titles = useLimitTitles(limits);

  function names(values: string[]): string {
    const named = values.slice(0, NAMED_RECORDS).map((value) => titles.get(value) ?? "");
    const rest = values.length - named.length;
    if (rest > 0) named.push(t("access.service_accounts.limited_more", { count: rest }));
    return formatList(named, language);
  }

  return (
    <ul className="text-sm text-muted-foreground">
      {limits.map((limit) => (
        <li key={limit.entity} className="break-words">
          {t("access.service_accounts.limited_to", {
            type: labelOf(limit.entity),
            names: names(limit.values),
          })}
        </li>
      ))}
    </ul>
  );
}

/** What is chosen or typed for a limit, and is no limit yet. */
export interface LimitDraft {
  entity: string;
  search: string;
}

export const NO_DRAFT: LimitDraft = { entity: "", search: "" };

/** Whether the draft says more than `limits` do: saving would drop it. */
export function isUnfinished(draft: LimitDraft, limits: ServiceAccountLimit[]): boolean {
  if (draft.entity === "") return false;
  return draft.search.trim() !== "" || !limits.some((limit) => limit.entity === draft.entity);
}

/** The limits of an account, and which of its record types they leave open. */
export function LimitsEditor({
  limits,
  scopes,
  recordTypes,
  onChange,
  draft,
  onDraft,
  refused,
}: {
  limits: ServiceAccountLimit[];
  scopes: ServiceAccountScope[];
  recordTypes: ServiceAccountRecordType[];
  onChange: (limits: ServiceAccountLimit[]) => void;
  draft: LimitDraft;
  onDraft: (draft: LimitDraft) => void;
  /** Whether saving was refused, so that an unfinished draft says why. */
  refused: boolean;
}): JSX.Element {
  const { t, language } = useI18n();
  const { entity } = draft;
  const titles = useLimitTitles(limits);
  const labelOf = new Map(recordTypes.map((type) => [type.entity, type.label]));

  function setValues(target: string, values: string[]): void {
    const others = limits.filter((limit) => limit.entity !== target);
    onChange(values.length === 0 ? others : [...others, { entity: target, values }]);
  }
  function valuesOf(target: string): string[] {
    return limits.find((limit) => limit.entity === target)?.values ?? [];
  }
  /** The chosen record types that have no link to the limited one. */
  function leftOpenBy(target: string): string[] {
    return recordTypes
      .filter(
        (type) =>
          type.entity !== target &&
          !type.links.includes(target) &&
          scopes.some((scope) => scope.entity === type.entity),
      )
      .map((type) => type.label);
  }

  // The list has only what the caller may give, so nothing is known of the links of these.
  const unknown = scopes.map((scope) => scope.entity).filter((scope) => !labelOf.has(scope));

  function problem(): string | undefined {
    if (!refused || !isUnfinished(draft, limits)) return undefined;
    return draft.search.trim() === ""
      ? t("access.service_accounts.limit_without_record", {
          type: labelOf.get(entity) ?? entity,
          none: t("access.service_accounts.limit_none"),
        })
      : t("access.service_accounts.limit_not_picked");
  }

  return (
    <fieldset className="flex min-w-0 flex-col gap-3">
      <legend className="text-sm font-medium">{t("access.service_accounts.limits")}</legend>
      <p className="text-xs text-muted-foreground">{t("access.service_accounts.limits_hint")}</p>
      {limits.map((limit) => {
        const label = labelOf.get(limit.entity) ?? limit.entity;
        const open = leftOpenBy(limit.entity);
        return (
          <div key={limit.entity} className="flex flex-col gap-1.5 text-sm">
            <div className="flex flex-wrap items-center gap-1.5">
              <span>{label}:</span>
              {limit.values.map((value) => {
                const title = titles.get(value) ?? "";
                return (
                  <Badge key={value} variant="secondary" className="gap-1">
                    {title}
                    <button
                      type="button"
                      className="relative after:absolute after:-inset-2"
                      aria-label={t("access.service_accounts.remove_limit", { name: title })}
                      onClick={() => setValues(limit.entity, toggled(limit.values, value))}
                    >
                      <X className="size-3" aria-hidden="true" />
                    </button>
                  </Badge>
                );
              })}
            </div>
            {open.length > 0 && (
              <p role="status" className="text-xs">
                {t("access.service_accounts.limit_open", {
                  type: label,
                  types: formatList(open, language),
                })}
              </p>
            )}
          </div>
        );
      })}
      {limits.length > 0 && unknown.length > 0 && (
        <p role="status" className="break-words text-xs">
          {t("access.service_accounts.limit_unknown", {
            types: formatList(unknown, language),
            count: unknown.length,
          })}
        </p>
      )}
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="limit-entity">{t("access.service_accounts.limit_entity")}</Label>
        <select
          id="limit-entity"
          className={SELECT_CLASS}
          value={entity}
          onChange={(event) => onDraft({ entity: event.target.value, search: "" })}
        >
          <option value="">{t("access.service_accounts.limit_none")}</option>
          <RecordTypeOptions types={recordTypes} />
        </select>
      </div>
      {entity !== "" && (
        <RecordPicker
          key={entity}
          id="limit-value"
          entity={entity}
          value={null}
          onPick={(id) => setValues(entity, [...new Set([...valuesOf(entity), id])])}
          onSearchText={(search) => onDraft({ entity, search })}
          problem={problem()}
        />
      )}
    </fieldset>
  );
}
