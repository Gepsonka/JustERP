import {
  formatCurrencyDecimal,
  formatDate,
  parseDecimalInput,
  useI18n,
  useMayDelete,
} from "@justerp/engine";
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
  bringIntoView,
} from "@justerp/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileSpreadsheet, GitCompareArrows, Link2, Link2Off, Plus } from "lucide-react";
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type JSX,
  type KeyboardEvent,
} from "react";
import { Link } from "react-router-dom";
import { DeleteStatementButton } from "./DeleteStatementButton.js";
import {
  createPaymentFromLine,
  fetchReconciliation,
  importStatement,
  listBankAccounts,
  matchLine,
  unmatchLine,
  type DateOrder,
  type DecimalSign,
  type ReconciliationResponse,
  type PaymentRef,
  type ReadValue,
  type StatementImportInput,
  type StatementImportResult,
} from "./paymentsApi.js";
import { StatementQuestion } from "./StatementQuestion.js";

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
  const { t, language } = useI18n();
  const queryClient = useQueryClient();
  const [bankAccount, setBankAccount] = useState<string | null>(null);
  const [selectedLine, setSelectedLine] = useState<string | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [party, setParty] = useState("");
  const [error, setError] = useState<string | null>(null);
  /** The payment just created from a line that still waits for its approval. */
  const [waiting, setWaiting] = useState<PaymentRef | null>(null);
  const lineRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const money = (value: string | null, currency: string): string =>
    value === null ? "" : formatCurrencyDecimal(value, currency, language);

  const accounts = useQuery({
    queryKey: ["payments", "bank-accounts"],
    queryFn: listBankAccounts,
  });

  useEffect(() => {
    if (bankAccount === null && accounts.data !== undefined && accounts.data.length > 0) {
      const first = accounts.data[0];
      // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
      if (first !== undefined) setBankAccount(first.id);
    }
  }, [accounts.data, bankAccount]);

  const reconciliation = useQuery({
    queryKey: [...KEY, bankAccount],
    queryFn: () => fetchReconciliation(bankAccount as string),
    enabled: bankAccount !== null,
  });

  const lines = useMemo(() => reconciliation.data?.lines ?? [], [reconciliation.data]);
  const selected = useMemo(
    () => lines.find((line) => line.id === selectedLine) ?? null,
    [lines, selectedLine],
  );

  useEffect(() => {
    if (selectedLine !== null && lines.some((line) => line.id === selectedLine)) return;
    const firstUnmatched = lines.find((line) => line.payment_entry === null);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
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
    onSuccess: () => {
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
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: [...KEY, bankAccount] });
    },
  });

  const createPayment = useMutation({
    mutationFn: (input: { lineId: string; party: string }) =>
      createPaymentFromLine(input.lineId, input.party === "" ? {} : { party: input.party }),
    onMutate: () => {
      setError(null);
      setWaiting(null);
    },
    onSuccess: ({ payment }) => {
      // With an approval workflow the payment is a draft and the line stays open.
      if (payment.docstatus === 0) setWaiting(payment);
      void queryClient.invalidateQueries({ queryKey: [...KEY, bankAccount] });
    },
    onError: (caught) => {
      setError(
        caught instanceof Error ? caught.message : t("payments.reconciliation.create_failed"),
      );
    },
  });

  function selectLine(lineId: string): void {
    setSelectedLine(lineId);
    lineRefs.current[lineId]?.focus();
  }

  function onLinesKeyDown(event: KeyboardEvent<HTMLDivElement>): void {
    const focused = Object.entries(lineRefs.current).find(
      ([, element]) => element === event.target,
    )?.[0];
    const current = lines.findIndex((line) => line.id === (focused ?? selectedLine));
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      const line = lines[current];
      if (line !== undefined) selectLine(line.id);
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const delta = event.key === "ArrowDown" ? 1 : -1;
    const next =
      lines[Math.min(Math.max((current < 0 ? 0 : current) + delta, 0), lines.length - 1)];
    if (next !== undefined) selectLine(next.id);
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
      {reconciliation.data !== undefined && (
        <>
          <div className="grid gap-3 md:grid-cols-4">
            <Summary
              label={t("payments.reconciliation.gl_balance")}
              value={
                reconciliation.data.summary.gl_balance === null
                  ? t("payments.reconciliation.unavailable")
                  : money(
                      reconciliation.data.summary.gl_balance,
                      reconciliation.data.summary.currency_code,
                    )
              }
            />
            <Summary
              label={t("payments.reconciliation.statement_balance")}
              value={money(
                reconciliation.data.summary.statement_closing_balance,
                reconciliation.data.summary.currency_code,
              )}
            />
            <Summary
              label={t("payments.reconciliation.difference")}
              value={
                reconciliation.data.summary.difference === null
                  ? t("payments.reconciliation.unavailable")
                  : money(
                      reconciliation.data.summary.difference,
                      reconciliation.data.summary.currency_code,
                    )
              }
            />
            <Summary
              label={t("payments.reconciliation.unmatched")}
              value={money(
                reconciliation.data.unmatched_amount,
                reconciliation.data.summary.currency_code,
              )}
            />
          </div>
          {reconciliation.data.statement !== null && (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm">
                {t("payments.reconciliation.statement_shown", {
                  statement: reconciliation.data.statement.name,
                  date: formatDate(reconciliation.data.statement.statement_date, language),
                })}
              </p>
              <DeleteStatementButton
                key={reconciliation.data.statement.id}
                statement={reconciliation.data.statement}
                onDeleted={() => {
                  void queryClient.invalidateQueries({ queryKey: [...KEY, bankAccount] });
                }}
              />
            </div>
          )}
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
                // eslint-disable-next-line jsx-a11y/interactive-supports-focus -- roving tabindex: the options take focus and the listbox handles the keys
                <div
                  role="listbox"
                  aria-label={t("payments.reconciliation.statement_lines")}
                  className="flex flex-col"
                  onKeyDown={onLinesKeyDown}
                >
                  {lines.map((line) => (
                    // eslint-disable-next-line jsx-a11y/click-events-have-key-events -- roving tabindex: the options take focus and the listbox handles the keys
                    <div
                      key={line.id}
                      ref={(element) => {
                        lineRefs.current[line.id] = element;
                      }}
                      role="option"
                      aria-selected={selected?.id === line.id}
                      tabIndex={selected?.id === line.id ? 0 : -1}
                      className={
                        selected?.id === line.id
                          ? "grid cursor-pointer grid-cols-[7rem_1fr_7rem] gap-2 border-b border-border bg-muted px-3 py-2 text-sm last:border-b-0"
                          : "grid cursor-pointer grid-cols-[7rem_1fr_7rem] gap-2 border-b border-border px-3 py-2 text-sm last:border-b-0"
                      }
                      onClick={() => selectLine(line.id)}
                    >
                      <span>{formatDate(line.line_date, language)}</span>
                      <span>
                        <span className="block">{line.description}</span>
                        <StatusBadge tone={line.payment_entry === null ? "warning" : "success"}>
                          {line.payment_entry === null
                            ? t("payments.reconciliation.unmatched_status")
                            : t("payments.reconciliation.matched")}
                        </StatusBadge>
                      </span>
                      <span className="text-end tabular-nums">
                        {money(line.amount, line.currency_code)}
                      </span>
                    </div>
                  ))}
                </div>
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
                    {t("payments.reconciliation.matched")}:{" "}
                    {selected.payment_name ?? selected.payment_entry}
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
                            {formatDate(suggestion.payment_entry.posting_date, language)} ·{" "}
                            {t("payments.reconciliation.remaining")}:{" "}
                            {money(
                              suggestion.remaining_amount,
                              suggestion.payment_entry.currency_code,
                            )}{" "}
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
                          <Link2 aria-hidden className="size-4" />
                          {t("payments.reconciliation.match")}
                        </Button>
                      </div>
                    ))
                  )}
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor="payments-create-party">
                      {t("payments.reconciliation.party")}
                    </Label>
                    <Input
                      id="payments-create-party"
                      value={party}
                      disabled={createPayment.isPending}
                      onChange={(event) => setParty(event.target.value)}
                    />
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={createPayment.isPending}
                    onClick={() => createPayment.mutate({ lineId: selected.id, party })}
                  >
                    <Plus aria-hidden className="size-4" />
                    {t("payments.reconciliation.create_payment")}
                  </Button>
                </div>
              )}
              {error !== null && (
                <p ref={bringIntoView} role="alert" className="px-3 pb-3 text-sm text-destructive">
                  {error}
                </p>
              )}
              {waiting !== null && (
                <p ref={bringIntoView} role="status" className="px-3 pb-3 text-sm">
                  <Link className="underline" to={`/app/payments.PaymentEntry/${waiting.id}`}>
                    {t("payments.reconciliation.draft_created", { name: waiting.name })}
                  </Link>
                </p>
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
  const { t, language } = useI18n();
  const [fileName, setFileName] = useState("");
  const [csv, setCsv] = useState("");
  const [statementDate, setStatementDate] = useState("");
  const [opening, setOpening] = useState("");
  const [closing, setClosing] = useState("0");
  // Null leaves it to the file. What the file does not show is asked for, not guessed.
  const [decimalSign, setDecimalSign] = useState<DecimalSign | null>(null);
  const [dateOrder, setDateOrder] = useState<DateOrder | null>(null);
  const [dateColumn, setDateColumn] = useState("Date");
  const [descriptionColumn, setDescriptionColumn] = useState("Description");
  const [amountColumn, setAmountColumn] = useState("Amount");
  const [referenceColumn, setReferenceColumn] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<StatementImportResult | null>(null);
  const [asking, setAsking] = useState(false);
  const mayDelete = useMayDelete("payments.BankStatement");
  const replaceable = result?.created === false && result.lines_with_payment === 0 && mayDelete;

  async function onFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (file === undefined) return;
    // They were for the last file.
    setResult(null);
    setError(null);
    setDecimalSign(null);
    setDateOrder(null);
    setFileName(file.name);
    const text = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      // eslint-disable-next-line @typescript-eslint/no-base-to-string -- the value is a JSON scalar at runtime; String() is the intended conversion
      reader.onload = () => resolve(String(reader.result ?? ""));
      reader.onerror = () => reject(reader.error ?? new Error("Could not read the file"));
      reader.readAsText(file);
    });
    setCsv(text);
    // Not every bank gives a reference, and a column that the file lacks is an error.
    setReferenceColumn((typed) =>
      typed !== "" && typed !== REFERENCE ? typed : hasHeading(text, REFERENCE) ? REFERENCE : "",
    );
  }

  /** What to import, or null after saying what is missing. */
  function filledIn(): StatementImportInput | null {
    if (csv === "" || statementDate === "") {
      setError(t("payments.reconciliation.import_failed"));
      return null;
    }
    const openingBalance = opening.trim() === "" ? "0" : parseDecimalInput(opening, language);
    const closingBalance = parseDecimalInput(closing, language);
    if (openingBalance === null || closingBalance === null) {
      setError(t("payments.reconciliation.import_balance_unreadable"));
      return null;
    }
    return {
      bank_account: bankAccountId,
      statement_date: statementDate,
      opening_balance: openingBalance,
      closing_balance: closingBalance,
      csv_text: csv,
      ...(decimalSign === null ? {} : { decimal_sign: decimalSign }),
      ...(dateOrder === null ? {} : { date_order: dateOrder }),
      source_file_name: fileName === "" ? undefined : fileName,
      mapping: {
        date: dateColumn,
        description: descriptionColumn,
        amount: amountColumn,
        ...(referenceColumn === "" ? {} : { reference: referenceColumn }),
      },
    };
  }

  async function onImport() {
    setResult(null);
    const input = filledIn();
    if (input === null) return;
    setBusy(true);
    setError(null);
    try {
      setResult(await importStatement(input));
      onImported();
    } catch (caught) {
      setError(
        caught instanceof Error ? caught.message : t("payments.reconciliation.import_failed"),
      );
    } finally {
      setBusy(false);
    }
  }

  /** The same import, in the place of the statement that the file made before. */
  async function onReplace(replaces: string) {
    const input = filledIn();
    if (input !== null) {
      setResult(await importStatement({ ...input, replaces }));
      setError(null);
      onImported();
    }
    setAsking(false);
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
          <DialogDescription>{t("payments.reconciliation.import_description")}</DialogDescription>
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
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="payments-opening">
                {t("payments.reconciliation.import_opening")}
              </Label>
              <Input
                id="payments-opening"
                inputMode="decimal"
                value={opening}
                disabled={busy}
                onChange={(event) => setOpening(event.target.value)}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="payments-closing">
                {t("payments.reconciliation.import_closing")}
              </Label>
              <Input
                id="payments-closing"
                inputMode="decimal"
                value={closing}
                disabled={busy}
                onChange={(event) => setClosing(event.target.value)}
              />
            </div>
          </div>
          <div className="grid gap-2 sm:grid-cols-2">
            <WaySelect
              id="payments-decimal-sign"
              label={t("payments.reconciliation.import_numbers")}
              value={decimalSign}
              ways={NUMBER_WAYS}
              onChange={setDecimalSign}
              disabled={busy}
            />
            <WaySelect
              id="payments-date-order"
              label={t("payments.reconciliation.import_dates")}
              value={dateOrder}
              ways={DATE_WAYS}
              onChange={setDateOrder}
              disabled={busy}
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
          {result !== null && (
            <div role="status" className="flex flex-col gap-2 text-sm text-muted-foreground">
              {result.created ? (
                <>
                  <p>{t("payments.reconciliation.import_done", { count: result.line_count })}</p>
                  {result.read_as.map((read) => (
                    <p key={read.field}>
                      {t("payments.reconciliation.import_read_as", {
                        written: read.written,
                        row: read.row,
                        value: shown(read, result.statement.currency_code, language),
                      })}
                    </p>
                  ))}
                  {result.read_as.length > 0 && (
                    <p>{t("payments.reconciliation.import_read_wrong")}</p>
                  )}
                </>
              ) : (
                <p>
                  {t("payments.reconciliation.import_repeated", {
                    statement: result.statement.name,
                  })}{" "}
                  {result.lines_with_payment > 0
                    ? t("payments.reconciliation.import_repeated_in_use", {
                        count: result.lines_with_payment,
                      })
                    : mayDelete && t("payments.reconciliation.import_repeated_replace")}
                </p>
              )}
            </div>
          )}
          {replaceable && (
            <Button
              type="button"
              variant="outline"
              className="self-start"
              disabled={busy}
              onClick={() => setAsking(true)}
            >
              {t("payments.reconciliation.import_replace")}
            </Button>
          )}
          {asking && result !== null && (
            <StatementQuestion
              title={t("payments.reconciliation.replace_title", {
                statement: result.statement.name,
              })}
              description={t("payments.reconciliation.replace_description", {
                count: result.line_count,
              })}
              confirm={t("payments.reconciliation.import_replace")}
              onClose={() => setAsking(false)}
              onConfirm={() => onReplace(result.statement.id)}
            />
          )}
        </div>
        <DialogFooter>
          <Button type="button" variant="ghost" disabled={busy} onClick={onClose}>
            {t("payments.reconciliation.import_cancel")}
          </Button>
          <Button type="button" disabled={busy} onClick={() => void onImport()}>
            {t("payments.reconciliation.import_submit")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** With the name of the month and the currency, nobody can take it for another value. */
function shown(read: ReadValue, currency: string, language: string): string {
  return read.field === "date"
    ? formatDate(read.value, language, "long")
    : formatCurrencyDecimal(read.value, currency, language);
}

const REFERENCE = "Reference";

/** Whether the first line of a CSV names this column. */
function hasHeading(csv: string, name: string): boolean {
  const [first = ""] = csv.trimStart().split(/[\r\n]/, 1);
  return first.split(/[,;\t]/).some((cell) => cell.replaceAll('"', "").trim() === name);
}

const NUMBER_WAYS: Record<DecimalSign, string> = {
  ",": "payments.reconciliation.import_numbers_comma",
  ".": "payments.reconciliation.import_numbers_point",
};
const DATE_WAYS: Record<DateOrder, string> = {
  ymd: "payments.reconciliation.import_dates_ymd",
  dmy: "payments.reconciliation.import_dates_dmy",
  mdy: "payments.reconciliation.import_dates_mdy",
};

const AS_THE_FILE_SHOWS = "file";

/** How the file writes something; null takes what the file proves. */
function WaySelect<Way extends string>({
  id,
  label,
  value,
  ways,
  onChange,
  disabled,
}: {
  id: string;
  label: string;
  value: Way | null;
  ways: Record<Way, string>;
  onChange: (way: Way | null) => void;
  disabled: boolean;
}): JSX.Element {
  const { t } = useI18n();
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Select
        value={value ?? AS_THE_FILE_SHOWS}
        disabled={disabled}
        onValueChange={(way) => onChange(way === AS_THE_FILE_SHOWS ? null : (way as Way))}
      >
        <SelectTrigger id={id}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={AS_THE_FILE_SHOWS}>
            {t("payments.reconciliation.import_as_the_file_shows")}
          </SelectItem>
          {(Object.keys(ways) as Way[]).map((way) => (
            <SelectItem key={way} value={way}>
              {t(ways[way])}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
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
