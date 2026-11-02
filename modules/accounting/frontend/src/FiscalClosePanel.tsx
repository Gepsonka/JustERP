import { useCallback, useEffect, useState } from "react";
import type { JSX } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { CalendarCheck, CalendarX, LoaderCircle, LockOpen } from "lucide-react";
import { resourceKeys, useI18n, type SlotProps } from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle, StatusBadge } from "@justerp/ui";
import {
  closePeriod,
  closeYear,
  fetchYearStatus,
  generatePeriods,
  reopenPeriod,
  reopenYear,
  type FiscalYearStatus,
} from "./accountingApi.js";

/**
 * Closing panel for the `accounting.FiscalYear.form.footer` slot
 * (issue #59). Shows the year's closing state with its monthly periods
 * (the generic reads omit read-only fields, so this panel is the
 * screens' source of closing state) and offers Generate periods,
 * per-period Close/Reopen, and year Close/Reopen. Every destructive
 * action asks inline first and surfaces the server's message on
 * failure. Renders nothing for other entities or unsaved documents, so
 * the generic form stays untouched.
 */
export function FiscalClosePanel(props: SlotProps): JSX.Element | null {
  const { t } = useI18n();
  const entity = props.entity;
  const documentId = props.documentId;
  const [status, setStatus] = useState<FiscalYearStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [retained, setRetained] = useState("");
  const queryClient = useQueryClient();

  interface AsyncAction {
    (): Promise<unknown>;
  }

  const reload = useCallback(async (yearId: string) => {
    try {
      setStatus(await fetchYearStatus(yearId));
      setError(null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Load failed.");
    }
  }, []);

  useEffect(() => {
    if (typeof documentId === "string") {
      setStatus(null);
      void reload(documentId);
    }
  }, [documentId, reload]);

  if (entity !== "accounting.FiscalYear" || typeof documentId !== "string") {
    return null;
  }
  const yearId: string = documentId;

  async function run(action: AsyncAction): Promise<void> {
    setBusy(true);
    setError(null);
    setConfirm(null);
    try {
      await action();
      await reload(yearId);
      // The close/reopen routes raw-UPDATE the year and period rows
      // (bumping their versions via #274): refresh the open form's
      // document query so its next save does not 409 on stale state.
      await queryClient.invalidateQueries({
        queryKey: resourceKeys.detail("accounting.FiscalYear", yearId),
      });
      await queryClient.invalidateQueries({
        queryKey: resourceKeys.lists("accounting.FiscalPeriod"),
      });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Action failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("accounting.close.title")}</CardTitle>
      </CardHeader>
      <CardContent>
        {status === null && error === null && (
          <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
            <LoaderCircle aria-hidden className="size-4 animate-spin" />
            {t("accounting.close.loading")}
          </p>
        )}
        {error !== null && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        {status !== null && (
          <div className="space-y-3">
            <p className="flex items-center gap-2 text-sm">
              <StatusBadge tone={status.is_closed ? "danger" : "success"}>
                {status.is_closed ? t("accounting.close.closed") : t("accounting.close.open")}
              </StatusBadge>
              <span className="text-muted-foreground">
                {status.periods.filter((period) => period.is_closed).length}/{status.periods.length}{" "}
                {t("accounting.close.periods_closed")}
              </span>
            </p>
            <ul className="space-y-1">
              {status.periods.map((period) => (
                <li key={period.id} className="flex items-center gap-2 text-sm">
                  <span className="min-w-0 flex-1 truncate font-mono text-xs">
                    {period.period_name}
                  </span>
                  <StatusBadge tone={period.is_closed ? "danger" : "info"}>
                    {period.is_closed ? t("accounting.close.closed") : t("accounting.close.open")}
                  </StatusBadge>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    disabled={busy}
                    onClick={() => {
                      if (confirm === period.id) {
                        void run(() =>
                          period.is_closed ? reopenPeriod(period.id) : closePeriod(period.id),
                        );
                      } else {
                        setConfirm(period.id);
                      }
                    }}
                  >
                    {period.is_closed ? (
                      <LockOpen aria-hidden className="size-4" />
                    ) : (
                      <CalendarCheck aria-hidden className="size-4" />
                    )}
                    <span className="sr-only">
                      {period.is_closed
                        ? t("accounting.reopen.title")
                        : t("accounting.close.title")}
                    </span>
                  </Button>
                </li>
              ))}
            </ul>
            {confirm !== null && (
              <p role="alert" className="text-sm text-muted-foreground">
                {t("accounting.close.confirm")}
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => void run(() => generatePeriods(yearId))}
              >
                {t("accounting.close.generate")}
              </Button>
              {status.is_closed ? (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => {
                    if (confirm === yearId) {
                      void run(() => reopenYear(yearId));
                    } else {
                      setConfirm(yearId);
                    }
                  }}
                >
                  <CalendarX aria-hidden className="size-4" />
                  {t("accounting.reopen.title")}
                </Button>
              ) : (
                <span className="flex flex-wrap items-center gap-2">
                  <label className="text-xs text-muted-foreground" htmlFor="retained-account">
                    {t("accounting.close.retained")}
                  </label>
                  <input
                    id="retained-account"
                    className="w-64 rounded-md border border-input bg-background px-2 py-1 text-xs"
                    placeholder={t("accounting.close.retained_placeholder")}
                    value={retained}
                    disabled={busy}
                    onChange={(event) => setRetained(event.target.value)}
                  />
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busy || retained.trim().length === 0}
                    onClick={() => {
                      if (confirm === `close-${yearId}`) {
                        void run(() => closeYear(yearId, retained.trim()));
                      } else {
                        setConfirm(`close-${yearId}`);
                      }
                    }}
                  >
                    <CalendarCheck aria-hidden className="size-4" />
                    {t("accounting.close.title")}
                  </Button>
                </span>
              )}
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
