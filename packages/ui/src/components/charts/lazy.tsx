/**
 * Lazy chart boundaries (issue 178): pages without charts never pay for
 * recharts. Import these (not the cards directly) outside chart routes —
 * the Home page renders them under `Suspense` with a skeleton fallback.
 *
 * Retryable (issue 183): `lazyWithRetry` re-imports the chunk when Retry
 * is pressed instead of replaying a cached rejection, and names chunk
 * failures ("Could not load this part of the app.").
 */
import { lazyWithRetry } from "../lazy-with-retry.js";

export const LazyBarChartCard = lazyWithRetry(() => import("./BarChartCard.js"));
export const LazyLineChartCard = lazyWithRetry(() => import("./LineChartCard.js"));
export const LazyAreaChartCard = lazyWithRetry(() => import("./AreaChartCard.js"));
export const LazyDonutChartCard = lazyWithRetry(() => import("./DonutChartCard.js"));
