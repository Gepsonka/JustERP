import type { FieldDef } from "@justerp/engine";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useUiText } from "../text.js";
import { copyRow, insertItem, isUntouched, moveItem, newRow } from "./table-columns.js";

export type ChildRow = Record<string, unknown>;

/** What can be done to the rows. The object never changes, so rows can be memoised. */
export interface RowActions {
  /** What a cell holds now, `null` when it is empty; `undefined` when the row is gone. */
  readCell: (key: string, column: string) => unknown;
  setCell: (key: string, column: string, cell: unknown) => void;
  /** Like `setCell`, for the grid: its last row belongs to the document only while something is in it. */
  typeCell: (key: string, column: string, cell: unknown) => void;
  /** Adds a row to the document and opens it. */
  addRow: () => void;
  /** Shows a new row below the others, not part of the document yet. Returns its key. */
  startRow: () => string;
  /** Makes the started row part of the document, though nothing is typed into it. */
  keepRow: (key: string) => void;
  dropStartedRow: () => void;
  /** Returns the key of the copy. */
  duplicateRow: (key: string) => string | null;
  /** Moves a row by `delta` places; `false` when it is at the end already. */
  moveRow: (key: string, delta: number) => boolean;
  removeRow: (key: string) => void;
  openRow: (key: string) => void;
  closeRow: () => void;
}

export interface TableRows {
  /** One key per row: its id, or a made-up one until it is saved. */
  keys: string[];
  /** The row the grid shows below the others until something is typed into it. */
  startedKey: string | null;
  /** What it starts with. */
  blank: ChildRow;
  /** The row open in the sheet, or -1. */
  openIndex: number;
  /** Row whose sheet was open last: the focus returns to it. */
  lastOpened: string;
  /** What the last action did, for screen readers. */
  announcement: string;
  actions: RowActions;
}

export interface TableRowsOptions {
  rows: ChildRow[];
  columns: FieldDef[];
  onChange: (rows: ChildRow[]) => void;
  /** A typed link of this row waits for its record: the row is not empty. */
  hasTypedLink: (key: string) => boolean;
  /** Tells whether a row is open in the sheet. */
  onEditingChange?: (editing: boolean) => void;
}

let keySequence = 0;

/** Key for a row that is not saved yet and so has no id. */
function newRowKey(): string {
  keySequence += 1;
  return `row-${keySequence}`;
}

/**
 * The rows of a child table, for the phone's cards and the wide grid alike.
 * Every edit goes straight to the form value; what stays here is which row is
 * which, which one is open, and the row that was started but is still empty.
 */
