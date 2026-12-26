import { useI18n } from "@justerp/engine";
import { Button, Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@justerp/ui";
import type { SortingState } from "@tanstack/react-table";
import { ArrowDown, ArrowUp } from "lucide-react";
import type { JSX } from "react";
import type { ColumnSpec } from "./listColumns.js";

const DEFAULT_ORDER = "__default";

export interface ListSortControlProps {
  specs: ColumnSpec[];
  sorting: SortingState;
  onSortingChange: (sorting: SortingState) => void;
}

/** Sorting for the card layout, which has no column headers to tap. */
export function ListSortControl({
  specs,
  sorting,
  onSortingChange,
}: ListSortControlProps): JSX.Element {
  const { t } = useI18n();
  const [current] = sorting;
  return (
    <div className="flex min-w-0 flex-1 gap-2">
      <Select
        value={current?.id ?? DEFAULT_ORDER}
        onValueChange={(id) =>
          onSortingChange(id === DEFAULT_ORDER ? [] : [{ id, desc: current?.desc ?? false }])
        }
      >
        <SelectTrigger aria-label={t("list.sort_by")} className="min-w-0">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={DEFAULT_ORDER}>{t("list.sort_default")}</SelectItem>
          {specs
            .filter((spec) => spec.sortable)
            .map((spec) => (
              <SelectItem key={spec.field} value={spec.field}>
                {spec.label}
              </SelectItem>
            ))}
        </SelectContent>
      </Select>
      {current === undefined ? null : (
        <Button
          type="button"
          variant="outline"
          size="icon"
          aria-label={t(current.desc ? "list.sort_descending" : "list.sort_ascending")}
          onClick={() => onSortingChange([{ id: current.id, desc: !current.desc }])}
          className="shrink-0"
        >
          {current.desc ? <ArrowDown aria-hidden="true" /> : <ArrowUp aria-hidden="true" />}
        </Button>
      )}
    </div>
  );
}
