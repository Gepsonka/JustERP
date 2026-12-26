import {
  type FieldDef,
  choiceList,
  decimalEditText,
  decimalStringFromValue,
  fieldLabel,
} from "@justerp/engine";
import { type ComponentType, type JSX, createElement } from "react";
import { cn } from "../cn.js";
import { Checkbox } from "../components/ui/checkbox.js";
import { Input } from "../components/ui/input.js";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "../components/ui/select.js";
import { useUiText } from "../text.js";
import { decimalKind, formatFieldValue } from "./field-display.js";
import { formatInt, parseTypedInt, toInteger } from "./IntWidget.js";
import { useLinkLabel } from "./link-labels.js";
import { LinkCombobox, type LinkWidgetExtra } from "./LinkWidget.js";
import { NumberNotice } from "./NumberNotice.js";
import { parseTypedDecimal } from "./NumberWidget.js";
import { type NumberDraft, useDecimalExplanation, useNumberDraft } from "./useNumberDraft.js";

/** The grid's lines are the borders: controls fill their cell and only show the focus. */
const CONTROL =
  "h-9 min-w-0 rounded-none border-0 bg-transparent px-2 shadow-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring focus-visible:ring-offset-0";
const INVALID = "ring-1 ring-inset ring-destructive focus-visible:ring-destructive";

/** What every cell needs to know about the table around it. */
export interface CellContext {
  locale?: string;
  /** Currency of the parent document. */
  currency?: string;
  /** Search and title callbacks for the link columns. */
  columnExtras?: (column: FieldDef) => LinkWidgetExtra;
}

export interface GridCellProps extends CellContext {
  column: FieldDef;
  value: unknown;
  /** Accessible name: the column and the row. */
  label: string;
  invalid: boolean;
  /** Id of the message that says what is wrong. */
  describedBy: string | undefined;
  onChange: (cell: unknown) => void;
  /** Opens the row's sheet, for values that need more room than a cell. */
  onOpenRow: () => void;
}

/** Column types with a small editor of their own; the others open the row. */
const CELL_EDITORS: Partial<Record<string, ComponentType<GridCellProps>>> = {
  check: CheckCell,
  int: IntCell,
  decimal: DecimalCell,
  currency: DecimalCell,
  percent: DecimalCell,
  quantity: DecimalCell,
  date: DateCell,
  select: SelectCell,
  link: LinkCell,
  data: TextCell,
  text: TextCell,
  long_text: TextCell,
};

function editorFor(column: FieldDef, value: unknown): ComponentType<GridCellProps> {
  // One line would swallow the line breaks.
  if (typeof value === "string" && value.includes("\n")) return SheetCell;
  return CELL_EDITORS[column.type] ?? SheetCell;
}

export function isNumberColumn(column: FieldDef): boolean {
  return column.type === "int" || decimalKind(column.type) !== null;
}

/** Columns as wide as their content; the others share the rest of the width. */
export function isNarrowColumn(column: FieldDef): boolean {
  return isNumberColumn(column) || ["check", "date", "time"].includes(column.type);
}

/** Enter opens the cell's search or sheet instead of going to the next row. */
export function enterOpens(column: FieldDef, value: unknown, rowIsEmpty: boolean): boolean {
  if (editorFor(column, value) === SheetCell) return true;
  const empty = value === null || value === undefined || value === "";
  return column.type === "link" && empty && (rowIsEmpty || column.required === true);
}

/** The editor of one cell. */
export function GridCellEditor(props: GridCellProps): JSX.Element {
  return createElement(editorFor(props.column, props.value), props);
}

/** One value as text: what a read-only cell shows. */
export function GridCellText({
  column,
  value,
  locale,
  currency,
  columnExtras,
}: CellContext & { column: FieldDef; value: unknown }): JSX.Element {
  const { t } = useUiText();
  if (column.type === "link" && typeof value === "string" && value !== "") {
    return <LinkText id={value} loadLabel={columnExtras?.(column).loadLabel} />;
  }
  const text = formatFieldValue(column, column.type === "rich_text" ? plainText(value) : value, {
    yes: t("ui.value.yes"),
    no: t("ui.value.no"),
    ...(locale === undefined ? {} : { locale }),
    ...(currency === undefined ? {} : { currency }),
  });
  return <>{text === "" ? "—" : text}</>;
}

function plainText(html: unknown): unknown {
  if (typeof html !== "string") return html;
  return new DOMParser().parseFromString(html, "text/html").body.textContent;
}

/** The title of a linked record. */
export function LinkText({
  id,
  loadLabel,
}: {
  id: string;
  loadLabel: LinkWidgetExtra["loadLabel"];
}): JSX.Element {
  return <>{useLinkLabel(id, loadLabel)}</>;
}

function CheckCell({ value, label, invalid, describedBy, onChange }: GridCellProps): JSX.Element {
  return (
    <span className="flex h-9 items-center justify-center px-2">
      <Checkbox
        aria-label={label}
        aria-invalid={invalid}
        aria-describedby={describedBy}
        checked={value === true}
        onCheckedChange={(checked) => onChange(checked === true)}
      />
    </span>
  );
}

