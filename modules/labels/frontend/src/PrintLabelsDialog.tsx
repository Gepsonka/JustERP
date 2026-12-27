/**
 * Print labels: template, stock, output, copies per row, preview, then a
 * worker job whose file is downloaded. The server checks every row before
 * anything prints, so what cannot be printed shows up here.
 */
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
  IntWidget,
  SelectWidget,
  Skeleton,
} from "@justerp/ui";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Printer } from "lucide-react";
import { useMemo, useState, type JSX, type RefObject } from "react";
import { localText } from "./definition.js";
import { KeepFocusButton } from "./KeepFocusButton.js";
import { HiddenFields, IssueLine, LabelPicture, useIssueText } from "./LabelPreview.js";
import {
  defaultStock,
  downloadJob,
  getJob,
  isAnonymizing,
  labelKeys,
  listRows,
  listStocks,
  previewPrint,
  startPrint,
  type LabelRow,
  type PrintJob,
  type PrintRequest,
  type PrintSource,
  type Stock,
  type TemplateSummary,
} from "./labelsApi.js";
import { SheetStart } from "./SheetStart.js";
import { useDebounced } from "./useDebounced.js";

const OUTPUTS = {
  pdf: { format: "pdf", dpi: null },
  zpl203: { format: "zpl", dpi: 203 },
  zpl300: { format: "zpl", dpi: 300 },
} as const;
type Output = keyof typeof OUTPUTS;

const REMEMBERED = "justerp.labels.print";
const PROBLEMS_SHOWN = 5;

interface Remembered {
  stock?: string;
  output?: Output;
}

/** The label roll in the printer rarely changes: start with the last choice. */
function remembered(): Remembered {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(REMEMBERED) ?? "{}");
    return typeof stored === "object" && stored !== null ? stored : {};
  } catch {
    return {};
  }
}

function remember(choice: Remembered): void {
  try {
    localStorage.setItem(REMEMBERED, JSON.stringify(choice));
  } catch {
    // Without storage the dialog starts with the first stock.
  }
}

export interface PrintLabelsDialogProps {
  entity: string;
  templates: TemplateSummary[];
  source: PrintSource;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Gets the focus back when the dialog closes. */
  opener: RefObject<HTMLElement | null>;
}

export function PrintLabelsDialog(props: PrintLabelsDialogProps): JSX.Element {
  const { t } = useI18n();
  return (
    <Dialog open={props.open} onOpenChange={props.onOpenChange}>
      <DialogContent
        className="max-h-[calc(100vh-2rem)] max-w-4xl overflow-y-auto"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          props.opener.current?.focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>{t("labels.print.title")}</DialogTitle>
          <DialogDescription>
            {t("labels.print.description")}
            {"documentIds" in props.source ? null : ` ${t("labels.print.whole_list")}`}
          </DialogDescription>
        </DialogHeader>
        <PrintForm {...props} />
      </DialogContent>
    </Dialog>
  );
}

function PrintForm({
  entity,
  templates,
  source,
  onOpenChange,
}: PrintLabelsDialogProps): JSX.Element {
  const { t, language } = useI18n();
  const [template, setTemplate] = useState(templates[0]?.key ?? "");
  const stocks = useQuery({ queryKey: labelKeys.stocks, queryFn: listStocks });
  const rows = useQuery({
    queryKey: [...labelKeys.all, "rows", entity, template, source],
    queryFn: () => listRows(entity, template, source),
    retry: false,
    // Copies typed by the person must not be replaced behind their back.
    staleTime: Infinity,
    gcTime: 0,
  });
  const failed = stocks.error ?? rows.error;
  return (
    <div className="flex flex-col gap-4">
      {templates.length > 1 ? (
        <SelectWidget
          def={{
            name: "template",
            type: "select",
            label: t("labels.print.template"),
            required: true,
            options: {
              choices: templates.map((item) => ({
                value: item.key,
                label: localText(item.title, language),
              })),
            },
          }}
          value={template}
          onChange={(value) => {
            if (typeof value === "string") setTemplate(value);
          }}
        />
      ) : null}
      {failed !== null ? (
        <p role="alert" className="text-sm text-destructive">
          {failed.message}
        </p>
      ) : stocks.data === undefined || rows.data === undefined ? (
        <Skeleton className="h-64 w-full" />
      ) : stocks.data.length === 0 ? (
        <p role="alert" className="text-sm">
          {t("labels.print.no_stock")}
        </p>
      ) : rows.data.rows.length === 0 ? (
        <p role="alert" className="text-sm">
          {t("labels.print.no_rows")}
        </p>
      ) : (
        <PrintRows
          key={template}
          entity={entity}
          template={template}
          stocks={stocks.data}
          rows={rows.data.rows}
          maxCopies={rows.data.max_copies}
          maxLabels={rows.data.max_labels}
          onClose={() => onOpenChange(false)}
        />
      )}
    </div>
  );
}

