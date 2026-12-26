import {
  type FieldDef,
  type WidgetProps,
  decimalEditText,
  decimalStringFromValue,
  fieldLabel,
} from "@justerp/engine";
import { Plus, X } from "lucide-react";
import { type JSX, useCallback, useId, useState } from "react";
import { Button } from "../components/ui/button.js";
import { Checkbox } from "../components/ui/checkbox.js";
import { Input } from "../components/ui/input.js";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "../components/ui/select.js";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table.js";
import { useIsCompact } from "../use-media-query.js";
import { decimalKind } from "./field-display.js";
import { FieldShell, errorClass, isLocked } from "./field.js";
import type { LinkWidgetExtra } from "./LinkWidget.js";
import { NumberNotice } from "./NumberNotice.js";
import { formatNumber, parseTypedDecimal } from "./NumberWidget.js";
import { type RowErrors, TableCards } from "./TableCards.js";
import { TableTotals } from "./TableTotals.js";
import { useDecimalExplanation, useNumberDraft } from "./useNumberDraft.js";

type Row = Record<string, unknown>;

function asRows(value: unknown): Row[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is Row => typeof item === "object" && item !== null);
}

function cellText(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

/** Extra props the form renderer passes; all optional, used by the phone layout. */
export interface TableWidgetExtra {
  /** Search and title callbacks for the link columns. */
  columnExtras?: (column: FieldDef) => LinkWidgetExtra;
  /** Amount fields of the parent document to show below the rows. */
  totals?: FieldDef[];
  /** Validation messages by row and column. */
  rowErrors?: RowErrors;
  /** Called when a row is opened for editing and when it is closed. */
  onEditingChange?: (editing: boolean) => void;
  /** True while the rows have edits the server has not totalled yet. */
  totalsStale?: boolean;
}

/**
 * Editable child-table grid for `table` fields. Columns come from
 * `options.fields`; each cell renders a small editor matching the child
 * column type (checkbox, number, date, select, or text). Tab order follows the
 * grid, so keyboard entry needs no extra handling. On phones the rows are
 * cards edited in a sheet, with the document's totals below them.
 */
export function TableWidget(props: WidgetProps & TableWidgetExtra): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  const compact = useIsCompact();
  // Turning the phone while a row is open must not take the row away.
  const [editing, setEditing] = useState(false);
  const columns: FieldDef[] = Array.isArray(def.options?.fields) ? def.options.fields : [];
  const rows = asRows(value);
  const documentCurrency =
    typeof props.formValues?.currency_code === "string"
      ? props.formValues.currency_code
      : undefined;

  const setCell = (rowIndex: number, column: string, cell: unknown): void => {
    onChange(rows.map((row, index) => (index === rowIndex ? { ...row, [column]: cell } : row)));
  };

  const addRow = (): void => {
    onChange([...rows, {}]);
  };

  const removeRow = (rowIndex: number): void => {
    onChange(rows.filter((_, index) => index !== rowIndex));
  };

  const { onEditingChange } = props;
  const reportEditing = useCallback(
    (open: boolean): void => {
      setEditing(open);
      onEditingChange?.(open);
    },
    [onEditingChange],
  );

  if ((compact || editing) && columns.length > 0) {
    return (
      <FieldShell def={def} error={error}>
        {(controlId, describedBy) => (
          <div className="flex w-full min-w-0 flex-col gap-3">
            <TableCards
              def={def}
              controlId={controlId}
              describedBy={describedBy}
              columns={columns}
              rows={rows}
              locked={locked}
              locale={props.locale}
              currency={documentCurrency}
              formValues={props.formValues}
              columnExtras={props.columnExtras}
              rowErrors={props.rowErrors}
              onEditingChange={reportEditing}
              onChange={onChange}
            />
            <TableTotals
              totals={props.totals ?? []}
              values={props.formValues ?? {}}
              currency={documentCurrency}
              locale={props.locale}
              stale={props.totalsStale === true}
            />
          </div>
        )}
      </FieldShell>
    );
  }

  return (
    <FieldShell def={def} error={error}>
      {(controlId, describedBy) => (
        <div className="flex w-full flex-col gap-1" aria-describedby={describedBy}>
          {columns.length === 0 ? (
            <p className="text-sm text-muted-foreground">No columns defined for this table.</p>
          ) : (
            <div className="w-full overflow-auto rounded-md border border-input">
              <Table aria-label={fieldLabel(def)} id={controlId}>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    {columns.map((column) => (
                      <TableHead key={column.name}>
                        {column.label ?? column.name}
                        {column.required ? <span aria-hidden="true"> *</span> : null}
                      </TableHead>
                    ))}
                    {locked ? null : (
                      <TableHead className="w-10">
                        <span className="sr-only">Actions</span>
                      </TableHead>
                    )}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {rows.map((row, rowIndex) => (
                    // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
                    <TableRow key={rowIndex} className="hover:bg-transparent">
                      {columns.map((column) => (
                        <TableCell key={column.name}>
                          <CellEditor
                            column={column}
                            value={row[column.name]}
                            locked={locked}
                            label={`${column.label ?? column.name} row ${rowIndex + 1}`}
                            locale={props.locale}
                            documentCurrency={documentCurrency}
                            error={props.rowErrors?.[rowIndex]?.[column.name]}
                            onChange={(cell) => setCell(rowIndex, column.name, cell)}
                          />
                        </TableCell>
                      ))}
                      {locked ? null : (
                        <TableCell>
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon"
                            aria-label={`Remove row ${rowIndex + 1}`}
                            onClick={() => removeRow(rowIndex)}
                          >
                            <X className="size-4" aria-hidden="true" />
                          </Button>
                        </TableCell>
                      )}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
          {locked ? null : (
            <div>
              <Button type="button" variant="outline" size="sm" onClick={addRow}>
                <Plus className="size-4" aria-hidden="true" />
                Add row
              </Button>
            </div>
          )}
        </div>
      )}
    </FieldShell>
  );
}

const INT_COLUMN_TYPES = new Set(["int"]);
const DECIMAL_COLUMN_TYPES = new Set(["decimal", "currency", "percent", "quantity"]);

function displayDecimal(
  column: FieldDef,
  value: unknown,
  locale: string | undefined,
  documentCurrency: string | undefined,
): string {
  if (value === null || value === undefined) return "";
  const kind = decimalKind(column.type);
  if (kind === null) return cellText(value);
  const def =
    kind === "currency" && column.options?.currency === undefined && documentCurrency !== undefined
      ? { ...column, options: { ...column.options, currency: documentCurrency } }
      : column;
  return formatNumber(value as string | number, kind, def, locale);
}

interface CellEditorProps {
  column: FieldDef;
  value: unknown;
  locked: boolean;
  label: string;
  locale?: string;
  documentCurrency?: string;
  error?: string;
  onChange: (cell: unknown) => void;
}

/** One cell of the grid, with its validation message below the control. */
function CellEditor(props: CellEditorProps): JSX.Element {
  const messageId = useId();
  return (
    // The wrapper is always there: adding it with the message would replace
    // the control, and the user would lose the focus while typing.
    <div>
      <CellControl {...props} messageId={messageId} />
      {props.error === undefined ? null : (
        <p id={messageId} role="alert" className="mt-1 text-xs text-destructive">
          {props.error}
        </p>
      )}
    </div>
  );
}

function CellControl(props: CellEditorProps & { messageId?: string }): JSX.Element {
  const { column, value, locked, label, locale, documentCurrency, error, onChange } = props;
  const invalid = {
    className: errorClass(error),
    ...(error === undefined ? {} : { "aria-invalid": true, "aria-describedby": props.messageId }),
  };
  if (locked) {
    const text =
      column.type === "check"
        ? value === true
          ? "Yes"
          : "No"
        : decimalKind(column.type) !== null
          ? displayDecimal(column, value, locale, documentCurrency)
          : cellText(value);
    return (
      <span className="text-sm text-foreground tabular-nums">{text.length > 0 ? text : "—"}</span>
    );
  }
  if (column.type === "check") {
    return (
      <Checkbox
        aria-label={label}
        checked={value === true}
        disabled={locked}
        onCheckedChange={(checked) => onChange(checked === true)}
      />
    );
  }
  if (INT_COLUMN_TYPES.has(column.type)) {
    const numeric = typeof value === "number" ? value : null;
    return (
      <Input
        {...invalid}
        type="number"
        aria-label={label}
        value={numeric ?? ""}
        required={column.required}
        disabled={locked}
        onChange={(event) =>
          onChange(event.target.value === "" ? null : Number(event.target.value))
        }
      />
    );
  }
  if (DECIMAL_COLUMN_TYPES.has(column.type)) {
    return (
      <DecimalCell
        {...invalid}
        value={decimalStringFromValue(value) ?? (typeof value === "string" ? value : null)}
        formatted={displayDecimal(column, value, locale, documentCurrency)}
        label={label}
        required={column.required}
        locale={locale}
        onChange={onChange}
      />
    );
  }
  if (column.type === "date") {
    return (
      <Input
        {...invalid}
        type="date"
        aria-label={label}
        value={typeof value === "string" ? value : ""}
        required={column.required}
        disabled={locked}
        onChange={(event) => onChange(event.target.value.length > 0 ? event.target.value : null)}
      />
    );
  }
  if (column.type === "select") {
    const choices = Array.isArray(column.options?.choices) ? column.options.choices : [];
    return (
      <Select
        value={typeof value === "string" ? value : ""}
        disabled={locked}
        onValueChange={(next) => onChange(next.length > 0 ? next : null)}
      >
        <SelectTrigger {...invalid} aria-label={label}>
          <SelectValue placeholder="—" />
        </SelectTrigger>
        <SelectContent>
          {choices.map((choice) => {
            const option = typeof choice === "string" ? choice : choice.value;
            const text = typeof choice === "string" ? choice : (choice.label ?? choice.value);
            return (
              <SelectItem key={option} value={option}>
                {text}
              </SelectItem>
            );
          })}
        </SelectContent>
      </Select>
    );
  }
  return (
    <Input
      {...invalid}
      type="text"
      aria-label={label}
      value={cellText(value)}
      required={column.required}
      disabled={locked}
      onChange={(event) => onChange(event.target.value.length > 0 ? event.target.value : null)}
    />
  );
}

/**
 * Exact decimals (the API wire form for `numeric`, §20): text input with a
 * numeric keyboard keeps `"19.99"` a string end to end — `type="number"`
 * would coerce through float64 and blank string reads.
 */
function DecimalCell({
  value,
  formatted,
  label,
  locale,
  onChange,
  ...input
}: {
  value: string | null;
  formatted: string;
  label: string;
  required?: boolean;
  locale?: string;
  className?: string;
  onChange: (cell: string | null) => void;
}): JSX.Element {
  const draft = useNumberDraft({
    value,
    plain: value === null ? "" : decimalEditText(value, locale),
    formatted,
    parse: (text) => parseTypedDecimal(text, locale),
    explain: useDecimalExplanation(locale),
    onChange,
  });
  return (
    <>
      <Input
        {...input}
        type="text"
        inputMode="decimal"
        aria-label={label}
        value={draft.text}
        onFocus={draft.onFocus}
        onBlur={draft.onBlur}
        onPaste={draft.onPaste}
        onChange={(event) => draft.onType(event.target.value)}
      />
      <NumberNotice text={draft.notice} />
    </>
  );
}
