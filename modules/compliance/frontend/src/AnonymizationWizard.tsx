import { ApiError, formatDate, useI18n, useSessionStore } from "@justerp/engine";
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
  buttonVariants,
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
  recordName,
  type AnonymizationPreview,
  type AnonymizationRun,
  type AnonymizationScope,
  type KeptRecords,
} from "./complianceApi.js";
import { EntitiesLeftOut } from "./EntitiesLeftOut.js";
import { TenantAdminOnly } from "./TenantAdminOnly.js";

/** Says how many saved list filters went, because whoever saved them will miss them. */
function FiltersDeleted({ count = 0 }: { count?: number }): JSX.Element | null {
  const { t } = useI18n();
  return count > 0 ? <p>{t("compliance.anonymization.filters_deleted", { count })}</p> : null;
}

/** The files of switched-off modules, which a run does not reach. */
function FilesLeft({ modules }: { modules: string[] | undefined }): JSX.Element {
  const { t } = useI18n();
  return (
    <>
      {(modules ?? []).map((module) => (
        <span key={module} className="mt-2 block">
          {t("compliance.anonymization.files_left", {
            module: t(
              `compliance.anonymization.module.${module}` as "compliance.anonymization.module.reporting",
            ),
          })}
        </span>
      ))}
    </>
  );
}

/** Modules that are switched off, whose records the run does not reach. */
function ModulesOff({ modules }: { modules: string[] | undefined }): JSX.Element {
  const { t } = useI18n();
  return (
    <>
      {(modules ?? []).map((module) => (
        <span key={module} className="mt-2 block text-sm">
          {t("compliance.anonymization.module_off", {
            module: t(
              `compliance.anonymization.module.${module}` as "compliance.anonymization.module.invoicing",
            ),
          })}
        </span>
      ))}
    </>
  );
}

function keptCount(entities: Record<string, KeptRecords>): number {
  return Object.values(entities).reduce((total, counts) => total + (counts.kept_rows ?? 0), 0);
}

/** The records that stay as they were issued: which, until when and why. */
function Kept({ entities }: { entities: Record<string, KeptRecords> }): JSX.Element | null {
  const { t, language } = useI18n();
  const count = keptCount(entities);
  if (count === 0) return null;
  const named = Object.values(entities).flatMap((counts) => counts.kept ?? []);
  return (
    <div className="mt-2 text-sm">
      <p>{t("compliance.anonymization.kept", { count })}</p>
      <ul className="mt-1 list-disc ps-5">
        {named.map((record) => (
          <li key={record.id}>
            {t("compliance.anonymization.kept_row", {
              name: record.name,
              until: formatDate(record.until, language),
              reason: t(record.reason as "compliance.anonymization.kept"),
            })}
          </li>
        ))}
        {count > named.length ? (
          <li>{t("compliance.anonymization.kept_more", { count: count - named.length })}</li>
        ) : null}
      </ul>
    </div>
  );
}

/** What the run removes of deleted custom fields, personal or not. */
function DeletedValues({ preview }: { preview: AnonymizationPreview }): JSX.Element | null {
  const { t } = useI18n();
  const found = Object.values(preview.entities).flatMap((counts) =>
    Object.entries(counts.deleted_fields ?? {}),
  );
  if (found.length === 0) return null;
  return (
    <span className="mt-2 block">
      {t("compliance.anonymization.deleted_values", {
        count: found.reduce((total, [, count]) => total + count, 0),
        fields: [...new Set(found.map(([name]) => name))].join(", "),
      })}
    </span>
  );
}