interface PrintRowsProps {
  entity: string;
  template: string;
  stocks: Stock[];
  rows: LabelRow[];
  maxCopies: number;
  maxLabels: number;
  onClose: () => void;
}

function PrintRows({
  entity,
  template,
  stocks,
  rows,
  maxCopies,
  maxLabels,
  onClose,
}: PrintRowsProps): JSX.Element {
  const { t } = useI18n();
  const [last] = useState(remembered);
  const [stockId, setStockId] = useState(
    () => (stocks.find((item) => item.id === last.stock) ?? defaultStock(stocks))?.id ?? "",
  );
  const [wanted, setWanted] = useState<Output>(
    last.output !== undefined && last.output in OUTPUTS ? last.output : "pdf",
  );
  const [start, setStart] = useState(1);
  const [copies, setCopies] = useState(() => rows.map((row) => Math.min(row.copies, maxCopies)));
  const [shown, setShown] = useState(0);
  const [jobId, setJobId] = useState<string | null>(null);

  const stock = stocks.find((item) => item.id === stockId);
  const sheet = stock?.kind === "sheet";
  const output: Output = sheet ? "pdf" : wanted;
  const total = copies.reduce((sum, count) => sum + count, 0);
  const request: PrintRequest = {
    entity,
    template,
    stock_id: stockId,
    ...OUTPUTS[output],
    start: sheet ? start : 1,
    rows: rows.map((row, index) => ({
      document_id: row.document_id,
      row_id: row.row_id,
      copies: copies[index] ?? 0,
    })),
  };

  return (
    <>
      <div className="grid gap-6 md:grid-cols-2">
        <div className="flex min-w-0 flex-col gap-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <SelectWidget
              def={{
                name: "stock",
                type: "select",
                label: t("labels.print.stock"),
                required: true,
                options: {
                  choices: stocks.map((item) => ({ value: item.id, label: item.title })),
                },
              }}
              value={stockId}
              onChange={(value) => {
                if (typeof value !== "string") return;
                setStockId(value);
                setStart(1);
              }}
            />
            <SelectWidget
              def={{
                name: "output",
                type: "select",
                label: t("labels.print.output"),
                required: true,
                options: {
                  choices: Object.keys(OUTPUTS).map((key) => ({
                    value: key,
                    label: t(`labels.print.output.${key}`),
                  })),
                  ...(sheet ? { help: t("labels.print.sheet_pdf") } : {}),
                },
              }}
              value={output}
              disabled={sheet}
              onChange={(value) => {
                if (typeof value === "string" && value in OUTPUTS) setWanted(value as Output);
              }}
            />
          </div>
          {sheet ? (
            <SheetStart
              columns={stock.columns}
              rows={stock.rows}
              start={start}
              onChange={setStart}
            />
          ) : null}
          <CopiesTable
            rows={rows}
            copies={copies}
            maxCopies={maxCopies}
            shown={shown}
            onShow={setShown}
            onChange={setCopies}
          />
        </div>
        <PrintPreview request={request} rows={rows} shown={shown} onShow={setShown}>
          {(blocked) => (
            <DialogFooter className="items-center gap-2 sm:justify-between">
              <p className="text-sm" aria-live="polite">
                {total > maxLabels
                  ? t("labels.print.too_many", { total, limit: maxLabels })
                  : t("labels.print.total", { total })}
              </p>
              <PrintJobButton
                request={{ ...request, rows: request.rows.filter((row) => row.copies > 0) }}
                disabled={blocked || total === 0 || total > maxLabels}
                jobId={jobId}
                onJob={(id) => {
                  remember({ stock: stockId, output: wanted });
                  setJobId(id);
                }}
              />
            </DialogFooter>
          )}
        </PrintPreview>
      </div>
      {jobId !== null ? <JobProgress key={jobId} jobId={jobId} onClose={onClose} /> : null}
    </>
  );
}

interface CopiesTableProps {
  rows: LabelRow[];
  copies: number[];
  maxCopies: number;
  shown: number;
  onShow: (index: number) => void;
  onChange: (copies: number[]) => void;
}

