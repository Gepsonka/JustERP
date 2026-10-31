/**
 * Dashboard aggregation hook (issue #178): thin react-query wrapper over
 * `GET /api/v1/resource/{entity}/aggregate`.
 */
import { useQuery } from "@tanstack/react-query";
import {
  resourceKeys,
  useSessionStore,
  type AggregateParams,
  type AggregateResponse,
} from "@justerp/engine";
import { getApi } from "../app/api.js";

export interface UseAggregateParams extends Omit<AggregateParams, "signal"> {}

/**
 * Grouped counts for one entity's readable groupable field, cached by the
 * full parameter set. Disabled (not erroring) until the caller passes an
 * entity — the Home page enables it once metadata names the field.
 */
export function useAggregate(entity: string, params: UseAggregateParams) {
  const tenantId = useSessionStore((state) => state.tenantId);
  return useQuery({
    queryKey: resourceKeys.aggregate(entity, params),
    enabled: tenantId !== null && entity !== "",
    staleTime: 30_000,
    queryFn: ({ signal }): Promise<AggregateResponse> =>
      getApi().aggregateDocuments(entity, { ...params, signal }),
  });
}
