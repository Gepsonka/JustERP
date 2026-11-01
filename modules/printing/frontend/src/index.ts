import { defineFrontendModule } from "@justerp/engine";
import { PrintFormatEditor } from "./PrintFormatEditor.js";
import { PrintFormatList } from "./PrintFormatList.js";
import { PrintButton } from "./PrintButton.js";

export { PrintButton } from "./PrintButton.js";
export { PrintFormatEditor } from "./PrintFormatEditor.js";
export { PrintFormatList } from "./PrintFormatList.js";
export { createPrintingClient, PrintingApiError } from "./printingApi.js";
export type {
  FormatField,
  PrintFormat,
  PrintFormatPatch,
  PrintJob,
  PreviewResult,
} from "./printingApi.js";

export default defineFrontendModule({
  name: "printing",

  routes: [
    {
      path: "/printing/formats",
      component: PrintFormatList as unknown as import("react").ComponentType<
        Record<string, unknown>
      >,
      permission: "printing.PrintFormat:read",
    },
    {
      path: "/printing/formats/:formatId",
      component: PrintFormatEditor as unknown as import("react").ComponentType<
        Record<string, unknown>
      >,
      permission: "printing.PrintFormat:read",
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
  ],
});
