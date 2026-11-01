import { defineFrontendModule } from "@justerp/engine";
import { ImportExportToolbar } from "./ImportExportToolbar.js";

export { ExportDialog, type ExportColumn, type ExportDialogProps } from "./ExportDialog.js";
export { ImportDialog, type ImportDialogProps } from "./ImportDialog.js";
export { ImportExportToolbar, type ImportExportToolbarProps } from "./ImportExportToolbar.js";
export {
  applyMappingOverrides,
  isFullyMapped,
  missingRequiredFields,
  unmappedColumns,
  validationSummary,
  type ColumnMapping,
} from "./mapping.js";
export {
  downloadExport,
  downloadImportErrors,
  exportJob,
  importJob,
  previewImport,
  runImport,
  startExport,
  transferKeys,
  type DownloadedFile,
  type ImportPreview,
  type ImportPreviewField,
  type ImportPreviewRow,
  type RunImportOptions,
  type RunImportResult,
  type StartExportOptions,
  type StartExportResult,
  type TransferJob,
} from "./transferApi.js";
export {
  saveDownloadedFile,
  usePreviewImport,
  useRunImport,
  useStartExport,
  useTransferJob,
  type RunImportVariables,
  type StartExportVariables,
} from "./transfer.js";

export default defineFrontendModule({
  name: "import_export",
  slots: {
    "{entity}.list.toolbar": ImportExportToolbar,
  },
  routes: [],
  actions: [],
  navigation: [],
});
