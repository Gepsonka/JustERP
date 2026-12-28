import { type WidgetProps, fieldLabel, needsValue } from "@justerp/engine";
import type { JSX } from "react";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "../components/ui/select.js";
import { useUiText } from "../text.js";
import { FieldShell, errorClass, isLocked, isReadOnly } from "./field.js";
import { type LinkOption, LinkCombobox, useLinkError } from "./LinkWidget.js";
import { PendingLinksScope, usePendingLink, usePendingLinks } from "./PendingLinksScope.js";

/** One selectable target entity of a `dynamic_link` field. */
export interface DynamicLinkTarget {
  key: string;
  label: string;
}

/**
 * Value of a `dynamic_link` field widget: the linked document id together
 * with the sibling entity-key column. The renderer splits this into the
 * UUID column and the sibling column on write (see `ARCHITECTURE.md` §7.2).
 */
export interface DynamicLinkValue {
  target: string;
  id: string;
}

/** Extra props the renderer may pass; all optional so registry use still works. */
export interface DynamicLinkWidgetExtra {
  /** Entities offered by the switcher. Defaults to `options.targets`. */
  targets?: DynamicLinkTarget[];
  /** Search within one entity. Defaults to filtering `initialOptionsByTarget`. */
  onSearchTarget?: (target: string, query: string, signal: AbortSignal) => Promise<LinkOption[]>;
  /** Resolve the display title of a stored id within its entity. */
  loadLabelTarget?: (target: string, id: string, signal: AbortSignal) => Promise<string | null>;
  /** Options shown before the user types, keyed by entity. */
  initialOptionsByTarget?: Record<string, LinkOption[]>;
  /** Debounce for search requests (ms). Defaults to 250. */
  searchDelay?: number;
}

function asValue(value: unknown): DynamicLinkValue | null {
  if (typeof value !== "object" || value === null) return null;
  const record = value as Record<string, unknown>;
  if (typeof record.target !== "string" || typeof record.id !== "string") return null;
  return { target: record.target, id: record.id };
}

function targetList(def: WidgetProps["def"], extra: DynamicLinkWidgetExtra): DynamicLinkTarget[] {
  if (extra.targets !== undefined) return extra.targets;
  const raw = def.options?.targets;
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item): item is string => typeof item === "string")
    .map((key) => ({ key, label: key }));
}

/**
 * Combobox with entity switcher for `dynamic_link` fields: a select picks the
 * target entity, then the async combobox searches within it. Switching entity
 * clears the selected document, since ids are only unique per entity.
 */
export function DynamicLinkWidget(props: WidgetProps & DynamicLinkWidgetExtra): JSX.Element {
  return (
    <PendingLinksScope>
      <DynamicLinkField {...props} />
    </PendingLinksScope>
  );
}

function DynamicLinkField(props: WidgetProps & DynamicLinkWidgetExtra): JSX.Element {
  const { def, value, onChange } = props;
  const { t } = useUiText();
  const links = usePendingLinks();
  const { place } = usePendingLink(def.name);
  const error = useLinkError(def.name, props.error);
  const locked = isLocked(def, props);
  const readOnly = isReadOnly(def, props);
  const current = asValue(value);
  const targets = targetList(def, props);
  const selectedTarget =
    current?.target !== undefined && current.target !== ""
      ? current.target
      : (targets[0]?.key ?? "");
  const optionsByTarget = props.initialOptionsByTarget ?? {};

  const searchWithin = (query: string, signal: AbortSignal): Promise<LinkOption[]> => {
    if (props.onSearchTarget === undefined || selectedTarget === "") return Promise.resolve([]);
    return props.onSearchTarget(selectedTarget, query, signal);
  };

  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <div className="flex w-full flex-col gap-1">
          {readOnly ? (
            <p className="text-sm text-muted-foreground">
              {targets.find((target) => target.key === current?.target)?.label ?? current?.target}
            </p>
          ) : (
            <Select
              value={selectedTarget}
              disabled={locked || targets.length === 0}
              onValueChange={(next) => {
                // Typed for the other entity.
                links.cancel(place);
                onChange(next.length > 0 ? { target: next, id: "" } : null);
              }}
            >
              <SelectTrigger
                aria-label={`Entity for ${fieldLabel(def)}`}
                aria-invalid={error !== undefined}
                aria-describedby={describedBy}
                className={errorClass(error)}
              >
                <SelectValue placeholder="No entities" />
              </SelectTrigger>
              <SelectContent>
                {targets.length === 0 ? (
                  <SelectItem value="__none" disabled>
                    No entities
                  </SelectItem>
                ) : null}
                {targets.map((target) => (
                  <SelectItem key={target.key} value={target.key}>
                    {target.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
          <LinkCombobox
            controlId={controlId}
            describedBy={describedBy}
            fieldName={def.name}
            fieldLabel={fieldLabel(def)}
            required={needsValue(def)}
            locked={locked || selectedTarget === ""}
            readOnly={readOnly}
            disabled={props.disabled}
            error={error}
            placeholder={def.options?.placeholder ?? t("ui.link.search")}
            value={current?.id ?? null}
            onChange={(id) =>
              onChange(
                typeof id === "string" && id.length > 0 ? { target: selectedTarget, id } : null,
              )
            }
            extra={{
              onSearch: props.onSearchTarget === undefined ? undefined : searchWithin,
              loadLabel:
                props.loadLabelTarget === undefined || selectedTarget === ""
                  ? undefined
                  : (id, signal) => {
                      const load = props.loadLabelTarget;
                      if (load === undefined) return Promise.resolve(null);
                      return load(selectedTarget, id, signal);
                    },
              initialOptions: selectedTarget === "" ? [] : (optionsByTarget[selectedTarget] ?? []),
              searchDelay: props.searchDelay,
            }}
          />
        </div>
      )}
    </FieldShell>
  );
}
