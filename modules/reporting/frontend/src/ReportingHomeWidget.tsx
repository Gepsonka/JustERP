/**
 * Reporting's card on the start page (`app.dashboard.widgets`, issue #53):
 * the way to the reports and dashboards, for people who may read them.
 */
import { useI18n, useMayRead } from "@justerp/engine";
import { Card, CardContent, CardHeader, CardTitle, buttonVariants } from "@justerp/ui";
import { BarChart3 } from "lucide-react";
import type { JSX } from "react";
import { Link } from "react-router-dom";

export function ReportingHomeWidget(): JSX.Element | null {
  const { t } = useI18n();
  const reports = useMayRead("reporting.Report");
  const dashboards = useMayRead("reporting.Dashboard");
  if (!reports && !dashboards) return null;
  const link = buttonVariants({ variant: "outline", size: "sm" });
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <BarChart3 className="size-4" aria-hidden />
          {t("reporting.nav.section.reporting")}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-wrap gap-2">
        {reports ? (
          <Link to="/reporting" className={link}>
            {t("reporting.reports.title")}
          </Link>
        ) : null}
        {dashboards ? (
          <Link to="/reporting/dashboards" className={link}>
            {t("reporting.dashboards.title")}
          </Link>
        ) : null}
      </CardContent>
    </Card>
  );
}
