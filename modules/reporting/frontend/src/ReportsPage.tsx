/**
 * Reports home page (issue #53): saved reports plus the module query
 * catalog. Saved reports are plain `reporting.Report` rows (the generic
 * resource API lists them); query reports ship in module YAML and run
 * with a parameter form in the viewer. Strings go through `useI18n`.
 */
import { useI18n } from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";
import { BarChart3, FilePlus2, Play } from "lucide-react";
import { useEffect, useState, type JSX } from "react";
import { useNavigate } from "react-router-dom";
import { apiFetch, fetchQueryReports, type QueryReport, type SavedReport } from "./reportingApi.js";

async function fetchSavedReports(): Promise<SavedReport[]> {
  const response = await apiFetch("/api/v1/resource/reporting.Report?limit=100");
  if (!response.ok) throw new Error(`reports: HTTP ${response.status}`);
  const body = (await response.json()) as { items?: SavedReport[] };
  return Array.isArray(body.items) ? body.items : [];
}

export function ReportsPage(): JSX.Element {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [saved, setSaved] = useState<SavedReport[]>([]);
  const [queries, setQueries] = useState<QueryReport[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const [savedReports, queryReports] = await Promise.all([
          fetchSavedReports(),
          fetchQueryReports(),
        ]);
        // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- `cancelled` is flipped by the effect cleanup; TypeScript narrows it to its initial value
        if (!cancelled) {
          setSaved(savedReports);
          setQueries(queryReports);
        }
      } catch (err) {
        // Empty: no reason of its own, and the text is chosen where it is shown.
        // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- `cancelled` is flipped by the effect cleanup; TypeScript narrows it to its initial value
        if (!cancelled) setError(err instanceof Error ? err.message : "");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div aria-labelledby="reports-title" className="space-y-6 p-6">
      <div className="flex items-center justify-between">
        <h1 id="reports-title" className="text-2xl font-semibold">
          {t("reporting.reports.title")}
        </h1>
        <Button onClick={() => void navigate("/reporting/builder")}>
          <FilePlus2 className="size-4" aria-hidden />
          {t("reporting.reports.new")}
        </Button>
      </div>
      {error !== null && (
        <p role="alert" className="text-destructive">
          {error || t("reporting.common.load_failed")}
        </p>
      )}
      <section aria-label={t("reporting.reports.title")}>
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {saved.map((report) => (
            <Card key={report.id}>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <BarChart3 className="size-4" aria-hidden />
                  {report.title}
                </CardTitle>
              </CardHeader>
              <CardContent className="flex items-center justify-between">
                <span className="text-sm text-muted-foreground">{report.entity_key}</span>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => void navigate(`/reporting/view/${encodeURIComponent(report.id)}`)}
                >
                  <Play className="size-4" aria-hidden />
                  {t("reporting.reports.run")}
                </Button>
              </CardContent>
            </Card>
          ))}
        </div>
      </section>
      <section aria-label={t("reporting.reports.query_title")} className="space-y-2">
        <h2 className="text-lg font-semibold">{t("reporting.reports.query_title")}</h2>
        <ul className="space-y-2">
          {queries.map((query) => (
            <li key={query.key} className="flex items-center justify-between border-b py-2">
              <div>
                <p className="font-medium">{query.title}</p>
                <p className="text-sm text-muted-foreground">{query.description}</p>
              </div>
              <Button
                variant="outline"
                size="sm"
                onClick={() => void navigate(`/reporting/query/${encodeURIComponent(query.key)}`)}
              >
                <Play className="size-4" aria-hidden />
                {t("reporting.reports.run")}
              </Button>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
