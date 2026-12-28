/**
 * Import wizard (issue #52): choose file → map columns → review options and
 * dry-run validation → run with progress → result with error report.
 * Steps render as an `aria-current` stepper; the running and result steps
 * announce through a polite live region. A right lost while the wizard is
 * open surfaces inline.
 */
import { ApiError, saveFile, useI18n, type I18nContextValue } from "@justerp/engine";
import {
  Button,
  Checkbox,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Input,
  Label,
  RadioGroup,
  RadioGroupItem,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@justerp/ui";
import { Download, Loader2, Upload } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type JSX } from "react";
import {
  applyMappingOverrides,
  isUnderstood,
  missingRequiredFields,
  unmappedColumns,
  validationSummary,
} from "./mapping.js";
import { ReadingSettings } from "./ReadingSettings.js";
import {
  downloadImportErrors,
  downloadProblem,
  isAnonymizing,
  useMappedPreview,
  usePreviewImport,
  useRunImport,
} from "./transfer.js";
import type { ChosenWriting, ImportPreview } from "./transferApi.js";

export interface ImportDialogProps {
  entity: string;
  entityLabel: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

type Step = "file" | "mapping" | "options" | "result";

const AS_SUGGESTED: ChosenWriting = { decimalSign: null, dateOrder: null };

const STEPS: Step[] = ["file", "mapping", "options", "result"];

function errorMessage(error: unknown, t: I18nContextValue["t"]): string {
  if (error instanceof ApiError && error.isForbidden()) return t("import_export.import.forbidden");
  if (error instanceof ApiError && error.status === 404) return t("import_export.import.gone");
  if (isAnonymizing(error)) return t("import_export.anonymizing");
  if (!(error instanceof ApiError)) return t("files.request_failed");
  return error.status >= 500 ? t("import_export.import.failed") : error.message;
}

/** Whether the same request may work the next time. */
function isPassing(error: unknown): boolean {
  return !(error instanceof ApiError) || error.status >= 500;
}

export function ImportDialog({
  entity,
  entityLabel,
  open,
  onOpenChange,
}: ImportDialogProps): JSX.Element {
  const { t } = useI18n();
  const [step, setStep] = useState<Step>("file");
  const [fileName, setFileName] = useState<string>("");
  const [noFile, setNoFile] = useState(false);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [overrides, setOverrides] = useState<Record<string, string | null>>({});
  const [writing, setWriting] = useState<ChosenWriting>(AS_SUGGESTED);
  const [mode, setMode] = useState<"create" | "update">("create");
  const [keyField, setKeyField] = useState<string>("name");
  const [onMissing, setOnMissing] = useState<"create" | "error">("error");
  const [onError, setOnError] = useState<"collect" | "fail">("collect");
  const [atomic, setAtomic] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);
  const fileInput = useRef<HTMLInputElement | null>(null);
  const upload = usePreviewImport(entity);
  const run = useRunImport(entity);

  useEffect(() => {
    if (open) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
      setStep("file");
      setFileName("");
      setNoFile(false);
      setPreview(null);
      setOverrides({});
      setWriting(AS_SUGGESTED);
      setMode("create");
      setKeyField("name");
      setOnMissing("error");
      setOnError("collect");
      setAtomic(false);
      setDownloadError(null);
      setDownloading(false);
      upload.reset();
      run.reset();
    }
    // Reset only on open transitions.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const mapping = useMemo(
    () => (preview === null ? {} : applyMappingOverrides(preview.suggested_mapping, overrides)),
    [preview, overrides],
  );
  const skipped = useMemo(() => unmappedColumns(mapping), [mapping]);
  const missing = useMemo(
    () => (preview === null ? [] : missingRequiredFields(mapping, preview.fields)),
    [preview, mapping],
  );
  const mapped = useMappedPreview(entity, preview, mapping, writing);
  const understood = mapped.settled && mapped.data !== null && isUnderstood(mapped.data.reading);
  /** Then nothing on this page helps but another file, or leaving a column out. */
  const contradicts = (mapped.data?.reading.contradictions.length ?? 0) > 0;
  const canRun = preview !== null && missing.length === 0 && understood;

  function handleUpload(): void {
    const file = fileInput.current?.files?.[0];
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
    if (file === undefined || file === null) {
      setNoFile(true);
      return;
    }
    setNoFile(false);
    setFileName(file.name);
    upload.mutate(file, {
      onSuccess: (result) => {
        setPreview(result);
        setOverrides({});
        setWriting(AS_SUGGESTED);
        setStep("mapping");
      },
    });
  }

  function handleRun(): void {
    if (preview === null || mapped.data === null) return;
    const { decimal_sign, date_order } = mapped.data.reading;
    run.mutate(
      {
        jobId: preview.job.id,
        columnMapping: mapping,
        decimalSign: decimal_sign.value,
        dateOrder: date_order.value,
        mode,
        keyField: mode === "update" ? keyField : "name",
        onMissing,
        onError,
        atomic,
      },
      { onSuccess: () => setStep("result") },
    );
  }

