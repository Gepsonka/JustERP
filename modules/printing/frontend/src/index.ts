import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { PrintFormatEditor } from "./PrintFormatEditor.js";
import { PrintFormatList } from "./PrintFormatList.js";
import { PrintLogList } from "./PrintLogList.js";

registerModuleCatalogs(
  "printing",
  import.meta.glob("../../src/erp_printing/i18n/*.json") as Record<string, CatalogLoader>,
);

export { PrintBatchButton } from "./PrintBatchButton.js";
export { PrintButton } from "./PrintButton.js";
export { PrintFormatEditor } from "./PrintFormatEditor.js";
export { PrintFormatList } from "./PrintFormatList.js";
export { PrintLogList } from "./PrintLogList.js";
export { createPrintingClient, PrintingApiError } from "./printingApi.js";
export type {
  FormatField,
  FormatVersion,
  PrintBatch,
  PrintFormat,
  PrintFormatPatch,
  PrintJob,
  PrintLog,
  PreviewResult,
} from "./printingApi.js";

export default defineFrontendModule({
  name: "printing",

  routes: [
    {
      path: "/printing/formats",
      component: PrintFormatList,
      permission: "printing.PrintFormat:read",
    },
    {
      path: "/printing/formats/:formatId",
      component: PrintFormatEditor,
      permission: "printing.PrintFormat:read",
    },
    {
      path: "/printing/logs",
      component: PrintLogList,
      permission: "printing.PrintFormat:write",
    },
  ],

  actions: [],

  navigation: [
    {
      section: "Administration",
      label: "Print Formats",
      path: "/printing/formats",
      icon: "Printer",
    },
    {
      section: "Administration",
      label: "Print Log",
      path: "/printing/logs",
      icon: "History",
    },
  ],
});
