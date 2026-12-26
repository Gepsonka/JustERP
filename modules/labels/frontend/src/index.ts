/**
 * Labels frontend module (issue #90): "Print labels" on every document and
 * list, the template editor, the print log and the drawing of a stock.
 */
import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { JobsPage } from "./JobsPage.js";
import { PrintLabelsFormAction, PrintLabelsToolbar } from "./PrintLabelsButton.js";
import { OrientationWithLayout } from "./StockLayout.js";
import { TemplateEditorPage } from "./TemplateEditorPage.js";
import { TemplatesPage } from "./TemplatesPage.js";

registerModuleCatalogs(
  "labels",
  import.meta.glob("../../src/erp_labels/i18n/*.json") as Record<string, CatalogLoader>,
);

export default defineFrontendModule({
  name: "labels",
  widgets: {
    "labels.LabelStock.orientation": OrientationWithLayout,
  },
  slots: {
    "{entity}.form.actions": PrintLabelsFormAction,
    "{entity}.list.toolbar": PrintLabelsToolbar,
  },
  routes: [
    {
      path: "/labels/templates",
      component: TemplatesPage,
      permission: "labels.LabelTemplate:write",
    },
    {
      path: "/labels/templates/:templateKey",
      component: TemplateEditorPage,
      permission: "labels.LabelTemplate:write",
    },
    { path: "/labels/jobs", component: JobsPage, permission: "labels.LabelTemplate:read" },
  ],
  actions: [],
  // The menu comes from module.yaml.
  navigation: [],
});