  async function handleErrorReport(): Promise<void> {
    if (preview === null) return;
    setDownloading(true);
    setDownloadError(null);
    try {
      const file = await downloadImportErrors(entity, preview.job.id);
      saveFile(file.blob, file.filename);
    } catch (error) {
      setDownloadError(downloadProblem(error, t, (caught) => errorMessage(caught, t)));
    } finally {
      setDownloading(false);
    }
  }

  const summary = run.data?.summary;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-auto" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>{t("import_export.import.title", { entity: entityLabel })}</DialogTitle>
          <DialogDescription>{t("import_export.import.description")}</DialogDescription>
        </DialogHeader>

        <ol
          className="flex flex-wrap gap-2 text-sm"
          aria-label={t("import_export.import.progress")}
        >
          {STEPS.map((item, index) => (
            <li
              key={item}
              aria-current={item === step ? "step" : undefined}
              className={item === step ? "font-semibold" : "text-muted-foreground"}
            >
              {index + 1}. {t(`import_export.import.step.${item}`)}
              {index < STEPS.length - 1 ? <span aria-hidden="true"> · </span> : null}
            </li>
          ))}
        </ol>

        {step === "file" ? (
          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="import-file">{t("import_export.import.file")}</Label>
              <Input
                id="import-file"
                ref={fileInput}
                type="file"
                aria-invalid={noFile}
                aria-describedby={noFile ? "import-no-file import-limits" : "import-limits"}
                onChange={() => setNoFile(false)}
                accept=".csv,.xlsx,.xls,.tsv,.tab,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
              />
              <p id="import-limits" className="text-sm text-muted-foreground">
                {t("import_export.import.limits")}
              </p>
            </div>
            {noFile ? (
              <p id="import-no-file" role="alert" className="text-sm text-destructive">
                {t("import_export.import.no_file")}
              </p>
            ) : null}
            {upload.isError ? (
              <p role="alert" className="text-sm text-destructive">
                {errorMessage(upload.error, t)}
              </p>
            ) : null}
          </div>
        ) : null}

