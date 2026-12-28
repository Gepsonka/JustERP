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
  const { language } = useI18n();
  const [rows, setRows] = useState<PrintLog[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load(): Promise<void> {
      try {
        const logs = await createPrintingClient().listLogs();
        if (!cancelled) setRows(logs);
      } catch (caught) {
        if (!cancelled) setError(caught instanceof Error ? caught.message : "Load failed");
      }
    }
    void load();
    return () => {
      cancelled = true;
    };
  }, []);

  if (error !== null) return <p role="alert">{error}</p>;
  if (rows === null) return <p role="status">Loading print log…</p>;

  return (
    <div className="flex flex-col gap-4">
      <h1 className="flex items-center gap-2 text-xl font-semibold">
        <History size={20} aria-hidden /> Print Log
      </h1>
      {rows.length === 0 ? (
        <p className="text-muted-foreground text-sm">No prints yet.</p>
      ) : (
        <Card>
          <CardHeader>
            <CardTitle>Recent prints</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="flex flex-col gap-2">
              {rows.map((row) => (
                <li key={row.id} className="flex flex-wrap items-center gap-2 text-sm">
                  <span>{row.entity}</span>
                  <span className="text-muted-foreground">{row.output_kind}</span>
                  <span className="text-muted-foreground">format v{row.format_version}</span>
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
