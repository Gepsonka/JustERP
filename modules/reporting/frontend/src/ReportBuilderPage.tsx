/**
 * Report builder page (issue #53): entity, fields, the filter DSL,
 * group by plus aggregates, sort and limit, with a live preview and
 * save into `reporting.Report`. The definition compiles server-side
 * through the generic list/aggregate path, so previews show exactly
 * what the caller may read.
 */
import { useState, type JSX } from "react";
import { useNavigate } from "react-router-dom";
import { Play, Save } from "lucide-react";
import { useI18n, useSessionStore } from "@justerp/engine";
import { Button, Input, Label, Textarea } from "@justerp/ui";
import { runBuilder, type ReportPayload } from "./reportingApi.js";
import { ReportResultTable } from "./ReportResultTable.js";

const MEASURES = ["count", "sum", "avg", "min", "max"] as const;

function parseList(raw: string): string[] {
  return raw
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

export function ReportBuilderPage(): JSX.Element {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [entity, setEntity] = useState("crm.Customer");
  const [fields, setFields] = useState("customer_name, status");
  const [filters, setFilters] = useState("");
  const [groupBy, setGroupBy] = useState("");
  const [measure, setMeasure] = useState<(typeof MEASURES)[number]>("count");
  const [measureField, setMeasureField] = useState("");
  const [limit, setLimit] = useState("100");
  const [title, setTitle] = useState("");
  const [payload, setPayload] = useState<ReportPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);

  function definition(): Record<string, unknown> {
    const parsedLimit = Number.parseInt(limit, 10);
    const body: Record<string, unknown> = {
      fields: parseList(fields),
      limit: Number.isFinite(parsedLimit) && parsedLimit > 0 ? parsedLimit : 100,
    };
    if (filters.trim() !== "") body.filters = JSON.parse(filters) as unknown;
    if (groupBy.trim() !== "") {
      body.group_by = groupBy.trim();
      body.measures = [
        measure === "count"
          ? { measure }
          : { measure, field: measureField.trim() === "" ? undefined : measureField.trim() },
      ];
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
      setError(err instanceof Error ? err.message : "Preview failed");
    } finally {
      setRunning(false);
    }
  }

  async function save(): Promise<void> {
    setError(null);
    const token = useSessionStore.getState().accessToken;
    const response = await fetch("/api/v1/resource/reporting.Report", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        ...(token ? { authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({
        title: title.trim(),
        kind: "builder",
        entity_key: entity.trim(),
        definition: definition(),
        allowed_roles: [],
      }),
    });
    if (!response.ok) {
      setError(`Save failed: HTTP ${response.status}`);
      return;
    }
    const body = (await response.json()) as { id?: string };
    if (typeof body.id === "string") navigate(`/reporting/view/${encodeURIComponent(body.id)}`);
  }

  return (
    <main aria-labelledby="builder-title" className="space-y-4 p-6">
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
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="builder-fields">{t("reporting.builder.fields")}</Label>
          <Input
            id="builder-fields"
            value={fields}
            onChange={(event) => setFields(event.target.value)}
            placeholder={t("reporting.builder.fields")}
          />
        </div>
        <div className="space-y-2 md:col-span-2">
          <Label htmlFor="builder-filters">{t("reporting.builder.filters")}</Label>
          <Textarea
            id="builder-filters"
            value={filters}
            onChange={(event) => setFilters(event.target.value)}
            placeholder={t("reporting.builder.filters")}
            rows={3}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="builder-group">{t("reporting.builder.group_by")}</Label>
          <Input
            id="builder-group"
            value={groupBy}
            onChange={(event) => setGroupBy(event.target.value)}
            placeholder={t("reporting.builder.group_by")}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="builder-measure">{t("reporting.builder.measures")}</Label>
          <div className="flex gap-2">
            <select
              id="builder-measure"
              aria-label={t("reporting.builder.measures")}
              value={measure}
              onChange={(event) => setMeasure(event.target.value as typeof measure)}
              className="rounded border px-2 py-1"
            >
              {MEASURES.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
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
        <Button variant="outline" onClick={save} disabled={title.trim() === ""}>
          <Save className="size-4" aria-hidden />
          {t("reporting.builder.save")}
        </Button>
      </div>
      {error !== null && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      {payload !== null && <ReportResultTable payload={payload} title={title} />}
    </main>
  );
}
