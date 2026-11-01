/**
 * Reporting home widget (issue #53): contributed to the existing
 * `app.dashboard.widgets` shell slot, so the reporting home page
 * surfaces next to the kernel cards. Renders nothing without the
 * reporting routes; the shell hides unavailable slots on its own.
 */
import type { JSX } from "react";
import { useNavigate } from "react-router-dom";
import { BarChart3 } from "lucide-react";
import { useI18n, type SlotProps } from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";

export function ReportingHomeWidget(_props: SlotProps): JSX.Element {
  const { t } = useI18n();
  const navigate = useNavigate();
  return (
    <Card aria-label={t("reporting.reports.title")}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <BarChart3 className="size-4" aria-hidden />
          {t("reporting.reports.title")}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex gap-2">
        <Button variant="outline" size="sm" onClick={() => void navigate("/reporting")}>
          {t("reporting.reports.title")}
        </Button>
        <Button variant="outline" size="sm" onClick={() => void navigate("/reporting/dashboards")}>
          {t("reporting.dashboards.title")}
        </Button>
      </CardContent>
    </Card>
  );
}
