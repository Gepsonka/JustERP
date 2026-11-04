import type { JSX } from "react";
import type { FieldDef, WidgetProps } from "@justerp/engine";
import { decimalStringFromValue, fieldLabel, parseDecimalInput } from "@justerp/engine";
import { Plus, X } from "lucide-react";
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
import { FieldShell, errorClass, isLocked } from "./field.js";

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

/**
 * Editable child-table grid for `table` fields. Columns come from
 * `options.fields`; each cell renders a small editor matching the child
 * column type (checkbox, number, date, select, or text). Tab order follows the
 * grid, so keyboard entry needs no extra handling.
 */
export function TableWidget(props: WidgetProps): JSX.Element {
  const { def, value, onChange, error } = props;
  const locked = isLocked(def, props);
  const columns: FieldDef[] = Array.isArray(def.options?.fields) ? def.options.fields : [];
  const rows = asRows(value);

  const setCell = (rowIndex: number, column: string, cell: unknown): void => {
    onChange(rows.map((row, index) => (index === rowIndex ? { ...row, [column]: cell } : row)));
  };

  const addRow = (): void => {
    onChange([...rows, {}]);
  };

  const removeRow = (rowIndex: number): void => {
    onChange(rows.filter((_, index) => index !== rowIndex));
  };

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
                    <TableRow key={rowIndex} className="hover:bg-transparent">
                      {columns.map((column) => (
                        <TableCell key={column.name}>
                          <CellEditor
                            column={column}
                            value={row[column.name]}
                            locked={locked}
                            label={`${column.label ?? column.name} row ${rowIndex + 1}`}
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

function CellEditor(props: {
  column: FieldDef;
  value: unknown;
  locked: boolean;
  label: string;
  onChange: (cell: unknown) => void;
}): JSX.Element {
  const { column, value, locked, label, onChange } = props;
  if (locked) {
    const text = column.type === "check" ? (value === true ? "Yes" : "No") : cellText(value);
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
    const text = decimalStringFromValue(value) ?? "";
    return (
      <Input
        type="text"
        inputMode="decimal"
        aria-label={label}
        value={text}
        required={column.required}
        disabled={locked}
        onChange={(event) => {
          const raw = event.target.value;
          onChange(raw.trim() === "" ? null : (parseDecimalInput(raw) ?? raw));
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