function IntCell(props: GridCellProps): JSX.Element {
  const { value, locale, onChange } = props;
  const current = toInteger(value);
  const draft = useNumberDraft({
    value: current,
    plain: current === null ? "" : String(current),
    formatted: current === null ? "" : formatInt(current, locale),
    parse: (text) => parseTypedInt(text, locale),
    onChange,
  });
  return <NumberInput {...props} draft={draft} inputMode="numeric" />;
}

/**
 * Exact decimals (the API wire form for `numeric`, §20): the typed text stays
 * a string end to end, it never goes through a float.
 */
function DecimalCell(props: GridCellProps): JSX.Element {
  const { column, value, locale, currency, onChange } = props;
  const exact =
    typeof value === "string"
      ? value.trim() === ""
        ? null
        : value
      : decimalStringFromValue(value);
  const draft = useNumberDraft({
    value: exact,
    plain: exact === null ? "" : decimalEditText(exact, locale),
    formatted: formatFieldValue(column, exact, {
      yes: "",
      no: "",
      ...(locale === undefined ? {} : { locale }),
      ...(currency === undefined ? {} : { currency }),
    }),
    parse: (text) => parseTypedDecimal(text, locale),
    explain: useDecimalExplanation(locale),
    onChange,
  });
  return <NumberInput {...props} draft={draft} inputMode="decimal" />;
}

function NumberInput({
  draft,
  inputMode,
  label,
  column,
  invalid,
  describedBy,
}: GridCellProps & { draft: NumberDraft; inputMode: "numeric" | "decimal" }): JSX.Element {
  return (
    <div className="grid min-w-20">
      {/* An input has no width of its own: this copy of its text makes the
          column wide enough, so that no figure is ever cut off. */}
      <span
        aria-hidden="true"
        className="invisible col-start-1 row-start-1 h-0 whitespace-pre px-2"
      >
        {draft.text}
      </span>
      <Input
        type="text"
        inputMode={inputMode}
        size={1}
        className={cn(CONTROL, "col-start-1 row-start-1 text-end", invalid && INVALID)}
        aria-label={label}
        aria-required={column.required}
        aria-invalid={invalid}
        aria-describedby={describedBy}
        value={draft.text}
        onFocus={draft.onFocus}
        onBlur={draft.onBlur}
        onPaste={draft.onPaste}
        onChange={(event) => draft.onType(event.target.value)}
      />
      {draft.notice === null ? null : (
        <div className="w-48 px-2 pb-1">
          <NumberNotice text={draft.notice} />
        </div>
      )}
    </div>
  );
}

function DateCell(props: GridCellProps): JSX.Element {
  return <PlainInput {...props} type="date" />;
}

function TextCell(props: GridCellProps): JSX.Element {
  return <PlainInput {...props} type="text" />;
}

function PlainInput({
  type,
  column,
  value,
  label,
  invalid,
  describedBy,
  onChange,
}: GridCellProps & { type: "text" | "date" }): JSX.Element {
  return (
    <Input
      type={type}
      className={cn(CONTROL, invalid && INVALID)}
      aria-label={label}
      aria-required={column.required}
      aria-invalid={invalid}
      aria-describedby={describedBy}
      value={typeof value === "string" || typeof value === "number" ? value : ""}
      onChange={(event) => onChange(event.target.value === "" ? null : event.target.value)}
    />
  );
}

function SelectCell({
  column,
  value,
  label,
  invalid,
  describedBy,
  onChange,
}: GridCellProps): JSX.Element {
  return (
    <Select
      value={typeof value === "string" ? value : ""}
      onValueChange={(next) => onChange(next === "" ? null : next)}
    >
      <SelectTrigger
        aria-label={label}
        aria-invalid={invalid}
        aria-describedby={describedBy}
        className={cn(CONTROL, invalid && INVALID)}
      >
        <SelectValue placeholder="—" />
      </SelectTrigger>
      <SelectContent>
        {choiceList(column).map((choice) => (
          <SelectItem key={choice.value} value={choice.value}>
            {choice.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function LinkCell({
  column,
  value,
  label,
  invalid,
  describedBy,
  columnExtras,
  onChange,
}: GridCellProps): JSX.Element {
  const { t } = useUiText();
  return (
    <LinkCombobox
      describedBy={describedBy}
      fieldName={column.name}
      fieldLabel={fieldLabel(column)}
      ariaLabel={label}
      appearance="cell"
      advanceOnPick
      required={column.required}
      locked={false}
      error={invalid ? "" : undefined}
      placeholder={column.options?.placeholder ?? t("ui.link.search")}
      value={value}
      onChange={onChange}
      extra={columnExtras?.(column) ?? {}}
      className={cn(CONTROL, invalid && INVALID)}
    />
  );
}

function SheetCell({
  column,
  value,
  label,
  invalid,
  // Read out through `aria-describedby`: a button has no `aria-invalid`.
  describedBy,
  onOpenRow,
  ...context
}: GridCellProps): JSX.Element {
  return (
    <button
      type="button"
      aria-label={label}
      aria-describedby={describedBy}
      onClick={onOpenRow}
      className={cn(
        CONTROL,
        "w-full truncate text-start focus-visible:outline-none",
        invalid && INVALID,
      )}
    >
      <GridCellText {...context} column={column} value={value} />
    </button>
  );
}