function resultEntities(run: AnonymizationRun): Record<string, KeptRecords & { rows: number }> {
  return (
    (run.result as { entities?: Record<string, KeptRecords & { rows: number }> }).entities ?? {}
  );
}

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
  const [executing, setExecuting] = useState(false);
  // Which scope the page shows: an answer for an earlier one is dropped.
  const shown = useRef(0);
  const sent = useRef(false);
  const previewRef = useRef<HTMLDivElement>(null);

  const step = result !== null ? 3 : run !== null ? 2 : 1;
  const phraseMatches = run !== null && confirmation === (run.confirmation ?? "");

  useEffect(() => {
    if (run !== null) previewRef.current?.focus();
  }, [run]);

  /** The scope is no longer the previewed one: nothing of it stays. */
  function scopeChanged(): void {
    shown.current += 1;
    setRun(null);
    setResult(null);
    setConfirmation("");
    setError(null);
  }

  function currentScope(): AnonymizationScope {
    const scope: AnonymizationScope = {
      kind,
      entity: entity.trim(),
      include_attachments: includeAttachments,
    };
    if (documentId.trim().length > 0) scope.document_id = documentId.trim();
    if (filters.trim().length > 0) scope.filters = filters.trim();
    return scope;
  }

  async function preview(): Promise<void> {
    scopeChanged();
    const asked = shown.current;
    setBusy(true);
    try {
      const created = await createComplianceClient().previewAnonymization(currentScope());
      if (asked === shown.current) setRun(created);
    } catch (caught) {
      if (asked === shown.current) {
        setError(caught instanceof Error ? caught.message : String(caught));
      }
    } finally {
      setBusy(false);
    }
  }

  async function execute(): Promise<void> {
    if (run === null || sent.current) return;
    sent.current = true;
    setExecuting(true);
    setError(null);
    const client = createComplianceClient();
    const show = (finished: AnonymizationRun): void => {
      setResult(finished);
      setRun(null);
      setConfirmation("");
    };
    try {
      show(await client.executeAnonymization(run.id, confirmation, currentScope()));
    } catch (caught) {
      // A refusal is the server's answer. Without one, it may have run.
      const refused = caught instanceof ApiError && Math.floor(caught.status / 100) === 4;
      const now = refused ? null : await client.getRun(run.id).catch(() => null);
      if (now !== null && now.status !== "preview") show(now);
      else setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      sent.current = false;
      setExecuting(false);
    }
  }

  const status = result?.status ?? run?.status;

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
          {status === undefined
            ? ""
            : t(
                `compliance.anonymization.status.${status}` as "compliance.anonymization.status.done",
              )}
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
        {/* Nothing about the scope may move under a running execute. */}
        <fieldset disabled={executing} className="grid gap-3 sm:grid-cols-2">
          <div>
            <Label htmlFor="compliance-scope">{t("compliance.anonymization.scope")}</Label>
            <Select
              value={kind}
              onValueChange={(value) => {
                setKind(value as AnonymizationScope["kind"]);
                scopeChanged();
              }}
              disabled={executing}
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
              onChange={(event) => {
                setEntity(event.target.value);
                scopeChanged();
              }}
            />
          </div>
          <div>
            <Label htmlFor="compliance-document">{t("compliance.anonymization.document_id")}</Label>
            <Input
              id="compliance-document"
              value={documentId}
              placeholder={t("compliance.anonymization.document_id_placeholder")}
              onChange={(event) => {
                setDocumentId(event.target.value);
                scopeChanged();
              }}
            />
          </div>
          <div>
            <Label htmlFor="compliance-filters">{t("compliance.anonymization.filters")}</Label>
            <Input
              id="compliance-filters"
              value={filters}
              placeholder={t("compliance.anonymization.filters_placeholder")}
              onChange={(event) => {
                setFilters(event.target.value);
                scopeChanged();
              }}
            />
          </div>
        </fieldset>
        <Label className="mt-3 flex items-center gap-2 text-sm font-normal">
          <Checkbox
            checked={includeAttachments}
            disabled={executing}
            onCheckedChange={(checked) => {
              setIncludeAttachments(checked === true);
              scopeChanged();
            }}
          />
          {t("compliance.anonymization.include_attachments")}
        </Label>
        <div className="mt-3">
          <Button disabled={busy || executing} onClick={() => void preview()}>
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
            {run.record ? (
              <p className="mt-1 text-sm font-medium">
                {t("compliance.anonymization.record", { record: recordName(run.record) })}
              </p>
            ) : null}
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
            <Kept entities={run.preview.entities} />
            <ModulesOff modules={run.modules_off} />
            <p className="mt-2 text-sm">
              {t("compliance.anonymization.files_deleted")}
              <FilesLeft modules={run.files_left} />
              <EntitiesLeftOut entities={run.entities_left_out} />
              <DeletedValues preview={run.preview} />
            </p>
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
                  <Button variant="destructive" disabled={executing || !phraseMatches}>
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
                      <span className="mt-2 block">
                        {t("compliance.anonymization.files_deleted")}
                      </span>
                      <DeletedValues preview={run.preview} />
                      <EntitiesLeftOut entities={run.entities_left_out} />
                      {keptCount(run.preview.entities) > 0 ? (
                        <span className="mt-2 block">
                          {t("compliance.anonymization.kept_count", {
                            count: keptCount(run.preview.entities),
                          })}
                        </span>
                      ) : null}
                      <ModulesOff modules={run.modules_off} />
                      {run.record ? (
                        <span className="mt-2 block font-medium text-foreground">
                          {t("compliance.anonymization.record", {
                            record: recordName(run.record),
                          })}
                        </span>
                      ) : null}
                    </AlertDialogDescription>
                  </AlertDialogHeader>
                  <AlertDialogFooter>
                    <AlertDialogCancel>{t("compliance.dialog.cancel")}</AlertDialogCancel>
                    <AlertDialogAction
                      className={buttonVariants({ variant: "destructive" })}
                      onClick={() => void execute()}
                    >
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
            <p>
              {t("compliance.anonymization.result_status", {
                status: t(
                  `compliance.anonymization.status.${result.status}` as "compliance.anonymization.status.done",
                ),
              })}
            </p>
            <ul className="mt-1 list-disc ps-5">
              {Object.entries(resultEntities(result)).map(([name, counts]) => (
                <li key={name}>
                  {t("compliance.anonymization.result_row", { entity: name, rows: counts.rows })}
                </li>
              ))}
            </ul>
            <Kept entities={resultEntities(result)} />
            <ModulesOff modules={(result.result as { modules_off?: string[] }).modules_off} />
            <FiltersDeleted
              count={(result.result as { saved_filters_deleted?: number }).saved_filters_deleted}
            />
            <p>
              <FilesLeft modules={(result.result as { files_left?: string[] }).files_left} />
              <EntitiesLeftOut entities={result.result.entities_left_out} />
            </p>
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
  return (
    <TenantAdminOnly key={useSessionStore((state) => state.tenantId)}>
      <TenantAnonymizationWizard />
    </TenantAdminOnly>
  );
}
