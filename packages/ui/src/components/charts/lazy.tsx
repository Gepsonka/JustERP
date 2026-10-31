/**
 * Lazy chart boundaries (issue #178): pages without charts never pay for
 * recharts. Import these (not the cards directly) outside chart routes —
 * the Home page renders them under `Suspense` with a skeleton fallback.
 */
import * as React from "react";

export const LazyBarChartCard = React.lazy(() => import("./BarChartCard.js"));
export const LazyLineChartCard = React.lazy(() => import("./LineChartCard.js"));
export const LazyAreaChartCard = React.lazy(() => import("./AreaChartCard.js"));
export const LazyDonutChartCard = React.lazy(() => import("./DonutChartCard.js"));