        {step === "mapping" && preview !== null && mapped.data !== null ? (
          <div className="flex min-w-0 flex-col gap-3 [overflow-wrap:anywhere]">
            <p className="text-sm text-muted-foreground" aria-live="polite">
              {t("import_export.import.read", {
                file: fileName,
                count: preview.columns.length,
              })}{" "}
              {contradicts || !mapped.settled ? null : validationSummary(mapped.data, t)}
            </p>
            {missing.length > 0 ? (
              <p role="alert" className="text-sm text-destructive">
                {t("import_export.import.missing", {
                  count: missing.length,
                  fields: missing.map((field) => field.label).join(", "),
                })}
              </p>
            ) : null}
            {skipped.length > 0 ? (
              <p className="text-sm text-muted-foreground">
                {t("import_export.import.skipped", { columns: skipped.join(", ") })}
              </p>
            ) : null}
            <div className="flex max-h-56 flex-col gap-2 overflow-auto">
              {preview.columns.map((column) => (
                <div key={column} className="flex flex-col gap-1.5">
                  <Label htmlFor={`import-map-${column}`}>{column}</Label>
                  <Select
                    value={mapping[column] ?? "__skip"}
                    onValueChange={(value) =>
                      setOverrides((previous) => ({
                        ...previous,
                        [column]: value === "__skip" ? null : value,
                      }))
                    }
                  >
                    <SelectTrigger id={`import-map-${column}`}>
                      <SelectValue placeholder={t("import_export.import.skip")} />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="__skip">{t("import_export.import.skip")}</SelectItem>
                      {preview.fields.map((field) => (
                        <SelectItem key={field.name} value={field.name}>
                          {field.required
                            ? t("import_export.import.required_field", { field: field.label })
                            : field.label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              ))}
            </div>
            {mapped.error !== null ? (
              <div className="flex flex-col items-start gap-2">
                <p role="alert" className="text-sm text-destructive">
                  {isPassing(mapped.error)
                    ? t("import_export.import.reading.failed")
                    : errorMessage(mapped.error, t)}
                </p>
                {isPassing(mapped.error) ? (
                  <Button type="button" variant="outline" size="sm" onClick={mapped.retry}>
                    {t("import_export.import.reading.again")}
                  </Button>
                ) : null}
              </div>
            ) : null}
            <ReadingSettings
              reading={mapped.data.reading}
              chosen={writing}
              state={mapped.settled ? "read" : mapped.error === null ? "loading" : "failed"}
              onChoose={(chosen) => setWriting((previous) => ({ ...previous, ...chosen }))}
            />
            {!contradicts &&
            mapped.settled &&
            mapped.data.rows.some((row) => row.errors.length > 0) ? (
              <div className="flex flex-col gap-1">
                <h3 className="text-sm font-medium">{t("import_export.import.problems")}</h3>
                <ul className="max-h-32 overflow-auto text-sm">
                  {mapped.data.rows
                    .filter((row) => row.errors.length > 0)
                    .slice(0, 5)
                    .map((row) => (
                      <li key={row.row}>
                        {t("import_export.import.row", { row: row.row })}{" "}
                        {row.errors.map((problem) => problem.message).join("; ")}
                      </li>
                    ))}
                </ul>
              </div>
            ) : null}
          </div>
        ) : null}

        {step === "options" && preview !== null && mapped.data !== null ? (
          <div className="flex flex-col gap-3">
            <fieldset className="flex flex-col gap-2">
              <legend className="text-sm font-medium">{t("import_export.import.mode")}</legend>
              <RadioGroup
                value={mode}
                onValueChange={(value) => setMode(value === "update" ? "update" : "create")}
                className="flex gap-4"
              >
                <div className="flex items-center gap-2">
                  <RadioGroupItem id="import-create" value="create" />
                  <Label htmlFor="import-create">{t("import_export.import.mode.create")}</Label>
                </div>
                <div className="flex items-center gap-2">
                  <RadioGroupItem id="import-update" value="update" />
                  <Label htmlFor="import-update">{t("import_export.import.mode.update")}</Label>
                </div>
              </RadioGroup>
            </fieldset>

            {mode === "update" ? (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="import-key">{t("import_export.import.key")}</Label>
                <Select value={keyField} onValueChange={setKeyField}>
                  <SelectTrigger id="import-key">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {preview.fields.map((field) => (
                      <SelectItem key={field.name} value={field.name}>
                        {field.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="import-on-missing">{t("import_export.import.on_missing")}</Label>
                  <Select
                    value={onMissing}
                    onValueChange={(value) => setOnMissing(value === "create" ? "create" : "error")}
                  >
                    <SelectTrigger id="import-on-missing">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="error">
                        {t("import_export.import.on_missing.error")}
                      </SelectItem>
                      <SelectItem value="create">
                        {t("import_export.import.on_missing.create")}
                      </SelectItem>
                    </SelectContent>
                  </Select>
                </div>
              </div>
            ) : null}

            <div className="flex flex-col gap-1.5">
              <Label htmlFor="import-on-error">{t("import_export.import.on_error")}</Label>
              <Select
                value={onError}
                onValueChange={(value) => setOnError(value === "fail" ? "fail" : "collect")}
              >
                <SelectTrigger id="import-on-error">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="collect">
                    {t("import_export.import.on_error.collect")}
                  </SelectItem>
                  <SelectItem value="fail">{t("import_export.import.on_error.fail")}</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="flex items-center gap-2">
              <Checkbox
                id="import-atomic"
                checked={atomic}
                onCheckedChange={(on) => setAtomic(on === true)}
              />
              <Label htmlFor="import-atomic">{t("import_export.import.atomic")}</Label>
            </div>

            <p className="text-sm text-muted-foreground" aria-live="polite">
              {validationSummary(mapped.data, t)}
            </p>
            {run.isError ? (
              <p role="alert" className="text-sm text-destructive">
                {errorMessage(run.error, t)}
              </p>
            ) : null}
          </div>
        ) : null}

        {step === "result" && summary !== undefined ? (
          <div aria-live="polite" className="flex flex-col gap-2">
            <p className="text-sm">
              {t(
                mode === "update"
                  ? "import_export.import.result_update"
                  : "import_export.import.result_create",
                {
                  created: summary.created,
                  updated: summary.updated,
                  failed: summary.failed,
                  total: summary.total,
                },
              )}
            </p>
            {summary.truncated_report ? (
              <p role="note" className="text-sm text-muted-foreground">
                {t("import_export.import.report_truncated")}
              </p>
            ) : null}
            {run.data?.has_error_report ? (
              <div className="flex flex-col gap-1">
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => void handleErrorReport()}
                  disabled={downloading}
                >
                  {downloading ? (
                    <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  ) : (
                    <Download className="size-4" aria-hidden="true" />
                  )}
                  {t("import_export.import.report")}
                </Button>
                {downloadError !== null ? (
                  <p role="alert" className="text-sm text-destructive">
                    {downloadError}
                  </p>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}

        <DialogFooter>
          {step === "file" ? (
            <Button type="button" onClick={handleUpload} disabled={upload.isPending}>
              {upload.isPending ? (
                <>
                  <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  {t("import_export.import.reading")}
                </>
              ) : (
                <>
                  <Upload className="size-4" aria-hidden="true" />
                  {t("import_export.import.upload")}
                </>
              )}
            </Button>
          ) : null}
          {step === "mapping" ? (
            <>
              <Button type="button" variant="outline" onClick={() => setStep("file")}>
                {t("import_export.import.back")}
              </Button>
              <Button type="button" onClick={() => setStep("options")} disabled={!understood}>
                {t("import_export.import.continue")}
              </Button>
            </>
          ) : null}
          {step === "options" ? (
            <>
              <Button type="button" variant="outline" onClick={() => setStep("mapping")}>
                {t("import_export.import.back")}
              </Button>
              <Button type="button" onClick={handleRun} disabled={!canRun || run.isPending}>
                {run.isPending ? (
                  <>
                    <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                    {t("import_export.import.running")}
                  </>
                ) : (
                  t("import_export.import.run")
                )}
              </Button>
            </>
          ) : null}
          {step === "result" ? (
            <Button type="button" onClick={() => onOpenChange(false)}>
              {t("import_export.import.done")}
            </Button>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
