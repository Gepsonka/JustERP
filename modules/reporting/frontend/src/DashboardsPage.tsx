/**
 * Dashboards pages (issue #53): the dashboard list plus the dashboard
 * view. Widget data comes from `POST /dashboards/{id}/run`, which
 * validates the layout server-side and runs every widget with the
 * viewer's permissions; layout edits save through the generic API
 * with the document version (409 on a stale edit).
 */
import {
  callModuleRoute,
  isAnswerMissing,
  isRetryableConflict,
  isVersionConflict,
  postOnce,
  RepeatSafeUpdate,
  useI18n,
} from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle, Input, Label } from "@justerp/ui";
import { LayoutDashboard, Plus, Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type JSX } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { NumberCard, ReportChart, type ReportChartKind } from "./ReportChart.js";
import {
  apiFetch,
  toNumberFigure,
  type DashboardWidget,
  type ReportPayload,
} from "./reportingApi.js";
import { ReportResultTable } from "./ReportResultTable.js";

interface DashboardEntry {
  id: string;
  title: string;
}

interface Dashboard extends DashboardEntry {
  version?: number;
  layout: { widgets: DashboardWidget[] };
}

/**
 * The API answers a JSON field as text. A layout that can't be read is an
 * error, never an empty one: the next save would delete its widgets.
 */
function asDashboard(body: unknown): Dashboard {
  const { layout, ...rest } = body as Omit<Dashboard, "layout"> & { layout?: unknown };
  const read: unknown = typeof layout === "string" ? JSON.parse(layout) : layout;
  const widgets = (read as { widgets?: unknown } | null | undefined)?.widgets ?? [];
  if (typeof read !== "object" || read === null || !Array.isArray(widgets)) {
    throw new Error("Dashboard layout can't be read");
  }
  return { ...rest, layout: { widgets: widgets as DashboardWidget[] } };
}

/** Layout saves of one dashboard: after a lost answer the next one goes on from it. */
function layoutSavesOf(id: string): RepeatSafeUpdate<object, { version?: unknown }> {
  return new RepeatSafeUpdate((values, version, key) =>
    callModuleRoute(`/api/v1/resource/reporting.Dashboard/${encodeURIComponent(id)}`, {
      method: "PATCH",
      headers: { "Idempotency-Key": key },
      body: JSON.stringify({ ...values, version }),
    }),
  );
}

interface RenderedWidget {
  id: string;
  title: string;
  kind: string;
  result: ReportPayload | null;
  error: string | null;
}

export function DashboardsPage(): JSX.Element {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [dashboards, setDashboards] = useState<DashboardEntry[]>([]);
  const [title, setTitle] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function refresh(): Promise<void> {
    setError(null);
    try {
      const response = await apiFetch("/api/v1/resource/reporting.Dashboard?limit=100");
      if (!response.ok) throw new Error(`dashboards: HTTP ${response.status}`);
      const body = (await response.json()) as { items?: DashboardEntry[] };
      setDashboards(Array.isArray(body.items) ? body.items : []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Load failed");
    }
  }

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- pre-existing state sync from loaded data; deriving it during render changes when the draft resets
    void refresh();
  }, []);

  async function create(): Promise<void> {
    try {
      await postOnce("/api/v1/resource/reporting.Dashboard", {
        title: title.trim(),
        layout: { widgets: [] },
        allowed_roles: [],
      });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Create failed");
      return;
    }
    setTitle("");
    await refresh();
  }

  return (
    <div aria-labelledby="dashboards-title" className="space-y-4 p-6">
      <h1 id="dashboards-title" className="text-2xl font-semibold">
        {t("reporting.dashboards.title")}
      </h1>
      {error !== null && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      <form
        className="flex gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          void create();
        }}
      >
        <Label htmlFor="dashboard-title" className="sr-only">
          {t("reporting.dashboards.new")}
        </Label>
        <Input
          id="dashboard-title"
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          placeholder={t("reporting.dashboards.new")}
        />
        <Button type="submit" disabled={title.trim() === ""}>
          <Plus className="size-4" aria-hidden />
          {t("reporting.dashboards.new")}
        </Button>
      </form>
      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
        {dashboards.map((dashboard) => (
          <Card key={dashboard.id}>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <LayoutDashboard className="size-4" aria-hidden />
                {dashboard.title}
              </CardTitle>
            </CardHeader>
            <CardContent>
              <Button
                variant="outline"
                size="sm"
                onClick={() =>
                  void navigate(`/reporting/dashboards/${encodeURIComponent(dashboard.id)}`)
                }
              >
                {t("reporting.dashboards.open")}
              </Button>
            </CardContent>
          </Card>
        ))}
      </div>
    </div>
  );
}

