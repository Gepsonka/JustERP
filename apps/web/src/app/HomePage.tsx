/**
 * Home page: the `/` landing and the rail's Home entry.
 *
 * A heading, "{t("home.apps_title")}" tiles from the navigation response (icons via the
 * shared `Icon` component), and up to two chart cards for entities the
 * caller can read that expose a groupable `select` field, fed by the
 * generic aggregate endpoint. Every number on screen comes from that
 * endpoint — no invented data, no placeholders: entities without readable
 * groups settle to a calm empty state instead of a chart. Below them stand
 * the cards modules add through the `app.dashboard.widgets` slot.
 */
import { Slot, useI18n } from "@justerp/engine";
import {
  LazyBarChartCard,
  LazyDonutChartCard,
  Skeleton,
  Icon,
  ErrorBoundary,
  type ChartDatum,
} from "@justerp/ui";
import { ChartColumn, LayoutGrid } from "lucide-react";
import * as React from "react";
import type { JSX } from "react";
import { Link } from "react-router-dom";
import { useAggregate } from "../engine/aggregate.js";
import { useEntityMeta } from "../engine/metadata.js";
import { useNavigation } from "../engine/navigation.js";
import { reportError } from "./reportError.js";

/** Navigation entries that address an entity list page (`/app/{entity}`). */
export function entityCandidates(paths: string[]): string[] {
  return paths
    .filter((path) => path.startsWith("/app/"))
    .map((path) => path.slice("/app/".length))
    .filter((entity) => entity !== "" && !entity.includes("/"));
}

/** First readable groupable field: the aggregate endpoint whitelists `select`. */
export function groupableField(
  fields: { name: string; type: string; label?: string }[] | undefined,
): { name: string; label: string } | null {
  const found = (fields ?? []).find((field) => field.type === "select");
  if (found === undefined) return null;
  return { name: found.name, label: found.label ?? found.name };
}

interface EntityChartProps {
  entity: string;
  onSettled: (entity: string, hasData: boolean) => void;
}

/**
 * One candidate chart: metadata names the groupable field, the aggregate
 * endpoint feeds it. Few groups read best as a donut, many as bars.
 * Errors and group-less entities settle empty so the page stays calm.
 */
export function EntityChart({ entity, onSettled }: EntityChartProps): JSX.Element | null {
  const { t } = useI18n();
  const metaQuery = useEntityMeta(entity);
  const field = groupableField(metaQuery.data?.data.fields);
  const aggregate = useAggregate(entity, { group_by: field?.name ?? "", measure: "count" });
  // Gate the query until metadata names the field (no request on 403 metadata).
  const gated = field === null ? { data: undefined, isLoading: false } : aggregate;
  const settled = !metaQuery.isLoading && (field === null || metaQuery.isError || !gated.isLoading);
  const groups: ChartDatum[] = (gated.data?.groups ?? []).map((group) => ({
    key: group.key,
    label: group.label,
    value: group.value,
    other: group.other,
  }));
  const hasData = settled && field !== null && groups.length > 0;

  React.useEffect(() => {
    if (settled) onSettled(entity, hasData);
  }, [settled, hasData, entity, onSettled]);

  if (!settled || !hasData) return null;
  const title = t("home.chart_title", {
    label: metaQuery.data?.data.label ?? entity,
    // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- runtime guard: API payloads and metadata are cast, not parsed, so the value can be missing at runtime
    field: field?.label ?? field?.name ?? "",
  });
  const description = t("home.chart_description");
  if (groups.length <= 6) {
    return (
      <React.Suspense fallback={<Skeleton className="h-80 w-full" />}>
        <LazyDonutChartCard title={title} description={description} data={groups} />
      </React.Suspense>
    );
  }
  return (
    <React.Suspense fallback={<Skeleton className="h-80 w-full" />}>
      <LazyBarChartCard title={title} description={description} data={groups} />
    </React.Suspense>
  );
}

/** Home landing: apps tiles plus up to two live chart cards. */
export function HomePage(): JSX.Element {
  const { t } = useI18n();
  const navigation = useNavigation();
  const entries = navigation.data?.entries ?? [];
  const candidates = entityCandidates(entries.map((entry) => entry.path)).slice(0, 4);
  const [chartable, setChartable] = React.useState<Record<string, boolean>>({});
  const onSettled = React.useCallback((entity: string, hasData: boolean) => {
    setChartable((previous) =>
      previous[entity] === hasData ? previous : { ...previous, [entity]: hasData },
    );
  }, []);
  const visible = candidates.filter((entity) => chartable[entity] !== false).slice(0, 2);
  const allSettled =
    !navigation.isLoading && candidates.every((entity) => chartable[entity] !== undefined);
  const anyChart = visible.some((entity) => chartable[entity] === true);

  return (
    <div className="space-y-8">
      <h1 className="text-2xl font-semibold tracking-tight">{t("home.title")}</h1>

      <section aria-labelledby="home-apps-heading">
        <h2 id="home-apps-heading" className="mb-3 text-lg font-medium">
          {t("home.apps_title")}
        </h2>
        {navigation.isLoading ? (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
            {[0, 1, 2, 3].map((index) => (
              <Skeleton key={index} className="h-20 w-full" />
            ))}
          </div>
        ) : entries.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("home.no_apps")}</p>
        ) : (
          <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
            {entries.map((entry) => (
              <li key={entry.path}>
                <Link
                  to={entry.path}
                  className="flex items-center gap-3 rounded-lg border border-border bg-card p-4 text-card-foreground shadow-sm transition-colors hover:bg-muted"
                >
                  {entry.icon ? (
                    <Icon name={entry.icon} className="size-5 shrink-0" aria-hidden="true" />
                  ) : (
                    <LayoutGrid aria-hidden="true" className="size-5 shrink-0" />
                  )}
                  <span>
                    <span className="block text-sm font-medium">{entry.label}</span>
                    <span className="block text-xs text-muted-foreground">{entry.section}</span>
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="home-overview-heading">
        <h2 id="home-overview-heading" className="mb-3 text-lg font-medium">
          {t("home.overview_title")}
        </h2>
        {visible.length === 0 && allSettled && !anyChart ? (
          <div className="flex flex-col items-center gap-2 rounded-lg border border-border bg-card py-10 text-center">
            <ChartColumn aria-hidden="true" className="size-8 text-muted-foreground" />
            <p className="text-sm text-muted-foreground">{t("home.empty_charts")}</p>
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            {visible.map((entity) => (
              // One chart card crashing (bad aggregate shape, a recharts
              // throw) degrades to its own fallback — never the page.
              <ErrorBoundary
                key={entity}
                name={`home-chart:${entity}`}
                onError={(error) =>
                  reportError(error, { route: "/", boundary: `home-chart:${entity}` })
                }
              >
                <EntityChart entity={entity} onSettled={onSettled} />
              </ErrorBoundary>
            ))}
          </div>
        )}
      </section>

      {/* What modules add. A card that has nothing to show for this person
          leaves no gap. */}
      <div className="grid grid-cols-1 gap-4 empty:hidden xl:grid-cols-2">
        <ErrorBoundary
          name="home-widgets"
          onError={(error) => reportError(error, { route: "/", boundary: "home-widgets" })}
        >
          <Slot name="app.dashboard.widgets" />
        </ErrorBoundary>
      </div>
    </div>
  );
}
