import { resourceKeys, useI18n, type SlotProps } from "@justerp/engine";
import {
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  ConfirmDialog,
  Label,
  LinkWidget,
  PendingLinksScope,
  StatusBadge,
  useAfterLinks,
  type LinkOption,
} from "@justerp/ui";
import { useQueryClient } from "@tanstack/react-query";
import { CalendarCheck, CalendarX, LoaderCircle, LockOpen } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type JSX } from "react";
import {
  closePeriod,
  closeYear,
  fetchYearStatus,
  generatePeriods,
  loadAccountLabel,
  reopenPeriod,
  reopenYear,
  searchAccounts,
  type FiscalYearStatus,
} from "./accountingApi.js";

interface PendingAction {
  kind: "close-period" | "reopen-period" | "close-year" | "reopen-year";
  id: string;
  label: string;
}

/**
 * Closing panel for the `accounting.FiscalYear.form.footer` slot
 * (issue #59). Shows the year's closing state with its monthly periods
 * (the generic reads omit read-only fields, so this panel is the
 * screens' source of closing state) and offers Generate periods,
 * per-period Close/Reopen, and year Close/Reopen behind a confirmation
 * dialog with the server's message on failure. Renders nothing for
 * other entities or unsaved documents, so the generic form stays
 * untouched.
 */
export function FiscalClosePanel(props: SlotProps): JSX.Element | null {
  const { t } = useI18n();
  // `reload` reads the current translator without changing identity on a language switch.
  const tRef = useRef(t);
  useEffect(() => {
    tRef.current = t;
  }, [t]);
  const entity = props.entity;
  const documentId = props.documentId;
  const [status, setStatus] = useState<FiscalYearStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<PendingAction | null>(null);
  const [retained, setRetained] = useState<string | null>(null);
  const queryClient = useQueryClient();
  // Before the confirmation, so that nothing changes behind it.
  const closing = useAfterLinks(() => {
    if (typeof documentId !== "string" || retained === null) return;
    ask({ kind: "close-year", id: documentId, label: t("accounting.close.title") });
  });

  const reload = useCallback(async (yearId: string) => {
    try {
      setStatus(await fetchYearStatus(yearId));
      setError(null);
    } catch (caught) {
      setError(
        caught instanceof Error ? caught.message : tRef.current("accounting.close.load_failed"),
      );
    }
  }, []);

  useEffect(() => {
    if (typeof documentId === "string") {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
      setStatus(null);
      void reload(documentId);
    }
  }, [documentId, reload]);

  if (entity !== "accounting.FiscalYear" || typeof documentId !== "string") {
    return null;
  }
  const yearId: string = documentId;

  async function runGenerate(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      await generatePeriods(yearId);
      await reload(yearId);
      await queryClient.invalidateQueries({
        queryKey: resourceKeys.lists("accounting.FiscalPeriod"),
      });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : t("accounting.close.action_failed"));
    } finally {
      setBusy(false);
    }
  }

  async function run(action: PendingAction): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      if (action.kind === "close-period") await closePeriod(action.id);
      else if (action.kind === "reopen-period") await reopenPeriod(action.id);
      else if (action.kind === "close-year" && retained !== null) await closeYear(yearId, retained);
      else if (action.kind === "reopen-year") await reopenYear(yearId);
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
      setError(caught instanceof Error ? caught.message : t("accounting.close.action_failed"));
    } finally {
      setBusy(false);
    }
  }

  function ask(action: PendingAction): void {
    setError(null);
    setPending(action);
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
            <div className="flex items-center gap-2 text-sm">
              <StatusBadge tone={status.is_closed ? "danger" : "success"}>
                {status.is_closed ? t("accounting.close.closed") : t("accounting.close.open")}
              </StatusBadge>
              <span className="text-muted-foreground">
                {status.periods.filter((period) => period.is_closed).length}/{status.periods.length}{" "}
                {t("accounting.close.periods_closed")}
              </span>
            </div>
            <ul className="space-y-1">
              {status.periods.map((period) => {
                const action: PendingAction = period.is_closed
                  ? {
                      kind: "reopen-period",
                      id: period.id,
                      label: t("accounting.close.period_reopen", {
                        period: period.period_name,
                      }),
                    }
                  : {
                      kind: "close-period",
                      id: period.id,
                      label: t("accounting.close.period_close", {
                        period: period.period_name,
                      }),
                    };
                return (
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
                      onClick={() => ask(action)}
                      aria-label={action.label}
                    >
                      {period.is_closed ? (
                        <LockOpen aria-hidden className="size-4" />
                      ) : (
                        <CalendarCheck aria-hidden className="size-4" />
                      )}
                      {action.label}
                    </Button>
                  </li>
                );
              })}
            </ul>
            <div className="flex flex-wrap items-end gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => void runGenerate()}
              >
                {t("accounting.close.generate")}
              </Button>
              {status.is_closed ? (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() =>
                    ask({ kind: "reopen-year", id: yearId, label: t("accounting.reopen.title") })
                  }
                >
                  <CalendarX aria-hidden className="size-4" />
                  {t("accounting.reopen.title")}
                </Button>
              ) : (
                <>
                  <div className="min-w-52 flex-1 space-y-1">
                    <Label htmlFor="retained-account">{t("accounting.close.retained")}</Label>
                    <PendingLinksScope links={closing.links}>
                      <LinkWidget
                        def={{
                          name: "retained_earnings_account",
                          type: "link",
                          label: t("accounting.close.retained"),
                          target: "accounting.Account",
                          options: {
                            placeholder: t("accounting.close.retained_placeholder"),
                          },
                        }}
                        value={retained}
                        onChange={(value: unknown) =>
                          setRetained(typeof value === "string" && value !== "" ? value : null)
                        }
                        disabled={busy || closing.waiting}
                        onSearch={(query: string, signal: AbortSignal): Promise<LinkOption[]> =>
                          searchAccounts(query, signal)
                        }
                        loadLabel={(id: string, signal: AbortSignal): Promise<string | null> =>
                          loadAccountLabel(id, signal)
                        }
                      />
                    </PendingLinksScope>
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busy || closing.waiting || retained === null}
                    onClick={closing.run}
                  >
                    <CalendarCheck aria-hidden className="size-4" />
                    {t("accounting.close.title")}
                  </Button>
                </>
              )}
            </div>
            <ConfirmDialog
              open={pending !== null}
              onOpenChange={(open) => {
                if (!open) setPending(null);
              }}
              title={pending?.label ?? ""}
              description={t("accounting.close.confirm")}
              confirmLabel={t("accounting.close.confirm_action")}
              cancelLabel={t("accounting.close.cancel_action")}
              onConfirm={() => {
                const action = pending;
                setPending(null);
                if (action !== null) void run(action);
              }}
            />
          </div>
        )}
      </CardContent>
    </Card>
  );
}
