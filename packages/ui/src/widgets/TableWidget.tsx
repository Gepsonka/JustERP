import {
  type FieldDef,
  type WidgetProps,
  decimalStringFromValue,
  fieldLabel,
  parseDecimalInput,
} from "@justerp/engine";
import { Plus, X } from "lucide-react";
import { type JSX, useState } from "react";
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
import { FieldShell, isLocked } from "./field.js";
import type { LinkWidgetExtra } from "./LinkWidget.js";
import { formatNumber, type NumberKind } from "./NumberWidget.js";
import { TableCards } from "./TableCards.js";
import { TableTotals } from "./TableTotals.js";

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

  if (compact && columns.length > 0) {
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

function decimalKind(type: string): NumberKind | null {
  if (type === "decimal" || type === "currency" || type === "percent" || type === "quantity") {
    return type;
  }
  return null;
}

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

function CellEditor(props: {
  column: FieldDef;
  value: unknown;
  locked: boolean;
  label: string;
  locale?: string;
  documentCurrency?: string;
  onChange: (cell: unknown) => void;
}): JSX.Element {
  const { column, value, locked, label, locale, documentCurrency, onChange } = props;
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);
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
    // Exact decimals (the API wire form for `numeric`, §20): text input
    // with a numeric keyboard keeps `"19.99"` a string end to end —
    // `type="number"` would coerce through float64 and blank string reads.
    const raw = decimalStringFromValue(value) ?? "";
    const text =
      editing || draft !== null
        ? (draft ?? "")
        : displayDecimal(column, value, locale, documentCurrency);
    return (
      <Input
        type="text"
        inputMode="decimal"
        aria-label={label}
        value={text}
        required={column.required}
        disabled={locked}
        onFocus={() => {
          setEditing(true);
          setDraft(raw);
        }}
        onBlur={() => {
          setEditing(false);
          setDraft(null);
        }}
        onChange={(event) => {
          const next = event.target.value;
          setDraft(next);
          onChange(next.trim() === "" ? null : (parseDecimalInput(next, locale) ?? next));
        }}
      />
    );
  }
  if (column.type === "date") {
    return (
      <Input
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
        <SelectTrigger aria-label={label}>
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
      type="text"
      aria-label={label}
      value={cellText(value)}
      required={column.required}
      disabled={locked}
      onChange={(event) => onChange(event.target.value.length > 0 ? event.target.value : null)}
    />
  );
}
