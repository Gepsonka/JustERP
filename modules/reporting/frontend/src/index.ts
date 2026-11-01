/**
 * Reporting frontend module (issue #53): reports list, no-code builder,
 * report viewer (table/chart toggle, export) and dashboards. Module
 * catalogs load only with the module; kernel strings stay untouched.
 */
import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { ReportingHomeWidget } from "./ReportingHomeWidget.js";
import { DashboardsPage, DashboardPage } from "./DashboardsPage.js";
import { ReportBuilderPage } from "./ReportBuilderPage.js";
import { ReportsPage } from "./ReportsPage.js";
import { ReportViewerPage } from "./ReportViewerPage.js";

registerModuleCatalogs(
  "reporting",
  import.meta.glob("../../src/erp_reporting/i18n/*.json") as Record<string, CatalogLoader>,
);

export { ReportsPage } from "./ReportsPage.js";
export { ReportBuilderPage } from "./ReportBuilderPage.js";
export { ReportViewerPage } from "./ReportViewerPage.js";
export { DashboardsPage, DashboardPage } from "./DashboardsPage.js";
export { ReportingHomeWidget } from "./ReportingHomeWidget.js";
export { ReportChart, NumberCard } from "./ReportChart.js";
export { ReportResultTable } from "./ReportResultTable.js";
export {
  fetchQueryReports,
  runBuilder,
  runQueryReport,
  runSavedReport,
  startRun,
  fetchRunStatus,
  fetchRunDownload,
  toChartData,
  toNumberFigure,
  ReportingApiError,
} from "./reportingApi.js";
export type {
  DashboardWidget,
  QueryParameter,
  QueryReport,
  ReportColumn,
  ReportGroup,
  ReportPayload,
  ReportRunStatus,
  SavedReport,
} from "./reportingApi.js";

export default defineFrontendModule({
  name: "reporting",
  widgets: {},
  slots: {
    "app.dashboard.widgets": ReportingHomeWidget,
  },
  routes: [
    {
      path: "/reporting",
      component: ReportsPage as unknown as import("react").ComponentType<Record<string, unknown>>,
      permission: "reporting.Report:read",
    },
    {
      path: "/reporting/builder",
      component: ReportBuilderPage as unknown as import("react").ComponentType<
        Record<string, unknown>
      >,
      permission: "reporting.Report:read",
    },
    {
      path: "/reporting/view/:id",
      component: ReportViewerPage as unknown as import("react").ComponentType<
        Record<string, unknown>
      >,
      permission: "reporting.Report:read",
    },
    {
      path: "/reporting/query/:key",
      component: ReportViewerPage as unknown as import("react").ComponentType<
        Record<string, unknown>
      >,
      permission: "reporting.Report:read",
    },
    {
      path: "/reporting/dashboards",
      component: DashboardsPage as unknown as import("react").ComponentType<
        Record<string, unknown>
      >,
      permission: "reporting.Dashboard:read",
    },
    {
      path: "/reporting/dashboards/:id",
      component: DashboardPage as unknown as import("react").ComponentType<Record<string, unknown>>,
      permission: "reporting.Dashboard:read",
    },
  ],
  actions: [],
  navigation: [
    {
      section: "Reporting",
      label: "Reports",
      path: "/reporting",
      icon: "BarChart3",
    },
    {
      section: "Reporting",
      label: "Dashboards",
      path: "/reporting/dashboards",
      icon: "LayoutDashboard",
    },
  ],
});
