---
title: Adding a chart
sidebar_position: 6
---

Module authors render themed, accessible charts with one component and no
extra dependency. Recharts is the only plotting library (`skills/REACT.md`);
it stays inside `@justerp/ui` behind the shadcn `Chart` primitives, and
pages that show no charts never pay for it.

## Pick a card

```tsx
import { LazyBarChartCard } from "@justerp/ui";

<LazyBarChartCard
  title="Orders by status"
  description="Live counts from your workspace."
  data={groups}
  format="number"
/>;
```

| Card                 | Best for                                          |
| -------------------- | ------------------------------------------------- |
| `LazyBarChartCard`   | 7+ groups, or values worth comparing side by side |
| `LazyDonutChartCard` | Up to 6 groups and a part-of-whole read           |
| `LazyLineChartCard`  | Trends over a date bucket                         |
| `LazyAreaChartCard`  | Trends where the filled volume matters            |

The `Lazy*` entry points are `React.lazy` boundaries around the same cards
(`BarChartCard`, `LineChartCard`, `AreaChartCard`, `DonutChartCard`): render
them inside a `<React.Suspense>` with a skeleton fallback (the Home page in
`apps/web/src/app/HomePage.tsx` is the reference consumer). Data is
`{ key, label, value }[]` — the aggregate endpoint shape below — so cards
never fetch and stay usable in unit tests. `format` is `number`,
`currency` (`formatOptions.currency`, default `USD`) or `percent`; dates
come from the endpoint's `label` strings, already bucketed.

A group with the value `null`, or with `drawn: false`, isn't drawn. The data
table, the total and the summary for screen readers still have it, so say in the
`description` what the drawing leaves out.

Card states are built in: `loading` renders a skeleton, an `error` string
plus `onRetry` renders the retry state, and empty/undefined data renders a
calm "No data yet." instead of an empty frame.

## Colours come from theme tokens

Series colours are the `--chart-1` to `--chart-6` theme tokens, resolved
from CSS at render time so light, dark and tenant themes all work. Never
pass a literal colour: the primitives expose `chartToken(index)` (cycles
`chart-1`…`chart-6`) and `chartDash(index)` (distinct dash patterns for
lines), and the `no-literal-tokens` test rejects hex literals in chart
code. Chart marks meet 3:1 against the `card` surface in both modes
(`packages/ui/tests/theme.test.ts`, "chart-%i meets 3:1").

Colour is never the only encoding: bars and areas get direct value labels
or distinct patterns past two series, lines use different dash styles or
markers, and every legend entry carries a text label.

## Feed it from the aggregate endpoint

Small dashboard counts come from one generic endpoint — no report
definitions, no per-module routes:

```http
GET /api/v1/resource/{entity}/aggregate?group_by={field}&measure={measure}
```

| Parameter             | Values                                                                                                                      |
| --------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `group_by` (required) | A readable `select`, `check`, `link`, or `date`/`datetime` (with `bucket`) field                                            |
| `measure`             | `count` (default), `sum`, `avg`, `min`, `max`                                                                               |
| `field`               | Required for every measure except `count`; a readable numeric field                                                         |
| `bucket`              | `day` (default), `week`, `month`, `year` — only with date `group_by`                                                        |
| `limit`               | Default 10, max 50; value groups fold the rest into a marked `__other__` group, date buckets keep the newest and never fold |
| `filters`             | The same filter DSL as the list endpoint                                                                                    |

```bash
curl -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/api/v1/resource/crm.Customer/aggregate?group_by=status"
```

```json
{ "groups": [{ "key": "Active", "label": "Active", "value": 2 }], "total": 2 }
```

The endpoint enforces the same rules as the list endpoint: the caller
needs the `read` grant, tenant scope and record rules apply, hidden
(`permlevel`) and unknown fields return `400`, and identifiers never reach
SQL unquoted. `link` groups resolve to the target's display label only
when the caller may read the target — without the target `read` grant, or
for rows hidden by the target's record rules, the label falls back to the
raw id. Groups whose rows all lack a value report `sum` as `0` and drop
out of `avg`/`min`/`max`; the folded tail and the `total` follow the same
rule. A genuine `"other"` option never collides with the fold: the tail
carries the reserved key `__other__` plus `"other": true`, and the data
table marks that row "(all other values)". Date buckets return
`{ key, label, value }` oldest-first with the label already formatted for
display, so line and area cards draw a real time axis. Only group by fields
users may read —
`select` options and `link` labels are safe; never chart a sensitive field
even if the endpoint would allow it.

The web client wraps the endpoint in `useAggregate(entity, params)` from
`apps/web/src/engine/aggregate.ts`, gated on metadata naming a groupable
field. Only chart entities the caller can read, and show the calm empty
state when nothing is groupable — never invent numbers or placeholder data.

## Accessibility rules

Every card ships these; keep them when composing custom charts from the
primitives in `packages/ui/src/components/chart.tsx`:

- A visible heading (`title`) plus an `aria-describedby` summary sentence
  (group count, total, largest group) — overridable via `summary`.
- A `Show data` toggle rendering the values as a real table; the table is
  the keyboard path where recharts offers no point focus.
- Direct value labels or distinct dash/marker encodings alongside colour.
- Charts lazy-load behind a `React.Suspense` boundary so pages without charts do
  not grow the main chunk. Measured `pnpm --filter @justerp/web build`:
  main `index` chunk ~1275 kB (~362 kB gzip) with no recharts code inside
  (lazy cards appear only as `__vite__mapDeps` references); the shared
  chart chunk (`ChartCardShell`, the recharts runtime) is ~335 kB
  (~101 kB gzip) plus ~13-22 kB per card, loaded only when a chart renders.

## Testing

- Unit: `packages/ui/src/components/charts/charts.test.tsx` covers every
  card state (data, loading, empty, error, data-table toggle). Size the
  jsdom `ResizeObserver` stub (`contentRect` 600×400) or `ResponsiveContainer`
  measures zero and the SVG never paints; legend labels land a tick after
  the SVG, so assert them inside `waitFor`.
- Page: `apps/web/src/app/HomePage.test.tsx` (MSW: register the aggregate
  route _before_ `fakeBackend` — MSW matches in order and the `/:id` detail
  route would swallow `/aggregate`).
- E2E: `apps/web/e2e/home.spec.ts` (mocked routes, `stubEmptyActivity`,
  1280px and 375px in light and dark).
