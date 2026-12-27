/**
 * Report builder page (issue #53): entity, fields, a structured filter
 * editor (rows compiled to the existing filter DSL — no raw JSON),
 * group by plus aggregates, sort and limit, with a live preview and
 * save into `reporting.Report`. The definition compiles server-side
 * through the generic list/aggregate path, so previews show exactly
 * what the caller may read.
 */
import { useI18n } from "@justerp/engine";
import {
  Button,
  Input,
  Label,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@justerp/ui";
import { Play, Plus, Save, Trash2 } from "lucide-react";
import { useState, type JSX } from "react";
import { useNavigate } from "react-router-dom";
import { apiFetch, measureLabelsOf, runBuilder, type ReportPayload } from "./reportingApi.js";
import { ReportResultTable } from "./ReportResultTable.js";

const MEASURES = ["count", "sum", "avg", "min", "max"] as const;
const OPERATORS = ["=", "!=", "<", "<=", ">", ">=", "in"] as const;

interface FilterRow {
  field: string;
  op: string;
  value: string;
}

function parseList(raw: string): string[] {
  return raw
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

function parseScalar(raw: string): unknown {
  const trimmed = raw.trim();
  if (trimmed === "") return null;
  if (trimmed === "true") return true;
  if (trimmed === "false") return false;
  if (trimmed !== "" && !Number.isNaN(Number(trimmed))) return Number(trimmed);
  return trimmed;
}

export function ReportBuilderPage(): JSX.Element {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [entity, setEntity] = useState("");
  const [fields, setFields] = useState("");
  const [rows, setRows] = useState<FilterRow[]>([]);
  const [groupBy, setGroupBy] = useState("");
  const [measure, setMeasure] = useState<(typeof MEASURES)[number]>("count");
  const [measureField, setMeasureField] = useState("");
  const [limit, setLimit] = useState("");
  const [title, setTitle] = useState("");
  const [payload, setPayload] = useState<ReportPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [saving, setSaving] = useState(false);

  function definition(): Record<string, unknown> {
    if (entity.trim() === "") throw new Error(t("reporting.builder.entity_required"));
    const selected = parseList(fields);
    if (selected.length === 0) throw new Error(t("reporting.builder.fields_required"));
    const parsedLimit = Number.parseInt(limit, 10);
    const body: Record<string, unknown> = {
      fields: selected,
      // Without one the screen shows the first rows, and a file has them all.
      ...(Number.isFinite(parsedLimit) && parsedLimit > 0 ? { limit: parsedLimit } : {}),
    };
    const conditions = rows
      .filter((row) => row.field.trim() !== "")
      .map((row) => ({
        field: row.field.trim(),
        op: row.op,
        value: row.op === "in" ? parseList(row.value).map(parseScalar) : parseScalar(row.value),
      }));
    if (conditions.length === 1) body.filters = conditions[0];
    else if (conditions.length > 1) body.filters = { and: conditions };
    if (groupBy.trim() !== "") {
      body.group_by = groupBy.trim();
      body.measures = [measure === "count" ? { measure } : { measure, field: measureField.trim() }];
    }
    return body;
  }

  async function preview(): Promise<void> {
    setRunning(true);
    setError(null);
    try {
      setPayload(await runBuilder(entity.trim(), definition()));
    } catch (err) {
      setPayload(null);
      setError(err instanceof Error ? err.message : t("reporting.builder.preview_failed"));
    } finally {
      setRunning(false);
    }
  }

  async function save(): Promise<void> {
    setError(null);
    setSaving(true);
    try {
      const body = definition();
      if (title.trim() === "") throw new Error(t("reporting.builder.title_required"));
      const response = await apiFetch("/api/v1/resource/reporting.Report", {
        method: "POST",
        body: JSON.stringify({
          title: title.trim(),
          kind: "builder",
          entity_key: entity.trim(),
          definition: body,
          allowed_roles: [],
        }),
      });
      if (!response.ok)
        throw new Error(`${t("reporting.builder.save_failed")}: HTTP ${response.status}`);
      const created = (await response.json()) as { id?: string };
      if (typeof created.id === "string")
        void navigate(`/reporting/view/${encodeURIComponent(created.id)}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("reporting.builder.save_failed"));
    } finally {
      setSaving(false);
    }
  }

  function updateRow(index: number, patch: Partial<FilterRow>): void {
    setRows((previous) => previous.map((row, i) => (i === index ? { ...row, ...patch } : row)));
  }

  return (
    <div aria-labelledby="builder-title" className="space-y-4 p-6">
      <h1 id="builder-title" className="text-2xl font-semibold">
        {t("reporting.builder.title")}
      </h1>
      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-2">
          <Label htmlFor="builder-entity">{t("reporting.builder.entity")}</Label>
          <Input
            id="builder-entity"
            value={entity}
            onChange={(event) => setEntity(event.target.value)}
            placeholder={t("reporting.builder.entity_hint")}
            aria-required
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="builder-fields">{t("reporting.builder.fields")}</Label>
          <Input
            id="builder-fields"
            value={fields}
            onChange={(event) => setFields(event.target.value)}
            placeholder={t("reporting.builder.fields_hint")}
            aria-required
          />
        </div>
      </div>
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">{t("reporting.builder.filters")}</legend>
        {rows.map((row, index) => (
          // eslint-disable-next-line react/no-array-index-key -- positional list without a stable id; items are never reordered
          <div key={index} className="flex gap-2">
            <Input
              value={row.field}
              onChange={(event) => updateRow(index, { field: event.target.value })}
              placeholder={t("reporting.builder.filter_field")}
              aria-label={t("reporting.builder.filter_field")}
              className="flex-1"
            />
            <Select value={row.op} onValueChange={(value) => updateRow(index, { op: value })}>
              <SelectTrigger aria-label={t("reporting.builder.filter_op")}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {OPERATORS.map((op) => (
                  <SelectItem key={op} value={op}>
                    {op}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Input
              value={row.value}
              onChange={(event) => updateRow(index, { value: event.target.value })}
              placeholder={t("reporting.builder.filter_value")}
              aria-label={t("reporting.builder.filter_value")}
              className="flex-1"
            />
            <Button
              variant="outline"
              size="sm"
              onClick={() => setRows((previous) => previous.filter((_, i) => i !== index))}
              aria-label={t("reporting.builder.filter_remove")}
            >
              <Trash2 className="size-4" aria-hidden />
            </Button>
          </div>
        ))}
        <Button
          variant="outline"
          size="sm"
          onClick={() => setRows((previous) => [...previous, { field: "", op: "=", value: "" }])}
        >
          <Plus className="size-4" aria-hidden />
          {t("reporting.builder.filter_add")}
        </Button>
      </fieldset>
      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-2">
          <Label htmlFor="builder-group">{t("reporting.builder.group_by")}</Label>
          <Input
            id="builder-group"
            value={groupBy}
            onChange={(event) => setGroupBy(event.target.value)}
            placeholder={t("reporting.builder.group_by_hint")}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="builder-measure">{t("reporting.builder.measures")}</Label>
          <div className="flex gap-2">
            <Select value={measure} onValueChange={(value) => setMeasure(value as typeof measure)}>
              <SelectTrigger id="builder-measure">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {MEASURES.map((item) => (
                  <SelectItem key={item} value={item}>
                    {item}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Input
              value={measureField}
              onChange={(event) => setMeasureField(event.target.value)}
              placeholder={t("reporting.builder.measure_field")}
              aria-label={t("reporting.builder.measure_field")}
            />
          </div>
        </div>
        <div className="space-y-2">
          <Label htmlFor="builder-limit">{t("reporting.builder.limit")}</Label>
          <Input
            id="builder-limit"
            value={limit}
            onChange={(event) => setLimit(event.target.value)}
            inputMode="numeric"
            placeholder={t("reporting.builder.limit_hint")}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="builder-title">{t("reporting.builder.report_title")}</Label>
          <Input
            id="builder-title"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
          />
        </div>
      </div>
      <div className="flex gap-2">
        <Button onClick={preview} disabled={running}>
          <Play className="size-4" aria-hidden />
          {t("reporting.builder.preview")}
        </Button>
        <Button variant="outline" onClick={save} disabled={saving}>
          <Save className="size-4" aria-hidden />
          {t("reporting.builder.save")}
        </Button>
      </div>
      {error !== null && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {payload !== null && (
        <ReportResultTable
          payload={payload}
          title={title}
          measureLabels={measureLabelsOf(payload)}
        />
      )}
    </div>
  );
}