export function useTableRows({
  rows,
  columns,
  onChange,
  hasTypedLink,
  onEditingChange,
}: TableRowsOptions): TableRows {
  const { t } = useUiText();
  const [madeUpKeys, setMadeUpKeys] = useState<string[]>(() => rows.map(newRowKey));
  const [startedKey, setStartedKey] = useState<string | null>(null);
  const [opened, setOpened] = useState<{ key: string; isNew: boolean } | null>(null);
  const [lastOpened, setLastOpened] = useState("");
  const [announcement, setAnnouncement] = useState("");

  // A saved row is known by its id, never by its place: the server may add or
  // remove rows above the one that is being edited.
  const keys = rows.map((row, index) =>
    typeof row.id === "string" ? `id-${row.id}` : (madeUpKeys[index] ?? `extra-${index}`),
  );

  const blank = useMemo(() => newRow(columns), [columns]);

  // Several writes may happen before the next render (a widget that writes on
  // blur, right before the sheet closes): each needs the rows of the last one.
  const latest = useRef({
    rows,
    keys,
    columns,
    blank,
    onChange,
    hasTypedLink,
    startedKey,
    opened,
    t,
  });
  useEffect(() => {
    latest.current = { rows, keys, columns, blank, onChange, hasTypedLink, startedKey, opened, t };
  });

  const commit = useCallback((next: ChildRow[], nextKeys: string[] = latest.current.keys) => {
    latest.current.rows = next;
    latest.current.keys = nextKeys;
    setMadeUpKeys(nextKeys);
    latest.current.onChange(next);
  }, []);

  const actions = useMemo<RowActions>(() => {
    const start = (key: string | null): void => {
      latest.current.startedKey = key;
      setStartedKey(key);
    };
    const open = (next: { key: string; isNew: boolean } | null): void => {
      latest.current.opened = next;
      setOpened(next);
      if (next !== null) setLastOpened(next.key);
    };
    const isBlank = (key: string, row: ChildRow | undefined): boolean =>
      isUntouched(row, latest.current.blank) && !latest.current.hasTypedLink(key);
    const keepRow = (key: string): void => {
      if (key !== latest.current.startedKey) return;
      start(null);
      commit([...latest.current.rows, latest.current.blank], [...latest.current.keys, key]);
    };
    const without = (key: string): void => {
      const { rows: before, keys: known } = latest.current;
      const at = known.indexOf(key);
      commit(
        before.filter((_, index) => index !== at),
        known.filter((_, index) => index !== at),
      );
    };
    const setCell = (key: string, column: string, cell: unknown): void => {
      const at = latest.current.keys.indexOf(key);
      if (at === -1) return;
      commit(
        latest.current.rows.map((row, index) => (index === at ? { ...row, [column]: cell } : row)),
      );
    };
    const removeRow = (key: string): void => {
      const at = latest.current.keys.indexOf(key);
      if (at === -1) return;
      without(key);
      setAnnouncement(latest.current.t("ui.table.removed", { row: at + 1 }));
    };
    return {
      readCell: (key, column) => {
        const { startedKey: started, rows: now, keys: known, blank: fresh } = latest.current;
        const row = key === started ? fresh : now[known.indexOf(key)];
        return row === undefined ? undefined : (row[column] ?? null);
      },
      setCell,
      typeCell: (key, column, cell) => {
        if (key === latest.current.startedKey) {
          const row = { ...latest.current.blank, [column]: cell };
          if (isUntouched(row, latest.current.blank)) return;
          start(null);
          commit([...latest.current.rows, row], [...latest.current.keys, key]);
          return;
        }
        setCell(key, column, cell);
        const { rows: after, keys: known } = latest.current;
        const last = after.at(-1);
        if (known.at(-1) === key && last?.id === undefined && isBlank(key, last)) {
          without(key);
          start(key);
        }
      },
      addRow: () => {
        const key = newRowKey();
        commit([...latest.current.rows, latest.current.blank], [...latest.current.keys, key]);
        open({ key, isNew: true });
      },
      startRow: () => {
        const key = latest.current.startedKey ?? newRowKey();
        start(key);
        return key;
      },
      keepRow,
      dropStartedRow: () => start(null),
      duplicateRow: (key) => {
        const { rows: before, keys: known, columns: defs } = latest.current;
        const at = known.indexOf(key);
        const original = before[at];
        if (original === undefined) return null;
        const copy = newRowKey();
        commit(
          insertItem(before, at + 1, copyRow(defs, original)),
          insertItem(known, at + 1, copy),
        );
        setAnnouncement(latest.current.t("ui.table.duplicated", { row: at + 1 }));
        return copy;
      },
      moveRow: (key, delta) => {
        const { rows: before, keys: known } = latest.current;
        const from = known.indexOf(key);
        const to = from + delta;
        if (from === -1 || delta === 0 || to < 0 || to >= before.length) return false;
        commit(moveItem(before, from, to), moveItem(known, from, to));
        setAnnouncement(latest.current.t("ui.table.moved", { from: from + 1, to: to + 1 }));
        return true;
      },
      removeRow,
      openRow: (key) => {
        const isNew = key === latest.current.startedKey;
        keepRow(key);
        open({ key, isNew });
      },
      closeRow: () => {
        // A widget that writes on blur would lose its value: unmounting a focused
        // input never blurs it.
        if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
        const { opened: closing, rows: now, keys: known } = latest.current;
        if (closing?.isNew === true && isBlank(closing.key, now[known.indexOf(closing.key)])) {
          removeRow(closing.key);
        }
        open(null);
      },
    };
  }, [commit]);

  const openIndex = opened === null ? -1 : keys.indexOf(opened.key);
  const isOpen = openIndex !== -1;
  useEffect(() => {
    if (!isOpen || onEditingChange === undefined) return;
    onEditingChange(true);
    return () => onEditingChange(false);
  }, [isOpen, onEditingChange]);

  return { keys, startedKey, blank, openIndex, lastOpened, announcement, actions };
}