function CopiesTable({
  rows,
  copies,
  maxCopies,
  shown,
  onShow,
  onChange,
}: CopiesTableProps): JSX.Element {
  const { t, language } = useI18n();
  const clamp = (value: number): number =>
    Number.isFinite(value) ? Math.min(Math.max(Math.trunc(value), 0), maxCopies) : 0;
  const same = copies.every((count) => count === copies[0]) ? copies[0] : null;
  return (
    <div className="flex flex-col gap-2">
      {rows.length > 1 ? (
        <div className="w-40">
          <IntWidget
            def={{ name: "all", type: "int", label: t("labels.print.copies_all") }}
            value={same}
            locale={language}
            onChange={(value) => {
              // Leaving the empty box alone changes nothing.
              if (typeof value === "number") onChange(rows.map(() => clamp(value)));
            }}
          />
        </div>
      ) : null}
      <div className="max-h-64 overflow-y-auto rounded-md border border-border">
        <table className="w-full text-sm">
          <thead className="sticky top-0 bg-muted text-left text-xs text-muted-foreground">
            <tr>
              <th scope="col" className="px-3 py-2 font-medium">
                {t("labels.print.row")}
              </th>
              <th scope="col" className="w-24 px-3 py-2 font-medium">
                {t("labels.print.copies")}
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr
                key={`${row.document_id}:${row.row_id ?? ""}`}
                className={`border-t border-border ${index === shown ? "bg-accent" : ""}`}
              >
                <td className="px-3 py-1">
                  <button
                    type="button"
                    aria-pressed={index === shown}
                    className="w-full break-words text-left hover:underline"
                    onClick={() => onShow(index)}
                  >
                    {row.title}
                  </button>
                </td>
                <td className="px-3 py-1">
                  <Input
                    type="number"
                    min={0}
                    max={maxCopies}
                    aria-label={t("labels.print.copies_of", { title: row.title })}
                    // No copies is an empty box: it can be cleared and typed into.
                    value={copies[index] === 0 ? "" : copies[index]}
                    placeholder={new Intl.NumberFormat(language).format(0)}
                    onChange={(event) =>
                      onChange(
                        copies.map((count, at) =>
                          at === index ? clamp(Number(event.target.value)) : count,
                        ),
                      )
                    }
                    className="h-8"
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

interface PrintPreviewProps {
  request: PrintRequest;
  rows: LabelRow[];
  shown: number;
  onShow: (index: number) => void;
  /** Draws the footer; `blocked` while a label cannot be printed. */
  children: (blocked: boolean) => JSX.Element;
}

function PrintPreview({ request, rows, shown, onShow, children }: PrintPreviewProps): JSX.Element {
  const { t } = useI18n();
  const issueText = useIssueText();
  // A row without copies is not printed, so it cannot stand in the way; the
  // number itself does not change the picture.
  const printed = request.rows.flatMap((row, index) => (row.copies > 0 ? [index] : []));
  const ask = useDebounced(
    JSON.stringify({
      ...request,
      start: 1,
      rows: (printed.length > 0 ? printed : [shown]).map((index) => ({
        ...request.rows[index],
        copies: 1,
      })),
      show: Math.max(printed.indexOf(shown), 0),
    }),
  );
  const asked = useMemo(() => JSON.parse(ask) as PrintRequest & { show: number }, [ask]);
  const preview = useQuery({
    queryKey: [...labelKeys.all, "preview", ask],
    queryFn: () => {
      const { show, ...body } = asked;
      return previewPrint(body, show);
    },
    placeholderData: keepPreviousData,
    retry: false,
  });
  const issues = preview.data?.issues ?? [];
  const titleOf = (index: number | null): string => {
    const id = index === null ? undefined : asked.rows[index];
    return (
      rows.find((row) => row.document_id === id?.document_id && row.row_id === id.row_id)?.title ??
      ""
    );
  };
  const showRow = (index: number | null): void => {
    const id = index === null ? undefined : asked.rows[index];
    const at = rows.findIndex(
      (row) => row.document_id === id?.document_id && row.row_id === id.row_id,
    );
    if (at >= 0) onShow(at);
  };
  const blocked = preview.isError || issues.some((issue) => issue.level === "error");
  const sorted = [...issues].sort((a, b) => a.level.localeCompare(b.level));
  return (
    <div className="flex min-w-0 flex-col justify-between gap-4">
      <div className="flex flex-col gap-3" aria-busy={preview.isFetching}>
        {preview.error !== null ? (
          <p role="alert" className="text-sm text-destructive">
            {preview.error.message}
          </p>
        ) : preview.data === undefined ? (
          <Skeleton className="h-48 w-full" />
        ) : (
          <>
            <LabelPicture preview={preview.data} />
            <HiddenFields names={preview.data.hidden} />
          </>
        )}
        {issues.length > 0 ? (
          <ul className="flex flex-col gap-1" aria-label={t("labels.print.problems")}>
            {sorted.slice(0, PROBLEMS_SHOWN).map((issue) => (
              <IssueLine
                key={`${issue.row ?? 0}:${issue.element}:${issue.code}`}
                level={issue.level}
              >
                {rows.length > 1 ? (
                  <button
                    type="button"
                    className="font-medium hover:underline"
                    onClick={() => showRow(issue.row)}
                  >
                    {titleOf(issue.row)}:
                  </button>
                ) : null}{" "}
                {issueText(issue)}
              </IssueLine>
            ))}
            {issues.length > PROBLEMS_SHOWN ? (
              <li className="text-sm text-muted-foreground">
                {t("labels.print.more_problems", { count: issues.length - PROBLEMS_SHOWN })}
              </li>
            ) : null}
          </ul>
        ) : null}
      </div>
      {children(blocked)}
    </div>
  );
}

function PrintJobButton({
  request,
  disabled,
  jobId,
  onJob,
}: {
  request: PrintRequest;
  disabled: boolean;
  jobId: string | null;
  onJob: (id: string) => void;
}): JSX.Element {
  const { t } = useI18n();
  const client = useQueryClient();
  const print = useMutation({
    mutationFn: () => startPrint(request),
    onSuccess: (job) => {
      onJob(job.id);
      void client.invalidateQueries({ queryKey: labelKeys.jobs });
    },
  });
  return (
    <div className="flex flex-col items-end gap-1">
      <KeepFocusButton disabled={disabled || print.isPending} onClick={() => print.mutate()}>
        <Printer className="size-4" aria-hidden="true" />
        {jobId === null ? t("labels.print.submit") : t("labels.print.again")}
      </KeepFocusButton>
      {print.error !== null ? (
        <p role="alert" className="text-sm text-destructive">
          {isAnonymizing(print.error) ? t("labels.error.anonymizing") : print.error.message}
        </p>
      ) : null}
    </div>
  );
}

const ended = (job: PrintJob | undefined): boolean =>
  job?.status === "done" || job?.status === "failed";

/** Asked once a second, this often; most prints take a few seconds. */
const MAX_POLLS = 90;

/** Follows the job and downloads the file once, as soon as it is there. */
function JobProgress({ jobId, onClose }: { jobId: string; onClose: () => void }): JSX.Element {
  const { t } = useI18n();
  const [polls, setPolls] = useState(0);
  const [maxPolls, setMaxPolls] = useState(MAX_POLLS);
  const job = useQuery({
    queryKey: [...labelKeys.all, "job", jobId],
    queryFn: async () => {
      setPolls((count) => count + 1);
      const current = await getJob(jobId);
      if (current.status === "done") await downloadJob(jobId);
      return current;
    },
    refetchInterval: (query) => (ended(query.state.data) || polls >= maxPolls ? false : 1000),
    refetchOnWindowFocus: false,
    staleTime: Infinity,
    retry: false,
  });
  const again = useMutation({ mutationFn: () => downloadJob(jobId) });
  const error = job.error ?? again.error;
  const status = job.data?.status ?? "queued";
  const { data } = job;
  const slow = polls >= maxPolls && !ended(data);
  return (
    <div className="flex items-center justify-between gap-4 rounded-md border border-border p-3">
      <p role="status" className="text-sm">
        {error !== null ? (
          <span className="text-destructive">{error.message}</span>
        ) : (
          t(`labels.print.progress.${slow ? "slow" : status}`)
        )}
        {data?.status === "failed" && data.error !== null
          ? ` ${t(`labels.jobs.error.${data.error}`)}`
          : null}
      </p>
      {slow ? (
        <div className="flex gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => {
              setMaxPolls(polls + MAX_POLLS);
              void job.refetch();
            }}
          >
            {t("labels.print.check_again")}
          </Button>
          <Button type="button" variant="outline" size="sm" onClick={onClose}>
            {t("labels.print.close")}
          </Button>
        </div>
      ) : null}
      {status === "done" ? (
        <div className="flex gap-2">
          <Button type="button" variant="outline" size="sm" onClick={() => again.mutate()}>
            <Download className="size-4" aria-hidden="true" />
            {t("labels.print.download")}
          </Button>
          <Button type="button" variant="outline" size="sm" onClick={onClose}>
            {t("labels.print.close")}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
