/**
 * Import wizard (issue #52): choose file → map columns → review options and
 * dry-run validation → run with progress → result with error report.
 * Steps render as an `aria-current` stepper; the running and result steps
 * announce through a polite live region. A 403 (no create right) surfaces
 * inline because the client carries no rights signal.
 */
import { ApiError } from "@justerp/engine";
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
  missingRequiredFields,
  unmappedColumns,
  validationSummary,
} from "./mapping.js";
import {
  downloadImportErrors,
  usePreviewImport,
  useRunImport,
  saveDownloadedFile,
} from "./transfer.js";
import type { ImportPreview } from "./transferApi.js";

export interface ImportDialogProps {
  entity: string;
  entityLabel: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

type Step = "file" | "mapping" | "options" | "result";

const STEPS: { id: Step; label: string }[] = [
  { id: "file", label: "Choose file" },
  { id: "mapping", label: "Map columns" },
  { id: "options", label: "Review and run" },
  { id: "result", label: "Result" },
];

function errorMessage(error: unknown): string {
  if (error instanceof ApiError && error.isForbidden()) {
    return "You don't have permission to import into this list.";
  }
  return error instanceof Error ? error.message : "Import failed — please retry.";
}

export function ImportDialog({
  entity,
  entityLabel,
  open,
  onOpenChange,
}: ImportDialogProps): JSX.Element {
  const [step, setStep] = useState<Step>("file");
  const [fileName, setFileName] = useState<string>("");
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [overrides, setOverrides] = useState<Record<string, string | null>>({});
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
      setPreview(null);
      setOverrides({});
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
  const canRun = preview !== null && missing.length === 0;

  async function handleUpload(): Promise<void> {
    const file = fileInput.current?.files?.[0];
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
    if (file === undefined || file === null) return;
    setFileName(file.name);
    const result = await upload.mutateAsync(file);
    setPreview(result);
    setOverrides({});
    setStep("mapping");
  }

  async function handleRun(): Promise<void> {
    if (preview === null) return;
    await run.mutateAsync({
      jobId: preview.job.id,
      columnMapping: mapping,
      mode,
      keyField: mode === "update" ? keyField : "name",
      onMissing,
      onError,
      atomic,
    });
    setStep("result");
  }

  async function handleErrorReport(): Promise<void> {
    if (preview === null) return;
    setDownloading(true);
    setDownloadError(null);
    try {
      const file = await downloadImportErrors(entity, preview.job.id);
      const url = saveDownloadedFile(file.blob, file.filename);
      window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
    } catch (error) {
      setDownloadError(errorMessage(error));
    } finally {
      setDownloading(false);
    }
  }

  const summary = run.data?.summary;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-auto" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Import into {entityLabel}</DialogTitle>
          <DialogDescription>
            CSV or XLSX. Every row runs through the same validation and hooks as the API.
          </DialogDescription>
        </DialogHeader>

        <ol className="flex flex-wrap gap-2 text-sm" aria-label="Import progress">
          {STEPS.map((item, index) => (
            <li
              key={item.id}
              aria-current={item.id === step ? "step" : undefined}
              className={item.id === step ? "font-semibold" : "text-muted-foreground"}
            >
              {index + 1}. {item.label}
              {index < STEPS.length - 1 ? <span aria-hidden="true"> · </span> : null}
            </li>
          ))}
        </ol>

        {step === "file" ? (
          <div className="flex flex-col gap-3">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="import-file">Spreadsheet file</Label>
              <Input
                id="import-file"
                ref={fileInput}
                type="file"
                accept=".csv,.xlsx,.xls,.tsv,.tab,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
              />
              <p className="text-sm text-muted-foreground">
                CSV (UTF-8, comma/semicolon/tab) or XLSX, up to 10 MB and 10,000 rows.
              </p>
            </div>
            {upload.isError ? (
              <p role="alert" className="text-sm text-destructive">
                {errorMessage(upload.error)}
              </p>
            ) : null}
          </div>
        ) : null}

        {step === "mapping" && preview !== null ? (
          <div className="flex flex-col gap-3">
            <p className="text-sm text-muted-foreground" aria-live="polite">
              {fileName}: {preview.columns.length} column{preview.columns.length === 1 ? "" : "s"},{" "}
              {validationSummary(preview)}.
            </p>
            {missing.length > 0 ? (
              <p role="alert" className="text-sm text-destructive">
                Required {missing.length === 1 ? "field" : "fields"} without a column:{" "}
                {missing.map((field) => field.label).join(", ")}.
              </p>
            ) : null}
            {skipped.length > 0 ? (
              <p className="text-sm text-muted-foreground">Skipped: {skipped.join(", ")}.</p>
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
                      <SelectValue placeholder="Don't import" />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="__skip">Don&apos;t import</SelectItem>
                      {preview.fields.map((field) => (
                        <SelectItem key={field.name} value={field.name}>
                          {field.label}
                          {field.required ? " (required)" : ""}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              ))}
            </div>
            {preview.rows.some((row) => row.errors.length > 0) ? (
              <div className="flex flex-col gap-1">
                <h3 className="text-sm font-medium">Sample row problems</h3>
                <ul className="max-h-32 overflow-auto text-sm">
                  {preview.rows
                    .filter((row) => row.errors.length > 0)
                    .slice(0, 5)
                    .map((row) => (
                      <li key={row.row}>
                        Row {row.row}: {row.errors.map((problem) => problem.message).join("; ")}
                      </li>
                    ))}
                </ul>
              </div>
            ) : null}
          </div>
        ) : null}

        {step === "options" && preview !== null ? (
          <div className="flex flex-col gap-3">
            <fieldset className="flex flex-col gap-2">
              <legend className="text-sm font-medium">Mode</legend>
              <RadioGroup
                value={mode}
                onValueChange={(value) => setMode(value === "update" ? "update" : "create")}
                className="flex gap-4"
              >
                <div className="flex items-center gap-2">
                  <RadioGroupItem id="import-create" value="create" />
                  <Label htmlFor="import-create">Create only</Label>
                </div>
                <div className="flex items-center gap-2">
                  <RadioGroupItem id="import-update" value="update" />
                  <Label htmlFor="import-update">Update existing</Label>
                </div>
              </RadioGroup>
            </fieldset>

            {mode === "update" ? (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="import-key">Match records by</Label>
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
                  <Label htmlFor="import-on-missing">When nothing matches</Label>
                  <Select
                    value={onMissing}
                    onValueChange={(value) => setOnMissing(value === "create" ? "create" : "error")}
                  >
                    <SelectTrigger id="import-on-missing">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="error">Fail the row</SelectItem>
                      <SelectItem value="create">Create it</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
              </div>
            ) : null}

            <div className="flex flex-col gap-1.5">
              <Label htmlFor="import-on-error">When a row fails</Label>
              <Select
                value={onError}
                onValueChange={(value) => setOnError(value === "fail" ? "fail" : "collect")}
              >
                <SelectTrigger id="import-on-error">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="collect">Keep going, collect an error report</SelectItem>
                  <SelectItem value="fail">Stop the whole import</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="flex items-center gap-2">
              <Checkbox
                id="import-atomic"
                checked={atomic}
                onCheckedChange={(on) => setAtomic(on === true)}
              />
              <Label htmlFor="import-atomic">All or nothing (up to 1,000 rows)</Label>
            </div>

            <p className="text-sm text-muted-foreground" aria-live="polite">
              {validationSummary(preview)}.
            </p>
            {run.isError ? (
              <p role="alert" className="text-sm text-destructive">
                {errorMessage(run.error)}
              </p>
            ) : null}
          </div>
        ) : null}

        {step === "result" && summary !== undefined ? (
          <div aria-live="polite" className="flex flex-col gap-2">
            <p className="text-sm">
              {summary.created} created{mode === "update" ? `, ${summary.updated} updated` : ""},{" "}
              {summary.failed} failed, of {summary.total} rows.
            </p>
            {summary.truncated_report ? (
              <p role="note" className="text-sm text-muted-foreground">
                The error report keeps the first 1,000 failures — fix those and re-import the rest.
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
                  Download error report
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
            <Button type="button" onClick={() => void handleUpload()} disabled={upload.isPending}>
              {upload.isPending ? (
                <>
                  <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  Reading…
                </>
              ) : (
                <>
                  <Upload className="size-4" aria-hidden="true" />
                  Upload and preview
                </>
              )}
            </Button>
          ) : null}
          {step === "mapping" ? (
            <>
              <Button type="button" variant="outline" onClick={() => setStep("file")}>
                Back
              </Button>
              <Button type="button" onClick={() => setStep("options")}>
                Continue
              </Button>
            </>
          ) : null}
          {step === "options" ? (
            <>
              <Button type="button" variant="outline" onClick={() => setStep("mapping")}>
                Back
              </Button>
              <Button
                type="button"
                onClick={() => void handleRun()}
                disabled={!canRun || run.isPending}
              >
                {run.isPending ? (
                  <>
                    <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                    Importing…
                  </>
                ) : (
                  "Run import"
                )}
              </Button>
            </>
          ) : null}
          {step === "result" ? (
            <Button type="button" onClick={() => onOpenChange(false)}>
              Done
            </Button>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
