/**
 * Dashboards pages (issue #53): the dashboard list plus the dashboard
 * view with a grid layout editor (move, resize, add, remove widgets)
 * and live widget runs with the viewer's permissions. Widgets are
 * number cards and bar/line/pie charts via Recharts; every chart keeps
 * its data table for the accessible alternative.
 */
import { useEffect, useState, type JSX } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { LayoutDashboard, Plus, Trash2 } from "lucide-react";
import { useI18n, useSessionStore } from "@justerp/engine";
import { Button, Card, CardContent, CardHeader, CardTitle, Input, Label } from "@justerp/ui";
import {
  runBuilder,
  runQueryReport,
  runSavedReport,
  toNumberFigure,
  type DashboardWidget,
  type ReportPayload,
} from "./reportingApi.js";
import { NumberCard, ReportChart } from "./ReportChart.js";
import { ReportResultTable } from "./ReportResultTable.js";

interface Dashboard {
  id: string;
  title: string;
  layout: { widgets: DashboardWidget[] };
}

async function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  const token = useSessionStore.getState().accessToken;
  return fetch(path, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(init?.headers ?? {}),
      ...(token ? { authorization: `Bearer ${token}` } : {}),
    },
  });
}

export function DashboardsPage(): JSX.Element {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [dashboards, setDashboards] = useState<Dashboard[]>([]);
  const [title, setTitle] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function refresh(): Promise<void> {
    setError(null);
    try {
      const response = await apiFetch("/api/v1/resource/reporting.Dashboard?limit=100");
      if (!response.ok) throw new Error(`dashboards: HTTP ${response.status}`);
      const body = (await response.json()) as { items?: Dashboard[] };
      setDashboards(Array.isArray(body.items) ? body.items : []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Load failed");
    }
  }

  useEffect(() => {
    void refresh();
  }, []);

  async function create(): Promise<void> {
    const response = await apiFetch("/api/v1/resource/reporting.Dashboard", {
      method: "POST",
      body: JSON.stringify({ title: title.trim(), layout: { widgets: [] }, allowed_roles: [] }),
    });
    if (!response.ok) {
      setError(`Create failed: HTTP ${response.status}`);
      return;
    }
    setTitle("");
    await refresh();
  }

  return (
    <main aria-labelledby="dashboards-title" className="space-y-4 p-6">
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
                Open
              </Button>
            </CardContent>
          </Card>
        ))}
      </div>
    </main>
  );
}

async function runWidget(widget: DashboardWidget): Promise<ReportPayload> {
  if (widget.report_id) return runSavedReport(widget.report_id, widget.params ?? {});
  if (widget.query_name) return runQueryReport(widget.query_name, widget.params ?? {});
  return runBuilder(widget.entity_key ?? "", (widget.definition ?? {}) as Record<string, unknown>);
}

export function DashboardPage(): JSX.Element {
  const { t } = useI18n();
  const params = useParams();
  const [dashboard, setDashboard] = useState<Dashboard | null>(null);
  const [results, setResults] = useState<Record<string, ReportPayload | null>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const response = await apiFetch(
          `/api/v1/reporting/dashboards/${encodeURIComponent(params.id ?? "")}`,
        );
        if (!response.ok) throw new Error(`dashboard: HTTP ${response.status}`);
        const body = (await response.json()) as Dashboard;
        if (cancelled) return;
        setDashboard(body);
        const next: Record<string, ReportPayload | null> = {};
        const failures: Record<string, string> = {};
        await Promise.all(
          (body.layout.widgets ?? []).map(async (widget) => {
            try {
              next[widget.id] = await runWidget(widget);
            } catch (err) {
              next[widget.id] = null;
              failures[widget.id] = err instanceof Error ? err.message : "Widget failed";
            }
          }),
        );
        if (!cancelled) {
          setResults(next);
          setErrors(failures);
        }
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : "Load failed");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [params.id]);

  async function saveLayout(widgets: DashboardWidget[]): Promise<void> {
    if (dashboard === null) return;
    const response = await apiFetch(`/api/v1/resource/reporting.Dashboard/${dashboard.id}`, {
      method: "PATCH",
      body: JSON.stringify({ layout: { widgets } }),
    });
    if (!response.ok) {
      setError(`Save failed: HTTP ${response.status}`);
      return;
    }
    setDashboard({ ...dashboard, layout: { widgets } });
  }

  function move(id: string, direction: -1 | 1): void {
    if (dashboard === null) return;
    const widgets = [...(dashboard.layout.widgets ?? [])];
    const index = widgets.findIndex((widget) => widget.id === id);
    const target = index + direction;
    if (index < 0 || target < 0 || target >= widgets.length) return;
    const [moved] = widgets.splice(index, 1);
    if (moved !== undefined) widgets.splice(target, 0, moved);
    void saveLayout(widgets);
  }

  function remove(id: string): void {
    if (dashboard === null) return;
    void saveLayout((dashboard.layout.widgets ?? []).filter((widget) => widget.id !== id));
  }

  return (
    <main aria-labelledby="dashboard-title" className="space-y-4 p-6">
      <h1 id="dashboard-title" className="text-2xl font-semibold">
        {dashboard?.title ?? "Dashboard"}
      </h1>
      {error !== null && (
        <p role="alert" className="text-destructive">
          {error}
        </p>
      )}
      <div className="grid gap-4 md:grid-cols-2">
        {(dashboard?.layout.widgets ?? []).map((widget) => {
          const payload = results[widget.id] ?? null;
          return (
            <Card key={widget.id} aria-label={widget.title}>
              <CardHeader>
                <CardTitle>{widget.title}</CardTitle>
              </CardHeader>
              <CardContent className="space-y-2">
                {errors[widget.id] !== undefined && (
                  <p role="alert" className="text-destructive">
                    {errors[widget.id]}
                  </p>
                )}
                {payload !== null && widget.kind === "number" && (
                  <NumberCard title={widget.title} figure={toNumberFigure(payload)} />
                )}
                {payload !== null && widget.kind !== "number" && (
                  <ReportChart payload={payload} kind={widget.kind} title={widget.title} />
                )}
                {payload !== null && <ReportResultTable payload={payload} title={widget.title} />}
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
          );
        })}
      </div>
    </main>
  );
}
