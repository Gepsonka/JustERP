import { useI18n, useSessionStore } from "@justerp/engine";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Checkbox,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@justerp/ui";
import { ShieldAlert } from "lucide-react";
import { useEffect, useRef, useState, type JSX } from "react";
import {
  createComplianceClient,
  type AnonymizationRun,
  type AnonymizationScope,
} from "./complianceApi.js";

function TenantAnonymizationWizard(): JSX.Element {
  const { t } = useI18n();
  const [kind, setKind] = useState<AnonymizationScope["kind"]>("document");
  const [entity, setEntity] = useState("");
  const [documentId, setDocumentId] = useState("");
  const [filters, setFilters] = useState("");
  const [includeAttachments, setIncludeAttachments] = useState(false);
  const [confirmation, setConfirmation] = useState("");
  const [run, setRun] = useState<AnonymizationRun | null>(null);
  const [result, setResult] = useState<AnonymizationRun | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const previewRef = useRef<HTMLDivElement>(null);

  const step = result !== null ? 3 : run !== null ? 2 : 1;
  const phraseMatches = run !== null && confirmation === (run.confirmation ?? "");

  useEffect(() => {
    if (run !== null) previewRef.current?.focus();
  }, [run]);

  async function preview(): Promise<void> {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const scope: AnonymizationScope = {
        kind,
        entity: entity.trim(),
        include_attachments: includeAttachments,
      };
      if (documentId.trim().length > 0) scope.document_id = documentId.trim();
      if (filters.trim().length > 0) scope.filters = filters.trim();
      const created = await createComplianceClient().previewAnonymization(scope);
      setRun(created);
      setConfirmation("");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  }

  async function execute(): Promise<void> {
    if (run === null) return;
    setBusy(true);
    setError(null);
    try {
      const finished = await createComplianceClient().executeAnonymization(run.id, confirmation);
      setResult(finished);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-[15px]">
          <ShieldAlert aria-hidden className="size-4" />
          {t("compliance.anonymization.title")}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div aria-live="polite" role="status" className="sr-only">
          {result?.status ?? run?.status ?? ""}
        </div>
        <ol className="mb-4 flex gap-4 text-sm" aria-label={t("compliance.wizard.steps")}>
          {[1, 2, 3].map((number) => (
            <li
              key={number}
              aria-current={step === number ? "step" : undefined}
              className={step === number ? "font-semibold" : "text-muted-foreground"}
            >
              {t(`compliance.wizard.step${number}` as "compliance.wizard.step1")}
            </li>
          ))}
        </ol>
        {error ? (
          <p role="alert" className="mb-2 text-sm text-destructive">
            {error}
          </p>
        ) : null}
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <Label htmlFor="compliance-scope">{t("compliance.anonymization.scope")}</Label>
            <Select
              value={kind}
              onValueChange={(value) => setKind(value as AnonymizationScope["kind"])}
            >
              <SelectTrigger id="compliance-scope">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="document">
                  {t("compliance.anonymization.scope.document")}
                </SelectItem>
                <SelectItem value="entity">{t("compliance.anonymization.scope.entity")}</SelectItem>
                <SelectItem value="subject">
                  {t("compliance.anonymization.scope.subject")}
                </SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div>
            <Label htmlFor="compliance-entity">{t("compliance.anonymization.entity")}</Label>
            <Input
              id="compliance-entity"
              value={entity}
              placeholder={t("compliance.anonymization.entity_placeholder")}
              onChange={(event) => setEntity(event.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="compliance-document">{t("compliance.anonymization.document_id")}</Label>
            <Input
              id="compliance-document"
              value={documentId}
              placeholder={t("compliance.anonymization.document_id_placeholder")}
              onChange={(event) => setDocumentId(event.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="compliance-filters">{t("compliance.anonymization.filters")}</Label>
            <Input
              id="compliance-filters"
              value={filters}
              placeholder={t("compliance.anonymization.filters_placeholder")}
              onChange={(event) => setFilters(event.target.value)}
            />
          </div>
        </div>
        <Label className="mt-3 flex items-center gap-2 text-sm font-normal">
          <Checkbox
            checked={includeAttachments}
            onCheckedChange={(checked) => setIncludeAttachments(checked === true)}
          />
          {t("compliance.anonymization.include_attachments")}
        </Label>
        <div className="mt-3">
          <Button disabled={busy} onClick={() => void preview()}>
            {t("compliance.anonymization.preview")}
          </Button>
        </div>
        {run !== null ? (
          <div
            ref={previewRef}
            tabIndex={-1}
            role="region"
            className="mt-4 rounded border p-3 outline-none"
            aria-label={t("compliance.anonymization.preview_result")}
          >
            <p className="text-sm">
              {t("compliance.anonymization.preview_summary", {
                rows: run.preview.total_rows,
                entities: Object.keys(run.preview.entities).length,
              })}
            </p>
            <ul className="mt-1 list-disc ps-5 text-sm">
              {Object.entries(run.preview.entities).map(([name, counts]) => (
                <li key={name}>
                  {t("compliance.anonymization.preview_row", {
                    entity: name,
                    rows: counts.rows,
                    fields: Object.keys(counts.fields).length,
                  })}
                </li>
              ))}
            </ul>
            <div className="mt-3">
              <Label htmlFor="compliance-confirmation">
                {t("compliance.anonymization.confirmation", { phrase: run.confirmation ?? "" })}
              </Label>
              <Input
                id="compliance-confirmation"
                value={confirmation}
                autoComplete="off"
                onChange={(event) => setConfirmation(event.target.value)}
              />
            </div>
            <div className="mt-3">
              <AlertDialog>
                <AlertDialogTrigger asChild>
                  <Button variant="destructive" disabled={busy || !phraseMatches}>
                    {t("compliance.anonymization.execute")}
                  </Button>
                </AlertDialogTrigger>
                <AlertDialogContent>
                  <AlertDialogHeader>
                    <AlertDialogTitle>
                      {t("compliance.anonymization.execute_title")}
                    </AlertDialogTitle>
                    <AlertDialogDescription>
                      {t("compliance.anonymization.execute_description", {
                        rows: run.preview.total_rows,
                      })}
                    </AlertDialogDescription>
                  </AlertDialogHeader>
                  <AlertDialogFooter>
                    <AlertDialogCancel>{t("compliance.dialog.cancel")}</AlertDialogCancel>
                    <AlertDialogAction onClick={() => void execute()}>
                      {t("compliance.anonymization.execute_confirm")}
                    </AlertDialogAction>
                  </AlertDialogFooter>
                </AlertDialogContent>
              </AlertDialog>
            </div>
          </div>
        ) : null}
        {result !== null ? (
          <div
            role="region"
            className="mt-4 rounded border p-3 text-sm"
            aria-label={t("compliance.anonymization.result")}
          >
            <p>{t("compliance.anonymization.result_status", { status: result.status })}</p>
            <ul className="mt-1 list-disc ps-5">
              {Object.entries(
                (result.result as { entities?: Record<string, { rows: number }> }).entities ?? {},
              ).map(([name, counts]) => (
                <li key={name}>
                  {t("compliance.anonymization.result_row", { entity: name, rows: counts.rows })}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}

/**
 * Anonymization wizard for Administration / Compliance (issue #71).
 *
 * Three steps — scope, dry-run preview (counts per entity and field),
 * execute behind the typed confirmation shown with the preview. Execute
 * is irreversible: the service replaces every previewed value with a
 * fixed marker and scrubs the audit diffs, and every run is audited.
 * The preview step moves focus to itself and a live region announces
 * progress from the start, so assistive technology follows along.
 */
export function AnonymizationWizard(): JSX.Element {
  // What the page loaded belongs to one tenant: a switch starts it over.
  return <TenantAnonymizationWizard key={useSessionStore((state) => state.tenantId)} />;
}
