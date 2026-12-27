/**
 * List toolbar import/export buttons (issues #52, #223).
 *
 * Contributed to every entity's `{entity}.list.toolbar` slot: the kernel
 * list renders the slot, and this component adds the Import and Export
 * buttons plus their dialogs. Without this module the slot is empty and
 * the toolbar shows neither button (hidden, not broken).
 *
 * The list passes its current view state through the slot props, so the
 * export dialog starts from the columns, filters and ordering on screen,
 * and what the server lets the caller do with these records.
 */
import { useI18n, type SlotProps } from "@justerp/engine";
import { Button } from "@justerp/ui";
import { Download, Upload } from "lucide-react";
import { useState, type JSX } from "react";
import { ExportDialog, type ExportColumn } from "./ExportDialog.js";
import { ImportDialog } from "./ImportDialog.js";

export interface ImportExportToolbarProps extends SlotProps {
  /** Entity key of the listed records, e.g. `crm.Customer`. */
  entity?: unknown;
  /** Human label for dialog titles. */
  entityLabel?: unknown;
  /** The list's current columns (the server defaults to these anyway). */
  columns?: unknown;
  /** The list's current filters, shown read-only in the export dialog. */
  filters?: unknown;
  /** The list's current ordering (`-field` for descending). */
  orderBy?: unknown;
  /** Whether the caller may create these records and fill at least one field. */
  canImport?: unknown;
  /** Whether the caller may export these records; reading them is not enough. */
  canExport?: unknown;
}

function asColumns(value: unknown): ExportColumn[] {
  if (!Array.isArray(value)) return [];
  return value.filter(
    (item): item is ExportColumn =>
      typeof item === "object" &&
      item !== null &&
      typeof (item as ExportColumn).name === "string" &&
      typeof (item as ExportColumn).label === "string",
  );
}

function asFilters(value: unknown): Record<string, unknown> | undefined {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return undefined;
  return value as Record<string, unknown>;
}

export function ImportExportToolbar(props: ImportExportToolbarProps): JSX.Element | null {
  const entity = typeof props.entity === "string" ? props.entity : null;
  if (entity === null) return null;
  return <ImportExportToolbarInner {...props} entity={entity} />;
}

function ImportExportToolbarInner({
  entity,
  entityLabel,
  columns,
  filters,
  orderBy,
  canImport,
  canExport,
}: {
  entity: string;
  canImport?: unknown;
  canExport?: unknown;
  entityLabel?: unknown;
  columns?: unknown;
  filters?: unknown;
  orderBy?: unknown;
}): JSX.Element | null {
  const { t, ready } = useI18n();
  const [importOpen, setImportOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const label = typeof entityLabel === "string" ? entityLabel : entity;
  const order = typeof orderBy === "string" ? orderBy : undefined;
  if (!ready) return null; // No buttons before they have a name.
  return (
    <>
      {canImport !== false && (
        <Button type="button" variant="outline" onClick={() => setImportOpen(true)}>
          <Upload className="size-4" aria-hidden="true" />
          {t("import_export.import.action")}
        </Button>
      )}
      {canExport === true && (
        <Button type="button" variant="outline" onClick={() => setExportOpen(true)}>
          <Download className="size-4" aria-hidden="true" />
          {t("import_export.export.action")}
        </Button>
      )}
      <ImportDialog
        entity={entity}
        entityLabel={label}
        open={importOpen}
        onOpenChange={setImportOpen}
      />
      <ExportDialog
        entity={entity}
        entityLabel={label}
        columns={asColumns(columns)}
        filters={asFilters(filters)}
        orderBy={order}
        open={exportOpen}
        onOpenChange={setExportOpen}
      />
    </>
  );
}
