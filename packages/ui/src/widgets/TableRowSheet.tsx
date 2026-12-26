import { type FieldDef, type WidgetProps, fieldLabel, useWidget } from "@justerp/engine";
import { Trash2 } from "lucide-react";
import type { ComponentType, JSX } from "react";
import { cn } from "../cn.js";
import { ErrorBoundary } from "../components/error-boundary.js";
import { Button } from "../components/ui/button.js";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "../components/ui/sheet.js";
import { useUiText } from "../text.js";
import { useIsCompact } from "../use-media-query.js";
import { DataWidget } from "./DataWidget.js";
import { ShowFieldLabels } from "./field.js";
import type { LinkWidgetExtra } from "./LinkWidget.js";
import { cardColumns } from "./table-columns.js";
import type { RowViewProps } from "./TableCards.js";
import type { ChildRow } from "./useTableRows.js";

/** Column types whose widget needs more of the document than one cell: edited as text. */
const TEXT_ONLY_TYPES = new Set(["dynamic_link", "attachment", "image"]);

export interface TableRowSheetProps extends RowViewProps {
  def: FieldDef;
  /** The open row; the sheet is closed without one. */
  row: ChildRow | undefined;
  index: number;
  count: number;
  /** Validation messages by column. */
  errors: Record<string, string> | undefined;
  /** Values of the parent document, offered to the column widgets. */
  formValues?: Record<string, unknown>;
  onCell: (column: string, cell: unknown) => void;
  onRemove: () => void;
  onClose: () => void;
  /** Runs when the sheet is gone and the focus needs a place. */
  onClosed: (event: Event) => void;
}

/** All columns of one child row, each with the widget a form would show. */
export function TableRowSheet({
  def,
  row,
  index,
  count,
  errors,
  columns,
  locked,
  locale,
  formValues,
  columnExtras,
  onCell,
  onRemove,
  onClose,
  onClosed,
}: TableRowSheetProps): JSX.Element {
  const { t } = useUiText();
  const compact = useIsCompact();
  // On a phone the most important field comes first, like on the card; next to
  // the grid the order is the grid's.
  const { title, details } = cardColumns(columns);
  const columnOrder = !compact ? columns : title === undefined ? details : [title, ...details];
  return (
    <Sheet
      open={row !== undefined}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <SheetContent
        side={compact ? "bottom" : "right"}
        aria-describedby={undefined}
        onOpenAutoFocus={(event) => {
          // Focusing the first field would open the keyboard over the sheet;
          // only a field that needs correcting is worth that.
          event.preventDefault();
          if (!(event.currentTarget instanceof HTMLElement)) return;
          const invalid = event.currentTarget.querySelector('[aria-invalid="true"]');
          (invalid instanceof HTMLElement ? invalid : event.currentTarget).focus();
        }}
        onCloseAutoFocus={onClosed}
        className={cn(
          "flex flex-col gap-0 p-0",
          compact ? "max-h-[90dvh] rounded-t-lg" : "sm:max-w-md",
        )}
      >
        <SheetHeader className="border-b border-border p-4 text-start">
          <SheetTitle>
            {t("ui.table.row_title", {
              table: fieldLabel(def),
              row: index + 1,
              count,
            })}
          </SheetTitle>
        </SheetHeader>
        <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto overscroll-contain p-4">
          <ShowFieldLabels>
            {columnOrder.map((column) => (
              <RowField
                key={column.name}
                entity={def.target ?? ""}
                column={column}
                value={row?.[column.name] ?? null}
                error={errors?.[column.name]}
                onChange={(cell) => onCell(column.name, cell)}
                readOnly={locked || column.read_only === true}
                formValues={{ ...formValues, ...row }}
                {...(locale === undefined ? {} : { locale })}
                {...columnExtras?.(column)}
              />
            ))}
          </ShowFieldLabels>
        </div>
        <div className="flex gap-2 border-t border-border p-4 pb-[max(1rem,env(safe-area-inset-bottom))]">
          {locked ? null : (
            <Button type="button" variant="outline" onClick={onRemove}>
              <Trash2 className="size-4" aria-hidden="true" />
              {t("ui.table.remove")}
            </Button>
          )}
          <Button type="button" onClick={onClose} className="flex-1">
            {t("ui.table.done")}
          </Button>
        </div>
      </SheetContent>
    </Sheet>
  );
}

type RowFieldProps = Omit<WidgetProps, "def"> &
  LinkWidgetExtra & { entity: string; column: FieldDef };

/** One column in the sheet: the widget a form would show for it. */
function RowField({ entity, column, ...widgetProps }: RowFieldProps): JSX.Element {
  const type = TEXT_ONLY_TYPES.has(column.type) ? "data" : column.type;
  const widget = useWidget(entity, column.name, type) ?? DataWidget;
  return (
    <ErrorBoundary name={`row-field:${column.name}`} resetKeys={[column.name]}>
      <WidgetOutlet {...widgetProps} def={column} widget={widget} />
    </ErrorBoundary>
  );
}

function WidgetOutlet({
  widget: Widget,
  ...props
}: WidgetProps &
  LinkWidgetExtra & { widget: ComponentType<WidgetProps & LinkWidgetExtra> }): JSX.Element {
  return <Widget {...props} />;
}
