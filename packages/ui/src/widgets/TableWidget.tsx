import type { JSX } from "react";
import type { FieldDef, WidgetProps } from "@justerp/engine";
import { fieldLabel } from "@justerp/engine";
import { FieldShell, controlClasses, isLocked } from "./field.js";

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
              <table
                className="w-full border-collapse text-sm"
                aria-label={fieldLabel(def)}
                id={controlId}
              >
                <thead>
                  <tr className="bg-muted">
                    {columns.map((column) => (
                      <th
                        key={column.name}
                        scope="col"
                        className="px-2 py-1 text-left font-medium text-muted-foreground"
                      >
                        {column.label ?? column.name}
                        {column.required ? <span aria-hidden="true"> *</span> : null}
                      </th>
                    ))}
                    {locked ? null : (
                      <th scope="col" className="w-10 px-2 py-1">
                        <span className="sr-only">Actions</span>
                      </th>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row, rowIndex) => (
                    <tr key={rowIndex} className="border-t border-input">
                      {columns.map((column) => (
                        <td key={column.name} className="px-1 py-1">
                          <CellEditor
                            column={column}
                            value={row[column.name]}
                            locked={locked}
                            label={`${column.label ?? column.name} row ${rowIndex + 1}`}
                            onChange={(cell) => setCell(rowIndex, column.name, cell)}
                          />
                        </td>
                      ))}
                      {locked ? null : (
                        <td className="px-1 py-1">
                          <button
                            type="button"
                            aria-label={`Remove row ${rowIndex + 1}`}
                            className="h-8 rounded-md border border-input bg-card px-2 text-sm text-muted-foreground"
                            onClick={() => removeRow(rowIndex)}
                          >
                            ✕
                          </button>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {locked ? null : (
            <button
              type="button"
              onClick={addRow}
              className="h-8 w-fit rounded-md border border-input bg-card px-2 text-sm text-foreground"
            >
              Add row
            </button>
          )}
        </div>
      )}
    </FieldShell>
  );
}

const NUMERIC_COLUMN_TYPES = new Set(["int", "decimal", "currency", "percent", "quantity"]);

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
      <input
        type="checkbox"
        aria-label={label}
        className="h-4 w-4 rounded-sm border-input accent-primary"
        checked={value === true}
        onChange={(event) => onChange(event.target.checked)}
      />
    );
  }
  if (NUMERIC_COLUMN_TYPES.has(column.type)) {
    return (
      <input
        type="number"
        aria-label={label}
        className={controlClasses(undefined)}
        value={typeof value === "number" ? value : ""}
        required={column.required}
        onChange={(event) =>
          onChange(event.target.value === "" ? null : Number(event.target.value))
        }
      />
    );
  }
  if (column.type === "date") {
    return (
      <input
        type="date"
        aria-label={label}
        className={controlClasses(undefined)}
        value={typeof value === "string" ? value : ""}
        required={column.required}
        onChange={(event) => onChange(event.target.value.length > 0 ? event.target.value : null)}
      />
    );
  }
  if (column.type === "select") {
    const choices = Array.isArray(column.options?.choices) ? column.options.choices : [];
    return (
      <select
        aria-label={label}
        className={controlClasses(undefined)}
        value={typeof value === "string" ? value : ""}
        required={column.required}
        onChange={(event) => onChange(event.target.value.length > 0 ? event.target.value : null)}
      >
        <option value="">—</option>
        {choices.map((choice) => {
          const option = typeof choice === "string" ? choice : choice.value;
          const text = typeof choice === "string" ? choice : (choice.label ?? choice.value);
          return (
            <option key={option} value={option}>
              {text}
            </option>
          );
        })}
      </select>
    );
  }
  return (
    <input
      type="text"
      aria-label={label}
      className={controlClasses(undefined)}
      value={cellText(value)}
      required={column.required}
      onChange={(event) => onChange(event.target.value.length > 0 ? event.target.value : null)}
    />
  );
}
