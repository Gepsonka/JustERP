import { useEffect, useMemo, useState } from "react";
import type { ChangeEvent, JSX, KeyboardEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileSpreadsheet, GitCompareArrows, HandCoins, Link2Off, RefreshCw } from "lucide-react";
import { useI18n } from "@justerp/engine";
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  StatusBadge,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@justerp/ui";
import {
  createPaymentFromLine,
  fetchReconciliation,
  importStatement,
  listBankAccounts,
  matchLine,
  unmatchLine,
  type ReconciliationResponse,
  type StatementLine,
} from "./paymentsApi.js";

const KEY = ["payments", "reconciliation"] as const;

/**
 * Two-pane bank reconciliation (issue #61): statement lines on the left,
 * scored candidate payments for the selected line on the right. Matching
 * and un-matching are optimistic with a rollback snapshot, so a refused
 * match (amount used up, locked line) restores the last server state.
 * Arrow keys move the line selection; every action string goes through
 * `useI18n().t`.
 */
export function ReconciliationPage(): JSX.Element {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [bankAccount, setBankAccount] = useState<string | null>(null);
  const [selectedLine, setSelectedLine] = useState<string | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const accounts = useQuery({
    queryKey: ["payments", "bank-accounts"],
    queryFn: listBankAccounts,
  });

  useEffect(() => {
    if (bankAccount === null && accounts.data !== undefined && accounts.data.length > 0) {
      const first = accounts.data[0];
      if (first !== undefined) setBankAccount(first.id);
    }
  }, [accounts.data, bankAccount]);

  const reconciliation = useQuery({
    queryKey: [...KEY, bankAccount],
    queryFn: () => fetchReconciliation(bankAccount as string),
    enabled: bankAccount !== null,
  });

  const lines = reconciliation.data?.lines ?? [];
  const selected = useMemo(
    () => lines.find((line) => line.id === selectedLine) ?? null,
    [lines, selectedLine],
  );

  useEffect(() => {
    if (selectedLine !== null && lines.some((line) => line.id === selectedLine)) return;
    const firstUnmatched = lines.find((line) => line.payment_entry === null);
    setSelectedLine(firstUnmatched?.id ?? lines[0]?.id ?? null);
  }, [lines, selectedLine]);

  function updateCache(updater: (current: ReconciliationResponse) => ReconciliationResponse): void {
    if (bankAccount === null) return;
    queryClient.setQueryData<ReconciliationResponse>([...KEY, bankAccount], (current) =>
      current === undefined ? current : updater(current),
    );
  }

  const match = useMutation({
    mutationFn: (input: { lineId: string; paymentId: string }) =>
      matchLine(input.lineId, input.paymentId),
    onMutate: async (input) => {
      setError(null);
      await queryClient.cancelQueries({ queryKey: [...KEY, bankAccount] });
      const snapshot = queryClient.getQueryData<ReconciliationResponse>([...KEY, bankAccount]);
      updateCache((current) => ({
        ...current,
        lines: current.lines.map((line) =>
          line.id === input.lineId
            ? {
                ...line,
                status: "Matched",
                payment_entry: input.paymentId,
                matched_amount: line.amount.replace("-", ""),
                suggestions: [],
              }
            : line,
        ),
      }));
      return { snapshot };
    },
    onError: (caught, _input, context) => {
      if (context?.snapshot !== undefined) {
        queryClient.setQueryData([...KEY, bankAccount], context.snapshot);
      }
      setError(
        caught instanceof Error ? caught.message : t("payments.reconciliation.match_failed"),
      );
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: [...KEY, bankAccount] });
    },
  });

  const unmatch = useMutation({
    mutationFn: (lineId: string) => unmatchLine(lineId),
    onMutate: async (lineId) => {
      setError(null);
      await queryClient.cancelQueries({ queryKey: [...KEY, bankAccount] });
      const snapshot = queryClient.getQueryData<ReconciliationResponse>([...KEY, bankAccount]);
      updateCache((current) => ({
        ...current,
        lines: current.lines.map((line) =>
          line.id === lineId
            ? {
                ...line,
                status: "Unmatched",
                payment_entry: null,
                matched_amount: "0",
              }
            : line,
        ),
      }));
      return { snapshot };
    },
    onError: (caught, _lineId, context) => {
      if (context?.snapshot !== undefined) {
        queryClient.setQueryData([...KEY, bankAccount], context.snapshot);
      }
      setError(
        caught instanceof Error ? caught.message : t("payments.reconciliation.unmatch_failed"),
      );
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: [...KEY, bankAccount] });
    },
  });

  const createPayment = useMutation({
    mutationFn: (lineId: string) => createPaymentFromLine(lineId, {}),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: [...KEY, bankAccount] });
    },
    onError: (caught) => {
      setError(
        caught instanceof Error ? caught.message : t("payments.reconciliation.create_failed"),
      );
    },
  });

  function moveSelection(event: KeyboardEvent<HTMLTableRowElement>, index: number): void {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const delta = event.key === "ArrowDown" ? 1 : -1;
    const next = lines[Math.min(Math.max(index + delta, 0), lines.length - 1)];
    if (next !== undefined) setSelectedLine(next.id);
  }

  if (accounts.isPending) return <p role="status">{t("payments.reconciliation.loading")}</p>;
  if (accounts.isError) return <p role="alert">{t("payments.reconciliation.load_error")}</p>;
  if (accounts.data.length === 0) return <p role="status">{t("payments.reconciliation.empty")}</p>;

  return (
    <section aria-label={t("payments.reconciliation.title")} className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-col gap-1.5">
          <h1 className="flex items-center gap-2 text-lg font-semibold">
            <GitCompareArrows aria-hidden className="size-5" />
            {t("payments.reconciliation.title")}
          </h1>
          <Label htmlFor="payments-bank-account">{t("payments.reconciliation.bank_account")}</Label>
          <Select
            value={bankAccount ?? ""}
            onValueChange={(value) => {
              setBankAccount(value);
              setSelectedLine(null);
            }}
          >
            <SelectTrigger id="payments-bank-account" className="w-64">
              <SelectValue placeholder={t("payments.reconciliation.bank_account")} />
            </SelectTrigger>
            <SelectContent>
              {accounts.data.map((account) => (
                <SelectItem key={account.id} value={account.id}>
                  {account.bank_name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <Button type="button" variant="outline" onClick={() => setImportOpen(true)}>
          <FileSpreadsheet aria-hidden className="size-4" />
          {t("payments.reconciliation.import")}
        </Button>
      </div>
      {reconciliation.isPending && <p role="status">{t("payments.reconciliation.loading")}</p>}
      {reconciliation.isError && <p role="alert">{t("payments.reconciliation.load_error")}</p>}
      {error !== null && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {reconciliation.data !== undefined && (
        <>
          <div className="grid gap-3 md:grid-cols-4">
            <Summary
              label={t("payments.reconciliation.gl_balance")}
              value={reconciliation.data.summary.gl_balance}
            />
            <Summary
              label={t("payments.reconciliation.statement_balance")}
              value={reconciliation.data.summary.statement_closing_balance}
            />
            <Summary
              label={t("payments.reconciliation.difference")}
              value={reconciliation.data.summary.difference}
            />
            <Summary
              label={t("payments.reconciliation.unmatched")}
              value={reconciliation.data.unmatched_amount}
            />
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <div className="rounded-lg border border-border">
              <h2 className="border-b border-border px-3 py-2 text-sm font-semibold">
                {t("payments.reconciliation.statement_lines")}
              </h2>
              {lines.length === 0 ? (
                <p className="p-3 text-sm text-muted-foreground">
                  {t("payments.reconciliation.no_lines")}
                </p>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>{t("payments.reconciliation.line_date")}</TableHead>
                      <TableHead>{t("payments.reconciliation.description")}</TableHead>
                      <TableHead className="text-end">
                        {t("payments.reconciliation.amount")}
                      </TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {lines.map((line, index) => (
                      <TableRow
                        key={line.id}
                        tabIndex={0}
                        aria-selected={selected?.id === line.id}
                        className={
                          selected?.id === line.id ? "cursor-pointer bg-muted" : "cursor-pointer"
                        }
                        onClick={() => setSelectedLine(line.id)}
                        onKeyDown={(event) => moveSelection(event, index)}
                      >
                        <TableCell className="pe-3">{line.line_date}</TableCell>
                        <TableCell className="pe-3">
                          <span className="block">{line.description}</span>
                          <StatusBadge tone={line.payment_entry === null ? "warning" : "success"}>
                            {line.payment_entry === null
                              ? t("payments.reconciliation.unmatched_status")
                              : t("payments.reconciliation.matched")}
                          </StatusBadge>
                        </TableCell>
                        <TableCell className="text-end tabular-nums">{line.amount}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </div>
            <div className="rounded-lg border border-border">
              <h2 className="border-b border-border px-3 py-2 text-sm font-semibold">
                {t("payments.reconciliation.payments")}
              </h2>
              {selected === null ? (
                <p className="p-3 text-sm text-muted-foreground">
                  {t("payments.reconciliation.no_lines")}
                </p>
              ) : selected.payment_entry !== null ? (
                <div className="flex flex-col gap-3 p-3">
                  <p className="text-sm">
                    {t("payments.reconciliation.matched")}: {selected.payment_entry}
                  </p>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={unmatch.isPending}
                    onClick={() => unmatch.mutate(selected.id)}
                  >
                    <Link2Off aria-hidden className="size-4" />
                    {t("payments.reconciliation.unmatch")}
                  </Button>
                </div>
              ) : (
                <div className="flex flex-col gap-3 p-3">
                  {selected.suggestions.length === 0 ? (
                    <p className="text-sm text-muted-foreground">
                      {t("payments.reconciliation.no_candidates")}
                    </p>
                  ) : (
                    selected.suggestions.map((suggestion) => (
                      <div
                        key={suggestion.payment_entry.id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border p-2"
                      >
                        <div className="text-sm">
                          <p className="font-medium">
                            {suggestion.payment_entry.name} · {suggestion.payment_entry.party}
                          </p>
                          <p className="text-xs text-muted-foreground">
                            {t("payments.reconciliation.payment_date")}:{" "}
                            {suggestion.payment_entry.posting_date} ·{" "}
                            {t("payments.reconciliation.remaining")}: {suggestion.remaining_amount}{" "}
                            · {t("payments.reconciliation.score")}: {suggestion.score}
                          </p>
                        </div>
                        <Button
                          type="button"
                          size="sm"
                          disabled={match.isPending}
                          onClick={() =>
                            match.mutate({
                              lineId: selected.id,
                              paymentId: suggestion.payment_entry.id,
                            })
                          }
                        >
                          <HandCoins aria-hidden className="size-4" />
                          {t("payments.reconciliation.match")}
                        </Button>
                      </div>
                    ))
                  )}
                  <Button
                    type="button"
                    variant="outline"
                    disabled={createPayment.isPending}
                    onClick={() => createPayment.mutate(selected.id)}
                  >
                    <RefreshCw aria-hidden className="size-4" />
                    {t("payments.reconciliation.create_payment")}
                  </Button>
                </div>
              )}
            </div>
          </div>
        </>
      )}
      {importOpen && bankAccount !== null && (
        <ImportDialog
          bankAccountId={bankAccount}
          onClose={() => setImportOpen(false)}
          onImported={() => {
            void queryClient.invalidateQueries({ queryKey: [...KEY, bankAccount] });
          }}
        />
      )}
    </section>
  );
}

function Summary({ label, value }: { label: string; value: string }): JSX.Element {
  return (
    <div className="rounded-lg border border-border p-3">
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="text-lg font-semibold tabular-nums">{value}</p>
    </div>
  );
}

function ImportDialog({
  bankAccountId,
  onClose,
  onImported,
}: {
  bankAccountId: string;
  onClose: () => void;
  onImported: () => void;
}): JSX.Element {
  const { t } = useI18n();
  const [fileName, setFileName] = useState("");
  const [csv, setCsv] = useState("");
  const [statementDate, setStatementDate] = useState("");
  const [closing, setClosing] = useState("0");
  const [dateColumn, setDateColumn] = useState(t("payments.reconciliation.column_date"));
  const [descriptionColumn, setDescriptionColumn] = useState(
    t("payments.reconciliation.column_description"),
  );
  const [amountColumn, setAmountColumn] = useState(t("payments.reconciliation.column_amount"));
  const [referenceColumn, setReferenceColumn] = useState(
    t("payments.reconciliation.column_reference"),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  async function onFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (file === undefined) return;
    setFileName(file.name);
    setCsv(await file.text());
  }

  async function onImport() {
    if (csv === "" || statementDate === "") {
      setError(t("payments.reconciliation.import_failed"));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await importStatement({
        bank_account: bankAccountId,
        statement_date: statementDate,
        opening_balance: "0",
        closing_balance: closing,
        csv_text: csv,
        source_file_name: fileName === "" ? undefined : fileName,
        mapping: {
          date: dateColumn,
          description: descriptionColumn,
          amount: amountColumn,
          ...(referenceColumn === "" ? {} : { reference: referenceColumn }),
        },
      });
      setDone(t("payments.reconciliation.import_done", { count: String(result.line_count) }));
      onImported();
    } catch (caught) {
      setError(
        caught instanceof Error ? caught.message : t("payments.reconciliation.import_failed"),
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("payments.reconciliation.import_title")}</DialogTitle>
          <DialogDescription>{t("payments.reconciliation.import")}</DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="payments-import-file">{t("payments.reconciliation.import_file")}</Label>
            <Input
              id="payments-import-file"
              type="file"
              accept=".csv,text/csv"
              disabled={busy}
              onChange={(event) => void onFile(event)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="payments-statement-date">
              {t("payments.reconciliation.import_statement_date")}
            </Label>
            <Input
              id="payments-statement-date"
              type="date"
              value={statementDate}
              disabled={busy}
              onChange={(event) => setStatementDate(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="payments-closing">{t("payments.reconciliation.import_closing")}</Label>
            <Input
              id="payments-closing"
              inputMode="decimal"
              value={closing}
              disabled={busy}
              onChange={(event) => setClosing(event.target.value)}
            />
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            <ColumnInput
              id="payments-date-column"
              label={t("payments.reconciliation.import_date_column")}
              value={dateColumn}
              onChange={setDateColumn}
              disabled={busy}
            />
            <ColumnInput
              id="payments-description-column"
              label={t("payments.reconciliation.import_description_column")}
              value={descriptionColumn}
              onChange={setDescriptionColumn}
              disabled={busy}
            />
            <ColumnInput
              id="payments-amount-column"
              label={t("payments.reconciliation.import_amount_column")}
              value={amountColumn}
              onChange={setAmountColumn}
              disabled={busy}
            />
            <ColumnInput
              id="payments-reference-column"
              label={t("payments.reconciliation.import_reference_column")}
              value={referenceColumn}
              onChange={setReferenceColumn}
              disabled={busy}
            />
          </div>
          {error !== null && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          {done !== null && (
            <p role="status" className="text-sm text-muted-foreground">
              {done}
            </p>
          )}
        </div>
        <DialogFooter>
          <Button type="button" variant="ghost" disabled={busy} onClick={onClose}>
            {t("payments.invoice.cancel")}
          </Button>
          <Button type="button" disabled={busy} onClick={() => void onImport()}>
            {t("payments.reconciliation.import_submit")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function ColumnInput({
  id,
  label,
  value,
  onChange,
  disabled,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  disabled: boolean;
}): JSX.Element {
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
      />
    </div>
  );
}