const WIDGET_KINDS: ReportChartKind[] = ["bar", "line", "pie"];

export function DashboardPage(): JSX.Element {
  const { t } = useI18n();
  const params = useParams();
  const [dashboard, setDashboard] = useState<Dashboard | null>(null);
  const [rendered, setRendered] = useState<RenderedWidget[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newKind, setNewKind] = useState<"number" | ReportChartKind>("number");
  const [newSource, setNewSource] = useState<"report_id" | "query_name">("report_id");
  const [newRef, setNewRef] = useState("");
  // The widget being added keeps its id until it is stored: a repeated save may
  // find it in the layout already.
  const newId = useRef<string | null>(null);
  const layoutSaves = useMemo(() => layoutSavesOf(params.id ?? ""), [params.id]);

  async function load(id: string): Promise<void> {
    const response = await apiFetch(
      `/api/v1/resource/reporting.Dashboard/${encodeURIComponent(id)}`,
    );
    if (!response.ok) throw new Error(`dashboard: HTTP ${response.status}`);
    setDashboard(asDashboard(await response.json()));
    const run = await apiFetch(`/api/v1/reporting/dashboards/${encodeURIComponent(id)}/run`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    if (!run.ok) throw new Error(`dashboard run: HTTP ${run.status}`);
    const payload = (await run.json()) as { widgets?: RenderedWidget[] };
    setRendered(Array.isArray(payload.widgets) ? payload.widgets : []);
  }

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        setError(null);
        await load(params.id ?? "");
      } catch (err) {
        // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- `cancelled` is flipped by the effect cleanup; TypeScript narrows it to its initial value
        if (!cancelled) setError(err instanceof Error ? err.message : "Load failed");
      }
    })();
    return () => {
      cancelled = true;
    };
    // Reload when the dashboard id changes.
  }, [params.id]);

  /** Whether the layout is stored now. */
  async function saveLayout(widgets: DashboardWidget[]): Promise<boolean> {
    if (dashboard === null) return false;
    setSaving(true);
    setError(null);
    try {
      const saved = await layoutSaves.run({ layout: { widgets } }, dashboard.version ?? 0);
      setDashboard(asDashboard(saved));
      return true;
    } catch (err) {
      if (isVersionConflict(err)) {
        setError("Dashboard changed elsewhere — reloading.");
        layoutSaves.forget();
        await load(dashboard.id).catch(() => undefined);
      } else if (isAnswerMissing(err)) {
        setError(t("write.unanswered"));
      } else if (isRetryableConflict(err)) {
        setError(t("write.collided"));
      } else {
        setError(err instanceof Error ? err.message : "Save failed");
      }
      return false;
    } finally {
      setSaving(false);
    }
  }

  function move(id: string, direction: -1 | 1): void {
    if (dashboard === null) return;
    const widgets = [...dashboard.layout.widgets];
    const index = widgets.findIndex((widget) => widget.id === id);
    const target = index + direction;
    if (index < 0 || target < 0 || target >= widgets.length) return;
    const [moved] = widgets.splice(index, 1);
    if (moved !== undefined) widgets.splice(target, 0, moved);
    void saveLayout(widgets);
  }

  function remove(id: string): void {
    if (dashboard === null) return;
    void saveLayout(dashboard.layout.widgets.filter((widget) => widget.id !== id));
  }

  async function addWidget(): Promise<void> {
    if (dashboard === null || newTitle.trim() === "" || newRef.trim() === "") return;
    const widget: DashboardWidget = {
      id: newId.current ?? `w-${Date.now()}`,
      title: newTitle.trim(),
      kind: newKind,
      ...(newSource === "report_id" ? { report_id: newRef.trim() } : { query_name: newRef.trim() }),
      params: {},
    };
    newId.current = widget.id;
    const others = dashboard.layout.widgets.filter((stored) => stored.id !== widget.id);
    if (!(await saveLayout([...others, widget]))) return;
    newId.current = null;
    setNewTitle("");
    setNewRef("");
  }

  return (
    <div aria-labelledby="dashboard-title" className="space-y-4 p-6">
      <h1 id="dashboard-title" className="text-2xl font-semibold">
        {dashboard?.title ?? "Dashboard"}
      </h1>
      {error !== null && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      <form
        aria-label={t("reporting.dashboard.add_widget")}
        className="grid gap-2 md:grid-cols-5"
        onSubmit={(event) => {
          event.preventDefault();
          void addWidget();
        }}
      >
        <div className="space-y-1">
          <Label htmlFor="widget-title">{t("reporting.dashboard.widget_title")}</Label>
          <Input
            id="widget-title"
            value={newTitle}
            onChange={(event) => setNewTitle(event.target.value)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="widget-kind">{t("reporting.dashboard.widget_kind")}</Label>
          <select
            id="widget-kind"
            value={newKind}
            onChange={(event) => setNewKind(event.target.value as typeof newKind)}
            className="rounded border px-2 py-1"
          >
            <option value="number">{t("reporting.dashboard.kind_number")}</option>
            {WIDGET_KINDS.map((kind) => (
              <option key={kind} value={kind}>
                {t(`reporting.viewer.${kind}`)}
              </option>
            ))}
          </select>
        </div>
        <div className="space-y-1">
          <Label htmlFor="widget-source">{t("reporting.dashboard.widget_source")}</Label>
          <select
            id="widget-source"
            value={newSource}
            onChange={(event) => setNewSource(event.target.value as typeof newSource)}
            className="rounded border px-2 py-1"
          >
            <option value="report_id">{t("reporting.dashboard.source_report")}</option>
            <option value="query_name">{t("reporting.dashboard.source_query")}</option>
          </select>
        </div>
        <div className="space-y-1">
          <Label htmlFor="widget-ref">{t("reporting.dashboard.widget_ref")}</Label>
          <Input
            id="widget-ref"
            value={newRef}
            onChange={(event) => setNewRef(event.target.value)}
            placeholder={
              newSource === "report_id"
                ? t("reporting.dashboard.report_id_hint")
                : t("reporting.dashboard.query_name_hint")
            }
          />
        </div>
        <div className="flex items-end">
          <Button type="submit" disabled={saving || newTitle.trim() === "" || newRef.trim() === ""}>
            <Plus className="size-4" aria-hidden />
            {t("reporting.dashboard.add_widget")}
          </Button>
        </div>
      </form>
      <div className="grid gap-4 md:grid-cols-2">
        {rendered.map((widget) => (
          <Card key={widget.id}>
            <CardHeader>
              <CardTitle>{widget.title}</CardTitle>
            </CardHeader>
            <CardContent className="space-y-2">
              {widget.error !== null && (
                <p role="alert" className="text-destructive">
                  {widget.error}
                </p>
              )}
              {widget.result !== null && <WidgetBody widget={widget} />}
              <div className="flex gap-2" role="toolbar" aria-label={widget.title}>
                <Button variant="outline" size="sm" onClick={() => move(widget.id, -1)}>
                  {t("reporting.dashboard.move_up")}
                </Button>
                <Button variant="outline" size="sm" onClick={() => move(widget.id, 1)}>
                  {t("reporting.dashboard.move_down")}
                </Button>
                <Button variant="outline" size="sm" onClick={() => remove(widget.id)}>
                  <Trash2 className="size-4" aria-hidden />
                  {t("reporting.dashboard.remove")}
                </Button>
              </div>
            </CardContent>
          </Card>
        ))}
      </div>
    </div>
  );
}

/** One widget body: chart cards carry their own data table, so a second
 * full table only renders when the chart has no groups to plot. */
function WidgetBody({ widget }: { widget: RenderedWidget }): JSX.Element | null {
  const payload = widget.result;
  if (payload === null) return null;
  if (widget.kind === "number") {
    return <NumberCard title={widget.title} figure={toNumberFigure(payload)} />;
  }
  if ((payload.groups ?? []).length > 0) {
    return (
      <ReportChart payload={payload} kind={widget.kind as ReportChartKind} title={widget.title} />
    );
  }
  return <ReportResultTable payload={payload} title={widget.title} />;
}
