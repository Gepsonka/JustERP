import { formatDateTime, useI18n } from "@justerp/engine";
import { Card, CardContent, CardHeader, CardTitle } from "@justerp/ui";
import { History } from "lucide-react";
import { type JSX, useEffect, useState } from "react";
import { createPrintingClient, type PrintLog } from "./printingApi.js";

/**
 * Print log list (`/printing/logs`, slice 1): who printed or previewed
 * what, with which format+version. Tenant Admin only (the API enforces
 * the format write grant); members see a 403 instead of rows.
 */
export function PrintLogList(): JSX.Element {
  const { language, t } = useI18n();
  const [rows, setRows] = useState<PrintLog[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load(): Promise<void> {
      try {
        const logs = await createPrintingClient().listLogs();
        if (!cancelled) setRows(logs);
      } catch (caught) {
        // Empty: no reason of its own, and the text is chosen where it is shown.
        if (!cancelled) setError(caught instanceof Error ? caught.message : "");
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, []);

  if (error !== null) return <p role="alert">{error || t("printing.log.load_failed")}</p>;
  if (rows === null) return <p role="status">{t("printing.log.loading")}</p>;

  return (
    <div className="flex flex-col gap-4">
      <h1 className="flex items-center gap-2 text-xl font-semibold">
        <History size={20} aria-hidden /> {t("printing.log.title")}
      </h1>
      {rows.length === 0 ? (
        <p className="text-muted-foreground text-sm">{t("printing.log.empty")}</p>
      ) : (
        <Card>
          <CardHeader>
            <CardTitle>{t("printing.log.recent")}</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="flex flex-col gap-2">
              {rows.map((row) => (
                <li key={row.id} className="flex flex-wrap items-center gap-2 text-sm">
                  <span>{row.entity}</span>
                  <span className="text-muted-foreground">
                    {t(`printing.log.kind.${row.output_kind}`)}
                  </span>
                  <span className="text-muted-foreground">
                    {t("printing.log.format_version", { version: row.format_version })}
                  </span>
                  {row.created_at ? (
                    <span className="text-muted-foreground">
                      {formatDateTime(row.created_at, language)}
                    </span>
                  ) : null}
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
